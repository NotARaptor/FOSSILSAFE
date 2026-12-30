
import logging
import os
import shutil
import json
import time
import threading
from typing import List, Dict, Optional
from datetime import datetime, timezone

from backend.config_store import get_data_dir
from backend.database import Database
from backend.tape.session import TapeSession
from backend.tape_controller import TapeLibraryController
from backend.utils.validation import is_cleaning_media
from backend.exceptions import ComplianceError

logger = logging.getLogger(__name__)

class TapeReclaimService:
    """
    Service for reclaiming space by consolidating partially used tapes.
    """
    
    def __init__(self, db: Database, tape_controller: TapeLibraryController, socketio=None, library_manager=None, staging_dir: Optional[str] = None):
        self.db = db
        self.tape_controller = tape_controller
        self.socketio = socketio
        self.library_manager = library_manager
        self.config = {}
        self.staging_dir = staging_dir or os.path.join(get_data_dir(), 'reclaim_staging')
        
        # Ensure staging dir exists
        os.makedirs(self.staging_dir, exist_ok=True)

    def identify_reclaimable_tapes(self, threshold_percent: float = 50.0, limit: int = 100) -> List[Dict]:
        """
        Identify tapes that are good candidates for reclaim (low utilization).
        """
        return self.db.get_tapes_by_utilization(threshold_percent, limit)

    def calculate_reclaim_stats(self, tapes: List[Dict]) -> Dict:
        """
        Calculate potential space savings.
        """
        total_used = sum(t.get('used_bytes', 0) for t in tapes)
        total_capacity = sum(t.get('capacity_bytes', 0) for t in tapes)
        tape_count = len(tapes)
        
        return {
            'tape_count': tape_count,
            'total_used_bytes': total_used,
            'total_capacity_bytes': total_capacity,
            'projected_tapes_needed': 1 if total_used < 1.5 * 1024**4 else (total_used // (1.5 * 1024**4) + 1) # Crude LTO-5 est
        }

    def start_reclaim_job(self, source_barcodes: List[str], dest_barcode: str) -> int:
        """
        Start a background thread to execute reclaim.
        Returns: Job ID
        """
        for barcode in [dest_barcode] + list(source_barcodes):
            tape = self.db.get_tape(barcode) if self.db else None
            if is_cleaning_media(tape, barcode):
                raise ValueError(f"Tape {barcode} is a cleaning tape and cannot be used for reclaim")
            if self.db and self.db.is_tape_locked(barcode):
                raise ComplianceError(f"Tape {barcode} is under WORM retention lock")

        job_id = self.db.create_job(
            name=f"Reclaim -> {dest_barcode}",
            job_type='reclaim',
            tapes=[dest_barcode] + list(source_barcodes),
        )

        # Start thread
        t = threading.Thread(
            target=self._execute_reclaim_logic,
            args=(job_id, source_barcodes, dest_barcode),
            name=f"ReclaimJob-{job_id}"
        )
        t.start()
        
        return job_id

    def _execute_reclaim_logic(self, job_id: int, source_barcodes: List[str], dest_barcode: str):
        """
        Main execution logic.
        1. Stage files from sources.
        2. Write to dest.
        3. Cleanup.
        """
        from backend.drive_reservations import drive_reservations
        from backend.tape.drive_allocator import DriveAllocator
        logger.info(f"Starting Reclaim Job {job_id}: Sources={source_barcodes} -> Dest={dest_barcode}")
        owner_id = f"reclaim:{job_id}"
        lib_id = getattr(self.tape_controller, 'library_id', None) or 'default'
        allocator = DriveAllocator(self.tape_controller, drive_reservations)
        selected_drive = allocator.allocate_drive("reclaim", owner_id, library_id=lib_id)
        if selected_drive is None:
            busy_reason = "No available drive for reclaim"
            self.db.update_job_status(job_id, 'failed', error=busy_reason)
            self._emit_progress(job_id, f"Failed: {busy_reason}", 0)
            return

        self.db.update_job_status(job_id, 'running')
        self._emit_progress(job_id, "Starting reclaim process...", 0)
        
        staged_files = []
        
        try:
            # Read files from source tapes
            for i, barcode in enumerate(source_barcodes):
                self._emit_progress(job_id, f"Processing source tape {barcode} ({i+1}/{len(source_barcodes)})", 10 + (i * 20))
                src_session = TapeSession(
                    self.tape_controller,
                    barcode,
                    "reclaim",
                    owner_id,
                    drive=selected_drive,
                    library_manager=self.library_manager,
                    detail=barcode,
                    existing_reservation_owner=owner_id,
                )
                try:
                    with src_session:
                        mount_point = src_session.mount_point
                        for root, _dirs, files in os.walk(mount_point):
                            for file in files:
                                src_path = os.path.join(root, file)
                                rel_path = os.path.relpath(src_path, mount_point)

                                dest_path = os.path.join(self.staging_dir, barcode, rel_path)
                                os.makedirs(os.path.dirname(dest_path), exist_ok=True)

                                shutil.copy2(src_path, dest_path)
                                staged_files.append({
                                    'original_barcode': barcode,
                                    'rel_path': rel_path,
                                    'staged_path': dest_path,
                                    'size': os.path.getsize(dest_path)
                                })
                except Exception as e:
                    logger.error(f"Error reading tape {barcode}: {e}")
                    raise
                finally:
                    if src_session.unmount_error is not None:
                        logger.warning(f"Failed to unmount {barcode} during reclaim: {src_session.unmount_error}")
                    if src_session.unload_error is not None:
                        logger.warning(f"Failed to unload {barcode} during reclaim: {src_session.unload_error}")
                if src_session.unmount_error is not None:
                    raise RuntimeError(
                        f"Failed to unmount {barcode} during reclaim: {src_session.unmount_error}"
                    ) from src_session.unmount_error
                if src_session.unload_error is not None:
                    raise RuntimeError(
                        f"Failed to unload {barcode} during reclaim: {src_session.unload_error}"
                    ) from src_session.unload_error

            # Write staged files to destination tape
            self._emit_progress(job_id, f"Writing to destination tape {dest_barcode}", 60)

            files_written = []
            dest_session = TapeSession(
                self.tape_controller,
                dest_barcode,
                "reclaim",
                owner_id,
                drive=selected_drive,
                library_manager=self.library_manager,
                detail=dest_barcode,
                existing_reservation_owner=owner_id,
            )
            try:
                with dest_session:
                    dest_mount_point = dest_session.mount_point
                    for f in staged_files:
                        src = f['staged_path']
                        rel = f['rel_path']
                        final_rel_path = os.path.join('RECLAIM', f['original_barcode'], rel)
                        dest = os.path.join(dest_mount_point, final_rel_path)

                        os.makedirs(os.path.dirname(dest), exist_ok=True)
                        shutil.copy2(src, dest)

                        files_written.append({
                            'job_id': job_id,
                            'tape_barcode': dest_barcode,
                            'file_path': final_rel_path,
                            'file_size': f['size'],
                            'archived_at': datetime.now(timezone.utc).isoformat()
                        })
            finally:
                if dest_session.unmount_error is not None:
                    logger.warning(f"Failed to unmount {dest_barcode} during reclaim: {dest_session.unmount_error}")
                if dest_session.unload_error is not None:
                    logger.warning(f"Failed to unload {dest_barcode} during reclaim: {dest_session.unload_error}")

            if dest_session.unmount_error is not None:
                raise RuntimeError(
                    f"Failed to unmount {dest_barcode} during reclaim: {dest_session.unmount_error}"
                ) from dest_session.unmount_error
            if dest_session.unload_error is not None:
                raise RuntimeError(
                    f"Failed to unload {dest_barcode} during reclaim: {dest_session.unload_error}"
                ) from dest_session.unload_error
            
            # Update catalog database
            self._emit_progress(job_id, "Updating catalog...", 90)
            for file_rec in files_written:
                self.db.add_archived_file(
                    job_id=file_rec['job_id'],
                    tape_barcode=file_rec['tape_barcode'],
                    file_path=file_rec['file_path'],
                    file_size=file_rec['file_size'],
                    archived_at=file_rec['archived_at']
                )
            
            # Cleanup Staging
            shutil.rmtree(self.staging_dir)
            os.makedirs(self.staging_dir, exist_ok=True)
            
            self.db.update_job_status(job_id, 'completed', metadata={'files_reclaimed': len(files_written)})
            self._emit_progress(job_id, "Reclaim complete", 100)
            
        except Exception as e:
            logger.error(f"Reclaim job failed: {e}")
            self.db.update_job_status(job_id, 'failed', error=str(e))
            self._emit_progress(job_id, f"Failed: {e}", 0)
        finally:
            allocator.release_drive(selected_drive, owner_id, library_id=lib_id)
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()

    def _emit_progress(self, job_id, message, percent):
        if self.socketio:
            from backend.utils.socketio_auth import emit_authorized_socketio_event
            emit_authorized_socketio_event(
                self.socketio,
                'job_progress',
                {'job_id': job_id, 'message': message, 'percent': percent},
            )
