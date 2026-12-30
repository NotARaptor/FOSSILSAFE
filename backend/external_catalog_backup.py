"""
External catalog backup service.
Periodically backs up the entire catalog to dedicated external tapes for off-site storage.
"""
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from backend.catalog_security import sign_catalog
from backend import config_store
from backend.smb_client import SMBClient

try:
    import boto3
    from botocore.exceptions import ClientError
except ImportError:
    boto3 = None
    ClientError = None

logger = logging.getLogger(__name__)

_SAFE_SEGMENT_RE = re.compile(r'^[A-Za-z0-9._-]+$')


def _sha256_file(path: str) -> str:
    hasher = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            hasher.update(chunk)
    return hasher.hexdigest()


def _safe_child_path(base_dir: Path, *parts: str) -> Path:
    """Resolve child path under base_dir, rejecting traversal and symlinks."""
    resolved_base = base_dir.resolve()
    current = resolved_base
    for part in parts:
        if not part or part in ('.', '..') or '/' in part or '\\' in part or not _SAFE_SEGMENT_RE.match(part):
            raise ValueError(f"Unsafe path component: {part!r}")
        current = current / part
        if current.exists() and current.is_symlink():
            raise ValueError(f"Symlink rejected in path: {current}")
    resolved_target = current.resolve()
    if resolved_base != resolved_target and resolved_base not in resolved_target.parents:
        raise ValueError(f"Path traversal rejected: {resolved_target}")
    return current


def _atomic_write_bytes(target_path: Path, data: bytes, mode: int = 0o600) -> None:
    target_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix='.tmp_dr_', dir=str(target_path.parent))
    try:
        with os.fdopen(fd, 'wb') as handle:
            handle.write(data)
        os.chmod(tmp_name, mode)
        os.replace(tmp_name, target_path)
    except Exception:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)
        raise


