"""Tests for verified Move state machine, EOM harness, hardware profiles/probe, and worker IPC."""

from __future__ import annotations

import errno
import hashlib
import os
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend.backup_engine import BackupEngine, CatalogSpaceExhausted
from backend.database import Database
from backend.services.move_service import (
    ALLOW_VERIFIED_MOVE_SETTING,
    MovePolicyError,
    MoveService,
    MoveState,
    REQUIRED_CONFIRM_PHRASE,
)
from backend.smb_client import SMBClient
from backend.state_backend import (
    PostgresStateBackend,
    RedisCoordinationBackend,
    SQLiteStateBackend,
    create_state_backend,
)
from backend.tape.probe import render_hardware_probe_markdown, run_hardware_probe
from backend.tape.profiles import match_vendor_profile, resolve_persistent_by_id_paths
from backend.utils import posix_atomic
from backend.utils.posix_atomic import (
    ActiveWriterError,
    FileIdentity,
    MoveCapabilityReport,
    QUARANTINE_DIR_NAME,
    UnsupportedAtomicPrimitiveError,
    is_quarantine_path,
)
from backend.worker.daemon import TapeWorkerDaemon, get_worker_mode
from backend.worker.ipc import WorkerIPC
from devtools.acceptance.eom_harness import VolumeFullError, run_offline_eom_simulation


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class _FakeAtomicOps:
    """Deterministic atomic ops wrapper for fault-injection tests on macOS/Linux."""

    def __init__(self, *, noreplace_unsupported=False, active_writer=False, post_rename_hook=None):
        self.noreplace_unsupported = noreplace_unsupported
        self.active_writer = active_writer
        self.post_rename_hook = post_rename_hook
        self.leases_held = set()
        self.unlink_calls = []

    open_root_dir = staticmethod(posix_atomic.open_root_dir)
    open_dir_nofollow = staticmethod(posix_atomic.open_dir_nofollow)
    open_file_nofollow = staticmethod(posix_atomic.open_file_nofollow)
    file_identity_from_fd = staticmethod(posix_atomic.file_identity_from_fd)
    same_identity = staticmethod(posix_atomic.same_identity)
    split_safe_relative_path = staticmethod(posix_atomic.split_safe_relative_path)

    def renameat2_noreplace(self, src_dir_fd, src_name, dst_dir_fd, dst_name):
        if self.noreplace_unsupported:
            raise UnsupportedAtomicPrimitiveError(errno.ENOSYS, "renameat2 not supported")
        try:
            os.lstat(dst_name, dir_fd=dst_dir_fd)
        except FileNotFoundError:
            os.rename(src_name, dst_name, src_dir_fd=src_dir_fd, dst_dir_fd=dst_dir_fd)
            if self.post_rename_hook:
                self.post_rename_hook()
            return
        raise FileExistsError(errno.EEXIST, "Target already exists", dst_name)

    def try_acquire_write_lease(self, fd):
        if self.active_writer:
            raise ActiveWriterError(errno.EAGAIN, "open writable descriptor held")
        self.leases_held.add(fd)

    def release_write_lease(self, fd):
        self.leases_held.discard(fd)

    def unlink_at(self, dir_fd, name):
        self.unlink_calls.append(name)
        os.unlink(name, dir_fd=dir_fd)


def _new_db(tmp_path: Path) -> Database:
    return Database(db_path=str(tmp_path / "test.db"))


# ---------------------------------------------------------------------------
# Move Safety & Fault Injection
# ---------------------------------------------------------------------------


def test_default_automatic_deletion_stays_disabled():
    assert BackupEngine.supports_atomic_local_verified_delete is False
    assert SMBClient.supports_atomic_verified_delete is False


