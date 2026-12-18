<div align="center">
  <img src="assets/logo.svg" alt="FossilSafe Logo" height="150" />
  <br />
  <img src="assets/Dashboard.png" alt="FossilSafe Dashboard" width="800" />
  <br />
  <sub><a href="https://fossilsafe.io">more screenshots available here</a></sub>
</div>

# FossilSafe

> ⚠️ **Project Status: Alpha**
> FossilSafe is under active development. Core functionality works, but the project is still evolving and some features may be incomplete or change as development continues. USE AT YOUR OWN RISK.

FossilSafe is an open-source tool for managing LTO tape backups with a focus on simple, reliable archival workflows. It is designed for homelabs, studios, and small organizations that need a practical way to back up essential data securely to tape using LTFS and standard Linux storage tools.

[Key features](#key-features) · [All features](#all-features) · [Install](#easy-install) · [Developer setup](#developer-setup--release-creation) · [Documentation](#documentation)

## Easy Install

The documentation on this branch describes development builds. Check the [published release](https://github.com/NotARaptor/FOSSILSAFE/releases) and its bundled documentation for the features available in your installed version. Keep an independent backup and test a restore before relying on an alpha build.

This command requires a published appliance archive and its checksum. The bootstrap can select a prerelease. A Git branch alone is insufficient. Install the newest published release on Debian 12/13 or Ubuntu 24.04 LTS (`sudo`, no Node.js required):

```bash
(
  set -euo pipefail
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' EXIT
  curl -fsSL -o "${tmp_dir}/get-fossilsafe.sh" "https://raw.githubusercontent.com/NotARaptor/FOSSILSAFE/main/scripts/get-fossilsafe.sh"
  sudo bash "${tmp_dir}/get-fossilsafe.sh"
)
```

For a headless installation, append `--headless` to the final `sudo bash` command inside the block. For a download-only check, replace that command with `env FOSSILSAFE_DRY_RUN=1 bash "${tmp_dir}/get-fossilsafe.sh"`. Add `FOSSILSAFE_VERSION=1.0.1` after `env` to select that version if published. See the [bootstrap script](https://github.com/NotARaptor/FOSSILSAFE/blob/main/scripts/get-fossilsafe.sh) and [installation guide](docs/INSTALL.md) for upgrades.

After a standard installation, open the Web UI over HTTPS at `https://<host>`.

## Why FossilSafe Exists

FossilSafe was built to bring the reliability of tape storage formats like LTFS to users who do not require the overhead of legacy enterprise suites. It provides a single-host appliance experience—managing jobs, formatting media, streaming writes, and maintaining self-describing archives.

## Key Features

- **Back up to standard LTFS media.** Copy local, SMB or NFS files, or stage browser uploads. Run full or incremental jobs and span cartridges without splitting files.
- **Recover outside FossilSafe.** A compatible LTFS reader can copy plain files. New standard backups include a [recovery guide, CSV manifest and SHA-256 checksums](docs/RESTORE_AND_DR.md#independent-ltfs-recovery).
- **Rebuild a lost catalog.** Verify signed job records with a separately trusted public key, reconstruct backup sets and restore selected files across tapes.
- **Operate a library or a standalone drive.** Track cartridges, monitor drive health, schedule SMB backups and follow live progress in the web UI or terminal.

**Archive safety.** Automatic source deletion is disabled. Files are retained even when deletion is requested. Check the [archive policy](docs/BACKUP_AND_ARCHIVAL.md) before planning source cleanup.

## All Features

This inventory covers operator workflows and administration. The [API matrix](docs/API_MATRIX.md) lists individual operations and their access requirements. See [alpha limitations](docs/TROUBLESHOOTING.md) for deployment constraints.

### Appliance and hardware

| Feature | What you can do |
|---|---|
| [Installation and lifecycle](docs/INSTALL.md) | Install the web appliance or headless service, select a release, verify downloads, upgrade, roll back, run smoke tests and uninstall. Offline installs need local package sources. |
| [First run and preferences](docs/ADMINISTRATION.md) | Create the first administrator, discover hardware, configure the library and initialize selected tapes. Use the in-app operator manual, keyboard shortcuts and saved preferences. |
| [Dashboard](docs/SOCKETIO.md) | Follow the slot matrix, tape details, recent events, job progress, resource use, staging capacity and throughput. |
| [Drives and changers](docs/HARDWARE.md) | Discover devices, configure persistent device paths, calibrate logical drives against physical locations and use manual insertion and ejection in drive-only mode. A virtual library is available for testing. |
| [Inventory and movement](docs/SCANNING.md) | Run fast inventory or deep scans, inspect slots and mailslots, assign aliases, load, unload, move and import or export cartridges. Reconcile inventory and investigate blocked drive releases. Cleaning cartridges remain visible in inventory and are excluded from data jobs. |
| [Media management](docs/HARDWARE.md) | Inspect capacity and export manifests, format LTFS, apply retention locks, manage WORM media, review reclaim candidates and start consolidation. Bulk move, format and wipe actions require careful target selection. Formatting and wiping destroy data. |
| [Drive maintenance](docs/TROUBLESHOOTING.md) | Review TapeAlert and health indicators, identify cleaning media, initiate cleaning and investigate LTFS errors or drive dumps. |

### Backup and automation

| Feature | What you can do |
|---|---|
| [Sources and uploads](docs/BACKUP_AND_ARCHIVAL.md) | Save and browse sources, test connections where supported, discover NFS exports and stage chunked browser uploads. SSH, rsync and rclone probes do not enable SSH, rsync, S3 or B2 backup jobs. |
| [Job planning and controls](docs/API.md) | Estimate size, run a dry run and first-job preflight, queue work, inspect history, timelines and checkpoints, pause or cancel jobs and request recovery of eligible interrupted jobs. |
| [Backup sets](docs/BACKUP_AND_ARCHIVAL.md) | Run full or SHA-256 incremental backups, inspect snapshot dependencies and topology, and preserve earlier file versions. Automatic GFS expiration and pruning are unavailable. |
| [Archive and health checks](docs/BACKUP_AND_ARCHIVAL.md) | Archive with verification, review retention warnings and run a health check against an earlier job. Archive does not implement a move. |
| [Compression and encryption](docs/ENCRYPTION_AND_KMS.md) | Choose plain, gzip, zstd or LZ4 storage. Software encryption uses AES-256-GCM and a passphrase. Hardware encryption requires compatible drives, tools and keys. Preserve decoding tools and keys separately. |
| [Spanning](docs/BACKUP_AND_ARCHIVAL.md#ltfs-volume-changes-and-insufficient-space) | Continue a standard LTFS job on another selected tape when space runs low. Each stored file must fit one cartridge. The final signed volume identifies the actual set. Physical end-of-medium behavior still needs validation. |
| [Alternative write modes](docs/BACKUP_AND_ARCHIVAL.md) | Create sequential A/B copies on supported sources without compression or encryption. The optional streaming pipeline defaults to off. Experimental multi-volume TAR uses separate media and requires stream recovery. |
| [Scheduling and hooks](docs/INTEGRATIONS_AND_MONITORING.md) | Create, edit, toggle or remove [SMB schedules](docs/BACKUP_AND_ARCHIVAL.md) using six-field UTC cron. Run approved pre-job and post-job hooks. |
| [Autopilot and maintenance](docs/INTEGRATIONS_AND_MONITORING.md#autopilot-and-maintenance) | Inspect proposed actions, action history, alerts and resource locks. Acknowledge alerts, review automation settings and define maintenance windows. |

### Search, restore and disaster recovery

| Feature | What you can do |
|---|---|
| [Catalog search](docs/RESTORE_AND_DR.md) | Search archived files, browse by job or cartridge and identify the tapes needed for a restore. |
| [Selective restore](docs/RESTORE_AND_DR.md) | Simulate a restore or recover selected files to a destination, choose overwrite behavior, supply passphrases and confirm manual tape changes. Reinstall the host separately for full appliance recovery. |
| [Verification](docs/RESTORE_AND_DR.md#tape-verification-workflows) | Verify a tape from signed catalogs or compare payloads with database records. Inspect verification reports and distinguish failed, missing and unverified files. |
| [Portable recovery](docs/RESTORE_AND_DR.md#independent-ltfs-recovery) | Use the on-tape guide to locate versions and inherited files. Decode compressed or encrypted data before comparing original file hashes. |
| [Catalog reconstruction](docs/RESTORE_AND_DR.md) | Rescan cartridges, verify Ed25519 signatures and volume links, import complete runs and rebuild the searchable index. Emergency dump copies raw data when the catalog is unavailable. |
| [Catalog protection](docs/RESTORE_AND_DR.md) | Create and restore local catalog backups, export to dedicated disaster recovery media, import supported catalogs, manage removable drives and sync catalog backups to SMB or S3-compatible storage. |

### Access, monitoring and integrations

| Feature | What you can do |
|---|---|
| [Identity and permissions](docs/ADMINISTRATION.md) | Manage admin, operator and viewer accounts, Argon2id passwords, lockouts, TOTP two-factor authentication, OIDC single sign-on, sessions and API key access. |
| [Configuration and keys](docs/CONFIGURATION.md) | Import or export configuration, tune staging and streaming, protect saved credentials and manage [local or Vault key settings and rotation](docs/ENCRYPTION_AND_KMS.md). |
| [Audit and compliance](docs/SECURITY.md#audit-verification-limits) | Search and export events, check hash links, signatures and the latest signed checkpoint, review verification history and generate compliance reports. A passing check cannot prove the history is complete. |
| [Notifications](docs/INTEGRATIONS_AND_MONITORING.md) | Test SMTP, SNMP and chat notifications. Configure event subscriptions and HMAC-signed webhooks. |
| [Observability and diagnostics](docs/TROUBLESHOOTING.md) | View structured logs, inspect log usage, clean up logs, run self-tests and SMB diagnostics, download reports and support bundles, and scrape [Prometheus metrics](docs/INTEGRATIONS_AND_MONITORING.md). |
| [Operator CLI](docs/CLI.md) | Run [`fsafe-cli` without arguments](docs/CLI.md#interactive-console) to sign in, monitor drives, create backups, schedule jobs, select files for restore and manage the appliance with keyboard menus. Named commands remain available for scripts. |
| [Application interfaces](docs/API.md) | Automate with the [OpenAPI contract](backend/openapi.json), subscribe to [Socket.IO events](docs/SOCKETIO.md) and check [role requirements](docs/API_MATRIX.md) before issuing commands. |

## Installation & Upgrade (Prebuilt Appliance Releases)

- **Supported OS:** Debian 12 (`bookworm`), Debian 13 (`trixie`), or Ubuntu 24.04 LTS with `systemd`, `apt`, and `sudo` access.
- **Online vs. Offline:** Standard installs and upgrades require `apt` and PyPI access (`requirements.txt`). Air-gapped installs require local `apt` and Python wheel mirrors. Prebuilt archives include compiled `frontend/dist/` assets (no Node.js/npm needed).
- **Host Utilities:** `scripts/install.sh` installs runtime packages (`lsscsi`, `sg3-utils`, `mt-st`, `fuse3`, `nginx`, `openssl`, `smbclient`, `cifs-utils`, `mtx` when a changer is detected, etc.) and verifies/builds LTFS (`mkltfs`, `ltfs`, `ltfsck`).

```bash
(
  set -euo pipefail
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' EXIT
  cd "${tmp_dir}"
  VERSION="1.0.1"
  curl -fLO "https://github.com/NotARaptor/FOSSILSAFE/releases/download/v${VERSION}/fossilsafe-${VERSION}.tar.gz"
  curl -fLO "https://github.com/NotARaptor/FOSSILSAFE/releases/download/v${VERSION}/fossilsafe-${VERSION}.tar.gz.sha256"
  sha256sum -c "fossilsafe-${VERSION}.tar.gz.sha256"
  tar -xzf "fossilsafe-${VERSION}.tar.gz"
  cd "fossilsafe-${VERSION}"
  sudo ./install.sh
)
```

For headless mode (`--headless`), upgrades (`--upgrade --non-interactive`), automatic/manual rollback, smoke test exit codes, and `uninstall.sh`, see [docs/INSTALL.md](docs/INSTALL.md).

## Developer Setup & Release Creation

Developers building from a Git checkout need Python 3.11+ and Node.js 22+ / npm:

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
(cd frontend && npm ci)
```

Launch the backend and frontend dev servers in separate terminals (see [CONTRIBUTING.md](CONTRIBUTING.md) and [backend/README.md](backend/README.md) for full details and test commands):

```bash
# Terminal 1: Flask/Socket.IO API on http://127.0.0.1:5000
DEV_DIR="${TMPDIR:-/tmp}/fossilsafe-dev"
mkdir -p "${DEV_DIR}/staging" "${DEV_DIR}/catalog-backups"
printf '{"api_key":"dev-local-key","staging_dir":"%s/staging","catalog_backup_dir":"%s/catalog-backups"}\n' "${DEV_DIR}" "${DEV_DIR}" > "${DEV_DIR}/config.json"
PYTHONPATH=. \
  FOSSILSAFE_DATA_DIR="${DEV_DIR}" \
  FOSSIL_SAFE_AUDIT_KEY_PATH="${DEV_DIR}/audit_key.pem" \
  FOSSILSAFE_CONFIG_PATH="${DEV_DIR}/config.json" \
  .venv/bin/python backend/lto_backend_main.py --host 127.0.0.1 --port 5000 --db-path "${DEV_DIR}/lto_backup.db"

# Terminal 2: Vite dev server (proxies /api and /socket.io to http://127.0.0.1:5000)
cd frontend && npm run dev
```

Use the development key only on loopback. Protected API calls need a session or `X-API-Key: dev-local-key`.

*(On macOS, AirPlay Receiver can bind port `5000`; pass `--port 5001` and run `VITE_BACKEND_URL=http://127.0.0.1:5001 npm run dev`.)*

Official release archives are built from a clean committed Git revision via `./scripts/build-release.sh --version <ver>`. See [CONTRIBUTING.md](CONTRIBUTING.md) for verification gates and SBOM generation.

## Documentation

Browse the full [Documentation Hub](docs/README.md) or jump directly to a guide:

- [docs/INSTALL.md](docs/INSTALL.md) — Bootstrap, prebuilt installs, upgrades, rollback, smoke tests, and uninstall
- [docs/CONFIGURATION.md](docs/CONFIGURATION.md) — Canonical `config.json`, SQLite `settings`, state layout, and environment variables
- [docs/ADMINISTRATION.md](docs/ADMINISTRATION.md) — First-run wizard, RBAC, TOTP 2FA, OIDC/SSO, lockouts, and recovery
- [docs/CLI.md](docs/CLI.md) — `fsafe-cli`, backend server CLI, `diag.py`, and key rotation helper
- [docs/HARDWARE.md](docs/HARDWARE.md) — Library vs. drive-only mode, udev symlinks, calibration, LTFS, WORM, and VTL
- [docs/SCANNING.md](docs/SCANNING.md) — Fast vs. deep library scanning, rate limits, and verification logs
- [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md) — Tested hardware baseline and vendor compatibility expectations
- [docs/BACKUP_AND_ARCHIVAL.md](docs/BACKUP_AND_ARCHIVAL.md) — Sources, incremental snapshots, 6-field cron, and fail-closed archival safety
- [docs/RESTORE_AND_DR.md](docs/RESTORE_AND_DR.md) — Selective/multi-tape restore, catalog rebuild, DR tape export, and verification
- [docs/SECURITY.md](docs/SECURITY.md) — Threat model, TLS/CSRF/SSRF hardening, audit chain, and vulnerability disclosure
- [docs/ENCRYPTION_AND_KMS.md](docs/ENCRYPTION_AND_KMS.md) — AES-256-GCM software encryption, Fernet secrets, Ed25519 keys, and KMS status
- [docs/INTEGRATIONS_AND_MONITORING.md](docs/INTEGRATIONS_AND_MONITORING.md) — Consistency hooks, HMAC webhooks, SMTP/SNMP, and Prometheus metrics
- [docs/API.md](docs/API.md) — HTTP REST API guide, authentication walkthroughs, `curl`/Python examples, and error handling
- [docs/SOCKETIO.md](docs/SOCKETIO.md) — Real-time Socket.IO events, payloads, authentication, and reconnection lifecycle
- [docs/API_MATRIX.md](docs/API_MATRIX.md) — Complete route-by-route implementation vs. documentation parity matrix with methods, permissions and implementation tiers
- [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) — Logging, diagnostics, support bundles, and supported vs. alpha feature matrix
- [ARCHITECTURE.md](ARCHITECTURE.md) — Frontend and backend system architecture overview
- [backend/README.md](backend/README.md) — Backend module inventory and development commands

## Contributing

FossilSafe is maintained by a solo developer; hardware compatibility reports, documentation improvements, and bug reports are welcome. See [CONTRIBUTING.md](CONTRIBUTING.md) and [DCO.md](DCO.md) (`git commit -s`).

## License & Open-Source Acknowledgements

FossilSafe is licensed under the **GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)**; see [LICENSE](LICENSE).

Full component versions, SPDX license identifiers, upstream URLs, preserved copyright notices, and license texts are cataloged in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Release archives also ship CycloneDX 1.5 `SBOM.cdx.json`, `DEPENDENCY_INVENTORY.json`, and `RELEASE_MANIFEST.json`.

## Contact

For direct inquiries or private vulnerability disclosures: `contact@fossilsafe.io`.
