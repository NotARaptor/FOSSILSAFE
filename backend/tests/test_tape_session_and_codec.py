from unittest.mock import MagicMock

import pytest

from backend.drive_reservations import drive_reservations
from backend.tape.session import TapeSession
from backend.utils.payload_codec import PayloadCodec, sha256_file


def test_tape_session_skips_unload_when_unmount_fails():
    ctrl = MagicMock()
    ctrl.library_id = "sess-lib-1"
    ctrl.load_tape.return_value = True
    ctrl.mount_ltfs.return_value = "/mnt/drive0"
    ctrl.unmount_ltfs.return_value = False
    ctrl.should_eject_after_job.return_value = True

    with TapeSession(ctrl, "SESS01L6", "verify", "job-1", drive=0) as session:
        assert session.mount_point == "/mnt/drive0"

    ctrl.load_tape.assert_called_once_with("SESS01L6", 0)
    ctrl.unmount_ltfs.assert_called_once_with("/mnt/drive0", 0)
    ctrl.unload_tape.assert_not_called()
    assert session.unmount_error is not None
    assert drive_reservations.get_reservation(0, library_id="sess-lib-1") is None


def test_tape_session_unloads_when_mount_fails():
    ctrl = MagicMock()
    ctrl.library_id = "sess-lib-2"
    ctrl.load_tape.return_value = True
    ctrl.mount_ltfs.side_effect = RuntimeError("ltfs mount failed")
    ctrl.should_eject_after_job.return_value = False

    with pytest.raises(RuntimeError, match="ltfs mount failed"):
        with TapeSession(ctrl, "SESS02L6", "verify", "job-2", drive=0):
            pass

    ctrl.unload_tape.assert_called_once_with(drive=0, eject=False)
    assert drive_reservations.get_reservation(0, library_id="sess-lib-2") is None


def test_payload_codec_gzip_and_software_encryption_roundtrip(tmp_path):
    src = tmp_path / "payload.bin"
    payload = b"FossilSafe archival test payload! " * 200
    src.write_bytes(payload)
    orig_hash = sha256_file(str(src))

    work = tmp_path / "work"
    work.mkdir()

    encoded = PayloadCodec.encode_file(
        str(src),
        str(work),
        compression="gzip",
        encryption="software",
        encryption_password="correct-horse-battery",
    )
    assert encoded != str(src)
    assert PayloadCodec.is_encrypted_file(encoded) is True

    with pytest.raises(ValueError, match="passphrase"):
        PayloadCodec.decode_file(encoded, str(work), compression="gzip", encryption_password=None)

    decoded = PayloadCodec.decode_file(
        encoded,
        str(work),
        compression="gzip",
        encryption_password="correct-horse-battery",
    )
    assert sha256_file(decoded) == orig_hash


def test_tape_session_deferred_mount_and_reused_reservation():
    ctrl = MagicMock()
    ctrl.library_id = "sess-lib-3"
    ctrl.load_tape.return_value = True
    ctrl.mount_ltfs.return_value = "/mnt/drive0"
    ctrl.unmount_ltfs.return_value = True
    ctrl.unload_tape.return_value = True
    ctrl.should_eject_after_job.return_value = True

    acquired, _ = drive_reservations.acquire(0, "backup", "outer-job", library_id="sess-lib-3")
    assert acquired is True
    try:
        with TapeSession(
            ctrl,
            "SESS03L6",
            "backup",
            "outer-job",
            drive=0,
            mount=False,
            existing_reservation_owner="outer-job",
        ) as session:
            assert session.mount_point is None
            ctrl.mount_ltfs.assert_not_called()
            mp = session.mount_volume()
            assert mp == "/mnt/drive0"

        ctrl.load_tape.assert_called_once_with("SESS03L6", 0)
        ctrl.mount_ltfs.assert_called_once_with("SESS03L6", 0)
        ctrl.unmount_ltfs.assert_called_once_with("/mnt/drive0", 0)
        ctrl.unload_tape.assert_called_once_with(drive=0)
        assert drive_reservations.get_reservation(0, library_id="sess-lib-3")["owner_id"] == "outer-job"
    finally:
        drive_reservations.release(0, "outer-job", library_id="sess-lib-3")


