"""Fault-injection tests for LTFS release verification and TapeLibraryController unload safety."""

import json
import os
import subprocess
from unittest.mock import MagicMock, patch

import pytest

from backend.config_store import load_state
from backend.exceptions import TapeLoadError, TapeMountError, TapeUnloadError, TapeUnmountError
from backend.tape.runner import CommandResult
from backend.tape_controller import TapeLibraryController, verify_ltfs_device_release


def _make_controller(tmp_path, monkeypatch, drive_only: bool = False):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("FOSSILSAFE_STATE_PATH", str(tmp_path / "data" / "state.json"))
    (tmp_path / "data").mkdir(parents=True, exist_ok=True)

    dev_real = tmp_path / "nst0"
    dev_real.write_bytes(b"")
    sg_real = tmp_path / "sg1"
    sg_real.write_bytes(b"")
    dev_link = tmp_path / "fossilsafe-drive-nst"
    sg_link = tmp_path / "fossilsafe-drive-sg"
    dev_link.symlink_to(dev_real)
    sg_link.symlink_to(sg_real)

    ctrl = TapeLibraryController(
        device=str(dev_link),
        changer=str(tmp_path / "changer"),
        config={},
        state={"tape": {"home_slots": {"0": {"slot": 2, "barcode": "HDT041L6"}}}},
    )
    ctrl.drive_sg = str(sg_link)
    ctrl.drive_only_mode = drive_only
    ctrl.ltfs_mount_point = str(tmp_path / "mnt")
    os.makedirs(ctrl.ltfs_mount_point, exist_ok=True)
    ctrl._set_mounted_tape(0, "HDT041L6")
    return ctrl, dev_link, sg_link, dev_real, sg_real


def test_verify_ltfs_device_release_fails_closed_on_unresolved_states(tmp_path):
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    dev_real = tmp_path / "sg1"
    dev_real.write_bytes(b"")
    dev_link = tmp_path / "fossilsafe-drive-sg"
    dev_link.symlink_to(dev_real)

    proc_dir = tmp_path / "proc"
    proc_dir.mkdir()

    # 1. Still mounted -> os_detach failure
    ok, step, _ = verify_ltfs_device_release(
        str(mnt), [str(dev_link)], timeout=0.05, is_mounted_fn=lambda: True, proc_root=str(proc_dir)
    )
    assert (ok, step) == (False, "os_detach")

    # 2. Procfs permission denial -> fails closed at os_detach (never assumes clean!)
    with patch("backend.tape_controller.os.listdir", side_effect=PermissionError("denied")):
        ok, step, detail = verify_ltfs_device_release(
            str(mnt), [str(dev_link)], timeout=0.05, is_mounted_fn=lambda: False, proc_root=str(proc_dir)
        )
    assert ok is False
    assert step == "os_detach"
    assert "denied" in detail.lower()

    # 3. Hung LTFS daemon referencing resolved realpath -> timeout at os_detach
    pid_dir = proc_dir / "4242"
    pid_dir.mkdir()
    (pid_dir / "cmdline").write_bytes(f"ltfs\x00/mnt/x\x00-o\x00devname={dev_real}\x00".encode())
    ok, step, detail = verify_ltfs_device_release(
        str(mnt),
        [str(dev_link)],
        timeout=0.1,
        poll_interval=0.02,
        is_mounted_fn=lambda: False,
        proc_root=str(proc_dir),
    )
    assert ok is False
    assert step == "os_detach"
    assert "4242" in detail

    # 4. Daemon exits after delayed flush, missing fuser -> fails closed at daemon_exit
    (pid_dir / "cmdline").unlink()
    pid_dir.rmdir()
    with patch("backend.tape_controller.shutil.which", return_value=None):
        ok, step, detail = verify_ltfs_device_release(
            str(mnt),
            [str(dev_link)],
            timeout=0.05,
            is_mounted_fn=lambda: False,
            proc_root=str(proc_dir),
            require_fuser=True,
        )
    assert ok is False
    assert step == "daemon_exit"
    assert "fuser" in detail.lower()

    # 5. fuser shows device busy (rc=0) or stderr -> blocked at daemon_exit
    busy_res = subprocess.CompletedProcess(["fuser"], 0, stdout=f"{dev_real}: 4242\n", stderr="")
    ok, step, detail = verify_ltfs_device_release(
        str(mnt),
        [str(dev_link)],
        timeout=0.08,
        poll_interval=0.02,
        is_mounted_fn=lambda: False,
        proc_root=str(proc_dir),
        fuser_bin="/bin/fuser",
        run_cmd_fn=lambda *a, **k: busy_res,
    )
    assert ok is False
    assert step == "daemon_exit"

    # 6. Delayed flush + clean exit (fuser rc=1, empty stdout/stderr) -> passes cleanly
    calls = {"n": 0}

    def delayed_fuser(cmd, _timeout):
        calls["n"] += 1
        assert str(dev_link) in cmd and str(dev_real) in cmd
        if calls["n"] == 1:
            return subprocess.CompletedProcess(cmd, 0, stdout=f"{dev_real}: 4242\n", stderr="")
        return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="")

    ok, step, _ = verify_ltfs_device_release(
        str(mnt),
        [str(dev_link)],
        timeout=1.0,
        poll_interval=0.02,
        is_mounted_fn=lambda: False,
        proc_root=str(proc_dir),
        fuser_bin="/bin/fuser",
        run_cmd_fn=delayed_fuser,
    )
    assert (ok, step) == (True, "device_release")
    assert calls["n"] == 2


