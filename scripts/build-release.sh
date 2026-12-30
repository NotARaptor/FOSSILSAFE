#!/usr/bin/env bash
set -euo pipefail

# Build a self-contained FossilSafe prebuilt appliance release bundle.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

VERSION=""
FROM_WORKING_TREE=0
VERIFICATION_BUILD=0
OUT_DIR="${REPO_ROOT}/dist-releases"

usage() {
  cat <<EOF
Usage: $0 --version <version> [--from-working-tree] [--verification-build] [--output-dir <dir>]

Build a self-contained FossilSafe prebuilt appliance release archive.
Requires a clean, preserved, committed Git revision for official releases.

Options:
  --version <ver>       Release version string (e.g. 1.0.0 or 1.0.0-alpha.1)
  --from-working-tree   Build an unofficial -dirty.<shortsha> verification snapshot from local changes
  --verification-build  Mark a clean build as a non-official verification artifact (-verify.<shortsha>)
  --output-dir <dir>    Destination directory (default: dist-releases/)
  --help, -h            Show this help message
EOF
}

while [[ "$#" -gt 0 ]]; do
  case "$1" in
    --version)
      if [[ -z "${2:-}" ]]; then
        echo "ERROR: --version requires a value" >&2
        exit 1
      fi
      VERSION="$2"
      shift 2
      ;;
    --from-working-tree)
      FROM_WORKING_TREE=1
      shift
      ;;
    --verification-build)
      VERIFICATION_BUILD=1
      shift
      ;;
    --output-dir)
      if [[ -z "${2:-}" ]]; then
        echo "ERROR: --output-dir requires a value" >&2
        exit 1
      fi
      OUT_DIR="$2"
      shift 2
      ;;
    --help|-h)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: Unknown argument: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

if [[ -z "${VERSION}" ]]; then
  echo "ERROR: --version is required." >&2
  usage >&2
  exit 1
fi

if [[ ! "${VERSION}" =~ ^[A-Za-z0-9._+-]+$ ]]; then
  echo "ERROR: Invalid version format: ${VERSION}" >&2
  exit 1
fi

sha256_file() {
  local target="$1"
  if command -v sha256sum >/dev/null 2>&1; then
    sha256sum "${target}"
  else
    shasum -a 256 "${target}"
  fi
}

PYTHON_BIN="${FOSSILSAFE_PYTHON:-}"
if [[ -z "${PYTHON_BIN}" ]]; then
  if [[ -x "${REPO_ROOT}/.venv/bin/python" ]]; then
    PYTHON_BIN="${REPO_ROOT}/.venv/bin/python"
  elif [[ -x "${REPO_ROOT}/test_venv/bin/python" ]]; then
    PYTHON_BIN="${REPO_ROOT}/test_venv/bin/python"
  elif command -v python3 >/dev/null 2>&1; then
    PYTHON_BIN="$(command -v python3)"
  else
    echo "ERROR: python3 not found." >&2
    exit 1
  fi
fi

if ! "${PYTHON_BIN}" -c "import pytest" >/dev/null 2>&1; then
  echo "ERROR: pytest is not installed in ${PYTHON_BIN}. Install requirements-dev.txt first." >&2
  exit 1
fi

# Prefer Homebrew Node when available if default node on PATH is too old for Vite/jsdom.
if [[ -x /opt/homebrew/bin/node ]]; then
  current_node_major=0
  if command -v node >/dev/null 2>&1; then
    current_node_major="$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)"
  fi
  if [[ "${current_node_major}" -lt 22 ]]; then
    export PATH="/opt/homebrew/bin:${PATH}"
  fi
fi

command -v node >/dev/null 2>&1 || { echo "ERROR: node is required to build releases." >&2; exit 1; }
command -v npm >/dev/null 2>&1 || { echo "ERROR: npm is required to build releases." >&2; exit 1; }
command -v rsync >/dev/null 2>&1 || { echo "ERROR: rsync is required to assemble releases." >&2; exit 1; }

GIT_COMMIT="$(git -C "${REPO_ROOT}" rev-parse HEAD 2>/dev/null || echo "unknown")"
GIT_SHORT_SHA="$(git -C "${REPO_ROOT}" rev-parse --short=7 HEAD 2>/dev/null || echo "unknown")"
GIT_BRANCH="$(git -C "${REPO_ROOT}" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "unknown")"
DIRTY_STATUS="$(git -C "${REPO_ROOT}" status --porcelain --untracked-files=normal 2>/dev/null || true)"

