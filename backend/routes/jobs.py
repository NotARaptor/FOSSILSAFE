import io
import threading
from flask import Blueprint, current_app, request, jsonify, Response
from backend.utils.responses import success_response, error_response
from backend.auth import require_role
from backend.routes._deps import resolve_main_attr, resolve_runtime_dep
from backend.utils.validation import validate_data_tape_eligibility

jobs_bp = Blueprint('jobs', __name__)

@jobs_bp.route('/api/jobs', methods=['GET'])
@require_role('viewer')
def get_jobs():
    """List all jobs with pagination."""
    job_service = resolve_runtime_dep('job_service')
    if not job_service:
        return error_response("Job service unavailable", status_code=503)
        
    try:
        limit = max(1, min(int(request.args.get('limit', 100)), 500))
        offset = max(0, int(request.args.get('offset', 0)))
        raw_status = (request.args.get('status') or 'all').strip().lower()
        status_group = 'active' if raw_status in ('active', 'running') else ('history' if raw_status == 'history' else None)
        jobs = (
            job_service.get_jobs(limit=limit, offset=offset, status_group=status_group)
            if status_group is not None
            else job_service.get_jobs(limit=limit, offset=offset)
        )
        counts = job_service.get_job_counts() if hasattr(job_service, 'get_job_counts') else None
        if not isinstance(counts, dict):
            counts = {'active': 0, 'history': 0, 'all': len(jobs)}
        active_restores = 0
        restore_total = 0
        db = resolve_runtime_dep('db')
        if db and hasattr(db, 'get_restore_job_counts'):
            try:
                rc = db.get_restore_job_counts()
                active_restores = int(rc.get('active', 0))
                restore_total = int(rc.get('all', 0))
            except Exception:
                pass
        total = counts.get(status_group, counts.get('all', len(jobs))) if status_group else counts.get('all', len(jobs))
        return success_response(data={
            'jobs': jobs,
            'total': total,
            'counts': counts,
            'active_restores': active_restores,
            'restore_total': restore_total,
            'limit': limit,
            'offset': offset,
        })
    except Exception as e:
        return error_response(str(e))

@jobs_bp.route('/api/jobs/<int:job_id>', methods=['GET'])
@require_role('viewer')
def get_job(job_id: int):
    """Get details and logs for a specific job."""
    job_service = resolve_runtime_dep('job_service')
    if not job_service:
        return error_response("Job service unavailable", status_code=503)
        
    try:
        job = job_service.get_job(job_id)
        if not job:
            return error_response('Job not found', code="not_found", status_code=404)
        raw_log_limit = request.args.get('log_limit', 200)
        try:
            log_limit = max(1, min(int(raw_log_limit), 50000))
        except (TypeError, ValueError):
            log_limit = 200
        logs = job_service.get_job_logs(job_id, limit=log_limit)
        return success_response(data={'job': job, 'logs': logs})
    except Exception as e:
        return error_response(str(e))

@jobs_bp.route('/api/jobs', methods=['POST'])
@require_role('operator')
def create_job():
    """Create and start a new job."""
    job_service = resolve_runtime_dep('job_service')
    db = resolve_runtime_dep('db')
    log_error = resolve_main_attr('log_error')
    if not job_service:
        return error_response("Job service unavailable", status_code=503)
        
    try:
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        elif not isinstance(data, dict):
            return error_response("Request body must be a JSON object", status_code=400)
        ok, reason = validate_data_tape_eligibility(data.get("tapes", []), db, "job")
        if not ok:
            return error_response(reason, status_code=400)
        success, result = job_service.create_job(data)
        if not success:
            return error_response(result, status_code=400)
        return success_response(data={'job_id': result}, message="Job created successfully")
    except Exception as e:
        if log_error:
            log_error(f"Failed to create job: {e}", 'job')
        return error_response(str(e))

@jobs_bp.route('/api/jobs/<int:job_id>/cancel', methods=['POST'])
@require_role('operator')
def cancel_job(job_id: int):
    """Cancel a running job."""
    job_service = resolve_runtime_dep('job_service')
    if not job_service:
        return error_response("Job service unavailable", status_code=503)
        
    try:
        success = job_service.cancel_job(job_id)
        if not success:
            return error_response("Job not found or cannot be cancelled", status_code=404)
        return success_response(message="Cancellation requested")
    except Exception as e:
        return error_response(str(e))

