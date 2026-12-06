import json
import os
import re
import subprocess
import tempfile
from datetime import date, datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.endpoints.analytics import (
    META_ADS_SYNC_STATE_KEY,
    get_resilient_analytics_summary,
    invalidate_analytics_summary_cache,
    sync_meta_ads_to_db,
)
from app.db.base import get_db
from app.db.models import (
    AppInstallSignal,
    Base,
    CampaignConfig,
    MetaAdDailyMetric,
    StoreSyncState,
    SubscriberLedger,
    SubscriptionLifecycleEvent,
)
from app.main import app
from app.services.meta_ads_service import (
    CANONICAL_INSTALL_ACTION_TYPES,
    CANONICAL_PURCHASE_ACTION_TYPES,
    classify_campaign_platform,
    extract_canonical_action,
    fetch_meta_campaign_daily_metrics,
    parse_daily_budget_try,
    parse_spend_try,
    redact_meta_text,
    safe_ratio,
    sanitize_graph_next_url,
)


SECRET_TEST_TOKEN = "EAATEST999988887777666655554444333322221111"


def _make_memory_session():
    eng = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(bind=eng)
    SessionCls = sessionmaker(autocommit=False, autoflush=False, bind=eng)
    return eng, SessionCls


def test_canonical_action_deduplication_and_budget_math():
    # Action order must NOT change result, and overlapping purchase/install types must NEVER be summed
    actions_a = [
        {"action_type": "app_custom_event.fb_mobile_purchase", "value": "3"},
        {"action_type": "purchase", "value": "3"},
        {"action_type": "omni_purchase", "value": "3"},
        {"action_type": "onsite_app_purchase", "value": "3"},
        {"action_type": "mobile_app_install", "value": "19"},
        {"action_type": "omni_app_install", "value": "19"},
    ]
    actions_b = list(reversed(actions_a))

    t1, v1 = extract_canonical_action(actions_a, CANONICAL_PURCHASE_ACTION_TYPES)
    t2, v2 = extract_canonical_action(actions_b, CANONICAL_PURCHASE_ACTION_TYPES)
    assert t1 == "omni_purchase" and v1 == 3.0
    assert t2 == "omni_purchase" and v2 == 3.0

    it1, iv1 = extract_canonical_action(actions_a, CANONICAL_INSTALL_ACTION_TYPES)
    it2, iv2 = extract_canonical_action(actions_b, CANONICAL_INSTALL_ACTION_TYPES)
    assert it1 == "omni_app_install" and iv1 == 19.0
    assert it2 == "omni_app_install" and iv2 == 19.0

    # Fallback when omni_* is absent
    t_fb, v_fb = extract_canonical_action([{"action_type": "purchase", "value": "2"}], CANONICAL_PURCHASE_ACTION_TYPES)
    assert t_fb == "purchase" and v_fb == 2.0

    # daily_budget is minor units (40000 -> 400.00 TRY), spend is major TRY ("741.17" -> 741.17)
    assert parse_daily_budget_try("40000") == 400.0
    assert parse_daily_budget_try("80000") == 800.0
    assert parse_daily_budget_try(None) == 0.0
    assert parse_spend_try("741.17") == 741.17
    assert parse_spend_try("") == 0.0

    # Zero denominator returns None
    assert safe_ratio(100.0, 0) is None
    assert safe_ratio(100.0, 4) == 25.0


