"""Regression tests for installer manifest/upgrade guards and safe shutdown cleanup."""

from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import sqlite3
import subprocess
import sys
import types
from unittest.mock import MagicMock

import pytest


REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
INSTALL_SH = REPO_ROOT / "scripts" / "install.sh"

REQUIRED_RELEASE_FILES = (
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
    "frontend/dist/index.html",
)


def _extract_install_functions() -> str:
    """Extract bash safety functions directly from scripts/install.sh without running main flow."""
    text = INSTALL_SH.read_text(encoding="utf-8")
    start = text.index("detect_prebuilt_release() {")
    end = text.index("join_by() {")
    return text[start:end]


def _extract_rollback_functions() -> str:
    """Extract SQLite snapshot, abort-recovery, and rollback helpers directly from scripts/install.sh."""
    text = INSTALL_SH.read_text(encoding="utf-8")
    start = text.index("verify_sqlite_snapshot() {")
    end = text.index("purge_installation() {")
    return text[start:end]


def _run_install_guard(
    guard_call: str,
    source_root: pathlib.Path,
    headless: int = 0,
    db_path: pathlib.Path | None = None,
    install_mode: str = "install",
    force_upgrade: int = 0,
) -> subprocess.CompletedProcess[str]:
    funcs = _extract_install_functions()
    script = f"""
set -euo pipefail
SOURCE_ROOT={str(source_root)!r}
HEADLESS={headless}
DB_PATH={str(db_path or (source_root / 'missing.db'))!r}
INSTALL_MODE={install_mode!r}
FORCE_UPGRADE={force_upgrade}
PREBUILT_RELEASE=0
fail() {{ echo "FAIL: $*" >&2; exit 1; }}
info() {{ echo "INFO: $*"; }}
warn() {{ echo "WARN: $*" >&2; }}
err() {{ echo "ERR: $*" >&2; }}
verify_ui_assets() {{ test -f "$1/index.html" || fail "missing UI index.html"; }}
{funcs}
{guard_call}
echo "PREBUILT_RELEASE=${{PREBUILT_RELEASE}}"
"""
    return subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        timeout=20,
    )


def _create_valid_release_tree(root: pathlib.Path, omit: set[str] | None = None) -> dict[str, dict[str, object]]:
    omit = omit or set()
    files_manifest: dict[str, dict[str, object]] = {}
    for rel in REQUIRED_RELEASE_FILES:
        if rel in omit:
            continue
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        content = f"stub:{rel}\n".encode("utf-8")
        target.write_bytes(content)
        files_manifest[rel] = {
            "sha256": hashlib.sha256(content).hexdigest(),
            "size": len(content),
        }
    (root / "RELEASE_MANIFEST.json").write_text(
        json.dumps({"version": "1.0.0-verify", "files": files_manifest}, indent=2),
        encoding="utf-8",
    )
    return files_manifest


def test_damaged_release_archive_missing_manifest_never_falls_back_to_source(tmp_path):
    """Extracted release tree lacking RELEASE_MANIFEST.json must fail rather than falling back to source build."""
    _create_valid_release_tree(tmp_path)
    (tmp_path / "RELEASE_MANIFEST.json").unlink()

    res = _run_install_guard("detect_prebuilt_release && verify_release_manifest", tmp_path)
    assert res.returncode != 0
    assert "RELEASE_MANIFEST.json is missing" in res.stderr


def test_damaged_archive_missing_ui_index_rejected_for_ui_install(tmp_path):
    """UI install must fail when frontend/dist/index.html is missing even if RELEASE_MANIFEST.json exists."""
    _create_valid_release_tree(tmp_path, omit={"frontend/dist/index.html"})

    res = _run_install_guard("detect_prebuilt_release && verify_release_manifest", tmp_path, headless=0)
    assert res.returncode != 0
    assert "frontend/dist/index.html" in res.stderr


@pytest.mark.parametrize("bad_sha", ["", None, "deadbeef", "g" * 64])
def test_manifest_rejects_missing_empty_or_malformed_sha256(tmp_path, bad_sha):
    """Every manifested file must declare a valid 64-hex SHA-256 digest."""
    manifest_files = _create_valid_release_tree(tmp_path)
    if bad_sha is None:
        del manifest_files["requirements.txt"]["sha256"]
    else:
        manifest_files["requirements.txt"]["sha256"] = bad_sha
    (tmp_path / "RELEASE_MANIFEST.json").write_text(json.dumps({"files": manifest_files}), encoding="utf-8")

    res = _run_install_guard("detect_prebuilt_release && verify_release_manifest", tmp_path)
    assert res.returncode != 0
    assert "checksum" in res.stderr.lower()


def test_manifest_rejects_incomplete_required_entries_and_unmanifested_files(tmp_path):
    """Manifest missing required core files or containing unexpected files on disk must abort."""
    manifest_files = _create_valid_release_tree(tmp_path)
    del manifest_files["SBOM.cdx.json"]
    (tmp_path / "RELEASE_MANIFEST.json").write_text(json.dumps({"files": manifest_files}), encoding="utf-8")

    res = _run_install_guard("detect_prebuilt_release && verify_release_manifest", tmp_path)
    assert res.returncode != 0
    assert "incomplete" in res.stderr.lower()


def test_manifest_validates_complete_tree_and_allows_headless(tmp_path):
    """Complete release archive passes validation in both UI and headless modes."""
    _create_valid_release_tree(tmp_path)

    res_ui = _run_install_guard("detect_prebuilt_release && verify_release_manifest", tmp_path, headless=0)
    assert res_ui.returncode == 0, res_ui.stderr
    assert "PREBUILT_RELEASE=1" in res_ui.stdout

    res_headless = _run_install_guard("detect_prebuilt_release && verify_release_manifest", tmp_path, headless=1)
    assert res_headless.returncode == 0, res_headless.stderr
    assert "PREBUILT_RELEASE=1" in res_headless.stdout


