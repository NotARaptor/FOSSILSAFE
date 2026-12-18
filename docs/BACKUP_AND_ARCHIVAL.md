# Backup Sources, Jobs, Scheduling & Archival Safety

Navigation: [Documentation Hub](README.md) · [Configuration](CONFIGURATION.md) · [Restore & DR](RESTORE_AND_DR.md) · [Encryption & KMS](ENCRYPTION_AND_KMS.md) · [API Reference](API.md)

---

## Choosing cartridges

Use data cartridges for every volume, including secondary copies and later volumes in a spanning job. A cleaning cartridge can appear as available in inventory because it is available for drive maintenance. It cannot be used for a backup. The CLI and web pickers exclude it. A mixed request containing even one cleaner fails validation. Remove the cleaner and run preflight again.

If an older schedule contains cleaning media, edit its tape list before enabling it. The scheduler checks the list again at execution. See [drive cleaning](HARDWARE.md#cleaning-predictive-health-tapealert--self-test).

## Supported Backup Sources & Alpha Status

Backup sources are managed in **Settings > Sources** (`/api/sources`) with credentials encrypted at rest using Fernet (AES-128-CBC + HMAC-SHA256) via `/var/lib/fossilsafe/credential_key.bin`.

| Source Type | `POST /api/sources` & Test | `POST /api/jobs` Backup Execution | Prerequisites & Caveats |
|---|---|---|---|
| **SMB / CIFS** (`smb`) | Supported | **Supported** | Uses `smbclient` / `smbget` / CIFS mount (`cifs-utils`). Only source type accepted by `POST /api/schedules`. |
| **Local Path** (`local`) | Supported (`test` returns 400) | **Supported** | Validated via `validate_local_path`. Also used for browser chunked uploads (`//browser/<path>`). |
| **NFS** (`nfs`) | Supported | **Supported** | Uses `showmount -e` and `sudo mount -t nfs -o ro,soft,timeo=10,nosuid,nodev` under `/mnt/fossilsafe/nfs/` (requires host `nfs-common`). |
| **SSH / SCP** (`ssh`) | Supported | **Alpha-blocked in `JobService`** | `JobService.create_job()` currently rejects `source_type` outside `('smb', 'local', 'nfs')`. Engine code uses appliance Ed25519 key (`<data_dir>/ssh/appliance_ssh_key`) + `ssh`/`scp` (requires remote `stat` & `sha256sum`). |
| **Rsync** (`rsync`) | Test/dry-run only | **Alpha-blocked / Partial** | Rejected by `JobService.create_job()`. Engine routes `rsync` through `SSHSource` + `scp` with field-name mismatches (`rsync_host` vs `host`). |
| **S3 / B2 / rclone** (`s3`, `b2`) | Ephemeral env test only | **Alpha-blocked / Incomplete** | Rejected by `JobService.create_job()`. `POST /api/sources` does not persist S3/B2 credentials or write `rclone.conf`; `b2` is unsupported for backups. |

Browser file uploads (`POST /api/uploads/session`, `/chunk/{id}`, `/finalize/{id}`) stage uploaded files locally in `<data_dir>/staging/` (`16 MiB` max per HTTP request).

---

## Job Types, Incremental Snapshots & Spanning

- **Job types (`POST /api/jobs`)**: `backup`, `archive`, and `health_check` (requires `source_job_id`). Verification jobs run via `POST /api/verification/start` and restores via `POST /api/restore/start`.
- **Mandatory First-Run Preflight**: Creating a job with a brand-new `name` requires `"preflight_passed": true` (run `POST /api/jobs/preflight` first).
- **Compression**: `none`, `zstd`, `gzip`, or `lz4`.
- **Incremental Backups (`backup_mode: "incremental"`)**: Computes SHA-256 hashes of source files (`_scan_source_with_hashes`) and compares them against the latest JSON snapshot under `/var/lib/fossilsafe/backup-snapshots/<backup_set_id>/` and catalog checksums. Only `NEW`, `CHANGED_HASH`, `MISSING_ON_TAPE`, or `UNKNOWN` files are written; confirmed writes update the new snapshot.
- **Multi-Tape Spanning (`multi_tape_mode` DB setting)**:
  - `ltfs` (default): Packs whole files sequentially across selected LTFS tapes. Files larger than a single cartridge's free capacity fail (`file_too_large`).
  - `tar` uses an experimental multi-volume stream with a private per-job helper and authenticated change events. It does not produce ordinary LTFS files. Keep LTFS media separate. See [recovery and volume sequencing](RESTORE_AND_DR.md).
- **Tape Duplication (`duplicate: true`)**: Writes sequential A/B copies to two tapes linked by `copy_set_id`. Currently limited to SMB/local/pre-mounted paths and does **not** apply compression or encryption.
- **Streaming Pipeline**: Feature-flagged **OFF** by default (`streaming_backup_enabled='false'` in SQLite `settings`). Tune `streaming_max_queue_gb` (`10`), `streaming_max_queue_files` (`1000`), and `streaming_producer_threads` (`2`) via `POST /api/system/streaming`.

---

## Scheduling (6-Field Cron & SMB Restriction)

FossilSafe runs APScheduler (`BackgroundScheduler` in **UTC**, `coalesce=True`, `max_instances=1`, `misfire_grace_time=3600`):

- **Strict 6-field cron expression**: `second minute hour day month day_of_week` (for example `0 0 2 * * *` for `02:00:00 UTC` daily). Standard 5-field expressions are rejected by `validate_cron_expression()`.
- **Source restriction**: `POST /api/schedules` and `PUT/PATCH /api/schedules/{id}` currently reject non-SMB sources with `HTTP 501` (`"Schedules currently require SMB sources"`).
- **System catalog sync**: Internal `system_catalog_sync` runs periodically every `catalog_sync_interval_hours` (default `24`).

---

## Retention & Tape Reclamation

- **Rolling GFS Retention (`backend/rolling_backup.py`)**: Currently a **status-only stub** reading `rolling_backup_enabled` (`false`), `rolling_daily_retention` (`7`), `rolling_weekly_retention` (`4`), and `rolling_monthly_retention` (`12`) without automatically expiring or deleting tapes/backups.
- **Tape Reclamation (`/api/tapes/reclaim/*`)**: Manually consolidates tapes below a utilization threshold (`50%` default) onto a destination tape under `RECLAIM/<orig_barcode>/`, respecting WORM locks.

---

## Backup vs. Archive vs. Intended Move Semantics

| Mode | Availability | Tape Verification | Source Files After Job | Operator Implication |
|---|---|---|---|---|
| **Backup** (`backup`) | **Active** | Optional / standard write check | **Kept untouched** | Standard daily/incremental protection copy; source remains live. |
| **Archive** (`archive`) | **Active (Fail-Closed Retention)** | Required for the UI deletion policy | Retained, with a warning when deletion is refused | Automatic source deletion is disabled for safety; manually verify and reclaim source disk space separately. |
| **Move** *(Future)* | **Not Implemented / Disabled** | Requires full decrypt/decompress read-back + quarantine + grace period | Planned controlled removal only | Not active in this release; never rely on Archive jobs to automatically free NAS/local storage. |

## Archival Safety (Fail-Closed Retention)

> **Automatic source deletion is disabled for safety.**

The web wizard requests the deletion policy and requires confirmation. API clients can instead specify `"archival_policy": "none"` for an archive. That path uses the configured verification setting and skips source deletion. Check the actual verification result for the job.

The following applies when an archive job is configured with `"job_type": "archive"`, `"archival_policy": "delete_source"`, `"confirm_archive_delete": true`, and post-write verification enabled:

1. **Why deletion is disabled (plain-language safety rationale)**: Between reading a file for tape backup and completing post-write tape verification, another user or application may overwrite, append to, rename, or replace that file in place (including keeping the same size or timestamp). Deleting the path after tape verification would destroy newer changes that were never written to tape.
2. **Local sources**: `BackupEngine.supports_atomic_local_verified_delete` is hardcoded `False` (`backend/backup_engine.py`). Deletion returns `retained_unverified` because POSIX paths and advisory locks cannot atomically guarantee a file was untouched between copy and deletion without quarantine isolation.
3. **SMB & NFS sources**: `SMBClient.supports_atomic_verified_delete` is hardcoded `False` (`backend/smb_client.py`), and SMB/NFS protocols cannot guarantee cross-client file identity across verification windows. Deletion returns `retained_unverified`.
4. **Other source types (`ssh`, `rsync`, `s3`, `b2`)**: Archival source deletion is unimplemented and refused.

**Before manual cleanup**, review retention warnings and restore to a separate destination. Compare the restored files with the current source, including files added or changed since backup. Keep anything missing, changed or unverified. Simulation checks readability and hashes without writing restored files.


## LTFS volume changes and insufficient space

The file-based backup engine checks the staged payload size against current free space before writing, keeping a 1 GiB reserve for metadata and overhead. If the file cannot fit or the destination reports ENOSPC, FossilSafe attempts to finalize the current volume and retry the entire file on the next selected tape. It never splits a single file across tapes. A full staging disk is a separate failure.

FossilSafe checks the signed catalog and waits for clean unmount and unload before recording new archive rows and advancing the volume checkpoint. A failed catalog or release stops the job. Keep the sources and all member tapes, inspect job logs and drive status, then verify the signed catalogs and restore before reclaiming anything. Removing a partial file does not guarantee that LTFS can reuse physical tape space.