def test_tape_session_load_false_skips_load_but_unmounts_and_unloads():
    ctrl = MagicMock()
    ctrl.library_id = "sess-lib-4"
    ctrl.mount_ltfs.return_value = "/mnt/drive0"
    ctrl.unmount_ltfs.return_value = True
    ctrl.unload_tape.return_value = True

    with TapeSession(ctrl, "SESS04L6", "restore", "job-4", drive=0, load=False) as session:
        assert session.mount_point == "/mnt/drive0"

    ctrl.load_tape.assert_not_called()
    ctrl.mount_ltfs.assert_called_once_with("SESS04L6", 0)
    ctrl.unmount_ltfs.assert_called_once_with("/mnt/drive0", 0)
    ctrl.unload_tape.assert_called_once_with(drive=0)


def test_payload_codec_rejects_corrupt_compression_magic(tmp_path):
    bad = tmp_path / "corrupt.gz"
    bad.write_bytes(b"NOT_GZIP_MAGIC")
    with pytest.raises(ValueError, match="Compression header mismatch"):
        PayloadCodec.decode_file(str(bad), str(tmp_path), compression="gzip")


def test_restore_jobs_pagination_endpoint(tmp_path):
    from datetime import datetime, timedelta
    from flask import Flask
    import backend.auth as auth_mod
    from backend.database import Database
    from backend.routes.restore import restore_bp
    from backend.services.restore_service import RestoreService

    db = Database(str(tmp_path / "rst_page.db"))
    orig_mgr = auth_mod._auth_manager
    mgr = auth_mod.init_auth(db)
    viewer_sess = auth_mod.Session("tok_rp", 1, "viewer", True, datetime.now(), datetime.now() + timedelta(hours=1))
    mgr.validate_session = lambda tok: viewer_sess if tok == "tok_rp" else None
    try:
        for i in range(5):
            db.create_restore_job(files=[{"id": i + 1, "file_path": f"/f{i}.txt"}], destination="/restore", file_ids=[i + 1])

        app = Flask(__name__)
        app.db = db
        app.restore_service = RestoreService(db, MagicMock(), MagicMock(), MagicMock())
        app.register_blueprint(restore_bp)
        client = app.test_client()
        hdrs = {"Authorization": "Bearer tok_rp"}

        r1 = client.get("/api/restore/jobs?limit=2&offset=0", headers=hdrs)
        assert r1.status_code == 200
        d1 = r1.get_json()["data"]
        assert d1["total"] == 5
        assert d1["limit"] == 2
        assert d1["offset"] == 0
        assert len(d1["jobs"]) == 2

        r2 = client.get("/api/restore/jobs?limit=2&offset=4", headers=hdrs)
        assert r2.status_code == 200
        d2 = r2.get_json()["data"]
        assert d2["total"] == 5
        assert len(d2["jobs"]) == 1
        assert {j["id"] for j in d1["jobs"]}.isdisjoint({j["id"] for j in d2["jobs"]})
    finally:
        auth_mod._auth_manager = orig_mgr
        db.close()


def test_extracted_blueprint_honors_main_and_app_monkeypatches(tmp_path, monkeypatch):
    import importlib
    import os

    monkeypatch.setenv("FOSSILSAFE_SKIP_DEP_CHECK", "1")
    monkeypatch.setenv("FOSSILSAFE_AUTOSTART_SERVICES", "0")
    monkeypatch.setenv("FOSSILSAFE_REQUIRE_API_KEY", "true")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(data_dir))
    cfg = tmp_path / "config.json"
    cfg.write_text('{"api_key": "test-key"}')
    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(cfg))

    from backend import lto_backend_main
    importlib.reload(lto_backend_main)
    lto_backend_main.db = None
    app = lto_backend_main.create_app(
        {"TESTING": True, "DB_PATH": str(tmp_path / "bp.db"), "WTF_CSRF_ENABLED": False},
        autostart_services=False,
    )
    client = app.test_client()
    hdrs = {"X-API-Key": "test-key"}

    fake_ctrl_main = MagicMock()
    fake_ctrl_main.drive_devices = {0: "/dev/nst0"}
    fake_ctrl_main.get_drive_status.return_value = {"status": "idle", "current_tape": "MAIN01"}
    monkeypatch.setattr(lto_backend_main, "tape_controller", fake_ctrl_main)

    res_main = client.get("/api/drive/health", headers=hdrs)
    assert res_main.status_code == 200
    assert res_main.get_json()["drives"][0]["current_tape"] == "MAIN01"

    fake_ctrl_app = MagicMock()
    fake_ctrl_app.drive_devices = {0: "/dev/nst0"}
    fake_ctrl_app.get_drive_status.return_value = {"status": "idle", "current_tape": "APP02"}
    monkeypatch.setattr(app, "tape_controller", fake_ctrl_app)

    res_app = client.get("/api/drive/health", headers=hdrs)
    assert res_app.status_code == 200
    assert res_app.get_json()["drives"][0]["current_tape"] == "APP02"