def test_unload_blocks_on_mount_disappearance_with_busy_device_and_persists_block(tmp_path, monkeypatch):
    """Mount disappearance (_is_ltfs_mounted=False) while fuser still shows active writer must block unload & persist warning."""
    ctrl, _dl, _sl, _dr, _sr = _make_controller(tmp_path, monkeypatch)
    ctrl._is_ltfs_mounted = lambda drive=0, mount_point=None: False
    ctrl._proc_root = str(tmp_path / "empty_proc")
    os.makedirs(ctrl._proc_root, exist_ok=True)
    ctrl._fuser_bin = "/bin/fuser"
    ctrl._require_fuser = True
    ctrl._run_mtx_command = MagicMock()
    ctrl.command_runner = MagicMock()

    busy = subprocess.CompletedProcess(["fuser"], 0, stdout="1234", stderr="")
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(False, "daemon_exit", "LTFS holding sg1")), \
         patch("backend.tape_controller.time.sleep"):
        with pytest.raises(TapeUnloadError):
            ctrl.unload_tape(drive=0)

    # Zero mtx unload or umount -f or mt offline calls happened
    ctrl._run_mtx_command.assert_not_called()
    for call_args in ctrl.command_runner.run.call_args_list:
        cmd = call_args[0][0]
        assert "-f" not in cmd or cmd[:2] == ["sudo", "-n"] and "umount" not in cmd

    # Persistent maintenance block survives restart into a brand new controller instance
    state = load_state()
    assert state["drive_release_blocked"]["0"]["last_confirmed_step"] == "daemon_exit"
    assert state["drive_release_blocked"]["0"]["barcode"] == "HDT041L6"

    ctrl2 = TapeLibraryController(device=ctrl.device, changer=ctrl.changer, config={}, state={})
    ctrl2.drive_sg = ctrl.drive_sg
    ctrl2._run_mtx_command = MagicMock(
        return_value=CommandResult(["mtx", "status"], "Data Transfer Element 0:Empty\nStorage Element 2:Full :VolumeTag=HDT041L6\n", "", 0, 0.1, False)
    )
    with pytest.raises(TapeUnloadError, match="release is unresolved"):
        ctrl2.unload_tape(drive=0)
    with pytest.raises(TapeLoadError, match="unresolved LTFS release warning"):
        ctrl2.load_tape("HDT041L6", drive=0)
    with pytest.raises(TapeMountError, match="unresolved LTFS release warning"):
        ctrl2.mount_ltfs("HDT041L6", drive=0)
    ctrl2._run_mtx_command.assert_not_called()

    # Reconcile succeeds once device is released and inventory confirms state
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl2, "_refresh_inventory_cache"):
        ok, _msg = ctrl2.reconcile_and_clear_drive_block(0)
        assert ok is True
    assert not load_state().get("drive_release_blocked")


