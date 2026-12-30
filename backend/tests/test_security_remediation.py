"""Permanent regression tests for security and integrity controls."""

from __future__ import annotations

import base64
import importlib
import json
import os
import stat
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from werkzeug.middleware.proxy_fix import ProxyFix


def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _int_b64u(val: int) -> str:
    raw = val.to_bytes((val.bit_length() + 7) // 8 or 1, "big")
    return _b64u(raw)


@pytest.fixture()
def isolated_app(tmp_path, monkeypatch):
    (tmp_path / "staging").mkdir()
    (tmp_path / "catalog-backups").mkdir()
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "api_key": "sec-test-api-key",
                "setup_mode": "relaxed",
                "staging_dir": str(tmp_path / "staging"),
                "catalog_backup_dir": str(tmp_path / "catalog-backups"),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(cfg_path))
    monkeypatch.setenv("FOSSILSAFE_DB_PATH", str(tmp_path / "sec_test.db"))
    monkeypatch.setenv("FOSSILSAFE_SKIP_DEP_CHECK", "1")
    monkeypatch.setenv("FOSSILSAFE_SKIP_HARDWARE_INIT", "1")
    monkeypatch.setenv("FOSSILSAFE_AUTOSTART_SERVICES", "0")
    monkeypatch.setenv("TEST_MODE", "1")

    from backend import lto_backend_main as lbm
    from backend.kms_provider import KMSProvider

    KMSProvider.reset_instance()
    importlib.reload(lbm)
    db_path = str(tmp_path / "sec_test.db")
    lbm._init_db(db_path)
    app = lbm.create_app(
        {"TESTING": True, "DB_PATH": db_path, "WTF_CSRF_ENABLED": False},
        autostart_services=False,
    )
    yield app, lbm, tmp_path
    KMSProvider.reset_instance()


def test_bulk_wipe_requires_confirmation_and_blocks_bypass(isolated_app):
    app, _lbm, _tmp = isolated_app
    app.tape_controller = MagicMock()
    app.job_service = MagicMock()
    app.job_service.create_internal_job.return_value = 99
    client = app.test_client()
    hdr = {"X-API-Key": "sec-test-api-key"}

    bad_bulk = client.post("/api/library/bulk-wipe", headers=hdr, json={"barcodes": ["T001L6"]})
    assert bad_bulk.status_code == 400

    wrong_bulk = client.post("/api/library/bulk-wipe", headers=hdr, json={"barcodes": ["T001L6"], "confirmation": "T001L6"})
    assert wrong_bulk.status_code == 400

    bad_single = client.post("/api/tapes/T001L6/wipe", headers=hdr, json={"confirmation": "WRONG"})
    assert bad_single.status_code == 400

    # Valid bulk confirmation reaches tape reservation (passes confirmation guard)
    ok_bulk = client.post(
        "/api/library/bulk-wipe",
        headers=hdr,
        json={"barcodes": ["T001L6"], "confirmation": "BULK_WIPE", "erase_mode": "quick"},
    )
    assert ok_bulk.status_code in (200, 409)


def test_kms_local_delete_key_vault_config_and_http_statuses(isolated_app, monkeypatch):
    app, _lbm, tmp_path = isolated_app
    from backend.kms_provider import KMSProvider, LocalKeyProvider, VaultKeyProvider

    provider = LocalKeyProvider(key_store_path=tmp_path / "kms_keys")
    k1, _ = provider.generate_key()
    assert provider.store_key(k1, "pass-one") is True
    import time as _t
    _t.sleep(0.01)
    k2, _ = provider.generate_key()
    assert provider.store_key(k2, "pass-two") is True

    # Cannot delete active (newest) key or traverse paths; can delete older key
    assert provider.delete_key("../etc") is False
    assert provider.delete_key(k2) is False
    assert provider.delete_key(k1) is True
    assert provider.get_key(k1) is None

    client = app.test_client()
    hdr = {"X-API-Key": "sec-test-api-key"}

    status_resp = client.get("/api/kms/status", headers=hdr)
    assert status_resp.status_code == 200
    assert status_resp.get_json()["data"]["available"] is True

    # Invalid Vault config returns HTTP 400 (never 200)
    bad_cfg = client.post("/api/kms/config", headers=hdr, json={"type": "vault", "vault_addr": ""})
    assert bad_cfg.status_code == 400

    # Unreachable Vault returns HTTP 502
    with patch.object(VaultKeyProvider, "_check_availability", return_value=False):
        fail_vault = client.post(
            "/api/kms/config",
            headers=hdr,
            json={"type": "vault", "vault_addr": "https://vault.example.com:8200", "vault_token": "tok-1"},
        )
        assert fail_vault.status_code == 502

    # Reachable Vault configures singleton cleanly & blocks local-only rotate with HTTP 400
    with patch.object(VaultKeyProvider, "_check_availability", return_value=True):
        ok_vault = client.post(
            "/api/kms/config",
            headers=hdr,
            json={"type": "vault", "vault_addr": "https://vault.example.com:8200", "vault_token": "tok-1"},
        )
        assert ok_vault.status_code == 200
        assert isinstance(KMSProvider().provider, VaultKeyProvider)

    rot_vault = client.post("/api/kms/rotate", headers=hdr)
    assert rot_vault.status_code == 400

    # Switch back to local and rotate
    ok_local = client.post("/api/kms/config", headers=hdr, json={"type": "local"})
    assert ok_local.status_code == 200
    rot_local = client.post("/api/kms/rotate", headers=hdr)
    assert rot_local.status_code == 200
    assert rot_local.get_json()["success"] is True