if [[ "${FROM_WORKING_TREE}" -eq 0 && -n "${DIRTY_STATUS}" ]]; then
  echo "ERROR: Git working tree has uncommitted or untracked changes." >&2
  echo "Official release builds require a clean committed revision." >&2
  echo "Commit your changes first, or pass --from-working-tree for an unofficial snapshot." >&2
  exit 1
fi

OFFICIAL_RELEASE=1
VERIFICATION_ARTIFACT=0
EFFECTIVE_VERSION="${VERSION}"
if [[ "${FROM_WORKING_TREE}" -eq 1 ]]; then
  OFFICIAL_RELEASE=0
  VERIFICATION_ARTIFACT=1
  if [[ "${EFFECTIVE_VERSION}" != *"-dirty."* ]]; then
    EFFECTIVE_VERSION="${VERSION}-dirty.${GIT_SHORT_SHA}"
  fi
elif [[ "${VERIFICATION_BUILD}" -eq 1 ]]; then
  OFFICIAL_RELEASE=0
  VERIFICATION_ARTIFACT=1
  if [[ "${EFFECTIVE_VERSION}" != *"-verify."* ]]; then
    EFFECTIVE_VERSION="${VERSION}-verify.${GIT_SHORT_SHA}"
  fi
fi

WORK_ROOT="$(mktemp -d "${TMPDIR:-/tmp}/fossilsafe-release.XXXXXX")"
cleanup() {
  rm -rf "${WORK_ROOT}"
}
trap cleanup EXIT

BUILD_SRC="${WORK_ROOT}/src"
STAGE_ROOT="${WORK_ROOT}/stage"
APPLIANCE_NAME="fossilsafe-${EFFECTIVE_VERSION}"
APPLIANCE_DIR="${STAGE_ROOT}/${APPLIANCE_NAME}"
mkdir -p "${BUILD_SRC}" "${APPLIANCE_DIR}" "${OUT_DIR}"

echo "==> Staging source tree (official_release=${OFFICIAL_RELEASE}, version=${EFFECTIVE_VERSION})..."
if [[ "${FROM_WORKING_TREE}" -eq 1 ]]; then
  # Stage only existing files that would be proposed for Git. Omit deleted tracked
  # files, locally excluded reports, website sources and runtime state.
  git -C "${REPO_ROOT}" ls-files -co --exclude-standard -z | "${PYTHON_BIN}" -c '
import os, sys
root = sys.argv[1]
data = sys.stdin.buffer.read().split(b"\0")
out = [p for p in data if p and os.path.lexists(os.path.join(root.encode(), p))]
sys.stdout.buffer.write(b"\0".join(out) + (b"\0" if out else b""))
' "${REPO_ROOT}" > "${WORK_ROOT}/sources"
  rsync -a --from0 --files-from="${WORK_ROOT}/sources" \
    --exclude='.git' \
    --exclude='node_modules' \
    --exclude='frontend/dist' \
    --exclude='dist-releases' \
    --exclude='test_venv' \
    --exclude='venv' \
    --exclude='.venv' \
    --exclude='website' \
    --exclude='.pytest_cache' \
    --exclude='.hypothesis' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='*.pyo' \
    --exclude='*.db' \
    --exclude='*.db-*' \
    --exclude='*.key' \
    --exclude='*.pem' \
    --exclude='credential_key.bin' \
    --exclude='.flask_secret' \
    --exclude='.DS_Store' \
    --exclude='._*' \
    "${REPO_ROOT}/" "${BUILD_SRC}/"
else
  git -C "${REPO_ROOT}" archive HEAD | tar -x -C "${BUILD_SRC}"
fi

