#!/usr/bin/env bash
set -euo pipefail

INSTALL_DIR="${FOSSILSAFE_INSTALL_DIR:-/opt/fossilsafe}"
CONFIG_PATH="${FOSSILSAFE_CONFIG_PATH:-/etc/fossilsafe/config.json}"
DATA_DIR="${FOSSILSAFE_DATA_DIR:-/var/lib/fossilsafe}"
STATE_PATH="${FOSSILSAFE_STATE_PATH:-${DATA_DIR}/state.json}"
DB_PATH="${FOSSILSAFE_DB_PATH:-${DATA_DIR}/lto_backup.db}"
CREDENTIAL_KEY_PATH="${FOSSILSAFE_CREDENTIAL_KEY_PATH:-${DATA_DIR}/credential_key.bin}"
CATALOG_BACKUP_DIR="${FOSSILSAFE_CATALOG_BACKUP_DIR:-${DATA_DIR}/catalog-backups}"
STAGING_DIR="${DATA_DIR}/staging"
UI_PORT="${FOSSILSAFE_UI_PORT:-443}"
BACKEND_PORT="${FOSSILSAFE_BACKEND_PORT:-5000}"
BACKEND_BIND="${FOSSILSAFE_BACKEND_BIND:-127.0.0.1}"
DOMAIN="${FOSSILSAFE_DOMAIN:-fossilsafe.local}"
EMAIL="${FOSSILSAFE_EMAIL:-}"
HEADLESS="${FOSSILSAFE_HEADLESS:-0}"
UI_BUILD_LOG_DIR="${FOSSILSAFE_LOG_DIR:-/var/log/fossilsafe}"
UI_BUILD_LOG="${UI_BUILD_LOG_DIR}/install-frontend.log"
SERVICE_USER="${FOSSILSAFE_SERVICE_USER:-fossilsafe}"
SERVICE_NAME="${FOSSILSAFE_SERVICE_NAME:-fossilsafe.service}"
VENV_DIR="${FOSSILSAFE_VENV_DIR:-${INSTALL_DIR}/venv}"
WEB_ROOT="${FOSSILSAFE_WEB_ROOT:-/var/www/fossilsafe}"
BACKUP_BASE_DIR="${FOSSILSAFE_BACKUP_DIR:-/var/backups/fossilsafe}"
SYSTEMD_UNIT_DIR="${FOSSILSAFE_SYSTEMD_UNIT_DIR:-/etc/systemd/system}"
NGINX_SITES_AVAILABLE="${FOSSILSAFE_NGINX_SITES_AVAILABLE:-/etc/nginx/sites-available}"
NGINX_SITES_ENABLED="${FOSSILSAFE_NGINX_SITES_ENABLED:-/etc/nginx/sites-enabled}"
CERT_DIR="${FOSSILSAFE_CERT_DIR:-/etc/fossilsafe/certs}"
SUDOERS_PATH="${FOSSILSAFE_SUDOERS_PATH:-/etc/sudoers.d/fossilsafe}"
UDEV_RULES_FILE="${FOSSILSAFE_UDEV_RULES_FILE:-/etc/udev/rules.d/99-fossilsafe-tape.rules}"
BIN_DIR="${FOSSILSAFE_BIN_DIR:-/usr/local/bin}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"
REPO_ROOT="${SOURCE_ROOT}"
STEP_TOTAL=12
CURRENT_STEP=""
CURRENT_CAUSE=""
CURRENT_NEXT=""
CURRENT_COMMAND=""
LAST_CMD=""
IN_EXIT_HANDLER=0
API_KEY_SOURCE="generated"
API_KEY=""
FAILED=0
FAIL_STEP=""
FAIL_CMD=""
FAIL_CODE=0
SKIP_SUMMARY=0
SUMMARY_PRINTED=0
APT_UPDATED=0
HAVE_SYSTEMD=1
SERVICE_HEALTHY=0
HW_TAPE_NODES="unknown"
HW_SG_NODES="unknown"
HW_VENDOR_STRINGS="unknown"
HW_CHANGER_STATUS="unknown"
FUSE_DEVICE_STATUS="unknown"
FUSERMOUNT_STATUS="unknown"
LTFS_STATUS="unknown"
LTFS_MISSING_TOOLS=""
LTFS_BUILD_LOG=""
LTFS_REF_USED=""
LTFS_PREFIX=""
CHANGER_REQUIRED=0
CONFIGURED_CHANGER_PATH=""
INSTALL_MODE=""
INSTALL_MODE_SET=0
NON_INTERACTIVE=0
YES_PROVIDED=0
SELF_TEST=0
BACKEND_PORT_SET=0
UI_PORT_SET=0
BACKEND_BIND_SET=0
DB_PATH_SET=0
HEADLESS_SET=0
SECURE_MODE="relaxed"
SECURE_MODE_SET=0
EXISTING_INSTALL=0
EXISTING_REASONS=()
EXISTING_BACKEND_PIDS=()
REBUILD_VENV=0
RESET_INSTALL_DIR=0
PURGE_PERFORMED=0
FORCE_UPGRADE=0
PREBUILT_RELEASE=0
UPGRADE_SNAPSHOT_DIR=""
UPGRADE_IN_PROGRESS=0
SERVICE_WAS_ACTIVE_BEFORE_UPGRADE=0
SERVICE_STOPPED_FOR_UPGRADE=0
STAGED_VENV_DIR=""
SKIP_SYSTEM_SERVICES="${FOSSILSAFE_SKIP_SYSTEM_SERVICES:-0}"
SKIP_APT="${FOSSILSAFE_SKIP_APT:-0}"
# System sanity checks
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:${PATH}"

if [[ -n "${FOSSILSAFE_BACKEND_PORT+x}" ]]; then
  BACKEND_PORT_SET=1
fi
if [[ -n "${FOSSILSAFE_UI_PORT+x}" ]]; then
  UI_PORT_SET=1
fi
if [[ -n "${FOSSILSAFE_BACKEND_BIND+x}" ]]; then
  BACKEND_BIND_SET=1
fi
if [[ -n "${FOSSILSAFE_DB_PATH+x}" ]]; then
  DB_PATH_SET=1
fi
if [[ -n "${FOSSILSAFE_HEADLESS+x}" ]]; then
  HEADLESS_SET=1
fi

USE_COLOR=0
USE_UTF8=0
if [[ -t 1 ]]; then
  USE_COLOR=1
  if [[ "${FOSSILSAFE_FORCE_ASCII:-0}" == "1" ]]; then
    USE_UTF8=0
  elif [[ "${FOSSILSAFE_FORCE_UTF8:-0}" == "1" ]]; then
    USE_UTF8=1
  else
    TERM_NAME="${TERM:-}"
    if [[ -n "${TERM_NAME}" && "${TERM_NAME}" != "dumb" && "${TERM_NAME}" != "linux" ]]; then
      if command -v locale >/dev/null 2>&1; then
        if locale charmap 2>/dev/null | grep -qi 'utf-8'; then
          USE_UTF8=1
        fi
      elif [[ "${LANG:-}" == *UTF-8* ]] || [[ "${LC_ALL:-}" == *UTF-8* ]] || [[ "${LC_CTYPE:-}" == *UTF-8* ]]; then
        USE_UTF8=1
      fi
    fi
  fi
fi

if [[ "${USE_COLOR}" -eq 1 ]]; then
  COLOR_RESET=$'\033[0m'
  COLOR_BLUE=$'\033[0;34m'
  COLOR_GREEN=$'\033[0;32m'
  COLOR_YELLOW=$'\033[0;33m'
  COLOR_RED=$'\033[0;31m'
  COLOR_BOLD=$'\033[1m'
else
  COLOR_RESET=""
  COLOR_BLUE=""
  COLOR_GREEN=""
  COLOR_YELLOW=""
  COLOR_RED=""
  COLOR_BOLD=""
fi

if [[ "${USE_UTF8}" -eq 1 ]]; then
  SYMBOL_OK="✅"
  SYMBOL_WARN="⚠️"
  SYMBOL_ERR="❌"
  SYMBOL_INFO="•"
  BOX_TL="┌"
  BOX_TR="┐"
  BOX_BL="└"
  BOX_BR="┘"
  BOX_H="─"
  BOX_V="│"
else
  SYMBOL_OK="[OK]"
  SYMBOL_WARN="[WARN]"
  SYMBOL_ERR="[ERROR]"
  SYMBOL_INFO="*"
  BOX_TL="+"
  BOX_TR="+"
  BOX_BL="+"
  BOX_BR="+"
  BOX_H="-"
  BOX_V="|"
fi

repeat_char() {
  local count="$1"
  local char="$2"
  printf "%*s" "${count}" "" | tr ' ' "${char}"
}

info() {
  printf "%b%s%b\n" "${COLOR_BLUE}" "$1" "${COLOR_RESET}"
}

ok() {
  printf "%b%s %s%b\n" "${COLOR_GREEN}" "${SYMBOL_OK}" "$1" "${COLOR_RESET}"
}

warn() {
  printf "%b%s %s%b\n" "${COLOR_YELLOW}" "${SYMBOL_WARN}" "$1" "${COLOR_RESET}"
}

err() {
  printf "%b%s %s%b\n" "${COLOR_RED}" "${SYMBOL_ERR}" "$1" "${COLOR_RESET}"
}

step_header() {
  local step="$1"
  local description="$2"
  local explanation="$3"
  local cause="$4"
  local next="$5"
  local header_width=80
  local header_inner=$((header_width - 2))
  local header_border
  CURRENT_STEP="${step}"
  CURRENT_CAUSE="${cause}"
  CURRENT_NEXT="${next}"
  header_border="$(repeat_char "${header_inner}" "${BOX_H}")"
  echo ""
  echo "${BOX_TL}${header_border}${BOX_TR}"
  printf "%s %-76s %s\n" "${BOX_V}" "${COLOR_BOLD}${step} ${description}${COLOR_RESET}" "${BOX_V}"
  printf "%s %-76s %s\n" "${BOX_V}" "${SYMBOL_INFO} ${explanation}" "${BOX_V}"
  echo "${BOX_BL}${header_border}${BOX_BR}"
}

record_failure() {
  FAILED=1
  FAIL_STEP="${CURRENT_STEP:-unknown}"
  FAIL_CMD="${1:-${LAST_CMD:-unknown}}"
  FAIL_CODE="${2:-1}"
}

print_summary() {
  local exit_code="${1:-0}"
  local previous_errexit
  local host_ip
  local best_ip
  local service_pid
  local service_enabled
  local service_active
  local backend_health_code
  local nginx_health_code
  local config_status
  local data_status
  local db_status
  local cred_status
  local db_path_from_config
  local status_label
  local status_color
  local summary_title
  local header_width
  local header_inner
  local header_border
  local status_icon
  local mode_label
  local api_line_one
  local api_line_two
  local api_key_display
  if [[ "$-" == *e* ]]; then
    previous_errexit="errexit on"
  else
    previous_errexit="errexit off"
  fi
  set +e
  trap - ERR
  trap - DEBUG

  if [[ -t 1 && "${exit_code}" -eq 0 && "${FAILED}" -eq 0 ]]; then
    if command -v tput >/dev/null 2>&1; then
      tput clear || true
      tput cup 0 0 || true
    else
      printf '\033[2J\033[H'
    fi
  fi

  if [[ "${exit_code}" -ne 0 && "${FAILED}" -eq 0 ]]; then
    record_failure "${LAST_CMD:-${BASH_COMMAND:-unknown}}" "${exit_code}"
  fi

  best_ip="$(ip -4 route get 1.1.1.1 2>/dev/null | awk '/src/ {for (i=1; i<=NF; i++) if ($i=="src") {print $(i+1); exit}}')"
  if [[ -z "${best_ip}" ]]; then
    best_ip="$(ip -4 addr show scope global 2>/dev/null | awk '/inet / {print $2}' | cut -d/ -f1 | head -n 1)"
  fi
  if [[ -z "${best_ip}" ]]; then
    best_ip="127.0.0.1"
  fi
  host_ip="${best_ip}"

  if [[ "${HAVE_SYSTEMD}" -eq 1 ]]; then
    service_enabled="$(systemctl is-enabled fossilsafe 2>/dev/null || true)"
    if [[ -z "${service_enabled}" ]]; then
      service_enabled="unknown"
    fi
    service_active="$(systemctl is-active fossilsafe 2>/dev/null || true)"
    if [[ -z "${service_active}" ]]; then
      service_active="unknown"
    fi
    service_pid="$(systemctl show -p MainPID --value fossilsafe.service 2>/dev/null || true)"
    if [[ -z "${service_pid}" || "${service_pid}" == "0" ]]; then
      service_pid="n/a"
    fi
  else
    service_enabled="systemd unavailable"
    service_active="systemd unavailable"
    service_pid="n/a"
  fi

  backend_health_code="$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:${BACKEND_PORT}/api/healthz" 2>/dev/null || true)"
  if [[ -z "${backend_health_code}" ]]; then
    backend_health_code="000"
  fi
  nginx_health_code=""
  if [[ "${HEADLESS}" -eq 0 ]]; then
    nginx_health_code="$(curl -s -k -o /dev/null -w "%{http_code}" "https://127.0.0.1:${UI_PORT}/api/healthz" 2>/dev/null || true)"
    if [[ -z "${nginx_health_code}" ]]; then
      nginx_health_code="000"
    fi
  fi

  mode_label="UI"
  if [[ "${HEADLESS}" -eq 1 ]]; then
    mode_label="headless"
  fi

  config_status="missing"
  if [[ -f "${CONFIG_PATH}" ]]; then
    config_status="present"
  fi
  data_status="missing"
  if [[ -d "${DATA_DIR}" ]]; then
    data_status="present"
  fi
  db_path_from_config="$(CONFIG_PATH="${CONFIG_PATH}" python3 - <<'PY'
import json
import os

path = os.environ.get("CONFIG_PATH")
if not path or not os.path.exists(path):
    raise SystemExit(0)
try:
    with open(path, "r") as handle:
        data = json.load(handle) or {}
    db_path = data.get("db_path") or ""
    if isinstance(db_path, str):
        print(db_path)
except Exception:
    pass
PY
  )"
  if [[ -z "${db_path_from_config}" ]]; then
    db_path_from_config="${DB_PATH}"
  fi

  db_status="missing"
  if [[ -f "${db_path_from_config}" ]]; then
    db_status="present"
  fi
  cred_status="missing"
  if [[ -f "${CREDENTIAL_KEY_PATH}" ]]; then
    cred_status="present"
  fi

  SUMMARY_WIDTH=86
  SUMMARY_INNER=$((SUMMARY_WIDTH - 2))
  SUMMARY_BORDER="$(repeat_char "${SUMMARY_INNER}" "${BOX_H}")"

  if [[ "${exit_code}" -eq 0 ]]; then
    if [[ "${PURGE_PERFORMED}" -eq 1 ]]; then
      status_label="PURGE COMPLETED"
    else
      status_label="INSTALL SUCCEEDED"
    fi
    status_color="${COLOR_GREEN}"
    status_icon="${SYMBOL_OK}"
  else
    status_label="FAILED"
    status_color="${COLOR_RED}"
    status_icon="${SYMBOL_ERR}"
  fi
  summary_title="${status_color}${COLOR_BOLD}${status_label}${COLOR_RESET} (exit ${exit_code})"

  header_width=86
  header_inner=$((header_width - 2))
  header_border="$(repeat_char "${header_inner}" "${BOX_H}")"

  echo ""
  info "${COLOR_BOLD}Installation Summary${COLOR_RESET}"
  echo "${BOX_TL}${header_border}${BOX_TR}"
  printf "%s %-82s %s\n" "${BOX_V}" "${summary_title}" "${BOX_V}"
  echo "${BOX_BL}${header_border}${BOX_BR}"
  echo "${BOX_TL}${SUMMARY_BORDER}${BOX_TR}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${status_icon} Status" "${BOX_V}" "${status_label} (exit ${exit_code})" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Mode" "${BOX_V}" "${mode_label}" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Backend bind/port" "${BOX_V}" "${BACKEND_BIND}:${BACKEND_PORT}" "${BOX_V}"
  if [[ "${HEADLESS}" -eq 0 ]]; then
    printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} UI URL" "${BOX_V}" "https://${host_ip}:${UI_PORT}" "${BOX_V}"
    printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} API URL (UI)" "${BOX_V}" "https://${host_ip}:${UI_PORT}/api" "${BOX_V}"
    printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} API URL (backend)" "${BOX_V}" "http://${BACKEND_BIND}:${BACKEND_PORT}/api" "${BOX_V}"
  else
    printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} API URL" "${BOX_V}" "http://${BACKEND_BIND}:${BACKEND_PORT}/api" "${BOX_V}"
  fi
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Service enabled" "${BOX_V}" "${service_enabled}" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Service active" "${BOX_V}" "${service_active} (PID ${service_pid})" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Backend health" "${BOX_V}" "http://127.0.0.1:${BACKEND_PORT}/api/healthz (${backend_health_code})" "${BOX_V}"
  if [[ "${HEADLESS}" -eq 0 ]]; then
    printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} UI API health" "${BOX_V}" "https://127.0.0.1:${UI_PORT}/api/healthz (${nginx_health_code})" "${BOX_V}"
  fi
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Config path" "${BOX_V}" "${CONFIG_PATH} (${config_status})" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} State dir" "${BOX_V}" "${DATA_DIR} (${data_status})" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} DB path" "${BOX_V}" "${db_path_from_config} (${db_status})" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Credential key" "${BOX_V}" "${CREDENTIAL_KEY_PATH} (${cred_status})" "${BOX_V}"
  echo "${BOX_BL}${SUMMARY_BORDER}${BOX_BR}"

  print_hardware_box

  echo ""
  info "${COLOR_BOLD}LTFS readiness${COLOR_RESET}"
  echo "${BOX_TL}${SUMMARY_BORDER}${BOX_TR}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} LTFS status" "${BOX_V}" "${LTFS_STATUS}" "${BOX_V}"
  if [[ -n "${LTFS_MISSING_TOOLS}" ]]; then
    printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Missing tools" "${BOX_V}" "${LTFS_MISSING_TOOLS}" "${BOX_V}"
  fi
  if [[ -n "${LTFS_REF_USED}" ]]; then
    printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} LTFS ref" "${BOX_V}" "${LTFS_REF_USED}" "${BOX_V}"
  fi
  if [[ -n "${LTFS_PREFIX}" ]]; then
    printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} LTFS prefix" "${BOX_V}" "${LTFS_PREFIX}" "${BOX_V}"
  fi
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} /dev/fuse" "${BOX_V}" "${FUSE_DEVICE_STATUS}" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} fusermount3" "${BOX_V}" "${FUSERMOUNT_STATUS}" "${BOX_V}"
  echo "${BOX_BL}${SUMMARY_BORDER}${BOX_BR}"

  echo ""
  info "${COLOR_BOLD}API key access${COLOR_RESET}"
  echo "${BOX_TL}${SUMMARY_BORDER}${BOX_TR}"
  api_key_display="${API_KEY:-}"
  if [[ -z "${api_key_display}" ]]; then
    api_key_display="(not available)"
  fi
  if [[ "${API_KEY_SOURCE}" == "generated" ]]; then
    printf "%s %-80s %s\n" "${BOX_V}" "New API key: ${api_key_display}" "${BOX_V}"
    if [[ "${api_key_display}" != "(not available)" ]]; then
      printf "%s %-80s %s\n" "${BOX_V}" "Store this now; it will not be shown again." "${BOX_V}"
    else
      printf "%s %-80s %s\n" "${BOX_V}" "API key missing; check /etc/fossilsafe/config.json." "${BOX_V}"
    fi
  else
    printf "%s %-80s %s\n" "${BOX_V}" "API key already set. Retrieve it with:" "${BOX_V}"
    api_line_one="sudo /opt/fossilsafe/venv/bin/python -c 'import json;"
    api_line_two="print(json.load(open(\"/etc/fossilsafe/config.json\"))[\"api_key\"])'"
    printf "%s %-80s %s\n" "${BOX_V}" "${api_line_one}" "${BOX_V}"
    printf "%s %-80s %s\n" "${BOX_V}" "${api_line_two}" "${BOX_V}"
  fi
  printf "%s %-80s %s\n" "${BOX_V}" "The web UI wizard will prompt for the API key." "${BOX_V}"
  echo "${BOX_BL}${SUMMARY_BORDER}${BOX_BR}"

  echo ""
  info "${COLOR_BOLD}Next steps${COLOR_RESET}"
  echo "${BOX_TL}${SUMMARY_BORDER}${BOX_TR}"
  if [[ "${HAVE_SYSTEMD}" -eq 1 ]]; then
    printf "%s %-80s %s\n" "${BOX_V}" "systemctl status fossilsafe" "${BOX_V}"
    printf "%s %-80s %s\n" "${BOX_V}" "journalctl -u fossilsafe -f" "${BOX_V}"
    printf "%s %-80s %s\n" "${BOX_V}" "systemctl restart fossilsafe" "${BOX_V}"
  else
    printf "%s %-80s %s\n" "${BOX_V}" "Manual start (backend):" "${BOX_V}"
    printf "%s %-80s %s\n" "${BOX_V}" "${VENV_DIR}/bin/gunicorn -c ${INSTALL_DIR}/gunicorn.conf.py backend.wsgi_safe:app" "${BOX_V}"
    if [[ "${HEADLESS}" -eq 0 ]]; then
      printf "%s %-80s %s\n" "${BOX_V}" "Reload nginx after UI config changes: nginx -t && systemctl reload nginx" "${BOX_V}"
    fi
  fi
  echo "${BOX_BL}${SUMMARY_BORDER}${BOX_BR}"

  if [[ "${exit_code}" -ne 0 ]]; then
    if [[ -z "${FAIL_STEP}" ]]; then
      FAIL_STEP="${CURRENT_STEP:-unknown}"
    fi
    if [[ -z "${FAIL_CMD}" ]]; then
      FAIL_CMD="${LAST_CMD:-unknown}"
    fi
    echo ""
    info "${COLOR_BOLD}FAILED${COLOR_RESET}"
    echo "${BOX_TL}${SUMMARY_BORDER}${BOX_TR}"
    printf "%s %-80s %s\n" "${BOX_V}" "Step: ${FAIL_STEP} (exit ${FAIL_CODE})" "${BOX_V}"
    printf "%s %-80s %s\n" "${BOX_V}" "Command: ${FAIL_CMD}" "${BOX_V}"
    echo "${BOX_BL}${SUMMARY_BORDER}${BOX_BR}"

    echo ""
    warn "systemctl status fossilsafe --no-pager -l (tail)"
    systemctl status fossilsafe --no-pager -l 2>/dev/null | tail -n 40 || true
    echo ""
    warn "journalctl -u fossilsafe -n 120 --no-pager -l"
    journalctl -u fossilsafe -n 120 --no-pager -l 2>/dev/null || true
  fi

  if [[ "${previous_errexit}" == "errexit on" ]]; then
    set -e
  fi
  SUMMARY_PRINTED=1
}

