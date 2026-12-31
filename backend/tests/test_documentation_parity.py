"""Verification tests for OpenAPI contract parity, documentation links, and safe API examples."""

from __future__ import annotations

import importlib
import json
import os
import pathlib
import re
import stat
import subprocess
from typing import Iterator

import pytest

from backend.version import __version__
from scripts.check_docs import (
    check_frontend_manual_and_security_hygiene,
    check_links_and_release_allowlist,
    check_openapi_and_matrix,
    check_safety_and_help,
    validate_openapi_examples,
)


def test_openapi_and_matrix_parity_and_validity() -> None:
    """OpenAPI spec and API parity matrix match 100% of registered /api/* routes with valid schema structure."""
    errors = check_openapi_and_matrix()
    assert errors == [], "\n".join(errors)


def test_openapi_response_examples_match_schemas() -> None:
    """Every JSON response example in backend/openapi.json validates against its declared OpenAPI 3.0 schema."""
    spec = json.loads((pathlib.Path(__file__).resolve().parents[2] / "backend" / "openapi.json").read_text(encoding="utf-8"))
    errors = validate_openapi_examples(spec)
    assert errors == [], "\n".join(errors)


def test_frontend_manual_coverage_and_public_security_hygiene() -> None:
    """All App routes map to manual sections, erase modes match runtime, and internal security findings stay private."""
    errors = check_frontend_manual_and_security_hygiene()
    assert errors == [], "\n".join(errors)


def test_documentation_links_anchors_and_release_allowlist() -> None:
    """All relative Markdown links and anchors resolve cleanly in both repo and release archive layout."""
    errors = check_links_and_release_allowlist(enforce_release_allowlist=True)
    assert errors == [], "\n".join(errors)


def test_archival_safety_and_help_parity() -> None:
    """Archival source deletion remains documented as disabled and CLI/installer help outputs succeed."""
    errors = check_safety_and_help()
    assert errors == [], "\n".join(errors)