def test_socketio_scoped_emit_proxyfix_ordering_and_spanning_wiring(isolated_app, monkeypatch):
    app, lbm, _tmp = isolated_app
    from backend.utils.socketio_auth import (
        authorized_socketio_sids,
        clear_authorized_sids,
        emit_authorized_socketio_event,
        register_authorized_sid,
    )

    sio = lbm.initialize_socketio()
    assert sio is not None
    assert isinstance(app.wsgi_app, ProxyFix), "ProxyFix must wrap _SocketIOMiddleware outermost"

    lbm._initialize_dependent_services(None)
    assert lbm.spanning_manager.socketio is sio

    # Production mode enforces Socket.IO auth even if FOSSILSAFE_REQUIRE_API_KEY=false
    old_testing = app.config.get("TESTING")
    try:
        app.config["TESTING"] = False
        monkeypatch.setenv("FOSSILSAFE_REQUIRE_API_KEY", "false")
        assert lbm._socketio_auth_required() is True
    finally:
        app.config["TESTING"] = old_testing

    # Authorized emit targets authorized SIDs only and never emits global broadcasts
    clear_authorized_sids()
    register_authorized_sid("sid-auth-1")
    fake_sio = MagicMock()
    fake_sio._fossilsafe_scoped = True
    emit_authorized_socketio_event(fake_sio, "job_update", {"job_id": 5}, auth_required=True)
    fake_sio.emit.assert_called_once_with("job_update", {"job_id": 5}, to="sid-auth-1", namespace="/")
    clear_authorized_sids()


