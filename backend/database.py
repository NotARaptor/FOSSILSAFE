#!/usr/bin/env python3
"""
Database Module - SQLite database for tracking jobs, tapes, and archived files
"""

import sqlite3
import hashlib
import hmac
import json
import os
import re
import secrets
import shutil
import tempfile
import logging
from datetime import datetime, timezone
from typing import List, Dict, Optional, Tuple
import threading
import queue
import time

logger = logging.getLogger(__name__)


def now_utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_json_loads(data, default=None):
    """Safely load JSON with fallback."""
    if default is None:
        default = []
    if not data:
        return default
    try:
        return json.loads(data)
    except (json.JSONDecodeError, TypeError):
        return default


class ConnectionPool:
    """
    Thread-safe connection pool for SQLite.
    Each thread gets its own connection to avoid threading issues.
    """
    
    def __init__(self, db_path: str, pool_size: int = 48, timeout: int = 5):
        self.db_path = db_path
        self.pool_size = pool_size
        self.timeout = timeout
        self._pool = queue.Queue(maxsize=pool_size)
        self._all_connections: List[sqlite3.Connection] = []
        self._retired_connections: List[sqlite3.Connection] = []
        self._checked_out: Dict[int, Tuple[sqlite3.Connection, int, threading.Thread, int]] = {}
        self._lock = threading.RLock()
        self._local = threading.local()
        self._closed = False
        self._generation = 0
        
        logger.info(f"Initialized connection pool: size={pool_size}, timeout={timeout}s")
    
    def _create_connection(self) -> sqlite3.Connection:
        """Create a new database connection with optimal settings (caller must hold self._lock or register cleanly)."""
        conn = sqlite3.connect(
            self.db_path,
            check_same_thread=False,
            timeout=30.0
        )
        conn.row_factory = sqlite3.Row
        try:
            conn.execute('PRAGMA journal_mode=WAL')
            conn.execute('PRAGMA synchronous=NORMAL')
            conn.execute('PRAGMA busy_timeout=30000')
        except Exception:
            conn.close()
            raise

        with self._lock:
            self._all_connections.append(conn)

        return conn

    @staticmethod
    def _close_quietly(conn: Optional[sqlite3.Connection]) -> None:
        if conn is None:
            return
        try:
            if getattr(conn, 'in_transaction', False):
                conn.rollback()
        except Exception:
            pass
        try:
            conn.close()
        except Exception:
            pass

    def _get_local_conn(self) -> Tuple[Optional[sqlite3.Connection], int]:
        entry = getattr(self._local, 'conn_entry', None)
        if isinstance(entry, tuple) and len(entry) == 2:
            return entry
        legacy = getattr(self._local, 'conn', None)
        if legacy is not None:
            return legacy, self._generation
        return None, -1

    def _set_local_conn(self, conn: Optional[sqlite3.Connection], generation: int) -> None:
        if conn is None:
            self._local.conn_entry = None
            self._local.conn = None
        else:
            self._local.conn_entry = (conn, generation)
            self._local.conn = conn

    def _discard_connection_locked(self, conn: sqlite3.Connection) -> None:
        self._checked_out.pop(id(conn), None)
        if conn in self._all_connections:
            self._all_connections.remove(conn)
        local_conn, _ = self._get_local_conn()
        if local_conn is conn:
            self._set_local_conn(None, -1)

    def _reclaim_dead_threads(self) -> bool:
        reclaimed = []
        reclaimed_any = False
        with self._lock:
            for cid, (c_obj, _tid, owner_thread, c_gen) in list(self._checked_out.items()):
                if owner_thread is not None and not owner_thread.is_alive():
                    reclaimed.append((c_obj, c_gen))
                    del self._checked_out[cid]
        for c_obj, c_gen in reclaimed:
            with self._lock:
                stale = self._closed or c_gen != self._generation
            if stale:
                with self._lock:
                    if c_obj in self._all_connections:
                        self._all_connections.remove(c_obj)
                    if c_obj in self._retired_connections:
                        self._retired_connections.remove(c_obj)
                self._close_quietly(c_obj)
                reclaimed_any = True
                continue
            try:
                if c_obj.in_transaction:
                    c_obj.rollback()
                c_obj.execute('SELECT 1')
                self._pool.put(c_obj, block=False)
                reclaimed_any = True
            except Exception:
                with self._lock:
                    if c_obj in self._all_connections:
                        self._all_connections.remove(c_obj)
                self._close_quietly(c_obj)
                reclaimed_any = True
        return reclaimed_any

    def get_connection(self) -> sqlite3.Connection:
        """
        Get a connection for the current thread.
        Uses thread-local storage to cache one connection per thread/request.
        MUST call return_connection() to clear this cache and return to pool.
        """
        with self._lock:
            if self._closed:
                raise RuntimeError("Connection pool is closed")
            gen = self._generation
            local_conn, local_gen = self._get_local_conn()
            if local_conn is not None and local_gen == gen and id(local_conn) in self._checked_out:
                try:
                    local_conn.execute('SELECT 1')
                    return local_conn
                except sqlite3.Error:
                    self._discard_connection_locked(local_conn)
                    self._close_quietly(local_conn)
            elif local_conn is not None:
                # Stale thread-local from closed/reset generation
                self._set_local_conn(None, -1)

        deadline = time.monotonic() + float(self.timeout)
        conn: Optional[sqlite3.Connection] = None

        while conn is None:
            with self._lock:
                if self._closed:
                    raise RuntimeError("Connection pool is closed")
                gen = self._generation

            # 1. Try non-blocking checkout from idle pool
            try:
                candidate = self._pool.get(block=False)
            except queue.Empty:
                candidate = None

            if candidate is not None:
                try:
                    candidate.execute('SELECT 1')
                    conn = candidate
                except sqlite3.Error:
                    with self._lock:
                        self._discard_connection_locked(candidate)
                    self._close_quietly(candidate)
                    continue
            else:
                # 2. Create new connection under _lock if capacity remains
                with self._lock:
                    if self._closed:
                        raise RuntimeError("Connection pool is closed")
                    if len(self._all_connections) < self.pool_size:
                        conn = self._create_connection()
                        gen = self._generation

                if conn is None:
                    # 3. Reclaim any connections orphaned by terminated threads
                    if self._reclaim_dead_threads():
                        continue

                    # 4. Block on pool queue for remaining timeout budget
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TimeoutError(f"Could not get database connection within {self.timeout}s")

                    try:
                        candidate = self._pool.get(timeout=min(remaining, 0.25))
                    except queue.Empty:
                        if time.monotonic() >= deadline:
                            raise TimeoutError(f"Could not get database connection within {self.timeout}s")
                        continue

                    try:
                        candidate.execute('SELECT 1')
                        conn = candidate
                    except sqlite3.Error:
                        with self._lock:
                            self._discard_connection_locked(candidate)
                        self._close_quietly(candidate)
                        continue

            cur_thread = threading.current_thread()
            cur_tid = threading.get_ident()
            with self._lock:
                if self._closed:
                    if conn in self._all_connections:
                        self._all_connections.remove(conn)
                    self._close_quietly(conn)
                    raise RuntimeError("Connection pool was closed during checkout")
                if gen != self._generation:
                    if conn in self._all_connections:
                        self._all_connections.remove(conn)
                    if conn in self._retired_connections:
                        self._retired_connections.remove(conn)
                    self._close_quietly(conn)
                    conn = None
                    continue
                self._checked_out[id(conn)] = (conn, cur_tid, cur_thread, gen)

        self._set_local_conn(conn, gen)
        return conn
    
    def _migrate_logs_schema(self, conn):
        """Ensure logs table has hash columns."""
        try:
            cursor = conn.cursor()
            cursor.execute("PRAGMA table_info(logs)")
            columns = [info[1] for info in cursor.fetchall()]
            
            if 'hash' not in columns:
                logger.info("Migrating logs table: adding hash column")
                cursor.execute("ALTER TABLE logs ADD COLUMN hash TEXT")
                
            if 'previous_hash' not in columns:
                logger.info("Migrating logs table: adding previous_hash column")
                cursor.execute("ALTER TABLE logs ADD COLUMN previous_hash TEXT")
                
            conn.commit()
        except Exception as e:
            logger.error(f"Failed to migrate logs schema: {e}")

    def return_connection(self, conn: Optional[sqlite3.Connection]):
        """Return a connection to the pool with ownership, duplicate, and transaction guards."""
        if conn is None:
            return

        cur_tid = threading.get_ident()
        with self._lock:
            entry = self._checked_out.get(id(conn))
            if entry is None:
                # Ignore duplicate returns or connections not belonging to active checkouts
                return
            _c_obj, owner_tid, _owner_thread, c_gen = entry
            if owner_tid != cur_tid:
                raise RuntimeError("Connection returned by a thread that did not check it out")
            del self._checked_out[id(conn)]
            local_conn, _ = self._get_local_conn()
            if local_conn is conn:
                self._set_local_conn(None, -1)
            stale_or_closed = self._closed or (c_gen != self._generation)
            if stale_or_closed:
                if conn in self._all_connections:
                    self._all_connections.remove(conn)
                if conn in self._retired_connections:
                    self._retired_connections.remove(conn)

        if stale_or_closed:
            self._close_quietly(conn)
            return

        try:
            if conn.in_transaction:
                conn.rollback()
            conn.execute('SELECT 1')
        except sqlite3.Error:
            with self._lock:
                if conn in self._all_connections:
                    self._all_connections.remove(conn)
            self._close_quietly(conn)
            return

        # Re-check pool state atomically before publishing to _pool
        with self._lock:
            if self._closed or c_gen != self._generation:
                if conn in self._all_connections:
                    self._all_connections.remove(conn)
                if conn in self._retired_connections:
                    self._retired_connections.remove(conn)
                self._close_quietly(conn)
                return
            try:
                self._pool.put(conn, block=False)
                return
            except queue.Full:
                if conn in self._all_connections:
                    self._all_connections.remove(conn)

        self._close_quietly(conn)
    
    def close_all(self):
        """Close idle connections and retire in-flight connections owned by other threads."""
        cur_tid = threading.get_ident()
        conns_to_close = []
        with self._lock:
            self._closed = True
            self._generation += 1
            while not self._pool.empty():
                try:
                    idle_conn = self._pool.get(block=False)
                    if idle_conn in self._all_connections:
                        self._all_connections.remove(idle_conn)
                    conns_to_close.append(idle_conn)
                except queue.Empty:
                    break
            for conn in list(self._all_connections):
                self._all_connections.remove(conn)
                entry = self._checked_out.get(id(conn))
                if entry is not None and entry[1] != cur_tid:
                    if conn not in self._retired_connections:
                        self._retired_connections.append(conn)
                else:
                    self._checked_out.pop(id(conn), None)
                    conns_to_close.append(conn)
            for conn in list(self._retired_connections):
                entry = self._checked_out.get(id(conn))
                if entry is None:
                    self._retired_connections.remove(conn)
                    conns_to_close.append(conn)
            self._set_local_conn(None, -1)

        for conn in conns_to_close:
            self._close_quietly(conn)

    def reset_pool(self):
        """Invalidate current generation and close idle connections; in-flight connections close on return."""
        conns_to_close = []
        with self._lock:
            self._generation += 1
            while not self._pool.empty():
                try:
                    idle_conn = self._pool.get(block=False)
                    if idle_conn in self._all_connections:
                        self._all_connections.remove(idle_conn)
                    conns_to_close.append(idle_conn)
                except queue.Empty:
                    break
            checked_ids = set(self._checked_out.keys())
            for conn in list(self._all_connections):
                self._all_connections.remove(conn)
                if id(conn) in checked_ids:
                    if conn not in self._retired_connections:
                        self._retired_connections.append(conn)
                else:
                    conns_to_close.append(conn)
            self._set_local_conn(None, -1)
            self._closed = False

        for conn in conns_to_close:
            self._close_quietly(conn)

        logger.info("Connection pool reset")