def test_platform_classification_and_url_security():
    # Structured promoted_object wins over name
    assert classify_campaign_platform("Genel Kampanya", {"object_store_url": "https://apps.apple.com/app/id6809223195"}) == ("ios", "promoted_object")
    assert classify_campaign_platform("Genel Kampanya", {"object_store_url": "https://play.google.com/store/apps/details?id=com.levitas.misilbaby"}) == ("android", "promoted_object")
    # Name fallback
    assert classify_campaign_platform("Mışıl Baby Trafik Kampanyası - iOS - Abonelik", None) == ("ios", "name_fallback")
    assert classify_campaign_platform("Mışıl Baby Trafik Kampanyası - Android - Abonelik", None) == ("android", "name_fallback")
    assert classify_campaign_platform("Mışıl Baby iOS + Android Karma", None) == ("mixed", "name_fallback")
    assert classify_campaign_platform("Genel Marka Bilinirliği", None) == ("unknown", "unknown")

    # Host/HTTPS & token stripping in paging.next
    clean_u = sanitize_graph_next_url(f"https://graph.facebook.com/v21.0/act_111/insights?after=CUR1&access_token={SECRET_TEST_TOKEN}&limit=50")
    assert clean_u is not None
    assert SECRET_TEST_TOKEN not in clean_u
    assert "access_token" not in clean_u
    assert "after=CUR1" in clean_u

    assert sanitize_graph_next_url("http://graph.facebook.com/v21.0/act_111/insights") is None
    assert sanitize_graph_next_url("https://evil.example.com/v21.0/act_111/insights") is None
    assert SECRET_TEST_TOKEN not in redact_meta_text(f"err access_token={SECRET_TEST_TOKEN} {SECRET_TEST_TOKEN}", SECRET_TEST_TOKEN)

    # HTTP redirect handler MUST block 3xx redirects so Bearer token never leaks to another host
    import urllib.error
    import urllib.request
    from app.services.meta_ads_service import _NoRedirectHandler

    handler = _NoRedirectHandler()
    dummy_req = urllib.request.Request("https://graph.facebook.com/v21.0/act_111/campaigns", headers={"Authorization": f"Bearer {SECRET_TEST_TOKEN}"})
    try:
        handler.redirect_request(dummy_req, None, 302, "Found", {}, "https://evil.example.com/steal")
        assert False, "Redirect should have been blocked"
    except urllib.error.HTTPError as exc:
        assert exc.code == 302


