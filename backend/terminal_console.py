"""FossilSafe terminal console. Uses the appliance API with the signed-in user's permissions."""
import json
import os
import re
import select
import sys
import time
import secrets
import urllib.parse
from pathlib import Path

import click
from backend.utils.validation import is_cleaning_media, is_cleaning_barcode
from rich import box
from rich.cells import cell_len
from rich.console import Console, Group
from rich.layout import Layout
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

MINT = "bold #52ed91"
DIM = "#9caeb7"
SELECT = "black on bright_green"
LOGO = """\
                          ++++++++
                      ++++++++++++++++
                   ++++++++++++++++++++++
                 +++++++++++++++++++++++++++
               +++++++++++++++++++++++++++++++
             +++++++++++++++++++        +++++++
            ++++++++++++++++++    +++++    ++++++
           +++++++++           +++++++++++    ++++
          +++++++    +++++++++++++      +++ ++  +++
         ++++++   ++++++++++++++   ++++  +++ ++  +++
        ++++++  +++++++++++++++  ++++++++  ++ ++  +++
       +++++   ++++   ++++++++  ++++++++++ ++ +++  +++
      +++++  +++++    ++++++++ ++ ++++++ ++ ++++++ +++
     +++++  ++++++   +++++++++ ++ ++  ++  + ++++++  +++
     +++++ +++ ++++++++++++++  ++ + ++ +++++ ++++++ ++++
    +++++  +++ ++++++++++++++  ++++++++ ++++ ++++++ ++++
    ++++  +++  ++++++++++++++  ++++ ++++++++ ++++++  ++++
   +++++  ++++++++++++++++++++ +++++ + ++++  ++++++  ++++
   +++++ +++++++++++++++++++++ ++++++++++++ +++++++++ ++++
  ++++++ +++++++++++++++++++++  ++++  ++++  +++++++++ ++++
  ++++++ ++++++++++++++++++++++  +++   +++ ++++++++++ +++++
  ++++++ +++++++++++++++++++++++  ++++++  ++++        +++++
 +++++++ ++          +++++++++++++       ++++  ++++  ++++++
 +++++++ +  ++++++ +     ++++++++++++++++++    +++   +++++++
 +++++++  +++  +++ +++ ++    +++++++++++   +   +++    ++++++
 ++++++++  ++  +++ +++ ++++++              +  ++++    ++++++
++++++++++ ++   ++  ++  ++ +++ ++     +++ ++++++++  ++++++++
++++++++++  +    +   +  ++  ++  +  +++++  ++++++++   +++++++
+++++++++++                        +++++  +++++++++   ++++++
++++++++++++++ ++      +   +   ++++++++  ++++++++++ +++++++++
+++++++++++++++++++++  +++++++           ++++++++++ +++++++++
++++++++++++++++++++++ ++++++   ++++++  +++++++++++  ++++++++
++++++++++++++++++++++ ++     ++++++++  +++++++++++  +++++++
 +++++++++++++++++++++ +  +++++++++++  ++++++        +++++++
 +++++++++++++++++++++   +++++++++++  +++++        +++++++++
 ++++++++++++++++++++   +++++++++++  +++++  ++++ + +++++++++
 ++++++++++++++++++++  +++++++++++  ++++++ +++++   +++++++++
 ++++++++++++++++++    ++++++ ++   ++++++          ++++++++
  ++++++++++++++++++   +++++ +   +++++++   +++++ ++++++++++
  ++++++++++++++   +   ++    ++ +++++++   ++++++ ++++++++++
   +++++++++++++ +       ++    +++++++   +++++++  ++++++++
   ++++++++++++  + ++ ++ ++  ++++++++  + ++++++    +++++++
   ++++++++++++  + ++ ++    +++++++             +++++++++
    +++++++++++ +        +++++++++      +    ++ +++++++++
     ++++++++++ ++++++++++++++++   ++  ++++++++  +++++++
     +++++++++++ +++++++++++++    +++ +++++++++   ++++++
      ++++++++++  ++++++++++    ++    ++++++++ ++++++++
       ++++++++++    ++++      +++ +          ++++++++
        ++++++++++++        +      + +     ++  ++++++
         ++++++++++++++ ++ +++++++  +++++++++  +++++
          ++++++++++++     +++++    ++++++++  +++++
           ++++++++++                ++++    +++++
            +++++++++++  +++              +++++++
             +++++++++++++++++++  ++++++++  ++++
               +++++++++  ++++    +++++   ++++
                ++++++++++    +++++     ++++
                  ++++++++++++++++ +++++++
                     ++++++++++++++++++
                        ++++++++++++"""
SECRET = re.compile(r"password|secret|token|api.?key|credential|private|passphrase|authorization|cookie|community|webhook_url|provisioning_uri|^url$", re.I)


def clean(value):
    return "".join(c if c.isprintable() else " " for c in str(value))


def safe(value):
    if isinstance(value, dict):
        return {k: ("••••" if SECRET.search(k) else safe(v)) for k, v in value.items()}
    if isinstance(value, list):
        return [safe(v) for v in value]
    return value


class Back(Exception):
    pass


def key(timeout=None, editing=False):
    """Read one navigation event. Always restore the terminal before a form."""
    import termios
    import tty
    fd = sys.stdin.fileno()
    flags = termios.tcgetattr(fd)
    try:
        tty.setcbreak(fd, termios.TCSANOW)
        if not select.select([fd], [], [], timeout)[0]:
            return "tick"
        c = os.read(fd, 1)
        if not c or c == b"\x04":
            raise KeyboardInterrupt
        if c == b"\x1b":
            for _ in range(4):
                if not select.select([fd], [], [], .045)[0]:
                    break
                c += os.read(fd, 1)
                if c[-1:] in b"ABCDP~":
                    break
            if c in (b"\x1bOP", b"\x1b[11~", b"\x1b[[A"):
                return "help" if editing else "?"
            if editing and c in (b"\x1b[C", b"\x1b[D", b"\x1b[3~"):
                return {b"\x1b[C":"right", b"\x1b[D":"left", b"\x1b[3~":"delete"}[c]
            return {b"\x1b[A": "up", b"\x1b[B": "down", b"\x1b[C": "enter",
                    b"\x1b[D": "back", b"\x1b[5~": "pgup", b"\x1b[6~": "pgdn"}.get(c, "back")
        if editing:
            if c in (b"\x7f", b"\x08"):
                return "erase"
            if c in (b"\r", b"\n"):
                return "enter"
            if c[0] >= 192:
                for _ in range(1 if c[0] < 224 else 2 if c[0] < 240 else 3):
                    if select.select([fd], [], [], .08)[0]:
                        c += os.read(fd, 1)
            return c.decode(errors="ignore")
        return {b"\r": "enter", b"\n": "enter", b"\x7f": "back"}.get(c, c.decode(errors="ignore").lower())
    finally:
        termios.tcsetattr(fd, termios.TCSANOW, flags)


