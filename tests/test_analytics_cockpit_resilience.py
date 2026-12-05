import time
from unittest.mock import patch

from app.api.v1.endpoints.analytics import (
    _PIN_BLOCK_UNTIL,
    _PIN_FAILED_ATTEMPTS,
    _PIN_RATE_LIMIT_LOCK,
    _SUMMARY_CACHE_TTL_SEC,
    get_resilient_analytics_summary,
)


def _clear_pin_rate_limit_state():
    with _PIN_RATE_LIMIT_LOCK:
        _PIN_FAILED_ATTEMPTS.clear()
        _PIN_BLOCK_UNTIL.clear()


def test_unauthenticated_login_screen_loads_do_not_trigger_429_lockout(client):
    """
    PIN girmeden yalnızca /admin/analytics veya /api/v1/analytics/dashboard giriş sayfasını
    5+ kez açmak brute-force sayacını artırmamalı ve 429 kilidine düşürmemelidir.
    """
    _clear_pin_rate_limit_state()
    client.cookies.clear()

    for _ in range(8):
        res = client.get("/api/v1/analytics/dashboard")
        assert res.status_code == 200
        assert "Mışıl Kurucu Kokpiti" in res.text

    # Hemen ardından doğru PIN ile giriş yapıldığında 429 almadan 200 OK açılmalıdır
    auth_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
    assert auth_res.status_code == 200
    assert "Dönüşüm Hunisi" in auth_res.text


def test_wrong_pin_brute_force_renders_html_on_dashboard_and_blocks_after_5_attempts(client):
    """Gerçekten hatalı PIN 5 kez gönderildiğinde brute-force koruması devreye girmeli ve dashboard HTML hata ekranı dönmelidir."""
    _clear_pin_rate_limit_state()
    client.cookies.clear()

    for _ in range(5):
        bad_res = client.get("/api/v1/analytics/dashboard", params={"pin": "WRONG-PIN-000"})
        assert bad_res.status_code == 401

    blocked_res = client.get("/api/v1/analytics/dashboard", params={"pin": "WRONG-PIN-000"})
    assert blocked_res.status_code == 429
    assert "Çok fazla hatalı PIN denemesi" in blocked_res.text
    assert "<html" in blocked_res.text.lower()

    _clear_pin_rate_limit_state()


def test_swr_fallback_prevents_500_when_db_raises_and_cache_ttl_exceeds_poll_interval(client, db_session):
    """
    1) _SUMMARY_CACHE_TTL_SEC (25s) >= 15s polling aralığı olmalı.
    2) _LAST_GOOD_SUMMARY_CACHE dolduktan sonra veritabanı hatası oluşursa 500 yerine SWR fallback dönmelidir.
    """
    _clear_pin_rate_limit_state()
    assert _SUMMARY_CACHE_TTL_SEC >= 20.0

    # Önce sağlam bir özet üreterek _LAST_GOOD_SUMMARY_CACHE'i ısıt
    initial_summary = get_resilient_analytics_summary(db_session, period="all", use_cache=True)
    assert "cumulative_kpis" in initial_summary

    # Şimdi _build_analytics_summary içinde geçici DB hatası simüle et
    with patch(
        "app.api.v1.endpoints.analytics._build_analytics_summary",
        side_effect=RuntimeError("Simulated Railway DB lock timeout"),
    ):
        swr_summary = get_resilient_analytics_summary(db_session, period="all", use_cache=True)
        assert swr_summary.get("stale_fallback") is True
        assert "cumulative_kpis" in swr_summary

        dash_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
        assert dash_res.status_code == 200
        assert "Hızlı Önbellek Koruma Modu (SWR)" in dash_res.text


def test_mobile_first_responsive_css_and_fast_cache_hit(client, db_session):
    """Mobil-öncelikli CSS kırılımları (@media (max-width: 768px), 480px, 2x2 grid), önbellek izolasyonu ve <50ms önbellek yanıtı doğrulanır."""
    _clear_pin_rate_limit_state()

    # İlk ısınma
    first = get_resilient_analytics_summary(db_session, period="all", use_cache=True)
    first["cumulative_kpis"]["impressions_total"] = 999999  # Dış mutasyon önbelleği kirletmemeli

    t0 = time.perf_counter()
    cached = get_resilient_analytics_summary(db_session, period="all", use_cache=True)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 50.0
    assert "cumulative_kpis" in cached
    assert cached["cumulative_kpis"]["impressions_total"] != 999999

    dash_res = client.get(
        "/api/v1/analytics/dashboard",
        params={"pin": "MISIL-REV-9842"},
        headers={"X-Forwarded-Proto": "https"},
    )
    assert dash_res.status_code == 200
    assert "Secure" in dash_res.headers.get("set-cookie", "")
    html_text = dash_res.text
    assert "@media (max-width: 768px)" in html_text
    assert "@media (max-width: 480px)" in html_text
    assert "grid-template-columns: repeat(2, minmax(0, 1fr)) !important;" in html_text
    assert "max-width: 100vw !important;" in html_text
    assert "overflow-x: hidden !important;" in html_text
    assert "#conversionBridgeCard .conv-bridge-grid" in html_text
    assert "display: contents !important;" in html_text
    assert "AbortController" in html_text


def test_reactivate_downgrade_rc_t0_dedup_and_trial_will_not_renew_reconcile(client, db_session):
    """
    1) Reactivate with Downgrade yapan iOS abonesinin (started_date=2026-10-30, converted_or_renewed_date=2026-11-15)
       geçici RC_T0_* köprü satırı (started_date=2026-11-15, auto_renew_enabled=False) ile 1-e-1 tekilleştirildiğini,
       auto_renew_enabled=False (will_not_renew) durumunun resmi Apple satırına devredildiğini ve çifte sayımın önlendiğini doğrular.
    2) RevenueCat V2'de will_not_renew olan 7G iOS deneme abonesinin, Apple SUBSCRIPTION (1_3) active_trials_target=1
       bildirse dahi Reconcile Adım 3 tarafından yanlışlıkla tekrar intro_free_trial olarak geri yüklenmediğini doğrular.
    3) Ülke gelir tablosundaki (country_revenue_breakdown) expected_mrr_net_try toplamının, 1 yıl sonraki (Ekim 2027)
       offer_code_trial crossgrade tutarlarını karıştırmadan üstteki projected_total_mrr_net_try ile birebir eşit olduğunu doğrular.
    """
    from app.db.models import SubscriberLedger, SubscriptionLifecycleEvent
    from app.api.v1.endpoints.analytics import (
        _reconcile_ios_ledger_and_cancellations,
        invalidate_analytics_summary_cache,
    )

    db_session.query(SubscriberLedger).delete()
    db_session.query(SubscriptionLifecycleEvent).delete()
    db_session.commit()

    # 1) Resmi Apple satırı: 30 Ekim'de yıllık deneme başlatıp 15 Kasım'da Aylık Esnek VIP'e (149.99 TL) geçen abone
    db_session.add(
        SubscriberLedger(
            subscriber_id="259753775786416",
            platform="ios",
            product_id="misil_monthly",
            plan_label="Aylık Esnek VIP",
            status="paid_active",
            offer_type="standard_paid",
            offer_code_name="7 Günlük Deneme",
            started_date="2026-10-30",
            converted_or_renewed_date="2026-11-15",
            maturity_or_renewal_date="2026-12-15",
            auto_renew_enabled=True,
            customer_price_try=149.99,
            developer_proceeds_try=83.12,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=83.12,
            country="TR",
            device_type="iPhone",
        )
    )
    # Aynı işlem için Apple TSV gelmeden önce açılmış ve RC'de will_not_renew yakalamış geçici T-0 köprü satırı
    db_session.add(
        SubscriberLedger(
            subscriber_id="RC_T0_170003989417085",
            rc_app_user_id="$RCAnonymousID:1ea5e400c34c4fff9022733c342cc93d",
            platform="ios",
            product_id="misil_monthly",
            plan_label="Aylık Esnek VIP",
            status="paid_active",
            offer_type="standard_paid",
            offer_code_name="RevenueCat T-0 Canlı Köprü",
            started_date="2026-11-15",
            converted_or_renewed_date="2026-11-21",
            maturity_or_renewal_date="2026-12-15",
            auto_renew_enabled=False,
            customer_price_try=149.99,
            developer_proceeds_try=83.12,
            expected_next_price_try=0.0,
            expected_next_proceeds_try=0.0,
            country="TR",
            device_type="iPhone",
        )
    )
    # 2) Oto-yenilemesi açık başka bir ücretli aylık abone
    db_session.add(
        SubscriberLedger(
            subscriber_id="455612656912233",
            platform="ios",
            product_id="misil_monthly",
            plan_label="Aylık Esnek VIP",
            status="paid_active",
            offer_type="standard_paid",
            offer_code_name="7 Günlük Deneme",
            started_date="2026-11-14",
            converted_or_renewed_date="2026-11-21",
            maturity_or_renewal_date="2026-12-21",
            auto_renew_enabled=True,
            customer_price_try=149.99,
            developer_proceeds_try=83.12,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=83.12,
            country="TR",
            device_type="iPhone",
        )
    )
    # 3) 17 Kasım'da başlayan ancak RevenueCat V2'de oto-yenilemesini kapatan (will_not_renew) iOS 7G deneme abonesi
    db_session.add(
        SubscriberLedger(
            subscriber_id="700518820757373",
            platform="ios",
            product_id="misil_monthly",
            plan_label="Aylık Esnek VIP",
            status="intro_free_trial",
            offer_type="intro_7d_trial",
            offer_code_name="7 Günlük Deneme",
            started_date="2026-11-17",
            maturity_or_renewal_date="2026-11-24",
            auto_renew_enabled=True,
            customer_price_try=0.0,
            developer_proceeds_try=0.0,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=83.12,
            country="TR",
            device_type="iPhone",
        )
    )
    db_session.add(
        SubscriptionLifecycleEvent(
            event_date="2026-11-17",
            platform="ios",
            event_type="700518820757373:will_not_renew",
            product_id="misil_monthly",
            plan_label="Aylık Esnek VIP",
            country="TR",
            device_type="iPhone",
            quantity=1,
        )
    )
    # 4) Ekim 2027 vadeli, will_change_product seçmiş DamlaEge2026 kodlu abone
    db_session.add(
        SubscriberLedger(
            subscriber_id="658531636670315",
            platform="ios",
            product_id="misil_annual",
            plan_label="Yıllık VIP",
            status="offer_code_trial",
            offer_type="offer_code",
            offer_code_name="DamlaEge2026 ➔ Aylık VIP (149.99 ₺)",
            started_date="2026-10-21",
            maturity_or_renewal_date="2027-10-21",
            auto_renew_enabled=True,
            customer_price_try=0.0,
            developer_proceeds_try=0.0,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=83.12,
            country="TR",
            device_type="iPhone",
        )
    )
    # Geçmiş bir iptal olayı (merged_cancels boş olmasın ki Adım 3 restorable bloğuna girsin)
    db_session.add(
        SubscriptionLifecycleEvent(
            event_date="2026-10-29",
            platform="ios",
            event_type="EVENT:Cancel:2026-10-22:TR:iPhone",
            product_id="misil_monthly",
            plan_label="Aylık Esnek VIP",
            country="TR",
            device_type="iPhone",
            quantity=1,
        )
    )
    db_session.commit()

    # Apple SUBSCRIPTION (1_3) hala active_trials_target=1 bildirirken mutabakatı çalıştır
    changed = _reconcile_ios_ledger_and_cancellations(db_session, active_trials_target=1)
    assert changed is True
    db_session.commit()

    # RC_T0_170003989417085 silinmiş ve bilgileri 259753775786416'ya devredilmiş olmalı
    assert db_session.query(SubscriberLedger).filter_by(subscriber_id="RC_T0_170003989417085").first() is None
    reactivated_row = db_session.query(SubscriberLedger).filter_by(subscriber_id="259753775786416").one()
    assert reactivated_row.rc_app_user_id == "$RCAnonymousID:1ea5e400c34c4fff9022733c342cc93d"
    assert reactivated_row.auto_renew_enabled is False
    assert reactivated_row.expected_next_price_try == 0.0
    assert reactivated_row.converted_or_renewed_date == "2026-11-15"

    # 700518820757373 deneme abonesi cancelled olmuş ve Adım 3 tarafından geri yüklenmemiş olmalı
    trial_wnr_row = db_session.query(SubscriberLedger).filter_by(subscriber_id="700518820757373").one()
    assert trial_wnr_row.status == "cancelled"
    assert trial_wnr_row.auto_renew_enabled is False
    assert trial_wnr_row.expected_next_price_try == 0.0

    invalidate_analytics_summary_cache(mark_reconcile=False)
    summary = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    fl = summary["financial_ledger"]

    # 2 gerçek ücretli abone (299.98 TL Brüt / 166.24 TL Net geçmiş tahsilat), yalnız 1 tanesinin oto-yenilemesi açık (fiili %30 Apple TSV: 83.12 TL Net MRR)
    assert fl["paid_subs_count"] == 2
    assert fl["auto_renewing_paid_subs_count"] == 1
    assert fl["non_renewing_paid_subs_count"] == 1
    assert fl["realized_gross_try"] == 299.98
    assert fl["realized_net_proceeds_try"] == 166.24
    assert fl["active_paid_mrr_net_try"] == 83.12
    assert fl["pipeline_7d_trials_count"] == 0
    assert fl["projected_total_mrr_net_try"] == 83.12

    # Ülke tablosundaki Türkiye MRR değeri ile üst karttaki projected_total_mrr_net_try birebir aynı olmalı
    tr_row = next(c for c in fl["country_revenue_breakdown"] if c["code"] == "TR")
    assert tr_row["expected_mrr_net_try"] == fl["projected_total_mrr_net_try"]


def test_historical_bridge_clicks_purged_once_and_meta_app_installs_sdk_state(db_session):
    """
    v4.56.4:
    1) 2026-11-22 07:38 UTC öncesindeki eski /ios ve /download köprü tıklamaları ensure_historical_seed
       tarafından tek seferlik temizlenmeli (StoreSyncState bridge_reset_v4564_done işaretçisiyle).
    2) Sıfırlamadan sonra gelen yeni Instagram Bio (/download) tıklamaları korunmalı ve tek aktif köprü
       olarak raporlanmalı.
    3) Android doğrudan Meta APP_INSTALLS aktif görünmeli; iOS 14+ ATT/SKAdNetwork ise 4.56.0 (Build 72)
       cihaz sinyali gelene kadar 'waiting_for_review', sinyal gelince 'live' durumuna geçmeli.
    """
    import os
    from datetime import datetime, timezone
    from app.db.models import BridgeClick, AppInstallSignal, StoreSyncState
    from app.api.v1.endpoints.analytics import (
        BRIDGE_RESET_V4564_STATE_KEY,
        ensure_historical_seed,
        get_resilient_analytics_summary,
        invalidate_analytics_summary_cache,
    )

    # Eğer önceki ensure_historical_seed çağrısından marker oluşmuşsa silerek ilk göç anını simüle et
    db_session.query(StoreSyncState).filter(StoreSyncState.state_key == BRIDGE_RESET_V4564_STATE_KEY).delete()
    db_session.query(BridgeClick).delete()
    db_session.query(AppInstallSignal).delete()
    db_session.commit()

    # Eski dönemden (Ekim/Kasım başı) kalma /ios, /download ve /android tıklamaları + yeni dönem /download tıklaması
    old_ts = datetime(2026, 11, 10, 12, 0, 0)
    new_ts = datetime(2026, 11, 22, 9, 0, 0)
    db_session.add_all([
        BridgeClick(
            route_path="/ios",
            channel="meta_ads",
            os_family="ios",
            device_detail="iPhone",
            app_webview="Instagram App",
            target_store="app_store",
            is_bot=False,
            is_unique=True,
            country="TR",
            ip_masked="1.2.3.xxx#1111",
            created_at=old_ts,
        ),
        BridgeClick(
            route_path="/download",
            channel="instagram_bio",
            os_family="android",
            device_detail="Android Phone",
            app_webview="Instagram App",
            target_store="google_play",
            is_bot=False,
            is_unique=True,
            has_fbclid=False,
            country="TR",
            ip_masked="1.2.4.xxx#2222",
            created_at=old_ts,
        ),
        BridgeClick(
            route_path="/download",
            channel="meta_ads",
            os_family="android",
            device_detail="Android Phone",
            app_webview="Facebook App",
            target_store="google_play",
            is_bot=False,
            is_unique=True,
            has_fbclid=True,
            fbclid="IwAR_old_ad_click",
            country="TR",
            ip_masked="1.2.9.xxx#9999",
            created_at=old_ts,
        ),
        BridgeClick(
            route_path="/android",
            channel="google_play_direct",
            os_family="desktop",
            device_detail="Windows (Masaüstü)",
            app_webview="Chrome Mobile",
            target_store="app_store",
            is_bot=False,
            is_unique=True,
            country="TR",
            ip_masked="204.52.101.xxx#e82f",
            created_at=old_ts,
        ),
        BridgeClick(
            route_path="/download",
            channel="instagram_bio",
            os_family="ios",
            device_detail="iPhone",
            app_webview="Instagram App",
            target_store="app_store",
            is_bot=False,
            is_unique=True,
            country="TR",
            ip_masked="5.6.7.xxx#3333",
            created_at=new_ts,
        ),
    ])
    db_session.commit()

    # Göç çalıştığında eski reklam/diğer 3 tıklama (/ios, fbclid'li /download, /android) silinmeli;
    # organik /download (has_fbclid=False) tıklamaları korunmalı (1 eski organik + 1 yeni organik = 2)
    os.environ["MISIL_FORCE_BRIDGE_RESET_IN_TEST"] = "1"
    try:
        ensure_historical_seed(db_session)
    finally:
        os.environ.pop("MISIL_FORCE_BRIDGE_RESET_IN_TEST", None)
    remaining_clicks = db_session.query(BridgeClick).all()
    assert len(remaining_clicks) == 2
    assert all(rc.route_path == "/download" and not rc.has_fbclid for rc in remaining_clicks)

    marker = db_session.query(StoreSyncState).filter(StoreSyncState.state_key == BRIDGE_RESET_V4564_STATE_KEY).first()
    assert marker is not None
    assert marker.snapshot_json.get("purged_bridge_clicks") == 3

    invalidate_analytics_summary_cache(mark_reconcile=False)
    summary_before_sdk = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    assert summary_before_sdk["total_unique_human"] == 2
    assert summary_before_sdk["instagram_bio"]["unique_clicks"] == 2
    assert summary_before_sdk["instagram_bio"]["is_sole_active_bridge"] is True
    assert summary_before_sdk["meta_ads"]["unique_clicks"] == 0

    sdk_info = summary_before_sdk["meta_app_installs_sdk"]
    assert sdk_info["android_direct_app_installs_active"] is True
    assert sdk_info["ios_direct_app_installs_active"] is True
    assert "Bekleniyor" not in sdk_info["ios_sdk_status_badge"]
    assert "🟢 iOS Reklamları" in sdk_info["ios_sdk_status_badge"]
    assert sdk_info["ios_sdk_status"] == "waiting_for_review"
    assert sdk_info["ios_sdk_live_devices"] == 0
    assert "🎯 Meta Reklam Aktif" in summary_before_sdk["platform_split"]["ios"]["meta_chips_1"]

    # iOS 4.56.0 (Build 72) cihazından ilk sinyal geldiğinde durum otomatik 'live' olmalı
    db_session.add(
        AppInstallSignal(
            device_uid="ios_build72_dev1",
            event_type="first_open",
            os_family="ios",
            platform="ios_native",
            app_version="4.56.0",
            country="TR",
            matched_channel="organic_or_asa",
            match_confidence="unmatched",
            created_at=new_ts,
        )
    )
    db_session.commit()
    invalidate_analytics_summary_cache(mark_reconcile=False)
    summary_after_sdk = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    sdk_live = summary_after_sdk["meta_app_installs_sdk"]
    assert sdk_live["ios_direct_app_installs_active"] is True
    assert sdk_live["ios_sdk_status"] == "live"
    assert sdk_live["ios_sdk_live_devices"] == 1
    assert "🟢 iOS Reklamları & SDK Aktif (1 Cihaz)" == sdk_live["ios_sdk_status_badge"]


