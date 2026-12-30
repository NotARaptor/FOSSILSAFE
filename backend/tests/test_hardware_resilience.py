import hashlib
import os
import sqlite3
import threading
import time
from unittest.mock import MagicMock

from backend.database import Database
from backend.drive_reservations import DriveReservationManager
from backend.streaming_pipeline import PipelineConfig, StreamingBackupPipeline
from backend.tape.runner import CommandHistory
from backend.tape_spanning import TapeSpanningManager


def test_is_tape_locked_fails_closed_on_invalid_date(tmp_path):
    db = Database(str(tmp_path / "test.db"))
    try:
        conn = db._get_conn()
        conn.execute(
            "INSERT INTO tapes (barcode, status, retention_expires_at, worm_lock) VALUES (?, 'available', ?, 1)",
            ("BAD001L6", "not-a-timestamp"),
        )
        conn.execute(
            "INSERT INTO tapes (barcode, status, retention_expires_at, worm_lock) VALUES (?, 'available', ?, 1)",
            ("EXP001L6", "2020-01-01T00:00:00+00:00"),
        )
        conn.execute(
            "INSERT INTO tapes (barcode, status, retention_expires_at, worm_lock) VALUES (?, 'available', ?, 1)",
            ("FUT001L6", "2099-01-01T00:00:00+00:00"),
        )
        conn.commit()

        assert db.is_tape_locked("BAD001L6") is True
        assert db.is_tape_locked("EXP001L6") is False
        assert db.is_tape_locked("FUT001L6") is True
    finally:
        db.pool.close_all()


def test_drive_reservations_isolated_by_library_id():
    mgr = DriveReservationManager()
    ok1, _ = mgr.acquire(0, "verify", "job-1", library_id="lib-a")
    ok2, _ = mgr.acquire(0, "verify", "job-2", library_id="lib-b")
    ok3, reason = mgr.acquire(0, "backup", "job-3", library_id="lib-a")

    assert ok1 is True
    assert ok2 is True
    assert ok3 is False
    assert "lib-a" in (reason or "")

    mgr.release(0, "job-1", library_id="lib-a")
    ok4, _ = mgr.acquire(0, "backup", "job-3", library_id="lib-a")
    assert ok4 is True


def test_replace_from_backup_restores_audit_head(tmp_path):
    db_path = tmp_path / "live.db"
    backup_path = tmp_path / "backup.db"
    backup_head = tmp_path / "backup.db.audit-head"
    live_head = tmp_path / "live.db.audit-head"

    db = Database(str(db_path))
    try:
        db.add_audit_log("test_event", "admin", "before backup")
        src = db._get_conn()
        dst = sqlite3.connect(str(backup_path))
        src.backup(dst)
        dst.close()

        if live_head.exists():
            backup_head.write_bytes(live_head.read_bytes())
        else:
            backup_head.write_text("0" * 64)

        db.add_audit_log("test_event", "admin", "after backup")
        db.replace_from_backup(str(backup_path), audit_head_path=str(backup_head))

        if backup_head.exists():
            assert live_head.exists()
            assert live_head.read_bytes() == backup_head.read_bytes()
    finally:
        db.pool.close_all()


def test_command_history_thread_safe():
    hist = CommandHistory(limit=50)
    errors = []

    def worker(idx):
        try:
            for i in range(40):
                hist.add({"command": ["echo", str(idx), str(i)], "rc": 0})
                _ = hist.to_list()
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(hist.to_list()) <= 50


def test_tape_spanning_wait_for_tape_no_lost_wakeup():
    controller = MagicMock()
    controller.load_tape.return_value = True
    mgr = TapeSpanningManager(tape_controller=controller)
    session = mgr.create_session(job_id=42, initial_tape="TAPE01", drive=0)
    assert session is not None

    assert mgr.request_tape_change(42, "Tape full") is True
    # Provide before wait starts to verify no lost wakeup when wait_for_tape runs
    assert mgr.provide_next_tape(42, "TAPE02") is True
    assert mgr.wait_for_tape(42, timeout=2) is True