@jobs_bp.route('/api/jobs/preflight', methods=['POST'])
@require_role('operator')
def run_preflight():
    """Run preflight checks for a potential job."""
    job_service = resolve_runtime_dep('job_service')
    db = resolve_runtime_dep('db')
    if not job_service:
        return error_response("Job service unavailable", status_code=503)
        
    try:
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        elif not isinstance(data, dict):
            return error_response("Request body must be a JSON object", status_code=400)
        ok, reason = validate_data_tape_eligibility(data.get("tapes", []), db, "job")
        if not ok:
            return error_response(reason, status_code=400)
        results = job_service.run_preflight(data)
        return success_response(data={'result': results})
    except Exception as e:
        return error_response(str(e))
@jobs_bp.route('/api/jobs/dryrun', methods=['POST'])
@require_role('operator')
def dry_run():
    """Perform a dry-run to estimate job requirements."""
    job_service = resolve_runtime_dep('job_service')
    db = resolve_runtime_dep('db')
    if not job_service:
        return error_response("Job service unavailable", status_code=503)
        
    try:
        data = request.get_json(silent=True)
        if data is None:
            data = {}
        elif not isinstance(data, dict):
            return error_response("Request body must be a JSON object", status_code=400)
        ok, reason = validate_data_tape_eligibility(data.get("tapes", []), db, "job")
        if not ok:
            return error_response(reason, status_code=400)
        success, result = job_service.dry_run(data)
        if not success:
            return error_response(result.get("message"), code=result.get("code"), detail=result.get("detail"), status_code=400)
        return success_response(data={'result': result})
    except Exception as e:
        return error_response(str(e))
@jobs_bp.route('/api/jobs/hooks', methods=['GET'])
@require_role('operator')
def list_hooks():
    """List available pre- and post-job hooks."""
    from backend.services.hook_service import hook_service
    pre_hooks = hook_service.list_hooks("pre")
    post_hooks = hook_service.list_hooks("post")
    return success_response(data={
        'pre': pre_hooks,
        'post': post_hooks
    })


@jobs_bp.route('/api/jobs/<int:job_id>/pause', methods=['POST'])
@require_role('operator')
def pause_job(job_id):
    """Pause a running job at next safe checkpoint"""
    db = resolve_runtime_dep('db')
    backup_engine = resolve_runtime_dep('backup_engine')
    log_info = resolve_main_attr('log_info')
    try:
        job = db.get_job(job_id)
        if not job:
            return error_response(message="Job not found", code="not_found", status_code=404)
        if job['status'] != 'running':
            return error_response(message="Job is not running", code="invalid_state", status_code=400)

        db.update_job_status(job_id, 'pausing')
        backup_engine.request_pause(job_id)
        log_info(f"Pause requested for job #{job_id}", 'job')
        return success_response(message="Pause requested")
    except Exception as e:
        return error_response(message=str(e))


@jobs_bp.route('/api/jobs/<int:job_id>/timeline')
@require_role('viewer')
def get_job_timeline(job_id):
    """Get detailed timeline for a job"""
    db = resolve_runtime_dep('db')
    try:
        job = db.get_job(job_id)
        if not job:
            return error_response('Job not found', code="not_found", status_code=404)

        timeline = db.get_job_timeline(job_id)
        return success_response(data={'timeline': timeline})
    except Exception as e:
        return error_response(str(e))


@jobs_bp.route('/api/jobs/interrupted')
@require_role('viewer')
def get_interrupted_jobs():
    """Get jobs that can be resumed"""
    checkpoint_manager = resolve_runtime_dep('checkpoint_manager')
    try:
        jobs = checkpoint_manager.get_interrupted_jobs()
        for job in jobs:
            can_resume, reason = checkpoint_manager.can_resume(job['id'])
            job['can_resume'] = can_resume
            job['resume_reason'] = reason
            checkpoint = checkpoint_manager.get_checkpoint(job['id'])
            if checkpoint:
                job['checkpoint'] = {
                    'files_completed': checkpoint.get('files_completed', 0),
                    'bytes_written': checkpoint.get('bytes_written', 0),
                    'timestamp': checkpoint.get('timestamp')
                }
        return jsonify({'success': True, 'jobs': jobs})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@jobs_bp.route('/api/jobs/<int:job_id>/checkpoint')