on_exit() {
  local exit_code="$1"
  IN_EXIT_HANDLER=1
  set +e
  trap - ERR
  trap - DEBUG
  if [[ "${exit_code}" -ne 0 && "${UPGRADE_IN_PROGRESS}" -eq 1 ]]; then
    rollback_upgrade || true
  elif [[ "${exit_code}" -ne 0 && "${SERVICE_STOPPED_FOR_UPGRADE}" -eq 1 ]]; then
    restore_stopped_service_on_abort || true
  fi
  if [[ "${SKIP_SUMMARY}" -eq 1 ]]; then
    return
  fi
  if [[ "${SUMMARY_PRINTED}" -eq 1 ]]; then
    return
  fi
  print_summary "${exit_code}"
  if [[ -t 0 && -t 1 && "${NON_INTERACTIVE}" -eq 0 ]]; then
    read -r -p "Press Enter to exit." _
  fi
}

handle_error() {
  local exit_code="${1:-1}"
  local cmd="${2:-${LAST_CMD:-unknown}}"
  record_failure "${cmd}" "${exit_code}"
  if [[ "${UPGRADE_IN_PROGRESS}" -eq 1 ]]; then
    rollback_upgrade || true
  elif [[ "${SERVICE_STOPPED_FOR_UPGRADE}" -eq 1 ]]; then
    restore_stopped_service_on_abort || true
  fi
  echo ""
  err "${CURRENT_STEP} failed."
  err "Command: ${cmd} (exit ${exit_code})"
  warn "Likely cause: ${CURRENT_CAUSE}"
  warn "Next steps: ${CURRENT_NEXT}"
  warn "Logs: journalctl -u fossilsafe.service -n 120 (if the service started)"
  if [[ "${SERVICE_HEALTHY}" -eq 1 ]]; then
    warn "Installed but verification failed; fossilsafe.service left running."
  fi
  exit "${exit_code}"
}

record_last_cmd() {
  if [[ "${IN_EXIT_HANDLER}" -eq 0 ]]; then
    LAST_CMD="${BASH_COMMAND}"
  fi
}

SHOW_HELP=0
while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --headless)
      HEADLESS=1
      HEADLESS_SET=1
      shift
      ;;
    --backend-port)
      if [[ -z "${2:-}" ]]; then
        err "--backend-port requires a value."
        exit 1
      fi
      BACKEND_PORT="$2"
      BACKEND_PORT_SET=1
      shift 2
      ;;
    --ui-port)
      if [[ -z "${2:-}" ]]; then
        err "--ui-port requires a value."
        exit 1
      fi
      UI_PORT="$2"
      UI_PORT_SET=1
      shift 2
      ;;
    --upgrade|--repair|--fresh|--purge)
      if [[ "${INSTALL_MODE_SET}" -eq 1 && "${INSTALL_MODE}" != "${1#--}" ]]; then
        err "Only one install mode can be selected."
        exit 1
      fi
      INSTALL_MODE="${1#--}"
      INSTALL_MODE_SET=1
      shift
      ;;
    --yes|--non-interactive)
      NON_INTERACTIVE=1
      YES_PROVIDED=1
      shift
      ;;
    --force)
      FORCE_UPGRADE=1
      shift
      ;;
    --domain)
      if [[ -z "${2:-}" ]]; then
        err "--domain requires a value."
        exit 1
      fi
      DOMAIN="$2"
      shift 2
      ;;
    --email)
      if [[ -z "${2:-}" ]]; then
        err "--email requires a value."
        exit 1
      fi
      EMAIL="$2"
      shift 2
      ;;
    --self-test)
      SELF_TEST=1
      shift
      ;;
    --secure)
      SECURE_MODE="secure"
      SECURE_MODE_SET=1
      shift
      ;;
    --help|-h)
      SHOW_HELP=1
      shift
      ;;
    *)
      err "Unknown flag: $1"
      exit 1
      ;;
  esac
done

if [[ ! -t 0 ]]; then
  NON_INTERACTIVE=1
fi

if [[ "${SHOW_HELP}" -eq 1 ]]; then
  cat <<EOF
Usage: $0 [--headless] [--upgrade|--repair|--fresh|--purge] [--yes|--non-interactive]
            [--force] [--backend-port PORT] [--ui-port PORT] [--domain DOMAIN]
            [--email EMAIL] [--secure] [--self-test] [--help|-h]

FossilSafe Appliance Installer & Upgrader (Debian 12/13, Ubuntu 24.04)
- Standard mode installs the prebuilt Web UI (Nginx HTTPS on port 443 by default)
  plus the Flask/Gunicorn backend into /opt/fossilsafe with zero Node.js/npm required.
- --headless skips Nginx and serves API-only on loopback port 5000.
- --upgrade snapshots the installed runtime, database, and config to /var/backups/fossilsafe
  before upgrading and automatically rolls back on failure. Use --force to override active-job refusal.
- --repair re-applies configuration/units on an existing host; --fresh reinstalls cleanly;
  --purge removes existing install/data before fresh install (requires --yes or PURGE confirmation).
- --secure sets setup_mode="secure" in config.json; --self-test inspects local state without root.
- Prerequisites: Root privileges plus online apt and PyPI access to install OS tools
  (lsscsi, mt-st, sg3-utils, psmisc, smbclient, cifs-utils, fuse3, nginx; mtx when changer detected)
  and Python runtime dependencies. Host openssl is required for self-signed TLS certificates.

Environment overrides:
  FOSSILSAFE_INSTALL_DIR, FOSSILSAFE_CONFIG_PATH, FOSSILSAFE_DATA_DIR, FOSSILSAFE_DB_PATH,
  FOSSILSAFE_STATE_PATH, FOSSILSAFE_CREDENTIAL_KEY_PATH, FOSSILSAFE_CATALOG_BACKUP_DIR,
  FOSSILSAFE_UI_PORT (default: 443), FOSSILSAFE_BACKEND_PORT (default: 5000),
  FOSSILSAFE_BACKEND_BIND (default: 127.0.0.1), FOSSILSAFE_HEADLESS, FOSSILSAFE_DOMAIN,
  FOSSILSAFE_EMAIL, FOSSILSAFE_API_KEY, FOSSILSAFE_CORS_ORIGINS, FOSSILSAFE_LTFS_REF
EOF
  SKIP_SUMMARY=1
  exit 0
fi

trap 'on_exit $?' EXIT
trap 'handle_error $? "${LAST_CMD:-${BASH_COMMAND}}"' ERR
trap 'record_last_cmd' DEBUG

if [[ "${SELF_TEST}" -eq 0 && "$(id -u)" -ne 0 ]]; then
  CURRENT_STEP="[1/${STEP_TOTAL}] Checking prerequisites"
  CURRENT_CAUSE="Root privileges are required to install system packages and configure services."
  CURRENT_NEXT="Re-run with sudo: sudo ./scripts/install.sh"
  handle_error 1 "id -u"
fi

fail() {
  record_failure "$1" 1
  err "$1"
  warn "Likely cause: ${CURRENT_CAUSE}"
  warn "Next steps: ${CURRENT_NEXT}"
  exit 1
}

prepare_ui_build_log() {
  install -d -m 0750 -o root -g "${SERVICE_USER}" "${UI_BUILD_LOG_DIR}"
  touch "${UI_BUILD_LOG}"
  chown root:"${SERVICE_USER}" "${UI_BUILD_LOG}"
  chmod 0660 "${UI_BUILD_LOG}"
}

repair_frontend_permissions() {
  local frontend_dir="$1"
  local build_user="$2"
  local build_group="$3"
  local node_modules_dir="${frontend_dir}/node_modules"
  if [[ -d "${node_modules_dir}" ]]; then
    local node_owner
    node_owner="$(stat -c '%u' "${node_modules_dir}")"
    if [[ "${node_owner}" -eq 0 ]]; then
      warn "Frontend node_modules owned by root; removing for clean reinstall."
      rm -rf "${node_modules_dir}"
    fi
  fi
  chown -R "${build_user}:${build_group}" "${frontend_dir}"
}

verify_ui_assets() {
  local root_dir="$1"
  local label="$2"
  local index_path="${root_dir}/index.html"
  local asset
  if [[ ! -f "${index_path}" ]]; then
    fail "UI ${label} missing index.html at ${index_path}"
  fi
  mapfile -t assets < <(grep -Eo 'assets/[^\" ]+' "${index_path}" | sed 's/[?].*//' | sort -u)
  if [[ "${#assets[@]}" -eq 0 ]]; then
    fail "UI ${label} missing asset references in index.html"
  fi
  for asset in "${assets[@]}"; do
    if [[ ! -f "${root_dir}/${asset}" ]]; then
      fail "UI ${label} missing asset ${asset}"
    fi
  done
}

detect_prebuilt_release() {
  PREBUILT_RELEASE=0
  if [[ -f "${SOURCE_ROOT}/RELEASE_MANIFEST.json" ]]; then
    PREBUILT_RELEASE=1
  elif [[ -f "${SOURCE_ROOT}/SBOM.cdx.json" || -f "${SOURCE_ROOT}/DEPENDENCY_INVENTORY.json" ]]; then
    PREBUILT_RELEASE=1
  elif [[ "${FOSSILSAFE_PREBUILT:-0}" == "1" ]]; then
    PREBUILT_RELEASE=1
  elif [[ ! -d "${SOURCE_ROOT}/.git" && ! -f "${SOURCE_ROOT}/frontend/package.json" ]]; then
    PREBUILT_RELEASE=1
  fi
}

verify_release_manifest() {
  local manifest_path="${SOURCE_ROOT}/RELEASE_MANIFEST.json"
  if [[ "${PREBUILT_RELEASE}" -ne 1 ]]; then
    return 0
  fi
  if [[ ! -f "${manifest_path}" ]]; then
    fail "Damaged release archive: RELEASE_MANIFEST.json is missing at ${manifest_path}; refusing to fall back to source installation."
  fi
  info "Verifying release manifest and asset checksums before modifying the system..."
  if ! SOURCE_ROOT="${SOURCE_ROOT}" HEADLESS="${HEADLESS}" python3 - <<'PY'
import hashlib
import json
import os
import pathlib
import re
import sys

source_root = pathlib.Path(os.environ["SOURCE_ROOT"]).resolve()
headless = os.environ.get("HEADLESS") == "1"
manifest_path = source_root / "RELEASE_MANIFEST.json"
sha_re = re.compile(r"^[0-9a-f]{64}$")

try:
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
except Exception as exc:
    print(f"ERROR: Invalid RELEASE_MANIFEST.json: {exc}", file=sys.stderr)
    sys.exit(1)

if not isinstance(manifest, dict):
    print("ERROR: RELEASE_MANIFEST.json root must be a JSON object.", file=sys.stderr)
    sys.exit(1)

files = manifest.get("files")
if not isinstance(files, dict) or not files:
    print("ERROR: RELEASE_MANIFEST.json contains no file checksums.", file=sys.stderr)
    sys.exit(1)

required_entries = {
    "install.sh",
    "requirements.txt",
    "gunicorn.conf.py",
    "backend/lto_backend_main.py",
    "backend/wsgi_safe.py",
    "scripts/install.sh",
    "scripts/smoke_test.sh",
    "scripts/smoke_test_helpers.py",
    "scripts/fossilsafe_cli.py",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "SBOM.cdx.json",
    "DEPENDENCY_INVENTORY.json",
}
if not headless:
    required_entries.add("frontend/dist/index.html")

missing_required = sorted(req for req in required_entries if req not in files)
if missing_required:
    print(f"ERROR: RELEASE_MANIFEST.json is incomplete; missing required entries: {', '.join(missing_required)}", file=sys.stderr)
    sys.exit(1)

manifest_rel_paths = set()
for rel, meta in files.items():
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel or ".." in pathlib.PurePosixPath(rel).parts:
        print(f"ERROR: Invalid manifest file path: {rel!r}", file=sys.stderr)
        sys.exit(1)
    if not isinstance(meta, dict):
        print(f"ERROR: Malformed manifest entry for {rel}: expected metadata object.", file=sys.stderr)
        sys.exit(1)
    expected_sha = meta.get("sha256")
    expected_size = meta.get("size")
    if not isinstance(expected_sha, str) or not sha_re.match(expected_sha.lower()):
        print(f"ERROR: Missing or malformed SHA-256 checksum for {rel}.", file=sys.stderr)
        sys.exit(1)
    if isinstance(expected_size, bool) or not isinstance(expected_size, int) or expected_size < 0:
        print(f"ERROR: Missing or invalid file size for {rel}.", file=sys.stderr)
        sys.exit(1)

    target = (source_root / rel).resolve()
    if target != source_root and source_root not in target.parents:
        print(f"ERROR: Manifest path escapes source root: {rel}", file=sys.stderr)
        sys.exit(1)
    if target.is_symlink() or not target.is_file():
        print(f"ERROR: Release file missing or invalid: {rel}", file=sys.stderr)
        sys.exit(1)
    if target.stat().st_size != expected_size:
        print(f"ERROR: Size mismatch for {rel}: expected {expected_size}, got {target.stat().st_size}", file=sys.stderr)
        sys.exit(1)

    h = hashlib.sha256()
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            h.update(chunk)
    actual_sha = h.hexdigest()
    if actual_sha != expected_sha.lower():
        print(f"ERROR: Checksum mismatch for {rel}: expected {expected_sha}, got {actual_sha}", file=sys.stderr)
        sys.exit(1)
    manifest_rel_paths.add(rel)

unexpected_files = []
for path in source_root.rglob("*"):
    if not path.is_file() and not path.is_symlink():
        continue
    rel = path.relative_to(source_root).as_posix()
    if rel == "RELEASE_MANIFEST.json":
        continue
    if rel not in manifest_rel_paths:
        unexpected_files.append(rel)

if unexpected_files:
    sample = ", ".join(sorted(unexpected_files)[:5])
    print(f"ERROR: Unexpected unmanifested files in release archive: {sample}", file=sys.stderr)
    sys.exit(1)

print(f"Verified {len(files)} release files against RELEASE_MANIFEST.json.")
PY
  then
    fail "Release manifest checksum verification failed; aborting without modifying live directories."
  fi
  if [[ "${HEADLESS}" -eq 0 ]]; then
    verify_ui_assets "${SOURCE_ROOT}/frontend/dist" "prebuilt bundle"
  fi
}

check_upgrade_active_jobs() {
  if [[ "${INSTALL_MODE}" != "upgrade" || ! -f "${DB_PATH}" ]]; then
    return 0
  fi
  local active_count
  active_count="$(DB_PATH="${DB_PATH}" python3 - <<'PY'
import os
import sqlite3
import sys

db_path = os.environ["DB_PATH"]
conn = None
try:
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5.0)
    cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    tables = {row[0] for row in cur.fetchall()}
    if "jobs" in tables:
        count_row = conn.execute(
            "SELECT COUNT(*) FROM jobs WHERE status IN "
            "('running', 'pending', 'queued', 'verifying', 'paused', 'waiting_for_drive', "
            "'queued_waiting_media', 'cancelling', 'initializing', 'waiting_for_tape', 'cancel_requested')"
        ).fetchone()
        active_total = int(count_row[0]) if count_row else 0
        if "restore_jobs" in tables:
            r_row = conn.execute(
                "SELECT COUNT(*) FROM restore_jobs WHERE status IN "
                "('running', 'pending', 'waiting_for_tape', 'in_progress')"
            ).fetchone()
            active_total += int(r_row[0]) if r_row else 0
        print(active_total)
    elif len(tables) == 0:
        print(0)
    else:
        print("ERR:Database exists with tables but is missing the jobs table.", file=sys.stderr)
        sys.exit(1)
except sqlite3.Error as exc:
    print(f"ERR:SQLite error inspecting {db_path}: {exc}", file=sys.stderr)
    sys.exit(1)
except Exception as exc:
    print(f"ERR:{exc}", file=sys.stderr)
    sys.exit(1)
finally:
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
PY
  )" || fail "Could not inspect active jobs in ${DB_PATH}; aborting upgrade."

  if [[ "${active_count}" -gt 0 ]]; then
    if [[ "${FORCE_UPGRADE}" -eq 1 ]]; then
      warn "Detected ${active_count} active/paused/queued/waiting job(s) in ${DB_PATH}, continuing due to --force."
    else
      err "Refusing upgrade: ${active_count} active/paused/queued/waiting job(s) detected in ${DB_PATH}."
      warn "Wait for running, paused, queued, or waiting jobs to finish or re-run with --force to override."
      exit 1
    fi
  fi
}

join_by() {
  local delimiter="$1"
  shift
  local result=""
  local item
  for item in "$@"; do
    if [[ -z "${result}" ]]; then
      result="${item}"
    else
      result="${result}${delimiter}${item}"
    fi
  done
  echo "${result}"
}

append_unique() {
  local -n target_array="$1"
  local value="$2"
  local existing
  for existing in "${target_array[@]}"; do
    if [[ "${existing}" == "${value}" ]]; then
      return 0
    fi
  done
  target_array+=("${value}")
}

pid_cmdline() {
  local pid="$1"
  local cmdline=""
  if [[ -z "${pid}" || ! "${pid}" =~ ^[0-9]+$ || "${pid}" == "0" ]]; then
    echo ""
    return 1
  fi
  if [[ -r "/proc/${pid}/cmdline" ]]; then
    cmdline="$(tr '\0' ' ' < "/proc/${pid}/cmdline")"
  else
    echo ""
    return 1
  fi
  echo "${cmdline}"
}

pid_unit() {
  local pid="$1"
  local unit=""
  if [[ -z "${pid}" || ! "${pid}" =~ ^[0-9]+$ || "${pid}" == "0" ]]; then
    echo ""
    return 1
  fi
  if [[ "${HAVE_SYSTEMD}" -eq 1 ]] && command -v systemctl >/dev/null 2>&1; then
    unit="$(systemctl status --no-pager --pid "${pid}" 2>/dev/null | awk -F': ' '/Unit:/{print $2; exit}')"
  fi
  echo "${unit}"
}

list_port_listeners() {
  local port="$1"
  local line
  local pid
  local found
  local -a pids
  pids=()
  if command -v ss >/dev/null 2>&1; then
    while IFS= read -r line; do
      found=0
      while [[ "${line}" =~ pid=([0-9]+) ]]; do
        found=1
        pid="${BASH_REMATCH[1]}"
        if [[ -n "${pid}" ]]; then
          case " ${pids[*]:-} " in
            *" ${pid} "*) ;;
            *) pids+=("${pid}") ;;
          esac
        fi
        line="${line#*pid=${pid}}"
      done
      if [[ "${found}" -eq 0 && "${SELF_TEST}" -eq 1 && -n "${line}" ]]; then
        warn "list_port_listeners: unable to parse ss output: ${line}"
      fi
    done < <(ss -H -ltnp "( sport = :${port} )" 2>/dev/null || true)
  elif command -v lsof >/dev/null 2>&1; then
    while IFS= read -r line; do
      pid="$(echo "${line}" | awk '{print $2}')"
      if [[ -n "${pid}" && "${pid}" =~ ^[0-9]+$ ]]; then
        case " ${pids[*]:-} " in
          *" ${pid} "*) ;;
          *) pids+=("${pid}") ;;
        esac
      fi
    done < <(lsof -n -iTCP:"${port}" -sTCP:LISTEN 2>/dev/null | tail -n +2)
  fi
  if [[ "${#pids[@]}" -gt 0 ]]; then
    printf '%s\n' "${pids[@]}"
  fi
}

self_test_port_listeners() {
  local port="5000"
  local -a pids
  local pid
  pids=()
  while IFS= read -r pid; do
    [[ -n "${pid}" ]] && pids+=("${pid}")
  done < <(list_port_listeners "${port}")
  if [[ "${#pids[@]}" -gt 0 ]]; then
    for pid in "${pids[@]}"; do
      if [[ ! "${pid}" =~ ^[0-9]+$ ]]; then
        err "Self-test: invalid PID output from list_port_listeners ${port}: ${pid}"
        return 1
      fi
    done
  fi
  return 0
}

wait_for_port_free() {
  local port="$1"
  local timeout_seconds="${2:-10}"
  local start_time
  local elapsed
  local last_log=-1
  local -a pids

  start_time="$(date +%s)"
  while true; do
    mapfile -t pids < <(list_port_listeners "${port}")
    if [[ "${#pids[@]}" -eq 0 ]]; then
      return 0
    fi
    elapsed="$(( $(date +%s) - start_time ))"
    if (( elapsed >= timeout_seconds )); then
      return 1
    fi
    if (( elapsed != last_log )); then
      info "Waiting for port ${port} to become free (${elapsed}s/${timeout_seconds}s)..."
      last_log="${elapsed}"
    fi
    sleep 0.25
  done
}

is_fossilsafe_process() {
  local pid="$1"
  local cmdline
  if [[ ! -r "/proc/${pid}/cmdline" ]]; then
    return 1
  fi
  cmdline="$(tr '\0' ' ' < "/proc/${pid}/cmdline")"
  if echo "${cmdline}" | grep -q "backend.lto_backend_main"; then
    return 0
  fi
  if echo "${cmdline}" | grep -q "${INSTALL_DIR}"; then
    return 0
  fi
  if echo "${cmdline}" | grep -q "backend.wsgi"; then
    return 0
  fi
  if echo "${cmdline}" | grep -q "backend.wsgi_safe"; then
    return 0
  fi
  return 1
}

is_fossilsafe_ui_process() {
  local pid="$1"
  local cmdline
  if [[ ! -r "/proc/${pid}/cmdline" ]]; then
    return 1
  fi
  cmdline="$(tr '\0' ' ' < "/proc/${pid}/cmdline")"
  if ! echo "${cmdline}" | grep -q "nginx"; then
    return 1
  fi
  if [[ ! -f "/etc/nginx/sites-enabled/fossilsafe.conf" ]]; then
    return 1
  fi
  if ! grep -Eq "listen[[:space:]]+(\[::\]:)?${UI_PORT}([[:space:]]|;)" /etc/nginx/sites-enabled/fossilsafe.conf 2>/dev/null; then
    return 1
  fi
  return 0
}

stop_fossilsafe_pids() {
  local label="$1"
  shift
  local -a pids=("$@")
  local pid
  for pid in "${pids[@]}"; do
    if kill -0 "${pid}" >/dev/null 2>&1; then
      info "Stopping FossilSafe ${label} process (PID ${pid})..."
      kill -TERM "${pid}" >/dev/null 2>&1 || true
    fi
  done
  sleep 2
  for pid in "${pids[@]}"; do
    if kill -0 "${pid}" >/dev/null 2>&1; then
      warn "PID ${pid} still running; sending SIGKILL."
      kill -KILL "${pid}" >/dev/null 2>&1 || true
    fi
  done
}

systemd_unit_exists() {
  if [[ -f "${SYSTEMD_UNIT_DIR}/${SERVICE_NAME}" ]]; then
    return 0
  fi
  if [[ "${HAVE_SYSTEMD}" -eq 1 && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]] && command -v systemctl >/dev/null 2>&1; then
    if systemctl list-unit-files --no-legend 2>/dev/null | awk '{print $1}' | grep -qx "${SERVICE_NAME}"; then
      return 0
    fi
  fi
  return 1
}

