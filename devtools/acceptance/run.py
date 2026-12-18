#!/usr/bin/env python3
"""Offline acceptance runner. Default mode uses directory fixtures and no devices."""
import argparse
import copy
import datetime as dt
import fcntl
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import random
import re
import secrets
import shutil
import signal
import struct
import subprocess
import sys
import time

from media import Media, Physical, require

MIB = 1024**2
CASES = ['preflight', 'full', 'incremental', 'gzip', 'zstd', 'lz4',
         'encrypted', 'combined', 'archive', 'span', 'recovery', 'cancel', 'negative']
STOP = False


def stop(*_):
    global STOP
    STOP = True


def now():
    return dt.datetime.now(dt.timezone.utc).isoformat()


def save(path, data):
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tmp.replace(path)


def index(root):
    return {f.relative_to(root).as_posix(): [f.stat().st_size, hashlib.sha256(f.read_bytes()).hexdigest()]
            for f in sorted(root.rglob('*')) if f.is_file()}


def generate(root):
    root.mkdir()
    for name, content in [('zeros.bin', bytes(5*MIB)), ('entropy.bin', random.Random(37).randbytes(5*MIB)),
                          ('empty', b''), ('nested/ß file.txt', '🦖'.encode()), ('nested/old.txt', b'old'),
                          ('removed', b'old'), ('nested/unchanged', b'same')]:
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(content)


def independent_decode(path, cat, password):
    """Independent FSLTO02 reader, including final-chunk authentication."""
    data = path.read_bytes()
    if cat['encryption']['enabled']:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        require(data.startswith(b'FSLTO02\0') and cat['encryption']['format'] == 'FSLTO02',
                'Unrecognized software encryption')
        cipher = AESGCM(hashlib.scrypt(password.encode(), salt=data[8:24], n=16384, r=8, p=1, dklen=32))
        pos, blocks = 24, []
        while pos < len(data):
            size = int.from_bytes(data[pos:pos+4], 'big')
            end = pos+16+size
            require(16 <= size <= MIB+16 and end <= len(data), 'Invalid frame')
            aad = struct.pack('>BQI', 2, len(blocks), int(end == len(data)))
            blocks.append(cipher.decrypt(data[pos+4:pos+16], data[pos+16:end], aad))
            pos = end
        require(blocks, 'No authenticated payload')
        data = b''.join(blocks)
    codec = cat['compression']
    if codec == 'gzip':
        return gzip.decompress(data)
    if codec in ('zstd', 'lz4'):
        return subprocess.run([codec, '-dc'], input=data, capture_output=True, timeout=60, check=True).stdout
    require(codec == 'none', 'Unknown compression format')
    return data


