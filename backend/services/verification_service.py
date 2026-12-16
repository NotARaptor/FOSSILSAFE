
import logging
import os
import time
import threading
import json
import hashlib
from datetime import datetime
from typing import List, Dict, Optional

from backend.database import Database
from backend.tape_controller import TapeLibraryController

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

    def start_verification_job(self, tapes: List[str], job_id: int):
        """
        Start a background verification job.
        """
        t = threading.Thread(
            target=self._execute_verification,
            args=(job_id, tapes),
            name=f"VerificationJob-{job_id}"
        )
        t.start()

    def _execute_verification(self, job_id: int, tapes: List[str]):
        """
        Main execution logic.
        """
        logger.info(f"Starting Verification Job {job_id} for tapes: {tapes}")
        self.db.update_job_status(job_id, 'running')
        self._emit_progress(job_id, "Starting verification...", 0)
        
        total_files = 0
        total_failed = 0
        total_bytes = 0
        start_time = time.time()
        
        try:
            for i, barcode in enumerate(tapes):
                self._emit_progress(job_id, f"Verifying tape {barcode} ({i+1}/{len(tapes)})", int((i / len(tapes)) * 100))
                
                tape_report = self._verify_single_tape(job_id, barcode)
                
                # Aggregate stats
                total_files += tape_report['files_checked']
                total_failed += tape_report['files_failed']
                total_bytes += tape_report['bytes_checked']
                
                # Store per-tape report
                tape_report['job_id'] = job_id
                self.db.add_verification_report(tape_report)
                
            duration = int(time.time() - start_time)
            msg = f"Verification complete. Scanned {total_files} files, {total_failed} failures."
            status = 'completed' if total_failed == 0 else 'warning'
            
            self.db.update_job_status(job_id, status, message=msg, metadata={
                'files_checked': total_files,
                'files_failed': total_failed,
                'bytes_checked': total_bytes,
                'duration': duration
            })
            self._emit_progress(job_id, msg, 100)
            
        except Exception as e:
            logger.error(f"Verification job failed: {e}")
            self.db.update_job_status(job_id, 'failed', error=str(e))
            self._emit_progress(job_id, f"Failed: {e}", 0)
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()

    def _verify_single_tape(self, job_id: int, barcode: str) -> Dict:
        """
        Mount and verify all files on a tape.
        """
        report = {
            'tape_barcode': barcode,
            'files_checked': 0,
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
            controller.load_tape(barcode)
            loaded = True
            mount_point = controller.mount_ltfs(barcode)

            db_files = self.db.get_files_by_tape(barcode)
            expected_map: Dict[str, Dict] = {}
            for rec in db_files:
                key = (rec.get('file_path_on_tape') or rec.get('file_path') or '').replace(os.sep, '/').lstrip('/')
                if key:
                    expected_map[key] = rec

            walk_succeeded = False
            for root, _dirs, files in os.walk(mount_point):
                for file_name in files:
                    full_path = os.path.join(root, file_name)
                    rel_path = os.path.relpath(full_path, mount_point)
                    norm_rel = rel_path.replace(os.sep, '/').lstrip('/')

                    try:
                        size = os.path.getsize(full_path)
                        checksum = self.calculate_checksum(full_path)

                        report['files_checked'] += 1
                        report['bytes_checked'] += size

                        expected = expected_map.pop(norm_rel, None)
                        if expected is not None:
                            expected_checksum = expected.get('checksum')
                            if expected_checksum and checksum != expected_checksum:
                                report['files_failed'] += 1
                                report['failure_details'].append({
                                    'file': rel_path,
                                    'error': f"Checksum mismatch: expected {expected_checksum}, got {checksum}"
                                })
                    except Exception as e:
                        report['files_failed'] += 1
                        report['failure_details'].append({
                            'file': rel_path,
                            'error': str(e)
                        })
            walk_succeeded = True

            if walk_succeeded:
                for missing_rel, _rec in expected_map.items():
                    report['files_failed'] += 1
                    report['failure_details'].append({
                        'file': missing_rel,
                        'error': 'Expected file missing from tape'
                    })

        except Exception as e:
            logger.error(f"Error verifying tape {barcode}: {e}")
            report['files_failed'] += 1
            report['failure_details'].append({'error': f"Tape operation failed: {str(e)}"})
        finally:
            if mount_point:
                try:
                    controller.unmount_ltfs(mount_point)
                except Exception as unmount_err:
                    logger.warning(f"Failed to unmount {barcode} after verify: {unmount_err}")
            if loaded:
                try:
                    controller.unload_tape()
                except Exception as unload_err:
                    logger.warning(f"Failed to unload {barcode} after verify: {unload_err}")
            drive_reservations.release(0, owner_id)

        report['duration_seconds'] = int(time.time() - start_time)
        return report

    def _emit_progress(self, job_id, message, percent):
        if self.socketio:
            self.socketio.emit('job_progress', {'job_id': job_id, 'message': message, 'percent': percent})