def test_streaming_pipeline_fails_closed_without_encryption_password(tmp_path):
    src = tmp_path / "file.bin"
    src.write_bytes(b"hello world")
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    db = Database(str(tmp_path / "stream.db"))
    try:
        controller = MagicMock()
        controller.load_tape.return_value = True
        controller.mount_ltfs.return_value = str(mnt)
        cfg = PipelineConfig(enabled=True, staging_dir=str(tmp_path / "stage"))
        pipeline = StreamingBackupPipeline(
            db=db,
            tape_controller=controller,
            smb_client=None,
            socketio=None,
            config=cfg,
        )
        ok = pipeline.execute_streaming_backup(
            job_id=99,
            source_path=str(tmp_path),
            tape_barcode="STR001L6",
            credential=None,
            drive=0,
            file_list=[{
                "path": str(src),
                "relative_path": "file.bin",
                "size": 11,
                "checksum": hashlib.sha256(b"hello world").hexdigest(),
            }],
            compression="none",
            encryption="software",
            encryption_password=None,
        )
        assert ok is False
    finally:
        db.pool.close_all()


def test_restore_rejects_symlink_on_tape(tmp_path):
    from backend.backup_engine import BackupEngine

    db = Database(str(tmp_path / "rest.db"))
    try:
        engine = BackupEngine(db=db, tape_controller=MagicMock(), smb_client=None)
        mnt = tmp_path / "mnt"
        mnt.mkdir()
        secret = tmp_path / "outside.txt"
        secret.write_text("secret")
        link = mnt / "evil.txt"
        os.symlink(secret, link)
        dest = tmp_path / "dest"
        dest.mkdir()

        ok, msg = engine._restore_single_file(
            mount_point=str(mnt),
            tape_path="evil.txt",
            destination=str(dest),
            expected_checksum="",
            compression="none",
            verify=False,
            allow_overwrite=False,
        )
        assert ok is False
        assert "mount point" in msg.lower() or "symlink" in msg.lower()
    finally:
        db.pool.close_all()


def test_streaming_pipeline_disables_hw_encryption_in_finally(tmp_path):
    src = tmp_path / "file.bin"
    src.write_bytes(b"payload")
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    db = Database(str(tmp_path / "stream_hw.db"))
    try:
        controller = MagicMock()
        controller.load_tape.return_value = True
        controller.mount_ltfs.return_value = str(mnt)
        controller.enable_hardware_encryption.return_value = False

        cfg = PipelineConfig(enabled=True, staging_dir=str(tmp_path / "stage"))
        pipeline = StreamingBackupPipeline(
            db=db,
            tape_controller=controller,
            smb_client=None,
            socketio=None,
            config=cfg,
        )
        ok = pipeline.execute_streaming_backup(
            job_id=100,
            source_path=str(tmp_path),
            tape_barcode="HW0001L6",
            credential=None,
            drive=0,
            file_list=[{"path": str(src), "relative_path": "file.bin", "size": 7}],
            compression="none",
            encryption="hardware",
            encryption_password=None,
        )
        assert ok is False
        controller.disable_hardware_encryption.assert_called_once_with(drive=0)
    finally:
        db.pool.close_all()


def test_connection_pool_close_all_retires_other_thread_connections(tmp_path):
    db = Database(str(tmp_path / "pool_close.db"), pool_size=4)
    checked_out = threading.Event()
    release_worker = threading.Event()
    worker_errors = []

    def worker():
        conn = None
        try:
            conn = db.pool.get_connection()
            conn.execute("SELECT 1").fetchone()
            checked_out.set()
            assert release_worker.wait(timeout=5.0)
            conn.execute("SELECT 1").fetchone()
        except Exception as exc:
            worker_errors.append(exc)
        finally:
            if conn is not None:
                db.pool.return_connection(conn)

    t = threading.Thread(target=worker)
    t.start()
    assert checked_out.wait(timeout=5.0)
    db.pool.close_all()
    release_worker.set()
    t.join(timeout=5.0)
    assert worker_errors == []
    assert len(db.pool._checked_out) == 0
    assert len(db.pool._retired_connections) == 0
