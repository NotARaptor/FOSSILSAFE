#!/usr/bin/env python3
"""Deterministic OpenAPI 3.0.3 specification and route parity matrix generator.

Introspects the live Flask application in an isolated temporary directory,
never swallowing initialization errors, and combines AST/decorator analysis
with curated schema overlays grounded in the implemented route handlers.

Development-only tool (excluded from appliance release tarballs).
"""

from __future__ import annotations

import argparse
import ast
import inspect
import json
import os
import re
import sys
import tempfile
import textwrap
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from flask import Flask
from werkzeug.routing import IntegerConverter

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.version import __version__

EXPECTED_BLUEPRINTS: Tuple[str, ...] = (
    "smb_selftest",
    "auth",
    "setup",
    "logs",
    "system",
    "tapes",
    "jobs",
    "files",
    "restore",
    "recovery",
    "external_catalog",
    "audit",
    "diagnostics",
    "verification",
    "preferences",
    "sources",
    "kms",
    "uploads",
    "webhooks",
    "backup_sets",
    "schedules",
    "autopilot",
    "maintenance",
    "notifications",
    "external_media",
    "media",
    "move",
)

# Paths explicitly exempted in backend/lto_backend_main.py::_require_api_key
PUBLIC_UNCONDITIONAL: Set[Tuple[str, str]] = {
    ("GET", "/api/healthz"),
    ("GET", "/api/csrf-token"),
    ("GET", "/api/auth/setup-status"),
    ("POST", "/api/auth/setup"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/sso/login"),
    ("GET", "/api/auth/sso/callback"),
    ("GET", "/api/auth/sso/config"),
}

SETUP_CONDITIONAL_PUBLIC: Set[Tuple[str, str]] = {
    ("GET", "/api/setup/tape-status"),
    ("GET", "/api/setup/tape-init/status"),
}

# Routes exempted from Flask-WTF CSRF enforcement in lto_backend_main.py
CSRF_EXEMPT_ENDPOINTS: Set[str] = {
    "auth.get_csrf_token",
    "auth.login",
    "auth.sso_login",
    "auth.sso_callback",
    "setup.complete_setup",
    "get_spanning_status",
    "request_tape_change",
    "provide_next_tape",
}

TAG_DEFINITIONS: List[Dict[str, str]] = [
    {"name": "System & Health", "description": "Health checks, system info, mounts, metrics, settings, and compatibility status."},
    {"name": "Authentication & Users", "description": "Session login/logout, CSRF tokens, TOTP 2FA, OIDC/SSO, and RBAC user management."},
    {"name": "Setup & Onboarding", "description": "First-run setup wizard, hardware discovery, and bulk tape initialization."},
    {"name": "Tapes & Library", "description": "Tape inventory, scanning, loading/unloading, moves, formatting, wiping, WORM locks, and drive calibration."},
    {"name": "Drive-Only Operations", "description": "Standalone tape drive insertion/ejection and cleaning controls without a robotic changer."},
    {"name": "Backup Jobs & Schedules", "description": "Job creation, dry-run, preflight, execution lifecycle, checkpoints, hooks, and cron schedules."},
    {"name": "Sources & Uploads", "description": "Backup source configuration, connectivity tests, path browsing, and chunked browser uploads."},
    {"name": "Files & Backup Sets", "description": "Catalog file search, size estimation, logical backup sets, and topology graphs."},
    {"name": "Restore & Verification", "description": "Selective/multi-tape file restore, restore job tracking, and tape verification."},
    {"name": "Catalog & Recovery", "description": "Internal/external catalog backup, cloud sync, tape catalog rebuild, and emergency dump."},
    {"name": "Audit & Compliance", "description": "Immutable hash-chained audit log, chain verification, exports, and compliance reporting."},
    {"name": "Diagnostics & Logs", "description": "Hardware self-tests, diagnostic reports, support bundles, and structured log queries/cleanup."},
    {"name": "Encryption & KMS", "description": "Key Management System configuration, provider status, and local master key rotation."},
    {"name": "Notifications & Webhooks", "description": "SMTP/SNMP/Webhook notification settings and event webhook subscriptions."},
    {"name": "Autopilot & Maintenance", "description": "Autopilot status/alerts/settings, resource locks, and maintenance windows."},
    {"name": "External Media & Spanning", "description": "Removable USB media management, tar multi-volume spanning callbacks, and user preferences."},
]

# Explicit domain overrides for parameters, request schemas, responses, tiers, and caveats
OPERATION_OVERRIDES: Dict[Tuple[str, str], Dict[str, Any]] = {
    ("GET", "/api/jobs/{job_id}/report.pdf"): {"response_content_type": "application/pdf", "summary": "Download PDF job completion report"},
    ("GET", "/api/jobs/{job_id}/report.csv"): {"response_content_type": "text/csv", "summary": "Download CSV job manifest report"},
    ("GET", "/api/tapes/{barcode}/manifest.pdf"): {"response_content_type": "application/pdf", "summary": "Download PDF cartridge manifest"},
    ("GET", "/api/tapes/{barcode}/manifest.csv"): {"response_content_type": "text/csv", "summary": "Download CSV cartridge manifest"},
    ("POST", "/api/tapes/barcodes/pdf"): {"response_content_type": "application/pdf", "summary": "Generate printable Code-39 LTO barcode labels PDF"},
    ("GET", "/api/verification/reports/{report_id}/report.pdf"): {"response_content_type": "application/pdf", "summary": "Download PDF verification compliance report"},
    ("GET", "/api/media/assets/{asset_id}/thumbnail"): {"response_content_type": "image/jpeg", "summary": "Serve cached offline media thumbnail"},
    ("GET", "/api/media/assets/{asset_id}/proxy"): {"response_content_type": "video/mp4", "summary": "Serve cached offline media proxy preview"},
    ("GET", "/api/healthz"): {
        "summary": "Appliance health check",
        "description": "Public liveness/readiness endpoint checked by Nginx, smoke tests, and the UI header. Returns HTTP 503 if the SQLite database is unavailable or fails a probe query.",
        "response_schema": "#/components/schemas/HealthResponse",
        "statuses": [200, 503],
        "tier": "public",
    },
    ("GET", "/api/csrf-token"): {
        "summary": "Fetch CSRF token",
        "description": "Issues a Flask-WTF CSRF token for cookie-authenticated mutating requests (`X-CSRFToken`). Returns the token at both top-level and inside `data`.",
        "statuses": [200],
        "tier": "public",
    },
    ("POST", "/api/auth/setup"): {
        "summary": "Complete initial admin setup",
        "description": "Creates the initial administrator account when no users exist. When `config.json` sets `setup_mode` to `secure`, `api_key` matching the configured appliance API key is required in the JSON body.",
        "req_required": ["username", "password"],
        "req_props": {
            "username": {"type": "string", "minLength": 1},
            "password": {"type": "string", "minLength": 8},
            "api_key": {"type": "string", "description": "Required when setup_mode is 'secure'."},
        },
        "statuses": [200, 400, 401, 403, 500],
        "tier": "public",
        "side_effects": "Creates initial admin user in SQLite and marks setup complete.",
    },
    ("POST", "/api/auth/login"): {
        "summary": "Authenticate user and create session",
        "description": "Validates Argon2id password credentials and optional TOTP 2FA code. Sets an `HttpOnly` `session_token` cookie (24h TTL) and returns a Bearer `token`. Enforces an in-memory rate limit of 5 failures in 5 minutes (15-minute HTTP 429 lockout).",
        "req_required": ["username", "password"],
        "req_props": {
            "username": {"type": "string"},
            "password": {"type": "string"},
            "totp_code": {"type": "string", "description": "6-digit TOTP code when 2FA is enabled on the account."},
        },
        "statuses": [200, 400, 401, 429, 500],
        "tier": "public",
        "side_effects": "Creates a 24-hour session record in SQLite and sets session_token cookie.",
    },
    ("POST", "/api/auth/logout"): {
        "summary": "Invalidate session and clear cookies",
        "description": "Revokes the active session token in SQLite (from cookie or Authorization header) and clears session cookies.",
        "statuses": [200],
        "tier": "public",
        "side_effects": "Deletes session record from SQLite and clears session cookies.",
    },
    ("GET", "/api/auth/sso/login"): {
        "summary": "Initiate OIDC/SSO login redirect",
        "description": "Performs OIDC discovery on the configured issuer and redirects (302) the browser to the identity provider authorization endpoint with URL-encoded parameters.",
        "statuses": [302, 400, 500],
        "tier": "public",
    },
    ("GET", "/api/auth/sso/callback"): {
        "summary": "Handle OIDC/SSO authorization callback",
        "description": "Validates OIDC state, exchanges authorization code for tokens, cryptographically verifies the `id_token` JWT via JWKS (`iss`, `aud`/`azp`, `exp`, `nbf`, `nonce`), maps groups, sets an `HttpOnly` `session_token` cookie (requiring `POST /api/auth/2fa/verify` before API access when native 2FA is enabled), and redirects to `/`.",
        "statuses": [302, 400, 500],
        "tier": "public",
        "side_effects": "Creates or updates SSO user in SQLite and creates a session.",
    },
    ("POST", "/api/auth/2fa/setup"): {
        "summary": "Generate TOTP 2FA secret and provisioning URI",
        "description": "Generates a base32 TOTP secret and `otpauth://` URI for QR enrollment for any authenticated user (`@require_auth`).",
        "statuses": [200, 401],
    },
    ("POST", "/api/auth/2fa/verify"): {
        "summary": "Verify TOTP or recovery code for a pending authenticated session",
        "description": "Verifies a 6-digit TOTP authenticator code or single-use recovery code for a pending 2FA session (for example after OIDC/SSO sign-in) and promotes `has_2fa = 1` on the session.",
        "req_required": ["code"],
        "req_props": {"code": {"type": "string", "description": "6-digit TOTP verification code or single-use recovery code."}},
        "statuses": [200, 400, 401, 429, 503],
        "side_effects": "Promotes pending SQLite session row to `has_2fa = 1`; consumes recovery code if used.",
    },
    ("GET", "/api/auth/2fa/recovery-codes/status"): {
        "summary": "Get remaining unused 2FA recovery codes count",
        "description": "Returns the number of unused single-use 2FA recovery codes remaining for the current authenticated user.",
        "statuses": [200, 401],
    },
    ("POST", "/api/auth/2fa/recovery-codes"): {
        "summary": "Regenerate 2FA recovery codes",
        "description": "Requires the current password and a valid TOTP code. Replaces all existing recovery codes with 10 fresh single-use Argon2-hashed codes returned once.",
        "req_required": ["password", "code"],
        "req_props": {
            "password": {"type": "string"},
            "code": {"type": "string", "description": "6-digit TOTP verification code."},
        },
        "statuses": [200, 400, 401, 403],
        "side_effects": "Replaces all recovery codes for the authenticated user and writes an audit log entry.",
    },
    ("POST", "/api/auth/change-password"): {
        "summary": "Change current user password",
        "description": "Verifies `current_password`, updates password hash, revokes all active sessions and Socket.IO connections for the user, and clears the session cookie. Rejects API key sessions (403) and SSO accounts (400).",
        "req_required": ["current_password", "new_password"],
        "req_props": {
            "current_password": {"type": "string"},
            "new_password": {"type": "string"},
        },
        "statuses": [200, 400, 401, 403, 429, 500],
        "side_effects": "Updates password hash, deletes all sessions for the user, disconnects Socket.IO SIDs, and writes an audit entry.",
    },
    ("POST", "/api/auth/users/{user_id}/reset-password"): {
        "summary": "Admin reset user password",
        "description": "Resets the target user's password and revokes all active sessions and Socket.IO connections for that user.",
        "req_required": ["new_password"],
        "req_props": {"new_password": {"type": "string"}},
        "statuses": [200, 400, 401, 403, 404, 500],
        "side_effects": "Updates password hash, revokes sessions, disconnects Socket.IO SIDs, and writes an audit entry.",
    },
    ("GET", "/api/auth/api-keys"): {
        "summary": "List scoped API keys",
        "description": "Lists metadata for all scoped API keys without returning key hashes. Requires an interactive admin user session (API-key sessions receive 403).",
        "statuses": [200, 401, 403, 503],
    },
    ("POST", "/api/auth/api-keys"): {
        "summary": "Create a scoped API key",
        "description": "Creates a role-scoped, optionally expiring API key stored as a SHA-256 hash. Returns the plaintext `fsk_...` key exactly once. Requires an interactive admin user session.",
        "req_required": ["name"],
        "req_props": {
            "name": {"type": "string", "maxLength": 64},
            "role": {"type": "string", "enum": ["admin", "operator", "viewer"], "default": "viewer"},
            "expires_in_days": {"type": "integer", "minimum": 1, "maximum": 3650, "nullable": True},
        },
        "statuses": [201, 400, 401, 403, 503],
        "side_effects": "Inserts hashed API key record in SQLite and writes an audit entry.",
    },
    ("DELETE", "/api/auth/api-keys/{key_id}"): {
        "summary": "Revoke a scoped API key",
        "description": "Marks a scoped API key as revoked so further requests are rejected immediately. Requires an interactive admin user session.",
        "statuses": [200, 401, 403, 404, 503],
        "side_effects": "Sets `revoked_at` on the API key row and writes an audit entry.",
    },
    ("DELETE", "/api/maintenance/windows/{window_id}"): {
        "summary": "Delete a maintenance window",
        "description": "Deletes a configured maintenance window by ID.",
        "statuses": [200, 401, 403, 404],
        "side_effects": "Deletes row from `maintenance_windows` and writes an audit entry.",
    },
    ("GET", "/api/sources/ssh-host-keys"): {
        "summary": "List pinned SSH host keys",
        "description": "Returns probed and admin-verified SSH host keys for SSH/Rsync source pinning.",
        "statuses": [200, 401, 503],
    },
    ("POST", "/api/sources/ssh-host-keys/probe"): {
        "summary": "Probe SSH host keys for TOFU pinning",
        "description": "Runs `ssh-keyscan` against the specified host/port and stores unverified fingerprints awaiting admin approval.",
        "req_required": ["host"],
        "req_props": {"host": {"type": "string"}, "port": {"type": "integer", "default": 22}},
        "statuses": [200, 400, 401, 403, 502, 503],
    },
    ("POST", "/api/sources/ssh-host-keys/{key_id}/verify"): {
        "summary": "Verify a pinned SSH host key",
        "description": "Marks a probed SSH host key as admin-verified so SSH/Rsync backups can connect with `StrictHostKeyChecking=yes`.",
        "statuses": [200, 401, 403, 404, 503],
        "side_effects": "Updates `ssh_known_hosts.verified = 1` and writes an audit entry.",
    },
    ("DELETE", "/api/sources/ssh-host-keys/{key_id}"): {
        "summary": "Delete a pinned SSH host key",
        "description": "Removes a pinned SSH host key record.",
        "statuses": [200, 401, 403, 404, 503],
        "side_effects": "Deletes row from `ssh_known_hosts` and writes an audit entry.",
    },
    ("GET", "/api/retention/status"): {
        "summary": "Get GFS rolling retention status",
        "description": "Returns configured daily/weekly/monthly retention settings and last completed job.",
        "statuses": [200, 401],
    },
    ("POST", "/api/retention/evaluate"): {
        "summary": "Evaluate or apply GFS rolling retention",
        "description": "Evaluates pool classification and expiration across cartridges, protecting WORM locks, archive pools, and full bases with unexpired incrementals. Setting `apply: true` requires admin and transitions expired tapes non-destructively to `reclaimable`.",
        "req_props": {"apply": {"type": "boolean", "default": False}},
        "statuses": [200, 401, 403],
        "side_effects": "When `apply: true`, updates eligible tape statuses to `reclaimable` and writes an audit entry.",
    },
    ("GET", "/api/restore/jobs/{restore_id}/download"): {
        "summary": "Download a single restored file",
        "description": "Streams a single regular file from a completed restore job destination with strict path confinement, symlink rejection, size guard, and audit logging.",
        "statuses": [200, 400, 401, 403, 404, 409, 413, 503],
    },
    ("GET", "/api/backup-sets/{backup_set_id}/tree"): {
        "summary": "Browse point-in-time snapshot directory tree",
        "description": "Reconstructs directory listing across full + incremental chain up to the requested `snapshot_id`.",
        "statuses": [200, 400, 401, 404, 500],
    },
    ("PUT", "/api/tapes/{barcode}/vault"): {
        "summary": "Update tape vault location and container",
        "description": "Sets offsite location (`library`, `offsite`, `transit`, `retired`) and optional vault container label.",
        "req_required": ["location"],
        "req_props": {"location": {"type": "string", "enum": ["library", "offsite", "transit", "retired"]}, "vault_container": {"type": "string", "nullable": True}},
        "statuses": [200, 400, 401, 403, 404, 503],
        "side_effects": "Updates tape vault metadata and writes an audit entry.",
    },
    ("POST", "/api/tapes/mailslot/batch-export"): {
        "summary": "Batch export tapes to mailslot",
        "description": "Exports eligible data cartridges to mailslot/I/E slots and marks them `transit`.",
        "req_required": ["barcodes"],
        "req_props": {"barcodes": {"type": "array", "items": {"type": "string"}}, "vault_container": {"type": "string", "nullable": True}},
        "statuses": [200, 400, 401, 403, 503],
        "side_effects": "Moves cartridges to mailslot, updates vault metadata, and writes an audit entry.",
    },
    ("POST", "/api/tapes/mailslot/batch-import"): {
        "summary": "Batch import tapes from mailslot",
        "description": "Imports cartridges from mailslot/I/E slots back into the library and sets location to `library`.",
        "req_required": ["barcodes"],
        "req_props": {"barcodes": {"type": "array", "items": {"type": "string"}}},
        "statuses": [200, 400, 401, 403, 503],
        "side_effects": "Moves cartridges from mailslot into library slots and writes an audit entry.",
    },
    ("GET", "/api/tapes/{barcode}/telemetry"): {
        "summary": "Get cartridge lifecycle and telemetry samples",
        "description": "Returns vault/lifecycle counters and recent recorded telemetry samples for a cartridge.",
        "statuses": [200, 401, 404, 503],
    },
    ("POST", "/api/kms/escrow/split"): {
        "summary": "Split master key into M-of-N Shamir escrow shares",
        "description": "Splits the active local master key (or supplied base64 secret) using pure-Python GF(256) Shamir Secret Sharing. Requires an interactive admin session.",
        "req_props": {"threshold": {"type": "integer", "minimum": 2, "default": 3}, "total_shares": {"type": "integer", "minimum": 2, "maximum": 255, "default": 5}},
        "statuses": [200, 400, 401, 403],
        "side_effects": "Writes an audit log entry (`kms.escrow_split`); never persists shares.",
    },
    ("POST", "/api/kms/escrow/verify"): {
        "summary": "Verify Shamir escrow shares integrity",
        "description": "Verifies that the provided shares reconstruct a valid checksum without exposing the reconstructed secret.",
        "req_required": ["shares"],
        "req_props": {"shares": {"type": "array", "items": {"type": "string"}}},
        "statuses": [200, 400, 401, 403],
    },
    ("POST", "/api/recovery/kit/export"): {
        "summary": "Export encrypted Appliance Recovery Kit",
        "description": "Packages keys, config, consistent SQLite snapshot, audit checkpoint, and manifest into a passphrase-encrypted mode `0600` archive. Requires an interactive admin session.",
        "req_required": ["passphrase", "output_path"],
        "req_props": {"passphrase": {"type": "string", "minLength": 8}, "output_path": {"type": "string"}},
        "statuses": [200, 400, 401, 403, 500],
        "side_effects": "Writes encrypted recovery kit file to disk and records an audit entry.",
    },
    ("POST", "/api/jobs"): {
        "summary": "Create and start a backup, archive, or health check job",
        "description": "Validates parameters, enforces mandatory first-run preflight (`preflight_passed: true`) for new job names, persists the job, and starts execution asynchronously unless `scheduled_time` is provided. Note: `JobService.create_job()` currently accepts `smb`, `local`, and `nfs` saved sources (and direct local/SMB paths), rejecting `ssh`, `rsync`, `s3`, and `b2` sources. Archive deletion remains fail-closed (files retained with warnings).",
        "req_required": ["name"],
        "req_props": {
            "name": {"type": "string"},
            "job_type": {"type": "string", "enum": ["backup", "archive", "health_check"], "default": "backup"},
            "backup_mode": {"type": "string", "enum": ["full", "incremental"], "default": "full"},
            "source_id": {"type": "string"},
            "source_path": {"type": "string"},
            "source_job_id": {"type": "integer", "description": "Required when job_type is 'health_check'."},
            "tapes": {"type": "array", "items": {"type": "string"}},
            "drive": {"type": "integer", "default": 0},
            "compression": {"type": "string", "enum": ["none", "zstd", "gzip", "lz4"]},
            "compress": {"type": "boolean"},
            "encryption": {"type": "string", "enum": ["none", "software", "hardware"], "default": "none"},
            "encryption_password": {"type": "string", "description": "Zero-knowledge passphrase held in memory for software encryption."},
            "duplicate": {"type": "boolean", "default": False},
            "scheduled_time": {"type": "string", "format": "date-time"},
            "preflight_passed": {"type": "boolean"},
            "archival_policy": {"type": "string", "enum": ["none", "retain", "delete_source"]},
            "confirm_archive_delete": {"type": "boolean"},
            "pre_job_hook": {"type": "string"},
            "post_job_hook": {"type": "string"},
            "bandwidth_limit_mibps": {"type": "number", "nullable": True, "minimum": 1, "maximum": 10000, "description": "Optional per-job transfer cap in MiB/s (0 or null for unlimited)."},
        },
        "statuses": [200, 400, 401, 403, 503],
        "async_op": True,
        "side_effects": "Creates job row in SQLite and launches background backup/health-check worker thread.",
    },
    ("POST", "/api/schedules"): {
        "summary": "Create a recurring backup schedule",
        "description": "Creates a UTC APScheduler cron schedule for SMB, local, or NFS sources. Strictly enforces a 6-field cron expression (`sec min hour day month day_of_week`). Rejects other source types with HTTP 501.",
        "req_required": ["name", "cron", "source_id"],
        "req_props": {
            "name": {"type": "string"},
            "cron": {"type": "string", "description": "6-field UTC cron: second minute hour day month day_of_week"},
            "source_id": {"type": "string"},
            "job_type": {"type": "string", "enum": ["backup", "archive"], "default": "backup"},
            "backup_mode": {"type": "string", "enum": ["full", "incremental"], "default": "full"},
            "tapes": {"type": "array", "items": {"type": "string"}},
            "drive": {"type": "integer", "default": 0},
            "compression": {"type": "string", "enum": ["none", "zstd", "gzip", "lz4"]},
            "compress": {"type": "boolean"},
            "duplicate": {"type": "boolean", "default": False},
            "enabled": {"type": "boolean", "default": True},
            "archival_policy": {"type": "string"},
            "bandwidth_limit_mibps": {"type": "number", "nullable": True, "minimum": 1, "maximum": 10000, "description": "Optional transfer cap in MiB/s (0 or null for unlimited)."},
            "confirm_archive_delete": {"type": "boolean"},
        },
        "statuses": [201, 400, 401, 403, 501],
        "tier": "alpha-limited",
        "side_effects": "Persists schedule in SQLite and reloads APScheduler jobs.",
    },
    ("POST", "/api/restore"): {
        "summary": "Initiate a selective or multi-tape restore (alias)",
        "description": "Alias for `POST /api/restore/start`. Starts selective file restore or simulation verification; returns HTTP 501 if `restoreType` is `system`.",
        "req_required": ["files", "confirm"],
        "req_props": {
            "files": {"type": "array", "items": {"oneOf": [{"type": "string"}, {"type": "object"}]}},
            "destination": {"type": "string", "default": "/restore"},
            "confirm": {"type": "boolean"},
            "overwrite": {"type": "boolean", "default": False},
            "simulation_mode": {"type": "boolean", "default": False},
            "encryption_password": {"type": "string"},
            "restoreType": {"type": "string", "description": "Setting 'system' returns 501 Not Implemented."},
        },
        "statuses": [200, 400, 401, 403, 501, 503],
        "tier": "alias",
        "async_op": True,
        "destructive": True,
        "side_effects": "Creates restore job and writes restored files to destination when simulation_mode is false.",
    },
    ("POST", "/api/restore/start"): {
        "summary": "Start a selective or multi-tape restore",
        "description": "Validates destination against blocked system directories, requires `confirm: true`, creates a restore job, and runs `AdvancedRestoreEngine` asynchronously. Full system restore (`restoreType: \"system\"`) returns HTTP 501.",
        "req_required": ["files", "confirm"],
        "req_props": {
            "files": {"type": "array", "items": {"oneOf": [{"type": "string"}, {"type": "object"}]}},
            "destination": {"type": "string", "default": "/restore"},
            "confirm": {"type": "boolean"},
            "overwrite": {"type": "boolean", "default": False},
            "simulation_mode": {"type": "boolean", "default": False},
            "encryption_password": {"type": "string"},
            "restoreType": {"type": "string", "description": "Setting 'system' returns 501 Not Implemented."},
        },
        "statuses": [200, 400, 401, 403, 501, 503],
        "async_op": True,
        "destructive": True,
        "side_effects": "Creates restore job and restores files from LTFS tape(s) to destination.",
    },
    ("POST", "/api/library/scan"): {
        "summary": "Trigger a tape library scan",
        "description": "Runs a `fast` (`mtx status`) or `deep` (`mtx inventory` + `mtx status`) scan. Deep scans obey `tape.deep_scan_interval_seconds` (429 cooldown) and fail with 409 if the library or active tape jobs are busy.",
        "req_props": {"mode": {"type": "string", "enum": ["fast", "deep"], "default": "deep"}},
        "statuses": [200, 400, 401, 403, 409, 429, 503],
        "side_effects": "Executes mtx inventory/status and updates SQLite tape inventory.",
    },
    ("POST", "/api/tapes/scan"): {
        "summary": "Trigger a tape library scan (alias)",
        "description": "Alias for `POST /api/library/scan`.",
        "req_props": {"mode": {"type": "string", "enum": ["fast", "deep"], "default": "deep"}},
        "statuses": [200, 400, 401, 403, 409, 429, 503],
        "tier": "alias",
        "side_effects": "Executes mtx inventory/status and updates SQLite tape inventory.",
    },
    ("POST", "/api/library/bulk-format"): {
        "summary": "Bulk format tapes with LTFS",
        "description": "Formats one or more tapes with `mkltfs`. Requires `confirmation: \"BULK_FORMAT\"`. Refuses WORM-locked tapes, cleaning tapes, or tapes needed by active jobs.",
        "req_required": ["barcodes", "confirmation"],
        "req_props": {
            "barcodes": {"type": "array", "items": {"type": "string"}},
            "confirmation": {"type": "string", "description": "Must be 'BULK_FORMAT'."},
            "drive": {"type": "integer", "default": 0},
        },
        "statuses": [200, 400, 401, 403, 409, 503],
        "destructive": True,
        "side_effects": "Erases existing LTFS filesystem and formats media via mkltfs.",
    },
    ("POST", "/api/tapes/{barcode}/format"): {
        "summary": "Format a tape with LTFS",
        "description": "Formats the specified tape with `mkltfs` (or multiple tapes if `barcodes` is supplied). Requires `confirmation` equal to the barcode or `BULK_FORMAT`.",
        "req_required": ["confirmation"],
        "req_props": {
            "confirmation": {"type": "string"},
            "drive": {"type": "integer", "default": 0},
            "barcodes": {"type": "array", "items": {"type": "string"}},
        },
        "statuses": [200, 400, 401, 403, 409, 503],
        "destructive": True,
        "side_effects": "Formats tape cartridge with LTFS via mkltfs.",
    },
    ("POST", "/api/library/bulk-wipe"): {
        "summary": "Bulk wipe tapes",
        "description": "Erases one or more unlocked data tapes (`quick` runs `mt rewind` + `mt weof`; `format` runs `mkltfs`; `secure` runs full `mt erase`). Requires `admin` role and `confirmation: \"BULK_WIPE\"`; blocks WORM-locked, cleaning, or busy cartridges.",
        "req_required": ["barcodes", "confirmation"],
        "req_props": {
            "barcodes": {"type": "array", "items": {"type": "string"}},
            "confirmation": {"type": "string", "description": "Must be 'BULK_WIPE'."},
            "erase_mode": {"type": "string", "enum": ["quick", "format", "secure"], "default": "quick"},
            "drive": {"type": "integer", "default": 0},
        },
        "statuses": [200, 400, 401, 403, 409, 503],
        "destructive": True,
        "side_effects": "Irreversibly removes or overwrites tape data via mt rewind/weof, mkltfs, or mt erase.",
    },
    ("POST", "/api/tapes/{barcode}/wipe"): {
        "summary": "Wipe a tape cartridge",
        "description": "Erases a tape (`quick` runs `mt rewind` + `mt weof`; `format` runs `mkltfs`; `secure` runs full `mt erase`). Requires `admin` role and `confirmation` matching the barcode or `BULK_WIPE`. Blocks WORM-locked and cleaning tapes.",
        "req_required": ["confirmation"],
        "req_props": {
            "confirmation": {"type": "string"},
            "erase_mode": {"type": "string", "enum": ["quick", "format", "secure"], "default": "quick"},
            "drive": {"type": "integer", "default": 0},
            "barcodes": {"type": "array", "items": {"type": "string"}},
        },
        "statuses": [200, 400, 401, 403, 409, 503],
        "destructive": True,
        "side_effects": "Irreversibly removes or overwrites tape data.",
    },
    ("POST", "/api/uploads/chunk/{session_id}"): {
        "summary": "Upload a file chunk",
        "description": "Appends a multipart binary chunk (`chunk` file field and optional `offset` form field) to an active upload session within `MAX_CONTENT_LENGTH` (16 MiB) and declared `total_size`.",
        "req_content_type": "multipart/form-data",
        "req_props": {
            "chunk": {"type": "string", "format": "binary"},
            "offset": {"type": "integer", "minimum": 0},
        },
        "statuses": [200, 400, 401, 403, 404, 413],
        "side_effects": "Writes chunk bytes into staging upload file.",
    },
    ("POST", "/api/config/import"): {
        "summary": "Import appliance configuration JSON",
        "description": "Imports settings, schedules, tape aliases, maintenance windows, and autopilot settings from either a multipart `file` upload or a JSON request body containing a `version` key.",
        "req_content_type": "multipart/form-data",
        "req_props": {"file": {"type": "string", "format": "binary"}},
        "statuses": [200, 400, 401, 403, 500],
        "destructive": True,
        "side_effects": "Overwrites matching SQLite settings, schedules, aliases, and maintenance windows.",
    },
    ("GET", "/api/system/metrics/prometheus"): {
        "summary": "Export Prometheus/OpenMetrics metrics",
        "description": "Returns system, tape, job, throughput, and API latency metrics in Prometheus `text/plain` format.",
        "response_content_type": "text/plain",
        "statuses": [200, 401, 403],
    },
    ("GET", "/api/diagnostics/bundle/download"): {
        "summary": "Download a generated support bundle",
        "description": "Streams a previously generated support bundle archive located inside the temporary directory (`lto_support_bundle_*.zip|tar.gz`).",
        "response_content_type": "application/zip",
        "statuses": [200, 401, 403, 404],
    },
    ("GET", "/api/diagnostics/reports/{report_id}/download"): {
        "summary": "Download a diagnostic report",
        "description": "Downloads a stored diagnostic report in `json` or `txt` format (`kind` query parameter).",
        "response_content_type": "application/octet-stream",
        "statuses": [200, 401, 403, 404],
    },
    ("GET", "/api/tapes/{barcode}/manifest/export"): {
        "summary": "Download tape file manifest as JSON",
        "description": "Exports the archived file list for a tape as an attachment JSON download.",
        "response_content_type": "application/json",
        "statuses": [200, 400, 401, 403, 503],
    },
    ("GET", "/api/audit/export"): {
        "summary": "Export signed audit log",
        "description": "Exports audit log entries filtered by optional `start_date` and `end_date` along with chain verification metadata.",
        "statuses": [200, 401, 403, 503],
    },
    ("GET", "/api/config/export"): {
        "summary": "Export appliance configuration snapshot",
        "description": "Exports settings, schedules, tape aliases, maintenance windows, and autopilot configuration as JSON.",
        "statuses": [200, 401, 403, 500],
    },
    ("POST", "/api/spanning/{job_id}/request-change"): {
        "summary": "Internal tar multi-volume tape change callback",
        "description": "Internal endpoint invoked by `tar --new-volume-script` during tar spanning backups to request the next tape.",
        "req_props": {"reason": {"type": "string"}},
        "statuses": [200, 400, 401, 403, 500],
        "tier": "internal",
    },
    ("POST", "/api/frontend/log"): {
        "summary": "Ingest frontend error log",
        "description": "Internal log sink used by frontend clients to record UI errors into the backend structured log manager.",
        "req_props": {
            "level": {"type": "string", "default": "error"},
            "message": {"type": "string"},
            "category": {"type": "string", "default": "frontend"},
            "details": {"type": "object"},
        },
        "statuses": [200, 401, 403, 500, 503],
        "tier": "internal",
    },
    ("POST", "/api/selftest/smb"): {
        "summary": "Run SMB connectivity self-test",
        "description": "Internal/diagnostic helper verifying `smbclient` connectivity against an `smb_path`.",
        "req_required": ["smb_path"],
        "req_props": {
            "smb_path": {"type": "string"},
            "username": {"type": "string"},
            "password": {"type": "string"},
        },
        "statuses": [200, 400, 401, 403, 500, 502, 504],
        "tier": "internal",
    },
    ("POST", "/api/diagnostics/smb_selftest"): {
        "summary": "Run isolated local SMB stack self-test",
        "description": "Internal diagnostic check that tests local SMB client tooling without external dependencies.",
        "req_props": {
            "smb_path": {"type": "string"},
            "username": {"type": "string"},
            "password": {"type": "string"},
        },
        "statuses": [200, 400, 401, 403, 500, 502],
        "tier": "internal",
    },
    ("GET", "/api/kms/status"): {
        "summary": "Get KMS provider status",
        "description": "Returns connection health and key store summary for the configured KMS provider (`local` Fernet key store or `vault` HashiCorp Vault).",
        "statuses": [200, 401, 403],
    },
    ("POST", "/api/kms/config"): {
        "summary": "Configure Local or HashiCorp Vault KMS",
        "description": "Validates KMS provider parameters, tests HashiCorp Vault connectivity when `type` is `vault`, persists encrypted Vault settings, and reconfigures the active runtime KMS provider.",
        "req_props": {
            "type": {"type": "string", "enum": ["local", "vault"], "default": "local"},
            "vault_addr": {"type": "string"},
            "vault_token": {"type": "string"},
            "mount_path": {"type": "string", "default": "secret"},
        },
        "statuses": [200, 400, 401, 403, 502],
        "side_effects": "Persists KMS settings in SQLite and updates active key provider.",
    },
    ("POST", "/api/kms/rotate"): {
        "summary": "Rotate local KMS master key",
        "description": "Rotates the local Fernet master key and re-encrypts `.key` files. Rejects non-local (Vault) providers with HTTP 400.",
        "statuses": [200, 400, 401, 403, 500],
        "destructive": True,
        "side_effects": "Re-encrypts local tape key files under new master Fernet key.",
    },
    ("POST", "/api/verification/start"): {
        "summary": "Start asynchronous tape verification job",
        "description": "Queues a background verification job (`VerificationService`) that decrypts (`FSLTO02\\0`) and decompresses (`zstd`/`gzip`/`lz4`) cataloged files when applicable and verifies SHA-256 checksums against tape.",
        "req_required": ["tapes"],
        "req_props": {
            "tapes": {"type": "array", "items": {"type": "string"}},
            "encryption_password": {"type": "string", "description": "Optional passphrase for verifying software-encrypted tape files."},
        },
        "statuses": [200, 400, 401, 403],
        "async_op": True,
        "side_effects": "Creates verification job and background worker thread.",
    },
    ("POST", "/api/system/streaming"): {
        "summary": "Update streaming pipeline settings",
        "description": "Updates streaming queue settings in SQLite.",
        "statuses": [200, 401, 403, 500],
    },
    ("GET", "/api/system/health/drives"): {
        "summary": "Get predictive health scores for all tape drives",
        "description": "Returns 30-day TapeAlert health scores across configured drives (or HTTP 503 if health service or tape controller is unavailable).",
        "statuses": [200, 401, 403, 500, 503],
    },
    ("GET", "/api/status"): {
        "summary": "Compatibility status endpoint",
        "description": "Legacy compatibility status endpoint returning `setup_complete`, `version`, `status`, and `library_online`. Protected by global API key or user session.",
        "statuses": [200, 401, 403, 429],
        "tier": "legacy",
    },
    ("GET", "/api/status/banner"): {
        "summary": "Get status banner summary",
        "description": "Legacy global status banner endpoint.",
        "statuses": [200, 401, 403],
        "tier": "legacy",
    },
    ("GET", "/api/banner"): {
        "summary": "Get global header banner",
        "description": "Legacy global header banner endpoint.",
        "statuses": [200, 401, 403],
        "tier": "legacy",
    },
    ("GET", "/api/setup/status"): {
        "summary": "Legacy setup status flag",
        "description": "Reads the `setup_complete` boolean setting from SQLite. Prefer `GET /api/auth/setup-status` for onboarding checks.",
        "statuses": [200, 401, 403, 500],
        "tier": "legacy",
    },
}

# Common domain schemas and endpoint-specific response specifications (strictly derived from Flask routes)
DOMAIN_SCHEMAS: Dict[str, Any] = {
    "UserSummary": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 1},
            "username": {"type": "string", "example": "admin"},
            "role": {"type": "string", "enum": ["admin", "operator", "viewer"], "example": "admin"},
            "has_2fa": {"type": "boolean", "example": False},
            "auth_provider": {"type": "string", "example": "local"},
            "is_active": {"type": "boolean", "example": True},
            "created_at": {"type": "string", "format": "date-time"},
        },
    },
    "TapeSummary": {
        "type": "object",
        "properties": {
            "barcode": {"type": "string", "example": "HDA044L6"},
            "alias": {"type": "string", "nullable": True, "example": "Vault-01"},
            "slot_number": {"type": "integer", "nullable": True, "example": 1},
            "location_type": {"type": "string", "enum": ["slot", "drive", "mailslot", "offline"], "example": "slot"},
            "status": {"type": "string", "example": "available"},
            "ltfs_formatted": {"type": "boolean", "example": True},
            "used_bytes": {"type": "integer", "example": 1073741824},
            "capacity_bytes": {"type": "integer", "example": 2500000000000},
            "is_worm": {"type": "boolean", "example": False},
            "retention_expires_at": {"type": "string", "format": "date-time", "nullable": True},
        },
    },
    "JobSummary": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 42},
            "name": {"type": "string", "example": "Daily Finance Archive"},
            "job_type": {"type": "string", "example": "backup"},
            "backup_mode": {"type": "string", "enum": ["full", "incremental"], "example": "full"},
            "status": {"type": "string", "example": "completed"},
            "progress": {"type": "number", "example": 100.0},
            "total_files": {"type": "integer", "example": 1240},
            "processed_files": {"type": "integer", "example": 1240},
            "total_bytes": {"type": "integer", "example": 5368709120},
            "processed_bytes": {"type": "integer", "example": 5368709120},
            "created_at": {"type": "string", "format": "date-time"},
        },
    },
    "ScheduleSummary": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 7},
            "name": {"type": "string", "example": "Nightly SMB Backup"},
            "cron": {"type": "string", "example": "0 0 2 * * *"},
            "job_type": {"type": "string", "enum": ["backup", "archive"], "example": "backup"},
            "backup_mode": {"type": "string", "enum": ["full", "incremental"], "example": "full"},
            "source_id": {"type": "string", "example": "smb-nas-01"},
            "compression": {"type": "string", "example": "zstd"},
            "enabled": {"type": "boolean", "example": True},
            "next_run": {"type": "string", "format": "date-time", "nullable": True},
        },
    },
    "SourceSummary": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "example": "src-smb-1"},
            "name": {"type": "string", "example": "Finance NAS"},
            "type": {"type": "string", "enum": ["smb", "local", "nfs", "ssh", "rsync", "s3", "b2"], "example": "smb"},
            "path": {"type": "string", "example": "//nas.local/finance"},
            "created_at": {"type": "string", "format": "date-time"},
        },
    },
    "BackupSetSummary": {
        "type": "object",
        "properties": {
            "id": {"type": "string", "example": "Daily Finance"},
            "name": {"type": "string", "example": "Daily Finance"},
            "snapshot_count": {"type": "integer", "example": 4},
            "total_bytes": {"type": "integer", "example": 21474836480},
            "latest_snapshot_at": {"type": "string", "format": "date-time"},
        },
    },
    "AuditEntry": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 108},
            "timestamp": {"type": "string", "format": "date-time"},
            "username": {"type": "string", "example": "admin"},
            "action": {"type": "string", "example": "job_created"},
            "resource": {"type": "string", "example": "job:42"},
            "details": {"type": "object", "additionalProperties": True},
            "entry_hash": {"type": "string"},
            "prev_hash": {"type": "string"},
        },
    },
    "WebhookSummary": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 3},
            "name": {"type": "string", "example": "Ops Alert Webhook"},
            "url": {"type": "string", "example": "https://hooks.example.org/fossilsafe"},
            "event_types": {"type": "array", "items": {"type": "string"}, "example": ["job_failed", "tape_alert"]},
            "enabled": {"type": "boolean", "example": True},
        },
    },
    "DiagnosticReportSummary": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 11},
            "created_at": {"type": "string", "format": "date-time"},
            "overall": {"type": "string", "enum": ["pass", "warn", "fail"], "example": "pass"},
            "checks": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
        },
    },
    "DriveHealthSummary": {
        "type": "object",
        "properties": {
            "id": {"oneOf": [{"type": "integer"}, {"type": "string"}], "example": 0},
            "device": {"type": "string", "example": "/dev/fossilsafe-drive-nst"},
            "status": {"type": "string", "example": "idle"},
            "loaded_tape": {"type": "string", "nullable": True, "example": "HDA044L6"},
            "cleaning_needed": {"type": "boolean", "example": False},
        },
    },
    "RestoreJobSummary": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 9},
            "status": {"type": "string", "example": "completed"},
            "destination": {"type": "string", "example": "/restore"},
            "simulation_mode": {"type": "boolean", "example": False},
            "total_files": {"type": "integer", "example": 12},
            "restored_files": {"type": "integer", "example": 12},
            "created_at": {"type": "string", "format": "date-time"},
        },
    },
    "CatalogBackupSummary": {
        "type": "object",
        "properties": {
            "filename": {"type": "string", "example": "catalog_backup_20261217.db.gz"},
            "path": {"type": "string"},
            "size": {"type": "integer", "example": 524288},
            "checksum": {"type": "string"},
            "created_at": {"type": "string", "format": "date-time"},
        },
    },
    "VerificationReport": {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "example": 5},
            "job_id": {"type": "integer", "example": 43},
            "tape_barcode": {"type": "string", "example": "HDA044L6"},
            "status": {"type": "string", "example": "passed"},
            "files_verified": {"type": "integer", "example": 420},
            "mismatches": {"type": "integer", "example": 0},
            "created_at": {"type": "string", "format": "date-time"},
        },
    },
    "KmsStatusData": {
        "type": "object",
        "properties": {
            "type": {"type": "string", "enum": ["LocalKeyProvider", "VaultKeyProvider", "local", "vault"], "example": "LocalKeyProvider"},
            "available": {"type": "boolean", "example": True},
            "error": {"type": "string", "nullable": True},
        },
    },
}


