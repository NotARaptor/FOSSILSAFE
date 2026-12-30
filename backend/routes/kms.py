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
        allow_insecure = bool(data.get('allow_insecure_http', False))
        if vault_addr.startswith('http://') and not allow_insecure:
            return error_response('Vault address must use https:// (set allow_insecure_http=true to override)', status_code=400)
        from backend.utils.validation import validate_webhook_url
        ok_url, url_err = validate_webhook_url(vault_addr)
        if not ok_url:
            return error_response(url_err or 'Invalid Vault address', status_code=400)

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


@kms_bp.route('/api/kms/escrow/split', methods=['POST'])
@require_role('admin')
def split_key_escrow():
    """Split master key (or supplied base64 secret) into M-of-N Shamir shares."""
    import base64
    from flask import g
    session = getattr(g, 'session', None)
    tok = str(getattr(session, 'token', '') or '')
    if getattr(session, 'user_id', None) == 0 and (tok == 'global_api_key' or tok.startswith('api_key:')):
        return error_response("Interactive admin session required for key escrow export", status_code=403)

    data = request.get_json(silent=True) or {}
    try:
        threshold = int(data.get('threshold', 3))
        total_shares = int(data.get('total_shares', 5))
    except (TypeError, ValueError):
        return error_response("threshold and total_shares must be integers", status_code=400)

    secret_b64 = data.get('secret_b64')
    if secret_b64:
        try:
            secret_bytes = base64.b64decode(secret_b64)
        except Exception:
            return error_response("Invalid base64 secret", status_code=400)
    else:
        provider = getattr(current_app, 'key_provider', None) or LocalKeyProvider()
        key_hex = provider.get_active_key_hex() if hasattr(provider, 'get_active_key_hex') else None
        if not key_hex:
            return error_response("No active local master key available", status_code=400)
        secret_bytes = bytes.fromhex(key_hex)

    from backend.utils.shamir import split_secret
    try:
        shares = split_secret(secret_bytes, threshold=threshold, total_shares=total_shares)
    except ValueError as exc:
        return error_response(str(exc), status_code=400)

    db = getattr(current_app, 'db', None)
    if db and hasattr(db, 'add_audit_log'):
        try:
            actor = getattr(session, 'username', None) or 'admin'
            db.add_audit_log(
                action='kms.escrow_split',
                username=actor,
                message=f"Exported {threshold}-of-{total_shares} Shamir escrow shares",
                category='kms',
                detail={'threshold': threshold, 'total_shares': total_shares},
            )
        except Exception:
            pass

    return jsonify({
        'success': True,
        'data': {'threshold': threshold, 'total_shares': total_shares, 'shares': shares},
    })


@kms_bp.route('/api/kms/escrow/verify', methods=['POST'])
@require_role('admin')
def verify_key_escrow():
    """Verify that provided Shamir shares reconstruct a valid checksum without returning secret."""
    data = request.get_json(silent=True) or {}
    shares = data.get('shares')
    if not isinstance(shares, list):
        return error_response("shares must be a list of encoded share strings", status_code=400)
    from backend.utils.shamir import combine_shares
    try:
        secret = combine_shares(shares)
        return jsonify({'success': True, 'data': {'valid': True, 'secret_length': len(secret)}})
    except ValueError as exc:
        return error_response(str(exc), code="invalid_shares", status_code=400)


# ---------------------------------------------------------------------------
# Hardware LTO Encryption (stenc / LTO-AES) Key Lifecycle Endpoints
# ---------------------------------------------------------------------------

def _hw_key_fingerprint(key_hex: str) -> str:
    import hashlib
    return hashlib.sha256(bytes.fromhex(key_hex)).hexdigest()[:16]


def _hw_key_metadata(row) -> dict:
    d = dict(row)
    d.pop('encrypted_key_material', None)
    return d


def _require_interactive_admin():
    from flask import g
    session = getattr(g, 'session', None)
    tok = str(getattr(session, 'token', '') or '')
    if getattr(session, 'user_id', None) == 0 and (tok == 'global_api_key' or tok.startswith('api_key:')):
        return None, error_response("Interactive admin session required for hardware key operations", status_code=403)
    return getattr(session, 'username', None) or 'admin', None


