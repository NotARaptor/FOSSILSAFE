"""Exercise terminal workflows without touching library hardware."""
import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest
from rich.console import Console
from backend import terminal_console as ui
from scripts.fossilsafe_cli import FossilSafeTUI

SPEC = json.loads(Path(ui.__file__).with_name("openapi.json").read_text())


def console(role="admin"):
    api = Mock()
    return ui.ConsoleApp(api, FossilSafeTUI(api), {"username":"tester","role":role}, SPEC)


def test_roles_and_routes():
    admin = console()
    viewer = console("viewer")
    routes = {route for group in ui.GROUPS for route, op, _ in admin.actions(group) if op}
    assert {"GET /audit/verify", "POST /kms/rotate", "POST /jobs/{job_id}/pause", "POST /library/load/{barcode}"} <= routes
    assert {k for group in ui.GROUPS for k, op, _ in viewer.actions(group) if op} <= routes
    assert "New backup" not in [r[0] for r in viewer.actions("Jobs")]
    assert "POST /tapes/{barcode}/wipe" not in [r[0] for r in viewer.actions("Tapes")]
    assert "GET /audit" not in [r[0] for r in viewer.actions("Security")]
    for path, methods in SPEC["paths"].items():
        for method, op in methods.items():
            if path[5:] in ui.EXCLUDE or op.get("x-interface-tier") == "internal":
                continue
            assert method.upper()+" "+path[4:] in routes | ui.CUSTOM
    assert "abc123" not in str(ui.safe({"config":[{"password":"abc123","discovery_token":"abc123"}]}))


@pytest.mark.parametrize("passed,confirm", [(False,True),(True,False),(True,True)])
def test_backup_preflight_and_review(monkeypatch, passed, confirm):
    app = console("operator")
    monkeypatch.setattr(ui, "ask", lambda *args: "test")
    monkeypatch.setattr(ui.click, "confirm", lambda label, **kw: confirm if label=="Proceed" else False)
    app.pick = Mock(side_effect=["incremental", "zstd", "none"])
    app.source = lambda *a: {"source_id":"src"}
    app.tapes = lambda *a: ["FIRST", "LAST"]
    app.view = Mock()
    app.call = Mock(side_effect=[{"result":{"passed":passed}}, {"job_id":77}])
    if not passed or not confirm:
        with pytest.raises(ui.Back):
            app.backup("New backup")
        assert app.call.call_count == 1
    else:
        assert app.backup("New backup") == {"job_id":77}
        method, path, body = app.call.call_args.args
        assert (method,path)==("POST","jobs") and body["preflight_passed"]
        assert body["tapes"] == ["FIRST","LAST"] and body["backup_mode"] == "incremental"
    assert app.call.call_args_list[0].args[1]=="jobs/preflight"


@pytest.mark.parametrize("simulate", [True,False])
def test_restore_selection(monkeypatch, simulate):
    app = console("operator")
    app.choose = Mock(return_value=[1])
    app.pick = lambda name, options: options[0 if simulate else 1]
    monkeypatch.setattr(ui, "ask", lambda label, default, *a: default)
    monkeypatch.setattr(ui.click, "confirm", lambda label, **kw: label=="Proceed")
    app.call = Mock(side_effect=[{"files":[{"id":11},{"id":22}]},{"restore_id":100}])
    assert app.restore()["restore_id"]==100
    method,path,body = app.call.call_args.args
    assert (method,path)==("POST","restore/start")
    assert body["files"] == [{"id":22}] and body["simulation_mode"] is simulate
    assert body["confirm"] and not body["overwrite"]


def test_recovery_discovery_bound_to_review():
    app = console()
    app.tapes = Mock(return_value=["A","B"])
    app.review, app.view = Mock(), Mock()
    app.call = Mock(side_effect=[{"discovery_token":"some-token"},{"imported":2}])
    with patch.object(ui,"ask",return_value=""):
        assert app.rebuild()["imported"]==2
    assert app.review.call_count==2
    app.call.assert_called_with("POST","recovery/import",{"discovery_token":"some-token"})


