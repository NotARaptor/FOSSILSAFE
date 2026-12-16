import hashlib
import os
import time
from unittest.mock import MagicMock

import pytest

from backend.archival_policy import (
    ARCHIVAL_POLICY_DELETE_SOURCE,
    ARCHIVAL_POLICY_NONE,
    normalize_archival_policy,
    resolve_job_archival_policy,
)
from backend.backup_engine import BackupEngine
from backend.database import Database
from backend.scheduler import BackupScheduler
from backend.services.job_service import JobService
from backend.tape.vtl import VirtualTapeController


def _make_source_manager(source_root: str):
    mgr = MagicMock()
    mgr.get_source.return_value = {
        "id": "src-local",
        "source_type": "local",
        "source_path": source_root,
    }
    return mgr


def _setup_vtl_and_db(tmp_path):
    data_dir = tmp_path / "data"
    vtl_root = tmp_path / "vtl"
    data_dir.mkdir()
    vtl_root.mkdir()
    os.environ["FOSSILSAFE_DATA_DIR"] = str(data_dir)
    os.environ["VTL_ROOT"] = str(vtl_root)

    db = Database(str(data_dir / "test.db"))
    vtl = VirtualTapeController()
    vtl.initialize()
    inv = vtl.scan_barcodes()
    barcode = next(i["barcode"] for i in inv if i["type"] == "slot")
    vtl.load_tape(barcode, 0)
    vtl.format_tape(0, label="ARCH01")
    vtl.unload_tape(0)
    db.add_tape(barcode, slot=0)
    return db, vtl, barcode


def test_archival_policy_normalization_and_validation():
    assert normalize_archival_policy(None) == ARCHIVAL_POLICY_NONE
    assert normalize_archival_policy("standard") == ARCHIVAL_POLICY_NONE
    assert normalize_archival_policy("delete_source") == ARCHIVAL_POLICY_DELETE_SOURCE
    assert normalize_archival_policy("delete_source_after_verify") == ARCHIVAL_POLICY_DELETE_SOURCE

    with pytest.raises(ValueError):
        normalize_archival_policy("purge_everything_now")

    with pytest.raises(ValueError):
        resolve_job_archival_policy("backup", "delete_source")

    with pytest.raises(ValueError):
        resolve_job_archival_policy("archive", "delete_source", verify_enabled=False)

    with pytest.raises(ValueError):
        resolve_job_archival_policy("archive", "delete_source", confirm_archive_delete=False, require_confirmation=True)

    assert resolve_job_archival_policy("archive", "delete_source", confirm_archive_delete=True, require_confirmation=True) == ARCHIVAL_POLICY_DELETE_SOURCE


def test_job_service_blocks_unconfirmed_or_invalid_archive_policies(tmp_path):
    db = Database(str(tmp_path / "jobs.db"))
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    svc = JobService(db, MagicMock(), MagicMock(), MagicMock(), MagicMock(), MagicMock())

    ok, msg = svc.create_job({
        "name": "bad-backup-policy",
        "job_type": "backup",
        "source_path": str(src_dir),
        "archival_policy": "delete_source",
        "preflight_passed": True,
    })
    assert ok is False and "archive jobs" in msg.lower()

    ok, msg = svc.create_job({
        "name": "unconfirmed-archive",
        "job_type": "archive",
        "source_path": str(src_dir),
        "archival_policy": "delete_source",
        "confirm_archive_delete": False,
        "preflight_passed": True,
    })
    assert ok is False and "confirmation" in msg.lower()


def test_scheduled_archive_vs_backup_and_upgrade_safety(tmp_path, monkeypatch):
    source_root = tmp_path / "sched_src"
    source_root.mkdir()
    target_file = source_root / "artifact.bin"
    payload = b"scheduled archive payload" * 100
    target_file.write_bytes(payload)

    db, vtl, barcode = _setup_vtl_and_db(tmp_path)
    src_mgr = _make_source_manager(str(source_root))
    engine = BackupEngine(db, vtl, MagicMock(), MagicMock(), src_mgr)
    monkeypatch.setattr("backend.backup_engine.get_data_dir", lambda: str(tmp_path / "data"))
    monkeypatch.setattr(engine, "preflight_check", lambda job: (True, []))

    # Legacy/unconfirmed archive schedule without explicit confirm_archive_delete must NOT delete source
    legacy_sid = db.create_schedule(
        name="Legacy Archive",
        source_id="src-local",
        cron="0 2 * * *",
        tapes=[barcode],
        job_type="archive",
        source_config={"source_id": "src-local", "source_path": str(source_root), "source_type": "local"},
    )
    created_jobs = []
    orig_create = db.create_job

    def capture_create_job(*args, **kwargs):
        jid = orig_create(*args, **kwargs)
        created_jobs.append(jid)
        return jid

    db.create_job = capture_create_job
    sched = BackupScheduler(db, engine, MagicMock())
    monkeypatch.setattr("threading.Thread", lambda target, args=(), daemon=True: MagicMock(start=lambda: target(*args)))

    sched._execute_scheduled_backup(legacy_sid)
    assert created_jobs
    legacy_job = db.get_job(created_jobs[-1])
    assert legacy_job["archival_policy"] == "none"
    assert target_file.exists()

    # Explicitly confirmed Archive schedule deletes verified source file cleanly
    confirmed_sid = db.create_schedule(
        name="Confirmed Archive",
        source_id="src-local",
        cron="0 3 * * *",
        tapes=[barcode],
        job_type="archive",
        archival_policy="delete_source",
        confirm_archive_delete=True,
        source_config={"source_id": "src-local", "source_path": str(source_root), "source_type": "local"},
    )
    sched._execute_scheduled_backup(confirmed_sid)
    arch_job = db.get_job(created_jobs[-1])
    assert arch_job["job_type"] == "archive"
    assert arch_job["archival_policy"] == "delete_source"
    assert arch_job["status"] == "completed"
    assert not target_file.exists()

    audits = db.get_audit_log(limit=20)
    assert any(a["action"] == "archival_source_cleanup" for a in audits)
    db.close()


