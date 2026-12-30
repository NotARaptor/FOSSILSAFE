from flask import Blueprint, current_app, request, jsonify
from backend.utils.responses import success_response, error_response
from backend.auth import require_role
from backend.database import Database
from backend.routes._deps import resolve_main_attr, resolve_runtime_dep
from backend.smb_client import SMBClient
from backend.sources.local_source import LocalSource
from backend.sources.rclone_source import RcloneSource
from backend.sources.ssh_source import SSHSource
import json
import logging
import os

sources_bp = Blueprint('sources', __name__)
logger = logging.getLogger(__name__)

def get_db():
    return resolve_runtime_dep('db')

@sources_bp.route('/api/sources', methods=['GET'])
@require_role('viewer')
def get_sources():
    """List all configured sources."""
    try:
        source_manager = resolve_runtime_dep('source_manager')
        if not source_manager:
            return error_response("Source manager unavailable", code="sources_unavailable", status_code=503)
        
        sources = source_manager.list_sources()
        # Ensure consistency with frontend expectation
        for s in sources:
            s['name'] = s.get('display_name', s.get('id', ''))
            s['type'] = s.get('source_type', '')
            # Reconstruct config object for frontend
            s['config'] = {
                'path': s.get('source_path', ''),
                'username': s.get('username', ''),
                'domain': s.get('domain', ''),
                'nfs_server': s.get('nfs_server', ''),
                'nfs_export': s.get('nfs_export', ''),
                'bucket': s.get('s3_bucket', ''),
                'region': s.get('s3_region', ''),
                'host': s.get('rsync_host') or s.get('host', ''),
                'port': s.get('rsync_port') or s.get('port', 22),
            }
        return success_response(data={'sources': sources})
    except Exception as e:
        logger.error(f"Failed to list sources: {e}")
        return error_response("Failed to retrieve sources list")

@sources_bp.route('/api/sources', methods=['POST'])
@require_role('admin')
def create_source():
    """Create a new source configuration."""
    data = request.get_json() or {}
    name = data.get('name')
    source_type = data.get('type')
    config = data.get('config', {})

    if not name or not source_type:
        return error_response("Name and type are required", status_code=400)

    if source_type == 'local':
        from backend.utils.validation import validate_local_path
        valid, path_err = validate_local_path(config.get('path', ''))
        if not valid:
            return error_response(path_err or "Invalid local path", status_code=400)

    # Validate connection before saving
    if os.environ.get("FOSSILSAFE_SKIP_SOURCE_TEST") == "1":
        pass
    elif source_type == 'smb':
        smb = SMBClient()
        success = smb.connect(
            config.get('path'),
            config.get('username'),
            config.get('password'),
            config.get('domain')
        )
        if not success:
            return error_response("Failed to connect to SMB share", status_code=400)

    elif source_type in ['s3', 'b2']:
        success, message = RcloneSource.test_connection_with_credentials(source_type, config)
        if not success:
            return error_response(f"Failed to validate {source_type.upper()} connection: {message}", status_code=400)

    elif source_type == 'nfs':
        from backend.sources.nfs_source import NFSSource
        res = NFSSource.test_connection(config.get('nfs_server'), config.get('nfs_export'))
        if not res['ok']:
             return error_response(f"Failed to validate NFS connection: {res['detail']}", status_code=400)

    elif source_type == 'ssh':
        from backend.sources.ssh_source import SSHSource
        success, message = SSHSource.test_connection(
            config.get('host'),
            config.get('username'),
            int(config.get('port', 22))
        )
        if not success:
            return error_response(message, status_code=400)

    elif source_type == 'rsync':
        from backend.sources.rsync_source import RsyncSource
        success, message = RsyncSource.test_connection(
            config.get('host'),
            config.get('username'),
            int(config.get('port', 22))
        )
        if not success:
            return error_response(message, status_code=400)

    try:
        source_manager = resolve_runtime_dep('source_manager')
        if not source_manager:
            return error_response("Source manager unavailable", code="sources_unavailable", status_code=503)

        # Map to Database schema
        from backend.utils.glob_filter import validate_glob_patterns
        try:
            include_patterns = validate_glob_patterns(data.get('include_patterns', config.get('include_patterns')))
            exclude_patterns = validate_glob_patterns(data.get('exclude_patterns', config.get('exclude_patterns')))
        except ValueError as pat_err:
            return error_response(str(pat_err), status_code=400)

        source_id = data.get('source_id') or name.lower().replace(' ', '_')
        payload = {
            'id': source_id,
            'source_type': source_type,
            'source_path': config.get('path', ''),
            'display_name': name,
            'username': config.get('username', ''),
            'password': config.get('password', ''),
            'domain': config.get('domain', ''),
            'nfs_server': config.get('nfs_server', ''),
            'nfs_export': config.get('nfs_export', ''),
            's3_bucket': config.get('bucket', ''),
            's3_region': config.get('region', ''),
            'host': config.get('host', ''),
            'port': config.get('port', 22),
            'include_patterns': include_patterns,
            'exclude_patterns': exclude_patterns,
        }
        if source_type in ('s3', 'b2'):
            secret_cfg = {
                k: config[k]
                for k in ('access_key', 'secret_key', 'endpoint', 'region', 'bucket', 'b2_account', 'b2_key', 'account', 'key')
                if config.get(k)
            }
            if secret_cfg:
                payload['config_secret'] = secret_cfg
        
        source_manager.store_source(payload)
        return success_response(message="Source created successfully", data={'source_id': source_id})
    except Exception as e:
        logger.exception("Failed to create source")
        # Do not return str(e) as it may contain credentials from the payload
        return error_response("Failed to create source configuration. Check logs for details.")

