from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints.analytics import (
    get_resilient_analytics_summary,
    invalidate_analytics_summary_cache,
)
from app.db.base import get_db
from app.db.models import (
    AppInstallSignal,
    Base,
    MetaAdDailyMetric,
    StoreDailyMetric,
    StoreSyncState,
    SubscriberLedger,
    SubscriptionLifecycleEvent,
)
from app.main import app
from app.services.cockpit_metrics import (
    build_ab_split_ratio_meta,
    build_canonical_subscriber_snapshot,
    build_cross_tab_reconciliation_audit,
)


def _make_memory_session():
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=eng)
    SessionCls = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    return eng, SessionCls


def _tr_dates():
    now_tr = datetime.now(timezone.utc) + timedelta(hours=3)
    today = now_tr.strftime("%Y-%m-%d")
    yesterday = (now_tr - timedelta(days=1)).strftime("%Y-%m-%d")
    two_days_ago = (now_tr - timedelta(days=2)).strftime("%Y-%m-%d")
    twenty_days_ago = (now_tr - timedelta(days=20)).strftime("%Y-%m-%d")
    thirty_later = (now_tr + timedelta(days=30)).strftime("%Y-%m-%d")
    return today, yesterday, two_days_ago, twenty_days_ago, thirty_later


def test_country_downloads_match_platform_downloads_across_all_4_periods():
    """
    C1 Regresyon Koruması (379/404/653 bug fix):
    Apple tüm zamanlar ülke indirmeleri (375) artık dönemlik Android indirmeleriyle toplanmamalı;
    all, 7d, yesterday ve today dönemlerinin TAMAMINDA sum(country.downloads) == platform_split.all.downloads
    eşitliği %100 sağlanmalıdır.
    """
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        today, yesterday, two_days_ago, twenty_days_ago, _ = _tr_dates()

        db.add(
            StoreSyncState(
                state_key="primary_store_baseline",
                snapshot_json={
                    "apple_latest_report_date": yesterday,
                    "apple_downloads_by_country": [
                        {"code": "TR", "flag": "🇹🇷", "name": "Türkiye", "count": 365},
                        {"code": "DE", "flag": "🇩🇪", "name": "Almanya", "count": 10},
                    ],
                    "apple_country_downloads_by_date": {
                        twenty_days_ago: {"TR": 355, "DE": 10},
                        yesterday: {"TR": 10},
                    },
                },
            )
        )
        db.add_all([
            StoreDailyMetric(metric_date=twenty_days_ago, platform="ios", impressions=1000, page_views=200, downloads_total=365),
            StoreDailyMetric(metric_date=yesterday, platform="ios", impressions=100, page_views=25, downloads_total=10),
            StoreDailyMetric(metric_date=twenty_days_ago, platform="android", impressions=500, page_views=100, downloads_total=50),
            StoreDailyMetric(metric_date=yesterday, platform="android", impressions=80, page_views=20, downloads_total=29),
            StoreDailyMetric(metric_date=today, platform="android", impressions=20, page_views=5, downloads_total=4),
        ])
        db.commit()

        invalidate_analytics_summary_cache(mark_reconcile=False)
        for per in ("all", "7d", "yesterday", "today"):
            s = get_resilient_analytics_summary(db, period=per, use_cache=False)
            plat_dl = int(s["platform_split"]["all"]["downloads"])
            country_dl = sum(int(c["downloads"]) for c in s["financial_ledger"]["country_revenue_breakdown"])
            assert country_dl == plat_dl, f"Period {per}: country_dl={country_dl} != plat_dl={plat_dl}"
            assert s["cross_tab_reconciliation_audit"]["checks"]["C1_country_downloads_eq_platform"]["passed"] is True
            assert s["cross_tab_reconciliation_audit"]["all_passed"] is True

        # Bugün iOS=0, Android=4 iken ülke toplamı 379 değil tam 4 olmalı!
        s_today = get_resilient_analytics_summary(db, period="today", use_cache=False)
        assert s_today["platform_split"]["all"]["downloads"] == 4
        assert sum(int(c["downloads"]) for c in s_today["financial_ledger"]["country_revenue_breakdown"]) == 4
    finally:
        db.close()


