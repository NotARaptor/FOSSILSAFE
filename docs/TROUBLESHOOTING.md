# Logging, Diagnostics, Troubleshooting & Known Alpha Limitations

Navigation: [Documentation Hub](README.md) · [Installation](INSTALL.md) · [Hardware](HARDWARE.md) · [CLI Reference](CLI.md) · [API Reference](API.md)

---

## 1. Structured Logging & Retention

`backend/log_manager.py` emits structured JSON lines to `stdout` (`journald`), keeps a `10,000`-entry in-memory ring buffer, persists entries asynchronously to SQLite `logs` with SHA-256 hash linkage, streams `log_entry` over Socket.IO, and recursively redacts sensitive keys (`password`, `api_key`, `token`, `secret`, `key`, `credential`).

- **Service logs on systemd**: `sudo journalctl -u fossilsafe -f`
- **Query logs via API**: `GET /api/logs`, `GET /api/logs/stats`
- **Manual log retention cleanup**: `POST /api/logs/cleanup` (`retention_days` `0–365`, default `30`).
  > **Note:** FossilSafe does **not** run an automatic scheduled DB log pruning task; Settings > Maintenance triggers a one-shot cleanup when selected, and OS `journald` manages `stdout` rotation.

---

## 2. Diagnostics, Self-Tests & Support Bundles

- **Smoke test**: `sudo /opt/fossilsafe/scripts/smoke_test.sh` (see [Exit Codes](INSTALL.md#smoke-test-verification--exit-codes)).
- **Hardware CLI probe**: `PYTHONPATH=. /opt/fossilsafe/venv/bin/python /opt/fossilsafe/backend/diag.py --json`
- **API health & self-test**: `GET /api/diagnostics/health` (DB, loadavg, `/tmp` free space `>1GB`, library status) and `POST /api/diagnostics/run` (full `diag.py` probe, gzip self-test, binary SHA-256 hashing of `ltfs`/`mtx`/`python3`). Reports stored in `<tmp>/fossilsafe_reports/` and downloadable via `/api/diagnostics/reports/{id}/download`.
- **Support Bundle (`POST /api/diagnostics/bundle`, admin-only)**: Packages `system_info.json`, redacted `config_redacted.json`, `device_mapping.json`, `udev_symlinks.txt`, `diag.json`, `lsscsi.txt`, `mtx`/`mt` status, redacted `tape_cmd` history, recent logs/jobs/tapes/schedules (secrets stripped), and `journalctl -u fossilsafe -n 500` into `<tmp>/lto_support_bundle_*.zip`.

---

## 3. Common Hardware & Service Issues

| Symptom | Diagnostic Commands / Resolution |
|---|---|
| **No changer or drive detected** | Run `lsscsi -g` and `sg_inq /dev/sgX`. Verify udev symlinks (`/dev/fossilsafe-changer`, `/dev/fossilsafe-drive-nst`) and `fossilsafe-tape` group membership. |
| **Missing LTFS tools or FUSE failure** | Verify `command -v mkltfs ltfs ltfsck fuser` and `ls -l /dev/fuse`. Install `psmisc` if `fuser` is missing; load FUSE (`sudo modprobe fuse`). |
| **Drive release blocked (`DRIVE_RELEASE_BLOCKED`)** | Unmount, daemon exit, `/proc`+`fuser` release, `sg_logs` readiness probe, or `mt offline` did not complete cleanly. Confirm no writer holds the drive/mount, inspect physical drive state, then clear via `POST /api/library/reconcile`. Never use `umount -f` or force `mtx unload`. |
| **`ltfs_*.dmp` dumps / `LTFS39802W` warnings** | Observed on IBM `ULTRIUM-HH6` (`J451`) + LTFS `2.4.5.1` during RSOC (`0xA3`) / `0x1D` / `0x3C` probes. Never suppress errors; monitor `/tmp` capacity (`inspect_ltfs_dumps()`), investigate if paired with TapeAlerts or I/O errors, and clean stale dumps only after verifying drive health. |
| **Samba `nmbd` `WORKGROUP` warnings** | NetBIOS master browser noise when running Samba without WINS/workgroup broadcasting; verify real SMB backups against `smbclient`/job logs. |
| **`mtx unload` fails on library** | Set `tape.mtx_unload_order` to `"drive_slot"` in `/etc/fossilsafe/config.json` (default `"slot_drive"`). |
| **Stuck/active job refuses upgrade** | Inspect `/api/jobs`; wait for completion or cancel active jobs. Only pass `--force` to `install.sh --upgrade` intentionally. |
| **Locked out by rate limiter** | Wait `900s` (15 minutes) or restart `fossilsafe.service` (lockout state is in-memory). |

For `mtx`, `mt`, and LTFS command errors, inspect `tape_cmd` log entries (`command`, return code, stdout/stderr).

---

## 4. Supported Features vs. Known Alpha Limitations

| Area | Supported in Current Alpha | Known Alpha Limitations / Defects |
|---|---|---|
| **Hardware** | Verified on Fujitsu ETERNUS LT40 S2 + IBM LTO-6 HH; drive-only mode supported; VTL simulator (`VTL_ENABLED=1`) | Other libraries/drives untested |
| **Sources & Jobs** | SMB, Local, NFS, browser chunked uploads; incremental SHA-256 snapshots; `ltfs` multi-tape spanning | `JobService` rejects `ssh`, `rsync`, `s3`, `b2` sources; S3/B2 config does not persist credentials; `duplication` skips compression/encryption; `streaming_backup_enabled` off by default |
| **Schedules & Retention** | 6-field UTC cron schedules for SMB sources; manual tape reclaim | Non-SMB schedules return `HTTP 501`; `rolling_backup.py` GFS retention is a status-only stub |
| **Archival Deletion** | Explicit operator confirmation + verify workflow | **Automatic source deletion is disabled (fail-closed)** for safety on local, SMB, and all other sources |
| **Restore & Verification** | Selective & multi-tape restore, simulation mode, catalog rebuild, DR tape export/import, `/api/restore/verify-tape`, decrypt/decompress `/api/verification/start` (optional `encryption_password`) | Full system restore returns `HTTP 501` (use Disaster Recovery catalog import + selective restore) |
| **Encryption & KMS** | Zero-knowledge software AES-256-GCM + Scrypt (`EncryptionManager`); Fernet secret storage; Local KMS + key rotation; HashiCorp Vault KMS health/config; Ed25519 signing | LTO hardware encryption (`stenc`) requires host `stenc` utility and LTO-4+ drive support; AWS KMS / KMIP not implemented |
| **Auth & CLI** | Argon2id, sessions, RBAC (`admin`/`operator`/`viewer`), OIDC/SSO (JWKS + nonce verification), self-service TOTP 2FA (`setup` & post-SSO `verify`), `fsafe-cli` | No single-use TOTP backup recovery codes or self-service password reset |
