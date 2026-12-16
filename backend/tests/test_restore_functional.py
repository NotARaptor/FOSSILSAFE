import pytest
import os
import shutil
import time
import hashlib
from unittest.mock import MagicMock, patch
from backend.database import Database
from backend.tape.vtl import VirtualTapeController
from backend.backup_engine import BackupEngine

# Re-use similar setup to E2E but strictly for restore logic
@pytest.fixture
def restore_env():
    data_dir = "/tmp/restore_test_data"
    vtl_root = "/tmp/restore_test_vtl"
    source_root = "/tmp/restore_test_source"
    restore_dest = "/tmp/restore_test_dest"

    for path in [data_dir, vtl_root, source_root, restore_dest]:
        if os.path.exists(path):
            shutil.rmtree(path)
        os.makedirs(path)

    # Create dummy file
    with open(os.path.join(source_root, "dataset.bin"), "wb") as f:
        f.write(os.urandom(1024 * 1024)) # 1MB

    os.environ['FOSSILSAFE_DATA_DIR'] = data_dir
    os.environ['VTL_ROOT'] = vtl_root
    
    yield {
        'data_dir': data_dir,
        'vtl_root': vtl_root,
        'source_root': source_root,
        'restore_dest': restore_dest,
        'db_path': os.path.join(data_dir, "lto.db")
    }

    # Cleanup
    # for path in [data_dir, vtl_root, source_root, restore_dest]:
    #     if os.path.exists(path):
    #         shutil.rmtree(path)

class MockSocketIO:
    def emit(self, event, data, **kwargs):
        print(f"SocketIO: {event} {data}")

class MockSmbClient:
    def __init__(self):
        pass

    def _normalize_path(self, path):
        if not path:
            return path
        if path.startswith('smb://'):
            path = path.replace('smb://', '//', 1)
        return path.rstrip('/')

    def mount_share(self, share_path=None, share=None, **kwargs):
        target = share_path or share or ''
        return target if not target.startswith('//') else "/tmp/mock_mount"

    def unmount_share(self, *args, **kwargs):
        pass

    def list_files(self, share_path, **kwargs):
        results = []
        for root, dirs, files in os.walk(share_path):
            for name in files:
                full = os.path.join(root, name)
                results.append({
                    'name': name,
                    'path': os.path.relpath(full, share_path),
                    'size': os.path.getsize(full),
                    'mtime': os.path.getmtime(full),
                    'is_dir': False
                })
        return results

    def download_file(self, share_path, username=None, password=None,
                      remote_file=None, local_file=None, domain=None, **kwargs):
        src = os.path.join(share_path, remote_file)
        if not os.path.exists(src):
            return False
        shutil.copy2(src, local_file)
        return True

@pytest.fixture
def mock_config(restore_env):
    with patch('backend.backup_engine.get_data_dir') as mock_get:
        mock_get.return_value = restore_env['data_dir']
        # Also patch config_store in case other modules use it directly
        with patch('backend.config_store.get_data_dir') as mock_get_store:
            mock_get_store.return_value = restore_env['data_dir']
            yield

