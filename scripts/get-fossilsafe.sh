#!/usr/bin/env bash
set -euo pipefail
umask 022

REPO="${FOSSILSAFE_REPO:-NotARaptor/FOSSILSAFE}"
VERSION="${FOSSILSAFE_VERSION:-}"
DRY_RUN="${FOSSILSAFE_DRY_RUN:-0}"

err() { echo "ERROR: $*" >&2; }
info() { echo "==> $*"; }
fail() { err "$*"; exit 1; }

if [[ ! "${REPO}" =~ ^[A-Za-z0-9._-]+/[A-Za-z0-9._-]+$ ]]; then
  fail "Invalid repository slug: ${REPO}"
fi

for cmd in curl tar mktemp; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    fail "Required command '${cmd}' is not installed."
  fi
done

if command -v sha256sum >/dev/null 2>&1; then
  SHA256_CHECK_CMD=(sha256sum -c)
elif command -v shasum >/dev/null 2>&1; then
  SHA256_CHECK_CMD=(shasum -a 256 -c)
else
  fail "Required command 'sha256sum' or 'shasum' is not installed."
fi

if [[ "${DRY_RUN}" != "1" && "${EUID}" -ne 0 ]]; then
  fail "Please run as root (for example: curl -fsSL https://raw.githubusercontent.com/${REPO}/main/scripts/get-fossilsafe.sh | sudo bash)."
fi

resolve_latest_version() {
  local api_url="https://api.github.com/repos/${REPO}/releases?per_page=5"
  local payload=""
  payload="$(curl -fsSL -H "Accept: application/vnd.github+json" "${api_url}")" || fail "Failed to query latest release metadata from GitHub."

  local tag=""
  if command -v python3 >/dev/null 2>&1; then
    tag="$(RELEASE_JSON="${payload}" python3 - <<'PY'
import json, os, sys
try:
    releases = json.loads(os.environ["RELEASE_JSON"])
    if isinstance(releases, list):
        for rel in releases:
            if isinstance(rel, dict) and not rel.get("draft") and not rel.get("prerelease"):
                t = str(rel.get("tag_name") or "").strip()
                if t:
                    print(t)
                    sys.exit(0)
except Exception:
    pass
sys.exit(1)
PY
    )" || true
  else
    tag="$(printf '%s' "${payload}" | sed -n 's/.*"tag_name":[[:space:]]*"\([^"]*\)".*/\1/p' | head -n 1)"
  fi

  if [[ -z "${tag}" ]]; then
    fail "Could not resolve any published release tag for ${REPO}."
  fi
  printf '%s' "${tag#v}"
}

if [[ -z "${VERSION}" ]]; then
  info "Resolving newest FossilSafe release..."
  VERSION="$(resolve_latest_version)"
else
  VERSION="${VERSION#v}"
fi

if [[ -z "${VERSION}" || ! "${VERSION}" =~ ^[0-9A-Za-z][0-9A-Za-z._+-]*$ || "${VERSION}" == *".."* ]]; then
  fail "Invalid release version string: '${VERSION}'"
fi

TAG="v${VERSION}"
ARCHIVE_NAME="fossilsafe-${VERSION}.tar.gz"
SHA_NAME="${ARCHIVE_NAME}.sha256"
BASE_URL="https://github.com/${REPO}/releases/download/${TAG}"

WORK_DIR="$(mktemp -d /tmp/fossilsafe-get.XXXXXX)"
cleanup() {
  rm -rf "${WORK_DIR}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

info "Downloading FossilSafe ${TAG}..."
curl -fsSL "${BASE_URL}/${ARCHIVE_NAME}" -o "${WORK_DIR}/${ARCHIVE_NAME}" || fail "Failed to download ${ARCHIVE_NAME}."
curl -fsSL "${BASE_URL}/${SHA_NAME}" -o "${WORK_DIR}/${SHA_NAME}" || fail "Failed to download ${SHA_NAME}."

info "Verifying SHA-256 checksum..."
if ! awk -v name="${ARCHIVE_NAME}" '
  BEGIN { lines = 0; valid = 0 }
  {
    sub(/\r$/, "")
    if ($0 ~ /^[[:space:]]*$/) next
    lines++
    if (NF == 2 && $1 ~ /^[0-9a-fA-F]{64}$/ && ($2 == name || $2 == ("*" name))) valid++
  }
  END { exit !(lines == 1 && valid == 1) }
' "${WORK_DIR}/${SHA_NAME}"; then
  fail "Checksum file ${SHA_NAME} is malformed or does not match ${ARCHIVE_NAME}."
fi

(
  cd "${WORK_DIR}"
  "${SHA256_CHECK_CMD[@]}" "${SHA_NAME}"
) || fail "SHA-256 verification failed for ${ARCHIVE_NAME}."

if tar -tzf "${WORK_DIR}/${ARCHIVE_NAME}" | grep -Eq '(^/|(^|/)\.\.(/|$))'; then
  fail "Release archive contains unsafe paths; aborting."
fi

tar -xzf "${WORK_DIR}/${ARCHIVE_NAME}" -C "${WORK_DIR}"
EXTRACT_DIR="${WORK_DIR}/fossilsafe-${VERSION}"
if [[ ! -f "${EXTRACT_DIR}/RELEASE_MANIFEST.json" || ! -x "${EXTRACT_DIR}/install.sh" ]]; then
  fail "Extracted archive is missing RELEASE_MANIFEST.json or executable install.sh."
fi

if [[ "${DRY_RUN}" == "1" ]]; then
  info "Verified FossilSafe ${VERSION} in ${EXTRACT_DIR} (dry-run mode)."
  exit 0
fi

info "Launching FossilSafe ${VERSION} installer..."
cd "${EXTRACT_DIR}"
install_status=0
if [[ ! -t 0 && -r /dev/tty ]]; then
  ./install.sh "$@" < /dev/tty || install_status=$?
else
  ./install.sh "$@" || install_status=$?
fi
exit "${install_status}"
