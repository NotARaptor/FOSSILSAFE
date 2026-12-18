"""
Catalog security and signing utilities.
Handles Ed25519 keypair generation, catalog signing, and verification.
"""
import os
import json
import hashlib
import base64
from pathlib import Path
from typing import Dict, List, Optional, Tuple
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives import serialization
from cryptography.exceptions import InvalidSignature
import logging

logger = logging.getLogger(__name__)

_DEFAULT_KEYS_DIR = Path("/var/lib/fossilsafe/keys")
_DEFAULT_PRIVATE_KEY_PATH = _DEFAULT_KEYS_DIR / "appliance.key"
_DEFAULT_PUBLIC_KEY_PATH = _DEFAULT_KEYS_DIR / "appliance.pub"

KEYS_DIR = _DEFAULT_KEYS_DIR
PRIVATE_KEY_PATH = _DEFAULT_PRIVATE_KEY_PATH
PUBLIC_KEY_PATH = _DEFAULT_PUBLIC_KEY_PATH


def _resolve_key_paths() -> Tuple[Path, Path, Path]:
    """Resolve key paths from configured data dir unless explicitly overridden."""
    if (
        KEYS_DIR != _DEFAULT_KEYS_DIR
        or PRIVATE_KEY_PATH != _DEFAULT_PRIVATE_KEY_PATH
        or PUBLIC_KEY_PATH != _DEFAULT_PUBLIC_KEY_PATH
    ):
        return Path(KEYS_DIR), Path(PRIVATE_KEY_PATH), Path(PUBLIC_KEY_PATH)

    from backend import config_store
    keys_dir = Path(config_store.get_data_dir()) / "keys"
    return keys_dir, keys_dir / "appliance.key", keys_dir / "appliance.pub"


def ensure_keypair(passphrase: Optional[str] = None) -> Tuple[str, str]:
    """
    Ensure Ed25519 keypair exists. Generate if missing.
    Returns (public_key_pem, key_id)
    """
    keys_dir, private_key_path, public_key_path = _resolve_key_paths()
    keys_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    
    if private_key_path.exists() and public_key_path.exists():
        # Load existing keys
        with open(public_key_path, 'rb') as f:
            public_pem = f.read().decode('utf-8')
        public_pem = public_pem.strip() + "\n"
        key_id = _generate_key_id(public_pem)
        return public_pem, key_id
    
    if private_key_path.exists() or public_key_path.exists():
        raise RuntimeError("Incomplete signing keypair. Preserve the existing recovery key.")

    # Generate new keypair
    logger.info("Generating new Ed25519 keypair for catalog signing")
    private_key = ed25519.Ed25519PrivateKey.generate()
    public_key = private_key.public_key()
    
    # Serialize private key (encrypted if passphrase provided)
    if passphrase:
        encryption = serialization.BestAvailableEncryption(passphrase.encode())
    else:
        encryption = serialization.NoEncryption()
    
    private_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=encryption
    )
    
    # Serialize public key
    public_pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo
    )
    
    # Save keys
    with open(private_key_path, 'xb', opener=lambda path, flags: os.open(path, flags, 0o600)) as f:
        f.write(private_pem)
    os.chmod(private_key_path, 0o600)
    
    with open(public_key_path, 'xb') as f:
        f.write(public_pem)
    os.chmod(public_key_path, 0o644)
    
    public_pem_str = public_pem.decode('utf-8')
    key_id = _generate_key_id(public_pem_str)
    
    logger.info(f"Generated keypair with ID: {key_id}")
    return public_pem_str, key_id


def _generate_key_id(public_pem: str) -> str:
    """Generate a short key ID from public key."""
    key_hash = hashlib.sha256(public_pem.encode()).hexdigest()
    return f"appliance_key_{key_hash[:12]}"


def sign_catalog(catalog_data: Dict, passphrase: Optional[str] = None) -> Dict:
    """
    Sign a catalog dictionary and return it with security metadata.
    
    Args:
        catalog_data: Catalog dict (without 'security' field)
        passphrase: Optional passphrase for private key
        
    Returns:
        Catalog dict with 'security' field added
    """
    # Ensure keypair exists
    public_pem, key_id = ensure_keypair(passphrase)
    _, private_key_path, _ = _resolve_key_paths()
    
    # Calculate catalog hash (canonical JSON, sorted keys)
    catalog_json = json.dumps(catalog_data, sort_keys=True, separators=(',', ':'))
    catalog_hash = hashlib.sha256(catalog_json.encode()).hexdigest()
    
    # Load private key
    try:
        with open(private_key_path, 'rb') as f:
            private_pem = f.read()
        
        if passphrase:
            private_key = serialization.load_pem_private_key(
                private_pem,
                password=passphrase.encode()
            )
        else:
            private_key = serialization.load_pem_private_key(
                private_pem,
                password=None
            )
    except Exception as e:
        logger.error(f"Failed to load private key: {e}")
        raise
    
    # Sign the hash
    signature = private_key.sign(catalog_hash.encode())
    serialization.load_pem_public_key(public_pem.encode()).verify(signature, catalog_hash.encode())
    signature_b64 = base64.b64encode(signature).decode('utf-8')
    
    # Add security metadata
    catalog_data['security'] = {
        'catalog_hash': f'sha256:{catalog_hash}',
        'signature': signature_b64,
        'signing_key_id': key_id,
        'public_key': public_pem,
        'chain_of_trust': catalog_data.get('chain_of_trust', {})
    }
    
    return catalog_data


