import base64
import io
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.api.v1.endpoints import analytics  # noqa: E402
from scripts import sync_ppp_store_pricing as ssp  # noqa: E402


FAKE_GP_SA = {
    "type": "service_account",
    "project_id": "test-project",
    "private_key": "-----BEGIN PRIVATE KEY-----\nTEST_GP_KEY\n-----END PRIVATE KEY-----\n",
    "client_email": "play-bot@test-project.iam.gserviceaccount.com",
}


def _clear_store_envs(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "GOOGLE_PLAY_SERVICE_ACCOUNT_JSON",
        "GOOGLE_PLAY_SERVICE_ACCOUNT_B64",
        "ASC_PRIVATE_KEY",
        "APPLE_ASC_PRIVATE_KEY",
        "ASC_PRIVATE_KEY_B64",
        "APPLE_ASC_PRIVATE_KEY_B64",
        "ASC_PRIVATE_KEY_PATH",
        "ASC_KEY_ID",
        "APPLE_ASC_KEY_ID",
        "ASC_ISSUER_ID",
        "APPLE_ASC_ISSUER_ID",
        "APPLE_MONTHLY_TRIAL_SUB_ID",
    ):
        monkeypatch.delenv(var, raising=False)


def test_google_play_sa_loads_from_raw_json_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))
    raw = json.dumps(FAKE_GP_SA)
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", raw)

    sa = ssp._load_google_play_sa_dict()
    assert sa["client_email"] == FAKE_GP_SA["client_email"]
    assert "\nTEST_GP_KEY\n" in sa["private_key"]


def test_google_play_sa_long_base64_skips_isfile_and_handles_quotes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))

    def _fail_if_long_isfile(path_val: str) -> bool:
        if len(str(path_val)) > 260:
            raise AssertionError("os.path.isfile uzun env değerinde çağrılmamalıydı!")
        return False

    monkeypatch.setattr(ssp.os.path, "isfile", _fail_if_long_isfile)

    large_sa = {**FAKE_GP_SA, "padding": "X" * 2400}
    b64_payload = base64.b64encode(json.dumps(large_sa).encode("utf-8")).decode("ascii")
    assert len(b64_payload) > 3200

    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", f'  "{b64_payload}"  ')
    sa_from_json_env = ssp._load_google_play_sa_dict()
    assert sa_from_json_env["client_email"] == FAKE_GP_SA["client_email"]

    monkeypatch.delenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", raising=False)
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_B64", f"'{b64_payload}'")
    sa_from_b64_env = ssp._load_google_play_sa_dict()
    assert sa_from_b64_env["client_email"] == FAKE_GP_SA["client_email"]


def test_apple_asc_loads_from_quoted_double_escaped_pem_and_ignores_blank_ids(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))
    double_escaped_pem = '"-----BEGIN PRIVATE KEY-----\\\\nTEST_APPLE_KEY\\\\n-----END PRIVATE KEY-----\\\\n"'
    monkeypatch.setenv("ASC_PRIVATE_KEY", double_escaped_pem)
    monkeypatch.setenv("ASC_KEY_ID", "   ")
    monkeypatch.setenv("ASC_ISSUER_ID", " \t ")

    key_id, issuer_id, priv_key = ssp._load_apple_asc_credentials()
    assert key_id == "8YHMP6BH2H"
    assert issuer_id == ssp.DEFAULT_ASC_ISSUER_ID
    assert priv_key == "-----BEGIN PRIVATE KEY-----\nTEST_APPLE_KEY\n-----END PRIVATE KEY-----\n"


def test_apple_asc_loads_from_base64_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))
    pem = "-----BEGIN PRIVATE KEY-----\nB64_APPLE_KEY\n-----END PRIVATE KEY-----\n"
    monkeypatch.setenv("ASC_PRIVATE_KEY_B64", base64.b64encode(pem.encode("utf-8")).decode("ascii"))
    monkeypatch.setenv("ASC_KEY_ID", " B64KEY99 ")
    monkeypatch.setenv("ASC_ISSUER_ID", " 11111111-2222-3333-4444-555555555555 ")

    key_id, issuer_id, priv_key = ssp._load_apple_asc_credentials()
    assert key_id == "B64KEY99"
    assert issuer_id == "11111111-2222-3333-4444-555555555555"
    assert priv_key == pem


def test_invalid_env_formats_raise_sanitized_errors_without_leaking_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))

    bad_b64 = "!!!SECRET_LEAK_GUARD_NOT_B64!!!"
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", bad_b64)
    with pytest.raises(ValueError, match="geçersiz base64") as exc_b64:
        ssp._load_google_play_sa_dict()
    assert "SECRET_LEAK_GUARD" not in str(exc_b64.value)

    non_dict = base64.b64encode(b'["SECRET_LIST_TOKEN"]').decode("ascii")
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", non_dict)
    with pytest.raises(ValueError, match="nesne \\(dict\\)") as exc_dict:
        ssp._load_google_play_sa_dict()
    assert "SECRET_LIST_TOKEN" not in str(exc_dict.value)

    monkeypatch.setenv("ASC_PRIVATE_KEY", bad_b64)
    with pytest.raises(ValueError, match="geçersiz base64") as exc_ap:
        ssp._load_apple_asc_credentials()
    assert "SECRET_LEAK_GUARD" not in str(exc_ap.value)


