import os
import subprocess
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask, g

from backend import config_store
from backend.database import Database
from backend.kms_provider import LocalKeyProvider, VaultKeyProvider
from backend.rate_limiter import RateLimiter
from backend.routes.external_catalog import external_catalog_bp
from backend.routes.kms import kms_bp
from backend.routes.sources import sources_bp
from backend.routes.webhooks import webhooks_bp
from backend.services.hook_service import HookService
from backend.services.job_service import JobService
from backend.sources.rclone_source import RcloneSource
from backend.sources.rsync_source import RsyncSource
from backend.sources.ssh_source import SSHSource
from backend.utils import socketio_auth
from backend.utils.validation import validate_local_path


def _inject_role(app: Flask, role: str = "admin", username: str = "tester"):
    @app.before_request
    def _auth():
        g.session = SimpleNamespace(
            token="global_api_key",
            user_id=0,
            role=role,
            username=username,
            has_2fa=True,
        )
        g.user = {"id": 0, "username": username, "role": role}
    return app.test_client()


def test_validate_local_path_blocks_secrets_allows_browser_ready(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    ready_dir = data_dir / "staging" / "ready" / "grp1"
    ready_dir.mkdir(parents=True)
    db_file = data_dir / "lto_backup.db"
    db_file.write_text("", encoding="utf-8")
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(data_dir))

    ok_etc, _ = validate_local_path("/etc/fossilsafe")
    ok_db, _ = validate_local_path(str(db_file))
    ok_ready, err_ready = validate_local_path(str(ready_dir))
    assert ok_etc is False
    assert ok_db is False
    assert ok_ready is True, err_ready


def test_job_service_and_sources_enforce_local_path_validation(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(data_dir))
    db = Database(str(data_dir / "fs.db"))
    svc = JobService(db, None, None, None, MagicMock(), None, smb_client=None)

    ok_create, msg_create = svc.create_job({
        "name": "exfil",
        "job_type": "backup",
        "source_path": "/etc/fossilsafe",
        "tapes": ["LT0001L7"],
        "preflight_passed": True,
    })
    assert ok_create is False
    assert "restricted" in str(msg_create).lower()

    ok_dry, dry_err = svc.dry_run({"source_path": "/etc/fossilsafe"})
    assert ok_dry is False
    assert dry_err["code"] == "invalid_source"

    safe_dir = tmp_path / "public"
    safe_dir.mkdir()
    (safe_dir / "f.bin").write_bytes(b"abc")
    ok_local_dry, dry_data = svc.dry_run({"source_path": str(safe_dir)})
    assert ok_local_dry is True
    assert dry_data["estimates"]["total_size"] == 3

    app = Flask(__name__)
    app.source_manager = MagicMock()
    app.register_blueprint(sources_bp)
    client = _inject_role(app, role="admin")
    res = client.post("/api/sources", json={"name": "BadLocal", "type": "local", "config": {"path": "/etc/fossilsafe"}})
    assert res.status_code == 400