def test_restore_integrity(restore_env, mock_config):
    print("\n=== Testing Restore Integrity ===")
    vtl = VirtualTapeController() # Moved up so patches are active? No, fixture is active.
    
    # Reload components if needed, but patch handles it.
    
    db = Database(restore_env['db_path'])
    vtl = VirtualTapeController()
    vtl.initialize()
    
    # Setup Tape
    inventory = vtl.scan_barcodes()
    tape = next(i for i in inventory if i['type'] == 'slot')
    barcode = tape['barcode']
    
    vtl.load_tape(barcode, 0)
    vtl.format_tape(0, label="RESTORE01")
    vtl.unload_tape(0)
    
    db.add_tape(barcode, slot=0)
    
    # Run Backup
    source_mgr = MagicMock()
    source_mgr.get_source.return_value = {
        'id': 'src1', 'source_type': 'smb', 'source_path': restore_env['source_root']
    }
    
    engine = BackupEngine(db, vtl, MockSmbClient(), MockSocketIO(), source_mgr)
    
    job_id = db.create_job(
        name="Restore Test Job",
        source_id="src1",
        backup_mode="full",
        tapes=[barcode]
    )
    engine.start_backup_job(job_id)
    
    # Verify Backup
    job = db.get_job(job_id)
    assert job['status'] == 'completed'
    
    # Prepare Restore
    print("Starting Restore...")
    restore_id = db.create_restore_job([
        {'path': 'dataset.bin', 'source_id': 'src1'} # simplified logic for this test?
                                                     # verify_file logic might need job_id?
    ], restore_env['restore_dest'])
    
    # But wait, create_restore_job signature?
    # db.create_restore_job(files: List[Dict], destination: str)
    # File dict usually needs 'file_path', 'job_id' (to find it).
    
    # Let's find the file in DB
    files = db.search_files("dataset.bin")
    assert len(files) > 0
    target_file = files[0]
    
    restore_file_entry = {
         'file_path': target_file['file_path'], # relative path in archive
         'job_id': target_file['job_id']
    }
    
    # db.create_restore_job takes list of files.
    # Implementation of create_restore_job expects:
    # files: [{'path': str, 'tape_barcode': str, 'start_block': int, ...?}]
    # Let's check Database.create_restore_job signature briefly or assume dict passed is stored JSON.
    
    # Actually Database.create_restore_job checks nothing, just stores JSON.
    # But backup_engine.restore uses it.
    
    # We should pass what the UI passes.
    # UI passes: path, size, modification_time, tape_barcode, etc.
    
    restore_payload = [{
        'file_path': target_file['file_path_on_tape'], # Use file_path matching backend expectation
        'file_path_on_tape': target_file['file_path_on_tape'],
        'tape_barcode': target_file['tape_barcode'],
        'start_block': target_file['tape_position'] or 0,
        'file_size': target_file['file_size']
    }]
    
    restore_id = db.create_restore_job(restore_payload, restore_env['restore_dest'])
    
    # Execute Restore
    engine.start_restore_job(restore_id)
    
    # Verify
    restore_job = db.get_restore_job(restore_id)
    assert restore_job['status'] == 'completed', f"Restore failed: {restore_job.get('error')}"
    
    restored_path = os.path.join(restore_env['restore_dest'], "dataset.bin")
    assert os.path.exists(restored_path), "Restored file not found"
    
    # Compare Checksums
    def get_md5(p):
        v = hashlib.md5()
        with open(p, 'rb') as f:
            v.update(f.read())
        return v.hexdigest()
        
    orig_md5 = get_md5(os.path.join(restore_env['source_root'], "dataset.bin"))
    rest_md5 = get_md5(restored_path)
    
    assert orig_md5 == rest_md5, "Checksum mismatch"
    print("✅ Restore Integrity Verified")


