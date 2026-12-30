# End-of-Media (EOM) & Early-Warning Exhaustion Testing

Navigation: [Documentation Hub](README.md) · [Hardware](HARDWARE.md) · [Backup & Archival](BACKUP_AND_ARCHIVAL.md) · [Troubleshooting](TROUBLESHOOTING.md)

---

## Current Verification Status

- **Logical multi-volume spanning**: Implemented and verified offline and on approved two-cartridge hardware tests.
- **Physical end-of-media (EOM) exhaustion**: **Not yet verified on real physical cartridges.** Do not claim physical EOM exhaustion as verified until an approved disposable-media run completes with full read-back checksum comparison.

---

## Runtime Handling (`ENOSPC` & Index-Partition Reserve)

1. `BackupEngine._write_to_tape()` writes new payloads with exclusive creation (`O_EXCL` / `xb`). If `errno.ENOSPC` occurs, it removes only the newly created partial file after verifying identity via `os.samestat()`, never touching prior versions on tape.
2. `BackupEngine._backup_single_file()` enforces `MIN_FREE_SPACE_BUFFER` (1 GiB) before writing and converts `errno.ENOSPC` into `_VolumeFull`, prompting clean rollover to the next approved cartridge while keeping `file_idx` on the unwritten file.
3. `BackupEngine._write_tape_catalog()` uses atomic temp-file replacement (`os.replace()`) and raises `CatalogSpaceExhausted` (preserving `errno.ENOSPC`) if metadata cannot be persisted, leaving existing catalog files untouched.

---

## Offline Simulation Harness

Run the deterministic offline simulation (temporary directories only; zero tape hardware access):

```bash
./test_venv/bin/python devtools/acceptance/eom_harness.py
```

The harness validates:
- `ENOSPC` rollover across multiple simulated volumes
- Partial file cleanup on volume exhaustion
- Index-partition catalog reserve headroom
- Full independent SHA-256 read-back verification across all volumes

Passing `--confirm-physical-eom` refuses execution unless an explicit `--barcode` allowlist is supplied and interactive operator approval is granted for dedicated disposable media.
