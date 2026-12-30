"""ASC MHL (Media Hash List) v2 XML generation and XXE-safe verification.

Uses defusedxml for parsing untrusted source/tape manifests and never relies
on external network fetches or XML entities.
"""

from __future__ import annotations

import hashlib
import os
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import unquote

from defusedxml import ElementTree as SafeET

from backend.utils.checksums import compute_file_checksums
from backend.version import appliance_version

ASCMHL_DIR = "ascmhl"
ASCMHL_CHAIN_FILE = "ascmhl_chain.xml"
ASCMHL_NS = "urn:ASC:MHL:v2.0"
ASCMHL_DIR_NS = "urn:ASC:MHL:DIRECTORY:v2.0"


def _utc_iso_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _safe_rel_path(rel_path: str) -> str:
    norm = (rel_path or "").replace("\\", "/").lstrip("/")
    if not norm or ".." in norm.split("/") or "\x00" in norm:
        raise ValueError(f"Unsafe relative path for ASC MHL: {rel_path!r}")
    return norm


def _file_mtime_iso(mtime: Optional[Any]) -> str:
    if isinstance(mtime, str) and mtime.strip():
        return mtime.strip()
    if isinstance(mtime, (int, float)):
        return datetime.fromtimestamp(mtime, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return _utc_iso_now()


def _indent(elem: ET.Element, level: int = 0) -> None:
    i = "\n" + level * "  "
    if len(elem):
        if not elem.text or not elem.text.strip():
            elem.text = i + "  "
        if not elem.tail or not elem.tail.strip():
            elem.tail = i
        for child in elem:
            _indent(child, level + 1)
        if not elem[-1].tail or not elem[-1].tail.strip():
            elem[-1].tail = i
    elif level and (not elem.tail or not elem.tail.strip()):
        elem.tail = i


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _find_child_text(parent: ET.Element, name: str) -> Optional[str]:
    for child in parent:
        if _strip_ns(child.tag) == name:
            return (child.text or "").strip()
    return None


def _next_generation(ascmhl_dir: Path) -> Tuple[int, Optional[str]]:
    chain_path = ascmhl_dir / ASCMHL_CHAIN_FILE
    if not chain_path.is_file():
        return 1, None
    tree = SafeET.parse(str(chain_path))
    root = tree.getroot()
    max_gen = 0
    last_hash: Optional[str] = None
    for elem in root.iter():
        if _strip_ns(elem.tag) == "hashlist":
            try:
                gen = int(elem.attrib.get("sequencenr", "0"))
            except ValueError:
                continue
            if gen >= max_gen:
                max_gen = gen
                last_hash = _find_child_text(elem, "c4") or _find_child_text(elem, "sha256")
    return max_gen + 1, last_hash


def _update_chain_xml(ascmhl_dir: Path, seq_nr: int, mhl_filename: str, mhl_sha256: str) -> Path:
    chain_path = ascmhl_dir / ASCMHL_CHAIN_FILE
    if chain_path.is_file():
        tree = SafeET.parse(str(chain_path))
        root = tree.getroot()
    else:
        root = ET.Element("ascmhldirectory", {"version": "2.0", "xmlns": ASCMHL_DIR_NS})
    entry = ET.SubElement(root, "hashlist", {"sequencenr": str(seq_nr)})
    ET.SubElement(entry, "path").text = mhl_filename
    ET.SubElement(entry, "sha256").text = mhl_sha256
    _indent(root)
    xml_bytes = ET.tostring(root, encoding="utf-8", xml_declaration=True)
    tmp_path = ascmhl_dir / f".{ASCMHL_CHAIN_FILE}.tmp"
    tmp_path.write_bytes(xml_bytes)
    os.replace(tmp_path, chain_path)
    return chain_path


def write_ascmhl_manifest(
    root_dir: str | os.PathLike,
    entries: Sequence[Dict[str, Any]],
    *,
    location_name: str = "fossilsafe",
    job_id: Optional[Any] = None,
    tape_barcode: Optional[str] = None,
    comment: Optional[str] = None,
    default_algorithm: str = "sha256",
) -> Dict[str, Any]:
    """Generate a new ASC MHL v2 XML manifest and append it to ``ascmhl_chain.xml``."""
    base = Path(root_dir)
    ascmhl_dir = base / ASCMHL_DIR
    ascmhl_dir.mkdir(parents=True, exist_ok=True)

    seq_nr, prev_sha256 = _next_generation(ascmhl_dir)
    now_iso = _utc_iso_now()
    ts_slug = now_iso.replace(":", "").replace("-", "")
    safe_loc = re.sub(r"[^A-Za-z0-9._-]+", "_", location_name or "fossilsafe").strip("_") or "fossilsafe"
    mhl_filename = f"{seq_nr:04d}_{safe_loc}_{ts_slug}.mhl"

    hashlist = ET.Element("hashlist", {"version": "2.0", "xmlns": ASCMHL_NS})
    creatorinfo = ET.SubElement(hashlist, "creatorinfo")
    ET.SubElement(creatorinfo, "creationdate").text = now_iso
    ET.SubElement(creatorinfo, "hostname").text = os.uname().nodename if hasattr(os, "uname") else "fossilsafe"
    tool = ET.SubElement(creatorinfo, "tool", {"version": appliance_version()})
    tool.text = "FossilSafe"
    ET.SubElement(creatorinfo, "location").text = tape_barcode or safe_loc
    if job_id is not None or comment:
        note = f"job_id={job_id}" if job_id is not None else ""
        if comment:
            note = f"{note} {comment}".strip()
        ET.SubElement(creatorinfo, "comment").text = note

    processinfo = ET.SubElement(hashlist, "processinfo")
    process = ET.SubElement(processinfo, "process")
    ET.SubElement(process, "name").text = "archive"
    if prev_sha256:
        prev_elem = ET.SubElement(processinfo, "previoushashlist")
        ET.SubElement(prev_elem, "sha256").text = prev_sha256

    hashes_elem = ET.SubElement(hashlist, "hashes")
    recorded = 0
    for item in entries:
        rel = _safe_rel_path(str(item.get("file_path") or item.get("path") or ""))
        size = int(item.get("file_size") if item.get("file_size") is not None else (item.get("size") or 0))
        sha256_val = (item.get("checksum_sha256") or item.get("sha256") or item.get("checksum") or "").strip().lower()
        xxh64_val = (item.get("checksum_xxhash64") or item.get("xxhash64") or "").strip().lower()
        if not sha256_val and not xxh64_val:
            continue
        h_elem = ET.SubElement(hashes_elem, "hash")
        path_elem = ET.SubElement(h_elem, "path", {"size": str(size), "lastmodificationdate": _file_mtime_iso(item.get("mtime"))})
        path_elem.text = rel
        if sha256_val:
            ET.SubElement(h_elem, "sha256", {"action": "original"}).text = sha256_val
        if xxh64_val:
            ET.SubElement(h_elem, "xxh64be", {"action": "original"}).text = xxh64_val
        recorded += 1

    _indent(hashlist)
    xml_bytes = ET.tostring(hashlist, encoding="utf-8", xml_declaration=True)
    mhl_path = ascmhl_dir / mhl_filename
    mhl_path.write_bytes(xml_bytes)
    mhl_sha256 = hashlib.sha256(xml_bytes).hexdigest()
    chain_path = _update_chain_xml(ascmhl_dir, seq_nr, mhl_filename, mhl_sha256)

    return {
        "sequence": seq_nr,
        "manifest_path": str(mhl_path),
        "manifest_rel_path": f"{ASCMHL_DIR}/{mhl_filename}",
        "chain_path": str(chain_path),
        "manifest_sha256": mhl_sha256,
        "entries_count": recorded,
        "default_algorithm": default_algorithm,
    }


def parse_ascmhl_file(mhl_path: str | os.PathLike) -> Dict[str, Any]:
    """Safely parse an ASC MHL v2 XML file (XXE disabled via defusedxml)."""
    tree = SafeET.parse(str(mhl_path))
    root = tree.getroot()
    if _strip_ns(root.tag) != "hashlist":
        raise ValueError(f"Invalid ASC MHL root tag: {root.tag}")
    entries: List[Dict[str, Any]] = []
    creator: Dict[str, str] = {}
    for child in root:
        tag = _strip_ns(child.tag)
        if tag == "creatorinfo":
            for c in child:
                creator[_strip_ns(c.tag)] = (c.text or "").strip()
        elif tag == "hashes":
            for h in child:
                if _strip_ns(h.tag) != "hash":
                    continue
                rel = None
                size = None
                sha256_val = None
                xxh64_val = None
                for field in h:
                    ftag = _strip_ns(field.tag)
                    if ftag == "path":
                        rel = unquote((field.text or "").strip())
                        raw_size = field.attrib.get("size")
                        if raw_size is not None and raw_size.isdigit():
                            size = int(raw_size)
                    elif ftag == "sha256":
                        sha256_val = (field.text or "").strip().lower()
                    elif ftag in ("xxh64be", "xxhash64", "xxh64"):
                        xxh64_val = (field.text or "").strip().lower()
                if rel:
                    entries.append({
                        "path": _safe_rel_path(rel),
                        "size": size,
                        "sha256": sha256_val or None,
                        "xxhash64": xxh64_val or None,
                    })
    return {
        "version": root.attrib.get("version", "2.0"),
        "creator": creator,
        "entries": entries,
    }


def verify_ascmhl_directory(root_dir: str | os.PathLike) -> Dict[str, Any]:
    """Verify chain integrity and every recorded file hash inside ``<root_dir>/ascmhl/``."""
    base = Path(root_dir).resolve()
    ascmhl_dir = base / ASCMHL_DIR
    if not ascmhl_dir.is_dir():
        return {
            "found": False,
            "valid": False,
            "verified": 0,
            "mismatched": [],
            "missing": [],
            "chain_errors": ["No ascmhl directory found"],
        }

    chain_errors: List[str] = []
    chain_path = ascmhl_dir / ASCMHL_CHAIN_FILE
    manifest_files: List[Path] = []

    if chain_path.is_file():
        chain_tree = SafeET.parse(str(chain_path))
        chain_root = chain_tree.getroot()
        for elem in chain_root:
            if _strip_ns(elem.tag) != "hashlist":
                continue
            rel = _find_child_text(elem, "path")
            expected_sha = (_find_child_text(elem, "sha256") or "").lower()
            if not rel:
                chain_errors.append("Chain entry missing path")
                continue
            try:
                safe_name = _safe_rel_path(rel)
            except ValueError as exc:
                chain_errors.append(str(exc))
                continue
            mpath = (ascmhl_dir / safe_name).resolve()
            if ascmhl_dir.resolve() not in mpath.parents:
                chain_errors.append(f"Chain entry escapes ascmhl directory: {rel}")
                continue
            if not mpath.is_file():
                chain_errors.append(f"Missing manifest listed in chain: {safe_name}")
                continue
            if expected_sha:
                actual_sha = hashlib.sha256(mpath.read_bytes()).hexdigest()
                if actual_sha != expected_sha:
                    chain_errors.append(f"Chain hash mismatch for {safe_name}")
            manifest_files.append(mpath)
    else:
        manifest_files = sorted(ascmhl_dir.glob("*.mhl"))

    if not manifest_files:
        return {
            "found": True,
            "valid": False,
            "verified": 0,
            "mismatched": [],
            "missing": [],
            "chain_errors": chain_errors or ["No .mhl manifests found"],
        }

    # Latest entry per path wins across chained generations.
    latest_entries: Dict[str, Dict[str, Any]] = {}
    for mpath in manifest_files:
        parsed = parse_ascmhl_file(mpath)
        for entry in parsed["entries"]:
            latest_entries[entry["path"]] = entry

    verified = 0
    mismatched: List[Dict[str, str]] = []
    missing: List[str] = []

    for rel, entry in sorted(latest_entries.items()):
        target = (base / rel).resolve()
        if base not in target.parents:
            mismatched.append({"path": rel, "reason": "Path escapes root directory"})
            continue
        if not target.is_file():
            missing.append(rel)
            continue
        if entry["size"] is not None and target.stat().st_size != entry["size"]:
            mismatched.append({"path": rel, "reason": "File size mismatch"})
            continue
        want_sha = bool(entry.get("sha256"))
        want_xxh = bool(entry.get("xxhash64"))
        if not want_sha and not want_xxh:
            mismatched.append({"path": rel, "reason": "No checksum recorded in manifest"})
            continue
        alg = "sha256+xxhash64" if (want_sha and want_xxh) else ("xxhash64" if want_xxh else "sha256")
        computed = compute_file_checksums(target, algorithm=alg)
        if want_sha and computed["sha256"] != entry["sha256"]:
            mismatched.append({"path": rel, "reason": "SHA-256 mismatch"})
            continue
        if want_xxh and computed["xxhash64"] != entry["xxhash64"]:
            mismatched.append({"path": rel, "reason": "xxHash64 mismatch"})
            continue
        verified += 1

    valid = (not chain_errors) and (not mismatched) and (not missing) and (verified > 0 or not latest_entries)
    return {
        "found": True,
        "valid": valid,
        "verified": verified,
        "total_entries": len(latest_entries),
        "manifests_checked": len(manifest_files),
        "mismatched": mismatched,
        "missing": missing,
        "chain_errors": chain_errors,
    }