def test_ab_split_ratio_reflects_live_active_mode_dynamically():
    """
    C4 Regresyon Koruması: ab_experiment.split_ratio artık hardcoded '50% Grup A / 50% Grup B'
    olmamalı; canlı active_mode ('group_a', 'group_b', 'ab_split_50_50') ile birebir uyumlu olmalıdır.
    """
    m_a = build_ab_split_ratio_meta("group_a")
    assert "%100 Grup A" in m_a["split_ratio"]
    assert "50%" not in m_a["split_ratio"]
    assert m_a["is_ab_comparison_active"] is False

    m_b = build_ab_split_ratio_meta("group_b")
    assert "%100 Grup B" in m_b["split_ratio"]
    assert "50%" not in m_b["split_ratio"]
    assert m_b["is_ab_comparison_active"] is False

    m_ab = build_ab_split_ratio_meta("ab_split_50_50")
    assert "%50 Grup A" in m_ab["split_ratio"] and "%50 Grup B" in m_ab["split_ratio"]
    assert m_ab["is_ab_comparison_active"] is True

    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        db.add(
            StoreSyncState(
                state_key="ab_intro_campaign_mode",
                snapshot_json={"active_mode": "group_a"},
            )
        )
        db.commit()
        invalidate_analytics_summary_cache(mark_reconcile=False)
        s = get_resilient_analytics_summary(db, period="all", use_cache=False)
        assert "%100 Grup A" in s["ab_experiment"]["split_ratio"]
        assert "50%" not in s["ab_experiment"]["split_ratio"]
        assert s["cross_tab_reconciliation_audit"]["checks"]["C4_ab_mode_label_parity"]["passed"] is True
    finally:
        db.close()


def test_cross_tab_reconciliation_audit_detects_real_drift():
    """
    Sahte yeşil rozet koruması: Gerçek bir çapraz-sekme sapması enjekte edildiğinde
    build_cross_tab_reconciliation_audit() mutlaka all_passed=False ve ilgili kontrat kodunu döndürmelidir.
    """
    canon = build_canonical_subscriber_snapshot([
        {"status": "paid_active", "auto_renew_enabled": True, "is_expired_paid": False, "is_annual_product": False, "customer_price_try": 49.99},
        {"status": "paid_active", "auto_renew_enabled": False, "is_expired_paid": True, "is_annual_product": False, "customer_price_try": 149.99},
        {"status": "offer_code_trial", "auto_renew_enabled": False, "is_expired_paid": False, "is_annual_product": True, "customer_price_try": 0.0},
        {"status": "intro_free_trial", "auto_renew_enabled": False, "is_expired_paid": False, "is_annual_product": False, "customer_price_try": 0.0},
        {"status": "cancelled", "auto_renew_enabled": False, "is_expired_paid": False, "is_annual_product": True, "customer_price_try": 0.0},
    ])
    # status=='cancelled' ve is_expired_paid==True erişimi bitmiş kesin iptal/süresi dolan; offer_code/trial auto_renew=False olanlar hâlâ hak sahibi + dönem sonu iptaldir!
    assert canon["cancelled_hard"] == 2
    assert canon["cancelled_will_not_renew"] == 2
    assert canon["cancelled_total_signals"] == 4
    assert canon["paid_currently_entitled"] == 1
    assert canon["paid_expired"] == 1
    assert canon["offer_code_active"] == 1
    assert canon["trial_active"] == 1
    assert canon["currently_entitled_vip_total"] == 3
    assert canon["retained_auto_renew_vip"] == 1
    assert canon["annual_cancelled_trial"] == 1
    assert canon["annual_offer_code"] == 1
    assert canon["annual_paid_purchases"] == 0

    broken = build_cross_tab_reconciliation_audit(
        period="today",
        platform_downloads=4,
        country_downloads_sum=379,  # Eski bug!
        period_gross_try=0.0,
        country_gross_sum_try=0.0,
        period_canonical_subs=canon,
        all_canonical_subs=canon,
        onb_cancel_total=2,
        onb_cancel_hard=1,
        onb_cancel_wnr=1,
        tab1_cancelled_hard=1,
        ab_active_mode="group_a",
        ab_split_ratio="50% Grup A / 50% Grup B",  # Eski bug!
        meta_installs=0,
        meta_cpi_try=28.5,  # Sıfır kurulumda yasak yapay CPI!
        fl_paid_total=2,
        fl_paid_entitled=1,
        fl_paid_expired=1,
        period_net_try=1229.32,
        period_ad_spend_try=26949.12,
        reported_net_cashflow_try=-100.0,  # Kasıtlı Gelir-Gider sapması!
        meta_net_profit_try=-25719.80,
    )
    assert broken["all_passed"] is False
    failed_codes = {m["code"] for m in broken["mismatches"]}
    assert "C1_country_downloads_eq_platform" in failed_codes
    assert "C4_ab_mode_label_parity" in failed_codes
    assert "C5_zero_meta_install_cpi_guard" in failed_codes
    assert "C7_income_expense_net_parity" in failed_codes

    # C7 eksik gözlenen değer (reported_net_cashflow_try=None) sessizce geçmemeli!
    missing_c7 = build_cross_tab_reconciliation_audit(
        period="all",
        platform_downloads=10,
        country_downloads_sum=10,
        period_gross_try=100.0,
        country_gross_sum_try=100.0,
        period_canonical_subs=canon,
        all_canonical_subs=canon,
        onb_cancel_total=4,
        onb_cancel_hard=2,
        onb_cancel_wnr=2,
        tab1_cancelled_hard=2,
        ab_active_mode="group_a",
        ab_split_ratio="%100 Grup A Aktif",
        meta_installs=0,
        meta_cpi_try=None,
        fl_paid_total=2,
        fl_paid_entitled=1,
        fl_paid_expired=1,
        period_net_try=70.0,
        period_ad_spend_try=20.0,
        reported_net_cashflow_try=None,
    )
    assert missing_c7["all_passed"] is False
    assert missing_c7["checks"]["C7_income_expense_net_parity"]["passed"] is False


