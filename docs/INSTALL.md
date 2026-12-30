# Install, Upgrade & Uninstall Guide

Navigation: [Documentation Hub](README.md) · [Configuration](CONFIGURATION.md) · [Administration](ADMINISTRATION.md) · [CLI Reference](CLI.md) · [Hardware](HARDWARE.md) · [Troubleshooting](TROUBLESHOOTING.md)

This guide documents the implemented installation, upgrade, rollback, smoke test, and uninstall flows in `scripts/get-fossilsafe.sh`, `scripts/install.sh`, `scripts/smoke_test.sh`, and `scripts/uninstall.sh`.

---

## Supported Operating Systems & Prerequisites

- **Supported OS:** Debian 12 (`bookworm`), Debian 13 (`trixie`), or Ubuntu 24.04 LTS with `systemd`, `apt`, and root (`sudo`) access.
- **Online Requirements:** Standard installations and upgrades require outbound HTTP/HTTPS access to Debian/Ubuntu `apt` repositories and PyPI (`requirements.txt`).
- **Offline Limitations:** Air-gapped installations are **not** self-contained unless local `apt` mirrors and a local Python wheel mirror (`PIP_INDEX_URL` / `PIP_FIND_LINKS`) are pre-configured. Prebuilt release archives ship pre-compiled `frontend/dist/` assets and require **no** Node.js, npm, or dev tools.
- **Source Checkouts:** Running `./install.sh` from a raw Git checkout without `RELEASE_MANIFEST.json` and `frontend/dist/` is for developer/staging use only and additionally installs `nodejs` and `npm` to compile the UI.

---

