"""
Key Management Service Provider Abstraction.

Supports multiple key storage backends:
- LocalKeyProvider: File-based Fernet-encrypted storage (default)
- VaultKeyProvider: HashiCorp Vault integration
- AWSKMSProvider: AWS KMS integration (Future)
"""
import os
import json
import secrets
import threading
import urllib.request
import urllib.error
from abc import ABC, abstractmethod
from pathlib import Path
from datetime import datetime
from typing import Optional, Tuple, List, Dict, Any
from cryptography.fernet import Fernet


class KeyProvider(ABC):
    """Abstract base class for key management providers."""

    @abstractmethod
    def generate_key(self) -> Tuple[str, str]:
        """
        Generate a new encryption key.

        Returns:
            Tuple of (key_id, passphrase)
        """
        pass

    @abstractmethod
    def store_key(self, key_id: str, passphrase: str, metadata: Dict = None) -> bool:
        """
        Store an encryption key.

        Args:
            key_id: Unique identifier for the key
            passphrase: The encryption passphrase
            metadata: Optional metadata (job_id, tape_barcode, etc.)

        Returns:
            True if successful
        """
        pass

    @abstractmethod
    def get_key(self, key_id: str) -> Optional[str]:
        """
        Retrieve an encryption key passphrase.

        Args:
            key_id: Key identifier

        Returns:
            Passphrase string or None if not found
        """
        pass

    @abstractmethod
    def list_keys(self) -> List[Dict]:
        """List all stored encryption keys with metadata."""
        pass

    @abstractmethod
    def delete_key(self, key_id: str) -> bool:
        """Delete an encryption key."""
        pass

    def get_provider_info(self) -> Dict[str, Any]:
        """Get information about this provider."""
        return {
            'type': self.__class__.__name__,
            'available': True
        }

    def get_active_key_hex(self) -> Optional[str]:
        """
        Get the hex representation of the active encryption key.
        If no key exists, generates one.
        """
        keys = self.list_keys()
        if not keys:
            # Generate a new default key if none exist
            key_id, passphrase = self.generate_key()
            self.store_key(key_id, passphrase, {'description': 'Default Hardware Encryption Key'})
            # Re-fetch to be sure
            keys = self.list_keys()
            if not keys: return None

        # In a real system, we might have a specific "active" flag.
        # For now, we use the most recent key.
        latest_key = sorted(keys, key=lambda k: k.get('created_at', ''), reverse=True)[0]
        passphrase = self.get_key(latest_key['key_id'])
        if not passphrase:
            return None

        # Convert passphrase to hex for LTO hardware (using SHA-256 to ensure 256-bit length)
        import hashlib
        return hashlib.sha256(passphrase.encode('utf-8')).hexdigest()


