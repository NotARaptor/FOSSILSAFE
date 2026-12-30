#!/usr/bin/env python3
"""End-of-media (EOM) exhaustion harness for offline simulation and approved testing.

By default this harness runs strictly against isolated temporary directories and
simulated ``ENOSPC`` faults. Physical cartridge exhaustion is refused unless
``--confirm-physical-eom`` and an explicit ``--barcode`` allowlist are supplied.
"""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import shutil
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional


class VolumeFullError(OSError):
    """Raised when a simulated or real volume reaches capacity or reserve limit."""


@dataclass
class SimulatedVolume:
    barcode: str
    path: Path
    capacity_bytes: int
    reserve_bytes: int
    used_bytes: int = 0

    @property
    def usable_remaining(self) -> int:
        return max(0, self.capacity_bytes - self.reserve_bytes - self.used_bytes)


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def run_offline_eom_simulation(
    *,
    file_sizes: Optional[List[int]] = None,
    volume_capacity_bytes: int = 128 * 1024,
    reserve_bytes: int = 16 * 1024,
    max_volumes: int = 4,
    fail_on_catalog_enospc: bool = False,
) -> Dict:
    """Exercise multi-volume ENOSPC rollover, partial cleanup, and catalog reserve offline."""
    sizes = file_sizes or [32 * 1024, 48 * 1024, 40 * 1024, 28 * 1024, 64 * 1024]
    if max_volumes < 1:
        raise ValueError("max_volumes must be >= 1")

    with tempfile.TemporaryDirectory(prefix="fsafe_eom_sim_") as tmp:
        root = Path(tmp)
        src_dir = root / "source"
        src_dir.mkdir()

        manifest: Dict[str, Dict] = {}
        for idx, size in enumerate(sizes):
            p = src_dir / f"payload_{idx:03d}.bin"
            data = (f"eom-{idx}-".encode("ascii") * ((size // 8) + 1))[:size]
            p.write_bytes(data)
            manifest[p.name] = {"size": size, "sha256": _sha256_file(p)}

        volumes: List[SimulatedVolume] = []
        placements: Dict[str, str] = {}
        partial_cleanups: List[str] = []
        enospc_events: List[Dict] = []

        def _new_volume(num: int) -> SimulatedVolume:
            vol_dir = root / f"SIM{num:03d}L6"
            vol_dir.mkdir()
            return SimulatedVolume(
                barcode=f"SIM{num:03d}L6",
                path=vol_dir,
                capacity_bytes=volume_capacity_bytes,
                reserve_bytes=reserve_bytes,
            )

        current = _new_volume(1)
        volumes.append(current)

        for name in sorted(manifest):
            src = src_dir / name
            size = manifest[name]["size"]
            if size + reserve_bytes > volume_capacity_bytes:
                raise VolumeFullError(errno.ENOSPC, f"File {name} ({size}B) exceeds single volume usable capacity")

            placed = False
            while not placed:
                dest = current.path / name
                if size <= current.usable_remaining:
                    shutil.copyfile(src, dest)
                    current.used_bytes += size
                    placements[name] = current.barcode
                    placed = True
                else:
                    # Simulate writing until ENOSPC, then verify clean partial removal.
                    dest.write_bytes(b"\x00" * min(1024, current.usable_remaining))
                    os.unlink(dest)
                    partial_cleanups.append(f"{current.barcode}:{name}")
                    enospc_events.append({
                        "volume": current.barcode,
                        "file": name,
                        "file_size": size,
                        "usable_remaining": current.usable_remaining,
                    })
                    if len(volumes) >= max_volumes:
                        raise VolumeFullError(errno.ENOSPC, "No additional volumes available for rollover")
                    current = _new_volume(len(volumes) + 1)
                    volumes.append(current)

        # Verify reserve headroom remains for catalog writes on every volume.
        catalog_ok = True
        for vol in volumes:
            cat_path = vol.path / "FOSSILSAFE_CATALOG.json"
            cat_payload = json.dumps({
                "tape_barcode": vol.barcode,
                "reserve_bytes": vol.reserve_bytes,
                "used_bytes": vol.used_bytes,
                "files": [k for k, v in placements.items() if v == vol.barcode],
            }).encode("utf-8")
            if fail_on_catalog_enospc:
                catalog_ok = False
                raise VolumeFullError(errno.ENOSPC, f"Simulated catalog ENOSPC on {vol.barcode}")
            if len(cat_payload) > vol.reserve_bytes:
                raise VolumeFullError(errno.ENOSPC, f"Catalog exceeds reserve on {vol.barcode}")
            cat_path.write_bytes(cat_payload)

        # Independent read-back verification across all simulated volumes.
        verified = 0
        for name, expected in manifest.items():
            vol_bc = placements[name]
            vol = next(v for v in volumes if v.barcode == vol_bc)
            actual_sha = _sha256_file(vol.path / name)
            if actual_sha != expected["sha256"]:
                raise RuntimeError(f"Checksum mismatch for {name} on {vol_bc}")
            verified += 1

        return {
            "mode": "offline_simulation",
            "physical_eom_tested": False,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "volumes_used": [v.barcode for v in volumes],
            "files_verified": verified,
            "total_files": len(manifest),
            "enospc_rollovers": len(enospc_events),
            "partial_cleanups": partial_cleanups,
            "catalog_ok": catalog_ok,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description="FossilSafe EOM exhaustion harness")
    parser.add_argument("--confirm-physical-eom", action="store_true", help="Required for physical media tests")
    parser.add_argument("--barcode", action="append", default=[], help="Approved disposable cartridge barcode")
    args = parser.parse_args()

    if args.confirm_physical_eom:
        if not args.barcode:
            parser.error("--confirm-physical-eom requires at least one --barcode allowlist entry")
        print(json.dumps({
            "status": "blocked",
            "reason": "Physical EOM execution requires interactive operator approval and dedicated disposable media.",
            "approved_barcodes": args.barcode,
        }, indent=2))
        return 2

    report = run_offline_eom_simulation()
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
