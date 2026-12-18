import os
import shutil
import subprocess
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# Standard SSC-3 / LTO TapeAlert parameter codes (1-indexed, 0x01..0x40)
TAPE_ALERT_MAPPING: Dict[int, Dict[str, str]] = {
    1: {"name": "Read Warning", "severity": "warning", "desc": "The drive is having problems reading from the tape."},
    2: {"name": "Write Warning", "severity": "warning", "desc": "The drive is having problems writing to the tape."},
    3: {"name": "Hard Error", "severity": "critical", "desc": "The operation has failed and cannot be retried."},
    4: {"name": "Media Error", "severity": "critical", "desc": "The tape media is faulty or worn out."},
    5: {"name": "Read Failure", "severity": "critical", "desc": "The drive cannot read data from the tape."},
    6: {"name": "Write Failure", "severity": "critical", "desc": "The drive cannot write data to the tape."},
    7: {"name": "Media Life", "severity": "warning", "desc": "The tape has reached the end of its calculated life."},
    8: {"name": "Not Data Grade", "severity": "warning", "desc": "The tape is not a data grade tape."},
    9: {"name": "Write Protect", "severity": "info", "desc": "The tape is write-protected."},
    10: {"name": "No Removal", "severity": "info", "desc": "Attempted volume removal while prevented by host."},
    11: {"name": "Cleaning Media", "severity": "info", "desc": "A cleaning cartridge was loaded into the drive."},
    12: {"name": "Unsupported Format", "severity": "critical", "desc": "The tape format is not supported by this drive."},
    13: {"name": "Recoverable Mechanical Cartridge Failure", "severity": "warning", "desc": "Mechanical failure recovered after retry."},
    14: {"name": "Unrecoverable Mechanical Cartridge Failure", "severity": "critical", "desc": "Mechanical cartridge failure requires replacement."},
    15: {"name": "Memory Chip In Cartridge Failure", "severity": "warning", "desc": "Cartridge CM memory chip failed or is unreadable."},
    16: {"name": "Forced Eject", "severity": "warning", "desc": "Tape was manually or forcibly ejected."},
    17: {"name": "Read Only Format", "severity": "info", "desc": "Loaded media format is read-only for this drive."},
    18: {"name": "Tape Directory Corrupted On Load", "severity": "warning", "desc": "Cartridge tape directory needs rebuild or scan."},
    19: {"name": "Nearing Media Life", "severity": "warning", "desc": "The cartridge is approaching end of rated life."},
    20: {"name": "Clean Now", "severity": "critical", "desc": "The drive needs cleaning immediately."},
    21: {"name": "Clean Periodic", "severity": "warning", "desc": "The drive will need cleaning soon."},
    22: {"name": "Expired Cleaning Media", "severity": "warning", "desc": "The cleaning cartridge has no remaining uses."},
    23: {"name": "Invalid Cleaning Tape", "severity": "warning", "desc": "Loaded cleaning cartridge is not valid for this drive."},
    24: {"name": "Retension Requested", "severity": "info", "desc": "Drive recommends retensioning or media check."},
    25: {"name": "Dual-Port Interface Error", "severity": "warning", "desc": "Redundant drive port reported an interface error."},
    26: {"name": "Cooling Fan Failing", "severity": "critical", "desc": "Drive or enclosure cooling fan is failing."},
    27: {"name": "Power Supply Failure", "severity": "critical", "desc": "Drive power supply reported a fault."},
    28: {"name": "Power Consumption", "severity": "warning", "desc": "Drive power consumption exceeded threshold."},
    29: {"name": "Drive Maintenance", "severity": "warning", "desc": "Preventive drive maintenance is recommended."},
    30: {"name": "Hardware A", "severity": "critical", "desc": "Tape drive hardware fault requiring service."},
    31: {"name": "Hardware B", "severity": "critical", "desc": "Tape drive hardware failure reported."},
    32: {"name": "Interface", "severity": "critical", "desc": "Host SAS/FC interface error detected."},
    33: {"name": "Eject Media", "severity": "warning", "desc": "Unload/eject cartridge to recover drive."},
    34: {"name": "Download Fail", "severity": "warning", "desc": "Drive firmware update failed."},
    35: {"name": "Drive Humidity", "severity": "warning", "desc": "Operating humidity outside recommended range."},
    36: {"name": "Drive Temperature", "severity": "warning", "desc": "Operating temperature outside recommended range."},
    37: {"name": "Drive Voltage", "severity": "warning", "desc": "Drive supply voltage outside tolerance."},
    38: {"name": "Predictive Failure", "severity": "critical", "desc": "Drive predictive failure threshold exceeded."},
    39: {"name": "Diagnostics Required", "severity": "warning", "desc": "Drive diagnostics should be scheduled."},
    51: {"name": "Tape Directory Invalid At Unload", "severity": "warning", "desc": "Cartridge directory was invalid at unload."},
    52: {"name": "System Area Write Failure", "severity": "critical", "desc": "Cartridge system area write failed."},
    53: {"name": "System Area Read Failure", "severity": "critical", "desc": "Cartridge system area read failed."},
    55: {"name": "Loading Failure", "severity": "critical", "desc": "Drive failed to load or thread the tape."},
    56: {"name": "Unrecoverable Unload Failure", "severity": "critical", "desc": "Drive could not unload the cartridge."},
    59: {"name": "WORM Medium Integrity Check Failed", "severity": "critical", "desc": "WORM cartridge integrity verification failed."},
    60: {"name": "WORM Medium Overwrite Attempted", "severity": "warning", "desc": "Write overwrite rejected on WORM media."},
}