class LocalKeyProvider(KeyProvider):
    """
    Local file-based key storage with Fernet encryption.
    Default provider for standalone deployments.
    """

    def __init__(self, key_store_path: Path = None, fernet_key: bytes = None):
        """
        Initialize local key provider.

        Args:
            key_store_path: Directory to store keys
            fernet_key: Fernet key for encrypting stored keys
        """
        self._lock = threading.RLock()
        self.key_store_path = Path(key_store_path) if key_store_path else self._get_default_path()
        self.key_store_path.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._fernet = None

        if fernet_key:
            self._fernet = Fernet(fernet_key)
        else:
            self._initialize_fernet()

    def _get_default_path(self) -> Path:
        """Get default key storage path."""
        data_dir = os.environ.get('FOSSILSAFE_DATA_DIR')
        if data_dir:
            path = Path(data_dir) / 'encryption_keys'
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
            return path
        for base_dir in ['/var/lib/fossilsafe', '/opt/fossilsafe', '.']:
            path = Path(base_dir) / 'encryption_keys'
            if path.parent.exists():
                path.mkdir(mode=0o700, parents=True, exist_ok=True)
                return path
        return Path('./encryption_keys')

    def _initialize_fernet(self):
        """Initialize Fernet for key storage encryption."""
        key_file = self.key_store_path / '.fernet_key'

        if key_file.exists():
            self._fernet = Fernet(key_file.read_bytes())
        else:
            key = Fernet.generate_key()
            fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'wb') as fh:
                fh.write(key)
            self._fernet = Fernet(key)

    @staticmethod
    def _is_valid_key_id(key_id: str) -> bool:
        return bool(key_id) and '/' not in key_id and '\\' not in key_id and '..' not in key_id and '\x00' not in key_id

    def generate_key(self) -> Tuple[str, str]:
        """Generate a new encryption key."""
        passphrase = secrets.token_urlsafe(32)
        key_id = f"tape_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}"
        return key_id, passphrase

    def store_key(self, key_id: str, passphrase: str, metadata: Dict = None) -> bool:
        """Store an encryption key securely."""
        if not self._is_valid_key_id(key_id):
            return False
        try:
            key_data = {
                'passphrase': passphrase,
                'created_at': datetime.now().isoformat(),
                'metadata': metadata or {}
            }

            encrypted = self._fernet.encrypt(json.dumps(key_data).encode())
            key_file = self.key_store_path / f"{key_id}.key"
            fd = os.open(str(key_file), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, 'wb') as fh:
                fh.write(encrypted)

            return True
        except Exception as e:
            print(f"Failed to store key {key_id}: {e}")
            return False

    def get_key(self, key_id: str) -> Optional[str]:
        """Retrieve an encryption key passphrase."""
        if not self._is_valid_key_id(key_id):
            return None
        try:
            key_file = self.key_store_path / f"{key_id}.key"
            if not key_file.exists():
                return None

            encrypted = key_file.read_bytes()
            decrypted = self._fernet.decrypt(encrypted)
            key_data = json.loads(decrypted.decode())

            return key_data.get('passphrase')
        except Exception as e:
            print(f"Failed to retrieve key {key_id}: {e}")
            return None

    def list_keys(self) -> List[Dict]:
        """List all stored encryption keys."""
        keys = []
        for key_file in self.key_store_path.glob("*.key"):
            key_id = key_file.stem
            try:
                encrypted = key_file.read_bytes()
                decrypted = self._fernet.decrypt(encrypted)
                key_data = json.loads(decrypted.decode())
                keys.append({
                    'key_id': key_id,
                    'created_at': key_data.get('created_at'),
                    'metadata': key_data.get('metadata', {})
                })
            except Exception:
                keys.append({
                    'key_id': key_id,
                    'created_at': None,
                    'metadata': {},
                    'error': 'Could not decrypt key info'
                })
        return keys

    def delete_key(self, key_id: str) -> bool:
        """Delete a non-active encryption key from local storage."""
        if not key_id or '/' in key_id or '\\' in key_id or '..' in key_id:
            return False
        with self._lock:
            key_file = self.key_store_path / f"{key_id}.key"
            if not key_file.exists():
                return False
            keys = self.list_keys()
            if keys:
                active_key = sorted(keys, key=lambda k: k.get('created_at') or '', reverse=True)[0]
                if active_key.get('key_id') == key_id:
                    return False
            key_file.unlink()
            return True

    def rotate_master_key(self) -> Tuple[bool, str]:
        """
        Rotate the master Fernet key and re-encrypt all stored keys.

        Returns:
            Tuple of (success, message)
        """
        with self._lock:
            try:
                old_fernet = self._fernet
                new_key = Fernet.generate_key()
                new_fernet = Fernet(new_key)

                # List all keys and re-encrypt
                key_files = list(self.key_store_path.glob("*.key"))
                re_encrypted_keys = []

                for key_file in key_files:
                    encrypted = key_file.read_bytes()
                    decrypted = old_fernet.decrypt(encrypted)
                    re_encrypted = new_fernet.encrypt(decrypted)
                    re_encrypted_keys.append((key_file, re_encrypted))

                # Atomic update (as much as possible)
                # 1. Write re-encrypted keys
                for key_file, encrypted_data in re_encrypted_keys:
                    key_file.write_bytes(encrypted_data)

                # 2. Update fernet key file with restricted permissions
                key_file = self.key_store_path / '.fernet_key'
                key_file.write_bytes(new_key)
                os.chmod(key_file, 0o600)
                self._fernet = new_fernet

                return True, f"Successfully rotated master key and re-encrypted {len(key_files)} keys."
            except Exception as e:
                return False, f"Key rotation failed: {str(e)}"

    def get_provider_info(self) -> Dict[str, Any]:
        return {
            'type': 'LocalKeyProvider',
            'available': True,
            'key_store_path': str(self.key_store_path),
            'key_count': len(list(self.key_store_path.glob("*.key")))
        }


