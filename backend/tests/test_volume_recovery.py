"""Synthetic cartridges only. These tests never open a hardware device."""
import json
import os
from unittest.mock import MagicMock

import pytest

from backend.backup_engine import BackupEngine
from backend.catalog_rebuild import CatalogRebuildEngine
from backend.catalog_security import sign_catalog
from backend.database import Database


@pytest.fixture
def rig(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / 'data'))
    (tmp_path / 'data').mkdir(exist_ok=True)
    db = Database(str(tmp_path / 'reader.db'))
    ctrl = MagicMock()
    dirs = {t: tmp_path / t for t in ['FIRST', 'LAST']}
    for path in dirs.values():
        path.mkdir()
    ctrl.load_and_mount_tape.side_effect = lambda tag: (True, str(dirs[tag]))
    engine = BackupEngine(db, ctrl)
    src = tmp_path / 'src'
    src.mkdir()
    for i, size in enumerate((5, 6, 5)):
        (src / f'f{i}').write_bytes(bytes(size))
    for n, barcode in enumerate(dirs):
        db.add_tape(barcode, n+1)
    ctrl.load_tape.side_effect = lambda tag, drive: setattr(ctrl, 'tag', tag) or True
    ctrl.mount_ltfs.side_effect = lambda tag, drive: str(dirs[tag])
    ctrl._get_mounted_tape.side_effect = lambda drive: ctrl.tag
    engine._usable_bytes = lambda *_: 11
    jid = db.create_job("span", source_path=str(src), tapes=list(dirs), verify=True)
    engine.start_backup_job(jid)
    assert db.get_job(jid)['status'] == 'completed'
    fresh = Database(str(tmp_path / 'empty.db'))
    try:
        yield dirs, CatalogRebuildEngine(fresh, ctrl), fresh
    finally:
        fresh.close()
        db.close()


def test_reverse_scan_and_repeat(rig):
    dirs, reader, db = rig
    summary = reader.rebuild_from_tapes(['LAST', 'FIRST'])
    assert summary['verified_runs'] == 1
    assert not summary['incomplete_or_invalid']
    assert reader.import_to_database() == 3
    assert reader.import_to_database() == 3
    assert len(db.search_archived_files(None)) == 3
    a, b = [json.loads(next((path / 'FOSSILSAFE_CATALOGS').glob('*.json')).read_text())
            for path in dirs.values()]
    assert a['tape_sequence']['total_volumes'] is None
    assert b['tape_sequence']['members'] == list(dirs)
    assert b['chain_of_trust']['previous_catalog_hash'] == a['security']['catalog_hash']
    assert b['tape_sequence']['total_volumes'] == 2


@pytest.mark.parametrize('fault', [
    'missing_first', 'missing_last', 'duplicate', 'unsigned', 'forge', 'missing_link',
    'wrong_hash', 'wrong_label', 'wrong_count', 'broken_json', 'wrong_signer', 'missing_digest',
    'interrupted', 'forged_hint', 'missing_base',
])
def test_bad_chain_cannot_import_partial_run(rig, fault, monkeypatch, tmp_path):
    dirs, reader, db = rig
    tags = list(dirs)
    file = next((dirs['LAST'] / 'FOSSILSAFE_CATALOGS').glob('*.json'))
    data = json.loads(file.read_text())
    if fault == 'missing_first':
        tags.pop(0)
    elif fault == 'missing_last':
        tags.pop()
    elif fault == 'duplicate':
        file.with_name('duplicate.json').write_text(file.read_text())
    elif fault == 'broken_json':
        file.write_text('{')
        (dirs['LAST'] / 'FOSSILSAFE_CATALOG.json').write_text('{')
    elif fault == 'wrong_signer':
        monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / 'foreign'))
    elif fault == 'interrupted':
        db.execute("""CREATE TRIGGER stop_import BEFORE INSERT ON archived_files
                   WHEN NEW.tape_barcode='LAST' BEGIN SELECT RAISE(ABORT, 'stopped'); END""")
        db.commit()
    else:
        if fault == 'forge':
            data['files'][0]['checksum'] = 'edited'
        elif fault == 'forged_hint':
            data['security']['chain_of_trust'] = {}
        else:
            data.pop('security')
            if fault == 'missing_link':
                data['chain_of_trust'].clear()
            elif fault == 'wrong_hash':
                data['chain_of_trust']['previous_catalog_hash'] = 'bad'
            elif fault == 'wrong_label':
                data['tape_barcode'] = 'OTHER'
            elif fault == 'wrong_count':
                data['tape_sequence']['total_volumes'] = 3
            elif fault == 'missing_digest':
                data['files'][0].pop('checksum')
            elif fault == 'missing_base':
                data['inherited_files'] = [{'path':'missing','checksum':'missing'}]
            if fault != 'unsigned':
                data = sign_catalog(data)
        file.write_text(json.dumps(data))
        (dirs['LAST'] / 'FOSSILSAFE_CATALOG.json').write_text(json.dumps(data))
    summary = reader.rebuild_from_tapes(tags)
    if fault == 'interrupted':
        import sqlite3
        with pytest.raises(sqlite3.IntegrityError):
            reader.import_to_database()
    elif fault == 'missing_digest':
        with pytest.raises(ValueError):
            reader.import_to_database()
    else:
        assert summary['incomplete_or_invalid'] or summary['missing_dependencies']
        assert reader.import_to_database() == 0
    assert db.search_archived_files(None) == []


