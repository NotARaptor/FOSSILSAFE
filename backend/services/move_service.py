"""Crash-recoverable verified Move state machine.

Automatic source deletion stays hard-disabled by default
(``allow_verified_move = false``). Enabling Move additionally requires
runtime kernel/filesystem capability proof, per-job dual confirmation,
full decrypt+decompress read-back verification, non-overwriting quarantine,
a grace period, and Stage C re-verification under an exclusive write lease.
"""

from __future__ import annotations

import hashlib
import logging
import os
from datetime import datetime, timedelta, timezone
from enum import Enum
from typing import Any, Callable, Dict, List, Optional

from backend.utils import posix_atomic
from backend.utils.posix_atomic import (
    ActiveWriterError,
    FileIdentity,
    LeaseUnavailableError,
    MoveCapabilityReport,
    QUARANTINE_DIR_NAME,
    UnsupportedAtomicPrimitiveError,
)

logger = logging.getLogger(__name__)

ALLOW_VERIFIED_MOVE_SETTING = "allow_verified_move"
REQUIRED_CONFIRM_PHRASE = "DELETE VERIFIED SOURCES"
DEFAULT_GRACE_PERIOD_HOURS = 24
UNSUPPORTED_MOVE_BACKENDS = frozenset({"smb", "cifs", "nfs", "nfs3", "ssh", "rsync", "s3", "b2"})
_LEDGER_UPDATE_COLUMNS = frozenset({
    "quarantine_path",
    "state",
    "st_dev",
    "st_ino",
    "st_size",
    "st_mtime_ns",
    "st_ctime_ns",
    "post_quarantine_ctime_ns",
    "st_nlink",
    "source_sha256",
    "verified_tape_sha256",
    "tape_barcodes",
    "operator",
    "quarantined_at_utc",
    "grace_until_utc",
    "conflict_reason",
    "updated_at_utc",
})


class MoveState(str, Enum):
    DISCOVERED = "DISCOVERED"
    READ_AND_HASH_SOURCE = "READ_AND_HASH_SOURCE"
    WRITTEN_TO_TAPE = "WRITTEN_TO_TAPE"
    VERIFIED_ON_TAPE = "VERIFIED_ON_TAPE"
    PRE_QUARANTINE_IDENTITY_CHECK = "PRE_QUARANTINE_IDENTITY_CHECK"
    QUARANTINED_GRACE_WAIT = "QUARANTINED_GRACE_WAIT"
    PRE_PURGE_RECHECK = "PRE_PURGE_RECHECK"
    PURGED = "PURGED"

    # Fail-closed terminal/review states (never unlink).
    RETAINED_CONFLICT_PRE_QUARANTINE = "RETAINED_CONFLICT_PRE_QUARANTINE"
    RETAINED_CONFLICT_POST_QUARANTINE = "RETAINED_CONFLICT_POST_QUARANTINE"
    ROLLED_BACK = "ROLLED_BACK"
    ROLLBACK_PATH_OCCUPIED = "ROLLBACK_PATH_OCCUPIED"
    MISSING_IN_QUARANTINE = "MISSING_IN_QUARANTINE"


class MovePolicyError(PermissionError):
    """Raised when Move preconditions or feature gates are not satisfied."""


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _sha256_fd(fd: int, chunk_size: int = 1024 * 1024) -> str:
    os.lseek(fd, 0, os.SEEK_SET)
    h = hashlib.sha256()
    while True:
        chunk = os.read(fd, chunk_size)
        if not chunk:
            break
        h.update(chunk)
    return h.hexdigest()


class _DefaultAtomicOps:
    """Thin delegator around backend.utils.posix_atomic for clean test injection."""

    open_root_dir = staticmethod(posix_atomic.open_root_dir)
    open_dir_nofollow = staticmethod(posix_atomic.open_dir_nofollow)
    open_file_nofollow = staticmethod(posix_atomic.open_file_nofollow)
    file_identity_from_fd = staticmethod(posix_atomic.file_identity_from_fd)
    same_identity = staticmethod(posix_atomic.same_identity)
    renameat2_noreplace = staticmethod(posix_atomic.renameat2_noreplace)
    try_acquire_write_lease = staticmethod(posix_atomic.try_acquire_write_lease)
    release_write_lease = staticmethod(posix_atomic.release_write_lease)
    unlink_at = staticmethod(posix_atomic.unlink_at)
    split_safe_relative_path = staticmethod(posix_atomic.split_safe_relative_path)