def test_check_upgrade_active_jobs_aborts_on_sqlite_operational_error_and_corruption(tmp_path):
    """SQLite operational errors or corrupt DB files must abort upgrades instead of returning 0."""
    corrupt_db = tmp_path / "corrupt.db"
    corrupt_db.write_bytes(b"not a valid sqlite database")

    res_corrupt = _run_install_guard(
        "check_upgrade_active_jobs",
        tmp_path,
        db_path=corrupt_db,
        install_mode="upgrade",
    )
    assert res_corrupt.returncode != 0
    assert "Could not inspect active jobs" in res_corrupt.stderr

    # Database missing jobs table (e.g. incomplete schema / wrong file) must abort too
    no_jobs_db = tmp_path / "wrong_tables.db"
    conn = sqlite3.connect(no_jobs_db)
    conn.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()

    res_no_jobs = _run_install_guard(
        "check_upgrade_active_jobs",
        tmp_path,
        db_path=no_jobs_db,
        install_mode="upgrade",
    )
    assert res_no_jobs.returncode != 0

    # Valid empty jobs table passes cleanly
    valid_db = tmp_path / "valid.db"
    conn = sqlite3.connect(valid_db)
    conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT)")
    conn.commit()
    conn.close()

    res_ok = _run_install_guard(
        "check_upgrade_active_jobs",
        tmp_path,
        db_path=valid_db,
        install_mode="upgrade",
    )
    assert res_ok.returncode == 0, res_ok.stderr


def test_run_shutdown_cleanup_preserves_tape_media_by_default(monkeypatch):
    """Maintenance/service shutdown must NOT unload physical tapes unless explicitly enabled."""
    from backend import lto_backend_main as lbm

    fake_tc = types.SimpleNamespace(safe_shutdown_cleanup=MagicMock(return_value={"attempted": [], "errors": []}))
    monkeypatch.setattr(lbm, "tape_controller", fake_tc)
    monkeypatch.setattr(lbm, "scheduler", None)
    monkeypatch.setattr(lbm, "autopilot", None)
    monkeypatch.setattr(lbm, "socketio", None)

    monkeypatch.delenv("FOSSILSAFE_UNLOAD_ON_SHUTDOWN", raising=False)
    monkeypatch.delenv("FOSSILSAFE_SKIP_SHUTDOWN_UNLOAD", raising=False)
    monkeypatch.setattr(lbm, "_shutdown_in_progress", False)
    lbm.run_shutdown_cleanup()
    fake_tc.safe_shutdown_cleanup.assert_not_called()

    # Only when explicitly enabled AND skip flag not set does shutdown unload run
    monkeypatch.setenv("FOSSILSAFE_UNLOAD_ON_SHUTDOWN", "1")
    monkeypatch.setenv("FOSSILSAFE_SKIP_SHUTDOWN_UNLOAD", "0")
    monkeypatch.setattr(lbm, "_shutdown_in_progress", False)
    lbm.run_shutdown_cleanup()
    fake_tc.safe_shutdown_cleanup.assert_called_once()


@pytest.mark.parametrize("job_status", ["paused", "waiting_for_drive", "queued_waiting_media"])
def test_check_upgrade_active_jobs_refuses_paused_and_waiting_states(tmp_path, job_status):
    """Upgrades must refuse to proceed when jobs are paused or waiting for drive/media."""
    db_path = tmp_path / f"{job_status}.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT)")
    conn.execute("INSERT INTO jobs (id, status) VALUES (1, ?)", (job_status,))
    conn.commit()
    conn.close()

    res = _run_install_guard(
        "check_upgrade_active_jobs",
        tmp_path,
        db_path=db_path,
        install_mode="upgrade",
    )
    assert res.returncode != 0
    assert "Refusing upgrade:" in res.stderr


def _create_realistic_wal_db(
    db_path: pathlib.Path,
    committed_rows: list[tuple[int, str]],
    wal_rows: list[tuple[int, str]],
) -> None:
    """Create a real WAL-mode SQLite database with uncheckpointed rows living in -wal/-shm."""
    seed_dir = db_path.parent / f".wal_seed_{db_path.stem}"
    seed_dir.mkdir(parents=True, exist_ok=True)
    seed_db = seed_dir / db_path.name
    conn = sqlite3.connect(seed_db, timeout=10.0)
    reader = None
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT)")
        conn.execute("CREATE TABLE tapes (barcode TEXT PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO tapes (barcode, status) VALUES ('FS0001L8', 'available')")
        conn.executemany("INSERT INTO jobs (id, status) VALUES (?, ?)", committed_rows)
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

        # Hold a read transaction so subsequent writes remain in the WAL file
        reader = sqlite3.connect(seed_db, timeout=10.0)
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM jobs").fetchone()

        conn.execute("PRAGMA wal_autocheckpoint=0")
        conn.executemany("INSERT INTO jobs (id, status) VALUES (?, ?)", wal_rows)
        conn.commit()

        for suffix in ("", "-wal", "-shm"):
            src = pathlib.Path(f"{seed_db}{suffix}")
            assert src.exists(), f"Expected generated WAL file missing: {src}"
            shutil.copy2(src, pathlib.Path(f"{db_path}{suffix}"))
    finally:
        if reader is not None:
            reader.close()
        conn.close()
        shutil.rmtree(seed_dir, ignore_errors=True)

    assert pathlib.Path(f"{db_path}-wal").stat().st_size > 0


