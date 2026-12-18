# Administration, Users, Authentication & Recovery

Navigation: [Documentation Hub](README.md) · [Installation](INSTALL.md) · [Configuration](CONFIGURATION.md) · [Security](SECURITY.md) · [API Reference](API.md)

---

## First-Run Onboarding Wizard

After installing FossilSafe, browse to `https://<host>` (standard UI mode) to run the 6-step Setup Wizard (`frontend/src/pages/SetupWizard.tsx`):

1. **Welcome**: Displays appliance `setup_mode` (`relaxed` or `secure`) and an optional **Disaster Recovery** mode toggle (skips 2FA enforcement during recovery setup).
2. **Secure Mode Verification** (when `setup_mode` is `"secure"`): Prompts for the appliance `api_key` from `/etc/fossilsafe/config.json`.
3. **Admin Account Creation** (`POST /api/auth/setup`): Creates the initial `admin` user (username + password, minimum 8 characters).
4. **Two-Factor Authentication (TOTP)**: Mandatory QR enrollment (`POST /api/auth/2fa/setup` + `POST /api/auth/2fa/enable`) unless Disaster Recovery mode was chosen.
5. **Tape Initialization** (when `GET /api/setup/tape-status` reports a library): Optional bulk LTFS formatting via `POST /api/setup/tape-init`.
6. **Complete**: Enters the authenticated application.

*(Note: The completion screen's tour toggle stores a browser `localStorage` flag, though no interactive tour is implemented in this alpha release.)*

---

## Users & Role-Based Access Control (RBAC)

Manage users in **Settings > Users** or via `/api/auth/users`:

| Role | Level | Allowed Operations |
|---|---|---|
| `viewer` | 1 | Read-only access to dashboard, tapes, jobs, schedules, logs, backup sets, metrics, and catalog search |
| `operator` | 2 | `viewer` permissions plus creating/cancelling/pausing jobs, starting restores, tape load/unload/move/scan/alias/import/export, drive cleaning, uploads, schedules, and verification |
| `admin` | 3 | Full control: users, SSO/OIDC, sources, formatting/wiping tapes, WORM locks, KMS, webhooks, notifications, audit verification/export, diagnostics bundles, catalog DR export/import, and log cleanup |

Legacy `readonly` roles are automatically migrated to `viewer`. Changing a user's role or deactivating an account immediately revokes all active sessions for that user.

---

## Authentication Mechanisms

- **Local Passwords**: Hashed with Argon2id (`time_cost=3`, `memory_cost=65536` [64 MiB], `parallelism=4`, `hash_len=32`, `salt_len=16`).
- **Sessions**: Random 32-byte URL-safe tokens stored in SQLite (`sessions` table) with a **24-hour TTL** (`SESSION_DURATION_HOURS = 24`). Delivered via `HttpOnly`, `SameSite=Lax` `session_token` cookie and `Authorization: Bearer <token>` header.
- **Global API Key**: Configured in `/etc/fossilsafe/config.json` (`api_key`), passed via `X-API-Key` or `Authorization: Bearer <key>`. Grants synthetic `admin` privileges (`user_id=0`) for automation, `fsafe-cli`, and health checks.
- **TOTP Two-Factor Authentication**:
  - Uses RFC 6238 TOTP (`pyotp`, issuer `"FossilSafe"`).
  - Enforced on password login (`totp_code` field) and after SSO sign-in via `POST /api/auth/2fa/verify` before API access unlocks.
  - All authenticated users (`admin`, `operator`, `viewer`) can self-enroll and manage personal TOTP 2FA (`POST /api/auth/2fa/setup`, `/api/auth/2fa/enable`, `/api/auth/2fa/disable`).
  - **Limitation**: No single-use TOTP backup/recovery codes are implemented; an `admin` can disable 2FA for another user via `Settings > Users`.
- **OIDC / Single Sign-On (SSO)**:
  - Configured in **Settings > SSO/OIDC** (`GET/POST /api/auth/sso/config`): `issuer`, `client_id`, `client_secret` (encrypted at rest in SQLite), `groups_claim`, `role_map`, and `enabled`.
  - Uses Authorization Code flow with `.well-known/openid-configuration` discovery (all discovered endpoints SSRF-checked), strict `id_token` JWT signature validation against `jwks_uri` (`iss`, `aud`/`azp`, `exp`, `nbf`, `nonce`), `userinfo_endpoint` subject matching, group-to-role mapping (defaults to `viewer`), and JIT user provisioning.
  - Ensure HTTPS TLS connectivity between the FossilSafe appliance and configured OIDC provider endpoints.

---

## Account Lockout & Recovery

### Brute-Force Lockout

- Login (`POST /api/auth/login`) and API key (`X-API-Key`) validation use an in-memory sliding-window `RateLimiter`: **5 failed attempts within 300 seconds** locks that IP+username (or IP for API keys) for **900 seconds (15 minutes)** with `HTTP 429`.
- Because state is in memory, restarting `fossilsafe.service` clears active lockouts. There is no manual unlock API endpoint.

### Lost 2FA or Locked-Out Admin Recovery

- **Operator/Viewer lost 2FA**: An administrator can disable a user's 2FA from **Settings > Users** or via `POST /api/auth/users/{user_id}/disable-2fa`.
- **Admin password reset**: No self-service password reset or admin password-change REST endpoint is currently exposed in `backend/routes/auth.py`. If the sole admin loses their password or 2FA device, recover via direct host access:
  - Use the `api_key` from `/etc/fossilsafe/config.json` with `X-API-Key` to create a replacement admin via `POST /api/auth/users` or disable 2FA via `POST /api/auth/users/{id}/disable-2fa`.
  - Or run a Python maintenance snippet against `/var/lib/fossilsafe/lto_backup.db` using `AuthManager` (`backend/auth.py`) with `fossilsafe.service` stopped.
