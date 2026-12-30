"""Permanent tests for remote sources, SSH pinning, duplication parity, GFS retention, restore download, multi-library isolation, glob filters, snapshot trees, vault/telemetry, and notifications."""
import json
import os
import stat
import types
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

from flask import Flask, g
import pytest

from backend.catalog_security import verify_catalog
from backend.database import Database
from backend.notifications.extra_notifiers import GotifyNotifier, NtfyNotifier, PagerDutyNotifier, TeamsNotifier
from backend.notifications.manager import NotificationManager, build_weekly_digest
from backend.notifications.syslog_forwarder import format_rfc5424
from backend.rolling_backup import RollingBackupEngine
from backend.routes.backup_sets import backup_sets_bp
from backend.routes.maintenance import maintenance_bp
from backend.routes.restore import restore_bp
from backend.routes.sources import sources_bp
from backend.routes.tapes import tapes_bp
from backend.services.metrics_service import MetricsService
from backend.services.restore_service import RestoreService
from backend.services.tape_service import TapeService
from backend.sources.rclone_source import RcloneSource
from backend.sources.ssh_source import SSHSource
from backend.tape_duplication import TapeDuplicationEngine
from backend.utils.glob_filter import should_include_path, validate_glob_patterns


def _db(tmp_path):
    return Database(str(tmp_path / "t2.db"))


# --- #7 SSH host-key pinning & ephemeral 0600 rclone.conf ---


def test_ssh_host_key_pinning_refuses_unverified(tmp_path):
    db = _db(tmp_path)
    with pytest.raises(RuntimeError, match="No admin-verified SSH host key"):
        with SSHSource.build_verified_known_hosts_file(db, "backup.example.test", 22):
            pass

    key_id = db.upsert_ssh_host_key(
        "backup.example.test", 22, "ssh-ed25519", "SHA256:abc", "backup.example.test ssh-ed25519 AAAAC3NzaC1lZDI1NTE5"
    )
    # Still unverified -> refused
    with pytest.raises(RuntimeError, match="No admin-verified SSH host key"):
        with SSHSource.build_verified_known_hosts_file(db, "backup.example.test", 22):
            pass

    # Admin verifies -> temporary 0600 known_hosts yielded and deleted on exit
    assert db.verify_ssh_host_key(key_id, "admin") is True
    captured_path = None
    with SSHSource.build_verified_known_hosts_file(db, "backup.example.test", 22) as kh_path:
        captured_path = kh_path
        assert os.path.exists(kh_path)
        assert stat.S_IMODE(os.stat(kh_path).st_mode) == 0o600
        assert "ssh-ed25519" in open(kh_path).read()
    assert not os.path.exists(captured_path)

    # Changed fingerprint resets verified=0
    db.upsert_ssh_host_key(
        "backup.example.test", 22, "ssh-ed25519", "SHA256:CHANGED", "backup.example.test ssh-ed25519 AAAAC3CHANGED"
    )
    with pytest.raises(RuntimeError, match="No admin-verified SSH host key"):
        with SSHSource.build_verified_known_hosts_file(db, "backup.example.test", 22):
            pass


def test_rclone_ephemeral_config_permissions_and_cleanup():
    captured_dir = None
    captured_conf = None
    secret = "SUPER_SECRET_S3_KEY_XYZ"
    with RcloneSource.ephemeral_config("s3", {"access_key": "AKIA1", "secret_key": secret, "region": "eu-central-1"}) as (conf_path, remote_name):
        captured_conf = conf_path
        captured_dir = os.path.dirname(conf_path)
        assert remote_name == "fs_remote"
        assert stat.S_IMODE(os.stat(captured_dir).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(conf_path).st_mode) == 0o600
        body = open(conf_path).read()
        assert secret in body
    assert not os.path.exists(captured_conf)
    assert not os.path.exists(captured_dir)