def test_unmount_no_forced_umount_and_probe_or_offline_failure_blocks_mtx_unload(tmp_path, monkeypatch):
    """umount failure must not trigger umount -f; readiness/offline failure must never force robotic unload."""
    ctrl, _dl, _sl, _dr, _sr = _make_controller(tmp_path, monkeypatch)
    ctrl._run_mtx_command = MagicMock()
    ctrl.command_runner = MagicMock()

    # 1. umount returns EBUSY -> raises without calling umount -f
    ctrl._is_ltfs_mounted = lambda drive=0, mount_point=None: True
    ctrl.command_runner.run.return_value = CommandResult(["sudo", "-n", "umount"], "", "target is busy", 32, 0.1, False)
    with pytest.raises(TapeUnmountError, match="target is busy"):
        ctrl.unmount_ltfs(drive=0)
    assert all("umount_force" != (c.kwargs.get("name")) for c in ctrl.command_runner.run.call_args_list)

    # Clear block and test probe error blocking mtx unload
    ctrl._run_mtx_command.return_value = CommandResult(["mtx", "status"], "Data Transfer Element 0:Empty\nStorage Element 2:Full :VolumeTag=HDT041L6\n", "", 0, 0.1, False)
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl, "_refresh_inventory_cache"):
        assert ctrl.reconcile_and_clear_drive_block(0)[0] is True

    ctrl._is_ltfs_mounted = lambda drive=0, mount_point=None: False
    ctrl._run_mtx_command.reset_mock()
    ctrl.command_runner.run.reset_mock()
    ctrl.command_runner.run.return_value = CommandResult(["sg_logs"], "", "sense medium error", 1, 0.1, False)
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl, "_wait_for_ltfs_daemon_exit", return_value=True):
        with pytest.raises(TapeUnloadError, match="readiness probe"):
            ctrl.unload_tape(drive=0)
    ctrl._run_mtx_command.assert_not_called()

    # 2. Clear block, probe passes, mt offline fails -> zero mtx unload calls
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl, "_refresh_inventory_cache"):
        assert ctrl.reconcile_and_clear_drive_block(0)[0] is True

    ctrl._mt_offline_timeout = 0.05

    def fake_cmd(cmd, **kw):
        if kw.get("name") == "mt_offline":
            return CommandResult(cmd, "", "mt: device not ready", 1, 0.1, False)
        return CommandResult(cmd, "", "", 0, 0.1, False)

    ctrl.command_runner.run.side_effect = fake_cmd
    ctrl._run_mtx_command.reset_mock()
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl, "_wait_for_ltfs_daemon_exit", return_value=True):
        with pytest.raises(TapeUnloadError, match="refusing unsafe robotic unload"):
            ctrl.unload_tape(drive=0)
    ctrl._run_mtx_command.assert_not_called()


def test_clean_release_executes_exactly_one_unload_and_drive_only_blocks_on_eject_error(tmp_path, monkeypatch):
    ctrl, _dl, _sl, _dr, _sr = _make_controller(tmp_path, monkeypatch)
    ctrl._is_ltfs_mounted = lambda drive=0, mount_point=None: False
    ctrl.command_runner = MagicMock()
    ctrl.command_runner.run.return_value = CommandResult(["ok"], "", "", 0, 0.1, False)
    ctrl._run_mtx_command = MagicMock(return_value=CommandResult(["mtx", "unload"], "", "", 0, 0.1, False))

    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl, "_wait_for_ltfs_daemon_exit", return_value=True), \
         patch("backend.tape_controller.time.sleep"):
        assert ctrl.unload_tape(drive=0) is True

    unload_calls = [c[0][0] for c in ctrl._run_mtx_command.call_args_list if c[0][0] and c[0][0][0] == "unload"]
    assert unload_calls == [["unload", "2", "0"]]

    # Drive-only mode must fail closed on mt offline failure without clearing mounted tape
    ctrl_do, *_ = _make_controller(tmp_path / "do", monkeypatch, drive_only=True)
    ctrl_do._is_ltfs_mounted = lambda drive=0, mount_point=None: False
    ctrl_do._readiness_probe_timeout = 0.05
    ctrl_do.command_runner = MagicMock()

    def fake_do_cmd(cmd, **kw):
        if kw.get("name") == "mt_offline":
            return CommandResult(cmd, "", "busy", 1, 0.1, False)
        return CommandResult(cmd, "", "", 0, 0.1, False)

    ctrl_do.command_runner.run.side_effect = fake_do_cmd
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl_do, "_wait_for_ltfs_daemon_exit", return_value=True):
        with pytest.raises(TapeUnloadError, match="Failed to eject"):
            ctrl_do.unload_tape(drive=0)
    assert ctrl_do._get_mounted_tape(0) == "HDT041L6"


