"""Payload checksum helpers supporting SHA-256 and optional xxHash64.

SHA-256 (with Ed25519 signatures) remains mandatory for catalog authenticity
and audit hash chains regardless of the selected payload checksum algorithm.
"""

from __future__ import annotations

import hashlib
import os
import struct
from typing import Dict, Optional, Tuple

try:
    import xxhash as _c_xxhash  # type: ignore
except ImportError:
    _c_xxhash = None

SUPPORTED_CHECKSUM_ALGORITHMS = ("sha256", "xxhash64", "sha256+xxhash64")
DEFAULT_CHECKSUM_ALGORITHM = "sha256"

# Official XXH64 prime constants.
_P1 = 0x9E3779B185EBCA87
_P2 = 0xC2B2AE3D27D4EB4F
_P3 = 0x165667B19E3779F9
_P4 = 0x85EBCA77C2B2AE63
_P5 = 0x27D4EB2F165667C5
_MASK64 = 0xFFFFFFFFFFFFFFFF


def _rotl64(val: int, shift: int) -> int:
    return ((val << shift) | (val >> (64 - shift))) & _MASK64


def _xxh64_round(acc: int, lane: int) -> int:
    acc = (acc + lane * _P2) & _MASK64
    acc = _rotl64(acc, 31)
    return (acc * _P1) & _MASK64


def _xxh64_merge_round(acc: int, val: int) -> int:
    val = _xxh64_round(0, val)
    acc ^= val
    return ((acc * _P1) + _P4) & _MASK64


class _PureXXHash64:
    """Spec-exact streaming pure-Python XXH64 fallback."""

    def __init__(self, seed: int = 0):
        self._seed = seed & _MASK64
        self._total_len = 0
        self._v1 = (self._seed + _P1 + _P2) & _MASK64
        self._v2 = (self._seed + _P2) & _MASK64
        self._v3 = self._seed & _MASK64
        self._v4 = (self._seed - _P1) & _MASK64
        self._buf = bytearray()

    def update(self, data: bytes) -> None:
        if not data:
            return
        self._total_len += len(data)
        self._buf.extend(data)
        if len(self._buf) < 32:
            return
        pos = 0
        end = len(self._buf) - 32
        v1, v2, v3, v4 = self._v1, self._v2, self._v3, self._v4
        while pos <= end:
            l1, l2, l3, l4 = struct.unpack_from("<4Q", self._buf, pos)
            v1 = _xxh64_round(v1, l1)
            v2 = _xxh64_round(v2, l2)
            v3 = _xxh64_round(v3, l3)
            v4 = _xxh64_round(v4, l4)
            pos += 32
        self._v1, self._v2, self._v3, self._v4 = v1, v2, v3, v4
        del self._buf[:pos]

    def intdigest(self) -> int:
        if self._total_len >= 32:
            h = (
                _rotl64(self._v1, 1)
                + _rotl64(self._v2, 7)
                + _rotl64(self._v3, 12)
                + _rotl64(self._v4, 18)
            ) & _MASK64
            h = _xxh64_merge_round(h, self._v1)
            h = _xxh64_merge_round(h, self._v2)
            h = _xxh64_merge_round(h, self._v3)
            h = _xxh64_merge_round(h, self._v4)
        else:
            h = (self._seed + _P5) & _MASK64

        h = (h + self._total_len) & _MASK64
        pos = 0
        rem = len(self._buf)
        while pos + 8 <= rem:
            k1 = struct.unpack_from("<Q", self._buf, pos)[0]
            h ^= _xxh64_round(0, k1)
            h = ((_rotl64(h, 27) * _P1) + _P4) & _MASK64
            pos += 8
        while pos + 4 <= rem:
            k1 = struct.unpack_from("<I", self._buf, pos)[0]
            h ^= (k1 * _P1) & _MASK64
            h = ((_rotl64(h, 23) * _P2) + _P3) & _MASK64
            pos += 4
        while pos < rem:
            h ^= (self._buf[pos] * _P5) & _MASK64
            h = (_rotl64(h, 11) * _P1) & _MASK64
            pos += 1

        # Final avalanche.
        h ^= h >> 33
        h = (h * _P2) & _MASK64
        h ^= h >> 29
        h = (h * _P3) & _MASK64
        h ^= h >> 32
        return h

    def hexdigest(self) -> str:
        return f"{self.intdigest():016x}"


