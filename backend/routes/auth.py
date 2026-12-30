from flask import Blueprint, current_app, jsonify, g
from flask_wtf.csrf import generate_csrf
from backend.utils.responses import success_response
from backend.utils.encryption import encrypt_secret, decrypt_secret
from backend.rate_limiter import RateLimiter
import base64
import hashlib
import hmac as _hmac
import os
import time
import urllib.parse
from typing import Optional

auth_bp = Blueprint('auth', __name__)
_login_rate_limiter = RateLimiter()


def _audit_auth_event(action: str, username: str, message: str, detail: dict = None) -> None:
    db = getattr(current_app, 'db', None)
    if db and hasattr(db, 'add_audit_log'):
        try:
            db.add_audit_log(
                action=action,
                username=username,
                message=message,
                category='auth',
                detail=detail,
            )
        except Exception:
            pass


def _is_api_key_session(session) -> bool:
    if not session:
        return False
    tok = str(getattr(session, 'token', '') or '')
    return getattr(session, 'user_id', None) == 0 and (tok == 'global_api_key' or tok.startswith('api_key:'))


def _get_api_key_store():
    store = getattr(current_app, 'api_key_store', None)
    if store is not None:
        return store
    db = getattr(current_app, 'db', None)
    if db is not None:
        from backend.api_keys import ApiKeyStore
        store = ApiKeyStore(db)
        current_app.api_key_store = store
        return store
    return None

@auth_bp.route('/api/csrf-token', methods=['GET'])
def get_csrf_token():
    """Get CSRF token for frontend"""
    csrf_enabled = current_app.config.get('WTF_CSRF_ENABLED', True)
    
    if not csrf_enabled:
        return jsonify({
            'success': True,
            'request_id': getattr(g, 'request_id', None),
            'csrf_token': None,
            'csrf_enabled': False,
            'data': {'csrf_token': None, 'csrf_enabled': False},
        })
        
    try:
        token = generate_csrf()
        return jsonify({
            'success': True,
            'request_id': getattr(g, 'request_id', None),
            'csrf_token': token,
            'csrf_enabled': True,
            'data': {'csrf_token': token, 'csrf_enabled': True},
        })
    except Exception:
        return jsonify({
            'success': True,
            'request_id': getattr(g, 'request_id', None),
            'csrf_token': None,
            'csrf_enabled': False,
            'data': {'csrf_token': None, 'csrf_enabled': False},
        })

# --- SSO / OIDC Implementation ---
import requests
import secrets
import json
from flask import request, redirect, url_for, session as flask_session
from backend.auth import get_auth_manager, require_admin, require_auth, require_auth_allow_pending_2fa
from backend.utils.responses import error_response

def get_oidc_config(db):
    """Retrieve OIDC config from settings."""
    row = db.execute("SELECT value FROM settings WHERE key = 'oidc_config'").fetchone()
    if row and row['value']:
        cfg = json.loads(row['value'])
        if isinstance(cfg, dict) and cfg.get('client_secret'):
            cfg['client_secret'] = decrypt_secret(cfg['client_secret'])
        return cfg
    return None

def save_oidc_config(db, config):
    """Save OIDC config to settings."""
    db.execute(
        "INSERT INTO settings (key, value) VALUES ('oidc_config', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (json.dumps(config),)
    )
    db.commit()

@auth_bp.route('/api/auth/sso/config', methods=['GET'])
def get_sso_config():
    """Get current SSO configuration (Publicly accessible for login screen)."""
    from backend.auth import get_auth_manager
    auth_mgr = get_auth_manager()
    if not auth_mgr:
        return error_response("Auth subsystem not initialized", status_code=500)
    
    config = get_oidc_config(auth_mgr.db)
    if not config:
        return success_response(data={'enabled': False})
    
    # Don't return the client secret
    safe_config = config.copy()
    if 'client_secret' in safe_config:
        safe_config['client_secret'] = '********'
        
    return success_response(data=safe_config)

def _b64url_decode(data: str) -> bytes:
    padding = '=' * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + padding)


def _jwk_to_public_key(jwk: dict):
    from cryptography.hazmat.primitives.asymmetric import rsa, ec, ed25519
    kty = jwk.get('kty')
    if kty == 'RSA':
        n = int.from_bytes(_b64url_decode(jwk['n']), 'big')
        e = int.from_bytes(_b64url_decode(jwk['e']), 'big')
        return rsa.RSAPublicNumbers(e, n).public_key()
    if kty == 'EC':
        crv_map = {
            'P-256': ec.SECP256R1(),
            'P-384': ec.SECP384R1(),
            'P-521': ec.SECP521R1(),
        }
        curve = crv_map.get(jwk.get('crv'))
        if not curve:
            raise ValueError(f"Unsupported EC curve: {jwk.get('crv')}")
        x = int.from_bytes(_b64url_decode(jwk['x']), 'big')
        y = int.from_bytes(_b64url_decode(jwk['y']), 'big')
        return ec.EllipticCurvePublicNumbers(x, y, curve).public_key()
    if kty == 'OKP' and jwk.get('crv') == 'Ed25519':
        return ed25519.Ed25519PublicKey.from_public_bytes(_b64url_decode(jwk['x']))
    raise ValueError(f"Unsupported JWK key type: {kty}")