def test_meta_fetch_pagination_bearer_header_retry_and_deleted_campaign_left_join():
    seen_requests = []
    rate_limit_once = {"done": False}

    def fake_http(url, headers, timeout_sec):
        seen_requests.append((url, dict(headers)))
        # Token MUST only live in Authorization header, never in query string
        assert headers.get("Authorization") == f"Bearer {SECRET_TEST_TOKEN}"
        assert "access_token=" not in url
        assert SECRET_TEST_TOKEN not in url

        if "/campaigns?" in url:
            return 200, {}, json.dumps({
                "data": [
                    {
                        "id": "camp_ios_1",
                        "name": "Mışıl Baby - iOS - Abonelik",
                        "status": "ACTIVE",
                        "effective_status": "ACTIVE",
                        "daily_budget": "80000",
                    },
                    {
                        "id": "camp_and_1",
                        "name": "Mışıl Baby - Android - Abonelik",
                        "status": "PAUSED",
                        "effective_status": "PAUSED",
                        "daily_budget": "40000",
                    },
                ]
            })

        if "/insights?" in url and "after=PAGE2" not in url:
            if not rate_limit_once["done"]:
                rate_limit_once["done"] = True
                return 429, {"retry-after": "0.01"}, json.dumps({"error": {"code": 17, "message": "User request limit reached"}})
            return 200, {}, json.dumps({
                "data": [
                    {
                        "date_start": "2026-11-30",
                        "campaign_id": "camp_ios_1",
                        "campaign_name": "Mışıl Baby - iOS - Abonelik",
                        "spend": "1356.46",
                        "impressions": "11912",
                        "clicks": "100",
                        "inline_link_clicks": "60",
                        "account_currency": "TRY",
                        "actions": [
                            {"action_type": "omni_purchase", "value": "3"},
                            {"action_type": "purchase", "value": "3"},
                            {"action_type": "onsite_app_purchase", "value": "3"},
                            {"action_type": "omni_app_install", "value": "19"},
                            {"action_type": "mobile_app_install", "value": "19"},
                            {"action_type": "link_click", "value": "60"},
                        ],
                        "action_values": [
                            {"action_type": "omni_purchase", "value": "449.97"},
                            {"action_type": "purchase", "value": "449.97"},
                        ],
                    }
                ],
                "paging": {
                    "next": f"https://graph.facebook.com/v21.0/act_1112385351539155/insights?after=PAGE2&access_token={SECRET_TEST_TOKEN}"
                },
            })

        # Page 2 includes a deleted/missing campaign (not in /campaigns) + malicious next host
        return 200, {}, json.dumps({
            "data": [
                {
                    "date_start": "2026-11-30",
                    "campaign_id": "camp_deleted_99",
                    "campaign_name": "Eski Silinmiş Android Kampanya",
                    "spend": "200.00",
                    "impressions": "2000",
                    "clicks": "40",
                    "actions": [{"action_type": "mobile_app_install", "value": "8"}],
                }
            ],
            "paging": {
                "next": "https://malicious.invalid/steal?after=LOOP"
            },
        })

    res = fetch_meta_campaign_daily_metrics(
        days_back=10,
        is_backfill=False,
        today_override=date(2026, 12, 1),
        creds_override={"configured": True, "token": SECRET_TEST_TOKEN, "ad_account_id": "1112385351539155", "api_version": "v21.0"},
        http_get_fn=fake_http,
        sleep_fn=lambda _: None,
    )

    assert res["connected"] is True
    assert res["completed_all_chunks"] is True
    assert len(res["rows"]) == 2
    by_cid = {r["campaign_id"]: r for r in res["rows"]}
    assert by_cid["camp_ios_1"]["purchases"] == 3
    assert by_cid["camp_ios_1"]["installs"] == 19
    assert by_cid["camp_ios_1"]["daily_budget_try"] == 800.0
    assert by_cid["camp_ios_1"]["spend_try"] == 1356.46
    assert by_cid["camp_ios_1"]["purchase_value_try"] == 449.97
    assert by_cid["camp_ios_1"]["platform"] == "ios"
    # Deleted campaign preserved with status="unknown"
    assert by_cid["camp_deleted_99"]["campaign_status"] == "unknown"
    assert by_cid["camp_deleted_99"]["installs"] == 8
    assert by_cid["camp_deleted_99"]["platform"] == "android"


def test_meta_auth_error_no_retry_and_preserves_existing_db_rows():
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    try:
        db.add(
            MetaAdDailyMetric(
                metric_date="2026-11-30",
                campaign_id="camp_existing",
                campaign_name="Mevcut Kampanya - iOS",
                campaign_status="ACTIVE",
                platform="ios",
                platform_source="name_fallback",
                currency="TRY",
                daily_budget_try=800.0,
                spend_try=500.0,
                impressions=5000,
                clicks=100,
                link_clicks=60,
                installs=10,
                purchases=2,
            )
        )
        db.add(
            StoreSyncState(
                state_key=META_ADS_SYNC_STATE_KEY,
                snapshot_json={"connected": True, "backfill_completed": True, "last_synced_at": "30.11.2026 12:00 TSİ"},
                last_synced_at_str="30.11.2026 12:00 TSİ",
            )
        )
        db.commit()

        call_count = {"n": 0}

        def auth_fail_http(url, headers, timeout_sec):
            call_count["n"] += 1
            return 401, {}, json.dumps({"error": {"code": 190, "message": f"Invalid token {SECRET_TEST_TOKEN}"}})

        def fail_fetcher(**kwargs):
            return fetch_meta_campaign_daily_metrics(
                **kwargs,
                creds_override={"configured": True, "token": SECRET_TEST_TOKEN, "ad_account_id": "1112385351539155", "api_version": "v21.0"},
                http_get_fn=auth_fail_http,
                sleep_fn=lambda _: None,
            )

        res = sync_meta_ads_to_db(db, days_back=10, fetcher=fail_fetcher)
        # 401/190 must NOT retry
        assert call_count["n"] == 1
        assert res["connected"] is False
        assert res["error_code"] == 190
        # Existing rows & previous last_synced_at MUST be preserved
        assert db.query(MetaAdDailyMetric).count() == 1
        st = db.query(StoreSyncState).filter(StoreSyncState.state_key == META_ADS_SYNC_STATE_KEY).first()
        assert st.snapshot_json["last_synced_at"] == "30.11.2026 12:00 TSİ"
        assert SECRET_TEST_TOKEN not in json.dumps(st.snapshot_json)
    finally:
        db.close()