detect_existing_install() {
  local -a reasons
  reasons=()
  if [[ -f "${CONFIG_PATH}" ]]; then
    reasons+=("config ${CONFIG_PATH}")
  fi
  if [[ -d "${DATA_DIR}" ]]; then
    reasons+=("data dir ${DATA_DIR}")
  fi
  if [[ -d "${INSTALL_DIR}" ]]; then
    reasons+=("install dir ${INSTALL_DIR}")
  fi
  if systemd_unit_exists; then
    reasons+=("systemd unit fossilsafe.service")
  fi
  if [[ "${#reasons[@]}" -gt 0 ]]; then
    EXISTING_REASONS=("${reasons[@]}")
    EXISTING_INSTALL=1
  else
    EXISTING_REASONS=()
    EXISTING_INSTALL=0
  fi

  EXISTING_BACKEND_PIDS=()
  local _pid=""
  while IFS= read -r _pid; do
    [[ -n "${_pid}" ]] && EXISTING_BACKEND_PIDS+=("${_pid}")
  done < <(list_port_listeners "${BACKEND_PORT}")
}

if [[ "${SELF_TEST}" -eq 1 ]]; then
  SKIP_SUMMARY=1
  HAVE_SYSTEMD=0
  if command -v systemctl >/dev/null 2>&1; then
    HAVE_SYSTEMD=1
  fi
  self_backend_port="${BACKEND_PORT:-5000}"
  if [[ "${HEADLESS}" -eq 1 && "${UI_PORT_SET}" -eq 0 ]]; then
    self_ui_port=""
  else
    self_ui_port="${UI_PORT:-443}"
  fi
  detect_existing_install
  if [[ "${INSTALL_MODE_SET}" -eq 1 ]]; then
    detected_mode="${INSTALL_MODE}"
  elif [[ "${EXISTING_INSTALL}" -eq 1 ]]; then
    detected_mode="upgrade"
  else
    detected_mode="install"
  fi
  unit_status="missing"
  if [[ -f "${SYSTEMD_UNIT_DIR}/${SERVICE_NAME}" ]]; then
    unit_status="present"
  fi
  self_backend_pids=()
  while IFS= read -r _pid; do
    [[ -n "${_pid}" ]] && self_backend_pids+=("${_pid}")
  done < <(list_port_listeners "${self_backend_port}")
  self_ui_pids=()
  if [[ -n "${self_ui_port}" ]]; then
    while IFS= read -r _pid; do
      [[ -n "${_pid}" ]] && self_ui_pids+=("${_pid}")
    done < <(list_port_listeners "${self_ui_port}")
  fi
  if ! self_test_port_listeners; then
    exit 1
  fi
  backend_list="none"
  ui_list="none"
  if [[ "${#self_backend_pids[@]}" -gt 0 ]]; then
    backend_list="$(join_by ", " "${self_backend_pids[@]}")"
  fi
  if [[ "${#self_ui_pids[@]}" -gt 0 ]]; then
    ui_list="$(join_by ", " "${self_ui_pids[@]}")"
  fi
  enabled_status="systemd unavailable"
  active_status="systemd unavailable"
  if [[ "${HAVE_SYSTEMD}" -eq 1 ]]; then
    enabled_status="$(systemctl is-enabled fossilsafe.service 2>/dev/null || true)"
    active_status="$(systemctl is-active fossilsafe.service 2>/dev/null || true)"
  fi
  info "Self-test mode"
  printf "  Install mode: %s\n" "${detected_mode}"
  printf "  Unit file: %s\n" "${unit_status}"
  printf "  Backend port (%s): %s\n" "${self_backend_port}" "${backend_list}"
  printf "  UI port (%s): %s\n" "${self_ui_port:-disabled}" "${ui_list}"
  printf "  systemctl is-enabled: %s\n" "${enabled_status}"
  printf "  systemctl is-active: %s\n" "${active_status}"
  exit 0
fi

read_existing_config_defaults() {
  local config_values
  local conf_backend_port
  local conf_ui_port
  local conf_backend_bind
  local conf_db_path
  local conf_headless

  if [[ ! -f "${CONFIG_PATH}" ]]; then
    return
  fi

  config_values="$(CONFIG_PATH="${CONFIG_PATH}" python3 - <<'PY'
import json
import os

path = os.environ.get("CONFIG_PATH")
values = ["", "", "", "", ""]
if path and os.path.exists(path):
    try:
        with open(path, "r") as handle:
            data = json.load(handle) or {}
        values = [
            str(data.get("backend_port") or ""),
            str(data.get("ui_port") or ""),
            str(data.get("backend_bind") or ""),
            str(data.get("db_path") or ""),
            "1" if data.get("headless") is True else ("0" if data.get("headless") is False else ""),
        ]
    except Exception:
        pass
print("|".join(values))
PY
  )"

  IFS="|" read -r conf_backend_port conf_ui_port conf_backend_bind conf_db_path conf_headless <<<"${config_values}"

  if [[ "${BACKEND_PORT_SET}" -eq 0 && -n "${conf_backend_port}" ]]; then
    BACKEND_PORT="${conf_backend_port}"
  fi
  if [[ "${UI_PORT_SET}" -eq 0 && -n "${conf_ui_port}" ]]; then
    UI_PORT="${conf_ui_port}"
  fi
  if [[ "${BACKEND_BIND_SET}" -eq 0 && -n "${conf_backend_bind}" ]]; then
    BACKEND_BIND="${conf_backend_bind}"
  fi
  if [[ "${DB_PATH_SET}" -eq 0 && -n "${conf_db_path}" ]]; then
    DB_PATH="${conf_db_path}"
  fi
  if [[ "${HEADLESS_SET}" -eq 0 && -n "${conf_headless}" ]]; then
    HEADLESS="${conf_headless}"
  fi
}

verify_sqlite_snapshot() {
  local db_file="$1"
  local expected_tables_file="${2:-}"
  DB_VERIFY="${db_file}" DB_EXPECTED_TABLES_FILE="${expected_tables_file}" python3 - <<'PY'
import os
import sqlite3
import sys
import urllib.parse

db_path = os.environ.get("DB_VERIFY", "")
expected_file = os.environ.get("DB_EXPECTED_TABLES_FILE", "")

if not db_path:
    print("Database path is empty.", file=sys.stderr)
    sys.exit(1)
if os.path.islink(db_path):
    print(f"Database path {db_path} is a symbolic link.", file=sys.stderr)
    sys.exit(1)
if not os.path.isfile(db_path):
    print(f"Database file {db_path} is missing or not a regular file.", file=sys.stderr)
    sys.exit(1)

size = os.path.getsize(db_path)
if size < 100:
    print(f"Database file {db_path} is empty or truncated ({size} bytes).", file=sys.stderr)
    sys.exit(1)

with open(db_path, "rb") as handle:
    header = handle.read(100)
if len(header) < 100 or header[:16] != b"SQLite format 3\x00":
    print(f"Database file {db_path} has an invalid SQLite header.", file=sys.stderr)
    sys.exit(1)

raw_page_size = int.from_bytes(header[16:18], "big")
page_size = 65536 if raw_page_size == 1 else raw_page_size
if page_size < 512 or page_size > 65536 or (page_size & (page_size - 1)) != 0:
    print(f"Database file {db_path} has an invalid SQLite page size ({page_size}).", file=sys.stderr)
    sys.exit(1)
if size < page_size or (size % page_size) != 0:
    print(f"Database file {db_path} size ({size}) is not aligned to page size ({page_size}).", file=sys.stderr)
    sys.exit(1)

for suffix in ("-wal", "-shm"):
    sidecar = f"{db_path}{suffix}"
    if os.path.lexists(sidecar):
        print(f"Unexpected SQLite sidecar {sidecar} present for standalone snapshot verification.", file=sys.stderr)
        sys.exit(1)

conn = None
try:
    uri = f"file:{urllib.parse.quote(os.path.abspath(db_path), safe='/')}?immutable=1"
    conn = sqlite3.connect(uri, uri=True, timeout=5.0)
    rows = conn.execute("PRAGMA integrity_check").fetchall()
    if len(rows) != 1 or rows[0][0] != "ok":
        print(f"PRAGMA integrity_check failed for {db_path}: {rows}", file=sys.stderr)
        sys.exit(1)

    tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    }
    if not tables:
        print(f"Database {db_path} contains no tables.", file=sys.stderr)
        sys.exit(1)
    if "jobs" not in tables:
        print(f"Database {db_path} is missing required core table 'jobs'.", file=sys.stderr)
        sys.exit(1)

    job_cols = {row[1] for row in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if not {"id", "status"}.issubset(job_cols):
        print(f"Database {db_path} table 'jobs' is missing expected columns.", file=sys.stderr)
        sys.exit(1)
    conn.execute("SELECT COUNT(*) FROM jobs").fetchone()

    if expected_file and os.path.isfile(expected_file):
        with open(expected_file, "r", encoding="utf-8") as handle:
            expected_tables = {line.strip() for line in handle if line.strip()}
        missing = sorted(expected_tables - tables)
        if missing:
            print(f"Database {db_path} is missing expected table(s): {', '.join(missing)}", file=sys.stderr)
            sys.exit(1)
except sqlite3.Error as exc:
    print(f"SQLite verification error for {db_path}: {exc}", file=sys.stderr)
    sys.exit(1)
finally:
    if conn is not None:
        try:
            conn.close()
        except Exception:
            pass
PY
}

# Bind each offline database copy to its original signed audit head. Never re-sign.
audit_snapshot_head() {
  local interpreter="${VENV_DIR:-${INSTALL_DIR}/venv}/bin/python"
  if [[ ! -x "${interpreter}" ]]; then interpreter=python3; fi
  "${interpreter}" -I - "$1" "$2" "$3" "${CONFIG_PATH%/*}/audit_key.pem" <<'PY'
import os, sqlite3, stat, sys, tempfile
from pathlib import Path

db, source, target, key = map(Path, sys.argv[1:])
def read_regular(path, limit):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > limit:
            sys.exit("Unsafe audit snapshot input")
        return f.read(limit + 1)

with sqlite3.connect(db.resolve().as_uri() + "?immutable=1", uri=True) as conn:
    columns = {r[1] for r in conn.execute("PRAGMA table_info(audit_log)")}
    row = None
    if "hash_version" in columns:
        row = conn.execute("SELECT id, entry_hash, hash_version FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
        seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='audit_log'").fetchone()
        if (seq[0] if seq else 0) != (row[0] if row else 0):
            sys.exit("Audit sequence mismatch")
    if row and row[2] not in (1, 2):
        sys.exit("Unknown audit record version")

head = None
if row and row[2] == 2:
    from cryptography.hazmat.primitives.serialization import load_pem_private_key
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    signer = load_pem_private_key(read_regular(key, 4096), password=None)
    if not isinstance(signer, Ed25519PrivateKey):
        sys.exit("Expected Ed25519 audit key")
    head = read_regular(source, 128)
    signer.public_key().verify(bytes.fromhex(head.decode("ascii")),
                               f"FossilSafe/head/v2:{row[0]}:{row[1]}".encode())
elif os.path.lexists(source):
    sys.exit("Unexpected checkpoint for empty or legacy audit history")

if source != target:
    if head is None:
        # A first v2 append during upgrade may have created a new checkpoint.
        # Rollback has already preserved that file in the pre-rollback directory.
        if os.path.lexists(target):
            read_regular(target, 128)
            target.unlink()
    else:
        fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".audit-restore-")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(head)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp, target)
        finally:
            Path(tmp).unlink(missing_ok=True)
    directory = os.open(target.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
PY
}

backup_existing_install() {
  local timestamp
  timestamp="$(date -u +"%Y%m%d%H%M%S")"
  if [[ -f "${CONFIG_PATH}" ]]; then
    cp -a "${CONFIG_PATH}" "${CONFIG_PATH}.bak.${timestamp}"
    chown "root:${SERVICE_USER}" "${CONFIG_PATH}.bak.${timestamp}" >/dev/null 2>&1 || true
    chmod 0640 "${CONFIG_PATH}.bak.${timestamp}" >/dev/null 2>&1 || true
    ok "Backed up config to ${CONFIG_PATH}.bak.${timestamp}"
  fi
  if [[ -f "${DB_PATH}" ]]; then
    if ! DB_SRC="${DB_PATH}" DB_DST="${DB_PATH}.bak.${timestamp}" python3 - <<'PY'
import os
import sqlite3
import sys

src = None
dst = None
try:
    src = sqlite3.connect(os.environ["DB_SRC"], timeout=10.0)
    dst = sqlite3.connect(os.environ["DB_DST"])
    with dst:
        src.backup(dst)
    dst.execute("PRAGMA journal_mode=DELETE")
    integrity = dst.execute("PRAGMA integrity_check").fetchone()
    if not integrity or integrity[0] != "ok":
        print(f"Backup integrity check failed: {integrity}", file=sys.stderr)
        sys.exit(1)
except Exception as exc:
    print(f"Database backup failed: {exc}", file=sys.stderr)
    sys.exit(1)
finally:
    for conn in (dst, src):
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
PY
    then
      rm -f "${DB_PATH}.bak.${timestamp}"
      fail "Consistent SQLite backup failed for ${DB_PATH}; aborting without modifying live installation."
    fi
    if ! verify_sqlite_snapshot "${DB_PATH}.bak.${timestamp}"; then
      rm -f "${DB_PATH}.bak.${timestamp}"
      fail "Backed-up SQLite database failed integrity/schema verification; aborting without modifying live installation."
    fi
    chown "${SERVICE_USER}:${SERVICE_USER}" "${DB_PATH}.bak.${timestamp}" >/dev/null 2>&1 || true
    chmod 0640 "${DB_PATH}.bak.${timestamp}" >/dev/null 2>&1 || true
    ok "Backed up database to ${DB_PATH}.bak.${timestamp}"
  fi

  if [[ "${INSTALL_MODE}" == "upgrade" ]]; then
    UPGRADE_SNAPSHOT_DIR="${BACKUP_BASE_DIR}/upgrade-${timestamp}-$$"
    install -d -m 0700 "${UPGRADE_SNAPSHOT_DIR}"
    if [[ -f "${CONFIG_PATH}" ]]; then
      cp -a "${CONFIG_PATH}" "${UPGRADE_SNAPSHOT_DIR}/config.json"
    fi
    if [[ -f "${STATE_PATH}" ]]; then
      cp -a "${STATE_PATH}" "${UPGRADE_SNAPSHOT_DIR}/state.json"
    fi
    if [[ -f "${CREDENTIAL_KEY_PATH}" ]]; then
      cp -a "${CREDENTIAL_KEY_PATH}" "${UPGRADE_SNAPSHOT_DIR}/credential_key.bin"
    fi
    if [[ -f "${DATA_DIR}/.flask_secret" ]]; then
      cp -a "${DATA_DIR}/.flask_secret" "${UPGRADE_SNAPSHOT_DIR}/.flask_secret"
    fi
    if [[ -d "${CERT_DIR}" ]]; then
      cp -a "${CERT_DIR}" "${UPGRADE_SNAPSHOT_DIR}/certs"
    fi
    if [[ -f "${DB_PATH}" ]]; then
      cp -a "${DB_PATH}.bak.${timestamp}" "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db"
      if ! audit_snapshot_head "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db" "${DB_PATH}.audit-head" "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db.audit-head"; then
        fail "Cannot verify the original audit checkpoint. Preserve the audit key, database and checkpoint."
      fi
      : > "${UPGRADE_SNAPSHOT_DIR}/db-expected"
      DB_SNAP="${UPGRADE_SNAPSHOT_DIR}/lto_backup.db" DB_TABLES_OUT="${UPGRADE_SNAPSHOT_DIR}/db-schema-tables.txt" python3 - <<'PY'
import os, sqlite3, urllib.parse
db_path = os.environ["DB_SNAP"]
out_path = os.environ["DB_TABLES_OUT"]
uri = f"file:{urllib.parse.quote(os.path.abspath(db_path), safe='/')}?immutable=1"
conn = sqlite3.connect(uri, uri=True, timeout=5.0)
try:
    tables = sorted(
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
    )
finally:
    conn.close()
with open(out_path, "w", encoding="utf-8") as handle:
    for name in tables:
        handle.write(f"{name}\n")
PY
    fi
    mkdir -p "${UPGRADE_SNAPSHOT_DIR}/install_dir"
    local item
    for item in backend frontend packaging scripts venv gunicorn.conf.py requirements.txt fsafe-cli.py LICENSE THIRD_PARTY_NOTICES.md SBOM.cdx.json RELEASE_MANIFEST.json DEPENDENCY_INVENTORY.json; do
      if [[ -e "${INSTALL_DIR}/${item}" ]]; then
        cp -a "${INSTALL_DIR}/${item}" "${UPGRADE_SNAPSHOT_DIR}/install_dir/"
      fi
    done
    if [[ -d "${WEB_ROOT}" ]]; then
      cp -a "${WEB_ROOT}" "${UPGRADE_SNAPSHOT_DIR}/web_root"
    fi
    if [[ -f "${SYSTEMD_UNIT_DIR}/${SERVICE_NAME}" ]]; then
      cp -a "${SYSTEMD_UNIT_DIR}/${SERVICE_NAME}" "${UPGRADE_SNAPSHOT_DIR}/${SERVICE_NAME}"
    fi
    if [[ -f "${NGINX_SITES_AVAILABLE}/fossilsafe.conf" ]]; then
      cp -a "${NGINX_SITES_AVAILABLE}/fossilsafe.conf" "${UPGRADE_SNAPSHOT_DIR}/nginx-fossilsafe.conf"
    fi
    if [[ -e "${NGINX_SITES_ENABLED}/fossilsafe.conf" || -L "${NGINX_SITES_ENABLED}/fossilsafe.conf" ]]; then
      : > "${UPGRADE_SNAPSHOT_DIR}/nginx-enabled"
    fi
    if [[ -n "${SUDOERS_PATH:-}" && -f "${SUDOERS_PATH}" ]]; then
      cp -a "${SUDOERS_PATH}" "${UPGRADE_SNAPSHOT_DIR}/sudoers-fossilsafe"
    fi
    if [[ -f "/usr/local/libexec/fossilsafe-priv" ]]; then
      cp -a "/usr/local/libexec/fossilsafe-priv" "${UPGRADE_SNAPSHOT_DIR}/fossilsafe-priv"
    fi
    ok "Created full upgrade snapshot at ${UPGRADE_SNAPSHOT_DIR}"
  fi
}

check_service_inactive() {
  local unit="$1"
  local state=""
  local rc=0
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "missing-systemctl"
    return 1
  fi
  state="$(systemctl is-active "${unit}" 2>/dev/null)" || rc=$?
  state="${state//$'\r'/}"
  state="${state//$'\n'/}"
  if [[ "${rc}" -eq 3 && ( "${state}" == "inactive" || "${state}" == "failed" ) ]]; then
    echo "${state}"
    return 0
  fi
  echo "${state:-error}(rc=${rc})"
  return 1
}

check_service_active() {
  local unit="$1"
  local state=""
  local rc=0
  if ! command -v systemctl >/dev/null 2>&1; then
    echo "missing-systemctl"
    return 1
  fi
  state="$(systemctl is-active "${unit}" 2>/dev/null)" || rc=$?
  state="${state//$'\r'/}"
  state="${state//$'\n'/}"
  if [[ "${rc}" -eq 0 && "${state}" == "active" ]]; then
    echo "${state}"
    return 0
  fi
  echo "${state:-error}(rc=${rc})"
  return 1
}

