"""Regression tests for CycloneDX 1.5 SBOM generation, schema validation, and attribution."""

from __future__ import annotations

import json
import pathlib
import subprocess
import sys


REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
SBOM_SCRIPT = REPO_ROOT / "scripts" / "generate-sbom.py"
NOTICES_FILE = REPO_ROOT / "THIRD_PARTY_NOTICES.md"


def test_generated_sbom_passes_cyclonedx_v15_strict_schema_and_spdx_rules(tmp_path):
    """Generated SBOM validates against CycloneDX 1.5 strict schema with valid SPDX expressions."""
    res = subprocess.run(
        [
            sys.executable,
            str(SBOM_SCRIPT),
            "--repo-root",
            str(REPO_ROOT),
            "--output-dir",
            str(tmp_path),
            "--version",
            "1.0.0-verify.test",
            "--commit",
            "0123456",
            "--verification-build",
            "--validate",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"SBOM generation/validation failed:\nSTDOUT:{res.stdout}\nSTDERR:{res.stderr}"

    sbom = json.loads((tmp_path / "SBOM.cdx.json").read_text(encoding="utf-8"))
    inv = json.loads((tmp_path / "DEPENDENCY_INVENTORY.json").read_text(encoding="utf-8"))

    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.5"
    assert sbom["metadata"]["component"]["licenses"] == [{"license": {"id": "AGPL-3.0-or-later"}}]
    assert inv["project_license"] == "AGPL-3.0-or-later"
    assert inv["website_excluded"] is True
    assert inv["official_release"] is False
    assert inv["verification_artifact"] is True

    by_name = {c["name"].lower(): c for c in sbom["components"]}
    # Compound SPDX expressions must use {"expression": ...}, not {"license": {"id": ...}}
    assert by_name["cryptography"]["licenses"] == [{"expression": "Apache-2.0 OR BSD-3-Clause"}]
    assert by_name["sg3-utils"]["licenses"] == [{"expression": "GPL-2.0-or-later AND BSD-3-Clause"}]
    assert "website" not in " ".join(c["name"].lower() for c in sbom["components"])


def test_third_party_notices_includes_react_and_agpl_header():
    """THIRD_PARTY_NOTICES.md preserves AGPL-3.0-or-later and bundles React's Meta MIT notice."""
    notices = NOTICES_FILE.read_text(encoding="utf-8")
    assert "AGPL-3.0-or-later" in notices
    assert "Meta Platforms, Inc. and affiliates." in notices
    assert "react@19.2.0" in notices
    assert "Copyright (c) 2010-2023, IBM Corporation" in notices
