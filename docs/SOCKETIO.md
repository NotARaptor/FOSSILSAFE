# FossilSafe Socket.IO Real-Time Interface

Navigation: [Documentation Hub](README.md) · [API Reference](API.md) · [API Parity Matrix](API_MATRIX.md) · [Troubleshooting](TROUBLESHOOTING.md)

FossilSafe exposes real-time state, job progress, log streaming, and operator prompt events via Flask-SocketIO (`async_mode='threading'`).

---

## Connection & Transport

- **Endpoint path**: `/socket.io/` (proxied over HTTPS/WSS on port `443` by Nginx, or directly at `http://127.0.0.1:5000/socket.io/` in headless mode).
- **Supported transports**: `polling` and `websocket`.
- **Namespace**: Default namespace `/` only.
- **Rooms**: None. Authenticated state and log streams target individual authorized session IDs (`_authorized_socketio_sids`).
- **CORS**: Controlled by `FOSSILSAFE_CORS_ORIGINS` (comma-separated) or `allowed_origins` in `/etc/fossilsafe/config.json`. When unset, `SocketIO` enforces same-origin validation.

---

## Authentication

Socket.IO connection authentication is enforced in production across all non-testing runs (`FOSSILSAFE_REQUIRE_API_KEY=false` applies only under Flask `TESTING` mode). When enabled, `connect` inspects credentials in the following order:

1. **Socket.IO `auth` payload** (`auth: { token: "..." }`, `api_key`, or `authorization: "Bearer ..."`)
2. **HTTP headers** (`Authorization: Bearer <token>` or `X-API-Key: <api_key>`)
3. **Browser cookie** (`session_token` from `POST /api/auth/login` or SSO callback)

URL query-string credentials are **not** accepted.

- Accepted credentials are either the configured appliance `api_key` or an active, non-expired, 2FA-verified SQLite user session token (`auth_manager.validate_session`).
- On valid `connect`, the server records `request.sid` in `_authorized_socketio_sids` and emits `connected` and `state_update`.
- On invalid or missing credentials, the server disconnects the socket and returns `False`.

---

## Client-to-Server Events (Incoming)

| Event | Auth Required | Payload | Server Behavior / Acknowledgement |
|---|---|---|---|
| `connect` | Yes (production always) | Optional `auth` dict (`token`, `api_key`, `authorization`) | Registers SID; emits `connected` and `state_update` to caller. Disconnects if unauthorized. |
| `disconnect` | No | None | Removes `request.sid` from `_authorized_socketio_sids`. |
| `auth_ping` | Yes | Optional `auth` dict (`token`, `api_key`, `authorization`) | Re-validates or registers SID; returns ack `{"ok": true}` or disconnects and returns `{"ok": false}`. |
| `request_update` | Yes (`_is_authorized_socketio_sid`) | None | Refreshes system state via `update_system_state()` and emits `state_update` to caller. Disconnects if unauthorized. |

---

## Server-to-Client Events (Emitted)