def test_menu_and_list_selection():
    app = console()
    with patch.object(ui,"key",side_effect=["down"," ","up"," ","enter"]):
        assert app.choose("Files",["first","second"],multi=True)==[1,0]


@pytest.mark.parametrize("width,height", [(80,24),(160,50),(54,17)])
def test_menu_screen(width,height):
    app = console()
    app.c = Console(width=width,height=height,record=True)
    app.api.request.return_value={"success":True,"data":{}}
    with patch.object(ui,"key",side_effect=["enter","back","q"]):
        with pytest.raises(KeyboardInterrupt):
            app.run()
    out = app.c.export_text()
    assert "Overview" in out and "New backup" in out and "Layout(" not in out

def test_guided_backup_and_restore_reach_real_services(tmp_path, monkeypatch):
    from backend.database import Database
    from backend.services.job_service import JobService
    from backend.services.restore_service import RestoreService
    db = Database(str(tmp_path / "jobs.db"))
    db.add_tape("TEST01L6", 1)
    source = tmp_path / "input"
    source.mkdir()
    engine = Mock()
    services = JobService(db, engine, Mock(), Mock(), Mock(), Mock())
    restore = RestoreService(db, engine, Mock(), Mock())
    app = console("operator")
    app.source = lambda *a: {"source_path":str(source)}
    app.tapes = lambda *a: ["TEST01L6"]
    app.pick = Mock(side_effect=["full","none","none","Simulate and verify"])
    monkeypatch.setattr(ui,"ask",lambda label,default=None,*a: "console_test" if label=="Job name" else ("/mnt/console-recovery" if "destination" in label else default))
    monkeypatch.setattr(ui.click,"confirm",lambda label,**kw: label=="Proceed")
    app.call = Mock(side_effect=[{"result":{"passed":True}},{"job_id":1}])
    try:
        app.backup("New backup")
        with patch("threading.Thread") as thread:
            ok, job_id = services.create_job(app.call.call_args.args[2])
            assert ok, job_id
            thread.return_value.start.assert_called_once()
            assert db.get_job(job_id)["name"]=="console_test"
        app.call = Mock(side_effect=[{"files":[{"id":11,"file_path":"demo"}]},{"restore_id":1}])
        app.choose = Mock(return_value=[0])
        app.restore()
        with patch.object(db,"get_archived_file_by_id",return_value={"id":11,"file_path":"demo","file_size":3,"tape_barcode":"TEST01L6"}), patch("threading.Thread") as thread:
            ok, result = restore.initiate_restore(app.call.call_args.args[2])
            assert ok, result
            assert result["required_tapes"]==["TEST01L6"]
            thread.return_value.start.assert_called_once()
    finally:
        db.close()


def test_erase_requires_both_checks(monkeypatch):
    app = console()
    route = "POST /tapes/{barcode}/wipe"
    app.tapes = Mock(return_value="TEST01L6")
    app.field = Mock(return_value=None)
    monkeypatch.setattr(ui, "ask", Mock(side_effect=["TEST01L6","NO"]))
    with pytest.raises(ui.Back):
        app.execute(route, SPEC["paths"]["/api/tapes/{barcode}/wipe"]["post"])
    app.api.request.assert_not_called()


def test_splash_preserves_art_and_fits_short_terminals():
    assert ui.logo(61, 59).plain == ui.LOGO
    assert len(ui.LOGO.splitlines()) == 59
    for w,h in [(80,24),(160,50),(56,15),(120,72)]:
        c = Console(width=w, height=h, record=True)
        with patch.object(ui, "Console", return_value=c):
            ui.splash(Mock())
        lines = c.export_text().splitlines()
        assert len(lines) <= h-6 and all(len(line)<=w for line in lines)
        assert any("+" in line for line in lines)


def test_help_is_contextual_and_preserves_selection():
    app = console()
    app.c = Console(width=100,height=24,record=True)
    with patch.object(ui, "key", side_effect=["down","?","back","enter"]):
        assert app.choose("Jobs", ["New backup","Archive files"]) == 1
    text = app.c.export_text()
    assert "Help  /  Archive files" in text and "retention warnings" in text
    assert "Preflight" in text and "Esc Back" in text
    app.api.request.assert_not_called()