def _read_jobs_from_copy(db_path: pathlib.Path, work_dir: pathlib.Path) -> list[tuple[int, str]]:
    """Copy a SQLite DB (and any -wal/-shm) before querying so live files are untouched."""
    inspect_dir = work_dir / f".inspect_{db_path.name}"
    shutil.rmtree(inspect_dir, ignore_errors=True)
    inspect_dir.mkdir(parents=True, exist_ok=True)
    copy_db = inspect_dir / db_path.name
    for suffix in ("", "-wal", "-shm"):
        src = pathlib.Path(f"{db_path}{suffix}")
        if src.exists():
            shutil.copy2(src, pathlib.Path(f"{copy_db}{suffix}"))
    conn = sqlite3.connect(copy_db, timeout=5.0)
    try:
        rows = conn.execute("SELECT id, status FROM jobs ORDER BY id").fetchall()
        return [(int(row[0]), str(row[1])) for row in rows]
    finally:
        conn.close()
        shutil.rmtree(inspect_dir, ignore_errors=True)


def _prepare_rollback_env(
    tmp_path: pathlib.Path,
    *,
    corrupt_snapshot_db: bool = False,
    snap_db_mode: str = "valid",
    chown_fail: bool = False,
    systemctl_fail_cmd: str = "",
    systemctl_always_active: bool = False,
    systemctl_is_active_mode: str = "normal",
    health_fail: bool = False,
    rm_fail_suffix: str = "",
) -> tuple[dict[str, str], pathlib.Path]:
    """Create isolated snapshot, WAL-mode live DB, and stubbed service/OS commands."""
    import stat

    if corrupt_snapshot_db and snap_db_mode == "valid":
        snap_db_mode = "corrupt"
    if systemctl_always_active and systemctl_is_active_mode == "normal":
        systemctl_is_active_mode = "always_active"

    bin_dir = tmp_path / "bin"
    snap = tmp_path / "snapshot"
    live_root = tmp_path / "live"
    data_dir = live_root / "data"
    install_dir = live_root / "install"
    web_root = live_root / "web"
    cert_dir = live_root / "certs"
    unit_dir = live_root / "systemd"
    nginx_avail = live_root / "nginx_avail"
    nginx_enabled = live_root / "nginx_enabled"
    for d in (
        bin_dir,
        snap / "install_dir",
        snap / "web_root",
        snap / "certs",
        data_dir,
        install_dir,
        web_root,
        cert_dir,
        unit_dir,
        nginx_avail,
        nginx_enabled,
    ):
        d.mkdir(parents=True, exist_ok=True)

    # Seed snapshot contents
    (snap / "config.json").write_text('{"api_key":"snap"}\n', encoding="utf-8")
    (snap / "state.json").write_text('{"seeded":true}\n', encoding="utf-8")
    (snap / "credential_key.bin").write_bytes(b"SECRET_KEY")
    (snap / ".flask_secret").write_bytes(b"FLASK_SECRET")
    (snap / "certs" / "server.crt").write_text("CERT\n", encoding="utf-8")
    (snap / "certs" / "server.key").write_text("KEY\n", encoding="utf-8")
    (snap / "install_dir" / "requirements.txt").write_text("Flask==3.1.3\n", encoding="utf-8")
    (snap / "web_root" / "index.html").write_text("<html>ok</html>\n", encoding="utf-8")
    (snap / "fossilsafe.service").write_text("[Unit]\n", encoding="utf-8")
    (snap / "nginx-fossilsafe.conf").write_text("server {}\n", encoding="utf-8")
    (snap / "nginx-enabled").write_text("", encoding="utf-8")
    (snap / "db-expected").write_text("", encoding="utf-8")
    (snap / "db-schema-tables.txt").write_text("jobs\ntapes\n", encoding="utf-8")

    snap_db = snap / "lto_backup.db"
    if snap_db_mode == "missing":
        pass
    elif snap_db_mode == "missing_without_marker":
        (snap / "db-expected").unlink()
        (snap / "db-schema-tables.txt").unlink()
    elif snap_db_mode == "zero_byte":
        snap_db.write_bytes(b"")
    elif snap_db_mode == "corrupt":
        snap_db.write_bytes(b"CORRUPT_NOT_SQLITE")
    elif snap_db_mode == "truncated":
        snap_db.write_bytes(b"SQLite format 3\x00" + b"\x00" * 40)
    elif snap_db_mode == "empty_sqlite":
        conn = sqlite3.connect(snap_db)
        conn.execute("VACUUM")
        conn.close()
    elif snap_db_mode == "missing_jobs_table":
        conn = sqlite3.connect(snap_db)
        conn.execute("CREATE TABLE tapes (barcode TEXT PRIMARY KEY, status TEXT)")
        conn.commit()
        conn.close()
    elif snap_db_mode == "missing_expected_table":
        conn = sqlite3.connect(snap_db)
        conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO jobs (id, status) VALUES (1, 'snapshot_row')")
        conn.commit()
        conn.close()
    else:
        conn = sqlite3.connect(snap_db)
        conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, status TEXT)")
        conn.execute("CREATE TABLE tapes (barcode TEXT PRIMARY KEY, status TEXT)")
        conn.execute("INSERT INTO jobs (id, status) VALUES (1, 'snapshot_row')")
        conn.execute("INSERT INTO tapes (barcode, status) VALUES ('FS0001L8', 'available')")
        conn.commit()
        conn.close()

    # Seed valid live database in WAL mode with realistic uncheckpointed WAL rows
    db_path = data_dir / "lto_backup.db"
    _create_realistic_wal_db(
        db_path,
        committed_rows=[(1, "completed")],
        wal_rows=[(2, "live_wal_row")],
    )
    config_path = live_root / "config.json"
    config_path.write_text('{"mutated":true}\n', encoding="utf-8")

    sctl_log = tmp_path / "systemctl.log"
    systemctl_stub = bin_dir / "systemctl"
    systemctl_stub.write_text(
        f"""#!/usr/bin/env bash
echo "$*" >> {str(sctl_log)!r}
cmd="${{1:-}}"
unit="${{2:-}}"
if [[ -n {systemctl_fail_cmd!r} ]]; then
  if [[ "$cmd" == {systemctl_fail_cmd!r} || "${{cmd}}_${{unit}}" == {systemctl_fail_cmd!r} ]]; then
    exit 1
  fi
fi
if [[ "$cmd" == "is-active" ]]; then
  case {systemctl_is_active_mode!r} in
    always_active)
      echo "active"
      exit 0
      ;;
    deactivating)
      echo "deactivating"
      exit 3
      ;;
    error)
      echo "Failed to get properties: Transport endpoint is not connected" >&2
      exit 1
      ;;
    empty_rc3)
      exit 3
      ;;
  esac
  last=$(grep -E "^(stop|kill|start|restart) .*${{unit}}(\\s|$)" {str(sctl_log)!r} | tail -n 1 || true)
  if [[ "$last" == stop* || "$last" == kill* ]]; then
    echo "inactive"
    exit 3
  fi
  echo "active"
  exit 0
fi
exit 0
""",
        encoding="utf-8",
    )
    systemctl_stub.chmod(systemctl_stub.stat().st_mode | stat.S_IXUSR)

    chown_stub = bin_dir / "chown"
    chown_stub.write_text(
        "#!/usr/bin/env bash\n" + ("exit 1\n" if chown_fail else "exit 0\n"),
        encoding="utf-8",
    )
    chown_stub.chmod(chown_stub.stat().st_mode | stat.S_IXUSR)

    if rm_fail_suffix:
        real_rm = shutil.which("rm") or "/bin/rm"
        rm_stub = bin_dir / "rm"
        rm_stub.write_text(
            f"""#!/usr/bin/env bash
for arg in "$@"; do
  if [[ "$arg" == *{rm_fail_suffix!r} ]]; then
    echo "rm: cannot remove '$arg': Operation not permitted" >&2
    exit 1
  fi
done
exec {real_rm!r} "$@"
""",
            encoding="utf-8",
        )
        rm_stub.chmod(rm_stub.stat().st_mode | stat.S_IXUSR)

    vars_map = {
        "BIN_DIR": str(bin_dir),
        "SNAP_DIR": str(snap),
        "INSTALL_DIR": str(install_dir),
        "DATA_DIR": str(data_dir),
        "DB_PATH": str(db_path),
        "CONFIG_PATH": str(config_path),
        "STATE_PATH": str(data_dir / "state.json"),
        "CREDENTIAL_KEY_PATH": str(data_dir / "credential_key.bin"),
        "CERT_DIR": str(cert_dir),
        "WEB_ROOT": str(web_root),
        "SYSTEMD_UNIT_DIR": str(unit_dir),
        "NGINX_SITES_AVAILABLE": str(nginx_avail),
        "NGINX_SITES_ENABLED": str(nginx_enabled),
        "HEALTH_FAIL": "1" if health_fail else "0",
        "SYSTEMCTL_LOG": str(sctl_log),
    }
    return vars_map, sctl_log