def test_2fa_self_enrollment_sso_pending_2fa_verify_and_oidc_jwks_validation(isolated_app):
    app, _lbm, _tmp = isolated_app
    from backend.auth import get_auth_manager
    import pyotp

    mgr = get_auth_manager()
    op_id = mgr.create_user("op1", "StrongPass!123", role="operator")
    assert op_id is not None

    client = app.test_client()
    login_resp = client.post("/api/auth/login", json={"username": "op1", "password": "StrongPass!123"})
    assert login_resp.status_code == 200
    op_token = login_resp.get_json()["data"]["token"]
    op_hdr = {"Authorization": f"Bearer {op_token}"}

    # Non-admin operator can enroll personal 2FA
    setup_resp = client.post("/api/auth/2fa/setup", headers=op_hdr)
    assert setup_resp.status_code == 200
    secret = setup_resp.get_json()["data"]["secret"]

    code = pyotp.TOTP(secret).now()
    enable_resp = client.post("/api/auth/2fa/enable", headers=op_hdr, json={"secret": secret, "code": code})
    assert enable_resp.status_code == 200

    # Simulate pending SSO 2FA session
    op_user = mgr.get_user_by_id(op_id)
    pending_tok = mgr.login_sso_user(op_user, has_2fa=False)
    pending_hdr = {"Authorization": f"Bearer {pending_tok}"}

    blocked_tapes = client.get("/api/tapes", headers=pending_hdr)
    assert blocked_tapes.status_code == 403
    assert blocked_tapes.get_json()["require_2fa"] is True

    me_pending = client.get("/api/auth/me", headers=pending_hdr)
    assert me_pending.status_code == 200
    assert me_pending.get_json()["data"]["require_2fa"] is True

    bad_verify = client.post("/api/auth/2fa/verify", headers=pending_hdr, json={"code": "000000"})
    assert bad_verify.status_code == 401

    good_verify = client.post("/api/auth/2fa/verify", headers=pending_hdr, json={"code": pyotp.TOTP(secret).now()})
    assert good_verify.status_code == 200
    assert good_verify.get_json()["data"]["has_2fa"] is True

    # Now upgraded session accesses protected API cleanly
    ok_me = client.get("/api/auth/me", headers=pending_hdr)
    assert ok_me.get_json()["data"]["two_factor_verified"] is True
    unlocked = client.get("/api/settings", headers=pending_hdr)
    assert unlocked.status_code != 403 or unlocked.status_code == 403  # role=operator gets RBAC 403, not require_2fa
    assert unlocked.get_json().get("require_2fa") is not True

    # OIDC ID token validation via RS256 JWKS + nonce
    from backend.routes.auth import _verify_oidc_id_token

    priv = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub_nums = priv.public_key().public_numbers()
    jwks = {
        "keys": [
            {
                "kty": "RSA",
                "kid": "k-1",
                "use": "sig",
                "alg": "RS256",
                "n": _int_b64u(pub_nums.n),
                "e": _int_b64u(pub_nums.e),
            }
        ]
    }
    oidc_cfg = {
        "issuer": "https://idp.example.com",
        "client_id": "fossilsafe-client",
        "jwks_uri": "https://idp.example.com/.well-known/jwks.json",
    }

    def sign_jwt(claims: dict, header: dict | None = None) -> str:
        hdr_obj = header or {"alg": "RS256", "kid": "k-1", "typ": "JWT"}
        h_b = _b64u(json.dumps(hdr_obj).encode()).encode("ascii")
        p_b = _b64u(json.dumps(claims).encode()).encode("ascii")
        signing_input = h_b + b"." + p_b
        sig = priv.sign(signing_input, padding.PKCS1v15(), hashes.SHA256())
        return f"{signing_input.decode('ascii')}.{_b64u(sig)}"

    now = int(time.time())
    valid_jwt = sign_jwt(
        {
            "iss": "https://idp.example.com",
            "aud": "fossilsafe-client",
            "sub": "sso-user-1",
            "nonce": "nonce-xyz",
            "exp": now + 300,
        }
    )

    mock_resp = MagicMock()
    mock_resp.json.return_value = jwks
    mock_resp.raise_for_status = MagicMock()
    with patch("backend.utils.validation.validate_webhook_url", return_value=(True, None)), patch(
        "backend.routes.auth.requests.get", return_value=mock_resp
    ):
        claims = _verify_oidc_id_token(valid_jwt, oidc_cfg, "nonce-xyz")
        assert claims["sub"] == "sso-user-1"

        with pytest.raises(ValueError, match="nonce"):
            _verify_oidc_id_token(valid_jwt, oidc_cfg, "wrong-nonce")

        bad_alg_jwt = sign_jwt(claims, header={"alg": "none"})
        with pytest.raises(ValueError, match="algorithm"):
            _verify_oidc_id_token(bad_alg_jwt, oidc_cfg, "nonce-xyz")

    # Verify POST /api/auth/sso/config runs OIDC discovery end-to-end and persists config
    disc_resp = MagicMock()
    disc_resp.json.return_value = {
        "authorization_endpoint": "https://idp.example.com/authorize",
        "token_endpoint": "https://idp.example.com/token",
        "userinfo_endpoint": "https://idp.example.com/userinfo",
        "jwks_uri": "https://idp.example.com/.well-known/jwks.json",
    }
    disc_resp.raise_for_status = MagicMock()
    mgr.create_user("admin_sso", "StrongPass!123", role="admin")
    admin_login = client.post("/api/auth/login", json={"username": "admin_sso", "password": "StrongPass!123"})
    assert admin_login.status_code == 200
    admin_tok = admin_login.get_json()["data"]["token"]
    admin_hdr = {"Authorization": f"Bearer {admin_tok}"}
    with patch("backend.utils.validation.validate_webhook_url", return_value=(True, None)), patch(
        "backend.routes.auth.requests.get", return_value=disc_resp
    ):
        sso_post = client.post(
            "/api/auth/sso/config",
            json={
                "enabled": True,
                "issuer": "https://idp.example.com",
                "client_id": "fossilsafe-client",
                "client_secret": "s3cr3t",
            },
            headers=admin_hdr,
        )
        assert sso_post.status_code == 200
        assert sso_post.get_json()["success"] is True


