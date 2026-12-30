import hashlib
import json
import os
import tempfile
from pathlib import Path
from unittest.mock import Mock

from flask import Flask

from backend.advanced_restore import AdvancedRestoreEngine
from backend.auth import init_auth
from backend.catalog_security import sign_catalog
from backend.database import Database
from backend.routes.backup_sets import backup_sets_bp
from backend.routes.external_catalog import external_catalog_bp
from backend.routes.recovery import recovery_bp
from backend.routes.restore import restore_bp
from backend.services.restore_service import RestoreService


def _build_app(db, tape_controller=None, restore_service=None, job_service=None):
    auth = init_auth(db)
    auth.create_user("admin", "adminpass123", "admin")
    token = auth.login("admin", "adminpass123")
    headers = {"Authorization": f"Bearer {token}"}

    app = Flask(__name__)
    app.config["TESTING"] = True
    app.db = db
    app.tape_controller = tape_controller or Mock()
    app.restore_service = restore_service
    app.job_service = job_service or Mock()
    app.register_blueprint(recovery_bp)
    app.register_blueprint(restore_bp)
    app.register_blueprint(external_catalog_bp)
    app.register_blueprint(backup_sets_bp)
    app.auth = auth
    return app.test_client(), headers


def test_recovery_routes_filter_cleaning_media_and_enforce_contracts(tmp_path):
    db = Database(str(tmp_path / "recovery.db"))
    db.update_tape_inventory([
        {"barcode": "HDA044L6", "slot": 1, "status": "available", "ltfs_formatted": True},
        {"barcode": "CLN119CU", "slot": 16, "status": "available", "is_cleaning_tape": True, "cleaning_remaining_uses": 50},
    ])

    tape_controller = Mock()
    tape_controller.inventory.return_value = [
        {"barcode": "HDA044L6", "slot": 1, "status": "available", "is_cleaning_tape": False},
        {"barcode": "CLN119CU", "slot": 16, "status": "available", "is_cleaning_tape": True},
        {"barcode": "", "slot": None, "status": "offline", "is_placeholder": True},
    ]
    empty_mount = tmp_path / "empty_ltfs"
    empty_mount.mkdir()
    tape_controller.load_and_mount_tape.return_value = (True, str(empty_mount))
    tape_controller.unmount_tape.return_value = True

    job_service = Mock()
    job_service.create_internal_job.return_value = 901

    restore_svc = RestoreService(db, Mock(), Mock(), tape_controller)
    client, headers = _build_app(db, tape_controller, restore_svc, job_service)

    # Rejects cleaning barcode on scan-tape and emergency-dump
    res_scan_cln = client.post("/api/recovery/scan-tape", json={"tape_barcode": "CLN119CU"}, headers=headers)
    assert res_scan_cln.status_code == 400

    res_dump_cln = client.post(
        "/api/recovery/emergency-dump",
        json={"barcode": "CLN119CU", "destination": "/tmp/dump_test"},
        headers=headers,
    )
    assert res_dump_cln.status_code == 400

    # Blank LTFS tape without catalog returns honest 404
    res_blank = client.post("/api/recovery/scan-tape", json={"tape_barcode": "HDA044L6"}, headers=headers)
    assert res_blank.status_code == 404

    # scan_all filters out CLN119CU and empty placeholders
    res_rebuild = client.post("/api/recovery/rebuild", json={"scan_all": True}, headers=headers)
    assert res_rebuild.status_code == 200
    assert res_rebuild.get_json()["data"]["tapes_scanned"] == 1
    assert tape_controller.load_and_mount_tape.call_args_list[-1][0][0] == "HDA044L6"

    # Canonical emergency-dump contract creates job
    with tempfile.TemporaryDirectory(dir="/tmp") as dest_dir:
        res_dump_ok = client.post(
            "/api/recovery/emergency-dump",
            json={"barcode": "HDA044L6", "destination": dest_dir},
            headers=headers,
        )
        assert res_dump_ok.status_code == 200
        assert res_dump_ok.get_json()["data"]["job_id"] == 901

    # System restore without recovery kit parameters returns 400 invalid_request
    res_sys = client.post(
        "/api/restore",
        json={"restoreType": "system", "destination": "/var/lib/fossilsafe/restore", "confirm": True},
        headers=headers,
    )
    assert res_sys.status_code == 400
    assert res_sys.get_json()["error"]["code"] == "invalid_request"


