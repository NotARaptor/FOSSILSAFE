"""Generate and validate the plain-text recovery files for a standard LTFS volume."""
import csv
import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from backend.catalog_security import verify_catalog

README = "FOSSILSAFE_README.txt"
MANIFEST = "FOSSILSAFE_MANIFEST.csv"
CHECKSUMS = "FOSSILSAFE_CHECKSUMS.sha256"
FILES = (README, MANIFEST, CHECKSUMS)
INDEX = "FOSSILSAFE_CATALOG_INDEX.json"


def digest(path):
    with path.open("rb") as stream:
        h = hashlib.sha256()
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def validate_existing(root: Path, barcode: str, trusted_public_keys=None):
    """Only replace files bound to this cartridge by a trusted signed index."""
    index = root / INDEX
    folder = root / "FOSSILSAFE_CATALOGS"
    latest = root / "FOSSILSAFE_CATALOG.json"
    if any(p.is_symlink() for p in (index, folder, latest)):
        raise ValueError("Unsafe LTFS metadata link")
    existing = {name for name in FILES if os.path.lexists(root / name)}
    data = json.loads(index.read_text(encoding="utf-8")) if index.is_file() else {}
    jobs = list(folder.glob("*.json"))
    if "recovery_sha256" not in data and not existing:
        # Legacy cartridges predate recovery files. A marked job requires them
        # even when the index and all three root files disappeared together.
        for path in jobs + ([latest] if latest.exists() else []):
            if path.is_symlink() or not path.is_file():
                raise ValueError("Unsafe tape catalog")
            if json.loads(path.read_text(encoding="utf-8")).get("portable_recovery_version"):
                raise ValueError("Missing portable recovery index")
        return set()
    if data.get("tape_barcode") != barcode or not verify_catalog(
            data, trusted_public_keys=trusted_public_keys)[0]:
        raise ValueError("Untrusted recovery index or wrong volume")
    hashes = data.get("recovery_sha256") or {}
    if existing != set(FILES) or set(hashes) != existing:
        raise ValueError("Missing or unowned recovery files")
    expected = {entry["filename"]: entry["sha256"] for entry in data["catalogs"]}
    if not expected or set(expected) != {p.name for p in jobs}:
        raise ValueError("Catalog inventory differs from signed index")
    checks = [(root / name, hashes[name]) for name in FILES]
    checks.append((latest, data.get("latest_sha256")))
    checks.extend((path, expected[path.name]) for path in jobs)
    for path, checksum in checks:
        if path.is_symlink() or not path.is_file() or digest(path) != checksum:
            raise ValueError(f"Recovery metadata integrity failure: {path.name}")
    return existing


def _cell(value):
    # Reversible escaping protects spreadsheets and keeps one physical row per file.
    text = str(value if value is not None else "")
    return "".join(f"%{ord(c):02X}" if c == "%" or ord(c) < 32 or
                   (i == 0 and c in "=+-@ ") else c for i, c in enumerate(text))


def _sum_line(path, checksum):
    if not path or path.startswith("/") or ".." in path.split("/") or "\0" in path:
        raise ValueError("Unsafe stored path in tape catalog")
    escaped = path.replace("\\", "\\\\").replace("\n", "\\n").replace("\r", "\\r")
    return ("\\" if escaped != path else "") + f"{checksum}  ./{escaped}\n"


GUIDE = """FossilSafe | Recover files from LTFS
Cartridge {barcode}

1. Load this tape in a compatible drive. Mount it read-only with LTFS.
   Do not format, repair or initialize it. Use a separate disk for recovery.
2. Open FOSSILSAFE_MANIFEST.csv as UTF-8 text. Select a run by its run_id
   and creation time. Copy the stored_path for each resident row to a new
   folder under the original_path relative to the source root. Find the
   original roots in the job catalog sources field. Decode %HH
   escapes once in CSV fields (including %25 for a literal percent sign).
   Use a CSV reader. Never execute filenames or follow links outside the mount.
   FOSSILSAFE_VERSIONS/ holds separate copies of reused or reserved names.
   Keep runs separate and check destination filename and case compatibility.
3. For plain payloads, a normal file copy is sufficient. Whole files stay
   on one tape. To restore a set, collect its volumes in sequence. Only the
   final signed catalog confirms all members. A candidate may have changed.
   For an inherited row find the same backup_set_id, original_path and
   original_sha256 in an earlier run. It may be on another cartridge.
4. To check resident payloads from the tape root with GNU Coreutils, run
       sha256sum -c FOSSILSAFE_CHECKSUMS.sha256
   This reads all listed files and can take time. These hashes cover bytes
   as read through LTFS. A blank stored_sha256 means no stored hash was
   recorded. Check the original_sha256 after decoding the file instead.
5. For drive encryption, unlock the tape with the original key first using the
   hardware_key_id recorded in FOSSILSAFE_MANIFEST.csv (keys are never stored
   on tape). FSLTO02 and FSLTO03 use chunked AES-256-GCM; FSLTO03 compresses
   before encrypting in a single pass. Use the original passphrase and a
   compatible authenticated decoder or FossilSafe. Then decompress if needed.
   For gzip, zstd or lz4 use the matching tool with -dc on a copy, e.g.
       gzip -dc < input.bin > restored.bin
   Use a new destination. Extensions may not identify the stored format.
   If bundle_path is set in FOSSILSAFE_MANIFEST.csv, extract members from
   FOSSILSAFE_BUNDLES/ with POSIX tar (after decoding if encrypted/compressed)
   or read bundle_member_offset / bundle_member_length directly on plain tars.
   Optional ascmhl/ folders contain ASC MHL v2 XML manifests for ingest chains.
6. Verify each recovered file against original_sha256 (and xxhash64 when
   recorded under checksum_algorithm) plus original_bytes.
   xxHash64 is non-cryptographic; catalog signing always uses Ed25519+SHA-256.
   Checksums alone cannot authenticate a tape. Verify the signed index and
   job catalogs against a separately trusted public key before relying on them.
   FOSSILSAFE_CATALOGS/ contains signed job records. The root catalog only
   describes the latest job. Files outside the catalogs are not inventoried.

Runs on this cartridge
"""