def test_archival_safety_guards_failures_cancel_verify_and_modified_files(tmp_path, monkeypatch):
    source_root = tmp_path / "guard_src"
    source_root.mkdir()
    unchanged = source_root / "keep_until_ok.txt"
    unchanged.write_text("safe data")
    modified = source_root / "edited_after_backup.txt"
    modified.write_text("v1")

    db, vtl, barcode = _setup_vtl_and_db(tmp_path)
    src_mgr = _make_source_manager(str(source_root))
    engine = BackupEngine(db, vtl, MagicMock(), MagicMock(), src_mgr)
    monkeypatch.setattr("backend.backup_engine.get_data_dir", lambda: str(tmp_path / "data"))
    monkeypatch.setattr(engine, "preflight_check", lambda job: (True, []))

    # 1. Backup job with tampered archival_policy must NEVER delete
    b_jid = db.create_job("bkp", source_id="src-local", source_path=str(source_root), tapes=[barcode], job_type="backup", verify=True, archival_policy="delete_source")
    db.update_job_status(b_jid, "completed")
    db.add_archived_file(job_id=b_jid, tape_barcode=barcode, file_path=str(unchanged), file_path_on_tape="keep_until_ok.txt", file_size=9, checksum="abc", file_mtime=unchanged.stat().st_mtime)
    engine.execute_archival_policy(b_jid)
    assert unchanged.exists()

    # 2. Failed, cancelled, or verify=0 archive jobs must NEVER delete
    for st, vflag in [("failed", True), ("cancelled", True), ("completed", False)]:
        jid = db.create_job(f"arch-{st}", source_id="src-local", source_path=str(source_root), tapes=[barcode], job_type="archive", verify=vflag, archival_policy="delete_source")
        db.update_job_status(jid, st)
        db.add_archived_file(job_id=jid, tape_barcode=barcode, file_path=str(unchanged), file_path_on_tape="keep_until_ok.txt", file_size=9, checksum="abc", file_mtime=unchanged.stat().st_mtime)
        engine.execute_archival_policy(jid)
        assert unchanged.exists()

    # 3. File modified after backup is protected, and partial skip sets job status to warning
    old_mtime = modified.stat().st_mtime - 60
    old_size = modified.stat().st_size
    modified.write_text("v2-modified-larger")

    p_jid = db.create_job("arch-partial", source_id="src-local", source_path=str(source_root), tapes=[barcode], job_type="archive", verify=True, archival_policy="delete_source")
    db.update_job_status(p_jid, "completed")
    db.add_archived_file(job_id=p_jid, tape_barcode=barcode, file_path=str(unchanged), file_path_on_tape="keep_until_ok.txt", file_size=unchanged.stat().st_size, checksum="sum1", file_mtime=unchanged.stat().st_mtime)
    db.add_archived_file(job_id=p_jid, tape_barcode=barcode, file_path=str(modified), file_path_on_tape="edited_after_backup.txt", file_size=old_size, checksum="sum2", file_mtime=old_mtime)

    engine.execute_archival_policy(p_jid)
    assert not unchanged.exists()
    assert modified.exists()
    updated_job = db.get_job(p_jid)
    assert updated_job["status"] == "warning"

    # 4. Ambiguous/unsupported policy fails safely without touching remaining file
    amb_jid = db.create_job("arch-amb", source_id="src-local", source_path=str(source_root), tapes=[barcode], job_type="archive", verify=True, archival_policy="purge_ambiguous")
    db.update_job_status(amb_jid, "completed")
    engine.execute_archival_policy(amb_jid)
    assert modified.exists()
    assert db.get_job(amb_jid)["status"] == "warning"
    db.close()
