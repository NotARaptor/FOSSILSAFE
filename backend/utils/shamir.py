"""Pure-Python GF(256) Shamir Secret Sharing for M-of-N key escrow.

Uses the AES irreducible polynomial x^8 + x^4 + x^3 + x + 1 (0x11B).
Every share batch embeds a 4-byte SHA-256 checksum over the secret so wrong
thresholds or corrupted shares fail closed instead of returning silent garbage.
"""
import base64
import hashlib
import secrets
from typing import List, Tuple

_POLY = 0x11B
_CHECKSUM_LEN = 4
_SHARE_PREFIX = "FSS1:"


def _gf_mul(a: int, b: int) -> int:
    res = 0
    while b:
        if b & 1:
            res ^= a
        a <<= 1
        if a & 0x100:
            a ^= _POLY
        b >>= 1
    return res


def _gf_inv(a: int) -> int:
    if a == 0:
        raise ZeroDivisionError("Cannot invert 0 in GF(256)")
    # Fermat's little theorem: a^(254) = a^(-1) in GF(2^8)
    result = 1
    base = a
    exp = 254
    while exp:
        if exp & 1:
            result = _gf_mul(result, base)
        base = _gf_mul(base, base)
        exp >>= 1
    return result


def _eval_poly(coeffs: List[int], x: int) -> int:
    y = 0
    for c in reversed(coeffs):
        y = _gf_mul(y, x) ^ c
    return y


def _lagrange_interpolate_zero(points: List[Tuple[int, int]]) -> int:
    total = 0
    for i, (xi, yi) in enumerate(points):
        num = 1
        den = 1
        for j, (xj, _) in enumerate(points):
            if i == j:
                continue
            num = _gf_mul(num, xj)
            den = _gf_mul(den, xj ^ xi)
        basis = _gf_mul(num, _gf_inv(den))
        total ^= _gf_mul(yi, basis)
    return total


def split_secret(secret: bytes, threshold: int, total_shares: int) -> List[str]:
    """Split secret bytes into `total_shares` encoded shares requiring `threshold` to recover."""
    if not isinstance(secret, (bytes, bytearray)) or not secret:
        raise ValueError("Secret must be non-empty bytes")
    if isinstance(threshold, bool) or isinstance(total_shares, bool):
        raise ValueError("Threshold and total_shares must be integers")
    k = int(threshold)
    n = int(total_shares)
    if k < 2 or k > n or n > 255:
        raise ValueError("Require 2 <= threshold <= total_shares <= 255")

    payload = bytes(secret) + hashlib.sha256(bytes(secret)).digest()[:_CHECKSUM_LEN]
    share_bytes = [bytearray([i]) for i in range(1, n + 1)]
    for b in payload:
        coeffs = [b] + [secrets.randbelow(256) for _ in range(k - 1)]
        for x in range(1, n + 1):
            share_bytes[x - 1].append(_eval_poly(coeffs, x))

    return [_SHARE_PREFIX + base64.b32encode(bytes(sb)).decode("ascii").rstrip("=") for sb in share_bytes]


def _decode_share(share: str) -> Tuple[int, bytes]:
    if not isinstance(share, str) or not share.strip().startswith(_SHARE_PREFIX):
        raise ValueError("Malformed share prefix")
    body = share.strip()[len(_SHARE_PREFIX):]
    pad = "=" * ((8 - (len(body) % 8)) % 8)
    try:
        raw = base64.b32decode(body + pad, casefold=True)
    except Exception as exc:
        raise ValueError("Malformed share encoding") from exc
    if len(raw) < 2 + _CHECKSUM_LEN:
        raise ValueError("Share payload too short")
    x = raw[0]
    if x == 0:
        raise ValueError("Invalid share index 0")
    return x, raw[1:]


def combine_shares(shares: List[str]) -> bytes:
    """Reconstruct secret bytes from M or more valid shares, verifying checksum."""
    if not isinstance(shares, list) or len(shares) < 2:
        raise ValueError("At least 2 shares are required")

    decoded = [_decode_share(s) for s in shares]
    seen_x = set()
    length = len(decoded[0][1])
    for x, data in decoded:
        if x in seen_x:
            raise ValueError(f"Duplicate share index: {x}")
        seen_x.add(x)
        if len(data) != length:
            raise ValueError("Inconsistent share lengths")

    payload = bytearray()
    for idx in range(length):
        pts = [(x, data[idx]) for x, data in decoded]
        payload.append(_lagrange_interpolate_zero(pts))

    secret = bytes(payload[:-_CHECKSUM_LEN])
    checksum = bytes(payload[-_CHECKSUM_LEN:])
    expected = hashlib.sha256(secret).digest()[:_CHECKSUM_LEN]
    if checksum != expected:
        raise ValueError("Share reconstruction failed integrity check (wrong threshold or corrupted share)")
    return secret
