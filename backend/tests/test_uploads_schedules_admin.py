import io
import json
from unittest.mock import Mock

from flask import Flask

from backend.auth import init_auth
from backend.database import Database
from backend.routes.uploads import uploads_bp
from backend.scheduler import BackupScheduler


def test_chunked_upload_session_offset_chunks_and_finalize(tmp_path):
    db = Database(str(tmp_path / "uploads.db"))
    auth = init_auth(db)
    auth.create_user("admin", "adminpass123", "admin")
    token = auth.login("admin", "adminpass123")
    headers = {"Authorization": f"Bearer {token}"}

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["DATA_DIR"] = str(tmp_path / "staging_root")
    app.db = db
    app.register_blueprint(uploads_bp)
    client = app.test_client()

    payload = b"Hello Chunked World! " * 10
    chunk1 = payload[:100]
    chunk2 = payload[100:]

    res_sess = client.post(
        "/api/uploads/session",
        json={"filename": "bundle.bin", "total_size": len(payload), "group_id": "grp1"},
        headers=headers,
    )
    assert res_sess.status_code == 200
    sid = res_sess.get_json()["data"]["session_id"]

    res_c1 = client.post(
        f"/api/uploads/chunk/{sid}",
        data={"chunk": (io.BytesIO(chunk1), "part0"), "offset": "0"},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert res_c1.status_code == 200

    res_c2 = client.post(
        f"/api/uploads/chunk/{sid}",
        data={"chunk": (io.BytesIO(chunk2), "part1"), "offset": str(len(chunk1))},
        content_type="multipart/form-data",
        headers=headers,
    )
    assert res_c2.status_code == 200

    res_fin = client.post(
        f"/api/uploads/finalize/{sid}",
        json={"expected_checksum": ""},
        headers=headers,
    )
    assert res_fin.status_code == 200
    staging_path = res_fin.get_json()["data"]["staging_path"]
    with open(staging_path, "rb") as f:
        assert f.read() == payload


def test_schedule_job_type_five_field_cron_and_list_users_has_2fa(tmp_path):
    db = Database(str(tmp_path / "sched.db"))
    auth = init_auth(db)
    auth.create_user("admin", "adminpass123", "admin")
    auth.create_user("op1", "operator1234", "operator")
    db.execute("UPDATE users SET totp_secret = 'JBSWY3DPEHPK3PXP' WHERE username = 'admin'")

    users = {u["username"]: u for u in auth.list_users()}
    assert users["admin"]["has_2fa"] is True
    assert users["op1"]["has_2fa"] is False

    sid = db.create_schedule(
        name="Nightly Archive",
        source_id="src-smb-1",
        cron="15 2 * * *",
        tapes=["HDA044L6"],
        job_type="archive",
        source_config={"source_id": "src-smb-1", "source_path": "smb://nas/share", "source_type": "smb"},
    )
    schedules = db.get_schedules()
    assert schedules[0]["job_type"] == "archive"

    # Update schedule job_type and 5-field cron
    assert db.update_schedule(sid, job_type="backup", cron="30 3 * * mon") is True
    updated = [s for s in db.get_schedules() if s["id"] == sid][0]
    assert updated["job_type"] == "backup"
    assert updated["cron"] == "30 3 * * mon"

    # Direct cron next_run computation and APScheduler trigger build for 5-field cron
    next_dt = BackupScheduler.compute_next_run_for_cron("30 3 * * mon")
    assert next_dt is not None
    assert next_dt.hour == 3 and next_dt.minute == 30
    trigger = BackupScheduler._build_cron_trigger("30 3 * * mon")
    assert trigger is not None