class Database:
    """SQLite database manager for LTO backup system"""
    
    ACTIVE_JOB_STATUSES = (
        'pending', 'running', 'queued', 'paused', 'pausing', 'resuming',
        'waiting_for_tape', 'waiting_for_drive', 'queued_waiting_media',
        'blocked', 'cancelling', 'cancel_requested', 'initializing', 'verifying',
    )
    ACTIVE_RESTORE_STATUSES = (
        'pending', 'running', 'waiting_for_tape', 'cancelling', 'cancel_requested',
    )

    def __init__(self, db_path: str = 'lto_backup.db', pool_size: int = 48, pool_timeout: int = 5):
        self.db_path = db_path
        self.pool = ConnectionPool(db_path, pool_size, pool_timeout)
        self._lock = threading.RLock()
        self._audit_lock = threading.RLock()
        self._initialize_database()
    
    def _get_conn(self):
        """Get a database connection from the pool."""
        return self.pool.get_connection()
    
    def _create_connection(self):
        """Create a new database connection (for backward compatibility)."""
        return self.pool._create_connection()
    
    def close(self):
        """Close all database connections in the pool."""
        self.pool.close_all()

    def release_connection(self):
        """
        Return the current thread's connection to the pool.
        Should be called at the end of a request or task.
        """
        local_conn, _ = self.pool._get_local_conn()
        if local_conn is not None:
            self.pool.return_connection(local_conn)

    def execute(self, sql: str, parameters: tuple = ()):
        """Execute a SQL query and return the cursor."""
        conn = self._get_conn()
        try:
            return conn.execute(sql, parameters)
        except sqlite3.OperationalError as exc:
            if 'disk i/o error' in str(exc).lower():
                logger.warning("SQLite disk I/O error on execute; resetting connection pool")
                try:
                    self.pool.return_connection(conn)
                except Exception:
                    pass
                self.pool.reset_pool()
                conn = self._get_conn()
                return conn.execute(sql, parameters)
            raise

    def reset_pool(self):
        """Reset all connections in the pool."""
        self.pool.reset_pool()

    def commit(self):
        """Commit the current transaction."""
        conn = self._get_conn()
        conn.commit()

    def rollback(self):
        """Roll back the current transaction."""
        conn = self._get_conn()
        conn.rollback()

    def replace_from_backup(self, source_db_path: str, audit_head_path: Optional[str] = None):
        """Safely replace the active SQLite database file from a verified backup."""
        if self.db_path == ':memory:':
            raise ValueError("Cannot replace an in-memory database from file")
        if not source_db_path or not os.path.isfile(source_db_path):
            raise FileNotFoundError(f"Backup database not found: {source_db_path}")

        # Validate backup integrity before closing active pool or touching WAL/SHM sidecars
        check_conn = sqlite3.connect(f"file:{os.path.abspath(source_db_path)}?mode=ro", uri=True)
        try:
            row = check_conn.execute("PRAGMA integrity_check").fetchone()
            if not row or str(row[0]).lower() != "ok":
                raise ValueError(f"Backup database failed PRAGMA integrity_check: {row}")
        finally:
            check_conn.close()

        resolved_head_src = audit_head_path
        if not resolved_head_src:
            candidate_head = f"{source_db_path}.audit-head"
            if os.path.isfile(candidate_head):
                resolved_head_src = candidate_head

        with self._lock:
            db_dir = os.path.dirname(os.path.abspath(self.db_path)) or '.'
            os.makedirs(db_dir, exist_ok=True)
            fd, tmp_path = tempfile.mkstemp(prefix='.dr_restore_', suffix='.db', dir=db_dir)
            os.close(fd)
            try:
                shutil.copy2(source_db_path, tmp_path)
                os.chmod(tmp_path, 0o600)
                with open(tmp_path, 'rb') as staged_fp:
                    os.fsync(staged_fp.fileno())
            except Exception:
                if os.path.exists(tmp_path):
                    os.unlink(tmp_path)
                raise

            pool_size = self.pool.pool_size
            pool_timeout = self.pool.timeout
            self.pool.close_all()

            moved_sidecars: List[Tuple[str, str]] = []
            replace_succeeded = False
            try:
                for suffix in ('-wal', '-shm'):
                    sidecar = f"{self.db_path}{suffix}"
                    if os.path.exists(sidecar):
                        backup_sidecar = f"{sidecar}.pre_replace.{os.getpid()}"
                        if os.path.exists(backup_sidecar):
                            os.unlink(backup_sidecar)
                        os.replace(sidecar, backup_sidecar)
                        moved_sidecars.append((sidecar, backup_sidecar))

                os.replace(tmp_path, self.db_path)
                if resolved_head_src and os.path.isfile(resolved_head_src):
                    head_dst = f"{self.db_path}.audit-head"
                    hfd, tmp_head = tempfile.mkstemp(prefix='.dr_head_', dir=db_dir)
                    os.close(hfd)
                    try:
                        shutil.copy2(resolved_head_src, tmp_head)
                        os.chmod(tmp_head, 0o600)
                        os.replace(tmp_head, head_dst)
                    finally:
                        if os.path.exists(tmp_head):
                            os.unlink(tmp_head)
                replace_succeeded = True
            except Exception:
                for orig_sidecar, backup_sidecar in reversed(moved_sidecars):
                    if os.path.exists(backup_sidecar) and not os.path.exists(orig_sidecar):
                        try:
                            os.replace(backup_sidecar, orig_sidecar)
                        except OSError as restore_err:
                            logger.error(f"Failed to restore sidecar {orig_sidecar} after DB replace failure: {restore_err}")
                if os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                raise
            finally:
                if replace_succeeded:
                    for _orig_sidecar, backup_sidecar in moved_sidecars:
                        if os.path.exists(backup_sidecar):
                            try:
                                os.unlink(backup_sidecar)
                            except OSError:
                                pass
                self.pool = ConnectionPool(self.db_path, pool_size, pool_timeout)

            self._initialize_database()
            if replace_succeeded and not resolved_head_src:
                # Re-anchor the external audit checkpoint if the backup predated sidecar export.
                try:
                    head_row = self.execute(
                        "SELECT id, hash FROM audit_log ORDER BY id DESC LIMIT 1"
                    ).fetchone()
                    if head_row and head_row['hash'] and hasattr(self, '_write_audit_head'):
                        self._write_audit_head(int(head_row['id']), str(head_row['hash']))
                except Exception as head_err:
                    logger.warning(f"Could not refresh audit checkpoint after DB restore: {head_err}")
            try:
                self.rebuild_fts_index()
            except Exception as e:
                logger.warning(f"Failed to rebuild FTS index after DB restore: {e}")
    
    def _initialize_database(self):
        """Create database tables if they don't exist"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        # Tape inventory table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS tapes (
                barcode TEXT PRIMARY KEY,
                generation TEXT,
                status TEXT,
                slot INTEGER,
                capacity_bytes INTEGER,
                used_bytes INTEGER,
                write_count INTEGER DEFAULT 0,
                read_count INTEGER DEFAULT 0,
                mount_count INTEGER DEFAULT 0,
                error_count INTEGER DEFAULT 0,
                trust_status TEXT DEFAULT 'unknown',
                alias TEXT,
                reserved_by_job INTEGER,
                last_write TIMESTAMP,
                worm_lock BOOLEAN DEFAULT 0,
                retention_expires_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        self._ensure_tape_columns(cursor)
        
        # Audit log table (Immutable append-only trail)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                username TEXT,
                action TEXT NOT NULL,
                message TEXT,
                detail TEXT,
                level TEXT DEFAULT 'info',
                category TEXT DEFAULT 'system',
                prev_hash TEXT,
                hash TEXT
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_audit_log_timestamp ON audit_log(timestamp DESC)')
        
        # Audit verification history
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS audit_verification_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                valid BOOLEAN,
                total_entries INTEGER,
                verified_count INTEGER,
                verified_until_id INTEGER,
                first_invalid_id INTEGER,
                error_message TEXT
            )
        ''')
        for col_def in (
            'verified_count INTEGER',
            'verified_until_id INTEGER',
            'first_invalid_id INTEGER',
        ):
            try:
                cursor.execute(f'ALTER TABLE audit_verification_history ADD COLUMN {col_def}')
            except sqlite3.Error:
                pass
        
        # Backup jobs table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                job_type TEXT DEFAULT 'backup',
                smb_path TEXT,
                schedule_id INTEGER,
                source_job_id INTEGER,
                username TEXT,
                credential_name TEXT,
                tapes TEXT,
                tapes_needed INTEGER,
                verify BOOLEAN DEFAULT 1,
                duplicate BOOLEAN DEFAULT 0,
                drive INTEGER DEFAULT 0,
                compression TEXT DEFAULT 'none',
                encryption TEXT DEFAULT 'none',
                backup_mode TEXT DEFAULT 'full',
                backup_set_id TEXT,
                backup_type TEXT,
                status TEXT DEFAULT 'pending',
                status_message TEXT,
                progress_state TEXT,
                progress_message TEXT,
                error TEXT,
                total_files INTEGER,
                total_size INTEGER,
                plan_total_files INTEGER,
                plan_total_size INTEGER,
                plan_skipped_files INTEGER,
                plan_skipped_size INTEGER,
                files_written INTEGER DEFAULT 0,
                bytes_written INTEGER DEFAULT 0,
                scheduled_time TIMESTAMP,
                started_at TIMESTAMP,
                completed_at TIMESTAMP,
                updated_at TIMESTAMP,
                archival_policy TEXT DEFAULT 'none',
                source_id TEXT,
                diagnostic_results TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs(created_at DESC)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status)')

        # Job logs table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS job_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL,
                timestamp TEXT NOT NULL,
                level TEXT NOT NULL,
                message TEXT NOT NULL,
                details TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (job_id) REFERENCES jobs(id)
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_job_logs_job_id ON job_logs(job_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_job_logs_timestamp ON job_logs(timestamp DESC)')

        # Sources table
        self._ensure_sources_table()

        # Migrate existing jobs table (add new columns if they don't exist)
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN status_message TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN progress_state TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN progress_message TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN updated_at TIMESTAMP")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN schedule_id INTEGER")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN drive INTEGER DEFAULT 0")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN compression TEXT DEFAULT 'none'")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN backup_mode TEXT DEFAULT 'full'")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN backup_set_id TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN source_id TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN bandwidth_limit_mibps REAL")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN library_id TEXT DEFAULT 'default'")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN include_patterns TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN exclude_patterns TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN archival_policy TEXT DEFAULT 'none'")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN plan_total_files INTEGER")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN plan_total_size INTEGER")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN plan_skipped_files INTEGER")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN plan_skipped_size INTEGER")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE tapes ADD COLUMN alias TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE tapes ADD COLUMN is_cleaning_tape BOOLEAN DEFAULT 0")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE tapes ADD COLUMN cleaning_remaining_uses INTEGER")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE tapes ADD COLUMN worm_lock BOOLEAN DEFAULT 0")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE tapes ADD COLUMN retention_expires_at TIMESTAMP")
        except sqlite3.Error:
            pass
        
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN encryption TEXT DEFAULT 'none'")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN feeder_rate_bps REAL")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN ingest_rate_bps REAL")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN buffer_health REAL")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN pre_job_hook TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE jobs ADD COLUMN post_job_hook TEXT")
        except sqlite3.Error:
            pass
        for col_def in (
            'is_imported BOOLEAN DEFAULT 0',
            'imported_signer_key_id TEXT',
            'imported_run_id TEXT',
            'imported_fingerprint TEXT',
            'metadata TEXT',
            'diagnostic_results TEXT',
            "checksum_algorithm TEXT DEFAULT 'sha256'",
            'ascmhl_enabled BOOLEAN DEFAULT 0',
            'small_file_bundling_enabled BOOLEAN DEFAULT 0',
            'bundle_file_threshold_bytes INTEGER DEFAULT 16777216',
            'bundle_target_size_bytes INTEGER DEFAULT 4294967296',
            'media_indexing_enabled BOOLEAN DEFAULT 0',
            'hardware_key_id TEXT',
            "duplication_mode TEXT DEFAULT 'auto'",
        ):
            try:
                cursor.execute(f"ALTER TABLE jobs ADD COLUMN {col_def}")
            except sqlite3.Error:
                pass
        for sched_col_def in (
            "encryption TEXT DEFAULT 'none'",
            "archival_policy TEXT DEFAULT 'none'",
            "confirm_archive_delete BOOLEAN DEFAULT 0",
            "bandwidth_limit_mibps REAL",
            "library_id TEXT DEFAULT 'default'",
            "checksum_algorithm TEXT DEFAULT 'sha256'",
            "ascmhl_enabled BOOLEAN DEFAULT 0",
            "small_file_bundling_enabled BOOLEAN DEFAULT 0",
            "bundle_file_threshold_bytes INTEGER DEFAULT 16777216",
            "bundle_target_size_bytes INTEGER DEFAULT 4294967296",
            "media_indexing_enabled BOOLEAN DEFAULT 0",
            "hardware_key_id TEXT",
            "duplication_mode TEXT DEFAULT 'auto'",
        ):
            try:
                cursor.execute(f"ALTER TABLE schedules ADD COLUMN {sched_col_def}")
            except sqlite3.Error:
                pass
        
        # Health check results table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS health_check_results (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER,
                total_files INTEGER,
                checked_files INTEGER,
                failed_files INTEGER,
                failures TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (job_id) REFERENCES jobs(id)
            )
        ''')
        
        # Archived files table with full indexing
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS archived_files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER,
                tape_barcode TEXT,
                file_path TEXT NOT NULL,
                file_name TEXT,
                file_extension TEXT,
                file_size INTEGER,
                file_mtime TIMESTAMP,
                checksum TEXT,
                file_path_on_tape TEXT,
                tape_position INTEGER,
                copy_set_id TEXT,
                copy_type TEXT,
                backup_set_id TEXT,
                is_encrypted BOOLEAN DEFAULT 0,
                archived_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (job_id) REFERENCES jobs(id),
                FOREIGN KEY (tape_barcode) REFERENCES tapes(barcode)
            )
        ''')
        
        # Webhooks table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS webhooks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                url TEXT NOT NULL,
                name TEXT,
                event_types TEXT,
                secret TEXT,
                is_active INTEGER DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Add columns if migrating
        try:
            cursor.execute('ALTER TABLE webhooks ADD COLUMN name TEXT')
        except Exception:
            pass
        
        # Migrate existing tables (add new columns if they don't exist)
        try:
            cursor.execute("ALTER TABLE archived_files ADD COLUMN file_path_on_tape TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE archived_files ADD COLUMN tape_position INTEGER")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE archived_files ADD COLUMN copy_set_id TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE archived_files ADD COLUMN copy_type TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE archived_files ADD COLUMN file_mtime TIMESTAMP")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE archived_files ADD COLUMN backup_set_id TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE archived_files ADD COLUMN is_encrypted BOOLEAN DEFAULT 0")
        except sqlite3.Error:
            pass
        
        # Create comprehensive indexes for fast searching
        existing_columns = {r[1] for r in cursor.execute('PRAGMA table_info(archived_files)')}
        for field, col_type in (
            ('compression', "TEXT DEFAULT 'none'"),
            ('catalog_run', 'TEXT'),
            ('source_job_id', 'INTEGER'),
            ('encryption_algorithm', "TEXT DEFAULT 'none'"),
            ('file_mode', 'INTEGER'),
            ('checksum_algorithm', "TEXT DEFAULT 'sha256'"),
            ('checksum_xxhash64', 'TEXT'),
            ('bundle_path', 'TEXT'),
            ('bundle_member_offset', 'INTEGER'),
            ('bundle_member_length', 'INTEGER'),
            ('hardware_key_id', 'TEXT'),
        ):
            if field not in existing_columns:
                cursor.execute(f'ALTER TABLE archived_files ADD COLUMN {field} {col_type}')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_archived_files_run ON archived_files(catalog_run)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_archived_files_bundle ON archived_files(bundle_path)')

        # Offline media metadata & preview cache table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS media_assets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                archived_file_id INTEGER,
                job_id INTEGER,
                tape_barcode TEXT,
                rel_path TEXT NOT NULL,
                media_type TEXT,
                codec TEXT,
                container TEXT,
                width INTEGER,
                height INTEGER,
                fps REAL,
                duration_sec REAL,
                audio_channels INTEGER,
                timecode TEXT,
                thumbnail_relpath TEXT,
                proxy_relpath TEXT,
                status TEXT DEFAULT 'indexed',
                error TEXT,
                indexed_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (archived_file_id) REFERENCES archived_files(id),
                FOREIGN KEY (job_id) REFERENCES jobs(id)
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_media_assets_job ON media_assets(job_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_media_assets_tape ON media_assets(tape_barcode)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_media_assets_codec ON media_assets(codec)')

        # Hardware LTO encryption key registry (key material stored encrypted-at-rest or in external KMS)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS hardware_encryption_keys (
                key_id TEXT PRIMARY KEY,
                label TEXT,
                provider TEXT NOT NULL DEFAULT 'local',
                fingerprint TEXT NOT NULL,
                encrypted_key_material TEXT,
                rotated_from TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_archived_files_path 
            ON archived_files(file_path)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_archived_files_name
            ON archived_files(file_name)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_archived_files_extension
            ON archived_files(file_extension)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_archived_files_tape 
            ON archived_files(tape_barcode)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_archived_files_job
            ON archived_files(job_id)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_archived_files_copy_set
            ON archived_files(copy_set_id)
        ''')
        
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_archived_files_position
            ON archived_files(tape_position)
        ''')
        
        cursor.execute('''
            CREATE VIRTUAL TABLE IF NOT EXISTS archived_files_fts 
            USING fts5(file_path, file_name, content=archived_files, content_rowid=id)
        ''')
        
        # Triggers to keep FTS index updated
        cursor.execute('''
            CREATE TRIGGER IF NOT EXISTS archived_files_ai AFTER INSERT ON archived_files BEGIN
              INSERT INTO archived_files_fts(rowid, file_path, file_name)
              VALUES (new.id, new.file_path, new.file_name);
            END
        ''')
        
        cursor.execute('''
            CREATE TRIGGER IF NOT EXISTS archived_files_ad AFTER DELETE ON archived_files BEGIN
              INSERT INTO archived_files_fts(archived_files_fts, rowid, file_path, file_name)
              VALUES('delete', old.id, old.file_path, old.file_name);
            END
        ''')
        
        cursor.execute('''
            CREATE TRIGGER IF NOT EXISTS archived_files_au AFTER UPDATE ON archived_files BEGIN
              INSERT INTO archived_files_fts(archived_files_fts, rowid, file_path, file_name)
              VALUES('delete', old.id, old.file_path, old.file_name);
              INSERT INTO archived_files_fts(rowid, file_path, file_name)
              VALUES (new.id, new.file_path, new.file_name);
            END
        ''')

        # Backup set tracking
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS backup_sets (
                id TEXT PRIMARY KEY,
                sources TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Recovered catalog runs (maps verified external catalog runs to local jobs safely)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS recovered_catalog_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                signer_key_id TEXT NOT NULL,
                backup_set_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                content_fingerprint TEXT NOT NULL,
                local_job_id INTEGER NOT NULL,
                source_job_id INTEGER,
                legacy_mode BOOLEAN DEFAULT 0,
                imported_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(signer_key_id, backup_set_id, run_id),
                FOREIGN KEY (backup_set_id) REFERENCES backup_sets(id),
                FOREIGN KEY (local_job_id) REFERENCES jobs(id)
            )
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_recovered_runs_lookup
            ON recovered_catalog_runs(signer_key_id, backup_set_id, run_id)
        ''')
        
        # Diagnostics reports table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS diagnostics_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                status TEXT,
                overall_status TEXT,
                report_json_path TEXT,
                report_text_path TEXT,
                summary TEXT
            )
        ''')
        for col_def in (
            'job_id INTEGER',
            'status TEXT',
            'overall_status TEXT',
            'created_at TEXT',
            'timestamp TEXT',
        ):
            try:
                cursor.execute(f'ALTER TABLE diagnostics_reports ADD COLUMN {col_def}')
            except sqlite3.Error:
                pass
        cursor.execute(
            'UPDATE diagnostics_reports '
            'SET created_at = COALESCE(created_at, timestamp, CURRENT_TIMESTAMP) '
            'WHERE created_at IS NULL'
        )
        cursor.execute(
            'UPDATE diagnostics_reports '
            'SET status = COALESCE(status, overall_status), '
            'overall_status = COALESCE(overall_status, status) '
            'WHERE status IS NULL OR overall_status IS NULL'
        )

        cursor.execute('''
            CREATE TABLE IF NOT EXISTS backup_snapshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                backup_set_id TEXT NOT NULL,
                job_id INTEGER NOT NULL,
                manifest_path TEXT NOT NULL,
                total_files INTEGER,
                total_bytes INTEGER,
                tape_map TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (backup_set_id) REFERENCES backup_sets(id),
                FOREIGN KEY (job_id) REFERENCES jobs(id)
            )
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_backup_snapshots_set
            ON backup_snapshots(backup_set_id, created_at)
        ''')
        cursor.execute('''
            CREATE INDEX IF NOT EXISTS idx_backup_snapshots_job
            ON backup_snapshots(job_id)
        ''')
        
        # Schedules table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS schedules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                smb_path TEXT NOT NULL,
                credential_name TEXT,
                cron TEXT NOT NULL,
                tapes TEXT,
                verify BOOLEAN DEFAULT 1,
                compression TEXT DEFAULT 'none',
                encryption TEXT DEFAULT 'none',
                duplicate BOOLEAN DEFAULT 0,
                drive INTEGER DEFAULT 0,
                backup_mode TEXT DEFAULT 'full',
                enabled BOOLEAN DEFAULT 1,
                source_config TEXT,
                last_run TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN source_config TEXT")
        except sqlite3.Error:
            pass

        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN schedule_type TEXT DEFAULT 'backup'")
        except sqlite3.Error:
            pass

        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN job_type TEXT DEFAULT 'backup'")
        except sqlite3.Error:
            pass

        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN encryption TEXT DEFAULT 'none'")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN archival_policy TEXT DEFAULT 'none'")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN confirm_archive_delete BOOLEAN DEFAULT 0")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN bandwidth_limit_mibps REAL")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN library_id TEXT DEFAULT 'default'")
        except sqlite3.Error:
            pass
            
        # Verification Reports table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS verification_reports (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER,
                tape_barcode TEXT,
                files_checked INTEGER DEFAULT 0,
                files_verified INTEGER DEFAULT 0,
                files_unverified INTEGER DEFAULT 0,
                files_missing INTEGER DEFAULT 0,
                files_failed INTEGER DEFAULT 0,
                bytes_checked INTEGER DEFAULT 0,
                duration_seconds INTEGER DEFAULT 0,
                failure_details TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (job_id) REFERENCES jobs(id)
            )
        ''')
        for col_def in (
            "files_verified INTEGER DEFAULT 0",
            "files_unverified INTEGER DEFAULT 0",
            "files_missing INTEGER DEFAULT 0",
        ):
            try:
                cursor.execute(f"ALTER TABLE verification_reports ADD COLUMN {col_def}")
            except sqlite3.Error:
                pass
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_verification_reports_job ON verification_reports(job_id)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_verification_reports_tape ON verification_reports(tape_barcode)')
        
        # User Preferences table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS user_preferences (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id TEXT NOT NULL,
                preference_key TEXT NOT NULL,
                preference_value TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                UNIQUE(user_id, preference_key)
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_user_preferences_user ON user_preferences(user_id)')
        
        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN drive INTEGER DEFAULT 0")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN backup_mode TEXT DEFAULT 'full'")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE schedules ADD COLUMN source_id TEXT")
        except sqlite3.Error:
            pass
        
        # Restore jobs table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS restore_jobs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                files TEXT NOT NULL,
                file_ids TEXT,
                destination TEXT NOT NULL,
                status TEXT DEFAULT 'pending',
                error TEXT,
                metadata TEXT,
                files_restored INTEGER DEFAULT 0,
                started_at TIMESTAMP,
                completed_at TIMESTAMP,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # Migrate existing restore_jobs table (add new columns if they don't exist)
        try:
            cursor.execute("ALTER TABLE restore_jobs ADD COLUMN file_ids TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE restore_jobs ADD COLUMN metadata TEXT")
        except sqlite3.Error:
            pass
        try:
            cursor.execute("ALTER TABLE restore_jobs ADD COLUMN library_id TEXT DEFAULT 'default'")
        except sqlite3.Error:
            pass
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_restore_jobs_status ON restore_jobs(status)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_restore_jobs_created_at ON restore_jobs(created_at DESC)')
        
        # Settings table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        # External catalog backups table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS external_catalog_backups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                tape_barcode TEXT NOT NULL,
                created_at TIMESTAMP,
                backup_sets_count INTEGER,
                files_count INTEGER,
                bytes_total INTEGER
            )
        ''')
        
        # General logs table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                level TEXT NOT NULL,
                message TEXT NOT NULL,
                category TEXT,
                details TEXT,
                request_id TEXT,
                hash TEXT,
                previous_hash TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_logs_timestamp ON logs(timestamp DESC)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_logs_level ON logs(level)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_logs_category ON logs(category)')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS maintenance_windows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                start_time TEXT NOT NULL,
                end_time TEXT NOT NULL,
                recurring BOOLEAN DEFAULT 0,
                days TEXT,
                enabled BOOLEAN DEFAULT 1,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Tape Alerts table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS tape_alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                barcode TEXT NOT NULL,
                drive_id TEXT,
                alert_code INTEGER NOT NULL,
                alert_name TEXT,
                severity TEXT,
                message TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (barcode) REFERENCES tapes(barcode)
            )
        ''')
        # Migration: Add drive_id if it doesn't exist
        try:
            cursor.execute("ALTER TABLE tape_alerts ADD COLUMN drive_id TEXT")
        except sqlite3.Error:
            pass
        
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_tape_alerts_barcode ON tape_alerts(barcode)')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_tape_alerts_drive ON tape_alerts(drive_id)')
        
        self._migrate_logs_schema(conn)
        
        self._ensure_search_indexes(cursor)
        
        conn.commit()

        self._ensure_audit_table()
        self._migrate_credential_sources()
        self._migrate_job_source_ids()

    def delete_diagnostics_report(self, report_id: int):
        """Delete a diagnostics report record."""
        conn = self._get_conn()
        conn.execute('DELETE FROM diagnostics_reports WHERE id = ?', (report_id,))
        conn.commit()

    def save_audit_verification_result(self, result: Dict):
        """Save the result of an audit integrity check."""
        conn = self._get_conn()
        conn.execute('''
            INSERT INTO audit_verification_history 
            (valid, total_entries, verified_count, first_invalid_id, error_message)
            VALUES (?, ?, ?, ?, ?)
        ''', (
            1 if result.get('valid') else 0,
            result.get('total_entries', 0),
            result.get('verified', 0),
            result.get('first_invalid_id'),
            result.get('error')
        ))
        conn.commit()

    def get_audit_verification_history(self, limit: int = 50) -> List[Dict]:
        """Get historical audit verification results."""
        conn = self._get_conn()
        cursor = conn.execute('''
            SELECT * FROM audit_verification_history
            ORDER BY timestamp DESC
            LIMIT ?
        ''', (limit,))
        return [dict(row) for row in cursor.fetchall()]

    def add_tape_alert(self, barcode: str, alert: Dict, drive_id: str = None):
        """Persist a TapeAlert for a specific tape and drive."""
        conn = self._get_conn()
        try:
            conn.execute('''
                INSERT INTO tape_alerts (barcode, drive_id, alert_code, alert_name, severity, message)
                VALUES (?, ?, ?, ?, ?, ?)
            ''', (
                barcode,
                drive_id,
                alert.get('code'),
                alert.get('name'),
                alert.get('severity'),
                alert.get('desc') or alert.get('message')
            ))
            conn.commit()
            return True
        except sqlite3.Error as e:
            logger.error(f"Failed to add tape alert: {e}")
            return False

    def get_drive_alert_history(self, drive_id: str, days: int = 30) -> List[Dict]:
        """Retrieve recent alerts for a specific drive to calculate health."""
        conn = self._get_conn()
        cursor = conn.execute('''
            SELECT * FROM tape_alerts 
            WHERE drive_id = ? 
            AND created_at >= datetime('now', ?)
            ORDER BY created_at DESC
        ''', (drive_id, f'-{days} days'))
        return [dict(row) for row in cursor.fetchall()]

    def get_tape_alert_history(self, barcode: str, days: int = 30) -> List[Dict]:
        """Retrieve recent alerts for a specific tape."""
        conn = self._get_conn()
        cursor = conn.execute('''
            SELECT * FROM tape_alerts 
            WHERE barcode = ? 
            AND created_at >= datetime('now', ?)
            ORDER BY created_at DESC
        ''', (barcode, f'-{days} days'))
        return [dict(row) for row in cursor.fetchall()]

    def get_last_tape_alerts(self, barcode: str, limit: int = 10) -> List[Dict]:
        """Retrieve recent alerts for a tape."""
        conn = self._get_conn()
        cursor = conn.execute('''
            SELECT * FROM tape_alerts 
            WHERE barcode = ? 
            ORDER BY created_at DESC 
            LIMIT ?
        ''', (barcode, limit))
        return [dict(row) for row in cursor.fetchall()]

    def add_log(self, entry: Dict = None, level: str = None, category: str = None,
                message: str = None, details: object = None, timestamp: str = None):
        """Add a log entry to the database, preserving request_id and hash-chain fields."""
        conn = self._get_conn()
        try:
            if isinstance(entry, str):
                message = entry
                entry = None
            if entry is None:
                entry = {
                    'timestamp': timestamp or now_utc_iso(),
                    'level': level or 'info',
                    'message': message or '',
                    'category': category or 'system',
                    'details': details,
                }

            details_val = entry.get('details')
            if isinstance(details_val, (dict, list)):
                details_val = json.dumps(details_val)
            elif details_val and not isinstance(details_val, str):
                details_val = str(details_val)

            cursor = conn.execute('''
                INSERT INTO logs (timestamp, level, message, category, details, request_id, hash, previous_hash)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                entry.get('timestamp', now_utc_iso()),
                entry.get('level', 'info'),
                entry.get('message', ''),
                entry.get('category', 'system'),
                details_val,
                entry.get('request_id'),
                entry.get('hash'),
                entry.get('previous_hash'),
            ))
            conn.commit()
            return cursor.lastrowid
        except sqlite3.Error as e:
            logger.error(f"Failed to add log: {e}")
            return False

    def get_logs(self, level: str = None, category: str = None, limit: int = 100, offset: int = 0) -> List[Dict]:
        """Retrieve logs from the database with level/category filtering."""
        conn = self._get_conn()
        sql = 'SELECT * FROM logs WHERE 1=1'
        params: List[object] = []

        if level and level != 'all':
            if level == 'errors':
                sql += ' AND level = ?'
                params.append('error')
            elif level == 'warnings':
                sql += ' AND level = ?'
                params.append('warning')
            else:
                sql += ' AND level = ?'
                params.append(level)

        if category:
            sql += ' AND category = ?'
            params.append(category)

        sql = f'SELECT * FROM ({sql} ORDER BY timestamp DESC LIMIT ? OFFSET ?) ORDER BY timestamp ASC'
        params.extend([limit, offset])

        cursor = conn.execute(sql, tuple(params))
        return [dict(row) for row in cursor.fetchall()]

    def log_entry(self, level: str, category: str, message: str, details: object = None):
        """Convenience helper to add a log entry directly."""
        return self.add_log(level=level, category=category, message=message, details=details)

    def _migrate_logs_schema(self, conn):
        """Ensure logs table has new columns."""
        cursor = conn.cursor()
        cursor.execute("PRAGMA table_info(logs)")
        existing = {row['name'] for row in cursor.fetchall()}
        
        new_columns = {
            'category': 'TEXT',
            'details': 'TEXT',
            'request_id': 'TEXT',
            'hash': 'TEXT',
            'previous_hash': 'TEXT'
        }
        
        for col, dtype in new_columns.items():
            if col not in existing:
                try:
                    cursor.execute(f"ALTER TABLE logs ADD COLUMN {col} {dtype}")
                except sqlite3.OperationalError:
                    pass

    def _ensure_tape_columns(self, cursor):
        """Ensure newer tape metadata columns exist."""
        cursor.execute("PRAGMA table_info(tapes)")
        existing = {row[1] for row in cursor.fetchall()}
        columns = {
            "ltfs_formatted": "INTEGER DEFAULT 0",
            "ltfs_verified_at": "TEXT",
            "volume_name": "TEXT",
            "ltfs_present": "INTEGER",
            "initialized": "INTEGER DEFAULT 0",
            "read_count": "INTEGER DEFAULT 0",
            "mount_count": "INTEGER DEFAULT 0",
            "error_count": "INTEGER DEFAULT 0",
            "trust_status": "TEXT DEFAULT 'unknown'",
            "library_id": "TEXT",
            "worm_lock": "BOOLEAN DEFAULT 0",
            "retention_expires_at": "TIMESTAMP",
            "drive_index": "INTEGER",
            "location_type": "TEXT",
            "last_accessed": "TIMESTAMP",
            "media_pool": "TEXT DEFAULT 'default'",
            "location": "TEXT DEFAULT 'library'",
            "vault_container": "TEXT",
            "load_count": "INTEGER DEFAULT 0",
            "lifetime_bytes_written": "INTEGER DEFAULT 0",
            "last_verified_at": "TEXT",
        }
        for column, definition in columns.items():
            if column not in existing:
                cursor.execute(f"ALTER TABLE tapes ADD COLUMN {column} {definition}")

    def _ensure_sources_table(self):
        """Ensure sources table exists."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS sources (
                id TEXT PRIMARY KEY,
                source_type TEXT NOT NULL,
                source_path TEXT,
                display_name TEXT,
                username TEXT,
                password_encrypted TEXT,
                domain TEXT,
                rsync_user TEXT,
                rsync_host TEXT,
                rsync_port INTEGER,
                rsync_key_ref TEXT,
                nfs_server TEXT,
                nfs_export TEXT,
                s3_bucket TEXT,
                s3_region TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('PRAGMA table_info(sources)')
        existing_columns = {row['name'] for row in cursor.fetchall()}
        optional_columns = {
            'display_name': 'TEXT',
            'username': 'TEXT',
            'password_encrypted': 'TEXT',
            'domain': 'TEXT',
            'rsync_user': 'TEXT',
            'rsync_host': 'TEXT',
            'rsync_port': 'INTEGER',
            'rsync_key_ref': 'TEXT',
            'nfs_server': 'TEXT',
            'nfs_export': 'TEXT',
            's3_bucket': 'TEXT',
            's3_region': 'TEXT',
            'config_encrypted': 'TEXT',
            'include_patterns': 'TEXT',
            'exclude_patterns': 'TEXT',
        }
        for column, definition in optional_columns.items():
            if column not in existing_columns:
                cursor.execute(f'ALTER TABLE sources ADD COLUMN {column} {definition}')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS ssh_known_hosts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                host TEXT NOT NULL,
                port INTEGER NOT NULL DEFAULT 22,
                key_type TEXT NOT NULL,
                fingerprint TEXT NOT NULL,
                public_key TEXT NOT NULL,
                verified INTEGER NOT NULL DEFAULT 0,
                verified_by TEXT,
                verified_at TEXT,
                created_at TEXT NOT NULL,
                UNIQUE(host, port, key_type)
            )
        ''')
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS tape_telemetry_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                barcode TEXT NOT NULL,
                drive_index INTEGER,
                load_count INTEGER,
                bytes_written INTEGER,
                soft_errors INTEGER DEFAULT 0,
                hard_errors INTEGER DEFAULT 0,
                tape_alert_count INTEGER DEFAULT 0,
                source TEXT,
                recorded_at TEXT NOT NULL
            )
        ''')
        cursor.execute('CREATE INDEX IF NOT EXISTS idx_tape_telemetry_barcode ON tape_telemetry_samples(barcode, recorded_at DESC)')
        conn.commit()

    def _table_exists(self, table_name: str) -> bool:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name = ?",
            (table_name,),
        )
        return cursor.fetchone() is not None

    def _migrate_credential_sources(self):
        """Migrate legacy credentials into sources (idempotent)."""
        if self.get_setting('sources_migrated_v1'):
            return
        if not self._table_exists('credentials'):
            self.set_setting('sources_migrated_v1', True)
            return
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) as count FROM sources')
        count_row = cursor.fetchone()
        if count_row and count_row['count']:
            self.set_setting('sources_migrated_v1', True)
            return
        cursor.execute('SELECT * FROM credentials')
        rows = cursor.fetchall()
        for row in rows:
            cred = dict(row)
            source_id = cred.get('name')
            if not source_id:
                continue
            cursor.execute('''
                INSERT OR IGNORE INTO sources (
                    id,
                    source_type,
                    source_path,
                    display_name,
                    username,
                    password_encrypted,
                    domain,
                    created_at,
                    updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (
                source_id,
                cred.get('type') or 'smb',
                cred.get('smb_path') or '',
                cred.get('display_name') or '',
                cred.get('username') or '',
                cred.get('password_encrypted') or '',
                cred.get('domain') or '',
                cred.get('created_at') or now_utc_iso(),
                cred.get('updated_at') or now_utc_iso(),
            ))
        conn.commit()
        self.set_setting('sources_migrated_v1', True)

    def _migrate_job_source_ids(self):
        """Populate source_id from legacy credential_name."""
        conn = self._get_conn()
        cursor = conn.cursor()
        try:
            cursor.execute(
                "UPDATE jobs SET source_id = credential_name "
                "WHERE source_id IS NULL AND credential_name IS NOT NULL AND credential_name != ''"
            )
        except sqlite3.Error:
            pass
        try:
            cursor.execute(
                "UPDATE schedules SET source_id = credential_name "
                "WHERE source_id IS NULL AND credential_name IS NOT NULL AND credential_name != ''"
            )
        except sqlite3.Error:
            pass
        conn.commit()
    
    # Tape operations
    def update_tape_inventory(self, tapes: List[Dict]):
        """Update tape inventory from library scan"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        # Capacity by LTO generation (native, uncompressed)
        generation_capacities = {
            'LTO-5': 1500000000000,    # 1.5 TB
            'LTO-6': 2500000000000,    # 2.5 TB
            'LTO-7': 6000000000000,    # 6.0 TB
            'LTO-8': 12000000000000,   # 12.0 TB
            'LTO-9': 18000000000000,   # 18.0 TB
            'LTO-10': 36000000000000,  # 36.0 TB
        }
        
        for tape in tapes:
            if not tape.get('barcode'):
                continue
            from backend.utils.validation import infer_lto_generation
            inferred_gen, inferred_cap = infer_lto_generation(tape['barcode'])
            generation = tape.get('generation') or 'Unknown'
            if generation == 'Unknown' and inferred_gen != 'Unknown':
                generation = inferred_gen
            capacity = generation_capacities.get(generation, inferred_cap)
            ltfs_formatted = 1 if tape.get("ltfs_formatted") else 0
            ltfs_verified_at = tape.get("ltfs_verified_at")
            volume_name = tape.get("volume_name")

            from backend.utils.validation import is_cleaning_media
            is_cleaning = int(is_cleaning_media(tape))
            # Default to 50 uses for new cleaning tapes if not specified
            initial_cleaning_uses = 50 if is_cleaning else None

            cursor.execute('''
                INSERT INTO tapes
                (barcode, generation, status, slot, capacity_bytes, used_bytes, write_count, alias, reserved_by_job, last_write,
                 ltfs_formatted, ltfs_verified_at, volume_name, ltfs_present, initialized, is_cleaning_tape, cleaning_remaining_uses, library_id,
                 drive_index, location_type, trust_status)
                VALUES (?, ?, ?, ?, ?, 0, 0, ?, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(barcode) DO UPDATE SET
                    generation = CASE
                        WHEN excluded.generation IS NOT NULL AND excluded.generation != 'Unknown'
                        THEN excluded.generation
                        ELSE COALESCE(tapes.generation, excluded.generation)
                    END,
                    status = excluded.status,
                    slot = excluded.slot,
                    capacity_bytes = CASE
                        WHEN (tapes.generation IS NULL OR tapes.generation = 'Unknown')
                             AND excluded.generation IS NOT NULL AND excluded.generation != 'Unknown'
                        THEN excluded.capacity_bytes
                        ELSE COALESCE(NULLIF(tapes.capacity_bytes, 0), excluded.capacity_bytes)
                    END,
                    alias = COALESCE(excluded.alias, tapes.alias),
                    ltfs_formatted = COALESCE(tapes.ltfs_formatted, excluded.ltfs_formatted),
                    ltfs_verified_at = COALESCE(tapes.ltfs_verified_at, excluded.ltfs_verified_at),
                    volume_name = COALESCE(tapes.volume_name, excluded.volume_name),
                    ltfs_present = COALESCE(tapes.ltfs_present, excluded.ltfs_present),
                    initialized = COALESCE(tapes.initialized, excluded.initialized),
                    is_cleaning_tape = MAX(COALESCE(tapes.is_cleaning_tape, 0), excluded.is_cleaning_tape),
                    cleaning_remaining_uses = COALESCE(tapes.cleaning_remaining_uses, excluded.cleaning_remaining_uses),
                    library_id = excluded.library_id,
                    drive_index = excluded.drive_index,
                    location_type = excluded.location_type,
                    trust_status = COALESCE(tapes.trust_status, excluded.trust_status)
            ''', (
                tape['barcode'],
                generation,
                tape.get('status', 'available'),
                tape.get('slot'),
                capacity,
                tape.get('alias'),
                ltfs_formatted,
                ltfs_verified_at,
                tape.get('volume_name', ''),
                tape.get('ltfs_present', 0),
                tape.get('initialized', 0),
                is_cleaning,
                tape.get('cleaning_remaining_uses', initial_cleaning_uses),
                tape.get('library_id'),
                tape.get('drive_index'),
                tape.get('location_type'),
                tape.get('trust_status', 'unknown')
            ))
        
        conn.commit()

    def get_cleaning_tape_max_uses(self) -> int:
        """Return configured default lifespan (passes) for cleaning cartridges."""
        raw = self.get_setting('cleaning_tape_max_uses', 50)
        try:
            val = int(raw)
            return max(1, val)
        except (TypeError, ValueError):
            return 50

    def decrement_cleaning_uses(self, barcode: str, default_max: Optional[int] = None) -> Optional[int]:
        """Decrement remaining uses for a cleaning tape and return the new count."""
        max_uses = self.get_cleaning_tape_max_uses() if default_max is None else max(1, int(default_max))
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE tapes
            SET cleaning_remaining_uses = MAX(0, COALESCE(cleaning_remaining_uses, ?) - 1)
            WHERE barcode = ? AND is_cleaning_tape = 1
        ''', (max_uses, barcode))
        conn.commit()
        cursor.execute('SELECT cleaning_remaining_uses FROM tapes WHERE barcode = ?', (barcode,))
        row = cursor.fetchone()
        return row['cleaning_remaining_uses'] if row else None
    
    def get_tape_inventory(self) -> List[Dict]:
        """Get all tapes in inventory"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('SELECT * FROM tapes ORDER BY barcode')
        rows = cursor.fetchall()
        
        return [dict(row) for row in rows]
    
    def increment_tape_writes(self, barcode: str):
        """Increment write count for a tape"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            UPDATE tapes 
            SET write_count = write_count + 1,
                last_write = CURRENT_TIMESTAMP
            WHERE barcode = ?
        ''', (barcode,))
        
        conn.commit()
    
    # Job operations
    def create_job(self, name: str, source_id: str = None,
                   tapes: List[str] = None, verify: bool = True, duplicate: bool = False,
                   scheduled_time: str = None, schedule_id: int = None, drive: int = 0,
                   job_type: str = 'backup', source_job_id: int = None,
                    compression: str = 'none', encryption: str = 'none',
                    backup_mode: str = 'full',
                    backup_set_id: Optional[str] = None,
                   archival_policy: str = 'none',
                   pre_job_hook: Optional[str] = None,
                   post_job_hook: Optional[str] = None,
                   source_path: str = None,
                   bandwidth_limit_mibps: Optional[float] = None,
                   library_id: str = 'default',
                   include_patterns: Optional[List[str]] = None,
                   exclude_patterns: Optional[List[str]] = None) -> int:
        """
        Create a new backup job.
        
        Sources are referenced by source_id OR provided directly via source_path.
        """
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            INSERT INTO jobs
            (name, job_type, smb_path, tapes, verify, duplicate, scheduled_time, credential_name, schedule_id,
             drive, source_job_id, compression, encryption, backup_mode, backup_set_id, archival_policy, source_id,
             pre_job_hook, post_job_hook, bandwidth_limit_mibps, library_id, include_patterns, exclude_patterns)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            name,
            job_type,
            source_path,
            json.dumps(tapes or []),
            verify,
            duplicate,
            scheduled_time,
            None,
            schedule_id,
            drive,
            source_job_id,
            compression,
            encryption,
            backup_mode,
            backup_set_id,
            archival_policy,
            source_id,
            pre_job_hook,
            post_job_hook,
            bandwidth_limit_mibps,
            library_id or 'default',
            json.dumps(include_patterns) if include_patterns is not None else None,
            json.dumps(exclude_patterns) if exclude_patterns is not None else None,
        ))
        job_id = cursor.lastrowid
        conn.commit()
        return job_id
    
    def get_job(self, job_id: int) -> Optional[Dict]:
        """Get job by ID"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('SELECT * FROM jobs WHERE id = ?', (job_id,))
        row = cursor.fetchone()
        
        if row:
            job = dict(row)
            job['tapes'] = _safe_json_loads(job['tapes'])
            return job
        return None
    
    def _jobs_list_columns(self, cursor) -> str:
        """Return comma-separated jobs columns excluding bulky diagnostic_results JSON."""
        cached = getattr(self, '_cached_jobs_list_cols', None)
        if cached:
            return cached
        cursor.execute("PRAGMA table_info(jobs)")
        cols = [row[1] for row in cursor.fetchall() if row[1] and row[1] != 'diagnostic_results']
        col_sql = ', '.join(cols) if cols else '*'
        self._cached_jobs_list_cols = col_sql
        return col_sql

    def get_all_jobs(self, limit: int = 100, offset: int = 0, status_group: Optional[str] = None) -> List[Dict]:
        """Get jobs with optional offset pagination and status group filter ('active', 'history', 'all')."""
        conn = self._get_conn()
        cursor = conn.cursor()

        where_clause = ''
        if status_group == 'active':
            placeholders = ', '.join('?' for _ in self.ACTIVE_JOB_STATUSES)
            where_clause = f'WHERE LOWER(status) IN ({placeholders})'
            params: Tuple = (*self.ACTIVE_JOB_STATUSES, limit, max(0, int(offset)))
        elif status_group == 'history':
            placeholders = ', '.join('?' for _ in self.ACTIVE_JOB_STATUSES)
            where_clause = f'WHERE LOWER(status) NOT IN ({placeholders})'
            params = (*self.ACTIVE_JOB_STATUSES, limit, max(0, int(offset)))
        else:
            params = (limit, max(0, int(offset)))

        cols_sql = self._jobs_list_columns(cursor)
        cursor.execute(f'''
            SELECT {cols_sql} FROM jobs
            {where_clause}
            ORDER BY created_at DESC, id DESC
            LIMIT ? OFFSET ?
        ''', params)
        rows = cursor.fetchall()

        jobs = []
        for row in rows:
            job = dict(row)
            job['tapes'] = _safe_json_loads(job['tapes'])
            jobs.append(job)

        return jobs

    def get_job_counts(self) -> Dict[str, int]:
        """Return total job counts split into active, history, and all."""
        conn = self._get_conn()
        cursor = conn.cursor()
        placeholders = ', '.join('?' for _ in self.ACTIVE_JOB_STATUSES)
        cursor.execute(
            f'''
            SELECT
                COUNT(*) AS total_all,
                COALESCE(SUM(CASE WHEN LOWER(status) IN ({placeholders}) THEN 1 ELSE 0 END), 0) AS total_active
            FROM jobs
            ''',
            self.ACTIVE_JOB_STATUSES,
        )
        row = cursor.fetchone()
        total_all = int(row['total_all']) if row else 0
        total_active = int(row['total_active']) if row else 0
        return {
            'active': total_active,
            'history': max(0, total_all - total_active),
            'all': total_all,
        }
    
    def get_jobs_by_name(self, name: str, limit: int = 10) -> List[Dict]:
        """Get jobs by name (e.g., to check for first-run)"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT * FROM jobs 
            WHERE name = ?
            ORDER BY created_at DESC 
            LIMIT ?
        ''', (name, limit))
        rows = cursor.fetchall()
        
        jobs = []
        for row in rows:
            job = dict(row)
            try:
                job['tapes'] = json.loads(job['tapes']) if job['tapes'] else []
            except (TypeError, ValueError, json.JSONDecodeError):
                job['tapes'] = []
            jobs.append(job)
        
        return jobs

    def get_active_jobs(self) -> List[Dict]:
        """Get all active/non-terminal jobs using ACTIVE_JOB_STATUSES."""
        conn = self._get_conn()
        cursor = conn.cursor()
        placeholders = ','.join('?' for _ in self.ACTIVE_JOB_STATUSES)
        cursor.execute(f'''
            SELECT * FROM jobs
            WHERE status IN ({placeholders})
            ORDER BY started_at DESC
        ''', self.ACTIVE_JOB_STATUSES)
        rows = cursor.fetchall()
        
        jobs = []
        for row in rows:
            job = dict(row)
            try:
                job['tapes'] = json.loads(job['tapes']) if job['tapes'] else []
            except (TypeError, ValueError, json.JSONDecodeError):
                job['tapes'] = []
            jobs.append(job)
        
        return jobs
    
    _ALLOWED_JOB_UPDATE_FIELDS = frozenset({
        'name', 'job_type', 'smb_path', 'schedule_id', 'source_job_id',
        'username', 'credential_name', 'tapes', 'tapes_needed', 'verify',
        'duplicate', 'drive', 'compression', 'encryption', 'backup_mode',
        'backup_set_id', 'backup_type', 'status', 'status_message',
        'progress_state', 'progress_message', 'error', 'total_files',
        'total_size', 'plan_total_files', 'plan_total_size',
        'plan_skipped_files', 'plan_skipped_size', 'files_written',
        'bytes_written', 'scheduled_time', 'started_at', 'completed_at',
        'updated_at', 'archival_policy', 'source_id', 'pre_job_hook',
        'post_job_hook', 'diagnostic_results',
    })

    def update_job_info(self, job_id: int, info: Dict):
        """Update job information"""
        if not info:
            return
        safe_items = [
            (k, json.dumps(v) if isinstance(v, (dict, list)) else v)
            for k, v in info.items()
            if k in self._ALLOWED_JOB_UPDATE_FIELDS
        ]
        if not safe_items:
            return

        conn = self._get_conn()
        cursor = conn.cursor()

        fields = ', '.join(f"{k} = ?" for k, _ in safe_items)
        values = [v for _, v in safe_items] + [job_id]

        cursor.execute(f'UPDATE jobs SET {fields} WHERE id = ?', values)
        conn.commit()
    
    def update_job_error(self, job_id: int, error: str):
        """Update job error message"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('UPDATE jobs SET error = ? WHERE id = ?', (error, job_id))
        conn.commit()
    
    # Archived files operations
    def add_archived_file(
        self,
        job_id: int,
        tape_barcode: str,
        file_path: str,
        file_size: int,
        checksum: str = None,
        file_path_on_tape: str = None,
        tape_position: int = None,
        copy_set_id: str = None,
        copy_type: str = None,
        archived_at: str = None,
        backup_set_id: str = None,
        file_mtime=None,
        is_encrypted: bool = False,
        file_mode: Optional[int] = None,
        compression: str = 'none',
        encryption_algorithm: str = 'none',
        checksum_algorithm: str = 'sha256',
        checksum_xxhash64: Optional[str] = None,
        bundle_path: Optional[str] = None,
        bundle_member_offset: Optional[int] = None,
        bundle_member_length: Optional[int] = None,
        hardware_key_id: Optional[str] = None,
    ):
        """Add an archived file record with full indexing"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        # Extract file name and extension
        file_name = os.path.basename(file_path)
        file_extension = os.path.splitext(file_name)[1].lower() if '.' in file_name else ''
        mode_val = int(file_mode) if file_mode is not None and not isinstance(file_mode, bool) else None
        comp_val = (compression or 'none').lower()
        enc_algo_val = encryption_algorithm or 'none'
        
        base_fields = [
            job_id,
            tape_barcode,
            file_path,
            file_name,
            file_extension,
            file_size,
            checksum,
            file_path_on_tape,
            tape_position,
            copy_set_id,
            copy_type,
            backup_set_id,
            file_mtime,
            1 if is_encrypted else 0,
            mode_val,
            comp_val,
            enc_algo_val,
            (checksum_algorithm or 'sha256').lower(),
            checksum_xxhash64,
            bundle_path,
            bundle_member_offset,
            bundle_member_length,
            hardware_key_id,
        ]

        if archived_at:
            cursor.execute('''
                INSERT INTO archived_files 
                (job_id, tape_barcode, file_path, file_name, file_extension, file_size, checksum,
                 file_path_on_tape, tape_position, copy_set_id, copy_type, backup_set_id, file_mtime, is_encrypted, file_mode, compression, encryption_algorithm,
                 checksum_algorithm, checksum_xxhash64, bundle_path, bundle_member_offset, bundle_member_length, hardware_key_id, archived_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', (*base_fields, archived_at))
        else:
            cursor.execute('''
                INSERT INTO archived_files 
                (job_id, tape_barcode, file_path, file_name, file_extension, file_size, checksum,
                 file_path_on_tape, tape_position, copy_set_id, copy_type, backup_set_id, file_mtime, is_encrypted, file_mode, compression, encryption_algorithm,
                 checksum_algorithm, checksum_xxhash64, bundle_path, bundle_member_offset, bundle_member_length, hardware_key_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', base_fields)

        conn.commit()

    def batch_add_archived_files(self, records: List[Dict]):
        """
        Add multiple archived file records in a single transaction.
        Significantly faster than adding one by one.
        
        Args:
            records: List of dictionaries. Each dict must contain keys matching add_archived_file args:
                     job_id, tape_barcode, file_path, file_size, etc.
        """
        if not records:
            return

        conn = self._get_conn()
        cursor = conn.cursor()
        
        processed_records = []
        
        for r in records:
            file_path = r['file_path']
            file_name = os.path.basename(file_path)
            file_extension = os.path.splitext(file_name)[1].lower() if '.' in file_name else ''
            comp_val = (r.get('compression') or 'none').lower()
            enc_algo_val = r.get('encryption_algorithm') or 'none'
            is_enc = 1 if r.get('is_encrypted') or (enc_algo_val != 'none') else 0
            
            processed_records.append((
                r['job_id'],
                r['tape_barcode'],
                file_path,
                file_name,
                file_extension,
                r['file_size'],
                r.get('checksum'),
                r.get('file_path_on_tape'),
                r.get('tape_position'),
                r.get('copy_set_id'),
                r.get('copy_type'),
                r.get('backup_set_id'),
                r.get('file_mtime'),
                (r.get('checksum_algorithm') or 'sha256').lower(),
                r.get('checksum_xxhash64'),
                comp_val,
                enc_algo_val,
                is_enc,
                r.get('archived_at') or now_utc_iso()
            ))

        try:
            cursor.executemany('''
                INSERT INTO archived_files 
                (job_id, tape_barcode, file_path, file_name, file_extension, file_size, checksum,
                 file_path_on_tape, tape_position, copy_set_id, copy_type, backup_set_id, file_mtime,
                 checksum_algorithm, checksum_xxhash64, compression, encryption_algorithm, is_encrypted,
                 archived_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', processed_records)
            conn.commit()
        except Exception as e:
            logger.error(f"Batch insert failed: {e}")
            raise

    def delete_archived_files_for_tape(self, tape_barcode: str):
        """Delete catalog entries for a tape."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('DELETE FROM archived_files WHERE tape_barcode = ?', (tape_barcode,))
        conn.commit()

    def rebuild_archived_files_fts(self):
        """Rebuild the archived_files FTS index."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute("INSERT INTO archived_files_fts(archived_files_fts) VALUES('rebuild')")
        conn.commit()

    rebuild_fts_index = rebuild_archived_files_fts
    
    def _build_archived_files_filter(
        self,
        query: Optional[str],
        job_id: int = None,
        tape_barcode: str = None,
        extension: str = None,
    ) -> Optional[Tuple[str, List, bool]]:
        """Build shared FROM/WHERE clause and bound params for archived_files queries."""
        params: List = []
        use_fts = bool(query)

        if use_fts:
            safe_query = re.sub(r'[^\w\s\-\.]', '', query or '')
            if not safe_query.strip():
                return None
            from_where = '''
                FROM archived_files af
                JOIN archived_files_fts fts ON af.id = fts.rowid
                WHERE archived_files_fts MATCH ?
            '''
            params.append(f'"{safe_query}"*')
        else:
            from_where = 'FROM archived_files af WHERE 1=1'

        if job_id is not None:
            from_where += ' AND af.job_id = ?'
            params.append(job_id)

        if tape_barcode:
            from_where += ' AND af.tape_barcode = ?'
            params.append(tape_barcode)

        if extension:
            from_where += ' AND af.file_extension = ?'
            params.append(extension.lower())

        return from_where, params, use_fts

    def count_archived_files(
        self,
        query: Optional[str] = None,
        job_id: int = None,
        tape_barcode: str = None,
        extension: str = None,
    ) -> int:
        """Count archived files matching the given search and filter criteria."""
        built = self._build_archived_files_filter(
            query=query,
            job_id=job_id,
            tape_barcode=tape_barcode,
            extension=extension,
        )
        if built is None:
            return 0
        from_where, params, _ = built
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(f'SELECT COUNT(*) {from_where}', params)
        row = cursor.fetchone()
        return int(row[0]) if row else 0

    def search_archived_files(
        self,
        query: Optional[str],
        job_id: int = None,
        tape_barcode: str = None,
        extension: str = None,
        limit: Optional[int] = None,
        offset: int = 0,
    ) -> List[Dict]:
        """
        Advanced search for archived files with multiple filters and optional pagination.
        Uses FTS (Full Text Search) for fast searching.
        """
        built = self._build_archived_files_filter(
            query=query,
            job_id=job_id,
            tape_barcode=tape_barcode,
            extension=extension,
        )
        if built is None:
            return []

        from_where, params, use_fts = built
        conn = self._get_conn()
        cursor = conn.cursor()

        order_by = 'ORDER BY rank' if use_fts else 'ORDER BY af.archived_at DESC, af.id DESC'
        sql = f'SELECT af.* {from_where} {order_by}'
        exec_params = list(params)

        if limit is not None:
            sql += ' LIMIT ? OFFSET ?'
            exec_params.extend([max(1, int(limit)), max(0, int(offset))])
        elif offset and int(offset) > 0:
            sql += ' LIMIT -1 OFFSET ?'
            exec_params.append(max(0, int(offset)))

        cursor.execute(sql, exec_params)
        rows = cursor.fetchall()
        
        # Pre-fetch job names to avoid N+1 queries
        job_ids = set(row['job_id'] for row in rows if row['job_id'])
        
        job_names = {}
        if job_ids:
            placeholders = ','.join('?' * len(job_ids))
            cursor.execute(f'SELECT id, name FROM jobs WHERE id IN ({placeholders})', list(job_ids))
            job_names = {row['id']: row['name'] for row in cursor.fetchall()}
        
        # Enrich results
        results = []
        for row in rows:
            file_info = dict(row)
            file_info['job_name'] = job_names.get(file_info['job_id'], 'Unknown')
            file_info['tape_alias'] = self._generate_tape_alias(file_info['tape_barcode']) if file_info['tape_barcode'] else 'Unknown'
            results.append(file_info)
        
        return results
    
    def search_archived_files_by_copy_set(self, copy_set_id: str) -> List[Dict]:
        """
        Find all files in a duplication copy set.
        
        Args:
            copy_set_id: UUID of the copy set
            
        Returns:
            List of all files (primary + duplicate)
        """
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT * FROM archived_files
            WHERE copy_set_id = ?
            ORDER BY tape_barcode, file_path
        ''', (copy_set_id,))
        
        return [dict(row) for row in cursor.fetchall()]
    
    def get_archived_file_by_id(self, file_id: int) -> Optional[Dict]:
        """
        Get a single archived file by ID.
        
        Args:
            file_id: File record ID
            
        Returns:
            File record dict or None
        """
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('SELECT * FROM archived_files WHERE id = ?', (file_id,))
        row = cursor.fetchone()
        
        return dict(row) if row else None
    
    def update_restore_job(self, restore_id: int, **kwargs):
        """
        Update restore job fields.
        
        Args:
            restore_id: Restore job ID
            **kwargs: Fields to update (metadata, files_restored, etc.)
        """
        conn = self._get_conn()
        cursor = conn.cursor()
        
        allowed_restore_fields = frozenset({
            'files', 'file_ids', 'destination', 'status', 'error',
            'metadata', 'files_restored', 'started_at', 'completed_at',
        })
        fields = []
        values = []

        for key, value in kwargs.items():
            if key not in allowed_restore_fields:
                continue
            if key == 'metadata' and isinstance(value, dict):
                fields.append('metadata = ?')
                values.append(json.dumps(value))
            else:
                fields.append(f'{key} = ?')
                values.append(value)
        
        if not fields:
            return
        
        values.append(restore_id)
        
        sql = f"UPDATE restore_jobs SET {', '.join(fields)} WHERE id = ?"
        cursor.execute(sql, values)
        conn.commit()
    
    def update_job_progress(self, job_id: int, files_written: int = None, 
                           bytes_written: int = None, feeder_rate_bps: float = None,
                           ingest_rate_bps: float = None, buffer_health: float = None):
        """
        Update job progress counters.
        
        Args:
            job_id: Job ID
            files_written: Number of files written
            bytes_written: Number of bytes written
        """
        conn = self._get_conn()
        cursor = conn.cursor()
        
        fields = []
        values = []
        
        if files_written is not None:
            fields.append('files_written = ?')
            values.append(files_written)
        
        if bytes_written is not None:
            fields.append('bytes_written = ?')
            values.append(bytes_written)
        
        if feeder_rate_bps is not None:
            fields.append('feeder_rate_bps = ?')
            values.append(feeder_rate_bps)
            
        if ingest_rate_bps is not None:
            fields.append('ingest_rate_bps = ?')
            values.append(ingest_rate_bps)
            
        if buffer_health is not None:
            fields.append('buffer_health = ?')
            values.append(buffer_health)
        
        if fields:
            values.append(job_id)
            sql = f"UPDATE jobs SET {', '.join(fields)} WHERE id = ?"
            cursor.execute(sql, values)
            conn.commit()
    
    def batch_insert_archived_files(self, files: List[Dict]) -> int:
        """
        Insert multiple archived files in a single transaction.
        
        This is significantly faster than individual inserts for large batches.
        
        Args:
            files: List of file dictionaries with keys:
                - job_id (int)
                - tape_barcode (str)
                - file_path (str)
                - file_name (str)
                - file_extension (str)
                - file_size (int)
                - checksum (str)
                - file_path_on_tape (str)
                - tape_position (int, optional)
                - copy_set_id (str, optional)
                - copy_type (str, optional)
                - is_encrypted (bool, optional)
                - archived_at (str, optional)
        
        Returns:
            Number of files inserted
        """
        if not files:
            return 0
        
        conn = self._get_conn()
        cursor = conn.cursor()
        
        # Separate files with and without archived_at
        files_with_time = []
        files_without_time = []
        
        for f in files:
            raw_mode = f.get('file_mode')
            if raw_mode is None:
                raw_mode = f.get('mode')
            mode_val = int(raw_mode) if raw_mode is not None and not isinstance(raw_mode, bool) else None
            row = (
                f['job_id'],
                f['tape_barcode'],
                f['file_path'],
                f['file_name'],
                f.get('file_extension', ''),
                f['file_size'],
                f.get('checksum', ''),
                f.get('file_path_on_tape', ''),
                f.get('tape_position'),
                f.get('copy_set_id'),
                f.get('copy_type', 'primary'),
                1 if f.get('is_encrypted') else 0,
                f.get('backup_set_id'),
                f.get('file_mtime'),
                mode_val,
                (f.get('compression') or 'none').lower(),
                f.get('encryption_algorithm') or 'none',
                (f.get('checksum_algorithm') or 'sha256').lower(),
                f.get('checksum_xxhash64'),
                f.get('bundle_path'),
                f.get('bundle_member_offset'),
                f.get('bundle_member_length'),
                f.get('hardware_key_id'),
            )
            
            if 'archived_at' in f and f['archived_at']:
                files_with_time.append((*row, f['archived_at']))
            else:
                files_without_time.append(row)
        
        # Batch insert files with archived_at
        if files_with_time:
            cursor.executemany('''
                INSERT INTO archived_files 
                (job_id, tape_barcode, file_path, file_name, file_extension, file_size, checksum,
                 file_path_on_tape, tape_position, copy_set_id, copy_type, is_encrypted, backup_set_id, file_mtime, file_mode, compression, encryption_algorithm,
                 checksum_algorithm, checksum_xxhash64, bundle_path, bundle_member_offset, bundle_member_length, hardware_key_id, archived_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', files_with_time)
        
        # Batch insert files without archived_at
        if files_without_time:
            cursor.executemany('''
                INSERT INTO archived_files 
                (job_id, tape_barcode, file_path, file_name, file_extension, file_size, checksum,
                 file_path_on_tape, tape_position, copy_set_id, copy_type, is_encrypted, backup_set_id, file_mtime, file_mode, compression, encryption_algorithm,
                 checksum_algorithm, checksum_xxhash64, bundle_path, bundle_member_offset, bundle_member_length, hardware_key_id)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''', files_without_time)
        
        conn.commit()
        return len(files)
    
    def batch_update_job_progress(self, updates: List[Dict]) -> int:
        """
        Batch update multiple job progress records in a single transaction.
        
        Args:
            updates: List of update dictionaries with keys:
                - job_id (int)
                - files_written (int, optional)
                - bytes_written (int, optional)
        
        Returns:
            Number of jobs updated
        """
        if not updates:
            return 0
        
        conn = self._get_conn()
        cursor = conn.cursor()
        
        for update in updates:
            fields = []
            values = []
            
            if 'files_written' in update:
                fields.append('files_written = ?')
                values.append(update['files_written'])
            
            if 'bytes_written' in update:
                fields.append('bytes_written = ?')
                values.append(update['bytes_written'])
            
            if fields:
                values.append(update['job_id'])
                sql = f"UPDATE jobs SET {', '.join(fields)} WHERE id = ?"
                cursor.execute(sql, values)
        
        conn.commit()
        return len(updates)
    
    def batch_transaction(self, enforce_foreign_keys: bool = False):
        """
        Context manager for batched database operations.

        When ``enforce_foreign_keys=True``, enables and verifies
        ``PRAGMA foreign_keys = ON`` for the transaction and runs
        ``PRAGMA foreign_key_check`` before committing.
        """
        from contextlib import contextmanager

        @contextmanager
        def _transaction():
            conn = self._get_conn()
            prev_fk = None
            if enforce_foreign_keys:
                prev_fk = conn.execute("PRAGMA foreign_keys").fetchone()[0]
                conn.execute("PRAGMA foreign_keys = ON")
                if conn.execute("PRAGMA foreign_keys").fetchone()[0] != 1:
                    raise RuntimeError("Failed to enable SQLite foreign key enforcement")
            try:
                yield conn
                if enforce_foreign_keys:
                    fk_rows = [tuple(r) for r in conn.execute("PRAGMA foreign_key_check").fetchall()]
                    if fk_rows:
                        raise sqlite3.IntegrityError(
                            f"Foreign key violations detected before commit: {len(fk_rows)} violation(s)"
                        )
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                if enforce_foreign_keys and prev_fk is not None:
                    try:
                        conn.execute(f"PRAGMA foreign_keys = {int(bool(prev_fk))}")
                    except sqlite3.Error:
                        pass

        return _transaction()

    
    def get_files_by_job(self, job_id: int) -> List[Dict]:
        """Get all files from a specific backup job"""
        return self.search_archived_files(None, job_id=job_id)
    
    def get_files_by_tape(self, tape_barcode: str) -> List[Dict]:
        """Get all files on a specific tape"""
        return self.search_archived_files(None, tape_barcode=tape_barcode)
    
    def get_files_by_extension(self, extension: str) -> List[Dict]:
        """Get all files of a specific type"""
        return self.search_archived_files(None, extension=extension)
    
    def _generate_tape_alias(self, barcode: str) -> str:
        """Generate friendly alias from barcode (match frontend logic)"""
        adjectives = [
            'Swift', 'Mighty', 'Noble', 'Brave', 'Silver', 'Golden', 'Arctic', 'Crimson', 'Azure', 'Emerald',
            'Fierce', 'Stalwart', 'Radiant', 'Ancient', 'Bold', 'Thunder', 'Shadow', 'Iron', 'Solar', 'Lunar',
            'Rugged', 'Valiant', 'Stoic', 'Prime', 'Vivid', 'Obsidian', 'Saffron', 'Jade', 'Cobalt', 'Onyx'
        ]
        dinosaurs = [
            'Tyrannosaurus', 'Triceratops', 'Velociraptor', 'Brachiosaurus', 'Stegosaurus', 'Ankylosaurus',
            'Spinosaurus', 'Apatosaurus', 'Allosaurus', 'Dilophosaurus', 'Carnotaurus', 'Giganotosaurus',
            'Parasaurolophus', 'Iguanodon', 'Pachycephalosaurus', 'Therizinosaurus', 'Corythosaurus',
            'Suchomimus', 'Albertosaurus', 'Ceratosaurus', 'Deinonychus', 'Gallimimus',
            'Maiasaura', 'Metriacanthosaurus', 'Monolophosaurus', 'Oviraptor', 'Protoceratops',
            'Quetzalcoatlus', 'Utahraptor', 'Yangchuanosaurus', 'Edmontosaurus', 'Euoplocephalus',
            'Styracosaurus', 'Herrerasaurus', 'Megalosaurus', 'Troodon', 'Coelophysis', 'Plateosaurus'
        ]
        
        hash_val = sum(ord(c) for c in barcode)
        adj_idx = hash_val % len(adjectives)
        dino_idx = (hash_val * 7) % len(dinosaurs)
        
        return f"{adjectives[adj_idx]} {dinosaurs[dino_idx]}"
    
    def get_files_on_tape(self, barcode: str) -> List[Dict]:
        """Get all files on a specific tape"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT * FROM archived_files 
            WHERE tape_barcode = ?
            ORDER BY file_path
        ''', (barcode,))
        
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    
    def get_total_archived_size(self) -> int:
        """Get total size of all archived data"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('SELECT COALESCE(SUM(file_size), 0) FROM archived_files')
        result = cursor.fetchone()
        return result[0] if result else 0

    def get_archived_size_for_job_tape(self, job_id: int, tape_barcode: str) -> int:
        """Get total size archived for a job on a specific tape."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            'SELECT COALESCE(SUM(file_size), 0) FROM archived_files WHERE job_id = ? AND tape_barcode = ?',
            (job_id, tape_barcode)
        )
        result = cursor.fetchone()
        return result[0] if result else 0
    
    # Rolling backup support methods
    def tag_job_type(self, job_id: int, backup_type: str):
        """Tag a job with backup type for rolling backup rotation"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('UPDATE jobs SET backup_type = ? WHERE id = ?', (backup_type, job_id))
        conn.commit()
    
    def get_jobs_by_type(self, backup_type: str) -> List[Dict]:
        """Get all jobs of a specific backup type"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT * FROM jobs 
            WHERE backup_type = ? AND status = 'completed'
            ORDER BY completed_at DESC
        ''', (backup_type,))
        
        rows = cursor.fetchall()
        jobs = []
        for row in rows:
            job = dict(row)
            job['tapes'] = json.loads(job['tapes']) if job['tapes'] else []
            jobs.append(job)
        
        return jobs
    
    def get_jobs_before_date(self, backup_type: str, cutoff_date) -> List[Dict]:
        """Get jobs of a specific type older than cutoff date"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT * FROM jobs 
            WHERE backup_type = ? AND completed_at < ? AND status = 'completed'
        ''', (backup_type, cutoff_date.isoformat()))
        
        rows = cursor.fetchall()
        jobs = []
        for row in rows:
            job = dict(row)
            job['tapes'] = json.loads(job['tapes']) if job['tapes'] else []
            jobs.append(job)
        
        return jobs
    
    def mark_tape_available(self, barcode: str):
        """Mark a tape as available for reuse"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('UPDATE tapes SET status = ? WHERE barcode = ?', ('available', barcode))
        conn.commit()
    
    def lock_tape(self, barcode: str, expires_at: str) -> bool:
        """Set WORM lock and retention expiration for a tape."""
        conn = self._get_conn()
        try:
            conn.execute('''
                UPDATE tapes SET 
                    worm_lock = 1, 
                    retention_expires_at = ? 
                WHERE barcode = ?
            ''', (expires_at, barcode))
            conn.commit()
            return True
        except sqlite3.Error as e:
            logger.error(f"Failed to lock tape {barcode}: {e}")
            return False

    def is_tape_locked(self, barcode: str) -> bool:
        """Check if tape is under WORM retention lock."""
        conn = self._get_conn()
        try:
            cursor = conn.execute('''
                SELECT worm_lock, retention_expires_at 
                FROM tapes WHERE barcode = ?
            ''', (barcode,))
            row = cursor.fetchone()
            if not row or not row['worm_lock']:
                return False
            
            expires_at = row['retention_expires_at']
            if not expires_at:
                return True  # Permanent lock if no date set

            # Parse UTC timestamps properly; fail closed if unparseable.
            try:
                raw_exp = str(expires_at).strip()
                if raw_exp.endswith('Z'):
                    raw_exp = raw_exp[:-1] + '+00:00'
                exp_dt = datetime.fromisoformat(raw_exp)
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                return exp_dt.astimezone(timezone.utc) > datetime.now(timezone.utc)
            except (ValueError, TypeError):
                logger.warning(f"Unparseable retention_expires_at for {barcode}: {expires_at!r}; treating as locked")
                return True
        except sqlite3.Error as exc:
            logger.error(f"SQLite error checking WORM lock for {barcode}: {exc}; failing closed as locked")
            return True

    def update_tape_status(self, barcode: str, status: str):
        """Update tape status"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('UPDATE tapes SET status = ? WHERE barcode = ?', (status, barcode))
        conn.commit()
    
    def archive_job(self, job_id: int):
        """Archive a job (mark as archived but keep metadata)"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('UPDATE jobs SET status = ? WHERE id = ?', ('archived', job_id))
        conn.commit()
    
    # Tape reservation methods
    def reserve_tape(self, barcode: str, job_id: int):
        """Reserve a tape for a specific job"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            UPDATE tapes 
            SET status = ?, reserved_by_job = ?
            WHERE barcode = ? AND (reserved_by_job IS NULL OR reserved_by_job = ?)
        ''', ('reserved', job_id, barcode, job_id))
        conn.commit()
        if cursor.rowcount != 1:
            raise RuntimeError(f"Unable to reserve tape {barcode}")
    
    def release_tape(self, barcode: str, job_id: Optional[int] = None):
        """Release a tape from reservation"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            UPDATE tapes 
            SET status = ?, reserved_by_job = NULL
            WHERE barcode = ? AND (? IS NULL OR reserved_by_job = ?)
        ''', ('available', barcode, job_id, job_id))
        conn.commit()
        if job_id is not None and cursor.rowcount != 1:
            raise RuntimeError(f"Tape {barcode} reservation owner changed")
    
    def update_tape_usage(self, barcode: str, used_bytes: int):
        """Update tape usage information"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            UPDATE tapes 
            SET used_bytes = ?, status = ?, last_accessed = ?
            WHERE barcode = ?
        ''', (used_bytes, 'used', now_utc_iso(), barcode))
        conn.commit()

    def update_tape_ltfs_info(
        self,
        barcode: str,
        *,
        formatted: bool,
        ltfs_present: Optional[bool] = None,
        initialized: Optional[bool] = None,
        capacity_bytes: Optional[int] = None,
        used_bytes: Optional[int] = None,
        volume_name: Optional[str] = None,
        verified_at: Optional[str] = None,
    ):
        """Update LTFS formatting metadata for a tape."""
        conn = self._get_conn()
        cursor = conn.cursor()
        verified_at = verified_at or now_utc_iso()
        cursor.execute(
            '''
            UPDATE tapes
            SET ltfs_formatted = ?,
                ltfs_verified_at = ?,
                volume_name = COALESCE(?, volume_name),
                capacity_bytes = COALESCE(?, capacity_bytes),
                used_bytes = COALESCE(?, used_bytes),
                ltfs_present = COALESCE(?, ltfs_present),
                initialized = COALESCE(?, initialized)
            WHERE barcode = ?
            ''',
            (
                1 if formatted else 0,
                verified_at,
                volume_name,
                capacity_bytes,
                used_bytes,
                None if ltfs_present is None else (1 if ltfs_present else 0),
                None if initialized is None else (1 if initialized else 0),
                barcode,
            ),
        )
        conn.commit()

    def get_tapes_by_utilization(self, threshold_percent: float = 50.0, limit: int = 100) -> List[Dict]:
        """
        Get tapes with utilization below a certain threshold.
        Excludes tapes that are empty (used_bytes=0) or reserved.
        """
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT *, 
                   (CAST(used_bytes AS FLOAT) / CASE WHEN capacity_bytes > 0 THEN capacity_bytes ELSE 1 END) * 100 as utilization
            FROM tapes
            WHERE used_bytes > 0 
              AND capacity_bytes > 0
              AND status != 'reserved'
              AND (CAST(used_bytes AS FLOAT) / capacity_bytes) * 100 < ?
            ORDER BY utilization ASC
            LIMIT ?
        ''', (threshold_percent, limit))
        
        from backend.utils.validation import is_cleaning_media
        return [dict(row) for row in cursor.fetchall() if not is_cleaning_media(dict(row))]

    
    def update_job_tapes(self, job_id: int, tapes: List[str]):
        """Update list of tapes for a job"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            UPDATE jobs 
            SET tapes = ?
            WHERE id = ?
        ''', (json.dumps(tapes), job_id))
        conn.commit()
    
    # Health check methods
    def get_archived_files_for_health_check(self, source_job_id: int) -> List[Dict]:
        """Get all archived files from a specific job for health checking"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT * FROM archived_files
            WHERE job_id = ?
            ORDER BY tape_barcode, file_path
        ''', (source_job_id,))
        
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    
    def store_health_check_results(self, job_id: int, results: Dict):
        """Store health check results"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            INSERT INTO health_check_results 
            (job_id, total_files, checked_files, failed_files, failures)
            VALUES (?, ?, ?, ?, ?)
        ''', (
            job_id,
            results['total_files'],
            results['checked_files'],
            results['failed_files'],
            json.dumps(results['failures'])
        ))
        conn.commit()
    
    def get_health_check_results(self, job_id: int) -> Optional[Dict]:
        """Get health check results for a job"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT * FROM health_check_results
            WHERE job_id = ?
            ORDER BY created_at DESC
            LIMIT 1
        ''', (job_id,))
        
        row = cursor.fetchone()
        if row:
            result = dict(row)
            result['failures'] = json.loads(result['failures']) if result['failures'] else []
            return result
        return None
    
    # Schedule operations
    def create_schedule(self, name: str, source_id: str,
                       cron: str, tapes: List[str], verify: bool = True,
                       compression: str = 'none', duplicate: bool = False,
                       enabled: bool = True, source_config: Dict = None,
                       drive: int = 0, backup_mode: str = 'full',
                       job_type: str = 'backup', archival_policy: str = 'none',
                       confirm_archive_delete: bool = False,
                       bandwidth_limit_mibps: Optional[float] = None,
                       library_id: str = 'default') -> int:
        """
        Create a new backup or archive schedule.
        """
        conn = self._get_conn()
        cursor = conn.cursor()
        norm_job_type = (job_type or 'backup').strip().lower()
        if norm_job_type not in ('backup', 'archive'):
            norm_job_type = 'backup'
        norm_policy = 'delete_source' if (norm_job_type == 'archive' and archival_policy == 'delete_source' and bool(confirm_archive_delete)) else 'none'
        
        cursor.execute('''
            INSERT INTO schedules
            (name, smb_path, credential_name, cron, tapes, verify, compression, duplicate, enabled, source_config,
             drive, backup_mode, source_id, job_type, schedule_type, archival_policy, confirm_archive_delete, bandwidth_limit_mibps, library_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            name,
            (source_config.get('source_path') or '') if source_config else '',
            source_config.get('credential_name') if source_config else None,
            cron,
            json.dumps(tapes),
            verify,
            compression,
            duplicate,
            enabled,
            json.dumps(source_config or {}),
            drive,
            backup_mode,
            source_id,
            norm_job_type,
            norm_job_type,
            norm_policy,
            1 if (norm_policy == 'delete_source' and confirm_archive_delete) else 0,
            bandwidth_limit_mibps,
            library_id or 'default',
        ))
        
        conn.commit()
        return cursor.lastrowid
    
    def get_schedules(self) -> List[Dict]:
        """Get all schedules"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('SELECT * FROM schedules ORDER BY created_at DESC')
        rows = cursor.fetchall()
        
        schedules = []
        for row in rows:
            schedule = dict(row)
            schedule['job_type'] = schedule.get('job_type') or schedule.get('schedule_type') or 'backup'
            schedule['archival_policy'] = schedule.get('archival_policy') or 'none'
            schedule['confirm_archive_delete'] = bool(schedule.get('confirm_archive_delete'))
            schedule['tapes'] = json.loads(schedule['tapes']) if schedule['tapes'] else []
            if schedule.get('source_config'):
                try:
                    schedule['source_config'] = json.loads(schedule['source_config'])
                except (TypeError, ValueError, json.JSONDecodeError):
                    schedule['source_config'] = {}
            schedules.append(schedule)
        
        return schedules
    
    def toggle_schedule(self, schedule_id: int):
        """Toggle schedule enabled state"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            UPDATE schedules 
            SET enabled = NOT enabled 
            WHERE id = ?
        ''', (schedule_id,))
        
        conn.commit()
    
    def update_schedule_last_run(self, schedule_id: int):
        """Update last run time for a schedule"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            UPDATE schedules 
            SET last_run = CURRENT_TIMESTAMP 
            WHERE id = ?
        ''', (schedule_id,))
        
        conn.commit()
    
    # Restore operations
    def create_restore_job(self, files: List[Dict], destination: str,
                           file_ids: Optional[List[int]] = None,
                           metadata: Optional[Dict] = None,
                           library_id: str = 'default') -> int:
        """Create a restore job"""
        conn = self._get_conn()
        cursor = conn.cursor()

        if file_ids is None:
            file_ids = [f.get('id') for f in files if f.get('id') is not None]
        
        cursor.execute('''
            INSERT INTO restore_jobs (files, file_ids, destination, metadata, library_id)
            VALUES (?, ?, ?, ?, ?)
        ''', (json.dumps(files), json.dumps(file_ids), destination, json.dumps(metadata or {}), library_id or 'default'))
        
        conn.commit()
        return cursor.lastrowid
    
    def get_restore_job(self, restore_id: int) -> Optional[Dict]:
        """Get restore job by ID"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('SELECT * FROM restore_jobs WHERE id = ?', (restore_id,))
        row = cursor.fetchone()
        
        if row:
            restore = dict(row)
            restore['files'] = json.loads(restore['files'])
            if restore.get('file_ids'):
                try:
                    restore['file_ids'] = json.loads(restore['file_ids'])
                except (TypeError, ValueError, json.JSONDecodeError):
                    restore['file_ids'] = []
            else:
                restore['file_ids'] = []
            if restore.get('metadata'):
                try:
                    restore['metadata'] = json.loads(restore['metadata'])
                except (TypeError, ValueError, json.JSONDecodeError):
                    restore['metadata'] = {}
            else:
                restore['metadata'] = {}
            return restore
        return None

    def list_restore_jobs(self, limit: int = 50, offset: int = 0) -> List[Dict]:
        """List recent restore jobs with pagination."""
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            'SELECT * FROM restore_jobs ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?',
            (limit, offset),
        )
        rows = cursor.fetchall()
        jobs = []
        for row in rows:
            restore = dict(row)
            restore['files'] = json.loads(restore['files'])
            if restore.get('file_ids'):
                try:
                    restore['file_ids'] = json.loads(restore['file_ids'])
                except (TypeError, ValueError, json.JSONDecodeError):
                    restore['file_ids'] = []
            else:
                restore['file_ids'] = []
            if restore.get('metadata'):
                try:
                    restore['metadata'] = json.loads(restore['metadata'])
                except (TypeError, ValueError, json.JSONDecodeError):
                    restore['metadata'] = {}
            else:
                restore['metadata'] = {}
            jobs.append(restore)
        return jobs

    def get_active_restore_jobs(self) -> List[Dict]:
        """Return non-terminal restore jobs from restore_jobs."""
        conn = self._get_conn()
        cursor = conn.cursor()
        placeholders = ', '.join('?' for _ in self.ACTIVE_RESTORE_STATUSES)
        cursor.execute(
            f'''
            SELECT id, destination, status, error, metadata, files_restored,
                   started_at, completed_at, created_at, library_id
            FROM restore_jobs
            WHERE LOWER(status) IN ({placeholders})
            ORDER BY created_at DESC, id DESC
            ''',
            self.ACTIVE_RESTORE_STATUSES,
        )
        rows = cursor.fetchall()
        restores: List[Dict] = []
        for row in rows:
            rec = dict(row)
            if rec.get('metadata'):
                try:
                    rec['metadata'] = json.loads(rec['metadata'])
                except (TypeError, ValueError, json.JSONDecodeError):
                    rec['metadata'] = {}
            else:
                rec['metadata'] = {}
            restores.append(rec)
        return restores

    def get_restore_job_counts(self) -> Dict[str, int]:
        """Return total and active restore job counts."""
        conn = self._get_conn()
        cursor = conn.cursor()
        placeholders = ', '.join('?' for _ in self.ACTIVE_RESTORE_STATUSES)
        cursor.execute(
            f'''
            SELECT
                COUNT(*) AS total_all,
                COALESCE(SUM(CASE WHEN LOWER(status) IN ({placeholders}) THEN 1 ELSE 0 END), 0) AS total_active
            FROM restore_jobs
            ''',
            self.ACTIVE_RESTORE_STATUSES,
        )
        row = cursor.fetchone()
        total_all = int(row['total_all']) if row else 0
        total_active = int(row['total_active']) if row else 0
        return {'active': total_active, 'all': total_all}

    def get_restore_job_status(self, restore_id: int) -> Optional[str]:
        """Lightweight status lookup for per-file cancellation checks."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT status FROM restore_jobs WHERE id = ?', (restore_id,))
        row = cursor.fetchone()
        return str(row['status']) if row else None

    def count_restore_jobs(self) -> int:
        """Return total number of restore jobs."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM restore_jobs')
        row = cursor.fetchone()
        return int(row[0]) if row else 0
    
    def update_restore_status(self, restore_id: int, status: str,
                              error: str = None, metadata: Dict = None):
        """Update restore job status"""
        self.update_restore_job_status(restore_id, status, error=error, metadata=metadata)

    def update_restore_job_status(self, restore_id: int, status: str,
                                  error: str = None, metadata: Dict = None):
        """Update restore job status with timestamps and optional metadata."""
        conn = self._get_conn()
        cursor = conn.cursor()

        fields = ['status = ?']
        values = [status]

        if error:
            fields.append('error = ?')
            values.append(error)

        if metadata is not None:
            fields.append('metadata = ?')
            values.append(json.dumps(metadata))

        timestamp_field = None
        if status == 'running':
            timestamp_field = 'started_at'
        elif status in ('completed', 'completed_with_errors', 'failed', 'cancelled'):
            timestamp_field = 'completed_at'

        if timestamp_field:
            fields.append(f'{timestamp_field} = ?')
            values.append(now_utc_iso())

        values.append(restore_id)
        sql = f"UPDATE restore_jobs SET {', '.join(fields)} WHERE id = ?"
        cursor.execute(sql, values)
        conn.commit()
    
    # Settings operations
    def get_settings(self) -> Dict:
        """Get all settings"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('SELECT key, value FROM settings')
        rows = cursor.fetchall()
        
        settings = {}
        for row in rows:
            try:
                settings[row['key']] = json.loads(row['value'])
            except (TypeError, ValueError, json.JSONDecodeError):
                settings[row['key']] = row['value']
        
        return settings
    
    def get_setting(self, key: str, default=None):
        """Get a single setting value"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('SELECT value FROM settings WHERE key = ?', (key,))
        row = cursor.fetchone()
        
        if row:
            try:
                return json.loads(row['value'])
            except (TypeError, ValueError, json.JSONDecodeError):
                return row['value']
        return default

    def get_bool_setting(self, key: str, default: bool = False) -> bool:
        """Return a boolean setting with common string/int parsing."""
        value = self.get_setting(key, default)
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            return bool(value)
        if isinstance(value, str):
            return value.strip().lower() in {'true', '1', 'yes', 'on'}
        return bool(value)
    
    def update_settings(self, settings: Dict):
        """Update settings"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        for key, value in settings.items():
            value_str = json.dumps(value) if not isinstance(value, str) else value
            
            cursor.execute('''
                INSERT OR REPLACE INTO settings (key, value, updated_at)
                VALUES (?, ?, CURRENT_TIMESTAMP)
            ''', (key, value_str))
        
        conn.commit()
    
    # ==========================================================================
    # Logging operations
    # ==========================================================================
    
    def _ensure_logs_table(self):
        """Schema initialized at startup; retained as a lightweight no-op."""
        return None

    # ==========================================================================
    # Job log operations
    # ==========================================================================

    def add_job_log(self, job_id: int, level: str, message: str, details: str = None,
                    timestamp: str = None):
        """Add a job-specific log entry."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO job_logs (job_id, timestamp, level, message, details)
            VALUES (?, ?, ?, ?, ?)
        ''', (
            job_id,
            timestamp or now_utc_iso(),
            level,
            message,
            details
        ))
        conn.commit()
        return cursor.lastrowid

    def get_job_logs(self, job_id: int, limit: int = 200) -> List[Dict]:
        """Get recent logs for a job in chronological order."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM job_logs
            WHERE job_id = ?
            ORDER BY id DESC
            LIMIT ?
        ''', (job_id, limit))
        rows = [dict(row) for row in cursor.fetchall()]
        rows.reverse()
        return rows

    # ==========================================================================
    # File Search (using archived_files)
    # ==========================================================================

    def _ensure_search_indexes(self, cursor):
        """Drop redundant legacy indexes superseded by idx_archived_files_*."""
        cursor.execute('DROP INDEX IF EXISTS idx_archived_path')
        cursor.execute('DROP INDEX IF EXISTS idx_archived_name')
        cursor.execute('DROP INDEX IF EXISTS idx_archived_tape')

    def search_files(self, query: str, limit: int = 100) -> List[Dict]:
        """Search for files in the archive."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        # Optimize: search by name first if short path
        search_pattern = f"%{query}%"
        cursor.execute('''
            SELECT 
                af.*, 
                j.name as job_name,
                j.backup_set_id,
                t.alias as tape_alias
            FROM archived_files af
            LEFT JOIN jobs j ON af.job_id = j.id
            LEFT JOIN tapes t ON af.tape_barcode = t.barcode
            WHERE af.file_path LIKE ? OR af.file_name LIKE ?
            ORDER BY af.archived_at DESC
            LIMIT ?
        ''', (search_pattern, search_pattern, limit))
        
        return [dict(row) for row in cursor.fetchall()]

    def get_logs_count(self, level: str = None, category: str = None) -> int:
        """Get total count of logs matching filters"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        sql = 'SELECT COUNT(*) FROM logs WHERE 1=1'
        params = []
        
        if level and level != 'all':
            sql += ' AND level = ?'
            params.append(level)
        
        if category:
            sql += ' AND category = ?'
            params.append(category)
        
        cursor.execute(sql, params)
        return cursor.fetchone()[0]
    
    
    # ==========================================================================
    # Analytics & Stats
    # ==========================================================================

    def get_dashboard_stats(self) -> Dict:
        """Get aggregated statistics for the dashboard."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        # 1. Storage Growth (Daily bytes written in last 30 days)
        try:
            cursor.execute('''
                SELECT date(started_at) as day, sum(bytes_written) as total_bytes
                FROM jobs 
                WHERE status = 'completed' 
                  AND started_at > date('now', '-30 days')
                GROUP BY date(started_at)
                ORDER BY day ASC
            ''')
            growth_data = [dict(row) for row in cursor.fetchall()]
        except Exception:
            growth_data = []
        
        # 2. Tape Utilization
        try:
            cursor.execute('''
                SELECT 
                    count(*) as total_tapes,
                    sum(capacity_bytes) as total_capacity,
                    sum(used_bytes) as total_used
                FROM tapes
                WHERE status != 'offline'
            ''')
            tape_stats = dict(cursor.fetchone() or {})
        except Exception:
            tape_stats = {}
        
        # 3. Job Status Distribution (Last 100 jobs)
        try:
            cursor.execute('''
                SELECT status, count(*) as count
                FROM (SELECT status FROM jobs ORDER BY id DESC LIMIT 100)
                GROUP BY status
            ''')
            job_stats = [dict(row) for row in cursor.fetchall()]
        except Exception:
            job_stats = []
        
        # 4. Compression Efficiency (Global avg)
        # Using completed jobs where we have both source size (total_size) and written size
        try:
            cursor.execute('''
                SELECT sum(total_size) as source_bytes, sum(bytes_written) as tape_bytes
                FROM jobs
                WHERE status='completed' AND bytes_written > 0
            ''')
            comp_row = cursor.fetchone()
            compression = 1.0
            if comp_row and comp_row['tape_bytes'] and comp_row['source_bytes']:
                compression = comp_row['source_bytes'] / comp_row['tape_bytes']
        except Exception:
            compression = 1.0

        return {
            'storage_growth': growth_data,
            'tape_stats': {
                'total_tapes': tape_stats.get('total_tapes', 0),
                'total_capacity': tape_stats.get('total_capacity', 0) or 0,
                'total_used': tape_stats.get('total_used', 0) or 0,
            },
            'job_distribution': job_stats,
            'compression_ratio': round(compression, 2)
        }

    # =========================================================================
    # Audit Log Methods (Section F) - Immutable Hash Chain
    # =========================================================================
    
    def _ensure_audit_table(self):
        """Ensure audit_log table exists with comprehensive columns for compliance."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                username TEXT,
                user TEXT,
                action TEXT NOT NULL,
                message TEXT,
                details TEXT,
                detail TEXT,
                level TEXT DEFAULT 'info',
                category TEXT DEFAULT 'system',
                ip TEXT,
                previous_hash TEXT,
                entry_hash TEXT,
                signature TEXT
            )
        ''')
        
        # Migrations for existing tables
        columns = [
            ('username', 'TEXT'),
            ('user', 'TEXT'),
            ('action', 'TEXT'),
            ('message', 'TEXT'),
            ('details', 'TEXT'),
            ('detail', 'TEXT'),
            ('level', "TEXT DEFAULT 'info'"),
            ('category', "TEXT DEFAULT 'system'"),
            ('ip', 'TEXT'),
            ('previous_hash', 'TEXT'),
            ('entry_hash', 'TEXT'),
            ('signature', 'TEXT'),
            ('hash_version', 'INTEGER NOT NULL DEFAULT 1')
        ]
        for col_name, col_type in columns:
            try:
                cursor.execute(f'ALTER TABLE audit_log ADD COLUMN {col_name} {col_type}')
            except Exception:
                pass # Already exists
            
        conn.commit()
    
    def _compute_audit_hash(self, entry: Dict, previous_hash: str = None) -> str:
        """Compute SHA-256 hash of an audit entry."""
        import hashlib
        # Create deterministic string from entry fields
        hash_input = json.dumps({
            'action': entry.get('action'),
            'message': entry.get('message'),
            'username': entry.get('username') or entry.get('user'),
            'details': entry.get('details'),
            'level': entry.get('level', 'info'),
            'category': entry.get('category', 'system'),
            'timestamp': entry.get('timestamp'),
            'previous_hash': previous_hash or ''
        }, sort_keys=True)
        return hashlib.sha256(hash_input.encode()).hexdigest()
    
    @staticmethod
    def _audit_v2_hash(row):
        fields = ("id", "hash_version", "timestamp", "username", "action", "message",
                  "details", "level", "category", "ip", "previous_hash")
        payload = json.dumps({k: row[k] for k in fields}, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(("FossilSafe/audit/v2:" + payload).encode()).hexdigest()

    def _audit_head_path(self):
        return os.path.abspath(self.db_path) + ".audit-head"

    def _check_audit_head(self, conn, last, signer):
        seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='audit_log'").fetchone()
        if (seq[0] if seq else 0) != (last["id"] if last else 0):
            raise ValueError("Audit sequence mismatch")
        if self.db_path == ":memory:":
            head = getattr(self, "_memory_audit_head", None)
        else:
            try:
                with open(self._audit_head_path(), encoding="utf-8") as f:
                    head = f.read(1024)
            except FileNotFoundError:
                head = None
        if head is None:
            if last and last["hash_version"] != 1:
                raise ValueError("Missing audit checkpoint")
            return
        if not last or last["hash_version"] != 2:
            raise ValueError("Audit history missing or rolled back")
        expected = f"FossilSafe/head/v2:{last['id']}:{last['entry_hash']}"
        if not signer.verify(expected, head):
            raise ValueError("Audit checkpoint mismatch")

    def _publish_audit_head(self, row, signer):
        head = signer.sign(f"FossilSafe/head/v2:{row['id']}:{row['entry_hash']}")
        if not head:
            raise ValueError("Audit checkpoint signing failed")
        if self.db_path == ":memory:":
            self._memory_audit_head = head
            return
        path = self._audit_head_path()
        directory = os.path.dirname(path)
        fd, tmp = tempfile.mkstemp(dir=directory, prefix=".audit-head-")
        try:
            with os.fdopen(fd, "w") as f:
                f.write(head)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            dfd = os.open(directory, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def add_audit_log(self, action: str, username: str = 'system', message: str = '', 
                      level: str = 'info', category: str = 'system', detail: Dict = None) -> str:
        """Add an audit log entry with hash chain integrity."""
        # Support both argument-based and dict-based (for backward compatibility with lto_backend_main)
        if isinstance(action, dict):
            entry = dict(action)
            action_str = entry.get('action')
            details = entry.get('details')
            user = entry.get('user') or entry.get('username') or 'system'
            msg = entry.get('message') or ''
            lvl = entry.get('level') or 'info'
            cat = entry.get('category') or 'system'
            ip = entry.get('ip')
        else:
            action_str = action
            details = detail
            user = username
            msg = message
            lvl = level
            cat = category
            ip = None
            entry = {
                'action': action_str,
                'details': details,
                'username': user,
                'message': msg,
                'level': lvl,
                'category': cat,
                'ip': ip
            }

        # Set timestamp
        timestamp = entry.get('timestamp', now_utc_iso())
        entry['timestamp'] = timestamp
        
        details_json = json.dumps(details) if isinstance(details, dict) else details
        entry['details'] = details_json

        with self._audit_lock:
            conn = self._get_conn()
            try:
                if not conn.in_transaction:
                    conn.execute('BEGIN IMMEDIATE')
                cursor = conn.cursor()

                from .utils.hashing import AuditSigner
                last = cursor.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
                signer = AuditSigner(create=last is None and
                                     (self.db_path == ":memory:" or not os.path.lexists(self._audit_head_path())))
                self._check_audit_head(conn, last, signer)
                if last and (not last["entry_hash"] or not last["signature"] or
                             not signer.verify(last["entry_hash"], last["signature"])):
                    raise ValueError("Cannot extend an unauthenticated audit head")
                if last and last["hash_version"] == 2 and self._audit_v2_hash(last) != last["entry_hash"]:
                    raise ValueError("Audit head contents changed")
                previous_hash = last["entry_hash"] if last else ""
                cursor.execute("""
                    INSERT INTO audit_log
                    (action, details, username, message, level, category, ip, timestamp, previous_hash, hash_version)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 2)
                """, (action_str, details_json, user, msg, lvl, cat, ip, timestamp, previous_hash))
                row = cursor.execute("SELECT * FROM audit_log WHERE id=?", (cursor.lastrowid,)).fetchone()
                entry_hash = self._audit_v2_hash(row)
                signature = signer.sign(entry_hash)
                if not signature:
                    raise ValueError("Audit signing key unavailable")
                cursor.execute("UPDATE audit_log SET entry_hash=?, signature=? WHERE id=?",
                               (entry_hash, signature, row["id"]))
                # Serialize publication with SQLite writers. A crash before commit
                # leaves a detectable mismatch rather than a silently shortened chain.
                self._publish_audit_head({"id": row["id"], "entry_hash": entry_hash}, signer)
                conn.commit()
                return entry_hash
            except Exception:
                if conn.in_transaction:
                    conn.rollback()
                raise
    
    def get_audit_log(self, limit: int = 100, offset: int = 0) -> List[Dict]:
        """Get audit log entries with pagination."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            'SELECT * FROM audit_log ORDER BY timestamp DESC LIMIT ? OFFSET ?',
            (limit, offset)
        )
        return [dict(row) for row in cursor.fetchall()]
    
    def verify_audit_chain(self) -> Dict:
        """Check signatures and checkpoint from one stable database snapshot."""
        from .utils.hashing import AuditSigner
        with self._audit_lock:
            conn = self._get_conn()
            own_transaction = not conn.in_transaction
            if own_transaction:
                conn.execute("BEGIN IMMEDIATE")
            try:
                entries = [dict(r) for r in conn.execute("SELECT * FROM audit_log ORDER BY id")]
                signer = AuditSigner(create=False)
                result = dict(valid=False, total_entries=len(entries), verified=0, legacy_entries=0)
                previous = ""
                modern = False
                for row in entries:
                    version = row["hash_version"]
                    stored = row["entry_hash"]
                    if version == 1 and not modern:
                        result["legacy_entries"] += 1
                        expected = self._compute_audit_hash(row, previous)
                    elif version == 2:
                        modern = True
                        expected = self._audit_v2_hash(row)
                    else:
                        return dict(result, first_invalid_id=row["id"], error="Invalid audit version")
                    if (row["previous_hash"] != previous or stored != expected or
                            not row["signature"] or not signer.verify(expected, row["signature"])):
                        return dict(result, first_invalid_id=row["id"], error="Audit hash, link or signature mismatch")
                    previous = stored
                    result["verified"] += 1
                try:
                    self._check_audit_head(conn, entries[-1] if entries else None, signer)
                except (ValueError, OSError) as exc:
                    return dict(result, error=str(exc))
                return dict(result, valid=True, empty=not entries, checkpoint_verified=modern)
            finally:
                if own_transaction:
                    conn.rollback()

    def export_audit_log(self, start_date: str = None, end_date: str = None) -> Dict:
        """
        Export audit log with verification signature.
        
        Returns:
            Dict with entries and verification data
        """
        self._ensure_audit_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        
        query = 'SELECT * FROM audit_log'
        params = []
        
        if start_date or end_date:
            conditions = []
            if start_date:
                conditions.append('timestamp >= ?')
                params.append(start_date)
            if end_date:
                conditions.append('timestamp <= ?')
                params.append(end_date)
            query += ' WHERE ' + ' AND '.join(conditions)
        
        query += ' ORDER BY id ASC'
        cursor.execute(query, params)
        entries = [dict(row) for row in cursor.fetchall()]
        
        # Compute overall hash for export verification
        import hashlib
        export_content = json.dumps(entries, sort_keys=True, default=str)
        export_hash = hashlib.sha256(export_content.encode()).hexdigest()
        
        return {
            'entries': entries,
            'entry_count': len(entries),
            'export_timestamp': now_utc_iso(),
            'export_hash': export_hash,
            'chain_verified': self.verify_audit_chain()
        }

    def get_compliance_stats(self) -> Dict:
        """Retrieve summarized compliance and security statistics."""
        self._ensure_audit_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        
        # Count WORM locked tapes
        cursor.execute('SELECT COUNT(*) as count FROM tapes WHERE worm_lock = 1')
        worm_tapes = cursor.fetchone()['count']
        
        # Count total audit entries
        cursor.execute('SELECT COUNT(*) as count FROM audit_log')
        audit_count = cursor.fetchone()['count']
        
        # Security levels and events from audit_log
        cursor.execute("SELECT level, COUNT(*) as count FROM audit_log GROUP BY level")
        level_counts = {row['level']: row['count'] for row in cursor.fetchall()}
        
        # Specific alerts
        cursor.execute("SELECT COUNT(*) as count FROM audit_log WHERE action = 'LOGIN_FAILURE'")
        login_failures = cursor.fetchone()['count']

        return {
            'worm_locked_tapes': worm_tapes,
            'total_audit_entries': audit_count,
            'security_events_summary': level_counts,
            'specific_alerts': {
                'login_failures': login_failures
            },
            'system_timestamp': now_utc_iso()
        }

    def _get_or_create_compliance_secret(self) -> str:
        """Return a per-appliance compliance HMAC secret without any hardcoded fallback."""
        env_secret = os.environ.get('FOSSILSAFE_COMPLIANCE_SECRET') or os.environ.get('FOSSIL_SAFE_SECRET')
        if env_secret:
            return env_secret

        data_dir = os.environ.get('FOSSILSAFE_DATA_DIR')
        if data_dir:
            key_path = os.path.join(data_dir, 'compliance_hmac.key')
        elif self.db_path and self.db_path != ':memory:':
            key_path = os.path.join(os.path.dirname(os.path.abspath(self.db_path)), 'compliance_hmac.key')
        else:
            if not getattr(self, '_ephemeral_compliance_secret', None):
                self._ephemeral_compliance_secret = secrets.token_hex(32)
            return self._ephemeral_compliance_secret

        if os.path.exists(key_path):
            with open(key_path, 'r', encoding='utf-8') as f:
                existing = f.read().strip()
                if existing:
                    return existing

        key_dir = os.path.dirname(os.path.abspath(key_path))
        os.makedirs(key_dir, exist_ok=True)
        secret_val = secrets.token_hex(32)
        fd, tmp_path = tempfile.mkstemp(prefix='.compliance_hmac_', suffix='.tmp', dir=key_dir)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.write(secret_val)
                f.flush()
                os.fsync(f.fileno())
            os.chmod(tmp_path, 0o600)
            try:
                os.link(tmp_path, key_path)
                return secret_val
            except FileExistsError:
                with open(key_path, 'r', encoding='utf-8') as f:
                    existing = f.read().strip()
                    if existing:
                        return existing
                return secret_val
        finally:
            if os.path.exists(tmp_path):
                try:
                    os.unlink(tmp_path)
                except OSError:
                    pass

    def generate_compliance_report(self) -> Dict:
        """Generate a comprehensive, signed compliance report."""
        stats = self.get_compliance_stats()
        verification = self.verify_audit_chain()
        
        report = {
            'report_id': f"RPT-COMP-{os.urandom(4).hex().upper()}",
            'generated_at': now_utc_iso(),
            'system_info': {
                'version': self.get_setting('version', 'unknown'),
                'node': os.uname().nodename
            },
            'compliance_stats': stats,
            'audit_verification': verification,
            'status': 'COMPLIANT' if verification.get('valid') and stats['worm_locked_tapes'] > 0 else 'WARNING'
        }
        
        report_str = json.dumps(report, sort_keys=True, default=str)
        sig = ""
        try:
            from .utils.hashing import AuditSigner
            signer = AuditSigner(create=not verification.get("total_entries"))
            sig = signer.sign(report_str)
        except (ImportError, AttributeError, OSError):
            sig = ""

        if sig:
            report['signature'] = sig
        else:
            secret = self._get_or_create_compliance_secret()
            signature = hmac.new(secret.encode('utf-8'), report_str.encode('utf-8'), hashlib.sha256).hexdigest()
            report['signature'] = f"v2:{signature}"
        
        return report

    def verify_compliance_report_details(self, report: Dict) -> Dict:
        """Verify compliance report signatures with explicit classification; hardcoded legacy secrets never establish authenticity."""
        if not isinstance(report, dict) or not report.get('signature'):
            return {
                'valid': False,
                'authentic': False,
                'classification': 'invalid',
                'version': 'unknown',
                'reason': 'Missing report payload or signature',
            }

        sig = str(report['signature'])
        payload = {k: v for k, v in report.items() if k != 'signature'}
        content = json.dumps(payload, sort_keys=True, default=str)

        if sig.startswith('v2:'):
            secret = self._get_or_create_compliance_secret()
            expected = 'v2:' + hmac.new(secret.encode('utf-8'), content.encode('utf-8'), hashlib.sha256).hexdigest()
            if hmac.compare_digest(sig, expected):
                return {
                    'valid': True,
                    'authentic': True,
                    'classification': 'trusted_v2',
                    'version': 'v2',
                    'reason': 'Verified with persistent per-appliance v2 secret',
                }
            return {
                'valid': False,
                'authentic': False,
                'classification': 'invalid',
                'version': 'v2',
                'reason': 'v2 HMAC signature mismatch',
            }

        if sig.startswith('v1:'):
            legacy_hardcoded = 'v1:' + hmac.new(
                b'SYSTEM_INTERNAL_KEY_ROOT_TRUST', content.encode('utf-8'), hashlib.sha256
            ).hexdigest()
            env_legacy = os.environ.get('FOSSIL_SAFE_SECRET')
            if env_legacy and env_legacy != 'SYSTEM_INTERNAL_KEY_ROOT_TRUST':
                expected_env = 'v1:' + hmac.new(
                    env_legacy.encode('utf-8'), content.encode('utf-8'), hashlib.sha256
                ).hexdigest()
                if hmac.compare_digest(sig, expected_env):
                    return {
                        'valid': True,
                        'authentic': True,
                        'classification': 'legacy_env_v1',
                        'version': 'v1',
                        'reason': 'Verified with configured FOSSIL_SAFE_SECRET',
                    }
            if hmac.compare_digest(sig, legacy_hardcoded):
                return {
                    'valid': False,
                    'authentic': False,
                    'classification': 'untrusted_legacy_hardcoded',
                    'version': 'v1',
                    'reason': 'Legacy v1 signature uses publicly known hardcoded fallback secret and is untrusted',
                }
            return {
                'valid': False,
                'authentic': False,
                'classification': 'invalid',
                'version': 'v1',
                'reason': 'v1 signature mismatch',
            }

        try:
            from .utils.hashing import AuditSigner
            if AuditSigner(create=False).verify(content, sig):
                return {
                    'valid': True,
                    'authentic': True,
                    'classification': 'trusted_ed25519',
                    'version': 'ed25519',
                    'reason': 'Verified with appliance Ed25519 audit key',
                }
        except Exception:
            pass
        return {
            'valid': False,
            'authentic': False,
            'classification': 'invalid',
            'version': 'unknown',
            'reason': 'Signature verification failed',
        }

    def verify_compliance_report(self, report: Dict) -> bool:
        """Verify Ed25519, v2 per-appliance HMAC, or explicit env v1 compliance report signatures."""
        return bool(self.verify_compliance_report_details(report).get('authentic'))

    
    # =========================================================================
    # Tape Wipe Methods (Section F)
    # =========================================================================
    
    def clear_tape_files(self, barcode: str):
        """Remove all file records for a wiped tape"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('DELETE FROM archived_files WHERE tape_barcode = ?', (barcode,))
        cursor.execute('UPDATE tapes SET used_bytes = 0, write_count = write_count + 1 WHERE barcode = ?', (barcode,))
        conn.commit()
    
    # =========================================================================
    # Maintenance Windows (Section J3)
    # =========================================================================
    
    def _ensure_maintenance_table(self):
        """Schema initialized at startup; retained as a lightweight no-op."""
        return None
    
    def add_maintenance_window(self, name: str, start_time: str, end_time: str, 
                               recurring: bool = False, days: List[str] = None) -> int:
        """Add a maintenance window"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO maintenance_windows (name, start_time, end_time, recurring, days)
            VALUES (?, ?, ?, ?, ?)
        ''', (name, start_time, end_time, recurring, json.dumps(days or [])))
        conn.commit()
        return cursor.lastrowid
    
    def get_maintenance_windows(self) -> List[Dict]:
        """Get all maintenance windows"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM maintenance_windows ORDER BY start_time')
        windows = []
        for row in cursor.fetchall():
            w = dict(row)
            raw_days = w.get('days') or '[]'
            try:
                parsed_days = json.loads(raw_days) if isinstance(raw_days, str) else raw_days
            except (ValueError, TypeError):
                parsed_days = []
            w['days'] = parsed_days if isinstance(parsed_days, list) else []
            windows.append(w)
        return windows

    def delete_maintenance_window(self, window_id: int) -> bool:
        """Delete a maintenance window by ID."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('DELETE FROM maintenance_windows WHERE id = ?', (window_id,))
        conn.commit()
        return cursor.rowcount > 0
    
    def is_in_maintenance_window(self, now_dt: Optional[datetime] = None) -> bool:
        """Check if currently in a maintenance window (supports overnight wrap-around)."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        now = now_dt or datetime.now()
        current_time = now.strftime('%H:%M')
        current_day = now.strftime('%A').lower()
        day_aliases = {
            'mon': 'monday',
            'tue': 'tuesday',
            'wed': 'wednesday',
            'thu': 'thursday',
            'fri': 'friday',
            'sat': 'saturday',
            'sun': 'sunday',
        }
        
        cursor.execute('''
            SELECT * FROM maintenance_windows
            WHERE enabled = 1 AND (
                (start_time <= end_time AND start_time <= ? AND end_time >= ?)
                OR (start_time > end_time AND (? >= start_time OR ? <= end_time))
            )
        ''', (current_time, current_time, current_time, current_time))
        
        for row in cursor.fetchall():
            window = dict(row)
            if window.get('recurring'):
                raw_days = window.get('days') or '[]'
                try:
                    days = json.loads(raw_days) if isinstance(raw_days, str) else raw_days
                except (ValueError, TypeError):
                    days = []
                if not isinstance(days, list):
                    continue
                normalized_days = [
                    day_aliases.get(d.strip().lower(), d.strip().lower())
                    for d in days
                    if isinstance(d, str)
                ]
                if current_day in normalized_days:
                    return True
            else:
                return True
        
        return False

    def prune_operational_data(self, retention_days: int = 30) -> int:
        """Delete expired operational logs, job logs, alerts, and reports while preserving audit_log."""
        from datetime import timedelta
        retention_days = max(1, int(retention_days))
        cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
        conn = self._get_conn()
        total_deleted = 0
        targets = (
            ("logs", "timestamp"),
            ("job_logs", "timestamp"),
            ("job_timeline", "created_at"),
            ("tape_alerts", "created_at"),
            ("diagnostics_reports", "created_at"),
        )
        for table, col in targets:
            try:
                cur = conn.execute(f"DELETE FROM {table} WHERE {col} < ?", (cutoff,))
                total_deleted += max(0, cur.rowcount or 0)
            except sqlite3.OperationalError:
                continue
        conn.commit()
        return total_deleted
    
    # =========================================================================
    # Catalog Backup (Section J5)
    # =========================================================================
    
    def _ensure_catalog_backup_table(self):
        """Ensure catalog_backups table exists"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS catalog_backups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                path TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                size INTEGER,
                checksum TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        conn.commit()
    
    def add_catalog_backup(self, backup: Dict):
        """Record a catalog backup"""
        self._ensure_catalog_backup_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO catalog_backups (path, timestamp, size, checksum)
            VALUES (?, ?, ?, ?)
        ''', (backup['path'], backup['timestamp'], backup['size'], backup['checksum']))
        conn.commit()
    
    def get_catalog_backups(self, limit: int = 20) -> List[Dict]:
        """Get catalog backup history"""
        self._ensure_catalog_backup_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM catalog_backups ORDER BY created_at DESC LIMIT ?', (limit,))
        return [dict(row) for row in cursor.fetchall()]
    
    # =========================================================================
    # Tape Management (Section J8)
    # =========================================================================
    
    def add_tape(self, barcode: str, slot: int, alias: Optional[str] = None):
        """Add a new tape to inventory, detecting generation from barcode"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        # Parse generation from barcode suffix
        generation = 'Unknown'
        capacity = 2500000000000  # Default to LTO-6
        
        if barcode and len(barcode) >= 2:
            suffix = barcode[-2:].upper()
            gen_map = {
                'L5': ('LTO-5', 1500000000000),
                'L6': ('LTO-6', 2500000000000),
                'L7': ('LTO-7', 6000000000000),
                'M8': ('LTO-8', 12000000000000),
                'L8': ('LTO-8', 12000000000000),
                'L9': ('LTO-9', 18000000000000),
                'LA': ('LTO-10', 36000000000000),
            }
            if suffix in gen_map:
                generation, capacity = gen_map[suffix]
        
        cursor.execute('''
            INSERT INTO tapes (barcode, generation, slot, status, capacity_bytes, used_bytes, alias)
            VALUES (?, ?, ?, 'available', ?, 0, ?)
            ON CONFLICT(barcode) DO UPDATE SET
                slot = COALESCE(excluded.slot, tapes.slot),
                generation = CASE
                    WHEN excluded.generation IS NOT NULL AND excluded.generation != 'Unknown'
                    THEN excluded.generation
                    ELSE tapes.generation
                END,
                alias = COALESCE(excluded.alias, tapes.alias)
        ''', (barcode, generation, slot, capacity, alias))
        conn.commit()
    
    def remove_tape(self, barcode: str):
        """Remove a tape from inventory"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('DELETE FROM tapes WHERE barcode = ?', (barcode,))
        conn.commit()

    def increment_tape_mount_count(self, barcode: str):
        """Increment the mount count and update last_accessed for a tape."""
        conn = self._get_conn()
        conn.execute(
            "UPDATE tapes SET mount_count = COALESCE(mount_count, 0) + 1, last_accessed = ? WHERE barcode = ?",
            (now_utc_iso(), barcode),
        )
        conn.commit()

    def increment_tape_error_count(self, barcode: str):
        """Increment the error count for a tape."""
        conn = self._get_conn()
        conn.execute("UPDATE tapes SET error_count = error_count + 1 WHERE barcode = ?", (barcode,))
        conn.commit()

    def update_tape_trust_status(self, barcode: str, status: str):
        """Update the trust status of a tape."""
        conn = self._get_conn()
        conn.execute("UPDATE tapes SET trust_status = ? WHERE barcode = ?", (status, barcode))
        conn.commit()
    
    def update_tape_slot(self, barcode: str, slot: int):
        """Update tape slot number"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('UPDATE tapes SET slot = ? WHERE barcode = ?', (slot, barcode))
        conn.commit()

    def update_tape_alias(self, barcode: str, alias: Optional[str]):
        """Update the user-facing alias for a tape."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('UPDATE tapes SET alias = ? WHERE barcode = ?', (alias, barcode))
        conn.commit()
    
    def get_available_tapes(self) -> List[Dict]:
        """Get available tapes for backup"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM tapes 
            WHERE status = 'available' 
            AND barcode NOT LIKE '%CLN%' 
            AND barcode NOT LIKE '%CU%'
            ORDER BY used_bytes ASC
        ''')
        from backend.utils.validation import is_cleaning_media
        return [dict(row) for row in cursor.fetchall() if not is_cleaning_media(dict(row))]
    
    def get_tapes_below_threshold(self, percent_free: int) -> List[Dict]:
        """Get tapes with less than X% free space"""
        conn = self._get_conn()
        cursor = conn.cursor()
        threshold = (100 - percent_free) / 100.0
        cursor.execute('''
            SELECT * FROM tapes 
            WHERE CAST(used_bytes AS REAL) / CAST(capacity_bytes AS REAL) > ?
            AND barcode NOT LIKE '%CLN%'
        ''', (threshold,))
        from backend.utils.validation import is_cleaning_media
        return [dict(row) for row in cursor.fetchall() if not is_cleaning_media(dict(row))]
    
    # =========================================================================
    # Job Timeline (Section K1.3)
    # =========================================================================
    
    def _ensure_timeline_table(self):
        """Ensure job_timeline table exists"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS job_timeline (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id INTEGER NOT NULL,
                step TEXT NOT NULL,
                status TEXT NOT NULL,
                message TEXT,
                started_at TIMESTAMP,
                completed_at TIMESTAMP,
                FOREIGN KEY (job_id) REFERENCES jobs(id)
            )
        ''')
        conn.commit()
    
    def add_timeline_event(self, job_id: int, step: str, status: str, message: str = None):
        """Add a timeline event for a job"""
        self._ensure_timeline_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO job_timeline (job_id, step, status, message, started_at)
            VALUES (?, ?, ?, ?, ?)
        ''', (job_id, step, status, message, now_utc_iso()))
        conn.commit()
    
    def complete_timeline_event(self, job_id: int, step: str, status: str, message: str = None):
        """Mark a timeline event as complete"""
        self._ensure_timeline_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE job_timeline 
            SET status = ?, message = ?, completed_at = ?
            WHERE job_id = ? AND step = ? AND completed_at IS NULL
        ''', (status, message, now_utc_iso(), job_id, step))
        conn.commit()
    
    def get_job_timeline(self, job_id: int) -> List[Dict]:
        """Get timeline for a job"""
        self._ensure_timeline_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM job_timeline 
            WHERE job_id = ? 
            ORDER BY started_at ASC
        ''', (job_id,))
        return [dict(row) for row in cursor.fetchall()]
    
    # =========================================================================
    # Last Completed Job (Section K1)
    # =========================================================================
    
    def get_last_completed_job(self) -> Optional[Dict]:
        """Get the most recently completed job"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM jobs 
            WHERE status = 'completed' 
            ORDER BY completed_at DESC 
            LIMIT 1
        ''')
        row = cursor.fetchone()
        return dict(row) if row else None

    def get_last_job_by_types(self, job_types: List[str]) -> Optional[Dict]:
        """Get the most recent job matching any of the provided job types."""
        if not job_types:
            return None
        conn = self._get_conn()
        cursor = conn.cursor()
        placeholders = ", ".join("?" for _ in job_types)
        cursor.execute(
            f'''
            SELECT * FROM jobs
            WHERE job_type IN ({placeholders})
            ORDER BY created_at DESC
            LIMIT 1
            ''',
            list(job_types),
        )
        row = cursor.fetchone()
        if not row:
            return None
        job = dict(row)
        if job.get("tapes"):
            try:
                job["tapes"] = json.loads(job["tapes"])
            except Exception:
                job["tapes"] = []
        return job
    
    # Note: get_files_on_tape is defined earlier in the file (line ~537)
    
    # =========================================================================
    # Autopilot System
    # =========================================================================
    
    def _ensure_autopilot_tables(self):
        """Ensure all autopilot tables exist"""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        # Autopilot state table (for retry tracking, etc.)
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS autopilot_state (
                key TEXT PRIMARY KEY,
                value TEXT,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        # Autopilot alerts table
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS autopilot_alerts (
                id TEXT PRIMARY KEY,
                level TEXT NOT NULL,
                message TEXT NOT NULL,
                job_id INTEGER,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                acknowledged BOOLEAN DEFAULT 0,
                acknowledged_at TIMESTAMP,
                acknowledged_by TEXT
            )
        ''')
        
        # Autopilot actions log
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS autopilot_actions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action_type TEXT NOT NULL,
                target TEXT,
                status TEXT NOT NULL,
                message TEXT,
                correlation_id TEXT,
                timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        conn.commit()
    
    def get_autopilot_state(self, key: str, default=None):
        """Get autopilot state value"""
        self._ensure_autopilot_tables()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT value FROM autopilot_state WHERE key = ?', (key,))
        row = cursor.fetchone()
        if row:
            try:
                return json.loads(row['value'])
            except (TypeError, ValueError, json.JSONDecodeError):
                return row['value']
        return default
    
    def set_autopilot_state(self, key: str, value):
        """Set autopilot state value"""
        self._ensure_autopilot_tables()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO autopilot_state (key, value, updated_at)
            VALUES (?, ?, ?)
        ''', (key, json.dumps(value), now_utc_iso()))
        conn.commit()
    
    def add_autopilot_alert(self, alert: Dict):
        """Add an autopilot alert"""
        self._ensure_autopilot_tables()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO autopilot_alerts (id, level, message, job_id, timestamp, acknowledged)
            VALUES (?, ?, ?, ?, ?, 0)
        ''', (
            alert['id'],
            alert['level'],
            alert['message'],
            alert.get('job_id'),
            alert.get('timestamp', now_utc_iso())
        ))
        conn.commit()
    
    def get_autopilot_alerts(self, acknowledged: bool = False, level: str = None, limit: int = 50) -> List[Dict]:
        """Get autopilot alerts"""
        self._ensure_autopilot_tables()
        conn = self._get_conn()
        cursor = conn.cursor()
        
        sql = 'SELECT * FROM autopilot_alerts WHERE acknowledged = ?'
        params = [1 if acknowledged else 0]
        
        if level:
            sql += ' AND level = ?'
            params.append(level)
        
        sql += ' ORDER BY timestamp DESC LIMIT ?'
        params.append(limit)
        
        cursor.execute(sql, params)
        return [dict(row) for row in cursor.fetchall()]
    
    def acknowledge_autopilot_alert(self, alert_id: str, acknowledged_by: str = 'operator'):
        """Acknowledge an alert"""
        self._ensure_autopilot_tables()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE autopilot_alerts 
            SET acknowledged = 1, acknowledged_at = ?, acknowledged_by = ?
            WHERE id = ?
        ''', (now_utc_iso(), acknowledged_by, alert_id))
        conn.commit()
    
    def add_autopilot_action(self, action_type: str, target: str, status: str, 
                             message: str = None, correlation_id: str = None):
        """Log an autopilot action"""
        self._ensure_autopilot_tables()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO autopilot_actions (action_type, target, status, message, correlation_id)
            VALUES (?, ?, ?, ?, ?)
        ''', (action_type, target, status, message, correlation_id))
        conn.commit()
    
    def get_recent_autopilot_actions(self, limit: int = 50) -> List[Dict]:
        """Get recent autopilot actions"""
        self._ensure_autopilot_tables()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT * FROM autopilot_actions 
            ORDER BY timestamp DESC 
            LIMIT ?
        ''', (limit,))
        return [dict(row) for row in cursor.fetchall()]
    
    def get_jobs_by_status(self, status: str) -> List[Dict]:
        """Get jobs by status"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM jobs WHERE status = ? ORDER BY created_at DESC', (status,))
        return [dict(row) for row in cursor.fetchall()]
    
    def update_job_status(self, job_id: int, status: str, message: str = None, error: str = None, metadata: Dict = None):
        """Update job status with timestamps and optional message/error."""
        conn = self._get_conn()
        cursor = conn.cursor()

        fields = ['status = ?', 'updated_at = ?']
        values = [status, now_utc_iso()]

        effective_msg = message if message is not None else error
        if effective_msg:
            fields.append('status_message = ?')
            values.append(effective_msg)

        if error or (message and status in ('error', 'failed', 'completed_with_errors')):
            fields.append('error = ?')
            values.append(error or message)

        if metadata is not None:
            if isinstance(metadata, dict):
                fields.append('metadata = ?')
                values.append(json.dumps(metadata))
                if 'files_checked' in metadata:
                    fields.append('total_files = ?')
                    values.append(metadata['files_checked'])
                if 'files_verified' in metadata:
                    fields.append('files_written = ?')
                    values.append(metadata['files_verified'])
                if 'bytes_checked' in metadata:
                    fields.append('bytes_written = ?')
                    values.append(metadata['bytes_checked'])
                    fields.append('total_size = ?')
                    values.append(metadata['bytes_checked'])
            else:
                fields.append('metadata = ?')
                values.append(json.dumps(metadata))

        timestamp_field = None
        if status == 'running':
            timestamp_field = 'started_at'
        elif status in ('completed', 'completed_with_errors', 'error', 'failed', 'cancelled'):
            timestamp_field = 'completed_at'

        if timestamp_field:
            fields.append(f'{timestamp_field} = ?')
            values.append(now_utc_iso())

        values.append(job_id)
        sql = f"UPDATE jobs SET {', '.join(fields)} WHERE id = ?"
        cursor.execute(sql, values)
        conn.commit()
    
    def set_setting(self, key: str, value):
        """Set a system setting"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO settings (key, value)
            VALUES (?, ?)
        ''', (key, json.dumps(value) if not isinstance(value, str) else value))
        conn.commit()
    
    # Note: get_setting is defined earlier in the file (line ~852)
    
    # =========================================================================
    # Credential Storage
    # =========================================================================
    
    def _ensure_credentials_table(self):
        """Ensure credentials table exists"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS credentials (
                name TEXT PRIMARY KEY,
                username TEXT,
                password_encrypted TEXT,
                smb_path TEXT,
                display_name TEXT,
                domain TEXT,
                type TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        cursor.execute('PRAGMA table_info(credentials)')
        existing_columns = {row['name'] for row in cursor.fetchall()}
        if 'display_name' not in existing_columns:
            cursor.execute('ALTER TABLE credentials ADD COLUMN display_name TEXT')
        if 'domain' not in existing_columns:
            cursor.execute('ALTER TABLE credentials ADD COLUMN domain TEXT')
        if 'type' not in existing_columns:
            cursor.execute('ALTER TABLE credentials ADD COLUMN type TEXT')
        conn.commit()
    
    def store_credential(self, credential: Dict):
        """Store or update a credential"""
        self._ensure_credentials_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO credentials (
                name,
                username,
                password_encrypted,
                smb_path,
                display_name,
                domain,
                type,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            credential['name'],
            credential.get('username', ''),
            credential.get('password_encrypted', ''),
            credential.get('smb_path', ''),
            credential.get('display_name', ''),
            credential.get('domain', ''),
            credential.get('type', ''),
            now_utc_iso()
        ))
        conn.commit()
    
    def get_credential(self, name: str) -> Optional[Dict]:
        """Get a credential by name"""
        self._ensure_credentials_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM credentials WHERE name = ?', (name,))
        row = cursor.fetchone()
        return dict(row) if row else None
    
    def list_credentials(self) -> List[Dict]:
        """List all credentials"""
        self._ensure_credentials_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM credentials ORDER BY name')
        return [dict(row) for row in cursor.fetchall()]
    
    def delete_credential(self, name: str):
        """Delete a credential"""
        self._ensure_credentials_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('DELETE FROM credentials WHERE name = ?', (name,))
        conn.commit()

    # =========================================================================
    # Source Storage
    # =========================================================================

    def store_source(self, source: Dict):
        """Store or update a source."""
        self._ensure_sources_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO sources (
                id,
                source_type,
                source_path,
                display_name,
                username,
                password_encrypted,
                domain,
                rsync_user,
                rsync_host,
                rsync_port,
                rsync_key_ref,
                nfs_server,
                nfs_export,
                s3_bucket,
                s3_region,
                config_encrypted,
                include_patterns,
                exclude_patterns,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            source['id'],
            source.get('source_type', ''),
            source.get('source_path', ''),
            source.get('display_name', ''),
            source.get('username', ''),
            source.get('password_encrypted', ''),
            source.get('domain', ''),
            source.get('rsync_user') or source.get('username', ''),
            source.get('rsync_host') or source.get('host', ''),
            source.get('rsync_port') if source.get('rsync_port') is not None else source.get('port'),
            source.get('rsync_key_ref', ''),
            source.get('nfs_server', ''),
            source.get('nfs_export', ''),
            source.get('s3_bucket', ''),
            source.get('s3_region', ''),
            source.get('config_encrypted', ''),
            json.dumps(source['include_patterns']) if isinstance(source.get('include_patterns'), list) else source.get('include_patterns'),
            json.dumps(source['exclude_patterns']) if isinstance(source.get('exclude_patterns'), list) else source.get('exclude_patterns'),
            now_utc_iso(),
        ))
        conn.commit()

    def upsert_ssh_host_key(self, host: str, port: int, key_type: str, fingerprint: str, public_key: str) -> int:
        self._ensure_sources_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        now = now_utc_iso()
        cursor.execute('''
            INSERT INTO ssh_known_hosts (host, port, key_type, fingerprint, public_key, verified, created_at)
            VALUES (?, ?, ?, ?, ?, 0, ?)
            ON CONFLICT(host, port, key_type) DO UPDATE SET
                fingerprint = excluded.fingerprint,
                public_key = excluded.public_key,
                verified = CASE WHEN ssh_known_hosts.fingerprint = excluded.fingerprint THEN ssh_known_hosts.verified ELSE 0 END,
                verified_by = CASE WHEN ssh_known_hosts.fingerprint = excluded.fingerprint THEN ssh_known_hosts.verified_by ELSE NULL END,
                verified_at = CASE WHEN ssh_known_hosts.fingerprint = excluded.fingerprint THEN ssh_known_hosts.verified_at ELSE NULL END
        ''', (host, int(port), key_type, fingerprint, public_key, now))
        conn.commit()
        cursor.execute('SELECT id FROM ssh_known_hosts WHERE host = ? AND port = ? AND key_type = ?', (host, int(port), key_type))
        row = cursor.fetchone()
        return int(row['id'])

    def list_ssh_host_keys(self, host: Optional[str] = None, port: Optional[int] = None) -> List[Dict]:
        self._ensure_sources_table()
        conn = self._get_conn()
        if host is not None and port is not None:
            rows = conn.execute('SELECT * FROM ssh_known_hosts WHERE host = ? AND port = ? ORDER BY host, port, key_type', (host, int(port))).fetchall()
        elif host is not None:
            rows = conn.execute('SELECT * FROM ssh_known_hosts WHERE host = ? ORDER BY host, port, key_type', (host,)).fetchall()
        else:
            rows = conn.execute('SELECT * FROM ssh_known_hosts ORDER BY host, port, key_type').fetchall()
        return [dict(r) for r in rows]

    def get_verified_ssh_host_keys(self, host: str, port: int) -> List[Dict]:
        self._ensure_sources_table()
        conn = self._get_conn()
        rows = conn.execute(
            'SELECT * FROM ssh_known_hosts WHERE host = ? AND port = ? AND verified = 1 ORDER BY key_type',
            (host, int(port)),
        ).fetchall()
        return [dict(r) for r in rows]

    def verify_ssh_host_key(self, key_id: int, verified_by: str) -> bool:
        self._ensure_sources_table()
        conn = self._get_conn()
        cur = conn.execute(
            'UPDATE ssh_known_hosts SET verified = 1, verified_by = ?, verified_at = ? WHERE id = ?',
            (verified_by, now_utc_iso(), int(key_id)),
        )
        conn.commit()
        return cur.rowcount > 0

    def delete_ssh_host_key(self, key_id: int) -> bool:
        self._ensure_sources_table()
        conn = self._get_conn()
        cur = conn.execute('DELETE FROM ssh_known_hosts WHERE id = ?', (int(key_id),))
        conn.commit()
        return cur.rowcount > 0

    def update_tape_vault(self, barcode: str, location: str, vault_container: Optional[str] = None) -> bool:
        conn = self._get_conn()
        cur = conn.execute(
            'UPDATE tapes SET location = ?, vault_container = ? WHERE barcode = ?',
            (location, vault_container, barcode),
        )
        conn.commit()
        return cur.rowcount > 0

    def update_tape_pool(self, barcode: str, media_pool: str, retention_expires_at: Optional[str] = None) -> bool:
        conn = self._get_conn()
        cur = conn.execute(
            'UPDATE tapes SET media_pool = ?, retention_expires_at = COALESCE(?, retention_expires_at) WHERE barcode = ?',
            (media_pool, retention_expires_at, barcode),
        )
        conn.commit()
        return cur.rowcount > 0

    def record_tape_telemetry(
        self,
        barcode: str,
        drive_index: Optional[int] = None,
        load_count: Optional[int] = None,
        bytes_written: Optional[int] = None,
        soft_errors: int = 0,
        hard_errors: int = 0,
        tape_alert_count: int = 0,
        source: str = 'poll',
    ) -> int:
        self._ensure_sources_table()
        conn = self._get_conn()
        cur = conn.execute(
            '''
            INSERT INTO tape_telemetry_samples
                (barcode, drive_index, load_count, bytes_written, soft_errors, hard_errors, tape_alert_count, source, recorded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (barcode, drive_index, load_count, bytes_written, int(soft_errors or 0), int(hard_errors or 0), int(tape_alert_count or 0), source, now_utc_iso()),
        )
        conn.commit()
        return int(cur.lastrowid)

    def get_tape_telemetry(self, barcode: str, limit: int = 50) -> List[Dict]:
        self._ensure_sources_table()
        conn = self._get_conn()
        rows = conn.execute(
            'SELECT * FROM tape_telemetry_samples WHERE barcode = ? ORDER BY recorded_at DESC, id DESC LIMIT ?',
            (barcode, max(1, min(int(limit), 500))),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_source(self, source_id: str) -> Optional[Dict]:
        """Get a source by id."""
        self._ensure_sources_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM sources WHERE id = ?', (source_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

    def list_sources(self) -> List[Dict]:
        """List all sources."""
        self._ensure_sources_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM sources ORDER BY id')
        return [dict(row) for row in cursor.fetchall()]

    def delete_source(self, source_id: str):
        """Delete a source."""
        self._ensure_sources_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('DELETE FROM sources WHERE id = ?', (source_id,))
        conn.commit()
    
    # =========================================================================
    # Job Checkpoints
    # =========================================================================
    
    def _ensure_checkpoints_table(self):
        """Ensure checkpoints table exists"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            CREATE TABLE IF NOT EXISTS job_checkpoints (
                job_id INTEGER PRIMARY KEY,
                timestamp TIMESTAMP,
                last_file_index INTEGER,
                last_file_path TEXT,
                files_completed INTEGER,
                bytes_written INTEGER,
                current_tape TEXT,
                tape_position INTEGER,
                state TEXT,
                FOREIGN KEY (job_id) REFERENCES jobs(id)
            )
        ''')
        conn.commit()
    
    def save_job_checkpoint(self, job_id: int, checkpoint: Dict):
        """Save or update a job checkpoint"""
        self._ensure_checkpoints_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT OR REPLACE INTO job_checkpoints 
            (job_id, timestamp, last_file_index, last_file_path, files_completed, 
             bytes_written, current_tape, tape_position, state)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            job_id,
            checkpoint.get('timestamp'),
            checkpoint.get('last_file_index', 0),
            checkpoint.get('last_file_path', ''),
            checkpoint.get('files_completed', 0),
            checkpoint.get('bytes_written', 0),
            checkpoint.get('current_tape', ''),
            checkpoint.get('tape_position', 0),
            checkpoint.get('state', '{}')
        ))
        conn.commit()
    
    def get_job_checkpoint(self, job_id: int) -> Optional[Dict]:
        """Get checkpoint for a job"""
        self._ensure_checkpoints_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM job_checkpoints WHERE job_id = ?', (job_id,))
        row = cursor.fetchone()
        return dict(row) if row else None
    
    def clear_job_checkpoint(self, job_id: int):
        """Clear checkpoint after job completes"""
        self._ensure_checkpoints_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('DELETE FROM job_checkpoints WHERE job_id = ?', (job_id,))
        conn.commit()
    
    def get_interrupted_jobs(self) -> List[Dict]:
        """Get jobs that were interrupted and have checkpoints"""
        self._ensure_checkpoints_table()
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT j.*, c.files_completed, c.bytes_written, c.timestamp as checkpoint_time
            FROM jobs j
            INNER JOIN job_checkpoints c ON j.id = c.job_id
            WHERE j.status IN ('interrupted', 'paused', 'error')
            ORDER BY j.created_at DESC
        ''')
        return [dict(row) for row in cursor.fetchall()]
    
    # Note: get_job is defined earlier in the file (line ~315)
    
    # =========================================================================
    # Tape Quick Access (consolidated)
    # =========================================================================
    
    def get_tape(self, barcode: str) -> Optional[Dict]:
        """Get a single tape by barcode"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM tapes WHERE barcode = ?', (barcode,))
        row = cursor.fetchone()
        return dict(row) if row else None
    
    # =========================================================================
    # Configuration Export Support
    # =========================================================================
    
    # Note: get_settings is defined earlier in the file (line ~835)
    # Note: get_schedules is defined earlier in the file (line ~768)
    # Note: create_schedule is defined earlier in the file (line ~734)
    
    def get_tape_aliases(self) -> Dict:
        """Get tape aliases (barcode -> alias mapping)"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT barcode, alias FROM tapes WHERE alias IS NOT NULL')
        aliases = {}
        for row in cursor.fetchall():
            aliases[row['barcode']] = row['alias']
        return aliases
    
    # Note: get_active_jobs is defined earlier in the file (line ~349)
    
    def get_schedule(self, schedule_id: int) -> Optional[Dict]:
        """Get a single schedule by ID"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM schedules WHERE id = ?', (schedule_id,))
        row = cursor.fetchone()
        if not row:
            return None
        schedule = dict(row)
        schedule['tapes'] = json.loads(schedule['tapes']) if schedule['tapes'] else []
        if schedule.get('source_config'):
            try:
                schedule['source_config'] = json.loads(schedule['source_config'])
            except (TypeError, ValueError, json.JSONDecodeError):
                schedule['source_config'] = {}
        return schedule

    def add_schedule(self, schedule: Dict) -> int:
        """Insert a schedule record from a dict (used for imports)."""
        conn = self._get_conn()
        cursor = conn.cursor()

        source_config = schedule.get('source_config')
        if isinstance(source_config, str):
            try:
                source_config = json.loads(source_config)
            except (TypeError, ValueError, json.JSONDecodeError):
                source_config = {}

        smb_path = ''
        if isinstance(source_config, dict):
            smb_path = source_config.get('source_path') or ''
        elif schedule.get('smb_path'):
            smb_path = schedule.get('smb_path')

        cursor.execute('''
            INSERT INTO schedules 
            (name, smb_path, credential_name, cron, tapes, verify, compression, duplicate, enabled, source_config, last_run, created_at, backup_mode, source_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            schedule.get('name'),
            smb_path,
            None,
            schedule.get('cron', ''),
            json.dumps(schedule.get('tapes', [])),
            schedule.get('verify', True),
            schedule.get('compression', 'zstd'),
            schedule.get('duplicate', False),
            schedule.get('enabled', True),
            json.dumps(source_config or {}),
            schedule.get('last_run'),
            schedule.get('created_at'),
            schedule.get('backup_mode', 'full'),
            schedule.get('source_id'),
        ))
        conn.commit()
        return cursor.lastrowid
    
    def update_schedule_enabled(self, schedule_id: int, enabled: bool):
        """Enable or disable a schedule"""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            'UPDATE schedules SET enabled = ? WHERE id = ?',
            (enabled, schedule_id)
        )
        conn.commit()

    def delete_schedule(self, schedule_id: int):
        """Delete a backup schedule."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('DELETE FROM schedules WHERE id = ?', (schedule_id,))
        conn.commit()

    def update_schedule(self, schedule_id: int, **kwargs) -> bool:
        """Update a backup schedule."""
        if not kwargs:
            return False
            
        fields = []
        values = []
        valid_fields = (
            'name', 'cron', 'tapes', 'verify', 'compression', 
            'duplicate', 'drive', 'backup_mode', 'enabled', 
            'source_id', 'source_config', 'job_type', 'schedule_type',
            'archival_policy', 'confirm_archive_delete', 'bandwidth_limit_mibps',
            'library_id',
        )
        
        for key, value in kwargs.items():
            if key in valid_fields:
                fields.append(f"{key} = ?")
                if key in ('tapes', 'source_config'):
                    values.append(json.dumps(value))
                else:
                    values.append(value)
        
        if not fields:
            return False
            
        values.append(schedule_id)
        sql = f"UPDATE schedules SET {', '.join(fields)} WHERE id = ?"
        
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(sql, tuple(values))
        conn.commit()
        return cursor.rowcount > 0

    # =========================================================================
    # Backup Set/Snapshot Tracking
    # =========================================================================

    def get_backup_set(self, backup_set_id: str) -> Optional[Dict]:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM backup_sets WHERE id = ?', (backup_set_id,))
        row = cursor.fetchone()
        if not row:
            return None
        result = dict(row)
        if result.get('sources'):
            try:
                result['sources'] = json.loads(result['sources'])
            except Exception:
                result['sources'] = []
        return result

    def add_backup_set(self, backup_set_id: str, sources: List[str]) -> None:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            'INSERT OR IGNORE INTO backup_sets (id, sources) VALUES (?, ?)',
            (backup_set_id, json.dumps(sources))
        )
        conn.commit()

    def add_backup_snapshot(
        self,
        backup_set_id: str,
        job_id: int,
        manifest_path: str,
        total_files: int,
        total_bytes: int,
        tape_map: Dict,
    ) -> int:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO backup_snapshots
            (backup_set_id, job_id, manifest_path, total_files, total_bytes, tape_map)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (
            backup_set_id,
            job_id,
            manifest_path,
            total_files,
            total_bytes,
            json.dumps(tape_map or {})
        ))
        conn.commit()
        return cursor.lastrowid

    def get_latest_backup_snapshot(self, backup_set_id: str) -> Optional[Dict]:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            '''
            SELECT * FROM backup_snapshots
            WHERE backup_set_id = ?
            ORDER BY created_at DESC, id DESC
            LIMIT 1
            ''',
            (backup_set_id,)
        )
        row = cursor.fetchone()
        if not row:
            return None
        result = dict(row)
        if result.get('tape_map'):
            try:
                result['tape_map'] = json.loads(result['tape_map'])
            except Exception:
                result['tape_map'] = {}
        return result

    def get_backup_sets(self) -> List[Dict]:
        """List all unique backup sets."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM backup_sets ORDER BY id ASC')
        rows = cursor.fetchall()
        sets = []
        for row in rows:
            d = dict(row)
            if d.get('sources'):
                try:
                    d['sources'] = json.loads(d['sources'])
                except Exception:
                    d['sources'] = []
            sets.append(d)
        return sets

    def get_backup_snapshots(self, backup_set_id: str) -> List[Dict]:
        """Get all snapshots for a backup set."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            '''
            SELECT * FROM backup_snapshots
            WHERE backup_set_id = ?
            ORDER BY created_at DESC
            ''',
            (backup_set_id,)
        )
        rows = cursor.fetchall()
        snapshots = []
        for row in rows:
            d = dict(row)
            if d.get('tape_map'):
                try:
                    d['tape_map'] = json.loads(d['tape_map'])
                except Exception:
                    d['tape_map'] = {}
            snapshots.append(d)
        return snapshots

    def get_backup_snapshot(self, snapshot_id: int) -> Optional[Dict]:
        """Get a specific snapshot by ID."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM backup_snapshots WHERE id = ?', (snapshot_id,))
        row = cursor.fetchone()
        if not row:
            return None
        result = dict(row)
        if result.get('tape_map'):
            try:
                result['tape_map'] = json.loads(result['tape_map'])
            except Exception:
                result['tape_map'] = {}
        return result

    def get_checksum_catalog(self) -> Dict[str, List[str]]:
        """Return mapping of checksum -> list of tape barcodes."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT checksum, tape_barcode
            FROM archived_files
            WHERE checksum IS NOT NULL AND checksum != ''
        ''')
        catalog: Dict[str, List[str]] = {}
        for row in cursor.fetchall():
            checksum = row['checksum']
            catalog.setdefault(checksum, []).append(row['tape_barcode'])
        return catalog

    def get_archived_files_for_job(self, job_id: int) -> List[Dict]:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            SELECT id, job_id, file_path, file_path_on_tape, file_size, file_mtime, checksum,
                   checksum_algorithm, checksum_xxhash64,
                   tape_barcode, tape_position, is_encrypted, compression, encryption_algorithm,
                   file_mode, catalog_run, backup_set_id,
                   bundle_path, bundle_member_offset, bundle_member_length, hardware_key_id
            FROM archived_files
            WHERE job_id = ?
            ORDER BY file_path
        ''', (job_id,))
        return [dict(row) for row in cursor.fetchall()]

    def get_latest_diagnostics_report(self) -> Optional[Dict]:
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            'SELECT * FROM diagnostics_reports ORDER BY COALESCE(created_at, timestamp) DESC, id DESC LIMIT 1'
        )
        row = cursor.fetchone()
        return dict(row) if row else None

    # =========================================================================
    # Verification Reports
    # =========================================================================

    def add_verification_report(self, report: Dict) -> int:
        """Add a verification report."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            INSERT INTO verification_reports 
            (job_id, tape_barcode, files_checked, files_verified, files_unverified, files_missing,
             files_failed, bytes_checked, duration_seconds, failure_details, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ''', (
            report.get('job_id'),
            report.get('tape_barcode'),
            report.get('files_checked', 0),
            report.get('files_verified', 0),
            report.get('files_unverified', 0),
            report.get('files_missing', 0),
            report.get('files_failed', 0),
            report.get('bytes_checked', 0),
            report.get('duration_seconds', 0),
            json.dumps(report.get('failure_details', [])),
            datetime.now(timezone.utc).isoformat()
        ))
        
        report_id = cursor.lastrowid
        conn.commit()
        return report_id

    def get_verification_reports(self, limit: int = 50) -> List[Dict]:
        """Get recent verification reports."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT * FROM verification_reports
            ORDER BY created_at DESC
            LIMIT ?
        ''', (limit,))
        
        reports = []
        for row in cursor.fetchall():
            r = dict(row)
            if r.get('failure_details'):
                try:
                    r['failure_details'] = json.loads(r['failure_details'])
                except:
                    r['failure_details'] = []
            reports.append(r)
        return reports

    def get_verification_report(self, report_id: int) -> Optional[Dict]:
        """Get a specific verification report."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('SELECT * FROM verification_reports WHERE id = ?', (report_id,))
        row = cursor.fetchone()
        
        if row:
            r = dict(row)
            if r.get('failure_details'):
                try:
                    r['failure_details'] = json.loads(r['failure_details'])
                except:
                    r['failure_details'] = []
            return r
        return None

    # =========================================================================
    # User Preferences
    # =========================================================================

    def get_user_preference(self, user_id: str, key: str) -> Optional[str]:
        """Get a specific user preference."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT preference_value FROM user_preferences
            WHERE user_id = ? AND preference_key = ?
        ''', (user_id, key))
        
        row = cursor.fetchone()
        return row['preference_value'] if row else None

    def set_user_preference(self, user_id: str, key: str, value: str):
        """Set a user preference (upsert)."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            INSERT INTO user_preferences (user_id, preference_key, preference_value, updated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id, preference_key) DO UPDATE SET
                preference_value = excluded.preference_value,
                updated_at = excluded.updated_at
        ''', (user_id, key, value, datetime.now(timezone.utc).isoformat()))
        
        conn.commit()

    # =========================================================================
    # Webhook Management
    # =========================================================================

    def add_webhook(self, url: str, name: str = None, event_types: List[str] = None, secret: str = None) -> int:
        """Add a new webhook configuration with encrypted signing secret."""
        from backend.utils.encryption import encrypt_secret
        conn = self._get_conn()
        cursor = conn.cursor()
        
        events_str = ",".join(event_types) if event_types else "*"
        stored_secret = encrypt_secret(secret) if secret else secret
        
        cursor.execute('''
            INSERT INTO webhooks (url, name, event_types, secret)
            VALUES (?, ?, ?, ?)
        ''', (url, name, events_str, stored_secret))
        
        webhook_id = cursor.lastrowid
        conn.commit()
        return webhook_id

    def get_webhooks(self, active_only: bool = False) -> List[Dict]:
        """Retrieve all defined webhooks."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        query = "SELECT * FROM webhooks"
        if active_only:
            query += " WHERE is_active = 1"
            
        cursor.execute(query)
        results = []
        for row in cursor.fetchall():
            d = dict(row)
            if d['event_types'] == '*':
                d['event_types'] = [] # All events
            else:
                d['event_types'] = d['event_types'].split(',')
            results.append(d)
        return results

    def delete_webhook(self, webhook_id: int) -> bool:
        """Remove a webhook configuration."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute("DELETE FROM webhooks WHERE id = ?", (webhook_id,))
        conn.commit()
        return cursor.rowcount > 0

    _ALLOWED_WEBHOOK_UPDATE_FIELDS = frozenset({
        'url', 'name', 'event_types', 'secret', 'is_active',
    })

    def update_webhook(self, webhook_id: int, updates: Dict) -> bool:
        """Update an existing webhook."""
        from backend.utils.encryption import encrypt_secret
        if not isinstance(updates, dict) or not updates:
            return False
        invalid_keys = [k for k in updates.keys() if k not in self._ALLOWED_WEBHOOK_UPDATE_FIELDS]
        if invalid_keys:
            raise ValueError(f"Unsupported webhook field(s): {', '.join(str(k) for k in invalid_keys)}")

        conn = self._get_conn()
        cursor = conn.cursor()

        fields = []
        values = []
        for k, v in updates.items():
            if k == 'event_types' and isinstance(v, list):
                v = ",".join(v)
            elif k == 'secret' and v:
                v = encrypt_secret(v)
            fields.append(f"{k} = ?")
            values.append(v)

        if not fields:
            return False

        values.append(webhook_id)
        cursor.execute(f"UPDATE webhooks SET {', '.join(fields)} WHERE id = ?", tuple(values))
        conn.commit()
        return cursor.rowcount > 0

    def get_all_user_preferences(self, user_id: str) -> Dict[str, str]:
        """Get all preferences for a user as a dictionary."""
        conn = self._get_conn()
        cursor = conn.cursor()
        
        cursor.execute('''
            SELECT preference_key, preference_value
            FROM user_preferences
            WHERE user_id = ?
        ''', (user_id,))
        
        return {row['preference_key']: row['preference_value'] for row in cursor.fetchall()}
    # =========================================================================
    # Diagnostics Reports
    # =========================================================================

    def add_diagnostics_report(
        self,
        status: Optional[str] = None,
        json_path: Optional[str] = None,
        text_path: Optional[str] = None,
        summary: Optional[str] = None,
        job_id: Optional[int] = None,
        report_json_path: Optional[str] = None,
        report_text_path: Optional[str] = None,
    ) -> int:
        """Add a new diagnostic report entry."""
        resolved_json = report_json_path if report_json_path is not None else json_path
        resolved_text = report_text_path if report_text_path is not None else text_path
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO diagnostics_reports
            (job_id, status, overall_status, report_json_path, report_text_path, summary)
            VALUES (?, ?, ?, ?, ?, ?)
        ''', (job_id, status, status, resolved_json, resolved_text, summary))
        conn.commit()
        return cursor.lastrowid

    def get_diagnostics_reports(self, limit: int = 20) -> List[Dict]:
        """Get list of historical diagnostic reports."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute(
            'SELECT * FROM diagnostics_reports ORDER BY COALESCE(created_at, timestamp) DESC, id DESC LIMIT ?',
            (limit,),
        )
        return [dict(row) for row in cursor.fetchall()]

    def get_diagnostics_report(self, report_id: int) -> Optional[Dict]:
        """Get a specific diagnostic report."""
        conn = self._get_conn()
        cursor = conn.cursor()
        cursor.execute('SELECT * FROM diagnostics_reports WHERE id = ?', (report_id,))
        row = cursor.fetchone()
        return dict(row) if row else None

    # =========================================================================
    # Catalog Relational Integrity Audit & Safe Repair
    # =========================================================================

    def audit_catalog_integrity(self) -> Dict:
        """Read-only relational and checksum provenance audit of the database."""
        conn = self._get_conn()
        ic_row = conn.execute("PRAGMA integrity_check").fetchone()
        integrity_check = ic_row[0] if ic_row else "unknown"
        fk_rows = [
            {"table": r[0], "rowid": r[1], "parent": r[2], "fkid": r[3]}
            for r in conn.execute("PRAGMA foreign_key_check").fetchall()
        ]

        missing_jobs = []
        misassociated_files = []
        rows = conn.execute(
            """
            SELECT af.id, af.job_id, af.tape_barcode, af.backup_set_id, af.catalog_run,
                   af.source_job_id, j.id AS parent_job_id, j.backup_set_id AS job_set,
                   j.imported_run_id AS job_run
            FROM archived_files af
            LEFT JOIN jobs j ON j.id = af.job_id
            """
        ).fetchall()
        for r in rows:
            if r["parent_job_id"] is None:
                missing_jobs.append({
                    "file_id": r["id"],
                    "job_id": r["job_id"],
                    "tape_barcode": r["tape_barcode"],
                    "backup_set_id": r["backup_set_id"],
                    "catalog_run": r["catalog_run"],
                })
            else:
                set_mismatch = (
                    bool(r["backup_set_id"])
                    and bool(r["job_set"])
                    and r["backup_set_id"] != r["job_set"]
                )
                run_mismatch = (
                    bool(r["catalog_run"])
                    and r["catalog_run"] != r["job_run"]
                )
                if set_mismatch or run_mismatch:
                    misassociated_files.append({
                        "file_id": r["id"],
                        "job_id": r["job_id"],
                        "file_backup_set_id": r["backup_set_id"],
                        "job_backup_set_id": r["job_set"],
                        "catalog_run": r["catalog_run"],
                        "job_run": r["job_run"],
                    })

        missing_tapes = [
            {"file_id": r["id"], "tape_barcode": r["tape_barcode"]}
            for r in conn.execute(
                """
                SELECT af.id, af.tape_barcode
                FROM archived_files af
                LEFT JOIN tapes t ON t.barcode = af.tape_barcode
                WHERE af.tape_barcode IS NOT NULL AND t.barcode IS NULL
                """
            ).fetchall()
        ]

        ok = (
            str(integrity_check).lower() == "ok"
            and len(fk_rows) == 0
            and len(missing_jobs) == 0
            and len(misassociated_files) == 0
            and len(missing_tapes) == 0
        )
        return {
            "ok": ok,
            "integrity_check": integrity_check,
            "foreign_key_violations": fk_rows,
            "foreign_key_violation_count": len(fk_rows),
            "missing_jobs": missing_jobs,
            "misassociated_files": misassociated_files,
            "missing_tapes": missing_tapes,
        }

    def repair_catalog_references(
        self,
        dry_run: bool = True,
        backup_path: Optional[str] = None,
        verified_catalogs: Optional[List[Dict]] = None,
        trusted_public_keys: Optional[List[str]] = None,
    ) -> Dict:
        """
        Safely repair missing parent references or misassociations only when backed
        by trustworthy provenance (verified recovered_catalog_runs / jobs rows or
        cryptographically verified catalog manifests). Rejects conflicting mappings,
        backs up via sqlite3.backup first, and runs inside one FK-enforced transaction.
        """
        from backend.catalog_security import verify_catalog, compute_catalog_hash

        audit_before = self.audit_catalog_integrity()
        unresolved: List[Dict] = []
        conflicts: List[Dict] = []
        repairable_runs: Dict[str, Dict] = {}

        conn = self._get_conn()
        # Index caller-provided verified catalogs by (backup_set_id, run_id)
        verified_by_run: Dict[Tuple[str, str], List[Dict]] = {}
        for raw_cat in (verified_catalogs or []):
            if not isinstance(raw_cat, dict):
                continue
            ok, msg = verify_catalog(raw_cat, trusted_public_keys=trusted_public_keys)
            if not ok:
                conflicts.append({
                    "reason": f"Supplied catalog failed signature verification: {msg}",
                    "tape_barcode": raw_cat.get("tape_barcode"),
                    "backup_set_id": raw_cat.get("backup_set_id"),
                    "run_id": raw_cat.get("run_id"),
                })
                continue
            c_set = str(raw_cat.get("backup_set_id") or "")
            c_run = str(raw_cat.get("run_id") or "")
            if not c_set or not c_run:
                conflicts.append({
                    "reason": "Supplied signed catalog lacks backup_set_id or run_id",
                    "tape_barcode": raw_cat.get("tape_barcode"),
                })
                continue
            verified_by_run.setdefault((c_set, c_run), []).append(raw_cat)

        candidates_by_id: Dict[int, Dict] = {}
        for entry in audit_before["missing_jobs"]:
            candidates_by_id[int(entry["file_id"])] = dict(entry)
        for m in audit_before["misassociated_files"]:
            fid = int(m["file_id"])
            if fid not in candidates_by_id:
                row = conn.execute(
                    "SELECT id, job_id, tape_barcode, backup_set_id, catalog_run, source_job_id, checksum, file_path, file_path_on_tape "
                    "FROM archived_files WHERE id = ?",
                    (fid,),
                ).fetchone()
                candidates_by_id[fid] = {
                    "file_id": fid,
                    "job_id": m["job_id"],
                    "tape_barcode": row["tape_barcode"] if row else None,
                    "backup_set_id": m["file_backup_set_id"],
                    "catalog_run": m["catalog_run"],
                    "source_job_id": row["source_job_id"] if row else None,
                }

        grouped_candidates: Dict[str, List[Dict]] = {}
        for entry in candidates_by_id.values():
            run_id = entry.get("catalog_run")
            set_id = entry.get("backup_set_id")
            if not run_id or not set_id:
                unresolved.append({
                    "file_id": entry["file_id"],
                    "reason": "Missing catalog_run or backup_set_id provenance",
                })
                continue
            grouped_candidates.setdefault(f"{set_id}::{run_id}", []).append(entry)

        def _is_trusted_signer(val: Optional[str]) -> bool:
            s = str(val or "").strip()
            return bool(s) and s not in ("repaired", "unsigned")

        def _is_trusted_fingerprint(val: Optional[str]) -> bool:
            s = str(val or "").strip()
            return bool(s) and not s.startswith("repaired:")

        planned_tapes_set = set()
        for group_key, items in grouped_candidates.items():
            set_id, run_id = group_key.split("::", 1)
            run_rows = conn.execute(
                """
                SELECT local_job_id, signer_key_id, content_fingerprint, source_job_id
                FROM recovered_catalog_runs
                WHERE backup_set_id = ? AND run_id = ?
                """,
                (set_id, run_id),
            ).fetchall()
            job_rows = conn.execute(
                """
                SELECT id, backup_set_id, imported_run_id, imported_signer_key_id, imported_fingerprint, source_job_id
                FROM jobs
                WHERE backup_set_id = ? AND imported_run_id = ?
                """,
                (set_id, run_id),
            ).fetchall()

            distinct_job_ids = {int(r["local_job_id"]) for r in run_rows if r["local_job_id"] is not None} | {
                int(j["id"]) for j in job_rows
            }
            if len(distinct_job_ids) > 1:
                c_entry = {
                    "backup_set_id": set_id,
                    "run_id": run_id,
                    "reason": f"Conflicting parent job mappings detected: {sorted(distinct_job_ids)}",
                    "file_ids": [it["file_id"] for it in items],
                }
                conflicts.append(c_entry)
                unresolved.append(c_entry)
                continue

            trusted_target_job_id: Optional[int] = None
            signer_id_for_create: Optional[str] = None
            fingerprint_for_create: Optional[str] = None
            source_job_id_for_create: Optional[int] = None
            compression_for_create = "none"
            encryption_for_create = "none"

            if run_rows:
                rr = run_rows[0]
                if not (_is_trusted_signer(rr["signer_key_id"]) and _is_trusted_fingerprint(rr["content_fingerprint"])):
                    unresolved.append({
                        "backup_set_id": set_id,
                        "run_id": run_id,
                        "reason": "Existing recovered_catalog_runs row lacks verified signer provenance",
                        "file_ids": [it["file_id"] for it in items],
                    })
                    continue
                parent_job = conn.execute(
                    "SELECT id, backup_set_id, imported_run_id FROM jobs WHERE id = ?",
                    (rr["local_job_id"],),
                ).fetchone()
                if not parent_job or parent_job["backup_set_id"] != set_id or parent_job["imported_run_id"] != run_id:
                    c_entry = {
                        "backup_set_id": set_id,
                        "run_id": run_id,
                        "reason": "recovered_catalog_runs local_job_id disagrees with parent job metadata",
                        "file_ids": [it["file_id"] for it in items],
                    }
                    conflicts.append(c_entry)
                    unresolved.append(c_entry)
                    continue
                trusted_target_job_id = int(parent_job["id"])
            elif job_rows:
                jr = job_rows[0]
                if not (_is_trusted_signer(jr["imported_signer_key_id"]) and _is_trusted_fingerprint(jr["imported_fingerprint"])):
                    unresolved.append({
                        "backup_set_id": set_id,
                        "run_id": run_id,
                        "reason": "Existing job row lacks verified signer or fingerprint provenance",
                        "file_ids": [it["file_id"] for it in items],
                    })
                    continue
                trusted_target_job_id = int(jr["id"])
            else:
                cats = verified_by_run.get((set_id, run_id)) or []
                if not cats:
                    unresolved.append({
                        "backup_set_id": set_id,
                        "run_id": run_id,
                        "reason": "No verified signer, recovered run mapping, or signed catalog matches this group",
                        "file_ids": [it["file_id"] for it in items],
                    })
                    continue

                # Validate consistency across supplied signed catalogs and orphan rows
                pub_keys = {((c.get("security") or {}).get("public_key") or "").strip() for c in cats}
                cat_job_ids = {c.get("job_id") for c in cats if c.get("job_id") is not None}
                if len(pub_keys) > 1 or len(cat_job_ids) > 1:
                    c_entry = {
                        "backup_set_id": set_id,
                        "run_id": run_id,
                        "reason": "Conflicting signer keys or source job IDs in verified catalogs",
                        "file_ids": [it["file_id"] for it in items],
                    }
                    conflicts.append(c_entry)
                    unresolved.append(c_entry)
                    continue

                cat_files_by_key: Dict[Tuple[str, str], Dict] = {}
                for c in cats:
                    bc = str(c.get("tape_barcode") or "")
                    for cf in (c.get("files") or []):
                        on_tape = str(cf.get("file_path_on_tape") or cf.get("path") or "").lstrip("/")
                        if on_tape:
                            cat_files_by_key[(bc, on_tape)] = cf

                row_ids = [int(it["file_id"]) for it in items]
                placeholders = ",".join("?" for _ in row_ids)
                db_rows = conn.execute(
                    f"SELECT id, tape_barcode, file_path, file_path_on_tape, checksum, source_job_id FROM archived_files WHERE id IN ({placeholders})",
                    row_ids,
                ).fetchall()
                row_conflict = None
                for dr in db_rows:
                    on_tape = str(dr["file_path_on_tape"] or "").lstrip("/")
                    cf = cat_files_by_key.get((str(dr["tape_barcode"] or ""), on_tape))
                    if not cf or str(cf.get("checksum") or "") != str(dr["checksum"] or ""):
                        row_conflict = f"File {dr['id']} ({on_tape}) does not match verified signed catalog checksum"
                        break
                    if cat_job_ids and dr["source_job_id"] is not None and int(dr["source_job_id"]) not in cat_job_ids:
                        row_conflict = f"File {dr['id']} source_job_id={dr['source_job_id']} conflicts with verified catalog job_id={list(cat_job_ids)}"
                        break
                if row_conflict:
                    c_entry = {
                        "backup_set_id": set_id,
                        "run_id": run_id,
                        "reason": row_conflict,
                        "file_ids": row_ids,
                    }
                    conflicts.append(c_entry)
                    unresolved.append(c_entry)
                    continue

                sec0 = cats[0].get("security") or {}
                signer_id_for_create = str(
                    sec0.get("signing_key_id")
                    or f"appliance_key_{hashlib.sha256((sec0.get('public_key') or '').encode('utf-8')).hexdigest()[:12]}"
                )
                fingerprint_for_create = hashlib.sha256(
                    json.dumps(
                        sorted(sec0.get("catalog_hash") or compute_catalog_hash(c) for c in cats),
                        sort_keys=True,
                    ).encode("utf-8")
                ).hexdigest()
                source_job_id_for_create = int(next(iter(cat_job_ids))) if cat_job_ids else None
                compression_for_create = str(cats[0].get("compression") or "none")
                enc_meta = cats[0].get("encryption") or {}
                encryption_for_create = "software" if (isinstance(enc_meta, dict) and enc_meta.get("enabled")) else "none"

            # Verify no conflicting source_job_id across items when target job exists
            existing_src_ids = {
                int(it["source_job_id"]) for it in items if it.get("source_job_id") is not None
            }
            if source_job_id_for_create is None and len(existing_src_ids) > 1:
                c_entry = {
                    "backup_set_id": set_id,
                    "run_id": run_id,
                    "reason": f"Conflicting source_job_id values in orphan group: {sorted(existing_src_ids)}",
                    "file_ids": [it["file_id"] for it in items],
                }
                conflicts.append(c_entry)
                unresolved.append(c_entry)
                continue

            for it in items:
                if it.get("tape_barcode"):
                    planned_tapes_set.add(str(it["tape_barcode"]))

            repairable_runs[group_key] = {
                "set_id": set_id,
                "run_id": run_id,
                "items": items,
                "target_job_id": trusted_target_job_id,
                "signer_id": signer_id_for_create,
                "fingerprint": fingerprint_for_create,
                "source_job_id": source_job_id_for_create,
                "compression": compression_for_create,
                "encryption": encryption_for_create,
            }

        planned_tapes = sorted(
            bc for bc in {m["tape_barcode"] for m in audit_before["missing_tapes"] if m["tape_barcode"]}
            if bc in planned_tapes_set
        )

        if dry_run:
            return {
                "dry_run": True,
                "audit_before": audit_before,
                "planned_offline_tapes": planned_tapes,
                "planned_run_groups": list(repairable_runs.keys()),
                "conflicts": conflicts,
                "unresolved": unresolved,
            }

        created_backup_path = None
        if self.db_path and self.db_path != ":memory:":
            created_backup_path = backup_path or f"{self.db_path}.pre_repair.{int(time.time())}.db"
            src_conn = sqlite3.connect(self.db_path, timeout=30.0)
            dst_conn = sqlite3.connect(created_backup_path, timeout=30.0)
            try:
                src_conn.backup(dst_conn)
                dst_conn.commit()
                chk = dst_conn.execute("PRAGMA integrity_check").fetchone()
                if not chk or str(chk[0]).lower() != "ok":
                    raise RuntimeError(f"Pre-repair backup failed integrity check: {chk}")
            finally:
                dst_conn.close()
                src_conn.close()

        repaired_files = 0
        created_jobs = 0
        created_tapes = 0
        with self.batch_transaction(enforce_foreign_keys=True) as tx:
            for barcode in planned_tapes:
                cur_t = tx.execute(
                    """
                    INSERT OR IGNORE INTO tapes (barcode, slot, status, trust_status, alias)
                    VALUES (?, NULL, 'offline', 'unknown', ?)
                    """,
                    (barcode, self._generate_tape_alias(barcode)),
                )
                created_tapes += cur_t.rowcount

            for group_info in repairable_runs.values():
                set_id = group_info["set_id"]
                run_id = group_info["run_id"]
                items = group_info["items"]
                tx.execute(
                    "INSERT OR IGNORE INTO backup_sets (id, sources) VALUES (?, ?)",
                    (set_id, json.dumps([])),
                )
                local_job_id = group_info["target_job_id"]
                if local_job_id is None:
                    file_ids = [it["file_id"] for it in items]
                    placeholders = ",".join("?" for _ in file_ids)
                    meta_rows = tx.execute(
                        f"SELECT tape_barcode, file_size FROM archived_files WHERE id IN ({placeholders})",
                        file_ids,
                    ).fetchall()
                    barcodes = sorted({r["tape_barcode"] for r in meta_rows if r["tape_barcode"]})
                    total_bytes = sum(int(r["file_size"] or 0) for r in meta_rows)
                    src_jid = group_info["source_job_id"]
                    cur = tx.execute(
                        """
                        INSERT INTO jobs
                        (name, job_type, source_job_id, tapes, verify, compression, encryption,
                         backup_mode, backup_set_id, status, status_message, total_files, total_size,
                         files_written, bytes_written, is_imported, imported_signer_key_id,
                         imported_run_id, imported_fingerprint)
                        VALUES (?, 'backup', ?, ?, 1, ?, ?, 'full', ?, 'completed', ?, ?, ?, ?, ?, 1, ?, ?, ?)
                        """,
                        (
                            f"Recovered import: {set_id}",
                            src_jid,
                            json.dumps(barcodes),
                            group_info["compression"],
                            group_info["encryption"],
                            set_id,
                            f"Recovered catalog provenance for run {run_id}",
                            len(meta_rows),
                            total_bytes,
                            len(meta_rows),
                            total_bytes,
                            group_info["signer_id"],
                            run_id,
                            group_info["fingerprint"],
                        ),
                    )
                    local_job_id = cur.lastrowid
                    created_jobs += 1
                    tx.execute(
                        """
                        INSERT OR IGNORE INTO recovered_catalog_runs
                        (signer_key_id, backup_set_id, run_id, content_fingerprint, local_job_id, source_job_id, legacy_mode)
                        VALUES (?, ?, ?, ?, ?, ?, 0)
                        """,
                        (group_info["signer_id"], set_id, run_id, group_info["fingerprint"], local_job_id, src_jid),
                    )

                for it in items:
                    tx.execute(
                        """
                        UPDATE archived_files
                        SET job_id = ?, source_job_id = COALESCE(source_job_id, ?)
                        WHERE id = ?
                        """,
                        (local_job_id, it.get("source_job_id") or group_info["source_job_id"] or it.get("job_id"), it["file_id"]),
                    )
                    repaired_files += 1

        audit_after = self.audit_catalog_integrity()
        return {
            "dry_run": False,
            "backup_path": created_backup_path,
            "audit_before": audit_before,
            "audit_after": audit_after,
            "repaired_files": repaired_files,
            "created_jobs": created_jobs,
            "created_tapes": created_tapes,
            "conflicts": conflicts,
            "unresolved": unresolved,
        }
