# CLI Reference (`fsafe-cli`, Server CLI & Diagnostics)

Navigation: [Documentation Hub](README.md) · [Installation](INSTALL.md) · [Configuration](CONFIGURATION.md) · [API Reference](API.md) · [Troubleshooting](TROUBLESHOOTING.md)

FossilSafe provides the operator CLI (`fsafe-cli`), the standalone backend server entrypoint, a hardware diagnostic CLI, and a key rotation helper.

---

## 1. Operator CLI (`fsafe-cli`)

Installed to `/usr/local/bin/fsafe-cli` (wrapping `scripts/fossilsafe_cli.py`).

### Interactive console

Run `fsafe-cli` in a terminal. Enter your FossilSafe web username, password and authenticator code if requested. Press Enter at the username prompt to use a hidden API key instead. A configured `FOSSILSAFE_API_KEY` authenticates automatically with administrator privileges. Prefer a named user for routine work. Use loopback or HTTPS. Browser SSO and first-account setup remain in the web interface.

The home screen shows menus for your role. At 77 columns by 21 rows or larger it includes live health, drives and active jobs. On smaller terminals open **Live dashboard**. The overview refreshes every five seconds while idle. The version shown comes from the appliance release manifest, including any verification suffix. Source checkouts use the backend version. App uptime measures time since the API process started, shown as days and hours, minutes and seconds. Larger consoles also show recent jobs. Reopen other views to refresh them. The interactive console keeps the current screen visible while it fetches data and redraws only changed rows. After an upgrade, quit and reopen the CLI to load the updated console.

| Key | Action |
|---|---|
| ? | Show the highlighted item’s description and keyboard guide. Enter or Esc closes the tip without running the action. |
| 1–9 | Jump to one of the first nine choices. |
| ↑ ↓ or J K | Move through choices |
| Enter or → | Open a section or confirm a selection |
| Space | Mark several files or tapes in selection order. Enter alone selects the highlighted row. |
| / | Find the next matching label |
| Page Up / Page Down | Move by a screen |
| Esc or ← | Return from a menu |
| Esc or `:back` in a field | Cancel the operation before submission |
| F1 in a field | Open help and keep the draft. Press Enter or Esc to resume. |
| ← → / Ctrl+U | Move the cursor or clear the field |
| Y / N | Select Yes or No. Press Enter to accept the highlighted choice. |
| Q in a menu or Ctrl+C | Exit and request logout of an interactive web session. Submitted jobs continue. |

Cleaning cartridges remain visible in inventory. Data operations exclude them, including scheduled jobs and additional volumes. Use only the dedicated drive-cleaning workflow for cleaners.

**Back up files.** Choose **Jobs → New backup**, name the job, then choose a saved source, appliance directory or local upload. Select full or incremental and mark tapes in write order. Choose compression and encryption, preserve any passphrase separately and review preflight results. Confirm only after checking the destination barcodes. Follow the run in **Job history**. [Archive policy and scheduling](BACKUP_AND_ARCHIVAL.md) apply here too.

**Restore files.** Choose **Restore → Find and restore files**. Filter by path, job, tape or extension. Mark the versions to restore. Start with simulation, then repeat with a new destination on the appliance for a real restore. Existing files are protected unless you explicitly select overwrite and confirm. See [restore and recovery](RESTORE_AND_DR.md).

**Other workflows.** Use Tapes for inventory and handling, Sources for connections and uploads, Schedules for timing and maintenance, Recovery for signed catalog scans, Diagnostics for tests and logs, Security for users, audit and keys, and Settings for configuration. The console builds forms from the installed [API contract](API_MATRIX.md). Some advanced structured fields need a local JSON file. The server enforces permissions and validates operations. Review the exact target before confirming. After an interrupted request, check history before retrying.

Use `fsafe-cli dashboard` for the standalone live monitor. Existing named commands remain available to scripts with an environment key.

### Environment Variables

| Variable | Default | Description |
|---|---|---|
| `FOSSILSAFE_API_URL` | `http://127.0.0.1:5000` | Base URL of the FossilSafe backend API |
| `FOSSILSAFE_API_KEY` | unset | Global API key sent in the `X-API-Key` header |

