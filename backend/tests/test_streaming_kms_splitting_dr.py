"""Permanent tests for streaming v3 codec, Shamir escrow, enterprise KMS providers, LTFS splitting, DriveAllocator, and Recovery Kit."""
import base64
import hashlib
import io
import json
import os
import stat
import tarfile
import threading
import types
from unittest.mock import MagicMock, patch

from flask import Flask, g
import pytest

from backend.database import Database
from backend.drive_reservations import DriveReservationManager
from backend.kms_provider import (
    AWSKMSKeyProvider,
    AzureKeyVaultProvider,
    KMIPKeyProvider,
    vault_login_approle,
    vault_login_jwt,
    vault_renew_token,
    verify_hardware_encryption_state,
)
from backend.routes.kms import kms_bp
from backend.services.recovery_kit_service import export_recovery_kit, restore_recovery_kit
from backend.tape.chunk_splitter import reassemble_split_file, split_file_into_parts
from backend.tape.drive_allocator import DriveAllocator
from backend.utils.encryption import EncryptionManager, HEADER_v3
from backend.utils.payload_codec import PayloadCodec
from backend.utils.shamir import combine_shares, split_secret


# --- #15 FSLTO03 streaming transform pipeline ---


@pytest.mark.parametrize("comp,enc", [("none", "none"), ("gzip", "none"), ("none", "software"), ("gzip", "software")])
def test_stream_encode_decode_roundtrip_v3(tmp_path, comp, enc):
    src = tmp_path / "src.bin"
    enc_out = tmp_path / "out.enc"
    dec_out = tmp_path / "dec.bin"
    payload = (b"FossilSafe streaming v3 block " * 2000) + os.urandom(12345)
    src.write_bytes(payload)
    expected_sha = hashlib.sha256(payload).hexdigest()

    pw = "StreamSecret!123" if enc == "software" else None
    plain_sha, stored_sha = PayloadCodec.stream_encode(
        str(src), str(enc_out), compression=comp, encryption=enc, encryption_password=pw, chunk_size=16384
    )
    assert plain_sha == expected_sha
    assert stored_sha == hashlib.sha256(enc_out.read_bytes()).hexdigest()
    if enc == "software":
        assert enc_out.read_bytes().startswith(HEADER_v3)

    got_sha = PayloadCodec.stream_decode(str(enc_out), str(dec_out), compression=comp, encryption_password=pw)
    assert got_sha == expected_sha
    assert dec_out.read_bytes() == payload


