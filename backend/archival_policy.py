import hmac
from typing import Optional, Tuple

ARCHIVAL_POLICY_NONE = 'none'
ARCHIVAL_POLICY_DELETE_SOURCE = 'delete_source'

_NON_DESTRUCTIVE_ALIASES = {'', 'none', 'standard', 'keep_source'}
_DESTRUCTIVE_ALIASES = {'delete_source', 'delete_source_after_verify'}

SUPPORTED_CHECKSUM_LENGTHS = {
    'md5': 32,
    'sha1': 40,
    'sha256': 64,
    'sha512': 128,
}
_LENGTH_TO_ALGORITHM = {length: alg for alg, length in SUPPORTED_CHECKSUM_LENGTHS.items()}


def parse_recorded_checksum(checksum: Optional[str]) -> Tuple[str, str]:
    """
    Validate and parse a persisted file checksum string into (algorithm, hex_digest).

    Accepts either `alg:hex` or unprefixed hex digests whose length uniquely matches a
    supported algorithm (md5=32, sha1=40, sha256=64, sha512=128). Raises ValueError on
    missing, unsupported, truncated, or non-hex checksums so callers fail closed.
    """
    if not isinstance(checksum, str) or not checksum.strip():
        raise ValueError("Missing recorded checksum")

    raw = checksum.strip()
    if ':' in raw:
        alg_part, digest_part = raw.split(':', 1)
        alg = alg_part.strip().lower()
        digest = digest_part.strip().lower()
        if alg not in SUPPORTED_CHECKSUM_LENGTHS:
            raise ValueError(f"Unsupported checksum algorithm: {alg!r}")
    else:
        digest = raw.lower()
        alg = _LENGTH_TO_ALGORITHM.get(len(digest))
        if not alg:
            raise ValueError(f"Unsupported or ambiguous checksum length: {len(digest)}")

    expected_len = SUPPORTED_CHECKSUM_LENGTHS[alg]
    if len(digest) != expected_len or not all(ch in '0123456789abcdef' for ch in digest):
        raise ValueError(f"Invalid {alg} hex digest")

    return alg, digest


def verify_checksum_digest(actual_hex: Optional[str], expected_hex: str) -> bool:
    """Constant-time comparison of normalized lowercase hex digests."""
    if not isinstance(actual_hex, str) or not isinstance(expected_hex, str):
        return False
    return hmac.compare_digest(actual_hex.strip().lower(), expected_hex.strip().lower())


def normalize_archival_policy(policy: Optional[str]) -> str:
    """
    Normalize archival policy values to canonical constants or raise ValueError.

    Canonical values are:
      - 'none' (preserve source files)
      - 'delete_source' (delete source files strictly after verified archival)
    """
    if policy is None:
        return ARCHIVAL_POLICY_NONE
    norm = str(policy).strip().lower()
    if norm in _NON_DESTRUCTIVE_ALIASES:
        return ARCHIVAL_POLICY_NONE
    if norm in _DESTRUCTIVE_ALIASES:
        return ARCHIVAL_POLICY_DELETE_SOURCE
    raise ValueError(f"Unsupported archival_policy: {policy!r}")


def resolve_job_archival_policy(
    job_type: str,
    requested_policy: Optional[str],
    *,
    verify_enabled: bool = True,
    confirm_archive_delete: Optional[bool] = None,
    require_confirmation: bool = False,
) -> str:
    """
    Resolve and validate the archival policy for a backup or archive operation.

    Raises ValueError for ambiguous policies, destructive policies on non-archive
    jobs, disabled verification on destructive archive jobs, or missing explicit
    confirmation when confirmation is required.
    """
    norm_type = str(job_type or 'backup').strip().lower()
    norm_policy = normalize_archival_policy(requested_policy)

    if norm_type != 'archive':
        if norm_policy == ARCHIVAL_POLICY_DELETE_SOURCE:
            raise ValueError("Destructive archival policy 'delete_source' is only permitted for archive jobs")
        return ARCHIVAL_POLICY_NONE

    if requested_policy is not None and norm_policy == ARCHIVAL_POLICY_NONE:
        return ARCHIVAL_POLICY_NONE

    if norm_policy == ARCHIVAL_POLICY_DELETE_SOURCE:
        if not verify_enabled:
            raise ValueError("Archive source deletion requires verification to be enabled")
        if require_confirmation and confirm_archive_delete is not True:
            raise ValueError("Explicit confirmation (confirm_archive_delete=true) is required for archive source deletion")
        return ARCHIVAL_POLICY_DELETE_SOURCE

    return ARCHIVAL_POLICY_NONE
