"""
Meta Marketing API (v21.0) Saf Senkronizasyon ve Metrik Normalizasyon Servisi.

Mimari & Güvenlik Kuralları (Claude CLI task-106 + Codex CLI task-122 Konsensüsü):
- DB bağımsız saf servis modülüdür; yalnızca Meta Graph API'den okur ve normalize satırlar döner.
- Erişim jetonu (META_ACCESS_TOKEN) asla URL query string'ine yazılmaz; yalnızca
  `Authorization: Bearer <token>` HTTP başlığıyla iletilir.
- `paging.next` URL'leri mutlaka `https://graph.facebook.com/...` host kontrolünden geçer,
  içindeki olası `access_token` query parametresi temizlenir ve loglara/hata mesajlarına asla yazılmaz.
- HTTP 429 ve Graph API rate-limit kodları (17, 80004) için toplam servis zaman bütçesi içinde
  sınırlı exponential backoff + jitter uygulanır; 401/403/190 yetki hatalarında retry yapılmaz.
- `actions` ve `action_values` dizilerinde tekil kanonik öncelik sırası uygulanarak çift sayım önlenir.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core.logging import get_logger

logger = get_logger("meta_ads_service")

META_GRAPH_HOST = "graph.facebook.com"
META_GRAPH_API_VERSION = "v21.0"
DEFAULT_META_AD_ACCOUNT_ID = "1112385351539155"

# Kanonik tekil aksiyon öncelik listeleri (asla toplanmaz, ilk bulunan alınır)
CANONICAL_INSTALL_ACTION_TYPES: Tuple[str, ...] = (
    "omni_app_install",
    "mobile_app_install",
)
CANONICAL_PURCHASE_ACTION_TYPES: Tuple[str, ...] = (
    "omni_purchase",
    "purchase",
    "app_custom_event.fb_mobile_purchase",
    "onsite_app_purchase",
)
CANONICAL_LINK_CLICK_ACTION_TYPES: Tuple[str, ...] = (
    "link_click",
    "inline_link_clicks",
)
CANONICAL_REGISTRATION_ACTION_TYPES: Tuple[str, ...] = (
    "omni_complete_registration",
    "complete_registration",
    "app_custom_event.fb_mobile_complete_registration",
)

RATE_LIMIT_GRAPH_CODES = frozenset({4, 17, 32, 613, 80004})
AUTH_ERROR_GRAPH_CODES = frozenset({102, 190})
TZ_TR = timezone(timedelta(hours=3))


def redact_meta_text(raw: Any, token: Optional[str] = None) -> str:
    """Log veya hata mesajlarından erişim jetonu ve `access_token=` parametrelerini temizler."""
    text = str(raw or "")
    if token and len(token) >= 8:
        text = text.replace(token, "[REDACTED_TOKEN]")
    text = re.sub(r"([?&]access_token=)[^&\s\"']+", r"\1[REDACTED]", text, flags=re.IGNORECASE)
    text = re.sub(r"\bEAA[A-Za-z0-9_-]{16,}\b", "[REDACTED_TOKEN]", text)
    return text


def _is_production_env() -> bool:
    env_val = str(os.environ.get("ENVIRONMENT") or "").strip().lower()
    if env_val in ("production", "prod"):
        return True
    # Railway üretim ortamı sinyali
    if os.environ.get("RAILWAY_ENVIRONMENT_NAME", "").strip().lower() == "production":
        return True
    return False


def resolve_meta_ads_credentials() -> Dict[str, Any]:
    """
    Meta Marketing API kimlik okuma sırası:
    1) Ortam değişkenleri: META_ACCESS_TOKEN (veya META_ADS_ACCESS_TOKEN), META_AD_ACCOUNT_ID
    2) Yalnızca yerel geliştirme ortamında (production dışında) kök `storage/secrets.json` fallback
    """
    token = (
        os.environ.get("META_ACCESS_TOKEN")
        or os.environ.get("META_ADS_ACCESS_TOKEN")
        or ""
    ).strip()
    ad_account_id = (os.environ.get("META_AD_ACCOUNT_ID") or "").strip()
    source = "env" if token else "none"

    if (not token or not ad_account_id) and not _is_production_env():
        here = os.path.dirname(os.path.abspath(__file__))
        candidates = [
            os.path.abspath(os.path.join(here, "..", "..", "..", "..", "storage", "secrets.json")),
            os.path.abspath(os.path.join(here, "..", "..", "storage", "secrets.json")),
        ]
        for sec_path in candidates:
            if os.path.exists(sec_path):
                try:
                    with open(sec_path, "r", encoding="utf-8") as fh:
                        sec = json.load(fh)
                    if isinstance(sec, dict):
                        if not token:
                            cand_tok = str(sec.get("META_ACCESS_TOKEN") or sec.get("META_ADS_ACCESS_TOKEN") or "").strip()
                            if cand_tok:
                                token = cand_tok
                                source = "local_secrets_json"
                        if not ad_account_id:
                            cand_act = str(sec.get("META_AD_ACCOUNT_ID") or "").strip()
                            if cand_act:
                                ad_account_id = cand_act
                    break
                except Exception:
                    pass

    clean_act = re.sub(r"^act_", "", ad_account_id or DEFAULT_META_AD_ACCOUNT_ID).strip()
    if not clean_act or not clean_act.isdigit():
        clean_act = DEFAULT_META_AD_ACCOUNT_ID

    api_ver = (os.environ.get("META_GRAPH_API_VERSION") or META_GRAPH_API_VERSION).strip() or META_GRAPH_API_VERSION
    return {
        "configured": bool(token),
        "token": token,
        "ad_account_id": clean_act,
        "api_version": api_ver,
        "source": source,
    }


def sanitize_graph_next_url(next_url: str) -> Optional[str]:
    """
    `paging.next` URL'sinin `https://graph.facebook.com/...` olduğunu doğrular ve
    query parametresindeki `access_token` değerini temizler (SSRF ve token sızıntı kalkanı).
    """
    if not next_url or not isinstance(next_url, str):
        return None
    try:
        parsed = urllib.parse.urlsplit(next_url.strip())
    except Exception:
        return None
    if parsed.scheme.lower() != "https":
        return None
    if (parsed.hostname or "").lower() != META_GRAPH_HOST:
        return None
    query_pairs = urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
    filtered_pairs = [(k, v) for k, v in query_pairs if k.lower() != "access_token"]
    clean_query = urllib.parse.urlencode(filtered_pairs, doseq=True)
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, parsed.path, clean_query, ""))


def extract_canonical_action(
    actions: Any,
    priority_types: Tuple[str, ...],
) -> Tuple[Optional[str], float]:
    """
    Meta `actions` veya `action_values` dizisinden öncelik sırasına göre ilk bulunan
    tekil kanonik aksiyon tipinin değerini döner (asla birden fazla eşanlamlı tipi toplamaz).
    """
    if not isinstance(actions, list):
        return None, 0.0
    by_type: Dict[str, float] = {}
    for item in actions:
        if not isinstance(item, dict):
            continue
        atype = str(item.get("action_type") or "").strip()
        if not atype or atype in by_type:
            continue
        raw_val = item.get("value")
        try:
            num_val = float(raw_val)
            if num_val >= 0:
                by_type[atype] = num_val
        except (TypeError, ValueError):
            continue
    for preferred in priority_types:
        if preferred in by_type:
            return preferred, by_type[preferred]
    return None, 0.0


def parse_daily_budget_try(raw_budget: Any) -> float:
    """
    Meta API `daily_budget` alanı en küçük para birimi (kuruş/cent) cinsinden string döner
    (ör. "40000" = 400.00 TRY). Insights `spend` alanıyla asla karıştırılmamalıdır.
    """
    if raw_budget is None or raw_budget == "":
        return 0.0
    try:
        val = float(str(raw_budget).strip())
        if val <= 0:
            return 0.0
        return round(val / 100.0, 2)
    except (TypeError, ValueError):
        return 0.0


def parse_spend_try(raw_spend: Any) -> float:
    """Meta Insights `spend` alanı doğrudan hesap para biriminde (TRY) ondalıklı string döner."""
    if raw_spend is None or raw_spend == "":
        return 0.0
    try:
        val = float(str(raw_spend).strip())
        return round(max(0.0, val), 2)
    except (TypeError, ValueError):
        return 0.0


def classify_campaign_platform(
    campaign_name: str,
    promoted_object: Optional[Dict[str, Any]] = None,
) -> Tuple[str, str]:
    """
    Kampanyayı `(platform, platform_source)` olarak sınıflandırır:
    1) Öncelik: yapısal `promoted_object` (object_store_url / application_id / store URL)
    2) Düşük güvenli fallback: kampanya adındaki açık `ios` / `android` sinyali
    3) Çift veya belirsiz sinyalde zorlama atama yapılmaz (`mixed` / `unknown`).
    """
    if isinstance(promoted_object, dict):
        store_url = str(
            promoted_object.get("object_store_url")
            or promoted_object.get("app_store_url")
            or ""
        ).lower()
        has_ios_po = ("apps.apple.com" in store_url) or ("itunes.apple.com" in store_url)
        has_and_po = ("play.google.com" in store_url)
        if has_ios_po and has_and_po:
            return "mixed", "promoted_object"
        if has_ios_po:
            return "ios", "promoted_object"
        if has_and_po:
            return "android", "promoted_object"

    lower_name = (campaign_name or "").lower()
    has_ios_name = bool(re.search(r"(^|[\s\-_/|(\[])(ios|iphone|ipad|app\s*store)([\s\-_/|)\]]|$)", lower_name))
    has_and_name = bool(re.search(r"(^|[\s\-_/|(\[])(android|google\s*play|play\s*store)([\s\-_/|)\]]|$)", lower_name))
    if has_ios_name and has_and_name:
        return "mixed", "name_fallback"
    if has_ios_name:
        return "ios", "name_fallback"
    if has_and_name:
        return "android", "name_fallback"
    return "unknown", "unknown"


def safe_ratio(numerator: float, denominator: float, multiplier: float = 1.0, digits: int = 2) -> Optional[float]:
    """Sıfır/negatif paydada `None` dönen güvenli oran hesaplayıcısı."""
    if denominator is None or denominator <= 0:
        return None
    if numerator is None:
        return None
    return round((float(numerator) / float(denominator)) * multiplier, digits)


class MetaApiRequestError(Exception):
    def __init__(self, message: str, *, http_status: Optional[int] = None, graph_code: Optional[int] = None, retryable: bool = False):
        super().__init__(message)
        self.http_status = http_status
        self.graph_code = graph_code
        self.retryable = retryable


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """HTTP 3xx yönlendirmelerini reddeder; Bearer token'ın başka hosta taşınmasını engeller."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"Redirect blocked ({code})", headers, fp)


