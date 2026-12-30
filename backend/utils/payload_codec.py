"""Shared file compression and encryption helper for backup, verify, and restore paths."""

import gzip
import hashlib
import os
import shutil
import subprocess
import zlib
from typing import Optional, Tuple

from backend.utils.encryption import (
    COMP_ALGO_NAMES,
    EncryptionManager,
    HEADER_v1,
    HEADER_v2,
    HEADER_v3,
    SALT_SIZE,
    is_encrypted_header,
)

SUPPORTED_COMPRESSIONS = ("none", "gzip", "zstd", "lz4")
COMPRESSION_MAGIC = {
    "gzip": b"\x1f\x8b",
    "zstd": b"\x28\xb5\x2f\xfd",
    "lz4": b"\x04\x22\x4d\x18",
}


def sha256_file(path: str, chunk_size: int = 1024 * 1024) -> str:
    """Compute SHA-256 hex digest of a file."""
    hasher = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(chunk_size), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


class _ThrottledReader:
    """File-like wrapper that applies a token-bucket limiter to reads."""

    def __init__(self, handle, throttle):
        self._handle = handle
        self._throttle = throttle

    def read(self, size: int = -1):
        data = self._handle.read(size)
        if data and self._throttle is not None:
            self._throttle.consume(len(data))
        return data

    def __getattr__(self, name):
        return getattr(self._handle, name)


