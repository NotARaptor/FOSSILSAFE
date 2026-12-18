# FossilSafe Architecture

Navigation: [README](README.md) · [Documentation Hub](docs/README.md) · [Backend Guide](backend/README.md) · [API Reference](docs/API.md)

## System Overview

```
┌─────────────────────────────────────────────────────────────┐
│                      Web Browser                            │
│               (React 19 / TypeScript / Vite)                │
└─────────────────┬───────────────────────────────────────────┘
                  │ HTTPS / WSS (port 443 via Nginx)
┌─────────────────▼───────────────────────────────────────────┐
│                       Nginx                                 │
│        (TLS termination, static UI, reverse proxy)          │
└─────────────────┬───────────────────────────────────────────┘
                  │ Proxy to 127.0.0.1:5000 (Gunicorn wsgi_safe)
┌─────────────────▼───────────────────────────────────────────┐
│                   Flask / Socket.IO                         │
│  ┌─────────────┬─────────────┬─────────────┬──────────────┐│
│  │ Blueprints  │ Services    │ Core        │ Security/Int ││
│  ├─────────────┼─────────────┼─────────────┼──────────────┤│
│  │ 20 modular  │ tape, job,  │ database    │ auth, kms,   ││
│  │ routes/*    │ metrics,    │ backup_eng  │ audit chain, ││
│  │ + main app  │ restore,    │ streaming   │ hooks,       ││
│  │ routes      │ diagnostic, │ log_manager │ webhooks,    ││
│  │             │ verify, etc.│ tape_ctrl   │ smtp, snmp   ││
│  └─────────────┴─────────────┴─────────────┴──────────────┘│
└─────────────────┬───────────────────────────────────────────┘
                  │
┌─────────────────▼───────────────────────────────────────────┐
│                   SQLite Database                           │
│              (/var/lib/fossilsafe/lto_backup.db)            │
└─────────────────────────────────────────────────────────────┘
```

## Frontend Architecture

### Client State & HTTP Layer

- **Provider Tree (`frontend/src/App.tsx`)**: `QueryClientProvider` → inline `ErrorBoundary` → `AuthProvider` → `DemoModeProvider` → `ToastProvider` → `SocketProvider` → `AppContent` (`BrowserRouter` + `AppLayout`).
- **HTTP Transport (`frontend/src/lib/api.ts`)**: All REST requests use native `fetch` via `ApiClient` (with `credentials: 'include'`, `Authorization: Bearer <token>`, automatic `GET /api/csrf-token` lookup for mutating calls, and `fossilsafe:unauthorized` event dispatch on `401`). *(Note: `axios` and `@tanstack/react-query` are present in `package.json` but not used directly by feature pages, which manage local `useState`/`useEffect` state.)*
- **Draft State**: Editable wizard and modal inputs (sources, backup wizard, restore destination) live in local component state.

### Live Updates & Polling

- **Socket.IO (`frontend/src/contexts/SocketProvider.tsx`)**: Connects on `/socket.io/` (`polling` + `websocket`, `reconnectionAttempts: 5`) when authenticated, authenticates with `auth_ping`, and pushes `state_update`, `job_update`, `job_progress`, and `restore_tape_needed` triggers to active pages (`DashboardPage.tsx`, `AppLayout.tsx`, `RestorePage.tsx`, `SelfTestPage.tsx`).
- **Interval Polling**: Feature views poll selectively (`AppLayout.tsx` `/api/healthz` and header stats every `15s`, `JobsPage.tsx` every `5s` for jobs / `15s` for tapes, `EquipmentPage.tsx` every `30s`, `SetupWizard.tsx` tape-init every `2s`).

### Accessibility & Error Boundaries

- **Dialogs & Focus (`frontend/src/components/ui/Modal.tsx`)**: Implements `role="dialog"`, `aria-modal="true"`, focus trap, `Escape` handling, and focus restoration; `:focus-visible` outlines are defined in `frontend/src/index.css`.
- **Notifications (`frontend/src/contexts/ToastContext.tsx`)**: Renders an `aria-live="polite" aria-atomic="true"` region for status announcements.
- **Reduced Motion (`frontend/src/index.css`)**: Honors `prefers-reduced-motion` on `.animate-ticker`, `.animate-spin`, `.animate-pulse`, and `.animate-bounce`.
- **Error Boundaries**: Top-level `ErrorBoundary` in `frontend/src/App.tsx` ("Retry View" / "Return to Dashboard") and tab-level `SettingsTabErrorBoundary` in `frontend/src/pages/SettingsPage.tsx`.

## Backend Architecture

### Key Layers

| Layer | Implementation |
|---|---|
| **WSGI Entrypoint** | `backend/wsgi_safe.py` (`gunicorn.conf.py` running `gthread` worker) |
| **API & Real-Time** | 20 Flask blueprints under `backend/routes/` + `backend/smb_selftest.py` + `backend/lto_backend_main.py` ([route inventory](docs/API_MATRIX.md)); Flask-SocketIO (`threading`) |
| **Services** | 11 service modules under `backend/services/` (`tape_service`, `job_service`, `restore_service`, `verification_service`, `diagnostic_service`, `health_service`, `metrics_service`, `hook_service`, `webhook_service`, `tape_reclaim_service`, `file_service`) |
| **Data & Config** | SQLite via `backend/database.py`; canonical JSON + `config.d/*.json` via `backend/config_store.py` |
| **Storage & Hardware** | `tape_controller.py`, `library_manager.py`, `backup_engine.py`, `streaming_pipeline.py`, `advanced_restore.py`, `catalog_rebuild.py`, `portable_recovery.py`, `external_catalog_backup.py`, `tape/` (`devices.py`, `runner.py`, `vtl.py`) |
| **Security & KMS** | `auth.py`, `rate_limiter.py`, `utils/encryption.py` (AES-256-GCM + Scrypt & Fernet), `catalog_security.py` (Ed25519), `kms_provider.py` (`local` and `vault` via SQLite `settings`) |
| **Observability** | `log_manager.py` (JSON logs + WebSocket + SQLite), `utils/hashing.py` (audit SHA-256 chain + Ed25519), `notifications/` (SMTP, SNMP, webhooks) |

### Technical Hardening

- **Config & Upgrade Lifecycle**: Non-destructive JSON merge, pre-upgrade DB/config/runtime snapshots under `/var/backups/fossilsafe/`, and automatic rollback via `scripts/install.sh`.
- **Fail-Closed Archival Safety**: Automatic source deletion after archive verification is disabled (`False`) for both local and SMB sources until atomic verified deletion guarantees exist against concurrent file replacement; source files are retained with warnings.
- **Log Retention**: Manual/API-triggered log cleanup via `POST /api/logs/cleanup` (no automatic scheduled DB log pruning; OS `journald` rotates `stdout`).
- **Tape Safety**: Per-drive in-memory reservations (`DriveReservationManager`), WORM lock and cleaning-cartridge safeguards, and optional stage-ahead streaming pipeline (disabled by default via `streaming_backup_enabled`).