def test_android_store_metrics_consolidation_no_fake_100_cvr_and_clean_executive_ui(client, db_session):
    """
    1) Android StoreDailyMetric (impressions, page_views, downloads, active_sessions) verilerinin
       kümülatif KPI'lara (impressions_total, store_page_views, visits_and_clicks_total, active_sessions)
       ve platform_split['android'] içerisine konsolide edildiğini doğrular.
    2) Android gösterim veya sayfa ziyareti 0 olduğunda:
       - Büyük sayı (big-num) alanında asla 'Meta APP_INSTALLS' veya 'Doğrudan Play' metni çıkmadığını ('0' sayısal),
       - Android kurulumlarının kendisine bölünerek sahte %100.0 CVR üretilmediğini (%0.0),
       - Kümülatif (Tümü) sekmesinde iOS+Android toplam indirmelerinin yalnızca iOS sayfa ziyaretine bölünerek
         Simpson paradoksu (%37.8) üretmediğini doğrular.
    3) Sekme 1 Ülke Kurulumları tablosunun ve Donut grafiğinin yalnızca iOS değil, iOS + Android toplam kurulumlarını
       konsolide gösterdiğini ve arayüzde 'App ID: 1093539003520092', 'META APP_INSTALLS', 'Opt-in r8' gibi
       kaba mühendislik kodlarının yer almadığını doğrular.
    """
    from app.db.models import BridgeClick, CampaignConfig, StoreDailyMetric
    from app.api.v1.endpoints.analytics import (
        get_resilient_analytics_summary,
        invalidate_analytics_summary_cache,
    )

    db_session.query(BridgeClick).delete()
    db_session.query(CampaignConfig).delete()
    db_session.query(StoreDailyMetric).delete()
    db_session.commit()

    # Senaryo A: Android mağaza gösterimi/sayfa ziyareti henüz 0 iken (181 iOS + 222 Android = 403 Kurulum)
    db_session.add_all([
        StoreDailyMetric(
            metric_date="2026-11-20",
            platform="ios",
            impressions=6448,
            impressions_unique=5211,
            page_views=1062,
            page_views_unique=839,
            downloads_total=181,
            active_sessions=420,
        ),
        StoreDailyMetric(
            metric_date="2026-11-20",
            platform="android",
            impressions=0,
            impressions_unique=0,
            page_views=0,
            page_views_unique=0,
            downloads_total=222,
            active_sessions=0,
        ),
    ])
    db_session.commit()

    invalidate_analytics_summary_cache(mark_reconcile=False)
    s_zero_and = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    ps_all_a = s_zero_and["platform_split"]["all"]
    ps_and_a = s_zero_and["platform_split"]["android"]

    # Büyük sayı alanları metin değil temiz rakam olmalı ve sahte %100 CVR veya %37.8 Simpson paradoksu olmamalı
    assert ps_and_a["impressions_display"] == "0"
    assert ps_and_a["touchpoints_display"] == "0"
    assert ps_and_a["cvr_pct"] == 0.0
    assert ps_all_a["store_cvr_pct"] == 17.0
    assert ps_all_a["cvr_pct"] == 17.0

    # Senaryo B: Android StoreDailyMetric gösterim (3,552) ve sayfa ziyareti (938) + oturum (180) geldiğinde tam konsolidasyon
    and_row = db_session.query(StoreDailyMetric).filter_by(platform="android", metric_date="2026-11-20").one()
    and_row.impressions = 3552
    and_row.impressions_unique = 2800
    and_row.page_views = 938
    and_row.page_views_unique = 760
    and_row.active_sessions = 180
    db_session.commit()

    invalidate_analytics_summary_cache(mark_reconcile=False)
    s_cons = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    kpis_b = s_cons["cumulative_kpis"]
    ps_all_b = s_cons["platform_split"]["all"]
    ps_and_b = s_cons["platform_split"]["android"]

    assert kpis_b["impressions_total"] == 6448 + 3552
    assert kpis_b["store_page_views"] == 1062 + 938
    assert kpis_b["visits_and_clicks_total"] == 2000
    assert kpis_b["downloads_total"] == 403
    assert kpis_b["active_sessions"] == 420 + 180
    assert ps_and_b["impressions_display"] == "3,552"
    assert ps_and_b["touchpoints_display"] == "938"
    assert ps_and_b["cvr_pct"] == round((222 / 938) * 100, 1)
    assert ps_all_b["store_cvr_pct"] == round((403 / 2000) * 100, 1)

    dash_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
    assert dash_res.status_code == 200
    html_txt = dash_res.text

    # Ülke kurulumları konsolide toplam kurulumu (403 Kurulum) göstermeli, teknik kodlar görünür UI'dan kalkmış olmalı
    assert "403 Kurulum" in html_txt
    assert "🍏 iOS + 🤖 Android Reklamları Aktif" in html_txt
    assert "⏳ iOS v4.56.0 Mağaza Onayı Bekleniyor" not in html_txt
    assert "⏳ v4.56.0 Onayda" not in html_txt
    assert "App ID: 1093539003520092" not in html_txt
    assert "🤖 APP_INSTALLS Aktif" not in html_txt
    assert "Opt-in r8" not in html_txt


def test_churn_chips_promo_code_reconcile_and_android_telemetry_derived_impressions(client, db_session):
    """
    1) 4. Aktif VIP kartındaki meta_chips_4 rozetlerinde '2 Paket' yerine tüm platformlarda (all, ios, android)
       iptal sayısı ve churn yüzdesinin ('✖ X İptal (%Y Churn)') yer aldığını doğrular.
    2) DamlaEge2026 kodlu (2027-10-20 vadeli) olup intro_free_trial kalmış iOS #595636574492241 kaydının
       _reconcile_ios_ledger_and_cancellations ile 'offer_code_trial' olarak onarıldığını doğrular.
    3) Doğrulanmış Android telemetrisi (first_open + instagram_bio eşleşmesi + paywall_viewed) mevcutken
       StoreDailyMetric(android) gösterimi 0 olsa dahi Android mağaza gösterimi, mağaza ziyareti ve Bio
       profil trafiğinin 0 kalmadığını doğrular.
    """
    from datetime import datetime, timezone
    from app.db.models import AppInstallSignal, BridgeClick, StoreDailyMetric, SubscriberLedger
    from app.api.v1.endpoints.analytics import (
        get_resilient_analytics_summary,
        invalidate_analytics_summary_cache,
    )

    db_session.query(BridgeClick).delete()
    db_session.query(AppInstallSignal).delete()
    db_session.query(StoreDailyMetric).delete()
    db_session.query(SubscriberLedger).delete()
    db_session.commit()

    db_session.add_all([
        StoreDailyMetric(
            metric_date="2026-11-20",
            platform="ios",
            impressions=10928,
            impressions_unique=7685,
            page_views=1062,
            page_views_unique=829,
            downloads_total=181,
            active_sessions=90,
        ),
        StoreDailyMetric(
            metric_date="2026-11-20",
            platform="android",
            impressions=0,
            impressions_unique=0,
            page_views=0,
            page_views_unique=0,
            downloads_total=225,
            active_sessions=0,
        ),
    ])

    now_ts = datetime(2026, 11, 22, 10, 0, 0, tzinfo=timezone.utc)
    db_session.add_all([
        AppInstallSignal(
            device_uid="and_bio_1",
            event_type="first_open",
            os_family="android",
            platform="android_native",
            app_version="4.55.0",
            country="TR",
            matched_channel="instagram_bio",
            match_confidence="high",
            created_at=now_ts,
        ),
        AppInstallSignal(
            device_uid="and_pw_1",
            event_type="paywall_viewed",
            os_family="android",
            platform="android_native",
            app_version="4.55.0",
            country="TR",
            matched_channel="organic_or_asa",
            match_confidence="unmatched",
            created_at=now_ts,
        ),
        SubscriberLedger(
            subscriber_id="595636574492241",
            platform="ios",
            product_id="misil_annual",
            plan_label="Yıllık VIP",
            status="intro_free_trial",
            offer_type="intro_7d_trial",
            offer_code_name="DamlaEge2026",
            started_date="2026-10-20",
            maturity_or_renewal_date="2027-10-20",
            auto_renew_enabled=True,
            customer_price_try=0.0,
            developer_proceeds_try=0.0,
            expected_next_price_try=599.99,
            expected_next_proceeds_try=332.50,
            country="TR",
            device_type="iPhone",
        ),
        SubscriberLedger(
            subscriber_id="GPA.3393-7847-2790-81158",
            platform="android",
            product_id="misilaylik",
            plan_label="Mışıl Baby Aylık VIP",
            status="intro_free_trial",
            offer_type="intro_7d_trial",
            offer_code_name="Deneme / Promosyon (Google Play)",
            started_date="2026-11-19",
            maturity_or_renewal_date="2026-11-26",
            auto_renew_enabled=True,
            customer_price_try=0.0,
            developer_proceeds_try=0.0,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=109.04,
            country="TR",
            device_type="Android",
        ),
        SubscriberLedger(
            subscriber_id="GPA.3300-4310-2609-37553",
            platform="android",
            product_id="misilaylik",
            plan_label="Mışıl Baby Aylık VIP",
            status="cancelled",
            offer_type="intro_7d_trial",
            offer_code_name="İptal / 72s Onaysız (Google Play)",
            started_date="2026-11-18",
            maturity_or_renewal_date="2026-11-25",
            auto_renew_enabled=False,
            customer_price_try=0.0,
            developer_proceeds_try=0.0,
            expected_next_price_try=0.0,
            expected_next_proceeds_try=0.0,
            country="TR",
            device_type="Android",
        ),
    ])
    db_session.commit()

    invalidate_analytics_summary_cache(mark_reconcile=True)
    summary = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    fl = summary["financial_ledger"]
    ps_all = summary["platform_split"]["all"]
    ps_ios = summary["platform_split"]["ios"]
    ps_and = summary["platform_split"]["android"]

    # 1) DamlaEge2026 kaydı offer_code_trial'a onarılmış olmalı; yalnız 1 aktif deneme (Android) kalmalı
    assert fl["offer_code_subs_count"] == 1
    assert fl["pipeline_7d_trials_count"] == 1
    assert fl["cancelled_subs_count"] == 1
    assert fl["churn_rate_pct"] == round((1 / 3) * 100, 1)

    # 2) 6 Aşamalı Dönüşüm Hunisi: 4. Başlayan VIP (meta_chips_4), 5. İptaller/Churn (meta_chips_5), 6. Net Abone (meta_chips_6)
    assert ps_all["total_vip_count"] == 3
    assert ps_all["cancelled_vip_count"] == 1
    assert ps_all["vip_count"] == 2
    assert ps_all["retention_rate_pct"] == round(100.0 - ps_all["churn_rate_pct"], 1)
    assert ps_all["started_vip_of_dl_pct"] == round((3 / (181 + 225)) * 100, 1)

    assert any("Churn" in ch or "İptal" in ch for ch in ps_all["meta_chips_5"])
    assert any("Churn" in ch or "İptal" in ch for ch in ps_ios["meta_chips_5"])
    assert any("Churn" in ch or "İptal" in ch for ch in ps_and["meta_chips_5"])
    assert not any("Paket" in ch for ch in ps_and["meta_chips_4"] + ps_and["meta_chips_5"] + ps_and["meta_chips_6"])

    dash_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
    assert dash_res.status_code == 200
    assert "4. Başlayan VIP" in dash_res.text
    assert "5. İptaller (Churn)" in dash_res.text
    assert "6. Net Abone" in dash_res.text

    # 3) Canlı Android telemetrisi varken Android mağaza gösterimi ve sayfa ziyareti > 0 türetilmeli
    assert ps_and["impressions"] > 0
    assert ps_and["touchpoints"] > 0
    assert summary["instagram_bio"]["android_clicks"] >= 1


