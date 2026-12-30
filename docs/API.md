# FossilSafe HTTP API Reference

Navigation: [Documentation Hub](README.md) · [API Parity Matrix](API_MATRIX.md) · [Socket.IO Reference](SOCKETIO.md) · [OpenAPI 3.0.3 Spec](../backend/openapi.json) · [Administration](ADMINISTRATION.md) · [Security](SECURITY.md)

The authoritative machine-readable contract for all **260** registered `/api/*` operations across **240** paths is published in [backend/openapi.json](../backend/openapi.json), and every endpoint is indexed route-by-route in [docs/API_MATRIX.md](API_MATRIX.md).

---

## Base URLs & Request Limits

| Deployment Mode | Base URL | Notes |
|---|---|---|
| Standard Appliance (Nginx TLS) | `https://<host>` | Proxies `/api/*` and `/socket.io/*` to `127.0.0.1:5000`; `client_max_body_size 1024M` |
| Headless / Direct Backend | `http://127.0.0.1:5000` | Gunicorn (`backend.wsgi_safe:app`); Flask `MAX_CONTENT_LENGTH` is `16 MiB` (`16 * 1024 * 1024` bytes) |

Requests exceeding `16 MiB` in Flask (including individual chunk uploads to `POST /api/uploads/chunk/{session_id}`) return `HTTP 413`.

---

## Standard Envelopes & Request Tracing

Most JSON endpoints return standard response envelopes (`backend/utils/responses.py`) and attach `X-Request-ID` to every response:

**Success envelope:**
```json
{
  "success": true,
  "request_id": "req-7b4d2a1c",
  "message": "Optional human-readable summary",
  "data": {}
}
```

**Error envelope:**
```json
{
  "success": false,
  "request_id": "req-7b4d2a1c",
  "error": {
    "code": "invalid_request",
    "message": "Human-readable error description",
    "detail": null
  }
}
```

> **Note:** Several legacy or direct routes (such as `/api/status`, `/api/settings` helpers, `/api/preferences/*`, `/api/system/info`, `/api/kms/*`, and `/api/system/streaming`) return top-level JSON fields instead of nesting inside `data`. Text/binary endpoints (`/api/system/metrics/prometheus`, `/api/diagnostics/bundle/download`, `/api/diagnostics/reports/{report_id}/download`, `/api/tapes/{barcode}/manifest/export`) return raw `text/plain`, `application/zip`, `application/octet-stream`, or attachment JSON.

---

## Authentication, CSRF, RBAC & Rate Limiting

### 1. Global API Key (`X-API-Key` / `Bearer`)

- Configured in `/etc/fossilsafe/config.json` (`api_key`).
- Pass via `X-API-Key: <key>` or `Authorization: Bearer <key>`. Query-string tokens are never accepted.
- Validated with constant-time `hmac.compare_digest` and injects a synthetic `admin` session (`user_id=0`).
- **Important:** Both HTTP `/api/*` endpoints and Socket.IO connections enforce authentication in production (`FOSSILSAFE_REQUIRE_API_KEY=false` applies only when Flask `TESTING` mode is active).

### 2. User Sessions, 2FA (TOTP) & OIDC/SSO

- **Password login (`POST /api/auth/login`)**: Verifies Argon2id password hash and optional `totp_code`. Issues a 24-hour SQLite session token as both an `HttpOnly`, `SameSite=Lax` cookie (`session_token`) and a JSON `token` for `Authorization: Bearer <token>`.
- **2FA challenge & self-service enrollment**: Accounts with TOTP enabled return `HTTP 401` with `"require_2fa": true` when `totp_code` is omitted on password login; any authenticated user can enroll via `POST /api/auth/2fa/setup` + `POST /api/auth/2fa/enable`, and pending 2FA sessions (such as post-SSO sessions) complete 2FA verification via `POST /api/auth/2fa/verify`.
- **OIDC/SSO (`GET /api/auth/sso/login`, `GET /api/auth/sso/callback`)**: Performs OIDC discovery (SSRF-checked across all endpoints), validates `state`, exchanges the authorization code, cryptographically verifies the `id_token` JWT via `jwks_uri` (`iss`, `aud`/`azp`, `exp`, `nbf`, `nonce`), maps `groups_claim` via `role_map`, JIT-provisions the user, and sets an `HttpOnly` `session_token` cookie. If native TOTP is enabled for that user, API requests remain gated (`HTTP 403 require_2fa: true`) until `POST /api/auth/2fa/verify` succeeds.
- **Initial setup (`POST /api/auth/setup`)**: Available only when zero users exist. If `setup_mode` is `"secure"` in `config.json`, `api_key` must be provided in the JSON body.

