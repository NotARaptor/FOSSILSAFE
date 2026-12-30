"""Deterministic optional small-file auto-bundling ("staging packer") for LTFS.

Small files (size <= threshold) are packed into indexed POSIX tar bundles under
``FOSSILSAFE_BUNDLES/bundle_NNNN.tar`` (or ``.fslto3``/``.fslto2`` when wrapped
with PayloadCodec compression/encryption). Files larger than the threshold stay
directly 1:1 on LTFS.
"""

from __future__ import annotations

import hashlib
import io
import os
import shutil
import tarfile
import tempfile
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from backend.utils.checksums import (
    DEFAULT_CHECKSUM_ALGORITHM,
    compute_file_checksums,
    verify_file_checksums,
)
from backend.utils.payload_codec import PayloadCodec

BUNDLES_DIR_NAME = "FOSSILSAFE_BUNDLES"
DEFAULT_BUNDLE_FILE_THRESHOLD_BYTES = 16 * 1024 * 1024  # 16 MiB
DEFAULT_BUNDLE_TARGET_SIZE_BYTES = 4 * 1024 * 1024 * 1024  # 4 GiB
_CHUNK_SIZE = 1024 * 1024


def _safe_rel_path(rel_path: str) -> str:
    norm = (rel_path or "").replace("\\", "/").lstrip("/")
    if not norm or ".." in norm.split("/") or "\x00" in norm:
        raise ValueError(f"Unsafe relative path for bundle member: {rel_path!r}")
    return norm


def _safe_restore_mode(recorded_mode: Optional[int]) -> int:
    if recorded_mode is None or isinstance(recorded_mode, bool):
        return 0o644
    try:
        mode = int(recorded_mode)
    except (TypeError, ValueError):
        return 0o644
    if mode < 0:
        return 0o644
    return (mode & 0o0755) | 0o0400


def partition_small_and_large(
    files: Sequence[Dict[str, Any]],
    threshold_bytes: int = DEFAULT_BUNDLE_FILE_THRESHOLD_BYTES,
) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]]]:
    """Deterministically split files into (small_to_bundle, large_direct)."""
    small: List[Dict[str, Any]] = []
    large: List[Dict[str, Any]] = []
    limit = max(0, int(threshold_bytes))
    for item in sorted(files, key=lambda f: str(f.get("relative_path") or f.get("file_path") or f.get("path") or "")):
        sz = int(item.get("size") if item.get("size") is not None else (item.get("file_size") or 0))
        if sz <= limit:
            small.append(item)
        else:
            large.append(item)
    return small, large