def test_fossilsafe_priv_rejects_traversal_and_invalid_devices():
    helper = Path("scripts/setup/fossilsafe-priv")
    assert helper.is_file()

    # Syntax check
    proc = subprocess.run(["bash", "-n", str(helper)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr

    # Traversal & non-tape devices rejected even as non-root
    for bad_args in (
        ["umount", "/mnt/fossilsafe/nfs/../../etc"],
        ["mkltfs", "/dev/sda"],
        ["mt", "/dev/sda", "status"],
        ["ltfs-mount", "/tmp/evil", "/dev/sg0"],
        ["mount-nfs", "host:/exp", "/mnt/fossilsafe/nfs/a", "suid,badopt"],
        ["unknown-cmd"],
    ):
        res = subprocess.run(["bash", str(helper), *bad_args], capture_output=True, text=True)
        assert res.returncode != 0, bad_args


def test_config_store_overlays_runtime_config_and_atomic_last_seen(tmp_path, monkeypatch):
    etc_dir = tmp_path / "etc"
    data_dir = tmp_path / "data"
    etc_dir.mkdir()
    data_dir.mkdir()
    base_cfg = etc_dir / "config.json"
    base_cfg.write_text('{"api_key": "base-key", "nested": {"a": 1, "b": 2}}', encoding="utf-8")
    runtime_cfg = data_dir / "config.json"
    runtime_cfg.write_text('{"nested": {"b": 99}}', encoding="utf-8")

    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(base_cfg))
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOSSILSAFE_RUNTIME_CONFIG_PATH", str(runtime_cfg))

    loaded = config_store.load_config()
    assert loaded["api_key"] == "base-key"
    assert loaded["nested"] == {"a": 1, "b": 99}

    config_store.update_last_seen_timestamp(123456)
    assert config_store.get_last_seen_timestamp() == 123456


def test_hook_service_rejects_writable_hook_and_sanitizes_env(tmp_path, monkeypatch):
    hooks_dir = tmp_path / "hooks.d"
    hooks_dir.mkdir(mode=0o755)
    hook = hooks_dir / "pre-dump-env"
    hook.write_text("#!/usr/bin/env bash\necho \"SECRET=${FOSSILSAFE_TEST_SECRET:-missing}\"\n", encoding="utf-8")
    os.chmod(hook, 0o755)
    monkeypatch.setenv("FOSSILSAFE_TEST_SECRET", "top-secret-value")

    svc = HookService(str(hooks_dir))
    res = svc.execute_hook("pre-dump-env", 42)
    assert res["success"] is True
    assert "SECRET=missing" in res["stdout"]
    assert "top-secret-value" not in res["stdout"]

    os.chmod(hook, 0o775)
    res_bad = svc.execute_hook("pre-dump-env", 42)
    assert res_bad["success"] is False
    assert "writable" in res_bad["error"].lower()


def test_external_catalog_import_rejects_unsigned_without_allow_untrusted(tmp_path):
    app = Flask(__name__)
    app.db = Database(str(tmp_path / "fs.db"))
    app.tape_controller = MagicMock()
    app.register_blueprint(external_catalog_bp)
    client = _inject_role(app, role="admin")

    res = client.post("/api/catalog/import-file", json={"backup_sets": [], "files": []})
    assert res.status_code == 400
    assert res.get_json()["error"]["code"] == "untrusted_catalog"


def test_remote_sources_reject_shell_metacharacters_and_local_rclone(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    with pytest.raises(ValueError):
        SSHSource._validate_remote_path("/data; id")
    with pytest.raises(ValueError):
        SSHSource._validate_remote_path("/data$(whoami)")

    ok, msg = RcloneSource.test_connection_with_credentials("local", {})
    assert ok is False
    assert "unsupported" in msg.lower()

    with patch("backend.sources.rsync_source.SSHSource.ensure_ssh_key"), \
         patch("backend.sources.rsync_source.subprocess.run") as mock_run:
        mock_run.return_value = SimpleNamespace(returncode=0, stdout="Number of files: 1\nTotal file size: 10 bytes\n", stderr="")
        RsyncSource.dry_run_sync("host.example", "backup", "/srv/data")
        cmd = mock_run.call_args[0][0]
        assert "--protect-args" in cmd
        assert "UserKnownHostsFile=" in " ".join(cmd)


def test_webhooks_encrypt_mask_and_block_redirects(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    db = Database(str(tmp_path / "fs.db"))
    wh_id = db.add_webhook("https://example.com/hook", "Hook", ["JOB_FAILED"], "super-hmac-secret")

    raw_row = db.execute("SELECT secret FROM webhooks WHERE id = ?", (wh_id,)).fetchone()
    assert raw_row["secret"] != "super-hmac-secret"
    assert str(raw_row["secret"]).startswith("enc:v1:")

    app = Flask(__name__)
    app.config["db"] = db
    app.register_blueprint(webhooks_bp)
    client = _inject_role(app, role="admin")

    res = client.get("/api/webhooks")
    assert res.status_code == 200
    hook = res.get_json()["data"]["webhooks"][0]
    assert "secret" not in hook
    assert hook["has_secret"] is True

    with patch("requests.post") as mock_post:
        mock_post.return_value = SimpleNamespace(status_code=200, text="ok")
        test_res = client.post("/api/webhooks/test", json={"url": "https://example.com/hook"})
        assert test_res.status_code == 200
        assert mock_post.call_args.kwargs.get("allow_redirects") is False


def test_kms_local_path_traversal_and_vault_no_redirect_and_https(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    local = LocalKeyProvider(str(tmp_path / "keys"))
    assert local.store_key("../escape", "pw") is False
    assert local.get_key("../escape") is None

    app = Flask(__name__)
    app.db = Database(str(tmp_path / "fs.db"))
    app.register_blueprint(kms_bp)
    client = _inject_role(app, role="admin")

    res_http = client.post("/api/kms/config", json={"type": "vault", "vault_addr": "http://vault.example.com:8200", "vault_token": "tok"})
    assert res_http.status_code == 400

    vp = VaultKeyProvider("https://vault.example.com:8200", "tok")
    with patch("urllib.request.build_opener") as mock_builder:
        opener = MagicMock()
        opener.open.side_effect = urllib.error.HTTPError("https://vault.example.com", 302, "Redirect blocked", {}, None)
        mock_builder.return_value = opener
        ok, payload = vp._make_request("GET", "sys/health")
        assert ok is False
        assert "302" in payload["error"]


def test_rate_limiter_enforced_even_under_test_mode_and_socketio_revocation(monkeypatch):
    monkeypatch.setenv("TEST_MODE", "1")
    rl = RateLimiter(max_attempts=2, window_seconds=60)
    assert rl.check_rate_limit("k")[0] is True
    rl.record_attempt("k")
    rl.record_attempt("k")
    assert rl.check_rate_limit("k")[0] is False

    socketio_auth.clear_authorized_sids()
    socketio_auth.register_authorized_sid("sid-1", token="tok-1", user_id=7)
    socketio_auth.register_authorized_sid("sid-2", token="tok-2", user_id=8)
    mock_sio = MagicMock()
    revoked = socketio_auth.revoke_socketio_sessions(mock_sio, user_id=7)
    assert revoked == 1
    assert socketio_auth.is_sid_authorized("sid-1", auth_required=True) is False
    assert socketio_auth.is_sid_authorized("sid-2", auth_required=True) is True
    mock_sio.server.disconnect.assert_called_once_with("sid-1", namespace="/")
    socketio_auth.clear_authorized_sids()
