#!/usr/bin/env python3
"""
FossilSafe Backup Engine
Handles backup and restore operations with comprehensive sanity checks
for handling large numbers of files and large individual files.
"""

import errno
import os
import inspect
import uuid
import signal
import stat as stat_mod
import threading
from collections import defaultdict
import hashlib
import time
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from backend import portable_recovery
from backend.catalog_security import logical_path
from datetime import datetime, timezone
from typing import Optional, Dict, List, Tuple, Callable
from backend.smb_client import SMBClient
from backend.sources.nfs_source import NFSSource
from backend.sources.ssh_source import SSHSource
from backend.sources.rclone_source import RcloneSource
from backend.tape_controller import TapeLibraryController as TapeController
from backend.tape.session import TapeSession
from backend.streaming_pipeline import is_streaming_enabled
from backend.config_store import get_data_dir
from backend.utils.payload_codec import PayloadCodec, sha256_file
from dataclasses import dataclass, field
from enum import Enum
import logging
import random
try:
    import fcntl
except ImportError:  # pragma: no cover - non-POSIX fallback
    fcntl = None
from backend.services.hook_service import hook_service
from backend.drive_reservations import drive_reservations

logger = logging.getLogger(__name__)

# =============================================================================
# Constants and Limits
# =============================================================================

# File handling limits
MAX_FILENAME_LENGTH = 255  # POSIX limit
MAX_PATH_LENGTH = 4096  # Linux limit
MAX_SINGLE_FILE_SIZE = 12 * 1024 * 1024 * 1024 * 1024  # 12 TB (LTO-8 capacity)
MIN_FREE_SPACE_BUFFER = 1024 * 1024 * 1024  # 1 GB buffer for tape overhead

# Chunk sizes for different operations
READ_CHUNK_SIZE = 64 * 1024 * 1024  # 64 MB chunks for reading
WRITE_CHUNK_SIZE = 64 * 1024 * 1024  # 64 MB chunks for writing
HASH_CHUNK_SIZE = 8 * 1024 * 1024  # 8 MB chunks for hashing

# Progress update intervals
PROGRESS_UPDATE_INTERVAL = 2  # seconds


class _VolumeFull(Exception):
    """Only raised for the destination volume, never staging or the database."""


class CatalogSpaceExhausted(OSError):
    """Raised when catalog or recovery metadata runs out of space on tape."""

    def __init__(self, tape_barcode: str, message: str):
        super().__init__(errno.ENOSPC, message)
        self.tape_barcode = tape_barcode


# Retry configuration
MAX_RETRIES = 3
RETRY_DELAY = 5  # seconds

# Incremental planning reasons
PLAN_REASON_NEW = "NEW"
PLAN_REASON_CHANGED = "CHANGED_HASH"
PLAN_REASON_MISSING = "MISSING_ON_TAPE"
PLAN_REASON_UNKNOWN = "UNKNOWN"
PLAN_REASON_SKIPPED_UNCHANGED = "SKIPPED_UNCHANGED"
PLAN_REASON_SKIPPED_PRESENT = "SKIPPED_PRESENT_SAME_HASH"