### 3. CSRF Protection

- Cookie-only mutating requests (`POST`, `PUT`, `PATCH`, `DELETE`) require `X-CSRFToken` obtained from `GET /api/csrf-token`.
- Requests authenticated with a valid `X-API-Key` or `Authorization: Bearer <token>` bypass Flask-WTF CSRF checks (`_ApiKeyAwareCSRF`).
- Explicit CSRF exemptions: `GET /api/csrf-token`, `POST /api/auth/login`, `GET /api/auth/sso/login`, `GET /api/auth/sso/callback`, `POST /api/auth/setup`, and `/api/spanning/{job_id}/*`.

### 4. RBAC Roles

| Role | Level | Typical Scope |
|---|---|---|
| `viewer` | 1 | Read status, tapes, jobs, logs, metrics, backup sets, and search catalog |
| `operator` | 2 | Run backups, restores, tape load/unload/move/scan, uploads, verification, schedules |
| `admin` | 3 | Format, wipe, WORM lock, KMS, users, SSO, sources, hooks, webhooks, recovery, diagnostics bundle |

### 5. Rate Limiting

- **Login & API key brute-force protection**: In-memory sliding window (`RateLimiter`) allows **5 failed attempts per 300 seconds**, then blocks for **900 seconds** with `HTTP 429` (`rate_limit_exceeded`). No `Retry-After` or `X-RateLimit-*` headers are emitted. Disabled when `TEST_MODE=1`.
- **Deep library scan cooldown**: `POST /api/library/scan` (`mode: "deep"`) enforces `tape.deep_scan_interval_seconds` (default `60s`) per library and returns `HTTP 429` with `detail` retry seconds when throttled.

---

## Interface Classification

| Tier | Description | Examples |
|---|---|---|
| **Public (Unauthenticated)** | Accessible without session or API key (`security: []`) | `GET /api/healthz`, `GET /api/csrf-token`, `GET /api/auth/setup-status`, `POST /api/auth/setup`, `POST /api/auth/login`, `POST /api/auth/logout`, `GET /api/auth/sso/config`, `GET /api/auth/sso/login`, `GET /api/auth/sso/callback` |
| **Setup-Conditional** | Public only while `users` table is empty; requires `admin` afterward | `GET /api/setup/tape-status`, `GET /api/setup/tape-init/status` |
| **Standard Authenticated** | Core appliance REST API requiring `viewer`, `operator`, or `admin` | `/api/tapes*`, `/api/jobs*`, `/api/restore*`, `/api/backup-sets*`, `/api/audit*`, `/api/diagnostics*`, `/api/webhooks*` |
| **Alias** | Alternate path bound to the same handler as a primary route | `POST /api/restore` (`POST /api/restore/start`), `POST /api/library/scan` (`POST /api/tapes/scan`), `POST /api/library/bulk-format` (`POST /api/tapes/{barcode}/format`), `POST /api/library/bulk-wipe` (`POST /api/tapes/{barcode}/wipe`) |
| **Internal / Plumbing** | Invoked by `tar` hooks, the React error boundary, or local diagnostics | `POST /api/spanning/{job_id}/request-change`, `POST /api/frontend/log`, `POST /api/selftest/smb`, `POST /api/diagnostics/smb_selftest` |
| **Alpha-Limited** | Endpoints with active alpha restrictions | `POST /api/schedules` (`smb`, `local`, `nfs` only; `501` otherwise) |
| **Legacy** | Earlier onboarding/status compatibility endpoints | `GET /api/status`, `GET /api/status/banner`, `GET /api/banner`, `GET /api/setup/status`, `POST /api/setup/initialize-*`, `GET /api/ssh/public_key` |
| **Non-API SPA** | Serves compiled React frontend (`frontend/dist/index.html`) | `GET /`, `GET /<path:path>` |

---

## Pagination, Filtering, Asynchronous Operations & Destructive Safeguards

