
import logging
import os
import shutil
import subprocess
import tempfile
import time
import threading
import json
import hashlib
from datetime import datetime
from pathlib import Path
from typing import List, Dict, Optional

from backend import portable_recovery
from backend.database import Database
from backend.tape_controller import TapeLibraryController
from backend.utils.encryption import EncryptionManager, HEADER_v1, HEADER_v2, is_encrypted_header

logger = logging.getLogger(__name__)

# Checksum calculation helper
HASH_CHUNK_SIZE = 8 * 1024 * 1024  # 8 MB chunks

class VerificationService:
    """
    Service for verifying tape data integrity.
    """
    
    def __init__(self, db: Database, tape_controller: TapeLibraryController, socketio=None, library_manager=None):
        self.db = db
        self.tape_controller = tape_controller
        self.socketio = socketio
        self.library_manager = library_manager

    def calculate_checksum(self, file_path: str, algorithm: str = 'sha256') -> str:
        """Calculate checksum of a file with chunked reading for large files"""
        hasher = hashlib.new(algorithm)
        
        try:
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

    def start_verification_job(self, tapes: List[str], job_id: int, encryption_password: Optional[str] = None):
        """
        Start a background verification job.
        """
        t = threading.Thread(
            target=self._execute_verification,
            args=(job_id, tapes, encryption_password),
            name=f"VerificationJob-{job_id}"
        )
        t.start()

    def _execute_verification(self, job_id: int, tapes: List[str], encryption_password: Optional[str] = None):
        """
        Main execution logic.
        """
        logger.info(f"Starting Verification Job {job_id} for tapes: {tapes}")
        self.db.update_job_status(job_id, 'running')
        self._log_job(job_id, "info", f"Starting verification for {len(tapes)} tape(s): {', '.join(tapes)}")
        self._emit_progress(job_id, "Starting verification...", 0)
        
        total_files = 0
        total_verified = 0
        total_unverified = 0
        total_missing = 0
        total_failed = 0
        total_bytes = 0
        start_time = time.time()

        try:
            if not tapes:
                msg = "Verification failed: no tapes provided."
                self._log_job(job_id, "error", msg)
                self.db.update_job_status(job_id, 'failed', error=msg, message=msg, metadata={
                    'files_checked': 0,
                    'files_verified': 0,
                    'files_unverified': 0,
                    'files_missing': 0,
                    'files_failed': 0,
                    'bytes_checked': 0,
                    'duration': 0,
                })
                self._emit_progress(job_id, msg, 0)
                return

            for i, barcode in enumerate(tapes):
                self._emit_progress(job_id, f"Verifying tape {barcode} ({i+1}/{len(tapes)})", int((i / len(tapes)) * 100))

                tape_report = self._verify_single_tape(job_id, barcode, encryption_password=encryption_password)

                # Aggregate stats
                total_files += tape_report['files_checked']
                total_verified += tape_report.get('files_verified', 0)
                total_unverified += tape_report.get('files_unverified', 0)
                total_missing += tape_report.get('files_missing', 0)
                total_failed += tape_report['files_failed']
                total_bytes += tape_report['bytes_checked']

                # Store per-tape report
                tape_report['job_id'] = job_id
                self.db.add_verification_report(tape_report)
                lvl = "info" if tape_report['files_failed'] == 0 and tape_report.get('files_missing', 0) == 0 else "error"
                self._log_job(
                    job_id,
                    lvl,
                    f"Tape {barcode}: {tape_report.get('files_verified', 0)} verified, "
                    f"{tape_report.get('files_unverified', 0)} unverified, "
                    f"{tape_report.get('files_missing', 0)} missing, "
                    f"{tape_report['files_failed']} failed ({tape_report['files_checked']} scanned).",
                )
                details = tape_report.get('failure_details') or []
                for item in details[:50]:
                    f_label = item.get('file') or barcode
                    f_reason = item.get('reason') or 'error'
                    f_err = item.get('error') or ''
                    self._log_job(job_id, "warning" if f_reason in ('uncataloged_file', 'missing_reference_checksum') else "error", f"{f_label} [{f_reason}]: {f_err}")
                if len(details) > 50:
                    self._log_job(job_id, "warning", f"... and {len(details) - 50} more verification finding(s) on {barcode} (see verification report).")

            duration = int(time.time() - start_time)
            if total_failed > 0 or total_missing > 0 or total_verified == 0:
                status = 'failed'
            elif total_unverified > 0:
                status = 'warning'
            else:
                status = 'completed'

            msg = (
                f"Verification {status}: {total_verified} verified, "
                f"{total_unverified} unverified, {total_missing} missing, "
                f"{total_failed} failed ({total_files} scanned)."
            )
            error_msg = None if status == 'completed' else msg
            self._log_job(job_id, "info" if status == 'completed' else ("warning" if status == 'warning' else "error"), msg)
            self.db.update_job_status(job_id, status, message=msg, error=error_msg, metadata={
                'files_checked': total_files,
                'files_verified': total_verified,
                'files_unverified': total_unverified,
                'files_missing': total_missing,
                'files_failed': total_failed,
                'bytes_checked': total_bytes,
                'duration': duration
            })
            self._emit_progress(job_id, msg, 100)
            
        except Exception as e:
            logger.error(f"Verification job failed: {e}")
            self._log_job(job_id, "error", f"Verification failed: {e}")
            self.db.update_job_status(job_id, 'failed', error=str(e))
            self._emit_progress(job_id, f"Failed: {e}", 0)
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()

    def _load_catalog_compression_map(self, mount_point: str) -> Dict[int, str]:
        """Load per-job compression settings from on-tape catalogs when available."""
        by_job: Dict[int, str] = {}
        try:
            catalogs_dir = Path(mount_point) / 'FOSSILSAFE_CATALOGS'
            candidates = sorted(catalogs_dir.glob('*.json')) if catalogs_dir.is_dir() else []
            legacy = Path(mount_point) / 'FOSSILSAFE_CATALOG.json'
            if not candidates and legacy.exists() and not legacy.is_symlink():
                candidates = [legacy]
            for cat_file in candidates:
                if catalogs_dir.is_symlink() or cat_file.is_symlink():
                    continue
                with open(cat_file, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                from backend.catalog_security import verify_catalog
                if isinstance(data, dict) and verify_catalog(data)[0] and data.get('job_id') is not None:
                    comp = (data.get('compression') or '').lower()
                    if comp:
                        by_job[int(data['job_id'])] = comp
        except Exception as e:
            logger.debug(f"Could not read on-tape catalog compression map: {e}")
        return by_job

    def _compute_verified_checksum(
        self,
        full_path: str,
        rel_path: str,
        expected: Optional[Dict],
        catalog_comp_map: Dict[int, str],
        job_comp_cache: Dict[int, str],
        encryption_password: Optional[str],
    ) -> str:
        """Hash file content after decrypting/decompressing if software encryption or compression was used."""
        if not os.path.exists(full_path):
            return self.calculate_checksum(full_path)

        with open(full_path, 'rb') as tf:
            magic_hdr = tf.read(max(len(HEADER_v1), len(HEADER_v2)))
        is_encrypted = is_encrypted_header(magic_hdr)

        compression = ''
        if expected:
            compression = (expected.get('compression') or '').lower()
            if (not compression or compression == 'none') and not expected.get('catalog_run') and expected.get('job_id') is not None:
                jid = int(expected['job_id'])
                if jid not in job_comp_cache:
                    src_job = self.db.get_job(jid) or {} if hasattr(self.db, 'get_job') else {}
                    job_comp = (src_job.get('compression') or '').lower()
                    if not job_comp or job_comp == 'none':
                        job_comp = catalog_comp_map.get(jid, 'none')
                    job_comp_cache[jid] = job_comp
                compression = job_comp_cache[jid]

        if not is_encrypted and compression not in ('zstd', 'gzip', 'lz4'):
            return self.calculate_checksum(full_path)

        with tempfile.TemporaryDirectory(prefix='fossilsafe_verify_') as stage_dir:
            staged_path = os.path.join(stage_dir, 'payload')
            shutil.copy2(full_path, staged_path)
            if is_encrypted:
                if not encryption_password:
                    raise ValueError(f"Encrypted file {rel_path} requires encryption_password")
                dec_path = staged_path + '.dec'
                salt = EncryptionManager.read_salt(staged_path)
                key, _ = EncryptionManager.derive_key(encryption_password, salt)
                EncryptionManager(key).decrypt_file(staged_path, dec_path)
                staged_path = dec_path

            if compression in ('zstd', 'gzip', 'lz4'):
                magic_map = {
                    'zstd': b'\x28\xb5\x2f\xfd',
                    'gzip': b'\x1f\x8b',
                    'lz4': b'\x04\x22\x4d\x18',
                }
                with open(staged_path, 'rb') as sf:
                    comp_magic = sf.read(4)
                if not comp_magic.startswith(magic_map[compression]):
                    raise ValueError(f"Compression header mismatch for {rel_path} (expected {compression})")
                decomp_path = staged_path + '.decomp'
                if compression == 'zstd':
                    subprocess.run(['zstd', '-d', '-f', '-q', staged_path, '-o', decomp_path], check=True)
                elif compression == 'gzip':
                    with open(decomp_path, 'wb') as out_f:
                        subprocess.run(['gzip', '-d', '-c', staged_path], stdout=out_f, check=True)
                elif compression == 'lz4':
                    subprocess.run(['lz4', '-d', '-f', '-q', staged_path, decomp_path], check=True)
                staged_path = decomp_path

            return self.calculate_checksum(staged_path)

    def _verify_single_tape(self, job_id: int, barcode: str, encryption_password: Optional[str] = None) -> Dict:
        """
        Mount and verify all files on a tape.
        """
        report = {
            'tape_barcode': barcode,
            'files_checked': 0,
            'files_verified': 0,
            'files_unverified': 0,
            'files_missing': 0,
            'files_failed': 0,
            'bytes_checked': 0,
            'duration_seconds': 0,
            'failure_details': []
        }
        
        start_time = time.time()
        from backend.drive_reservations import drive_reservations
        owner_id = f"verify:{job_id}:{barcode}"
        acquired, busy_reason = drive_reservations.acquire(0, "verify", owner_id, detail=barcode)
        if not acquired:
            raise RuntimeError(busy_reason or f"Drive 0 is busy: {barcode}")

        controller = self.tape_controller
        if self.library_manager:
            found = self.library_manager.find_controller_for_tape(barcode)
            if found:
                controller = found

        loaded = False
        mount_point = None
        try:
            self._log_job(job_id, "info", f"Loading tape {barcode} for verification")
            controller.load_tape(barcode)
            loaded = True
            mount_point = controller.mount_ltfs(barcode)
            if not mount_point:
                raise RuntimeError(f"Failed to mount LTFS volume for tape {barcode}")
            self._log_job(job_id, "info", f"Mounted tape {barcode} at {mount_point}")

            db_files = self.db.get_files_by_tape(barcode) or []
            expected_map: Dict[str, Dict] = {}
            for rec in db_files:
                key = (rec.get('file_path_on_tape') or rec.get('file_path') or '').replace(os.sep, '/').lstrip('/')
                if key and key not in expected_map:
                    expected_map[key] = rec

            catalog_comp_map = self._load_catalog_compression_map(mount_point)
            job_comp_cache: Dict[int, str] = {}

            def _on_walk_error(walk_err: OSError) -> None:
                report['files_failed'] += 1
                report['failure_details'].append({
                    'file': getattr(walk_err, 'filename', '') or '',
                    'reason': 'read_or_decode_error',
                    'error': str(walk_err),
                })

            recovery_files = portable_recovery.validate_existing(Path(mount_point), barcode)
            walk_succeeded = False
            for root, _dirs, files in os.walk(mount_point, onerror=_on_walk_error):
                for file_name in files:
                    full_path = os.path.join(root, file_name)
                    rel_path = os.path.relpath(full_path, mount_point)
                    norm_rel = rel_path.replace(os.sep, '/').lstrip('/')
                    if norm_rel in recovery_files:
                        continue
                    if norm_rel in ('FOSSILSAFE_CATALOG.json', 'FOSSILSAFE_CATALOG_INDEX.json') or norm_rel.startswith('FOSSILSAFE_CATALOGS/'):
                        continue

                    expected = expected_map.pop(norm_rel, None)
                    try:
                        if os.path.islink(full_path) or not os.path.isfile(full_path):
                            raise ValueError('Unsafe tape object')
                        size = os.path.getsize(full_path)
                        checksum = self._compute_verified_checksum(
                            full_path=full_path,
                            rel_path=rel_path,
                            expected=expected,
                            catalog_comp_map=catalog_comp_map,
                            job_comp_cache=job_comp_cache,
                            encryption_password=encryption_password,
                        )

                        report['files_checked'] += 1
                        report['bytes_checked'] += size

                        if expected is None:
                            report['files_unverified'] += 1
                            report['failure_details'].append({
                                'file': rel_path,
                                'reason': 'uncataloged_file',
                                'error': 'File exists on tape but has no catalog entry',
                            })
                        else:
                            expected_checksum = expected.get('checksum')
                            if not expected_checksum:
                                report['files_unverified'] += 1
                                report['failure_details'].append({
                                    'file': rel_path,
                                    'reason': 'missing_reference_checksum',
                                    'error': 'Catalog entry has no reference checksum',
                                })
                            elif checksum != expected_checksum:
                                report['files_failed'] += 1
                                report['failure_details'].append({
                                    'file': rel_path,
                                    'reason': 'checksum_mismatch',
                                    'expected': expected_checksum,
                                    'actual': checksum,
                                    'error': f"Checksum mismatch: expected {expected_checksum}, got {checksum}"
                                })
                            else:
                                report['files_verified'] += 1
                    except Exception as e:
                        report['files_failed'] += 1
                        report['failure_details'].append({
                            'file': rel_path,
                            'reason': 'read_or_decode_error',
                            'error': str(e)
                        })
            walk_succeeded = True

            if walk_succeeded:
                for missing_rel, _rec in expected_map.items():
                    report['files_missing'] += 1
                    report['files_failed'] += 1
                    report['failure_details'].append({
                        'file': missing_rel,
                        'reason': 'missing_from_tape',
                        'error': 'Expected file missing from tape'
                    })

        except Exception as e:
            logger.error(f"Error verifying tape {barcode}: {e}")
            report['files_failed'] += 1
            report['failure_details'].append({
                'reason': 'tape_operation_error',
                'error': f"Tape operation failed: {str(e)}",
            })
        finally:
            if mount_point:
                try:
                    if controller.unmount_ltfs(mount_point) is False:
                        raise RuntimeError("Unmount refused")
                except Exception as unmount_err:
                    loaded = False
                    report['files_failed'] += 1
                    report['failure_details'].append({'reason': 'unmount_failed', 'error': str(unmount_err)})
                    logger.warning(f"Failed to unmount {barcode} after verify: {unmount_err}")
            if loaded:
                try:
                    eject = controller.should_eject_after_job() if hasattr(controller, 'should_eject_after_job') else None
                    unload_res = controller.unload_tape(eject=False) if eject is False else controller.unload_tape()
                    if unload_res is False:
                        raise RuntimeError("Unload refused")
                except Exception as unload_err:
                    report['files_failed'] += 1
                    report['failure_details'].append({'reason': 'unload_failed', 'error': str(unload_err)})
                    logger.warning(f"Failed to unload {barcode} after verify: {unload_err}")
            drive_reservations.release(0, owner_id)

        report['duration_seconds'] = int(time.time() - start_time)
        return report

    def _log_job(self, job_id: int, level: str, message: str) -> None:
        if hasattr(self.db, 'add_job_log'):
            try:
                self.db.add_job_log(job_id, level, message)
            except Exception as exc:
                logger.debug(f"Failed to persist verification job log for job {job_id}: {exc}")

    def _emit_progress(self, job_id, message, percent):
        if self.socketio:
            from backend.utils.socketio_auth import emit_authorized_socketio_event
            emit_authorized_socketio_event(
                self.socketio,
                'job_progress',
                {'job_id': job_id, 'message': message, 'percent': percent},
            )
