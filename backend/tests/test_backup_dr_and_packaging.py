import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from backend.backup_engine import (
    BackupEngine,
    JobProgress,
    PLAN_REASON_NEW,
    PLAN_REASON_SKIPPED_UNCHANGED,
    compute_backup_set_id,
    compute_incremental_plan,
)
from backend.catalog_rebuild import CatalogRebuildEngine
from backend.database import Database
from backend.external_catalog_backup import ExternalCatalogBackup
from backend.services.file_service import FileService


class FakeTapeController:
    """In-memory / directory-backed tape controller for hardware-free tests."""

    def __init__(self, mount_dir: Path):
        self.mount_dir = mount_dir
        self.mount_dir.mkdir(parents=True, exist_ok=True)
        self.loaded = False
        self.mounted = False

    def load_tape(self, barcode: str, drive: int = 0):
        self.loaded = True
        return True

    def unload_tape(self, barcode_or_drive=0, drive: int = 0):
        self.loaded = False
        return True

    def mount_ltfs(self, barcode: str, drive: int = 0):
        self.mounted = True
        return str(self.mount_dir)

    def unmount_ltfs(self, mount_point_or_drive=0, drive: int = 0):
        self.mounted = False
        return True

    def load_and_mount_tape(self, barcode: str, drive: int = 0):
        self.loaded = True
        self.mounted = True
        return True, str(self.mount_dir)

    def unmount_tape(self, barcode: str, drive: int = 0):
        self.mounted = False
        self.loaded = False
        return True

    def _get_mount_point(self, drive: int = 0):
        return str(self.mount_dir)


@pytest.fixture
def isolated_env(tmp_path, monkeypatch):
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(json.dumps({"api_key": "initial-key", "backend_port": 5000}))

    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(data_dir))
    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(cfg_path))
    monkeypatch.setenv("FOSSILSAFE_CATALOG_BACKUP_DIR", str(data_dir / "catalog-backups"))

    db_path = data_dir / "lto_backup.db"
    db = Database(str(db_path))
    yield {
        "tmp": tmp_path,
        "data_dir": data_dir,
        "cfg_path": cfg_path,
        "db_path": db_path,
        "db": db,
    }
    db.close()


def _init_engine_job_state(engine: BackupEngine, job_id: int):
    engine.active_jobs[job_id] = {"progress": JobProgress()}
    engine.job_locks[job_id] = threading.Lock()
    engine.pause_flags[job_id] = threading.Event()
    engine.cancel_flags[job_id] = threading.Event()


def test_failed_files_not_recorded_in_snapshot_and_retried_next_incremental(isolated_env, monkeypatch):
    db = isolated_env["db"]
    tmp = isolated_env["tmp"]
    src_dir = tmp / "src"
    src_dir.mkdir()
    (src_dir / "a.txt").write_text("alpha")
    (src_dir / "b.txt").write_text("bravo")
    (src_dir / "c.txt").write_text("charlie")

    tape_dir = tmp / "tape_01"
    controller = FakeTapeController(tape_dir)
    db.add_tape("TAPE01L8", 0)

    engine = BackupEngine(db, controller)
    engine.execute_archival_policy = MagicMock()

    import hashlib
    scanned = [
        {"path": "a.txt", "size": 5, "mtime": 1.0, "checksum": hashlib.sha256(b"alpha").hexdigest()},
        {"path": "b.txt", "size": 5, "mtime": 1.0, "checksum": hashlib.sha256(b"bravo").hexdigest()},
        {"path": "c.txt", "size": 7, "mtime": 1.0, "checksum": hashlib.sha256(b"charlie").hexdigest()},
    ]
    monkeypatch.setattr(engine, "_scan_source_with_hashes", lambda *a, **kw: list(scanned))

    def fake_backup_single(job_id, file_info, *args, **kwargs):
        rel = file_info["path"]
        if rel == "b.txt":
            return False, "Simulated I/O write error", None
        (tape_dir / rel).write_bytes((src_dir / rel).read_bytes())
        return True, file_info["checksum"], 1

    monkeypatch.setattr(engine, "_backup_single_file", fake_backup_single)

    job_id = db.create_job("partial_run", source_path=str(src_dir), tapes=["TAPE01L8"], backup_mode="full")
    job = db.get_job(job_id)
    _init_engine_job_state(engine, job_id)
    engine._execute_backup(job_id, job)

    updated_job = db.get_job(job_id)
    assert updated_job["status"] == "completed_with_errors"
    engine.execute_archival_policy.assert_not_called()

    backup_set_id = compute_backup_set_id([str(src_dir)])
    snap = db.get_latest_backup_snapshot(backup_set_id)
    assert snap is not None
    manifest = json.loads(Path(snap["manifest_path"]).read_text())

    recorded_paths = {f["path"] for f in manifest["files"]}
    failed_paths = {f["path"] for f in manifest["failed_files"]}
    assert recorded_paths == {"a.txt", "c.txt"}
    assert failed_paths == {"b.txt"}

    # Next incremental run must retry b.txt and skip a.txt / c.txt
    last_snapshot = engine._load_last_snapshot(backup_set_id)
    plan = compute_incremental_plan(scanned, last_snapshot, db.get_checksum_catalog(), ["TAPE01L8"])
    assert [f["path"] for f in plan["to_backup"]] == ["b.txt"]
    assert plan["to_backup"][0]["reason"] == PLAN_REASON_NEW
    assert {f["path"] for f in plan["skipped"]} == {"a.txt", "c.txt"}
    assert all(f["reason"] == PLAN_REASON_SKIPPED_UNCHANGED for f in plan["skipped"])