def test_period_filter_updates_funnel_ledger_and_tabs(client, db_session):
    """
    v4.56.14:
    Üst bardaki dönem seçici ('all', '7d', 'yesterday', 'today') değiştirildiğinde:
    1) 6 aşamalı Dönüşüm Hunisi (platform_split['all'/'ios'/'android']: impressions, touchpoints, downloads,
       total_vip_count, cancelled_vip_count, vip_count),
    2) Sekme 1 timeline_days ve edinim kanalları (aso_attribution_matrix),
    3) Sekme 2 Abone Defteri (subscriber_ledger) ve Ülke Gelirleri (country_revenue_breakdown),
    4) Sekme 3 Ürün Kullanımı & Paywall Hunisi (product_funnel)
    seçilen zaman penceresine göre dinamik olarak süzülmeli; 'all' ile 'today'/'yesterday'/'7d' aynı kalmamalıdır.
    """
    from datetime import datetime, timedelta, timezone
    from app.db.models import AppInstallSignal, BridgeClick, StoreDailyMetric, SubscriberLedger
    from app.api.v1.endpoints.analytics import (
        get_resilient_analytics_summary,
        invalidate_analytics_summary_cache,
    )

    db_session.query(BridgeClick).delete()
    db_session.query(AppInstallSignal).delete()
    db_session.query(StoreDailyMetric).delete()
    db_session.query(SubscriberLedger).delete()
    db_session.commit()

    tz_tr = timezone(timedelta(hours=3))
    now_tr = datetime.now(tz_tr)
    today_str = now_tr.strftime("%Y-%m-%d")
    yesterday_str = (now_tr - timedelta(days=1)).strftime("%Y-%m-%d")
    old_20d_str = (now_tr - timedelta(days=20)).strftime("%Y-%m-%d")
    old_20d_utc = (now_tr - timedelta(days=20)).astimezone(timezone.utc).replace(tzinfo=None)
    today_utc = now_tr.astimezone(timezone.utc).replace(tzinfo=None)

    # 20 gün önce yüksek gösterim/indirme vs dün ve bugün daha düşük günlük metrikler
    db_session.add_all([
        StoreDailyMetric(
            metric_date=old_20d_str,
            platform="ios",
            impressions=5000,
            impressions_unique=4000,
            page_views=800,
            page_views_unique=650,
            downloads_total=120,
            downloads_search=90,
            downloads_referrer=20,
            downloads_browse=10,
            active_sessions=300,
        ),
        StoreDailyMetric(
            metric_date=yesterday_str,
            platform="ios",
            impressions=400,
            impressions_unique=320,
            page_views=60,
            page_views_unique=50,
            downloads_total=12,
            downloads_search=8,
            downloads_referrer=3,
            downloads_browse=1,
            active_sessions=40,
        ),
        StoreDailyMetric(
            metric_date=old_20d_str,
            platform="android",
            impressions=2000,
            impressions_unique=1500,
            page_views=350,
            page_views_unique=280,
            downloads_total=80,
            active_sessions=110,
        ),
        StoreDailyMetric(
            metric_date=yesterday_str,
            platform="android",
            impressions=150,
            impressions_unique=120,
            page_views=30,
            page_views_unique=25,
            downloads_total=8,
            active_sessions=15,
        ),
    ])

    # 20 gün önce başlayan eski abone vs bugün başlayan yeni abone
    db_session.add_all([
        SubscriberLedger(
            subscriber_id="OLD_SUB_20D_111111",
            platform="ios",
            product_id="misil_monthly",
            plan_label="Aylık Esnek VIP",
            status="paid_active",
            offer_type="standard_paid",
            offer_code_name="7 Günlük Deneme",
            started_date=old_20d_str,
            converted_or_renewed_date=old_20d_str,
            maturity_or_renewal_date=(now_tr + timedelta(days=10)).strftime("%Y-%m-%d"),
            auto_renew_enabled=True,
            customer_price_try=149.99,
            developer_proceeds_try=83.12,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=83.12,
            country="TR",
            device_type="iPhone",
        ),
        SubscriberLedger(
            subscriber_id="TODAY_SUB_222222",
            platform="ios",
            product_id="misil_annual",
            plan_label="Yıllık VIP",
            status="paid_active",
            offer_type="standard_paid",
            offer_code_name="Doğrudan Yıllık",
            started_date=today_str,
            converted_or_renewed_date=today_str,
            maturity_or_renewal_date=(now_tr + timedelta(days=365)).strftime("%Y-%m-%d"),
            auto_renew_enabled=True,
            customer_price_try=599.99,
            developer_proceeds_try=332.50,
            expected_next_price_try=599.99,
            expected_next_proceeds_try=332.50,
            country="DE",
            device_type="iPhone",
        ),
    ])

    # Sinyaller: 20 gün önce 2 paywall_viewed, bugün 1 paywall_viewed
    db_session.add_all([
        AppInstallSignal(
            device_uid="old_dev_1",
            event_type="paywall_viewed",
            os_family="ios",
            platform="ios_native",
            app_version="4.55.0",
            country="TR",
            created_at=old_20d_utc,
        ),
        AppInstallSignal(
            device_uid="old_dev_2",
            event_type="paywall_viewed",
            os_family="android",
            platform="android_native",
            app_version="4.55.0",
            country="TR",
            created_at=old_20d_utc,
        ),
        AppInstallSignal(
            device_uid="today_dev_1",
            event_type="paywall_viewed",
            os_family="ios",
            platform="ios_native",
            app_version="4.56.0",
            country="DE",
            created_at=today_utc,
        ),
    ])
    db_session.commit()

    invalidate_analytics_summary_cache(mark_reconcile=False)
    s_all = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    s_7d = get_resilient_analytics_summary(db_session, period="7d", use_cache=False)
    s_yest = get_resilient_analytics_summary(db_session, period="yesterday", use_cache=False)
    s_today = get_resilient_analytics_summary(db_session, period="today", use_cache=False)

    # 1) Tüm Zamanlar vs Son 7 Gün vs Dün vs Bugün: Mağaza gösterimi ve kurulumlar döneme göre değişmeli
    assert s_all["platform_split"]["all"]["impressions"] == 5000 + 400 + 2000 + 150
    assert s_all["platform_split"]["all"]["downloads"] == 120 + 12 + 80 + 8
    assert s_7d["platform_split"]["all"]["impressions"] == 400 + 150
    assert s_7d["platform_split"]["all"]["downloads"] == 12 + 8
    assert s_yest["platform_split"]["all"]["impressions"] == 400 + 150
    assert s_yest["platform_split"]["all"]["downloads"] == 12 + 8
    assert s_today["platform_split"]["all"]["impressions"] == 0

    # 2) Abone Defteri ve Dönüşüm Hunisi VIP sayısı seçilen döneme göre filtrelenmeli
    assert len(s_all["subscriber_ledger"]) == 2
    assert s_all["platform_split"]["all"]["total_vip_count"] == 2
    assert len(s_today["subscriber_ledger"]) == 1
    assert s_today["subscriber_ledger"][0]["subscriber_id"] == "TODAY_SUB_222222"
    assert s_today["platform_split"]["all"]["total_vip_count"] == 1
    assert s_today["platform_split"]["all"]["vip_count"] == 1

    # 3) Ürün Hunisi (Paywall) sinyalleri seçilen döneme göre filtrelenmeli
    assert s_all["product_funnel"]["paywall_funnel"]["paywall_viewed"] == 3
    assert s_today["product_funnel"]["paywall_funnel"]["paywall_viewed"] == 1

    # 4) Dashboard HTML çıktısı da period parametresine göre güncellenmeli ve Mışıl Baby kurumsal marka tokenlarını barındırmalı
    res_all = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842", "period": "all"})
    res_today = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842", "period": "today"})
    assert res_all.status_code == 200
    assert res_today.status_code == 200
    assert "#111111" in res_all.text
    assert "#222222" in res_all.text
    assert "#111111" not in res_today.text
    assert "#222222" in res_today.text
    assert "Bugün (TSİ)" in res_today.text
    # Mışıl Baby kurumsal renk ve tasarım tokenları (Sıcak Kaşmir #13101C, Kehribar #F4A261, Pişmiş Toprak #C86446, Adaçayı #74C69D)
    assert "#13101C" in res_all.text
    assert "#F4A261" in res_all.text
    assert "#C86446" in res_all.text
    assert "#74C69D" in res_all.text
    assert "#2C201A" in res_all.text
    # .card-desc ve .step-sub açıklamaları .sr-only ile gizlenmemiş olmalı, jenerik Tailwind rgba kalıntıları temizlenmiş olmalı ve --stage-N-rgb dinamik tema değişkenleri kullanılmalı
    assert ".sr-only,\n        .card-desc" not in res_all.text
    assert "rgba(79, 70, 229" not in res_all.text
    assert "rgba(220,38,38" not in res_all.text
    assert "rgba(13,148,136" not in res_all.text
    assert "--stage-1-rgb:" in res_all.text
    assert "rgba(var(--stage-1-rgb)," in res_all.text
    assert "rgba(var(--stage-6-rgb)," in res_all.text
    # v4.56.16: Gerçek Kurumsal Logo (/icon-192.png), Favicon/PWA, Mobil Alt Navigasyon Barı (cockpitMobileBottomDock),
    # Mobil Net MRR/VIP Rozeti (mobileHeaderMrrBadge), 2 satır line-clamp ve 6'lı Pastel Kart Dokuları (--soft-*-card)
    assert "/icon-192.png" in res_all.text
    assert "/apple-touch-icon.png" in res_all.text
    assert "/favicon.ico" in res_all.text
    assert "cockpitMobileBottomDock" in res_all.text
    assert "mobileHeaderMrrBadge" in res_all.text
    assert "--soft-peach-card:" in res_all.text
    assert "--soft-emerald-card:" in res_all.text
    assert "stage-card-1" in res_all.text
    assert "stage-card-6" in res_all.text
    assert "-webkit-line-clamp: 2" in res_all.text
    # v4.58.22: Mobil tablo ve rakam görünürlüğü — hiçbir sekmede (Tab 1..Tab 7) tablo sütunları nth-child ile gizlenmemeli,
    # yatay dokunmatik kaydırma + sol sticky ilk sütun aktif olmalı
    assert "#tabPane_tab1 .tab1-sec-channels table th:nth-child(2)" not in res_all.text
    assert "#tabPane_tab1 .tab1-sec-channels table th:nth-child(4)" not in res_all.text
    assert "#storeReconciliationCard table th:nth-child(3)" not in res_all.text
    assert "#countryRevenueCard table th:nth-child(2)" not in res_all.text
    assert "#countryRevenueCard table th:nth-child(4)" not in res_all.text
    assert "#appleLedgerCard table th:nth-child(5)" not in res_all.text
    assert "#appleLedgerCard table th:nth-child(6)" not in res_all.text
    assert "#appleLedgerCard table th:nth-child(10)" not in res_all.text
    assert "#onboardingNineStepFunnelCard table th:nth-child(3)" not in res_all.text
    assert "#onboardingNineStepFunnelCard table th:nth-child(5)" not in res_all.text
    assert ".tab3-sec-cohort table th:nth-child(4)" not in res_all.text
    assert "#tabPane_tab4 table th:nth-child(3)" not in res_all.text
    assert "#notificationHistoryCard table td:nth-child(3)" in res_all.text
    assert "#babyFamilyDirectoryTable th:nth-child(2)" in res_all.text
    assert "#dataGovernanceMatrixCard table th:nth-child(3)" not in res_all.text
    assert "#syncPipelinesStatusCard table th:nth-child(2)" not in res_all.text
    assert ".table-wrap table th:first-child" in res_all.text
    assert "overscroll-behavior-x: contain" in res_all.text
    assert "word-break: break-word !important;\n          }" not in res_all.text
    import re
    assert not re.search(r"nth-child\(\d+\)[^{]*\{[^}]*display:\s*none", res_all.text)
    for idx, tab_id in enumerate(("tabPane_tab1", "tabPane_tab2", "tabPane_tab3", "tabPane_tab4", "tabPane_tab5", "tabPane_tab6", "tabPane_tab7")):
        start_pos = res_all.text.index(f'id="{tab_id}"')
        next_pos = len(res_all.text)
        for other_id in ("tabPane_tab1", "tabPane_tab2", "tabPane_tab3", "tabPane_tab4", "tabPane_tab5", "tabPane_tab6", "tabPane_tab7"):
            if other_id == tab_id:
                continue
            pos = res_all.text.find(f'id="{other_id}"')
            if pos > start_pos and pos < next_pos:
                next_pos = pos
        tab_html = res_all.text[start_pos:next_pos]
        assert 'class="table-wrap' in tab_html, f"{tab_id} içinde .table-wrap bulunamadı"
        assert "<table" in tab_html, f"{tab_id} içinde <table> bulunamadı"
    # PIN giriş ekranında da gerçek logo ve favicon yer almalı
    res_login = client.get("/api/v1/analytics/dashboard")
    assert res_login.status_code == 200
    assert "/icon-192.png" in res_login.text
    assert "/apple-touch-icon.png" in res_login.text


def test_store_review_reply_endpoint_and_cockpit_rendering(client, db_session, monkeypatch):
    """
    v4.56.17: Kurucu Kokpiti (Sekme 4: Mağaza Yorumları) üzerinden POST /api/v1/analytics/review-reply
    ile Apple App Store Connect API (customerReviewResponses) veya Google Play API (reviews:reply)
    geliştirici yanıtı gönderilebilmeli, OFFICIAL_STORE_BASELINE['store_reviews'] güncellenmeli
    ve kokpit HTML çıktısında geliştirici yanıtı ve yanıtlama çekmecesi yer almalıdır.
    """
    import json
    from app.api.v1.endpoints import analytics as analytics_ep

    with analytics_ep._BASELINE_LOCK:
        analytics_ep.OFFICIAL_STORE_BASELINE["store_reviews"] = [
            {
                "review_id": "00000195-dc80-1b03-7317-e4ad00000000",
                "store": "App Store",
                "platform": "ios",
                "badge": "🍏 iOS",
                "rating": 1,
                "title": "İki günde bir bozuluyor",
                "body": "Asla uyku ve uyanma saatlerini düzgün kaydetmiyor...",
                "author": "Rabia Özcan Kahya",
                "date": "21.11.2026",
                "response_id": "",
                "response_body": "",
                "response_state": "",
                "response_date": "",
            }
        ]

    # 1) Yetkisiz çağrılar 401 dönmeli
    unauth = client.post(
        "/api/v1/analytics/review-reply",
        json={
            "review_id": "00000195-dc80-1b03-7317-e4ad00000000",
            "response_body": "Merhaba Rabia Hanım, güncelleme ile çözüldü.",
            "platform": "ios",
        },
    )
    assert unauth.status_code == 401

    # 2) Mock _submit_store_review_reply_sync veya urllib.request.urlopen ile başarılı yanıt
    class _FakeHttpResp:
        status = 201

        def __enter__(self):
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            return False

        def read(self):
            return json.dumps(
                {
                    "data": {
                        "id": "40000195-dc80-1b03-7317-e4ad00000000",
                        "type": "customerReviewResponses",
                        "attributes": {
                            "responseBody": "Merhaba Rabia Hanım, 21 Kasım güncellemesiyle sorun tamamen giderildi.",
                            "state": "PENDING_PUBLISH",
                        },
                    }
                }
            ).encode("utf-8")

    monkeypatch.setattr(analytics_ep.urllib.request, "urlopen", lambda req, timeout=10: _FakeHttpResp())
    monkeypatch.setattr(analytics_ep.jwt, "encode", lambda *a, **kw: "mock_asc_jwt_token")
    monkeypatch.setenv("ASC_PRIVATE_KEY", "MOCK_KEY")

    res_reply = client.post(
        "/api/v1/analytics/review-reply",
        params={"pin": "MISIL-REV-9842"},
        json={
            "review_id": "00000195-dc80-1b03-7317-e4ad00000000",
            "response_body": "Merhaba Rabia Hanım, 21 Kasım güncellemesiyle sorun tamamen giderildi.",
            "platform": "ios",
        },
    )
    assert res_reply.status_code == 200
    body_json = res_reply.json()
    assert body_json["status"] == "ok"
    assert body_json["review_id"] == "00000195-dc80-1b03-7317-e4ad00000000"
    assert body_json["response_state"] == "PENDING_PUBLISH"

    # 3) Kokpit HTML çıktısında hem geliştirici yanıtı hem de submitStoreReviewReply fonksiyonu yer almalı
    dash_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
    assert dash_res.status_code == 200
    assert "submitStoreReviewReply" in dash_res.text
    assert "Mışıl Baby Geliştirici Yanıtı" in dash_res.text
    assert "21 Kasım güncellemesiyle sorun tamamen giderildi" in dash_res.text


