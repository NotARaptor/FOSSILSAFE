# Tape Hardware, Media Lifecycle & Calibration Guide

Navigation: [Documentation Hub](README.md) · [Library Scanning](SCANNING.md) · [Compatibility](COMPATIBILITY.md) · [Configuration](CONFIGURATION.md) · [Troubleshooting](TROUBLESHOOTING.md)

---

## Library Mode vs. Drive-Only Mode

- **Library Mode**: Uses a SCSI medium changer (`/dev/sgX` or `/dev/fossilsafe-changer`, SCSI type `8`) and one or more tape drives (`/dev/nstX` or `/dev/fossilsafe-drive-nst`). FossilSafe loads, unloads, and moves cartridges automatically via `mtx`.
- **Drive-Only Mode**: Automatically activated when no changer device is configured or present (`drive_only_mode = True`). Uses `mt -f <dev> status`/`load` and prompts operators via the UI/API (`/api/drive-only/insert-tape`, `/api/drive-only/eject-tape`) for manual insertion, removal, and tape naming.

Multi-library setups can be declared via the `libraries` array in `/etc/fossilsafe/config.json` (see [Configuration](CONFIGURATION.md)).

---

## Device Discovery & Udev Symlinks

FossilSafe discovers SCSI drives and medium changers using `lsscsi -g` with `/sys/class/scsi_tape/st*` and `/dev/sg*` fallbacks (`backend/tape/devices.py`). Non-rewind devices (`/dev/nst*`) are always preferred over rewinding `/dev/st*` devices.

`scripts/install.sh` creates persistent symlinks via `/etc/udev/rules.d/99-fossilsafe-tape.rules`:
- `/dev/fossilsafe-changer` — medium changer (`sg`, SCSI type `8`)
- `/dev/fossilsafe-drive-sg` — drive generic SCSI node (`sg`, SCSI type `1`)
- `/dev/fossilsafe-drive-nst` — primary non-rewind drive (`/dev/nst*`)

