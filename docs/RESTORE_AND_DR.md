# Restore, Catalog Reconstruction & Disaster Recovery

Navigation: [Documentation Hub](README.md) · [Backup & Archival](BACKUP_AND_ARCHIVAL.md) · [Encryption & KMS](ENCRYPTION_AND_KMS.md) · [Hardware](HARDWARE.md) · [API Reference](API.md)

---

## Selective & Multi-Tape File Restore

Use the **Restore** page (`/restore`) or `POST /api/restore/start` (alias `POST /api/restore`):

1. **Search catalog**: `POST /api/files/search` (by `query`, `extension`, `job_id`, `tape_barcode`) or browse `/api/backup-sets`.
2. **Destination & safety checks (`RestoreService` / `AdvancedRestoreEngine`)**:
   - Restoring to system or appliance paths (`/`, `/etc`, `/bin`, `/sbin`, `/usr/bin`, `/usr/sbin`, `/opt/fossilsafe`, `/var/lib/fossilsafe` outside `/var/lib/fossilsafe/restore`, `/boot`, `/proc`, `/sys`, `/dev`, `/root`, `/private/etc`, `/private/var`) is blocked (`HTTP 403`).
   - Symlinks and path traversal segments on tape or destination are rejected.
   - `confirm: true` is mandatory. Optional flags: `overwrite` (default `false`), `simulation_mode` (reads, decrypts, decompresses, and verifies SHA-256 without writing files), and `encryption_password` (for zero-knowledge encrypted backups).
3. **Tape ordering & manual prompts**:
   - Loaded tapes are processed first, followed by remaining tapes sorted by barcode and LTFS `tape_position` (`user.ltfs.startblock`).
   - In drive-only mode or if auto-load fails, the restore job enters `waiting_for_tape`, emits Socket.IO `restore_tape_needed`, and waits up to `3600s` for `POST /api/restore/{restore_id}/confirm-tape`. Restore engine currently targets drive `0`.

> **Bare-Metal Recovery Kit (`restoreType: "system"`):** Export an encrypted, passphrase-protected recovery kit via `POST /api/recovery/kit/export` (interactive admin session required; uses `sqlite3.backup` + `FSLTO03\x00` streaming encryption, mode `0600`). Restore via `POST /api/restore/start` with `"restoreType": "system"`, `recovery_kit_path`, and `passphrase` (returns `HTTP 400` if required fields are missing). Symlinks, device nodes, path traversal entries, and mismatched manifest SHA-256 digests are rejected before modifying live paths.

### Large-File LTFS Splitting

Files exceeding remaining cartridge capacity can be split into ordered parts (`<rel_path>.part.001..N`) with per-part and whole-file SHA-256 digests (`backend/tape/chunk_splitter.py`). Reassemble parts offline with `scripts/reassemble_split.py`. Ordinary files that fit on a single cartridge remain directly LTFS-readable.

---

## Self-Describing Tapes & Ed25519 Catalog Signatures

Standard LTFS backups store a signed catalog per job in `FOSSILSAFE_CATALOGS/`. The root `FOSSILSAFE_CATALOG.json` describes the latest job only. Some older alpha tapes have an invalid signature on this copy even when the per-job catalogs verify. If verification fails, preserve the tape, verify the corresponding per-job catalog against a separately trusted public key and check the restored payload checksums. Stop if that verification fails. Never disable signature checks. Keep the catalogs, index and `FOSSILSAFE_VERSIONS/` together. The latter preserves earlier files when a new backup reuses a path. Use the catalog’s `file_path_on_tape` for storage and `path` for the original relative name.

For version 2.0, group by `run_id` and sort by `tape_sequence.volume_number`. Each signed volume points to its predecessor by barcode and catalog hash. The final signed volume lists the actual members and total. Earlier totals are unknown. A next candidate is a hint. A missing final volume, duplicate, broken link or unknown signing key prevents a trusted complete rebuild. Legacy signatures can authenticate individual catalogs without proving volume completeness. For an incremental run, include earlier tapes matching each inherited path and SHA-256. A changed or removed file in a later snapshot does not erase its earlier copy.

**Older tapes.** Some earlier writers produced a latest-job file with a signature that fails verification. Preserve the cartridge. Verify the individual job files against the independently trusted key and check all volume links before importing. Never bypass a failed signature. Older indexes may list filenames without binding the file contents.

### Recover on a replacement appliance