def _verify_jwt_signature(signing_input: bytes, signature: bytes, alg: str, pub_key) -> None:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import padding, ec, ed25519
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

    hash_algs = {'256': hashes.SHA256(), '384': hashes.SHA384(), '512': hashes.SHA512()}
    if alg in ('RS256', 'RS384', 'RS512'):
        pub_key.verify(signature, signing_input, padding.PKCS1v15(), hash_algs[alg[2:]])
        return
    if alg in ('PS256', 'PS384', 'PS512'):
        h_alg = hash_algs[alg[2:]]
        pub_key.verify(
            signature,
            signing_input,
            padding.PSS(mgf=padding.MGF1(h_alg), salt_length=h_alg.digest_size),
            h_alg,
        )
        return
    if alg in ('ES256', 'ES384', 'ES512'):
        h_alg = hash_algs[alg[2:]]
        coord_size = (pub_key.curve.key_size + 7) // 8
        if len(signature) != coord_size * 2:
            raise ValueError("Invalid ECDSA signature length")
        r = int.from_bytes(signature[:coord_size], 'big')
        s = int.from_bytes(signature[coord_size:], 'big')
        pub_key.verify(encode_dss_signature(r, s), signing_input, ec.ECDSA(h_alg))
        return
    if alg == 'EdDSA' and isinstance(pub_key, ed25519.Ed25519PublicKey):
        pub_key.verify(signature, signing_input)
        return
    raise ValueError(f"Unsupported JWT signature algorithm: {alg}")


def _verify_oidc_id_token(id_token: str, config: dict, expected_nonce: Optional[str]) -> dict:
    """Validate OIDC id_token JWT signature via JWKS and verify claims strictly."""
    if not id_token or not isinstance(id_token, str):
        raise ValueError("Missing OIDC id_token")
    parts = id_token.split('.')
    if len(parts) != 3:
        raise ValueError("Malformed JWT")
    header_b64, payload_b64, sig_b64 = parts
    header = json.loads(_b64url_decode(header_b64).decode('utf-8'))
    claims = json.loads(_b64url_decode(payload_b64).decode('utf-8'))

    alg = header.get('alg', '')
    if not alg or alg.lower() == 'none' or alg.startswith('HS'):
        raise ValueError(f"Rejected JWT algorithm: {alg}")

    jwks_uri = config.get('jwks_uri')
    if not jwks_uri:
        raise ValueError("OIDC configuration missing jwks_uri")
    from backend.utils.validation import validate_webhook_url
    valid_jwks, jwks_err = validate_webhook_url(jwks_uri)
    if not valid_jwks:
        raise ValueError(jwks_err or "Invalid jwks_uri")

    jwks_resp = requests.get(jwks_uri, timeout=5, allow_redirects=False)
    jwks_resp.raise_for_status()
    jwks = jwks_resp.json()
    keys = jwks.get('keys', [])
    if not isinstance(keys, list) or not keys:
        raise ValueError("Empty JWKS keyset")

    kid = header.get('kid')
    candidates = [k for k in keys if (kid is None or k.get('kid') == kid)]
    if not candidates:
        raise ValueError(f"No matching JWKS key for kid={kid}")

    signing_input = f"{header_b64}.{payload_b64}".encode('ascii')
    signature = _b64url_decode(sig_b64)

    verified = False
    last_err = None
    for jwk in candidates:
        try:
            pub_key = _jwk_to_public_key(jwk)
            _verify_jwt_signature(signing_input, signature, alg, pub_key)
            verified = True
            break
        except Exception as exc:
            last_err = exc
    if not verified:
        raise ValueError(f"ID token signature verification failed: {last_err}")

    now = int(time.time())
    exp = claims.get('exp')
    if not isinstance(exp, (int, float)) or exp < now - 60:
        raise ValueError("ID token expired")
    nbf = claims.get('nbf')
    if isinstance(nbf, (int, float)) and nbf > now + 60:
        raise ValueError("ID token not yet valid")

    issuer = (config.get('issuer') or '').rstrip('/')
    claim_iss = (claims.get('iss') or '').rstrip('/')
    if not issuer or not _hmac.compare_digest(claim_iss, issuer):
        raise ValueError("ID token issuer mismatch")

    aud = claims.get('aud')
    client_id = config.get('client_id') or ''
    if isinstance(aud, list):
        if client_id not in aud:
            raise ValueError("ID token audience mismatch")
        if len(aud) > 1 and claims.get('azp') != client_id:
            raise ValueError("ID token azp mismatch")
    elif aud != client_id:
        raise ValueError("ID token audience mismatch")

    if not expected_nonce or not isinstance(claims.get('nonce'), str) or not _hmac.compare_digest(claims['nonce'], expected_nonce):
        raise ValueError("ID token nonce mismatch")

    if not claims.get('sub'):
        raise ValueError("ID token missing subject")
    return claims