REPORT_PATH="${OUT_DIR}/${APPLIANCE_NAME}-test-report.txt"
: > "${REPORT_PATH}"
{
  echo "FossilSafe Release Build Test Report"
  echo "Version: ${EFFECTIVE_VERSION}"
  echo "OfficialRelease: ${OFFICIAL_RELEASE}"
  echo "VerificationArtifact: ${VERIFICATION_ARTIFACT}"
  echo "Commit: ${GIT_COMMIT}"
  echo "Branch: ${GIT_BRANCH}"
  echo "FromWorkingTree: ${FROM_WORKING_TREE}"
  echo "TimestampUTC: $(date -u +"%Y-%m-%dT%H:%M:%SZ")"
  echo "NodeVersion: $(node -v)"
  echo "PythonVersion: $("${PYTHON_BIN}" --version 2>&1)"
  echo ""
} >> "${REPORT_PATH}"

echo "==> Running frontend dependency install, lint, typecheck, Vitest suite, and production build..."
FRONTEND_LOG="${WORK_ROOT}/frontend.log"
(
  cd "${BUILD_SRC}/frontend"
  npm ci --no-audit --no-fund
  npm run lint
  npx tsc -b
  CI=true ./node_modules/.bin/vitest run
  npm run build
) 2>&1 | tee "${FRONTEND_LOG}"

{
  echo "=== FRONTEND GATE ==="
  cat "${FRONTEND_LOG}"
  echo ""
} >> "${REPORT_PATH}"

if [[ ! -f "${BUILD_SRC}/frontend/dist/index.html" ]]; then
  echo "ERROR: Frontend build did not produce dist/index.html." >&2
  exit 1
fi
if find "${BUILD_SRC}/frontend/dist" -type f \( -name '*.map' -o -name '*.test.*' -o -name '*.spec.*' \) | grep -q .; then
  echo "ERROR: Forbidden sourcemaps or test files found in frontend/dist/." >&2
  exit 1
fi
if grep -REiq "fonts\.googleapis\.com|fonts\.gstatic\.com|BEGIN PRIVATE KEY" "${BUILD_SRC}/frontend/dist"; then
  echo "ERROR: Forbidden external font reference or private key marker found in frontend/dist/." >&2
  exit 1
fi

echo "==> Running backend pytest suite..."
BACKEND_LOG="${WORK_ROOT}/backend.log"
(
  cd "${BUILD_SRC}"
  PYTHONPATH="${BUILD_SRC}" "${PYTHON_BIN}" -m pytest -rs backend/tests/
) 2>&1 | tee "${BACKEND_LOG}"

{
  echo "=== BACKEND PYTEST GATE ==="
  cat "${BACKEND_LOG}"
  echo ""
} >> "${REPORT_PATH}"

if grep -Eq "collected 0 items|no tests ran" "${BACKEND_LOG}"; then
  echo "ERROR: Backend pytest collected zero tests; aborting release build." >&2
  exit 1
fi

echo "==> Assembling strict allowlist appliance directory..."
cp -a "${BUILD_SRC}/install.sh" "${APPLIANCE_DIR}/install.sh"
chmod 0755 "${APPLIANCE_DIR}/install.sh"
cp -a "${BUILD_SRC}/requirements.txt" "${APPLIANCE_DIR}/requirements.txt"
cp -a "${BUILD_SRC}/gunicorn.conf.py" "${APPLIANCE_DIR}/gunicorn.conf.py"

for doc_file in LICENSE DCO.md THIRD_PARTY_NOTICES.md README.md ARCHITECTURE.md CONTRIBUTING.md; do
  if [[ -f "${BUILD_SRC}/${doc_file}" ]]; then
    cp -a "${BUILD_SRC}/${doc_file}" "${APPLIANCE_DIR}/${doc_file}"
  fi
done

if [[ -d "${BUILD_SRC}/docs" ]]; then
  rsync -a --exclude='.DS_Store' --exclude='._*' "${BUILD_SRC}/docs/" "${APPLIANCE_DIR}/docs/"
fi

if [[ -d "${BUILD_SRC}/assets" ]]; then
  rsync -a --exclude='.DS_Store' --exclude='._*' "${BUILD_SRC}/assets/" "${APPLIANCE_DIR}/assets/"
fi

rsync -a --exclude='.DS_Store' --exclude='._*' "${BUILD_SRC}/packaging/" "${APPLIANCE_DIR}/packaging/"

