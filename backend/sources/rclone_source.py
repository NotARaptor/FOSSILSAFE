import contextlib
import subprocess
import os
import json
import logging
import re
import shutil
import tempfile
from typing import Dict, List, Optional, Tuple
from pathlib import Path
from backend.config_store import get_data_dir

logger = logging.getLogger(__name__)
_VALID_RCLONE_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
_ALLOWED_RCLONE_PROVIDERS = frozenset({
    "s3", "b2", "gcs", "azureblob", "sftp", "webdav", "dropbox", "drive", "onedrive",
})

class RcloneSource:
    """
    Handler for remote object storage via rclone.
    Supports S3, Backblaze B2, SFTP, etc.
    """
    
    @classmethod
    def get_config_dir(cls) -> Path:
        config_dir = Path(get_data_dir()) / "rclone"
        config_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        return config_dir

    @classmethod
    def get_config_path(cls) -> Path:
        return cls.get_config_dir() / "rclone.conf"

    @staticmethod
    def _validate_remote_args(remote_name: str, path: str = "") -> Tuple[str, str]:
        if not isinstance(remote_name, str) or not _VALID_RCLONE_REMOTE_RE.match(remote_name.strip()):
            raise ValueError("Invalid rclone remote name")
        if path is None:
            path = ""
        if not isinstance(path, str) or "\x00" in path or "\n" in path or "\r" in path or path.startswith("-"):
            raise ValueError("Invalid rclone remote path")
        return remote_name.strip(), path

    @classmethod
    def list_remotes(cls) -> List[str]:
        """Lists configured rclone remotes."""
        cmd = ["rclone", "--config", str(cls.get_config_path()), "listremotes"]
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15)
            return [line.strip().rstrip(':') for line in result.stdout.strip().split('\n') if line]
        except Exception as e:
            logger.error(f"Failed to list rclone remotes: {e}")
            return []

    @classmethod
    def list_files(cls, remote_name: str, path: str = "") -> Dict:
        """Lists files on a remote using rclone lsjson, including hashes."""
        remote_name, path = cls._validate_remote_args(remote_name, path)
        full_remote_path = f"{remote_name}:{path}"
        # Request common hashes. Rclone will provide what the remote supports.
        cmd = ["rclone", "--config", str(cls.get_config_path()), "lsjson", "--hash", "--", full_remote_path]
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=60)
            raw_entries = json.loads(result.stdout)
            
            entries = []
            for entry in raw_entries:
                # FossilSafe prefers SHA256, but S3 often uses MD5 (ETag). 
                # Rclone might provide 'SHA-1', 'MD5', etc.
                hashes = entry.get('Hashes', {})
                checksum = hashes.get('sha1') or hashes.get('md5') or hashes.get('dropbox') or ""
                
                entries.append({
                    'name': entry['Name'],
                    'path': entry['Path'], # Use relative path from root
                    'is_dir': entry['IsDir'],
                    'size': entry.get('Size', 0),
                    'mtime': entry.get('ModTime'),
                    'checksum': checksum
                })
            
            # Sort: Directories first
            entries.sort(key=lambda x: (not x['is_dir'], x['name'].lower()))
            
            return {
                'path': path,
                'entries': entries,
                'parent': os.path.dirname(path.rstrip('/')) if path not in ['', '/'] else None
            }
        except subprocess.CalledProcessError as e:
            error = e.stderr.strip() if e.stderr else str(e)
            raise Exception(f"Failed to list rclone remote: {error}")
        except Exception as e:
            raise Exception(f"Rclone list error: {str(e)}")

    @classmethod
    def download_single_file(cls, remote_name: str, remote_path: str, local_dest: str) -> bool:
        """Downloads a single file from rclone remote."""
        try:
            remote_name, remote_path = cls._validate_remote_args(remote_name, remote_path)
        except ValueError as e:
            logger.error(f"Invalid rclone arguments: {e}")
            return False
        full_src = f"{remote_name}:{remote_path}"
        cmd = [
            "rclone", "--config", str(cls.get_config_path()),
            "copyto", "--", full_src, local_dest
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            return True
        except Exception as e:
            logger.error(f"Rclone download failed: {e}")
            return False

    @classmethod
    def test_remote(cls, remote_name: str) -> Tuple[bool, str]:
        """Tests access to a configured remote."""
        try:
            remote_name, _ = cls._validate_remote_args(remote_name)
        except ValueError as e:
            return False, str(e)
        cmd = ["rclone", "--config", str(cls.get_config_path()), "lsf", "--max-depth", "1", "--", f"{remote_name}:"]
        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=10)
            return True, "Remote access successful"
        except subprocess.TimeoutExpired:
            return False, "Connection timed out"
        except subprocess.CalledProcessError as e:
            error = e.stderr.strip() if e.stderr else str(e)
            return False, f"Access failed: {error}"

    @classmethod
    def test_connection_with_credentials(cls, provider: str, config: Dict[str, str]) -> Tuple[bool, str]:
        """
        Tests connection using explicit credentials (via env vars) without a config file.
        provider: allowed cloud/remote rclone backend type (never local).
        """
        norm_provider = (provider or "").strip().lower()
        if norm_provider not in _ALLOWED_RCLONE_PROVIDERS:
            return False, f"Unsupported rclone provider: {provider}"
        env = os.environ.copy()
        remote_name = "test_temp"
        prefix = f"RCLONE_CONFIG_{remote_name.upper()}_"
        env[f"{prefix}TYPE"] = norm_provider
        
        for key, value in config.items():
            if norm_provider == 's3':
                if key == 'access_key': env[f"{prefix}ACCESS_KEY_ID"] = value
                elif key == 'secret_key': env[f"{prefix}SECRET_ACCESS_KEY"] = value
                elif key == 'endpoint': env[f"{prefix}ENDPOINT"] = value
                elif key == 'region': env[f"{prefix}REGION"] = value
            elif norm_provider == 'b2':
                if key == 'account': env[f"{prefix}ACCOUNT"] = value
                elif key == 'key': env[f"{prefix}KEY"] = value
                
        cmd = ["rclone", "--config", "/dev/null", "lsf", "--max-depth", "1", f"{remote_name}:"]
        try:
            subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=15, env=env)
            return True, "Connection successful"
        except subprocess.TimeoutExpired:
            return False, "Connection timed out"
        except subprocess.CalledProcessError as e:
            error = e.stderr.strip() if e.stderr else str(e)
            return False, f"Connection failed: {error}"

    @classmethod
    def build_copy_command(cls, remote_name: str, remote_path: str, local_dest: str) -> List[str]:
        """Constructs an rclone copy command."""
        remote_name, remote_path = cls._validate_remote_args(remote_name, remote_path)
        return [
            "rclone", "--config", str(cls.get_config_path()),
            "copy", "--progress", "--",
            f"{remote_name}:{remote_path}",
            local_dest
        ]

    @classmethod
    @contextlib.contextmanager
    def ephemeral_config(cls, source_type: str, config: Dict[str, str], remote_name: str = "fs_remote"):
        """Yield (config_path, remote_name) using a private 0700 dir and 0600 rclone.conf."""
        norm_provider = (source_type or "").strip().lower()
        if norm_provider not in _ALLOWED_RCLONE_PROVIDERS:
            raise ValueError(f"Unsupported rclone provider: {source_type}")
        remote_name, _ = cls._validate_remote_args(remote_name, "")

        def _clean(val) -> str:
            s = str(val or "")
            if any(ch in s for ch in ("\x00", "\n", "\r")):
                raise ValueError("Invalid control character in rclone credential value")
            return s

        lines = [f"[{remote_name}]", f"type = {norm_provider}"]
        if norm_provider == "s3":
            lines.append("provider = Other")
            if config.get("access_key"):
                lines.append(f"access_key_id = {_clean(config['access_key'])}")
            if config.get("secret_key"):
                lines.append(f"secret_access_key = {_clean(config['secret_key'])}")
            if config.get("region"):
                lines.append(f"region = {_clean(config['region'])}")
            if config.get("endpoint"):
                lines.append(f"endpoint = {_clean(config['endpoint'])}")
        elif norm_provider == "b2":
            acct = config.get("b2_account") or config.get("account")
            key = config.get("b2_key") or config.get("key")
            if acct:
                lines.append(f"account = {_clean(acct)}")
            if key:
                lines.append(f"key = {_clean(key)}")
        else:
            for k, v in (config or {}).items():
                if v is not None and re.match(r"^[A-Za-z0-9_]+$", str(k)):
                    lines.append(f"{k} = {_clean(v)}")

        tmp_dir = tempfile.mkdtemp(prefix="fs_rclone_")
        try:
            os.chmod(tmp_dir, 0o700)
            conf_path = os.path.join(tmp_dir, "rclone.conf")
            fd = os.open(conf_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")
            os.chmod(conf_path, 0o600)
            yield conf_path, remote_name
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)

    @classmethod
    def list_files_with_config(cls, source_type: str, config: Dict[str, str], remote_path: str = "") -> List[Dict]:
        """List files recursively with hashes via an ephemeral 0600 rclone.conf."""
        with cls.ephemeral_config(source_type, config) as (conf_path, remote_name):
            _, clean_path = cls._validate_remote_args(remote_name, remote_path)
            bucket = (config.get("bucket") or config.get("s3_bucket") or "").strip("/")
            target = f"{remote_name}:{bucket}/{clean_path.lstrip('/')}" if bucket else f"{remote_name}:{clean_path}"
            cmd = ["rclone", "--config", conf_path, "lsjson", "--recursive", "--files-only", "--hash", "--", target]
            result = subprocess.run(cmd, capture_output=True, text=True, check=True, timeout=120)
            raw_entries = json.loads(result.stdout or "[]")
            files = []
            for entry in raw_entries:
                hashes = entry.get("Hashes", {}) or {}
                files.append({
                    "path": entry.get("Path", ""),
                    "size": int(entry.get("Size", 0) or 0),
                    "mtime": entry.get("ModTime"),
                    "checksum": hashes.get("sha256") or hashes.get("sha1") or hashes.get("md5") or "",
                })
            return files

    @classmethod
    def fetch_file_with_config(cls, source_type: str, config: Dict[str, str], remote_file: str, local_dest: str) -> bool:
        """Download one file via an ephemeral 0600 rclone.conf (no secrets in argv)."""
        with cls.ephemeral_config(source_type, config) as (conf_path, remote_name):
            _, clean_file = cls._validate_remote_args(remote_name, remote_file)
            bucket = (config.get("bucket") or config.get("s3_bucket") or "").strip("/")
            full_src = f"{remote_name}:{bucket}/{clean_file.lstrip('/')}" if bucket else f"{remote_name}:{clean_file}"
            cmd = ["rclone", "--config", conf_path, "copyto", "--", full_src, local_dest]
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
            if result.returncode != 0:
                logger.error("rclone fetch failed: %s", result.stderr.strip())
                return False
            return True
