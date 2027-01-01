# Configuration & Environment Variables Reference

Navigation: [Documentation Hub](README.md) · [Installation](INSTALL.md) · [Administration](ADMINISTRATION.md) · [CLI Reference](CLI.md) · [Encryption & KMS](ENCRYPTION_AND_KMS.md) · [Integrations](INTEGRATIONS_AND_MONITORING.md)

FossilSafe separates configuration across three layers:

1. **Canonical appliance JSON**: `/etc/fossilsafe/config.json` (plus recursive overlays from `/etc/fossilsafe/config.d/*.json` via `backend/config_store.py`).
2. **Dynamic runtime settings**: SQLite `settings` table in `/var/lib/fossilsafe/lto_backup.db`.
3. **Environment variables**: Process/service overrides for paths, ports, CORS, test/VTL flags, and installer behavior.

---

## `/etc/fossilsafe/config.json` Schema

The installer writes lowercase canonical keys and strips legacy uppercase equivalents (`API_KEY`, `DB_PATH`, etc.).

```json
{
  "api_key": "<32-byte-urlsafe-token>",
  "backend_bind": "127.0.0.1",
  "backend_port": 5000,
  "ui_port": 443,
  "headless": false,
  "setup_mode": "relaxed",
  "db_path": "/var/lib/fossilsafe/lto_backup.db",
  "credential_key_path": "/var/lib/fossilsafe/credential_key.bin",
  "catalog_backup_dir": "/var/lib/fossilsafe/catalog-backups",
  "diagnostics_dir": "/var/lib/fossilsafe/diagnostics",
  "staging_dir": "/var/lib/fossilsafe/staging",
  "allowed_origins": ["https://fossilsafe.local"],
  "tape": {
    "changer_device": "/dev/fossilsafe-changer",
    "drive_device": "/dev/nst0",
    "drive_devices": ["/dev/nst0"],
    "drive_mapping": {},
    "timeouts": {
      "mtx_status": 60,
      "mtx_inquiry": 60,
      "mtx_load": 300,
      "mtx_unload": 300,
      "mtx_transfer": 300,
      "mtx_inventory": 90,
      "mt_status": 60,
      "mt_erase": 7200,
      "ltfs": 900,
      "mkltfs": 5400,
      "ltfsck": 5400,
      "sg_inq": 30
    },
    "erase_timeout_seconds": 7200,
    "op_cooldown": 2.0,
    "offline_threshold": 3,
    "offline_window_seconds": 180,
    "state_debounce_seconds": 8,
    "mtx_unload_order": "slot_drive",
    "scan_mode_default": "deep",
    "deep_scan_interval_seconds": 60,
    "quick_erase_supported": true,
    "quick_erase_command": ["erase", "short"],
    "erase_status_poll_seconds": 20,
    "erase_status_patterns": ["erase", "erasing", "erase in progress"]
  },
  "preferences": {
    "mail_slot_enabled": true,
    "mail_slot_auto_detect": true,
    "mail_slot_manual_index": 0
  },
  "libraries": [],
  "cloud_sync": {
    "enabled": false,
    "s3": {
      "enabled": false,
      "endpoint_url": "",
      "access_key": "",
      "secret_key": "",
      "bucket": "",
      "region": "us-east-1"
    },
    "smb": {
      "enabled": false,
      "host": "",
      "share": "",
      "username": "",
      "password": "",
      "domain": "",
      "path": ""
    }
  }
}
```

### Important Implementation Notes on `config.json`

- **Hooks, KMS, and Notifications are NOT read from `config.json`**:
  - Consistency hooks are executable scripts placed in `/etc/fossilsafe/hooks.d/` (`pre-*` / `post-*`) and selected per job in SQLite.
  - KMS settings (`kms_type`, `kms_vault_*`) and notification settings (`notifications`) are stored in the SQLite `settings` table via `/api/kms/config` and `/api/notifications/settings`. See [Encryption & KMS](ENCRYPTION_AND_KMS.md) and [Integrations & Monitoring](INTEGRATIONS_AND_MONITORING.md).
- **Drop-in overlays (`config.d/*.json`)**: Any sorted `*.json` files in `config.d/` next to `config.json` are deep-merged onto loaded config.
- **Deep config updates (`config_store.update_config`)**: Uses atomic write-and-replace with recursive dictionary merging so updating one nested key (e.g. `tape.mail_slots` or `tape.drive_devices`) preserves sibling settings under `tape`. Note that `GET /api/system/mailslots` reads `preferences.mail_slot_*`, whereas `POST /api/system/mailslots` updates `tape.mail_slots`.
- **`libraries[]` (multi-library)**: Optional list of library objects (`id`, `device`/`drive_device`, `drive_devices`, `changer`/`changer_device`) for multi-changer hosts (`backend/library_manager.py`).
- **`tape.timeouts`**: Actual defaults in `backend/tape/runner.py` are `mtx_status=60`, `mtx_inquiry=60`, `mtx_load=300`, `mtx_unload=300`, `mtx_transfer=300`, `mtx_inventory=90`, `mt_status=60`, `mt_erase=7200`, `ltfs=900`, `mkltfs=5400`, `ltfsck=5400`, `sg_inq=30`. `tape.erase_timeout_seconds` overrides `timeouts.mt_erase` when set.