mkdir -p "${APPLIANCE_DIR}/scripts"
rsync -a \
  --exclude='e2e' \
  --exclude='build-release.sh' \
  --exclude='check_docs.py' \
  --exclude='generate-sbom.py' \
  --exclude='get-fossilsafe.sh' \
  --exclude='schemas' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.pyo' \
  --exclude='.DS_Store' \
  --exclude='._*' \
  "${BUILD_SRC}/scripts/" "${APPLIANCE_DIR}/scripts/"

rsync -a \
  --exclude='tests' \
  --exclude='generate_openapi.py' \
  --exclude='__pycache__' \
  --exclude='*.pyc' \
  --exclude='*.pyo' \
  --exclude='*.db' \
  --exclude='*.db-*' \
  --exclude='*.key' \
  --exclude='*.pem' \
  --exclude='*.bin' \
  --exclude='.DS_Store' \
  --exclude='._*' \
  "${BUILD_SRC}/backend/" "${APPLIANCE_DIR}/backend/"

mkdir -p "${APPLIANCE_DIR}/frontend"
rsync -a \
  --exclude='*.map' \
  --exclude='.DS_Store' \
  --exclude='._*' \
  "${BUILD_SRC}/frontend/dist/" "${APPLIANCE_DIR}/frontend/dist/"

echo "==> Generating and schema-validating SBOM.cdx.json, DEPENDENCY_INVENTORY.json, and RELEASE_MANIFEST.json..."
SBOM_ARGS=(
  --repo-root "${BUILD_SRC}"
  --output-dir "${APPLIANCE_DIR}"
  --version "${EFFECTIVE_VERSION}"
  --commit "${GIT_COMMIT}"
  --validate
)
if [[ "${VERIFICATION_ARTIFACT}" -eq 1 ]]; then
  SBOM_ARGS+=(--verification-build)
elif [[ "${OFFICIAL_RELEASE}" -eq 1 ]]; then
  SBOM_ARGS+=(--official-release)
fi
"${PYTHON_BIN}" "${BUILD_SRC}/scripts/generate-sbom.py" "${SBOM_ARGS[@]}"

FS_APPLIANCE_DIR="${APPLIANCE_DIR}" \
FS_VERSION="${EFFECTIVE_VERSION}" \
FS_COMMIT="${GIT_COMMIT}" \
FS_BRANCH="${GIT_BRANCH}" \
FS_OFFICIAL_RELEASE="${OFFICIAL_RELEASE}" \
FS_VERIFICATION_ARTIFACT="${VERIFICATION_ARTIFACT}" \
FS_FROM_WORKING_TREE="${FROM_WORKING_TREE}" \
"${PYTHON_BIN}" - <<'PY'
import datetime
import hashlib
import json
import os
import pathlib

appliance_dir = pathlib.Path(os.environ["FS_APPLIANCE_DIR"])
version = os.environ["FS_VERSION"]
git_commit = os.environ["FS_COMMIT"]
git_branch = os.environ["FS_BRANCH"]
official_release = os.environ["FS_OFFICIAL_RELEASE"] == "1"
verification_artifact = os.environ["FS_VERIFICATION_ARTIFACT"] == "1"
from_working_tree = os.environ["FS_FROM_WORKING_TREE"] == "1"

# Release manifest with SHA-256 checksums for every included file (except RELEASE_MANIFEST.json itself)
files_manifest = {}
for path in sorted(appliance_dir.rglob("*")):
    if not path.is_file():
        continue
    rel = path.relative_to(appliance_dir).as_posix()
    if rel == "RELEASE_MANIFEST.json":
        continue
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    files_manifest[rel] = {
        "sha256": h.hexdigest(),
        "size": path.stat().st_size,
    }

manifest = {
    "version": version,
    "official_release": official_release,
    "verification_artifact": verification_artifact,
    "commit": git_commit,
    "branch": git_branch,
    "from_working_tree": from_working_tree,
    "built_at_utc": datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z"),
    "prebuilt_ui": True,
    "python_requires": "3.11+",
    "file_count": len(files_manifest),
    "files": files_manifest,
}
(appliance_dir / "RELEASE_MANIFEST.json").write_text(
    json.dumps(manifest, indent=2, sort_keys=True) + "\n",
    encoding="utf-8",
)
PY

TARBALL_NAME="${APPLIANCE_NAME}.tar.gz"
ARCHIVE_PATH="${OUT_DIR}/${TARBALL_NAME}"
rm -f "${ARCHIVE_PATH}" "${ARCHIVE_PATH}.sha256"

