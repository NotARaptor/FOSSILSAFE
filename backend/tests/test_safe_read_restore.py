import hashlib
import os
from pathlib import Path
from unittest.mock import Mock

from flask import Flask

from backend.advanced_restore import AdvancedRestoreEngine
from backend.auth import init_auth
from backend.database import Database
from backend.routes.verification import verification_bp
from backend.services.job_service import JobService
from backend.services.restore_service import RestoreService


def _setup_db(tmp_path):
    db_path = str(tmp_path / "test_phase1.db")
    db = Database(db_path)
    db.update_tape_inventory([
        {"barcode": "HDA044L6", "slot": 1, "status": "available", "ltfs_formatted": True, "used_bytes": 65536},
        {"barcode": "CLN119CU", "slot": 16, "status": "available", "is_cleaning_tape": True, "cleaning_remaining_uses": 50},
    ])
    return db


def test_verification_route_rejects_cleaning_and_placeholder_tapes(tmp_path):
    db = _setup_db(tmp_path)
    auth = init_auth(db)
    auth.create_user("admin", "adminpass123", "admin")
    token = auth.login("admin", "adminpass123")
    headers = {"Authorization": f"Bearer {token}"}

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["db"] = db
    app.config["verification_service"] = Mock()
    app.register_blueprint(verification_bp, url_prefix="/api/verification")

    client = app.test_client()

    res_cln = client.post("/api/verification/start", json={"tapes": ["CLN119CU"]}, headers=headers)
    assert res_cln.status_code == 400
    assert "Cleaning cartridge" in res_cln.get_json()["error"]["message"]

    res_empty = client.post("/api/verification/start", json={"tapes": [""]}, headers=headers)
    assert res_empty.status_code == 400

    res_ok = client.post("/api/verification/start", json={"tapes": ["HDA044L6"]}, headers=headers)
    assert res_ok.status_code == 200


def test_job_service_blocks_verify_restore_and_resolves_archive_source(tmp_path):
    db = _setup_db(tmp_path)
    src_dir = tmp_path / "archive_src"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("hello")

    source_manager = Mock()
    source_manager.get_source = Mock(return_value={
        "id": "src_local_1",
        "source_type": "local",
        "source_path": str(src_dir),
    })
    backup_engine = Mock()
    backup_engine.start_backup_job = Mock()
    svc = JobService(db, backup_engine, Mock(), Mock(), Mock(), source_manager)

    ok_v, err_v = svc.create_job({"name": "bad_verify", "job_type": "verify", "tapes": ["HDA044L6"]})
    assert not ok_v
    assert "/api/verification/start" in err_v

    ok_r, err_r = svc.create_job({"name": "bad_restore", "job_type": "restore", "tapes": ["HDA044L6"]})
    assert not ok_r
    assert "/api/restore/start" in err_r

    ok_cln, err_cln = svc.create_job({
        "name": "bad_cln",
        "job_type": "backup",
        "source_path": str(src_dir),
        "tapes": ["CLN119CU"],
        "preflight_passed": True,
    })
    assert not ok_cln
    assert "Cleaning cartridge" in err_cln

    ok_arch, jid = svc.create_job({
        "name": "valid_archive",
        "job_type": "archive",
        "source_id": "src_local_1",
        "tapes": ["HDA044L6"],
        "preflight_passed": True,
    })
    assert ok_arch is True
    job = db.get_job(jid)
    assert job["job_type"] == "archive"
    assert job["smb_path"] == str(src_dir)


def test_simulation_restore_performs_zero_destination_writes_and_keeps_distinct_ids(tmp_path):
    db = _setup_db(tmp_path)
    tape_mount = tmp_path / "ltfs_mount"
    tape_mount.mkdir()
    payload = b"simulated-restore-content"
    (tape_mount / "file_v1.txt").write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()

    jid1 = db.create_job("b1", source_path="/src", tapes=["HDA044L6"])
    jid2 = db.create_job("b2", source_path="/src", tapes=["HDA044L6"])
    db.add_archived_file(jid1, "HDA044L6", "/src/Report.txt", 10, checksum=digest, file_path_on_tape="file_v1.txt")
    db.add_archived_file(jid2, "HDA044L6", "/src/Report.txt", len(payload), checksum=digest, file_path_on_tape="file_v1.txt")
    rows = sorted(db.search_archived_files(query="Report.txt"), key=lambda r: r["id"])
    assert len(rows) == 2
    f1, f2 = rows[0]["id"], rows[1]["id"]
    assert f1 != f2

    tc = Mock()
    tc.mount_ltfs = Mock(return_value=str(tape_mount))
    tc.unmount_ltfs = Mock()
    tc.load_tape = Mock()
    tc.unload_tape = Mock()

    adv = AdvancedRestoreEngine(db, tc, Mock())
    svc = RestoreService(db, Mock(), adv, tc)

    import tempfile
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp_dest:
        dest_dir = Path(tmp_dest) / "RestoreDest" / "CaseSensitive"
        ok, result = svc.initiate_restore({
            "files": [{"id": f2, "file_path": "/src/Report.txt"}],
            "destination": str(dest_dir),
            "simulation_mode": True,
            "confirm": True,
        })
        assert ok is True, result

        # Run synchronously to verify zero writes to dest_dir
        completed = adv.execute_restore_with_prompts(result["restore_id"], simulation_mode=True)
        assert completed is True
        assert not dest_dir.exists()
        job_rec = db.get_restore_job(result["restore_id"])
        assert job_rec["files_restored"] == 1