def compute_backup_set_id(sources: List[str]) -> str:
    normalized = [str(source).strip() for source in sources if str(source).strip()]
    payload = json.dumps(sorted(normalized), sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def compute_incremental_plan(
    files: List[Dict],
    last_snapshot: Dict[str, str],
    catalog_index: Dict[str, List[str]],
    available_tapes: List[str],
) -> Dict[str, object]:
    available = set(available_tapes or [])
    to_backup: List[Dict] = []
    skipped: List[Dict] = []
    reason_counts: Dict[str, int] = defaultdict(int)
    bytes_counts: Dict[str, int] = defaultdict(int)

    for entry in files:
        path = entry.get("path")
        checksum = entry.get("checksum") or ""
        size = int(entry.get("size", 0) or 0)
        snapshot_checksum = last_snapshot.get(path)
        catalog_tapes = set(catalog_index.get(checksum, []))
        tape_present = bool(catalog_tapes & available)
        has_catalog = bool(catalog_tapes)

        if not checksum:
            reason = PLAN_REASON_UNKNOWN
            to_backup.append({**entry, "reason": reason})
        elif snapshot_checksum == checksum:
            if has_catalog and not tape_present:
                reason = PLAN_REASON_MISSING
                to_backup.append({**entry, "reason": reason})
            else:
                reason = PLAN_REASON_SKIPPED_UNCHANGED
                skipped.append({**entry, "reason": reason})
        elif snapshot_checksum and snapshot_checksum != checksum:
            reason = PLAN_REASON_CHANGED
            to_backup.append({**entry, "reason": reason})
        else:
            # File is totally new to this path
            reason = PLAN_REASON_NEW
            to_backup.append({**entry, "reason": reason})

        reason_counts[reason] += 1
        bytes_counts[reason] += size

    total_files = len(files)
    total_bytes = sum(int(entry.get("size", 0) or 0) for entry in files)
    return {
        "to_backup": to_backup,
        "skipped": skipped,
        "summary": {
            "total_files": total_files,
            "total_bytes": total_bytes,
            "to_backup_files": len(to_backup),
            "to_backup_bytes": sum(int(entry.get("size", 0) or 0) for entry in to_backup),
            "skipped_files": len(skipped),
            "skipped_bytes": sum(int(entry.get("size", 0) or 0) for entry in skipped),
            "reason_counts": dict(reason_counts),
            "reason_bytes": dict(bytes_counts),
        },
    }


class JobStatus(Enum):
    PENDING = 'pending'
    RUNNING = 'running'
    PAUSED = 'paused'
    COMPLETED = 'completed'
    COMPLETED_WITH_ERRORS = 'completed_with_errors'
    FAILED = 'failed'
    CANCELLED = 'cancelled'


@dataclass
class FileEntry:
    """Represents a file to backup or restore"""
    path: str
    size: int
    mtime: float
    checksum: str = ''
    tape_barcode: str = ''
    tape_position: int = 0
    status: str = 'pending'  # pending, in_progress, completed, failed, skipped


@dataclass
class JobProgress:
    """Tracks progress of a backup/restore job"""
    total_files: int = 0
    processed_files: int = 0
    total_bytes: int = 0
    processed_bytes: int = 0
    current_file: str = ''
    current_file_progress: float = 0.0
    files_per_second: float = 0.0
    bytes_per_second: float = 0.0
    eta_seconds: int = 0
    errors: List[Dict] = field(default_factory=list)
    warnings: List[Dict] = field(default_factory=list)
    start_time: float = 0.0
    last_update: float = 0.0
    previous_processed_bytes: int = 0
    previous_processed_files: int = 0
    feeder_rate_bps: float = 0.0
    ingest_rate_bps: float = 0.0
    buffer_health: float = 0.0


class BackupEngine:
    """
    Main backup engine with comprehensive sanity checks.
    Handles backup and restore operations to/from LTO tape.
    """

    # POSIX directory handles and advisory flock() cannot guarantee atomic verified
    # deletion against concurrent replacement between validation and unlink().
    supports_atomic_local_verified_delete = False

    def __init__(self, db, tape_controller, smb_client=None, socketio=None, source_manager=None, library_manager=None, webhook_service=None, spanning_manager=None, duplication_engine=None):
        """Initialize backup engine."""
        self.db = db
        self.tape_controller = tape_controller
        self.library_manager = library_manager
        self.smb_client = smb_client
        self.socketio = socketio
        self.source_manager = source_manager
        self.webhook_service = webhook_service
        self.spanning_manager = spanning_manager
        self.duplication_engine = duplication_engine
        self.stop_requested = False
        self.pause_requested = False
        
        # Initialize streaming pipeline
        from backend.streaming_pipeline import get_streaming_config, StreamingBackupPipeline
        self.pipeline_config = get_streaming_config(db)
        self.streaming_pipeline = None
        if self.pipeline_config.enabled and smb_client and socketio:
            self.streaming_pipeline = StreamingBackupPipeline(db, tape_controller, smb_client, socketio, self.pipeline_config)
        
        self.active_jobs: Dict[int, dict] = {}
        self.job_locks: Dict[int, threading.Lock] = {}
        self.pause_flags: Dict[int, threading.Event] = {}
        self.cancel_flags: Dict[int, threading.Event] = {}
        self.drive_locks = defaultdict(threading.Lock)
        
        self._lock = threading.Lock()

    def _scan_source_with_hashes(
        self,
        smb_path: str,
        credentials: Dict[str, str],
        cancel_check: Callable[[], bool],
        source_type: str = 'smb',
        source: Optional[Dict] = None
    ) -> List[Dict]:
        files: List[Dict] = []
        mount_point = None
        base_path = smb_path

        try:
            if source_type == 'smb' and self.smb_client:
                smb_path = self.smb_client._normalize_path(smb_path)
            
            if source_type == 'smb' and smb_path.startswith('//'):
                mount_point = self.smb_client.mount_share(
                    share_path=smb_path,
                    username=credentials.get('username', ''),
                    password=credentials.get('password', ''),
                    domain=credentials.get('domain', '')
                )
                if not mount_point:
                    raise Exception("Failed to mount SMB share for hashing")
                base_path = mount_point
            elif source_type == 'nfs' and source:
                if smb_path and smb_path.startswith('/mnt/'):
                    base_path = smb_path
                else:
                    nfs_server = source.get('nfs_server')
                    nfs_export = source.get('nfs_export')
                    if not nfs_server or not nfs_export:
                        raise Exception("NFS server and export are required")
                    
                    success, mount_result = NFSSource.mount(nfs_server, nfs_export)
                    if not success:
                        raise Exception(f"Failed to mount NFS share: {mount_result}")
                    mount_point = mount_result
                    base_path = mount_point
            elif (source_type == 'rsync' or source_type == 'ssh') and source:
                from backend.sources.rsync_source import RsyncSource
                norm = RsyncSource.normalize_config(source)
                rsync_host = norm['host']
                rsync_user = norm['user']
                rsync_port = norm['port']
                source_path = norm['path']
                if not rsync_host or not rsync_user:
                    raise Exception("Rsync/SSH host and user are required")
                with SSHSource.build_verified_known_hosts_file(self.db, rsync_host, rsync_port) as kh_path:
                    return SSHSource.list_files_with_hashes(
                        rsync_host, rsync_user, source_path, rsync_port, known_hosts_path=kh_path
                    )
            elif source_type in ('s3', 'b2') and source:
                cfg = dict(source.get('config_secret') or {})
                if source.get('s3_bucket') and not cfg.get('bucket'):
                    cfg['bucket'] = source['s3_bucket']
                if source.get('s3_region') and not cfg.get('region'):
                    cfg['region'] = source['s3_region']
                if cfg:
                    return RcloneSource.list_files_with_config(source_type, cfg, source.get('source_path', ''))
                s3_bucket = source.get('s3_bucket')
                if not s3_bucket:
                    raise Exception("S3/B2 bucket or remote config is required")
                result = RcloneSource.list_files(s3_bucket, "")
                return result.get('entries', [])

            from backend.utils.posix_atomic import QUARANTINE_DIR_NAME
            for root, dirs, filenames in os.walk(base_path):
                dirs[:] = [d for d in dirs if d != QUARANTINE_DIR_NAME]
                for filename in filenames:
                    if cancel_check():
                        raise RuntimeError("Backup cancelled during scan")
                    file_path = os.path.join(root, filename)
                    try:
                        stat = os.stat(file_path)
                    except Exception:
                        continue
                    checksum = self.calculate_checksum(file_path)
                    relative_path = os.path.relpath(file_path, base_path).replace('\\', '/')
                    files.append({
                        'path': relative_path,
                        'size': stat.st_size,
                        'checksum': checksum
                    })
        finally:
            if mount_point:
                if source_type == 'smb':
                    self.smb_client.unmount_share(share_path=smb_path, mount_point=mount_point)
                elif source_type == 'nfs':
                    NFSSource.unmount(mount_point)

        return files

    def _load_last_snapshot(self, backup_set_id: str) -> Dict[str, str]:
        snapshot = self.db.get_latest_backup_snapshot(backup_set_id)
        if not snapshot:
            return {}
        manifest_path = snapshot.get('manifest_path')
        if not manifest_path or not os.path.exists(manifest_path):
            return {}
        try:
            with open(manifest_path, 'r') as handle:
                manifest = json.load(handle)
            files = manifest.get('files') or []
            return {entry.get('path'): entry.get('checksum') for entry in files if entry.get('path')}
        except Exception:
            return {}

    def _write_snapshot_manifest(self, backup_set_id: str, job_id: int, manifest: Dict) -> str:
        base_dir = Path(get_data_dir()) / "backup-snapshots" / backup_set_id
        base_dir.mkdir(parents=True, exist_ok=True)
        manifest_path = base_dir / f"job_{job_id}_{datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')}.json"
        with open(manifest_path, 'w') as handle:
            json.dump(manifest, handle, indent=2, sort_keys=True)
        return str(manifest_path)

    def _build_tape_map(self, job_id: int) -> Dict[str, Dict[str, object]]:
        tape_map: Dict[str, Dict[str, object]] = {}
        for entry in self.db.get_archived_files_for_job(job_id):
            barcode = entry.get('tape_barcode') or 'unknown'
            tape_entry = tape_map.setdefault(barcode, {"files": [], "total_bytes": 0})
            tape_entry["files"].append({
                "path": entry.get("file_path"),
                "size": entry.get("file_size"),
                "checksum": entry.get("checksum"),
                "tape_position": entry.get("tape_position"),
            })
            tape_entry["total_bytes"] += int(entry.get("file_size", 0) or 0)
        return tape_map

    def _filter_confirmed_snapshot_files(self, plan: Dict, succeeded_paths: set) -> List[Dict]:
        """Return only unchanged skipped files plus newly backed-up files that succeeded."""
        confirmed: List[Dict] = []
        for entry in plan.get("skipped", []) or []:
            confirmed.append(entry)
        for entry in plan.get("to_backup", []) or []:
            if entry.get("path") in succeeded_paths:
                confirmed.append(entry)
        return confirmed

    def _confirmed_paths_from_db(self, job_id: int, source_root: str) -> set:
        """Resolve confirmed relative paths recorded in archived_files for a job."""
        confirmed = set()
        normalized_root = (source_root or "").rstrip("/")
        for entry in self.db.get_archived_files_for_job(job_id):
            rel = entry.get("file_path_on_tape")
            if rel:
                confirmed.add(str(rel).lstrip("/"))
                continue
            full_path = entry.get("file_path") or ""
            if normalized_root and full_path.startswith(normalized_root + "/"):
                confirmed.add(full_path[len(normalized_root) + 1:])
            elif full_path:
                confirmed.add(full_path.lstrip("/"))
        return confirmed

    def _finalize_snapshot(
        self,
        job_id: int,
        backup_set_id: str,
        smb_path: str,
        backup_mode: str,
        files: List[Dict],
        plan_summary: Dict[str, object],
        failed_files: Optional[List[Dict]] = None,
        write_tape_catalog: bool = True,
    ) -> None:
        tape_map = self._build_tape_map(job_id)
        confirmed_total_files = len(files)
        confirmed_total_bytes = sum(int(f.get("size", 0) or 0) for f in files)
        manifest = {
            "job_id": job_id,
            "backup_set_id": backup_set_id,
            "sources": [smb_path],
            "backup_mode": backup_mode,
            "generated": datetime.utcnow().isoformat() + "Z",
            "total_files": confirmed_total_files,
            "total_bytes": confirmed_total_bytes,
            "planned_total_files": plan_summary.get("total_files", confirmed_total_files),
            "planned_total_bytes": plan_summary.get("total_bytes", confirmed_total_bytes),
            "files": files,
            "failed_files": failed_files or [],
            "tape_map": tape_map,
        }
        manifest_path = self._write_snapshot_manifest(backup_set_id, job_id, manifest)
        self.db.add_backup_snapshot(
            backup_set_id,
            job_id,
            manifest_path,
            manifest.get("total_files", 0),
            manifest.get("total_bytes", 0),
            tape_map
        )
        self.db.add_job_log(
            job_id,
            "info",
            f"Snapshot recorded: {manifest_path}",
        )
        
        if write_tape_catalog:
            # Write signed catalog to tape for disaster recovery (must not silently pass on integrity errors)
            self._write_tape_catalog(job_id, manifest, tape_map)
    
    def _write_tape_catalog(
        self,
        job_id: int,
        manifest: Dict,
        tape_map: Dict,
        tape_barcode: Optional[str] = None,
        mount_point: Optional[str] = None,
    ) -> str:
        """
        Write signed per-job catalog into FOSSILSAFE_CATALOGS/ on tape plus an updated
        index and root FOSSILSAFE_CATALOG.json for backward compatibility.
        Enables multi-job tapes without overwriting earlier job catalogs.
        """
        from backend.catalog_security import sign_catalog
        
        job = self.db.get_job(job_id)
        if not job:
            raise RuntimeError(f"Job {job_id} not found for catalog write")
        
        # Get target tape barcode
        tape_barcode = tape_barcode or job.get('tape_barcode') or (list(tape_map.keys())[0] if tape_map else None)
        if not tape_barcode:
            raise RuntimeError(f"No tape barcode found for catalog write on job {job_id}")
        
        if not mount_point:
            # Get mount point - ensure we use the correct controller
            controller = self.tape_controller
            if self.library_manager:
                found = self.library_manager.find_controller_for_tape(tape_barcode)
                if found:
                    controller = found

            drive = job.get('drive', 0)
            try:
                mount_point = controller._get_mount_point(drive)
            except Exception:
                mount_point = None
        if not mount_point or not os.path.isdir(mount_point):
            raise RuntimeError(f"Tape {tape_barcode} mount point unavailable for catalog write: {mount_point}")
        # Never write catalogs onto an unmounted local directory (prevents poisoning future LTFS mounts).
        ctrl_ref = self.tape_controller
        if self.library_manager:
            found_ctrl = self.library_manager.find_controller_for_tape(tape_barcode)
            if found_ctrl:
                ctrl_ref = found_ctrl
        is_mounted_fn = getattr(ctrl_ref, '_is_ltfs_mounted', None)
        if callable(is_mounted_fn):
            try:
                mounted_check = is_mounted_fn(drive=job.get('drive', 0), mount_point=mount_point)
            except TypeError:
                mounted_check = is_mounted_fn(drive=job.get('drive', 0))
            if mounted_check is False:
                raise RuntimeError(f"Refusing to write catalog for {tape_barcode}: {mount_point} is not mounted")

        # Normalize file entries so both restore and catalog rebuild have complete metadata
        normalized_files = []
        for entry in manifest.get('files', []) or []:
            rel_path = entry.get('file_path_on_tape') or entry.get('path') or ''
            normalized_files.append({
                'path': entry.get('path') or rel_path,
                'file_path_on_tape': rel_path,
                'size': int(entry.get('size', 0) or 0),
                'checksum': entry.get('checksum') or '',
                'checksum_algorithm': entry.get('checksum_algorithm') or job.get('checksum_algorithm') or 'sha256',
                **({'checksum_xxhash64': entry['checksum_xxhash64']} if entry.get('checksum_xxhash64') else {}),
                'stored_sha256': entry.get('stored_sha256') or '',
                'mtime': entry.get('mtime') or entry.get('date') or manifest.get('generated'),
                'date': entry.get('date') or entry.get('mtime') or manifest.get('generated'),
                'tape_position': entry.get('tape_position'),
                **({'mode': int(entry['mode'])} if entry.get('mode') is not None else {}),
                **({'bundle_path': entry['bundle_path']} if entry.get('bundle_path') else {}),
                **({'bundle_member_offset': int(entry['bundle_member_offset'])} if entry.get('bundle_member_offset') is not None else {}),
                **({'bundle_member_length': int(entry['bundle_member_length'])} if entry.get('bundle_member_length') is not None else {}),
            })
        
        previous = manifest.get('previous_volumes', [])
        members = [v['barcode'] for v in previous] + [tape_barcode]
        final = manifest.get('final_volume', True)
        mode = job.get('encryption') or 'none'
        if mode == 'none' and job.get('encrypt'):
            mode = 'software'
        use_v3_codec = self._is_streaming_codec_v3_enabled()
        catalog_data = {
            'version': '2.0',
            'portable_recovery_version': 1,
            'run_id': manifest.get('run_id') or uuid.uuid4().hex,
            'backup_mode': manifest.get('backup_mode', 'full'),
            'inherited_files': manifest.get('inherited_files', []) if final else [],
            'chain_of_trust': {'previous_catalog_hash': previous[-1]['hash'] if previous else None},
            'tape_barcode': tape_barcode,
            'backup_set_id': manifest['backup_set_id'],
            'job_id': job_id,
            'created_at': manifest['generated'],
            'sources': manifest['sources'],
            'total_files': len(normalized_files),
            'total_bytes': sum(f['size'] for f in normalized_files),
            'compression': job.get('compression') or 'none',
            'checksum_algorithm': job.get('checksum_algorithm') or 'sha256',
            'encryption': {
                'enabled': mode != 'none',
                'algorithm': 'AES-256-GCM' if mode == 'software' else mode,
                'format': ('FSLTO03' if use_v3_codec else 'FSLTO02') if mode == 'software' else mode,
                **({'key_id': job.get('hardware_key_id')} if mode == 'hardware' and job.get('hardware_key_id') else {}),
            },
            'files': normalized_files,
            # The last volume commits to actual members, not requested tape count.
            'tape_sequence': {
                'volume_number': len(members),
                'total_volumes': len(members) if final else None,
                'final': final,
                'members': members if final else None,
                'next_candidate': None if final else manifest.get('next_candidate'),
                'prev_tape': members[-2] if previous else None
            }
        }

        # Sign catalog (never silently write unsigned catalogs on signing failure)
        try:
            # sign_catalog adds security in place. Keep the latest-job input unsigned.
            signed_catalog = sign_catalog(dict(catalog_data))
        except Exception as e:
            logger.error(f"Failed to sign catalog for job {job_id} on {tape_barcode}: {e}")
            raise RuntimeError(f"Failed to sign catalog for job {job_id} on {tape_barcode}: {e}") from e

        def _atomic_write_json(target_path: Path, payload: Dict, *, sync: bool = False) -> str:
            raw_bytes = json.dumps(payload, indent=2).encode('utf-8')
            expected_sha = hashlib.sha256(raw_bytes).hexdigest()
            fd, tmp_name = tempfile.mkstemp(prefix='.catalog_tmp_', dir=str(target_path.parent))
            try:
                with os.fdopen(fd, 'wb') as f:
                    f.write(raw_bytes)
                    f.flush()
                    if sync:
                        os.fsync(f.fileno())
                os.replace(tmp_name, target_path)
                return expected_sha
            except Exception:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
                raise

        mount_root = Path(mount_point)
        portable_recovery.validate_existing(mount_root, tape_barcode)
        catalogs_dir = mount_root / 'FOSSILSAFE_CATALOGS'
        catalogs_dir.mkdir(parents=True, exist_ok=True)

        stamp = datetime.utcnow().strftime('%Y%m%dT%H%M%SZ')
        job_filename = f"job_{job_id}_{stamp}.json"
        job_catalog_path = catalogs_dir / job_filename
        suffix = 1
        while job_catalog_path.exists():
            job_filename = f"job_{job_id}_{stamp}_{suffix}.json"
            job_catalog_path = catalogs_dir / job_filename
            suffix += 1

        try:
            verify_targets = []
            job_cat_sha = _atomic_write_json(job_catalog_path, signed_catalog, sync=False)
            verify_targets.append((job_catalog_path, job_cat_sha))

            # Build/update index listing all per-job catalogs on this tape
            catalog_entries = []

            def history():
                for cat_file in sorted(catalogs_dir.glob('*.json')):
                    if cat_file.is_symlink() or not cat_file.is_file():
                        raise ValueError(f"Unsafe catalog path: {cat_file.name}")
                    raw = cat_file.read_bytes()
                    cat_obj = json.loads(raw)
                    yield cat_file.name, cat_obj
                    catalog_entries.append({
                        'filename': cat_file.name,
                        'sha256': hashlib.sha256(raw).hexdigest(),
                        'job_id': cat_obj.get('job_id'),
                        'backup_set_id': cat_obj.get('backup_set_id'),
                        'created_at': cat_obj.get('created_at'),
                        'total_files': cat_obj.get('total_files', 0),
                        'total_bytes': cat_obj.get('total_bytes', 0),
                    })

            recovery_hashes = portable_recovery.publish(mount_root, tape_barcode, history(), defer_sync=True)
            for rec_name, rec_sha in recovery_hashes.items():
                verify_targets.append((mount_root / rec_name, rec_sha))

            index_payload = {
                'version': '1.0',
                'tape_barcode': tape_barcode,
                'updated_at': datetime.utcnow().isoformat() + 'Z',
                'catalogs': catalog_entries,
                'recovery_sha256': recovery_hashes,
            }

            # Also update legacy root FOSSILSAFE_CATALOG.json with latest catalog + pointer list
            legacy_payload = dict(catalog_data)
            legacy_payload['catalog_files'] = [e['filename'] for e in catalog_entries]
            signed_legacy = sign_catalog(legacy_payload)
            latest = mount_root / 'FOSSILSAFE_CATALOG.json'
            latest_sha = _atomic_write_json(latest, signed_legacy, sync=False)
            verify_targets.append((latest, latest_sha))

            index_payload['latest_sha256'] = latest_sha
            index_path = mount_root / portable_recovery.INDEX
            index_sha = _atomic_write_json(index_path, sign_catalog(index_payload), sync=True)
            verify_targets.append((index_path, index_sha))

            # Single sequential readback verification pass across all written metadata files
            for target_path, expected_sha in verify_targets:
                if portable_recovery.digest(target_path) != expected_sha:
                    raise IOError(f"Catalog readback mismatch: {target_path.name}")

            logger.info(f"Wrote catalog {job_filename} to tape {tape_barcode}")
            return signed_catalog["security"]["catalog_hash"]
        except OSError as e:
            if e.errno == errno.ENOSPC:
                logger.error(f"Catalog space exhausted on tape {tape_barcode}: {e}")
                raise CatalogSpaceExhausted(
                    tape_barcode,
                    f"Insufficient tape space to write catalog on {tape_barcode}; existing catalogs preserved",
                ) from e
            logger.error(f"Failed to write catalog file: {e}")
            raise
        except Exception as e:
            logger.error(f"Failed to write catalog file: {e}")
            raise

    # =========================================================================
    # Health Check
    # =========================================================================

    def run_health_check(self, job_id: int, source_job_id: int) -> bool:
        """
        Validate archived files for a source job by verifying file checksums on tape.
        """
        self.db.update_job_status(job_id, 'running')
        failures = []
        checked = 0

        files = self.db.get_archived_files_for_health_check(source_job_id)
        source_job = self.db.get_job(source_job_id) or {}
        compression = source_job.get('compression', 'none')
        tapes = {}
        for file_entry in files:
            tape = file_entry.get('tape_barcode')
            if not tape:
                failures.append({'file': file_entry.get('file_path'), 'error': 'Missing tape barcode'})
                continue
            tapes.setdefault(tape, []).append(file_entry)

        try:
            for tape_barcode, tape_files in tapes.items():
                session = TapeSession(
                    self.tape_controller,
                    tape_barcode,
                    "health_check",
                    f"health_check:{job_id}:{tape_barcode}",
                    drive=0,
                    library_manager=self.library_manager,
                    detail=tape_barcode,
                )
                try:
                    with session:
                        mount_point = session.mount_point
                        for file_entry in tape_files:
                            checked += 1
                            path_on_tape = file_entry.get('file_path_on_tape') or file_entry.get('file_path')
                            if not path_on_tape:
                                failures.append({'file': file_entry.get('file_path'), 'error': 'Missing tape path'})
                                continue
                            tape_path = os.path.join(mount_point, path_on_tape.lstrip('/'))
                            if not os.path.exists(tape_path):
                                failures.append({'file': file_entry.get('file_path'), 'error': 'Missing on tape'})
                                continue
                            expected_checksum = file_entry.get('checksum')
                            if not expected_checksum:
                                failures.append({'file': file_entry.get('file_path'), 'error': 'Missing checksum'})
                                continue
                            checksum_target = tape_path
                            temp_dir_ctx = None
                            if compression and compression != 'none':
                                temp_dir_ctx = tempfile.TemporaryDirectory(prefix='fossilsafe_hc_')
                                try:
                                    staged_hc = os.path.join(temp_dir_ctx.name, os.path.basename(tape_path))
                                    shutil.copyfile(tape_path, staged_hc)
                                    checksum_target = PayloadCodec.decompress_file(
                                        staged_hc,
                                        compression,
                                        output_path=os.path.join(temp_dir_ctx.name, os.path.basename(tape_path) + '.decompressed'),
                                        validate_magic=True,
                                    )
                                except Exception as e:
                                    temp_dir_ctx.cleanup()
                                    temp_dir_ctx = None
                                    failures.append({'file': file_entry.get('file_path'), 'error': f'Decompression failed: {e}'})
                                    continue
                            try:
                                actual_checksum = self.calculate_checksum(checksum_target)
                            finally:
                                if temp_dir_ctx is not None:
                                    temp_dir_ctx.cleanup()
                            if actual_checksum != expected_checksum:
                                failures.append({
                                    'file': file_entry.get('file_path'),
                                    'error': 'Checksum mismatch',
                                    'expected': expected_checksum,
                                    'actual': actual_checksum
                                })
                finally:
                    if session.unmount_error is not None:
                        failures.append({'file': tape_barcode, 'error': f'Unmount failed: {session.unmount_error}'})
                    if session.unload_error is not None:
                        failures.append({'file': tape_barcode, 'error': f'Unload failed: {session.unload_error}'})

            results = {
                'total_files': len(files),
                'checked_files': checked,
                'failed_files': len(failures),
                'failures': failures
            }
            self.db.store_health_check_results(job_id, results)
            message = 'Health check completed'
            if failures:
                message = f"Health check completed with {len(failures)} failures"
            self.db.update_job_status(job_id, 'completed', message)
            if self.webhook_service:
                self.webhook_service.trigger_event("JOB_COMPLETED", {"job_id": job_id, "message": message})
            return True
        except Exception as e:
            self.db.update_job_status(job_id, 'failed', str(e))
            if self.webhook_service:
                self.webhook_service.trigger_event("JOB_FAILED", {"job_id": job_id, "error": str(e)})
            return False
    
    # =========================================================================
    # Archival Policy (Intelligent Archival)
    # =========================================================================

    def _is_job_cancelled(self, job_id: int) -> bool:
        cancel_flag = self.cancel_flags.get(job_id)
        return bool(cancel_flag and cancel_flag.is_set())

    def _resolve_archive_rel_path(self, file_entry: dict, source_path: str, local: bool = False) -> Optional[str]:
        rel_path = file_entry.get('file_path_on_tape')
        if rel_path and logical_path(rel_path) != rel_path:
            rel_path = logical_path(rel_path)
            if os.path.normpath(file_entry.get('file_path') or '') != os.path.normpath(os.path.join(source_path, rel_path)):
                return None
        if not rel_path and file_entry.get('file_path'):
            fp = file_entry['file_path']
            if source_path and fp.startswith(source_path):
                rel_path = os.path.relpath(fp, source_path)
            else:
                rel_path = os.path.basename(fp) if local else fp
        if not rel_path or rel_path in ('.', '..'):
            return None
        norm = os.path.normpath(rel_path).replace('\\', '/')
        if norm.startswith('/') or norm == '..' or norm.startswith('../'):
            return None
        return rel_path

    def _validate_local_no_symlink_components(self, abs_root: str, rel_path: str) -> Optional[str]:
        """
        Walk every path component from abs_root to rel_path using lstat().
        Returns normalized absolute target path if safe, or None if any component
        is a symlink or escapes abs_root.
        """
        parts = [p for p in Path(rel_path).parts if p not in ('', '.')]
        if not parts or any(p == '..' for p in parts):
            return None
        if os.path.islink(abs_root):
            return None

        cur = abs_root
        for part in parts:
            cur = os.path.join(cur, part)
            try:
                lst = os.lstat(cur)
            except OSError:
                return None
            if stat_mod.S_ISLNK(lst.st_mode):
                return None

        real_target = os.path.realpath(cur)
        try:
            if os.path.commonpath([abs_root, real_target]) != abs_root or real_target == abs_root:
                return None
        except ValueError:
            return None
        return cur

    def _validate_and_delete_local_archive_file(self, job_id: int, abs_root: str, file_entry: dict) -> str:
        """
        Fail-closed validation and deletion for a single local archive source file.
        Returns one of: 'deleted', 'retained_unverified', 'retained_modified', 'failed', 'cancelled'.
        """
        from backend.archival_policy import parse_recorded_checksum, verify_checksum_digest

        rel_path = self._resolve_archive_rel_path(file_entry, abs_root, local=True)
        if not rel_path:
            self.db.add_job_log(job_id, 'error', f"Refused deletion for invalid relative path: {file_entry.get('file_path_on_tape') or file_entry.get('file_path')}")
            return 'failed'

        if self._is_job_cancelled(job_id):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: job cancelled before archival validation")
            return 'cancelled'

        if getattr(self, 'supports_atomic_local_verified_delete', False) is not True:
            self.db.add_job_log(
                job_id,
                'warning',
                f"Retained {rel_path}: automatic local source deletion is disabled because POSIX directory handles and advisory locks cannot guarantee atomic verified deletion against replacement",
            )
            return 'retained_unverified'

        try:
            alg, expected_hex = parse_recorded_checksum(file_entry.get('checksum'))
        except ValueError as err:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: {err}")
            return 'retained_unverified'

        rec_size = file_entry.get('file_size')
        if rec_size is None:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: missing recorded file_size")
            return 'retained_unverified'

        target_path = self._validate_local_no_symlink_components(abs_root, rel_path)
        if not target_path:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: missing, symlink component, or path escapes source root")
            return 'failed'

        if fcntl is None or not hasattr(os, 'O_NOFOLLOW') or not hasattr(os, 'O_DIRECTORY'):
            self.db.add_job_log(
                job_id,
                'warning',
                f"Retained {rel_path}: platform lacks atomic directory/flock safeguards required for safe archival deletion",
            )
            return 'retained_unverified'

        fd = None
        dir_fd = None
        try:
            open_flags = os.O_RDONLY | os.O_NOFOLLOW
            fd = os.open(target_path, open_flags)
            st_open = os.fstat(fd)
            if not stat_mod.S_ISREG(st_open.st_mode):
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: target is not a regular file")
                return 'failed'

            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: file locked by another writer")
                return 'retained_modified'
            except OSError as lock_err:
                self.db.add_job_log(
                    job_id,
                    'warning',
                    f"Retained {rel_path}: shared lock unavailable for safe archival deletion ({lock_err})",
                )
                return 'retained_unverified'

            if st_open.st_size != int(rec_size):
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: size changed ({st_open.st_size} != {rec_size})")
                return 'retained_modified'

            rec_mtime = file_entry.get('file_mtime')
            if rec_mtime is not None and abs(float(st_open.st_mtime) - float(rec_mtime)) > 0.01:
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: mtime changed since backup ({st_open.st_mtime:.3f} != {float(rec_mtime):.3f})")
                return 'retained_modified'

            hasher = hashlib.new(alg)
            bytes_read = 0
            stream_chunk_size = min(HASH_CHUNK_SIZE, 1024 * 1024)
            while True:
                if self._is_job_cancelled(job_id):
                    self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: cancelled during checksum revalidation")
                    return 'cancelled'
                chunk = None
                chunk = os.read(fd, stream_chunk_size)
                if not chunk:
                    break
                hasher.update(chunk)
                bytes_read += len(chunk)

            if self._is_job_cancelled(job_id):
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: cancelled after checksum revalidation")
                return 'cancelled'

            if bytes_read != st_open.st_size:
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: incomplete source read ({bytes_read} != {st_open.st_size})")
                return 'retained_modified'

            if not verify_checksum_digest(hasher.hexdigest(), expected_hex):
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: {alg} checksum mismatch against archived file")
                return 'retained_modified'

            st_after_fd = os.fstat(fd)
            st_after_path = os.lstat(target_path)
            open_id = (st_open.st_dev, st_open.st_ino, st_open.st_size, st_open.st_mtime_ns, st_open.st_ctime_ns)
            fd_id = (st_after_fd.st_dev, st_after_fd.st_ino, st_after_fd.st_size, st_after_fd.st_mtime_ns, st_after_fd.st_ctime_ns)
            path_id = (st_after_path.st_dev, st_after_path.st_ino, st_after_path.st_size, st_after_path.st_mtime_ns, st_after_path.st_ctime_ns)

            if stat_mod.S_ISLNK(st_after_path.st_mode) or open_id != fd_id or open_id != path_id:
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: file modified or replaced during validation")
                return 'retained_modified'

            parent_dir = os.path.dirname(target_path)
            leaf_name = os.path.basename(target_path)
            dir_flags = os.O_RDONLY | getattr(os, 'O_DIRECTORY', 0) | getattr(os, 'O_NOFOLLOW', 0)
            dir_fd = os.open(parent_dir, dir_flags)
            st_dir_leaf = os.lstat(leaf_name, dir_fd=dir_fd)
            dir_leaf_id = (st_dir_leaf.st_dev, st_dir_leaf.st_ino, st_dir_leaf.st_size, st_dir_leaf.st_mtime_ns, st_dir_leaf.st_ctime_ns)
            if stat_mod.S_ISLNK(st_dir_leaf.st_mode) or dir_leaf_id != open_id:
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: target changed prior to unlink")
                return 'retained_modified'

            if self._is_job_cancelled(job_id):
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: cancelled before unlink")
                return 'cancelled'

            os.unlink(leaf_name, dir_fd=dir_fd)
            self.db.add_job_log(job_id, 'info', f"Verified and deleted archived source file: {rel_path}")
            return 'deleted'
        except OSError as exc:
            self.db.add_job_log(job_id, 'error', f"Failed validating/deleting local source file {rel_path}: {exc}")
            return 'failed'
        finally:
            if dir_fd is not None:
                try:
                    os.close(dir_fd)
                except OSError:
                    pass
            if fd is not None:
                if fcntl is not None:
                    try:
                        fcntl.flock(fd, fcntl.LOCK_UN)
                    except OSError:
                        pass
                try:
                    os.close(fd)
                except OSError:
                    pass

    @staticmethod
    def _has_reliable_smb_identity(stat_dict: Optional[dict]) -> Tuple[bool, str]:
        """Verify an SMB stat record contains non-empty change-detection and file-identity metadata."""
        if not isinstance(stat_dict, dict):
            return False, "stat metadata unavailable"

        missing = []
        size = stat_dict.get('size')
        if size is None or isinstance(size, bool) or not isinstance(size, int):
            missing.append("size")

        mtime = stat_dict.get('mtime')
        if mtime is None or isinstance(mtime, bool) or not isinstance(mtime, (int, float)):
            missing.append("mtime")

        write_raw = stat_dict.get('write_time_raw')
        if not isinstance(write_raw, str) or not write_raw.strip():
            missing.append("write_time_raw")

        change_raw = stat_dict.get('change_time_raw')
        if not isinstance(change_raw, str) or not change_raw.strip():
            missing.append("change_time_raw")

        raw_fid = stat_dict.get('file_id')
        if not isinstance(raw_fid, str) or raw_fid.strip() in ('', '0', '0x0'):
            missing.append("file_id")

        if missing:
            return False, ", ".join(missing)
        return True, ""

    @staticmethod
    def _smb_file_identity_matches(pre_stat: dict, post_stat: dict) -> Tuple[bool, str]:
        """Compare two reliable SMB stat snapshots without ever treating missing fields as equal."""
        if pre_stat.get('size') != post_stat.get('size'):
            return False, f"size {pre_stat.get('size')} != {post_stat.get('size')}"
        if pre_stat.get('mtime') != post_stat.get('mtime'):
            return False, f"mtime {pre_stat.get('mtime')} != {post_stat.get('mtime')}"

        if str(pre_stat.get('write_time_raw') or '').strip() != str(post_stat.get('write_time_raw') or '').strip():
            return False, "write_time_raw changed"
        if str(pre_stat.get('change_time_raw') or '').strip() != str(post_stat.get('change_time_raw') or '').strip():
            return False, "change_time_raw changed"

        pre_fid = pre_stat.get('file_id')
        post_fid = post_stat.get('file_id')
        pre_fid_norm = pre_fid.strip() if isinstance(pre_fid, str) and pre_fid.strip() not in ('', '0', '0x0') else None
        post_fid_norm = post_fid.strip() if isinstance(post_fid, str) and post_fid.strip() not in ('', '0', '0x0') else None
        if pre_fid_norm is not None or post_fid_norm is not None:
            if pre_fid_norm is None or post_fid_norm is None or pre_fid_norm != post_fid_norm:
                return False, f"file_id {pre_fid_norm!r} != {post_fid_norm!r}"

        pre_ct = pre_stat.get('create_time_raw')
        post_ct = post_stat.get('create_time_raw')
        pre_ct_norm = pre_ct.strip() if isinstance(pre_ct, str) and pre_ct.strip() else None
        post_ct_norm = post_ct.strip() if isinstance(post_ct, str) and post_ct.strip() else None
        if pre_ct_norm is not None or post_ct_norm is not None:
            if pre_ct_norm is None or post_ct_norm is None or pre_ct_norm != post_ct_norm:
                return False, "create_time_raw changed"

        return True, ""

    def _validate_and_delete_smb_archive_file(self, job_id: int, source_path: str, credentials: dict, file_entry: dict) -> str:
        """
        Fail-closed metadata + streaming content checksum validation and deletion for SMB source files.
        Returns one of: 'deleted', 'retained_unverified', 'retained_modified', 'failed', 'cancelled'.
        """
        from backend.archival_policy import parse_recorded_checksum, verify_checksum_digest

        rel_path = self._resolve_archive_rel_path(file_entry, source_path, local=False)
        if not rel_path:
            self.db.add_job_log(job_id, 'error', f"Refused SMB deletion for invalid relative path: {file_entry.get('file_path_on_tape') or file_entry.get('file_path')}")
            return 'failed'

        if self._is_job_cancelled(job_id):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: job cancelled before SMB validation")
            return 'cancelled'

        try:
            alg, expected_hex = parse_recorded_checksum(file_entry.get('checksum'))
        except ValueError as err:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: {err}")
            return 'retained_unverified'

        rec_size = file_entry.get('file_size')
        if rec_size is None:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: missing recorded file_size")
            return 'retained_unverified'

        if not self.smb_client or not hasattr(self.smb_client, 'stat_file') or not hasattr(self.smb_client, 'stream_checksum'):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB metadata/checksum verification unavailable")
            return 'retained_unverified'

        if getattr(self.smb_client, 'supports_atomic_verified_delete', False) is not True:
            self.db.add_job_log(
                job_id,
                'warning',
                f"Retained {rel_path}: automatic SMB source deletion is disabled because the SMB transport cannot guarantee file identity and replacement protection between validation and deletion",
            )
            return 'retained_unverified'

        try:
            pre_stat = self.smb_client.stat_file(
                source_path,
                credentials['username'],
                credentials['password'],
                rel_path,
                credentials['domain'],
            )
        except Exception as exc:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB metadata lookup failed ({exc})")
            return 'retained_unverified'

        if not isinstance(pre_stat, dict):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB metadata unavailable (stat_file returned None)")
            return 'retained_unverified'
        if pre_stat.get('missing'):
            self.db.add_job_log(job_id, 'warning', f"Source file already missing during SMB archival cleanup: {rel_path}")
            return 'failed'
        if pre_stat.get('is_dir') or pre_stat.get('is_reparse'):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB target is directory or reparse point")
            return 'failed'

        pre_size = pre_stat.get('size')
        pre_mtime = pre_stat.get('mtime')
        id_ok, id_reason = self._has_reliable_smb_identity(pre_stat)
        if not id_ok:
            self.db.add_job_log(
                job_id,
                'warning',
                f"Retained {rel_path}: reliable SMB file identity unavailable ({id_reason}); automatic deletion disabled for this file",
            )
            return 'retained_unverified'

        if int(pre_size) != int(rec_size):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB source size changed ({pre_size} != {rec_size})")
            return 'retained_modified'

        rec_mtime = file_entry.get('file_mtime')
        if rec_mtime is not None and abs(float(pre_mtime) - float(rec_mtime)) > 0.01:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB mtime changed ({float(pre_mtime):.3f} != {float(rec_mtime):.3f})")
            return 'retained_modified'

        try:
            stream_res = self.smb_client.stream_checksum(
                source_path,
                credentials['username'],
                credentials['password'],
                rel_path,
                credentials['domain'],
                algorithm=alg,
                chunk_size=min(HASH_CHUNK_SIZE, 1024 * 1024),
                cancel_check=lambda: self._is_job_cancelled(job_id),
                expected_size=int(pre_size),
            )
        except Exception as exc:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB checksum stream error ({exc})")
            return 'retained_unverified'

        if not isinstance(stream_res, dict) or not stream_res.get('ok'):
            if isinstance(stream_res, dict) and stream_res.get('cancelled'):
                self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: cancelled during SMB checksum verification")
                return 'cancelled'
            err_detail = stream_res.get('error') if isinstance(stream_res, dict) else 'invalid response'
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB content verification failed ({err_detail})")
            return 'retained_unverified'

        if int(stream_res.get('bytes_read', -1)) != int(pre_size):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: incomplete SMB read ({stream_res.get('bytes_read')} != {pre_size})")
            return 'retained_modified'

        if not verify_checksum_digest(stream_res.get('checksum'), expected_hex):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB {alg} checksum mismatch against archived file")
            return 'retained_modified'

        try:
            post_stat = self.smb_client.stat_file(
                source_path,
                credentials['username'],
                credentials['password'],
                rel_path,
                credentials['domain'],
            )
        except Exception as exc:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: post-hash SMB stat failed ({exc})")
            return 'retained_modified'

        if not isinstance(post_stat, dict) or post_stat.get('missing') or post_stat.get('is_dir') or post_stat.get('is_reparse'):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB source metadata lost before deletion")
            return 'retained_modified'

        post_id_ok, post_id_reason = self._has_reliable_smb_identity(post_stat)
        if not post_id_ok:
            self.db.add_job_log(
                job_id,
                'warning',
                f"Retained {rel_path}: reliable SMB file identity unavailable on post-validation check ({post_id_reason}); automatic deletion disabled for this file",
            )
            return 'retained_unverified'

        matched, mismatch_reason = self._smb_file_identity_matches(pre_stat, post_stat)
        if not matched:
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: SMB file modified or replaced during checksum validation ({mismatch_reason})")
            return 'retained_modified'

        if self._is_job_cancelled(job_id):
            self.db.add_job_log(job_id, 'warning', f"Retained {rel_path}: cancelled prior to SMB deletion")
            return 'cancelled'

        delete_kwargs = {}
        try:
            sig = inspect.signature(self.smb_client.delete_file)
            if 'treat_missing_as_success' in sig.parameters:
                delete_kwargs['treat_missing_as_success'] = False
        except (TypeError, ValueError):
            pass

        success = self.smb_client.delete_file(
            source_path,
            credentials['username'],
            credentials['password'],
            rel_path,
            credentials['domain'],
            **delete_kwargs,
        )
        if success:
            self.db.add_job_log(job_id, 'info', f"Verified and deleted archived SMB source file: {rel_path}")
            return 'deleted'

        self.db.add_job_log(job_id, 'error', f"Failed deleting verified SMB source file: {rel_path}")
        return 'failed'

    def execute_archival_policy(self, job_id: int, allow_pre_completion: bool = False) -> Dict[str, object]:
        """
        Execute fail-closed archival source deletion strictly after verified archival completion.

        Refuses deletion when:
        - archival policy is unsupported/ambiguous or non-destructive
        - job_type is not 'archive'
        - job was cancelled, failed, or (unless allow_pre_completion=True during finalization) not 'completed'
        - verification was disabled or file checksum is missing/invalid
        - current source content hash, size, mtime, or file identity cannot be established
          to match the verified archived record
        """
        from backend.archival_policy import normalize_archival_policy, ARCHIVAL_POLICY_DELETE_SOURCE

        no_op_result: Dict[str, object] = {
            'executed': False,
            'status': 'completed',
            'message': '',
            'archived_total': 0,
            'deleted': 0,
            'retained': 0,
            'skipped_modified': 0,
            'skipped_unverified': 0,
            'failed': 0,
            'cancelled': False,
        }

        job = self.db.get_job(job_id)
        if not job:
            return no_op_result

        raw_policy = job.get('archival_policy')
        try:
            policy = normalize_archival_policy(raw_policy)
        except ValueError as err:
            msg = f"Refusing archival deletion for job {job_id}: {err}"
            self.db.log_entry('error', 'archival', msg)
            self.db.add_job_log(job_id, 'error', msg)
            self.db.add_audit_log('archival_policy_rejected', 'system', msg, level='error', category='archival', detail={'job_id': job_id, 'policy': raw_policy})
            if not allow_pre_completion:
                self.db.update_job_status(job_id, 'warning', msg)
            return {**no_op_result, 'executed': True, 'status': 'warning', 'message': msg}

        if policy != ARCHIVAL_POLICY_DELETE_SOURCE:
            return no_op_result

        job_type = str(job.get('job_type') or 'backup').strip().lower()
        if job_type != 'archive':
            msg = f"Refusing archival deletion for job {job_id}: job_type is '{job_type}', not 'archive'"
            self.db.log_entry('warning', 'archival', msg)
            self.db.add_job_log(job_id, 'warning', msg)
            self.db.add_audit_log('archival_policy_refused', 'system', msg, level='warning', category='archival', detail={'job_id': job_id, 'job_type': job_type})
            return no_op_result

        status = job.get('status')
        status_ok = (status not in ('failed', 'cancelled', 'aborted')) if allow_pre_completion else (status == 'completed')
        if self._is_job_cancelled(job_id) or not status_ok:
            msg = f"Skipping archival deletion for job {job_id}: status is {status}"
            self.db.log_entry('warning', 'archival', msg)
            self.db.add_job_log(job_id, 'warning', msg)
            self.db.add_audit_log('archival_policy_skipped', 'system', msg, level='warning', category='archival', detail={'job_id': job_id, 'status': status})
            return no_op_result

        if not job.get('verify'):
            msg = f"Skipping archival deletion for job {job_id}: verification was disabled"
            self.db.log_entry('warning', 'archival', msg)
            self.db.add_job_log(job_id, 'warning', msg)
            self.db.add_audit_log('archival_policy_skipped', 'system', msg, level='warning', category='archival', detail={'job_id': job_id, 'reason': 'verify_disabled'})
            return no_op_result

        self.db.log_entry('info', 'archival', f"Executing fail-closed archival validation for job {job_id}")
        self.db.add_job_log(job_id, 'info', f"Starting verified archival source cleanup for job {job_id}")

        source_id = job.get('source_id')
        source = self.source_manager.get_source(source_id, include_password=True) if (self.source_manager and source_id) else None
        source_path = (source.get('source_path') if source else None) or job.get('smb_path') or ''
        if not source_path:
            msg = f"Archival deletion aborted for job {job_id}: source path not found"
            self.db.log_entry('error', 'archival', msg)
            self.db.add_job_log(job_id, 'error', msg)
            self.db.add_audit_log('archival_policy_failed', 'system', msg, level='error', category='archival', detail={'job_id': job_id})
            if not allow_pre_completion:
                self.db.update_job_status(job_id, 'warning', msg)
            return {**no_op_result, 'executed': True, 'status': 'warning', 'message': msg}

        if source:
            source_type = (source.get('source_type') or ('smb' if source_path.startswith('//') else 'local')).lower()
        else:
            source_type = 'smb' if source_path.startswith('//') else 'local'

        if source_type == 'local' and source_path.startswith('//browser/'):
            source_path = source_path.replace('//browser/', '', 1)

        if source_type not in ('smb', 'local'):
            msg = f"Archival source deletion is not implemented for source type '{source_type}'"
            self.db.log_entry('warning', 'archival', msg)
            self.db.add_job_log(job_id, 'warning', msg)
            self.db.add_audit_log('archival_policy_unsupported_source', 'system', msg, level='warning', category='archival', detail={'job_id': job_id, 'source_type': source_type})
            if not allow_pre_completion:
                self.db.update_job_status(job_id, 'warning', msg)
            return {**no_op_result, 'executed': True, 'status': 'warning', 'message': msg}

        job_files = self.db.get_files_by_job(job_id) or []
        deleted_files: List[str] = []
        retained_modified: List[str] = []
        retained_unverified: List[str] = []
        failed_files: List[str] = []
        cancelled = False

        if source_type == 'smb':
            credentials = {
                'username': (source or {}).get('username', ''),
                'password': (source or {}).get('password', ''),
                'domain': (source or {}).get('domain', ''),
            }
            for idx, file_entry in enumerate(job_files):
                label = file_entry.get('file_path_on_tape') or file_entry.get('file_path') or ''
                outcome = self._validate_and_delete_smb_archive_file(job_id, source_path, credentials, file_entry)
                if outcome == 'deleted':
                    deleted_files.append(label)
                elif outcome == 'retained_modified':
                    retained_modified.append(label)
                elif outcome == 'retained_unverified':
                    retained_unverified.append(label)
                elif outcome == 'cancelled':
                    retained_unverified.append(label)
                    remaining = [
                        (rem.get('file_path_on_tape') or rem.get('file_path') or '')
                        for rem in job_files[idx + 1:]
                    ]
                    if remaining:
                        retained_unverified.extend(remaining)
                        self.db.add_job_log(
                            job_id,
                            'warning',
                            f"Retained {len(remaining)} unprocessed files due to archival cancellation",
                        )
                    cancelled = True
                    break
                else:
                    failed_files.append(label)

        elif source_type == 'local':
            abs_root = os.path.realpath(source_path)
            for idx, file_entry in enumerate(job_files):
                label = file_entry.get('file_path_on_tape') or file_entry.get('file_path') or ''
                outcome = self._validate_and_delete_local_archive_file(job_id, abs_root, file_entry)
                if outcome == 'deleted':
                    deleted_files.append(label)
                elif outcome == 'retained_modified':
                    retained_modified.append(label)
                elif outcome == 'retained_unverified':
                    retained_unverified.append(label)
                elif outcome == 'cancelled':
                    retained_unverified.append(label)
                    remaining = [
                        (rem.get('file_path_on_tape') or rem.get('file_path') or '')
                        for rem in job_files[idx + 1:]
                    ]
                    if remaining:
                        retained_unverified.extend(remaining)
                        self.db.add_job_log(
                            job_id,
                            'warning',
                            f"Retained {len(remaining)} unprocessed files due to archival cancellation",
                        )
                    cancelled = True
                    break
                else:
                    failed_files.append(label)

        deleted_count = len(deleted_files)
        skipped_modified = len(retained_modified)
        skipped_unverified = len(retained_unverified)
        failed_count = len(failed_files)
        retained_total = skipped_modified + skipped_unverified + failed_count

        summary = (
            f"Archival complete for job {job_id}: {len(job_files)} archived, {deleted_count} deleted, "
            f"{skipped_modified} skipped (modified), {skipped_unverified} skipped (unverified), "
            f"{failed_count} failed ({retained_total} retained)"
        )
        has_partial_issues = (retained_total > 0 or cancelled)
        log_level = 'warning' if has_partial_issues else 'info'
        final_archival_status = 'warning' if has_partial_issues else 'completed'
        self.db.log_entry(log_level, 'archival', summary)
        self.db.add_job_log(job_id, log_level, summary)
        self.db.add_audit_log(
            'archival_source_cleanup',
            'system',
            summary,
            level=log_level,
            category='archival',
            detail={
                'job_id': job_id,
                'archived_total': len(job_files),
                'deleted': deleted_count,
                'retained': retained_total,
                'skipped_modified': skipped_modified,
                'skipped_unverified': skipped_unverified,
                'failed': failed_count,
                'cancelled': cancelled,
                'deleted_files': deleted_files[:50],
                'retained_files': (retained_modified + retained_unverified + failed_files)[:50],
            },
        )
        if has_partial_issues and not allow_pre_completion:
            self.db.update_job_status(job_id, 'warning', summary)
            self._emit_job_update(job_id, 'warning', summary)

        return {
            'executed': True,
            'status': final_archival_status,
            'message': summary,
            'archived_total': len(job_files),
            'deleted': deleted_count,
            'retained': retained_total,
            'skipped_modified': skipped_modified,
            'skipped_unverified': skipped_unverified,
            'failed': failed_count,
            'cancelled': cancelled,
        }
        
    # =========================================================================
    # Sanity Checks
    # =========================================================================
    
    def validate_file_path(self, path: str) -> Tuple[bool, str]:
        """Validate a file path for safety and compatibility"""
        if not path:
            return False, "Empty path"
        
        # Check path length
        if len(path) > MAX_PATH_LENGTH:
            return False, f"Path too long ({len(path)} > {MAX_PATH_LENGTH})"
        
        # Check filename length
        filename = os.path.basename(path)
        if len(filename) > MAX_FILENAME_LENGTH:
            return False, f"Filename too long ({len(filename)} > {MAX_FILENAME_LENGTH})"
        
        # Check for null bytes or other dangerous characters
        dangerous_chars = ['\x00', '\n', '\r']
        for char in dangerous_chars:
            if char in path:
                return False, f"Path contains dangerous character"
        
        # Normalize and check for path traversal
        normalized = os.path.normpath(path)
        if '..' in normalized.split(os.sep):
            return False, "Path traversal detected"
        
        return True, "OK"
    
    def validate_file_size(self, size: int) -> Tuple[bool, str]:
        """Validate file size is within acceptable limits"""
        if size < 0:
            return False, "Invalid negative file size"
        
        if size > MAX_SINGLE_FILE_SIZE:
            return False, f"File too large ({size} bytes > {MAX_SINGLE_FILE_SIZE})"
        
        return True, "OK"
    
    @staticmethod
    def _usable_bytes(capacity: int, used: int) -> int:
        return max(0, capacity - used - MIN_FREE_SPACE_BUFFER)

    def validate_tape_capacity(self, required_bytes: int, tape_barcode: str) -> Tuple[bool, str]:
        """Check if tape has sufficient capacity"""
        tape = self.db.get_tape(tape_barcode)
        if not tape:
            return False, f"Tape {tape_barcode} not found"
        
        capacity = tape.get('capacity_bytes', 0)
        used = tape.get('used_bytes', 0)
        available = capacity - used - MIN_FREE_SPACE_BUFFER
        
        if required_bytes > available:
            return False, f"Insufficient tape capacity ({required_bytes} > {available} available)"
        
        return True, "OK"
    
    def validate_smb_connection(self, smb_path: str, credentials: dict) -> Tuple[bool, str]:
        """Validate SMB connection before starting job"""
        try:
            result = self.smb_client.test_connection(smb_path, credentials)
            if isinstance(result, dict):
                if not result.get('success'):
                    return False, result.get('error', 'Connection failed')
                return True, "OK"
            if not result:
                return False, "Connection failed"
            return True, "OK"
        except Exception as e:
            return False, str(e)
    
    def validate_tape_ready(self, barcode: str, job_id: Optional[int] = None) -> Tuple[bool, str]:
        """Check if tape is ready for operation and verify reservation ownership."""
        tape = self.db.get_tape(barcode)
        if not tape:
            return False, f"Tape {barcode} not found in database"
        
        status = tape.get('status')
        reserved_by = tape.get('reserved_by_job')
        if reserved_by is not None and (job_id is None or int(reserved_by) != int(job_id)):
            return False, f"Tape {barcode} is reserved by job {reserved_by}"

        if status not in ('available', 'in_use', 'used', 'reserved'):
            return False, f"Tape {barcode} not available (status: {status})"
        if status == 'reserved' and reserved_by is None:
            return False, f"Tape {barcode} is reserved without owner"
        
        from backend.utils.validation import is_cleaning_media
        if is_cleaning_media(tape, barcode):
            return False, f"Tape {barcode} is a cleaning tape"
        
        return True, "OK"
    
    def preflight_check(self, job_config: dict) -> Tuple[bool, List[str]]:
        """
        Run comprehensive preflight checks before starting a job.
        Returns (success, list of issues)
        """
        issues = []
        
        # Check job type
        job_type = job_config.get('job_type', 'backup')
        
        if job_type in ('backup', 'archive'):
            source_id = job_config.get('source_id')
            if not source_id:
                issues.append("No source selected")
            source = self.source_manager.get_source(source_id, include_password=True) if (source_id and self.source_manager) else None
            if not source:
                issues.append(f"Source '{source_id}' not found")
            else:
                source_type = source.get('source_type') or 'smb'
                source_path = source.get('source_path')
                if source_type == 'smb':
                    if not source_path:
                        issues.append("No SMB path specified")
                    else:
                        valid, msg = self.validate_smb_connection(source_path, source)
                        if not valid:
                            issues.append(f"SMB connection: {msg}")
            
            # Check tapes
            tapes = job_config.get('tapes', [])
            if not tapes:
                issues.append("No tapes specified for backup")
            
            for tape in tapes:
                valid, msg = self.validate_tape_ready(tape)
                if not valid:
                    issues.append(msg)
        
        elif job_type == 'restore':
            # Check restore targets
            files = job_config.get('files', [])
            if not files:
                issues.append("No files specified for restore")
            
            # Validate destination
            destination = job_config.get('destination')
            if destination:
                valid, msg = self.validate_file_path(destination)
                if not valid:
                    issues.append(f"Destination path: {msg}")
        
        # Check tape library status
        relevant_controllers = set()
        if self.library_manager:
            # Check libraries for specified tapes
            tapes = job_config.get('tapes', [])
            for barcode in tapes:
                c = self.library_manager.find_controller_for_tape(barcode)
                if c: relevant_controllers.add(c)
        
        # If no specific libraries found (or no tapes specified), check default
        if not relevant_controllers:
            relevant_controllers.add(self.tape_controller)

        for controller in relevant_controllers:
            try:
                library_info = controller.get_library_info()
                if not library_info.get('online'):
                    lib_id = getattr(controller, 'library_id', 'default')
                    issues.append(f"Tape library '{lib_id}' is offline")
            except Exception as e:
                issues.append(f"Cannot connect to tape library: {e}")
        
        # Check disk space for staging
        try:
            staging_path = Path(tempfile.gettempdir())
            statvfs = os.statvfs(staging_path)
            free_space = statvfs.f_frsize * statvfs.f_bavail
            if free_space < MIN_FREE_SPACE_BUFFER:
                issues.append(f"Low disk space for staging ({free_space} bytes)")
        except Exception as e:
            issues.append(f"Cannot check disk space: {e}")
        
        return len(issues) == 0, issues
    
    # =========================================================================
    # File Operations with Integrity Checks
    # =========================================================================
    
    def calculate_checksum(self, file_path: str, algorithm: str = 'sha256') -> str:
        """Calculate checksum of a file with chunked reading for large files"""
        try:
            if algorithm.lower() == 'sha256':
                return sha256_file(file_path, chunk_size=HASH_CHUNK_SIZE)
            hasher = hashlib.new(algorithm)
            with open(file_path, 'rb') as f:
                while True:
                    chunk = f.read(HASH_CHUNK_SIZE)
                    if not chunk:
                        break
                    hasher.update(chunk)
            return hasher.hexdigest()
        except Exception as e:
            logger.error(f"Checksum calculation failed for {file_path}: {e}")
            raise
    
    def calculate_checksum_from_data(self, data: bytes, algorithm: str = 'sha256') -> str:
        """Calculate checksum from data in memory"""
        return hashlib.new(algorithm, data).hexdigest()
    
    def verify_file_integrity(self, file_path: str, expected_checksum: str) -> bool:
        """Verify file integrity by comparing checksums"""
        try:
            actual_checksum = self.calculate_checksum(file_path)
            return actual_checksum == expected_checksum
        except Exception:
            return False
    
    def safe_copy_file(self, src: str, dst: str, verify: bool = True) -> Tuple[bool, str]:
        """
        Copy a file with integrity verification.
        Handles large files with chunked copying.
        """
        try:
            src_path = Path(src)
            dst_path = Path(dst)
            
            # Validate paths
            valid, msg = self.validate_file_path(src)
            if not valid:
                return False, f"Source path invalid: {msg}"
            
            valid, msg = self.validate_file_path(dst)
            if not valid:
                return False, f"Destination path invalid: {msg}"
            
            # Check source exists
            if not src_path.exists():
                return False, f"Source file not found: {src}"
            
            # Validate size
            size = src_path.stat().st_size
            valid, msg = self.validate_file_size(size)
            if not valid:
                return False, msg
            
            # Ensure destination directory exists
            dst_path.parent.mkdir(parents=True, exist_ok=True)
            
            # Calculate source checksum if verifying
            src_checksum = ''
            if verify:
                src_checksum = self.calculate_checksum(src)
            
            # Copy with chunked read/write for large files
            with open(src, 'rb') as src_file:
                with open(dst, 'wb') as dst_file:
                    while True:
                        chunk = src_file.read(WRITE_CHUNK_SIZE)
                        if not chunk:
                            break
                        dst_file.write(chunk)
            
            # Verify if requested
            if verify and src_checksum:
                if not self.verify_file_integrity(dst, src_checksum):
                    # Remove corrupt destination
                    try:
                        os.remove(dst)
                    except OSError:
                        pass
                    return False, "Integrity verification failed after copy"
            
            # Preserve timestamps
            src_stat = src_path.stat()
            os.utime(dst, (src_stat.st_atime, src_stat.st_mtime))
            
            return True, src_checksum
            
        except Exception as e:
            logger.error(f"File copy failed {src} -> {dst}: {e}")
            return False, str(e)
    
    # =========================================================================
    # Backup Operations
    # =========================================================================
    
    def start_backup_job(self, job_id: int, encryption_password: Optional[str] = None):
        """Start a backup job with comprehensive error handling"""
        job = self.db.get_job(job_id)
        if not job:
            logger.error(f"Job {job_id} not found")
            return
        
        drive = job.get('drive', 0) if job else 0

        # Initialize job tracking
        with self._lock:
            self.job_locks[job_id] = threading.Lock()
            self.pause_flags[job_id] = threading.Event()
            self.cancel_flags[job_id] = threading.Event()
            self.active_jobs[job_id] = {
                'progress': JobProgress(start_time=time.time()),
                'status': JobStatus.RUNNING
            }
        
        try:
            tapes_raw = job.get('tapes', [])
            if isinstance(tapes_raw, str):
                required_tapes = json.loads(tapes_raw)
            elif isinstance(tapes_raw, list):
                required_tapes = tapes_raw
        except Exception:
            required_tapes = []

        drive_lock = None
        drive_lock_acquired = False
        try:
            if drive == -1:
                # Auto-Queue Mode: Poll for ANY available drive
                self.db.update_job_status(job_id, 'queued')
                self._emit_job_update(job_id, 'queued', 'Waiting for available drive...')
                
                logger.info(f"Job {job_id} entering tape-aware selection loop. Required: {required_tapes}")

                selected_drive = None
                iteration = 0
                while selected_drive is None:
                    # Determine candidate drives from library info (not empty drive_locks keys)
                    drive_count = 1
                    try:
                        if self.tape_controller and hasattr(self.tape_controller, 'get_library_info'):
                            lib_info = self.tape_controller.get_library_info() or {}
                            if isinstance(lib_info, dict) and lib_info.get('drives'):
                                drive_count = max(1, int(lib_info['drives']))
                    except Exception:
                        drive_count = 1
                    candidate_drives = list(self.drive_locks.keys()) or list(range(drive_count))
                    for d_idx in candidate_drives:
                        self.drive_locks.setdefault(d_idx, threading.Lock())
                    
                    # Prefer drives that already have matching tape mounted to minimize mechanical wear
                    optimal_drives = []
                    if required_tapes:
                        for d in candidate_drives:
                            check_ctrl = self.tape_controller
                            if self.library_manager:
                                for r_tape in required_tapes:
                                    found = self.library_manager.find_controller_for_tape(r_tape)
                                    if found:
                                        check_ctrl = found
                                        break
                            if check_ctrl and check_ctrl._get_mounted_tape(d) in required_tapes:
                                optimal_drives.append(d)
                    
                    for candidate in optimal_drives:
                        lock = self.drive_locks.get(candidate)
                        if lock and lock.acquire(blocking=False):
                            selected_drive = candidate
                            drive_lock = lock
                            drive_lock_acquired = True
                            logger.info(f"Tape-Aware Job {job_id}: Selected optimal drive {selected_drive} (matching media mounted)")
                            break
                    
                    if selected_drive is not None:
                        break

                    # Progress feedback
                    if iteration % 5 == 0:
                         self._emit_job_update(job_id, 'queued', 'Optimizing drive selection (searching for matching media)...')
                    
                    # Brief grace period so a job with matching media can claim its warm drive
                    time.sleep(1.0) 
                    iteration += 1

                    # Fall back to any available drive
                    random.shuffle(candidate_drives)
                    for candidate in candidate_drives:
                        lock = self.drive_locks.get(candidate)
                        if lock and lock.acquire(blocking=False):
                            selected_drive = candidate
                            drive_lock = lock
                            drive_lock_acquired = True
                            break
                    
                    if selected_drive is not None:
                        break

                    # Wait in short intervals before retrying while staying responsive to cancel
                    for _ in range(50):
                        if self.cancel_flags[job_id].is_set():
                            self.db.update_job_status(job_id, 'cancelled')
                            self._emit_job_update(job_id, 'cancelled')
                            if self.webhook_service:
                                self.webhook_service.trigger_event("JOB_CANCELLED", {"job_id": job_id})
                            return
                        time.sleep(0.1)
                
                drive = selected_drive
                # Update job definition in memory and DB so _execute_backup knows the drive
                job['drive'] = drive 
                self.db.update_job_info(job_id, {'drive': drive})
            else:
                # Specific Drive Mode
                drive_lock = self.drive_locks[drive]
                if drive_lock.acquire(blocking=False):
                    drive_lock_acquired = True
                else:
                    self.db.update_job_status(job_id, 'waiting_for_drive')
                    self._emit_job_update(job_id, 'waiting_for_drive', f'Waiting for drive {drive}')
                    while not drive_lock.acquire(timeout=5):
                        if self.cancel_flags[job_id].is_set():
                            self.db.update_job_status(job_id, 'cancelled')
                            self._emit_job_update(job_id, 'cancelled')
                            return
                    drive_lock_acquired = True

            self.db.update_job_status(job_id, 'running')
            self._emit_job_update(job_id, 'started')
            
            # Run Pre-Job Hook
            pre_hook = job.get('pre_job_hook')
            if pre_hook:
                self._emit_job_update(job_id, 'running', f"Executing pre-hook: {pre_hook}")
                hook_res = hook_service.execute_hook(pre_hook, job_id)
                if not hook_res['success']:
                    error_msg = f"Pre-hook {pre_hook} failed: {hook_res.get('error') or 'Non-zero exit'}"
                    logger.error(error_msg)
                    self.db.add_job_log(job_id, 'error', error_msg)
                    raise Exception(f"Job aborted: Pre-hook failed ({hook_res.get('exit_code')})")
                else:
                    self.db.add_job_log(job_id, 'info', f"Pre-hook {pre_hook} completed successfully")

            # Initialize spanning session if needed
            if self.spanning_manager and len(required_tapes) > 1:
                logger.info(f"Initializing spanning session for job {job_id} with {len(required_tapes)} tapes")
                initial_tape = required_tapes[0]
                self.spanning_manager.create_session(job_id, initial_tape, drive=drive)

            # Run the backup
            self._execute_backup(job_id, job, encryption_password=encryption_password)
            
            # Run Post-Job Hook
            post_hook = job.get('post_job_hook')
            if post_hook:
                self._emit_job_update(job_id, 'running', f"Executing post-hook: {post_hook}")
                hook_res = hook_service.execute_hook(post_hook, job_id)
                if not hook_res['success']:
                    logger.warning(f"Post-hook {post_hook} failed for job {job_id}: {hook_res.get('error') or 'Non-zero exit'}")
                    self.db.add_job_log(job_id, 'warning', f"Post-hook {post_hook} failed: {hook_res.get('stderr')}")
                else:
                    self.db.add_job_log(job_id, 'info', f"Post-hook {post_hook} completed successfully")
            
        except Exception as e:
            logger.exception(f"Backup job {job_id} failed with exception")
            self.db.update_job_status(job_id, 'failed')
            self.db.log_entry('error', 'backup', f"Job {job_id} failed: {e}")
            self._emit_job_update(job_id, 'failed', str(e))
            if self.webhook_service:
                self.webhook_service.trigger_event("JOB_FAILED", {"job_id": job_id, "error": str(e)})
        
        finally:
            # Cleanup
            with self._lock:
                self.active_jobs.pop(job_id, None)
                self.job_locks.pop(job_id, None)
                self.pause_flags.pop(job_id, None)
                self.cancel_flags.pop(job_id, None)
            if drive_lock_acquired and drive_lock is not None:
                drive_lock.release()
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()
    
    def _backup_with_tar(self, job_id: int, source_path: str, tapes: List[str],
                        credential: Optional[Dict], drive: int, file_list: List[Dict],
                        compression: str, encryption: str, encryption_password: Optional[str],
                        backup_set_id: Optional[str] = None) -> bool:
        """Perform a multi-tape backup using tar and TapeSpanningManager"""
        if encryption == 'software':
            raise ValueError("Software encryption is not supported with TAR multi-tape spanning")

        from contextlib import nullcontext

        temp_list = None
        tar_log_path = None
        hw_enc_enabled = False
        session = (
            TapeSession(
                self.tape_controller,
                tapes[0],
                "backup",
                job_id,
                drive=drive,
                library_manager=self.library_manager,
                detail=tapes[0],
                mount=False,
                existing_reservation_owner=job_id,
            )
            if tapes
            else None
        )
        controller = session.controller if session else self.tape_controller
        try:
            with (session if session is not None else nullcontext()):
                if session is not None:
                    controller = session.controller
                try:
                    if encryption == 'hardware' and hasattr(controller, 'enable_hardware_encryption'):
                        if not controller.enable_hardware_encryption(drive=drive):
                            raise RuntimeError(f"Failed to enable hardware encryption on drive {drive}")
                        hw_enc_enabled = True
                        self._verify_hw_encryption_if_available(controller, drive, job_id)

                    # 1. Prepare file list for tar
                    with tempfile.NamedTemporaryFile(mode='w', suffix='.list', delete=False) as f:
                        for file_info in file_list:
                            # In this mode, we expect source_path to be the local mount point of the source
                            f.write(file_info['path'] + '\n')
                        temp_list = f.name

                    # 2. Resolve drive device for tar
                    device = "/dev/nst0"  # Fallback
                    if hasattr(controller, '_get_device'):
                        device = controller._get_device(drive)
                    elif hasattr(controller, 'get_drive_device'):
                        device = controller.get_drive_device(drive)

                    # 3. Build tar command
                    extra_args = []
                    if compression == 'zstd':
                        extra_args.extend(['-I', 'zstd'])
                    elif compression == 'lz4':
                        extra_args.extend(['-I', 'lz4'])
                    elif compression == 'gzip':
                        extra_args.append('-z')

                    cmd = self.spanning_manager.build_tar_command(
                        job_id, device, temp_list, extra_args
                    )

                    self.db.add_job_log(job_id, "info", f"Executing tar spanning command: {' '.join(cmd)}")

                    # 4. Execute tar in its own process group with file-backed output to avoid PIPE deadlocks
                    with tempfile.NamedTemporaryFile(mode='w+', prefix=f'fossilsafe_tar_{job_id}_', suffix='.log', delete=False) as log_f:
                        tar_log_path = log_f.name
                        process = subprocess.Popen(
                            cmd,
                            stdout=log_f,
                            stderr=subprocess.STDOUT,
                            text=True,
                            cwd=source_path,
                            start_new_session=True,
                        )

                    # Monitor progress
                    while process.poll() is None:
                        # Check for cancellation
                        if self.cancel_flags.get(job_id) and self.cancel_flags[job_id].is_set():
                            try:
                                os.killpg(process.pid, signal.SIGTERM)
                            except OSError:
                                process.terminate()
                            try:
                                process.wait(timeout=10)
                            except subprocess.TimeoutExpired:
                                try:
                                    os.killpg(process.pid, signal.SIGKILL)
                                except OSError:
                                    process.kill()
                                process.wait(timeout=5)
                            self.spanning_manager.fail_session(job_id, "Cancelled by user")
                            return False

                        # Check for pause
                        if self.pause_flags.get(job_id) and self.pause_flags[job_id].is_set():
                            try:
                                os.killpg(process.pid, signal.SIGSTOP)
                            except OSError:
                                process.send_signal(signal.SIGSTOP)
                            while self.pause_flags[job_id].is_set() and not self.cancel_flags[job_id].is_set():
                                time.sleep(1)
                            try:
                                os.killpg(process.pid, signal.SIGCONT)
                            except OSError:
                                process.send_signal(signal.SIGCONT)

                        # Check spanning status
                        status = self.spanning_manager.get_session_status(job_id)
                        if status and status.get('state') == 'failed':
                            try:
                                os.killpg(process.pid, signal.SIGTERM)
                            except OSError:
                                process.terminate()
                            return False

                        time.sleep(1)

                    if process.returncode != 0:
                        stderr = ""
                        if tar_log_path and os.path.exists(tar_log_path):
                            try:
                                with open(tar_log_path, 'r', errors='replace') as lf:
                                    stderr = lf.read()[-4000:]
                            except Exception:
                                pass
                        error_msg = f"tar failed with code {process.returncode}: {stderr}"
                        self.db.add_job_log(job_id, "error", error_msg)
                        self.spanning_manager.fail_session(job_id, error_msg)
                        return False

                    # 5. Mark session complete
                    self.spanning_manager.complete_session(job_id)
                    self.db.add_job_log(job_id, "info", "Tar-based spanning backup completed successfully")

                    # 6. Record processed files in database catalog
                    try:
                        archived_records = []
                        primary_tape = tapes[0] if tapes else "UNKNOWN"
                        for f_info in file_list:
                            f_path = f_info.get('path', '')
                            archived_records.append({
                                'job_id': job_id,
                                'tape_barcode': primary_tape,
                                'file_path': os.path.join(source_path, f_path),
                                'file_name': os.path.basename(f_path),
                                'file_size': f_info.get('size', 0),
                                'file_path_on_tape': f_path,
                                'checksum': f_info.get('checksum', ''),
                                'tape_position': 0,
                                'backup_set_id': backup_set_id,
                                'file_mtime': f_info.get('mtime'),
                            })
                        if archived_records:
                            self.db.batch_insert_archived_files(archived_records)
                            self.db.add_job_log(job_id, "info", f"Cataloged {len(archived_records)} files into database")
                    except Exception as catalog_err:
                        self.db.add_job_log(job_id, "warning", f"Failed to catalog files: {catalog_err}")
                finally:
                    if hw_enc_enabled and hasattr(controller, 'disable_hardware_encryption'):
                        try:
                            controller.disable_hardware_encryption(drive=drive)
                        except Exception as enc_err:
                            logger.error(f"Failed to disable hardware encryption after tar job {job_id}: {enc_err}")

            if session is not None:
                cleanup_errors = []
                if session.unmount_error is not None:
                    cleanup_errors.append(f"unmount failed: {session.unmount_error}")
                if session.unload_error is not None:
                    cleanup_errors.append(f"unload failed: {session.unload_error}")
                if cleanup_errors:
                    error_msg = f"Tape cleanup failed after tar job {job_id}: {'; '.join(cleanup_errors)}"
                    logger.error(error_msg)
                    self.db.add_job_log(job_id, "error", error_msg)
                    if self.spanning_manager:
                        self.spanning_manager.fail_session(job_id, error_msg)
                    return False

            return True
        except Exception as e:
            logger.exception(f"Error in _backup_with_tar for job {job_id}")
            self.db.add_job_log(job_id, "error", f"Spanning backup exception: {e}")
            if self.spanning_manager:
                self.spanning_manager.fail_session(job_id, str(e))
            return False
        finally:
            if session is not None and session.unmount_error is not None:
                logger.error(f"Failed to unmount tape after tar job {job_id}: {session.unmount_error}")
            if session is not None and session.unload_error is not None:
                logger.error(f"Failed to unload tape after tar job {job_id}: {session.unload_error}")
            if self.spanning_manager and hasattr(self.spanning_manager, 'cleanup_job_artifacts'):
                try:
                    self.spanning_manager.cleanup_job_artifacts(job_id)
                except Exception:
                    pass
            if temp_list and os.path.exists(temp_list):
                try: os.remove(temp_list)
                except: pass
            if tar_log_path and os.path.exists(tar_log_path):
                try: os.remove(tar_log_path)
                except: pass

    def _execute_backup(self, job_id: int, job: dict, resume_state: Optional[dict] = None, encryption_password: Optional[str] = None):
        """Execute the actual backup operation"""
        source_id = job.get('source_id')
        smb_path = ''
        source_type = 'smb'
        source = None
        from backend.utils.bandwidth import BandwidthLimiter
        bandwidth_limiter = BandwidthLimiter.from_mibps(job.get('bandwidth_limit_mibps'))

        if source_id and self.source_manager:
            source = self.source_manager.get_source(source_id, include_password=True)
            if not source:
                raise Exception(f"Source '{source_id}' not found for job {job_id}")
            source_type = source.get('source_type') or 'smb'
            smb_path = source.get('source_path', '')
        else:
            # Handle manual path or browser upload from DB
            smb_path = job.get('smb_path')
            if not smb_path:
                raise Exception("source_id or valid source_path is required for backups")
            
            # Simple heuristic for source_type if not provided
            if smb_path.startswith('//browser/'):
                source_type = 'local'
            elif smb_path.startswith('//'):
                source_type = 'smb'
            else:
                source_type = 'local'
        
        if source_type == 'smb' and self.smb_client:
             smb_path = self.smb_client._normalize_path(smb_path)
        elif source_type == 'local':
            from backend.utils.validation import validate_local_path
            valid, path_err = validate_local_path(smb_path)
            if not valid:
                raise PermissionError(path_err or f"Restricted local source path: {smb_path}")
        
        tapes = json.loads(job.get('tapes', '[]')) if isinstance(job.get('tapes'), str) else job.get('tapes', [])
        verify = job.get('verify', True)
        compression = job.get('compression', 'none')
        encryption = job.get('encryption', 'none')
        # Use provided password (Zero-K) or fallback to DB if absolutely necessary (legacy/hardware)
        if not encryption_password:
            encryption_password = job.get('encryption_password')
        
        drive = job.get('drive', 0)
        backup_mode = (job.get('backup_mode') or 'full').lower()
        if backup_mode not in ('full', 'incremental'):
            backup_mode = 'full'
        
        # Determine logical path for backup set tracking
        logical_path = smb_path
        if source_type == 'rsync':
            logical_path = f"rsync://{source.get('rsync_host') if source else 'unknown'}/{source.get('source_path') if source else ''}"
        elif source_type == 's3':
            logical_path = f"s3://{source.get('s3_bucket') if source else 'unknown'}"
            
        backup_set_id = compute_backup_set_id([logical_path])
        self.db.add_backup_set(backup_set_id, [logical_path])
        try:
            self.db.update_job_info(job_id, {"backup_set_id": backup_set_id, "backup_mode": backup_mode})
        except Exception:
            pass
        
        progress = self.active_jobs[job_id]['progress']
        
        credentials = {}
        if source_type == 'smb':
            if not source:
                raise Exception(f"SMB source information missing for job {job_id}")
            credentials = {
                'username': source.get('username'),
                'password': source.get('password'),
                'domain': source.get('domain', '')
            }
        elif source_type == 'local':
            credentials = {}
        elif source_type == 'nfs':
            credentials = {} # NFS usually authenticated via IP/Host or mount options
        elif (source_type == 'rsync' or source_type == 'ssh'):
            from backend.sources.rsync_source import RsyncSource
            norm = RsyncSource.normalize_config(source or {})
            credentials = {
                'username': norm['user'],
                'host': norm['host'],
                'port': norm['port'],
                'path': norm['path'],
            }
        elif source_type in ('s3', 'b2'):
            cfg = dict((source or {}).get('config_secret') or {})
            if (source or {}).get('s3_bucket') and not cfg.get('bucket'):
                cfg['bucket'] = source['s3_bucket']
            if (source or {}).get('s3_region') and not cfg.get('region'):
                cfg['region'] = source['s3_region']
            credentials = {
                's3_bucket': (source or {}).get('s3_bucket'),
                'rclone_config': cfg,
            }
        else:
            raise Exception(f"Source type '{source_type}' not supported for backups")
        
        if not tapes and not (job.get('duplicate') or is_streaming_enabled(self.db)):
            raise RuntimeError("No eligible tapes specified for backup job")

        library_id = job.get('library_id')
        if not library_id and self.library_manager and tapes:
            try:
                ctrl_info = self.library_manager.find_controller_for_tape(tapes[0])
                if ctrl_info and getattr(ctrl_info, 'library_id', None):
                    library_id = ctrl_info.library_id
            except Exception:
                library_id = None

        main_mount_point = None
        drive_reserved = False
        try:
            acquired, busy_reason = drive_reservations.acquire(
                drive,
                "backup",
                job_id,
                detail=f"tapes={','.join(str(t) for t in tapes)}",
                library_id=library_id,
            )
            if not acquired:
                raise RuntimeError(busy_reason or f"Drive {drive} is busy")
            drive_reserved = True

            # Handle NFS mounting for the whole job
            if source_type == 'nfs':
                success, mount_result = NFSSource.mount(
                    source.get('nfs_server', ''),
                    source.get('nfs_export', '')
                )
                if not success:
                    raise Exception(f"NFS mount failed: {mount_result}")
                main_mount_point = mount_result
                smb_path = main_mount_point # Override smb_path with local mount point for scanner & pipeline
            
            # Enumerate files with hashes (plan stage)
            self._emit_job_update(job_id, 'scanning', 'Scanning source files...')
            scan_start = time.time()
            try:
                files = self._scan_source_with_hashes(
                    smb_path,
                    credentials,
                    cancel_check=lambda: self.cancel_flags[job_id].is_set(),
                    source_type=source_type,
                    source=source
                )
                from backend.utils.glob_filter import should_include_path, validate_glob_patterns
                inc_pats = validate_glob_patterns(job.get('include_patterns') or (source or {}).get('include_patterns'))
                exc_pats = validate_glob_patterns(job.get('exclude_patterns') or (source or {}).get('exclude_patterns'))
                if inc_pats or exc_pats:
                    files = [f for f in files if should_include_path(f.get('path', ''), inc_pats, exc_pats)]
                progress.total_files = len(files)
                progress.total_bytes = sum(f.get('size', 0) for f in files)
            except RuntimeError as e:
                if "cancelled" in str(e).lower():
                    self.db.update_job_status(job_id, 'cancelled')
                    self._emit_job_update(job_id, 'cancelled')
                    if self.webhook_service:
                        self.webhook_service.trigger_event("JOB_CANCELLED", {"job_id": job_id})
                    return
                raise Exception(f"Failed to scan source: {e}")
            except Exception as e:
                raise Exception(f"Failed to scan source: {e}")

            scan_duration = time.time() - scan_start
            self.db.add_job_log(
                job_id,
                "info",
                f"Scan complete: {len(files)} files ({progress.total_bytes} bytes) in {scan_duration:.1f}s",
            )

            if not files:
                self.db.update_job_status(job_id, 'completed')
                self._emit_job_update(job_id, 'completed', 'No files to backup')
                manifest = {
                    "job_id": job_id,
                    "backup_set_id": backup_set_id,
                    "sources": [smb_path],
                    "backup_mode": backup_mode,
                    "generated": datetime.utcnow().isoformat() + "Z",
                    "total_files": 0,
                    "total_bytes": 0,
                    "files": [],
                    "tape_map": {},
                }
                manifest_path = self._write_snapshot_manifest(backup_set_id, job_id, manifest)
                self.db.add_backup_snapshot(
                    backup_set_id,
                    job_id,
                    manifest_path,
                    0,
                    0,
                    {}
                )
                return

            plan = None
            if backup_mode == 'incremental':
                last_snapshot = self._load_last_snapshot(backup_set_id)
                if last_snapshot:
                    catalog_index = self.db.get_checksum_catalog()
                    available_tapes = [tape.get('barcode') for tape in self.db.get_tape_inventory()]
                    plan = compute_incremental_plan(files, last_snapshot, catalog_index, available_tapes)
                else:
                    self.db.add_job_log(
                        job_id,
                        "warning",
                        "No previous snapshot found; running incremental job as full backup",
                    )

            if plan is None:
                plan_summary = {
                    "total_files": len(files),
                    "total_bytes": sum(f.get('size', 0) for f in files),
                    "to_backup_files": len(files),
                    "to_backup_bytes": sum(f.get('size', 0) for f in files),
                    "skipped_files": 0,
                    "skipped_bytes": 0,
                    "reason_counts": {PLAN_REASON_NEW: len(files)},
                    "reason_bytes": {PLAN_REASON_NEW: sum(f.get('size', 0) for f in files)},
                }
                plan = {
                    "to_backup": [{**entry, "reason": PLAN_REASON_NEW} for entry in files],
                    "skipped": [],
                    "summary": plan_summary,
                }

            plan_summary = plan["summary"]
            self.db.update_job_info(job_id, {
                "total_files": plan_summary["to_backup_files"],
                "total_size": plan_summary["to_backup_bytes"],
                "plan_total_files": plan_summary["total_files"],
                "plan_total_size": plan_summary["total_bytes"],
                "plan_skipped_files": plan_summary["skipped_files"],
                "plan_skipped_size": plan_summary["skipped_bytes"],
            })
            self.db.add_job_log(
                job_id,
                "info",
                f"Plan: {plan_summary['to_backup_files']} to backup, "
                f"{plan_summary['skipped_files']} skipped "
                f"({plan_summary['total_files']} total)",
                details=json.dumps(plan_summary.get("reason_counts", {})),
            )

            files_to_backup = plan["to_backup"]
            progress.total_files = plan_summary["to_backup_files"]
            progress.total_bytes = plan_summary["to_backup_bytes"]

            if plan_summary["to_backup_files"] == 0:
                self.db.add_job_log(job_id, "info", "No new files to backup, but proceeding with catalog generation")

            self._emit_job_update(
                job_id,
                'running',
                f'Plan ready: {plan_summary["to_backup_files"]} files ({plan_summary["to_backup_bytes"]} bytes)'
            )

            is_smb_source = smb_path.startswith('//')
            files_for_external = []
            for entry in files_to_backup:
                relative_path = entry.get("path")
                if is_smb_source:
                    full_path = relative_path
                else:
                    full_path = os.path.join(smb_path, relative_path)
                files_for_external.append({
                    **entry,
                    "path": full_path,
                    "relative_path": relative_path,
                    "smb_path": smb_path if is_smb_source else None,
                })

            # Duplication flow
            if job.get('duplicate'):
                if not self.duplication_engine:
                    raise Exception("Duplication engine is not available")
                success = self.duplication_engine.execute_backup_with_duplication(
                    job_id=job_id,
                    source_path=smb_path,
                    tapes=tapes,
                    credential=credentials,
                    drive=drive,
                    file_list=files_for_external
                )
                if success:
                    confirmed_paths = self._confirmed_paths_from_db(job_id, smb_path)
                    confirmed_files = self._filter_confirmed_snapshot_files(plan, confirmed_paths)
                    self._finalize_snapshot(
                        job_id,
                        backup_set_id,
                        smb_path,
                        backup_mode,
                        confirmed_files,
                        plan_summary
                    )
                return

            # Streaming pipeline flow
            if self.streaming_pipeline and is_streaming_enabled(self.db):
                if not tapes:
                    raise Exception("No tapes specified for streaming backup")
                if len(tapes) > 1:
                    self.db.log_entry('warning', 'backup',
                        f"Streaming pipeline supports one tape per job. Using {tapes[0]}.")
                success = self.streaming_pipeline.execute_streaming_backup(
                    job_id=job_id,
                    source_path=smb_path,
                    tape_barcode=tapes[0],
                    credential=credentials,
                    drive=drive,
                    file_list=files_for_external,
                    compression=compression,
                    encryption=encryption,
                    encryption_password=encryption_password
                )
                if success:
                    confirmed_paths = self._confirmed_paths_from_db(job_id, smb_path)
                    confirmed_files = self._filter_confirmed_snapshot_files(plan, confirmed_paths)
                    self._finalize_snapshot(
                        job_id,
                        backup_set_id,
                        smb_path,
                        backup_mode,
                        confirmed_files,
                        plan_summary
                    )
                return

            # Deterministic packing order: largest first, tie-break by relative path
            files_to_backup.sort(key=lambda f: (-int(f.get('size', 0) or 0), str(f.get('path', ''))))

            # Resume handling
            resume_state = resume_state or {}
            last_file_index = max(0, int(resume_state.get('last_file_index', 0) or 0))
            last_file_path = resume_state.get('last_file_path') or ''
            resume_current_tape = resume_state.get('current_tape') or ''

            if last_file_path:
                for idx, file_info in enumerate(files_to_backup):
                    if file_info.get('path') == last_file_path:
                        last_file_index = idx + 1
                        break

            file_idx = min(last_file_index, len(files_to_backup))
            current_tape_idx = 0
            if resume_current_tape and resume_current_tape in tapes:
                current_tape_idx = tapes.index(resume_current_tape)

            state = {}
            if resume_state:
                progress.processed_files = int(resume_state.get('files_completed', 0) or 0)
                progress.processed_bytes = int(resume_state.get('bytes_written', 0) or 0)
                state = resume_state.get('state', {})
                if isinstance(state, str):
                    try:
                        state = json.loads(state)
                    except Exception:
                        state = {}
                progress.current_file = state.get('current_file', '')
                progress.errors = state.get('errors', [])
            
            # Spanning flow (only when multi_tape_mode is explicitly configured as tar)
            multi_tape_mode = (self.db.get_setting('multi_tape_mode', 'ltfs') or 'ltfs').lower()
            if self.spanning_manager and len(tapes) > 1 and multi_tape_mode == 'tar' and not (job.get('duplicate') or is_streaming_enabled(self.db)):
                self.db.add_job_log(job_id, "info", "Using tar-based multi-tape spanning")
                success = self._backup_with_tar(
                    job_id=job_id,
                    source_path=smb_path,
                    tapes=tapes,
                    credential=credentials,
                    drive=drive,
                    file_list=files_for_external,
                    compression=compression,
                    encryption=encryption,
                    encryption_password=encryption_password,
                    backup_set_id=backup_set_id,
                )
                if success:
                    confirmed_paths = self._confirmed_paths_from_db(job_id, smb_path)
                    confirmed_files = self._filter_confirmed_snapshot_files(plan, confirmed_paths)
                    self._finalize_snapshot(
                        job_id,
                        backup_set_id,
                        smb_path,
                        backup_mode,
                        confirmed_files,
                        plan_summary
                    )
                return

            # Process each tape
            succeeded_paths = set()
            failed_files: List[Dict] = []
            handled_tapes = set()
            catalog_or_integrity_failed = False
            run_id = uuid.uuid4().hex
            volumes = []
            if state.get('released_volumes'):
                volumes = state['released_volumes']
                run_id = state['run_id']
                members = [v['barcode'] for v in volumes]
                prior = set(members)
                if (uuid.UUID(hex=run_id).hex != run_id or not current_tape_idx
                        or tapes[current_tape_idx] != resume_current_tape
                        or members != [t for t in tapes[:current_tape_idx] if t in prior]
                        or file_idx != progress.processed_files or file_idx >= len(files_to_backup)):
                    raise ValueError("Invalid released-volume checkpoint")
                rows = self.db.get_files_by_job(job_id)
                recorded = {r['file_path']: r['checksum'] for r in rows}
                if len(recorded) != file_idx or {r['tape_barcode'] for r in rows} != prior:
                    raise ValueError("Archive rows do not match released volumes")
                for item in files_to_backup[:file_idx]:
                    path = os.path.join(smb_path, item['path'])
                    if not recorded.get(path) or recorded[path] != item.get('checksum'):
                        raise ValueError("Source or archived rows changed since volume checkpoint")
                    succeeded_paths.add(item['path'])
            if len(set(tapes)) != len(tapes):
                raise ValueError("Duplicate cartridge in backup selection")

            while file_idx < len(files_to_backup) and current_tape_idx < len(tapes):
                # Check for cancellation
                if self.cancel_flags[job_id].is_set():
                    self.db.update_job_status(job_id, 'cancelled')
                    self._emit_job_update(job_id, 'cancelled')
                    return

                # Check for pause
                while self.pause_flags[job_id].is_set():
                    time.sleep(1)
                    if self.cancel_flags[job_id].is_set():
                        self.db.update_job_status(job_id, 'cancelled')
                        return

                tape_barcode = tapes[current_tape_idx]
                tape_loaded = False
                tape_reserved_in_db = False
                mount_point = None
                tape_bytes_written = 0
                tape_used = 0
                tape_capacity = 0
                tape_used_measured = False
                tape_written_files: List[Dict] = []
                volume_full = False
                cleanup_ok = True
                session = None

                try:
                    # Verify cartridge selection & reservation ownership before hardware load
                    from backend.utils.validation import cleaning_cartridge
                    if cleaning_cartridge(tape_barcode, self.db):
                        msg = f"Cleaning cartridge {tape_barcode} is ineligible for backup"
                        self.db.add_job_log(job_id, "error", msg)
                        progress.errors.append({'type': 'tape_reservation', 'tape': tape_barcode, 'error': msg})
                        current_tape_idx += 1
                        continue

                    tape_rec = self.db.get_tape(tape_barcode)
                    if tape_rec is not None:
                        ready_ok, ready_msg = self.validate_tape_ready(tape_barcode, job_id=job_id)
                        if not ready_ok:
                            self.db.add_job_log(job_id, "error", f"Tape eligibility check failed for {tape_barcode}: {ready_msg}")
                            progress.errors.append({
                                'type': 'tape_reservation',
                                'tape': tape_barcode,
                                'error': ready_msg
                            })
                            current_tape_idx += 1
                            continue

                        try:
                            self.db.reserve_tape(tape_barcode, job_id)
                            tape_reserved_in_db = True
                        except Exception as res_err:
                            self.db.add_job_log(job_id, "error", f"Failed to reserve tape {tape_barcode}: {res_err}")
                            progress.errors.append({
                                'type': 'tape_reservation',
                                'tape': tape_barcode,
                                'error': str(res_err)
                            })
                            current_tape_idx += 1
                            continue

                    session = TapeSession(
                        self.tape_controller,
                        tape_barcode,
                        "backup",
                        job_id,
                        drive=drive,
                        library_manager=self.library_manager,
                        detail=tape_barcode,
                        mount=False,
                        existing_reservation_owner=job_id,
                        status_callback=lambda phase, msg, jid=job_id: self._set_job_phase(jid, phase, msg),
                    )

                    try:
                        with session:
                            controller = session.controller
                            tape_loaded = True
                            handled_tapes.add(tape_barcode)
                            self.db.update_tape_status(tape_barcode, 'in_use')

                            hw_enc_enabled = False
                            try:
                                if hasattr(controller, '_get_mounted_tape'):
                                    mounted_bc = controller._get_mounted_tape(drive)
                                    if isinstance(mounted_bc, str) and mounted_bc.strip() and mounted_bc.strip() != str(tape_barcode).strip():
                                        raise RuntimeError(
                                            f"Drive {drive} mounted unexpected cartridge '{mounted_bc}' instead of '{tape_barcode}'"
                                        )

                                # Enable Hardware Encryption if requested
                                if encryption == 'hardware':
                                    self.db.add_job_log(job_id, "info", f"Enabling hardware encryption for tape {tape_barcode}")
                                    success = controller.enable_hardware_encryption(drive=drive)
                                    if not success:
                                        raise Exception(f"Failed to enable hardware encryption on drive {drive}")
                                    hw_enc_enabled = True
                                    self._verify_hw_encryption_if_available(controller, drive, job_id)

                                # Mount LTFS
                                try:
                                    mount_point = session.mount_volume()
                                    if hasattr(controller, '_get_mounted_tape'):
                                        mounted_bc = controller._get_mounted_tape(drive)
                                        if isinstance(mounted_bc, str) and mounted_bc.strip() and mounted_bc.strip() != str(tape_barcode).strip():
                                            raise RuntimeError(
                                                f"Drive {drive} mounted unexpected cartridge '{mounted_bc}' instead of '{tape_barcode}'"
                                            )
                                except Exception as e:
                                    self.db.add_job_log(job_id, "error", f"Tape mount failed for {tape_barcode}: {e}")
                                    progress.errors.append({
                                        'type': 'mount',
                                        'tape': tape_barcode,
                                        'error': str(e)
                                    })
                                    current_tape_idx += 1
                                    continue

                                portable_recovery.validate_existing(Path(mount_point), tape_barcode)
                                # Measure actual LTFS volume capacity and free space
                                tape_info = self.db.get_tape(tape_barcode)
                                tape_capacity = tape_info.get('capacity_bytes', 0) if tape_info else 0
                                tape_used = tape_info.get('used_bytes', 0) if tape_info else 0
                                try:
                                    if mount_point and os.path.exists(mount_point):
                                        st = os.statvfs(mount_point)
                                        measured_total = int(st.f_frsize * st.f_blocks)
                                        measured_avail = int(st.f_frsize * st.f_bavail)
                                        measured_used = max(0, measured_total - measured_avail)
                                        if measured_total > 0:
                                            tape_capacity = measured_total
                                            tape_used = measured_used
                                            tape_used_measured = True
                                            try:
                                                self.db.execute(
                                                    "UPDATE tapes SET capacity_bytes = ? WHERE barcode = ?",
                                                    (measured_total, tape_barcode),
                                                )
                                                self.db.commit()
                                            except Exception:
                                                pass
                                except Exception as stat_err:
                                    logger.warning(f"statvfs failed for {mount_point}: {stat_err}")

                                tape_available = self._usable_bytes(tape_capacity, tape_used)
                                self.db.add_job_log(job_id, "info", f"Tape {tape_barcode}: capacity={tape_capacity}, used={tape_used}, available={tape_available}")
                                if tape_available <= 0:
                                    err_msg = f"No usable tape capacity available on {tape_barcode} (capacity={tape_capacity}, used={tape_used})"
                                    self.db.add_job_log(job_id, "error", err_msg)
                                    progress.errors.append({'type': 'no_capacity', 'tape': tape_barcode, 'error': err_msg})
                                    current_tape_idx += 1
                                    continue

                                if resume_state and tape_barcode == resume_current_tape:
                                    try:
                                        tape_bytes_written = self.db.get_archived_size_for_job_tape(
                                            job_id,
                                            tape_barcode
                                        )
                                    except Exception as e:
                                        logger.warning(f"Failed to read resume tape usage: {e}")

                                # Backup files to this tape
                                consecutive_error_msg = None
                                consecutive_error_count = 0
                                while file_idx < len(files_to_backup) and tape_bytes_written < tape_available:
                                    file_info = files_to_backup[file_idx]
                                    file_path = file_info.get('path', '')
                                    file_size = file_info.get('size', 0)

                                    # Check if file fits on current tape
                                    if file_size > tape_available - tape_bytes_written:
                                        # Try next file or move to next tape
                                        if file_size > tape_available and current_tape_idx + 1 == len(tapes):
                                            # File too large for any single tape? Split needed
                                            err_entry = {
                                                'type': 'file_too_large',
                                                'file': file_path,
                                                'path': file_path,
                                                'size': file_size,
                                                'error': 'File exceeds available tape capacity',
                                            }
                                            progress.errors.append(err_entry)
                                            failed_files.append(err_entry)
                                            file_idx += 1
                                            continue
                                        else:
                                            # Switch to next tape
                                            break

                                    # Check for cancel/pause
                                    if self.cancel_flags[job_id].is_set():
                                        break

                                    while self.pause_flags[job_id].is_set():
                                        if self.cancel_flags[job_id].is_set():
                                            break
                                        time.sleep(1)

                                    if self.cancel_flags[job_id].is_set():
                                        break

                                    # Backup the file
                                    progress.current_file = file_path
                                    self.db.add_job_log(job_id, "info", f"Backing up file {file_idx+1}/{len(files_to_backup)}: {file_path} ({file_size} bytes)")
                                    self._emit_job_update(job_id, 'running', f'Backing up: {file_path}')

                                    abort_tape_errors = False
                                    try:
                                        # Preserve earlier snapshots and reserve catalog paths.
                                        stored = file_path
                                        if (Path(file_path).parts[0].startswith('FOSSILSAFE_')
                                                or os.path.lexists(Path(mount_point) / file_path)):
                                            stored = f"FOSSILSAFE_VERSIONS/{run_id}/{file_path}"
                                        file_info['storage_path'] = stored
                                        success, checksum, tape_position = self._backup_single_file(
                                            job_id, file_info, smb_path, credentials,
                                            mount_point, verify, compression, encryption, encryption_password, source_type,
                                            throttle=bandwidth_limiter,
                                        )

                                        if success:
                                            consecutive_error_msg = None
                                            consecutive_error_count = 0
                                            tape_written_files.append({
                                                'path': file_path,
                                                'file_path_on_tape': stored,
                                                'stored_sha256': file_info.get('stored_sha256'),
                                                'size': file_size,
                                                'checksum': checksum,
                                                'mtime': file_info.get('mtime'),
                                                'tape_position': tape_position,
                                                **({'mode': int(file_info['mode'])} if file_info.get('mode') is not None else {}),
                                            })

                                            self.db.add_job_log(job_id, "info", f"Payload {file_path} written, catalog pending. Tape pos: {tape_position}")
                                            tape_bytes_written += file_size
                                            progress.processed_files += 1
                                            progress.processed_bytes += file_size

                                            # Update job progress regularly
                                            if progress.processed_files % 10 == 0:
                                                self._update_progress(job_id)
                                        else:
                                            err_str = str(checksum or '')
                                            self.db.add_job_log(job_id, "error", f"Backup failed for {file_path}: {checksum}")
                                            err_entry = {
                                                'type': 'backup_failed',
                                                'file': file_path,
                                                'path': file_path,
                                                'size': file_size,
                                                'error': checksum,
                                            }
                                            progress.errors.append(err_entry)
                                            failed_files.append(err_entry)
                                            if err_str == consecutive_error_msg:
                                                consecutive_error_count += 1
                                            else:
                                                consecutive_error_msg = err_str
                                                consecutive_error_count = 1
                                            if consecutive_error_count >= 5:
                                                self.db.add_job_log(job_id, "error", f"Aborting tape {tape_barcode} after {consecutive_error_count} consecutive identical write errors: {err_str}")
                                                abort_tape_errors = True

                                    except _VolumeFull as exc:
                                        volume_full = True
                                        self.db.add_job_log(job_id, "warning",
                                            f"Volume {tape_barcode} cannot fit {file_path} ({exc}). Finalizing before retry.")
                                        break  # Keep file_idx on the unwritten file.
                                    except Exception as e:
                                        err_str = str(e)
                                        logger.exception(f"Exception during backup of {file_path}")
                                        self.db.add_job_log(job_id, "error", f"Exception backing up {file_path}: {e}")
                                        err_entry = {
                                            'type': 'backup_exception',
                                            'file': file_path,
                                            'path': file_path,
                                            'size': file_size,
                                            'error': err_str,
                                        }
                                        progress.errors.append(err_entry)
                                        failed_files.append(err_entry)
                                        if err_str == consecutive_error_msg:
                                            consecutive_error_count += 1
                                        else:
                                            consecutive_error_msg = err_str
                                            consecutive_error_count = 1
                                        if consecutive_error_count >= 5:
                                            self.db.add_job_log(job_id, "error", f"Aborting tape {tape_barcode} after {consecutive_error_count} consecutive identical write errors: {err_str}")
                                            abort_tape_errors = True

                                    file_idx += 1
                                    if abort_tape_errors:
                                        break

                                    # Update progress
                                    self._update_progress(job_id)

                                # Sequential end-of-tape verification BEFORE catalog write and unmount
                                verify_failed = []
                                if verify and mount_point and tape_written_files and not self.cancel_flags[job_id].is_set():
                                    self._set_job_phase(job_id, 'verifying', f'Verifying {len(tape_written_files)} file(s) on {tape_barcode}...')
                                    verify_failed = self._verify_tape_contents(
                                        job_id=job_id,
                                        tape_barcode=tape_barcode,
                                        mount_point=mount_point,
                                        written_files=tape_written_files,
                                        compression=compression,
                                        encryption=encryption,
                                        encryption_password=encryption_password,
                                    )
                                if verify_failed:
                                    failed_set = {f['path'] for f in verify_failed}
                                    for bad in list(tape_written_files):
                                        if bad['path'] in failed_set:
                                            bad_rel = bad.get('file_path_on_tape') or bad['path']
                                            bad_size = int(bad.get('size', 0) or 0)
                                            progress.processed_files = max(0, progress.processed_files - 1)
                                            progress.processed_bytes = max(0, progress.processed_bytes - bad_size)
                                            tape_bytes_written = max(0, tape_bytes_written - bad_size)
                                            try:
                                                bad_full = os.path.join(mount_point, bad_rel.lstrip('/'))
                                                if os.path.isfile(bad_full) and not os.path.islink(bad_full):
                                                    os.unlink(bad_full)
                                            except OSError:
                                                pass
                                    tape_written_files = [f for f in tape_written_files if f['path'] not in failed_set]
                                    succeeded_paths.difference_update(failed_set)
                                    progress.errors.extend(verify_failed)
                                    failed_files.extend(verify_failed)
                                # Write per-job catalog to tape BEFORE unmounting
                                # Skip publishing unverified payloads if cancelled mid-tape on a verify=True job.
                                if self.cancel_flags[job_id].is_set() and verify:
                                    tape_written_files = []
                                if mount_point and tape_written_files:
                                    try:
                                        self._set_job_phase(job_id, 'writing_catalog', f'Writing signed catalog and recovery metadata to {tape_barcode}...')
                                        tape_manifest = {
                                            "run_id": run_id,
                                            "previous_volumes": volumes,
                                            "final_volume": file_idx >= len(files_to_backup) and not self.cancel_flags[job_id].is_set(),
                                            "partial_failures": len(failed_files),
                                            "next_candidate": tapes[current_tape_idx+1] if current_tape_idx+1 < len(tapes) else None,
                                            "inherited_files": [
                                                {"path": f["path"], "checksum": f["checksum"], "size": f.get("size")}
                                                for f in plan.get("skipped", [])
                                            ],
                                            "job_id": job_id,
                                            "backup_set_id": backup_set_id,
                                            "sources": [smb_path],
                                            "backup_mode": backup_mode,
                                            "generated": datetime.utcnow().isoformat() + "Z",
                                            "total_files": len(tape_written_files),
                                            "total_bytes": sum(int(f.get("size", 0) or 0) for f in tape_written_files),
                                            "files": tape_written_files,
                                        }
                                        tape_map_for_tape = {
                                            tape_barcode: {
                                                "files": tape_written_files,
                                                "total_bytes": tape_manifest["total_bytes"],
                                            }
                                        }
                                        digest = self._write_tape_catalog(
                                            job_id,
                                            tape_manifest,
                                            tape_map_for_tape,
                                            tape_barcode=tape_barcode,
                                            mount_point=mount_point,
                                        )
                                        volumes.append({'barcode': tape_barcode, 'hash': digest})
                                    except Exception as cat_err:
                                        logger.error(f"Failed to write signed on-tape catalog for {tape_barcode}: {cat_err}")
                                        self.db.add_job_log(job_id, "error", f"Catalog write/signing failed on {tape_barcode}: {cat_err}")
                                        catalog_or_integrity_failed = True
                                        progress.errors.append({
                                            'type': 'catalog',
                                            'tape': tape_barcode,
                                            'error': str(cat_err),
                                        })
                            finally:
                                if hw_enc_enabled:
                                    try:
                                        self.db.add_job_log(job_id, "info", f"Disabling hardware encryption after job on drive {drive}")
                                        controller.disable_hardware_encryption(drive=drive)
                                    except Exception as e:
                                        cleanup_ok = False
                                        logger.error(f"Failed to disable hardware encryption on {tape_barcode}: {e}")
                                        progress.errors.append({'type': 'cleanup', 'tape': tape_barcode, 'error': str(e)})
                    except Exception as e:
                        self.db.add_job_log(job_id, "error", f"Tape load failed for {tape_barcode}: {e}")
                        progress.errors.append({
                            'type': 'tape_load',
                            'tape': tape_barcode,
                            'error': str(e)
                        })
                        current_tape_idx += 1
                        continue
                finally:
                    if session is not None:
                        if session.unmount_error is not None:
                            cleanup_ok = False
                            logger.error(f"Failed to unmount tape {tape_barcode}: {session.unmount_error}")
                            self.db.add_job_log(job_id, "error", f"Failed to unmount {tape_barcode}: {session.unmount_error}")
                            progress.errors.append({'type': 'unmount', 'tape': tape_barcode, 'error': str(session.unmount_error)})
                        if session.unload_error is not None:
                            cleanup_ok = False
                            logger.error(f"Failed to unload tape {tape_barcode}: {session.unload_error}")
                            self.db.add_job_log(job_id, "error", f"Failed to unload {tape_barcode}: {session.unload_error}")
                            progress.errors.append({'type': 'unload', 'tape': tape_barcode, 'error': str(session.unload_error)})

                    if tape_loaded and cleanup_ok:
                        try:
                            if tape_used_measured or tape_bytes_written > 0:
                                self.db.update_tape_usage(tape_barcode, tape_used + tape_bytes_written)
                        except Exception as e:
                            cleanup_ok = False
                            logger.error(f"Failed to update tape usage for {tape_barcode}: {e}")
                            progress.errors.append({'type': 'usage_update', 'tape': tape_barcode, 'error': str(e)})

                    if tape_reserved_in_db:
                        try:
                            if cleanup_ok:
                                self.db.release_tape(tape_barcode, job_id)
                            else:
                                self.db.update_tape_status(tape_barcode, 'error')
                        except Exception as e:
                            logger.error(f"Failed to update reservation/status for {tape_barcode}: {e}")
                            progress.errors.append({'type': 'tape_status', 'tape': tape_barcode, 'error': str(e)})

                if catalog_or_integrity_failed or not cleanup_ok:
                    break
                # Publish only verified rows after the signed catalog and LTFS
                # indexes have been flushed and the drive has been released.
                if tape_written_files:
                    rows = []
                    for item in tape_written_files:
                        name = os.path.basename(item['path'])
                        rows.append(dict(
                            job_id=job_id, tape_barcode=tape_barcode,
                            file_path=os.path.join(smb_path, item['path']),
                            file_name=name, file_extension=os.path.splitext(name)[1].lower(),
                            file_path_on_tape=item['file_path_on_tape'], file_size=item['size'],
                            checksum=item['checksum'], tape_position=item['tape_position'],
                            backup_set_id=backup_set_id, file_mtime=item['mtime'],
                            file_mode=item.get('mode'),
                            is_encrypted=encryption == 'software',
                            compression=(compression or 'none').lower(),
                            encryption_algorithm=('aes-256-gcm' if encryption == 'software' else (encryption or 'none')),
                            copy_type=None,
                        ))
                    try:
                        self.db.batch_insert_archived_files(rows)
                    except Exception:
                        self.db.rollback()
                        raise
                    succeeded_paths.update(item['path'] for item in tape_written_files)
                    if (file_idx < len(files_to_backup) and current_tape_idx + 1 < len(tapes)
                            and not progress.errors and not self.cancel_flags[job_id].is_set()):
                        self._save_checkpoint(job_id, file_idx, tapes[current_tape_idx + 1],
                                              tape_written_files[-1]['path'], run_id, volumes)
                current_tape_idx += 1
                if volume_full:
                    if current_tape_idx < len(tapes):
                        self.db.add_job_log(job_id, "info",
                            f"Released {tape_barcode}. Next candidate for {file_path}: {tapes[current_tape_idx]}")
                    else:
                        self.db.add_job_log(job_id, "error", f"No remaining volume for {file_path}")

            # Zero-change incremental/differential: write signed empty catalog with inherited_files
            if (not files_to_backup and plan.get("skipped") and tapes
                    and not self.cancel_flags[job_id].is_set() and backup_mode != 'full'):
                tape_barcode = tapes[0]
                zc_session = TapeSession(
                    self.tape_controller,
                    tape_barcode,
                    "backup",
                    job_id,
                    drive=drive,
                    library_manager=self.library_manager,
                    detail=tape_barcode,
                    existing_reservation_owner=job_id,
                )
                try:
                    with zc_session:
                        mount_point = zc_session.mount_point
                        tape_manifest = {
                            "run_id": run_id,
                            "previous_volumes": [],
                            "final_volume": True,
                            "partial_failures": 0,
                            "next_candidate": None,
                            "inherited_files": [
                                {"path": f["path"], "checksum": f["checksum"], "size": f.get("size")}
                                for f in plan.get("skipped", [])
                            ],
                            "job_id": job_id,
                            "backup_set_id": backup_set_id,
                            "sources": [smb_path],
                            "backup_mode": backup_mode,
                            "generated": datetime.utcnow().isoformat() + "Z",
                            "total_files": 0,
                            "total_bytes": 0,
                            "files": [],
                        }
                        digest = self._write_tape_catalog(
                            job_id,
                            tape_manifest,
                            {tape_barcode: {"files": [], "total_bytes": 0}},
                            tape_barcode=tape_barcode,
                            mount_point=mount_point,
                        )
                        volumes.append({'barcode': tape_barcode, 'hash': digest})
                except Exception as zc_err:
                    logger.error(f"Failed to write zero-change incremental catalog on {tape_barcode}: {zc_err}")
                    self.db.add_job_log(job_id, "error", f"Catalog write failed on {tape_barcode}: {zc_err}")
                    catalog_or_integrity_failed = True
                    progress.errors.append({'type': 'catalog', 'tape': tape_barcode, 'error': str(zc_err)})
                finally:
                    if zc_session.unmount_error is not None:
                        progress.errors.append({'type': 'unmount', 'tape': tape_barcode, 'error': str(zc_session.unmount_error)})
                    if zc_session.unload_error is not None:
                        progress.errors.append({'type': 'unload', 'tape': tape_barcode, 'error': str(zc_session.unload_error)})

            # Record any planned files that were never reached (e.g. out of tape capacity)
            recorded_failed_paths = {f.get('path') for f in failed_files if f.get('path')}
            unbacked_up = [f for f in files_to_backup if f.get('path') not in succeeded_paths]
            for f in unbacked_up:
                f_path = f.get('path')
                if f_path not in recorded_failed_paths:
                    err_entry = {
                        'type': 'not_backed_up',
                        'file': f_path,
                        'path': f_path,
                        'size': f.get('size', 0),
                        'error': 'File was not backed up (tape unavailable or out of capacity)',
                    }
                    failed_files.append(err_entry)
                    progress.errors.append(err_entry)
                    recorded_failed_paths.add(f_path)
            
            # Final status
            if self.cancel_flags[job_id].is_set():
                self.db.update_job_status(job_id, 'cancelled')
                self._emit_job_update(job_id, 'cancelled')
                if self.webhook_service:
                    self.webhook_service.trigger_event("JOB_CANCELLED", {"job_id": job_id})
            elif progress.errors:
                self._update_progress(job_id, force=True)
                has_cleanup_error = any(
                    isinstance(err, dict) and err.get('type') in ('unmount', 'unload', 'cleanup', 'tape_reservation')
                    for err in progress.errors
                )
                if catalog_or_integrity_failed or has_cleanup_error or (progress.processed_files == 0 and len(files_to_backup) > 0):
                    err_msg = f"Backup failed with {len(progress.errors)} errors"
                    self.db.update_job_status(job_id, 'failed', err_msg, error=err_msg)
                    self.db.log_entry('error', 'backup', f"Job {job_id} failed: {err_msg}")
                    self._emit_job_update(job_id, 'failed', err_msg)
                    if self.webhook_service:
                        self.webhook_service.trigger_event("JOB_FAILED", {"job_id": job_id, "error": err_msg, "errors": len(progress.errors)})
                else:
                    err_msg = f"Completed with {len(progress.errors)} errors"
                    self.db.update_job_status(job_id, 'completed_with_errors', err_msg)
                    self.db.log_entry('warning', 'backup', f"Job {job_id} completed_with_errors: {err_msg}")
                    self._emit_job_update(job_id, 'completed_with_errors', err_msg)
                    if self.webhook_service:
                        self.webhook_service.trigger_event(
                            "JOB_COMPLETED",
                            {"job_id": job_id, "status": "completed_with_errors", "errors": len(progress.errors)},
                        )
                    # Record ONLY confirmed files (skipping failed/unwritten files so next incremental retries them)
                    confirmed_files = self._filter_confirmed_snapshot_files(plan, succeeded_paths)
                    self._finalize_snapshot(
                        job_id,
                        backup_set_id,
                        smb_path,
                        backup_mode,
                        confirmed_files,
                        plan_summary,
                        failed_files=failed_files,
                        write_tape_catalog=False,
                    )
            else:
                self._update_progress(job_id, force=True)
                self.db.update_job_progress(
                    job_id,
                    files_written=progress.processed_files,
                    bytes_written=progress.processed_bytes,
                )

                confirmed_files = self._filter_confirmed_snapshot_files(plan, succeeded_paths)
                self._finalize_snapshot(
                    job_id,
                    backup_set_id,
                    smb_path,
                    backup_mode,
                    confirmed_files,
                    plan_summary,
                    failed_files=[],
                    write_tape_catalog=False,
                )

                final_status = 'completed'
                final_message = 'Backup completed successfully'
                archival_payload = None

                # Run archival cleanup BEFORE emitting final job completion status or webhooks
                try:
                    archival_result = self.execute_archival_policy(job_id, allow_pre_completion=True)
                    if isinstance(archival_result, dict) and archival_result.get('executed'):
                        archival_payload = archival_result
                        if archival_result.get('status') in ('warning', 'failed'):
                            final_status = str(archival_result.get('status'))
                            final_message = str(archival_result.get('message') or 'Archival cleanup completed with warnings')
                        elif archival_result.get('message'):
                            final_message = str(archival_result.get('message'))
                except Exception as e:
                    logger.exception(f"Archival policy execution failed for job {job_id}: {e}")
                    err_msg = f"Archival policy execution failed for job {job_id}: {e}"
                    self.db.log_entry('error', 'archival', err_msg)
                    self.db.add_job_log(job_id, 'error', err_msg)
                    self.db.add_audit_log(
                        'archival_policy_error',
                        'system',
                        err_msg,
                        level='error',
                        category='archival',
                        detail={'job_id': job_id, 'error': str(e)},
                    )
                    final_status = 'warning'
                    final_message = f"Backup completed, but archival cleanup failed: {e}"

                if final_status == 'completed':
                    self.db.update_job_status(job_id, 'completed', message=final_message)
                    self.db.log_entry(
                        'success',
                        'backup',
                        f"Job {job_id} completed: {progress.processed_files} files, {progress.processed_bytes} bytes",
                    )
                else:
                    self.db.update_job_status(job_id, final_status, message=final_message, error=final_message)
                    self.db.log_entry('warning', 'backup', final_message)

                self._emit_job_update(job_id, final_status, final_message)
                if self.webhook_service:
                    webhook_data = {
                        "job_id": job_id,
                        "status": final_status,
                        "message": final_message,
                    }
                    if archival_payload is not None:
                        webhook_data["archival"] = archival_payload
                    self.webhook_service.trigger_event("JOB_COMPLETED", webhook_data)

        except Exception as e:
            logger.exception(f"Backup job {job_id} failed: {e}")
            self.db.update_job_status(job_id, 'failed', str(e))
            self._emit_job_update(job_id, 'failed', str(e))
            if self.webhook_service:
                self.webhook_service.trigger_event("JOB_FAILED", {"job_id": job_id, "error": str(e)})
        finally:
            if drive_reserved:
                drive_reservations.release(drive, job_id, library_id=library_id)
            if main_mount_point:
                try:
                    NFSSource.unmount(main_mount_point)
                except Exception as cleanup_e:
                    logger.error(f"Failed to unmount NFS source: {cleanup_e}")


    def _is_streaming_codec_v3_enabled(self) -> bool:
        """Return True when single-pass FSLTO03 streaming encoding is explicitly enabled."""
        if not hasattr(self.db, 'get_setting'):
            return False
        raw = self.db.get_setting('streaming_codec_v3_enabled', False)
        if isinstance(raw, bool):
            return raw
        return str(raw or '').strip().lower() in ('true', '1', 'yes', 'enabled')

    def _verify_hw_encryption_if_available(self, controller, drive: int, job_id: int) -> None:
        """Verify drive encryption state via stenc when installed; fail closed if inactive."""
        if not shutil.which('stenc'):
            return
        drive_dev = None
        if hasattr(controller, '_get_device'):
            try:
                drive_dev = controller._get_device(drive)
            except Exception:
                drive_dev = None
        if not drive_dev:
            return
        from backend.kms_provider import verify_hardware_encryption_state
        status = verify_hardware_encryption_state(drive_dev)
        if status.get('encrypted') is False:
            raise RuntimeError(f"Hardware encryption verification failed on {drive_dev}: {status.get('error') or 'inactive'}")
        if status.get('encrypted') is None:
            self.db.add_job_log(job_id, "warning", f"Hardware encryption state inconclusive on {drive_dev}: {status.get('error') or status.get('reason') or 'unknown'}")

    @staticmethod
    def split_large_file(src_path: str, part_capacities: List[int], out_dir_fn, rel_path: str, volume_barcodes: Optional[List[str]] = None) -> Dict:
        """Split a file exceeding single-volume capacity into ordered LTFS parts."""
        from backend.tape.chunk_splitter import split_file_into_parts
        return split_file_into_parts(src_path, part_capacities, out_dir_fn, rel_path, volume_barcodes=volume_barcodes)

    def _write_to_tape(self, src_path: str, dest_path: str, throttle=None) -> None:
        """Copy file contents and mtime to LTFS without preserving restrictive source mode bits."""
        os.makedirs(os.path.dirname(dest_path), exist_ok=True)
        # Only clean up a newly created payload, never an existing version.
        created = None
        try:
            with open(src_path, 'rb') as src, open(dest_path, 'xb') as dst:
                created = os.fstat(dst.fileno())
                if throttle is None:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                else:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        throttle.consume(len(chunk))
                        dst.write(chunk)
        except OSError as exc:
            if created is not None and exc.errno == errno.ENOSPC:
                try:
                    if not os.path.samestat(created, os.lstat(dest_path)):
                        raise RuntimeError("Partial destination changed, refusing removal") from exc
                    os.unlink(dest_path)
                except OSError as cleanup_error:
                    raise RuntimeError(f"Cannot clear partial payload {dest_path}") from cleanup_error
            raise
        st = os.stat(src_path)
        os.utime(dest_path, (st.st_atime, st.st_mtime))
        try:
            os.chmod(dest_path, 0o644)
        except OSError:
            pass

    def _verify_tape_contents(
        self,
        job_id: int,
        tape_barcode: str,
        mount_point: str,
        written_files: List[Dict],
        compression: str,
        encryption: str,
        encryption_password: Optional[str] = None,
    ) -> List[Dict]:
        """Sequentially verify all written files on a mounted tape before catalog write."""
        failures: List[Dict] = []
        total = len(written_files)
        for idx, entry in enumerate(written_files, 1):
            rel_path = entry.get('file_path_on_tape') or entry.get('path') or ''
            expected_hash = entry.get('checksum')
            dest_path = os.path.join(mount_point, rel_path.lstrip('/'))
            try:
                if not os.path.exists(dest_path):
                    raise FileNotFoundError(f"Written file missing on tape: {rel_path}")
                needs_decode = (encryption == 'software' and encryption_password) or (
                    compression and compression != 'none'
                )
                if needs_decode:
                    with tempfile.TemporaryDirectory() as verify_tmp:
                        staged_path = os.path.join(verify_tmp, 'payload')
                        shutil.copyfile(dest_path, staged_path)
                        verify_path = PayloadCodec.decode_file(
                            staged_path,
                            verify_tmp,
                            compression=compression or 'none',
                            encryption_password=encryption_password if encryption == 'software' else None,
                            validate_magic=True,
                        )
                        actual_hash = self.calculate_checksum(verify_path)
                else:
                    actual_hash = self.calculate_checksum(dest_path)
                if not expected_hash or actual_hash != expected_hash:
                    raise ValueError(f"Checksum mismatch for {rel_path}: expected {expected_hash}, got {actual_hash}")
            except Exception as exc:
                err_msg = f"Verification failed: {exc}"
                self.db.add_job_log(job_id, "error", f"{rel_path}: {err_msg}")
                failures.append({
                    'type': 'verify_failed',
                    'file': rel_path,
                    'path': entry.get('path') or rel_path,
                    'file_path_on_tape': rel_path,
                    'size': entry.get('size', 0),
                    'error': err_msg,
                })
            if idx % 500 == 0 or idx == total:
                self.db.add_job_log(job_id, "info", f"Verifying {tape_barcode}: {idx}/{total}")
            if idx % 25 == 0 or idx == total:
                self._set_job_phase(job_id, 'verifying', f"Verifying {tape_barcode}: {idx}/{total}", log=False)
        return failures

    def _backup_single_file(self, job_id: int, file_info: dict, smb_path: str,
                           credentials: dict, mount_point: str, 
                           verify: bool, compression: str, encryption: str = 'none',
                           encryption_password: Optional[str] = None, 
                           source_type: str = 'smb',
                           throttle=None) -> Tuple[bool, str, Optional[int]]:
        """Backup a single file with integrity checks"""
        file_path = file_info.get('path', '')
        file_size = file_info.get('size', 0)
        
        # Create staging area
        with tempfile.TemporaryDirectory() as staging_dir:
            staged_file = os.path.join(staging_dir, os.path.basename(file_path))
            
            # Download based on source type
            try:
                if source_type == 'smb':
                    success = self.smb_client.download_file(
                        share_path=smb_path,
                        username=credentials.get('username'),
                        password=credentials.get('password'),
                        remote_file=file_path,
                        local_file=staged_file,
                        domain=credentials.get('domain', '')
                    )
                    if not success:
                        raise Exception("SMB download failed")
                elif source_type == 'rsync' or source_type == 'ssh':
                    host = credentials.get('host')
                    user = credentials.get('username')
                    port = credentials.get('port', 22)
                    remote_full_path = os.path.join(smb_path, file_path)
                    with SSHSource.build_verified_known_hosts_file(self.db, host, port) as kh_path:
                        if source_type == 'rsync':
                            from backend.sources.rsync_source import RsyncSource
                            success = RsyncSource.fetch_file(host, user, remote_full_path, staged_file, port, known_hosts_path=kh_path)
                        else:
                            success = SSHSource.fetch_file(host, user, remote_full_path, staged_file, port, known_hosts_path=kh_path)
                    if not success:
                        raise Exception(f"{source_type.upper()} download failed")
                elif source_type in ('s3', 'b2'):
                    rclone_cfg = credentials.get('rclone_config') or {}
                    if rclone_cfg:
                        success = RcloneSource.fetch_file_with_config(source_type, rclone_cfg, file_path, staged_file)
                    else:
                        bucket = credentials.get('s3_bucket')
                        success = RcloneSource.download_single_file(bucket, file_path, staged_file)
                    if not success:
                        raise Exception("Rclone download failed")
                else:
                    # Local or NFS
                    full_local_path = os.path.join(smb_path, file_path)
                    try:
                        file_info['mode'] = stat_mod.S_IMODE(os.stat(full_local_path).st_mode) & 0o0777
                    except OSError:
                        pass
                    shutil.copy2(full_local_path, staged_file)
            except Exception as e:
                return False, f"Download failed: {e}", None
            
            # Calculate checksum of downloaded file
            try:
                checksum = self.calculate_checksum(staged_file)
            except Exception as e:
                return False, f"Checksum failed: {e}", None
            
            # Compress and/or software-encrypt if requested
            final_file = staged_file
            try:
                if self._is_streaming_codec_v3_enabled() and (
                    (encryption or 'none').lower() == 'software'
                    or (compression or 'none').lower() not in ('', 'none')
                ):
                    encoded_path = os.path.join(staging_dir, os.path.basename(staged_file) + '.fslto03')
                    PayloadCodec.stream_encode(
                        staged_file,
                        encoded_path,
                        compression=compression or 'none',
                        encryption=encryption or 'none',
                        encryption_password=encryption_password,
                        throttle=throttle,
                    )
                    final_file = encoded_path
                else:
                    final_file = PayloadCodec.encode_file(
                        staged_file,
                        staging_dir,
                        compression=compression or 'none',
                        encryption=encryption or 'none',
                        encryption_password=encryption_password,
                        throttle=throttle,
                    )
            except Exception as e:
                if (encryption or 'none').lower() == 'software':
                    return False, f"Encoding/encryption failed: {e}", None
                return False, f"Compression failed: {e}", None
            
            # Copy to tape (content + mtime only, never inherit read-only source mode bits)
            relative = Path(file_info.get('storage_path', file_path))
            root = Path(mount_point).resolve()
            if relative.is_absolute() or '..' in relative.parts or (root / relative).resolve() != root / relative:
                return False, "Unsafe tape destination", None
            dest_path = str(root / relative)
            try:
                # Compression, encryption and concurrent allocations can invalidate
                # the original estimate. Leave the catalog reserve untouched.
                space = os.statvfs(root)
                available = space.f_bavail * space.f_frsize
                if os.path.getsize(final_file) + MIN_FREE_SPACE_BUFFER > available:
                    raise _VolumeFull("insufficient free space including catalog reserve")
                file_info['stored_sha256'] = checksum if final_file == staged_file else self.calculate_checksum(final_file)
                self._write_to_tape(final_file, dest_path, throttle=throttle)
            except _VolumeFull:
                raise
            except OSError as e:
                if e.errno == errno.ENOSPC:
                    raise _VolumeFull("destination ENOSPC") from e
                return False, f"Tape write failed: {e}", None
            except Exception as e:
                return False, f"Tape write failed: {e}", None

            if verify:
                try:
                    expected_written_size = os.path.getsize(final_file)
                    actual_written_size = os.stat(dest_path).st_size
                    if actual_written_size != expected_written_size:
                        return False, f"Size mismatch after write ({actual_written_size} != {expected_written_size})", None
                except Exception as e:
                    return False, f"Post-write size check failed: {e}", None


            tape_position = self._get_tape_position(dest_path)
            return True, checksum, tape_position

    def _get_tape_position(self, file_path: str) -> Optional[int]:
        """Get LTFS startblock for ordered restore."""
        try:
            result = subprocess.run(
                ['getfattr', '-n', 'user.ltfs.startblock', '--only-values', file_path],
                capture_output=True,
                text=True,
                timeout=5
            )
            if result.returncode == 0 and result.stdout.strip():
                return int(result.stdout.strip())
        except Exception:
            pass
        return None
    
    def _compress_file(self, file_path: str, compression: str) -> str:
        """Compress a file using specified algorithm"""
        algo = (compression or 'none').lower()
        if algo in ('', 'none'):
            return file_path
        return PayloadCodec.compress_file(file_path, algo, output_path=file_path + '.compressed')
    
    def _decompress_file(self, file_path: str, compression: str, output_dir: Optional[str] = None) -> str:
        """Decompress a file into output_dir when provided (never alongside read-only/tape media)."""
        if output_dir:
            output_path = os.path.join(output_dir, os.path.basename(file_path) + '.decompressed')
        else:
            output_path = file_path + '.decompressed'
        return PayloadCodec.decompress_file(file_path, compression, output_path=output_path, validate_magic=True)
    
    # =========================================================================
    # Restore Operations
    # =========================================================================

    def _resolve_restore_destination(self, destination: Optional[str], relative_path: str) -> str:
        """Resolve a safe restore destination path."""
        if not relative_path:
            raise ValueError("Restore path is empty")

        rel_path = Path(relative_path)
        if rel_path.is_absolute():
            raise ValueError("Absolute paths are not allowed for restore")
        if '..' in rel_path.parts:
            raise ValueError("Path traversal is not allowed for restore")

        root = Path(destination) if destination else Path('/restore')
        if not root.is_absolute():
            raise ValueError("Restore destination must be an absolute path")
        root = root.resolve()
        dest_path = (root / rel_path).resolve()

        if root != dest_path and root not in dest_path.parents:
            raise ValueError("Restore path escapes destination root")

        return str(dest_path)
    
    def start_restore_job(self, restore_id: int, encryption_password: Optional[str] = None):
        """Start a restore job using an isolated restore:<id> tracking namespace."""
        job = self.db.get_restore_job(restore_id)
        if not job:
            logger.error(f"Restore job {restore_id} not found")
            return

        track_key = f"restore:{restore_id}"
        with self._lock:
            self.job_locks[track_key] = threading.Lock()
            self.pause_flags[track_key] = threading.Event()
            self.cancel_flags[track_key] = threading.Event()
            self.active_jobs[track_key] = {
                'progress': JobProgress(start_time=time.time()),
                'status': JobStatus.RUNNING
            }

        try:
            self.db.update_restore_status(restore_id, 'running')
            self._emit_job_update(restore_id, 'started')

            self._execute_restore(restore_id, job, encryption_password=encryption_password, track_key=track_key)

        except Exception as e:
            logger.exception(f"Restore job {restore_id} failed")
            self.db.update_restore_status(restore_id, 'failed')
            self._emit_job_update(restore_id, 'failed', str(e))

        finally:
            with self._lock:
                self.active_jobs.pop(track_key, None)
                self.job_locks.pop(track_key, None)
                self.pause_flags.pop(track_key, None)
                self.cancel_flags.pop(track_key, None)
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()

    def _execute_restore(self, restore_id: int, job: dict, encryption_password: Optional[str] = None, track_key: Optional[str] = None):
        """Execute restore operation"""
        key = track_key or f"restore:{restore_id}"
        files_to_restore = job.get('files', [])
        if isinstance(files_to_restore, str):
            files_to_restore = json.loads(files_to_restore or '[]')
        destination = job.get('destination')
        verify = job.get('verify', True)
        metadata = job.get('metadata') or {}
        allow_overwrite = bool(metadata.get('allow_overwrite', False))
        simulation_mode = bool(metadata.get('simulation_mode', False))

        progress = self.active_jobs[key]['progress']
        progress.total_files = len(files_to_restore)
        
        # Group files by tape for efficient restore
        files_by_tape = {}
        for file_info in files_to_restore:
            tape = file_info.get('tape_barcode', '')
            if tape not in files_by_tape:
                files_by_tape[tape] = []
            files_by_tape[tape].append(file_info)
        
        # Sort files within each tape by tape position if available (ordered restore)
        for tape_barcode in files_by_tape:
            has_positions = all(f.get('tape_position') is not None for f in files_by_tape[tape_barcode])
            if not has_positions:
                self.db.log_entry(
                    'warning',
                    'restore',
                    f"Missing tape position metadata for {tape_barcode}; using path order"
                )
                files_by_tape[tape_barcode].sort(
                    key=lambda f: f.get('file_path', '')
                )
            else:
                files_by_tape[tape_barcode].sort(
                    key=lambda f: (f.get('tape_position', 0), f.get('file_path', ''))
                )
        
        # Restore from each tape
        for tape_barcode, tape_files in files_by_tape.items():
            if self.cancel_flags[key].is_set():
                break

            session = TapeSession(
                self.tape_controller,
                tape_barcode,
                "restore",
                key,
                drive=0,
                library_manager=self.library_manager,
                detail=tape_barcode,
            )
            try:
                with session:
                    mount_point = session.mount_point

                    # Restore each file from this tape
                    for file_info in tape_files:
                        if self.cancel_flags[key].is_set():
                            break

                        while self.pause_flags[key].is_set():
                            time.sleep(1)

                        file_path = file_info.get('file_path', '')
                        tape_path = file_info.get('file_path_on_tape') or file_path
                        expected_checksum = file_info.get('checksum', '')
                        compression = file_info.get('compression', '')

                        progress.current_file = file_path
                        self._emit_job_update(restore_id, 'running', f'Restoring: {file_path}')

                        try:
                            success, msg = self._restore_single_file(
                                mount_point, tape_path, destination,
                                expected_checksum, compression, verify, allow_overwrite,
                                encryption_password=encryption_password,
                                simulation_mode=simulation_mode,
                            )

                            if success:
                                progress.processed_files += 1
                                progress.processed_bytes += file_info.get('file_size', 0)
                            else:
                                progress.errors.append({
                                    'type': 'restore_failed',
                                    'file': file_path,
                                    'error': msg
                                })

                        except Exception as e:
                            progress.errors.append({
                                'type': 'exception',
                                'file': file_path,
                                'error': str(e)
                            })
            except Exception as e:
                err_type = 'drive_busy' if not session.reserved else 'tape_load'
                progress.errors.append({
                    'type': err_type,
                    'tape': tape_barcode,
                    'error': str(e)
                })
            finally:
                if session.unmount_error is not None:
                    logger.error(f"Failed to unmount tape {tape_barcode}: {session.unmount_error}")
                    progress.errors.append({'type': 'unmount', 'tape': tape_barcode, 'error': str(session.unmount_error)})
                if session.unload_error is not None:
                    logger.error(f"Failed to unload tape {tape_barcode}: {session.unload_error}")
                    progress.errors.append({'type': 'unload', 'tape': tape_barcode, 'error': str(session.unload_error)})
        
        # Final status - use restore-specific status update
        if self.cancel_flags[key].is_set():
            self.db.update_restore_status(restore_id, 'cancelled')
            self._emit_job_update(restore_id, 'cancelled', 'Restore cancelled')
        elif progress.errors:
            err_msg = f"Restore failed for {len(progress.errors)} file(s)"
            self.db.update_restore_status(
                restore_id,
                'failed',
                error=err_msg
            )
            self.db.log_entry('warning', 'restore', 
                f"Restore {restore_id} failed with {len(progress.errors)} errors")
            self._emit_job_update(restore_id, 'failed', err_msg)
        else:
            self.db.update_restore_status(restore_id, 'completed')
            self.db.log_entry('success', 'restore', 
                f"Restore {restore_id} completed: {progress.processed_files} files")
            self._emit_job_update(restore_id, 'completed')
    
    def _restore_single_file(self, mount_point: str, tape_path: str, 
                            destination: str, expected_checksum: str,
                            compression: str, verify: bool,
                            allow_overwrite: bool,
                            encryption_password: Optional[str] = None,
                            simulation_mode: bool = False) -> Tuple[bool, str]:
        """Restore a single file with path confinement and integrity verification."""
        mount_real = os.path.realpath(mount_point)
        clean_tape_path = (tape_path or "").lstrip('/')
        source_path = os.path.join(mount_point, clean_tape_path)
        source_real = os.path.realpath(source_path)
        if source_real != mount_real and not source_real.startswith(mount_real + os.sep):
            return False, "Invalid tape path (escapes mount point)"
        if os.path.islink(source_path):
            return False, "Refusing to restore symlink from tape"
        
        if not os.path.exists(source_path):
            return False, "File not found on tape"
        
        # Determine destination
        try:
            dest_path = self._resolve_restore_destination(destination, logical_path(tape_path))
        except ValueError as e:
            return False, str(e)
        
        dest_dir = os.path.dirname(dest_path)
        if not simulation_mode:
            os.makedirs(dest_dir, exist_ok=True)
            if os.path.exists(dest_path) and not allow_overwrite:
                return False, "Destination already exists (overwrite disabled)"
        
        # Copy from tape
        with tempfile.TemporaryDirectory() as staging_dir:
            staged_file = os.path.join(staging_dir, os.path.basename(tape_path))
            
            try:
                shutil.copy2(source_path, staged_file)
            except Exception as e:
                return False, f"Read from tape failed: {e}"
            
            # Decrypt and/or decompress if needed
            try:
                if PayloadCodec.is_encrypted_file(staged_file) and not encryption_password:
                    return False, "File is encrypted but no passphrase provided"
                final_file = PayloadCodec.decode_file(
                    staged_file,
                    staging_dir,
                    compression=compression or 'none',
                    encryption_password=encryption_password,
                    validate_magic=True,
                )
            except Exception as e:
                return False, f"Decode failed: {e}"
            
            # Verify checksum
            if verify and expected_checksum:
                try:
                    actual_checksum = self.calculate_checksum(final_file)
                    if actual_checksum != expected_checksum:
                        return False, "Checksum verification failed"
                except Exception as e:
                    return False, f"Verification failed: {e}"
            
            # Copy to final destination (atomic write) unless simulating
            if simulation_mode:
                return True, "OK"

            temp_path = None
            try:
                temp_handle, temp_path = tempfile.mkstemp(
                    prefix=".restore_tmp_", dir=dest_dir
                )
                os.close(temp_handle)
                shutil.copy2(final_file, temp_path)
                if not allow_overwrite and os.path.exists(dest_path):
                    os.remove(temp_path)
                    return False, "Destination already exists (overwrite disabled)"
                os.replace(temp_path, dest_path)
            except Exception as e:
                if temp_path and os.path.exists(temp_path):
                    os.remove(temp_path)
                return False, f"Write to destination failed: {e}"
        
        return True, "OK"
    
    # =========================================================================
    # Job Control
    # =========================================================================
    
    def cancel_job(self, job_id: int):
        """Cancel a running job"""
        if job_id in self.cancel_flags:
            self.cancel_flags[job_id].set()
            self.db.add_job_log(job_id, 'info', 'Cancellation requested')
            self.db.log_entry('info', 'job', f"Job {job_id} cancellation requested")
    
    def request_pause(self, job_id: int):
        """Pause a running job"""
        if job_id in self.pause_flags:
            self.pause_flags[job_id].set()
            self.db.log_entry('info', 'job', f"Job {job_id} paused")
    
    def resume_job(self, job_id: int):
        """Resume a paused job"""
        if job_id in self.pause_flags:
            self.pause_flags[job_id].clear()
            self.db.log_entry('info', 'job', f"Job {job_id} resumed")
    
    def resume_from_checkpoint(self, job_id: int, checkpoint: dict):
        """Resume a job from a checkpoint"""
        job = self.db.get_job(job_id)
        if not job:
            logger.error(f"Job {job_id} not found for resume")
            return

        drive = job.get('drive', 0) if job else 0

        with self._lock:
            self.job_locks[job_id] = threading.Lock()
            self.pause_flags[job_id] = threading.Event()
            self.cancel_flags[job_id] = threading.Event()
            self.active_jobs[job_id] = {
                'progress': JobProgress(start_time=time.time()),
                'status': JobStatus.RUNNING
            }

        drive_lock = self.drive_locks[drive]
        drive_lock_acquired = False
        try:
            if drive_lock.acquire(blocking=False):
                drive_lock_acquired = True
            else:
                self.db.update_job_status(job_id, 'waiting_for_drive')
                self._emit_job_update(
                    job_id,
                    'waiting_for_drive',
                    f'Resume waiting for drive {drive}'
                )
                while not drive_lock.acquire(timeout=5):
                    if self.cancel_flags[job_id].is_set():
                        self.db.update_job_status(job_id, 'cancelled')
                        self._emit_job_update(job_id, 'cancelled')
                        return
                drive_lock_acquired = True

            self.db.update_job_status(job_id, 'running')
            self._emit_job_update(job_id, 'resuming', 'Resuming from checkpoint')

            self._execute_backup(job_id, job, resume_state=checkpoint, encryption_password=checkpoint.get('encryption_password'))

        except Exception as e:
            logger.exception(f"Resume for job {job_id} failed with exception")
            self.db.update_job_status(job_id, 'failed')
            self.db.log_entry('error', 'backup', f"Resume failed for job {job_id}: {e}")
            self._emit_job_update(job_id, 'failed', str(e))

        finally:
            with self._lock:
                self.active_jobs.pop(job_id, None)
                self.job_locks.pop(job_id, None)
                self.pause_flags.pop(job_id, None)
                self.cancel_flags.pop(job_id, None)
            if drive_lock_acquired:
                drive_lock.release()
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()
    
    def get_job_progress(self, job_id: int) -> Optional[dict]:
        """Get current progress of a job"""
        if job_id not in self.active_jobs:
            return None
        
        progress = self.active_jobs[job_id]['progress']
        return {
            'total_files': progress.total_files,
            'processed_files': progress.processed_files,
            'total_bytes': progress.total_bytes,
            'processed_bytes': progress.processed_bytes,
            'current_file': progress.current_file,
            'percent': (progress.processed_bytes / progress.total_bytes * 100) 
                       if progress.total_bytes > 0 else 0,
            'errors': len(progress.errors),
            'eta_seconds': progress.eta_seconds,
            'feeder_rate_bps': progress.feeder_rate_bps,
            'ingest_rate_bps': progress.ingest_rate_bps,
            'buffer_health': progress.buffer_health
        }
    
    # =========================================================================
    # Internal Helpers
    # =========================================================================
    
    def _set_job_phase(self, job_id: int, phase: str, message: str, log: bool = True) -> None:
        """Persist human-readable job phase/status_message, log milestones, and notify live UI."""
        try:
            if hasattr(self.db, 'update_job_info'):
                self.db.update_job_info(job_id, progress_state=phase, status_message=message)
        except Exception as exc:
            logger.debug(f"Failed to persist job phase for job {job_id}: {exc}")
        if log:
            try:
                self.db.add_job_log(job_id, "info", message)
            except Exception as exc:
                logger.debug(f"Failed to log job phase for job {job_id}: {exc}")
        self._emit_job_update(job_id, 'running', message)
        try:
            from backend.utils.socketio_auth import emit_authorized_socketio_event
            emit_authorized_socketio_event(self.socketio, 'job_progress', {
                'job_id': job_id,
                'phase': phase,
                'status_message': message,
                'message': message,
                'progress': self.get_job_progress(job_id),
                'timestamp': datetime.now(timezone.utc).isoformat(),
            })
        except Exception:
            pass

    def _emit_job_update(self, job_id: int, status: str, message: str = ''):
        """Emit job status update via websocket"""
        try:
            from backend.utils.socketio_auth import emit_authorized_socketio_event
            emit_authorized_socketio_event(self.socketio, 'job_update', {
                'job_id': job_id,
                'status': status,
                'message': message,
                'progress': self.get_job_progress(job_id),
                'timestamp': datetime.now(timezone.utc).isoformat()
            })
        except Exception as e:
            logger.warning(f"Failed to emit job update: {e}")
    
    def _update_progress(self, job_id: int, force: bool = False):
        """Update progress calculations and emit update"""
        if job_id not in self.active_jobs:
            return
        
        progress = self.active_jobs[job_id]['progress']
        now = time.time()
        
        # Only update at interval unless forced
        if not force and now - progress.last_update < PROGRESS_UPDATE_INTERVAL:
            return
        
        time_delta = now - progress.last_update
        progress.last_update = now
        
        if time_delta > 0:
            bytes_delta = progress.processed_bytes - progress.previous_processed_bytes
            files_delta = progress.processed_files - progress.previous_processed_files
            
            # Calculate instantaneous speed
            current_bytes_per_sec = bytes_delta / time_delta
            current_files_per_sec = files_delta / time_delta
            
            # Smooth with moving average (alpha=0.3)
            if progress.bytes_per_second == 0:
                progress.bytes_per_second = current_bytes_per_sec
            else:
                progress.bytes_per_second = (progress.bytes_per_second * 0.7) + (current_bytes_per_sec * 0.3)
                
            if progress.files_per_second == 0:
                progress.files_per_second = current_files_per_sec
            else:
                progress.files_per_second = (progress.files_per_second * 0.7) + (current_files_per_sec * 0.3)
                
            # Update previous values for next delta
            progress.previous_processed_bytes = progress.processed_bytes
            progress.previous_processed_files = progress.processed_files
            
            # Update ETA based on smoothed speed
            if progress.bytes_per_second > 0:
                remaining_bytes = max(0, progress.total_bytes - progress.processed_bytes)
                progress.eta_seconds = int(remaining_bytes / progress.bytes_per_second)
            else:
                progress.eta_seconds = 0
        
        self.db.update_job_progress(
            job_id,
            files_written=progress.processed_files,
            bytes_written=progress.processed_bytes,
            feeder_rate_bps=progress.bytes_per_second
        )
        self._emit_job_update(job_id, 'progress')
    
    def _save_checkpoint(self, job_id: int, file_idx: int, tape_barcode: str, file_path: str,
                         run_id: str, volumes: List[Dict]):
        """Save a checkpoint for job recovery"""
        checkpoint = {
            'job_id': job_id,
            'timestamp': datetime.now(timezone.utc).isoformat(),
            'last_file_index': file_idx,
            'last_file_path': file_path,
            'files_completed': 0,
            'bytes_written': 0,
            'current_tape': tape_barcode,
            'tape_position': 0,
            'state': json.dumps({})
        }

        if job_id in self.active_jobs:
            progress = self.active_jobs[job_id]['progress']
            checkpoint['files_completed'] = progress.processed_files
            checkpoint['bytes_written'] = progress.processed_bytes
            checkpoint['state'] = json.dumps({
                'current_file': progress.current_file,
                'errors': progress.errors,
                'run_id': run_id,
                'released_volumes': volumes,
            })

        self.db.save_job_checkpoint(job_id, checkpoint)
