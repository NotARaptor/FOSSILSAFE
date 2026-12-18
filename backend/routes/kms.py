from flask import Blueprint, jsonify, request, current_app
from backend.auth import require_role
from backend.kms_provider import (
    create_key_provider,
    build_kms_config_from_db,
    KMSProvider,
    VaultKeyProvider,
    LocalKeyProvider,
)
from backend.utils.encryption import encrypt_secret, decrypt_secret
from backend.utils.responses import error_response

kms_bp = Blueprint('kms', __name__)

@kms_bp.route('/api/kms/status', methods=['GET'])
@require_role('admin')
def get_kms_status():
    """Get connection status and health for the active KMS provider."""
    db = current_app.db
    kms_type = db.get_setting('kms_type', 'local')

    # Reuse cached provider if it matches active type, else initialize from DB config
    provider = getattr(current_app, 'key_provider', None)
    expected_cls = VaultKeyProvider if kms_type == 'vault' else LocalKeyProvider
    if not provider or not isinstance(provider, expected_cls):
        try:
            config = build_kms_config_from_db(db)
            provider = create_key_provider(config)
            current_app.key_provider = provider
            KMSProvider.configure(config)
        except Exception as e:
            return jsonify({
                'success': True,
                'data': {
                    'type': kms_type,
                    'available': False,
                    'error': str(e)
                }
            })

    info = provider.get_provider_info()
    return jsonify({'success': True, 'data': info})

@kms_bp.route('/api/kms/config', methods=['GET'])
@require_role('admin')
def get_kms_config():
    """Get current KMS configuration."""
    db = current_app.db
    config = {
        'type': db.get_setting('kms_type', 'local'),
        'vault_addr': db.get_setting('kms_vault_addr', ''),
        'mount_path': db.get_setting('kms_vault_mount_path', 'secret'),
        'vault_token_configured': bool(db.get_setting('kms_vault_token', ''))
    }
    return jsonify({'success': True, 'data': config})

@kms_bp.route('/api/kms/config', methods=['POST'])
@require_role('admin')
def update_kms_config():
    """Update KMS configuration and test connection."""
    data = request.get_json(silent=True) or {}
    provider_type = (data.get('type') or 'local').lower()
    if provider_type not in ('local', 'vault'):
        return error_response(f"Unsupported KMS provider type '{provider_type}'", status_code=400)

    db = current_app.db

    if provider_type == 'vault':
        vault_addr = (data.get('vault_addr') or '').strip()
        vault_token = (data.get('vault_token') or '').strip()
        mount_path = (data.get('mount_path') or 'secret').strip()

        if not vault_token and db.get_setting('kms_vault_token'):
            vault_token = decrypt_secret(db.get_setting('kms_vault_token'))

        if not vault_addr or not vault_token:
            return error_response('Vault address and token are required', status_code=400)

        if not (vault_addr.startswith('https://') or vault_addr.startswith('http://')):
            return error_response('Vault address must start with http:// or https://', status_code=400)

        try:
            provider = VaultKeyProvider(vault_addr, vault_token, mount_path)
            if not provider._check_availability():
                return error_response('Could not connect to Vault with provided credentials', status_code=502)
        except Exception as e:
            return error_response(str(e), status_code=502)

        db.set_setting('kms_type', 'vault')
        db.set_setting('kms_vault_addr', vault_addr)
        if data.get('vault_token'):
            db.set_setting('kms_vault_token', encrypt_secret(vault_token))
        db.set_setting('kms_vault_mount_path', mount_path)
        active_config = {'type': 'vault', 'vault_addr': vault_addr, 'vault_token': vault_token, 'mount_path': mount_path}
    else:
        db.set_setting('kms_type', 'local')
        active_config = {'type': 'local'}
        provider = create_key_provider(active_config)

    current_app.key_provider = provider
    KMSProvider.configure(active_config)

    return jsonify({'success': True, 'message': 'KMS configuration updated'})

@kms_bp.route('/api/kms/rotate', methods=['POST'])
@require_role('admin')
def rotate_kms_key():
    """Rotate the master encryption key (Local provider only)."""
    db = current_app.db
    kms_type = db.get_setting('kms_type', 'local')

    if kms_type != 'local':
        return error_response('Key rotation only supported for local key provider.', status_code=400)

    try:
        provider = getattr(current_app, 'key_provider', None)
        if not provider or not isinstance(provider, LocalKeyProvider):
            provider = create_key_provider({'type': 'local'})
            current_app.key_provider = provider
            KMSProvider.configure({'type': 'local'})

        success, message = provider.rotate_master_key()
        if success:
            return jsonify({'success': True, 'message': message})
        return error_response(message, status_code=500)
    except Exception as e:
        return error_response(str(e), status_code=500)