restore_stopped_service_on_abort() {
  if [[ "${SERVICE_STOPPED_FOR_UPGRADE}" -ne 1 || "${UPGRADE_IN_PROGRESS}" -eq 1 ]]; then
    return 0
  fi
  SERVICE_STOPPED_FOR_UPGRADE=0
  set +e
  if [[ "${SERVICE_WAS_ACTIVE_BEFORE_UPGRADE}" -eq 1 && "${HAVE_SYSTEMD}" -eq 1 && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
    warn "Upgrade aborted before modification; restoring previously running ${SERVICE_NAME}..."
    if ! systemctl start "${SERVICE_NAME}"; then
      err "Failed to restart ${SERVICE_NAME} after aborted upgrade."
      err "Recovery action: inspect 'sudo systemctl status ${SERVICE_NAME}' and 'sudo journalctl -u ${SERVICE_NAME} -n 100', then start manually with 'sudo systemctl start ${SERVICE_NAME}'."
      return 1
    fi
    if ! check_service_active "${SERVICE_NAME}" >/dev/null 2>&1; then
      err "${SERVICE_NAME} is not active after restart attempt following aborted upgrade."
      err "Recovery action: inspect 'sudo journalctl -u ${SERVICE_NAME} -n 100' and run 'sudo systemctl start ${SERVICE_NAME}'."
      return 1
    fi
    if ! wait_for_url "http://127.0.0.1:${BACKEND_PORT}/api/healthz" "Restored backend" 20; then
      err "${SERVICE_NAME} restarted after aborted upgrade, but health check http://127.0.0.1:${BACKEND_PORT}/api/healthz failed."
      err "Recovery action: inspect 'sudo journalctl -u ${SERVICE_NAME} -n 100' and verify /etc/fossilsafe/config.json and ${DB_PATH}."
      return 1
    fi
    ok "Restored previously running ${SERVICE_NAME} after aborted upgrade."
  fi
  return 0
}

rollback_upgrade() {
  if [[ "${UPGRADE_IN_PROGRESS}" -ne 1 || -z "${UPGRADE_SNAPSHOT_DIR}" || ! -d "${UPGRADE_SNAPSHOT_DIR}" ]]; then
    return 0
  fi
  UPGRADE_IN_PROGRESS=0
  set +e
  local rollback_errors=()
  rollback_record_error() {
    rollback_errors+=("$1")
    err "Rollback error: $1"
  }
  rollback_abort_with_guidance() {
    local restart_state="${1:-not_attempted}"
    err "INCOMPLETE ROLLBACK: ${#rollback_errors[@]} error(s) occurred while restoring from ${UPGRADE_SNAPSHOT_DIR}."
    err "Recovery snapshot preserved at: ${UPGRADE_SNAPSHOT_DIR}"
    case "${restart_state}" in
      daemon_reload_failed)
        err "Service restart state: NOT attempted (systemctl daemon-reload failed; neither ${SERVICE_NAME} nor nginx was restarted). Manual recovery required:"
        ;;
      backend_restart_failed)
        err "Service restart state: ${SERVICE_NAME} restart failed or is not active; nginx was NOT restarted. Manual recovery required:"
        ;;
      backend_unhealthy)
        err "Service restart state: ${SERVICE_NAME} was restarted and is active, but failed health verification at http://127.0.0.1:${BACKEND_PORT}/api/healthz; nginx was NOT restarted. Manual recovery required:"
        ;;
      nginx_restart_failed)
        err "Service restart state: ${SERVICE_NAME} was restarted and passed health verification, but nginx failed to restart or become active. Manual recovery required:"
        ;;
      *)
        err "Service restart state: NOT attempted (services were NOT restarted due to rollback errors). Manual recovery required:"
        ;;
    esac
    err "  1. Stop services cleanly: sudo systemctl stop ${SERVICE_NAME} nginx"
    err "  2. Restore files from snapshot: ${UPGRADE_SNAPSHOT_DIR} (config.json, lto_backup.db, credential_key.bin, certs/, install_dir/)"
    err "  3. Only replace ${DB_PATH} (and remove ${DB_PATH}-wal/${DB_PATH}-shm) after verifying: sqlite3 ${UPGRADE_SNAPSHOT_DIR}/lto_backup.db 'PRAGMA integrity_check;'"
    err "  4. Verify permissions (0600 on keys/secrets/state, 0640 on ${DB_PATH} and ${CONFIG_PATH}, 0750 on ${DATA_DIR}, 0700 on ${CERT_DIR})"
    err "  5. Inspect service logs before restarting: sudo journalctl -u ${SERVICE_NAME} -n 120"
  }

  warn "Upgrade failed; rolling back from ${UPGRADE_SNAPSHOT_DIR}..."
  if [[ -n "${STAGED_VENV_DIR}" && -d "${STAGED_VENV_DIR}" ]]; then
    if ! rm -rf "${STAGED_VENV_DIR}" >/dev/null 2>&1; then
      rollback_record_error "Failed to remove temporary staged virtualenv at ${STAGED_VENV_DIR}."
    fi
  fi
  if [[ "${HAVE_SYSTEMD}" -eq 1 && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
    systemctl stop "${SERVICE_NAME}" >/dev/null 2>&1 || true
    local svc_state=""
    svc_state="$(check_service_inactive "${SERVICE_NAME}")"
    if [[ $? -ne 0 ]]; then
      if [[ "${svc_state}" == active* || "${svc_state}" == activating* || "${svc_state}" == deactivating* || "${svc_state}" == reloading* ]]; then
        warn "${SERVICE_NAME} remained active during rollback (${svc_state}); sending SIGKILL before restoring files."
        systemctl kill -s SIGKILL "${SERVICE_NAME}" >/dev/null 2>&1 || true
      fi
      svc_state="$(check_service_inactive "${SERVICE_NAME}")"
      if [[ $? -ne 0 ]]; then
        rollback_record_error "Could not positively confirm ${SERVICE_NAME} stopped before rollback (state: ${svc_state}); aborting without modifying application or database files."
        rollback_abort_with_guidance "not_attempted"
        return 1
      fi
    fi
  fi

  local db_expected=0
  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/db-expected" || -e "${DB_PATH}" || -L "${DB_PATH}" || -e "${DB_PATH}-wal" || -L "${DB_PATH}-wal" || -e "${DB_PATH}-shm" || -L "${DB_PATH}-shm" ]]; then
    db_expected=1
  fi
  if [[ "${db_expected}" -eq 1 && ! -f "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db" ]]; then
    rollback_record_error "Expected SQLite snapshot missing at ${UPGRADE_SNAPSHOT_DIR}/lto_backup.db; existing application, database, and WAL/SHM files were preserved."
    rollback_abort_with_guidance "not_attempted"
    return 1
  fi
  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db" ]]; then
    local precheck_err=""
    if ! precheck_err="$(verify_sqlite_snapshot "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db" "${UPGRADE_SNAPSHOT_DIR}/db-schema-tables.txt" 2>&1)"; then
      rollback_record_error "Rollback SQLite snapshot failed integrity/schema check (${precheck_err}); existing application, database, and WAL/SHM files were preserved."
      rollback_abort_with_guidance "not_attempted"
      return 1
    fi
  fi

  if [[ -d "${UPGRADE_SNAPSHOT_DIR}/install_dir" ]]; then
    local item
    for item in backend frontend packaging scripts venv gunicorn.conf.py requirements.txt fsafe-cli.py LICENSE THIRD_PARTY_NOTICES.md SBOM.cdx.json RELEASE_MANIFEST.json DEPENDENCY_INVENTORY.json; do
      if ! rm -rf "${INSTALL_DIR:?}/${item}"; then
        rollback_record_error "Failed to clear ${INSTALL_DIR}/${item} during rollback."
      fi
      if [[ -e "${UPGRADE_SNAPSHOT_DIR}/install_dir/${item}" ]]; then
        if ! cp -a "${UPGRADE_SNAPSHOT_DIR}/install_dir/${item}" "${INSTALL_DIR}/"; then
          rollback_record_error "Failed to restore ${INSTALL_DIR}/${item} from snapshot."
        fi
      fi
    done
  fi
  if [[ -d "${UPGRADE_SNAPSHOT_DIR}/web_root" ]]; then
    if ! mkdir -p "${WEB_ROOT}" || ! rm -rf "${WEB_ROOT:?}/"* || ! cp -a "${UPGRADE_SNAPSHOT_DIR}/web_root/." "${WEB_ROOT}/"; then
      rollback_record_error "Failed to restore web UI root at ${WEB_ROOT}."
    fi
  fi
  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/config.json" ]]; then
    if ! cp -a "${UPGRADE_SNAPSHOT_DIR}/config.json" "${CONFIG_PATH}"; then
      rollback_record_error "Failed to restore ${CONFIG_PATH}."
    fi
  fi
  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/state.json" ]]; then
    if ! cp -a "${UPGRADE_SNAPSHOT_DIR}/state.json" "${STATE_PATH}"; then
      rollback_record_error "Failed to restore ${STATE_PATH}."
    fi
  fi
  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/credential_key.bin" ]]; then
    if ! mkdir -p "$(dirname "${CREDENTIAL_KEY_PATH}")" || ! cp -a "${UPGRADE_SNAPSHOT_DIR}/credential_key.bin" "${CREDENTIAL_KEY_PATH}"; then
      rollback_record_error "Failed to restore credential key at ${CREDENTIAL_KEY_PATH}."
    fi
  fi
  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/.flask_secret" ]]; then
    if ! cp -a "${UPGRADE_SNAPSHOT_DIR}/.flask_secret" "${DATA_DIR}/.flask_secret"; then
      rollback_record_error "Failed to restore Flask secret at ${DATA_DIR}/.flask_secret."
    fi
  fi
  if [[ -d "${UPGRADE_SNAPSHOT_DIR}/certs" ]]; then
    if ! rm -rf "${CERT_DIR}" || ! mkdir -p "$(dirname "${CERT_DIR}")" || ! cp -a "${UPGRADE_SNAPSHOT_DIR}/certs" "${CERT_DIR}"; then
      rollback_record_error "Failed to restore TLS certificates at ${CERT_DIR}."
    fi
  fi
  local db_restored_ok=1
  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db" ]]; then
    local db_stage="${DB_PATH}.rollback.staging.$$"
    local stage_verify_err=""
    if ! mkdir -p "$(dirname "${DB_PATH}")" || ! cp -a "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db" "${db_stage}"; then
      rm -f "${db_stage}" >/dev/null 2>&1 || true
      db_restored_ok=0
      rollback_record_error "Failed to stage SQLite database backup for ${DB_PATH}; existing database and WAL/SHM files were preserved."
    elif ! stage_verify_err="$(verify_sqlite_snapshot "${db_stage}" "${UPGRADE_SNAPSHOT_DIR}/db-schema-tables.txt" 2>&1)"; then
      rm -f "${db_stage}" >/dev/null 2>&1 || true
      db_restored_ok=0
      rollback_record_error "Staged rollback SQLite database failed integrity/schema check (${stage_verify_err}); existing database and WAL/SHM files were preserved."
    elif ! audit_snapshot_head "${db_stage}" "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db.audit-head" "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db.audit-head"; then
      rm -f "${db_stage}"
      db_restored_ok=0
      rollback_record_error "Audit snapshot verification failed. Preserved live database and checkpoint."
    else
      local db_pre_dir="${UPGRADE_SNAPSHOT_DIR}/pre-rollback-db.$$"
      local pre_backup_ok=1
      local sidecar=""
      if [[ -e "${DB_PATH}" || -L "${DB_PATH}" || -e "${DB_PATH}-wal" || -L "${DB_PATH}-wal" || -e "${DB_PATH}-shm" || -L "${DB_PATH}-shm" || -e "${DB_PATH}.audit-head" || -L "${DB_PATH}.audit-head" ]]; then
        if ! install -d -m 0700 "${db_pre_dir}" >/dev/null 2>&1; then
          pre_backup_ok=0
        else
          for sidecar in "" "-wal" "-shm" ".audit-head"; do
            if [[ -e "${DB_PATH}${sidecar}" || -L "${DB_PATH}${sidecar}" ]]; then
              if ! cp -a "${DB_PATH}${sidecar}" "${db_pre_dir}/$(basename "${DB_PATH}${sidecar}")" >/dev/null 2>&1; then
                pre_backup_ok=0
                break
              fi
            fi
          done
        fi
      fi

      if [[ "${pre_backup_ok}" -ne 1 ]]; then
        rm -f "${db_stage}" >/dev/null 2>&1 || true
        db_restored_ok=0
        rollback_record_error "Failed to preserve pre-rollback SQLite state for ${DB_PATH}; aborted database replacement."
      else
        local wal_cleanup_ok=1
        local wal_ext=""
        for wal_ext in "-wal" "-shm"; do
          if [[ -e "${DB_PATH}${wal_ext}" || -L "${DB_PATH}${wal_ext}" ]]; then
            if ! rm -f "${DB_PATH}${wal_ext}" >/dev/null 2>&1; then
              wal_cleanup_ok=0
            fi
          fi
          if [[ -e "${DB_PATH}${wal_ext}" || -L "${DB_PATH}${wal_ext}" ]]; then
            wal_cleanup_ok=0
          fi
        done

        if [[ "${wal_cleanup_ok}" -ne 1 ]]; then
          for wal_ext in "-wal" "-shm"; do
            local preserved_sidecar="${db_pre_dir}/$(basename "${DB_PATH}${wal_ext}")"
            if [[ -e "${preserved_sidecar}" && ! -e "${DB_PATH}${wal_ext}" && ! -L "${DB_PATH}${wal_ext}" ]]; then
              cp -a "${preserved_sidecar}" "${DB_PATH}${wal_ext}" >/dev/null 2>&1 || true
            fi
          done
          rm -f "${db_stage}" >/dev/null 2>&1 || true
          db_restored_ok=0
          rollback_record_error "Failed to remove SQLite WAL/SHM sidecar files (${DB_PATH}-wal/${DB_PATH}-shm); aborted database replacement before reopening to prevent stale WAL replay. Recoverable database state preserved."
        elif [[ -e "${DB_PATH}-wal" || -L "${DB_PATH}-wal" || -e "${DB_PATH}-shm" || -L "${DB_PATH}-shm" ]]; then
          for wal_ext in "-wal" "-shm"; do
            local preserved_sidecar="${db_pre_dir}/$(basename "${DB_PATH}${wal_ext}")"
            if [[ -e "${preserved_sidecar}" && ! -e "${DB_PATH}${wal_ext}" && ! -L "${DB_PATH}${wal_ext}" ]]; then
              cp -a "${preserved_sidecar}" "${DB_PATH}${wal_ext}" >/dev/null 2>&1 || true
            fi
          done
          rm -f "${db_stage}" >/dev/null 2>&1 || true
          db_restored_ok=0
          rollback_record_error "SQLite WAL/SHM sidecar files still present before replacement; aborted to prevent stale WAL replay. Recoverable database preserved at ${db_pre_dir}."
        elif ! mv -f "${db_stage}" "${DB_PATH}"; then
          local restore_ok=1
          local wal_ext=""
          for wal_ext in "" "-wal" "-shm"; do
            local preserved_file="${db_pre_dir}/$(basename "${DB_PATH}${wal_ext}")"
            if [[ -e "${preserved_file}" || -L "${preserved_file}" ]]; then
              if ! cp -a "${preserved_file}" "${DB_PATH}${wal_ext}" >/dev/null 2>&1; then
                restore_ok=0
              fi
            fi
          done
          rm -f "${db_stage}" >/dev/null 2>&1 || true
          db_restored_ok=0
          if [[ "${restore_ok}" -eq 1 ]]; then
            rollback_record_error "Failed to replace SQLite database at ${DB_PATH}; restored pre-rollback database and WAL/SHM sidecars from ${db_pre_dir} (service restart gated)."
          else
            rollback_record_error "Failed to replace SQLite database at ${DB_PATH} and could not restore all live sidecars; manually inspect/restore from ${db_pre_dir} (or snapshot ${UPGRADE_SNAPSHOT_DIR}/lto_backup.db) before starting services."
          fi
        elif [[ -e "${DB_PATH}-wal" || -L "${DB_PATH}-wal" || -e "${DB_PATH}-shm" || -L "${DB_PATH}-shm" ]]; then
          local restore_ok=1
          local wal_ext=""
          for wal_ext in "" "-wal" "-shm"; do
            local preserved_file="${db_pre_dir}/$(basename "${DB_PATH}${wal_ext}")"
            if [[ -e "${preserved_file}" || -L "${preserved_file}" ]]; then
              if ! cp -a "${preserved_file}" "${DB_PATH}${wal_ext}" >/dev/null 2>&1; then
                restore_ok=0
              fi
            fi
          done
          db_restored_ok=0
          if [[ "${restore_ok}" -eq 1 ]]; then
            rollback_record_error "SQLite WAL/SHM sidecar reappeared during replacement at ${DB_PATH}; restored pre-rollback database and WAL/SHM from ${db_pre_dir} before reopening (service restart gated)."
          else
            rollback_record_error "SQLite WAL/SHM sidecar reappeared during replacement at ${DB_PATH}; manually restore consistent database and WAL/SHM from ${db_pre_dir} before starting services."
          fi
        else
          local post_verify_err=""
          if ! post_verify_err="$(verify_sqlite_snapshot "${DB_PATH}" "${UPGRADE_SNAPSHOT_DIR}/db-schema-tables.txt" 2>&1)"; then
            local restore_ok=1
            local wal_ext=""
            for wal_ext in "" "-wal" "-shm"; do
              local preserved_file="${db_pre_dir}/$(basename "${DB_PATH}${wal_ext}")"
              if [[ -e "${preserved_file}" || -L "${preserved_file}" ]]; then
                if ! cp -a "${preserved_file}" "${DB_PATH}${wal_ext}" >/dev/null 2>&1; then
                  restore_ok=0
                fi
              fi
            done
            db_restored_ok=0
            if [[ "${restore_ok}" -eq 1 ]]; then
              rollback_record_error "Rolled-back SQLite database verification failed for ${DB_PATH} (${post_verify_err}); restored pre-rollback database and WAL/SHM from ${db_pre_dir} (service restart gated)."
            else
              rollback_record_error "Rolled-back SQLite database verification failed for ${DB_PATH} (${post_verify_err}); manually inspect/restore from ${db_pre_dir} or ${UPGRADE_SNAPSHOT_DIR}/lto_backup.db before starting services."
            fi
          elif ! audit_snapshot_head "${DB_PATH}" "${UPGRADE_SNAPSHOT_DIR}/lto_backup.db.audit-head" "${DB_PATH}.audit-head" ||
               ! audit_snapshot_head "${DB_PATH}" "${DB_PATH}.audit-head" "${DB_PATH}.audit-head"; then
            db_restored_ok=0
            rollback_record_error "Audit checkpoint restore failed. Preserve ${db_pre_dir} and the upgrade snapshot. Do not start services."
          elif [[ -f "${db_pre_dir}/$(basename "${DB_PATH}").audit-head" ]]; then
            warn "Preserved pre-rollback audit history and checkpoint in ${db_pre_dir}."
          else
            rm -rf "${db_pre_dir}" >/dev/null 2>&1 || true
          fi
        fi
      fi
    fi
  fi

  if ! chown -R "${SERVICE_USER}:${SERVICE_USER}" "${DATA_DIR}" >/dev/null 2>&1 || ! chmod 0750 "${DATA_DIR}" >/dev/null 2>&1; then
    rollback_record_error "Failed to set ownership/permissions on ${DATA_DIR}."
  fi
  if [[ "${db_restored_ok}" -eq 1 && -f "${DB_PATH}" ]]; then
    if [[ -f "${DB_PATH}.audit-head" ]] && ! chown "${SERVICE_USER}:${SERVICE_USER}" "${DB_PATH}.audit-head"; then
      rollback_record_error "Failed to restore audit checkpoint ownership."
    fi
    if ! chown "${SERVICE_USER}:${SERVICE_USER}" "${DB_PATH}" >/dev/null 2>&1 || ! chmod 0640 "${DB_PATH}" >/dev/null 2>&1; then
      rollback_record_error "Failed to set ownership/permissions on ${DB_PATH}."
    fi
  fi
  if [[ -f "${CONFIG_PATH}" ]]; then
    if ! chown "root:${SERVICE_USER}" "${CONFIG_PATH}" >/dev/null 2>&1 || ! chmod 0640 "${CONFIG_PATH}" >/dev/null 2>&1; then
      rollback_record_error "Failed to set ownership/permissions on ${CONFIG_PATH}."
    fi
  fi
  if [[ -f "${STATE_PATH}" ]]; then
    if ! chown "${SERVICE_USER}:${SERVICE_USER}" "${STATE_PATH}" >/dev/null 2>&1 || ! chmod 0600 "${STATE_PATH}" >/dev/null 2>&1; then
      rollback_record_error "Failed to set ownership/permissions on ${STATE_PATH}."
    fi
  fi
  if [[ -f "${CREDENTIAL_KEY_PATH}" ]]; then
    if ! chown "${SERVICE_USER}:${SERVICE_USER}" "${CREDENTIAL_KEY_PATH}" >/dev/null 2>&1 || ! chmod 0600 "${CREDENTIAL_KEY_PATH}" >/dev/null 2>&1; then
      rollback_record_error "Failed to set ownership/permissions on ${CREDENTIAL_KEY_PATH}."
    fi
  fi
  if [[ -f "${DATA_DIR}/.flask_secret" ]]; then
    if ! chown "${SERVICE_USER}:${SERVICE_USER}" "${DATA_DIR}/.flask_secret" >/dev/null 2>&1 || ! chmod 0600 "${DATA_DIR}/.flask_secret" >/dev/null 2>&1; then
      rollback_record_error "Failed to set ownership/permissions on ${DATA_DIR}/.flask_secret."
    fi
  fi
  if [[ -n "${SUDOERS_PATH:-}" && -f "${UPGRADE_SNAPSHOT_DIR}/sudoers-fossilsafe" ]]; then
    if ! cp -a "${UPGRADE_SNAPSHOT_DIR}/sudoers-fossilsafe" "${SUDOERS_PATH}" || ! chmod 0440 "${SUDOERS_PATH}"; then
      rollback_record_error "Failed to restore ${SUDOERS_PATH} from snapshot."
    fi
  fi
  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/fossilsafe-priv" ]]; then
    if ! mkdir -p /usr/local/libexec || ! cp -a "${UPGRADE_SNAPSHOT_DIR}/fossilsafe-priv" /usr/local/libexec/fossilsafe-priv || ! chown root:root /usr/local/libexec/fossilsafe-priv || ! chmod 0755 /usr/local/libexec/fossilsafe-priv; then
      rollback_record_error "Failed to restore /usr/local/libexec/fossilsafe-priv from snapshot."
    fi
  fi
  if [[ -d "${CERT_DIR}" ]]; then
    if ! chown -R root:root "${CERT_DIR}" >/dev/null 2>&1 || ! chmod 0700 "${CERT_DIR}" >/dev/null 2>&1; then
      rollback_record_error "Failed to set ownership/permissions on ${CERT_DIR}."
    fi
    if ! find "${CERT_DIR}" -maxdepth 1 -type f -name '*.key' -exec chmod 0600 {} \; >/dev/null 2>&1; then
      rollback_record_error "Failed to set 0600 permissions on private key(s) in ${CERT_DIR}."
    fi
    if ! find "${CERT_DIR}" -maxdepth 1 -type f -name '*.crt' -exec chmod 0644 {} \; >/dev/null 2>&1; then
      rollback_record_error "Failed to set 0644 permissions on certificate(s) in ${CERT_DIR}."
    fi
  fi
  if [[ -d "${INSTALL_DIR}" ]]; then
    if ! chown -R "root:${SERVICE_USER}" "${INSTALL_DIR}" >/dev/null 2>&1 || ! chmod -R go-w,a+rX "${INSTALL_DIR}" >/dev/null 2>&1; then
      rollback_record_error "Failed to restore ownership/permissions on ${INSTALL_DIR}."
    fi
  fi

  if ! DB_RESTORED_OK="${db_restored_ok}" DATA_DIR="${DATA_DIR}" DB_PATH="${DB_PATH}" CONFIG_PATH="${CONFIG_PATH}" STATE_PATH="${STATE_PATH}" CREDENTIAL_KEY_PATH="${CREDENTIAL_KEY_PATH}" CERT_DIR="${CERT_DIR}" python3 - <<'PY' >/dev/null 2>&1
import os, pathlib, sys
checks = [
    (pathlib.Path(os.environ["DATA_DIR"]), 0o750),
    (pathlib.Path(os.environ["CONFIG_PATH"]), 0o640),
    (pathlib.Path(os.environ["STATE_PATH"]), 0o600),
    (pathlib.Path(os.environ["CREDENTIAL_KEY_PATH"]), 0o600),
    (pathlib.Path(os.environ["DATA_DIR"]) / ".flask_secret", 0o600),
]
if os.environ.get("DB_RESTORED_OK") == "1":
    checks.append((pathlib.Path(os.environ["DB_PATH"]), 0o640))
cert_dir = pathlib.Path(os.environ["CERT_DIR"])
if cert_dir.exists():
    checks.append((cert_dir, 0o700))
    for p in cert_dir.glob("*.key"):
        checks.append((p, 0o600))
    for p in cert_dir.glob("*.crt"):
        checks.append((p, 0o644))
for path, expected in checks:
    if path.exists() and (path.stat().st_mode & 0o777) != expected:
        sys.exit(1)
PY
  then
    rollback_record_error "Rolled-back file permission verification failed."
  fi

  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/${SERVICE_NAME}" ]]; then
    if ! cp -a "${UPGRADE_SNAPSHOT_DIR}/${SERVICE_NAME}" "${SYSTEMD_UNIT_DIR}/${SERVICE_NAME}"; then
      rollback_record_error "Failed to restore systemd unit ${SYSTEMD_UNIT_DIR}/${SERVICE_NAME}."
    fi
  fi
  if [[ -f "${UPGRADE_SNAPSHOT_DIR}/nginx-fossilsafe.conf" ]]; then
    if ! cp -a "${UPGRADE_SNAPSHOT_DIR}/nginx-fossilsafe.conf" "${NGINX_SITES_AVAILABLE}/fossilsafe.conf"; then
      rollback_record_error "Failed to restore nginx configuration."
    elif [[ -f "${UPGRADE_SNAPSHOT_DIR}/nginx-enabled" ]]; then
      if ! ln -sf "${NGINX_SITES_AVAILABLE}/fossilsafe.conf" "${NGINX_SITES_ENABLED}/fossilsafe.conf" >/dev/null 2>&1; then
        rollback_record_error "Failed to restore nginx enabled symlink."
      fi
    fi
  fi

  if [[ "${#rollback_errors[@]}" -gt 0 ]]; then
    rollback_abort_with_guidance "not_attempted"
    return 1
  fi

  if [[ "${HAVE_SYSTEMD}" -eq 1 && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
    if ! systemctl daemon-reload >/dev/null 2>&1; then
      rollback_record_error "systemctl daemon-reload failed during rollback; aborting service restarts."
      rollback_abort_with_guidance "daemon_reload_failed"
      return 1
    fi
    if ! systemctl restart "${SERVICE_NAME}" >/dev/null 2>&1; then
      rollback_record_error "Failed to restart ${SERVICE_NAME} after rollback; skipping nginx restart."
      rollback_abort_with_guidance "backend_restart_failed"
      return 1
    fi
    if ! check_service_active "${SERVICE_NAME}" >/dev/null 2>&1; then
      rollback_record_error "${SERVICE_NAME} is not active after rollback restart; skipping nginx restart."
      rollback_abort_with_guidance "backend_restart_failed"
      return 1
    fi
    if ! wait_for_url "http://127.0.0.1:${BACKEND_PORT}/api/healthz" "Rolled-back backend" 20; then
      rollback_record_error "Rolled-back backend health check failed at http://127.0.0.1:${BACKEND_PORT}/api/healthz; skipping nginx restart."
      rollback_abort_with_guidance "backend_unhealthy"
      return 1
    fi
    if [[ "${HEADLESS}" -eq 0 ]]; then
      if ! systemctl restart nginx >/dev/null 2>&1 || ! check_service_active nginx >/dev/null 2>&1; then
        rollback_record_error "Failed to restart nginx after rollback."
        rollback_abort_with_guidance "nginx_restart_failed"
        return 1
      fi
    fi
  fi

  warn "Rollback complete and verified. Previous installation state has been restored."
  return 0
}

purge_installation() {
  PURGE_PERFORMED=1
  info "Purging existing FossilSafe installation artifacts..."
  if [[ "${HAVE_SYSTEMD}" -eq 1 ]]; then
    systemctl stop fossilsafe.service >/dev/null 2>&1 || true
    systemctl disable fossilsafe.service >/dev/null 2>&1 || true
  fi

  # Abort purge rather than deleting recursively through an active LTFS or source mount.
  if [[ -r /proc/mounts ]]; then
    local _dev _mp _rest
    while read -r _dev _mp _rest; do
      case "${_mp}" in
        "${DATA_DIR}/mnt"|"${DATA_DIR}/mnt/"*|/mnt/ltfs|/mnt/ltfs/*|/mnt/fossilsafe|/mnt/fossilsafe/*)
          warn "Unmounting active mount before purge: ${_mp}"
          if ! umount -- "${_mp}"; then
            fail "Active mount ${_mp} could not be unmounted; aborting purge to protect mounted media."
          fi
          ;;
      esac
    done < /proc/mounts
  fi

  rm -f "${SYSTEMD_UNIT_DIR}/${SERVICE_NAME}"
  rm -f "${SUDOERS_PATH}"
  rm -f "/usr/local/libexec/fossilsafe-priv"
  rm -f "/etc/needrestart/conf.d/fossilsafe.conf"
  rm -f "/etc/logrotate.d/fossilsafe"
  rm -f "${BIN_DIR}/fossilsafe-rotate-key"
  rm -f "${BIN_DIR}/fsafe-cli"
  rm -f "${UDEV_RULES_FILE}"
  rm -f "${NGINX_SITES_AVAILABLE}/fossilsafe.conf"
  rm -f "${NGINX_SITES_ENABLED}/fossilsafe.conf"
  rm -rf "${WEB_ROOT}"
  rm -rf "${INSTALL_DIR}" /etc/fossilsafe /var/lib/fossilsafe

  if [[ "${HAVE_SYSTEMD}" -eq 1 ]]; then
    systemctl daemon-reload >/dev/null 2>&1 || true
  fi
  ok "Purge completed."
}

print_purge_warning() {
  err "!!! PURGE MODE WARNING !!!"
  err "This will stop fossilsafe.service and REMOVE the following paths:"
  err "  - ${INSTALL_DIR}"
  err "  - /etc/fossilsafe"
  err "  - /var/lib/fossilsafe"
  warn "This action is destructive. Back up configs/data before proceeding."
}

handle_port_conflict() {
  local port="$1"
  local label="$2"
  local -a pids
  local -a filtered_pids
  local -a fossilsafe_pids
  local -a foreign_pids
  local pid
  local cmdline
  local unit
  local foreign_pid
  local foreign_cmdline
  local foreign_unit

  mapfile -t pids < <(list_port_listeners "${port}")
  filtered_pids=()
  for pid in "${pids[@]}"; do
    if [[ -n "${pid}" && "${pid}" =~ ^[0-9]+$ && "${pid}" != "0" ]]; then
      append_unique filtered_pids "${pid}"
    fi
  done
  if [[ "${#filtered_pids[@]}" -eq 0 ]]; then
    return 0
  fi

  pids=("${filtered_pids[@]}")
  for pid in "${pids[@]}"; do
    if ! cmdline="$(pid_cmdline "${pid}")"; then
      continue
    fi
    unit="$(pid_unit "${pid}")"
    info "Port ${port} listener PID ${pid} (unit: ${unit:-unknown}) cmd: ${cmdline:-unknown}"
  done

  fossilsafe_pids=()
  foreign_pids=()
  for pid in "${pids[@]}"; do
    if ! pid_cmdline "${pid}" >/dev/null; then
      continue
    fi
    if [[ "${label}" == "backend" ]]; then
      if is_fossilsafe_process "${pid}"; then
        append_unique fossilsafe_pids "${pid}"
      else
        append_unique foreign_pids "${pid}"
      fi
    else
      if is_fossilsafe_ui_process "${pid}"; then
        append_unique fossilsafe_pids "${pid}"
      else
        append_unique foreign_pids "${pid}"
      fi
    fi
  done

  if [[ "${#foreign_pids[@]}" -gt 0 ]]; then
    foreign_pid="${foreign_pids[0]}"
    if ! foreign_cmdline="$(pid_cmdline "${foreign_pid}")"; then
      foreign_cmdline=""
    fi
    foreign_unit="$(pid_unit "${foreign_pid}")"
    err "Port ${port} in use by PID ${foreign_pid} (unit: ${foreign_unit:-unknown}) ${foreign_cmdline:-unknown}. Choose another port or stop it."
    return 1
  fi

  if [[ "${#fossilsafe_pids[@]}" -gt 0 ]]; then
    warn "Port ${port} already in use by FossilSafe ${label}."
    if [[ "${HAVE_SYSTEMD}" -eq 1 ]]; then
      if [[ "${label}" == "backend" ]]; then
        systemctl stop fossilsafe.service >/dev/null 2>&1 || true
      elif [[ "${label}" == "ui" ]]; then
        systemctl stop nginx >/dev/null 2>&1 || true
      fi
    fi
    stop_fossilsafe_pids "${label}" "${fossilsafe_pids[@]}"
  fi

  if ! wait_for_port_free "${port}" 10; then
    mapfile -t pids < <(list_port_listeners "${port}")
    foreign_pids=()
    for pid in "${pids[@]}"; do
      if [[ -z "${pid}" || ! "${pid}" =~ ^[0-9]+$ || "${pid}" == "0" ]]; then
        continue
      fi
      if ! pid_cmdline "${pid}" >/dev/null; then
        continue
      fi
      if [[ "${label}" == "backend" ]]; then
        if ! is_fossilsafe_process "${pid}"; then
          append_unique foreign_pids "${pid}"
        fi
      else
        if ! is_fossilsafe_ui_process "${pid}"; then
          append_unique foreign_pids "${pid}"
        fi
      fi
    done
    if [[ "${#foreign_pids[@]}" -gt 0 ]]; then
      foreign_pid="${foreign_pids[0]}"
      if ! foreign_cmdline="$(pid_cmdline "${foreign_pid}")"; then
        foreign_cmdline=""
      fi
      foreign_unit="$(pid_unit "${foreign_pid}")"
      err "Port ${port} still in use by PID ${foreign_pid} (unit: ${foreign_unit:-unknown}) ${foreign_cmdline:-unknown}."
      return 1
    fi
    warn "Port ${port} still owned by FossilSafe ${label}; continuing."
  fi
  return 0
}

print_hardware_box() {
  local header_width=86
  local header_inner=$((header_width - 2))
  local header_border
  local line
  header_border="$(repeat_char "${header_inner}" "${BOX_H}")"

  echo ""
  info "${COLOR_BOLD}Hardware detected${COLOR_RESET}"
  echo "${BOX_TL}${header_border}${BOX_TR}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Tape drives" "${BOX_V}" "${HW_TAPE_NODES}" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} SCSI generic" "${BOX_V}" "${HW_SG_NODES}" "${BOX_V}"
  printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Changer present" "${BOX_V}" "${HW_CHANGER_STATUS}" "${BOX_V}"
  if [[ -z "${HW_VENDOR_STRINGS}" || "${HW_VENDOR_STRINGS}" == "none" ]]; then
    printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Vendor strings" "${BOX_V}" "none" "${BOX_V}"
  else
    while IFS= read -r line; do
      if [[ -n "${line}" ]]; then
        printf "%s %-26s %s %-54s %s\n" "${BOX_V}" "${SYMBOL_INFO} Vendor strings" "${BOX_V}" "${line}" "${BOX_V}"
      fi
    done <<< "${HW_VENDOR_STRINGS}"
  fi
  echo "${BOX_BL}${header_border}${BOX_BR}"
}

detect_hardware() {
  local -a tape_nodes
  local -a sg_nodes
  local lsscsi_output
  local -a vendor_lines
  local changer_present="no"
  local changer_node=""
  local node
  local line
  local sg_inq_line
  local type
  local -a parts
  local sg_for_line

  lsscsi_output=""
  if command -v lsscsi >/dev/null 2>&1; then
    lsscsi_output="$(lsscsi -g 2>/dev/null || true)"
  fi

  if [[ -n "${lsscsi_output}" ]]; then
    while IFS= read -r line; do
      if [[ -z "${line}" ]]; then
        continue
      fi
      read -r -a parts <<< "${line}"
      type="${parts[1]:-}"
      if [[ "${type}" != "tape" && "${type}" != "mediumx" ]]; then
        continue
      fi
      sg_for_line=""
      for node in "${parts[@]}"; do
        if [[ "${node}" =~ ^/dev/(nst|st)[0-9]+$ ]]; then
          append_unique tape_nodes "${node}"
        fi
        if [[ "${node}" =~ ^/dev/sg[0-9]+$ ]]; then
          append_unique sg_nodes "${node}"
          if [[ -z "${sg_for_line}" ]]; then
            sg_for_line="${node}"
          fi
        fi
      done
      if [[ "${type}" == "mediumx" ]]; then
        changer_present="yes"
        if [[ -n "${sg_for_line}" ]]; then
          changer_node="${sg_for_line}"
        fi
      fi
    done <<< "${lsscsi_output}"
  else
    for node in /dev/nst[0-9]* /dev/st[0-9]*; do
      if [[ -e "${node}" && "${node}" =~ ^/dev/(nst|st)[0-9]+$ ]]; then
        append_unique tape_nodes "${node}"
      fi
    done

    if command -v mtx >/dev/null 2>&1; then
      for node in /dev/sg[0-9]*; do
        if [[ ! -e "${node}" ]]; then
          continue
        fi
        if command -v timeout >/dev/null 2>&1; then
          if timeout 2 mtx -f "${node}" status >/dev/null 2>&1; then
            changer_present="yes"
            changer_node="${node}"
            append_unique sg_nodes "${node}"
            break
          fi
        else
          if mtx -f "${node}" status >/dev/null 2>&1; then
            changer_present="yes"
            changer_node="${node}"
            append_unique sg_nodes "${node}"
            break
          fi
        fi
      done
    fi
  fi

  vendor_lines=()
  if command -v sg_inq >/dev/null 2>&1; then
    for node in "${sg_nodes[@]}"; do
      sg_inq_line="$(sg_inq "${node}" 2>/dev/null | awk -F: '
        /Vendor identification/ {vendor=$2}
        /Product identification/ {product=$2}
        END {
          gsub(/^[ \t]+|[ \t]+$/, "", vendor)
          gsub(/^[ \t]+|[ \t]+$/, "", product)
          if (vendor || product) {print vendor, product}
        }')"
      if [[ -n "${sg_inq_line}" ]]; then
        append_unique vendor_lines "${sg_inq_line}"
      fi
    done
  fi

  HW_TAPE_NODES="$(join_by ", " "${tape_nodes[@]}")"
  if [[ -z "${HW_TAPE_NODES}" ]]; then
    HW_TAPE_NODES="none"
  fi
  HW_SG_NODES="$(join_by ", " "${sg_nodes[@]}")"
  if [[ -z "${HW_SG_NODES}" ]]; then
    HW_SG_NODES="none"
  fi
  if [[ "${changer_present}" == "yes" ]]; then
    if [[ -n "${changer_node}" ]]; then
      HW_CHANGER_STATUS="yes (${changer_node})"
    else
      HW_CHANGER_STATUS="yes"
    fi
  else
    HW_CHANGER_STATUS="no"
  fi
  HW_VENDOR_STRINGS="$(join_by $'\n' "${vendor_lines[@]}")"
  if [[ -z "${HW_VENDOR_STRINGS}" ]]; then
    HW_VENDOR_STRINGS="none"
  fi
}

read_config_changer_path() {
  CONFIGURED_CHANGER_PATH="$(CONFIG_PATH="${CONFIG_PATH}" python3 - <<'PY'
import json
import os
import sys

path = os.environ.get("CONFIG_PATH")
if not path or not os.path.exists(path):
    sys.exit(0)
try:
    with open(path, "r") as handle:
        data = json.load(handle) or {}
    changer = data.get("changer_path")
    if isinstance(changer, str) and changer.strip():
        print(changer.strip())
except Exception:
    pass
PY
  )"
}

ensure_mtx_available() {
  local mtx_hint
  if command -v mtx >/dev/null 2>&1; then
    return 0
  fi
  if [[ -x /usr/sbin/mtx ]]; then
    return 0
  fi
  if [[ "${APT_UPDATED}" -eq 0 ]]; then
    apt-get update -y
    APT_UPDATED=1
  fi
  apt-get install -y mtx
  if command -v mtx >/dev/null 2>&1; then
    return 0
  fi
  if [[ -x /usr/sbin/mtx ]]; then
    return 0
  fi
  mtx_hint="/usr/sbin/mtx"
  fail "mtx not found; install package 'mtx' (binary at ${mtx_hint})."
}

check_fuse_requirements() {
  if [[ -e /dev/fuse ]]; then
    FUSE_DEVICE_STATUS="present"
  else
    FUSE_DEVICE_STATUS="missing"
    warn "/dev/fuse not found. Load the fuse kernel module (sudo modprobe fuse)."
  fi

  if command -v fusermount3 >/dev/null 2>&1; then
    FUSERMOUNT_STATUS="present"
  else
    FUSERMOUNT_STATUS="missing"
    warn "fusermount3 not found. Install fuse3 from Debian repos."
  fi
}

apt_package_available() {
  local pkg="$1"
  if apt-cache show "${pkg}" >/dev/null 2>&1; then
    return 0
  fi
  return 1
}

check_ltfs_tools() {
  local -a missing_tools
  local -a ltfs_packages
  local tool
  local pkg

  missing_tools=()
  for tool in mkltfs ltfs ltfsck; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
      missing_tools+=("${tool}")
    fi
  done

  if [[ "${#missing_tools[@]}" -eq 0 ]]; then
    LTFS_STATUS="ready"
    LTFS_MISSING_TOOLS=""
    ok "LTFS tools detected."
    return 0
  fi

  LTFS_MISSING_TOOLS="$(join_by ", " "${missing_tools[@]}")"
  warn "LTFS tools missing: ${LTFS_MISSING_TOOLS}"

  ltfs_packages=()
  for pkg in ltfs ltfs-tools; do
    if apt_package_available "${pkg}"; then
      ltfs_packages+=("${pkg}")
    fi
  done

  if [[ "${#ltfs_packages[@]}" -gt 0 ]]; then
    info "Attempting LTFS install via apt (${ltfs_packages[*]})..."
    apt-get install -y "${ltfs_packages[@]}"
  else
    warn "No LTFS packages found in apt repositories for this OS."
  fi

  missing_tools=()
  for tool in mkltfs ltfs ltfsck; do
    if ! command -v "${tool}" >/dev/null 2>&1; then
      missing_tools+=("${tool}")
    fi
  done

  if [[ "${#missing_tools[@]}" -eq 0 ]]; then
    LTFS_STATUS="ready"
    LTFS_MISSING_TOOLS=""
    ok "LTFS tools installed via apt."
    return 0
  fi

  LTFS_MISSING_TOOLS="$(join_by ", " "${missing_tools[@]}")"
  LTFS_STATUS="missing"
  return 1
}

print_ltfs_versions() {
  local tool
  for tool in mkltfs ltfs ltfsck; do
    if command -v "${tool}" >/dev/null 2>&1; then
      "${tool}" --version 2>/dev/null || "${tool}" -V 2>/dev/null || true
    fi
  done
}

build_ltfs_from_source() {
  local ltfs_repo="https://github.com/LinearTapeFileSystem/ltfs.git"
  local ltfs_ref="${FOSSILSAFE_LTFS_REF:-v2.4-stable}"
  local ltfs_dir="/opt/fossilsafe/third_party/ltfs-src"
  local ref_file="${ltfs_dir}/FOSSILSAFE_LTFS_REF.txt"
  local log_dir="${DATA_DIR}"
  local log_file="${log_dir}/ltfs-build.log"
  local install_prefix="/usr/local"
  local fuse_pkg=""
  local fuse_dev_pkg=""
  local icu_module=""
  local icu_line=""
  local icu_configure_ac=""
  local icu_libs=""
  local icu_cflags=""
  local icu_headers_found=0
  local -a missing_link_deps
  local -a missing_link_libs
  local -a build_deps
  local rc=0

  build_deps=(
    build-essential
    automake
    autoconf
    libtool
    libtool-bin
    pkg-config
    uuid-dev
    libxml2-dev
    libsnmp-dev
    libicu-dev
    icu-devtools
    libssl-dev
    libwrap0-dev
    libsensors-dev
    libpci-dev
    git
    ca-certificates
  )

  if apt_package_available "libfuse-dev"; then
    fuse_pkg="fuse"
    fuse_dev_pkg="libfuse-dev"
  elif pkg-config --exists fuse3 >/dev/null 2>&1; then
    fuse_pkg="fuse3"
    fuse_dev_pkg="libfuse3-dev"
  elif pkg-config --exists fuse >/dev/null 2>&1; then
    fuse_pkg="fuse"
    fuse_dev_pkg="libfuse-dev"
  elif apt_package_available "libfuse3-dev"; then
    fuse_pkg="fuse3"
    fuse_dev_pkg="libfuse3-dev"
  fi

  if [[ -n "${fuse_dev_pkg}" ]]; then
    build_deps+=("${fuse_pkg}" "${fuse_dev_pkg}")
  else
    warn "FUSE development headers not found in apt; LTFS build may fail."
  fi

  mkdir -p "${log_dir}"
  LTFS_BUILD_LOG="${log_file}"
  LTFS_REF_USED="${ltfs_ref}"
  LTFS_PREFIX="${install_prefix}"
  : > "${log_file}"
  info "Logging LTFS build output to ${log_file}"
  echo "LTFS ref: ${ltfs_ref}" >>"${log_file}"
  echo "LTFS prefix: ${install_prefix}" >>"${log_file}"

  set +e

  if [[ "${APT_UPDATED}" -eq 0 ]]; then
    apt-get update -y >>"${log_file}" 2>&1
    rc=$?
    if [[ "${rc}" -ne 0 ]]; then
      set -e
      return "${rc}"
    fi
    APT_UPDATED=1
  fi

  info "Installing LTFS build dependencies..."
  apt-get install -y "${build_deps[@]}" >>"${log_file}" 2>&1
  rc=$?
  if [[ "${rc}" -ne 0 ]]; then
    set -e
    return "${rc}"
  fi
  missing_link_deps=()
  missing_link_libs=(
    libwrap.so
    libsensors.so
    libpci.so
    libssl.so
    libcrypto.so
    libfuse.so
  )
  for libname in "${missing_link_libs[@]}"; do
    if ! find /usr/lib /usr/lib64 /lib /lib64 /usr/lib/x86_64-linux-gnu -name "${libname}" -print -quit 2>/dev/null | grep -q .; then
      case "${libname}" in
        libwrap.so)
          append_unique missing_link_deps "libwrap0-dev"
          ;;
        libsensors.so)
          append_unique missing_link_deps "libsensors-dev"
          ;;
        libpci.so)
          append_unique missing_link_deps "libpci-dev"
          ;;
        libssl.so|libcrypto.so)
          append_unique missing_link_deps "libssl-dev"
          ;;
        libfuse.so)
          append_unique missing_link_deps "libfuse-dev"
          ;;
      esac
    fi
  done
  if [[ "${#missing_link_deps[@]}" -gt 0 ]]; then
    err "Missing LTFS link dependencies: ${missing_link_deps[*]}"
    echo "Missing LTFS link dependencies: ${missing_link_deps[*]}" >>"${log_file}"
    set -e
    return 1
  fi

  mkdir -p "$(dirname "${ltfs_dir}")"
  if [[ -d "${ltfs_dir}/.git" ]]; then
    info "Updating existing LTFS source at ${ltfs_dir}..."
    git -C "${ltfs_dir}" fetch --tags >>"${log_file}" 2>&1
    rc=$?
    if [[ "${rc}" -ne 0 ]]; then
      set -e
      return "${rc}"
    fi
  else
    info "Cloning LTFS source into ${ltfs_dir}..."
    git clone "${ltfs_repo}" "${ltfs_dir}" >>"${log_file}" 2>&1
    rc=$?
    if [[ "${rc}" -ne 0 ]]; then
      set -e
      return "${rc}"
    fi
  fi

  info "Checking out LTFS ref ${ltfs_ref}..."
  git -C "${ltfs_dir}" checkout "${ltfs_ref}" >>"${log_file}" 2>&1
  rc=$?
  if [[ "${rc}" -ne 0 ]]; then
    set -e
    return "${rc}"
  fi
  echo "${ltfs_ref}" > "${ref_file}"

  pushd "${ltfs_dir}" >/dev/null
  icu_configure_ac="${ltfs_dir}/configure.ac"
  if [[ -f "${icu_configure_ac}" ]]; then
    if grep -q "Check for ICU" "${icu_configure_ac}" && grep -q "icu-config" "${icu_configure_ac}"; then
      info "Patching LTFS configure.ac ICU check to use pkg-config modules..."
      python3 - <<'PY' "${icu_configure_ac}"
import re
import sys

path = sys.argv[1]
data = open(path, "r", encoding="utf-8").read()
pattern = re.compile(
    r"dnl\\s*\\n+dnl Check for ICU\\n+dnl\\n.*?AC_MSG_CHECKING\\(\\[use latest ICU\\]\\)",
    re.S,
)
replacement = """dnl
dnl Check for ICU
dnl
ICU_MODULE_CFLAGS=""
ICU_MODULE_LIBS=""
PKG_CHECK_MODULES([ICU_MODULE], [icu-uc icu-i18n], [], [
    PKG_CHECK_MODULES([ICU_MODULE], [icu-uc], [], [
        PKG_CHECK_MODULES([ICU_MODULE], [icu-i18n], [], [
            PKG_CHECK_MODULES([ICU_MODULE], [icu >= 0.21])
        ])
    ])
])

AC_MSG_CHECKING([use latest ICU])"""
new_data, count = pattern.subn(replacement, data)
if count:
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(new_data)
PY
    fi
    if grep -E -q "PKG_CHECK_MODULES\\(\\[?ICU" "${icu_configure_ac}"; then
      if pkg-config --exists icu-uc >/dev/null 2>&1; then
        icu_module="icu-uc"
      elif pkg-config --exists icu-i18n >/dev/null 2>&1; then
        icu_module="icu-i18n"
      else
        icu_module="icu"
      fi
      icu_line="PKG_CHECK_MODULES([ICU], [${icu_module}])"
      info "Patching LTFS configure.ac ICU check to use ${icu_module}..."
      sed -E -i "s/PKG_CHECK_MODULES\\(\\[?ICU\\]?[^)]*\\)/${icu_line}/" "${icu_configure_ac}"
    fi
  fi
  if [[ -f /usr/include/unicode/utypes.h ]]; then
    icu_headers_found=1
  fi
  if pkg-config --exists icu-uc >/dev/null 2>&1; then
    icu_cflags="$(pkg-config --cflags icu-uc icu-i18n 2>/dev/null || pkg-config --cflags icu-uc 2>/dev/null)"
    icu_libs="$(pkg-config --libs icu-uc icu-i18n 2>/dev/null || pkg-config --libs icu-uc 2>/dev/null)"
  elif pkg-config --exists icu-i18n >/dev/null 2>&1; then
    icu_cflags="$(pkg-config --cflags icu-uc icu-i18n 2>/dev/null || pkg-config --cflags icu-i18n 2>/dev/null)"
    icu_libs="$(pkg-config --libs icu-uc icu-i18n 2>/dev/null || pkg-config --libs icu-i18n 2>/dev/null)"
  fi
  if [[ -n "${icu_libs}" ]]; then
    echo "ICU_CFLAGS=${icu_cflags}" >>"${log_file}"
    echo "ICU_LIBS=${icu_libs}" >>"${log_file}"
  elif [[ "${icu_headers_found}" -eq 1 ]]; then
    err "ICU headers detected but pkg-config did not report ICU libs."
    err "Install libicu-dev and pkg-config (Debian: apt-get install -y libicu-dev pkg-config)."
    echo "ICU headers detected but pkg-config did not report ICU libs." >>"${log_file}"
    echo "Install libicu-dev and pkg-config (Debian: apt-get install -y libicu-dev pkg-config)." >>"${log_file}"
    popd >/dev/null
    set -e
    return 1
  fi
  if [[ -x "./autogen.sh" ]]; then
    ./autogen.sh >>"${log_file}" 2>&1
  else
    autoreconf -fi >>"${log_file}" 2>&1
  fi
  rc=$?
  if [[ "${rc}" -ne 0 ]]; then
    popd >/dev/null
    set -e
    return "${rc}"
  fi

  CFLAGS="${CFLAGS:-} ${icu_cflags}" LIBS="${icu_libs} ${LIBS:-}" ./configure --prefix="${install_prefix}" >>"${log_file}" 2>&1
  rc=$?
  if [[ "${rc}" -ne 0 ]]; then
    popd >/dev/null
    set -e
    return "${rc}"
  fi
  info "Verifying ICU libraries are present in LTFS Makefiles..."
  echo "Verifying ICU libraries are present in LTFS Makefiles..." >>"${log_file}"
  if ! grep -R -E "icuuc|icui18n|icudata" -n "${ltfs_dir}/src/libltfs/Makefile" >>"${log_file}" 2>&1; then
    err "ERROR: ICU libraries not found in LTFS link flags. Aborting build."
    echo "ERROR: ICU libraries not found in LTFS link flags. Aborting build." >>"${log_file}"
    popd >/dev/null
    set -e
    return 1
  fi
  info "Removing stderr redirection from LTFS Makefiles (to surface linker errors)..."
  echo "Removing stderr redirection from LTFS Makefiles (to surface linker errors)..." >>"${log_file}"
  find "${ltfs_dir}" -type f -name Makefile -print0 | xargs -0 -r sed -i 's#[[:space:]]2>[[:space:]]*/dev/null##g'
  if grep -R "2> /dev/null" -n "${ltfs_dir}/src" >>"${log_file}"; then
    err "ERROR: stderr redirection still present in LTFS Makefiles"
    echo "ERROR: stderr redirection still present in LTFS Makefiles" >>"${log_file}"
    popd >/dev/null
    set -e
    return 1
  fi

  make -j"$(nproc)" >>"${log_file}" 2>&1
  rc=$?
  if [[ "${rc}" -ne 0 ]]; then
    popd >/dev/null
    set -e
    return "${rc}"
  fi

  make install >>"${log_file}" 2>&1
  rc=$?
  popd >/dev/null
  if [[ "${rc}" -ne 0 ]]; then
    set -e
    return "${rc}"
  fi

  if ! command -v mkltfs >/dev/null 2>&1 || ! command -v ltfs >/dev/null 2>&1 || ! command -v ltfsck >/dev/null 2>&1; then
    err "LTFS tools missing after build/install (mkltfs/ltfs/ltfsck)."
    echo "LTFS tools missing after build/install (mkltfs/ltfs/ltfsck)." >>"${log_file}"
    set -e
    return 1
  fi

  ldconfig >>"${log_file}" 2>&1
  rc=$?
  set -e
  return "${rc}"
}

print_ltfs_build_log_tail() {
  local log_file="$1"
  local lines="${2:-120}"
  if [[ -n "${log_file}" && -f "${log_file}" ]]; then
    echo "---- LTFS build log (last ${lines} lines) ----"
    tail -n "${lines}" "${log_file}" || true
    echo "--------------------------------------------"
  fi
}

prompt_ltfs_action() {
  local choice
  local default_choice="2"
  local interactive=0

  if [[ -t 0 && -t 1 ]]; then
    interactive=1
  fi

  if [[ "${interactive}" -eq 0 ]]; then
    warn "Non-interactive install detected; attempting LTFS build from source."
    return 0
  fi

  echo ""
  warn "LTFS tools missing: ${LTFS_MISSING_TOOLS}"
  echo "Choose how to proceed:"
  echo "  1) I will install vendor LTFS packages myself (recommended)"
  echo "  2) Build open-source LTFS from source now (advanced, experimental)"
  echo "  3) Abort"

  read -r -p "Select [${default_choice}]: " choice
  choice="${choice:-${default_choice}}"

  case "${choice}" in
    1)
      echo ""
      err "LTFS tools are required but not installed."
      echo "Next steps:"
      echo "  - Install your vendor LTFS package (IBM LTFS, HPE StoreOpen, Quantum LTFS, etc.)."
      echo "  - Re-run this installer afterwards."
      echo "  - Verify with: command -v mkltfs && command -v ltfs && command -v ltfsck"
      exit 1
      ;;
    2)
      warn "Building LTFS from source is an advanced fallback. Vendor packages are preferred."
      return 0
      ;;
    3)
      err "Aborting installer per user request."
      exit 1
      ;;
    *)
      warn "Invalid choice; defaulting to vendor-install path."
      echo "Install vendor LTFS tools, then re-run the installer."
      exit 1
      ;;
  esac
}