_NAME_ALIAS_TO_CODE: Dict[str, int] = {
    "read warning": 1,
    "write warning": 2,
    "hard error": 3,
    "media": 4,
    "media error": 4,
    "read failure": 5,
    "write failure": 6,
    "media life": 7,
    "not data grade": 8,
    "write protect": 9,
    "no removal": 10,
    "cleaning media": 11,
    "unsupported format": 12,
    "recoverable mechanical cartridge failure": 13,
    "unrecoverable mechanical cartridge failure": 14,
    "memory chip in cartridge failure": 15,
    "forced eject": 16,
    "read only format": 17,
    "tape directory corrupted on load": 18,
    "nearing media life": 19,
    "cleaning required": 20,
    "clean now": 20,
    "cleaning requested": 21,
    "clean periodic": 21,
    "expired cleaning media": 22,
    "invalid cleaning tape": 23,
    "retension requested": 24,
    "dual port interface error": 25,
    "dual-port interface error": 25,
    "cooling fan failing": 26,
    "power supply failure": 27,
    "power consumption": 28,
    "drive maintenance": 29,
    "hardware a": 30,
    "hardware configuration": 30,
    "hardware b": 31,
    "hardware failure": 31,
    "interface": 32,
    "interface failure": 32,
    "eject media": 33,
    "download fail": 34,
    "drive humidity": 35,
    "drive temperature": 36,
    "drive voltage": 37,
    "predictive failure": 38,
    "diagnostics required": 39,
    "tape directory invalid at unload": 51,
    "system area write failure": 52,
    "system area read failure": 53,
    "loading failure": 55,
    "unrecoverable unload failure": 56,
    "worm medium integrity check failed": 59,
    "worm medium overwrite attempted": 60,
}


