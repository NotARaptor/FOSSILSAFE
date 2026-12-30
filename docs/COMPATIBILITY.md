# Hardware & Software Compatibility Notes

Navigation: [Documentation Hub](README.md) · [Hardware](HARDWARE.md) · [Library Scanning](SCANNING.md) · [Encryption & KMS](ENCRYPTION_AND_KMS.md)

> **Tested hardware limitation**: Verified only on Fujitsu ETERNUS LT40 S2 with IBM LTO-6 HH drive; other hardware is untested.

This document summarizes what FossilSafe expects from tape libraries and drives, what is configurable in [Configuration](CONFIGURATION.md), and what remains unverified.

---

## Expected General Compatibility

FossilSafe targets **LTFS-capable LTO drives** (`mkltfs`, `ltfs`, `ltfsck`) and **SCSI medium changers** exposing `mtx`-compatible status and inventory output. Untested hardware may differ in `mtx` argument ordering, element numbering, or `VolumeTag` formatting.

---

## Compatibility Matrix

| Area | Implemented Behavior | Configurable Settings | Unverified / Limitations |
|---|---|---|---|
| `mtx` commands | Uses `mtx status`, `mtx inventory`, `mtx load`, `mtx unload`, `mtx transfer` | `tape.mtx_unload_order` (`slot_drive` or `drive_slot`) | Vendor-specific `mtx` error strings and edge cases in status output |
| Slot/drive numbering | Uses slot and drive numbers as reported by `mtx status` | None | Zero-based vs one-based vendor element anomalies |
| Barcodes / `VolumeTag` | Parses `VolumeTag` from `mtx status`; falls back to placeholder IDs | Manual aliases via UI / `/api/tapes/{barcode}/alias` | Non-standard barcode formats |
| Device paths | `/dev/nst*` for drives, `/dev/sg*` for changers; prefers udev symlinks | `tape.drive_device`, `tape.drive_devices`, `tape.changer_device`, `libraries[]` | Custom vendor udev rules |
| `mt` / timeouts | `mt` used for drive status, load, and `quick`/`secure` erase | `tape.timeouts.*`, `tape.erase_timeout_seconds`, `tape.quick_erase_*` | Vendor-specific `mt status` output formats |
| LTFS toolchain | Invokes `mkltfs`, `ltfs`, `ltfsck`, plus `fuser` (`psmisc`) | `tape.timeouts.ltfs` (`900s`), `tape.timeouts.ltfsck` (`5400s`) | External OS LTFS drivers read uncompressed/unencrypted files directly; compressed/encrypted jobs require matching decode tooling. `ltfsck` (even `-l`) can update LTFS index generations on dirty media and is not guaranteed read-only. IBM `ULTRIUM-HH6` (`J451`) + LTFS `2.4.5.1` may emit `LTFS39802W` / `ltfs_*.dmp` diagnostics on media-change probes. |
| Software encryption | Chunked AES-256-GCM + Scrypt (`EncryptionManager`) | Zero-knowledge passphrase per job | Non-LTO media; see [Encryption & KMS](ENCRYPTION_AND_KMS.md) |
| Hardware encryption | `stenc` integration (`local` or `vault` KMS) | KMS configuration (`local` or `vault`) | Currently unavailable in this alpha release |
| Predictive health | Queries TapeAlerts (SCSI Log Page `0x2E`) via `sg_logs` | Alert persistence and 30-day score calculation | SAS controller pass-through behavior across vendors |

---

## Required Device Types

- **Medium Changer**: SCSI generic device type `8` (`/dev/fossilsafe-changer` or `/dev/sgX`). FossilSafe validates that a configured changer is not a tape drive.
- **Tape Drive**: Non-rewind SCSI tape device (`/dev/nst*`, or `/dev/fossilsafe-drive-nst`) plus generic SCSI node (`/dev/sg*`) for `sg_logs` / `ltfs`.

See [Library Scanning](SCANNING.md) for verification steps and `tape_cmd` log inspection.

Vendor capability profiles (IBM, Fujitsu, Quantum, HPE, Spectra Logic) and persistent `/dev/tape/by-id/` drift detection are exposed read-only via `GET /api/diagnostics/hardware-probe` (optional `?format=markdown`) and `fsafe-cli system probe`. See [End-of-Media (EOM) Testing](EOM_TESTING.md) for `ENOSPC` rollover simulation status.
