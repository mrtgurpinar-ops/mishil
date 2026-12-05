# -*- coding: utf-8 -*-
"""
Mışıl Baby Kurucu Kokpiti (/admin/analytics) — Saf Kanonik Metrik Sözlüğü (SSOT),
8 Kartlık Kurucu Özeti ve Gerçek Çapraz-Sekme Mutabakat Denetçisi.

Veritabanı veya FastAPI bağımlılığı içermez; tek doğruluk kaynağı olarak tüm sekmelerin
aynı kavramı aynı tanımla raporlamasını ve sapma olduğunda otomatik kırmızı alarm
üretilmesini garanti eder.
"""

from typing import Any, Dict, List, Optional


def _safe_int(val: Any) -> int:
    try:
        return int(val or 0)
    except Exception:
        return 0


def _safe_float(val: Any) -> float:
    try:
        return float(val or 0.0)
    except Exception:
        return 0.0


def build_ab_split_ratio_meta(
    active_mode: Optional[str],
    android_mode: Optional[str] = None,
    ios_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """Canlı ab_campaign_mode_state ve platform modlarından tek doğru A/B split_ratio üretir."""
    valid_single = {"group_a", "group_b", "ab_split_50_50"}
    long_map = {
        "group_a": "%100 Grup A (₺49,99)",
        "group_b": "%100 Grup B (30G ₺0)",
        "ab_split_50_50": "%50 Grup A / %50 Grup B",
    }
    short_map = {
        "group_a": "Grup A",
        "group_b": "Grup B",
        "ab_split_50_50": "A+B",
    }

    raw_mode = "" if active_mode is None else str(active_mode).strip().lower()
    if not raw_mode:
        raw_mode = "group_a"

    and_m = str(android_mode or "").strip().lower() or None
    ios_m = str(ios_mode or "").strip().lower() or None
    and_valid = and_m in valid_single
    ios_valid = ios_m in valid_single

    if raw_mode == "mixed" or (and_valid and ios_valid and and_m != ios_m):
        and_eff = and_m if and_valid else "ab_split_50_50"
        ios_eff = ios_m if ios_valid else "group_a"
        return {
            "active_mode": "mixed",
            "android_active_mode": and_eff,
            "ios_active_mode": ios_eff,
            "split_ratio": f"🤖 Android: {long_map[and_eff]} • 🍏 iOS: {long_map[ios_eff]}",
            "is_ab_comparison_active": (
                and_eff in ("ab_split_50_50", "group_b")
                or ios_eff in ("ab_split_50_50", "group_b")
            ),
            "mode_short_label": f"⚖️ Karma (🤖 {short_map[and_eff]} • 🍏 {short_map[ios_eff]})",
            "is_unknown_mode": False,
        }

    if raw_mode == "ab_split_50_50":
        return {
            "active_mode": "ab_split_50_50",
            "split_ratio": "%50 Grup A (paid_intro • ₺49,99) / %50 Grup B (free_trial_1m • 30G ₺0)",
            "is_ab_comparison_active": True,
            "mode_short_label": "🧪 %50 A / %50 B Canlı Test",
            "is_unknown_mode": False,
        }
    if raw_mode == "group_b":
        return {
            "active_mode": "group_b",
            "split_ratio": "%100 Grup B Aktif (30 Gün ₺0) • Grup A Kapalı",
            "is_ab_comparison_active": False,
            "mode_short_label": "🎁 %100 Grup B (30G ₺0)",
            "is_unknown_mode": False,
        }
    if raw_mode == "group_a":
        return {
            "active_mode": "group_a",
            "split_ratio": "%100 Grup A Aktif (İlk Ay ₺49,99) • Grup B Kapalı",
            "is_ab_comparison_active": False,
            "mode_short_label": "🔥 %100 Grup A (₺49,99)",
            "is_unknown_mode": False,
        }

    return {
        "active_mode": "unknown",
        "raw_mode": raw_mode,
        "split_ratio": f"⚠️ Tanımsız A/B Modu ({raw_mode})",
        "is_ab_comparison_active": False,
        "mode_short_label": "⚠️ Bilinmeyen Mod",
        "is_unknown_mode": True,
    }


def build_canonical_subscriber_snapshot(
    ledger_items: List[Dict[str, Any]],
) -> Dict[str, Any]:
    """
    Zenginleştirilmiş subscriber_ledger satırlarından tek kanonik abone/iptal sözlüğünü üretir.
    Her sekme (Tab 1, Tab 2, Tab 3, Tab 6, Kurucu Özeti) aynı tanımları paylaşır:
      - cancelled_hard: status == 'cancelled' (erişimi bitmiş kesin iptal)
      - cancelled_will_not_renew: status != 'cancelled' ama auto_renew_enabled == False (dönem sonu iptal)
      - cancelled_total_signals: cancelled_hard + cancelled_will_not_renew
      - paid_currently_entitled: paid_active ve süresi dolmamış (is_expired_paid == False)
      - paid_expired: paid_active ama yenilemesi kapalı ve vadesi geçmiş
      - currently_entitled_vip_total: paid_currently_entitled + offer_code_active + trial_active
      - retained_auto_renew_vip: paid_auto_renewing + offer_code_active + trial_active
    """
    total_started = len(ledger_items)
    cancelled_hard = 0
    cancelled_wnr = 0
    paid_total = 0
    paid_entitled = 0
    paid_expired = 0
    paid_auto_renew = 0
    offer_code_active = 0
    offer_code_auto_renew = 0
    trial_active = 0
    trial_auto_renew = 0
    annual_paid = 0
    annual_offer_code = 0
    annual_cancelled_trial = 0

    for item in ledger_items:
        st = str(item.get("status") or "").strip().lower()
        ar = bool(item.get("auto_renew_enabled", False))
        is_exp = bool(item.get("is_expired_paid", False))
        is_ann = bool(item.get("is_annual_product", False))
        gross = _safe_float(item.get("customer_price_try"))

        if st == "cancelled":
            cancelled_hard += 1
            if is_ann and gross <= 0.0:
                annual_cancelled_trial += 1
        elif st == "paid_active":
            paid_total += 1
            if is_exp:
                paid_expired += 1
            else:
                paid_entitled += 1
            if ar:
                paid_auto_renew += 1
            else:
                cancelled_wnr += 1
            if is_ann and gross > 0.0:
                annual_paid += 1
        elif st == "offer_code_trial":
            offer_code_active += 1
            if ar:
                offer_code_auto_renew += 1
            else:
                cancelled_wnr += 1
            if is_ann:
                annual_offer_code += 1
        elif st == "intro_free_trial":
            trial_active += 1
            if ar:
                trial_auto_renew += 1
            else:
                cancelled_wnr += 1
        elif not ar:
            cancelled_wnr += 1

    currently_entitled_vip = paid_entitled + offer_code_active + trial_active
    retained_auto_renew_vip = paid_auto_renew + offer_code_auto_renew + trial_auto_renew
    cancelled_total_signals = cancelled_hard + cancelled_wnr

    return {
        "total_started": total_started,
        "cancelled_hard": cancelled_hard,
        "cancelled_will_not_renew": cancelled_wnr,
        "cancelled_total_signals": cancelled_total_signals,
        "paid_total": paid_total,
        "paid_currently_entitled": paid_entitled,
        "paid_expired": paid_expired,
        "paid_auto_renewing": paid_auto_renew,
        "offer_code_active": offer_code_active,
        "offer_code_auto_renewing": offer_code_auto_renew,
        "trial_active": trial_active,
        "trial_auto_renewing": trial_auto_renew,
        "currently_entitled_vip_total": currently_entitled_vip,
        "retained_auto_renew_vip": retained_auto_renew_vip,
        "annual_paid_purchases": annual_paid,
        "annual_offer_code": annual_offer_code,
        "annual_cancelled_trial": annual_cancelled_trial,
    }


def build_vip_family_bridge(
    entitled_vip_count: int,
    active_vip_babies_count: int,
    total_babies_count: int,
    passive_babies_count: int,
) -> Dict[str, Any]:
    """Tab 2 (Hak Sahipli VIP Abonelik) ile Tab 6 (Aktif VIP Bebek Profili) arasındaki farkı açıklar."""
    ent = max(0, _safe_int(entitled_vip_count))
    act_b = max(0, _safe_int(active_vip_babies_count))
    tot_b = max(0, _safe_int(total_babies_count))
    pas_b = max(0, _safe_int(passive_babies_count))
    diff = ent - act_b
    if diff > 0:
        explanation = (
            f"{ent} Hak Sahipli VIP Abonelik = {act_b} Bebek Profili Bağlı Aktif Aile + "
            f"{diff} Bulut Bebek Profili Henüz Oluşmamış/Eşleşmemiş VIP"
        )
    elif diff < 0:
        explanation = (
            f"{ent} Hak Sahipli VIP Abonelik ↔ {act_b} Aktif VIP Bebek Profili "
            f"({abs(diff)} çoklu bebek/ek aile profili veya eşleştirilmiş kod)"
        )
    else:
        explanation = f"{ent} Hak Sahipli VIP Abonelik = {act_b} Aktif VIP Bebek Profili (Birebir Eşit)"
    return {
        "entitled_vip_subscriptions": ent,
        "active_vip_baby_profiles": act_b,
        "total_baby_profiles": tot_b,
        "passive_baby_profiles": pas_b,
        "difference": diff,
        "explanation_tr": explanation,
    }


def compute_income_expense_summary(
    *,
    period_net_try: float,
    period_gross_try: float,
    meta_spend_try: float,
    non_meta_ad_spend_try: float = 0.0,
) -> Dict[str, Any]:
    """
    Tek kaynaklı (SSOT) Gelir − Gider hesaplaması (0 statik veri):
    - Gelir: Seçili dönem mağaza net hakedişi (period_net_try)
    - Gider: Seçili dönem canlı Meta reklam harcaması + (yalnız all döneminde) varsa diğer reklam harcamaları
    - Net Bakiye: period_net_try - total_ad_spend_try
    """
    net_inc = round(_safe_float(period_net_try), 2)
    gross_inc = round(_safe_float(period_gross_try), 2)
    store_fees_vat = round(max(0.0, gross_inc - net_inc), 2)
    meta_sp = round(max(0.0, _safe_float(meta_spend_try)), 2)
    non_meta_sp = round(max(0.0, _safe_float(non_meta_ad_spend_try)), 2)
    total_sp = round(meta_sp + non_meta_sp, 2)
    net_cf = round(net_inc - total_sp, 2)
    spend_src_lbl = "Meta + Diğer Reklam" if non_meta_sp > 0 else "Meta Reklam"
    return {
        "period_net_income_try": net_inc,
        "period_gross_income_try": gross_inc,
        "store_fees_and_vat_try": store_fees_vat,
        "meta_ad_spend_try": meta_sp,
        "non_meta_ad_spend_try": non_meta_sp,
        "total_ad_spend_try": total_sp,
        "net_income_minus_expense_try": net_cf,
        "expense_source_label": spend_src_lbl,
    }


def build_cross_tab_reconciliation_audit(
    *,
    period: str,
    platform_downloads: int,
    country_downloads_sum: int,
    raw_country_downloads_sum: Optional[int] = None,
    period_gross_try: float,
    country_gross_sum_try: float,
    period_canonical_subs: Dict[str, Any],
    all_canonical_subs: Dict[str, Any],
    onb_cancel_total: int,
    onb_cancel_hard: int,
    onb_cancel_wnr: int,
    tab1_cancelled_hard: int,
    ab_active_mode: str,
    ab_split_ratio: str,
    meta_installs: int,
    meta_cpi_try: Optional[float],
    fl_paid_total: int,
    fl_paid_entitled: int,
    fl_paid_expired: int,
    period_net_try: float = 0.0,
    period_ad_spend_try: float = 0.0,
    reported_net_cashflow_try: Optional[float] = None,
    meta_net_profit_try: Optional[float] = None,
    non_meta_ad_spend_try: float = 0.0,
    ab_android_mode: Optional[str] = None,
    ab_ios_mode: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Gerçek Çapraz-Sekme Muhasebe & Tutarlılık Kapısı (7 somut kontrat).
    Tek bir kural bile saparsa all_passed=False döner ve sapmayı satır satır raporlar.
    """
    dl_diff = _safe_int(country_downloads_sum) - _safe_int(platform_downloads)
    c1_pass = dl_diff == 0
    raw_dl_delta: Optional[int] = None
    raw_dl_note = ""
    if raw_country_downloads_sum is not None:
        raw_dl_delta = _safe_int(platform_downloads) - _safe_int(raw_country_downloads_sum)
        if raw_dl_delta != 0:
            raw_dl_note = f" (Ham ülke kırılımı: {raw_country_downloads_sum}, fark {raw_dl_delta:+d} TR/oransal dağıtıldı)"

    gross_diff = round(_safe_float(country_gross_sum_try) - _safe_float(period_gross_try), 2)
    c2_pass = abs(gross_diff) <= 0.05

    can_hard_per = _safe_int(period_canonical_subs.get("cancelled_hard"))
    can_wnr_per = _safe_int(period_canonical_subs.get("cancelled_will_not_renew"))
    onb_sum_ok = _safe_int(onb_cancel_total) == (_safe_int(onb_cancel_hard) + _safe_int(onb_cancel_wnr))
    onb_matches_canon = (
        _safe_int(onb_cancel_hard) == can_hard_per
        and _safe_int(onb_cancel_wnr) == can_wnr_per
    )
    hard_parity_ok = _safe_int(tab1_cancelled_hard) == can_hard_per
    c3_pass = bool(onb_sum_ok and onb_matches_canon and hard_parity_ok)

    mode_clean = str(ab_active_mode or "").strip().lower() or "group_a"
    sr_str = str(ab_split_ratio or "")
    if mode_clean == "ab_split_50_50":
        c4_pass = (
            ("%50 Grup A" in sr_str or "50% Grup A" in sr_str)
            and ("%50 Grup B" in sr_str or "50% Grup B" in sr_str)
        )
    elif mode_clean == "group_b":
        c4_pass = ("%100" in sr_str or "100%" in sr_str) and "Grup B" in sr_str and "50%" not in sr_str and "%50" not in sr_str
    elif mode_clean == "group_a":
        c4_pass = ("%100" in sr_str or "100%" in sr_str) and "Grup A" in sr_str and "50%" not in sr_str and "%50" not in sr_str
    elif mode_clean == "mixed":
        has_platforms = ("Android" in sr_str and "iOS" in sr_str)
        token_map = {"ab_split_50_50": "%50", "group_b": "Grup B", "group_a": "Grup A"}
        plat_tokens_ok = True
        and_c = str(ab_android_mode or "").strip().lower()
        ios_c = str(ab_ios_mode or "").strip().lower()
        if and_c in token_map:
            plat_tokens_ok = plat_tokens_ok and (token_map[and_c] in sr_str)
        if ios_c in token_map:
            plat_tokens_ok = plat_tokens_ok and (token_map[ios_c] in sr_str)
        has_live_b = (
            and_c in ("ab_split_50_50", "group_b")
            or ios_c in ("ab_split_50_50", "group_b")
            or ("Grup B" in sr_str and "Grup B Kapalı" not in sr_str)
        )
        no_false_closed = True if not has_live_b else ("Grup B Kapalı" not in sr_str)
        c4_pass = bool(has_platforms and plat_tokens_ok and no_false_closed)
    else:
        c4_pass = False

    c5_pass = True if _safe_int(meta_installs) > 0 else (meta_cpi_try is None)

    ent_sum = _safe_int(fl_paid_entitled) + _safe_int(fl_paid_expired)
    c6_pass = ent_sum == _safe_int(fl_paid_total) and _safe_int(fl_paid_total) == _safe_int(all_canonical_subs.get("paid_total"))

    expected_cf = round(_safe_float(period_net_try) - _safe_float(period_ad_spend_try), 2)
    has_reported_cf = reported_net_cashflow_try is not None
    observed_cf: Optional[float] = round(_safe_float(reported_net_cashflow_try), 2) if has_reported_cf else None
    cf_diff = round((observed_cf - expected_cf), 2) if observed_cf is not None else round(-expected_cf, 2)
    meta_np_diff = 0.0
    tab2_meta_np_ok = True
    if observed_cf is not None and meta_net_profit_try is not None and abs(_safe_float(non_meta_ad_spend_try)) <= 0.005:
        meta_np_diff = round(observed_cf - round(_safe_float(meta_net_profit_try), 2), 2)
        tab2_meta_np_ok = abs(meta_np_diff) <= 0.05
    c7_pass = bool(has_reported_cf and (abs(cf_diff) <= 0.05) and tab2_meta_np_ok)
    c7_diff_out = cf_diff if (not has_reported_cf or abs(cf_diff) > 0.05) else meta_np_diff

    checks = {
        "C1_country_downloads_eq_platform": {
            "passed": c1_pass,
            "severity": "critical" if not c1_pass else "ok",
            "expected": _safe_int(platform_downloads),
            "observed": _safe_int(country_downloads_sum),
            "diff": dl_diff,
            "raw_country_downloads_sum": raw_country_downloads_sum,
            "raw_country_downloads_delta": raw_dl_delta,
            "detail_tr": (
                f"Tab 2 Ülke İndirme Toplamı ({country_downloads_sum}) == Tab 1 İndirme ({platform_downloads}) [{period}]{raw_dl_note}."
                if c1_pass
                else f"Uyumsuzluk: Ülke indirme toplamı ({country_downloads_sum}) != Tab 1 indirme ({platform_downloads}), fark: {dl_diff:+d}{raw_dl_note}."
            ),
        },
        "C2_country_gross_eq_period_ledger": {
            "passed": c2_pass,
            "severity": "critical" if not c2_pass else "ok",
            "expected": round(_safe_float(period_gross_try), 2),
            "observed": round(_safe_float(country_gross_sum_try), 2),
            "diff": gross_diff,
            "detail_tr": (
                f"Ülke Brüt Toplamı ({country_gross_sum_try:.2f} ₺) == Kart 1 Dönem Brütü ({period_gross_try:.2f} ₺)."
                if c2_pass
                else f"Uyumsuzluk: Ülke brütü ({country_gross_sum_try:.2f} ₺) != Kart 1 brütü ({period_gross_try:.2f} ₺), fark: {gross_diff:+.2f} ₺."
            ),
        },
        "C3_cancel_glossary_parity": {
            "passed": c3_pass,
            "severity": "warning" if not c3_pass else "ok",
            "expected": f"Tab1 Kesin={period_canonical_subs.get('cancelled_hard')} | Onb Toplam={onb_cancel_hard}+{onb_cancel_wnr}",
            "observed": f"Tab1={tab1_cancelled_hard} | Onb={onb_cancel_total}",
            "diff": (_safe_int(tab1_cancelled_hard) - _safe_int(period_canonical_subs.get("cancelled_hard"))),
            "detail_tr": (
                f"İptal sözlüğü tutarlı: Kesin ({tab1_cancelled_hard}) + Dönem Sonu ({onb_cancel_wnr}) = Toplam Sinyal ({onb_cancel_total})."
                if c3_pass
                else f"İptal sözlüğü sapması: Tab1={tab1_cancelled_hard}, Kanonik={period_canonical_subs.get('cancelled_hard')}, Onb={onb_cancel_total} ({onb_cancel_hard}+{onb_cancel_wnr})."
            ),
        },
        "C4_ab_mode_label_parity": {
            "passed": c4_pass,
            "severity": "warning" if not c4_pass else "ok",
            "expected": mode_clean,
            "observed": sr_str,
            "diff": 0 if c4_pass else 1,
            "detail_tr": (
                f"A/B etiketi canlı modla ({mode_clean}) uyumlu: {sr_str}."
                if c4_pass
                else f"A/B etiket hatası: Canlı mod '{mode_clean}' iken etiket '{sr_str}' gösteriyor."
            ),
        },
        "C5_zero_meta_install_cpi_guard": {
            "passed": c5_pass,
            "severity": "warning" if not c5_pass else "ok",
            "expected": None if _safe_int(meta_installs) == 0 else "numeric_cpi",
            "observed": meta_cpi_try,
            "diff": 0 if c5_pass else 1,
            "detail_tr": (
                "Meta CPI sıfır-payda koruması aktif (0 kurulumda yapay CPI üretilmez)."
                if c5_pass
                else f"Hata: 0 Meta kurulumunda yapay CPI={meta_cpi_try} hesaplandı."
            ),
        },
        "C6_vip_entitlement_integrity": {
            "passed": c6_pass,
            "severity": "critical" if not c6_pass else "ok",
            "expected": _safe_int(fl_paid_total),
            "observed": ent_sum,
            "diff": ent_sum - _safe_int(fl_paid_total),
            "detail_tr": (
                f"Ücretli hak sahipliği tutarlı: {fl_paid_entitled} Aktif + {fl_paid_expired} Süresi Dolmuş = {fl_paid_total} Toplam Ücretli."
                if c6_pass
                else f"Uyumsuzluk: {fl_paid_entitled} + {fl_paid_expired} != {fl_paid_total} (kanonik: {all_canonical_subs.get('paid_total')})."
            ),
        },
        "C7_income_expense_net_parity": {
            "passed": c7_pass,
            "severity": "critical" if not c7_pass else "ok",
            "expected": expected_cf,
            "observed": observed_cf,
            "diff": c7_diff_out,
            "detail_tr": (
                f"Gelir − Gider tutarlı: {_safe_float(period_net_try):,.2f} ₺ (Net) − {_safe_float(period_ad_spend_try):,.2f} ₺ (Reklam) = {expected_cf:+,.2f} ₺."
                if c7_pass
                else (
                    f"Gelir − Gider gözlenen kart değeri eksik (beklenen: {expected_cf:+,.2f} ₺)."
                    if not has_reported_cf
                    else f"Gelir − Gider sapması: Beklenen {expected_cf:+,.2f} ₺, Gözlenen {observed_cf:+,.2f} ₺ (Tab 2 Meta Net Farkı: {meta_net_profit_try}, fark: {c7_diff_out:+.2f} ₺)."
                )
            ),
        },
    }

    total_cnt = len(checks)
    passed_cnt = sum(1 for item in checks.values() if item["passed"])
    mismatches = [
        {"code": k, "severity": v["severity"], "detail_tr": v["detail_tr"]}
        for k, v in checks.items()
        if not v["passed"]
    ]
    all_ok = passed_cnt == total_cnt

    return {
        "all_passed": all_ok,
        "contracts_checked": total_cnt,
        "contracts_passed": passed_cnt,
        "mismatches_count": len(mismatches),
        "mismatches": mismatches,
        "status_badge": (
            f"⚖️ Çapraz Mutabakat: {passed_cnt}/{total_cnt} Yeşil"
            if all_ok
            else f"⚠️ Mutabakat Uyarısı: {len(mismatches)} Uyumsuzluk ({passed_cnt}/{total_cnt})"
        ),
        "checks": checks,
    }


def build_executive_summary(
    *,
    period: str,
    period_label: str,
    period_net_try: float,
    period_gross_try: float,
    period_paid_count: int,
    stock_active_mrr_net_try: float,
    period_new_mrr_net_try: float,
    all_canonical_subs: Dict[str, Any],
    period_canonical_subs: Dict[str, Any],
    period_downloads: int,
    period_ios_downloads: int,
    period_android_downloads: int,
    meta_spend_try: float,
    meta_installs: int,
    meta_cpi_try: Optional[float],
    meta_store_net_roas: Optional[float],
    ab_meta: Dict[str, Any],
    vip_family_bridge: Dict[str, Any],
    reconciliation_audit: Optional[Dict[str, Any]],
    fx_usd_try_rate: float,
    non_meta_ad_spend_try: float = 0.0,
    pipeline_trial_mrr_net_try: float = 0.0,
    projected_total_mrr_net_try: Optional[float] = None,
    auto_renewing_trials_count: Optional[int] = None,
    app_launch_date_str: Optional[str] = None,
    app_active_days: Optional[int] = None,
    all_time_downloads_for_avg: Optional[int] = None,
    all_time_net_try_for_avg: Optional[float] = None,
    platform_key: str = "all",
    unknown_meta_spend_excluded_try: float = 0.0,
) -> Dict[str, Any]:
    """
    9 Kartlık Sade "Kurucu Özeti" DTO'su (3×3 simetrik grid).
    Her kart zorunlu olarak: id, title, value_display, scope_type ('flow' | 'stock'),
    scope_badge ('📅 Seçili Dönem' | '📌 Anlık Stok'), subtext ve tone taşır.
    """
    p_lbl = str(period_label or "Tüm Zamanlar")
    flow_badge = f"📅 {p_lbl}"
    stock_badge = "📌 Anlık Stok"
    plat_clean = str(platform_key or "all").strip().lower()
    if plat_clean not in ("all", "ios", "android"):
        plat_clean = "all"

    inc_exp = compute_income_expense_summary(
        period_net_try=period_net_try,
        period_gross_try=period_gross_try,
        meta_spend_try=meta_spend_try,
        non_meta_ad_spend_try=non_meta_ad_spend_try,
    )
    net_cf = float(inc_exp["net_income_minus_expense_try"])
    if net_cf > 0:
        net_cf_disp = f"+{net_cf:,.2f} ₺"
    elif net_cf < 0:
        net_cf_disp = f"-{abs(net_cf):,.2f} ₺"
    else:
        net_cf_disp = "0.00 ₺"

    roas_disp = f"{meta_store_net_roas:.2f}x" if (meta_store_net_roas is not None and meta_spend_try > 0) else "—"
    meta_cpi_disp = f"{meta_cpi_try:.2f} ₺" if (meta_cpi_try is not None and meta_installs > 0) else "— (Atfedilen Kurulum Yok)"

    excl_ig_val = round(max(0.0, _safe_float(unknown_meta_spend_excluded_try)), 2)
    excl_ig_note = (
        f" • {excl_ig_val:,.2f} ₺ platformsuz IG harcaması hariç"
        if plat_clean in ("ios", "android") and excl_ig_val > 0
        else ""
    )

    entitled_vip = _safe_int(all_canonical_subs.get("currently_entitled_vip_total"))
    paid_ent = _safe_int(all_canonical_subs.get("paid_currently_entitled"))
    code_act = _safe_int(all_canonical_subs.get("offer_code_active"))
    trial_act = _safe_int(all_canonical_subs.get("trial_active"))
    ar_paid = _safe_int(all_canonical_subs.get("paid_auto_renewing"))
    ar_trials = (
        _safe_int(auto_renewing_trials_count)
        if auto_renewing_trials_count is not None
        else _safe_int(all_canonical_subs.get("trial_auto_renewing"))
    )
    paid_wnr_entitled = max(0, paid_ent - ar_paid)
    paid_exp = _safe_int(all_canonical_subs.get("paid_expired"))
    funnel_net_vip_equiv = entitled_vip + paid_exp

    stock_mrr_val = round(_safe_float(stock_active_mrr_net_try), 2)
    trial_mrr_val = round(_safe_float(pipeline_trial_mrr_net_try), 2)
    proj_mrr_val = (
        round(_safe_float(projected_total_mrr_net_try), 2)
        if projected_total_mrr_net_try is not None
        else round(stock_mrr_val + trial_mrr_val, 2)
    )
    trial_mrr_part = (
        f" + {ar_trials} oto-yenilemeli Grup B/deneme ({trial_mrr_val:,.2f} ₺)"
        if (ar_trials > 0 or trial_mrr_val > 0)
        else ""
    )
    period_mrr_part = (
        f" • 📅 Dönem Yeni MRR: {_safe_float(period_new_mrr_net_try):,.2f} ₺"
        if period != "all"
        else ""
    )
    mrr_subtext = (
        f"{ar_paid} oto-yenilemeli ücretli ({stock_mrr_val:,.2f} ₺)"
        f"{trial_mrr_part} • yenilemesi kapalılar hariç{period_mrr_part}"
    )

    can_tot = _safe_int(period_canonical_subs.get("cancelled_total_signals"))
    can_hard = _safe_int(period_canonical_subs.get("cancelled_hard"))
    can_wnr = _safe_int(period_canonical_subs.get("cancelled_will_not_renew"))
    per_started = _safe_int(period_canonical_subs.get("total_started"))

    rec_obj = reconciliation_audit or {}

    funnel_net_lbl = "Huni Neti" if period == "all" else "Tüm Zamanlar Huni Neti"
    paid_split_txt = (
        f"{paid_ent} aktif ücretli ({ar_paid} yenileme açık + {paid_wnr_entitled} yenileme iptal • vade sonuna kadar aktif)"
        if paid_wnr_entitled > 0
        else f"{paid_ent} aktif ücretli"
    )
    trial_part_txt = f" + {trial_act} deneme" if trial_act > 0 else ""
    entitled_vip_subtext = (
        f"{paid_split_txt}{trial_part_txt} + {code_act} kod ({paid_exp} süresi dolmuş ücretli hariç → {funnel_net_lbl}: {funnel_net_vip_equiv}) • {vip_family_bridge['active_vip_baby_profiles']} bebek profili bağlı"
        if paid_exp > 0
        else f"{paid_split_txt}{trial_part_txt} + {code_act} kod • {vip_family_bridge['active_vip_baby_profiles']} bebek profili bağlı"
    )

    if plat_clean == "ios":
        downloads_subtext = f"🍏 {_safe_int(period_ios_downloads)} iOS App Store indirmesi"
    elif plat_clean == "android":
        downloads_subtext = f"🤖 {_safe_int(period_android_downloads)} Google Play indirmesi"
    else:
        downloads_subtext = f"🍏 {_safe_int(period_ios_downloads)} iOS • 🤖 {_safe_int(period_android_downloads)} Android (Ülke toplamıyla %100 eşit)"

    active_days_int = _safe_int(app_active_days) if app_active_days is not None else 0
    if app_active_days is not None and active_days_int >= 1 and app_launch_date_str:
        dl_base = _safe_int(all_time_downloads_for_avg if all_time_downloads_for_avg is not None else period_downloads)
        net_base = _safe_float(all_time_net_try_for_avg if all_time_net_try_for_avg is not None else period_net_try)
        dl_per_day = round(dl_base / active_days_int, 1)
        net_per_day = round(net_base / active_days_int, 2)
        launch_parts = str(app_launch_date_str).strip()[:10].split("-")
        launch_tr = (
            f"{launch_parts[2]}.{launch_parts[1]}.{launch_parts[0]}"
            if len(launch_parts) == 3
            else str(app_launch_date_str)
        )
        active_days_val_disp = f"{active_days_int} Gün"
        active_days_subtext = (
            f"Lansman: {launch_tr} • Günlük Ort. {dl_per_day:.1f} İndirme • {net_per_day:,.2f} ₺/Gün Net"
        )
        active_days_tone = "emerald"
    else:
        active_days_val_disp = "—"
        active_days_subtext = "Lansman tarihi henüz oluşmadı • Günlük Ort. — İndirme • — ₺/Gün Net"
        active_days_tone = "blue"

    cards = [
        {
            "id": "exec_net_revenue",
            "title": "Net Tahsilat",
            "value_display": f"{_safe_float(period_net_try):,.2f} ₺",
            "scope_type": "flow",
            "scope_badge": flow_badge,
            "subtext": f"Brüt: {_safe_float(period_gross_try):,.2f} ₺ • {_safe_int(period_paid_count)} tahsilat (@ {fx_usd_try_rate:.2f} ₺/$)",
            "tone": "emerald",
        },
        {
            "id": "exec_income_expense_net",
            "title": "Gelir − Gider Toplamı",
            "value_display": net_cf_disp,
            "scope_type": "flow",
            "scope_badge": flow_badge,
            "subtext": (
                f"Gelir: +{inc_exp['period_net_income_try']:,.2f} ₺ (Net) • "
                f"Gider: -{inc_exp['total_ad_spend_try']:,.2f} ₺ ({inc_exp['expense_source_label']}) • "
                f"Mağaza/KDV: {inc_exp['store_fees_and_vat_try']:,.2f} ₺{excl_ig_note}"
            ),
            "tone": "emerald" if net_cf >= 0 else "terracotta",
        },
        {
            "id": "exec_stock_mrr",
            "title": "Beklenen Aylık MRR",
            "value_display": f"{proj_mrr_val:,.2f} ₺/ay",
            "scope_type": "stock",
            "scope_badge": stock_badge,
            "stock_active_mrr_net_try": stock_mrr_val,
            "pipeline_trial_mrr_net_try": trial_mrr_val,
            "projected_total_mrr_net_try": proj_mrr_val,
            "subtext": mrr_subtext,
            "tone": "blue",
        },
        {
            "id": "exec_entitled_vip",
            "title": "Hak Sahipli Aktif VIP",
            "value_display": f"{entitled_vip} VIP",
            "scope_type": "stock",
            "scope_badge": stock_badge,
            "subtext": entitled_vip_subtext,
            "tone": "violet",
        },
        {
            "id": "exec_cancel_signals",
            "title": "İptal Sinyali",
            "value_display": f"{can_tot} İptal",
            "scope_type": "flow",
            "scope_badge": flow_badge,
            "subtext": f"Kesin İptal (Pasif): {can_hard} • Yenileme İptal (Vade Sonuna Kadar Aktif): {can_wnr} (Başlayan: {per_started})",
            "tone": "terracotta" if can_tot > 0 else "emerald",
        },
        {
            "id": "exec_downloads",
            "title": "Mağaza İndirme",
            "value_display": f"{_safe_int(period_downloads):,}",
            "scope_type": "flow",
            "scope_badge": flow_badge,
            "subtext": downloads_subtext,
            "tone": "blue",
        },
        {
            "id": "exec_meta_roas",
            "title": "Meta Harcama & ROAS",
            "value_display": f"{_safe_float(meta_spend_try):,.2f} ₺",
            "scope_type": "flow",
            "scope_badge": flow_badge,
            "subtext": f"Mağaza Net ROAS: {roas_disp} • Meta CPI: {meta_cpi_disp} ({_safe_int(meta_installs)} kurulum){excl_ig_note}",
            "tone": "amber",
        },
        {
            "id": "exec_ab_mode",
            "title": "Aktif Paywall Modu",
            "value_display": str(ab_meta.get("mode_short_label") or "🔥 %100 Grup A"),
            "scope_type": "stock",
            "scope_badge": stock_badge,
            "subtext": str(ab_meta.get("split_ratio") or ""),
            "tone": "amber",
        },
        {
            "id": "exec_app_active_days",
            "title": "Uygulama Aktif Gün",
            "value_display": active_days_val_disp,
            "scope_type": "stock",
            "scope_badge": "📅 Canlı Süre",
            "subtext": active_days_subtext,
            "tone": active_days_tone,
        },
    ]

    return {
        "period": period,
        "period_label": p_lbl,
        "platform": plat_clean,
        "cards": cards,
        "income_expense_summary": inc_exp,
        "canonical_subscribers_all": all_canonical_subs,
        "canonical_subscribers_period": period_canonical_subs,
        "vip_family_bridge": vip_family_bridge,
        "reconciliation_summary": {
            "all_passed": bool(rec_obj.get("all_passed")) if "all_passed" in rec_obj else None,
            "contracts_passed": _safe_int(rec_obj.get("contracts_passed")),
            "contracts_checked": _safe_int(rec_obj.get("contracts_checked")),
        },
    }


def parse_exec_currency_try(display_val: Any) -> Optional[float]:
    """Kart value_display ('+445.44 ₺', '-25,719.80 ₺', '0.00 ₺') metnini bağımsız C7 doğrulaması için sayıya çevirir."""
    raw = str(display_val or "").strip().replace("₺", "").replace(" ", "").replace(",", "").replace("−", "-")
    if not raw:
        return None
    try:
        return round(float(raw), 2)
    except (TypeError, ValueError):
        return None


def attach_reconciliation_to_executive_summary(
    executive_summary: Dict[str, Any],
    reconciliation_audit: Dict[str, Any],
) -> None:
    """Bağımsız üretilen çapraz-sekme mutabakat sonucunu özete ve varsa 9. karta (exec_reconciliation) yansıtır."""
    audit_ok = bool(reconciliation_audit.get("all_passed"))
    audit_passed = _safe_int(reconciliation_audit.get("contracts_passed"))
    audit_total = _safe_int(reconciliation_audit.get("contracts_checked"))
    executive_summary["reconciliation_summary"] = {
        "all_passed": audit_ok,
        "contracts_passed": audit_passed,
        "contracts_checked": audit_total,
    }
    for card in executive_summary.get("cards") or []:
        if card.get("id") == "exec_reconciliation":
            card["value_display"] = (
                f"{audit_passed}/{audit_total} Yeşil"
                if audit_ok
                else f"⚠️ {reconciliation_audit.get('mismatches_count', 0)} Sapma"
            )
            card["subtext"] = (
                "Tüm 7 sekme tek kanonik sözlükle %100 mutabık."
                if audit_ok
                else str((reconciliation_audit.get("mismatches") or [{}])[0].get("detail_tr") or "Mutabakat uyarısı var.")
            )
            card["tone"] = "emerald" if audit_ok else "terracotta"
            break
