#!/usr/bin/env python3
"""
Advanced Restore Features for FossilSafe
Implements:
- Multi-tape restore with prompting
- Ordered restore to minimize seek time
- Tape change workflow
"""

from typing import List, Dict, Optional, Tuple
from dataclasses import dataclass
import json
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from backend.catalog_security import logical_path
from backend.drive_reservations import drive_reservations
from backend.utils.encryption import EncryptionManager, HEADER_v1, HEADER_v2, is_encrypted_header

logger = logging.getLogger(__name__)


def _safe_restore_mode(recorded_mode: Optional[int]) -> int:
    """Return a sanitized POSIX file mode, refusing world/group write and special bits."""
    if recorded_mode is None or isinstance(recorded_mode, bool):
        return 0o644
    try:
        mode = int(recorded_mode)
    except (TypeError, ValueError):
        return 0o644
    if mode < 0:
        return 0o644
    # Strip setuid/setgid/sticky and group/other write; always keep owner read.
    return (mode & 0o0755) | 0o0400


@dataclass
class RestorePlan:
    """Plan for executing a restore operation"""
    files: List[Dict]
    tapes_needed: List[str]
    tape_order: List[str]
    files_per_tape: Dict[str, List[Dict]]
    estimated_time_seconds: int
    warnings: List[str]


