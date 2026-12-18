"""Pure controller and interlock tests. Never call mtx or open a device."""
import unittest
from unittest.mock import patch
from media import Physical, parse_inventory


STATUS = """  Storage Changer /dev/fossilsafe-changer:1 Drives, 3 Slots ( 0 Import/Export )
Data Transfer Element 0:Empty
      Storage Element 1:Full :VolumeTag=TEST01L6
      Storage Element 2:Full :VolumeTag=TEST02L6
      Storage Element 3:Full :VolumeTag=CLN000CU"""


class TestInterlocks(unittest.TestCase):
    def setUp(self):
        self.p = Physical.__new__(Physical)
        self.p.slots = {'TEST01L6': 1, 'TEST02L6': 2}
        self.p.inventory = dict(self.p.slots, CLN000CU=3)
        self.p.fault = False
        self.p.loaded = None
        self.p.mounted = False
        self.p.event = lambda *a: None

    def test_unmount_waits_before_releasing_drive(self):
        from pathlib import Path
        self.p.base = Path('/test')
        self.p.loaded = 'TEST01L6'
        self.p.mounted = True
        with patch.object(self.p, 'check'), patch.object(self.p, 'command') as cmd, \
                patch.object(Path, 'is_mount', side_effect=[True, False]), \
                patch.object(self.p, '_wait_for_release', side_effect=RuntimeError) as wait:
            with self.assertRaises(RuntimeError):
                self.p.unmount_ltfs()
            wait.assert_called_once_with(Path('/test/TEST01L6'))
            self.assertTrue(self.p.fault and self.p.mounted)
            self.assertEqual(cmd.call_count, 1)

    def test_inventory(self):
        slots, current = parse_inventory(STATUS)
        self.assertIsNone(current)
        self.assertEqual(slots[3], 'CLN000CU')
        full = STATUS.replace('0:Empty','0:Full (Storage Element 1 Loaded):VolumeTag = TEST01L6').replace(
            '1:Full :VolumeTag=TEST01L6','1:Empty')
        with patch.object(self.p, 'command', return_value=full):
            self.p._check_inventory('TEST01L6')
            with self.assertRaises(RuntimeError):
                self.p._check_inventory(None)

    def test_duplicate_unidentified_changed_or_wrong_drive(self):
        for changed in [STATUS.replace('TEST02L6','TEST01L6'), STATUS.replace('VolumeTag=TEST01L6',''),
                        STATUS.replace('CLN000CU','OTHER'), STATUS.replace('Element 0:', 'Element 1:')]:
            with patch.object(self.p, 'command', return_value=changed), self.assertRaises(RuntimeError):
                self.p._check_inventory(None)

    def test_no_movement_outside_permit(self):
        with patch.object(self.p, 'command') as cmd:
            for tag in ['OTHER', 'CLN000CU', '', None]:
                with self.assertRaises(RuntimeError):
                    self.p.load_tape(tag)
            self.p.loaded = 'OTHER'
            with self.assertRaises(RuntimeError):
                self.p.unload_tape()
            cmd.assert_not_called()

    def test_refuse_retry_after_load_error(self):
        with patch.object(self.p, 'idle'), patch.object(self.p, 'command', side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                self.p.load_tape('TEST01L6')
            self.assertTrue(self.p.fault)
            with self.assertRaisesRegex(RuntimeError, 'latched'):
                self.p.check(None)

    def test_preexisting_file_permit_and_resume_metadata(self):
        import json
        import hashlib
        import tempfile
        from pathlib import Path
        from run import Run, CASES

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            writer = root / 'run_w'
            writer.mkdir()
            (writer / 'sources').mkdir()
            bench_payload = b'bench-artifact-bytes'
            bench_sha = hashlib.sha256(bench_payload).hexdigest()
            run = Run(
                writer,
                {'TEST01L6': 1, 'TEST02L6': 2},
                False,
                ['preflight'],
                'build-v1',
                allowed_preexisting={'TEST01L6': [{'path': 'bench_data.dat', 'size': len(bench_payload), 'sha256': bench_sha, 'hash_policy': 'sha256'}]},
            )
            tape1 = writer / 'mounts' / 'TEST01L6'
            tape1.mkdir(parents=True, exist_ok=True)
            (tape1 / 'bench_data.dat').write_bytes(bench_payload)
            (writer / 'mounts' / 'TEST02L6').mkdir(parents=True, exist_ok=True)
            with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()), \
                 patch('shutil.which', return_value='/usr/bin/true'):
                run.check_empty()
                self.assertEqual(len(run.report['unverified_artifacts']), 1)
                self.assertEqual(run.report['unverified_artifacts'][0]['path'], 'bench_data.dat')
                self.assertEqual(run.report['unverified_artifacts'][0]['sha256'], bench_sha)
                self.assertEqual(run.report['unverified_artifacts'][0]['status'], 'unverified')

                # Hash/size mismatch fails preflight
                (tape1 / 'bench_data.dat').write_bytes(b'tampered-same-length')
                with self.assertRaisesRegex(RuntimeError, 'sha256 mismatch'):
                    run.check_empty()
                (tape1 / 'bench_data.dat').write_bytes(bench_payload)

                (tape1 / 'unexpected.bin').write_bytes(b'y')
                with self.assertRaisesRegex(RuntimeError, 'Unexpected preexisting'):
                    run.check_empty()
            run.db.close()

            # Simulate completed writer run -> resume_recovery C (same build) -> chained resume_recovery D (new verified build)
            needed = set(CASES) - {'recovery', 'negative'}
            tests = {k: 'PASS' for k in needed}
            tests['recovery'] = 'UNVERIFIED'
            tests['negative'] = 'UNVERIFIED'
            (writer / 'hardware_acceptance_report.json').write_text(json.dumps({
                'run_id': 'run_w',
                'slots': {'TEST01L6': 1, 'TEST02L6': 2},
                'mode': 'directory rehearsal',
                'build': 'build-v1',
                'inventory': {'TEST01L6': 1, 'TEST02L6': 2},
                'writer_run_ids': {c: f'rid-{c}' for c in needed - {'cancel', 'preflight'}},
                'tests': tests,
            }))
            (writer / 'test.pass').write_text('pw')
            key_dir = writer / 'writer' / 'keys'
            key_dir.mkdir(parents=True, exist_ok=True)
            (key_dir / 'appliance.pub').write_text('pub')
            for c in needed - {'cancel', 'preflight'}:
                (writer / f'{c}.manifest.json').write_text('{}')

            rec_c = root / 'run_c'
            rec_c.mkdir()
            (rec_c / 'sources').mkdir()
            c_run = Run(rec_c, {'TEST01L6': 1, 'TEST02L6': 2}, False, ['recovery', 'negative'], 'build-v1')
            c_run.resume_recovery(writer)
            self.assertEqual(c_run.report['linked_writer_run'], str(writer.resolve()))
            self.assertEqual(c_run.report['writer_results']['span'], 'PASS')
            c_run.report['tests']['recovery'] = 'PASS'
            c_run.report['tests']['negative'] = 'PASS'
            (rec_c / 'hardware_acceptance_report.json').write_text(json.dumps(c_run.report))
            c_run.db.close()

            # Chained resume from recovered run C onto new verified build-v2 requires expected_source_build
            rec_d_fail = root / 'run_d_fail'
            rec_d_fail.mkdir()
            (rec_d_fail / 'sources').mkdir()
            d_bad = Run(rec_d_fail, {'TEST01L6': 1, 'TEST02L6': 2}, False, ['recovery', 'negative'], 'build-v2')
            with self.assertRaisesRegex(RuntimeError, 'expected_source_build_sha256'):
                d_bad.resume_recovery(rec_c)
            d_bad.db.close()

            rec_d = root / 'run_d'
            rec_d.mkdir()
            (rec_d / 'sources').mkdir()
            d_run = Run(
                rec_d,
                {'TEST01L6': 1, 'TEST02L6': 2},
                False,
                ['recovery', 'negative'],
                'build-v2',
                expected_source_build='build-v1',
            )
            d_run.resume_recovery(rec_c)
            self.assertEqual(d_run.report['linked_writer_run'], str(writer.resolve()))
            self.assertEqual(d_run.report['recovery_chain'], ['run_w', 'run_c', 'run_d'])
            self.assertTrue(d_run.report['candidate_changed'])
            self.assertEqual(d_run.report['source_build'], 'build-v1')
            d_run.db.close()

    def test_supervised_physical_shutdown_cleanup_waits_for_release_and_blocks_on_fault(self):
        from pathlib import Path
        self.p.base = Path('/tmp/nonexistent-accept')
        self.p.loaded = 'TEST01L6'
        self.p.mounted = True
        with patch.object(self.p, 'unmount_ltfs') as um, \
             patch.object(self.p, 'unload_tape') as ul, \
             patch.object(Path, 'exists', return_value=False):
            self.p.shutdown_cleanup()
            um.assert_called_once()
            ul.assert_called_once()
        self.p.fault = True
        with self.assertRaisesRegex(RuntimeError, 'Supervised shutdown refused'):
            self.p.shutdown_cleanup()

    def test_benchmark_refuses_overwrite_and_blocks_unload_on_unreleased_ltfs(self):
        import os
        import sys
        import tempfile
        from pathlib import Path
        repo_root = str(Path(__file__).resolve().parents[2])
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from backend.benchmark_hardware import TapeBenchmark

        with tempfile.TemporaryDirectory() as td:
            mnt = os.path.join(td, 'mnt')
            os.makedirs(mnt, exist_ok=True)
            bench = TapeBenchmark('/dev/sg1', '/dev/nst0', 'TEST01L6', drive_sg='/dev/sg0', overwrite=False)
            bench.mtx_bin = 'mtx'
            bench.umount_bin = 'umount'
            bench.ltfs_bin = 'ltfs'
            orig_join = os.path.join
            orig_exists = os.path.exists
            target_file = orig_join(mnt, 'bench_data.dat')
            with patch.object(bench, 'find_slot_for_barcode', return_value=1), \
                 patch.object(bench, 'is_tape_loaded', return_value=True), \
                 patch.object(bench.runner, 'run', return_value=type('R', (), {'returncode': 0, 'stderr': '', 'stdout': '', 'error_message': '', 'timed_out': False})()), \
                 patch('backend.benchmark_hardware.verify_ltfs_device_release', return_value=(False, 'device_release', 'busy')) as rel, \
                 patch('os.makedirs'), \
                 patch('os.path.join', side_effect=lambda *a: orig_join(mnt, a[-1]) if len(a) == 2 and a[0] == '/mnt/ltfs/bench' else orig_join(*a)), \
                 patch('os.path.exists', side_effect=lambda p: p == target_file or (p in ('/tmp/fsafe_bench.dat', '/tmp/fsafe_readback.dat') and orig_exists(p))), \
                 patch.object(bench, 'run_command') as run_cmd:
                bench.benchmark_throughput(1)
                self.assertTrue(any('Refusing to overwrite' in r['details'] for r in bench.results))
                rel.assert_called_once()
                self.assertFalse(bench._release_verified)
                # Ensure run_full_benchmark does not invoke mtx unload when release failed
                bench._release_verified = True
                with patch('backend.benchmark_hardware.confirm_ltfs_ready', side_effect=RuntimeError('not ready')):
                    with self.assertRaisesRegex(RuntimeError, 'not ready'):
                        bench.run_full_benchmark(1)
                run_cmd.assert_not_called()
                bench.benchmark_throughput = lambda *_a, **_kw: None
                bench.run_full_benchmark(1)
                run_cmd.assert_not_called()

    def test_fault_latched_shutdown_cleanup_persisted_in_report(self):
        import json
        import tempfile
        from pathlib import Path
        from media import Physical
        from run import Run

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            out = root / 'fault_run'
            out.mkdir()
            (out / 'sources').mkdir()
            run = Run(out, {'TEST01L6': 1, 'TEST02L6': 2}, False, ['full'], 'dev')
            # Swap in a mocked Physical harness whose fault latches before shutdown cleanup
            phys = Physical.__new__(Physical)
            phys.base = out / 'mounts'
            phys.slots = {'TEST01L6': 1, 'TEST02L6': 2}
            phys.inventory = {'TEST01L6': 1, 'TEST02L6': 2}
            phys.fault = True
            phys.loaded = 'TEST01L6'
            phys.mounted = True
            phys.event = run.event
            phys.idle = lambda: None
            run.media = phys

            with patch.object(run, 'backup', side_effect=RuntimeError('simulated write failure')), \
                 patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                with self.assertRaisesRegex(RuntimeError, 'simulated write failure'):
                    run.run()

            rpt = json.loads((out / 'hardware_acceptance_report.json').read_text())
            self.assertEqual(rpt['tests']['full'], 'FAIL')
            self.assertEqual(rpt['error'], 'simulated write failure')
            self.assertEqual(rpt['shutdown_cleanup'], 'failed')
            self.assertIn('Supervised shutdown refused', rpt['cleanup_error'])
            ops = [e['operation'] for e in rpt['events']]
            self.assertIn('shutdown-cleanup-blocked', ops)
            self.assertIn('shutdown-cleanup-failed', ops)

    def test_historical_chain_11_catalogs_10_runs_and_bench_artifact(self):
        import hashlib
        import json
        import os
        import shutil
        import sqlite3
        import sys
        import tempfile
        import uuid
        from pathlib import Path
        import run as run_mod
        from run import Run, CASES

        repo_root = str(Path(__file__).resolve().parents[2])
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from backend.backup_engine import BackupEngine
        from backend.database import Database
        from devtools.acceptance.media import Media

        # Exact VM model:
        # - ee27704e-b: failed during first full backup leaving signed prior catalog 4463006b05644e34b05ad89bd05ecd14 (job_id=1)
        # - ee27704e-c: completed all 11 writer cases, failed recovery
        # - ee27704e-d: resumed ee27704e-c (no writer_results / linked_writer_run) and passed recovery
        # - ee27704e-e: resumes ee27704e-d expecting prior run 4463006b05644e34b05ad89bd05ecd14 + authorized bench_data.dat
        if not (shutil.which('zstd') and shutil.which('lz4') and shutil.which('gzip')):
            self.skipTest('zstd/lz4/gzip binaries required for full historical backup/recovery fixture')

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            writer_cases = [
                'preflight', 'full', 'incremental', 'gzip', 'zstd', 'lz4',
                'encrypted', 'combined', 'archive', 'cancel', 'span',
            ]
            slots = {'HDT041L6': 2, 'XA0005L6': 3}

            # 1. Writer root ee27704e-c runs full writer suite (10 catalogs across 9 runs, full has job_id=1)
            ee_c_dir = root / 'ee27704e-c'
            ee_c_dir.mkdir()
            (ee_c_dir / 'sources').mkdir()
            ee_c = Run(ee_c_dir, slots, False, writer_cases, 'dev-legacy')
            with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                ee_c.run()
            c_rpt = json.loads((ee_c_dir / 'hardware_acceptance_report.json').read_text())
            expected_writer_runs = dict(c_rpt['writer_run_ids'])
            self.assertEqual(set(expected_writer_runs), {c for c in writer_cases if c not in ('preflight', 'cancel')})
            # Model actual legacy VM ee27704e-c checkpoint (no writer_run_ids / job run_id)
            c_rpt.pop('writer_run_ids', None)
            for jrow in c_rpt.get('jobs', []):
                jrow.pop('run_id', None)
            c_rpt['tests']['recovery'] = 'FAIL'
            (ee_c_dir / 'hardware_acceptance_report.json').write_text(json.dumps(c_rpt))

            # 2. Failed prior writer ee27704e-b left signed prior full backup 4463006b05644e34b05ad89bd05ecd14 (job_id=1)
            ee_b_dir = root / 'ee27704e-b'
            ee_b_dir.mkdir()
            (ee_b_dir / 'hardware_acceptance_report.json').write_text(json.dumps({
                'run_id': 'ee27704e-b',
                'mode': 'directory rehearsal',
                'build': 'dev-legacy',
                'slots': slots,
                'inventory': slots,
                'tests': {**{k: 'UNVERIFIED' for k in CASES}, 'preflight': 'PASS', 'full': 'FAIL'},
            }))
            prior_src = root / 'prior_stage' / 'full'
            prior_src.mkdir(parents=True)
            prior_src.rmdir()
            run_mod.generate(prior_src)
            full_manifest = json.loads((ee_c_dir / 'full.manifest.json').read_text())
            self.assertEqual(run_mod.index(prior_src), full_manifest)

            prior_db_path = root / 'prior_writer.db'
            prior_db = Database(str(prior_db_path))
            prior_db.add_tape('HDT041L6', 2)
            os.environ.update(
                FOSSILSAFE_DATA_DIR=str(ee_c_dir / 'writer'),
                FOSSILSAFE_CONFIG_PATH=str(ee_c_dir / 'writer' / 'config.json'),
                FOSSILSAFE_STATE_PATH=str(ee_c_dir / 'writer' / 'state.json'),
            )
            prior_media = Media(ee_c_dir / 'mounts', slots, lambda *_: None)
            prior_media.readonly = False
            prior_engine = BackupEngine(prior_db, prior_media)
            prior_jid = prior_db.create_job(
                'prior-full',
                source_path=str(prior_src),
                tapes=['HDT041L6'],
                job_type='backup',
                verify=False,
                backup_mode='full',
                compression='none',
                encryption='none',
            )
            self.assertEqual(prior_jid, 1)
            fixed_uuid = uuid.UUID('4463006b05644e34b05ad89bd05ecd14')
            orig_uuid4 = uuid.uuid4
            with patch('backend.backup_engine.uuid.uuid4', side_effect=[fixed_uuid] + [orig_uuid4() for _ in range(10)]):
                prior_engine.start_backup_job(prior_jid)
            prior_db.close()

            # Confirm 11 catalogs exist across both tapes (10 runs total, two sharing job_id=1)
            cats = sorted((ee_c_dir / 'mounts' / 'HDT041L6' / 'FOSSILSAFE_CATALOGS').glob('*.json')) + \
                   sorted((ee_c_dir / 'mounts' / 'XA0005L6' / 'FOSSILSAFE_CATALOGS').glob('*.json'))
            self.assertEqual(len(cats), 11)
            full_run_ids = []
            for cp in cats:
                cdata = json.loads(cp.read_text())
                if cdata.get('backup_mode') == 'full' and str(cdata['sources'][0]).endswith('/full'):
                    full_run_ids.append(cdata['run_id'])
            self.assertEqual(len(full_run_ids), 2)
            current_full_run_id = next(rid for rid in full_run_ids if rid != '4463006b05644e34b05ad89bd05ecd14')

            # Place explicit benchmark artifact on XA0005L6 (matching actual VM)
            bench_bytes = b'BENCHMARK-UNCATALOGED-BYTES' * 32
            bench_sha = hashlib.sha256(bench_bytes).hexdigest()
            (ee_c_dir / 'mounts' / 'XA0005L6' / 'bench_data.dat').write_bytes(bench_bytes)

            # 3. Legacy checkpoint ee27704e-d resumed ee27704e-c and passed recovery WITHOUT writer_results/linked_writer_run
            legacy_d_tests = {k: 'UNVERIFIED' for k in CASES}
            legacy_d_tests['recovery'] = 'PASS'
            ee_d_dir = root / 'ee27704e-d'
            ee_d_dir.mkdir()
            (ee_d_dir / 'hardware_acceptance_report.json').write_text(json.dumps({
                'run_id': 'ee27704e-d',
                'mode': 'directory rehearsal',
                'build': 'dev-legacy',
                'slots': slots,
                'inventory': slots,
                'resume_source': 'ee27704e-c',
                'tests': legacy_d_tests,
            }))

            # 4. Legacy checkpoint without expected_writer_runs must fail closed
            ee_missing_map_dir = root / 'ee27704e-missing-map'
            ee_missing_map_dir.mkdir()
            (ee_missing_map_dir / 'sources').mkdir()
            ee_missing_map = Run(
                ee_missing_map_dir,
                slots,
                False,
                ['recovery'],
                'dev-remediated',
                expected_source_build='dev-legacy',
            )
            with self.assertRaisesRegex(RuntimeError, 'Legacy writer checkpoint ee27704e-c lacks writer_run_ids'):
                ee_missing_map.resume_recovery(ee_d_dir)
            ee_missing_map.db.close()

            # 5. Consolidated ee27704e-e resumes ee27704e-d with explicit expected_writer_runs mapping
            xa_permit = {'XA0005L6': [{'path': 'bench_data.dat', 'size': len(bench_bytes), 'sha256': bench_sha, 'hash_policy': 'sha256'}]}
            ee_e_dir = root / 'ee27704e-e'
            ee_e_dir.mkdir()
            (ee_e_dir / 'sources').mkdir()
            ee_e = Run(
                ee_e_dir,
                slots,
                False,
                ['recovery', 'negative'],
                'dev-remediated',
                allowed_preexisting=xa_permit,
                expected_source_build='dev-legacy',
                expected_prior_runs=['4463006b05644e34b05ad89bd05ecd14'],
                expected_writer_runs=expected_writer_runs,
            )
            ee_e.resume_recovery(ee_d_dir)
            with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                ee_e.run()

            e_rpt = json.loads((ee_e_dir / 'hardware_acceptance_report.json').read_text())
            self.assertEqual(e_rpt['linked_writer_run'], str(ee_c_dir.resolve()))
            self.assertEqual(e_rpt['recovery_chain'], ['ee27704e-c', 'ee27704e-d', 'ee27704e-e'])
            self.assertEqual(len(e_rpt['writer_results']), 11)
            self.assertEqual(e_rpt['writer_run_ids'], expected_writer_runs)
            self.assertEqual(e_rpt['writer_run_ids_source'], 'authorized_legacy_mapping')
            self.assertEqual(e_rpt['tests']['recovery'], 'PASS')
            self.assertEqual(e_rpt['tests']['negative'], 'PASS')
            self.assertEqual(len(e_rpt['prior_verified_runs']), 1)
            self.assertEqual(e_rpt['prior_verified_runs'][0]['run_id'], '4463006b05644e34b05ad89bd05ecd14')
            self.assertTrue(e_rpt['prior_verified_runs'][0]['matches_current_manifest'])

            # bench_data.dat stays unverified on XA0005L6 in VerificationService output and recorded under unverified_artifacts
            v_hdt = json.loads((ee_e_dir / 'verify-HDT041L6.json').read_text())
            self.assertEqual(v_hdt['files_unverified'], 0)
            v_xa = json.loads((ee_e_dir / 'verify-XA0005L6.json').read_text())
            self.assertEqual(v_xa['files_unverified'], 1)
            self.assertEqual(v_xa['failure_details'][0]['reason'], 'uncataloged_file')
            self.assertEqual(v_xa['failure_details'][0]['file'], 'bench_data.dat')
            self.assertEqual(e_rpt['unverified_artifacts'][0]['volume'], 'XA0005L6')
            self.assertEqual(e_rpt['unverified_artifacts'][0]['path'], 'bench_data.dat')
            self.assertEqual(e_rpt['unverified_artifacts'][0]['status'], 'unverified')

            # All 10 runs restored cleanly to non-truncated full-run-ID directories (both identical full runs intact)
            self.assertEqual(len(e_rpt['comparisons']), 10)
            restored_dirs = sorted(p.name for p in (ee_e_dir / 'restored').iterdir() if p.is_dir())
            self.assertEqual(len(restored_dirs), 10)
            self.assertIn('recovered-full-4463006b05644e34b05ad89bd05ecd14', restored_dirs)
            self.assertIn(f'recovered-full-{current_full_run_id}', restored_dirs)
            self.assertEqual(
                run_mod.index(ee_e_dir / 'restored' / 'recovered-full-4463006b05644e34b05ad89bd05ecd14'),
                full_manifest,
            )
            self.assertEqual(
                run_mod.index(ee_e_dir / 'restored' / f'recovered-full-{current_full_run_id}'),
                full_manifest,
            )

            # Zero FK violations and both job_id=1 full runs imported distinctly
            conn = sqlite3.connect(str(ee_e_dir / 'reader' / 'recovered.db'))
            try:
                self.assertEqual(conn.execute('PRAGMA foreign_key_check').fetchall(), [])
                self.assertEqual(conn.execute('PRAGMA integrity_check').fetchone()[0], 'ok')
                job1_rows = conn.execute("SELECT id, imported_run_id FROM jobs WHERE source_job_id = 1 AND is_imported = 1").fetchall()
                self.assertGreaterEqual(len(job1_rows), 2)
                self.assertEqual(conn.execute('SELECT COUNT(DISTINCT catalog_run) FROM archived_files').fetchone()[0], 10)
            finally:
                conn.close()

            # Substituted, duplicate-unapproved, extra-missing, or missing-current identical runs all fail
            for bad_label, bad_prior, expected_err in [
                ('wrong-prior', ['00000000000000000000000000000000'], 'Prior verified run mismatch'),
                ('dup-unapproved', [], r'Unexpected verified run\(s\) on media'),
                ('extra-missing', ['4463006b05644e34b05ad89bd05ecd14', '11111111111111111111111111111111'], 'Prior verified run mismatch'),
            ]:
                bad_dir = root / f'ee27704e-{bad_label}'
                bad_dir.mkdir()
                (bad_dir / 'sources').mkdir()
                bad_run = Run(
                    bad_dir,
                    slots,
                    False,
                    ['recovery'],
                    'dev-remediated',
                    allowed_preexisting=xa_permit,
                    expected_source_build='dev-legacy',
                    expected_prior_runs=bad_prior,
                    expected_writer_runs=expected_writer_runs,
                )
                bad_run.resume_recovery(ee_d_dir)
                with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                    with self.assertRaisesRegex(RuntimeError, expected_err):
                        bad_run.run()

            # Regression proof: replacing current signed gzip catalog run_id with a new UUID
            # while re-signing with the test key and preserving identical file contents MUST FAIL BEFORE restoring.
            from backend.catalog_security import sign_catalog
            gzip_cat_path = next(
                cp for cp in cats if json.loads(cp.read_text()).get('run_id') == expected_writer_runs['gzip']
            )
            # Keep the test index internally consistent so the independent
            # writer-run checks are reached even after metadata verification.
            def resign_test_index(tape):
                idx = tape / 'FOSSILSAFE_CATALOG_INDEX.json'
                original = idx.read_bytes()
                data = json.loads(original)
                data.pop('security')
                data['catalogs'] = [entry for entry in data['catalogs']
                                    if (tape / 'FOSSILSAFE_CATALOGS' / entry['filename']).exists()]
                for entry in data['catalogs']:
                    path = tape / 'FOSSILSAFE_CATALOGS' / entry['filename']
                    entry['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
                with patch.dict(os.environ, {'FOSSILSAFE_DATA_DIR': str(ee_c_dir / 'writer')}):
                    idx.write_text(json.dumps(sign_catalog(data)))
                return idx, original

            orig_gzip_bytes = gzip_cat_path.read_bytes()
            fake_gzip_uid = uuid.uuid4().hex
            sub_payload = json.loads(orig_gzip_bytes.decode('utf-8'))
            sub_payload.pop('security', None)
            sub_payload['run_id'] = fake_gzip_uid
            prev_data_dir = os.environ.get('FOSSILSAFE_DATA_DIR')
            os.environ['FOSSILSAFE_DATA_DIR'] = str(ee_c_dir / 'writer')
            try:
                resigned_gzip = sign_catalog(sub_payload)
            finally:
                if prev_data_dir is None:
                    os.environ.pop('FOSSILSAFE_DATA_DIR', None)
                else:
                    os.environ['FOSSILSAFE_DATA_DIR'] = prev_data_dir
            try:
                gzip_cat_path.write_text(json.dumps(resigned_gzip))
                idx, original_index = resign_test_index(gzip_cat_path.parent.parent)
                sub_dir = root / 'ee27704e-sub-gzip'
                sub_dir.mkdir()
                (sub_dir / 'sources').mkdir()
                sub_run = Run(
                    sub_dir,
                    slots,
                    False,
                    ['recovery'],
                    'dev-remediated',
                    allowed_preexisting=xa_permit,
                    expected_source_build='dev-legacy',
                    expected_prior_runs=['4463006b05644e34b05ad89bd05ecd14'],
                    expected_writer_runs=expected_writer_runs,
                )
                sub_run.resume_recovery(ee_d_dir)
                with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                    with self.assertRaisesRegex(
                        RuntimeError,
                        rf"Writer run identity mismatch: missing \['gzip'\], unexpected \['gzip:{fake_gzip_uid}'\]",
                    ):
                        sub_run.run()
                self.assertFalse((sub_dir / 'restored').exists() and any((sub_dir / 'restored').iterdir()))
            finally:
                gzip_cat_path.write_bytes(orig_gzip_bytes)
                idx.write_bytes(original_index)

            # Missing current writer full catalog fails even when identical-content prior full 4463006b... is present
            current_full_cat = next(
                cp for cp in cats if json.loads(cp.read_text()).get('run_id') == current_full_run_id
            )
            current_inc_cat = next(
                cp for cp in cats if json.loads(cp.read_text()).get('backup_mode') == 'incremental'
            )
            stash_root = root / 'stashed_miss_cur'
            stash_root.mkdir()
            moved_pairs = []
            try:
                for cp in (current_full_cat, current_inc_cat):
                    cdata = json.loads(cp.read_text())
                    tape_root = ee_c_dir / 'mounts' / cdata['tape_barcode']
                    for item in cdata.get('files', []):
                        rel_tp = item.get('file_path_on_tape')
                        if rel_tp and (tape_root / rel_tp).exists():
                            src_f = tape_root / rel_tp
                            dst_f = stash_root / cdata['tape_barcode'] / rel_tp
                            dst_f.parent.mkdir(parents=True, exist_ok=True)
                            shutil.move(str(src_f), str(dst_f))
                            moved_pairs.append((src_f, dst_f))
                    dst_cat = stash_root / cp.name
                    shutil.move(str(cp), str(dst_cat))
                    moved_pairs.append((cp, dst_cat))
                indexes = [resign_test_index(t) for t in {current_full_cat.parent.parent, current_inc_cat.parent.parent}]
                miss_cur_dir = root / 'ee27704e-miss-cur'
                miss_cur_dir.mkdir()
                (miss_cur_dir / 'sources').mkdir()
                miss_cur = Run(
                    miss_cur_dir,
                    slots,
                    False,
                    ['recovery'],
                    'dev-remediated',
                    allowed_preexisting=xa_permit,
                    expected_source_build='dev-legacy',
                    expected_prior_runs=['4463006b05644e34b05ad89bd05ecd14'],
                    expected_writer_runs=expected_writer_runs,
                )
                miss_cur.resume_recovery(ee_d_dir)
                miss_cur.snapshots.pop('incremental', None)
                miss_cur.writer_run_ids.pop('incremental', None)
                with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                    with self.assertRaisesRegex(RuntimeError, r"Missing expected writer backup runs: \['full'\]"):
                        miss_cur.run()
            finally:
                for idx, original_index in indexes:
                    idx.write_bytes(original_index)
                for orig_p, stash_p in reversed(moved_pairs):
                    if stash_p.exists():
                        orig_p.parent.mkdir(parents=True, exist_ok=True)
                        shutil.move(str(stash_p), str(orig_p))

            # Proof: permissive decoder accepting corrupted/truncated payloads MUST FAIL negative()
            ee_perm_dir = root / 'ee27704e-perm'
            ee_perm_dir.mkdir()
            (ee_perm_dir / 'sources').mkdir()
            ee_perm = Run(
                ee_perm_dir,
                slots,
                False,
                ['recovery', 'negative'],
                'dev-remediated',
                allowed_preexisting=xa_permit,
                expected_source_build='dev-legacy',
                expected_prior_runs=['4463006b05644e34b05ad89bd05ecd14'],
                expected_writer_runs=expected_writer_runs,
            )
            ee_perm.resume_recovery(ee_d_dir)
            with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                ee_perm.recover()
                with patch.object(run_mod, 'independent_decode', return_value=b'forged-plaintext'):
                    with self.assertRaisesRegex(RuntimeError, 'Payload bit-flip was not rejected'):
                        ee_perm.negative()

                # Also verify if bit-flip rejects but truncation is accepted by permissive decoder, truncation fails!
                orig_decode = run_mod.independent_decode
                def _accept_truncation(p, cat, pw):
                    if p.name == 'truncated.fslto':
                        return b'forged-trunc'
                    return orig_decode(p, cat, pw)
                with patch.object(run_mod, 'independent_decode', side_effect=_accept_truncation):
                    with self.assertRaisesRegex(RuntimeError, 'Payload truncation was not rejected'):
                        ee_perm.negative()
            if ee_perm.db:
                ee_perm.db.close()

            # Hop tampering checks: symlinked checkpoint file, conflicting intermediate manifest, unattested hop build switch
            (ee_d_dir / 'full.manifest.json').write_text('{"tampered": true}')
            ee_tamper_dir = root / 'ee27704e-tamper'
            ee_tamper_dir.mkdir()
            (ee_tamper_dir / 'sources').mkdir()
            ee_tamper = Run(ee_tamper_dir, slots, False, ['recovery'], 'dev-remediated', expected_source_build='dev-legacy', expected_writer_runs=expected_writer_runs)
            with self.assertRaisesRegex(RuntimeError, 'Conflicting full.manifest.json'):
                ee_tamper.resume_recovery(ee_d_dir)
            ee_tamper.db.close()
            (ee_d_dir / 'full.manifest.json').unlink()

            # Symlinked intermediate artifact fails
            (ee_d_dir / 'test.pass').symlink_to(ee_c_dir / 'test.pass')
            ee_sym_dir = root / 'ee27704e-sym'
            ee_sym_dir.mkdir()
            (ee_sym_dir / 'sources').mkdir()
            ee_sym = Run(ee_sym_dir, slots, False, ['recovery'], 'dev-remediated', expected_source_build='dev-legacy', expected_writer_runs=expected_writer_runs)
            with self.assertRaisesRegex(RuntimeError, 'Symlink checkpoint artifact disallowed'):
                ee_sym.resume_recovery(ee_d_dir)
            ee_sym.db.close()
            (ee_d_dir / 'test.pass').unlink()

            # Reject resume back to ee27704e-b directly (failed writer run cannot authorize recovery)
            ee_bad_root_dir = root / 'ee27704e-bad-root'
            ee_bad_root_dir.mkdir()
            (ee_bad_root_dir / 'sources').mkdir()
            ee_bad_root = Run(ee_bad_root_dir, slots, False, ['recovery'], 'dev-legacy')
            with self.assertRaisesRegex(RuntimeError, 'Incomplete or failed writer checkpoint'):
                ee_bad_root.resume_recovery(ee_b_dir)
            ee_bad_root.db.close()

            # Adding unauthorized uncatalogued file on tape must fail recover() closed
            (ee_c_dir / 'mounts' / 'XA0005L6' / 'rogue.bin').write_bytes(b'rogue')
            ee_f_dir = root / 'ee27704e-f'
            ee_f_dir.mkdir()
            (ee_f_dir / 'sources').mkdir()
            ee_f = Run(
                ee_f_dir,
                slots,
                False,
                ['recovery'],
                'dev-remediated',
                allowed_preexisting=xa_permit,
                expected_source_build='dev-legacy',
                expected_prior_runs=['4463006b05644e34b05ad89bd05ecd14'],
                expected_writer_runs=expected_writer_runs,
            )
            ee_f.resume_recovery(ee_d_dir)
            with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                with self.assertRaisesRegex(RuntimeError, 'Unauthorized uncatalogued file'):
                    ee_f.run()

    def test_historical_different_content_prior_run_and_unexpected_rejection(self):
        import json
        import os
        import sys
        import tempfile
        import uuid
        from pathlib import Path
        from run import Run

        repo_root = str(Path(__file__).resolve().parents[2])
        if repo_root not in sys.path:
            sys.path.insert(0, repo_root)
        from backend.backup_engine import BackupEngine
        from backend.database import Database
        from devtools.acceptance.media import Media

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            slots = {'HDT041L6': 2, 'XA0005L6': 3}
            writer_dir = root / 'writer-run'
            writer_dir.mkdir()
            (writer_dir / 'sources').mkdir()
            writer = Run(
                writer_dir,
                slots,
                False,
                ['preflight', 'full', 'incremental', 'gzip', 'zstd', 'lz4', 'encrypted', 'combined', 'archive', 'cancel', 'span'],
                'dev-remediated',
            )
            with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                writer.run()

            prior_src = root / 'prior_stage' / 'full'
            prior_src.mkdir(parents=True)
            prior_bytes = b'Different-content historical full backup payload\n' * 12
            (prior_src / 'legacy-baseline.bin').write_bytes(prior_bytes)

            prior_db = Database(str(root / 'prior_diff.db'))
            try:
                prior_db.add_tape('HDT041L6', 2)
                os.environ.update(
                    FOSSILSAFE_DATA_DIR=str(writer_dir / 'writer'),
                    FOSSILSAFE_CONFIG_PATH=str(writer_dir / 'writer' / 'config.json'),
                    FOSSILSAFE_STATE_PATH=str(writer_dir / 'writer' / 'state.json'),
                )
                prior_media = Media(writer_dir / 'mounts', slots, lambda *_: None)
                prior_media.readonly = False
                prior_engine = BackupEngine(prior_db, prior_media)
                pjid = prior_db.create_job(
                    'prior-diff-full',
                    source_path=str(prior_src),
                    tapes=['HDT041L6'],
                    job_type='backup',
                    verify=False,
                    backup_mode='full',
                    compression='none',
                    encryption='none',
                )
                fixed_uuid = uuid.UUID('4463006b05644e34b05ad89bd05ecd14')
                orig_uuid4 = uuid.uuid4
                with patch('backend.backup_engine.uuid.uuid4', side_effect=[fixed_uuid] + [orig_uuid4() for _ in range(10)]):
                    prior_engine.start_backup_job(pjid)
            finally:
                prior_db.close()

            # Validated different-content prior run passes when expected_prior_runs explicitly includes it
            ok_dir = root / 'recover-diff-ok'
            ok_dir.mkdir()
            (ok_dir / 'sources').mkdir()
            ok_run = Run(
                ok_dir,
                slots,
                False,
                ['recovery'],
                'dev-remediated',
                expected_prior_runs=['4463006b05644e34b05ad89bd05ecd14'],
            )
            ok_run.resume_recovery(writer_dir)
            with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                ok_run.run()
            rpt = json.loads((ok_dir / 'hardware_acceptance_report.json').read_text())
            w_rpt = json.loads((writer_dir / 'hardware_acceptance_report.json').read_text())
            self.assertEqual(set(w_rpt['writer_run_ids']), {'full', 'incremental', 'gzip', 'zstd', 'lz4', 'encrypted', 'combined', 'archive', 'span'})
            self.assertEqual(rpt['writer_run_ids'], w_rpt['writer_run_ids'])
            self.assertEqual(rpt['tests']['recovery'], 'PASS')
            self.assertEqual(rpt['prior_verified_runs'][0]['run_id'], '4463006b05644e34b05ad89bd05ecd14')
            self.assertFalse(rpt['prior_verified_runs'][0]['matches_current_manifest'])
            self.assertEqual(
                (ok_dir / 'restored' / 'recovered-full-4463006b05644e34b05ad89bd05ecd14' / 'legacy-baseline.bin').read_bytes(),
                prior_bytes,
            )

            # Empty or substituted expected_prior_runs rejects unexpected / mismatched prior runs
            for bad_label, bad_prior, expected_err in [
                ('unapproved', [], r'Unexpected verified run\(s\) on media'),
                ('substituted', ['00000000000000000000000000000000'], 'Prior verified run mismatch'),
            ]:
                bad_dir = root / f'recover-diff-{bad_label}'
                bad_dir.mkdir()
                (bad_dir / 'sources').mkdir()
                bad_run = Run(
                    bad_dir,
                    slots,
                    False,
                    ['recovery'],
                    'dev-remediated',
                    expected_prior_runs=bad_prior,
                )
                bad_run.resume_recovery(writer_dir)
                with patch('shutil.disk_usage', return_value=type('D', (), {'free': 10 * 1024 ** 3})()):
                    with self.assertRaisesRegex(RuntimeError, expected_err):
                        bad_run.run()


if __name__ == '__main__':
    unittest.main()