class PayloadCodec:
    """Compress/encrypt and decrypt/decompress payload files inside a caller-owned work directory."""

    @staticmethod
    def compress_file(src_path: str, compression: str, output_path: Optional[str] = None, throttle=None) -> str:
        algo = (compression or "none").lower()
        if algo == "none":
            return src_path
        if algo not in SUPPORTED_COMPRESSIONS:
            raise ValueError(f"Unsupported compression algorithm: {compression}")

        dst = output_path or f"{src_path}.{algo}"
        if algo == "gzip":
            with open(src_path, "rb") as fin, gzip.open(dst, "wb") as fout:
                while True:
                    chunk = fin.read(1024 * 1024)
                    if not chunk:
                        break
                    if throttle is not None:
                        throttle.consume(len(chunk))
                    fout.write(chunk)
        elif algo == "zstd":
            subprocess.run(["zstd", "-f", "-q", src_path, "-o", dst], check=True)
        elif algo == "lz4":
            subprocess.run(["lz4", "-f", "-q", src_path, dst], check=True)
        return dst

    @staticmethod
    def decompress_file(
        src_path: str,
        compression: str,
        output_path: Optional[str] = None,
        validate_magic: bool = True,
    ) -> str:
        algo = (compression or "none").lower()
        if algo == "none":
            return src_path
        if algo not in SUPPORTED_COMPRESSIONS:
            raise ValueError(f"Unsupported compression algorithm: {compression}")

        if validate_magic and algo in COMPRESSION_MAGIC:
            expected_magic = COMPRESSION_MAGIC[algo]
            with open(src_path, "rb") as handle:
                magic = handle.read(len(expected_magic))
            if not magic.startswith(expected_magic):
                raise ValueError(f"Compression header mismatch (expected {algo})")

        dst = output_path or f"{src_path}.decompressed"
        if algo == "gzip":
            with gzip.open(src_path, "rb") as fin, open(dst, "wb") as fout:
                shutil.copyfileobj(fin, fout)
        elif algo == "zstd":
            subprocess.run(["zstd", "-d", "-f", "-q", src_path, "-o", dst], check=True)
        elif algo == "lz4":
            subprocess.run(["lz4", "-d", "-f", "-q", src_path, dst], check=True)
        return dst

    @staticmethod
    def is_encrypted_file(path: str) -> bool:
        with open(path, "rb") as handle:
            header = handle.read(max(len(HEADER_v1), len(HEADER_v2)))
        return is_encrypted_header(header)

    @classmethod
    def encode_file(
        cls,
        src_path: str,
        work_dir: str,
        compression: str = "none",
        encryption: str = "none",
        encryption_password: Optional[str] = None,
        throttle=None,
    ) -> str:
        """Apply optional compression then software AES-GCM encryption, cleaning intermediates."""
        current = src_path
        algo = (compression or "none").lower()
        if algo != "none":
            comp_path = os.path.join(work_dir, f"{os.path.basename(src_path)}.{algo}")
            current = cls.compress_file(current, algo, output_path=comp_path, throttle=throttle)

        if (encryption or "none").lower() == "software":
            if not encryption_password:
                raise ValueError("Encryption password is required for software encryption")
            enc_path = os.path.join(work_dir, f"{os.path.basename(current)}.enc")
            key, salt = EncryptionManager.derive_key(encryption_password)
            mgr = EncryptionManager(key, salt=salt)
            if throttle is not None:
                with open(current, "rb") as fin, open(enc_path, "wb") as fout:
                    mgr.encrypt_stream(_ThrottledReader(fin, throttle), fout)
            else:
                mgr.encrypt_file(current, enc_path)
            if current != src_path and os.path.exists(current):
                os.unlink(current)
            current = enc_path

        return current

    @staticmethod
    def is_v3_encrypted_file(path: str) -> bool:
        with open(path, "rb") as handle:
            return handle.read(len(HEADER_v3)) == HEADER_v3

    @staticmethod
    def read_v3_comp_algo(path: str) -> Optional[str]:
        with open(path, "rb") as handle:
            hdr = handle.read(len(HEADER_v3))
            if hdr != HEADER_v3:
                return None
            handle.seek(SALT_SIZE, os.SEEK_CUR)
            algo_raw = handle.read(1)
            if len(algo_raw) < 1:
                return None
            return COMP_ALGO_NAMES.get(algo_raw[0], "none")

    @classmethod
    def stream_encode(
        cls,
        src_path: str,
        dst_path: str,
        compression: str = "none",
        encryption: str = "none",
        encryption_password: Optional[str] = None,
        throttle=None,
        chunk_size: int = 4 * 1024 * 1024,
    ) -> Tuple[str, str]:
        """Single-pass bounded-memory read -> hash -> compress -> encrypt_v3 -> write.

        Returns ``(plaintext_sha256, stored_sha256)`` without staging full intermediate files.
        """
        algo = (compression or "none").lower()
        if algo not in SUPPORTED_COMPRESSIONS:
            raise ValueError(f"Unsupported compression algorithm: {compression}")
        use_enc = (encryption or "none").lower() == "software"
        if use_enc and not encryption_password:
            raise ValueError("Encryption password is required for software encryption")

        plain_hasher = hashlib.sha256()
        stored_hasher = hashlib.sha256()

        class _HashingWriter:
            def __init__(self, inner):
                self._inner = inner

            def write(self, data: bytes) -> int:
                stored_hasher.update(data)
                return self._inner.write(data)

        class _StreamingCompressReader:
            def __init__(self, fin):
                self._fin = fin
                self._compressor = zlib.compressobj(wbits=31) if algo == "gzip" else None
                self._buf = bytearray()
                self._eof = False

            def read(self, size: int = -1) -> bytes:
                target = chunk_size if size is None or size < 0 else size
                while len(self._buf) < target and not self._eof:
                    raw = self._fin.read(chunk_size)
                    if not raw:
                        self._eof = True
                        if self._compressor is not None:
                            self._buf.extend(self._compressor.flush())
                        break
                    plain_hasher.update(raw)
                    if throttle is not None:
                        throttle.consume(len(raw))
                    if self._compressor is not None:
                        self._buf.extend(self._compressor.compress(raw))
                    else:
                        self._buf.extend(raw)
                out = bytes(self._buf[:target])
                del self._buf[:target]
                return out

        if use_enc and algo in ("none", "gzip"):
            key, salt = EncryptionManager.derive_key(encryption_password)
            mgr = EncryptionManager(key, salt=salt)
            with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
                mgr.encrypt_stream_v3(
                    _StreamingCompressReader(fin),
                    _HashingWriter(fout),
                    salt=salt,
                    comp_algo=algo,
                    chunk_size=chunk_size,
                )
            return plain_hasher.hexdigest(), stored_hasher.hexdigest()

        if not use_enc and algo in ("none", "gzip"):
            reader = _StreamingCompressReader(open(src_path, "rb"))
            try:
                with open(dst_path, "wb") as fout:
                    hw = _HashingWriter(fout)
                    while True:
                        block = reader.read(chunk_size)
                        if not block:
                            break
                        hw.write(block)
            finally:
                reader._fin.close()
            return plain_hasher.hexdigest(), stored_hasher.hexdigest()

        # Fallback for external CLI compressors (zstd/lz4) while still writing v3 encryption
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            comp_path = cls.compress_file(src_path, algo, output_path=os.path.join(tmp, "c"), throttle=throttle)
            plain_sha = sha256_file(src_path)
            if use_enc:
                key, salt = EncryptionManager.derive_key(encryption_password)
                mgr = EncryptionManager(key, salt=salt)
                with open(comp_path, "rb") as fin, open(dst_path, "wb") as fout:
                    mgr.encrypt_stream_v3(fin, _HashingWriter(fout), salt=salt, comp_algo=algo, chunk_size=chunk_size)
                return plain_sha, stored_hasher.hexdigest()
            shutil.copy2(comp_path, dst_path)
            return plain_sha, sha256_file(dst_path)

    @classmethod
    def stream_decode(
        cls,
        src_path: str,
        dst_path: str,
        compression: str = "none",
        encryption_password: Optional[str] = None,
        chunk_size: int = 4 * 1024 * 1024,
    ) -> str:
        """Inverse of stream_encode; supports v3, v2, v1, and unencrypted files. Returns plaintext SHA-256."""
        algo = (compression or "none").lower()
        plain_hasher = hashlib.sha256()

        if cls.is_v3_encrypted_file(src_path):
            if not encryption_password:
                raise ValueError("File is encrypted but no passphrase provided")
            v3_comp_algo = cls.read_v3_comp_algo(src_path)
            if v3_comp_algo and v3_comp_algo != "none":
                if algo == "none":
                    algo = v3_comp_algo
                elif algo != v3_comp_algo:
                    raise ValueError(
                        f"Compression algorithm mismatch: requested {algo}, FSLTO03 header declares {v3_comp_algo}"
                    )
            salt = EncryptionManager.read_salt(src_path)
            key, _ = EncryptionManager.derive_key(encryption_password, salt)
            mgr = EncryptionManager(key)
            decomp = zlib.decompressobj(wbits=31) if algo == "gzip" else None
            if decomp is not None:
                with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
                    class _DecompWriter:
                        def write(self, data: bytes) -> int:
                            out = decomp.decompress(data)
                            if out:
                                plain_hasher.update(out)
                                fout.write(out)
                            return len(data)
                    mgr.decrypt_stream_v3(fin, _DecompWriter())
                    tail = decomp.flush()
                    if tail:
                        plain_hasher.update(tail)
                        fout.write(tail)
                return plain_hasher.hexdigest()
            if algo == "none":
                with open(src_path, "rb") as fin, open(dst_path, "wb") as fout:
                    class _PlainWriter:
                        def write(self, data: bytes) -> int:
                            plain_hasher.update(data)
                            return fout.write(data)
                    mgr.decrypt_stream_v3(fin, _PlainWriter())
                return plain_hasher.hexdigest()

        # Backward-compatible path for v1/v2 or zstd/lz4
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            decoded = cls.decode_file(
                src_path,
                tmp,
                compression=algo,
                encryption_password=encryption_password,
            )
            shutil.copy2(decoded, dst_path)
        return sha256_file(dst_path)

    @classmethod
    def decode_file(
        cls,
        src_path: str,
        work_dir: str,
        compression: str = "none",
        encryption_password: Optional[str] = None,
        validate_magic: bool = True,
    ) -> str:
        """Decrypt (if header indicates encryption) then decompress, cleaning intermediates."""
        current = src_path
        v3_comp_algo: Optional[str] = None
        if cls.is_encrypted_file(current):
            if not encryption_password:
                raise ValueError("File is encrypted but no passphrase provided")
            dec_path = os.path.join(work_dir, f"{os.path.basename(current)}.dec")
            salt = EncryptionManager.read_salt(current)
            key, _ = EncryptionManager.derive_key(encryption_password, salt)
            if cls.is_v3_encrypted_file(current):
                with open(current, "rb") as fin, open(dec_path, "wb") as fout:
                    _, v3_comp_algo = EncryptionManager(key).decrypt_stream_v3(fin, fout)
            else:
                EncryptionManager(key).decrypt_file(current, dec_path)
            current = dec_path

        algo = (compression or "none").lower()
        if v3_comp_algo and v3_comp_algo != "none":
            if algo == "none":
                algo = v3_comp_algo
            elif algo != v3_comp_algo:
                if current != src_path and os.path.exists(current):
                    os.unlink(current)
                raise ValueError(
                    f"Compression algorithm mismatch: requested {algo}, FSLTO03 header declares {v3_comp_algo}"
                )
        if algo != "none":
            out_path = os.path.join(work_dir, f"{os.path.basename(current)}.plain")
            decompressed = cls.decompress_file(
                current, algo, output_path=out_path, validate_magic=validate_magic
            )
            if current != src_path and os.path.exists(current):
                os.unlink(current)
            current = decompressed

        return current
