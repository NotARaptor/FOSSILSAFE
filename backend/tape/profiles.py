"""Vendor capability profiles and persistent device path resolution for tape hardware."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional


@dataclass(frozen=True)
class VendorProfile:
    """Hardware compatibility profile matched by SCSI vendor/model inquiry strings."""

    id: str
    vendor_pattern: str
    model_pattern: str
    display_name: str
    element_offset_mode: str = "standard"
    mtx_unload_order: str = "slot_drive"
    ltfs_mount_options: List[str] = field(default_factory=list)
    reset_strategy: str = "mt_offline"
    verified: bool = False
    firmware_notes: str = ""

    def to_dict(self) -> Dict:
        return {
            "id": self.id,
            "display_name": self.display_name,
            "element_offset_mode": self.element_offset_mode,
            "mtx_unload_order": self.mtx_unload_order,
            "ltfs_mount_options": list(self.ltfs_mount_options),
            "reset_strategy": self.reset_strategy,
            "verified": self.verified,
            "firmware_notes": self.firmware_notes,
        }


VENDOR_PROFILES: List[VendorProfile] = [
    VendorProfile(
        id="ibm-ultrium-hh",
        vendor_pattern=r"^IBM$",
        model_pattern=r"ULTRIUM[- ]?(HH|TD)[4-9]",
        display_name="IBM Ultrium LTO-4 to LTO-9 Drive",
        mtx_unload_order="slot_drive",
        ltfs_mount_options=["sync_type=unmount"],
        reset_strategy="mt_offline",
        verified=True,
        firmware_notes="J451 firmware on ULTRIUM-HH6 may emit LTFS39802W RSOC warnings; monitor dumps without suppressing.",
    ),
    VendorProfile(
        id="ibm-ts-library",
        vendor_pattern=r"^IBM$",
        model_pattern=r"(03584|3573|3572|TS[0-9]{4})",
        display_name="IBM TS Series Tape Library",
        element_offset_mode="standard",
        mtx_unload_order="slot_drive",
        reset_strategy="mt_offline",
        verified=False,
        firmware_notes="Verify element addressing with mtx status before production use.",
    ),
    VendorProfile(
        id="fujitsu-eternus-lt",
        vendor_pattern=r"^FUJITSU$",
        model_pattern=r"ETERNUS LT",
        display_name="Fujitsu ETERNUS LT Tape Library",
        element_offset_mode="standard",
        mtx_unload_order="slot_drive",
        reset_strategy="mt_offline",
        verified=True,
        firmware_notes="Validated with ETERNUS LT40 S2 and IBM LTO-6 HH.",
    ),
    VendorProfile(
        id="quantum-scalar",
        vendor_pattern=r"^QUANTUM$",
        model_pattern=r"(SCALAR|ULTRIUM|SUPERLOADER)",
        display_name="Quantum Scalar / SuperLoader",
        element_offset_mode="standard",
        mtx_unload_order="drive_slot",
        reset_strategy="mt_offline",
        verified=False,
        firmware_notes="Some Quantum changers prefer drive_slot order on mtx unload.",
    ),
    VendorProfile(
        id="hpe-storeever",
        vendor_pattern=r"^(HP|HPE)$",
        model_pattern=r"(STOREEVER|MSL|ULTRIUM|1X8)",
        display_name="HPE StoreEver / MSL Series",
        element_offset_mode="standard",
        mtx_unload_order="slot_drive",
        reset_strategy="mt_offline",
        verified=False,
        firmware_notes="Confirm LTFS compatibility and library element numbering via hardware probe.",
    ),
    VendorProfile(
        id="spectra-logic",
        vendor_pattern=r"^SPECTRA$",
        model_pattern=r"(PYTHON|TFINITY|T[0-9]{2,4}|STACK)",
        display_name="Spectra Logic Tape Library",
        element_offset_mode="standard",
        mtx_unload_order="slot_drive",
        reset_strategy="mt_offline",
        verified=False,
        firmware_notes="Partitioned libraries require explicit changer device binding.",
    ),
]

GENERIC_PROFILE = VendorProfile(
    id="generic-scsi",
    vendor_pattern=r".*",
    model_pattern=r".*",
    display_name="Generic SCSI Tape / Changer",
    element_offset_mode="standard",
    mtx_unload_order="slot_drive",
    reset_strategy="mt_offline",
    verified=False,
    firmware_notes="No vendor-specific profile matched; run hardware probe and dry-run checks before production.",
)


def match_vendor_profile(vendor: Optional[str], model: Optional[str]) -> VendorProfile:
    """Return the first matching VendorProfile or GENERIC_PROFILE."""
    v = (vendor or "").strip().upper()
    m = (model or "").strip().upper()
    for profile in VENDOR_PROFILES:
        if re.search(profile.vendor_pattern, v, re.IGNORECASE) and re.search(profile.model_pattern, m, re.IGNORECASE):
            return profile
    return GENERIC_PROFILE


def resolve_persistent_by_id_paths(
    device_path: Optional[str],
    *,
    by_id_dir: str = "/dev/tape/by-id",
    serial: Optional[str] = None,
) -> Dict:
    """Locate persistent /dev/tape/by-id symlinks matching a volatile /dev/nst* or /dev/sg* path."""
    matches: List[str] = []
    drift_warning: Optional[str] = None

    if not device_path:
        return {"device_path": device_path, "by_id_paths": matches, "persistent": False, "drift_warning": None}

    is_persistent = device_path.startswith("/dev/tape/by-id/") or device_path.startswith("/dev/fossilsafe-")
    try:
        target_real = os.path.realpath(device_path)
    except OSError:
        target_real = device_path

    if os.path.isdir(by_id_dir):
        try:
            for name in sorted(os.listdir(by_id_dir)):
                candidate = os.path.join(by_id_dir, name)
                try:
                    if os.path.realpath(candidate) == target_real:
                        matches.append(candidate)
                except OSError:
                    continue
        except OSError:
            pass

    if not is_persistent and matches:
        drift_warning = (
            f"Device {device_path} uses a volatile kernel name; prefer persistent path {matches[0]}."
        )
    elif not is_persistent and serial:
        drift_warning = (
            f"Device {device_path} (serial {serial}) has no /dev/tape/by-id symlink; "
            "configure udev rules to avoid device-name drift across reboots."
        )

    return {
        "device_path": device_path,
        "resolved_path": target_real,
        "by_id_paths": matches,
        "persistent": is_persistent or bool(matches),
        "drift_warning": drift_warning,
    }