def test_simulated_catalog_rebuild_import_and_checksummed_restore(tmp_path, monkeypatch):
    monkeypatch.setenv("FOSSILSAFE_DATA_DIR", str(tmp_path / "appliance_data"))
    db = Database(str(tmp_path / "rebuild_restore.db"))
    db.update_tape_inventory([
        {"barcode": "TAPE01L6", "slot": 1, "status": "available", "ltfs_formatted": True},
    ])

    mount_dir = tmp_path / "ltfs_mount_TAPE01L6"
    data_subdir = mount_dir / "srv" / "docs"
    data_subdir.mkdir(parents=True)
    payload = b"FossilSafe verified disaster recovery payload!\n"
    payload_sha = hashlib.sha256(payload).hexdigest()
    (data_subdir / "recovery.txt").write_bytes(payload)

    catalogs_dir = mount_dir / "FOSSILSAFE_CATALOGS"
    catalogs_dir.mkdir(parents=True)
    catalog_doc = {
        "job_id": 42,
        "backup_set_id": "set-dr-01",
        "tape_barcode": "TAPE01L6",
        "total_files": 1,
        "total_bytes": len(payload),
        "sources": [{"id": "src1", "path": "/srv/docs"}],
        "files": [
            {
                "file_path": "/srv/docs/recovery.txt",
                "file_path_on_tape": "srv/docs/recovery.txt",
                "file_size": len(payload),
                "checksum": payload_sha,
            }
        ],
    }
    catalog_doc = sign_catalog(catalog_doc)
    (catalogs_dir / "job_42.json").write_text(json.dumps(catalog_doc))

    tape_controller = Mock()
    tape_controller.load_and_mount_tape.return_value = (True, str(mount_dir))
    tape_controller.load_tape.return_value = True
    tape_controller.unload_tape.return_value = True
    tape_controller.mount_ltfs.return_value = str(mount_dir)
    tape_controller.unmount_ltfs.return_value = True
    tape_controller.unmount_tape.return_value = True
    tape_controller.get_mount_point.return_value = str(mount_dir)
    tape_controller.current_tape_barcode = "TAPE01L6"

    client, headers = _build_app(db, tape_controller)

    res_scan = client.post("/api/recovery/scan-tape", json={"tape_barcode": "TAPE01L6"}, headers=headers)
    assert res_scan.status_code == 200
    scan_data = res_scan.get_json()["data"]
    assert scan_data["trust_level"] == "trusted"
    discovery_token = scan_data.get("discovery_token")
    assert isinstance(discovery_token, str) and len(discovery_token) >= 32

    # Omitted or stale discovery_token must be rejected
    res_missing = client.post("/api/recovery/import", json={}, headers=headers)
    assert res_missing.status_code == 400
    assert res_missing.get_json()["error"]["code"] == "missing_discovery_token"

    res_stale = client.post("/api/recovery/import", json={"discovery_token": "wrong-token"}, headers=headers)
    assert res_stale.status_code == 409
    assert res_stale.get_json()["error"]["code"] == "stale_discovery_token"

    # Cross-session admin token must not consume another session's staged discovery
    other_token = client.application.auth.login("admin", "adminpass123")
    res_other = client.post(
        "/api/recovery/import",
        json={"discovery_token": discovery_token},
        headers={"Authorization": f"Bearer {other_token}"},
    )
    assert res_other.status_code == 409
    assert res_other.get_json()["error"]["code"] == "stale_or_cross_session_discovery"

    res_import = client.post("/api/recovery/import", json={"discovery_token": discovery_token}, headers=headers)
    assert res_import.status_code == 200
    assert res_import.get_json()["data"]["files_imported"] == 1

    # Verify DB now holds the imported file and execute real checksum-verified restore to /tmp
    found = db.search_archived_files(query="recovery.txt", limit=10)
    assert len(found) == 1
    engine = AdvancedRestoreEngine(db, tape_controller, Mock())
    with tempfile.TemporaryDirectory(dir="/tmp") as restore_dest:
        restore_id = db.create_restore_job(
            files=[
                {
                    "id": found[0]["id"],
                    "file_path": found[0]["file_path"],
                    "file_path_on_tape": found[0]["file_path_on_tape"],
                    "file_size": len(payload),
                    "checksum": payload_sha,
                    "tape_barcode": "TAPE01L6",
                }
            ],
            destination=restore_dest,
            file_ids=[found[0]["id"]],
            metadata={"allow_overwrite": True, "simulation_mode": False},
        )
        ok = engine.execute_restore_with_prompts(restore_id, simulation_mode=False)
        assert ok is True
        restored = Path(restore_dest) / "recovery.txt"
        if not restored.exists():
            restored = Path(restore_dest) / "srv" / "docs" / "recovery.txt"
        assert restored.exists()
        assert hashlib.sha256(restored.read_bytes()).hexdigest() == payload_sha


