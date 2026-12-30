"""Tests for schedule sources, cleaning lifecycle, auth/API keys, lockouts, CLI, bandwidth, and dry-run parity."""
import concurrent.futures
import os
import stat
import sys
import tempfile
import threading
import types
from unittest.mock import MagicMock, patch

from click.testing import CliRunner
from flask import Flask, g
import pytest

from backend.api_keys import ApiKeyStore
from backend.auth import AuthManager, init_auth
from backend.database import Database
from backend.drive_maintenance import DriveMaintenanceManager
from backend.rate_limiter import RateLimiter, SQLiteLockoutStore
from backend.routes.auth import auth_bp, _login_rate_limiter
from backend.routes.maintenance import maintenance_bp
from backend.routes.schedules import schedules_bp
from backend.services.job_service import JobService
from backend.tape_controller import TapeLibraryController, TapeLoadError
from backend.utils.bandwidth import BandwidthLimiter, validate_bandwidth_limit_mibps
from scripts import fossilsafe_cli


def _make_db(tmp_path):
    return Database(str(tmp_path / "test.db"))


# --- #1 Schedules: local & nfs accepted, s3 rejected (501) ---


def test_schedules_allow_local_and_nfs_and_reject_s3(tmp_path, monkeypatch):
    db = _make_db(tmp_path)
    local_dir = tmp_path / "data"
    local_dir.mkdir()
    monkeypatch.setenv("ALLOWED_LOCAL_PATHS", str(tmp_path))

    sources = {
        "loc1": {"id": "loc1", "source_type": "local", "source_path": str(local_dir)},
        "nfs1": {"id": "nfs1", "source_type": "nfs", "nfs_server": "192.0.2.10", "nfs_export": "/exports/data", "source_path": ""},
        "s3-1": {"id": "s3-1", "source_type": "s3", "source_path": "s3://bucket"},
    }
    source_mgr = MagicMock()
    source_mgr.get_source.side_effect = lambda sid, include_password=False: sources.get(sid)

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.source_manager = source_mgr
    app.scheduler = None
    app.register_blueprint(schedules_bp)

    @app.before_request
    def _inject_admin():
        g.session = types.SimpleNamespace(token="sess", user_id=1, role="admin", username="admin", has_2fa=True)

    with app.test_client() as client:
        r_loc = client.post("/api/schedules", json={"name": "LocalDaily", "cron": "0 0 2 * * *", "source_id": "loc1"})
        assert r_loc.status_code == 201, r_loc.get_data(as_text=True)

        r_nfs = client.post("/api/schedules", json={"name": "NfsDaily", "cron": "0 0 3 * * *", "source_id": "nfs1", "bandwidth_limit_mibps": 25})
        assert r_nfs.status_code == 201, r_nfs.get_data(as_text=True)
        scheds = db.get_schedules()
        nfs_sched = [s for s in scheds if s["name"] == "NfsDaily"][0]
        assert nfs_sched["bandwidth_limit_mibps"] == 25.0

        r_s3 = client.post("/api/schedules", json={"name": "S3Daily", "cron": "0 0 4 * * *", "source_id": "s3-1"})
        assert r_s3.status_code == 501

        r_bad_bw = client.post("/api/schedules", json={"name": "BadBW", "cron": "0 0 4 * * *", "source_id": "loc1", "bandwidth_limit_mibps": -5})
        assert r_bad_bw.status_code == 400


# --- #3 Cleaning cartridge tracking & exhaustion ---


def test_cleaning_cartridge_tracking_and_exhaustion(tmp_path, monkeypatch):
    db = _make_db(tmp_path)
    db.update_settings({"cleaning_tape_max_uses": 50})
    db.execute(
        "INSERT INTO tapes (barcode, status, is_cleaning_tape, cleaning_remaining_uses) VALUES (?, ?, 1, NULL)",
        ("CLN001CU", "available"),
    )
    db.execute(
        "INSERT INTO tapes (barcode, status, is_cleaning_tape, cleaning_remaining_uses) VALUES (?, ?, 1, 0)",
        ("CLN002CU", "available"),
    )
    db.commit()

    # NULL -> max_uses - 1 initialization
    assert db.decrement_cleaning_uses("CLN001CU") == 49

    # DriveMaintenanceManager skips exhausted CLN002CU and reports statuses from DB
    ctrl = MagicMock()
    ctrl.db = db
    ctrl.scan_barcodes.return_value = [
        {"barcode": "CLN002CU", "type": "cleaning", "status": "available", "slot": 1},
        {"barcode": "CLN001CU", "type": "cleaning", "status": "available", "slot": 2},
    ]
    mgr = DriveMaintenanceManager(ctrl, db=db)
    chosen = mgr._find_cleaning_tape()
    assert chosen["barcode"] == "CLN001CU"

    usage = {t["barcode"]: t for t in mgr.get_cleaning_tape_usage()}
    assert usage["CLN001CU"]["status_text"] == "OK"
    assert usage["CLN001CU"]["cycles_remaining"] == 49
    assert usage["CLN002CU"]["status_text"] == "Exhausted"

    # Explicit exhausted cleaner refused BEFORE any robotics (_load_cartridge)
    tc = TapeLibraryController.__new__(TapeLibraryController)
    tc.db = db
    tc._load_cartridge = MagicMock()
    with pytest.raises(TapeLoadError, match="exhausted"):
        tc.clean_drive("CLN002CU", drive=0)
    tc._load_cartridge.assert_not_called()

    # Low/exhausted alert emitted after decrement to <=5 and 0
    db.execute("UPDATE tapes SET cleaning_remaining_uses = 1 WHERE barcode = 'CLN001CU'")
    db.commit()
    tc2 = TapeLibraryController.__new__(TapeLibraryController)
    tc2.db = db
    tc2._load_cartridge = MagicMock()
    tc2.unload_tape = MagicMock()
    monkeypatch.setattr("backend.tape_controller.time.sleep", lambda _s: None)
    assert tc2.clean_drive("CLN001CU", drive=0) is True
    alerts = db.get_last_tape_alerts("CLN001CU", limit=5)
    assert any(a["severity"] == "critical" for a in alerts)