def test_capacity_retry_and_exhaustion(tmp_path, monkeypatch):
    monkeypatch.setenv('FOSSILSAFE_DATA_DIR', str(tmp_path / 'data'))
    (tmp_path / 'data').mkdir(exist_ok=True)
    src = tmp_path / 'src'
    src.mkdir()
    (src / 'big').write_bytes(bytes(50))
    db = Database(str(tmp_path / 'capacity.db'))
    hardware = MagicMock()
    try:
        for i, name in enumerate(('SMALL','BIG')):
            db.add_tape(name, i+1)
            (tmp_path / name).mkdir()
        hardware.mount_ltfs.side_effect = lambda name, drive: str(tmp_path / name)
        engine = BackupEngine(db, hardware)
        engine._usable_bytes = MagicMock(side_effect=[10, 50, 1])
        jid = db.create_job('retry', source_path=str(src), tapes=['SMALL','BIG'])
        engine.start_backup_job(jid)
        assert db.get_job(jid)['status'] == 'completed'
        assert (tmp_path / 'BIG' / 'big').stat().st_size == 50
        jid = db.create_job('oversize', source_path=str(src), tapes=['SMALL'])
        engine.start_backup_job(jid)
        assert db.get_job(jid)['status'] == 'failed'
        assert not list((tmp_path / 'SMALL').iterdir())
    finally:
        db.close()