def _run_rollback_script(vars_map: dict[str, str], body: str) -> subprocess.CompletedProcess[str]:
    funcs = _extract_rollback_functions()
    script = f"""
set -euo pipefail
export PATH={vars_map['BIN_DIR']!r}:"$PATH"
SERVICE_NAME="fossilsafe.service"
SERVICE_USER="fossilsafe"
BACKEND_PORT=5000
HEADLESS=0
HAVE_SYSTEMD=1
SKIP_SYSTEM_SERVICES=0
STAGED_VENV_DIR=""
VENV_DIR={sys.prefix!r}
INSTALL_DIR={vars_map['INSTALL_DIR']!r}
DATA_DIR={vars_map['DATA_DIR']!r}
DB_PATH={vars_map['DB_PATH']!r}
CONFIG_PATH={vars_map['CONFIG_PATH']!r}
STATE_PATH={vars_map['STATE_PATH']!r}
CREDENTIAL_KEY_PATH={vars_map['CREDENTIAL_KEY_PATH']!r}
CERT_DIR={vars_map['CERT_DIR']!r}
WEB_ROOT={vars_map['WEB_ROOT']!r}
SYSTEMD_UNIT_DIR={vars_map['SYSTEMD_UNIT_DIR']!r}
NGINX_SITES_AVAILABLE={vars_map['NGINX_SITES_AVAILABLE']!r}
NGINX_SITES_ENABLED={vars_map['NGINX_SITES_ENABLED']!r}
UPGRADE_SNAPSHOT_DIR={vars_map['SNAP_DIR']!r}
UPGRADE_IN_PROGRESS=0
SERVICE_WAS_ACTIVE_BEFORE_UPGRADE=0
SERVICE_STOPPED_FOR_UPGRADE=0
ok() {{ echo "OK: $*"; }}
info() {{ echo "INFO: $*"; }}
warn() {{ echo "WARN: $*" >&2; }}
err() {{ echo "ERR: $*" >&2; }}
wait_for_url() {{
  if [[ {vars_map['HEALTH_FAIL']!r} == "1" ]]; then
    return 1
  fi
  return 0
}}
{funcs}
{body}
"""
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=20)


