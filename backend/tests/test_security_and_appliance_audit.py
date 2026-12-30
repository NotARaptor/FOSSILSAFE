import io
import json
import os
from collections import defaultdict
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest


def test_hook_service_blocks_path_traversal_and_runs_valid_hook(tmp_path):
    from backend.services.hook_service import HookService

    hooks_dir = tmp_path / "hooks.d"
    svc = HookService(hooks_dir=str(hooks_dir))

    outside = tmp_path / "evil.sh"
    outside.write_text("#!/bin/sh\necho pwned\n")
    outside.chmod(0o755)

    for bad_id in ("../evil.sh", "/bin/sh", "pre-foo/bar", "badname.sh", "pre-foo\x00bar"):
        res = svc.execute_hook(bad_id, job_id=1)
        assert res["success"] is False, bad_id
        assert res["exit_code"] == -1

    symlink_hook = hooks_dir / "pre-symlink"
    symlink_hook.symlink_to(outside)
    res_sym = svc.execute_hook("pre-symlink", job_id=2)
    assert res_sym["success"] is False

    valid_hook = hooks_dir / "pre-snapshot"
    valid_hook.write_text("#!/bin/sh\necho ok_$FOSSILSAFE_JOB_ID\n")
    valid_hook.chmod(0o755)
    res_ok = svc.execute_hook("pre-snapshot", job_id=42)
    assert res_ok["success"] is True
    assert "ok_42" in res_ok["stdout"]


def test_ssh_rsync_rclone_reject_injection_and_keep_dotfiles(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    from backend.sources.ssh_source import SSHSource
    from backend.sources.rsync_source import RsyncSource
    from backend.sources.rclone_source import RcloneSource

    ok, msg = SSHSource.test_connection("-oProxyCommand=id", "user")
    assert ok is False and "host" in msg.lower()

    with pytest.raises(ValueError):
        SSHSource.list_remote_dir("example.com", "-baduser", "/tmp")

    with pytest.raises(ValueError):
        RsyncSource.dry_run_sync("example.com", "backup", "--rsh=id")

    ok_rc, _ = RcloneSource.test_remote("-bad")
    assert ok_rc is False

    with pytest.raises(ValueError):
        RcloneSource.list_files("s3prod", "--config=/etc/passwd")

    with patch("backend.sources.ssh_source.subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout="12|deadbeef|./.env\n20|cafebabe|./dir/file.txt\n",
        )
        SSHSource.ensure_ssh_key = classmethod(lambda cls: (True, "ok"))
        with pytest.raises(ValueError):
            SSHSource.list_files_with_hashes("backup.internal", "alice", "/data/dir;rm -rf /")
        files = SSHSource.list_files_with_hashes("backup.internal", "alice", "/data/my dir")
        cmd_passed = mock_run.call_args[0][0]
        assert "--" in cmd_passed
        assert "'/data/my dir'" in cmd_passed[-1]
        assert [f["path"] for f in files] == [".env", "dir/file.txt"]


def test_webhook_ssrf_validation():
    from backend.utils.validation import validate_webhook_url

    for bad in (
        "file:///etc/passwd",
        "http://127.0.0.1:5000/api/healthz",
        "http://localhost/admin",
        "http://169.254.169.254/latest/meta-data/",
        "https://user:pass@hooks.example.com/hook",
    ):
        ok, _ = validate_webhook_url(bad)
        assert ok is False, f"Should have rejected {bad}"

    ok_good, err = validate_webhook_url("https://hooks.example.invalid/webhook")
    assert ok_good is True, err


def test_secret_encryption_roundtrip_and_legacy_fallback(tmp_path, monkeypatch):
    from backend.utils.encryption import encrypt_secret, decrypt_secret

    monkeypatch.setenv("FOSSILSAFE_CREDENTIAL_KEY_PATH", str(tmp_path / "cred.bin"))
    enc = encrypt_secret("super-secret-oidc")
    assert enc.startswith("enc:v1:")
    assert "super-secret-oidc" not in enc
    assert decrypt_secret(enc) == "super-secret-oidc"
    assert decrypt_secret("legacy-plaintext") == "legacy-plaintext"


def test_auth_fails_closed_when_uninitialized_and_enforces_rbac(tmp_path, monkeypatch):
    import backend.auth as auth_mod
    from flask import Flask, jsonify

    monkeypatch.setattr(auth_mod, "_auth_manager", None)
    test_app = Flask(__name__)

    @test_app.route("/protected")
    @auth_mod.require_role("viewer")
    def _prot():
        return jsonify({"ok": True})

    client = test_app.test_client()
    assert client.get("/protected").status_code == 503


def test_resumable_upload_seek_overwrite_and_diagnostics_traversal(tmp_path):
    from flask import Flask
    import backend.auth as auth_mod
    from backend.routes.uploads import uploads_bp
    from backend.routes.diagnostics import diagnostics_bp
    from datetime import datetime, timedelta

    fake_mgr = MagicMock()
    admin_sess = auth_mod.Session("tok", 1, "admin", True, datetime.now(), datetime.now() + timedelta(hours=1))
    fake_mgr.validate_session.return_value = admin_sess
    fake_mgr.get_user_by_id.return_value = MagicMock(totp_secret=None)

    orig_mgr = auth_mod._auth_manager
    auth_mod._auth_manager = fake_mgr
    try:
        app = Flask(__name__)
        app.config["DATA_DIR"] = str(tmp_path)
        app.register_blueprint(uploads_bp)
        app.register_blueprint(diagnostics_bp)
        client = app.test_client()
        hdrs = {"Authorization": "Bearer tok"}

        # Upload session rejects bad filename
        res_bad = client.post("/api/uploads/session", json={"filename": "///", "total_size": 10}, headers=hdrs)
        assert res_bad.status_code == 400

        # Chunk overwrite at offset=0 does not append
        res_s = client.post("/api/uploads/session", json={"filename": "sample.bin", "total_size": 8}, headers=hdrs)
        assert res_s.status_code == 200
        sid = res_s.get_json()["data"]["session_id"]

        for payload in (b"AAAA", b"BBBB"):
            res_c = client.post(
                f"/api/uploads/chunk/{sid}",
                data={"offset": "0", "chunk": (io.BytesIO(payload), "chunk")},
                headers=hdrs,
                content_type="multipart/form-data",
            )
            assert res_c.status_code == 200
            assert res_c.get_json()["data"]["uploaded_size"] == 4

        res_fin = client.post(f"/api/uploads/finalize/{sid}", headers=hdrs)
        assert res_fin.status_code == 200
        staged = Path(res_fin.get_json()["data"]["staging_path"])
        assert staged.read_bytes() == b"BBBB"

        # Support bundle traversal rejected
        res_trav = client.get("/api/diagnostics/bundle/download?path=/tmp/../etc/passwd", headers=hdrs)
        assert res_trav.status_code == 403
    finally:
        auth_mod._auth_manager = orig_mgr


def test_blueprint_rbac_and_static_route_uniqueness(tmp_path, monkeypatch):
    import ast
    import re
    from datetime import datetime, timedelta
    from flask import Flask
    import backend.auth as auth_mod
    from backend.database import Database
    from backend.routes.setup import setup_bp
    from backend.routes.kms import kms_bp
    from backend.routes.webhooks import webhooks_bp
    from backend.routes.backup_sets import backup_sets_bp
    from backend.routes.system import system_bp

    # 1. Static uniqueness & RBAC audit across main + blueprints
    backend_routes = []
    mutating_without_auth = []
    public_mutating = {"/api/auth/login", "/api/auth/logout", "/api/auth/setup"}
    for p in [Path("backend/lto_backend_main.py")] + sorted(Path("backend/routes").glob("*.py")):
        src = p.read_text()
        lines = src.splitlines()
        for i, line in enumerate(lines):
            m = re.match(r"\s*@\w+\.route\(\s*['\"]([^'\"]+)['\"]([^)]*)\)", line)
            if not m:
                continue
            path, rest = m.group(1), m.group(2)
            methods = re.findall(r"['\"](GET|POST|PUT|PATCH|DELETE)['\"]", rest) or ["GET"]
            for meth in methods:
                backend_routes.append((path, meth, str(p)))
            if any(meth in ("POST", "PUT", "PATCH", "DELETE") for meth in methods) and path not in public_mutating:
                block = "\n".join(lines[max(0, i - 2):min(len(lines), i + 6)])
                if not any(d in block for d in ("@require_role", "@require_admin", "@require_auth", "@require_permission")):
                    mutating_without_auth.append((str(p), i + 1, path))

    counts = defaultdict(list)
    for path, meth, fp in backend_routes:
        counts[(path, meth)].append(fp)
    dups = {k: v for k, v in counts.items() if len(v) > 1}
    assert not dups, f"Duplicate routes detected: {dups}"
    assert not mutating_without_auth, f"Unprotected mutating routes: {mutating_without_auth}"

    # 2. Live blueprint RBAC enforcement
    db = Database(str(tmp_path / "rbac.db"))
    orig_mgr = auth_mod._auth_manager
    mgr = auth_mod.init_auth(db)
    try:
        mgr.create_user("viewer_audit", "StrongPass!1", role="viewer")
        viewer_sess = auth_mod.Session("tok_v", 1, "viewer", True, datetime.now(), datetime.now() + timedelta(hours=1))
        mgr.validate_session = lambda tok: viewer_sess if tok == "tok_v" else None

        app = Flask(__name__)
        app.db = db
        app.config["db"] = db
        app.register_blueprint(setup_bp)
        app.register_blueprint(kms_bp)
        app.register_blueprint(webhooks_bp)
        app.register_blueprint(backup_sets_bp)
        app.register_blueprint(system_bp)
        client = app.test_client()
        hdrs = {"Authorization": "Bearer tok_v"}

        for path, body in [
            ("/api/setup/tape-init", {}),
            ("/api/kms/config", {"type": "local"}),
            ("/api/kms/rotate", {}),
            ("/api/webhooks", {"url": "https://hooks.example.com"}),
        ]:
            resp = client.post(path, json=body, headers=hdrs)
            assert resp.status_code == 403, f"{path} returned {resp.status_code}"

        # Viewer CAN access backup sets & system mounts/info
        assert client.get("/api/backup-sets", headers=hdrs).status_code == 200
        assert client.get("/api/system/mounts", headers=hdrs).status_code == 200
        assert client.get("/api/system/info", headers=hdrs).status_code == 200
    finally:
        auth_mod._auth_manager = orig_mgr
        db.close()


def test_recovery_scan_import_wiring_and_emergency_dump_blocked_paths(tmp_path):
    from datetime import datetime, timedelta
    from flask import Flask
    import backend.auth as auth_mod
    from backend.routes.recovery import recovery_bp

    fake_mgr = MagicMock()
    admin_sess = auth_mod.Session("tok", 1, "admin", True, datetime.now(), datetime.now() + timedelta(hours=1))
    fake_mgr.validate_session.return_value = admin_sess
    fake_mgr.get_user_by_id.return_value = MagicMock(totp_secret=None)

    orig_mgr = auth_mod._auth_manager
    auth_mod._auth_manager = fake_mgr
    try:
        app = Flask(__name__)
        app.db = MagicMock()
        app.tape_controller = MagicMock()
        app.job_service = MagicMock()
        app.register_blueprint(recovery_bp)
        client = app.test_client()
        hdrs = {"Authorization": "Bearer tok"}

        for bad_dest in ("/", "/etc", "/etc/fossilsafe", "/var/lib/fossilsafe/db", "/root/dump"):
            r = client.post(
                "/api/recovery/emergency-dump",
                json={"barcode": "TAPE01", "destination": bad_dest},
                headers=hdrs,
            )
            assert r.status_code == 403, f"{bad_dest} returned {r.status_code}"

        with patch("backend.routes.recovery.CatalogRebuildEngine") as mock_eng_cls:
            eng = MagicMock()
            eng.scan_tape_for_catalogs.return_value = [{"job_id": 1, "files": []}]
            eng.discovered_catalogs = []
            eng.trust_results = {"TAPE01": {"trust_level": "trusted", "message": "ok"}}
            eng.discovery_token = "tok-mock-1"
            eng.import_to_database.return_value = 3
            mock_eng_cls.return_value = eng

            r_scan = client.post("/api/recovery/scan-tape", json={"tape_barcode": "TAPE01"}, headers=hdrs)
            assert r_scan.status_code == 200
            assert app.rebuild_engine is eng
            assert len(eng.discovered_catalogs) == 1

            r_imp = client.post("/api/recovery/import", json={"discovery_token": "tok-mock-1"}, headers=hdrs)
            assert r_imp.status_code == 200
            assert r_imp.get_json()["data"]["files_imported"] == 3
    finally:
        auth_mod._auth_manager = orig_mgr


def test_legacy_audit_and_diagnostics_schema_migration(tmp_path):
    import sqlite3
    from backend.database import Database

    db_path = tmp_path / "legacy.db"
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        """
        CREATE TABLE audit_verification_history (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            valid BOOLEAN,
            total_entries INTEGER,
            verified_until_id INTEGER,
            error_message TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE diagnostics_reports (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            overall_status TEXT,
            report_json_path TEXT,
            report_text_path TEXT,
            summary TEXT
        )
        """
    )
    conn.execute(
        "INSERT INTO diagnostics_reports (overall_status, report_json_path, report_text_path, summary) VALUES (?, ?, ?, ?)",
        ("pass", "/tmp/legacy.json", "/tmp/legacy.txt", "legacy row"),
    )
    conn.commit()
    conn.close()

    db = Database(str(db_path))
    try:
        db.save_audit_verification_result({"valid": True, "total_entries": 3, "verified": 3})
        hist = db.get_audit_verification_history()
        assert len(hist) == 1
        assert hist[0]["verified_count"] == 3

        id1 = db.add_diagnostics_report(status="pass", json_path="/tmp/a.json", text_path="/tmp/a.txt", summary="ok")
        id2 = db.add_diagnostics_report(job_id=1, status="pass", report_json_path="/tmp/b.json", report_text_path="/tmp/b.txt", summary="ok2")
        reports = db.get_diagnostics_reports()
        latest = db.get_latest_diagnostics_report()
        assert {id1, id2}.issubset({r["id"] for r in reports})
        assert len(reports) == 3
        assert latest is not None and latest["id"] == id2
    finally:
        db.close()


