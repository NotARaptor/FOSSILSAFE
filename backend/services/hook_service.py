import os
import re
import subprocess
import logging
import time
from typing import List, Dict, Optional
from pathlib import Path

logger = logging.getLogger(__name__)
_VALID_HOOK_ID_RE = re.compile(r"^(pre|post)-[A-Za-z0-9._-]+$")

class HookService:
    def __init__(self, hooks_dir: str = "/etc/fossilsafe/hooks.d"):
        self.hooks_dir = Path(hooks_dir)
        self._ensure_dir()

    def _ensure_dir(self):
        try:
            if not self.hooks_dir.exists():
                self.hooks_dir.mkdir(parents=True, exist_ok=True)
                # Set permissions to root-only for safety if possible
                # os.chmod(self.hooks_dir, 0o700)
        except Exception as e:
            logger.error(f"Failed to create hooks directory {self.hooks_dir}: {e}")

    def list_hooks(self, stage: str = "pre") -> List[Dict]:
        """
        List discovered hooks for a given stage ('pre' or 'post').
        """
        hooks = []
        if not self.hooks_dir.exists():
            return []

        prefix = f"{stage}-"
        try:
            for item in self.hooks_dir.iterdir():
                if item.is_file() and item.name.startswith(prefix) and os.access(item, os.X_OK):
                    hooks.append({
                        "id": item.name,
                        "name": item.name[len(prefix):].replace("-", " ").title(),
                        "path": str(item),
                        "stage": stage
                    })
        except Exception as e:
            logger.error(f"Error listing hooks: {e}")
        
        return sorted(hooks, key=lambda x: x["id"])

    def execute_hook(self, hook_id: str, job_id: int, env: Optional[Dict] = None) -> Dict:
        """
        Execute a hook script securely.
        """
        if (
            not isinstance(hook_id, str)
            or not hook_id
            or "/" in hook_id
            or "\\" in hook_id
            or ".." in hook_id
            or "\x00" in hook_id
            or not _VALID_HOOK_ID_RE.match(hook_id)
        ):
            return {"success": False, "error": f"Invalid hook identifier: {hook_id!r}", "exit_code": -1}

        hooks_root = self.hooks_dir.resolve()
        candidate = self.hooks_dir / hook_id
        if candidate.is_symlink():
            return {"success": False, "error": f"Hook {hook_id} symlink is not allowed", "exit_code": -1}
        hook_path = candidate.resolve()
        if hook_path.parent != hooks_root or not hook_path.is_file() or not os.access(hook_path, os.X_OK):
            return {"success": False, "error": f"Hook {hook_id} not found or not executable", "exit_code": -1}

        try:
            dir_st = os.stat(hooks_root)
            file_st = os.stat(hook_path)
        except OSError as exc:
            return {"success": False, "error": f"Unable to inspect hook {hook_id}: {exc}", "exit_code": -1}

        if (dir_st.st_mode & 0o022) != 0 or (file_st.st_mode & 0o022) != 0:
            return {"success": False, "error": f"Hook {hook_id} or its directory must not be group/world writable", "exit_code": -1}
        if hooks_root == Path("/etc/fossilsafe/hooks.d").resolve() and (dir_st.st_uid != 0 or file_st.st_uid != 0):
            return {"success": False, "error": f"Hook {hook_id} and /etc/fossilsafe/hooks.d must be owned by root", "exit_code": -1}

        logger.info(f"Executing {hook_id} for Job {job_id}")
        
        # Prepare minimal sanitized environment (never leak process secrets/keys)
        execution_env = {
            "PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin",
            "HOME": "/var/lib/fossilsafe",
            "LANG": os.environ.get("LANG", "C.UTF-8"),
            "LC_ALL": os.environ.get("LC_ALL", "C.UTF-8"),
            "TZ": os.environ.get("TZ", "UTC"),
            "FOSSILSAFE_JOB_ID": str(job_id),
        }
        if env:
            execution_env.update(env)

        start_time = time.time()
        try:
            result = subprocess.run(
                [str(hook_path)],
                capture_output=True,
                text=True,
                env=execution_env,
                timeout=300 # 5 minute timeout
            )
            
            duration = time.time() - start_time
            success = result.returncode == 0
            
            return {
                "success": success,
                "exit_code": result.returncode,
                "stdout": result.stdout,
                "stderr": result.stderr,
                "duration": duration
            }
        except subprocess.TimeoutExpired:
            return {
                "success": False,
                "error": "Timeout expired",
                "duration": time.time() - start_time,
                "exit_code": 124
            }
        except Exception as e:
            logger.error(f"Hook execution failed: {e}")
            return {
                "success": False,
                "error": str(e),
                "duration": time.time() - start_time,
                "exit_code": 1
            }

hook_service = HookService()
