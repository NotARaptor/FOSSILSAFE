
from flask import Blueprint, request, jsonify, current_app, Response
from backend.services.verification_service import VerificationService
from backend.database import Database
from backend.auth import require_role
from backend.utils.responses import success_response, error_response
from backend.utils.validation import validate_data_tape_eligibility

verification_bp = Blueprint('verification', __name__)

def get_db():
    return current_app.config['db']

def get_verification_service() -> VerificationService:
    return current_app.config['verification_service']

@verification_bp.route('/start', methods=['POST'])
@require_role('operator')
def start_verification():
    """Start a manual verification job."""
    data = request.json or {}
    tapes = data.get('tapes', [])
    
    if not tapes:
        return error_response('No tapes specified', status_code=400)
        
    db = get_db()
    ok, err = validate_data_tape_eligibility(tapes, db=db, operation='verification')
    if not ok:
        return error_response(err, status_code=400)
    service = get_verification_service()
    encryption_password = data.get('encryption_password') or None
    
    job_id = db.create_job(
        name=f"Manual Verification: {len(tapes)} tapes",
        job_type='verification',
        tapes=tapes,
        verify=True
    )
    
    service.start_verification_job(tapes, job_id, encryption_password=encryption_password)
    return success_response(data={'job_id': job_id, 'status': 'started'})

@verification_bp.route('/reports', methods=['GET'])
@require_role('viewer')
def get_reports():
    """Get recent verification reports."""
    limit = max(1, min(int(request.args.get('limit', 50)), 500))
    db = get_db()
    reports = db.get_verification_reports(limit)
    return jsonify(reports)

@verification_bp.route('/reports/<int:report_id>', methods=['GET'])
@require_role('viewer')
def get_report(report_id):
    """Get a specific verification report."""
    db = get_db()
    report = db.get_verification_report(report_id)
    if not report:
        return jsonify({'error': 'Report not found'}), 404
    return jsonify(report)


@verification_bp.route('/reports/<int:report_id>/report.pdf', methods=['GET'])
@require_role('viewer')
def download_verification_report_pdf(report_id):
    """Download a formatted PDF verification compliance report."""
    db = get_db()
    report = db.get_verification_report(report_id)
    if not report:
        return error_response('Report not found', code='not_found', status_code=404)
    from backend.utils.pdf_reports import generate_verification_report_pdf
    pdf_bytes = generate_verification_report_pdf(dict(report))
    resp = Response(pdf_bytes, mimetype='application/pdf')
    resp.headers['Content-Disposition'] = f'attachment; filename="fossilsafe-verification-{report_id}.pdf"'
    resp.headers['X-Content-Type-Options'] = 'nosniff'
    resp.headers['Cache-Control'] = 'private, no-store'
    return resp


@verification_bp.route('/ascmhl/verify', methods=['POST'])
@require_role('operator')
def verify_ascmhl_route():
    """Verify an ASC MHL v2 manifest directory under a managed mount or restore root."""
    data = request.get_json(silent=True) or {}
    root_path = str(data.get('path') or '').strip()
    if not root_path:
        return error_response('path is required', status_code=400)
    import os
    if '\x00' in root_path or not os.path.isabs(root_path):
        return error_response('Invalid directory path', code='invalid_path', status_code=400)
    if os.path.islink(root_path):
        return error_response('Symlink paths are not allowed', code='invalid_path', status_code=400)
    resolved = os.path.realpath(root_path)
    allowed_roots = (
        '/mnt/fossilsafe/',
        '/mnt/ltfs/',
        '/var/lib/fossilsafe/mnt/',
        '/var/lib/fossilsafe/restore/',
    )
    if current_app.config.get('ASCMHL_ALLOWED_ROOTS'):
        allowed_roots = tuple(current_app.config['ASCMHL_ALLOWED_ROOTS'])
    if not any(resolved.startswith(r.rstrip('/') + '/') or resolved == r.rstrip('/') for r in allowed_roots):
        return error_response('Path must be under a managed FossilSafe mount or restore directory', code='forbidden_path', status_code=403)
    if not os.path.isdir(resolved):
        return error_response('Directory not found', code='not_found', status_code=404)
    from backend.utils.ascmhl import verify_ascmhl_directory
    try:
        result = verify_ascmhl_directory(resolved)
    except Exception:
        return error_response('ASC MHL verification failed', code='ascmhl_error', status_code=400)
    return success_response(data={'result': result})
