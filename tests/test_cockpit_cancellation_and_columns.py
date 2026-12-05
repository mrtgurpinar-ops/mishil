from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timedelta, timezone

from sqlalchemy import inspect


def _tr_date(iso_str: str) -> str:
    yyyy, mm, dd = iso_str[:10].split("-")
    return f"{dd}.{mm}.{yyyy}"


def test_cancelled_date_column_migration_and_real_lifecycle_resolution(db_session):
    """
    1) SubscriberLedger.cancelled_date sutunu mevcut olmalı ve ensure_historical_seed idempotent çalışmalı.
    2) _build_cancel_date_by_sid yalnızca gerçek SubscriptionLifecycleEvent (CANCELLATION / unsubscribe_detected_at)
       kayıtlarından iptal tarihini çözer; yoksa asla vade tarihini sahte iptal tarihi olarak yazmaz.
    """
    from app.api.v1.endpoints.analytics import _build_cancel_date_by_sid, ensure_historical_seed
    from app.db.models import SubscriberLedger, SubscriptionLifecycleEvent

    ensure_historical_seed(db_session)
    cols = {c["name"] for c in inspect(db_session.bind).get_columns("subscriber_ledger")}
    assert "cancelled_date" in cols

    db_session.add(
        SubscriberLedger(
            subscriber_id="SUB_CAN_KNOWN",
            platform="ios",
            product_id="misil_monthly",
            plan_label="Mışıl Baby Aylık VIP",
            status="paid_active",
            offer_type="paid_standard",
            started_date="2026-06-01",
            converted_or_renewed_date="2026-06-01",
            maturity_or_renewal_date="2026-07-01",
            auto_renew_enabled=False,
            customer_price_try=149.99,
            developer_proceeds_try=100.93,
            country="TR",
        )
    )
    db_session.add(
        SubscriberLedger(
            subscriber_id="SUB_CAN_UNKNOWN",
            platform="ios",
            product_id="misil_annual",
            plan_label="Mışıl Baby Yıllık VIP",
            status="paid_active",
            offer_type="paid_standard",
            started_date="2026-06-02",
            converted_or_renewed_date="2026-06-02",
            maturity_or_renewal_date="2027-06-02",
            auto_renew_enabled=False,
            customer_price_try=599.99,
            developer_proceeds_try=403.75,
            country="TR",
        )
    )
    db_session.add(
        SubscriptionLifecycleEvent(
            event_date="2026-06-10",
            platform="ios",
            event_type="SUB_CAN_KNOWN:cancelled",
            product_id="misil_monthly",
            plan_label="Mışıl Baby Aylık VIP",
        )
    )
    db_session.add(
        SubscriptionLifecycleEvent(
            event_date="2026-06-02",
            platform="ios",
            event_type="SUB_CAN_UNKNOWN:will_not_renew",
            product_id="misil_annual",
            plan_label="Mışıl Baby Yıllık VIP",
        )
    )
    db_session.add(
        SubscriptionLifecycleEvent(
            event_date="2026-06-11",
            platform="ios",
            event_type="$RCAnonymousID:abc_123:cancelled",
            product_id="misil_monthly",
            plan_label="Mışıl Baby Aylık VIP",
        )
    )
    db_session.commit()

    cancel_map = _build_cancel_date_by_sid(db_session)
    assert cancel_map.get("SUB_CAN_KNOWN") == "2026-06-10"
    assert cancel_map.get("$RCAnonymousID:abc_123") == "2026-06-11"
    assert "SUB_CAN_UNKNOWN" not in cancel_map