def test_tape_controller_lifecycle_methods_and_call_sites():
    import ast
    import re
    from backend.tape_controller import TapeLibraryController

    tc_tree = ast.parse(Path("backend/tape_controller.py").read_text())
    tc_methods = set()
    for node in tc_tree.body:
        if isinstance(node, ast.ClassDef) and node.name == "TapeLibraryController":
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    tc_methods.add(item.name)

    missing = []
    for p in sorted(Path("backend").rglob("*.py")):
        if "tests" in p.parts:
            continue
        text = p.read_text()
        for m in re.finditer(r"tape_controller\.([a-zA-Z_][a-zA-Z0-9_]*)\s*\(", text):
            meth = m.group(1)
            if meth not in tc_methods:
                missing.append((str(p), meth))
    assert not missing, f"Unimplemented tape_controller method calls: {missing}"

    ctrl = TapeLibraryController.__new__(TapeLibraryController)
    ctrl.device = "/dev/nst0"
    ctrl.drive_devices = {0: "/dev/nst0", 1: "/dev/nst1"}
    ctrl.mounted_tape = None
    ctrl.mounted_tapes = {0: None, 1: "TAPE02"}
    ctrl.mount_ltfs = MagicMock(return_value="/var/lib/fossilsafe/mnt/drive_0")
    ctrl.unmount_ltfs = MagicMock(return_value=True)
    ctrl.unload_tape = MagicMock(return_value=True)
    ctrl.force_unload_tape = MagicMock(return_value=True)
    ctrl._changer_lock = __import__("threading").RLock()

    assert ctrl.get_drive_device(1) == "/dev/nst1"
    ok, mnt = ctrl.load_and_mount_tape("TAPE01", drive=0)
    assert ok is True and mnt == "/var/lib/fossilsafe/mnt/drive_0"

    ctrl.mount_ltfs.side_effect = RuntimeError("drive offline")
    ok_err, msg_err = ctrl.load_and_mount_tape("TAPE01", drive=0)
    assert ok_err is False and "drive offline" in msg_err

    assert ctrl.unmount_tape("TAPE02", drive=0) is True
    ctrl.unmount_ltfs.assert_called_with(drive=1)
    ctrl.unload_tape.assert_called_with(drive=1)

    assert ctrl.force_unload(drive=0, dest_slot=2) is True
    ctrl.force_unload_tape.assert_called_once_with(drive=0, dest_slot=2)


def test_connection_pool_reclaims_dead_threads(tmp_path):
    import threading
    from backend.database import Database

    db = Database(str(tmp_path / "pool.db"), pool_size=2, pool_timeout=1)
    try:
        def leak_conn():
            conn = db._get_conn()
            conn.execute("CREATE TABLE IF NOT EXISTS t_tmp (x INT)")

        for _ in range(4):
            t = threading.Thread(target=leak_conn)
            t.start()
            t.join()

        c = db._get_conn()
        assert c.execute("SELECT 1").fetchone()[0] == 1
        db.pool.return_connection(c)
    finally:
        db.close()


def test_backup_engine_write_to_tape_sequential_verify_and_archival(tmp_path):
    import hashlib
    import os
    from unittest.mock import MagicMock
    from backend.backup_engine import BackupEngine
    from backend.database import Database

    db = Database(str(tmp_path / "eng.db"))
    try:
        tape_ctrl = MagicMock()
        smb_cli = MagicMock()
        eng = BackupEngine(db, tape_ctrl, smb_client=smb_cli)

        src = tmp_path / "ro_src.txt"
        src.write_bytes(b"readonly payload")
        os.chmod(src, 0o444)

        mnt = tmp_path / "mnt"
        dest = mnt / "ro_src.txt"
        eng._write_to_tape(str(src), str(dest))
        assert dest.read_bytes() == b"readonly payload"
        assert (dest.stat().st_mode & 0o200) != 0

        # Preserve the earlier version even if another writer creates a file after planning
        src2 = tmp_path / "ro_src2.txt"
        src2.write_bytes(b"updated payload")
        os.chmod(src2, 0o444)
        with pytest.raises(FileExistsError):
            eng._write_to_tape(str(src2), str(dest))
        assert dest.read_bytes() == b"readonly payload"
        dest = mnt / "ro_src2.txt"
        eng._write_to_tape(str(src2), str(dest))
        assert dest.read_bytes() == b"updated payload"

        # Sequential verify must verify hashes without creating temp files on tape mount
        jid = db.create_job("verify_job", source_path=str(tmp_path), tapes=["T1"], backup_mode="full")
        good_hash = hashlib.sha256(b"updated payload").hexdigest()
        failures = eng._verify_tape_contents(
            job_id=jid,
            tape_barcode="T1",
            mount_point=str(mnt),
            written_files=[{"path": "ro_src.txt", "file_path_on_tape": "ro_src2.txt", "size": 15, "checksum": good_hash}],
            compression="none",
            encryption="none",
        )
        assert failures == []
        assert not list(mnt.rglob("*.decompressed"))

        bad_failures = eng._verify_tape_contents(
            job_id=jid,
            tape_barcode="T1",
            mount_point=str(mnt),
            written_files=[{"path": "ro_src.txt", "file_path_on_tape": "ro_src2.txt", "size": 15, "checksum": "badhash"}],
            compression="none",
            encryption="none",
        )
        assert len(bad_failures) == 1

        # Non-atomic SMB client refuses automatic deletion and retains source safely
        src_mgr = MagicMock()
        src_mgr.get_source.return_value = {"source_type": "smb", "source_path": "//srv/share", "username": "u", "password": "p"}
        eng.source_manager = src_mgr
        snap_path = tmp_path / "snap.json"
        snap_path.write_text('{"sources":["//srv/share"],"files":[{"path":"old_untouched.txt"}]}')
        db.add_backup_set("bs1", ["//srv/share"])
        arch_jid = db.create_job("arch", source_id="s1", source_path="//srv/share", tapes=["T1"], job_type="archive", verify=True)
        db.execute("UPDATE jobs SET archival_policy='delete_source', status='completed', verify=1, source_id='s1' WHERE id=?", (arch_jid,))
        db.execute("INSERT INTO backup_snapshots (backup_set_id, job_id, manifest_path, total_files, total_bytes, tape_map) VALUES ('bs1', ?, ?, 1, 10, '{}')", (arch_jid, str(snap_path)))
        written_sha = hashlib.sha256(b"hello").hexdigest()
        db.add_archived_file(job_id=arch_jid, tape_barcode="T1", file_path="//srv/share/written_now.txt", file_path_on_tape="written_now.txt", file_size=5, checksum=written_sha, file_mtime=1700000000.0)
        db.commit()
        smb_res = eng.execute_archival_policy(arch_jid)
        smb_cli.delete_file.assert_not_called()
        assert smb_res["deleted"] == 0
        assert smb_res["retained"] == 1
        assert db.get_job(arch_jid)["status"] == "warning"

        # Atomic-capable simulated SMB backend deletes strictly written_now.txt
        smb_cli.supports_atomic_verified_delete = True
        smb_meta = {"size": 5, "mtime": 1700000000.0, "write_time_raw": "t0", "change_time_raw": "t0", "file_id": "fid1", "is_dir": False, "is_reparse": False}
        smb_cli.stat_file.return_value = smb_meta
        smb_cli.stream_checksum.return_value = {"ok": True, "checksum": written_sha, "bytes_read": 5, "algorithm": "sha256"}
        smb_cli.delete_file.return_value = True
        db.execute("UPDATE jobs SET status='completed' WHERE id=?", (arch_jid,))
        db.commit()
        eng.execute_archival_policy(arch_jid)
        smb_cli.delete_file.assert_called_once_with("//srv/share", "u", "p", "written_now.txt", "")
    finally:
        os.chmod(src, 0o644)
        os.chmod(src2, 0o644)
        db.close()


