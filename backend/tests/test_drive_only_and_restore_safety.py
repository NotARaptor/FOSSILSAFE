import json
import os
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from flask import Flask

from backend.advanced_restore import AdvancedRestoreEngine, _safe_restore_mode
from backend.backup_engine import BackupEngine
from backend.catalog_security import verify_catalog
from backend.database import Database
from backend.lto_backend_main import _log_tape_command
from backend.routes.jobs import jobs_bp
from backend.routes.system import system_bp
from backend.services.job_service import JobService
from backend.services.verification_service import VerificationService
from backend.tape.media import detect_lto_drive_generation
from backend.tape.runner import CommandResult
from backend.tape_controller import TapeLibraryController
from backend.utils.validation import infer_lto_generation


def _make_auth_client(app: Flask):
    @app.before_request
    def _inject_user():
        from flask import g
        g.session = SimpleNamespace(token="global_api_key", user_id=0, role="admin", username="admin", has_2fa=True)
        g.user = {"id": 1, "username": "admin", "role": "admin"}
        g.auth_method = "api_key"
    return app.test_client()


def test_safe_restore_mode_sanitizes_permissions():
    assert _safe_restore_mode(None) == 0o644
    assert _safe_restore_mode(True) == 0o644
    assert _safe_restore_mode(-1) == 0o644
    assert _safe_restore_mode(0o444) == 0o444
    assert _safe_restore_mode(0o644) == 0o644
    assert _safe_restore_mode(0o755) == 0o755
    assert _safe_restore_mode(0o777) == 0o755
    assert _safe_restore_mode(0o4755) == 0o755
    assert _safe_restore_mode(0o2666) == 0o644


def test_restore_does_not_inherit_ltfs_0777_mode(tmp_path):
    db = Database(str(tmp_path / "fs.db"))
    mount = tmp_path / "ltfs_mnt"
    mount.mkdir()
    src_plain = mount / "legacy.txt"
    src_plain.write_text("hello legacy", encoding="utf-8")
    os.chmod(src_plain, 0o777)
    src_ro = mount / "readonly.txt"
    src_ro.write_text("hello ro", encoding="utf-8")
    os.chmod(src_ro, 0o777)
    past = 1700000000
    os.utime(src_plain, (past, past))
    os.utime(src_ro, (past, past))

    ctrl = MagicMock()
    ctrl.mount_ltfs.return_value = str(mount)
    ctrl.unmount_ltfs.return_value = True
    ctrl.unload_tape.return_value = True
    ctrl.should_eject_after_job.return_value = True

    engine = AdvancedRestoreEngine(db, ctrl, None)
    dest = tmp_path / "restored"
    restore_id = db.create_restore_job([], str(dest))

    ok_count, fail_count = engine._restore_files_from_tape(
        restore_job_id=restore_id,
        tape_barcode="LT0001L7",
        files=[
            {"file_path_on_tape": "legacy.txt"},
            {"file_path_on_tape": "readonly.txt", "file_mode": 0o444},
        ],
        destination=str(dest),
    )

    assert ok_count == 2
    assert fail_count == 0
    assert (dest / "legacy.txt").stat().st_mode & 0o7777 == 0o644
    assert (dest / "readonly.txt").stat().st_mode & 0o7777 == 0o444
    assert int((dest / "legacy.txt").stat().st_mtime) == past