echo "==> Creating archive ${ARCHIVE_PATH}..."
TAR_EXTRA_FLAGS=()
if tar --version 2>/dev/null | grep -qi "bsdtar"; then
  TAR_EXTRA_FLAGS+=(--no-mac-metadata --no-xattrs)
fi
COPYFILE_DISABLE=1 tar "${TAR_EXTRA_FLAGS[@]}" -czf "${ARCHIVE_PATH}" -C "${STAGE_ROOT}" "${APPLIANCE_NAME}"
(
  cd "${OUT_DIR}"
  sha256_file "${TARBALL_NAME}" > "${TARBALL_NAME}.sha256"
)

echo "==> Auditing tarball contents..."
TAR_LISTING="${WORK_ROOT}/tar_contents.txt"
tar -tzf "${ARCHIVE_PATH}" > "${TAR_LISTING}"

for required_rel in \
  "${APPLIANCE_NAME}/install.sh" \
  "${APPLIANCE_NAME}/scripts/install.sh" \
  "${APPLIANCE_NAME}/scripts/setup/fossilsafe-priv" \
  "${APPLIANCE_NAME}/scripts/setup/fossilsafe-worker.service" \
  "${APPLIANCE_NAME}/scripts/reassemble_split.py" \
  "${APPLIANCE_NAME}/requirements.txt" \
  "${APPLIANCE_NAME}/gunicorn.conf.py" \
  "${APPLIANCE_NAME}/LICENSE" \
  "${APPLIANCE_NAME}/DCO.md" \
  "${APPLIANCE_NAME}/THIRD_PARTY_NOTICES.md" \
  "${APPLIANCE_NAME}/docs/README.md" \
  "${APPLIANCE_NAME}/docs/API.md" \
  "${APPLIANCE_NAME}/assets/logo.svg" \
  "${APPLIANCE_NAME}/backend/lto_backend_main.py" \
  "${APPLIANCE_NAME}/backend/terminal_console.py" \
  "${APPLIANCE_NAME}/backend/worker/daemon.py" \
  "${APPLIANCE_NAME}/backend/services/move_service.py" \
  "${APPLIANCE_NAME}/backend/services/recovery_kit_service.py" \
  "${APPLIANCE_NAME}/backend/tape/probe.py" \
  "${APPLIANCE_NAME}/backend/openapi.json" \
  "${APPLIANCE_NAME}/frontend/dist/index.html" \
  "${APPLIANCE_NAME}/RELEASE_MANIFEST.json" \
  "${APPLIANCE_NAME}/DEPENDENCY_INVENTORY.json" \
  "${APPLIANCE_NAME}/SBOM.cdx.json"
do
  if ! grep -qx "${required_rel}" "${TAR_LISTING}"; then
    echo "ERROR: Required release file missing from tarball: ${required_rel}" >&2
    exit 1
  fi
done

FORBIDDEN_REGEX='(devtools/|hardware_acceptance_report|hardware_remediation_closure_report\.md|features\.md|next_features_holiday_update\.md|\.git(/|$)|node_modules/|backend/tests/|backend/generate_openapi\.py|frontend/src/|frontend/package\.json|frontend/package-lock\.json|requirements-dev\.txt|scripts/e2e/|scripts/build-release\.sh|scripts/check_docs\.py|scripts/generate-sbom\.py|scripts/schemas/|documentation_closure_report\.md|archive_move_implementation_plan\.md|/website/|^[^/]+/tests/|\.map$|\.db($|-)|\.key$|\.pem$|credential_key\.bin|\.flask_secret|test_venv/|/venv/|/\.DS_Store|/\._)'
if grep -E "${FORBIDDEN_REGEX}" "${TAR_LISTING}"; then
  echo "ERROR: Forbidden dev/test/secret file(s) found in release tarball!" >&2
  exit 1
fi

echo ""
echo "Release build succeeded:"
echo "  Archive:    ${ARCHIVE_PATH}"
echo "  SHA-256:    ${ARCHIVE_PATH}.sha256"
echo "  TestReport: ${REPORT_PATH}"
cat "${ARCHIVE_PATH}.sha256"
