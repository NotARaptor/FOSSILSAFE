import hashlib
import io
import os
import subprocess
import threading
import time
import tracemalloc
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
from backend.smb_client import SMBClient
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
    engine.supports_atomic_local_verified_delete = True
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
    engine.supports_atomic_local_verified_delete = True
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
    unchanged_sha = hashlib.sha256(b"safe data").hexdigest()
    mod_sha = hashlib.sha256(b"v1").hexdigest()
    db.add_archived_file(job_id=p_jid, tape_barcode=barcode, file_path=str(unchanged), file_path_on_tape="keep_until_ok.txt", file_size=unchanged.stat().st_size, checksum=unchanged_sha, file_mtime=unchanged.stat().st_mtime)
    db.add_archived_file(job_id=p_jid, tape_barcode=barcode, file_path=str(modified), file_path_on_tape="edited_after_backup.txt", file_size=old_size, checksum=mod_sha, file_mtime=old_mtime)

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


def _create_completed_archive_job(
    db,
    source_type,
    source_path,
    barcode,
    files,
    *,
    job_type="archive",
    status="completed",
    verify=True,
    archival_policy="delete_source",
):
    jid = db.create_job(
        f"arch-{source_type}",
        source_id=f"src-{source_type}",
        source_path=source_path,
        tapes=[barcode],
        job_type=job_type,
        verify=verify,
        archival_policy=archival_policy,
    )
    db.update_job_status(jid, status)
    for f in files:
        db.add_archived_file(
            job_id=jid,
            tape_barcode=barcode,
            file_path=f["file_path"],
            file_path_on_tape=f["rel_path"],
            file_size=f["size"],
            checksum=f["checksum"],
            file_mtime=f.get("mtime"),
        )
    return jid


class _FakeSMBBackend:
    """In-memory fake SMB source with controllable stat/stream faults."""

    def __init__(self, initial_files=None, supports_atomic_verified_delete=False):
        self.supports_atomic_verified_delete = supports_atomic_verified_delete
        self.files = dict(initial_files or {})
        self.stat_override = None
        self.stream_override = None
        self.post_hash_hook = None
        self.deleted_paths = []
        self.stat_calls = 0

    def stat_file(self, share_path, username, password, remote_path, domain=None):
        self.stat_calls += 1
        if self.stat_override is not None:
            res = self.stat_override(remote_path, self.stat_calls)
            if res != "__USE_REAL__":
                return res
        entry = self.files.get(remote_path)
        if not entry:
            return {"missing": True}
        data = entry["data"]
        mtime = float(entry["mtime"])
        return {
            "size": len(data),
            "mtime": mtime,
            "create_time_raw": entry.get("create_time_raw", f"crt-{mtime}"),
            "write_time_raw": entry.get("write_time_raw", f"raw-{mtime}"),
            "change_time_raw": entry.get("change_time_raw", f"chg-{mtime}"),
            "file_id": entry.get("file_id", f"fid-{remote_path}-{entry.get('gen', 1)}"),
            "is_dir": entry.get("is_dir", False),
            "is_reparse": entry.get("is_reparse", False),
        }

    def stream_checksum(
        self,
        share_path,
        username,
        password,
        remote_path,
        domain=None,
        algorithm="sha256",
        chunk_size=1048576,
        cancel_check=None,
        expected_size=None,
    ):
        if self.stream_override is not None:
            res = self.stream_override(remote_path, cancel_check)
            if res != "__USE_REAL__":
                return res
        entry = self.files.get(remote_path)
        if not entry:
            return {"ok": False, "error": "missing"}
        data = entry["data"]
        hasher = hashlib.new(algorithm)
        read_bytes = 0
        for off in range(0, len(data), chunk_size):
            if cancel_check and cancel_check():
                return {"ok": False, "cancelled": True, "error": "cancelled", "bytes_read": read_bytes}
            chunk = data[off : off + chunk_size]
            hasher.update(chunk)
            read_bytes += len(chunk)
        if self.post_hash_hook:
            self.post_hash_hook(remote_path, self)
        return {"ok": True, "checksum": hasher.hexdigest(), "bytes_read": read_bytes, "algorithm": algorithm}

    def delete_file(self, share_path, username, password, remote_path, domain=None, treat_missing_as_success=True):
        if remote_path not in self.files:
            return bool(treat_missing_as_success)
        if self.files.get(remote_path, {}).get("fail_delete"):
            return False
        self.deleted_paths.append(remote_path)
        self.files.pop(remote_path, None)
        return True


def _make_smb_source_mgr(share_path="//nas/share"):
    mgr = MagicMock()
    mgr.get_source.return_value = {
        "id": "src-smb",
        "source_type": "smb",
        "source_path": share_path,
        "username": "u",
        "password": "p",
        "domain": "DOM",
    }
    return mgr