def test_reclaim_fails_when_source_or_dest_session_cleanup_fails(tmp_path):
    from backend.services.tape_reclaim_service import TapeReclaimService

    src_dir = tmp_path / "src_tape"
    src_dir.mkdir()
    (src_dir / "file.txt").write_text("reclaim payload")
    dst_dir = tmp_path / "dst_tape"
    dst_dir.mkdir()

    db = MagicMock()
    ctrl = MagicMock()
    ctrl.library_id = "reclaim-lib-1"
    ctrl.load_tape.return_value = True
    ctrl.mount_ltfs.side_effect = [str(src_dir)]
    ctrl.unmount_ltfs.return_value = False
    ctrl.should_eject_after_job.return_value = False

    svc = TapeReclaimService(db, ctrl, staging_dir=str(tmp_path / "staging1"))
    svc._execute_reclaim_logic(101, ["SRC01L6", "SRC02L6"], "DST01L6")

    ctrl.load_tape.assert_called_once_with("SRC01L6", 0)
    db.add_archived_file.assert_not_called()
    assert db.update_job_status.call_args_list[-1][0][:2] == (101, "failed")
    assert drive_reservations.get_reservation(0, library_id="reclaim-lib-1") is None

    db2 = MagicMock()
    ctrl2 = MagicMock()
    ctrl2.library_id = "reclaim-lib-2"
    ctrl2.load_tape.return_value = True
    ctrl2.mount_ltfs.side_effect = [str(src_dir), str(dst_dir)]
    ctrl2.unmount_ltfs.side_effect = [True, True]
    ctrl2.unload_tape.side_effect = [True, False]
    ctrl2.should_eject_after_job.return_value = False

    svc2 = TapeReclaimService(db2, ctrl2, staging_dir=str(tmp_path / "staging2"))
    svc2._execute_reclaim_logic(102, ["SRC01L6"], "DST01L6")

    db2.add_archived_file.assert_not_called()
    assert db2.update_job_status.call_args_list[-1][0][:2] == (102, "failed")
    assert drive_reservations.get_reservation(0, library_id="reclaim-lib-2") is None


