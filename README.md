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

FossilSafe is an open-source tool for managing LTO tape backups with a focus on simple, reliable archival workflows. It is designed for homelabs, studios, and small organizations that need a practical way to back up essential data securely to tape.
Unlike traditional backup suites, FossilSafe focuses on simple, transparent tape workflows built around LTFS and standard Linux tools.

## Easy Install

Install the newest published FossilSafe appliance release on Debian 12/13 or Ubuntu 24.04 LTS (`sudo`, no Node.js required):

```bash
curl -fsSL https://raw.githubusercontent.com/NotARaptor/FOSSILSAFE/main/scripts/get-fossilsafe.sh | sudo bash
```

The bootstrap script fetches the newest published release from GitHub, verifies its SHA-256 checksum before extraction, and starts `install.sh`. Pass installer flags after `--` (for example `| sudo bash -s -- --headless` or `--upgrade`), set `FOSSILSAFE_VERSION=1.0.0-alpha.1` to pin a specific version, or inspect [scripts/get-fossilsafe.sh](scripts/get-fossilsafe.sh) / use the manual archive steps under [Installation & Upgrade](#installation--upgrade-prebuilt-appliance-releases) below.

After installation, open the Web UI over HTTPS at `https://<host>`.

## Why FossilSafe Exists

FossilSafe was built to bring the reliability of tape storage formats like LTFS to users who do not require the overhead of legacy enterprise suites. It provides a straightforward appliance experience—managing jobs, formatting media, streaming parallel writes, and maintaining long-term hardware-independent archives from a single host.

## Key Features

- **Catalog-Independent Disaster Recovery**: Tapes are self-describing and cryptographically signed (Ed25519) with an embedded JSON catalog. You can reconstruct your database and recover your data even if the FossilSafe appliance is lost.
- **Multi-Source Backup**: Backup from SMB/CIFS, NFS, Local, SFTP/SSH, and S3-compatible sources directly to LTO tape.
- **Hardware-Independent Encryption**: AES-256 encryption via GPG, ensuring you can read your tapes on any Linux system without proprietary hardware.
- **Advanced Tape Operations**: Support for tape spanning (`--multi-volume`), LTFS formatting, full `mtx` integration for tape changers, and drive-only mode for single standalone drives. Includes parallel drive operations and interactive drive path calibration.
- **Role-Based Access**: Simple multi-user access with Admin, Operator, or Viewer roles. Supports Two-Factor Authentication (TOTP) and API Keys.
- **High-Performance Streaming Pipeline**: NVMe staging and multi-drive parallelism to keep tapes streaming efficiently, utilizing dual-threaded staging buffers and real-time IO telemetry.
- **Safe Archival Workflow**: Archive job workflows require explicit operator confirmation. Automatic source deletion after verification is currently disabled (fail-closed retention) for both local and SMB sources until atomic verified deletion guarantees exist against source replacement, retaining source files with warnings.
- **Restoration Wizard**: Guided file recovery workflow with full-text search across the catalog, selective restores, and multi-tape restore prompts.
- **Job Scheduling**: Cron-based scheduling with concurrent job execution and automatic retries.
- **Incremental Backups**: File-level change detection and deduplication awareness to minimize tape usage for unchanged files.
- **System Diagnostics & Monitoring**: Predictive health monitoring (TapeAlerts via SCSI logs) and Prometheus metrics endpoints.
- **Observability**: Searchable JSON structured logs, WebSocket log streaming, and verifiable audit trails.
- **Notification System**: Webhook and email reporting, plus custom pre-backup and post-backup scripts (consistency hooks).
- **Modern Interface**: A web-based UI for managing jobs, tapes, and restores with an interactive onboarding setup.

## Project Status

FossilSafe is actively developed. Many core features are stable and usable today, while others are still being refined and expanded. As a project maintained by a solo developer, hardware compatibility support is continually broadening. 

Feedback, hardware compatibility reports, and real-world testing are extremely valuable as the project evolves.

## Installation & Upgrade (Prebuilt Appliance Releases)

### Prerequisites & Online/Offline Limitations

- **Supported OS:** Debian 12 (bookworm), Debian 13 (trixie), or Ubuntu 24.04 LTS with `systemd`, `apt`, and root (`sudo`) access.
- **Online Requirements:** Standard installations and upgrades require internet/mirror access for `apt` (runtime system packages: `mtx`, `mt-st`, `sg3-utils`, `smbclient`, `cifs-utils`, `nginx`, `openssl`, `fuse3`, etc.) and PyPI (`pip install -r requirements.txt`).
- **Offline Limitations:** Air-gapped offline installation is **not** self-contained unless local `apt` mirrors and a local PyPI/wheel mirror (`PIP_FIND_LINKS` / `PIP_INDEX_URL`) are pre-configured. Prebuilt release archives eliminate all Node.js/npm/compiler downloads (`frontend/dist/` is pre-compiled).

### Standard Appliance Installation

Download and verify a prebuilt FossilSafe release archive on the target Linux host (no Node.js, npm, or dev tools required):

```bash
VERSION="1.0.0-alpha.1"
curl -fLO "https://github.com/NotARaptor/FOSSILSAFE/releases/download/v${VERSION}/fossilsafe-${VERSION}.tar.gz"
curl -fLO "https://github.com/NotARaptor/FOSSILSAFE/releases/download/v${VERSION}/fossilsafe-${VERSION}.tar.gz.sha256"
sha256sum -c "fossilsafe-${VERSION}.tar.gz.sha256"
tar -xzf "fossilsafe-${VERSION}.tar.gz"
cd "fossilsafe-${VERSION}"
sudo ./install.sh
```

After installation, access the Web UI over HTTPS via `nginx` at `https://<host>` (default port `443`).

### Headless API-Only Installation

Install only the Flask/Socket.IO backend and `fsafe-cli` (no `nginx` or static UI):

```bash
sudo ./install.sh --headless
```

### Upgrades & Rollback

Upgrades verify `RELEASE_MANIFEST.json` checksums, refuse to proceed if backup/tape jobs are active (override only intentionally with `--force`), snapshot `/opt/fossilsafe`, `/var/www/fossilsafe`, `/etc/fossilsafe/config.json`, `state.json`, and `lto_backup.db` under `/var/backups/fossilsafe/`, rebuild a clean runtime virtualenv, and **automatically roll back** if migration or service startup fails:

```bash
sudo ./install.sh --upgrade --non-interactive
```

If you need to roll back manually to a prior release after an upgrade completes, extract the previous release tarball and re-run `sudo ./install.sh --upgrade --non-interactive` against it (or restore the timestamped pre-upgrade snapshot under `/var/backups/fossilsafe/`).

### Troubleshooting

- Verify appliance health & Nginx proxy: `sudo /opt/fossilsafe/scripts/smoke_test.sh` (or see `docs/INSTALL.md` exit codes)
- Inspect service logs: `sudo journalctl -u fossilsafe -f`
- Confirm LTFS & SCSI hardware visibility: `lsscsi -g` and `command -v mkltfs ltfs ltfsck`

---

## Developer Setup & Release Creation

### Local Development from a Clean Git Checkout

Developers need Python 3.11+ and Node.js 22+ / npm:

```bash
# 1. Python environment (runtime + dev/test dependencies)
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt

# 2. Frontend dependencies
cd frontend
npm ci
cd ..
```

Run backend and frontend development servers in separate terminals (first create a writable local dev state directory and config so startup validation does not require `/etc/fossilsafe` or `/var/lib/fossilsafe`):

```bash
# Terminal 1: Flask/Socket.IO API on http://127.0.0.1:5000
DEV_DIR="${TMPDIR:-/tmp}/fossilsafe-dev"
mkdir -p "${DEV_DIR}/staging" "${DEV_DIR}/catalog-backups"
printf '{"staging_dir":"%s/staging","catalog_backup_dir":"%s/catalog-backups"}\n' "${DEV_DIR}" "${DEV_DIR}" > "${DEV_DIR}/config.json"
PYTHONPATH=. \
  FOSSILSAFE_DATA_DIR="${DEV_DIR}" \
  FOSSILSAFE_CONFIG_PATH="${DEV_DIR}/config.json" \
  FOSSILSAFE_REQUIRE_API_KEY=false \
  FOSSILSAFE_SKIP_HARDWARE_INIT=1 \
  .venv/bin/python backend/lto_backend_main.py --host 127.0.0.1 --port 5000 --db-path "${DEV_DIR}/lto_backup.db"

# Terminal 2: Vite dev server (proxies /api and /socket.io to http://127.0.0.1:5000)
cd frontend && npm run dev
```

*(Note for macOS hosts: Control Center / AirPlay Receiver binds port `5000` by default; pass `--port 5001` to the backend command above and start Vite with `VITE_BACKEND_URL=http://127.0.0.1:5001 npm run dev`.)*

Run backend and frontend test/lint suites:

```bash
# Backend tests (pytest)
PYTHONPATH=. .venv/bin/python -m pytest -rs backend/tests/

# Frontend lint, typecheck, unit/component tests, and production build
cd frontend
npm run lint
npx tsc -b
CI=true npx vitest run
npm run build
```

### Maintainer Release Creation & Verification

Official release bundles must be built from a clean, preserved, committed Git revision (run `git status` first to confirm zero uncommitted changes and ensure the tagged/released commit exists in Git history):

```bash
./scripts/build-release.sh --version 1.0.0
```

This runs frontend `npm ci`, `npm run lint`, `npx tsc -b`, `vitest`, `npm run build`, executes `pytest`, generates and schema-validates `SBOM.cdx.json` and `DEPENDENCY_INVENTORY.json` via `scripts/generate-sbom.py --validate`, records file SHA-256 hashes in `RELEASE_MANIFEST.json`, and writes `dist-releases/fossilsafe-1.0.0.tar.gz` plus `.sha256` and `-test-report.txt`. Passing `--from-working-tree` or `--verification-build` creates explicitly non-official verification/snapshot archives (`"official_release": false`).

## Documentation

For more detailed technical information and practical guidance, please check the `docs/` folder:

- `docs/INSTALL.md` — Detailed installer flow and prompts
- `docs/CONFIGURATION.md` — Configuration and state directories
- `docs/COMPATIBILITY.md` — Vendor-specific behaviors
- `docs/SCANNING.md` — Tape library scanning (fast vs deep)
- `docs/SECURITY.md` — Security notes
- `docs/HARDWARE.md` — Tape hardware guidance

## Hardware Compatibility

FossilSafe is tested with LTO drives and libraries i have access to.
If you successfully run it on new hardware or can give me access to hardware for testing it is appreciated if you share your setup in
the compatibility documentation or Discussions.

## Contributing

FossilSafe is actively maintained by a solo developer, and it continues to grow. Hardware compatibility reports, documentation improvements, and bug reports are very helpful. Please see `CONTRIBUTING.md` for more details on how to get involved.

Contributions require a `Signed-off-by` line agreeing to the Developer Certificate of Origin.

## License & Open-Source Acknowledgements

FossilSafe is licensed under the **GNU Affero General Public License v3.0 or later (`AGPL-3.0-or-later`)**; see [LICENSE](./LICENSE).

FossilSafe integrates open-source Python, React/frontend, and Linux tape/storage ecosystems without altering their upstream licenses:

- **LTFS Reference Implementation** (Linear Tape File System) — BSD 3-Clause License
- **Backend & Web Framework Ecosystem** — Flask, Werkzeug, Jinja2, Click, Gunicorn, Flask-SocketIO, Cryptography, PyOTP, APScheduler, Boto3, Requests, Rich, PySNMP, and transitive dependencies
- **Frontend UI & Tooling** — React, React Router, TanStack Query, Radix UI, Lucide Icons, Tailwind CSS, Vite
- **Host Tape/Storage Utilities** — `mtx`, `mt-st`, `sg3-utils`, `samba`/`smbclient`, `nginx`, `gnupg`, `sqlite3`

Full component versions, SPDX license identifiers, upstream URLs, preserved copyright notices, license texts, and compatibility notes are provided in [THIRD_PARTY_NOTICES.md](./THIRD_PARTY_NOTICES.md). Each release archive also includes a machine-readable CycloneDX 1.5 SBOM (`SBOM.cdx.json`) and resolved dependency inventory (`DEPENDENCY_INVENTORY.json`).

## Contact

For direct inquiries or private vulnerability disclosures, you can reach me at: <a href="mailto:contact&#64;fossilsafe.io">contact&#64;fossilsafe.io</a>