def test_local_archival_content_integrity_mtime_and_checksum_guards(tmp_path):
    """Covers scenarios 1-7, 11, 22 for local sources."""
    src = tmp_path / "local_src"
    src.mkdir()
    db_path = tmp_path / "local_arch.db"
    db = Database(str(db_path))
    db.add_tape("T001L6", slot=0)
    engine = BackupEngine(db, MagicMock(), MagicMock(), MagicMock(), _make_source_manager(str(src)))
    engine.supports_atomic_local_verified_delete = True

    # 1. Unchanged verified file (with sha256: prefix & valid content) permits deletion
    f_ok = src / "ok.bin"
    ok_bytes = b"exact verified payload"
    f_ok.write_bytes(ok_bytes)
    ok_sha = hashlib.sha256(ok_bytes).hexdigest()

    # 2. Same size, different content, preserved mtime -> must be RETAINED (Scenario 2 & 3)
    f_same_size = src / "same_size.bin"
    orig_payload = b"AAAA1111"
    f_same_size.write_bytes(orig_payload)
    orig_st = f_same_size.stat()
    f_same_size.write_bytes(b"BBBB2222")
    os.utime(f_same_size, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))

    # 3. Changed content modified within 1s tolerance window (+0.2s) -> must be RETAINED (Scenario 4)
    f_within_1s = src / "within_1s.bin"
    w_orig = b"0123456789"
    f_within_1s.write_bytes(w_orig)
    w_st = f_within_1s.stat()
    f_within_1s.write_bytes(b"9876543210")
    os.utime(f_within_1s, (w_st.st_atime, w_st.st_mtime + 0.2))

    # 4. Missing checksum -> RETAINED (Scenario 5)
    f_missing_ck = src / "no_ck.bin"
    f_missing_ck.write_bytes(b"no-ck-data")

    # 5. Invalid / unsupported checksum -> RETAINED (Scenario 6)
    f_bad_ck = src / "bad_ck.bin"
    f_bad_ck.write_bytes(b"bad-ck-data")
    f_unsupported_alg = src / "unk_alg.bin"
    f_unsupported_alg.write_bytes(b"unk-alg-data")

    # 6. Scenario 22: Verified file ok2 cannot authorize unverified sibling other_file
    f_other = src / "other.bin"
    f_other.write_bytes(b"sensitive-other-content")

    jid = _create_completed_archive_job(
        db,
        "local",
        str(src),
        "T001L6",
        [
            {"file_path": str(f_ok), "rel_path": "ok.bin", "size": len(ok_bytes), "checksum": f"sha256:{ok_sha}", "mtime": f_ok.stat().st_mtime},
            {"file_path": str(f_same_size), "rel_path": "same_size.bin", "size": len(orig_payload), "checksum": hashlib.sha256(orig_payload).hexdigest(), "mtime": orig_st.st_mtime},
            {"file_path": str(f_within_1s), "rel_path": "within_1s.bin", "size": len(w_orig), "checksum": hashlib.sha256(w_orig).hexdigest(), "mtime": w_st.st_mtime},
            {"file_path": str(f_missing_ck), "rel_path": "no_ck.bin", "size": 10, "checksum": "", "mtime": f_missing_ck.stat().st_mtime},
            {"file_path": str(f_bad_ck), "rel_path": "bad_ck.bin", "size": 11, "checksum": "not-a-valid-hex", "mtime": f_bad_ck.stat().st_mtime},
            {"file_path": str(f_unsupported_alg), "rel_path": "unk_alg.bin", "size": 12, "checksum": f"blake99:{'a'*64}", "mtime": f_unsupported_alg.stat().st_mtime},
            {"file_path": str(f_other), "rel_path": "other.bin", "size": 23, "checksum": ok_sha, "mtime": f_other.stat().st_mtime},
        ],
    )

    engine.execute_archival_policy(jid)

    assert not f_ok.exists()
    assert f_same_size.exists() and f_same_size.read_bytes() == b"BBBB2222"
    assert f_within_1s.exists() and f_within_1s.read_bytes() == b"9876543210"
    assert f_missing_ck.exists()
    assert f_bad_ck.exists()
    assert f_unsupported_alg.exists()
    assert f_other.exists()
    assert db.get_job(jid)["status"] == "warning"
    db.close()


