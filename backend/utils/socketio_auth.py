"""Shared Socket.IO session authorization registry and scoped emission helper."""

from __future__ import annotations

import os
import threading
from typing import Any, Optional, Set

authorized_socketio_sids: Set[str] = set()
_sid_meta: dict[str, dict[str, Any]] = {}
auth_lock = threading.Lock()


def register_authorized_sid(
    sid: Optional[str],
    *,
    token: Optional[str] = None,
    user_id: Optional[int] = None,
) -> None:
    if sid:
        with auth_lock:
            authorized_socketio_sids.add(sid)
            if token is not None or user_id is not None:
                _sid_meta[sid] = {"token": token, "user_id": user_id}


def discard_authorized_sid(sid: Optional[str]) -> None:
    if sid:
        with auth_lock:
            authorized_socketio_sids.discard(sid)
            _sid_meta.pop(sid, None)


def revoke_socketio_sessions(
    socketio_obj: Any = None,
    *,
    token: Optional[str] = None,
    user_id: Optional[int] = None,
    namespace: str = "/",
) -> int:
    """Revoke and optionally disconnect Socket.IO SIDs matching a session token or user_id."""
    if token is None and user_id is None:
        return 0
    to_revoke: list[str] = []
    with auth_lock:
        for sid, meta in list(_sid_meta.items()):
            if (token is not None and meta.get("token") == token) or (
                user_id is not None and meta.get("user_id") == user_id
            ):
                to_revoke.append(sid)
        for sid in to_revoke:
            authorized_socketio_sids.discard(sid)
            _sid_meta.pop(sid, None)
    if socketio_obj is not None:
        server = getattr(socketio_obj, "server", None)
        for sid in to_revoke:
            try:
                if server is not None and hasattr(server, "disconnect"):
                    server.disconnect(sid, namespace=namespace)
            except Exception:
                pass
    return len(to_revoke)


def is_sid_authorized(sid: Optional[str], auth_required: bool = True) -> bool:
    if not auth_required:
        return True
    if not sid:
        return False
    with auth_lock:
        return sid in authorized_socketio_sids


def clear_authorized_sids() -> None:
    with auth_lock:
        authorized_socketio_sids.clear()
        _sid_meta.clear()


def emit_authorized_socketio_event(
    socketio_obj: Any,
    event: str,
    payload: Any,
    namespace: str = "/",
    auth_required: Optional[bool] = None,
) -> None:
    """Emit a Socket.IO event only to authorized SIDs when server auth is active."""
    if socketio_obj is None:
        return

    is_scoped_server = bool(getattr(socketio_obj, "_fossilsafe_scoped", False))
    if not is_scoped_server:
        # Unit tests frequently inject MagicMock / MockSocketIO doubles.
        if namespace and namespace != "/":
            socketio_obj.emit(event, payload, namespace=namespace)
        else:
            socketio_obj.emit(event, payload)
        return

    if auth_required is None:
        auth_required = _resolve_auth_required()

    if auth_required:
        with auth_lock:
            sids = list(authorized_socketio_sids)
        for sid in sids:
            try:
                socketio_obj.emit(event, payload, to=sid, namespace=namespace)
            except Exception:
                pass
    else:
        socketio_obj.emit(event, payload, namespace=namespace)


def _resolve_auth_required() -> bool:
    try:
        from flask import current_app, has_app_context
        if has_app_context() and bool(current_app.config.get("TESTING")):
            return os.environ.get("FOSSILSAFE_REQUIRE_API_KEY", "true").lower() not in ("0", "false", "no")
    except Exception:
        pass
    try:
        from backend import lto_backend_main as lbm
        return bool(lbm._socketio_auth_required())
    except Exception:
        return True