def _load_hw_key_hex(db, key_id: str) -> str:
    row = db._get_conn().execute(
        "SELECT * FROM hardware_encryption_keys WHERE key_id = ?",
        (key_id,),
    ).fetchone()
    if not row:
        raise LookupError(f"Hardware encryption key '{key_id}' not found")
    enc_blob = row['encrypted_key_material']
    if not enc_blob:
        raise ValueError(f"Hardware encryption key '{key_id}' has no local encrypted key material")
    key_hex = decrypt_secret(enc_blob)
    if not key_hex or len(key_hex) != 64:
        raise ValueError("Decrypted hardware key material is invalid")
    return key_hex


@kms_bp.route('/api/kms/hardware-keys', methods=['GET'])
@require_role('admin')
def list_hardware_keys():
    """List hardware LTO encryption key metadata (never returns raw key material)."""
    db = getattr(current_app, 'db', None)
    if not db:
        return error_response("Database unavailable", status_code=503)
    rows = db._get_conn().execute(
        "SELECT key_id, label, provider, fingerprint, rotated_from, status, created_at, updated_at "
        "FROM hardware_encryption_keys ORDER BY created_at DESC"
    ).fetchall()
    return jsonify({'success': True, 'data': {'keys': [_hw_key_metadata(r) for r in rows]}})


@kms_bp.route('/api/kms/hardware-keys/generate', methods=['POST'])
@require_role('admin')
def generate_hardware_key():
    """Generate a new 256-bit LTO hardware encryption key (stored encrypted-at-rest)."""
    import secrets
    import uuid
    actor, denied = _require_interactive_admin()
    if denied:
        return denied
    db = getattr(current_app, 'db', None)
    if not db:
        return error_response("Database unavailable", status_code=503)
    data = request.get_json(silent=True) or {}
    label = str(data.get('label') or '').strip()[:120] or 'LTO Hardware Key'
    key_id = f"hwk-{uuid.uuid4().hex[:16]}"
    raw_hex = secrets.token_hex(32)
    fp = _hw_key_fingerprint(raw_hex)
    provider = db.get_setting('kms_type', 'local') or 'local'
    enc_blob = encrypt_secret(raw_hex)

    conn = db._get_conn()
    conn.execute(
        "INSERT INTO hardware_encryption_keys (key_id, label, provider, fingerprint, encrypted_key_material, status) "
        "VALUES (?, ?, ?, ?, ?, 'active')",
        (key_id, label, provider, fp, enc_blob),
    )
    conn.commit()
    try:
        db.add_audit_log(
            action='kms.hw_key_generated',
            username=actor,
            message=f"Generated hardware LTO encryption key {key_id} ({label})",
            category='kms',
            detail={'key_id': key_id, 'fingerprint': fp, 'provider': provider},
        )
    except Exception:
        pass
    row = conn.execute(
        "SELECT key_id, label, provider, fingerprint, rotated_from, status, created_at, updated_at "
        "FROM hardware_encryption_keys WHERE key_id = ?",
        (key_id,),
    ).fetchone()
    return jsonify({'success': True, 'data': {'key': _hw_key_metadata(row)}}), 201