class Run:
    def __init__(self, base, slots, physical, cases, digest, inventory=None, allowed_preexisting=None, expected_source_build=None, expected_prior_runs=None, expected_writer_runs=None):
        self.base, self.cases, self.physical = base, cases, physical
        self.labels = list(slots)
        self.allowed_preexisting = allowed_preexisting or {}
        self.expected_source_build = expected_source_build
        self.expected_prior_runs = list(expected_prior_runs or [])
        require(len(self.expected_prior_runs) == len(set(self.expected_prior_runs)),
                'Duplicate expected_prior_runs entry')
        self.authorized_writer_runs = None
        if expected_writer_runs is not None:
            require(isinstance(expected_writer_runs, dict), 'Invalid expected_writer_runs mapping')
            vals = list(expected_writer_runs.values())
            require(
                all(isinstance(k, str) and k and isinstance(v, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{1,64}', v))
                    for k, v in expected_writer_runs.items()),
                'Invalid expected_writer_runs entry',
            )
            require(len(vals) == len(set(vals)), 'Duplicate run_id in expected_writer_runs')
            require(not (set(vals) & set(self.expected_prior_runs)),
                    'expected_writer_runs must be disjoint from expected_prior_runs')
            self.authorized_writer_runs = dict(expected_writer_runs)
        self.writer_run_ids = {}
        self.started = time.monotonic()
        self.report = dict(mode='physical' if physical else 'directory rehearsal', started=now(),
                           build=digest, slots=slots, tests={case: 'UNVERIFIED' for case in CASES},
                           jobs=[], restores=[], events=[], comparisons=[], timings={}, limitations=[
                               'Physical end of medium, raw tar, hardware encryption and destructive tests excluded.',
                               'Backend-only harness. UI, real-time clients and system-service behavior need separate checks.'])
        self.key = secrets.token_urlsafe(32)
        (base / 'test.pass').write_text(self.key)
        self.state = base / 'writer'
        self.configure(self.state)
        self.case = 'preflight'
        self.report['run_id'] = base.name
        self.report['python'] = sys.version.split()[0]
        self.report['free_bytes'] = shutil.disk_usage(base).free
        self.report['inventory'] = inventory or slots
        (base / 'mounts').mkdir()
        self.media = (Physical(base / 'mounts', slots, self.event, inventory) if physical else
                      Media(base / 'mounts', slots, self.event))
        from backend.database import Database
        self.db = Database(str(self.state / 'writer.db'))
        for label, slot in slots.items():
            self.db.add_tape(label, slot)
        self.snapshots = {}
        self.report['tests']['physical_end_of_medium'] = 'UNVERIFIED'
        self.report['tests']['experimental_tar'] = 'BLOCKED'
        self.report['tests']['live_UI_and_events'] = 'UNVERIFIED'
        self.report['tests']['interrupted_physical_write'] = 'UNVERIFIED'

    def configure(self, state):
        state.mkdir()
        os.environ.update(FOSSILSAFE_DATA_DIR=str(state), FOSSILSAFE_CONFIG_PATH=str(state / 'config.json'),
                          FOSSILSAFE_STATE_PATH=str(state / 'state.json'))

    def event(self, operation, details):
        row = dict(time=now(), case=self.case, operation=operation, details=details)
        self.report['events'].append(row)
        with (self.base / 'events.jsonl').open('a') as f:
            print(json.dumps(row), file=f)
        print(now(), self.case, operation, flush=True)

    def checkpoint(self):
        r = self.report
        r['elapsed_s'] = round(time.monotonic() - self.started, 2)
        r['progress_pct'] = int(100 * sum(r['tests'][c] == 'PASS' for c in self.cases) / len(self.cases))
        r['current'] = self.case
        save(self.base / 'hardware_acceptance_report.json', r)
        lines = ['# FossilSafe hardware acceptance', '', f"Mode — {r['mode']}", f"Build — {r['build']}",
                 f"Run — {self.base.name}", f"Elapsed — {r['elapsed_s']} s", '', '| Test | Result | Seconds |',
                 '|---|---|---|']
        lines += [f"| {name} | {status} | {r['timings'].get(name, '')} |" for name, status in r['tests'].items()]
        if r.get('linked_writer_run'):
            lines += ['', f"Linked writer run — {r['linked_writer_run']}",
                      f"Writer results — {r.get('writer_results', {})}"]
        lines += ['', f"Approved mapping — {r['slots']}", '',
                  '| Backup | Job | State | Files | MiB/s | Cartridges |', '|---|---|---|---|---|---|']
        for j in r['jobs']:
            lines.append(f"| {j['case']} | {j['id']} | {j['status']} | {j['files']} | "
                         f"{j['MiB_s']} | {', '.join(j['cartridges'])} |")
        lines += ['', '| Restore | ID | Outcome |', '|---|---|---|']
        for row in r['restores']:
            result = 'Restored' if row['success'] else 'Rejected'
            if row['rejection_expected']:
                result += ' (rejection expected)'
            lines.append(f"| {row['name']} | {row['id']} | {result} |")
        lines += ['', f"Comparisons — {len(r['comparisons'])}",
                  f"Load events — {sum(e['operation'] == 'load' for e in r['events'])}",
                  *(
                      [f"Shutdown cleanup — {r['shutdown_cleanup']}"]
                      if r.get('shutdown_cleanup')
                      else []
                  ),
                  *(
                      [f"Cleanup error — {r['cleanup_error']}"]
                      if r.get('cleanup_error')
                      else []
                  ),
                  '', '## Remaining limitations', '', *r['limitations'], r.get('error', ''),
                  'See the adjacent JSON evidence and events.jsonl for details.']
        (self.base / 'hardware_acceptance_report.md').write_text('\n'.join(lines)+'\n')

    def check_empty(self):
        self.media.idle()
        require(all(shutil.which(c) for c in ('lz4','gzip','zstd')), 'Missing compression utility')
        for label in self.labels:
            require(not STOP, 'Stopped before loading')
            _, path = self.media.load_and_mount_tape(label)
            try:
                root = Path(path)
                entries = {p.name: p for p in root.iterdir()}
                allowed_specs = {
                    spec['path']: spec
                    for spec in (self.allowed_preexisting.get(label) or [])
                }
                unexpected = sorted(name for name in entries if name not in allowed_specs)
                require(not unexpected,
                        'Use empty preformatted test media only' if not allowed_specs
                        else f'Unexpected preexisting files on {label}: {unexpected}')
                missing = sorted(name for name in allowed_specs if name not in entries)
                require(not missing, f'Missing expected preexisting artifact on {label}: {missing}')
                if entries:
                    verified_entries = []
                    for name in sorted(entries):
                        target = entries[name]
                        spec = allowed_specs[name]
                        require(target.is_file() and not target.is_symlink(),
                                f'Preexisting artifact {name} on {label} must be a regular file')
                        actual_size = target.stat().st_size
                        require(actual_size == spec['size'],
                                f'Preexisting artifact size mismatch for {label}:{name}: expected {spec["size"]}, got {actual_size}')
                        hasher = hashlib.sha256()
                        with target.open('rb') as handle:
                            while True:
                                chunk = handle.read(MIB)
                                if not chunk:
                                    break
                                hasher.update(chunk)
                        actual_sha256 = hasher.hexdigest()
                        if spec.get('sha256'):
                            require(actual_sha256 == spec['sha256'],
                                    f'Preexisting artifact sha256 mismatch for {label}:{name}')
                        meta = {
                            'path': name,
                            'size': actual_size,
                            'sha256': actual_sha256,
                            'hash_policy': spec.get('hash_policy') or 'sha256',
                            'status': 'unverified',
                        }
                        verified_entries.append(meta)
                        self.report.setdefault('unverified_artifacts', []).append({'volume': label, **meta})
                    self.report.setdefault('preexisting_files', {})[label] = verified_entries
                    self.event('preexisting-allowed', dict(volume=label, files=verified_entries, status='unverified'))
                require(shutil.disk_usage(path).free > 4*1024**3, 'Insufficient tape space')
            finally:
                self.media.unmount_tape(label)
        self.media.idle()

    def backup(self, src, compression='none', encrypted=False):
        from backend.backup_engine import BackupEngine
        test, labels = self.case, self.labels
        expected = index(src)
        save(self.base / (test + '.manifest.json'), expected)
        span = test == 'span'
        archive = test == 'archive'
        engine = BackupEngine(self.db, self.media)
        if span:
            # This override lives in devtools only. Retain the measured physical capacity.
            usable = engine._usable_bytes
            engine._usable_bytes = lambda cap, used: min(6*MIB, usable(cap, used))
        require(not engine.supports_atomic_local_verified_delete, 'Source deletion interlock missing')
        jid = self.db.create_job('accept-'+test, source_path=str(src), tapes=labels if span else labels[:1],
                                 job_type='archive' if archive else 'backup', verify=True,
                                 backup_mode='incremental' if test == 'incremental' else 'full',
                                 compression=compression, encryption='software' if encrypted else 'none',
                                 archival_policy='delete_source' if archive else 'none')
        if test == 'cancel':
            original = engine._scan_source_with_hashes

            def cancel_scan(*args, **kwargs):
                engine.cancel_job(jid)
                return original(*args, **kwargs)
            engine._scan_source_with_hashes = cancel_scan
        if test == 'full':
            from backend.services.job_service import JobService
            from backend.smb_client import SMBClient
            service = JobService(self.db, engine, None, None, self.media, None, SMBClient())
            ok, _ = service.dry_run({'source_type': 'local', 'source_path': str(src), 'scan_mode':'full'})
            require(ok and index(src) == expected, 'Local dry run failed')
            self.event('dry-run', 'local source')
        if test == 'full':
            original_scan = engine._scan_source_with_hashes
            def pause_scan(*args, **kw):
                engine.request_pause(jid)
                require(engine.pause_flags[jid].is_set(), 'Pause not acknowledged')
                engine.resume_job(jid)
                require(not engine.pause_flags[jid].is_set(), 'Resume not acknowledged')
                self.event('pause-resume', 'before data transfer')
                return original_scan(*args, **kw)
            engine._scan_source_with_hashes = pause_scan
        if hasattr(engine, '_update_progress'):
            update = engine._update_progress

            def progress(*args, **kw):
                if STOP:
                    engine.cancel_job(jid)
                return update(*args, **kw)
            engine._update_progress = progress
        written_run_ids = set()
        orig_write_cat = engine._write_tape_catalog

        def _capture_catalog_write(*args, **kwargs):
            manifest_arg = kwargs.get('manifest') if 'manifest' in kwargs else (args[1] if len(args) > 1 else {})
            if isinstance(manifest_arg, dict) and manifest_arg.get('run_id'):
                written_run_ids.add(str(manifest_arg['run_id']))
            return orig_write_cat(*args, **kwargs)

        engine._write_tape_catalog = _capture_catalog_write
        start = time.monotonic()
        self.media.readonly = False
        try:
            engine.start_backup_job(jid, encryption_password=self.key if encrypted else None)
        finally:
            self.media.readonly = True
        job = self.db.get_job(jid)
        rows = self.db.get_files_by_job(jid)
        elapsed = time.monotonic() - start
        record = dict(id=jid, case=test, status=job['status'], files=len(rows),
                      bytes=sum(r['file_size'] for r in rows), seconds=round(elapsed, 2))
        if test != 'cancel':
            require(len(written_run_ids) == 1,
                    f'Expected single catalog run_id for {test}, got {sorted(written_run_ids)}')
            case_run_id = next(iter(written_run_ids))
            require(bool(re.fullmatch(r'[A-Za-z0-9_-]{1,64}', case_run_id)),
                    f'Invalid catalog run_id for {test}: {case_run_id}')
            record['run_id'] = case_run_id
            self.writer_run_ids[test] = case_run_id
            self.report.setdefault('writer_run_ids', {})[test] = case_run_id
        record['MiB_s'] = round(record['bytes']/max(elapsed, .001)/MIB, 2)
        record['history_entries'] = len(self.db.get_job_logs(jid))
        record['cartridges'] = sorted({row['tape_barcode'] for row in rows})
        require(record['history_entries'], 'No job history')
        record['tape_usage'] = {label: self.db.get_tape(label)['used_bytes'] for label in labels}
        self.report['jobs'].append(record)
        self.event('backup', record)
        self.media.idle()
        require(index(src) == expected, 'Source changed')
        for label in labels:
            tape = self.db.get_tape(label)
            require(tape['reserved_by_job'] is None and tape['status'] == 'available', 'Leaked reservation')
        if test == 'cancel':
            require(job['status'] == 'cancelled' and not rows, 'Unexpected cancellation outcome')
            return
        require(job['status'] == ('warning' if archive else 'completed'), 'Backup result mismatch')
        if span:
            require({r['tape_barcode'] for r in rows} == set(labels), 'Physical rollover missing')
        if test == 'incremental':
            require({Path(r['file_path']).relative_to(src).as_posix() for r in rows} ==
                    {'nested/new name', 'nested/ß file.txt', 'added'}, 'Incremental selection mismatch')
            old = self.snapshots['full'][0]
            rows += [r for r in old if Path(r['file_path']).relative_to(src).as_posix() in
                     {'empty', 'nested/unchanged', 'zeros.bin', 'entropy.bin'}]
        self.snapshots[test] = (rows, expected)
        self.restore(self.db, rows, expected, test)
        if test == 'full':
            subset = [r for r in rows if '/nested/' in r['file_path']]
            self.restore(self.db, subset, {k:v for k,v in expected.items() if k.startswith('nested/')}, 'directory')
            self.restore(self.db, rows, expected, test, reject=True)
        if encrypted:
            self.restore(self.db, rows[:1], {}, test+'-wrong-key', reject=True, password='wrong')
        if span:
            for label in labels:
                non_empty = [r for r in rows if r['tape_barcode'] == label and (r.get('file_size') or 0) > 0]
                require(non_empty, f'Expected non-empty spanned file on {label}')
                row = non_empty[0]
                path = Path(row['file_path']).relative_to(src).as_posix()
                self.restore(self.db, [row], {path:expected[path]}, 'one-'+label)

    def restore(self, db, rows, expected, name, reject=False, password=None):
        from backend.advanced_restore import AdvancedRestoreEngine
        out = self.base / 'restored' / name
        before = index(out)
        ids = [r['id'] for r in rows]
        rid = db.create_restore_job([{'id':i} for i in ids], str(out), file_ids=ids,
                                    metadata={'allow_overwrite':False})
        engine = AdvancedRestoreEngine(db, self.media, None)
        # Automation must never wait for an operator to override a missing barcode.
        engine._wait_for_tape_ready = lambda *_: False
        ok = engine.execute_restore_with_prompts(rid, encryption_password=password or self.key)
        self.media.idle()
        actual = index(out)
        self.report['restores'].append(dict(name=name, id=rid, success=ok, rejection_expected=reject))
        require(ok == (not reject), 'Unexpected restore result for '+name)
        require(actual == (before if reject else expected), 'Independent restored SHA-256 mismatch for '+name)
        self.report['comparisons'].append(dict(name=name, files=actual))
        self.event('verified', name)


    def recover(self):
        from backend.catalog_rebuild import CatalogRebuildEngine
        from backend.catalog_security import verify_catalog
        from backend.database import Database
        from backend.services.verification_service import VerificationService
        self.db.close()
        self.db = None
        self.configure(self.base / 'reader')
        fresh = Database(str(self.base / 'reader' / 'recovered.db'))
        try:
            rebuild = CatalogRebuildEngine(fresh, self.media)
            labels = self.labels[::-1]
            summary = rebuild.rebuild_from_tapes(labels)
            require(summary['trust_summary']['trusted'] == 0 and not rebuild.import_to_database(),
                    'Unknown signer trusted')
            keys = self.base / 'reader' / 'keys'
            keys.mkdir(exist_ok=True)
            shutil.copyfile(self.state / 'keys' / 'appliance.pub', keys / 'appliance.pub')
            summary = rebuild.rebuild_from_tapes(labels)
            self.report['catalogs'] = summary
            require(summary['trust_summary']['trusted'] == len(labels) and not summary['incomplete_or_invalid'],
                    'Unexpected trust result')
            require(not summary['missing_dependencies'], 'Incomplete incremental dependencies')
            count = rebuild.import_to_database()
            require(count and count == rebuild.import_to_database(), 'Repeat import incomplete')
            require(fresh.execute('SELECT COUNT(*) FROM archived_files').fetchone()[0] == count,
                    'Duplicate rows after repeat import')
            require(fresh.execute('PRAGMA integrity_check').fetchone()[0] == 'ok',
                    'Recovered database failed integrity_check')
            require(fresh.execute('PRAGMA foreign_key_check').fetchall() == [],
                    'Recovered database has foreign key violations')
            orphan_jobs = fresh.execute(
                'SELECT COUNT(*) FROM archived_files af LEFT JOIN jobs j ON af.job_id = j.id WHERE j.id IS NULL'
            ).fetchone()[0]
            orphan_tapes = fresh.execute(
                'SELECT COUNT(*) FROM archived_files af LEFT JOIN tapes t ON af.tape_barcode = t.barcode WHERE t.barcode IS NULL'
            ).fetchone()[0]
            require(orphan_jobs == 0 and orphan_tapes == 0, 'Recovered rows missing parent jobs or tapes')
            scanner = VerificationService(fresh, self.media, None)
            for tag in labels:
                require(not STOP, 'Stopped before verification')
                report = scanner._verify_single_tape(1, tag, encryption_password=self.key)
                save(self.base / f'verify-{tag}.json', report)
                require(report['files_verified'] and not any(report[k] for k in
                        ('files_missing', 'files_failed')), 'Job verification failed')
                allowed_specs = {
                    spec['path']: spec
                    for spec in (self.allowed_preexisting.get(tag) or [])
                }
                if report.get('files_unverified'):
                    details = report.get('failure_details') or []
                    unverified_entries = [
                        d for d in details
                        if d.get('reason') in ('uncataloged_file', 'missing_reference_checksum')
                    ]
                    require(len(unverified_entries) == report['files_unverified'],
                            f'Unaccounted unverified file count on {tag}')
                    for entry in unverified_entries:
                        require(entry.get('reason') == 'uncataloged_file',
                                f"Unverified cataloged entry on {tag}: {entry.get('file')}")
                        rel_path = str(entry.get('file') or '').replace('\\', '/').lstrip('/')
                        require(rel_path in allowed_specs,
                                f"Unauthorized uncatalogued file on {tag}: {rel_path}")
                self.media.idle()
                _, mounted = self.media.load_and_mount_tape(tag)
                try:
                    root = Path(mounted)
                    verified_catalog_names = set()
                    for file in sorted((root / 'FOSSILSAFE_CATALOGS').glob('*.json')):
                        cat = json.loads(file.read_text())
                        require(verify_catalog(cat)[0] and cat['tape_barcode'] == tag, 'Bad signed volume')
                        for row in cat['files']:
                            obj = root / row['file_path_on_tape']
                            require(obj.resolve() == obj and obj.is_relative_to(root), 'Unsafe object')
                            raw = independent_decode(obj, cat, self.key)
                            require(len(raw) == row['size'] and hashlib.sha256(raw).hexdigest() == row['checksum'],
                                    'Independent LTFS read failed')
                        self.event('catalog', dict(volume=tag, sequence=cat['tape_sequence'],
                                                   sha256=cat['security']['catalog_hash']))
                        verified_catalog_names.add(file.name)
                    if allowed_specs:
                        recorded_here = []
                        existing_unverified = {
                            (u.get('volume'), u.get('path'))
                            for u in (self.report.get('unverified_artifacts') or [])
                            if isinstance(u, dict)
                        }
                        for fname, spec in sorted(allowed_specs.items()):
                            art = root / fname
                            require(art.is_file() and not art.is_symlink(),
                                    f'Authorized preexisting artifact missing or unsafe on {tag}: {fname}')
                            actual_size = art.stat().st_size
                            require(actual_size == spec['size'],
                                    f'Authorized artifact size mismatch on {tag}:{fname}: expected {spec["size"]}, got {actual_size}')
                            h = hashlib.sha256()
                            with art.open('rb') as af:
                                while True:
                                    chunk = af.read(MIB)
                                    if not chunk:
                                        break
                                    h.update(chunk)
                            actual_sha = h.hexdigest()
                            if spec.get('sha256'):
                                require(actual_sha == spec['sha256'],
                                        f'Authorized artifact sha256 mismatch on {tag}:{fname}')
                            meta = {
                                'path': fname,
                                'size': actual_size,
                                'sha256': actual_sha,
                                'hash_policy': spec.get('hash_policy') or 'sha256',
                                'status': 'unverified',
                            }
                            recorded_here.append(meta)
                            if (tag, fname) not in existing_unverified:
                                self.report.setdefault('unverified_artifacts', []).append({'volume': tag, **meta})
                                existing_unverified.add((tag, fname))
                        self.report.setdefault('preexisting_files', {})[tag] = recorded_here
                finally:
                    self.media.unmount_tape(tag)
            # Restore from imported rows without source job IDs or writer database lookups.
            validated_runs = rebuild._validated_runs()[0]
            expected_prior_set = set(self.expected_prior_runs)
            snapshot_cases = set(self.snapshots)
            require(
                isinstance(self.writer_run_ids, dict) and set(self.writer_run_ids) == snapshot_cases,
                f'Missing expected writer run ID mapping for cases: {sorted(snapshot_cases - set(self.writer_run_ids))}',
            )
            writer_vals = list(self.writer_run_ids.values())
            require(len(writer_vals) == len(set(writer_vals)), 'Duplicate expected writer run ID')
            require(not (set(writer_vals) & expected_prior_set),
                    'Expected writer run IDs overlap expected_prior_runs')
            writer_case_by_run_id = {rid: case for case, rid in self.writer_run_ids.items()}

            seen_run_ids = set()
            matched_manifests = {}
            observed_prior_run_ids = []
            duplicate_prefix_runs = []
            unexpected_run_ids = []
            used_restore_names = set()
            restore_plan = []
            for group in validated_runs:
                require(not STOP, 'Stopped before recovery')
                src0 = group[0]['sources'][0]
                src_raw = src0.get('path', '') if isinstance(src0, dict) else str(src0)
                src_root = Path(src_raw)
                prefix = 'incremental' if group[0].get('backup_mode') == 'incremental' else src_root.name
                run_id = str(group[0].get('run_id') or '')
                require(run_id, 'Missing verified run identity')
                require(run_id not in seen_run_ids, 'Duplicate verified run identity on media')
                seen_run_ids.add(run_id)
                safe_id = (
                    run_id
                    if re.fullmatch(r'[A-Za-z0-9_-]{1,64}', run_id)
                    else hashlib.sha256(run_id.encode('utf-8')).hexdigest()
                )
                restore_name = f"recovered-{prefix}-{safe_id}"
                require(restore_name not in used_restore_names, f'Duplicate restore destination {restore_name}')
                used_restore_names.add(restore_name)

                records = [dict(r) for r in fresh.execute('SELECT * FROM archived_files WHERE catalog_run=?',
                                                          (run_id,)).fetchall()]
                catalog_expected = {}
                for cat in group:
                    for item in cat.get('files', []):
                        rel = str(item.get('path') or item.get('file_path') or '').replace('\\', '/').lstrip('/')
                        if src_raw and rel.startswith(src_raw.lstrip('/') + '/'):
                            rel = rel[len(src_raw.lstrip('/')) + 1:]
                        catalog_expected[rel] = [int(item.get('size', item.get('file_size', 0)) or 0), item.get('checksum')]
                    for item in cat.get('inherited_files', []):
                        old = fresh.execute('SELECT * FROM archived_files WHERE backup_set_id=? AND file_path=? AND checksum=?',
                                            (cat['backup_set_id'], item['path'], item['checksum'])).fetchone()
                        require(old, 'Missing dependency')
                        records.append(dict(old))
                        rel = str(item.get('path') or '').replace('\\', '/')
                        if src_raw:
                            try:
                                rel = Path(rel).relative_to(src_root).as_posix()
                            except ValueError:
                                rel = rel.lstrip('/')
                        catalog_expected[rel] = [int(old['file_size'] or 0), item['checksum']]

                manifest_path = self.base / f'{prefix}.manifest.json'
                manifest_expected = json.loads(manifest_path.read_text()) if manifest_path.exists() else None
                if run_id in expected_prior_set:
                    expected = catalog_expected
                    observed_prior_run_ids.append(run_id)
                    self.report.setdefault('prior_verified_runs', []).append({
                        'run_id': run_id,
                        'backup_set_id': group[0].get('backup_set_id'),
                        'prefix': prefix,
                        'files': len(expected),
                        'matches_current_manifest': bool(manifest_expected is not None and catalog_expected == manifest_expected),
                    })
                elif run_id in writer_case_by_run_id:
                    expected_case = writer_case_by_run_id[run_id]
                    require(prefix == expected_case,
                            f'Writer run {run_id} expected for case {expected_case}, observed {prefix}')
                    require(manifest_expected is not None and catalog_expected == manifest_expected,
                            f'Manifest mismatch for expected writer run {expected_case} ({run_id})')
                    if expected_case in matched_manifests:
                        duplicate_prefix_runs.append((expected_case, matched_manifests[expected_case], run_id))
                    else:
                        matched_manifests[expected_case] = run_id
                    expected = manifest_expected
                else:
                    unexpected_run_ids.append(f'{prefix}:{run_id}')
                    expected = catalog_expected
                restore_plan.append((records, expected, restore_name))

            require(set(observed_prior_run_ids) == expected_prior_set,
                    f"Prior verified run mismatch: expected {sorted(expected_prior_set)}, observed {sorted(observed_prior_run_ids)}")
            require(not duplicate_prefix_runs,
                    f"Duplicate writer run for manifest prefix(es): {duplicate_prefix_runs}")
            missing_writer = sorted(snapshot_cases - set(matched_manifests))
            require(not (missing_writer and unexpected_run_ids),
                    f"Writer run identity mismatch: missing {missing_writer}, unexpected {sorted(unexpected_run_ids)}")
            require(not unexpected_run_ids,
                    f"Unexpected verified run(s) on media: {sorted(unexpected_run_ids)}")
            require(not missing_writer,
                    f"Missing expected writer backup runs: {missing_writer}")
            require(matched_manifests == self.writer_run_ids,
                    'Matched writer run IDs do not match expected writer run IDs')
            require(len(validated_runs) == len(snapshot_cases) + len(expected_prior_set),
                    'Verified run count mismatch')
            for records, expected, restore_name in restore_plan:
                self.restore(fresh, records, expected, restore_name)
            self.scanned = copy.deepcopy(rebuild.discovered_catalogs)
        finally:
            fresh.close()

    def negative(self):
        from backend.catalog_rebuild import CatalogRebuildEngine
        from backend.database import Database
        (self.base / 'reader').mkdir(parents=True, exist_ok=True)
        require(getattr(self, 'scanned', None), 'Run recovery before negative checks')
        neg_db_path = self.base / 'reader' / 'negative.db'
        neg_db_path.unlink(missing_ok=True)
        db = Database(str(neg_db_path))
        try:
            verifier = CatalogRebuildEngine(db, None)
            verifier.discovered_catalogs = self.scanned
            group = next(group for group in verifier._validated_runs()[0] if len(group) == 2)
            a, b = sorted(group, key=lambda x:x['tape_sequence']['volume_number'])
            cases = {'missing volume': [a], 'duplicate volume': [a, a, b]}
            for title, field in [('missing checksum','checksum'), ('missing catalog path','path')]:
                bad = copy.deepcopy(b)
                bad['files'][0].pop(field)
                cases[title] = [a, bad]
            bad = copy.deepcopy(b)
            bad['security']['signature'] = 'invalid'
            cases['bad signature'] = [a, bad]
            bad = copy.deepcopy(b)
            bad['chain_of_trust']['previous_catalog_hash'] = 'wrong'
            cases['broken chain'] = [a, bad]
            for title, candidates in cases.items():
                verifier.discovered_catalogs = candidates
                require(verifier.import_to_database() == 0, 'Accepted '+title)
                self.event('rejected', title)
            import sqlite3
            verifier.discovered_catalogs = [a, b]
            db.execute("CREATE TRIGGER reject_second BEFORE INSERT ON archived_files "
                       "WHEN (SELECT count(*) FROM archived_files)>0 BEGIN SELECT RAISE(ABORT,'interrupt'); END")
            db.commit()
            try:
                verifier.import_to_database()
                raise RuntimeError('Interruption fault was not reached')
            except sqlite3.IntegrityError:
                require(not db.search_archived_files(None), 'Partial import survived')
                self.event('rejected', 'interrupted import')
            from backend.backup_engine import BackupEngine
            require(not BackupEngine._usable_bytes(1024, 1024), 'Capacity floor failure')
            self.event('rejected', 'insufficient capacity')
            # Genuine payload bit-flip and truncation checks on isolated temporary copies
            from cryptography.exceptions import InvalidTag
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from backend.catalog_security import sign_catalog
            from backend.services.verification_service import VerificationService
            neg_dir = self.base / 'reader' / 'neg_payload'
            neg_dir.mkdir(parents=True, exist_ok=True)
            plaintext = b'FossilSafe negative payload verification sample\n' * 16
            plain_hash = hashlib.sha256(plaintext).hexdigest()
            salt = b'0123456789abcdef'
            nonce = b'123456789012'
            aes = AESGCM(hashlib.scrypt(self.key.encode(), salt=salt, n=16384, r=8, p=1, dklen=32))
            ct = aes.encrypt(nonce, plaintext, struct.pack('>BQI', 2, 0, 1))
            frame = len(nonce + ct).to_bytes(4, 'big') + nonce + ct
            blob = b'FSLTO02\0' + salt + frame
            enc_cat = {'encryption': {'enabled': True, 'format': 'FSLTO02'}, 'compression': 'none'}
            flipped = bytearray(blob)
            flipped[-8] ^= 0x01
            flip_path = neg_dir / 'flipped.fslto'
            flip_path.write_bytes(bytes(flipped))
            flip_rejected = False
            try:
                independent_decode(flip_path, enc_cat, self.key)
            except (InvalidTag, ValueError, RuntimeError):
                flip_rejected = True
            require(flip_rejected, 'Payload bit-flip was not rejected')
            self.event('rejected', 'payload bit-flip')
            trunc_path = neg_dir / 'truncated.fslto'
            trunc_path.write_bytes(blob[:-4])
            trunc_rejected = False
            try:
                independent_decode(trunc_path, enc_cat, self.key)
            except (InvalidTag, ValueError, RuntimeError):
                trunc_rejected = True
            require(trunc_rejected, 'Payload truncation was not rejected')
            self.event('rejected', 'payload truncation')

            # Actual plaintext verification: decode + VerificationService must reject bit-flipped plaintext
            plain_tape = neg_dir / 'plain_tape'
            plain_tape.mkdir(exist_ok=True)
            plain_rel = 'sample.bin'
            plain_obj = plain_tape / plain_rel
            plain_obj.write_bytes(plaintext)
            plain_cat = {'encryption': {'enabled': False}, 'compression': 'none'}
            require(hashlib.sha256(independent_decode(plain_obj, plain_cat, self.key)).hexdigest() == plain_hash,
                    'Baseline plaintext decode mismatch')
            plain_obj.write_bytes(plaintext[:-1] + bytes([plaintext[-1] ^ 0x01]))
            corrupt_plain = independent_decode(plain_obj, plain_cat, self.key)
            require(hashlib.sha256(corrupt_plain).hexdigest() != plain_hash, 'Plaintext bit-flip check failed')
            plain_db = Database(str(neg_dir / 'plain.db'))
            try:
                plain_db.add_tape('NEG001L6', 1)
                pjid = plain_db.create_job('neg-plain', source_path=str(neg_dir), tapes=['NEG001L6'], verify=False)
                plain_db.add_archived_file(
                    job_id=pjid,
                    tape_barcode='NEG001L6',
                    file_path='/neg/sample.bin',
                    file_path_on_tape=plain_rel,
                    file_size=len(plaintext),
                    checksum=plain_hash,
                )
                plain_cats = plain_tape / 'FOSSILSAFE_CATALOGS'
                plain_cats.mkdir(exist_ok=True)
                neg_signer = neg_dir / 'neg_signer'
                neg_signer.mkdir(exist_ok=True)
                prev_data_dir = os.environ.get('FOSSILSAFE_DATA_DIR')
                os.environ['FOSSILSAFE_DATA_DIR'] = str(neg_signer)
                try:
                    signed_plain = sign_catalog({
                        'version': '2.0',
                        'run_id': 'neg-plain-run',
                        'job_id': pjid,
                        'backup_set_id': 'neg-plain-set',
                        'tape_barcode': 'NEG001L6',
                        'sources': ['/neg'],
                        'files': [{'path': plain_rel, 'file_path_on_tape': plain_rel, 'size': len(plaintext), 'checksum': plain_hash}],
                    })
                finally:
                    if prev_data_dir is None:
                        os.environ.pop('FOSSILSAFE_DATA_DIR', None)
                    else:
                        os.environ['FOSSILSAFE_DATA_DIR'] = prev_data_dir
                (plain_cats / 'job_1.json').write_text(json.dumps(signed_plain))

                class _PlainMedia:
                    def load_tape(self, label):
                        require(label == 'NEG001L6', 'Unexpected negative-test barcode')
                        return True
                    def mount_ltfs(self, label):
                        require(label == 'NEG001L6', 'Unexpected negative-test barcode')
                        return str(plain_tape)
                    def unmount_ltfs(self, mount_point):
                        return True
                    def unload_tape(self):
                        return True

                plain_rep = VerificationService(plain_db, _PlainMedia(), None)._verify_single_tape(pjid, 'NEG001L6')
                require(plain_rep['files_failed'] == 1 and plain_rep['files_verified'] == 0,
                        f'Plaintext corruption was not rejected by VerificationService: {plain_rep}')
                require(any(d.get('reason') == 'checksum_mismatch' for d in (plain_rep.get('failure_details') or [])),
                        'Expected checksum_mismatch in VerificationService report')
            finally:
                plain_db.close()
            self.event('rejected', 'plaintext bit-flip')
        finally:
            db.close()

    def resume_recovery(self, source):
        # Never replay a physical write. Walk legacy or modern sibling checkpoint
        # chains back to a validated writer root, verifying every hop and artifact.
        needed = set(CASES) - {'recovery', 'negative'}
        parent_dir = source.parent.resolve()
        chain_dirs = []
        chain_reports = []
        visited = set()
        cursor = source
        root_writer_dir = None
        root_writer_report = None

        def _require_regular_file(file_path: Path, hop_root: Path):
            rel_parts = file_path.relative_to(hop_root).parts
            cur = hop_root
            require(not cur.is_symlink(), f'Symlink checkpoint dir disallowed: {cur}')
            for part in rel_parts:
                cur = cur / part
                require(not cur.is_symlink(), f'Symlink checkpoint artifact disallowed: {cur}')
            require(file_path.is_file(), f'Missing regular file in checkpoint: {file_path}')
            return file_path

        for _ in range(16):
            require(not cursor.is_symlink(), f'Symlink checkpoint disallowed: {cursor}')
            cur_resolved = cursor.resolve()
            require(cur_resolved.parent == parent_dir and cur_resolved not in visited,
                    'Invalid or cyclic checkpoint resume chain')
            visited.add(cur_resolved)
            rpt_path = _require_regular_file(cur_resolved / 'hardware_acceptance_report.json', cur_resolved)
            rpt = json.loads(rpt_path.read_text())
            require(rpt.get('slots') == self.report['slots']
                    and rpt.get('mode') == self.report['mode']
                    and rpt.get('inventory') == self.report['inventory'],
                    f'Checkpoint metadata mismatch in {cur_resolved.name}')
            chain_dirs.append(cur_resolved)
            chain_reports.append(rpt)

            tests = rpt.get('tests') or {}
            if all(tests.get(k) == 'PASS' for k in needed):
                root_writer_dir = cur_resolved
                root_writer_report = rpt
                break

            # Intermediate hop must not conceal failed writer cases
            require(all(tests.get(k) in ('UNVERIFIED', 'PASS', None) for k in needed),
                    f'Incomplete or failed writer checkpoint in {cur_resolved.name}')
            next_ref = rpt.get('resume_source') or (
                Path(rpt['linked_writer_run']).name
                if isinstance(rpt.get('linked_writer_run'), str)
                and isinstance(rpt.get('writer_results'), dict)
                and all(rpt['writer_results'].get(k) == 'PASS' for k in needed)
                else None
            )
            require(isinstance(next_ref, str) and next_ref and '/' not in next_ref and '\\' not in next_ref and next_ref not in ('.', '..'),
                    f'Incomplete writer checkpoints and invalid resume_source in {cur_resolved.name}')
            cursor = parent_dir / next_ref

        require(root_writer_dir is not None and root_writer_report is not None,
                'Unable to trace checkpoint chain to a completed writer run')

        ordered_dirs = list(reversed(chain_dirs))
        ordered_reports = list(reversed(chain_reports))
        expected_writer_results = {k: root_writer_report['tests'][k] for k in sorted(needed)}

        snapshot_cases = needed - {'cancel', 'preflight'}

        def _validate_writer_run_map(mapping, source_desc):
            require(isinstance(mapping, dict) and set(mapping) == snapshot_cases,
                    f'Invalid writer_run_ids coverage in {source_desc}')
            vals = []
            for case_key, rid in mapping.items():
                require(isinstance(rid, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{1,64}', rid)),
                        f'Invalid writer run_id for {case_key} in {source_desc}')
                vals.append(rid)
            require(len(vals) == len(set(vals)), f'Duplicate writer run_id in {source_desc}')
            require(not (set(vals) & set(self.expected_prior_runs)),
                    f'Writer run_ids in {source_desc} overlap expected_prior_runs')
            return dict(mapping)

        root_writer_ids = root_writer_report.get('writer_run_ids')
        if root_writer_ids is not None:
            expected_writer_run_ids = _validate_writer_run_map(root_writer_ids, root_writer_dir.name)
            for job_row in root_writer_report.get('jobs') or []:
                jcase = job_row.get('case')
                jrid = job_row.get('run_id')
                if jcase in snapshot_cases and jrid is not None:
                    require(jrid == expected_writer_run_ids[jcase],
                            f'Conflicting job run_id for {jcase} in {root_writer_dir.name}')
            if self.authorized_writer_runs is not None:
                auth_map = _validate_writer_run_map(self.authorized_writer_runs, 'expected_writer_runs')
                require(auth_map == expected_writer_run_ids,
                        'expected_writer_runs does not match checkpoint writer_run_ids')
        else:
            require(self.authorized_writer_runs is not None,
                    f'Legacy writer checkpoint {root_writer_dir.name} lacks writer_run_ids; explicit expected_writer_runs mapping required')
            expected_writer_run_ids = _validate_writer_run_map(self.authorized_writer_runs, 'expected_writer_runs')
            self.report['writer_run_ids_source'] = 'authorized_legacy_mapping'

        # Validate intermediate hop provenance and build lineage at EVERY hop
        for idx, (hop_dir, hop_rpt) in enumerate(zip(ordered_dirs, ordered_reports)):
            if hop_rpt.get('linked_writer_run') is not None:
                require(Path(str(hop_rpt['linked_writer_run'])).name == root_writer_dir.name,
                        f'Conflicting linked_writer_run in hop {hop_dir.name}')
            if hop_rpt.get('writer_results') is not None:
                require(hop_rpt['writer_results'] == expected_writer_results,
                        f'Conflicting writer_results in hop {hop_dir.name}')
            if hop_rpt.get('writer_run_ids') is not None:
                require(hop_rpt['writer_run_ids'] == expected_writer_run_ids,
                        f'Conflicting writer_run_ids in hop {hop_dir.name}')
            if idx > 0:
                prev_rpt = ordered_reports[idx - 1]
                if hop_rpt.get('build') != prev_rpt.get('build'):
                    require(hop_rpt.get('source_build') == prev_rpt.get('build'),
                            f'Unattested build change across hop {prev_rpt.get("run_id")} -> {hop_dir.name}')

        previous = chain_reports[0]
        if previous['build'] != self.report['build']:
            require(self.expected_source_build == previous['build'],
                    'Candidate build changed without matching expected_source_build_sha256')
            self.report['source_build'] = previous['build']
            self.report['candidate_changed'] = True

        self.media.idle()
        if not self.physical:
            candidate_mounts = root_writer_dir / 'mounts'
            self.media.base = candidate_mounts if candidate_mounts.exists() else (source.resolve() / 'mounts')
        self.report['resume_source'] = source.name
        self.report['linked_writer_run'] = str(root_writer_dir)
        self.report['recovery_chain'] = [
            rpt.get('run_id') or d.name
            for d, rpt in zip(ordered_dirs, ordered_reports)
        ] + [self.base.name]
        self.report['writer_results'] = expected_writer_results
        self.writer_run_ids = dict(expected_writer_run_ids)
        self.report['writer_run_ids'] = dict(expected_writer_run_ids)

        def _pick_consistent_chain(rel_path):
            matches = []
            for hop_dir in ordered_dirs:
                cand = hop_dir / rel_path
                if cand.exists() or cand.is_symlink():
                    _require_regular_file(cand, hop_dir)
                    matches.append((cand, cand.read_bytes()))
            require(matches, f'Missing {rel_path} across checkpoint chain')
            baseline_bytes = matches[0][1]
            for cand, data in matches[1:]:
                require(data == baseline_bytes,
                        f'Conflicting {rel_path} in checkpoint hop {cand}')
            return matches[-1][0]

        self.key = _pick_consistent_chain('test.pass').read_text()
        (self.base / 'test.pass').write_text(self.key)
        (self.state / 'keys').mkdir(exist_ok=True)
        shutil.copyfile(_pick_consistent_chain('writer/keys/appliance.pub'), self.state / 'keys/appliance.pub')
        for case in snapshot_cases:
            name = case + '.manifest.json'
            shutil.copyfile(_pick_consistent_chain(name), self.base / name)
            self.snapshots[case] = None

    def run(self):
        failed = False
        try:
            for case in self.cases:
                self.case = case
                require(not STOP, 'Stopped at checkpoint')
                require(shutil.disk_usage(self.base).free > 2*1024**3, 'Need 2 GiB free working space')
                start = time.monotonic()
                self.event('begin', case)
                self.checkpoint()
                if case == 'preflight':
                    self.check_empty()
                elif case == 'recovery':
                    self.recover()
                elif case == 'negative':
                    self.negative()
                else:
                    src = self.base / 'sources' / ('full' if case == 'incremental' else case)
                    if case == 'incremental':
                        (src / 'nested/ß file.txt').write_bytes(b'changed')
                        (src / 'nested/old.txt').rename(src / 'nested/new name')
                        (src / 'added').write_bytes(b'new')
                        (src / 'removed').unlink()
                    else:
                        generate(src)
                    self.backup(src, compression=case if case in ('gzip','zstd','lz4') else
                                'gzip' if case == 'combined' else 'none', encrypted=case in ('encrypted','combined'))
                self.media.idle()
                require(not STOP, 'Stopped at checkpoint')
                self.report['timings'][case] = round(time.monotonic()-start, 2)
                self.report['tests'][case] = 'PASS'
                self.checkpoint()
        except BaseException as exc:
            failed = True
            self.report['tests'][self.case] = 'BLOCKED' if STOP else 'FAIL'
            self.report['error'] = str(exc).replace(self.key, '[redacted]')
            self.checkpoint()
            raise
        finally:
            try:
                try:
                    self.media.shutdown_cleanup()
                    self.report['shutdown_cleanup'] = 'clean'
                    self.checkpoint()
                except BaseException as cleanup_exc:
                    cleanup_msg = str(cleanup_exc).replace(self.key, '[redacted]')
                    self.report['shutdown_cleanup'] = 'failed'
                    self.report['cleanup_error'] = cleanup_msg
                    if self.report['tests'].get(self.case) == 'PASS':
                        self.report['tests'][self.case] = 'FAIL'
                    if not self.report.get('error'):
                        self.report['error'] = cleanup_msg
                    self.event('shutdown-cleanup-failed', cleanup_msg)
                    self.checkpoint()
                    if not failed:
                        raise
            finally:
                if self.db:
                    self.db.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('out', type=Path, help='New private directory outside the checkout')
    parser.add_argument('--case', choices=CASES)
    parser.add_argument('--physical-approval', type=Path)
    parser.add_argument('--resume-recovery', type=Path, help='Read-only recovery from completed writer or recovered checkpoints')
    parser.add_argument('--expected-source-build', help='Expected prior candidate digest when resuming local rehearsal across builds')
    args = parser.parse_args()
    os.umask(0o077)
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    base = args.out.resolve()
    physical = bool(args.physical_approval)
    slots = {'TEST01L6':1, 'TEST02L6':2}
    digest = 'local development'
    inventory = None
    allowed_preexisting = {}
    expected_source_build = args.expected_source_build
    expected_prior_runs = []
    expected_writer_runs = None
    if physical:
        path = args.physical_approval
        require(not path.is_symlink() and path.stat().st_uid == 0 and not path.stat().st_mode & 0o077,
                'Expected private administrator approval file')
        permit = json.loads(path.read_text())
        require(permit.get('resume_source') == (str(args.resume_recovery.resolve()) if args.resume_recovery else None),
                'Recovery source not approved')
        slots = permit['slots']
        inventory = permit['inventory']
        require(len(inventory) == len(set(inventory.values())) and
                all(inventory.get(label) == slot for label, slot in slots.items()),
                'Missing or conflicting frozen inventory')
        require(len(slots) == 2 and len(set(slots.values())) == 2 and all(
            re.fullmatch('[A-Z0-9]{6}L[5-9]', k) and not k.startswith('CLN')
            and type(v) is int and v > 0 for k,v in slots.items()), 'Invalid test assignment')
        require(permit['out'] == str(base) and permit['case'] == (args.case or 'all')
                and permit['machine_id'] == Path('/etc/machine-id').read_text().strip()
                and time.time() < permit['expires'] <= time.time()+3600, 'Approval mismatch')
        manifest = Path('/opt/fossilsafe/RELEASE_MANIFEST.json')
        digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
        require(digest == permit['manifest_sha256'], 'Wrong installed release')
        require(base.parent == Path('/var/lib/fossilsafe-acceptance'), 'Wrong acceptance root')
        for f, info in json.loads(manifest.read_text())['files'].items():
            if f.startswith('backend/'):
                require(hashlib.sha256((manifest.parent/f).read_bytes()).hexdigest() == info['sha256'],
                        'Candidate backend hash mismatch')
        require('runner_sha256' in permit and 'media_sha256' in permit,
                'Physical approval must pin runner_sha256 and media_sha256')
        runner_sha = hashlib.sha256(Path(__file__).resolve().read_bytes()).hexdigest()
        require(runner_sha == permit['runner_sha256'], 'Acceptance runner hash mismatch')
        media_sha = hashlib.sha256(Path(__file__).resolve().with_name('media.py').read_bytes()).hexdigest()
        require(media_sha == permit['media_sha256'], 'Acceptance media helper hash mismatch')
        expected_source_build = permit.get('expected_source_build_sha256')
        if permit.get('expected_prior_runs') is not None:
            epr = permit['expected_prior_runs']
            require(isinstance(epr, list) and all(
                isinstance(x, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{1,64}', x)) for x in epr
            ), 'Invalid expected_prior_runs permit list')
            require(len(epr) == len(set(epr)), 'Duplicate expected_prior_runs entry')
            expected_prior_runs = list(epr)
        if permit.get('expected_writer_runs') is not None:
            ewr = permit['expected_writer_runs']
            require(isinstance(ewr, dict) and all(
                isinstance(k, str) and k and isinstance(v, str) and bool(re.fullmatch(r'[A-Za-z0-9_-]{1,64}', v))
                for k, v in ewr.items()
            ), 'Invalid expected_writer_runs permit map')
            expected_writer_runs = dict(ewr)
        if permit.get('allowed_preexisting_files') is not None:
            ap = permit['allowed_preexisting_files']
            require(isinstance(ap, dict) and all(k in slots and isinstance(v, list) for k, v in ap.items()),
                    'Invalid allowed_preexisting_files permit map')
            normalized = {}
            for barcode_key, specs in ap.items():
                norm_list = []
                for spec in specs:
                    require(isinstance(spec, dict), 'allowed_preexisting_files entries must include metadata dicts (no filename-only allowlists)')
                    fname = spec.get('path')
                    fsize = spec.get('size')
                    fsha = spec.get('sha256')
                    hpol = spec.get('hash_policy')
                    require(isinstance(fname, str) and fname and '/' not in fname and '\\' not in fname,
                            'Invalid preexisting artifact path')
                    require(isinstance(fsize, int) and not isinstance(fsize, bool) and fsize >= 0,
                            f'Invalid preexisting artifact size for {fname}')
                    has_sha = isinstance(fsha, str) and bool(re.fullmatch('[0-9a-f]{64}', fsha))
                    require(has_sha or hpol == 'size_only',
                            f'Preexisting artifact {fname} requires 64-hex sha256 or explicit hash_policy=size_only')
                    norm_list.append({'path': fname, 'size': fsize, 'sha256': fsha if has_sha else None, 'hash_policy': hpol or 'sha256'})
                normalized[barcode_key] = norm_list
            allowed_preexisting = normalized
        sys.path.insert(0, '/opt/fossilsafe')
    else:
        sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    cases = ['preflight','full','incremental','gzip','zstd','lz4','encrypted','combined','archive',
             'cancel','span','recovery','negative']
    if args.case and args.case not in ('negative','recovery'):
        cases = [c for c in cases if c in ('preflight', args.case) or
                 (c == 'full' and args.case in ('incremental','cancel'))]
    if args.resume_recovery:
        require(not args.case, 'Do not combine a case with recovery resume')
        cases = ['recovery', 'negative']
    base.parent.mkdir(parents=True, exist_ok=True)
    with (base.parent / '.acceptance.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        base.mkdir()
        (base / 'sources').mkdir()
        logging.basicConfig(filename=base/'operations.log', level=logging.INFO,
                            format='%(asctime)s %(levelname)s %(message)s')
        suite = Run(
            base,
            slots,
            physical,
            cases,
            digest,
            inventory,
            allowed_preexisting=allowed_preexisting,
            expected_source_build=expected_source_build,
            expected_prior_runs=expected_prior_runs,
            expected_writer_runs=expected_writer_runs,
        )
        if args.resume_recovery:
            source = args.resume_recovery.resolve()
            require(source.parent == base.parent, 'Recovery source must be a sibling run')
            suite.resume_recovery(source)
        suite.run()


if __name__ == '__main__':
    main()

