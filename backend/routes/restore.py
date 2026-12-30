from flask import Blueprint, request
from backend.utils.responses import success_response, error_response
from backend.auth import require_role
from backend.routes._deps import resolve_runtime_dep

restore_bp = Blueprint('restore', __name__)

@restore_bp.route('/api/restore', methods=['POST'])
@restore_bp.route('/api/restore/start', methods=['POST'])  # Alias for RestoreWizard
@require_role('operator')
def initiate_restore():
    """Initiate a restore operation."""
    restore_service = resolve_runtime_dep('restore_service')
    if not restore_service:
        return error_response("Restore service unavailable", status_code=503)
        
    try:
        data = request.get_json() or {}
        success, result = restore_service.initiate_restore(data)
        if not success:
            code = result.get("code")
            status = 501 if code == "not_implemented" else 400
            return error_response(result.get("message"), code=code, status_code=status)
        return success_response(data=result)
    except Exception as e:
        return error_response(str(e))

@restore_bp.route('/api/restore/jobs')
@require_role('viewer')
def get_restore_jobs():
    """Get restore jobs with pagination."""
    restore_service = resolve_runtime_dep('restore_service')
    if not restore_service:
        return error_response("Restore service unavailable", status_code=503)
        
    try:
        limit = max(1, min(int(request.args.get('limit', 50)), 500))
        offset = max(0, int(request.args.get('offset', 0)))
        results = restore_service.get_restore_jobs(limit=limit, offset=offset)
        total = restore_service.get_restore_job_count() if hasattr(restore_service, 'get_restore_job_count') else len(results)
        return success_response(data={
            'jobs': results,
            'total': total,
            'limit': limit,
            'offset': offset,
        })
    except (TypeError, ValueError):
        return error_response("limit and offset must be integers", status_code=400)
    except Exception as e:
        return error_response(str(e))

@restore_bp.route('/api/restore/jobs/<int:restore_id>')
@require_role('viewer')
def get_restore_job(restore_id):
    """Get details for a specific restore job."""
    restore_service = resolve_runtime_dep('restore_service')
    if not restore_service:
        return error_response("Restore service unavailable", status_code=503)
        
    try:
        job = restore_service.get_restore_job(restore_id)
        if not job:
            return error_response('Restore job not found', code="not_found", status_code=404)
        return success_response(data={'job': job})
    except Exception as e:
        return error_response(str(e))

@restore_bp.route('/api/restore/<int:restore_id>/confirm-tape', methods=['POST'])
@require_role('operator')
def confirm_tape(restore_id):
    """Confirm a tape for a restore job."""
    restore_service = resolve_runtime_dep('restore_service')
    if not restore_service:
        return error_response("Restore service unavailable", status_code=503)
        
    try:
        data = request.get_json() or {}
        barcode = data.get('tape_barcode') or data.get('barcode')
        if not barcode:
            return error_response("Barcode is required", status_code=400)
            
        success, message = restore_service.confirm_tape(restore_id, barcode)
        if success:
            return success_response(message=message)
        else:
            return error_response(message, status_code=400)
    except Exception as e:
        return error_response(str(e))

@restore_bp.route('/api/restore/verify-tape', methods=['POST'])
@require_role('operator')
def verify_tape():
    """Verify integrity of a physical tape."""
    restore_service = resolve_runtime_dep('restore_service')
    if not restore_service:
        return error_response("Restore service unavailable", status_code=503)
        
    try:
        data = request.get_json() or {}
        barcode = data.get('barcode')
        password = data.get('encryption_password')
        
        if not barcode:
            return error_response("Barcode is required", status_code=400)
            
        results = restore_service.verify_backup_tape(barcode, encryption_password=password)
        return success_response(data=results)
    except ValueError as e:
        return error_response(str(e), status_code=400)
    except Exception as e:
        return error_response(str(e))