def test_mount_ltfs_passes_umask_027(tmp_path):
    mount = tmp_path / "mnt"
    mount.mkdir()
    dev = tmp_path / "nst0"
    dev.write_text("", encoding="utf-8")

    ctrl = TapeLibraryController(device=str(dev), changer=None, config={}, state={})
    ctrl.drive_only_mode = True
    ctrl._set_mounted_tape(0, "LT0001L7")

    captured = []

    def fake_run(cmd, **_kwargs):
        captured.append(list(cmd))
        return CommandResult(cmd, "Volume barcode: LT0001L7", "", 0, 0.1, False)

    with patch.object(ctrl, "_is_ltfs_mounted", return_value=False), \
         patch.object(ctrl, "_get_mount_point", return_value=str(mount)), \
         patch.object(ctrl, "_find_fusermount", return_value="/usr/bin/fusermount"), \
         patch.object(ctrl, "_wait_for_ltfs_daemon_exit", return_value=True), \
         patch.object(ctrl, "_get_device_sg", return_value=None), \
         patch.object(ctrl.command_runner, "run", side_effect=fake_run), \
         patch("backend.tape_controller.time.sleep"):
        ctrl.mount_ltfs(barcode="LT0001L7", drive=0)

    ltfs_cmds = [c for c in captured if c and c[0] == "ltfs"]
    assert ltfs_cmds, captured
    cmd = ltfs_cmds[0]
    assert f"devname={dev}" in cmd
    assert "umask=027" in cmd


def test_drive_only_load_auto_reloads_infers_gen_and_counts_mounts(tmp_path):
    db = Database(str(tmp_path / "fs.db"))
    ctrl = TapeLibraryController(device="/dev/nst0", changer=None, config={}, state={}, db=db)
    ctrl.drive_only_mode = True
    ctrl._log_event = MagicMock()

    with patch.object(ctrl, "_medium_present", side_effect=[False, True]), \
         patch.object(ctrl, "ensure_medium_loaded", return_value=True) as mock_ensure, \
         patch.object(ctrl, "_get_drive_barcode", return_value="LT0007L7"):
        assert ctrl.load_tape("LT0007L7", drive=0) is True

    mock_ensure.assert_called_once_with(0)
    tape = db.get_tape("LT0007L7")
    assert tape is not None
    assert tape["generation"] == "LTO-7"
    assert tape["capacity_bytes"] == 6000000000000
    assert tape["mount_count"] == 1
    assert tape["last_accessed"] is not None

    scan = ctrl.scan_library("fast")
    assert scan[0]["generation"] == "LTO-7"
    assert scan[0]["location_type"] == "drive"


def test_drive_only_unload_respects_eject_false_and_deduplicates_release(tmp_path):
    ctrl = TapeLibraryController(
        device="/dev/nst0",
        changer=None,
        config={"tape": {"drive_only_eject_after_job": False}},
        state={},
    )
    ctrl.drive_only_mode = True
    ctrl._set_mounted_tape(0, "LT0007L7")
    ctrl.manual_tape_barcode = "LT0007L7"
    assert ctrl.should_eject_after_job() is False

    ran_cmds = []

    def fake_run(cmd, **_kwargs):
        ran_cmds.append(list(cmd))
        return CommandResult(cmd, "", "", 0, 0.05, False)

    # Immediate unmount_ltfs followed by unload_tape should only run unmount_ltfs once.
    ctrl._release_verified_at = {0: time.monotonic()}
    with patch.object(ctrl, "_is_ltfs_mounted", return_value=False), \
         patch.object(ctrl, "unmount_ltfs") as mock_unmount, \
         patch.object(ctrl, "_get_device_sg", return_value="/dev/sg0"), \
         patch.object(ctrl.command_runner, "run", side_effect=fake_run):
        assert ctrl.unload_tape(drive=0, eject=False) is True

    mock_unmount.assert_not_called()
    assert any("sg_prevent" in " ".join(c) for c in ran_cmds)
    assert not any("offline" in " ".join(c) for c in ran_cmds)
    assert ctrl.manual_tape_barcode == "LT0007L7"

    # Explicit eject without recent verified release runs unmount_ltfs and mt offline.
    ran_cmds.clear()
    with patch.object(ctrl, "_is_ltfs_mounted", return_value=False), \
         patch.object(ctrl, "unmount_ltfs", return_value=True) as mock_unmount2, \
         patch.object(ctrl, "_get_device_sg", return_value="/dev/sg0"), \
         patch.object(ctrl.command_runner, "run", side_effect=fake_run):
        assert ctrl.unload_tape(drive=0) is True

    mock_unmount2.assert_called_once_with(drive=0)
    assert any("offline" in " ".join(c) for c in ran_cmds)
    assert ctrl.manual_tape_barcode is None


