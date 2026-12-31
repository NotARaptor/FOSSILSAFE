#!/usr/bin/env python3
"""
Tape Library Controller - Hardware interface for LTO tape libraries

Supports common homelab tape libraries including:
- HP/HPE StoreEver series (MSL2024, MSL4048, MSL6480, etc.)
- Dell PowerVault TL series (TL1000, TL2000, TL4000)
- IBM TS series (TS2900, TS3100, TS3200, TS4300)
- Quantum Scalar series (i3, i6, i40, i80)
- Fujitsu Eternus LT series
- Overland NEO series
- Tandberg/Overland StorageLoader
- Most SCSI/SAS tape libraries with mtx support

Handles all SCSI/SAS communication with tape drive and library changer
"""

import os
import re
import shutil
import sys
import subprocess
import time
import threading
import logging
from datetime import datetime
from collections import deque
from typing import Callable, Dict, List, Optional, Tuple
from typing import Any

from backend.config_store import load_config, load_state, save_state, update_state
from backend.tape.devices import discover_devices, get_devices, is_medium_changer_device
from backend.tape.runner import CommandResult, TapeCommandRunner
from backend.exceptions import (
    HardwareError, HardwareCommunicationError, TapeLoadError, 
    TapeUnloadError, TapeMountError, TapeUnmountError, CalibrationError,
    ComplianceError, TapeFormatError, TapeError
)
from typing import Any
from backend.utils.hardware import get_tape_alerts

LIBRARY_ONLINE = "ONLINE"
LIBRARY_BUSY = "BUSY"
LIBRARY_DEGRADED = "DEGRADED"
LIBRARY_OFFLINE = "OFFLINE"

logger = logging.getLogger(__name__)


def _expand_device_targets(device_paths: List[Optional[str]]) -> List[str]:
    """Return unique symlink and canonical realpath targets for a set of device paths."""
    expanded: List[str] = []
    seen = set()
    for raw in device_paths or []:
        if not raw or not isinstance(raw, str):
            continue
        cleaned = raw.strip()
        if not cleaned:
            continue
        for candidate in (cleaned, os.path.realpath(cleaned)):
            if candidate and candidate not in seen:
                seen.add(candidate)
                expanded.append(candidate)
    return expanded


def _find_active_ltfs_pids(
    mount_point: Optional[str],
    device_targets: List[str],
    proc_root: str = "/proc",
) -> Tuple[bool, List[str], str]:
    """
    Inspect procfs for any active `ltfs` process bound to `mount_point` or `device_targets`.
    Returns `(inspection_ok, matching_pids, detail)` — fails closed on permission/OS errors.
    """
    if not os.path.isdir(proc_root):
        return not sys.platform.startswith("linux"), [], "procfs unavailable on host"

    mount_candidates: List[str] = []
    if mount_point:
        mount_candidates.append(mount_point)
        real_mount = os.path.realpath(mount_point)
        if real_mount and real_mount != mount_point:
            mount_candidates.append(real_mount)

    try:
        entries = os.listdir(proc_root)
    except (PermissionError, OSError) as exc:
        return False, [], f"Process inspection denied for {proc_root}: {exc}"

    if sys.platform.startswith("linux") and proc_root == "/proc" and not os.path.isfile("/proc/self/cmdline"):
        return False, [], "procfs process visibility unavailable"
    targets = set(_expand_device_targets(device_targets + mount_candidates))
    self_pid = str(os.getpid())
    matches: List[str] = []
    for pid_name in entries:
        if not pid_name.isdigit() or pid_name == self_pid:
            continue
        cmd_path = os.path.join(proc_root, pid_name, "cmdline")
        try:
            with open(cmd_path, "rb") as fh:
                raw = fh.read().decode("utf-8", errors="ignore")
        except (FileNotFoundError, ProcessLookupError):
            continue
        except (PermissionError, OSError) as exc:
            return False, [], f"Process inspection denied for PID {pid_name}: {exc}"

        # Keep argv boundaries. Monitoring scripts can quote an entire mount
        # command in one argument without being an LTFS process.
        argv = raw.rstrip("\0").split("\0")
        tools = {"ltfs", "ltfsck", "mkltfs", "mount.ltfs"}
        wrappers = {"sudo", "env", "timeout", "nice", "nohup", "runuser", "ionice"}
        executable = os.path.basename(argv[0])
        if executable not in tools:
            if executable not in wrappers or not any(os.path.basename(a) in tools for a in argv[1:]):
                continue

        for arg in argv[1:]:
            # Handle positional paths and comma-separated FUSE options.
            paths = [arg]
            for option in arg.removeprefix("-o").split(","):
                key, sep, value = option.partition("=")
                if sep and key in ("devname", "--devname", "--device"):
                    paths.append(value)
            if any(path.startswith("/") and (path in targets or os.path.realpath(path) in targets)
                   for path in paths):
                matches.append(pid_name)
                break

    return True, matches, ""


def _probe_drive_owners(binary, paths, run):
    """Check all users, including root-owned LTFS processes, on Linux tape nodes."""
    if not sys.platform.startswith("linux") or not any(p.startswith("/dev/") for p in paths):
        return run([binary, *paths], 10)

    nodes = set()
    for path in paths:
        node = os.path.realpath(path)
        match = re.fullmatch(r"/dev/(sg|nst|st)([0-9]{1,3})", node)
        if not match:
            raise ValueError(f"Unrecognized tape device for ownership check: {node}")
        nodes.add(node)
        # Rewinding and non-rewinding devices share a drive but have different inodes.
        if match[1] in ("st", "nst"):
            sibling = "/dev/" + ("st" if match[1] == "nst" else "nst") + match[2]
            if os.path.exists(sibling):
                nodes.add(sibling)

    from backend.utils.privileged import priv_cmd
    is_root = os.geteuid() == 0
    for node in sorted(nodes):
        if is_root:
            fuser_cmd = ["/usr/bin/fuser", "-a", node]
        else:
            fuser_cmd = priv_cmd("fuser", [node], ["/usr/bin/sudo", "-n", "/usr/bin/fuser", "-a", node])
        result = run(fuser_cmd, 10)
        if result.returncode == 0:
            return result
        # sudo denial and fuser "unused" can both return 1. Require the exact
        # unused-node acknowledgement, with no PID or additional diagnostics.
        if result.returncode != 1 or result.stdout.strip() or result.stderr.strip() != node + ":":
            raise RuntimeError(f"Cannot verify all device owners for {node}. Check psmisc and sudoers.")
    return subprocess.CompletedProcess([binary, *paths], 1, "", "")


def verify_ltfs_device_release(
    mount_point: Optional[str],
    device_paths: List[Optional[str]],
    *,
    timeout: int = 600,
    is_mounted_fn: Optional[Callable[[], bool]] = None,
    proc_root: str = "/proc",
    fuser_bin: Optional[str] = None,
    require_fuser: bool = False,
    run_cmd_fn: Optional[Callable[..., Any]] = None,
    poll_interval: float = 1.0,
) -> Tuple[bool, str, str]:
    """
    Fail-closed verification that LTFS OS mount detached, the LTFS daemon exited,
    and no process holds open descriptors on drive devices (including symlinks).

    Returns `(released, last_confirmed_step, detail)`.
    """
    deadline = time.monotonic() + max(0.05, float(timeout))
    device_targets = _expand_device_targets(device_paths)

    # 1. OS mount detach check
    def _still_mounted() -> bool:
        if is_mounted_fn is not None:
            try:
                return bool(is_mounted_fn())
            except Exception:
                return True
        if mount_point:
            if os.path.ismount(mount_point):
                return True
            real_mp = os.path.realpath(mount_point)
            if real_mp != mount_point and os.path.ismount(real_mp):
                return True
        return False

    while True:
        if not _still_mounted():
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False, "os_detach", f"LTFS mount point remains attached after {timeout}s: {mount_point}"
        time.sleep(min(poll_interval, max(0.01, remaining)))

    last_step = "os_detach"

    # 2. LTFS daemon exit check via procfs (fail closed on visibility/permission errors)
    while True:
        ok, active_pids, detail = _find_active_ltfs_pids(mount_point, device_targets, proc_root=proc_root)
        if not ok:
            return False, last_step, detail
        if not active_pids:
            break
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return (
                False,
                last_step,
                f"Timed out after {timeout}s waiting for LTFS daemon exit on {mount_point} (pids={active_pids})",
            )
        time.sleep(min(poll_interval, max(0.01, remaining)))

    last_step = "daemon_exit"

    # 3. Device descriptor release check via fuser when device nodes or procfs/fuser apply
    existing_targets = [p for p in device_targets if os.path.exists(p)]
    if sys.platform.startswith("linux") and any(
        p.startswith("/dev/") and not os.path.exists(p) for p in device_targets
    ):
        return False, last_step, "Configured device unavailable during release check"
    should_check_fuser = require_fuser or bool(existing_targets) or (fuser_bin is not None)
    if should_check_fuser:
        resolved_fuser = fuser_bin or shutil.which(
            "fuser", path="/usr/sbin:/usr/bin:/sbin:/bin:/usr/local/bin"
        )
        if not resolved_fuser:
            return (
                False,
                last_step,
                "Required device readiness tool 'fuser' (psmisc) is missing; refusing unsafe unload",
            )
        probe_targets = existing_targets or device_targets
        if not probe_targets:
            return False, last_step, "No device paths resolved for release ownership check"

        exec_fn = run_cmd_fn or (
            lambda cmd, cmd_timeout=10: subprocess.run(cmd, capture_output=True, text=True, timeout=cmd_timeout)
        )
        while True:
            try:
                res = _probe_drive_owners(resolved_fuser, probe_targets, exec_fn)
            except Exception as exc:
                return False, last_step, f"Device ownership query ({resolved_fuser}) failed: {exc}"

            rc = getattr(res, "returncode", None)
            stdout = (getattr(res, "stdout", "") or "").strip()
            stderr = (getattr(res, "stderr", "") or "").strip()
            if rc == 1 and not stdout and not stderr:
                last_step = "device_release"
                break
            if rc not in (0, 1):
                err_txt = stderr or stdout or f"rc={rc}"
                return False, last_step, f"fuser query ambiguous/failed ({err_txt})"

            remaining = deadline - time.monotonic()
            if remaining <= 0:
                holders = stdout or stderr or "unknown holder"
                return False, last_step, f"Drive devices still held after {timeout}s ({holders})"
            time.sleep(min(poll_interval, max(0.01, remaining)))
    else:
        last_step = "device_release"

    return True, last_step, "OS mount detached, LTFS daemon exited, and device handles released"


def extract_ltfs_identifiers(output: str) -> Dict[str, Optional[str]]:
    """Extract barcode, medium label, and mounted volume serial from ltfs output."""
    ids: Dict[str, Optional[str]] = {'barcode': None, 'medium_label': None, 'serial': None}
    if not output:
        return ids

    barcode_match = re.search(r'Tape attribute:\s*Barcode\s*=\s*([^\r\n.]+?)\s*\.?\s*$', output, re.MULTILINE)
    if barcode_match:
        val = barcode_match.group(1).strip()
        if val:
            ids['barcode'] = val

    label_match = re.search(r'Medium Label\s*=\s*([^\r\n.]+?)\s*\.?\s*$', output, re.MULTILINE)
    if label_match:
        val = label_match.group(1).strip()
        if val:
            ids['medium_label'] = val

    mounted_match = re.search(r'Volume mounted successfully\.\s*(\S+)\s*:', output)
    if mounted_match:
        val = mounted_match.group(1).strip()
        if val:
            ids['serial'] = val

    return ids


def parse_ltfs_volume_label(output: str) -> Optional[str]:
    """Extract primary LTFS volume identity from ltfs output."""
    ids = extract_ltfs_identifiers(output)
    return ids['barcode'] or ids['medium_label'] or ids['serial']


def parse_mt_medium_present(output: str) -> bool:
    """Return True only when mt status reports an actively loaded ONLINE medium."""
    if not output:
        return False
    return bool(re.search(r'\bONLINE\b', output))


from backend.utils.validation import cleaning_cartridge, is_cleaning_barcode, is_cleaning_media


def confirm_ltfs_ready(runner: TapeCommandRunner, device: str) -> None:
    """Handle the post-load medium transition before LTFS queries opcode support."""
    for attempt in range(2):
        result = runner.run(
            ['sg_turs', '-v', device], timeout=15, name='sg_turs', allow_retry=False
        )
        if result.timed_out:
            raise TapeMountError(f"Drive readiness check timed out for {device}")
        if result.returncode == 0:
            return
        detail = (result.stderr or result.stdout or '').strip()
        # sg3_utils exit 6 also covers resets and other unit attentions.
        if (attempt == 0 and result.returncode == 6 and
                'medium may have changed' in detail.lower()):
            logger.info("Media change on %s, confirming drive readiness", device)
            time.sleep(1)
            continue
        raise TapeMountError(
            f"Drive readiness check failed for {device} (rc={result.returncode}): {detail[:300]}"
        )