def get_tape_alerts(device_sg: str) -> List[Dict]:
    """Extract active TapeAlerts from an LTO drive via `sg_logs -p 0x2e`."""
    if not device_sg:
        return []

    try:
        result = subprocess.run(
            ["sg_logs", "-p", "0x2e", device_sg],
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode != 0:
            logger.error(f"sg_logs failed for {device_sg}: {result.stderr}")
            return []

        return parse_tape_alerts(result.stdout)
    except Exception as e:
        logger.error(f"Failed to fetch TapeAlerts for {device_sg}: {e}")
        return []


def parse_tape_alerts(output: str) -> List[Dict]:
    """
    Parse `sg_logs -p 0x2e` output and return only active TapeAlert flags.

    Ignores page headers (such as `Tape alert page (ssc-3) [0x2e]`) and
    zeroed flags (`Read warning: 0`). Supports both named `Flag: 1` lines and
    explicit active bracketed parameter lines (`TapeAlert [0x1]: Read warning`).
    """
    if not output:
        return []

    alerts: List[Dict] = []
    seen_keys = set()

    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        lower_line = line.lower()
        if lower_line.startswith("tape alert page") or "[0x2e]" in lower_line:
            continue

        kv_match = re.match(r"^(.+?)\s*:\s*(\d+)\s*$", line)
        if kv_match:
            label = kv_match.group(1).strip()
            flag_val = int(kv_match.group(2))
            if flag_val == 0:
                continue

            norm_label = re.sub(r"\s*\[0x[0-9a-fA-F]+\]\s*", "", label).strip().lower()
            code_match = re.search(r"\[0x([0-9a-fA-F]+)\]", label)
            code = _NAME_ALIAS_TO_CODE.get(norm_label)
            if code is None and code_match:
                code = int(code_match.group(1), 16)
            if code is None:
                code = 0

            dedup_key = (code, norm_label)
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)

            alert_info = TAPE_ALERT_MAPPING.get(
                code,
                {
                    "name": label,
                    "severity": "warning",
                    "desc": f"TapeAlert flag '{label}' reported active by drive.",
                },
            )
            alerts.append({"code": code, **alert_info})
            continue

        bracket_match = re.match(r"^TapeAlert\s+\[0x([0-9a-fA-F]+)\](?:\s*[:=-]\s*(.+))?$", line, re.IGNORECASE)
        if bracket_match:
            code = int(bracket_match.group(1), 16)
            if code == 0 or code == 0x2E:
                continue
            dedup_key = (code, str(code))
            if dedup_key in seen_keys:
                continue
            seen_keys.add(dedup_key)
            alert_info = TAPE_ALERT_MAPPING.get(
                code,
                {
                    "name": f"TapeAlert ({code})",
                    "severity": "warning",
                    "desc": "An undocumented TapeAlert was reported by the drive.",
                },
            )
            alerts.append({"code": code, **alert_info})

    return alerts


_LTFS_DUMP_RE = re.compile(r"^ltfs_.*\.dmp$", re.IGNORECASE)


def inspect_ltfs_dumps(
    dump_dir: str = "/tmp",
    warn_count: int = 5,
    warn_bytes: int = 100 * 1024 * 1024,
    min_free_bytes: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Inspect accumulated LTFS diagnostic dumps without deleting files or suppressing errors.

    Reports dump count, total bytes, free space on dump_dir, and threshold/space warnings
    using basenames only (no sensitive path leakage).
    """
    files: List[Dict[str, Any]] = []
    total_bytes = 0
    warnings: List[str] = []
    free_bytes: Optional[int] = None

    if dump_dir and os.path.isdir(dump_dir):
        try:
            free_bytes = shutil.disk_usage(dump_dir).free
        except OSError as exc:
            warnings.append(f"Unable to check free space in dump directory: {exc}")

        try:
            with os.scandir(dump_dir) as it:
                for entry in it:
                    if not _LTFS_DUMP_RE.match(entry.name):
                        continue
                    try:
                        if entry.is_symlink() or not entry.is_file(follow_symlinks=False):
                            continue
                        st = entry.stat(follow_symlinks=False)
                        files.append({
                            "name": entry.name,
                            "size": int(st.st_size),
                            "mtime": float(st.st_mtime),
                        })
                        total_bytes += int(st.st_size)
                    except OSError:
                        continue
        except OSError as exc:
            warnings.append(f"Unable to scan dump directory: {exc}")

    files.sort(key=lambda item: (item["mtime"], item["name"]))
    count = len(files)

    if warn_count > 0 and count >= warn_count:
        warnings.append(f"LTFS diagnostic dump count reached {count} (threshold={warn_count})")
    if warn_bytes > 0 and total_bytes >= warn_bytes:
        warnings.append(
            f"LTFS diagnostic dumps consume {total_bytes / (1024 * 1024):.1f} MiB "
            f"(threshold={warn_bytes / (1024 * 1024):.1f} MiB)"
        )

    low_space = False
    effective_min_free = (256 * 1024 * 1024) if min_free_bytes is None else int(min_free_bytes)
    if free_bytes is not None and effective_min_free > 0 and free_bytes < effective_min_free:
        low_space = True
        warnings.append(
            f"Low free space in dump directory: {free_bytes / (1024 * 1024):.1f} MiB remaining "
            f"(minimum={effective_min_free / (1024 * 1024):.1f} MiB)"
        )

    return {
        "dump_dir": os.path.basename(os.path.abspath(dump_dir)) or "/",
        "count": count,
        "total_bytes": total_bytes,
        "free_bytes": free_bytes,
        "pressure": bool(low_space or (warn_bytes > 0 and total_bytes >= warn_bytes) or (warn_count > 0 and count >= warn_count)),
        "warnings": warnings,
        "files": files,
    }