# --- #4 Recovery codes, password lifecycle, API keys, persistent rate limiter ---


def test_recovery_codes_single_use_and_concurrency(tmp_path):
    db = _make_db(tmp_path)
    auth = AuthManager(db)
    uid = auth.create_user("alice", "InitialPass!123", role="operator")
    codes = auth.generate_recovery_codes(uid)
    assert len(codes) == 10
    assert auth.count_unused_recovery_codes(uid) == 10

    target = codes[0]
    barrier = threading.Barrier(2)

    def attempt():
        barrier.wait()
        return auth.verify_recovery_code(uid, target)

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))

    assert results.count(True) == 1
    assert results.count(False) == 1
    assert auth.count_unused_recovery_codes(uid) == 9
    assert auth.disable_2fa(uid) is True
    assert auth.count_unused_recovery_codes(uid) == 0


def test_password_change_and_admin_reset_revoke_sessions(tmp_path):
    db = _make_db(tmp_path)
    auth = init_auth(db)
    uid = auth.create_user("bob", "OldPass!1234", role="operator")
    admin_id = auth.create_user("rootadmin", "AdminPass!1234", role="admin")
    tok_bob = auth.create_session_for_user(auth.get_user_by_id(uid))
    tok_admin = auth.create_session_for_user(auth.get_user_by_id(admin_id))

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.register_blueprint(auth_bp)
    _login_rate_limiter.clear_attempts(f"pwchange:{uid}")

    with app.test_client() as client:
        # Wrong current password rejected
        r_bad = client.post(
            "/api/auth/change-password",
            json={"current_password": "wrong", "new_password": "NewPass!5678"},
            headers={"Authorization": f"Bearer {tok_bob}"},
        )
        assert r_bad.status_code == 401

        # Valid change revokes sessions
        r_ok = client.post(
            "/api/auth/change-password",
            json={"current_password": "OldPass!1234", "new_password": "NewPass!5678"},
            headers={"Authorization": f"Bearer {tok_bob}"},
        )
        assert r_ok.status_code == 200
        assert auth.validate_session(tok_bob) is None

        # Admin reset revokes new session
        tok_bob2 = auth.create_session_for_user(auth.get_user_by_id(uid))
        r_rst = client.post(
            f"/api/auth/users/{uid}/reset-password",
            json={"new_password": "ResetPass!9999"},
            headers={"Authorization": f"Bearer {tok_admin}"},
        )
        assert r_rst.status_code == 200
        assert auth.validate_session(tok_bob2) is None

    # API key sessions cannot call change-password
    with app.test_request_context("/api/auth/change-password", method="POST", json={"current_password": "x", "new_password": "y"}):
        g.session = types.SimpleNamespace(token="global_api_key", user_id=0, role="admin", has_2fa=True)
        resp, status = app.view_functions["auth.change_own_password"]()
        assert status == 403