def new_xxhash64(seed: int = 0):
    """Return a streaming XXH64 hasher (C extension when installed, pure Python otherwise)."""
    if _c_xxhash is not None:
        return _c_xxhash.xxh64(seed=seed)
    return _PureXXHash64(seed=seed)


def xxhash64_bytes(data: bytes, seed: int = 0) -> str:
    """Return lowercase 16-hex-char XXH64 digest for bytes."""
    h = new_xxhash64(seed=seed)
    h.update(data)
    return h.hexdigest()


def normalize_checksum_algorithm(algorithm: Optional[str]) -> str:
    """Validate and normalize a checksum algorithm string."""
    norm = (algorithm or DEFAULT_CHECKSUM_ALGORITHM).strip().lower()
    if norm not in SUPPORTED_CHECKSUM_ALGORITHMS:
        raise ValueError(
            f"Unsupported checksum algorithm '{algorithm}'. "
            f"Choose from: {', '.join(SUPPORTED_CHECKSUM_ALGORITHMS)}"
        )
    return norm


def compute_stream_checksums(
    stream,
    algorithm: str = DEFAULT_CHECKSUM_ALGORITHM,
    chunk_size: int = 1024 * 1024,
) -> Dict[str, str]:
    """Compute requested payload checksum(s) in a single pass over a binary stream."""
    alg = normalize_checksum_algorithm(algorithm)
    want_sha256 = alg in ("sha256", "sha256+xxhash64")
    want_xxh64 = alg in ("xxhash64", "sha256+xxhash64")
    sha = hashlib.sha256() if want_sha256 else None
    xxh = new_xxhash64() if want_xxh64 else None
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        if sha is not None:
            sha.update(chunk)
        if xxh is not None:
            xxh.update(chunk)
    out: Dict[str, str] = {"algorithm": alg}
    if sha is not None:
        out["sha256"] = sha.hexdigest()
    if xxh is not None:
        out["xxhash64"] = xxh.hexdigest()
    return out


def compute_file_checksums(
    path: str | os.PathLike,
    algorithm: str = DEFAULT_CHECKSUM_ALGORITHM,
    chunk_size: int = 1024 * 1024,
) -> Dict[str, str]:
    """Compute requested payload checksum(s) in a single pass over a file."""
    with open(path, "rb") as fh:
        return compute_stream_checksums(fh, algorithm=algorithm, chunk_size=chunk_size)


def verify_file_checksums(
    path: str | os.PathLike,
    *,
    expected_sha256: Optional[str] = None,
    expected_xxhash64: Optional[str] = None,
    algorithm: Optional[str] = None,
) -> Tuple[bool, str, Dict[str, str]]:
    """Verify a file against recorded SHA-256 and/or xxHash64 digests.

    Returns ``(ok, detail, computed_dict)``. Fails closed if no reference hash
    was recorded.
    """
    if not expected_sha256 and not expected_xxhash64:
        return False, "No reference checksum recorded", {}
    if expected_sha256 and expected_xxhash64:
        alg = "sha256+xxhash64"
    elif expected_xxhash64:
        alg = "xxhash64"
    else:
        alg = "sha256"
    if algorithm:
        try:
            req = normalize_checksum_algorithm(algorithm)
            if req == "sha256+xxhash64" and expected_sha256 and expected_xxhash64:
                alg = req
        except ValueError:
            pass
    computed = compute_file_checksums(path, algorithm=alg)
    if expected_sha256:
        actual = computed.get("sha256", "")
        if actual.lower() != expected_sha256.strip().lower():
            return False, f"SHA-256 mismatch: expected {expected_sha256}, got {actual}", computed
    if expected_xxhash64:
        actual = computed.get("xxhash64", "")
        if actual.lower() != expected_xxhash64.strip().lower():
            return False, f"xxHash64 mismatch: expected {expected_xxhash64}, got {actual}", computed
    return True, f"Verified using {alg}", computed