def logo(width, height):
    """Fit the supplied plus-sign artwork, preserving fine strokes through shading."""
    source = LOGO.splitlines()
    w, h = max(map(len, source)), len(source)
    if width >= w and height >= h:
        return Text(LOGO, MINT)
    # Terminal cells are roughly twice as high as they are wide.
    cols = min(w, width, height * 2)
    rows = min(height, max(1, (cols + 1) // 2))
    art = Text()
    for y in range(rows):
        band = source[round(y*h/rows):round((y+1)*h/rows)]
        for x in range(cols):
            left, right = round(x*w/cols), round((x+1)*w/cols)
            ink = sum(line[left:right].count("+") for line in band)
            density = ink / (len(band) * (right-left))
            shade = MINT if density >= .8 else "#29b561" if density >= .55 else "#17643b"
            art.append("+" if density >= .28 else " ", shade)
        if y+1 < rows:
            art.append("\n")
    return art


def splash(api):
    c = Console()
    art = Table.grid(padding=(0, 3))
    art.add_column()
    art.add_column(vertical="middle")
    if c.width >= 56 and c.height >= 15:
        art.add_row(logo(c.width-35, c.height-10), Text.assemble(("F O S S I L S A F E\n", MINT),
                    ("Tape operations console\n\n", "bold white"), ("Sign in to continue", DIM)))
    else:
        art.add_row(Text("FOSSILSAFE", MINT), Text("Tape console"))
    c.print(Panel(art, box=box.ROUNDED, border_style="green", padding=(0, 1)))


def ask(label, default=None, secret=False):
    while True:
        value = click.prompt(label, default=default, show_default=default not in ("", None),
                             type=str, hide_input=secret).strip()
        if value == ":back":
            raise Back
        if value or default is not None:
            return value


def check(response):
    if isinstance(response, list):
        return response
    if not isinstance(response, dict) or response.get("success") is False:
        reason = response.get("error") or response.get("message") if isinstance(response, dict) else None
        raise ValueError(clean(reason or "Request rejected"))
    return response.get("data", response)


# User-facing navigation. More operations come from the installed API definition.
GROUPS = {
    "Jobs": "jobs spanning move",
    "Tapes": "tapes tape library drive drive-only",
    "Restore": "restore files search verification backup-sets media",
    "Schedules": "schedules maintenance autopilot locks retention",
    "Sources": "sources uploads nfs ssh rclone external-media",
    "Recovery": "recovery catalog",
    "Diagnostics": "diagnostics logs system database healthz status banner stats",
    "Security": "audit kms auth",
    "Settings": "settings setup notifications webhooks config preferences",
}
SHORTCUTS = {
    "Jobs": ["New backup", "Archive files", "Health check"],
    "Restore": ["Find and restore files"],
    "Tapes": ["Clear drive block"],
    "Schedules": ["New schedule"],
    "Sources": ["Add source", "Upload file"],
    "Recovery": ["Scan and rebuild catalog"],
}
CUSTOM = {"POST /jobs", "POST /restore", "POST /restore/start", "POST /sources", "POST /schedules",
          "POST /recovery/rebuild", "POST /recovery/import", "POST /uploads/session",
          "POST /uploads/chunk/{session_id}", "POST /uploads/finalize/{session_id}",
          "GET /media/assets/{asset_id}/thumbnail", "GET /media/assets/{asset_id}/proxy",
          "GET /jobs/{job_id}/report.pdf", "GET /jobs/{job_id}/report.csv",
          "GET /tapes/{barcode}/manifest.pdf", "GET /tapes/{barcode}/manifest.csv",
          "GET /verification/reports/{report_id}/report.pdf", "POST /tapes/barcodes/pdf"}
EXCLUDE = {"auth/login", "auth/logout", "auth/me", "auth/setup", "auth/setup-status",
           "auth/sso/login", "auth/sso/callback", "auth/2fa/verify", "frontend/log", "csrf-token"}
PRIORITY = {
    "Schedules": "GET /schedules|PATCH /schedules/{schedule_id}|POST /schedules/{schedule_id}/toggle|DELETE /schedules/{schedule_id}",
    "Jobs": "GET /jobs|GET /jobs/{job_id}|POST /jobs/{job_id}/pause|POST /jobs/{job_id}/resume|POST /jobs/{job_id}/cancel",
    "Tapes": "GET /tapes|POST /library/scan|POST /library/load/{barcode}|POST /library/unload|GET /library/reconcile|GET /drive/health",
    "Restore": "GET /restore/jobs|POST /restore/verify-tape|POST /verification/start|GET /verification/reports",
    "Sources": "GET /sources|POST /sources/test|POST /sources/browse",
    "Security": "GET /audit|GET /audit/verify|GET /audit/verification-history|GET /kms/status|POST /kms/rotate",
    "Settings": "GET /settings|POST /settings|GET /notifications/settings",
    "Diagnostics": "GET /healthz|GET /status|GET /system/libraries|POST /diagnostics/run|GET /diagnostics/reports|POST /diagnostics/bundle",
}
LABELS = {
    "GET /tapes/{barcode}": "Cartridge details",
    "GET /backup-sets/{backup_set_id}": "Backup set details",
    "POST /jobs/{job_id}/pause": "Pause a job",
    "POST /jobs/{job_id}/resume": "Resume interrupted job",
    "POST /jobs/{job_id}/cancel": "Cancel a job",
    "POST /jobs/dryrun": "Estimate space and duration",
    "GET /restore/jobs/{restore_id}": "Restore details",
    "GET /verification/reports/{report_id}": "Verification report details",
    "GET /diagnostics/reports/{report_id}": "Diagnostic report details",
    "GET /preferences/{key}": "Look up preference",
    "GET /backup-sets/{backup_set_id}/graph": "Snapshot dependencies",
    "POST /auth/users": "Create user",
    "POST /webhooks": "Add event webhook",
    "POST /library/scan": "Scan library",
    "POST /setup/tape-init": "Initialize all eligible media",
    "GET /backup-sets": "Backup sets",
    "POST /tapes/{barcode}/wipe": "Erase cartridge",
    "POST /tapes/{barcode}/format": "Format cartridge",
    "POST /tapes/{barcode}/alias": "Name cartridge",
    "POST /tapes/{barcode}/lock": "Set retention lock",
    "POST /tapes/reclaim/start": "Consolidate tapes",
    "POST /auth/sso/config": "Configure SSO",
    "POST /kms/config": "Configure key provider",
    "GET /kms/status": "Key provider status",
    "POST /notifications/settings": "Edit notifications",
    "POST /notifications/test": "Send test notification",
    "POST /restore/{restore_id}/confirm-tape": "Confirm restore cartridge",
    "GET /logs": "System logs",
    "GET /tapes": "Tape inventory", "GET /jobs": "Job history", "GET /jobs/{job_id}": "Job details",
    "GET /audit": "Audit log", "GET /audit/verify": "Verify audit chain",
    "GET /library/reconcile": "Inspect inventory and drive blocks", "POST /library/reconcile": "Correct inventory",
    "POST /library/load/{barcode}": "Load cartridge", "POST /library/unload": "Unload drive",
    "POST /diagnostics/run": "Start full appliance self-test", "POST /diagnostics/bundle": "Create support bundle",
    "GET /healthz": "Service health", "GET /status": "System status", "GET /system/libraries": "Libraries",
    "GET /settings": "Appliance settings", "POST /settings": "Change a setting",
    "POST /verification/start": "Verify tapes against database", "POST /restore/verify-tape": "Verify standalone tape",
    "POST /auth/2fa/setup": "Start authenticator enrollment", "POST /kms/rotate": "Rotate master key",
    "GET /sources": "Saved sources", "GET /restore/jobs": "Restore history", "GET /schedules": "Recurring schedules",
}
ROLES = {"public": 0, "authenticated": 1, "viewer": 1, "readonly": 1, "operator": 2, "admin": 3}


def title(route):
    if route in LABELS:
        return LABELS[route]
    method, path = route.split()
    words = re.sub(r"/\{[^}]+\}", "", path).strip("/").replace("-", " ").replace("/", " · ")
    words = words.replace("_", " ")
    for code in ("ssh", "nfs", "kms", "sso", "2fa"):
        words = words.replace(code, code.upper())
    verb = {"GET": "View ", "PUT": "Update ", "PATCH": "Edit ", "DELETE": "Delete ", "POST": ""}[method]
    return (verb + words)[:1].upper() + (verb + words)[1:]


def operations(spec, group, role):
    priority = PRIORITY.get(group, "").split("|")
    result = {}
    for path, methods in spec["paths"].items():
        name = path.removeprefix("/api/")
        if name.split("/")[0] not in GROUPS[group].split() or name in EXCLUDE:
            continue
        for verb, op in methods.items():
            route = verb.upper() + " /" + name
            if route in CUSTOM or op.get("x-interface-tier") == "internal":
                continue
            if ROLES.get(role, 0) >= ROLES.get(op.get("x-required-role"), 3):
                result[route] = op
    return sorted(result.items(), key=lambda pair: priority.index(pair[0]) if pair[0] in priority else 100)


SECTIONS = {
    "Jobs": ("Backup & archive", "Start a backup, inspect progress, pause or cancel work."),
    "Tapes": ("Drives & media", "Check slots, load cartridges and manage drives. Formatting and wiping erase data."),
    "Restore": ("Files & checks", "Find file versions, simulate a restore or verify cartridges."),
    "Schedules": ("Recurring work", "Schedule SMB jobs in UTC, review automation and plan maintenance."),
    "Sources": ("Shares & uploads", "Connect storage, test a share or stage a file on the appliance."),
    "Recovery": ("Rebuild catalogs", "Recover the catalog from signed tapes or an external backup."),
    "Diagnostics": ("Health & logs", "Inspect health, review logs and run hardware diagnostics."),
    "Security": ("Access & audit", "Manage access, inspect audit history and review encryption keys."),
    "Settings": ("Configuration", "Configure the appliance, alerts, event webhooks and preferences."),
    "Live dashboard": ("Monitor only", "Watch health, active jobs and drives. Press Esc to return."),
    "Help": ("Keyboard guide", "Review keyboard shortcuts, safe operation and sign-in controls."),
    "Sign out": ("Leave console", "End this console session. Submitted jobs continue running."),
}
TIPS = {
    "New backup": "Choose a source and destination tapes. Preflight runs before you confirm the write.",
    "Archive files": "Verify the archive and keep the original files. Review any retention warnings.",
    "Health check": "Check an earlier backup by job ID.",
    "Find and restore files": "Choose file versions with Space. Simulation reads the tapes without writing restored files.",
    "Clear drive block": "Recheck a blocked drive after confirming the hardware is idle and the cartridge matches.",
    "New schedule": "Pick a saved SMB source and enter six cron fields in UTC, starting with seconds.",
    "Add source": "Save a connection for future jobs. Use local, SMB or NFS for backup execution.",
    "Upload file": "Copy a local file into appliance staging. This step does not write to tape.",
    "Scan and rebuild catalog": "Select all volumes and dependencies. Check the trusted key and scan results before import.",
    "Simulate and verify": "Read, decode and verify files without writing to the destination.",
    "Write restored files": "Write selected files to a directory on the appliance. Overwriting is off by default.",
    "full": "Copy every file in the selected source.",
    "incremental": "Copy changes since the last snapshot. Keep earlier dependency tapes for restore.",
    "software": "Encrypt with a passphrase. Keep it separately for recovery.",
    "hardware": "Use drive encryption. Requires compatible hardware and key management.",
    "GET /tapes": "Browse cartridges by barcode, slot and status. Select a row to inspect the details.",
    "GET /jobs": "Review recent jobs, including completed runs and warnings.",
    "GET /audit/verify": "Check the audit chain. The server records the check and may send an alarm.",
    "POST /kms/rotate": "Rotate the local master key. Check your key backup and recovery plan first.",
    "POST /tapes/{barcode}/wipe": "Erases data on the selected cartridge. Verify the barcode and independent copies first.",
    "POST /setup/tape-init": "Initialize all eligible media in the library. Review the inventory before proceeding.",
}


def action_tip(route, op):
    summary = op.get("summary", "")
    if "/api/" in summary or not summary:
        summary = title(route)
    tip = TIPS.get(route, summary)
    details = op.get("description", "")
    if details.startswith("Executes ") or details == tip:
        details = ""
    if op.get("x-destructive"):
        tip = "Destructive action. " + tip
    return "\n\n".join(filter(None, (tip, details, "Required access  ·  " + op.get("x-required-role", "admin"))))


def controls(width, home=False):
    if width < 68:
        return "↑↓ Move  ↵ Open  ? Help  Q Exit" if home else "↑↓ Move  ↵ Open  ? Help  Esc Back"
    return "↑↓ Move   Enter Open   / Find   ? Details   " + ("1–9 Jump" if home else "Esc Back") + "   Q Sign out"


FIELD_HELP = {
    "Local file to stage": "Path on the machine running fsafe-cli, e.g. /home/fsafe/report.pdf. Stages a copy without writing to tape.",
    "Find": "Search the current list by part of a name, ID or barcode.",
    "Job name": "Use a recognizable name to find this job in history and during recovery.",
    "Absolute path on appliance": "Directory on the appliance, e.g. /srv/backups. Choose a saved source for network shares.",
    "Absolute destination on appliance": "Choose a writable directory on the appliance. Use an empty directory to avoid conflicts.",
    "Name or path (blank for all)": "Search the catalog for a filename or part of its path. Leave blank to browse all files.",
    "Display name": "Name shown when choosing a saved source.",
    "Source path": "Path to the directory or share for this source.",
    "Type ALL TAPES to proceed": "This initializes all eligible cartridges in the library. Esc cancels.",
    "Type CONFIRM to continue": "Permanent changes to media, data or access are possible. Check the reviewed target first.",
    "Confirm archive policy and retain the original?": "Verification is requested. Automatic source deletion is disabled.",
    "Replace existing files?": "Yes allows the restore to overwrite matching destination files.",
    "Passphrase (keep separately)": "Keep a secure copy separately. You will need this passphrase during recovery.",
    "Local JSON file": "Select a complete exported configuration on this machine. The server validates the file.",
    "Save to a new local file": "Use an unused path on the machine running fsafe-cli.",
    "Barcode": "Enter the complete cartridge label, including the media suffix.",
    "UTC cron • second minute hour day month weekday": "Six fields in UTC. The default runs daily at 02:00 UTC.",
}


class ConsoleApp:
    def __init__(self, api, tui, identity, spec):
        self.api, self.tui, self.spec = api, tui, spec
        self.role = identity["role"]
        self.who = clean(identity["username"]) + "  /  " + self.role.upper()
        self._heading = "Overview"
        self._last_frame = ()
        self.review_target = ""
        self.interactive = False
        self.operation, self.context = "Overview", ""
        self.c = Console(highlight=False, markup=False)

    def frame(self, body, tip, keys):
        """Render off-screen, then overwrite only changed rows in one flush."""
        if not self.c.is_terminal:
            self._draw(body, tip, keys)
            return
        width, height = self.c.size
        with self.c.capture() as capture:
            self._draw(body, tip, keys)
        lines = capture.get().split("\n")[:height]
        lines.extend([""] * (height - len(lines)))
        previous = self._last_frame
        updates = []
        for i, line in enumerate(lines):
            if previous and previous[0] == (width, height) and line == previous[1][i]:
                continue
            # Pad shorter rows to remove stale characters without clearing the display.
            visible = re.sub(r"\x1b\[[0-9;]*m", "", line)
            padding = " " * max(0, width - cell_len(visible))
            updates.append(f"\x1b[{i+1};1H{line}{padding}")
        if updates:
            self.c.file.write("".join(updates))
            self.c.file.flush()
        self._last_frame = ((width, height), lines)

    def _draw(self, body, tip, keys):
        self._header(self._heading)
        height = max(1, self.c.height - 6)
        self.c.print(Layout(body, size=height), height=height)
        self.c.rule(style="green")
        self.c.print(Text.assemble(("  ?  ", MINT), (clean(tip), "white")), no_wrap=True, overflow="ellipsis")
        bar = Text("  " if self.c.width >= 72 else "", "bold white on blue", no_wrap=True)
        bar.append(keys)
        bar.pad_right(max(0, self.c.width - bar.cell_len))
        self.c.print(bar, overflow="ellipsis")

    def ask(self, label, default=None, secret=False, hint="", numeric=None, confirm=False):
        if not self.interactive:
            return ask(label, default, secret) if secret else ask(label, default)
        import termios
        import tty
        fd = sys.stdin.fileno()
        flags = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd, termios.TCSANOW)
            return self.edit(label, default, secret, hint, numeric, confirm)
        finally:
            termios.tcsetattr(fd, termios.TCSANOW, flags)

    def confirm(self, label, default=False):
        if not self.interactive:
            return click.confirm(label, default=default)
        return self.ask(label, "yes" if default else "no", confirm=True) == "yes"

    def number(self, name, minimum=0, default=None):
        return int(self.ask(name, default, hint=f"Enter a whole number starting at {minimum}.", numeric=minimum))

    def edit(self, label, default=None, secret=False, hint="", numeric=None, confirm=False):
        tip = hint or FIELD_HELP.get(label) or (
            "Input is hidden. Preserve the exact spelling and spaces." if secret else
            "Choose Yes or No. Press Enter to accept the highlighted option." if confirm else
            "Enter a local path to a readable JSON file." if "JSON file" in label else
            "Separate multiple values with commas." if "comma separated" in label else
            "Leave blank to skip this field." if default == "" else
            "Enter the requested value to continue.")
        value, cursor, error = "", 0, ""
        choice = default
        while True:
            self.head(self.operation)
            width, height = self.c.size
            if confirm:
                field = Text.assemble(*[(f"  {v.upper()}  ", SELECT if choice == v else DIM) for v in ("no", "yes")])
                keys = "← → Select   Y/N Choose   Enter Accept   Esc Cancel   F1 Help"
            else:
                visible = "•" * len(value) if secret else value
                left, right = visible[:cursor], visible[cursor:]
                left = left[-max(1, width-12):]
                while Text(left).cell_len > width-10 and left:
                    left = left[1:]
                field = Text.assemble(("› ", MINT), left, (right[:1] or " ", "reverse"), right[1:])
                field.no_wrap = True
                field.overflow = "ellipsis"
                keys = "Enter Continue   Esc Cancel   F1 Help"
                if width >= 76:
                    keys += "   ← → Edit   Ctrl+U Clear"
            if width < 64 and confirm:
                keys = "Y/N Select  Enter Accept  Esc Back  F1 Help"
            note = "Hidden" if secret else "Required" if default is None else "Optional" if default == "" else f"Default  {default}"
            content = [Text(clean(label), "bold bright_white"), Text(clean(tip), "cyan"), Text(""), field]
            if error:
                content.append(Text(error, "bold yellow"))
            if self.review_target:
                content.extend([Text(""), Text(self.review_target, "bold yellow")])
            if height >= 22 and self.context:
                content.extend([Text(""), Text(clean(self.context.splitlines()[0]), DIM)])
            pane = Panel(Group(*content), title="Confirmation" if confirm else "Input", subtitle=note,
                         title_align="left", border_style="green", box=box.ROUNDED,
                         padding=(1 if height >= 22 else 0, 2))
            if width >= 100 and height >= 24:
                from rich.align import Align
                pane.width = min(96, width-6)
                pane = Align.center(pane, vertical="middle", height=height-6)
            self.frame(pane, error or ("Esc discards this operation. Ctrl+C signs out." if not secret else
                                       "Input masked. F1 opens help without revealing this value."), keys)
            event = key(editing=True)
            if event == "help" or (event == "?" and confirm):
                self.view("Help  /  " + label, tip + "\n\n" + self.context +
                          "\n\nEsc cancels the operation. Ctrl+C signs out. Enter closes this guide and keeps your input.")
                continue
            if event == "back":
                raise Back
            if confirm:
                if event == "enter":
                    return choice
                if event in ("left", "right", "up", "down", "\t"):
                    choice = "no" if choice == "yes" else "yes"
                elif event.lower() in ("y", "n"):
                    choice = "yes" if event.lower() == "y" else "no"
                continue
            error = ""
            if event == "enter":
                result = value if secret else value.strip()
                if result == ":back":
                    raise Back
                if not result and default is None:
                    error = "A value is required."
                    continue
                result = result or str(default)
                if numeric is not None and (not result.isdecimal() or int(result) < numeric):
                    error = tip
                    continue
                return result
            if event == "left":
                cursor = max(0, cursor-1)
            elif event == "right":
                cursor = min(len(value), cursor+1)
            elif event == "erase" and cursor:
                value = value[:cursor-1] + value[cursor:]
                cursor -= 1
            elif event == "delete":
                value = value[:cursor] + value[cursor+1:]
            elif event == "\x15":
                value, cursor = "", 0
            elif len(event) == 1 and event.isprintable():
                value = value[:cursor] + event + value[cursor:]
                cursor += 1

    def call(self, method, path, body=None, params=None):
        response = self.api.request(method, "/api/" + path.lstrip("/"), params=params, json_data=body)
        data = check(response)
        if isinstance(data, dict) and data.get("success") is False:
            raise ValueError(clean(data.get("error") or "Operation failed"))
        return data

    def head(self, name):
        self._heading = name

    def _header(self, name):
        bar = Table.grid(expand=True)
        bar.add_column()
        bar.add_column(justify="right")
        brand = "  FOSSILSAFE   /   " if self.c.width >= 72 else "  FS / "
        user = self.who if self.c.width >= 72 else self.role.upper()
        bar.add_row(Text(brand + name, MINT, no_wrap=True), Text(user + "  ", DIM, no_wrap=True))
        self.c.print(bar)
        self.c.rule(style="green")

    def choose(self, name, labels, hints=None, multi=False, home=False, start=0, badges=None):
        if not labels:
            raise ValueError("No matching records.")
        i, selected = start, []
        last_refresh = 0
        panels = None
        while True:
            self.head(name)
            width, height = self.c.size
            wide = home and width >= 77 and height >= 21
            annotated = home and (width >= 110 or not wide and width >= 48)
            size = max(2, height - 8)
            first = (i // size) * size
            rows = Table.grid(expand=True)
            rows.add_column(no_wrap=True, overflow="ellipsis")
            for n in range(first, min(first + size, len(labels))):
                mark = ("[x] " if n in selected else "[ ] ") if multi else ""
                label = f" {'›' if n == i else ' '} {n+1:2}  {mark}{clean(labels[n])} "
                note = SECTIONS[labels[n]][0] if annotated else badges[n] if badges and width >= 54 else ""
                row = Text(label, SELECT if n == i else "white", no_wrap=True, overflow="ellipsis")
                if note:
                    row.append(" " * max(1, (23 if home else 36) - len(label)) + note + " ",
                               SELECT if n == i else DIM)
                rows.add_row(row)
            nav = Panel(rows, title="Navigation" if home else f"{i+1} / {len(labels)}",
                        border_style="green", title_align="left", box=box.ROUNDED, padding=(0, 0))
            hint = SECTIONS[labels[i]][1] if home else hints[i] if hints else TIPS.get(labels[i])
            if not hint:
                hint = ("Mark items in order. Enter uses the highlighted row if none are marked." if multi
                        else f"{name}  ·  Enter selects {clean(labels[i])}. Esc returns to the previous menu.")
            body = nav
            if wide:
                if time.monotonic() - last_refresh > 5 or panels is None:
                    panels = (self.tui.render_system_health(), self.tui.render_hardware_summary(),
                              self.tui.render_active_jobs())
                    if height >= 29 and width >= 100:
                        panels += (self.tui.render_recent(min(10, height - 19)),)
                    last_refresh = time.monotonic()
                grid = Table.grid(expand=True, padding=(0, 1))
                grid.add_column(width=44 if annotated else 26)
                grid.add_column(ratio=1)
                top = Table.grid(expand=True)
                top.add_column(ratio=1)
                top.add_column(ratio=1)
                top.add_row(*panels[:2])
                grid.add_row(nav, Group(top, *panels[2:]))
                body = grid
                if height >= 36:
                    group = labels[i]
                    shortcuts = [title(k) if op else k for k, op, _ in self.actions(group)[:5]] if group in GROUPS else []
                    preview = Group(Text(hint, "white"), Text("  ·  ".join(shortcuts), "cyan"))
                    body = Group(grid, Panel(preview, title=Text(group, MINT), title_align="left",
                                             border_style="green", box=box.ROUNDED))
            elif width >= 92:
                grid = Table.grid(expand=True, padding=(0, 1))
                grid.add_column(ratio=3)
                grid.add_column(ratio=2)
                detail = Group(Text(clean(labels[i]), MINT), Text(""), Text(hint, "white"),
                               Text(""), Text("Enter opens this choice. Esc goes back.", DIM))
                grid.add_row(nav, Panel(detail, title="Selection", title_align="left",
                                        border_style="green", box=box.ROUNDED))
                body = grid
            tip = hint.splitlines()[0]
            if multi:
                tip = f"Space select  ·  {len(selected)} selected  ·  " + tip
            self.frame(body, tip, controls(width, home))
            c = key(5 if wide else None)
            if c == "q":
                raise KeyboardInterrupt
            if c == "?":
                details = ("↑ ↓ or J K   Move the highlight\nEnter or →   Open selection\n"
                           "1–9   Jump to a numbered item\n/   Find a label\nPgUp / PgDn   Move one page\n"
                           "Space   Mark multiple files or tapes where available\n"
                           "Esc or ←   Back one menu\n:back   Cancel a text prompt\nQ   Sign out")
                self.view("Help  /  " + clean(labels[i]), hint + "\n\n" + details)
                continue
            if c == "back":
                raise Back
            if c in ("down", "j", "up", "k"):
                i = (i + (1 if c in ("down", "j") else -1)) % len(labels)
            elif c in ("pgup", "pgdn"):
                i = min(len(labels)-1, max(0, i + (size if c == "pgdn" else -size)))
            elif c == "/":
                try:
                    query = self.ask("Find", "").casefold()
                except Back:
                    continue
                i = next((p for p in list(range(i+1, len(labels))) + list(range(i+1))
                          if query in labels[p].casefold()), i)
            elif c == " " and multi:
                selected.remove(i) if i in selected else selected.append(i)
            elif c == "enter":
                return (selected or [i]) if multi else i
            elif c.isdigit() and 0 < int(c) <= len(labels):
                i = int(c)-1

    def pick(self, name, labels):
        return labels[self.choose(name, labels)]

    def view(self, name, value, reveal=False, review=False):
        data = value if reveal else safe(value)
        if not review and isinstance(data, dict):
            lists = [(k, v) for k, v in data.items() if isinstance(v, list) and v and isinstance(v[0], dict)]
            if len(lists) == 1 and set(data) <= {lists[0][0], "count", "total", "offset", "limit", "has_more", "counts"}:
                data = lists[0][1]
        if not review and isinstance(data, list) and data and all(isinstance(d, dict) for d in data):
            keys = ("id", "name", "barcode", "slot", "job_type", "status", "progress", "file_path", "action", "message", "created_at")
            labels = ["  ·  ".join(str(d[k]) for k in keys if d.get(k) is not None)
                      or "  ·  ".join(str(v) for v in list(d.values())[:3]) for d in data]
            i = 0
            while True:
                try:
                    i = self.choose(name, labels, start=i)
                except Back:
                    return
                self.view(name, data[i], reveal)
        raw = data if isinstance(data, str) else json.dumps(data, indent=2, ensure_ascii=False)
        lines = Text("\n".join(clean(line) for line in raw.splitlines())).wrap(self.c, max(12, self.c.width-4))
        pos = 0
        while True:
            self.head(name)
            size = max(1, self.c.height-8)
            pane = Panel(Group(*lines[pos:pos+size]), title=f"{pos+1} / {max(1,len(lines))}", title_align="left",
                         border_style="yellow" if review else "green", box=box.ROUNDED)
            keys = "↑↓ Scroll  Enter Return  Esc Back  Q Exit"
            tip = "PgUp / PgDn moves a page. Enter or Esc returns to your previous screen."
            if review:
                keys = "↑↓ Scroll  Enter Continue  Esc Cancel  Q Exit"
                tip = "Check all targets and options. A separate confirmation follows."
            self.frame(pane, tip, keys)
            c = key()
            if c == "back" and review:
                raise Back
            if c in ("enter", "back"):
                return
            if c == "?" and not name.startswith("Help  /  "):
                self.view("Help  /  " + name, tip + "\n\n" + self.context)
            if c == "q":
                raise KeyboardInterrupt
            pos = max(0, min(max(0, len(lines)-size), pos+{"down":1,"up":-1,"pgdn":size,"pgup":-size}.get(c,0)))

    def review(self, title, payload, dangerous=False):
        if self.interactive:
            self.view("Review  /  " + title, payload, review=True)
        target = next((payload.get(k) for k in ("target", "filename", "name", "tapes", "files") if payload.get(k)), "") if isinstance(payload, dict) else ""
        self.review_target = clean(f"{title}  ·  {target}" if target else title)
        try:
            if dangerous:
                if self.ask("Type CONFIRM to continue", "") != "CONFIRM":
                    raise Back
            elif not self.confirm("Proceed", default=False):
                raise Back
        finally:
            self.review_target = ""

    def tapes(self, name="Select tapes", multi=True):
        records = [row for row in self.call("GET", "tapes")["tapes"]
                   if row.get("barcode") and not row.get("is_placeholder") and not is_cleaning_media(row)]
        labels = [f"{r['barcode']}   ·   Slot {r.get('slot', '–')}   ·   {r.get('status', '')}" for r in records]
        if not labels:
            raise ValueError("No eligible data cartridges found. Cleaning media are excluded. Check the inventory under Tapes.")
        indices = self.choose(name, labels, multi=multi)
        return [records[i]["barcode"] for i in indices] if multi else records[indices]["barcode"]

    def source(self, schedule=False):
        if not schedule:
            mode = self.pick("Source", ["Saved source", "Appliance path", "Upload local file"])
            if mode == "Appliance path":
                path = self.ask("Absolute path on appliance")
                if not path.startswith("/") or path.startswith("//"):
                    raise ValueError("Use an absolute local path. For network shares select a saved source.")
                return {"source_path": path}
            if mode == "Upload local file":
                return {"source_path": "//browser/" + self.upload()["staging_root"]}
        kinds = ["smb"] if schedule else ["smb", "local", "nfs"]
        rows = [s for s in self.call("GET", "sources")["sources"] if s.get("type") in kinds]
        if not rows:
            raise ValueError("Add a compatible saved source in Sources first." + (" Schedules require SMB." if schedule else ""))
        i = self.choose("Saved sources", [f"{s['name']}  ·  {s['type']}  ·  {s.get('source_path', '')}" for s in rows])
        return {"source_id": str(rows[i]["id"])}

    def backup(self, kind):
        schedule = kind == "New schedule"

        body = {"name": self.ask("Job name")}
        if kind == "Health check":
            body.update(job_type="health_check", source_job_id=self.number("Original job ID", minimum=1))
        else:
            archive = kind == "Archive files" or (schedule and self.pick("Schedule type", ["Backup", "Archive"]) == "Archive")
            body.update(job_type="archive" if archive else "backup", **self.source(schedule))
            body["backup_mode"] = self.pick("Backup mode", ["full", "incremental"])
            body["tapes"] = self.tapes("Destination  /  select in write order")
            body["compression"] = self.pick("Compression", ["none", "zstd", "gzip", "lz4"])
            if not schedule:
                body["encryption"] = self.pick("Encryption", ["none", "software", "hardware"])
                if body["encryption"] == "software":
                    body["encryption_password"] = self.ask("Passphrase (keep separately)", secret=True)
                    if self.ask("Repeat passphrase", secret=True) != body["encryption_password"]:
                        raise ValueError("Passphrases did not match.")
                if self.confirm("Configure drive, duplication or hooks?", default=False):
                    body["drive"] = self.number("Drive", default=0)
                    if len(body["tapes"]) == 2 and body["compression"] == body["encryption"] == "none" and not archive:
                        body["duplicate"] = self.confirm("Write two independent copies?", default=False)
                    for stage in ("pre_job_hook", "post_job_hook"):
                        value = self.ask(stage.replace("_", " ") + " (optional)", "")
                        if value:
                            body[stage] = value
            else:
                body["cron"] = self.ask("UTC cron • second minute hour day month weekday", "0 0 2 * * *")
                if len(body["cron"].split()) != 6:
                    raise ValueError("Enter all six cron fields.")
            if archive:

                if not self.confirm("Confirm archive policy and retain the original?", default=False):
                    raise Back
                body.update(archival_policy="delete_source", confirm_archive_delete=True)
        if not schedule:
            self.head(kind)
            self.frame(Text("  Checking library, source and capacity…", MINT), "Preflight in progress. No job submitted.", "Ctrl+C Sign out")
            report = self.call("POST", "jobs/preflight", {k:v for k,v in body.items() if not SECRET.search(k)})["result"]
            if report.get("passed") is not True or report.get("valid") is False or report.get("errors"):
                self.view("Preflight failed  /  job not queued", report)
                raise Back
            if report.get("warnings"):
                self.view("Preflight warnings", report["warnings"])
            body["preflight_passed"] = True
        self.review(kind, body)
        return self.call("POST", "schedules" if schedule else "jobs", body)

    def restore(self):

        filters = {"query": self.ask("Name or path (blank for all)", ""), "limit": 100, "offset": 0}
        for field in ("job_id", "tape_barcode", "extension"):
            value = self.ask(field.replace("_", " ") + " (optional)", "")
            if value:
                filters[field] = value
        files = []
        while True:
            batch = self.call("POST", "files/search", filters)
            files.extend(batch["files"])
            if not batch.get("has_more") or not batch["files"] or not self.confirm(f"{len(files)} found. Load more?", default=False):
                break
            filters["offset"] = len(files)
        labels = [f"{f.get('tape_barcode')}  ·  Job {f.get('job_id')}  ·  {f.get('file_path') or f.get('filename')}" for f in files]
        picks = self.choose("Select file versions", labels, multi=True)
        mode = self.pick("Restore mode", ["Simulate and verify", "Write restored files"])
        dest = self.ask("Absolute destination on appliance", "/var/lib/fossilsafe/restore")
        if not dest.startswith("/") or ".." in Path(dest).parts:
            raise ValueError("Use an absolute destination without parent traversal.")
        body = dict(files=[{"id": files[i]["id"]} for i in picks], destination=dest,
                    simulation_mode=mode.startswith("Simulate"), overwrite=False, confirm=True)
        if not body["simulation_mode"]:
            body["overwrite"] = self.confirm("Replace existing files?", default=False)
        pwd = self.ask("Decryption passphrase (optional)", "", True)
        if pwd:
            body["encryption_password"] = pwd
        self.review(mode, dict(destination=dest, overwrite=body["overwrite"], count=len(picks),
                               files=[labels[i] for i in picks]), body["overwrite"])
        return self.call("POST", "restore/start", body)

    def rebuild(self):
        body = {"tape_barcodes": self.tapes("Select all member and dependency tapes")}
        path = self.ask("Original trusted public key file (blank for this appliance)", "")
        if path:
            pem = Path(path).expanduser().read_text().strip()
            if not pem.startswith("-----BEGIN PUBLIC KEY-----") or "PRIVATE" in pem:
                raise ValueError("Select the independently verified PUBLIC key.")
            body["trusted_public_keys"] = [pem]
        self.review("Scan selected tapes", body)
        result = self.call("POST", "recovery/rebuild", body)
        self.view("Review recovery set", result)
        if result.get("incomplete_or_invalid") or result.get("missing_dependencies"):
            raise ValueError("Resolve missing or invalid members before importing.")
        if not result.get("discovery_token"):
            raise ValueError("No import token returned. Repeat the scan on a compatible server.")
        self.review("Import verified catalog records", body, True)
        return self.call("POST", "recovery/import", {"discovery_token": result["discovery_token"]})

    def add_source(self):
        kind = self.pick("Source protocol", ["local", "smb", "nfs", "ssh", "rsync"])
        body = dict(name=self.ask("Display name"), type=kind, config={"path": self.ask("Source path")})
        fields = {"smb": ["username", "password", "domain"], "nfs": ["nfs_server", "nfs_export"],
                  "ssh": ["host", "username", "port"], "rsync": ["host", "username", "port"]}
        for field in fields.get(kind, []):
            body["config"][field] = self.ask(field.replace("_", " "), {"port":"22", "domain":""}.get(field), field=="password")
        self.review("Save source", body)
        return self.call("POST", "sources", body)

    def upload(self):
        file = Path(self.ask("Local file to stage")).expanduser()
        if not file.is_file():
            raise ValueError("Choose a regular file.")
        body = dict(filename=file.name, total_size=file.stat().st_size, group_id=secrets.token_hex(12))
        self.review("Upload to staging", body)
        session = self.call("POST", "uploads/session", body)["session_id"]
        url = urllib.parse.quote(session, safe="")
        try:
            with file.open("rb") as src:
                while chunk := src.read(4 * 1024 * 1024):
                    self.api.upload_chunk(url, src.tell()-len(chunk), chunk)
                    self.head("Upload file")
                    self.frame(Panel(Text(f"Staged {src.tell():,} of {body['total_size']:,} bytes", MINT)),
                               "Uploading to appliance staging. No tape write.", "Ctrl+C Cancel upload and sign out")
            return self.call("POST", "uploads/finalize/" + url, {})
        except BaseException:
            try:
                self.call("DELETE", "uploads/session/" + url)
            except (Exception, SystemExit):
                pass
            raise

    def custom(self, action):

        if action == "Find and restore files":
            return self.restore()
        if action == "Add source":
            return self.add_source()
        if action == "Upload file":
            return self.upload()
        if action == "Scan and rebuild catalog":
            return self.rebuild()
        if action == "Clear drive block":
            request = dict(type="clear_drive_block", drive=self.number("Drive", default=0))
            code = self.ask("Expected barcode (optional)", "")
            if code:
                request["expected_barcode"] = code
            self.review(action, request)
            return self.call("POST", "library/reconcile", {"actions":[request]})
        return self.backup(action)

    def field(self, name, schema, required=False):
        label = name.replace("_", " ").capitalize()
        typ = schema.get("type", "string")
        choices = schema.get("enum")
        if choices:
            options = [str(x) for x in choices]
            i = self.choose(label, options if required else ["Keep default"] + options)
            return choices[i] if required else (choices[i-1] if i else None)
        if typ == "boolean":
            if required:
                return self.confirm(label, default=False)
            return [None, True, False][self.choose(label, ["Keep default", "Yes", "No"])]
        if name in ("tapes", "barcodes", "source_barcodes", "tape_barcodes") and typ == "array":
            return self.tapes(label)
        if typ == "array" and schema.get("items", {}).get("type") == "object":
            typ = "object"
        if typ == "array":
            label += " (comma separated)"
        if typ == "object":
            label += " (JSON file)"
        if not required:
            label += " (optional)"
        desc = schema.get("description")
        text = self.ask(label, None if required else "", bool(SECRET.search(name)), hint=desc or "")
        if name in ("barcode", "tape_barcode", "dest_barcode", "destination_barcode") and is_cleaning_barcode(text):
            raise ValueError("Cleaning media are reserved for drive cleaning.")
        if not text:
            return None
        if typ == "object":
            return json.loads(Path(text).expanduser().read_text())
        if typ == "integer":
            return int(text)
        if typ == "number":
            return float(text)
        if typ == "array":
            conv = int if schema.get("items", {}).get("type") == "integer" else str
            return [conv(item.strip()) for item in text.split(",") if item.strip()]
        return text

    def execute(self, route, op):
        method, template = route.split()
        path = template



        value = ""
        for name in re.findall(r"\{(\w+)\}", template):
            if name == "barcode":
                value = self.tapes("Cartridge", False)
            elif name in ("job_id", "restore_id", "user_id", "schedule_id", "source_id"):
                resource, field = {"job_id":("jobs","jobs"), "restore_id":("restore/jobs","jobs"),
                                   "user_id":("auth/users","users"), "schedule_id":("schedules","schedules"),
                                   "source_id":("sources","sources")}[name]
                response = self.call("GET", resource)
                records = response if isinstance(response, list) else response.get(field, [])
                records = [r for r in records if r.get("id") is not None]
                labels = [f"{r['id']}  ·  {r.get('name') or r.get('username') or r.get('destination') or r.get('job_type','')}  {r.get('status','')}" for r in records]
                self.operation, self.context = "Overview", ""
                index = self.choose("Choose " + name[:-3].replace("_", " "), labels + ["Enter ID manually"])
                value = str(records[index]["id"]) if index < len(records) else self.ask("ID")
            else:
                value = self.ask(name.replace("_", " ").capitalize())
            if value in (".", "..") or "/" in value:
                raise ValueError("Invalid resource identifier.")
            path = path.replace("{" + name + "}", urllib.parse.quote(value, safe=""))
        params = {}
        parameters = op.get("parameters", [])
        optional = any(p.get("in") == "query" and not p.get("required") for p in parameters)
        customize = optional and (method != "GET" or self.confirm("Set filters or display limits?", default=False))
        for param in parameters:
            if not param.get("required") and not customize:
                continue
            if param.get("in") == "query":
                v = self.field(param["name"], param.get("schema", {}), param.get("required"))
                if v is not None:
                    params[param["name"]] = v
        if method == "GET":
            if path.endswith("/download") or path.endswith("/manifest/export") or path in ("/config/export", "/audit/export"):
                file = Path(self.ask("Save to a new local file")).expanduser()
                self.api.download(path, params, file)
                return f"Saved {file}"
            return self.call(method, path, params=params)
        schema = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
        if "$ref" in schema:
            schema = self.spec["components"]["schemas"][schema["$ref"].split("/")[-1]]
        body = {}
        if template in ("/jobs/preflight", "/jobs/dryrun"):
            body = self.source()
            body["tapes"] = self.tapes()
            body["tape_barcode"] = body["tapes"][0]
        elif template in ("/settings", "/preferences", "/system/mailslots"):
            current = self.call("GET", template)
            options = current.get(template[1:], current)
            names = sorted(k for k in options if not SECRET.search(k))
            k = self.pick("Choose a setting", names + ["Other…"])
            if k == "Other…":
                k = self.ask("Setting name")
            val = options.get(k)
            typ = {int:"integer", float:"number", list:"array", bool:"boolean", dict:"object"}.get(type(val), "string")
            body[k] = self.field(k, {"type":typ}, True)
        elif template == "/notifications/settings":
            body = self.call("GET", template).get("settings") or {}
            provider = self.pick("Notification channel", ["smtp", "snmp", "webhook"])
            config = body.setdefault(provider, {})
            config["enabled"] = self.confirm("Enable " + provider.upper() + "?", default=True)
            keys = {"smtp": "smtp_server smtp_port username password from_address to_address encryption",
                    "snmp": "target_ip target_port community", "webhook": "webhook_type webhook_url"}
            if config["enabled"]:
                for k in keys[provider].split():
                    field = {"type":"integer"} if k.endswith("_port") else {}
                    if k == "encryption":
                        field["enum"] = ["starttls", "ssl"]
                    value = self.field(k, field)
                    if value is not None:
                        config[k] = value
        elif template in ("/config/import", "/catalog/import-file"):

            body = json.loads(Path(self.ask("Local JSON file")).expanduser().read_text())
            if not isinstance(body, dict):
                raise ValueError("Expected a JSON object.")
            if template == "/catalog/import-file":
                body = {"catalog": body, "allow_untrusted":False}
        elif template == "/library/reconcile":
            action = self.pick("Inventory correction", ["update_slot", "add_to_db", "remove_from_db"])
            item = {"type":action, "barcode":self.ask("Barcode")}
            if action != "remove_from_db":
                item["slot" if action=="add_to_db" else "new_slot"] = self.number("Slot")
            body["actions"] = [item]
        elif template == "/library/bulk-move":
            body["moves"] = []
            while True:
                body["moves"].append({"source":self.number("Source slot"),
                                      "destination":self.number("Destination slot")})
                if not self.confirm("Add another move?", default=False):
                    break
        else:
            fields = schema.get("properties", {})
            required = schema.get("required", [])
            for k, field in fields.items():
                if k in ("allow_untrusted", "confirmation", "confirm_archive_delete", "archival_policy"):
                    continue
                if "{barcode}" in template and k == "barcodes":
                    continue
                if k == "config" and template in ("/sources/test", "/sources/browse"):
                    continue
                if k in ("restore_config", "restore_db", "restore_snapshots"):
                    body[k] = self.confirm("Replace " + k[8:] + "?", default=False)
                    continue
                if k == "trusted_public_keys":
                    pub = self.ask("Trusted public key file (optional)", "")
                    if pub:
                        text = Path(pub).expanduser().read_text()
                        if "PRIVATE" in text:
                            raise ValueError("Public keys only.")
                        body[k] = [text]
                    continue
                if k == "encryption_password" and not self.confirm("Software-encrypted tape?", default=False):
                    continue
                v = self.field(k, field, k in required)
                if v is not None:
                    body[k] = v
            if "confirmation" in fields:
                if "{barcode}" in template:
                    expected = value
                elif template == "/setup/initialize-all":
                    expected = ",".join(body.get("tapes", []))
                else:
                    expected = {"/library/bulk-format":"BULK_FORMAT", "/library/bulk-wipe":"BULK_WIPE"}.get(template)
                if not expected or self.ask(f"Type {expected} to authorize media changes") != expected:
                    raise Back
                body["confirmation"] = expected
            if template == "/schedules/{schedule_id}" and body.get("job_type") == "archive":
                if not self.confirm("Confirm verified archive policy with source retention?", default=False):
                    raise Back
                body.update(archival_policy="delete_source", confirm_archive_delete=True)
        if template == "/setup/tape-init":

            if self.ask("Type ALL TAPES to proceed") != "ALL TAPES":
                raise Back
        if template == "/library/load/{barcode}" and "drive" not in params:
            params["drive"] = self.number("Drive", default=0)
        dangerous = op.get("x-destructive") or method == "DELETE" or any(
            x in path for x in ("wipe", "format", "rotate", "initialize", "import", "catalog/restore", "force-unload", "reclaim", "reconcile", "lock"))
        self.review(title(route), {"target":path, **params, **body}, dangerous)
        return self.call(method, path, body, params)

    def actions(self, group):
        items = []
        for name in SHORTCUTS.get(group, []):
            required = 3 if name in ("Add source", "Clear drive block", "Scan and rebuild catalog") else 2
            if ROLES.get(self.role, 0) >= required:
                items.append((name, None, TIPS[name]))
        for route, op in operations(self.spec, group, self.role):
            items.append((route, op, action_tip(route, op)))
        return items

    def run(self):
        self.interactive = True
        sections = [section for section in GROUPS if self.actions(section)]
        sections += ["Live dashboard", "Help", "Sign out"]
        index = 0
        while True:
            try:
                index = self.choose("Overview", sections, home=True, start=index)
                group = sections[index]
                if group == "Sign out":
                    return
                if group == "Help":
                    self.view("Console help", "Use arrows and Enter to open a workflow. Press ? for details on the highlighted item. Esc goes back. / searches the current list.\n"
                              "Space selects several files or tapes. Use :back at text prompts. Ctrl+C signs out.\n"
                              "Only actions for your role appear. Backup preflight runs before submission. "
                              "Restore simulation reads media without writing destination files.\n"
                              "Never remove original files based on an archive request. Verify a separate restore first.")
                    continue
                if group == "Live dashboard":
                    while True:
                        self.head(group)
                        panels = [self.tui.render_system_health(), self.tui.render_hardware_summary(),
                                  self.tui.render_active_jobs()]
                        if self.c.height >= 33:
                            panels.append(self.tui.render_recent())
                        self.frame(Group(*panels), "Refreshes every five seconds.", "R Refresh   ? Help   Esc Back   Q Sign out")
                        event = key(5)
                        if event == "?":
                            self.view("Help  /  Live dashboard", "App uptime measures time since the API process started. R refreshes now. Esc returns to Overview.")
                            continue
                        if event == "r":
                            continue
                        if event == "q":
                            return
                        if event != "tick":
                            break
                    continue
                actions = self.actions(group)
                i = 0
                while True:
                    self.operation, self.context = group, ""
                    badges = ["Guided" if not op else "Destructive" if op.get("x-destructive") or route.startswith("DELETE ")
                              else "View" if route.startswith("GET ") else "Action" for route, op, _ in actions]
                    i = self.choose(group, [title(k) if o else k for k,o,_ in actions],
                                    [h for _,_,h in actions], start=i, badges=badges)
                    route, op, self.context = actions[i]
                    self.operation = group + "  /  " + (title(route) if op else route)
                    try:
                        result = self.execute(route, op) if op else self.custom(route)
                        self.view(title(route) if op else route, result, reveal=route == "POST /auth/2fa/setup")
                    except Back:
                        continue
                    except (ValueError, KeyError, TypeError, OSError, click.ClickException) as exc:
                        self.view("Could not complete  /  check status before retrying", str(exc))
            except Back:
                continue
            except (ValueError, KeyError, TypeError, OSError, click.ClickException) as exc:
                self.view("Console", str(exc))


def launch(api, tui):
    spec = json.loads(Path(__file__).with_name("openapi.json").read_text())
    try:
        identity = check(api.request("GET", "/api/auth/me"))
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    if identity.get("require_2fa") or identity.get("role") not in ROLES or not identity.get("username"):
        raise click.ClickException("A verified FossilSafe session is required.")
    app = ConsoleApp(api, tui, identity, spec)
    with app.c.screen():
        app.run()