@auth_bp.route('/api/auth/sso/config', methods=['POST'])
@require_admin
def update_sso_config():
    """Update SSO configuration."""
    auth_mgr = get_auth_manager()
    if not auth_mgr:
        return error_response("Auth subsystem not initialized", status_code=500)
        
    data = request.json
    issuer = data.get('issuer')
    client_id = data.get('client_id')
    client_secret = data.get('client_secret')
    enabled = data.get('enabled', False)
    
    groups_claim = data.get('groups_claim', 'groups')
    role_map = data.get('role_map', {}) # Dict of { "group_name": "role" }
    
    if not issuer or not client_id:
        return error_response("Issuer and Client ID are required")

    from backend.utils.validation import validate_webhook_url
    valid_issuer, issuer_err = validate_webhook_url(issuer)
    if not valid_issuer:
        return error_response(issuer_err or "Invalid issuer URL", status_code=400)

    # If client_secret is masked, fetch existing to preserve it
    current_config = get_oidc_config(auth_mgr.db) or {}
    if client_secret == '********' and 'client_secret' in current_config:
        client_secret = current_config['client_secret']

    # Auto-discovery
    try:
        discovery_url = f"{issuer.rstrip('/')}/.well-known/openid-configuration"
        resp = requests.get(discovery_url, timeout=5, allow_redirects=False)
        resp.raise_for_status()
        provider_config = resp.json()
    except Exception as e:
         # Fallback or strict error? Let's verify discovery works as a validation step.
         return error_response(f"OIDC Discovery failed for {issuer}: {str(e)}")

    for ep_name in ('authorization_endpoint', 'token_endpoint', 'userinfo_endpoint', 'jwks_uri'):
        ep_url = provider_config.get(ep_name)
        if ep_name in ('authorization_endpoint', 'token_endpoint', 'jwks_uri') and not ep_url:
            return error_response(f"OIDC Discovery response missing required {ep_name}", status_code=400)
        if ep_url:
            ok_ep, err_ep = validate_webhook_url(ep_url)
            if not ok_ep:
                return error_response(err_ep or f"Invalid OIDC {ep_name}", status_code=400)

    new_config = {
        'enabled': enabled,
        'issuer': issuer,
        'client_id': client_id,
        'client_secret': encrypt_secret(client_secret) if client_secret else '',
        'groups_claim': groups_claim,
        'role_map': json.dumps(role_map) if isinstance(role_map, dict) else role_map,
        'authorization_endpoint': provider_config.get('authorization_endpoint'),
        'token_endpoint': provider_config.get('token_endpoint'),
        'userinfo_endpoint': provider_config.get('userinfo_endpoint'),
        'jwks_uri': provider_config.get('jwks_uri')
    }
    
    save_oidc_config(auth_mgr.db, new_config)
    return success_response(message="SSO configuration saved")

@auth_bp.route('/api/auth/sso/login', methods=['GET'])
def sso_login():
    """Start SSO login flow."""
    auth_mgr = get_auth_manager()
    config = get_oidc_config(auth_mgr.db)
    
    if not config or not config.get('enabled'):
        return error_response("SSO is not enabled", status_code=400)
        
    # Generate state and nonce
    state = secrets.token_urlsafe(16)
    nonce = secrets.token_urlsafe(16)
    
    # Store state in backend-side session (requires standard Flask session setup)
    # Since we are using token-based mostly, we might rely on a cookie for the callback
    # For now, let's assume we can use flask_session (signed cookie)
    flask_session['oidc_state'] = state
    flask_session['oidc_nonce'] = nonce
    
    # Build redirect URL safely
    redirect_uri = url_for('auth.sso_callback', _external=True)
    params = urllib.parse.urlencode({
        'client_id': config['client_id'],
        'response_type': 'code',
        'scope': 'openid email profile',
        'redirect_uri': redirect_uri,
        'state': state,
        'nonce': nonce,
    })
    auth_url = f"{config['authorization_endpoint']}?{params}"

    return redirect(auth_url)