def test_multi_run_11_catalogs_zero_fk_violations_and_collision_isolation(tmp_path, monkeypatch):
    """
    Reproduce 11-catalog / 10-run multi-tape hardware layout: 11 signed v2.0 catalogs across 10 runs,
    including two distinct runs sharing source job_id=1, two barcodes (HDT041L6, XA0005L6),
    spanning + inherited incremental files, and 66 archived rows total.
    """
    import hashlib
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "signer_env"))
    mnt_a = tmp_path / "HDT041L6"
    mnt_b = tmp_path / "XA0005L6"
    (mnt_a / "FOSSILSAFE_CATALOGS").mkdir(parents=True)
    (mnt_b / "FOSSILSAFE_CATALOGS").mkdir(parents=True)

    def _make_files(prefix: str, count: int, seed_offset: int = 0):
        out = []
        for idx in range(count):
            content = f"{prefix}-{idx}-{seed_offset}".encode()
            digest = hashlib.sha256(content).hexdigest()
            rel = f"{prefix}/f{idx}.dat"
            out.append({
                "path": rel,
                "file_path": f"/src/{rel}",
                "file_path_on_tape": f"FOSSILSAFE_VERSIONS/{prefix}/{rel}",
                "size": len(content),
                "checksum": digest,
                "mtime": 1700000000.0 + idx,
            })
        return out

    # 8 single-tape runs on HDT041L6 (including TWO distinct runs with source job_id=1),
    # 1 incremental run on HDT041L6 referencing prior full files, and 1 spanned run across HDT041L6 + XA0005L6 = 11 catalogs, 10 runs, 66 files.
    specs = [
        ("set-alpha", "run-alpha-1", 1, "HDT041L6", 7, "full", []),   # source job_id=1 (#1)
        ("set-beta", "run-beta-1", 1, "HDT041L6", 7, "full", []),     # source job_id=1 (#2!)
        ("set-full", "run-full", 2, "HDT041L6", 7, "full", []),
        ("set-gzip", "run-gzip", 4, "HDT041L6", 7, "full", []),
        ("set-zstd", "run-zstd", 5, "HDT041L6", 7, "full", []),
        ("set-lz4", "run-lz4", 6, "HDT041L6", 7, "full", []),
        ("set-enc", "run-enc", 7, "HDT041L6", 7, "full", []),
        ("set-comb", "run-comb", 8, "HDT041L6", 7, "full", []),
    ]
    base_full_files = _make_files("run-full", 7)
    specs[2] = ("set-full", "run-full", 2, "HDT041L6", base_full_files, "full", [])
    # Incremental run (3 new files + 4 inherited from set-full)
    specs.append((
        "set-full",
        "run-inc",
        3,
        "HDT041L6",
        3,
        "incremental",
        [{"path": f["path"], "checksum": f["checksum"]} for f in base_full_files[:4]],
    ))

    catalogs_a = []
    for bs, rid, src_jid, bc, count_or_files, bmode, inh in specs:
        files_list = count_or_files if isinstance(count_or_files, list) else _make_files(rid, count_or_files)
        cat = {
            "version": "2.0",
            "tape_barcode": bc,
            "backup_set_id": bs,
            "run_id": rid,
            "job_id": src_jid,
            "sources": [f"/src/{bs}"],
            "backup_mode": bmode,
            "compression": "none",
            "encryption": {"enabled": False, "algorithm": "none"},
            "created_at": f"2026-12-17T12:0{len(catalogs_a)}:00Z",
            "total_files": len(files_list),
            "total_bytes": sum(f["size"] for f in files_list),
            "files": files_list,
            "inherited_files": inh,
            "tape_sequence": {
                "volume_number": 1,
                "total_volumes": 1,
                "final": True,
                "members": [bc],
                "prev_tape": None,
            },
            "chain_of_trust": {"previous_catalog_hash": None},
        }
        signed = sign_catalog(cat)
        (mnt_a / "FOSSILSAFE_CATALOGS" / f"job_{src_jid}_{rid}.json").write_text(json.dumps(signed))
        catalogs_a.append(signed)

    # Spanned 10th run: 1 file (5 MiB logical role) on HDT041L6 + 6 files on XA0005L6 = 7 files (total 66)
    span_v1 = sign_catalog({
        "version": "2.0",
        "tape_barcode": "HDT041L6",
        "backup_set_id": "set-span",
        "run_id": "run-span",
        "job_id": 10,
        "sources": ["/src/set-span"],
        "backup_mode": "full",
        "compression": "none",
        "encryption": {"enabled": False, "algorithm": "none"},
        "created_at": "2026-12-17T12:10:00Z",
        "total_files": 1,
        "total_bytes": 10,
        "files": _make_files("run-span-1", 1),
        "inherited_files": [],
        "tape_sequence": {
            "volume_number": 1,
            "total_volumes": None,
            "final": False,
            "members": None,
            "prev_tape": None,
        },
        "chain_of_trust": {"previous_catalog_hash": None},
    })
    span_v2 = sign_catalog({
        "version": "2.0",
        "tape_barcode": "XA0005L6",
        "backup_set_id": "set-span",
        "run_id": "run-span",
        "job_id": 10,
        "sources": ["/src/set-span"],
        "backup_mode": "full",
        "compression": "none",
        "encryption": {"enabled": False, "algorithm": "none"},
        "created_at": "2026-12-17T12:10:00Z",
        "total_files": 6,
        "total_bytes": 60,
        "files": _make_files("run-span-2", 6),
        "inherited_files": [],
        "tape_sequence": {
            "volume_number": 2,
            "total_volumes": 2,
            "final": True,
            "members": ["HDT041L6", "XA0005L6"],
            "prev_tape": "HDT041L6",
        },
        "chain_of_trust": {"previous_catalog_hash": span_v1["security"]["catalog_hash"]},
    })
    (mnt_a / "FOSSILSAFE_CATALOGS" / "job_10_span.json").write_text(json.dumps(span_v1))
    (mnt_b / "FOSSILSAFE_CATALOGS" / "job_10_span.json").write_text(json.dumps(span_v2))

    # Populate reader DB WITH a pre-existing unrelated job ID 1 & physical slot for HDT041L6 (XA0005L6 catalog-only)
    pop_db = Database(str(tmp_path / "populated_reader.db"))
    try:
        unrelated_jid = pop_db.create_job("preexisting-job-one", source_path="/existing/unrelated", tapes=[])
        assert unrelated_jid == 1
        pop_db.add_tape("HDT041L6", 2, alias="PreserveAlias")

        ctrl = MagicMock()
        dirs = {"HDT041L6": mnt_a, "XA0005L6": mnt_b}
        ctrl.load_and_mount_tape.side_effect = lambda tag: (True, str(dirs[tag]))
        ctrl.unmount_tape.return_value = True

        rebuild = CatalogRebuildEngine(pop_db, ctrl)
        summary = rebuild.rebuild_from_tapes(["HDT041L6", "XA0005L6"])
        assert summary["catalogs_found"] == 11
        assert summary["verified_runs"] == 10
        assert summary["total_files"] == 66
        assert not summary["incomplete_or_invalid"]
        assert not summary["missing_dependencies"]

        imported = rebuild.import_to_database()
        assert imported == 66
        assert rebuild.last_import_stats["created"] == 66
        assert rebuild.last_import_stats["matched"] == 0

        # Exact replay must be a safe no-op with matched=66, created=0
        reimported = rebuild.import_to_database(discovery_token=rebuild.discovery_token)
        assert reimported == 66
        assert rebuild.last_import_stats["created"] == 0
        assert rebuild.last_import_stats["matched"] == 66

        # Stale token rejected
        with pytest.raises(ValueError, match="snapshot"):
            rebuild.import_to_database(discovery_token="stale-token")

        # Relational integrity checks: zero FK violations, 66 files, 10 imported runs + 1 untouched job #1
        audit = pop_db.audit_catalog_integrity()
        assert audit["ok"] is True
        assert audit["integrity_check"] == "ok"
        assert audit["foreign_key_violation_count"] == 0

        assert pop_db.execute("SELECT COUNT(*) FROM archived_files").fetchone()[0] == 66
        imported_jobs = pop_db.execute("SELECT * FROM jobs WHERE is_imported = 1 ORDER BY id").fetchall()
        assert len(imported_jobs) == 10
        # Pre-existing job 1 untouched and never associated with imported archived_files
        assert pop_db.get_job(1)["name"] == "preexisting-job-one"
        assert pop_db.execute("SELECT COUNT(*) FROM archived_files WHERE job_id = 1").fetchone()[0] == 0
        # Both distinct source job_id=1 runs survived with distinct local IDs
        src1_jobs = [dict(r) for r in imported_jobs if r["source_job_id"] == 1]
        assert len(src1_jobs) == 2
        assert len({j["id"] for j in src1_jobs}) == 2

        # Pre-existing tape keeps its alias & slot; catalog-only tape is offline with slot=None
        hdt = pop_db.get_tape("HDT041L6")
        assert hdt["slot"] == 2
        assert hdt["alias"] == "PreserveAlias"
        xa = pop_db.get_tape("XA0005L6")
        assert xa["status"] == "offline"
        assert xa["slot"] is None

        # Conflicting fingerprint for already-imported run must be rejected safely
        span_v2_conflict = dict(span_v2)
        span_v2_conflict["files"] = _make_files("run-span-2", 6, seed_offset=999)
        span_v2_conflict.pop("security", None)
        span_v2_conflict = sign_catalog(span_v2_conflict)
        (mnt_b / "FOSSILSAFE_CATALOGS" / "job_10_span.json").write_text(json.dumps(span_v2_conflict))
        rebuild.rebuild_from_tapes(["HDT041L6", "XA0005L6"])
        with pytest.raises(ValueError, match="Conflicting catalog fingerprint"):
            rebuild.import_to_database()
    finally:
        pop_db.close()