---

## Dynamic Database Settings (`settings` Table)

| Key | Default | Managed Via / Purpose |
|---|---|---|
| `streaming_backup_enabled` | `'false'` | `GET/POST /api/system/streaming` — enables/disables async streaming pipeline |
| `streaming_max_queue_gb` | `'10'` | Max staging queue size (GiB) |
| `streaming_max_queue_files` | `'1000'` | Max staged file count |
| `streaming_producer_threads` | `'2'` | Number of parallel source reader threads |
| `streaming_staging_dir` | `<data_dir>/staging` | Override staging directory for streaming pipeline |
| `streaming_prefetch_enabled` | `'true'` | Prefetch queue behavior |
| `streaming_safety_threshold_gb` | `'2'` | Minimum free staging space safety buffer |
| `streaming_io_window_seconds` | `'5'` | IO telemetry window |
| `kms_type` | `'local'` | `GET/POST /api/kms/config` (`local` or `vault`) |
| `kms_vault_addr` | `''` | HashiCorp Vault URL |
| `kms_vault_mount_path` | `'secret'` | HashiCorp Vault KV v2 mount path |
| `kms_vault_token` | `''` | Fernet-encrypted Vault token |
| `notifications` | `{}` | `GET/POST /api/notifications/settings` (SMTP/Webhook/SNMP JSON; SMTP password encrypted) |
| `multi_tape_mode` | `'ltfs'` | Multi-tape spanning strategy (`ltfs` default or `tar`) |
| `verification_enabled` | `true` | Enables post-backup verification by default |
| `catalog_sync_interval_hours` | `24` | Periodic interval for `system_catalog_sync` |
| `autopilot_auto_resolve` | `false` | `POST /api/autopilot/settings` |
| `autopilot_destructive` | `false` | `POST /api/autopilot/settings` |
| `maintenance` | `{}` | Persisted maintenance/cleaning state |
| `rolling_backup_enabled`, `rolling_daily_retention`, `rolling_weekly_retention`, `rolling_monthly_retention` | `false`, `7`, `4`, `12` | Read by `rolling_backup.py` status endpoint (no automated pruning executed) |
| `setup_complete`, `setup_completed_at` | `false`, `""` | Legacy setup completion flags |
| `device_path`, `changer_path`, `drive_count`, `drive_devices`, `library_name` | — | Persisted hardware discovery settings |

---

## State Directory Layout (`/var/lib/fossilsafe`)

