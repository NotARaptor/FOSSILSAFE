# Integrations, Hooks, Notifications & Monitoring

Navigation: [Documentation Hub](README.md) · [Configuration](CONFIGURATION.md) · [API Reference](API.md) · [Security](SECURITY.md)

---

## 1. Consistency Hooks (`/etc/fossilsafe/hooks.d/`)

Pre- and post-backup hooks are executable scripts stored directly in `/etc/fossilsafe/hooks.d/` (`backend/services/hook_service.py`) — **not** configured in `/etc/fossilsafe/config.json`.

- **Naming & Security Validation**:
  - Filename must match `^(pre|post)-[A-Za-z0-9._-]+$`
  - Must be a regular executable file (`chmod +x`), **never** a symlink, and resolve strictly inside `/etc/fossilsafe/hooks.d/`.
- **Assignment**: List available hooks via `GET /api/jobs/hooks` and pass `pre_job_hook` / `post_job_hook` when creating a job (`POST /api/jobs`).
- **Execution Environment & Semantics**:
  - Executed directly without a shell (`subprocess.run([str(hook_path)])`) with a **300-second timeout** and `FOSSILSAFE_JOB_ID=<job_id>` exported in the environment.
  - **`pre-*` hook**: Runs after drive lock acquisition and before backup execution; a non-zero exit code or timeout **aborts the job**.
  - **`post-*` hook**: Runs after `_execute_backup()` returns; a non-zero exit code logs a warning without failing the job.

---

## 2. Event Webhooks (`/api/webhooks`)

Configure multiple webhook endpoints in **Settings > Automation** (`GET/POST /api/webhooks`, `PATCH/DELETE /api/webhooks/{id}`, `POST /api/webhooks/test`).

### Emitted Events

Events actively emitted via `WebhookService.trigger_event()`:
- `JOB_COMPLETED`
- `JOB_FAILED`
- `JOB_CANCELLED`
- `TAPE_ALERT`
- `COMPLIANCE_ALARM`
- `WEBHOOK_TEST`

### Payload & HMAC Verification

```json
{
  "event": "JOB_COMPLETED",
  "timestamp": "2026-12-17T10:00:00Z",
  "data": {},
  "source": "FossilSafe"
}
```

- Headers: `Content-Type: application/json`, `User-Agent: FossilSafe-Webhook-Service/1.0`, `X-FossilSafe-Event: true`.
- When `secret` is configured, FossilSafe sends `X-FossilSafe-Signature: sha256=<hex>` computed as HMAC-SHA256 over canonical `json.dumps(payload, sort_keys=True)` UTF-8 bytes.
- URLs pass SSRF validation (`FOSSILSAFE_ALLOW_INTERNAL_WEBHOOKS=1` permits private/loopback targets) with HTTP redirects disabled on event delivery.

---

## 3. SMTP, SNMP & Chat Notifications (`/api/notifications/*`)

Configured in **Settings > Notifications** (`GET/POST /api/notifications/settings`, stored in SQLite `settings.notifications` with SMTP password encrypted via Fernet) and tested with `POST /api/notifications/test`:

- **SMTP (`backend/notifications/smtp_notifier.py`)**: `STARTTLS` (default port `587`) or `SMTP_SSL` (port `465`).
- **SNMP v2c Traps (`backend/notifications/snmp_notifier.py`)**: Sends traps via `pysnmp` (enterprise OID `1.3.6.1.4.1.99999`, default UDP port `162`, default community `public`).
- **Webhook Notifier (`backend/notifications/webhook_notifier.py`)**: Supports Slack, Discord, and generic JSON webhooks with SSRF protection.

---

## 4. Prometheus Metrics (`/api/system/metrics/prometheus`)

Requires `viewer` role (or `X-API-Key`) and returns `text/plain` OpenMetrics output (`backend/services/metrics_service.py`):

- `fossilsafe_info{version="1.0"}`
- `fossilsafe_tapes_total{status="online"|"offline"|"error"}` (maps active DB states `available`/`loaded`/`in_use`/`cleaning` to `online`, `offline`/`empty` to `offline`, and `error` to `error`, excluding placeholder entries)
- `fossilsafe_jobs_total{status="completed"|"failed"|"running"|"pending"}`
- `fossilsafe_data_written_bytes`
- `fossilsafe_ltfs_dumps_count` / `fossilsafe_ltfs_dumps_bytes` (count and bytes of `ltfs_*.dmp` files in temp storage without deleting unresolved dumps)
- `fossilsafe_api_latency_seconds` (monotonic lifetime `_bucket`, `_sum`, `_count`)

> **Metric scope note:** `fossilsafe_jobs_total` currently emits `completed`, `failed`, `running`, and `pending` label counters (`cancelled`/`warning` are included in DB job history endpoints).

---

## 5. Audit & Compliance Exports

- `GET /api/audit/verify`: Checks hashes, signatures, sequence and the signed checkpoint on version 2 histories. See [audit verification limits](SECURITY.md#audit-verification-limits) before relying on a passing result.
- `GET /api/audit/export`: Exports filtered audit records with verification metadata.
- `GET /api/audit/compliance-report`: Returns a signed compliance summary report.

## Autopilot and maintenance

- Read `GET /api/autopilot/status` and `GET /api/autopilot/next-action` to see current state and proposed work. Compare `GET /api/autopilot/actions` with `GET /api/autopilot/alerts`. Acknowledging an alert records receipt. Check the underlying condition separately.
- Review `GET /api/autopilot/settings` before an administrator changes automatic resolution or destructive automation. Leave destructive automation disabled unless the affected media and recovery plan have been reviewed.
- Operators can add windows with `POST /api/maintenance/windows` using `start_time` and `end_time`. Review the windows with GET on the same path. Check `GET /api/maintenance/active`, `GET /api/locks` and running jobs before servicing a drive. A maintenance window alone does not establish that the drive is idle.

## Example Prometheus Alert Rules

```yaml
groups:
  - name: fossilsafe
    rules:
      - alert: FossilSafeTapeAlertWarning
        expr: increase(fossilsafe_tape_alerts_total{severity=~"warning|critical"}[1h]) > 0
        for: 5m
        labels:
          severity: warning
        annotations:
          summary: "FossilSafe recorded tape alerts"
      - alert: FossilSafeFailedJobs
        expr: fossilsafe_jobs_total{status="failed"} > 0
        for: 10m
        labels:
          severity: critical
        annotations:
          summary: "FossilSafe has failed backup or maintenance jobs"
```

### Adaptive Staging Buffer Prometheus Metrics

Exposed alongside existing metrics at `/api/system/metrics/prometheus` and JSON telemetry at `/api/system/streaming/telemetry`:

- `fossilsafe_staging_buffer_fill_ratio` — current staging buffer fill ratio (`0..1`)
- `fossilsafe_staging_feeder_bytes_per_second` — source feeder throughput (bytes/sec)
- `fossilsafe_staging_writer_bytes_per_second` — tape writer throughput (bytes/sec)
- `fossilsafe_drive_underruns_total` — cumulative low-water underrun pauses protecting against shoe-shining