def test_local_symlink_race_replacement_cancellation_and_memory(tmp_path, monkeypatch):
    """Covers scenarios 12, 13, 14, 15, 20 for local files."""
    src = tmp_path / "race_src"
    src.mkdir()
    outside_target = tmp_path / "outside_secret.txt"
    outside_target.write_bytes(b"secret-keep")

    # Scenario 14: Symlink pointing to outside file (and symlink inside parent dir)
    link_file = src / "sym_link.txt"
    link_file.symlink_to(outside_target)
    ext_dir = tmp_path / "ext_dir"
    ext_dir.mkdir()
    ext_victim = ext_dir / "victim.txt"
    ext_victim.write_bytes(b"victim-keep")
    dir_link = src / "dir_link"
    dir_link.symlink_to(ext_dir)

    db = Database(str(tmp_path / "race.db"))
    db.add_tape("T002L6", slot=0)
    engine = BackupEngine(db, MagicMock(), MagicMock(), MagicMock(), _make_source_manager(str(src)))
    engine.supports_atomic_local_verified_delete = True

    sym_jid = _create_completed_archive_job(
        db,
        "local",
        str(src),
        "T002L6",
        [
            {"file_path": str(link_file), "rel_path": "sym_link.txt", "size": 11, "checksum": hashlib.sha256(b"secret-keep").hexdigest(), "mtime": outside_target.stat().st_mtime},
            {"file_path": str(dir_link / "victim.txt"), "rel_path": "dir_link/victim.txt", "size": 11, "checksum": hashlib.sha256(b"victim-keep").hexdigest(), "mtime": ext_victim.stat().st_mtime},
        ],
    )
    engine.execute_archival_policy(sym_jid)
    assert outside_target.exists()
    assert ext_victim.exists()

    # Scenario 12 & 13: Source replacement (atomic rename) or modification between hash and delete
    f_replace = src / "replaced.bin"
    payload = b"original-payload-data"
    f_replace.write_bytes(payload)
    alt = tmp_path / "replacement.bin"
    alt.write_bytes(b"NEW-REPLACED-PAYLOAD!")

    orig_os_stat = os.fstat
    calls = {"n": 0}
    orig_lstat = os.lstat

    def tamper_during_validation(path, *args, **kwargs):
        res = orig_lstat(path, *args, **kwargs)
        if str(path).endswith("replaced.bin"):
            calls["n"] += 1
            if calls["n"] == 2:
                # Replace inode between checksum verification and final pre-unlink check
                os.replace(alt, f_replace)
        return res

    monkeypatch.setattr(os, "lstat", tamper_during_validation)
    r_jid = _create_completed_archive_job(
        db,
        "local",
        str(src),
        "T002L6",
        [{"file_path": str(f_replace), "rel_path": "replaced.bin", "size": len(payload), "checksum": hashlib.sha256(payload).hexdigest(), "mtime": f_replace.stat().st_mtime}],
    )
    engine.execute_archival_policy(r_jid)
    monkeypatch.undo()
    assert f_replace.exists()

    # Scenario 15: Cancellation mid-stream prevents deletion
    f_cancel = src / "cancel_target.bin"
    big_chunk = b"X" * (2 * 1024 * 1024)
    f_cancel.write_bytes(big_chunk)
    c_jid = _create_completed_archive_job(
        db,
        "local",
        str(src),
        "T002L6",
        [{"file_path": str(f_cancel), "rel_path": "cancel_target.bin", "size": len(big_chunk), "checksum": hashlib.sha256(big_chunk).hexdigest(), "mtime": f_cancel.stat().st_mtime}],
    )
    cancel_evt = threading.Event()
    engine.cancel_flags[c_jid] = cancel_evt
    orig_os_read = os.read

    def cancel_mid_read(fd, n):
        chunk = orig_os_read(fd, n)
        if n == 1048576 and chunk:
            cancel_evt.set()
        return chunk

    monkeypatch.setattr(os, "read", cancel_mid_read)
    engine.execute_archival_policy(c_jid)
    monkeypatch.undo()
    assert f_cancel.exists()

    # Scenario 20: Large file (12 MiB) uses bounded memory (<2 MiB) via 1 MiB streaming chunks
    f_big = src / "large_12mb.bin"
    big_payload = (b"BOUNDED_MEM_BLOCK_" * 700000)[: 12 * 1024 * 1024 + 17]
    f_big.write_bytes(big_payload)
    b_jid = _create_completed_archive_job(
        db,
        "local",
        str(src),
        "T002L6",
        [{"file_path": str(f_big), "rel_path": "large_12mb.bin", "size": len(big_payload), "checksum": hashlib.sha256(big_payload).hexdigest(), "mtime": f_big.stat().st_mtime}],
    )
    tracemalloc.start()
    engine.execute_archival_policy(b_jid)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert not f_big.exists()
    assert peak < 2 * 1024 * 1024  # Strictly less than 2 MiB for a >12 MiB file
    db.close()