def test_ssh_host_key_routes(tmp_path):
    db = _db(tmp_path)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.register_blueprint(sources_bp)

    role_holder = {"role": "viewer"}

    @app.before_request
    def _sess():
        g.session = types.SimpleNamespace(token="s", user_id=1, role=role_holder["role"], username="u", has_2fa=True)

    with app.test_client() as client:
        with patch.object(SSHSource, "probe_host_key", return_value=[{
            "host": "nas.test", "port": 22, "key_type": "ssh-ed25519", "fingerprint": "SHA256:fp1", "public_key": "nas.test ssh-ed25519 AAA"
        }]):
            role_holder["role"] = "operator"
            r = client.post("/api/sources/ssh-host-keys/probe", json={"host": "nas.test"})
            assert r.status_code == 200
            kid = r.get_json()["data"]["host_keys"][0]["id"]

            # Operator cannot verify
            assert client.post(f"/api/sources/ssh-host-keys/{kid}/verify").status_code == 403

            # Admin verifies
            role_holder["role"] = "admin"
            assert client.post(f"/api/sources/ssh-host-keys/{kid}/verify").status_code == 200
            assert len(db.get_verified_ssh_host_keys("nas.test", 22)) == 1
            assert client.delete(f"/api/sources/ssh-host-keys/{kid}").status_code == 200


# --- #8 Tape duplication codec & signed catalog parity ---


def test_duplication_writes_encoded_copy_and_signed_catalog(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "data"))
    db = _db(tmp_path)
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    sample = src_dir / "doc.txt"
    sample.write_bytes(b"hello duplication parity " * 100)

    mnt_dir = tmp_path / "mnt"
    mnt_dir.mkdir()
    fake_ctrl = MagicMock()
    fake_ctrl.mount_ltfs.return_value = str(mnt_dir)
    fake_ctrl.mount_tape.return_value = str(mnt_dir)
    fake_ctrl.is_tape_mounted.return_value = True
    fake_ctrl.unmount_tape.return_value = True
    fake_ctrl.unload_tape.return_value = True
    fake_ctrl.load_tape.return_value = True
    fake_ctrl.get_drive_status.return_value = {"current_tape": None}
    fake_ctrl.db = db

    eng = TapeDuplicationEngine(db, fake_ctrl, smb_client=None, socketio=None)
    files = eng._execute_backup_to_tape(
        job_id=42,
        tape_barcode="COPYB0L8",
        source_path=str(src_dir),
        copy_set_id="cs-12345678",
        copy_type="duplicate",
        credential=None,
        compression="gzip",
        encryption="software",
        encryption_password="StrongPassword!123",
        source_type="local",
    )
    assert len(files) == 1
    cat_file = mnt_dir / "FOSSILSAFE_CATALOGS" / "job_42_duplicate.json"
    assert cat_file.exists()
    cat_data = json.loads(cat_file.read_text())
    assert cat_data["copy_role"] == "duplicate"
    assert cat_data["compression"] == "gzip"
    assert cat_data["encryption"] == {"enabled": True, "algorithm": "aes-256-gcm", "format": "fslto02"}
    assert cat_data["version"] == "2.0"
    assert "tape_sequence" in cat_data
    assert "chain_of_trust" in cat_data
    valid, _ = verify_catalog(cat_data)
    assert valid is True


# --- #9 GFS rolling retention respects WORM & incremental dependency chains ---


def test_gfs_retention_respects_worm_and_incremental_chain(tmp_path):
    db = _db(tmp_path)
    now = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)
    old_ts = (now - timedelta(days=30)).isoformat()
    recent_ts = (now - timedelta(days=1)).isoformat()

    db.update_settings({"rolling_daily_retention": 7, "rolling_weekly_retention": 4, "rolling_monthly_retention": 12})
    db.execute("INSERT INTO tapes (barcode, status, worm_lock, last_write, media_pool) VALUES ('EXPD01L8', 'available', 0, ?, 'daily')", (old_ts,))
    db.execute("INSERT INTO tapes (barcode, status, worm_lock, last_write, media_pool) VALUES ('WORM01L8', 'available', 1, ?, 'daily')", (old_ts,))
    db.execute("INSERT INTO tapes (barcode, status, worm_lock, last_write, media_pool) VALUES ('BASE01L8', 'available', 0, ?, 'daily')", (old_ts,))
    db.execute("INSERT INTO tapes (barcode, status, worm_lock, last_write, media_pool) VALUES ('ARCH01L8', 'available', 0, ?, 'archive')", (old_ts,))
    db.commit()

    # Incremental chain protecting BASE01L8
    db.add_backup_set("set1", ["/data"])
    j_full = db.create_job(name="FullSet1", job_type="backup", backup_mode="full", tapes=["BASE01L8"])
    j_inc = db.create_job(name="IncSet1", job_type="backup", backup_mode="incremental", tapes=["INC01L8"])
    db.execute(
        "INSERT INTO backup_snapshots (backup_set_id, job_id, manifest_path, tape_map, created_at) VALUES (?, ?, ?, ?, ?)",
        ("set1", j_full, str(tmp_path / "full.json"), json.dumps({"BASE01L8": {}}), old_ts),
    )
    db.execute(
        "INSERT INTO backup_snapshots (backup_set_id, job_id, manifest_path, tape_map, created_at) VALUES (?, ?, ?, ?, ?)",
        ("set1", j_inc, str(tmp_path / "inc.json"), json.dumps({"INC01L8": {}}), recent_ts),
    )
    db.commit()

    eng = RollingBackupEngine(db)
    preview = eng.evaluate_retention(now=now, apply=False)
    by_bc = {t["barcode"]: t for t in preview["tapes"]}
    assert by_bc["EXPD01L8"]["eligible_for_reclaim"] is True
    assert by_bc["WORM01L8"]["reason"] == "worm_locked"
    assert by_bc["ARCH01L8"]["reason"] == "archive_pool"
    assert preview["transitioned_to_reclaimable"] == []

    applied = eng.evaluate_retention(now=now, apply=True)
    assert applied["transitioned_to_reclaimable"] == ["EXPD01L8"]
    assert db.get_tape("EXPD01L8")["status"] == "reclaimable"
    assert db.get_tape("WORM01L8")["status"] == "available"