def test_nine_step_onboarding_funnel_and_15pct_sbp_revenue_reconciliation(client, db_session):
    """
    v4.57.4:
    1) 9 Adımlı Kullanıcı Onboarding İlerleme Analizi (onboarding_step_viewed_0..9) sıfır statik/sahte veri ilkesiyle
       boş veritabanında 0 cihaz ve 'Veri Yok' döndürmeli; gerçek AppInstallSignal kayıtları geldiğinde aynı device_uid
       tekrarlarını tekilleştirerek adım adım geçiş (%) ve kayıp (drop-off) oranlarını tüm platformlar (all/ios/android)
       için doğru hesaplamalı.
    2) Apple Small Business Program (%15 komisyon -> 0.67292 net oran) ve Google Play (%15 komisyon -> 0.727 net oran)
       onayları sonrasında geçmiş %30 komisyonlu TSV satırları (83.12 TL / 332.49 TL) geçmiş tahsilat (realized_net_proceeds_try)
       olarak korunurken, ileriye dönük aktif MRR ve deneme vade beklentilerini %15 tabanının (100.93 TL / 403.75 TL) altına
       çekmemeli; vade günü (7. gün) gelen denemeler Tab 2 Kart 3'te 0.00 TL'ye düşmeyip toplam pipeline (+109.04 TL) olarak
       gösterilmeli.
    """
    from datetime import datetime, timezone
    from app.db.models import AppInstallSignal, SubscriberLedger, SubscriptionLifecycleEvent
    from app.api.v1.endpoints.analytics import (
        ANDROID_15_PROCEEDS_RATIO,
        IOS_SBP_15_PROCEEDS_RATIO,
        _build_analytics_summary,
        get_dynamic_proceeds_ratio,
        invalidate_analytics_summary_cache,
        observe_proceeds_ratio,
    )

    AppInstallSignal.__table__.create(bind=db_session.get_bind(), checkfirst=True)
    SubscriberLedger.__table__.create(bind=db_session.get_bind(), checkfirst=True)
    SubscriptionLifecycleEvent.__table__.create(bind=db_session.get_bind(), checkfirst=True)
    db_session.query(AppInstallSignal).delete()
    db_session.query(SubscriberLedger).delete()
    db_session.query(SubscriptionLifecycleEvent).delete()
    db_session.commit()

    # 1) Boş veritabanında sıfır statik veri kontrolü
    empty_sum = _build_analytics_summary(db_session, period="all")
    empty_onb = empty_sum["onboarding_step_funnel"]
    assert empty_onb["has_telemetry_data"] is False
    assert empty_onb["total_tracked_onboarding_devices"] == 0
    assert empty_onb["step0_to_step9_completion_pct"] is None
    assert len(empty_onb["steps"]) == 10
    assert all(st["unique_devices"] == 0 and st["retention_from_prev_pct"] is None for st in empty_onb["steps"])

    # 2) Gerçek cihaz sinyalleri:
    # - ios_dev_1: Adım 0..9 tamamlar + paywall_viewed + paywall_cta_clicked + vip_started (Adım 0 ve 1'i 2 kez görüntüler -> tekilleştirilmeli)
    # - ios_dev_2: Adım 0..4'e kadar gelir, Adım 5'te düşer
    # - and_dev_1: Adım 0..9 tamamlar + paywall_viewed
    now_utc = datetime.now(timezone.utc)
    signals_to_seed = []
    for step_idx in range(10):
        signals_to_seed.append(
            AppInstallSignal(
                device_uid="ios_dev_1",
                event_type=f"onboarding_step_viewed_{step_idx}",
                os_family="ios",
                platform="ios_native",
                created_at=now_utc,
            )
        )
        signals_to_seed.append(
            AppInstallSignal(
                device_uid="and_dev_1",
                event_type=f"onboarding_step_viewed_{step_idx}",
                os_family="android",
                platform="android_native",
                created_at=now_utc,
            )
        )
    # Tekrarlı (duplicate) sinyal: ios_dev_1 Adım 0 ve Adım 1'i tekrar açsa bile unique_devices artmamalı
    signals_to_seed.append(
        AppInstallSignal(
            device_uid="ios_dev_1",
            event_type="onboarding_step_viewed_0",
            os_family="ios",
            platform="ios_native",
            created_at=now_utc,
        )
    )
    for step_idx in range(5):
        signals_to_seed.append(
            AppInstallSignal(
                device_uid="ios_dev_2",
                event_type=f"onboarding_step_viewed_{step_idx}",
                os_family="ios",
                platform="ios_native",
                created_at=now_utc,
            )
        )
    db_session.add_all(signals_to_seed)

    # 3) Dinamik Apple komisyon oranı (%30 fiili TSV <-> %15 SBP otomatik geçiş) & 7. gün vade mutabakatı testi:
    observed_ios_30 = observe_proceeds_ratio("ios", 149.99, 83.12, event_date="2026-11-21")
    assert abs(observed_ios_30 - 0.55417) <= 0.001
    observed_ios_15 = observe_proceeds_ratio("ios", 149.99, 100.93, event_date="2026-12-20")
    assert observed_ios_15 >= IOS_SBP_15_PROCEEDS_RATIO
    assert get_dynamic_proceeds_ratio("android") >= ANDROID_15_PROCEEDS_RATIO

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    db_session.add_all([
        # Oto-yenilemesi açık aktif ücretli iOS abone (geçmiş tahsilat 83.12 TL korunmalı, gelecek MRR 100.93 TL olmalı)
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
            auto_renew_enabled=True,
            customer_price_try=149.99,
            developer_proceeds_try=83.12,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=83.12,
            country="TR",
            device_type="iPhone",
        ),
        # Oto-yenilemesi kapalı (will_not_renew) ücretli iOS abone (geçmiş tahsilata dahil, gelecek MRR'a dahil değil)
        SubscriberLedger(
            subscriber_id="602650322813562",
            rc_app_user_id="$RCAnonymousID:602650322813562",
            platform="ios",
            product_id="misil_monthly",
            plan_label="Aylık Esnek VIP",
            status="paid_active",
            offer_type="standard_paid",
            started_date="2026-10-20",
            converted_or_renewed_date="2026-10-27",
            maturity_or_renewal_date="2026-11-27",
            auto_renew_enabled=False,
            customer_price_try=149.99,
            developer_proceeds_try=83.12,
            expected_next_price_try=0.0,
            expected_next_proceeds_try=0.0,
            country="TR",
            device_type="iPhone",
        ),
        # Bugün vadesi dolan (7/7 gün mutabakatında) Android 7G deneme abonesi (+109.04 TL Net)
        SubscriberLedger(
            subscriber_id="GPA.3393-7847-2790-81158",
            platform="android",
            product_id="misilaylik",
            plan_label="Mışıl Baby Aylık VIP",
            status="intro_free_trial",
            offer_type="intro_7d_trial",
            started_date="2026-11-19",
            converted_or_renewed_date="2026-11-19",
            maturity_or_renewal_date=today_str,
            auto_renew_enabled=True,
            customer_price_try=0.0,
            developer_proceeds_try=0.0,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=109.04,
            country="TR",
            device_type="Android",
        ),
        SubscriptionLifecycleEvent(
            event_date="2026-10-27",
            platform="ios",
            event_type="602650322813562:will_not_renew",
            product_id="misil_monthly",
            plan_label="Aylık Esnek VIP",
            country="TR",
            device_type="iPhone",
            quantity=1,
        ),
    ])
    db_session.commit()

    invalidate_analytics_summary_cache(mark_reconcile=True)
    summary = _build_analytics_summary(db_session, period="all")
    onb = summary["onboarding_step_funnel"]

    assert onb["has_telemetry_data"] is True
    assert onb["total_tracked_onboarding_devices"] == 3
    assert onb["steps"][0]["unique_devices"] == 3
    assert onb["steps"][0]["raw_events"] == 4  # ios_dev_1 duplicate sinyali ham sayıda 4, tekil cihazda 3 olmalı
    assert onb["steps"][4]["unique_devices"] == 3
    assert onb["steps"][5]["unique_devices"] == 2
    assert onb["steps"][5]["dropoff_from_prev_count"] == 1
    assert onb["steps"][5]["dropoff_from_prev_pct"] == 33.3
    assert onb["steps"][9]["unique_devices"] == 2
    assert onb["step0_to_step9_completion_pct"] == 66.7
    assert onb["biggest_dropoff_step"]["step_number"] == 5

    # Platform kırılımı: iOS 2 başlangıç -> 1 tamamlama (%50), Android 1 başlangıç -> 1 tamamlama (%100)
    onb_ios = summary["platform_split"]["ios"]["onboarding_step_funnel"]
    onb_and = summary["platform_split"]["android"]["onboarding_step_funnel"]
    assert onb_ios["steps"][0]["unique_devices"] == 2
    assert onb_ios["steps"][9]["unique_devices"] == 1
    assert onb_ios["step0_to_step9_completion_pct"] == 50.0
    assert onb_and["steps"][0]["unique_devices"] == 1
    assert onb_and["steps"][9]["unique_devices"] == 1
    assert onb_and["step0_to_step9_completion_pct"] == 100.0

    # Finansal mutabakat kontrolü:
    fl = summary["financial_ledger"]
    assert fl["paid_subs_count"] == 2
    assert fl["auto_renewing_paid_subs_count"] == 1
    assert fl["non_renewing_paid_subs_count"] == 1
    assert fl["realized_net_proceeds_try"] == 166.24  # Geçmiş %30 tahsilat (83.12 * 2) asla bozulmaz
    assert fl["active_paid_mrr_net_try"] == 83.12     # Veritabanındaki fiili Apple %30 TSV oranı (83.12 TL)
    assert fl["reconciling_7d_trials_count"] == 1
    assert fl["reconciling_7d_mrr_net_try"] == 109.04
    assert fl["pipeline_7d_mrr_net_try"] == 109.04
    assert fl["projected_total_mrr_net_try"] == 192.16  # 83.12 + 109.04

    # Otomatik Sıfır Statik Veri Denetim Motoru (zero_static_data_audit) kontrolü:
    z_audit = summary["zero_static_data_audit"]
    assert z_audit["all_passed"] is True
    assert z_audit["contracts_checked"] == 5
    assert z_audit["contracts_passed"] == 5
    assert z_audit["contracts"]["onboarding_9step_live_db"]["tracked_unique_devices"] == 3

    dash_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
    assert dash_res.status_code == 200
    assert 'id="onboardingNineStepFunnelCard"' in dash_res.text
    assert 'id="onboardingNineStepTbody"' in dash_res.text
    assert 'id="zeroStaticAuditBadge"' in dash_res.text
    assert 'id="sideKpiOnb"' in dash_res.text
    assert 'id="convOnbCompPill"' in dash_res.text
    assert "function jumpToOnboardingFunnel()" in dash_res.text
    assert "function toggleVerboseDescriptions()" in dash_res.text
    assert "function filterTab1Category(cat)" in dash_res.text
    assert "function filterTab3Category(cat)" in dash_res.text
    assert "🧭 3. Onboarding & Ürün" in dash_res.text
    assert "9 Adımlı Kullanıcı Onboarding" in dash_res.text
    assert "Her İki Mağaza 5.0 ★ Tam Puan" not in dash_res.text
    assert "★ 5.0 (" not in dash_res.text
    assert "body:not(.show-verbose-desc) .step-sub:not(.desc-expanded)" in dash_res.text
    assert "İlk Açılış (first_open):" not in dash_res.text
    assert "Paywall Gösterimi (paywall_viewed):" not in dash_res.text
    assert dash_res.text.index('id="onboardingNineStepFunnelCard"') < dash_res.text.index("📱 UYGULAMA OTURUMLARI")
    assert "+109.04 ₺" in dash_res.text
    assert "1/2 Oto-Yenileme" in dash_res.text


def test_dynamic_star_distribution_and_satisfaction_pulse_flow(client, db_session):
    """
    v4.57.7:
    1) Mağaza genel puanı (apple_overall_rating: 4.6, apple_overall_ratings_count: 10 -> +4 yorumsuz oy) ile
       yazılı yorumların (5★: 5 kişi, 1★: 1 kişi -> yazılı ortalama 4.3 ★) iOS ve Android için ayrı ayrı
       5★..1★ yıldız çubuğu ve adetlerinin dinamik hesaplanmasını doğrular.
    2) Rabia Özcan Kahya (1★) ve benzeri sorun yaşayan kullanıcılara kokpit üzerinden tek tıkla
       Memnuniyet & Çözüm Yoklaması (POST /satisfaction-pulse, GET /satisfaction-pulse/active,
       POST /satisfaction-pulse/respond) akışını doğrular.
    """
    from app.api.v1.endpoints import analytics as analytics_ep
    from app.db.models import Feedback

    with analytics_ep._BASELINE_LOCK:
        analytics_ep.OFFICIAL_STORE_BASELINE["apple_overall_rating"] = 4.6
        analytics_ep.OFFICIAL_STORE_BASELINE["apple_overall_ratings_count"] = 10
        analytics_ep.OFFICIAL_STORE_BASELINE["store_reviews"] = [
            {"review_id": "ios_r1", "store": "App Store", "platform": "ios", "badge": "🍏 iOS", "rating": 5, "title": "Harika", "body": "Çok iyi", "author": "Anne 1", "date": "25.11.2026"},
            {"review_id": "ios_r2", "store": "App Store", "platform": "ios", "badge": "🍏 iOS", "rating": 5, "title": "Süper", "body": "Çok memnunuz", "author": "Anne 2", "date": "24.11.2026"},
            {"review_id": "ios_r3", "store": "App Store", "platform": "ios", "badge": "🍏 iOS", "rating": 5, "title": "Kurtarıcı", "body": "Gece uyuduk", "author": "Anne 3", "date": "23.11.2026"},
            {"review_id": "ios_r4", "store": "App Store", "platform": "ios", "badge": "🍏 iOS", "rating": 5, "title": "Mükemmel", "body": "5 yıldız", "author": "Anne 4", "date": "22.11.2026"},
            {"review_id": "ios_r5", "store": "App Store", "platform": "ios", "badge": "🍏 iOS", "rating": 5, "title": "Başarılı", "body": "Tavsiye ederim", "author": "Anne 5", "date": "22.11.2026"},
            {"review_id": "ios_rabia", "store": "App Store", "platform": "ios", "badge": "🍏 iOS", "rating": 1, "title": "İki günde bir bozuluyor", "body": "Uyku saatlerini kaydetmiyor", "author": "Rabia Özcan Kahya", "date": "21.11.2026"},
        ]

    analytics_ep.invalidate_analytics_summary_cache(mark_reconcile=False)
    s_res = client.get("/api/v1/analytics/summary", params={"pin": "MISIL-REV-9842"})
    assert s_res.status_code == 200
    s_data = s_res.json()

    sd_ios = s_data["reviews_star_distribution"]["ios"]
    sd_and = s_data["reviews_star_distribution"]["android"]
    assert sd_ios["written_count"] == 6
    assert sd_ios["written_avg"] == 4.3
    assert sd_ios["overall_count"] == 10
    assert sd_ios["overall_avg"] == 4.6
    assert sd_ios["silent_ratings_count"] == 4
    assert sd_ios["written_counts"]["5"] == 5
    assert sd_ios["counts"]["5"] == 9  # 5 yazılı 5★ + 4 yorumsuz 5★ = 9 (9*5 + 1*1 = 46 / 10 = 4.6 ★)
    assert sd_ios["counts"]["4"] == 0
    assert sd_ios["counts"]["1"] == 1
    assert sd_and["written_count"] == 0

    # Kokpitten Rabia Hanım'ın yorumu için Çözüm Yoklaması başlat
    cfg_res = client.post(
        "/api/v1/analytics/satisfaction-pulse",
        params={"pin": "MISIL-REV-9842"},
        json={
            "active": True,
            "target_platform": "ios",
            "topic_key": "sleep_save_fix",
            "title_tr": "Uyku ve uyanma saatleri kaydı iyileştirildi",
            "question_tr": "Son güncellememizden sonra uyku kayıtlarınız sorunsuz çalışıyor mu?",
            "reference_author": "Rabia Özcan Kahya",
            "reference_review_id": "ios_rabia",
            "reset_counters": True,
        },
    )
    assert cfg_res.status_code == 200
    assert cfg_res.json()["satisfaction_pulse"]["active"] is True

    # iOS cihaz aktif yoklamayı görmeli, Android cihaz görmemeli (target_platform=ios)
    act_ios = client.get("/api/v1/analytics/satisfaction-pulse/active", params={"platform": "ios", "device_uid": "dev_rabia_1"})
    act_and = client.get("/api/v1/analytics/satisfaction-pulse/active", params={"platform": "android", "device_uid": "dev_and_1"})
    assert act_ios.status_code == 200
    assert act_ios.json()["active"] is True
    assert act_and.json()["active"] is False

    # 1. Cihaz 'satisfied' yanıtı verir -> mağazaya yönlendirilir
    r1 = client.post(
        "/api/v1/analytics/satisfaction-pulse/respond",
        json={"pulse_id": act_ios.json()["pulse_id"], "device_uid": "dev_rabia_1", "outcome": "satisfied", "platform": "ios"},
    )
    assert r1.status_code == 200
    assert r1.json()["satisfied_count"] == 1

    # Yanıt veren cihaz tekrar yoklama görmemeli
    act_ios_again = client.get("/api/v1/analytics/satisfaction-pulse/active", params={"platform": "ios", "device_uid": "dev_rabia_1"})
    assert act_ios_again.json()["active"] is False

    # 2. Cihaz 'issue_persists' yanıtı verir -> Feedback tablosuna kayıt düşmeli
    r2 = client.post(
        "/api/v1/analytics/satisfaction-pulse/respond",
        json={"pulse_id": act_ios.json()["pulse_id"], "device_uid": "dev_ios_2", "outcome": "issue_persists", "platform": "ios", "note": "Saat seçici hâlâ sıfırlanıyor"},
    )
    assert r2.status_code == 200
    assert r2.json()["issue_persists_count"] == 1
    fb_row = db_session.query(Feedback).filter(Feedback.contact_info == "dev_ios_2").first()
    assert fb_row is not None
    assert "Çözüm Yoklaması" in fb_row.message

    # 3. Kurucu VIP Aile Hediyesi (target_audience='vip_primary', cta_action='family_invite') filtreleme testi
    vip_cfg = client.post(
        "/api/v1/analytics/satisfaction-pulse",
        params={"pin": "MISIL-REV-9842"},
        json={
            "active": True,
            "target_platform": "all",
            "target_audience": "vip_primary",
            "cta_action": "family_invite",
            "badge_tr": "👑 KURUCU VIP AİLE HEDİYESİ",
            "cta_primary_tr": "👨‍👩‍👧 Eşimi / Ailemi WhatsApp'tan Davet Et",
            "title_tr": "Mışıl'ın İlk VIP Ailelerinden Olduğunuz İçin Teşekkürler!",
            "question_tr": "VIP aboneliğinize hiçbir ek ücret olmadan 2 kişilik ortak aile takip hakkı tanımlanmıştır.",
            "quiet_hours_guard": True,
            "send_local_push": True,
            "reset_counters": True,
        },
    )
    assert vip_cfg.status_code == 200
    assert vip_cfg.json()["satisfaction_pulse"]["target_audience"] == "vip_primary"
    assert vip_cfg.json()["satisfaction_pulse"]["cta_action"] == "family_invite"

    # Ana VIP abone görmeli, ücretsiz ('free') veya yan aile üyesi ('vip_family') görmemeli
    act_vip_pri = client.get("/api/v1/analytics/satisfaction-pulse/active", params={"platform": "ios", "device_uid": "dev_vip_1", "audience": "vip_primary"})
    act_vip_fam = client.get("/api/v1/analytics/satisfaction-pulse/active", params={"platform": "ios", "device_uid": "dev_fam_2", "audience": "vip_family"})
    act_free = client.get("/api/v1/analytics/satisfaction-pulse/active", params={"platform": "android", "device_uid": "dev_free_3", "audience": "free"})
    assert act_vip_pri.json()["active"] is True
    assert act_vip_pri.json()["cta_action"] == "family_invite"
    assert act_vip_pri.json()["send_local_push"] is True
    assert act_vip_fam.json()["active"] is False
    assert act_free.json()["active"] is False

    dash_html = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"}).text
    assert 'id="reviewsStarDistributionCard"' in dash_html
    assert 'id="tab1StarDistributionCard"' in dash_html
    assert 'id="reviewsStarDistributionGrid"' in dash_html
    assert 'id="starDistBox_ios"' in dash_html
    assert 'id="starDistBox_android"' in dash_html
    assert 'id="t1StarDistBox_ios"' in dash_html
    assert 'id="t1StarDistBox_android"' in dash_html
    assert 'id="sideKpiStars"' in dash_html
    assert 'id="convStarsPill"' in dash_html
    assert 'id="satisfactionPulseCard"' in dash_html
    assert 'id="tabPane_tab6"' in dash_html
    assert 'id="tabBtn_tab6"' in dash_html
    assert 'id="mobDockBtn_tab6"' in dash_html
    assert "🔔 5. Bildirim Merkezi" in dash_html
    assert "function jumpToNotificationCenter()" in dash_html
    assert "function jumpToStarDistribution()" in dash_html
    assert "Mağaza: ★ 4.6 (10)" in dash_html
    assert "Yazılı: ★ 4.3 (6)" in dash_html
    assert "9 (5+4)" in dash_html
    assert "+4 Yorumsuz Oy" in dash_html
    assert "🔔 Çözüm Yoklaması Tetikle" in dash_html


