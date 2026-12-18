# Offline media acceptance

Run the rehearsal from a development checkout with the Python requirements and
gzip, zstd and lz4 executables installed. It exercises the real engines with
temporary directories in place of hardware. The output path must be new.

```bash
base=$(mktemp -d)
python3 devtools/acceptance/test_controls.py
python3 devtools/acceptance/run.py "$base/first"
python3 devtools/acceptance/run.py "$base/recovery" --resume-recovery "$base/first"
```

A full run checks the empty media, local dry run, pause/resume before transfer,
full and incremental backup, selective and full restores, overwrite protection,
codecs, encryption and wrong passwords, source retention, cancellation during
scanning, LTFS rollover, blank database recovery and synthetic faults. Use
`--case span` to run a single case with its prerequisites. Recovery and negative
cases require the complete writer matrix. A verification restart reads previous
cartridges, manifests, the public key and synthetic test passphrase. It never
resumes an interrupted write.

## Physical run

The service is optional development tooling. Keep it outside the appliance tree.
It uses the installed Python environment and backend with its own SQLite database
and media adapter. This does not test the live web service, production controller
or automatic scheduling. Run the separate service smoke checks before and after
the maintenance window. The adapter only supports a dedicated, one-drive changer
with stable FossilSafe device links. It requires mtx, LTFS, umount and fuser
(psmisc). No formatting, raw tar, hardware encryption, WORM or erase operations
are provided.

1. With the operator, confirm a quiescent library, no competing hosts, no scheduled
   work and two expendable, empty, LTFS-formatted cartridges. Confirm their labels
   and home slots against physical inventory. Record every other occupied slot
   including cleaning media. Check the drive is empty, the devices have no open
   users and the local working filesystem has at least 2 GiB free.
2. After approval, back up and verify the appliance, install the candidate and
   check its manifest and services. Quiesce FossilSafe under an agreed maintenance
   window. The runner refuses to start while the service is active. Keep the
   service offline throughout the run. Only use the approved local systemd unit,
   root-owned scripts and a root-controlled output parent.
3. Put the runner and media module under `/opt/fossilsafe-acceptance`. Install the
   service template separately under `/etc/systemd/system`. Use a unique simple run
   identifier. Place a root-owned 0600 JSON approval under
   `/run/fossilsafe-acceptance/<id>.json` with these fields.

| Field | Value |
|---|---|
| out | Absolute new directory /var/lib/fossilsafe-acceptance/<id> |
| case | all for the template |
| machine_id | Local machine ID |
| `manifest_sha256` | SHA-256 of installed `RELEASE_MANIFEST.json` |
| `runner_sha256` | **Required** SHA-256 of installed `devtools/acceptance/run.py` |
| `media_sha256` | **Required** SHA-256 of installed `devtools/acceptance/media.py` |
| `expected_source_build_sha256` | Required when `--resume-recovery` runs against a prior run built on a different verified candidate |
| `expected_prior_runs` | Optional list of expected prior `run_id` strings on test media (enforces exact prior-run identity equality during `recover()`; default requires zero extra runs) |
| `expected_writer_runs` | Optional map of writer case names (`full`, `incremental`, `gzip`, `zstd`, `lz4`, `encrypted`, `combined`, `archive`, `span`) to verified catalog `run_id`s; required when resuming legacy writer checkpoints that did not persist `writer_run_ids` |
| `allowed_preexisting_files` | Optional barcode-to-metadata list (`{"path": "...", "size": <int>, "sha256": "<64-hex>"}`) permitting known preexisting tape artifacts verified by size and hash (reported under `unverified_artifacts`; default requires empty media) |
| `expires` | Unix time within the next hour, used at launch |
| `slots` | Map of exactly two approved barcodes to integer home slots |
| `inventory` | Map of all occupied slot labels to their integer home slots |
| `resume_source` | Omit for a new run. For recovery only, bind a new permit and `--resume-recovery` to a completed writer run or prior recovered run (supports validated legacy `resume_source` chains without `writer_results`/`linked_writer_run`, preserving `linked_writer_run`, `recovery_chain`, and `writer_results`). |

The template uses `KillMode=mixed` (`KillSignal=SIGTERM`, `TimeoutStopSec=1800`, `FinalKillSignal=SIGKILL`), allowing supervised LTFS flush/unmount without premature termination or leaked orphans and persisting any cleanup failure to `hardware_acceptance_report.json`/`.md`, has no boot target or restart policy, and never reuses an approval or restarts a writer after a fault. A new approved recovery run may begin only
after all writer cases have passed. It needs a new unit invocation with
`--resume-recovery`. Inspect the journal, drive and mount state before deciding
whether to take any further action. The service timeout is eight hours. Allow
up to thirty minutes for a graceful stop. A hardware or mount fault may require
manual intervention. Never force an unload or unmount.

For an approved run, substitute the assigned identifier for RUN in the commands.

```bash
sudo systemctl start fossilsafe-acceptance@RUN
sudo systemctl status fossilsafe-acceptance@RUN
sudo journalctl -fu fossilsafe-acceptance@RUN
sudo cat /var/lib/fossilsafe-acceptance/RUN/hardware_acceptance_report.md
```

To request a stop at a safe boundary, use
`sudo systemctl stop fossilsafe-acceptance@RUN`. Check the journal even if
startup failed before the report was initialized. All outputs are private.
Keep the synthetic key, passphrase and raw database separate from shared
reports. Per-volume verification artifacts (`verify-<barcode>.json`), clean SQLite
foreign-key checks, and isolated payload bit-flip/truncation tests are written
into the run directory. Note that `backend/benchmark_hardware.py` leaves `bench_data.dat`
on tape unless cleaned up and now refuses to overwrite existing files unless `--overwrite`
is passed, verifying LTFS device release before `mtx unload`. Verify cleanup and empty
drive state before restarting appliance services. No daemon or AI client is needed to watch the test.

## Interpreting results

The 6 MiB cap in the development harness exercises production whole-file
rollover without changing stored physical capacities. It cannot certify actual
end-of-medium handling. Full independent reads use standard file access, SHA-256,
standalone decompression and a separate authenticated FSLTO02 reader.
The report records simulated versus physical execution explicitly. Do not infer
robotics, LTFS compatibility or power-loss recovery from a directory rehearsal.