@require_role('viewer')
def get_job_checkpoint(job_id):
    """Get checkpoint for a specific job"""
    checkpoint_manager = resolve_runtime_dep('checkpoint_manager')
    try:
        checkpoint = checkpoint_manager.get_checkpoint(job_id)
        if not checkpoint:
            return jsonify({'success': False, 'error': 'No checkpoint found'}), 404
        return jsonify({'success': True, 'checkpoint': checkpoint})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@jobs_bp.route('/api/jobs/<int:job_id>/resume', methods=['POST'])
@require_role('operator')
def resume_interrupted_job(job_id):
    """Resume a paused or interrupted job"""
    db = resolve_runtime_dep('db')
    checkpoint_manager = resolve_runtime_dep('checkpoint_manager')
    backup_engine = resolve_runtime_dep('backup_engine')
    log_info = resolve_main_attr('log_info')
    log_error = resolve_main_attr('log_error')
    try:
        job = db.get_job(job_id)
        if not job:
            return jsonify({'success': False, 'error': 'Job not found'}), 404

        if job.get('status') == 'paused':
            log_info(f"Resuming paused job #{job_id}", 'job')
            threading.Thread(target=backup_engine.resume_job, args=(job_id,), daemon=True).start()
            return jsonify({'success': True, 'message': 'Job resuming'})

        can_resume, reason = checkpoint_manager.can_resume(job_id)
        if not can_resume:
            return jsonify({'success': False, 'error': reason}), 400

        checkpoint = checkpoint_manager.get_checkpoint(job_id)
        log_info(f"Resuming job #{job_id} from checkpoint", 'job')

        db.update_job_status(job_id, 'running', 'Resuming from checkpoint')

        def do_resume():
            try:
                backup_engine.resume_from_checkpoint(job_id, checkpoint)
            except Exception as e:
                log_error(f"Resume failed for job #{job_id}: {e}", 'job')
                db.update_job_status(job_id, 'error', str(e))

        threading.Thread(target=do_resume, daemon=True).start()
        return jsonify({'success': True, 'message': 'Job resuming'})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@jobs_bp.route('/api/jobs/<int:job_id>/report.pdf', methods=['GET'])
@require_role('viewer')
def download_job_report_pdf(job_id: int):
    """Download an offline-rendered PDF completion report for a job."""
    db = resolve_runtime_dep('db')
    if not db:
        return error_response("Database unavailable", status_code=503)
    job = db.get_job(job_id)
    if not job:
        return error_response("Job not found", code="not_found", status_code=404)
    files = db.get_archived_files_for_job(job_id) if hasattr(db, 'get_archived_files_for_job') else []
    verification = None
    if hasattr(db, 'get_verification_reports'):
        try:
            reports = db.get_verification_reports(50) or []
            verification = next((r for r in reports if r.get('job_id') == job_id), None)
        except Exception:
            verification = None
    from backend.utils.pdf_reports import generate_job_report_pdf
    pdf_bytes = generate_job_report_pdf(dict(job), [dict(f) for f in files], verification=verification)
    resp = Response(pdf_bytes, mimetype='application/pdf')
    resp.headers['Content-Disposition'] = f'attachment; filename="fossilsafe-job-{job_id}-report.pdf"'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@jobs_bp.route('/api/jobs/<int:job_id>/report.csv', methods=['GET'])
@require_role('viewer')
def download_job_report_csv(job_id: int):
    """Download a formula-safe CSV manifest for a job."""
    db = resolve_runtime_dep('db')
    if not db:
        return error_response("Database unavailable", status_code=503)
    job = db.get_job(job_id)
    if not job:
        return error_response("Job not found", code="not_found", status_code=404)
    files = db.get_archived_files_for_job(job_id) if hasattr(db, 'get_archived_files_for_job') else []
    from backend.utils.pdf_reports import format_report_csv
    csv_text = format_report_csv(
        ['job_id', 'tape_barcode', 'file_path', 'file_size', 'checksum_algorithm', 'checksum_sha256', 'checksum_xxhash64', 'compression', 'encryption_algorithm', 'bundle_path'],
        [
            [
                job_id,
                f.get('tape_barcode') or '',
                f.get('file_path') or '',
                f.get('file_size') or 0,
                f.get('checksum_algorithm') or 'sha256',
                f.get('checksum_sha256') or f.get('checksum') or '',
                f.get('checksum_xxhash64') or '',
                f.get('compression') or 'none',
                f.get('encryption_algorithm') or ('aes-256-gcm' if f.get('is_encrypted') else 'none'),
                f.get('bundle_path') or '',
            ]
            for f in files
        ],
    )
    resp = Response(csv_text.encode('utf-8'), mimetype='text/csv; charset=utf-8')
    resp.headers['Content-Disposition'] = f'attachment; filename="fossilsafe-job-{job_id}-report.csv"'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@jobs_bp.route('/api/jobs/<int:job_id>/retry-copy', methods=['POST'])