@kms_bp.route('/api/kms/hardware-keys/<key_id>/rotate', methods=['POST'])
@require_role('admin')
def rotate_hardware_key(key_id: str):
    """Rotate a hardware encryption key while retaining the previous key for recovery."""
    import secrets
    import uuid
    actor, denied = _require_interactive_admin()
    if denied:
        return denied
    db = getattr(current_app, 'db', None)
    if not db:
        return error_response("Database unavailable", status_code=503)
    conn = db._get_conn()
    old_row = conn.execute(
        "SELECT * FROM hardware_encryption_keys WHERE key_id = ?",
        (key_id,),
    ).fetchone()
    if not old_row:
        return error_response("Hardware encryption key not found", code="not_found", status_code=404)
    new_key_id = f"hwk-{uuid.uuid4().hex[:16]}"
    raw_hex = secrets.token_hex(32)
    fp = _hw_key_fingerprint(raw_hex)
    enc_blob = encrypt_secret(raw_hex)
    conn.execute(
        "UPDATE hardware_encryption_keys SET status = 'rotated', updated_at = CURRENT_TIMESTAMP WHERE key_id = ?",
        (key_id,),
    )
    conn.execute(
        "INSERT INTO hardware_encryption_keys (key_id, label, provider, fingerprint, encrypted_key_material, rotated_from, status) "
        "VALUES (?, ?, ?, ?, ?, ?, 'active')",
        (new_key_id, old_row['label'], old_row['provider'], fp, enc_blob, key_id),
    )
    conn.commit()
    try:
        db.add_audit_log(
            action='kms.hw_key_rotated',
            username=actor,
            message=f"Rotated hardware LTO key {key_id} -> {new_key_id}",
            category='kms',
            detail={'old_key_id': key_id, 'new_key_id': new_key_id, 'fingerprint': fp},
        )
    except Exception:
        pass
    new_row = conn.execute(
        "SELECT key_id, label, provider, fingerprint, rotated_from, status, created_at, updated_at "
        "FROM hardware_encryption_keys WHERE key_id = ?",
        (new_key_id,),
    ).fetchone()
    return jsonify({'success': True, 'data': {'key': _hw_key_metadata(new_row)}})


@kms_bp.route('/api/kms/hardware-keys/<key_id>/export', methods=['POST'])
@require_role('admin')
def export_hardware_key(key_id: str):
    """Export a hardware encryption key as Shamir shares or a passphrase-encrypted bundle."""
    import base64
    import json as _json
    import os
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    actor, denied = _require_interactive_admin()
    if denied:
        return denied
    db = getattr(current_app, 'db', None)
    if not db:
        return error_response("Database unavailable", status_code=503)
    try:
        key_hex = _load_hw_key_hex(db, key_id)
    except LookupError as exc:
        return error_response(str(exc), code="not_found", status_code=404)
    except ValueError as exc:
        return error_response(str(exc), status_code=400)

    data = request.get_json(silent=True) or {}
    mode = str(data.get('mode') or 'encrypted').strip().lower()
    fp = _hw_key_fingerprint(key_hex)

    if mode == 'shamir':
        try:
            threshold = int(data.get('threshold', 3))
            total_shares = int(data.get('total_shares', 5))
        except (TypeError, ValueError):
            return error_response("threshold and total_shares must be integers", status_code=400)
        from backend.utils.shamir import split_secret
        try:
            shares = split_secret(bytes.fromhex(key_hex), threshold=threshold, total_shares=total_shares)
        except ValueError as exc:
            return error_response(str(exc), status_code=400)
        payload = {
            'format': 'fossilsafe-hwkey-shamir-v1',
            'key_id': key_id,
            'fingerprint': fp,
            'threshold': threshold,
            'total_shares': total_shares,
            'shares': shares,
        }
    elif mode == 'encrypted':
        passphrase = str(data.get('passphrase') or '')
        if len(passphrase) < 12:
            return error_response("Export passphrase must be at least 12 characters", status_code=400)
        salt = os.urandom(16)
        nonce = os.urandom(12)
        kdf = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1)
        kek = kdf.derive(passphrase.encode('utf-8'))
        aad = _json.dumps({'key_id': key_id, 'fingerprint': fp}, sort_keys=True).encode('utf-8')
        ct = AESGCM(kek).encrypt(nonce, bytes.fromhex(key_hex), aad)
        payload = {
            'format': 'fossilsafe-hwkey-enc-v1',
            'key_id': key_id,
            'fingerprint': fp,
            'salt_b64': base64.b64encode(salt).decode('ascii'),
            'nonce_b64': base64.b64encode(nonce).decode('ascii'),
            'ciphertext_b64': base64.b64encode(ct).decode('ascii'),
        }
    else:
        return error_response("Unsupported export mode (use 'encrypted' or 'shamir')", status_code=400)

    try:
        db.add_audit_log(
            action='kms.hw_key_exported',
            username=actor,
            message=f"Exported hardware LTO key {key_id} using mode={mode}",
            category='kms',
            detail={'key_id': key_id, 'fingerprint': fp, 'mode': mode},
        )
    except Exception:
        pass
    return jsonify({'success': True, 'data': payload})