1. Install a clean appliance using [the appliance instructions](INSTALL.md). Leave the original database and media intact. Keep the replacement isolated from live jobs. Use a separate recovery data directory when another appliance identity already exists.
2. On the clean host, compare the original `appliance.pub` against a fingerprint recorded off the appliance. The key embedded in a tape alone cannot establish provenance. Use the original **public** key for recovery. Never replace a live signing keypair. The normal key location is `/var/lib/fossilsafe/keys/appliance.pub`.
3. With the verified key at `/mnt/recovery/appliance.pub`, run this on a fresh recovery host before the first backup. It stops if the host already has keys.

```bash
(
  set -eu
  keys=/var/lib/fossilsafe/keys
  sudo test ! -e "$keys/appliance.key"
  sudo test ! -e "$keys/appliance.pub"
  sudo install -d -m 0700 -o fossilsafe -g fossilsafe "$keys"
  sudo install -m 0600 -o fossilsafe -g fossilsafe /mnt/recovery/appliance.pub "$keys/appliance.pub"
)
```

4. This public-key-only setup is for isolated recovery. Signing new backups requires a complete keypair. Follow the reconstruction steps below. Select the needed files from the correct run and restore to a fresh directory. Supply the original passphrase for software encryption. Compare every restored path, byte count and hash with an independently saved manifest. A tape scan cannot recreate users, credentials, schedules or the entire operating system.

### Independent LTFS recovery

Start with `FOSSILSAFE_README.txt` on a read-only mount. A standard file-based LTFS job refreshes these files when it publishes a catalog. Older cartridges and other writing modes may lack them. An existing cartridge changes only when written.

| Root file | How to use it |
|---|---|
| `FOSSILSAFE_README.txt` | Find the cartridge barcode, local run IDs, sequence numbers and decoding steps. Only a final signed volume confirms the member list. |
| `FOSSILSAFE_MANIFEST.csv` | Choose one run. For each resident row, copy `stored_path` to a fresh destination under `original_path`. Paths are relative. Read the UTF-8 CSV as text, decode %HH escapes once, and check paths before copying. The signed job catalog records the source roots. For inherited rows, locate the earlier matching backup set, path and original hash. |
| `FOSSILSAFE_CHECKSUMS.sha256` | From the root of a trusted tape, run `sha256sum -c FOSSILSAFE_CHECKSUMS.sha256` with GNU Coreutils. This reads all listed payloads. Compare the decoded files to `original_sha256` separately. Older compressed or encrypted payloads may lack a stored hash and are omitted from this list. |

The signed index binds the three recovery files, the latest catalog and the per-job catalog inventory. A valid checksum alone does not establish who wrote a file. Keep an independently trusted public key and an off-tape record of expected run IDs and index hashes. An older valid snapshot can otherwise appear intact. A damaged guide or index fails volume validation. Independently authenticated job catalogs may still support recovery. Preserve the tape and investigate before appending.


Use a compatible drive and LTFS implementation. Mount a cartridge read-only, for example on an isolated Linux recovery machine with an already loaded cartridge and the matching SG device. Never run these commands while the appliance controls the drive.

```bash
(
  set -eu
  mountpoint=$(mktemp -d)
  ltfs "$mountpoint" -o devname=/dev/fossilsafe-drive-sg -o ro
  trap 'umount "$mountpoint"' EXIT
  find "$mountpoint/FOSSILSAFE_CATALOGS" -type f -name '*.json' -print
  python3 -m json.tool "$mountpoint/FOSSILSAFE_CATALOG.json"
)
```

For plain files, copy the indexed object to a fresh destination before unmounting and verify with `sha256sum`. The catalog checksum is over plaintext. For compressed files, decompress with the recorded gzip, zstd or LZ4 codec. For FSLTO02, authenticate and decrypt before decompression. The frame layout and an independent Python reader are in the development checkout under `backend/utils/encryption.py` and `devtools/acceptance/run.py` respectively. Never publish unverified recovered bytes. If provenance is unknown, isolate any extracted files and report them as untrusted.

---

## Catalog Reconstruction & Emergency Dump (`/recovery`)