The installer preserves the Ed25519 audit key beside the configuration file and sets it to root ownership with service group read access (0640). It creates a key only for an empty history without a checkpoint. Preserve the [audit key, database and matching checkpoint](SECURITY.md#audit-verification-limits) before upgrading. An existing history with a missing key requires recovery of the original key.

## One-Shot Bootstrap Installer (`scripts/get-fossilsafe.sh`)

The bootstrap selects the first published, non-draft release returned by GitHub, including prereleases. It needs the appliance archive and matching checksum. Run on a supported Debian or Ubuntu host.

```bash
(
  set -euo pipefail
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' EXIT
  curl -fsSL -o "${tmp_dir}/get-fossilsafe.sh" "https://raw.githubusercontent.com/NotARaptor/FOSSILSAFE/main/scripts/get-fossilsafe.sh"
  sudo bash "${tmp_dir}/get-fossilsafe.sh"
)
```

- **Version pinning:** Set `FOSSILSAFE_VERSION=1.1.0` (a leading `v` is stripped automatically).
- **Custom repository fork:** Set `FOSSILSAFE_REPO=owner/repo` (default `NotARaptor/FOSSILSAFE`).
- **Passing installer flags:** Pass `install.sh` flags directly as arguments to the downloaded script (preserving interactive TTY input unless `--non-interactive` is passed), for example:
  ```bash
  (
    set -euo pipefail
    tmp_dir="$(mktemp -d)"
    trap 'rm -rf "${tmp_dir}"' EXIT
    curl -fsSL -o "${tmp_dir}/get-fossilsafe.sh" "https://raw.githubusercontent.com/NotARaptor/FOSSILSAFE/main/scripts/get-fossilsafe.sh"
    sudo bash "${tmp_dir}/get-fossilsafe.sh" --headless --non-interactive
  )
  ```
- **Dry-run verification (`FOSSILSAFE_DRY_RUN=1`):** Downloads the release tarball and `.sha256` file, validates checksum formatting and SHA-256 digest, checks archive paths for traversal, extracts into `/tmp/fossilsafe-get.*`, verifies `RELEASE_MANIFEST.json` and executable `install.sh`, and exits `0` without root privileges or installing anything:
  ```bash
  # From a source checkout with this version published on GitHub
  FOSSILSAFE_DRY_RUN=1 FOSSILSAFE_VERSION=1.1.0 bash scripts/get-fossilsafe.sh
  ```

> **Note:** `get-fossilsafe.sh` cleans up its temporary `/tmp/fossilsafe-get.*` extraction directory automatically on exit via its `EXIT` trap after `./install.sh` finishes.

---

## Manual Prebuilt Release Installation

The example pins a published alpha. To install another version, check the [release assets](https://github.com/NotARaptor/FOSSILSAFE/releases) for the appliance archive and matching checksum, then set `VERSION` without the leading `v`. GitHub source archives lack the prebuilt dashboard and release manifest.

```bash
(
  set -euo pipefail
  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' EXIT
  cd "${tmp_dir}"
  VERSION="1.1.0"
  curl -fLO "https://github.com/NotARaptor/FOSSILSAFE/releases/download/v${VERSION}/fossilsafe-${VERSION}.tar.gz"
  curl -fLO "https://github.com/NotARaptor/FOSSILSAFE/releases/download/v${VERSION}/fossilsafe-${VERSION}.tar.gz.sha256"
  sha256sum -c "fossilsafe-${VERSION}.tar.gz.sha256"
  tar -xzf "fossilsafe-${VERSION}.tar.gz"
  cd "fossilsafe-${VERSION}"
  sudo ./install.sh
)
```

`install.sh` (root wrapper calling `scripts/install.sh`) verifies every file size and SHA-256 checksum in `RELEASE_MANIFEST.json` and rejects symlinks or unmanifested files before modifying `/opt/fossilsafe` or `/var/www/fossilsafe`.

### Headless (API-Only) Installation

Skips `nginx`, TLS certificate setup, and static UI deployment (backend binds `127.0.0.1:5000` by default, or `0.0.0.0` if configured):

```bash
sudo ./install.sh --headless
```

---

## `scripts/install.sh` Flags & Modes

`scripts/install.sh` does **not** have a `--dry-run` flag (use `FOSSILSAFE_DRY_RUN=1` on `get-fossilsafe.sh` for archive verification, or `--self-test` to inspect an existing host).

| Flag | Description |
|---|---|
| `--headless` | Install backend API + `fsafe-cli` only; skip UI assets and `nginx` |
| `--upgrade` | Upgrade existing installation in place with manifest check, snapshot backup, and automatic rollback |
| `--repair` | Re-apply installation/configuration onto an existing host |
| `--fresh` | Reinstall cleanly onto an existing host without purging first unless combined with `--purge` |
| `--purge` | Remove existing install and data before a fresh install (requires `--yes`/`--non-interactive`, or interactive `PURGE` confirmation) |
| `--yes`, `--non-interactive` | Skip interactive prompts (also auto-enabled when stdin is not a TTY) |
| `--force` | Allow `--upgrade` even if active, paused, queued, or waiting jobs exist in SQLite |
| `--backend-port <port>` | Override backend Gunicorn port (default `5000`) |
| `--ui-port <port>` | Override Nginx HTTPS port (default `443`) |
| `--domain <domain>` | Set Nginx `server_name` and TLS certificate CN (default `fossilsafe.local`) |
| `--email <email>` | Attempt Let's Encrypt issuance via `certbot --nginx` when domain is not `fossilsafe.local`/`localhost` |
| `--secure` | Write `"setup_mode": "secure"` to `config.json` (requires `api_key` during first-run admin setup) |
| `--self-test` | Print detected install mode, systemd unit state, and listening ports without requiring root, then exit `0` |
| `--help`, `-h` | Show usage summary and exit `0` |

### Interactive Prompts

When run in a TTY without `--non-interactive`:
1. If an existing installation is detected without a mode flag, prompts `Choose mode [1-3]:` (`1` Upgrade, `2` Repair, `3` Fresh).
2. In Step 3, prompts `Use defaults? [Y/n]:` (`UI mode`, UI port `443`, backend bind `127.0.0.1`, backend port `5000`, DB path `/var/lib/fossilsafe/lto_backup.db`). Choosing `n` prompts for headless mode, ports, bind address, and DB path. In UI mode the backend bind is forced to `127.0.0.1`.
3. If LTFS binaries (`mkltfs`, `ltfs`, `ltfsck`) are missing, prompts `Select [2]:` (`1` install vendor LTFS manually and exit, `2` build open-source LTFS from source, `3` abort). Non-interactive runs attempt build-from-source automatically.

For all installer environment variable overrides (`FOSSILSAFE_INSTALL_DIR`, `FOSSILSAFE_DATA_DIR`, `FOSSILSAFE_LTFS_REF`, etc.), see [Configuration Reference](CONFIGURATION.md#environment-variables).

---

## Packages Installed & Host Prerequisites

Unless `FOSSILSAFE_SKIP_APT=1` is set, `scripts/install.sh` installs:

- **Prebuilt UI mode:** `acl`, `coreutils`, `curl`, `fuse3`, `libfuse3-4` (or `libfuse3-3` on Debian 12), `gzip`, `zstd`, `lz4`, `lsscsi`, `mt-st`, `nginx`, `openssl`, `python3`, `python3-venv`, `psmisc`, `rsync`, `sg3-utils`, `smbclient`, `cifs-utils`, `sudo`, `tar`, `util-linux`, `certbot`, `python3-certbot-nginx`.
- **Conditional `mtx`:** Installed automatically when a SCSI medium changer is detected or `changer_path` is set in `config.json` (on Debian/Ubuntu the binary is installed at `/usr/sbin/mtx`, which may not be in non-root `PATH`).
- **Headless mode:** Omits `nginx`, `openssl`, `certbot`, and `python3-certbot-nginx`.
- **Source checkouts without `frontend/dist/`:** Additionally install `nodejs` and `npm`.
- **Installed by `install.sh`:** `ffmpeg` (includes `ffprobe`, used as an external CLI for optional offline media indexing) and `stenc` (used as an external CLI for LTO hardware encryption) are included in `SYSTEM_PACKAGES`.
- **Separate host utilities:** `gnupg` / `rclone` / `nfs-common` / `mediainfo` (optional fallback if used) are **not** in `install.sh`'s `SYSTEM_PACKAGES` list and must be present on the host if required.

### LTFS Tooling (`mkltfs`, `ltfs`, `ltfsck`)

LTFS tooling is required for tape formatting and mounts (`scripts/smoke_test.sh` exits `99` if `mkltfs` or `ltfs` is missing). The installer checks `PATH`, tries distro `ltfs`/`ltfs-tools` packages, and otherwise offers vendor installation or building `https://github.com/LinearTapeFileSystem/ltfs.git` (pinned via `FOSSILSAFE_LTFS_REF`, default `v2.4-stable`) under `/opt/fossilsafe/third_party/ltfs-src` into `/usr/local/bin`. See [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md) for LTFS BSD-3-Clause attribution.

To remove a source-built LTFS install:
```bash
sudo rm -f /usr/local/bin/mkltfs /usr/local/bin/ltfs /usr/local/bin/ltfsck
sudo ldconfig
sudo rm -rf /opt/fossilsafe/third_party/ltfs-src
```

---

## Tape Device Permissions, Sudoers, Services & CLI Wrappers

1. **System user & group:** Creates system user `fossilsafe` and tape group `fossilsafe-tape` (`usermod -aG fossilsafe-tape fossilsafe`).
2. **Udev symlinks (`/etc/udev/rules.d/99-fossilsafe-tape.rules`):**
   - `/dev/fossilsafe-changer` — medium changer (`sg` SCSI type `8`)
   - `/dev/fossilsafe-drive-sg` — tape drive generic SCSI device (`sg` SCSI type `1`)
   - `/dev/fossilsafe-drive-nst` — primary non-rewind tape drive (`nst*`)
   - Group `fossilsafe-tape` (`0660`) on `st*` and `nst*`. Reload after hardware changes:
     ```bash
     sudo udevadm control --reload-rules
     sudo udevadm trigger --subsystem-match=scsi_generic --subsystem-match=scsi_tape
     ```
3. **Sudoers (`/etc/sudoers.d/fossilsafe`, `0440`):** Scoped passwordless `sudo` for `mount`, `umount`, `ltfs`, `mkltfs`, `ltfsck`, `sg_logs`, `sg_requests`, `sg_prevent`, `sg_read_attr`, `tapeinfo`, and `mt`.
4. **Directories:** `/etc/fossilsafe` (`0750`), `/etc/fossilsafe/hooks.d` (`0750`), `/var/lib/fossilsafe` (`0750`), `staging/` (`0700`), `catalog-backups/` (`0750`), `/var/log/fossilsafe`, `/mnt/fossilsafe/{nfs,smb,external}`, `/mnt/ltfs` (`0750`).
5. **Systemd & Gunicorn:** Installs `/etc/systemd/system/fossilsafe.service` running:
   ```bash
   /opt/fossilsafe/venv/bin/gunicorn -c /opt/fossilsafe/gunicorn.conf.py backend.wsgi_safe:app
   ```
   Manage with:
   ```bash
   sudo systemctl status fossilsafe
   sudo systemctl restart fossilsafe
   sudo journalctl -u fossilsafe -f
   ```
6. **Nginx & TLS (UI mode):** Generates a self-signed RSA-2048 certificate in `/etc/fossilsafe/certs/server.{crt,key}` (or runs `certbot --nginx` if `--email` and a real domain are provided) and configures `/etc/nginx/sites-available/fossilsafe.conf`.
7. **CLI wrappers:** Installs `/usr/local/bin/fsafe-cli` and `/usr/local/bin/fossilsafe-rotate-key` (see [CLI Reference](CLI.md)).

> **No-Hardware Mode:** If no changer or tape drive is attached during install, the installer logs a warning and completes normally; the UI and API start with hardware marked unavailable.

---

## Upgrades & Rollback

Before upgrading, verify the audit chain and make an independent offline backup of the database, matching checkpoint, configuration and signing key with writers stopped. On older installations, resolve missing keys or unsigned history before upgrading. Keep the original key at the configured location.

```bash
sudo ./install.sh --upgrade --non-interactive
```

During `--upgrade`:
1. Verifies `RELEASE_MANIFEST.json` checksums and pre-fetches Python wheels before stopping the service.
2. Refuses to proceed if active, paused, queued, or waiting jobs exist in SQLite (override only intentionally with `--force`).
3. Creates a verified timestamped snapshot under `/var/backups/fossilsafe/upgrade-<timestamp>-<pid>/` containing `config.json`, `state.json`, `credential_key.bin`, `.flask_secret`, `certs/`, verified SQLite backup (`lto_backup.db`, `db-schema-tables.txt` and the signed `lto_backup.db.audit-head` for version 2 history), `install_dir/`, `web_root/`, `fossilsafe.service`, and `nginx-fossilsafe.conf`.
4. Rebuilds `/opt/fossilsafe/venv` offline from the staged wheelhouse, deploys updated code/assets, and runs `scripts/smoke_test.sh`.
5. **Automatic rollback.** If the upgrade fails, the installer must confirm the service has stopped. It checks SQLite integrity and schema and verifies the signed audit checkpoint against the staged database and original key before replacing the live database. It restores the matching checkpoint, or its original absence for an empty or legacy history. A checkpoint failure blocks restart. Check the service logs and run `fsafe-cli audit verify` after recovery.

**Manual recovery.** Keep writers stopped and preserve the failed installation and its logs. Use the same snapshot for the database, its `lto_backup.db.audit-head` when present, configuration and application files. The audit signing key stays outside the upgrade snapshot. Never clear a checkpoint mismatch by deleting the file or replacing the key. An older tarball alone cannot restore the database. See [audit recovery](SECURITY.md#audit-verification-limits).

---

## Smoke Test Verification & Exit Codes

Run post-install or post-upgrade health checks manually:

```bash
sudo /opt/fossilsafe/scripts/smoke_test.sh
```

| Exit Code | Meaning | Notes / Env Triggers |
|---|---|---|
| `0` | All checks passed | — |
| `10` | Backend `/api/healthz` or `/api/status` unreachable (`curl 000`) | Check `fossilsafe.service` and `BACKEND_PORT` |
| `11` | Nginx UI `/api/healthz` unreachable (`curl 000`) | UI mode only; check `nginx` and `UI_PORT` |
| `12` | Auth rejected (`HTTP 401`/`403` on `/api/healthz` or `/api/status` with key) | Verify `api_key` in `/etc/fossilsafe/config.json` or `API_KEY` |
| `13` | API key required but missing | Triggered when `FOSSILSAFE_STRICT_API_KEY=1` (warns otherwise) |
| `14` | Wrong base URL or Nginx not proxying `/api/*` (`HTTP 404`) | Check Nginx proxy config |
| `99` | Unexpected failure or missing required tooling | Missing `mkltfs`/`ltfs`, changer permission denied, unexpected HTTP 5xx, or strict mode failures (`FOSSILSAFE_STRICT_INSTALL_CHECKS=1`, `FOSSILSAFE_STRICT_LTFS_TOOLS=1`, `FOSSILSAFE_STRICT_LIBRARY_CHECK=1`) |

---

## Uninstall (`scripts/uninstall.sh`)

Run with root privileges:

```bash
/opt/fossilsafe/scripts/uninstall.sh --help
sudo /opt/fossilsafe/scripts/uninstall.sh
# Or non-interactively:
sudo /opt/fossilsafe/scripts/uninstall.sh --yes
```

**Removed by `uninstall.sh`:**
- Stops and disables `fossilsafe.service` and removes `/etc/systemd/system/fossilsafe.service`
- `/etc/sudoers.d/fossilsafe`
- `/etc/nginx/sites-enabled/fossilsafe.conf` and `/etc/nginx/sites-available/fossilsafe.conf`
- `/usr/local/bin/fsafe-cli`
- `/etc/udev/rules.d/*fossilsafe*.rules`
- `${FOSSILSAFE_INSTALL_DIR}` (`/opt/fossilsafe`), `${FOSSILSAFE_CONFIG_PATH}` (`/etc/fossilsafe/config.json`), and `${FOSSILSAFE_DATA_DIR}` (`/var/lib/fossilsafe`)

**Retained on disk (remove manually if performing a full purge):**
- `/var/www/fossilsafe` (static UI files)
- `/var/backups/fossilsafe` (upgrade snapshots containing historical DB/config/keys/certs)
- `/etc/fossilsafe/` directory, `certs/`, `hooks.d/`, `audit_key.pem`, and `config.json.bak.*`
- `/usr/local/bin/fossilsafe-rotate-key`
- `/var/log/fossilsafe`, `/mnt/fossilsafe/*`, `/mnt/ltfs`
- System user `fossilsafe` and group `fossilsafe-tape`
- Source-built LTFS binaries under `/usr/local/bin/` and `/usr/local/lib/` (plus run `sudo udevadm control --reload-rules`)
