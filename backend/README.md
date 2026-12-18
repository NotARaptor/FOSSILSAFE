# FossilSafe Backend

Navigation: [README](../README.md) · [Documentation Hub](../docs/README.md) · [API Reference](../docs/API.md) · [Socket.IO Reference](../docs/SOCKETIO.md) · [OpenAPI Spec](openapi.json)

This directory contains the Flask, Gunicorn, and Socket.IO backend services for FossilSafe.

## Architecture

### Core Modules

| Module | Description |
|---|---|
| `lto_backend_main.py` | Main Flask application factory, middleware, Socket.IO handlers, core routes |
| `wsgi_safe.py` / `wsgi.py` | Production Gunicorn WSGI entrypoints (`gunicorn.conf.py` uses `backend.wsgi_safe:app`) |
| `config_store.py` | Canonical `/etc/fossilsafe/config.json` and `config.d/*.json` loader/writer |
| `database.py` | SQLite persistence, schema migrations, and hash-chained `audit_log` |
| `backup_engine.py` | Backup/archive job execution, incremental snapshots, spanning, duplication |
| `streaming_pipeline.py` | Feature-flagged stage-ahead producer/consumer pipeline |
| `utils/encryption.py` | Zero-knowledge chunked AES-256-GCM + Scrypt (`EncryptionManager`) and Fernet secrets |
| `kms_provider.py` | KMS abstraction (`LocalKeyProvider` and `VaultKeyProvider` via SQLite `settings`) |
| `auth.py` / `rate_limiter.py` | Argon2id authentication, RBAC (`admin`/`operator`/`viewer`), TOTP 2FA, sessions, rate limiter |
| `log_manager.py` | Structured JSON logging, SQLite persistence, secret redaction, WebSocket streaming |
| `portable_recovery.py` | Generate and validate the standard LTFS guide, CSV manifest and stored-byte checksums against the signed index |
| `catalog_security.py` | Ed25519 catalog signing and verification |
| `catalog_rebuild.py` | Disaster recovery catalog reconstruction from LTFS tapes |
| `external_catalog_backup.py` | Dedicated DR tape export/import and S3/SMB cloud catalog sync |
| `tape_controller.py` / `library_manager.py` | `mtx`, `mt`, `ltfs`, `mkltfs`, `ltfsck`, `stenc`, and multi-library coordination |
| `tape/` | Device discovery (`devices.py`), command runner (`runner.py`), VTL simulator (`vtl.py`) |

*(Note: `backend/encryption.py` is an unused GPG wrapper retained in the tree; active software encryption uses `backend/utils/encryption.py`.)*

### Blueprints (`backend/routes/` & `backend/smb_selftest.py`)

20 blueprints are registered during `initialize_app()`:

| Module | URL Prefix / Scope | Description |
|---|---|---|
| `routes/auth.py` | `/api/auth/*`, `/api/csrf-token` | Login, logout, CSRF, 2FA, OIDC/SSO, users |
| `routes/setup.py` | `/api/auth/setup*`, `/api/setup/tape-*` | First-run onboarding and bulk tape init |
| `routes/tapes.py` | `/api/tapes/*`, `/api/library/*`, `/api/tape/move`, `/api/drive-only/*` | Inventory, scan, load/unload/move, format, wipe, WORM lock, reclaim, calibration |
| `routes/jobs.py` | `/api/jobs/*` | Job listing, creation, preflight, dry-run, hooks, cancel |
| `routes/sources.py` | `/api/sources*` | Source CRUD and connectivity testing |
| `routes/uploads.py` | `/api/uploads/*` | Chunked browser upload sessions |
| `routes/files.py` | `/api/files/*` | Catalog search, per-job/tape listings, size estimation |
| `routes/backup_sets.py` | `/api/backup-sets*` | Logical backup sets and topology graphs |
| `routes/restore.py` | `/api/restore*` | Selective/multi-tape restore, confirmation, standalone tape verify |
| `routes/verification.py` | `/api/verification/*` | Verification jobs and reports |
| `routes/recovery.py` | `/api/recovery/*` | Tape scan, catalog rebuild, emergency dump |
| `routes/external_catalog.py` | `/api/catalog/*` | External DR tape export/import and cloud sync |
| `routes/audit.py` | `/api/audit*` | Hash-chained audit log, verification, compliance exports |
| `routes/diagnostics.py` | `/api/diagnostics/*` | Quick health, self-test runs, reports, support bundles |
| `routes/logs.py` | `/api/logs*`, `/api/frontend/log` | Log queries, stats, retention cleanup, frontend error sink |
| `routes/system.py` | `/api/system/*` | Info, stats, mounts, libraries, streaming, mail slots, Prometheus metrics |
| `routes/kms.py` | `/api/kms/*` | KMS status, configuration, local master key rotation |
| `routes/webhooks.py` | `/api/webhooks*` | Event webhook subscriptions and testing |
| `routes/preferences.py` | `/api/preferences*` | Per-user preferences |
| `smb_selftest.py` | `/api/selftest/smb`, `/api/diagnostics/smb_selftest` | SMB stack connectivity self-tests |

