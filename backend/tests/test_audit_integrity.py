"""Audit history regression checks using disposable SQLite files and signing keys."""
import os
from pathlib import Path

import pytest

from backend.database import Database
from backend.utils.hashing import AuditSigner


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSIL_SAFE_AUDIT_KEY_PATH", str(tmp_path / "key.pem"))
    db = Database(str(tmp_path / "catalog.db"))
    for i in range(3):
        db.add_audit_log({"action": "test", "message": str(i), "ip": "192.0.2.1"})
    assert db.verify_audit_chain()["checkpoint_verified"]
    yield db
    db.close()


@pytest.mark.parametrize("sql", [
    "UPDATE audit_log SET signature=NULL WHERE id=3",
    "UPDATE audit_log SET signature='',entry_hash=NULL,message='changed' WHERE id=3",
    "UPDATE audit_log SET ip='192.0.2.2' WHERE id=2",
    "UPDATE audit_log SET id=9 WHERE id=3",
    "UPDATE audit_log SET hash_version=1 WHERE id=1",
    "UPDATE audit_log SET message='changed' WHERE id=1",
    "DELETE FROM audit_log WHERE id=2",
    "DELETE FROM audit_log WHERE id=3",
    "DELETE FROM audit_log",
])
def test_mutations_fail(history, sql):
    history.execute(sql)
    history.commit()
    assert not history.verify_audit_chain()["valid"]


def test_truncated_sequence_cannot_be_resealed(history):
    history.execute("DELETE FROM audit_log WHERE id=3")
    history.execute("UPDATE sqlite_sequence SET seq=2 WHERE name='audit_log'")
    history.commit()
    assert not history.verify_audit_chain()["valid"]
    with pytest.raises(ValueError, match="checkpoint"):
        history.add_audit_log("after")


def test_restart_and_checkpoint_loss(history):
    db = Database(history.db_path)
    try:
        assert db.verify_audit_chain()["valid"]
        head = Path(db.db_path + ".audit-head")
        head.write_text("00")
        assert not db.verify_audit_chain()["valid"]
        head.unlink()
        assert not db.verify_audit_chain()["valid"]
        with pytest.raises(ValueError):
            db.add_audit_log("after")
    finally:
        db.close()


def test_key_loss_cannot_regenerate(history):
    key = Path(os.environ["FOSSIL_SAFE_AUDIT_KEY_PATH"])
    key.unlink()
    assert not history.verify_audit_chain()["valid"]
    with pytest.raises(ValueError):
        history.add_audit_log("after")
    assert not key.exists()


def test_legacy_migration(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSIL_SAFE_AUDIT_KEY_PATH", str(tmp_path / "legacy.pem"))
    db = Database(str(tmp_path / "legacy.db"))
    try:
        row = dict(action="old", timestamp="2025-01-01", username="tester", message="original")
        digest = db._compute_audit_hash(row)
        db.execute("""INSERT INTO audit_log
            (action,timestamp,username,message,previous_hash,entry_hash,signature)
            VALUES (:action,:timestamp,:username,:message,'',:digest,:signature)""",
            dict(row, digest=digest, signature=AuditSigner().sign(digest)))
        db.commit()
        assert db.verify_audit_chain()["legacy_entries"] == 1
        db.add_audit_log("new")
        result = db.verify_audit_chain()
        assert result["valid"] and result["verified"] == 2 and result["legacy_entries"] == 1
        db.execute("UPDATE audit_log SET signature=NULL WHERE id=1")
        db.commit()
        assert not db.verify_audit_chain()["valid"]
    finally:
        db.close()


def test_signing_failure_does_not_store_unsigned_row(tmp_path, monkeypatch):
    blocked = tmp_path / "not-a-directory"
    blocked.write_text("unavailable")
    monkeypatch.setenv("FOSSIL_SAFE_AUDIT_KEY_PATH", str(blocked / "secret.pem"))
    db = Database(str(tmp_path / "unsigned.db"))
    try:
        with pytest.raises(ValueError, match="signing key unavailable"):
            db.add_audit_log("unsigned")
        assert db.verify_audit_chain()["empty"]
    finally:
        db.close()


def test_installer_audit_key_lifecycle(tmp_path, monkeypatch):
    import grp
    import sqlite3
    import subprocess
    import sys

    script = (Path(__file__).resolve().parents[2] / "scripts/install.sh").read_text()
    block = script.split("# Preserve the signing identity.", 1)[1].split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    key = tmp_path / "audit_key.pem"
    db = tmp_path / "audit.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE audit_log (id INTEGER PRIMARY KEY)")

    def provision():
        return subprocess.run([sys.executable, "-I", "-", str(key), str(db), grp.getgrgid(os.getegid()).gr_name],
                              input=block, text=True, capture_output=True)

    assert provision().returncode == 0
    original = key.read_bytes()
    key.chmod(0o600)
    assert provision().returncode == 0
    assert key.read_bytes() == original and key.stat().st_mode & 0o777 == 0o640
    monkeypatch.delenv("FOSSIL_SAFE_AUDIT_KEY_PATH")
    monkeypatch.setenv("FOSSILSAFE_CONFIG_PATH", str(tmp_path / "config.json"))
    signer = AuditSigner(create=False)
    assert signer.verify("check", signer.sign("check"))
    key.unlink()
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO audit_log VALUES (1)")
    assert provision().returncode != 0 and not key.exists()
    key.symlink_to(db)
    assert provision().returncode != 0