_SAFE_NO_REDIRECT_OPENER = urllib.request.build_opener(_NoRedirectHandler())


def _default_http_get(url: str, headers: Dict[str, str], timeout_sec: float) -> Tuple[int, Dict[str, str], str]:
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with _SAFE_NO_REDIRECT_OPENER.open(req, timeout=timeout_sec) as resp:
            resp_hdrs = {k.lower(): v for k, v in resp.headers.items()}
            return int(resp.status), resp_hdrs, resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as err:
        resp_hdrs = {k.lower(): v for k, v in (err.headers.items() if err.headers else [])}
        body = err.read().decode("utf-8", errors="replace") if err.fp is not None else ""
        return int(err.code), resp_hdrs, body


def _graph_get_paginated(
    initial_url: str,
    token: str,
    *,
    deadline_monotonic: float,
    max_pages: int = 20,
    max_retries: int = 2,
    http_get_fn: Callable[[str, Dict[str, str], float], Tuple[int, Dict[str, str], str]] = _default_http_get,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> List[Dict[str, Any]]:
    """
    Bearer header ile sayfalı Meta Graph API GET çağrısı.
    - Host/HTTPS doğrulaması, cursor döngü kalkanı, toplam zaman bütçesi ve sınırlı retry içerir.
    """
    all_rows: List[Dict[str, Any]] = []
    seen_urls = set()
    next_url: Optional[str] = sanitize_graph_next_url(initial_url)
    if not next_url:
        raise MetaApiRequestError("Invalid Meta Graph URL", retryable=False)

    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json",
    }

    pages_fetched = 0
    while next_url and pages_fetched < max_pages:
        if next_url in seen_urls:
            break
        seen_urls.add(next_url)

        attempt = 0
        payload: Optional[Dict[str, Any]] = None
        while True:
            remaining = deadline_monotonic - time.monotonic()
            if remaining <= 0.25:
                raise MetaApiRequestError("Meta API service time budget exhausted", retryable=False)
            req_timeout = min(4.0, max(0.5, remaining))

            try:
                status_code, resp_hdrs, raw_body = http_get_fn(next_url, headers, req_timeout)
            except Exception as exc:
                if attempt < max_retries and (deadline_monotonic - time.monotonic()) > 1.0:
                    attempt += 1
                    sleep_fn(min(1.5, 0.35 * (2 ** (attempt - 1)) + random.uniform(0.05, 0.2)))
                    continue
                raise MetaApiRequestError(
                    redact_meta_text(f"Meta API transport error: {exc}", token),
                    retryable=False,
                )

            try:
                parsed_body = json.loads(raw_body) if raw_body else {}
            except Exception:
                parsed_body = {}

            err_obj = parsed_body.get("error") if isinstance(parsed_body, dict) else None
            graph_code = None
            err_msg = ""
            if isinstance(err_obj, dict):
                try:
                    graph_code = int(err_obj.get("code")) if err_obj.get("code") is not None else None
                except (TypeError, ValueError):
                    graph_code = None
                err_msg = redact_meta_text(err_obj.get("message") or "", token)

            if status_code == 200 and not err_obj:
                payload = parsed_body if isinstance(parsed_body, dict) else {}
                break

            is_auth_err = (status_code in (401, 403)) or (graph_code in AUTH_ERROR_GRAPH_CODES)
            is_rate_limit = (status_code == 429) or (graph_code in RATE_LIMIT_GRAPH_CODES)
            is_transient_5xx = (500 <= status_code < 600)

            if (is_rate_limit or is_transient_5xx) and not is_auth_err and attempt < max_retries:
                retry_after_raw = resp_hdrs.get("retry-after")
                delay_s = 0.5 * (2 ** attempt) + random.uniform(0.05, 0.25)
                if retry_after_raw:
                    try:
                        delay_s = max(0.2, min(3.0, float(retry_after_raw)))
                    except (TypeError, ValueError):
                        pass
                if (deadline_monotonic - time.monotonic()) > (delay_s + 0.5):
                    attempt += 1
                    sleep_fn(delay_s)
                    continue

            raise MetaApiRequestError(
                redact_meta_text(
                    f"Meta API HTTP {status_code} (code={graph_code}): {err_msg[:180]}",
                    token,
                ),
                http_status=status_code,
                graph_code=graph_code,
                retryable=is_rate_limit,
            )

        data_chunk = payload.get("data") if isinstance(payload, dict) else None
        if isinstance(data_chunk, list):
            for item in data_chunk:
                if isinstance(item, dict):
                    all_rows.append(item)

        pages_fetched += 1
        paging = payload.get("paging") if isinstance(payload, dict) else None
        raw_next = paging.get("next") if isinstance(paging, dict) else None
        if raw_next:
            sanitized_next = sanitize_graph_next_url(str(raw_next))
            if not sanitized_next:
                logger.warning("Meta API paging.next rejected by host/scheme guard.")
                break
            next_url = sanitized_next
        else:
            next_url = None

    return all_rows