def test_system_stats_includes_library_info(tmp_path):
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = Database(str(tmp_path / "fs.db"))
    app.log_info = MagicMock()
    app.log_error = MagicMock()
    ctrl = MagicMock()
    ctrl.get_library_info.return_value = {
        "name": "IBM ULTRIUM-HH7",
        "drive_only": True,
        "drives": 1,
        "slots": 0,
    }
    app.tape_controller = ctrl
    app.register_blueprint(system_bp)

    client = _make_auth_client(app)
    res = client.get("/api/system/stats")
    assert res.status_code == 200
    payload = res.get_json()
    assert payload["success"] is True
    assert payload["data"]["library_info"]["drive_only"] is True
    assert payload["data"]["library_info"]["name"] == "IBM ULTRIUM-HH7"


def test_preflight_enumerates_local_source_and_reports_lto7(tmp_path):
    db = Database(str(tmp_path / "fs.db"))
    db.add_tape("LT0007L7", slot=1)
    src = tmp_path / "src"
    src.mkdir()
    (src / "sample.bin").write_bytes(b"x" * 4096)

    svc = JobService(db, None, None, None, MagicMock(), None)
    ok, data = svc.dry_run({"source_path": str(src), "source_type": "local"})
    assert ok is True
    assert data["estimates"]["total_size"] == data["estimates"]["total_bytes"] == 4096
    assert data["estimates"]["detected_generation"] == "LTO-7"


@pytest.mark.parametrize(("suffix", "generation", "capacity", "ratio"), [
    ("L5", "LTO-5", 1_500_000_000_000, 2),
    ("L6", "LTO-6", 2_500_000_000_000, 2.5),
    ("L7", "LTO-7", 6_000_000_000_000, 2.5),
    ("L8", "LTO-8", 12_000_000_000_000, 2.5),
    ("L9", "LTO-9", 18_000_000_000_000, 2.5),
    ("M8", "LTO-8", 9_000_000_000_000, 2.5),
])
def test_preflight_uses_native_cartridge_capacity(tmp_path, suffix, generation, capacity, ratio):
    db = Database(str(tmp_path / "fs.db"))
    barcode = f"LT0001{suffix}"
    assert infer_lto_generation(barcode) == (generation, capacity)
    db.add_tape(f"LT0002{suffix}", slot=2)
    assert db.get_tape(f"LT0002{suffix}")["capacity_bytes"] == capacity
    db.update_tape_inventory([{"barcode": barcode, "generation": generation, "status": "available", "slot": 1}])
    assert db.get_tape(barcode)["capacity_bytes"] == capacity

    total_bytes = int(capacity * ratio) + 1
    svc = JobService(db, None, None, None, MagicMock(), None)
    with patch.object(svc, "_enumerate_dry_run_source", return_value=(True, {"total_size": total_bytes})):
        ok, data = svc.dry_run({"source_path": str(tmp_path), "source_type": "local"})
    assert ok is True
    est = data["estimates"]
    assert est["total_bytes"] == total_bytes
    assert est["detected_generation"] == generation
    assert est["tapes_needed_compressed"] == 2
    assert est["spanning"][0]["capacity_bytes"] == total_bytes - 1


def test_type_m_nominal_capacity_upgrade_preserves_measured_capacity(tmp_path):
    path = str(tmp_path / "fs.db")
    db = Database(path)
    db.add_tape("LT0001M8", slot=1)
    db.add_tape("LT0002M8", slot=2)
    db.execute("UPDATE tapes SET capacity_bytes = ? WHERE barcode = ?", (12_000_000_000_000, "LT0001M8"))
    db.execute("UPDATE tapes SET capacity_bytes = ? WHERE barcode = ?", (8_500_000_000_000, "LT0002M8"))
    db.commit()
    db.close()

    db = Database(path)
    assert db.get_tape("LT0001M8")["capacity_bytes"] == 9_000_000_000_000
    assert db.get_tape("LT0002M8")["capacity_bytes"] == 8_500_000_000_000


