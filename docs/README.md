# FossilSafe Documentation Hub

Navigation: [Project Overview](../README.md) · [Architecture](../ARCHITECTURE.md) · [API Reference](API.md) · [Troubleshooting](TROUBLESHOOTING.md)

This index organizes all authoritative operational, API, security, and developer documentation for FossilSafe. Start with the [complete feature inventory](../README.md#all-features) or check the [current limitations](TROUBLESHOOTING.md) before planning a deployment.

---

## Installation & Lifecycle

- [Installation, Upgrade & Uninstall Guide](INSTALL.md) — One-shot bootstrap (`get-fossilsafe.sh`), manual prebuilt release install, `--headless`, `--upgrade` snapshots/rollback, smoke test exit codes, and `uninstall.sh`.

## Administration & Configuration

- [Administration, Users, Auth & Recovery](ADMINISTRATION.md) — First-run setup wizard, RBAC roles, Argon2id sessions, TOTP 2FA, OIDC/SSO, brute-force lockouts, and recovery procedures.
- [Configuration & Environment Variables](CONFIGURATION.md) — Canonical `/etc/fossilsafe/config.json` schema, `config.d/*.json` overlays, SQLite `settings` table, state directory layout, and complete environment variable reference.
- [CLI Reference](CLI.md) — `fsafe-cli` subcommands and examples, backend server CLI flags, `backend/diag.py`, and key rotation helper.

## Hardware & Tape Operations

- [Tape Hardware, Media Lifecycle & Calibration](HARDWARE.md) — Library vs. drive-only mode, udev symlinks, drive path calibration, LTFS lifecycle, WORM locks, tape reclamation, cleaning, TapeAlerts, and VTL simulator mode.
- [Library Scanning](SCANNING.md) — Fast (`mtx status`) vs. deep (`mtx inventory` + `mtx status`) scans, rate limiting, and verification logs.
- [Compatibility Matrix](COMPATIBILITY.md) — Verified hardware baseline, `mtx`/`mt`/LTFS expectations, and configurable vendor behaviors.
- [End-of-Media (EOM) Testing](EOM_TESTING.md) — `ENOSPC` handling, index-partition reserve headroom, offline simulation harness, and physical testing status.

## Backup, Archival & Restore

- [Backup Sources, Jobs, Scheduling & Archival Safety](BACKUP_AND_ARCHIVAL.md) — Source support matrix, incremental snapshots, multi-tape spanning, 6-field UTC cron schedules, and fail-closed archival retention policy.
- [Restore, Catalog Reconstruction & Disaster Recovery](RESTORE_AND_DR.md) — Selective/multi-tape file restore, simulation mode, Ed25519 self-describing tape rebuild, external DR catalog export/import, and verification paths.

## Security & Key Management

- [Security Architecture & Hardening](SECURITY.md) — Threat model, TLS/Nginx, CSRF, rate limiting, SSRF protections, hash-chained audit logs, and vulnerability reporting.
- [Encryption, Key Management & KMS](ENCRYPTION_AND_KMS.md) — Software zero-knowledge AES-256-GCM + Scrypt encryption, Fernet secret storage, Ed25519 keys, LTO hardware encryption / KMS status, and key-loss implications.

## Integrations & Monitoring

- [Integrations, Hooks, Notifications & Monitoring](INTEGRATIONS_AND_MONITORING.md) — `/etc/fossilsafe/hooks.d/` consistency hooks, HMAC-signed webhooks, SMTP/SNMP traps, and Prometheus metrics.

## API & Real-Time Interfaces

- [HTTP API Reference](API.md) — Authentication walkthroughs, CSRF, RBAC, error codes, `curl` and Python examples, and endpoint classification.
- [Socket.IO Real-Time Interface](SOCKETIO.md) — Connection auth, incoming/outgoing events, payload schemas, reconnection lifecycle, and client examples.
- [API Implementation vs. Documentation Matrix](API_MATRIX.md) — Complete route-by-route parity table for all registered `/api/*` operations and 2 SPA routes.
- [OpenAPI 3.0.3 Specification](../backend/openapi.json) — Deterministic machine-readable API contract.

## Troubleshooting & Maintenance

- [Logging, Diagnostics, Troubleshooting & Alpha Limitations](TROUBLESHOOTING.md) — Structured logging, `journalctl`, self-tests, redacted support bundles, common fixes, and supported vs. alpha feature matrix.

## Development, Architecture & Attribution

- [Project README](../README.md) — Project overview, quick bootstrap and full feature inventory.
- [System Architecture](../ARCHITECTURE.md) — Frontend and backend component layout and runtime design.
- [Backend Developer Guide](../backend/README.md) — Backend modules, blueprints, services, local dev launch, and security checks.
- [Contributing & Release Guide](../CONTRIBUTING.md) — Local Python/Node dev setup, test/doc verification commands, DCO sign-off, and `build-release.sh`.
- [Third-Party Notices](../THIRD_PARTY_NOTICES.md) — Bundled Python/frontend dependencies, host prerequisites, and preserved licenses.
- [Developer Certificate of Origin](../DCO.md) · [License (AGPL-3.0-or-later)](../LICENSE)
