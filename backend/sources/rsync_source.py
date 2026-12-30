import subprocess
import os
import logging
import shlex
from typing import Dict, List, Optional, Tuple
from backend.sources.ssh_source import SSHSource

logger = logging.getLogger(__name__)

class RsyncSource:
    """
    Handler for remote sources via Rsync over SSH.
    Uses the same appliance SSH key as SSHSource.
    """
    
    @classmethod
    def test_connection(cls, host: str, user: str, port: Optional[int] = 22) -> Tuple[bool, str]:
        """Tests Rsync connectivity using the appliance key."""
        try:
            host, user, port = SSHSource._validate_ssh_target(host, user, port)
        except ValueError as e:
            return False, str(e)
        SSHSource.ensure_ssh_key()
        priv_path = SSHSource.get_private_key_path()

        known_hosts = SSHSource.get_known_hosts_path()
        cmd = [
            "ssh", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new",
            "-o", f"UserKnownHostsFile={known_hosts}",
            "-i", str(priv_path),
            "-p", str(port),
            "--",
            f"{user}@{host}",
            "rsync --version"
        ]
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
            if result.returncode == 0 and "rsync  version" in result.stdout:
                return True, "Rsync connection successful"
            else:
                error = result.stderr.strip() or f"Return code: {result.returncode}"
                if "command not found" in error.lower():
                    return False, "Rsync is not installed on the remote host"
                return False, f"Rsync connection failed: {error}"
        except subprocess.TimeoutExpired:
            return False, "Connection timed out"
        except Exception as e:
            return False, f"Unexpected error: {str(e)}"

    @staticmethod
    def normalize_config(source: Dict) -> Dict:
        """Normalize rsync/ssh source config keys across legacy and current schemas."""
        return {
            "host": source.get("host") or source.get("rsync_host") or "",
            "user": source.get("username") or source.get("rsync_user") or "",
            "port": int(source.get("port") or source.get("rsync_port") or 22),
            "path": source.get("source_path") or source.get("path") or "",
        }

    @classmethod
    def dry_run_sync(
        cls,
        host: str,
        user: str,
        remote_path: str,
        port: Optional[int] = 22,
        known_hosts_path: Optional[str] = None,
    ) -> Dict:
        """
        Performs an rsync dry-run to estimate size and file count.
        """
        host, user, port = SSHSource._validate_ssh_target(host, user, port)
        remote_path = SSHSource._validate_remote_path(remote_path)
        if remote_path.startswith("-"):
            raise ValueError("Remote path cannot start with '-'")
        SSHSource.ensure_ssh_key()
        priv_path = SSHSource.get_private_key_path()
        strict_mode = "yes" if known_hosts_path else "accept-new"
        known_hosts = known_hosts_path or str(SSHSource.get_known_hosts_path())
        ssh_opts = (
            f"-o BatchMode=yes -o StrictHostKeyChecking={strict_mode} "
            f"-o UserKnownHostsFile={shlex.quote(str(known_hosts))} "
            f"-i {shlex.quote(str(priv_path))} -p {port}"
        )

        # rsync --dry-run --stats --protect-args (prevents remote shell expansion)
        cmd = [
            "rsync", "-avz", "--protect-args", "--dry-run", "--stats",
            "-e", f"ssh {ssh_opts}",
            "--",
            f"{user}@{host}:{remote_path}",
            "/tmp/rsync_dry_run_unused" # Dest doesn't matter for dry-run --stats
        ]
        
        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if result.returncode != 0:
                raise Exception(f"Rsync dry-run failed: {result.stderr}")
            
            # Parse stats
            stats = {}
            for line in result.stdout.split('\n'):
                if ":" in line:
                    key, val = line.split(":", 1)
                    stats[key.strip()] = val.strip()
            
            return {
                'file_count': int(stats.get('Number of files', '0').replace(',', '')),
                'total_size': int(stats.get('Total file size', '0').split()[0].replace(',', '')),
                'duration_ms': 0 # Not relevant for dry-run
            }
        except Exception as e:
            logger.error(f"Rsync dry-run failed: {e}")
            raise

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
        """Fetch a single remote file via rsync over SSH."""
        try:
            host, user, port = SSHSource._validate_ssh_target(host, user, port)
            remote_path = SSHSource._validate_remote_path(remote_path)
            if remote_path.startswith("-"):
                raise ValueError("Remote path cannot start with '-'")
        except ValueError as e:
            logger.error(f"Invalid rsync parameters: {e}")
            return False
        SSHSource.ensure_ssh_key()
        priv_path = SSHSource.get_private_key_path()
        strict_mode = "yes" if known_hosts_path else "accept-new"
        known_hosts = known_hosts_path or str(SSHSource.get_known_hosts_path())
        ssh_opts = (
            f"-o BatchMode=yes -o StrictHostKeyChecking={strict_mode} "
            f"-o UserKnownHostsFile={shlex.quote(str(known_hosts))} "
            f"-i {shlex.quote(str(priv_path))} -p {port}"
        )
        cmd = [
            "rsync", "-az", "--protect-args",
            "-e", f"ssh {ssh_opts}",
            "--",
            f"{user}@{host}:{remote_path}",
            local_dest,
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=300)
            return True
        except Exception as e:
            logger.error(f"Rsync fetch failed: {e}")
            return False
