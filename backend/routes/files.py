from flask import Blueprint, current_app, jsonify, request
from backend.utils.responses import success_response, error_response
from backend.auth import require_role
from backend.routes._deps import resolve_main_attr, resolve_runtime_dep

files_bp = Blueprint('files', __name__)

@files_bp.route('/api/files/search', methods=['POST'])
@require_role('viewer')
def search_files():
    """Search for files in the database."""
    file_service = getattr(current_app, 'file_service', None)
    if not file_service:
        return error_response("File service unavailable", status_code=503)
        
    try:
        data = request.get_json() or {}
        query = (data.get('query') or '').strip()
        job_id = data.get('job_id')
        tape_barcode = data.get('tape_barcode')
        extension = data.get('extension')
        try:
            limit = max(1, min(int(data.get('limit', 100)), 500))
            offset = max(0, int(data.get('offset', 0)))
        except (TypeError, ValueError):
            return error_response("limit and offset must be integers", status_code=400)
        
        result = file_service.search_files(
            query=query,
            job_id=job_id,
            tape_barcode=tape_barcode,
            extension=extension,
            limit=limit,
            offset=offset
        )
        
        # Normalize results for frontend
        files = result.get('files', [])
        for f in files:
            if 'file_name' in f and 'filename' not in f:
                f['filename'] = f['file_name']
            if 'file_size' in f and 'size' not in f:
                f['size'] = f['file_size']
            if 'archived_at' in f and 'created_at' not in f:
                f['created_at'] = f['archived_at']
                
        return success_response(data=result)
    except Exception as e:
        return error_response(str(e))

@files_bp.route('/api/files/by-job/<int:job_id>')
@require_role('viewer')
def get_job_files(job_id):
    """Get files for a specific job."""
    file_service = getattr(current_app, 'file_service', None)
    if not file_service:
        return error_response("File service unavailable", status_code=503)
        
    try:
        results = file_service.get_files_by_job(job_id)
        return success_response(data={'files': results, 'count': len(results)})
    except Exception as e:
        return error_response(str(e))

@files_bp.route('/api/files/by-tape/<barcode>')
@require_role('viewer')
def get_tape_files(barcode):
    """Get files for a specific tape."""
    file_service = getattr(current_app, 'file_service', None)
    if not file_service:
        return error_response("File service unavailable", status_code=503)
        
    try:
        results = file_service.get_files_by_tape(barcode)
        return success_response(data={'files': results, 'count': len(results)})
    except Exception as e:
        return error_response(str(e))
@files_bp.route('/api/files/estimate-size', methods=['POST'])
@require_role('operator')
def estimate_path_size():
    """Estimate the size of a directory or file on disk."""
    import os
    import time
    from backend.utils.validation import validate_local_path
    from backend import config_store

    max_files = 50000
    max_seconds = 15.0
    try:
        data = request.get_json(silent=True) or {}
        path = data.get('path')
        if not path or not isinstance(path, str):
            return error_response("Path is required", status_code=400)

        # Normalize browser paths
        if path.startswith('//browser/'):
            path = path.replace('//browser/', '/', 1)

        real_path = os.path.realpath(path)
        staging_root = os.path.realpath(os.path.join(config_store.get_data_dir(), 'staging'))
        in_staging = real_path == staging_root or real_path.startswith(staging_root + os.sep)
        if not in_staging:
            ok, err = validate_local_path(real_path)
            if not ok:
                return error_response(err or "Access to path is forbidden", status_code=403)

        if not os.path.exists(real_path):
            return error_response("Path does not exist", status_code=404)

        total_size = 0
        file_count = 0
        truncated = False
        deadline = time.monotonic() + max_seconds

        if os.path.isfile(real_path):
            total_size = os.path.getsize(real_path)
            file_count = 1
        else:
            for dirpath, dirnames, filenames in os.walk(real_path):
                for f in filenames:
                    if file_count >= max_files or time.monotonic() > deadline:
                        truncated = True
                        break
                    fp = os.path.join(dirpath, f)
                    if not os.path.islink(fp):
                        try:
                            total_size += os.path.getsize(fp)
                            file_count += 1
                        except OSError:
                            pass
                if truncated:
                    dirnames.clear()
                    break

        payload = {
            'path': path,
            'total_size': total_size,
            'file_count': file_count,
        }
        if truncated:
            payload['truncated'] = True
        return success_response(data=payload)
    except Exception as e:
        return error_response(str(e))


@files_bp.route('/api/search')
@require_role('viewer')
def api_search_files():
    """Global file search."""
    db = resolve_runtime_dep('db')
    make_error = resolve_main_attr('_make_error_response')
    log_error = resolve_main_attr('log_error')
    query = request.args.get('q', '').strip()
    if not query:
        return jsonify({'success': True, 'files': []})
    if len(query) < 2:
        return make_error("invalid_query", "Query too short", 400)

    try:
        files = db.search_files(query)
        return jsonify({'success': True, 'files': files})
    except Exception as e:
        log_error(f"Search failed: {e}", 'search')
        return make_error("search_error", str(e), 500)
