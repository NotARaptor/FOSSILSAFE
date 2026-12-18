#!/usr/bin/env python3
"""
FossilSafe Unified CLI Tool
Control your FossilSafe appliance from the command line.

Environment Variables:
  FOSSILSAFE_API_URL  Base URL of the backend (default: http://127.0.0.1:5000)
  FOSSILSAFE_API_KEY  API Key for authentication (X-API-Key header)
"""

import os
import sys
import http.cookiejar
import json
import click
import urllib.request
import urllib.error
import urllib.parse
import time
from datetime import datetime
from typing import Optional, Dict, Any

try:
    from rich.console import Console
    from rich.layout import Layout
    from rich.panel import Panel
    from rich.live import Live
    from rich.table import Table
    from rich.text import Text
    from rich.align import Align
    from rich.box import ROUNDED
    RICH_AVAILABLE = True
except ImportError:
    RICH_AVAILABLE = False

class FossilSafeAPI:
    def __init__(self, base_url: str, api_key: Optional[str]):
        self.base_url = base_url.rstrip('/')
        self.headers = {"Content-Type": "application/json"}
        if api_key:
            self.headers["X-API-Key"] = api_key
        self._cookie_jar = http.cookiejar.CookieJar()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self._cookie_jar))
        self._csrf_token: Optional[str] = None

    def _ensure_csrf_token(self) -> Optional[str]:
        if self._csrf_token:
            return self._csrf_token
        try:
            req = urllib.request.Request(f"{self.base_url}/api/csrf-token", headers=self.headers, method="GET")
            with self._opener.open(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                self._csrf_token = data.get("csrf_token") or (data.get("data") or {}).get("csrf_token")
        except Exception:
            self._csrf_token = None
        return self._csrf_token

    def request(self, method: str, path: str, params: Optional[Dict] = None, json_data: Optional[Dict] = None) -> Dict[str, Any]:
        url = f"{self.base_url}{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
            
        data = None
        if json_data is not None:
            data = json.dumps(json_data).encode('utf-8')

        req_headers = dict(self.headers)
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            token = self._ensure_csrf_token()
            if token:
                req_headers["X-CSRFToken"] = token
            
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        
        try:
            with self._opener.open(req, timeout=15) as resp:
                body = resp.read().decode('utf-8')
                if not body: return {}
                try:
                    return json.loads(body)
                except json.JSONDecodeError:
                    return {"text": body}
                    
        except urllib.error.HTTPError as e:
            err_json = {}
            msg = e.reason
            try:
                err_body = e.read().decode('utf-8')
                err_json = json.loads(err_body)
                msg = err_json.get('error') or err_json.get('message') or msg
            except: pass
            
            if path == "/api/auth/login":
                if e.code == 401 and isinstance(err_json, dict) and err_json.get("require_2fa"):
                    return {"require_2fa": True}
                raise click.ClickException(f"FossilSafe login failed (HTTP {e.code}). Check your web account and 2FA code.")
            if getattr(self, "interactive", False):
                if e.code == 401:
                    raise click.ClickException("Authentication failed or session expired. Sign in again.")
                raise ValueError(f"HTTP {e.code} • {msg}")
            if e.code == 401:
                click.secho("Error: Unauthorized. Check FOSSILSAFE_API_KEY.", fg="red", err=True)
            else:
                click.secho(f"Error ({e.code}): {msg}", fg="red", err=True)
            sys.exit(1)
        except urllib.error.URLError as e:
            if getattr(self, "interactive", False):
                raise click.ClickException(f"Cannot reach the appliance: {e.reason}")
            click.secho(f"Error: Could not connect to {self.base_url}. Is the backend running? Reason: {e.reason}", fg="red", err=True)
            sys.exit(1)
        except Exception as e:
            click.secho(f"Error: {e}", fg="red", err=True)
            sys.exit(1)

    def download(self, path, params, file):
        url = self.base_url + "/api" + path + "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, headers=self.headers)
        with self._opener.open(req, timeout=60) as response:
            with open(file, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as out:
                import shutil
                shutil.copyfileobj(response, out)

    def upload_chunk(self, session, offset, chunk):
        import secrets
        boundary = secrets.token_hex(24)
        data = (f'--{boundary}\r\nContent-Disposition: form-data; name="offset"\r\n\r\n{offset}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="chunk"; filename="part"\r\n'
                'Content-Type: application/octet-stream\r\n\r\n').encode() + chunk + f"\r\n--{boundary}--\r\n".encode()
        headers = dict(self.headers)
        headers["Content-Type"] = "multipart/form-data; boundary=" + boundary
        req = urllib.request.Request(f"{self.base_url}/api/uploads/chunk/{session}", headers=headers, data=data)
        with self._opener.open(req, timeout=60) as response:
            result = json.load(response)
            if not result.get("success") or result["data"]["uploaded_size"] != offset + len(chunk):
                raise ValueError("Staging offset mismatch")

class FossilSafeTUI:
    def __init__(self, api: 'FossilSafeAPI'):
        self.api = api
        self.console = Console()
        
    def get_layout(self) -> Layout:
        layout = Layout()
        layout.split(
            Layout(name="header", size=3),
            Layout(name="main", ratio=1),
            Layout(name="footer", size=3)
        )
        layout["main"].split_row(
            Layout(name="left", ratio=2),
            Layout(name="right", ratio=1)
        )
        layout["right"].split(Layout(name="health"), Layout(name="hardware"))
        return layout

    def render_header(self) -> Panel:
        grid = Table.grid(expand=True)
        grid.add_column(justify="left", ratio=1)
        grid.add_column(justify="right")
        grid.add_row(
            Text(" FOSSILSAFE   /   Live dashboard", "bold bright_green"),
            datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        )
        return Panel(grid, border_style="green", box=ROUNDED)

    def render_system_health(self) -> Panel:
        try:
            health_res = self.api.request("GET", "/api/healthz")
            status_res = self.api.request("GET", "/api/status")
            ok = health_res.get("status") == "healthy"
            status_text = Text("HEALTHY" if ok else "UNHEALTHY", "bold bright_green" if ok else "bold red")
            uptime_val = status_res.get("uptime")
            if uptime_val is None:
                try:
                    uptime_val = self.api.request("GET", "/api/system/info").get("uptime")
                except (Exception, SystemExit):
                    uptime_val = None
            uptime_str = "Unavailable"
            if isinstance(uptime_val, (int, float)) and 0 <= uptime_val < 10**12:
                days, rest = divmod(int(uptime_val), 86400)
                hours, rest = divmod(rest, 3600)
                minutes, seconds = divmod(rest, 60)
                uptime_str = (f"{days}d " if days else "") + f"{hours:02}:{minutes:02}:{seconds:02}"
            version = (status_res.get('version') if isinstance(status_res, dict) else None) or 'unknown'

            table = Table.grid(padding=(0, 1))
            table.add_row("Status:", status_text)
            table.add_row("App uptime:", Text(uptime_str, "bold"))
            table.add_row("API Version:", Text(str(version)))
            return Panel(table, title=Text("System Health", "bold"), title_align="left", border_style="green", box=ROUNDED)
        except Exception:
            return Panel("Backend Connection Lost", title=Text("System Health", "bold"), title_align="left", border_style="red", box=ROUNDED)

    def render_active_jobs(self) -> Panel:
        try:
            res = self.api.request("GET", "/api/jobs", params={"status":"active"})
            jobs = res.get('data', {}).get('jobs', res.get('jobs', []))
            if not jobs:
                return Panel(Text("No active jobs in queue", "bright_black"), title=Text("Active Workflows", "bold"), title_align="left", border_style="green", box=ROUNDED)
            
            table = Table(box=None, expand=True)
            table.add_column("ID", style="dim")
            table.add_column("Type")
            table.add_column("Status")
            table.add_column("Progress")
            
            for j in jobs[:5]:
                progress = j.get('progress', 0)
                color = "green" if progress > 50 else "yellow"
                job_type = (j.get('job_type') or j.get('type') or 'unknown').upper()
                table.add_row(
                    str(j.get('id')),
                    Text(job_type),
                    Text(str(j.get('status', 'unknown'))),
                    Text(f"{progress}%", color)
                )
            return Panel(table, title=Text("Active Workflows", "bold"), title_align="left", border_style="green", box=ROUNDED)
        except Exception:
            return Panel("Error fetching job list", title=Text("Active Workflows", "bold"), title_align="left", border_style="red", box=ROUNDED)

    def render_recent(self, count=6):
        table = Table(box=None, expand=True, header_style="bright_cyan", padding=(0, 1))
        for column in ("ID", "Job", "Result", "Started"):
            table.add_column(column, no_wrap=True)
        try:
            response = self.api.request("GET", "/api/jobs", params={"status":"history", "limit":count})
            jobs = response["data"]["jobs"]
            for job in jobs[:count]:
                result = str(job.get("status") or "unknown")
                style = {"completed":"bright_green", "success":"bright_green", "failed":"bright_red",
                         "warning":"yellow"}.get(result.lower(), "white")
                start = job.get("start_time") or job.get("created_at") or "—"
                table.add_row(Text(str(job.get("id", "—"))), Text(str(job.get("name") or job.get("job_type") or "—")),
                              Text(result, style), Text(str(start).replace("T", " ")[:19]))
            body = table if jobs else Text("No previous jobs", "bright_black")
        except (Exception, SystemExit):
            body = Text("History unavailable", "yellow")
        return Panel(body, title=Text("Recent jobs", "bold"), title_align="left", border_style="green", box=ROUNDED)

    def render_hardware_summary(self) -> Panel:
        try:
            drives_res = self.api.request("GET", "/api/drive/health")
            libs_res = self.api.request("GET", "/api/system/libraries")
            if drives_res.get("success") is False or libs_res.get("success") is False:
                raise ValueError("Hardware unavailable")
            drives_data = drives_res.get('data', drives_res)
            drives = drives_data.get('drives', []) if isinstance(drives_data, dict) else (drives_data or [])
            libs_raw = libs_res.get('data', [])
            changers = libs_raw if isinstance(libs_raw, list) else (libs_raw.get('data', []) if isinstance(libs_raw, dict) else [])
            
            table = Table.grid(padding=(0, 1))
            table.add_row("Libraries:", Text(str(len(changers)), "bold"))
            table.add_row("Drives:", Text(str(len(drives)), "bold"))

            
            for d in drives[:3]:
                status = str(d.get('status', 'unknown'))
                color = "green" if status == "idle" else "yellow"
                label = str(d.get('display_name') or d.get('device') or f"Drive {d.get('id', '?')}")
                table.add_row(Text(f"{str(label)[:18]}:"), Text(status.upper(), style=color))
                
            return Panel(table, title=Text("Hardware Topology", "bold"), title_align="left", border_style="green", box=ROUNDED)
        except (Exception, SystemExit):
            return Panel("Hardware interface offline", title=Text("Hardware Topology", "bold"), title_align="left", border_style="red", box=ROUNDED)

    def render_footer(self) -> Panel:
        return Panel(
            Align.center(Text("Ctrl+C  Exit     •     Live dashboard", "bold")),
            style="white on grey11", box=ROUNDED
        )

@click.group(invoke_without_command=True, no_args_is_help=False)
@click.pass_context
def cli(ctx):
    """FossilSafe appliance management utility."""
    base_url = os.environ.get("FOSSILSAFE_API_URL", "http://127.0.0.1:5000")
    api_key = os.environ.get("FOSSILSAFE_API_KEY")
    ctx.obj = FossilSafeAPI(base_url, api_key)
    if ctx.invoked_subcommand is None:
        if not sys.stdin.isatty() or not sys.stdout.isatty():
            raise click.ClickException("Open fsafe-cli in a terminal, or use --help for script commands.")
        run_dashboard(ctx.obj, interactive=True)

@cli.command(name="dashboard")
@click.pass_obj
def dashboard(api):
    """Interactive real-time appliance dashboard."""
    run_dashboard(api)


def run_dashboard(api, interactive=False):
    if not RICH_AVAILABLE:
        click.secho("Error: 'rich' library is required for dashboard mode.", fg="red")
        click.echo("Install it with: pip install rich")
        return

    if interactive:
        from pathlib import Path
        root = Path(__file__).resolve().parent
        if not (root / "backend" / "terminal_console.py").is_file():
            root = root.parent
        sys.path.insert(0, str(root))
        from backend import terminal_console
        api.interactive = True
        terminal_console.splash(api)
    if not api.headers.get("X-API-Key"):
        if not sys.stdin.isatty():
            raise click.ClickException("Set FOSSILSAFE_API_KEY or run dashboard in a terminal.")
        target = urllib.parse.urlsplit(api.base_url)
        if target.scheme != "https" and not (target.scheme == "http" and target.hostname in ("127.0.0.1", "::1", "localhost")):
            raise click.ClickException("Interactive login requires HTTPS or loopback.")
        click.echo(f"Sign in to FossilSafe at {api.base_url}")
        username = click.prompt("Web username (Enter for API key)", default="", show_default=False)
        if username:
            credentials = {"username": username, "password": click.prompt("Password", hide_input=True)}
            try:
                reply = api.request("POST", "/api/auth/login", json_data=credentials)
                if reply.get("require_2fa"):
                    credentials["totp_code"] = click.prompt("Authenticator code", hide_input=True)
                    reply = api.request("POST", "/api/auth/login", json_data=credentials)
            finally:
                credentials.clear()
            token = (reply.get("data") or {}).get("token") or reply.get("token")
            if not token:
                raise click.ClickException("Login did not return a session.")
            api.headers["Authorization"] = f"Bearer {token}"
        else:
            api.headers["X-API-Key"] = click.prompt("API key", hide_input=True)

    try:
        tui = FossilSafeTUI(api)
        if interactive:
            terminal_console.launch(api, tui)
            return
        layout = tui.get_layout()

        def refresh():
            layout["header"].update(tui.render_header())
            layout["left"].update(tui.render_active_jobs())
            layout["health"].update(tui.render_system_health())
            layout["hardware"].update(tui.render_hardware_summary())
            layout["footer"].update(tui.render_footer())

        refresh()
        with Live(layout, auto_refresh=False, screen=True) as live:
            while True:
                time.sleep(0.5)
                refresh()
                live.refresh()
    except KeyboardInterrupt:
        pass
    finally:
        if "Authorization" in api.headers:
            try:
                api.request("POST", "/api/auth/logout")
            except (SystemExit, ValueError, click.ClickException):
                click.echo("Could not confirm session logout.", err=True)
            finally:
                api.headers.pop("Authorization", None)

# --- System Commands ---
@cli.group()
def system():
    """System information and diagnostics."""
    pass

@system.command(name="status")
@click.pass_obj
def system_status(api):
    """Show system status summary."""
    res = api.request("GET", "/api/status")
    click.echo(json.dumps(res.get('data') or res, indent=2))

@system.command(name="health")
@click.pass_obj
def system_health(api):
    """Check system health status."""
    res = api.request("GET", "/api/healthz")
    data = res.get('data') or res
    ok = (res.get('status') == 'healthy') or (res.get('success') is True) or bool(data.get('ok'))
    status = click.style("OK", fg="green") if ok else click.style("ERROR", fg="red")
    click.echo(f"Overall Health: {status}")
    click.echo(json.dumps(data, indent=2))

@system.group(name="diag")
def system_diag():
    """Hardware diagnostics and support bundles."""
    pass

@system_diag.command(name="run")
@click.option("--type", "diag_type", default="smart", help="Diagnostic type (smart, mechanical, full)")
@click.pass_obj
def system_diag_run(api, diag_type):
    """Initiate a new hardware diagnostic check."""
    res = api.request("POST", "/api/diagnostics/run", json_data={"type": diag_type})
    data = res.get('data', {})
    job_id = data.get('job_id') or data.get('id')
    click.echo(f"Diagnostic started. Job ID: {job_id}")

@system_diag.command(name="history")
@click.option("--limit", default=10, help="Number of reports to show")
@click.pass_obj
def system_diag_history(api, limit):
    """List historical diagnostic reports."""
    res = api.request("GET", "/api/diagnostics/reports", params={"limit": limit})
    reports = res.get('data', {}).get('reports', res.get('reports', []))
    click.echo(f"{'ID':<6} {'Date':<20} {'Status':<12} {'Summary'}")
    click.echo("-" * 70)
    for r in reports:
        click.echo(f"{r.get('id'):<6} {r.get('created_at', ''):<20} {r.get('status', ''):<12} {r.get('summary', '')}")

@system_diag.command(name="bundle")
@click.pass_obj
def system_support_bundle(api):
    """Generate and trigger support bundle creation."""
    res = api.request("POST", "/api/diagnostics/bundle")
    click.echo(f"Support bundle generation initiated: {res.get('message')}")

@system.command(name="libraries")
@click.pass_obj
def system_libraries(api):
    """List configured tape libraries."""
    res = api.request("GET", "/api/system/libraries")
    libs = res.get('data', []) if isinstance(res.get('data'), list) else res.get('data', {}).get('data', [])
    click.echo(f"{'ID':<20} {'Name':<30} {'Default'}")
    click.echo("-" * 60)
    for lib in libs:
        is_def = "*" if lib.get('is_default') else ""
        click.echo(f"{lib.get('id'):<20} {lib.get('display_name'):<30} {is_def}")

# --- Tape Commands ---
@cli.group()
def tape():
    """Tape library and media operations."""
    pass

@tape.command(name="list")
@click.pass_obj
def tape_list(api):
    """List current media inventory."""
    res = api.request("GET", "/api/tapes")
    tapes = res.get('data', {}).get('tapes', [])
    click.echo(f"{'Barcode':<12} {'Slot':<10} {'State':<10} {'Active Job'}")
    click.echo("-" * 50)
    for t in tapes:
        state = str(t.get('status') or ("FULL" if t.get('drive_full') else "AVAILABLE")).upper()
        slot_val = t.get('slot') if t.get('slot') is not None else t.get('slot_number')
        locCode = f"Dr{t.get('drive_index')}" if t.get('location_type') == 'drive' else f"S{slot_val}"
        click.echo(f"{t.get('barcode') or '<NO ID>':<12} {locCode:<10} {state:<10} {t.get('active_job_id') or ''}")

@tape.command(name="load")
@click.argument("barcode")
@click.option("--drive", type=int, default=0, help="Drive index")
@click.pass_obj
def tape_load(api, barcode, drive):
    """Load media into a drive."""
    res = api.request("POST", f"/api/library/load/{barcode}", params={"drive": drive})
    click.echo(res.get('message', 'Load command sent'))

@tape.command(name="unload")
@click.option("--drive", type=int, default=0, help="Drive index")
@click.pass_obj
def tape_unload(api, drive):
    """Unload media from a drive."""
    res = api.request("POST", "/api/library/unload", json_data={"drive": drive})
    click.echo(res.get('message', 'Unload command sent'))


@tape.command(name="reconcile")
@click.pass_obj
def tape_reconcile(api):
    """Inspect library inventory reconciliation and unresolved drive release blocks."""
    res = api.request("GET", "/api/library/reconcile")
    rec = res.get('data', {}).get('reconciliation', {})
    click.echo(json.dumps(rec, indent=2))


@tape.command(name="clear-drive-block")
@click.option("--drive", type=int, default=0, help="Blocked drive index")
@click.option("--expected-barcode", default=None, help="Optional expected cartridge barcode")
@click.pass_obj
def tape_clear_drive_block(api, drive, expected_barcode):
    """Verify device release + inventory and clear an unresolved drive release block (admin)."""
    action = {"type": "clear_drive_block", "drive": drive}
    if expected_barcode:
        action["expected_barcode"] = expected_barcode
    res = api.request("POST", "/api/library/reconcile", json_data={"actions": [action]})
    results = res.get('data', {}).get('results', [])
    click.echo(json.dumps(results or res, indent=2))

# --- KMS Commands ---
@cli.group()
def kms():
    """Key Management System configuration."""
    pass

@kms.command(name="status")
@click.pass_obj
def kms_status(api):
    """Show KMS provider health and status."""
    res = api.request("GET", "/api/kms/status")
    click.echo(json.dumps(res, indent=2))

@kms.command(name="rotate")
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def kms_rotate(api, yes):
    """Rotate the master encryption key."""
    if not yes:
        click.confirm("Are you sure you want to rotate the master encryption key?", abort=True)
    res = api.request("POST", "/api/kms/rotate")
    if res.get('success') is False:
        click.echo(f"KMS key rotation failed: {res.get('error') or 'Unknown error'}", err=True)
        sys.exit(1)
    click.echo(res.get('message', 'Rotation initiated'))

# --- Audit Commands ---
@cli.group()
def audit():
    """Audit log inspection and verification."""
    pass

@audit.command(name="verify")
@click.pass_obj
def audit_verify(api):
    """Trigger a cryptographic integrity audit."""
    res = api.request("GET", "/api/audit/verify")
    data = res.get('data') or {}
    if not res.get("success") or data.get("valid") is not True:
        raise click.ClickException(data.get("error") or res.get("message") or "Audit verification failed")
    click.echo(f"Verified {data.get('verified', 0)} audit entries")
    if data.get("legacy_entries"):
        click.echo("Legacy entries lack IP and row identity protection.")
    if not data.get("checkpoint_verified"):
        click.echo("No verified audit checkpoint.")

@audit.command(name="history")
@click.option("--limit", default=10, help="Number of records to show")
@click.pass_obj
def audit_history(api, limit):
    """Show historical integrity audit results."""
    res = api.request("GET", "/api/audit/verification-history", params={"limit": limit})
    history = res.get('data', {}).get('history', res.get('history', []))
    click.echo(f"{'Date':<20} {'Result':<10} {'Entries':<8} {'Error'}")
    click.echo("-" * 60)
    for h in history:
        res_str = click.style("VALID", fg="green") if h.get('valid') else click.style("FAILED", fg="red")
        click.echo(f"{h.get('timestamp', ''):<20} {res_str:<10} {h.get('total_entries', 0):<8} {h.get('error_message') or ''}")

# --- Job Commands ---
@cli.group()
def job():
    """Backup and maintenance job management."""
    pass

@job.command(name="list")
@click.option("--limit", default=10, help="Number of jobs to show")
@click.pass_obj
def job_list(api, limit):
    """List recent job execution status."""
    res = api.request("GET", "/api/jobs", params={"limit": limit})
    jobs = res.get('data', {}).get('jobs', [])
    click.echo(f"{'ID':<6} {'Name':<25} {'Type':<12} {'Status':<15}")
    click.echo("-" * 65)
    for j in jobs:
        job_kind = str(j.get('job_type') or j.get('type') or 'unknown')
        status_style = {"fg": "green"} if j['status'] == 'completed' else {"fg": "red"} if j['status'] == 'failed' else {"fg": "yellow"}
        click.echo(f"{j['id']:<6} {j.get('name', '')[:25]:<25} {job_kind[:12]:<12} ", nl=False)
        click.secho(j['status'], **status_style)

@job.command(name="cancel")
@click.argument("job_id", type=int)
@click.pass_obj
def job_cancel(api, job_id):
    """Cancel an active job."""
    res = api.request("POST", f"/api/jobs/{job_id}/cancel")
    if res.get('success'):
        click.secho(f"Job {job_id} cancelled.", fg="green")
    else:
        click.secho(f"Failed to cancel job {job_id}: {res.get('error')}", fg="red")

@job.command(name="pause")
@click.argument("job_id", type=int)
@click.pass_obj
def job_pause(api, job_id):
    """Pause an active job."""
    res = api.request("POST", f"/api/jobs/{job_id}/pause")
    if res.get('success'):
        click.secho(f"Job {job_id} paused.", fg="green")
    else:
        click.secho(f"Failed to pause job {job_id}: {res.get('error')}", fg="red")



# --- Settings Commands ---
@cli.group()
def settings():
    """Appliance configuration and settings."""
    pass

@settings.command(name="show")
@click.pass_obj
def settings_show(api):
    """Show current appliance settings."""
    res = api.request("GET", "/api/settings")
    click.echo(json.dumps(res.get('data') or res.get('settings') or res, indent=2))

if __name__ == "__main__":
    cli()