class VaultKeyProvider(KeyProvider):
    """
    HashiCorp Vault key storage provider.
    Centralized key management via HashiCorp Vault.
    """

    def __init__(self, vault_addr: str, vault_token: str, mount_path: str = "secret"):
        """
        Initialize Vault key provider.

        Args:
            vault_addr: Vault server address (e.g., https://vault.example.com:8200)
            vault_token: Vault token for authentication
            mount_path: KV secrets engine mount path
        """
        self.vault_addr = vault_addr.rstrip('/')
        self.vault_token = vault_token
        self.mount_path = mount_path
        self.key_prefix = "fossilsafe/tape-keys"
        self._available = None

    def _make_request(self, method: str, path: str, data: Dict = None) -> Tuple[bool, Dict]:
        """Make authenticated request to Vault without following redirects."""
        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                raise urllib.error.HTTPError(req.full_url, code, "Redirect blocked", headers, fp)

        url = f"{self.vault_addr}/v1/{path}"

        headers = {
            'X-Vault-Token': self.vault_token,
            'Content-Type': 'application/json'
        }

        try:
            req = urllib.request.Request(
                url,
                data=json.dumps(data).encode() if data else None,
                headers=headers,
                method=method
            )

            opener = urllib.request.build_opener(_NoRedirect())
            with opener.open(req, timeout=10) as response:
                body = response.read().decode()
                return True, json.loads(body) if body else {}

        except urllib.error.HTTPError as e:
            return False, {'error': f"HTTP {e.code}: {e.reason}"}
        except urllib.error.URLError as e:
            return False, {'error': f"Connection error: {e.reason}"}
        except Exception as e:
            return False, {'error': str(e)}

    def _check_availability(self) -> bool:
        """Check if Vault is reachable and authenticated."""
        success, _ = self._make_request('GET', 'sys/health')
        return success

    def generate_key(self) -> Tuple[str, str]:
        """Generate a new encryption key."""
        passphrase = secrets.token_urlsafe(32)
        key_id = f"tape_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(4)}"
        return key_id, passphrase

    def store_key(self, key_id: str, passphrase: str, metadata: Dict = None) -> bool:
        """Store encryption key in Vault."""
        path = f"{self.mount_path}/data/{self.key_prefix}/{key_id}"

        data = {
            'data': {
                'passphrase': passphrase,
                'created_at': datetime.now().isoformat(),
                'metadata': metadata or {}
            }
        }

        success, response = self._make_request('POST', path, data)
        if not success:
            print(f"Failed to store key in Vault: {response.get('error')}")
        return success

    def get_key(self, key_id: str) -> Optional[str]:
        """Retrieve encryption key from Vault."""
        path = f"{self.mount_path}/data/{self.key_prefix}/{key_id}"

        success, response = self._make_request('GET', path)
        if not success:
            return None

        try:
            data = response.get('data', {}).get('data', {})
            return data.get('passphrase')
        except Exception:
            return None

    def list_keys(self) -> List[Dict]:
        """List all keys stored in Vault."""
        path = f"{self.mount_path}/metadata/{self.key_prefix}"

        success, response = self._make_request('LIST', path)
        if not success:
            return []

        keys = []
        for key_id in response.get('data', {}).get('keys', []):
            # Get key metadata
            key_path = f"{self.mount_path}/data/{self.key_prefix}/{key_id}"
            key_success, key_response = self._make_request('GET', key_path)

            if key_success:
                data = key_response.get('data', {}).get('data', {})
                keys.append({
                    'key_id': key_id,
                    'created_at': data.get('created_at'),
                    'metadata': data.get('metadata', {})
                })
            else:
                keys.append({
                    'key_id': key_id,
                    'created_at': None,
                    'metadata': {},
                    'error': 'Could not retrieve key info'
                })

        return keys

    def delete_key(self, key_id: str) -> bool:
        """Delete encryption key from Vault."""
        # Permanently destroy all versions
        path = f"{self.mount_path}/metadata/{self.key_prefix}/{key_id}"
        success, _ = self._make_request('DELETE', path)
        return success

    def get_provider_info(self) -> Dict[str, Any]:
        self._available = self._check_availability()
        return {
            'type': 'VaultKeyProvider',
            'available': self._available,
            'vault_addr': self.vault_addr,
            'mount_path': self.mount_path
        }


