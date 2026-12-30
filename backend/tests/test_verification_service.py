"""
Tests for VerificationService
"""
import pytest
from unittest.mock import Mock, MagicMock, patch
from backend.services.verification_service import VerificationService


@pytest.fixture
def mock_db():
    db = Mock()
    db.update_job_status = Mock()
    db.add_verification_report = Mock(return_value=1)
    db.get_files_by_tape = Mock(return_value=[
        {
            'file_path': '/source/file1.txt',
            'file_path_on_tape': 'file1.txt',
            'file_size': 1024,
            'checksum': 'abc123'
        }
    ])
    return db


@pytest.fixture
def mock_tape_controller():
    tc = Mock()
    tc.load_tape = Mock()
    tc.mount_ltfs = Mock(return_value='/mnt/tape')
    tc.unmount_ltfs = Mock()
    tc.unload_tape = Mock()
    return tc


@pytest.fixture
def service(mock_db, mock_tape_controller):
    return VerificationService(mock_db, mock_tape_controller, socketio=None)


def test_verify_single_tape_success(service, mock_db, mock_tape_controller, tmp_path):
    import hashlib
    mock_tape_controller.mount_ltfs.return_value = str(tmp_path)
    (tmp_path / 'file1.txt').write_bytes(bytes(1024))
    mock_db.get_files_by_tape.return_value[0]['checksum'] = hashlib.sha256(bytes(1024)).hexdigest()
    report = service._verify_single_tape(1, 'TAPE001')

    assert report['tape_barcode'] == 'TAPE001'
    assert report['files_checked'] == 1
    assert report['files_verified'] == 1
    assert report['files_unverified'] == 0
    assert report['files_missing'] == 0
    assert report['files_failed'] == 0
    assert report['bytes_checked'] == 1024
    mock_tape_controller.load_tape.assert_called_once_with('TAPE001', 0)
    mock_tape_controller.mount_ltfs.assert_called_once()
    mock_tape_controller.unmount_ltfs.assert_called_once()
    mock_tape_controller.unload_tape.assert_called_once()


def test_verify_single_tape_checksum_mismatch(service, mock_db, mock_tape_controller, tmp_path):
    import hashlib
    mock_tape_controller.mount_ltfs.return_value = str(tmp_path)
    (tmp_path / 'file1.txt').write_bytes(bytes(1024))
    mock_db.get_files_by_tape.return_value[0]['checksum'] = hashlib.sha256(bytes(1023)).hexdigest()
    report = service._verify_single_tape(1, 'TAPE001')

    assert report['files_checked'] == 1
    assert report['files_verified'] == 0
    assert report['files_failed'] == 1
    assert report['failure_details'][0]['reason'] == 'checksum_mismatch'


def test_execute_verification_multiple_tapes(service, mock_db, mock_tape_controller):
    """Test verification of multiple tapes."""
    with patch.object(service, '_verify_single_tape', return_value={
        'tape_barcode': 'TAPE001',
        'files_checked': 10,
        'files_verified': 10,
        'files_unverified': 0,
        'files_missing': 0,
        'files_failed': 0,
        'bytes_checked': 10240,
        'duration_seconds': 5,
        'failure_details': []
    }):
        service._execute_verification(1, ['TAPE001', 'TAPE002'])
    
    mock_db.update_job_status.assert_called()
    assert mock_db.update_job_status.call_args.args[:2] == (1, 'completed')
    assert mock_db.add_verification_report.call_count == 2


def test_verify_single_tape_decrypts_and_decompresses_staged_files(tmp_path):
    """VerificationService decrypts and decompresses staged payload files and skips catalog metadata."""
    import gzip
    import hashlib
    import json
    from backend.utils.encryption import EncryptionManager

    mount_dir = tmp_path / "ltfs_mnt"
    mount_dir.mkdir()
    catalogs_dir = mount_dir / "FOSSILSAFE_CATALOGS"
    catalogs_dir.mkdir()
    (catalogs_dir / "job_10.json").write_text(json.dumps({"job_id": 10, "compression": "gzip"}), encoding="utf-8")

    plaintext = b"FossilSafe verified gzip + aes-256-gcm payload\n" * 64
    plain_sha = hashlib.sha256(plaintext).hexdigest()

    gz_path = tmp_path / "plain.gz"
    with gzip.open(gz_path, "wb") as gf:
        gf.write(plaintext)

    key, salt = EncryptionManager.derive_key("tape-secret-pass")
    enc_mgr = EncryptionManager(key, salt=salt)
    enc_mgr.encrypt_file(str(gz_path), str(mount_dir / "secret.bin"))

    db = Mock()
    db.get_job = Mock(return_value={"id": 10, "compression": "gzip"})
    db.get_files_by_tape = Mock(
        return_value=[
            {
                "job_id": 10,
                "file_path": "/src/secret.bin",
                "file_path_on_tape": "secret.bin",
                "checksum": plain_sha,
            }
        ]
    )

    tc = Mock()
    tc.load_tape = Mock()
    tc.mount_ltfs = Mock(return_value=str(mount_dir))
    tc.unmount_ltfs = Mock()
    tc.unload_tape = Mock()

    svc = VerificationService(db, tc, socketio=None)

    report_ok = svc._verify_single_tape(10, "ENC001L6", encryption_password="tape-secret-pass")
    assert report_ok["files_checked"] == 1
    assert report_ok["files_failed"] == 0

    report_missing_pw = svc._verify_single_tape(10, "ENC001L6")
    assert report_missing_pw["files_failed"] == 1
    assert "encryption_password" in report_missing_pw["failure_details"][0]["error"]