def compute_catalog_hash(catalog_data: Dict) -> str:
    """Compute canonical sha256:<hex> hash of catalog payload excluding 'security'."""
    catalog_copy = {k: v for k, v in catalog_data.items() if k != 'security'}
    catalog_json = json.dumps(catalog_copy, sort_keys=True, separators=(',', ':'))
    return f"sha256:{hashlib.sha256(catalog_json.encode()).hexdigest()}"


def _normalize_pem_set(trusted_public_keys: Optional[List[str]]) -> set:
    return {k.strip() for k in (trusted_public_keys or []) if isinstance(k, str) and k.strip()}


def verify_catalog(
    catalog_data: Dict,
    allow_external: bool = False,
    trusted_public_keys: Optional[List[str]] = None,
) -> Tuple[bool, str]:
    """
    Verify catalog signature, hash integrity, and optional embedded chain_of_trust
    against the pinned appliance public key (or explicitly trusted public keys).

    Returns:
        (is_valid, message)
    """
    if not isinstance(catalog_data, dict):
        return False, "Invalid catalog payload"

    if 'security' not in catalog_data:
        return False, "No security metadata found (unsigned catalog)"

    security = catalog_data['security']
    if not isinstance(security, dict):
        return False, "Malformed security metadata"

    stored_hash = security.get('catalog_hash', '')
    signature_b64 = security.get('signature', '')
    public_pem = security.get('public_key', '')

    if not all([stored_hash, signature_b64, public_pem]):
        return False, "Incomplete security metadata"

    if not isinstance(public_pem, str):
        return False, "Invalid catalog public key"
    # Build allowed key set unless allow_external=True
    _, _, pub_path = _resolve_key_paths()
    trusted_set = _normalize_pem_set(trusted_public_keys)
    if pub_path.exists():
        trusted_set.add(pub_path.read_text().strip())

    # Remove security field for hash calculation
    catalog_copy = dict(catalog_data)
    del catalog_copy['security']

    catalog_json = json.dumps(catalog_copy, sort_keys=True, separators=(',', ':'))
    calculated_hash = hashlib.sha256(catalog_json.encode()).hexdigest()

    if stored_hash != f'sha256:{calculated_hash}':
        return False, "Catalog hash mismatch (tampered)"

    sec_chain = security.get('chain_of_trust')
    body_chain = catalog_copy.get('chain_of_trust')
    if (sec_chain or body_chain) and sec_chain != body_chain:
        return False, "Catalog security chain_of_trust mismatch (tampered)"

    # Verify cryptographic signature first (needed to distinguish unknown key from forged signature)
    try:
        public_key = serialization.load_pem_public_key(public_pem.encode())
        signature = base64.b64decode(signature_b64)
        public_key.verify(signature, calculated_hash.encode())
    except InvalidSignature:
        return False, "Invalid signature (forged)"
    except Exception as e:
        return False, f"Verification error: {e}"

    if not allow_external:
        if not trusted_set:
            return False, "No trusted appliance public key available to verify trust"
        if public_pem.strip() not in trusted_set:
            return False, "Untrusted signing key (valid signature, key not in trusted set)"

        # External signature inspection accepts third-party key labels. A trusted
        # import must bind the run identity to the public key itself.
        modern = catalog_data.get("version") == "2.0" or "recovery_sha256" in catalog_data
        # The PEM envelope is outside the signed body. Whitespace must not
        # produce a second identity for the same trusted signing key.
        if modern and public_pem != public_pem.strip() + "\n":
            return False, "Noncanonical appliance signing key"
        if (modern or "signing_key_id" in security) and security.get("signing_key_id") != _generate_key_id(public_pem):
            return False, "Signing key identifier does not match public key"

    return True, "Catalog verified successfully"


def get_trust_level(
    catalog_data: Dict,
    allow_external: bool = False,
    trusted_public_keys: Optional[List[str]] = None,
) -> str:
    """
    Determine trust level of catalog.
    Returns: 'trusted', 'untrusted_key', 'unsigned', or 'untrusted'
    """
    is_valid, message = verify_catalog(
        catalog_data,
        allow_external=allow_external,
        trusted_public_keys=trusted_public_keys,
    )

    if is_valid:
        return 'trusted'
    if 'No security metadata' in message:
        return 'unsigned'
    if 'Untrusted signing key' in message or 'No trusted appliance public key' in message:
        return 'untrusted_key'
    return 'untrusted'


def logical_path(stored: str) -> str:
    """Map a versioned LTFS object back to its source-relative path."""
    import re
    match = re.fullmatch(r'FOSSILSAFE_VERSIONS/[0-9a-f]{32}/(.+)', stored, re.DOTALL)
    return match.group(1) if match else stored