def test_smb_fail_closed_stat_metadata_stream_race_and_partial_cleanup(tmp_path):
    """Covers scenarios 1-4, 7-13, 15, 19, 22 for SMB archival deletion."""
    db = Database(str(tmp_path / "smb_arch.db"))
    db.add_tape("TSMB01", slot=0)
    src_mgr = _make_smb_source_mgr("//nas/share")

    p_ok = b"smb verified data"
    p_same_size = b"SMB_ORIG_1"
    p_within = b"SMB_WITHIN_1"
    p_race = b"SMB_RACE_PAYLOAD"
    p_partial_fail = b"SMB_FAIL_DEL"

    smb = _FakeSMBBackend({
        "ok.bin": {"data": p_ok, "mtime": 1700000000.0},
        "same_size_preserved.bin": {"data": b"SMB_EDIT_2", "mtime": 1700000000.0},  # same len=10, same mtime!
        "within_1s.bin": {"data": b"SMB_MOD_ED_1", "mtime": 1700000000.2},  # within +1s window!
        "stat_none.bin": {"data": p_ok, "mtime": 1700000000.0},
        "no_mtime.bin": {"data": p_ok, "mtime": 1700000000.0},
        "stream_err.bin": {"data": p_ok, "mtime": 1700000000.0},
        "incomplete.bin": {"data": p_ok, "mtime": 1700000000.0},
        "race_swapped.bin": {"data": p_race, "mtime": 1700000000.0, "file_id": "fid-1"},
        "fail_del.bin": {"data": p_partial_fail, "mtime": 1700000000.0, "fail_delete": True},
    }, supports_atomic_verified_delete=True)

    def stat_override(rel, _call):
        if rel == "stat_none.bin":
            return None  # stat_file failure returns None; retain safely
        if rel == "no_mtime.bin":
            return {"size": len(p_ok), "mtime": None}  # Unavailable mtime; retain safely
        return "__USE_REAL__"

    def stream_override(rel, _cancel):
        if rel == "stream_err.bin":
            return {"ok": False, "error": "NT_STATUS_CONNECTION_RESET", "bytes_read": 4}  # Scenario 10
        if rel == "incomplete.bin":
            return {"ok": True, "checksum": hashlib.sha256(p_ok[:5]).hexdigest(), "bytes_read": 5}  # Scenario 11
        return "__USE_REAL__"

    def post_hash(rel, backend):
        if rel == "race_swapped.bin":
            # Scenario 12: SMB file replaced after stream_checksum before post-hash stat_file check
            backend.files["race_swapped.bin"]["file_id"] = "fid-2"
            backend.files["race_swapped.bin"]["write_time_raw"] = "raw-modified"

    smb.stat_override = stat_override
    smb.stream_override = stream_override
    smb.post_hash_hook = post_hash

    engine = BackupEngine(db, MagicMock(), smb, MagicMock(), src_mgr)
    jid = _create_completed_archive_job(
        db,
        "smb",
        "//nas/share",
        "TSMB01",
        [
            {"file_path": "//nas/share/ok.bin", "rel_path": "ok.bin", "size": len(p_ok), "checksum": hashlib.sha256(p_ok).hexdigest(), "mtime": 1700000000.0},
            {"file_path": "//nas/share/same_size_preserved.bin", "rel_path": "same_size_preserved.bin", "size": len(p_same_size), "checksum": hashlib.sha256(p_same_size).hexdigest(), "mtime": 1700000000.0},
            {"file_path": "//nas/share/within_1s.bin", "rel_path": "within_1s.bin", "size": len(p_within), "checksum": hashlib.sha256(p_within).hexdigest(), "mtime": 1700000000.0},
            {"file_path": "//nas/share/stat_none.bin", "rel_path": "stat_none.bin", "size": len(p_ok), "checksum": hashlib.sha256(p_ok).hexdigest(), "mtime": 1700000000.0},
            {"file_path": "//nas/share/no_mtime.bin", "rel_path": "no_mtime.bin", "size": len(p_ok), "checksum": hashlib.sha256(p_ok).hexdigest(), "mtime": 1700000000.0},
            {"file_path": "//nas/share/stream_err.bin", "rel_path": "stream_err.bin", "size": len(p_ok), "checksum": hashlib.sha256(p_ok).hexdigest(), "mtime": 1700000000.0},
            {"file_path": "//nas/share/incomplete.bin", "rel_path": "incomplete.bin", "size": len(p_ok), "checksum": hashlib.sha256(p_ok).hexdigest(), "mtime": 1700000000.0},
            {"file_path": "//nas/share/race_swapped.bin", "rel_path": "race_swapped.bin", "size": len(p_race), "checksum": hashlib.sha256(p_race).hexdigest(), "mtime": 1700000000.0},
            {"file_path": "//nas/share/fail_del.bin", "rel_path": "fail_del.bin", "size": len(p_partial_fail), "checksum": hashlib.sha256(p_partial_fail).hexdigest(), "mtime": 1700000000.0},
        ],
    )

    engine.execute_archival_policy(jid)

    # ONLY ok.bin may be deleted; every other file must remain intact on share
    assert smb.deleted_paths == ["ok.bin"]
    for preserved in (
        "same_size_preserved.bin",
        "within_1s.bin",
        "stat_none.bin",
        "no_mtime.bin",
        "stream_err.bin",
        "incomplete.bin",
        "race_swapped.bin",
        "fail_del.bin",
    ):
        assert preserved in smb.files

    job = db.get_job(jid)
    assert job["status"] == "warning"

    # Scenario 19: Verify audit log & job logs clearly record deleted vs retained counts & reasons
    logs = [r["message"] for r in db.get_job_logs(jid)]
    assert any("1 deleted" in msg and "1 failed" in msg for msg in logs)
    audits = db.get_audit_log(limit=10)
    cleanup_audit = next(a for a in audits if a["action"] == "archival_source_cleanup")
    assert "deleted" in str(cleanup_audit["details"])
    assert "retained" in str(cleanup_audit["details"]) or "skipped_modified" in str(cleanup_audit["details"])
    db.close()


