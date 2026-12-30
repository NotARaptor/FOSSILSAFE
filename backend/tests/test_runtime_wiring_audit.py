"""Integration tests confirming runtime wiring of allocator, streaming codec, splitting, stenc check, Move reconciler, and worker IPC."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from backend.advanced_restore import AdvancedRestoreEngine
from backend.backup_engine import BackupEngine
from backend.database import Database
from backend.drive_reservations import drive_reservations
from backend.services.diagnostic_service import DiagnosticService
from backend.services.move_service import MoveService, MoveState
from backend.services.verification_service import VerificationService
from backend.utils.payload_codec import PayloadCodec


def test_verification_service_allocates_non_blocked_drive(tmp_path: Path):
    db = Database(db_path=str(tmp_path / "db.sqlite"))
    ctrl = MagicMock()
    ctrl.library_id = "wiring-lib-v"
    ctrl.drive_devices = ["/dev/nst0", "/dev/nst1"]
    ctrl.get_drive_release_blocks.return_value = {0: {"reason": "busy"}}

    seen_drives = []

    def _fake_session_init(self_s, controller, barcode, owner_type, owner_id, drive=0, **_kw):
        seen_drives.append(drive)
        self_s.mount_point = str(tmp_path / "mnt")
        self_s.unmount_error = None
        self_s.unload_error = None

    mnt = tmp_path / "mnt"
    mnt.mkdir()

    svc = VerificationService(db, ctrl)
    with patch("backend.services.verification_service.TapeSession.__init__", _fake_session_init), \
         patch("backend.services.verification_service.TapeSession.__enter__", lambda s: s), \
         patch("backend.services.verification_service.TapeSession.__exit__", lambda s, *a: False):
        svc._verify_single_tape(job_id=42, barcode="TAPE01L6")

    assert seen_drives == [1]
    assert drive_reservations.get_reservation(1, library_id="wiring-lib-v") is None


def test_backup_engine_streaming_v3_and_stenc_verification(tmp_path: Path):
    db = Database(db_path=str(tmp_path / "db.sqlite"))
    db.set_setting("streaming_codec_v3_enabled", True)

    ctrl = MagicMock()
    ctrl._get_device.return_value = "/dev/nst0"
    engine = BackupEngine(db=db, tape_controller=ctrl, smb_client=MagicMock())
    assert engine._is_streaming_codec_v3_enabled() is True

    # Hardware encryption check fails closed when stenc reports inactive.
    with patch("shutil.which", return_value="/usr/sbin/stenc"), \
         patch("backend.kms_provider.verify_hardware_encryption_state", return_value={"available": True, "encrypted": False}):
        with pytest.raises(RuntimeError, match="Hardware encryption verification failed"):
            engine._verify_hw_encryption_if_available(ctrl, 0, job_id=1)

    # Large-file split + AdvancedRestoreEngine reassembly round-trip.
    src_file = tmp_path / "big.bin"
    payload = b"0123456789ABCDEF" * 4096  # 64 KiB
    src_file.write_bytes(payload)
    expected_sha = hashlib.sha256(payload).hexdigest()

    vol1 = tmp_path / "v1"
    vol2 = tmp_path / "v2"
    vol1.mkdir()
    vol2.mkdir()
    split_meta = BackupEngine.split_large_file(
        str(src_file),
        part_capacities=[40000, 40000],
        out_dir_fn=lambda i: str([vol1, vol2][i]),
        rel_path="nested/big.bin",
        volume_barcodes=["VOL1L6", "VOL2L6"],
    )
    assert split_meta["split"] is True
    assert split_meta["total_parts"] == 2
    parts_with_paths = [
        dict(p, file_path=str(([vol1, vol2][idx]) / p["part_path"]))
        for idx, p in enumerate(split_meta["parts"])
    ]
    out_file = tmp_path / "restored.bin"
    AdvancedRestoreEngine.reassemble_split_entry(parts_with_paths, str(out_file), expected_whole_sha256=expected_sha)
    assert out_file.read_bytes() == payload

    # Single-pass FSLTO03 encoding actually runs via _backup_single_file.
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    small = src_dir / "secret.txt"
    small.write_bytes(b"hello streaming v3")
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    ok, _checksum, _pos = engine._backup_single_file(
        job_id=1,
        smb_path=str(src_dir),
        credentials={},
        file_info={"path": "secret.txt", "storage_path": "secret.txt", "size": 18},
        mount_point=str(mnt),
        compression="gzip",
        encryption="software",
        encryption_password="StrongPassword!",
        verify=True,
        source_type="local",
    )
    assert ok is True
    assert PayloadCodec.is_v3_encrypted_file(str(mnt / "secret.txt")) is True


def test_diagnostics_health_exposes_worker_mode_and_state_backend(tmp_path: Path):
    db = Database(db_path=str(tmp_path / "db.sqlite"))
    diag = DiagnosticService(db=db, tape_controller=None, log_manager=None, get_devices_func=lambda: ([], []))
    res = diag.run_health_check()
    assert res["worker_mode"] == "embedded"
    assert res["state_backend"] == "sqlite"

    # Startup reconciler leaves Move globally disabled and handles empty ledger safely.
    mv = MoveService(db)
    assert mv.is_globally_enabled() is False
    assert mv.reconcile_unfinished()["promoted_to_grace"] == 0


def test_fslto03_decode_honors_header_comp_algo_and_rejects_mismatch(tmp_path: Path):
    src = tmp_path / "payload.txt"
    payload = b"FSLTO03 gzip header recovery check\n" * 64
    src.write_bytes(payload)
    expected_sha = hashlib.sha256(payload).hexdigest()

    enc = tmp_path / "payload.fslto03"
    plain_sha, _stored_sha = PayloadCodec.stream_encode(
        str(src),
        str(enc),
        compression="gzip",
        encryption="software",
        encryption_password="HeaderPassword!1",
    )
    assert plain_sha == expected_sha

    # decode_file with compression="none" must still decompress using the authenticated v3 header.
    work_dir = tmp_path / "decode_work"
    work_dir.mkdir()
    decoded = PayloadCodec.decode_file(
        str(enc),
        str(work_dir),
        compression="none",
        encryption_password="HeaderPassword!1",
    )
    assert hashlib.sha256(Path(decoded).read_bytes()).hexdigest() == expected_sha

    # stream_decode with compression="none" must also adopt the v3 header compression algorithm.
    stream_out = tmp_path / "stream_out.txt"
    out_sha = PayloadCodec.stream_decode(
        str(enc),
        str(stream_out),
        compression="none",
        encryption_password="HeaderPassword!1",
    )
    assert out_sha == expected_sha
    assert stream_out.read_bytes() == payload

    # Conflicting explicit compression must fail closed.
    mismatch_work = tmp_path / "mismatch_work"
    mismatch_work.mkdir()
    with pytest.raises(ValueError, match="Compression algorithm mismatch"):
        PayloadCodec.decode_file(
            str(enc),
            str(mismatch_work),
            compression="zstd",
            encryption_password="HeaderPassword!1",
        )
    with pytest.raises(ValueError, match="Compression algorithm mismatch"):
        PayloadCodec.stream_decode(
            str(enc),
            str(tmp_path / "bad_stream_out.txt"),
            compression="zstd",
            encryption_password="HeaderPassword!1",
        )


def test_archived_files_roundtrip_preserves_codec_and_mode_metadata(tmp_path: Path):
    db = Database(db_path=str(tmp_path / "db.sqlite"))
    job_id = db.create_job(
        name="codec-meta-job",
        source_path=str(tmp_path),
        tapes=["VOL001L6"],
        compression="gzip",
        encryption="software",
    )
    db.batch_insert_archived_files([
        {
            "job_id": job_id,
            "tape_barcode": "VOL001L6",
            "file_path": str(tmp_path / "doc.txt"),
            "file_name": "doc.txt",
            "file_extension": ".txt",
            "file_size": 42,
            "checksum": "a" * 64,
            "file_path_on_tape": "doc.txt",
            "tape_position": 100,
            "backup_set_id": "set-1",
            "file_mode": 0o640,
            "is_encrypted": True,
            "compression": "gzip",
            "encryption_algorithm": "aes-256-gcm",
        }
    ])
    rows = db.get_archived_files_for_job(job_id)
    assert len(rows) == 1
    row = rows[0]
    assert row["job_id"] == job_id
    assert row["compression"] == "gzip"
    assert row["encryption_algorithm"] == "aes-256-gcm"
    assert row["is_encrypted"] == 1
    assert row["file_mode"] == 0o640
    assert row["backup_set_id"] == "set-1"
    assert "id" in row
    assert "catalog_run" in row
