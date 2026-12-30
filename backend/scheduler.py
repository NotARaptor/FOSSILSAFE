#!/usr/bin/env python3
"""
FossilSafe Backup Scheduler
Handles scheduled backup jobs using APScheduler.
"""

import logging
import threading
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.jobstores.base import JobLookupError
from apscheduler.jobstores.base import JobLookupError
import json
import json

logger = logging.getLogger(__name__)


class BackupScheduler:
    """
    Manages scheduled backup jobs.
    Supports cron-style schedules and interval-based schedules.
    """
    
    def __init__(self, db, backup_engine, verification_service=None):
        self.db = db
        self.backup_engine = backup_engine
        self.verification_service = verification_service
        
        self.scheduler = BackgroundScheduler(
            timezone=timezone.utc,
            job_defaults={
                'coalesce': True,  # Combine missed runs
                'max_instances': 1,  # Only one instance per job
                'misfire_grace_time': 3600  # 1 hour grace period
            }
        )
        
        self._lock = threading.Lock()
        self._execution_lock = threading.Lock()
        self._stop_lock = threading.Lock()
        self._stopped = False
        self._loaded_schedules: Dict[int, str] = {}  # schedule_id -> apscheduler_job_id

    @staticmethod
    def validate_cron_expression(expression: str) -> tuple:
        """
        Validate a 5- or 6-field cron expression.
        Returns (valid, error_message).
        """
        parts = str(expression or '').strip().split()
        if len(parts) not in (5, 6):
            return False, f"Cron expression must have 5 or 6 fields, got {len(parts)}"

        if len(parts) == 5:
            field_names = ['minute', 'hour', 'day', 'month', 'day_of_week']
            field_ranges = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]
        else:
            field_names = ['second', 'minute', 'hour', 'day', 'month', 'day_of_week']
            field_ranges = [(0, 59), (0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]

        for part, name, (min_val, max_val) in zip(parts, field_names, field_ranges):
            if part == '*' or part.startswith('*/'):
                continue
            for segment in part.replace('-', ',').split(','):
                if not segment:
                    continue
                try:
                    val = int(segment)
                    if val < min_val or val > max_val:
                        return False, f"Invalid {name}: {val} (must be {min_val}-{max_val})"
                except ValueError:
                    pass

        try:
            trigger = BackupScheduler._build_cron_trigger(expression)
            if not trigger:
                return False, "Unsupported cron expression"
        except Exception as e:
            return False, f"Invalid cron expression: {e}"

        return True, None

    def start(self):
        """Start the scheduler if not already running."""
        with self._stop_lock:
            if self._stopped:
                self._stopped = False
            if not self.scheduler.running:
                self.scheduler.start()
                logger.info("BackupScheduler started")
                self._load_schedules()
                self._schedule_system_tasks()

    def stop(self):
        """Stop the scheduler gracefully. Idempotent."""
        with self._stop_lock:
            if self._stopped:
                return
            self._stopped = True
            if self.scheduler.running:
                try:
                    self.scheduler.shutdown(wait=False)
                    logger.info("BackupScheduler stopped")
                except Exception as e:
                    logger.warning(f"Error during scheduler shutdown: {e}")

    def is_running(self) -> bool:
        """Check if the scheduler is running."""
        with self._stop_lock:
            return not self._stopped and self.scheduler.running

    def _load_schedules(self):
        """Load schedules from database into APScheduler."""
        with self._lock:
            schedules = self.db.get_schedules()
            for schedule in schedules:
                if schedule.get('enabled'):
                    self._add_schedule_job(schedule)

    def reload_schedules(self):
        """Synchronize APScheduler jobs with enabled schedules in the database."""
        with self._lock:
            for job_id in list(self._loaded_schedules.values()):
                try:
                    self.scheduler.remove_job(job_id)
                except JobLookupError:
                    pass
                except Exception:
                    pass
            self._loaded_schedules.clear()
            schedules = self.db.get_schedules()
            for schedule in schedules:
                if schedule.get('enabled'):
                    self._add_schedule_job(schedule)

    def _add_schedule_job(self, schedule):
        """Add a single schedule to APScheduler."""
        schedule_id = schedule.get('id')
        cron_expr = schedule.get('cron') or schedule.get('cron_expression')
        if not cron_expr:
            return
        
        valid, error = self.validate_cron_expression(cron_expr)
        if not valid:
            logger.warning(f"Invalid cron expression for schedule {schedule_id}: {error}")
            return
        
        parts = cron_expr.strip().split()
        try:
            trigger = self._build_cron_trigger(cron_expr)
            if not trigger:
                raise ValueError(f"Unsupported cron format: {cron_expr}")
            job_id = f"schedule_{schedule_id}"
            self.scheduler.add_job(
                self._execute_scheduled_backup,
                trigger,
                args=[schedule_id],
                id=job_id,
                replace_existing=True
            )
            self._loaded_schedules[schedule_id] = job_id
            logger.info(f"Loaded schedule {schedule_id} with job {job_id}")
        except Exception as e:
            logger.error(f"Failed to add schedule {schedule_id}: {e}")

    @staticmethod
    def _build_cron_trigger(cron_expr: str) -> Optional[CronTrigger]:
        """Build a UTC CronTrigger from a 5- or 6-field cron expression."""
        parts = str(cron_expr or '').strip().split()
        if len(parts) == 5:
            return CronTrigger(
                minute=parts[0],
                hour=parts[1],
                day=parts[2],
                month=parts[3],
                day_of_week=parts[4],
                timezone=timezone.utc,
            )
        if len(parts) == 6:
            return CronTrigger(
                second=parts[0],
                minute=parts[1],
                hour=parts[2],
                day=parts[3],
                month=parts[4],
                day_of_week=parts[5],
                timezone=timezone.utc,
            )
        return None

    @staticmethod
    def compute_next_run_for_cron(cron_expr: str) -> Optional[datetime]:
        """Compute next UTC trigger time directly from a 5- or 6-field cron expression."""
        try:
            trigger = BackupScheduler._build_cron_trigger(cron_expr)
            if not trigger:
                return None
            return trigger.get_next_fire_time(None, datetime.now(timezone.utc))
        except Exception:
            return None

    def _execute_scheduled_backup(self, schedule_id: int):
        """Execute a scheduled job (backup or verification)"""
        logger.info(f"Executing scheduled job {schedule_id}")
        
        try:
            # Get schedule details
            schedule = self.db.get_schedule(schedule_id)
            if not schedule:
                logger.error(f"Schedule {schedule_id} not found")
                return
            
            if not schedule.get('enabled', False):
                logger.info(f"Schedule {schedule_id} is disabled, skipping")
                return

            schedule_type = schedule.get('schedule_type', 'backup')

            # Parse tapes list
            tapes = schedule.get('tapes', [])
            if isinstance(tapes, str):
                tapes = json.loads(tapes)
            from backend.utils.validation import validate_data_tape_eligibility
            ok, reason = validate_data_tape_eligibility(tapes, self.db, schedule_type)
            if not ok:
                logger.error("Blocked schedule %s: %s", schedule_id, reason)
                return

            if schedule_type == 'verification':
                if not self.verification_service:
                    logger.error("Verification service not available")
                    return

                with self._execution_lock:
                    active_jobs = self.db.get_active_jobs()
                    for job in active_jobs:
                        if job.get('schedule_id') == schedule_id:
                            logger.warning(f"Job for schedule {schedule_id} already running, skipping")
                            return

                    job_name = f"Verify: {schedule.get('name', schedule_id)}"
                    job_id = self.db.create_job(
                        name=job_name,
                        job_type='verification',
                        tapes=tapes,
                        schedule_id=schedule_id,
                        verify=True # Explicitly verifying
                    )
                    self.db.update_schedule_last_run(schedule_id)

                logger.info(f"Starting scheduled verification job {job_id}")
                self.verification_service.start_verification_job(tapes, job_id)
                return

            # Default: Backup Job
            job_name = f"Scheduled: {schedule.get('name', schedule_id)}"
            source_id = schedule.get('source_id')
            if not source_id:
                logger.error(f"Schedule {schedule_id} missing source_id")
                return

            drive = schedule.get('drive', 0)
            target_drive = -1 if drive == -1 else drive
            verify_setting = schedule.get('verify')
            verify_enabled = (
                self.db.get_bool_setting('verification_enabled', True)
                if verify_setting is None else bool(verify_setting)
            )

            with self._execution_lock:
                active_jobs = self.db.get_active_jobs()
                for job in active_jobs:
                    if job.get('schedule_id') == schedule_id:
                        logger.warning(f"Job for schedule {schedule_id} already running, skipping")
                        return

                sched_job_type = (schedule.get('job_type') or schedule.get('schedule_type') or 'backup').strip().lower()
                if sched_job_type not in ('backup', 'archive'):
                    sched_job_type = 'backup'
                # Upgraded/legacy archive rows without explicit confirm+delete_source policy stay non-destructive ('none')
                raw_sched_policy = (schedule.get('archival_policy') or 'none').strip().lower()
                has_explicit_delete = (
                    sched_job_type == 'archive'
                    and raw_sched_policy in ('delete_source', 'delete_source_after_verify')
                    and bool(schedule.get('confirm_archive_delete'))
                )
                effective_policy = 'delete_source' if has_explicit_delete else 'none'
                effective_verify = True if effective_policy == 'delete_source' else verify_enabled
                job_id = self.db.create_job(
                    name=job_name,
                    job_type=sched_job_type,
                    source_id=source_id,
                    tapes=tapes,
                    verify=effective_verify,
                    duplicate=schedule.get('duplicate', False),
                    schedule_id=schedule_id,
                    drive=target_drive,
                    compression=schedule.get('compression', 'none'),
                    encryption=schedule.get('encryption', 'none'),
                    backup_mode=schedule.get('backup_mode', 'full'),
                    archival_policy=effective_policy,
                    bandwidth_limit_mibps=schedule.get('bandwidth_limit_mibps'),
                )
                self.db.update_schedule_last_run(schedule_id)
            
            # Run preflight check
            job = self.db.get_job(job_id)
            success, issues = self.backup_engine.preflight_check(job)
            if not success:
                reason = ', '.join(issues)
                logger.error(f"Preflight check failed for schedule {schedule_id}: {issues}")
                self.db.log_entry('error', 'schedule',
                    f"Scheduled backup {schedule_id} failed preflight: {reason}")
                self.db.update_job_status(job_id, 'failed', message=f"Preflight failed: {reason}", error=reason)
                return
            
            logger.info(f"Starting scheduled job {job_id} for schedule {schedule_id}")
            
            # Start in separate thread
            import threading
            threading.Thread(
                target=self.backup_engine.start_backup_job, 
                args=(job_id,),
                daemon=True
            ).start()
            
        except Exception as e:
            logger.exception(f"Failed to execute scheduled backup {schedule_id}")
            self.db.log_entry('error', 'schedule',
                f"Scheduled backup {schedule_id} failed: {e}")
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()
    
    def get_next_run(self, schedule_id: int) -> Optional[datetime]:
        """Get the next scheduled run time for a schedule"""
        with self._lock:
            if schedule_id in self._loaded_schedules:
                try:
                    job = self.scheduler.get_job(self._loaded_schedules[schedule_id])
                    if job and job.next_run_time:
                        return job.next_run_time
                except Exception:
                    pass

        schedule = self.db.get_schedule(schedule_id)
        if schedule and schedule.get('enabled', True):
            return self.compute_next_run_for_cron(schedule.get('cron', ''))
        return None

    def get_next_scheduled(self) -> Optional[dict]:
        """Get the next scheduled job across all schedules."""
        next_job = None
        next_time = None

        with self._lock:
            for schedule_id, job_id in self._loaded_schedules.items():
                try:
                    job = self.scheduler.get_job(job_id)
                    if not job or not job.next_run_time:
                        continue
                    if next_time is None or job.next_run_time < next_time:
                        next_time = job.next_run_time
                        next_job = self.db.get_schedule(schedule_id)
                except Exception:
                    continue

        if not next_job:
            return None

        return {
            'id': next_job.get('id'),
            'name': next_job.get('name'),
            'next_run': next_time.isoformat() if next_time else None
        }
    
    def get_all_schedules_status(self) -> List[dict]:
        """Get status of all schedules"""
        schedules = self.db.get_schedules()
        result = []
        
        for schedule in schedules:
            schedule_id = schedule.get('id')
            status = {
                **schedule,
                'loaded': schedule_id in self._loaded_schedules,
                'next_run': None
            }
            
            next_run = self.get_next_run(schedule_id)
            if next_run:
                status['next_run'] = next_run.isoformat()
            
            result.append(status)
        
        return result
    
    def run_now(self, schedule_id: int) -> bool:
        """Run a schedule immediately"""
        try:
            self._execute_scheduled_backup(schedule_id)
            return True
        except Exception as e:
            logger.error(f"Failed to run schedule {schedule_id}: {e}")
            return False

    def _schedule_system_tasks(self):
        """Schedule periodic system tasks like catalog sync, one-shot job dispatch, and retention pruning."""
        interval_hours = int(self.db.get_setting('catalog_sync_interval_hours', 24)) if hasattr(self.db, 'get_setting') else 24
        if interval_hours > 0:
            logger.info(f"Scheduling periodic catalog sync every {interval_hours} hours")
            self.scheduler.add_job(
                self._execute_catalog_sync,
                'interval',
                hours=interval_hours,
                id='system_catalog_sync',
                replace_existing=True
            )
        self.scheduler.add_job(
            self._execute_due_scheduled_jobs,
            'interval',
            seconds=60,
            id='system_oneshot_dispatch',
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._execute_retention_pruning,
            'interval',
            hours=24,
            id='system_retention_pruning',
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._execute_gfs_retention_check,
            'interval',
            hours=24,
            id='system_gfs_retention',
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._execute_age_based_auto_verify,
            'interval',
            hours=24,
            id='system_age_auto_verify',
            replace_existing=True,
        )
        self.scheduler.add_job(
            self._execute_weekly_digest,
            'interval',
            days=7,
            id='system_weekly_digest',
            replace_existing=True,
        )

    def _execute_due_scheduled_jobs(self):
        """Poll and start one-shot jobs whose scheduled_time has arrived."""
        try:
            now_iso = datetime.now(timezone.utc).isoformat()
            pending_jobs = self.db.get_all_jobs(limit=200) if hasattr(self.db, 'get_all_jobs') else []
            for job in pending_jobs:
                sched_time = job.get('scheduled_time')
                if not sched_time or job.get('status') not in ('pending', 'queued', 'scheduled'):
                    continue
                try:
                    raw_ts = str(sched_time).strip()
                    if raw_ts.endswith('Z'):
                        raw_ts = raw_ts[:-1] + '+00:00'
                    due_dt = datetime.fromisoformat(raw_ts)
                    if due_dt.tzinfo is None:
                        due_dt = due_dt.replace(tzinfo=timezone.utc)
                    if due_dt.astimezone(timezone.utc) > datetime.now(timezone.utc):
                        continue
                except (ValueError, TypeError):
                    continue
                jid = job.get('id')
                if jid is None:
                    continue
                self.db.update_job_info(jid, {'scheduled_time': None})
                self.db.update_job_status(jid, 'queued', message=f"Dispatched scheduled job (due {now_iso})")
                import threading
                threading.Thread(
                    target=self.backup_engine.start_backup_job,
                    args=(jid,),
                    daemon=True,
                ).start()
        except Exception as e:
            logger.exception(f"One-shot scheduled job dispatch error: {e}")
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()

    def _execute_retention_pruning(self):
        """Prune expired operational logs, alerts, diagnostic bundles, and temporary LTFS dumps."""
        try:
            retention_days = int(self.db.get_setting('log_retention_days', 30)) if hasattr(self.db, 'get_setting') else 30
            if hasattr(self.db, 'prune_operational_data'):
                pruned = self.db.prune_operational_data(retention_days=retention_days)
                if pruned:
                    logger.info(f"Retention pruning removed {pruned} expired record(s)")
        except Exception as e:
            logger.warning(f"Retention pruning error: {e}")
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()

    def _execute_catalog_sync(self):
        """Execute periodic catalog sync to cloud."""
        from backend.external_catalog_backup import ExternalCatalogBackup
        from backend.tape_controller import TapeLibraryController
        
        logger.info("Starting periodic catalog sync")
        try:
            # We don't need a tape for this sync
            # Tape controller is still required for instance initialization usually
            # but sync_without_tape doesn't use it.
            # Passing None or a mock if needed, but ExternalCatalogBackup uses it in __init__
            
            # Find a tape controller if available, otherwise use a dummy
            tape_controller = self.backup_engine.tape_controller
            
            backup_service = ExternalCatalogBackup(self.db, tape_controller)
            success, message, results = backup_service.sync_without_tape()
            
            if success:
                logger.info(f"Periodic catalog sync complete: {message} ({', '.join(results)})")
                self.db.log_entry('info', 'system', f"Periodic catalog sync complete: {', '.join(results)}")
            else:
                logger.error(f"Periodic catalog sync failed: {message}")
                self.db.log_entry('error', 'system', f"Periodic catalog sync failed: {message}")
                
        except Exception as e:
            logger.exception("Failed in periodic catalog sync")
            self.db.log_entry('error', 'system', f"Periodic catalog sync error: {e}")
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()

    def _execute_gfs_retention_check(self):
        """Non-destructively evaluate GFS retention when rolling_backup_enabled is true."""
        try:
            if not self.db.get_bool_setting('rolling_backup_enabled', False):
                return
            from backend.rolling_backup import RollingBackupEngine
            res = RollingBackupEngine(self.db).evaluate_retention(apply=True)
            if res.get('transitioned_to_reclaimable'):
                logger.info(
                    "GFS retention marked %d tape(s) reclaimable: %s",
                    len(res['transitioned_to_reclaimable']),
                    ", ".join(res['transitioned_to_reclaimable']),
                )
        except Exception as exc:
            logger.warning("GFS retention check error: %s", exc)
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()

    def _select_tapes_due_for_verification(self, max_age_days: int) -> List[str]:
        """Return barcodes whose last_verified_at is missing or older than max_age_days."""
        from datetime import timedelta
        if max_age_days <= 0:
            return []
        cutoff = datetime.now(timezone.utc) - timedelta(days=max_age_days)
        due: List[str] = []
        for tape in self.db.get_tape_inventory() or []:
            if tape.get('is_cleaning_tape'):
                continue
            status = (tape.get('status') or '').lower()
            if status not in ('available', 'online', 'full'):
                continue
            if tape.get('reserved_by_job'):
                continue
            last_ver = tape.get('last_verified_at')
            if not last_ver:
                due.append(tape['barcode'])
                continue
            try:
                raw = str(last_ver).replace('Z', '+00:00')
                dt = datetime.fromisoformat(raw)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                if dt.astimezone(timezone.utc) <= cutoff:
                    due.append(tape['barcode'])
            except (TypeError, ValueError):
                due.append(tape['barcode'])
        return due

    def _execute_age_based_auto_verify(self):
        """Trigger periodic verification for tapes older than verify_max_age_days."""
        try:
            max_age = int(self.db.get_setting('verify_max_age_days', 0) or 0)
            if max_age <= 0 or not self.verification_service:
                return
            due = self._select_tapes_due_for_verification(max_age)
            if not due:
                return
            job_id = self.db.create_job(
                name=f"Auto-Verify ({len(due)} tape(s))",
                job_type='verification',
                tapes=due,
                verify=True,
            )
            self.verification_service.start_verification_job(due, job_id)
        except Exception as exc:
            logger.warning("Age-based auto-verify error: %s", exc)
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()

    def _execute_weekly_digest(self):
        """Send weekly summary digest notification when weekly_digest_enabled is true."""
        try:
            if not self.db.get_bool_setting('weekly_digest_enabled', False):
                return
            from backend.notifications.manager import build_weekly_digest, notification_manager
            digest = build_weekly_digest(self.db)
            notification_manager.send_notification('weekly_digest', digest)
        except Exception as exc:
            logger.warning("Weekly digest error: %s", exc)
        finally:
            if hasattr(self.db, 'release_connection'):
                self.db.release_connection()