@auth_bp.route('/api/auth/sso/callback', methods=['GET'])
def sso_callback():
    """Handle SSO callback."""
    error = request.args.get('error')
    if error:
        encoded_error = urllib.parse.quote(str(error), safe='')
        return redirect(f"/?error=sso_failed&details={encoded_error}")
        
    code = request.args.get('code')
    state = request.args.get('state')
    
    if not code or not state:
         return redirect("/?error=sso_invalid_request")
         
    # Verify state and nonce (one-time use)
    stored_state = flask_session.pop('oidc_state', None)
    expected_nonce = flask_session.pop('oidc_nonce', None)
    if not stored_state or not _hmac.compare_digest(str(state), str(stored_state)):
        return redirect("/?error=sso_state_mismatch")
        
    auth_mgr = get_auth_manager()
    config = get_oidc_config(auth_mgr.db)
    
    if not config:
        return redirect("/?error=sso_config_missing")

    redirect_uri = url_for('auth.sso_callback', _external=True)
    
    # Exchange code for token and strictly validate OIDC ID token
    try:
        from backend.utils.validation import validate_webhook_url
        ok_tok, _ = validate_webhook_url(config.get('token_endpoint', ''))
        if not ok_tok:
            return redirect("/?error=sso_invalid_endpoint")

        token_resp = requests.post(
            config['token_endpoint'],
            data={
                'grant_type': 'authorization_code',
                'code': code,
                'redirect_uri': redirect_uri,
                'client_id': config['client_id'],
                'client_secret': config['client_secret'],
            },
            headers={'Accept': 'application/json'},
            timeout=10,
            allow_redirects=False,
        )
        token_resp.raise_for_status()
        tokens = token_resp.json()

        id_claims = _verify_oidc_id_token(tokens.get('id_token'), config, expected_nonce)
        access_token = tokens.get('access_token')
        user_info = dict(id_claims)

        userinfo_ep = config.get('userinfo_endpoint')
        if userinfo_ep and access_token:
            ok_ui, _ = validate_webhook_url(userinfo_ep)
            if not ok_ui:
                return redirect("/?error=sso_invalid_endpoint")
            user_resp = requests.get(
                userinfo_ep,
                headers={'Authorization': f"Bearer {access_token}"},
                timeout=10,
                allow_redirects=False,
            )
            user_resp.raise_for_status()
            fetched_info = user_resp.json()
            if fetched_info.get('sub') and fetched_info['sub'] != id_claims['sub']:
                return redirect("/?error=sso_subject_mismatch")
            user_info.update(fetched_info)

    except Exception as e:
        print(f"SSO Token Exchange Error: {e}")
        return redirect("/?error=sso_token_exchange_failed")
    
    # Map user
    sso_id = user_info.get('sub')
    email = user_info.get('email')
    username = user_info.get('preferred_username', email)
    
    if not sso_id or not username:
        return redirect("/?error=sso_user_info_incomplete")
        
    # --- Role Mapping Logic ---
    # Default to 'viewer'
    assigned_role = 'viewer'
    
    # Get role mapping config
    role_map_json = config.get('role_map', '{}')
    groups_claim = config.get('groups_claim', 'groups')
    
    try:
        role_map = json.loads(role_map_json)
        # Extract user groups from claims
        # Handling dot-notation for nested claims could be added (e.g. 'realm_access.roles')
        # For now, simplistic check on top-level or 'groups'
        user_groups = user_info.get(groups_claim, [])
        if isinstance(user_groups, str):
            user_groups = [user_groups]
            
        # Check against map
        # Priority: Admin > Operator > Viewer
        for group in user_groups:
            mapped = role_map.get(str(group))
            if mapped == 'admin':
                assigned_role = 'admin'
                break # Max privilege found
            elif mapped == 'operator' and assigned_role != 'admin':
                assigned_role = 'operator'
            # viewer is default
            
    except Exception as e:
        print(f"Role Mapping Error: {e}")
        # Fallback to viewer on error
    
    # Check if user exists
    user = auth_mgr.get_sso_user(config['issuer'], sso_id)
    
    if not user:
        # Check if username exists (legacy match)
        existing = auth_mgr.get_user(username)
        if existing:
            # Link accounts? For now, we fail safe or auto-provision.
            pass 
            
        # JIT Provisioning
        user_id = auth_mgr.create_sso_user(username, config['issuer'], sso_id, role=assigned_role)
        if not user_id:
             return redirect("/?error=sso_provision_failed")
        user = auth_mgr.get_user_by_id(user_id)
    else:
        # Update role on login if it changed (and we entrust the IdP)
        # Only if the mapped role is "stronger" or explicit sync is desired?
        # Let's enforcing sync:
        if user.role != assigned_role:
             auth_mgr.update_user_role(user.id, assigned_role)
             user.role = assigned_role 
             
    # Login
    # Security Enforcement: If the user has a native TOTP secret, they must verify it
    # even if logged in via SSO. Marking has_2fa=False if user.totp_secret is present
    # forces native 2FA verification path.
    requires_native_2fa = bool(user.totp_secret)
    
    try:
        session_token = auth_mgr.login_sso_user(user, has_2fa=not requires_native_2fa)
    except ValueError:
        return redirect("/?error=account_disabled")
        
    # Redirect to frontend with token
    # We set a cookie because the frontend is SPA and we came from a full redirect
    # Or we redirect to /?token=XVZ... and let frontend grab it
    
    is_https = request.is_secure or request.headers.get('X-Forwarded-Proto') == 'https'
    resp = redirect("/")
    resp.set_cookie('session_token', session_token, max_age=86400, secure=is_https, httponly=True, samesite='Lax')
    resp.delete_cookie('sso_token', samesite='Lax')

    return resp