def test_backup_set_graph_preserves_verified_trust_and_external_file_import(tmp_path):
    db = Database(str(tmp_path / "graph_and_ext.db"))
    db.update_tape_inventory([
        {"barcode": "VER001L6", "slot": 1, "status": "available", "ltfs_formatted": True},
        {"barcode": "RAW002L6", "slot": 2, "status": "available", "ltfs_formatted": True},
    ])
    db.execute(
        "UPDATE tapes SET ltfs_verified_at = '2026-12-16T08:00:00Z', trust_status = 'verified' WHERE barcode = ?",
        ("VER001L6",),
    )
    db.execute(
        "INSERT INTO backup_sets (id, sources) VALUES (?, ?)",
        ("set-graph-1", json.dumps(["/data"])),
    )
    db.execute(
        """
        INSERT INTO backup_snapshots (backup_set_id, job_id, manifest_path, total_files, total_bytes, tape_map, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        ("set-graph-1", 11, "/tmp/m.json", 2, 2048, json.dumps({"VER001L6": 1, "RAW002L6": 1}), "2026-12-16T09:00:00Z"),
    )

    client, headers = _build_app(db)
    res_graph = client.get("/api/backup-sets/set-graph-1/graph", headers=headers)
    assert res_graph.status_code == 200
    nodes = res_graph.get_json()["data"]["graph"]["nodes"]
    trust_by_label = {n["label"]: n.get("trust") for n in nodes if n["type"] == "tape"}
    assert trust_by_label["VER001L6"] == "verified"
    assert trust_by_label["RAW002L6"] == "online"

    # External catalog JSON import endpoint
    ext_payload = {
        "export_date": "2026-12-16T12:00:00Z",
        "backup_sets": [
            {
                "backup_set_id": "set-ext-99",
                "sources": [{"id": "s1", "path": "/ext"}],
                "files": [
                    {
                        "path": "/ext/manifest.bin",
                        "file_size": 128,
                        "checksum": "abcd",
                        "tape_barcode": "VER001L6",
                        "job_id": 99,
                    }
                ],
            }
        ],
    }
    res_untrusted = client.post("/api/catalog/import-file", json={"catalog": ext_payload}, headers=headers)
    assert res_untrusted.status_code == 400
    assert res_untrusted.get_json()["error"]["code"] == "untrusted_catalog"

    res_ext = client.post(
        "/api/catalog/import-file",
        json={"catalog": ext_payload, "allow_untrusted": True},
        headers=headers,
    )
    assert res_ext.status_code == 200
    assert res_ext.get_json()["data"]["catalog_info"]["total_files"] == 1