class TapeLibraryController:
    """Controller for LTO tape library operations (LTO-5 through LTO-9)"""

    def __init__(
        self,
        device='/dev/nst0',
        changer='/dev/sg1',
        config=None,
        state=None,
        command_runner=None,
        log_callback=None,
        event_logger=None,
        db=None,
        webhook_service=None,
    ):
        """
        Initialize tape library controller
        
        Args:
            device: Tape drive device (e.g., /dev/nst0)
            changer: Changer device for robot arm (e.g., /dev/sg1), or None for drive-only mode
        """
        self.webhook_service = webhook_service
        self._changer_lock = threading.RLock()
        self.drive_devices = {}
        if isinstance(device, dict):
            self.drive_devices = {int(k): v for k, v in device.items()}
        elif isinstance(device, (list, tuple)):
            self.drive_devices = {idx: path for idx, path in enumerate(device)}
        else:
            self.drive_devices = {0: device}
        
        self._library_info_cache = None
        self._last_library_info_at = 0
        
        self.device = self.drive_devices.get(0, device)
        self.changer = changer
        self._explicit_device = isinstance(device, (dict, list, tuple)) or (
            device is not None and device != '/dev/nst0'
        )
        self._explicit_changer = changer is None or changer != '/dev/sg1'
        self.drive_sg = None
        self.drive_number = 0  # Default drive
        self.mounted_tape = None
        self.mounted_tapes = {}
        self.mount_points = {}
        self._verified_mount_labels = {}
        self.drive_only_mode = False  # True if no changer/library
        self.manual_tape_barcode = None  # For drive-only mode
        self.library_error = None
        self.library_online = None
        self._base_library_state = LIBRARY_OFFLINE
        self._debounced_state = LIBRARY_OFFLINE
        self._state_changed_at = 0.0
        self._probe_failures = 0
        self._probe_failure_timestamps = deque(maxlen=20)
        
        # Status caching (FS-02)
        self._mtx_status_cache = None
        self._last_mtx_status_at = 0
        self._mt_status_cache = {}  # Dict[int, Tuple[float, CommandResult]]
        self._status_cache_ttl = float(os.environ.get('FOSSILSAFE_STATUS_CACHE_TTL', 2.0))
        self._offline_threshold = 3
        self._offline_window_seconds = 180
        self._state_debounce_seconds = 8
        self._busy_operations = 0
        self._last_mtx_check = None
        self._mtx_check_interval = 30
        self._auto_correct_attempted = False
        self._config = config or load_config()
        self._state = state or load_state()
        self.db = db
        
        # Load persisted mounted tapes
        tape_state = self._state.get("tape") if isinstance(self._state.get("tape"), dict) else {}
        persisted_mounts = tape_state.get("mounted_tapes")
        if isinstance(persisted_mounts, dict):
             self.mounted_tapes = {int(k): v for k, v in persisted_mounts.items()}
             self.mounted_tape = self.mounted_tapes.get(0)
             
        self._home_slots: Dict[int, Dict[str, object]] = {}
        self._load_home_slots()
        self._last_inventory = []
        self._last_inventory_at = None
        self._event_logger = event_logger
        self._last_hardware_op_time = 0.0
        self._hardware_op_cooldown = float((self._config.get("tape", {}) or {}).get("op_cooldown", 2.0))
        self.command_runner = command_runner or TapeCommandRunner(
            timeouts=(self._config.get("tape", {}) or {}).get("timeouts"),
            log_callback=log_callback,
        )
        tape_settings = self._config.get("tape", {}) or {}
        self._offline_threshold = int(tape_settings.get("offline_threshold", self._offline_threshold))
        self._offline_window_seconds = int(tape_settings.get("offline_window_seconds", self._offline_window_seconds))
        self._state_debounce_seconds = int(tape_settings.get("state_debounce_seconds", self._state_debounce_seconds))
        self._mtx_unload_order = str(tape_settings.get("mtx_unload_order", "slot_drive")).lower()
        if self._mtx_unload_order not in ("drive_slot", "slot_drive"):
            self._mtx_unload_order = "slot_drive"
        erase_timeout = tape_settings.get("erase_timeout_seconds")
        if erase_timeout:
            try:
                self.command_runner.timeouts["mt_erase"] = int(erase_timeout)
            except (TypeError, ValueError):
                pass
        self._last_probe = None

    def _log_event(self, level: str, message: str, details: Optional[Dict[str, object]] = None) -> None:
        if self.db and level == 'error' and details and details.get('barcode'):
            try:
                self.db.increment_tape_error_count(details.get('barcode'))
            except Exception:
                pass

        if not self._event_logger:
            return
        payload = {
            "level": level,
            "message": message,
            "details": details or {},
            "timestamp": datetime.utcnow().isoformat() + "Z",
        }
        try:
            self._event_logger(payload)
        except Exception:
            return

    def _refresh_inventory_cache(self, reason: str) -> None:
        if self.drive_only_mode:
            return
        try:
            self._last_mtx_check = None
            inventory = self.scan_library(mode="fast")
            self._last_inventory = inventory
            self._last_inventory_at = time.time()
            self._log_event("info", "Library inventory refreshed", {"reason": reason, "count": len(inventory)})
        except Exception as exc:
            self._log_event("warning", "Library inventory refresh failed", {"reason": reason, "error": str(exc)})
        
    def initialize(self):
        """Initialize the tape library and verify connectivity"""
        self._resolve_devices()
        if not os.path.exists(self.device):
            raise HardwareError(f"Tape drive not found at {self.device}")
        
        # Check for changer - if not present, switch to drive-only mode
        if not self.changer or not os.path.exists(self.changer):
            self.drive_only_mode = True
            self._log_event("warning", "No tape library changer found - running in DRIVE-ONLY mode")
            self._log_event("info", f"Tape drive: {self.device}")
            self._log_event("info", "Manual tape changes will be required")
            self._set_base_state(LIBRARY_ONLINE if os.path.exists(self.device) else LIBRARY_OFFLINE)
            return
        
        
        # Library mode - test mtx status
        if self._check_library_status(force=True):
            self._log_event("info", f"Tape library initialized: {self.changer}")
            self.recover_state_on_startup()
        else:
            self._log_event("error", "Library changer not responding", {"error": str(self.library_error)})

    def recover_state_on_startup(self) -> None:
        """
        Sync internal state with physical reality after a fresh start.
        Crucial for recovering from power loss or crash where state.json is stale.
        """
        self._log_event("info", "Running startup state recovery...")
        
        # 1. Reset Stale 'BUSY' state
        # Since we just started, we cannot be running an operation yet.
        if self._busy_operations > 0:
            self._log_event("warning", f"Found stale BUSY count ({self._busy_operations}) in state. Reseting to 0.")
            self._busy_operations = 0
            
        # 2. Sync Drive Status (Reality Check) for every configured drive.
        drive_indices = sorted(self.drive_devices.keys()) or [self.drive_number]
        for drive_idx in drive_indices:
            try:
                status = self.get_drive_status(drive=drive_idx)  # Probes hardware (mtx status)

                real_tape = status.get('loaded_tape')
                real_in_use = status.get('in_use')

                cached_tape = self._get_mounted_tape(drive_idx)

                if real_tape != cached_tape:
                    self._log_event("warning", f"State Mismatch Detected on drive {drive_idx}! State says '{cached_tape}', Hardware says '{real_tape}'")

                    # Trust Hardware
                    self._set_mounted_tape(drive_idx, real_tape)

                    # If hardware says empty, ensure we aren't tracking it as mounted
                    if not real_in_use:
                        self._set_mounted_tape(drive_idx, None)

                    self._log_event("info", f"Drive {drive_idx} state synchronized with hardware reality.")

            except Exception as e:
                self._log_event("error", f"Failed to verify drive {drive_idx} status during recovery", {"error": str(e)})

        
    def is_online(self) -> bool:
        """Check if library is online and responding"""
        if self.drive_only_mode:
            # In drive-only mode, check if drive device exists
            return os.path.exists(self.device)
        return self._check_library_status()

    def get_library_state(self) -> str:
        if self._debounced_state == LIBRARY_OFFLINE:
            return LIBRARY_OFFLINE
        if self._busy_operations > 0:
            return LIBRARY_BUSY
        return self._debounced_state

    def is_busy(self) -> bool:
        return self._busy_operations > 0

    def get_library_error(self) -> Optional[str]:
        """Return last library error if available."""
        return self.library_error

    def get_last_probe(self) -> Optional[Dict[str, object]]:
        """Return last probe result if available."""
        return self._last_probe

    def safe_shutdown_cleanup(self) -> Dict[str, object]:
        """Best-effort cleanup on shutdown without blocking indefinitely."""
        results: Dict[str, Any] = {"attempted": [], "errors": []}
        for drive in sorted(self.drive_devices.keys()):
            try:
                current = self.get_current_tape(drive=drive)
                if not current:
                    continue
                if self._is_ltfs_mounted(drive=drive):
                    try:
                        self.unmount_ltfs(drive=drive)
                    except Exception as exc:
                        results["errors"].append(f"Drive {drive} unmount failed: {exc}")
                self.unload_tape(drive=drive)
                results["attempted"].append({"drive": drive, "action": "unload", "status": "ok"})
            except Exception as exc:
                results["errors"].append(f"Drive {drive} unload failed: {exc}")
        return results
    
    def is_drive_only(self) -> bool:
        """Check if running in drive-only mode (no changer)"""
        return self.drive_only_mode
    
    def set_manual_tape(self, barcode: str):
        """
        Set the barcode/name of manually inserted tape (drive-only mode).
        This should be called after the user physically inserts a tape.
        """
        self.manual_tape_barcode = barcode
        self._set_mounted_tape(0, barcode)

    def _set_mounted_tape(self, drive: int, barcode: Optional[str]):
        """Track mounted tape per drive."""
        self.mounted_tapes[drive] = barcode
        if drive == 0:
            self.mounted_tape = barcode

    def _get_mounted_tape(self, drive: int) -> Optional[str]:
        """Get mounted tape for a drive."""
        if drive == 0 and self.mounted_tape is not None:
            return self.mounted_tape
        return self.mounted_tapes.get(drive)

    def _get_mount_point(self, drive: int) -> str:
        """Get mount point for a drive."""
        if drive not in self.mount_points:
            # Use data_dir if available for hardened environments
            data_dir = os.environ.get('FOSSILSAFE_DATA_DIR', '/var/lib/fossilsafe')
            mnt_base = os.path.join(data_dir, 'mnt')
            self.mount_points[drive] = os.path.join(mnt_base, f'drive_{drive}')
        return self.mount_points[drive]

    def _get_device(self, drive: int) -> str:
        """Get device path for a drive."""
        return self.drive_devices.get(drive, self.device)

    def get_drive_device(self, drive: int = 0) -> str:
        """Return configured device path for the given drive."""
        return self._get_device(drive)

    def _get_device_sg(self, drive: int) -> Optional[str]:
        """Get SCSI generic device path for a drive."""
        # Check if we have a cached drive_sg
        if drive == 0 and self.drive_sg:
            return self.drive_sg
        
        # Try to resolve via sysfs if possible
        try:
            device_path = self._get_device(drive)
            if device_path:
                # Import here to avoid circular dependencies if any
                from backend.tape.devices import _scsi_tape_sg_path
                sg_path = _scsi_tape_sg_path(os.path.basename(device_path))
                if sg_path:
                    return sg_path
        except Exception:
            pass
            
        # Fallback to the primary drive_sg or the symlink
        return self.drive_sg or "/dev/fossilsafe-drive-sg"

    def _load_home_slots(self) -> None:
        tape_state = {}
        if isinstance(self._state, dict):
            tape_state = self._state.get("tape") if isinstance(self._state.get("tape"), dict) else {}
        raw = tape_state.get("home_slots") if isinstance(tape_state, dict) else {}
        if not isinstance(raw, dict):
            return
        for drive_key, entry in raw.items():
            try:
                drive = int(drive_key)
            except (TypeError, ValueError):
                continue
            if isinstance(entry, dict) and "slot" in entry:
                self._home_slots[drive] = {
                    "slot": entry.get("slot"),
                    "barcode": entry.get("barcode"),
                }

    def _persist_home_slots(self) -> None:
        try:
            state = load_state()
            tape_state = state.get("tape") if isinstance(state.get("tape"), dict) else {}
            tape_state["home_slots"] = {
                str(drive): {"slot": info.get("slot"), "barcode": info.get("barcode")}
                for drive, info in self._home_slots.items()
            }
            update_state({"tape": tape_state})
        except Exception:
            return

    def _remember_home_slot(self, drive: int, slot: int, barcode: Optional[str]) -> None:
        if slot is None:
            return
        self._home_slots[drive] = {"slot": slot, "barcode": barcode}
        self._persist_home_slots()

    def remember_home_slot(self, drive: int, slot: int, barcode: Optional[str]) -> None:
        """Record a drive's source slot for later unload."""
        self._remember_home_slot(drive, slot, barcode)

    def _clear_home_slot(self, drive: int) -> None:
        if drive in self._home_slots:
            self._home_slots.pop(drive, None)
            self._persist_home_slots()

    def _get_home_slot(self, drive: int, barcode: Optional[str]) -> Optional[int]:
        entry = self._home_slots.get(drive)
        if not entry:
            return None
        if barcode and entry.get("barcode") and entry.get("barcode") != barcode:
            return None
        return entry.get("slot")

    def _find_empty_slot(self) -> Optional[int]:
        try:
            result = self._run_mtx_command(['status'])
            if result.timed_out:
                return None
            for line in (result.stdout or "").splitlines():
                match = re.search(r'Storage Element (\d+):Empty', line)
                if match:
                    return int(match.group(1))
        except Exception:
            return None
        return None

    def _resolve_unload_slot(self, drive: int, barcode: Optional[str]) -> Optional[int]:
        home_slot = self._get_home_slot(drive, barcode)
        if home_slot is not None:
            return home_slot
        return self._find_empty_slot()
    def get_library_info(self):
        """Get library hardware information (cached)"""
        now = time.time()
        ttl = 60 # 1 minute cache
        
        # Return cache if valid
        if self._library_info_cache is not None and (now - self._last_library_info_at) < ttl:
            return self._library_info_cache
            
        # Check for active hardware-locking jobs or drive reservations to avoid blocking UI
        try:
            from backend.drive_reservations import drive_reservations
            lib_id = getattr(self, 'library_id', None) or 'default'
            if (self.is_busy() or drive_reservations.is_any_reserved(library_id=lib_id)) and self._library_info_cache is not None:
                return self._library_info_cache
        except Exception:
            pass
        if self.db:
            try:
                active = self.db.get_active_jobs()
                drive_busy = any(str(j.get('status') or '').lower() == 'running' for j in active)
                if not drive_busy and hasattr(self.db, 'get_active_restore_jobs'):
                    drive_busy = bool(self.db.get_active_restore_jobs())
                if drive_busy and self._library_info_cache is not None:
                    # Return stale cache instead of blocking for 10s during backup/restore
                    return self._library_info_cache
            except Exception:
                pass

            
        # Drive-only mode returns basic drive info
        if self.drive_only_mode:
            info = {
                'name': 'Standalone Tape Drive',
                'model': 'Unknown',
                'vendor': 'Unknown',
                'type': 'LTO',
                'drives': 1,
                'slots': 0,
                'device': self.device,
                'drive_device': self.device,
                'drive_only': True,
                'online': os.path.exists(self.device),
                'state': self.get_library_state()
            }
            
            # Try to read vendor/model from sysfs first (no privileges required), then fallback to sg_inq
            try:
                dev_node = os.path.basename(os.path.realpath(self.device))
                sys_dev = f"/sys/class/scsi_tape/{dev_node}/device"
                if os.path.isdir(sys_dev):
                    vendor_p = os.path.join(sys_dev, "vendor")
                    model_p = os.path.join(sys_dev, "model")
                    if os.path.exists(vendor_p):
                        with open(vendor_p, "r") as vf:
                            info['vendor'] = vf.read().strip() or info['vendor']
                    if os.path.exists(model_p):
                        with open(model_p, "r") as mf:
                            info['model'] = mf.read().strip() or info['model']
                    if info['vendor'] != 'Unknown' or info['model'] != 'Unknown':
                        info['name'] = f"{info['vendor']} {info['model']}".strip()
            except Exception:
                pass

            if info['vendor'] == 'Unknown' or info['model'] == 'Unknown':
                try:
                    sg_result = self.command_runner.run(
                        ['sg_inq', self.device],
                        name="sg_inquiry",
                        allow_retry=True,
                        lock=self._changer_lock
                    )
                    if sg_result.returncode == 0:
                        vendor_match = re.search(r'Vendor identification:\s*(.+)', sg_result.stdout)
                        product_match = re.search(r'Product identification:\s*(.+)', sg_result.stdout)
                        if vendor_match:
                            info['vendor'] = vendor_match.group(1).strip()
                        if product_match:
                            info['model'] = product_match.group(1).strip()
                        if vendor_match or product_match:
                            info['name'] = f"{info['vendor']} {info['model']}".strip()
                except Exception:
                    pass
            
            # Add encryption status
            info['encryption'] = self.get_encryption_status(0)
            self._library_info_cache = info
            self._last_library_info_at = now
            return info
        
        # Library mode
        try:
            result = self._run_mtx_command(['status'])
            if getattr(result, "timed_out", False):
                raise HardwareCommunicationError("mtx status timed out")
            output = result.stdout
            
            # Parse library info from mtx status
            info = {
                'name': 'Tape Library',
                'model': 'Unknown',
                'vendor': 'Unknown',
                'type': 'LTO',
                'drives': 1,
                'slots': 0,
                'device': self.changer,
                'drive_device': self.device,
                'drive_only': False,
                'state': self.get_library_state()
            }
            
            # Count slots from mtx output
            slot_count = len(re.findall(r'Storage Element \d+:', output, re.I))
            drive_count = len(re.findall(r'Data Transfer Element \d+:', output, re.I))
            mailslot_count = len(re.findall(r'(?:Import/Export|Mail) Element \d+|Storage Element \d+ IMPORT/EXPORT', output, re.I))
            
            # Fetch mail slot configurations
            prefs = getattr(self, '_config', {}).get('preferences', {})
            ms_enabled = str(prefs.get('mail_slot_enabled', 'true')).lower() == 'true'
            ms_auto = str(prefs.get('mail_slot_auto_detect', 'true')).lower() == 'true'
            ms_manual = int(prefs.get('mail_slot_manual_index', 0))

            info['slots'] = slot_count
            info['drives'] = max(1, drive_count)
            info['mailslot_count'] = mailslot_count
            
            # Mailslot is "enabled" if toggle is on AND (it's auto-detected OR manually set)
            info['mailslot_enabled'] = ms_enabled and (
                (ms_auto and mailslot_count > 0) or 
                (not ms_auto and ms_manual > 0)
            )
            
            # Try to get model from sg_inq
            try:
                sg_result = self.command_runner.run(
                    ['sg_inq', self.changer],
                    name="sg_inq",
                    allow_retry=True,
                    lock=self._changer_lock
                )
                if sg_result.returncode == 0:
                    # Parse vendor/product
                    vendor_match = re.search(r'Vendor identification:\s*(.+)', sg_result.stdout)
                    product_match = re.search(r'Product identification:\s*(.+)', sg_result.stdout)
                    
                    if vendor_match:
                        info['vendor'] = vendor_match.group(1).strip()
                    if product_match:
                        info['model'] = product_match.group(1).strip()
                    if vendor_match and product_match:
                        info['name'] = f"{info['vendor']} {info['model']}"
            except Exception:
                pass
            
            # Add encryption status for default drive
            info['encryption'] = self.get_encryption_status(self.drive_number)
            
            self._library_info_cache = info
            self._last_library_info_at = now
            return info
        except Exception as e:
            return {
                'name': 'Tape Library',
                'model': 'Unknown',
                'vendor': 'Unknown',
                'type': 'LTO',
                'drives': 1,
                'slots': 0,
                'error': str(e)
            }
    
    def get_drive_status(self, drive: int = 0) -> Dict:
        """Get current drive status"""
        if self.drive_only_mode:
            dev_path = self._get_device(drive)
            from backend.utils.privileged import priv_cmd
            res = self.command_runner.run(
                priv_cmd('mt', [dev_path, 'status'], ['sudo', '-n', 'mt', '-f', dev_path, 'status']),
                timeout=10,
                name="mt_status",
                allow_retry=False,
            )
            err_text = f"{res.stderr or ''}\n{res.stdout or ''}".lower()
            if res.returncode != 0 and "busy" in err_text:
                loaded_bc = self._get_mounted_tape(drive)
                return {
                    'available': os.path.exists(dev_path),
                    'in_use': True,
                    'loaded_tape': loaded_bc,
                    'current_tape': loaded_bc,
                    'drive_number': drive,
                    'source_slot': None,
                    'status': 'busy',
                    'device_busy': True,
                }
            has_medium = res.returncode == 0 and parse_mt_medium_present(res.stdout or "")
            loaded_bc = self._get_mounted_tape(drive) if has_medium else None
            return {
                'available': os.path.exists(dev_path),
                'in_use': has_medium,
                'loaded_tape': loaded_bc,
                'current_tape': loaded_bc,
                'drive_number': drive,
                'source_slot': None,
                'status': 'in_use' if has_medium else 'idle',
            }
        try:
            target_drive = self.drive_number if drive == 0 else drive
            result = self._run_mtx_command(['status'])
            if getattr(result, "timed_out", False):
                return {
                    'available': False,
                    'in_use': False,
                    'error': 'mtx status timed out'
                }
            output = result.stdout
            
            status = {
                'available': True,
                'in_use': False,
                'loaded_tape': None,
                'current_tape': None,
                'drive_number': target_drive,
                'source_slot': None,
                'status': 'idle',
            }
            
            drive_pattern = re.compile(
                r'Data Transfer Element (\d+):(Full|Empty)'
                r'(?:\s*\(Storage Element (\d+) Loaded\))?'
                r'(?:\s*:?VolumeTag\s*=\s*(\w+))?',
                re.IGNORECASE,
            )
            for line in output.split('\n'):
                drive_match = drive_pattern.search(line)
                if not drive_match:
                    continue
                drive_num = int(drive_match.group(1))
                if drive_num != target_drive:
                    continue
                is_full = drive_match.group(2) == 'Full'
                source_slot = int(drive_match.group(3)) if drive_match.group(3) else None
                barcode = drive_match.group(4) if drive_match.group(4) else None
                status['source_slot'] = source_slot
                if is_full:
                    status['loaded_tape'] = barcode
                    status['current_tape'] = barcode
                    status['in_use'] = True
                    status['status'] = 'in_use'
                break
            
            return status
        except Exception as e:
            return {
                'available': False,
                'in_use': False,
                'error': str(e)
            }

    def get_current_tape(self, drive: int = 0) -> Optional[Dict]:
        """Get the currently loaded tape barcode, if any."""
        if self.drive_only_mode:
            mounted = self._get_mounted_tape(drive)
            if mounted:
                return {'barcode': mounted, 'drive_only': True, 'drive': drive}
            return None

        status = self.get_drive_status(drive=drive)
        if status and status.get('in_use'):
            barcode = status.get('loaded_tape') or status.get('current_tape') or self._get_mounted_tape(drive)
            return {
                'barcode': barcode,
                'drive': drive,
                'source_slot': status.get('source_slot'),
                'drive_only': False,
            }
        return None
    
    def scan_barcodes(self) -> List[Dict]:
        """
        Scan library for tape barcodes using barcode reader
        Returns list of tapes with their barcode, slot, and status
        """
        return self.scan_library(mode="deep")

    def _log_scan_command(self, result: CommandResult, inventory_requested: bool, operation: str) -> None:
        self._log_event(
            "info",
            "Library scan command",
            {
                "command": result.command,
                "duration": result.duration,
                "inventory_requested": inventory_requested,
                "operation": operation,
            },
        )

    def _scan_status_only(self, inventory_requested: bool) -> List[Dict]:
        result = self._run_mtx_command(['status'])
        self._log_scan_command(result, inventory_requested=inventory_requested, operation="status")
        if getattr(result, "timed_out", False):
            raise HardwareCommunicationError("mtx status timed out")
        return self._parse_mtx_status(result.stdout)

    def scan_library(self, mode: str = "deep") -> List[Dict]:
        """
        Scan library inventory.

        Modes:
            - "fast": status only
            - "deep": inventory + status
        """
        mode = (mode or "deep").lower()
        if mode not in ("fast", "deep"):
            mode = "deep"

        if self.drive_only_mode:
            if not self.manual_tape_barcode:
                return []
            from backend.utils.validation import infer_lto_generation
            gen, _cap = infer_lto_generation(self.manual_tape_barcode)
            in_drive = self._get_mounted_tape(0) == self.manual_tape_barcode
            return [{
                'barcode': self.manual_tape_barcode,
                'generation': gen,
                'slot': None,
                'status': 'available',
                'location_type': 'drive' if in_drive else 'slot',
                'drive_index': 0 if in_drive else None,
            }]

        try:
            inventory_requested = mode == "deep"
            if mode == "fast":
                return self._scan_status_only(inventory_requested=False)

            inventory_result = self._run_mtx_command(['inventory'])
            self._log_scan_command(inventory_result, inventory_requested=True, operation="inventory")
            if getattr(inventory_result, "timed_out", False):
                raise HardwareCommunicationError("mtx inventory timed out")

            return self._scan_status_only(inventory_requested=True)
        except Exception as e:
            raise HardwareError(f"Failed to scan barcodes: {e}")

    @staticmethod
    def _barcodes_match(expected: Optional[str], detected: Optional[str]) -> bool:
        """Compare barcodes cleanly, allowing 6-char LTFS volume serials to match full labels."""
        if not expected or not detected:
            return False
        exp = expected.strip().upper()
        det = detected.strip().upper()
        if exp == det:
            return True
        if len(det) == 6 and len(exp) > 6 and exp.startswith(det):
            return True
        if len(exp) == 6 and len(det) > 6 and det.startswith(exp):
            return True
        return False

    def _get_drive_barcode(self, device: str) -> Optional[str]:
        """
        Attempt to read barcode from tape drive via tapeinfo and MAM (sg_read_attr).
        Returns None if not supported or not found.
        """
        target_sg = None
        if device:
            try:
                from backend.tape.devices import _scsi_tape_sg_path
                target_sg = _scsi_tape_sg_path(os.path.basename(os.path.realpath(device)))
            except Exception:
                target_sg = None
        if not target_sg:
            if not device or device == self.device:
                target_sg = self._get_device_sg(0) or device
            else:
                target_sg = device
        from backend.utils.privileged import priv_cmd
        try:
            result = self.command_runner.run(
                priv_cmd('tapeinfo', [target_sg], ['sudo', '-n', 'tapeinfo', '-f', target_sg]),
                name="tapeinfo",
                allow_retry=True,
                timeout=30
            )
            if result.returncode == 0 and result.stdout:
                match = re.search(r'Barcode:\s+(\S+)', result.stdout)
                if match:
                    return match.group(1).strip()
        except Exception:
            pass

        # Fallback: query Cartridge Memory (MAM) attributes with retry for post-load settling
        for attempt in range(3):
            try:
                mam_res = self.command_runner.run(
                    priv_cmd('sg', ['read-attr', target_sg], ['sudo', '-n', 'sg_read_attr', target_sg]),
                    name="sg_read_attr",
                    allow_retry=False,
                    timeout=15,
                )
                if mam_res.returncode == 0 and mam_res.stdout:
                    text_label = re.search(r'User medium text label:\s*(\S+)', mam_res.stdout, re.I)
                    if text_label:
                        return text_label.group(1).strip()
                    mam_bc = re.search(r'Barcode:\s*(\S+)', mam_res.stdout, re.I)
                    if mam_bc:
                        return mam_bc.group(1).strip()
                    return None
                err = (mam_res.stderr or mam_res.stdout or '').lower()
                if ('medium or hardware error' in err or 'not ready' in err) and attempt < 2:
                    time.sleep(5)
                    continue
                break
            except Exception:
                break
        return None
    
    def inventory(self) -> List[Dict]:
        """
        Get complete inventory of tapes in library
        Alias for scan_barcodes for compatibility
        """
        return self.scan_barcodes()

    def inventory_may_have_changed(self) -> bool:
        """Best-effort indicator for library inventory changes."""
        if self.drive_only_mode:
            return False
        return self.get_library_state() != LIBRARY_BUSY
    
    def poll_tape_alerts(self, drive: int = 0) -> List[Dict]:
        """Poll for TapeAlerts on a specific drive and persist to DB if found."""
        target_sg = self._get_device_sg(drive)
        if not target_sg:
            return []

        barcode = self._get_mounted_tape(drive)
        if not barcode:
            # Try to get it from hardware if state is empty
            barcode = self._get_drive_barcode(self._get_device(drive))

        alerts = get_tape_alerts(target_sg)
        drive_path = self._get_device(drive)
        if alerts and self.db and barcode:
            for alert in alerts:
                self.db.add_tape_alert(barcode, alert, drive_id=drive_path)
                if alert.get('severity') == 'critical':
                    self._log_event("error", f"CRITICAL TAPE ALERT [{barcode}]: {alert['name']}", {"barcode": barcode, "alert": alert})
                elif alert.get('severity') == 'warning':
                    self._log_event("warning", f"Tape Alert [{barcode}]: {alert['name']}", {"barcode": barcode, "alert": alert})
                
                if self.webhook_service:
                    self.webhook_service.trigger_event("TAPE_ALERT", {
                        "barcode": barcode,
                        "alert_code": alert.get('code'),
                        "severity": alert.get('severity'),
                        "description": alert.get('name')
                    })
        
        return alerts

    def _medium_present(self, drive: int = 0) -> bool:
        """Check whether an ONLINE medium is seated in the drive."""
        dev_path = self._get_device(drive)
        from backend.utils.privileged import priv_cmd
        for attempt in range(4):
            res = self.command_runner.run(
                priv_cmd('mt', [dev_path, 'status'], ['sudo', '-n', 'mt', '-f', dev_path, 'status']),
                timeout=10,
                name="mt_status",
                allow_retry=False,
            )
            if res.returncode == 0:
                return parse_mt_medium_present(res.stdout or "")
            err_text = f"{res.stderr or ''}\n{res.stdout or ''}".lower()
            if "busy" not in err_text:
                return False
            if self._is_ltfs_mounted(drive=drive):
                return True
            if attempt < 3:
                time.sleep(0.5)
        return False

    def should_eject_after_job(self) -> bool:
        """Return whether end-of-job cleanup should eject media in the current mode."""
        if not self.drive_only_mode:
            return True
        cfg = getattr(self, '_config', None) or {}
        tape_cfg = cfg.get('tape', {}) if isinstance(cfg, dict) else {}
        val = tape_cfg.get('drive_only_eject_after_job', True) if isinstance(tape_cfg, dict) else True
        if isinstance(val, str):
            return val.strip().lower() not in ('0', 'false', 'no', 'off')
        return bool(val)

    @staticmethod
    def _is_ltfsck_consistent(result) -> bool:
        """Return True when ltfsck succeeded or exited 1 after confirming volume consistency."""
        if result.returncode == 0:
            return True
        if result.returncode == 1:
            combined = f"{result.stdout or ''}\n{result.stderr or ''}".lower()
            if "volume is consistent" in combined and "inconsistent" not in combined and "failed" not in combined:
                return True
        return False

    def ensure_medium_loaded(self, drive: int = 0) -> bool:
        """Load a cartridge sitting unloaded in the standalone drive bay."""
        if not self.drive_only_mode:
            return True
        if self._medium_present(drive):
            return True
        dev_path = self._get_device(drive)
        from backend.utils.privileged import priv_cmd
        res = self.command_runner.run(
            priv_cmd('mt', [dev_path, 'load'], ['sudo', '-n', 'mt', '-f', dev_path, 'load']),
            timeout=120,
            name="mt_load",
            allow_retry=False,
        )
        return res.returncode == 0 and self._medium_present(drive)

    def _release_block_key(self, drive: int) -> str:
        lib_id = getattr(self, "library_id", None) or "default"
        return str(int(drive)) if lib_id == "default" else f"{lib_id}:{int(drive)}"

    def _get_drive_release_block(self, drive: int) -> Optional[Dict]:
        key = self._release_block_key(drive)
        legacy_key = str(int(drive))
        state_blocks = getattr(self, "_state", None)
        if isinstance(state_blocks, dict):
            blocks = state_blocks.get("drive_release_blocked") or {}
            blocked = blocks.get(key) or (blocks.get(legacy_key) if key == legacy_key else None)
            if isinstance(blocked, dict):
                return blocked
        try:
            persisted = (load_state() or {}).get("drive_release_blocked") or {}
            blocked = persisted.get(key) or (persisted.get(legacy_key) if key == legacy_key else None)
            if isinstance(blocked, dict):
                return blocked
        except Exception:
            pass
        return None

    def _latch_drive_release_block(
        self,
        drive: int,
        barcode: Optional[str],
        last_step: str,
        error: str,
        next_action: str,
    ) -> Dict:
        key = self._release_block_key(drive)
        entry = {
            "drive": int(drive),
            "library_id": getattr(self, "library_id", None) or "default",
            "barcode": barcode,
            "last_confirmed_step": last_step,
            "error": str(error),
            "next_action": next_action,
            "timestamp": datetime.utcnow().isoformat() + "Z",
        }
        if not isinstance(getattr(self, "_state", None), dict):
            self._state = {}
        self._state.setdefault("drive_release_blocked", {})[key] = entry
        try:
            cur = (load_state() or {}).get("drive_release_blocked") or {}
            cur[key] = entry
            update_state({"drive_release_blocked": cur})
        except Exception as exc:
            logger.warning(f"Could not persist drive release block to state file: {exc}")
        self._set_base_state(LIBRARY_DEGRADED, error=f"Drive {drive} release unresolved ({last_step}): {error}")
        self._log_event(
            "error",
            f"DRIVE_RELEASE_BLOCKED: drive={drive} barcode={barcode} last_step={last_step}: {error}. Next action: {next_action}",
        )
        return entry

    def get_drive_release_blocks(self) -> Dict[str, Dict]:
        """Return active unresolved LTFS/drive release blocks keyed by drive index."""
        combined: Dict[str, Dict] = {}
        try:
            persisted = (load_state() or {}).get("drive_release_blocked")
            if isinstance(persisted, dict):
                for k, v in persisted.items():
                    if isinstance(v, dict):
                        combined[str(k)] = dict(v)
        except Exception as exc:
            logger.warning(f"Failed reading persisted drive release blocks: {exc}")
        state_blocks = getattr(self, "_state", None)
        if isinstance(state_blocks, dict):
            in_mem = state_blocks.get("drive_release_blocked")
            if isinstance(in_mem, dict):
                for k, v in in_mem.items():
                    if isinstance(v, dict):
                        combined[str(k)] = dict(v)
        return combined

    def reconcile_and_clear_drive_block(
        self,
        drive: int = 0,
        expected_barcode: Optional[str] = None,
    ) -> Tuple[bool, str]:
        """Re-verify OS/daemon/device release, drive identity, and inventory before clearing a latched drive block."""
        try:
            drive_idx = int(drive)
        except (TypeError, ValueError):
            return False, f"Invalid drive index: {drive!r}"
        if drive_idx < 0:
            return False, f"Invalid drive index: {drive_idx}"

        key = str(drive_idx)
        blocked_entry = self._get_drive_release_block(drive_idx)
        mount_point = self._get_mount_point(drive_idx)
        dev_path = self._get_device(drive_idx)
        sg_dev = self._get_device_sg(drive_idx)
        devices = [dev_path, sg_dev]

        if not (dev_path or sg_dev):
            return False, f"Drive {drive_idx} has no configured device path; verify device identity before clearing block"
        if not self.drive_only_mode and self.changer and dev_path == self.changer:
            return False, f"Drive {drive_idx} device path collides with changer {self.changer}; aborting block clear"
        if self.changer and os.path.exists(self.changer):
            if dev_path and not os.path.exists(dev_path):
                return False, f"Configured drive device {dev_path} does not exist; verify drive identity before clearing block"
            if sg_dev and not os.path.exists(sg_dev):
                return False, f"Configured generic SCSI drive node {sg_dev} does not exist; verify drive identity"

        released, step, detail = verify_ltfs_device_release(
            mount_point,
            devices,
            timeout=10,
            is_mounted_fn=lambda: self._is_ltfs_mounted(drive=drive_idx, mount_point=mount_point),
            proc_root=getattr(self, '_proc_root', '/proc'),
            fuser_bin=getattr(self, '_fuser_bin', None),
            require_fuser=bool(getattr(self, '_require_fuser', False)),
        )
        if not released:
            return False, f"Cannot clear block on drive {drive_idx} (last step={step}): {detail}"

        recorded_barcode = blocked_entry.get("barcode") if isinstance(blocked_entry, dict) else None
        expected = (expected_barcode or recorded_barcode or "").strip() or None

        if not self.drive_only_mode:
            try:
                self._refresh_inventory_cache("reconcile")
            except Exception as exc:
                return False, f"Inventory reconciliation failed for drive {drive_idx}: {exc}"
            status = self.get_drive_status(drive=drive_idx)
            if status.get("error"):
                return False, f"Drive {drive_idx} status inspection failed: {status.get('error')}"
            if status.get("in_use"):
                loaded_tape = status.get("loaded_tape")
                if not loaded_tape:
                    return False, (
                        f"Drive {drive_idx} still holds an unidentified cartridge "
                        f"(source slot={status.get('source_slot')}); verify changer inventory before clearing block"
                    )
                if expected and loaded_tape != expected:
                    return False, (
                        f"Drive {drive_idx} holds cartridge {loaded_tape}, expected {expected}; "
                        f"resolve inventory mismatch before clearing block"
                    )
            elif expected_barcode:
                try:
                    barcodes = {t.get("barcode") for t in self.scan_barcodes() if t.get("barcode")}
                except Exception as exc:
                    return False, f"Changer inventory check failed for {expected_barcode}: {exc}"
                if barcodes and expected_barcode not in barcodes:
                    return False, f"Expected cartridge {expected_barcode} not present in drive or library slots during reconciliation"
        else:
            if expected_barcode:
                status = self.get_drive_status(drive=drive_idx)
                if status.get("in_use") and status.get("loaded_tape") and status.get("loaded_tape") != expected_barcode:
                    return False, f"Drive {drive_idx} holds {status.get('loaded_tape')}, expected {expected_barcode}"

        try:
            state = load_state() or {}
            cur = state.get("drive_release_blocked")
            if isinstance(cur, dict) and key in cur:
                cur.pop(key, None)
                if not cur:
                    state.pop("drive_release_blocked", None)
                else:
                    state["drive_release_blocked"] = cur
                save_state(state)
        except Exception as exc:
            return False, f"Failed to clear persisted drive release block for drive {drive_idx}: {exc}"

        if isinstance(getattr(self, "_state", None), dict):
            (self._state.get("drive_release_blocked") or {}).pop(key, None)
        if getattr(self, "_base_library_state", None) == LIBRARY_DEGRADED and not self.get_drive_release_blocks():
            self._set_base_state(LIBRARY_ONLINE)
        self._log_event("info", f"Drive {drive_idx} release block reconciled and cleared (expected={expected})")
        return True, f"Drive {drive_idx} reconciled and release block cleared"

    def load_tape(self, barcode: str, drive: int = 0) -> bool:
        if cleaning_cartridge(barcode, getattr(self, "db", None)):
            raise TapeLoadError("Cleaning media are reserved for drive cleaning")
        return self._load_cartridge(barcode, drive)

    def _load_cartridge(self, barcode: str, drive: int = 0) -> bool:
        """
        Load a tape from slot into drive
        
        In drive-only mode, this verifies that a tape is inserted and matches barcode.
        
        Args:
            barcode: Tape barcode (e.g., '000001L6')
            drive: Drive number (default 0)
        """
        blocked = self._get_drive_release_block(drive)
        if blocked:
            raise TapeLoadError(
                f"Drive {drive} has an unresolved LTFS release warning (last step={blocked.get('last_confirmed_step')}): "
                f"{blocked.get('error')}. {blocked.get('next_action')}"
            )
        # Drive-only mode: verify against hardware
        if self.drive_only_mode:
            self._log_event("info", f"Drive-only mode: Verifying tape '{barcode}' in drive")
            if not self._medium_present(drive):
                if not self.ensure_medium_loaded(drive):
                    raise TapeLoadError(f"No usable cartridge in drive: insert {barcode}")

            detected_barcode = self._get_drive_barcode(self._get_device(drive))

            if detected_barcode:
                if not self._barcodes_match(barcode, detected_barcode):
                    self._log_event("warning", f"Barcode mismatch! Hardware reports '{detected_barcode}', requested '{barcode}'")
                    raise TapeLoadError(f"Barcode mismatch: Drive reports {detected_barcode}, but you requested {barcode}")
                self._log_event("info", f"Barcode verified: {detected_barcode}")
            else:
                self._log_event("warning", "MAM barcode unavailable on present online medium; deferring verification to LTFS mount")

            self.manual_tape_barcode = barcode
            self._set_mounted_tape(drive, barcode)
            if hasattr(self, '_release_verified_at'):
                self._release_verified_at.pop(drive, None)
            if self.db:
                try:
                    if hasattr(self.db, 'update_tape_inventory'):
                        from backend.utils.validation import infer_lto_generation
                        gen, _cap = infer_lto_generation(barcode)
                        self.db.update_tape_inventory([{
                            'barcode': barcode,
                            'generation': gen,
                            'slot': None,
                            'status': 'available',
                            'location_type': 'drive',
                            'drive_index': drive,
                            'library_id': getattr(self, 'library_id', None),
                        }])
                    if hasattr(self.db, 'increment_tape_mount_count'):
                        self.db.increment_tape_mount_count(barcode)
                except Exception as e:
                    self._log_event("warning", "Failed to update tape mount metadata", {"error": str(e)})
            return True
        
        # Library mode: use changer to load tape
        try:
            # Poll alerts for whatever was in the drive BEFORE loading new tape
            self.poll_tape_alerts(drive)
            
            self._refresh_inventory_cache("pre-load")
            status = self.get_drive_status(drive=drive)
            if status.get('in_use'):
                loaded_barcode = status.get('loaded_tape')
                if loaded_barcode == barcode:
                    self._set_mounted_tape(drive, barcode)
                    if status.get('source_slot') is not None:
                        self._remember_home_slot(drive, status.get('source_slot'), barcode)
                    return True
                if loaded_barcode or status.get('source_slot') is not None:
                    self._log_event("info", f"Drive {drive} is full; unloading before loading {barcode}")
                self.unload_tape(drive)
            # Find slot number for barcode
            tapes = self.scan_barcodes()
            slot = None
            for tape in tapes:
                if tape['barcode'] == barcode:
                    slot = tape['slot']
                    break
            
            if slot is None:
                raise TapeLoadError(f"Tape {barcode} not found in library")
            
            # Unload current tape if any
            if self._get_mounted_tape(drive):
                self.unload_tape(drive)
            
            # Load the tape
            self._log_event("info", f"Loading tape {barcode} from slot {slot} into drive {drive}")
            self._enter_busy()
            success = False
            error = None
            try:
                result = self._run_mtx_command(['load', str(slot), str(drive)])
                if result.timed_out:
                    if self._confirm_drive_loaded(barcode, drive):
                        self._set_mounted_tape(drive, barcode)
                        self._remember_home_slot(drive, slot, barcode)
                        success = True
                        return True
                    error = "Load timed out; drive state unknown"
                    raise TapeLoadError("Load timed out and drive state could not be confirmed")
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                    error = f"mtx load failed: {detail}"
                    raise TapeLoadError(error)
                
                self._set_mounted_tape(drive, barcode)
                self._remember_home_slot(drive, slot, barcode)
                success = True
                
                if self.db:
                    try:
                        self.db.increment_tape_mount_count(barcode)
                    except Exception as e:
                        self._log_event("warning", "Failed to increment tape mount count", {"error": str(e)})

                return True
            except Exception as e:
                error = error or str(e)
                raise
            finally:
                self._exit_busy(success=success, error=error)
                self._refresh_inventory_cache("load")

        except Exception as e:
            raise TapeLoadError(f"Failed to load tape {barcode}: {e}")
        return False
    
    def unload_tape(self, drive: int = 0, dest_slot: Optional[int] = None, eject: Optional[bool] = None) -> bool:
        """
        Unload tape from drive back to its slot after confirming full LTFS release.

        In drive-only mode, clears state after confirming eject/release unless eject=False
        is passed to unmount and unlock the cartridge while keeping it seated.
        """
        blocked = self._get_drive_release_block(drive)
        if blocked:
            raise TapeUnloadError(
                f"Drive {drive} release is unresolved (last step={blocked.get('last_confirmed_step')}): "
                f"{blocked.get('error')}. {blocked.get('next_action')}"
            )

        try:
            mounted = self._get_mounted_tape(drive)
            drive_has_tape = bool(mounted)
            if not self.drive_only_mode and not drive_has_tape:
                self._refresh_inventory_cache("pre-unload")
                status = self.get_drive_status(drive=drive)
                drive_has_tape = bool(status.get('in_use'))
                if status.get('in_use') and mounted is None:
                    mounted = status.get('loaded_tape')
                if status.get('source_slot') is not None:
                    self._remember_home_slot(drive, status.get('source_slot'), mounted)
            if not drive_has_tape:
                self._log_event("info", "No tape currently loaded")
                return True

            # Skip duplicate release verification only immediately after a verified unmount_ltfs.
            verified_map = getattr(self, '_release_verified_at', None)
            verified_at = verified_map.get(drive) if isinstance(verified_map, dict) else None
            already_released = (
                verified_at is not None
                and (time.monotonic() - verified_at) < 15.0
                and not self._is_ltfs_mounted(drive=drive)
            )
            if not already_released:
                self.unmount_ltfs(drive=drive)
            if isinstance(verified_map, dict):
                verified_map.pop(drive, None)

            # Drive-only mode: clear LTFS media removal prevention lock then optionally take drive offline
            if self.drive_only_mode:
                sg_dev = self._get_device_sg(drive)
                dev_path = self._get_device(drive)
                from backend.utils.privileged import priv_cmd
                if sg_dev:
                    self.command_runner.run(
                        priv_cmd('sg', ['prevent-allow', sg_dev], ['sudo', '-n', 'sg_prevent', '--allow', sg_dev]),
                        timeout=15,
                        name="sg_prevent_allow",
                        allow_retry=False,
                    )
                if eject is False:
                    self.manual_tape_barcode = mounted
                    self._log_event(
                        "info",
                        f"Tape '{mounted}' unmounted and unlocked in drive {drive} (left loaded for reuse).",
                    )
                    return True
                off_res = self.command_runner.run(
                    priv_cmd('mt', [dev_path, 'offline'], ['sudo', '-n', 'mt', '-f', dev_path, 'offline']),
                    timeout=120,
                    name="mt_offline",
                    allow_retry=False,
                )
                if off_res.returncode != 0:
                    err_txt = (off_res.stderr or off_res.stdout or f"rc={off_res.returncode}").strip()
                    self._latch_drive_release_block(
                        drive,
                        mounted,
                        "device_release",
                        f"Failed to eject drive {drive}: {err_txt}",
                        f"Confirm LTFS exited and inspect drive {drive} manually before removing {mounted} and clearing maintenance block.",
                    )
                    raise TapeUnloadError(f"Failed to eject drive {drive}: {err_txt}")
                self._set_mounted_tape(drive, None)
                self.manual_tape_barcode = None
                self._log_event("info", f"Tape '{mounted}' unloaded in drive {drive}. Remove cartridge manually when ready.")
                return True

            # Library mode: confirm target slot and send eject before robotic unload
            home_slot = self._get_home_slot(drive, mounted)
            unload_slot = dest_slot if dest_slot is not None else self._resolve_unload_slot(drive, mounted)
            if unload_slot is None:
                self._latch_drive_release_block(
                    drive,
                    mounted,
                    "device_release",
                    "No available home or empty slot found to unload tape",
                    f"Reconcile changer inventory and free a storage slot before unloading {mounted}.",
                )
                raise TapeUnloadError("No available slot found to unload tape")
            if home_slot is None:
                self._log_event("warning", f"Home slot unknown for {mounted}; unloading to slot {unload_slot}")

            device_path = self._get_device(drive)
            if device_path and (os.path.exists(device_path) or getattr(self, '_require_mt_offline_check', False)):
                self._log_event("info", f"Sending offline/eject command to drive {drive}")
                mt_success = False
                mt_last_err = "mt offline did not succeed"
                mt_deadline = time.monotonic() + float(getattr(self, '_mt_offline_timeout', 300))
                from backend.utils.privileged import priv_cmd
                while time.monotonic() < mt_deadline:
                    try:
                        res = self.command_runner.run(
                            priv_cmd('mt', [device_path, 'offline'], ['sudo', '-n', 'mt', '-f', device_path, 'offline']),
                            name="mt_offline",
                        )
                        if res.returncode == 0:
                            mt_success = True
                            break
                        mt_last_err = (res.stderr or res.stdout or f"rc={res.returncode}").strip()
                    except Exception as mt_err:
                        mt_last_err = str(mt_err)
                        if "Input/output error" not in mt_last_err and "Device or resource busy" not in mt_last_err:
                            break
                    remaining = mt_deadline - time.monotonic()
                    if remaining <= 0:
                        break
                    time.sleep(min(5.0, remaining))

                if not mt_success:
                    self._latch_drive_release_block(
                        drive,
                        mounted,
                        "device_release",
                        f"Drive offline/eject did not complete before unload ({mt_last_err})",
                        f"Do NOT force robotic unload while drive may still hold media lock; verify drive {drive} state and reconcile inventory.",
                    )
                    raise TapeUnloadError(f"Drive {drive} offline/eject failed ({mt_last_err}); refusing unsafe robotic unload")
                time.sleep(2)

            self._log_event("info", f"Unloading tape from drive {drive} to slot {unload_slot}")
            self._enter_busy()
            success = False
            error = None
            try:
                command = self.build_unload_command(drive, unload_slot)
                self._log_event("info", "Running mtx unload", {"command": command, "drive": drive, "slot": unload_slot})
                result = self._run_mtx_command(command)
                if result.timed_out:
                    if self._confirm_drive_unloaded(drive):
                        self._set_mounted_tape(drive, None)
                        self._clear_home_slot(drive)
                        success = True
                        self.poll_tape_alerts(drive)
                        return True
                    error = "Unload timed out; drive state unknown"
                    raise TapeUnloadError("Unload timed out and drive state could not be confirmed")
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                    error = f"mtx unload failed: {detail}"
                    raise TapeUnloadError(error)

                self._set_mounted_tape(drive, None)
                self._clear_home_slot(drive)
                success = True
                self.poll_tape_alerts(drive)
                return True
            except Exception as e:
                error = error or str(e)
                raise
            finally:
                self._exit_busy(success=success, error=error)
                self._refresh_inventory_cache("unload")

        except TapeUnloadError:
            raise
        except Exception as e:
            raise TapeUnloadError(f"Failed to unload tape: {e}")

    def force_unload(self, drive: int = 0, dest_slot: Optional[int] = None) -> bool:
        """Alias for force_unload_tape."""
        return self.force_unload_tape(drive=drive, dest_slot=dest_slot)

    def force_unload_tape(self, drive: int = 0, dest_slot: Optional[int] = None) -> bool:
        """
        Force unload tape from drive and clear local state.

        This is intended for recovery when the controller believes the library
        is degraded or the mounted tape state is out of sync.
        """
        errors = []
        mounted = self._get_mounted_tape(drive)
        try:
            if self._is_ltfs_mounted(drive=drive):
                self.unmount_ltfs(drive=drive)
        except Exception as e:
            errors.append(f"unmount failed: {e}")

        if self.drive_only_mode:
            if mounted:
                self._log_event("info", f"Drive-only mode: Please remove tape '{mounted}' from drive")
            self._set_mounted_tape(drive, None)
            self.manual_tape_barcode = None
            if errors:
                raise Exception("; ".join(errors))
            return True

        unload_slot = dest_slot if dest_slot is not None else self._resolve_unload_slot(drive, mounted)
        if unload_slot is None:
            errors.append("No available slot found to unload tape")
            raise Exception("; ".join(errors))
        self._log_event("warning", f"Force unloading tape from drive {drive} to slot {unload_slot}")
        self._enter_busy()
        try:
            command = self.build_unload_command(drive, unload_slot)
            self._log_event("warning", "Running mtx force unload", {"command": command, "drive": drive, "slot": unload_slot})
            result = self._run_mtx_command(command)
            if result.timed_out and not self._confirm_drive_unloaded(drive):
                errors.append("Unload timed out; drive state unknown")
            elif not result.timed_out and result.returncode != 0:
                detail = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                errors.append(f"mtx force unload failed: {detail}")
            if not errors:
                self._set_mounted_tape(drive, None)
                self._clear_home_slot(drive)
                return True
            raise Exception("; ".join(errors))
        except Exception as e:
            raise TapeUnloadError(f"Force unload failed: {e}")
        finally:
            self._exit_busy(success=not errors, error="; ".join(errors) if errors else None)
            self._refresh_inventory_cache("force_unload")
        return False

    def move_tape(self, source: Dict[str, int], destination: Dict[str, int], barcode: Optional[str] = None) -> bool:
        """
        Move a tape between slots and drives using mtx.

        Args:
            source: {"type": "slot"|"drive", "value": int}
            destination: {"type": "slot"|"drive", "value": int}
            barcode: Optional barcode for updating mounted state.
        """
        if self.drive_only_mode:
            raise HardwareError("Tape moves require a library changer")

        source_type = source.get("type")
        dest_type = destination.get("type")
        source_value = source.get("value")
        dest_value = destination.get("value")

        if source_type not in ("slot", "drive", "mailslot") or dest_type not in ("slot", "drive", "mailslot"):
            raise HardwareError("Invalid source or destination type")
        if source_type == "slot" and dest_type == "slot" and source_value == dest_value:
            raise HardwareError("Source and destination slots must differ")
        if source_type == "drive" and dest_type == "drive":
            raise HardwareError("Drive-to-drive moves are not supported")

        if dest_type == "drive":
            if source_type != "slot":
                raise TapeLoadError("Select a labeled storage slot before loading a drive")
            self._last_mtx_check = None
            candidates = [t for t in self.scan_barcodes() if t.get("slot") == source_value and t.get("barcode")]
            if len(candidates) != 1 or (barcode and barcode != candidates[0]["barcode"]):
                raise TapeLoadError("Cannot verify source cartridge for drive load")
            barcode = candidates[0]["barcode"]
            if is_cleaning_media(candidates[0]) or cleaning_cartridge(barcode, getattr(self, "db", None)):
                raise TapeLoadError("Cleaning media are reserved for drive cleaning")
        else:
            self._refresh_inventory_cache("pre-move")
        self._enter_busy()
        success = False
        error = None
        try:
            if source_type == "slot" and dest_type == "drive":
                result = self._run_mtx_command(["load", str(source_value), str(dest_value)])
                if result.timed_out:
                    raise TapeLoadError("Load timed out")
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                    raise TapeLoadError(f"mtx load failed: {detail}")
                if barcode:
                    self._set_mounted_tape(dest_value, barcode)
                self._remember_home_slot(dest_value, source_value, barcode)
            elif source_type == "drive" and dest_type == "slot":
                drive_index = source_value
                slot_index = dest_value
                blocked = self._get_drive_release_block(drive_index)
                if blocked:
                    raise TapeUnloadError(
                        f"Drive {drive_index} release is blocked ({blocked.get('last_confirmed_step')}): {blocked.get('error')}"
                    )
                if self._is_ltfs_mounted(drive=drive_index):
                    self.unmount_ltfs(drive=drive_index)
                device_path = self._get_device(drive_index)
                if device_path and os.path.exists(device_path):
                    from backend.utils.privileged import priv_cmd
                    off_res = self.command_runner.run(
                        priv_cmd('mt', [device_path, 'offline'], ['sudo', '-n', 'mt', '-f', device_path, 'offline']),
                        timeout=120,
                        name="mt_offline",
                        allow_retry=False,
                    )
                    if off_res.returncode != 0:
                        detail = (off_res.stderr or off_res.stdout or f"rc={off_res.returncode}").strip()
                        raise TapeUnloadError(f"mt offline failed before move unload: {detail}")
                command = self.build_unload_command(drive_index, slot_index)
                self._log_event("info", "Running mtx unload for move", {"command": command, "drive": drive_index, "slot": slot_index})
                result = self._run_mtx_command(command)
                if result.timed_out:
                    raise TapeUnloadError("Unload timed out")
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                    raise TapeUnloadError(f"mtx unload failed: {detail}")
                self._set_mounted_tape(source_value, None)
                self._clear_home_slot(source_value)
            elif source_type == "slot" and dest_type == "slot":
                result = self._run_mtx_command(["transfer", str(source_value), str(dest_value)])
                if result.timed_out:
                    raise HardwareError("Transfer timed out")
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                    raise HardwareError(f"mtx transfer failed: {detail}")
            elif (source_type == "mailslot" or dest_type == "mailslot"):
                # mtx uses 'transfer' for slot-to-slot including mailslots
                # Some libraries might use 'import'/'export' commands but 'transfer' is more universal in mtx
                src_val = str(source_value)
                dst_val = str(dest_value)
                
                # We need to qualify the numbers if mtx requires it, 
                # but usually mtx treats them as a flat address space 
                # or uses specific transfer subcommands.
                # In most mtx versions, Import/Export elements are just another range of slots.
                result = self._run_mtx_command(["transfer", src_val, dst_val])
                if result.timed_out:
                    raise HardwareError("Mailslot transfer timed out")
                if result.returncode != 0:
                    detail = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                    raise HardwareError(f"mtx mailslot transfer failed: {detail}")
            else:
                raise HardwareError("Unsupported move combination")
            success = True
            return True
        except Exception as e:
            error = str(e)
            raise
        finally:
            self._exit_busy(success=success, error=error)
            self._refresh_inventory_cache("move")

    def identify_drive_mapping(self, mtx_drive_index: int, barcode: str) -> Optional[str]:
        """
        Identify which logical /dev/nstX device correlates to an physical mtx drive index.
        
        Algorithm:
        1. Move a known barcode into the physical drive index.
        2. Scan all possible tape devices using tapeinfo.
        3. Match the barcode from MAM data.
        """
        if cleaning_cartridge(barcode, getattr(self, "db", None)):
            raise CalibrationError("Cleaning media cannot be used for calibration")
        if self.drive_only_mode:
            raise CalibrationError("Calibration requires a library changer")

        self._log_event("info", f"Starting drive identification for mtx drive {mtx_drive_index} with tape {barcode}")
        
        try:
            # 1. Resolve physical slot for barcode and move into target drive
            inventory = self.scan_barcodes()
            slot = next(
                (t.get("slot") for t in inventory if t.get("barcode") == barcode and t.get("slot") is not None),
                None,
            )
            if slot is None:
                raise CalibrationError(f"Tape {barcode} not found in any library slot")
            self.move_tape({"type": "slot", "value": int(slot)}, {"type": "drive", "value": mtx_drive_index}, barcode=barcode)
            
            # 2. Sequential scan of all detected nst devices
            # We use the discover_devices logic to find all potential candidates
            potential_drives, _ = discover_devices()
            
            for drive_info in potential_drives:
                path = drive_info.path
                self._log_event("debug", f"Checking device {path} for barcode {barcode}")
                
                detected_barcode = self._get_drive_barcode(path)
                if detected_barcode == barcode:
                    self._log_event("success", f"Matched mtx drive {mtx_drive_index} to logical device {path}")
                    return path
            
            self._log_event("warning", f"Failed to identify logical device for mtx drive {mtx_drive_index}")
            return None
            
        except Exception as e:
            self._log_event("error", f"Identification failed for mtx drive {mtx_drive_index}: {e}")
            raise CalibrationError(f"Drive identification failed: {e}")

    def recover_library(self, drive: int = 0, force_unload: bool = False) -> Dict[str, object]:
        """Attempt to recover from degraded/offline library state."""
        result: Dict[str, object] = {
            "force_unload_attempted": False,
            "force_unload_ok": None,
            "force_unload_error": None,
        }

        if force_unload:
            result["force_unload_attempted"] = True
            try:
                self.force_unload_tape(drive)
                result["force_unload_ok"] = True
            except Exception as exc:
                result["force_unload_ok"] = False
                result["force_unload_error"] = str(exc)

        self._probe_failures = 0
        self._probe_failure_timestamps.clear()
        self._auto_correct_attempted = False
        self.library_error = None
        self._last_probe = None
        self._last_mtx_check = None
        self._state_changed_at = 0

        online = self._check_library_status(force=True)
        result.update({
            "library_online": bool(online),
            "library_state": self.get_library_state(),
            "library_error": self.library_error,
        })
        return result
    
    def format_tape(self, barcode: str, force: bool = False, drive: int = 0, progress_callback=None) -> bool:
        """
        Format tape with LTFS
        
        Args:
            barcode: Tape barcode
            force: Force format even if tape appears formatted
        """
        if self.db and self.db.is_tape_locked(barcode):
            raise ComplianceError(f"Tape {barcode} is under WORM retention lock and cannot be formatted.")
            
        # Safety Check: Block cleaning tapes from format
        if is_cleaning_barcode(barcode):
            raise ValueError(f"Tape {barcode} is a cleaning tape and cannot be formatted.")
        if self.db:
            tape = self.db.get_tape(barcode)
            if is_cleaning_media(tape):
                raise ValueError(f"Tape {barcode} is a registered cleaning tape and cannot be formatted.")
            
        success = False
        self._enter_busy()
        try:
            # Load tape if not already loaded
            if self._get_mounted_tape(drive) != barcode:
                self.load_tape(barcode, drive)
            
            print(f"Formatting tape {barcode} with LTFS...")
            
            tape_serial = self._derive_tape_serial(barcode)

            # Ensure the tape is unmounted before mkltfs (it fails with EBUSY otherwise)
            try:
                self.unmount_ltfs(drive=drive)
            except Exception as unmount_err:
                print(f"Warning: Failed to unmount prior to format: {unmount_err}")

            # Format with mkltfs
            device_path = self._get_device(drive)
            target_sg = self._get_device_sg(drive)
            if target_sg and os.path.exists(target_sg):
                if self.changer and os.path.realpath(target_sg) == os.path.realpath(self.changer):
                    print(
                        f"⚠ Drive sg device {target_sg} resolves to changer {self.changer}; "
                        f"falling back to {device_path} for mkltfs."
                    )
                else:
                    device_path = target_sg
                    
            cmd = ['mkltfs', '-d', device_path, '--tape-serial', tape_serial, '--volume-name', barcode]
            if force:
                cmd.append('--force')
            
            # Filter None values and ensure all elements are strings for subprocess.Popen
            cmd = [str(c) for c in cmd if c is not None]

            import subprocess
            import re
            import time
            
            process = None
            stdout_lines = []
            
            for attempt in range(6):
                logger.info(f"Starting mkltfs process (attempt {attempt+1}/6): {' '.join(cmd)}")
                process = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    bufsize=1
                )
                
                stdout_lines = []
                buf = ""
                while True:
                    char = process.stdout.read(1)
                    if not char:
                        if process.poll() is not None:
                            break
                        time.sleep(0.1)
                        continue # No character but process still running
                        
                    buf += char
                    if char in ('\n', '\r'):
                        line = buf.strip()
                        buf = ""
                        if not line:
                            continue
                        
                        stdout_lines.append(line)
                        if line:
                            logger.info(f"mkltfs output: {line}")
                            print(f"mkltfs: {line}")
                        
                        # Parse mkltfs progress. Usually: 
                        # [LTFS15063I] Formatting: Partition 0. (50%)
                        # OR: LTFS15063I Formatting: Partition 0. (50%)
                        if progress_callback:
                            # Discrete marker detection for environments without percentages
                            if "Partitioning the medium" in line:
                                progress_callback(5, f"Formatting {barcode}: Partitioning...")
                            elif "Writing label to partition b" in line:
                                progress_callback(10, f"Formatting {barcode}: Writing label (Part B)...")
                            elif "Writing index to partition b" in line:
                                progress_callback(15, f"Formatting {barcode}: Writing index (Part B)...")
                            elif "Writing label to partition a" in line:
                                progress_callback(90, f"Formatting {barcode}: Writing label (Part A)...")
                            elif "Writing index to partition a" in line:
                                progress_callback(95, f"Formatting {barcode}: Writing index (Part A)...")
                            elif "Medium formatted successfully" in line:
                                progress_callback(100, f"Formatting {barcode}: Complete")

                            # More robust regex to handle various mkltfs output formats
                            # Look for 'Partition' followed by a number, and later a percentage
                            match = re.search(r'Partition\s+(\d+):\s+(\d+)%', line)
                            if match:
                                part = int(match.group(1))
                                pct = int(match.group(2))
                                
                                overall_pct = 0
                                if part == 0:
                                    overall_pct = int(pct * 0.15)
                                elif part == 1:
                                    overall_pct = 15 + int(pct * 0.85)
                                    
                                logger.info(f"Parsed mkltfs progress: Part {part}, {pct}% -> Overall {overall_pct}%")
                                progress_callback(overall_pct, f"Formatting {barcode}: {overall_pct}% (Partition {part} {pct}%)")
                
                returncode = process.wait()
                logger.info(f"mkltfs process exited with returncode {returncode}")
                
                if process.returncode != 0:
                    err_msg = " ".join(stdout_lines).lower()
                    if "busy" in err_msg or "cannot open device" in err_msg or "-21711" in err_msg:
                        print(f"Warning: mkltfs returned EBUSY (attempt {attempt+1}/6). Waiting 15s for FUSE/hardware to release...")
                        time.sleep(15)
                        try:
                            self.unmount_ltfs(drive=drive)
                        except Exception:
                            pass
                        continue
                    else:
                        raise TapeFormatError(f"mkltfs failed: {' '.join(stdout_lines)}")
                else:
                    break
                    
            if process and process.returncode != 0:
                raise TapeFormatError(f"mkltfs failed after retries: {' '.join(stdout_lines)}")

            verification = self.verify_ltfs(barcode=barcode, drive=drive)
            if not verification.get("ok"):
                raise TapeFormatError(f"LTFS verification failed: {verification.get('error')}")
            if verification.get("warning"):
                warning = verification.get("warning")
                print(f"⚠ {warning}")
                self._log_event("warning", warning, {"drive": drive, "barcode": barcode})
            
            self._log_event('info', f'Tape {barcode} formatted with LTFS successfully', {'barcode': barcode})

            success = True
            return True
        except Exception as e:
            self._log_event('error', f"Failed to format tape {barcode}: {e}")
            raise TapeFormatError(f"Failed to format tape {barcode}: {e}")
        finally:
            self._exit_busy(success=success)

    def wipe_tape(self, barcode: str, drive: int = 0, mode: str = 'quick') -> bool:
        """
        Wipe/erase tape contents.
        
        Args:
            barcode: Tape barcode to wipe
            drive: Drive index to use
            mode: Erase mode - 'quick' (rewind+weof, ~5s), 'format' (mkltfs, ~30s), 
                  or 'secure' (mt erase full overwrite, 4-10 hours)
        """
        if mode not in ('quick', 'format', 'secure'):
            raise ValueError(f"Invalid erase mode '{mode}'. Must be 'quick', 'format', or 'secure'.")
            
        if self.db and self.db.is_tape_locked(barcode):
            raise ComplianceError(f"Tape {barcode} is under WORM retention lock and cannot be wiped.")
            
        # Safety Check: Block cleaning tapes from wipe
        if is_cleaning_barcode(barcode):
            raise ValueError(f"Tape {barcode} is a cleaning tape and cannot be wiped.")
        if self.db:
            tape = self.db.get_tape(barcode)
            if is_cleaning_media(tape):
                raise ValueError(f"Tape {barcode} is a registered cleaning tape and cannot be wiped.")
            
        try:
            # Load tape if not already loaded
            if self._get_mounted_tape(drive) != barcode:
                self.load_tape(barcode, drive)
            
            if mode == 'quick':
                print(f"Quick erasing tape {barcode} (EOD marker at BOT)...")
                self.run_mt_command(["rewind"], timeout_key="mt_status", drive=drive)
                self.run_mt_command(["weof"], timeout_key="mt_status", drive=drive)
                self._log_event("info", f"Tape {barcode} quick-erased (EOD at BOT)", {"drive": drive, "barcode": barcode, "mode": "quick"})
                
            elif mode == 'format':
                print(f"Reformatting tape {barcode} with LTFS...")
                self.format_tape(barcode, force=True, drive=drive)
                self._log_event("info", f"Tape {barcode} reformatted (LTFS)", {"drive": drive, "barcode": barcode, "mode": "format"})
                
            elif mode == 'secure':
                print(f"Secure erasing tape {barcode} (full physical overwrite)...")
                # Execute erase command using the validated/parameterized runner
                # We use the "mt_erase" timeout key which defaults to 7200s (2 hours)
                result = self.run_mt_command(["erase"], timeout_key="mt_erase", drive=drive)
                if result.returncode != 0:
                     raise RuntimeError(f"Erase failed: {result.stderr or result.stdout}")
                self._log_event("info", f"Tape {barcode} secure-erased (full overwrite)", {"drive": drive, "barcode": barcode, "mode": "secure"})
            
            return True
        except Exception as e:
            print(f"Error wiping tape {barcode} (mode={mode}): {e}")
            raise

    def _derive_tape_serial(self, barcode: str) -> str:
        """Derive tape serial for mkltfs from barcode."""
        # ... (existing code matches)
        if not barcode:
            raise ValueError("Tape barcode is required to derive tape serial")
        normalized = barcode.strip().upper()
        if len(normalized) < 6:
            raise ValueError(f"Tape barcode must be 6 characters minimum, got {len(normalized)}")
        if len(normalized) == 6 and re.fullmatch(r'[A-Z0-9]{6}', normalized):
            return normalized
        if len(normalized) == 8 and re.fullmatch(r'[A-Z0-9]{8}', normalized):
            return normalized[:6]
        
        # Fallback for manual names: Hash to 6 chars (alphanumeric uppercase)
        allowed = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        import hashlib
        h = hashlib.md5(normalized.encode()).digest()
        serial = ""
        for i in range(6):
            serial += allowed[h[i] % len(allowed)]
        return serial

    def dump_tape(self, barcode: str, destination_path: str, drive: int = 0) -> bool:
        """
        Emergency dump of tape content to a directory using tar.
        Does NOT use LTFS - raw read.
        """
        loaded_by_us = False
        try:
            # Load tape if not already loaded
            if self._get_mounted_tape(drive) != barcode:
                self.load_tape(barcode, drive)
                loaded_by_us = True

            # Rewind
            self.run_mt_command(['rewind'], drive=drive)

            device_path = self._get_device(drive)

            if not os.path.exists(destination_path):
                os.makedirs(destination_path, exist_ok=True)

            print(f"Dumping tape {barcode} to {destination_path}...")

            # -b 128 = 64KB blocking factor, typical for LTO
            cmd = [
                'tar', '--no-same-owner', '--no-same-permissions',
                '-xvf', device_path, '-C', destination_path, '-b', '128'
            ]

            result = self.command_runner.run(cmd, name=f"dump_{barcode}", timeout=86400)
            if getattr(result, 'timed_out', False):
                raise HardwareError(f"Emergency tar dump timed out for tape {barcode}")
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                raise HardwareError(f"tar extraction failed: {detail}")

            print(f"✓ Tape {barcode} dumped successfully")
            return True

        except Exception as e:
            if isinstance(e, HardwareError):
                raise
            raise HardwareError(f"Failed to dump tape {barcode}: {e}")
        finally:
            if loaded_by_us or self._get_mounted_tape(drive) == barcode:
                try:
                    self.unload_tape(drive=drive)
                except Exception as unload_err:
                    logger.warning(f"Failed to unload tape {barcode} after emergency dump: {unload_err}")
            
    def _wait_for_ltfs_daemon_exit(
        self,
        mount_point: str,
        device_path: Optional[str] = None,
        timeout: int = 180,
    ) -> bool:
        """Wait for any ltfs FUSE daemon holding the mountpoint or sg device to exit."""
        targets = _expand_device_targets([device_path, getattr(self, 'drive_sg', None)])
        deadline = time.monotonic() + max(0.05, float(timeout))
        while True:
            ok, active_pids, detail = _find_active_ltfs_pids(mount_point, targets, proc_root='/proc')
            if not ok:
                logger.warning(f"LTFS daemon visibility check failed: {detail}")
                return False
            if not active_pids:
                return True
            if time.monotonic() >= deadline:
                logger.warning(
                    f"Timed out after {timeout}s waiting for ltfs daemon on {mount_point} "
                    f"(device={device_path or 'any'}) to exit (pids={active_pids})"
                )
                return False
            time.sleep(1)

    def mount_ltfs(self, barcode: str = None, drive: int = 0) -> str:
        """
        Mount tape with LTFS
        
        Args:
            barcode: Tape barcode (loads if not already loaded)
        
        Returns:
            Mount point path
        """
        blocked = self._get_drive_release_block(drive)
        if blocked:
            raise TapeMountError(
                f"Drive {drive} has an unresolved LTFS release warning (last step={blocked.get('last_confirmed_step')}): "
                f"{blocked.get('error')}. {blocked.get('next_action')}"
            )
        try:
            # Load tape if specified and not loaded
            mounted = self._get_mounted_tape(drive)
            if barcode and mounted != barcode:
                self.load_tape(barcode, drive)
                mounted = self._get_mounted_tape(drive)
            
            if cleaning_cartridge(mounted, getattr(self, "db", None)):
                raise TapeMountError("Cannot mount a cleaning cartridge")
            if not mounted:
                raise TapeError("No tape loaded in drive")
            
            # Create mount point if needed
            mount_point = self._get_mount_point(drive)
            
            try:
                os.makedirs(mount_point, exist_ok=True)
            except OSError as e:
                if e.errno in (17, 107) or "Transport endpoint" in str(e):
                    raise TapeMountError(
                        f"Stale or broken FUSE mount endpoint at {mount_point}: {e}; reconcile drive before mounting"
                    )
                raise
            
            # Check if already mounted and verified for requested barcode
            verified_labels = getattr(self, '_verified_mount_labels', None)
            if verified_labels is None:
                verified_labels = {}
                self._verified_mount_labels = verified_labels
            if self._is_ltfs_mounted(drive=drive, mount_point=mount_point):
                if not barcode or self._barcodes_match(barcode, verified_labels.get(drive) or mounted):
                    return mount_point
                # Requested a specific different barcode: unmount stale mount before re-mounting
                self.unmount_ltfs(mount_point=mount_point, drive=drive)

            if not self._find_fusermount():
                raise TapeMountError("LTFS mount unavailable (fusermount not present).")
            
            print(f"Mounting tape {mounted} with LTFS at {mount_point}")
            
            # Mount with ltfs
            device_path = self._get_device(drive)
            # Use drive sg device for IBM LTFS if available
            target_sg = self._get_device_sg(drive)
            if target_sg and os.path.exists(target_sg):
                if not (self.changer and os.path.realpath(target_sg) == os.path.realpath(self.changer)):
                    device_path = target_sg

            cmd = [
                'ltfs',
                mount_point,
                '-o',
                'devname=' + device_path,
                '-o',
                'umask=027',
            ]

            if hasattr(self, '_release_verified_at'):
                self._release_verified_at.pop(drive, None)
            if not self._wait_for_ltfs_daemon_exit(mount_point, device_path=device_path, timeout=60):
                raise TapeMountError(f"LTFS daemon still active on {mount_point} or {device_path}")
            if target_sg and device_path == target_sg:
                confirm_ltfs_ready(self.command_runner, device_path)
            result = self.command_runner.run(cmd, name="ltfs")

            if result.returncode != 0:
                raise TapeMountError(f"ltfs mount failed: {result.stderr or result.stdout}")

            # Verify volume identity from LTFS output when a target barcode was requested
            ltfs_output = f"{result.stdout or ''}\n{result.stderr or ''}"
            ids = extract_ltfs_identifiers(ltfs_output)
            detected_label = ids['barcode'] or ids['medium_label'] or ids['serial']
            if barcode:
                mismatch = False
                if ids['barcode']:
                    mismatch = not self._barcodes_match(barcode, ids['barcode'])
                elif ids['medium_label'] or ids['serial']:
                    mismatch = not (
                        self._barcodes_match(barcode, ids['medium_label'])
                        or self._barcodes_match(barcode, ids['serial'])
                    )
                if mismatch:
                    try:
                        self.unmount_ltfs(mount_point=mount_point, drive=drive)
                    except Exception:
                        pass
                    self._set_mounted_tape(drive, None)
                    verified_labels.pop(drive, None)
                    raise TapeLoadError(f"Volume label mismatch: mounted {detected_label}, requested {barcode}")
            verified_labels[drive] = ids['barcode'] or ids['serial'] or ids['medium_label'] or mounted or barcode

            # Wait for mount to be ready
            time.sleep(2)
            
            print(f"✓ Tape mounted at {mount_point}")
            return mount_point
            
        except TapeLoadError:
            raise
        except Exception as e:
            raise TapeMountError(f"Failed to mount LTFS: {e}")

    def load_and_mount_tape(self, barcode: str, drive: int = 0) -> Tuple[bool, str]:
        """Load tape (if needed) and mount LTFS, returning (success, mount_point_or_error)."""
        try:
            mount_point = self.mount_ltfs(barcode=barcode, drive=drive)
            return True, mount_point
        except Exception as exc:
            logger.error(f"load_and_mount_tape failed for {barcode}: {exc}")
            return False, str(exc)
    
    def unmount_ltfs(self, mount_point: Optional[str] = None, drive: int = 0) -> bool:
        """Unmount LTFS cleanly and fail closed unless daemon exit, device release, and readiness succeed."""
        try:
            if mount_point is None:
                mount_point = self._get_mount_point(drive)
            mounted_barcode = self._get_mounted_tape(drive)
            device_path = self._get_device(drive)
            device_sg = self._get_device_sg(drive)

            from backend.utils.privileged import priv_cmd
            if self._is_ltfs_mounted(drive=drive, mount_point=mount_point):
                print(f"Unmounting LTFS from {mount_point}")
                result = self.command_runner.run(
                    priv_cmd('umount', [mount_point], ['sudo', '-n', 'umount', mount_point]),
                    timeout=60,
                    name="umount",
                    allow_retry=False,
                )
                if result.returncode != 0:
                    err_msg = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                    if "not mounted" not in err_msg.lower():
                        self._latch_drive_release_block(
                            drive,
                            mounted_barcode,
                            "pre_unmount",
                            f"OS unmount failed: {err_msg}",
                            f"Verify no active writers hold {mount_point}, inspect LTFS daemon, and reconcile drive {drive} before retry.",
                        )
                        raise TapeUnmountError(f"OS unmount failed: {err_msg}")
                print("✓ LTFS OS unmount completed")

            # Never skip daemon exit or device release verification even if mount table showed detached
            logger.info("Waiting for LTFS index flush and daemon exit on hardware...")
            daemon_exited = self._wait_for_ltfs_daemon_exit(
                mount_point, device_path=device_sg or device_path, timeout=180
            )
            if not daemon_exited:
                self._latch_drive_release_block(
                    drive,
                    mounted_barcode,
                    "os_detach",
                    f"LTFS daemon did not exit cleanly on {mount_point}",
                    f"Do NOT force unload; verify LTFS flush completion on drive {drive} and reconcile inventory.",
                )
                raise TapeUnmountError(f"LTFS daemon still active or unreadable for {mount_point}")

            released, step, detail = verify_ltfs_device_release(
                mount_point,
                [device_path, device_sg],
                timeout=180,
                is_mounted_fn=lambda: self._is_ltfs_mounted(drive=drive, mount_point=mount_point),
                proc_root=getattr(self, '_proc_root', '/proc'),
                fuser_bin=getattr(self, '_fuser_bin', None),
                require_fuser=bool(getattr(self, '_require_fuser', False)),
            )
            if not released:
                self._latch_drive_release_block(
                    drive,
                    mounted_barcode,
                    step,
                    detail,
                    f"Inspect open processes on drive {drive} devices and reconcile inventory before unloading {mounted_barcode}.",
                )
                raise TapeUnmountError(f"Drive {drive} release incomplete ({step}): {detail}")

            probe_target = device_sg if (device_sg and os.path.exists(device_sg)) else device_path
            if probe_target and (os.path.exists(probe_target) or getattr(self, '_require_readiness_probe', False)):
                probe_timeout = float(getattr(self, '_readiness_probe_timeout', 120))
                deadline = time.monotonic() + probe_timeout
                ready_confirmed = False
                last_probe_err = "readiness probe timed out"
                while time.monotonic() < deadline:
                    prob_res = self.command_runner.run(
                        priv_cmd('sg', ['logs', probe_target], ['sudo', '-n', 'sg_logs', '--page=0x38', probe_target]),
                        timeout=10,
                        name="sg_logs_probe",
                        allow_retry=False,
                    )
                    if prob_res.returncode == 0:
                        ready_confirmed = True
                        break
                    err = (prob_res.stderr or prob_res.stdout or f"rc={prob_res.returncode}").strip()
                    if "busy" in err.lower():
                        last_probe_err = err
                    elif prob_res.returncode == 127:
                        mt_res = self.command_runner.run(
                            priv_cmd('mt', [device_path, 'status'], ['sudo', '-n', 'mt', '-f', device_path, 'status']),
                            timeout=10,
                            name="mt_status_probe",
                            allow_retry=False,
                        )
                        if mt_res.returncode == 0:
                            ready_confirmed = True
                            break
                        mt_err = (mt_res.stderr or mt_res.stdout or f"rc={mt_res.returncode}").strip()
                        last_probe_err = mt_err
                        if "busy" not in mt_err.lower():
                            break
                    else:
                        last_probe_err = err
                        break
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        break
                    time.sleep(min(2.0, rem))

                if not ready_confirmed:
                    self._latch_drive_release_block(
                        drive,
                        mounted_barcode,
                        "device_release",
                        f"Drive readiness probe unresolved on {probe_target}: {last_probe_err}",
                        f"Verify drive {drive} finished flushing index and run inventory reconciliation before unloading.",
                    )
                    raise TapeUnmountError(f"Drive readiness probe failed/timed out: {last_probe_err}")

            if hasattr(self, '_verified_mount_labels'):
                self._verified_mount_labels.pop(drive, None)
            if not isinstance(getattr(self, '_release_verified_at', None), dict):
                self._release_verified_at = {}
            self._release_verified_at[drive] = time.monotonic()

            print("✓ LTFS unmount fully completed")
            return True

        except TapeUnmountError:
            raise
        except Exception as e:
            raise TapeUnmountError(f"Failed to unmount LTFS: {e}")

    def unmount_tape(self, barcode: Optional[str] = None, drive: int = 0) -> bool:
        """Unmount LTFS and unload the cartridge from its drive."""
        target_drive = drive
        if barcode and self._get_mounted_tape(drive) != barcode:
            with self._changer_lock:
                for drv_idx, mounted_bc in (getattr(self, 'mounted_tapes', {}) or {}).items():
                    if mounted_bc == barcode:
                        target_drive = drv_idx
                        break
        unmounted = self.unmount_ltfs(drive=target_drive)
        if not unmounted:
            return False
        return bool(self.unload_tape(drive=target_drive))
    
    def get_tape_info(self, barcode: str = None, drive: int = 0) -> Dict:
        """
        Get detailed information about a tape
        
        Args:
            barcode: Tape barcode (uses loaded tape if not specified)
        """
        try:
            mounted = self._get_mounted_tape(drive)
            if barcode and mounted != barcode:
                self.load_tape(barcode, drive)
                mounted = self._get_mounted_tape(drive)
            
            if not mounted:
                raise TapeError("No tape loaded")
            
            # Mount tape to get info
            if not self._is_ltfs_mounted(drive=drive):
                self.mount_ltfs(drive=drive)
            
            # Get capacity info using ltfs
            device_path = self._get_device(drive)
            result = self.command_runner.run(
                ['ltfs', '-o', 'devname=' + device_path, '--get-capacity'],
                name="ltfs_get_capacity",
                allow_retry=True,
                lock=self._changer_lock
            )
            
            # Parse output for capacity information
            info = {
                'barcode': mounted,
                'capacity': self._parse_capacity(result.stdout),
                'used': self._get_used_space(drive=drive),
                'generation': self._parse_generation(mounted),
                'status': 'loaded'
            }
            
            return info
            
        except Exception as e:
            return {
                'barcode': barcode or mounted,
                'error': str(e)
            }

    def collect_ltfs_metadata(self, barcode: str = None, drive: int = 0, leave_mounted: bool = False) -> Dict[str, object]:
        """
        Collect LTFS capacity and usage metadata for a tape.
        """
        mounted = None
        mounted_here = False
        try:
            mounted = self._get_mounted_tape(drive)
            if barcode and mounted != barcode:
                self.load_tape(barcode, drive)
                mounted = self._get_mounted_tape(drive)

            if not mounted:
                raise TapeError("No tape loaded")

            if not self._is_ltfs_mounted(drive=drive):
                self.mount_ltfs(drive=drive)
                mounted_here = True

            mount_point = self._get_mount_point(drive)
            stats = os.statvfs(mount_point)
            capacity_bytes = stats.f_frsize * stats.f_blocks
            free_bytes = stats.f_frsize * stats.f_bavail
            used_bytes = max(0, capacity_bytes - free_bytes)
            return {
                "barcode": mounted,
                "capacity_bytes": capacity_bytes,
                "used_bytes": used_bytes,
                "free_bytes": free_bytes,
                "volume_name": mounted,
                "ltfs_formatted": True,
            }
        finally:
            if mounted_here and not leave_mounted:
                try:
                    self.unmount_ltfs(drive=drive)
                except Exception:
                    pass

    def verify_ltfs(self, barcode: str = None, drive: int = 0) -> Dict[str, object]:
        """Verify LTFS formatting and return metadata when possible."""
        mounted_here = False
        try:
            mounted = self._get_mounted_tape(drive)
            if barcode and mounted != barcode:
                self.load_tape(barcode, drive)
                mounted = self._get_mounted_tape(drive)
            if not mounted:
                raise TapeError("No tape loaded")

            device_path = self._get_device(drive)
            ltfsck_device, ltfsck_warning = self._get_ltfsck_device(drive)
            ltfsck_path = shutil.which("ltfsck")
            fusermount_path = self._find_fusermount()
            warning_messages = []
            if ltfsck_warning:
                warning_messages.append(ltfsck_warning)
            if ltfsck_path:
                ltfsck_device = self._assert_ltfsck_safe(drive=drive)
                from backend.utils.privileged import priv_cmd
                result = self.command_runner.run(
                    priv_cmd('ltfsck', [ltfsck_device], [ltfsck_path, ltfsck_device]),
                    name="ltfsck",
                )
                if not self._is_ltfsck_consistent(result):
                    if not fusermount_path:
                        return {
                            "ok": False,
                            "error": result.stderr or result.stdout or "ltfsck failed",
                        }
                    warning_messages.append(result.stderr or result.stdout or "ltfsck failed")
                elif result.returncode == 1:
                    self._log_event("info", "ltfsck confirmed volume is consistent (MAM coherence updated)")

            if not self._is_ltfs_mounted(drive=drive):
                if not fusermount_path:
                    return {
                        "ok": True,
                        "warning": "LTFS mount verification unavailable (fusermount not present). Format may still succeed.",
                        "ltfs_formatted": True,
                    }
                self.mount_ltfs(drive=drive)
                mounted_here = True
            metadata = self.collect_ltfs_metadata(barcode=mounted, drive=drive, leave_mounted=True)
            metadata["ok"] = True
            if warning_messages:
                metadata["warning"] = "; ".join(warning_messages)
            return metadata
        except Exception as exc:
            return {"ok": False, "error": str(exc)}
        finally:
            if mounted_here:
                try:
                    self.unmount_ltfs(drive=drive)
                except Exception:
                    pass

    def _find_fusermount(self) -> Optional[str]:
        """Return path to fusermount binary if available."""
        return shutil.which("fusermount") or shutil.which("fusermount3")

    def build_unload_command(self, drive: int, slot: int) -> List[str]:
        if self._mtx_unload_order == "drive_slot":
            return ["unload", str(drive), str(slot)]
        return ["unload", str(slot), str(drive)]

    def _build_unload_command(self, drive: int, slot: int) -> List[str]:
        """Backward-compatible alias for build_unload_command."""
        return self.build_unload_command(drive, slot)

    def _get_ltfsck_device(self, drive: int = 0) -> Tuple[str, Optional[str]]:
        device_path = self._get_device(drive)
        target_sg = self._get_device_sg(drive)
        if not target_sg or not os.path.exists(target_sg):
            return device_path, None
        if self.changer and os.path.realpath(target_sg) == os.path.realpath(self.changer):
            warning = (
                f"Drive sg device {target_sg} resolves to changer {self.changer}; "
                f"falling back to {device_path} for ltfsck."
            )
            return device_path, warning
        return target_sg, None
    
    def verify_tape(self, barcode: str = None, drive: int = 0) -> bool:
        """
        Verify tape integrity
        
        Args:
            barcode: Tape barcode (uses loaded tape if not specified)
        """
        mounted_here = False
        try:
            mounted = self._get_mounted_tape(drive)
            if barcode and mounted != barcode:
                self.load_tape(barcode, drive)
                mounted = self._get_mounted_tape(drive)
            
            if not mounted:
                raise TapeError("No tape loaded")
            
            print(f"Verifying tape {mounted}...")
            
            # Run ltfsck while unmounted against the SG/device path (never while mounted).
            ltfsck_device = self._assert_ltfsck_safe(drive=drive)
            from backend.utils.privileged import priv_cmd
            result = self.command_runner.run(
                priv_cmd('ltfsck', [ltfsck_device], ['ltfsck', ltfsck_device]),
                name="ltfsck",
            )

            if not self._is_ltfsck_consistent(result):
                raise Exception(f"Verification failed: {result.stderr or result.stdout}")
            if result.returncode == 1:
                self._log_event("info", "ltfsck confirmed volume is consistent (MAM coherence updated)")

            if not self._is_ltfs_mounted(drive=drive):
                self.mount_ltfs(drive=drive)
                mounted_here = True
            
            print(f"✓ Tape {mounted} verified successfully")
            return True
            
        except Exception as e:
            raise TapeError(f"Tape verification failed: {e}")
        finally:
            if mounted_here:
                try:
                    self.unmount_ltfs(drive=drive)
                except Exception:
                    pass

    @staticmethod
    def parse_ltfs_rollback_points(output: str) -> List[Dict]:
        """Parse ``ltfsck --list-rollback-points`` output into structured generation records."""
        import re as _re
        points: List[Dict] = []
        # Matches real IBM/Quantum ltfsck -l output as well as tabular formats:
        # "        20: 2026-12-30 12:55:15.343163315 CST      (0, 5)->(1, 334)"
        # "1  2026-12-30 14:22:01  Partition b  UUID: ...  (latest)"
        # or "Generation: 1 | Date: 2026-12-30T14:22:01Z | State: consistent"
        line_re = _re.compile(
            r"^\s*(?:gen(?:eration)?\s*[:#]?\s*)?(\d+)\s*[:.]?\s+"
            r"(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?Z?)?"
            r"(.*)$",
            _re.IGNORECASE,
        )
        uuid_re = _re.compile(r"(?:uuid[:=\s]+)([0-9a-fA-F-]{8,36})", _re.IGNORECASE)
        part_re = _re.compile(r"(?:part(?:ition)?[:=\s]+)([a-zA-Z0-9]+)", _re.IGNORECASE)
        ptr_part_re = _re.compile(r"\((\d+),\s*\d+\)\s*->")
        for raw in (output or "").splitlines():
            line = raw.strip()
            low = line.lower()
            if not line or low.startswith(("ltfs", "rollback points", "---", "(")):
                continue
            if low.startswith(("generation", "gen ")) and not _re.match(r"^(?:gen(?:eration)?\s*[:#]?\s*)\d+", low):
                continue
            m = line_re.match(line)
            if not m:
                continue
            gen_num = int(m.group(1))
            ts = (m.group(2) or "").strip() or None
            rest = (m.group(3) or "").strip()
            uuid_m = uuid_re.search(rest)
            part_m = part_re.search(rest)
            ptr_m = ptr_part_re.search(rest)
            partition = part_m.group(1) if part_m else (ptr_m.group(1) if ptr_m else None)
            state = "latest" if "latest" in rest.lower() or "current" in rest.lower() else "rollback_point"
            if "inconsistent" in rest.lower() or "corrupt" in rest.lower():
                state = "inconsistent"
            points.append({
                "generation": gen_num,
                "timestamp": ts,
                "partition": partition,
                "volume_uuid": uuid_m.group(1) if uuid_m else None,
                "state": state,
                "raw": line,
            })
        result = sorted(points, key=lambda p: p["generation"], reverse=True)
        # IBM ltfsck -l lists the highest generation without a literal "(latest)" suffix.
        if result and not any(p["state"] == "latest" for p in result):
            result[0]["state"] = "latest"
        return result

    def _assert_ltfsck_safe(self, drive: int = 0) -> str:
        """Fail-closed preconditions before any ltfsck invocation."""
        if self._is_ltfs_mounted(drive=drive):
            raise TapeError(f"Refusing ltfsck: drive {drive} is currently mounted; unmount first")
        ltfsck_device, _warn = self._get_ltfsck_device(drive)
        if not ltfsck_device or not ltfsck_device.startswith("/dev/"):
            raise TapeError(f"Refusing ltfsck: invalid device path {ltfsck_device!r}")
        return ltfsck_device

    def list_ltfs_index_generations(self, drive: int = 0, barcode: Optional[str] = None) -> Dict:
        """Read-only inspection of LTFS index generations on an unmounted cartridge."""
        ltfsck_device = self._assert_ltfsck_safe(drive=drive)
        from backend.utils.privileged import priv_cmd
        result = self.command_runner.run(
            priv_cmd('ltfsck-list', [ltfsck_device], ['ltfsck', '--list-rollback-points', ltfsck_device]),
            name="ltfsck_list",
            lock=self._changer_lock,
        )
        if result.returncode != 0:
            raise TapeError(f"ltfsck generation listing failed: {result.stderr or result.stdout}")
        combined = "\n".join(filter(None, [result.stdout, result.stderr]))
        generations = self.parse_ltfs_rollback_points(combined)
        return {
            "barcode": barcode,
            "drive": drive,
            "device": ltfsck_device,
            "generations": generations,
            "latest_generation": generations[0]["generation"] if generations else None,
            "raw_output": combined[:8192],
        }

    def rollback_ltfs_index(self, generation: int, drive: int = 0, barcode: Optional[str] = None) -> Dict:
        """Roll back an unmounted LTFS cartridge to an explicit index generation."""
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
            raise ValueError("generation must be a non-negative integer")
        ltfsck_device = self._assert_ltfsck_safe(drive=drive)
        from backend.utils.privileged import priv_cmd
        result = self.command_runner.run(
            priv_cmd('ltfsck-rollback', [ltfsck_device, str(generation)], ['ltfsck', '-g', str(generation), '-r', '-k', ltfsck_device]),
            name="ltfsck_rollback",
            lock=self._changer_lock,
        )
        if not self._is_ltfsck_consistent(result):
            raise TapeError(f"ltfsck rollback to generation {generation} failed: {result.stderr or result.stdout}")
        return {
            "barcode": barcode,
            "drive": drive,
            "device": ltfsck_device,
            "target_generation": generation,
            "returncode": result.returncode,
            "output": (result.stdout or result.stderr or "")[:4096],
        }

    def repair_ltfs_consistency(self, drive: int = 0, barcode: Optional[str] = None) -> Dict:
        """Run guided ltfsck consistency repair on an unmounted cartridge."""
        ltfsck_device = self._assert_ltfsck_safe(drive=drive)
        from backend.utils.privileged import priv_cmd
        result = self.command_runner.run(
            priv_cmd('ltfsck', [ltfsck_device], ['ltfsck', ltfsck_device]),
            name="ltfsck",
            lock=self._changer_lock,
        )
        if not self._is_ltfsck_consistent(result):
            raise TapeError(f"ltfsck repair failed: {result.stderr or result.stdout}")
        return {
            "barcode": barcode,
            "drive": drive,
            "device": ltfsck_device,
            "returncode": result.returncode,
            "output": (result.stdout or result.stderr or "")[:4096],
        }
    
    def _wait_for_hardware_cooldown(self, operation: str):
        """Implement cooldown for physical hardware operations to prevent thrashing"""
        if operation in ("status", "inquiry"):
            return
            
        now = time.time()
        elapsed = now - self._last_hardware_op_time
        if elapsed < self._hardware_op_cooldown:
            wait_time = self._hardware_op_cooldown - elapsed
            time.sleep(wait_time)
            
        self._last_hardware_op_time = time.time()

    def _run_mtx_command(self, command):
        """Run mtx command for library operations"""
        self._ensure_valid_changer()
        if not self.changer:
            raise RuntimeError("No medium changer configured; mtx command unavailable")
        mtx_path = self._resolve_mtx_path()
        cmd = [mtx_path, "-f", self.changer]
        
        # Validation Layer
        from backend.utils.validation import validate_slot, validate_drive
        import re
        if isinstance(command, (list, tuple)):
            op = str(command[0]) if command else ""
            for i, part in enumerate(command):
                # Basic sanity: no shell meta-characters
                if isinstance(part, str) and re.search(r'[;&|`$<>(){}\[\]\\]', part):
                     raise ValueError(f"Dangerous character in mtx argument: {part}")
                
                # Semantic validation
                if i > 0 and op in ('load', 'unload', 'transfer'):
                    # All positional arguments for these must be integers (slot or drive)
                    ok, err = validate_slot(part)
                    if not ok:
                        ok, err = validate_drive(part)
                        if not ok:
                            raise ValueError(err)
                        
            cmd.extend([str(part) for part in command])
        else:
            part_str = str(command)
            if re.search(r'[;&|`$<>(){}\[\]\\]', part_str):
                 raise ValueError(f"Dangerous character in mtx argument: {part_str}")
            cmd.append(part_str)
            op = part_str
            
        # Enforce hardware cooldown for physical operations
        self._wait_for_hardware_cooldown(op)
        
        timeout_key = {
            "status": "mtx_status",
            "inquiry": "mtx_inquiry",
            "load": "mtx_load",
            "unload": "mtx_unload",
            "transfer": "mtx_transfer",
            "inventory": "mtx_inventory",
        }.get(op, "mtx_status")

        allow_retry = op in ("status", "inquiry", "inventory", "load", "unload", "transfer")
        
        # Cache for status commands
        now = time.time()
        if op == "status" and self._mtx_status_cache and (now - self._last_mtx_status_at < self._status_cache_ttl):
            return self._mtx_status_cache

        result = self.command_runner.run(cmd, name=timeout_key, allow_retry=allow_retry, lock=self._changer_lock)

        if op in ("load", "unload", "transfer", "inventory"):
            self._mtx_status_cache = None
            self._last_mtx_status_at = 0
        elif op == "status" and result.returncode == 0:
            self._mtx_status_cache = result
            self._last_mtx_status_at = now

        if result.timed_out:
            self.library_error = f"mtx {op} timed out after {self.command_runner.timeouts.get(timeout_key)}s"
            self._set_base_state(LIBRARY_DEGRADED, error=self.library_error)
            return result

        if result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            message = f"mtx failed rc={result.returncode}"
            if detail:
                message = f"{message}: {detail}"
            if "permission denied" in detail.lower():
                message = f"permission denied opening {self.changer}; check udev rules/group"
            if "read element status" in detail.lower() or "illegal request" in detail.lower():
                if not self._auto_correct_attempted and self._attempt_changer_autocorrect(detail):
                    self._auto_correct_attempted = True
                    return self._run_mtx_command(command)
                message = (
                    f"{message}. This usually means you pointed mtx at a tape drive "
                    f"sg device (e.g. /dev/sg1) instead of the medium changer (e.g. /dev/sg2)."
                )

            # Record error in service state
            self.library_error = message
            self._set_base_state(LIBRARY_DEGRADED, error=message)

        return result
    def _run_mt_command(self, op: str, drive: int = 0) -> CommandResult:
        """Run mt command for drive operations"""
        device = self._get_device(drive)
        # Validation
        from backend.utils.validation import validate_drive
        ok, err = validate_drive(drive)
        if not ok:
             raise ValueError(err)
             
        # Only allow specific safe mt operations
        if op not in ('status', 'rewind', 'offline', 'weof', 'erase', 'retension'):
             raise ValueError(f"Unauthorized mt operation: {op}")
             
        cmd = ['mt', '-f', device, op]
        
        # Cache for mt status
        now = time.time()
        if op == "status" and drive in self._mt_status_cache:
            last_ts, last_res = self._mt_status_cache[drive]
            if now - last_ts < self._status_cache_ttl:
                return last_res

        result = self.command_runner.run(cmd, name="mt_status" if op == "status" else f"mt_{op}", allow_retry=(op == "status"))
        
        if op == "status" and result.returncode == 0:
            self._mt_status_cache[drive] = (now, result)
            
        return result

    def _check_library_status(self, force: bool = False) -> bool:
        """Run a throttled mtx status check to avoid tight-loop polling."""
        if self.drive_only_mode:
            self._set_base_state(LIBRARY_ONLINE if os.path.exists(self.device) else LIBRARY_OFFLINE)
            return self.library_online

        now = time.time()
        if not force and self._last_mtx_check is not None:
            if now - self._last_mtx_check < self._mtx_check_interval:
                return bool(self.library_online)

        self._last_mtx_check = now
        try:
            result = self._run_mtx_command(['status'])
            if result.timed_out:
                self._record_probe_failure(f"mtx status timed out after {result.duration:.1f}s")
                return self.library_online
            if result.returncode != 0:
                detail = (result.stderr or result.stdout or f"rc={result.returncode}").strip()
                self._record_probe_failure(f"mtx status failed: {detail}")
                return self.library_online
            self._record_probe_success()
            return True
        except Exception:
            self._record_probe_failure("mtx status failed")
            return self.library_online

    def _resolve_mtx_path(self) -> str:
        """Resolve the mtx binary, preferring PATH and falling back to /usr/sbin."""
        mtx_path = shutil.which("mtx") or "/usr/sbin/mtx"
        if os.path.exists(mtx_path):
            return mtx_path
        raise FileNotFoundError("mtx not found; install package 'mtx' (binary at /usr/sbin/mtx).")

    def run_mt_command(self, command: List[str], timeout_key: str = "mt_status", drive: int = 0):
        """Run mt command for tape drive operations."""
        mt_path = shutil.which("mt") or "/bin/mt"
        device_path = self._get_device(drive)
        cmd = [mt_path, "-f", device_path] + [str(part) for part in command]
        allow_retry = timeout_key == "mt_status"
        result = self.command_runner.run(cmd, name=timeout_key, allow_retry=allow_retry, lock=self._changer_lock)
        if result.timed_out:
            self.library_error = f"mt {' '.join(command)} timed out after {self.command_runner.timeouts.get(timeout_key)}s"
            self._set_base_state(LIBRARY_DEGRADED, error=self.library_error)
        elif result.returncode != 0:
            detail = (result.stderr or result.stdout or "").strip()
            message = f"mt failed rc={result.returncode}"
            if detail:
                message = f"{message}: {detail}"
            self.library_error = message
            self._set_base_state(LIBRARY_DEGRADED, error=message)
            raise RuntimeError(message)
        return result

    def run_mt_command_interruptible(
        self,
        command: List[str],
        timeout_key: str = "mt_status",
        cancel_check=None,
        poll_interval: float = 1.0,
        drive: int = 0,
    ) -> CommandResult:
        """Run mt command with cancellation support."""
        mt_path = shutil.which("mt") or "/bin/mt"
        device_path = self._get_device(drive)
        cmd = [mt_path, "-f", device_path] + [str(part) for part in command]
        timeout_value = self.command_runner.timeouts.get(timeout_key)
        start = time.time()
        start_iso = datetime.utcfromtimestamp(start).isoformat() + "Z"
        stdout = ""
        stderr = ""
        returncode = 0
        timed_out = False
        error_type = None
        error_message = None

        # Acquire the lock to start the process
        with self._changer_lock:
            process = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )

        try:
            while True:
                if cancel_check and cancel_check():
                    with self._changer_lock:
                        process.terminate()
                        try:
                            stdout, stderr = process.communicate(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            stdout, stderr = process.communicate()
                    returncode = 130
                    error_type = "cancelled"
                    error_message = "Command cancelled"
                    break

                if timeout_value and time.time() - start > timeout_value:
                    timed_out = True
                    with self._changer_lock:
                        process.terminate()
                        try:
                            stdout, stderr = process.communicate(timeout=10)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            stdout, stderr = process.communicate()
                    returncode = 124
                    break

                # We don't strictly need the lock for poll() as it's just checking the process state
                returncode = process.poll()
                if returncode is not None:
                    # But we DO need it for communicate() as it reads from the pipes which were opened under the lock
                    with self._changer_lock:
                        stdout, stderr = process.communicate()
                    break
                
                time.sleep(poll_interval)
        finally:
                end = time.time()
                duration = end - start
                end_iso = datetime.utcfromtimestamp(end).isoformat() + "Z"
                if error_type is None:
                    error_type, error_message = self.command_runner.classify_error(
                        stdout, stderr, returncode, timed_out
                    )
                entry = {
                    "command": cmd,
                    "name": timeout_key,
                    "start_time": start_iso,
                    "end_time": end_iso,
                    "timeout": timeout_value,
                    "duration": duration,
                    "returncode": returncode,
                    "timed_out": timed_out,
                    "stdout": (stdout or "")[-4000:],
                    "stderr": (stderr or "")[-4000:],
                    "error_type": error_type,
                    "attempt": 1,
                }
                self.command_runner.history.add(entry)
                self.command_runner._emit_log(entry)

        if timed_out:
            self.library_error = f"mt {' '.join(command)} timed out after {timeout_value}s"
            self._set_base_state(LIBRARY_DEGRADED, error=self.library_error)
        elif returncode != 0 and error_type != "cancelled":
            detail = (stderr or stdout or "").strip()
            message = f"mt failed rc={returncode}"
            if detail:
                message = f"{message}: {detail}"
            self.library_error = message
            self._set_base_state(LIBRARY_DEGRADED, error=message)

        return CommandResult(
            command=cmd,
            stdout=stdout or "",
            stderr=stderr or "",
            returncode=returncode,
            duration=duration,
            timed_out=timed_out,
            error_type=error_type,
            error_message=error_message,
        )

    def _enter_busy(self) -> None:
        self._busy_operations += 1

    def _exit_busy(self, success: bool, error: Optional[str] = None) -> None:
        self._busy_operations = max(0, self._busy_operations - 1)
        if success:
            self._set_base_state(LIBRARY_ONLINE)
        else:
            self._set_base_state(LIBRARY_DEGRADED, error=error)

    def _set_base_state(self, state: str, error: Optional[str] = None) -> None:
        self._base_library_state = state
        self.library_online = state != LIBRARY_OFFLINE
        if error:
            self.library_error = error
        self._update_debounced_state()

    def _update_debounced_state(self) -> None:
        now = time.time()
        if self._debounced_state == self._base_library_state:
            return
        if now - self._state_changed_at < self._state_debounce_seconds:
            return
        self._debounced_state = self._base_library_state
        self._state_changed_at = now

    def _record_probe_success(self) -> None:
        self._probe_failures = 0
        self._probe_failure_timestamps.clear()
        self._set_base_state(LIBRARY_ONLINE)
        self._last_probe = {"status": "ok", "timestamp": time.time(), "error": None}

    def _record_probe_failure(self, error: str) -> None:
        self._probe_failures += 1
        now = time.time()
        self._probe_failure_timestamps.append(now)
        while self._probe_failure_timestamps and now - self._probe_failure_timestamps[0] > self._offline_window_seconds:
            self._probe_failure_timestamps.popleft()
        if len(self._probe_failure_timestamps) >= self._offline_threshold:
            self._set_base_state(LIBRARY_OFFLINE, error=error)
        else:
            self._set_base_state(LIBRARY_DEGRADED, error=error)
        self._last_probe = {"status": "error", "timestamp": now, "error": error}

    def _confirm_drive_loaded(self, barcode: str, drive: int) -> bool:
        try:
            status = self.get_drive_status(drive=drive)
            return status.get('loaded_tape') == barcode
        except Exception:
            return False

    def _confirm_drive_unloaded(self, drive: int) -> bool:
        try:
            status = self.get_drive_status(drive=drive)
            return not status.get('loaded_tape')
        except Exception:
            return False

    def _attempt_changer_autocorrect(self, detail: str) -> bool:
        devices, health = get_devices(self._config, load_state())
        new_changer = devices.get("changer_sg")
        if new_changer and new_changer != self.changer:
            print(f"⚠ Detected changer mismatch ({self.changer}); switching to {new_changer}.")
            self.changer = new_changer
            state = load_state()
            tape_state = state.get("tape") if isinstance(state.get("tape"), dict) else {}
            tape_state["changer_device"] = new_changer
            update_state({"tape": tape_state})
            return True
        if health.get("warnings"):
            print(f"⚠ Tape device warning: {'; '.join(health['warnings'])}")
        return False

    def _ensure_valid_changer(self) -> None:
        if not self.changer:
            return
        if is_medium_changer_device(self.changer):
            return
        _drives, changers = discover_devices()
        if changers:
            new_changer = changers[0].path
            if new_changer and new_changer != self.changer:
                print(f"⚠ Configured changer {self.changer} is not a medium changer; switching to {new_changer}.")
                self.changer = new_changer
                state = load_state()
                tape_state = state.get("tape") if isinstance(state.get("tape"), dict) else {}
                tape_state["changer_device"] = new_changer
                update_state({"tape": tape_state})

    def _resolve_devices(self) -> None:
        devices, health = get_devices(self._config, self._state)
        if not getattr(self, '_explicit_device', False):
            tape_state = self._state.get("tape") if isinstance(self._state.get("tape"), dict) else {}
            tape_cfg = self._config.get("tape") if isinstance(self._config.get("tape"), dict) else {}
            drive_mapping = tape_state.get("drive_mapping") or tape_cfg.get("drive_mapping")
            if isinstance(drive_mapping, dict) and drive_mapping:
                for k, v in drive_mapping.items():
                    if v:
                        self.drive_devices[int(k)] = v
            elif isinstance(drive_mapping, list) and drive_mapping:
                for idx, v in enumerate(drive_mapping):
                    if v:
                        self.drive_devices[idx] = v
            if devices.get("drive_nst") and os.path.exists(devices["drive_nst"]):
                self.device = devices["drive_nst"]
                self.drive_devices[0] = self.device
            elif 0 in self.drive_devices:
                self.device = self.drive_devices[0]
        if not getattr(self, '_explicit_changer', False) and devices.get("changer_sg"):
            self.changer = devices["changer_sg"]
        self.drive_sg = devices.get("drive_sg")
        if self.drive_sg and self.changer:
            try:
                if os.path.realpath(self.drive_sg) == os.path.realpath(self.changer):
                    warning = (
                        f"Drive sg device {self.drive_sg} resolves to changer {self.changer}. "
                        "Ensure changer points to the medium changer sg device."
                    )
                    print(f"⚠ {warning}")
                    self.library_error = warning
            except Exception:
                pass
        if health.get("warnings"):
            print(f"⚠ Tape device warnings: {'; '.join(health['warnings'])}")
    
    def _parse_mtx_status(self, output: str) -> List[Dict]:
        """Parse mtx status output to get tape inventory."""
        tapes: List[Dict] = []

        slot_pattern = re.compile(
            r'Storage Element (\d+):(Full|Empty)(?:\s*:?VolumeTag\s*=\s*(\w+))?',
            re.IGNORECASE,
        )
        drive_pattern = re.compile(
            r'Data Transfer Element (\d+):(Full|Empty)'
            r'(?:\s*\(Storage Element (\d+) Loaded\))?'
            r'(?:\s*:?VolumeTag\s*=\s*(\w+))?',
            re.IGNORECASE,
        )
        mailslot_pattern = re.compile(
            r'(?:(?:Import/Export|Mail) Element (\d+)|Storage Element (\d+) IMPORT/EXPORT)\s*:(Full|Empty)(?:\s*:?VolumeTag\s*=\s*(\w+))?',
            re.IGNORECASE,
        )

        # Fetch mail slot configurations (default: auto-detect on)
        prefs = getattr(self, '_config', {}).get('preferences', {})
        ms_enabled = str(prefs.get('mail_slot_enabled', 'true')).lower() == 'true'
        ms_auto = str(prefs.get('mail_slot_auto_detect', 'true')).lower() == 'true'
        
        try:
            ms_manual = int(prefs.get('mail_slot_manual_index', 0))
        except (ValueError, TypeError):
            ms_manual = 0

        for line in output.split('\n'):
            slot_match = slot_pattern.search(line)
            if slot_match:
                slot_num = int(slot_match.group(1))
                is_full = slot_match.group(2) == 'Full'
                barcode = slot_match.group(3) if slot_match.group(3) else None

                # Determine if this slot should be treated as a mail slot via manual override
                is_mail_slot_override = ms_enabled and not ms_auto and ms_manual > 0 and slot_num == ms_manual

                if is_full:
                    alias = None if barcode else f"Slot {slot_num} (no barcode)"
                    is_cleaning = is_cleaning_barcode(barcode)
                    has_barcode = bool(barcode)

                    location_type = 'mailslot' if is_mail_slot_override else 'slot'
                    location_name = f"{location_type.capitalize()} {slot_num}"

                    tapes.append({
                        'slot': slot_num,
                        'slot_index': slot_num if location_type == 'slot' else None,
                        'barcode': barcode,
                        'status': 'available',
                        'location': location_name,
                        'location_type': location_type,
                        'has_barcode': has_barcode,
                        'is_placeholder': not has_barcode,
                        'generation': self._parse_generation(barcode) if barcode else 'Unknown',
                        'type': 'cleaning' if is_cleaning else 'data',
                        'is_cleaning_tape': is_cleaning,
                        'alias': alias,
                    })
                else:
                    # Track empty slots too
                    location_type = 'mailslot' if is_mail_slot_override else 'slot'
                    location_name = f"{location_type.capitalize()} {slot_num}"
                    tapes.append({
                        'slot': slot_num,
                        'slot_index': slot_num if location_type == 'slot' else None,
                        'barcode': None,
                        'status': 'empty',
                        'location': location_name,
                        'location_type': location_type,
                        'has_barcode': False,
                        'is_placeholder': True,
                    })
                continue

            drive_match = drive_pattern.search(line)
            if drive_match:
                drive_num = int(drive_match.group(1))
                is_full = drive_match.group(2) == 'Full'
                source_slot = int(drive_match.group(3)) if drive_match.group(3) else None
                barcode = drive_match.group(4) if drive_match.group(4) else None

                if is_full:
                    alias = None if barcode else f"Drive {drive_num} (no barcode)"
                    is_cleaning = is_cleaning_barcode(barcode)
                    has_barcode = bool(barcode)

                    tapes.append({
                        'slot': None,
                        'barcode': barcode,
                        'status': 'loaded',
                        'location': f'Drive {drive_num}',
                        'location_type': 'drive',
                        'has_barcode': has_barcode,
                        'is_placeholder': not has_barcode,
                        'generation': self._parse_generation(barcode) if barcode else 'Unknown',
                        'type': 'cleaning' if is_cleaning else 'data',
                        'is_cleaning_tape': is_cleaning,
                        'alias': alias,
                        'drive_index': drive_num,
                        'drive_full': True,
                        'drive_barcode': barcode,
                        'drive_source_slot': source_slot,
                    })
                else:
                    # Track empty drives so UI can show them as drop targets
                    tapes.append({
                        'slot': None,
                        'barcode': None,
                        'status': 'empty',
                        'location': f'Drive {drive_num}',
                        'location_type': 'drive',
                        'has_barcode': False,
                        'is_placeholder': True,
                        'drive_index': drive_num,
                        'drive_full': False,
                    })
                continue
            
            mailslot_match = mailslot_pattern.search(line)
            if mailslot_match:
                # Capture slot number from either group 1 (Import/Export Element) or group 2 (Storage Element XX IMPORT/EXPORT)
                slot_num = int(mailslot_match.group(1) or mailslot_match.group(2))
                is_full = mailslot_match.group(3) == 'Full'
                barcode = mailslot_match.group(4) if mailslot_match.group(4) else None
                
                # Determine what to report this slot as based on auto-detect preference
                report_as = 'mailslot' if (ms_enabled and ms_auto) else 'slot'

                if is_full:
                    alias = None if barcode else f"{report_as.capitalize()} {slot_num} (no barcode)"
                    is_cleaning = is_cleaning_barcode(barcode)
                    has_barcode = bool(barcode)

                    tapes.append({
                        'slot': slot_num,
                        'slot_index': slot_num if report_as == 'slot' else None,
                        'barcode': barcode,
                        'status': 'available',
                        'location': f'{report_as.capitalize()} {slot_num}',
                        'location_type': report_as,
                        'has_barcode': has_barcode,
                        'is_placeholder': not has_barcode,
                        'generation': self._parse_generation(barcode) if barcode else 'Unknown',
                        'type': 'cleaning' if is_cleaning else 'data',
                        'is_cleaning_tape': is_cleaning,
                        'alias': alias,
                    })
                else:
                    # Track empty mailslots too
                    tapes.append({
                        'slot': slot_num,
                        'slot_index': slot_num if report_as == 'slot' else None,
                        'barcode': None,
                        'status': 'empty',
                        'location': f'{report_as.capitalize()} {slot_num}',
                        'location_type': report_as,
                        'has_barcode': False,
                        'is_placeholder': True,
                    })
                continue

        return tapes
    
    def clean_drive(self, cleaning_tape_barcode: str = None, drive: int = 0) -> bool:
        """
        Clean tape drive using cleaning tape
        
        Args:
            cleaning_tape_barcode: Barcode of cleaning tape (optional, will find one if not specified)
            drive: Drive number to clean
        
        Returns:
            True if successful
        """
        try:
            db = getattr(self, "db", None)
            # Find cleaning tape if not specified
            if not cleaning_tape_barcode:
                tapes = self.scan_barcodes()
                cleaning_tapes = []
                for t in tapes:
                    if t.get('type') != 'cleaning' or t.get('status') != 'available':
                        continue
                    bc = t.get('barcode')
                    if db and bc:
                        row = db.get_tape(bc)
                        if row and dict(row).get('cleaning_remaining_uses') == 0:
                            continue
                    cleaning_tapes.append(t)
                
                if not cleaning_tapes:
                    raise TapeLoadError("No non-exhausted cleaning tape found in library")
                
                cleaning_tape_barcode = cleaning_tapes[0]['barcode']
            else:
                if db:
                    row = db.get_tape(cleaning_tape_barcode)
                    if row and dict(row).get('cleaning_remaining_uses') == 0:
                        raise TapeLoadError(f"Cleaning cartridge {cleaning_tape_barcode} is exhausted")
            
            logger.info(f"Cleaning drive {drive} with tape {cleaning_tape_barcode}...")
            
            # Load cleaning tape
            if not cleaning_cartridge(cleaning_tape_barcode, db):
                raise TapeLoadError("Drive cleaning requires a cleaning cartridge")
            self._load_cartridge(cleaning_tape_barcode, drive)
            
            # Wait for cleaning to complete (typically 10-30 seconds)
            logger.info("Cleaning in progress...")
            time.sleep(30)
            
            # Unload cleaning tape
            self.unload_tape(drive)
            
            if db:
                try:
                    remaining = db.decrement_cleaning_uses(cleaning_tape_barcode)
                    if remaining is not None and remaining <= 5:
                        severity = 'critical' if remaining == 0 else 'warning'
                        msg = (
                            f"Cleaning cartridge {cleaning_tape_barcode} is exhausted (0 uses remaining)"
                            if remaining == 0
                            else f"Cleaning cartridge {cleaning_tape_barcode} is low ({remaining} uses remaining)"
                        )
                        try:
                            db.add_tape_alert(
                                cleaning_tape_barcode,
                                {
                                    'code': 'CLEANING_EXHAUSTED' if remaining == 0 else 'CLEANING_LOW',
                                    'name': 'Cleaning Cartridge Exhausted' if remaining == 0 else 'Cleaning Cartridge Low',
                                    'severity': severity,
                                    'message': msg,
                                },
                                drive_id=str(drive),
                            )
                        except Exception as alert_err:
                            logger.error(f"Failed to record cleaning cartridge alert: {alert_err}")
                        try:
                            db.log_entry(severity, 'tape', msg)
                        except Exception as log_err:
                            logger.error(f"Failed to log cleaning cartridge alert: {log_err}")
                except Exception as e:
                    logger.error(f"Failed to decrement cleaning tape usage for {cleaning_tape_barcode}: {e}")
                    try:
                        db.log_entry(
                            'warning',
                            'tape',
                            f"Drive {drive} cleaned, but failed to decrement usage counter for {cleaning_tape_barcode}: {e}",
                        )
                    except Exception:
                        pass
            
            logger.info(f"Drive {drive} cleaned successfully")
            return True
            
        except TapeLoadError:
            raise
        except Exception as e:
            raise HardwareCommunicationError(f"Failed to clean drive: {e}")
    
    def _parse_generation(self, barcode: str) -> str:
        """Parse LTO generation from barcode (e.g., '000001L6' -> 'LTO-6')"""
        if barcode and len(barcode) >= 2:
            suffix = barcode[-2:]
            gen_map = {
                'L5': 'LTO-5', 'L6': 'LTO-6', 'L7': 'LTO-7',
                'M8': 'LTO-8', 'L8': 'LTO-8', 'L9': 'LTO-9',
                'LA': 'LTO-10'
            }
            return gen_map.get(suffix, 'Unknown')
        return 'Unknown'
    
    def _is_ltfs_mounted(self, drive: int = 0, mount_point: Optional[str] = None) -> bool:
        """Check if LTFS is currently mounted"""
        try:
            if mount_point is None:
                mount_point = self._get_mount_point(drive)
            result = self.command_runner.run(
                ['mountpoint', '-q', mount_point],
                timeout=5,
                name="mountpoint_probe",
                allow_retry=True
            )
            return result.returncode == 0
        except Exception:
            return False

    def is_ltfs_mounted(self, drive: int = 0, mount_point: Optional[str] = None) -> bool:
        """Public wrapper for LTFS mount check."""
        return self._is_ltfs_mounted(drive=drive, mount_point=mount_point)
    
    def _parse_capacity(self, output: str) -> str:
        """Parse capacity from ltfs output"""
        # Look for capacity in output
        match = re.search(r'capacity[:\s]+(\d+\.?\d*)\s*([KMGT]?B)', output, re.IGNORECASE)
        if match:
            return f"{match.group(1)} {match.group(2)}"
        # Return default based on loaded tape generation
        if self.mounted_tape:
            return self.get_capacity_for_generation(self._parse_generation(self.mounted_tape))
        return "Unknown"
    
    def get_capacity_for_generation(self, generation: str) -> str:
        """Get native capacity string for LTO generation"""
        capacities = {
            'LTO-5': '1.5 TB',
            'LTO-6': '2.5 TB',
            'LTO-7': '6.0 TB',
            'LTO-8': '12.0 TB',
            'LTO-9': '18.0 TB',
            'LTO-10': '36.0 TB',  # Expected
        }
        return capacities.get(generation, 'Unknown')
    
    def get_capacity_bytes_for_generation(self, generation: str) -> int:
        """Get native capacity in bytes for LTO generation"""
        capacities = {
            'LTO-5': 1500000000000,    # 1.5 TB
            'LTO-6': 2500000000000,    # 2.5 TB
            'LTO-7': 6000000000000,    # 6.0 TB
            'LTO-8': 12000000000000,   # 12.0 TB
            'LTO-9': 18000000000000,   # 18.0 TB
            'LTO-10': 36000000000000,  # 36.0 TB (expected)
        }
        return capacities.get(generation, 2500000000000)  # Default to LTO-6 if unknown
    
    def _get_used_space(self, drive: int = 0) -> str:
        """Get used space on mounted tape"""
        try:
            mount_point = self._get_mount_point(drive)
            if self._is_ltfs_mounted(drive=drive, mount_point=mount_point):
                result = subprocess.run(
                    ['df', '-h', mount_point],
                    capture_output=True,
                    text=True,
                    timeout=10
                )
                # Parse df output
                lines = result.stdout.strip().split('\n')
                if len(lines) > 1:
                    fields = lines[1].split()
                    if len(fields) >= 3:
                        return fields[2]  # Used space
            return "0 B"
        except Exception:
            return "0 B"

    # --- Hardware Encryption Support (LTO-4+) ---

    def get_encryption_status(self, drive: int = 0) -> Dict:
        """
        Query encryption status of the drive.
        Returns: { 'supported': bool, 'active': bool, 'method': str }
        """
        device = self._get_device(drive)
        sg_device = self._get_device_sg(drive) or device
        status = {
            'supported': False,
            'active': False,
            'method': 'none',
            'tool': None
        }

        # 1. Try tapeinfo against the SG device first (nst device can EBUSY/retry)
        tapeinfo_bin = shutil.which('tapeinfo')
        if tapeinfo_bin:
            try:
                result = self.command_runner.run(
                    [tapeinfo_bin, '-f', sg_device],
                    timeout=10,
                    name="tapeinfo",
                    allow_retry=False,
                    lock=self._changer_lock
                )
                if result.returncode == 0:
                    if 'Encryption:' in result.stdout:
                        status['supported'] = 'supported' in result.stdout.lower()
                        status['active'] = 'active' in result.stdout.lower()
            except Exception:
                pass

        # 2. Try stenc for detailed status if available
        stenc_bin = shutil.which('stenc')
        if stenc_bin:
            try:
                from backend.utils.privileged import priv_cmd
                stenc_result = self.command_runner.run(
                    priv_cmd('stenc-status', [device], [stenc_bin, '-f', device]),
                    timeout=10,
                    name="stenc_status",
                    allow_retry=False,
                    lock=self._changer_lock
                )
                if stenc_result.returncode == 0:
                    status['tool'] = 'stenc'
                    out_lower = (stenc_result.stdout or '').lower()
                    if 'encryption is enabled' in out_lower or 'drive encryption: on' in out_lower:
                        status['active'] = True
                        status['method'] = 'AES-256'
                    elif 'encryption is disabled' in out_lower or 'drive encryption: off' in out_lower:
                        status['active'] = False
            except Exception:
                pass

        return status

    def enable_hardware_encryption(self, drive: int = 0) -> bool:
        """
        Convenience method to enable hardware encryption.
        Fetches a key from the KMS and sets it on the drive.
        """
        try:
            from backend.kms_provider import KMSProvider
            kms = KMSProvider()
            key_hex = kms.get_active_key_hex() # New helper needed in KMSProvider
            if not key_hex:
                 self._log_event("error", f"No active encryption key found in KMS")
                 return False
            return self.set_hardware_encryption(key_hex, drive=drive)
        except Exception as e:
            self._log_event("error", f"Failed to enable hardware encryption: {e}")
            return False

    def set_hardware_encryption(self, key_hex: str, drive: int = 0) -> bool:
        """
        Enable hardware encryption on the drive with the provided hex key.
        Requires 'stenc' utility.
        """
        device = self._get_device(drive)
        
        # Validate hex key length and alphabet (LTO-4+ requires 256-bit / 64 hex chars)
        if not isinstance(key_hex, str) or len(key_hex) != 64 or not all(c in '0123456789abcdefABCDEF' for c in key_hex):
            raise ValueError("LTO hardware encryption requires a 256-bit key (64 hex characters)")

        self._log_event("info", f"Enabling hardware encryption on drive {drive}")

        try:
            from backend.utils.privileged import priv_cmd
            # Pass key strictly via stdin (never argv or logs).
            result = self.command_runner.run(
                priv_cmd('stenc-enable', [device], ['stenc', '-f', device, '-e', 'on', '-a', '1', '-k', '-']),
                input_data=key_hex,
                name="stenc_enable",
                lock=self._changer_lock
            )

            if result.returncode == 0:
                self._log_event("info", f"Hardware encryption enabled on drive {drive}")
                return True
            else:
                error = result.stderr.strip() or f"stenc returned {result.returncode}"
                self._log_event("error", f"Failed to enable hardware encryption: {error}")
                return False

        except Exception as e:
            self._log_event("error", f"Exception during hardware encryption setup: {e}")
            return False

    def disable_hardware_encryption(self, drive: int = 0) -> bool:
        """Disable hardware encryption on the drive."""
        device = self._get_device(drive)
        self._log_event("info", f"Disabling hardware encryption on drive {drive}")

        try:
            from backend.utils.privileged import priv_cmd
            result = self.command_runner.run(
                priv_cmd('stenc-disable', [device], ['stenc', '-f', device, '-e', 'off']),
                name="stenc_disable",
                lock=self._changer_lock
            )
            if result.returncode == 0:
                self._log_event("info", f"Hardware encryption disabled on drive {drive}")
                return True
            return False
        except Exception as e:
            self._log_event("error", f"Failed to disable hardware encryption: {e}")
            return False