def test_unexpired_renewal_cancelled_stays_active_and_three_column_parity(client, db_session, monkeypatch):
    """
    Kokpit kuralları ve 20 sütunlu rehber / 12 sütunlu defter doğrulaması:
    - Oto-yenilemeyi iptal etmiş ama vade tarihi henüz gelmemiş ücretli + ücretsiz deneme aboneleri:
      * Aktif abone sayılarında (currently_entitled_vip_total, active_vip_total, active_accounts_count) tutulur
      * Beklenen tekrarlayan MRR dışında tutulur
      * Tablo sütunlarında: 🛡️ Aktif / Pasif = yalnızca '🟢 Aktif', 🔄 Yenileme = '🔴 Pasif',
        📆 Vade Tarihi = vade, 🚫 İptal Tarihi = gerçek iptal tarihi (yoksa '—', asla vade ile uydurulmaz)
    - Vadesi geçmiş yenileme iptali hemen 'passive_expired' ('🔴 Pasif') olur (ek grace koruma verilmez).
    - Hiç abonelik başlatmamış kullanıcı '⚪ Paywall Öncesi (Abonelik Başlatmadı)' yazar ('Ödeme Yapmayan' yok).
    - C1-C7 mutabakat kontratlarının tamamı (7/7) geçer; CSV çıktıları ve HTML tablo başlıkları tam eşleşir.
    """
    from app.api.v1.endpoints.analytics import invalidate_analytics_summary_cache
    from app.db.models import Baby, FamilyGroup, FamilyMember, SubscriberLedger, User

    monkeypatch.setenv("MISIL_SKIP_LIVE_STORE_SYNC_IN_SUMMARY", "1")
    monkeypatch.setattr("app.api.v1.endpoints.analytics._get_live_apple_itunes_rating", lambda: (0.0, 0))

    now_utc = datetime.now(timezone.utc)
    tz_tr = timezone(timedelta(hours=3))
    now_tr = now_utc.astimezone(tz_tr)

    today_iso = now_tr.strftime("%Y-%m-%d")
    yesterday_iso = (now_tr - timedelta(days=1)).strftime("%Y-%m-%d")
    cancel_3d_ago_iso = (now_tr - timedelta(days=3)).strftime("%Y-%m-%d")
    future_20d_iso = (now_tr + timedelta(days=20)).strftime("%Y-%m-%d")
    future_10d_iso = (now_tr + timedelta(days=10)).strftime("%Y-%m-%d")
    future_300d_iso = (now_tr + timedelta(days=300)).strftime("%Y-%m-%d")

    def _create_family(baby_name: str, dev_uid: str, creator_name: str):
        res = client.post(
            "/api/v1/family/create",
            json={
                "baby_name": baby_name,
                "birth_date": "2026-07-01",
                "creator_name": creator_name,
                "role": "mother",
                "device_uid": dev_uid,
            },
        )
        assert res.status_code == 200

    # 1) Normal yenilenen aktif yıllık VIP (MRR'ye dahil)
    _create_family("Alya Aktif", "dev_alya_ar_on", "Anne Alya")
    db_session.add(
        SubscriberLedger(
            subscriber_id="SUB_ALYA_AR_ON",
            device_uid="dev_alya_ar_on",
            platform="ios",
            product_id="misil_annual",
            plan_label="Mışıl Baby Yıllık VIP",
            status="paid_active",
            offer_type="paid_standard",
            started_date=today_iso,
            converted_or_renewed_date=today_iso,
            maturity_or_renewal_date=future_300d_iso,
            cancelled_date=None,
            auto_renew_enabled=True,
            customer_price_try=599.99,
            developer_proceeds_try=403.75,
            expected_next_price_try=599.99,
            expected_next_proceeds_try=403.75,
            country="TR",
        )
    )

    # 2) Ücretli yenileme iptal (Android), vadesi gelecekte -> 🟢 Aktif ama MRR dışı, iptal tarihi bilinmiyor ('—')
    _create_family("Beren VadeAktif", "dev_beren_wnr_paid", "Anne Beren")
    db_session.add(
        SubscriberLedger(
            subscriber_id="SUB_BEREN_WNR_PAID",
            device_uid="dev_beren_wnr_paid",
            platform="android",
            product_id="misilaylik",
            plan_label="Mışıl Baby Aylık VIP",
            status="paid_active",
            offer_type="paid_standard",
            started_date=cancel_3d_ago_iso,
            converted_or_renewed_date=cancel_3d_ago_iso,
            maturity_or_renewal_date=future_20d_iso,
            cancelled_date=None,
            auto_renew_enabled=False,
            customer_price_try=149.99,
            developer_proceeds_try=109.04,
            expected_next_price_try=0.0,
            expected_next_proceeds_try=0.0,
            country="TR",
        )
    )

    # 3) Ücretsiz deneme yenileme iptal, vadesi gelecekte -> 🟢 Aktif (intro_free_trial), iptal tarihi var
    _create_family("Cem DenemeAktif", "dev_cem_wnr_trial", "Anne Cem")
    db_session.add(
        SubscriberLedger(
            subscriber_id="SUB_CEM_WNR_TRIAL",
            device_uid="dev_cem_wnr_trial",
            platform="ios",
            product_id="misil_monthly",
            plan_label="Mışıl Baby Aylık VIP",
            status="intro_free_trial",
            offer_type="free_trial_1m",
            started_date=cancel_3d_ago_iso,
            converted_or_renewed_date=None,
            maturity_or_renewal_date=future_10d_iso,
            cancelled_date=cancel_3d_ago_iso,
            auto_renew_enabled=False,
            customer_price_try=0.0,
            developer_proceeds_try=0.0,
            expected_next_price_try=0.0,
            expected_next_proceeds_try=0.0,
            country="TR",
        )
    )

    # 4) Yenilemesi kapatılmış ve vadesi dün dolmuş -> Anında 🔴 Pasif (passive_expired)
    _create_family("Deniz VadeDoldu", "dev_deniz_wnr_exp", "Anne Deniz")
    db_session.add(
        SubscriberLedger(
            subscriber_id="SUB_DENIZ_WNR_EXP",
            device_uid="dev_deniz_wnr_exp",
            platform="ios",
            product_id="misil_monthly",
            plan_label="Mışıl Baby Aylık VIP",
            status="paid_active",
            offer_type="paid_standard",
            started_date=(now_tr - timedelta(days=32)).strftime("%Y-%m-%d"),
            converted_or_renewed_date=(now_tr - timedelta(days=32)).strftime("%Y-%m-%d"),
            maturity_or_renewal_date=yesterday_iso,
            cancelled_date=cancel_3d_ago_iso,
            auto_renew_enabled=False,
            customer_price_try=149.99,
            developer_proceeds_try=100.93,
            expected_next_price_try=0.0,
            expected_next_proceeds_try=0.0,
            country="TR",
        )
    )

    # 5) Hiç abonelik başlatmamış -> Paywall Öncesi (Abonelik Başlatmadı)
    _create_family("Elif PaywallOncesi", "dev_elif_unpaid", "Anne Elif")
    db_session.commit()

    invalidate_analytics_summary_cache(mark_reconcile=False, reset_baseline_stamp=False)
    sum_res = client.get("/api/v1/analytics/summary?pin=MISIL-REV-9842&period=all")
    assert sum_res.status_code == 200
    data = sum_res.json()

    # C1-C7 tam mutabakatı 7/7 geçmeli
    audit = data.get("cross_tab_reconciliation_audit") or {}
    assert audit.get("contracts_passed") == 7, audit
    assert audit.get("contracts_checked") == 7, audit
    assert audit.get("all_passed") is True, audit

    # Aktif / Pasif & Yenileme sayımları
    bfd = data["baby_family_directory"]
    assert bfd["active_accounts_count"] == 3  # Alya + Beren + Cem
    assert bfd["active_renewal_cancelled_count"] == 2  # Beren + Cem
    assert bfd["passive_expired_count"] == 1  # Deniz
    assert bfd["passive_unpaid_count"] == 1  # Elif
    assert bfd["renewal_active_count"] == 1  # Alya
    assert bfd["renewal_passive_count"] == 3  # Beren + Cem + Deniz

    # Beklenen tekrarlayan MRR sadece auto_renew_enabled=True (Alya) içerir
    fl = data["financial_ledger"]
    assert round(fl["projected_total_mrr_net_try"], 2) == round(403.75 / 12.0, 2)
    assert fl["currently_entitled_paid_subs_count"] == 2  # Alya + Beren (Deniz süresi dolduğu için hariç)
    assert data["canonical_subscribers_all"]["currently_entitled_vip_total"] == 3  # Alya + Beren + Cem
    exec_cards = {c["id"]: c for c in (data.get("executive_summary", {}).get("cards") or [])}
    assert exec_cards["exec_entitled_vip"]["value_display"] == "3 VIP"
    assert "1 yenileme açık + 1 yenileme iptal" in exec_cards["exec_entitled_vip"]["subtext"]
    assert "+ 1 🎁 Grup B (İlk Ay ₺0 Abone)" in exec_cards["exec_entitled_vip"]["subtext"]
    assert "Yenileme İptal (Vade Sonuna Kadar Aktif)" in exec_cards["exec_cancel_signals"]["subtext"]
    tr_all = next(c for c in fl["country_revenue_breakdown"] if c["code"] == "TR")
    assert tr_all["active_vip_count"] == 3  # Alya + Beren + Cem
    assert tr_all["cancelled_subs_count"] == 1  # Deniz süresi doldu
    today_res = client.get("/api/v1/analytics/summary?pin=MISIL-REV-9842&period=today")
    assert today_res.status_code == 200
    tr_today = next(c for c in today_res.json()["financial_ledger"]["country_revenue_breakdown"] if c["code"] == "TR")
    assert tr_today["active_vip_count"] == 1  # Yalnızca bugün başlayan Alya

    by_baby = {item["baby_name"]: item for item in bfd["items"]}

    # Alya: Aktif / Yenileme Aktif / Vade var / İptal '—'
    assert by_baby["Alya Aktif"]["account_status"] == "active"
    assert by_baby["Alya Aktif"]["renewal_status"] == "active"
    assert by_baby["Alya Aktif"]["maturity_date_tr"] == _tr_date(future_300d_iso)
    assert by_baby["Alya Aktif"]["cancelled_date_tr"] == "—"

    # Beren: Aktif (vade gelmedi) / Yenileme Pasif / Vade var / İptal tarihi sahte değil -> '—'
    assert by_baby["Beren VadeAktif"]["account_status"] == "active"
    assert by_baby["Beren VadeAktif"]["renewal_status"] == "passive"
    assert by_baby["Beren VadeAktif"]["maturity_date_tr"] == _tr_date(future_20d_iso)
    assert by_baby["Beren VadeAktif"]["cancelled_date_tr"] == "—"
    assert by_baby["Beren VadeAktif"]["cancelled_date_tr"] != by_baby["Beren VadeAktif"]["maturity_date_tr"]

    # Cem: Ücretsiz deneme yenileme iptal ama vade gelmedi -> Aktif / Yenileme Pasif / İptal tarihi gerçek
    assert by_baby["Cem DenemeAktif"]["account_status"] == "active"
    assert by_baby["Cem DenemeAktif"]["renewal_status"] == "passive"
    assert by_baby["Cem DenemeAktif"]["maturity_date_tr"] == _tr_date(future_10d_iso)
    assert by_baby["Cem DenemeAktif"]["cancelled_date_tr"] == _tr_date(cancel_3d_ago_iso)

    # Deniz: Dün vadesi doldu -> Anında passive_expired (grace verilmez)
    assert by_baby["Deniz VadeDoldu"]["account_status"] == "passive_expired"
    assert by_baby["Deniz VadeDoldu"]["renewal_status"] == "passive"
    assert by_baby["Deniz VadeDoldu"]["cancelled_date_tr"] == _tr_date(cancel_3d_ago_iso)

    # Elif: Paywall Öncesi
    assert by_baby["Elif PaywallOncesi"]["account_status"] == "passive_unpaid"
    assert by_baby["Elif PaywallOncesi"]["renewal_status"] == "none"
    assert "Paywall Öncesi" in by_baby["Elif PaywallOncesi"]["vip_plan_label"]
    assert by_baby["Elif PaywallOncesi"]["maturity_date_tr"] == "—"
    assert by_baby["Elif PaywallOncesi"]["cancelled_date_tr"] == "—"

    # Dashboard HTML kontrolü (Tab 1 12 sütun, Tab 6 20 sütun, Paywall Öncesi, tek rozet)
    dash_res = client.get("/api/v1/analytics/dashboard?pin=MISIL-REV-9842")
    assert dash_res.status_code == 200
    dash_html = dash_res.text
    assert "Ödeme Yapmayan" not in dash_html
    assert "Paywall Öncesi (Abonelik Başlatmadı)" in dash_html
    assert 'id="bfdFilterBtn_renewal_cancelled"' in dash_html
    assert "🚫 İptal Tarihi" in dash_html

    ledger_head_m = re.search(r'id="appleLedgerTableWrap"[^>]*>\s*<table>\s*<thead>\s*<tr>(.*?)</tr>', dash_html, re.S)
    assert ledger_head_m is not None
    assert ledger_head_m.group(1).count("<th") == 12

    # CSV ihracatları doğrulaması
    csv_users_res = client.get("/api/v1/analytics/export-users.csv?pin=MISIL-REV-9842&status=renewal_cancelled")
    assert csv_users_res.status_code == 200
    u_rows = list(csv.reader(io.StringIO(csv_users_res.text.lstrip("\ufeff")), delimiter=";"))
    assert "Yenileme Durumu" in u_rows[0]
    assert "Vade Tarihi" in u_rows[0]
    assert "İptal Tarihi" in u_rows[0]
    baby_name_col = u_rows[0].index("Bebek Adı")
    exported_babies = {r[baby_name_col] for r in u_rows[1:]}
    assert exported_babies == {"Beren VadeAktif", "Cem DenemeAktif"}

    csv_ledger_res = client.get("/api/v1/analytics/export-ledger.csv?pin=MISIL-REV-9842")
    assert csv_ledger_res.status_code == 200
    l_rows = list(csv.reader(io.StringIO(csv_ledger_res.text.lstrip("\ufeff")), delimiter=";"))
    assert "İptal Tarihi" in l_rows[0]


