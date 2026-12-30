#!/usr/bin/env python3
"""Generate deterministic CycloneDX 1.5 SBOM and dependency inventory for FossilSafe."""

from __future__ import annotations

import argparse
import datetime
import importlib.metadata as importlib_metadata
import json
import pathlib
import re
import uuid
from typing import Any


PYTHON_SPDX_OVERRIDES: dict[str, tuple[str, str]] = {
    "blinker": ("MIT", "https://github.com/pallets-eco/blinker"),
    "flask-wtf": ("BSD-3-Clause", "https://github.com/pallets-eco/flask-wtf"),
    "itsdangerous": ("BSD-3-Clause", "https://github.com/pallets/itsdangerous"),
    "jinja2": ("BSD-3-Clause", "https://github.com/pallets/jinja"),
    "markdown-it-py": ("MIT", "https://github.com/executablebooks/markdown-it-py"),
    "mdurl": ("MIT", "https://github.com/executablebooks/mdurl"),
    "pycryptodomex": ("BSD-2-Clause AND Public Domain", "https://www.pycryptodome.org"),
    "pysnmp": ("BSD-2-Clause", "https://github.com/lextudio/pysnmp"),
    "s3transfer": ("Apache-2.0", "https://github.com/boto/s3transfer"),
    "simple-websocket": ("MIT", "https://github.com/miguelgrinberg/simple-websocket"),
    "wtforms": ("BSD-3-Clause", "https://github.com/pallets-eco/wtforms"),
    "pip-audit": ("Apache-2.0", "https://github.com/pypa/pip-audit"),
}

NPM_SPDX_OVERRIDES: dict[str, tuple[str, str]] = {
    "xmlhttprequest-ssl": ("MIT", "https://github.com/mjwwit/node-XMLHttpRequest"),
}

EXTERNAL_SYSTEM_PREREQUISITES: list[dict[str, Any]] = [
    {
        "name": "ltfs",
        "role": "Linear Tape File System CLI/FUSE tools (mkltfs, ltfs)",
        "license": "BSD-3-Clause",
        "upstream_url": "https://github.com/LinearTapeFileSystem/ltfs",
        "redistributed": False,
        "installed_via": "OS package manager / vendor package build",
    },
    {
        "name": "mtx",
        "role": "SCSI media changer robot control utility",
        "license": "GPL-2.0-or-later",
        "upstream_url": "https://sourceforge.net/projects/mtx/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "mt-st",
        "role": "Magnetic tape drive control utility",
        "license": "GPL-2.0-or-later",
        "upstream_url": "https://github.com/iustin/mt-st",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "psmisc",
        "role": "Device ownership checks with fuser before tape unload",
        "license": "GPL-2.0-or-later",
        "upstream_url": "https://psmisc.sourceforge.net/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "sg3-utils",
        "role": "SCSI generic utilities for TapeAlert/drive telemetry",
        "license": "GPL-2.0-or-later AND BSD-3-Clause",
        "upstream_url": "https://sg.danny.cz/sg/sg3_utils.html",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "samba / smbclient / cifs-utils",
        "role": "SMB/CIFS remote backup source access",
        "license": "GPL-3.0-or-later",
        "upstream_url": "https://www.samba.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "nginx",
        "role": "TLS reverse proxy and static UI web server",
        "license": "BSD-2-Clause",
        "upstream_url": "https://nginx.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "openssl",
        "role": "TLS certificate generation and cryptographic primitives",
        "license": "Apache-2.0",
        "upstream_url": "https://www.openssl.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "gnupg",
        "role": "External GPG utility referenced by legacy encryption wrapper (optional; active software encryption uses cryptography AES-256-GCM)",
        "license": "GPL-3.0-or-later",
        "upstream_url": "https://gnupg.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "stenc",
        "role": "SCSI Tape Encryption CLI for LTO-4+ native drive encryption",
        "license": "GPL-2.0-or-later",
        "upstream_url": "https://github.com/scsitape/stenc",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "ffmpeg",
        "role": "Offline media proxy and thumbnail generation CLI",
        "license": "LGPL-2.1-or-later OR GPL-2.0-or-later",
        "upstream_url": "https://ffmpeg.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "ffprobe",
        "role": "Offline media metadata inspection CLI (packaged with ffmpeg)",
        "license": "LGPL-2.1-or-later OR GPL-2.0-or-later",
        "upstream_url": "https://ffmpeg.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "zstd",
        "role": "Optional external Zstandard compression CLI",
        "license": "BSD-3-Clause OR GPL-2.0-only",
        "upstream_url": "https://github.com/facebook/zstd",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "lz4",
        "role": "Optional external LZ4 compression CLI",
        "license": "BSD-2-Clause AND GPL-2.0-or-later",
        "upstream_url": "https://github.com/lz4/lz4",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "rclone",
        "role": "Optional external cloud/object storage transfer CLI for S3/B2 sources",
        "license": "MIT",
        "upstream_url": "https://rclone.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "nfs-common",
        "role": "Optional NFS client mount utilities for NFS backup sources",
        "license": "GPL-2.0-or-later",
        "upstream_url": "https://linux-nfs.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "python3",
        "role": "CPython 3.11+ runtime interpreter and standard library",
        "license": "PSF-2.0",
        "upstream_url": "https://www.python.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt",
    },
    {
        "name": "sqlite3",
        "role": "Embedded catalog, job, and audit SQL database",
        "license": "blessing",
        "upstream_url": "https://www.sqlite.org/",
        "redistributed": False,
        "installed_via": "Debian/Ubuntu apt / Python stdlib",
    },
]