@pytest.fixture()
def isolated_api_client(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple]:
    """Create an isolated Flask test client with temporary DB and config."""
    (tmp_path / "staging").mkdir()
    (tmp_path / "catalog-backups").mkdir()
    cfg_path = tmp_path / "config.json"
    cfg_path.write_text(
        json.dumps(
            {
                "api_key": "test-doc-api-key",
                "setup_mode": "relaxed",
                "staging_dir": str(tmp_path / "staging"),
                "catalog_backup_dir": str(tmp_path / "catalog-backups"),
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(cfg_path))
    monkeypatch.setenv("FOSSILSAFE_DB_PATH", str(tmp_path / "lto_backup.db"))
    monkeypatch.setenv("FOSSILSAFE_SKIP_DEP_CHECK", "1")
    monkeypatch.setenv("FOSSILSAFE_SKIP_HARDWARE_INIT", "1")
    monkeypatch.setenv("FOSSILSAFE_AUTOSTART_SERVICES", "0")
    monkeypatch.setenv("TEST_MODE", "1")

    from backend import lto_backend_main as lbm

    importlib.reload(lbm)
    db_path = str(tmp_path / "lto_backup.db")
    lbm._init_db(db_path)
    app = lbm.create_app(
        {"TESTING": True, "DB_PATH": db_path},
        autostart_services=False,
    )
    with app.test_client() as client:
        yield client, "test-doc-api-key"


def test_documented_api_examples_isolated(isolated_api_client: tuple) -> None:
    """Non-destructive check of core documented REST endpoints, auth headers, and error envelopes."""
    client, api_key = isolated_api_client

    # Public health & CSRF
    health = client.get("/api/healthz")
    assert health.status_code == 200
    assert health.headers.get("X-Request-ID")
    assert health.get_json()["status"] == "healthy"

    csrf = client.get("/api/csrf-token")
    assert csrf.status_code == 200
    csrf_token = csrf.get_json().get("csrf_token")
    assert csrf_token

    setup_status = client.get("/api/auth/setup-status")
    assert setup_status.status_code == 200
    assert setup_status.get_json()["data"]["setup_required"] is True

    # Unauthenticated protected route returns 401 standard error envelope
    unauth = client.get("/api/settings")
    assert unauth.status_code == 401
    unauth_body = unauth.get_json()
    assert unauth_body["success"] is False
    assert isinstance(unauth_body["error"], dict)
    assert "code" in unauth_body["error"] and "message" in unauth_body["error"]

    # Invalid API key returns 403 standard error envelope
    bad_key = client.get("/api/settings", headers={"X-API-Key": "wrong-key"})
    assert bad_key.status_code == 403
    assert bad_key.get_json()["success"] is False

    # Initial admin setup -> Bearer session login -> /api/auth/me -> /api/settings
    setup_resp = client.post(
        "/api/auth/setup",
        json={"username": "docadmin", "password": "StrongPassword123!"},
    )
    assert setup_resp.status_code == 200

    login_resp = client.post(
        "/api/auth/login",
        json={"username": "docadmin", "password": "StrongPassword123!"},
    )
    assert login_resp.status_code == 200
    token = login_resp.get_json()["data"]["token"]

    me_resp = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert me_resp.status_code == 200
    assert me_resp.get_json()["data"]["username"] == "docadmin"

    # Global API key authorizes /api/settings and /api/tapes
    settings_resp = client.get("/api/settings", headers={"X-API-Key": api_key})
    assert settings_resp.status_code == 200
    assert settings_resp.get_json()["success"] is True
    assert "settings" in settings_resp.get_json()["data"]


def _extract_install_blocks() -> list[tuple[str, str]]:
    repo_root = pathlib.Path(__file__).resolve().parents[2]
    blocks: list[tuple[str, str]] = []
    for rel in ("README.md", "docs/INSTALL.md"):
        text = (repo_root / rel).read_text(encoding="utf-8")
        assert "| sudo bash" not in text, f"{rel} still pipes curl into sudo bash"
        for idx, block in enumerate(re.findall(r"```bash\s*\n(.*?)```", text, re.DOTALL), start=1):
            if "curl" in block and ("get-fossilsafe.sh" in block or "install.sh" in block):
                blocks.append((f"{rel}#block{idx}", block))
    return blocks


def test_documented_install_sequences_fail_closed_and_preserve_tty(tmp_path: pathlib.Path) -> None:
    """Every bash install snippet aborts cleanly on download/checksum/extract failures and keeps stdin intact."""
    blocks = _extract_install_blocks()
    assert len(blocks) >= 5, f"Expected at least 5 bash install blocks across README/INSTALL.md, found {len(blocks)}"

    mock_bin = tmp_path / "mock_bin"
    mock_bin.mkdir()

    def write_exec(name: str, body: str) -> None:
        p = mock_bin / name
        p.write_text(body, encoding="utf-8")
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    write_exec(
        "curl",
        """#!/usr/bin/env bash
set -e
if [ "${MOCK_FAIL:-none}" = "curl" ]; then
  exit 22
fi
out=""
url=""
while [ "$#" -gt 0 ]; do
  case "$1" in
    -o)
      out="$2"
      shift 2
      ;;
    -*)
      shift
      ;;
    *)
      url="$1"
      shift
      ;;
  esac
done
if [ -n "$out" ]; then
  printf '#!/usr/bin/env bash\\nexit 0\\n' > "$out"
else
  printf 'mock-payload\\n' > "$(basename "$url")"
fi
""",
    )
    write_exec(
        "sha256sum",
        """#!/usr/bin/env bash
touch "${MOCK_LOG_DIR}/sha256sum.called"
if [ "${MOCK_FAIL:-none}" = "sha256sum" ]; then
  exit 1
fi
exit 0
""",
    )
    release_dir = f"fossilsafe-{__version__}"
    write_exec(
        "tar",
        f"""#!/usr/bin/env bash
touch "${{MOCK_LOG_DIR}}/tar.called"
if [ "${{MOCK_FAIL:-none}}" = "tar" ]; then
  exit 2
fi
mkdir -p {release_dir}
printf '#!/usr/bin/env bash\\nexit 0\\n' > {release_dir}/install.sh
chmod +x {release_dir}/install.sh
exit 0
""",
    )
    write_exec(
        "sudo",
        """#!/usr/bin/env bash
touch "${MOCK_LOG_DIR}/sudo.called"
pwd > "${MOCK_LOG_DIR}/sudo.pwd"
printf '%s\\n' "$@" > "${MOCK_LOG_DIR}/sudo.args"
cat > "${MOCK_LOG_DIR}/sudo.stdin"
exit 0
""",
    )

    stale_cwd = tmp_path / "stale_cwd"
    stale_release = stale_cwd / release_dir
    stale_release.mkdir(parents=True)
    for decoy_name in ("get-fossilsafe.sh", f"{release_dir}/install.sh"):
        decoy = stale_cwd / decoy_name
        decoy.write_text("#!/usr/bin/env bash\ntouch \"${MOCK_LOG_DIR}/decoy.executed\"\nexit 99\n", encoding="utf-8")
        decoy.chmod(0o755)

    for label, block in blocks:
        failure_modes = ["curl"]
        if "sha256sum" in block:
            failure_modes.append("sha256sum")
        if "tar " in block:
            failure_modes.append("tar")

        for mode in (*failure_modes, "none"):
            case_dir = tmp_path / f"run_{label.replace('/', '_').replace('#', '_')}_{mode}"
            log_dir = case_dir / "logs"
            run_tmp = case_dir / "tmp"
            log_dir.mkdir(parents=True)
            run_tmp.mkdir(parents=True)

            env = os.environ.copy()
            env["PATH"] = f"{mock_bin}:/usr/bin:/bin"
            env["TMPDIR"] = str(run_tmp)
            env["MOCK_FAIL"] = mode
            env["MOCK_LOG_DIR"] = str(log_dir)

            res = subprocess.run(
                ["bash", "-c", block],
                cwd=stale_cwd,
                env=env,
                input="INTERACTIVE_TTY_OK\n",
                capture_output=True,
                text=True,
                timeout=15,
            )

            assert not (log_dir / "decoy.executed").exists(), f"{label} ({mode}) executed stale CWD decoy"
            assert list(run_tmp.iterdir()) == [], f"{label} ({mode}) leaked temp dir after EXIT trap"

            if mode == "none":
                assert res.returncode == 0, f"{label} happy path failed: {res.stderr}"
                assert (log_dir / "sudo.called").exists(), f"{label} did not invoke sudo"
                assert (log_dir / "sudo.stdin").read_text(encoding="utf-8") == "INTERACTIVE_TTY_OK\n"
                assert str(stale_cwd) not in (log_dir / "sudo.args").read_text(encoding="utf-8")
            else:
                assert res.returncode != 0, f"{label} continued after {mode} failure!"
                assert not (log_dir / "sudo.called").exists(), f"{label} ran sudo despite {mode} failure"
                if mode == "sha256sum":
                    assert not (log_dir / "tar.called").exists(), f"{label} ran tar despite sha256sum failure"