fail_ltfs_build() {
  LTFS_STATUS="build-from-source attempted (failed)"
  err "LTFS build failed; see ${LTFS_BUILD_LOG}."
  print_ltfs_build_log_tail "${LTFS_BUILD_LOG}" 120
  if [[ -n "${LTFS_BUILD_LOG}" ]]; then
    err "Build log: ${LTFS_BUILD_LOG}"
  fi
  echo "Next steps:"
  echo "  - Review the build log and install missing build dependencies."
  echo "  - Install vendor LTFS packages (IBM LTFS, HPE StoreOpen, Quantum LTFS, etc.)."
  echo "  - Re-run this installer after LTFS tools are available."
  exit 1
}

attempt_ltfs_build() {
  warn "Attempting LTFS build-from-source fallback."
  if ! build_ltfs_from_source; then
    fail_ltfs_build
  fi
  if check_ltfs_tools; then
    ok "LTFS tools installed from source."
    print_ltfs_versions
    return 0
  fi
  fail_ltfs_build
}

detect_existing_install
if [[ "${EXISTING_INSTALL}" -eq 1 ]]; then
  read_existing_config_defaults
  info "Existing FossilSafe install detected: $(join_by ", " "${EXISTING_REASONS[@]}")"
  if [[ "${#EXISTING_BACKEND_PIDS[@]}" -gt 0 ]]; then
    warn "Backend port ${BACKEND_PORT} has listeners: $(join_by ", " "${EXISTING_BACKEND_PIDS[@]}")"
  fi

  if [[ "${INSTALL_MODE_SET}" -eq 0 ]]; then
    if [[ "${NON_INTERACTIVE}" -eq 1 ]]; then
      INSTALL_MODE="upgrade"
      INSTALL_MODE_SET=1
      info "Non-interactive mode: defaulting to upgrade."
    else
      echo ""
      info "${COLOR_BOLD}Install mode selection${COLOR_RESET}"
      echo "  1) Upgrade (default) - keep config + state, update code, restart services"
      echo "  2) Repair - reinstall code + rebuild venv/UI, keep config + state"
      echo "  3) Fresh - clean install of code + rebuild venv/UI, keep config + state"
      echo "  4) Clean install - requires --purge --yes (removes /opt, /etc, /var/lib)"
      read -r -p "Choose mode [1-3]: " install_mode_reply
      case "${install_mode_reply:-1}" in
        1|"")
          INSTALL_MODE="upgrade"
          ;;
        2)
          INSTALL_MODE="repair"
          ;;
        3)
          INSTALL_MODE="fresh"
          ;;
        4)
          err "Clean install requires --purge --yes. Re-run with those flags."
          exit 1
          ;;
        *)
          err "Invalid selection."
          exit 1
          ;;
      esac
      INSTALL_MODE_SET=1
    fi
  fi