def build_kms_config_from_db(db: Any) -> Dict[str, Any]:
    """Load KMS configuration from SQLite settings without raising on unset values."""
    if db is None:
        return {'type': 'local'}
    kms_type = (db.get_setting('kms_type', 'local') or 'local').lower()
    config: Dict[str, Any] = {'type': kms_type}
    if kms_type == 'vault':
        from backend.utils.encryption import decrypt_secret
        raw_token = db.get_setting('kms_vault_token', '')
        vault_token = decrypt_secret(raw_token) if raw_token else ''
        config.update({
            'vault_addr': db.get_setting('kms_vault_addr', ''),
            'vault_token': vault_token,
            'mount_path': db.get_setting('kms_vault_mount_path', 'secret') or 'secret',
        })
    return config


def create_key_provider(config: Dict = None, db: Any = None) -> KeyProvider:
    """
    Factory function to create appropriate key provider based on configuration.

    Args:
        config: Configuration dictionary with provider settings
        db: Optional Database instance to load saved KMS settings

    Returns:
        Configured KeyProvider instance
    """
    if config is None and db is not None:
        config = build_kms_config_from_db(db)

    if not config:
        return LocalKeyProvider()

    provider_type = (config.get('type', 'local') or 'local').lower()

    if provider_type == 'vault':
        vault_addr = config.get('vault_addr') or os.environ.get('VAULT_ADDR', '')
        vault_token = config.get('vault_token') or os.environ.get('VAULT_TOKEN', '')
        mount_path = config.get('mount_path') or 'secret'

        if vault_addr and vault_token:
            return VaultKeyProvider(vault_addr, vault_token, mount_path)
        else:
            raise ValueError("Vault configuration incomplete: vault_addr and vault_token are required")

    if provider_type == 'kmip':
        return KMIPKeyProvider(
            host=config.get('host', ''),
            port=int(config.get('port', 5696) or 5696),
            cert=config.get('cert', ''),
            key=config.get('key', ''),
            ca=config.get('ca', ''),
        )

    if provider_type == 'aws_kms':
        return AWSKMSKeyProvider(
            kms_key_id=config.get('kms_key_id', ''),
            region_name=config.get('region_name'),
        )

    if provider_type == 'azure_kv':
        return AzureKeyVaultProvider(vault_url=config.get('vault_url', ''))

    # Default to local
    return LocalKeyProvider()


