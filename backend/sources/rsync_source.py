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

        cmd = [
            "ssh", "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=accept-new",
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

    @classmethod
    def dry_run_sync(cls, host: str, user: str, remote_path: str, port: Optional[int] = 22) -> Dict:
        """
        Performs an rsync dry-run to estimate size and file count.
        """
        host, user, port = SSHSource._validate_ssh_target(host, user, port)
        remote_path = SSHSource._validate_remote_path(remote_path)
        if remote_path.startswith("-"):
            raise ValueError("Remote path cannot start with '-'")
        SSHSource.ensure_ssh_key()
        priv_path = SSHSource.get_private_key_path()

        ssh_opts = f"-o BatchMode=yes -o StrictHostKeyChecking=accept-new -i {shlex.quote(str(priv_path))} -p {port}"

        # rsync --dry-run --stats
        cmd = [
            "rsync", "-avz", "--dry-run", "--stats",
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