# --- Standard Auth Routes ---

@auth_bp.route('/api/auth/login', methods=['POST'])
def login():
    """Authenticate and create session."""
    try:
        data = request.json or {}
        username = data.get('username')
        password = data.get('password')
        totp_code = data.get('totp_code')
        
        if not username or not password:
             return error_response("Username and password are required", status_code=400)

        client_ip = request.remote_addr or 'unknown'
        limiter_key = f"{client_ip}:{username}"
        ip_limiter_key = f"ip:{client_ip}"
        allowed, limit_msg = _login_rate_limiter.check_rate_limit(limiter_key)
        if not allowed:
             return error_response(limit_msg, code="rate_limit_exceeded", status_code=429)
        ip_allowed, ip_limit_msg = _login_rate_limiter.check_rate_limit(ip_limiter_key, max_attempts=20)
        if not ip_allowed:
             return error_response(ip_limit_msg, code="rate_limit_exceeded", status_code=429)

        auth_mgr = get_auth_manager()
        if not auth_mgr:
             return error_response("Auth subsystem not initialized", status_code=500)
        user = auth_mgr.get_user(username)
        
        if not user or not user.is_active:
             _login_rate_limiter.record_attempt(limiter_key)
             _login_rate_limiter.record_attempt(ip_limiter_key)
             return error_response("Invalid username or password", status_code=401)
             
        # Verify password once
        if not auth_mgr.verify_password(password, user.password_hash):
             _login_rate_limiter.record_attempt(limiter_key)
             _login_rate_limiter.record_attempt(ip_limiter_key)
             return error_response("Invalid username or password", status_code=401)
             
        # Check 2FA (TOTP or single-use recovery code)
        if user.totp_secret:
            if not totp_code:
                # Return 2FA required hint
                return jsonify({
                    'success': False, 
                    'error': '2FA code required',
                    'require_2fa': True 
                }), 401
            
            if not auth_mgr.verify_2fa(user.id, totp_code):
                if auth_mgr.verify_recovery_code(user.id, totp_code):
                    _audit_auth_event(
                        'auth.recovery_code_used',
                        user.username,
                        f"User {user.username} completed login using a recovery code",
                        {'user_id': user.id, 'remaining_codes': auth_mgr.count_unused_recovery_codes(user.id)},
                    )
                else:
                    _login_rate_limiter.record_attempt(limiter_key)
                    _login_rate_limiter.record_attempt(ip_limiter_key)
                    return error_response("Invalid 2FA code", status_code=401)

        _login_rate_limiter.clear_attempts(limiter_key)
        token = auth_mgr.create_session_for_user(user, has_2fa=bool(user.totp_secret))
        if not token:
             return error_response("Login failed", status_code=401)
             
        resp, status = success_response(data={
            'token': token,
            'username': user.username,
            'role': user.role,
            'id': user.id,
            'has_2fa': bool(user.totp_secret)
        })
        is_https = request.is_secure or request.headers.get('X-Forwarded-Proto') == 'https'
        resp.set_cookie('session_token', token, max_age=86400, secure=is_https, httponly=True, samesite='Lax')
        return resp, status
        
    except Exception as e:
        return error_response(str(e))

@auth_bp.route('/api/auth/logout', methods=['POST'])
def logout():
    """Clear session."""
    auth_mgr = get_auth_manager()
    auth_header = request.headers.get('Authorization', '')
    token = None
    if auth_header.startswith('Bearer '):
        token = auth_header[7:]
    elif request.cookies.get('session_token'):
        token = request.cookies.get('session_token')
    
    if token and auth_mgr:
        auth_mgr.logout(token)
        try:
            from backend.utils.socketio_auth import revoke_socketio_sessions
            revoke_socketio_sessions(getattr(current_app, 'socketio', None), token=token)
        except Exception:
            pass
        
    resp, status = success_response(message="Logged out")
    resp.delete_cookie('session_token', samesite='Lax')
    resp.delete_cookie('sso_token', samesite='Lax')
    return resp, status

def _extract_session_token() -> Optional[str]:
    auth_header = request.headers.get('Authorization', '')
    if auth_header.startswith('Bearer '):
        return auth_header[7:]
    return request.cookies.get('session_token')