def test_ab_experiment_cockpit_comparison_and_10step_onboarding_v4581(client, db_session):
    """
    v4.58.1:
    1) RevenueCat Paywall A/B Testi (%50 / %50 Trafik):
       - 🔥 Grup A (intro_1m_discounted / paid_intro): İlk Ay %67 İndirim (₺49,99 -> ₺149,99/ay)
       - 🎁 Grup B (free_trial_1m / free_trial): İlk Ay Ücretsiz (30 Gün ₺0 -> ₺149,99/ay)
       - 👑 Yıllık VIP Çıpa (misil_annual / misil): ₺599,99/Yıl (%67 Tasarruf)
       - ⏳ Tarihsel 7G Deneme & 🎟️ Kodlu VIP: Veri kaybı olmadan ayrı referans satırında korunur.
    2) 10 Adımlı Onboarding (Adım 0➔9 • Yeni Sıralama & 7. Kart Öneri C):
       - onb_step7_quick_chip_used ve ab_a_* / ab_b_* paywall telemetri sinyalleri doğrulanır.
    """
    from datetime import datetime, timezone
    from app.api.v1.endpoints import analytics as analytics_ep
    from app.db.models import AppInstallSignal, SubscriberLedger, SubscriptionLifecycleEvent

    # Temiz tablo durumu üzerinde test verisi oluştur
    db_session.query(SubscriberLedger).delete()
    db_session.query(SubscriptionLifecycleEvent).delete()
    db_session.query(AppInstallSignal).delete()
    db_session.commit()

    now = datetime.now(timezone.utc)

    # 1) Grup A: İlk Ay %67 İndirim (49.99 TL Brüt / 42.49 TL Net anında nakit)
    sub_a = SubscriberLedger(
        subscriber_id="ab_group_a_sub_1",
        platform="ios",
        country="TR",
        device_type="iPhone",
        product_id="misil_monthly",
        plan_label="Aylık VIP (İlk Ay 49.99 ₺ ➔ 149.99 ₺/ay)",
        status="paid_active",
        offer_type="intro_1m_discounted",
        offer_code_name="İlk Ay %67 İndirim (49.99 ₺)",
        started_date="2026-11-26",
        converted_or_renewed_date="2026-11-26",
        maturity_or_renewal_date="2026-12-26",
        auto_renew_enabled=True,
        customer_price_try=49.99,
        developer_proceeds_try=42.49,
        expected_next_price_try=149.99,
        expected_next_proceeds_try=100.93,
    )
    # 2) Grup B: İlk Ay Ücretsiz (30 Gün 0 TL -> 30. gün sonunda 149.99 TL Brüt / 109.04 TL Net)
    sub_b = SubscriberLedger(
        subscriber_id="ab_group_b_sub_1",
        platform="android",
        country="TR",
        device_type="Android",
        product_id="misilaylik",
        plan_label="Aylık VIP (İlk Ay Ücretsiz ➔ 149.99 ₺/ay)",
        status="intro_free_trial",
        offer_type="free_trial_1m",
        offer_code_name="İlk Ay Ücretsiz Deneme (Google Play)",
        started_date="2026-11-25",
        converted_or_renewed_date="2026-11-25",
        maturity_or_renewal_date="2026-12-25",
        auto_renew_enabled=True,
        customer_price_try=0.0,
        developer_proceeds_try=0.0,
        expected_next_price_try=149.99,
        expected_next_proceeds_try=109.04,
    )
    # 3) Yıllık VIP Çıpa (599.99 TL / Yıl -> 403.75 TL Net, Aylık MRR karşılığı 33.65 TL)
    sub_ann = SubscriberLedger(
        subscriber_id="ab_annual_sub_1",
        platform="ios",
        country="TR",
        device_type="iPhone",
        product_id="misil_annual",
        plan_label="Yıllık VIP (599.99 ₺/Yıl)",
        status="paid_active",
        offer_type="standard_paid",
        offer_code_name="Doğrudan Ücretli",
        started_date="2026-11-24",
        converted_or_renewed_date="2026-11-24",
        maturity_or_renewal_date="2027-11-24",
        auto_renew_enabled=True,
        customer_price_try=599.99,
        developer_proceeds_try=403.75,
        expected_next_price_try=599.99,
        expected_next_proceeds_try=403.75,
    )
    db_session.add_all([sub_a, sub_b, sub_ann])

    # A/B Paywall ve 7. Kart Öneri C hızlı çip telemetri sinyalleri
    signals = [
        ("dev_a_1", "ios", "onboarding_step_viewed_0"),
        ("dev_a_1", "ios", "onboarding_step_viewed_7"),
        ("dev_a_1", "ios", "onb_step7_quick_chip_used"),
        ("dev_a_1", "ios", "onboarding_step_viewed_9"),
        ("dev_a_1", "ios", "paywall_viewed"),
        ("dev_a_1", "ios", "ab_a_paywall_viewed"),
        ("dev_a_1", "ios", "paywall_cta_clicked"),
        ("dev_a_1", "ios", "ab_a_paywall_cta"),
        ("dev_a_1", "ios", "vip_started"),
        ("dev_a_1", "ios", "ab_a_vip_started"),
        ("dev_b_1", "android", "onboarding_step_viewed_0"),
        ("dev_b_1", "android", "onboarding_step_viewed_7"),
        ("dev_b_1", "android", "onb_step7_quick_chip_used"),
        ("dev_b_1", "android", "onboarding_step_viewed_9"),
        ("dev_b_1", "android", "paywall_viewed"),
        ("dev_b_1", "android", "ab_b_paywall_viewed"),
        ("dev_b_1", "android", "paywall_cta_clicked"),
        ("dev_b_1", "android", "ab_b_paywall_cta"),
        ("dev_b_1", "android", "vip_started"),
        ("dev_b_1", "android", "ab_b_vip_started"),
    ]
    for duid, plat, sig in signals:
        db_session.add(
            AppInstallSignal(
                device_uid=duid,
                event_type=sig,
                os_family=plat,
                platform=f"{plat}_native",
                created_at=now,
            )
        )
    db_session.commit()

    analytics_ep.invalidate_analytics_summary_cache(mark_reconcile=False)
    s_res = client.get("/api/v1/analytics/summary", params={"pin": "MISIL-REV-9842"})
    assert s_res.status_code == 200
    s_data = s_res.json()

    ab = s_data["ab_experiment"]
    assert ab["experiment_id"] == "paywall_monthly_intro_vs_free_trial_v1"
    assert ab["group_a"]["active_vip_count"] == 1
    assert ab["group_a"]["paid_converted_count"] == 1
    assert ab["group_a"]["realized_net_try"] == 42.49
    assert ab["group_a"]["paywall_views"] == 1
    assert ab["group_a"]["cta_clicks"] == 1
    assert ab["group_b"]["active_vip_count"] == 1
    assert ab["group_b"]["trial_active_count"] == 1
    assert ab["group_b"]["pipeline_trial_mrr_net_try"] == 109.04
    assert ab["group_b"]["paywall_views"] == 1
    assert ab["group_b"]["cta_clicks"] == 1
    assert ab["annual_anchor"]["active_vip_count"] == 1
    assert ab["annual_anchor"]["realized_net_try"] == 403.75

    onb_f = s_data["onboarding_step_funnel"]
    assert onb_f["step7_quick_chip_unique_devices"] == 2
    assert onb_f["ab_a_paywall_viewed_unique_devices"] == 1
    assert onb_f["ab_b_paywall_viewed_unique_devices"] == 1
    assert onb_f["ab_a_vip_started_unique_devices"] == 1
    assert onb_f["ab_b_vip_started_unique_devices"] == 1
    assert onb_f["ab_a_purchases_count"] == 1
    assert onb_f["ab_b_purchases_count"] == 1
    assert onb_f["annual_purchases_count"] == 1
    assert onb_f["total_purchases_count"] == 3
    assert onb_f["ios_purchases_count"] == 2
    assert onb_f["android_purchases_count"] == 1
    assert onb_f["ios_ab_a_purchases_count"] == 1
    assert onb_f["android_ab_b_purchases_count"] == 1
    assert onb_f["purchase_summary"]["group_a_purchases"] == 1
    assert onb_f["purchase_summary"]["group_b_purchases"] == 1
    assert "ab_cohorts" in onb_f
    assert onb_f["ab_cohorts"]["group_a"]["total_tracked_onboarding_devices"] == 1
    assert onb_f["ab_cohorts"]["group_a"]["steps"][0]["unique_devices"] == 1
    assert onb_f["ab_cohorts"]["group_a"]["steps"][7]["unique_devices"] == 1
    assert onb_f["ab_cohorts"]["group_a"]["steps"][9]["unique_devices"] == 1
    assert onb_f["ab_cohorts"]["group_a"]["ab_a_purchases_count"] == 1
    assert onb_f["ab_cohorts"]["group_a"]["ab_b_purchases_count"] == 0
    assert onb_f["ab_cohorts"]["group_b"]["total_tracked_onboarding_devices"] == 1
    assert onb_f["ab_cohorts"]["group_b"]["steps"][0]["unique_devices"] == 1
    assert onb_f["ab_cohorts"]["group_b"]["steps"][7]["unique_devices"] == 1
    assert onb_f["ab_cohorts"]["group_b"]["steps"][9]["unique_devices"] == 1
    assert onb_f["ab_cohorts"]["group_b"]["ab_b_purchases_count"] == 1
    assert onb_f["ab_cohorts"]["group_b"]["ab_a_purchases_count"] == 0
    assert onb_f["steps"][0]["group_a_unique_devices"] == 1
    assert onb_f["steps"][0]["group_b_unique_devices"] == 1

    fl = s_data["financial_ledger"]
    assert fl["active_30d_trials_count"] == 1
    assert fl["active_30d_mrr_net_try"] == 109.04

    dash_html = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"}).text
    assert 'id="abExperimentCommandCard"' in dash_html
    assert 'id="abCardGroupA"' in dash_html
    assert 'id="abCardGroupB"' in dash_html
    assert 'id="abCardAnnual"' in dash_html
    assert 'id="abExperimentTbody"' in dash_html
    assert 'id="sideKpiAbTest"' in dash_html
    assert 'id="convAbTestPill"' in dash_html
    assert 'id="onbFunnelPurchasesBadge"' in dash_html
    assert 'id="onbPurchaseSummaryRow"' in dash_html
    assert 'id="onbAbCohortPills"' in dash_html
    assert 'id="onbCohortBtn_all"' in dash_html
    assert 'id="onbCohortBtn_group_a"' in dash_html
    assert 'id="onbCohortBtn_group_b"' in dash_html
    assert "function switchOnboardingAbCohort(cohortKey)" in dash_html
    assert "💳 Satın Alma / VIP Başlatma" in dash_html
    assert "🔥 Grup A: 1" in dash_html
    assert "🎁 Grup B: 1" in dash_html
    assert "function jumpToAbExperiment()" in dash_html
    assert "🧭 10 Adım Onboarding" in dash_html
    assert "⚡ 7. Kart Hızlı Çip: 2" in dash_html


def test_cockpit_unified_in_app_feedbacks_integration(client, db_session, monkeypatch):
    """
    Uygulama içi anne mesajlarının ve geri bildirimlerin (/api/v1/feedback) ayrı bir sayfaya
    gerek kalmadan doğrudan Kurucu Kokpiti (/admin/analytics ➔ Sekme 4 #inAppFeedbacksCard)
    içinde listelendiğini, XSS korumalı olduğunu ve /admin/feedbacks kısayolunun doğrudan
    kokpit #inAppFeedbacksCard kartına yönlendirdiğini doğrular.
    """
    from app.api.v1.endpoints.analytics import invalidate_analytics_summary_cache

    monkeypatch.setenv("MISIL_SKIP_LIVE_STORE_SYNC_IN_SUMMARY", "1")
    monkeypatch.setattr("app.api.v1.endpoints.analytics._get_live_apple_itunes_rating", lambda: None)

    fb_res = client.post(
        "/api/v1/feedback/",
        json={
            "message": "Gece 3'te pembe gürültü harika işe yaradı! <script>alert(1)</script>",
            "sentiment": "suggestion",
            "baby_age_months": 5,
            "contact_info": "anne@ornek.com",
            "platform": "ios",
            "app_version": "4.58.0",
        },
    )
    assert fb_res.status_code == 201
    invalidate_analytics_summary_cache(mark_reconcile=False)

    # /admin/feedbacks kısayolu doğrudan kokpit #inAppFeedbacksCard kartına yönlendirmeli
    redir_res = client.get("/admin/feedbacks", params={"pin": "MISIL-REV-9842"}, follow_redirects=False)
    assert redir_res.status_code in (302, 307)
    assert "/api/v1/analytics/dashboard?pin=MISIL-REV-9842#inAppFeedbacksCard" in redir_res.headers.get("location", "")

    # /admin/notifications kısayolu doğrudan bağımsız Bildirim Merkezi (#satisfactionPulseCard / #tabPane_tab6) sayfasına yönlendirmeli
    notif_redir = client.get("/admin/notifications", params={"pin": "MISIL-REV-9842"}, follow_redirects=False)
    assert notif_redir.status_code in (302, 307)
    assert "/api/v1/analytics/dashboard?pin=MISIL-REV-9842#satisfactionPulseCard" in notif_redir.headers.get("location", "")

    # /api/v1/analytics/summary içinde in_app_feedbacks JSON dizisi dönmeli
    sum_res = client.get("/api/v1/analytics/summary", params={"pin": "MISIL-REV-9842"})
    assert sum_res.status_code == 200
    sum_json = sum_res.json()
    assert "in_app_feedbacks" in sum_json
    fb_summary = sum_json["in_app_feedbacks"]
    assert fb_summary["total_count"] >= 1
    assert fb_summary["last_24h_count"] >= 1
    assert any("Gece 3'te pembe gürültü harika işe yaradı!" in item["message"] for item in fb_summary["items"])

    # Kokpit HTML'inde #inAppFeedbacksCard, #sideKpiFeedbacks, #convFeedbacksPill ve XSS-safe mesaj yer almalı
    dash_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
    assert dash_res.status_code == 200
    dash_html = dash_res.text
    assert 'id="inAppFeedbacksCard"' in dash_html
    assert 'id="inAppFeedbacksList"' in dash_html
    assert 'id="sideKpiFeedbacks"' in dash_html
    assert 'id="convFeedbacksPill"' in dash_html
    assert "function jumpToInAppFeedbacks()" in dash_html
    assert "Gece 3&#x27;te pembe gürültü harika işe yaradı!" in dash_html or "Gece 3'te pembe gürültü harika işe yaradı!" in dash_html
    assert "<script>alert(1)</script>" not in dash_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in dash_html
    assert "anne@ornek.com" in dash_html
    assert "👶 5 Aylık" in dash_html
    # Mükerrerlik kontrolü: Sekme 1'de görünür yıldız dağılımı kartı olmamalı (yalnızca sr-only kancası)
    assert 'class="sr-only" id="tab1StarDistributionCard"' in dash_html
    assert 'id="tab1CountriesTableWrap" style="display:none;"' in dash_html
    assert "💳 Paywall Dönüşüm &amp; İptal Özeti" in dash_html
    assert 'id="adSpendRoasConfigCard"' in dash_html
    assert 'id="btnExportLedgerCsv"' in dash_html
    assert 'id="btnExportOnboardingCsv"' in dash_html
    assert 'id="babyAgeDistributionChips"' in dash_html
    assert 'id="sidebarSyncBtn"' in dash_html
    assert 'id="mobileSyncBtn"' in dash_html


def test_cockpit_csv_exports_and_group_b_paused_state(client, db_session, monkeypatch):
    """
    v4.58.9:
    1) /api/v1/analytics/export-ledger.csv ve /api/v1/analytics/export-onboarding.csv uç noktalarının
       PIN doğrulaması ile 200 OK ve Excel uyumlu (;) CSV döndürdüğünü doğrular.
    2) Grup B (30G ücretsiz deneme) trafiği 0 olduğunda kokpitin yanıltıcı '0 VIP' yarışı yerine
       '⏸️ Grup B Pasif' durumunu açıkça raporladığını doğrular.
    """
    from app.api.v1.endpoints.analytics import invalidate_analytics_summary_cache
    from app.db.models import AppInstallSignal, SubscriberLedger

    monkeypatch.setenv("MISIL_SKIP_LIVE_STORE_SYNC_IN_SUMMARY", "1")
    monkeypatch.setattr("app.api.v1.endpoints.analytics._get_live_apple_itunes_rating", lambda: None)

    # Yetkisiz erişim 401 dönmeli
    client.cookies.clear()
    assert client.get("/api/v1/analytics/export-ledger.csv").status_code == 401
    assert client.get("/api/v1/analytics/export-onboarding.csv").status_code == 401

    # PIN ile CSV indirme 200 OK dönmeli
    ledger_csv = client.get("/api/v1/analytics/export-ledger.csv", params={"pin": "MISIL-REV-9842"})
    assert ledger_csv.status_code == 200
    assert "text/csv" in ledger_csv.headers.get("content-type", "")
    assert "Sıra;Subscriber ID;Platform;Ürün Kodu" in ledger_csv.text

    onb_csv = client.get("/api/v1/analytics/export-onboarding.csv", params={"pin": "MISIL-REV-9842"})
    assert onb_csv.status_code == 200
    assert "text/csv" in onb_csv.headers.get("content-type", "")
    assert "Adım No;Adım Başlığı;Telemetri Olayı;Tekil Cihaz (Toplam)" in onb_csv.text

    # Grup B sinyalleri ve aboneleri temizlendiğinde 'Grup B Pasif' rozeti üretilmeli
    from datetime import datetime, timedelta, timezone
    from app.db.models import Baby

    db_session.query(SubscriberLedger).filter(SubscriberLedger.offer_type == "free_trial_1m").delete()
    db_session.query(AppInstallSignal).filter(AppInstallSignal.event_type.like("ab_b_%")).delete()
    db_session.query(Baby).delete()
    db_session.add(
        Baby(
            user_id=1,
            name="Mışıl Test Bebek",
            birth_date=datetime.now(timezone.utc) - timedelta(days=150),  # ~5 aylık -> 4–6 Ay (Uyku Gerilemesi)
        )
    )
    db_session.commit()
    invalidate_analytics_summary_cache(mark_reconcile=False)

    sum_json = client.get("/api/v1/analytics/summary", params={"pin": "MISIL-REV-9842"}).json()
    assert "⏸️ Grup B Pasif" in sum_json["ab_experiment"]["winner_badge"]
    assert "Meta Purchase" in sum_json["ab_experiment"]["winner_diagnosis_tr"]
    assert sum_json["product_retention"]["age_buckets"]["4–6 Ay (Uyku Gerilemesi)"] == 1
    assert sum_json["product_funnel"]["baby_created_signals"] >= 1

    dash_html = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"}).text
    assert "⏸️ Pasif (Meta Purchase Koruması)" in dash_html
    assert "🍼 4–6 Ay: 1" in dash_html


