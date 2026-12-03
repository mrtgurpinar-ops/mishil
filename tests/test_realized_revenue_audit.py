from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints.analytics import (
    APPLE_TRENDS_USD_TRY_RATE,
    _reconcile_ios_ledger_and_cancellations,
    get_resilient_analytics_summary,
    invalidate_analytics_summary_cache,
)
from app.db.base import get_db
from app.db.models import (
    Base,
    MetaAdDailyMetric,
    StoreSyncState,
    SubscriberLedger,
    SubscriptionLifecycleEvent,
)
from app.main import app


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
    thirty_days_later = (now_tr + timedelta(days=30)).strftime("%Y-%m-%d")
    return today, yesterday, two_days_ago, twenty_days_ago, thirty_days_later


def test_meta_store_net_roas_uses_period_revenue_not_all_time():
    """
    P0-1: Meta ROAS ve net kâr hesaplaması period='all' iken kümülatif net geliri,
    period='7d'/'yesterday'/'today' iken ilgili dönemin gerçekleşen net gelirini kullanmalıdır.
    """
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        today, yesterday, _, twenty_days_ago, thirty_later = _tr_dates()

        db.add_all([
            # 20 gün önce 1 yıllık ödeme (403.75 TL net) -> yalnızca 'all' içinde olmalı
            SubscriberLedger(
                subscriber_id="10000000000001",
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
            # Dün Android ödeme (36.34 TL net) -> 'all', '7d', 'yesterday' içinde; 'today' içinde değil
            SubscriberLedger(
                subscriber_id="GPA.9999-1111-2222-33333",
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
            # Meta reklam harcaması: 20 gün önce 200 TL, dün 100 TL, bugün 50 TL
            MetaAdDailyMetric(
                metric_date=twenty_days_ago,
                campaign_id="camp_old",
                campaign_name="Mışıl - iOS",
                campaign_status="ACTIVE",
                platform="ios",
                spend_try=200.0,
                impressions=1000,
                clicks=50,
                installs=10,
                purchases=1,
            ),
            MetaAdDailyMetric(
                metric_date=yesterday,
                campaign_id="camp_yest",
                campaign_name="Mışıl - Android",
                campaign_status="ACTIVE",
                platform="android",
                spend_try=100.0,
                impressions=500,
                clicks=25,
                installs=5,
                purchases=1,
            ),
            MetaAdDailyMetric(
                metric_date=today,
                campaign_id="camp_today",
                campaign_name="Mışıl - Android",
                campaign_status="ACTIVE",
                platform="android",
                spend_try=50.0,
                impressions=200,
                clicks=10,
                installs=2,
                purchases=0,
            ),
        ])
        db.commit()

        invalidate_analytics_summary_cache(mark_reconcile=False)
        s_all = get_resilient_analytics_summary(db, period="all", use_cache=False)
        s_yest = get_resilient_analytics_summary(db, period="yesterday", use_cache=False)
        s_today = get_resilient_analytics_summary(db, period="today", use_cache=False)

        # all: net = 403.75 + 36.34 = 440.09, spend = 350.00 -> ROAS = 1.26x, profit = +90.09
        m_all = s_all["meta_ads_live"]
        assert m_all["store_net_period_scope"] == "all"
        assert m_all["store_net_revenue_used_try"] == 440.09
        assert m_all["store_net_roas"] == round(440.09 / 350.0, 2)
        assert m_all["net_profit_try_vs_meta"] == round(440.09 - 350.0, 2)

        # yesterday: net = 36.34 (440.09 DEĞİL!), spend = 100.00 -> ROAS = 0.36x, profit = -63.66
        m_yest = s_yest["meta_ads_live"]
        assert m_yest["store_net_period_scope"] == "yesterday"
        assert m_yest["store_net_revenue_used_try"] == 36.34
        assert m_yest["store_net_roas"] == round(36.34 / 100.0, 2)
        assert m_yest["net_profit_try_vs_meta"] == round(36.34 - 100.0, 2)

        # today: net = 0.00 (440.09 DEĞİL!), spend = 50.00 -> ROAS = 0.0, profit = -50.00
        m_today = s_today["meta_ads_live"]
        assert m_today["store_net_period_scope"] == "today"
        assert m_today["store_net_revenue_used_try"] == 0.0
        assert m_today["store_net_roas"] == 0.0
        assert m_today["net_profit_try_vs_meta"] == -50.0
    finally:
        db.close()


def test_country_revenue_includes_cancelled_past_paid_and_uses_period_denominator():
    """
    P0-2 & P1-1: Geçmişte ödeme yapıp sonradan status='cancelled' olan satırın tahsilatı
    ülke toplamından düşmemeli (Kart 1 ile %100 eşit olmalı) ve dönem seçiliyken
    share_of_revenue_pct paydası seçili dönemin brüt toplamı olmalıdır.
    """
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        _, yesterday, _, twenty_days_ago, thirty_later = _tr_dates()

        db.add_all([
            # 20 gün önce ödeyip sonradan iptal/süresi dolmuş (status='cancelled' ama tahsilat var)
            SubscriberLedger(
                subscriber_id="20000000000001",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="cancelled",
                offer_type="standard_paid",
                started_date=twenty_days_ago,
                converted_or_renewed_date=twenty_days_ago,
                maturity_or_renewal_date=yesterday,
                auto_renew_enabled=False,
                customer_price_try=149.99,
                developer_proceeds_try=100.93,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="iPhone",
            ),
            # Dün ödeyen aktif Android abone
            SubscriberLedger(
                subscriber_id="GPA.8888-1111-2222-44444",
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
        ])
        db.commit()

        invalidate_analytics_summary_cache(mark_reconcile=False)
        s_all = get_resilient_analytics_summary(db, period="all", use_cache=False)
        s_7d = get_resilient_analytics_summary(db, period="7d", use_cache=False)

        # ALL: Kart 1 brüt 199.98 / net 137.27 == TR ülke brüt 199.98 / net 137.27 (%100.0)
        fl_all = s_all["financial_ledger"]
        tr_all = next(c for c in fl_all["country_revenue_breakdown"] if c["code"] == "TR")
        assert fl_all["realized_gross_try"] == 199.98
        assert fl_all["realized_net_proceeds_try"] == 137.27
        assert tr_all["realized_gross_try"] == fl_all["realized_gross_try"]
        assert tr_all["realized_net_try"] == fl_all["realized_net_proceeds_try"]
        assert tr_all["share_of_revenue_pct"] == 100.0
        assert tr_all["cancelled_subs_count"] == 1
        assert tr_all["active_vip_count"] == 1

        # 7D: Sadece dünkü 49.99 / 36.34 -> TR payı %25.0 değil %100.0 olmalı!
        fl_7d = s_7d["financial_ledger"]
        tr_7d = next(c for c in fl_7d["country_revenue_breakdown"] if c["code"] == "TR")
        assert fl_7d["period_realized_gross_try"] == 49.99
        assert tr_7d["realized_gross_try"] == 49.99
        assert tr_7d["realized_net_try"] == 36.34
        assert tr_7d["share_of_revenue_pct"] == 100.0
    finally:
        db.close()


def test_yesterday_includes_ios_t0_bridge_when_apple_anchor_lags_and_identity_dedup():
    """
    P1-2: Apple TSV 2 gün gerideyken (apple_anchor = two_days_ago), dün (yesterday) tarihli
    RC_T0_* iOS satışları 'yesterday' penceresinden kaybolmamalıdır.
    Ayrıca ±1 gün PST/TSİ kaymasında farklı kullanıcının köprüsü silinmemeli,
    ancak aynı rc_app_user_id kimliğine sahip resmi TSV gelince tekilleştirilmelidir.
    """
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        _, yesterday, two_days_ago, _, thirty_later = _tr_dates()

        db.add(
            StoreSyncState(
                state_key="store_metrics_live",
                snapshot_json={"apple_latest_report_date": two_days_ago},
            )
        )
        db.add_all([
            # 2 gün önce resmi Apple TSV satırı (farklı kullanıcı)
            SubscriberLedger(
                subscriber_id="525667572974525",
                rc_app_user_id="$RCAnonymousID:user_two_days_ago",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date=two_days_ago,
                converted_or_renewed_date=two_days_ago,
                maturity_or_renewal_date=thirty_later,
                auto_renew_enabled=True,
                customer_price_try=49.99,
                developer_proceeds_try=27.70,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="TR",
                device_type="iPhone",
            ),
            # Dün (yesterday) canlı iOS RC_T0_* köprü satırı (farklı kullanıcı -> silinmemeli!)
            SubscriberLedger(
                subscriber_id="RC_T0_34000300293138",
                rc_app_user_id="$RCAnonymousID:user_yesterday_t0",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date=yesterday,
                converted_or_renewed_date=yesterday,
                maturity_or_renewal_date="2027-01-01",
                auto_renew_enabled=True,
                customer_price_try=49.99,
                developer_proceeds_try=33.64,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="TR",
                device_type="iPhone",
            ),
            # Dün Android satış
            SubscriberLedger(
                subscriber_id="GPA.3300-8477-1111-99003",
                platform="android",
                product_id="misilaylik",
                plan_label="Mışıl Baby Aylık VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date=yesterday,
                converted_or_renewed_date=yesterday,
                maturity_or_renewal_date="2027-01-01",
                auto_renew_enabled=False,
                customer_price_try=49.99,
                developer_proceeds_try=36.34,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="Android",
            ),
        ])
        db.commit()

        # Farklı kullanıcı olduğu için reconcile dünkü RC_T0_* satırını silmemeli!
        _reconcile_ios_ledger_and_cancellations(db)
        db.commit()
        assert db.query(SubscriberLedger).filter_by(subscriber_id="RC_T0_34000300293138").first() is not None

        invalidate_analytics_summary_cache(mark_reconcile=False)
        s_yest = get_resilient_analytics_summary(db, period="yesterday", use_cache=False)
        fl_yest = s_yest["financial_ledger"]
        sr_yest = fl_yest["store_reconciliation"]["yesterday_t1"]

        # Dün penceresinde resmi Apple TSV (27.70 TL %30) mevcutken T-0 köprüsü de gerçek %30 (27.70 TL) netine çekilir -> 27.70 + 36.34 = 64.04 TL!
        assert fl_yest["period_realized_gross_try"] == 99.98
        assert fl_yest["period_realized_net_proceeds_try"] == 64.04
        assert sr_yest["ios_t0_bridge_count"] == 1
        assert sr_yest["ios_t0_bridge_net_try"] == 27.70
        assert len(s_yest["subscriber_ledger"]) == 2
        yest_sids = {r["subscriber_id"] for r in s_yest["subscriber_ledger"]}
        assert "RC_T0_34000300293138" in yest_sids
        assert "GPA.3300-8477-1111-99003" in yest_sids

        # Şimdi aynı rc_app_user_id'ye sahip resmi Apple TSV satırı 1 gün PST kaymasıyla (two_days_ago) gelirse tekilleşmeli
        db.add(
            SubscriberLedger(
                subscriber_id="999888777666555",
                rc_app_user_id="$RCAnonymousID:user_yesterday_t0",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date=two_days_ago,
                converted_or_renewed_date=two_days_ago,
                maturity_or_renewal_date="2027-01-01",
                auto_renew_enabled=True,
                customer_price_try=49.99,
                developer_proceeds_try=33.64,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="TR",
                device_type="iPhone",
            )
        )
        db.commit()
        changed = _reconcile_ios_ledger_and_cancellations(db)
        db.commit()
        assert changed is True
        assert db.query(SubscriberLedger).filter_by(subscriber_id="RC_T0_34000300293138").first() is None
        assert db.query(SubscriberLedger).filter_by(subscriber_id="999888777666555").first() is not None

        # Aynı günde farklı ülke (US) veya farklı polarite (0 TL deneme) köprüsü asla TR ücretli resmi satırla yanlış birleşmemeli
        db.add_all([
            SubscriberLedger(
                subscriber_id="RC_T0_US_PAID_SAME_DAY",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="standard_paid",
                started_date=two_days_ago,
                converted_or_renewed_date=two_days_ago,
                maturity_or_renewal_date=thirty_later,
                auto_renew_enabled=True,
                customer_price_try=149.99,
                developer_proceeds_try=100.93,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="US",
                device_type="iPhone",
            ),
            SubscriberLedger(
                subscriber_id="RC_T0_TR_TRIAL_SAME_DAY",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="intro_free_trial",
                offer_type="free_trial_1m",
                started_date=two_days_ago,
                maturity_or_renewal_date=thirty_later,
                auto_renew_enabled=True,
                customer_price_try=0.0,
                developer_proceeds_try=0.0,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="TR",
                device_type="iPhone",
            ),
        ])
        db.commit()
        _reconcile_ios_ledger_and_cancellations(db)
        db.commit()
        assert db.query(SubscriberLedger).filter_by(subscriber_id="RC_T0_US_PAID_SAME_DAY").first() is not None
        assert db.query(SubscriberLedger).filter_by(subscriber_id="RC_T0_TR_TRIAL_SAME_DAY").first() is not None
    finally:
        db.close()


def test_expired_non_renewing_paid_subscriber_and_proceeds_source_metadata():
    """
    P1-4, P1-3 & P2: Vadesi geçmiş auto_renew=False paid_active abone (#813562 senaryosu)
    geçmiş tahsilatı koruyarak expired_paid_subs_count=1 ve currently_entitled_paid_subs_count
    ayrımıyla işaretlenmeli; her satırda proceeds_source / effective_proceeds_ratio_pct ve
    financial_ledger içinde fx_usd_try_rate bulunmalıdır.
    """
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        _, yesterday, two_days_ago, twenty_days_ago, thirty_later = _tr_dates()

        db.add_all([
            # Vadesi 2 gün önce dolmuş non-renewing paid_active (#813562 benzeri, eski %30 TSV)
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
            # Hâlâ aktif erişimli ücretli iOS (%15 SBP)
            SubscriberLedger(
                subscriber_id="483626487415689",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date=yesterday,
                converted_or_renewed_date=yesterday,
                maturity_or_renewal_date=thirty_later,
                auto_renew_enabled=True,
                customer_price_try=49.99,
                developer_proceeds_try=33.64,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="TR",
                device_type="iPhone",
            ),
            # Canlı üretimde RevenueCat will_not_renew kaydı (reconcile auto_renew'ı geri açmamalı)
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
        ])
        db.commit()

        invalidate_analytics_summary_cache(mark_reconcile=False)
        summary = get_resilient_analytics_summary(db, period="all", use_cache=False)
        fl = summary["financial_ledger"]

        # Geriye uyumlu sayaçlar + yeni expired/entitled ayrımı
        assert fl["paid_subs_count"] == 2
        assert fl["expired_paid_subs_count"] == 1
        assert fl["currently_entitled_paid_subs_count"] == 1
        assert fl["realized_gross_try"] == 199.98
        assert fl["realized_net_proceeds_try"] == 116.76
        assert fl["fx_usd_try_rate"] == APPLE_TRENDS_USD_TRY_RATE

        by_sid = {r["subscriber_id"]: r for r in summary["subscriber_ledger"]}
        exp_row = by_sid["602650322813562"]
        act_row = by_sid["483626487415689"]

        assert exp_row["is_expired_paid"] is True
        assert exp_row["lifecycle_stage"] == "expired_paid"
        assert "Süresi Dolmuş" in exp_row["lifecycle_badge"]
        assert exp_row["proceeds_source"] == "apple_tsv_30pct"
        assert exp_row["effective_proceeds_ratio_pct"] == 55.4

        assert act_row["is_expired_paid"] is False
        assert act_row["lifecycle_stage"] == "paid_active"
        assert act_row["proceeds_source"] == "apple_tsv_15pct"
        assert act_row["effective_proceeds_ratio_pct"] == 67.3

        # Dashboard HTML 200 OK ve yeni rozetler görünür
        def _override_db():
            yield db

        app.dependency_overrides[get_db] = _override_db
        try:
            client = TestClient(app)
            resp = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
            assert resp.status_code == 200
            assert "Süresi Dolmuş Ücretli" in resp.text
            assert "%55.4" in resp.text
            assert "%67.3" in resp.text
        finally:
            app.dependency_overrides.clear()
    finally:
        db.close()


def test_apple_30pct_tsv_authoritative_heals_inflated_15pct_and_protects_from_subscriber_sync(monkeypatch):
    """
    v4.58.27: Apple resmi TSV fiilen %30 (55.4% -> 27.70 / 83.12 / 332.49 TL) döndürürken:
    1) Eski /subscriber-sync veya T-0 tahminiyle sahte %15 (67.3% -> 33.64 / 100.93 / 403.75 TL) yazılmış
       iOS satırları (<= max_official_30_date + RC_T0_*) idempotent olarak gerçek %30 netine onarılır.
    2) commission_program_badge dürüstçe Apple %30 gösterir ve /subscriber-sync (verified_rc_v2) resmi
       sayısal Apple Subscriber ID'sini veya developer_proceeds_try değerini bir daha asla ezemez.
    """
    from app.api.v1.endpoints import analytics as an_mod

    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        db.add_all([
            # Resmi TSV satırı (%30 gerçek) — en güncel Apple günü 2026-12-01
            SubscriberLedger(
                subscriber_id="518496644022205",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date="2026-12-01",
                converted_or_renewed_date="2026-12-01",
                maturity_or_renewal_date="2026-12-31",
                auto_renew_enabled=True,
                customer_price_try=49.99,
                developer_proceeds_try=27.70,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="TR",
                device_type="iPhone",
            ),
            # Eski /subscriber-sync tarafından 332.49 -> 403.75 ezilmiş yıllık iOS satırı
            SubscriberLedger(
                subscriber_id="791488183996540",
                rc_app_user_id="$RCAnonymousID:annual_ios_user",
                platform="ios",
                product_id="misil_annual",
                plan_label="Yıllık VIP",
                status="paid_active",
                offer_type="standard_paid",
                started_date="2026-10-28",
                converted_or_renewed_date="2026-11-04",
                maturity_or_renewal_date="2027-11-04",
                auto_renew_enabled=False,
                customer_price_try=599.99,
                developer_proceeds_try=403.75,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="iPhone",
            ),
            # Eski /subscriber-sync tarafından 83.12 -> 100.93 ezilmiş aylık 149.99 satırı
            SubscriberLedger(
                subscriber_id="259753775786416",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="standard_paid",
                started_date="2026-10-30",
                converted_or_renewed_date="2026-11-15",
                maturity_or_renewal_date="2026-12-15",
                auto_renew_enabled=False,
                customer_price_try=149.99,
                developer_proceeds_try=100.93,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="iPhone",
            ),
            # Aynı gün (2026-12-01) sahte %15 (33.64) kalmış iOS satırı
            SubscriberLedger(
                subscriber_id="427631130632344",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date="2026-12-01",
                converted_or_renewed_date="2026-12-01",
                maturity_or_renewal_date="2026-12-31",
                auto_renew_enabled=False,
                customer_price_try=49.99,
                developer_proceeds_try=33.64,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="iPhone",
            ),
            # Sonraki gün (2026-12-02) RC_T0_* köprü satırı (sahte 33.64 -> gerçek 27.70)
            SubscriberLedger(
                subscriber_id="RC_T0_90003613090767",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date="2026-12-02",
                converted_or_renewed_date="2026-12-02",
                maturity_or_renewal_date="2027-01-02",
                auto_renew_enabled=True,
                customer_price_try=49.99,
                developer_proceeds_try=33.64,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="TR",
                device_type="iPhone",
            ),
        ])
        db.commit()

        _reconcile_ios_ledger_and_cancellations(db)
        db.commit()
        invalidate_analytics_summary_cache(mark_reconcile=False)
        summary = get_resilient_analytics_summary(db, period="all", use_cache=False)
        fl = summary["financial_ledger"]
        by_sid = {r["subscriber_id"]: r for r in summary["subscriber_ledger"]}

        assert by_sid["791488183996540"]["developer_proceeds_try"] == 332.49
        assert by_sid["259753775786416"]["developer_proceeds_try"] == 83.12
        assert by_sid["427631130632344"]["developer_proceeds_try"] == 27.70
        assert by_sid["RC_T0_90003613090767"]["developer_proceeds_try"] == 27.70
        assert by_sid["RC_T0_90003613090767"]["proceeds_source"] == "rc_t0_bridge_est_30pct"
        assert fl["realized_gross_try"] == 899.95
        assert fl["realized_net_proceeds_try"] == 498.71
        assert fl["ios_proceeds_ratio_pct"] == 55.4
        assert "Apple %30" in fl["commission_program_badge"]
        assert summary["zero_static_data_audit"]["all_passed"] is True
        assert summary["cross_tab_reconciliation_audit"]["all_passed"] is True

        # /subscriber-sync (verified_rc_v2) mevcut resmi Apple TSV satırının net tutarını veya ID'sini asla ezememeli!
        monkeypatch.setattr(
            an_mod,
            "verify_revenuecat_v2_customer",
            lambda _cid: {
                "platform": "ios",
                "product_id": "misil_annual",
                "store_subscription_identifier": "730002791856915",
                "auto_renew_enabled": False,
                "rc_status": "active",
                "starts_at_date": "2026-10-28",
                "current_period_starts_at_date": "2026-11-04",
                "ends_at_date": "2027-11-04",
                "gross_usd": 12.0,
                "proceeds_usd": 8.07,  # Kasıtlı %15 göndermeyi dene -> resmi TSV 332.49 korunmalı!
                "country": "TR",
            },
        )

        def _override_db():
            yield db

        app.dependency_overrides[get_db] = _override_db
        try:
            client = TestClient(app)
            res = client.post(
                "/api/v1/analytics/subscriber-sync",
                json={
                    "subscriber_id": "$RCAnonymousID:annual_ios_user",
                    "platform": "ios",
                    "product_id": "misil_annual",
                    "status": "paid_active",
                },
            )
            assert res.status_code == 200
            row_ann = db.query(SubscriberLedger).filter_by(subscriber_id="791488183996540").first()
            assert row_ann is not None
            assert row_ann.developer_proceeds_try == 332.49
        finally:
            app.dependency_overrides.clear()
    finally:
        db.close()


def test_apple_sbp_15pct_auto_activates_when_newer_tsv_reports_67_3pct():
    """
    v4.58.27: Gelecekte Apple Small Business Program (%15) aktifleşip daha yeni tarihli Apple TSV satırı
    %67.3 (33.64 / 49.99) döndürdüğünde:
    - Geçmiş %30 satırlar (83.12 TL) tarihsel olarak korunur,
    - Yeni %15 satırlar (33.64 TL) korunur,
    - Aktif iOS oranı otomatik %67.3, MRR 100.93 TL ve rozet 'Apple SBP %15' olur.
    """
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        db.add_all([
            # Eski %30 dönemi (2026-11-21)
            SubscriberLedger(
                subscriber_id="455612656912233",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="standard_paid",
                started_date="2026-11-14",
                converted_or_renewed_date="2026-11-21",
                maturity_or_renewal_date="2026-12-21",
                auto_renew_enabled=False,
                customer_price_try=149.99,
                developer_proceeds_try=83.12,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="iPhone",
            ),
            # Yeni %15 SBP dönemi (2026-12-20) — Apple TSV resmi %15 neti (33.64 TL)
            SubscriberLedger(
                subscriber_id="999888777666555",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date="2026-12-20",
                converted_or_renewed_date="2026-12-20",
                maturity_or_renewal_date="2027-01-20",
                auto_renew_enabled=True,
                customer_price_try=49.99,
                developer_proceeds_try=33.64,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=83.12,  # Otomatik %15 (100.93) güncellenmeli!
                country="TR",
                device_type="iPhone",
            ),
            SubscriptionLifecycleEvent(
                event_date="2026-11-21",
                platform="ios",
                event_type="455612656912233:will_not_renew",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                country="TR",
                device_type="iPhone",
                quantity=1,
            ),
        ])
        db.commit()

        _reconcile_ios_ledger_and_cancellations(db)
        db.commit()
        invalidate_analytics_summary_cache(mark_reconcile=False)
        summary = get_resilient_analytics_summary(db, period="all", use_cache=False)
        fl = summary["financial_ledger"]

        assert fl["realized_gross_try"] == 199.98
        assert fl["realized_net_proceeds_try"] == 116.76  # 83.12 + 33.64 (eski %30 + yeni %15)
        assert fl["ios_proceeds_ratio_pct"] == 67.3
        assert fl["active_paid_mrr_net_try"] == 100.93
        assert "Apple SBP %15" in fl["commission_program_badge"]
    finally:
        db.close()


def test_non_tr_70pct_and_refunded_rows_are_isolated_from_tr_commission_detection():
    """
    Codex P1 Regresyon Koruması:
    1) ABD (country='US') vergisiz %30 Apple komisyonu (%70 net) daha yeni bir tarihte gelse dahi
       TR Apple SBP %15 tespitini kirletmemeli; kendi gerçek net tutarı da TR oranına yuvarlanmamalı.
    2) İade/iptal (status='cancelled' / :refund) satırları onarım döngüsü tarafından asla değiştirilmemeli.
    """
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        db.add_all([
            # Resmi TR %30 satırı (2026-12-01)
            SubscriberLedger(
                subscriber_id="518496644022205",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date="2026-12-01",
                converted_or_renewed_date="2026-12-01",
                maturity_or_renewal_date="2026-12-31",
                auto_renew_enabled=True,
                customer_price_try=49.99,
                developer_proceeds_try=27.70,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=83.12,
                country="TR",
                device_type="iPhone",
            ),
            # Daha yeni tarihli ABD (US) %30 komisyonlu (%70 net, KDV yok, oto-yenileme açık) satırı -> TR SBP %15 sanılmamalı, expected_next_proceeds_try da TR oranına çekilmemeli!
            SubscriberLedger(
                subscriber_id="888777666555444",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="paid_active",
                offer_type="standard_paid",
                started_date="2026-12-05",
                converted_or_renewed_date="2026-12-05",
                maturity_or_renewal_date="2027-01-05",
                auto_renew_enabled=True,
                customer_price_try=213.82,
                developer_proceeds_try=149.67,
                expected_next_price_try=213.82,
                expected_next_proceeds_try=149.67,
                country="US",
                device_type="iPhone",
            ),
            # İade/iptal kaydı (onarımla dokunulmamalı!)
            SubscriberLedger(
                subscriber_id="777666555444333",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                status="cancelled",
                offer_type="standard_paid",
                started_date="2026-11-20",
                converted_or_renewed_date="2026-11-20",
                maturity_or_renewal_date="2026-12-20",
                auto_renew_enabled=False,
                customer_price_try=149.99,
                developer_proceeds_try=100.93,
                expected_next_price_try=0.0,
                expected_next_proceeds_try=0.0,
                country="TR",
                device_type="iPhone",
            ),
            SubscriptionLifecycleEvent(
                event_date="2026-11-22",
                platform="ios",
                event_type="777666555444333:refund",
                product_id="misil_monthly",
                plan_label="Aylık Esnek VIP",
                country="TR",
                device_type="iPhone",
                quantity=1,
            ),
        ])
        db.commit()

        _reconcile_ios_ledger_and_cancellations(db)
        db.commit()
        invalidate_analytics_summary_cache(mark_reconcile=False)
        summary = get_resilient_analytics_summary(db, period="all", use_cache=False)
        fl = summary["financial_ledger"]
        by_sid = {r["subscriber_id"]: r for r in summary["subscriber_ledger"]}

        # TR oranı hâlâ %30 (55.4%) kalmalı; US 149.67 (hem net hem expected_next) ve iade 100.93 aynen korunmalı!
        assert fl["ios_proceeds_ratio_pct"] == 55.4
        assert "Apple %30" in fl["commission_program_badge"]
        assert by_sid["888777666555444"]["developer_proceeds_try"] == 149.67
        assert by_sid["888777666555444"]["expected_next_proceeds_try"] == 149.67
        assert by_sid["777666555444333"]["developer_proceeds_try"] == 100.93
    finally:
        db.close()