@sources_bp.route('/api/sources/<source_id>', methods=['DELETE'])
@require_role('admin')
def delete_source(source_id: str):
    """Delete a source configuration."""
    try:
        db = get_db()
        if not db:
            return error_response("Database unavailable", status_code=503)
        db.delete_source(source_id)
        return success_response(message="Source deleted")
    except Exception as e:
        logger.error(f"Failed to delete source {source_id}: {e}")
        return error_response("Failed to delete source")

@sources_bp.route('/api/sources/test', methods=['POST'])
@require_role('admin')
def test_source_connection():
    """Test connection for a source configuration (unsaved)."""
    data = request.get_json() or {}
    source_type = data.get('type') or data.get('source_type')
    config = data.get('config') if isinstance(data.get('config'), dict) else None
    if config is None:
        config = {
            'path': data.get('source_path') or data.get('smb_path') or data.get('path'),
            'username': data.get('username'),
            'password': data.get('password'),
            'domain': data.get('domain'),
            'nfs_server': data.get('nfs_server'),
            'nfs_export': data.get('nfs_export'),
            'bucket': data.get('bucket') or data.get('s3_bucket'),
            'region': data.get('region') or data.get('s3_region'),
            'host': data.get('host'),
            'port': data.get('port', 22),
        }

    if source_type == 'smb':
        smb_path = config.get('path') or data.get('source_path') or data.get('smb_path')
        if not smb_path or not str(smb_path).strip():
            return error_response(
                "source_path is required for SMB connection test",
                code="invalid_request",
                status_code=400,
            )

        smb = resolve_runtime_dep('smb_client')
        unavail = resolve_runtime_dep('smb_unavailable_reason')

        if smb is None:
            if unavail:
                return error_response(
                    "SMB client unavailable",
                    code="smb_unavailable",
                    status_code=503,
                    detail=unavail,
                )
            smb = SMBClient()

        res = smb.test_connection_detailed(
            smb_path,
            config.get('username'),
            config.get('password'),
            config.get('domain'),
        )
        if res.get('ok'):
            return success_response(message="Connection successful")

        err_code = res.get('error_code') or 'connection_failed'
        if err_code == 'auth_failed':
            status = 401
        elif err_code in ('smb_unavailable', 'tool_missing'):
            status = 503
        else:
            status = 400
        return error_response(
            res.get('message') or "SMB connection failed",
            code=err_code,
            status_code=status,
            detail=res.get('detail'),
        )

    elif source_type in ['s3', 'b2']:
        success, message = RcloneSource.test_connection_with_credentials(source_type, config)
        if success:
            return success_response(message="Connection successful")
        else:
            return error_response(f"Connection failed: {message}", code="connection_failed", status_code=400)

    elif source_type == 'nfs':
        from backend.sources.nfs_source import NFSSource
        res = NFSSource.test_connection(config.get('nfs_server'), config.get('nfs_export'))
        if res['ok']:
            return success_response(message="Connection successful")
        else:
            return error_response(res['detail'], code="connection_failed", status_code=400)

    elif source_type == 'ssh':
        from backend.sources.ssh_source import SSHSource
        success, message = SSHSource.test_connection(
            config.get('host'),
            config.get('username'),
            int(config.get('port', 22))
        )
        if success:
            return success_response(message="Connection successful")
        else:
            return error_response(message, code="connection_failed", status_code=400)

    elif source_type == 'rsync':
        from backend.sources.rsync_source import RsyncSource
        success, message = RsyncSource.test_connection(
            config.get('host'),
            config.get('username'),
            int(config.get('port', 22))
        )
        if success:
            return success_response(message="Connection successful")
        else:
            return error_response(message, code="connection_failed", status_code=400)

    return error_response("Unsupported source type", code="invalid_request", status_code=400)


