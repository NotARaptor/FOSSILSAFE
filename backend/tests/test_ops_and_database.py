import threading
from datetime import datetime
from unittest.mock import MagicMock, patch

from backend.database import Database
from backend.log_manager import LogManager
from backend.notifications.smtp_notifier import SMTPNotifier
from backend.notifications.snmp_notifier import SnmpNotifier
from backend.notifications.webhook_notifier import WebhookNotifier
from backend.scheduler import BackupScheduler
from backend.services.diagnostic_service import DiagnosticService


def test_database_defaults_and_log_request_id_preserved(tmp_path):
    db = Database(str(tmp_path / "ops.db"))
    try:
        assert db.pool.pool_size == 48
        with db.batch_transaction(enforce_foreign_keys=True) as conn:
            fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
            assert fk == 1

        db.add_log({
            "level": "info",
            "category": "auth",
            "message": "signed in",
            "request_id": "req-123",
        })
        logs = db.get_logs(level="info", category="auth")
        assert len(logs) == 1
        assert logs[0]["request_id"] == "req-123"
    finally:
        db.pool.close_all()


def test_overnight_maintenance_window(tmp_path):
    db = Database(str(tmp_path / "maint.db"))
    try:
        db.add_maintenance_window("Overnight", "22:00", "04:00", recurring=False)
        assert db.is_in_maintenance_window(datetime(2026, 1, 1, 23, 30)) is True
        assert db.is_in_maintenance_window(datetime(2026, 1, 2, 2, 15)) is True
        assert db.is_in_maintenance_window(datetime(2026, 1, 2, 12, 0)) is False
    finally:
        db.pool.close_all()


def test_prune_operational_data_preserves_audit_logs(tmp_path):
    db = Database(str(tmp_path / "prune.db"))
    try:
        db.add_log(level="info", category="system", message="old", timestamp="2020-01-01T00:00:00+00:00")
        db.add_log(level="info", category="system", message="new", timestamp="2099-01-01T00:00:00+00:00")
        db.add_audit_log("keep_me", "admin", "important")

        deleted = db.prune_operational_data(retention_days=30)
        assert deleted >= 1
        remaining = db.get_logs(limit=10)
        assert len(remaining) == 1 and remaining[0]["message"] == "new"
        conn = db._get_conn()
        audit_count = conn.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0]
        assert audit_count >= 1
    finally:
        db.pool.close_all()


def test_log_manager_redacts_headers_and_copies_before_sort(tmp_path):
    db = Database(str(tmp_path / "lm.db"))
    lm = LogManager(db)
    try:
        lm.add("info", "Authorization: Bearer supersecret123 X-API-Key: key999", "http")
        lm.add("info", "X-Vault-Token: vt-abc", "kms")
        lm.add("info", '{"password":"pw123","ok":"yes"}', "api")
        res = lm.get(limit=10)
        msgs = "\n".join(item["message"] for item in res["logs"])
        assert "supersecret123" not in msgs
        assert "key999" not in msgs
        assert "vt-abc" not in msgs
        assert "pw123" not in msgs
        assert lm._db_queue.maxsize == 10000
    finally:
        lm.stop(timeout=1.0)
        db.pool.close_all()


def test_scheduler_accepts_five_and_six_field_cron():
    ok5, err5 = BackupScheduler.validate_cron_expression("0 2 * * *")
    ok6, err6 = BackupScheduler.validate_cron_expression("0 0 2 * * *")
    bad, err_bad = BackupScheduler.validate_cron_expression("0 2 *")
    assert ok5 is True and err5 is None
    assert ok6 is True and err6 is None
    assert bad is False and err_bad is not None


def test_diagnostic_compression_failure_sets_overall_fail(tmp_path):
    db = Database(str(tmp_path / "diag.db"))
    try:
        svc = DiagnosticService(db, MagicMock(), None, lambda: {})
        with patch("backend.services.diagnostic_service.gzip.GzipFile", side_effect=OSError("gzip broken")):
            res = svc.run_compression_selftest()
        assert res["overall"] == "fail"
    finally:
        db.pool.close_all()


