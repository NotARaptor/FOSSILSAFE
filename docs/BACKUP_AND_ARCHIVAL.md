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
| **SMB / CIFS** (`smb`) | Supported | **Supported** | Uses `smbclient` / `smbget` / CIFS mount (`cifs-utils`). Accepted by `POST /api/schedules`. |
| **Local Path** (`local`) | Supported (`test` returns 400) | **Supported** | Validated via `validate_local_path`. Accepted by `POST /api/schedules`. Also used for browser chunked uploads (`//browser/<path>`). |
| **NFS** (`nfs`) | Supported | **Supported** | Uses `showmount -e` and `sudo mount -t nfs -o ro,soft,timeo=10,nosuid,nodev` under `/mnt/fossilsafe/nfs/` (requires host `nfs-common`). Accepted by `POST /api/schedules`. |
| **SSH / SCP** (`ssh`) | Supported | **Supported** | Requires admin-verified SSH host-key pinning (`GET/POST /api/sources/ssh-host-keys*`, `StrictHostKeyChecking=yes`). Schedules return `HTTP 501`. |
| **Rsync** (`rsync`) | Supported | **Supported** | Normalized config keys with admin-verified SSH host-key pinning. Schedules return `HTTP 501`. |
| **S3 / B2 / rclone** (`s3`, `b2`) | Supported | **Supported** | Encrypted credentials at rest rendered to ephemeral per-job `0600` `rclone.conf` (removed in `finally`). Schedules return `HTTP 501`. |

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
- **Tape Duplication (`duplicate: true`)**: Writes sequential A/B copies to two tapes linked by `copy_set_id`, routing Copy B through `PayloadCodec.encode_file` (compression + encryption), all supported source adapters, and signed v2 catalogs (`FOSSILSAFE_CATALOGS/job_{id}_{copy_type}.json`) on both primary and secondary tapes.
- **Streaming Pipeline**: Feature-flagged **OFF** by default (`streaming_backup_enabled='false'` in SQLite `settings`). Tune `streaming_max_queue_gb` (`10`), `streaming_max_queue_files` (`1000`), and `streaming_producer_threads` (`2`) via `POST /api/system/streaming`.

---

## Scheduling (6-Field Cron)

FossilSafe runs APScheduler (`BackgroundScheduler` in **UTC**, `coalesce=True`, `max_instances=1`, `misfire_grace_time=3600`):

- **Strict 6-field cron expression**: `second minute hour day month day_of_week` (for example `0 0 2 * * *` for `02:00:00 UTC` daily). Standard 5-field expressions are rejected by `validate_cron_expression()`.
- **Supported sources**: `POST /api/schedules` and `PUT/PATCH /api/schedules/{id}` support `smb`, `local`, and `nfs` sources. Other source types (`ssh`, `rsync`, `s3`, `b2`) return `HTTP 501`.
- **Bandwidth throttling**: Optional `bandwidth_limit_mibps` (1–10000 MiB/s, or `null`/`0` for unlimited) is supported on both jobs and schedules (applies to `_write_to_tape` and `PayloadCodec` reads; experimental tar and disabled streaming pipeline are unthrottled).
- **System catalog sync**: Internal `system_catalog_sync` runs periodically every `catalog_sync_interval_hours` (default `24`).

---

## Retention & Tape Reclamation

- **Rolling GFS Retention (`backend/rolling_backup.py`)**: Evaluates GFS pools (`daily`, `weekly`, `monthly`, `archive`) non-destructively using `rolling_backup_enabled` (`false`), `rolling_daily_retention` (`7`), `rolling_weekly_retention` (`4`), and `rolling_monthly_retention` (`12`), protecting WORM locks, archive jobs, and incremental dependency chains before transitioning eligible media to `reclaimable`. Inspect or trigger evaluation via `GET /api/retention/status` and `POST /api/retention/evaluate`.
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

---

## Optional Archiving Enhancements

- **Small-File Auto-Bundling (opt-in, default off):** Set `small_file_bundling_enabled` with `bundle_file_threshold_bytes` (default `16 MiB`) and `bundle_target_size_bytes` (default `4 GiB`) to pack small files into deterministic POSIX PAX tar bundles under `FOSSILSAFE_BUNDLES/`. Files above the threshold remain directly 1:1 on LTFS. Each bundled member's `bundle_path`, `bundle_member_offset`, and `bundle_member_length` are recorded in SQLite, signed v2 catalogs, and `FOSSILSAFE_MANIFEST.csv` for direct single-file restore.
- **Checksums & ASC MHL:** Select `sha256` (default), `xxhash64`, or `sha256+xxhash64` per job for payload hashing. Catalog signing and audit hash chains always use Ed25519 + SHA-256 regardless of payload hash choice. Optional `ascmhl/` v2 XML manifests provide chain-of-custody verification (`POST /api/verification/ascmhl/verify`).
- **Simultaneous Dual-Drive Cloning:** When two or more compatible drives are available, `TapeDuplicationEngine` reads each source file once and writes concurrently to Copy A and Copy B with independently signed v2 catalogs. Single-drive libraries fall back automatically to sequential two-pass duplication. Partial failures preserve the healthy copy with status `warning` and support `POST /api/jobs/<id>/retry-copy`.
- **Offline Media Indexing (opt-in, default off):** Uses sandboxed `ffprobe`/`ffmpeg`/`mediainfo` (`shell=False`, `-protocol_whitelist file,pipe`, timeouts, resource limits) to store searchable metadata and quota-bounded thumbnails/proxies without loading tapes.
- **Verified Move Mode (disabled by default):** `allow_verified_move` remains `false` globally and is strictly refused on remote backends (`smb`, `cifs`, `nfs`, `nfs3`, `ssh`, `rsync`, `s3`, `b2`). Local Linux hosts require kernel primitive verification, full read-back verification, non-overwriting quarantine, grace period re-verification, and typed confirmation.
