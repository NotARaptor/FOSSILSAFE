#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="${FOSSILSAFE_INSTALL_DIR:-/opt/fossilsafe}"
CONFIG_PATH="${FOSSILSAFE_CONFIG_PATH:-/etc/fossilsafe/config.json}"
DATA_DIR="${FOSSILSAFE_DATA_DIR:-/var/lib/fossilsafe}"
SERVICE_FILE="/etc/systemd/system/fossilsafe.service"

confirm=0
for arg in "$@"; do
  case "${arg}" in
    --help|-h)
      cat <<EOF
Usage: $0 [--yes|-y] [--help|-h]

Removes FossilSafe services, binaries, configuration file, and data directory.
Options:
  --yes, -y    Skip confirmation prompt
  --help, -h   Show this help message and exit
EOF
      exit 0
      ;;
    --yes|-y)
      confirm=1
      ;;
    *)
      echo "Unknown option: ${arg}" >&2
      exit 1
      ;;
  esac
done

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Root privileges are required (run with sudo)." >&2
  exit 1
fi

if [[ "${confirm}" -ne 1 ]]; then
  echo "This will remove FossilSafe data and configuration:"
  echo "  - ${INSTALL_DIR}"
  echo "  - ${CONFIG_PATH}"
  echo "  - ${DATA_DIR}"
  echo "  - ${SERVICE_FILE}"
  read -r -p "Continue? [y/N]: " reply
  if [[ ! "${reply:-}" =~ ^[Yy]$ ]]; then
    echo "Aborted."
    exit 0
  fi
fi

if command -v systemctl >/dev/null 2>&1; then
  systemctl stop fossilsafe.service >/dev/null 2>&1 || true
  systemctl disable fossilsafe.service >/dev/null 2>&1 || true
fi

# Refuse destructive deletion if any FossilSafe-managed LTFS/source mount is active.
if [[ -r /proc/mounts ]]; then
  while read -r _ mp _rest; do
    case "${mp}" in
      "${DATA_DIR}/mnt"|"${DATA_DIR}/mnt/"*|/mnt/ltfs|/mnt/ltfs/*|/mnt/fossilsafe|/mnt/fossilsafe/*)
        echo "Unmounting active mount: ${mp}"
        if ! umount -- "${mp}"; then
          echo "ERROR: Could not unmount ${mp}; aborting uninstall to protect mounted media." >&2
          exit 1
        fi
        ;;
    esac
  done < /proc/mounts
fi

rm -f "${SERVICE_FILE}"
rm -f "/etc/sudoers.d/fossilsafe"
rm -f "/usr/local/libexec/fossilsafe-priv"
rm -f "/etc/needrestart/conf.d/fossilsafe.conf"
rm -f "/etc/logrotate.d/fossilsafe"
rm -f "/etc/nginx/sites-enabled/fossilsafe.conf" "/etc/nginx/sites-available/fossilsafe.conf"
rm -f "/usr/local/bin/fsafe-cli"
rm -f /etc/udev/rules.d/*fossilsafe*.rules
rm -rf "${INSTALL_DIR}"
rm -f "${CONFIG_PATH}"
rm -rf "${DATA_DIR}"

if command -v systemctl >/dev/null 2>&1; then
  systemctl daemon-reload >/dev/null 2>&1 || true
  if systemctl is-active --quiet nginx; then
    systemctl reload nginx >/dev/null 2>&1 || true
  fi
fi

echo "FossilSafe removed."
