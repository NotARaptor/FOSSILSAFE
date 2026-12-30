"""Tests for adaptive staging buffer hysteresis/telemetry and small-file LTFS auto-bundling."""

import os
import tarfile
from pathlib import Path
from types import SimpleNamespace
import pytest
from flask import Flask, g

from backend.database import Database
from backend.routes.system import system_bp
from backend.services.metrics_service import MetricsService
from backend.streaming_pipeline import PipelineConfig, StreamingBackupPipeline
from backend.tape.small_file_bundler import (
    SmallFileBundler,
    extract_bundle_member,
    partition_small_and_large,
)


def test_streaming_buffer_hysteresis_telemetry_and_enospc(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    files = []
    for i in range(6):
        p = src / f"f{i}.bin"
        p.write_bytes(bytes([65 + i]) * 1024)
        files.append({"path": str(p), "relative_path": f"f{i}.bin", "size": 1024})

    class _FakeDb:
        def __init__(self):
            self.status = []
            self.rows = []

        def update_job_status(self, jid, st, **kw):
            self.status.append((jid, st, kw))

        def update_job_progress(self, *a, **kw):
            pass

        def batch_add_archived_files(self, recs):
            self.rows.extend(recs)

        def get_setting(self, k, d=None):
            return d

    mnt_a = tmp_path / "mnt_a"
    mnt_a.mkdir()

    class _FakeCtrl:
        def load_tape(self, bc, d=0):
            pass

        def mount_ltfs(self, bc, d=0):
            return str(mnt_a)

        def unmount_ltfs(self, *a, **kw):
            return True

        def unload_tape(self, *a, **kw):
            pass

    cfg = PipelineConfig(
        enabled=True,
        staging_dir=str(tmp_path / "stage"),
        producer_threads=1,
        max_queue_files=100,
        high_water_bytes=2048,
        low_water_bytes=512,
        max_staging_bytes=16384,
        checksum_algorithm="sha256+xxhash64",
    )
    db = _FakeDb()
    pipeline = StreamingBackupPipeline(db, _FakeCtrl(), None, None, cfg)
    catalog_calls = []
    pipeline.catalog_callback = lambda bc, mp, recs: catalog_calls.append((bc, len(recs)))

    ok = pipeline.execute_streaming_backup(
        job_id=1,
        source_path=str(src),
        tape_barcode="FS0001L8",
        file_list=files,
        source_type="local",
    )
    assert ok is True
    stats = pipeline.get_stats()
    assert stats["files_written"] == 6
    assert stats["high_water_bytes"] == 2048
    assert stats["low_water_bytes"] == 512
    assert len(catalog_calls) == 1
    assert catalog_calls[0][1] == 6
    assert all(r["checksum_xxhash64"] for r in db.rows)

    # ENOSPC check must fail closed.
    with pytest.raises(OSError, match="ENOSPC"):
        pipeline._check_staging_disk_space(10**18)

    # Prometheus metrics expose streaming gauges/counters.
    ms = MetricsService(Database(str(tmp_path / "m.db")))
    ms.streaming_pipeline = pipeline
    prom = ms.get_prometheus_metrics()
    assert "fossilsafe_staging_buffer_fill_ratio" in prom
    assert "fossilsafe_staging_feeder_bytes_per_second" in prom
    assert "fossilsafe_staging_writer_bytes_per_second" in prom
    assert "fossilsafe_drive_underruns_total" in prom


def test_streaming_telemetry_route(tmp_path):
    db = Database(str(tmp_path / "st.db"))
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.streaming_pipeline = SimpleNamespace(get_stats=lambda: {"state": "streaming", "buffer_fill_pct": 42.5, "underrun_count": 1})

    @app.before_request
    def _auth():
        g.session = SimpleNamespace(user_id=1, username="viewer", role="viewer", token="tok")
        g.current_user = {"id": 1, "username": "viewer", "role": "viewer"}

    app.register_blueprint(system_bp)
    r = app.test_client().get("/api/system/streaming/telemetry")
    assert r.status_code == 200
    assert r.get_json()["data"]["buffer_fill_pct"] == 42.5


def test_small_file_bundler_partition_direct_range_and_encrypted_restore(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    files = []
    for i in range(12):
        p = src / f"tiny_{i:02d}.txt"
        p.write_bytes(f"payload-number-{i:02d}-content".encode("utf-8"))
        os.chmod(p, 0o640)
        files.append({"path": str(p), "relative_path": f"dir/tiny_{i:02d}.txt", "size": p.stat().st_size})
    big = src / "big_video.bin"
    big.write_bytes(b"B" * 4096)
    files.append({"path": str(big), "relative_path": "big_video.bin", "size": 4096})

    small, large = partition_small_and_large(files, threshold_bytes=1024)
    assert len(small) == 12
    assert len(large) == 1

    # 1. Plain POSIX tar bundle + O(1) direct byte-range selective restore
    tape_plain = tmp_path / "tape_plain"
    bundler = SmallFileBundler(
        tmp_path / "stage_plain",
        file_threshold_bytes=1024,
        target_size_bytes=200,
        checksum_algorithm="sha256+xxhash64",
    )
    res = bundler.pack_and_write(files, tape_plain)
    assert len(res["members"]) == 12
    assert len(res["bundles"]) >= 1
    assert len(res["large_files"]) == 1

    target_member = res["members"][5]
    bundle_file = tape_plain / target_member["bundle_path"]
    out_file = tmp_path / "restored_plain.txt"
    ext = extract_bundle_member(
        bundle_file,
        target_member["bundle_member_offset"],
        target_member["bundle_member_length"],
        out_file,
        expected_sha256=target_member["checksum"],
        expected_xxhash64=target_member["checksum_xxhash64"],
        file_mode=target_member["file_mode"],
    )
    assert ext["mode"] == "direct_range"
    assert out_file.read_bytes() == Path(src / "tiny_05.txt").read_bytes()
    assert (out_file.stat().st_mode & 0o777) == 0o640

    # Verify standalone tar can list bundle contents without FossilSafe.
    with tarfile.open(bundle_file, "r") as tf:
        assert target_member["file_path"] in tf.getnames()

    # 2. Compressed + FSLTO03 encrypted bundle selective restore
    tape_enc = tmp_path / "tape_enc"
    bundler_enc = SmallFileBundler(
        tmp_path / "stage_enc",
        file_threshold_bytes=1024,
        target_size_bytes=1024 * 1024,
        compression="gzip",
        encryption="software",
        password="bundle-secret-password",
        use_v3=True,
    )
    res_enc = bundler_enc.pack_and_write(files, tape_enc)
    enc_member = res_enc["members"][3]
    assert enc_member["bundle_path"].endswith(".fslto3")
    out_enc = tmp_path / "restored_enc.txt"
    ext_enc = extract_bundle_member(
        tape_enc / enc_member["bundle_path"],
        enc_member["bundle_member_offset"],
        enc_member["bundle_member_length"],
        out_enc,
        member_path=enc_member["file_path"],
        compression="gzip",
        encryption="software",
        password="bundle-secret-password",
        expected_sha256=enc_member["checksum"],
    )
    assert ext_enc["mode"] == "decoded_extract"
    assert out_enc.read_bytes() == Path(src / "tiny_03.txt").read_bytes()

    # Wrong passphrase fails closed.
    with pytest.raises(Exception):
        extract_bundle_member(
            tape_enc / enc_member["bundle_path"],
            enc_member["bundle_member_offset"],
            enc_member["bundle_member_length"],
            tmp_path / "restored_bad.txt",
            compression="gzip",
            encryption="software",
            password="wrong-password",
        )