# --- #10 Single-file download rejects traversal & symlinks ---


def test_restore_single_file_download_confinement(tmp_path):
    db = _db(tmp_path)
    dest = tmp_path / "restored"
    dest.mkdir()
    good = dest / "report.txt"
    good.write_text("ok-content")
    secret = tmp_path / "outside.txt"
    secret.write_text("secret")
    link = dest / "sym.txt"
    link.symlink_to(secret)

    svc = MagicMock()
    svc.get_restore_job.return_value = {"id": 9, "status": "completed", "destination": str(dest)}

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.restore_service = svc
    app.register_blueprint(restore_bp)

    @app.before_request
    def _op():
        g.session = types.SimpleNamespace(token="t", user_id=1, role="operator", username="op", has_2fa=True)

    with app.test_client() as client:
        assert client.get("/api/restore/jobs/9/download?path=../outside.txt").status_code == 400
        assert client.get("/api/restore/jobs/9/download?path=sym.txt").status_code == 400
        r_ok = client.get("/api/restore/jobs/9/download?path=report.txt")
        assert r_ok.status_code == 200
        assert r_ok.data == b"ok-content"


# --- #11 Multi-library blocking-job isolation ---


def test_multi_library_blocking_job_isolation(tmp_path):
    db = _db(tmp_path)
    j1 = db.create_job(name="LibAJob", job_type="backup", tapes=["A1"], library_id="lib-a")
    db.update_job_status(j1, "running")
    tsvc = TapeService(db, MagicMock())
    assert tsvc.get_deep_scan_blocking_job(library_id="lib-a")["id"] == j1
    assert tsvc.get_deep_scan_blocking_job(library_id="lib-b") is None


# --- #12 Glob filters & point-in-time snapshot tree ---


def test_glob_filters_and_snapshot_tree(tmp_path):
    with pytest.raises(ValueError, match="traversal"):
        validate_glob_patterns(["../secret"])
    pats = validate_glob_patterns(["*.tmp", "node_modules/**"])
    assert should_include_path("src/app.py", exclude_patterns=pats) is True
    assert should_include_path("src/cache.tmp", exclude_patterns=pats) is False
    assert should_include_path("node_modules/pkg/index.js", exclude_patterns=pats) is False

    db = _db(tmp_path)
    db.add_backup_set("bs1", ["/data"])
    m1 = tmp_path / "m1.json"
    m1.write_text(json.dumps({"backup_mode": "full", "files": [{"path": "docs/a.txt", "size": 10}, {"path": "docs/old.txt", "size": 5}]}))
    m2 = tmp_path / "m2.json"
    m2.write_text(json.dumps({"backup_mode": "incremental", "files": [{"path": "docs/b.txt", "size": 20}], "deleted_files": ["docs/old.txt"]}))
    db.execute("INSERT INTO backup_snapshots (backup_set_id, job_id, manifest_path, created_at) VALUES ('bs1', 1, ?, '2026-12-01T00:00:00Z')", (str(m1),))
    s1 = db.execute("SELECT id FROM backup_snapshots ORDER BY id ASC LIMIT 1").fetchone()["id"]
    db.execute("INSERT INTO backup_snapshots (backup_set_id, job_id, manifest_path, created_at) VALUES ('bs1', 2, ?, '2026-12-02T00:00:00Z')", (str(m2),))
    s2 = db.execute("SELECT id FROM backup_snapshots ORDER BY id DESC LIMIT 1").fetchone()["id"]
    db.commit()

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.register_blueprint(backup_sets_bp)

    @app.before_request
    def _v():
        g.session = types.SimpleNamespace(token="v", user_id=1, role="viewer", username="v", has_2fa=True)

    with app.test_client() as client:
        r1 = client.get(f"/api/backup-sets/bs1/tree?snapshot_id={s1}&path=docs")
        assert r1.status_code == 200
        assert [f["name"] for f in r1.get_json()["data"]["files"]] == ["a.txt", "old.txt"]

        r2 = client.get(f"/api/backup-sets/bs1/tree?snapshot_id={s2}&path=docs")
        assert r2.status_code == 200
        assert [f["name"] for f in r2.get_json()["data"]["files"]] == ["a.txt", "b.txt"]


