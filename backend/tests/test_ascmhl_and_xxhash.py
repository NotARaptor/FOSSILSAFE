"""Tests for xxHash64, ASC MHL v2 XML manifests, XXE rejection, and InvalidTag logging."""

import hashlib
import logging
from pathlib import Path
from types import SimpleNamespace
import pytest
from cryptography.exceptions import InvalidTag
from flask import Flask, g

from backend.advanced_restore import AdvancedRestoreEngine
from backend.routes.verification import verification_bp
from backend.utils.ascmhl import (
    ASCMHL_CHAIN_FILE,
    ASCMHL_DIR,
    parse_ascmhl_file,
    verify_ascmhl_directory,
    write_ascmhl_manifest,
)
from backend.utils.checksums import (
    _PureXXHash64,
    compute_file_checksums,
    normalize_checksum_algorithm,
    verify_file_checksums,
)


def _pure_xxh64(data: bytes) -> str:
    h = _PureXXHash64(seed=0)
    h.update(data)
    return h.hexdigest()


@pytest.mark.parametrize(
    "payload,expected",
    [
        # Official XXH64 test vectors (seed=0)
        (b"", "ef46db3751d8e999"),
        (b"a", "d24ec4f1a98c6e5b"),
        (b"abc", "44bc2cf5ad770999"),
        (b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq", "f06103773e8585df"),
    ],
)
def test_pure_xxhash64_official_vectors(payload, expected):
    assert _pure_xxh64(payload) == expected


def test_checksums_streaming_and_verify(tmp_path):
    p = tmp_path / "sample.bin"
    data = b"FossilSafe-XXH64-" * 5000
    p.write_bytes(data)
    exp_sha = hashlib.sha256(data).hexdigest()
    exp_xxh = _pure_xxh64(data)

    both = compute_file_checksums(p, algorithm="sha256+xxhash64")
    assert both["sha256"] == exp_sha
    assert both["xxhash64"] == exp_xxh

    ok, detail, _ = verify_file_checksums(p, expected_sha256=exp_sha, expected_xxhash64=exp_xxh)
    assert ok and "sha256+xxhash64" in detail

    ok_xxh, _, _ = verify_file_checksums(p, expected_xxhash64=exp_xxh)
    assert ok_xxh

    bad, msg, _ = verify_file_checksums(p, expected_xxhash64="0" * 16)
    assert not bad and "xxHash64 mismatch" in msg

    none_ok, none_msg, _ = verify_file_checksums(p)
    assert not none_ok and "No reference checksum" in none_msg

    with pytest.raises(ValueError):
        normalize_checksum_algorithm("md5")


def test_ascmhl_write_verify_chain_and_tamper(tmp_path):
    f1 = tmp_path / "clip1.mov"
    f2 = tmp_path / "sub" / "clip2.mov"
    f2.parent.mkdir(parents=True)
    f1.write_bytes(b"video-bytes-1")
    f2.write_bytes(b"video-bytes-2")

    h1 = compute_file_checksums(f1, algorithm="sha256+xxhash64")
    h2 = compute_file_checksums(f2, algorithm="sha256+xxhash64")
    entries = [
        {"path": "clip1.mov", "size": f1.stat().st_size, "sha256": h1["sha256"], "xxhash64": h1["xxhash64"]},
        {"path": "sub/clip2.mov", "size": f2.stat().st_size, "sha256": h2["sha256"], "xxhash64": h2["xxhash64"]},
    ]
    res1 = write_ascmhl_manifest(tmp_path, entries, location_name="ingest", job_id=10, tape_barcode="FS0001L8")
    assert res1["sequence"] == 1
    res2 = write_ascmhl_manifest(tmp_path, entries, location_name="archive", job_id=11, tape_barcode="FS0001L8")
    assert res2["sequence"] == 2

    check = verify_ascmhl_directory(tmp_path)
    assert check["valid"] is True
    assert check["verified"] == 2
    assert check["manifests_checked"] == 2
    assert check["chain_errors"] == []

    # Single-bit tamper must be caught!
    raw = bytearray(f1.read_bytes())
    raw[0] ^= 0x01
    f1.write_bytes(bytes(raw))
    bad = verify_ascmhl_directory(tmp_path)
    assert bad["valid"] is False
    assert len(bad["mismatched"]) == 1

    # Restore file and corrupt chain manifest hash.
    f1.write_bytes(b"video-bytes-1")
    mhl_path = Path(res1["manifest_path"])
    mhl_path.write_text(mhl_path.read_text(encoding="utf-8") + "<!-- tampered -->", encoding="utf-8")
    chain_bad = verify_ascmhl_directory(tmp_path)
    assert chain_bad["valid"] is False
    assert chain_bad["chain_errors"]


def test_ascmhl_rejects_xxe(tmp_path):
    bad_xml = tmp_path / "evil.mhl"
    bad_xml.write_text(
        '<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>'
        '<hashlist version="2.0"><creatorinfo><comment>&xxe;</comment></creatorinfo><hashes/></hashlist>',
        encoding="utf-8",
    )
    with pytest.raises(Exception):
        parse_ascmhl_file(bad_xml)


def test_ascmhl_verify_route(tmp_path):
    f1 = tmp_path / "a.txt"
    f1.write_bytes(b"hello")
    h = compute_file_checksums(f1, algorithm="sha256")
    write_ascmhl_manifest(tmp_path, [{"path": "a.txt", "size": 5, "sha256": h["sha256"]}])

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.config["ASCMHL_ALLOWED_ROOTS"] = (str(tmp_path),)

    @app.before_request
    def _auth():
        g.session = SimpleNamespace(user_id=1, username="op", role="operator", token="tok")
        g.current_user = {"id": 1, "username": "op", "role": "operator"}

    app.register_blueprint(verification_bp, url_prefix="/api/verification")
    client = app.test_client()
    r = client.post("/api/verification/ascmhl/verify", json={"path": str(tmp_path)})
    assert r.status_code == 200
    assert r.get_json()["data"]["result"]["valid"] is True


def test_invalid_tag_logs_readable_error(tmp_path, caplog):
    # Verify AdvancedRestoreEngine does not emit a blank error message on cryptography.exceptions.InvalidTag
    class _FakeDb:
        def get_restore_job(self, rid):
            return {"id": rid, "destination": str(tmp_path / "out"), "overwrite_existing": False}

        def get_job(self, jid):
            return None

        def update_restore_job(self, *a, **kw):
            pass

    class _FakeCtrl:
        def load_tape(self, *a, **kw):
            pass

        def mount_ltfs(self, *a, **kw):
            return str(tmp_path / "mnt")

        def unmount_ltfs(self, *a, **kw):
            pass

        def unload_tape(self, *a, **kw):
            pass

    mnt = tmp_path / "mnt"
    mnt.mkdir()
    (mnt / "secret.bin").write_bytes(b"ciphertext")

    # Patch PayloadCodec.decode_file to raise InvalidTag() (whose str() is empty "")
    import backend.advanced_restore as ar_mod
    orig_decode = ar_mod.PayloadCodec.decode_file
    ar_mod.PayloadCodec.decode_file = staticmethod(lambda *a, **kw: (_ for _ in ()).throw(InvalidTag()))
    try:
        engine = AdvancedRestoreEngine(_FakeDb(), _FakeCtrl(), None)
        with caplog.at_level(logging.ERROR):
            restored, failed = engine._restore_files_from_tape(
                restore_job_id=1,
                tape_barcode="FS0001L8",
                files=[{"file_path": "secret.bin", "file_path_on_tape": "secret.bin", "file_size": 10}],
                destination=str(tmp_path / "out"),
                encryption_password="wrong",
            )
        assert restored == 0
        assert failed == 1
        assert any("invalid passphrase or corrupted ciphertext" in rec.message for rec in caplog.records)
    finally:
        ar_mod.PayloadCodec.decode_file = orig_decode