def test_duplication_fails_on_primary_or_secondary_cleanup_error(tmp_path):
    from backend.tape_duplication import TapeDuplicationEngine

    src_root = tmp_path / "src"
    src_root.mkdir()
    sample = src_root / "doc.txt"
    sample.write_text("duplicate me")

    tape_a = tmp_path / "tape_a"
    tape_a.mkdir()
    tape_b = tmp_path / "tape_b"
    tape_b.mkdir()

    file_list = [{"path": str(sample), "relative_path": "doc.txt", "size": sample.stat().st_size, "checksum": "abc"}]

    db = MagicMock()
    ctrl = MagicMock()
    ctrl.library_id = "dup-lib-1"
    ctrl.load_tape.return_value = True
    ctrl.mount_ltfs.return_value = str(tape_a)
    ctrl.unmount_ltfs.return_value = False
    ctrl.should_eject_after_job.return_value = False

    eng = TapeDuplicationEngine(db, ctrl, MagicMock(), None)
    ok = eng.execute_backup_with_duplication(201, str(src_root), ["TAPA01L6", "TAPB01L6"], file_list=file_list)

    assert ok is False
    ctrl.load_tape.assert_called_once_with("TAPA01L6", 0)
    assert db.update_job_status.call_args_list[-1][0][:2] == (201, "failed")

    db2 = MagicMock()
    ctrl2 = MagicMock()
    ctrl2.library_id = "dup-lib-2"
    ctrl2.load_tape.return_value = True
    ctrl2.mount_ltfs.side_effect = [str(tape_a), str(tape_b)]
    ctrl2.unmount_ltfs.side_effect = [True, True]
    ctrl2.unload_tape.side_effect = [True, False]
    ctrl2.should_eject_after_job.return_value = False

    eng2 = TapeDuplicationEngine(db2, ctrl2, MagicMock(), None)
    ok2 = eng2.execute_backup_with_duplication(202, str(src_root), ["TAPA01L6", "TAPB01L6"], file_list=file_list)

    assert ok2 is False
    assert db2.update_job_status.call_args_list[-1][0][:2] == (202, "failed")


def test_verify_tape_integrity_marks_failed_on_cleanup_error(tmp_path, monkeypatch):
    import json
    from backend.advanced_restore import AdvancedRestoreEngine
    from backend.catalog_security import sign_catalog

    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(data_dir))
    tape_dir = tmp_path / "verify_tape"
    tape_dir.mkdir()
    data_file = tape_dir / "item.bin"
    data_file.write_bytes(b"verified content")
    digest = sha256_file(str(data_file))

    catalog = sign_catalog({
        "version": "2.0",
        "tape_barcode": "VER001L6",
        "job_id": 1,
        "files": [{"file_path_on_tape": "item.bin", "checksum": digest}],
    })
    (tape_dir / "FOSSILSAFE_CATALOG.json").write_text(json.dumps(catalog))

    ctrl = MagicMock()
    ctrl.library_id = "ver-lib-1"
    ctrl.load_tape.return_value = True
    ctrl.mount_ltfs.return_value = str(tape_dir)
    ctrl.unmount_ltfs.return_value = True
    ctrl.unload_tape.return_value = False
    ctrl.should_eject_after_job.return_value = False

    engine = AdvancedRestoreEngine(MagicMock(), ctrl, None)
    res = engine.verify_tape_integrity("VER001L6")

    assert res["status"] == "failed"
    assert res["files_verified"] == 1
    assert any("unload" in err.lower() for err in res["errors"])
    assert drive_reservations.get_reservation(0, library_id="ver-lib-1") is None


def test_backup_with_tar_fails_on_session_unload_error(tmp_path, monkeypatch):
    from backend.backup_engine import BackupEngine

    src_dir = tmp_path / "tar_src"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("hello tar")

    ctrl = MagicMock()
    ctrl.library_id = "tar-lib-1"
    ctrl.load_tape.return_value = True
    ctrl.unload_tape.return_value = False
    ctrl.should_eject_after_job.return_value = False
    ctrl._get_device.return_value = "/dev/nst0"

    spanning_mgr = MagicMock()
    spanning_mgr.build_tar_command.return_value = ["echo", "ok"]
    spanning_mgr.get_session_status.return_value = {"state": "running"}

    class FakeProc:
        pid = 12345
        returncode = 0

        def poll(self):
            return 0

    monkeypatch.setattr("backend.backup_engine.subprocess.Popen", lambda *a, **kw: FakeProc())

    db = MagicMock()
    engine = BackupEngine(db, ctrl, spanning_manager=spanning_mgr)
    acquired, _ = drive_reservations.acquire(0, "backup", 301, library_id="tar-lib-1")
    assert acquired is True
    try:
        ok = engine._backup_with_tar(
            301,
            str(src_dir),
            ["TAR001L6"],
            None,
            0,
            [{"path": "a.txt", "size": 9}],
            "none",
            "none",
            None,
        )
        assert ok is False
        spanning_mgr.fail_session.assert_called()
    finally:
        drive_reservations.release(0, 301, library_id="tar-lib-1")


