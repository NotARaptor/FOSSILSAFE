#!/usr/bin/env python3
"""Local documentation, Markdown link, OpenAPI, and release parity checker.

Development-only verification script (excluded from appliance release tarballs).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, List, Set, Tuple

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from backend.generate_openapi import build_isolated_spec, render_matrix_markdown

try:
    import jsonschema
except ImportError:  # pragma: no cover - optional only outside dev/test venv
    jsonschema = None

DOC_FILES: List[Path] = [
    REPO_ROOT / "README.md",
    REPO_ROOT / "ARCHITECTURE.md",
    REPO_ROOT / "CONTRIBUTING.md",
    REPO_ROOT / "THIRD_PARTY_NOTICES.md",
    REPO_ROOT / "DCO.md",
    REPO_ROOT / "backend" / "README.md",
    *sorted((REPO_ROOT / "docs").glob("*.md")),
]

RELEASE_PACKAGED_DOCS: Set[str] = {
    "README.md",
    "ARCHITECTURE.md",
    "CONTRIBUTING.md",
    "THIRD_PARTY_NOTICES.md",
    "DCO.md",
    "backend/README.md",
    *{f"docs/{p.name}" for p in (REPO_ROOT / "docs").glob("*.md")},
}


def github_slug(heading: str) -> str:
    text = heading.strip().lower()
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    text = re.sub(r"[^\w\s-]", "", text)
    text = text.replace(" ", "-").strip("-")
    return text


def collect_headings(md_path: Path) -> Set[str]:
    anchors: Set[str] = set()
    seen: Dict[str, int] = {}
    in_fence = False
    for line in md_path.read_text(encoding="utf-8").splitlines():
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        m = re.match(r"^#{1,6}\s+(.*)$", line)
        if not m:
            continue
        base = github_slug(m.group(1))
        if not base:
            continue
        idx = seen.get(base, 0)
        seen[base] = idx + 1
        anchors.add(base if idx == 0 else f"{base}-{idx}")
    return anchors


def extract_relative_targets(md_path: Path) -> List[Tuple[int, str]]:
    targets: List[Tuple[int, str]] = []
    in_fence = False
    link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
    html_re = re.compile(r"""(?:src|href)=["']([^"']+)["']""")
    for lineno, line in enumerate(md_path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip().startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for match in link_re.finditer(line):
            targets.append((lineno, match.group(1).strip().split()[0]))
        for match in html_re.finditer(line):
            targets.append((lineno, match.group(1).strip()))
    return targets


def resolve_ref(spec: Dict[str, object], ref: str) -> bool:
    if not ref.startswith("#/"):
        return False
    cur: object = spec
    for part in ref[2:].split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        if not isinstance(cur, dict) or part not in cur:
            return False
        cur = cur[part]
    return True


def collect_refs(node: object, out: List[str]) -> None:
    if isinstance(node, dict):
        if "$ref" in node and isinstance(node["$ref"], str):
            out.append(node["$ref"])
        for v in node.values():
            collect_refs(v, out)
    elif isinstance(node, list):
        for v in node:
            collect_refs(v, out)


def _openapi3_to_draft7_schema(node: object) -> object:
    """Convert OpenAPI 3.0 nullable keywords recursively into JSON Schema Draft 7 compatible schema."""
    if isinstance(node, list):
        return [_openapi3_to_draft7_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out: Dict[str, object] = {}
    for k, v in node.items():
        if k == "nullable":
            continue
        out[k] = _openapi3_to_draft7_schema(v)
    if node.get("nullable") is True:
        if "type" in out:
            cur_type = out["type"]
            if isinstance(cur_type, str):
                out["type"] = [cur_type, "null"]
            elif isinstance(cur_type, list) and "null" not in cur_type:
                out["type"] = [*cur_type, "null"]
        elif any(k in out for k in ("$ref", "allOf", "oneOf", "anyOf")):
            out = {"anyOf": [out, {"type": "null"}]}
        if isinstance(out.get("enum"), list) and None not in out["enum"]:
            out["enum"] = [*out["enum"], None]
    return out


def validate_openapi_examples(spec: Dict[str, object]) -> List[str]:
    """Validate every JSON response example against its declared OpenAPI schema (with nullable support)."""
    errors: List[str] = []
    if jsonschema is None:
        return ["jsonschema package is required for OpenAPI example validation."]
    components = spec.get("components", {})
    raw_schemas = components.get("schemas", {}) if isinstance(components, dict) else {}
    converted_schemas = _openapi3_to_draft7_schema(raw_schemas)
    paths = spec.get("paths", {})
    if not isinstance(paths, dict):
        return ["OpenAPI paths object is missing or invalid."]
    for path_str, item in sorted(paths.items()):
        if not isinstance(item, dict):
            continue
        for method, op in sorted(item.items()):
            if method not in ("get", "post", "put", "delete", "patch") or not isinstance(op, dict):
                continue
            resps = op.get("responses", {})
            if not isinstance(resps, dict):
                continue
            for code, resp in sorted(resps.items()):
                if not isinstance(resp, dict):
                    continue
                content = resp.get("content", {})
                if not isinstance(content, dict) or "application/json" not in content:
                    continue
                media = content["application/json"]
                if not isinstance(media, dict) or "example" not in media or "schema" not in media:
                    continue
                draft7_schema = _openapi3_to_draft7_schema(media["schema"])
                if not isinstance(draft7_schema, dict):
                    continue
                wrapper: Dict[str, object] = {"components": {"schemas": converted_schemas}, **draft7_schema}
                validator = jsonschema.Draft7Validator(wrapper)
                for err in sorted(validator.iter_errors(media["example"]), key=lambda e: list(e.path)):
                    loc = ".".join(str(p) for p in err.path) or "<root>"
                    errors.append(f"OpenAPI response example mismatch on {method.upper()} {path_str} [{code}] at {loc}: {err.message}")
    return errors


def check_openapi_and_matrix() -> List[str]:
    errors: List[str] = []
    generated_spec, matrix_rows = build_isolated_spec()
    openapi_path = REPO_ROOT / "backend" / "openapi.json"
    matrix_path = REPO_ROOT / "docs" / "API_MATRIX.md"

    if not openapi_path.exists():
        return [f"Missing {openapi_path}"]
    on_disk_spec = json.loads(openapi_path.read_text(encoding="utf-8"))
    if on_disk_spec != generated_spec:
        errors.append("backend/openapi.json differs from backend/generate_openapi.py output (drift detected).")

    if not matrix_path.exists():
        errors.append("Missing docs/API_MATRIX.md")
    elif matrix_path.read_text(encoding="utf-8") != render_matrix_markdown(matrix_rows):
        errors.append("docs/API_MATRIX.md differs from generated route matrix (drift detected).")

    if generated_spec.get("openapi") != "3.0.3":
        errors.append(f"Unexpected OpenAPI version: {generated_spec.get('openapi')}")

    refs: List[str] = []
    collect_refs(generated_spec, refs)
    for ref in refs:
        if not resolve_ref(generated_spec, ref):
            errors.append(f"Unresolved OpenAPI $ref: {ref}")

    seen_op_ids: Set[str] = set()
    api_rows = [r for r in matrix_rows if r["in_openapi"]]
    op_count = 0
    for path_str, methods in generated_spec["paths"].items():
        if "<" in path_str or ">" in path_str:
            errors.append(f"Flask-style path variable in OpenAPI path: {path_str}")
        pvars = set(re.findall(r"\{([^}]+)\}", path_str))
        for method, op in methods.items():
            op_count += 1
            op_id = op.get("operationId")
            if not op_id or op_id in seen_op_ids:
                errors.append(f"Duplicate or missing operationId: {op_id} ({method} {path_str})")
            seen_op_ids.add(str(op_id))
            if not op.get("summary") or not op.get("description") or op.get("description") == "No description":
                errors.append(f"Missing summary/description on {method} {path_str}")
            if not op.get("tags") or "security" not in op:
                errors.append(f"Missing tags or security field on {method} {path_str}")
            declared_pvars = {
                p["name"]
                for p in op.get("parameters", [])
                if p.get("in") == "path" and p.get("required") is True
            }
            if declared_pvars != pvars:
                errors.append(f"Path parameter mismatch on {method} {path_str}: expected {pvars}, got {declared_pvars}")
            resps = op.get("responses", {})
            if len(resps) < 2 or not any(int(c) >= 400 for c in resps):
                errors.append(f"Operation {method} {path_str} lacks multi-status/error responses: {list(resps.keys())}")
            for code_str, resp_obj in resps.items():
                if not code_str.isdigit() or int(code_str) >= 300 or int(code_str) == 302:
                    continue
                content = resp_obj.get("content", {})
                if "application/json" in content:
                    media = content["application/json"]
                    schema_obj = media.get("schema", {})
                    if schema_obj.get("$ref") == "#/components/schemas/SuccessEnvelope":
                        errors.append(f"Bare SuccessEnvelope 2xx response on {method} {path_str}")
                    if "example" not in media and "$ref" not in schema_obj:
                        errors.append(f"Missing response example on {method} {path_str}")

    api_guide = (REPO_ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    totals = f"**{op_count}** registered `/api/*` operations across **{len(generated_spec['paths'])}** paths"
    if totals not in api_guide:
        errors.append(f"Update the route totals in docs/API.md to {totals}")

    # Check literal method/path examples. Placeholder names can vary by guide.
    def route_shape(path: str) -> str:
        return re.sub(r"\{[^}]+\}", "{}", path)

    routes = {(method.upper(), route_shape(path))
              for path, methods in generated_spec["paths"].items() for method in methods}
    manual = REPO_ROOT / "frontend/src/components/help/manualData.ts"
    for doc in [*DOC_FILES, manual]:
        for match in re.finditer(r"`(GET|POST|DELETE|PUT|PATCH) (/api/[\w/{}-]+)`",
                                 doc.read_text(encoding="utf-8")):
            method, path = match.groups()
            if (method, route_shape(path)) not in routes:
                errors.append(f"{doc.relative_to(REPO_ROOT)} references unknown {method} {path}")

    if op_count != len(api_rows):
        errors.append(f"OpenAPI operation count ({op_count}) != live API route count ({len(api_rows)})")

    schema_path = REPO_ROOT / "scripts" / "schemas" / "openapi-3.0.json"
    if not schema_path.exists():
        errors.append(f"Missing OpenAPI 3.0 JSON Schema: {schema_path}")
    elif jsonschema is None:
        errors.append("jsonschema package is required for standards-compliant OpenAPI validation.")
    else:
        meta_schema = json.loads(schema_path.read_text(encoding="utf-8"))
        validator = jsonschema.Draft4Validator(meta_schema)
        schema_errs = sorted(validator.iter_errors(generated_spec), key=lambda e: list(e.path))
        for se in schema_errs[:10]:
            loc = ".".join(str(p) for p in se.path) or "<root>"
            errors.append(f"OpenAPI 3.0 schema violation at {loc}: {se.message}")

    # Verify erase_mode enum matches backend/routes/tapes.py
    tapes_py = (REPO_ROOT / "backend" / "routes" / "tapes.py").read_text(encoding="utf-8")
    m_erase = re.search(r"erase_mode\s+not\s+in\s+\(([^)]+)\)", tapes_py)
    if not m_erase:
        errors.append("Could not extract valid erase_mode tuple from backend/routes/tapes.py")
    else:
        backend_modes = set(re.findall(r"['\"]([^'\"]+)['\"]", m_erase.group(1)))
        for wipe_path in ("/api/tapes/{barcode}/wipe", "/api/library/bulk-wipe"):
            wipe_op = generated_spec["paths"].get(wipe_path, {}).get("post", {})
            schema_modes = set(
                wipe_op.get("requestBody", {})
                .get("content", {})
                .get("application/json", {})
                .get("schema", {})
                .get("properties", {})
                .get("erase_mode", {})
                .get("enum", [])
            )
            if schema_modes != backend_modes:
                errors.append(f"erase_mode mismatch on {wipe_path}: OpenAPI {schema_modes} != backend {backend_modes}")

    errors.extend(validate_openapi_examples(generated_spec))

    return errors


def check_links_and_release_allowlist(root_dir: Path = REPO_ROOT, enforce_release_allowlist: bool = False) -> List[str]:
    root_dir = root_dir.resolve()
    errors: List[str] = []
    heading_cache: Dict[Path, Set[str]] = {}

    def get_headings(p: Path) -> Set[str]:
        if p not in heading_cache:
            heading_cache[p] = collect_headings(p)
        return heading_cache[p]

    files_to_scan = [
        root_dir / rel for rel in sorted(RELEASE_PACKAGED_DOCS) if (root_dir / rel).exists()
    ]
    if not files_to_scan:
        return [f"No documentation files found under {root_dir}"]

    for doc_path in files_to_scan:
        for lineno, raw_target in extract_relative_targets(doc_path):
            if raw_target.startswith(("http://", "https://", "mailto:", "tel:")):
                continue
            target_file_part, _, anchor = raw_target.partition("#")
            resolved = (doc_path.parent / target_file_part).resolve() if target_file_part else doc_path.resolve()
            if not resolved.exists():
                errors.append(f"Broken link in {doc_path.relative_to(root_dir)}:{lineno} -> {raw_target}")
                continue
            if anchor and resolved.suffix.lower() == ".md":
                if anchor not in get_headings(resolved):
                    errors.append(f"Broken anchor in {doc_path.relative_to(root_dir)}:{lineno} -> {raw_target}")
            if enforce_release_allowlist:
                rel_resolved = resolved.relative_to(root_dir).as_posix()
                if rel_resolved in (
                    "scripts/check_docs.py",
                    "backend/generate_openapi.py",
                    "documentation_closure_report.md",
                    "archive_move_implementation_plan.md",
                ):
                    errors.append(f"Packaged doc links to dev-only file: {doc_path.relative_to(root_dir)}:{lineno} -> {rel_resolved}")
                if rel_resolved.startswith(("frontend/src/", "backend/tests/", "scripts/e2e/", "scripts/schemas/", "website/")):
                    errors.append(f"Packaged doc links to excluded dev directory: {doc_path.relative_to(root_dir)}:{lineno} -> {rel_resolved}")
                if rel_resolved in ("scripts/get-fossilsafe.sh", "scripts/build-release.sh", "scripts/generate-sbom.py", "requirements-dev.txt"):
                    errors.append(f"Packaged doc links to file omitted from release archive: {doc_path.relative_to(root_dir)}:{lineno} -> {rel_resolved}")
    return errors


def check_frontend_manual_and_security_hygiene() -> List[str]:
    errors: List[str] = []

    app_tsx = (REPO_ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    layout_tsx = (REPO_ROOT / "frontend" / "src" / "layouts" / "AppLayout.tsx").read_text(encoding="utf-8")
    manual_ts = (REPO_ROOT / "frontend" / "src" / "components" / "help" / "manualData.ts").read_text(encoding="utf-8")
    help_tsx = (REPO_ROOT / "frontend" / "src" / "components" / "HelpSystem.tsx").read_text(encoding="utf-8")

    # 1. All authenticated routes in App.tsx map to valid sections in manualData.ts
    app_routes = set(re.findall(r'<Route\s+path="(/[^*"]*)"', app_tsx))
    m_map = re.search(r"ROUTE_TO_HELP_SECTION:\s*Record<string,\s*string>\s*=\s*\{(.*?)\}", layout_tsx, re.DOTALL)
    if not m_map:
        errors.append("Missing ROUTE_TO_HELP_SECTION in frontend/src/layouts/AppLayout.tsx")
    else:
        mapped = dict(re.findall(r"'([^']+)'\s*:\s*'([^']+)'", m_map.group(1)))
        section_ids = set(re.findall(r"^\s{8}id:\s*'([^']+)'", manual_ts, re.MULTILINE))
        for route in sorted(app_routes):
            sec_id = mapped.get(route)
            if not sec_id:
                errors.append(f"Route {route} in App.tsx has no contextual mapping in ROUTE_TO_HELP_SECTION")
            elif sec_id not in section_ids:
                errors.append(f"Contextual mapping {route} -> '{sec_id}' not found in manualData.ts sections {sorted(section_ids)}")

    # 2. Inline left-14 tooltip must not exist inside <nav>
    if "left-14" in layout_tsx:
        errors.append("Legacy inline left-14 tooltip class still present in AppLayout.tsx")

    # 3. Public documentation and UI help must not expose internal security vulnerability findings
    forbidden_leaks = (
        "SYSTEM_INTERNAL_KEY_ROOT_TRUST",
        "skips the `BULK_WIPE`",
        "Unscoped global broadcast",
        "JWKS signatures",
        "oidc_nonce",
        "delete_key()",
    )
    public_files: List[Path] = [
        REPO_ROOT / "README.md",
        REPO_ROOT / "backend" / "openapi.json",
        *sorted((REPO_ROOT / "docs").glob("*.md")),
        REPO_ROOT / "frontend" / "src" / "components" / "help" / "manualData.ts",
        REPO_ROOT / "frontend" / "src" / "components" / "HelpSystem.tsx",
    ]
    for pf in public_files:
        txt = pf.read_text(encoding="utf-8")
        for marker in forbidden_leaks:
            if marker in txt:
                errors.append(f"Internal security finding string '{marker}' found in public file {pf.relative_to(REPO_ROOT)}")

    # 4. Correct erase modes & operator manual accuracy / formatting (no stale claims or dev component names)
    for pf in (
        REPO_ROOT / "docs" / "HARDWARE.md",
        REPO_ROOT / "frontend" / "src" / "components" / "help" / "manualData.ts",
        REPO_ROOT / "frontend" / "src" / "components" / "HelpSystem.tsx",
    ):
        txt = pf.read_text(encoding="utf-8")
        if "Full Erase" in txt or "`full` (`mt erase`)" in txt or "mt erase short" in txt or "Forensically unrecoverable" in txt:
            errors.append(f"Stale or unsupported erase terminology found in {pf.relative_to(REPO_ROOT)}")

    manual_forbidden = (
        "--with-ltfs",
        "completed_with_warnings",
        "<version>",
        "SetupWizard",
        "LoginPage",
        "DashboardPage",
        "StagingHealthWidget",
        "ThroughputWidget",
        "ContextPanel",
        "LibrarySelector",
        "CalibrationWizard",
        "CreateJobWizard",
        "BrowserUploadStep",
        "PreflightResultsModal",
        "BackupSetTopology",
        "CreateScheduleModal",
        "EditScheduleModal",
        "RestoreWizard",
        "RecoveryChecklist",
        "CatalogRebuildWizard",
        "ExternalCatalogImportModal",
        "CatalogExportModal",
        "EmergencyDumpModal",
        "HealthChecksList",
        "DiagnosticsHistory",
        "AddSourceModal",
        "AddUserModal",
        "WebhooksPanel",
        "WEB_CONSOLE_PORT",
        "JobService.create_job",
        "@require_admin",
        "System Installation & Prerequisites",
        "install-prerequisites",
        "`Fast Scan` / `Deep Scan` buttons",
        "Currently Defective",
    )
    for token in manual_forbidden:
        if token in manual_ts:
            errors.append(f"Unsupported flag, stale status, or internal symbol '{token}' found in manualData.ts")

    if "Compact Status Legend" in help_tsx:
        errors.append("Global status legend must not appear in HelpSystem.tsx")
    if "Currently Defective" in help_tsx:
        errors.append("Blanket Currently Defective badge must not appear in HelpSystem.tsx")

    return errors


def check_safety_and_help() -> List[str]:
    errors: List[str] = []
    for rel in ("README.md", "ARCHITECTURE.md", "docs/BACKUP_AND_ARCHIVAL.md"):
        text = (REPO_ROOT / rel).read_text(encoding="utf-8").lower()
        if "disabled" not in text or "retained" not in text:
            errors.append(f"{rel} must explicitly document fail-closed archival source deletion as disabled/retained.")

    build_sh = (REPO_ROOT / "scripts" / "build-release.sh").read_text(encoding="utf-8")
    for marker in ("--exclude='check_docs.py'", "--exclude='generate_openapi.py'", "DCO.md", "assets/"):
        if marker not in build_sh:
            errors.append(f"scripts/build-release.sh missing packaging rule: {marker}")

    res_install = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "install.sh"), "--help"], capture_output=True, text=True, timeout=15)
    if res_install.returncode != 0 or "--headless" not in res_install.stdout:
        errors.append("scripts/install.sh --help check failed.")

    env = os.environ.copy()
    env["PYTHONPATH"] = str(REPO_ROOT)
    res_cli = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "fossilsafe_cli.py"), "--help"], capture_output=True, text=True, env=env, timeout=15)
    if res_cli.returncode != 0 or "dashboard" not in res_cli.stdout:
        errors.append("scripts/fossilsafe_cli.py --help check failed.")

    # Verify fail-closed install snippets in README.md and docs/INSTALL.md (no | sudo bash pipe)
    for rel in ("README.md", "docs/INSTALL.md"):
        doc_text = (REPO_ROOT / rel).read_text(encoding="utf-8")
        if "| sudo bash" in doc_text:
            errors.append(f"{rel} must not pipe remote download directly into '| sudo bash'")
        bash_blocks = re.findall(r"```bash\s*\n(.*?)```", doc_text, re.DOTALL)
        for idx, block in enumerate(bash_blocks, start=1):
            if "curl" in block and ("get-fossilsafe.sh" in block or "install.sh" in block):
                for req in ("set -euo pipefail", "mktemp -d", "trap "):
                    if req not in block:
                        errors.append(f"{rel} bash install block #{idx} missing fail-closed guard '{req}'")

    return errors


def main() -> int:
    all_errors: List[str] = []
    all_errors.extend(check_openapi_and_matrix())
    all_errors.extend(check_links_and_release_allowlist(REPO_ROOT, enforce_release_allowlist=True))
    all_errors.extend(check_safety_and_help())
    all_errors.extend(check_frontend_manual_and_security_hygiene())

    if all_errors:
        for err in all_errors:
            print(f"ERROR: {err}", file=sys.stderr)
        return 1

    print("Documentation, OpenAPI, release-archive link, and CLI parity checks passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