@sources_bp.route('/api/sources/browse', methods=['POST'])
@require_role('operator')
def browse_source():
    """Browse paths for a source (Local or SMB)."""
    make_error = resolve_main_attr('_make_error_response')
    make_unavailable = resolve_main_attr('_make_unavailable_response')
    smb_client = resolve_runtime_dep('smb_client')
    try:
        payload = request.get_json(silent=True) or {}
        source_type = str(payload.get('source_type') or 'local').strip().lower()
        path = str(payload.get('path') or '').strip()

        if source_type == 'rsync':
            host = payload.get('rsync_host')
            user = payload.get('rsync_user')
            port = payload.get('rsync_port', 22)
            if not host or not user:
                return make_error("invalid_request", "Host and user required for remote browse", 400)

            result = SSHSource.list_remote_dir(host, user, path, port)
            return jsonify({'success': True, 'data': result})

        elif source_type == 's3':
            remote = payload.get('s3_bucket')
            if not remote:
                return make_error("invalid_request", "Remote name required for rclone browse", 400)

            result = RcloneSource.list_files(remote, path)
            return jsonify({'success': True, 'data': result})

        elif source_type == 'local':
            if not path or path == '/':
                path = os.path.expanduser("~")

            try:
                result = LocalSource.list_files(path, show_hidden=False)
                return jsonify({'success': True, 'data': result})
            except Exception as e:
                return make_error("browse_failed", str(e), 400)

        elif source_type == 'smb':
            smb_path = payload.get('source_path')
            if not smb_path:
                return make_error("invalid_request", "SMb source_path is required", 400)

            username = payload.get('username') or ''
            password = payload.get('password') or ''
            domain = payload.get('domain')

            if smb_client is None:
                return make_unavailable("smb_unavailable", "SMB client missing", None, 503)

            remote_path = path if path and path != '/' else ''
            remote_path = remote_path.replace('/', '\\')

            try:
                files = smb_client.list_files(smb_path, username, password, remote_path=remote_path, domain=domain)
                entries = []
                for f in files:
                    entries.append({
                        'name': f['name'],
                        'path': f['name'],
                        'is_dir': f['is_dir'],
                        'size': f['size'],
                        'mtime': 0,
                        'last_modified': '',
                    })

                return jsonify({
                    'success': True,
                    'data': {
                        'path': path,
                        'entries': entries,
                        'parent': '..' if path else None,
                    },
                })
            except Exception as e:
                return make_error("browse_failed", str(e), 400)

        return make_error("invalid_request", f"Browse not supported for {source_type}", 400)

    except Exception as e:
        current_app.logger.exception("Browse failed")
        return make_error("unknown_error", str(e), 500)


@sources_bp.route('/api/ssh/public_key', methods=['GET'])
@require_role('viewer')
def get_appliance_public_key():
    """Retrieve the appliance SSH public key for remote setup."""
    make_error = resolve_main_attr('_make_error_response')
    try:
        pub_key = SSHSource.get_public_key()
        if not pub_key:
            return make_error("key_error", "Failed to retrieve SSH key", 500)
        return jsonify({'success': True, 'public_key': pub_key})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@sources_bp.route('/api/ssh/test', methods=['POST'])
@require_role('operator')
def test_ssh_connection():
    """Test SSH connectivity using the appliance key."""
    make_error = resolve_main_attr('_make_error_response')
    try:
        payload = request.get_json(silent=True) or {}
        host = payload.get('host')
        user = payload.get('user')
        port = payload.get('port', 22)
        if not host or not user:
            return make_error("invalid_request", "Host and user required", 400)

        success, message = SSHSource.test_connection(host, user, port)
        return jsonify({'success': success, 'message': message})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@sources_bp.route('/api/rclone/remotes', methods=['GET'])
