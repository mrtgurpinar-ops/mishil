import base64
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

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
    ):
        monkeypatch.delenv(var, raising=False)


def test_google_play_sa_loads_from_raw_json_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))
    raw = json.dumps(FAKE_GP_SA).replace("\\n", "\\\\n")
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", raw)

    sa = ssp._load_google_play_sa_dict()
    assert sa["client_email"] == FAKE_GP_SA["client_email"]
    assert "\nTEST_GP_KEY\n" in sa["private_key"]


def test_google_play_sa_loads_from_base64_envs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))
    b64_payload = base64.b64encode(json.dumps(FAKE_GP_SA).encode("utf-8")).decode("ascii")

    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", b64_payload)
    sa_from_json_env = ssp._load_google_play_sa_dict()
    assert sa_from_json_env["client_email"] == FAKE_GP_SA["client_email"]

    monkeypatch.delenv("GOOGLE_PLAY_SERVICE_ACCOUNT_JSON", raising=False)
    monkeypatch.setenv("GOOGLE_PLAY_SERVICE_ACCOUNT_B64", b64_payload)
    sa_from_b64_env = ssp._load_google_play_sa_dict()
    assert sa_from_b64_env["client_email"] == FAKE_GP_SA["client_email"]


def test_apple_asc_loads_from_escaped_pem_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))
    escaped_pem = "-----BEGIN PRIVATE KEY-----\\nTEST_APPLE_KEY\\n-----END PRIVATE KEY-----\\n"
    monkeypatch.setenv("ASC_PRIVATE_KEY", escaped_pem)
    monkeypatch.setenv("ASC_KEY_ID", "TESTKEY123")
    monkeypatch.setenv("ASC_ISSUER_ID", "11111111-2222-3333-4444-555555555555")

    key_id, issuer_id, priv_key = ssp._load_apple_asc_credentials()
    assert key_id == "TESTKEY123"
    assert issuer_id == "11111111-2222-3333-4444-555555555555"
    assert priv_key == "-----BEGIN PRIVATE KEY-----\nTEST_APPLE_KEY\n-----END PRIVATE KEY-----\n"


def test_apple_asc_loads_from_base64_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_store_envs(monkeypatch)
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(tmp_path))
    pem = "-----BEGIN PRIVATE KEY-----\nB64_APPLE_KEY\n-----END PRIVATE KEY-----\n"
    monkeypatch.setenv("ASC_PRIVATE_KEY_B64", base64.b64encode(pem.encode("utf-8")).decode("ascii"))
    monkeypatch.setenv("ASC_KEY_ID", "B64KEY99")

    key_id, issuer_id, priv_key = ssp._load_apple_asc_credentials()
    assert key_id == "B64KEY99"
    assert issuer_id == ssp.DEFAULT_ASC_ISSUER_ID
    assert priv_key == pem


def test_missing_store_credentials_raise_clear_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _clear_store_envs(monkeypatch)
    empty_root = tmp_path / "isolated_app"
    empty_root.mkdir()
    monkeypatch.setattr(ssp, "PROJECT_ROOT", str(empty_root))

    with pytest.raises(FileNotFoundError, match="GOOGLE_PLAY_SERVICE_ACCOUNT_JSON"):
        ssp._load_google_play_sa_dict()

    with pytest.raises(FileNotFoundError, match="ASC_PRIVATE_KEY"):
        ssp._load_apple_asc_credentials()
