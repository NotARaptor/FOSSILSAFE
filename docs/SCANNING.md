# Library Scanning

Navigation: [Documentation Hub](README.md) · [Hardware](HARDWARE.md) · [Compatibility](COMPATIBILITY.md) · [Configuration](CONFIGURATION.md) · [API Reference](API.md)

> **Tested hardware limitation**: Verified only on Fujitsu ETERNUS LT40 S2 changer + IBM LTO-6 HH drive. Other libraries/drives are untested; behavior may vary.

FossilSafe supports two scan modes backed by `mtx`:

- **Fast scan** (`mode: "fast"`): runs `mtx status` only.
- **Deep scan** (`mode: "deep"`): runs `mtx inventory`, then `mtx status`.

Deep scans are rate-limited (`tape.deep_scan_interval_seconds`, default `60s`, returning `HTTP 429`) and blocked (`HTTP 409`) when the library controller is busy or active tape jobs are running.

---

## Calibration & Tape Topology

Calibration is typically performed once during onboarding or after hardware replacement (see [Drive Path Calibration](HARDWARE.md#drive-path-calibration-logical-to-physical)).

Scanning data feeds the **Tape Topology** view (`/backup-sets`, `/api/backup-sets/{id}/graph`):
- Fast scans update volume online/offline presence and slot locations.
- Deep scans refresh `VolumeTag` inventory across all slots to verify multi-volume spanning sets.

---

## API Endpoint

```http
POST /api/library/scan
Content-Type: application/json

{
  "mode": "fast"
}
```

(`POST /api/tapes/scan` is an alias for the same handler.)

- Default mode comes from `tape.scan_mode_default` (`"deep"` by default; see [Configuration](CONFIGURATION.md)).
- UI "Scan / Rescan" actions invoke `POST /api/tapes/scan`.

---

## Verifying Hardware Inventory Scans

1. **Scan request log** (`category: "tape"`, message `Library scan requested`): inspect `mode` and `inventory_requested`.
2. **Tape command log** (`category: "tape_cmd"`, message `Tape command executed`): inspect exact `command` array, return code, and `duration`.
3. **Manual host comparison** (using `tape.changer_device`):
   ```bash
   mtx -f /dev/fossilsafe-changer inventory
   mtx -f /dev/fossilsafe-changer status
   ```