@auth_bp.route('/api/auth/me', methods=['GET'])
def get_me():
    """Get current user info (including pending 2FA completion state)."""
    auth_mgr = get_auth_manager()
    if not auth_mgr:
        return error_response("Authentication system unavailable", status_code=503)

    session = getattr(g, 'session', None)
    if session is None:
        token = _extract_session_token()
        if not token:
            return error_response("Authentication required", status_code=401)
        session = auth_mgr.validate_session(token, allow_pending_2fa=True)
        if not session:
            return error_response("Invalid or expired session", status_code=401)
        g.session = session

    if _is_api_key_session(session):
        role = getattr(session, 'role', 'viewer')
        is_global = getattr(session, 'token', None) == 'global_api_key'
        return success_response(data={
            'id': 0,
            'username': 'system' if is_global else 'api-key',
            'role': 'admin' if is_global else role,
            'has_2fa': True,
            'two_factor_verified': True,
            'require_2fa': False,
            'is_api_key': True,
        })

    user = auth_mgr.get_user_by_id(session.user_id)
    if not user or not getattr(user, 'is_active', True):
        return error_response("Not authenticated", status_code=401)

    has_totp = bool(user.totp_secret)
    pending_2fa = bool(has_totp and not session.has_2fa)
    return success_response(data={
        'id': user.id,
        'username': user.username,
        'role': user.role,
        'has_2fa': has_totp,
        'two_factor_verified': not pending_2fa,
        'require_2fa': pending_2fa,
    })

# --- 2FA Management ---

@auth_bp.route('/api/auth/2fa/verify', methods=['POST'])
@require_auth_allow_pending_2fa
def verify_pending_2fa():
    """Complete second-factor TOTP verification for a pending authenticated session (e.g. post-SSO)."""
    auth_mgr = get_auth_manager()
    if not auth_mgr:
        return error_response("Authentication system unavailable", status_code=503)

    token = _extract_session_token()
    if not token:
        return error_response("Authentication required", status_code=401)

    session = auth_mgr.validate_session(token, allow_pending_2fa=True)
    if not session:
        return error_response("Invalid or expired session", status_code=401)

    user = auth_mgr.get_user_by_id(session.user_id)
    if not user or not getattr(user, 'is_active', True):
        return error_response("Not authenticated", status_code=401)

    client_ip = request.remote_addr or "unknown"
    allowed, lock_msg = _login_rate_limiter.check_rate_limit(f"2fa:{user.id}:{client_ip}")
    if not allowed:
        return error_response(lock_msg or "Too many failed 2FA attempts", status_code=429)

    data = request.get_json(silent=True) or {}
    code = str(data.get('code') or data.get('totp_code') or '').strip()
    if not code:
        return error_response("2FA code is required", status_code=400)

    if not user.totp_secret:
        auth_mgr.complete_session_2fa(token)
        return success_response(data={'token': token, 'has_2fa': False})

    import pyotp
    if not pyotp.TOTP(user.totp_secret).verify(code, valid_window=1):
        if auth_mgr.verify_recovery_code(user.id, code):
            _audit_auth_event(
                'auth.recovery_code_used',
                user.username,
                f"User {user.username} completed 2FA verification using a recovery code",
                {'user_id': user.id, 'remaining_codes': auth_mgr.count_unused_recovery_codes(user.id)},
            )
        else:
            _login_rate_limiter.record_attempt(f"2fa:{user.id}:{client_ip}")
            return error_response("Invalid verification code", status_code=401)

    _login_rate_limiter.clear_attempts(f"2fa:{user.id}:{client_ip}")
    auth_mgr.complete_session_2fa(token)
    return success_response(
        data={
            'token': token,
            'user': {'id': user.id, 'username': user.username, 'role': user.role, 'has_2fa': True},
            'has_2fa': True,
        },
        message="2FA verification complete",
    )


@auth_bp.route('/api/auth/2fa/setup', methods=['POST'])
@require_auth
def setup_2fa():
    auth_mgr = get_auth_manager()
    user = auth_mgr.get_current_user()
    if not user:
        return error_response("Not authenticated", status_code=401)
        
    secret, uri = auth_mgr.generate_totp_secret(user.id)
    return success_response(data={
        'secret': secret,
        'provisioning_uri': uri 
    })

@auth_bp.route('/api/auth/2fa/enable', methods=['POST'])
@require_auth
def enable_2fa():
    auth_mgr = get_auth_manager()
    user = auth_mgr.get_current_user()
    if not user:
        return error_response("Not authenticated", status_code=401)
        
    data = request.json or {}
    secret = data.get('secret')
    code = data.get('code')
    
    if not secret or not code:
        return error_response("Secret and code are required", status_code=400)
        
    # TEST_MODE check removed for security hardening
    # If tests need to enable 2FA, they must provide a valid code.

    if auth_mgr.enable_2fa(user.id, secret, code):
        recovery_codes = auth_mgr.generate_recovery_codes(user.id)
        _audit_auth_event('auth.2fa_enabled', user.username, f"2FA enabled for {user.username}", {'user_id': user.id})
        return success_response(
            data={'recovery_codes': recovery_codes},
            message="2FA enabled",
        )
    else:
        return error_response("Invalid verification code", status_code=400)


