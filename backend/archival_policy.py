from typing import Optional

ARCHIVAL_POLICY_NONE = 'none'
ARCHIVAL_POLICY_DELETE_SOURCE = 'delete_source'

_NON_DESTRUCTIVE_ALIASES = {'', 'none', 'standard', 'keep_source'}
_DESTRUCTIVE_ALIASES = {'delete_source', 'delete_source_after_verify'}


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