def test_scoped_api_keys_lifecycle_and_rbac(tmp_path):
    db = _make_db(tmp_path)
    init_auth(db)
    store = ApiKeyStore(db)
    rec, plaintext = store.create(name="reader", role="viewer", expires_in_days=30, created_by=1)
    assert plaintext.startswith("fsk_")
    assert store.verify(plaintext)["role"] == "viewer"
    assert store.verify(plaintext + "tamper") is None

    # Hash is never returned in list()
    listed = store.list()
    assert len(listed) == 1
    assert "key_hash" not in listed[0]

    # Expired key rejected
    exp_rec, exp_key = store.create(name="old", role="viewer", expires_in_days=1)
    db.execute("UPDATE api_keys SET expires_at = ? WHERE id = ?", ("2020-01-01T00:00:00Z", exp_rec["id"]))
    db.commit()
    assert store.verify(exp_key) is None

    # Revoked key rejected
    assert store.revoke(rec["id"]) is True
    assert store.verify(plaintext) is None

    # API-key session cannot mint API keys (403)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.api_key_store = store
    app.register_blueprint(auth_bp)

    @app.before_request
    def _inject_api_key_session():
        g.session = types.SimpleNamespace(token="api_key:99", user_id=0, role="admin", has_2fa=True)

    with app.test_client() as client:
        assert client.post("/api/auth/api-keys", json={"name": "nested", "role": "admin"}).status_code == 403
        assert client.get("/api/auth/api-keys").status_code == 403


def test_rate_limiter_triggers_and_persists_lockout(tmp_path):
    db = _make_db(tmp_path)
    store = SQLiteLockoutStore(db, namespace="login")
    rl1 = RateLimiter(max_attempts=3, window_seconds=300, lockout_duration=600, store=store)
    for _ in range(3):
        rl1.record_attempt("198.51.100.1")
    allowed, msg = rl1.check_rate_limit("198.51.100.1")
    assert allowed is False
    assert "Locked out" in msg

    # Re-instantiate with fresh memory and same SQLite store
    rl2 = RateLimiter(max_attempts=3, window_seconds=300, lockout_duration=600, store=store)
    allowed2, msg2 = rl2.check_rate_limit("198.51.100.1")
    assert allowed2 is False
    assert "Try again in" in msg2

    rl2.clear_attempts("198.51.100.1")
    allowed3, _ = rl2.check_rate_limit("198.51.100.1")
    assert allowed3 is True


def test_maintenance_window_delete_route(tmp_path):
    db = _make_db(tmp_path)
    win_id = db.add_maintenance_window("Nightly", "02:00", "03:00", recurring=True, days=["monday"])
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.register_blueprint(maintenance_bp)

    @app.before_request
    def _inject_op():
        g.session = types.SimpleNamespace(token="op", user_id=2, role="operator", username="op", has_2fa=True)

    with app.test_client() as client:
        assert client.delete(f"/api/maintenance/windows/{win_id}").status_code == 200
        assert client.delete(f"/api/maintenance/windows/{win_id}").status_code == 404


# --- #5 fsafe-cli new subcommands ---


def test_fsafe_cli_new_commands(tmp_path, monkeypatch):
    calls = []

    def fake_request(self, method, path, params=None, json_data=None):
        calls.append((method, path, params, json_data))
        if path == "/api/config/export":
            return {"version": "1.0", "settings": {}}
        return {"success": True, "data": {"ok": True}}

    monkeypatch.setattr(fossilsafe_cli.FossilSafeAPI, "request", fake_request)
    runner = CliRunner()
    env = {"FOSSILSAFE_API_KEY": "k"}

    # Confirmation abort
    r_abort = runner.invoke(fossilsafe_cli.cli, ["tape", "force-unload", "--drive", "0"], input="n\n", env=env)
    assert r_abort.exit_code != 0

    # Config export writes mode 0600
    out_file = tmp_path / "exported_cfg.json"
    r_exp = runner.invoke(fossilsafe_cli.cli, ["config", "export", "--output", str(out_file)], env=env)
    assert r_exp.exit_code == 0, r_exp.output
    mode = stat.S_IMODE(os.stat(out_file).st_mode)
    assert mode == 0o600

    # Hidden prompt for password reset (never passed as CLI arg)
    r_rst = runner.invoke(fossilsafe_cli.cli, ["user", "reset-password", "7"], input="SecretPass!1\nSecretPass!1\n", env=env)
    assert r_rst.exit_code == 0, r_rst.output
    assert any(c[0] == "POST" and c[1] == "/api/auth/users/7/reset-password" and c[3] == {"new_password": "SecretPass!1"} for c in calls)

    # Other subcommands route cleanly
    for args in [
        ["tape", "reclaim-candidates", "--threshold", "40"],
        ["tape", "vault-set", "TAPE01", "--location", "offsite", "--container", "BOX-A"],
        ["tape", "mailslot-export", "TAPE01", "--yes"],
        ["tape", "mailslot-import", "TAPE01", "--yes"],
        ["tape", "telemetry", "TAPE01"],
        ["library", "recover", "--drive", "0", "--yes"],
        ["maintenance", "list"],
        ["verify", "start", "TAPE01"],
        ["autopilot", "status"],
        ["autopilot", "acknowledge", "alert-1"],
        ["autopilot", "settings"],
        ["media", "list"],
        ["job", "dry-run", "--source-id", "src1", "--exclude", "*.tmp"],
        ["job", "create", "--name", "Nightly", "--source-id", "src1", "--tape", "TAPE01", "--preflight-passed"],
        ["job", "resume", "12"],
        ["restore", "start", "--file-id", "5", "--destination", "/tmp/rest", "--yes"],
        ["restore", "status", "3"],
        ["schedule", "create", "--name", "Daily", "--source-id", "src1", "--cron", "0 0 2 * * *", "--bandwidth-limit", "50"],
        ["source", "list"],
        ["source", "test", "src1"],
        ["source", "delete", "src1", "--yes"],
        ["source", "ssh-keys"],
        ["source", "ssh-probe", "nas.local", "--port", "2222"],
        ["source", "ssh-verify", "4", "--yes"],
        ["source", "ssh-delete", "4", "--yes"],
        ["retention", "status"],
        ["retention", "evaluate", "--apply"],
        ["backup-set", "list"],
        ["backup-set", "tree", "bs-1", "--snapshot-id", "2", "--path", "docs"],
        ["notifications", "test", "smtp"],
    ]:
        res = runner.invoke(fossilsafe_cli.cli, args, env=env)
        assert res.exit_code == 0, f"{args}: {res.output}"

    # Verify --yes guard aborts without invoking destructive endpoints
    before_count = len(calls)
    res_abort = runner.invoke(fossilsafe_cli.cli, ["source", "delete", "src1"], input="n\n", env=env)
    assert res_abort.exit_code != 0
    assert len(calls) == before_count

    # Verify restore download passes relative path without double /api prefix
    dl_calls = []
    monkeypatch.setattr(fossilsafe_cli.FossilSafeAPI, "download", lambda self, p, params, out: dl_calls.append((p, params, out)))
    out_dl = tmp_path / "dl.bin"
    res_dl = runner.invoke(fossilsafe_cli.cli, ["restore", "download", "9", "--path", "sub/file.txt", "--output", str(out_dl)], env=env)
    assert res_dl.exit_code == 0, res_dl.output
    assert dl_calls == [("/restore/jobs/9/download", {"path": "sub/file.txt"}, str(out_dl))]