@restore_bp.route('/api/restore/jobs/<int:restore_id>/download', methods=['GET'])
@require_role('operator')
def download_restored_file(restore_id: int):
    """Stream a single restored file with strict path confinement and audit logging."""
    import os
    from flask import current_app, g, send_file

    restore_service = resolve_runtime_dep('restore_service')
    db = resolve_runtime_dep('db')
    if not restore_service:
        return error_response("Restore service unavailable", status_code=503)

    job = restore_service.get_restore_job(restore_id)
    if not job:
        return error_response("Restore job not found", code="not_found", status_code=404)
    if (job.get('status') or '').lower() not in ('completed', 'completed_with_warnings'):
        return error_response("Restore job has not completed", code="restore_incomplete", status_code=409)

    rel_path = (request.args.get('path') or '').strip()
    if not rel_path or '\x00' in rel_path or os.path.isabs(rel_path):
        return error_response("Valid relative path query parameter is required", code="invalid_path", status_code=400)
    norm_parts = rel_path.replace('\\', '/').split('/')
    if '..' in norm_parts:
        return error_response("Path traversal is not permitted", code="invalid_path", status_code=400)

    base_dest = os.path.realpath(job.get('destination') or '')
    if not base_dest or not os.path.isdir(base_dest):
        return error_response("Restore destination directory is unavailable", code="not_found", status_code=404)

    candidate_raw = os.path.join(base_dest, *norm_parts)
    if os.path.islink(candidate_raw):
        return error_response("Symlinks cannot be downloaded", code="invalid_path", status_code=400)
    resolved = os.path.realpath(candidate_raw)
    try:
        common = os.path.commonpath([base_dest, resolved])
    except ValueError:
        return error_response("Invalid download path", code="invalid_path", status_code=400)
    if common != base_dest or resolved == base_dest or not os.path.isfile(resolved):
        return error_response("File not found inside restore destination", code="not_found", status_code=404)

    max_bytes = 2 * 1024 * 1024 * 1024
    if db is not None and hasattr(db, 'get_setting'):
        try:
            max_bytes = max(1, int(db.get_setting('max_browser_download_bytes', max_bytes)))
        except (TypeError, ValueError):
            pass
    if os.path.getsize(resolved) > max_bytes:
        return error_response("File exceeds browser download size limit", code="file_too_large", status_code=413)

    if db is not None and hasattr(db, 'add_audit_log'):
        try:
            actor = getattr(getattr(g, 'session', None), 'username', None) or 'operator'
            db.add_audit_log(
                action='restore.file_downloaded',
                username=actor,
                message=f"Downloaded restored file '{rel_path}' from restore job #{restore_id}",
                category='restore',
                detail={'restore_id': restore_id, 'path': rel_path},
            )
        except Exception:
            pass

    return send_file(resolved, as_attachment=True, download_name=os.path.basename(resolved))


@restore_bp.route('/api/recovery/kit/export', methods=['POST'])
@require_role('admin')
def export_appliance_recovery_kit():
    """Export an encrypted bare-metal Appliance Recovery Kit (interactive admin session required)."""
    import os
    from flask import g
    from backend.services.recovery_kit_service import export_recovery_kit

    session = getattr(g, 'session', None)
    tok = str(getattr(session, 'token', '') or '')
    if getattr(session, 'user_id', None) == 0 and (tok == 'global_api_key' or tok.startswith('api_key:')):
        return error_response("Interactive admin session required to export recovery kit", status_code=403)

    db = resolve_runtime_dep('db')
    data = request.get_json(silent=True) or {}
    passphrase = data.get('passphrase') or ''
    output_path = (data.get('output_path') or '').strip()
    if not output_path:
        return error_response("output_path is required", status_code=400)
    if not isinstance(passphrase, str) or len(passphrase) < 8:
        return error_response("passphrase must be at least 8 characters", status_code=400)
    if '\x00' in output_path or not os.path.isabs(output_path):
        return error_response("output_path must be an absolute path", status_code=400)

    try:
        meta = export_recovery_kit(db, passphrase=passphrase, output_path=output_path)
    except ValueError as exc:
        return error_response(str(exc), status_code=400)
    except Exception as exc:
        return error_response(f"Recovery kit export failed: {exc}", status_code=500)

    if db and hasattr(db, 'add_audit_log'):
        try:
            actor = getattr(session, 'username', None) or 'admin'
            db.add_audit_log(
                action='recovery_kit.exported',
                username=actor,
                message=f"Exported Appliance Recovery Kit ({meta['file_count']} files)",
                category='recovery',
                detail={'kit_sha256': meta['kit_sha256'], 'file_count': meta['file_count']},
            )
        except Exception:
            pass
    return success_response(data=meta, message="Recovery kit exported")
