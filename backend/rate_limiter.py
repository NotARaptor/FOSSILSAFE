"""
Rate limiting for API endpoints with optional SQLite-backed lockout persistence.
"""
from collections import defaultdict
import logging
import threading
import time
from typing import Dict, Optional, Tuple

logger = logging.getLogger(__name__)


class SQLiteLockoutStore:
    """Persists active rate-limit lockouts in SQLite across restarts."""

    def __init__(self, db, namespace: str = "default"):
        self.db = db
        self.namespace = str(namespace)
        self._ensure_table()

    def _ensure_table(self) -> None:
        self.db.execute(
            """
            CREATE TABLE IF NOT EXISTS rate_limit_lockouts (
                namespace TEXT NOT NULL,
                identifier TEXT NOT NULL,
                lockout_until REAL NOT NULL,
                PRIMARY KEY (namespace, identifier)
            )
            """
        )
        self.db.commit()

    def get_lockout(self, identifier: str) -> Optional[float]:
        row = self.db.execute(
            """
            SELECT lockout_until FROM rate_limit_lockouts
            WHERE namespace = ? AND identifier = ?
            """,
            (self.namespace, identifier),
        ).fetchone()
        if not row:
            return None
        return float(row["lockout_until"])

    def set_lockout(self, identifier: str, lockout_until: float) -> None:
        self.db.execute(
            """
            INSERT INTO rate_limit_lockouts (namespace, identifier, lockout_until)
            VALUES (?, ?, ?)
            ON CONFLICT(namespace, identifier) DO UPDATE SET lockout_until = excluded.lockout_until
            """,
            (self.namespace, identifier, float(lockout_until)),
        )
        self.db.commit()

    def delete_lockout(self, identifier: str) -> None:
        self.db.execute(
            "DELETE FROM rate_limit_lockouts WHERE namespace = ? AND identifier = ?",
            (self.namespace, identifier),
        )
        self.db.commit()

    def prune_expired(self, now: Optional[float] = None) -> None:
        cutoff = time.time() if now is None else float(now)
        self.db.execute(
            "DELETE FROM rate_limit_lockouts WHERE namespace = ? AND lockout_until <= ?",
            (self.namespace, cutoff),
        )
        self.db.commit()


class RateLimiter:
    """
    Sliding-window rate limiter with lockout enforcement and optional persistence.
    """

    def __init__(
        self,
        max_attempts: int = 5,
        window_seconds: int = 300,
        lockout_duration: int = 900,
        store: Optional[SQLiteLockoutStore] = None,
    ):
        self.attempts: Dict[str, list] = defaultdict(list)
        self.lockouts: Dict[str, float] = {}
        self.lock = threading.Lock()
        self.store = store

        # Configuration
        self.max_attempts = max_attempts
        self.window_seconds = window_seconds
        self.lockout_duration = lockout_duration

    def set_store(self, store: Optional[SQLiteLockoutStore]) -> None:
        """Attach or replace the persistent lockout store."""
        with self.lock:
            self.store = store

    def check_rate_limit(self, identifier: str, max_attempts: int = None) -> Tuple[bool, str]:
        """
        Check if identifier is rate limited.

        Args:
            identifier: IP address or user identifier
            max_attempts: Optional override for max attempts in window

        Returns:
            Tuple of (is_allowed, message)
        """
        limit = max_attempts if max_attempts is not None else self.max_attempts
        with self.lock:
            now = time.time()

            # Load persisted lockout if not already cached in memory
            if identifier not in self.lockouts and self.store is not None:
                try:
                    persisted = self.store.get_lockout(identifier)
                    if persisted is not None:
                        if persisted > now:
                            self.lockouts[identifier] = persisted
                        else:
                            self.store.delete_lockout(identifier)
                except Exception as exc:
                    logger.warning("Failed to load persisted lockout for %s: %s", identifier, exc)

            # Check if currently locked out
            if identifier in self.lockouts:
                lockout_end = self.lockouts[identifier]
                if now < lockout_end:
                    remaining = max(1, int(lockout_end - now))
                    return False, f"Too many failed attempts. Try again in {remaining} seconds."
                # Lockout expired
                del self.lockouts[identifier]
                self.attempts[identifier] = []
                if self.store is not None:
                    try:
                        self.store.delete_lockout(identifier)
                    except Exception as exc:
                        logger.warning("Failed to clear expired lockout for %s: %s", identifier, exc)

            # Clean old attempts
            cutoff = now - self.window_seconds
            self.attempts[identifier] = [ts for ts in self.attempts[identifier] if ts > cutoff]

            # Check attempt count and trigger lockout
            if len(self.attempts[identifier]) >= limit:
                lockout_end = now + self.lockout_duration
                self.lockouts[identifier] = lockout_end
                if self.store is not None:
                    try:
                        self.store.set_lockout(identifier, lockout_end)
                        self.store.prune_expired(now)
                    except Exception as exc:
                        logger.warning("Failed to persist lockout for %s: %s", identifier, exc)
                minutes = max(1, self.lockout_duration // 60)
                return False, f"Too many failed attempts. Locked out for {minutes} minutes."

            return True, ""

    def record_attempt(self, identifier: str):
        """Record a failed attempt."""
        with self.lock:
            self.attempts[identifier].append(time.time())

    def clear_attempts(self, identifier: str):
        """Clear attempts and lockout after successful authentication."""
        with self.lock:
            self.attempts.pop(identifier, None)
            self.lockouts.pop(identifier, None)
            if self.store is not None:
                try:
                    self.store.delete_lockout(identifier)
                except Exception as exc:
                    logger.warning("Failed to delete persisted lockout for %s: %s", identifier, exc)

    def get_remaining_attempts(self, identifier: str) -> int:
        """Get number of remaining attempts before lockout."""
        with self.lock:
            now = time.time()
            cutoff = now - self.window_seconds
            recent_attempts = [
                timestamp for timestamp in self.attempts.get(identifier, [])
                if timestamp > cutoff
            ]
            return max(0, self.max_attempts - len(recent_attempts))