class MoveService:
    """Coordinates the crash-recoverable verified Move ledger and transitions."""

    def __init__(
        self,
        db,
        *,
        atomic_ops: Any = None,
        audit_callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
        lease_broken_check: Optional[Callable[[int], bool]] = None,
        clock: Callable[[], datetime] = _utc_now,
    ):
        self.db = db
        self.ops = atomic_ops or _DefaultAtomicOps()
        self.audit_callback = audit_callback
        self.lease_broken_check = lease_broken_check
        self._clock = clock
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        conn = self.db.pool.get_connection()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS move_file_ledger (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id INTEGER NOT NULL,
                    attempt_uuid TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    source_root TEXT NOT NULL,
                    quarantine_path TEXT,
                    state TEXT NOT NULL,
                    st_dev INTEGER,
                    st_ino INTEGER,
                    st_size INTEGER,
                    st_mtime_ns INTEGER,
                    st_ctime_ns INTEGER,
                    post_quarantine_ctime_ns INTEGER,
                    st_nlink INTEGER,
                    source_sha256 TEXT,
                    verified_tape_sha256 TEXT,
                    tape_barcodes TEXT,
                    operator TEXT,
                    quarantined_at_utc TEXT,
                    grace_until_utc TEXT,
                    conflict_reason TEXT,
                    updated_at_utc TEXT NOT NULL,
                    UNIQUE(job_id, attempt_uuid, rel_path)
                )
                """
            )
            conn.commit()
        finally:
            self.db.pool.return_connection(conn)

    def _audit(self, event: str, details: Dict[str, Any]) -> None:
        if self.audit_callback:
            try:
                self.audit_callback(event, details)
            except Exception as exc:
                logger.warning("Move audit callback failed for %s: %s", event, exc)

    def is_globally_enabled(self) -> bool:
        """Return True only when the admin kill-switch setting is explicitly enabled."""
        val = self.db.get_setting(ALLOW_VERIFIED_MOVE_SETTING, False)
        if isinstance(val, bool):
            return val
        if isinstance(val, (int, float)):
            return int(val) == 1
        return str(val or "").strip().lower() in ("true", "1", "yes", "enabled")

    def check_job_gate(
        self,
        *,
        source_type: str,
        confirm_move_policy: bool = False,
        confirm_phrase: str = "",
        encryption: str = "none",
        dr_key_backup_confirmed: bool = False,
        capabilities: Optional[MoveCapabilityReport] = None,
    ) -> None:
        """Enforce global kill-switch, backend eligibility, dual confirmation, and key escrow."""
        if not self.is_globally_enabled():
            raise MovePolicyError(
                f"Verified Move is globally disabled ({ALLOW_VERIFIED_MOVE_SETTING}=false)"
            )
        backend = (source_type or "").strip().lower()
        if backend != "local" or backend in UNSUPPORTED_MOVE_BACKENDS:
            raise MovePolicyError(f"Verified Move is unsupported for source backend '{backend}'")
        if not confirm_move_policy or confirm_phrase != REQUIRED_CONFIRM_PHRASE:
            raise MovePolicyError("Verified Move requires explicit policy confirmation and phrase")
        if (encryption or "none").strip().lower() == "software" and not dr_key_backup_confirmed:
            raise MovePolicyError(
                "Software-encrypted Move requires confirmed DR key/catalog backup status"
            )
        if capabilities is None or not capabilities.supported:
            detail = "; ".join(capabilities.reasons) if capabilities else "missing runtime capability evidence"
            raise MovePolicyError(f"Verified Move capability probe failed: {detail}")

    def _quarantine_rel_path(self, job_id: int, attempt_uuid: str, rel_path: str) -> str:
        return f"{QUARANTINE_DIR_NAME}/{int(job_id)}/{attempt_uuid}/{rel_path}"

    def _get_row(self, job_id: int, attempt_uuid: str, rel_path: str) -> Optional[Dict[str, Any]]:
        conn = self.db.pool.get_connection()
        try:
            row = conn.execute(
                """
                SELECT * FROM move_file_ledger
                WHERE job_id = ? AND attempt_uuid = ? AND rel_path = ?
                """,
                (job_id, attempt_uuid, rel_path),
            ).fetchone()
            return dict(row) if row else None
        finally:
            self.db.pool.return_connection(conn)

    def _update_row(self, job_id: int, attempt_uuid: str, rel_path: str, **fields: Any) -> None:
        fields["updated_at_utc"] = _iso_utc(self._clock())
        invalid = set(fields) - _LEDGER_UPDATE_COLUMNS
        if invalid:
            raise ValueError(f"Disallowed move_file_ledger column(s): {sorted(invalid)}")
        cols = ", ".join(f"{k} = ?" for k in fields)
        vals = list(fields.values()) + [job_id, attempt_uuid, rel_path]
        conn = self.db.pool.get_connection()
        try:
            conn.execute(
                f"UPDATE move_file_ledger SET {cols} WHERE job_id = ? AND attempt_uuid = ? AND rel_path = ?",
                vals,
            )
            conn.commit()
        finally:
            self.db.pool.return_connection(conn)

    def _identity_from_row(self, row: Dict[str, Any], *, use_post_quarantine_ctime: bool = False) -> FileIdentity:
        ctime = row["post_quarantine_ctime_ns"] if use_post_quarantine_ctime else row["st_ctime_ns"]
        return FileIdentity(
            st_dev=int(row["st_dev"]),
            st_ino=int(row["st_ino"]),
            st_size=int(row["st_size"]),
            st_mtime_ns=int(row["st_mtime_ns"]),
            st_ctime_ns=int(ctime),
            st_nlink=int(row["st_nlink"]),
        )

    def record_discovered(
        self,
        job_id: int,
        attempt_uuid: str,
        source_root: str,
        rel_path: str,
        *,
        operator: str = "",
    ) -> None:
        self.ops.split_safe_relative_path(rel_path)
        now_s = _iso_utc(self._clock())
        conn = self.db.pool.get_connection()
        try:
            conn.execute(
                """
                INSERT OR IGNORE INTO move_file_ledger
                    (job_id, attempt_uuid, rel_path, source_root, state, operator, updated_at_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (job_id, attempt_uuid, rel_path, source_root, MoveState.DISCOVERED.value, operator, now_s),
            )
            conn.commit()
        finally:
            self.db.pool.return_connection(conn)

    def read_and_hash_source(self, job_id: int, attempt_uuid: str, source_root: str, rel_path: str) -> MoveState:
        """Stage A: open O_NOFOLLOW, reject hardlinks, hash plaintext, and verify fstat stability."""
        self.record_discovered(job_id, attempt_uuid, source_root, rel_path)
        root_fd = self.ops.open_root_dir(source_root)
        try:
            fd, ident_before = self.ops.open_file_nofollow(root_fd, rel_path)
            try:
                if ident_before.st_nlink != 1:
                    self._update_row(
                        job_id, attempt_uuid, rel_path,
                        state=MoveState.RETAINED_CONFLICT_PRE_QUARANTINE.value,
                        conflict_reason=f"hardlink count {ident_before.st_nlink} > 1",
                    )
                    return MoveState.RETAINED_CONFLICT_PRE_QUARANTINE

                digest = _sha256_fd(fd)
                ident_after = self.ops.file_identity_from_fd(fd)
                if not self.ops.same_identity(ident_before, ident_after, include_ctime=True):
                    self._update_row(
                        job_id, attempt_uuid, rel_path,
                        state=MoveState.RETAINED_CONFLICT_PRE_QUARANTINE.value,
                        conflict_reason="source modified during Stage A read",
                    )
                    return MoveState.RETAINED_CONFLICT_PRE_QUARANTINE

                self._update_row(
                    job_id, attempt_uuid, rel_path,
                    state=MoveState.READ_AND_HASH_SOURCE.value,
                    st_dev=ident_after.st_dev,
                    st_ino=ident_after.st_ino,
                    st_size=ident_after.st_size,
                    st_mtime_ns=ident_after.st_mtime_ns,
                    st_ctime_ns=ident_after.st_ctime_ns,
                    st_nlink=ident_after.st_nlink,
                    source_sha256=digest,
                )
                return MoveState.READ_AND_HASH_SOURCE
            finally:
                os.close(fd)
        finally:
            os.close(root_fd)

    def mark_written_to_tape(
        self, job_id: int, attempt_uuid: str, rel_path: str, tape_barcodes: List[str]
    ) -> None:
        self._update_row(
            job_id, attempt_uuid, rel_path,
            state=MoveState.WRITTEN_TO_TAPE.value,
            tape_barcodes=",".join(tape_barcodes),
        )

    def mark_verified_on_tape(
        self,
        job_id: int,
        attempt_uuid: str,
        rel_path: str,
        *,
        verified_plaintext_sha256: str,
        readback_decrypted_and_decompressed: bool,
    ) -> bool:
        """Require full decrypt+decompress plaintext SHA-256 read-back match."""
        row = self._get_row(job_id, attempt_uuid, rel_path)
        if not row or not row.get("source_sha256"):
            return False
        if not readback_decrypted_and_decompressed or verified_plaintext_sha256 != row["source_sha256"]:
            self._update_row(
                job_id, attempt_uuid, rel_path,
                conflict_reason="tape read-back verification failed",
            )
            return False
        self._update_row(
            job_id, attempt_uuid, rel_path,
            state=MoveState.VERIFIED_ON_TAPE.value,
            verified_tape_sha256=verified_plaintext_sha256,
        )
        return True

    def quarantine_file(
        self,
        job_id: int,
        attempt_uuid: str,
        rel_path: str,
        *,
        grace_period_hours: int = DEFAULT_GRACE_PERIOD_HOURS,
        snapshot_verified: bool = False,
    ) -> MoveState:
        """Stage B: verify identity+hash+no-writer, then atomic renameat2(RENAME_NOREPLACE)."""
        row = self._get_row(job_id, attempt_uuid, rel_path)
        if not row:
            raise KeyError(f"Ledger row missing for {rel_path}")
        if row["state"] != MoveState.VERIFIED_ON_TAPE.value:
            raise MovePolicyError(f"Cannot quarantine from state {row['state']}; tape verification required")

        source_root = row["source_root"]
        expected = self._identity_from_row(row)
        expected_sha = row["source_sha256"]
        q_rel = self._quarantine_rel_path(job_id, attempt_uuid, rel_path)

        parent_parts, leaf = self.ops.split_safe_relative_path(rel_path)
        q_parent_parts, q_leaf = self.ops.split_safe_relative_path(q_rel)

        root_fd = self.ops.open_root_dir(source_root)
        try:
            self._update_row(job_id, attempt_uuid, rel_path, state=MoveState.PRE_QUARANTINE_IDENTITY_CHECK.value)
            try:
                fd, current = self.ops.open_file_nofollow(root_fd, rel_path)
            except (OSError, ValueError) as exc:
                return self._retain(
                    job_id, attempt_uuid, rel_path,
                    MoveState.RETAINED_CONFLICT_PRE_QUARANTINE,
                    f"pre-quarantine open failed: {exc}",
                )

            lease_held = False
            try:
                if current.st_nlink != 1 or not self.ops.same_identity(expected, current, include_ctime=True):
                    return self._retain(
                        job_id, attempt_uuid, rel_path,
                        MoveState.RETAINED_CONFLICT_PRE_QUARANTINE,
                        "source identity changed before quarantine",
                    )

                if not snapshot_verified:
                    try:
                        self.ops.try_acquire_write_lease(fd)
                        lease_held = True
                    except (ActiveWriterError, LeaseUnavailableError) as exc:
                        return self._retain(
                            job_id, attempt_uuid, rel_path,
                            MoveState.RETAINED_CONFLICT_PRE_QUARANTINE,
                            f"writer lease check failed: {exc}",
                        )

                actual_sha = _sha256_fd(fd)
                after_hash = self.ops.file_identity_from_fd(fd)
                if actual_sha != expected_sha or not self.ops.same_identity(expected, after_hash, include_ctime=True):
                    return self._retain(
                        job_id, attempt_uuid, rel_path,
                        MoveState.RETAINED_CONFLICT_PRE_QUARANTINE,
                        "source content/identity drifted during pre-quarantine hash",
                    )

                src_dir_fd = self.ops.open_dir_nofollow(root_fd, parent_parts, create=False)
                q_dir_fd = None
                try:
                    q_dir_fd = self.ops.open_dir_nofollow(root_fd, q_parent_parts, create=True, mode=0o700)
                    try:
                        self.ops.renameat2_noreplace(src_dir_fd, leaf, q_dir_fd, q_leaf)
                    except UnsupportedAtomicPrimitiveError as exc:
                        return self._retain(
                            job_id, attempt_uuid, rel_path,
                            MoveState.RETAINED_CONFLICT_PRE_QUARANTINE,
                            f"atomic rename unsupported: {exc}",
                        )
                    except FileExistsError:
                        return self._retain(
                            job_id, attempt_uuid, rel_path,
                            MoveState.RETAINED_CONFLICT_PRE_QUARANTINE,
                            "quarantine target already exists",
                        )
                finally:
                    if q_dir_fd is not None:
                        os.close(q_dir_fd)
                    os.close(src_dir_fd)
            finally:
                if lease_held:
                    self.ops.release_write_lease(fd)
                os.close(fd)

            # Immediately reopen quarantined file and persist post_quarantine_ctime_ns.
            try:
                q_fd, q_ident = self.ops.open_file_nofollow(root_fd, q_rel)
                try:
                    if not self.ops.same_identity(expected, q_ident, include_ctime=False):
                        return self._retain(
                            job_id, attempt_uuid, rel_path,
                            MoveState.RETAINED_CONFLICT_POST_QUARANTINE,
                            "non-ctime identity changed across quarantine rename",
                            quarantine_path=q_rel,
                        )
                    now = self._clock()
                    grace_until = now + timedelta(hours=max(0, int(grace_period_hours)))
                    self._update_row(
                        job_id, attempt_uuid, rel_path,
                        state=MoveState.QUARANTINED_GRACE_WAIT.value,
                        quarantine_path=q_rel,
                        post_quarantine_ctime_ns=q_ident.st_ctime_ns,
                        quarantined_at_utc=_iso_utc(now),
                        grace_until_utc=_iso_utc(grace_until),
                    )
                    self._audit("move.quarantined", {
                        "job_id": job_id,
                        "rel_path": rel_path,
                        "quarantine_path": q_rel,
                        "grace_until_utc": _iso_utc(grace_until),
                    })
                    return MoveState.QUARANTINED_GRACE_WAIT
                finally:
                    os.close(q_fd)
            except Exception as exc:
                return self._retain(
                    job_id, attempt_uuid, rel_path,
                    MoveState.RETAINED_CONFLICT_POST_QUARANTINE,
                    f"post-quarantine verification failed: {exc}",
                    quarantine_path=q_rel,
                )
        finally:
            os.close(root_fd)

    def purge_quarantined_file(
        self,
        job_id: int,
        attempt_uuid: str,
        rel_path: str,
        *,
        snapshot_verified: bool = False,
        operator: str = "admin",
    ) -> MoveState:
        """Stage C: hold F_SETLEASE(F_WRLCK) across identity+SHA-256 verification through unlinkat()."""
        row = self._get_row(job_id, attempt_uuid, rel_path)
        if not row:
            raise KeyError(f"Ledger row missing for {rel_path}")
        if row["state"] not in (MoveState.QUARANTINED_GRACE_WAIT.value, MoveState.PRE_PURGE_RECHECK.value):
            raise MovePolicyError(f"Cannot purge from state {row['state']}")

        grace_until = _parse_iso(row.get("grace_until_utc"))
        if grace_until and self._clock() < grace_until:
            raise MovePolicyError("Grace period has not elapsed yet")

        q_rel = row.get("quarantine_path") or self._quarantine_rel_path(job_id, attempt_uuid, rel_path)
        expected = self._identity_from_row(row, use_post_quarantine_ctime=True)
        expected_sha = row["source_sha256"]

        q_parent_parts, q_leaf = self.ops.split_safe_relative_path(q_rel)
        root_fd = self.ops.open_root_dir(row["source_root"])
        try:
            self._update_row(job_id, attempt_uuid, rel_path, state=MoveState.PRE_PURGE_RECHECK.value)
            try:
                q_fd, current = self.ops.open_file_nofollow(root_fd, q_rel)
            except FileNotFoundError:
                return self._retain(
                    job_id, attempt_uuid, rel_path,
                    MoveState.MISSING_IN_QUARANTINE,
                    "quarantined file missing before purge",
                )
            except (OSError, ValueError) as exc:
                return self._retain(
                    job_id, attempt_uuid, rel_path,
                    MoveState.RETAINED_CONFLICT_POST_QUARANTINE,
                    f"pre-purge open failed: {exc}",
                )

            lease_held = False
            try:
                if not snapshot_verified:
                    try:
                        self.ops.try_acquire_write_lease(q_fd)
                        lease_held = True
                    except (ActiveWriterError, LeaseUnavailableError) as exc:
                        return self._retain(
                            job_id, attempt_uuid, rel_path,
                            MoveState.RETAINED_CONFLICT_POST_QUARANTINE,
                            f"pre-purge write lease rejected: {exc}",
                        )

                if not self.ops.same_identity(expected, current, include_ctime=True):
                    return self._retain(
                        job_id, attempt_uuid, rel_path,
                        MoveState.RETAINED_CONFLICT_POST_QUARANTINE,
                        "quarantined file identity changed during grace period",
                    )

                actual_sha = _sha256_fd(q_fd)
                after = self.ops.file_identity_from_fd(q_fd)
                if actual_sha != expected_sha or not self.ops.same_identity(expected, after, include_ctime=True):
                    return self._retain(
                        job_id, attempt_uuid, rel_path,
                        MoveState.RETAINED_CONFLICT_POST_QUARANTINE,
                        "quarantined file mutated during grace period or pre-purge check",
                    )

                if self.lease_broken_check and self.lease_broken_check(q_fd):
                    return self._retain(
                        job_id, attempt_uuid, rel_path,
                        MoveState.RETAINED_CONFLICT_POST_QUARANTINE,
                        "write lease broken before unlinkat",
                    )

                q_dir_fd = self.ops.open_dir_nofollow(root_fd, q_parent_parts, create=False)
                try:
                    self.ops.unlink_at(q_dir_fd, q_leaf)
                finally:
                    os.close(q_dir_fd)

                self._update_row(job_id, attempt_uuid, rel_path, state=MoveState.PURGED.value)
                self._audit("move.purged", {
                    "job_id": job_id,
                    "rel_path": rel_path,
                    "sha256": expected_sha,
                    "tape_barcodes": row.get("tape_barcodes"),
                    "operator": row.get("operator"),
                })
                return MoveState.PURGED
            finally:
                if lease_held:
                    self.ops.release_write_lease(q_fd)
                os.close(q_fd)
        finally:
            os.close(root_fd)

    def rollback_quarantined_file(self, job_id: int, attempt_uuid: str, rel_path: str) -> MoveState:
        """Restore a quarantined file back to its original path without overwriting any newer file."""
        row = self._get_row(job_id, attempt_uuid, rel_path)
        if not row:
            raise KeyError(f"Ledger row missing for {rel_path}")
        q_rel = row.get("quarantine_path")
        if not q_rel:
            return MoveState.ROLLED_BACK

        orig_parent, orig_leaf = self.ops.split_safe_relative_path(rel_path)
        q_parent, q_leaf = self.ops.split_safe_relative_path(q_rel)

        root_fd = self.ops.open_root_dir(row["source_root"])
        try:
            q_dir_fd = self.ops.open_dir_nofollow(root_fd, q_parent, create=False)
            orig_dir_fd = self.ops.open_dir_nofollow(root_fd, orig_parent, create=True, mode=0o755)
            try:
                try:
                    self.ops.renameat2_noreplace(q_dir_fd, q_leaf, orig_dir_fd, orig_leaf)
                except FileExistsError:
                    return self._retain(
                        job_id, attempt_uuid, rel_path,
                        MoveState.ROLLBACK_PATH_OCCUPIED,
                        "original path occupied by a newer file; both copies preserved",
                    )
                except UnsupportedAtomicPrimitiveError as exc:
                    return self._retain(
                        job_id, attempt_uuid, rel_path,
                        MoveState.ROLLBACK_PATH_OCCUPIED,
                        f"atomic non-clobbering rollback unavailable: {exc}",
                    )
            finally:
                os.close(orig_dir_fd)
                os.close(q_dir_fd)

            self._update_row(job_id, attempt_uuid, rel_path, state=MoveState.ROLLED_BACK.value)
            self._audit("move.rolled_back", {"job_id": job_id, "rel_path": rel_path})
            return MoveState.ROLLED_BACK
        finally:
            os.close(root_fd)

    def reconcile_unfinished(self) -> Dict[str, int]:
        """Deterministic startup crash recovery for unfinished ledger entries."""
        summary = {"promoted_to_grace": 0, "marked_missing": 0, "kept_for_review": 0, "reset_pre_purge": 0}
        conn = self.db.pool.get_connection()
        try:
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT * FROM move_file_ledger
                    WHERE state IN (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        MoveState.DISCOVERED.value,
                        MoveState.READ_AND_HASH_SOURCE.value,
                        MoveState.WRITTEN_TO_TAPE.value,
                        MoveState.VERIFIED_ON_TAPE.value,
                        MoveState.PRE_QUARANTINE_IDENTITY_CHECK.value,
                        MoveState.PRE_PURGE_RECHECK.value,
                    ),
                ).fetchall()
            ]
        finally:
            self.db.pool.return_connection(conn)

        for row in rows:
            st = row["state"]
            job_id = row["job_id"]
            attempt_uuid = row["attempt_uuid"]
            rel_path = row["rel_path"]
            if st in (
                MoveState.DISCOVERED.value,
                MoveState.READ_AND_HASH_SOURCE.value,
                MoveState.WRITTEN_TO_TAPE.value,
            ):
                # Original file was never touched.
                summary["kept_for_review"] += 1
                continue

            q_rel = row.get("quarantine_path") or self._quarantine_rel_path(job_id, attempt_uuid, rel_path)
            if st == MoveState.PRE_PURGE_RECHECK.value:
                try:
                    root_fd = self.ops.open_root_dir(row["source_root"])
                    try:
                        fd, _ = self.ops.open_file_nofollow(root_fd, q_rel)
                        os.close(fd)
                    finally:
                        os.close(root_fd)
                    self._update_row(job_id, attempt_uuid, rel_path, state=MoveState.QUARANTINED_GRACE_WAIT.value)
                    summary["reset_pre_purge"] += 1
                except FileNotFoundError:
                    self._retain(
                        job_id, attempt_uuid, rel_path,
                        MoveState.MISSING_IN_QUARANTINE,
                        "quarantined copy missing after crash during PRE_PURGE_RECHECK",
                    )
                    summary["marked_missing"] += 1
                continue

            # VERIFIED_ON_TAPE / PRE_QUARANTINE_IDENTITY_CHECK: detect post-rename pre-commit crash.
            try:
                root_fd = self.ops.open_root_dir(row["source_root"])
                try:
                    q_fd, q_ident = self.ops.open_file_nofollow(root_fd, q_rel)
                    try:
                        expected = self._identity_from_row(row)
                        if self.ops.same_identity(expected, q_ident, include_ctime=False) and _sha256_fd(q_fd) == row["source_sha256"]:
                            now = self._clock()
                            grace_until = now + timedelta(hours=DEFAULT_GRACE_PERIOD_HOURS)
                            self._update_row(
                                job_id, attempt_uuid, rel_path,
                                state=MoveState.QUARANTINED_GRACE_WAIT.value,
                                quarantine_path=q_rel,
                                post_quarantine_ctime_ns=q_ident.st_ctime_ns,
                                quarantined_at_utc=_iso_utc(now),
                                grace_until_utc=_iso_utc(grace_until),
                            )
                            summary["promoted_to_grace"] += 1
                        else:
                            summary["kept_for_review"] += 1
                    finally:
                        os.close(q_fd)
                finally:
                    os.close(root_fd)
            except FileNotFoundError:
                summary["kept_for_review"] += 1

        return summary

    def _retain(
        self,
        job_id: int,
        attempt_uuid: str,
        rel_path: str,
        state: MoveState,
        reason: str,
        *,
        quarantine_path: Optional[str] = None,
    ) -> MoveState:
        fields: Dict[str, Any] = {"state": state.value, "conflict_reason": reason}
        if quarantine_path is not None:
            fields["quarantine_path"] = quarantine_path
        self._update_row(job_id, attempt_uuid, rel_path, **fields)
        self._audit("move.retained", {
            "job_id": job_id,
            "rel_path": rel_path,
            "state": state.value,
            "reason": reason,
        })
        return state

    def is_purge_paused(self) -> bool:
        val = self.db.get_setting("move_purge_paused", "false")
        return str(val).strip().lower() in ("1", "true", "yes")

    def set_purge_paused(self, paused: bool, operator: str = "admin") -> None:
        self.db.set_setting("move_purge_paused", "true" if paused else "false")
        self._audit("move.purge_paused" if paused else "move.purge_resumed", {
            "operator": operator,
            "purge_paused": bool(paused),
        })

    def probe_capabilities(self, source_path: str, source_type: str = "local") -> Dict[str, Any]:
        st = (source_type or "local").strip().lower()
        if st in UNSUPPORTED_MOVE_BACKENDS:
            return {
                "supported": False,
                "source_type": st,
                "source_path": source_path,
                "reason": f"Backend '{st}' lacks atomic non-overwriting rename and writer-lease primitives",
            }
        try:
            report: MoveCapabilityReport = posix_atomic.probe_local_move_capabilities(source_path)
            return {
                "supported": bool(getattr(report, "eligible", getattr(report, "supported", False))),
                "source_type": st,
                "source_path": source_path,
                "details": report.__dict__ if hasattr(report, "__dict__") else str(report),
            }
        except Exception as exc:
            return {
                "supported": False,
                "source_type": st,
                "source_path": source_path,
                "reason": str(exc),
            }

    def list_quarantine_entries(
        self,
        *,
        job_id: Optional[int] = None,
        state: Optional[str] = None,
        limit: int = 200,
    ) -> List[Dict[str, Any]]:
        conn = self.db.pool.get_connection()
        try:
            clauses = ["1=1"]
            params: List[Any] = []
            if job_id is not None:
                clauses.append("job_id = ?")
                params.append(job_id)
            if state:
                clauses.append("state = ?")
                params.append(state)
            sql = f"SELECT * FROM move_file_ledger WHERE {' AND '.join(clauses)} ORDER BY id DESC LIMIT ?"
            params.append(max(1, min(int(limit), 1000)))
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]
        finally:
            self.db.pool.return_connection(conn)

        now = self._clock()
        for row in rows:
            grace_until = _parse_iso(row.get("grace_until_utc"))
            if grace_until and row.get("state") == MoveState.QUARANTINED_GRACE_WAIT.value:
                row["grace_remaining_seconds"] = max(0, int((grace_until - now).total_seconds()))
            else:
                row["grace_remaining_seconds"] = None
        return rows

    def rollback_entry(self, entry_id: int, *, operator: str = "admin") -> Dict[str, Any]:
        conn = self.db.pool.get_connection()
        try:
            row = conn.execute("SELECT * FROM move_file_ledger WHERE id = ?", (entry_id,)).fetchone()
        finally:
            self.db.pool.return_connection(conn)
        if not row:
            raise LookupError(f"Move ledger entry {entry_id} not found")
        r = dict(row)
        new_state = self.rollback_quarantined_file(r["job_id"], r["attempt_uuid"], r["rel_path"])
        self._audit("move.manual_rollback", {
            "entry_id": entry_id,
            "job_id": r["job_id"],
            "rel_path": r["rel_path"],
            "operator": operator,
            "result_state": new_state.value,
        })
        return {"entry_id": entry_id, "state": new_state.value, "rel_path": r["rel_path"]}

    def abort_job_quarantine(self, job_id: int, *, operator: str = "admin") -> Dict[str, Any]:
        entries = self.list_quarantine_entries(job_id=job_id, state=MoveState.QUARANTINED_GRACE_WAIT.value, limit=1000)
        rolled_back = 0
        occupied = 0
        errors = 0
        for row in entries:
            try:
                st = self.rollback_quarantined_file(row["job_id"], row["attempt_uuid"], row["rel_path"])
                if st == MoveState.ROLLED_BACK:
                    rolled_back += 1
                elif st == MoveState.ROLLBACK_PATH_OCCUPIED:
                    occupied += 1
            except Exception:
                errors += 1
        self._audit("move.job_aborted", {
            "job_id": job_id,
            "operator": operator,
            "rolled_back": rolled_back,
            "occupied": occupied,
            "errors": errors,
        })
        return {"job_id": job_id, "total": len(entries), "rolled_back": rolled_back, "occupied": occupied, "errors": errors}

    def purge_due_entries(self, *, operator: str = "admin") -> Dict[str, Any]:
        if not self.is_globally_enabled():
            raise MovePolicyError("Verified Move is globally disabled (allow_verified_move=false)")
        if self.is_purge_paused():
            return {"paused": True, "purged": 0, "retained": 0, "checked": 0}
        now = self._clock()
        entries = self.list_quarantine_entries(state=MoveState.QUARANTINED_GRACE_WAIT.value, limit=1000)
        purged = 0
        retained = 0
        checked = 0
        for row in entries:
            grace_until = _parse_iso(row.get("grace_until_utc"))
            if not grace_until or now < grace_until:
                continue
            checked += 1
            st = self.purge_quarantined_file(
                row["job_id"],
                row["attempt_uuid"],
                row["rel_path"],
                operator=operator,
            )
            if st == MoveState.PURGED:
                purged += 1
            else:
                retained += 1
        return {"paused": False, "checked": checked, "purged": purged, "retained": retained}

    def reconcile_on_startup(self) -> Dict[str, int]:
        return self.reconcile_unfinished()