def test_missing_store_credentials_raise_clear_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_store_envs(monkeypatch)
    empty_root = tmp_path / "isolated_app"
    empty_root.mkdir()
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(empty_root))

    with pytest.raises(FileNotFoundError, match="GOOGLE_PLAY_SERVICE_ACCOUNT_JSON"):
        ssp._load_google_play_sa_dict()

    with pytest.raises(FileNotFoundError, match="ASC_PRIVATE_KEY"):
        ssp._load_apple_asc_credentials()


def test_token_generators_sign_expected_jwt_claims_and_algorithms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))

    captured_jwt_calls: list[dict] = []

    def _fake_encode(payload, key, algorithm=None, headers=None):
        captured_jwt_calls.append({"payload": payload, "key": key, "algorithm": algorithm, "headers": headers})
        return "signed.jwt.token"

    monkeypatch.setattr(ssp.jwt, "encode", _fake_encode)
    monkeypatch.setenv("ASC_PRIVATE_KEY", "-----BEGIN PRIVATE KEY-----\nMOCK_EC\n-----END PRIVATE KEY-----\n")
    monkeypatch.setenv("ASC_KEY_ID", "MOCKKID01")
    monkeypatch.setenv("ASC_ISSUER_ID", "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")

    ap_tok = ssp.get_apple_token()
    assert ap_tok == "signed.jwt.token"
    assert captured_jwt_calls[-1]["algorithm"] == "ES256"
    assert captured_jwt_calls[-1]["headers"] == {"kid": "MOCKKID01", "typ": "JWT"}
    assert captured_jwt_calls[-1]["payload"]["aud"] == "appstoreconnect-v1"
    assert captured_jwt_calls[-1]["payload"]["iss"] == "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"

    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", json.dumps(FAKE_GP_SA))

    class _FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    def _fake_urlopen(req, timeout=10):
        assert req.full_url == "https://oauth2.googleapis.com/token"
        assert b"assertion=signed.jwt.token" in req.data
        return _FakeResp(b'{"access_token": "gp_oauth_access_123"}')

    monkeypatch.setattr(ssp.urllib.request, "urlopen", _fake_urlopen)
    gp_tok = ssp.get_google_play_token()
    assert gp_tok == "gp_oauth_access_123"
    assert captured_jwt_calls[-1]["algorithm"] == "RS256"
    assert captured_jwt_calls[-1]["payload"]["iss"] == FAKE_GP_SA["client_email"]
    assert "androidpublisher" in captured_jwt_calls[-1]["payload"]["scope"]


def test_dynamic_apple_trial_sku_single_and_dual_modes_and_analytics_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "get_apple_token", lambda: "mock_ap_token")
    monkeypatch.setattr(ssp, "fetch_current_apple_intro_offers", lambda hdrs, extra_sub_id=None: {ssp.APPLE_MONTHLY_SUB_ID: [], extra_sub_id: []} if extra_sub_id else {ssp.APPLE_MONTHLY_SUB_ID: []})

    # 1. Tek SKU fallback
    monkeypatch.setenv("APPLE_MONTHLY_TRIAL_SUB_ID", "")
    assert ssp.resolve_apple_monthly_trial_sub_id() == ""
    single_res = ssp.switch_store_intro_campaign_mode(target_mode="ab_split_50_50", platform="ios", apply_changes=False)
    assert single_res["ios"]["dual_sku_configured"] is False
    assert single_res["ios"]["effective_mode"] == "group_a"
    assert single_res["ios"]["offer_mode"] == "PAY_UP_FRONT_SINGLE_SKU_FALLBACK"

    # 2. Çift SKU aktif
    monkeypatch.setenv("APPLE_MONTHLY_TRIAL_SUB_ID", " 6809999999 ")
    assert ssp.resolve_apple_monthly_trial_sub_id() == "6809999999"
    dual_res = ssp.switch_store_intro_campaign_mode(target_mode="ab_split_50_50", platform="ios", apply_changes=False)
    assert dual_res["ios"]["dual_sku_configured"] is True
    assert dual_res["ios"]["effective_mode"] == "ab_split_50_50"
    assert dual_res["ios"]["offer_mode"] == "PAY_UP_FRONT+FREE_TRIAL_DUAL_SKU"

    # 3. analytics.py PYTEST_CURRENT_TEST dalı dinamik SKU & şema paritesi
    ep_single = analytics._execute_ab_campaign_mode_switch("ab_split_50_50", "ios", True)
    # Not: env yukarıda "6809999999" setli
    assert ep_single["ios"]["dual_sku_configured"] is True
    assert ep_single["ios"]["effective_mode"] == "ab_split_50_50"
    assert ep_single["ios"]["retired_count"] == 0
    assert ep_single["ios"]["applied_count"] == 0
    assert ep_single["ios"]["opposing_offers_found"] == 0

    monkeypatch.setenv("APPLE_MONTHLY_TRIAL_SUB_ID", "")
    ep_fallback = analytics._execute_ab_campaign_mode_switch("ab_split_50_50", "ios", True)
    assert ep_fallback["ios"]["dual_sku_configured"] is False
    assert ep_fallback["ios"]["effective_mode"] == "group_a"