def test_smb_escape_and_smbget_fallback(tmp_path, monkeypatch):
    from backend.smb_client import SMBClient

    monkeypatch.setenv("FOSSILSAFE_VAR_DIR", str(tmp_path))
    c = SMBClient()
    assert c._escape_smb_path("dir/file (1) [v2] & more+.txt") == '"dir/file (1) [v2] & more+.txt"'
    assert c._needs_command_free_transfer("dir/DIN EN 50310; VDE.pdf") is True

    out_file = tmp_path / "semi.pdf"
    calls = []
    monkeypatch.setattr("backend.smb_client.shutil.which", lambda name: "/usr/bin/smbget" if name == "smbget" else None)

    def fake_run(cmd, **kw):
        calls.append(cmd)
        out_file.write_bytes(b"pdfbytes")
        return MagicMock(returncode=0, stdout="", stderr="")

    monkeypatch.setattr("backend.smb_client.subprocess.run", fake_run)
    ok = c.download_file("//srv/share", "user", "pass", "sub/a;b.pdf", str(out_file))
    assert ok is True
    assert calls and calls[0][0] == "smbget"
    assert "smb://srv/share/sub/a%3Bb.pdf" in calls[0][-1]


def test_restore_verification_decompression_and_failure_status(tmp_path):
    import hashlib
    import subprocess
    from backend.advanced_restore import AdvancedRestoreEngine
    from backend.database import Database

    db = Database(str(tmp_path / "rst.db"))
    try:
        mnt = tmp_path / "mnt"
        mnt.mkdir()
        raw = b"compressed tape payload " * 20
        expected = hashlib.sha256(raw).hexdigest()
        src_tmp = tmp_path / "raw.bin"
        src_tmp.write_bytes(raw)
        subprocess.run(["gzip", "-c", str(src_tmp)], stdout=open(mnt / "data.bin", "wb"), check=True)

        src_jid = db.create_job("gz_job", source_path=str(tmp_path), tapes=["T9"], compression="gzip", backup_mode="full")
        db.add_archived_file(job_id=src_jid, tape_barcode="T9", file_path="/tmp/data.bin", file_path_on_tape="data.bin", file_size=len(raw), checksum=expected)
        fid = db.search_archived_files(None, job_id=src_jid)[0]["id"]

        ctrl = MagicMock()
        ctrl.drive_only_mode = False
        ctrl.get_current_tape.return_value = {"barcode": "T9"}
        ctrl.mount_ltfs.return_value = str(mnt)
        eng = AdvancedRestoreEngine(db, ctrl, None)

        dest_dir = tmp_path / "restored"
        r_id = db.create_restore_job(files=[{"id": fid}], destination=str(dest_dir), file_ids=[fid], metadata={"allow_overwrite": True})
        assert eng.execute_restore_with_prompts(r_id, simulation_mode=False) is True
        assert (dest_dir / "data.bin").read_bytes() == raw
        assert db.get_restore_job(r_id)["status"] == "completed"
        assert ctrl.unload_tape.called

        # Corrupt file on tape must fail real-mode restore and reject partial output
        (mnt / "data.bin").write_bytes(b"\x1f\x8bcorrupt")
        dest_bad = tmp_path / "restored_bad"
        r_bad = db.create_restore_job(files=[{"id": fid}], destination=str(dest_bad), file_ids=[fid], metadata={"allow_overwrite": True})
        assert eng.execute_restore_with_prompts(r_bad, simulation_mode=False) is False
        assert db.get_restore_job(r_bad)["status"] == "failed"
    finally:
        db.close()


def test_catalog_rebuild_aliases_and_idempotency(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    from backend.catalog_security import sign_catalog
    from backend.catalog_rebuild import CatalogRebuildEngine
    from backend.database import Database

    db = Database(str(tmp_path / "rebuild.db"))
    try:
        eng = CatalogRebuildEngine(db, MagicMock())
        eng.discovered_catalogs = [
            {
                "backup_set_id": "bs_idemp",
                "job_id": 7,
                "tape_barcode": "TAPE_IDEMP",
                "sources": ["/src"],
                "_trust_level": "trusted",
                "files": [
                    {"file_path": "/src/f1.bin", "file_size": 42, "file_mtime": "2026-08-01T00:00:00Z", "checksum": "c1", "file_path_on_tape": "f1.bin"},
                ],
            }
        ]
        # Exercise the actual trust boundary instead of trusting a fixture flag.
        fixture = eng.discovered_catalogs[0]
        assert eng.import_to_database() == 0
        fixture.pop('_trust_level')
        eng.discovered_catalogs = [sign_catalog(fixture)]
        assert eng.import_to_database() == 1
        assert eng.import_to_database() == 1
        rows = db.execute("SELECT COUNT(*) FROM archived_files WHERE tape_barcode = 'TAPE_IDEMP'").fetchone()[0]
        assert rows == 1
    finally:
        db.close()


def test_reservations_scheduler_notifications_hardware_helpers_and_forget(tmp_path):
    import sys
    from backend.database import Database
    from backend.drive_reservations import DriveReservationManager
    from backend.scheduler import BackupScheduler
    from backend.notifications.smtp_notifier import SMTPNotifier
    from backend.notifications.snmp_notifier import SnmpNotifier
    from backend.tape_controller import parse_ltfs_volume_label, parse_mt_medium_present
    from backend.routes.tapes import forget_tape_contents

    mgr = DriveReservationManager()
    assert mgr.acquire(0, "backup", 1, "T1") == (True, None)
    busy, reason = mgr.acquire(0, "restore", 2, "T1")
    assert busy is False and "backup #1" in reason
    mgr.release(0, 1)
    assert mgr.acquire(0, "restore", 2, "T1") == (True, None)

    db = Database(str(tmp_path / "misc.db"))
    try:
        sched = BackupScheduler(db, MagicMock())
        sched.reload_schedules()

        smtp = SMTPNotifier({"enabled": True, "host": "mail.example.com", "port": 465, "user": "u", "password": "p", "to_email": "a@b.c", "encryption": "ssl"})
        norm = smtp._normalized_settings()
        assert norm["server"] == "mail.example.com" and norm["use_ssl"] is True

        # SnmpNotifier must degrade gracefully when pysnmp fails to import
        orig_pysnmp = sys.modules.get("pysnmp")
        sys.modules["pysnmp"] = None
        sys.modules["pysnmp.hlapi"] = None
        try:
            snmp = SnmpNotifier({"enabled": True, "target_ip": "127.0.0.1"})
            ok, msg = snmp.send("job_completed", {"job_id": 1})
            assert ok is False and "SNMP" in msg
        finally:
            if orig_pysnmp is None:
                sys.modules.pop("pysnmp", None)
                sys.modules.pop("pysnmp.hlapi", None)
            else:
                sys.modules["pysnmp"] = orig_pysnmp
                sys.modules.pop("pysnmp.hlapi", None)

        assert parse_ltfs_volume_label("LTFS17227I Tape attribute: Medium Label = HDA044L6.\n") == "HDA044L6"
        assert parse_mt_medium_present("ONLINE IM_REP_EN") is True
        assert parse_mt_medium_present("IM_REP_EN") is False
        assert parse_mt_medium_present("DR_OPEN IM_REP_EN") is False

        db.add_tape("TX1", 0)
        db.add_archived_file(job_id=1, tape_barcode="TX1", file_path="/a", file_path_on_tape="a", file_size=1, checksum="h")
        forget_tape_contents(db, "TX1")
        assert db.execute("SELECT COUNT(*) FROM archived_files WHERE tape_barcode = 'TX1'").fetchone()[0] == 0
    finally:
        db.close()


def test_ltfs_volume_identity_matching(tmp_path):
    """Verify LTFS mount prefers Barcode over custom Medium Label and rejects wrong cartridges."""
    import subprocess
    import threading
    from unittest.mock import MagicMock, patch
    from backend.tape_controller import (
        TapeLibraryController,
        TapeLoadError,
        extract_ltfs_identifiers,
        parse_ltfs_volume_label,
    )

    real_output = (
        "6a46 LTFS17227I Tape attribute: Medium Label = TEST01.\n"
        "6a46 LTFS17227I Tape attribute: Barcode = HDA044L6                        .\n"
        "6a46 LTFS11031I Volume mounted successfully. HDA044 : Gen = 27 / (a, 5) -> (b, 3682) / 10WT161036.\n"
    )
    ids = extract_ltfs_identifiers(real_output)
    assert ids == {"barcode": "HDA044L6", "medium_label": "TEST01", "serial": "HDA044"}
    assert parse_ltfs_volume_label(real_output) == "HDA044L6"

    ctrl = TapeLibraryController.__new__(TapeLibraryController)
    ctrl._verified_mount_labels = {}
    ctrl.ltfs_mount_point = str(tmp_path / "mnt")
    ctrl.drive_sg = None
    ctrl.changer = None
    ctrl._get_mounted_tape = lambda drive=0: "HDA044L6"
    ctrl._set_mounted_tape = MagicMock()
    ctrl._get_mount_point = lambda drive=0: ctrl.ltfs_mount_point
    ctrl._is_ltfs_mounted = lambda drive=0, mount_point=None: False
    ctrl._find_fusermount = lambda: "/bin/fusermount"
    ctrl._get_device = lambda drive=0: "/dev/st0"
    ctrl.unmount_ltfs = MagicMock(return_value=True)
    ctrl.command_runner = MagicMock()

    ctrl.command_runner.run.return_value = subprocess.CompletedProcess(["ltfs"], 0, stdout=real_output, stderr="")
    with patch("backend.tape_controller.time.sleep"):
        mp = ctrl.mount_ltfs(barcode="HDA044L6", drive=0)
    assert mp == ctrl.ltfs_mount_point
    assert ctrl._verified_mount_labels[0] == "HDA044L6"

    # Drive-only fallback without Barcode attribute accepts matching Medium Label
    drive_only_out = (
        "6a46 LTFS17227I Tape attribute: Medium Label = DRV001L7.\n"
        "6a46 LTFS11031I Volume mounted successfully. DRV001 : Gen = 3.\n"
    )
    ctrl._verified_mount_labels.clear()
    ctrl._get_mounted_tape = lambda drive=0: "DRV001L7"
    ctrl.command_runner.run.return_value = subprocess.CompletedProcess(["ltfs"], 0, stdout=drive_only_out, stderr="")
    with patch("backend.tape_controller.time.sleep"):
        ctrl.mount_ltfs(barcode="DRV001L7", drive=0)
    assert ctrl._verified_mount_labels[0] == "DRV001"

    # Wrong tape barcode must unmount and fail closed
    wrong_out = (
        "6a46 LTFS17227I Tape attribute: Medium Label = HDA044L6.\n"
        "6a46 LTFS17227I Tape attribute: Barcode = OTHER1L6                        .\n"
        "6a46 LTFS11031I Volume mounted successfully. OTHER1 : Gen = 1.\n"
    )
    ctrl._verified_mount_labels.clear()
    ctrl._get_mounted_tape = lambda drive=0: "HDA044L6"
    ctrl.unmount_ltfs.reset_mock()
    ctrl._set_mounted_tape.reset_mock()
    ctrl.command_runner.run.return_value = subprocess.CompletedProcess(["ltfs"], 0, stdout=wrong_out, stderr="")
    with patch("backend.tape_controller.time.sleep"):
        try:
            ctrl.mount_ltfs(barcode="HDA044L6", drive=0)
            raise AssertionError("Expected TapeLoadError for wrong barcode")
        except TapeLoadError as e:
            assert "OTHER1L6" in str(e)
    ctrl.unmount_ltfs.assert_called_once()
    ctrl._set_mounted_tape.assert_called_once_with(0, None)
    assert 0 not in ctrl._verified_mount_labels


def test_ltfs_daemon_exit_wait_and_verify_cleanup(tmp_path, monkeypatch):
    """Verify _wait_for_ltfs_daemon_exit waits for exiting ltfs daemons and mount_ltfs invokes it."""
    import io
    import subprocess
    from unittest.mock import MagicMock, patch
    from backend.tape_controller import TapeLibraryController

    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "data"))

    ctrl = TapeLibraryController.__new__(TapeLibraryController)
    ctrl._verified_mount_labels = {}
    ctrl.ltfs_mount_point = str(tmp_path / "mnt")
    ctrl.drive_sg = "/dev/fossilsafe-drive-sg"
    ctrl.changer = "/dev/fossilsafe-changer"
    ctrl._get_mounted_tape = lambda drive=0: "HDA044L6"
    ctrl._set_mounted_tape = MagicMock()
    ctrl._get_mount_point = lambda drive=0: ctrl.ltfs_mount_point
    ctrl._is_ltfs_mounted = lambda drive=0, mount_point=None: False
    ctrl._find_fusermount = lambda: "/bin/fusermount"
    ctrl._get_device = lambda drive=0: "/dev/st0"
    ctrl.command_runner = MagicMock()

    # Simulate /proc listing where PID 99999 exits on the third poll
    listdir_calls = [
        ["1", "99999"],
        ["1", "99999"],
        ["1"],
    ]

    def fake_open(path, *args, **kwargs):
        if path == "/proc/99999/cmdline":
            return io.BytesIO(b"ltfs\x00/var/lib/fossilsafe/mnt/drive_0\x00-o\x00devname=/dev/fossilsafe-drive-sg\x00")
        if path == "/proc/1/cmdline":
            return io.BytesIO(b"/sbin/init\x00")
        raise FileNotFoundError(path)

    with patch("backend.tape_controller.os.path.isdir", return_value=True), \
         patch("backend.tape_controller.os.listdir", side_effect=listdir_calls), \
         patch("builtins.open", side_effect=fake_open), \
         patch("backend.tape_controller.time.sleep") as mock_sleep:
        assert ctrl._wait_for_ltfs_daemon_exit("/var/lib/fossilsafe/mnt/drive_0", device_path="/dev/fossilsafe-drive-sg", timeout=30) is True
    assert mock_sleep.call_count == 2

    # mount_ltfs must wait for any exiting daemon before spawning ltfs
    ctrl._wait_for_ltfs_daemon_exit = MagicMock(return_value=True)
    from backend.tape.runner import CommandResult
    ctrl.command_runner.run.side_effect = [
        CommandResult(["sg_turs"], "", "", 0, 0.1, False),
        CommandResult(["ltfs"], "LTFS17227I Tape attribute: Barcode = HDA044L6.\n", "", 0, 0.1, False),
    ]
    with patch("backend.tape_controller.os.path.exists", return_value=True), \
         patch("backend.tape_controller.os.path.realpath", side_effect=lambda p: p), \
         patch("backend.tape_controller.time.sleep"):
        ctrl.mount_ltfs(barcode="HDA044L6", drive=0)
    ctrl._wait_for_ltfs_daemon_exit.assert_called_once_with(
        ctrl.ltfs_mount_point, device_path="/dev/fossilsafe-drive-sg", timeout=60
    )

    assert [c.args[0][0] for c in ctrl.command_runner.run.call_args_list[-2:]] == ["sg_turs", "ltfs"]
    ctrl.command_runner.run.side_effect = None

    # Verify verify_tape_integrity reserves/releases drive and unmounts + unloads
    import hashlib
    import json
    from backend.advanced_restore import AdvancedRestoreEngine
    from backend.catalog_security import sign_catalog
    from backend.drive_reservations import drive_reservations

    mnt = tmp_path / "verify_mnt"
    (mnt / "FOSSILSAFE_CATALOGS").mkdir(parents=True)
    payload = b"verify-payload"
    (mnt / "job_1").mkdir()
    (mnt / "job_1" / "f.bin").write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    cat_old = {
        "job_id": 1,
        "tape_barcode": "HDA044L6",
        "created_at": "2026-12-15T10:00:00Z",
        "files": [{"file_path_on_tape": "job_1/f.bin", "checksum": "0" * 64}],
    }
    cat_new = {
        "job_id": 2,
        "tape_barcode": "HDA044L6",
        "created_at": "2026-12-15T12:00:00Z",
        "files": [{"file_path_on_tape": "job_1/f.bin", "checksum": digest}],
    }
    (mnt / "FOSSILSAFE_CATALOGS" / "job_1.json").write_text(json.dumps(sign_catalog(cat_old)))
    (mnt / "FOSSILSAFE_CATALOGS" / "job_2.json").write_text(json.dumps(sign_catalog(cat_new)))

    mock_ctrl = MagicMock()
    mock_ctrl.mount_ltfs.return_value = str(mnt)
    engine = AdvancedRestoreEngine(db=MagicMock(), tape_controller=mock_ctrl, socketio=MagicMock())
    res = engine.verify_tape_integrity("HDA044L6")
    assert res["status"] == "completed", res
    assert res["files_verified"] == 1
    assert res["files_failed"] == 0
    mock_ctrl.unmount_ltfs.assert_called_once_with(str(mnt), 0)
    mock_ctrl.unload_tape.assert_called_once_with(drive=0)
    assert drive_reservations.get_reservation(0) is None