def test_executive_summary_8_cards_canonical_cancel_glossary_and_dashboard_html():
    """
    8 Kartlık Kurucu Özeti, Tab 1/2/3 iptal sözlüğü tutarlılığı, Tab 6↔Tab 2 VIP köprüsü,
    yıllık ücretli vs kodlu ayrımı ve Dashboard HTML 200 OK + node --check doğrulaması.
    """
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        today, yesterday, two_days_ago, twenty_days_ago, thirty_later = _tr_dates()
        db.add_all([
            # 1) Aktif oto-yenilemeli aylık ücretli (dün)
            SubscriberLedger(
                subscriber_id="GPA.7777-1111-2222-10001",
                platform="android",
                product_id="misilaylik",
                plan_label="Mışıl Baby Aylık VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date=yesterday,
                converted_or_renewed_date=yesterday,
                maturity_or_renewal_date=thirty_later,
                auto_renew_enabled=True,
                customer_price_try=49.99,
                developer_proceeds_try=36.34,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=109.04,
                country="TR",
                device_type="Android",
            ),
            # 2) Yenileme kapalı ama aktif hak sahipli ücretli (dün -> will_not_renew=1)
            SubscriberLedger(
                subscriber_id="GPA.7777-1111-2222-10002",
                platform="android",
                product_id="misilaylik",
                plan_label="Mışıl Baby Aylık VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date=yesterday,
                converted_or_renewed_date=yesterday,
                maturity_or_renewal_date=thirty_later,
                auto_renew_enabled=False,
                customer_price_try=49.99,
                developer_proceeds_try=36.34,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="Android",
            ),
            # 3) 1 Ücretli Yıllık (20 gün önce, süresi dolmamış)
            SubscriberLedger(
                subscriber_id="791488183996540",
                platform="ios",
                product_id="misil_annual",
                plan_label="Yıllık VIP",
                status="paid_active",
                offer_type="standard_paid",
                started_date=twenty_days_ago,
                converted_or_renewed_date=twenty_days_ago,
                maturity_or_renewal_date="2027-11-10",
                auto_renew_enabled=True,
                customer_price_try=599.99,
                developer_proceeds_try=403.75,
                expected_next_price_try=599.99,
                expected_next_proceeds_try=403.75,
                country="TR",
                device_type="iPhone",
            ),
            # 4) 1 Ücretsiz Yıllık Kod (offer_code_trial)
            SubscriberLedger(
                subscriber_id="679508968652551",
                platform="ios",
                product_id="misil_annual",
                plan_label="Yıllık VIP",
                status="offer_code_trial",
                offer_type="offer_code",
                offer_code_name="DamlaEge2026",
                started_date=twenty_days_ago,
                maturity_or_renewal_date="2027-11-10",
                auto_renew_enabled=True,
                customer_price_try=0.0,
                developer_proceeds_try=0.0,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="iPhone",
            ),
            # 5) 1 Hiç ödemeden iptal olan 7G Yıllık Deneme (annual_cancelled_trial=1, annual_paid=1 kalmalı!)
            SubscriberLedger(
                subscriber_id="238741809243135",
                platform="ios",
                product_id="misil_annual",
                plan_label="Yıllık VIP",
                status="cancelled",
                offer_type="intro_7d_trial",
                started_date=twenty_days_ago,
                maturity_or_renewal_date=two_days_ago,
                auto_renew_enabled=False,
                customer_price_try=0.0,
                developer_proceeds_try=0.0,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="iPhone",
            ),
            # 6) 1 Süresi dolmuş ücretli (24 vs 23 köprü doğrulaması: paid_expired=1)
            SubscriberLedger(
                subscriber_id="602650322813562",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="standard_paid",
                started_date=twenty_days_ago,
                converted_or_renewed_date=twenty_days_ago,
                maturity_or_renewal_date=two_days_ago,
                auto_renew_enabled=False,
                customer_price_try=149.99,
                developer_proceeds_try=83.12,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="iPhone",
            ),
            SubscriptionLifecycleEvent(
                event_date=twenty_days_ago,
                platform="ios",
                event_type="602650322813562:will_not_renew",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                country="TR",
                device_type="iPhone",
                quantity=1,
            ),
            # Bugün 0 kurulumlu Meta harcaması -> C5 guard + negatif Gelir-Gider kartı doğrulanmalı
            MetaAdDailyMetric(
                metric_date=today,
                campaign_id="camp_today_zero",
                campaign_name="Mışıl - Android",
                campaign_status="ACTIVE",
                platform="android",
                spend_try=114.11,
                impressions=300,
                clicks=12,
                installs=0,
                purchases=0,
            ),
        ])
        db.commit()

        invalidate_analytics_summary_cache(mark_reconcile=False)
        s_all = get_resilient_analytics_summary(db, period="all", use_cache=False)
        s_yest = get_resilient_analytics_summary(db, period="yesterday", use_cache=False)
        s_today = get_resilient_analytics_summary(db, period="today", use_cache=False)

        # Tüm 3 dönemde 7/7 çapraz-sekme mutabakat YEŞİL + 9 kart (3x3) olmalı
        for label, s_obj in [("all", s_all), ("yesterday", s_yest), ("today", s_today)]:
            recon = s_obj["cross_tab_reconciliation_audit"]
            assert recon["all_passed"] is True, f"{label} mismatches: {recon['mismatches']}"
            assert recon["contracts_checked"] == 7
            assert recon["contracts_passed"] == 7
            assert len(s_obj["executive_summary"]["cards"]) == 9
            cards_by_id = {c["id"]: c for c in s_obj["executive_summary"]["cards"]}
            assert "exec_income_expense_net" in cards_by_id

        # Gelir - Gider Toplamı: all pozitif (+559.55 - 114.11 = +445.44), today negatif (0 - 114.11 = -114.11)
        inc_all = s_all["income_expense_summary"]
        assert inc_all["total_ad_spend_try"] == 114.11
        assert inc_all["net_income_minus_expense_try"] == round(inc_all["period_net_income_try"] - 114.11, 2)
        all_cards = {c["id"]: c for c in s_all["executive_summary"]["cards"]}
        assert all_cards["exec_income_expense_net"]["value_display"].startswith("+")
        assert all_cards["exec_income_expense_net"]["tone"] == "emerald"

        today_cards = {c["id"]: c for c in s_today["executive_summary"]["cards"]}
        assert today_cards["exec_income_expense_net"]["value_display"] == "-114.11 ₺"
        assert today_cards["exec_income_expense_net"]["tone"] == "terracotta"

        # Tekil Aktif VIP Eşitlemesi (#813562 süresi dolmuş ücretli aktiften çıkarılır, 149.99 TL tahsilat korunur)
        assert s_all["platform_split"]["all"]["vip_count"] == s_all["platform_split"]["all"]["currently_entitled_vip_count"]
        assert s_all["platform_split"]["all"]["vip_count"] == s_all["financial_ledger"]["active_vip_subs_count"]
        assert s_all["platform_split"]["all"]["vip_count"] == 4
        assert s_all["platform_split"]["all"]["cancelled_vip_count"] == 2
        assert s_all["platform_split"]["all"]["total_vip_count"] - s_all["platform_split"]["all"]["cancelled_vip_count"] == s_all["platform_split"]["all"]["vip_count"]
        assert s_all["financial_ledger"]["expired_paid_subs_count"] == 1
        assert s_all["financial_ledger"]["realized_gross_try"] >= 149.99
        assert s_all["zero_static_data_audit"]["all_passed"] is True
        assert "Huni Neti:" not in all_cards["exec_entitled_vip"]["subtext"]
        assert "Süresi Dolmuş Ücretli" in s_all["platform_split"]["all"]["cancelled_vip_sub"]
        assert "Süresi Dolmuş Ücretli" not in s_yest["platform_split"]["all"]["vip_sub"]
        yest_cards = {c["id"]: c for c in s_yest["executive_summary"]["cards"]}
        assert "Tüm Zamanlar Huni Neti:" not in yest_cards["exec_entitled_vip"]["subtext"]

        # Yıllık ayrımı: 1 ücretli yıllık, 1 kodlu yıllık, 1 iptal deneme (asla 3 ücretli görünmez)
        assert s_all["onboarding_step_funnel"]["annual_paid_purchases_count"] == 1
        assert s_all["onboarding_step_funnel"]["annual_offer_code_count"] == 1
        assert s_all["onboarding_step_funnel"]["annual_cancelled_trial_count"] == 1

        # Dün: 0 Kesin İptal + 1 Dönem Sonu (will_not_renew) = 1 Toplam İptal Sinyali (Tab 1 & Tab 3 aynı dili konuşur)
        assert s_yest["platform_split"]["all"]["cancelled_vip_count"] == 0
        assert s_yest["platform_split"]["all"]["will_not_renew_vip_count"] == 1
        assert s_yest["platform_split"]["all"]["total_cancel_signals_count"] == 1
        assert s_yest["onboarding_step_funnel"]["cancelled_after_purchase_count"] == 1
        assert "Dönem Sonu" in s_yest["platform_split"]["all"]["cancelled_vip_sub"]

        # Bugün 0 Meta install -> Meta CPI None
        assert s_today["meta_ads_live"]["installs"] == 0
        assert s_today["meta_ads_live"]["cpi_try"] is None

        # Dashboard HTML 200 OK + yeni UI bileşenleri
        def _override_db():
            yield db

        app.dependency_overrides[get_db] = _override_db
        try:
            client = TestClient(app)
            resp = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
            assert resp.status_code == 200
            assert 'id="executiveSummaryStrip"' in resp.text
            assert 'id="exec_income_expense_net"' in resp.text
            assert 'class="exec-summary-grid"' in resp.text
            assert "9 Ana Metrik" in resp.text
            assert 'id="crossTabReconAuditBadge"' in resp.text
            assert 'id="crossTabReconciliationCard"' in resp.text
            assert 'id="vipFamilyBridgeBanner"' in resp.text
            assert "7/7 Mutabakat" in resp.text
            assert 'id="exec_app_active_days"' in resp.text
            assert 'id="tabPane_tab8"' in resp.text
            assert "rgba(79, 70, 229" not in resp.text
            assert "rgba(220,38,38" not in resp.text
        finally:
            app.dependency_overrides.clear()
    finally:
        db.close()