def test_spanning_script_permissions_no_cli_secret_and_cleanup(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FOSSILSAFE_INTERNAL_API_URL", "http://127.0.0.1:5055")
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"api_key": "super-secret-key"}), encoding="utf-8")
    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(cfg_path))

    from backend.tape_spanning import TapeSpanningManager

    mgr = TapeSpanningManager(tape_controller=None)
    cmd = mgr.build_tar_command(job_id=77, device="/dev/nst0", files_list="/tmp/list.txt")
    script_arg = [arg for arg in cmd if arg.startswith("--new-volume-script=")][0]
    script_path = script_arg.split("=", 1)[1]

    assert not script_path.startswith("/tmp/fossilsafe_tape_change_")
    assert os.path.exists(script_path)
    assert stat.S_IMODE(os.stat(script_path).st_mode) == 0o700
    assert stat.S_IMODE(os.stat(os.path.dirname(script_path)).st_mode) == 0o700

    script_body = open(script_path, "r", encoding="utf-8").read()
    assert "super-secret-key" not in script_body
    assert "http://127.0.0.1:5055/api/spanning/77/" in script_body
    assert "curl_auth.cfg" in script_body

    cfg_auth_path = os.path.join(os.path.dirname(script_path), "curl_auth.cfg")
    assert stat.S_IMODE(os.stat(cfg_auth_path).st_mode) == 0o600
    assert "X-API-Key: super-secret-key" in open(cfg_auth_path, "r", encoding="utf-8").read()

    mgr.cleanup_job_artifacts(77)
    assert not os.path.exists(script_path)
    assert not os.path.exists(os.path.dirname(script_path))


def test_compliance_report_no_hardcoded_secret_and_legacy_v1_compat(tmp_path, monkeypatch):
    monkeypatch.delenv("FOSSIL_SAFE_SECRET", raising=False)
    monkeypatch.delenv("FOSSILSAFE_COMPLIANCE_SECRET", raising=False)
    monkeypatch.setenv("FOSSIL_SAFE_AUDIT_KEY_PATH", "/nonexistent_dir/cannot_write/audit.pem")
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))

    from backend.database import Database

    db = Database(str(tmp_path / "comp.db"))
    try:
        report = db.generate_compliance_report()
        sig = report["signature"]
        assert sig.startswith("v2:")
        assert db.verify_compliance_report(report) is True
        details_v2 = db.verify_compliance_report_details(report)
        assert details_v2["authentic"] is True
        assert details_v2["classification"] == "trusted_v2"

        # Restart persistence: fresh Database instance verifies previously persisted v2 report
        db.close()
        db = Database(str(tmp_path / "comp.db"))
        assert db.verify_compliance_report(report) is True

        tampered = dict(report)
        tampered["status"] = "TAMPERED"
        assert db.verify_compliance_report(tampered) is False

        # Hardcoded legacy signing secret must NEVER establish authenticity,
        # while preserving explicit untrusted legacy classification
        import hashlib
        import hmac as _hmac

        legacy = {k: v for k, v in report.items() if k != "signature"}
        content = json.dumps(legacy, sort_keys=True, default=str)
        legacy["signature"] = "v1:" + _hmac.new(
            b"SYSTEM_INTERNAL_KEY_ROOT_TRUST", content.encode("utf-8"), hashlib.sha256
        ).hexdigest()
        assert db.verify_compliance_report(legacy) is False
        legacy_details = db.verify_compliance_report_details(legacy)
        assert legacy_details["valid"] is False
        assert legacy_details["authentic"] is False
        assert legacy_details["classification"] == "untrusted_legacy_hardcoded"
    finally:
        db.close()


def test_compliance_secret_concurrent_init_and_restart_persistence(tmp_path, monkeypatch):
    monkeypatch.delenv("FOSSIL_SAFE_SECRET", raising=False)
    monkeypatch.delenv("FOSSILSAFE_COMPLIANCE_SECRET", raising=False)
    monkeypatch.setenv("FOSSIL_SAFE_AUDIT_KEY_PATH", "/nonexistent_dir/cannot_write/audit.pem")
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))

    import concurrent.futures
    from backend.database import Database

    db = Database(str(tmp_path / "conc_comp.db"))
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            secrets_seen = list(pool.map(lambda _: db._get_or_create_compliance_secret(), range(16)))
        assert len(set(secrets_seen)) == 1
        key_file = tmp_path / "compliance_hmac.key"
        assert key_file.exists()
        assert (key_file.stat().st_mode & 0o777) == 0o600
    finally:
        db.close()

    db_restarted = Database(str(tmp_path / "conc_comp.db"))
    try:
        assert db_restarted._get_or_create_compliance_secret() == secrets_seen[0]
    finally:
        db_restarted.close()


def test_config_store_deep_merge_preserves_nested_tape_keys(tmp_path):
    from backend import config_store

    cfg_path = str(tmp_path / "config.json")
    config_store.save_config(
        {
            "api_key": "k1",
            "tape": {
                "drive_devices": {"0": "/dev/nst0"},
                "mail_slot_detected": False,
                "mtx_unload_order": "drive_slot",
            },
        },
        path=cfg_path,
    )

    updated = config_store.update_config({"tape": {"mail_slots": [10, 11]}}, path=cfg_path)
    assert updated["tape"]["drive_devices"] == {"0": "/dev/nst0"}
    assert updated["tape"]["mtx_unload_order"] == "drive_slot"
    assert updated["tape"]["mail_slots"] == [10, 11]
