"""
Tape Spanning Manager - Handles multi-volume archives across multiple tapes.
"""
import os
import secrets
import shutil
import subprocess
import tempfile
import threading
from typing import Dict, Optional, Callable, List
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum


class SpanningState(Enum):
    """State of a spanning operation."""
    IDLE = 'idle'
    RUNNING = 'running'
    WAITING_FOR_TAPE = 'waiting_for_tape'
    TAPE_CHANGE_IN_PROGRESS = 'tape_change_in_progress'
    COMPLETED = 'completed'
    FAILED = 'failed'


@dataclass
class TapeSequence:
    """Tracks tapes used in a spanning archive."""
    job_id: int
    tapes: List[Dict] = field(default_factory=list)
    current_index: int = 0
    created_at: datetime = field(default_factory=datetime.now)
    
    def add_tape(self, barcode: str, start_file: str = None):
        """Add a tape to the sequence."""
        self.tapes.append({
            'barcode': barcode,
            'index': len(self.tapes),
            'start_file': start_file,
            'added_at': datetime.now().isoformat(),
        })
        self.current_index = len(self.tapes) - 1
    
    def get_current_tape(self) -> Optional[Dict]:
        """Get current tape info."""
        if 0 <= self.current_index < len(self.tapes):
            return self.tapes[self.current_index]
        return None


@dataclass
class SpanningSession:
    """Active spanning session."""
    job_id: int
    state: SpanningState = SpanningState.IDLE
    tape_sequence: TapeSequence = None
    total_bytes_written: int = 0
    current_tape_bytes: int = 0
    error: Optional[str] = None
    waiting_since: Optional[datetime] = None
    callback: Optional[Callable] = None