@kms_bp.route('/api/kms/hardware-keys/import', methods=['POST'])
@require_role('admin')
def import_hardware_key():
    """Import a hardware LTO encryption key from an encrypted bundle, Shamir shares, or manual hex."""
    import base64
    import json as _json
    import uuid
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    actor, denied = _require_interactive_admin()
    if denied:
        return denied
    db = getattr(current_app, 'db', None)
    if not db:
        return error_response("Database unavailable", status_code=503)
    data = request.get_json(silent=True) or {}
    label = str(data.get('label') or '').strip()[:120] or 'Imported LTO Key'
    key_id = str(data.get('key_id') or '').strip() or f"hwk-{uuid.uuid4().hex[:16]}"
    raw_hex = None

    if data.get('shares'):
        from backend.utils.shamir import combine_shares
        try:
            secret = combine_shares(data['shares'])
            raw_hex = secret.hex()
        except ValueError as exc:
            return error_response(f"Invalid Shamir shares: {exc}", status_code=400)
    elif data.get('bundle'):
        bundle = data['bundle']
        passphrase = str(data.get('passphrase') or '')
        if not isinstance(bundle, dict) or bundle.get('format') != 'fossilsafe-hwkey-enc-v1':
            return error_response("Invalid encrypted key bundle format", status_code=400)
        try:
            salt = base64.b64decode(bundle['salt_b64'])
            nonce = base64.b64decode(bundle['nonce_b64'])
            ct = base64.b64decode(bundle['ciphertext_b64'])
            b_key_id = str(bundle.get('key_id') or key_id)
            b_fp = str(bundle.get('fingerprint') or '')
            kdf = Scrypt(salt=salt, length=32, n=2**14, r=8, p=1)
            kek = kdf.derive(passphrase.encode('utf-8'))
            aad = _json.dumps({'key_id': b_key_id, 'fingerprint': b_fp}, sort_keys=True).encode('utf-8')
            raw = AESGCM(kek).decrypt(nonce, ct, aad)
            raw_hex = raw.hex()
            key_id = b_key_id
        except Exception:
            return error_response("Failed to decrypt hardware key bundle (wrong passphrase or corrupted bundle)", status_code=400)
    elif data.get('key_hex'):
        candidate = str(data['key_hex']).strip().lower()
        if len(candidate) != 64 or not all(c in '0123456789abcdef' for c in candidate):
            return error_response("key_hex must be exactly 64 hexadecimal characters (256-bit key)", status_code=400)
        raw_hex = candidate
    else:
        return error_response("Provide 'bundle' + 'passphrase', 'shares', or 'key_hex'", status_code=400)

    if len(raw_hex) != 64:
        return error_response("Reconstructed key must be 256 bits (32 bytes)", status_code=400)

    fp = _hw_key_fingerprint(raw_hex)
    expected_fp = str(data.get('expected_fingerprint') or '').strip().lower()
    if expected_fp and fp != expected_fp:
        return error_response("Imported key fingerprint does not match expected fingerprint", status_code=400)
    import re as _re
    if not _re.fullmatch(r'[A-Za-z0-9._-]{1,64}', key_id):
        return error_response("Invalid key_id (expected 1-64 chars of A-Za-z0-9._-)", status_code=400)

    enc_blob = encrypt_secret(raw_hex)
    conn = db._get_conn()
    existing = conn.execute("SELECT key_id FROM hardware_encryption_keys WHERE key_id = ?", (key_id,)).fetchone()
    if existing:
        return error_response(f"Hardware key '{key_id}' already exists; refusing silent overwrite", code="key_exists", status_code=409)
    conn.execute(
        "INSERT INTO hardware_encryption_keys (key_id, label, provider, fingerprint, encrypted_key_material, status, updated_at) "
        "VALUES (?, ?, 'local', ?, ?, 'active', CURRENT_TIMESTAMP)",
        (key_id, label, fp, enc_blob),
    )
    conn.commit()
    try:
        db.add_audit_log(
            action='kms.hw_key_imported',
            username=actor,
            message=f"Imported hardware LTO key {key_id}",
            category='kms',
            detail={'key_id': key_id, 'fingerprint': fp},
        )
    except Exception:
        pass
    row = conn.execute(
        "SELECT key_id, label, provider, fingerprint, rotated_from, status, created_at, updated_at "
        "FROM hardware_encryption_keys WHERE key_id = ?",
        (key_id,),
    ).fetchone()
    return jsonify({'success': True, 'data': {'key': _hw_key_metadata(row)}}), 201