def test_mixed_ab_mode_unknown_fallback_and_exec_stock_mrr_with_active_days():
    """
    §1, §2, §3, §4 regresyon testleri:
    - mixed A/B modu (Android %50/%50 + iOS %100 Grup A) doğru etiket üretir, 'Grup B Kapalı' yazmaz ve C4 geçer.
    - bilinmeyen A/B modu '⚠️ Bilinmeyen Mod' üretir ve C4=False döner.
    - exec_stock_mrr == projected_total_mrr_net_try (oto-yenilemeli Grup B dahil, yenilemesi kapalı hariç).
    - exec_app_active_days lansman tarihinden gün + ortalama üretir, launch_date=None iken ZeroDivisionError vermez.
    - platform filtresinde unknown IG harcaması iOS/Android ROAS paydasına girmez, all görünümünde tam 1 kez sayılır ve C1-C7 7/7 kalır.
    """
    from app.services.cockpit_metrics import (
        build_cross_tab_reconciliation_audit,
        build_executive_summary,
        build_vip_family_bridge,
    )

    m_mixed = build_ab_split_ratio_meta("mixed", android_mode="ab_split_50_50", ios_mode="group_a")
    assert m_mixed["active_mode"] == "mixed"
    assert "Android" in m_mixed["split_ratio"] and "iOS" in m_mixed["split_ratio"]
    assert "Grup B Kapalı" not in m_mixed["split_ratio"]
    assert m_mixed["is_ab_comparison_active"] is True
    assert m_mixed["is_unknown_mode"] is False

    m_unk = build_ab_split_ratio_meta("weird_unknown_mode")
    assert m_unk["active_mode"] == "unknown"
    assert m_unk["is_unknown_mode"] is True
    assert "Bilinmeyen Mod" in m_unk["mode_short_label"]

    canon_sample = build_canonical_subscriber_snapshot([
        {"status": "paid_active", "auto_renew_enabled": True, "is_expired_paid": False, "is_annual_product": False, "customer_price_try": 149.99},
        {"status": "paid_active", "auto_renew_enabled": False, "is_expired_paid": False, "is_annual_product": False, "customer_price_try": 149.99},
        {"status": "intro_free_trial", "auto_renew_enabled": True, "is_expired_paid": False, "is_annual_product": False, "customer_price_try": 0.0},
        {"status": "intro_free_trial", "auto_renew_enabled": False, "is_expired_paid": False, "is_annual_product": False, "customer_price_try": 0.0},
    ])
    assert canon_sample["paid_auto_renewing"] == 1
    assert canon_sample["trial_auto_renewing"] == 1

    vfb = build_vip_family_bridge(4, 2, 3, 0)
    exec_sum = build_executive_summary(
        period="all",
        period_label="Tüm Zamanlar",
        period_net_try=1661.99,
        period_gross_try=2749.72,
        period_paid_count=28,
        stock_active_mrr_net_try=1241.44,
        period_new_mrr_net_try=0.0,
        all_canonical_subs=canon_sample,
        period_canonical_subs=canon_sample,
        period_downloads=100,
        period_ios_downloads=60,
        period_android_downloads=40,
        meta_spend_try=9148.80,
        meta_installs=151,
        meta_cpi_try=60.59,
        meta_store_net_roas=0.18,
        ab_meta=m_mixed,
        vip_family_bridge=vfb,
        reconciliation_audit=None,
        fx_usd_try_rate=42.85,
        pipeline_trial_mrr_net_try=109.04,
        projected_total_mrr_net_try=1350.48,
        auto_renewing_trials_count=1,
        app_launch_date_str=None,
        app_active_days=None,
        platform_key="ios",
        unknown_meta_spend_excluded_try=18157.33,
    )
    cards = {c["id"]: c for c in exec_sum["cards"]}
    assert len(exec_sum["cards"]) == 9
    assert cards["exec_stock_mrr"]["title"] == "Beklenen Aylık MRR"
    assert cards["exec_stock_mrr"]["value_display"] == "1,350.48 ₺/ay"
    assert cards["exec_stock_mrr"]["stock_active_mrr_net_try"] == 1241.44
    assert cards["exec_stock_mrr"]["pipeline_trial_mrr_net_try"] == 109.04
    assert cards["exec_stock_mrr"]["projected_total_mrr_net_try"] == 1350.48
    assert "yenilemesi kapalılar hariç" in cards["exec_stock_mrr"]["subtext"]
    assert "18,157.33 ₺ platformsuz IG harcaması hariç" in cards["exec_meta_roas"]["subtext"]
    assert "18,157.33 ₺ platformsuz IG harcaması hariç" in cards["exec_income_expense_net"]["subtext"]
    assert cards["exec_app_active_days"]["value_display"] == "—"
    assert "Lansman tarihi henüz oluşmadı" in cards["exec_app_active_days"]["subtext"]

    audit_mixed = build_cross_tab_reconciliation_audit(
        period="all",
        platform_downloads=10,
        country_downloads_sum=10,
        period_gross_try=149.99,
        country_gross_sum_try=149.99,
        period_canonical_subs={"cancelled_hard": 0, "cancelled_will_not_renew": 0},
        all_canonical_subs={"paid_total": 1},
        onb_cancel_total=0,
        onb_cancel_hard=0,
        onb_cancel_wnr=0,
        tab1_cancelled_hard=0,
        ab_active_mode="mixed",
        ab_split_ratio=m_mixed["split_ratio"],
        ab_android_mode="ab_split_50_50",
        ab_ios_mode="group_a",
        meta_installs=0,
        meta_cpi_try=None,
        fl_paid_total=1,
        fl_paid_entitled=1,
        fl_paid_expired=0,
        period_net_try=109.04,
        period_ad_spend_try=0.0,
        reported_net_cashflow_try=109.04,
    )
    assert audit_mixed["checks"]["C4_ab_mode_label_parity"]["passed"] is True

    audit_unk = build_cross_tab_reconciliation_audit(
        period="all",
        platform_downloads=10,
        country_downloads_sum=10,
        period_gross_try=149.99,
        country_gross_sum_try=149.99,
        period_canonical_subs={"cancelled_hard": 0, "cancelled_will_not_renew": 0},
        all_canonical_subs={"paid_total": 1},
        onb_cancel_total=0,
        onb_cancel_hard=0,
        onb_cancel_wnr=0,
        tab1_cancelled_hard=0,
        ab_active_mode="unknown",
        ab_split_ratio=m_unk["split_ratio"],
        meta_installs=0,
        meta_cpi_try=None,
        fl_paid_total=1,
        fl_paid_entitled=1,
        fl_paid_expired=0,
        period_net_try=109.04,
        period_ad_spend_try=0.0,
        reported_net_cashflow_try=109.04,
    )
    assert audit_unk["checks"]["C4_ab_mode_label_parity"]["passed"] is False

    # DB üzerinde mixed mod + Grup B oto-yenilemeli MRR + unknown IG izolasyonu + aktif gün
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        tz_tr = timezone(timedelta(hours=3))
        now_tr = datetime.now(tz_tr).date()
        launch_d = (now_tr - timedelta(days=9)).strftime("%Y-%m-%d")
        today_iso = now_tr.strftime("%Y-%m-%d")
        future_iso = (now_tr + timedelta(days=20)).strftime("%Y-%m-%d")

        db.add(
            StoreSyncState(
                state_key="ab_intro_campaign_mode",
                snapshot_json={
                    "active_mode": "mixed",
                    "android_active_mode": "ab_split_50_50",
                    "ios_active_mode": "group_a",
                },
            )
        )
        db.add_all([
            StoreDailyMetric(metric_date=launch_d, platform="ios", impressions=100, page_views=20, downloads_total=10),
            StoreDailyMetric(metric_date=today_iso, platform="android", impressions=50, page_views=10, downloads_total=5),
            SubscriberLedger(
                subscriber_id="SUB_PAID_AR",
                device_uid="dev_paid_ar",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Mışıl Baby Aylık VIP",
                status="paid_active",
                offer_type="paid_standard",
                started_date=launch_d,
                converted_or_renewed_date=launch_d,
                maturity_or_renewal_date=future_iso,
                auto_renew_enabled=True,
                customer_price_try=149.99,
                developer_proceeds_try=100.93,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="TR",
            ),
            SubscriberLedger(
                subscriber_id="SUB_PAID_WNR",
                device_uid="dev_paid_wnr",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Mışıl Baby Aylık VIP",
                status="paid_active",
                offer_type="paid_standard",
                started_date=launch_d,
                converted_or_renewed_date=launch_d,
                maturity_or_renewal_date=future_iso,
                cancelled_date=today_iso,
                auto_renew_enabled=False,
                customer_price_try=149.99,
                developer_proceeds_try=100.93,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
            ),
            SubscriberLedger(
                subscriber_id="GPA.TRIAL-B-AR",
                device_uid="dev_and_trial_ar",
                platform="android",
                product_id="misilaylik",
                plan_label="Mışıl Baby Aylık VIP",
                status="intro_free_trial",
                offer_type="free_trial_1m",
                started_date=today_iso,
                maturity_or_renewal_date=future_iso,
                auto_renew_enabled=True,
                customer_price_try=0.0,
                developer_proceeds_try=0.0,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=109.04,
                country="TR",
            ),
            SubscriberLedger(
                subscriber_id="GPA.TRIAL-B-WNR",
                device_uid="dev_and_trial_wnr",
                platform="android",
                product_id="misilaylik",
                plan_label="Mışıl Baby Aylık VIP",
                status="intro_free_trial",
                offer_type="free_trial_1m",
                started_date=today_iso,
                maturity_or_renewal_date=future_iso,
                cancelled_date=today_iso,
                auto_renew_enabled=False,
                customer_price_try=0.0,
                developer_proceeds_try=0.0,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
            ),
            MetaAdDailyMetric(metric_date=today_iso, campaign_id="c_ios", campaign_name="iOS", campaign_status="ACTIVE", platform="ios", spend_try=9148.80, impressions=1000, clicks=50, installs=151),
            MetaAdDailyMetric(metric_date=today_iso, campaign_id="c_and", campaign_name="Android", campaign_status="ACTIVE", platform="android", spend_try=4424.50, impressions=800, clicks=40, installs=188),
            MetaAdDailyMetric(metric_date=today_iso, campaign_id="c_ig_unk", campaign_name="IG Boost", campaign_status="ACTIVE", platform="unknown", spend_try=18157.33, impressions=5000, clicks=120, installs=0),
        ])
        db.commit()

        invalidate_analytics_summary_cache(mark_reconcile=False)
        s_res = get_resilient_analytics_summary(db, period="all", use_cache=False)

        assert s_res["cross_tab_reconciliation_audit"]["all_passed"] is True
        assert s_res["cross_tab_reconciliation_audit"]["checks"]["C4_ab_mode_label_parity"]["passed"] is True
        assert s_res["app_active_days"] == 10

        all_c = {c["id"]: c for c in s_res["executive_summary"]["cards"]}
        assert all_c["exec_stock_mrr"]["projected_total_mrr_net_try"] == 209.97
        assert all_c["exec_stock_mrr"]["stock_active_mrr_net_try"] == 100.93
        assert all_c["exec_stock_mrr"]["pipeline_trial_mrr_net_try"] == 109.04
        assert all_c["exec_app_active_days"]["value_display"] == "10 Gün"
        assert "13,573.30 ₺" in all_c["exec_meta_roas"]["value_display"]
        assert "platformsuz IG harcaması hariç" not in all_c["exec_meta_roas"]["subtext"]
        assert "platformsuz IG harcaması hariç" not in all_c["exec_income_expense_net"]["subtext"]
        assert "🎁 Grup B (İlk Ay ₺0 Abone)" in all_c["exec_stock_mrr"]["subtext"]
        assert "🎁 Grup B (İlk Ay ₺0 Abone)" in all_c["exec_entitled_vip"]["subtext"]

        assert s_res["meta_ads_live"]["spend_try"] == 13573.30
        assert s_res["meta_ads_live"]["excluded_non_app_spend_try"] == 18157.33
        assert s_res["meta_ads_live"]["excluded_non_app_campaigns_count"] == 1
        assert "c_ig_unk" not in [c["campaign_id"] for c in s_res["meta_ads_live"]["campaigns"]]

        def _override_db_mixed():
            yield db

        app.dependency_overrides[get_db] = _override_db_mixed
        try:
            dash_mixed_resp = TestClient(app).get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
            assert dash_mixed_resp.status_code == 200
            assert "🎁 Grup B (İlk Ay ₺0 Abone)" in dash_mixed_resp.text
            assert "Grup B/deneme" not in dash_mixed_resp.text
            assert "platformsuz IG harcaması hariç" not in dash_mixed_resp.text
            assert "Ortak IG (Platformsuz)" not in dash_mixed_resp.text
        finally:
            app.dependency_overrides.clear()

        all_fl = s_res["financial_ledger_by_platform"]["all"]
        ios_fl = s_res["financial_ledger_by_platform"]["ios"]
        and_fl = s_res["financial_ledger_by_platform"]["android"]
        assert all_fl["meta_spend_try"] == 13573.30
        assert ios_fl["meta_spend_try"] == 9148.80
        assert and_fl["meta_spend_try"] == 4424.50
        assert ios_fl["unknown_meta_spend_excluded_try"] == 0.0
        assert and_fl["unknown_meta_spend_excluded_try"] == 0.0

        rep_roas_all = s_res["analytics_reports"]["platform_roas_by_platform"]["all"]
        assert [r["platform"] for r in rep_roas_all] == ["ios", "android"]
        assert round(sum(r["spend_try"] for r in rep_roas_all), 2) == 13573.30
    finally:
        db.close()
