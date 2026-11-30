from datetime import datetime, timedelta, timezone
import json
import urllib.parse
import urllib.request
from typing import Optional, Dict, Any, List
from sqlalchemy.orm import Session
from fastapi import HTTPException, status
from app.core.config import settings
from app.core.logging import get_logger
from app.db.models import User, Subscription, SubscriberLedger, SubscriptionLifecycleEvent, FamilyGroup, AppInstallSignal, BridgeClick
from app.models.enums import SubscriptionStatus, SubscriptionPlan
from app.models.schemas import SubscriptionResponse

logger = get_logger("subscription")


class SubscriptionService:
    """Subscription lifecycle, paid introductory offer and RevenueCat webhook synchronization."""

    @classmethod
    def calculate_status(cls, user: User, subscription: Optional[Subscription]) -> Dict[str, Any]:
        """Determine active status, remaining period days, and effective subscription tier."""
        now = datetime.now(timezone.utc)

        def _ensure_utc(dt_val: Optional[datetime]) -> Optional[datetime]:
            if dt_val is None:
                return None
            return dt_val.replace(tzinfo=timezone.utc) if dt_val.tzinfo is None else dt_val

        # 1. Active or Grace Period paid subscription
        if subscription and subscription.status in (SubscriptionStatus.ACTIVE, SubscriptionStatus.GRACE_PERIOD):
            period_end = _ensure_utc(getattr(subscription, "current_period_end", None))
            if subscription.status == SubscriptionStatus.ACTIVE and period_end and period_end <= now:
                return {
                    "status": SubscriptionStatus.EXPIRED,
                    "plan": subscription.plan,
                    "trial_ends_at": period_end,
                    "is_active": False,
                    "days_left_in_trial": 0,
                }
            return {
                "status": subscription.status,
                "plan": subscription.plan,
                "trial_ends_at": period_end,
                "is_active": True,
                "days_left_in_trial": None,
            }

        # 2. Cancelled auto-renew subscription still within its paid billing period
        if subscription and subscription.status == SubscriptionStatus.CANCELLED:
            end_dt = _ensure_utc(getattr(subscription, "current_period_end", None))
            if end_dt and end_dt > now:
                delta = end_dt - now
                days_left = max(0, delta.days + (1 if delta.seconds > 0 else 0))
                return {
                    "status": SubscriptionStatus.CANCELLED,
                    "plan": subscription.plan,
                    "trial_ends_at": end_dt,
                    "is_active": True,
                    "days_left_in_trial": days_left,
                }
            return {
                "status": SubscriptionStatus.EXPIRED,
                "plan": subscription.plan,
                "trial_ends_at": end_dt,
                "is_active": False,
                "days_left_in_trial": 0,
            }

        # 3. Free trials are retired in v4.55.0+ (legacy trial_ends_at no longer grants active access)
        legacy_trial_dt = _ensure_utc(
            subscription.trial_ends_at if (subscription and subscription.trial_ends_at) else user.trial_ends_at
        )
        return {
            "status": SubscriptionStatus.EXPIRED,
            "plan": subscription.plan if subscription else None,
            "trial_ends_at": legacy_trial_dt,
            "is_active": False,
            "days_left_in_trial": 0,
        }

    @classmethod
    def start_trial(cls, db: Session, user: User) -> SubscriptionResponse:
        """Free trials are permanently retired in v4.55.0 (Hard Paywall + Paid Intro Offer)."""
        raise HTTPException(
            status_code=status.HTTP_410_GONE,
            detail="Ücretsiz deneme modeli sona ermiştir. Lütfen mağaza üzerinden Mışıl VIP aboneliğinizi başlatın.",
        )

    @classmethod
    def resolve_subscriber_attribution_context(
        cls,
        db: Session,
        *,
        device_uid: Optional[str] = None,
        subscriber_id: Optional[str] = None,
        client_ip: Optional[str] = None,
        client_ua: Optional[str] = None,
        anon_id: Optional[str] = None,
        advertiser_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Cihazın `AppInstallSignal` ve `CampaignClick` kayıtlarını tarayarak Meta Reklam Yöneticisi'nin
        aboneliği reklama tıklayan spesifik kullanıcıyla eşleştirmesi (attribution matching) için gereken
        IP, User-Agent, `fbclid`, `fbc` (`fb.1.{click_ts_ms}.{fbclid}`), `app_version`, `anon_id` ve `advertiser_id`
        bilgilerini çözümler.
        """
        ctx: Dict[str, Any] = {
            "app_version": None,
            "client_ip_address": (client_ip or "").strip() or None,
            "client_user_agent": (client_ua or "").strip()[:512] or None,
            "fbclid": None,
            "fbc": None,
            "anon_id": (anon_id or "").strip()[:128] or None,
            "advertiser_id": (advertiser_id or "").strip()[:128] or None,
            "matched_channel": None,
        }
        try:
            dev_uid = (device_uid or "").strip()
            if not dev_uid and subscriber_id:
                clean_sub = subscriber_id.replace("RC_T0_", "").strip()
                l_row = (
                    db.query(SubscriberLedger)
                    .filter(
                        SubscriberLedger.subscriber_id.in_([subscriber_id.strip(), clean_sub, f"RC_T0_{clean_sub}"])
                    )
                    .first()
                )
                if l_row and l_row.device_uid:
                    dev_uid = l_row.device_uid.strip()

            if dev_uid:
                sigs = (
                    db.query(AppInstallSignal)
                    .filter(AppInstallSignal.device_uid == dev_uid)
                    .order_by(AppInstallSignal.id.desc())
                    .limit(10)
                    .all()
                )
                matched_click_id = None
                for s in sigs:
                    if not ctx["app_version"] and s.app_version:
                        ctx["app_version"] = s.app_version
                    if not ctx["matched_channel"] and s.matched_channel:
                        ctx["matched_channel"] = s.matched_channel
                    if not matched_click_id and s.matched_click_id:
                        matched_click_id = s.matched_click_id
                    if not ctx["client_ip_address"] and s.ip_masked:
                        raw_ip_part = str(s.ip_masked).split("|")[0].strip()
                        if raw_ip_part and "." in raw_ip_part and not raw_ip_part.endswith(".0"):
                            ctx["client_ip_address"] = raw_ip_part

                if matched_click_id:
                    clk = db.query(BridgeClick).filter(BridgeClick.id == matched_click_id).first()
                    if clk:
                        if clk.fbclid:
                            clean_fbclid = str(clk.fbclid).strip()
                            ctx["fbclid"] = clean_fbclid
                            clk_dt = clk.created_at or datetime.now(timezone.utc)
                            if clk_dt.tzinfo is None:
                                clk_dt = clk_dt.replace(tzinfo=timezone.utc)
                            clk_ms = int(clk_dt.timestamp() * 1000)
                            ctx["fbc"] = f"fb.1.{clk_ms}.{clean_fbclid}"
                        if not ctx["client_user_agent"] and clk.user_agent:
                            ctx["client_user_agent"] = str(clk.user_agent).strip()[:512]
                        if not ctx["client_ip_address"] and clk.ip_masked:
                            raw_clk_ip = str(clk.ip_masked).split("|")[0].strip()
                            if raw_clk_ip and "." in raw_clk_ip and not raw_clk_ip.endswith(".0"):
                                ctx["client_ip_address"] = raw_clk_ip
        except Exception as exc:
            logger.debug(f"resolve_subscriber_attribution_context non-fatal error: {exc}")
        return ctx

    @classmethod
    def send_meta_server_app_events(
        cls,
        *,
        sub_uid: str,
        order_id: str,
        platform_str: str,
        product_id: str,
        is_annual_prod: bool,
        is_free_trial: bool,
        is_intro_offer: bool,
        amount_local: float,
        currency_code: str,
        event_timestamp_sec: int,
        app_version: Optional[str] = None,
        client_ip_address: Optional[str] = None,
        client_user_agent: Optional[str] = None,
        fbclid: Optional[str] = None,
        fbc: Optional[str] = None,
        anon_id: Optional[str] = None,
        advertiser_id: Optional[str] = None,
        app_user_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Sunucu taraflı (Server-Side) Meta App Events CAPI köprüsü:
        - RevenueCat `INITIAL_PURCHASE` veya `/api/v1/analytics/subscriber-sync` geldiğinde istemci SDK'sının
          (iOS ATT reddi, SKAdNetwork tek yuva kısıtlaması veya ödeme sonrası uygulamanın hemen kapatılması nedeniyle)
          kaçırabileceği abonelik dönüşümlerini doğrudan Meta Graph API `/{META_APP_ID}/activities` uç noktasına bildirir.
        - Reklama tıklayan spesifik kullanıcıyla eşleşmesi (attribution matching & ad optimization) için mevcutsa
          `anon_id`, `advertiser_id`, `client_ip_address`, `client_user_agent`, `fbc` / `fbclid` ve `app_user_id` iletir.
        - İstemci tarafındaki `metaAppEvents.ts` ile aynı `fb_order_id` ve `_eventId` (`{order_id}_Subscribe`, `{order_id}_Purchase`)
          anahtarlarını gönderdiği için Meta Olay Yöneticisi çift sayım yapmadan tekilleştirir.
        """
        if not getattr(settings, "META_CAPI_ENABLED", True):
            return {"sent": False, "reason": "capi_disabled"}
        app_id = str(getattr(settings, "META_APP_ID", "") or "").strip()
        client_token = str(getattr(settings, "META_CLIENT_TOKEN", "") or "").strip()
        api_ver = str(getattr(settings, "META_GRAPH_API_VERSION", "v21.0") or "v21.0").strip()
        if not app_id or not client_token:
            return {"sent": False, "reason": "missing_credentials"}

        clean_ccy = (currency_code or "TRY").strip().upper()
        if len(clean_ccy) != 3:
            clean_ccy = "TRY"
        plan_str = "yearly" if is_annual_prod else "monthly"
        raw_order_norm = (order_id or sub_uid or f"{product_id}_{plan_str}").replace("RC_T0_", "").strip()
        if raw_order_norm.startswith("GPA."):
            raw_order_norm = raw_order_norm.split("..")[0]
        clean_order_id = raw_order_norm[:128]
        safe_ts = int(event_timestamp_sec) if event_timestamp_sec and event_timestamp_sec > 0 else int(datetime.now(timezone.utc).timestamp())
        safe_price = round(float(amount_local or 0.0), 2) if not is_free_trial else 0.0

        base_event_meta: Dict[str, Any] = {
            "_logTime": safe_ts,
            "fb_order_id": clean_order_id,
            "fb_currency": clean_ccy,
            "fb_content_id": product_id,
            "fb_content_type": "subscription",
            "subscription_plan": plan_str,
            "is_intro_offer": 1 if (is_intro_offer or is_free_trial) else 0,
            "is_free_trial": 1 if is_free_trial else 0,
        }
        if fbc:
            base_event_meta["fbc"] = str(fbc).strip()[:255]
        if fbclid:
            base_event_meta["fbclid"] = str(fbclid).strip()[:255]

        custom_events: List[Dict[str, Any]] = []
        if is_free_trial or safe_price <= 0.0:
            custom_events.append({
                **base_event_meta,
                "_eventName": "StartTrial",
                "_valueToSum": 0.0,
                "_eventId": f"{clean_order_id}_StartTrial",
                "event_id": f"{clean_order_id}_StartTrial",
            })
            custom_events.append({
                **base_event_meta,
                "_eventName": "Subscribe",
                "_valueToSum": 0.0,
                "_eventId": f"{clean_order_id}_Subscribe",
                "event_id": f"{clean_order_id}_Subscribe",
            })
        else:
            custom_events.append({
                **base_event_meta,
                "_eventName": "Subscribe",
                "_valueToSum": safe_price,
                "_eventId": f"{clean_order_id}_Subscribe",
                "event_id": f"{clean_order_id}_Subscribe",
            })
            custom_events.append({
                **base_event_meta,
                "_eventName": "fb_mobile_purchase",
                "_valueToSum": safe_price,
                "_eventId": f"{clean_order_id}_Purchase",
                "event_id": f"{clean_order_id}_Purchase",
            })

        ver_str = (app_version or "4.58.21").strip() or "4.58.21"
        is_android = platform_str == "android"
        extinfo_list = [
            "a2" if is_android else "i2",
            "com.levitas.misilbaby",
            "77",
            ver_str,
            "14" if is_android else "17.4",
            "Android" if is_android else "iPhone15,2",
            "tr_TR",
            "GMT+3",
            "",
            "1080" if is_android else "393",
            "2400" if is_android else "852",
            "3.00",
            8 if is_android else 6,
            64,
            32,
            "Europe/Istanbul",
        ]

        has_adv_id = bool(advertiser_id and str(advertiser_id).strip() and not str(advertiser_id).startswith("00000000"))
        form_payload: Dict[str, str] = {
            "access_token": f"{app_id}|{client_token}",
            "event": "CUSTOM_APP_EVENTS",
            "advertiser_tracking_enabled": "1" if (is_android or has_adv_id) else "0",
            "application_tracking_enabled": "1",
            "extinfo": json.dumps(extinfo_list),
            "custom_events": json.dumps(custom_events),
        }
        if anon_id and str(anon_id).strip():
            clean_anon = str(anon_id).strip()[:128]
            form_payload["anon_id"] = clean_anon if clean_anon.startswith("XZ") else f"XZ{clean_anon}"
        if has_adv_id:
            form_payload["advertiser_id"] = str(advertiser_id).strip()[:128]
        if app_user_id and str(app_user_id).strip():
            form_payload["app_user_id"] = str(app_user_id).strip()[:128]
        if client_ip_address and str(client_ip_address).strip() and str(client_ip_address).strip() not in ("127.0.0.1", "0.0.0.0", "localhost", "testclient"):
            form_payload["client_ip_address"] = str(client_ip_address).strip()[:64]
        if client_user_agent and str(client_user_agent).strip():
            form_payload["client_user_agent"] = str(client_user_agent).strip()[:512]

        url = f"https://graph.facebook.com/{api_ver}/{app_id}/activities"
        encoded_data = urllib.parse.urlencode(form_payload).encode("utf-8")
        req = urllib.request.Request(url, data=encoded_data, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=1.5) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
                return {
                    "sent": resp.status == 200,
                    "http_status": resp.status,
                    "events": [e["_eventName"] for e in custom_events],
                    "order_id": clean_order_id,
                    "response": raw_body[:200],
                }
        except Exception as exc:
            logger.warning(f"Meta CAPI server event dispatch failed for sub_uid={sub_uid}: {exc}")
            return {"sent": False, "reason": str(exc)[:160], "order_id": clean_order_id}

    @classmethod
    def process_revenuecat_webhook(
        cls, db: Session, payload: Dict[str, Any], auth_header: Optional[str]
    ) -> Dict[str, Any]:
        """
        Verify webhook authorization header and process RevenueCat event types.
        Event types: INITIAL_PURCHASE, RENEWAL, CANCELLATION, EXPIRATION, PRODUCT_CHANGE
        """
        # Validate Webhook Authorization Secret (fail-closed in production if default secret was left unchanged)
        expected_secret = (settings.REVENUECAT_WEBHOOK_SECRET or "").strip()
        is_prod_env = settings.ENVIRONMENT.strip().lower() == "production"
        if is_prod_env and expected_secret in ("", "rc_webhook_secret_example_key"):
            logger.error("RevenueCat webhook rejected: REVENUECAT_WEBHOOK_SECRET is not configured in production.")
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Webhook secret is not configured on server.",
            )
        if expected_secret:
            if not auth_header or (auth_header != expected_secret and auth_header != f"Bearer {expected_secret}"):
                logger.warning("Unauthorized RevenueCat webhook attempt")
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid RevenueCat webhook secret authorization."
                )

        event_data = payload.get("event", {})
        event_type = event_data.get("type")
        app_user_id = event_data.get("app_user_id") or event_data.get("original_app_user_id")
        raw_product_id = str(event_data.get("new_product_id") or event_data.get("product_id") or "")
        product_id = raw_product_id.split(":")[0].strip() if ":" in raw_product_id else raw_product_id.strip()
        store_raw = str(event_data.get("store") or "").upper()
        period_type = str(event_data.get("period_type") or "NORMAL").upper()
        country_code = str(event_data.get("country_code") or "TR").upper()
        currency_code = str(event_data.get("currency") or "TRY").upper()
        price_usd_raw = float(event_data.get("price") or 0.0)
        price_in_purchased_currency = float(
            event_data.get("price_in_purchased_currency")
            if event_data.get("price_in_purchased_currency") is not None
            else price_usd_raw
        )
        fx_rates = {
            "TRY": 1.0,
            "EUR": 37.50,
            "USD": 34.50,
            "GBP": 43.50,
            "AUD": 22.50,
            "CAD": 25.00,
            "CHF": 39.50,
            "PLN": 8.70,
            "RON": 7.55,
            "BRL": 6.00,
            "MXN": 1.72,
            "INR": 0.41,
            "AED": 9.40,
            "SAR": 9.20,
            "AZN": 20.30,
            "GEL": 12.60,
            "CZK": 1.48,
            "UAH": 0.83,
            "HUF": 0.094,
            "KZT": 0.070,
            "UZS": 0.0027,
            "PHP": 0.59,
            "EGP": 0.70,
            "PKR": 0.124,
            "IDR": 0.0022,
            "COP": 0.0080,
        }
        if currency_code in fx_rates:
            price_in_try = round(price_in_purchased_currency * fx_rates[currency_code], 2)
        elif price_usd_raw != 0.0:
            price_in_try = round(price_usd_raw * fx_rates["USD"], 2)
        else:
            price_in_try = round(price_in_purchased_currency, 2)
        try:
            from app.api.v1.endpoints.analytics import get_dynamic_proceeds_ratio
            default_takehome = get_dynamic_proceeds_ratio("android" if "PLAY" in store_raw else "ios")
        except Exception:
            default_takehome = 0.727 if "PLAY" in store_raw else 0.55417
        takehome_pct = float(event_data.get("takehome_percentage") or default_takehome)
        if takehome_pct > 1.0:
            takehome_pct = takehome_pct / 100.0

        logger.info(f"Processing RevenueCat event {event_type} for user_id={app_user_id} store={store_raw} product={product_id}")

        if not app_user_id:
            return {"status": "ignored", "reason": "No app_user_id in payload"}

        pid_low = product_id.lower().strip()
        is_annual_prod = (
            "yearly" in pid_low
            or "annual" in pid_low
            or pid_low in ("misil", "6809228257")
            or pid_low.startswith("misil:")
        )
        platform_str = "android" if ("PLAY" in store_raw or pid_low in ("misil", "misilaylik") or pid_low.startswith("misil")) and not pid_low.startswith("misil_") else "ios"
        if "APP_STORE" in store_raw or "MAC_APP_STORE" in store_raw:
            platform_str = "ios"
        elif "PLAY_STORE" in store_raw:
            platform_str = "android"

        # Upsert SubscriberLedger & SubscriptionLifecycleEvent for Founder Dashboard (even for anonymous users)
        try:
            raw_sub_uid = str(event_data.get("original_transaction_id") or event_data.get("transaction_id") or app_user_id).strip()
            sub_uid = (raw_sub_uid.split("..")[0] if raw_sub_uid.startswith("GPA.") else raw_sub_uid)[:128]
            now_dt = datetime.now(timezone.utc)
            purchased_ms = event_data.get("purchased_at_ms")
            exp_ms = event_data.get("expiration_at_ms")
            start_dt = datetime.fromtimestamp(float(purchased_ms) / 1000.0, tz=timezone.utc) if purchased_ms else now_dt
            presented_off_low = str(event_data.get("presented_offering_id") or "").lower()
            is_explicit_7d_trial = (
                "7d" in pid_low
                or "7day" in pid_low
                or "1w" in pid_low
                or "7d" in presented_off_low
                or "freeytrial" in presented_off_low
                or "3daystrial" in presented_off_low
            )
            is_explicit_1m_trial = (
                "trial" in pid_low
                or "free" in pid_low
                or "free" in presented_off_low
                or "group_b" in presented_off_low
                or "variant_b" in presented_off_low
                or "1m" in presented_off_low
                or "30d" in presented_off_low
            )
            is_group_b_campaign_active = False
            if period_type == "TRIAL" and not exp_ms and not is_explicit_7d_trial and not is_explicit_1m_trial and not is_annual_prod:
                try:
                    from app.db.models import StoreSyncState
                    ab_st = (
                        db.query(StoreSyncState)
                        .filter(StoreSyncState.state_key == "ab_intro_campaign_mode_state")
                        .first()
                    )
                    ab_snap = (ab_st.snapshot_json or {}) if (ab_st and isinstance(ab_st.snapshot_json, dict)) else {}
                    plat_mode_key = "android_active_mode" if platform_str == "android" else "ios_active_mode"
                    is_group_b_campaign_active = str(
                        ab_snap.get(plat_mode_key) or ab_snap.get("active_mode") or ""
                    ).strip().lower() in ("group_b", "ab_split_50_50")
                except Exception:
                    is_group_b_campaign_active = False
            is_1m_trial_sku = bool(
                not is_explicit_7d_trial
                and (is_explicit_1m_trial or is_group_b_campaign_active)
            )
            exp_dt = (
                datetime.fromtimestamp(float(exp_ms) / 1000.0, tz=timezone.utc)
                if exp_ms
                else (start_dt + timedelta(days=(30 if is_1m_trial_sku else 7) if period_type == "TRIAL" else (365 if is_annual_prod else 30)))
            )
            start_str = start_dt.strftime("%Y-%m-%d")
            exp_str = exp_dt.strftime("%Y-%m-%d")

            std_catalog_by_ccy = {
                "TRY": (149.99, 599.99),
                "CHF": (5.00, 25.00),
                "EUR": (4.99, 29.99),
                "USD": (4.99, 24.99),
                "GBP": (4.99, 24.99),
                "CAD": (6.99, 34.99),
                "AUD": (7.99, 39.99),
                "PLN": (14.99, 69.99),
                "RON": (14.99, 69.99),
                "BRL": (14.90, 59.90),
                "MXN": (49.00, 249.00),
                "INR": (149.00, 699.00),
                "AED": (17.99, 89.99),
                "SAR": (19.99, 99.99),
                "AZN": (4.29, 21.99),
                "KZT": (1290.00, 5990.00),
                "UZS": (31900.00, 149000.00),
            }
            if currency_code in std_catalog_by_ccy and currency_code in fx_rates:
                m_std_local, y_std_local = std_catalog_by_ccy[currency_code]
                exp_gross = round((y_std_local if is_annual_prod else m_std_local) * fx_rates[currency_code], 2)
            elif price_in_try > 0 and not (
                not is_annual_prod and period_type in ("INTRO", "INTRODUCTORY")
            ):
                exp_gross = price_in_try
            elif price_in_try > 0:
                exp_gross = 149.99 if currency_code == "TRY" else round(price_in_try * 3.0, 2)
            else:
                exp_gross = 599.99 if is_annual_prod else 149.99
            try:
                from app.api.v1.endpoints.analytics import get_dynamic_proceeds_ratio
                plat_ratio = get_dynamic_proceeds_ratio(platform_str)
            except Exception:
                plat_ratio = 0.727 if platform_str == "android" else 0.55417
            exp_net = round(exp_gross * (takehome_pct if 0.45 <= takehome_pct <= 0.90 else plat_ratio), 2)

            cancel_reason = str(event_data.get("cancel_reason") or "").upper()
            is_refund = event_type == "CANCELLATION" and (
                cancel_reason == "CUSTOMER_SUPPORT" or price_in_purchased_currency < 0
            )
            is_intro_paid = bool(
                not is_annual_prod
                and price_in_purchased_currency > 0.0
                and period_type in ("INTRO", "INTRODUCTORY")
            )

            ledger_row = db.query(SubscriberLedger).filter(SubscriberLedger.subscriber_id == sub_uid).first()
            if not ledger_row and app_user_id:
                raw_auid = str(app_user_id).strip()[:128]
                stripped_auid = raw_auid.lstrip("$")[:128]
                candidate_sids = [s for s in {raw_auid, stripped_auid, f"RC_T0_{sub_uid}"[:128]} if s and s != sub_uid]
                from sqlalchemy import or_ as sa_or
                shadow_row = (
                    db.query(SubscriberLedger)
                    .filter(
                        SubscriberLedger.platform == platform_str,
                        sa_or(
                            SubscriberLedger.subscriber_id.in_(candidate_sids),
                            SubscriberLedger.rc_app_user_id.in_([raw_auid, stripped_auid]),
                        ),
                    )
                    .order_by(SubscriberLedger.id.asc())
                    .first()
                )
                if shadow_row is not None:
                    # Eğer resmi sub_uid henüz yoksa gölge satırın subscriber_id değerini resmi sub_uid'ye (örn. GPA.xxxx) terfi ettir
                    shadow_row.subscriber_id = sub_uid
                    ledger_row = shadow_row
            already_paid_row = bool(ledger_row and ledger_row.status == "paid_active" and (ledger_row.customer_price_try or 0.0) > 0)

            if event_type == "EXPIRATION":
                ledger_status = "cancelled"
                auto_renew = False
            elif event_type == "CANCELLATION":
                if already_paid_row and not is_refund and exp_dt > now_dt:
                    ledger_status = "paid_active"
                    auto_renew = False
                else:
                    ledger_status = "cancelled"
                    auto_renew = False
            elif period_type == "PROMOTIONAL" and price_in_purchased_currency <= 0.0:
                ledger_status = "offer_code_trial"
                auto_renew = True
            elif period_type == "TRIAL" or (price_in_purchased_currency <= 0.0 and event_type == "INITIAL_PURCHASE"):
                ledger_status = "intro_free_trial"
                auto_renew = True
            else:
                ledger_status = "paid_active"
                auto_renew = True

            realized_gross = (
                round(price_in_try, 2)
                if ledger_status == "paid_active" and price_in_try > 0
                else (exp_gross if ledger_status == "paid_active" and not already_paid_row else 0.0)
            )
            realized_net = round(realized_gross * takehome_pct, 2) if realized_gross > 0 else 0.0
            plan_lbl = (
                ("Mışıl Baby Yıllık VIP (Android)" if is_annual_prod else "Mışıl Baby Aylık VIP (Android)")
                if platform_str == "android"
                else ("Mışıl Yıllık VIP" if is_annual_prod else "Mışıl Aylık Esnek")
            )

            if ledger_status == "offer_code_trial":
                offer_type_val = "offer_code"
                offer_code_lbl = event_data.get("presented_offering_id")
            elif ledger_status == "intro_free_trial":
                trial_days_span = max(0, (exp_dt - start_dt).days)
                is_1m_free = (trial_days_span >= 20) if exp_ms else is_1m_trial_sku
                offer_type_val = "free_trial_1m" if is_1m_free else "intro_7d_trial"
                offer_code_lbl = "İlk Ay Ücretsiz Deneme" if is_1m_free else None
            elif is_intro_paid and ledger_status == "paid_active":
                offer_type_val = "intro_1m_discounted"
                offer_code_lbl = "İlk Ay İndirimli Başlangıç"
            elif ledger_row and ledger_row.offer_type == "intro_1m_discounted" and event_type in ("CANCELLATION", "EXPIRATION"):
                offer_type_val = "intro_1m_discounted"
                offer_code_lbl = ledger_row.offer_code_name
            else:
                offer_type_val = "standard_paid"
                offer_code_lbl = None

            prod_id_resolved = product_id or (
                "misil"
                if platform_str == "android" and is_annual_prod
                else ("misilaylik" if platform_str == "android" else ("misil_annual" if is_annual_prod else "misil_monthly"))
            )
            if not ledger_row:
                ledger_row = SubscriberLedger(
                    subscriber_id=sub_uid,
                    rc_app_user_id=str(app_user_id)[:128] if app_user_id else None,
                    platform=platform_str,
                    product_id=prod_id_resolved,
                    plan_label=plan_lbl,
                    status=ledger_status,
                    offer_type=offer_type_val,
                    offer_code_name=offer_code_lbl,
                    started_date=start_str,
                    converted_or_renewed_date=start_str,
                    maturity_or_renewal_date=exp_str,
                    customer_price_try=realized_gross,
                    developer_proceeds_try=realized_net,
                    expected_next_price_try=exp_gross if auto_renew else 0.0,
                    expected_next_proceeds_try=exp_net if auto_renew else 0.0,
                    country=country_code,
                    device_type="Android" if platform_str == "android" else "iPhone",
                    auto_renew_enabled=auto_renew,
                )
                db.add(ledger_row)
            else:
                # Out-of-order koruması: daha eski bir olayın daha yeni bir iptal/dönüşüm durumunu ezmesini engelle
                is_stale_event = bool(
                    ledger_row.converted_or_renewed_date
                    and start_str < ledger_row.converted_or_renewed_date
                    and ledger_row.status == "cancelled"
                    and event_type == "INITIAL_PURCHASE"
                )
                if not is_stale_event:
                    prev_conv_date = ledger_row.converted_or_renewed_date
                    if app_user_id:
                        ledger_row.rc_app_user_id = str(app_user_id)[:128]
                    ledger_row.platform = platform_str
                    ledger_row.product_id = prod_id_resolved
                    ledger_row.plan_label = plan_lbl
                    ledger_row.status = ledger_status
                    ledger_row.offer_type = offer_type_val
                    if offer_code_lbl:
                        ledger_row.offer_code_name = offer_code_lbl
                    ledger_row.auto_renew_enabled = auto_renew
                    ledger_row.converted_or_renewed_date = start_str
                    ledger_row.maturity_or_renewal_date = exp_str
                    if is_refund or (event_type == "INITIAL_PURCHASE" and ledger_status in ("intro_free_trial", "offer_code_trial")):
                        ledger_row.customer_price_try = 0.0
                        ledger_row.developer_proceeds_try = 0.0
                    elif realized_gross > 0 and event_type not in ("CANCELLATION", "EXPIRATION", "PRODUCT_CHANGE"):
                        if event_type == "RENEWAL" and prev_conv_date != start_str:
                            ledger_row.customer_price_try = round((ledger_row.customer_price_try or 0.0) + realized_gross, 2)
                            ledger_row.developer_proceeds_try = round((ledger_row.developer_proceeds_try or 0.0) + realized_net, 2)
                        elif event_type == "INITIAL_PURCHASE":
                            ledger_row.customer_price_try = realized_gross
                            ledger_row.developer_proceeds_try = realized_net
                        else:
                            ledger_row.customer_price_try = max(float(ledger_row.customer_price_try or 0.0), realized_gross)
                            ledger_row.developer_proceeds_try = max(float(ledger_row.developer_proceeds_try or 0.0), realized_net)
                    ledger_row.expected_next_price_try = exp_gross if auto_renew else 0.0
                    ledger_row.expected_next_proceeds_try = exp_net if auto_renew else 0.0

            # Kurucu Kokpiti _heal_ios_ledger_rows uyumu: iadesiz CANCELLATION'da :will_not_renew işareti bırak,
            # yeniden aktifleşmede (UNCANCELLATION / RENEWAL / INITIAL_PURCHASE) eski :will_not_renew kaydını temizle
            wnr_key = f"{sub_uid}:will_not_renew"[:128]
            if event_type == "CANCELLATION" and not is_refund and ledger_row.status == "paid_active":
                if not (
                    db.query(SubscriptionLifecycleEvent)
                    .filter(
                        SubscriptionLifecycleEvent.platform == platform_str,
                        SubscriptionLifecycleEvent.event_type == wnr_key,
                    )
                    .first()
                ):
                    db.add(
                        SubscriptionLifecycleEvent(
                            event_date=start_str,
                            platform=platform_str,
                            event_type=wnr_key,
                            product_id=prod_id_resolved,
                            plan_label=plan_lbl,
                            offer_code_name=ledger_row.offer_code_name,
                            country=country_code,
                            device_type="Android" if platform_str == "android" else "iPhone",
                            quantity=1,
                        )
                    )
            elif event_type in ("INITIAL_PURCHASE", "RENEWAL", "UNCANCELLATION", "PRODUCT_CHANGE"):
                db.query(SubscriptionLifecycleEvent).filter(
                    SubscriptionLifecycleEvent.platform == platform_str,
                    SubscriptionLifecycleEvent.event_type == wnr_key,
                ).delete(synchronize_session=False)

            evt_type_key = f"RC:{event_type}:{sub_uid}"[:128]
            if not (
                db.query(SubscriptionLifecycleEvent)
                .filter(
                    SubscriptionLifecycleEvent.event_date == start_str,
                    SubscriptionLifecycleEvent.event_type == evt_type_key,
                    SubscriptionLifecycleEvent.product_id == prod_id_resolved,
                )
                .first()
            ):
                db.add(
                    SubscriptionLifecycleEvent(
                        event_date=start_str,
                        platform=platform_str,
                        event_type=evt_type_key,
                        product_id=prod_id_resolved,
                        plan_label=plan_lbl,
                        offer_code_name=ledger_row.offer_code_name,
                        country=country_code,
                        device_type="Android" if platform_str == "android" else "iPhone",
                        quantity=1,
                    )
                )
            # Push-based FamilyGroup VIP senkronu: Kurucu aboneliği bittiğinde (EXPIRATION) veya iadeli iptalde
            # aile grubunun vip_active bayrağını anında düşür; yenileme/alım geldiğinde aktif tut.
            candidate_sub_ids = [s for s in {sub_uid, str(app_user_id).strip()} if s]
            if candidate_sub_ids:
                fam_rows = (
                    db.query(FamilyGroup)
                    .filter(FamilyGroup.vip_subscriber_id.in_(candidate_sub_ids))
                    .all()
                )
                for fg in fam_rows:
                    if ledger_status == "cancelled":
                        fg.vip_active = False
                        fg.vip_plan = "free"
                    elif ledger_status in ("paid_active", "offer_code_trial", "intro_free_trial"):
                        fg.vip_active = True
                        fg.vip_plan = "yearly" if is_annual_prod else "monthly"

            db.commit()
            try:
                from app.api.v1.endpoints.analytics import invalidate_analytics_summary_cache
                invalidate_analytics_summary_cache(mark_reconcile=True)
            except Exception:
                pass

            # Sunucu taraflı (Server-Side) Meta App Events CAPI bildirimi:
            # Yalnızca yeni abonelik başlangıcında (`INITIAL_PURCHASE`) ve aynı abone için tek seferlik ateşlenir.
            if event_type == "INITIAL_PURCHASE" and ledger_status in ("paid_active", "intro_free_trial", "offer_code_trial"):
                try:
                    base_capi_uid = sub_uid.replace("RC_T0_", "").strip()[:100]
                    capi_evt_key = f"META_CAPI:INITIAL_PURCHASE:{base_capi_uid}"[:128]
                    already_sent_capi = (
                        db.query(SubscriptionLifecycleEvent)
                        .filter(
                            SubscriptionLifecycleEvent.event_type.in_(
                                [capi_evt_key, f"META_CAPI:INITIAL_PURCHASE:{sub_uid}"[:128]]
                            )
                        )
                        .first()
                    )
                    if not already_sent_capi:
                        order_tx_clean = (base_capi_uid.split("..")[0] if base_capi_uid.startswith("GPA.") else base_capi_uid)[:128]
                        is_free_trial_capi = ledger_status in ("intro_free_trial", "offer_code_trial") or price_in_purchased_currency <= 0.0
                        local_amt = (
                            round(price_in_purchased_currency, 2)
                            if price_in_purchased_currency > 0.0
                            else 0.0
                        )
                        attr_ctx = cls.resolve_subscriber_attribution_context(
                            db,
                            device_uid=ledger_row.device_uid if ledger_row else None,
                            subscriber_id=sub_uid,
                        )
                        capi_res = cls.send_meta_server_app_events(
                            sub_uid=base_capi_uid,
                            order_id=order_tx_clean,
                            platform_str=platform_str,
                            product_id=prod_id_resolved,
                            is_annual_prod=is_annual_prod,
                            is_free_trial=is_free_trial_capi,
                            is_intro_offer=bool(is_intro_paid or is_free_trial_capi),
                            amount_local=local_amt,
                            currency_code=currency_code,
                            event_timestamp_sec=int(start_dt.timestamp()),
                            app_version=attr_ctx.get("app_version"),
                            client_ip_address=attr_ctx.get("client_ip_address"),
                            client_user_agent=attr_ctx.get("client_user_agent"),
                            fbclid=attr_ctx.get("fbclid"),
                            fbc=attr_ctx.get("fbc"),
                            anon_id=attr_ctx.get("anon_id"),
                            advertiser_id=attr_ctx.get("advertiser_id"),
                            app_user_id=str(app_user_id or "")[:128] or None,
                        )
                        if capi_res.get("sent"):
                            db.add(
                                SubscriptionLifecycleEvent(
                                    event_date=start_str,
                                    platform=platform_str,
                                    event_type=capi_evt_key,
                                    product_id=prod_id_resolved,
                                    plan_label=plan_lbl,
                                    offer_code_name=ledger_row.offer_code_name if ledger_row else None,
                                    country=country_code,
                                    device_type="Android" if platform_str == "android" else "iPhone",
                                    quantity=1,
                                )
                            )
                            db.commit()
                except Exception as capi_err:
                    db.rollback()
                    logger.warning(f"Meta CAPI post-commit hook non-fatal error for sub_uid={sub_uid}: {capi_err}")
        except Exception as ledger_err:
            db.rollback()
            logger.error(f"SubscriberLedger upsert failed inside RevenueCat webhook: {ledger_err}", exc_info=True)

        # Find user
        user = None
        if str(app_user_id).isdigit():
            user = db.query(User).filter(User.id == int(app_user_id)).first()
        if not user:
            user = db.query(User).filter(User.email == str(app_user_id)).first()

        if not user:
            logger.warning(f"User not found for RevenueCat webhook: {app_user_id} (SubscriberLedger updated)")
            return {"status": "user_not_found", "app_user_id": app_user_id, "ledger_synced": True}

        sub = db.query(Subscription).filter(Subscription.user_id == user.id).first()
        if not sub:
            sub = Subscription(user_id=user.id)
            db.add(sub)

        sub.provider_ref = event_data.get("original_transaction_id") or str(app_user_id)

        # Map product_id to Plan
        if is_annual_prod:
            sub.plan = SubscriptionPlan.YEARLY
        elif "weekly" in pid_low:
            sub.plan = SubscriptionPlan.WEEKLY
        elif "lifetime" in pid_low:
            sub.plan = SubscriptionPlan.LIFETIME
        else:
            sub.plan = SubscriptionPlan.MONTHLY

        # Update status and paid billing period end based on event type
        cancel_reason_u = str(event_data.get("cancel_reason") or "").upper()
        is_refund_u = event_type == "CANCELLATION" and (
            cancel_reason_u == "CUSTOMER_SUPPORT" or price_in_purchased_currency < 0
        )
        now_u = datetime.now(timezone.utc)
        exp_ms_u = event_data.get("expiration_at_ms")
        purchased_ms_u = event_data.get("purchased_at_ms")
        start_dt_u = datetime.fromtimestamp(float(purchased_ms_u) / 1000.0, tz=timezone.utc) if purchased_ms_u else now_u
        exp_dt_u = (
            datetime.fromtimestamp(float(exp_ms_u) / 1000.0, tz=timezone.utc)
            if exp_ms_u
            else (start_dt_u + timedelta(days=365 if is_annual_prod else 30))
        )

        if event_type in ["INITIAL_PURCHASE", "RENEWAL", "NON_RENEWING_PURCHASE", "UNCANCELLATION", "PRODUCT_CHANGE"]:
            sub.status = SubscriptionStatus.ACTIVE
            sub.current_period_end = exp_dt_u
            user.subscription_status = SubscriptionStatus.ACTIVE
        elif event_type == "CANCELLATION":
            if is_refund_u:
                sub.status = SubscriptionStatus.EXPIRED
                sub.current_period_end = now_u
                user.subscription_status = SubscriptionStatus.EXPIRED
            else:
                sub.status = SubscriptionStatus.CANCELLED
                sub.current_period_end = exp_dt_u
                user.subscription_status = (
                    SubscriptionStatus.CANCELLED if exp_dt_u > now_u else SubscriptionStatus.EXPIRED
                )
        elif event_type == "EXPIRATION":
            sub.status = SubscriptionStatus.EXPIRED
            sub.current_period_end = exp_dt_u
            user.subscription_status = SubscriptionStatus.EXPIRED
        elif event_type == "BILLING_ISSUE":
            sub.status = SubscriptionStatus.GRACE_PERIOD
            sub.current_period_end = exp_dt_u

        # Kullanıcı bazlı oluşturulmuş FamilyGroup kayıtlarını da anında senkronla
        is_sub_active_now = sub.status in (SubscriptionStatus.ACTIVE, SubscriptionStatus.GRACE_PERIOD) or (
            sub.status == SubscriptionStatus.CANCELLED and bool(sub.current_period_end and sub.current_period_end > now_u)
        )
        owner_fams = db.query(FamilyGroup).filter(FamilyGroup.created_by_user_id == user.id).all()
        for fg in owner_fams:
            fg.vip_active = is_sub_active_now
            fg.vip_plan = ("yearly" if is_annual_prod else "monthly") if is_sub_active_now else "free"

        db.commit()
        try:
            from app.api.v1.endpoints.analytics import invalidate_analytics_summary_cache
            invalidate_analytics_summary_cache(mark_reconcile=True)
        except Exception:
            pass
        return {"status": "success", "event_type": event_type, "user_id": user.id}