def build_date_chunks(start_date: date, end_date: date, chunk_days: int = 30) -> List[Tuple[str, str]]:
    """Tarih aralığını en fazla `chunk_days` günlük kapsayıcı `(since, until)` dilimlerine böler."""
    if start_date > end_date:
        return []
    chunks: List[Tuple[str, str]] = []
    cur = start_date
    step = max(1, int(chunk_days))
    while cur <= end_date:
        seg_end = min(end_date, cur + timedelta(days=step - 1))
        chunks.append((cur.strftime("%Y-%m-%d"), seg_end.strftime("%Y-%m-%d")))
        cur = seg_end + timedelta(days=1)
    return chunks


def fetch_meta_campaign_daily_metrics(
    *,
    days_back: int = 10,
    is_backfill: bool = False,
    backfill_days: int = 90,
    time_budget_sec: float = 10.0,
    today_override: Optional[date] = None,
    creds_override: Optional[Dict[str, Any]] = None,
    http_get_fn: Callable[[str, Dict[str, str], float], Tuple[int, Dict[str, str], str]] = _default_http_get,
    sleep_fn: Callable[[float], None] = time.sleep,
) -> Dict[str, Any]:
    """
    Meta Marketing API v21.0 üzerinden kampanya metadata'sını (`/campaigns`) ve günlük
    kampanya performans verilerini (`/insights?level=campaign&time_increment=1`) çekip
    normalize edilmiş satır listesi döndürür.

    Asla token veya tam `paging.next` URL'si döndürmez.
    """
    creds = creds_override if creds_override is not None else resolve_meta_ads_credentials()
    if not creds.get("configured") or not creds.get("token"):
        return {
            "configured": False,
            "connected": False,
            "rows": [],
            "campaigns_count": 0,
            "active_campaigns_count": 0,
            "account_id": creds.get("ad_account_id", DEFAULT_META_AD_ACCOUNT_ID),
            "account_name": "",
            "currency": "TRY",
            "completed_all_chunks": False,
            "date_since": "",
            "date_until": "",
            "error_class": "NotConfigured",
            "error_code": None,
            "error_summary": "META_ACCESS_TOKEN tanımlı değil.",
        }

    token = str(creds["token"]).strip()
    act_id = str(creds.get("ad_account_id") or DEFAULT_META_AD_ACCOUNT_ID).strip()
    api_ver = str(creds.get("api_version") or META_GRAPH_API_VERSION).strip()
    base_url = f"https://{META_GRAPH_HOST}/{api_ver}/act_{act_id}"
    deadline = time.monotonic() + max(2.0, float(time_budget_sec))

    today_tr = today_override or datetime.now(TZ_TR).date()
    effective_days = max(1, int(backfill_days)) if is_backfill else max(10, int(days_back))
    start_dt = today_tr - timedelta(days=effective_days - 1)
    chunks = build_date_chunks(start_dt, today_tr, chunk_days=30)

    # 1) Kampanya metadata'sı (ACTIVE + PAUSED dahil — tarihsel etiketlerin korunması için)
    campaigns_meta: Dict[str, Dict[str, Any]] = {}
    account_name = "Levitas"
    account_currency = "TRY"
    try:
        camp_qs = urllib.parse.urlencode({
            "fields": "id,name,status,effective_status,objective,daily_budget,promoted_object",
            "limit": "100",
        })
        camp_rows = _graph_get_paginated(
            f"{base_url}/campaigns?{camp_qs}",
            token,
            deadline_monotonic=deadline,
            max_pages=10,
            http_get_fn=http_get_fn,
            sleep_fn=sleep_fn,
        )
        for c in camp_rows:
            cid = str(c.get("id") or "").strip()
            if not cid:
                continue
            c_name = str(c.get("name") or "").strip()
            c_status = str(c.get("effective_status") or c.get("status") or "unknown").strip().upper()
            plat, plat_src = classify_campaign_platform(c_name, c.get("promoted_object"))
            campaigns_meta[cid] = {
                "campaign_id": cid,
                "campaign_name": c_name,
                "campaign_status": c_status,
                "daily_budget_try": parse_daily_budget_try(c.get("daily_budget")),
                "platform": plat,
                "platform_source": plat_src,
            }
    except MetaApiRequestError as exc:
        logger.warning("Meta Ads /campaigns sync warning: %s", redact_meta_text(str(exc), token))
        return {
            "configured": True,
            "connected": False,
            "rows": [],
            "campaigns_count": 0,
            "active_campaigns_count": 0,
            "account_id": act_id,
            "account_name": account_name,
            "currency": account_currency,
            "completed_all_chunks": False,
            "date_since": start_dt.strftime("%Y-%m-%d"),
            "date_until": today_tr.strftime("%Y-%m-%d"),
            "error_class": f"HTTP_{exc.http_status}" if exc.http_status else "MetaApiRequestError",
            "error_code": exc.graph_code,
            "error_summary": redact_meta_text(str(exc), token)[:180],
        }

    # 2) Günlük kampanya insights (30'ar günlük dilimlerde)
    normalized_by_key: Dict[Tuple[str, str], Dict[str, Any]] = {}
    completed_all_chunks = True
    last_err_class = None
    last_err_code = None
    last_err_summary = None

    for since_s, until_s in chunks:
        ins_qs = urllib.parse.urlencode({
            "level": "campaign",
            "time_increment": "1",
            "time_range": json.dumps({"since": since_s, "until": until_s}),
            "fields": "date_start,campaign_id,campaign_name,spend,impressions,clicks,inline_link_clicks,actions,action_values,account_currency",
            "limit": "200",
        })
        try:
            ins_rows = _graph_get_paginated(
                f"{base_url}/insights?{ins_qs}",
                token,
                deadline_monotonic=deadline,
                max_pages=20,
                http_get_fn=http_get_fn,
                sleep_fn=sleep_fn,
            )
        except MetaApiRequestError as exc:
            completed_all_chunks = False
            last_err_class = f"HTTP_{exc.http_status}" if exc.http_status else "MetaApiRequestError"
            last_err_code = exc.graph_code
            last_err_summary = redact_meta_text(str(exc), token)[:180]
            logger.warning("Meta Ads /insights chunk (%s..%s) warning: %s", since_s, until_s, last_err_summary)
            break

        for r in ins_rows:
            m_date = str(r.get("date_start") or "").strip()[:10]
            cid = str(r.get("campaign_id") or "").strip()
            if len(m_date) != 10 or not cid:
                continue

            meta_info = campaigns_meta.get(cid)
            c_name = str(r.get("campaign_name") or (meta_info["campaign_name"] if meta_info else "")).strip()
            if meta_info:
                c_status = meta_info["campaign_status"]
                daily_budget_val = meta_info["daily_budget_try"]
                plat = meta_info["platform"]
                plat_src = meta_info["platform_source"]
            else:
                # LEFT JOIN: silinmiş/metadata'sı gelmeyen kampanya tarihsel satırını koru
                c_status = "unknown"
                daily_budget_val = 0.0
                plat, plat_src = classify_campaign_platform(c_name, None)

            row_ccy = str(r.get("account_currency") or account_currency or "TRY").strip().upper()[:8]
            if row_ccy:
                account_currency = row_ccy

            actions = r.get("actions") or []
            action_values = r.get("action_values") or []

            _, inst_val = extract_canonical_action(actions, CANONICAL_INSTALL_ACTION_TYPES)
            purch_type, purch_val = extract_canonical_action(actions, CANONICAL_PURCHASE_ACTION_TYPES)
            _, reg_val = extract_canonical_action(actions, CANONICAL_REGISTRATION_ACTION_TYPES)
            _, link_clk_act = extract_canonical_action(actions, CANONICAL_LINK_CLICK_ACTION_TYPES)

            # Kanonik satın alma değeri: yalnızca seçilen kanonik purchase action_type ile eşleştir
            purch_val_try = 0.0
            if purch_type:
                _, purch_val_try = extract_canonical_action(action_values, (purch_type,))
            elif action_values:
                _, purch_val_try = extract_canonical_action(action_values, CANONICAL_PURCHASE_ACTION_TYPES)

            try:
                imp_i = max(0, int(float(r.get("impressions") or 0)))
            except (TypeError, ValueError):
                imp_i = 0
            try:
                clk_i = max(0, int(float(r.get("clicks") or 0)))
            except (TypeError, ValueError):
                clk_i = 0
            try:
                inline_lc = max(0, int(float(r.get("inline_link_clicks") or 0)))
            except (TypeError, ValueError):
                inline_lc = 0
            link_clicks_i = max(inline_lc, int(round(link_clk_act)))

            normalized_by_key[(m_date, cid)] = {
                "metric_date": m_date,
                "campaign_id": cid,
                "campaign_name": c_name[:255],
                "campaign_status": c_status[:32],
                "platform": plat,
                "platform_source": plat_src,
                "currency": row_ccy or "TRY",
                "daily_budget_try": daily_budget_val,
                "spend_try": parse_spend_try(r.get("spend")),
                "impressions": imp_i,
                "clicks": clk_i,
                "link_clicks": link_clicks_i,
                "installs": max(0, int(round(inst_val))),
                "purchases": max(0, int(round(purch_val))),
                "purchase_value_try": round(max(0.0, float(purch_val_try)), 2),
                "complete_registrations": max(0, int(round(reg_val))),
            }

    active_campaigns_count = sum(1 for c in campaigns_meta.values() if c["campaign_status"] == "ACTIVE")
    return {
        "configured": True,
        "connected": True,
        "rows": sorted(normalized_by_key.values(), key=lambda x: (x["metric_date"], x["campaign_id"])),
        "campaigns_meta": list(campaigns_meta.values()),
        "campaigns_count": len(campaigns_meta),
        "active_campaigns_count": active_campaigns_count,
        "account_id": act_id,
        "account_name": account_name,
        "currency": account_currency,
        "completed_all_chunks": completed_all_chunks,
        "date_since": start_dt.strftime("%Y-%m-%d"),
        "date_until": today_tr.strftime("%Y-%m-%d"),
        "error_class": last_err_class,
        "error_code": last_err_code,
        "error_summary": last_err_summary,
    }