- **Pagination**: List endpoints such as `GET /api/jobs`, `GET /api/audit`, `GET /api/logs`, and `POST /api/files/search` accept `limit` and `offset` (or JSON body equivalents).
- **Asynchronous Operations**:
  - `POST /api/jobs` starts backup/archive/health-check jobs in a background daemon thread; poll `GET /api/jobs/{job_id}` or subscribe to Socket.IO `job_update` events.
  - `POST /api/restore/start`, `POST /api/verification/start`, `POST /api/diagnostics/run`, `POST /api/tapes/reclaim/start`, and `POST /api/recovery/rebuild` run asynchronously and return job/report identifiers.
  - `POST /api/setup/initialize-tape/{barcode}` with `{"async": true}` returns `HTTP 202`.
- **Destructive & Safety Prerequisites**:
  - **First-run job preflight**: `POST /api/jobs` requires `"preflight_passed": true` when no prior job with the same `name` exists.
  - **Format/Wipe**: `POST /api/tapes/{barcode}/format` and `POST /api/tapes/{barcode}/wipe` require `"confirmation"` matching the barcode (or `"BULK_FORMAT"`/`"BULK_WIPE"`). WORM-locked tapes and cleaning tapes (`CLN*` / `*CU`) are rejected with `HTTP 403`/`400`.
  - **Restore**: `POST /api/restore/start` requires `"confirm": true` and rejects system paths (`/etc`, `/opt/fossilsafe`, `/var/lib/fossilsafe` outside `/var/lib/fossilsafe/restore`, etc.) with `HTTP 403`/`400`.
  - **Archive safety**: Even when `"job_type": "archive"`, `"archival_policy": "delete_source"`, and `"confirm_archive_delete": true` are supplied, automatic post-verification source deletion is **disabled (fail-closed)** for safety; source files are retained with warnings.

---

## HTTP Status & Error Code Reference

| Status | Meaning in FossilSafe |
|---|---|
| `200` | Request succeeded (note: `/api/kms/rotate` and `POST /api/system/streaming` currently return `200` with `"success": false` on some failures) |
| `201` | Resource created (`POST /api/auth/users`, `POST /api/schedules`, `POST /api/webhooks`) |
| `202` | Asynchronous tape initialization accepted (`POST /api/setup/initialize-tape/{barcode}`) |
| `302` | OIDC/SSO redirect (`/api/auth/sso/login`, `/api/auth/sso/callback`) |
| `400` | Validation error, missing confirmation, invalid cron expression, or invalid CSRF token |
| `401` | Missing API key/session, expired session, or `require_2fa: true` challenge |
| `403` | Invalid API key, insufficient RBAC role, WORM retention lock, or forbidden restore/browse path |
| `404` | Unknown `/api/*` route, missing job/tape/source/schedule/webhook/report |
| `409` | Drive reservation conflict, active job blocking scan/format/wipe, or setup tape init already running |
| `413` | Request body exceeds Flask `16 MiB` limit or chunk exceeds upload session `total_size` |
| `429` | Login/API key rate limit exceeded or deep library scan cooldown active |
| `500` | Unhandled server error |
| `501` | Unsupported operation in current release (e.g. `ssh`/`rsync`/`s3`/`b2` recurring schedules) |
| `502` | Upstream SMB host unreachable or authentication failure in self-test |
| `503` | Database, tape controller, or required background service unavailable |
| `504` | Upstream SMB timeout |
| `507` | Insufficient staging disk space for browser upload session |

---

## Practical Examples (`curl` & Python)

### 1. Health Check & API Key Authentication (`curl`)

```bash
# Public health probe
curl -sk https://fossilsafe.local/api/healthz

# Authenticated tape inventory using Global API Key
export API_KEY="<your-api-key>"
curl -sk -H "X-API-Key: ${API_KEY}" https://fossilsafe.local/api/tapes

# Trigger a fast library scan
curl -sk -X POST \
  -H "X-API-Key: ${API_KEY}" \
  -H "Content-Type: application/json" \
  -d '{"mode":"fast"}' \
  https://fossilsafe.local/api/library/scan
```

### 2. Cookie Session Login + CSRF Workflow (`curl`)