def test_v3_rejects_truncation_and_tampering(tmp_path):
    src = tmp_path / "plain.bin"
    src.write_bytes(b"Z" * 40000)
    enc = tmp_path / "enc.bin"
    PayloadCodec.stream_encode(str(src), str(enc), compression="none", encryption="software", encryption_password="pw!", chunk_size=10000)
    raw = enc.read_bytes()

    # Truncation (missing final chunk)
    trunc = tmp_path / "trunc.bin"
    trunc.write_bytes(raw[:len(raw) // 2])
    with pytest.raises(Exception):
        PayloadCodec.stream_decode(str(trunc), str(tmp_path / "d1"), compression="none", encryption_password="pw!")

    # Bit-flip tamper
    tampered = bytearray(raw)
    tampered[-5] ^= 0xFF
    tamp_path = tmp_path / "tamp.bin"
    tamp_path.write_bytes(bytes(tampered))
    with pytest.raises(Exception):
        PayloadCodec.stream_decode(str(tamp_path), str(tmp_path / "d2"), compression="none", encryption_password="pw!")


def test_v2_backward_compatibility(tmp_path):
    src = tmp_path / "old.bin"
    src.write_bytes(b"legacy v2 payload" * 50)
    v2_path = tmp_path / "old.v2"
    key, salt = EncryptionManager.derive_key("legacypw")
    EncryptionManager(key, salt=salt).encrypt_file(str(src), str(v2_path))

    dec_out = tmp_path / "dec.bin"
    got_sha = PayloadCodec.stream_decode(str(v2_path), str(dec_out), compression="none", encryption_password="legacypw")
    assert dec_out.read_bytes() == src.read_bytes()
    assert got_sha == hashlib.sha256(src.read_bytes()).hexdigest()


# --- #16 Shamir GF(256) escrow & enterprise KMS providers ---


def test_shamir_split_combine_and_negative_cases():
    secret = os.urandom(32)
    shares = split_secret(secret, threshold=3, total_shares=5)
    assert len(shares) == 5
    assert combine_shares(shares[:3]) == secret
    assert combine_shares([shares[0], shares[2], shares[4]]) == secret

    # M-1 shares fail checksum
    with pytest.raises(ValueError, match="integrity check"):
        combine_shares(shares[:2])

    # Duplicate share rejected
    with pytest.raises(ValueError, match="Duplicate"):
        combine_shares([shares[0], shares[0], shares[1]])

    # Corrupted share data character rejected
    mid = len(shares[0]) // 2
    bad = shares[0][:mid] + ("A" if shares[0][mid] != "A" else "B") + shares[0][mid + 1:]
    with pytest.raises(ValueError):
        combine_shares([bad, shares[1], shares[2]])


def test_kms_escrow_route_rejects_api_key_session():
    app = Flask(__name__)
    app.config["TESTING"] = True
    app.register_blueprint(kms_bp)

    @app.before_request
    def _inject_api_key():
        g.session = types.SimpleNamespace(token="api_key:5", user_id=0, role="admin", username="api-key", has_2fa=True)

    with app.test_client() as client:
        r = client.post("/api/kms/escrow/split", json={"threshold": 2, "total_shares": 3, "secret_b64": base64.b64encode(b"a" * 32).decode()})
        assert r.status_code == 403


def test_vault_auth_helpers_and_optional_providers():
    mock_resp = MagicMock()
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.read.return_value = json.dumps({"auth": {"client_token": "tok-1", "lease_duration": 3600}}).encode()
    with patch("urllib.request.urlopen", return_value=mock_resp):
        assert vault_login_approle("https://vault.test", "r", "s")["client_token"] == "tok-1"
        assert vault_login_jwt("https://vault.test", "role", "jwt")["client_token"] == "tok-1"
        assert vault_renew_token("https://vault.test", "tok-1")["lease_duration"] == 3600

    with patch("shutil.which", return_value=None):
        st = verify_hardware_encryption_state("/dev/nst0")
        assert st["available"] is False
        assert st["encrypted"] is None

    # Optional extras raise clear error when absent
    import sys
    for mod_name, cls, kwargs in [
        ("kmip", KMIPKeyProvider, {"host": "kmip.test"}),
        ("boto3", AWSKMSKeyProvider, {"kms_key_id": "alias/fs"}),
        ("azure", AzureKeyVaultProvider, {"vault_url": "https://kv.vault.azure.net"}),
    ]:
        with patch.dict(sys.modules, {mod_name: None}):
            with pytest.raises(RuntimeError, match="not installed"):
                cls(**kwargs)


# --- #17 Large-file multi-volume splitting & reassembly ---


def test_chunk_splitter_and_reassembly_with_negative_checks(tmp_path):
    big = tmp_path / "big.bin"
    data = os.urandom(50000)
    big.write_bytes(data)

    # Small file is NOT split
    not_split = split_file_into_parts(str(big), [100000], lambda i: str(tmp_path / f"v{i}"), "big.bin")
    assert not_split["split"] is False

    # Large file splits across 3 volumes deterministically
    manifest = split_file_into_parts(
        str(big),
        [20000, 20000, 20000],
        lambda i: str(tmp_path / f"vol{i}"),
        "dir/big.bin",
        volume_barcodes=["T1", "T2", "T3"],
    )
    assert manifest["split"] is True
    assert manifest["total_parts"] == 3
    resolved = [
        {**p, "file_path": str(tmp_path / f"vol{idx}" / p["part_path"])}
        for idx, p in enumerate(manifest["parts"])
    ]
    out_file = tmp_path / "restored" / "big.bin"
    digest = reassemble_split_file(resolved, str(out_file), expected_whole_sha256=manifest["sha256"])
    assert digest == manifest["sha256"]
    assert out_file.read_bytes() == data

    # Missing part fails closed
    with pytest.raises(ValueError, match="Missing or out-of-order"):
        reassemble_split_file(resolved[:1] + resolved[2:], str(tmp_path / "r2.bin"))

    # Corrupt part fails closed
    with open(resolved[1]["file_path"], "r+b") as fh:
        fh.seek(0)
        fh.write(b"\xff" if data[20000:20001] != b"\xff" else b"\x00")
    with pytest.raises(ValueError, match="checksum mismatch"):
        reassemble_split_file(resolved, str(tmp_path / "r3.bin"), expected_whole_sha256=manifest["sha256"])


# --- #18 Dynamic multi-drive allocator ---


def test_drive_allocator_concurrent_and_skips_blocked():
    ctrl = MagicMock()
    ctrl.drive_devices = {0: "/dev/nst0", 1: "/dev/nst1"}
    ctrl.get_drive_release_blocks.return_value = {"0": {"error": "latched"}}
    res_mgr = DriveReservationManager()
    alloc = DriveAllocator(tape_controller=ctrl, reservation_manager=res_mgr)

    # Blocked drive 0 skipped -> allocates drive 1
    d = alloc.allocate_drive("verify", "owner-a", preferred_drive=0)
    assert d == 1
    # All non-blocked drives busy -> None
    assert alloc.allocate_drive("backup", "owner-b") is None
    # Release -> reallocatable
    alloc.release_drive(1, "owner-a")
    assert alloc.allocate_drive("backup", "owner-b") == 1


# --- #19 Bare-metal Appliance Recovery Kit ---


def test_recovery_kit_export_verify_restore_and_negative_cases(tmp_path):
    src_data = tmp_path / "src_data"
    (src_data / "keys").mkdir(parents=True)
    cred_key = src_data / "credential_key.bin"
    cred_key.write_bytes(b"cred-key-bytes")
    cfg = src_data / "config.json"
    cfg.write_text('{"api_port": 5000}')
    (src_data / "keys" / "appliance.key").write_bytes(b"priv-key")
    (src_data / "keys" / "appliance.pub").write_bytes(b"pub-key")
    db_path = tmp_path / "src.db"
    db = Database(str(db_path))
    db.update_settings({"site_name": "DRTestSite"})

    kit_path = tmp_path / "appliance.fskit"
    meta = export_recovery_kit(
        db=db,
        passphrase="VeryStrongKitPassword!1",
        output_path=str(kit_path),
        data_dir=str(src_data),
        config_path=str(cfg),
        credential_key_path=str(cred_key),
    )
    assert stat.S_IMODE(os.stat(kit_path).st_mode) == 0o600
    assert "db/fossilsafe.db" in meta["files_included"]

    # Wrong passphrase rejected
    with pytest.raises(Exception):
        restore_recovery_kit(str(kit_path), "WrongPassphrase!1", str(tmp_path / "dst1"), str(tmp_path / "dst1.db"), verify_only=True)

    # Verify-only succeeds
    v = restore_recovery_kit(str(kit_path), "VeryStrongKitPassword!1", str(tmp_path / "dst2"), str(tmp_path / "dst2.db"), verify_only=True)
    assert v["verified"] is True and v["applied"] is False

    # Restore succeeds and preserves DB + key mode 0600
    dst_data = tmp_path / "restored_data"
    dst_db = tmp_path / "restored.db"
    r = restore_recovery_kit(str(kit_path), "VeryStrongKitPassword!1", str(dst_data), str(dst_db))
    assert r["applied"] is True
    assert Database(str(dst_db)).get_setting("site_name") == "DRTestSite"
    assert stat.S_IMODE(os.stat(dst_data / "credential_key.bin").st_mode) == 0o600

    # Tar path traversal member rejected
    evil_tar = tmp_path / "evil.tar.gz"
    with tarfile.open(evil_tar, "w:gz") as tar:
        b = b"evil"
        ti = tarfile.TarInfo(name="../escape.txt")
        ti.size = len(b)
        tar.addfile(ti, io.BytesIO(b))
    evil_kit = tmp_path / "evil.fskit"
    k, s = EncryptionManager.derive_key("EvilKitPass!1")
    with open(evil_tar, "rb") as fin, open(evil_kit, "wb") as fout:
        EncryptionManager(k, salt=s).encrypt_stream_v3(fin, fout, salt=s)
    with pytest.raises(ValueError, match="traversal"):
        restore_recovery_kit(str(evil_kit), "EvilKitPass!1", str(tmp_path / "dst3"), str(tmp_path / "dst3.db"))