def test_verification_never_reports_completed_without_evidence(tmp_path):
    """VerificationService distinguishes verified/unverified/missing/failed and never passes without evidence."""
    import hashlib

    mount_dir = tmp_path / "mnt"
    mount_dir.mkdir()
    (mount_dir / "uncataloged.txt").write_bytes(b"extra")

    db = Mock()
    db.update_job_status = Mock()
    db.add_verification_report = Mock(return_value=1)
    tc = Mock()
    tc.load_tape = Mock()
    tc.mount_ltfs = Mock(return_value=str(mount_dir))
    tc.unmount_ltfs = Mock()
    tc.unload_tape = Mock()
    svc = VerificationService(db, tc, socketio=None)

    # 1. Empty catalog with on-tape file -> unverified, job fails (zero verified evidence)
    db.get_files_by_tape = Mock(return_value=[])
    svc._execute_verification(20, ["TAPE_EMPTY_CAT"])
    assert db.update_job_status.call_args.args[:2] == (20, "failed")
    report = db.add_verification_report.call_args.args[0]
    assert report["files_verified"] == 0
    assert report["files_unverified"] == 1
    assert report["failure_details"][0]["reason"] == "uncataloged_file"

    # 2. Catalog entry missing reference checksum -> unverified, job fails (no verified files)
    db.update_job_status.reset_mock()
    db.add_verification_report.reset_mock()
    (mount_dir / "nochecksum.txt").write_bytes(b"data")
    (mount_dir / "uncataloged.txt").unlink()
    db.get_files_by_tape = Mock(return_value=[
        {"file_path": "/src/nochecksum.txt", "file_path_on_tape": "nochecksum.txt", "checksum": None}
    ])
    svc._execute_verification(21, ["TAPE_NO_SUM"])
    assert db.update_job_status.call_args.args[:2] == (21, "failed")
    report = db.add_verification_report.call_args.args[0]
    assert report["files_verified"] == 0
    assert report["files_unverified"] == 1
    assert report["failure_details"][0]["reason"] == "missing_reference_checksum"

    # 3. Partial coverage (one verified + one unverified) -> warning, never completed
    db.update_job_status.reset_mock()
    db.add_verification_report.reset_mock()
    (mount_dir / "good.txt").write_bytes(b"good")
    db.get_files_by_tape = Mock(return_value=[
        {
            "file_path": "/src/good.txt",
            "file_path_on_tape": "good.txt",
            "checksum": hashlib.sha256(b"good").hexdigest(),
        },
        {"file_path": "/src/nochecksum.txt", "file_path_on_tape": "nochecksum.txt", "checksum": ""},
    ])
    svc._execute_verification(22, ["TAPE_PARTIAL"])
    assert db.update_job_status.call_args.args[:2] == (22, "warning")
    report = db.add_verification_report.call_args.args[0]
    assert report["files_verified"] == 1
    assert report["files_unverified"] == 1

    # 4. Unreadable file -> read_or_decode_error and failed status
    db.update_job_status.reset_mock()
    db.add_verification_report.reset_mock()
    with patch.object(svc, "_compute_verified_checksum", side_effect=PermissionError("denied")):
        svc._execute_verification(23, ["TAPE_UNREADABLE"])
    assert db.update_job_status.call_args.args[:2] == (23, "failed")
    report = db.add_verification_report.call_args.args[0]
    assert report["files_failed"] == 2
    assert report["failure_details"][0]["reason"] == "read_or_decode_error"

    # 5. Completely empty tape and empty catalog -> failed (no evidence)
    db.update_job_status.reset_mock()
    db.add_verification_report.reset_mock()
    (mount_dir / "good.txt").unlink()
    (mount_dir / "nochecksum.txt").unlink()
    db.get_files_by_tape = Mock(return_value=[])
    svc._execute_verification(24, ["TAPE_BLANK"])
    assert db.update_job_status.call_args.args[:2] == (24, "failed")
    report = db.add_verification_report.call_args.args[0]
    assert report["files_checked"] == 0
    assert report["files_verified"] == 0


def test_verification_rejects_symlink_and_refuses_unload_on_unmount_error(service, mock_tape_controller, tmp_path):
    media = tmp_path / 'mounted'
    media.mkdir()
    target = tmp_path / 'external'
    target.write_bytes(b'outside')
    (media / 'file1.txt').symlink_to(target)
    mock_tape_controller.mount_ltfs.return_value = str(media)
    mock_tape_controller.unmount_ltfs.return_value = False
    report = service._verify_single_tape(1, 'TAPE001')
    assert report['files_verified'] == 0
    assert {e['reason'] for e in report['failure_details']} == {'read_or_decode_error', 'unmount_failed'}
    mock_tape_controller.unload_tape.assert_not_called()
