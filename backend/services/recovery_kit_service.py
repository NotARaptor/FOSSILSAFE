"""Encrypted, passphrase-protected bare-metal Appliance Recovery Kit export & restore."""
import hashlib
import io
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Dict, List, Optional

from backend.config_store import get_config_path, get_credential_key_path, get_data_dir
from backend.utils.encryption import EncryptionManager

_KIT_FORMAT_VERSION = 1


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _safe_tar_members(tar: tarfile.TarFile, dest_dir: str) -> List[tarfile.TarInfo]:
    base = os.path.realpath(dest_dir)
    safe: List[tarfile.TarInfo] = []
    for member in tar.getmembers():
        if member.issym() or member.islnk() or member.isdev():
            raise ValueError(f"Unsafe tar member type rejected: {member.name}")
        if os.path.isabs(member.name) or ".." in member.name.replace("\\", "/").split("/"):
            raise ValueError(f"Path traversal detected in recovery kit member: {member.name}")
        target = os.path.realpath(os.path.join(base, member.name))
        if os.path.commonpath([base, target]) != base:
            raise ValueError(f"Recovery kit member escapes staging root: {member.name}")
        safe.append(member)
    return safe


def export_recovery_kit(
    db,
    passphrase: str,
    output_path: str,
    data_dir: Optional[str] = None,
    config_path: Optional[str] = None,
    credential_key_path: Optional[str] = None,
) -> Dict:
    """Create an encrypted, integrity-verified Appliance Recovery Kit (mode 0600)."""
    if not isinstance(passphrase, str) or len(passphrase) < 8:
        raise ValueError("Recovery kit passphrase must be at least 8 characters")

    resolved_data = Path(data_dir or get_data_dir())
    resolved_config = Path(config_path or get_config_path())
    resolved_cred = Path(credential_key_path or get_credential_key_path())

    included: Dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="fs_kit_build_") as stage_dir:
        os.chmod(stage_dir, 0o700)
        raw_tar_path = os.path.join(stage_dir, "kit.tar.gz")

        # Consistent SQLite backup snapshot
        db_snap_path = os.path.join(stage_dir, "fossilsafe.db")
        if db is not None and getattr(db, "db_path", None) and os.path.exists(db.db_path):
            src_conn = sqlite3.connect(db.db_path)
            dst_conn = sqlite3.connect(db_snap_path)
            try:
                src_conn.backup(dst_conn)
            finally:
                dst_conn.close()
                src_conn.close()

        candidates = [
            ("db/fossilsafe.db", db_snap_path),
            ("config/config.json", str(resolved_config)),
            ("keys/credential_key.bin", str(resolved_cred)),
            ("keys/appliance.key", str(resolved_data / "keys" / "appliance.key")),
            ("keys/appliance.pub", str(resolved_data / "keys" / "appliance.pub")),
            ("keys/audit_key.pem", str(resolved_data / "keys" / "audit_key.pem")),
            ("audit/audit_head.json", str(resolved_data / "audit_head.json")),
        ]

        with tarfile.open(raw_tar_path, "w:gz") as tar:
            for arc_name, src_path in candidates:
                if os.path.isfile(src_path):
                    included[arc_name] = _sha256_file(src_path)
                    tar.add(src_path, arcname=arc_name)

            manifest = {
                "format_version": _KIT_FORMAT_VERSION,
                "created_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
                "files": included,
            }
            manifest_bytes = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
            info = tarfile.TarInfo(name="manifest.json")
            info.size = len(manifest_bytes)
            info.mode = 0o600
            tar.addfile(info, io.BytesIO(manifest_bytes))

        key, salt = EncryptionManager.derive_key(passphrase)
        mgr = EncryptionManager(key, salt=salt)
        out_abs = os.path.abspath(output_path)
        os.makedirs(os.path.dirname(out_abs), exist_ok=True)
        fd = os.open(out_abs, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with open(raw_tar_path, "rb") as fin, os.fdopen(fd, "wb") as fout:
            mgr.encrypt_stream_v3(fin, fout, salt=salt, comp_algo="none")
        os.chmod(out_abs, 0o600)

    return {
        "output_path": out_abs,
        "files_included": sorted(included.keys()),
        "file_count": len(included),
        "kit_sha256": _sha256_file(out_abs),
        "format_version": _KIT_FORMAT_VERSION,
    }


def restore_recovery_kit(
    kit_path: str,
    passphrase: str,
    target_data_dir: str,
    target_db_path: str,
    verify_only: bool = False,
) -> Dict:
    """Decrypt, verify every member checksum, and atomically restore an Appliance Recovery Kit."""
    if not os.path.isfile(kit_path):
        raise FileNotFoundError(f"Recovery kit not found: {kit_path}")
    if not isinstance(passphrase, str) or not passphrase:
        raise ValueError("Passphrase is required to decrypt recovery kit")

    with tempfile.TemporaryDirectory(prefix="fs_kit_restore_") as stage_dir:
        os.chmod(stage_dir, 0o700)
        decrypted_tar = os.path.join(stage_dir, "kit.tar.gz")
        salt = EncryptionManager.read_salt(kit_path)
        key, _ = EncryptionManager.derive_key(passphrase, salt)
        mgr = EncryptionManager(key)
        with open(kit_path, "rb") as fin, open(decrypted_tar, "wb") as fout:
            mgr.decrypt_stream_v3(fin, fout)

        extract_dir = os.path.join(stage_dir, "extracted")
        os.makedirs(extract_dir, mode=0o700)
        with tarfile.open(decrypted_tar, "r:gz") as tar:
            members = _safe_tar_members(tar, extract_dir)
            for member in members:
                tar.extract(member, path=extract_dir)

        manifest_path = os.path.join(extract_dir, "manifest.json")
        if not os.path.isfile(manifest_path):
            raise ValueError("Recovery kit missing manifest.json")
        with open(manifest_path, "r", encoding="utf-8") as fh:
            manifest = json.load(fh)
        files_map = manifest.get("files") or {}
        if not isinstance(files_map, dict) or not files_map:
            raise ValueError("Recovery kit manifest contains no files")

        # Verify every listed file's SHA-256 before touching any live path
        for rel_name, expected_sha in files_map.items():
            full_path = os.path.join(extract_dir, rel_name)
            if not os.path.isfile(full_path):
                raise ValueError(f"Recovery kit missing listed file: {rel_name}")
            actual_sha = _sha256_file(full_path)
            if actual_sha != expected_sha:
                raise ValueError(f"Recovery kit checksum mismatch for {rel_name}")

        if verify_only:
            return {
                "verified": True,
                "applied": False,
                "files": sorted(files_map.keys()),
                "format_version": manifest.get("format_version"),
            }

        target_data = Path(target_data_dir)
        target_data.mkdir(parents=True, exist_ok=True)
        restored: List[str] = []
        mapping = {
            "db/fossilsafe.db": Path(target_db_path),
            "config/config.json": target_data / "config.json",
            "keys/credential_key.bin": target_data / "credential_key.bin",
            "keys/appliance.key": target_data / "keys" / "appliance.key",
            "keys/appliance.pub": target_data / "keys" / "appliance.pub",
            "keys/audit_key.pem": target_data / "keys" / "audit_key.pem",
            "audit/audit_head.json": target_data / "audit_head.json",
        }
        for rel_name in files_map:
            dest = mapping.get(rel_name)
            if dest is None:
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            src = os.path.join(extract_dir, rel_name)
            shutil.copy2(src, dest)
            if rel_name.startswith("keys/") and not rel_name.endswith(".pub"):
                os.chmod(dest, 0o600)
            restored.append(str(dest))

        return {
            "verified": True,
            "applied": True,
            "restored_files": restored,
            "format_version": manifest.get("format_version"),
        }