class SmallFileBundler:
    """Packs eligible small files into indexed POSIX tar bundles."""

    def __init__(
        self,
        staging_dir: str | os.PathLike,
        *,
        file_threshold_bytes: int = DEFAULT_BUNDLE_FILE_THRESHOLD_BYTES,
        target_size_bytes: int = DEFAULT_BUNDLE_TARGET_SIZE_BYTES,
        checksum_algorithm: str = DEFAULT_CHECKSUM_ALGORITHM,
        compression: str = "none",
        encryption: str = "none",
        password: Optional[str] = None,
        use_v3: bool = True,
    ):
        self.staging_dir = Path(staging_dir)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self.file_threshold_bytes = max(0, int(file_threshold_bytes))
        self.target_size_bytes = max(1024, int(target_size_bytes))
        self.checksum_algorithm = checksum_algorithm or DEFAULT_CHECKSUM_ALGORITHM
        self.compression = (compression or "none").lower()
        self.encryption = (encryption or "none").lower()
        self.password = password
        self.use_v3 = use_v3

    def _bundle_suffix(self) -> str:
        if self.encryption == "software":
            return ".fslto3" if self.use_v3 else ".fslto2"
        if self.compression != "none":
            return f".{self.compression}"
        return ""

    def pack_and_write(
        self,
        files: Sequence[Dict[str, Any]],
        output_root: str | os.PathLike,
        *,
        on_bundle_written: Optional[Callable[[Dict[str, Any]], None]] = None,
    ) -> Dict[str, Any]:
        """Pack small files into one or more bundles under ``output_root/FOSSILSAFE_BUNDLES/``.

        Returns a dict containing:
        - ``members``: per-file catalog records including ``bundle_path``,
          ``bundle_member_offset``, ``bundle_member_length``, checksums, mode, mtime.
        - ``bundles``: list of bundle file metadata dicts (path, size, member_count, sha256).
        - ``large_files``: files above threshold left for 1:1 LTFS writing.
        """
        if self.encryption == "software" and not self.password:
            raise ValueError("Encryption password is required for encrypted small-file bundles")

        small, large = partition_small_and_large(files, self.file_threshold_bytes)
        if not small:
            return {"members": [], "bundles": [], "large_files": large}

        out_base = Path(output_root) / BUNDLES_DIR_NAME
        out_base.mkdir(parents=True, exist_ok=True)

        # Group small files deterministically into target-sized batches.
        batches: List[List[Dict[str, Any]]] = []
        current_batch: List[Dict[str, Any]] = []
        current_size = 0
        for item in small:
            sz = int(item.get("size") if item.get("size") is not None else (item.get("file_size") or 0))
            if current_batch and (current_size + sz > self.target_size_bytes):
                batches.append(current_batch)
                current_batch = []
                current_size = 0
            current_batch.append(item)
            current_size += sz
        if current_batch:
            batches.append(current_batch)

        all_members: List[Dict[str, Any]] = []
        bundles_meta: List[Dict[str, Any]] = []
        enc_suffix = self._bundle_suffix()

        for b_idx, batch in enumerate(batches, start=1):
            bundle_name = f"bundle_{b_idx:04d}.tar{enc_suffix}"
            bundle_rel = f"{BUNDLES_DIR_NAME}/{bundle_name}"
            dest_bundle_path = out_base / bundle_name

            fd, tmp_tar_path = tempfile.mkstemp(prefix=f".bundle_{b_idx:04d}_", suffix=".tar", dir=str(self.staging_dir))
            os.close(fd)
            tmp_encoded_path: Optional[str] = None
            try:
                batch_members: List[Dict[str, Any]] = []
                with tarfile.open(tmp_tar_path, mode="w", format=tarfile.PAX_FORMAT) as tf:
                    for item in batch:
                        src_path = str(item.get("path") or item.get("source_path") or "")
                        rel_path = _safe_rel_path(str(item.get("relative_path") or item.get("file_path") or os.path.basename(src_path)))
                        st = os.stat(src_path)
                        hashes = compute_file_checksums(src_path, algorithm=self.checksum_algorithm)

                        info = tarfile.TarInfo(name=rel_path)
                        info.size = st.st_size
                        info.mtime = int(st.st_mtime)
                        info.mode = st.st_mode & 0o777
                        with open(src_path, "rb") as src_fh:
                            tf.addfile(info, fileobj=src_fh)

                        batch_members.append({
                            "file_path": rel_path,
                            "file_path_on_tape": bundle_rel,
                            "file_size": st.st_size,
                            "file_mode": st.st_mode & 0o777,
                            "file_mtime": st.st_mtime,
                            "checksum": hashes.get("sha256") or "",
                            "checksum_algorithm": self.checksum_algorithm,
                            "checksum_xxhash64": hashes.get("xxhash64"),
                            "bundle_path": bundle_rel,
                            "bundle_member_offset": 0,
                            "bundle_member_length": int(st.st_size),
                            "compression": self.compression,
                            "encryption_algorithm": "aes-256-gcm" if self.encryption == "software" else "none",
                            "is_encrypted": self.encryption == "software",
                        })

                # Re-open written tar to read authoritative PAX/USTAR member data offsets.
                with tarfile.open(tmp_tar_path, mode="r") as tf_read:
                    offset_by_name = {m.name: int(m.offset_data) for m in tf_read.getmembers() if m.isfile()}
                for mrec in batch_members:
                    if mrec["file_path"] not in offset_by_name:
                        raise RuntimeError(f"Failed to index written bundle member: {mrec['file_path']}")
                    mrec["bundle_member_offset"] = offset_by_name[mrec["file_path"]]

                write_src = tmp_tar_path
                if self.encryption == "software" or self.compression != "none":
                    if self.encryption == "software" and self.use_v3:
                        tmp_encoded_path = tmp_tar_path + enc_suffix
                        PayloadCodec.stream_encode(
                            tmp_tar_path,
                            tmp_encoded_path,
                            compression=self.compression,
                            encryption="software",
                            encryption_password=self.password,
                        )
                        write_src = tmp_encoded_path
                    else:
                        encoded_out = PayloadCodec.encode_file(
                            tmp_tar_path,
                            str(self.staging_dir),
                            compression=self.compression,
                            encryption=self.encryption,
                            encryption_password=self.password,
                        )
                        tmp_encoded_path = encoded_out if encoded_out != tmp_tar_path else None
                        write_src = encoded_out

                shutil.copy2(write_src, dest_bundle_path)
                bundle_size = dest_bundle_path.stat().st_size
                bundle_sha256 = hashlib.sha256(dest_bundle_path.read_bytes()).hexdigest() if bundle_size <= 64 * 1024 * 1024 else compute_file_checksums(dest_bundle_path, algorithm="sha256")["sha256"]

                bmeta = {
                    "bundle_path": bundle_rel,
                    "bundle_abs_path": str(dest_bundle_path),
                    "bundle_size": bundle_size,
                    "bundle_sha256": bundle_sha256,
                    "member_count": len(batch_members),
                    "compression": self.compression,
                    "encryption": self.encryption,
                }
                bundles_meta.append(bmeta)
                all_members.extend(batch_members)
                if on_bundle_written is not None:
                    on_bundle_written(bmeta)
            finally:
                for p in (tmp_tar_path, tmp_encoded_path):
                    if p and os.path.exists(p):
                        try:
                            os.unlink(p)
                        except OSError:
                            pass

        return {
            "members": all_members,
            "bundles": bundles_meta,
            "large_files": large,
        }