def test_notification_center_delivery_categories_and_date_sorted_history(client, db_session, monkeypatch):
    """
    v4.58.14:
    1) Gönderim kategorisi ('popup', 'push', 'popup_and_push') seçiminin hem aktif kampanyada hem de
       tarih bazlı Gönderilen Bildirimler Geçmişi ('satisfaction_pulse_history') listesinde saklandığını doğrular.
    2) Yeni bir bildirim gönderildiğinde önceki bildirimin silinmeyip geçmiş listesinde korunduğunu,
       eski bildirimin pulse_id'siyle gelen gecikmeli yanıtın aktif bildirimin sayacını bozmadan
       geçmişteki ilgili kaydın sayacını güncellediğini doğrular.
    3) Kokpit HTML'inde #pulseDeliveryChannel, #btnStartPulse ('🔔 Bildirimi Gönder'),
       #notificationHistoryCard ve #notificationHistoryTbody alanlarının yer aldığını doğrular.
    """
    from app.api.v1.endpoints.analytics import invalidate_analytics_summary_cache
    from app.db.models import StoreSyncState

    monkeypatch.setenv("MISIL_SKIP_LIVE_STORE_SYNC_IN_SUMMARY", "1")
    monkeypatch.setattr("app.api.v1.endpoints.analytics._get_live_apple_itunes_rating", lambda: None)

    db_session.query(StoreSyncState).filter(
        StoreSyncState.state_key.in_(["active_satisfaction_pulse", "satisfaction_pulse_history"])
    ).delete(synchronize_session=False)
    db_session.commit()
    invalidate_analytics_summary_cache(mark_reconcile=False)

    # 1. Bildirim: Sadece Pop-up ('popup')
    r_popup = client.post(
        "/api/v1/analytics/satisfaction-pulse",
        params={"pin": "MISIL-REV-9842"},
        json={
            "active": True,
            "delivery_channel": "popup",
            "target_platform": "ios",
            "target_audience": "all",
            "cta_action": "satisfaction_vote",
            "badge_tr": "🔔 ÇÖZÜM YOKLAMASI",
            "title_tr": "1. Kampanya: Uyku Kaydı Pop-up",
            "question_tr": "Pop-up memnuniyet sorusu",
            "reset_counters": True,
        },
    )
    assert r_popup.status_code == 200
    p1_id = r_popup.json()["satisfaction_pulse"]["pulse_id"]
    assert r_popup.json()["satisfaction_pulse"]["delivery_channel"] == "popup"
    assert r_popup.json()["satisfaction_pulse"]["send_local_push"] is False

    # 1. Bildirime 1 cihaz 'shown' gönderir
    client.post(
        "/api/v1/analytics/satisfaction-pulse/respond",
        json={"pulse_id": p1_id, "device_uid": "dev_hist_1", "outcome": "shown", "platform": "ios"},
    )

    # 2. Bildirim: Sadece Push ('push')
    r_push = client.post(
        "/api/v1/analytics/satisfaction-pulse",
        params={"pin": "MISIL-REV-9842"},
        json={
            "active": True,
            "delivery_channel": "push",
            "target_platform": "all",
            "target_audience": "all",
            "cta_action": "dismiss_only",
            "badge_tr": "✨ YENİ SÜRÜM",
            "title_tr": "2. Kampanya: Sadece Push Duyurusu",
            "question_tr": "Push bildirim çubuğu mesajı",
            "reset_counters": True,
        },
    )
    assert r_push.status_code == 200
    p2_data = r_push.json()["satisfaction_pulse"]
    p2_id = p2_data["pulse_id"]
    assert p2_id != p1_id
    assert p2_data["delivery_channel"] == "push"
    assert p2_data["send_local_push"] is True

    # İstemci /satisfaction-pulse/active sorguladığında delivery_channel='push' dönmeli
    act_res = client.get("/api/v1/analytics/satisfaction-pulse/active", params={"platform": "android", "device_uid": "dev_push_99", "audience": "free"})
    assert act_res.status_code == 200
    assert act_res.json()["active"] is True
    assert act_res.json()["delivery_channel"] == "push"
    assert act_res.json()["send_local_push"] is True

    # 1. Bildirime (artık geçmişte kalan p1_id) gecikmeli 'satisfied' yanıtı geldiğinde p2'yi bozmamalı, p1'i güncellemelidir
    client.post(
        "/api/v1/analytics/satisfaction-pulse/respond",
        json={"pulse_id": p1_id, "device_uid": "dev_hist_1", "outcome": "satisfied", "platform": "ios"},
    )
    # 2. Bildirime (aktif p2_id) yeni bir cihaz 'shown' gönderir
    client.post(
        "/api/v1/analytics/satisfaction-pulse/respond",
        json={"pulse_id": p2_id, "device_uid": "dev_push_99", "outcome": "shown", "platform": "android"},
    )

    sum_res = client.get("/api/v1/analytics/summary", params={"pin": "MISIL-REV-9842"}).json()
    hist = sum_res["satisfaction_pulse_history"]
    assert len(hist) >= 2
    assert hist[0]["pulse_id"] == p2_id
    assert hist[0]["delivery_channel"] == "push"
    assert hist[0]["active"] is True
    assert hist[0]["shown_count"] == 1
    assert hist[0]["satisfied_count"] == 0

    p1_hist = next(x for x in hist if x["pulse_id"] == p1_id)
    assert p1_hist["delivery_channel"] == "popup"
    assert p1_hist["active"] is False
    assert p1_hist["shown_count"] == 1
    assert p1_hist["satisfied_count"] == 1

    dash_html = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"}).text
    assert 'id="pulseDeliveryChannel"' in dash_html
    assert 'id="notificationHistoryCard"' in dash_html
    assert 'id="notificationHistoryTbody"' in dash_html
    assert "🔔 Bildirimi Gönder" in dash_html
    assert "1. Kampanya: Uyku Kaydı Pop-up" in dash_html
    assert "2. Kampanya: Sadece Push Duyurusu" in dash_html
    assert "📲 Push Bildirimi" in dash_html
    assert "🪟 Pop-up" in dash_html

    # Kokpitin render edilen inline <script> bloğunun sıfır JS sözdizimi hatası (SyntaxError) içerdiğini node --check ile doğrula
    import shutil
    import subprocess
    import tempfile
    import os

    s_idx = dash_html.find("<script>")
    e_idx = dash_html.rfind("</script>")
    assert s_idx > -1 and e_idx > s_idx
    script_body = dash_html[s_idx + len("<script>") : e_idx]
    node_bin = shutil.which("node")
    if node_bin:
        with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
            tf.write(script_body)
            tmp_js_path = tf.name
        try:
            chk = subprocess.run([node_bin, "--check", tmp_js_path], capture_output=True, text=True, timeout=15)
            assert chk.returncode == 0, f"Cockpit inline JS SyntaxError: {chk.stderr}"
        finally:
            try:
                os.remove(tmp_js_path)
            except OSError:
                pass


def test_baby_family_directory_tab_and_extra_users_dynamic_sync(client, db_session, monkeypatch):
    """
    v4.58.18:
    1) Kurucu Kokpitinde Bebek Bazlı Kullanıcılar & Aile Üyeleri ('tabPane_tab7', '👨‍👩‍👧 6. Kullanıcılar & Aileler')
       sekmesinin yer aldığını doğrular.
    2) Bir aile grubu (/api/v1/family/create) oluşturulduğunda Ana Kullanıcı (1. Üye), ardından /api/v1/family/join
       ile 1. Ek Kullanıcı (2. Üye — Baba) ve 2. Ek Kullanıcı (3. Üye — Anneanne) katıldığında önbellek gecikmesi
       olmadan (anında senkronize) summary, dashboard HTML ve /api/v1/analytics/export-users.csv çıktılarında
       bebek bazında listelendiğini doğrular.
    """
    monkeypatch.setenv("MISIL_SKIP_LIVE_STORE_SYNC_IN_SUMMARY", "1")
    monkeypatch.setattr("app.api.v1.endpoints.analytics._get_live_apple_itunes_rating", lambda: None)

    # 1) Kurucu Anne aile grubu ve bebek profili oluşturur
    r_create = client.post(
        "/api/v1/family/create",
        json={
            "baby_name": "Atlas Bebek",
            "birth_date": "2026-06-15",
            "creator_name": "Zeynep Anne",
            "role": "mother",
            "device_uid": "dev_atlas_mom_01",
            "checked_vaccines": ["hep_b_1", "bcg"],
            "checked_leaps": ["leap_1"],
        },
    )
    assert r_create.status_code == 200
    invite_code = r_create.json()["invite_code"]

    # 2) 1. Ek Kullanıcı (2. Koltuk: Baba) aileye katılır
    r_join1 = client.post(
        "/api/v1/family/join",
        json={
            "invite_code": invite_code,
            "name": "Mert Baba",
            "role": "father",
            "device_uid": "dev_atlas_dad_02",
        },
    )
    assert r_join1.status_code == 200

    # 3) 2. Ek Kullanıcı (3. Koltuk: Anneanne) aileye katılır
    r_join2 = client.post(
        "/api/v1/family/join",
        json={
            "invite_code": invite_code,
            "name": "Ayşe Anneanne",
            "role": "grandparent",
            "device_uid": "dev_atlas_gran_03",
        },
    )
    assert r_join2.status_code == 200

    # 4) Bireysel (ek kullanıcısız) ikinci bir bebek profili kaydedilir
    r_solo = client.post(
        "/api/v1/baby/profile",
        json={
            "name": "Defne Bebek",
            "birth_date": "2026-08-10",
            "gender": "girl",
            "device_uid": "dev_defne_solo_09",
        },
    )
    assert r_solo.status_code == 200

    # 5) /api/v1/analytics/summary üzerinde anında senkronize olduğunu doğrula
    sum_res = client.get("/api/v1/analytics/summary", params={"pin": "MISIL-REV-9842"})
    assert sum_res.status_code == 200
    bfd = sum_res.json().get("baby_family_directory")
    assert bfd is not None
    assert bfd["total_babies_count"] >= 2
    assert bfd["multi_member_families_count"] >= 1
    assert bfd["connected_extra_slot1_count"] >= 1
    assert bfd["connected_extra_slot2_count"] >= 1

    atlas_row = next((x for x in bfd["items"] if x["baby_name"] == "Atlas Bebek"), None)
    assert atlas_row is not None
    assert atlas_row["invite_code"] == invite_code
    assert atlas_row["member_count"] == 3
    assert atlas_row["primary_user"]["nickname"] == "Zeynep Anne"
    assert atlas_row["extra_user_1"]["connected"] is True
    assert atlas_row["extra_user_1"]["nickname"] == "Mert Baba"
    assert atlas_row["extra_user_2"]["connected"] is True
    assert atlas_row["extra_user_2"]["nickname"] == "Ayşe Anneanne"
    assert atlas_row["vaccines_count"] == 2
    assert atlas_row["leaps_count"] == 1

    defne_row = next((x for x in bfd["items"] if x["baby_name"] == "Defne Bebek"), None)
    assert defne_row is not None
    assert defne_row["extra_user_1"]["connected"] is False
    assert defne_row["extra_user_2"]["connected"] is False

    # 6) Kokpit HTML ve CSV dışa aktarım uç noktasını doğrula
    dash_html = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"}).text
    assert 'id="tabBtn_tab7"' in dash_html
    assert 'id="tabPane_tab7"' in dash_html
    assert 'id="mobDockBtn_tab7"' in dash_html
    assert 'id="babyFamilyDirectoryCard"' in dash_html
    assert 'id="babyFamilyDirectoryTbody"' in dash_html
    assert "👨‍👩‍👧 6. Kullanıcılar & Aileler" in dash_html
    assert "Atlas Bebek" in dash_html
    assert "Zeynep Anne" in dash_html
    assert "Mert Baba" in dash_html
    assert "Ayşe Anneanne" in dash_html
    assert "Defne Bebek" in dash_html

    csv_res = client.get("/api/v1/analytics/export-users.csv", params={"pin": "MISIL-REV-9842"})
    assert csv_res.status_code == 200
    assert "Atlas Bebek" in csv_res.text
    assert "Mert Baba" in csv_res.text
    assert "Ayşe Anneanne" in csv_res.text

    shortcut_res = client.get("/admin/users", follow_redirects=False)
    assert shortcut_res.status_code in (302, 307)
    assert "#babyFamilyDirectoryCard" in shortcut_res.headers.get("location", "")