def test_all_files_failing_marks_job_failed_with_no_snapshot(isolated_env, monkeypatch):
    db = isolated_env["db"]
    tmp = isolated_env["tmp"]
    src_dir = tmp / "src_fail"
    src_dir.mkdir()
    (src_dir / "only.txt").write_text("only")

    controller = FakeTapeController(tmp / "tape_fail")
    db.add_tape("TAPE02L8", 0)

    engine = BackupEngine(db, controller)
    monkeypatch.setattr(
        engine,
        "_scan_source_with_hashes",
        lambda *a, **kw: [{"path": "only.txt", "size": 4, "mtime": 1.0, "checksum": "sha_only"}],
    )
    monkeypatch.setattr(engine, "_backup_single_file", lambda *a, **kw: (False, "Write failed", None))

    job_id = db.create_job("all_fail", source_path=str(src_dir), tapes=["TAPE02L8"], backup_mode="full")
    _init_engine_job_state(engine, job_id)
    engine._execute_backup(job_id, db.get_job(job_id))

    assert db.get_job(job_id)["status"] == "failed"
    assert db.get_latest_backup_snapshot(compute_backup_set_id([str(src_dir)])) is None


def test_search_archived_files_beyond_1000_and_pagination(isolated_env):
    db = isolated_env["db"]
    job_id = db.create_job("big_archive", "local", "/archive/src")
    db.add_tape("TAPE1K", 0)

    records = [
        {
            "job_id": job_id,
            "tape_barcode": "TAPE1K",
            "file_path": f"/archive/src/item_{i:04d}.bin",
            "file_name": f"item_{i:04d}.bin",
            "file_extension": ".bin",
            "file_size": 100 + i,
            "checksum": f"chk_{i:04d}",
            "file_path_on_tape": f"item_{i:04d}.bin",
        }
        for i in range(1250)
    ]
    db.batch_insert_archived_files(records)

    all_rows = db.search_archived_files(None, job_id=job_id)
    assert len(all_rows) == 1250
    assert db.count_archived_files(None, job_id=job_id) == 1250

    svc = FileService(db)
    page1 = svc.search_files(query="", job_id=job_id, limit=100, offset=1100)
    assert page1["total"] == 1250
    assert len(page1["files"]) == 100
    assert page1["has_more"] is True

    page_last = svc.search_files(query="", job_id=job_id, limit=100, offset=1200)
    assert page_last["total"] == 1250
    assert len(page_last["files"]) == 50
    assert page_last["has_more"] is False

    fts_page = svc.search_files(query="item_", job_id=job_id, limit=25, offset=10)
    assert fts_page["total"] == 1250
    assert len(fts_page["files"]) == 25
    assert fts_page["has_more"] is True