def test_runtime_dep_resolution_across_system_jobs_sources_restore(tmp_path, monkeypatch):
    import importlib

    monkeypatch.setenv("FOSSILSAFE_SKIP_DEP_CHECK", "1")
    monkeypatch.setenv("FOSSILSAFE_AUTOSTART_SERVICES", "0")
    monkeypatch.setenv("FOSSILSAFE_REQUIRE_API_KEY", "true")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(data_dir))
    cfg = tmp_path / "config.json"
    cfg.write_text('{"api_key": "test-key"}')
    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(cfg))

    from backend import lto_backend_main
    importlib.reload(lto_backend_main)
    lto_backend_main.db = None
    app = lto_backend_main.create_app(
        {"TESTING": True, "DB_PATH": str(tmp_path / "deps.db"), "WTF_CSRF_ENABLED": False},
        autostart_services=False,
    )
    client = app.test_client()
    hdrs = {"X-API-Key": "test-key"}

    # system.py: info, libraries, stats, streaming, health/drives
    monkeypatch.setattr(
        lto_backend_main,
        "hardware_availability",
        {"hardware_available": True, "hardware_reason": "from-main"},
    )
    r_info = client.get("/api/system/info", headers=hdrs)
    assert r_info.status_code == 200
    assert r_info.get_json()["hardware_reason"] == "from-main"

    fake_lib_mgr = MagicMock()
    fake_lib_mgr.controllers = {"lib-main": MagicMock()}
    fake_lib_mgr.default_library_id = "lib-main"
    monkeypatch.setattr(lto_backend_main, "library_manager", fake_lib_mgr)
    r_libs = client.get("/api/system/libraries", headers=hdrs)
    assert r_libs.status_code == 200
    assert r_libs.get_json()["data"][0]["id"] == "lib-main"

    fake_ctrl = MagicMock()
    fake_ctrl.drive_devices = {0: "/dev/nst9"}
    fake_ctrl.get_library_info.return_value = {"slots": 42, "mailslot_enabled": False, "mailslot_count": 0}
    monkeypatch.setattr(lto_backend_main, "tape_controller", fake_ctrl)
    r_stats = client.get("/api/system/stats", headers=hdrs)
    assert r_stats.status_code == 200
    assert r_stats.get_json()["data"]["total_slots"] == 42

    fake_health = MagicMock()
    fake_health.get_all_drives_health.return_value = [{"score": 98}]
    monkeypatch.setattr(lto_backend_main, "health_service", fake_health)
    r_hd = client.get("/api/system/health/drives", headers=hdrs)
    assert r_hd.status_code == 200
    assert r_hd.get_json()["data"]["0"]["device_path"] == "/dev/nst9"

    # Explicit app override takes precedence over lto_backend_main monkeypatch
    app_lib_mgr = MagicMock()
    app_lib_mgr.controllers = {"lib-app": MagicMock()}
    app_lib_mgr.default_library_id = "lib-app"
    monkeypatch.setattr(app, "library_manager", app_lib_mgr)
    r_libs_app = client.get("/api/system/libraries", headers=hdrs)
    assert r_libs_app.get_json()["data"][0]["id"] == "lib-app"

    # jobs.py: list, get, create, cancel, preflight, dryrun
    fake_job_svc = MagicMock()
    fake_job_svc.get_jobs.return_value = [{"id": 77, "name": "main-job"}]
    fake_job_svc.get_job_counts.return_value = {"active": 0, "history": 1, "all": 1}
    fake_job_svc.get_job.return_value = {"id": 77, "name": "main-job"}
    fake_job_svc.get_job_logs.return_value = []
    fake_job_svc.create_job.return_value = (True, 88)
    fake_job_svc.cancel_job.return_value = True
    fake_job_svc.run_preflight.return_value = {"ok": True}
    fake_job_svc.dry_run.return_value = (True, {"estimated_tapes": 1})
    monkeypatch.setattr(lto_backend_main, "job_service", fake_job_svc)

    assert client.get("/api/jobs", headers=hdrs).get_json()["data"]["jobs"][0]["id"] == 77
    assert client.get("/api/jobs/77", headers=hdrs).get_json()["data"]["job"]["id"] == 77
    assert client.post("/api/jobs", json={"name": "j1", "tapes": []}, headers=hdrs).get_json()["data"]["job_id"] == 88
    assert client.post("/api/jobs/77/cancel", headers=hdrs).status_code == 200
    assert client.post("/api/jobs/preflight", json={"tapes": []}, headers=hdrs).get_json()["data"]["result"]["ok"] is True
    assert client.post("/api/jobs/dryrun", json={"tapes": []}, headers=hdrs).get_json()["data"]["result"]["estimated_tapes"] == 1

    # sources.py: create_source, delete_source, test_source_connection
    fake_src_mgr = MagicMock()
    monkeypatch.setattr(lto_backend_main, "source_manager", fake_src_mgr)
    local_src_dir = tmp_path / "local_src"
    local_src_dir.mkdir()
    r_src = client.post(
        "/api/sources",
        json={"name": "MyLocal", "type": "local", "config": {"path": str(local_src_dir)}},
        headers=hdrs,
    )
    assert r_src.status_code == 200
    fake_src_mgr.store_source.assert_called_once()

    fake_smb = MagicMock()
    fake_smb.test_connection_detailed.return_value = {"ok": True}
    monkeypatch.setattr(app, "smb_client", fake_smb)
    r_smb = client.post(
        "/api/sources/test",
        json={"type": "smb", "source_path": "//srv/share"},
        headers=hdrs,
    )
    assert r_smb.status_code == 200
    fake_smb.test_connection_detailed.assert_called_once()

    fake_db = MagicMock()
    fake_db.get_settings.return_value = {}
    monkeypatch.setattr(lto_backend_main, "db", fake_db)
    r_del_src = client.delete("/api/sources/mylocal", headers=hdrs)
    assert r_del_src.status_code == 200
    fake_db.delete_source.assert_called_once_with("mylocal")

    # streaming uses resolve_runtime_dep('db')
    fake_db.get_setting.side_effect = lambda _k, default=None: default
    assert client.get("/api/system/streaming", headers=hdrs).status_code == 200
    assert client.post("/api/system/streaming", json={"enabled": True}, headers=hdrs).status_code == 200
    fake_db.set_setting.assert_called_with("streaming_backup_enabled", "true")

    # restore.py: resolve_runtime_dep('restore_service')
    fake_rst = MagicMock()
    fake_rst.get_restore_jobs.return_value = [{"id": 99}]
    fake_rst.get_restore_job_count.return_value = 1
    fake_rst.initiate_restore.return_value = (True, {"restore_id": 99})
    monkeypatch.setattr(lto_backend_main, "restore_service", fake_rst)
    assert client.get("/api/restore/jobs", headers=hdrs).get_json()["data"]["jobs"][0]["id"] == 99
    assert client.post("/api/restore", json={"file_ids": [1]}, headers=hdrs).get_json()["data"]["restore_id"] == 99