class AdvancedRestoreEngine:
    """
    Advanced restore engine with multi-tape support and prompting
    """
    
    def __init__(self, db, tape_controller, socketio, duplication_engine=None, library_manager=None):
        self.db = db
        self.tape_controller = tape_controller
        self.socketio = socketio
        self.duplication_engine = duplication_engine
        self.library_manager = library_manager
        self.active_prompts = {}  # restore_id -> required_tape
    
    def plan_restore(self, file_ids: List[int]) -> RestorePlan:
        """
        Analyze restore request and create optimal execution plan.
        
        Returns:
            RestorePlan with ordered files and tape sequence
        """
        # Get file details from catalog
        files = []
        for file_id in file_ids:
            if self.duplication_engine:
                file_record = self.duplication_engine.restore_from_any_copy(file_id)
            else:
                file_record = self.db.get_archived_file_by_id(file_id)
            if file_record:
                files.append(file_record)
        
        if not files:
            return RestorePlan(
                files=[],
                tapes_needed=[],
                tape_order=[],
                files_per_tape={},
                estimated_time_seconds=0,
                warnings=['No files found to restore']
            )
        
        # Group files by tape
        tapes_needed = {}
        missing_positions = set()
        for f in files:
            tape = f.get('tape_barcode')
            if not tape:
                continue
            if tape not in tapes_needed:
                tapes_needed[tape] = []
            tapes_needed[tape].append(f)
            if f.get('tape_position') is None:
                missing_positions.add(tape)
        
        # Sort files within each tape by position (if available)
        for tape in tapes_needed:
            if missing_positions and tape in missing_positions:
                tapes_needed[tape].sort(
                    key=lambda f: f.get('file_path', '')
                )
            else:
                tapes_needed[tape].sort(
                    key=lambda f: (f.get('tape_position', 0), f.get('file_path', ''))
                )
        
        # Determine optimal tape order
        # Start with deterministic order, then prefer the currently loaded tape
        tape_order = sorted(tapes_needed.keys())
        current_tape = None
        if self.tape_controller:
            try:
                current_tape = self.tape_controller.get_current_tape()
            except Exception as exc:
                logger.debug(f"Unable to read current tape for ordering: {exc}")

        if current_tape:
            current_barcode = current_tape.get('barcode')
            if current_barcode in tape_order:
                tape_order.remove(current_barcode)
                tape_order.insert(0, current_barcode)
        
        # Calculate estimated time
        # Rough estimate: 2 min per tape change + 1MB/sec transfer rate
        total_size = sum(f.get('file_size', 0) for f in files)
        tape_changes = max(0, len(tape_order) - 1)
        estimated_time = (tape_changes * 120) + (total_size / (1024 * 1024))
        
        warnings = []
        if len(tape_order) > 5:
            warnings.append(f'Restore requires {len(tape_order)} tape changes')
        if missing_positions:
            warnings.append(
                'Missing tape position metadata; restore order will fallback to path sorting'
            )
        
        return RestorePlan(
            files=files,
            tapes_needed=list(tapes_needed.keys()),
            tape_order=tape_order,
            files_per_tape={t: tapes_needed[t] for t in tape_order},
            estimated_time_seconds=int(estimated_time),
            warnings=warnings
        )
    
    def execute_restore_with_prompts(self, restore_job_id: int, encryption_password: Optional[str] = None, simulation_mode: bool = False) -> bool:
        """
        Execute restore with user prompts for tape changes.
        
        Returns:
            True if restore completed successfully
        """
        # Get restore job details
        job = self.db.get_restore_job(restore_job_id)
        if not job:
            logger.error(f"Restore job {restore_job_id} not found")
            return False
        
        # Parse file IDs
        file_ids = job.get('file_ids', [])
        if isinstance(file_ids, str):
            try:
                file_ids = json.loads(file_ids)
            except (ValueError, TypeError, json.JSONDecodeError):
                file_ids = []
        if not file_ids:
            files = job.get('files', [])
            if isinstance(files, str):
                try:
                    files = json.loads(files)
                except (ValueError, TypeError, json.JSONDecodeError):
                    files = []
            file_ids = [f.get('id') for f in files if f.get('id') is not None]
        
        # Create restore plan
        plan = self.plan_restore(file_ids)
        
        if not plan.files:
            self.db.update_restore_job_status(
                restore_job_id,
                'failed',
                error='No files to restore'
            )
            return False
        
        existing_meta = job.get('metadata') or {}
        if isinstance(existing_meta, str):
            try:
                existing_meta = json.loads(existing_meta)
            except (ValueError, TypeError, json.JSONDecodeError):
                existing_meta = {}
        if not isinstance(existing_meta, dict):
            existing_meta = {}

        # Update job with plan while preserving caller metadata
        merged_meta = dict(existing_meta)
        merged_meta['plan'] = {
            'tapes_needed': plan.tapes_needed,
            'tape_order': plan.tape_order,
            'estimated_time': plan.estimated_time_seconds,
            'total_files': len(plan.files),
            'simulation_mode': simulation_mode
        }
        self.db.update_restore_job(
            restore_job_id,
            metadata=merged_meta,
        )
        
        self.db.update_restore_job_status(restore_job_id, 'running')

        drive_reserved = False
        try:
            acquired, busy_reason = drive_reservations.acquire(
                0,
                "restore",
                restore_job_id,
                detail=f"tapes={','.join(plan.tape_order)}",
            )
            if not acquired:
                raise RuntimeError(busy_reason or "Drive 0 is busy")
            drive_reserved = True

            total_restored = 0
            total_failed = 0

            # Process each tape in order
            for tape_barcode in plan.tape_order:
                # Check if tape is loaded
                if not self._ensure_tape_loaded(restore_job_id, tape_barcode):
                    wait_meta = dict(merged_meta)
                    wait_meta['required_tape'] = tape_barcode
                    # Set waiting_for_tape status
                    self.db.update_restore_job_status(
                        restore_job_id,
                        'waiting_for_tape',
                        metadata=wait_meta,
                    )
                    
                    # Emit socket event for UI prompt
                    self._emit_tape_needed(restore_job_id, tape_barcode, job)
                    
                    # Wait for tape to be ready
                    if not self._wait_for_tape_ready(restore_job_id, tape_barcode):
                        raise Exception(f"Tape {tape_barcode} was not loaded")
                
                # Resume running status
                self.db.update_restore_job_status(restore_job_id, 'running')
                
                # Restore files from this tape
                files_on_tape = plan.files_per_tape[tape_barcode]
                restored_cnt, failed_cnt = self._restore_files_from_tape(
                    restore_job_id,
                    tape_barcode,
                    files_on_tape,
                    job.get('destination') or '/restore',
                    existing_meta.get('allow_overwrite', False),
                    encryption_password=encryption_password,
                    simulation_mode=simulation_mode,
                    restored_offset=total_restored,
                )
                total_restored += restored_cnt
                total_failed += failed_cnt
            
                latest_job = self.db.get_restore_job(restore_job_id)
                if latest_job and latest_job.get('status') == 'cancelled':
                    self.db.update_restore_job_status(restore_job_id, 'cancelled')
                    return False

            if total_failed > 0:
                self.db.update_restore_job_status(
                    restore_job_id,
                    'failed',
                    error=f"{total_failed} of {total_restored + total_failed} file(s) failed to restore",
                )
                return False

            # Mark complete
            self.db.update_restore_job_status(restore_job_id, 'completed')
            return True
            
        except Exception as e:
            logger.error(f"Restore failed: {e}")
            self.db.update_restore_job_status(
                restore_job_id,
                'failed',
                error=str(e)
            )
            return False
        finally:
            if drive_reserved:
                drive_reservations.release(0, restore_job_id)
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()
    
    def _ensure_tape_loaded(self, restore_job_id: int, tape_barcode: str) -> bool:
        """
        Check if required tape is loaded in drive.
        
        Returns:
            True if tape is loaded, False if needs user action
        """
        try:
            # Resolve controller
            controller = self.tape_controller
            if self.library_manager:
                found = self.library_manager.find_controller_for_tape(tape_barcode)
                if found: controller = found

            # Check current tape in drive
            current_tape = controller.get_current_tape()
            if current_tape and current_tape.get('barcode') == tape_barcode:
                return True
            
            # If library has changer, try to load automatically
            if not controller.drive_only_mode:
                try:
                    controller.load_tape(tape_barcode)
                    return True
                except Exception:
                    pass
            
            # Needs user action
            return False
            
        except Exception as e:
            logger.warning(f"Error checking tape: {e}")
            return False
    
    def _emit_tape_needed(self, restore_job_id: int, tape_barcode: str, job: dict):
        """Emit WebSocket event that tape change is needed"""
        if self.socketio:
            from backend.utils.socketio_auth import emit_authorized_socketio_event
            emit_authorized_socketio_event(self.socketio, 'restore_tape_needed', {
                'job_id': restore_job_id,
                'tape_barcode': tape_barcode,
                'job_name': job.get('name', 'Restore'),
                'reason': f'Need tape {tape_barcode} to continue restore'
            })
        
        logger.info(f"Restore {restore_job_id} waiting for tape {tape_barcode}")
    
    def _wait_for_tape_ready(self, restore_job_id: int, 
                            tape_barcode: str, 
                            timeout: int = 3600) -> bool:
        """
        Wait for tape to be ready (either auto-loaded or user-confirmed).
        
        Args:
            timeout: Max seconds to wait (default 1 hour)
            
        Returns:
            True if tape is ready, False if timeout
        """
        import time
        
        start_time = time.time()
        self.active_prompts[restore_job_id] = tape_barcode
        last_warn = None
        controller = self.tape_controller
        if self.library_manager:
            found = self.library_manager.find_controller_for_tape(tape_barcode)
            if found:
                controller = found
        
        while (time.time() - start_time) < timeout:
            # Check if tape is loaded (and trigger active load verification on polling)
            try:
                current_tape = controller.get_current_tape()
                if current_tape and current_tape.get('barcode') == tape_barcode:
                    if restore_job_id in self.active_prompts:
                        del self.active_prompts[restore_job_id]
                    return True
                if hasattr(controller, 'load_tape'):
                    if getattr(controller, 'drive_only_mode', False) and hasattr(controller, 'ensure_medium_loaded'):
                        try:
                            controller.ensure_medium_loaded(0)
                        except Exception:
                            pass
                    if controller.load_tape(tape_barcode):
                        if restore_job_id in self.active_prompts:
                            del self.active_prompts[restore_job_id]
                        return True
            except Exception as wait_err:
                err_msg = str(wait_err)
                if err_msg != last_warn:
                    logger.warning(f"Still waiting for tape {tape_barcode}: {err_msg}")
                    last_warn = err_msg
            
            # Check if job was cancelled
            job = self.db.get_restore_job(restore_job_id)
            if job and job.get('status') == 'cancelled':
                if restore_job_id in self.active_prompts:
                    del self.active_prompts[restore_job_id]
                return False
            
            # Wait a bit before checking again
            time.sleep(2)
        
        # Timeout
        if restore_job_id in self.active_prompts:
            del self.active_prompts[restore_job_id]
        return False
    
    def confirm_tape_ready(self, restore_job_id: int, tape_barcode: str) -> bool:
        """
        Called by API when user confirms tape is loaded.
        This is mainly for drive-only mode.
        """
        # Verify job is waiting for this tape
        required_tape = self.active_prompts.get(restore_job_id)
        if required_tape != tape_barcode:
            logger.warning(
                f"Tape mismatch: expected {required_tape}, got {tape_barcode}"
            )
            return False
        
        # The wait loop will detect tape is ready
        logger.info(f"Tape {tape_barcode} confirmed ready for restore {restore_job_id}")
        return True
    
    def _restore_files_from_tape(self, restore_job_id: int,
                                 tape_barcode: str,
                                 files: List[Dict],
                                 destination: str,
                                 allow_overwrite: bool = False,
                                 encryption_password: Optional[str] = None,
                                 simulation_mode: bool = False,
                                 restored_offset: int = 0) -> Tuple[int, int]:
        """Restore files from a single tape and return (restored_count, failed_count)."""
        # Mount tape (LTFS)
        try:
            controller = self.tape_controller
            if self.library_manager:
                found = self.library_manager.find_controller_for_tape(tape_barcode)
                if found: controller = found

            mount_point = controller.mount_ltfs(tape_barcode)
        except Exception as e:
            raise Exception(f"Failed to mount tape {tape_barcode}: {e}")
        
        restored_count = 0
        failed_count = 0
        try:
            if not simulation_mode:
                os.makedirs(destination, exist_ok=True)
            
            # Verify on-tape catalog signatures and index per-job compression metadata
            catalog_entries = self._load_tape_catalogs(mount_point)
            catalog_compression_by_job: Dict[int, str] = {}
            for cat_name, catalog_data in catalog_entries:
                try:
                    from backend.catalog_security import verify_catalog
                    is_valid, msg = verify_catalog(catalog_data)
                    if not is_valid:
                        continue
                except Exception as e:
                    logger.warning(f"Catalog verification failed ({cat_name}): {e}")
                    continue
                cat_comp = str(catalog_data.get('compression') or '').lower()
                if cat_comp in ('zstd', 'gzip', 'lz4') and catalog_data.get('job_id') is not None:
                    try:
                        catalog_compression_by_job[int(catalog_data['job_id'])] = cat_comp
                    except (TypeError, ValueError):
                        pass

            latest_job = self.db.get_restore_job(restore_job_id) or {}
            job_meta = latest_job.get('metadata') or {}
            if isinstance(job_meta, str):
                try:
                    job_meta = json.loads(job_meta)
                except Exception:
                    job_meta = {}
            job_compression_cache: Dict[int, str] = {}

            for file_record in files:
                latest_job = self.db.get_restore_job(restore_job_id)
                if latest_job and latest_job.get('status') == 'cancelled':
                    logger.info(f"Restore {restore_job_id} cancelled")
                    return restored_count, failed_count

                file_path_on_tape = file_record.get('file_path_on_tape')
                if not file_path_on_tape:
                    failed_count += 1
                    continue
                
                # Full path on mounted tape
                mount_real = os.path.realpath(mount_point)
                source_path = os.path.join(mount_point, file_path_on_tape.lstrip('/'))

                # Destination path (safe)
                dest_path = self._get_safe_destination(destination, logical_path(file_path_on_tape))

                # Copy file
                try:
                    if os.path.islink(source_path):
                        raise ValueError(f"Refusing to restore symlink from tape: {file_path_on_tape}")
                    source_real = os.path.realpath(source_path)
                    if source_real != mount_real and not source_real.startswith(mount_real + os.sep):
                        raise ValueError(f"Path traversal or symlink escape on tape: {file_path_on_tape}")
                    dest_dir = os.path.dirname(dest_path)
                    if not simulation_mode:
                        os.makedirs(dest_dir, mode=0o755, exist_ok=True)
                        if os.path.exists(dest_path) and not allow_overwrite:
                            raise FileExistsError("Destination already exists (overwrite disabled)")
                    stage_parent = dest_dir if not simulation_mode else None
                    with tempfile.TemporaryDirectory(prefix=".restore_stage_", dir=stage_parent) as stage_dir:
                        temp_path = os.path.join(stage_dir, "payload")
                        # Copy payload bytes only so LTFS 0777 mode bits are never inherited.
                        shutil.copyfile(source_path, temp_path)

                        # Check for encryption header
                        is_encrypted = False
                        try:
                            with open(temp_path, 'rb') as f:
                                header = f.read(max(len(HEADER_v1), len(HEADER_v2)))
                                if is_encrypted_header(header):
                                    is_encrypted = True
                        except Exception:
                            pass

                        # Decrypt if needed
                        if is_encrypted:
                            if not encryption_password:
                                decryption_password = job_meta.get('encryption_password') or job_meta.get('password')
                            else:
                                decryption_password = encryption_password

                            if not decryption_password:
                                raise Exception(f"File {file_path_on_tape} is encrypted but no password provided")
                            
                            try:
                                decrypted_path = temp_path + '.dec'
                                salt = EncryptionManager.read_salt(temp_path)
                                key, _ = EncryptionManager.derive_key(decryption_password, salt)
                                manager = EncryptionManager(key)
                                manager.decrypt_file(temp_path, decrypted_path)
                                
                                # Replace encrypted temp with decrypted
                                os.remove(temp_path)
                                temp_path = decrypted_path
                            except Exception as e:
                                raise Exception(f"Decryption failed for {file_path_on_tape}: {e}")

                        # Decompress if backup job or rebuilt on-tape catalog used software compression
                        compression = (file_record.get('compression') or '').lower()
                        if (not compression or compression == 'none') and not file_record.get('catalog_run') and file_record.get('job_id') is not None:
                            jid = int(file_record['job_id'])
                            if jid not in job_compression_cache:
                                src_job = self.db.get_job(jid) or {}
                                job_comp = (src_job.get('compression') or '').lower()
                                if not job_comp or job_comp == 'none':
                                    job_comp = catalog_compression_by_job.get(jid, 'none')
                                job_compression_cache[jid] = job_comp
                            compression = job_compression_cache[jid]

                        if compression in ('zstd', 'gzip', 'lz4'):
                            magic_map = {
                                'zstd': b'\x28\xb5\x2f\xfd',
                                'gzip': b'\x1f\x8b',
                                'lz4': b'\x04\x22\x4d\x18',
                            }
                            with open(temp_path, 'rb') as f:
                                magic = f.read(4)
                            if not magic.startswith(magic_map[compression]):
                                raise ValueError(f"Compression header mismatch for {file_path_on_tape} (expected {compression})")
                            decompressed_path = temp_path + '.decomp'
                            if compression == 'zstd':
                                subprocess.run(['zstd', '-d', '-f', '-q', temp_path, '-o', decompressed_path], check=True)
                            elif compression == 'gzip':
                                with open(decompressed_path, 'wb') as out_f:
                                    subprocess.run(['gzip', '-d', '-c', temp_path], stdout=out_f, check=True)
                            elif compression == 'lz4':
                                subprocess.run(['lz4', '-d', '-f', '-q', temp_path, decompressed_path], check=True)
                            os.remove(temp_path)
                            temp_path = decompressed_path

                        # Always verify SHA-256 against catalog checksum when present
                        expected_hash = file_record.get('checksum')
                        if expected_hash:
                            import hashlib
                            hasher = hashlib.sha256()
                            with open(temp_path, 'rb') as f:
                                for chunk in iter(lambda: f.read(1024 * 1024), b""):
                                    hasher.update(chunk)
                            actual_hash = hasher.hexdigest()
                            if actual_hash != expected_hash:
                                logger.error(f"Checksum mismatch for {file_path_on_tape}: expected {expected_hash}, got {actual_hash}")
                                raise Exception(f"Integrity verification failed for {file_path_on_tape}")

                        if not simulation_mode:
                            recorded_mode = file_record.get('file_mode')
                            if recorded_mode is None:
                                recorded_mode = file_record.get('mode')
                            os.chmod(temp_path, _safe_restore_mode(recorded_mode))
                            try:
                                src_st = os.stat(source_path)
                                os.utime(temp_path, (src_st.st_atime, src_st.st_mtime))
                            except OSError:
                                pass
                            if not allow_overwrite and os.path.exists(dest_path):
                                raise FileExistsError("Destination already exists (overwrite disabled)")
                            os.replace(temp_path, dest_path)
                        else:
                            logger.info(f"Simulation Verified: {file_path_on_tape}")
                    restored_count += 1
                    
                    # Update cumulative progress across tapes
                    self.db.update_restore_job(
                        restore_job_id,
                        files_restored=restored_offset + restored_count
                    )
                    
                except Exception as e:
                    failed_count += 1
                    logger.error(f"Failed to restore {file_path_on_tape}: {e}")
            
            logger.info(
                f"Restored {restored_count}/{len(files)} files from {tape_barcode}"
            )
            return restored_count, failed_count
            
        finally:
            if controller.unmount_ltfs() is False:
                raise RuntimeError("Restore unmount failed")
            eject = controller.should_eject_after_job() if hasattr(controller, 'should_eject_after_job') else None
            unload_res = controller.unload_tape(eject=False) if eject is False else controller.unload_tape()
            if unload_res is False:
                raise RuntimeError("Restore unload failed")
    
    def _get_safe_destination(self, base_dest: str, file_path: str) -> str:
        """
        Generate safe destination path (prevent path traversal).
        """
        rel_path = Path(file_path)
        if rel_path.is_absolute():
            raise ValueError("Absolute paths are not allowed for restore")
        if '..' in rel_path.parts:
            raise ValueError("Path traversal is not allowed for restore")

        root = Path(base_dest)
        if not root.is_absolute():
            raise ValueError("Restore destination must be an absolute path")
        root = root.resolve()
        dest_path = (root / rel_path).resolve()

        if root != dest_path and root not in dest_path.parents:
            raise ValueError(f"Path traversal attempt: {file_path}")

        return str(dest_path)

    def _load_tape_catalogs(self, mount_point: str) -> List[tuple]:
        """Load all per-job catalogs in FOSSILSAFE_CATALOGS/ or fall back to FOSSILSAFE_CATALOG.json."""
        loaded: List[tuple] = []
        catalogs_dir = Path(mount_point) / 'FOSSILSAFE_CATALOGS'
        if catalogs_dir.is_dir():
            for cat_file in sorted(catalogs_dir.glob('*.json')):
                if cat_file.is_symlink():
                    continue
                try:
                    with open(cat_file, 'r') as f:
                        loaded.append((cat_file.name, json.load(f)))
                except Exception as e:
                    logger.warning(f"Failed to read catalog {cat_file}: {e}")

        legacy_path = Path(mount_point) / 'FOSSILSAFE_CATALOG.json'
        if not loaded and legacy_path.exists() and not legacy_path.is_symlink():
            with open(legacy_path, 'r') as f:
                loaded.append((legacy_path.name, json.load(f)))
        return loaded

    def verify_tape_integrity(self, tape_barcode: str, encryption_password: Optional[str] = None) -> Dict:
        """
        Verify tape integrity using the on-tape catalogs.
        This does not require the tape to be in the local database.
        """
        results = {
            'barcode': tape_barcode,
            'status': 'starting',
            'catalog_verified': False,
            'files_verified': 0,
            'files_failed': 0,
            'errors': []
        }
        
        import threading
        import time
        owner_id = threading.get_ident()
        reserved = False
        try:
            import hashlib
            busy_reason = None
            deadline = time.time() + 60
            while True:
                reserved, busy_reason = drive_reservations.acquire(
                    0, "verify", owner_id, detail=f"Tape {tape_barcode}"
                )
                if reserved or time.time() >= deadline:
                    break
                time.sleep(1)
            if not reserved:
                raise RuntimeError(busy_reason or f"Drive 0 is currently busy; cannot verify tape {tape_barcode}")

            # Resolve controller
            controller = self.tape_controller
            if self.library_manager:
                found = self.library_manager.find_controller_for_tape(tape_barcode)
                if found: controller = found

            # Load and mount tape
            controller.load_tape(tape_barcode)
            mount_point = controller.mount_ltfs(tape_barcode)
            
            try:
                from backend.portable_recovery import validate_existing
                validate_existing(Path(mount_point), tape_barcode)
                # 1. Load and Verify all Catalogs
                catalog_entries = self._load_tape_catalogs(mount_point)
                if not catalog_entries:
                    raise Exception("No catalog found on tape. Tape may not have been formatted by FossilSafe.")

                def _catalog_sort_key(item):
                    name, data = item
                    ts = str(data.get('updated_at') or data.get('created_at') or data.get('generated') or '')
                    try:
                        jid = int(data.get('job_id') or 0)
                    except (TypeError, ValueError):
                        jid = 0
                    return (ts, jid, name)

                catalog_entries.sort(key=_catalog_sort_key)

                from backend.catalog_security import verify_catalog
                all_valid = True
                messages = []
                latest_by_path: Dict[str, Dict] = {}
                for cat_name, catalog_data in catalog_entries:
                    is_valid, msg = verify_catalog(catalog_data)
                    messages.append(f"{cat_name}: {msg}")
                    if not is_valid:
                        all_valid = False
                        results['errors'].append(f"Catalog Signature Error ({cat_name}): {msg}")
                    if not is_valid:
                        continue
                    for file_info in catalog_data.get('files', []):
                        fp = file_info.get('file_path_on_tape') or file_info.get('path')
                        if fp:
                            entry_copy = dict(file_info)
                            if not entry_copy.get('compression') and catalog_data.get('compression'):
                                entry_copy['compression'] = catalog_data.get('compression')
                            latest_by_path[fp] = entry_copy
                all_files = list(latest_by_path.values())

                results['catalog_verified'] = all_valid
                results['catalog_message'] = '; '.join(messages)
                
                # 2. Iterate through files and verify (decrypting / decompressing in temp staging if needed)
                for file_info in all_files:
                    file_path_on_tape = file_info.get('file_path_on_tape') or file_info.get('path')
                    if not file_path_on_tape:
                        continue
                        
                    full_tape_path = os.path.join(mount_point, file_path_on_tape.lstrip('/'))
                    root = Path(mount_point).resolve()
                    target = root / file_path_on_tape
                    if (not target.is_relative_to(root) or target.resolve() != target
                            or not target.is_file()):
                        results['files_failed'] += 1
                        results['errors'].append(f"File missing on tape: {file_path_on_tape}")
                        continue
                        
                    try:
                        with open(full_tape_path, 'rb') as tf:
                            magic_hdr = tf.read(max(len(HEADER_v1), len(HEADER_v2)))
                        is_encrypted = is_encrypted_header(magic_hdr)
                        compression = (file_info.get('compression') or '').lower()

                        if is_encrypted or compression in ('zstd', 'gzip', 'lz4'):
                            with tempfile.TemporaryDirectory(prefix='fossilsafe_verify_') as stage_dir:
                                staged_path = os.path.join(stage_dir, 'payload')
                                shutil.copyfile(full_tape_path, staged_path)
                                if is_encrypted:
                                    if not encryption_password:
                                        raise ValueError(f"Encrypted file {file_path_on_tape} requires encryption_password")
                                    dec_path = staged_path + '.dec'
                                    salt = EncryptionManager.read_salt(staged_path)
                                    key, _ = EncryptionManager.derive_key(encryption_password, salt)
                                    EncryptionManager(key).decrypt_file(staged_path, dec_path)
                                    staged_path = dec_path
                                if compression in ('zstd', 'gzip', 'lz4'):
                                    decomp_path = staged_path + '.decomp'
                                    if compression == 'zstd':
                                        subprocess.run(['zstd', '-d', '-f', '-q', staged_path, '-o', decomp_path], check=True)
                                    elif compression == 'gzip':
                                        with open(decomp_path, 'wb') as out_f:
                                            subprocess.run(['gzip', '-d', '-c', staged_path], stdout=out_f, check=True)
                                    elif compression == 'lz4':
                                        subprocess.run(['lz4', '-d', '-f', '-q', staged_path, decomp_path], check=True)
                                    staged_path = decomp_path
                                hasher = hashlib.sha256()
                                with open(staged_path, 'rb') as sf:
                                    for chunk in iter(lambda: sf.read(1024 * 1024), b""):
                                        hasher.update(chunk)
                                actual_hash = hasher.hexdigest()
                        else:
                            hasher = hashlib.sha256()
                            with open(full_tape_path, 'rb') as f:
                                for chunk in iter(lambda: f.read(1024*1024), b""):
                                    hasher.update(chunk)
                            actual_hash = hasher.hexdigest()
                        expected_hash = file_info.get('checksum')
                        
                        if not expected_hash or actual_hash != expected_hash:
                            results['files_failed'] += 1
                            results['errors'].append(f"Hash mismatch for {file_path_on_tape}")
                        else:
                            results['files_verified'] += 1
                            
                    except Exception as e:
                        results['files_failed'] += 1
                        results['errors'].append(f"Error verifying {file_path_on_tape}: {e}")
                
                if not results['files_verified']:
                    results['errors'].append('No files verified against a trusted reference')
                results['status'] = 'completed' if not results['errors'] else 'warning'
                
                # Generate text summary for logs
                try:
                    from backend.utils.dr_reporting import DRReportGenerator
                    summary_text = DRReportGenerator.generate_text_summary(results)
                    results['summary_text'] = summary_text
                    
                    # Log summary to the "internal" audit system or job logs
                    logger.info("DR Verification Summary:\n" + summary_text)
                    
                    # If this was part of a specific job (optional), we could link it
                except Exception as e:
                    logger.warning(f"Failed to generate DR text summary: {e}")

                return results
                
            finally:
                try:
                    controller.unmount_ltfs(mount_point)
                finally:
                    try:
                        controller.unload_tape(drive=0)
                    except Exception as e:
                        logger.warning(f"Failed to unload tape {tape_barcode} after verification: {e}")

        except Exception as e:
            results['status'] = 'failed'
            results['errors'].append(str(e))
            return results
        finally:
            if reserved:
                drive_reservations.release(0, owner_id)
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()