| Event | Source | Emission Scope | Trigger | Payload Schema |
|---|---|---|---|---|
| `connected` | `lto_backend_main.py` | Caller SID | Successful `connect` | `{"message": "Connected to LTO Backup System"}` |
| `state_update` | `lto_backend_main.py` | Authorized SIDs (`_emit_socketio_event`) or caller SID | Initial `connect`, `request_update`, and 5-second background telemetry loop | `system_state` object: `library_online`, `library_state`, `library_error`, `current_jobs`, `tape_inventory`, `recovery_state`, `tape_features`, `library_info`, `stats`, `hardware_available`, `hardware_reason`, `hardware_status` |
| `log_entry` | `backend/log_manager.py` | Authorized SIDs (`_emit_socketio_event`) | Every new structured log entry | `{"id", "seq", "timestamp", "level", "message", "category", "details", "request_id", "hash", "previous_hash"}` |
| `job_update` | `backend/backup_engine.py`, `backend/routes/diagnostics.py` | Authorized SIDs (`emit_authorized_socketio_event`) | Backup job progress/completion and diagnostic run completion | Backup: `{"job_id", "status", "message", "progress": {"total_files", "processed_files", "total_bytes", "processed_bytes", "current_file", "percent", "errors", "eta_seconds", "feeder_rate_bps", "ingest_rate_bps", "buffer_health"}, "timestamp"}`<br>Diagnostics: `{"job_id", "job_type": "diagnostics_run", "type": "diagnostics_run", "status": "completed" \| "error", "overall" \| "error"}` |
| `job_progress` | `backend/tape_duplication.py`, `services/tape_reclaim_service.py`, `services/verification_service.py` | Authorized SIDs (`emit_authorized_socketio_event`) | Progress updates for duplication, reclaim, and verification jobs | `{"job_id", "message", "percent"}` |
| `restore_tape_needed` | `backend/advanced_restore.py` | Authorized SIDs (`emit_authorized_socketio_event`) | Restore requires manual tape insertion (drive-only mode or auto-load failure) | `{"job_id", "tape_barcode", "job_name", "reason"}` |
| `tape_change_required` | `backend/tape_spanning.py` | Authorized SIDs (`emit_authorized_socketio_event`) | Tar multi-volume volume change | `{"job_id", "reason", "current_tape", "tape_number", "bytes_written"}` |
| `tape_change_complete` | `backend/tape_spanning.py` | Authorized SIDs (`emit_authorized_socketio_event`) | Tar multi-volume next tape confirmed | `{"job_id", "new_tape", "tape_number"}` |

> **Operational note:** All server-to-client progress, spanning, restore-prompt, state, and log events target only authenticated Socket.IO session IDs (`_authorized_socketio_sids`) when auth is enabled, and `ProxyFix` wraps `_SocketIOMiddleware` outermost behind Nginx so `/socket.io/` receives forwarded HTTPS/host headers.

---

## Reconnection & Client Lifecycle

The bundled React client (`frontend/src/contexts/SocketProvider.tsx`) implements the following lifecycle:

1. Connects only when an auth `token` is present (`autoConnect: true`, `reconnectionAttempts: 5`, `transports: ['polling', 'websocket']`).
2. Immediately emits `auth_ping` with `{ token }` upon `connect` and checks `{ ok: true }` in the acknowledgement callback.
3. Disconnects and tears down the socket on logout or token rotation.
4. Stops reconnecting after 5 failed attempts; users recover by refreshing the page or re-authenticating.

---

## Client Examples

### JavaScript (`socket.io-client`)

```javascript
import { io } from "socket.io-client";

const socket = io("https://fossilsafe.local", {
  path: "/socket.io/",
  transports: ["polling", "websocket"],
  auth: { token: process.env.FOSSILSAFE_TOKEN },
  reconnectionAttempts: 5,
});

socket.on("connect", () => {
  socket.emit("auth_ping", { token: process.env.FOSSILSAFE_TOKEN }, (ack) => {
    console.log("Authenticated:", ack?.ok);
  });
});

socket.on("state_update", (state) => console.log("Library online:", state.library_online));
socket.on("job_update", (evt) => console.log("Job update:", evt.job_id, evt.status));
socket.on("log_entry", (entry) => console.log(`[${entry.level}] ${entry.message}`));
```

### Python (`python-socketio`)

```python
import os
import socketio

sio = socketio.Client()

@sio.event
def connect():
    ack = sio.call("auth_ping", {"api_key": os.environ["FOSSILSAFE_API_KEY"]})
    print("Connected, auth_ping:", ack)

@sio.on("job_update")
def on_job_update(data):
    print("Job update:", data)

sio.connect(
    os.environ.get("FOSSILSAFE_API_URL", "http://127.0.0.1:5000"),
    socketio_path="/socket.io/",
    auth={"api_key": os.environ["FOSSILSAFE_API_KEY"]},
)
sio.wait()
```