Required host tooling (`lsscsi`, `sg3-utils`, `mt-st`, `psmisc` for `fuser`, `mtx` when a changer is present, plus `mkltfs`, `ltfs`, `ltfsck`) is covered in [Installation](INSTALL.md#packages-installed--host-prerequisites).

---

## Drive Path Calibration (Logical-to-Physical)

In multi-drive libraries, OS kernel device assignment (`/dev/nst0`, `/dev/nst1`) may differ from physical `mtx` drive element indices.

- **Calibration Wizard** (**Equipment** page, `/api/library/calibration/*`): Loads a tape with a known barcode into a target `mtx` drive index and probes `/dev/nst*` devices to correlate physical and logical indices, persisting `tape.drive_devices` / `tape.drive_mapping` in `config.json`. (Unsupported in drive-only mode.)
- **Manual identification**:
  1. Load a tape: `mtx -f /dev/sgX load <slot> <drive>`
  2. Read MAM barcode: `tapeinfo -f /dev/nstY`
  3. Repeat across `/dev/nstY` nodes until matched.

---

## Media Lifecycle, LTFS, WORM & Reclamation

| Operation | Mechanism / API | Notes |
|---|---|---|
| **LTFS Format** | `mkltfs` via `POST /api/tapes/{barcode}/format` or `/api/library/bulk-format` | **`admin` required.** Requires confirmation (`barcode` or `BULK_FORMAT`). Blocks WORM-locked and cleaning tapes. |
| **Before an LTFS mount** | `sg_turs -v` (sg3-utils) | On a generic SCSI drive node, the controller checks readiness before LTFS queries supported commands. It retries once after a medium-change notification. Other errors and repeated notifications stop the mount. Check the drive and cartridge before retrying. |
| **Mount / Check** | `ltfs` / `ltfsck` | Timeouts controlled by `tape.timeouts.ltfs` (`900s`) and `ltfsck` (`5400s`). **Warning:** `ltfsck` (even `-l`) is not strictly read-only and may rewrite/increment LTFS index generations on dirty media. |
| **Unmount & Drive Release** | `verify_ltfs_device_release()` | Verifies OS unmount (never `umount -f`), LTFS daemon exit, process and device release (`/proc` and `fuser -a` via restricted sudo for the service user), `sg_logs` readiness, and `mt offline` before `mtx unload`. Unresolved release latches `drive_release_blocked` in `state.json` until reconciled (`POST /api/library/reconcile`). |
| **Load / Unload / Move** | `mtx load`, `mtx unload`, `mtx transfer` | Uses `tape.mtx_unload_order` (`slot_drive` default or `drive_slot`). |
| **Mail-Slot Import/Export** | `POST /api/tapes/import`, `POST /api/tapes/{barcode}/export` | Moves cartridges between storage slots and import/export mail slots. |
| **Wipe** | `POST /api/tapes/{barcode}/wipe` or `/api/library/bulk-wipe` | **`admin` required.** Modes (`erase_mode`): `quick` (`mt rewind` + `mt weof` at BOT), `format` (`mkltfs`), or `secure` (`mt erase` full drive media erase with `sg_requests --progress` polling). Blocks WORM and cleaning tapes. |
| **WORM Retention Lock** | `POST /api/tapes/{barcode}/lock` | Sets logical WORM lock (`expires_at`) in catalog, preventing format/wipe/reclaim. |
| **Tape Reclamation** | `GET /api/tapes/reclaim/candidates`, `POST /api/tapes/reclaim/start` | Consolidates low-utilization tapes onto a destination tape under `RECLAIM/<orig_barcode>/` (hardcodes drive `0`; does not auto-erase source tapes). |
| **Barcodes & Aliases** | `VolumeTag` from `mtx status` or manual alias | Missing barcodes get placeholders (`SLT###` / `DRV##LD`); alias via `/api/tapes/{barcode}/alias`. Drive-only mode requires manual names. |

**Drive ownership checks.** Install `psmisc` and `sg3-utils` even when skipping apt. Update the installer-managed sudoers rules with the controller. An unprivileged `fuser` can miss a drive held by another account. The service checks individual canonical Linux nodes (`sg`, `st`, `nst` with 1–3 digits), including the sibling rewinding or non-rewinding node when present. Missing permissions, unexpected output or an unavailable configured drive block release. Check service logs and device mappings before reconciliation. Never force unload. This check is a point-in-time observation. Keep other tape utilities idle during jobs.

> **LTFS Portability Note:** Standard OS LTFS drivers on external workstations can directly read files written with `compression: none` and `encryption: none`. Cartridges written with FossilSafe compression (`zstd`, `gzip`, `lz4`) or chunked AES-256-GCM software encryption (`FSLTO02\0`) require FossilSafe restore or compatible external decompression/decryption tooling.

---

## Cleaning, Predictive Health (TapeAlert) & Self-Test

- **Drive Cleaning (`backend/drive_maintenance.py`, `/api/drive/clean`, `/api/drive/cleaning-tapes`)**: Detects cleaning requests in `mt status`, loads an available cleaning cartridge (`CLN*` or `*CU`), waits `30s`, unloads, and decrements remaining uses. Data operations reject cleaners identified by inventory flags or media type, a `CLN` prefix, or a `CU`, `CLN` or `CLEAN` suffix, ignoring case. Use the dedicated cleaning operation. A normal drive load or calibration request cannot substitute for it.
- **TapeAlerts (SCSI Log Page `0x2E`)**: `sg_logs -p 0x2e <sg>` interrogates drive health during operations, maps SSC-3 codes `1–60` to `critical`/`warning`/`info`, emits `TAPE_ALERT` webhooks, and feeds the 30-day drive health score (`/api/system/health/drives`: `<50` critical, `<85` degraded, `>=85` healthy).
- **Appliance Self-Test (`/self-test`, `POST /api/diagnostics/run`)**: Runs device/permission checks, `mtx`/`mt` probes, gzip compression check, and binary SHA-256 hashing (`ltfs`, `mtx`, `python3`), saving JSON/TXT reports.

---

## Virtual Tape Library (VTL) Simulator

For hardware-free development and integration testing, FossilSafe includes a filesystem-backed VTL (`backend/tape/vtl.py`):

```bash
VTL_ENABLED=1 VTL_ROOT=/tmp/fossil_safe_vtl VTL_DRIVES=2 VTL_SLOTS=24
```

A new simulator seeds one cartridge per generation from LTO-5 through LTO-9, up to its slot count. Set `VTL_MEDIA_SUFFIX=L9` to seed a new simulator with one media type. Use `VTL_DRIVE_ONLY=1` to simulate a standalone drive.
