"""Deterministic large-file multi-volume splitting and reassembly for LTFS."""
import hashlib
import os
import shutil
import tempfile
from typing import Callable, Dict, List, Optional

_CHUNK_SIZE = 1024 * 1024


def split_file_into_parts(
    src_path: str,
    part_capacities: List[int],
    out_dir_fn: Callable[[int], str],
    rel_path: str,
    volume_barcodes: Optional[List[str]] = None,
) -> Dict:
    """Split a large file deterministically into `<rel_path>.part.001..N`.

    Ordinary files that fit inside `part_capacities[0]` are NOT split and
    return ``{"split": False}`` so they remain directly LTFS-readable.
    """
    if not part_capacities or any(int(c) <= 0 for c in part_capacities):
        raise ValueError("part_capacities must contain positive byte sizes")
    file_size = os.path.getsize(src_path)
    if file_size <= int(part_capacities[0]):
        return {"split": False, "path": rel_path, "size": file_size}

    if sum(int(c) for c in part_capacities) < file_size:
        raise ValueError("Insufficient combined volume capacity to split file")

    whole_hasher = hashlib.sha256()
    parts: List[Dict] = []
    offset = 0
    part_num = 1

    with open(src_path, "rb") as src:
        for vol_idx, cap in enumerate(part_capacities):
            if offset >= file_size:
                break
            to_write = min(int(cap), file_size - offset)
            if to_write <= 0:
                continue
            out_dir = out_dir_fn(vol_idx)
            part_rel = f"{rel_path}.part.{part_num:03d}"
            dest_path = os.path.join(out_dir, part_rel)
            os.makedirs(os.path.dirname(dest_path), exist_ok=True)

            part_hasher = hashlib.sha256()
            written = 0
            with open(dest_path, "wb") as dst:
                while written < to_write:
                    chunk = src.read(min(_CHUNK_SIZE, to_write - written))
                    if not chunk:
                        break
                    whole_hasher.update(chunk)
                    part_hasher.update(chunk)
                    dst.write(chunk)
                    written += len(chunk)

            parts.append({
                "part_number": part_num,
                "part_path": part_rel,
                "offset": offset,
                "length": written,
                "sha256": part_hasher.hexdigest(),
                "volume_barcode": (
                    volume_barcodes[vol_idx]
                    if volume_barcodes and vol_idx < len(volume_barcodes)
                    else None
                ),
            })
            offset += written
            part_num += 1

    return {
        "split": True,
        "path": rel_path,
        "size": file_size,
        "sha256": whole_hasher.hexdigest(),
        "total_parts": len(parts),
        "parts": parts,
    }


def reassemble_split_file(
    parts: List[Dict],
    dest_path: str,
    expected_whole_sha256: Optional[str] = None,
) -> str:
    """Verify part hashes/offsets and atomically reassemble split parts into `dest_path`.

    Each entry in `parts` must supply `file_path` (resolved on-disk path),
    `part_number`, `offset`, `length`, and `sha256`.
    """
    if not parts:
        raise ValueError("No parts provided for reassembly")
    ordered = sorted(parts, key=lambda p: int(p["part_number"]))
    expected_offset = 0
    for idx, p in enumerate(ordered, start=1):
        if int(p["part_number"]) != idx:
            raise ValueError(f"Missing or out-of-order part: expected part {idx}, got {p['part_number']}")
        if int(p["offset"]) != expected_offset:
            raise ValueError(f"Offset gap at part {idx}: expected {expected_offset}, got {p['offset']}")
        if not os.path.isfile(p["file_path"]):
            raise FileNotFoundError(f"Missing split part file: {p['file_path']}")
        expected_offset += int(p["length"])

    os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
    fd, tmp_out = tempfile.mkstemp(prefix=".reassemble_", dir=os.path.dirname(os.path.abspath(dest_path)))
    whole_hasher = hashlib.sha256()
    try:
        with os.fdopen(fd, "wb") as out:
            for p in ordered:
                part_hasher = hashlib.sha256()
                part_bytes = 0
                with open(p["file_path"], "rb") as pin:
                    while True:
                        chunk = pin.read(_CHUNK_SIZE)
                        if not chunk:
                            break
                        part_hasher.update(chunk)
                        whole_hasher.update(chunk)
                        out.write(chunk)
                        part_bytes += len(chunk)
                if part_bytes != int(p["length"]):
                    raise ValueError(f"Part {p['part_number']} size mismatch: expected {p['length']}, got {part_bytes}")
                if part_hasher.hexdigest() != p["sha256"]:
                    raise ValueError(f"Part {p['part_number']} SHA-256 checksum mismatch")

        digest = whole_hasher.hexdigest()
        if expected_whole_sha256 and digest != expected_whole_sha256:
            raise ValueError(f"Whole-file SHA-256 mismatch: expected {expected_whole_sha256}, got {digest}")

        shutil.move(tmp_out, dest_path)
        return digest
    except Exception:
        try:
            os.unlink(tmp_out)
        except OSError:
            pass
        raise