@auth_bp.route('/api/auth/2fa/recovery-codes/status', methods=['GET'])
@require_auth
def recovery_codes_status():
    auth_mgr = get_auth_manager()
    user = auth_mgr.get_current_user()
    if not user:
        return error_response("Not authenticated", status_code=401)
    return success_response(data={'remaining': auth_mgr.count_unused_recovery_codes(user.id)})


@auth_bp.route('/api/auth/2fa/recovery-codes', methods=['POST'])
@require_auth
def regenerate_recovery_codes():
    auth_mgr = get_auth_manager()
    if _is_api_key_session(getattr(g, 'session', None)):
        return error_response("Interactive user session required", status_code=403)
    user = auth_mgr.get_current_user()
    if not user:
        return error_response("Not authenticated", status_code=401)
    if not user.totp_secret:
        return error_response("2FA is not enabled", status_code=400)

    data = request.get_json(silent=True) or {}
    password = data.get('password')
    totp_code = str(data.get('code') or data.get('totp_code') or '').strip()
    if not password or not auth_mgr.verify_password(password, user.password_hash):
        return error_response("Valid current password is required", status_code=401)
    if not totp_code or not auth_mgr.verify_2fa(user.id, totp_code):
        return error_response("Valid TOTP code is required", status_code=401)

    recovery_codes = auth_mgr.generate_recovery_codes(user.id)
    _audit_auth_event(
        'auth.recovery_codes_regenerated',
        user.username,
        f"Recovery codes regenerated for {user.username}",
        {'user_id': user.id},
    )
    return success_response(
        data={'recovery_codes': recovery_codes, 'remaining': len(recovery_codes)},
        message="Recovery codes regenerated",
    )


@auth_bp.route('/api/auth/change-password', methods=['POST'])
@require_auth
def change_own_password():
    auth_mgr = get_auth_manager()
    session = getattr(g, 'session', None)
    if _is_api_key_session(session):
        return error_response("API key sessions cannot change passwords", status_code=403)
    user = auth_mgr.get_current_user()
    if not user:
        return error_response("Not authenticated", status_code=401)
    if getattr(user, 'sso_provider', None):
        return error_response("SSO-managed accounts cannot change password locally", status_code=400)

    limiter_key = f"pwchange:{user.id}"
    allowed, lock_msg = _login_rate_limiter.check_rate_limit(limiter_key)
    if not allowed:
        return error_response(lock_msg or "Too many failed attempts", status_code=429)

    data = request.get_json(silent=True) or {}
    current_password = data.get('current_password')
    new_password = data.get('new_password')
    if not isinstance(current_password, str) or not current_password:
        return error_response("current_password is required", status_code=400)
    if not isinstance(new_password, str) or not new_password:
        return error_response("new_password is required", status_code=400)

    if not auth_mgr.verify_password(current_password, user.password_hash):
        _login_rate_limiter.record_attempt(limiter_key)
        return error_response("Current password is incorrect", status_code=401)

    _login_rate_limiter.clear_attempts(limiter_key)
    if not auth_mgr.change_password(user.id, new_password):
        return error_response("Failed to change password", status_code=500)

    _audit_auth_event(
        'auth.password_changed',
        user.username,
        f"User {user.username} changed their password",
        {'user_id': user.id},
    )
    resp, status = success_response(message="Password changed; please log in again")
    is_https = request.is_secure or request.headers.get('X-Forwarded-Proto') == 'https'
    resp.set_cookie('session_token', '', max_age=0, expires=0, secure=is_https, httponly=True, samesite='Lax')
    return resp, status

@auth_bp.route('/api/auth/2fa/disable', methods=['POST'])
@require_auth
def disable_2fa():
    auth_mgr = get_auth_manager()
    user = auth_mgr.get_current_user()
    if not user:
        return error_response("Not authenticated", status_code=401)

    data = request.get_json() or {}
    password = data.get('password')
    totp_code = data.get('code') or data.get('totp_code')
    if not password or not auth_mgr.verify_password(password, user.password_hash):
        return error_response("Current password is required to disable 2FA", status_code=401)
    if user.totp_secret:
        if not totp_code or not auth_mgr.verify_2fa(user.id, str(totp_code)):
            return error_response("Valid 2FA code is required to disable 2FA", status_code=401)

    if auth_mgr.disable_2fa(user.id):
        return success_response(message="2FA disabled")
    else:
        return error_response("Failed to disable 2FA")

# --- User Management (Admin Only) ---

@auth_bp.route('/api/auth/users', methods=['GET'])
@require_admin
def list_users():
    auth_mgr = get_auth_manager()
    users = auth_mgr.list_users()
    return success_response(data={'users': users})

@auth_bp.route('/api/auth/users', methods=['POST'])
@require_admin
def create_user():
    auth_mgr = get_auth_manager()
    data = request.json or {}
    username = data.get('username')
    password = data.get('password')
    role = data.get('role', 'viewer')
    
    if not username or not password:
        return error_response("Username and password are required", status_code=400)
        
    user_id = auth_mgr.create_user(username, password, role)
    if user_id:
        return success_response(data={'user_id': user_id}, status_code=201)
    else:
        return error_response("Failed to create user (maybe username exists?)")

