"""Validated glob include/exclude path filtering for backup scans and jobs."""
import fnmatch
import json
import posixpath
from typing import Iterable, List, Optional, Sequence


def validate_glob_patterns(patterns) -> List[str]:
    """Validate a list (or JSON string) of glob patterns, rejecting unsafe entries."""
    if patterns is None or patterns == "":
        return []
    if isinstance(patterns, str):
        stripped = patterns.strip()
        if not stripped:
            return []
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError as exc:
            raise ValueError("Patterns must be a JSON array of strings") from exc
        patterns = parsed
    if not isinstance(patterns, list):
        raise ValueError("Patterns must be a list of glob strings")
    cleaned: List[str] = []
    for item in patterns:
        if not isinstance(item, str):
            raise ValueError("Each pattern must be a non-empty string")
        pat = item.strip().replace("\\", "/")
        if not pat:
            raise ValueError("Glob pattern cannot be empty")
        if "\x00" in pat or "\n" in pat or "\r" in pat:
            raise ValueError("Glob pattern contains disallowed control characters")
        parts = [p for p in pat.split("/") if p]
        if ".." in parts:
            raise ValueError(f"Path traversal ('..') is not allowed in pattern: {pat}")
        if pat.startswith("/"):
            raise ValueError(f"Absolute paths are not allowed in pattern: {pat}")
        cleaned.append(pat)
    return cleaned


def _matches_any(rel_path: str, patterns: Sequence[str]) -> bool:
    norm = rel_path.replace("\\", "/").lstrip("./")
    base = posixpath.basename(norm)
    for pat in patterns:
        if fnmatch.fnmatch(norm, pat):
            return True
        if "/" not in pat and fnmatch.fnmatch(base, pat):
            return True
        if pat.endswith("/**") and norm.startswith(pat[:-2]):
            return True
    return False


def should_include_path(
    rel_path: str,
    include_patterns: Optional[Iterable[str]] = None,
    exclude_patterns: Optional[Iterable[str]] = None,
) -> bool:
    """Return True if rel_path passes include/exclude glob filters (exclude wins)."""
    inc = list(include_patterns) if include_patterns else []
    exc = list(exclude_patterns) if exclude_patterns else []
    if inc and not _matches_any(rel_path, inc):
        return False
    if exc and _matches_any(rel_path, exc):
        return False
    return True
