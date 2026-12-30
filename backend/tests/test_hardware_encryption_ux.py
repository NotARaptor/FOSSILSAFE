"""Tests for hardware LTO encryption key lifecycle, Shamir escrow, and zero leakage."""

import json
from types import SimpleNamespace
import pytest
from flask import Flask, g

from backend.database import Database
from backend.log_manager import LogManager
from backend.routes.kms import kms_bp


def test_hardware_key_lifecycle_zero_leakage_and_escrow(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FOSSILSAFE_CREDENTIAL_KEY_PATH", str(tmp_path / "credential_key.bin"))
    db = Database(str(tmp_path / "kms.db"))
    loaded_keys = []
    cleared_drives = []

    class _FakeCtrl:
        def set_hardware_encryption(self, key_hex, drive=0):
            assert len(key_hex) == 64
            loaded_keys.append((drive, key_hex))
            return True

        def disable_hardware_encryption(self, drive=0):
            cleared_drives.append(drive)
            return True

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.tape_controller = _FakeCtrl()
    token_holder = {"tok": "interactive-session"}

    @app.before_request
    def _auth():
        uid = 0 if token_holder["tok"].startswith("api_key:") else 1
        g.session = SimpleNamespace(user_id=uid, username="admin", role="admin", token=token_holder["tok"])
        g.current_user = {"id": uid, "username": "admin", "role": "admin"}

    app.register_blueprint(kms_bp)
    client = app.test_client()

    # API key session must be refused for interactive hardware key generation.
    token_holder["tok"] = "api_key:abc"
    assert client.post("/api/kms/hardware-keys/generate", json={"label": "Blocked"}).status_code == 403
    token_holder["tok"] = "interactive-session"

    # Generate key — response must never contain raw encrypted material or 64-hex key.
    gen = client.post("/api/kms/hardware-keys/generate", json={"label": "Vault 2027"})
    assert gen.status_code == 201
    key_meta = gen.get_json()["data"]["key"]
    key_id = key_meta["key_id"]
    fp = key_meta["fingerprint"]
    assert "encrypted_key_material" not in key_meta
    assert "key_hex" not in key_meta

    # List returns metadata only.
    listed = client.get("/api/kms/hardware-keys").get_json()["data"]["keys"]
    assert len(listed) == 1
    assert "encrypted_key_material" not in json.dumps(listed)

    # Rotate retains previous key for recovery.
    rot = client.post(f"/api/kms/hardware-keys/{key_id}/rotate")
    assert rot.status_code == 200
    assert rot.get_json()["data"]["key"]["rotated_from"] == key_id

    # Export passphrase-encrypted bundle & validate wrong passphrase rejected.
    exp = client.post(f"/api/kms/hardware-keys/{key_id}/export", json={"mode": "encrypted", "passphrase": "SuperStrongPassword!123"})
    assert exp.status_code == 200
    bundle = exp.get_json()["data"]
    assert bundle["format"] == "fossilsafe-hwkey-enc-v1"

    bad_imp = client.post("/api/kms/hardware-keys/import", json={"bundle": bundle, "passphrase": "WrongPassword!123"})
    assert bad_imp.status_code == 400

    # Duplicate key_id import must be refused (no silent overwrite).
    dup_imp = client.post("/api/kms/hardware-keys/import", json={"bundle": bundle, "passphrase": "SuperStrongPassword!123", "expected_fingerprint": fp})
    assert dup_imp.status_code == 409

    # Import into a fresh appliance DB succeeds cleanly.
    db2 = Database(str(tmp_path / "kms_dr.db"))
    app.db = db2
    ok_imp = client.post("/api/kms/hardware-keys/import", json={"bundle": bundle, "passphrase": "SuperStrongPassword!123", "expected_fingerprint": fp})
    assert ok_imp.status_code == 201
    app.db = db

    # Export Shamir 2-of-3 and re-import cleanly.
    sh = client.post(f"/api/kms/hardware-keys/{key_id}/export", json={"mode": "shamir", "threshold": 2, "total_shares": 3})
    assert sh.status_code == 200
    shares = sh.get_json()["data"]["shares"]
    assert len(shares) == 3
    sh_imp = client.post("/api/kms/hardware-keys/import", json={"shares": shares[:2], "expected_fingerprint": fp})
    assert sh_imp.status_code == 201

    # Unlock drive loads key via stdin-backed controller and clear-drive clears it.
    ul = client.post(f"/api/kms/hardware-keys/{key_id}/unlock-drive", json={"drive": 0})
    assert ul.status_code == 200
    assert len(loaded_keys) == 1

    cl = client.post("/api/kms/hardware-keys/clear-drive", json={"drive": 0})
    assert cl.status_code == 200
    assert cleared_drives == [0]

    # Verify raw key material NEVER leaked into audit_log.
    raw_hex = loaded_keys[0][1]
    audit_blob = json.dumps([dict(r) for r in db._get_conn().execute("SELECT * FROM audit_log").fetchall()])
    assert raw_hex not in audit_blob


def test_log_manager_redacts_stenc_and_key_hex():
    lm = LogManager.__new__(LogManager)
    fake_hex = "a" * 64
    red = lm._redact_secrets(f"stenc -f /dev/nst0 -e on -a 1 -k {fake_hex}")
    assert fake_hex not in red
    assert "<redacted>" in red
    red2 = lm._redact_secrets(f"key_hex={fake_hex}")
    assert fake_hex not in red2
    red_dict = lm._redact_secrets({"hardware_key": fake_hex, "ok": True})
    assert red_dict["hardware_key"] == "<redacted>"