def test_audit_and_safe_repair_catalog_references(tmp_path, monkeypatch):
    """audit_catalog_integrity detects FK/association bugs; repair requires verified provenance, detects conflicts, and rolls back on failure."""
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "repair_env"))
    db_path = tmp_path / "broken_legacy.db"
    db = Database(str(db_path))
    try:
        j_unrelated = db.create_job("unrelated", source_path="/other", tapes=[])
        db.execute(
            "INSERT INTO backup_sets (id, sources) VALUES (?, ?)",
            ("set-valid", '["/src"]'),
        )
        # Signed catalog proves authentic provenance for ("set-valid", "run-prov-1")
        signed_cat = sign_catalog({
            "version": "2.0",
            "job_id": 999,
            "run_id": "run-prov-1",
            "backup_set_id": "set-valid",
            "tape_barcode": "ORPHAN01",
            "sources": ["/src"],
            "files": [
                {"path": "/src/orphan.bin", "file_path_on_tape": "orphan.bin", "size": 10, "checksum": "sha1"},
                {"path": "/src/wrong_assoc.bin", "file_path_on_tape": "wrong_assoc.bin", "size": 20, "checksum": "sha2"},
            ],
        })
        pub_pem = signed_cat["security"]["public_key"]

        # Insert orphaned & misassociated rows directly (mimicking pre-remediation rebuild)
        db.execute(
            """
            INSERT INTO archived_files
            (job_id, file_path, file_name, file_extension, file_size, checksum,
             tape_barcode, file_path_on_tape, backup_set_id, catalog_run, source_job_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (999, "/src/orphan.bin", "orphan.bin", ".bin", 10, "sha1", "ORPHAN01", "orphan.bin", "set-valid", "run-prov-1", 999),
        )
        db.execute(
            """
            INSERT INTO archived_files
            (job_id, file_path, file_name, file_extension, file_size, checksum,
             tape_barcode, file_path_on_tape, backup_set_id, catalog_run, source_job_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (j_unrelated, "/src/wrong_assoc.bin", "wrong_assoc.bin", ".bin", 20, "sha2", "ORPHAN01", "wrong_assoc.bin", "set-valid", "run-prov-1", 999),
        )
        # Non-empty strings alone MUST NOT be inferred as verified provenance
        db.execute(
            """
            INSERT INTO archived_files
            (job_id, file_path, file_name, file_extension, file_size, checksum,
             tape_barcode, file_path_on_tape, backup_set_id, catalog_run)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (888, "/src/unproven.bin", "unproven.bin", ".bin", 5, "sha3", "ORPHAN02", "unproven.bin", "set-unproven", "nonempty-string-only"),
        )
        db.commit()

        # Without verified_catalogs, even non-empty catalog_run/backup_set_id stays unresolved
        dry_no_evidence = db.repair_catalog_references(dry_run=True)
        assert dry_no_evidence["planned_run_groups"] == []
        assert len(dry_no_evidence["unresolved"]) == 2

        # With verified_catalogs, verified run is planned while unproven stays unresolved
        dry = db.repair_catalog_references(
            dry_run=True,
            verified_catalogs=[signed_cat],
            trusted_public_keys=[pub_pem],
        )
        assert dry["dry_run"] is True
        assert dry["audit_before"]["ok"] is False
        assert dry["audit_before"]["foreign_key_violation_count"] > 0
        assert len(dry["audit_before"]["misassociated_files"]) == 1
        assert dry["planned_run_groups"] == ["set-valid::run-prov-1"]
        assert any(u.get("run_id") == "nonempty-string-only" for u in dry["unresolved"])

        # Conflicting source_job_id against signed catalog is flagged as conflict
        db.execute("UPDATE archived_files SET source_job_id = 777 WHERE file_path = '/src/wrong_assoc.bin'")
        db.commit()
        dry_conflict = db.repair_catalog_references(
            dry_run=True,
            verified_catalogs=[signed_cat],
            trusted_public_keys=[pub_pem],
        )
        assert dry_conflict["planned_run_groups"] == []
        assert any("source_job_id=777 conflicts" in c["reason"] for c in dry_conflict["conflicts"])

        # Restore consistent source_job_id and remove unproven row before strict FK repair commit check
        db.execute("UPDATE archived_files SET source_job_id = 999 WHERE file_path = '/src/wrong_assoc.bin'")
        db.execute("DELETE FROM archived_files WHERE file_path = '/src/unproven.bin'")
        db.commit()

        # Inject a failure mid-transaction and verify full rollback + intact pre-repair backup
        import sqlite3
        db.execute("CREATE TRIGGER abort_repair_update BEFORE UPDATE ON archived_files BEGIN SELECT RAISE(ABORT, 'injected repair fault'); END")
        db.commit()
        with pytest.raises(sqlite3.IntegrityError, match="injected repair fault"):
            db.repair_catalog_references(
                dry_run=False,
                verified_catalogs=[signed_cat],
                trusted_public_keys=[pub_pem],
            )
        assert db.execute("SELECT COUNT(*) FROM tapes WHERE barcode = 'ORPHAN01'").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM jobs WHERE imported_run_id = 'run-prov-1'").fetchone()[0] == 0
        db.execute("DROP TRIGGER abort_repair_update")
        db.commit()

        # Real verified repair succeeds cleanly
        rep = db.repair_catalog_references(
            dry_run=False,
            verified_catalogs=[signed_cat],
            trusted_public_keys=[pub_pem],
        )
        assert rep["dry_run"] is False
        assert rep["backup_path"] and os.path.exists(rep["backup_path"])
        assert rep["repaired_files"] == 2
        assert rep["created_jobs"] == 1
        assert rep["created_tapes"] == 1
        assert rep["audit_after"]["ok"] is True
        assert rep["audit_after"]["foreign_key_violation_count"] == 0
        assert db.get_tape("ORPHAN01")["status"] == "offline"
        assert db.get_job(j_unrelated)["name"] == "unrelated"
        repaired_job = db.execute("SELECT imported_signer_key_id, imported_fingerprint FROM jobs WHERE imported_run_id = 'run-prov-1'").fetchone()
        assert repaired_job["imported_signer_key_id"] not in ("repaired", "unsigned", "")
        assert not repaired_job["imported_fingerprint"].startswith("repaired:")
    finally:
        db.close()



def test_portable_spanning_and_independent_copy(rig, tmp_path):
    import csv
    import hashlib
    import shutil
    import subprocess
    from backend.portable_recovery import validate_existing, FILES
    dirs, _, _ = rig
    restored = tmp_path / "plain"
    restored.mkdir()
    for tag, root in dirs.items():
        assert validate_existing(root, tag) == set(FILES)
        guide = (root / "FOSSILSAFE_README.txt").read_text()
        assert tag in guide and "LAST" in guide
        if tag == "LAST":
            assert "FIRST, LAST" in guide
        if shutil.which("sha256sum"):
            subprocess.run(["sha256sum", "-c", "FOSSILSAFE_CHECKSUMS.sha256"], cwd=root, check=True)
        with (root / "FOSSILSAFE_MANIFEST.csv").open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                raw = (root / row["stored_path"]).read_bytes()
                assert hashlib.sha256(raw).hexdigest() == row["original_sha256"] == row["stored_sha256"]
                (restored / row["original_path"]).write_bytes(raw)
    assert {p.name: p.read_bytes() for p in restored.iterdir()} == {
        p.name: p.read_bytes() for p in (tmp_path / "src").iterdir()
    }


def test_portable_metadata_mutation_and_removal(rig):
    from backend.portable_recovery import validate_existing, FILES, INDEX
    from backend.catalog_security import verify_catalog
    dirs, reader, _ = rig
    root = dirs["FIRST"]
    job = next((root / "FOSSILSAFE_CATALOGS").glob("*.json"))
    for signed in (job, root / INDEX, root / "FOSSILSAFE_CATALOG.json"):
        assert verify_catalog(json.loads(signed.read_bytes()))[0], signed.name
    for path in [root / n for n in (*FILES, INDEX, "FOSSILSAFE_CATALOG.json")] + [job]:
        original = path.read_bytes()
        path.write_bytes(original + b"!")
        with pytest.raises(ValueError):
            validate_existing(root, "FIRST")
        path.unlink()
        with pytest.raises(ValueError):
            validate_existing(root, "FIRST")
        path.write_bytes(original)
    forged = json.loads(job.read_bytes())
    forged["security"]["signing_key_id"] = "spoofed"
    assert not verify_catalog(forged)[0]
    del forged["security"]["signing_key_id"]
    assert not verify_catalog(forged)[0]
    import hashlib
    sec = forged["security"]
    sec["public_key"] += "\n"
    sec["signing_key_id"] = "appliance_key_" + hashlib.sha256(sec["public_key"].encode()).hexdigest()[:12]
    assert not verify_catalog(forged)[0]
    for name in (*FILES, INDEX):
        (root / name).unlink()
    with pytest.raises(ValueError, match="Missing portable"):
        validate_existing(root, "FIRST")
    assert reader.rebuild_from_tapes(list(dirs))["trust_summary"]["untrusted"] >= 1