@require_role('viewer')
def list_rclone_remotes():
    """List configured rclone remotes."""
    try:
        remotes = RcloneSource.list_remotes()
        return jsonify({'success': True, 'remotes': remotes})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@sources_bp.route('/api/rclone/test', methods=['POST'])
@require_role('operator')
def test_rclone_remote():
    """Test rclone remote access."""
    make_error = resolve_main_attr('_make_error_response')
    try:
        payload = request.get_json(silent=True) or {}
        remote = payload.get('remote')
        if not remote:
            return make_error("invalid_request", "Remote name required", 400)

        success, message = RcloneSource.test_remote(remote)
        return jsonify({'success': success, 'message': message})
    except Exception as e:
        return jsonify({'success': False, 'error': str(e)}), 500


@sources_bp.route('/api/nfs/exports')
@require_role('operator')
def list_nfs_exports():
    """List available NFS exports from a server."""
    make_error = resolve_main_attr('_make_error_response')
    try:
        server = request.args.get('server')
        if not server:
            return make_error("invalid_request", "Server parameter is required", 400)

        from backend.sources.nfs_source import NFSSource
        success, exports, error = NFSSource.list_exports(server)

        if not success:
            return make_error("nfs_error", error, 400)

        return jsonify({'success': True, 'exports': exports})
    except Exception as e:
        current_app.logger.exception("Failed to list NFS exports")
        return make_error("nfs_error", str(e), 500)


@sources_bp.route('/api/sources/ssh-host-keys', methods=['GET'])
@require_role('viewer')
def list_ssh_host_keys():
    """List pinned SSH host keys (verified and pending)."""
    db = get_db()
    if not db:
        return error_response("Database unavailable", status_code=503)
    host = request.args.get('host') or None
    port_raw = request.args.get('port')
    port = int(port_raw) if port_raw else None
    keys = db.list_ssh_host_keys(host=host, port=port)
    return success_response(data={'host_keys': keys})


@sources_bp.route('/api/sources/ssh-host-keys/probe', methods=['POST'])
@require_role('operator')
def probe_ssh_host_key():
    """Probe a remote SSH host via ssh-keyscan and store unverified fingerprints."""
    db = get_db()
    if not db:
        return error_response("Database unavailable", status_code=503)
    data = request.get_json(silent=True) or {}
    host = (data.get('host') or '').strip()
    port = data.get('port', 22)
    try:
        discovered = SSHSource.probe_host_key(host, port)
    except ValueError as exc:
        return error_response(str(exc), status_code=400)
    except Exception as exc:
        return error_response(f"SSH host-key probe failed: {exc}", status_code=502)
    stored = []
    for entry in discovered:
        key_id = db.upsert_ssh_host_key(
            entry['host'], entry['port'], entry['key_type'], entry['fingerprint'], entry['public_key']
        )
        stored.append({**entry, 'id': key_id, 'verified': 0})
    return success_response(data={'host_keys': stored}, message="Host keys probed; admin verification required")


@sources_bp.route('/api/sources/ssh-host-keys/<int:key_id>/verify', methods=['POST'])
@require_role('admin')
def verify_ssh_host_key(key_id: int):
    """Mark a probed SSH host key as admin-verified for strict pinning."""
    from flask import g
    db = get_db()
    if not db:
        return error_response("Database unavailable", status_code=503)
    actor = getattr(getattr(g, 'session', None), 'username', None) or 'admin'
    if not db.verify_ssh_host_key(key_id, actor):
        return error_response("SSH host key not found", status_code=404)
    try:
        db.add_audit_log(
            action='ssh_host_key.verified',
            username=actor,
            message=f"Verified SSH host key #{key_id}",
            category='sources',
            detail={'key_id': key_id},
        )
    except Exception:
        pass
    return success_response(message="SSH host key verified")


@sources_bp.route('/api/sources/ssh-host-keys/<int:key_id>', methods=['DELETE'])
@require_role('admin')
def delete_ssh_host_key(key_id: int):
    """Delete a pinned SSH host key."""
    from flask import g
    db = get_db()
    if not db:
        return error_response("Database unavailable", status_code=503)
    actor = getattr(getattr(g, 'session', None), 'username', None) or 'admin'
    if not db.delete_ssh_host_key(key_id):
        return error_response("SSH host key not found", status_code=404)
    try:
        db.add_audit_log(
            action='ssh_host_key.deleted',
            username=actor,
            message=f"Deleted SSH host key #{key_id}",
            category='sources',
            detail={'key_id': key_id},
        )
    except Exception:
        pass
    return success_response(message="SSH host key deleted")