def test_baby_family_directory_active_passive_status_and_30d_auto_purge(client, db_session, monkeypatch):
    """
    v4.58.19:
    1) Hard-Paywall Hesap Durumu Sınıflandırması:
       - Aktif ücretli aboneliği (SubscriberLedger status='paid_active') olan aile -> 'active' ('🟢 Aktif Hesap')
       - Aboneliği iptal edilmiş ve vadesi 10 gün önce bitmiş (status='cancelled') bebek -> 'passive_expired' ('🔴 Pasif (Aboneliği Biten)', Silinmeye ~20 Gün)
       - Hiç ödeme yapmamış 5 günlük bebek -> 'passive_unpaid' ('⚪ Pasif (Ödeme Yapmayan)', Silinmeye ~25 Gün)
    2) Standart 30 Günlük Otomatik Veri Silme Motoru:
       - Aboneliği 35 gün önce sona ermiş olan pasif bebeğin Baby, FamilyGroup, FamilyMember, SleepLog ve RoutineLog
         kayıtlarının otomatik olarak silindiğini, canlı tablodan kaldırıldığını, 'purged_30d_total_count' sayacına
         eklendiğini, ancak SubscriberLedger finansal kaydının %100 korunduğunu doğrular.
    3) Üst 4 KPI kartında Kaç Bebek, Kaç Anne, Kaç Aile ve Kaç Aktif/Pasif Hesap sayılarının ve filtreli CSV
       (/api/v1/analytics/export-users.csv?status=active / ?status=passive) çıktısının doğru çalıştığını doğrular.
    """
    from datetime import datetime, timedelta, timezone
    from app.api.v1.endpoints.analytics import invalidate_analytics_summary_cache
    from app.db.models import Baby, FamilyGroup, FamilyMember, RoutineLog, SleepLog, SubscriberLedger, User
    from app.models.enums import RoutineType, SleepType

    monkeypatch.setenv("MISIL_SKIP_LIVE_STORE_SYNC_IN_SUMMARY", "1")
    monkeypatch.setattr("app.api.v1.endpoints.analytics._get_live_apple_itunes_rating", lambda: None)

    now_utc = datetime.now(timezone.utc)

    # 1) AKTİF HESAP: Kaan Bebek (3 Üyeli Aile + Aktif Yıllık VIP Abonelik)
    r_act = client.post(
        "/api/v1/family/create",
        json={
            "baby_name": "Kaan Aktif Bebek",
            "birth_date": "2026-07-01",
            "creator_name": "Selin Anne",
            "role": "mother",
            "device_uid": "dev_kaan_active_mom",
        },
    )
    assert r_act.status_code == 200
    kaan_code = r_act.json()["invite_code"]

    future_mat = (now_utc + timedelta(days=300)).strftime("%Y-%m-%d")
    db_session.add(
        SubscriberLedger(
            subscriber_id="SUB_KAAN_ACTIVE_01",
            rc_app_user_id="RC_KAAN_ACTIVE_01",
            device_uid="dev_kaan_active_mom",
            platform="iOS",
            product_id="misil_annual",
            plan_label="Mışıl Baby Yıllık VIP",
            status="paid_active",
            offer_type="paid_standard",
            started_date=now_utc.strftime("%Y-%m-%d"),
            converted_or_renewed_date=now_utc.strftime("%Y-%m-%d"),
            maturity_or_renewal_date=future_mat,
            auto_renew_enabled=True,
            customer_price_try=599.99,
            developer_proceeds_try=403.75,
            country="TR",
        )
    )

    # 2) PASİF (ABONELİĞİ 10 GÜN ÖNCE BİTEN — 30G KORUMA SÜRESİNDE): Eren Bebek
    r_exp = client.post(
        "/api/v1/baby/profile",
        json={
            "name": "Eren Biten Bebek",
            "birth_date": "2026-05-10",
            "gender": "boy",
            "device_uid": "dev_eren_expired_10d",
        },
    )
    assert r_exp.status_code == 200
    exp_10d_ago = (now_utc - timedelta(days=10)).strftime("%Y-%m-%d")
    db_session.add(
        SubscriberLedger(
            subscriber_id="SUB_EREN_EXPIRED_10D",
            device_uid="dev_eren_expired_10d",
            platform="Android",
            product_id="misilaylik",
            plan_label="Mışıl Baby Aylık VIP",
            status="cancelled",
            offer_type="intro_1m_discounted",
            started_date=(now_utc - timedelta(days=40)).strftime("%Y-%m-%d"),
            converted_or_renewed_date=(now_utc - timedelta(days=40)).strftime("%Y-%m-%d"),
            maturity_or_renewal_date=exp_10d_ago,
            auto_renew_enabled=False,
            customer_price_try=49.99,
            developer_proceeds_try=42.49,
            country="TR",
        )
    )

    # 2B) PASİF (HİÇ ÖDEME YAPMAMIŞ — 30G KORUMA SÜRESİNDE): Defne Ödemesiz Bebek
    r_unpaid = client.post(
        "/api/v1/baby/profile",
        json={
            "name": "Defne Bebek",
            "birth_date": "2026-08-10",
            "gender": "girl",
            "device_uid": "dev_defne_unpaid_09",
        },
    )
    assert r_unpaid.status_code == 200

    # 3) 30 GÜNÜ DOLMUŞ (35 GÜN ÖNCE ABONELİĞİ BİTMİŞ — OTOMATİK SİLİNMESİ GEREKEN): Eski Silinecek Bebek
    u_old = User(email="old_purge_test@anon.mishil.local", hashed_password="x", full_name="Eski Anne")
    db_session.add(u_old)
    db_session.flush()
    fg_old = FamilyGroup(
        name="Eski Silinecek Aile",
        invite_code="OLD35D",
        room_key="rk_old_35d_purge_test",
        max_members=3,
        vip_active=False,
        vip_plan="free",
        vip_subscriber_id="SUB_OLD_PURGE_35D",
        created_by_user_id=u_old.id,
        created_at=now_utc - timedelta(days=65),
        updated_at=now_utc - timedelta(days=35),
    )
    db_session.add(fg_old)
    db_session.flush()
    fm_old = FamilyMember(
        family_id=fg_old.id,
        user_id=u_old.id,
        role="mother",
        nickname="Eski Anne",
        device_uid="dev_old_purge_35d",
        is_active=True,
        joined_at=now_utc - timedelta(days=65),
        last_seen_at=now_utc - timedelta(days=35),
    )
    b_old = Baby(
        user_id=u_old.id,
        family_id=fg_old.id,
        device_uid="dev_old_purge_35d",
        name="Silinecek Eski Bebek",
        birth_date=now_utc - timedelta(days=150),
        created_at=now_utc - timedelta(days=65),
    )
    db_session.add_all([fm_old, b_old])
    db_session.flush()
    db_session.add(
        SleepLog(
            baby_id=b_old.id,
            start_time=now_utc - timedelta(days=40),
            end_time=now_utc - timedelta(days=40, hours=-1),
            duration_minutes=60,
            sleep_type=SleepType.NAP,
        )
    )
    db_session.add(
        RoutineLog(
            baby_id=b_old.id,
            routine_type=RoutineType.FEEDING,
            start_time=now_utc - timedelta(days=40),
        )
    )
    db_session.add(
        SubscriberLedger(
            subscriber_id="SUB_OLD_PURGE_35D",
            device_uid="dev_old_purge_35d",
            platform="iOS",
            product_id="misil_monthly",
            plan_label="Mışıl Baby Aylık VIP",
            status="cancelled",
            offer_type="intro_1m_discounted",
            started_date=(now_utc - timedelta(days=65)).strftime("%Y-%m-%d"),
            converted_or_renewed_date=(now_utc - timedelta(days=65)).strftime("%Y-%m-%d"),
            maturity_or_renewal_date=(now_utc - timedelta(days=35)).strftime("%Y-%m-%d"),
            auto_renew_enabled=False,
            customer_price_try=49.99,
            developer_proceeds_try=42.49,
            country="TR",
        )
    )
    db_session.commit()
    old_baby_id = b_old.id
    old_family_id = fg_old.id
    old_user_id = u_old.id
    invalidate_analytics_summary_cache(mark_reconcile=False)

    # 4A) GET /api/v1/analytics/summary salt-okunur (read-only) çalışmalı: 35 günlük pasif bebeği canlı dizinden
    # filtrelemeli ancak GET çağrısında veritabanından silme (side-effect) yapmamalıdır.
    sum_res_ro = client.get("/api/v1/analytics/summary", params={"pin": "MISIL-REV-9842"})
    assert sum_res_ro.status_code == 200
    bfd_ro = sum_res_ro.json()["baby_family_directory"]
    assert all(x["baby_name"] != "Silinecek Eski Bebek" for x in bfd_ro["items"])
    assert db_session.query(Baby).filter(Baby.id == old_baby_id).first() is not None

    # 4B) POST /api/v1/analytics/purge-expired-passive (veya arka plan sync) çalıştırıldığında 35 günlük pasif bebeğin
    # Baby, FamilyGroup, FamilyMember, SleepLog, RoutineLog ve yetim User kayıtları kalıcı silinmeli; SubscriberLedger korunmalıdır.
    purge_res = client.post("/api/v1/analytics/purge-expired-passive", params={"pin": "MISIL-REV-9842"})
    assert purge_res.status_code == 200
    assert purge_res.json()["purged_30d_total_count"] >= 1

    sum_res = client.get("/api/v1/analytics/summary", params={"pin": "MISIL-REV-9842"})
    assert sum_res.status_code == 200
    bfd = sum_res.json()["baby_family_directory"]

    assert db_session.query(Baby).filter(Baby.id == old_baby_id).first() is None
    assert db_session.query(FamilyGroup).filter(FamilyGroup.id == old_family_id).first() is None
    assert db_session.query(FamilyMember).filter(FamilyMember.family_id == old_family_id).count() == 0
    assert db_session.query(SleepLog).filter(SleepLog.baby_id == old_baby_id).count() == 0
    assert db_session.query(RoutineLog).filter(RoutineLog.baby_id == old_baby_id).count() == 0
    assert db_session.query(User).filter(User.id == old_user_id).first() is None
    # Finansal SubscriberLedger kaydı ASLA silinmemelidir!
    assert (
        db_session.query(SubscriberLedger)
        .filter(SubscriberLedger.subscriber_id == "SUB_OLD_PURGE_35D")
        .first()
        is not None
    )
    assert bfd["purged_30d_total_count"] >= 1
    assert all(x["baby_name"] != "Silinecek Eski Bebek" for x in bfd["items"])

    # Aktif ve Pasif hesapların durumlarını doğrula
    kaan_item = next(x for x in bfd["items"] if x["baby_name"] == "Kaan Aktif Bebek")
    assert kaan_item["account_status"] == "active"
    assert kaan_item["is_account_active"] is True
    assert kaan_item["days_until_purge"] is None

    eren_item = next(x for x in bfd["items"] if x["baby_name"] == "Eren Biten Bebek")
    assert eren_item["account_status"] == "passive_expired"
    assert eren_item["is_account_active"] is False
    assert 18 <= int(eren_item["days_until_purge"]) <= 22

    defne_item = next(x for x in bfd["items"] if x["baby_name"] == "Defne Bebek")
    assert defne_item["account_status"] == "passive_unpaid"
    assert defne_item["is_account_active"] is False
    assert 28 <= int(defne_item["days_until_purge"]) <= 30

    assert bfd["total_babies_count"] >= 3
    assert bfd["total_mothers_count"] >= 3
    assert bfd["total_families_count"] >= 3
    assert bfd["active_accounts_count"] >= 1
    assert bfd["passive_accounts_count"] >= 2
    assert bfd["passive_expired_count"] >= 1
    assert bfd["passive_unpaid_count"] >= 1

    # 5) Filtreli CSV dışa aktarımını ve Kokpit HTML + inline JS sözdizimini doğrula
    csv_act = client.get("/api/v1/analytics/export-users.csv", params={"pin": "MISIL-REV-9842", "status": "active"})
    assert csv_act.status_code == 200
    assert "Kaan Aktif Bebek" in csv_act.text
    assert "Eren Biten Bebek" not in csv_act.text

    csv_exp = client.get("/api/v1/analytics/export-users.csv", params={"pin": "MISIL-REV-9842", "status": "passive_expired"})
    assert csv_exp.status_code == 200
    assert "Eren Biten Bebek" in csv_exp.text
    assert "Kaan Aktif Bebek" not in csv_exp.text

    dash_html = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"}).text
    assert "👶 KAÇ BEBEK VAR?" in dash_html
    assert "👩‍🍼 KAÇ ANNE &amp; EK KULLANICI VAR?" in dash_html
    assert "🏠 KAÇ AİLE VAR?" in dash_html
    assert "🛡️ HESAP DURUMU (AKTİF vs PASİF • 30G KURALI)" in dash_html
    assert 'id="bfdFilterBtn_active"' in dash_html
    assert 'id="bfdFilterBtn_passive"' in dash_html
    assert 'id="bfdFilterBtn_passive_expired"' in dash_html
    assert 'id="bfdFilterBtn_passive_unpaid"' in dash_html
    assert 'id="bfdFamilyTypeSelect"' in dash_html
    assert 'id="bfdAgeBucketSelect"' in dash_html
    assert 'id="bfdSortSelect"' in dash_html
    # 20 atomik tekil sütun başlığı (Yenileme, Vade Tarihi, İptal Tarihi dahil), sıralama ve sütun altı filtre kontrolleri
    assert "toggleBfdColumnSort('data-baby-name', 'text')" in dash_html
    assert "toggleBfdColumnSort('data-birth-sort', 'num')" in dash_html
    assert "toggleBfdColumnSort('data-is-active', 'num')" in dash_html
    assert "toggleBfdColumnSort('data-status-rank', 'num')" in dash_html
    assert "toggleBfdColumnSort('data-renewal-rank', 'num')" in dash_html
    assert "toggleBfdColumnSort('data-maturity-epoch', 'num')" in dash_html
    assert "toggleBfdColumnSort('data-cancelled-epoch', 'num')" in dash_html
    assert "toggleBfdColumnSort('data-days-until-purge', 'num')" in dash_html
    assert "toggleBfdColumnSort('data-platform', 'text')" in dash_html
    assert "toggleBfdColumnSort('data-created-epoch', 'num')" in dash_html
    assert "toggleBfdColumnSort('data-last-epoch', 'num')" in dash_html
    assert "📅 Kayıt Tarihi" in dash_html
    assert "🔄 Yenileme" in dash_html
    assert "📆 Vade Tarihi" in dash_html
    assert "🚫 İptal Tarihi" in dash_html
    assert 'id="bfdSortArrow_data-created-epoch"' in dash_html
    assert 'id="bfdColFilter_babyName"' in dash_html
    assert 'id="bfdColFilter_birthDate"' in dash_html
    assert 'id="bfdColFilter_ageBucket"' in dash_html
    assert 'id="bfdColFilter_gender"' in dash_html
    assert 'id="bfdColFilter_accountStatus"' in dash_html
    assert 'id="bfdColFilter_planReason"' in dash_html
    assert 'id="bfdColFilter_renewal"' in dash_html
    assert 'id="bfdColFilter_maturityDate"' in dash_html
    assert 'id="bfdColFilter_cancelledDate"' in dash_html
    assert 'id="bfdColFilter_retention"' in dash_html
    assert 'id="bfdColFilter_inviteCode"' in dash_html
    assert 'id="bfdColFilter_primaryUser"' in dash_html
    assert 'id="bfdColFilter_extra1"' in dash_html
    assert 'id="bfdColFilter_extra2"' in dash_html
    assert 'id="bfdColFilter_sleep"' in dash_html
    assert 'id="bfdColFilter_routine"' in dash_html
    assert 'id="bfdColFilter_platform"' in dash_html
    assert 'id="bfdColFilter_createdAt"' in dash_html
    assert 'id="bfdColFilter_lastSeen"' in dash_html
    assert 'data-created-date="' in dash_html
    assert 'data-renewal-status="' in dash_html
    assert 'data-maturity-date="' in dash_html
    assert 'data-cancelled-date="' in dash_html
    assert 'colspan="20"' in dash_html
    import re
    bfd_sort_row_m = re.search(r'<tr class="bfd-th-sort-row">(.*?)</tr>', dash_html, re.S)
    assert bfd_sort_row_m is not None
    assert bfd_sort_row_m.group(1).count("<th") == 20
    bfd_filter_row_m = re.search(r'<tr class="bfd-th-filter-row">(.*?)</tr>', dash_html, re.S)
    assert bfd_filter_row_m is not None
    assert bfd_filter_row_m.group(1).count("<th") == 20
    bfd_body_row_m = re.search(r'<tr class="baby-directory-row"[^>]*>(.*?)</tr>', dash_html, re.S)
    assert bfd_body_row_m is not None
    assert bfd_body_row_m.group(1).count("<td") == 20


def test_group_b_webhook_family_vip_and_cockpit_one_click_toggle(client, db_session):
    """
    v4.58.21 3'lü Konsensüs (Claude CLI task-34 + Codex CLI task-68 + Antigravity) B Grubu (30 Gün ₺0) Doğrulaması:
    1) RevenueCat INITIAL_PURCHASE + period_type='TRIAL' (0 TL) webhook'u geldiğinde:
       - SubscriberLedger.status = 'intro_free_trial', offer_type = 'free_trial_1m' ve 30 günlük vade yazılmalı
         (expiration_at_ms gönderilmese ve standart 'misil_monthly' SKU adı kullanılsa bile 7 güne düşmemeli),
       - Kurucuya ait FamilyGroup.vip_active bayrağı webhook anında (0ms gecikmeyle) True yapılmalı.
    2) Kurucu Kokpiti Sekme 2 (#abExperimentCommandCard) üzerinde tek tuşla Grup B / Grup A geçiş kumandası
       (GET/POST /api/v1/analytics/ab-campaign-mode) dry-run ve mod geçişinde hatasız çalışmalı.
    """
    from app.db.models import FamilyGroup, SubscriberLedger, StoreSyncState, User
    from app.services.subscription import SubscriptionService
    from app.core.config import settings

    User.__table__.create(bind=db_session.get_bind(), checkfirst=True)
    FamilyGroup.__table__.create(bind=db_session.get_bind(), checkfirst=True)
    SubscriberLedger.__table__.create(bind=db_session.get_bind(), checkfirst=True)
    StoreSyncState.__table__.create(bind=db_session.get_bind(), checkfirst=True)

    # 1) Henüz VIP aktif olmayan bir FamilyGroup oluştur
    u_mom = User(email="gb30_mom@mishil.test", hashed_password="x", full_name="Grup B Anne")
    db_session.add(u_mom)
    db_session.flush()
    sub_uid = "SUB_GROUP_B_TRIAL_MOM_01"
    fg = FamilyGroup(
        name="Mışıl Grup B Ailesi",
        invite_code="GB30TR",
        room_key="rk_gb30tr_room_01",
        created_by_user_id=u_mom.id,
        vip_subscriber_id=sub_uid,
        vip_active=False,
        vip_plan="free",
    )
    db_session.add(fg)
    db_session.commit()

    # 2) RevenueCat INITIAL_PURCHASE + period_type='TRIAL' (price=0, presented_offering_id='group_b_free_first_month' ile)
    webhook_payload = {
        "event": {
            "type": "INITIAL_PURCHASE",
            "app_user_id": sub_uid,
            "original_transaction_id": sub_uid,
            "product_id": "misil_monthly",
            "presented_offering_id": "group_b_free_first_month",
            "store": "APP_STORE",
            "period_type": "TRIAL",
            "country_code": "TR",
            "currency": "TRY",
            "price": 0.0,
            "price_in_purchased_currency": 0.0,
        }
    }
    expected_secret = (settings.REVENUECAT_WEBHOOK_SECRET or "").strip()
    auth_hdr = f"Bearer {expected_secret}" if expected_secret else None
    SubscriptionService.process_revenuecat_webhook(db_session, webhook_payload, auth_hdr)

    # SubscriberLedger 30 günlük free_trial_1m olarak kaydedilmeli ve FamilyGroup.vip_active anında True olmalı
    ledger_row = db_session.query(SubscriberLedger).filter(SubscriberLedger.subscriber_id == sub_uid).first()
    assert ledger_row is not None
    assert ledger_row.status == "intro_free_trial"
    assert ledger_row.offer_type == "free_trial_1m"
    assert ledger_row.auto_renew_enabled is True

    db_session.refresh(fg)
    assert fg.vip_active is True
    assert fg.vip_plan == "monthly"

    # 3) Kokpit GET /api/v1/analytics/ab-campaign-mode varsayılan olarak group_a döndürmeli ve tüm hazırlık kontrolleri True olmalı
    get_mode_res = client.get("/api/v1/analytics/ab-campaign-mode", params={"pin": "MISIL-REV-9842"})
    assert get_mode_res.status_code == 200
    cm_state = get_mode_res.json()["campaign_mode_state"]
    assert cm_state["active_mode"] == "group_a"
    assert cm_state["group_b_ready"] is True
    assert all(cm_state["readiness_checks"].values())

    # 4) Kokpit POST /api/v1/analytics/ab-campaign-mode (dry_run=True) aktif modu değiştirmeden mağaza şablonunu doğrulamalı
    dry_res = client.post(
        "/api/v1/analytics/ab-campaign-mode",
        params={"pin": "MISIL-REV-9842"},
        json={"target_mode": "group_b", "platform": "all", "dry_run": True},
    )
    assert dry_res.status_code == 200
    dry_json = dry_res.json()
    assert dry_json["status"] == "ok"
    assert dry_json["dry_run"] is True
    assert dry_json["campaign_mode_state"]["active_mode"] == "group_a"
    assert dry_json["switch_result"]["android"]["active_offer_id"] == "free-first-month"
    assert dry_json["switch_result"]["ios"]["offer_mode"] == "FREE_TRIAL"

    # 5) Kokpit POST /api/v1/analytics/ab-campaign-mode (tek platform 'android' -> mixed, ardından 'all' -> group_b ve tekrar group_a'ya dönüş)
    act_and_b_res = client.post(
        "/api/v1/analytics/ab-campaign-mode",
        params={"pin": "MISIL-REV-9842"},
        json={"target_mode": "group_b", "platform": "android", "dry_run": False},
    )
    assert act_and_b_res.status_code == 200
    assert act_and_b_res.json()["campaign_mode_state"]["active_mode"] == "mixed"
    assert act_and_b_res.json()["campaign_mode_state"]["android_active_mode"] == "group_b"
    assert act_and_b_res.json()["campaign_mode_state"]["ios_active_mode"] == "group_a"

    act_b_res = client.post(
        "/api/v1/analytics/ab-campaign-mode",
        params={"pin": "MISIL-REV-9842"},
        json={"target_mode": "group_b", "platform": "all", "dry_run": False},
    )
    assert act_b_res.status_code == 200
    assert act_b_res.json()["campaign_mode_state"]["active_mode"] == "group_b"
    assert act_b_res.json()["campaign_mode_state"]["android_active_mode"] == "group_b"
    assert act_b_res.json()["campaign_mode_state"]["ios_active_mode"] == "group_b"

    # 5b) Eşzamanlı A + B (%50 / %50 Split) Modu & /ab-client-config deterministik kohort dağılımı
    act_split_res = client.post(
        "/api/v1/analytics/ab-campaign-mode",
        params={"pin": "MISIL-REV-9842"},
        json={"target_mode": "ab_split_50_50", "platform": "all", "dry_run": False},
    )
    assert act_split_res.status_code == 200
    split_state = act_split_res.json()["campaign_mode_state"]
    assert split_state["android_active_mode"] == "ab_split_50_50"
    assert split_state["ios_active_mode"] in ("group_a", "ab_split_50_50")
    assert act_split_res.json()["switch_result"]["android"]["active_offer_id"] == "intro-first-month+free-first-month"
    assert act_split_res.json()["switch_result"]["ios"]["effective_mode"] in ("group_a", "ab_split_50_50")

    assigned_set = set()
    for idx in range(20):
        cfg_r = client.get(
            "/api/v1/analytics/ab-client-config",
            params={"platform": "android", "device_uid": f"mishil_dev_seed_{idx}"},
        )
        assert cfg_r.status_code == 200
        cj = cfg_r.json()
        assert cj["active_mode"] == "ab_split_50_50"
        assert cj["split_active"] is True
        assert cj["assigned_variant"] in ("group_a", "group_b")
        assigned_set.add(cj["assigned_variant"])
    assert assigned_set == {"group_a", "group_b"}

    act_a_res = client.post(
        "/api/v1/analytics/ab-campaign-mode",
        params={"pin": "MISIL-REV-9842"},
        json={"target_mode": "group_a", "platform": "all", "dry_run": False},
    )
    assert act_a_res.status_code == 200
    assert act_a_res.json()["campaign_mode_state"]["active_mode"] == "group_a"
    assert act_a_res.json()["campaign_mode_state"]["android_active_mode"] == "group_a"
    assert act_a_res.json()["campaign_mode_state"]["ios_active_mode"] == "group_a"

    # 6) Kokpit HTML içinde Tek Tuş Kumanda butonlarının varlığını doğrula
    dash_html = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"}).text
    assert 'id="abCampaignSwitchWrap"' in dash_html
    assert 'id="btnAbDryRunCheck"' in dash_html
    assert 'id="btnActivateGroupB"' in dash_html
    assert 'id="btnActivateAbSplit"' in dash_html
    assert 'id="btnActivateGroupA"' in dash_html
    assert "triggerAbCampaignSwitch('group_b', false)" in dash_html
    assert "triggerAbCampaignSwitch('ab_split_50_50', false)" in dash_html


