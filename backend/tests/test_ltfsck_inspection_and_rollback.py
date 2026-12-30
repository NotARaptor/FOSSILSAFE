"""Tests for guided LTFS index inspection and rollback (ltfsck)."""

import subprocess
from types import SimpleNamespace
import pytest
from flask import Flask, g

from backend.database import Database
from backend.drive_reservations import drive_reservations
from backend.routes.tapes import tapes_bp
from backend.tape_controller import TapeLibraryController as TapeController, TapeError


def test_fossilsafe_priv_syntax_and_subcommands():
    res = subprocess.run(["bash", "-n", "scripts/setup/fossilsafe-priv"], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr
    with open("scripts/setup/fossilsafe-priv", encoding="utf-8") as fh:
        content = fh.read()
    for sub in ("ltfsck-list)", "ltfsck-rollback)", "stenc-status)", "stenc-enable)", "stenc-disable)"):
        assert sub in content
    assert "/proc/mounts" in content
    assert '-g "${gen}" -r -k' in content


def test_parse_ltfs_rollback_points():
    sample = """
    LTFS17085I Plugin: Loaded "sg" tape backend
    Generation  Date                 Partition  UUID
    1           2026-12-28 10:00:00  Partition b  UUID: 11111111-2222-3333-4444-555555555555
    2           2026-12-29 12:30:45  Partition b  UUID: 11111111-2222-3333-4444-555555555555  (latest)
    """
    pts = TapeController.parse_ltfs_rollback_points(sample)
    assert len(pts) == 2
    assert pts[0]["generation"] == 2
    assert pts[0]["state"] == "latest"
    assert pts[0]["timestamp"] == "2026-12-29 12:30:45"
    assert pts[1]["generation"] == 1
    assert pts[1]["state"] == "rollback_point"

    ibm_sample = """Generation: Date       Time               Zone     SelfPtr->BackPtr (Part, Pos)
           (UTC Date   UTC Time           UTC)
            Commit Message
-------------------------------------------------------------------------------
        20: 2026-12-30 12:55:15.343163315 CST      (0, 5)->(1, 334)
           (2026-12-30 18:55:15.343163315 UTC)
        19: 2026-12-30 12:40:00.000000000 CST      (0, 4)->(1, 320)
           (2026-12-30 18:40:00.000000000 UTC)
"""
    ibm_pts = TapeController.parse_ltfs_rollback_points(ibm_sample)
    assert [p["generation"] for p in ibm_pts] == [20, 19]
    assert ibm_pts[0]["state"] == "latest"
    assert ibm_pts[0]["partition"] == "0"
    assert ibm_pts[0]["timestamp"] == "2026-12-30 12:55:15.343163315"
    assert ibm_pts[1]["state"] == "rollback_point"


def _make_ctrl(mounted=False, rc=0, stdout=""):
    ctrl = object.__new__(TapeController)
    ctrl._changer_lock = __import__("threading").RLock()
    ctrl.changer = None
    ctrl._is_ltfs_mounted = lambda drive=0: mounted
    ctrl._get_ltfsck_device = lambda drive=0: ("/dev/sg2", None)
    ctrl._is_ltfsck_consistent = TapeController._is_ltfsck_consistent
    calls = []

    class _Runner:
        def run(self, cmd, **kw):
            calls.append(cmd)
            return SimpleNamespace(returncode=rc, stdout=stdout, stderr="")

    ctrl.command_runner = _Runner()
    ctrl._calls = calls
    return ctrl


def test_ltfsck_refuses_mounted_drive():
    ctrl = _make_ctrl(mounted=True)
    with pytest.raises(TapeError, match="mounted"):
        ctrl.list_ltfs_index_generations(drive=0, barcode="FS0001L8")
    with pytest.raises(TapeError, match="mounted"):
        ctrl.rollback_ltfs_index(generation=1, drive=0, barcode="FS0001L8")


def test_ltfsck_routes_rbac_confirmation_and_audit(tmp_path):
    db = Database(str(tmp_path / "ltfs.db"))
    db.update_tape_inventory([{"barcode": "FS0001L8", "slot": 1, "location_type": "slot", "status": "available"}])
    ctrl = _make_ctrl(
        mounted=False,
        rc=0,
        stdout="1 2026-12-28 10:00:00 Partition b\n2 2026-12-29 10:00:00 Partition b (latest)\n",
    )

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.tape_controller = ctrl
    role_holder = {"role": "operator"}

    @app.before_request
    def _auth():
        g.session = SimpleNamespace(user_id=1, username="tester", role=role_holder["role"], token="tok")
        g.current_user = {"id": 1, "username": "tester", "role": role_holder["role"]}

    app.register_blueprint(tapes_bp)
    client = app.test_client()

    # Non-admin must be rejected.
    assert client.get("/api/tapes/FS0001L8/ltfs-generations").status_code == 403
    assert client.post("/api/tapes/FS0001L8/ltfs-rollback", json={"generation": 1, "confirm": True, "confirm_phrase": "ROLLBACK FS0001L8 GEN 1"}).status_code == 403

    role_holder["role"] = "admin"
    # Contended drive must fail with 409.
    acquired, _ = drive_reservations.acquire(0, "backup", "other_job", detail="busy")
    assert acquired is True
    try:
        assert client.get("/api/tapes/FS0001L8/ltfs-generations").status_code == 409
    finally:
        drive_reservations.release(0, owner_id="other_job")

    # Happy-path read-only inspection.
    r_list = client.get("/api/tapes/FS0001L8/ltfs-generations")
    assert r_list.status_code == 200
    assert r_list.get_json()["data"]["latest_generation"] == 2

    # Missing or wrong typed confirmation rejected.
    assert client.post("/api/tapes/FS0001L8/ltfs-rollback", json={"generation": 1, "confirm": False}).status_code == 400
    assert client.post("/api/tapes/FS0001L8/ltfs-rollback", json={"generation": 1, "confirm": True, "confirm_phrase": "WRONG"}).status_code == 400

    # Valid rollback succeeds and records audit trail.
    r_rb = client.post(
        "/api/tapes/FS0001L8/ltfs-rollback",
        json={"generation": 1, "confirm": True, "confirm_phrase": "ROLLBACK FS0001L8 GEN 1"},
    )
    assert r_rb.status_code == 200
    assert r_rb.get_json()["data"]["before_generation"] == 2
    audits = db._get_conn().execute("SELECT action FROM audit_log WHERE action = 'tape.ltfs_rollback'").fetchall()
    assert len(audits) == 1

    # Valid repair requires typed phrase.
    assert client.post("/api/tapes/FS0001L8/ltfs-repair", json={"confirm": True, "confirm_phrase": "NO"}).status_code == 400
    assert client.post("/api/tapes/FS0001L8/ltfs-repair", json={"confirm": True, "confirm_phrase": "REPAIR FS0001L8"}).status_code == 200