def test_cockpit_meta_live_priority_ab_annual_attribution_post_purchase_cancel_and_js_syntax():
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    tz_tr = timezone(timedelta(hours=3))
    today_s = datetime.now(tz_tr).strftime("%Y-%m-%d")
    yest_s = (datetime.now(tz_tr) - timedelta(days=1)).strftime("%Y-%m-%d")
    old_s = (datetime.now(tz_tr) - timedelta(days=20)).strftime("%Y-%m-%d")

    try:
        # 1) Manual CampaignConfig: Apple ASA ($77) + old manual Meta ($999) which MUST NOT double-add when live Meta API exists
        db.add(CampaignConfig(channel_key="apple_search_ads", display_name="Apple ASA", spend_usd=77.0))
        db.add(CampaignConfig(channel_key="meta_ads_ios", display_name="Old Manual Meta", spend_usd=999.0))

        # 2) Live MetaAdDailyMetric rows across today, yesterday, and 20 days ago
        db.add_all([
            MetaAdDailyMetric(
                metric_date=today_s,
                campaign_id="c_ios_sub",
                campaign_name="Mışıl Baby Trafik Kampanyası - iOS - Abonelik",
                campaign_status="ACTIVE",
                platform="ios",
                platform_source="name_fallback",
                currency="TRY",
                daily_budget_try=800.0,
                spend_try=420.50,
                impressions=5000,
                clicks=80,
                link_clicks=50,
                installs=12,
                purchases=2,
                purchase_value_try=199.98,
            ),
            MetaAdDailyMetric(
                metric_date=yest_s,
                campaign_id="c_and_sub",
                campaign_name="Mışıl Baby Trafik Kampanyası - Android - Abonelik",
                campaign_status="ACTIVE",
                platform="android",
                platform_source="name_fallback",
                currency="TRY",
                daily_budget_try=400.0,
                spend_try=310.00,
                impressions=4000,
                clicks=70,
                link_clicks=45,
                installs=10,
                purchases=1,
                purchase_value_try=49.99,
            ),
            MetaAdDailyMetric(
                metric_date=old_s,
                campaign_id="c_ios_old",
                campaign_name="Eski Kampanya - iOS",
                campaign_status="PAUSED",
                platform="ios",
                platform_source="name_fallback",
                currency="TRY",
                daily_budget_try=600.0,
                spend_try=1000.00,
                impressions=12000,
                clicks=200,
                link_clicks=120,
                installs=25,
                purchases=1,
                purchase_value_try=599.99,
            ),
        ])
        db.add(
            StoreSyncState(
                state_key=META_ADS_SYNC_STATE_KEY,
                snapshot_json={
                    "configured": True,
                    "connected": True,
                    "backfill_completed": True,
                    "account_id": "1112385351539155",
                    "account_name": "Levitas",
                    "currency": "TRY",
                    "campaigns_count": 3,
                    "active_campaigns_count": 2,
                    "last_synced_at": "01.12.2026 23:30 TSİ",
                },
                last_synced_at_str="01.12.2026 23:30 TSİ",
            )
        )

        # 3) Onboarding & A/B signals + Subscribers (including Group A 1-Year, Group B 1-Year, and post-purchase cancellations!)
        db.add_all([
            AppInstallSignal(device_uid="dev_a_m", event_type="onboarding_step_viewed_0", os_family="ios"),
            AppInstallSignal(device_uid="dev_a_m", event_type="onboarding_step_viewed_9", os_family="ios"),
            AppInstallSignal(device_uid="dev_a_m", event_type="ab_a_paywall_viewed", os_family="ios"),
            AppInstallSignal(device_uid="dev_a_y", event_type="onboarding_step_viewed_0", os_family="ios"),
            AppInstallSignal(device_uid="dev_a_y", event_type="onboarding_step_viewed_9", os_family="ios"),
            AppInstallSignal(device_uid="dev_a_y", event_type="ab_a_paywall_viewed", os_family="ios"),
            AppInstallSignal(device_uid="dev_b_y", event_type="onboarding_step_viewed_0", os_family="android"),
            AppInstallSignal(device_uid="dev_b_y", event_type="onboarding_step_viewed_9", os_family="android"),
            AppInstallSignal(device_uid="dev_b_y", event_type="ab_b_paywall_viewed", os_family="android"),
        ])

        db.add_all([
            # Group A Monthly — paid_active BUT auto_renew_enabled=False (post-purchase cancellation!)
            SubscriberLedger(
                subscriber_id="SUB_A_MONTHLY_1",
                device_uid="dev_a_m",
                ab_trigger_group="group_a",
                platform="ios",
                product_id="misil_monthly",
                plan_label="Aylık Esnek",
                status="paid_active",
                offer_type="intro_1m_discounted",
                started_date=today_s,
                converted_or_renewed_date=today_s,
                maturity_or_renewal_date="2027-01-01",
                auto_renew_enabled=False,
                customer_price_try=49.99,
                developer_proceeds_try=33.64,
                expected_next_price_try=149.99,
                expected_next_proceeds_try=100.93,
                country="TR",
                device_type="iPhone",
            ),
            # Group A triggered 1-Year Annual — paid_active & renewing
            SubscriberLedger(
                subscriber_id="SUB_A_ANNUAL_1",
                device_uid="dev_a_y",
                ab_trigger_group="group_a",
                platform="ios",
                product_id="misil_annual",
                plan_label="Yıllık VIP",
                status="paid_active",
                offer_type="standard_paid",
                started_date=today_s,
                converted_or_renewed_date=today_s,
                maturity_or_renewal_date="2027-12-01",
                auto_renew_enabled=True,
                customer_price_try=599.99,
                developer_proceeds_try=403.75,
                expected_next_price_try=599.99,
                expected_next_proceeds_try=403.75,
                country="TR",
                device_type="iPhone",
            ),
            # Group B triggered 1-Year Annual — cancelled after purchase!
            SubscriberLedger(
                subscriber_id="SUB_B_ANNUAL_1",
                device_uid="dev_b_y",
                ab_trigger_group="group_b",
                platform="android",
                product_id="misil",
                plan_label="Yıllık VIP",
                status="cancelled",
                offer_type="standard_paid",
                started_date=today_s,
                converted_or_renewed_date=today_s,
                maturity_or_renewal_date="2027-12-01",
                auto_renew_enabled=False,
                customer_price_try=599.99,
                developer_proceeds_try=403.75,
                expected_next_price_try=599.99,
                expected_next_proceeds_try=403.75,
                country="TR",
                device_type="Android",
            ),
        ])
        db.add(
            SubscriptionLifecycleEvent(
                event_date=today_s,
                platform="ios",
                event_type="SUB_A_MONTHLY_1:will_not_renew",
                product_id="misil_monthly",
                plan_label="Aylık Esnek",
                country="TR",
                device_type="iPhone",
                quantity=1,
            )
        )
        # Pre-experiment annual row (2026-11-10) must NOT be retroactively assigned even if ab_trigger_group or later signal is present
        db.add(
            SubscriberLedger(
                subscriber_id="SUB_LEGACY_ANNUAL_PRE_AB",
                device_uid="dev_a_y",
                ab_trigger_group="group_a",
                platform="ios",
                product_id="misil_annual",
                plan_label="Yıllık VIP",
                status="paid_active",
                offer_type="standard_paid",
                started_date="2026-11-10",
                converted_or_renewed_date="2026-11-10",
                maturity_or_renewal_date="2027-11-10",
                auto_renew_enabled=True,
                customer_price_try=599.99,
                developer_proceeds_try=403.75,
                expected_next_price_try=599.99,
                expected_next_proceeds_try=403.75,
                country="TR",
                device_type="iPhone",
            )
        )
        db.commit()

        invalidate_analytics_summary_cache(mark_reconcile=False)

        # --- Period filtering checks for Meta Ads ---
        s_all = get_resilient_analytics_summary(db, period="all", use_cache=False)
        s_today = get_resilient_analytics_summary(db, period="today", use_cache=False)
        s_yest = get_resilient_analytics_summary(db, period="yesterday", use_cache=False)
        s_7d = get_resilient_analytics_summary(db, period="7d", use_cache=False)

        assert s_all["meta_ads_live"]["source"] == "meta_api"
        assert s_all["meta_ads_live"]["spend_try"] == 1730.50
        assert s_today["meta_ads_live"]["spend_try"] == 420.50
        assert s_yest["meta_ads_live"]["spend_try"] == 310.00
        assert s_7d["meta_ads_live"]["spend_try"] == 730.50
        # Old manual Meta ($999) MUST NOT be added when live Meta API exists
        assert s_all["total_all_spend_usd"] < 500.0
        assert s_all["asa_metrics"]["spend_usd"] == 77.0

        # --- A/B 1-Year Trigger Attribution & Zero Double-Counting ---
        ab = s_all["ab_experiment"]
        # Group A has 1 Monthly + 1 post-launch Annual = 2 started (pre-AB 2026-11-10 annual NOT retroactively added!)
        assert ab["group_a"]["started_vip_count"] == 2
        assert ab["group_a"]["monthly_started_count"] == 1
        assert ab["group_a"]["annual_started_count"] == 1
        # Group A MRR: monthly has auto_renew=False (0 MRR), annual has 403.75 / 12 = 33.65 TRY
        assert abs(ab["group_a"]["projected_mrr_net_try"] - round(403.75 / 12.0, 2)) <= 0.02

        # Group B has 0 Monthly + 1 Annual = 1 started, 1 annual_started, 1 cancelled
        assert ab["group_b"]["started_vip_count"] == 1
        assert ab["group_b"]["annual_started_count"] == 1
        assert ab["group_b"]["cancelled_vip_count"] == 1

        # Annual reference card tracks A (1), B (1), and pre-AB legacy unattributed (1) = 3 total without double-counting
        assert ab["annual_anchor"]["started_vip_count"] == 3
        assert ab["annual_anchor"]["from_group_a_count"] == 1
        assert ab["annual_anchor"]["from_group_b_count"] == 1
        assert ab["annual_anchor"]["unattributed_legacy_count"] == 1
        # Total active VIP across A (2 paid_active) + B (0) + unattributed legacy annual (1) = 3 (NOT 5!)
        assert ab["total_active_vip"] == 3

        # --- Onboarding Funnel: Group A & Group B include 1-Year + Next Step Post-Purchase Cancellation ---
        onb = s_all["onboarding_step_funnel"]
        assert onb["ab_a_purchases_count"] == 2
        assert onb["ab_a_annual_purchases_count"] == 1
        assert onb["ab_b_purchases_count"] == 1
        assert onb["ab_b_annual_purchases_count"] == 1
        assert onb["total_purchases_count"] == 4  # 2 (A) + 1 (B) + 1 (legacy pre-AB annual), zero double-count!
        assert onb["cancelled_after_purchase_count"] == 2  # 1 A (auto_renew=False) + 1 B (cancelled)
        assert onb["cancelled_after_purchase_ab_a_count"] == 1
        assert onb["cancelled_after_purchase_ab_b_count"] == 1
        assert onb["retained_after_purchase_count"] == 2  # 4 total - 2 cancelled = 2 retained
        assert onb["ab_cohorts"]["group_a"]["total_purchases_count"] == 2
        assert onb["ab_cohorts"]["group_a"]["annual_purchases_count"] == 1
        assert onb["ab_cohorts"]["group_a"]["cancelled_after_purchase_count"] == 1
        assert onb["ab_cohorts"]["group_b"]["total_purchases_count"] == 1
        assert onb["ab_cohorts"]["group_b"]["annual_purchases_count"] == 1
        assert onb["ab_cohorts"]["group_b"]["cancelled_after_purchase_count"] == 1

        # --- Cockpit HTML render 200 OK + Zero Token Leak + node --check JS syntax ---
        def override_get_db():
            yield db

        app.dependency_overrides[get_db] = override_get_db
        try:
            client = TestClient(app)
            resp = client.get("/admin/analytics?pin=MISIL-REV-9842")
            assert resp.status_code == 200
            html_out = resp.text
            assert "metaCampaignsTableWrap" in html_out
            assert "onbPostPurchaseCancelRow" in html_out
            assert "Satın Alma Sonrası İptal" in html_out
            assert "1 Yıllık" in html_out
            assert SECRET_TEST_TOKEN not in html_out
            assert "access_token=" not in html_out

            # Verify CSV includes IPTAL row
            csv_resp = client.get("/api/v1/analytics/export-onboarding.csv?pin=MISIL-REV-9842")
            assert csv_resp.status_code == 200
            assert "IPTAL" in csv_resp.text

            # Verify embedded <script> syntax via node --check
            scripts = re.findall(r"<script(?:\s[^>]*)?>([\s\S]*?)</script>", html_out, flags=re.IGNORECASE)
            assert len(scripts) >= 1
            for idx, sc in enumerate(scripts):
                if not sc.strip():
                    continue
                with tempfile.NamedTemporaryFile("w", suffix=f"_cockpit_{idx}.js", encoding="utf-8", delete=False) as tf:
                    tf.write(sc)
                    tmp_path = tf.name
                try:
                    chk = subprocess.run(["node", "--check", tmp_path], capture_output=True, text=True, timeout=10)
                    assert chk.returncode == 0, f"JS SyntaxError in cockpit script #{idx}: {chk.stderr}"
                finally:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
        finally:
            app.dependency_overrides.clear()
    finally:
        db.close()