def test_move_gate_enforces_kill_switch_backend_confirmation_and_capabilities(tmp_path: Path):
    db = _new_db(tmp_path)
    svc = MoveService(db)
    good_cap = MoveCapabilityReport(supported=True, backend="local", same_filesystem=True, has_rename_noreplace=True, has_nofollow=True, has_write_lease=True)

    # Globally disabled by default.
    with pytest.raises(MovePolicyError, match="globally disabled"):
        svc.check_job_gate(
            source_type="local",
            confirm_move_policy=True,
            confirm_phrase=REQUIRED_CONFIRM_PHRASE,
            capabilities=good_cap,
        )

    db.set_setting(ALLOW_VERIFIED_MOVE_SETTING, True)

    # Refuse non-local backends.
    for backend in ("smb", "cifs", "nfs", "nfs3", "ssh", "rsync", "s3", "b2"):
        with pytest.raises(MovePolicyError, match="unsupported"):
            svc.check_job_gate(
                source_type=backend,
                confirm_move_policy=True,
                confirm_phrase=REQUIRED_CONFIRM_PHRASE,
                capabilities=good_cap,
            )

    # Refuse missing confirmation phrase.
    with pytest.raises(MovePolicyError, match="confirmation"):
        svc.check_job_gate(source_type="local", confirm_move_policy=True, confirm_phrase="WRONG", capabilities=good_cap)

    # Refuse software encryption without DR key backup confirmation.
    with pytest.raises(MovePolicyError, match="DR key"):
        svc.check_job_gate(
            source_type="local",
            confirm_move_policy=True,
            confirm_phrase=REQUIRED_CONFIRM_PHRASE,
            encryption="software",
            dr_key_backup_confirmed=False,
            capabilities=good_cap,
        )

    # Refuse failed capability probe.
    bad_cap = MoveCapabilityReport(supported=False, backend="local", reasons=["ENOSYS"])
    with pytest.raises(MovePolicyError, match="ENOSYS"):
        svc.check_job_gate(
            source_type="local",
            confirm_move_policy=True,
            confirm_phrase=REQUIRED_CONFIRM_PHRASE,
            capabilities=bad_cap,
        )

    # Succeeds only when every gate passes.
    svc.check_job_gate(
        source_type="local",
        confirm_move_policy=True,
        confirm_phrase=REQUIRED_CONFIRM_PHRASE,
        encryption="software",
        dr_key_backup_confirmed=True,
        capabilities=good_cap,
    )


def test_move_happy_path_and_grace_enforcement(tmp_path: Path):
    db = _new_db(tmp_path)
    src_root = tmp_path / "src"
    src_root.mkdir()
    data = b"verified-move-payload"
    target = src_root / "sub" / "doc.bin"
    target.parent.mkdir()
    target.write_bytes(data)

    now = [datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)]
    ops = _FakeAtomicOps()
    audits = []
    svc = MoveService(db, atomic_ops=ops, audit_callback=lambda e, d: audits.append((e, d)), clock=lambda: now[0])

    assert is_quarantine_path(f"{QUARANTINE_DIR_NAME}/1/abc/doc.bin") is True
    assert is_quarantine_path("sub/doc.bin") is False

    assert svc.read_and_hash_source(1, "att1", str(src_root), "sub/doc.bin") == MoveState.READ_AND_HASH_SOURCE
    svc.mark_written_to_tape(1, "att1", "sub/doc.bin", ["HDT041L6"])
    assert not svc.mark_verified_on_tape(
        1, "att1", "sub/doc.bin",
        verified_plaintext_sha256=_sha256(data),
        readback_decrypted_and_decompressed=False,
    )
    assert svc.mark_verified_on_tape(
        1, "att1", "sub/doc.bin",
        verified_plaintext_sha256=_sha256(data),
        readback_decrypted_and_decompressed=True,
    )
    assert svc.quarantine_file(1, "att1", "sub/doc.bin", grace_period_hours=24) == MoveState.QUARANTINED_GRACE_WAIT
    assert not target.exists()

    # Grace period must block premature purge.
    with pytest.raises(MovePolicyError, match="Grace period"):
        svc.purge_quarantined_file(1, "att1", "sub/doc.bin")

    now[0] += timedelta(hours=25)
    assert svc.purge_quarantined_file(1, "att1", "sub/doc.bin") == MoveState.PURGED
    assert ops.unlink_calls == ["doc.bin"]
    assert not ops.leases_held
    assert any(e == "move.purged" for e, _ in audits)


