# Contributing to FossilSafe

Navigation: [README](README.md) · [Documentation Hub](docs/README.md) · [Backend Guide](backend/README.md) · [DCO](DCO.md)

Thank you for contributing to FossilSafe. This project is maintained by a solo developer, so hardware compatibility reports, bug reports, documentation updates, and focused pull requests are especially valuable.

---

## How to Contribute

1. **Hardware Compatibility Reports**: If you test FossilSafe on a drive or robotic library, open an issue or PR with `lsscsi -g` output, `mtx` behavior, and any required settings for [docs/COMPATIBILITY.md](docs/COMPATIBILITY.md).
2. **Bug Reports**: Search existing issues first, then open an issue with reproduction steps, OS version, hardware details, and redacted logs or diagnostic reports ([docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md)).
3. **Pull Requests**: Fork the repository, branch from `main`, follow existing conventions, and keep changes well-scoped.

---

## Developer Certificate of Origin (DCO)

Contributions require a `Signed-off-by` line certifying the Developer Certificate of Origin ([DCO.md](DCO.md)):

```bash
git commit -s -m "Describe your change"
```

---

## Development Setup

Developers need Python 3.11+ and Node.js 22+ / npm:

```bash
python3 -m venv .venv
.venv/bin/pip install --upgrade pip
.venv/bin/pip install -r requirements.txt -r requirements-dev.txt
(cd frontend && npm ci)
```

- **Python dependencies**: Runtime dependencies are pinned in `requirements.txt`; development, test, and SBOM tools (`pytest`, `hypothesis`, `pip-audit`, `cyclonedx-python-lib`, `jsonschema`) live in `requirements-dev.txt`.
- **Frontend dependencies**: Managed via `frontend/package.json` and `frontend/package-lock.json`.
- **Attribution & SBOM**: Keep [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) synchronized when changing runtime or dev dependencies, and verify SBOM generation via `scripts/generate-sbom.py --validate`.

---

## Verification & Parity Checks

Run the full verification suite before opening a pull request or creating a release:

```bash
# Backend unit and parity tests
PYTHONPATH=. .venv/bin/python -m pytest -rs backend/tests/

# OpenAPI contract and documentation/link drift checks (dev-only tools)
PYTHONPATH=. .venv/bin/python backend/generate_openapi.py --check
PYTHONPATH=. .venv/bin/python scripts/check_docs.py

# Frontend lint, TypeScript check, unit tests, and production build
(cd frontend && npm run lint && npx tsc -b && CI=true npx vitest run && npm run build)
```

If you add or modify any Flask route, regenerate `backend/openapi.json` and `docs/API_MATRIX.md`:

```bash
PYTHONPATH=. .venv/bin/python backend/generate_openapi.py --write-matrix docs/API_MATRIX.md
```

---

## Release Creation

Official release archives must be built from a clean, committed Git revision (`git status` clean):

```bash
VERSION=1.0.1  # example release, without a leading v
./scripts/build-release.sh --version "$VERSION"
(cd dist-releases && sha256sum -c "fossilsafe-$VERSION.tar.gz.sha256")
```

The build script runs all frontend and backend gates, builds `frontend/dist/`, generates and schema-validates `SBOM.cdx.json` and `DEPENDENCY_INVENTORY.json`, records SHA-256 hashes in `RELEASE_MANIFEST.json`, excludes dev/test files (including `backend/generate_openapi.py` and `scripts/check_docs.py`), and writes `dist-releases/fossilsafe-<version>.tar.gz`, `.sha256`, and `-test-report.txt`. Pass `--from-working-tree` or `--verification-build` only for non-official verification archives. Never rename a verification archive for publication.

Before publishing an alpha, check the manifest version, commit and official release flag. Test the exact archive on an isolated Linux host with fresh UI and headless installs, upgrade from the previous published version, restart and rollback. Verify CLI sign-in and a restore to a separate destination. Record hardware limitations in the release notes. The prerelease tag must match `v$VERSION` at the build commit. Attach the appliance tarball and its matching checksum together. The bootstrap can select prereleases immediately.
