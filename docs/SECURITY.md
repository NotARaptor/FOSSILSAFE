# Security Architecture & Hardening

Navigation: [Documentation Hub](README.md) · [Administration](ADMINISTRATION.md) · [Encryption & KMS](ENCRYPTION_AND_KMS.md) · [API Reference](API.md) · [Configuration](CONFIGURATION.md)

---

## Threat Model & Network Exposure

FossilSafe is designed for **trusted LAN or VPN deployments**. Do not expose the Web UI or API directly to the public internet without a hardened reverse proxy and VPN access control.

- **UI Mode**: `nginx` terminates TLS 1.2/1.3 (port `443` default), enforces security headers (HSTS, `X-Frame-Options`, `X-Content-Type-Options`, CSP), and reverse-proxies `/api/*` and `/socket.io/*` to Gunicorn on `127.0.0.1:5000`.
- **Headless Mode**: Gunicorn binds `127.0.0.1:5000` by default (`FOSSILSAFE_BACKEND_BIND`).
- **CORS**: Denied for all cross-origin callers by default unless `FOSSILSAFE_CORS_ORIGINS` or `allowed_origins` in `config.json` is set.

---

## Authentication, Sessions, CSRF & RBAC

- **API Key & Sessions**: All `/api/*` routes and Socket.IO connections enforce a valid `X-API-Key`, `Authorization: Bearer <token>`, or `HttpOnly` `session_token` cookie (`24h` TTL) in production (`FOSSILSAFE_REQUIRE_API_KEY=false` is honored only in Flask `TESTING` mode). Scoped `fsk_...` API keys are stored as SHA-256 hashes with role scoping, optional expiry, and revocation; managing API keys requires an interactive admin user session.
- **Persistent Lockouts**: Login, 2FA, password-change, and API-key rate limiters enforce lockouts backed by SQLite (`rate_limit_lockouts`) so lockouts survive service restarts.
- **Password Hashing**: Argon2id (`time_cost=3`, `memory_cost=65536`, `parallelism=4`).
- **CSRF (`_ApiKeyAwareCSRF`)**: Cookie-authenticated mutating requests require `X-CSRFToken` from `GET /api/csrf-token`. Requests presenting a valid API key or `Bearer` token bypass CSRF.
- **RBAC**: `admin` > `operator` > `viewer`, plus optional TOTP 2FA with single-use Argon2-hashed backup recovery codes, self-service password change, admin password reset (both revoking all sessions and Socket.IO connections), and OIDC/SSO (see [Administration](ADMINISTRATION.md) for current alpha caveats).
- **Rate Limiting**: 5 failed login or API key attempts in `300s` triggers a `900s` HTTP `429` lockout (in-memory; bypassed when `TEST_MODE=1`).

---

## Audit verification limits

Run `fsafe-cli audit verify` or use **Settings → Audit Log → Verify Chain**. Verification requires a matching SHA-256 digest and Ed25519 signature on each entry. New version 2 records cover the row ID, IP address, timestamp, actor, action, message, details, level, category and previous hash. Older signed rows remain verifiable under their original format. Their IP and row ID are outside that signature. Unsigned or damaged rows fail verification. Historical rows are never silently re-signed.

For a file-backed database, the writer saves a signed checkpoint beside the database, normally `/var/lib/fossilsafe/lto_backup.db.audit-head`. It binds the latest row ID to its digest. Verification checks the SQLite sequence and the checkpoint to detect tail deletion or a database restored behind its checkpoint. An empty or legacy-only history has no verified checkpoint. The first successful version 2 append establishes one.

**Backup and recovery.** Stop writers before capturing the database and matching checkpoint. Preserve the audit key separately and keep the latest checkpoint in independently protected storage. A database export alone does not include that external file. An interrupted write between checkpoint replacement and database commit can also cause a mismatch. Preserve both files and logs, compare them against trusted backups and investigate before restoring a consistent pair. Never delete a checkpoint to clear an alarm.

Someone who can roll back both the database and its checkpoint together may evade local checks. Compromise of the signing key also defeats trust. Local verification cannot establish that every real-world event was logged.

Keep independently protected, time-stamped exports off the appliance. Compare the latest entry and event history with earlier exports. If records disagree, preserve the database and logs for investigation before making changes.

## Audit Log Integrity & SSRF Protections

- **Audit log** — Each entry links to the previous hash using SHA-256. FossilSafe requires a signature on each new audit entry and signs the hash with Ed25519 using `/etc/fossilsafe/audit_key.pem` or `FOSSIL_SAFE_AUDIT_KEY_PATH`. Detected mismatches can trigger a configured `COMPLIANCE_ALARM` webhook.
- **Webhook & OIDC SSRF Protection (`backend/utils/validation.py`)**: `validate_webhook_url()` blocks loopback, link-local, and private network targets by default (override only intentionally via `FOSSILSAFE_ALLOW_INTERNAL_WEBHOOKS=1`) and disables HTTP redirects on webhook delivery.
- **Path & Privilege Boundaries**: Sudoers (`/etc/sudoers.d/fossilsafe`) restricts passwordless root commands to explicit storage/SCSI binaries; restore paths forbid system directories; consistency hooks forbid symlinks and path traversal.
- **Fail-Closed Archival Safety**: Automatic archive source deletion remains disabled (`False`) for both local and SMB sources until atomic verified deletion guarantees exist against concurrent replacement.

---

## Encryption & Key Management Summary

- **Zero-Knowledge Tape Encryption**: Chunked **AES-256-GCM** + **Scrypt** (`backend/utils/encryption.py`); passphrases stay in memory.
- **Stored Secrets**: Source passwords and sensitive DB settings encrypted with **Fernet (AES-128-CBC + HMAC-SHA256)** via `/var/lib/fossilsafe/credential_key.bin`.
- **Hardware Encryption & KMS**: See [Encryption & KMS](ENCRYPTION_AND_KMS.md) for Local/Vault KMS configuration, key rotation, and key-loss implications.

---

## Reporting Vulnerabilities

Practice responsible disclosure—do not open public GitHub issues for security vulnerabilities. Report vulnerabilities privately to `contact@fossilsafe.io`.