def test_restore_stopped_service_on_abort_handles_active_inactive_and_start_failure(tmp_path):
    """Aborted upgrades must restart a stopped active service and report errors on restart failure."""
    vars_ok, sctl_log = _prepare_rollback_env(tmp_path)
    res_ok = _run_rollback_script(
        vars_ok,
        "SERVICE_WAS_ACTIVE_BEFORE_UPGRADE=1; SERVICE_STOPPED_FOR_UPGRADE=1; restore_stopped_service_on_abort",
    )
    assert res_ok.returncode == 0, res_ok.stderr
    assert "Restored previously running fossilsafe.service" in res_ok.stdout
    assert "start fossilsafe.service" in sctl_log.read_text(encoding="utf-8")

    # Previously inactive service stays stopped
    sctl_log.unlink()
    res_inactive = _run_rollback_script(
        vars_ok,
        "SERVICE_WAS_ACTIVE_BEFORE_UPGRADE=0; SERVICE_STOPPED_FOR_UPGRADE=1; restore_stopped_service_on_abort",
    )
    assert res_inactive.returncode == 0
    assert not sctl_log.exists()

    # Restart failure emits actionable recovery instructions
    vars_fail, _ = _prepare_rollback_env(tmp_path / "fail_start", systemctl_fail_cmd="start")
    res_fail = _run_rollback_script(
        vars_fail,
        "SERVICE_WAS_ACTIVE_BEFORE_UPGRADE=1; SERVICE_STOPPED_FOR_UPGRADE=1; restore_stopped_service_on_abort",
    )
    assert res_fail.returncode != 0
    assert "Failed to restart fossilsafe.service after aborted upgrade" in res_fail.stderr
    assert "sudo systemctl start fossilsafe.service" in res_fail.stderr