def test_multi_job_tape_catalogs_preserved_and_tampered_rejected(isolated_env, monkeypatch):
    db = isolated_env["db"]
    tmp = isolated_env["tmp"]
    tape_dir = tmp / "multi_tape"
    controller = FakeTapeController(tape_dir)
    db.add_tape("MULTI01", 0)

    src1 = tmp / "src1"
    src2 = tmp / "src2"
    src1.mkdir()
    src2.mkdir()
    (src1 / "doc1.txt").write_text("one")
    (src2 / "doc2.txt").write_text("two")

    engine = BackupEngine(db, controller)

    def run_single_job(src: Path, name: str, rel: str, checksum: str):
        monkeypatch.setattr(
            engine,
            "_scan_source_with_hashes",
            lambda *a, **kw: [{"path": rel, "size": 3, "mtime": 1.0, "checksum": checksum}],
        )
        monkeypatch.setattr(engine, "_backup_single_file", lambda *a, **kw: (True, checksum, 1))
        jid = db.create_job(name, source_path=str(src), tapes=["MULTI01"], verify=False, backup_mode="full")
        _init_engine_job_state(engine, jid)
        engine._execute_backup(jid, db.get_job(jid))
        return jid

    j1 = run_single_job(src1, "job_one", "doc1.txt", "hash_one")
    j2 = run_single_job(src2, "job_two", "doc2.txt", "hash_two")

    catalog_files = sorted((tape_dir / "FOSSILSAFE_CATALOGS").glob("*.json"))
    assert len(catalog_files) == 2
    assert (tape_dir / "FOSSILSAFE_CATALOG_INDEX.json").exists()
    assert (tape_dir / "FOSSILSAFE_CATALOG.json").exists()

    # Rebuild into a fresh DB from tape alone
    fresh_db = Database(str(tmp / "rebuilt.db"))
    try:
        rebuilder = CatalogRebuildEngine(fresh_db, controller)
        summary = rebuilder.rebuild_from_tapes(["MULTI01"])
        assert summary["catalogs_found"] == 2
        assert summary["trust_summary"]["trusted"] == 1
        imported = rebuilder.import_to_database()
        assert imported == 2

        rows = fresh_db.search_archived_files(None, tape_barcode="MULTI01")
        paths = {r["file_path"] for r in rows}
        assert paths == {"doc1.txt", "doc2.txt"}
        assert {r["job_id"] for r in rows} == {j1, j2}

        # Tamper with first catalog -> must be marked untrusted and skipped on import
        tampered = json.loads(catalog_files[0].read_text())
        tampered["files"][0]["checksum"] = "evil_tampered_hash"
        catalog_files[0].write_text(json.dumps(tampered))

        fresh_db_2 = Database(str(tmp / "rebuilt_tamper.db"))
        try:
            rebuilder_2 = CatalogRebuildEngine(fresh_db_2, controller)
            summary_2 = rebuilder_2.rebuild_from_tapes(["MULTI01"])
            assert summary_2["trust_summary"]["untrusted"] == 1
            imported_2 = rebuilder_2.import_to_database()
            assert imported_2 == 1  # Only the untampered job is imported
        finally:
            fresh_db_2.close()
    finally:
        fresh_db.close()