def test_real_smbclient_allinfo_and_streaming_checksum(tmp_path, monkeypatch):
    """Verifies SMBClient.stat_file (allinfo parsing) & SMBClient.stream_checksum (bounded pipe)."""
    monkeypatch.setenv("FOSSILSAFE_VAR_DIR", str(tmp_path))
    cli = SMBClient()

    allinfo_out = (
        "altname: report.bin\n"
        "create_time:    Wed Dec 16 12:00:00 2026 UTC\n"
        "access_time:    Wed Dec 16 12:01:00 2026 UTC\n"
        "write_time:     Wed Dec 16 12:05:30 2026 UTC\n"
        "change_time:    Wed Dec 16 12:05:31 2026 UTC\n"
        "attributes:     A (20)\n"
        "stream: [::$DATA], 1024 bytes\n"
        "file_id: 0x0000000000012345\n"
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout=allinfo_out, stderr=""),
    )
    st = cli.stat_file("//srv/share", "u", "p", "report.bin")
    assert isinstance(st, dict)
    assert st["size"] == 1024
    assert isinstance(st["mtime"], float) and st["mtime"] > 1700000000.0
    assert st["file_id"] == "0x0000000000012345"
    assert st["is_dir"] is False
    assert st["is_reparse"] is False

    # Directory without stream line returns is_dir=True, size=None; unparseable file returns None
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout="attributes: D (10)\n", stderr=""),
    )
    dir_st = cli.stat_file("//srv/share", "u", "p", "dir_only")
    assert isinstance(dir_st, dict) and dir_st["is_dir"] is True and dir_st["size"] is None

    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout="attributes: A (20)\n", stderr=""),
    )
    assert cli.stat_file("//srv/share", "u", "p", "missing_stream") is None

    # Streaming checksum handles bounded chunks + incomplete size check
    payload = b"stream-test-chunk-" * 200
    fake_proc = MagicMock()
    fake_proc.stdout = io.BytesIO(payload)
    fake_proc.stderr = io.BytesIO(b"")
    fake_proc.returncode = 0
    fake_proc.wait.return_value = 0
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: fake_proc)

    res = cli.stream_checksum("//srv/share", "u", "p", "report.bin", algorithm="sha256", chunk_size=512, expected_size=len(payload))
    assert res["ok"] is True
    assert res["bytes_read"] == len(payload)
    assert res["checksum"] == hashlib.sha256(payload).hexdigest()

    fake_trunc = MagicMock()
    fake_trunc.stdout = io.BytesIO(payload[:100])
    fake_trunc.stderr = io.BytesIO(b"")
    fake_trunc.returncode = 0
    fake_trunc.wait.return_value = 0
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: fake_trunc)
    trunc_res = cli.stream_checksum("//srv/share", "u", "p", "report.bin", algorithm="sha256", expected_size=len(payload))
    assert trunc_res["ok"] is False

    # Real Debian 4.17.12 smbclient allinfo format: 12-hour AM/PM timestamp without file_id line
    debian_allinfo = (
        "altname: sample.txt\n"
        "create_time:    Wed Dec 16 11:44:52 PM 2026 UTC\n"
        "access_time:    Wed Dec 16 11:44:52 PM 2026 UTC\n"
        "write_time:     Wed Dec 16 11:44:52 PM 2026 UTC\n"
        "change_time:    Wed Dec 16 11:44:52 PM 2026 UTC\n"
        "attributes:  (80)\n"
        "stream: [::$DATA], 6 bytes\n"
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 0, stdout=debian_allinfo, stderr=""),
    )
    deb_st = cli.stat_file("//127.0.0.1:4445/testshare", "", "", "sample.txt")
    assert deb_st is not None
    assert deb_st["size"] == 6
    assert isinstance(deb_st["mtime"], float) and deb_st["mtime"] > 1790000000.0
    assert deb_st["create_time_raw"] == "Wed Dec 16 11:44:52 PM 2026 UTC"
    assert deb_st["change_time_raw"] == "Wed Dec 16 11:44:52 PM 2026 UTC"
    assert deb_st["file_id"] is None