def test_maintenance_schedules_external_media_input_validation(tmp_path, monkeypatch):
    from datetime import datetime, timedelta
    from flask import Flask
    import backend.auth as auth_mod
    from backend.database import Database
    from backend.routes.external_media import external_media_bp
    from backend.routes.maintenance import maintenance_bp
    from backend.routes.schedules import schedules_bp

    db = Database(str(tmp_path / "val.db"))
    orig_mgr = auth_mod._auth_manager
    mgr = auth_mod.init_auth(db)
    admin_sess = auth_mod.Session("tok_adm", 1, "admin", True, datetime.now(), datetime.now() + timedelta(hours=1))
    mgr.validate_session = lambda tok: admin_sess if tok == "tok_adm" else None
    try:
        app = Flask(__name__)
        app.config["TESTING"] = True
        app.db = db
        app.scheduler = None
        src_mgr = MagicMock()
        src_mgr.get_source.return_value = {
            "id": "smb1",
            "source_type": "smb",
            "source_path": "//nas/share" if "backend.lto_backend_main" in __import__("sys").modules else "smb://nas/share",
        }
        app.source_manager = src_mgr
        app.register_blueprint(maintenance_bp)
        app.register_blueprint(schedules_bp)
        app.register_blueprint(external_media_bp)
        client = app.test_client()
        hdrs = {"Authorization": "Bearer tok_adm"}

        # /api/config/import validation
        for bad_cfg in (
            ["version"],
            {"version": "1.0", "settings": ["not-dict"]},
            {"version": "1.0", "tape_aliases": ["not-dict"]},
            {"version": "1.0", "schedules": {"not": "list"}},
            {"version": "1.0", "schedules": ["not-dict"]},
            {"version": "1.0", "maintenance_windows": ["not-dict"]},
        ):
            r = client.post("/api/config/import", json=bad_cfg, headers=hdrs)
            assert r.status_code == 400

        # /api/maintenance/windows validation
        for bad_win in (
            ["not-dict"],
            {"name": "BadTime", "start_time": "25:00", "end_time": "04:00"},
            {"name": "BadTime2", "start_time": "9:00", "end_time": "10:00"},
            {"name": "BadDays1", "start_time": "01:00", "end_time": "02:00", "days": [0, 2]},
            {"name": "BadDays2", "start_time": "01:00", "end_time": "02:00", "days": ["funday"]},
            {"name": "BadDays3", "start_time": "01:00", "end_time": "02:00", "days": "monday"},
        ):
            r = client.post("/api/maintenance/windows", json=bad_win, headers=hdrs)
            assert r.status_code == 400

        r_ok_win = client.post(
            "/api/maintenance/windows",
            json={"name": "Nightly", "start_time": "01:00", "end_time": "03:00", "recurring": True, "days": ["Monday", "fri"]},
            headers=hdrs,
        )
        assert r_ok_win.status_code == 200

        # Malformed days in DB must not 500 on /api/maintenance/active
        db.execute(
            "INSERT INTO maintenance_windows (name, start_time, end_time, recurring, days, enabled) VALUES (?, ?, ?, ?, ?, 1)",
            ("LegacyNumeric", "00:00", "23:59", 1, "[0, 2]"),
        )
        assert client.get("/api/maintenance/active", headers=hdrs).status_code == 200

        # /api/schedules validation & scheduler is None handling
        assert client.post("/api/schedules", data="not-json", content_type="application/json", headers=hdrs).status_code == 400
        assert client.post("/api/schedules", json=["not-dict"], headers=hdrs).status_code == 400

        r_sched = client.post(
            "/api/schedules",
            json={"name": "Nightly", "source_id": "smb1", "cron": "0 2 * * *", "tapes": [], "drive": 0},
            headers=hdrs,
        )
        assert r_sched.status_code == 201
        sched_id = r_sched.get_json()["data"]["schedule_id"]

        assert client.put(f"/api/schedules/{sched_id}", json=["not-dict"], headers=hdrs).status_code == 400
        for bad_drive in (99, -1, "0", True):
            r_drv = client.patch(f"/api/schedules/{sched_id}", json={"drive": bad_drive}, headers=hdrs)
            assert r_drv.status_code == 400

        assert client.patch(f"/api/schedules/{sched_id}", json={"drive": 0}, headers=hdrs).status_code == 200
        assert client.post(f"/api/schedules/{sched_id}/toggle", headers=hdrs).status_code == 200
        assert client.delete(f"/api/schedules/{sched_id}", headers=hdrs).status_code == 200

        # /api/external-media/<device>/mount validation
        monkeypatch.setattr("backend.utils.external_media.mount_drive", lambda dev, mp: (True, mp or "/mnt/fossilsafe/external/usb"))
        assert client.post("/api/external-media/sdb1/mount", json=["not-dict"], headers=hdrs).status_code == 400
        assert client.post("/api/external-media/sdb1/mount", json={"mount_point": ""}, headers=hdrs).status_code == 400
        assert client.post("/api/external-media/sdb1/mount", json={"mount_point": 123}, headers=hdrs).status_code == 400
        assert client.post("/api/external-media/sdb1/mount", json={"mount_point": "/mnt/fossilsafe/external/usb"}, headers=hdrs).status_code == 200
    finally:
        auth_mod._auth_manager = orig_mgr
        db.close()