def test_move_fault_injection_scenarios(tmp_path: Path):
    db = _new_db(tmp_path)
    now = [datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)]

    # 1. Replaced file with identical length & mtime before quarantine -> RETAINED_CONFLICT_PRE_QUARANTINE
    s1 = tmp_path / "s1"
    s1.mkdir()
    f1 = s1 / "a.txt"
    f1.write_bytes(b"AAAA")
    orig_st = f1.stat()
    ops1 = _FakeAtomicOps()
    svc1 = MoveService(db, atomic_ops=ops1, clock=lambda: now[0])
    svc1.read_and_hash_source(1, "u1", str(s1), "a.txt")
    svc1.mark_written_to_tape(1, "u1", "a.txt", ["T1"])
    svc1.mark_verified_on_tape(1, "u1", "a.txt", verified_plaintext_sha256=_sha256(b"AAAA"), readback_decrypted_and_decompressed=True)
    f1.write_bytes(b"BBBB")
    os.utime(f1, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
    assert svc1.quarantine_file(1, "u1", "a.txt", grace_period_hours=0) == MoveState.RETAINED_CONFLICT_PRE_QUARANTINE
    assert f1.read_bytes() == b"BBBB"

    # 2. Active writable descriptor / lease rejection across quarantine -> RETAINED_CONFLICT_PRE_QUARANTINE
    s2 = tmp_path / "s2"
    s2.mkdir()
    f2 = s2 / "b.txt"
    f2.write_bytes(b"DATA")
    ops2 = _FakeAtomicOps(active_writer=True)
    svc2 = MoveService(db, atomic_ops=ops2, clock=lambda: now[0])
    svc2.read_and_hash_source(2, "u2", str(s2), "b.txt")
    svc2.mark_written_to_tape(2, "u2", "b.txt", ["T1"])
    svc2.mark_verified_on_tape(2, "u2", "b.txt", verified_plaintext_sha256=_sha256(b"DATA"), readback_decrypted_and_decompressed=True)
    assert svc2.quarantine_file(2, "u2", "b.txt", grace_period_hours=0) == MoveState.RETAINED_CONFLICT_PRE_QUARANTINE
    assert f2.exists()

    # 3. Post-quarantine mutation (surviving write FD) -> RETAINED_CONFLICT_POST_QUARANTINE (never unlinked)
    s3 = tmp_path / "s3"
    s3.mkdir()
    f3 = s3 / "c.txt"
    f3.write_bytes(b"ORIG")
    ops3 = _FakeAtomicOps()
    svc3 = MoveService(db, atomic_ops=ops3, clock=lambda: now[0])
    svc3.read_and_hash_source(3, "u3", str(s3), "c.txt")
    svc3.mark_written_to_tape(3, "u3", "c.txt", ["T1"])
    svc3.mark_verified_on_tape(3, "u3", "c.txt", verified_plaintext_sha256=_sha256(b"ORIG"), readback_decrypted_and_decompressed=True)
    assert svc3.quarantine_file(3, "u3", "c.txt", grace_period_hours=0) == MoveState.QUARANTINED_GRACE_WAIT
    q3 = s3 / QUARANTINE_DIR_NAME / "3" / "u3" / "c.txt"
    q3.write_bytes(b"NEW!")
    assert svc3.purge_quarantined_file(3, "u3", "c.txt") == MoveState.RETAINED_CONFLICT_POST_QUARANTINE
    assert q3.read_bytes() == b"NEW!"
    assert ops3.unlink_calls == []

    # 4. Occupied quarantine path & ENOSYS unsupported kernel -> zero overwrite, zero lstat fallback
    s4 = tmp_path / "s4"
    s4.mkdir()
    f4 = s4 / "d.txt"
    f4.write_bytes(b"LIVE")
    q4 = s4 / QUARANTINE_DIR_NAME / "4" / "u4" / "d.txt"
    q4.parent.mkdir(parents=True)
    q4.write_bytes(b"KEEP_ME")
    ops4 = _FakeAtomicOps()
    svc4 = MoveService(db, atomic_ops=ops4, clock=lambda: now[0])
    svc4.read_and_hash_source(4, "u4", str(s4), "d.txt")
    svc4.mark_written_to_tape(4, "u4", "d.txt", ["T1"])
    svc4.mark_verified_on_tape(4, "u4", "d.txt", verified_plaintext_sha256=_sha256(b"LIVE"), readback_decrypted_and_decompressed=True)
    assert svc4.quarantine_file(4, "u4", "d.txt", grace_period_hours=0) == MoveState.RETAINED_CONFLICT_PRE_QUARANTINE
    assert q4.read_bytes() == b"KEEP_ME"
    assert f4.read_bytes() == b"LIVE"

    s4b = tmp_path / "s4b"
    s4b.mkdir()
    f4b = s4b / "e.txt"
    f4b.write_bytes(b"SAFE")
    ops4b = _FakeAtomicOps(noreplace_unsupported=True)
    svc4b = MoveService(db, atomic_ops=ops4b, clock=lambda: now[0])
    svc4b.read_and_hash_source(40, "u4b", str(s4b), "e.txt")
    svc4b.mark_written_to_tape(40, "u4b", "e.txt", ["T1"])
    svc4b.mark_verified_on_tape(40, "u4b", "e.txt", verified_plaintext_sha256=_sha256(b"SAFE"), readback_decrypted_and_decompressed=True)
    assert svc4b.quarantine_file(40, "u4b", "e.txt", grace_period_hours=0) == MoveState.RETAINED_CONFLICT_PRE_QUARANTINE
    assert f4b.read_bytes() == b"SAFE"

    # 5. Rollback with occupied origin preserves BOTH files
    s5 = tmp_path / "s5"
    s5.mkdir()
    f5 = s5 / "r.txt"
    f5.write_bytes(b"OLD")
    ops5 = _FakeAtomicOps()
    svc5 = MoveService(db, atomic_ops=ops5, clock=lambda: now[0])
    svc5.read_and_hash_source(5, "u5", str(s5), "r.txt")
    svc5.mark_written_to_tape(5, "u5", "r.txt", ["T1"])
    svc5.mark_verified_on_tape(5, "u5", "r.txt", verified_plaintext_sha256=_sha256(b"OLD"), readback_decrypted_and_decompressed=True)
    svc5.quarantine_file(5, "u5", "r.txt", grace_period_hours=24)
    f5.write_bytes(b"NEWER")
    assert svc5.rollback_quarantined_file(5, "u5", "r.txt") == MoveState.ROLLBACK_PATH_OCCUPIED
    assert f5.read_bytes() == b"NEWER"
    assert (s5 / QUARANTINE_DIR_NAME / "5" / "u5" / "r.txt").read_bytes() == b"OLD"

    # 6. Symlink swap fails closed via O_NOFOLLOW
    s6 = tmp_path / "s6"
    s6.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_bytes(b"SECRET")
    link = s6 / "sym.txt"
    os.symlink(outside, link)
    ops6 = _FakeAtomicOps()
    svc6 = MoveService(db, atomic_ops=ops6, clock=lambda: now[0])
    with pytest.raises(OSError):
        svc6.read_and_hash_source(6, "u6", str(s6), "sym.txt")

    # 7. Lease-break signal right before unlinkat aborts purge safely
    s7 = tmp_path / "s7"
    s7.mkdir()
    f7 = s7 / "lb.txt"
    f7.write_bytes(b"KEEP")
    ops7 = _FakeAtomicOps()
    svc7 = MoveService(db, atomic_ops=ops7, lease_broken_check=lambda _fd: True, clock=lambda: now[0])
    svc7.read_and_hash_source(7, "u7", str(s7), "lb.txt")
    svc7.mark_written_to_tape(7, "u7", "lb.txt", ["T1"])
    svc7.mark_verified_on_tape(7, "u7", "lb.txt", verified_plaintext_sha256=_sha256(b"KEEP"), readback_decrypted_and_decompressed=True)
    svc7.quarantine_file(7, "u7", "lb.txt", grace_period_hours=0)
    assert svc7.purge_quarantined_file(7, "u7", "lb.txt") == MoveState.RETAINED_CONFLICT_POST_QUARANTINE
    assert ops7.unlink_calls == []


def test_move_crash_reconciler(tmp_path: Path):
    db = _new_db(tmp_path)
    src_root = tmp_path / "crash"
    src_root.mkdir()
    f = src_root / "x.bin"
    f.write_bytes(b"CRASH")
    ops = _FakeAtomicOps()
    svc = MoveService(db, atomic_ops=ops)

    # Simulate crash immediately after renameat2 before SQLite state commit.
    svc.read_and_hash_source(9, "c1", str(src_root), "x.bin")
    svc.mark_written_to_tape(9, "c1", "x.bin", ["T1"])
    svc.mark_verified_on_tape(9, "c1", "x.bin", verified_plaintext_sha256=_sha256(b"CRASH"), readback_decrypted_and_decompressed=True)
    q_target = src_root / QUARANTINE_DIR_NAME / "9" / "c1" / "x.bin"
    q_target.parent.mkdir(parents=True)
    os.rename(f, q_target)

    # Also add a PRE_PURGE_RECHECK entry whose quarantined file disappeared.
    svc.record_discovered(9, "c2", str(src_root), "missing.bin")
    svc._update_row(9, "c2", "missing.bin", state=MoveState.PRE_PURGE_RECHECK.value)

    summary = svc.reconcile_unfinished()
    assert summary["promoted_to_grace"] == 1
    assert summary["marked_missing"] == 1
    assert svc._get_row(9, "c1", "x.bin")["state"] == MoveState.QUARANTINED_GRACE_WAIT.value
    assert svc._get_row(9, "c2", "missing.bin")["state"] == MoveState.MISSING_IN_QUARANTINE.value


# ---------------------------------------------------------------------------
# EOM Harness & Catalog ENOSPC
# ---------------------------------------------------------------------------


def test_eom_offline_harness_and_catalog_enospc():
    report = run_offline_eom_simulation()
    assert report["mode"] == "offline_simulation"
    assert report["physical_eom_tested"] is False
    assert report["files_verified"] == report["total_files"]
    assert report["enospc_rollovers"] >= 1
    assert len(report["volumes_used"]) >= 2
    assert report["catalog_ok"] is True

    with pytest.raises(VolumeFullError):
        run_offline_eom_simulation(fail_on_catalog_enospc=True)

    err = CatalogSpaceExhausted("HDT041L6", "catalog full")
    assert err.errno == errno.ENOSPC
    assert err.tape_barcode == "HDT041L6"

    proc = subprocess.run(
        [sys.executable, "devtools/acceptance/eom_harness.py", "--confirm-physical-eom", "--barcode", "HDT041L6"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 2
    assert "blocked" in proc.stdout


# ---------------------------------------------------------------------------
# Hardware Profiles & Read-Only Probe
# ---------------------------------------------------------------------------


def test_vendor_profiles_and_hardware_probe(tmp_path: Path):
    assert match_vendor_profile("IBM", "ULTRIUM-HH6").id == "ibm-ultrium-hh"
    assert match_vendor_profile("IBM", "ULTRIUM-HH6").verified is True
    assert match_vendor_profile("FUJITSU", "ETERNUS LT40 S2").id == "fujitsu-eternus-lt"
    assert match_vendor_profile("QUANTUM", "Scalar i3").mtx_unload_order == "drive_slot"
    assert match_vendor_profile("HPE", "StoreEver MSL2024").id == "hpe-storeever"
    assert match_vendor_profile("SPECTRA", "TFinity").id == "spectra-logic"
    assert match_vendor_profile("ACME", "UnknownTape").id == "generic-scsi"

    # Persistent by-id binding + drift warning.
    dev_file = tmp_path / "nst0"
    dev_file.write_text("")
    by_id_dir = tmp_path / "by-id"
    by_id_dir.mkdir()
    sym = by_id_dir / "scsi-3500123456-nst"
    os.symlink(dev_file, sym)
    binding = resolve_persistent_by_id_paths(str(dev_file), by_id_dir=str(by_id_dir))
    assert binding["persistent"] is True
    assert str(sym) in binding["by_id_paths"]
    assert binding["drift_warning"] is not None

    fake_drv = MagicMock(path=str(dev_file), sg_path="/dev/sg1", vendor="IBM", model="ULTRIUM-HH6", serial="SN1")
    fake_chg = MagicMock(path="/dev/sg0", vendor="FUJITSU", model="ETERNUS LT40 S2", serial="CH1")
    report = run_hardware_probe(
        discover_fn=lambda: ([fake_drv], [fake_chg]),
        by_id_dir=str(by_id_dir),
        which_fn=lambda name: f"/usr/bin/{name}" if name != "ltfsck" else None,
    )
    assert report["read_only"] is True
    assert report["tools"]["ltfs"] is True
    assert report["tools"]["ltfsck"] is False
    assert any("ltfsck" in r for r in report["recommendations"])
    md = render_hardware_probe_markdown(report)
    assert "FossilSafe Hardware Compatibility Probe" in md
    assert "ibm-ultrium-hh" in md


# ---------------------------------------------------------------------------
# Dedicated Worker Daemon, IPC & Optional State Backends
# ---------------------------------------------------------------------------


def test_state_backends_and_worker_ipc_concurrency(tmp_path: Path, monkeypatch):
    db = _new_db(tmp_path)
    sqlite_backend = create_state_backend(db=db)
    assert isinstance(sqlite_backend, SQLiteStateBackend)
    assert sqlite_backend.health_check()["ok"] is True
    assert sqlite_backend.acquire_lock("drive:0") is True
    assert sqlite_backend.acquire_lock("drive:0") is False
    sqlite_backend.release_lock("drive:0")
    assert sqlite_backend.acquire_lock("drive:0") is True

    with patch.dict(sys.modules, {"psycopg": None}):
        with pytest.raises(RuntimeError, match="psycopg"):
            PostgresStateBackend("postgresql://localhost/test")
    with patch.dict(sys.modules, {"redis": None}):
        with pytest.raises(RuntimeError, match="redis"):
            RedisCoordinationBackend("redis://localhost:6379/0")

    monkeypatch.delenv("FOSSILSAFE_WORKER_MODE", raising=False)
    assert get_worker_mode() == "embedded"
    monkeypatch.setenv("FOSSILSAFE_WORKER_MODE", "external")
    assert get_worker_mode() == "external"
    monkeypatch.setenv("FOSSILSAFE_WORKER_MODE", "bogus")
    with pytest.raises(ValueError, match="FOSSILSAFE_WORKER_MODE"):
        get_worker_mode()
    monkeypatch.setenv("FOSSILSAFE_WORKER_MODE", "embedded")

    ipc = WorkerIPC(db)
    cmd_ids = [ipc.enqueue_command("ping", {"seq": i}) for i in range(6)]
    claimed = []
    lock = threading.Lock()

    def _claim_loop(wid):
        while True:
            cmd = ipc.claim_next_command(wid)
            if cmd is None:
                break
            with lock:
                claimed.append(cmd["id"])
            ipc.complete_command(cmd["id"], {"worker": wid})

    threads = [threading.Thread(target=_claim_loop, args=(f"w{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(claimed) == sorted(cmd_ids)

    # Worker daemon processes registered handler + records heartbeat + rejects unknown.
    ok_id = ipc.enqueue_command("echo", {"msg": "hi"})
    bad_id = ipc.enqueue_command("unknown_op", {})
    daemon = TapeWorkerDaemon(ipc, handlers={"echo": lambda p: {"echo": p["msg"]}}, worker_id="w-test")
    assert daemon.process_one() is True
    assert daemon.process_one() is True
    assert daemon.process_one() is False
    assert ipc.get_command(ok_id)["status"] == "completed"
    assert ipc.get_command(ok_id)["result"] == {"echo": "hi"}
    assert ipc.get_command(bad_id)["status"] == "failed"
    active = ipc.get_active_workers(max_age_seconds=60)
    assert any(w["worker_id"] == "w-test" for w in active)


def test_walk_local_directory_skips_quarantine(tmp_path: Path):
    from backend.services.job_service import JobService

    root = tmp_path / "source"
    root.mkdir()
    (root / "keep.txt").write_bytes(b"live")
    q_dir = root / QUARANTINE_DIR_NAME / "1" / "attempt-uuid"
    q_dir.mkdir(parents=True)
    (q_dir / "hidden.txt").write_bytes(b"quarantined")

    result = JobService._walk_local_directory(
        str(root),
        scan_mode="full",
        scan_limit_value=None,
        method="local",
    )
    assert result["file_count"] == 1
    assert result["dir_count"] == 0
    assert result["sample_paths"] == ["keep.txt"]


def test_audit_hardening_regressions(tmp_path: Path, monkeypatch):
    # 1. MoveService._update_row rejects disallowed SQL column names
    db = _new_db(tmp_path)
    svc = MoveService(db)
    svc.record_discovered(1, "a1", str(tmp_path), "f.txt")
    with pytest.raises(ValueError, match="Disallowed move_file_ledger column"):
        svc._update_row(1, "a1", "f.txt", **{"state = 'PURGED', conflict_reason": "inj"})

    # 2. extra_notifiers._post_json blocks HTTP redirects (SSRF defense)
    from backend.notifications import extra_notifiers

    class _FakeRedirectOpener:
        def open(self, req, timeout=10):
            raise urllib.error.HTTPError("http://127.0.0.1/secret", 302, "Webhook redirects are disabled for security", {}, None)

    import urllib.error
    with patch("backend.notifications.extra_notifiers.validate_webhook_url", return_value=(True, None)), \
         patch("backend.notifications.extra_notifiers.urllib.request.build_opener", return_value=_FakeRedirectOpener()) as bo:
        ok, err = extra_notifiers._post_json("https://hooks.example.com/test", {"hello": "world"})
        assert ok is False
        assert "redirect" in (err or "").lower()
        bo.assert_called_once()

    # 3. verify_hardware_encryption_state parses real stenc output formats
    from backend.kms_provider import verify_hardware_encryption_state
    for stdout_text, expected in [
        ("Encryption is enabled\nDevice Output: Encrypting", True),
        ("Encryption is disabled\nDevice Output: Not encrypting", False),
        ("Encryption mode: On", True),
        ("Data encryption: Off", False),
        ("Unknown status text", None),
    ]:
        with patch("shutil.which", return_value="/usr/sbin/stenc"), \
             patch("subprocess.run", return_value=MagicMock(returncode=0, stdout=stdout_text, stderr="")):
            assert verify_hardware_encryption_state("/dev/nst0")["encrypted"] is expected

    # 4. hardware_probe augments PATH with /usr/sbin so non-root finds mtx
    from backend.tape.probe import _default_which
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    seen_paths = []

    def _capture_which(name, path=None):
        seen_paths.append(path or "")
        return "/usr/sbin/mtx" if name == "mtx" else None

    with patch("backend.tape.probe.shutil.which", side_effect=_capture_which):
        assert _default_which("mtx") == "/usr/sbin/mtx"
    assert "/usr/sbin" in seen_paths[0]

    # 5. worker daemon default DB matches config_store.get_default_db_path() (lto_backup.db)
    from backend.config_store import get_default_db_path
    assert get_default_db_path().endswith("lto_backup.db")
    worker_src = Path("backend/worker/daemon.py").read_text(encoding="utf-8")
    assert "fossilsafe.db" not in worker_src
    assert "get_default_db_path()" in worker_src
    unit_src = Path("scripts/setup/fossilsafe-worker.service").read_text(encoding="utf-8")
    assert "lto_backup.db" in unit_src
    assert "NoNewPrivileges=false" in unit_src

    # 6. fossilsafe-priv mount-cifs enforces credential file ownership and mode 0600
    priv_src = Path("scripts/setup/fossilsafe-priv").read_text(encoding="utf-8")
    assert "SUDO_UID" in priv_src and "0077" in priv_src