# --- #6 BandwidthLimiter & dry-run parity ---


def test_bandwidth_limiter_and_validation():
    assert validate_bandwidth_limit_mibps(None) is None
    assert validate_bandwidth_limit_mibps(0) is None
    assert validate_bandwidth_limit_mibps(10) == 10.0
    for bad in (-1, 0.5, 10001, "abc", True):
        with pytest.raises(ValueError):
            validate_bandwidth_limit_mibps(bad)

    now = [0.0]
    slept = []

    def fake_clock():
        return now[0]

    def fake_sleep(dt):
        slept.append(dt)
        now[0] += dt

    limiter = BandwidthLimiter(bytes_per_sec=100, burst_bytes=100, clock=fake_clock, sleep=fake_sleep)
    limiter.consume(100)
    assert slept == []
    limiter.consume(50)
    assert pytest.approx(sum(slept), rel=1e-6) == 0.5


def test_write_to_tape_throttles_and_nfs_dry_run_unmounts_on_error(tmp_path):
    from backend.backup_engine import BackupEngine

    src = tmp_path / "src.bin"
    dst = tmp_path / "dst.bin"
    src.write_bytes(b"a" * 4096)

    throttle = MagicMock()
    eng = BackupEngine.__new__(BackupEngine)
    eng._write_to_tape(str(src), str(dst), throttle=throttle)
    assert dst.read_bytes() == b"a" * 4096
    throttle.consume.assert_called_once_with(4096)

    # NFS dry-run unmounts even when walking raises
    db = _make_db(tmp_path)
    src_mgr = MagicMock()
    src_mgr.get_source.return_value = {
        "id": "nfs1",
        "source_type": "nfs",
        "nfs_server": "192.0.2.5",
        "nfs_export": "/export",
        "source_path": "",
    }
    svc = JobService(db, MagicMock(), None, None, None, src_mgr, smb_client=None)
    with patch("backend.sources.nfs_source.NFSSource.mount", return_value=(True, str(tmp_path))), \
         patch("backend.sources.nfs_source.NFSSource.unmount", return_value=(True, "ok")) as unmount_mock, \
         patch.object(svc, "_walk_local_directory", side_effect=RuntimeError("walk boom")):
        ok, res = svc.dry_run({"source_id": "nfs1"})
        assert ok is False
        assert res["code"] == "scan_failed"
        unmount_mock.assert_called_once_with(str(tmp_path))

    # Unsupported source type returns unsupported_source
    src_mgr.get_source.return_value = {"id": "ftpx", "source_type": "ftp", "source_path": "ftp://example"}
    ok2, res2 = svc.dry_run({"source_id": "ftpx"})
    assert ok2 is False
    assert res2["code"] == "unsupported_source"