@pytest.mark.parametrize(("model", "generation"), [
    ("HP Ultrium 5", "LTO-5"),
    ("IBM ULTRIUM-HH6", "LTO-6"),
    ("IBM ULT3580-TD7", "LTO-7"),
    ("LTO8 SAS", "LTO-8"),
    ("IBM ULTRIUM-TD9", "LTO-9"),
    ("IBM ULTRIUM-HH10", "LTO"),
])
def test_detect_supported_drive_generations(model, generation):
    assert detect_lto_drive_generation(model) == generation


def test_verification_logs_metadata_and_log_limit_api(tmp_path):
    db = Database(str(tmp_path / "fs.db"))
    job_id = db.create_job(name="Verify test", job_type="verification", tapes=["LT0001L7"])

    mount = tmp_path / "mnt"
    mount.mkdir()
    f = mount / "doc.txt"
    f.write_text("verified content", encoding="utf-8")
    import hashlib
    sha = hashlib.sha256(b"verified content").hexdigest()
    db.add_archived_file(job_id=job_id, tape_barcode="LT0001L7", file_path="doc.txt", file_size=16, checksum=sha, file_path_on_tape="doc.txt")

    ctrl = MagicMock()
    ctrl.load_tape.return_value = True
    ctrl.mount_ltfs.return_value = str(mount)
    ctrl.unmount_ltfs.return_value = True
    ctrl.unload_tape.return_value = True
    ctrl.should_eject_after_job.return_value = True

    svc = VerificationService(db, ctrl)
    svc._execute_verification(job_id, ["LT0001L7"])

    job = db.get_job(job_id)
    assert job["status"] == "completed"
    assert job["total_files"] == 1
    assert job["files_written"] == 1
    assert job["bytes_written"] == 16
    assert json.loads(job["metadata"])["files_verified"] == 1
    logs = db.get_job_logs(job_id, limit=50)
    assert any("Starting verification" in r["message"] for r in logs)
    assert any("1 verified" in r["message"] for r in logs)

    # Verify log_limit parameter allows exporting >200 lines
    for idx in range(260):
        db.add_job_log(job_id, "info", f"line-{idx}")

    app = Flask(__name__)
    app.job_service = JobService(db, None, None, None, ctrl, None)
    app.register_blueprint(jobs_bp)
    client = _make_auth_client(app)

    res_default = client.get(f"/api/jobs/{job_id}")
    assert res_default.status_code == 200
    assert len(res_default.get_json()["data"]["logs"]) == 200

    res_full = client.get(f"/api/jobs/{job_id}?log_limit=500")
    assert res_full.status_code == 200
    assert len(res_full.get_json()["data"]["logs"]) > 200