1. **Scan single tape (`POST /api/recovery/scan-tape`)**: Mounts the tape on drive `0`, validates Ed25519 catalog signatures, and stages discovered catalogs.
2. **Rebuild and import** — Call `POST /api/recovery/rebuild` with the selected `tape_barcodes` in a single request (optionally passing `trusted_public_keys` when restoring onto a clean appliance). Both `POST /api/recovery/scan-tape` and `POST /api/recovery/rebuild` return a session-bound `discovery_token` that `POST /api/recovery/import` **requires** in its JSON payload (`HTTP 400` if omitted, `HTTP 409` if stale or from another session). Inspect `incomplete_or_invalid`, `missing_dependencies` and `legacy_sequence_unknown`. Resolve missing volumes or key issues before proceeding. Then call `POST /api/recovery/import` with `{"discovery_token": "..."}` to populate the searchable index transactionally with `PRAGMA foreign_keys = ON` (`backup_sets` -> existing or offline catalog-only `tapes` -> mapped `jobs` + `recovered_catalog_runs` provenance -> `archived_files`, avoiding `job_id` collisions across imported runs; returns `HTTP 409` if every candidate set is rejected/incomplete). Staging is process-local. Repeat the scan if the service restarts. Confirm the results under Restore. For legacy databases with preexisting orphaned references, `Database.audit_catalog_integrity()` and `Database.repair_catalog_references(dry_run=True, verified_catalogs=...)` audit and transactionally repair only verified provenance while flagging conflicts and rolling back on failure.
3. **Emergency Dump (`POST /api/recovery/emergency-dump`, admin-only)**: Extracts raw tape contents directly to a validated destination directory (`AdvancedRestoreEngine.dump_tape()`) when catalog structures are unavailable.

---

## External Catalog Backup & Off-Site Sync

Before replacing the database, preserve its [audit checkpoint and verification key](SECURITY.md#audit-verification-limits). The catalog archive does not carry the separate audit checkpoint. Restoring an older database can block audit writes until you recover and verify a matching pair.

- **Dedicated DR Tape (`POST /api/catalog/export`, `POST /api/catalog/import`)**:
  - Exports an online SQLite backup (`fossilsafe_dr.db`), `config_backup.json`, `backup-snapshots/*.json`, and Ed25519-signed `FOSSILSAFE_EXTERNAL_CATALOG.json` to a dedicated tape.
  - Import verifies signature, artifact SHA-256 hashes, and SQLite `PRAGMA integrity_check`, creates `.pre_dr_*.bak` backups, and replaces live database and configuration files. Preserve an independent backup of both before import.
- **JSON File Import (`POST /api/catalog/import-file`)**: Imports an exported JSON catalog payload directly.
- **Off-Site Cloud Sync (`POST /api/catalog/sync` + 24h scheduler)**: Syncs catalog backups to S3/MinIO or SMB configured under `cloud_sync` in `/etc/fossilsafe/config.json` (see [Configuration](CONFIGURATION.md)).
- **Removable USB Media (`/api/external-media*`)**: Lists, mounts (`/mnt/fossilsafe/external/`), and unmounts external drives for manual local backup/import workflows.

---

## Tape Verification Workflows

FossilSafe implements two distinct verification paths:

1. **Standalone Tape Verification (`POST /api/restore/verify-tape`)**: Uses `AdvancedRestoreEngine.verify_tape_integrity()`. Verifies Ed25519 catalog signatures, decrypts (if `encryption_password` is provided) and decompresses (`zstd`/`gzip`/`lz4`) each file, and checks SHA-256 against the catalog without requiring the local DB.
2. **Job verification (`POST /api/verification/start`)** — Compares drive 0 payloads against SQLite records after staged decryption and decompression. Supply `encryption_password` for software-encrypted media. A missing reference or checksum is unverified. Missing files, read errors, hash failures and zero verified files fail the job. A partially verified job with no failures returns a warning. A successful individual tape check does not establish that a multi-volume set is complete.
3. **Guided LTFS Index Inspection & Rollback (admin):** Use `GET /api/tapes/<barcode>/ltfs-generations` (read-only) and `POST /api/tapes/<barcode>/ltfs-rollback` (typed confirmation `ROLLBACK <BARCODE> GEN <N>`) or `POST /api/tapes/<barcode>/ltfs-repair` on unmounted media with no active jobs. All privileged `ltfsck` operations run through `/usr/local/libexec/fossilsafe-priv` and log before/after generations to the audit trail.
4. **Offline PDF/CSV Reports & Barcode Labels:** Download offline-rendered PDFs and formula-safe CSVs for jobs, cartridges, and verification reports (`/api/jobs/<id>/report.{pdf,csv}`, `/api/tapes/<barcode>/manifest.{pdf,csv}`, `/api/verification/reports/<id>/report.pdf`), or generate printable Code-39 LTO barcode sheets via `POST /api/tapes/barcodes/pdf` (print at 100% scale).