class ExternalCatalogBackup:
    """Manages external catalog backups to dedicated tapes."""
    
    def __init__(self, db, tape_controller):
        self.db = db
        self.tape_controller = tape_controller
    
    def create_full_catalog_export(self) -> Dict:
        """
        Export entire catalog to a single JSON structure, including snapshot
        manifests so incremental chains survive DB/catalog recovery.
        """
        logger.info("Creating full catalog export")
        
        backup_sets = self.db.execute("""
            SELECT id as backup_set_id, sources, created_at
            FROM backup_sets
            ORDER BY created_at DESC
        """).fetchall()
        
        export = {
            'export_version': '1.1',
            'export_date': datetime.utcnow().isoformat() + 'Z',
            'appliance_info': self._get_appliance_info(),
            'backup_sets': [],
            'total_files': 0,
            'total_bytes': 0
        }
        
        for backup_set in backup_sets:
            backup_set_id = backup_set['backup_set_id']
            
            snapshots = self.db.execute("""
                SELECT id, job_id, manifest_path, created_at, total_files, total_bytes, tape_map
                FROM backup_snapshots
                WHERE backup_set_id = ?
                ORDER BY created_at DESC, id DESC
            """, (backup_set_id,)).fetchall()

            snapshot_records = []
            for s in snapshots:
                s_dict = dict(s)
                if s_dict.get('tape_map') and isinstance(s_dict['tape_map'], str):
                    try:
                        s_dict['tape_map'] = json.loads(s_dict['tape_map'])
                    except Exception:
                        s_dict['tape_map'] = {}
                m_path = s_dict.get('manifest_path') or ''
                s_dict['manifest_filename'] = os.path.basename(m_path) if m_path else f"job_{s_dict.get('job_id', 0)}.json"
                if m_path and os.path.isfile(m_path) and not os.path.islink(m_path):
                    try:
                        with open(m_path, 'r') as mf:
                            s_dict['manifest'] = json.load(mf)
                    except Exception as manifest_err:
                        logger.warning(f"Failed to read snapshot manifest {m_path}: {manifest_err}")
                snapshot_records.append(s_dict)
            
            files = self.db.execute("""
                SELECT DISTINCT file_path, file_name, file_extension, file_size, file_mtime,
                                checksum, tape_barcode, file_path_on_tape, tape_position,
                                is_encrypted, job_id
                FROM archived_files
                WHERE backup_set_id = ?
                   OR job_id IN (SELECT id FROM jobs WHERE backup_set_id = ?)
            """, (backup_set_id, backup_set_id)).fetchall()
            
            backup_set_data = {
                'backup_set_id': backup_set_id,
                'sources': json.loads(backup_set['sources']) if isinstance(backup_set['sources'], str) else backup_set['sources'],
                'created_at': backup_set['created_at'],
                'snapshots': snapshot_records,
                'files': [
                    {
                        'path': f['file_path'],
                        'file_name': f['file_name'],
                        'file_extension': f['file_extension'],
                        'size': f['file_size'],
                        'mtime': f['file_mtime'],
                        'checksum': f['checksum'],
                        'tape_barcode': f['tape_barcode'],
                        'file_path_on_tape': f['file_path_on_tape'],
                        'tape_position': f['tape_position'],
                        'is_encrypted': bool(f['is_encrypted']),
                        'job_id': f['job_id'],
                    }
                    for f in files
                ],
                'file_count': len(files),
                'total_bytes': sum((f['file_size'] or 0) for f in files)
            }
            
            export['backup_sets'].append(backup_set_data)
            export['total_files'] += len(files)
            export['total_bytes'] += backup_set_data['total_bytes']
        
        logger.info(f"Catalog export complete: {len(backup_sets)} backup sets, {export['total_files']} files")
        return export
    
    def _get_appliance_info(self) -> Dict:
        """Get appliance identification info."""
        try:
            import socket
            hostname = socket.gethostname()
        except Exception:
            hostname = 'unknown'
        
        return {
            'hostname': hostname,
            'export_type': 'full_catalog',
            'fossilsafe_version': '1.0'
        }
    
    def write_catalog_to_tape(self, tape_barcode: str) -> Tuple[bool, str]:
        """
        Write full catalog export, SQLite database backup, snapshot manifests,
        and configuration to external tape for Disaster Recovery.
        """
        from backend.drive_reservations import drive_reservations
        mounted = False
        local_cloud_copy = None
        owner_id = f"ext_cat_write:{tape_barcode}"
        acquired_res, busy_reason = drive_reservations.acquire(0, "external_catalog", owner_id, detail=tape_barcode)
        if not acquired_res:
            return False, busy_reason or "Drive 0 is busy"

        try:
            logger.info(f"Writing external catalog backup to tape {tape_barcode}")
            
            success, mount_point = self.tape_controller.load_and_mount_tape(tape_barcode)
            if not success:
                return False, f"Failed to mount tape: {mount_point}"
            mounted = True

            dr_artifacts: Dict[str, object] = {}

            # 1. DR: Copy consistent SQLite database via online backup API
            try:
                if hasattr(self.db, 'db_path') and self.db.db_path and os.path.exists(self.db.db_path):
                    logger.info(f"Creating consistent SQLite backup from {self.db.db_path}")
                    fd, tmp_db_path = tempfile.mkstemp(prefix='fossilsafe_dr_db_', suffix='.db')
                    os.close(fd)
                    try:
                        src_conn = sqlite3.connect(self.db.db_path)
                        dst_conn = sqlite3.connect(tmp_db_path)
                        try:
                            src_conn.backup(dst_conn)
                        finally:
                            dst_conn.close()
                            src_conn.close()
                        dest_db = os.path.join(mount_point, 'fossilsafe_dr.db')
                        shutil.copy2(tmp_db_path, dest_db)
                        dr_artifacts['db_sha256'] = _sha256_file(dest_db)
                        src_head = f"{self.db.db_path}.audit-head"
                        if os.path.isfile(src_head) and not os.path.islink(src_head):
                            dest_head = os.path.join(mount_point, 'fossilsafe_dr.db.audit-head')
                            shutil.copy2(src_head, dest_head)
                            dr_artifacts['audit_head_sha256'] = _sha256_file(dest_head)
                    finally:
                        if os.path.exists(tmp_db_path):
                            os.unlink(tmp_db_path)
                else:
                    logger.warning("Database path not found, skipping DB dump")
            except Exception as e:
                logger.error(f"Failed to copy database file: {e}")
                dr_artifacts['db_error'] = str(e)
                dr_artifacts['incomplete'] = True

            # 2. DR: Copy configuration
            try:
                config_path = config_store.get_config_path()
                if config_path and os.path.exists(config_path) and not os.path.islink(config_path):
                    logger.info(f"Copying config from {config_path} to tape")
                    dest_cfg = os.path.join(mount_point, 'config_backup.json')
                    shutil.copy2(config_path, dest_cfg)
                    dr_artifacts['config_sha256'] = _sha256_file(dest_cfg)
            except Exception as e:
                logger.error(f"Failed to copy config file: {e}")

            # 3. DR: Copy backup-snapshots manifests
            snapshots_hashes: Dict[str, str] = {}
            try:
                snapshots_src = Path(config_store.get_data_dir()) / 'backup-snapshots'
                snapshots_dst = Path(mount_point) / 'backup-snapshots'
                if snapshots_src.is_dir() and not snapshots_src.is_symlink():
                    for set_dir in sorted(snapshots_src.iterdir()):
                        if set_dir.is_symlink() or not set_dir.is_dir():
                            continue
                        safe_set = set_dir.name
                        for mf in sorted(set_dir.glob('*.json')):
                            if mf.is_symlink() or not mf.is_file():
                                continue
                            target_mf = _safe_child_path(snapshots_dst, safe_set, mf.name)
                            target_mf.parent.mkdir(parents=True, exist_ok=True)
                            shutil.copy2(mf, target_mf)
                            rel_key = f"{safe_set}/{mf.name}"
                            snapshots_hashes[rel_key] = _sha256_file(str(target_mf))
            except Exception as e:
                logger.error(f"Failed to copy backup snapshots: {e}")

            dr_artifacts['snapshots_count'] = len(snapshots_hashes)
            dr_artifacts['snapshots_hashes'] = snapshots_hashes

            # 4. Signed JSON Catalog Export (includes dr_artifacts hashes under signature)
            catalog_export = self.create_full_catalog_export()
            catalog_export['dr_artifacts'] = dr_artifacts

            try:
                signed_export = sign_catalog(catalog_export)
            except Exception as e:
                logger.warning(f"Failed to sign catalog export: {e}")
                signed_export = catalog_export

            serialized_export = json.dumps(signed_export, indent=2)
            catalog_path = os.path.join(mount_point, 'FOSSILSAFE_EXTERNAL_CATALOG.json')
            with open(catalog_path, 'w') as f:
                f.write(serialized_export)

            # Keep a local temp copy for cloud sync after tape unmount
            fd, local_cloud_copy = tempfile.mkstemp(prefix='fossilsafe_ext_cat_', suffix='.json')
            with os.fdopen(fd, 'w') as f:
                f.write(serialized_export)

            # Write metadata file
            metadata = {
                'backup_type': 'external_catalog_dr',
                'created_at': datetime.utcnow().isoformat() + 'Z',
                'tape_barcode': tape_barcode,
                'total_backup_sets': len(catalog_export['backup_sets']),
                'total_files': catalog_export['total_files'],
                'total_bytes': catalog_export['total_bytes'],
                'dr_included': True,
                'dr_artifacts': dr_artifacts,
            }
            
            metadata_path = os.path.join(mount_point, 'CATALOG_METADATA.json')
            with open(metadata_path, 'w') as f:
                json.dump(metadata, f, indent=2)

            # Unmount before cloud sync / DB commit
            self.tape_controller.unmount_tape(tape_barcode)
            mounted = False

            # Record in database
            self.db.execute("""
                INSERT INTO external_catalog_backups 
                (tape_barcode, created_at, backup_sets_count, files_count, bytes_total)
                VALUES (?, ?, ?, ?, ?)
            """, (
                tape_barcode,
                datetime.utcnow().isoformat(),
                len(catalog_export['backup_sets']),
                catalog_export['total_files'],
                catalog_export['total_bytes']
            ))
            self.db.commit()
            
            logger.info(f"External catalog backup complete: {catalog_export['total_files']} files on tape {tape_barcode}")
            
            # Cloud Sync Integration (uses local temp file, not unmounted tape path)
            try:
                self.sync_catalog_to_cloud(local_cloud_copy)
            except Exception as e:
                logger.error(f"Cloud sync failed after tape export: {e}")
                
            return True, f"Catalog backed up to tape {tape_barcode}"
            
        except Exception as e:
            logger.exception("Failed to write external catalog backup")
            return False, str(e)
        finally:
            if mounted:
                try:
                    self.tape_controller.unmount_tape(tape_barcode)
                except Exception:
                    pass
            drive_reservations.release(0, owner_id)
            if local_cloud_copy and os.path.exists(local_cloud_copy):
                try:
                    os.unlink(local_cloud_copy)
                except Exception:
                    pass
    
    def _restore_snapshots_from_mount(
        self,
        mount_point: str,
        snapshots_hashes: Dict[str, str],
    ) -> int:
        """Restore snapshot JSON manifests from tape into configured data dir."""
        snapshots_src = Path(mount_point) / 'backup-snapshots'
        if not snapshots_src.is_dir() or snapshots_src.is_symlink():
            return 0
        snapshots_dst = Path(config_store.get_data_dir()) / 'backup-snapshots'
        restored = 0
        for set_dir in sorted(snapshots_src.iterdir()):
            if set_dir.is_symlink() or not set_dir.is_dir():
                continue
            safe_set = set_dir.name
            for mf in sorted(set_dir.glob('*.json')):
                if mf.is_symlink() or not mf.is_file():
                    continue
                rel_key = f"{safe_set}/{mf.name}"
                expected_hash = snapshots_hashes.get(rel_key)
                if expected_hash and _sha256_file(str(mf)) != expected_hash:
                    raise ValueError(f"Snapshot manifest checksum mismatch: {rel_key}")
                raw_bytes = mf.read_bytes()
                parsed = json.loads(raw_bytes.decode('utf-8'))
                if not isinstance(parsed, dict):
                    raise ValueError(f"Invalid snapshot manifest JSON object: {rel_key}")
                target_path = _safe_child_path(snapshots_dst, safe_set, mf.name)
                _atomic_write_bytes(target_path, raw_bytes, mode=0o600)
                restored += 1
        return restored

    def _restore_embedded_snapshots(self, catalog_data: Dict) -> int:
        """Write embedded snapshot manifests from JSON catalog export if present."""
        snapshots_dst = Path(config_store.get_data_dir()) / 'backup-snapshots'
        restored = 0
        for backup_set in catalog_data.get('backup_sets', []):
            backup_set_id = backup_set.get('backup_set_id')
            if not backup_set_id:
                continue
            for snap in backup_set.get('snapshots', []):
                manifest_obj = snap.get('manifest')
                if not isinstance(manifest_obj, dict):
                    continue
                filename = snap.get('manifest_filename') or f"job_{snap.get('job_id', 0)}.json"
                target_path = _safe_child_path(snapshots_dst, str(backup_set_id), str(filename))
                _atomic_write_bytes(
                    target_path,
                    json.dumps(manifest_obj, indent=2, sort_keys=True).encode('utf-8'),
                    mode=0o600,
                )
                restored += 1
        return restored

    def _rebase_restored_snapshot_paths(self) -> None:
        """Update restored backup_snapshots.manifest_path rows to current data dir."""
        snapshots_dst = Path(config_store.get_data_dir()) / 'backup-snapshots'
        rows = self.db.execute(
            "SELECT id, backup_set_id, manifest_path FROM backup_snapshots"
        ).fetchall()
        updates = []
        for row in rows:
            set_id = row['backup_set_id']
            old_path = row['manifest_path'] or ''
            if not set_id or not old_path:
                continue
            filename = os.path.basename(old_path)
            if not filename:
                continue
            try:
                candidate = _safe_child_path(snapshots_dst, str(set_id), filename)
            except ValueError:
                continue
            if candidate.exists() and str(candidate) != old_path:
                updates.append((str(candidate), row['id']))
        if updates:
            for new_path, snap_id in updates:
                self.db.execute(
                    "UPDATE backup_snapshots SET manifest_path = ? WHERE id = ?",
                    (new_path, snap_id),
                )
            self.db.commit()

    def restore_from_external_catalog(
        self,
        tape_barcode: str,
        restore_db: bool = True,
        restore_config: bool = True,
        restore_snapshots: bool = True,
        allow_untrusted: bool = False,
        allow_external: bool = False,
    ) -> Tuple[bool, str, Optional[Dict]]:
        """
        Read, verify, and restore external DR backup (database, config, snapshot
        manifests, and JSON catalog) from tape.
        """
        from backend.drive_reservations import drive_reservations
        mounted = False
        tmp_verified_db = None
        owner_id = f"ext_cat_restore:{tape_barcode}"
        acquired_res, busy_reason = drive_reservations.acquire(0, "external_catalog", owner_id, detail=tape_barcode)
        if not acquired_res:
            return False, busy_reason or "Drive 0 is busy", None

        try:
            logger.info(f"Reading external catalog from tape {tape_barcode}")
            
            success, mount_point = self.tape_controller.load_and_mount_tape(tape_barcode)
            if not success:
                return False, f"Failed to mount tape: {mount_point}", None
            mounted = True
            
            catalog_path = os.path.join(mount_point, 'FOSSILSAFE_EXTERNAL_CATALOG.json')
            if not os.path.exists(catalog_path):
                return False, "No external catalog found on tape", None
            if os.path.islink(catalog_path):
                return False, "Refusing symlinked external catalog on tape", None
            
            with open(catalog_path, 'r') as f:
                catalog_data = json.load(f)
            
            from backend.catalog_security import verify_catalog, get_trust_level
            is_valid, message = verify_catalog(catalog_data, allow_external=allow_external)
            trust_level = get_trust_level(catalog_data, allow_external=allow_external)

            if not is_valid and not (allow_untrusted and trust_level == 'unsigned'):
                logger.error(f"Refusing DR restore from untrusted catalog on {tape_barcode}: {message}")
                return False, f"Catalog signature verification failed: {message}", None

            dr_artifacts = catalog_data.get('dr_artifacts') or {}
            if not dr_artifacts and allow_untrusted:
                meta_path = os.path.join(mount_point, 'CATALOG_METADATA.json')
                if os.path.exists(meta_path) and not os.path.islink(meta_path):
                    try:
                        with open(meta_path, 'r') as mf:
                            dr_artifacts = (json.load(mf) or {}).get('dr_artifacts') or {}
                    except Exception:
                        dr_artifacts = {}

            summary = {
                'trust_level': trust_level,
                'db_restored': False,
                'config_restored': False,
                'snapshots_restored': 0,
                'db_backup_path': None,
                'config_backup_path': None,
            }
            ts_label = datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')

            # 1. Verify and stage DR database BEFORE modifying local state
            tape_db_path = os.path.join(mount_point, 'fossilsafe_dr.db')
            if restore_db and os.path.exists(tape_db_path) and getattr(self.db, 'db_path', None) and self.db.db_path != ':memory:':
                if os.path.islink(tape_db_path):
                    return False, "Refusing symlinked DR database on tape", None
                expected_db_sha = dr_artifacts.get('db_sha256')
                if not expected_db_sha and not allow_untrusted:
                    return False, "Signed catalog is missing db_sha256 for DR database verification", None
                if expected_db_sha and _sha256_file(tape_db_path) != expected_db_sha:
                    return False, "DR database checksum mismatch against signed catalog", None
                fd, tmp_verified_db = tempfile.mkstemp(prefix='fossilsafe_dr_verify_', suffix='.db')
                os.close(fd)
                shutil.copy2(tape_db_path, tmp_verified_db)
                check_conn = sqlite3.connect(tmp_verified_db)
                try:
                    integrity_row = check_conn.execute("PRAGMA integrity_check").fetchone()
                    if not integrity_row or integrity_row[0] != 'ok':
                        return False, f"DR database failed integrity check: {integrity_row}", None
                finally:
                    check_conn.close()

            # 2. Verify DR config BEFORE modifying local state
            tape_cfg_path = os.path.join(mount_point, 'config_backup.json')
            verified_cfg_bytes = None
            if restore_config and os.path.exists(tape_cfg_path):
                if os.path.islink(tape_cfg_path):
                    return False, "Refusing symlinked DR config on tape", None
                expected_cfg_sha = dr_artifacts.get('config_sha256')
                if not expected_cfg_sha and not allow_untrusted:
                    return False, "Signed catalog is missing config_sha256 for DR config verification", None
                if expected_cfg_sha and _sha256_file(tape_cfg_path) != expected_cfg_sha:
                    return False, "DR config checksum mismatch against signed catalog", None
                verified_cfg_bytes = Path(tape_cfg_path).read_bytes()
                parsed_cfg = json.loads(verified_cfg_bytes.decode('utf-8'))
                if not isinstance(parsed_cfg, dict):
                    return False, "DR config backup is not a valid JSON object", None

            # 3. Restore snapshot manifests (disk folder first, fallback to embedded JSON)
            if restore_snapshots:
                snap_hashes = dr_artifacts.get('snapshots_hashes') or {}
                restored_snaps = self._restore_snapshots_from_mount(mount_point, snap_hashes)
                if restored_snaps == 0:
                    restored_snaps = self._restore_embedded_snapshots(catalog_data)
                summary['snapshots_restored'] = restored_snaps

            # Unmount tape now that all tape reads are complete
            self.tape_controller.unmount_tape(tape_barcode)
            mounted = False

            # 4. Atomically restore config with pre-DR backup (keep rollback copy until DB succeeds)
            cfg_backup_saved = None
            target_cfg = Path(config_store.get_config_path())
            if verified_cfg_bytes is not None:
                if target_cfg.exists():
                    cfg_backup = target_cfg.with_name(f"{target_cfg.name}.pre_dr_{ts_label}.bak")
                    shutil.copy2(target_cfg, cfg_backup)
                    os.chmod(cfg_backup, 0o640)
                    cfg_backup_saved = cfg_backup
                    summary['config_backup_path'] = str(cfg_backup)
                _atomic_write_bytes(target_cfg, verified_cfg_bytes, mode=0o640)
                summary['config_restored'] = True

            # 5. Atomically restore SQLite database (plus .audit-head sidecar) with WAL-safe sqlite3.backup()
            if tmp_verified_db is not None:
                target_db = Path(self.db.db_path)
                if target_db.exists():
                    db_backup = target_db.with_name(f"{target_db.name}.pre_dr_{ts_label}.bak")
                    src_bak = sqlite3.connect(str(target_db), timeout=15.0)
                    dst_bak = sqlite3.connect(str(db_backup), timeout=15.0)
                    try:
                        src_bak.backup(dst_bak)
                    finally:
                        dst_bak.close()
                        src_bak.close()
                    os.chmod(db_backup, 0o600)
                    summary['db_backup_path'] = str(db_backup)
                tape_head_path = os.path.join(mount_point, 'fossilsafe_dr.db.audit-head')
                expected_head_sha = dr_artifacts.get('audit_head_sha256')
                head_arg = None
                if os.path.isfile(tape_head_path) and not os.path.islink(tape_head_path):
                    if not expected_head_sha or _sha256_file(tape_head_path) == expected_head_sha:
                        head_arg = tape_head_path
                    elif not allow_untrusted:
                        if cfg_backup_saved and cfg_backup_saved.exists():
                            shutil.copy2(cfg_backup_saved, target_cfg)
                        return False, "DR audit checkpoint checksum mismatch", None
                try:
                    self.db.replace_from_backup(tmp_verified_db, audit_head_path=head_arg)
                    self._rebase_restored_snapshot_paths()
                    summary['db_restored'] = True
                except Exception:
                    if cfg_backup_saved and cfg_backup_saved.exists():
                        shutil.copy2(cfg_backup_saved, target_cfg)
                        summary['config_restored'] = False
                    raise

            # Persist trust status after DB restore so it survives in the restored DB
            try:
                self.db.update_tape_trust_status(tape_barcode, trust_level)
            except Exception as e:
                logger.warning(f"Failed to update trust status for {tape_barcode}: {e}")

            catalog_data['_dr_restore_summary'] = summary
            logger.info(f"External catalog DR restore complete: {message} (summary: {summary})")
            return True, f"Catalog verified: {message}", catalog_data
            
        except Exception as e:
            logger.exception("Failed to read/restore external catalog")
            return False, str(e), None
        finally:
            if mounted:
                try:
                    self.tape_controller.unmount_tape(tape_barcode)
                except Exception:
                    pass
            drive_reservations.release(0, owner_id)
            if tmp_verified_db and os.path.exists(tmp_verified_db):
                try:
                    os.unlink(tmp_verified_db)
                except Exception:
                    pass
    
    def import_external_catalog(self, catalog_data: Dict) -> Tuple[bool, str]:
        """
        Import external catalog (backup sets, archived files, and snapshot manifests)
        into database and data directory.
        """
        try:
            logger.info("Importing external catalog to database")
            
            imported_files = 0
            imported_sets = 0
            imported_snapshots = 0
            snapshots_dst = Path(config_store.get_data_dir()) / 'backup-snapshots'
            
            for backup_set in catalog_data.get('backup_sets', []):
                backup_set_id = backup_set['backup_set_id']
                sources = backup_set['sources']
                
                self.db.execute("""
                    INSERT OR IGNORE INTO backup_sets (id, sources, created_at)
                    VALUES (?, ?, ?)
                """, (backup_set_id, json.dumps(sources), backup_set.get('created_at')))
                
                # Restore snapshots & manifest JSON files
                for snap in backup_set.get('snapshots', []):
                    manifest_obj = snap.get('manifest')
                    manifest_path = snap.get('manifest_path') or ''
                    if isinstance(manifest_obj, dict):
                        filename = snap.get('manifest_filename') or os.path.basename(manifest_path) or f"job_{snap.get('job_id', 0)}.json"
                        target_manifest = _safe_child_path(snapshots_dst, str(backup_set_id), str(filename))
                        _atomic_write_bytes(
                            target_manifest,
                            json.dumps(manifest_obj, indent=2, sort_keys=True).encode('utf-8'),
                            mode=0o600,
                        )
                        manifest_path = str(target_manifest)
                    if manifest_path:
                        tape_map = snap.get('tape_map')
                        tape_map_str = json.dumps(tape_map) if isinstance(tape_map, dict) else (tape_map or '{}')
                        existing = self.db.execute(
                            "SELECT id FROM backup_snapshots WHERE backup_set_id = ? AND job_id = ?",
                            (backup_set_id, snap.get('job_id', 0)),
                        ).fetchone()
                        if not existing:
                            self.db.execute("""
                                INSERT INTO backup_snapshots
                                (backup_set_id, job_id, manifest_path, total_files, total_bytes, tape_map, created_at)
                                VALUES (?, ?, ?, ?, ?, ?, COALESCE(?, CURRENT_TIMESTAMP))
                            """, (
                                backup_set_id,
                                snap.get('job_id', 0),
                                manifest_path,
                                snap.get('total_files', 0),
                                snap.get('total_bytes', 0),
                                tape_map_str,
                                snap.get('created_at'),
                            ))
                        imported_snapshots += 1

                # Add files with full metadata (deduplicating on (job_id, tape_barcode, file_path_on_tape))
                for file_entry in backup_set.get('files', []):
                    file_path = file_entry['path']
                    file_name = file_entry.get('file_name') or os.path.basename(file_path)
                    file_ext = file_entry.get('file_extension')
                    if file_ext is None:
                        file_ext = os.path.splitext(file_name)[1].lower() if '.' in file_name else ''
                    file_path_on_tape = file_entry.get('file_path_on_tape') or file_path
                    job_id_val = file_entry.get('job_id', 0)
                    barcode_val = file_entry.get('tape_barcode', '')
                    dup_row = self.db.execute(
                        """
                        SELECT 1 FROM archived_files
                        WHERE job_id = ? AND tape_barcode = ? AND file_path_on_tape = ?
                        LIMIT 1
                        """,
                        (job_id_val, barcode_val, file_path_on_tape),
                    ).fetchone()
                    if dup_row:
                        continue
                    self.db.execute("""
                        INSERT INTO archived_files 
                        (job_id, file_path, file_name, file_extension, file_size, file_mtime,
                         checksum, tape_barcode, file_path_on_tape, tape_position, is_encrypted, backup_set_id)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """, (
                        job_id_val,
                        file_path,
                        file_name,
                        file_ext,
                        file_entry.get('size', 0),
                        file_entry.get('mtime'),
                        file_entry.get('checksum', ''),
                        barcode_val,
                        file_path_on_tape,
                        file_entry.get('tape_position'),
                        1 if file_entry.get('is_encrypted') else 0,
                        backup_set_id
                    ))
                    imported_files += 1
                
                imported_sets += 1
            
            self.db.commit()
            try:
                self.db.rebuild_fts_index()
            except Exception as fts_err:
                logger.warning(f"FTS index rebuild failed after catalog import: {fts_err}")
            
            logger.info(
                f"External catalog import complete: {imported_sets} sets, "
                f"{imported_files} files, {imported_snapshots} snapshots"
            )
            return True, f"Imported {imported_sets} backup sets with {imported_files} files and {imported_snapshots} snapshots"
            
        except Exception as e:
            logger.exception("Failed to import external catalog")
            self.db.rollback()
            return False, str(e)

    def sync_without_tape(self) -> Tuple[bool, str, List[str]]:
        """
        Export catalog to a temporary local file and sync to cloud.
        Used for periodic cloud-only catalog backups.
        
        Returns:
            (success, message, cloud_results)
        """
        fd, temp_path = tempfile.mkstemp(prefix='fossilsafe_catalog_sync_', suffix='.json')
        os.close(fd)
        try:
            # 1. Export
            catalog_export = self.create_full_catalog_export()
            
            # 2. Sign
            try:
                from backend.catalog_security import sign_catalog
                signed_export = sign_catalog(catalog_export)
            except Exception as e:
                logger.warning(f"Failed to sign catalog export: {e}")
                signed_export = catalog_export
                
            # 3. Write temp file
            with open(temp_path, 'w') as f:
                json.dump(signed_export, f)
            
            # 4. Sync
            results = self.sync_catalog_to_cloud(temp_path)
            failed_results = [r for r in results if "failed" in str(r).lower()]
            if results and len(failed_results) == len(results):
                return False, "; ".join(failed_results), results
            
            # 5. Record only when at least one destination succeeded (or sync disabled)
            self.db.execute("""
                INSERT INTO external_catalog_backups 
                (tape_barcode, created_at, backup_sets_count, files_count, bytes_total)
                VALUES (?, ?, ?, ?, ?)
            """, (
                "CLOUD_SYNC",
                datetime.utcnow().isoformat(),
                len(catalog_export['backup_sets']),
                catalog_export['total_files'],
                catalog_export['total_bytes']
            ))
            self.db.commit()
            
            if failed_results:
                return False, f"Cloud sync partially failed: {'; '.join(failed_results)}", results
            return True, "Cloud sync complete", results
            
        except Exception as e:
            logger.exception("Cloud-only sync failed")
            return False, str(e), []
        finally:
            if os.path.exists(temp_path):
                os.unlink(temp_path)

    def sync_catalog_to_cloud(self, export_path: str) -> List[str]:
        """
        Sync the exported catalog to configured cloud destinations.
        
        Args:
            export_path: Path to the JSON export file
            
        Returns:
            List of success messages
        """
        results = []
        config = config_store.load_config()
        cloud_config = config.get('cloud_sync', {})
        
        if not cloud_config.get('enabled'):
            return []

        # S3 Sync
        if cloud_config.get('s3', {}).get('enabled'):
            try:
                if self.upload_to_s3(cloud_config['s3'], export_path):
                    results.append("Uploaded to S3")
            except Exception as e:
                logger.error(f"S3 Upload failed: {e}")
                results.append(f"S3 Upload Failed: {e}")
                
        # SMB Sync
        if cloud_config.get('smb', {}).get('enabled'):
            try:
                if self.upload_to_smb(cloud_config['smb'], export_path):
                    results.append("Uploaded to SMB")
            except Exception as e:
                logger.error(f"SMB Upload failed: {e}")
                results.append(f"SMB Upload Failed: {e}")
                
        return results

    def upload_to_s3(self, s3_config: Dict, file_path: str) -> bool:
        """Upload file to S3/MinIO."""
        if not boto3:
            logger.error("boto3 not installed, cannot upload to S3")
            return False
            
        endpoint_url = s3_config.get('endpoint_url') # Optional for AWS, required for MinIO
        access_key = s3_config.get('access_key')
        secret_key = s3_config.get('secret_key')
        bucket = s3_config.get('bucket')
        region = s3_config.get('region', 'us-east-1')
        
        if not all([access_key, secret_key, bucket]):
            logger.error("Incomplete S3 configuration")
            return False
            
        s3_client = boto3.client(
            's3',
            endpoint_url=endpoint_url,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=region
        )
        
        filename = os.path.basename(file_path)
        # Use a timestamped prefix or folder?
        # Let's use 'catalog_backups/YYYY-MM-DD timestamp_filename'
        timestamp = datetime.now().strftime('%Y-%m-%d')
        key = f"catalog_backups/{timestamp}/{filename}"
        
        logger.info(f"Uploading {file_path} to s3://{bucket}/{key}")
        s3_client.upload_file(file_path, bucket, key)
        return True

    def upload_to_smb(self, smb_config: Dict, file_path: str) -> bool:
        """Upload file to SMB share."""
        host = smb_config.get('host')
        share = smb_config.get('share')
        username = smb_config.get('username')
        password = smb_config.get('password')
        domain = smb_config.get('domain', '')
        path = smb_config.get('path', '') # Subdirectory
        
        if not all([host, share, username, password]):
            logger.error("Incomplete SMB configuration")
            return False
            
        share_path = f"//{host}/{share}"
        filename = os.path.basename(file_path)
        
        # Construct remote path
        # Note: smbclient expects backslashes for paths inside the share
        if path:
            dest_path = os.path.join(path, filename).replace('/', '\\')
        else:
            dest_path = filename
            
        logger.info(f"Uploading {file_path} to {share_path}/{dest_path}")
        
        client = SMBClient()
        return client.upload_file(
            share_path=share_path,
            username=username,
            password=password,
            local_file=file_path,
            remote_file=dest_path,
            domain=domain
        )