@pytest.mark.parametrize("width,height", [(54,17),(80,24),(160,50)])
def test_overview_tip_and_keys_fit(width,height):
    app = console()
    app.c = Console(width=width,height=height,record=True)
    app.api.request.return_value={"success":True, "data":{"drives":[{"id":i} for i in range(5)]}}
    with patch.object(ui, "key", return_value="enter"):
        assert app.choose("Overview", list(ui.SECTIONS), home=True)==0
    text = app.c.export_text()
    assert len(text.splitlines()) < height
    assert "Start a backup" in text and "?" in text
    if width>110:
        assert "Backup & archive" in text


def test_health_uses_real_info_contract_without_markup():
    app = console()
    responses = {"/api/status":{"version":"1.0"}, "/api/healthz":{"status":"healthy"},
                 "/api/system/info":{"uptime":93784.7}, "/api/jobs":{"data":{"jobs":[]}},
                 "/api/drive/health":{"data":{"drives":[{"id":0,"status":"idle"}]}},
                 "/api/system/libraries":{"data":[{}]}}
    app.api.request.side_effect = lambda method, path, **kw: responses[path]
    c = Console(width=100, record=True, markup=False)
    c.print(app.tui.render_system_health(), app.tui.render_hardware_summary(), app.tui.render_active_jobs())
    output = " ".join(c.export_text().split())
    assert "App uptime: 1d 02:03:04" in output and "HEALTHY" in output
    assert "Libraries: 1" in output and "No active jobs" in output
    assert "[bold" not in output and "[grey" not in output and "[b]" not in output


@pytest.mark.parametrize("width,height", [(54,17),(80,24),(160,50)])
def test_upload_hint_and_editing(width,height):
    app = console()
    app.c = Console(width=width,height=height,record=True,markup=False)
    with patch.object(ui,"key", side_effect=["A","é","left","?","help","back","enter"]):
        assert app.edit("Local file to stage") == "A?é"
    output = app.c.export_text()
    assert "machine running fsafe-cli" in output and "Help  /  Local file" in output
    assert "Esc Cancel" in output and "F1 Help" in output
    with patch.object(ui,"key", return_value="back"), pytest.raises(ui.Back):
        app.edit("Local file to stage")
    app.api.request.assert_not_called()


def test_masked_input_and_safe_confirmation():
    app = console()
    app.c = Console(width=80,height=24,record=True,markup=False)
    with patch.object(ui,"key", side_effect=[*"Keep?", "help","back","enter"]):
        assert app.edit("Password",secret=True) == "Keep?"
    assert "Keep?" not in app.c.export_text()
    with patch.object(ui,"key", side_effect=["enter","right","enter"]):
        assert app.edit("Proceed","no",confirm=True) == "no"
        assert app.edit("Proceed","no",confirm=True) == "yes"
    app.interactive = True
    with patch.object(ui,"key", return_value="back"), pytest.raises(ui.Back):
        app.review("Upload", {"filename":"example.txt"})
    app.api.request.assert_not_called()


@pytest.mark.parametrize("width,height", [(54,17),(80,24),(160,50)])
def test_terminal_refresh_only_writes_changed_rows(width,height):
    import io
    import re
    stream = io.StringIO()
    app = console()
    app.c = Console(file=stream, width=width, height=height, force_terminal=True, markup=False)
    app.head("Overview")
    assert not stream.getvalue()
    app.frame(ui.Text("ready"), "Longer tip", "Esc Back")
    initial = stream.getvalue()
    assert "ready" in initial and "\x1b[2J" not in initial and "\n" not in initial
    app.frame(ui.Text("ready"), "Longer tip", "Esc Back")
    assert stream.getvalue() == initial
    app.frame(ui.Text("ready"), "Tip", "Esc Back")
    delta = stream.getvalue()[len(initial):]
    assert re.findall(r"\x1b\[\d+;1H",delta) == [f"\x1b[{height-2};1H"]
    assert ui.Text.from_ansi(delta).cell_len == width
    app.c.width = width-5
    app.frame(ui.Text("ready"), "Tip", "Esc Back")
    assert stream.getvalue().count("ready") == 2