| Path | Purpose |
|---|---|
| `lto_backup.db.audit-head` | Signed audit checkpoint for the default database. Preserve the [matching database and checkpoint](SECURITY.md#audit-verification-limits) together. |
| `lto_backup.db` | SQLite catalog, jobs, users, audit log, settings |
| `state.json` | Runtime state and optional `db_path` override |
| `credential_key.bin` | Fernet key (`0600`) encrypting source passwords and sensitive DB settings |
| `.flask_secret` | Auto-generated Flask session signing secret (`0600`) |
| `keys/appliance.key`, `keys/appliance.pub` | Ed25519 keypair for catalog & DR signing |
| `staging/` | Staging buffer for streaming backups and browser uploads (`0700`) |
| `catalog-backups/` | Automated/manual SQLite catalog backup copies (`0750`) |
| `backup-snapshots/` | Incremental SHA-256 snapshot manifests per backup set |
| `diagnostics/` | Diagnostic report artifacts |
| `encryption_keys/` | Local KMS key storage directory |

---

## Environment Variables

### Runtime, Backend, Gunicorn & CLI

| Variable | Default | Scope | Behavior |
|---|---|---|---|
| `FOSSILSAFE_CONFIG_PATH` | `/etc/fossilsafe/config.json` | Backend / Installer / Smoke / Uninstall | JSON configuration file path (`config.d/*.json` loaded alongside) |
| `FOSSILSAFE_DATA_DIR` | `/var/lib/fossilsafe` | Backend / Installer / Uninstall | Base directory for DB, state, staging, keys, `.flask_secret` |
| `FOSSILSAFE_DB_PATH` | `${DATA_DIR}/lto_backup.db` | Backend / Installer | Database file override (note: `state.json` / `config.json` override this in `create_app()`) |
| `FOSSILSAFE_STATE_PATH` | `${DATA_DIR}/state.json` | Backend / Installer | Runtime state file path |
| `FOSSILSAFE_CREDENTIAL_KEY_PATH` | `${DATA_DIR}/credential_key.bin` | Backend / Installer | Override Fernet key path (takes precedence over `config.json`) |
| `FOSSILSAFE_CATALOG_BACKUP_DIR` | `${DATA_DIR}/catalog-backups` | Backend / Installer | Override catalog backup directory |
| `FOSSILSAFE_DIAGNOSTICS_DIR` | `${DATA_DIR}/diagnostics` | Backend | Override diagnostics report directory |
| `FOSSILSAFE_VAR_DIR` | `/var/lib/fossilsafe/tmp` | Backend (`smb_client.py`) | Base temporary directory for SMB operations |
| `FOSSILSAFE_BACKEND_BIND` | `127.0.0.1` | Gunicorn / Installer | Bind host for `gunicorn.conf.py` (ignored by direct `lto_backend_main.py --host`) |
| `FOSSILSAFE_BACKEND_PORT` | `5000` | Backend / Gunicorn / Installer | Default port for `gunicorn.conf.py` and `--port` |
| `FOSSILSAFE_GUNICORN_THREADS` | `32` | Gunicorn | `gthread` worker thread count (`workers = 1`) |
| `FOSSILSAFE_GUNICORN_LOGLEVEL` | `info` | Gunicorn | Gunicorn log verbosity |
| `FOSSILSAFE_CORS_ORIGINS` | unset | Backend / Installer | Comma-separated CORS origin allowlist for `/api/*` and Socket.IO |
| `FOSSILSAFE_SECRET_KEY` | `<.flask_secret>` | Backend | Explicit Flask session signing secret |
| `FLASK_SECRET_KEY` | `<random 32B hex>` | Backend | Secondary fallback if `SECRET_KEY` unset during `create_app()` |
| `FOSSILSAFE_REQUIRE_API_KEY` | `true` | Backend (Test-Only Override) | Enforces API key / session auth across HTTP `/api/*` and Socket.IO in production (`false` applies only when Flask `TESTING` mode is enabled) |
| `FOSSILSAFE_DISABLE_CSRF` | unset (`"1"` disables) | Backend (Dev/Test) | Disables Flask-WTF CSRF validation when `"1"` (or `app.debug`) |
| `FOSSILSAFE_SERVICE_USER` | `fossilsafe` | Backend / Installer | Service user account |
| `FOSSILSAFE_AUTOSTART_SERVICES` | `true` | Backend | Set `0`/`false`/`no` to prevent `create_app()` from starting scheduler/autopilot |
| `FOSSILSAFE_SKIP_DEP_CHECK` | unset (`1`/`true`/`yes`) | Backend (Dev/Test) | Skips Python package import check at startup |
| `FOSSILSAFE_SKIP_HARDWARE_INIT` | unset (`1`/`true`/`yes`) | WSGI (`wsgi_safe.py`) | Skips deferred tape controller initialization in `wsgi_safe.py` |
| `FOSSILSAFE_SKIP_SOURCE_TEST` | unset (`"1"`) | Backend (Dev/Test) | Bypasses live connectivity test on `POST /api/sources` |
| `FOSSILSAFE_UNLOAD_ON_SHUTDOWN` | `0` | Backend / Systemd | Set `1` to unload tape on service shutdown (unless skip flag set) |
| `FOSSILSAFE_SKIP_SHUTDOWN_UNLOAD` | `0` (`1` in systemd unit) | Backend / Systemd | Prevents tape unload on shutdown (`1` preserves loaded media across upgrades/restarts) |
| `FOSSILSAFE_STATUS_CACHE_TTL` | `2.0` | Backend | Cache TTL (seconds) for `mtx`/`mt` status queries |
| `FOSSILSAFE_ALLOW_INTERNAL_WEBHOOKS` | unset (`1`/`true`/`yes`) | Backend | Allows loopback/private IPs in webhook & OIDC SSRF validation |
| `FOSSILSAFE_VERSION`, `FOSSILSAFE_BUILD`, `FOSSILSAFE_BUILD_SHA` | `'unknown'`, unset | Backend | Metadata reported by `GET /api/config/export` |
| `FOSSILSAFE_JOB_ID` | set per hook run | Outbound to hooks | Exported into `pre-*`/`post-*` hook subprocess environments |
| `FOSSIL_SAFE_AUDIT_KEY_PATH` | `/etc/fossilsafe/audit_key.pem` | Backend | Ed25519 key for audit log signing (note `FOSSIL_SAFE_` underscore) |
| `FOSSIL_SAFE_SECRET` | unset (`random` / configured) | Backend | Explicit HMAC key for compliance report signatures (`FOSSIL_SAFE_` underscore) |
| `VAULT_ADDR`, `VAULT_TOKEN` | `""` | Backend | Environment fallbacks for `VaultKeyProvider` |
| `cleaning_tape_max_uses` | `50` | SQLite `settings` | Default pass lifespan initialized when decrementing cleaning cartridges with `NULL` remaining uses |
| `FOSSILSAFE_API_URL`, `FOSSILSAFE_API_KEY` | `http://127.0.0.1:5000`, unset | `fsafe-cli` / Installer | CLI target URL and `X-API-Key` |
| `TEST_MODE` | unset (`"1"`) | Backend (Test) | Disables in-memory login/API-key rate limiter |
| `VTL_ENABLED`, `VTL_ROOT`, `VTL_DRIVES`, `VTL_SLOTS`, `VTL_DRIVE_ONLY` | unset, `/tmp/fossil_safe_vtl`, `2`, `24`, `0` | Backend (Dev/VTL) | Enables filesystem-backed Virtual Tape Library simulator |
| `VTL_MEDIA_SUFFIX` | unset (mixed LTO-5 through LTO-9) | Backend (Dev/VTL) | Sets the cartridge suffix for a new simulator inventory, such as `L9` or `M8` |

### Installer, Bootstrap, Smoke Test & Release Tooling

- **Bootstrap (`scripts/get-fossilsafe.sh`)**: `FOSSILSAFE_REPO`, `FOSSILSAFE_VERSION`, `FOSSILSAFE_DRY_RUN`.
- **Installer (`scripts/install.sh`)**: `FOSSILSAFE_INSTALL_DIR` (`/opt/fossilsafe`), `FOSSILSAFE_VENV_DIR`, `FOSSILSAFE_WEB_ROOT` (`/var/www/fossilsafe`), `FOSSILSAFE_BACKUP_DIR` (`/var/backups/fossilsafe`), `FOSSILSAFE_LOG_DIR` (`/var/log/fossilsafe`), `FOSSILSAFE_UI_PORT` (`443`), `FOSSILSAFE_DOMAIN` (`fossilsafe.local`), `FOSSILSAFE_EMAIL`, `FOSSILSAFE_HEADLESS` (`0`), `FOSSILSAFE_SERVICE_NAME`, `FOSSILSAFE_SYSTEMD_UNIT_DIR`, `FOSSILSAFE_NGINX_SITES_AVAILABLE`, `FOSSILSAFE_NGINX_SITES_ENABLED`, `FOSSILSAFE_CERT_DIR`, `FOSSILSAFE_SUDOERS_PATH`, `FOSSILSAFE_UDEV_RULES_FILE`, `FOSSILSAFE_BIN_DIR`, `FOSSILSAFE_LTFS_REF` (`v2.4-stable`), `FOSSILSAFE_PREBUILT` (`0`), `FOSSILSAFE_SKIP_SYSTEM_SERVICES` (`0`), `FOSSILSAFE_SKIP_APT` (`0`), `FOSSILSAFE_FORCE_ASCII`/`UTF8`.
- **Smoke test (`scripts/smoke_test.sh`)**: `FOSSILSAFE_STRICT_INSTALL_CHECKS`, `FOSSILSAFE_STRICT_LTFS_TOOLS`, `FOSSILSAFE_STRICT_API_KEY`, `FOSSILSAFE_STRICT_LIBRARY_CHECK`, `PYTHON_BIN`, `CURL_BIN`, `API_KEY`, `BACKEND_PORT`, `UI_PORT`, `HEADLESS`, `UI_SCHEME`, `SERVICE_USER`.
- **Release builder (`scripts/build-release.sh`)**: `FOSSILSAFE_PYTHON`.
- **Dedicated tape worker & optional state backends**: `FOSSILSAFE_WORKER_MODE` (`embedded` default, or `external` with `scripts/setup/fossilsafe-worker.service`), `FOSSILSAFE_STATE_BACKEND` (`sqlite` default, or optional `postgres` via `psycopg`), `FOSSILSAFE_POSTGRES_DSN`, `FOSSILSAFE_REDIS_URL` (optional distributed locking via `redis`), `FOSSILSAFE_DB_PATH`.
- **Verified Move safety setting (DB `settings`)**: `allow_verified_move` (defaults to `false`, hard-disabling automatic source deletion).

---

## Changing Ports Safely

Re-running the installer updates systemd, Nginx, and `config.json` together:

```bash
cd /opt/fossilsafe/scripts
sudo FOSSILSAFE_UI_PORT=8443 FOSSILSAFE_BACKEND_PORT=5001 ./install.sh --repair --non-interactive
```

Or update `/etc/systemd/system/fossilsafe.service`, `/etc/nginx/sites-available/fossilsafe.conf`, and `/etc/fossilsafe/config.json` consistently, then reload:

```bash
sudo systemctl daemon-reload
sudo systemctl restart fossilsafe.service
sudo systemctl restart nginx
```