def test_webhook_column_whitelist_and_route_validation(tmp_path):
    from datetime import datetime, timedelta
    from flask import Flask
    import backend.auth as auth_mod
    from backend.database import Database
    from backend.routes.webhooks import webhooks_bp

    db = Database(str(tmp_path / "wh.db"))
    orig_mgr = auth_mod._auth_manager
    try:
        db.execute(
            "INSERT INTO webhooks (url, name, event_types, secret, is_active) VALUES (?, ?, ?, ?, ?)",
            ("https://example.com/hook", "primary", "JOB_COMPLETE", "sec", 1),
        )
        db.commit()
        wid = db.execute("SELECT id FROM webhooks WHERE name = ?", ("primary",)).fetchone()["id"]

        with pytest.raises(ValueError):
            db.update_webhook(wid, {"name = 'x' WHERE 1=1 --": "bad"})

        assert db.update_webhook(wid, {"name": "updated", "is_active": 0}) is True
        row = db.execute("SELECT name, is_active FROM webhooks WHERE id = ?", (wid,)).fetchone()
        assert row["name"] == "updated"
        assert row["is_active"] == 0

        fake_mgr = MagicMock()
        fake_mgr.validate_session.return_value = auth_mod.Session(
            "tok", 1, "admin", True, datetime.now(), datetime.now() + timedelta(hours=1)
        )
        fake_mgr.get_user_by_id.return_value = MagicMock(totp_secret=None)
        auth_mod._auth_manager = fake_mgr

        app = Flask(__name__)
        app.db = db
        app.config["db"] = db
        app.register_blueprint(webhooks_bp)
        client = app.test_client()

        resp = client.patch(
            f"/api/webhooks/{wid}",
            json={"evil_col": "x"},
            headers={"Authorization": "Bearer tok"},
        )
        assert resp.status_code == 400
    finally:
        auth_mod._auth_manager = orig_mgr
        db.close()


def test_add_tape_preserves_worm_lock_and_pool_rolls_back(tmp_path):
    from backend.database import Database

    db = Database(str(tmp_path / "tapes.db"))
    try:
        db.add_tape("WORM01L6", slot=1, alias="Archive-A")
        conn = db._get_conn()
        conn.execute(
            "UPDATE tapes SET worm_lock = 1, used_bytes = 4096, ltfs_formatted = 1 WHERE barcode = ?",
            ("WORM01L6",),
        )
        conn.commit()
        db.pool.return_connection(conn)

        # Re-adding the same barcode in another slot must preserve lock and usage metadata
        db.add_tape("WORM01L6", slot=4)
        tape = db.get_tape("WORM01L6")
        assert tape["slot"] == 4
        assert tape["worm_lock"] == 1
        assert tape["used_bytes"] == 4096
        assert tape["ltfs_formatted"] == 1

        # Returning a connection with an uncommitted transaction rolls it back
        c2 = db.pool.get_connection()
        c2.execute("UPDATE tapes SET used_bytes = 999999 WHERE barcode = ?", ("WORM01L6",))
        assert c2.in_transaction
        db.pool.return_connection(c2)

        assert db.get_tape("WORM01L6")["used_bytes"] == 4096
    finally:
        db.close()


def test_session_validation_enforces_2fa_role_and_invalidation(tmp_path):
    from backend.auth import AuthManager
    from backend.database import Database

    db = Database(str(tmp_path / "auth.db"))
    try:
        mgr = AuthManager(db)
        uid = mgr.create_user("alice", "StrongPass!1", role="operator")
        assert uid is not None

        tok_pending = mgr.login("alice", "StrongPass!1", has_2fa=False)
        assert tok_pending is not None
        assert mgr.validate_session(tok_pending).role == "operator"

        # Enable 2FA on user: pre-2FA session must be rejected unless explicitly allowed
        db.execute("UPDATE users SET totp_secret = ? WHERE id = ?", ("JBSWY3DPEHPK3PXP", uid))
        db.commit()
        assert mgr.validate_session(tok_pending) is None
        assert mgr.validate_session(tok_pending, allow_pending_2fa=True) is not None

        tok_full = mgr.login("alice", "StrongPass!1", has_2fa=True)
        assert mgr.validate_session(tok_full).has_2fa is True

        # Role update revokes prior sessions; newly issued session reflects new role
        assert mgr.update_user(uid, role="admin") is True
        assert mgr.validate_session(tok_full) is None
        tok_admin = mgr.login("alice", "StrongPass!1", has_2fa=True)
        assert mgr.validate_session(tok_admin).role == "admin"

        # Password change revokes active sessions
        assert mgr.change_password(uid, "NewStrongPass!2") is True
        assert mgr.validate_session(tok_admin) is None

        # Deactivating user rejects and purges any remaining session rows
        tok_relogin = mgr.login("alice", "NewStrongPass!2", has_2fa=True)
        db.execute("UPDATE users SET is_active = 0 WHERE id = ?", (uid,))
        db.commit()
        assert mgr.validate_session(tok_relogin) is None
        assert db.execute("SELECT COUNT(*) AS c FROM sessions WHERE token = ?", (tok_relogin,)).fetchone()["c"] == 0
    finally:
        db.close()


