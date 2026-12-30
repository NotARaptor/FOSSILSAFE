import contextlib
import hashlib
import base64
import logging
import os
import re
import shlex
import subprocess
import tempfile
from typing import Dict, List, Optional, Tuple
from pathlib import Path
from backend.config_store import get_data_dir

logger = logging.getLogger(__name__)
_VALID_SSH_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.:_-]{0,252}$")
_VALID_SSH_USER_RE = re.compile(r"^[A-Za-z0-9._][A-Za-z0-9._-]{0,63}$")

class SSHSource:
    """
    Handler for remote sources via SSH and SFTP.
    Supports key-based authentication and rsync.
    """
    
    DEFAULT_KEY_NAME = "appliance_ssh_key"
    
    @classmethod
    def get_key_dir(cls) -> Path:
        key_dir = Path(get_data_dir()) / "ssh"
        key_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        return key_dir

    @classmethod
    def get_private_key_path(cls) -> Path:
        return cls.get_key_dir() / cls.DEFAULT_KEY_NAME

    @classmethod
    def get_public_key_path(cls) -> Path:
        return cls.get_key_dir() / f"{cls.DEFAULT_KEY_NAME}.pub"

    @classmethod
    def ensure_ssh_key(cls) -> Tuple[bool, str]:
        """Ensures an appliance SSH key exists, generating one if necessary."""
        priv_path = cls.get_private_key_path()
        pub_path = cls.get_public_key_path()
        
        if priv_path.exists() and pub_path.exists():
            return True, "Key already exists"
            
        try:
            logger.info("Generating new appliance SSH key pair...")
            subprocess.run([
                "ssh-keygen", "-t", "ed25519", "-N", "", 
                "-f", str(priv_path), "-C", "fossilsafe-appliance"
            ], check=True, capture_output=True)
            priv_path.chmod(0o600)
            return True, "Key generated successfully"
        except subprocess.CalledProcessError as e:
            error_msg = e.stderr.decode() if e.stderr else str(e)
            logger.error(f"Failed to generate SSH key: {error_msg}")
            return False, error_msg

    @classmethod
    def get_public_key(cls) -> Optional[str]:
        """Returns the public key content for display in the UI."""
        cls.ensure_ssh_key()
        pub_path = cls.get_public_key_path()
        if pub_path.exists():
            return pub_path.read_text().strip()
        return None

    @classmethod
    def _validate_ssh_target(cls, host: str, user: str, port: Optional[int] = 22) -> Tuple[str, str, int]:
        """Validate SSH host, username, and port against option/command injection."""
        if not isinstance(host, str) or not _VALID_SSH_HOST_RE.match(host.strip()):
            raise ValueError("Invalid SSH host")
        if not isinstance(user, str) or not _VALID_SSH_USER_RE.match(user.strip()):
            raise ValueError("Invalid SSH username")
        try:
            port_num = int(port or 22)
        except (TypeError, ValueError) as exc:
            raise ValueError("Invalid SSH port") from exc
        if port_num < 1 or port_num > 65535:
            raise ValueError("SSH port must be between 1 and 65535")
        return host.strip(), user.strip(), port_num

    @classmethod
    def get_known_hosts_path(cls) -> Path:
        ssh_dir = cls.get_key_dir()
        return ssh_dir / "known_hosts"

    @classmethod
    def probe_host_key(cls, host: str, port: Optional[int] = 22, timeout: int = 10) -> List[Dict]:
        """Probe remote SSH host keys via ssh-keyscan and compute SHA256 fingerprints."""
        host, _, port_num = cls._validate_ssh_target(host, "probe", port)
        cmd = ["ssh-keyscan", "-T", str(max(1, min(int(timeout), 30))), "-p", str(port_num), host]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout + 5)
        if result.returncode != 0 and not result.stdout.strip():
            raise RuntimeError(result.stderr.strip() or f"ssh-keyscan failed for {host}:{port_num}")
        discovered: List[Dict] = []
        for raw_line in result.stdout.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) < 3:
                continue
            key_type, key_b64 = parts[1], parts[2]
            try:
                digest = hashlib.sha256(base64.b64decode(key_b64)).digest()
                fp = "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")
            except Exception:
                continue
            discovered.append({
                "host": host,
                "port": port_num,
                "key_type": key_type,
                "fingerprint": fp,
                "public_key": line,
            })
        if not discovered:
            raise RuntimeError(f"No SSH host keys returned by {host}:{port_num}")
        return discovered

    @classmethod
    @contextlib.contextmanager
    def build_verified_known_hosts_file(cls, db, host: str, port: Optional[int] = 22):
        """Yield a temporary 0600 known_hosts file containing ONLY admin-verified host keys."""
        host, _, port_num = cls._validate_ssh_target(host, "verify", port)
        if db is None or not hasattr(db, "get_verified_ssh_host_keys"):
            raise RuntimeError("Database unavailable for SSH host-key verification")
        keys = db.get_verified_ssh_host_keys(host, port_num)
        if not keys:
            raise RuntimeError(
                f"No admin-verified SSH host key pinned for {host}:{port_num}. Probe and verify the host key first."
            )
        fd, tmp_path = tempfile.mkstemp(prefix="fs_known_hosts_")
        try:
            os.chmod(tmp_path, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                for k in keys:
                    handle.write(f"{k['public_key'].strip()}\n")
            yield tmp_path
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    @staticmethod
    def _validate_remote_path(path: str) -> str:
        """Validate remote path has no null bytes, control chars, or shell metacharacters."""
        if not isinstance(path, str) or not path.strip():
            raise ValueError("Remote path is required")
        cleaned = path.strip()
        if any(ch in cleaned for ch in ("\x00", "\n", "\r", ";", "&", "|", "`", "$", "(", ")", "<", ">")):
            raise ValueError("Remote path contains disallowed control or shell characters")
        return cleaned

    @classmethod
    def test_connection(cls, host: str, user: str, port: Optional[int] = 22) -> Tuple[bool, str]:
        """Tests SSH connectivity using the appliance key."""
        try:
            host, user, port = cls._validate_ssh_target(host, user, port)
        except ValueError as e:
            return False, str(e)
        cls.ensure_ssh_key()
        priv_path = cls.get_private_key_path()

        # Use BatchMode=yes to avoid interactive prompts
        # Use StrictHostKeyChecking=accept-new to handle first-time connections safely in a managed environment
        cmd = [
            "ssh", "-o", "BatchMode=yes",
            "-o", "ConnectTimeout=10",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={cls.get_known_hosts_path()}",
            "-i", str(priv_path),
            "-p", str(port),
            "--",
            f"{user}@{host}",
            "echo 'OK'"
        ]
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=12)
            if result.returncode == 0 and "OK" in result.stdout:
                return True, "Connection successful"
            else:
                error = result.stderr.strip() or f"Return code: {result.returncode}"
                return False, f"Connection failed: {error}"
        except subprocess.TimeoutExpired:
            return False, "Connection timed out"
        except Exception as e:
            return False, f"Unexpected error: {str(e)}"

    @classmethod
    def list_remote_dir(cls, host: str, user: str, path: str, port: Optional[int] = 22) -> Dict:
        """Lists files in a remote directory via SSH."""
        host, user, port = cls._validate_ssh_target(host, user, port)
        path = cls._validate_remote_path(path)
        cls.ensure_ssh_key()
        priv_path = cls.get_private_key_path()

        cmd = [
            "ssh", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={cls.get_known_hosts_path()}",
            "-i", str(priv_path),
            "-p", str(port),
            "--",
            f"{user}@{host}",
            f"ls -ap -- {shlex.quote(path)}"
        ]
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=30)
            lines = result.stdout.strip().split('\n')
            entries = []
            for line in lines:
                if not line or line in ['./', '../']:
                    continue
                is_dir = line.endswith('/')
                name = line.rstrip('/')
                entries.append({
                    'name': name,
                    'path': os.path.join(path, name),
                    'is_dir': is_dir,
                    'size': 0, # ls -ap doesn't give size easily without more flags
                })
            
            # Sort: Directories first
            entries.sort(key=lambda x: (not x['is_dir'], x['name'].lower()))
            
            return {
                'path': path,
                'entries': entries,
                'parent': os.path.dirname(path.rstrip('/')) if path not in ['/', ''] else None
            }
        except subprocess.CalledProcessError as e:
            error = e.stderr.strip() if e.stderr else str(e)
            raise Exception(f"Failed to list remote directory: {error}")

    @classmethod
    def list_files_with_hashes(
        cls,
        host: str,
        user: str,
        path: str,
        port: Optional[int] = 22,
        known_hosts_path: Optional[str] = None,
    ) -> List[Dict]:
        """Gathers file list with hashes from remote via SSH."""
        host, user, port = cls._validate_ssh_target(host, user, port)
        path = cls._validate_remote_path(path)
        cls.ensure_ssh_key()
        priv_path = cls.get_private_key_path()
        strict_mode = "yes" if known_hosts_path else "accept-new"
        kh_file = known_hosts_path or str(cls.get_known_hosts_path())

        remote_script = (
            f"cd -- {shlex.quote(path)} && find . -type f | while read -r f; do "
            f"sz=$(stat -c %s \"$f\" 2>/dev/null || stat -f %z \"$f\"); "
            f"sum=$(sha256sum \"$f\" | awk '{{print $1}}'); "
            f"echo \"$sz|$sum|$f\"; done"
        )

        cmd = [
            "ssh", "-o", "BatchMode=yes",
            "-o", f"StrictHostKeyChecking={strict_mode}",
            "-o", f"UserKnownHostsFile={kh_file}",
            "-i", str(priv_path),
            "-p", str(port),
            "--",
            f"{user}@{host}",
            remote_script
        ]
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=300)
            files = []
            for line in result.stdout.strip().split('\n'):
                if not line or '|' not in line:
                    continue
                parts = line.split('|', 2)
                if len(parts) < 3:
                    continue
                
                size = int(parts[0])
                checksum = parts[1]
                # parts[2] starts with ./ due to find .
                rel_path = parts[2].removeprefix('./')
                
                files.append({
                    'path': rel_path,
                    'size': size,
                    'checksum': checksum
                })
            return files
        except Exception as e:
            error = getattr(e, 'stderr', str(e))
            logger.error(f"Failed remote hash scan: {error}")
            raise Exception(f"Remote scan failed: {error}")

    @classmethod
    def fetch_file(
        cls,
        host: str,
        user: str,
        remote_path: str,
        local_dest: str,
        port: Optional[int] = 22,
        known_hosts_path: Optional[str] = None,
    ) -> bool:
        """Fetch a single file via SCP using pinned host-key checking when provided."""
        try:
            host, user, port = cls._validate_ssh_target(host, user, port)
            remote_path = cls._validate_remote_path(remote_path)
            if remote_path.startswith("-"):
                raise ValueError("Remote path cannot start with '-'")
        except ValueError as e:
            logger.error(f"Invalid SCP parameters: {e}")
            return False
        cls.ensure_ssh_key()
        priv_path = cls.get_private_key_path()
        strict_mode = "yes" if known_hosts_path else "accept-new"
        kh_file = known_hosts_path or str(cls.get_known_hosts_path())

        cmd = [
            "scp", "-P", str(port),
            "-i", str(priv_path),
            "-o", "BatchMode=yes",
            "-o", f"StrictHostKeyChecking={strict_mode}",
            "-o", f"UserKnownHostsFile={kh_file}",
            "--",
            f"{user}@{host}:{shlex.quote(remote_path)}",
            local_dest
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            return True
        except Exception as e:
            logger.error(f"SCP failed: {e}")
            return False

    @classmethod
    def download_single_file(cls, host: str, user: str, remote_path: str, local_dest: str, port: Optional[int] = 22) -> bool:
        """Downloads a single file via scp."""
        return cls.fetch_file(host, user, remote_path, local_dest, port=port)
