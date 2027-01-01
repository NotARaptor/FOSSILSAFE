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

    def download_binary(self, method: str, path: str, output_path: str, json_data: Optional[Dict] = None) -> int:
        url = f"{self.base_url}{path}"
        data = json.dumps(json_data).encode('utf-8') if json_data is not None else None
        req_headers = dict(self.headers)
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            token = self._ensure_csrf_token()
            if token:
                req_headers["X-CSRFToken"] = token
        req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
        try:
            with self._opener.open(req, timeout=60) as resp:
                raw = resp.read()
            with open(output_path, "wb") as out:
                out.write(raw)
            return len(raw)
        except urllib.error.HTTPError as e:
            msg = e.read().decode("utf-8", errors="replace")[:300]
            raise click.ClickException(f"Download failed (HTTP {e.code}): {msg}")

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
        with self._opener.open(req, timeout=300) as response:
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
        with self._opener.open(req, timeout=300) as response:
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

@system.command(name="probe")
@click.option("--format", "fmt", type=click.Choice(["json", "markdown"]), default="json", show_default=True, help="Output format")
@click.pass_obj
def system_probe(api, fmt):
    """Run a read-only hardware compatibility and device-binding probe."""
    if fmt == "markdown":
        res = api.request("GET", "/api/diagnostics/hardware-probe?format=markdown")
        click.echo(res if isinstance(res, str) else json.dumps(res, indent=2))
    else:
        res = api.request("GET", "/api/diagnostics/hardware-probe")
        click.echo(json.dumps(res.get('data') or res, indent=2))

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


