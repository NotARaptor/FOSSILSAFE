"""Tests for simultaneous dual-drive cloning, failure isolation, and sequential fallback."""

import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from flask import Flask, g

from backend.database import Database
from backend.routes.jobs import jobs_bp
from backend.tape_duplication import TapeDuplicationEngine


class _DualFakeCtrl:
    def __init__(self, tmp_path, drive_count=2, fail_tape_b=False):
        self.drive_count = drive_count
        self.fail_tape_b = fail_tape_b
        self.mounts = {}
        self.tmp_path = tmp_path

    def load_tape(self, barcode, drive=0):
        pass

    def mount_ltfs(self, barcode, drive=0):
        p = self.tmp_path / f"mnt_{barcode}"
        p.mkdir(parents=True, exist_ok=True)
        self.mounts[barcode] = p
        if self.fail_tape_b and barcode == "FS0002L8":
            raise RuntimeError("Simulated drive 1 media full")
        return str(p)

    def unmount_ltfs(self, *a, **kw):
        return True

    def unload_tape(self, *a, **kw):
        pass


class _FakeAllocator:
    def __init__(self, drives):
        self._drives = drives
        self.released = []

    def list_compatible_drives(self, tapes):
        return self._drives

    def acquire_pair(self, owner, drives):
        return list(drives) if len(self._drives) >= 2 else None

    def release_pair(self, owner, drives):
        self.released.append((owner, list(drives)))


def test_simultaneous_dual_drive_cloning_and_partial_failure(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(tmp_path / "config.json"))
    monkeypatch.setenv("FOSSIL_SAFE_CATALOG_KEY_PATH", str(tmp_path / "catalog.pem"))
    db = Database(str(tmp_path / "dup.db"))
    db.update_tape_inventory([
        {"barcode": "FS0001L8", "slot": 1, "location_type": "slot", "status": "available"},
        {"barcode": "FS0002L8", "slot": 2, "location_type": "slot", "status": "available"},
    ])
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_bytes(b"alpha-content-123")
    (src / "b.txt").write_bytes(b"beta-content-456")

    # 1. Happy path: both drives get matching files & signed v2 catalogs.
    job_ok = db.create_job(name="Dual OK", job_type="backup", source_path=str(src), tapes=["FS0001L8", "FS0002L8"])
    ctrl = _DualFakeCtrl(tmp_path / "run1", drive_count=2)
    alloc = _FakeAllocator([0, 1])
    eng = TapeDuplicationEngine(db, ctrl, None, None, drive_allocator=alloc)
    assert eng.execute_backup_with_duplication(job_ok, str(src), ["FS0001L8", "FS0002L8"], source_type="local", duplication_mode="simultaneous") is True
    assert alloc.released == [(job_ok, [0, 1])]
    jrow = db.get_job(job_ok)
    assert jrow["status"] == "completed"
    assert (tmp_path / "run1" / "mnt_FS0001L8" / "FOSSILSAFE_CATALOGS" / f"job_{job_ok}_primary.json").is_file()
    assert (tmp_path / "run1" / "mnt_FS0002L8" / "FOSSILSAFE_CATALOGS" / f"job_{job_ok}_duplicate.json").is_file()

    # 2. Failure isolation: Copy B fails on drive 1 -> Copy A preserved, truthful warning status + retry-copy works.
    job_part = db.create_job(name="Dual Partial", job_type="backup", source_path=str(src), tapes=["FS0001L8", "FS0002L8"])
    ctrl_fail = _DualFakeCtrl(tmp_path / "run2", drive_count=2, fail_tape_b=True)
    # Create mount_b after allowing mount so failure hits during copy or session entry
    class _FailCopyCtrl(_DualFakeCtrl):
        def mount_ltfs(self, barcode, drive=0):
            p = self.tmp_path / f"mnt_{barcode}"
            p.mkdir(parents=True, exist_ok=True)
            if barcode == "FS0002L8":
                # Make target directory read-only so Copy B fails during write while Copy A succeeds.
                return str(p)
            return str(p)

    # Inject write error specifically on Copy B mount by using a file instead of dir for second copy target
    p_b = tmp_path / "run2" / "mnt_FS0002L8"
    p_b.mkdir(parents=True, exist_ok=True)
    (p_b / "a.txt").mkdir(exist_ok=True)  # copyfile to directory raises IsADirectoryError
    alloc2 = _FakeAllocator([0, 1])
    eng_part = TapeDuplicationEngine(db, _FailCopyCtrl(tmp_path / "run2", drive_count=2), None, None, drive_allocator=alloc2)
    assert eng_part.execute_backup_with_duplication(job_part, str(src), ["FS0001L8", "FS0002L8"], source_type="local", duplication_mode="simultaneous") is True
    assert alloc2.released == [(job_part, [0, 1])]
    jpart = db.get_job(job_part)
    assert jpart["status"] == "warning"
    meta = json.loads(jpart["metadata"]) if isinstance(jpart["metadata"], str) else jpart["metadata"]
    assert meta["partial_duplication"] is True
    assert meta["healthy_copy_tape"] == "FS0001L8"
    assert meta["failed_copy_tape"] == "FS0002L8"

    # 3. Auto fallback to sequential when only 1 drive exists.
    eng_seq = TapeDuplicationEngine(db, _DualFakeCtrl(tmp_path / "run3", drive_count=1), None, None)
    assert eng_seq._resolve_dual_drives("FS0001L8", "FS0002L8", 0, "auto") is None
    assert eng_seq._resolve_dual_drives("FS0001L8", "FS0002L8", 0, "sequential") is None

    # 4. retry-copy endpoint accepts partial duplication job.
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.duplication_engine = eng_seq

    @app.before_request
    def _auth():
        g.session = SimpleNamespace(user_id=1, username="op", role="operator", token="tok")
        g.current_user = {"id": 1, "username": "op", "role": "operator"}

    app.register_blueprint(jobs_bp)
    rr = app.test_client().post(f"/api/jobs/{job_part}/retry-copy", json={})
    assert rr.status_code == 200
    assert rr.get_json()["data"]["target_tape"] == "FS0002L8"