@auth_bp.route('/api/auth/users/<int:user_id>', methods=['PUT'])
@require_admin
def update_user(user_id):
    auth_mgr = get_auth_manager()
    data = request.json or {}
    role = data.get('role')
    is_active = data.get('is_active')
    
    if auth_mgr.update_user(user_id, role=role, is_active=is_active):
        return success_response(message="User updated")
    else:
        return error_response("Failed to update user")

@auth_bp.route('/api/auth/users/<int:user_id>', methods=['DELETE'])
@require_admin
def delete_user(user_id):
    auth_mgr = get_auth_manager()
    if auth_mgr.delete_user(user_id):
        return success_response(message="User deleted")
    else:
        return error_response("Failed to delete user")
@auth_bp.route('/api/auth/users/<int:user_id>/disable-2fa', methods=['POST'])
@require_admin
def admin_disable_2fa(user_id):
    auth_mgr = get_auth_manager()
    if auth_mgr.disable_2fa(user_id):
        _audit_auth_event('auth.admin_2fa_disabled', _actor_name(), f"Admin disabled 2FA for user #{user_id}", {'target_user_id': user_id})
        return success_response(message="2FA disabled for user")
    else:
        return error_response("Failed to disable 2FA")


def _actor_name() -> str:
    session = getattr(g, 'session', None)
    auth_mgr = get_auth_manager()
    if session and getattr(session, 'user_id', 0) and auth_mgr:
        u = auth_mgr.get_user_by_id(session.user_id)
        if u:
            return u.username
    return 'system'


@auth_bp.route('/api/auth/users/<int:user_id>/reset-password', methods=['POST'])
@require_admin
def admin_reset_password(user_id):
    if user_id <= 0:
        return error_response("Invalid user ID", status_code=400)
    auth_mgr = get_auth_manager()
    target = auth_mgr.get_user_by_id(user_id)
    if not target:
        return error_response("User not found", status_code=404)
    data = request.get_json(silent=True) or {}
    new_password = data.get('new_password')
    if not isinstance(new_password, str) or not new_password:
        return error_response("new_password is required", status_code=400)
    if not auth_mgr.change_password(user_id, new_password):
        return error_response("Failed to reset password", status_code=500)
    _audit_auth_event(
        'auth.admin_password_reset',
        _actor_name(),
        f"Admin reset password for user {target.username}",
        {'target_user_id': user_id},
    )
    return success_response(message="Password reset successfully")


@auth_bp.route('/api/auth/api-keys', methods=['GET'])
@require_admin
def list_api_keys():
    if _is_api_key_session(getattr(g, 'session', None)):
        return error_response("Interactive user session required to manage API keys", status_code=403)
    store = _get_api_key_store()
    if store is None:
        return error_response("API key store unavailable", status_code=503)
    return success_response(data={'api_keys': store.list()})


@auth_bp.route('/api/auth/api-keys', methods=['POST'])
@require_admin
def create_api_key():
    session = getattr(g, 'session', None)
    if _is_api_key_session(session):
        return error_response("Interactive user session required to create API keys", status_code=403)
    store = _get_api_key_store()
    if store is None:
        return error_response("API key store unavailable", status_code=503)
    data = request.get_json(silent=True) or {}
    name = data.get('name')
    role = data.get('role', 'viewer')
    expires_in_days = data.get('expires_in_days')
    try:
        record, plaintext = store.create(
            name=name,
            role=role,
            expires_in_days=expires_in_days,
            created_by=getattr(session, 'user_id', None),
        )
    except ValueError as exc:
        return error_response(str(exc), status_code=400)
    _audit_auth_event(
        'auth.api_key_created',
        _actor_name(),
        f"Created API key '{record['name']}' (prefix {record['key_prefix']}, role {record['role']})",
        {'api_key_id': record['id'], 'role': record['role'], 'key_prefix': record['key_prefix']},
    )
    return success_response(data={'api_key': record, 'key': plaintext}, status_code=201)


@auth_bp.route('/api/auth/api-keys/<int:key_id>', methods=['DELETE'])
@require_admin
def revoke_api_key(key_id):
    if _is_api_key_session(getattr(g, 'session', None)):
        return error_response("Interactive user session required to revoke API keys", status_code=403)
    store = _get_api_key_store()
    if store is None:
        return error_response("API key store unavailable", status_code=503)
    if not store.revoke(key_id):
        return error_response("API key not found or already revoked", status_code=404)
    _audit_auth_event(
        'auth.api_key_revoked',
        _actor_name(),
        f"Revoked API key #{key_id}",
        {'api_key_id': key_id},
    )
    return success_response(message="API key revoked")