def test_revenuecat_webhook_triggers_server_side_meta_capi_deduplicated(client, db_session, monkeypatch):
    """
    v4.58.21+: RevenueCat INITIAL_PURCHASE geldiğinde:
    1) Ücretli abonelikte (49.99 TRY) Meta Graph API /activities uç noktasına hem 'Subscribe' (_valueToSum=49.99)
       hem de 'fb_mobile_purchase' (_valueToSum=49.99) olaylarını fb_order_id ile gönderir ve
       META_CAPI:INITIAL_PURCHASE:{sub_uid} ile tekilleştirir.
    2) Ücretsiz denemede (0 TRY / TRIAL) 'StartTrial' ve 'Subscribe' (_valueToSum=0.0) gönderir,
       'fb_mobile_purchase' göndermez.
    """
    from app.services.subscription import SubscriptionService
    from app.core.config import settings

    captured_calls = []

    def fake_send_meta_server_app_events(**kwargs):
        captured_calls.append(kwargs)
        return {
            "sent": True,
            "http_status": 200,
            "events": ["StartTrial", "Subscribe"] if kwargs.get("is_free_trial") else ["Subscribe", "fb_mobile_purchase"],
            "order_id": kwargs.get("order_id"),
        }

    monkeypatch.setattr(SubscriptionService, "send_meta_server_app_events", classmethod(lambda cls, **kw: fake_send_meta_server_app_events(**kw)))
    secret = settings.REVENUECAT_WEBHOOK_SECRET or "rc_webhook_secret_example_key"

    # 1) Ücretli İlk Ay İndirimli (49.99 TRY) iOS Aboneliği
    paid_payload = {
        "event": {
            "type": "INITIAL_PURCHASE",
            "app_user_id": "$RCAnonymousID:meta_capi_paid_01",
            "original_transaction_id": "290003999888777",
            "transaction_id": "290003999888777",
            "product_id": "misil_monthly",
            "store": "APP_STORE",
            "period_type": "INTRO",
            "currency": "TRY",
            "price_in_purchased_currency": 49.99,
            "purchased_at_ms": 1764450000000,
            "expiration_at_ms": 1767042000000,
        }
    }
    SubscriptionService.process_revenuecat_webhook(db_session, paid_payload, f"Bearer {secret}")
    assert len(captured_calls) == 1
    assert captured_calls[0]["sub_uid"] == "290003999888777"
    assert captured_calls[0]["order_id"] == "290003999888777"
    assert captured_calls[0]["is_free_trial"] is False
    assert captured_calls[0]["is_intro_offer"] is True
    assert captured_calls[0]["amount_local"] == 49.99
    assert captured_calls[0]["currency_code"] == "TRY"

    # Aynı INITIAL_PURCHASE webhook tekrar geldiğinde CAPI ikinci kez tetiklenmemeli
    SubscriptionService.process_revenuecat_webhook(db_session, paid_payload, f"Bearer {secret}")
    assert len(captured_calls) == 1

    # 2) Ücretsiz Deneme (0 TRY / TRIAL) Grup B Aboneliği
    trial_payload = {
        "event": {
            "type": "INITIAL_PURCHASE",
            "app_user_id": "$RCAnonymousID:meta_capi_trial_02",
            "original_transaction_id": "GPA.3399-8877-6655-44332",
            "transaction_id": "GPA.3399-8877-6655-44332",
            "product_id": "misilaylik:aylik-standart",
            "store": "PLAY_STORE",
            "period_type": "TRIAL",
            "currency": "TRY",
            "price_in_purchased_currency": 0.0,
            "purchased_at_ms": 1764450000000,
            "expiration_at_ms": 1767042000000,
        }
    }
    SubscriptionService.process_revenuecat_webhook(db_session, trial_payload, f"Bearer {secret}")
    assert len(captured_calls) == 2
    assert captured_calls[1]["sub_uid"] == "GPA.3399-8877-6655-44332"
    assert captured_calls[1]["platform_str"] == "android"
    assert captured_calls[1]["is_free_trial"] is True
    assert captured_calls[1]["amount_local"] == 0.0

    # 3) Cihazın AppInstallSignal -> BridgeClick (fbclid, IP, User-Agent) eşleşmesi resolve_subscriber_attribution_context ile çözümlenmeli
    from datetime import datetime, timezone
    from app.db.models import BridgeClick, AppInstallSignal
    clk = BridgeClick(
        route_path="/ios",
        channel="meta_ads",
        os_family="ios",
        target_store="app_store",
        is_bot=False,
        is_unique=True,
        has_fbclid=True,
        fbclid="IwAR3_test_meta_ad_click_998877",
        ip_masked="176.88.42.19|ios17",
        user_agent="Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15",
        created_at=datetime(2026, 11, 29, 10, 0, 0, tzinfo=timezone.utc),
    )
    db_session.add(clk)
    db_session.flush()
    sig = AppInstallSignal(
        device_uid="msl_meta_attr_test_dev_01",
        event_type="first_open",
        os_family="ios",
        platform="ios_native",
        app_version="4.58.21",
        ip_masked="176.88.42.19|ios17",
        matched_click_id=clk.id,
        matched_channel="meta_ads",
        match_confidence="high",
    )
    db_session.add(sig)
    db_session.commit()

    ctx = SubscriptionService.resolve_subscriber_attribution_context(
        db_session,
        device_uid="msl_meta_attr_test_dev_01",
        anon_id="XZ_TEST_ANON_99",
    )
    assert ctx["fbclid"] == "IwAR3_test_meta_ad_click_998877"
    assert ctx["fbc"].startswith("fb.1.") and ctx["fbc"].endswith(".IwAR3_test_meta_ad_click_998877")
    assert ctx["client_ip_address"] == "176.88.42.19"
    assert "iPhone OS 17_4" in ctx["client_user_agent"]
    assert ctx["app_version"] == "4.58.21"
    assert ctx["anon_id"] == "XZ_TEST_ANON_99"

    # 4) /api/v1/analytics/meta-capi-backfill daha önce webhook veya /subscriber-sync ile gönderilmiş kayıtları atlar (force_resend=False),
    # force_resend=True verildiğinde ise aynı base_uid (order_id) ile tekrar iletir.
    bf_skip = client.post(
        "/api/v1/analytics/meta-capi-backfill",
        params={"pin": "MISIL-REV-9842", "since_date": "2025-11-20", "force_resend": "false"},
    )
    assert bf_skip.status_code == 200
    bf_skip_items = {r["subscriber_id"]: r for r in bf_skip.json()["results"]}
    assert bf_skip_items["290003999888777"]["skipped"] is True
    assert len(captured_calls) == 2

    bf_force = client.post(
        "/api/v1/analytics/meta-capi-backfill",
        params={"pin": "MISIL-REV-9842", "since_date": "2025-11-20", "force_resend": "true"},
    )
    assert bf_force.status_code == 200
    assert len(captured_calls) >= 4
    forced_paid = next(c for c in captured_calls[2:] if c["sub_uid"] == "290003999888777")
    assert forced_paid["order_id"] == "290003999888777"


def test_dynamic_android_rc_anon_gpa_dedup_and_onboarding_purchase_sum_parity(client, db_session):
    """
    1) Android kullanıcısı için önce `/subscriber-sync` üzerinden `RCAnonymousID:...` ile açılan satır,
       ardından `GPA.xxxx` ile gelen RevenueCat webhook veya mutabakat sonrasında 2 ayrı satır olarak kalmamalı,
       dinamik olarak tekil `GPA.xxxx` satırında (`49.99 TL`) birleşmelidir.
    2) Onboarding hunisindeki `ab_a_purchases_count` değeri her zaman dinamik olarak
       `ios_ab_a_purchases_count + android_ab_a_purchases_count` toplamına birebir eşit olmalıdır
       (telemetri sinyali daha yüksek olsa bile gerçek SubscriberLedger sayısını şişirmemelidir).
    """
    from app.db.models import SubscriberLedger, AppInstallSignal
    from app.services.subscription import SubscriptionService
    from app.api.v1.endpoints.analytics import (
        _reconcile_ios_ledger_and_cancellations,
        invalidate_analytics_summary_cache,
        get_resilient_analytics_summary,
    )
    from app.core.config import settings

    # Mevcut bir RCAnonymousID gölge satırı ekle (eski /subscriber-sync davranışı)
    db_session.add(
        SubscriberLedger(
            subscriber_id="RCAnonymousID:dynamic_dup_and_01",
            rc_app_user_id="",
            device_uid="msl_dyn_and_dev_01",
            platform="android",
            product_id="misilaylik",
            plan_label="Mışıl Baby Aylık VIP",
            status="paid_active",
            offer_type="intro_1m_discounted",
            offer_code_name="intro-first-month",
            started_date="2026-11-28",
            converted_or_renewed_date="2026-11-28",
            maturity_or_renewal_date="2026-12-28",
            auto_renew_enabled=True,
            customer_price_try=149.99,
            developer_proceeds_try=109.04,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=109.04,
            country="TR",
            device_type="Android",
        )
    )
    db_session.commit()

    # Aynı kullanıcı için RevenueCat webhook GPA.xxxx sipariş numarasıyla geldiğinde gölge satır yerinde GPA.xxxx'e yükseltilmeli
    secret = settings.REVENUECAT_WEBHOOK_SECRET or "rc_webhook_secret_example_key"
    rc_payload = {
        "event": {
            "type": "INITIAL_PURCHASE",
            "app_user_id": "$RCAnonymousID:dynamic_dup_and_01",
            "original_transaction_id": "GPA.3311-2233-4455-66778..0",
            "transaction_id": "GPA.3311-2233-4455-66778..0",
            "product_id": "misilaylik:aylik-standart",
            "store": "PLAY_STORE",
            "period_type": "INTRO",
            "currency": "TRY",
            "price_in_purchased_currency": 49.99,
            "purchased_at_ms": 1764330000000,
            "expiration_at_ms": 1766922000000,
        }
    }
    SubscriptionService.process_revenuecat_webhook(db_session, rc_payload, f"Bearer {secret}")

    # Gölge satır kalmamalı, tek bir GPA.3311-2233-4455-66778 satırı (49.99 TL ve device_uid korunmuş) olmalı
    assert db_session.query(SubscriberLedger).filter_by(subscriber_id="RCAnonymousID:dynamic_dup_and_01").first() is None
    promoted = db_session.query(SubscriberLedger).filter_by(subscriber_id="GPA.3311-2233-4455-66778").one()
    assert promoted.device_uid == "msl_dyn_and_dev_01"
    assert promoted.customer_price_try == 49.99

    # Eğer geçmişten kalma hem RCAnonymousID hem GPA satırı yan yana duruyorsa _reconcile_ios_ledger_and_cancellations bunları dinamik birleştirmeli
    db_session.add(
        SubscriberLedger(
            subscriber_id="RCAnonymousID:legacy_dup_and_02",
            rc_app_user_id="",
            device_uid="msl_dyn_and_dev_02",
            platform="android",
            product_id="misilaylik",
            plan_label="Mışıl Baby Aylık VIP",
            status="paid_active",
            offer_type="intro_1m_discounted",
            offer_code_name="intro-first-month",
            started_date="2026-11-29",
            converted_or_renewed_date="2026-11-29",
            maturity_or_renewal_date="2026-12-29",
            auto_renew_enabled=True,
            customer_price_try=149.99,
            developer_proceeds_try=109.04,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=109.04,
            country="TR",
            device_type="Android",
        )
    )
    db_session.add(
        SubscriberLedger(
            subscriber_id="GPA.3399-0000-1111-22222",
            rc_app_user_id="$RCAnonymousID:legacy_dup_and_02",
            device_uid="msl_dyn_and_dev_02",
            platform="android",
            product_id="misilaylik",
            plan_label="Mışıl Baby Aylık VIP",
            status="paid_active",
            offer_type="intro_1m_discounted",
            offer_code_name="İlk Ay İndirimli Başlangıç (Google Play)",
            started_date="2026-11-29",
            converted_or_renewed_date="2026-11-29",
            maturity_or_renewal_date="2026-12-29",
            auto_renew_enabled=True,
            customer_price_try=149.99,
            developer_proceeds_try=109.04,
            expected_next_price_try=149.99,
            expected_next_proceeds_try=109.04,
            country="TR",
            device_type="Android",
        )
    )
    # Fazladan sahte/test ab_a_vip_started telemetri sinyali ekle (defter sayısını şişirmemeli)
    for idx in range(5):
        db_session.add(
            AppInstallSignal(
                device_uid=f"msl_extra_ios_sig_{idx}",
                event_type="ab_a_vip_started",
                os_family="ios",
                platform="ios_native",
                app_version="4.58.21",
            )
        )
    db_session.commit()

    _reconcile_ios_ledger_and_cancellations(db_session)
    db_session.commit()

    assert db_session.query(SubscriberLedger).filter_by(subscriber_id="RCAnonymousID:legacy_dup_and_02").first() is None
    healed_gpa = db_session.query(SubscriberLedger).filter_by(subscriber_id="GPA.3399-0000-1111-22222").one()
    assert healed_gpa.customer_price_try == 49.99

    invalidate_analytics_summary_cache(mark_reconcile=False)
    summary = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    onb_by_plat = summary["product_funnel"]["onboarding_step_funnel_by_platform"]
    all_a = onb_by_plat["all"]["ab_a_purchases_count"]
    ios_a = onb_by_plat["ios"]["ab_a_purchases_count"]
    and_a = onb_by_plat["android"]["ab_a_purchases_count"]
    assert all_a == ios_a + and_a
    assert onb_by_plat["all"]["ios_ab_a_purchases_count"] == ios_a
    assert onb_by_plat["all"]["android_ab_a_purchases_count"] == and_a


def test_tab8_reports_xss_limits_fail_open_badge_and_empty_db_safety(client, db_session):
    """
    §1 & §5 dayanıklılık ve XSS testleri:
    1) Boş DB ile dashboard 200 OK döner; exec_app_active_days '—' olur (ZeroDivisionError yok).
    2) cross_tab_reconciliation_audit eksik/boş döndürüldüğünde fail-open yeşil 7/7 yerine '⏳ ?/7 Mutabakat Bekleniyor' render edilir.
    3) Ülke adına XSS payload enjekte edildiğinde dashboard HTML'de kaçışsız <script>/<svg> sızmaz ve Top-10/90G sınırları korunur.
    """
    from app.api.v1.endpoints.analytics import invalidate_analytics_summary_cache
    from app.db.models import StoreDailyMetric, SubscriberLedger

    _clear_pin_rate_limit_state()
    invalidate_analytics_summary_cache(mark_reconcile=False)

    empty_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
    assert empty_res.status_code == 200
    assert 'id="exec_app_active_days"' in empty_res.text
    assert 'id="tabPane_tab8"' in empty_res.text

    # Fail-open mutabakat rozeti testi
    summary_no_audit = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    summary_no_audit["cross_tab_reconciliation_audit"] = {}
    with patch("app.api.v1.endpoints.analytics.get_resilient_analytics_summary", return_value=summary_no_audit):
        pending_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
        assert pending_res.status_code == 200
        assert "Mutabakat Bekleniyor" in pending_res.text
        assert "7/7 Mutabakat" not in pending_res.text

    # XSS + 90 gün + Top-10 sınır testi
    xss_payload = '</script><script>alert(1)</script>"><svg onload=alert(1)>'
    for idx in range(15):
        cc_code = f"C{idx:02d}"
        db_session.add(
            SubscriberLedger(
                subscriber_id=f"SUB_C_{idx}",
                device_uid=f"dev_c_{idx}",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık",
                status="paid_active",
                offer_type="paid_standard",
                started_date="2026-11-20",
                converted_or_renewed_date="2026-11-20",
                maturity_or_renewal_date="2026-12-20",
                auto_renew_enabled=True,
                customer_price_try=149.99,
                developer_proceeds_try=100.93,
                country=xss_payload if idx == 0 else cc_code,
            )
        )
    db_session.add(
        StoreDailyMetric(
            metric_date="2026-11-20",
            platform="ios",
            impressions=50,
            page_views=10,
            downloads_total=10,
        )
    )
    db_session.commit()
    invalidate_analytics_summary_cache(mark_reconcile=False)

    s_xss = get_resilient_analytics_summary(db_session, period="all", use_cache=False)
    rep = s_xss["analytics_reports"]
    assert len(rep["country_top10"]) == 11  # Top 10 + 'Diğer Ülkeler'
    assert rep["country_top10"][-1]["code"] == "OTHER"
    assert len(rep["daily_by_platform"]["all"]) <= 90

    xss_res = client.get("/api/v1/analytics/dashboard", params={"pin": "MISIL-REV-9842"})
    assert xss_res.status_code == 200
    assert "</script><script>alert(1)</script>" not in xss_res.text
    assert "<svg onload=alert(1)>" not in xss_res.text























