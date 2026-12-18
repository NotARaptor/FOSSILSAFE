"""Regression tests for scripts/fossilsafe_cli.py dashboard and command fixes."""

from __future__ import annotations

from click.testing import CliRunner

from scripts import fossilsafe_cli


class _FakeApi:
    def __init__(self, responses):
        self.responses = responses

    def request(self, method, path, params=None, json_data=None):
        return self.responses[(method, path)]


def test_cli_dashboard_renders_live_api_envelopes():
    api = _FakeApi(
        {
            ("GET", "/api/healthz"): {"status": "healthy", "success": True},
            ("GET", "/api/status"): {"success": True, "version": "1.0.0-alpha.1", "uptime": 120.5},
            ("GET", "/api/jobs"): {
                "success": True,
                "data": {"jobs": [{"id": 7, "job_type": "backup", "status": "running", "progress": 60}]},
            },
            ("GET", "/api/drive/health"): {
                "success": True,
                "data": {"drives": [{"id": 0, "status": "idle"}]},
            },
            ("GET", "/api/system/libraries"): {"success": True, "data": [{"id": "default"}]},
        }
    )
    dash = fossilsafe_cli.FossilSafeTUI(api)

    from rich.console import Console

    console = Console(width=100, record=True)
    console.print(dash.render_system_health())
    console.print(dash.render_active_jobs())
    layout = dash.get_layout()
    layout["hardware"].update(dash.render_hardware_summary())
    layout["health"].update(dash.render_system_health())
    console.print(layout)
    rendered = " ".join(console.export_text().split())

    assert "HEALTHY" in rendered
    assert "1.0.0-alpha.1" in rendered
    assert "BACKUP" in rendered
    assert "Libraries: 1" in rendered
    assert "Drives: 1" in rendered
    assert "Drive 0: IDLE" in rendered


def test_cli_diag_run_and_kms_rotate_error_handling(monkeypatch):
    fake = _FakeApi(
        {
            ("POST", "/api/diagnostics/run"): {"success": True, "data": {"job_id": 91}},
            ("POST", "/api/kms/rotate"): {"success": False, "error": "Local only"},
        }
    )
    monkeypatch.setattr(fossilsafe_cli, "FossilSafeAPI", lambda *a, **k: fake)
    runner = CliRunner()

    res_diag = runner.invoke(fossilsafe_cli.cli, ["system", "diag", "run"])
    assert res_diag.exit_code == 0, res_diag.output
    assert "Job ID: 91" in res_diag.output

    res_rot = runner.invoke(fossilsafe_cli.cli, ["kms", "rotate", "--yes"])
    assert res_rot.exit_code == 1
    assert "Local only" in res_rot.output


def test_audit_cli_rejects_missing_or_negative_verdict(monkeypatch):
    for data in ({}, {"valid": False, "error": "checkpoint mismatch"}, {"valid": True, "verified": 2}):
        fake = _FakeApi({("GET", "/api/audit/verify"): {"success": True, "data": data}})
        monkeypatch.setattr(fossilsafe_cli, "FossilSafeAPI", lambda *a, **k: fake)
        result = CliRunner().invoke(fossilsafe_cli.cli, ["audit", "verify"])
        assert result.exit_code == (0 if data.get("valid") else 1)


def test_dashboard_and_audit_against_flask(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from flask import Flask
    from rich.console import Console
    from backend.auth import init_auth
    from backend.database import Database
    from backend.routes.system import system_bp
    from backend.routes.audit import audit_bp
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FOSSILSAFE_SKIP_HARDWARE_INIT", "1")
    monkeypatch.setenv("FOSSILSAFE_AUTOSTART_SERVICES", "0")
    monkeypatch.setenv("FOSSILSAFE_SKIP_DEP_CHECK", "1")
    from backend import lto_backend_main as main
    db = Database(str(tmp_path / "cli.db"))
    auth = init_auth(db)
    auth.create_user("admin", "local-test-123", "admin")
    token = auth.login("admin", "local-test-123")
    app = Flask(__name__)
    app.config.update(TESTING=True, db=db)
    app.tape_controller = SimpleNamespace(drive_devices=["fake0"])
    monkeypatch.setattr(main, "tape_controller", app.tape_controller)
    monkeypatch.setattr(main, "db", db)
    monkeypatch.setattr(db, "get_active_jobs", lambda: [{"job_type": "tape_format"}])
    app.register_blueprint(system_bp)
    app.register_blueprint(audit_bp)
    app.add_url_rule("/api/drive/health", view_func=main.get_drive_health)
    client = app.test_client()

    class Client:
        def request(self, method, path):
            response = client.open(path, method=method, headers={"Authorization": f"Bearer {token}"})
            assert response.status_code == 200
            return response.get_json()

    try:
        console = Console(width=100, record=True)
        console.print(fossilsafe_cli.FossilSafeTUI(Client()).render_hardware_summary())
        output = " ".join(console.export_text().split())
        assert "Drive 0: BUSY" in output and "Libraries: 1" in output
        db.add_audit_log("test")
        monkeypatch.setattr(fossilsafe_cli, "FossilSafeAPI", lambda *a, **k: Client())
        runner = CliRunner()
        assert runner.invoke(fossilsafe_cli.cli, ["audit", "verify"]).exit_code == 0
        db.execute("DELETE FROM audit_log")
        db.commit()
        failed = runner.invoke(fossilsafe_cli.cli, ["audit", "verify"])
        assert failed.exit_code == 1 and "sequence mismatch" in failed.output
    finally:
        db.close()


def test_dashboard_interactive_login_and_logout(monkeypatch):
    calls = []

    def request(self, method, path, params=None, json_data=None):
        calls.append(path)
        if path == "/api/auth/login":
            if "totp_code" not in json_data:
                return {"require_2fa": True}
            assert json_data["totp_code"] == "012345"
            return {"data": {"token": "session"}}
        assert self.headers["Authorization"] == "Bearer session"
        if path == "/api/jobs":
            raise KeyboardInterrupt
        return {}

    monkeypatch.delenv("FOSSILSAFE_API_KEY", raising=False)
    monkeypatch.setattr(fossilsafe_cli.FossilSafeAPI, "request", request)
    monkeypatch.setattr(fossilsafe_cli, "sys", type("Terminal", (), {"stdin": type("Input", (), {"isatty": lambda: True})}))
    result = CliRunner().invoke(fossilsafe_cli.cli, ["dashboard"], input="viewer\nsecret123\n012345\n")
    assert result.exit_code == 0, result.output
    assert "secret123" not in result.output and "012345" not in result.output
    assert calls == ["/api/auth/login", "/api/auth/login", "/api/jobs", "/api/auth/logout"]


def test_appliance_version_uses_build_manifest(tmp_path, monkeypatch):
    from backend import version
    monkeypatch.setattr(version, "__file__", str(tmp_path / "backend/version.py"))
    assert version.appliance_version() == version.__version__
    manifest = tmp_path / "RELEASE_MANIFEST.json"
    manifest.write_text('{"version":"1.0.1-dirty.abc1234"}')
    assert version.appliance_version() == "1.0.1-dirty.abc1234"
    manifest.write_text("invalid")
    assert version.appliance_version() == "unknown"