def test_smb_identity_missing_incomplete_and_changing_metadata_retained(tmp_path):
    """Missing/empty SMB identity fields must fail closed rather than comparing None == None."""
    db = Database(str(tmp_path / "db.sqlite"))
    p_data = b"smb-identity-payload"
    sha = hashlib.sha256(p_data).hexdigest()

    smb = _FakeSMBBackend({
        "no_id_no_ctime.bin": {"data": p_data, "mtime": 1700000000.0, "file_id": None, "create_time_raw": ""},
        "timestamp_only_identity.bin": {"data": p_data, "mtime": 1700000000.0, "file_id": None, "create_time_raw": "crt-only"},
        "no_change_time.bin": {"data": p_data, "mtime": 1700000000.0, "change_time_raw": ""},
        "zero_fid_no_ctime.bin": {"data": p_data, "mtime": 1700000000.0, "file_id": "0x0", "create_time_raw": None},
        "fid_vanished_post.bin": {"data": p_data, "mtime": 1700000000.0, "file_id": "fid-keep", "create_time_raw": "crt-1"},
        "ctime_changed_post.bin": {"data": p_data, "mtime": 1700000000.0, "file_id": "fid-ct", "create_time_raw": "crt-1"},
        "chg_time_changed_post.bin": {"data": p_data, "mtime": 1700000000.0, "file_id": "fid-2", "create_time_raw": "crt-2"},
    }, supports_atomic_verified_delete=True)

    def post_hash(rel, backend):
        if rel == "fid_vanished_post.bin":
            backend.files[rel]["file_id"] = None
        elif rel == "ctime_changed_post.bin":
            backend.files[rel]["create_time_raw"] = "crt-replaced"
        elif rel == "chg_time_changed_post.bin":
            backend.files[rel]["change_time_raw"] = "chg-mutated"

    smb.post_hash_hook = post_hash
    engine = BackupEngine(db, MagicMock(), smb, MagicMock(), _make_smb_source_mgr())
    jid = _create_completed_archive_job(
        db,
        "smb",
        "//nas/share",
        "TSMBID",
        [
            {"file_path": f"//nas/share/{name}", "rel_path": name, "size": len(p_data), "checksum": sha, "mtime": 1700000000.0}
            for name in smb.files
        ],
    )
    res = engine.execute_archival_policy(jid)
    assert res["deleted"] == 0
    assert res["retained"] == 7
    assert res["archived_total"] == res["deleted"] + res["retained"] == 7
    assert smb.deleted_paths == []
    for name in smb.files:
        assert name in smb.files
    logs = "\n".join(r["message"] for r in db.get_job_logs(jid))
    assert "reliable SMB file identity unavailable" in logs
    db.close()


def test_archival_cancellation_accounting_includes_all_unprocessed_files(tmp_path):
    """Cancellation during local or SMB archival cleanup reconciles deleted + retained == archived_total."""
    db = Database(str(tmp_path / "db.sqlite"))
    src = tmp_path / "src"
    src.mkdir()

    # Local multi-file cancellation after file 1 deletes
    f1, f2, f3 = src / "01.txt", src / "02.txt", src / "03.txt"
    for fp, body in ((f1, b"one"), (f2, b"two"), (f3, b"three")):
        fp.write_bytes(body)

    src_mgr = MagicMock()
    src_mgr.get_source.return_value = {"id": "s_loc", "source_type": "local", "source_path": str(src)}
    eng = BackupEngine(db, MagicMock(), MagicMock(), MagicMock(), src_mgr)
    eng.supports_atomic_local_verified_delete = True
    jid = _create_completed_archive_job(
        db,
        "local",
        str(src),
        "TCAN01",
        [
            {"file_path": str(fp), "rel_path": fp.name, "size": fp.stat().st_size, "checksum": hashlib.sha256(fp.read_bytes()).hexdigest(), "mtime": fp.stat().st_mtime}
            for fp in (f1, f2, f3)
        ],
    )
    cancel_evt = threading.Event()
    eng.cancel_flags[jid] = cancel_evt
    orig_validate = eng._validate_and_delete_local_archive_file
    local_calls = {"n": 0}

    def cancel_on_second(job_id, abs_root, entry):
        local_calls["n"] += 1
        if local_calls["n"] == 2:
            cancel_evt.set()
        return orig_validate(job_id, abs_root, entry)

    eng._validate_and_delete_local_archive_file = cancel_on_second
    local_res = eng.execute_archival_policy(jid)
    assert local_res["cancelled"] is True
    assert local_res["archived_total"] == 3
    assert local_res["deleted"] == 1
    assert local_res["skipped_unverified"] == 2
    assert local_res["retained"] == 2
    assert local_res["archived_total"] == local_res["deleted"] + local_res["retained"]
    remaining_files = [fp for fp in (f1, f2, f3) if fp.exists()]
    assert len(remaining_files) == 2

    # SMB multi-file cancellation before second file
    smb = _FakeSMBBackend({
        "a.bin": {"data": b"aaa", "mtime": 1700000000.0},
        "b.bin": {"data": b"bbb", "mtime": 1700000000.0},
        "c.bin": {"data": b"ccc", "mtime": 1700000000.0},
    }, supports_atomic_verified_delete=True)
    smb_eng = BackupEngine(db, MagicMock(), smb, MagicMock(), _make_smb_source_mgr())
    smb_jid = _create_completed_archive_job(
        db,
        "smb",
        "//nas/share",
        "TCAN02",
        [
            {"file_path": f"//nas/share/{k}", "rel_path": k, "size": 3, "checksum": hashlib.sha256(v["data"]).hexdigest(), "mtime": 1700000000.0}
            for k, v in smb.files.items()
        ],
    )
    smb_cancel = threading.Event()
    smb_eng.cancel_flags[smb_jid] = smb_cancel
    orig_smb_val = smb_eng._validate_and_delete_smb_archive_file
    smb_calls = {"n": 0}

    def cancel_smb_on_second(job_id, sp, creds, entry):
        smb_calls["n"] += 1
        if smb_calls["n"] == 2:
            smb_cancel.set()
        return orig_smb_val(job_id, sp, creds, entry)

    smb_eng._validate_and_delete_smb_archive_file = cancel_smb_on_second
    smb_res = smb_eng.execute_archival_policy(smb_jid)
    assert smb_res["cancelled"] is True
    assert smb_res["archived_total"] == 3
    assert smb_res["deleted"] == 1
    assert smb_res["skipped_unverified"] == 2
    assert smb_res["retained"] == 2
    assert smb_res["archived_total"] == smb_res["deleted"] + smb_res["retained"]
    assert "Retained 1 unprocessed files due to archival cancellation" in "\n".join(r["message"] for r in db.get_job_logs(smb_jid))
    db.close()