def test_external_catalog_exports_and_restores_db_config_and_snapshots(isolated_env, monkeypatch):
    db = isolated_env["db"]
    tmp = isolated_env["tmp"]
    data_dir = isolated_env["data_dir"]
    cfg_path = isolated_env["cfg_path"]

    src_dir = tmp / "nas_share"
    src_dir.mkdir()
    backup_set_id = compute_backup_set_id([str(src_dir)])
    db.add_backup_set(backup_set_id, [str(src_dir)])
    db.add_tape("DATA01", 0)
    db.add_tape("DRCAT01", 0)

    job_id = db.create_job("nas_full", source_path=str(src_dir), tapes=["DATA01"], backup_mode="full")
    db.add_archived_file(
        job_id=job_id,
        tape_barcode="DATA01",
        file_path=str(src_dir / "photo.raw"),
        file_path_on_tape="photo.raw",
        file_size=4096,
        checksum="sha_photo_1",
        backup_set_id=backup_set_id,
        file_mtime=1234.0,
    )

    snaps_dir = data_dir / "backup-snapshots" / backup_set_id
    snaps_dir.mkdir(parents=True, exist_ok=True)
    manifest_file = snaps_dir / f"job_{job_id}_20261215T000000Z.json"
    manifest_file.write_text(json.dumps({
        "job_id": job_id,
        "backup_set_id": backup_set_id,
        "files": [{"path": "photo.raw", "size": 4096, "checksum": "sha_photo_1"}],
    }))
    db.add_backup_snapshot(backup_set_id, job_id, str(manifest_file), 1, 4096, {"DATA01": {"total_bytes": 4096}})

    dr_tape_dir = tmp / "dr_tape"
    controller = FakeTapeController(dr_tape_dir)
    ext = ExternalCatalogBackup(db, controller)
    ext.sync_catalog_to_cloud = MagicMock(return_value=[])

    ok, msg = ext.write_catalog_to_tape("DRCAT01")
    assert ok is True, msg
    assert (dr_tape_dir / "fossilsafe_dr.db").exists()
    assert (dr_tape_dir / "config_backup.json").exists()
    assert (dr_tape_dir / "backup-snapshots" / backup_set_id / manifest_file.name).exists()

    # Simulate total appliance loss: wipe snapshots, overwrite config, replace DB with empty DB
    shutil.rmtree(data_dir / "backup-snapshots")
    cfg_path.write_text(json.dumps({"api_key": "wiped-key"}))
    db.close()
    isolated_env["db_path"].unlink()
    new_db = Database(str(isolated_env["db_path"]))
    isolated_env["db"] = new_db

    # Move data_dir to a fresh path to verify manifest_path rebasing too
    rebuilt_data_dir = tmp / "new_appliance_data"
    rebuilt_data_dir.mkdir()
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(rebuilt_data_dir))
    # Copy signing key only if needed (public key is embedded in signed catalog)

    restorer = ExternalCatalogBackup(new_db, controller)
    ok_default, _, _ = restorer.restore_from_external_catalog("DRCAT01")
    assert ok_default is False

    ok, r_msg, catalog_data = restorer.restore_from_external_catalog("DRCAT01", allow_external=True)
    assert ok is True, r_msg

    dr_summary = catalog_data["_dr_restore_summary"]
    assert dr_summary["db_restored"] is True
    assert dr_summary["config_restored"] is True
    assert dr_summary["snapshots_restored"] == 1
    assert Path(dr_summary["db_backup_path"]).exists()
    assert Path(dr_summary["config_backup_path"]).exists()

    # Config restored
    assert json.loads(cfg_path.read_text())["api_key"] == "initial-key"

    # Incremental chain preserved (does NOT restart as full backup!)
    engine = BackupEngine(new_db, controller)
    last_snapshot = engine._load_last_snapshot(backup_set_id)
    assert last_snapshot == {"photo.raw": "sha_photo_1"}
    plan = compute_incremental_plan(
        [{"path": "photo.raw", "size": 4096, "checksum": "sha_photo_1"}],
        last_snapshot,
        new_db.get_checksum_catalog(),
        ["DATA01"],
    )
    assert len(plan["to_backup"]) == 0
    assert len(plan["skipped"]) == 1

    # Security: tampered DB on tape must be rejected BEFORE modifying local config/DB
    (dr_tape_dir / "fossilsafe_dr.db").write_bytes(b"corrupted-not-sqlite")
    cfg_path.write_text(json.dumps({"api_key": "must-stay-intact"}))
    ok_tamper, err_tamper, _ = restorer.restore_from_external_catalog("DRCAT01", allow_external=True)
    assert ok_tamper is False
    assert "checksum mismatch" in err_tamper.lower()
    assert json.loads(cfg_path.read_text())["api_key"] == "must-stay-intact"

    # Security: path traversal in import_external_catalog must be rejected
    ok_trav, err_trav = restorer.import_external_catalog({
        "backup_sets": [{
            "backup_set_id": "../../etc",
            "sources": ["/tmp"],
            "created_at": "2026-01-01T00:00:00Z",
            "snapshots": [{
                "job_id": 1,
                "manifest_filename": "../../pwn.json",
                "manifest": {"files": []},
            }],
            "files": [],
        }]
    })
    assert ok_trav is False
    assert "unsafe path" in err_trav.lower()


