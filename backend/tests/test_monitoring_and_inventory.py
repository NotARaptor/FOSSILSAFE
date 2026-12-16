from unittest.mock import Mock

from flask import Flask

from backend.auth import init_auth
from backend.database import Database
from backend.routes.jobs import jobs_bp
from backend.routes.system import system_bp
from backend.services.health_service import HealthService
from backend.services.job_service import JobService


def test_jobs_endpoint_supports_true_offset_status_filter_and_counts(tmp_path):
    db = Database(str(tmp_path / "jobs.db"))
    auth = init_auth(db)
    auth.create_user("admin", "adminpass123", "admin")
    token = auth.login("admin", "adminpass123")
    headers = {"Authorization": f"Bearer {token}"}

    j_done = db.create_job("Backup Done", job_type="backup", tapes=["T1"])
    db.update_job_status(j_done, "completed", "Done")
    j_warn = db.create_job("Verify Warn", job_type="verification", tapes=["T1"])
    db.update_job_status(j_warn, "warning", "Partial warning")
    j_pause = db.create_job("Paused Job", job_type="backup", tapes=["T1"])
    db.update_job_status(j_pause, "paused", "Paused")
    j_run = db.create_job("Running Job", job_type="archive", tapes=["T1"])
    db.update_job_status(j_run, "running", "Running")

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.job_service = JobService(db, Mock(), Mock(), Mock(), Mock(), Mock())
    app.register_blueprint(jobs_bp)
    client = app.test_client()

    res_all_p1 = client.get("/api/jobs?limit=2&offset=0&status=all", headers=headers)
    assert res_all_p1.status_code == 200
    d1 = res_all_p1.get_json()["data"]
    assert d1["counts"] == {"active": 2, "history": 2, "all": 4}
    assert d1["total"] == 4
    assert [j["id"] for j in d1["jobs"]] == [j_run, j_pause]

    res_all_p2 = client.get("/api/jobs?limit=2&offset=2&status=all", headers=headers)
    d2 = res_all_p2.get_json()["data"]
    assert [j["id"] for j in d2["jobs"]] == [j_warn, j_done]

    res_active = client.get("/api/jobs?status=active", headers=headers)
    assert [j["id"] for j in res_active.get_json()["data"]["jobs"]] == [j_run, j_pause]

    res_history = client.get("/api/jobs?status=history", headers=headers)
    hist_ids = [j["id"] for j in res_history.get_json()["data"]["jobs"]]
    assert hist_ids == [j_warn, j_done]


def test_system_stats_excludes_placeholders_and_drive_health_is_indexed(tmp_path):
    db = Database(str(tmp_path / "sys.db"))
    auth = init_auth(db)
    auth.create_user("admin", "adminpass123", "admin")
    token = auth.login("admin", "adminpass123")
    headers = {"Authorization": f"Bearer {token}"}

    db.update_tape_inventory([
        {"barcode": "HDA044L6", "slot": 1, "status": "available", "capacity_bytes": 2500000000000, "used_bytes": 3211264},
        {"barcode": "CLN119CU", "slot": 16, "status": "available", "is_cleaning_tape": True, "capacity_bytes": 2500000000000, "used_bytes": 999999},
        {"barcode": "", "slot": None, "status": "empty", "is_placeholder": True, "capacity_bytes": 0, "used_bytes": 0},
    ])
    db.execute("UPDATE tapes SET used_bytes = 3211264, capacity_bytes = 2500000000000 WHERE barcode = ?", ("HDA044L6",))
    db.execute("UPDATE tapes SET used_bytes = 999999, is_cleaning_tape = 1 WHERE barcode = ?", ("CLN119CU",))
    db.add_tape_alert("HDA044L6", {"code": 1, "name": "Media Error", "severity": "critical", "message": "Read error"}, drive_id="/dev/nst0")

    tc = Mock()
    tc.drive_devices = {0: "/dev/nst0"}
    tc.get_library_info.return_value = {"slots": 24, "mailslot_enabled": False, "mailslot_count": 0}

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.tape_controller = tc
    app.health_service = HealthService(db)
    app.register_blueprint(system_bp)
    client = app.test_client()

    stats_res = client.get("/api/system/stats", headers=headers)
    assert stats_res.status_code == 200
    sdata = stats_res.get_json()["data"]
    assert sdata["tapes_online"] == 2
    assert sdata["total_capacity_bytes"] == 2500000000000
    assert sdata["used_capacity_bytes"] == 3211264

    health_res = client.get("/api/system/health/drives", headers=headers)
    assert health_res.status_code == 200
    hdata = health_res.get_json()["data"]
    assert "0" in hdata
    assert hdata["0"]["device_path"] == "/dev/nst0"
    assert hdata["0"]["period_days"] == 30
    assert "updated_at" in hdata["0"]
    assert hdata["0"]["score"] == 75.0
