"""Read-only hardware compatibility probe and report generator."""

from __future__ import annotations

import os
import shutil
from datetime import datetime, timezone
from typing import Dict, List, Optional

from backend.tape import devices as tape_devices
from backend.tape.profiles import match_vendor_profile, resolve_persistent_by_id_paths

REQUIRED_TOOLS = ("ltfs", "mkltfs", "ltfsck", "mtx", "mt", "fuser", "lsscsi")
OPTIONAL_TOOLS = ("sg_inq", "sg_logs", "stenc", "getfattr")
_ADMIN_PATH_EXT = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/sbin"


def _default_which(name: str) -> Optional[str]:
    base_path = os.environ.get("PATH") or ""
    augmented = f"{base_path}:{_ADMIN_PATH_EXT}" if base_path else _ADMIN_PATH_EXT
    return shutil.which(name, path=augmented)


def run_hardware_probe(
    *,
    discover_fn=None,
    by_id_dir: str = "/dev/tape/by-id",
    which_fn=None,
) -> Dict:
    """Inspect attached tape hardware and host tools without moving media or writing data."""
    discover = discover_fn or tape_devices.discover_devices
    which = which_fn or _default_which

    raw_drives, raw_changers = discover()
    drives: List[Dict] = []
    changers: List[Dict] = []
    drift_warnings: List[str] = []

    for drv in raw_drives:
        profile = match_vendor_profile(drv.vendor, drv.model)
        binding = resolve_persistent_by_id_paths(drv.path, by_id_dir=by_id_dir, serial=drv.serial)
        if binding["drift_warning"]:
            drift_warnings.append(binding["drift_warning"])
        drives.append({
            "path": drv.path,
            "sg_path": drv.sg_path,
            "vendor": drv.vendor,
            "model": drv.model,
            "serial": drv.serial,
            "profile": profile.to_dict(),
            "binding": binding,
        })

    for chg in raw_changers:
        profile = match_vendor_profile(chg.vendor, chg.model)
        binding = resolve_persistent_by_id_paths(chg.path, by_id_dir=by_id_dir, serial=chg.serial)
        if binding["drift_warning"]:
            drift_warnings.append(binding["drift_warning"])
        changers.append({
            "path": chg.path,
            "vendor": chg.vendor,
            "model": chg.model,
            "serial": chg.serial,
            "profile": profile.to_dict(),
            "binding": binding,
        })

    tools = {name: bool(which(name)) for name in REQUIRED_TOOLS}
    optional_tools = {name: bool(which(name)) for name in OPTIONAL_TOOLS}
    missing_required = [name for name, present in tools.items() if not present]

    recommendations: List[str] = []
    if not drives:
        recommendations.append("No tape drives detected via lsscsi/sysfs.")
    if missing_required:
        recommendations.append(f"Install missing required host tools: {', '.join(missing_required)}.")
    for drv in drives:
        if not drv["profile"]["verified"]:
            recommendations.append(
                f"Drive {drv['vendor'] or 'Unknown'} {drv['model'] or ''} matched unverified profile "
                f"'{drv['profile']['id']}'; run acceptance checks before production."
            )
    if drift_warnings:
        recommendations.append("Configure persistent /dev/tape/by-id or udev symlinks for stable device binding.")

    return {
        "schema_version": 1,
        "read_only": True,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "drives": drives,
        "changers": changers,
        "tools": tools,
        "optional_tools": optional_tools,
        "drift_warnings": drift_warnings,
        "recommendations": recommendations,
    }


def render_hardware_probe_markdown(report: Dict) -> str:
    """Format a hardware compatibility probe report as concise Markdown."""
    lines = [
        "# FossilSafe Hardware Compatibility Probe",
        "",
        f"Generated: `{report.get('generated_at', '')}` (read-only)",
        "",
        "## Drives",
    ]
    drives = report.get("drives") or []
    if not drives:
        lines.append("- None detected")
    else:
        for d in drives:
            prof = d.get("profile") or {}
            status = "verified" if prof.get("verified") else "unverified"
            lines.append(
                f"- `{d.get('path')}` (`{d.get('vendor') or 'Unknown'} {d.get('model') or ''}`) — "
                f"profile `{prof.get('id')}` ({status}), unload order `{prof.get('mtx_unload_order')}`"
            )

    lines.extend(["", "## Changers"])
    changers = report.get("changers") or []
    if not changers:
        lines.append("- None detected (drive-only mode)")
    else:
        for c in changers:
            prof = c.get("profile") or {}
            lines.append(
                f"- `{c.get('path')}` (`{c.get('vendor') or 'Unknown'} {c.get('model') or ''}`) — "
                f"profile `{prof.get('id')}`"
            )

    lines.extend(["", "## Host Tools"])
    for name, ok in (report.get("tools") or {}).items():
        lines.append(f"- `{name}`: {'present' if ok else 'missing'}")

    warnings = report.get("drift_warnings") or []
    if warnings:
        lines.extend(["", "## Device Binding Warnings"])
        for w in warnings:
            lines.append(f"- {w}")

    recs = report.get("recommendations") or []
    if recs:
        lines.extend(["", "## Recommendations"])
        for r in recs:
            lines.append(f"- {r}")

    return "\n".join(lines) + "\n"