def test_packaging_systemd_unit_and_installer_scripts():
    repo_root = Path(__file__).resolve().parents[2]
    service_file = repo_root / "packaging" / "fossilsafe.service"
    assert service_file.exists()

    content = service_file.read_text()
    active_lines = [line.strip() for line in content.splitlines() if line.strip() and not line.strip().startswith("#")]
    assert "ProtectSystem=strict" in active_lines
    assert "NoNewPrivileges=true" not in active_lines
    assert "RestrictSUIDSGID=true" not in active_lines
    for blocker in (
        "ProtectKernelTunables=true",
        "ProtectKernelModules=true",
        "LockPersonality=true",
        "RestrictRealtime=true",
    ):
        assert blocker not in active_lines
    for dev_rule in (
        "DeviceAllow=/dev/fuse rw",
        "DeviceAllow=char-sg rw",
        "DeviceAllow=char-st rw",
        "DeviceAllow=char-ch rw",
    ):
        assert dev_rule in active_lines
    assert "char-scsi_generic" not in content
    assert "-/var/log/fossilsafe" in content
    assert "-/mnt/fossilsafe" in content
    assert "-/mnt/ltfs" in content
    assert "-/etc/fossilsafe" not in content

    tokens = set(re.findall(r"\{\{[A-Z0-9_]+\}\}", content))
    install_sh = (repo_root / "scripts" / "install.sh").read_text()
    install_svc_sh = (repo_root / "scripts" / "setup" / "install-service.sh").read_text()
    for token in tokens:
        assert token in install_sh, f"{token} missing in install.sh"
        assert token in install_svc_sh, f"{token} missing in install-service.sh"

    res = subprocess.run(
        [
            "bash",
            "-n",
            str(repo_root / "scripts" / "install.sh"),
            str(repo_root / "scripts" / "smoke_test.sh"),
            str(repo_root / "scripts" / "setup" / "install-service.sh"),
        ],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0, res.stderr


@pytest.mark.parametrize("failure", ["space", "catalog", "release", "staging", "resume"])
def test_volume_publication_and_retry(isolated_env, monkeypatch, failure):
    import errno
    db, tmp = isolated_env["db"], isolated_env["tmp"]
    src = tmp / "source"
    src.mkdir()
    for name in ("a", "b"):
        (src / name).write_bytes(name.encode() * 128)
    labels = ["ONE001L6", "TWO002L6"]
    loaded = []

    class Volumes(FakeTapeController):
        def load_tape(self, barcode, drive=0):
            loaded.append(barcode)
            self.mount_dir = tmp / barcode
            self.mount_dir.mkdir()
            return super().load_tape(barcode, drive)

        def unmount_ltfs(self, drive=0):
            assert not db.get_files_by_job(jid) or len(loaded) > 1
            return failure != "release"

    for i, label in enumerate(labels):
        db.add_tape(label, i + 1)
    engine = BackupEngine(db, Volumes(tmp / "idle"))
    jid = db.create_job("space", source_path=str(src), tapes=labels, backup_mode="full", verify=True)
    copy = shutil.copyfileobj
    writes = []

    def interrupted(source, dest, length=0):
        if Path(source.name).name.startswith("FOSSILSAFE_"):
            return copy(source, dest, length)
        writes.append(dest.name)
        if len(writes) == 2:
            dest.write(b"partial")
            raise OSError(errno.ENOSPC, "disk full")
        return copy(source, dest, length)

    if failure == "staging":
        monkeypatch.setattr(shutil, "copy2", MagicMock(side_effect=OSError(errno.ENOSPC, "staging full")))
    else:
        monkeypatch.setattr(shutil, "copyfileobj", interrupted)
    if failure == "catalog":
        monkeypatch.setattr(engine, "_write_tape_catalog", MagicMock(side_effect=OSError(errno.ENOSPC, "catalog full")))
    _init_engine_job_state(engine, jid)
    if failure == "resume":
        original = engine._save_checkpoint

        def stop_after_release(*args):
            original(*args)
            raise RuntimeError("Simulated interruption after volume release")

        monkeypatch.setattr(engine, "_save_checkpoint", stop_after_release)
        engine._execute_backup(jid, db.get_job(jid))
        assert loaded == labels[:1] and len(db.get_files_by_job(jid)) == 1
        checkpoint = db.get_job_checkpoint(jid)
        assert checkpoint["current_tape"] == labels[1]
        engine = BackupEngine(db, Volumes(tmp / "idle"))
        _init_engine_job_state(engine, jid)
        engine._execute_backup(jid, db.get_job(jid), resume_state=checkpoint)
    else:
        engine._execute_backup(jid, db.get_job(jid))
    rows = db.get_files_by_job(jid)
    assert all((src / name).read_bytes() == name.encode() * 128 for name in ("a", "b"))
    if failure != "staging":
        assert not Path(writes[1]).exists()
    if failure in ("space", "resume"):
        assert loaded == labels and db.get_job(jid)["status"] == "completed"
        assert len(rows) == 2 and {r["tape_barcode"] for r in rows} == set(labels)
        catalogs = [json.loads((tmp / label / "FOSSILSAFE_CATALOG.json").read_text()) for label in labels]
        assert catalogs[0]["run_id"] == catalogs[1]["run_id"]
        for row in rows:
            path = tmp / row["tape_barcode"] / row["file_path_on_tape"]
            assert path.read_bytes() == (src / row["file_name"]).read_bytes()
    else:
        assert loaded == labels[:1] and not rows
        assert db.get_job(jid)["status"] == "failed"


def test_portable_history_and_integrity(isolated_env):
    import csv
    import gzip
    import hashlib
    from urllib.parse import unquote
    from backend.services.verification_service import VerificationService
    from backend.portable_recovery import validate_existing
    db, tmp = isolated_env["db"], isolated_env["tmp"]
    src = tmp / "source"
    src.mkdir()
    tape = tmp / "volume"
    controller = FakeTapeController(tape)
    db.add_tape("TEST01L6", 1)
    engine = BackupEngine(db, controller)
    names = ["=x,one%", "FOSSILSAFE_README.txt", "ß file.txt"]
    for i, codec in enumerate(["none", "gzip"]):
        for name in names:
            (src / name).write_bytes((name + str(i)).encode())
        jid = db.create_job("copies", source_path=str(src), tapes=["TEST01L6"],
                            backup_mode="full", compression=codec, verify=True)
        engine.start_backup_job(jid)
        assert db.get_job(jid)["status"] == "completed"
    with (tape / "FOSSILSAFE_MANIFEST.csv").open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == 6 and len({r["run_id"] for r in rows}) == 2
    for row in rows:
        assert not row["original_path"].startswith("=")
        raw = (tape / unquote(row["stored_path"])).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == row["stored_sha256"]
        decoded = gzip.decompress(raw) if row["compression"] == "gzip" else raw
        assert hashlib.sha256(decoded).hexdigest() == row["original_sha256"]
        assert decoded == (unquote(row["original_path"]) + str(int(row["compression"] == "gzip"))).encode()
    verify = VerificationService(db, controller)
    baseline = verify._verify_single_tape(jid, "TEST01L6")
    assert baseline["files_verified"] == 6 and not baseline["files_unverified"]
    target = tape / unquote(rows[0]["stored_path"])
    target.write_bytes(b"bad")
    assert verify._verify_single_tape(jid, "TEST01L6")["files_failed"] >= 1
    (tape / "FOSSILSAFE_MANIFEST.csv").write_bytes(b"edited")
    with pytest.raises(ValueError, match="integrity failure"):
        validate_existing(tape, "TEST01L6")
    assert verify._verify_single_tape(jid, "TEST01L6")["files_failed"] >= 1


def test_portable_encrypted_hash_and_unowned_recovery_file(isolated_env):
    import csv
    import hashlib
    from backend.portable_recovery import validate_existing
    db, tmp = isolated_env["db"], isolated_env["tmp"]
    src = tmp / "source"
    src.mkdir()
    original = b"portable encrypted payload"
    (src / "data.bin").write_bytes(original)
    tape = tmp / "volume"
    engine = BackupEngine(db, FakeTapeController(tape))
    db.add_tape("TEST02L6", 1)
    guide = tape / "FOSSILSAFE_README.txt"
    guide.write_text("unowned")
    with pytest.raises(ValueError):
        validate_existing(tape, "TEST02L6")
    assert guide.read_text() == "unowned"
    guide.unlink()
    jid = db.create_job("encrypted", source_path=str(src), tapes=["TEST02L6"],
                        backup_mode="full", encryption="software", compression="gzip", verify=True)
    password = "temporary-fixture-password"
    engine.start_backup_job(jid, encryption_password=password)
    assert db.get_job(jid)["status"] == "completed"
    with (tape / "FOSSILSAFE_MANIFEST.csv").open(newline="", encoding="utf-8") as f:
        row, = csv.DictReader(f)
    encoded = (tape / "data.bin").read_bytes()
    assert row["encryption"] == "FSLTO02" and row["compression"] == "gzip"
    assert row["stored_sha256"] == hashlib.sha256(encoded).hexdigest()
    assert row["original_sha256"] == hashlib.sha256(original).hexdigest()
    assert row["stored_sha256"] != row["original_sha256"]
    assert password not in guide.read_text() + str(row)
    assert (tape / "FOSSILSAFE_CHECKSUMS.sha256").read_text().split()[0] == row["stored_sha256"]