def test_inspect_ltfs_dumps_monitors_pressure_without_deleting(tmp_path):
    from backend.utils.hardware import inspect_ltfs_dumps

    dump_dir = tmp_path / "ltfs_tmp"
    dump_dir.mkdir()

    # Empty directory reports healthy baseline
    empty = inspect_ltfs_dumps(str(dump_dir), warn_count=2, warn_bytes=1024, min_free_bytes=1024)
    assert empty["count"] == 0
    assert empty["total_bytes"] == 0
    assert empty["pressure"] is False
    assert empty["warnings"] == []

    # Add real dump files + ignored unrelated file + symlink
    d1 = dump_dir / "ltfs_10WT161036_2026_1217_062917_f.dmp"
    d2 = dump_dir / "ltfs_10WT161036_2026_1217_063124_f.dmp"
    other = dump_dir / "unrelated.txt"
    link = dump_dir / "ltfs_link.dmp"
    d1.write_bytes(b"A" * 600)
    d2.write_bytes(b"B" * 600)
    other.write_bytes(b"C" * 5000)
    link.symlink_to(d1)

    with patch("backend.utils.hardware.shutil.disk_usage", return_value=type("DU", (), {"free": 512})()):
        summary = inspect_ltfs_dumps(str(dump_dir), warn_count=2, warn_bytes=1000, min_free_bytes=1024)

    assert summary["count"] == 2
    assert summary["total_bytes"] == 1200
    assert summary["free_bytes"] == 512
    assert summary["pressure"] is True
    assert len(summary["warnings"]) == 3
    assert [f["name"] for f in summary["files"]] == [d1.name, d2.name]
    assert summary["dump_dir"] == "ltfs_tmp"
    # Never auto-deletes dump artifacts
    assert d1.exists() and d2.exists() and other.exists()