def publish(root: Path, barcode: str, catalogs, *, defer_sync: bool = False):
    """Stream signed job history into portable files without rereading old payloads.

    When defer_sync=True, per-file fsync and readback checks are omitted so the caller
    can flush once on the final index write and verify all files in one sequential pass.
    """
    with tempfile.TemporaryDirectory(prefix="fs-recovery-") as work:
        base = Path(work)
        with (base / README).open("w", encoding="utf-8") as guide, \
             (base / MANIFEST).open("w", encoding="utf-8", newline="") as manifest, \
             (base / CHECKSUMS).open("w", encoding="utf-8") as sums:
            guide.write(GUIDE.format(barcode=_cell(barcode)))
            rows = csv.writer(manifest)
            rows.writerow("barcode volume run_id created_utc backup_set_id mode kind original_path "
                          "stored_path original_bytes original_sha256 stored_sha256 checksum_algorithm "
                          "xxhash64 bundle_path bundle_member_offset bundle_member_length hardware_key_id "
                          "compression encryption catalog".split())
            for name, cat in catalogs:
                if cat.get("tape_barcode") != barcode or not verify_catalog(cat)[0]:
                    raise ValueError(f"Cannot publish untrusted catalog {name}")
                seq = cat.get("tape_sequence") or {}
                volume = seq.get("volume_number", "?")
                run = cat.get("run_id") or name
                codec = cat.get("compression") or "none"
                enc = cat.get("encryption") or {}
                fmt = (enc.get("format") or enc.get("algorithm") or "unknown") if enc.get("enabled") else "none"
                hw_key_id = enc.get("key_id") or cat.get("hardware_key_id") or ""
                members = ", ".join(seq.get("members") or []) or "unconfirmed"
                guide.write(f"\n{_cell(run)} | {_cell(cat.get('created_at'))} | volume {volume} "
                            f"of {seq.get('total_volumes') or '?'}\n"
                            f"Members {_cell(members)} | previous {_cell(seq.get('prev_tape')) or '-'} "
                            f"| next candidate {_cell(seq.get('next_candidate')) or '-'}\n"
                            f"Compression {_cell(codec)} | encryption {_cell(fmt)}"
                            f"{' (key_id ' + _cell(hw_key_id) + ')' if hw_key_id else ''}\n")
                for kind, field in (("resident", "files"), ("inherited", "inherited_files")):
                    for item in cat.get(field, []):
                        original = item["path"]
                        checksum = item.get("checksum") or ""
                        chk_alg = item.get("checksum_algorithm") or cat.get("checksum_algorithm") or "sha256"
                        xxh64 = item.get("checksum_xxhash64") or item.get("xxhash64") or ""
                        bpath = item.get("bundle_path") or ""
                        boff = item.get("bundle_member_offset") if item.get("bundle_member_offset") is not None else ""
                        blen = item.get("bundle_member_length") if item.get("bundle_member_length") is not None else ""
                        path = stored = ""
                        if kind == "resident":
                            path = item.get("file_path_on_tape") or original
                            stored = item.get("stored_sha256") or ""
                            if not stored and codec == "none" and fmt in ("none", "hardware"):
                                stored = checksum
                            if re.fullmatch("[0-9a-fA-F]{64}", stored):
                                sums.write(_sum_line(path, stored))
                            else:
                                stored = ""
                        rows.writerow(map(_cell, (barcode, volume, run, cat.get("created_at"),
                            cat.get("backup_set_id"), cat.get("backup_mode"), kind, original,
                            path, item.get("size"), checksum, stored, chk_alg, xxh64,
                            bpath, boff, blen, hw_key_id,
                            codec if path else "", fmt if path else "", name)))
        hashes = {}
        for name in FILES:
            source = base / name
            hashes[name] = digest(source)
            fd, tmp = tempfile.mkstemp(dir=root, prefix=".recovery-")
            try:
                with os.fdopen(fd, "wb") as dst, source.open("rb") as src:
                    shutil.copyfileobj(src, dst)
                    dst.flush()
                    if not defer_sync:
                        os.fsync(dst.fileno())
                if not defer_sync and digest(Path(tmp)) != hashes[name]:
                    raise IOError(f"Recovery file readback failed: {name}")
                os.replace(tmp, root / name)
            finally:
                Path(tmp).unlink(missing_ok=True)
        return hashes