def extract_bundle_member(
    bundle_file_path: str | os.PathLike,
    offset: Optional[int],
    length: Optional[int],
    dest_path: str | os.PathLike,
    *,
    member_path: Optional[str] = None,
    compression: str = "none",
    encryption: str = "none",
    password: Optional[str] = None,
    expected_sha256: Optional[str] = None,
    expected_xxhash64: Optional[str] = None,
    checksum_algorithm: Optional[str] = None,
    file_mode: Optional[int] = None,
) -> Dict[str, Any]:
    """Restore a single member from a bundle without unpacking unrelated bundles.

    For plain uncompressed/unencrypted tar bundles with known offset and length,
    performs a direct ``seek(offset) + read(length)`` range read.
    For compressed/encrypted bundles, decodes the single containing bundle into a
    temporary file and extracts only the requested member.
    """
    comp = (compression or "none").lower()
    enc = (encryption or "none").lower()
    dest = Path(dest_path)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_tar: Optional[str] = None

    try:
        if enc in ("none", "") and comp in ("none", "") and offset is not None and length is not None:
            # Fast O(1) direct byte-range read inside the uncompressed POSIX tar bundle.
            fd, tmp_out = tempfile.mkstemp(prefix=".bundle_member_", dir=str(dest.parent))
            try:
                with open(bundle_file_path, "rb") as bfh, os.fdopen(fd, "wb") as out_fh:
                    bfh.seek(int(offset))
                    remaining = int(length)
                    while remaining > 0:
                        chunk = bfh.read(min(_CHUNK_SIZE, remaining))
                        if not chunk:
                            raise EOFError(f"Truncated bundle read at offset {offset} (remaining {remaining} bytes)")
                        out_fh.write(chunk)
                        remaining -= len(chunk)
                _verify_and_finalize(
                    tmp_out,
                    dest,
                    expected_sha256=expected_sha256,
                    expected_xxhash64=expected_xxhash64,
                    checksum_algorithm=checksum_algorithm,
                    file_mode=file_mode,
                )
            except Exception:
                if os.path.exists(tmp_out):
                    os.unlink(tmp_out)
                raise
            return {"mode": "direct_range", "dest_path": str(dest)}

        # Compressed or encrypted bundle: decode only this bundle to temp, then read target member.
        dec_work = tempfile.mkdtemp(prefix=".bundle_dec_")
        try:
            staged_in = os.path.join(dec_work, "bundle.in")
            shutil.copy2(str(bundle_file_path), staged_in)
            decoded_tar = PayloadCodec.decode_file(
                staged_in,
                dec_work,
                compression=comp,
                encryption_password=password if enc in ("software", "aes-256-gcm", "aes256") else None,
                validate_magic=True,
            )
            tmp_tar = decoded_tar
        except Exception:
            shutil.rmtree(dec_work, ignore_errors=True)
            raise
        fd, tmp_out = tempfile.mkstemp(prefix=".bundle_member_", dir=str(dest.parent))
        try:
            if offset is not None and length is not None:
                with open(tmp_tar, "rb") as tfh, os.fdopen(fd, "wb") as out_fh:
                    tfh.seek(int(offset))
                    remaining = int(length)
                    while remaining > 0:
                        chunk = tfh.read(min(_CHUNK_SIZE, remaining))
                        if not chunk:
                            raise EOFError(f"Truncated decoded bundle read at offset {offset}")
                        out_fh.write(chunk)
                        remaining -= len(chunk)
            elif member_path:
                norm_target = _safe_rel_path(member_path)
                with tarfile.open(tmp_tar, mode="r") as tf, os.fdopen(fd, "wb") as out_fh:
                    info = tf.getmember(norm_target)
                    if not info.isfile():
                        raise ValueError(f"Bundle member '{norm_target}' is not a regular file")
                    src_fh = tf.extractfile(info)
                    if src_fh is None:
                        raise ValueError(f"Unable to read bundle member '{norm_target}'")
                    with src_fh:
                        shutil.copyfileobj(src_fh, out_fh, length=_CHUNK_SIZE)
            else:
                os.close(fd)
                raise ValueError("Either offset/length or member_path is required to extract bundle member")

            _verify_and_finalize(
                tmp_out,
                dest,
                expected_sha256=expected_sha256,
                expected_xxhash64=expected_xxhash64,
                checksum_algorithm=checksum_algorithm,
                file_mode=file_mode,
            )
        except Exception:
            if os.path.exists(tmp_out):
                os.unlink(tmp_out)
            raise
        finally:
            shutil.rmtree(dec_work, ignore_errors=True)
        return {"mode": "decoded_extract", "dest_path": str(dest)}
    finally:
        if tmp_tar and os.path.exists(tmp_tar):
            try:
                os.unlink(tmp_tar)
            except OSError:
                pass


def _verify_and_finalize(
    tmp_out: str,
    dest: Path,
    *,
    expected_sha256: Optional[str],
    expected_xxhash64: Optional[str],
    checksum_algorithm: Optional[str],
    file_mode: Optional[int],
) -> None:
    if expected_sha256 or expected_xxhash64:
        ok, detail, _ = verify_file_checksums(
            tmp_out,
            expected_sha256=expected_sha256 or None,
            expected_xxhash64=expected_xxhash64 or None,
            algorithm=checksum_algorithm,
        )
        if not ok:
            raise ValueError(f"Bundle member integrity failure: {detail}")
    os.chmod(tmp_out, _safe_restore_mode(file_mode))
    os.replace(tmp_out, dest)
