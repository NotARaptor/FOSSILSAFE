"""Helper for invoking the root-owned fossilsafe-priv wrapper when installed."""

from __future__ import annotations

import os
from typing import List, Sequence

PRIV_HELPER = "/usr/local/libexec/fossilsafe-priv"


def use_priv_helper() -> bool:
    """Return True when the root-owned privileged wrapper is installed and executable."""
    if os.environ.get("FOSSILSAFE_DISABLE_PRIV_HELPER") == "1":
        return False
    return os.path.isfile(PRIV_HELPER) and os.access(PRIV_HELPER, os.X_OK)


def priv_cmd(subcommand: str, args: Sequence[str], fallback_cmd: Sequence[str]) -> List[str]:
    """Build argv using fossilsafe-priv when available, otherwise return fallback_cmd."""
    if use_priv_helper():
        return ["sudo", "-n", PRIV_HELPER, subcommand, *[str(a) for a in args]]
    return [str(part) for part in fallback_cmd]