def test_restore_versions_case_conflict_simulation_and_partial_errors(restore_env, mock_config):
    db = Database(restore_env['db_path'])
    vtl = VirtualTapeController()
    vtl.initialize()
    inventory = vtl.scan_barcodes()
    slot_barcodes = [i['barcode'] for i in inventory if i['type'] == 'slot']
    barcode = slot_barcodes[0]
    barcode2 = slot_barcodes[1]

    vtl.load_tape(barcode, 0)
    vtl.format_tape(0, label="RESTORE02")
    vtl.unload_tape(0)
    db.add_tape(barcode, slot=0)

    vtl.load_tape(barcode2, 0)
    vtl.format_tape(0, label="RESTORE03")
    vtl.unload_tape(0)
    db.add_tape(barcode2, slot=1)

    source_mgr = MagicMock()
    source_mgr.get_source.return_value = {
        'id': 'src1', 'source_type': 'smb', 'source_path': restore_env['source_root']
    }
    engine = BackupEngine(db, vtl, MockSmbClient(), MockSocketIO(), source_mgr)

    case_dir = os.path.join(restore_env['source_root'], "CaseDir", "SubTree")
    os.makedirs(case_dir, exist_ok=True)
    versioned_src = os.path.join(case_dir, "Report.txt")

    # Version 1 backup onto tape 1
    with open(versioned_src, "wb") as f:
        f.write(b"version-one-payload")
    j1 = db.create_job("V1 Backup", source_id="src1", backup_mode="full", tapes=[barcode])
    engine.start_backup_job(j1)
    assert db.get_job(j1)['status'] == 'completed'

    # Version 2 backup of identical relative path with updated payload onto tape 2
    with open(versioned_src, "wb") as f:
        f.write(b"version-two-payload")
    j2 = db.create_job("V2 Backup", source_id="src1", backup_mode="full", tapes=[barcode2])
    engine.start_backup_job(j2)
    assert db.get_job(j2)['status'] == 'completed'

    matches = db.search_files("Report.txt")
    assert len(matches) >= 2
    ids = {m['id'] for m in matches}
    assert len(ids) >= 2
    first_match = next(m for m in matches if m['job_id'] == j1)
    second_match = next(m for m in matches if m['job_id'] == j2)
    assert first_match['id'] != second_match['id']
    assert first_match['checksum'] != second_match['checksum']

    # Simulation mode performs zero writes
    sim_dest = os.path.join(restore_env['restore_dest'], "SimTarget")
    os.makedirs(sim_dest, exist_ok=True)
    sim_id = db.create_restore_job([{
        'id': first_match['id'],
        'file_path': first_match['file_path_on_tape'],
        'file_path_on_tape': first_match['file_path_on_tape'],
        'tape_barcode': first_match['tape_barcode'],
        'file_size': first_match['file_size'],
        'checksum': first_match['checksum'],
    }], sim_dest, metadata={'simulation_mode': True, 'allow_overwrite': False})
    engine.start_restore_job(sim_id)
    assert db.get_restore_job(sim_id)['status'] == 'completed'
    assert os.listdir(sim_dest) == []

    # Preserve case + conflict policy overwrite=False preserves existing file and fails safely
    case_dest = os.path.join(restore_env['restore_dest'], "MixedCaseOut")
    existing_target = os.path.join(case_dest, "CaseDir", "SubTree", "Report.txt")
    os.makedirs(os.path.dirname(existing_target), exist_ok=True)
    with open(existing_target, "wb") as f:
        f.write(b"do-not-clobber")

    preserve_id = db.create_restore_job([{
        'id': first_match['id'],
        'file_path': first_match['file_path_on_tape'],
        'file_path_on_tape': first_match['file_path_on_tape'],
        'tape_barcode': first_match['tape_barcode'],
        'file_size': first_match['file_size'],
        'checksum': first_match['checksum'],
    }], case_dest, metadata={'allow_overwrite': False, 'simulation_mode': False})
    engine.start_restore_job(preserve_id)
    preserve_job = db.get_restore_job(preserve_id)
    assert preserve_job['status'] != 'completed'
    with open(existing_target, "rb") as f:
        assert f.read() == b"do-not-clobber"

    # Conflict policy overwrite=True replaces existing file with exact version content & SHA-256
    overwrite_id = db.create_restore_job([{
        'id': first_match['id'],
        'file_path': first_match['file_path_on_tape'],
        'file_path_on_tape': first_match['file_path_on_tape'],
        'tape_barcode': first_match['tape_barcode'],
        'file_size': first_match['file_size'],
        'checksum': first_match['checksum'],
    }], case_dest, metadata={'allow_overwrite': True, 'simulation_mode': False})
    engine.start_restore_job(overwrite_id)
    assert db.get_restore_job(overwrite_id)['status'] == 'completed'
    with open(existing_target, "rb") as f:
        data = f.read()
    assert data == b"version-one-payload"
    assert hashlib.sha256(data).hexdigest() == hashlib.sha256(b"version-one-payload").hexdigest()

    # Restoring version 2 by its tape/file record produces version-two payload cleanly
    v2_dest = os.path.join(restore_env['restore_dest'], "V2Out")
    v2_id = db.create_restore_job([{
        'id': second_match['id'],
        'file_path': second_match['file_path_on_tape'],
        'file_path_on_tape': second_match['file_path_on_tape'],
        'tape_barcode': second_match['tape_barcode'],
        'file_size': second_match['file_size'],
        'checksum': second_match['checksum'],
    }], v2_dest, metadata={'allow_overwrite': False, 'simulation_mode': False})
    engine.start_restore_job(v2_id)
    assert db.get_restore_job(v2_id)['status'] == 'completed'
    v2_restored = os.path.join(v2_dest, "CaseDir", "SubTree", "Report.txt")
    with open(v2_restored, "rb") as f:
        v2_data = f.read()
    assert v2_data == b"version-two-payload"
    assert hashlib.sha256(v2_data).hexdigest() == hashlib.sha256(b"version-two-payload").hexdigest()

    # Partial failure (one good file + one missing file) cannot report 'completed'
    partial_dest = os.path.join(restore_env['restore_dest'], "PartialOut")
    os.makedirs(partial_dest, exist_ok=True)
    partial_id = db.create_restore_job([
        {
            'id': first_match['id'],
            'file_path': first_match['file_path_on_tape'],
            'file_path_on_tape': first_match['file_path_on_tape'],
            'tape_barcode': first_match['tape_barcode'],
            'file_size': first_match['file_size'],
            'checksum': first_match['checksum'],
        },
        {
            'file_path': 'nonexistent/missing.bin',
            'file_path_on_tape': 'nonexistent/missing.bin',
            'tape_barcode': barcode,
            'file_size': 128,
        },
    ], partial_dest, metadata={'allow_overwrite': True, 'simulation_mode': False})
    engine.start_restore_job(partial_id)
    partial_job = db.get_restore_job(partial_id)
    assert partial_job['status'] in ('completed_with_errors', 'failed')
    assert partial_job['status'] != 'completed'
    db.close()