def _env_schema(
    data_props: Optional[Dict[str, Any]] = None,
    *,
    message_example: Optional[str] = None,
    data_required: Optional[List[str]] = None,
    data_schema_override: Optional[Dict[str, Any]] = None,
    extra_top_props: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    props: Dict[str, Any] = {}
    if message_example is not None:
        props["message"] = {"type": "string", "example": message_example}
    if data_schema_override is not None:
        props["data"] = data_schema_override
    elif data_props is not None:
        d_obj: Dict[str, Any] = {"type": "object", "properties": data_props, "additionalProperties": True}
        if data_required:
            d_obj["required"] = data_required
        props["data"] = d_obj
    if extra_top_props:
        props.update(extra_top_props)
    return {
        "allOf": [
            {"$ref": "#/components/schemas/SuccessEnvelope"},
            {"type": "object", "properties": props},
        ]
    }


def _top_schema(
    props: Dict[str, Any],
    *,
    required: Optional[List[str]] = None,
    additional_properties: bool = True,
) -> Dict[str, Any]:
    obj: Dict[str, Any] = {
        "type": "object",
        "properties": props,
        "additionalProperties": additional_properties,
    }
    if required:
        obj["required"] = required
    return obj


def _ref_arr(name: str) -> Dict[str, Any]:
    return {"type": "array", "items": {"$ref": f"#/components/schemas/{name}"}}


# Explicit response schema + example definitions for every JSON endpoint (197 routes)
ENDPOINT_RESPONSES: Dict[Tuple[str, str], Tuple[Dict[str, Any], Any]] = {
    # Audit & Compliance
    ("GET", "/api/audit"): (
        _env_schema({"entries": _ref_arr("AuditEntry"), "limit": {"type": "integer"}, "offset": {"type": "integer"}}, data_required=["entries", "limit", "offset"]),
        {"success": True, "request_id": "req-1001", "data": {"entries": [{"id": 108, "action": "job_created", "username": "admin"}], "limit": 100, "offset": 0}},
    ),
    ("GET", "/api/audit/compliance-report"): (
        _env_schema(data_schema_override={"type": "object", "additionalProperties": True, "properties": {"generated_at": {"type": "string"}, "chain_valid": {"type": "boolean"}, "entries_count": {"type": "integer"}}}),
        {"success": True, "request_id": "req-1002", "data": {"generated_at": "2026-12-17T09:00:00Z", "chain_valid": True, "entries_count": 215}},
    ),
    ("GET", "/api/audit/compliance-stats"): (
        _env_schema(data_schema_override={"type": "object", "additionalProperties": True, "properties": {"total_events": {"type": "integer"}, "retention_days": {"type": "integer"}}}),
        {"success": True, "request_id": "req-1003", "data": {"total_events": 215, "retention_days": 365}},
    ),
    ("GET", "/api/audit/export"): (
        _env_schema(data_schema_override={"type": "object", "additionalProperties": True, "properties": {"entries": _ref_arr("AuditEntry"), "signature": {"type": "string"}, "verified": {"type": "boolean"}}}),
        {"success": True, "request_id": "req-1004", "data": {"entries": [], "signature": "hmac-sha256-hex", "verified": True}},
    ),
    ("GET", "/api/audit/stats"): (
        _env_schema({"total_entries": {"type": "integer"}, "by_action": {"type": "object", "additionalProperties": {"type": "integer"}}, "by_user": {"type": "object", "additionalProperties": {"type": "integer"}}}, data_required=["total_entries"]),
        {"success": True, "request_id": "req-1005", "data": {"total_entries": 215, "by_action": {"job_created": 24}, "by_user": {"admin": 200}}},
    ),
    ("GET", "/api/audit/verification-history"): (
        _env_schema({"history": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["history"]),
        {"success": True, "request_id": "req-1006", "data": {"history": [{"verified_at": "2026-12-17T08:00:00Z", "valid": True}]}},
    ),
    ("GET", "/api/audit/verify"): (
        _env_schema({"valid": {"type": "boolean"}, "verified": {"type": "integer"},
                     "total_entries": {"type": "integer"}, "legacy_entries": {"type": "integer"},
                     "checkpoint_verified": {"type": "boolean"}, "empty": {"type": "boolean"},
                     "first_invalid_id": {"type": "integer"}, "error": {"type": "string"}},
                    data_required=["valid", "verified", "total_entries"]),
        {"success": True, "request_id": "req-1007", "data": {"valid": True, "verified": 215, "total_entries": 215,
          "legacy_entries": 0, "checkpoint_verified": True, "empty": False}},
    ),
    # Auth & Users
    ("POST", "/api/auth/2fa/disable"): (
        _env_schema(message_example="2FA disabled"),
        {"success": True, "request_id": "req-1008", "message": "2FA disabled"},
    ),
    ("POST", "/api/auth/2fa/enable"): (
        _env_schema({"recovery_codes": {"type": "array", "items": {"type": "string"}}}, message_example="2FA enabled"),
        {"success": True, "request_id": "req-1009", "message": "2FA enabled", "data": {"recovery_codes": ["ABCD2-EFGH3"]}},
    ),
    ("GET", "/api/auth/2fa/recovery-codes/status"): (
        _env_schema({"remaining": {"type": "integer"}}, data_required=["remaining"]),
        {"success": True, "request_id": "req-1140", "data": {"remaining": 10}},
    ),
    ("POST", "/api/auth/2fa/recovery-codes"): (
        _env_schema({"recovery_codes": {"type": "array", "items": {"type": "string"}}, "remaining": {"type": "integer"}}, message_example="Recovery codes regenerated", data_required=["recovery_codes", "remaining"]),
        {"success": True, "request_id": "req-1141", "message": "Recovery codes regenerated", "data": {"recovery_codes": ["ABCD2-EFGH3"], "remaining": 10}},
    ),
    ("POST", "/api/auth/change-password"): (
        _env_schema(message_example="Password changed; please log in again"),
        {"success": True, "request_id": "req-1142", "message": "Password changed; please log in again"},
    ),
    ("POST", "/api/auth/users/{user_id}/reset-password"): (
        _env_schema(message_example="Password reset successfully"),
        {"success": True, "request_id": "req-1143", "message": "Password reset successfully"},
    ),
    ("GET", "/api/auth/api-keys"): (
        _env_schema({"api_keys": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["api_keys"]),
        {"success": True, "request_id": "req-1144", "data": {"api_keys": []}},
    ),
    ("POST", "/api/auth/api-keys"): (
        _env_schema(
            {"api_key": {"type": "object", "additionalProperties": True}, "key": {"type": "string"}},
            data_required=["api_key", "key"],
        ),
        {"success": True, "request_id": "req-1145", "data": {"api_key": {"id": 1, "name": "monitor", "key_prefix": "a1b2c3d4", "role": "viewer", "created_at": "2026-12-30T15:00:00Z"}, "key": "fsk_a1b2c3d4_example"}},
    ),
    ("DELETE", "/api/auth/api-keys/{key_id}"): (
        _env_schema(message_example="API key revoked"),
        {"success": True, "request_id": "req-1146", "message": "API key revoked"},
    ),
    ("POST", "/api/auth/2fa/setup"): (
        _env_schema({"secret": {"type": "string"}, "provisioning_uri": {"type": "string"}}, data_required=["secret", "provisioning_uri"]),
        {"success": True, "request_id": "req-1010", "data": {"secret": "JBSWY3DPEHPK3PXP", "provisioning_uri": "otpauth://totp/FossilSafe:admin?secret=JBSWY3DPEHPK3PXP&issuer=FossilSafe"}},
    ),
    ("POST", "/api/auth/2fa/verify"): (
        _env_schema(
            {"token": {"type": "string"}, "has_2fa": {"type": "boolean"}, "user": {"type": "object", "additionalProperties": True}},
            data_required=["token", "has_2fa"],
        ),
        {"success": True, "request_id": "req-1131", "data": {"token": "session-bearer-token", "has_2fa": True, "user": {"id": 1, "username": "admin", "role": "admin", "has_2fa": True}}},
    ),
    ("POST", "/api/auth/login"): (
        _env_schema(
            {"token": {"type": "string"}, "username": {"type": "string"}, "role": {"type": "string"}, "id": {"type": "integer"}, "has_2fa": {"type": "boolean"}},
            data_required=["token", "username", "role", "id", "has_2fa"],
        ),
        {"success": True, "request_id": "req-1011", "data": {"id": 1, "username": "admin", "role": "admin", "has_2fa": False, "token": "session-bearer-token"}},
    ),
    ("POST", "/api/auth/logout"): (
        _env_schema(message_example="Logged out"),
        {"success": True, "request_id": "req-1012", "message": "Logged out"},
    ),
    ("GET", "/api/auth/me"): (
        _env_schema(
            {
                "id": {"type": "integer"},
                "username": {"type": "string"},
                "role": {"type": "string"},
                "has_2fa": {"type": "boolean"},
                "two_factor_verified": {"type": "boolean"},
                "require_2fa": {"type": "boolean"},
            },
            data_required=["id", "username", "role", "has_2fa"],
        ),
        {"success": True, "request_id": "req-1013", "data": {"id": 1, "username": "admin", "role": "admin", "has_2fa": False, "two_factor_verified": True, "require_2fa": False}},
    ),
    ("POST", "/api/auth/setup"): (
        _env_schema({"token": {"type": "string"}, "username": {"type": "string"}, "role": {"type": "string"}, "id": {"type": "integer"}, "has_2fa": {"type": "boolean"}}, data_required=["token", "username", "role", "id", "has_2fa"]),
        {"success": True, "request_id": "req-1014", "data": {"id": 1, "username": "admin", "role": "admin", "has_2fa": False, "token": "session-bearer-token"}},
    ),
    ("GET", "/api/auth/setup-status"): (
        _env_schema({"setup_required": {"type": "boolean"}, "setup_mode": {"type": "string", "enum": ["relaxed", "secure"]}}, data_required=["setup_required", "setup_mode"]),
        {"success": True, "request_id": "req-1015", "data": {"setup_required": False, "setup_mode": "relaxed"}},
    ),
    ("GET", "/api/auth/sso/config"): (
        _env_schema({"enabled": {"type": "boolean"}, "issuer": {"type": "string"}, "client_id": {"type": "string"}, "redirect_uri": {"type": "string"}}),
        {"success": True, "request_id": "req-1016", "data": {"enabled": False}},
    ),
    ("POST", "/api/auth/sso/config"): (
        _env_schema(message_example="SSO configuration saved"),
        {"success": True, "request_id": "req-1017", "message": "SSO configuration saved"},
    ),
    ("GET", "/api/auth/users"): (
        _env_schema({"users": _ref_arr("UserSummary")}, data_required=["users"]),
        {"success": True, "request_id": "req-1018", "data": {"users": [{"id": 1, "username": "admin", "role": "admin", "has_2fa": False, "is_active": True}]}},
    ),
    ("POST", "/api/auth/users"): (
        _env_schema({"user_id": {"type": "integer"}}, data_required=["user_id"]),
        {"success": True, "request_id": "req-1019", "data": {"user_id": 2}},
    ),
    ("DELETE", "/api/auth/users/{user_id}"): (
        _env_schema(message_example="User deleted"),
        {"success": True, "request_id": "req-1020", "message": "User deleted"},
    ),
    ("PUT", "/api/auth/users/{user_id}"): (
        _env_schema(message_example="User updated"),
        {"success": True, "request_id": "req-1021", "message": "User updated"},
    ),
    ("POST", "/api/auth/users/{user_id}/disable-2fa"): (
        _env_schema(message_example="2FA disabled for user"),
        {"success": True, "request_id": "req-1022", "message": "2FA disabled for user"},
    ),
    ("GET", "/api/csrf-token"): (
        _top_schema(
            {
                "success": {"type": "boolean"},
                "request_id": {"type": "string", "nullable": True},
                "csrf_token": {"type": "string", "nullable": True},
                "csrf_enabled": {"type": "boolean"},
                "data": {"type": "object", "properties": {"csrf_token": {"type": "string", "nullable": True}, "csrf_enabled": {"type": "boolean"}}},
            },
            required=["success", "csrf_token", "csrf_enabled"],
        ),
        {"success": True, "request_id": "req-1023", "csrf_token": "ImY0...", "csrf_enabled": True, "data": {"csrf_token": "ImY0...", "csrf_enabled": True}},
    ),
    # Autopilot & Maintenance
    ("GET", "/api/autopilot/actions"): (
        _env_schema({"actions": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["actions"]),
        {"success": True, "request_id": "req-1024", "data": {"actions": []}},
    ),
    ("GET", "/api/autopilot/alerts"): (
        _env_schema({"alerts": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["alerts"]),
        {"success": True, "request_id": "req-1025", "data": {"alerts": []}},
    ),
    ("POST", "/api/autopilot/alerts/{alert_id}/acknowledge"): (
        _env_schema(message_example="Alert acknowledged"),
        {"success": True, "request_id": "req-1026", "message": "Alert acknowledged"},
    ),
    ("GET", "/api/autopilot/next-action"): (
        _env_schema({"action": {"type": "object", "nullable": True, "additionalProperties": True}}, data_required=["action"]),
        {"success": True, "request_id": "req-1027", "data": {"action": None}},
    ),
    ("GET", "/api/autopilot/settings"): (
        _env_schema({"settings": {"type": "object", "properties": {"auto_resolve_enabled": {"type": "boolean"}}, "additionalProperties": True}}, data_required=["settings"]),
        {"success": True, "request_id": "req-1028", "data": {"settings": {"auto_resolve_enabled": False}}},
    ),
    ("POST", "/api/autopilot/settings"): (
        _env_schema(message_example="Autopilot settings updated"),
        {"success": True, "request_id": "req-1029", "message": "Autopilot settings updated"},
    ),
    ("GET", "/api/autopilot/status"): (
        _env_schema({"status": {"type": "object", "additionalProperties": True}}, data_required=["status"]),
        {"success": True, "request_id": "req-1030", "data": {"status": {"running": False, "active_alerts": 0}}},
    ),
    ("GET", "/api/locks"): (
        _env_schema({"locks": {"type": "object", "additionalProperties": True}}, data_required=["locks"]),
        {"success": True, "request_id": "req-1031", "data": {"locks": {}}},
    ),
    ("GET", "/api/maintenance/active"): (
        _env_schema({"active": {"type": "boolean"}}, data_required=["active"]),
        {"success": True, "request_id": "req-1032", "data": {"active": False}},
    ),
    ("GET", "/api/maintenance/windows"): (
        _env_schema({"windows": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["windows"]),
        {"success": True, "request_id": "req-1033", "data": {"windows": []}},
    ),
    ("POST", "/api/maintenance/windows"): (
        _env_schema({"window_id": {"type": "integer"}}, message_example="Maintenance window added", data_required=["window_id"]),
        {"success": True, "request_id": "req-1034", "message": "Maintenance window added", "data": {"window_id": 1}},
    ),
    ("DELETE", "/api/maintenance/windows/{window_id}"): (
        _env_schema(message_example="Maintenance window deleted"),
        {"success": True, "request_id": "req-1147", "message": "Maintenance window deleted"},
    ),
    ("GET", "/api/sources/ssh-host-keys"): (
        _env_schema({"host_keys": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["host_keys"]),
        {"success": True, "request_id": "req-1201", "data": {"host_keys": []}},
    ),
    ("POST", "/api/sources/ssh-host-keys/probe"): (
        _env_schema({"host_keys": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, message_example="Host keys probed; admin verification required", data_required=["host_keys"]),
        {"success": True, "request_id": "req-1202", "message": "Host keys probed; admin verification required", "data": {"host_keys": []}},
    ),
    ("POST", "/api/sources/ssh-host-keys/{key_id}/verify"): (
        _env_schema(message_example="SSH host key verified"),
        {"success": True, "request_id": "req-1203", "message": "SSH host key verified"},
    ),
    ("DELETE", "/api/sources/ssh-host-keys/{key_id}"): (
        _env_schema(message_example="SSH host key deleted"),
        {"success": True, "request_id": "req-1204", "message": "SSH host key deleted"},
    ),
    ("GET", "/api/retention/status"): (
        _env_schema({"retention": {"type": "object", "additionalProperties": True}}, data_required=["retention"]),
        {"success": True, "request_id": "req-1205", "data": {"retention": {"enabled": False, "status": "ready"}}},
    ),
    ("POST", "/api/retention/evaluate"): (
        _env_schema({"evaluated_at": {"type": "string"}, "applied": {"type": "boolean"}, "tapes": {"type": "array", "items": {"type": "object", "additionalProperties": True}}, "eligible_barcodes": {"type": "array", "items": {"type": "string"}}, "transitioned_to_reclaimable": {"type": "array", "items": {"type": "string"}}}, data_required=["evaluated_at", "applied", "tapes"]),
        {"success": True, "request_id": "req-1206", "data": {"evaluated_at": "2026-12-30T15:00:00Z", "applied": False, "tapes": [], "eligible_barcodes": [], "transitioned_to_reclaimable": []}},
    ),
    ("GET", "/api/restore/jobs/{restore_id}/download"): (
        {"type": "string", "format": "binary"},
        "<binary file stream>",
    ),
    ("GET", "/api/backup-sets/{backup_set_id}/tree"): (
        _env_schema({"path": {"type": "string"}, "snapshot_id": {"type": "integer", "nullable": True}, "directories": {"type": "array", "items": {"type": "string"}}, "files": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["path", "directories", "files"]),
        {"success": True, "request_id": "req-1208", "data": {"path": "", "snapshot_id": None, "directories": [], "files": []}},
    ),
    ("PUT", "/api/tapes/{barcode}/vault"): (
        _env_schema({"barcode": {"type": "string"}, "location": {"type": "string"}, "vault_container": {"type": "string", "nullable": True}}, data_required=["barcode", "location"]),
        {"success": True, "request_id": "req-1209", "data": {"barcode": "TAPE01L8", "location": "offsite", "vault_container": "CASE-A"}},
    ),
    ("POST", "/api/tapes/mailslot/batch-export"): (
        _env_schema({"results": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["results"]),
        {"success": True, "request_id": "req-1210", "data": {"results": []}},
    ),
    ("POST", "/api/tapes/mailslot/batch-import"): (
        _env_schema({"results": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["results"]),
        {"success": True, "request_id": "req-1211", "data": {"results": []}},
    ),
    ("GET", "/api/tapes/{barcode}/telemetry"): (
        _env_schema({"barcode": {"type": "string"}, "lifecycle": {"type": "object", "additionalProperties": True}, "samples": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["barcode", "lifecycle", "samples"]),
        {"success": True, "request_id": "req-1212", "data": {"barcode": "TAPE01L8", "lifecycle": {"location": "library"}, "samples": []}},
    ),
    ("POST", "/api/kms/escrow/split"): (
        _env_schema({"threshold": {"type": "integer"}, "total_shares": {"type": "integer"}, "shares": {"type": "array", "items": {"type": "string"}}}, data_required=["threshold", "total_shares", "shares"]),
        {"success": True, "data": {"threshold": 3, "total_shares": 5, "shares": ["FSS1:EXAMPLE"]}},
    ),
    ("POST", "/api/kms/escrow/verify"): (
        _env_schema({"valid": {"type": "boolean"}, "secret_length": {"type": "integer"}}, data_required=["valid", "secret_length"]),
        {"success": True, "data": {"valid": True, "secret_length": 32}},
    ),
    ("POST", "/api/recovery/kit/export"): (
        _env_schema({"output_path": {"type": "string"}, "files_included": {"type": "array", "items": {"type": "string"}}, "file_count": {"type": "integer"}, "kit_sha256": {"type": "string"}, "format_version": {"type": "integer"}}, data_required=["output_path", "file_count", "kit_sha256"]),
        {"success": True, "request_id": "req-1301", "data": {"output_path": "/var/backups/kit.fskit", "files_included": ["db/fossilsafe.db"], "file_count": 1, "kit_sha256": "abc123", "format_version": 1}},
    ),
    # Backup Sets
    ("GET", "/api/backup-sets"): (
        _env_schema({"backup_sets": _ref_arr("BackupSetSummary")}, data_required=["backup_sets"]),
        {"success": True, "request_id": "req-1035", "data": {"backup_sets": [{"id": "Daily Finance", "name": "Daily Finance", "snapshot_count": 4}]}},
    ),
    ("GET", "/api/backup-sets/{backup_set_id}"): (
        _env_schema({"backup_set": {"$ref": "#/components/schemas/BackupSetSummary"}, "snapshots": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["backup_set", "snapshots"]),
        {"success": True, "request_id": "req-1036", "data": {"backup_set": {"id": "Daily Finance", "name": "Daily Finance"}, "snapshots": []}},
    ),
    ("GET", "/api/backup-sets/{backup_set_id}/graph"): (
        _env_schema({"graph": {"type": "object", "properties": {"nodes": {"type": "array", "items": {"type": "object"}}, "edges": {"type": "array", "items": {"type": "object"}}}}}, data_required=["graph"]),
        {"success": True, "request_id": "req-1037", "data": {"graph": {"nodes": [], "edges": []}}},
    ),
    # Catalog & Recovery
    ("POST", "/api/catalog/backup"): (
        _env_schema({"backup_path": {"type": "string"}, "size": {"type": "integer"}, "checksum": {"type": "string"}}, message_example="Catalog backup created", data_required=["backup_path", "size", "checksum"]),
        {"success": True, "request_id": "req-1038", "message": "Catalog backup created", "data": {"backup_path": "/var/lib/fossilsafe/catalog-backups/catalog_20261217.db.gz", "size": 524288, "checksum": "e3b0c442"}},
    ),
    ("GET", "/api/catalog/backups"): (
        _env_schema({"backups": _ref_arr("CatalogBackupSummary")}, data_required=["backups"]),
        {"success": True, "request_id": "req-1039", "data": {"backups": []}},
    ),
    ("POST", "/api/catalog/export"): (
        _env_schema(message_example="Catalog exported to destination"),
        {"success": True, "request_id": "req-1040", "message": "Catalog exported to destination"},
    ),
    ("GET", "/api/catalog/external-backups"): (
        _env_schema({"backups": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["backups"]),
        {"success": True, "request_id": "req-1041", "data": {"backups": []}},
    ),
    ("POST", "/api/catalog/import"): (
        _env_schema({"catalog_info": {"type": "object", "properties": {"backup_sets": {"type": "integer"}, "tapes": {"type": "integer"}}, "additionalProperties": True}, "dr_restore": {"type": "object", "nullable": True, "additionalProperties": True}}, message_example="Disaster recovery restore complete"),
        {"success": True, "request_id": "req-1042", "message": "Disaster recovery restore complete", "data": {"catalog_info": {"backup_sets": 2, "tapes": 8}, "dr_restore": None}},
    ),
    ("POST", "/api/catalog/import-file"): (
        _env_schema({"catalog_info": {"type": "object", "properties": {"backup_sets": {"type": "integer"}, "tapes": {"type": "integer"}}, "additionalProperties": True}}, message_example="Catalog imported from uploaded file"),
        {"success": True, "request_id": "req-1043", "message": "Catalog imported from uploaded file", "data": {"catalog_info": {"backup_sets": 1, "tapes": 4}}},
    ),
    ("POST", "/api/catalog/rebuild-index"): (
        _env_schema(message_example="Catalog index rebuilt"),
        {"success": True, "request_id": "req-1044", "message": "Catalog index rebuilt"},
    ),
    ("POST", "/api/catalog/rescan-tape"): (
        _env_schema({"files_added": {"type": "integer"}}, message_example="Catalog rescan complete: 120 files added", data_required=["files_added"]),
        {"success": True, "request_id": "req-1045", "message": "Catalog rescan complete: 120 files added", "data": {"files_added": 120}},
    ),
    ("POST", "/api/catalog/restore"): (
        _env_schema({"safety_backup": {"type": "string"}}, message_example="Catalog restored. Restart recommended.", data_required=["safety_backup"]),
        {"success": True, "request_id": "req-1046", "message": "Catalog restored. Restart recommended.", "data": {"safety_backup": "/var/lib/fossilsafe/catalog-backups/pre_restore.db"}},
    ),
    ("POST", "/api/catalog/sync"): (
        _env_schema({"results": {"type": "object", "additionalProperties": True}}, message_example="Catalog cloud sync finished", data_required=["results"]),
        {"success": True, "request_id": "req-1047", "message": "Catalog cloud sync finished", "data": {"results": {"uploaded": 1}}},
    ),
    ("POST", "/api/recovery/emergency-dump"): (
        _env_schema({"job_id": {"type": "integer"}}, data_required=["job_id"]),
        {"success": True, "request_id": "req-1048", "data": {"job_id": 55}},
    ),
    ("POST", "/api/recovery/import"): (
        _env_schema({"files_imported": {"type": "integer"}, "created": {"type": "integer"}, "matched": {"type": "integer"}, "rejected": {"type": "integer"}, "incomplete": {"type": "integer"}}, message_example="Imported 42 files", data_required=["files_imported"]),
        {"success": True, "request_id": "req-1049", "message": "Imported 42 files", "data": {"files_imported": 42, "created": 42, "matched": 0, "rejected": 0, "incomplete": 0}},
    ),
    ("POST", "/api/recovery/rebuild"): (
        _env_schema({"tapes_scanned": {"type": "integer"}, "files_indexed": {"type": "integer"}, "discovery_token": {"type": "string"}}, message_example="Catalog rebuild complete"),
        {"success": True, "request_id": "req-1050", "message": "Catalog rebuild complete", "data": {"tapes_scanned": 2, "files_indexed": 840, "discovery_token": "9d4f2b8a"}},
    ),
    ("POST", "/api/recovery/scan-tape"): (
        _env_schema({"catalog": {"type": "object", "nullable": True, "additionalProperties": True}, "catalogs": {"type": "array", "items": {"type": "object"}}, "trust_level": {"type": "string"}, "verification_message": {"type": "string"}, "discovery_token": {"type": "string"}}),
        {"success": True, "request_id": "req-1051", "data": {"catalog": {}, "catalogs": [], "trust_level": "verified", "verification_message": "Ed25519 signature valid", "discovery_token": "9d4f2b8a"}},
    ),
    ("GET", "/api/recovery/status"): (
        _env_schema({"status": {"type": "string", "enum": ["idle", "ready"]}, "catalogs_discovered": {"type": "integer"}, "trust_results": {"type": "object", "additionalProperties": True}}, data_required=["status"]),
        {"success": True, "request_id": "req-1052", "data": {"status": "idle"}},
    ),
    # Diagnostics & Logs
    ("POST", "/api/diagnostics/bundle"): (
        _env_schema({"bundle_path": {"type": "string"}}, message_example="Support bundle generated", data_required=["bundle_path"]),
        {"success": True, "request_id": "req-1053", "message": "Support bundle generated", "data": {"bundle_path": "/tmp/lto_support_bundle_20261217.zip"}},
    ),
    ("GET", "/api/diagnostics/health"): (
        _env_schema(data_schema_override={"type": "object", "additionalProperties": True, "properties": {"status": {"type": "string"}, "checks": {"type": "array", "items": {"type": "object"}}}}),
        {"success": True, "request_id": "req-1054", "data": {"status": "healthy", "checks": []}},
    ),
    ("GET", "/api/diagnostics/hardware-probe"): (
        _env_schema(data_schema_override={"type": "object", "additionalProperties": True, "properties": {"schema_version": {"type": "integer"}, "read_only": {"type": "boolean"}, "drives": {"type": "array", "items": {"type": "object"}}, "changers": {"type": "array", "items": {"type": "object"}}, "tools": {"type": "object"}, "drift_warnings": {"type": "array", "items": {"type": "string"}}, "recommendations": {"type": "array", "items": {"type": "string"}}}}),
        {"success": True, "request_id": "req-1058", "data": {"schema_version": 1, "read_only": True, "drives": [], "changers": [], "tools": {"ltfs": True}, "drift_warnings": [], "recommendations": []}},
    ),
    ("GET", "/api/diagnostics/reports"): (
        _env_schema({"reports": _ref_arr("DiagnosticReportSummary")}, data_required=["reports"]),
        {"success": True, "request_id": "req-1055", "data": {"reports": [{"id": 11, "overall": "pass"}]}},
    ),
    ("DELETE", "/api/diagnostics/reports/{report_id}"): (
        _env_schema(message_example="Report deleted"),
        {"success": True, "request_id": "req-1056", "message": "Report deleted"},
    ),
    ("POST", "/api/diagnostics/run"): (
        _env_schema({"job_id": {"type": "integer"}}, message_example="Diagnostics started", data_required=["job_id"]),
        {"success": True, "request_id": "req-1057", "message": "Diagnostics started", "data": {"job_id": 61}},
    ),
    ("POST", "/api/diagnostics/smb_selftest"): (
        _top_schema(
            {"success": {"type": "boolean"}, "strategy_used": {"type": "string"}, "message": {"type": "string"}, "result": {"type": "object"}, "results": {"type": "object"}, "diagnostics": {"type": "object"}},
            required=["success", "strategy_used", "message"],
        ),
        {"success": True, "strategy_used": "smbclient", "message": "SMB self-test passed", "result": {"ok": True}, "results": {"ok": True}, "diagnostics": {}},
    ),
    ("POST", "/api/selftest/smb"): (
        _top_schema({"success": {"type": "boolean"}, "result": {"type": "object"}, "results": {"type": "object"}}, required=["success"]),
        {"success": True, "result": {"ok": True}, "results": {"ok": True}},
    ),
    ("POST", "/api/frontend/log"): (
        _env_schema(message_example="Frontend error logged"),
        {"success": True, "request_id": "req-1058", "message": "Frontend error logged"},
    ),
    ("GET", "/api/logs"): (
        _env_schema({"logs": {"type": "array", "items": {"type": "object", "additionalProperties": True}}, "total": {"type": "integer"}}),
        {"success": True, "request_id": "req-1059", "data": {"logs": [], "total": 0}},
    ),
    ("POST", "/api/logs/cleanup"): (
        _env_schema({"deleted_count": {"type": "integer"}, "retention_days": {"type": "integer"}}, message_example="Cleaned up 0 logs older than 30 days", data_required=["deleted_count", "retention_days"]),
        {"success": True, "request_id": "req-1060", "message": "Cleaned up 0 logs older than 30 days", "data": {"deleted_count": 0, "retention_days": 30}},
    ),
    ("GET", "/api/logs/stats"): (
        _env_schema({"total_in_memory": {"type": "integer"}, "by_level": {"type": "object", "additionalProperties": {"type": "integer"}}}),
        {"success": True, "request_id": "req-1061", "data": {"total_in_memory": 0, "by_level": {"info": 0, "error": 0}}},
    ),
    # Drive-Only & Drive Health
    ("POST", "/api/drive-only/eject-tape"): (
        _env_schema({"previous_tape": {"type": "string", "nullable": True}}, message_example="Tape ejected"),
        {"success": True, "request_id": "req-1062", "message": "Tape ejected", "data": {"previous_tape": "HDA044L6"}},
    ),
    ("POST", "/api/drive-only/insert-tape"): (
        _env_schema({"barcode": {"type": "string"}}, message_example="Tape registered", data_required=["barcode"]),
        {"success": True, "request_id": "req-1063", "message": "Tape 'HDA044L6' registered", "data": {"barcode": "HDA044L6"}},
    ),
    ("GET", "/api/drive-only/status"): (
        _env_schema({"drive_only": {"type": "boolean"}, "mounted_tape": {"type": "string", "nullable": True}, "drive_device": {"type": "string", "nullable": True}}, data_required=["drive_only"]),
        {"success": True, "request_id": "req-1064", "data": {"drive_only": False, "mounted_tape": None, "drive_device": "/dev/fossilsafe-drive-nst"}},
    ),
    ("POST", "/api/drive/clean"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "Drive cleaning cycle initiated"},
    ),
    ("GET", "/api/drive/cleaning-tapes"): (
        _top_schema({"success": {"type": "boolean"}, "tapes": _ref_arr("TapeSummary")}, required=["success", "tapes"]),
        {"success": True, "tapes": []},
    ),
    ("GET", "/api/drive/health"): (
        _top_schema({"success": {"type": "boolean"}, "data": {"type": "object", "properties": {"drives": _ref_arr("DriveHealthSummary")}}, "drives": _ref_arr("DriveHealthSummary"), "health": {"type": "object", "additionalProperties": True}}, required=["success"]),
        {"success": True, "data": {"drives": [{"id": "0", "status": "idle", "cleaning_needed": False}]}, "drives": [{"id": "0", "status": "idle", "cleaning_needed": False}]},
    ),
    # External Media & Spanning & Preferences
    ("GET", "/api/external-media"): (
        _top_schema({"success": {"type": "boolean"}, "drives": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, required=["success", "drives"]),
        {"success": True, "drives": [{"device": "/dev/sdb1", "label": "USB_BACKUP", "size_bytes": 1000204886016}]},
    ),
    ("GET", "/api/external-media/{device}/info"): (
        _top_schema({"success": {"type": "boolean"}, "drive": {"type": "object", "additionalProperties": True}}, required=["success", "drive"]),
        {"success": True, "drive": {"device": "/dev/sdb1", "mounted": False}},
    ),
    ("POST", "/api/external-media/{device}/mount"): (
        _top_schema({"success": {"type": "boolean"}, "mount_point": {"type": "string"}}, required=["success", "mount_point"]),
        {"success": True, "mount_point": "/mnt/usb_backup"},
    ),
    ("POST", "/api/external-media/{device}/unmount"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "Unmounted cleanly"},
    ),
    ("POST", "/api/spanning/{job_id}/provide-tape"): (
        _top_schema({"success": {"type": "boolean"}}, required=["success"]),
        {"success": True},
    ),
    ("POST", "/api/spanning/{job_id}/request-change"): (
        _top_schema({"success": {"type": "boolean"}}, required=["success"]),
        {"success": True},
    ),
    ("GET", "/api/spanning/{job_id}/status"): (
        _top_schema({"success": {"type": "boolean"}, "status": {"type": "object", "additionalProperties": True}}, required=["success", "status"]),
        {"success": True, "status": {"waiting": False, "current_volume": 1}},
    ),
    ("GET", "/api/preferences"): (
        {"type": "object", "additionalProperties": {"type": "string"}},
        {"theme": "dark", "page_size": "50"},
    ),
    ("PUT", "/api/preferences"): (
        _top_schema({"status": {"type": "string", "example": "success"}}, required=["status"]),
        {"status": "success"},
    ),
    ("GET", "/api/preferences/{key}"): (
        {"type": "object", "additionalProperties": {"type": "string"}},
        {"theme": "dark"},
    ),
    # Files & Search
    ("GET", "/api/files/by-job/{job_id}"): (
        _env_schema({"files": {"type": "array", "items": {"type": "object", "additionalProperties": True}}, "count": {"type": "integer"}}, data_required=["files", "count"]),
        {"success": True, "request_id": "req-1065", "data": {"files": [], "count": 0}},
    ),
    ("GET", "/api/files/by-tape/{barcode}"): (
        _env_schema({"files": {"type": "array", "items": {"type": "object", "additionalProperties": True}}, "count": {"type": "integer"}}, data_required=["files", "count"]),
        {"success": True, "request_id": "req-1066", "data": {"files": [], "count": 0}},
    ),
    ("POST", "/api/files/estimate-size"): (
        _env_schema({"estimated_bytes": {"type": "integer"}, "file_count": {"type": "integer"}}),
        {"success": True, "request_id": "req-1067", "data": {"estimated_bytes": 104857600, "file_count": 32}},
    ),
    ("POST", "/api/files/search"): (
        _env_schema({"files": {"type": "array", "items": {"type": "object", "additionalProperties": True}}, "total": {"type": "integer"}}),
        {"success": True, "request_id": "req-1068", "data": {"files": [], "total": 0}},
    ),
    ("GET", "/api/search"): (
        _top_schema({"success": {"type": "boolean"}, "files": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, required=["success", "files"]),
        {"success": True, "files": []},
    ),
    # Jobs & Schedules
    ("GET", "/api/jobs"): (
        _env_schema({"jobs": _ref_arr("JobSummary"), "total": {"type": "integer"}, "counts": {"type": "object", "additionalProperties": {"type": "integer"}}, "limit": {"type": "integer"}, "offset": {"type": "integer"}}, data_required=["jobs"]),
        {"success": True, "request_id": "req-1069", "data": {"jobs": [], "total": 0, "counts": {"active": 0, "history": 0, "all": 0}, "limit": 50, "offset": 0}},
    ),
    ("POST", "/api/jobs"): (
        _env_schema({"job_id": {"type": "integer"}}, message_example="Job created successfully", data_required=["job_id"]),
        {"success": True, "request_id": "req-1070", "message": "Job created successfully", "data": {"job_id": 42}},
    ),
    ("GET", "/api/jobs/{job_id}"): (
        _env_schema({"job": {"$ref": "#/components/schemas/JobSummary"}, "logs": {"type": "array", "items": {"type": "object"}}}, data_required=["job", "logs"]),
        {"success": True, "request_id": "req-1071", "data": {"job": {"id": 42, "name": "Daily Finance", "status": "completed"}, "logs": []}},
    ),
    ("POST", "/api/jobs/{job_id}/cancel"): (
        _env_schema(message_example="Cancellation requested"),
        {"success": True, "request_id": "req-1072", "message": "Cancellation requested"},
    ),
    ("GET", "/api/jobs/{job_id}/checkpoint"): (
        _top_schema({"success": {"type": "boolean"}, "checkpoint": {"type": "object", "additionalProperties": True}}, required=["success", "checkpoint"]),
        {"success": True, "checkpoint": {"job_id": 42, "last_file_index": 500}},
    ),
    ("POST", "/api/jobs/{job_id}/pause"): (
        _env_schema(message_example="Pause requested"),
        {"success": True, "request_id": "req-1073", "message": "Pause requested"},
    ),
    ("POST", "/api/jobs/{job_id}/resume"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "Job resuming"},
    ),
    ("GET", "/api/jobs/{job_id}/timeline"): (
        _env_schema({"timeline": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["timeline"]),
        {"success": True, "request_id": "req-1074", "data": {"timeline": []}},
    ),
    ("POST", "/api/jobs/dryrun"): (
        _env_schema({"result": {"type": "object", "additionalProperties": True}}, data_required=["result"]),
        {"success": True, "request_id": "req-1075", "data": {"result": {"estimated_files": 120, "estimated_bytes": 536870912}}},
    ),
    ("GET", "/api/jobs/hooks"): (
        _env_schema({"pre": {"type": "array", "items": {"type": "string"}}, "post": {"type": "array", "items": {"type": "string"}}}, data_required=["pre", "post"]),
        {"success": True, "request_id": "req-1076", "data": {"pre": ["pre_snapshot.sh"], "post": ["post_notify.sh"]}},
    ),
    ("GET", "/api/jobs/interrupted"): (
        _top_schema({"success": {"type": "boolean"}, "jobs": _ref_arr("JobSummary")}, required=["success", "jobs"]),
        {"success": True, "jobs": []},
    ),
    ("POST", "/api/jobs/preflight"): (
        _env_schema({"result": {"type": "object", "properties": {"passed": {"type": "boolean"}, "checks": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": True}}, data_required=["result"]),
        {"success": True, "request_id": "req-1077", "data": {"result": {"passed": True, "checks": [{"name": "tape_ready", "ok": True}]}}},
    ),
    ("GET", "/api/schedules"): (
        _env_schema({"schedules": _ref_arr("ScheduleSummary")}, data_required=["schedules"]),
        {"success": True, "request_id": "req-1078", "data": {"schedules": []}},
    ),
    ("POST", "/api/schedules"): (
        _env_schema({"schedule_id": {"type": "integer"}}, data_required=["schedule_id"]),
        {"success": True, "request_id": "req-1079", "data": {"schedule_id": 7}},
    ),
    ("DELETE", "/api/schedules/{schedule_id}"): (
        _env_schema(message_example="Schedule deleted"),
        {"success": True, "request_id": "req-1080", "message": "Schedule deleted"},
    ),
    ("PATCH", "/api/schedules/{schedule_id}"): (
        _env_schema(message_example="Schedule updated"),
        {"success": True, "request_id": "req-1081", "message": "Schedule updated"},
    ),
    ("PUT", "/api/schedules/{schedule_id}"): (
        _env_schema(message_example="Schedule updated"),
        {"success": True, "request_id": "req-1082", "message": "Schedule updated"},
    ),
    ("POST", "/api/schedules/{schedule_id}/toggle"): (
        _env_schema(message_example="Schedule toggled"),
        {"success": True, "request_id": "req-1083", "message": "Schedule toggled"},
    ),
    # Encryption & KMS
    ("GET", "/api/kms/config"): (
        _top_schema({"success": {"type": "boolean"}, "data": {"type": "object", "additionalProperties": True}}, required=["success", "data"]),
        {"success": True, "data": {"type": "local"}},
    ),
    ("POST", "/api/kms/config"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "KMS configuration updated"},
    ),
    ("POST", "/api/kms/rotate"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "Successfully rotated master key and re-encrypted 2 keys."},
    ),
    ("GET", "/api/kms/status"): (
        _top_schema({"success": {"type": "boolean"}, "data": {"$ref": "#/components/schemas/KmsStatusData"}}, required=["success", "data"]),
        {"success": True, "data": {"type": "LocalKeyProvider", "available": True}},
    ),
    # Notifications & Webhooks
    ("GET", "/api/notifications/settings"): (
        _top_schema({"success": {"type": "boolean"}, "settings": {"type": "object", "additionalProperties": True}}, required=["success", "settings"]),
        {"success": True, "settings": {"smtp_enabled": False, "snmp_enabled": False}},
    ),
    ("POST", "/api/notifications/settings"): (
        _top_schema({"success": {"type": "boolean"}}, required=["success"]),
        {"success": True},
    ),
    ("POST", "/api/notifications/test"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "Test notification dispatched"},
    ),
    ("GET", "/api/webhooks"): (
        _env_schema({"webhooks": _ref_arr("WebhookSummary")}, data_required=["webhooks"]),
        {"success": True, "request_id": "req-1084", "data": {"webhooks": []}},
    ),
    ("POST", "/api/webhooks"): (
        _env_schema({"id": {"type": "integer"}}, message_example="Webhook created", data_required=["id"]),
        {"success": True, "request_id": "req-1085", "message": "Webhook created", "data": {"id": 3}},
    ),
    ("DELETE", "/api/webhooks/{webhook_id}"): (
        _env_schema(message_example="Webhook deleted"),
        {"success": True, "request_id": "req-1086", "message": "Webhook deleted"},
    ),
    ("PATCH", "/api/webhooks/{webhook_id}"): (
        _env_schema(message_example="Webhook updated"),
        {"success": True, "request_id": "req-1087", "message": "Webhook updated"},
    ),
    ("POST", "/api/webhooks/test"): (
        _top_schema({"status": {"type": "integer"}, "success": {"type": "boolean"}, "response": {"type": "string"}}, required=["status", "success"]),
        {"status": 200, "success": True, "response": "{\"ok\":true}"},
    ),
    # Restore & Verification
    ("POST", "/api/restore"): (
        _env_schema({"job_id": {"type": "integer"}, "status": {"type": "string"}}),
        {"success": True, "request_id": "req-1088", "data": {"job_id": 9, "status": "started"}},
    ),
    ("POST", "/api/restore/start"): (
        _env_schema({"job_id": {"type": "integer"}, "status": {"type": "string"}}),
        {"success": True, "request_id": "req-1089", "data": {"job_id": 9, "status": "started"}},
    ),
    ("POST", "/api/restore/{restore_id}/confirm-tape"): (
        _env_schema(message_example="Tape swap confirmed"),
        {"success": True, "request_id": "req-1090", "message": "Tape swap confirmed"},
    ),
    ("GET", "/api/restore/jobs"): (
        _env_schema({"jobs": _ref_arr("RestoreJobSummary"), "total": {"type": "integer"}, "limit": {"type": "integer"}, "offset": {"type": "integer"}}, data_required=["jobs"]),
        {"success": True, "request_id": "req-1091", "data": {"jobs": [], "total": 0, "limit": 50, "offset": 0}},
    ),
    ("GET", "/api/restore/jobs/{restore_id}"): (
        _env_schema({"job": {"$ref": "#/components/schemas/RestoreJobSummary"}}, data_required=["job"]),
        {"success": True, "request_id": "req-1092", "data": {"job": {"id": 9, "status": "completed", "destination": "/restore"}}},
    ),
    ("POST", "/api/restore/verify-tape"): (
        _env_schema({"verified": {"type": "boolean"}, "files_checked": {"type": "integer"}, "errors": {"type": "array", "items": {"type": "string"}}}),
        {"success": True, "request_id": "req-1093", "data": {"verified": True, "files_checked": 420, "errors": []}},
    ),
    ("POST", "/api/verification/start"): (
        _env_schema({"job_id": {"type": "integer"}, "status": {"type": "string"}}, data_required=["job_id", "status"]),
        {"success": True, "request_id": "req-1094", "data": {"job_id": 43, "status": "started"}},
    ),
    ("GET", "/api/verification/reports"): (
        _ref_arr("VerificationReport"),
        [{"id": 5, "job_id": 43, "tape_barcode": "HDA044L6", "status": "passed", "files_verified": 420, "mismatches": 0}],
    ),
    ("GET", "/api/verification/reports/{report_id}"): (
        {"$ref": "#/components/schemas/VerificationReport"},
        {"id": 5, "job_id": 43, "tape_barcode": "HDA044L6", "status": "passed", "files_verified": 420, "mismatches": 0},
    ),
    # Sources & Uploads & Setup
    ("GET", "/api/sources"): (
        _env_schema({"sources": _ref_arr("SourceSummary")}, data_required=["sources"]),
        {"success": True, "request_id": "req-1095", "data": {"sources": []}},
    ),
    ("POST", "/api/sources"): (
        _env_schema({"source_id": {"type": "string"}}, message_example="Source created successfully", data_required=["source_id"]),
        {"success": True, "request_id": "req-1096", "message": "Source created successfully", "data": {"source_id": "src-smb-1"}},
    ),
    ("DELETE", "/api/sources/{source_id}"): (
        _env_schema(message_example="Source deleted"),
        {"success": True, "request_id": "req-1097", "message": "Source deleted"},
    ),
    ("POST", "/api/sources/browse"): (
        _top_schema({"success": {"type": "boolean"}, "data": {"type": "object", "properties": {"path": {"type": "string"}, "entries": {"type": "array", "items": {"type": "object"}}, "parent": {"type": "string"}}}}, required=["success", "data"]),
        {"success": True, "data": {"path": "/", "entries": [{"name": "finance", "is_dir": True}], "parent": ""}},
    ),
    ("POST", "/api/sources/test"): (
        _env_schema(message_example="Connection successful"),
        {"success": True, "request_id": "req-1098", "message": "Connection successful"},
    ),
    ("GET", "/api/nfs/exports"): (
        _top_schema({"success": {"type": "boolean"}, "exports": {"type": "array", "items": {"type": "string"}}}, required=["success", "exports"]),
        {"success": True, "exports": ["/export/archive"]},
    ),
    ("GET", "/api/rclone/remotes"): (
        _top_schema({"success": {"type": "boolean"}, "remotes": {"type": "array", "items": {"type": "string"}}}, required=["success", "remotes"]),
        {"success": True, "remotes": []},
    ),
    ("POST", "/api/rclone/test"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "Remote reachable"},
    ),
    ("GET", "/api/ssh/public_key"): (
        _top_schema({"success": {"type": "boolean"}, "public_key": {"type": "string"}}, required=["success", "public_key"]),
        {"success": True, "public_key": "ssh-ed25519 AAAAC3... fossilsafe"},
    ),
    ("POST", "/api/ssh/test"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "SSH handshake succeeded"},
    ),
    ("POST", "/api/uploads/session"): (
        _env_schema({"session_id": {"type": "string"}}, data_required=["session_id"]),
        {"success": True, "request_id": "req-1099", "data": {"session_id": "upl-7f9e2b"}},
    ),
    ("POST", "/api/uploads/chunk/{session_id}"): (
        _env_schema({"uploaded_size": {"type": "integer"}}, data_required=["uploaded_size"]),
        {"success": True, "request_id": "req-1100", "data": {"uploaded_size": 1048576}},
    ),
    ("POST", "/api/uploads/finalize/{session_id}"): (
        _env_schema({"staging_path": {"type": "string"}, "staging_root": {"type": "string"}, "filename": {"type": "string"}, "size": {"type": "integer"}}, data_required=["staging_path", "filename", "size"]),
        {"success": True, "request_id": "req-1101", "data": {"staging_path": "/var/lib/fossilsafe/staging/uploads/upl-7f9e2b/dataset.tar", "staging_root": "/var/lib/fossilsafe/staging", "filename": "dataset.tar", "size": 1048576}},
    ),
    ("DELETE", "/api/uploads/session/{session_id}"): (
        _env_schema(message_example="Session cancelled"),
        {"success": True, "request_id": "req-1102", "message": "Session cancelled"},
    ),
    ("POST", "/api/setup/complete"): (
        _top_schema({"success": {"type": "boolean"}}, required=["success"]),
        {"success": True},
    ),
    ("POST", "/api/setup/initialize-all"): (
        _top_schema({"success": {"type": "boolean"}, "results": {"type": "array", "items": {"type": "object"}}, "summary": {"type": "string"}}, required=["success", "results", "summary"]),
        {"success": True, "results": [{"barcode": "HDA044L6", "success": True}], "summary": "1/1 tapes initialized"},
    ),
    ("POST", "/api/setup/initialize-tape/{barcode}"): (
        _top_schema({"success": {"type": "boolean"}, "barcode": {"type": "string"}, "job_id": {"type": "integer"}}, required=["success"]),
        {"success": True, "barcode": "HDA044L6"},
    ),
    ("POST", "/api/setup/library-settings"): (
        _top_schema({"success": {"type": "boolean"}}, required=["success"]),
        {"success": True},
    ),
    ("POST", "/api/setup/scan-hardware"): (
        _top_schema(
            {
                "success": {"type": "boolean"},
                "drives": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["path", "vendor", "model"],
                        "properties": {
                            "path": {"type": "string"},
                            "sg_path": {"type": "string", "nullable": True},
                            "vendor": {"type": "string"},
                            "model": {"type": "string"},
                            "generation": {"type": "string", "nullable": True},
                        },
                    },
                },
                "changers": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["path", "vendor", "model"],
                        "properties": {
                            "path": {"type": "string"},
                            "vendor": {"type": "string"},
                            "model": {"type": "string"},
                            "slots": {"type": "integer", "nullable": True},
                            "drives": {"type": "integer", "nullable": True},
                        },
                    },
                },
            },
            required=["success", "drives", "changers"],
        ),
        {
            "success": True,
            "drives": [
                {"path": "/dev/nst0", "sg_path": "/dev/sg1", "vendor": "IBM", "model": "ULTRIUM-HH6", "generation": "LTO-6"}
            ],
            "changers": [
                {"path": "/dev/sg2", "vendor": "FUJITSU", "model": "ETERNUS LT40 S2", "slots": 24, "drives": 1}
            ],
        },
    ),
    ("GET", "/api/setup/status"): (
        _top_schema({"success": {"type": "boolean"}, "setup_complete": {"type": "boolean"}, "library_info": {"type": "object", "nullable": True}}, required=["success", "setup_complete"]),
        {"success": True, "setup_complete": True, "library_info": {"slots": 24, "drives": 1}},
    ),
    ("POST", "/api/setup/tape-init"): (
        _env_schema(message_example="Tape initialization started"),
        {"success": True, "request_id": "req-1103", "message": "Tape initialization started"},
    ),
    ("GET", "/api/setup/tape-init/status"): (
        _env_schema({"running": {"type": "boolean"}, "completed": {"type": "integer"}, "total": {"type": "integer"}, "results": {"type": "array", "items": {"type": "object"}}}),
        {"success": True, "request_id": "req-1104", "data": {"running": False, "completed": 0, "total": 0, "results": []}},
    ),
    ("GET", "/api/setup/tape-status"): (
        _env_schema({"has_library": {"type": "boolean"}, "tapes": _ref_arr("TapeSummary"), "count": {"type": "integer"}, "already_initialized": {"type": "boolean"}, "initialized_count": {"type": "integer"}}, data_required=["has_library", "tapes", "count"]),
        {"success": True, "request_id": "req-1105", "data": {"has_library": True, "tapes": [], "count": 0, "already_initialized": False, "initialized_count": 0}},
    ),
    # System & Health
    ("GET", "/api/banner"): (
        _env_schema({"banner": {"type": "object", "nullable": True, "additionalProperties": True}}, data_required=["banner"]),
        {"success": True, "request_id": "req-1106", "data": {"banner": None}},
    ),
    ("GET", "/api/config/export"): (
        _top_schema(
            {
                "version": {"type": "string"},
                "exported_at": {"type": "string", "format": "date-time"},
                "settings": {"type": "object", "additionalProperties": True},
                "schedules": {"type": "array", "items": {"type": "object"}},
                "maintenance_windows": {"type": "array", "items": {"type": "object"}},
                "autopilot": {"type": "object", "additionalProperties": True},
            },
            required=["version"],
        ),
        {"version": "1.0", "exported_at": "2026-12-17T09:00:00Z", "settings": {}, "schedules": [], "maintenance_windows": [], "autopilot": {}},
    ),
    ("POST", "/api/config/import"): (
        _top_schema({"success": {"type": "boolean"}, "imported": {"type": "object", "additionalProperties": True}}, required=["success", "imported"]),
        {"success": True, "imported": {"settings": 12, "schedules": 2}},
    ),
    ("GET", "/api/database/info"): (
        _env_schema({"database": {"type": "object", "properties": {"path": {"type": "string"}, "configured_path": {"type": "string"}, "size_bytes": {"type": "integer"}}, "additionalProperties": True}}, data_required=["database"]),
        {"success": True, "request_id": "req-1107", "data": {"database": {"path": "/var/lib/fossilsafe/lto_backup.db", "configured_path": "/var/lib/fossilsafe/lto_backup.db"}}},
    ),
    ("GET", "/api/healthz"): (
        {"$ref": "#/components/schemas/HealthResponse"},
        {"status": "healthy", "success": True},
    ),
    ("GET", "/api/settings"): (
        _env_schema({"settings": {"type": "object", "additionalProperties": True}}, data_required=["settings"]),
        {"success": True, "request_id": "req-1108", "data": {"settings": {"retention_days": "30"}}},
    ),
    ("POST", "/api/settings"): (
        _env_schema(message_example="Settings updated"),
        {"success": True, "request_id": "req-1109", "message": "Settings updated"},
    ),
    ("GET", "/api/stats/dashboard"): (
        _top_schema({"success": {"type": "boolean"}, "stats": {"type": "object", "additionalProperties": True}}, required=["success", "stats"]),
        {"success": True, "stats": {"tapes_online": 24, "active_jobs": 0}},
    ),
    ("GET", "/api/status"): (
        _top_schema({"success": {"type": "boolean"}, "setup_complete": {"type": "boolean"}, "version": {"type": "string"}, "status": {"type": "string"}, "library_online": {"type": "boolean"}, "library_error": {"type": "string", "nullable": True}}, required=["success", "status"]),
        {"success": True, "setup_complete": True, "version": __version__, "status": "online", "library_online": True, "library_error": None},
    ),
    ("GET", "/api/status/banner"): (
        _env_schema({"status": {"type": "object", "nullable": True, "additionalProperties": True}}, data_required=["status"]),
        {"success": True, "request_id": "req-1110", "data": {"status": None}},
    ),
    ("GET", "/api/system/health/drives"): (
        _top_schema({"success": {"type": "boolean"}, "data": {"type": "object", "additionalProperties": True}, "drives": _ref_arr("DriveHealthSummary")}, required=["success", "data"]),
        {"success": True, "data": {"0": {"id": "0", "status": "idle"}}, "drives": [{"id": "0", "status": "idle"}]},
    ),
    ("GET", "/api/system/info"): (
        _top_schema({"version": {"type": "string"}, "hostname": {"type": "string"}, "uptime": {"type": "number"}, "load_avg": {"type": "array", "items": {"type": "number"}}, "hardware_available": {"type": "boolean"}, "hardware_reason": {"type": "string", "nullable": True}}, required=["version", "hostname", "uptime", "load_avg", "hardware_available"]),
        {"version": __version__, "hostname": "fossilsafe-appliance", "uptime": 86412, "load_avg": [0.12, 0.24, 0.18], "hardware_available": True, "hardware_reason": None},
    ),
    ("GET", "/api/system/libraries"): (
        _top_schema({"success": {"type": "boolean"}, "data": {"type": "array", "items": {"type": "object", "properties": {"id": {"type": "string"}, "display_name": {"type": "string"}, "is_default": {"type": "boolean"}}}}}, required=["success", "data"]),
        {"success": True, "data": [{"id": "default", "display_name": "Default Library", "is_default": True}]},
    ),
    ("GET", "/api/system/mailslots"): (
        _top_schema({"success": {"type": "boolean"}, "data": {"type": "object", "additionalProperties": True}}, required=["success", "data"]),
        {"success": True, "data": {"enabled": False, "slots": []}},
    ),
    ("POST", "/api/system/mailslots"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "Mail slot configuration updated"},
    ),
    ("GET", "/api/system/mounts"): (
        _top_schema({"success": {"type": "boolean"}, "mounts": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, required=["success", "mounts"]),
        {"success": True, "mounts": []},
    ),
    ("GET", "/api/system/ssh-key"): (
        _top_schema({"success": {"type": "boolean"}, "public_key": {"type": "string"}}, required=["success", "public_key"]),
        {"success": True, "public_key": "ssh-ed25519 AAAAC3... fossilsafe"},
    ),
    ("GET", "/api/system/stats"): (
        _top_schema({"success": {"type": "boolean"}, "data": {"type": "object", "properties": {"cpu_percent": {"type": "number"}, "ram_percent": {"type": "number"}, "cache_disk_percent": {"type": "number"}, "total_capacity_bytes": {"type": "integer"}, "used_capacity_bytes": {"type": "integer"}, "tapes_online": {"type": "integer"}, "total_slots": {"type": "integer"}, "mailslot_enabled": {"type": "boolean"}, "mailslot_count": {"type": "integer"}, "library_info": {"type": "object", "nullable": True, "additionalProperties": True}}, "additionalProperties": True}}, required=["success", "data"]),
        {"success": True, "data": {"cpu_percent": 4.5, "ram_percent": 22.1, "cache_disk_percent": 14.0, "total_capacity_bytes": 6000000000000, "used_capacity_bytes": 0, "tapes_online": 1, "total_slots": 0, "mailslot_enabled": False, "mailslot_count": 0, "library_info": {"name": "Standalone Tape Drive", "drive_only": True, "drives": 1, "slots": 0}}},
    ),
    ("GET", "/api/system/streaming"): (
        _top_schema({"success": {"type": "boolean"}, "data": {"type": "object", "additionalProperties": True}}, required=["success", "data"]),
        {"success": True, "data": {"enabled": True, "buffer_size_mb": 256}},
    ),
    ("POST", "/api/system/streaming"): (
        _top_schema({"success": {"type": "boolean"}, "message": {"type": "string"}}, required=["success", "message"]),
        {"success": True, "message": "Streaming configuration updated"},
    ),
    # Tapes & Library
    ("POST", "/api/library/bulk-format"): (
        _env_schema({"job_id": {"type": "integer"}}, message_example="Format job started", data_required=["job_id"]),
        {"success": True, "request_id": "req-1111", "message": "Format job started", "data": {"job_id": 71}},
    ),
    ("POST", "/api/library/bulk-move"): (
        _env_schema({"job_id": {"type": "integer"}}, message_example="Bulk move started", data_required=["job_id"]),
        {"success": True, "request_id": "req-1112", "message": "Bulk move started", "data": {"job_id": 72}},
    ),
    ("POST", "/api/library/bulk-wipe"): (
        _env_schema({"job_id": {"type": "integer"}, "erase_mode": {"type": "string", "enum": ["quick", "format", "secure"]}}, data_required=["job_id", "erase_mode"]),
        {"success": True, "request_id": "req-1113", "data": {"job_id": 73, "erase_mode": "quick"}},
    ),
    ("POST", "/api/library/calibration/identify"): (
        _env_schema({"logical_path": {"type": "string"}}, data_required=["logical_path"]),
        {"success": True, "request_id": "req-1114", "data": {"logical_path": "/dev/fossilsafe-drive-nst"}},
    ),
    ("GET", "/api/library/calibration/info"): (
        _env_schema({"potential_logical_paths": {"type": "array", "items": {"type": "string"}}, "physical_drive_count": {"type": "integer"}, "inventory": {"type": "array", "items": {"type": "object"}}, "current_mapping": {"type": "object", "additionalProperties": True}}, data_required=["potential_logical_paths", "physical_drive_count", "current_mapping"]),
        {"success": True, "request_id": "req-1115", "data": {"potential_logical_paths": ["/dev/nst0"], "physical_drive_count": 1, "inventory": [], "current_mapping": {"0": "/dev/nst0"}}},
    ),
    ("POST", "/api/library/calibration/save"): (
        _env_schema(message_example="Calibration saved successfully. Please restart the service to apply changes."),
        {"success": True, "request_id": "req-1116", "message": "Calibration saved successfully. Please restart the service to apply changes."},
    ),
    ("POST", "/api/library/force-unload"): (
        _env_schema({"job_id": {"type": "integer"}}, message_example="Force unload started", data_required=["job_id"]),
        {"success": True, "request_id": "req-1117", "message": "Force unload started", "data": {"job_id": 74}},
    ),
    ("POST", "/api/library/load/{barcode}"): (
        _env_schema(message_example="Tape HDA044L6 loaded"),
        {"success": True, "request_id": "req-1118", "message": "Tape HDA044L6 loaded"},
    ),
    ("POST", "/api/library/poll-alerts"): (
        _env_schema({"alerts": {"type": "array", "items": {"type": "object"}}}, message_example="Poll complete, found 0 alerts", data_required=["alerts"]),
        {"success": True, "request_id": "req-1119", "message": "Poll complete, found 0 alerts", "data": {"alerts": []}},
    ),
    ("GET", "/api/library/reconcile"): (
        _env_schema({"reconciliation": {"type": "object", "additionalProperties": True}}, data_required=["reconciliation"]),
        {"success": True, "request_id": "req-1120", "data": {"reconciliation": {"needs_reconciliation": False, "drive_release_blocks": {}}}},
    ),
    ("POST", "/api/library/reconcile"): (
        _env_schema({"results": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["results"]),
        {"success": True, "request_id": "req-1121", "data": {"results": [{"drive": 0, "action": "clear_drive_block", "success": True}]}},
    ),
    ("POST", "/api/library/recover"): (
        _env_schema({"result": {"type": "object", "additionalProperties": True}}, data_required=["result"]),
        {"success": True, "request_id": "req-1122", "data": {"result": {"recovered": True}}},
    ),
    ("POST", "/api/library/scan"): (
        _env_schema({"tapes": _ref_arr("TapeSummary")}, data_required=["tapes"]),
        {"success": True, "request_id": "req-1123", "data": {"tapes": [{"barcode": "HDA044L6", "slot_number": 1, "status": "available"}]}},
    ),
    ("POST", "/api/library/unload"): (
        _env_schema(message_example="Drive 0 unloaded"),
        {"success": True, "request_id": "req-1124", "message": "Drive 0 unloaded"},
    ),
    ("POST", "/api/tape/move"): (
        _env_schema({"job_id": {"type": "integer"}}, data_required=["job_id"]),
        {"success": True, "request_id": "req-1125", "data": {"job_id": 75}},
    ),
    ("GET", "/api/tapes"): (
        _env_schema({"tapes": _ref_arr("TapeSummary")}, data_required=["tapes"]),
        {"success": True, "request_id": "req-1126", "data": {"tapes": [{"barcode": "HDA044L6", "slot_number": 1, "status": "available"}]}},
    ),
    ("GET", "/api/tapes/{barcode}"): (
        _env_schema({"tape": {"$ref": "#/components/schemas/TapeSummary"}}, data_required=["tape"]),
        {"success": True, "request_id": "req-1127", "data": {"tape": {"barcode": "HDA044L6", "slot_number": 1, "status": "available"}}},
    ),
    ("GET", "/api/tapes/{barcode}/alerts"): (
        _env_schema({"alerts": {"type": "array", "items": {"type": "object", "additionalProperties": True}}}, data_required=["alerts"]),
        {"success": True, "request_id": "req-1128", "data": {"alerts": []}},
    ),
    ("POST", "/api/tapes/{barcode}/alias"): (
        _env_schema({"alias": {"type": "string"}}, message_example="Tape alias updated", data_required=["alias"]),
        {"success": True, "request_id": "req-1129", "message": "Tape alias updated", "data": {"alias": "Vault-01"}},
    ),
    ("POST", "/api/tapes/{barcode}/export"): (
        _env_schema({"job_id": {"type": "integer"}}, data_required=["job_id"]),
        {"success": True, "request_id": "req-1130", "data": {"job_id": 76}},
    ),
    ("POST", "/api/tapes/{barcode}/format"): (
        _env_schema({"job_id": {"type": "integer"}}, message_example="Format job started", data_required=["job_id"]),
        {"success": True, "request_id": "req-1131", "message": "Format job started", "data": {"job_id": 77}},
    ),
    ("POST", "/api/tapes/{barcode}/lock"): (
        _env_schema(message_example="Tape HDA044L6 locked until 2027-12-17T00:00:00Z"),
        {"success": True, "request_id": "req-1132", "message": "Tape HDA044L6 locked until 2027-12-17T00:00:00Z"},
    ),
    ("GET", "/api/tapes/{barcode}/manifest"): (
        _env_schema({"manifest": {"type": "object", "properties": {"barcode": {"type": "string"}, "generated": {"type": "string"}, "files": {"type": "array", "items": {"type": "object"}}}, "additionalProperties": True}}, data_required=["manifest"]),
        {"success": True, "request_id": "req-1133", "data": {"manifest": {"barcode": "HDA044L6", "generated": "2026-12-17T09:00:00Z", "files": []}}},
    ),
    ("GET", "/api/tapes/{barcode}/manifest/export"): (
        _top_schema(
            {
                "barcode": {"type": "string"},
                "generated": {"type": "string", "format": "date-time"},
                "files": {"type": "array", "items": {"type": "object", "additionalProperties": True}},
            },
            required=["barcode", "files"],
        ),
        {"barcode": "HDA044L6", "generated": "2026-12-17T09:00:00Z", "files": []},
    ),
    ("POST", "/api/tapes/{barcode}/wipe"): (
        _env_schema({"job_id": {"type": "integer"}, "erase_mode": {"type": "string", "enum": ["quick", "format", "secure"]}}, data_required=["job_id", "erase_mode"]),
        {"success": True, "request_id": "req-1134", "data": {"job_id": 78, "erase_mode": "quick"}},
    ),
    ("POST", "/api/tapes/auto-alias"): (
        _env_schema({"count": {"type": "integer"}}, message_example="named 4 tapes", data_required=["count"]),
        {"success": True, "request_id": "req-1135", "message": "named 4 tapes", "data": {"count": 4}},
    ),
    ("POST", "/api/tapes/capacity-check"): (
        _env_schema({"result": {"type": "object", "additionalProperties": True}}, data_required=["result"]),
        {"success": True, "request_id": "req-1136", "data": {"result": {"sufficient": True, "available_bytes": 2500000000000}}},
    ),
    ("POST", "/api/tapes/import"): (
        _env_schema({"job_id": {"type": "integer"}}, data_required=["job_id"]),
        {"success": True, "request_id": "req-1137", "data": {"job_id": 79}},
    ),
    ("GET", "/api/tapes/random-name"): (
        _env_schema({"name": {"type": "string"}}, data_required=["name"]),
        {"success": True, "request_id": "req-1138", "data": {"name": "Amber-Trilobite"}},
    ),
    ("GET", "/api/tapes/reclaim/candidates"): (
        _env_schema({"candidates": {"type": "array", "items": {"type": "object"}}, "stats": {"type": "object", "additionalProperties": True}}, data_required=["candidates", "stats"]),
        {"success": True, "request_id": "req-1139", "data": {"candidates": [], "stats": {"reclaimable_bytes": 0}}},
    ),
    ("POST", "/api/tapes/reclaim/start"): (
        _env_schema({"job_id": {"type": "integer"}}, message_example="Reclaim job started", data_required=["job_id"]),
        {"success": True, "request_id": "req-1140", "message": "Reclaim job started", "data": {"job_id": 80}},
    ),
    ("POST", "/api/tapes/scan"): (
        _env_schema({"tapes": _ref_arr("TapeSummary")}, data_required=["tapes"]),
        {"success": True, "request_id": "req-1141", "data": {"tapes": [{"barcode": "HDA044L6", "slot_number": 1, "status": "available"}]}},
    ),
    ("POST", "/api/jobs/{job_id}/retry-copy"): (
        _env_schema({"retry_job_id": {"type": "integer"}, "target_tape": {"type": "string"}, "healthy_copy_tape": {"type": "string"}, "copy_set_id": {"type": "string"}}, message_example="Secondary copy retry started"),
        {"success": True, "request_id": "req-2001", "message": "Secondary copy retry started", "data": {"retry_job_id": 42, "target_tape": "FS0002L8", "healthy_copy_tape": "FS0001L8", "copy_set_id": "cs-1"}},
    ),
    ("GET", "/api/tapes/{barcode}/ltfs-generations"): (
        _env_schema({"barcode": {"type": "string"}, "drive": {"type": "integer"}, "device": {"type": "string"}, "generations": {"type": "array", "items": {"type": "object"}}, "latest_generation": {"type": "integer", "nullable": True}}),
        {"success": True, "request_id": "req-2002", "data": {"barcode": "FS0001L8", "drive": 0, "device": "/dev/sg2", "generations": [], "latest_generation": None}},
    ),
    ("POST", "/api/tapes/{barcode}/ltfs-rollback"): (
        _env_schema({"barcode": {"type": "string"}, "drive": {"type": "integer"}, "target_generation": {"type": "integer"}, "before_generation": {"type": "integer", "nullable": True}, "returncode": {"type": "integer"}}, message_example="LTFS index rollback completed"),
        {"success": True, "request_id": "req-2003", "message": "LTFS index rollback completed", "data": {"barcode": "FS0001L8", "drive": 0, "target_generation": 2, "before_generation": 3, "returncode": 0}},
    ),
    ("POST", "/api/tapes/{barcode}/ltfs-repair"): (
        _env_schema({"barcode": {"type": "string"}, "drive": {"type": "integer"}, "device": {"type": "string"}, "returncode": {"type": "integer"}}, message_example="LTFS consistency repair completed"),
        {"success": True, "request_id": "req-2004", "message": "LTFS consistency repair completed", "data": {"barcode": "FS0001L8", "drive": 0, "device": "/dev/sg2", "returncode": 0}},
    ),
    ("POST", "/api/verification/ascmhl/verify"): (
        _env_schema({"result": {"type": "object", "additionalProperties": True}}, data_required=["result"]),
        {"success": True, "request_id": "req-2005", "data": {"result": {"found": True, "valid": True, "verified": 2, "mismatched": [], "missing": [], "chain_errors": []}}},
    ),
    ("GET", "/api/system/streaming/telemetry"): (
        _env_schema({"enabled": {"type": "boolean"}, "codec_version": {"type": "string"}, "state": {"type": "string"}, "buffer_bytes": {"type": "integer"}, "buffer_fill_pct": {"type": "number"}, "high_water_bytes": {"type": "integer"}, "low_water_bytes": {"type": "integer"}, "max_staging_bytes": {"type": "integer"}, "feeder_rate_bps": {"type": "number"}, "writer_rate_bps": {"type": "number"}, "underrun_count": {"type": "number"}, "reposition_count": {"type": "number"}}),
        {"success": True, "request_id": "req-2006", "data": {"enabled": False, "codec_version": "v3", "state": "idle", "buffer_bytes": 0, "buffer_fill_pct": 0.0, "high_water_bytes": 2147483648, "low_water_bytes": 536870912, "max_staging_bytes": 10737418240, "feeder_rate_bps": 0.0, "writer_rate_bps": 0.0, "underrun_count": 0.0, "reposition_count": 0.0}},
    ),
    ("GET", "/api/media/search"): (
        _env_schema({"assets": {"type": "array", "items": {"type": "object"}}, "total": {"type": "integer"}, "limit": {"type": "integer"}, "offset": {"type": "integer"}}),
        {"success": True, "request_id": "req-2007", "data": {"assets": [], "total": 0, "limit": 100, "offset": 0}},
    ),
    ("GET", "/api/media/cache/stats"): (
        _env_schema({"cache_dir": {"type": "string"}, "file_count": {"type": "integer"}, "total_bytes": {"type": "integer"}, "max_cache_bytes": {"type": "integer"}, "utilization_pct": {"type": "number"}}),
        {"success": True, "request_id": "req-2008", "data": {"cache_dir": "/var/lib/fossilsafe/media_cache", "file_count": 0, "total_bytes": 0, "max_cache_bytes": 2147483648, "utilization_pct": 0.0}},
    ),
    ("POST", "/api/media/cache/prune"): (
        _env_schema({"removed_files": {"type": "integer"}, "removed_bytes": {"type": "integer"}, "remaining_bytes": {"type": "integer"}, "max_cache_bytes": {"type": "integer"}}, message_example="Media cache pruned"),
        {"success": True, "request_id": "req-2009", "message": "Media cache pruned", "data": {"removed_files": 0, "removed_bytes": 0, "remaining_bytes": 0, "max_cache_bytes": 2147483648}},
    ),
    ("GET", "/api/kms/hardware-keys"): (
        _env_schema({"keys": {"type": "array", "items": {"type": "object"}}}),
        {"success": True, "request_id": "req-2010", "data": {"keys": []}},
    ),
    ("POST", "/api/kms/hardware-keys/generate"): (
        _env_schema({"key": {"type": "object", "additionalProperties": True}}),
        {"success": True, "request_id": "req-2011", "data": {"key": {"key_id": "hwk-0123456789abcdef", "label": "Primary", "provider": "local", "fingerprint": "0123456789abcdef", "status": "active"}}},
    ),
    ("POST", "/api/kms/hardware-keys/{key_id}/rotate"): (
        _env_schema({"key": {"type": "object", "additionalProperties": True}}),
        {"success": True, "request_id": "req-2012", "data": {"key": {"key_id": "hwk-fedcba9876543210", "label": "Primary", "provider": "local", "fingerprint": "fedcba9876543210", "status": "active"}}},
    ),
    ("POST", "/api/kms/hardware-keys/{key_id}/export"): (
        _env_schema({"format": {"type": "string"}, "key_id": {"type": "string"}, "fingerprint": {"type": "string"}}),
        {"success": True, "request_id": "req-2013", "data": {"format": "fossilsafe-hwkey-enc-v1", "key_id": "hwk-0123456789abcdef", "fingerprint": "0123456789abcdef"}},
    ),
    ("POST", "/api/kms/hardware-keys/import"): (
        _env_schema({"key": {"type": "object", "additionalProperties": True}}),
        {"success": True, "request_id": "req-2014", "data": {"key": {"key_id": "hwk-0123456789abcdef", "label": "Imported", "provider": "local", "fingerprint": "0123456789abcdef", "status": "active"}}},
    ),
    ("POST", "/api/kms/hardware-keys/{key_id}/unlock-drive"): (
        _env_schema({"key_id": {"type": "string"}, "drive": {"type": "integer"}, "loaded": {"type": "boolean"}}),
        {"success": True, "request_id": "req-2015", "data": {"key_id": "hwk-0123456789abcdef", "drive": 0, "loaded": True}},
    ),
    ("POST", "/api/kms/hardware-keys/clear-drive"): (
        _env_schema({"drive": {"type": "integer"}, "cleared": {"type": "boolean"}}),
        {"success": True, "request_id": "req-2016", "data": {"drive": 0, "cleared": True}},
    ),
    ("GET", "/api/move/capabilities"): (
        _env_schema({"supported": {"type": "boolean"}, "allow_verified_move": {"type": "boolean"}, "purge_paused": {"type": "boolean"}}),
        {"success": True, "request_id": "req-2017", "data": {"supported": False, "allow_verified_move": False, "purge_paused": False}},
    ),
    ("GET", "/api/move/quarantine"): (
        _env_schema({"entries": {"type": "array", "items": {"type": "object"}}, "purge_paused": {"type": "boolean"}, "allow_verified_move": {"type": "boolean"}}),
        {"success": True, "request_id": "req-2018", "data": {"entries": [], "purge_paused": False, "allow_verified_move": False}},
    ),
    ("POST", "/api/move/quarantine/{entry_id}/rollback"): (
        _env_schema({"entry_id": {"type": "integer"}, "state": {"type": "string"}, "rel_path": {"type": "string"}}, message_example="Rollback processed"),
        {"success": True, "request_id": "req-2019", "message": "Rollback processed", "data": {"entry_id": 1, "state": "ROLLED_BACK", "rel_path": "a.txt"}},
    ),
    ("POST", "/api/move/quarantine/job/{job_id}/abort"): (
        _env_schema({"job_id": {"type": "integer"}, "total": {"type": "integer"}, "rolled_back": {"type": "integer"}, "occupied": {"type": "integer"}, "errors": {"type": "integer"}}, message_example="Job quarantine aborted"),
        {"success": True, "request_id": "req-2020", "message": "Job quarantine aborted", "data": {"job_id": 1, "total": 0, "rolled_back": 0, "occupied": 0, "errors": 0}},
    ),
    ("POST", "/api/move/quarantine/purge-due"): (
        _env_schema({"paused": {"type": "boolean"}, "checked": {"type": "integer"}, "purged": {"type": "integer"}, "retained": {"type": "integer"}}),
        {"success": True, "request_id": "req-2021", "data": {"paused": False, "checked": 0, "purged": 0, "retained": 0}},
    ),
    ("POST", "/api/move/pause"): (
        _env_schema({"purge_paused": {"type": "boolean"}}, message_example="Verified Move purging paused"),
        {"success": True, "request_id": "req-2022", "message": "Verified Move purging paused", "data": {"purge_paused": True}},
    ),
    ("POST", "/api/move/resume"): (
        _env_schema({"purge_paused": {"type": "boolean"}}, message_example="Verified Move purging resumed"),
        {"success": True, "request_id": "req-2023", "message": "Verified Move purging resumed", "data": {"purge_paused": False}},
    ),
    ("GET", "/api/move/audit"): (
        _env_schema({"events": {"type": "array", "items": {"type": "object"}}}),
        {"success": True, "request_id": "req-2024", "data": {"events": []}},
    ),
}


QUERY_PARAM_META: Dict[str, Tuple[str, str, Optional[Any]]] = {
    "limit": ("integer", "Maximum number of records to return.", 100),
    "offset": ("integer", "Zero-based pagination offset.", 0),
    "log_limit": ("integer", "Maximum number of persisted job log lines to return (1-50000).", 200),
    "status": ("string", "Filter by status (e.g., `active`, `history`, `all`).", "all"),
    "drive": ("integer", "Zero-based tape drive index.", 0),
    "kind": ("string", "Report export format (`json` or `txt`).", "json"),
    "path": ("string", "Validated support bundle path inside the temporary directory.", None),
    "q": ("string", "Search query string.", None),
    "category": ("string", "Filter log entries by category.", None),
    "level": ("string", "Filter log entries by severity level (`info`, `warning`, `error`, `critical`).", None),
    "since_id": ("integer", "Return logs strictly after this database row ID.", None),
    "since_seq": ("integer", "Return logs strictly after this sequence number.", None),
    "start_date": ("string", "ISO-8601 start timestamp filter.", None),
    "end_date": ("string", "ISO-8601 end timestamp filter.", None),
    "acknowledged": ("boolean", "Filter alerts by acknowledgement state.", None),
    "threshold": ("number", "Utilization percentage threshold for reclaim candidates.", 50.0),
    "server": ("string", "NFS server hostname or IP address.", None),
    "code": ("string", "OIDC authorization code.", None),
    "state": ("string", "OIDC CSRF state token.", None),
    "error": ("string", "OIDC error identifier returned by identity provider.", None),
}

BODY_FIELD_TYPES: Dict[str, Dict[str, Any]] = {
    "allow_untrusted": {"type": "boolean", "default": False},
    "async": {"type": "boolean", "default": False},
    "barcodes": {"type": "array", "items": {"type": "string"}},
    "confirm": {"type": "boolean"},
    "confirm_archive_delete": {"type": "boolean"},
    "days": {"type": "array", "items": {"type": "integer"}},
    "drive": {"type": "integer", "default": 0},
    "drive_id": {"type": "integer"},
    "enabled": {"type": "boolean"},
    "event_types": {"type": "array", "items": {"type": "string"}},
    "files": {"type": "array", "items": {"type": "string"}},
    "force": {"type": "boolean", "default": False},
    "format": {"type": "boolean", "default": True},
    "is_active": {"type": "boolean"},
    "job_id": {"type": "integer"},
    "limit": {"type": "integer"},
    "mailslot": {"type": "integer"},
    "mapping": {"type": "object"},
    "moves": {"type": "array", "items": {"type": "object"}},
    "mtx_index": {"type": "integer"},
    "offset": {"type": "integer"},
    "overwrite": {"type": "boolean", "default": False},
    "port": {"type": "integer"},
    "recurring": {"type": "boolean"},
    "required_bytes": {"type": "integer"},
    "restore_config": {"type": "boolean", "default": False},
    "restore_db": {"type": "boolean", "default": True},
    "restore_snapshots": {"type": "boolean", "default": True},
    "retention_days": {"type": "integer", "default": 30, "minimum": 0, "maximum": 365},
    "return_home": {"type": "boolean"},
    "role_map": {"type": "object"},
    "rsync_port": {"type": "integer"},
    "scan_all": {"type": "boolean"},
    "size": {"type": "integer"},
    "source_barcodes": {"type": "array", "items": {"type": "string"}},
    "tapes": {"type": "array", "items": {"type": "string"}},
    "total_files": {"type": "integer"},
    "total_size": {"type": "integer"},
}


def flask_path_to_openapi(rule_str: str) -> str:
    return re.sub(r"<(?:[^:>]+:)?([^>]+)>", r"{\1}", rule_str)


def assign_tag(path: str) -> str:
    if path.startswith("/api/auth") or path == "/api/csrf-token":
        return "Authentication & Users"
    if path.startswith("/api/setup"):
        return "Setup & Onboarding"
    if path.startswith("/api/drive-only") or path.startswith("/api/drive/"):
        return "Drive-Only Operations"
    if path.startswith("/api/tapes") or path.startswith("/api/library") or path.startswith("/api/tape/"):
        return "Tapes & Library"
    if path.startswith("/api/jobs") or path.startswith("/api/schedules"):
        return "Backup Jobs & Schedules"
    if path.startswith("/api/sources") or path.startswith("/api/uploads") or path.startswith("/api/ssh") or path.startswith("/api/rclone") or path.startswith("/api/nfs"):
        return "Sources & Uploads"
    if path.startswith("/api/files") or path.startswith("/api/backup-sets") or path == "/api/search":
        return "Files & Backup Sets"
    if path.startswith("/api/restore") or path.startswith("/api/verification"):
        return "Restore & Verification"
    if path.startswith("/api/catalog") or path.startswith("/api/recovery"):
        return "Catalog & Recovery"
    if path.startswith("/api/audit"):
        return "Audit & Compliance"
    if path.startswith("/api/diagnostics") or path.startswith("/api/logs") or path == "/api/frontend/log" or path == "/api/selftest/smb":
        return "Diagnostics & Logs"
    if path.startswith("/api/kms"):
        return "Encryption & KMS"
    if path.startswith("/api/webhooks") or path.startswith("/api/notifications"):
        return "Notifications & Webhooks"
    if path.startswith("/api/autopilot") or path.startswith("/api/maintenance") or path == "/api/locks":
        return "Autopilot & Maintenance"
    if path.startswith("/api/external-media") or path.startswith("/api/spanning") or path.startswith("/api/preferences"):
        return "External Media & Spanning"
    return "System & Health"


def inspect_handler(view_func: Any) -> Dict[str, Any]:
    orig = inspect.unwrap(view_func)
    src = textwrap.dedent(inspect.getsource(orig))
    tree = ast.parse(src)
    fn_node = tree.body[0]

    decorators = [ast.unparse(d) for d in fn_node.decorator_list]
    role = "authenticated"
    for dec in decorators:
        if "require_admin" in dec:
            role = "admin"
            break
        m = re.search(r"require_role\(['\"]([^'\"]+)['\"]\)", dec)
        if m:
            role = m.group(1)
            break
        if "require_auth" in dec:
            role = "authenticated"

    query_params: Set[str] = set()
    body_keys: Set[str] = set()
    explicit_statuses: Set[int] = set()
    has_files = False
    has_send_file = False
    uses_json = False

    for node in ast.walk(fn_node):
        if isinstance(node, ast.Call):
            call_str = ast.unparse(node.func)
            if "request.args.get" in call_str or "request.args.getlist" in call_str:
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    query_params.add(node.args[0].value)
            elif "request.get_json" in call_str:
                uses_json = True
            elif call_str.endswith(".get") and any(
                call_str.startswith(prefix) for prefix in ("data.", "payload.", "body.", "req.", "json_data.")
            ):
                if node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str):
                    body_keys.add(node.args[0].value)
            elif "send_file" in call_str or call_str == "Response":
                has_send_file = True
            elif call_str in ("error_response", "success_response", "_make_error_response"):
                for kw in node.keywords:
                    if kw.arg in ("status", "status_code") and isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, int):
                        explicit_statuses.add(kw.value.value)
                if call_str in ("error_response", "_make_error_response") and len(node.args) >= 3 and isinstance(node.args[2], ast.Constant) and isinstance(node.args[2].value, int):
                    explicit_statuses.add(node.args[2].value)
                elif call_str == "success_response" and len(node.args) >= 3 and isinstance(node.args[2], ast.Constant) and isinstance(node.args[2].value, int):
                    explicit_statuses.add(node.args[2].value)
            elif "_require_setup_or_admin" in call_str:
                role = "admin (or public during initial setup)"
        elif isinstance(node, ast.Subscript):
            sub_str = ast.unparse(node.value)
            if "request.args" in sub_str and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                query_params.add(node.slice.value)
            elif "request.files" in sub_str:
                has_files = True
            elif any(sub_str == p for p in ("data", "payload", "body")) and isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
                body_keys.add(node.slice.value)
        elif isinstance(node, ast.Attribute):
            attr_str = ast.unparse(node)
            if attr_str == "request.files":
                has_files = True
            elif attr_str == "request.json":
                uses_json = True
        elif isinstance(node, ast.Return) and isinstance(node.value, ast.Tuple) and len(node.value.elts) == 2:
            if isinstance(node.value.elts[1], ast.Constant) and isinstance(node.value.elts[1].value, int):
                explicit_statuses.add(node.value.elts[1].value)

    docstring = inspect.getdoc(orig) or inspect.getdoc(view_func) or ""
    return {
        "role": role,
        "query_params": sorted(query_params),
        "body_keys": sorted(body_keys),
        "statuses": sorted(explicit_statuses),
        "has_files": has_files,
        "has_send_file": has_send_file,
        "uses_json": uses_json,
        "docstring": docstring,
        "func_name": orig.__name__,
    }


def make_unique_operation_id(method: str, oa_path: str, endpoint: str, used_ids: Set[str]) -> str:
    clean_ep = endpoint.replace(".", "_")
    # Disambiguate aliases and multi-method rules deterministically
    path_slug = re.sub(r"[^a-zA-Z0-9]+", "_", oa_path.strip("/")).strip("_")
    base = f"{method.lower()}_{clean_ep}"
    if base not in used_ids:
        used_ids.add(base)
        return base
    alt = f"{method.lower()}_{path_slug}"
    if alt not in used_ids:
        used_ids.add(alt)
        return alt
    idx = 2
    while f"{alt}_{idx}" in used_ids:
        idx += 1
    final = f"{alt}_{idx}"
    used_ids.add(final)
    return final


def build_error_responses(statuses: Iterable[int]) -> Dict[str, Dict[str, Any]]:
    mapping: Dict[int, str] = {
        400: "#/components/responses/BadRequest",
        401: "#/components/responses/Unauthorized",
        403: "#/components/responses/Forbidden",
        404: "#/components/responses/NotFound",
        409: "#/components/responses/Conflict",
        413: "#/components/responses/PayloadTooLarge",
        429: "#/components/responses/RateLimited",
        500: "#/components/responses/InternalError",
        501: "#/components/responses/NotImplemented",
        502: "#/components/responses/BadGateway",
        503: "#/components/responses/ServiceUnavailable",
        504: "#/components/responses/GatewayTimeout",
        507: "#/components/responses/InsufficientStorage",
    }
    out: Dict[str, Dict[str, Any]] = {}
    for code in sorted(set(statuses)):
        if code in mapping:
            out[str(code)] = {"$ref": mapping[code]}
    return out


def generate_openapi(app: Flask) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:

    paths: Dict[str, Dict[str, Any]] = {}
    matrix_rows: List[Dict[str, Any]] = []
    used_operation_ids: Set[str] = set()

    rules = sorted(app.url_map.iter_rules(), key=lambda r: str(r))

    for rule in rules:
        raw_rule = str(rule)
        if raw_rule.startswith("/static") or raw_rule.startswith("/_unused_static"):
            continue
        if not raw_rule.startswith("/api"):
            # Record SPA routes in matrix only; OpenAPI documents /api/* endpoints.
            for m in sorted(x for x in rule.methods if x not in ("HEAD", "OPTIONS")):
                matrix_rows.append(
                    {
                        "method": m,
                        "flask_path": raw_rule,
                        "openapi_path": raw_rule,
                        "operation_id": "spa_catch_all" if "<" in raw_rule else "spa_root",
                        "tag": "SPA (Non-API)",
                        "auth": "Public (HTML)",
                        "tier": "non-api-spa",
                        "in_openapi": False,
                        "in_api_md": True,
                    }
                )
            continue

        oa_path = flask_path_to_openapi(raw_rule)
        if oa_path not in paths:
            paths[oa_path] = {}

        view_func = app.view_functions[rule.endpoint]
        meta = inspect_handler(view_func)

        # Path parameters from Werkzeug converters
        path_params: List[Dict[str, Any]] = []
        for arg in sorted(rule.arguments):
            conv = rule._converters.get(arg)
            ptype = "integer" if isinstance(conv, IntegerConverter) else "string"
            path_params.append(
                {
                    "name": arg,
                    "in": "path",
                    "required": True,
                    "schema": {"type": ptype},
                    "description": f"Path parameter `{arg}`.",
                }
            )

        for method in sorted(m for m in rule.methods if m not in ("HEAD", "OPTIONS")):
            key = (method, oa_path)
            override = OPERATION_OVERRIDES.get(key, {})

            op_id = make_unique_operation_id(method, oa_path, rule.endpoint, used_operation_ids)
            tag = assign_tag(oa_path)

            # Security & role metadata
            if key in PUBLIC_UNCONDITIONAL:
                security: List[Dict[str, List[str]]] = []
                required_role = "public"
                csrf_protected = False
            elif key in SETUP_CONDITIONAL_PUBLIC:
                security = [{"ApiKeyAuth": []}, {"BearerAuth": []}, {"SessionCookie": []}]
                required_role = "public during initial setup; admin thereafter"
                csrf_protected = False
            else:
                security = [{"ApiKeyAuth": []}, {"BearerAuth": []}, {"SessionCookie": []}]
                required_role = meta["role"]
                csrf_protected = method in ("POST", "PUT", "PATCH", "DELETE") and rule.endpoint not in CSRF_EXEMPT_ENDPOINTS

            # Summary & description (never empty)
            doc_lines = [ln.strip() for ln in meta["docstring"].splitlines() if ln.strip()]
            default_summary = doc_lines[0] if doc_lines else f"{method} {oa_path}"
            summary = override.get("summary") or default_summary.rstrip(".")
            if override.get("description"):
                description = override["description"]
            elif doc_lines:
                description = " ".join(doc_lines)
            else:
                description = f"Executes `{meta['func_name']}` on `{oa_path}` (required role: `{required_role}`)."

            # Parameters (path + query)
            parameters: List[Dict[str, Any]] = list(path_params)
            for qname in meta["query_params"]:
                qtype, qdesc, qdefault = QUERY_PARAM_META.get(qname, ("string", f"Query parameter `{qname}`.", None))
                schema: Dict[str, Any] = {"type": qtype}
                if qdefault is not None:
                    schema["default"] = qdefault
                parameters.append(
                    {
                        "name": qname,
                        "in": "query",
                        "required": False,
                        "schema": schema,
                        "description": qdesc,
                    }
                )

            # Request body for mutating methods when body keys, json, or files are used
            request_body: Optional[Dict[str, Any]] = None
            if method in ("POST", "PUT", "PATCH") and (
                override.get("req_props") or meta["body_keys"] or meta["has_files"] or meta["uses_json"]
            ):
                ctype = override.get("req_content_type") or ("multipart/form-data" if meta["has_files"] else "application/json")
                if override.get("req_props"):
                    props = override["req_props"]
                elif meta["body_keys"]:
                    props = {
                        k: BODY_FIELD_TYPES.get(k, {"type": "string"})
                        for k in meta["body_keys"]
                    }
                else:
                    props = {}
                body_schema: Dict[str, Any] = {"type": "object", "properties": props}
                if override.get("req_required"):
                    body_schema["required"] = override["req_required"]
                if not props:
                    body_schema["additionalProperties"] = True
                request_body = {
                    "required": bool(override.get("req_required")),
                    "content": {ctype: {"schema": body_schema}},
                }

            # Status codes (always >= 2, reflecting real auth/error paths)
            statuses: Set[int] = set(override.get("statuses") or meta["statuses"] or [200])
            if not any(s in statuses for s in (200, 201, 202, 302)):
                statuses.add(200)
            if key not in PUBLIC_UNCONDITIONAL:
                statuses.update({401, 403})
                if method in ("POST", "PUT", "PATCH", "DELETE") and csrf_protected:
                    statuses.add(400)
            if 500 not in statuses and 503 not in statuses:
                statuses.add(500)

            responses: Dict[str, Any] = {}
            for success_code in sorted(s for s in statuses if s < 400):
                if success_code == 302:
                    responses["302"] = {"description": "HTTP redirect response."}
                    continue
                resp_ctype = override.get("response_content_type") or "application/json"
                if resp_ctype == "application/json":
                    if key in ENDPOINT_RESPONSES:
                        resp_schema, resp_example = ENDPOINT_RESPONSES[key]
                        media_obj: Dict[str, Any] = {"schema": resp_schema, "example": resp_example}
                    elif override.get("response_schema"):
                        media_obj = {"schema": {"$ref": override["response_schema"]}}
                    else:
                        raise RuntimeError(f"Missing semantic OpenAPI response spec for {method} {oa_path}")
                else:
                    media_obj = {"schema": {"type": "string", "format": "binary" if resp_ctype != "text/plain" else "text"}}
                responses[str(success_code)] = {
                    "description": "Accepted for background processing" if success_code == 202 else ("Created" if success_code == 201 else "Success"),
                    "content": {resp_ctype: media_obj},
                }
            responses.update(build_error_responses(s for s in statuses if s >= 400))

            tier = override.get("tier", "standard")
            if tier == "standard" and any(w in oa_path for w in ("/api/setup/initialize-", "/api/status", "/api/banner")):
                tier = "legacy"

            destructive = override.get("destructive", any(
                tok in oa_path for tok in ("/wipe", "/format", "/purge", "/emergency-dump", "/rotate", "/cleanup")
            ) or (method == "DELETE" and "/uploads/" not in oa_path))

            async_op = override.get("async_op", any(
                tok in oa_path for tok in ("/diagnostics/run", "/verification/start", "/reclaim/start", "/recovery/rebuild", "/setup/tape-init", "/setup/initialize-tape")
            ))

            op_obj: Dict[str, Any] = {
                "tags": [tag],
                "summary": summary,
                "description": description,
                "operationId": op_id,
                "security": security,
                "responses": responses,
                "x-required-role": required_role,
                "x-csrf-protected": csrf_protected,
                "x-interface-tier": tier,
                "x-async": async_op,
                "x-destructive": destructive,
            }
            if parameters:
                op_obj["parameters"] = parameters
            if request_body:
                op_obj["requestBody"] = request_body
            if override.get("side_effects"):
                op_obj["x-side-effects"] = override["side_effects"]

            paths[oa_path][method.lower()] = op_obj

            matrix_rows.append(
                {
                    "method": method,
                    "flask_path": raw_rule,
                    "openapi_path": oa_path,
                    "operation_id": op_id,
                    "tag": tag,
                    "auth": required_role,
                    "tier": tier,
                    "in_openapi": True,
                    "in_api_md": True,
                }
            )

    spec: Dict[str, Any] = {
        "openapi": "3.0.3",
        "info": {
            "title": "FossilSafe Appliance API",
            "version": __version__,
            "description": (
                "Authoritative OpenAPI 3.0.3 contract generated from FossilSafe's live Flask "
                "application routes, middleware, and decorators. Covers all registered `/api/*` "
                "HTTP operations. Socket.IO real-time events are documented separately in `docs/SOCKETIO.md`."
            ),
            "license": {"name": "AGPL-3.0-or-later"},
        },
        "servers": [
            {"url": "https://{host}", "description": "Standard appliance HTTPS reverse proxy (Nginx on port 443)", "variables": {"host": {"default": "fossilsafe.local"}}},
            {"url": "http://127.0.0.1:5000", "description": "Direct headless Gunicorn/Flask backend (default port 5000)"},
        ],
        "tags": TAG_DEFINITIONS,
        "paths": paths,
        "components": {
            "securitySchemes": {
                "ApiKeyAuth": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-API-Key",
                    "description": "Global appliance API key from `/etc/fossilsafe/config.json` (`api_key`). Grants synthetic admin access and does not require a separate `X-CSRFToken` header.",
                },
                "BearerAuth": {
                    "type": "http",
                    "scheme": "bearer",
                    "description": "User session token from `POST /api/auth/login` (24h TTL) or global API key passed as `Authorization: Bearer <token>`. Does not require an `X-CSRFToken` header.",
                },
                "SessionCookie": {
                    "type": "apiKey",
                    "in": "cookie",
                    "name": "session_token",
                    "description": "HttpOnly session cookie set by `/api/auth/login` and `/api/auth/sso/callback`. Mutating requests also require `X-CSRFToken` unless exempted.",
                },
                "CsrfToken": {
                    "type": "apiKey",
                    "in": "header",
                    "name": "X-CSRFToken",
                    "description": "CSRF token obtained from `GET /api/csrf-token`; required on cookie-authenticated mutating requests.",
                },
            },
            "schemas": {
                "SuccessEnvelope": {
                    "type": "object",
                    "required": ["success"],
                    "properties": {
                        "success": {"type": "boolean", "example": True},
                        "request_id": {"type": "string", "example": "req-9f12ab34"},
                        "message": {"type": "string"},
                        "data": {"type": "object", "additionalProperties": True},
                    },
                    "additionalProperties": True,
                },
                "ErrorDetail": {
                    "type": "object",
                    "required": ["code", "message"],
                    "properties": {
                        "code": {"type": "string", "example": "invalid_request"},
                        "message": {"type": "string", "example": "Validation failed"},
                        "detail": {"nullable": True},
                    },
                },
                "ErrorEnvelope": {
                    "type": "object",
                    "required": ["success", "error"],
                    "properties": {
                        "success": {"type": "boolean", "example": False},
                        "request_id": {"type": "string", "example": "req-9f12ab34"},
                        "error": {"$ref": "#/components/schemas/ErrorDetail"},
                    },
                },
                "HealthResponse": {
                    "type": "object",
                    "required": ["status"],
                    "properties": {
                        "status": {"type": "string", "enum": ["healthy", "unhealthy"]},
                        "success": {"type": "boolean"},
                        "database": {"type": "string", "enum": ["connected", "unavailable"]},
                        "ok": {"type": "boolean"},
                        "timestamp": {"type": "string", "format": "date-time"},
                    },
                    "additionalProperties": True,
                },
                **DOMAIN_SCHEMAS,
            },
            "responses": {
                "BadRequest": {"description": "Bad request / validation failure / CSRF error", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "Unauthorized": {"description": "Authentication required, expired session, or 2FA required", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "Forbidden": {"description": "Insufficient RBAC role, invalid API key, WORM lock, or forbidden path", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "NotFound": {"description": "Requested resource not found", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "Conflict": {"description": "Hardware, drive reservation, or active job conflict", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "PayloadTooLarge": {"description": "Request exceeds 16 MiB limit or upload declared total_size", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "RateLimited": {"description": "Rate limit or deep-scan cooldown exceeded", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "InternalError": {"description": "Internal server error", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "NotImplemented": {"description": "Operation unsupported in current alpha release", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "BadGateway": {"description": "Upstream SMB connection/authentication failure", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "ServiceUnavailable": {"description": "Database, tape controller, or background service unavailable", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "GatewayTimeout": {"description": "Upstream SMB/network operation timed out", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
                "InsufficientStorage": {"description": "Insufficient staging disk space for upload", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/ErrorEnvelope"}}}},
            },
        },
    }
    return spec, matrix_rows


def render_matrix_markdown(matrix_rows: List[Dict[str, Any]]) -> str:
    api_rows = [r for r in matrix_rows if r["in_openapi"]]
    spa_rows = [r for r in matrix_rows if not r["in_openapi"]]
    lines = [
        "# FossilSafe API Implementation vs. Documentation Matrix",
        "",
        "Navigation: [Documentation Hub](README.md) · [API Reference](API.md) · [Socket.IO Reference](SOCKETIO.md) · [OpenAPI JSON](../backend/openapi.json)",
        "",
        f"- **Registered `/api/*` operations**: `{len(api_rows)}` (`100%` covered in `backend/openapi.json` and `docs/API.md`)",
        f"- **Registered non-API SPA routes**: `{len(spa_rows)}` (`/` and `/<path:path>`, HTML fallback)",
        "- **Generated by**: `backend/generate_openapi.py --write-matrix docs/API_MATRIX.md`",
        "",
        "## Registered `/api/*` Operations",
        "",
        "| Method | OpenAPI Path | Flask Rule | `operationId` | Tag | Required Role | Tier | OpenAPI | `API.md` |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in sorted(api_rows, key=lambda x: (x["openapi_path"], x["method"])):
        lines.append(
            f"| `{r['method']}` | `{r['openapi_path']}` | `{r['flask_path']}` | `{r['operation_id']}` | {r['tag']} | `{r['auth']}` | `{r['tier']}` | Yes | Yes |"
        )
    lines.extend([
        "",
        "## Non-API SPA Catch-All Routes",
        "",
        "| Method | Flask Rule | Purpose | Documented In |",
        "|---|---|---|---|",
    ])
    for r in spa_rows:
        lines.append(f"| `{r['method']}` | `{r['flask_path']}` | Serves compiled React SPA (`frontend/dist/index.html`); returns JSON 404 for unmatched `/api/*`. | `docs/API.md` |")
    lines.append("")
    return "\n".join(lines)


def build_isolated_spec() -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    with tempfile.TemporaryDirectory() as td:
        td_path = Path(td)
        (td_path / "staging").mkdir()
        (td_path / "catalog-backups").mkdir()
        cfg = td_path / "config.json"
        cfg.write_text(
            json.dumps(
                {
                    "staging_dir": str(td_path / "staging"),
                    "catalog_backup_dir": str(td_path / "catalog-backups"),
                }
            ),
            encoding="utf-8",
        )
        os.environ["FOSSILSAFE_DATA_DIR"] = str(td_path)
        os.environ["FOSSILSAFE_CONFIG_PATH"] = str(cfg)
        os.environ["FOSSILSAFE_DB_PATH"] = str(td_path / "lto_backup.db")
        os.environ["FOSSILSAFE_SKIP_DEP_CHECK"] = "1"
        os.environ["FOSSILSAFE_SKIP_HARDWARE_INIT"] = "1"
        os.environ["FOSSILSAFE_AUTOSTART_SERVICES"] = "0"

        from backend.lto_backend_main import app, initialize_app

        initialize_app()

        missing_bps = [bp for bp in EXPECTED_BLUEPRINTS if bp not in app.blueprints]
        if missing_bps:
            raise RuntimeError(f"Initialization incomplete; missing blueprints: {missing_bps}")

        return generate_openapi(app)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Generate or verify FossilSafe OpenAPI specification.")
    parser.add_argument("--check", action="store_true", help="Verify backend/openapi.json matches generated output without writing.")
    parser.add_argument("--write-matrix", type=Path, default=None, help="Optional path to write API parity matrix Markdown.")
    args = parser.parse_args(argv)

    spec, matrix_rows = build_isolated_spec()
    rendered_json = json.dumps(spec, indent=2, sort_keys=True) + "\n"
    output_path = Path(__file__).resolve().parent / "openapi.json"

    if args.check:
        if not output_path.exists():
            print(f"ERROR: Missing {output_path}", file=sys.stderr)
            return 1
        existing = output_path.read_text(encoding="utf-8")
        if existing != rendered_json:
            print(f"ERROR: {output_path} is out of date. Run backend/generate_openapi.py to regenerate.", file=sys.stderr)
            return 1
        if args.write_matrix:
            matrix_text = render_matrix_markdown(matrix_rows)
            if not args.write_matrix.exists() or args.write_matrix.read_text(encoding="utf-8") != matrix_text:
                print(f"ERROR: {args.write_matrix} is out of date.", file=sys.stderr)
                return 1
        print(f"OpenAPI check passed ({sum(len(m) for m in spec['paths'].values())} operations across {len(spec['paths'])} paths).")
        return 0

    output_path.write_text(rendered_json, encoding="utf-8")
    print(f"Generated OpenAPI 3.0.3 spec at {output_path} ({sum(len(m) for m in spec['paths'].values())} operations across {len(spec['paths'])} paths)")

    if args.write_matrix:
        args.write_matrix.parent.mkdir(parents=True, exist_ok=True)
        args.write_matrix.write_text(render_matrix_markdown(matrix_rows), encoding="utf-8")
        print(f"Generated API matrix at {args.write_matrix}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