For mutating requests (`POST`), `fsafe-cli` automatically fetches `/api/csrf-token` and sends `X-CSRFToken`.

### Command Reference

| Command | Arguments / Options | API Endpoint Called | Notes |
|---|---|---|---|
| `fsafe-cli dashboard` | — | `/api/healthz`, `/api/jobs`, `/api/status`, `/api/system/info`, `/api/drive/health`, `/api/system/libraries` | Live Rich terminal dashboard (`Ctrl+C` to exit; requires `rich`) |
| `fsafe-cli system status` | — | `GET /api/status` | Prints JSON system status |
| `fsafe-cli system health` | — | `GET /api/healthz` | Prints health status and JSON payload |
| `fsafe-cli system probe` | `--format json\|markdown` | `GET /api/diagnostics/hardware-probe` | Runs read-only hardware profile and `/dev/tape/by-id/` drift probe |
| `fsafe-cli job create` | `--name`, `--source-id`, `--tape`, `--job-type`, `--backup-mode`, `--compression`, `--bandwidth-limit`, `--include`, `--exclude`, `--preflight-passed`, `--duplicate`, `--verify/--no-verify` | `POST /api/jobs` | Queues a backup or archive job |
| `fsafe-cli job dry-run` | `--source-id`, `--include`, `--exclude` | `POST /api/jobs/dryrun` | Runs a non-destructive source scan |
| `fsafe-cli job resume` | `JOB_ID` | `POST /api/jobs/{id}/resume` | Resumes a paused job |
| `fsafe-cli restore start` | `--file-id`, `--destination`, `--overwrite`, `--simulation`, `--target-source-id`, `--yes` | `POST /api/restore/start` | Starts a selective restore job |
| `fsafe-cli restore status` | `[RESTORE_ID]` | `GET /api/restore/jobs[/{id}]` | Lists restores or inspects a specific job |
| `fsafe-cli restore download` | `RESTORE_ID`, `--path`, `--output` | `GET /api/restore/jobs/{id}/download` | Streams a single restored file (mode `0600`) |
| `fsafe-cli schedule create` | `--name`, `--source-id`, `--cron`, `--job-type`, `--backup-mode`, `--compression`, `--bandwidth-limit`, `--tape`, `--disabled` | `POST /api/schedules` | Creates a recurring `smb`/`local`/`nfs` schedule |
| `fsafe-cli source list\|test\|delete` | `SOURCE_ID`, `--yes` | `/api/sources*` | Manages configured backup sources |
| `fsafe-cli source ssh-keys\|ssh-probe\|ssh-verify\|ssh-delete` | `HOST`/`KEY_ID`, `--port`, `--yes` | `/api/sources/ssh-host-keys*` | Manages pinned SSH host keys |
| `fsafe-cli retention status\|evaluate` | `--apply` | `/api/retention/{status,evaluate}` | Inspects or evaluates GFS retention policies |
| `fsafe-cli tape vault-set` | `BARCODE`, `--location`, `--container` | `PUT /api/tapes/{barcode}/vault` | Updates offsite vault metadata |
| `fsafe-cli tape mailslot-export\|mailslot-import` | `BARCODES...`, `--yes` | `/api/tapes/mailslot/batch-*` | Batch exports/imports cartridges via mailslot |
| `fsafe-cli tape telemetry` | `BARCODE` | `GET /api/tapes/{barcode}/telemetry` | Displays cartridge telemetry samples |
| `fsafe-cli tape barcodes` | `--barcodes` \| `--prefix/--start/--count`, `--media-suffix`, `--layout`, `--no-color`, `--out` | `POST /api/tapes/barcodes/pdf` | Generates printable Code-39 LTO barcode label PDF |
| `fsafe-cli tape ltfs-generations` | `BARCODE`, `--drive` | `GET /api/tapes/{barcode}/ltfs-generations` | Lists LTFS index generations on an unmounted cartridge (`admin`) |
| `fsafe-cli tape ltfs-rollback` | `BARCODE`, `--generation`, `--drive`, `--confirm-phrase` | `POST /api/tapes/{barcode}/ltfs-rollback` | Rolls back an unmounted LTFS index generation (`admin`) |
| `fsafe-cli backup-set list\|tree` | `BACKUP_SET_ID`, `--snapshot-id`, `--path` | `/api/backup-sets*` | Lists backup sets or browses snapshot trees |
| `fsafe-cli autopilot acknowledge\|settings` | `ALERT_ID` | `/api/autopilot/*` | Acknowledges alerts or shows autopilot settings |
| `fsafe-cli notifications test` | `PROVIDER` | `POST /api/notifications/test` | Sends a test notification |
| `fsafe-cli system libraries` | — | `GET /api/system/libraries` | Lists configured tape libraries |
| `fsafe-cli system streaming` | — | `GET /api/system/streaming/telemetry` | Shows adaptive staging buffer telemetry |
| `fsafe-cli system diag run` | `--type` (`smart` \| `mechanical` \| `full`, default `smart`) | `POST /api/diagnostics/run` | Starts full hardware diagnostic job |
| `fsafe-cli system diag history` | `--limit` (default `10`) | `GET /api/diagnostics/reports` | Lists diagnostic report history |
| `fsafe-cli system diag bundle` | — | `POST /api/diagnostics/bundle` | Generates redacted support bundle |
| `fsafe-cli tape list` | — | `GET /api/tapes` | Lists barcode, slot/drive, state, active job |
| `fsafe-cli tape load <BARCODE>` | `--drive` (int, default `0`) | `POST /api/library/load/<barcode>` | Loads tape into drive |
| `fsafe-cli tape unload` | `--drive` (int, default `0`) | `POST /api/library/unload` | Unloads drive back to home slot |
| `fsafe-cli tape reconcile` | — | `GET /api/library/reconcile` | Shows inventory mismatches and active `drive_release_blocks` |
| `fsafe-cli tape clear-drive-block` | `--drive` (int, default `0`), `--expected-barcode` | `POST /api/library/reconcile` | Re-verifies device release + inventory and clears block (`admin`) |
| `fsafe-cli tape reclaim-candidates` | `--threshold` (float, default `50.0`) | `GET /api/tapes/reclaim/candidates` | Lists tapes eligible for reclamation |
| `fsafe-cli tape reclaim-start <BARCODE>...` | `--dest` (required), `--yes` | `POST /api/tapes/reclaim/start` | Starts tape reclamation (`admin`) |
| `fsafe-cli tape force-unload` | `--drive` (int, default `0`), `--yes` | `POST /api/library/force-unload` | Force-unloads a drive (`admin`) |
| `fsafe-cli library recover` | `--drive` (int, default `0`), `--yes` | `POST /api/library/recover` | Runs library hardware recovery (`admin`) |
| `fsafe-cli maintenance list` | — | `GET /api/maintenance/windows` | Lists configured maintenance windows |
| `fsafe-cli maintenance active` | — | `GET /api/maintenance/active` | Checks whether a maintenance window is active |
| `fsafe-cli maintenance create` | `--name`, `--start`, `--end`, `--recurring`, `--day` | `POST /api/maintenance/windows` | Creates a maintenance window |
| `fsafe-cli maintenance delete <WINDOW_ID>` | `--yes` | `DELETE /api/maintenance/windows/<id>` | Deletes a maintenance window |
| `fsafe-cli config export` | `--output` (written mode `0600`) | `GET /api/config/export` | Exports redacted configuration JSON (`admin`) |
| `fsafe-cli config import <FILE>` | `--yes` | `POST /api/config/import` | Imports configuration JSON (`admin`) |
| `fsafe-cli verify start <BARCODE>...` | — | `POST /api/verification/start` | Starts manual tape verification |
| `fsafe-cli verify status <JOB_ID>` | — | `GET /api/jobs/<id>` | Checks verification job status |
| `fsafe-cli user list` | — | `GET /api/auth/users` | Lists user accounts (`admin`) |
| `fsafe-cli user reset-password <USER_ID>` | hidden prompt | `POST /api/auth/users/<id>/reset-password` | Resets password via hidden prompt (`admin`) |
| `fsafe-cli user disable-2fa <USER_ID>` | `--yes` | `POST /api/auth/users/<id>/disable-2fa` | Disables 2FA and removes recovery codes (`admin`) |
| `fsafe-cli schedule list` | — | `GET /api/schedules` | Lists configured schedules |
| `fsafe-cli schedule toggle <SCHEDULE_ID>` | — | `POST /api/schedules/<id>/toggle` | Toggles a schedule enabled/disabled |
| `fsafe-cli schedule delete <SCHEDULE_ID>` | `--yes` | `DELETE /api/schedules/<id>` | Deletes a schedule |
| `fsafe-cli autopilot status` | — | `GET /api/autopilot/status` | Shows autopilot status |
| `fsafe-cli autopilot alerts` | `--acknowledged` | `GET /api/autopilot/alerts` | Lists autopilot alerts |
| `fsafe-cli media list` | — | `GET /api/external-media` | Lists detected external media devices |
| `fsafe-cli media mount <DEVICE>` | `--mount-point` | `POST /api/external-media/<device>/mount` | Mounts an external media device |
| `fsafe-cli media unmount <DEVICE>` | — | `POST /api/external-media/<device>/unmount` | Unmounts an external media device |
| `fsafe-cli kms status` | — | `GET /api/kms/status` | Prints KMS status JSON |
| `fsafe-cli kms rotate` | `--yes` (skip prompt) | `POST /api/kms/rotate` | Rotates local KMS master key |
| `fsafe-cli audit verify` | — | `GET /api/audit/verify` | Checks recorded hashes and signatures within the [audit verification limits](SECURITY.md#audit-verification-limits) |
| `fsafe-cli audit history` | `--limit` (default `10`) | `GET /api/audit/verification-history` | Lists audit chain verification history |
| `fsafe-cli job list` | `--limit` (default `10`) | `GET /api/jobs` | Lists recent jobs |
| `fsafe-cli job cancel <JOB_ID>` | — | `POST /api/jobs/<id>/cancel` | Cancels an active job |
| `fsafe-cli job pause <JOB_ID>` | — | `POST /api/jobs/<id>/pause` | Pauses a running job at safe checkpoint |
| `fsafe-cli job retry-copy` | `JOB_ID`, `--target-tape`, `--drive` | `POST /api/jobs/<id>/retry-copy` | Retries a failed secondary duplication copy |
| `fsafe-cli verify ascmhl` | `PATH` | `POST /api/verification/ascmhl/verify` | Verifies an ASC MHL v2 manifest directory |
| `fsafe-cli media search\|cache-prune` | `--q`, `--codec`, `--media-type`, `--tape`, `--limit` / `--max-bytes` | `/api/media/search`, `/api/media/cache/prune` | Searches offline indexed media or prunes cache (`admin`) |
| `fsafe-cli reports job\|tape\|verification` | `ID`/`BARCODE`, `--format pdf\|csv`, `--out` | `/api/jobs/{id}/report.*`, `/api/tapes/{barcode}/manifest.*`, `/api/verification/reports/{id}/report.pdf` | Downloads offline PDF/CSV reports |
| `fsafe-cli hw-keys` | `list\|generate\|...` | `/api/kms/hardware-keys*` | Manages LTO hardware encryption key metadata (`admin`) |
| `fsafe-cli move` | `...` | `/api/move/*` | Inspects and controls Verified Move quarantine state |
| `fsafe-cli settings show` | — | `GET /api/settings` | Prints current redacted settings JSON |

> **Interactive-session-only endpoints:** Scoped API key management (`/api/auth/api-keys*`), Shamir split-key escrow (`/api/kms/escrow/*`), and bare-metal Recovery Kit export (`/api/recovery/kit/export`) intentionally reject API-key auth (`HTTP 403`) and require an interactive admin web session rather than `fsafe-cli` API-key commands.

### Examples

```bash
export FOSSILSAFE_API_KEY="<your-api-key>"

fsafe-cli system health
fsafe-cli tape list
fsafe-cli tape load FS0001L8 --drive 0
fsafe-cli job list --limit 20
fsafe-cli audit verify
```

### Exit Codes

- `0`: Command completed successfully.
- `1`: HTTP error (4xx/5xx), connection failure, unexpected client exception, or a failed or missing audit verdict.
- `2`: Invalid Click CLI arguments or missing options.

### CLI Scope Notes

- `fsafe-cli dashboard` gets drive status from `GET /api/drive/health` and library inventory from `GET /api/system/libraries`. A busy drive during formatting or wiping is expected. If the panel reports an offline interface, check service availability, credentials and library configuration.
- `fsafe-cli system diag run` triggers `POST /api/diagnostics/run` and outputs the queued `Job ID`.
- `fsafe-cli kms rotate` checks HTTP/JSON status cleanly and exits non-zero if local key rotation is rejected or unsupported (e.g. on HashiCorp Vault).
- Use the interactive console for backup creation and restore. For unattended job submission use the [REST API](API.md).

---

## 2. Backend Server CLI (`backend/lto_backend_main.py`)

Used primarily for local development (`production` runs Gunicorn via `backend.wsgi_safe:app`):

```bash
PYTHONPATH=. python3 backend/lto_backend_main.py --host 127.0.0.1 --port 5000 --db-path /tmp/fossilsafe-dev/lto_backup.db
```

| Flag | Default | Description |
|---|---|---|
| `--host` | `0.0.0.0` | Listen address |
| `--port` | `FOSSILSAFE_BACKEND_PORT` or `5000` | Listen port |
| `--db-path` | `None` (falls back to `state.json`/`config.json`/`FOSSILSAFE_DB_PATH`) | Explicit SQLite database path |
| `--debug` | `False` | Enables Flask debug mode (also disables CSRF) |

---

## 3. Standalone Hardware Diagnostic CLI (`backend/diag.py`)

Inspects device discovery (`lsscsi -g`), device permissions, `mtx status`, `mt status`, and `stenc --version` directly from the shell:

```bash
PYTHONPATH=. /opt/fossilsafe/venv/bin/python /opt/fossilsafe/backend/diag.py --json
```

Omit `--json` for Rich-formatted terminal tables.

---

## 4. Credential Key Rotation Wrapper (`/usr/local/bin/fossilsafe-rotate-key`)

Installed by `scripts/install.sh` to re-encrypt stored source credentials in SQLite with a new Fernet key (`credential_key.bin`). Run as root on the appliance host when rotating `credential_key.bin` (stop active jobs beforehand and keep a backup of the previous key/DB).

---

## 5. Additional `fsafe-cli` Feature Groups

- **Reports & Barcode Labels:** `fsafe-cli reports job <id> --format pdf|csv --out <file>`, `fsafe-cli reports tape <barcode> --format pdf|csv --out <file>`, `fsafe-cli reports verification <id> --out <file>`. For sequential barcode labels, specify the media suffix, for example `fsafe-cli tape barcodes --prefix FS --start 1 --count 30 --media-suffix L9 --layout avery_5160 --out <file>`.
- **LTFS Index Recovery (Admin):** `fsafe-cli tapes ltfs-generations <barcode>`, `fsafe-cli tapes ltfs-rollback <barcode> --generation <N> --confirm-phrase "ROLLBACK <BARCODE> GEN <N>"`
- **ASC MHL Verification:** `fsafe-cli verify ascmhl <path>`
- **Adaptive Streaming Telemetry:** `fsafe-cli system streaming`
- **Offline Media Search & Cache:** `fsafe-cli media search --q <term> --codec h264`, `fsafe-cli media cache-prune --max-bytes <N>`
- **Hardware LTO Encryption Keys (Admin):** `fsafe-cli hw-keys list|generate|rotate|unlock-drive`
- **Partial Duplication Catch-Up:** `fsafe-cli jobs retry-copy <job_id> [--target-tape <barcode>] [--drive 0]`
- **Verified Move Controls (Disabled by Default):** `fsafe-cli move capabilities|list|rollback|abort|pause|resume|purge-due`