class KMIPKeyProvider(KeyProvider):
    """Optional KMIP 1.4/2.0 provider (requires optional `pykmip` package)."""

    def __init__(self, host: str, port: int = 5696, cert: str = "", key: str = "", ca: str = ""):
        try:
            from kmip.pie.client import ProxyKmipClient  # type: ignore
        except ImportError as exc:
            raise RuntimeError("pykmip is not installed; install optional KMIP extra to use KMIPKeyProvider") from exc
        self._client_cls = ProxyKmipClient
        self.host = host
        self.port = int(port)
        self.cert = cert
        self.key = key
        self.ca = ca

    def generate_key(self) -> Tuple[str, str]:
        raise NotImplementedError("Use KMIP server key provisioning with ProxyKmipClient")

    def store_key(self, key_id: str, passphrase: str, metadata: Dict = None) -> bool:
        raise NotImplementedError("Store keys directly via KMIP server")

    def get_key(self, key_id: str) -> Optional[str]:
        with self._client_cls(hostname=self.host, port=self.port, cert=self.cert, key=self.key, ca=self.ca) as client:
            obj = client.get(key_id)
            return obj.value.hex() if obj is not None else None

    def list_keys(self) -> List[Dict]:
        return []

    def delete_key(self, key_id: str) -> bool:
        return False

    def get_provider_info(self) -> Dict[str, Any]:
        return {"type": "kmip", "available": True, "host": self.host, "port": self.port}


class AWSKMSKeyProvider(KeyProvider):
    """Optional AWS KMS envelope key provider (requires optional `boto3` package)."""

    def __init__(self, kms_key_id: str, region_name: Optional[str] = None):
        try:
            import boto3  # type: ignore
        except ImportError as exc:
            raise RuntimeError("boto3 is not installed; install optional AWS extra to use AWSKMSKeyProvider") from exc
        self.kms_key_id = kms_key_id
        self.client = boto3.client("kms", region_name=region_name)

    def generate_key(self) -> Tuple[str, str]:
        resp = self.client.generate_data_key(KeyId=self.kms_key_id, KeySpec="AES_256")
        return resp["CiphertextBlob"].hex(), resp["Plaintext"].hex()

    def store_key(self, key_id: str, passphrase: str, metadata: Dict = None) -> bool:
        raise NotImplementedError("AWS KMS uses envelope encryption via generate_key()")

    def get_key(self, key_id: str) -> Optional[str]:
        resp = self.client.decrypt(CiphertextBlob=bytes.fromhex(key_id), KeyId=self.kms_key_id)
        return resp["Plaintext"].hex()

    def list_keys(self) -> List[Dict]:
        return []

    def delete_key(self, key_id: str) -> bool:
        return False

    def get_provider_info(self) -> Dict[str, Any]:
        return {"type": "aws_kms", "available": True, "kms_key_id": self.kms_key_id}


class AzureKeyVaultProvider(KeyProvider):
    """Optional Azure Key Vault secrets provider (requires azure-keyvault-secrets & azure-identity)."""

    def __init__(self, vault_url: str):
        try:
            from azure.identity import DefaultAzureCredential  # type: ignore
            from azure.keyvault.secrets import SecretClient  # type: ignore
        except ImportError as exc:
            raise RuntimeError(
                "azure-keyvault-secrets and azure-identity are not installed; install optional Azure extra"
            ) from exc
        self.vault_url = vault_url
        self.client = SecretClient(vault_url=vault_url, credential=DefaultAzureCredential())

    def generate_key(self) -> Tuple[str, str]:
        import uuid
        key_id = f"fs-{uuid.uuid4().hex[:16]}"
        secret_hex = os.urandom(32).hex()
        self.store_key(key_id, secret_hex)
        return key_id, secret_hex

    def store_key(self, key_id: str, passphrase: str, metadata: Dict = None) -> bool:
        self.client.set_secret(key_id, passphrase)
        return True

    def get_key(self, key_id: str) -> Optional[str]:
        sec = self.client.get_secret(key_id)
        return sec.value if sec else None

    def list_keys(self) -> List[Dict]:
        return [{"key_id": p.name} for p in self.client.list_properties_of_secrets()]

    def delete_key(self, key_id: str) -> bool:
        self.client.begin_delete_secret(key_id)
        return True

    def get_provider_info(self) -> Dict[str, Any]:
        return {"type": "azure_kv", "available": True, "vault_url": self.vault_url}


