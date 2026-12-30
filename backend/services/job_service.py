import json
import logging
import os
import threading
import time
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple, Any
from backend.utils.posix_atomic import QUARANTINE_DIR_NAME
from backend.utils.validation import validate_job_name, validate_smb_path, validate_data_tape_eligibility
from backend.utils.datetime import now_utc_iso
from backend.utils.formatting import format_bytes, format_duration
from backend.smb_client import SMBScanError

logger = logging.getLogger(__name__)

class JobService:
    def __init__(self, db, backup_engine, scheduler, preflight_checker, tape_controller, source_manager, smb_client=None):
        self.db = db
        self.backup_engine = backup_engine
        self.scheduler = scheduler
        self.preflight_checker = preflight_checker
        self.tape_controller = tape_controller
        self.source_manager = source_manager
        self.smb_client = smb_client
        self._internal_job_cancel_flags: Dict[int, threading.Event] = {}
        
    def cleanup_orphaned_jobs(self):
        """Mark active/queued/paused jobs and restore jobs as failed when no worker is running."""
        orphan_statuses = getattr(
            self.db,
            'ACTIVE_JOB_STATUSES',
            (
                'running', 'pending', 'waiting_for_tape', 'waiting_for_drive',
                'queued', 'queued_waiting_media', 'paused', 'resuming',
                'blocked', 'cancel_requested',
            ),
        )
        try:
            active_engine_jobs = (
                getattr(self.backup_engine, 'active_jobs', {})
                if self.backup_engine else {}
            )

            all_jobs = self.db.get_all_jobs(limit=1000) if hasattr(self.db, 'get_all_jobs') else self.db.get_active_jobs()
            for job in all_jobs:
                jid = job.get('id')
                status = job.get('status')
                if jid is None or status not in orphan_statuses:
                    continue
                if jid in active_engine_jobs:
                    continue

                self.db.update_job_status(jid, 'failed', 'Job orphaned (engine restart or crash)')
                try:
                    self.db.add_job_log(jid, 'error', 'Job marked as failed due to being orphaned after restart/crash')
                except Exception:
                    pass
                try:
                    self.db.execute(
                        "UPDATE tapes SET status = 'available', reserved_by_job = NULL WHERE reserved_by_job = ?",
                        (jid,),
                    )
                except Exception as res_err:
                    logger.warning(f"Failed to release tape reservation for orphaned job {jid}: {res_err}")

            # Release any remaining restore_jobs stuck in active/waiting states without a worker
            try:
                rows = self.db.execute(
                    "SELECT id FROM restore_jobs WHERE status IN ('running', 'pending', 'waiting_for_tape')"
                ).fetchall()
                for row in rows:
                    rid = row['id'] if isinstance(row, dict) or hasattr(row, 'keys') else row[0]
                    if rid not in active_engine_jobs:
                        self.db.update_restore_status(
                            rid,
                            'failed',
                            error='Restore job orphaned after restart or crash',
                        )
            except Exception as rst_err:
                logger.warning(f"Failed to clean orphaned restore_jobs: {rst_err}")

            self.db.commit()
        except Exception as e:
            logger.warning(f"cleanup_orphaned_jobs failed: {e}")

    def _enrich_jobs(self, jobs: List[Dict]) -> List[Dict]:
        now = datetime.now(timezone.utc)
        for job in jobs:
            # Add progress percentage
            ts = job.get('total_size', 0)
            bw = job.get('bytes_written', 0)
            status = job.get('status', 'pending')
            
            if ts and ts > 0 and bw is not None:
                job['progress'] = min(100, int((bw / ts) * 100))
            elif status == 'completed':
                job['progress'] = 100
            else:
                job['progress'] = 0
                
            # Add formatted duration
            started = job.get('started_at')
            if started:
                try:
                    start_dt = datetime.fromisoformat(started.replace('Z', '+00:00'))
                    completed = job.get('completed_at')
                    end_dt = datetime.fromisoformat(completed.replace('Z', '+00:00')) if completed else now
                    job['duration'] = format_duration(max(0.0, (end_dt - start_dt).total_seconds()))
                except (ValueError, TypeError):
                    job['duration'] = '--:--:--'
            else:
                job['duration'] = '--:--:--'
                
        return jobs

    def get_jobs(self, limit: int = 100, offset: int = 0, status_group: Optional[str] = None) -> List[Dict]:
        return self._enrich_jobs(self.db.get_all_jobs(limit=limit, offset=offset, status_group=status_group))

    def get_job_counts(self) -> Dict[str, int]:
        if hasattr(self.db, 'get_job_counts'):
            return self.db.get_job_counts()
        all_jobs = self.db.get_all_jobs(limit=10000)
        active_set = {'pending', 'running', 'queued', 'paused', 'waiting_for_drive', 'queued_waiting_media', 'cancelling', 'initializing', 'verifying'}
        active = sum(1 for j in all_jobs if str(j.get('status') or '').lower() in active_set)
        return {'active': active, 'history': len(all_jobs) - active, 'all': len(all_jobs)}

    def get_job(self, job_id: int) -> Optional[Dict]:
        job = self.db.get_job(job_id)
        return self._enrich_jobs([job])[0] if job else None

    def get_job_logs(self, job_id: int, limit: int = 200) -> List[Dict]:
        return self.db.get_job_logs(job_id, limit=limit)

    def create_job(self, data: Dict) -> Tuple[bool, Any]:
        """Validate and create a backup or health check job."""
        job_type = (data.get('job_type') or 'backup').strip().lower()
        if job_type in ('verify', 'verification'):
            return False, "Verification jobs must be initiated via /api/verification/start"
        if job_type == 'restore':
            return False, "Restore jobs must be initiated via /api/restore/start"

        # Validation
        valid, error = validate_job_name(data.get('name'))
        if not valid:
            return False, error
            
        backup_mode = (data.get('backup_mode') or 'full').lower()
        if backup_mode not in ('full', 'incremental'):
            return False, 'Invalid backup_mode'

        source_id = str(data.get('source_id') or '').strip()
        source_path = str(data.get('source_path') or '').strip()

        if job_type in ('backup', 'archive'):
            if not source_id and not source_path:
                return False, f'source_id or source_path is required for {job_type}s'
            
            if source_id:
                source = self.source_manager.get_source(source_id, include_password=False)
                if not source:
                    return False, f"Source '{source_id}' not found"
                
                source_type = (source.get('source_type') or 'smb').strip().lower()
                source_path = source.get('source_path') or ''
                if source_type not in ('smb', 'local', 'nfs', 'ssh', 'rsync', 's3', 'b2'):
                    return False, f"Source type '{source_type}' is not implemented for backups"
            else:
                # Manual path or browser upload
                if source_path.startswith('//browser/'):
                    source_type = 'local'
                    source_path = source_path.replace('//browser/', '', 1)
                elif source_path.startswith('//'):
                    source_type = 'smb'
                else:
                    source_type = 'local' # Default for paths provided directly
            
            if not source_path and source_type not in ('nfs', 's3', 'b2'):
                return False, "Selected source has no path configured"
                
            if source_type == 'smb':
                valid, error = validate_smb_path(source_path)
                if not valid:
                    return False, error
            elif source_type == 'local':
                from backend.utils.validation import validate_local_path
                valid, error = validate_local_path(source_path)
                if not valid:
                    return False, error

        source_job_id = data.get('source_job_id')
        if job_type == 'health_check' and not source_job_id:
            return False, 'source_job_id is required for health checks'

        compression = data.get('compression')
        encryption = data.get('encryption', 'none') # 'none', 'software', or 'hardware'
        encryption_password = data.get('encryption_password')

        if not compression:
            compression = 'zstd' if data.get('compress') else 'none'
        
        tapes_list = data.get('tapes', [])
        if tapes_list:
            tapes_ok, tape_err = validate_data_tape_eligibility(tapes_list, db=self.db, operation=job_type)
            if not tapes_ok:
                return False, tape_err

        drive = int(data.get('drive', 0) or 0)
        drive_count = int(self.db.get_setting('drive_count', 1))
        
        if drive < 0 or drive >= drive_count:
            return False, f'Invalid drive selection: {drive}'

        # F12: Mandatory Preflight for First Run
        # If no previous job with this name exists, or if specifically requested
        previous_jobs = self.db.get_jobs_by_name(data['name'], limit=1)
        is_first_run = len(previous_jobs) == 0
        
        if is_first_run and not data.get('preflight_passed'):
             return False, 'Mandatory preflight required for first-time job execution.'

        from backend.archival_policy import resolve_job_archival_policy, normalize_archival_policy

        verify_enabled = self.db.get_bool_setting('verification_enabled', True)
        try:
            requested_norm = normalize_archival_policy(data.get('archival_policy'))
            archival_policy = resolve_job_archival_policy(
                job_type,
                data.get('archival_policy'),
                verify_enabled=verify_enabled,
                confirm_archive_delete=data.get('confirm_archive_delete'),
                require_confirmation=(requested_norm == 'delete_source' or data.get('confirm_archive_delete') is not None),
            )
        except ValueError as policy_err:
            return False, str(policy_err)

        from backend.utils.bandwidth import validate_bandwidth_limit_mibps
        try:
            bandwidth_limit_mibps = validate_bandwidth_limit_mibps(data.get('bandwidth_limit_mibps'))
        except ValueError as bw_err:
            return False, str(bw_err)

        from backend.utils.glob_filter import validate_glob_patterns
        try:
            include_patterns = validate_glob_patterns(data.get('include_patterns'))
            exclude_patterns = validate_glob_patterns(data.get('exclude_patterns'))
        except ValueError as pat_err:
            return False, str(pat_err)

        library_id = str(data.get('library_id') or 'default').strip() or 'default'

        # Persistence
        job_id = self.db.create_job(
            name=data['name'],
            source_id=source_id,
            tapes=data.get('tapes', []),
            verify=True if archival_policy == 'delete_source' else verify_enabled,
            duplicate=data.get('duplicate', False),
            scheduled_time=data.get('scheduled_time'),
            drive=drive,
            job_type=job_type,
            source_job_id=source_job_id,
            compression=compression,
            encryption=encryption,
            backup_mode=backup_mode,
            archival_policy=archival_policy,
            pre_job_hook=data.get('pre_job_hook'),
            post_job_hook=data.get('post_job_hook'),
            source_path=source_path,
            bandwidth_limit_mibps=bandwidth_limit_mibps,
            library_id=library_id,
            include_patterns=include_patterns or None,
            exclude_patterns=exclude_patterns or None,
        )
        
        # Start if not scheduled
        if not data.get('scheduled_time'):
            if job_type == 'health_check':
                threading.Thread(
                    target=self.backup_engine.run_health_check, 
                    args=(job_id, source_job_id), 
                    daemon=True
                ).start()
            else:
                threading.Thread(
                    target=self.backup_engine.start_backup_job, 
                    args=(job_id, encryption_password), 
                    daemon=True
                ).start()
        
        return True, job_id

    def cancel_job(self, job_id: int) -> bool:
        job = self.db.get_job(job_id)
        if not job:
            return False
            
        if job.get("job_type") in ("library_load", "library_unload", "library_force_unload", "tape_wipe", "tape_move", "diagnostics_run"):
            flag = self._internal_job_cancel_flags.get(job_id)
            if flag:
                flag.set()
            self.mark_internal_job_cancel_requested(job_id, f"Job #{job_id} cancellation requested; waiting for safe stop")
        else:
            self.backup_engine.cancel_job(job_id)
            
        return True

    def create_internal_job(self, name: str, job_type: str, tapes: List, drive: int = 0, initial_status: str = "queued", total_files: int = None, total_size: int = None) -> int:
        job_id = self.db.create_job(
            name=name,
            source_id=None,
            tapes=tapes,
            verify=False,
            duplicate=False,
            scheduled_time=None,
            drive=drive,
            job_type=job_type,
        )
        status_message = f"{name} queued" if initial_status == "queued" else f"{name} started"
        self.db.update_job_status(job_id, initial_status, status_message)
        self.add_job_log(job_id, "info", status_message)
        self.set_job_progress(job_id, "queued", status_message)
        
        if total_files is not None or total_size is not None:
            info = {}
            if total_files is not None:
                info["total_files"] = total_files
            if total_size is not None:
                info["total_size"] = total_size
            self.db.update_job_info(job_id, info)
            
        self._internal_job_cancel_flags[job_id] = threading.Event()
        return job_id

    def is_internal_job_cancelled(self, job_id: int) -> bool:
        flag = self._internal_job_cancel_flags.get(job_id)
        return bool(flag and flag.is_set())

    def mark_internal_job_cancelled(self, job_id: int, message: str) -> None:
        self.db.update_job_status(job_id, "cancelled", message)
        self.add_job_log(job_id, "warning", message)

    def mark_internal_job_cancel_requested(self, job_id: int, message: str) -> None:
        self.db.update_job_status(job_id, "cancel_requested", message)
        self.set_job_progress(job_id, "cancel_requested", message, level="warning")

    def add_job_log(self, job_id: int, level: str, message: str, details: str = None) -> None:
        try:
            self.db.add_job_log(job_id, level, message, details)
        except Exception:
            pass

    def update_job_with_log(self, job_id: int, status: str, message: str, level: str = 'info') -> None:
        self.db.update_job_status(job_id, status, message)
        self.add_job_log(job_id, level, message)

    def set_job_progress(self, job_id: int, state: str, message: str = None, level: str = "info") -> None:
        info = {"progress_state": state}
        if message:
            info["progress_message"] = message
        self.db.update_job_info(job_id, info)
        if message:
            self.add_job_log(job_id, level, message)

    def update_job_progress_message(self, job_id: int, message: str) -> None:
        self.db.update_job_info(job_id, {"progress_message": message})

    def cleanup_job_flag(self, job_id: int):
        self._internal_job_cancel_flags.pop(job_id, None)

    def run_preflight(self, data: Dict) -> Dict:
        return self.preflight_checker.run_all(data)

    @staticmethod
    def _walk_local_directory(
        root_path: str,
        scan_mode: str,
        scan_limit_value: Optional[int],
        method: str,
        include_patterns: Optional[List[str]] = None,
        exclude_patterns: Optional[List[str]] = None,
    ) -> Dict:
        """Walk a local or mounted POSIX directory using lstat, skipping symlinks/non-regular files."""
        import stat
        from backend.utils.glob_filter import should_include_path
        file_count = 0
        dir_count = 0
        total_size = 0
        sample_paths: List[str] = []
        warnings: List[str] = []
        partial = False
        start_time = time.monotonic()

        for root, dirs, files in os.walk(root_path, followlinks=False, onerror=lambda err: warnings.append(str(err))):
            dirs[:] = [d for d in dirs if d != QUARANTINE_DIR_NAME]
            dir_count += len(dirs)
            for fname in files:
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, root_path).replace('\\', '/')
                if (include_patterns or exclude_patterns) and not should_include_path(rel_path, include_patterns, exclude_patterns):
                    continue
                try:
                    st = os.lstat(full_path)
                except OSError as exc:
                    warnings.append(f"Skipping unreadable entry {full_path}: {exc}")
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                file_count += 1
                total_size += st.st_size
                if len(sample_paths) < 10:
                    sample_paths.append(rel_path)
                if scan_limit_value and file_count >= scan_limit_value:
                    partial = True
                    break
            if partial:
                break

        duration_ms = int((time.monotonic() - start_time) * 1000)
        return {
            'file_count': file_count,
            'total_size': total_size,
            'duration_ms': duration_ms,
            'sample_paths': sample_paths,
            'method': method,
            'dir_count': dir_count,
            'warnings': warnings,
            'partial': partial,
            'scan_mode': scan_mode,
        }

    def _enumerate_dry_run_source(
        self,
        source_type: str,
        source_path: str,
        source: Optional[Dict],
        username: str,
        password: str,
        domain: str,
        scan_mode: str,
        scan_limit_value: Optional[int],
    ) -> Tuple[bool, Any]:
        stype = (source_type or 'smb').strip().lower()
        if stype == 'smb':
            if not self.smb_client:
                return False, {"code": "service_unavailable", "message": "SMB client unavailable"}
            if not source_path:
                return False, {"code": "source_required", "message": "Source path required"}
            return True, self.smb_client.scan_directory(
                source_path, username, password, domain,
                scan_mode=scan_mode, max_files=scan_limit_value
            )

        if stype == 'local':
            from backend.utils.validation import validate_local_path
            valid, error = validate_local_path(source_path)
            if not valid:
                return False, {"code": "invalid_source", "message": error or "Invalid local path"}
            if not source_path or not os.path.exists(source_path):
                return False, {"code": "invalid_path", "message": f"Local path '{source_path}' does not exist"}
            try:
                return True, self._walk_local_directory(source_path, scan_mode, scan_limit_value, 'local_scan')
            except Exception as exc:
                return False, {"code": "scan_failed", "message": f"Local scan failed: {exc}"}

        if stype == 'nfs':
            from backend.sources.nfs_source import NFSSource
            nfs_server = (source or {}).get('nfs_server') or ''
            nfs_export = (source or {}).get('nfs_export') or ''
            if not nfs_server or not nfs_export:
                return False, {"code": "source_incomplete", "message": "NFS source missing server or export path"}
            ok, mount_result = NFSSource.mount(nfs_server, nfs_export)
            if not ok:
                return False, {"code": "mount_failed", "message": f"NFS mount failed: {mount_result}"}
            mount_point = mount_result
            scan_result: Optional[Dict] = None
            scan_error: Optional[str] = None
            try:
                scan_result = self._walk_local_directory(mount_point, scan_mode, scan_limit_value, 'nfs_scan')
            except Exception as exc:
                scan_error = f"NFS scan failed: {exc}"
            finally:
                try:
                    unmount_res = NFSSource.unmount(mount_point)
                    if isinstance(unmount_res, tuple) and not unmount_res[0]:
                        msg = f"NFS unmount warning for {mount_point}: {unmount_res[1]}"
                        if scan_result is not None:
                            scan_result.setdefault('warnings', []).append(msg)
                        else:
                            scan_error = f"{scan_error}; {msg}" if scan_error else msg
                except Exception as unmount_exc:
                    msg = f"NFS unmount warning for {mount_point}: {unmount_exc}"
                    if scan_result is not None:
                        scan_result.setdefault('warnings', []).append(msg)
                    else:
                        scan_error = f"{scan_error}; {msg}" if scan_error else msg
            if scan_error is not None:
                return False, {"code": "scan_failed", "message": scan_error}
            return True, scan_result

        if stype in ('ssh', 'rsync'):
            from backend.sources.ssh_source import SSHSource
            from backend.sources.rsync_source import RsyncSource
            norm = RsyncSource.normalize_config(source or {'source_path': source_path})
            if not norm['host'] or not norm['user']:
                return False, {"code": "source_incomplete", "message": "SSH/Rsync source missing host or username"}
            try:
                with SSHSource.build_verified_known_hosts_file(self.db, norm['host'], norm['port']) as kh_path:
                    stats = RsyncSource.dry_run_sync(norm['host'], norm['user'], norm['path'] or source_path, norm['port'], known_hosts_path=kh_path)
                return True, {
                    'file_count': stats.get('file_count', 0),
                    'total_size': stats.get('total_size', 0),
                    'duration_ms': stats.get('duration_ms', 0),
                    'sample_paths': [],
                    'method': f'{stype}_scan',
                    'dir_count': 0,
                    'warnings': [],
                    'partial': False,
                    'scan_mode': scan_mode,
                }
            except Exception as exc:
                return False, {"code": "scan_failed", "message": str(exc)}

        if stype in ('s3', 'b2'):
            from backend.sources.rclone_source import RcloneSource
            cfg = dict((source or {}).get('config_secret') or {})
            if (source or {}).get('s3_bucket') and not cfg.get('bucket'):
                cfg['bucket'] = source['s3_bucket']
            if (source or {}).get('s3_region') and not cfg.get('region'):
                cfg['region'] = source['s3_region']
            try:
                entries = RcloneSource.list_files_with_config(stype, cfg, source_path or '')
                total = sum(int(e.get('size', 0) or 0) for e in entries)
                return True, {
                    'file_count': len(entries),
                    'total_size': total,
                    'duration_ms': 0,
                    'sample_paths': [e['path'] for e in entries[:10]],
                    'method': f'{stype}_rclone_scan',
                    'dir_count': 0,
                    'warnings': [],
                    'partial': False,
                    'scan_mode': scan_mode,
                }
            except Exception as exc:
                return False, {"code": "scan_failed", "message": str(exc)}

        return False, {"code": "unsupported_source", "message": f"Source type '{stype}' is not supported for dry run"}

    def dry_run(self, data: Dict) -> Tuple[bool, Any]:
        """Perform a dry-run to estimate job requirements."""
        source_id = str(data.get('source_id') or '').strip()
        smb_path = str(data.get('source_path') or data.get('smb_path') or data.get('share_path') or '').strip()
        username = data.get('username', '')
        password = data.get('password', '')
        domain = data.get('domain', '')
        scan_mode = str(data.get('scan_mode') or 'quick').strip().lower()
        scan_limit = data.get('scan_limit')
        source = None
        
        source_type = data.get('source_type', 'smb')
        if source_id:
            source = self.source_manager.get_source(source_id, include_password=True)
            if source:
                source_type = source.get('source_type') or 'smb'
                smb_path = source.get('source_path', smb_path)
                username = source.get('username', username)
                password = source.get('password', password)
                domain = source.get('domain', domain)
                if source_type in ('smb', 'local') and not smb_path:
                    return False, {"code": "source_incomplete", "message": "Selected source has no path configured"}
            else:
                return False, {"code": "source_not_found", "message": f"Source '{source_id}' not found"}
        else:
            if smb_path.startswith('//browser/'):
                source_type = 'local'
                smb_path = smb_path.replace('//browser/', '', 1)
            elif smb_path.startswith('//'):
                source_type = 'smb'
            elif smb_path:
                source_type = 'local'

        if source_type == 'smb' and not source_id and not username and not password:
            return False, {"code": "source_required", "message": "Source authentication is required for SMB dry run"}

        scan_limit_value = None
        if scan_limit is not None:
            try:
                scan_limit_value = max(1, int(scan_limit))
            except (TypeError, ValueError):
                return False, {"code": "invalid_request", "message": "scan_limit must be a positive integer"}

        enum_ok, scan_result = self._enumerate_dry_run_source(
            source_type=source_type,
            source_path=smb_path,
            source=source,
            username=username,
            password=password,
            domain=domain,
            scan_mode=scan_mode,
            scan_limit_value=scan_limit_value,
        )
        if not enum_ok:
            return False, scan_result

        try:
            result = {
                'smb_path': smb_path,
                'timestamp': now_utc_iso(),
                'estimates': {},
                'enumeration': {
                    'files': scan_result.get('file_count', 0),
                    'bytes': scan_result.get('total_size', 0),
                    'duration_ms': scan_result.get('duration_ms', 0),
                    'sample_paths': scan_result.get('sample_paths', []),
                    'method': scan_result.get('method', 'find'),
                    'dir_count': scan_result.get('dir_count', 0),
                    'warnings': scan_result.get('warnings', []),
                    'partial': scan_result.get('partial', False),
                    'scan_mode': scan_result.get('scan_mode', scan_mode),
                }
            }
            
            total_size = result['enumeration']['bytes']
            result['estimates']['total_files'] = result['enumeration']['files']
            result['estimates']['total_size'] = total_size
            result['estimates']['total_bytes'] = total_size
            result['estimates']['total_size_formatted'] = format_bytes(total_size)
            
            available_tapes = self.db.get_available_tapes()
            generation_capacities = {
                'LTO-5': 1.5 * 1024**4, 'LTO-6': 2.5 * 1024**4, 'LTO-7': 6.0 * 1024**4,
                'LTO-8': 12.0 * 1024**4, 'LTO-9': 18.0 * 1024**4, 'LTO-10': 36.0 * 1024**4,
            }
            
            known_gens = [
                tape.get('generation')
                for tape in available_tapes
                if tape.get('generation') in generation_capacities
            ]
            if known_gens:
                detected_generation = min(known_gens, key=lambda g: generation_capacities[g])
                tape_capacity = generation_capacities[detected_generation]
            else:
                detected_generation = 'LTO-6'
                tape_capacity = generation_capacities['LTO-6']
            
            result['estimates']['detected_generation'] = detected_generation
            compressed_capacity = tape_capacity * 2.5
            result['estimates']['tapes_needed_native'] = max(1, int(total_size / tape_capacity) + 1)
            result['estimates']['tapes_needed_compressed'] = max(1, int(total_size / compressed_capacity) + 1)
            
            generation_speeds = {
                'LTO-5': 140 * 1024**2, 'LTO-6': 160 * 1024**2, 'LTO-7': 300 * 1024**2,
                'LTO-8': 360 * 1024**2, 'LTO-9': 400 * 1024**2, 'LTO-10': 400 * 1024**2,
            }
            write_speed = generation_speeds.get(detected_generation, 160 * 1024**2)
            estimated_seconds = total_size / write_speed if total_size > 0 else 0
            result['estimates']['duration_seconds'] = int(estimated_seconds)
            result['estimates']['duration_formatted'] = format_duration(estimated_seconds)
            result['estimates']['available_tapes'] = len(available_tapes)
            result['estimates']['sufficient_tapes'] = len(available_tapes) >= result['estimates']['tapes_needed_compressed']
            
            # F8: Spanning Forecast
            spanning = []
            remaining_bytes = total_size
            tape_idx = 0
            while remaining_bytes > 0:
                tape_label = f"Tape {chr(65 + tape_idx)}" if tape_idx < 26 else f"Tape {tape_idx}"
                current_tape_capacity = compressed_capacity
                
                # If we have actual tapes, use their specific capacity if possible
                if tape_idx < len(available_tapes):
                    tape_obj = available_tapes[tape_idx]
                    native_cap = tape_obj.get('capacity_bytes', tape_capacity)
                    current_tape_capacity = native_cap * 2.5 # Assuming 2.5:1 compression
                
                used_in_this_tape = min(remaining_bytes, current_tape_capacity)
                pct = (used_in_this_tape / current_tape_capacity) * 100
                
                spanning.append({
                    'label': tape_label,
                    'projected_usage_bytes': int(used_in_this_tape),
                    'projected_usage_percent': round(pct, 1),
                    'capacity_bytes': int(current_tape_capacity),
                    'is_estimate': True,
                    'warning': 'Final may vary based on compression/encryption'
                })
                
                remaining_bytes -= used_in_this_tape
                tape_idx += 1
                if tape_idx > 50: # Safety break
                    break
            
            result['estimates']['spanning'] = spanning
            
            result['warnings'] = list(result['enumeration'].get('warnings') or [])
            if not result['estimates']['sufficient_tapes']:
                result['warnings'].append(f"Insufficient tapes: need {result['estimates']['tapes_needed_compressed']}, have {len(available_tapes)}")
            if total_size > 10 * 1024**4:
                result['warnings'].append("Large backup - consider running during maintenance window")

            return True, result

        except SMBScanError as exc:
            return False, {"code": exc.code, "message": exc.message, "detail": exc.detail}
        except Exception as e:
            return False, {"code": "dry_run_failed", "message": str(e)}