else
  if [[ "${INSTALL_MODE_SET}" -eq 0 ]]; then
    INSTALL_MODE="install"
  fi
fi

if [[ "${INSTALL_MODE}" == "purge" && "${YES_PROVIDED}" -eq 0 ]]; then
  err "--purge requires --yes."
  exit 1
fi

if [[ "${INSTALL_MODE}" == "purge" ]]; then
  print_purge_warning
  if [[ "${NON_INTERACTIVE}" -eq 0 ]]; then
    read -r -p "Type PURGE to continue: " purge_confirm
    if [[ "${purge_confirm}" != "PURGE" ]]; then
      err "Purge aborted; confirmation did not match."
      exit 1
    fi
  fi
  purge_installation
  INSTALL_MODE="fresh"
  RESET_INSTALL_DIR=1
  REBUILD_VENV=1
  EXISTING_INSTALL=0
fi

if [[ "${INSTALL_MODE}" == "repair" || "${INSTALL_MODE}" == "fresh" ]]; then
  REBUILD_VENV=1
fi
if [[ "${INSTALL_MODE}" == "repair" || "${INSTALL_MODE}" == "fresh" ]]; then
  RESET_INSTALL_DIR=1
fi
if [[ "${EXISTING_INSTALL}" -eq 1 ]]; then
  case "${INSTALL_MODE}" in
    upgrade)
      check_upgrade_active_jobs
      info "Upgrade mode: keep config + state, update code, rebuild clean runtime venv, restart services."
      ;;
    repair)
      info "Repair mode: rebuild venv/UI, keep config + state."
      ;;
    fresh)
      info "Fresh mode: clean code install + rebuild venv/UI, keep config + state."
      ;;
  esac
fi

detect_prebuilt_release
verify_release_manifest
if [[ "${PREBUILT_RELEASE}" -eq 1 ]]; then
  info "Prebuilt release detected; Node.js, npm, and frontend source builds will be skipped."
fi

step_header "[1/${STEP_TOTAL}] Checking prerequisites" \
  "Checking prerequisites" \
  "Ensures required tools are available before installing anything." \
  "Missing system tools or running on an unsupported distro." \
  "Use Debian/Ubuntu with systemd, then re-run with sudo."

command -v apt-get >/dev/null || fail "apt-get is required to install dependencies."
if ! command -v systemctl >/dev/null; then
  warn "systemd not detected. The installer will generate a service file but will not enable it."
  HAVE_SYSTEMD=0
fi
ok "Prerequisites look good."

if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  useradd --system --home "${INSTALL_DIR}" --shell /usr/sbin/nologin "${SERVICE_USER}"
fi

step_header "[2/${STEP_TOTAL}] Detecting tape hardware" \
  "Detecting tape hardware" \
  "Installs diagnostics and checks for tape drives/changers safely." \
  "Hardware is offline or diagnostics packages are unavailable." \
  "Verify cabling/power and re-run after installing lsscsi/sg3-utils."

if [[ "${SKIP_APT}" -eq 0 ]]; then
  if [[ "${APT_UPDATED}" -eq 0 ]]; then
    apt-get update -y
    APT_UPDATED=1
  fi
  apt-get install -y lsscsi sg3-utils mt-st
fi
detect_hardware
read_config_changer_path
if [[ -n "${CONFIGURED_CHANGER_PATH}" ]]; then
  CHANGER_REQUIRED=1
fi
if [[ "${HW_CHANGER_STATUS}" == yes* ]]; then
  CHANGER_REQUIRED=1
fi
if [[ "${CHANGER_REQUIRED}" -eq 1 ]]; then
  ensure_mtx_available
fi
if [[ "${HW_TAPE_NODES}" == "none" && "${HW_CHANGER_STATUS}" == "no" ]]; then
  warn "No tape hardware detected; continuing (hardware absence is a warning only)."
fi
print_hardware_box

step_header "[3/${STEP_TOTAL}] Configuration" \
  "Configuration" \
  "Collects the default ports, mode, and database location for your appliance." \
  "Invalid input or missing configuration defaults." \
  "Re-run the installer and accept defaults if unsure."

DEFAULT_HEADLESS=0
DEFAULT_BACKEND_PORT=5000
DEFAULT_UI_PORT=443
DEFAULT_BACKEND_BIND="127.0.0.1"
DEFAULT_DB_PATH="${DATA_DIR}/lto_backup.db"

if [[ "${EXISTING_INSTALL}" -eq 1 ]]; then
  DEFAULT_HEADLESS="${HEADLESS}"
  DEFAULT_BACKEND_PORT="${BACKEND_PORT:-${DEFAULT_BACKEND_PORT}}"
  if [[ -n "${UI_PORT}" ]]; then
    DEFAULT_UI_PORT="${UI_PORT}"
  fi
  DEFAULT_BACKEND_BIND="${BACKEND_BIND:-${DEFAULT_BACKEND_BIND}}"
  DEFAULT_DB_PATH="${DB_PATH:-${DEFAULT_DB_PATH}}"
fi

BACKEND_PORT="${BACKEND_PORT:-${DEFAULT_BACKEND_PORT}}"
DB_PATH="${DB_PATH:-${DEFAULT_DB_PATH}}"
if [[ "${HEADLESS}" -eq 0 && -z "${UI_PORT}" ]]; then
  UI_PORT="${DEFAULT_UI_PORT}"
fi

if [[ -t 0 && "${NON_INTERACTIVE}" -eq 0 ]]; then
  DEFAULTS_WIDTH=70
  DEFAULTS_INNER=$((DEFAULTS_WIDTH - 2))
  DEFAULTS_BORDER="$(repeat_char "${DEFAULTS_INNER}" "${BOX_H}")"

  echo ""
  info "${COLOR_BOLD}Defaults${COLOR_RESET}"
  echo "${BOX_TL}${DEFAULTS_BORDER}${BOX_TR}"
  printf "%s %-18s %s %-45s %s\n" "${BOX_V}" "Mode" "${BOX_V}" "UI (nginx + frontend)" "${BOX_V}"
  printf "%s %-18s %s %-45s %s\n" "${BOX_V}" "UI port" "${BOX_V}" "${DEFAULT_UI_PORT}" "${BOX_V}"
  printf "%s %-18s %s %-45s %s\n" "${BOX_V}" "Backend bind" "${BOX_V}" "${DEFAULT_BACKEND_BIND}" "${BOX_V}"
  printf "%s %-18s %s %-45s %s\n" "${BOX_V}" "Backend port" "${BOX_V}" "${DEFAULT_BACKEND_PORT}" "${BOX_V}"
  printf "%s %-18s %s %-45s %s\n" "${BOX_V}" "DB path" "${BOX_V}" "${DEFAULT_DB_PATH}" "${BOX_V}"
  echo "${BOX_BL}${DEFAULTS_BORDER}${BOX_BR}"

  read -r -p "Use defaults? [Y/n]: " use_defaults_reply
  if [[ "${use_defaults_reply:-}" =~ ^[Nn]$ ]]; then
    read -r -p "Install in headless mode (API only, no UI)? [y/N]: " headless_reply
    if [[ "${headless_reply:-}" =~ ^[Yy]$ ]]; then
      HEADLESS=1
    else
      HEADLESS=0
    fi

    if [[ "${HEADLESS}" -eq 0 ]]; then
      read -r -p "Enter UI port [${UI_PORT}]: " ui_port_reply
      if [[ -n "${ui_port_reply}" ]]; then
        UI_PORT="${ui_port_reply}"
      fi
    fi

    read -r -p "Enter backend port [${BACKEND_PORT}]: " backend_port_reply
    if [[ -n "${backend_port_reply}" ]]; then
      BACKEND_PORT="${backend_port_reply}"
    fi

    read -r -p "Enter backend bind [${DEFAULT_BACKEND_BIND}]: " backend_bind_reply
    if [[ -n "${backend_bind_reply}" ]]; then
      BACKEND_BIND="${backend_bind_reply}"
    fi

    if [[ "${HEADLESS}" -eq 1 && "${BACKEND_BIND}" == "0.0.0.0" ]]; then
      warn "Binding to 0.0.0.0 exposes the API on your LAN."
    elif [[ "${HEADLESS}" -eq 0 && "${BACKEND_BIND}" == "0.0.0.0" ]]; then
      if [[ "${EXISTING_INSTALL}" -eq 0 ]]; then
        warn "UI mode keeps the backend private. Forcing bind to 127.0.0.1."
        BACKEND_BIND="${DEFAULT_BACKEND_BIND}"
      else
        warn "UI mode with backend bound to 0.0.0.0 exposes the API on your LAN."
      fi
    fi

    read -r -p "Enter database path [${DB_PATH}]: " db_path_reply
    if [[ -n "${db_path_reply}" ]]; then
      DB_PATH="${db_path_reply}"
    fi

  else
    HEADLESS="${DEFAULT_HEADLESS}"
    BACKEND_PORT="${DEFAULT_BACKEND_PORT}"
    UI_PORT="${DEFAULT_UI_PORT}"
    BACKEND_BIND="${DEFAULT_BACKEND_BIND}"
    DB_PATH="${DEFAULT_DB_PATH}"
  fi
fi

BACKEND_PORT="${BACKEND_PORT:-${DEFAULT_BACKEND_PORT}}"
DB_PATH="${DB_PATH:-${DEFAULT_DB_PATH}}"

if [[ "${HEADLESS}" -eq 0 ]]; then
  UI_PORT="${UI_PORT:-${DEFAULT_UI_PORT}}"
  if [[ "${EXISTING_INSTALL}" -eq 0 ]]; then
    BACKEND_BIND="${DEFAULT_BACKEND_BIND}"
  else
    BACKEND_BIND="${BACKEND_BIND:-${DEFAULT_BACKEND_BIND}}"
  fi
else
  if [[ "${UI_PORT_SET}" -eq 0 ]]; then
    UI_PORT=""
  fi
  BACKEND_BIND="${BACKEND_BIND:-${DEFAULT_BACKEND_BIND}}"
fi

if [[ "${HEADLESS}" -eq 1 && "${BACKEND_BIND}" == "0.0.0.0" ]]; then
  warn "Binding to 0.0.0.0 exposes the API on your LAN."
elif [[ "${HEADLESS}" -eq 0 && "${BACKEND_BIND}" == "0.0.0.0" ]]; then
  if [[ "${EXISTING_INSTALL}" -eq 0 ]]; then
    warn "UI mode keeps the backend private. Forcing bind to 127.0.0.1."
    BACKEND_BIND="${DEFAULT_BACKEND_BIND}"
  else
    warn "UI mode with backend bound to 0.0.0.0 exposes the API on your LAN."
  fi
fi

ok "Configuration captured."

wait_for_url() {
  local url="$1"
  local name="$2"
  local max_seconds="${3:-60}"
  local start_time
  local elapsed

  start_time="$(date +%s)"
  while true; do
    if curl -fsS -k --max-time 2 "${url}" >/dev/null; then
      return 0
    fi
    elapsed="$(( $(date +%s) - start_time ))"
    if (( elapsed >= max_seconds )); then
      break
    fi
    sleep 2
  done

  warn "Timed out waiting for ${name} at ${url} after ${max_seconds}s"
  return 1
}

verify_installation() {
  local unit_path="${SYSTEMD_UNIT_DIR}/${SERVICE_NAME}"
  local enabled_status
  local active_status
  local health_code

  if [[ ! -f "${unit_path}" ]]; then
    err "Missing systemd unit at ${unit_path}."
    return 1
  fi
  if [[ "${HAVE_SYSTEMD}" -ne 1 ]]; then
    err "systemd not available; cannot verify service state."
    return 1
  fi
  enabled_status="$(systemctl is-enabled fossilsafe.service 2>/dev/null || true)"
  if [[ "${enabled_status}" != "enabled" ]]; then
    err "FossilSafe service is not enabled (status: ${enabled_status})."
    return 1
  fi
  active_status="$(systemctl is-active fossilsafe.service 2>/dev/null || true)"
  if [[ "${active_status}" != "active" ]]; then
    err "FossilSafe service is not active (status: ${active_status})."
    return 1
  fi
  health_code="$(curl -s -o /dev/null -w "%{http_code}" "http://127.0.0.1:${BACKEND_PORT}/api/healthz" 2>/dev/null || true)"
  if [[ "${health_code}" != "200" ]]; then
    err "Backend health check failed (HTTP ${health_code})."
    return 1
  fi
  return 0
}

step_header "[4/${STEP_TOTAL}] Installing system packages" \
  "Installing system packages" \
  "Installs OS packages required for the backend, UI, and tape tooling." \
  "Package installation failed or apt sources are unavailable." \
  "Check network connectivity and apt sources, then re-run the installer."
SYSTEM_PACKAGES=(
  acl
  coreutils
  curl
  ffmpeg
  fuse3
  gzip
  zstd
  lz4
  lsscsi
  mt-st
  nginx
  openssl
  python3
  python3-venv
  psmisc
  rsync
  sg3-utils
  smbclient
  cifs-utils
  stenc
  sudo
  tar
  util-linux
  certbot
  python3-certbot-nginx
)

if [[ "${HEADLESS}" -eq 0 && "${PREBUILT_RELEASE}" -eq 0 ]]; then
  SYSTEM_PACKAGES+=(nodejs npm)
fi

if [[ "${HEADLESS}" -eq 1 ]]; then
  SYSTEM_PACKAGES=(
    acl
    coreutils
    curl
    ffmpeg
    fuse3
    gzip
    zstd
    lz4
    lsscsi
    mt-st
    python3
    python3-venv
    psmisc
    rsync
    sg3-utils
    smbclient
    cifs-utils
    stenc
    sudo
    tar
    util-linux
  )
fi

if [[ "${CHANGER_REQUIRED}" -eq 1 ]]; then
  SYSTEM_PACKAGES+=(mtx)
fi

if [[ "${SKIP_APT}" -eq 0 ]]; then
  if [[ "${APT_UPDATED}" -eq 0 ]]; then
    apt-get update -y
    APT_UPDATED=1
  fi

  # Debian 12 ships libfuse3-3; Debian 13+ and Ubuntu 24.04 ship libfuse3-4.
  if apt_package_available "libfuse3-4"; then
    SYSTEM_PACKAGES+=(libfuse3-4)
  elif apt_package_available "libfuse3-3"; then
    SYSTEM_PACKAGES+=(libfuse3-3)
  else
    warn "No libfuse3 runtime package found in apt; FUSE/LTFS may not work."
  fi

  apt-get install -y "${SYSTEM_PACKAGES[@]}"
  ok "System packages installed."