def test_verify_catalog_pins_local_key_by_default(tmp_path, monkeypatch):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    import base64
    import hashlib
    import backend.catalog_security as cs

    priv_dir = tmp_path / "etc_keys"
    pub_dir = tmp_path / "data_keys"
    priv_dir.mkdir()
    pub_dir.mkdir()
    monkeypatch.setattr(cs, "_resolve_key_paths", lambda: (priv_dir, priv_dir / "appliance.key", pub_dir / "appliance.pub"))
    cs.ensure_keypair()

    # Craft a catalog signed with a rogue third-party keypair
    rogue_priv = Ed25519PrivateKey.generate()
    rogue_pub_pem = rogue_priv.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()
    body = {"job_id": 99, "tape_barcode": "ROGUE1L6", "files": []}
    payload_hash = hashlib.sha256(json.dumps(body, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    sig_b64 = base64.b64encode(rogue_priv.sign(payload_hash.encode())).decode()
    rogue_catalog = {
        **body,
        "security": {
            "catalog_hash": f"sha256:{payload_hash}",
            "signature": sig_b64,
            "signing_key_id": "rogue",
            "public_key": rogue_pub_pem,
            "chain_of_trust": {},
        },
    }

    ok_default, msg_default = cs.verify_catalog(rogue_catalog)
    assert ok_default is False
    assert "untrusted" in msg_default.lower()

    ok_ext, _ = cs.verify_catalog(rogue_catalog, allow_external=True)
    assert ok_ext is True


def test_local_path_validation_blocks_symlinks_data_dir_and_estimate_size_rbac(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from flask import Flask
    import backend.auth as auth_mod
    import backend.config_store as cfg_store
    from backend.routes.files import files_bp
    from backend.utils.validation import validate_local_path

    data_dir = tmp_path / "app_data"
    data_dir.mkdir()
    monkeypatch.setattr(cfg_store, "get_data_dir", lambda: str(data_dir))

    ok_data, _ = validate_local_path(str(data_dir / "lto_backup.db"))
    assert ok_data is False

    ok_opt, _ = validate_local_path("/opt/fossilsafe/backend/auth.py")
    assert ok_opt is False

    safe_root = tmp_path / "shares"
    safe_root.mkdir()
    escape_link = safe_root / "escape"
    escape_link.symlink_to("/opt/fossilsafe/secret")
    ok_sym, _ = validate_local_path(str(escape_link))
    assert ok_sym is False

    fake_mgr = MagicMock()
    orig_mgr = auth_mod._auth_manager
    auth_mod._auth_manager = fake_mgr
    try:
        app = Flask(__name__)
        app.register_blueprint(files_bp)
        client = app.test_client()

        # Viewer must be rejected from estimate-size
        fake_mgr.validate_session.return_value = auth_mod.Session(
            "tok_v", 1, "viewer", True, datetime.now(), datetime.now() + timedelta(hours=1)
        )
        fake_mgr.get_user_by_id.return_value = MagicMock(totp_secret=None)
        r_viewer = client.post("/api/files/estimate-size", json={"path": str(safe_root)}, headers={"Authorization": "Bearer tok_v"})
        assert r_viewer.status_code == 403

        # Operator cannot probe blocked system paths
        fake_mgr.validate_session.return_value = auth_mod.Session(
            "tok_op", 2, "operator", True, datetime.now(), datetime.now() + timedelta(hours=1)
        )
        r_sys = client.post("/api/files/estimate-size", json={"path": "/etc/hostname"}, headers={"Authorization": "Bearer tok_op"})
        assert r_sys.status_code == 403
    finally:
        auth_mod._auth_manager = orig_mgr


def test_ssrf_redirects_nfs_options_and_secret_redaction(monkeypatch):
    import sys
    import urllib.error
    for mod_name in ("rich", "rich.console", "rich.table", "rich.panel", "rich.live", "rich.theme"):
        monkeypatch.setitem(sys.modules, mod_name, MagicMock())
    from backend.lto_backend_main import _redact_sensitive_dict
    from backend.notifications.webhook_notifier import WebhookNotifier
    from backend.services.webhook_service import WebhookService
    from backend.sources.nfs_source import validate_nfs_server

    with patch("backend.utils.validation.validate_webhook_url", return_value=(True, None)), \
         patch("backend.services.webhook_service.requests.post") as mock_post:
        mock_post.return_value = MagicMock(status_code=200)
        svc = WebhookService(db=MagicMock())
        svc._send_to_webhook({"url": "https://hooks.example.com/a", "secret": "s"}, b'{"ok":true}')
        assert mock_post.call_args.kwargs.get("allow_redirects") is False

    notifier = WebhookNotifier({"enabled": True, "webhook_url": "https://hooks.example.com/b", "webhook_type": "generic"})
    with patch("backend.utils.validation.validate_webhook_url", return_value=(True, None)), \
         patch("urllib.request.build_opener") as mock_opener:
        opener_inst = MagicMock()
        opener_inst.open.side_effect = urllib.error.HTTPError(
            "http://169.254.169.254/", 302, "Webhook redirects are disabled for security", {}, None
        )
        mock_opener.return_value = opener_inst
        ok, msg = notifier.send("TEST", {})
        assert ok is False
        assert "302" in msg

    ok_nfs, _ = validate_nfs_server("-oProxyCommand=id")
    assert ok_nfs is False

    redacted = _redact_sensitive_dict({
        "api_key": "topsecret",
        "nested": {"client_secret": "oidc-sec", "safe_flag": True},
        "items": [{"password": "pw", "host": "nas"}],
    })
    assert redacted["api_key"] == "********"
    assert redacted["nested"]["client_secret"] == "********"
    assert redacted["nested"]["safe_flag"] is True
    assert redacted["items"][0]["password"] == "********"
    assert redacted["items"][0]["host"] == "nas"


def test_tape_controller_mtx_errors_multidrive_and_dump_unload(tmp_path):
    from backend.tape_controller import TapeLibraryController, TapeLoadError, HardwareError

    runner = MagicMock()
    ctrl = TapeLibraryController(
        device=["/dev/nst0", "/dev/nst1"],
        changer="/dev/sg2",
        config={"drive_sg_devices": ["/dev/sg0", "/dev/sg1"]},
        command_runner=runner,
    )

    # Non-zero mtx return code must propagate (never short-circuit on result.returncode == 0 omission)
    runner.run.return_value = MagicMock(returncode=1, stdout="", stderr="Drive 0 Full", timed_out=False)
    with patch.object(ctrl, "_ensure_valid_changer"), \
         patch.object(ctrl, "_resolve_mtx_path", return_value="mtx"), \
         patch.object(ctrl, "_wait_for_hardware_cooldown"), \
         patch.object(ctrl, "_refresh_inventory_cache"), \
         patch.object(ctrl, "get_drive_status", return_value={"in_use": False}), \
         patch.object(ctrl, "scan_barcodes", return_value=[{"barcode": "TAPE01L6", "slot": 1}]), \
         patch.object(ctrl, "_confirm_drive_loaded", return_value=False):
        with pytest.raises(TapeLoadError):
            ctrl.load_tape("TAPE01L6", drive=0)

    # wipe_tape(drive=1) and mount_ltfs(drive=1) must target drive 1 device and sg1
    with patch.object(ctrl, "_get_mounted_tape", return_value="TAPE02L6"), \
         patch.object(ctrl, "run_mt_command", return_value=MagicMock(returncode=0)) as mock_mt:
        assert ctrl.wipe_tape("TAPE02L6", drive=1, mode="quick") is True
        mock_mt.assert_any_call(["rewind"], timeout_key="mt_status", drive=1)
        mock_mt.assert_any_call(["weof"], timeout_key="mt_status", drive=1)

    with patch.object(ctrl, "_is_ltfs_mounted", return_value=False), \
         patch.object(ctrl, "_get_mounted_tape", return_value="TAPE02L6"), \
         patch.object(ctrl, "_find_fusermount", return_value="/bin/fusermount"), \
         patch.object(ctrl, "_get_device_sg", return_value="/dev/sg1") as mock_sg, \
         patch.object(ctrl, "_wait_for_ltfs_daemon_exit", return_value=True), \
         patch("backend.tape_controller.os.path.exists", return_value=True), \
         patch("backend.tape_controller.os.path.realpath", side_effect=lambda p: p), \
         patch("backend.tape_controller.os.makedirs"), \
         patch("backend.tape_controller.time.sleep"):
        runner.run.return_value = MagicMock(returncode=0, stdout="", stderr="", timed_out=False)
        ctrl.mount_ltfs(barcode="TAPE02L6", drive=1)
        mock_sg.assert_called_with(1)
        ltfs_cmd = runner.run.call_args[0][0]
        assert any("devname=/dev/sg1" in str(arg) for arg in ltfs_cmd), ltfs_cmd

    # dump_tape must raise HardwareError on non-zero tar and unload the tape in finally
    runner.run.return_value = MagicMock(returncode=2, stdout="", stderr="tar: Not a tar archive", timed_out=False)
    with patch.object(ctrl, "_get_mounted_tape", return_value=None), \
         patch.object(ctrl, "load_tape"), \
         patch.object(ctrl, "run_mt_command"), \
         patch.object(ctrl, "unload_tape") as mock_unload:
        with pytest.raises(HardwareError):
            ctrl.dump_tape("TAPE02L6", str(tmp_path / "dump_out"), drive=1)
        mock_unload.assert_called_once_with(drive=1)


def test_drive_reservations_library_scoping_and_format_guards():
    from datetime import datetime, timedelta
    from flask import Flask
    import backend.auth as auth_mod
    from backend.drive_reservations import DriveReservationManager
    from backend.routes.tapes import tapes_bp

    mgr = DriveReservationManager()
    assert mgr.acquire(0, "backup", 101, library_id="libA") == (True, None)
    assert mgr.acquire(0, "backup", 102, library_id="libB") == (True, None)
    busy_ok, _ = mgr.acquire(0, "format", 103, library_id="libA")
    assert busy_ok is False
    assert mgr.get_reservation(0, library_id="default") is None
    assert mgr.get_reservation(0, library_id="libA")["owner_id"] == 101
    mgr.release(0, 101, library_id="libA")
    mgr.release(0, 102, library_id="libB")

    from backend.drive_reservations import drive_reservations
    fake_mgr = MagicMock()
    fake_mgr.validate_session.return_value = auth_mod.Session(
        "tok", 1, "admin", True, datetime.now(), datetime.now() + timedelta(hours=1)
    )
    fake_mgr.get_user_by_id.return_value = MagicMock(totp_secret=None)
    orig_mgr = auth_mod._auth_manager
    auth_mod._auth_manager = fake_mgr
    try:
        app = Flask(__name__)
        db = MagicMock()
        db.get_tape.return_value = {"barcode": "TAPE01L6", "is_cleaning_tape": 0}
        db.is_tape_locked.return_value = False
        app.db = db
        app.tape_controller = MagicMock()
        app.job_service = MagicMock()
        app.register_blueprint(tapes_bp)
        client = app.test_client()
        hdrs = {"Authorization": "Bearer tok"}

        r_noconf = client.post("/api/tapes/TAPE01L6/format", json={}, headers=hdrs)
        assert r_noconf.status_code == 400

        assert drive_reservations.acquire(0, "backup", 555, library_id="default")[0] is True
        try:
            r_busy = client.post(
                "/api/tapes/TAPE01L6/format",
                json={"confirmation": "TAPE01L6"},
                headers=hdrs,
            )
            assert r_busy.status_code == 409
        finally:
            drive_reservations.release(0, 555, library_id="default")
    finally:
        auth_mod._auth_manager = orig_mgr


def test_scheduler_cron_alias_lock_and_encryption_forwarding(tmp_path):
    from backend.database import Database
    from backend.scheduler import BackupScheduler

    db = Database(str(tmp_path / "sched.db"))
    try:
        engine = MagicMock()
        engine.preflight_check.return_value = (True, [])
        sched = BackupScheduler(db, engine)

        # _add_schedule_job supports 'cron' alias
        sched._add_schedule_job({"id": 7, "cron": "0 0 2 * * *"})
        assert 7 in sched._loaded_schedules
        sched.scheduler.remove_all_jobs()

        sid = db.create_schedule("nightly", "src1", "0 0 2 * * *", ["TAPE1"], verify=False)
        db.execute("UPDATE schedules SET encryption = ? WHERE id = ?", ("software", sid))
        db.commit()

        # Prevent duplicate execution when active job already exists for schedule_id
        existing_jid = db.create_job("active", source_id="src1", tapes=["TAPE1"], schedule_id=sid)
        db.update_job_status(existing_jid, "running")
        sched._execute_scheduled_backup(sid)
        assert len(db.get_all_jobs()) == 1

        # Once previous job completes, next run forwards encryption='software' & verify=False
        db.update_job_status(existing_jid, "completed")
        with patch("threading.Thread"):
            sched._execute_scheduled_backup(sid)
        jobs = db.get_all_jobs()
        assert len(jobs) == 2
        newest = max(jobs, key=lambda j: j["id"])
        assert newest["encryption"] == "software"
        assert newest["verify"] in (0, False)
    finally:
        db.close()


def test_database_audit_concurrency_schedules_left_join_and_fts(tmp_path):
    import threading
    from backend.database import Database

    db = Database(str(tmp_path / "db2.db"))
    try:
        # Concurrent add_audit_log threads must maintain a valid hash chain
        errors = []
        def writer(idx):
            try:
                for n in range(5):
                    db.add_audit_log("TEST_EVENT", username=f"u{idx}", message=f"m{n}")
            except Exception as exc:
                errors.append(exc)
            finally:
                db.release_connection()

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors
        assert db.verify_audit_chain()["valid"] is True

        # create_schedule & add_schedule accept None source_config without smb_path NOT NULL failure
        s1 = db.create_schedule("s1", "src1", "0 0 * * *", ["T1"], source_config=None)
        s2 = db.add_schedule({"name": "s2", "cron": "0 1 * * *", "tapes": ["T1"], "source_config": None})
        assert s1 > 0 and s2 > 0

        # search_files uses LEFT JOIN so rebuilt rows with missing jobs rows remain searchable
        db.add_tape("TX9", 1)
        db.add_archived_file(job_id=99999, tape_barcode="TX9", file_path="/data/orphan.bin", file_size=12, checksum="aa", file_path_on_tape="orphan.bin")
        hits = db.search_files("orphan.bin")
        assert len(hits) == 1
        db.rebuild_fts_index()

        # update_job_status accepts error and metadata without TypeError
        jid = db.create_job("j_stat", source_path=str(tmp_path), tapes=["TX9"])
        db.update_job_status(jid, "failed", error="boom", metadata={"k": "v"})
        assert db.get_job(jid)["status"] == "failed"
    finally:
        db.close()


def test_verification_service_detects_checksum_mismatch_and_missing_file(tmp_path):
    import hashlib
    from backend.database import Database
    from backend.drive_reservations import drive_reservations
    from backend.services.verification_service import VerificationService

    db = Database(str(tmp_path / "ver.db"))
    try:
        mnt = tmp_path / "mnt"
        mnt.mkdir()
        (mnt / "good.txt").write_bytes(b"ok")
        (mnt / "corrupt.txt").write_bytes(b"tampered")

        db.add_tape("TV1", 1)
        jid = db.create_job("src", source_path=str(tmp_path), tapes=["TV1"])
        db.add_archived_file(jid, "TV1", "/good.txt", 2, checksum=hashlib.sha256(b"ok").hexdigest(), file_path_on_tape="good.txt")
        db.add_archived_file(jid, "TV1", "/corrupt.txt", 4, checksum=hashlib.sha256(b"orig").hexdigest(), file_path_on_tape="corrupt.txt")
        db.add_archived_file(jid, "TV1", "/missing.txt", 4, checksum="deadbeef", file_path_on_tape="missing.txt")

        ctrl = MagicMock()
        ctrl.mount_ltfs.return_value = str(mnt)
        svc = VerificationService(db, ctrl)
        report = svc._verify_single_tape(jid, "TV1")
        assert report["files_failed"] == 2
        assert len(report["failure_details"]) == 2
        ctrl.unmount_ltfs.assert_called_once_with(str(mnt), 0)
        ctrl.unload_tape.assert_called_once()
        assert drive_reservations.get_reservation(0) is None
    finally:
        db.close()


def test_tape_reclaim_validation_and_job_creation(tmp_path):
    from backend.database import Database
    from backend.exceptions import ComplianceError
    from backend.services.tape_reclaim_service import TapeReclaimService

    db = Database(str(tmp_path / "rec.db"))
    try:
        db.add_tape("SRC1", 1)
        db.add_tape("WORM1", 2)
        db.execute("UPDATE tapes SET worm_lock = 1 WHERE barcode = ?", ("WORM1",))
        db.add_tape("DST1", 3)
        db.commit()

        svc = TapeReclaimService(db, MagicMock(), staging_dir=str(tmp_path / "stage"))
        with pytest.raises(ValueError):
            svc.start_reclaim_job(["CLN001CU"], "DST1")
        with pytest.raises(ComplianceError):
            svc.start_reclaim_job(["WORM1"], "DST1")

        with patch("threading.Thread"):
            jid = svc.start_reclaim_job(["SRC1"], "DST1")
        job = db.get_job(jid)
        assert job is not None
        assert job["job_type"] == "reclaim"
    finally:
        db.close()


def test_job_service_cleanup_orphaned_jobs_and_reservations(tmp_path):
    from backend.database import Database
    from backend.services.job_service import JobService

    db = Database(str(tmp_path / "jobs.db"))
    try:
        db.add_tape("TRES1", 1)
        jid = db.create_job("wait_job", source_path=str(tmp_path), tapes=["TRES1"])
        db.update_job_status(jid, "waiting_for_drive")
        db.execute("UPDATE tapes SET status = 'in_use', reserved_by_job = ? WHERE barcode = ?", (jid, "TRES1"))
        db.commit()

        rid = db.create_restore_job([{"id": 1, "file_path": "/a", "tape_barcode": "TRES1"}], str(tmp_path), file_ids=[1])
        db.update_restore_status(rid, "waiting_for_tape")

        fake_engine = MagicMock(active_jobs={})
        svc = JobService(db, fake_engine, MagicMock(), MagicMock(), MagicMock(), MagicMock())
        svc.cleanup_orphaned_jobs()

        assert db.get_job(jid)["status"] == "failed"
        assert db.get_tape("TRES1")["reserved_by_job"] is None
        assert db.get_restore_job(rid)["status"] == "failed"
    finally:
        db.close()


def test_catalog_rebuild_encryption_atomicity_and_external_dedup(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    from backend.catalog_security import sign_catalog
    from backend.catalog_rebuild import CatalogRebuildEngine
    from backend.database import Database
    from backend.external_catalog_backup import ExternalCatalogBackup

    db = Database(str(tmp_path / "cat.db"))
    try:
        eng = CatalogRebuildEngine(db, MagicMock())
        eng.discovered_catalogs = [{
            "backup_set_id": "bs_enc",
            "job_id": 12,
            "tape_barcode": "TENC01",
            "sources": ["/src"],
            "encryption": {"enabled": True},
            "_trust_level": "trusted",
            "files": [{"file_path": "/src/sec.bin", "file_size": 10, "checksum": "abc", "file_path_on_tape": "sec.bin"}],
        }]
        # Exercise the actual trust boundary instead of trusting a fixture flag.
        fixture = eng.discovered_catalogs[0]
        assert eng.import_to_database() == 0
        fixture.pop('_trust_level')
        eng.discovered_catalogs = [sign_catalog(fixture)]
        assert eng.import_to_database() == 1
        row = db.execute("SELECT is_encrypted FROM archived_files WHERE tape_barcode = ?", ("TENC01",)).fetchone()
        assert row["is_encrypted"] == 1

        ext = ExternalCatalogBackup(db, MagicMock())
        payload = {
            "backup_sets": [{
                "backup_set_id": "bs_ext",
                "sources": ["/src2"],
                "snapshots": [],
                "files": [{"job_id": 22, "tape_barcode": "TEXT1", "path": "/src2/a.txt", "file_path_on_tape": "a.txt", "size": 5, "checksum": "c1"}],
            }]
        }
        ok1, _ = ext.import_external_catalog(payload)
        ok2, _ = ext.import_external_catalog(payload)
        assert ok1 is True and ok2 is True
        cnt = db.execute("SELECT COUNT(*) AS c FROM archived_files WHERE tape_barcode = ?", ("TEXT1",)).fetchone()["c"]
        assert cnt == 1
    finally:
        db.close()


def test_verify_tape_integrity_encrypted_compressed_payload(tmp_path, monkeypatch):
    import hashlib
    import subprocess
    import backend.catalog_security as cs
    from backend.advanced_restore import AdvancedRestoreEngine
    from backend.utils.encryption import EncryptionManager

    keys_dir = tmp_path / "keys"
    keys_dir.mkdir()
    monkeypatch.setattr(cs, "_resolve_key_paths", lambda: (keys_dir, keys_dir / "appliance.key", keys_dir / "appliance.pub"))
    cs.ensure_keypair()

    raw = b"encrypted compressed tape payload " * 10
    raw_hash = hashlib.sha256(raw).hexdigest()
    src_raw = tmp_path / "plain.bin"
    src_gz = tmp_path / "plain.bin.gz"
    src_raw.write_bytes(raw)
    subprocess.run(["gzip", "-c", str(src_raw)], stdout=open(src_gz, "wb"), check=True)

    mnt = tmp_path / "enc_mnt"
    (mnt / "FOSSILSAFE_CATALOGS").mkdir(parents=True)
    (mnt / "job_5").mkdir()
    key, salt = EncryptionManager.derive_key("tape-pass-123")
    EncryptionManager(key, salt=salt).encrypt_file(str(src_gz), str(mnt / "job_5" / "secret.bin"))

    cat = cs.sign_catalog({
        "job_id": 5,
        "tape_barcode": "TENC99",
        "compression": "gzip",
        "created_at": "2026-12-15T12:00:00Z",
        "files": [{"file_path_on_tape": "job_5/secret.bin", "checksum": raw_hash}],
    })
    (mnt / "FOSSILSAFE_CATALOGS" / "job_5.json").write_text(json.dumps(cat))

    mock_ctrl = MagicMock()
    mock_ctrl.mount_ltfs.return_value = str(mnt)
    engine = AdvancedRestoreEngine(db=MagicMock(), tape_controller=mock_ctrl, socketio=MagicMock())
    res = engine.verify_tape_integrity("TENC99", encryption_password="tape-pass-123")
    assert res["status"] == "completed", res
    assert res["files_verified"] == 1
    assert res["files_failed"] == 0
    mock_ctrl.load_tape.assert_called_once_with("TENC99", 0)
    mock_ctrl.unmount_ltfs.assert_called_once_with(str(mnt), 0)
    mock_ctrl.unload_tape.assert_called_once_with(drive=0)


def test_is_cleaning_barcode_detects_cln_and_cu():
    from backend.tape_controller import is_cleaning_barcode

    assert is_cleaning_barcode("CLN119CU") is True
    assert is_cleaning_barcode("cln001") is True
    assert is_cleaning_barcode("ABC123CU") is True
    assert is_cleaning_barcode("HDA044L6") is False
    assert is_cleaning_barcode("") is False
    assert is_cleaning_barcode(None) is False


def test_encryption_v2_aad_prevents_reorder_truncation_and_keeps_v1_compat(tmp_path):
    import io
    import os
    from cryptography.exceptions import InvalidTag
    import backend.utils.encryption as enc_mod
    from backend.utils.encryption import EncryptionManager, HEADER_v1, HEADER_v2, NONCE_SIZE

    key, salt = EncryptionManager.derive_key("secret-pass")
    mgr = EncryptionManager(key, salt=salt)
    plain = (b"A" * 1024 * 1024) + (b"B" * 2048)

    ct_path = tmp_path / "payload_v2.enc"
    src_path = tmp_path / "payload.bin"
    src_path.write_bytes(plain)
    mgr.encrypt_file(str(src_path), str(ct_path))
    raw_v2 = ct_path.read_bytes()
    assert raw_v2.startswith(HEADER_v2)
    assert EncryptionManager.read_salt(str(ct_path)) == salt

    out_path = tmp_path / "payload.dec"
    mgr.decrypt_file(str(ct_path), str(out_path))
    assert out_path.read_bytes() == plain

    # Parse v2 frames: [HEADER_v2(8)][SALT(16)] then [len(4)][nonce(12)][ct]
    pos = len(HEADER_v2) + len(salt)
    frames = []
    while pos < len(raw_v2):
        clen = int.from_bytes(raw_v2[pos:pos + 4], "big")
        pos += 4
        frame = raw_v2[pos - 4:pos + NONCE_SIZE + clen]
        frames.append(frame)
        pos += NONCE_SIZE + clen
    assert len(frames) == 2

    # Truncating final chunk must fail AAD verification
    truncated = raw_v2[:len(HEADER_v2) + len(salt)] + frames[0]
    with pytest.raises(InvalidTag):
        mgr.decrypt_stream(io.BytesIO(truncated), io.BytesIO())

    # Swapping chunks must fail AAD chunk_index verification
    reordered = raw_v2[:len(HEADER_v2) + len(salt)] + frames[1] + frames[0]
    with pytest.raises(InvalidTag):
        mgr.decrypt_stream(io.BytesIO(reordered), io.BytesIO())

    # Legacy HEADER_v1 stream still decrypts
    nonce = os.urandom(NONCE_SIZE)
    legacy_ct = mgr.aesgcm.encrypt(nonce, b"legacy-v1-data", None)
    legacy_blob = HEADER_v1 + salt + len(legacy_ct).to_bytes(4, "big") + nonce + legacy_ct
    legacy_path = tmp_path / "legacy.enc"
    legacy_path.write_bytes(legacy_blob)
    assert EncryptionManager.read_salt(str(legacy_path)) == salt
    dec_buf = io.BytesIO()
    mgr.decrypt_stream(io.BytesIO(legacy_blob), dec_buf)
    assert dec_buf.getvalue() == b"legacy-v1-data"


def test_upload_chunk_rejects_overflow_and_prunes_expired(tmp_path):
    from datetime import datetime, timedelta
    from flask import Flask
    import io
    import backend.auth as auth_mod
    from backend.database import Database
    import backend.routes.uploads as uploads_mod

    db = Database(str(tmp_path / "uploads.db"))
    orig_mgr = auth_mod._auth_manager
    mgr = auth_mod.init_auth(db)
    admin_sess = auth_mod.Session("tok_u", 1, "admin", True, datetime.now(), datetime.now() + timedelta(hours=1))
    mgr.validate_session = lambda tok: admin_sess if tok == "tok_u" else None

    app = Flask(__name__)
    app.db = db
    app.config["db"] = db
    app.config["DATA_DIR"] = str(tmp_path)
    app.register_blueprint(uploads_mod.uploads_bp)
    uploads_mod._upload_sessions.clear()

    # Pre-seed expired session with directory
    stale_dir = tmp_path / "staging" / "sessions" / "stale-1"
    stale_dir.mkdir(parents=True)
    uploads_mod._upload_sessions["stale-1"] = {
        "id": "stale-1",
        "filename": "old.bin",
        "total_size": 10,
        "created_at": 1.0,
        "last_activity": 1.0,
        "path": str(stale_dir / "old.bin"),
        "chunks_received": 0,
    }

    try:
        client = app.test_client()
        hdrs = {"Authorization": "Bearer tok_u"}
        res = client.post("/api/uploads/session", json={"filename": "clip.bin", "total_size": 5}, headers=hdrs)
        assert res.status_code == 200
        assert "stale-1" not in uploads_mod._upload_sessions
        assert not stale_dir.exists()
        sid = res.get_json()["data"]["session_id"]

        bad = client.post(
            f"/api/uploads/chunk/{sid}",
            data={"offset": "0", "chunk": (io.BytesIO(b"123456"), "clip.bin")},
            content_type="multipart/form-data",
            headers=hdrs,
        )
        assert bad.status_code == 413
    finally:
        uploads_mod._upload_sessions.clear()
        auth_mod._auth_manager = orig_mgr


def test_runner_chaos_and_no_mutating_timeout_retry(monkeypatch):
    import subprocess
    from backend.tape.runner import TapeCommandRunner, CommandResult

    calls = {"n": 0}

    class _Chaos:
        def maybe_fail(self, command):
            calls["n"] += 1
            return CommandResult(
                command=command,
                stdout="",
                stderr="simulated busy",
                returncode=1,
                duration=0.01,
                timed_out=True,
                error_type="timeout",
                error_message="timed out",
            )

    monkeypatch.setattr("backend.tape.runner.chaos_injector", _Chaos())
    runner = TapeCommandRunner()
    res = runner.run(["mtx", "-f", "/dev/sg1", "load", "1", "0"], name="mtx_load", allow_retry=True)
    assert res.timed_out is True
    assert calls["n"] == 1

    # Also test real subprocess TimeoutExpired on mtx_unload does not retry
    class _NoChaos:
        def maybe_fail(self, command):
            return None

    monkeypatch.setattr("backend.tape.runner.chaos_injector", _NoChaos())
    sub_calls = {"n": 0}

    def raise_timeout(*args, **kwargs):
        sub_calls["n"] += 1
        raise subprocess.TimeoutExpired(cmd=args[0], timeout=1)

    monkeypatch.setattr("backend.tape.runner.subprocess.run", raise_timeout)
    res2 = runner.run(["mtx", "-f", "/dev/sg1", "unload", "1", "0"], name="mtx_unload", allow_retry=True)
    assert res2.timed_out is True
    assert sub_calls["n"] == 1


def test_log_tape_command_skips_audit_on_routine_status_poll(monkeypatch):
    import backend.lto_backend_main as main_mod

    logged_info = []
    logged_err = []
    monkeypatch.setattr(main_mod, "log_manager", object())
    monkeypatch.setattr(main_mod, "log_info", lambda msg, cat="system", details=None: logged_info.append((msg, cat, details)))
    monkeypatch.setattr(main_mod, "log_error", lambda msg, cat="system", details=None: logged_err.append((msg, cat, details)))

    main_mod._log_tape_command({"command": ["mtx", "-f", "/dev/sg1", "status"], "name": "mtx_status", "returncode": 0, "timed_out": False})
    main_mod._log_tape_command({"command": ["mt", "-f", "/dev/nst0", "status"], "name": "mt_status", "returncode": 0, "timed_out": False})
    assert logged_info == []
    assert logged_err == []

    main_mod._log_tape_command({"command": ["mtx", "-f", "/dev/sg1", "load", "1", "0"], "name": "mtx_load", "returncode": 0, "timed_out": False})
    main_mod._log_tape_command({"command": ["mtx", "-f", "/dev/sg1", "status"], "name": "mtx_status", "returncode": 1, "timed_out": False})
    assert len(logged_info) == 1
    assert len(logged_err) == 1


def test_backup_with_tar_rejects_software_encryption():
    from backend.backup_engine import BackupEngine

    mock_db = MagicMock()
    engine = BackupEngine(db=mock_db, tape_controller=MagicMock(), smb_client=MagicMock(), socketio=MagicMock())
    with pytest.raises(ValueError, match="Software encryption"):
        engine._backup_with_tar(
            job_id=99,
            source_path="/nonexistent",
            tapes=["T1", "T2"],
            credential={},
            drive=0,
            file_list=[],
            compression="none",
            encryption="software",
            encryption_password="pw",
        )


def test_e2e_v2_encrypted_compressed_backup_catalog_rebuild_and_restore(tmp_path, monkeypatch):
    import hashlib
    import backend.catalog_security as cs
    from backend.advanced_restore import AdvancedRestoreEngine
    from backend.backup_engine import BackupEngine
    from backend.catalog_rebuild import CatalogRebuildEngine
    from backend.database import Database
    from backend.utils.encryption import HEADER_v2

    keys_dir = tmp_path / "keys"
    keys_dir.mkdir()
    monkeypatch.setattr(cs, "_resolve_key_paths", lambda: (keys_dir, keys_dir / "appliance.key", keys_dir / "appliance.pub"))
    cs.ensure_keypair()

    src_dir = tmp_path / "src"
    src_dir.mkdir()
    payload = (b"fossilsafe end-to-end hardwareless cycle " * 64)
    expected_sha = hashlib.sha256(payload).hexdigest()
    src_file = src_dir / "clip.mov"
    src_file.write_bytes(payload)

    mnt = tmp_path / "ltfs_mnt"
    mnt.mkdir()

    db = Database(str(tmp_path / "backup.db"))
    try:
        ctrl = MagicMock()
        ctrl.drive_only_mode = False
        ctrl.mount_ltfs.return_value = str(mnt)
        ctrl.get_current_tape.return_value = {"barcode": "T2E2E"}

        eng = BackupEngine(db=db, tape_controller=ctrl, smb_client=MagicMock(), socketio=None)
        job_id = db.create_job(
            "e2e_v2",
            source_path=str(src_dir),
            tapes=["T2E2E"],
            backup_mode="full",
            compression="gzip",
            encryption="software",
            verify=True,
        )
        ok, ret_checksum, _ = eng._backup_single_file(
            job_id=job_id,
            file_info={"path": "clip.mov", "size": len(payload), "checksum": expected_sha},
            smb_path=str(src_dir),
            credentials={},
            mount_point=str(mnt),
            verify=True,
            compression="gzip",
            encryption="software",
            encryption_password="e2e-strong-password",
            source_type="local",
        )
        assert ok is True and ret_checksum == expected_sha
        tape_rel = "clip.mov"
        on_tape = mnt / tape_rel
        assert on_tape.read_bytes().startswith(HEADER_v2)

        db.add_archived_file(
            job_id=job_id,
            tape_barcode="T2E2E",
            file_path=str(src_file),
            file_path_on_tape=tape_rel,
            file_size=len(payload),
            checksum=expected_sha,
            is_encrypted=True,
        )
        eng._write_tape_catalog(
            job_id=job_id,
            manifest={
                "job_id": job_id,
                "backup_set_id": "bs_e2e_v2",
                "sources": [str(src_dir)],
                "generated": "2026-12-16T00:00:00Z",
                "files": [{"path": "clip.mov", "file_path_on_tape": tape_rel, "size": len(payload), "checksum": expected_sha}],
            },
            tape_map={"T2E2E": 1},
            tape_barcode="T2E2E",
            mount_point=str(mnt),
        )
        assert list((mnt / "FOSSILSAFE_CATALOGS").glob(f"job_{job_id}_*.json"))
    finally:
        db.close()

    # Rebuild into a fresh database and restore
    fresh_db = Database(str(tmp_path / "fresh_dr.db"))
    try:
        ctrl2 = MagicMock()
        ctrl2.drive_only_mode = False
        ctrl2.load_and_mount_tape.return_value = (True, str(mnt))
        ctrl2.mount_ltfs.return_value = str(mnt)
        ctrl2.get_current_tape.return_value = {"barcode": "T2E2E"}

        rebuilder = CatalogRebuildEngine(fresh_db, ctrl2)
        summary = rebuilder.rebuild_from_tapes(["T2E2E"])
        assert summary["catalogs_found"] == 1
        assert rebuilder.import_to_database() == 1

        rebuilt_files = fresh_db.search_archived_files(None, job_id=job_id)
        assert len(rebuilt_files) == 1
        assert rebuilt_files[0]["is_encrypted"] == 1
        assert (rebuilt_files[0].get("compression") or "gzip") == "gzip"

        dest = tmp_path / "restored"
        r_eng = AdvancedRestoreEngine(fresh_db, ctrl2, None)
        rid = fresh_db.create_restore_job(
            files=[{"id": rebuilt_files[0]["id"]}],
            destination=str(dest),
            file_ids=[rebuilt_files[0]["id"]],
            metadata={"allow_overwrite": True, "encryption_password": "e2e-strong-password"},
        )
        assert r_eng.execute_restore_with_prompts(rid, simulation_mode=False) is True
        restored_files = list(dest.rglob("clip.mov"))
        assert len(restored_files) == 1
        assert hashlib.sha256(restored_files[0].read_bytes()).hexdigest() == expected_sha
    finally:
        fresh_db.close()


def test_auth_cookie_lifecycle_login_me_logout(tmp_path):
    from flask import Flask
    import backend.auth as auth_mod
    from backend.database import Database
    from backend.routes.auth import auth_bp

    db = Database(str(tmp_path / "auth_cookie.db"))
    orig_mgr = auth_mod._auth_manager
    mgr = auth_mod.init_auth(db)
    try:
        mgr.create_user("cookie_admin", "CookiePass!99", role="admin")
        app = Flask(__name__)
        app.db = db
        app.config["db"] = db
        app.register_blueprint(auth_bp)

        client = app.test_client()
        login_res = client.post("/api/auth/login", json={"username": "cookie_admin", "password": "CookiePass!99"})
        assert login_res.status_code == 200, login_res.get_json()
        set_cookie = "\n".join(login_res.headers.getlist("Set-Cookie"))
        assert "session_token=" in set_cookie
        assert "HttpOnly" in set_cookie
        assert "SameSite=Lax" in set_cookie

        me_res = client.get("/api/auth/me")
        assert me_res.status_code == 200
        assert me_res.get_json()["data"]["username"] == "cookie_admin"

        out_res = client.post("/api/auth/logout")
        assert out_res.status_code == 200
        cleared = "\n".join(out_res.headers.getlist("Set-Cookie"))
        assert "session_token=;" in cleared or "Max-Age=0" in cleared

        after_res = client.get("/api/auth/me")
        assert after_res.status_code == 401
    finally:
        auth_mod._auth_manager = orig_mgr
        db.close()


def test_tape_controller_multidrive_recovery_calibration_and_drive_export(tmp_path):
    import time
    from datetime import datetime, timedelta
    from flask import Flask
    import backend.auth as auth_mod
    from backend.database import Database
    from backend.routes.tapes import tapes_bp
    from backend.services.job_service import JobService
    from backend.tape_controller import CalibrationError, TapeLibraryController

    ctrl = TapeLibraryController(
        device={0: "/dev/nst0", 1: "/dev/nst1"},
        changer="/dev/sg9",
        config={},
        state={"tape": {"drive_mapping": {0: "/dev/wrong0"}}},
    )
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "backend.tape_controller.get_devices",
            lambda cfg, st: ({"drive_nst": "/dev/wrong_auto", "changer_sg": "/dev/wrong_sg", "drive_sg": None}, {}),
        )
        ctrl._resolve_devices()
    assert ctrl.drive_devices == {0: "/dev/nst0", 1: "/dev/nst1"}
    assert ctrl.changer == "/dev/sg9"

    # recover_state_on_startup probes every configured drive
    ctrl.get_drive_status = MagicMock(side_effect=lambda drive=0: {"loaded_tape": f"T{drive}", "in_use": True})
    ctrl._busy_operations = 2
    ctrl.recover_state_on_startup()
    assert ctrl._busy_operations == 0
    ctrl.get_drive_status.assert_any_call(drive=0)
    ctrl.get_drive_status.assert_any_call(drive=1)
    assert ctrl._get_mounted_tape(0) == "T0"
    assert ctrl._get_mounted_tape(1) == "T1"

    # identify_drive_mapping resolves barcode slot instead of -1
    ctrl.scan_barcodes = MagicMock(return_value=[{"barcode": "TCAL01", "slot": 4}])
    ctrl.move_tape = MagicMock()
    ctrl._get_drive_barcode = MagicMock(return_value="TCAL01")
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("backend.tape_controller.discover_devices", lambda: ([MagicMock(path="/dev/nst1")], []))
        matched = ctrl.identify_drive_mapping(1, "TCAL01")
    assert matched == "/dev/nst1"
    ctrl.move_tape.assert_called_once_with({"type": "slot", "value": 4}, {"type": "drive", "value": 1}, barcode="TCAL01")

    ctrl.scan_barcodes = MagicMock(return_value=[])
    with pytest.raises(CalibrationError):
        ctrl.identify_drive_mapping(0, "MISSING")

    # Drive-to-mailslot export route uses unload_tape(drive=..., dest_slot=...)
    db = Database(str(tmp_path / "export.db"))
    orig_mgr = auth_mod._auth_manager
    mgr = auth_mod.init_auth(db)
    admin_sess = auth_mod.Session("tok_exp", 1, "admin", True, datetime.now(), datetime.now() + timedelta(hours=1))
    mgr.validate_session = lambda tok: admin_sess if tok == "tok_exp" else None
    try:
        app = Flask(__name__)
        app.log_info = MagicMock()
        mock_tc = MagicMock()
        mock_tc.scan_library.return_value = [
            {"barcode": "TDRV01", "location_type": "drive", "drive_index": 0, "status": "full"},
            {"barcode": None, "location_type": "mailslot", "slot": 16, "status": "empty"},
        ]
        app.db = db
        app.config["db"] = db
        app.tape_controller = mock_tc
        app.job_service = JobService(db, MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock())
        app.register_blueprint(tapes_bp)

        client = app.test_client()
        res = client.post("/api/tapes/TDRV01/export", json={}, headers={"Authorization": "Bearer tok_exp"})
        assert res.status_code == 200
        deadline = time.time() + 2.0
        while not mock_tc.unload_tape.called and time.time() < deadline:
            time.sleep(0.02)
        mock_tc.unload_tape.assert_called_once_with(drive=0, dest_slot=16)
    finally:
        auth_mod._auth_manager = orig_mgr
        db.close()


def test_spanning_concurrent_jobs_and_route_query_clamping(tmp_path):
    from datetime import datetime, timedelta
    from flask import Flask
    import backend.auth as auth_mod
    from backend.database import Database
    from backend.routes.jobs import jobs_bp
    from backend.routes.verification import verification_bp
    from backend.tape_spanning import TapeSpanningManager

    tc = MagicMock()
    mgr = TapeSpanningManager(tape_controller=tc, socketio=None)
    mgr.create_session(10, "T10A", drive=0)
    mgr.create_session(20, "T20A", drive=1)
    assert mgr.request_tape_change(10) is True
    assert mgr.request_tape_change(20) is True
    assert mgr.provide_next_tape(20, "T20B") is True
    tc.unload_tape.assert_called_once_with(drive=1)
    tc.load_tape.assert_called_once_with("T20B", drive=1)
    assert mgr._tape_change_events[20].is_set() is True
    assert mgr._tape_change_events[10].is_set() is False

    # Query limit/offset clamping on /api/jobs and /api/verification/reports
    db = Database(str(tmp_path / "clamp.db"))
    orig_mgr = auth_mod._auth_manager
    am = auth_mod.init_auth(db)
    viewer_sess = auth_mod.Session("tok_v", 1, "viewer", True, datetime.now(), datetime.now() + timedelta(hours=1))
    am.validate_session = lambda tok: viewer_sess if tok == "tok_v" else None
    try:
        app = Flask(__name__)
        app.db = db
        app.config["db"] = db
        mock_js = MagicMock()
        mock_js.get_jobs.return_value = []
        app.job_service = mock_js
        db.get_verification_reports = MagicMock(return_value=[])
        app.register_blueprint(jobs_bp)
        app.register_blueprint(verification_bp, url_prefix="/api/verification")

        client = app.test_client()
        hdrs = {"Authorization": "Bearer tok_v"}
        assert client.get("/api/jobs?limit=9999&offset=-5", headers=hdrs).status_code == 200
        mock_js.get_jobs.assert_called_with(limit=500, offset=0)
        assert client.get("/api/jobs?limit=0&offset=3", headers=hdrs).status_code == 200
        mock_js.get_jobs.assert_called_with(limit=1, offset=3)

        assert client.get("/api/verification/reports?limit=9999", headers=hdrs).status_code == 200
        db.get_verification_reports.assert_called_with(500)
        assert client.get("/api/verification/reports?limit=-10", headers=hdrs).status_code == 200
        db.get_verification_reports.assert_called_with(1)
    finally:
        auth_mod._auth_manager = orig_mgr
        db.close()


def test_startup_idempotency_gunicorn_and_wsgi_safe(monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path

    monkeypatch.setitem(sys.modules, "rich", MagicMock())
    monkeypatch.setitem(sys.modules, "rich.console", MagicMock())
    monkeypatch.setitem(sys.modules, "rich.table", MagicMock())
    import backend.lto_backend_main as main_mod
    import backend.wsgi_safe as wsgi_safe

    gconf_path = Path(__file__).resolve().parents[2] / "gunicorn.conf.py"
    spec = importlib.util.spec_from_file_location("gunicorn_conf", str(gconf_path))
    gconf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(gconf)

    gconf._initialized_worker_pids.clear()
    init_calls = []
    monkeypatch.setattr(main_mod, "initialize_backend", lambda: init_calls.append(1))
    dummy_server = MagicMock()
    dummy_worker = MagicMock(pid=1234, age=1)

    gconf.post_fork(dummy_server, dummy_worker)
    gconf.post_fork(dummy_server, dummy_worker)
    assert len(init_calls) == 1
    gconf._initialized_worker_pids.clear()

    wsgi_safe._defer_init_pids.clear()
    thread_starts = []
    monkeypatch.setattr(wsgi_safe.threading, "Thread", lambda target, daemon=True: MagicMock(start=lambda: thread_starts.append(1)))
    wsgi_safe._defer_hardware_init()
    wsgi_safe._defer_hardware_init()
    assert len(thread_starts) == 1
    wsgi_safe._defer_init_pids.clear()


