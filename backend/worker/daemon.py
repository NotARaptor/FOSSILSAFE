"""Standalone tape worker daemon decoupled from the Gunicorn API process."""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Dict, Optional

from backend.worker.ipc import WorkerIPC

logger = logging.getLogger(__name__)

CommandHandler = Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]


def get_worker_mode() -> str:
    """Return 'embedded' (default) or 'external' based on FOSSILSAFE_WORKER_MODE."""
    mode = (os.environ.get("FOSSILSAFE_WORKER_MODE") or "embedded").strip().lower()
    if mode not in ("embedded", "external"):
        raise ValueError(f"Invalid FOSSILSAFE_WORKER_MODE: {mode!r} (expected 'embedded' or 'external')")
    return mode


class TapeWorkerDaemon:
    """Polls durable WorkerIPC commands and executes them with graceful drain on shutdown."""

    def __init__(
        self,
        ipc: WorkerIPC,
        *,
        handlers: Optional[Dict[str, CommandHandler]] = None,
        worker_id: Optional[str] = None,
        poll_interval: float = 0.5,
        heartbeat_interval: float = 5.0,
        shutdown_grace_seconds: float = 30.0,
    ):
        self.ipc = ipc
        self.handlers: Dict[str, CommandHandler] = dict(handlers or {})
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"
        self.poll_interval = max(0.05, float(poll_interval))
        self.heartbeat_interval = max(0.5, float(heartbeat_interval))
        self.shutdown_grace_seconds = max(1.0, float(shutdown_grace_seconds))
        self._stop_event = threading.Event()
        self._started_at = datetime.now(timezone.utc).isoformat()
        self._active_lock = threading.Lock()
        self._active_jobs: Dict[int, str] = {}
        self._last_heartbeat = 0.0

    def register_handler(self, command_type: str, handler: CommandHandler) -> None:
        self.handlers[command_type] = handler

    def request_stop(self) -> None:
        """Signal the worker loop to stop claiming new commands and drain safely."""
        self._stop_event.set()

    def _maybe_heartbeat(self, *, force: bool = False) -> None:
        now = time.monotonic()
        if force or (now - self._last_heartbeat) >= self.heartbeat_interval:
            with self._active_lock:
                jobs = sorted(self._active_jobs.keys())
            self.ipc.heartbeat(
                self.worker_id,
                mode=get_worker_mode(),
                active_jobs=jobs,
                started_at=self._started_at,
            )
            self._last_heartbeat = now

    def process_one(self) -> bool:
        """Claim and execute a single pending command. Returns True if one was handled."""
        cmd = self.ipc.claim_next_command(self.worker_id)
        if cmd is None:
            return False
        cmd_id = int(cmd["id"])
        cmd_type = str(cmd["command_type"])
        payload = cmd.get("payload") or {}

        handler = self.handlers.get(cmd_type)
        if handler is None:
            self.ipc.fail_command(cmd_id, f"Unknown worker command type: {cmd_type}")
            return True

        with self._active_lock:
            self._active_jobs[cmd_id] = cmd_type
        self._maybe_heartbeat(force=True)
        try:
            result = handler(payload)
            self.ipc.complete_command(cmd_id, result if isinstance(result, dict) else {"value": result})
        except Exception as exc:
            logger.exception("Worker command %s (%s) failed", cmd_id, cmd_type)
            self.ipc.fail_command(cmd_id, str(exc))
        finally:
            with self._active_lock:
                self._active_jobs.pop(cmd_id, None)
            self._maybe_heartbeat(force=True)
        return True

    def run_forever(self) -> None:
        """Main worker loop; stops claiming on stop_event and lets active work finish."""
        self._maybe_heartbeat(force=True)
        while not self._stop_event.is_set():
            self._maybe_heartbeat()
            handled = self.process_one()
            if not handled:
                self._stop_event.wait(self.poll_interval)


def main() -> int:
    from backend.config_store import get_default_db_path
    from backend.database import Database

    db_path = os.environ.get("FOSSILSAFE_DB_PATH") or get_default_db_path()
    db = Database(db_path=db_path)
    ipc = WorkerIPC(db)
    daemon = TapeWorkerDaemon(ipc)

    def _handle_signal(signum, _frame):
        logger.info("Worker received signal %s; draining gracefully", signum)
        daemon.request_stop()

    signal.signal(signal.SIGTERM, _handle_signal)
    signal.signal(signal.SIGINT, _handle_signal)

    logger.info("Starting FossilSafe tape worker %s (mode=%s)", daemon.worker_id, get_worker_mode())
    daemon.run_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