def test_reconcile_refuses_persistence_failure_barcode_mismatch_and_wires_admin_route(tmp_path, monkeypatch):
    from flask import Flask
    from backend.auth import init_auth
    from backend.database import Database
    from backend.routes.tapes import tapes_bp

    ctrl, *_ = _make_controller(tmp_path / "rec", monkeypatch)
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(False, "daemon_exit", "busy")), \
         patch("backend.tape_controller.time.sleep"):
        with pytest.raises(TapeUnloadError):
            ctrl.unload_tape(drive=0)

    # 1. Refuses clearing if drive still shows wrong or unidentified barcode in changer inventory
    ctrl._run_mtx_command = MagicMock(
        return_value=CommandResult(
            ["mtx", "status"],
            "Data Transfer Element 0:Full (Storage Element 3 Loaded):VolumeTag = WRONG99\nStorage Element 2:Full :VolumeTag = HDT041L6\n",
            "",
            0,
            0.1,
            False,
        )
    )
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl, "_refresh_inventory_cache"):
        ok, msg = ctrl.reconcile_and_clear_drive_block(0)
        assert ok is False
        assert "WRONG99" in msg

    # 2. Never swallows save_state persistence failures
    ctrl._run_mtx_command.return_value = CommandResult(
        ["mtx", "status"],
        "Data Transfer Element 0:Empty\nStorage Element 2:Full :VolumeTag = HDT041L6\n",
        "",
        0,
        0.1,
        False,
    )
    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl, "_refresh_inventory_cache"), \
         patch("backend.tape_controller.save_state", side_effect=OSError("disk full")):
        ok, msg = ctrl.reconcile_and_clear_drive_block(0)
        assert ok is False
        assert "Failed to clear persisted" in msg
        assert ctrl._get_drive_release_block(0) is not None

    # 3. Admin API GET/POST /api/library/reconcile workflow
    db = Database(str(tmp_path / "rec_api.db"))
    auth = init_auth(db)
    auth.create_user("admin", "adminpass123", "admin")
    auth.create_user("operator", "operpass123", "operator")
    admin_hdrs = {"Authorization": f"Bearer {auth.login('admin', 'adminpass123')}"}
    oper_hdrs = {"Authorization": f"Bearer {auth.login('operator', 'operpass123')}"}

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.tape_controller = ctrl
    app.log_info = MagicMock()
    app.register_blueprint(tapes_bp)
    client = app.test_client()

    ctrl.scan_barcodes = MagicMock(return_value=[{"barcode": "HDT041L6", "slot": 2}])
    db.add_tape("HDT041L6", 2)

    r_get = client.get("/api/library/reconcile", headers=oper_hdrs)
    assert r_get.status_code == 200
    rec = r_get.get_json()["data"]["reconciliation"]
    assert rec["needs_reconciliation"] is True
    assert "0" in rec["drive_release_blocks"]

    # Operator forbidden from admin reconciliation clear
    r_forbidden = client.post("/api/library/reconcile", json={"actions": [{"type": "clear_drive_block", "drive": 0}]}, headers=oper_hdrs)
    assert r_forbidden.status_code == 403

    with patch("backend.tape_controller.verify_ltfs_device_release", return_value=(True, "device_release", "ok")), \
         patch.object(ctrl, "_refresh_inventory_cache"):
        r_clear = client.post(
            "/api/library/reconcile",
            json={"actions": [{"type": "clear_drive_block", "drive": 0, "expected_barcode": "HDT041L6"}]},
            headers=admin_hdrs,
        )
        assert r_clear.status_code == 200
        assert r_clear.get_json()["data"]["results"][0]["success"] is True

    r_after = client.get("/api/library/reconcile", headers=oper_hdrs)
    assert r_after.get_json()["data"]["reconciliation"]["drive_release_blocks"] == {}
    db.close()


def test_diagnostic_service_integrates_ltfs_dump_monitoring_alerts_and_bundle(tmp_path, monkeypatch):
    import zipfile
    from backend.database import Database
    from backend.services.diagnostic_service import DiagnosticService

    dump_dir = tmp_path / "diag_tmp"
    dump_dir.mkdir()
    for idx in range(5):
        (dump_dir / f"ltfs_10WT161036_2026_1217_06291{idx}_f.dmp").write_bytes(b"X" * 1024)

    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "diag_data"))
    monkeypatch.setattr("backend.services.diagnostic_service.tempfile.gettempdir", lambda: str(dump_dir))
    db = Database(str(tmp_path / "diag.db"))
    ctrl = MagicMock()
    ctrl.is_online.return_value = True
    ctrl.get_last_probe.return_value = {}
    ctrl.command_runner = None
    svc = DiagnosticService(db, ctrl, None, lambda: ([], {}))

    health1 = svc.run_health_check()
    dump_checks = [c for c in health1["checks"] if c["name"] == "LTFS Diagnostic Dumps"]
    assert len(dump_checks) == 1
    assert dump_checks[0]["status"] == "warning"
    assert dump_checks[0]["details"]["count"] == 5

    # Deduplicated audit log on repeat identical pressure check
    svc.run_health_check()
    pressure_logs = db.execute("SELECT * FROM audit_log WHERE action = 'LTFS_DUMP_PRESSURE'").fetchall()
    assert len(pressure_logs) == 1

    # Support bundle includes ltfs_dumps.json and never deletes dump files
    bundle_path = svc.generate_support_bundle()
    assert os.path.exists(bundle_path)
    with zipfile.ZipFile(bundle_path, "r") as zf:
        assert any(name.endswith("ltfs_dumps.json") for name in zf.namelist())
    assert len(list(dump_dir.glob("ltfs_*.dmp"))) == 5
    db.close()

