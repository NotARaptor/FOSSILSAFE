"""Tests for Verified Move kill-switch, remote backend refusal, quarantine API, and CLI."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import pytest
from flask import Flask, g

from backend.database import Database
from backend.routes.move import move_bp
from backend.services.move_service import MovePolicyError, MoveService, MoveState, UNSUPPORTED_MOVE_BACKENDS


def _make_move_app(tmp_path):
    db = Database(str(tmp_path / "move.db"))
    svc = MoveService(db)
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.move_service = svc

    @app.before_request
    def _auth():
        g.session = SimpleNamespace(user_id=1, username="admin", role="admin", token="tok", has_2fa=True)
        g.current_user = {"id": 1, "username": "admin", "role": "admin"}

    app.register_blueprint(move_bp)
    return app, db, svc


def test_verified_move_default_disabled_and_remote_refusal(tmp_path):
    app, db, svc = _make_move_app(tmp_path)
    client = app.test_client()

    # Globally disabled by default.
    assert svc.is_globally_enabled() is False
    r_purge = client.post("/api/move/quarantine/purge-due")
    assert r_purge.status_code == 403

    # Every remote/non-atomic backend must be strictly refused.
    for backend in sorted(UNSUPPORTED_MOVE_BACKENDS):
        r = client.get(f"/api/move/capabilities?source_type={backend}&source_path=/mnt/share")
        assert r.status_code == 200
        data = r.get_json()["data"]
        assert data["supported"] is False
        assert data["allow_verified_move"] is False


def test_verified_move_pause_resume_queue_abort_and_audit(tmp_path):
    app, db, svc = _make_move_app(tmp_path)
    client = app.test_client()

    # Pause & resume controls.
    assert client.post("/api/move/pause").status_code == 200
    assert svc.is_purge_paused() is True
    db.set_setting("allow_verified_move", "true")
    # While paused, purge-due does not delete anything.
    pr = client.post("/api/move/quarantine/purge-due")
    assert pr.status_code == 200
    assert pr.get_json()["data"]["paused"] is True
    assert pr.get_json()["data"]["purged"] == 0

    assert client.post("/api/move/resume").status_code == 200
    assert svc.is_purge_paused() is False

    # Seed a quarantine entry and check grace countdown listing.
    src_root = tmp_path / "src"
    src_root.mkdir()
    future = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat()
    conn = db.pool.get_connection()
    try:
        conn.execute(
            """
            INSERT INTO move_file_ledger
                (job_id, attempt_uuid, rel_path, source_root, state, grace_until_utc, updated_at_utc)
            VALUES (9, 'att-1', 'doc.txt', ?, ?, ?, ?)
            """,
            (str(src_root), MoveState.QUARANTINED_GRACE_WAIT.value, future, future),
        )
        conn.commit()
    finally:
        db.pool.return_connection(conn)

    q = client.get("/api/move/quarantine?job_id=9")
    assert q.status_code == 200
    entries = q.get_json()["data"]["entries"]
    assert len(entries) == 1
    assert entries[0]["grace_remaining_seconds"] > 0

    # Startup reconciliation handles unfinished rows cleanly without raising.
    summary = svc.reconcile_on_startup()
    assert isinstance(summary, dict)

    # Audit endpoint returns HTTP 200 list.
    ar = client.get("/api/move/audit")
    assert ar.status_code == 200
    assert isinstance(ar.get_json()["data"]["events"], list)


def test_cli_registers_new_command_groups():
    from click.testing import CliRunner
    from scripts.fossilsafe_cli import cli

    runner = CliRunner()
    res = runner.invoke(cli, ["--help"])
    assert res.exit_code == 0
    for grp in ("reports", "verify", "media", "hw-keys", "move"):
        assert grp in res.output
    for sub in ("barcodes", "ltfs-generations", "ltfs-rollback"):
        r2 = runner.invoke(cli, ["tape", "--help"])
        assert sub in r2.output
    r3 = runner.invoke(cli, ["job", "--help"])
    assert "retry-copy" in r3.output
    r4 = runner.invoke(cli, ["system", "--help"])
    assert "streaming" in r4.output
