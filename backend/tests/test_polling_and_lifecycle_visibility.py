"""Regression tests for hardware-lock polling guards, restore job tracking, and TapeSession phase callbacks."""

from types import SimpleNamespace
from unittest.mock import MagicMock

from flask import Flask, g

from backend.database import Database
from backend.drive_maintenance import DriveMaintenanceManager
from backend.drive_reservations import DriveReservationManager, drive_reservations
from backend.routes.system import system_bp
from backend.routes.tapes import tapes_bp
from backend.tape.session import TapeSession
from backend.tape_controller import TapeLibraryController


def test_drive_reservation_helpers():
    mgr = DriveReservationManager()
    assert mgr.is_any_reserved("lib1") is False
    assert mgr.list_reservations("lib1") == {}
    ok, _ = mgr.acquire(0, "backup", 42, detail="HDA044L6", library_id="lib1")
    assert ok is True
    assert mgr.is_any_reserved() is True
    assert mgr.is_any_reserved("lib1") is True
    assert mgr.is_any_reserved("lib2") is False
    listed = mgr.list_reservations("lib1")
    assert 0 in listed
    assert listed[0]["owner_type"] == "backup"
    assert listed[0]["detail"] == "HDA044L6"
    mgr.release(0, owner_id=42, library_id="lib1")
    assert mgr.is_any_reserved("lib1") is False


def test_database_active_statuses_restore_queries_and_list_projection(tmp_path):
    db = Database(str(tmp_path / "ux.db"))
    for st in ("pausing", "waiting_for_tape", "resuming", "blocked", "cancel_requested", "initializing", "verifying"):
        assert st in db.ACTIVE_JOB_STATUSES

    jid = db.create_job(name="diag-job", job_type="diagnostics_run")
    conn = db._get_conn()
    conn.execute("UPDATE jobs SET diagnostic_results = ?, status = 'running' WHERE id = ?", ('{"huge":"payload"}', jid))
    conn.commit()
    listed = db.get_all_jobs(limit=10)
    assert len(listed) == 1
    assert "diagnostic_results" not in listed[0]
    full = db.get_job(jid)
    assert full is not None and full.get("diagnostic_results") == '{"huge":"payload"}'

    rid = db.create_restore_job(files=[{"id": 1, "file_path": "/a"}], destination="/var/lib/fossilsafe/restore")
    db.update_restore_job_status(rid, "running")
    active_r = db.get_active_restore_jobs()
    assert len(active_r) == 1
    assert active_r[0]["id"] == rid
    assert db.get_restore_job_counts() == {"active": 1, "all": 1}
    assert db.get_restore_job_status(rid) == "running"


def test_drive_health_skips_scsi_probes_when_reserved(tmp_path):
    db = Database(str(tmp_path / "health.db"))
    ctrl = MagicMock()
    ctrl.library_id = "uxtest_lib"
    ctrl.drive_devices = {0: "/dev/nst0"}
    ctrl.is_busy.return_value = False
    ctrl.scan_barcodes.side_effect = AssertionError("scan_barcodes must never be called during health poll")
    ctrl.get_drive_status.side_effect = AssertionError("get_drive_status must not be called while drive is reserved")

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.tape_controller = ctrl

    @app.before_request
    def _auth():
        g.session = SimpleNamespace(user_id=1, username="viewer", role="viewer", token="t")
        g.current_user = {"id": 1, "username": "viewer", "role": "viewer"}

    app.register_blueprint(system_bp)
    client = app.test_client()

    ok, _ = drive_reservations.acquire(0, "backup", 212, detail="HDA044L6", library_id="uxtest_lib")
    assert ok is True
    try:
        res = client.get("/api/drive/health")
        assert res.status_code == 200
        drives = res.get_json()["data"]["drives"]
        assert drives[0]["status"] == "busy"
        assert drives[0]["active_operation"] == "backup"
        assert drives[0]["current_tape"] == "HDA044L6"
    finally:
        drive_reservations.release(0, owner_id=212, library_id="uxtest_lib")


def test_cleaning_tape_usage_reads_db_without_deep_scan(tmp_path):
    db = Database(str(tmp_path / "clean.db"))
    db.update_tape_inventory([{"barcode": "CLN119CU", "slot": 24, "location_type": "slot", "status": "available", "is_cleaning_tape": True}])
    ctrl = MagicMock()
    ctrl.scan_barcodes.side_effect = AssertionError("scan_barcodes must not be called")
    mgr = DriveMaintenanceManager(ctrl, db=db)
    tapes = mgr.get_cleaning_tape_usage()
    assert len(tapes) == 1
    assert tapes[0]["barcode"] == "CLN119CU"
    ctrl.scan_barcodes.assert_not_called()


def test_get_library_info_caches_drive_only_mode():
    ctrl = object.__new__(TapeLibraryController)
    ctrl.drive_only_mode = True
    ctrl.device = "/dev/nonexistent_nst_ux"
    ctrl._library_info_cache = None
    ctrl._last_library_info_at = 0.0
    ctrl.db = None
    ctrl.library_id = "default"
    ctrl._busy_operations = 0
    ctrl._debounced_state = "ONLINE"
    ctrl.command_runner = MagicMock()
    ctrl.command_runner.run.return_value = SimpleNamespace(returncode=1, stdout="", stderr="")
    ctrl.get_encryption_status = MagicMock(return_value={"enabled": False})

    first = ctrl.get_library_info()
    assert first["drive_only"] is True
    assert ctrl._library_info_cache is first
    calls_after_first = ctrl.command_runner.run.call_count
    second = ctrl.get_library_info()
    assert second is first
    assert ctrl.command_runner.run.call_count == calls_after_first


def test_tapes_endpoint_avoids_redundant_config_write(tmp_path, monkeypatch):
    db = Database(str(tmp_path / "tapes.db"))
    db.update_tape_inventory([{"barcode": "FS0001L8", "slot": 1, "location_type": "mailslot", "status": "available"}])
    write_calls = []
    monkeypatch.setattr("backend.config_store.load_config", lambda: {"tape": {"mail_slot_detected": True}})
    monkeypatch.setattr("backend.config_store.update_config", lambda payload: write_calls.append(payload))

    tape_service = MagicMock()
    tape_service.apply_active_tape_job_state.side_effect = lambda inv, active: inv

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.tape_service = tape_service

    @app.before_request
    def _auth():
        g.session = SimpleNamespace(user_id=1, username="viewer", role="viewer", token="t")
        g.current_user = {"id": 1, "username": "viewer", "role": "viewer"}

    app.register_blueprint(tapes_bp)
    res = app.test_client().get("/api/tapes")
    assert res.status_code == 200
    assert write_calls == []


def test_tape_session_emits_phase_callbacks():
    events = []
    ctrl = MagicMock()
    ctrl.library_id = "cb_lib"
    ctrl.load_tape.return_value = True
    ctrl.mount_ltfs.return_value = "/mnt/test"
    ctrl.unmount_ltfs.return_value = True
    ctrl.unload_tape.return_value = True

    session = TapeSession(
        ctrl,
        "HDA044L6",
        "backup",
        99,
        drive=0,
        status_callback=lambda phase, msg: events.append((phase, msg)),
    )
    with session:
        pass
    phases = [p for p, _ in events]
    assert phases == ["loading", "mounting", "flushing_ltfs", "unloading"]
