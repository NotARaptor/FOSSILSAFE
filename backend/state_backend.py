"""Pluggable state and coordination backends for single-node and HA deployments.

Local SQLite is the default with zero external dependencies. Optional PostgreSQL
(``psycopg``) and Redis (``redis``) adapters are imported lazily when explicitly
configured.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Dict, Optional, Protocol


class StateBackend(Protocol):
    name: str

    def health_check(self) -> Dict[str, Any]:
        ...

    def acquire_lock(self, key: str, ttl_seconds: int = 300) -> bool:
        ...

    def release_lock(self, key: str) -> None:
        ...


class SQLiteStateBackend:
    """Default local SQLite + in-process lock state backend."""

    name = "sqlite"

    def __init__(self, db=None):
        self.db = db
        self._lock = threading.Lock()
        self._held: Dict[str, float] = {}

    def health_check(self) -> Dict[str, Any]:
        ok = True
        detail = "ok"
        if self.db is not None:
            try:
                conn = self.db.pool.get_connection()
                try:
                    conn.execute("SELECT 1").fetchone()
                finally:
                    self.db.pool.return_connection(conn)
            except Exception as exc:
                ok = False
                detail = str(exc)
        return {"backend": self.name, "ok": ok, "detail": detail}

    def acquire_lock(self, key: str, ttl_seconds: int = 300) -> bool:
        now = time.monotonic()
        with self._lock:
            exp = self._held.get(key)
            if exp is not None and exp > now:
                return False
            self._held[key] = now + max(1, int(ttl_seconds))
            return True

    def release_lock(self, key: str) -> None:
        with self._lock:
            self._held.pop(key, None)


class PostgresStateBackend:
    """Optional PostgreSQL state backend (requires ``psycopg``)."""

    name = "postgres"

    def __init__(self, dsn: str):
        if not dsn:
            raise ValueError("PostgreSQL DSN is required when FOSSILSAFE_STATE_BACKEND=postgres")
        self.dsn = dsn
        self._psycopg = self._import_psycopg()
        self._lock_conn = None

    @staticmethod
    def _import_psycopg():
        try:
            import psycopg  # type: ignore
            return psycopg
        except ImportError as exc:
            raise RuntimeError(
                "Optional dependency 'psycopg' is not installed for PostgresStateBackend"
            ) from exc

    def health_check(self) -> Dict[str, Any]:
        try:
            with self._psycopg.connect(self.dsn, connect_timeout=5) as conn:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                    cur.fetchone()
            return {"backend": self.name, "ok": True, "detail": "ok"}
        except Exception as exc:
            return {"backend": self.name, "ok": False, "detail": str(exc)}

    def acquire_lock(self, key: str, ttl_seconds: int = 300) -> bool:
        import hashlib
        lock_id = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big", signed=True)
        with self._psycopg.connect(self.dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_try_advisory_lock(%s)", (lock_id,))
                row = cur.fetchone()
                return bool(row and row[0])

    def release_lock(self, key: str) -> None:
        import hashlib
        lock_id = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big", signed=True)
        with self._psycopg.connect(self.dsn, autocommit=True) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT pg_advisory_unlock(%s)", (lock_id,))


class RedisCoordinationBackend:
    """Optional Redis distributed locking and event bridge (requires ``redis``)."""

    name = "redis"

    def __init__(self, url: str):
        if not url:
            raise ValueError("Redis URL is required for RedisCoordinationBackend")
        self.url = url
        self._redis_mod = self._import_redis()
        self._client = self._redis_mod.from_url(url)

    @staticmethod
    def _import_redis():
        try:
            import redis  # type: ignore
            return redis
        except ImportError as exc:
            raise RuntimeError(
                "Optional dependency 'redis' is not installed for RedisCoordinationBackend"
            ) from exc

    def health_check(self) -> Dict[str, Any]:
        try:
            self._client.ping()
            return {"backend": self.name, "ok": True, "detail": "ok"}
        except Exception as exc:
            return {"backend": self.name, "ok": False, "detail": str(exc)}

    def acquire_lock(self, key: str, ttl_seconds: int = 300) -> bool:
        return bool(self._client.set(f"fossilsafe:lock:{key}", "1", nx=True, ex=max(1, int(ttl_seconds))))

    def release_lock(self, key: str) -> None:
        self._client.delete(f"fossilsafe:lock:{key}")


def create_state_backend(
    config: Optional[Dict[str, Any]] = None,
    *,
    db=None,
) -> StateBackend:
    """Instantiate the configured state backend, defaulting cleanly to local SQLite."""
    cfg = config or {}
    backend_name = (
        os.environ.get("FOSSILSAFE_STATE_BACKEND")
        or cfg.get("state_backend")
        or "sqlite"
    ).strip().lower()

    if backend_name in ("", "sqlite"):
        return SQLiteStateBackend(db=db)
    if backend_name in ("postgres", "postgresql"):
        dsn = os.environ.get("FOSSILSAFE_POSTGRES_DSN") or cfg.get("postgres_dsn") or ""
        return PostgresStateBackend(dsn=dsn)
    if backend_name == "redis":
        url = os.environ.get("FOSSILSAFE_REDIS_URL") or cfg.get("redis_url") or ""
        return RedisCoordinationBackend(url=url)
    raise ValueError(f"Unsupported state backend: {backend_name!r}")