def test_smtp_escapes_html_and_webhook_accepts_2xx_and_disabled_test():
    smtp = SMTPNotifier({"enabled": True, "server": "smtp.example.com"})
    html_out = smtp._format_html_email(
        "job_failed",
        {"job_name": "<script>alert(1)</script>", "error": "a & b"},
    )
    assert "<script>" not in html_out
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html_out
    assert "a &amp; b" in html_out

    wh = WebhookNotifier({"enabled": False, "webhook_url": "https://example.com/hook"})
    fake_resp = MagicMock()
    fake_resp.status = 202
    fake_resp.__enter__.return_value = fake_resp
    fake_opener = MagicMock()
    fake_opener.open.return_value = fake_resp
    with patch("backend.utils.validation.validate_webhook_url", return_value=(True, None)), \
         patch("urllib.request.build_opener", return_value=fake_opener):
        ok, msg = wh.test_connection()
    assert ok is True, msg

    snmp = SnmpNotifier({"enabled": False, "target_ip": "127.0.0.1"})
    with patch.object(snmp, "send", return_value=(True, None)) as mock_send:
        ok_s, _ = snmp.test_connection()
    assert ok_s is True
    assert mock_send.call_args.kwargs.get("allow_disabled") is True


def test_update_config_falls_back_to_runtime_config_when_base_dir_readonly(tmp_path, monkeypatch):
    import json
    import os
    from backend import config_store

    ro_dir = tmp_path / "etc_ro"
    ro_dir.mkdir()
    base_cfg = ro_dir / "config.json"
    base_cfg.write_text(json.dumps({
        "api_key": "initial-secret",
        "license_key": "lic-xyz",
        "tape": {"changer": "/dev/sg1"},
        "site": "lab",
    }))

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    runtime_cfg = data_dir / "config.json"

    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(base_cfg))
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(data_dir))
    monkeypatch.delenv("FOSSILSAFE_RUNTIME_CONFIG_PATH", raising=False)

    os.chmod(ro_dir, 0o555)
    try:
        updated = config_store.update_config({"tape": {"mail_slot_detected": True}})
        assert updated["api_key"] == "initial-secret"
        assert updated["site"] == "lab"
        assert updated["tape"]["changer"] == "/dev/sg1"
        assert updated["tape"]["mail_slot_detected"] is True
        assert runtime_cfg.exists()

        runtime_persisted = json.loads(runtime_cfg.read_text())
        assert "api_key" not in runtime_persisted
        assert "license_key" not in runtime_persisted
        assert "site" not in runtime_persisted
        assert "changer" not in runtime_persisted["tape"]
        assert runtime_persisted["tape"]["mail_slot_detected"] is True

        merged = config_store.load_config()
        assert merged["api_key"] == "initial-secret"
        assert merged["site"] == "lab"
        assert merged["tape"]["changer"] == "/dev/sg1"
        assert merged["tape"]["mail_slot_detected"] is True

        # Base config key rotation remains visible without being shadowed by runtime overlay
        os.chmod(ro_dir, 0o755)
        base_data = json.loads(base_cfg.read_text())
        base_data["api_key"] = "rotated-secret"
        base_cfg.write_text(json.dumps(base_data))
        os.chmod(ro_dir, 0o555)

        after_rotate = config_store.load_config()
        assert after_rotate["api_key"] == "rotated-secret"
        assert after_rotate["tape"]["mail_slot_detected"] is True

        custom_runtime = tmp_path / "custom_runtime" / "runtime.json"
        monkeypatch.setenv("FOSSILSAFE_RUNTIME_CONFIG_PATH", str(custom_runtime))
        updated2 = config_store.update_config({"tape": {"mail_slot_count": 3}})
        assert custom_runtime.exists()
        assert "api_key" not in json.loads(custom_runtime.read_text())
        assert updated2["api_key"] == "rotated-secret"
        assert updated2["tape"]["mail_slot_count"] == 3
        assert config_store.load_config()["tape"]["mail_slot_count"] == 3
    finally:
        os.chmod(ro_dir, 0o755)