else
  info "FOSSILSAFE_SKIP_APT=1 set; skipping apt-get package installation."
fi

step_header "[5/${STEP_TOTAL}] Configuring sudoers hardening" \
  "Configuring sudoers hardening" \
  "Installs restricted sudo permissions for FossilSafe operations." \
  "Failed to install sudoers rule." \
  "Verify /etc/sudoers.d permissions."

install_sudoers_and_priv_helper() {
  local priv_src="${SOURCE_ROOT}/scripts/setup/fossilsafe-priv"
  if [[ -f "$priv_src" ]]; then
    mkdir -p /usr/local/libexec
    install -o root -g root -m 0755 "$priv_src" /usr/local/libexec/fossilsafe-priv
  fi
  local sudoers_src="${SOURCE_ROOT}/scripts/setup/sudoers-fossilsafe"
  if [[ -f "$sudoers_src" ]]; then
      mkdir -p "$(dirname "${SUDOERS_PATH}")"
      local tmp_sudoers
      tmp_sudoers="$(mktemp "$(dirname "${SUDOERS_PATH}")/.fossilsafe.XXXXXX")"
      sed -e "s|^fossilsafe |${SERVICE_USER} |" "$sudoers_src" > "${tmp_sudoers}"
      chmod 440 "${tmp_sudoers}"
      if command -v visudo >/dev/null 2>&1; then
        if ! visudo -cf "${tmp_sudoers}" >/dev/null 2>&1; then
          rm -f "${tmp_sudoers}"
          fail "Generated sudoers rule failed visudo syntax validation."
        fi
      fi
      mv -f "${tmp_sudoers}" "${SUDOERS_PATH}"
      ok "Sudoers rules installed."
  else
      warn "Sudoers source not found at ${sudoers_src}; skipping hardening."
  fi
}

if [[ "${INSTALL_MODE}" != "upgrade" ]]; then
  install_sudoers_and_priv_helper
else
  info "Deferring sudoers/helper update until after service stop and upgrade snapshot."
fi
check_fuse_requirements

command -v python3 >/dev/null || fail "python3 is required"
command -v curl >/dev/null || fail "curl is required"

if [[ "${HEADLESS}" -eq 0 ]]; then
  if [[ "${PREBUILT_RELEASE}" -eq 0 && ! -d "${SOURCE_ROOT}/frontend/dist" ]]; then
    command -v npm >/dev/null || fail "npm is required for UI build from source checkout"
  fi
  if [[ "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
    command -v nginx >/dev/null || fail "nginx is required for UI mode"
  fi
fi

step_header "[6/${STEP_TOTAL}] LTFS readiness" \
  "LTFS readiness" \
  "Verifies mkltfs/ltfs/ltfsck and offers a safe fallback if missing." \
  "LTFS tools missing or vendor packages unavailable." \
  "Install vendor LTFS packages or choose the build-from-source option."

if ! check_ltfs_tools; then
  prompt_ltfs_action
  attempt_ltfs_build
fi
if [[ "${LTFS_STATUS}" == "ready" ]]; then
  print_ltfs_versions
fi

step_header "[7/${STEP_TOTAL}] Creating virtualenv" \
  "Creating virtualenv" \
  "Isolates Python dependencies from the system to keep upgrades safe." \
  "Virtualenv creation failed." \
  "Ensure python3-venv is installed and re-run the installer."

if [[ "${RESET_INSTALL_DIR}" -eq 1 && -d "${INSTALL_DIR}" ]]; then
  info "Removing existing install directory for fresh install."
  rm -rf "${INSTALL_DIR}"
fi

if [[ "${REBUILD_VENV}" -eq 1 && -d "${VENV_DIR}" ]]; then
  info "Removing existing virtualenv for rebuild."
  rm -rf "${VENV_DIR}"
fi

mkdir -p "${INSTALL_DIR}"

if [[ "${INSTALL_MODE}" == "upgrade" ]]; then
  # Pre-fetch / stage Python packages in a throwaway helper so network/PyPI issues abort BEFORE touching live services,
  # while final venv creation happens in-place at ${VENV_DIR} so console script shebangs never point to a staging path.
  STAGED_VENV_DIR="${INSTALL_DIR}/.wheelhouse.staging.$$"
  rm -rf "${STAGED_VENV_DIR}"
  mkdir -p "${STAGED_VENV_DIR}"
  ok "Staging upgrade backup & pre-fetching runtime wheels before stopping service."
else
  if [[ ! -d "${VENV_DIR}" ]]; then
    # Use a virtualenv to avoid Debian 12's PEP 668 externally-managed environment.
    python3 -m venv "${VENV_DIR}"
  fi
  ok "Virtual environment ready at ${VENV_DIR}."
fi

install -d -m 0750 -o root -g "${SERVICE_USER}" "$(dirname "${CONFIG_PATH}")"
install -d -m 0750 -o root -g "${SERVICE_USER}" "$(dirname "${CONFIG_PATH}")/hooks.d"
install -d -m 0750 -o "${SERVICE_USER}" -g "${SERVICE_USER}" "${DATA_DIR}"
DB_DIR="$(dirname "${DB_PATH}")"
install -d -m 0700 -o "${SERVICE_USER}" -g "${SERVICE_USER}" "${DB_DIR}"
install -d -m 0700 -o "${SERVICE_USER}" -g "${SERVICE_USER}" "${STAGING_DIR}"
install -d -m 0700 -o "${SERVICE_USER}" -g "${SERVICE_USER}" "${CATALOG_BACKUP_DIR}"
install -d -m 0750 -o "${SERVICE_USER}" -g "${SERVICE_USER}" /var/log/fossilsafe /mnt/fossilsafe /mnt/fossilsafe/nfs /mnt/fossilsafe/smb /mnt/fossilsafe/external /mnt/ltfs

write_appliance_config() {
  API_KEY="${FOSSILSAFE_API_KEY:-}"
  ALLOWED_ORIGINS="${FOSSILSAFE_CORS_ORIGINS:-}"

  if [[ -n "${API_KEY}" ]]; then
    API_KEY_SOURCE="provided"
  else
    API_KEY_SOURCE="existing"
    API_KEY="$(CONFIG_PATH="${CONFIG_PATH}" python3 - <<'PY'
import json
import os
import sys

path = os.environ.get("CONFIG_PATH")
if not path or not os.path.exists(path):
    sys.exit(0)
try:
    with open(path, "r") as handle:
        data = json.load(handle) or {}
    key = data.get("api_key") or data.get("API_KEY") or ""
    if isinstance(key, str):
        print(key)
except Exception:
    pass
PY
    )"
  fi

  if [[ -z "${API_KEY}" ]]; then
    API_KEY_SOURCE="generated"
    API_KEY="$(python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(32))
PY
    )"
  fi

  API_KEY="${API_KEY}" \
  CONFIG_PATH="${CONFIG_PATH}" \
  DB_PATH="${DB_PATH}" \
  CREDENTIAL_KEY_PATH="${CREDENTIAL_KEY_PATH}" \
  CATALOG_BACKUP_DIR="${CATALOG_BACKUP_DIR}" \
  BACKEND_PORT="${BACKEND_PORT}" \
  BACKEND_BIND="${BACKEND_BIND}" \
  UI_PORT="${UI_PORT}" \
  HEADLESS="${HEADLESS}" \
  ALLOWED_ORIGINS="${ALLOWED_ORIGINS}" \
  SECURE_MODE="${SECURE_MODE}" \
  python3 - <<'PY'
import json
import os

path = os.environ["CONFIG_PATH"]
db_path = os.environ["DB_PATH"]
credential_key_path = os.environ["CREDENTIAL_KEY_PATH"]
catalog_backup_dir = os.environ["CATALOG_BACKUP_DIR"]
api_key = os.environ["API_KEY"]
backend_port = int(os.environ["BACKEND_PORT"])
backend_bind = os.environ["BACKEND_BIND"]
ui_port = os.environ.get("UI_PORT")
headless = os.environ.get("HEADLESS") == "1"
origins_raw = os.environ.get("ALLOWED_ORIGINS") or ""

data = {}
if os.path.exists(path):
    try:
        with open(path, "r") as handle:
            data = json.load(handle) or {}
    except Exception:
        data = {}

allowed_origins = [o.strip() for o in origins_raw.split(",") if o.strip()] if origins_raw else []

uppercase_keys = [
    "DB_PATH",
    "CREDENTIAL_KEY_PATH",
    "CATALOG_BACKUP_DIR",
    "API_KEY",
    "BACKEND_PORT",
    "BACKEND_BIND",
    "UI_PORT",
    "HEADLESS",
    "ALLOWED_ORIGINS",
]
for key in uppercase_keys:
    data.pop(key, None)

data["db_path"] = db_path
data["credential_key_path"] = credential_key_path
data["catalog_backup_dir"] = catalog_backup_dir
data["api_key"] = api_key
data["backend_port"] = backend_port
data["backend_bind"] = backend_bind
data["ui_port"] = int(ui_port) if ui_port else None
data["headless"] = headless
data["allowed_origins"] = allowed_origins

data["setup_mode"] = os.environ.get("SECURE_MODE") or "relaxed"

with open(path, "w") as handle:
    json.dump(data, handle, indent=2, sort_keys=True)
PY

  chown root:"${SERVICE_USER}" "${CONFIG_PATH}"
  chmod 0640 "${CONFIG_PATH}"
}

if [[ "${INSTALL_MODE}" != "upgrade" ]]; then
  if [[ "${EXISTING_INSTALL}" -eq 1 ]]; then
    info "Backing up existing config/database before changes..."
    backup_existing_install
  fi
  write_appliance_config
else
  # Preserve API_KEY variable read-only for smoke tests until post-stop write_appliance_config runs.
  API_KEY="${FOSSILSAFE_API_KEY:-}"
fi

step_header "[8/${STEP_TOTAL}] Installing Python dependencies" \
  "Installing Python dependencies" \
  "Installs backend requirements into the virtualenv." \
  "Copying application files or installing dependencies failed." \
  "Verify disk space and re-run the installer."

SOURCE_REQUIREMENTS="${SOURCE_ROOT}/requirements.txt"
SOURCE_BACKEND_ENTRYPOINT="${SOURCE_ROOT}/backend/lto_backend_main.py"

if [[ ! -f "${SOURCE_REQUIREMENTS}" ]]; then
  fail "Missing requirements.txt at ${SOURCE_REQUIREMENTS}"
fi

if [[ ! -f "${SOURCE_BACKEND_ENTRYPOINT}" ]]; then
  fail "Missing backend entrypoint at ${SOURCE_BACKEND_ENTRYPOINT}"
fi

if [[ ! -f "${SOURCE_REQUIREMENTS}" ]]; then
  fail "Missing requirements.txt at ${SOURCE_REQUIREMENTS}"
fi

if [[ "${INSTALL_MODE}" == "upgrade" ]]; then
  HELPER_VENV="${STAGED_VENV_DIR}/prefetch-venv"
  python3 -m venv "${HELPER_VENV}"
  "${HELPER_VENV}/bin/pip" install --upgrade pip >/dev/null 2>&1 || true
  "${HELPER_VENV}/bin/pip" download -d "${STAGED_VENV_DIR}/wheels" -r "${SOURCE_REQUIREMENTS}"
  "${HELPER_VENV}/bin/pip" download -d "${STAGED_VENV_DIR}/wheels" pip "setuptools>=84.1.0" >/dev/null 2>&1 || true
  rm -rf "${HELPER_VENV}"
  ok "Verified and staged runtime Python packages cleanly."
else
  "${VENV_DIR}/bin/pip" install --upgrade pip >/dev/null 2>&1 || true
  # Remove or upgrade legacy bundled setuptools inside fresh runtime venvs so CVE scanners report 0 advisories.
  "${VENV_DIR}/bin/pip" install --upgrade "setuptools>=84.1.0" >/dev/null 2>&1 || true
  "${VENV_DIR}/bin/pip" install -r "${SOURCE_REQUIREMENTS}"
  ok "Python runtime dependencies installed."
fi

step_header "[9/${STEP_TOTAL}] Installing FossilSafe files" \
  "Installing FossilSafe files" \
  "Copies backend and UI assets into the install directory." \
  "Copying application files failed." \
  "Verify disk space and re-run the installer."

if [[ "${INSTALL_MODE}" == "upgrade" ]]; then
  if [[ "${HAVE_SYSTEMD}" -eq 1 && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
    if systemctl is-active --quiet "${SERVICE_NAME}"; then
      SERVICE_WAS_ACTIVE_BEFORE_UPGRADE=1
    else
      SERVICE_WAS_ACTIVE_BEFORE_UPGRADE=0
    fi
    if ! systemctl stop "${SERVICE_NAME}"; then
      fail "Failed to stop ${SERVICE_NAME}; aborting upgrade before modifying snapshots, configuration, or application files."
    fi
    if systemctl is-active --quiet "${SERVICE_NAME}"; then
      fail "${SERVICE_NAME} remained active after stop; aborting upgrade without modifying live installation."
    fi
    SERVICE_STOPPED_FOR_UPGRADE=1
  fi
  check_upgrade_active_jobs
  info "Creating consistent post-stop snapshot and database backup..."
  backup_existing_install
  SERVICE_STOPPED_FOR_UPGRADE=0
  UPGRADE_IN_PROGRESS=1
  install_sudoers_and_priv_helper
  write_appliance_config
  rm -rf "${VENV_DIR}"
  python3 -m venv "${VENV_DIR}"
  "${VENV_DIR}/bin/pip" install --no-index --find-links "${STAGED_VENV_DIR}/wheels" --upgrade pip "setuptools>=84.1.0" >/dev/null 2>&1 || true
  "${VENV_DIR}/bin/pip" install --no-index --find-links "${STAGED_VENV_DIR}/wheels" -r "${SOURCE_REQUIREMENTS}"
  rm -rf "${STAGED_VENV_DIR}"
  STAGED_VENV_DIR=""
  ok "Activated clean runtime virtualenv at ${VENV_DIR}."
fi

if command -v rsync >/dev/null; then
  rsync -a --delete --exclude='tests' --exclude='__pycache__' --exclude='*.pyc' "${SOURCE_ROOT}/backend" "${INSTALL_DIR}/"
  if [[ "${HEADLESS}" -eq 1 ]]; then
    rm -rf "${INSTALL_DIR}/frontend" "${INSTALL_DIR}/.npm-cache"
  elif [[ "${PREBUILT_RELEASE}" -eq 1 ]]; then
    mkdir -p "${INSTALL_DIR}/frontend/dist"
    rsync -a --delete "${SOURCE_ROOT}/frontend/dist/" "${INSTALL_DIR}/frontend/dist/"
    rm -rf "${INSTALL_DIR}/frontend/src" "${INSTALL_DIR}/frontend/node_modules" "${INSTALL_DIR}/.npm-cache" \
      "${INSTALL_DIR}/frontend/package.json" "${INSTALL_DIR}/frontend/package-lock.json"
  elif [[ -d "${SOURCE_ROOT}/frontend" ]]; then
    rsync -a --delete "${SOURCE_ROOT}/frontend" "${INSTALL_DIR}/"
  fi
  rsync -a --delete "${SOURCE_ROOT}/packaging" "${INSTALL_DIR}/"
  rsync -a "${SOURCE_ROOT}/gunicorn.conf.py" "${INSTALL_DIR}/gunicorn.conf.py"
  rsync -a "${SOURCE_ROOT}/scripts/fossilsafe_cli.py" "${INSTALL_DIR}/fsafe-cli.py"
  rsync -a "${SOURCE_REQUIREMENTS}" "${INSTALL_DIR}/requirements.txt"
  for meta_file in LICENSE THIRD_PARTY_NOTICES.md SBOM.cdx.json RELEASE_MANIFEST.json DEPENDENCY_INVENTORY.json; do
    if [[ -f "${SOURCE_ROOT}/${meta_file}" ]]; then
      cp -a "${SOURCE_ROOT}/${meta_file}" "${INSTALL_DIR}/${meta_file}"
    fi
  done
  rm -rf "${INSTALL_DIR}/scripts"
  mkdir -p "${INSTALL_DIR}/scripts"
  for runtime_script in smoke_test.sh smoke_test_helpers.py; do
    if [[ -f "${SOURCE_ROOT}/scripts/${runtime_script}" ]]; then
      cp -a "${SOURCE_ROOT}/scripts/${runtime_script}" "${INSTALL_DIR}/scripts/${runtime_script}"
    fi
  done
  chmod 0755 "${INSTALL_DIR}/scripts/smoke_test.sh" 2>/dev/null || true
  rm -rf "${INSTALL_DIR}/backend/tests"
else
  rm -rf "${INSTALL_DIR}/backend" "${INSTALL_DIR}/frontend" "${INSTALL_DIR}/packaging"
  cp -a "${SOURCE_ROOT}/backend" "${INSTALL_DIR}/backend"
  rm -rf "${INSTALL_DIR}/backend/tests"
  if [[ "${HEADLESS}" -eq 1 ]]; then
    rm -rf "${INSTALL_DIR}/frontend" "${INSTALL_DIR}/.npm-cache"
  elif [[ "${PREBUILT_RELEASE}" -eq 1 ]]; then
    mkdir -p "${INSTALL_DIR}/frontend/dist"
    cp -a "${SOURCE_ROOT}/frontend/dist/." "${INSTALL_DIR}/frontend/dist/"
    rm -rf "${INSTALL_DIR}/.npm-cache"
  elif [[ -d "${SOURCE_ROOT}/frontend" ]]; then
    cp -a "${SOURCE_ROOT}/frontend" "${INSTALL_DIR}/frontend"
  fi
  cp -a "${SOURCE_ROOT}/packaging" "${INSTALL_DIR}/packaging"
  cp -a "${SOURCE_ROOT}/gunicorn.conf.py" "${INSTALL_DIR}/gunicorn.conf.py"
  cp -a "${SOURCE_ROOT}/scripts/fossilsafe_cli.py" "${INSTALL_DIR}/fsafe-cli.py"
  cp -a "${SOURCE_REQUIREMENTS}" "${INSTALL_DIR}/requirements.txt"
  for meta_file in LICENSE THIRD_PARTY_NOTICES.md SBOM.cdx.json RELEASE_MANIFEST.json DEPENDENCY_INVENTORY.json; do
    if [[ -f "${SOURCE_ROOT}/${meta_file}" ]]; then
      cp -a "${SOURCE_ROOT}/${meta_file}" "${INSTALL_DIR}/${meta_file}"
    fi
  done
  rm -rf "${INSTALL_DIR}/scripts"
  mkdir -p "${INSTALL_DIR}/scripts"
  for runtime_script in smoke_test.sh smoke_test_helpers.py; do
    if [[ -f "${SOURCE_ROOT}/scripts/${runtime_script}" ]]; then
      cp -a "${SOURCE_ROOT}/scripts/${runtime_script}" "${INSTALL_DIR}/scripts/${runtime_script}"
    fi
  done
  chmod 0755 "${INSTALL_DIR}/scripts/smoke_test.sh" 2>/dev/null || true
fi

if [[ ! -f "${INSTALL_DIR}/requirements.txt" ]]; then
  fail "requirements.txt was not copied to ${INSTALL_DIR}"
fi

if [[ ! -f "${INSTALL_DIR}/backend/lto_backend_main.py" ]]; then
  fail "Backend entrypoint missing at ${INSTALL_DIR}/backend/lto_backend_main.py"
fi
if [[ ! -f "${INSTALL_DIR}/gunicorn.conf.py" ]]; then
  fail "Gunicorn config missing at ${INSTALL_DIR}/gunicorn.conf.py"
fi

if [[ ! -f "${INSTALL_DIR}/backend/__init__.py" ]]; then
  info "backend/__init__.py missing in install tree; creating placeholder."
  touch "${INSTALL_DIR}/backend/__init__.py"
  chown "${SERVICE_USER}:${SERVICE_USER}" "${INSTALL_DIR}/backend/__init__.py"
  chmod 0644 "${INSTALL_DIR}/backend/__init__.py"
fi

ok "Application files installed to ${INSTALL_DIR}."

step_header "[10/${STEP_TOTAL}] Validating backend imports" \
  "Validating backend imports" \
  "Checks the backend entrypoint can import cleanly." \
  "Backend import validation failed." \
  "Reinstall dependencies or verify backend package imports."

if ! sudo -u "${SERVICE_USER}" bash -lc "cd ${INSTALL_DIR@Q} && ${VENV_DIR@Q}/bin/python -c \"from backend.lto_backend_main import app; print('IMPORT_OK')\""; then
  fail "Backend import check failed."
fi
ok "Backend import validation passed."

if [[ ! -x "${VENV_DIR}/bin/python" ]]; then
  fail "Virtualenv python not found at ${VENV_DIR}/bin/python"
fi

step_header "[11/${STEP_TOTAL}] Configuring services" \
  "Configuring services" \
  "Writes configuration, sets permissions, and prepares systemd/nginx." \
  "Configuration or systemd unit creation failed." \
  "Verify permissions under /etc and try again."

python3 - <<PY
import json
from pathlib import Path

state_path = Path(${STATE_PATH@Q})
state_path.parent.mkdir(parents=True, exist_ok=True)
if not state_path.exists():
    state_path.write_text(json.dumps({}, indent=2, sort_keys=True))
PY

if [[ ! -f "${DB_PATH}" ]]; then
  info "Database not found; initializing new database at ${DB_PATH}."
  if ! sudo -u "${SERVICE_USER}" env DB_PATH="${DB_PATH}" PYTHONPATH="${INSTALL_DIR}" \
    "${VENV_DIR}/bin/python" - <<'PY'
import os
from backend.database import Database

Database(os.environ["DB_PATH"])
PY
  then
    fail "Database initialization failed."
  fi
fi

chown -R "${SERVICE_USER}:${SERVICE_USER}" "${DATA_DIR}"
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${CATALOG_BACKUP_DIR}"
chmod 0750 "${DATA_DIR}"
chmod 0750 "${CATALOG_BACKUP_DIR}"
chown -R "root:${SERVICE_USER}" "${INSTALL_DIR}"
chmod -R go-w,a+rX "${INSTALL_DIR}"
chown root:"${SERVICE_USER}" "$(dirname "${CONFIG_PATH}")"
chmod 0750 "$(dirname "${CONFIG_PATH}")"
chown root:"${SERVICE_USER}" "${CONFIG_PATH}"
chmod 0640 "${CONFIG_PATH}"
chmod 600 "${STATE_PATH}"

# Preserve the signing identity. The service can read the key but cannot replace it.
AUDIT_KEY_PATH="$(dirname "${CONFIG_PATH}")/audit_key.pem"
if ! "${VENV_DIR}/bin/python" -I - "${AUDIT_KEY_PATH}" "${DB_PATH}" "${SERVICE_USER}" <<'PY'
import grp, os, sqlite3, stat, sys
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

path, db, group = sys.argv[1:]
if not os.path.lexists(path):
    if os.path.lexists(db + ".audit-head"):
        sys.exit("Restore the missing audit signing key before upgrading.")
    with sqlite3.connect(Path(db).resolve().as_uri() + "?mode=ro", uri=True) as conn:
        if conn.execute("SELECT 1 FROM audit_log LIMIT 1").fetchone():
            sys.exit("Existing audit records require the original signing key.")
    key = Ed25519PrivateKey.generate()
    with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
        f.flush()
        os.fsync(f.fileno())
with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as f:
    info = os.fstat(f.fileno())
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        sys.exit("Unsafe audit key file")
    if not isinstance(serialization.load_pem_private_key(f.read(), password=None), Ed25519PrivateKey):
        sys.exit("Invalid audit signing key type")
    os.fchown(f.fileno(), os.geteuid(), grp.getgrnam(group).gr_gid)
    os.fchmod(f.fileno(), 0o640)
PY
then
  fail "Cannot prepare audit key. Preserve the existing key and audit database."
fi
if ! sudo -u "${SERVICE_USER}" test -r "${AUDIT_KEY_PATH}"; then
  fail "Audit signing key is not readable by the service account."
fi

if [[ ! -f "${CREDENTIAL_KEY_PATH}" ]]; then
  info "Credential key not found; creating at ${CREDENTIAL_KEY_PATH}."
  if ! sudo -u "${SERVICE_USER}" env CREDENTIAL_KEY_PATH="${CREDENTIAL_KEY_PATH}" \
    "${VENV_DIR}/bin/python" - <<'PY'
import os
from pathlib import Path

from cryptography.fernet import Fernet

key_path = Path(os.environ["CREDENTIAL_KEY_PATH"])
key_path.parent.mkdir(parents=True, exist_ok=True)
if not key_path.exists():
    key = Fernet.generate_key()
    key_path.write_bytes(key)
    os.chmod(key_path, 0o600)
PY
  then
    fail "Credential key creation failed."
  fi
fi

# Install fsafe-cli wrapper
mkdir -p "${BIN_DIR}"
F_CLI_BIN="${BIN_DIR}/fsafe-cli"
info "Installing unified CLI to ${F_CLI_BIN}"
cat > "${F_CLI_BIN}" <<EOF
#!/usr/bin/env bash
# FossilSafe Unified CLI Wrapper
export FOSSILSAFE_API_URL="http://127.0.0.1:${BACKEND_PORT}"
${VENV_DIR}/bin/python ${INSTALL_DIR}/fsafe-cli.py "\$@"
EOF
chmod 0755 "${F_CLI_BIN}"

ROTATE_SCRIPT="${BIN_DIR}/fossilsafe-rotate-key"
cat > "${ROTATE_SCRIPT}" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

CONFIG_PATH="${FOSSILSAFE_CONFIG_PATH:-/etc/fossilsafe/config.json}"
DB_PATH="${FOSSILSAFE_DB_PATH:-/var/lib/fossilsafe/lto_backup.db}"
SERVICE_USER="${FOSSILSAFE_SERVICE_USER:-fossilsafe}"

if [[ "$(id -u)" -ne 0 ]]; then
  echo "This command must be run as root. Try: sudo fossilsafe-rotate-key" >&2
  exit 1
fi

if [[ -f "${DB_PATH}" ]]; then
  DB_PATH="${DB_PATH}" python3 - <<'PY'
import os, sqlite3, sys
try:
    conn = sqlite3.connect(f"file:{os.environ['DB_PATH']}?mode=ro", uri=True, timeout=5.0)
    active = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE status IN ('pending','queued','running','paused','resuming','waiting_for_drive','waiting_for_tape','cancelling')"
    ).fetchone()[0]
    try:
        r_active = conn.execute(
            "SELECT COUNT(*) FROM restore_jobs WHERE status IN ('pending','queued','running','paused','waiting_for_tape')"
        ).fetchone()[0]
    except sqlite3.OperationalError:
        r_active = 0
    conn.close()
    if active or r_active:
        print(f"Cannot rotate API key while {active} job(s) and {r_active} restore(s) are active.", file=sys.stderr)
        sys.exit(1)
except sqlite3.Error as exc:
    print(f"Warning: could not verify active jobs before key rotation: {exc}", file=sys.stderr)
    sys.exit(1)
PY
fi

NEW_KEY="$(python3 - <<'PY'
import secrets
print(secrets.token_urlsafe(32))
PY
)"

