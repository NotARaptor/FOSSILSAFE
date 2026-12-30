import threading
from typing import Dict, List, Optional, Tuple, Any
from backend.utils.responses import success_response, error_response
from backend.utils.datetime import now_utc_iso
from backend.utils.validation import validate_data_tape_eligibility

class RestoreService:
    def __init__(self, db, backup_engine, advanced_restore_engine, tape_controller):
        self.db = db
        self.backup_engine = backup_engine
        self.advanced_restore_engine = advanced_restore_engine
        self.tape_controller = tape_controller

    def initiate_restore(self, data: Dict) -> Tuple[bool, Any]:
        """Initiate a restore operation with full legacy logic."""
        files = data.get('files', [])
        destination = data.get('destination') or '/restore'
        target_source_id = str(data.get('target_source_id') or '').strip() or None
        library_id = str(data.get('library_id') or 'default').strip() or 'default'
        restore_type = data.get('restoreType')
        encryption_password = data.get('encryption_password')

        if restore_type == 'system':
            kit_path = str(data.get('recovery_kit_path') or '').strip()
            kit_pass = data.get('passphrase') or encryption_password or ''
            if not kit_path or not kit_pass:
                return False, {
                    "code": "invalid_request",
                    "message": "Full system restore requires recovery_kit_path and passphrase.",
                }
            from backend.services.recovery_kit_service import restore_recovery_kit
            from backend.config_store import get_data_dir
            try:
                res = restore_recovery_kit(
                    kit_path=kit_path,
                    passphrase=kit_pass,
                    target_data_dir=data.get('target_data_dir') or get_data_dir(),
                    target_db_path=data.get('target_db_path') or getattr(self.db, 'db_path', ''),
                    verify_only=bool(data.get('verify_only', False)),
                )
                return True, res
            except Exception as exc:
                return False, {"code": "recovery_kit_error", "message": str(exc)}

        if target_source_id:
            # Remote restore target validated against supported configured source types
            src = self.db.get_source(target_source_id) if hasattr(self.db, 'get_source') else None
            if not src:
                return False, {"code": "not_found", "message": f"Target source '{target_source_id}' not found"}
            src_type = (src.get('source_type') or '').lower()
            if src_type not in ('smb', 'nfs', 'ssh'):
                return False, {
                    "code": "unsupported_target",
                    "message": f"Remote restore supports smb, nfs, or ssh sources (got '{src_type}')",
                }
        
        
        # Validate destination path
        import os
        from pathlib import Path
        try:
            # Ensure path is absolute and canonicalized
            dest_path = Path(destination).resolve()
            
            # Blacklist critical system and appliance directories
            blocked_prefixes = [
                '/etc', '/bin', '/sbin', '/usr/bin', '/usr/sbin',
                '/var/lib/fossilsafe', '/opt/fossilsafe', '/boot', '/proc', '/sys', '/dev', '/root',
                '/private/etc', '/private/var'
            ]
            
            # Check for path traversal or blocked prefixes
            dest_str = str(dest_path)
            
            # Allow restoring into the managed restore directory
            internal_restore_root = '/var/lib/fossilsafe/restore'
            is_internal_restore = (dest_str == internal_restore_root or dest_str.startswith(internal_restore_root + os.sep))
            
            if not is_internal_restore:
                for blocked in blocked_prefixes:
                    if dest_str == blocked or dest_str.startswith(blocked + os.sep):
                        return False, {"code": "forbidden", "message": f"Restore to system directory {blocked} is not allowed"}
            
            # Ensure it's not trying to restore to the root directly (very dangerous)
            if dest_str == '/':
                return False, {"code": "forbidden", "message": "Restore to root directory is not allowed"}
                    
        except Exception as e:
            return False, {"code": "invalid_request", "message": f"Invalid destination path: {str(e)}"}

        confirm = data.get('confirm', False)
        allow_overwrite = data.get('overwrite', False)
        simulation_mode = data.get('simulation_mode', False)
        
        if not files:
            return False, {"code": "invalid_request", "message": "No files specified"}
        
        if not confirm:
            return False, {"code": "confirmation_required", "message": "Restore confirmation required"}

        restore_files = []
        for file_entry in files:
            # Handle both dicts and simple strings (paths) for robustness
            if isinstance(file_entry, str):
                file_id = None
                file_path = file_entry
            else:
                file_id = file_entry.get('id') or file_entry.get('file_id')
                file_path = file_entry.get('file_path') or file_entry.get('path')

            record = None
            if file_id:
                record = self.db.get_archived_file_by_id(file_id)
            elif file_path:
                # Look up by path
                results = self.db.search_archived_files(query=file_path, limit=50)
                for candidate in results:
                    if candidate.get('file_path') == file_path:
                        record = candidate
                        break

            if not record:
                return False, {"code": "not_found", "message": f"File {file_id or file_path} not found in catalog"}

            restore_files.append({
                'id': record.get('id'),
                'file_path': record.get('file_path'),
                'file_path_on_tape': record.get('file_path_on_tape') or record.get('file_path'),
                'file_size': record.get('file_size'),
                'checksum': record.get('checksum'),
                'tape_barcode': record.get('tape_barcode'),
                'tape_position': record.get('tape_position')
            })

        if simulation_mode and not self.advanced_restore_engine:
            return False, {"code": "simulation_unavailable", "message": "Simulation mode requires AdvancedRestoreEngine"}

        required_tapes = list(dict.fromkeys(
            f.get('tape_barcode') for f in restore_files if f.get('tape_barcode') and f.get('tape_barcode') != 'SYSTEM'
        ))
        if required_tapes:
            tapes_ok, tape_err = validate_data_tape_eligibility(required_tapes, db=self.db, operation='restore')
            if not tapes_ok:
                return False, {"code": "ineligible_media", "message": tape_err}

        restore_id = self.db.create_restore_job(
            files=restore_files,
            destination=destination,
            file_ids=[f.get('id') for f in restore_files if f.get('id') is not None],
            metadata={
                'allow_overwrite': bool(allow_overwrite),
                'simulation_mode': bool(simulation_mode),
                **({'target_source_id': target_source_id} if target_source_id else {}),
            },
            library_id=library_id,
        )

        def run_restore():
            if self.advanced_restore_engine:
                self.advanced_restore_engine.execute_restore_with_prompts(restore_id, encryption_password=encryption_password, simulation_mode=simulation_mode)
            else:
                self.backup_engine.start_restore_job(restore_id, encryption_password=encryption_password)

        threading.Thread(target=run_restore, daemon=True).start()
        return True, {"restore_id": restore_id, "required_tapes": required_tapes}

    def get_restore_jobs(self, limit: int = 50, offset: int = 0) -> List[Dict]:
        """Get restore jobs with pagination."""
        return self.db.list_restore_jobs(limit=limit, offset=offset)

    def get_restore_job_count(self) -> int:
        """Get total number of restore jobs."""
        return self.db.count_restore_jobs()

    def get_restore_job(self, restore_id: int) -> Optional[Dict]:
        """Get a specific restore job."""
        return self.db.get_restore_job(restore_id)

    def confirm_tape(self, restore_id: int, barcode: str) -> Tuple[bool, str]:
        """Confirm a tape for a restore job."""
        ok, err = validate_data_tape_eligibility([barcode], db=self.db, operation='restore')
        if not ok:
            return False, err
        if self.advanced_restore_engine:
            try:
                if getattr(self.tape_controller, 'drive_only_mode', False) and hasattr(self.tape_controller, 'ensure_medium_loaded'):
                    self.tape_controller.ensure_medium_loaded(0)
                self.tape_controller.load_tape(barcode)
            except Exception:
                pass
            confirmed = self.advanced_restore_engine.confirm_tape_ready(restore_id, barcode)
            if not confirmed:
                return False, "Tape confirmation failed"
        
        return True, f"Tape {barcode} confirmed for restore {restore_id}"

    def verify_backup_tape(self, barcode: str, encryption_password: Optional[str] = None) -> Dict:
        """Trigger deep integrity verification of a tape."""
        ok, err = validate_data_tape_eligibility([barcode], db=self.db, operation='verification')
        if not ok:
            raise ValueError(err)
        if not self.advanced_restore_engine:
            raise Exception("Advanced Restore Engine required for deep verification")
        
        return self.advanced_restore_engine.verify_tape_integrity(barcode, encryption_password=encryption_password)