def test_backup_completion_waits_for_archival_and_propagates_warnings(tmp_path):
    """_execute_backup runs archival cleanup BEFORE final DB status, Socket.IO completion, and webhook."""
    db = Database(str(tmp_path / "db.sqlite"))
    src = tmp_path / "src"
    src.mkdir()
    f_ok = src / "done.txt"
    f_ok.write_bytes(b"archive-body")

    mount_dir = tmp_path / "ltfs_mnt"
    mount_dir.mkdir()
    tape = MagicMock()
    tape.load_tape.return_value = True
    tape.mount_ltfs.return_value = str(mount_dir)
    tape.unmount_ltfs.return_value = True
    tape.unload_tape.return_value = True

    src_mgr = MagicMock()
    src_mgr.get_source.return_value = {"id": "s1", "source_type": "local", "source_path": str(src)}
    eng = BackupEngine(db, tape, MagicMock(), MagicMock(), src_mgr)
    eng.supports_atomic_local_verified_delete = True
    eng.drive_locks = {0: threading.Lock()}
    eng.webhook_service = MagicMock()

    events = []
    orig_update_status = db.update_job_status

    def track_status(jid, status, message=None, error=None, metadata=None):
        events.append(("db_status", status, message))
        return orig_update_status(jid, status, message=message, error=error, metadata=metadata)

    db.update_job_status = track_status
    eng.socketio = MagicMock()
    eng.socketio.emit.side_effect = lambda ev, payload=None, **kw: events.append(("socketio", ev, (payload or {}).get("status")))
    eng.webhook_service.trigger_event.side_effect = lambda ev, payload: events.append(("webhook", ev, payload.get("status")))

    # Case 1: Clean archive deletion happens BEFORE completed status & webhook
    jid = db.create_job("arch-clean", source_id="s1", source_path=str(src), tapes=["T1"], job_type="archive", verify=True)
    db.execute("UPDATE jobs SET archival_policy='delete_source' WHERE id=?", (jid,))
    db.commit()

    orig_exec_archival = eng.execute_archival_policy

    def tracked_archival(job_id, allow_pre_completion=False):
        out = orig_exec_archival(job_id, allow_pre_completion=allow_pre_completion)
        events.append(("archival_finished", out.get("status"), out.get("deleted")))
        return out

    eng.execute_archival_policy = tracked_archival
    eng.start_backup_job(jid)

    assert not f_ok.exists()
    arch_idx = next(i for i, e in enumerate(events) if e[0] == "archival_finished")
    db_done_idx = next(i for i, e in enumerate(events) if e[:2] == ("db_status", "completed"))
    wh_done_idx = next(i for i, e in enumerate(events) if e[:2] == ("webhook", "JOB_COMPLETED"))
    assert arch_idx < db_done_idx < wh_done_idx
    assert db.get_job(jid)["status"] == "completed"

    # Case 2: Unexpected archival exception sets 'warning' consistently across DB, Socket.IO, audit, webhook
    events.clear()
    f_ok.write_bytes(b"archive-body-2")
    jid_err = db.create_job("arch-exc", source_id="s1", source_path=str(src), tapes=["T1"], job_type="archive", verify=True)
    db.execute("UPDATE jobs SET archival_policy='delete_source' WHERE id=?", (jid_err,))
    db.commit()

    def exploding_archival(job_id, allow_pre_completion=False):
        raise RuntimeError("cleanup exploded")

    eng.execute_archival_policy = exploding_archival
    eng.start_backup_job(jid_err)

    assert db.get_job(jid_err)["status"] == "warning"
    assert ("db_status", "warning", "Backup completed, but archival cleanup failed: cleanup exploded") in events
    assert ("webhook", "JOB_COMPLETED", "warning") in events
    audits = [a for a in db.get_audit_log(limit=20) if a["action"] == "archival_policy_error"]
    assert len(audits) == 1
    db.close()