@require_role('operator')
def retry_failed_duplication_copy(job_id: int):
    """Queue a catch-up duplication pass for a failed secondary copy."""
    db = resolve_runtime_dep('db')
    dup_engine = resolve_runtime_dep('duplication_engine')
    if not db or not dup_engine:
        return error_response("Duplication service unavailable", status_code=503)
    job = db.get_job(job_id)
    if not job:
        return error_response("Job not found", code="not_found", status_code=404)
    meta = job.get('metadata') or {}
    if isinstance(meta, str):
        try:
            import json
            meta = json.loads(meta)
        except Exception:
            meta = {}
    failed_tape = meta.get('failed_copy_tape')
    healthy_tape = meta.get('healthy_copy_tape')
    copy_set_id = meta.get('copy_set_id')
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        return error_response("Request body must be a JSON object", code="invalid_payload", status_code=400)
    target_tape = str(data.get('target_tape') or failed_tape or '').strip()
    if not target_tape or not healthy_tape or not copy_set_id:
        return error_response(
            "Job has no recoverable partial duplication metadata (requires copy_set_id, healthy_copy_tape, target_tape)",
            code="not_partial_duplication",
            status_code=400,
        )
    raw_drive = data.get('drive', 0)
    if isinstance(raw_drive, bool):
        return error_response("drive must be a non-negative integer", code="invalid_drive", status_code=400)
    try:
        drive_num = int(raw_drive)
    except (TypeError, ValueError):
        return error_response("drive must be a non-negative integer", code="invalid_drive", status_code=400)
    if drive_num < 0:
        return error_response("drive must be a non-negative integer", code="invalid_drive", status_code=400)

    ok, reason = validate_data_tape_eligibility([target_tape], db, "duplication_retry")
    if not ok:
        return error_response(reason, status_code=400)

    from backend.drive_reservations import drive_reservations
    retry_job_id = db.create_job(
        name=f"Retry Copy B for Job #{job_id}: {target_tape}",
        job_type='backup',
        source_path=job.get('source_path') or '',
        tapes=[target_tape],
        compression=job.get('compression') or 'none',
        encryption=job.get('encryption') or 'none',
    )
    acquired, conflict = drive_reservations.acquire(drive_num, "duplication_retry", retry_job_id, detail=target_tape)
    if not acquired:
        db.update_job_status(retry_job_id, 'failed', error=f"Drive {drive_num} is busy: {conflict}")
        return error_response(f"Drive {drive_num} is busy", code="drive_busy", status_code=409)

    source_type = str(job.get('source_type') or meta.get('source_type') or 'smb')
    def _run_retry():
        try:
            files = dup_engine._execute_backup_to_tape(
                job_id=retry_job_id,
                tape_barcode=target_tape,
                source_path=job.get('source_path') or '',
                copy_set_id=copy_set_id,
                copy_type='duplicate',
                credential=None,
                drive=drive_num,
                compression=job.get('compression') or 'none',
                encryption=job.get('encryption') or 'none',
                encryption_password=data.get('encryption_password') or None,
                source_type=source_type,
            )
            db.update_job_status(
                retry_job_id,
                'completed',
                metadata={
                    'duplication_retry_of': job_id,
                    'copy_set_id': copy_set_id,
                    'healthy_copy_tape': healthy_tape,
                    'target_tape': target_tape,
                    'files_written': len(files or []),
                },
            )
        except Exception as exc:
            db.update_job_status(retry_job_id, 'failed', error=str(exc))
        finally:
            drive_reservations.release(drive_num, owner_id=retry_job_id)
    threading.Thread(target=_run_retry, daemon=True).start()
    return success_response(
        data={'retry_job_id': retry_job_id, 'target_tape': target_tape, 'healthy_copy_tape': healthy_tape, 'copy_set_id': copy_set_id},
        message="Secondary copy retry started",
    )