CONFIG_PATH="${CONFIG_PATH}" NEW_KEY="${NEW_KEY}" python3 - <<'PY'
import json
import os
import sys
import tempfile

config_path = os.environ["CONFIG_PATH"]
new_key = os.environ["NEW_KEY"]

if not os.path.exists(config_path):
    print(f"Config file not found at {config_path}.", file=sys.stderr)
    sys.exit(1)

with open(config_path, "r") as handle:
    data = json.load(handle) or {}
data.pop("API_KEY", None)
data["api_key"] = new_key

config_dir = os.path.dirname(os.path.abspath(config_path))
fd, tmp_path = tempfile.mkstemp(prefix=".config.rotate.", dir=config_dir)
try:
    with os.fdopen(fd, "w") as handle:
        json.dump(data, handle, indent=2, sort_keys=True)
        handle.flush()
        os.fsync(handle.fileno())
    os.chmod(tmp_path, 0o640)
    os.replace(tmp_path, config_path)
except Exception:
    if os.path.exists(tmp_path):
        os.unlink(tmp_path)
    raise
PY

chown root:"${SERVICE_USER}" "${CONFIG_PATH}"
chmod 0640 "${CONFIG_PATH}"

systemctl restart fossilsafe.service
echo "New API key (save this now): ${NEW_KEY}"
EOF
chmod 750 "${ROTATE_SCRIPT}"

TAPE_GROUP="fossilsafe-tape"
mkdir -p "$(dirname "${UDEV_RULES_FILE}")"
cat > "${UDEV_RULES_FILE}" <<EOF
SUBSYSTEM=="scsi_generic", ATTRS{type}=="8", SYMLINK+="fossilsafe-changer", GROUP="${TAPE_GROUP}", MODE="0660"
SUBSYSTEM=="scsi_generic", ATTRS{type}=="1", SYMLINK+="fossilsafe-drive-sg fossilsafe-drive-sg-%n", GROUP="${TAPE_GROUP}", MODE="0660"
SUBSYSTEM=="scsi_tape", KERNEL=="nst*", SYMLINK+="fossilsafe-drive-nst fossilsafe-drive-nst-%n", GROUP="${TAPE_GROUP}", MODE="0660"
SUBSYSTEM=="scsi_tape", KERNEL=="st*", GROUP="${TAPE_GROUP}", MODE="0660"
EOF

if [[ -d "/etc/logrotate.d" ]]; then
  cat > "/etc/logrotate.d/fossilsafe" <<EOF
/var/log/fossilsafe/*.log {
  daily
  rotate 14
  compress
  delaycompress
  missingok
  notifempty
  copytruncate
  su ${SERVICE_USER} ${SERVICE_USER}
}
EOF
  chmod 0644 "/etc/logrotate.d/fossilsafe"
fi

if ! getent group "${TAPE_GROUP}" >/dev/null 2>&1; then
  groupadd --system "${TAPE_GROUP}"
fi
usermod -aG "${TAPE_GROUP}" "${SERVICE_USER}"

if ! getent group "${TAPE_GROUP}" >/dev/null 2>&1; then
  fail "Required group ${TAPE_GROUP} was not created; create it and re-run installer."
fi
if ! id -nG "${SERVICE_USER}" | tr ' ' '\n' | grep -qx "${TAPE_GROUP}"; then
  fail "User ${SERVICE_USER} is not in ${TAPE_GROUP}; add with: usermod -aG ${TAPE_GROUP} ${SERVICE_USER}"
fi

if [[ "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
  if ! udevadm control --reload-rules; then
    warn "Failed to reload udev rules. You may need to run: sudo udevadm control --reload-rules"
  fi
  if ! udevadm trigger --subsystem-match=scsi_generic --subsystem-match=scsi_tape --subsystem-match=tape; then
    warn "Failed to trigger udev for tape devices. You may need to replug the tape hardware."
  fi
fi

mkdir -p "${SYSTEMD_UNIT_DIR}"
SERVICE_FILE="${SYSTEMD_UNIT_DIR}/${SERVICE_NAME}"
SERVICE_TEMPLATE="${SOURCE_ROOT}/packaging/fossilsafe.service"
if [[ ! -f "${SERVICE_TEMPLATE}" ]]; then
  fail "Missing systemd service template at ${SERVICE_TEMPLATE}"
fi
if [[ "${HAVE_SYSTEMD}" -eq 1 && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
  if ! handle_port_conflict "${BACKEND_PORT}" "backend"; then
    record_failure "handle_port_conflict ${BACKEND_PORT} backend" 1
    exit 1
  fi
fi
SERVICE_TEMPLATE="${SERVICE_TEMPLATE}" \
SERVICE_FILE="${SERVICE_FILE}" \
INSTALL_DIR="${INSTALL_DIR}" \
CONFIG_PATH="${CONFIG_PATH}" \
DATA_DIR="${DATA_DIR}" \
BACKEND_BIND="${BACKEND_BIND}" \
BACKEND_PORT="${BACKEND_PORT}" \
SERVICE_USER="${SERVICE_USER}" \
SERVICE_GROUP="${SERVICE_USER}" \
TAPE_GROUP="${TAPE_GROUP}" \
VENV_DIR="${VENV_DIR}" \
python3 - <<'PY'
import os
from pathlib import Path

template_path = Path(os.environ["SERVICE_TEMPLATE"])
service_path = Path(os.environ["SERVICE_FILE"])

replacements = {
    "{{INSTALL_DIR}}": os.environ["INSTALL_DIR"],
    "{{CONFIG_PATH}}": os.environ["CONFIG_PATH"],
    "{{DATA_DIR}}": os.environ["DATA_DIR"],
    "{{BACKEND_BIND}}": os.environ["BACKEND_BIND"],
    "{{BACKEND_PORT}}": os.environ["BACKEND_PORT"],
    "{{SERVICE_USER}}": os.environ["SERVICE_USER"],
    "{{SERVICE_GROUP}}": os.environ["SERVICE_GROUP"],
    "{{TAPE_GROUP}}": os.environ["TAPE_GROUP"],
    "{{VENV_DIR}}": os.environ["VENV_DIR"],
}

content = template_path.read_text()
for token, value in replacements.items():
    content = content.replace(token, value)

service_path.write_text(content)
PY

if [[ "${HAVE_SYSTEMD}" -eq 1 && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
  # Prevent apt / unattended-upgrades needrestart from killing active LTO writes.
  if [[ -d /etc/needrestart/conf.d ]]; then
    cat > /etc/needrestart/conf.d/fossilsafe.conf <<'NR_EOF'
# Keep FossilSafe running during unattended package updates so active LTFS writes are not aborted.
$nrconf{override_rc}{qr(^fossilsafe\.service$)} = 0;
NR_EOF
    chmod 0644 /etc/needrestart/conf.d/fossilsafe.conf
  fi
  systemctl daemon-reload
fi

if [[ "${HEADLESS}" -eq 0 ]]; then
  UI_SOURCE_DIR="${INSTALL_DIR}/frontend"
  SKIP_UI_BUILD=0

  if [[ "${PREBUILT_RELEASE}" -eq 1 || "${FOSSILSAFE_PREBUILT:-0}" == "1" ]]; then
    info "Pre-built release assets detected; skipping npm/frontend build."
    SKIP_UI_BUILD=1
  elif [[ -d "${UI_SOURCE_DIR}/dist" ]]; then
    info "Pre-built frontend assets found in ${UI_SOURCE_DIR}/dist, skipping build."
    SKIP_UI_BUILD=1
  fi

  if [[ "${SKIP_UI_BUILD}" -eq 0 ]]; then
    info "Building frontend assets (this can take a few minutes)..."
    NPM_CACHE_DIR="${INSTALL_DIR}/.npm-cache"
    prepare_ui_build_log
    : > "${UI_BUILD_LOG}"
    repair_frontend_permissions "${UI_SOURCE_DIR}" "${SERVICE_USER}" "${SERVICE_USER}"
    install -d -m 0750 -o "${SERVICE_USER}" -g "${SERVICE_USER}" "${NPM_CACHE_DIR}"
    # Enforce lockfile-backed installs for deterministic UI builds.
    if [[ ! -f "${UI_SOURCE_DIR}/package-lock.json" ]]; then
      fail "Missing frontend/package-lock.json. Run: cd frontend && npm install && commit package-lock.json"
    fi
    if ! sudo -u "${SERVICE_USER}" -H env NPM_CONFIG_CACHE="${NPM_CACHE_DIR}" \
      bash -lc "cd ${UI_SOURCE_DIR@Q} && npm ci --no-audit --no-fund" >>"${UI_BUILD_LOG}" 2>&1; then
      err "Frontend dependency install failed. Last 120 lines:"
      tail -n 120 "${UI_BUILD_LOG}" >&2 || true
      warn "Full npm output: ${UI_BUILD_LOG}"
      record_failure "npm ci --no-audit --no-fund" 1
      exit 1
    fi
    if ! sudo -u "${SERVICE_USER}" -H env NPM_CONFIG_CACHE="${NPM_CACHE_DIR}" \
      bash -lc "cd ${UI_SOURCE_DIR@Q} && npm run build" >>"${UI_BUILD_LOG}" 2>&1; then
      err "Frontend build failed. Last 120 lines:"
      tail -n 120 "${UI_BUILD_LOG}" >&2 || true
      warn "Full npm output: ${UI_BUILD_LOG}"
      record_failure "npm run build" 1
      exit 1
    fi
    verify_ui_assets "${UI_SOURCE_DIR}/dist" "build output"
  fi

  WEB_STAGE="${WEB_ROOT}.staging.$$"
  rm -rf "${WEB_STAGE}"
  mkdir -p "${WEB_STAGE}"
  cp -a "${UI_SOURCE_DIR}/dist/." "${WEB_STAGE}/"
  verify_ui_assets "${WEB_STAGE}" "staged web root"
  mkdir -p "$(dirname "${WEB_ROOT}")"
  rm -rf "${WEB_ROOT}"
  mv "${WEB_STAGE}" "${WEB_ROOT}"
  verify_ui_assets "${WEB_ROOT}" "web root"

  mkdir -p "${NGINX_SITES_AVAILABLE}" "${NGINX_SITES_ENABLED}" "${CERT_DIR}"
  NGINX_CONF="${NGINX_SITES_AVAILABLE}/fossilsafe.conf"
  CERT_PATH="${CERT_DIR}/server.crt"
  KEY_PATH="${CERT_DIR}/server.key"

  # Certificate generation/presence check
  if [[ ! -f "${CERT_PATH}" || ! -f "${KEY_PATH}" ]]; then
    info "SSL certificates not found. Generating self-signed certificates for ${DOMAIN}..."
    FOSSILSAFE_CERT_DIR="${CERT_DIR}" bash "${SOURCE_ROOT}/scripts/setup/generate-cert.sh" "${DOMAIN}"
  fi

  if [[ "${UI_PORT}" != "443" ]]; then
    REDIRECT_TARGET="https://\$host:${UI_PORT}\$request_uri"
  else
    REDIRECT_TARGET="https://\$host\$request_uri"
  fi

  {
    # Always redirect HTTP to HTTPS
    cat <<EOF
server {
  listen 80 default_server;
  listen [::]:80 default_server;
  server_name ${DOMAIN} _;
  return 301 ${REDIRECT_TARGET};
}
EOF

    cat <<EOF
server {
  listen ${UI_PORT} ssl http2;
  listen [::]:${UI_PORT} ssl http2;
  server_name ${DOMAIN};

  ssl_certificate ${CERT_PATH};
  ssl_certificate_key ${KEY_PATH};

  ssl_protocols TLSv1.2 TLSv1.3;
  ssl_ciphers ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:DHE-RSA-AES128-GCM-SHA256:DHE-RSA-AES256-GCM-SHA384;
  ssl_prefer_server_ciphers off;
  ssl_session_cache shared:SSL:10m;
  ssl_session_timeout 1d;
  ssl_session_tickets off;

  # Security Headers
  add_header X-Frame-Options DENY always;
  add_header X-Content-Type-Options nosniff always;
  add_header X-XSS-Protection "1; mode=block" always;
  add_header Strict-Transport-Security "max-age=31536000; includeSubDomains" always;
  add_header Content-Security-Policy "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self'; connect-src 'self' ws: wss:;" always;

  client_max_body_size 1024M;

  root ${WEB_ROOT};
  index index.html;

  location / {
    try_files \$uri /index.html;
  }

  location /api/ {
    proxy_pass http://127.0.0.1:${BACKEND_PORT};
    proxy_set_header Host \$http_host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_read_timeout 600s;
    proxy_send_timeout 600s;
    proxy_request_buffering off;
  }

  location /socket.io/ {
    proxy_pass http://127.0.0.1:${BACKEND_PORT};
    proxy_http_version 1.1;
    proxy_set_header Upgrade \$http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_set_header Host \$http_host;
    proxy_set_header X-Real-IP \$remote_addr;
    proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto \$scheme;
    proxy_read_timeout 3600s;
    proxy_send_timeout 3600s;
  }
}
EOF
  } > "${NGINX_CONF}"

  rm -f "${NGINX_SITES_ENABLED}/default"
  ln -sf "${NGINX_CONF}" "${NGINX_SITES_ENABLED}/fossilsafe.conf"

  if [[ -n "${EMAIL}" && "${DOMAIN}" != "fossilsafe.local" && "${DOMAIN}" != "localhost" && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
    info "Attempting to obtain Let's Encrypt certificate for ${DOMAIN}..."
    if command -v certbot >/dev/null; then
      if certbot --nginx --non-interactive --agree-tos --email "${EMAIL}" -d "${DOMAIN}"; then
        ok "Let's Encrypt certificate obtained and installed."
      else
        warn "Certbot failed to obtain a certificate. Falling back to self-signed."
      fi
    else
      warn "Certbot not found; skipping Let's Encrypt setup."
    fi
  fi

  if [[ "${HAVE_SYSTEMD}" -eq 1 && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
    if ! handle_port_conflict "${UI_PORT}" "ui"; then
      record_failure "handle_port_conflict ${UI_PORT} ui" 1
      exit 1
    fi
  fi
  if [[ "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
    nginx -t
    systemctl restart nginx
  fi
  ok "UI assets deployed and nginx configured."
else
  warn "Headless mode enabled; skipping UI deployment and nginx."
fi

if [[ "${HAVE_SYSTEMD}" -eq 1 && "${SKIP_SYSTEM_SERVICES}" -eq 0 ]]; then
  if ! systemctl enable --now "${SERVICE_NAME}" >/dev/null 2>&1; then
    err "Failed to enable/start fossilsafe.service."
    warn "systemctl status fossilsafe --no-pager -l"
    systemctl status fossilsafe --no-pager -l || true
    warn "journalctl -u fossilsafe -n 120 --no-pager -l"
    journalctl -u fossilsafe -n 120 --no-pager -l || true
    record_failure "systemctl enable --now fossilsafe.service" 1
    exit 1
  fi
fi

step_header "[12/${STEP_TOTAL}] Starting & verifying" \
  "Starting & verifying" \
  "Starts FossilSafe and confirms the backend is responding." \
  "The service failed to start or systemd could not enable it." \
  "Check: systemctl status fossilsafe.service"

if [[ "${SKIP_SYSTEM_SERVICES}" -eq 1 ]]; then
  info "FOSSILSAFE_SKIP_SYSTEM_SERVICES=1 set; skipping systemd service startup."
  if [[ "${INSTALL_MODE}" == "upgrade" ]]; then
    UPGRADE_IN_PROGRESS=0
  fi
elif [[ "${HAVE_SYSTEMD}" -eq 1 ]]; then
  SERVICE_ACTIVE="$(systemctl is-active "${SERVICE_NAME}" 2>/dev/null || true)"
  if [[ "${SERVICE_ACTIVE}" != "active" ]]; then
    err "FossilSafe service failed to start."
    warn "systemctl status fossilsafe --no-pager -l"
    systemctl status fossilsafe --no-pager -l || true
    warn "journalctl -u fossilsafe -n 120 --no-pager -l"
    journalctl -u fossilsafe -n 120 --no-pager -l || true
    record_failure "systemctl is-active fossilsafe.service" 1
    exit 1
  fi

  if wait_for_url "http://127.0.0.1:${BACKEND_PORT}/api/healthz" "Backend health endpoint" 60; then
    ok "Backend health endpoint is responding."
    SERVICE_HEALTHY=1
  else
    err "Backend did not become healthy."
    warn "journalctl -u fossilsafe -n 120 --no-pager -l"
    journalctl -u fossilsafe -n 120 --no-pager -l || true
    record_failure "curl http://127.0.0.1:${BACKEND_PORT}/api/healthz" 1
    exit 1
  fi

  if ! verify_installation; then
    warn "systemctl status fossilsafe --no-pager -l"
    systemctl status fossilsafe --no-pager -l || true
    warn "journalctl -u fossilsafe -n 120 --no-pager -l"
    journalctl -u fossilsafe -n 120 --no-pager -l || true
    record_failure "final verification" 1
    exit 1
  fi
else
  err "systemd not available; cannot verify service state."
  record_failure "systemd unavailable" 1
  exit 1
fi

if [[ "${SKIP_SYSTEM_SERVICES}" -eq 1 ]]; then
  info "FOSSILSAFE_SKIP_SYSTEM_SERVICES=1 set; skipping live smoke tests."
elif [[ -x "${SCRIPT_DIR}/smoke_test.sh" ]]; then
  info "Running smoke tests..."
  smoke_output="$(mktemp)"
  smoke_status=0
  smoke_env=(
    "API_KEY=${API_KEY}"
    "BACKEND_PORT=${BACKEND_PORT}"
    "UI_PORT=${UI_PORT}"
    "HEADLESS=${HEADLESS}"
    "PYTHON_BIN=${VENV_DIR}/bin/python"
  )
  set +e
  env "${smoke_env[@]}" "${SCRIPT_DIR}/smoke_test.sh" >"${smoke_output}" 2>&1
  smoke_status=$?
  set -e
  if [[ "${smoke_status}" -ne 0 ]]; then
    err "Smoke tests failed (exit ${smoke_status})."
    err "Smoke test command: env API_KEY=<redacted> BACKEND_PORT=${BACKEND_PORT} UI_PORT=${UI_PORT} HEADLESS=${HEADLESS} PYTHON_BIN=${VENV_DIR}/bin/python ${SCRIPT_DIR}/smoke_test.sh"
    err "Smoke test output (tail):"
    tail -n 120 "${smoke_output}" >&2 || true
    err "Rerun command: env API_KEY=<redacted> BACKEND_PORT=${BACKEND_PORT} UI_PORT=${UI_PORT} HEADLESS=${HEADLESS} PYTHON_BIN=${VENV_DIR}/bin/python ${SCRIPT_DIR}/smoke_test.sh"
    rm -f "${smoke_output}"
    record_failure "smoke tests" "${smoke_status}"
    exit "${smoke_status}"
  fi
  cat "${smoke_output}"
  rm -f "${smoke_output}"
  ok "Smoke tests passed."
else
  warn "Smoke test script not found at ${SCRIPT_DIR}/smoke_test.sh"
fi

if [[ "${INSTALL_MODE}" == "upgrade" ]]; then
  UPGRADE_IN_PROGRESS=0
fi

echo ""
ok "FossilSafe install complete."
exit 0