def _normalize_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name.strip().lower())


def _parse_requirements(req_path: pathlib.Path) -> list[tuple[str, str]]:
    items: list[tuple[str, str]] = []
    if not req_path.exists():
        return items
    for raw in req_path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith("-r "):
            continue
        match = re.match(r"^([A-Za-z0-9._-]+)\s*==\s*([^\s;#]+)", line)
        if match:
            items.append((match.group(1), match.group(2)))
        else:
            name = re.split(r"[=<>!~;\[]", line, 1)[0].strip()
            if name:
                items.append((name, "unspecified"))
    return items


def _collect_dist_metadata() -> dict[str, importlib_metadata.Distribution]:
    dists: dict[str, importlib_metadata.Distribution] = {}
    for dist in importlib_metadata.distributions():
        name = dist.metadata.get("Name")
        if name:
            dists[_normalize_name(name)] = dist
    return dists


def _normalize_spdx(raw_license: str) -> str:
    cleaned = raw_license.strip()
    mapping = {
        "MIT License": "MIT",
        "BSD License": "BSD-3-Clause",
        "Apache Software License": "Apache-2.0",
        "Apache License 2.0": "Apache-2.0",
        "PSF-2.0": "PSF-2.0",
        "PSFL": "PSF-2.0",
        "Python Software Foundation License": "PSF-2.0",
        "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    }
    return mapping.get(cleaned, cleaned)


def _normalize_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if url.startswith("git+"):
        url = url[4:]
    if url.startswith("git://"):
        url = "https://" + url[len("git://"):]
    if url.startswith("ssh://git@"):
        url = "https://" + url[len("ssh://git@"):]
    if url.startswith("git@") and ":" in url:
        host, path = url[4:].split(":", 1)
        url = f"https://{host}/{path}"
    if url.endswith(".git"):
        url = url[:-4]
    return url


def _cdx_licenses(raw_license: str) -> list[dict[str, Any]]:
    lic = (raw_license or "").strip()
    if not lic or lic == "NOASSERTION":
        return [{"license": {"name": "NOASSERTION"}}]
    if lic == "BSD-2-Clause AND Public Domain":
        return [
            {"license": {"id": "BSD-2-Clause"}},
            {"license": {"name": "Public Domain (PyCrypto legacy portions)"}},
        ]
    if " OR " in lic or " AND " in lic or " WITH " in lic or lic.startswith("("):
        return [{"expression": lic}]
    return [{"license": {"id": lic}}]


def _describe_python_pkg(
    name: str,
    pinned_version: str,
    scope: str,
    dists: dict[str, importlib_metadata.Distribution],
) -> dict[str, Any]:
    norm = _normalize_name(name)
    dist = dists.get(norm)
    version = dist.version if dist and pinned_version == "unspecified" else pinned_version
    canonical_name = dist.metadata["Name"] if dist else name
    license_id = ""
    url = ""
    author = ""

    if dist:
        meta = dist.metadata
        license_id = _normalize_spdx(meta.get("License-Expression") or meta.get("License") or "")
        url = (meta.get("Home-page") or "").strip()
        if not url:
            for proj_url in meta.get_all("Project-URL", []):
                if "," in proj_url:
                    url = proj_url.split(",", 1)[1].strip()
                    break
        author = (meta.get("Author") or meta.get("Author-email") or meta.get("Maintainer") or "").strip()

    if norm in PYTHON_SPDX_OVERRIDES:
        override_lic, override_url = PYTHON_SPDX_OVERRIDES[norm]
        if not license_id or license_id.startswith("Copyright") or license_id in {"UNKNOWN", "BSD", "BSD, Public Domain"}:
            license_id = override_lic
        if not url:
            url = override_url

    if not license_id:
        license_id = "NOASSERTION"
    if not url:
        url = f"https://pypi.org/project/{canonical_name}/"

    return {
        "name": canonical_name,
        "version": version,
        "ecosystem": "pypi",
        "scope": scope,
        "redistributed": scope == "runtime",
        "license": license_id,
        "upstream_url": _normalize_url(url),
        "author": author,
        "purl": f"pkg:pypi/{norm}@{version}",
    }


def _describe_npm_packages(repo_root: pathlib.Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    lock_path = repo_root / "frontend" / "package-lock.json"
    if not lock_path.exists():
        return [], []
    lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
    packages = lock_data.get("packages", {})

    runtime: dict[tuple[str, str], dict[str, Any]] = {}
    dev_only: dict[tuple[str, str], dict[str, Any]] = {}

    for rel_path, info in sorted(packages.items()):
        if not rel_path:
            continue
        name = info.get("name") or rel_path.split("node_modules/")[-1]
        version = info.get("version") or "unspecified"
        is_dev = bool(info.get("dev", False))
        raw_lic = info.get("license") or ""

        pkg_json_path = repo_root / "frontend" / rel_path / "package.json"
        url = ""
        if pkg_json_path.exists():
            pkg_meta = json.loads(pkg_json_path.read_text(encoding="utf-8"))
            url = pkg_meta.get("homepage") or ""
            if not url:
                repo_field = pkg_meta.get("repository")
                if isinstance(repo_field, dict):
                    url = repo_field.get("url", "")
                elif isinstance(repo_field, str):
                    url = repo_field
            if not raw_lic:
                licenses_field = pkg_meta.get("licenses")
                if isinstance(licenses_field, list) and licenses_field and isinstance(licenses_field[0], dict):
                    raw_lic = licenses_field[0].get("type", "")

        if name in NPM_SPDX_OVERRIDES:
            ov_lic, ov_url = NPM_SPDX_OVERRIDES[name]
            if not raw_lic:
                raw_lic = ov_lic
            url = url or ov_url

        if not url:
            url = f"https://www.npmjs.com/package/{name}"
        if not raw_lic:
            raw_lic = "NOASSERTION"

        entry = {
            "name": name,
            "version": version,
            "ecosystem": "npm",
            "scope": "development" if is_dev else "runtime-bundled",
            "redistributed": not is_dev,
            "license": str(raw_lic),
            "upstream_url": _normalize_url(url),
            "purl": f"pkg:npm/{name.replace('@', '%40')}@{version}",
        }
        target = dev_only if is_dev else runtime
        target[(name, version)] = entry

    return (
        sorted(runtime.values(), key=lambda x: (x["name"].lower(), x["version"])),
        sorted(dev_only.values(), key=lambda x: (x["name"].lower(), x["version"])),
    )


def build_sbom_and_inventory(
    repo_root: pathlib.Path,
    version: str,
    commit: str,
    official_release: bool,
    verification_artifact: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    dists = _collect_dist_metadata()
    py_runtime = [
        _describe_python_pkg(n, v, "runtime", dists)
        for n, v in _parse_requirements(repo_root / "requirements.txt")
    ]
    py_dev = [
        _describe_python_pkg(n, v, "development", dists)
        for n, v in _parse_requirements(repo_root / "requirements-dev.txt")
    ]
    npm_runtime, npm_dev = _describe_npm_packages(repo_root)

    timestamp = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

    inventory = {
        "schema_version": "1.0",
        "project": "FossilSafe",
        "project_license": "AGPL-3.0-or-later",
        "version": version,
        "commit": commit,
        "official_release": official_release,
        "verification_artifact": verification_artifact,
        "generated_at_utc": timestamp,
        "website_excluded": True,
        "redistributed_runtime_python": py_runtime,
        "redistributed_runtime_frontend": npm_runtime,
        "external_system_prerequisites": EXTERNAL_SYSTEM_PREREQUISITES,
        "development_only_python": py_dev,
        "development_only_frontend": {
            "count": len(npm_dev),
            "packages": npm_dev,
        },
        "summary": {
            "runtime_python_count": len(py_runtime),
            "runtime_frontend_count": len(npm_runtime),
            "external_prerequisite_count": len(EXTERNAL_SYSTEM_PREREQUISITES),
            "dev_python_count": len(py_dev),
            "dev_frontend_count": len(npm_dev),
        },
    }

    cdx_components: list[dict[str, Any]] = []
    for item in py_runtime + npm_runtime:
        cdx_components.append(
            {
                "type": "library",
                "bom-ref": item["purl"],
                "name": item["name"],
                "version": item["version"],
                "scope": "required",
                "purl": item["purl"],
                "licenses": _cdx_licenses(item["license"]),
                "externalReferences": [{"type": "website", "url": item["upstream_url"]}],
            }
        )
    for prereq in EXTERNAL_SYSTEM_PREREQUISITES:
        cdx_components.append(
            {
                "type": "application",
                "bom-ref": f"pkg:generic/system/{_normalize_name(prereq['name'])}",
                "name": prereq["name"],
                "version": "system",
                "scope": "optional",
                "description": prereq["role"],
                "licenses": _cdx_licenses(prereq["license"]),
                "externalReferences": [{"type": "website", "url": _normalize_url(prereq["upstream_url"])}],
            }
        )

    sbom = {
        "bomFormat": "CycloneDX",
        "specVersion": "1.5",
        "serialNumber": f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, f'fossilsafe:{version}:{commit}')}",
        "version": 1,
        "metadata": {
            "timestamp": timestamp,
            "tools": {
                "components": [
                    {
                        "type": "application",
                        "name": "fossilsafe-generate-sbom",
                        "version": "1.0.0",
                    }
                ]
            },
            "component": {
                "type": "application",
                "name": "FossilSafe",
                "version": version,
                "licenses": [{"license": {"id": "AGPL-3.0-or-later"}}],
            },
            "properties": [
                {"name": "fossilsafe:git_commit", "value": commit},
                {"name": "fossilsafe:official_release", "value": str(official_release).lower()},
                {"name": "fossilsafe:verification_artifact", "value": str(verification_artifact).lower()},
                {"name": "fossilsafe:website_excluded", "value": "true"},
            ],
        },
        "components": cdx_components,
    }

    return sbom, inventory


def validate_cyclonedx_sbom(sbom: dict[str, Any]) -> None:
    try:
        from cyclonedx.schema import SchemaVersion
        from cyclonedx.validation.json import JsonStrictValidator
    except ImportError as exc:
        raise RuntimeError(
            "CycloneDX JSON Schema validation requires cyclonedx-python-lib[json-validation] "
            "(install requirements-dev.txt)."
        ) from exc
    validator = JsonStrictValidator(SchemaVersion.V1_5)
    err = validator.validate_str(json.dumps(sbom))
    if err is not None:
        raise ValueError(f"CycloneDX 1.5 strict schema validation failed: {err}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate CycloneDX 1.5 SBOM and dependency inventory.")
    parser.add_argument("--repo-root", default=".", help="Path to FossilSafe repository root")
    parser.add_argument("--output-dir", required=True, help="Directory to write SBOM.cdx.json and DEPENDENCY_INVENTORY.json")
    parser.add_argument("--version", default="dev", help="Release version string")
    parser.add_argument("--commit", default="unknown", help="Git commit SHA")
    parser.add_argument("--official-release", action="store_true", help="Mark inventory as an official clean-revision release")
    parser.add_argument("--verification-build", action="store_true", help="Mark inventory as a verification artifact")
    parser.add_argument("--validate", action="store_true", help="Validate generated SBOM against the CycloneDX 1.5 JSON Schema")
    args = parser.parse_args()

    repo_root = pathlib.Path(args.repo_root).resolve()
    out_dir = pathlib.Path(args.output_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    sbom, inventory = build_sbom_and_inventory(
        repo_root=repo_root,
        version=args.version,
        commit=args.commit,
        official_release=args.official_release and not args.verification_build,
        verification_artifact=args.verification_build,
    )

    if args.validate:
        validate_cyclonedx_sbom(sbom)

    (out_dir / "SBOM.cdx.json").write_text(json.dumps(sbom, indent=2) + "\n", encoding="utf-8")
    (out_dir / "DEPENDENCY_INVENTORY.json").write_text(json.dumps(inventory, indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