# --- #13 Vault lifecycle & telemetry ---


def test_tape_vault_and_telemetry(tmp_path):
    db = _db(tmp_path)
    db.execute("INSERT INTO tapes (barcode, status, drive_index) VALUES ('VLT001L8', 'available', 0)")
    db.add_tape_alert("VLT001L8", {"code": "TA01", "name": "Test", "severity": "warning", "message": "warn"}, drive_id="0")
    db.commit()
    db.record_tape_telemetry("VLT001L8", drive_index=0, load_count=12, bytes_written=1024, soft_errors=1, hard_errors=0, tape_alert_count=1)

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.register_blueprint(tapes_bp)

    @app.before_request
    def _op():
        g.session = types.SimpleNamespace(token="o", user_id=1, role="operator", username="op", has_2fa=True)

    with app.test_client() as client:
        r = client.put("/api/tapes/VLT001L8/vault", json={"location": "offsite", "vault_container": "BOX-9"})
        assert r.status_code == 200
        rt = client.get("/api/tapes/VLT001L8/telemetry")
        assert rt.status_code == 200
        data = rt.get_json()["data"]
        assert data["lifecycle"]["location"] == "offsite"
        assert data["lifecycle"]["vault_container"] == "BOX-9"
        assert len(data["samples"]) == 1

    # Prometheus metrics contain per-drive and per-TapeAlert labels
    prom = MetricsService(db).get_prometheus_metrics()
    assert 'fossilsafe_drive_loaded_tapes{drive_index="0"} 1' in prom
    assert 'fossilsafe_tape_alerts_total{severity="warning",alert_code="TA01"} 1' in prom


# --- #14 Notifications: SSRF guard, severity routing, RFC 5424, weekly digest ---


def test_notifications_ssrf_routing_syslog_and_digest(tmp_path):
    # SSRF private/loopback URL blocked
    teams = TeamsNotifier({"enabled": True, "url": "http://127.0.0.1/hook"})
    ok, err = teams.send("job_failed", {"message": "boom"})
    assert ok is False
    assert err

    # RFC 5424 formatting
    line = format_rfc5424("Drive error", severity="error", facility=16, hostname="fs01", msg_id="job_failed")
    assert line.startswith("<131>1 ")
    assert " fs01 fossilsafe - job_failed - Drive error" in line

    # Severity routing filters low-severity events
    mgr = NotificationManager()
    mgr.providers = []
    mgr._provider_keys = {}
    fake_p = MagicMock()
    fake_p.is_enabled.return_value = True
    fake_p.send.return_value = (True, None)
    mgr.providers = [fake_p]
    mgr._provider_keys = {id(fake_p): "pagerduty"}
    mgr.routing_rules = {"pagerduty": {"min_severity": "error"}}
    mgr.send_notification("info_event", {"severity": "info", "message": "ok"})
    fake_p.send.assert_not_called()
    mgr.send_notification("job_failed", {"severity": "critical", "message": "bad"})
    fake_p.send.assert_called_once()

    # Weekly digest
    db = _db(tmp_path)
    digest = build_weekly_digest(db)
    assert digest["period_days"] == 7
    assert "Weekly Digest:" in digest["message"]