def test_rc_t0_device_uid_bridge_links_family_during_subscriber_sync(client, db_session, monkeypatch):
    """
    device_uid boş olan RC_T0 / RevenueCat satırı, /subscriber-sync çağrısı geldiğinde
    RC_T0 device_uid backfill ve FamilyGroup.vip_active köprüsü ile aileye bağlanır;
    böylece aktif kullanıcı Paywall Öncesi havuzuna düşmez.
    """
    from app.api.v1.endpoints.analytics import invalidate_analytics_summary_cache
    from app.db.models import FamilyGroup, SubscriberLedger

    monkeypatch.setenv("MISIL_SKIP_LIVE_STORE_SYNC_IN_SUMMARY", "1")
    monkeypatch.setattr("app.api.v1.endpoints.analytics._get_live_apple_itunes_rating", lambda: (0.0, 0))

    now_utc = datetime.now(timezone.utc)
    future_iso = (now_utc + timedelta(days=25)).strftime("%Y-%m-%d")
    today_iso = now_utc.strftime("%Y-%m-%d")

    r_fam = client.post(
        "/api/v1/family/create",
        json={
            "baby_name": "Ege Köprü",
            "birth_date": "2026-08-01",
            "creator_name": "Anne Ege",
            "role": "mother",
            "device_uid": "dev_ege_bridge_01",
        },
    )
    assert r_fam.status_code == 200

    # İlk aşamada device_uid'i boş bir RC_T0 satırı mevcut olsun (ör. erken webhook)
    db_session.add(
        SubscriberLedger(
            subscriber_id="RC_T0_tx_ege_123",
            rc_app_user_id="$RCAnonymousID:ege_anon_123",
            device_uid=None,
            platform="ios",
            product_id="misil_monthly",
            plan_label="Mışıl Baby Aylık VIP",
            status="paid_active",
            offer_type="paid_standard",
            started_date=today_iso,
            converted_or_renewed_date=today_iso,
            maturity_or_renewal_date=future_iso,
            cancelled_date=None,
            auto_renew_enabled=False,
            customer_price_try=149.99,
            developer_proceeds_try=100.93,
            country="TR",
        )
    )
    db_session.commit()

    # Admin PIN ile /subscriber-sync çağrısı geldiğinde köprü device_uid + FamilyGroup.vip_active bağlanmalı
    sync_res = client.post(
        "/api/v1/analytics/subscriber-sync",
        headers={"x-admin-pin": "MISIL-REV-9842"},
        json={
            "subscriber_id": "$RCAnonymousID:ege_anon_123",
            "device_uid": "dev_ege_bridge_01",
            "platform": "ios",
            "product_id": "misil_monthly",
            "status": "paid_active",
            "started_date": today_iso,
            "maturity_or_renewal_date": future_iso,
            "auto_renew_enabled": False,
        },
    )
    assert sync_res.status_code == 200

    fam = db_session.query(FamilyGroup).first()
    assert fam is not None
    assert fam.vip_active is True

    rc_row = db_session.query(SubscriberLedger).filter(SubscriberLedger.subscriber_id == "RC_T0_tx_ege_123").first()
    assert rc_row is not None
    assert rc_row.device_uid == "dev_ege_bridge_01"
    assert rc_row.cancelled_date is None

    invalidate_analytics_summary_cache(mark_reconcile=False, reset_baseline_stamp=False)
    sum_res = client.get("/api/v1/analytics/summary?pin=MISIL-REV-9842&period=all")
    assert sum_res.status_code == 200
    bfd = sum_res.json()["baby_family_directory"]
    assert bfd["passive_unpaid_count"] == 0
    assert bfd["active_accounts_count"] == 1
    assert bfd["items"][0]["account_status"] == "active"
    assert bfd["items"][0]["renewal_status"] == "passive"
    assert bfd["items"][0]["cancelled_date_tr"] == "—"

    dash_res = client.get("/api/v1/analytics/dashboard?pin=MISIL-REV-9842&period=all")
    assert dash_res.status_code == 200
    assert 'id="bfdFilteredSummaryBar"' in dash_res.text
    assert 'id="bfdVisibleCountBadge"' in dash_res.text
    assert 'id="bfdSummaryCountText"' in dash_res.text
    assert "visFamilies" in dash_res.text
    assert "visRenCan" in dash_res.text
    assert "activeFilterCount" in dash_res.text