@kms_bp.route('/api/kms/hardware-keys/<key_id>/unlock-drive', methods=['POST'])
@require_role('admin')
def unlock_drive_with_hardware_key(key_id: str):
    """Load a hardware encryption key into a drive via stenc (never logs raw key)."""
    actor, denied = _require_interactive_admin()
    if denied:
        return denied
    db = getattr(current_app, 'db', None)
    tape_controller = getattr(current_app, 'tape_controller', None)
    if not db or not tape_controller:
        return error_response("Services unavailable", status_code=503)
    data = request.get_json(silent=True) or {}
    drive = int(data.get('drive', 0))
    from backend.drive_reservations import drive_reservations
    res_owner = f"hwkey_unlock:{key_id}"
    acquired, busy_reason = drive_reservations.acquire(drive, "hwkey_unlock", res_owner, detail=key_id)
    if not acquired:
        return error_response(busy_reason or f"Drive {drive} is currently reserved", code="drive_busy", status_code=409)
    try:
        key_hex = _load_hw_key_hex(db, key_id)
        ok = tape_controller.set_hardware_encryption(key_hex, drive=drive)
        if not ok:
            return error_response("Failed to load hardware encryption key into drive", status_code=502)
        try:
            db.add_audit_log(
                action='kms.hw_key_loaded_to_drive',
                username=actor,
                message=f"Loaded hardware key {key_id} onto drive {drive}",
                category='kms',
                detail={'key_id': key_id, 'drive': drive},
            )
        except Exception:
            pass
        return jsonify({'success': True, 'data': {'key_id': key_id, 'drive': drive, 'loaded': True}})
    except LookupError as exc:
        return error_response(str(exc), code="not_found", status_code=404)
    except Exception as exc:
        try:
            tape_controller.disable_hardware_encryption(drive=drive)
        except Exception:
            pass
        return error_response(str(exc), status_code=400)
    finally:
        drive_reservations.release(drive, owner_id=res_owner)


@kms_bp.route('/api/kms/hardware-keys/clear-drive', methods=['POST'])
@require_role('admin')
def clear_drive_hardware_key():
    """Explicitly clear hardware encryption key state from a drive."""
    actor, denied = _require_interactive_admin()
    if denied:
        return denied
    db = getattr(current_app, 'db', None)
    tape_controller = getattr(current_app, 'tape_controller', None)
    if not db or not tape_controller:
        return error_response("Services unavailable", status_code=503)
    data = request.get_json(silent=True) or {}
    try:
        drive = int(data.get('drive', 0))
    except (TypeError, ValueError):
        return error_response("drive must be a non-negative integer", status_code=400)
    if drive < 0:
        return error_response("drive must be a non-negative integer", status_code=400)
    from backend.drive_reservations import drive_reservations
    res_owner = f"hwkey_clear:{drive}"
    acquired, busy_reason = drive_reservations.acquire(drive, "hwkey_clear", res_owner, detail=f"drive {drive}")
    if not acquired:
        return error_response(busy_reason or f"Drive {drive} is currently reserved", code="drive_busy", status_code=409)
    try:
        ok = tape_controller.disable_hardware_encryption(drive=drive)
        if not ok:
            return error_response("Failed to clear hardware encryption key from drive", status_code=502)
        try:
            db.add_audit_log(
                action='kms.hw_key_cleared_from_drive',
                username=actor,
                message=f"Cleared hardware encryption key from drive {drive}",
                category='kms',
                detail={'drive': drive},
            )
        except Exception:
            pass
        return jsonify({'success': True, 'data': {'drive': drive, 'cleared': True}})
    finally:
        drive_reservations.release(drive, owner_id=res_owner)