def vault_login_approle(vault_addr: str, role_id: str, secret_id: str, mount: str = "approle") -> Dict[str, Any]:
    """Authenticate to HashiCorp Vault via AppRole and return auth payload."""
    import urllib.request
    url = f"{vault_addr.rstrip('/')}/v1/auth/{mount.strip('/')}/login"
    data = json.dumps({"role_id": role_id, "secret_id": secret_id}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8")).get("auth") or {}


def vault_login_jwt(vault_addr: str, role: str, jwt: str, mount: str = "jwt") -> Dict[str, Any]:
    """Authenticate to HashiCorp Vault via OIDC/JWT and return auth payload."""
    import urllib.request
    url = f"{vault_addr.rstrip('/')}/v1/auth/{mount.strip('/')}/login"
    data = json.dumps({"role": role, "jwt": jwt}).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8")).get("auth") or {}


def vault_renew_token(vault_addr: str, token: str) -> Dict[str, Any]:
    """Renew a Vault token lease."""
    import urllib.request
    url = f"{vault_addr.rstrip('/')}/v1/auth/token/renew-self"
    req = urllib.request.Request(url, data=b"{}", headers={"X-Vault-Token": token, "Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.loads(resp.read().decode("utf-8")).get("auth") or {}


def verify_hardware_encryption_state(drive_device: str) -> Dict[str, Any]:
    """Inspect LTO drive hardware encryption state via `stenc` when installed."""
    import shutil
    import subprocess
    from backend.utils.privileged import priv_cmd
    if not shutil.which("stenc"):
        return {"available": False, "encrypted": None, "reason": "stenc utility not installed"}
    dev = str(drive_device or "").strip()
    if not dev.startswith("/dev/"):
        return {"available": True, "encrypted": None, "error": "Invalid drive device path"}
    try:
        cmd = priv_cmd("stenc-status", [dev], ["stenc", "-f", dev])
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        out = (res.stdout or "") + (res.stderr or "")
        if res.returncode != 0:
            return {"available": True, "encrypted": None, "error": out.strip()}
        lowered = out.lower()
        if any(marker in lowered for marker in (
            "encryption is enabled",
            "device output: encrypting",
            "encryption mode: on",
            "data encryption: on",
            "drive encryption: on",
        )):
            encrypted = True
        elif any(marker in lowered for marker in (
            "encryption is disabled",
            "device output: not encrypting",
            "encryption mode: off",
            "data encryption: off",
            "drive encryption: off",
        )):
            encrypted = False
        else:
            encrypted = None
        return {"available": True, "encrypted": encrypted, "raw": out.strip()[:2000]}
    except Exception as exc:
        return {"available": True, "encrypted": None, "error": str(exc)}


class KMSProvider:
    """
    High-level KMS wrapper for the rest of the application.
    Automatically initializes the correct provider based on system settings.
    """
    _instance = None
    _lock = threading.RLock()

    def __new__(cls, config: Dict = None, db: Any = None, *args, **kwargs):
        with cls._lock:
            if cls._instance is None:
                cls._instance = super(KMSProvider, cls).__new__(cls)
                resolved_db = db
                if resolved_db is None and config is None:
                    try:
                        from flask import has_app_context, current_app
                        if has_app_context():
                            resolved_db = getattr(current_app, 'db', None)
                    except Exception:
                        resolved_db = None
                cls._instance.provider = create_key_provider(config=config, db=resolved_db)
            elif config is not None or db is not None:
                cls._instance.provider = create_key_provider(config=config, db=db)
            return cls._instance

    @classmethod
    def configure(cls, config: Dict = None, db: Any = None) -> "KMSProvider":
        """Reconfigure the active KMS provider singleton safely."""
        with cls._lock:
            if cls._instance is None:
                return cls(config=config, db=db)
            cls._instance.provider = create_key_provider(config=config, db=db)
            return cls._instance

    @classmethod
    def reset_instance(cls) -> None:
        """Clear the singleton instance (intended for tests and config resets)."""
        with cls._lock:
            cls._instance = None

    def get_active_key_hex(self) -> Optional[str]:
        """Proxy to the underlying provider's get_active_key_hex."""
        return self.provider.get_active_key_hex()