def test_ltfsck_rc1_consistent_and_mt_status_ebusy_handling():
    ctrl = TapeLibraryController(device="/dev/nst0", changer=None, config={}, state={})
    ctrl.drive_only_mode = True
    ctrl._set_mounted_tape(0, "LT0007L7")

    ok_res = CommandResult(["ltfsck", "/dev/nst0"], "LTFS Volume is consistent (MAM coherence updated)", "", 1, 0.2, False)
    bad_res = CommandResult(["ltfsck", "/dev/nst0"], "LTFS Volume is inconsistent", "", 1, 0.2, False)
    assert ctrl._is_ltfsck_consistent(ok_res) is True
    assert ctrl._is_ltfsck_consistent(bad_res) is False

    # Drive status treats EBUSY as busy instead of idle/empty
    busy_res = CommandResult(["mt", "-f", "/dev/nst0", "status"], "", "Device or resource busy", 1, 0.001, False)
    with patch.object(ctrl.command_runner, "run", return_value=busy_res):
        status = ctrl.get_drive_status(0)
    assert status["status"] == "busy"
    assert status["in_use"] is True
    assert status["device_busy"] is True

    # _medium_present retries through transient EBUSY
    ready_res = CommandResult(["mt", "-f", "/dev/nst0", "status"], "ONLINE", "", 0, 0.01, False)
    with patch.object(ctrl.command_runner, "run", side_effect=[busy_res, ready_res]) as mock_run, \
         patch.object(ctrl, "_is_ltfs_mounted", return_value=False), \
         patch("backend.tape_controller.time.sleep"):
        assert ctrl._medium_present(0) is True
    assert mock_run.call_count == 2

    # _log_tape_command suppresses false-alarm error entries for both cases
    with patch("backend.lto_backend_main.log_manager", object()), \
         patch("backend.lto_backend_main.log_error") as mock_err, \
         patch("backend.lto_backend_main.log_info") as mock_info:
        _log_tape_command({
            "command": ["ltfsck", "/dev/sg0"],
            "name": "ltfsck",
            "returncode": 1,
            "stdout": "Volume is consistent",
            "stderr": "",
        })
        _log_tape_command({
            "command": ["sudo", "-n", "mt", "-f", "/dev/nst0", "status"],
            "name": "mt_status",
            "returncode": 1,
            "error_type": "device_busy",
            "stdout": "",
            "stderr": "Device or resource busy",
        })
        mock_err.assert_not_called()
        mock_info.assert_called_once()


def test_write_tape_catalog_uses_single_fsync_and_readback_pass(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "data"))
    db = Database(str(tmp_path / "fs.db"))
    job_id = db.create_job(name="Catalog batch", job_type="backup", tapes=["LT0007L7"])
    mount = tmp_path / "mnt"
    mount.mkdir()

    ctrl = MagicMock()
    ctrl._get_mount_point.return_value = str(mount)
    eng = BackupEngine(db, ctrl)

    manifest = {
        "run_id": "run-batch-1",
        "backup_set_id": "set-1",
        "generated": "2026-12-24T12:00:00Z",
        "sources": ["/data"],
        "files": [{"path": "a.txt", "file_path_on_tape": "a.txt", "size": 5, "checksum": "a" * 64, "mode": 0o644}],
    }

    fsync_calls = []
    real_fsync = os.fsync

    def count_fsync(fd):
        fsync_calls.append(fd)
        return real_fsync(fd)

    with patch("backend.backup_engine.os.fsync", side_effect=count_fsync), \
         patch("backend.portable_recovery.os.fsync", side_effect=count_fsync):
        cat_hash = eng._write_tape_catalog(job_id, manifest, {"LT0007L7": {}}, tape_barcode="LT0007L7", mount_point=str(mount))

    assert isinstance(cat_hash, str) and cat_hash.startswith("sha256:") and len(cat_hash) == 71
    assert len(fsync_calls) == 1

    index = json.loads((mount / "FOSSILSAFE_CATALOG_INDEX.json").read_text(encoding="utf-8"))
    ok, msg = verify_catalog(index)
    assert ok is True, msg
    assert (mount / "FOSSILSAFE_README.txt").is_file()
    assert (mount / "FOSSILSAFE_MANIFEST.csv").is_file()
    assert (mount / "FOSSILSAFE_CHECKSUMS.sha256").is_file()
    assert (mount / "FOSSILSAFE_CATALOG.json").is_file()

    # Corrupt one written file before readback verification and confirm failure
    corrupt_mount = tmp_path / "mnt_corrupt"
    corrupt_mount.mkdir()
    real_digest = __import__("backend.portable_recovery", fromlist=["digest"]).digest
    with patch(
        "backend.portable_recovery.digest",
        side_effect=lambda p: "0" * 64 if (p.parent == corrupt_mount and p.name == "FOSSILSAFE_README.txt") else real_digest(p),
    ):
        with pytest.raises(IOError, match="Catalog readback mismatch"):
            eng._write_tape_catalog(job_id, manifest, {"LT0007L7": {}}, tape_barcode="LT0007L7", mount_point=str(corrupt_mount))