```bash
COOKIE_JAR=$(mktemp)

# 1. Login and save HttpOnly session_token cookie
curl -sk -c "${COOKIE_JAR}" -X POST \
  -H "Content-Type: application/json" \
  -d '{"username":"admin","password":"YourPasswordHere"}' \
  https://fossilsafe.local/api/auth/login

# 2. Fetch CSRF token using the session cookie jar
CSRF_TOKEN=$(curl -sk -b "${COOKIE_JAR}" -c "${COOKIE_JAR}" \
  https://fossilsafe.local/api/csrf-token | python3 -c "import sys,json; print(json.load(sys.stdin)['csrf_token'])")

# 3. Call a mutating endpoint with session cookie + X-CSRFToken
curl -sk -b "${COOKIE_JAR}" -X POST \
  -H "X-CSRFToken: ${CSRF_TOKEN}" \
  -H "Content-Type: application/json" \
  -d '{"query":"quarterly-report","limit":25}' \
  https://fossilsafe.local/api/files/search
```

### 3. Preflight, Job Creation, Polling & Chunked Upload (Python `requests`)

```python
import os
import time
import requests

BASE_URL = os.environ.get("FOSSILSAFE_API_URL", "http://127.0.0.1:5000")
API_KEY = os.environ["FOSSILSAFE_API_KEY"]
HEADERS = {"X-API-Key": API_KEY}

# 1. Run preflight before starting a new job name
job_payload = {
    "name": "nightly-nas-backup",
    "job_type": "backup",
    "backup_mode": "incremental",
    "source_id": "nas-docs",
    "tapes": ["FS0001L8"],
    "drive": 0,
    "compression": "zstd",
    "preflight_passed": True,
}
preflight = requests.post(f"{BASE_URL}/api/jobs/preflight", headers=HEADERS, json=job_payload, timeout=15)
preflight.raise_for_status()

# 2. Create and launch job asynchronously
created = requests.post(f"{BASE_URL}/api/jobs", headers=HEADERS, json=job_payload, timeout=15)
created.raise_for_status()
job_id = created.json()["data"]["job_id"]

# 3. Poll job status
while True:
    job = requests.get(f"{BASE_URL}/api/jobs/{job_id}", headers=HEADERS, timeout=15).json()["data"]["job"]
    if job["status"] in ("completed", "failed", "cancelled", "warning", "completed_with_errors"):
        print("Finished:", job["status"], job.get("error"))
        break
    time.sleep(5)
```

**Chunked browser/client upload flow (`POST /api/uploads/*`):**
```python
payload = b"hello fossil safe archive bytes"
sess = requests.post(
    f"{BASE_URL}/api/uploads/session",
    headers=HEADERS,
    json={"filename": "export.tar", "total_size": len(payload)},
    timeout=15,
).json()["data"]
session_id = sess["session_id"]

requests.post(
    f"{BASE_URL}/api/uploads/chunk/{session_id}",
    headers=HEADERS,
    files={"chunk": ("chunk.bin", payload)},
    data={"offset": "0"},
    timeout=30,
).raise_for_status()

finalized = requests.post(
    f"{BASE_URL}/api/uploads/finalize/{session_id}",
    headers=HEADERS,
    timeout=15,
)
finalized.raise_for_status()
print("Staged path:", finalized.json()["data"]["staging_path"])
```

---

## Audit verification