class TapeSpanningManager:
    """Manages multi-volume tape spanning operations."""
    
    def __init__(self, tape_controller, socketio=None, log_callback=None):
        self.tape_controller = tape_controller
        self.socketio = socketio
        self.log_callback = log_callback
        self._sessions: Dict[int, SpanningSession] = {}
        self._lock = threading.Lock()
        self._tape_change_events: Dict[int, threading.Event] = {}
        self._session_drives: Dict[int, int] = {}
        self._job_dirs: Dict[int, str] = {}
    
    def _log(self, message: str, level: str = 'info'):
        """Log a message."""
        if self.log_callback:
            self.log_callback(message, level)
        else:
            print(f"[{level.upper()}] {message}")
    
    def _emit(self, event: str, data: Dict):
        """Emit a SocketIO event."""
        if self.socketio:
            from backend.utils.socketio_auth import emit_authorized_socketio_event
            emit_authorized_socketio_event(self.socketio, event, data, namespace='/')
    
    def create_session(self, job_id: int, initial_tape: str, drive: int = 0) -> SpanningSession:
        """Create a new spanning session for a job."""
        with self._lock:
            session = SpanningSession(
                job_id=job_id,
                state=SpanningState.IDLE,
                tape_sequence=TapeSequence(job_id=job_id)
            )
            session.tape_sequence.add_tape(initial_tape)
            self._sessions[job_id] = session
            self._tape_change_events[job_id] = threading.Event()
            self._session_drives[job_id] = drive
            return session
    
    def get_session(self, job_id: int) -> Optional[SpanningSession]:
        """Get active session for a job."""
        return self._sessions.get(job_id)
    
    def request_tape_change(self, job_id: int, reason: str = "Tape full") -> bool:
        """
        Request a tape change, pausing the job until new tape is ready.
        
        This is called when tar reports end of media.
        """
        session = self.get_session(job_id)
        if not session:
            self._log(f"No spanning session for job {job_id}", 'error')
            return False
        
        session.state = SpanningState.WAITING_FOR_TAPE
        session.waiting_since = datetime.now()
        
        current_tape = session.tape_sequence.get_current_tape()
        tape_num = len(session.tape_sequence.tapes)
        
        self._log(f"Job {job_id}: Requesting tape change. Tape {tape_num} ({current_tape['barcode']}) full.")
        
        # Emit event for UI
        self._emit('tape_change_required', {
            'job_id': job_id,
            'reason': reason,
            'current_tape': current_tape['barcode'],
            'tape_number': tape_num,
            'bytes_written': session.total_bytes_written,
        })
        
        return True
    
    def provide_next_tape(self, job_id: int, barcode: str) -> bool:
        """
        Provide the next tape for a spanning operation.
        Called by UI when user selects next tape.
        """
        from backend.utils.validation import validate_data_tape_eligibility
        ok, reason = validate_data_tape_eligibility([barcode], getattr(self, 'db', None), 'backup')
        if not ok:
            self._log(f"Rejected next tape {barcode} for job {job_id}: {reason}", 'error')
            return False

        with self._lock:
            session = self._sessions.get(job_id)
            if not session:
                return False
            if session.state != SpanningState.WAITING_FOR_TAPE:
                self._log(f"Job {job_id} not waiting for tape", 'warning')
                return False
            session.state = SpanningState.TAPE_CHANGE_IN_PROGRESS
            event = self._tape_change_events.setdefault(job_id, threading.Event())
            drive = self._session_drives.get(job_id, 0)

        try:
            # Unload current tape
            self.tape_controller.unload_tape(drive=drive)
            
            # Load new tape
            self.tape_controller.load_tape(barcode, drive=drive)
            
            # Add to sequence
            with self._lock:
                session.tape_sequence.add_tape(barcode)
                session.current_tape_bytes = 0
                session.state = SpanningState.RUNNING
                tape_num = len(session.tape_sequence.tapes)
                event.set()
            
            self._log(f"Job {job_id}: Tape changed to {barcode} (tape {tape_num})")
            
            # Emit success
            self._emit('tape_change_complete', {
                'job_id': job_id,
                'new_tape': barcode,
                'tape_number': tape_num,
            })
            
            return True
            
        except Exception as e:
            with self._lock:
                session.state = SpanningState.FAILED
                session.error = str(e)
                event.set()
            self._log(f"Tape change failed: {e}", 'error')
            return False
    
    def wait_for_tape(self, job_id: int, timeout: int = 3600) -> bool:
        """
        Wait for tape to be available (called from backup process).
        """
        session = self.get_session(job_id)
        if not session:
            return False
        
        with self._lock:
            if session.state == SpanningState.RUNNING:
                return True
            event = self._tape_change_events.setdefault(job_id, threading.Event())
        
        # Wait for tape change without clearing a pre-set signal before waiting
        result = event.wait(timeout=timeout)
        with self._lock:
            event.clear()
        
        if not result:
            self._log(f"Job {job_id}: Timed out waiting for tape change", 'warning')
            with self._lock:
                session.state = SpanningState.FAILED
                session.error = "Tape change timeout"
            return False
        
        return session.state == SpanningState.RUNNING
    
    def complete_session(self, job_id: int):
        """Mark spanning session as complete."""
        session = self.get_session(job_id)
        if session:
            session.state = SpanningState.COMPLETED
            self._log(f"Job {job_id}: Spanning complete. Used {len(session.tape_sequence.tapes)} tapes.")
    
    def fail_session(self, job_id: int, error: str):
        """Mark spanning session as failed."""
        session = self.get_session(job_id)
        if session:
            session.state = SpanningState.FAILED
            session.error = error
    
    def get_session_status(self, job_id: int) -> Optional[Dict]:
        """Get current status of a spanning session."""
        session = self.get_session(job_id)
        if not session:
            return None
        
        return {
            'job_id': job_id,
            'state': session.state.value,
            'tape_count': len(session.tape_sequence.tapes),
            'current_tape': session.tape_sequence.get_current_tape(),
            'total_bytes': session.total_bytes_written,
            'waiting_since': session.waiting_since.isoformat() if session.waiting_since else None,
            'error': session.error,
        }
    
    def _get_internal_api_base_url(self) -> str:
        env_url = os.environ.get('FOSSILSAFE_INTERNAL_API_URL', '').strip()
        if env_url:
            return env_url.rstrip('/')
        host = '127.0.0.1'
        port = 5000
        try:
            from backend import config_store
            cfg = config_store.load_config() or {}
            cfg_host = str(cfg.get('backend_bind_host') or cfg.get('host') or '127.0.0.1').strip()
            if cfg_host and cfg_host not in ('0.0.0.0', '::'):
                host = cfg_host
            cfg_port = cfg.get('backend_port') or cfg.get('port')
            if cfg_port is not None:
                port = int(cfg_port)
        except Exception:
            pass
        return f"http://{host}:{port}"

    def _allocate_job_dir(self, job_id: int) -> str:
        self.cleanup_job_artifacts(job_id)
        data_dir = os.environ.get('FOSSILSAFE_DATA_DIR', '').strip()
        if data_dir:
            base_dir = os.path.join(data_dir, 'runtime', 'spanning')
            os.makedirs(base_dir, mode=0o700, exist_ok=True)
            os.chmod(base_dir, 0o700)
            job_dir = tempfile.mkdtemp(prefix=f'job_{job_id}_', dir=base_dir)
        else:
            job_dir = tempfile.mkdtemp(prefix=f'fossilsafe-span-{job_id}-')
        os.chmod(job_dir, 0o700)
        self._job_dirs[job_id] = job_dir
        return job_dir

    def cleanup_job_artifacts(self, job_id: int) -> None:
        job_dir = self._job_dirs.pop(job_id, None)
        if job_dir and os.path.exists(job_dir):
            shutil.rmtree(job_dir, ignore_errors=True)

    def build_tar_command(self, job_id: int, device: str, files_list: str, 
                          extra_args: List[str] = None) -> List[str]:
        """
        Build tar command with multi-volume support.
        
        The new-volume-script is called when tape is full.
        """
        job_dir = self._allocate_job_dir(job_id)
        script_path = os.path.join(job_dir, f"tape_change_{secrets.token_hex(8)}.sh")
        self._create_tape_change_script(script_path, job_id, job_dir=job_dir)
        
        cmd = [
            'tar',
            '-cvf', device,
            '--multi-volume',
            f'--new-volume-script={script_path}',
            '-T', files_list,
        ]
        
        if extra_args:
            cmd.extend(extra_args)
        
        return cmd
    
    def _create_tape_change_script(self, path: str, job_id: int, job_dir: Optional[str] = None):
        """Create the script that tar calls when it needs a new volume."""
        api_key = ""
        try:
            from backend import config_store
            api_key = (config_store.load_config() or {}).get('api_key', '') or ''
        except Exception:
            api_key = ""

        api_key = api_key.replace('\r', '').replace('\n', '')
        base_url = self._get_internal_api_base_url()
        target_dir = job_dir or os.path.dirname(os.path.abspath(path))

        curl_cfg_flag = ''
        if api_key:
            cfg_path = os.path.join(target_dir, 'curl_auth.cfg')
            escaped_key = api_key.replace('\\', '\\\\').replace('"', '\\"')
            fd_cfg = os.open(cfg_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd_cfg, 'w', encoding='utf-8') as cf:
                    cf.write(f'header = "X-API-Key: {escaped_key}"\n')
                os.chmod(cfg_path, 0o600)
            except Exception:
                try:
                    os.close(fd_cfg)
                except OSError:
                    pass
                raise
            quoted_cfg = cfg_path.replace("'", "'\"'\"'")
            curl_cfg_flag = f"-K '{quoted_cfg}' "

        script = f"""#!/bin/bash
# FossilSafe tape change script for job {job_id}
# This signals the backend to request a tape change

curl --connect-timeout 5 --max-time 15 -X POST {curl_cfg_flag}"{base_url}/api/spanning/{job_id}/request-change" \\
    -H "Content-Type: application/json" \\
    -d '{{"reason": "Tape full"}}' || true

# Wait for tape change to complete
MAX_WAIT=3600
WAITED=0
while [ $WAITED -lt $MAX_WAIT ]; do
    STATUS=$(curl --connect-timeout 5 --max-time 15 -s {curl_cfg_flag}"{base_url}/api/spanning/{job_id}/status" | grep -oE '"state"[[:space:]]*:[[:space:]]*"[^"]*"' | sed -E 's/.*"([^"]+)"$/\\1/')
    if [ "$STATUS" = "running" ]; then
        exit 0  # Continue with new tape
    elif [ "$STATUS" = "failed" ]; then
        exit 1  # Abort
    fi
    sleep 2
    WAITED=$((WAITED + 2))
done

exit 1  # Timeout
"""
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(script)
            os.chmod(path, 0o700)
        except Exception:
            try:
                os.close(fd)
            except OSError:
                pass
            raise