def test_non_atomic_smb_and_flock_oserror_disable_deletion(tmp_path, monkeypatch):
    """Automatic deletion is disabled when SMB transport or local flock cannot guarantee replacement protection."""
    import errno
    import fcntl
    db = Database(str(tmp_path / "db.sqlite"))

    # 1. Real SMBClient (supports_atomic_verified_delete=False) must disable automatic deletion cleanly
    real_cli = SMBClient()
    assert real_cli.supports_atomic_verified_delete is False
    monkeypatch.setattr(real_cli, "delete_file", lambda *a, **kw: (_ for _ in ()).throw(AssertionError("delete_file must not be called")))
    eng_real_smb = BackupEngine(db, MagicMock(), real_cli, MagicMock(), _make_smb_source_mgr())
    sha_a = hashlib.sha256(b"payload-a").hexdigest()
    sha_b = hashlib.sha256(b"payload-b").hexdigest()
    jid_real = _create_completed_archive_job(
        db,
        "smb",
        "//nas/share",
        "TSMBDIS",
        [
            {"file_path": "//nas/share/a.bin", "rel_path": "a.bin", "size": 9, "checksum": sha_a, "mtime": 1700000000.0},
            {"file_path": "//nas/share/b.bin", "rel_path": "b.bin", "size": 9, "checksum": sha_b, "mtime": 1700000000.0},
        ],
    )
    res_real = eng_real_smb.execute_archival_policy(jid_real)
    assert res_real["deleted"] == 0
    assert res_real["retained"] == 2
    assert res_real["skipped_unverified"] == 2
    assert res_real["archived_total"] == 2
    assert db.get_job(jid_real)["status"] == "warning"
    logs_real = "\n".join(r["message"] for r in db.get_job_logs(jid_real))
    assert "automatic SMB source deletion is disabled" in logs_real

    # 2. Fake SMB backend without replacement-protection flag must also retain all files
    fake_non_atomic = _FakeSMBBackend({"keep.bin": {"data": b"payload-a", "mtime": 1700000000.0}})
    assert fake_non_atomic.supports_atomic_verified_delete is False
    eng_fake = BackupEngine(db, MagicMock(), fake_non_atomic, MagicMock(), _make_smb_source_mgr())
    jid_fake = _create_completed_archive_job(
        db,
        "smb",
        "//nas/share",
        "TSMBDIS2",
        [{"file_path": "//nas/share/keep.bin", "rel_path": "keep.bin", "size": 9, "checksum": sha_a, "mtime": 1700000000.0}],
    )
    res_fake = eng_fake.execute_archival_policy(jid_fake)
    assert res_fake["deleted"] == 0
    assert res_fake["retained"] == 1
    assert fake_non_atomic.deleted_paths == []
    assert "keep.bin" in fake_non_atomic.files

    # 3. Local default fail-closed policy (supports_atomic_local_verified_delete=False) preserves unchanged verified files
    src = tmp_path / "local_nolock"
    src.mkdir()
    f_loc = src / "nolock.bin"
    f_loc.write_bytes(b"local-data")
    src_mgr = MagicMock()
    src_mgr.get_source.return_value = {"id": "s_loc", "source_type": "local", "source_path": str(src)}
    eng_loc_default = BackupEngine(db, MagicMock(), MagicMock(), MagicMock(), src_mgr)
    assert eng_loc_default.supports_atomic_local_verified_delete is False
    jid_loc_default = _create_completed_archive_job(
        db,
        "local",
        str(src),
        "TLOCDEF",
        [{"file_path": str(f_loc), "rel_path": "nolock.bin", "size": 10, "checksum": hashlib.sha256(b"local-data").hexdigest(), "mtime": f_loc.stat().st_mtime}],
    )
    res_loc_default = eng_loc_default.execute_archival_policy(jid_loc_default)
    assert f_loc.exists()
    assert res_loc_default["deleted"] == 0
    assert res_loc_default["retained"] == 1
    assert res_loc_default["skipped_unverified"] == 1
    assert res_loc_default["archived_total"] == 1
    assert db.get_job(jid_loc_default)["status"] == "warning"
    assert "automatic local source deletion is disabled" in "\n".join(r["message"] for r in db.get_job_logs(jid_loc_default))

    # 4. Local filesystem where shared flock raises OSError (e.g. ENOTSUP) fails closed even if opt-in
    eng_loc = BackupEngine(db, MagicMock(), MagicMock(), MagicMock(), src_mgr)
    eng_loc.supports_atomic_local_verified_delete = True
    jid_loc = _create_completed_archive_job(
        db,
        "local",
        str(src),
        "TLOCNL",
        [{"file_path": str(f_loc), "rel_path": "nolock.bin", "size": 10, "checksum": hashlib.sha256(b"local-data").hexdigest(), "mtime": f_loc.stat().st_mtime}],
    )
    monkeypatch.setattr(fcntl, "flock", lambda *a, **kw: (_ for _ in ()).throw(OSError(errno.ENOTSUP, "Operation not supported")))
    res_loc = eng_loc.execute_archival_policy(jid_loc)
    assert f_loc.exists()
    assert res_loc["deleted"] == 0
    assert res_loc["retained"] == 1
    assert res_loc["skipped_unverified"] == 1
    assert res_loc["archived_total"] == 1
    assert "shared lock unavailable" in "\n".join(r["message"] for r in db.get_job_logs(jid_loc))
    db.close()
