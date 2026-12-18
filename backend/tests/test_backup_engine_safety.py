"""Regression tests for BackupEngine cartridge safety, reservations, cleanup, and signing integrity."""

import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend.backup_engine import BackupEngine
from backend.database import Database
from backend.smb_client import SMBClient
from backend.utils.validation import validate_data_tape_eligibility


def _make_engine(tmp_path):
    db = Database(str(tmp_path / "be_safety.db"), pool_size=4, pool_timeout=2)
    tc = MagicMock()
    tc._get_mounted_tape.side_effect = lambda d=0: getattr(tc, "_current_barcode", None)
    tc.load_tape.side_effect = lambda bc, drive=0: setattr(tc, "_current_barcode", bc) or True
    mnt = tmp_path / "ltfs_mnt"
    mnt.mkdir(parents=True, exist_ok=True)
    tc.mount_ltfs.return_value = str(mnt)
    tc.unmount_ltfs.return_value = True
    tc.unload_tape.return_value = True
    engine = BackupEngine(db=db, tape_controller=tc, smb_client=MagicMock(), socketio=None)
    return db, tc, mnt, engine


def test_archive_deletion_safeguards_remain_hard_disabled():
    assert BackupEngine.supports_atomic_local_verified_delete is False
    assert SMBClient.supports_atomic_verified_delete is False


def test_catalog_signing_failure_fails_job_without_unsigned_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "data"))
    db, tc, mnt, engine = _make_engine(tmp_path)
    try:
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_bytes(b"hello world")
        db.add_tape("TP0001L6", 1)
        job_id = db.create_job("sig_fail", source_path=str(src), tapes=["TP0001L6"], verify=False)

        with patch("backend.catalog_security.sign_catalog", side_effect=RuntimeError("HSM/key offline")):
            engine.start_backup_job(job_id)

        finished = db.get_job(job_id)
        assert finished["status"] == "failed"
        assert not (mnt / "FOSSILSAFE_CATALOG.json").exists()
        assert not (mnt / "FOSSILSAFE_CATALOGS" / f"job_{job_id}.json").exists()
        tc.unload_tape.assert_called_once_with(drive=0)
        assert db.get_tape("TP0001L6")["status"] == "available"
        assert db.get_tape("TP0001L6")["reserved_by_job"] is None
    finally:
        db.close()


def test_unmount_and_unload_failures_block_completed_and_keep_tape_non_available(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FOSSILSAFE_CATALOG_KEY_DIR", str(tmp_path / "keys"))
    db, tc, mnt, engine = _make_engine(tmp_path)
    try:
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_bytes(b"payload")
        db.add_tape("TP0002L6", 2)
        job_id = db.create_job("unload_fail", source_path=str(src), tapes=["TP0002L6"], verify=False)

        tc.unload_tape.side_effect = RuntimeError("mtx unload jam")
        engine.start_backup_job(job_id)

        finished = db.get_job(job_id)
        assert finished["status"] == "failed"
        tape = db.get_tape("TP0002L6")
        assert tape["status"] == "error"
        tc.unload_tape.assert_called_once_with(drive=0)
    finally:
        db.close()


def test_reservation_ownership_and_mounted_barcode_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "data"))
    db, tc, mnt, engine = _make_engine(tmp_path)
    try:
        src = tmp_path / "src"
        src.mkdir()
        (src / "a.txt").write_bytes(b"payload")
        db.add_tape("RSV001L6", 1)
        db.reserve_tape("RSV001L6", job_id=999)

        ok, err = validate_data_tape_eligibility(["RSV001L6"], db=db, operation="backup")
        assert ok is False
        assert "999" in err

        job_id = db.create_job("conflict", source_path=str(src), tapes=["RSV001L6"], verify=False)
        engine.start_backup_job(job_id)
        assert db.get_job(job_id)["status"] == "failed"
        tc.load_tape.assert_not_called()

        # Mounted wrong barcode abort
        db.add_tape("EXP001L6", 2)
        tc._get_mounted_tape.side_effect = None
        tc._get_mounted_tape.return_value = "WRONG9L6"
        tc.load_tape.side_effect = None
        tc.load_tape.return_value = True
        job_id2 = db.create_job("wrong_bc", source_path=str(src), tapes=["EXP001L6"], verify=False)
        engine.start_backup_job(job_id2)
        assert db.get_job(job_id2)["status"] == "failed"
        tc.mount_ltfs.assert_not_called()
        tc.unload_tape.assert_called_once_with(drive=0)
    finally:
        db.close()