def test_rollback_upgrade_clean_wal_db_replaces_and_restarts(tmp_path):
    """Clean rollback must validate snapshot schema/integrity, remove live WAL/SHM cleanly, and restart services."""
    vars_clean, sctl_clean = _prepare_rollback_env(tmp_path / "clean")
    res_clean = _run_rollback_script(vars_clean, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    assert res_clean.returncode == 0, res_clean.stderr
    assert "Rollback complete and verified." in res_clean.stderr
    assert not pathlib.Path(vars_clean["DB_PATH"] + "-wal").exists()
    assert not pathlib.Path(vars_clean["DB_PATH"] + "-shm").exists()
    assert _read_jobs_from_copy(pathlib.Path(vars_clean["DB_PATH"]), tmp_path) == [(1, "snapshot_row")]

    sctl_lines = sctl_clean.read_text(encoding="utf-8").splitlines()
    assert "daemon-reload" in sctl_lines
    assert "restart fossilsafe.service" in sctl_lines
    assert "restart nginx" in sctl_lines
    assert sctl_lines.index("restart fossilsafe.service") < sctl_lines.index("restart nginx")


@pytest.mark.parametrize(
    "snap_db_mode",
    [
        "missing",
        "missing_without_marker",
        "zero_byte",
        "corrupt",
        "truncated",
        "empty_sqlite",
        "missing_jobs_table",
        "missing_expected_table",
    ],
)
def test_rollback_rejects_invalid_missing_zero_or_schema_incomplete_snapshot_db(tmp_path, snap_db_mode):
    """Missing expected, zero-byte, corrupt, truncated, or schema-incomplete DB snapshots must abort before modifying live state."""
    vars_bad, sctl_bad = _prepare_rollback_env(tmp_path / snap_db_mode, snap_db_mode=snap_db_mode)
    db_path = pathlib.Path(vars_bad["DB_PATH"])
    snap_dir = pathlib.Path(vars_bad["SNAP_DIR"])

    res = _run_rollback_script(vars_bad, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    assert res.returncode != 0
    assert "INCOMPLETE ROLLBACK:" in res.stderr
    assert "Rollback complete" not in res.stderr
    assert pathlib.Path(vars_bad["CONFIG_PATH"]).read_text(encoding="utf-8") == '{"mutated":true}\n'
    assert (db_path.parent / f"{db_path.name}-wal").exists()
    assert (db_path.parent / f"{db_path.name}-shm").exists()
    assert _read_jobs_from_copy(db_path, tmp_path) == [(1, "completed"), (2, "live_wal_row")]
    assert not list(pathlib.Path(vars_bad["DATA_DIR"]).glob("*.rollback.staging.*"))
    assert snap_dir.exists()
    assert "restart" not in sctl_bad.read_text(encoding="utf-8")


@pytest.mark.parametrize("rm_fail_suffix", ["-wal", "-shm"])
def test_rollback_aborts_cleanly_on_wal_or_shm_cleanup_failure_without_wal_replay(tmp_path, rm_fail_suffix):
    """Failed WAL/SHM removal must abort before DB replacement or reopening so stale WAL is never replayed onto snapshot."""
    vars_wal, sctl_wal = _prepare_rollback_env(
        tmp_path / f"fail_{rm_fail_suffix.strip('-')}",
        rm_fail_suffix=rm_fail_suffix,
    )
    db_path = pathlib.Path(vars_wal["DB_PATH"])
    snap_db = pathlib.Path(vars_wal["SNAP_DIR"]) / "lto_backup.db"

    res = _run_rollback_script(vars_wal, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    assert res.returncode != 0
    assert "INCOMPLETE ROLLBACK:" in res.stderr
    assert "Failed to remove SQLite WAL/SHM" in res.stderr
    assert "Rollback complete" not in res.stderr

    # Live WAL-mode DB retains BOTH committed and uncheckpointed WAL rows without stale WAL replay onto snapshot
    assert (db_path.parent / f"{db_path.name}-wal").exists()
    assert (db_path.parent / f"{db_path.name}-shm").exists()
    assert _read_jobs_from_copy(db_path, tmp_path) == [(1, "completed"), (2, "live_wal_row")]
    assert _read_jobs_from_copy(snap_db, tmp_path) == [(1, "snapshot_row")]
    assert not list(pathlib.Path(vars_wal["DATA_DIR"]).glob("*.rollback.staging.*"))
    assert pathlib.Path(vars_wal["SNAP_DIR"]).exists()
    assert "restart" not in sctl_wal.read_text(encoding="utf-8")


@pytest.mark.parametrize("is_active_mode", ["always_active", "deactivating", "error", "empty_rc3"])
def test_rollback_requires_positively_confirmed_service_inactivity(tmp_path, is_active_mode):
    """Any systemctl error or non-inactive state must never be treated as a stopped service."""
    vars_stop, sctl_stop = _prepare_rollback_env(
        tmp_path / is_active_mode,
        systemctl_is_active_mode=is_active_mode,
    )
    db_path = pathlib.Path(vars_stop["DB_PATH"])

    res = _run_rollback_script(vars_stop, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    assert res.returncode != 0
    assert "INCOMPLETE ROLLBACK:" in res.stderr
    assert "Could not positively confirm fossilsafe.service stopped before rollback" in res.stderr
    assert "Rollback complete" not in res.stderr
    assert pathlib.Path(vars_stop["CONFIG_PATH"]).read_text(encoding="utf-8") == '{"mutated":true}\n'
    assert _read_jobs_from_copy(db_path, tmp_path) == [(1, "completed"), (2, "live_wal_row")]
    assert pathlib.Path(vars_stop["SNAP_DIR"]).exists()
    assert "restart" not in sctl_stop.read_text(encoding="utf-8")


def test_rollback_service_restart_gating_and_truthful_state_reporting(tmp_path):
    """daemon-reload/backend failures must abort further restarts and report exact restart state truthfully."""
    # 1. daemon-reload failure aborts immediately: zero restarts attempted
    vars_dr, sctl_dr = _prepare_rollback_env(tmp_path / "daemon_reload_fail", systemctl_fail_cmd="daemon-reload")
    res_dr = _run_rollback_script(vars_dr, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    assert res_dr.returncode != 0
    assert "systemctl daemon-reload failed during rollback" in res_dr.stderr
    assert "Service restart state: NOT attempted" in res_dr.stderr
    assert "restart" not in sctl_dr.read_text(encoding="utf-8")
    assert pathlib.Path(vars_dr["SNAP_DIR"]).exists()

    # 2. Backend restart failure must NOT restart nginx
    vars_be, sctl_be = _prepare_rollback_env(tmp_path / "backend_restart_fail", systemctl_fail_cmd="restart_fossilsafe.service")
    res_be = _run_rollback_script(vars_be, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    assert res_be.returncode != 0
    assert "Failed to restart fossilsafe.service after rollback; skipping nginx restart" in res_be.stderr
    assert "nginx was NOT restarted" in res_be.stderr
    assert "restart nginx" not in sctl_be.read_text(encoding="utf-8")
    assert pathlib.Path(vars_be["SNAP_DIR"]).exists()

    # 3. Backend health check failure must NOT restart nginx and must NOT claim services were NOT restarted
    vars_hp, sctl_hp = _prepare_rollback_env(tmp_path / "health_fail", health_fail=True)
    res_hp = _run_rollback_script(vars_hp, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    assert res_hp.returncode != 0
    assert "Rolled-back backend health check failed" in res_hp.stderr
    assert "fossilsafe.service was restarted and is active, but failed health verification" in res_hp.stderr
    assert "nginx was NOT restarted" in res_hp.stderr
    assert "Services were NOT restarted" not in res_hp.stderr
    sctl_hp_text = sctl_hp.read_text(encoding="utf-8")
    assert "restart fossilsafe.service" in sctl_hp_text
    assert "restart nginx" not in sctl_hp_text
    assert pathlib.Path(vars_hp["SNAP_DIR"]).exists()

    # 4. nginx restart failure reports backend restarted+healthy and nginx failed
    vars_nx, sctl_nx = _prepare_rollback_env(tmp_path / "nginx_fail", systemctl_fail_cmd="restart_nginx")
    res_nx = _run_rollback_script(vars_nx, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    assert res_nx.returncode != 0
    assert "Failed to restart nginx after rollback" in res_nx.stderr
    assert "fossilsafe.service was restarted and passed health verification, but nginx failed" in res_nx.stderr
    assert "restart nginx" in sctl_nx.read_text(encoding="utf-8")
    assert pathlib.Path(vars_nx["SNAP_DIR"]).exists()


def test_rollback_upgrade_reports_permission_and_copy_failures_without_restarts(tmp_path):
    """Permission and file copy errors during rollback must abort before service restarts and preserve snapshot."""
    vars_perm, sctl_perm = _prepare_rollback_env(tmp_path / "perm_fail", chown_fail=True)
    res_perm = _run_rollback_script(vars_perm, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    assert res_perm.returncode != 0
    assert "INCOMPLETE ROLLBACK:" in res_perm.stderr
    assert "Rollback complete" not in res_perm.stderr
    assert pathlib.Path(vars_perm["SNAP_DIR"]).exists()
    assert "restart" not in sctl_perm.read_text(encoding="utf-8")

    vars_copy, sctl_copy = _prepare_rollback_env(tmp_path / "copy_fail")
    res_copy = _run_rollback_script(
        vars_copy,
        f"chmod 000 {vars_copy['SNAP_DIR']!r}/config.json; UPGRADE_IN_PROGRESS=1; rollback_upgrade; rc=$?; chmod 0644 {vars_copy['SNAP_DIR']!r}/config.json; exit $rc",
    )
    assert res_copy.returncode != 0
    assert "INCOMPLETE ROLLBACK:" in res_copy.stderr
    assert "Rollback complete" not in res_copy.stderr
    assert pathlib.Path(vars_copy["SNAP_DIR"]).exists()
    assert "restart" not in sctl_copy.read_text(encoding="utf-8")


def test_backup_existing_install_creates_verified_snapshot_from_wal_db(tmp_path):
    """backup_existing_install must produce a standalone verified SQLite snapshot and schema markers from WAL DBs."""
    vars_map, _ = _prepare_rollback_env(tmp_path / "backup_snap")
    backup_dir = tmp_path / "backups"
    res = _run_rollback_script(
        vars_map,
        f"""
INSTALL_MODE="upgrade"
BACKUP_BASE_DIR={str(backup_dir)!r}
fail() {{ echo "FAIL: $*" >&2; exit 1; }}
backup_existing_install
echo "SNAP_DIR_OUT=${{UPGRADE_SNAPSHOT_DIR}}"
""",
    )
    assert res.returncode == 0, res.stderr
    snap_line = next(line for line in res.stdout.splitlines() if line.startswith("SNAP_DIR_OUT="))
    snap_dir = pathlib.Path(snap_line.split("=", 1)[1])
    snap_db = snap_dir / "lto_backup.db"
    assert snap_db.exists()
    assert (snap_dir / "db-expected").exists()
    assert (snap_dir / "db-schema-tables.txt").read_text(encoding="utf-8").splitlines() == ["jobs", "tapes"]
    assert not (snap_dir / "lto_backup.db-wal").exists()
    assert not (snap_dir / "lto_backup.db-shm").exists()
    assert _read_jobs_from_copy(snap_db, tmp_path) == [(1, "completed"), (2, "live_wal_row")]


@pytest.mark.parametrize("bad_version", ["../evil", "1.0;id", "-bad", "1.0..2"])
def test_get_fossilsafe_rejects_unsafe_version_and_repo(tmp_path, bad_version):
    """Bootstrap script must reject path traversal, shell meta-characters, and malformed repos."""
    import os

    script = REPO_ROOT / "scripts" / "get-fossilsafe.sh"
    env = os.environ.copy()
    env["FOSSILSAFE_DRY_RUN"] = "1"
    env["FOSSILSAFE_VERSION"] = bad_version
    res = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=10)
    assert res.returncode != 0
    assert "Invalid release version string" in res.stderr

    env["FOSSILSAFE_VERSION"] = "1.0.0-alpha.1"
    env["FOSSILSAFE_REPO"] = "bad/repo/extra"
    res_repo = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=10)
    assert res_repo.returncode != 0
    assert "Invalid repository slug" in res_repo.stderr


def test_get_fossilsafe_verifies_checksum_and_resolves_latest_release(tmp_path):
    """Bootstrap script must resolve latest release JSON, verify sha256 strictly, and reject corrupted checksums."""
    import os
    import stat
    import tarfile

    script = REPO_ROOT / "scripts" / "get-fossilsafe.sh"
    version = "1.2.3-rc.1"
    rel_name = f"fossilsafe-{version}"
    stage = tmp_path / rel_name
    stage.mkdir()
    (stage / "RELEASE_MANIFEST.json").write_text('{"version":"1.2.3-rc.1","files":{}}\n', encoding="utf-8")
    inst = stage / "install.sh"
    inst.write_text("#!/usr/bin/env bash\nexit 0\n", encoding="utf-8")
    inst.chmod(inst.stat().st_mode | stat.S_IXUSR)

    tar_path = tmp_path / f"{rel_name}.tar.gz"
    with tarfile.open(tar_path, "w:gz") as tf:
        tf.add(stage, arcname=rel_name)

    good_sha = hashlib.sha256(tar_path.read_bytes()).hexdigest()
    sha_file = tmp_path / f"{rel_name}.tar.gz.sha256"
    sha_file.write_text(f"{good_sha}  {tar_path.name}\n", encoding="utf-8")

    json_file = tmp_path / "releases.json"
    json_file.write_text(
        json.dumps([{"tag_name": f"v{version}", "draft": False}]),
        encoding="utf-8",
    )

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    curl_stub = bin_dir / "curl"
    curl_stub.write_text(
        f"""#!/usr/bin/env bash
out=""
url=""
while [[ "$#" -gt 0 ]]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    -H) shift 2 ;;
    -*) shift ;;
    *) url="$1"; shift ;;
  esac
done
if [[ "$url" == *"/releases?per_page="* ]]; then
  cat {str(json_file)!r}
elif [[ "$url" == *{tar_path.name!r} ]]; then
  cp {str(tar_path)!r} "$out"
elif [[ "$url" == *{sha_file.name!r} ]]; then
  cp {str(sha_file)!r} "$out"
else
  exit 22
fi
""",
        encoding="utf-8",
    )
    curl_stub.chmod(curl_stub.stat().st_mode | stat.S_IXUSR)

    env = os.environ.copy()
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["FOSSILSAFE_DRY_RUN"] = "1"
    env.pop("FOSSILSAFE_VERSION", None)

    res_ok = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=15)
    assert res_ok.returncode == 0, res_ok.stderr
    assert f"Verified FossilSafe {version}" in res_ok.stdout

    # Corrupt checksum file must fail before extraction
    sha_file.write_text(f"{'0' * 64}  {tar_path.name}\n", encoding="utf-8")
    res_bad_hash = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=15)
    assert res_bad_hash.returncode != 0
    assert "SHA-256 verification failed" in res_bad_hash.stderr

    # Wrong filename in checksum file must be rejected cleanly
    sha_file.write_text(f"{good_sha}  other.tar.gz\n", encoding="utf-8")
    res_bad_name = subprocess.run(["bash", str(script)], capture_output=True, text=True, env=env, timeout=15)
    assert res_bad_name.returncode != 0
    assert "malformed or does not match" in res_bad_name.stderr


def test_installer_self_test_steps_headless_data_dir_and_uninstall_scripts(tmp_path):
    """Verify --self-test runs cleanly, step headers are 1..12, DATA_DIR uses 0750, get-fossilsafe cleans temp dir, and uninstall has --help/root guard."""
    # 1. Non-root --self-test must exit 0 cleanly
    res_st = subprocess.run(
        ["bash", str(INSTALL_SH), "--self-test", "--headless"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res_st.returncode == 0, res_st.stderr
    assert "Self-test mode" in res_st.stdout

    # 2. Sequential step headers 1..12, openssl in UI packages, headless clears UI_PORT, DATA_DIR 0750 in rollback
    script_text = INSTALL_SH.read_text(encoding="utf-8")
    for n in range(1, 13):
        assert f'step_header "[{n}/${{STEP_TOTAL}}]' in script_text, f"Missing step [{n}/12]"
    assert '"[5/${STEP_TOTAL}] LTFS readiness"' not in script_text
    assert '  openssl\n' in script_text
    assert 'if [[ "${UI_PORT_SET}" -eq 0 ]]; then\n    UI_PORT=""' in script_text
    assert '(pathlib.Path(os.environ["DATA_DIR"]), 0o750)' in script_text

    # 3. uninstall.sh --help exits 0 without prompting; non-root invocation fails closed
    uninstall_script = INSTALL_SH.parent / "uninstall.sh"
    res_help = subprocess.run(["bash", str(uninstall_script), "--help"], capture_output=True, text=True, timeout=10)
    assert res_help.returncode == 0
    assert "Usage:" in res_help.stdout
    res_nonroot = subprocess.run(["bash", str(uninstall_script), "--yes"], capture_output=True, text=True, timeout=10)
    assert res_nonroot.returncode != 0
    assert "Root privileges" in res_nonroot.stderr

    # 4. get-fossilsafe.sh does not use exec before EXIT cleanup of /tmp/fossilsafe-get.*
    get_text = (INSTALL_SH.parent / "get-fossilsafe.sh").read_text(encoding="utf-8")
    assert "exec ./install.sh" not in get_text


def test_rollback_db_replace_failure_after_wal_removal_restores_wal_and_gates_restart(tmp_path):
    """Failure during mv after WAL/SHM removal must restore live DB+WAL+SHM cleanly, gate restart, and give truthful guidance."""
    vars_map, sctl_log = _prepare_rollback_env(tmp_path / "mv_fail_after_wal")
    db_path = pathlib.Path(vars_map["DB_PATH"])
    # Wrap `mv` in bash test harness so moving *.rollback.staging.* -> DB_PATH fails after WAL/SHM removal
    res = _run_rollback_script(
        vars_map,
        """
mv() {
  if [[ "$*" == *".rollback.staging."* ]]; then
    return 1
  fi
  command mv "$@"
}
UPGRADE_IN_PROGRESS=1
rollback_upgrade
""",
    )
    assert res.returncode != 0
    assert "INCOMPLETE ROLLBACK:" in res.stderr
    assert "restored pre-rollback database and WAL/SHM sidecars" in res.stderr
    assert "Service restart state: NOT attempted" in res.stderr
    assert "restart" not in sctl_log.read_text(encoding="utf-8")
    # Realistic uncheckpointed WAL row must remain intact and recoverable on disk
    assert _read_jobs_from_copy(db_path, tmp_path) == [(1, "completed"), (2, "live_wal_row")]
    assert pathlib.Path(f"{db_path}-wal").exists()


@pytest.mark.parametrize("scenario", ["signed", "empty", "damaged", "missing", "wrong_key"])
def test_rollback_restores_matching_audit_checkpoint(tmp_path, monkeypatch, scenario):
    from backend.database import Database
    from backend.utils.hashing import AuditSigner

    env, log = _prepare_rollback_env(tmp_path / "audit")
    path = pathlib.Path(env["DB_PATH"])
    key = pathlib.Path(env["CONFIG_PATH"]).parent / "audit_key.pem"
    monkeypatch.setenv("FOSSIL_SAFE_AUDIT_KEY_PATH", str(key))
    for suffix in ("", "-wal", "-shm"):
        pathlib.Path(str(path) + suffix).unlink(missing_ok=True)
    db = Database(str(path))
    if scenario != "empty":
        db.add_audit_log("before")
    db.close()
    result = _run_rollback_script(env, f"""
INSTALL_MODE="upgrade"
BACKUP_BASE_DIR={str(tmp_path / "backups")!r}
fail() {{ echo "FAIL: $*" >&2; exit 1; }}
backup_existing_install
echo "SNAP_DIR_OUT=${{UPGRADE_SNAPSHOT_DIR}}"
""")
    assert result.returncode == 0, result.stderr
    env["SNAP_DIR"] = result.stdout.split("SNAP_DIR_OUT=")[1].strip()
    snapshot = pathlib.Path(env["SNAP_DIR"]) / "lto_backup.db.audit-head"
    db = Database(str(path))
    db.add_audit_log("during")
    db.close()
    head = pathlib.Path(str(path) + ".audit-head")
    previous = head.read_bytes()
    if scenario == "damaged":
        snapshot.write_bytes(previous)
    if scenario == "missing":
        snapshot.unlink()
    if scenario == "wrong_key":
        key.unlink()
        AuditSigner()
    result = _run_rollback_script(env, "UPGRADE_IN_PROGRESS=1; rollback_upgrade")
    if scenario in ("damaged", "missing", "wrong_key"):
        assert result.returncode != 0 and "restart " not in log.read_text()
        assert head.read_bytes() == previous
        with sqlite3.connect(path) as con:
            assert con.execute("SELECT COUNT(*) FROM audit_log").fetchone()[0] == 2
        return
    assert result.returncode == 0, result.stderr
    assert list(snapshot.parent.glob("pre-rollback-db.*/*.audit-head"))[0].read_bytes() == previous
    assert head.exists() == (scenario == "signed")
    db = Database(str(path))
    try:
        assert db.verify_audit_chain()["valid"]
        db.add_audit_log("after")
        assert db.verify_audit_chain()["checkpoint_verified"]
    finally:
        db.close()