An administrator can call `GET /api/audit/verify`. Check `data.valid` even on HTTP 200. Compare `verified` with `total_entries` and review `legacy_entries`. A successful check reports `checkpoint_verified` for the signed head and `empty` for a new history. On failure inspect `error` and, when available, `first_invalid_id`. The check records verification history and may send a compliance alarm. See [audit verification limits](SECURITY.md#audit-verification-limits).

## Endpoint Groups Summary

The table groups operations by OpenAPI tag. Access varies by method within a group. Follow [docs/API_MATRIX.md](API_MATRIX.md) for the complete route-by-route table and [backend/openapi.json](../backend/openapi.json) for full request/response schemas.

| OpenAPI Tag | Representative Endpoints | Auth Scope |
|---|---|---|
| **Authentication & Users** | `/api/csrf-token`, `/api/auth/login`, `/api/auth/logout`, `/api/auth/me`, `/api/auth/change-password`, `/api/auth/2fa/*` (incl. `recovery-codes`), `/api/auth/sso/*`, `/api/auth/users*` (incl. `reset-password`), `/api/auth/api-keys*` | Public / Auth / Admin (interactive session for API keys) |
| **Setup & Onboarding** | `/api/auth/setup-status`, `/api/auth/setup`, `/api/setup/tape-status`, `/api/setup/tape-init*`, legacy `/api/setup/*` | Public (setup) / Admin |
| **System & Health** | `/api/healthz`, `/api/system/info`, `/api/system/stats`, `/api/system/libraries`, `/api/system/mounts`, `/api/system/metrics/prometheus`, `/api/system/streaming`, `/api/system/mailslots`, `/api/config/*`, `/api/settings` | Public (`/api/healthz`) / Viewer / Admin |
| **Tapes & Library** | `/api/tapes*`, `/api/library/scan`, `/api/library/load/{barcode}`, `/api/library/unload`, `/api/library/force-unload`, `/api/library/bulk-*`, `/api/library/calibration/*`, `GET /api/library/reconcile` (inspect), `POST /api/library/reconcile` (apply inventory corrections or recheck a release block), `/api/library/recover`, `/api/tape/move` | Viewer / Operator / Admin |
| **Drive-Only Operations** | `/api/drive-only/status`, `/api/drive-only/insert-tape`, `/api/drive-only/eject-tape`, `/api/drive/health`, `/api/drive/clean`, `/api/drive/cleaning-tapes` | Viewer / Operator |
| **Backup Jobs & Schedules** | `/api/jobs*`, `/api/schedules*` | Viewer / Operator |
| **Sources & Uploads** | `/api/sources*`, `/api/uploads/*`, `/api/ssh/*`, `/api/rclone/*`, `/api/nfs/exports` | Viewer / Operator / Admin |
| **Files & Backup Sets** | `/api/files/search`, `/api/files/by-job/{job_id}`, `/api/files/by-tape/{barcode}`, `/api/files/estimate-size`, `/api/backup-sets*`, `/api/search` | Viewer / Operator |
| **Restore & Verification** | `/api/restore`, `/api/restore/start`, `/api/restore/jobs*`, `/api/restore/{restore_id}/confirm-tape`, `/api/restore/verify-tape`, `/api/verification/*` | Viewer / Operator |
| **Catalog & Recovery** | `/api/catalog/export`, `/api/catalog/import*`, `/api/catalog/sync`, `/api/catalog/external-backups`, `/api/catalog/backup*`, `/api/catalog/restore`, `/api/recovery/*` | Viewer / Operator / Admin |
| **Audit & Compliance** | `/api/audit`, `/api/audit/verify`, `/api/audit/verification-history`, `/api/audit/export`, `/api/audit/stats`, `/api/audit/compliance-*` | Admin |
| **Diagnostics & Logs** | `/api/diagnostics/*`, `/api/logs*`, `/api/frontend/log`, `/api/selftest/smb` | Viewer / Operator / Admin |
| **Encryption & KMS** | `/api/kms/status`, `/api/kms/config`, `/api/kms/rotate` | Admin |
| **Notifications & Webhooks** | `/api/notifications/settings`, `/api/notifications/test`, `/api/webhooks*` | Admin |
| **Autopilot & Maintenance** | `/api/autopilot/*`, `/api/maintenance/*`, `/api/locks` | Viewer / Operator / Admin |
| **External Media & Spanning** | `/api/external-media*`, `/api/spanning/*`, `/api/preferences*` | Viewer / Operator |
| **Reports & Barcode Labels** | `GET /api/jobs/{job_id}/report.{pdf,csv}`, `GET /api/tapes/{barcode}/manifest.{pdf,csv}`, `POST /api/tapes/barcodes/pdf`, `GET /api/verification/reports/{report_id}/report.pdf` | Viewer / Operator |
| **ASC MHL & LTFS Index Recovery** | `POST /api/verification/ascmhl/verify`, `GET /api/tapes/{barcode}/ltfs-generations`, `POST /api/tapes/{barcode}/ltfs-rollback`, `POST /api/tapes/{barcode}/ltfs-repair` | Operator / Admin |
| **Offline Media Index & Previews** | `GET /api/media/search`, `GET /api/media/assets/{asset_id}/{thumbnail,proxy}`, `GET /api/media/cache/stats`, `POST /api/media/cache/prune` | Viewer / Admin |
| **Hardware LTO Keys & Dual-Drive** | `/api/kms/hardware-keys*`, `POST /api/jobs/{job_id}/retry-copy`, `GET /api/system/streaming/telemetry` | Viewer / Operator / Admin |
| **Verified Move Quarantine** | `/api/move/capabilities`, `/api/move/quarantine*`, `/api/move/pause`, `/api/move/resume`, `/api/move/audit` | Viewer / Admin (disabled by default) |