@tape.command(name="reclaim-candidates")
@click.option("--threshold", type=float, default=50.0, help="Reclaimable fragmentation threshold percentage")
@click.pass_obj
def tape_reclaim_candidates(api, threshold):
    """List tapes eligible for reclamation."""
    res = api.request("GET", "/api/tapes/reclaim/candidates", params={"threshold": threshold})
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to list reclaim candidates", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@tape.command(name="reclaim-start")
@click.argument("barcodes", nargs=-1, required=True)
@click.option("--dest", required=True, help="Destination barcode for reclaimed data")
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def tape_reclaim_start(api, barcodes, dest, yes):
    """Start tape reclamation from source barcodes onto a destination tape (admin)."""
    if not yes:
        click.confirm(f"Start reclamation of {', '.join(barcodes)} into {dest}?", abort=True)
    res = api.request("POST", "/api/tapes/reclaim/start", json_data={"source_barcodes": list(barcodes), "dest_barcode": dest})
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to start reclamation", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@tape.command(name="force-unload")
@click.option("--drive", type=int, default=0, help="Drive index")
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def tape_force_unload(api, drive, yes):
    """Force-unload a tape from a drive (admin)."""
    if not yes:
        click.confirm(f"Force-unload drive {drive}? Ensure no active I/O is running.", abort=True)
    res = api.request("POST", "/api/library/force-unload", json_data={"drive": drive})
    if res.get("success") is False:
        click.echo(res.get("error") or "Force unload failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@tape.command(name="vault-set")
@click.argument("barcode")
@click.option("--location", type=click.Choice(["library", "offsite", "transit", "retired"]), required=True, help="Cartridge location")
@click.option("--container", "vault_container", default=None, help="Offsite vault container ID")
@click.pass_obj
def tape_vault_set(api, barcode, location, vault_container):
    """Update offsite vault location and container metadata for a tape."""
    payload = {"location": location}
    if vault_container is not None:
        payload["vault_container"] = vault_container
    res = api.request("PUT", f"/api/tapes/{barcode}/vault", json_data=payload)
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to update vault metadata", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@tape.command(name="mailslot-export")
@click.argument("barcodes", nargs=-1, required=True)
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def tape_mailslot_export(api, barcodes, yes):
    """Export one or more data cartridges to mailslot/I/E slots."""
    if not yes:
        click.confirm(f"Export {len(barcodes)} tape(s) to mailslot?", abort=True)
    res = api.request("POST", "/api/tapes/mailslot/batch-export", json_data={"barcodes": list(barcodes)})
    if res.get("success") is False:
        click.echo(res.get("error") or "Mailslot export failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@tape.command(name="mailslot-import")
@click.argument("barcodes", nargs=-1, required=True)
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def tape_mailslot_import(api, barcodes, yes):
    """Import one or more cartridges from mailslot/I/E slots into the library."""
    if not yes:
        click.confirm(f"Import {len(barcodes)} tape(s) from mailslot?", abort=True)
    res = api.request("POST", "/api/tapes/mailslot/batch-import", json_data={"barcodes": list(barcodes)})
    if res.get("success") is False:
        click.echo(res.get("error") or "Mailslot import failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@tape.command(name="telemetry")
@click.argument("barcode")
@click.pass_obj
def tape_telemetry(api, barcode):
    """Show stored MAM/TapeAlert telemetry samples for a cartridge."""
    res = api.request("GET", f"/api/tapes/{barcode}/telemetry")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to fetch telemetry", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Library Commands ---
@cli.group()
def library():
    """Tape library recovery operations."""
    pass


@library.command(name="recover")
@click.option("--drive", type=int, default=0, help="Drive index")
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def library_recover(api, drive, yes):
    """Run library hardware recovery routine (admin)."""
    if not yes:
        click.confirm(f"Run library recovery for drive {drive}?", abort=True)
    res = api.request("POST", "/api/library/recover", json_data={"drive": drive})
    if res.get("success") is False:
        click.echo(res.get("error") or "Library recovery failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Maintenance Window Commands ---
@cli.group()
def maintenance():
    """Maintenance window management."""
    pass


@maintenance.command(name="list")
@click.pass_obj
def maintenance_list(api):
    """List configured maintenance windows."""
    res = api.request("GET", "/api/maintenance/windows")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to list maintenance windows", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@maintenance.command(name="active")
@click.pass_obj
def maintenance_active(api):
    """Check whether a maintenance window is currently active."""
    res = api.request("GET", "/api/maintenance/active")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to check maintenance status", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@maintenance.command(name="create")
@click.option("--name", required=True, help="Window name")
@click.option("--start", "start_time", required=True, help="Start time HH:MM")
@click.option("--end", "end_time", required=True, help="End time HH:MM")
@click.option("--recurring", is_flag=True, default=False, help="Repeat on specified days")
@click.option("--day", "days", multiple=True, help="Day name (e.g. monday)")
@click.pass_obj
def maintenance_create(api, name, start_time, end_time, recurring, days):
    """Create a maintenance window."""
    res = api.request(
        "POST",
        "/api/maintenance/windows",
        json_data={"name": name, "start_time": start_time, "end_time": end_time, "recurring": recurring, "days": list(days)},
    )
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to create maintenance window", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@maintenance.command(name="delete")
@click.argument("window_id", type=int)
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def maintenance_delete(api, window_id, yes):
    """Delete a maintenance window."""
    if not yes:
        click.confirm(f"Delete maintenance window #{window_id}?", abort=True)
    res = api.request("DELETE", f"/api/maintenance/windows/{window_id}")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to delete maintenance window", err=True)
        sys.exit(1)
    click.echo(res.get("message", "Maintenance window deleted"))


# --- Config Export / Import Commands ---
@cli.group()
def config():
    """Export and import appliance configuration."""
    pass


@config.command(name="export")
@click.option("--output", "output_path", default=None, help="Output JSON file path (written with mode 0600)")
@click.pass_obj
def config_export(api, output_path):
    """Export redacted appliance configuration as JSON (admin)."""
    res = api.request("GET", "/api/config/export")
    if res.get("success") is False:
        click.echo(res.get("error") or "Config export failed", err=True)
        sys.exit(1)
    payload = json.dumps(res, indent=2)
    if output_path:
        fd = os.open(output_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.chmod(output_path, 0o600)
        click.echo(f"Exported configuration to {output_path} (mode 0600)")
    else:
        click.echo(payload)


@config.command(name="import")
@click.argument("file_path", type=click.Path(exists=True, dir_okay=False))
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def config_import(api, file_path, yes):
    """Import appliance configuration from a JSON file (admin)."""
    with open(file_path, "r", encoding="utf-8") as handle:
        data = json.load(handle)
    if not yes:
        click.confirm(f"Import configuration from {file_path}?", abort=True)
    res = api.request("POST", "/api/config/import", json_data=data)
    if res.get("success") is False:
        click.echo(res.get("error") or "Config import failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Verification Commands ---
@cli.group()
def verify():
    """Tape verification jobs."""
    pass


@verify.command(name="start")
@click.argument("barcodes", nargs=-1, required=True)
@click.pass_obj
def verify_start(api, barcodes):
    """Start a manual verification job for one or more tapes."""
    res = api.request("POST", "/api/verification/start", json_data={"tapes": list(barcodes)})
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to start verification", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@verify.command(name="status")
@click.argument("job_id", type=int)
@click.pass_obj
def verify_status(api, job_id):
    """Check status of a verification job."""
    res = api.request("GET", f"/api/jobs/{job_id}")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to fetch job status", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- User Admin Commands (API key management requires interactive web session) ---
@cli.group()
def user():
    """User account administration (API key management requires interactive web session)."""
    pass


@user.command(name="list")
@click.pass_obj
def user_list(api):
    """List user accounts (admin)."""
    res = api.request("GET", "/api/auth/users")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to list users", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@user.command(name="reset-password")
@click.argument("user_id", type=int)
@click.pass_obj
def user_reset_password(api, user_id):
    """Reset a user's password via secure interactive prompt (admin)."""
    new_password = click.prompt("New password", hide_input=True, confirmation_prompt=True)
    res = api.request("POST", f"/api/auth/users/{user_id}/reset-password", json_data={"new_password": new_password})
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to reset password", err=True)
        sys.exit(1)
    click.echo(res.get("message", "Password reset successfully"))


@user.command(name="disable-2fa")
@click.argument("user_id", type=int)
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def user_disable_2fa(api, user_id, yes):
    """Disable 2FA and revoke recovery codes for a user (admin)."""
    if not yes:
        click.confirm(f"Disable 2FA for user #{user_id}?", abort=True)
    res = api.request("POST", f"/api/auth/users/{user_id}/disable-2fa")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to disable 2FA", err=True)
        sys.exit(1)
    click.echo(res.get("message", "2FA disabled for user"))


# --- Schedule Commands ---
@cli.group()
def schedule():
    """Manage scheduled backup and archive jobs."""
    pass


@schedule.command(name="list")
@click.pass_obj
def schedule_list(api):
    """List configured schedules."""
    res = api.request("GET", "/api/schedules")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to list schedules", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@schedule.command(name="create")
@click.option("--name", required=True, help="Schedule name")
@click.option("--source-id", required=True, help="Configured source ID (smb, local, or nfs)")
@click.option("--cron", "cron_expression", required=True, help="6-field UTC cron expression")
@click.option("--job-type", type=click.Choice(["backup", "archive"]), default="backup", show_default=True)
@click.option("--backup-mode", type=click.Choice(["full", "incremental"]), default="full", show_default=True)
@click.option("--compression", type=click.Choice(["none", "gzip", "zstd", "lz4"]), default="none", show_default=True)
@click.option("--bandwidth-limit", "bandwidth_limit_mibps", type=float, default=None, help="Optional limit in MiB/s (1-10000)")
@click.option("--tape", "tapes", multiple=True, help="Target tape barcode (repeatable)")
@click.option("--disabled", is_flag=True, default=False, help="Create schedule disabled")
@click.pass_obj
def schedule_create(api, name, source_id, cron_expression, job_type, backup_mode, compression, bandwidth_limit_mibps, tapes, disabled):
    """Create a recurring backup or archive schedule (smb, local, nfs)."""
    payload = {
        "name": name,
        "source_id": source_id,
        "cron_expression": cron_expression,
        "job_type": job_type,
        "backup_mode": backup_mode,
        "compression": compression,
        "enabled": not disabled,
    }
    if tapes:
        payload["tapes"] = list(tapes)
    if bandwidth_limit_mibps is not None:
        payload["bandwidth_limit_mibps"] = bandwidth_limit_mibps
    res = api.request("POST", "/api/schedules", json_data=payload)
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to create schedule", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@schedule.command(name="toggle")
@click.argument("schedule_id", type=int)
@click.pass_obj
def schedule_toggle(api, schedule_id):
    """Toggle a schedule enabled/disabled."""
    res = api.request("POST", f"/api/schedules/{schedule_id}/toggle")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to toggle schedule", err=True)
        sys.exit(1)
    click.echo(res.get("message", "Schedule toggled"))


@schedule.command(name="delete")
@click.argument("schedule_id", type=int)
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def schedule_delete(api, schedule_id, yes):
    """Delete a schedule."""
    if not yes:
        click.confirm(f"Delete schedule #{schedule_id}?", abort=True)
    res = api.request("DELETE", f"/api/schedules/{schedule_id}")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to delete schedule", err=True)
        sys.exit(1)
    click.echo(res.get("message", "Schedule deleted"))


# --- Autopilot Commands ---
@cli.group()
def autopilot():
    """Inspect autopilot status and alerts."""
    pass


@autopilot.command(name="status")
@click.pass_obj
def autopilot_status(api):
    """Show autopilot status."""
    res = api.request("GET", "/api/autopilot/status")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to get autopilot status", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@autopilot.command(name="alerts")
@click.option("--acknowledged", is_flag=True, default=False, help="Show acknowledged alerts")
@click.pass_obj
def autopilot_alerts(api, acknowledged):
    """List autopilot alerts."""
    res = api.request("GET", "/api/autopilot/alerts", params={"acknowledged": "true" if acknowledged else "false"})
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to list autopilot alerts", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@autopilot.command(name="acknowledge")
@click.argument("alert_id")
@click.pass_obj
def autopilot_acknowledge(api, alert_id):
    """Acknowledge an autopilot alert."""
    res = api.request("POST", f"/api/autopilot/alerts/{alert_id}/acknowledge")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to acknowledge alert", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@autopilot.command(name="settings")
@click.pass_obj
def autopilot_settings(api):
    """Show current autopilot settings."""
    res = api.request("GET", "/api/autopilot/settings")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to fetch autopilot settings", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- External Media Commands ---
@cli.group()
def media():
    """Manage external USB and block storage devices."""
    pass


@media.command(name="list")
@click.pass_obj
def media_list(api):
    """List detected external media devices."""
    res = api.request("GET", "/api/external-media")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to list external media", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("drives") or res.get("data") or res, indent=2))


@media.command(name="mount")
@click.argument("device")
@click.option("--mount-point", default=None, help="Optional mount point")
@click.pass_obj
def media_mount(api, device, mount_point):
    """Mount an external media device."""
    enc = urllib.parse.quote(device, safe="")
    body = {"mount_point": mount_point} if mount_point else {}
    res = api.request("POST", f"/api/external-media/{enc}/mount", json_data=body)
    if res.get("success") is False:
        click.echo(res.get("error") or "Mount failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res, indent=2))


@media.command(name="unmount")
@click.argument("device")
@click.pass_obj
def media_unmount(api, device):
    """Unmount an external media device."""
    enc = urllib.parse.quote(device, safe="")
    res = api.request("POST", f"/api/external-media/{enc}/unmount")
    if res.get("success") is False:
        click.echo(res.get("error") or "Unmount failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res, indent=2))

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


@job.command(name="resume")
@click.argument("job_id", type=int)
@click.pass_obj
def job_resume(api, job_id):
    """Resume a paused job."""
    res = api.request("POST", f"/api/jobs/{job_id}/resume")
    if res.get("success") is False:
        click.echo(res.get("error") or f"Failed to resume job {job_id}", err=True)
        sys.exit(1)
    click.echo(res.get("message") or f"Job {job_id} resumed.")


@job.command(name="dry-run")
@click.option("--source-id", required=True, help="Configured source ID")
@click.option("--include", "include_patterns", multiple=True, help="Glob include pattern (repeatable)")
@click.option("--exclude", "exclude_patterns", multiple=True, help="Glob exclude pattern (repeatable)")
@click.pass_obj
def job_dry_run(api, source_id, include_patterns, exclude_patterns):
    """Run a non-destructive dry-run scan against a configured source."""
    payload = {"source_id": source_id}
    if include_patterns:
        payload["include_patterns"] = list(include_patterns)
    if exclude_patterns:
        payload["exclude_patterns"] = list(exclude_patterns)
    res = api.request("POST", "/api/jobs/dryrun", json_data=payload)
    if res.get("success") is False:
        click.echo(res.get("error") or "Dry-run failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@job.command(name="create")
@click.option("--name", required=True, help="Job name")
@click.option("--source-id", required=True, help="Configured source ID")
@click.option("--tape", "tapes", multiple=True, required=True, help="Target data tape barcode (repeatable)")
@click.option("--job-type", type=click.Choice(["backup", "archive"]), default="backup", show_default=True)
@click.option("--backup-mode", type=click.Choice(["full", "incremental"]), default="full", show_default=True)
@click.option("--compression", type=click.Choice(["none", "gzip", "zstd", "lz4"]), default="none", show_default=True)
@click.option("--bandwidth-limit", "bandwidth_limit_mibps", type=float, default=None, help="Optional limit in MiB/s (1-10000)")
@click.option("--include", "include_patterns", multiple=True, help="Glob include pattern (repeatable)")
@click.option("--exclude", "exclude_patterns", multiple=True, help="Glob exclude pattern (repeatable)")
@click.option("--preflight-passed", is_flag=True, default=False, help="Mark first-run preflight as passed")
@click.option("--duplicate", is_flag=True, default=False, help="Write duplicated A/B copies")
@click.option("--verify/--no-verify", default=True, show_default=True)
@click.pass_obj
def job_create(api, name, source_id, tapes, job_type, backup_mode, compression, bandwidth_limit_mibps, include_patterns, exclude_patterns, preflight_passed, duplicate, verify):
    """Queue a new backup or archive job."""
    payload = {
        "name": name,
        "source_id": source_id,
        "tapes": list(tapes),
        "job_type": job_type,
        "backup_mode": backup_mode,
        "compression": compression,
        "verify": verify,
        "duplicate": duplicate,
        "preflight_passed": preflight_passed,
    }
    if bandwidth_limit_mibps is not None:
        payload["bandwidth_limit_mibps"] = bandwidth_limit_mibps
    if include_patterns:
        payload["include_patterns"] = list(include_patterns)
    if exclude_patterns:
        payload["exclude_patterns"] = list(exclude_patterns)
    res = api.request("POST", "/api/jobs", json_data=payload)
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to create job", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Restore Commands ---
@cli.group()
def restore():
    """Start, inspect, and download restores."""
    pass


@restore.command(name="start")
@click.option("--file-id", "file_ids", type=int, multiple=True, help="Archived file ID to restore (repeatable)")
@click.option("--destination", required=True, help="Destination directory on appliance")
@click.option("--overwrite", is_flag=True, default=False, help="Allow overwriting existing files")
@click.option("--simulation", is_flag=True, default=False, help="Verify without writing restored files")
@click.option("--target-source-id", default=None, help="Optional remote target source ID (smb, nfs, ssh)")
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def restore_start(api, file_ids, destination, overwrite, simulation, target_source_id, yes):
    """Initiate a selective restore job."""
    if not yes:
        click.confirm(f"Start restore to {destination}?", abort=True)
    payload = {
        "file_ids": list(file_ids),
        "destination": destination,
        "overwrite": overwrite,
        "simulation_mode": simulation,
        "confirm": True,
    }
    if target_source_id:
        payload["target_source_id"] = target_source_id
    res = api.request("POST", "/api/restore/start", json_data=payload)
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to start restore", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@restore.command(name="status")
@click.argument("restore_id", type=int, required=False)
@click.pass_obj
def restore_status(api, restore_id):
    """List restore jobs or inspect a specific restore ID."""
    path = f"/api/restore/jobs/{restore_id}" if restore_id is not None else "/api/restore/jobs"
    res = api.request("GET", path)
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to fetch restore status", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@restore.command(name="download")
@click.argument("restore_id", type=int)
@click.option("--path", "rel_path", required=True, help="Relative path inside the completed restore")
@click.option("--output", required=True, type=click.Path(dir_okay=False), help="Local destination file (mode 0600)")
@click.pass_obj
def restore_download(api, restore_id, rel_path, output):
    """Download a single restored file from a completed restore job."""
    api.download(f"/restore/jobs/{restore_id}/download", {"path": rel_path}, output)
    click.echo(f"Downloaded {rel_path} to {output}")


# --- Source & SSH Host-Key Commands ---
@cli.group()
def source():
    """Manage backup sources and pinned SSH host keys."""
    pass


@source.command(name="list")
@click.pass_obj
def source_list(api):
    """List configured backup sources."""
    res = api.request("GET", "/api/sources")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to list sources", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@source.command(name="test")
@click.argument("source_id")
@click.pass_obj
def source_test(api, source_id):
    """Test connectivity to a configured source."""
    res = api.request("POST", "/api/sources/test", json_data={"source_id": source_id})
    if res.get("success") is False:
        click.echo(res.get("error") or "Source test failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@source.command(name="delete")
@click.argument("source_id")
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def source_delete(api, source_id, yes):
    """Delete a configured source (admin)."""
    if not yes:
        click.confirm(f"Delete source '{source_id}'?", abort=True)
    res = api.request("DELETE", f"/api/sources/{source_id}")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to delete source", err=True)
        sys.exit(1)
    click.echo(res.get("message", "Source deleted"))


@source.command(name="ssh-keys")
@click.pass_obj
def source_ssh_keys(api):
    """List discovered and pinned SSH host keys."""
    res = api.request("GET", "/api/sources/ssh-host-keys")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to list SSH host keys", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@source.command(name="ssh-probe")
@click.argument("host")
@click.option("--port", type=int, default=22, show_default=True)
@click.pass_obj
def source_ssh_probe(api, host, port):
    """Probe an SSH host and record unverified host-key fingerprints."""
    res = api.request("POST", "/api/sources/ssh-host-keys/probe", json_data={"host": host, "port": port})
    if res.get("success") is False:
        click.echo(res.get("error") or "SSH host-key probe failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@source.command(name="ssh-verify")
@click.argument("key_id", type=int)
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def source_ssh_verify(api, key_id, yes):
    """Approve and pin a probed SSH host key (admin)."""
    if not yes:
        click.confirm(f"Trust and pin SSH host key #{key_id}?", abort=True)
    res = api.request("POST", f"/api/sources/ssh-host-keys/{key_id}/verify")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to verify SSH host key", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@source.command(name="ssh-delete")
@click.argument("key_id", type=int)
@click.option("--yes", is_flag=True, help="Skip confirmation")
@click.pass_obj
def source_ssh_delete(api, key_id, yes):
    """Delete a stored SSH host key (admin)."""
    if not yes:
        click.confirm(f"Delete SSH host key #{key_id}?", abort=True)
    res = api.request("DELETE", f"/api/sources/ssh-host-keys/{key_id}")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to delete SSH host key", err=True)
        sys.exit(1)
    click.echo(res.get("message", "SSH host key deleted"))


# --- Retention Commands ---
@cli.group()
def retention():
    """Inspect and evaluate GFS retention policies."""
    pass


@retention.command(name="status")
@click.pass_obj
def retention_status(api):
    """Show GFS retention policy status."""
    res = api.request("GET", "/api/retention/status")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to fetch retention status", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@retention.command(name="evaluate")
@click.option("--apply", "apply_changes", is_flag=True, default=False, help="Apply non-destructive reclaimable transitions")
@click.pass_obj
def retention_evaluate(api, apply_changes):
    """Evaluate GFS retention policies (dry-run by default)."""
    res = api.request("POST", "/api/retention/evaluate", json_data={"apply": apply_changes})
    if res.get("success") is False:
        click.echo(res.get("error") or "Retention evaluation failed", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Backup Set Commands ---
@cli.group(name="backup-set")
def backup_set():
    """Inspect backup sets and point-in-time snapshot trees."""
    pass


@backup_set.command(name="list")
@click.pass_obj
def backup_set_list(api):
    """List backup sets."""
    res = api.request("GET", "/api/backup-sets")
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to list backup sets", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@backup_set.command(name="tree")
@click.argument("backup_set_id")
@click.option("--snapshot-id", default=None, help="Specific snapshot ID")
@click.option("--path", "subpath", default="", help="Relative directory path inside snapshot")
@click.pass_obj
def backup_set_tree(api, backup_set_id, snapshot_id, subpath):
    """Browse point-in-time directory tree for a backup set."""
    params = {}
    if snapshot_id is not None:
        params["snapshot_id"] = snapshot_id
    if subpath:
        params["path"] = subpath
    res = api.request("GET", f"/api/backup-sets/{backup_set_id}/tree", params=params)
    if res.get("success") is False:
        click.echo(res.get("error") or "Failed to browse backup set tree", err=True)
        sys.exit(1)
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Notifications Commands ---
@cli.group()
def notifications():
    """Test configured notification providers."""
    pass


@notifications.command(name="test")
@click.argument("provider")
@click.pass_obj
def notifications_test(api, provider):
    """Send a test notification via a configured provider (admin)."""
    res = api.request("POST", "/api/notifications/test", json_data={"provider": provider})
    if res.get("success") is False:
        click.echo(res.get("error") or "Notification test failed", err=True)
        sys.exit(1)
    click.echo(res.get("message", "Test notification sent"))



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


# --- Reports & Barcode Labels ---
@cli.group()
def reports():
    """Download offline PDF/CSV reports."""
    pass


@reports.command(name="job")
@click.argument("job_id", type=int)
@click.option("--format", "fmt", type=click.Choice(["pdf", "csv"]), default="pdf")
@click.option("--out", "out_path", required=True, help="Output file path")
@click.pass_obj
def reports_job(api, job_id, fmt, out_path):
    """Download a job report in PDF or CSV format."""
    n = api.download_binary("GET", f"/api/jobs/{job_id}/report.{fmt}", out_path)
    click.echo(f"Saved {n} bytes to {out_path}")


@reports.command(name="tape")
@click.argument("barcode")
@click.option("--format", "fmt", type=click.Choice(["pdf", "csv"]), default="pdf")
@click.option("--out", "out_path", required=True, help="Output file path")
@click.pass_obj
def reports_tape(api, barcode, fmt, out_path):
    """Download a cartridge manifest in PDF or CSV format."""
    n = api.download_binary("GET", f"/api/tapes/{barcode}/manifest.{fmt}", out_path)
    click.echo(f"Saved {n} bytes to {out_path}")


@reports.command(name="verification")
@click.argument("report_id", type=int)
@click.option("--out", "out_path", required=True, help="Output PDF file path")
@click.pass_obj
def reports_verification(api, report_id, out_path):
    """Download a verification compliance report PDF."""
    n = api.download_binary("GET", f"/api/verification/reports/{report_id}/report.pdf", out_path)
    click.echo(f"Saved {n} bytes to {out_path}")


# --- Extended Tape Operations (Barcodes & LTFS Index Rollback) ---
@tape.command(name="barcodes")
@click.option("--barcodes", "barcode_csv", default=None, help="Comma-separated LTO barcodes")
@click.option("--prefix", default=None, help="Sequential prefix (1-5 chars)")
@click.option("--start", type=int, default=1)
@click.option("--count", type=int, default=0)
@click.option("--media-suffix", help="Media suffix for a sequential range (for example, L5 or L9)")
@click.option("--layout", type=click.Choice(["avery_5160", "a4_grid", "letter_grid"]), default="avery_5160")
@click.option("--no-color", is_flag=True, default=False)
@click.option("--out", "out_path", required=True, help="Output PDF file path")
@click.pass_obj
def tapes_barcodes(api, barcode_csv, prefix, start, count, media_suffix, layout, no_color, out_path):
    """Generate printable Code 39 LTO barcode labels PDF."""
    payload = {"layout": layout, "color_coded": not no_color}
    if barcode_csv:
        payload["barcodes"] = [b.strip().upper() for b in barcode_csv.split(",") if b.strip()]
    else:
        if not media_suffix or not media_suffix.strip():
            raise click.UsageError("--media-suffix is required for sequential barcode labels.")
        payload["media_suffix"] = media_suffix
        payload["prefix"] = prefix
        payload["start"] = start
        payload["count"] = count
    n = api.download_binary("POST", "/api/tapes/barcodes/pdf", out_path, json_data=payload)
    click.echo(f"Saved {n} bytes to {out_path}")


@tape.command(name="ltfs-generations")
@click.argument("barcode")
@click.option("--drive", type=int, default=0)
@click.pass_obj
def tapes_ltfs_generations(api, barcode, drive):
    """Inspect LTFS index generations on an unmounted cartridge (admin)."""
    res = api.request("GET", f"/api/tapes/{barcode}/ltfs-generations", params={"drive": drive})
    click.echo(json.dumps(res.get("data") or res, indent=2))


@tape.command(name="ltfs-rollback")
@click.argument("barcode")
@click.option("--generation", type=int, required=True)
@click.option("--drive", type=int, default=0)
@click.option("--confirm-phrase", required=True)
@click.pass_obj
def tapes_ltfs_rollback(api, barcode, generation, drive, confirm_phrase):
    """Roll back an unmounted LTFS cartridge to a prior index generation (admin)."""
    res = api.request(
        "POST",
        f"/api/tapes/{barcode}/ltfs-rollback",
        json_data={"generation": generation, "drive": drive, "confirm": True, "confirm_phrase": confirm_phrase},
    )
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- ASC MHL Verification (attached to existing `verify` group) ---
@verify.command(name="ascmhl")
@click.argument("path")
@click.pass_obj
def verify_ascmhl_cmd(api, path):
    """Verify an ASC MHL v2 manifest directory."""
    res = api.request("POST", "/api/verification/ascmhl/verify", json_data={"path": path})
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Streaming Telemetry ---
@system.command(name="streaming")
@click.pass_obj
def system_streaming(api):
    """Show adaptive staging buffer and shoe-shining protection telemetry."""
    res = api.request("GET", "/api/system/streaming/telemetry")
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Offline Media Search & Cache (attached to existing `media` group) ---
@media.command(name="search")
@click.option("--q", default="")
@click.option("--codec", default="")
@click.option("--media-type", default="")
@click.option("--tape", default="")
@click.option("--limit", type=int, default=50)
@click.pass_obj
def media_search(api, q, codec, media_type, tape, limit):
    """Search offline indexed media assets without loading tapes."""
    params = {"limit": limit}
    if q:
        params["q"] = q
    if codec:
        params["codec"] = codec
    if media_type:
        params["media_type"] = media_type
    if tape:
        params["tape_barcode"] = tape
    res = api.request("GET", "/api/media/search", params=params)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@media.command(name="cache-prune")
@click.option("--max-bytes", type=int, default=None)
@click.pass_obj
def media_cache_prune(api, max_bytes):
    """Prune offline media thumbnail/proxy cache (admin)."""
    payload = {"max_bytes": max_bytes} if max_bytes is not None else {}
    res = api.request("POST", "/api/media/cache/prune", json_data=payload)
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Hardware LTO Encryption Keys ---
@cli.group(name="hw-keys")
def hw_keys():
    """Manage LTO hardware encryption keys (admin)."""
    pass


@hw_keys.command(name="list")
@click.pass_obj
def hw_keys_list(api):
    """List hardware LTO encryption key metadata."""
    res = api.request("GET", "/api/kms/hardware-keys")
    click.echo(json.dumps(res.get("data") or res, indent=2))


@hw_keys.command(name="generate")
@click.option("--label", default="LTO Hardware Key")
@click.pass_obj
def hw_keys_generate(api, label):
    """Generate a new 256-bit LTO hardware encryption key."""
    res = api.request("POST", "/api/kms/hardware-keys/generate", json_data={"label": label})
    click.echo(json.dumps(res.get("data") or res, indent=2))


@hw_keys.command(name="rotate")
@click.argument("key_id")
@click.pass_obj
def hw_keys_rotate(api, key_id):
    """Rotate a hardware encryption key."""
    res = api.request("POST", f"/api/kms/hardware-keys/{key_id}/rotate")
    click.echo(json.dumps(res.get("data") or res, indent=2))


@hw_keys.command(name="unlock-drive")
@click.argument("key_id")
@click.option("--drive", type=int, default=0)
@click.pass_obj
def hw_keys_unlock(api, key_id, drive):
    """Load a hardware encryption key onto a tape drive."""
    res = api.request("POST", f"/api/kms/hardware-keys/{key_id}/unlock-drive", json_data={"drive": drive})
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Verified Move Controls ---
@cli.group()
def move():
    """Inspect and control Verified Move quarantine (disabled by default)."""
    pass


@move.command(name="capabilities")
@click.option("--source-path", default="")
@click.option("--source-type", default="local")
@click.pass_obj
def move_capabilities(api, source_path, source_type):
    """Check Verified Move primitive eligibility for a source."""
    res = api.request("GET", "/api/move/capabilities", params={"source_path": source_path, "source_type": source_type})
    click.echo(json.dumps(res.get("data") or res, indent=2))


@move.command(name="list")
@click.option("--job-id", type=int, default=None)
@click.pass_obj
def move_list(api, job_id):
    """List Verified Move quarantine entries."""
    params = {"job_id": job_id} if job_id is not None else {}
    res = api.request("GET", "/api/move/quarantine", params=params)
    click.echo(json.dumps(res.get("data") or res, indent=2))


@move.command(name="rollback")
@click.argument("entry_id", type=int)
@click.pass_obj
def move_rollback(api, entry_id):
    """Restore a quarantined file without overwriting replacements (admin)."""
    res = api.request("POST", f"/api/move/quarantine/{entry_id}/rollback")
    click.echo(json.dumps(res.get("data") or res, indent=2))


@move.command(name="abort")
@click.argument("job_id", type=int)
@click.pass_obj
def move_abort(api, job_id):
    """Abort grace-period purge for a job and roll back safely (admin)."""
    res = api.request("POST", f"/api/move/quarantine/job/{job_id}/abort")
    click.echo(json.dumps(res.get("data") or res, indent=2))


@move.command(name="pause")
@click.pass_obj
def move_pause(api):
    """Pause Verified Move grace-period purging (admin)."""
    res = api.request("POST", "/api/move/pause")
    click.echo(json.dumps(res.get("data") or res, indent=2))


@move.command(name="resume")
@click.pass_obj
def move_resume(api):
    """Resume Verified Move grace-period purging (admin)."""
    res = api.request("POST", "/api/move/resume")
    click.echo(json.dumps(res.get("data") or res, indent=2))


@move.command(name="purge-due")
@click.pass_obj
def move_purge_due(api):
    """Purge expired grace-period entries (admin)."""
    res = api.request("POST", "/api/move/quarantine/purge-due")
    click.echo(json.dumps(res.get("data") or res, indent=2))


# --- Retry Partial Duplication Copy ---
@job.command(name="retry-copy")
@click.argument("job_id", type=int)
@click.option("--target-tape", default=None)
@click.option("--drive", type=int, default=0)
@click.pass_obj
def jobs_retry_copy(api, job_id, target_tape, drive):
    """Retry a failed secondary copy from a partial dual-drive duplication."""
    payload = {"drive": drive}
    if target_tape:
        payload["target_tape"] = target_tape
    res = api.request("POST", f"/api/jobs/{job_id}/retry-copy", json_data=payload)
    click.echo(json.dumps(res.get("data") or res, indent=2))


if __name__ == "__main__":
    cli()