### Services (`backend/services/`)

`tape_service.py`, `job_service.py`, `restore_service.py`, `verification_service.py`, `diagnostic_service.py`, `health_service.py`, `metrics_service.py`, `hook_service.py`, `webhook_service.py`, `tape_reclaim_service.py`, `file_service.py`.

## Development

### Run the API Locally

From the repository root with `.venv` configured (`.venv/bin/pip install -r requirements.txt -r requirements-dev.txt`):

```bash
DEV_DIR="${TMPDIR:-/tmp}/fossilsafe-dev"
mkdir -p "${DEV_DIR}/staging" "${DEV_DIR}/catalog-backups"
printf '{"api_key":"dev-local-key","staging_dir":"%s/staging","catalog_backup_dir":"%s/catalog-backups"}\n' "${DEV_DIR}" "${DEV_DIR}" > "${DEV_DIR}/config.json"
PYTHONPATH=. \
  FOSSILSAFE_DATA_DIR="${DEV_DIR}" \
  FOSSIL_SAFE_AUDIT_KEY_PATH="${DEV_DIR}/audit_key.pem" \
  FOSSILSAFE_CONFIG_PATH="${DEV_DIR}/config.json" \
  .venv/bin/python backend/lto_backend_main.py --host 127.0.0.1 --port 5000 --db-path "${DEV_DIR}/lto_backup.db"
```

Pass `X-API-Key: dev-local-key` or login via `POST /api/auth/login` for protected `/api/*` endpoints and Socket.IO connections (`FOSSILSAFE_REQUIRE_API_KEY=false` is honored only under Flask `TESTING` mode). For hardware-free testing, use `VTL_ENABLED=1` or run via `backend/wsgi_safe.py` with `FOSSILSAFE_SKIP_HARDWARE_INIT=1`.

### Tests, Security Audit & OpenAPI Verification

```bash
PYTHONPATH=. .venv/bin/python -m pytest -rs backend/tests/
.venv/bin/pip-audit -r requirements.txt
PYTHONPATH=. .venv/bin/python backend/generate_openapi.py --check
PYTHONPATH=. .venv/bin/python scripts/check_docs.py
```

## Configuration & Notes

- CLI flags (`backend/lto_backend_main.py`): `--host` (default `0.0.0.0`), `--port` (default `FOSSILSAFE_BACKEND_PORT` or `5000`), `--db-path`, `--debug`.
- Complete environment variable, `config.json`, and SQLite `settings` reference: [docs/CONFIGURATION.md](../docs/CONFIGURATION.md).
- KMS configuration is stored in SQLite `settings` via `/api/kms/config` (not `config.json`); see [docs/ENCRYPTION_AND_KMS.md](../docs/ENCRYPTION_AND_KMS.md).
- Prometheus metrics (`GET /api/system/metrics/prometheus`): `fossilsafe_info`, `fossilsafe_tapes_total`, `fossilsafe_jobs_total`, `fossilsafe_data_written_bytes`, `fossilsafe_api_latency_seconds` (see [docs/INTEGRATIONS_AND_MONITORING.md](../docs/INTEGRATIONS_AND_MONITORING.md)).
- Schedules enforce a 6-field UTC cron expression (`sec min hour day month day_of_week`) and currently require SMB sources.