@pytest.mark.parametrize("responses,ok", [
    ([(0, "")], True),
    ([(6, "Not ready to ready transition, medium may have changed"), (0, "")], True),
    ([(6, "Medium may have changed"), (6, "Medium may have changed")], False),
    ([(6, "Power on, reset or bus device reset")], False),
    ([(2, "Not ready")], False),
    ([(3, "Medium error")], False),
    ([(124, "timeout")], False),
])
def test_pre_mount_readiness(responses, ok):
    from backend.tape_controller import confirm_ltfs_ready
    runner = MagicMock()
    runner.run.side_effect = [
        MagicMock(returncode=code, stderr=detail, stdout="", timed_out=code == 124)
        for code, detail in responses
    ]
    with patch("backend.tape_controller.time.sleep"):
        if ok:
            confirm_ltfs_ready(runner, "/dev/sg1")
        else:
            with pytest.raises(TapeMountError):
                confirm_ltfs_ready(runner, "/dev/sg1")
    assert runner.run.call_count == len(responses)
    for call in runner.run.call_args_list:
        assert call.args[0] == ["sg_turs", "-v", "/dev/sg1"]
        assert call.kwargs["allow_retry"] is False


def test_ltfs_process_identity_and_argv_boundaries(tmp_path):
    from backend.tape_controller import _find_active_ltfs_pids
    dev = tmp_path / "sg1"
    dev.touch()
    alias = tmp_path / "drive-sg"
    alias.symlink_to(dev)
    mount = str(tmp_path / "mounted tape")
    script = f"print('ltfs {mount} -o devname={dev}')"
    for pid, argv in enumerate([
        ["python3", "-c", script],
        ["sudo", "python3", "-c", script],
        ["grep", "ltfs", str(dev)],
        ["ltfs", mount + "_2", "-o", f"devname={dev}0"],
        ["/usr/local/bin/ltfs", "-o", f"devname={alias}"],
        ["sudo", "-n", "/usr/bin/ltfs", mount],
        ["ltfs", f"-oro,devname={dev},sync"],
        ["ltfsck", str(dev)],
        ["mkltfs", "-d", str(dev)],
    ], 410000):
        folder = tmp_path / str(pid)
        folder.mkdir()
        (folder / "cmdline").write_bytes(("\0".join(argv) + "\0").encode())
    ok, pids, _ = _find_active_ltfs_pids(mount, [str(dev)], str(tmp_path))
    assert ok and sorted(pids) == [str(i) for i in range(410004, 410009)]


def test_linux_missing_proc_blocks_release(tmp_path, monkeypatch):
    monkeypatch.setattr("backend.tape_controller.sys.platform", "linux")
    ok, _, detail = verify_ltfs_device_release(None, [], proc_root=str(tmp_path / "missing"))
    assert not ok and "procfs" in detail


def test_all_user_drive_ownership_requires_explicit_ack(monkeypatch):
    from backend.tape_controller import _probe_drive_owners
    monkeypatch.setattr("backend.tape_controller.sys.platform", "linux")
    monkeypatch.setattr(os, "geteuid", lambda: 999)
    monkeypatch.setattr(os.path, "exists", lambda p: p == "/dev/st0")
    calls = []

    def unused(cmd, timeout):
        assert cmd[:-1] == ["/usr/bin/sudo", "-n", "/usr/bin/fuser", "-a"]
        calls.append(cmd[-1])
        return subprocess.CompletedProcess(cmd, 1, "", cmd[-1] + ":\n")

    assert _probe_drive_owners("fuser", ["/dev/nst0", "/dev/sg1"], unused).returncode == 1
    assert calls == ["/dev/nst0", "/dev/sg1", "/dev/st0"]
    for err in ("", "sudo: denied", "/dev/sg10:", "warning\n/dev/sg1:"):
        with pytest.raises(RuntimeError):
            _probe_drive_owners("fuser", ["/dev/sg1"], lambda *_: subprocess.CompletedProcess([], 1, "", err))
    for node in ("/dev/sg1 -k", "/dev/sda", "/dev/../etc/passwd"):
        with pytest.raises(ValueError):
            _probe_drive_owners("fuser", [node], unused)
    busy = subprocess.CompletedProcess([], 0, "4242", "/dev/sg1:")
    assert _probe_drive_owners("fuser", ["/dev/sg1"], lambda *_: busy) is busy