def test_meta_unknown_platform_campaigns_excluded_across_all_periods():
    """
    Platformsuz ('unknown') kampanya satırları (ör. ilgisiz trafik veya IG boost kayıtları)
    DB'den silinmeden tüm dönemlerde (all / 7d / yesterday / today) Meta gideri, ROAS,
    Gelir-Gider kartı, kampanya tablosu ve Tab 8 günlük grafiklerinden hariç tutulmalıdır.
    """
    _, SessionCls = _make_memory_session()
    db = SessionCls()
    tz_tr = timezone(timedelta(hours=3))
    today_s = datetime.now(tz_tr).strftime("%Y-%m-%d")
    yest_s = (datetime.now(tz_tr) - timedelta(days=1)).strftime("%Y-%m-%d")
    old_s = (datetime.now(tz_tr) - timedelta(days=20)).strftime("%Y-%m-%d")

    try:
        db.add_all([
            MetaAdDailyMetric(
                metric_date=today_s,
                campaign_id="c_app_ios_today",
                campaign_name="Mışıl Baby - iOS",
                campaign_status="ACTIVE",
                platform="ios",
                spend_try=200.00,
                impressions=2000,
                clicks=40,
                installs=10,
            ),
            MetaAdDailyMetric(
                metric_date=today_s,
                campaign_id="c_unk_today",
                campaign_name="Yeni Trafik Kampanyası",
                campaign_status="ACTIVE",
                platform="unknown",
                spend_try=500.00,
                impressions=8000,
                clicks=300,
                installs=0,
            ),
            MetaAdDailyMetric(
                metric_date=yest_s,
                campaign_id="c_app_and_yest",
                campaign_name="Mışıl Baby - Android",
                campaign_status="ACTIVE",
                platform="android",
                spend_try=150.00,
                impressions=1500,
                clicks=30,
                installs=8,
            ),
            MetaAdDailyMetric(
                metric_date=yest_s,
                campaign_id="c_unk_yest",
                campaign_name="Instagram gönderisi: boost",
                campaign_status="PAUSED",
                platform="unknown",
                spend_try=300.00,
                impressions=5000,
                clicks=200,
                installs=0,
            ),
            MetaAdDailyMetric(
                metric_date=old_s,
                campaign_id="c_unk_old",
                campaign_name="Eski Trafik",
                campaign_status="PAUSED",
                platform="unknown",
                spend_try=1000.00,
                impressions=10000,
                clicks=400,
                installs=0,
            ),
        ])
        db.add(
            StoreSyncState(
                state_key=META_ADS_SYNC_STATE_KEY,
                snapshot_json={
                    "configured": True,
                    "connected": True,
                    "backfill_completed": True,
                    "account_id": "1112385351539155",
                    "account_name": "Levitas",
                    "currency": "TRY",
                    "campaigns_meta": [
                        {"campaign_id": "c_app_ios_today", "campaign_name": "Mışıl Baby - iOS", "campaign_status": "ACTIVE", "platform": "ios", "daily_budget_try": 500.0},
                        {"campaign_id": "c_app_and_yest", "campaign_name": "Mışıl Baby - Android", "campaign_status": "ACTIVE", "platform": "android", "daily_budget_try": 300.0},
                        {"campaign_id": "c_unk_today", "campaign_name": "Yeni Trafik Kampanyası", "campaign_status": "ACTIVE", "platform": "unknown", "daily_budget_try": 400.0},
                    ],
                },
            )
        )
        db.commit()

        invalidate_analytics_summary_cache(mark_reconcile=False)

        expected_by_period = {
            "all": (350.00, 1800.00),
            "7d": (350.00, 800.00),
            "yesterday": (150.00, 300.00),
            "today": (200.00, 500.00),
        }
        for per_k, (exp_sp, exp_excl) in expected_by_period.items():
            res = get_resilient_analytics_summary(db, period=per_k, use_cache=False)
            assert res["meta_ads_live"]["spend_try"] == exp_sp
            assert res["meta_ads_live"]["excluded_non_app_spend_try"] == exp_excl
            assert res["income_expense_summary"]["total_ad_spend_try"] == exp_sp
            assert res["cross_tab_reconciliation_audit"]["checks"]["C7_income_expense_net_parity"]["passed"] is True
            camp_ids = {c["campaign_id"] for c in res["meta_ads_live"]["campaigns"]}
            assert "c_unk_today" not in camp_ids
            assert "c_unk_yest" not in camp_ids
            assert "c_unk_old" not in camp_ids

        res_all = get_resilient_analytics_summary(db, period="all", use_cache=False)
        ios_sp = res_all["financial_ledger_by_platform"]["ios"]["meta_spend_try"]
        and_sp = res_all["financial_ledger_by_platform"]["android"]["meta_spend_try"]
        assert ios_sp == 200.00
        assert and_sp == 150.00
        assert res_all["financial_ledger_by_platform"]["all"]["meta_spend_try"] == round(ios_sp + and_sp, 2)
        daily_all_sum = round(sum(d["ad_spend_try"] for d in res_all["analytics_reports"]["daily_by_platform"]["all"]), 2)
        assert daily_all_sum == 350.00
        roas_plats = [r["platform"] for r in res_all["analytics_reports"]["platform_roas_by_platform"]["all"]]
        assert roas_plats == ["ios", "android"]
        assert res_all["meta_ads_live"]["campaigns_count"] == 2
        assert res_all["meta_ads_live"]["active_campaigns_count"] == 2
        # DB satırlarının hiçbiri silinmemiş olmalıdır
        assert db.query(MetaAdDailyMetric).count() == 5
    finally:
        db.close()
