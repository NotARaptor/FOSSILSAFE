"""Durable SQLite-backed command queue and heartbeat registry for tape worker processes."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class WorkerIPC:
    """Coordinates command dispatch between the API process and external tape worker(s)."""

    def __init__(self, db):
        self.db = db
        self._ensure_schema()

    def _ensure_schema(self) -> None:
        conn = self.db.pool.get_connection()
        try:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS worker_commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    command_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    result_json TEXT,
                    error TEXT,
                    worker_id TEXT,
                    created_at TEXT NOT NULL,
                    claimed_at TEXT,
                    completed_at TEXT,
                    heartbeat_at TEXT
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS worker_heartbeats (
                    worker_id TEXT PRIMARY KEY,
                    pid INTEGER NOT NULL,
                    mode TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    last_seen_at TEXT NOT NULL,
                    active_jobs_json TEXT NOT NULL DEFAULT '[]'
                )
                """
            )
            conn.commit()
        finally:
            self.db.pool.return_connection(conn)

    def enqueue_command(self, command_type: str, payload: Optional[Dict[str, Any]] = None) -> int:
        if not command_type or not isinstance(command_type, str):
            raise ValueError("command_type is required")
        now = _utc_iso()
        encoded = json.dumps(payload or {})
        conn = self.db.pool.get_connection()
        try:
            cur = conn.execute(
                """
                INSERT INTO worker_commands (command_type, payload_json, status, created_at)
                VALUES (?, ?, 'pending', ?)
                """,
                (command_type, encoded, now),
            )
            conn.commit()
            return int(cur.lastrowid)
        finally:
            self.db.pool.return_connection(conn)

    def claim_next_command(self, worker_id: str) -> Optional[Dict[str, Any]]:
        """Atomically claim the oldest pending command using BEGIN IMMEDIATE."""
        now = _utc_iso()
        conn = self.db.pool.get_connection()
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                """
                SELECT * FROM worker_commands
                WHERE status = 'pending'
                ORDER BY id ASC
                LIMIT 1
                """
            ).fetchone()
            if row is None:
                conn.rollback()
                return None
            cmd_id = int(row["id"])
            cur = conn.execute(
                """
                UPDATE worker_commands
                SET status = 'running', worker_id = ?, claimed_at = ?, heartbeat_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (worker_id, now, now, cmd_id),
            )
            if cur.rowcount != 1:
                conn.rollback()
                return None
            conn.commit()
            out = dict(row)
            out["status"] = "running"
            out["worker_id"] = worker_id
            out["claimed_at"] = now
            out["payload"] = json.loads(out.get("payload_json") or "{}")
            return out
        except Exception:
            try:
                conn.rollback()
            except Exception:
                pass
            raise
        finally:
            self.db.pool.return_connection(conn)

    def complete_command(self, command_id: int, result: Optional[Dict[str, Any]] = None) -> None:
        now = _utc_iso()
        conn = self.db.pool.get_connection()
        try:
            conn.execute(
                """
                UPDATE worker_commands
                SET status = 'completed', result_json = ?, error = NULL, completed_at = ?, heartbeat_at = ?
                WHERE id = ?
                """,
                (json.dumps(result or {}), now, now, int(command_id)),
            )
            conn.commit()
        finally:
            self.db.pool.return_connection(conn)

    def fail_command(self, command_id: int, error: str) -> None:
        now = _utc_iso()
        conn = self.db.pool.get_connection()
        try:
            conn.execute(
                """
                UPDATE worker_commands
                SET status = 'failed', error = ?, completed_at = ?, heartbeat_at = ?
                WHERE id = ?
                """,
                (str(error), now, now, int(command_id)),
            )
            conn.commit()
        finally:
            self.db.pool.return_connection(conn)

    def get_command(self, command_id: int) -> Optional[Dict[str, Any]]:
        conn = self.db.pool.get_connection()
        try:
            row = conn.execute("SELECT * FROM worker_commands WHERE id = ?", (int(command_id),)).fetchone()
            if row is None:
                return None
            out = dict(row)
            out["payload"] = json.loads(out.get("payload_json") or "{}")
            out["result"] = json.loads(out["result_json"]) if out.get("result_json") else None
            return out
        finally:
            self.db.pool.return_connection(conn)

    def heartbeat(
        self,
        worker_id: str,
        *,
        mode: str = "external",
        active_jobs: Optional[List[int]] = None,
        started_at: Optional[str] = None,
    ) -> None:
        now = _utc_iso()
        conn = self.db.pool.get_connection()
        try:
            conn.execute(
                """
                INSERT INTO worker_heartbeats (worker_id, pid, mode, started_at, last_seen_at, active_jobs_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(worker_id) DO UPDATE SET
                    pid = excluded.pid,
                    mode = excluded.mode,
                    last_seen_at = excluded.last_seen_at,
                    active_jobs_json = excluded.active_jobs_json
                """,
                (worker_id, os.getpid(), mode, started_at or now, now, json.dumps(active_jobs or [])),
            )
            conn.commit()
        finally:
            self.db.pool.return_connection(conn)

    def get_active_workers(self, max_age_seconds: int = 30) -> List[Dict[str, Any]]:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=max(1, int(max_age_seconds)))
        conn = self.db.pool.get_connection()
        try:
            rows = conn.execute("SELECT * FROM worker_heartbeats ORDER BY worker_id ASC").fetchall()
        finally:
            self.db.pool.return_connection(conn)

        active: List[Dict[str, Any]] = []
        for row in rows:
            item = dict(row)
            try:
                seen = datetime.fromisoformat(item["last_seen_at"].replace("Z", "+00:00"))
                if seen.tzinfo is None:
                    seen = seen.replace(tzinfo=timezone.utc)
            except Exception:
                continue
            if seen >= cutoff:
                item["active_jobs"] = json.loads(item.get("active_jobs_json") or "[]")
                active.append(item)
        return active
