"""
Tests for database connection pooling
"""
import os
import sqlite3
import pytest
import threading
import time
import tempfile
from pathlib import Path
from backend.database import Database, ConnectionPool


@pytest.fixture
def db(tmp_path):
    """Create a temporary database for testing."""
    db_path = tmp_path / "test.db"
    database = Database(str(db_path), pool_size=10, pool_timeout=10)
    yield database
    database.close()


@pytest.fixture
def pool(tmp_path):
    """Create a temporary connection pool for testing."""
    db_path = tmp_path / "test_pool.db"
    pool = ConnectionPool(str(db_path), pool_size=3, timeout=5)
    yield pool
    pool.close_all()


def test_connection_pool_creation(pool):
    """Test that connection pool is created correctly."""
    assert pool.pool_size == 3
    assert pool.timeout == 5
    assert not pool._closed


def test_get_connection(pool):
    """Test getting a connection from the pool."""
    conn = pool.get_connection()
    assert conn is not None
    
    # Verify connection works
    cursor = conn.execute('SELECT 1')
    result = cursor.fetchone()
    assert result[0] == 1


def test_thread_local_connections(pool):
    """Test that each thread gets its own connection."""
    connections = {}
    
    def get_conn(thread_id):
        conn = pool.get_connection()
        connections[thread_id] = id(conn)
    
    threads = []
    for i in range(3):
        t = threading.Thread(target=get_conn, args=(i,))
        threads.append(t)
        t.start()
    
    for t in threads:
        t.join()
    
    # Each thread should have gotten a different connection
    assert len(set(connections.values())) == 3


def test_connection_reuse(pool):
    """Test that connections are reused within the same thread."""
    conn1 = pool.get_connection()
    conn2 = pool.get_connection()
    
    # Same thread should get the same connection
    assert id(conn1) == id(conn2)


def test_pool_size_limit(pool):
    """Test that pool respects size limit."""
    connections = []
    
    def get_conn():
        conn = pool.get_connection()
        connections.append(id(conn))
        time.sleep(0.5)  # Hold connection briefly
    
    # Start more threads than pool size
    threads = []
    for i in range(5):
        t = threading.Thread(target=get_conn)
        threads.append(t)
        t.start()
    
    for t in threads:
        t.join()
    
    # Should have created exactly pool_size connections
    assert len(pool._all_connections) == pool.pool_size


def test_connection_timeout(pool):
    """Test that connection request times out when pool is exhausted."""
    # Fill the pool
    def hold_connection():
        conn = pool.get_connection()
        time.sleep(10)  # Hold for longer than timeout
    
    # Start threads equal to pool size
    threads = []
    for i in range(pool.pool_size):
        t = threading.Thread(target=hold_connection)
        threads.append(t)
        t.start()
    
    time.sleep(0.5)  # Let threads acquire connections
    
    # Try to get another connection (should timeout)
    def try_get_conn(result_list):
        try:
            pool.get_connection()
            result_list.append('success')
        except TimeoutError:
            result_list.append('timeout')
    
    result = []
    t = threading.Thread(target=try_get_conn, args=(result,))
    t.start()
    t.join(timeout=6)
    
    # Should have timed out
    assert 'timeout' in result
    
    # Cleanup
    for thread in threads:
        thread.join(timeout=1)


def test_connection_health_check(pool):
    """Test that dead connections are detected and replaced."""
    conn = pool.get_connection()
    
    # Simulate connection death
    conn.close()
    
    # Next get should detect dead connection and create new one
    new_conn = pool.get_connection()
    assert new_conn is not None
    
    # Verify new connection works
    cursor = new_conn.execute('SELECT 1')
    assert cursor.fetchone()[0] == 1


def test_pool_close(pool):
    """Test that pool closes all connections."""
    # Get some connections
    conn1 = pool.get_connection()
    
    # Close pool
    pool.close_all()
    
    assert pool._closed
    assert len(pool._all_connections) == 0
    
    # Should not be able to get connections after close
    with pytest.raises(RuntimeError):
        pool.get_connection()


def test_database_with_pool(db):
    """Test Database class with connection pool."""
    # Should be able to execute queries
    cursor = db.execute('SELECT 1')
    assert cursor.fetchone()[0] == 1


def test_concurrent_database_access(db):
    """Test concurrent access to database."""
    results = []
    
    def insert_and_query(thread_id):
        try:
            # Create a test table
            db.execute(f'CREATE TABLE IF NOT EXISTS test_{thread_id} (id INTEGER, value TEXT)')
            db.commit()
            
            # Insert data
            db.execute(f'INSERT INTO test_{thread_id} VALUES (?, ?)', (thread_id, f'value_{thread_id}'))
            db.commit()
            
            # Query data
            cursor = db.execute(f'SELECT value FROM test_{thread_id} WHERE id = ?', (thread_id,))
            result = cursor.fetchone()
            results.append(result[0])
        except Exception as e:
            results.append(f'error: {e}')
    
    # Run concurrent operations
    threads = []
    for i in range(5):
        t = threading.Thread(target=insert_and_query, args=(i,))
        threads.append(t)
        t.start()
    
    for t in threads:
        t.join()
    
    # All operations should succeed
    assert len(results) == 5
    # Check that all are successful (not errors)
    errors = [r for r in results if isinstance(r, str) and 'error:' in r]
    if errors:
        pytest.fail(f"Errors occurred: {errors}")
    assert all(isinstance(r, str) and 'value_' in r for r in results)


def test_wal_mode_enabled(db):
    """Test that WAL mode is enabled."""
    cursor = db.execute('PRAGMA journal_mode')
    mode = cursor.fetchone()[0]
    assert mode.lower() == 'wal'


def test_connection_pool_stats(pool):
    """Test connection pool statistics."""
    # Initially no connections
    assert len(pool._all_connections) == 0
    
    # Get a connection
    conn1 = pool.get_connection()
    assert len(pool._all_connections) == 1
    
    # Get another in different thread
    def get_conn():
        pool.get_connection()
    
    t = threading.Thread(target=get_conn)
    t.start()
    t.join()
    
    assert len(pool._all_connections) == 2


def test_database_close(db):
    """Test that database close works correctly."""
    # Execute a query
    db.execute('SELECT 1')
    
    # Close database
    db.close()
    
    # Pool should be closed
    assert db.pool._closed


def test_pool_ownership_duplicate_return_dead_conn_and_reset_races(tmp_path):
    """Verify duplicate returns are ignored, wrong-thread returns fail, dead conns do not exceed pool_size, and reset/close races stay safe."""
    import sqlite3

    db_path = tmp_path / "hardened_pool.db"
    pool = ConnectionPool(str(db_path), pool_size=2, timeout=2)
    try:
        conn1 = pool.get_connection()
        conn1.execute("CREATE TABLE IF NOT EXISTS items (v INT)")
        conn1.execute("INSERT INTO items VALUES (42)")
        assert conn1.in_transaction

        # Wrong-thread return must raise RuntimeError without dropping checkout ownership
        err_box = []
        def _wrong_return():
            try:
                pool.return_connection(conn1)
            except Exception as exc:
                err_box.append(exc)
        t = threading.Thread(target=_wrong_return)
        t.start()
        t.join()
        assert isinstance(err_box[0], RuntimeError)

        # Returning rolls back uncommitted tx; duplicate return is safe no-op
        pool.return_connection(conn1)
        pool.return_connection(conn1)
        assert pool._pool.qsize() == 1

        # Foreign connection is ignored cleanly
        foreign = sqlite3.connect(":memory:")
        pool.return_connection(foreign)
        foreign.close()
        assert len(pool._all_connections) <= 2

        # Dead pooled connection is replaced without exceeding pool_size
        c_live = pool.get_connection()
        assert c_live.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
        c_live.close()
        pool.return_connection(c_live)
        c_recreated = pool.get_connection()
        assert c_recreated.execute("SELECT 1").fetchone()[0] == 1
        assert len(pool._all_connections) <= 2

        # reset_pool invalidates prior generation while letting in-flight checkout return safely
        pool.reset_pool()
        c_fresh = pool.get_connection()
        assert c_fresh.execute("SELECT 1").fetchone()[0] == 1
        pool.return_connection(c_recreated)
        pool.return_connection(c_fresh)
    finally:
        pool.close_all()
        with pytest.raises(RuntimeError):
            pool.get_connection()


def test_pool_size_one_reset_with_active_checkout_and_repeated_resets(tmp_path):
    """Exact reproduction: pool_size=1 -> get_connection -> reset_pool -> get_connection must not TimeoutError."""
    from backend.database import ConnectionPool

    pool = ConnectionPool(str(tmp_path / "p1.db"), pool_size=1, timeout=1)
    try:
        c0 = pool.get_connection()
        assert c0.execute("SELECT 1").fetchone()[0] == 1

        # Active checkout still held when reset_pool fires -> new generation has full capacity
        pool.reset_pool()
        c1 = pool.get_connection()
        assert c1.execute("SELECT 1").fetchone()[0] == 1

        # Repeated resets while returning previous generation connections cleanly
        for _ in range(5):
            pool.reset_pool()
            c_next = pool.get_connection()
            assert c_next.execute("SELECT 1").fetchone()[0] == 1
            pool.return_connection(c_next)

        pool.return_connection(c0)
        pool.return_connection(c1)

        # Concurrent resets across worker threads must remain deadlock-free
        errors = []

        def worker(idx: int):
            try:
                for step in range(4):
                    c = pool.get_connection()
                    assert c.execute("SELECT 1").fetchone()[0] == 1
                    if idx % 2 == 0 and step == 1:
                        pool.reset_pool()
                    pool.return_connection(c)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        assert not errors
    finally:
        pool.close_all()


def test_database_execute_disk_io_error_recovery_pool_size_one(tmp_path, monkeypatch):
    """Database.execute() recovers cleanly from transient disk I/O error even when pool_size=1."""
    from backend.database import Database

    db = Database(str(tmp_path / "io_recover.db"), pool_size=1, pool_timeout=1)
    try:
        conn1 = db._get_conn()
        real_execute = conn1.execute
        attempts = {"count": 0}

        class FlakyConnProxy:
            def __getattr__(self, item):
                return getattr(conn1, item)

            def execute(self, sql, params=()):
                attempts["count"] += 1
                if attempts["count"] == 1:
                    raise sqlite3.OperationalError("disk I/O error")
                return real_execute(sql, params)

        db.pool.return_connection(conn1)
        monkeypatch.setattr(db, "_get_conn", lambda: FlakyConnProxy() if attempts["count"] == 0 else db.pool.get_connection())
        row = db.execute("SELECT 1").fetchone()
        assert row[0] == 1
    finally:
        db.close()


def test_replace_from_backup_failure_preserves_uncheckpointed_wal_and_recovers_pool(tmp_path, monkeypatch):
    """Failure after WAL/SHM handling in replace_from_backup must preserve uncheckpointed WAL and restore working pool."""
    db_path = tmp_path / "live.db"
    backup_path = tmp_path / "backup.db"

    src_db = Database(str(backup_path), pool_size=2, pool_timeout=2)
    src_db.add_tape("BK001", 1)
    src_db.close()

    live_db = Database(str(db_path), pool_size=2, pool_timeout=2)
    try:
        live_db.add_tape("WAL_BEFORE_CKPT", 2)
        # Ensure live uncheckpointed WAL exists by opening a direct connection without full checkpoint
        direct = sqlite3.connect(str(db_path))
        direct.execute("PRAGMA journal_mode=WAL")
        direct.execute("PRAGMA wal_autocheckpoint=0")
        direct.execute(
            "INSERT INTO tapes (barcode, slot, status) VALUES (?, ?, ?)",
            ("UNCKPT_WAL_TAPE", 9, "available"),
        )
        direct.commit()
        direct.close()
        assert (tmp_path / "live.db-wal").exists()

        real_replace = os.replace

        def fail_on_db_replace(src, dst):
            if str(dst) == str(db_path):
                raise OSError("Simulated disk failure during os.replace")
            return real_replace(src, dst)

        monkeypatch.setattr(os, "replace", fail_on_db_replace)
        with pytest.raises(OSError, match="Simulated disk failure"):
            live_db.replace_from_backup(str(backup_path))

        monkeypatch.undo()
        # Connection pool must be functional and uncheckpointed WAL row must be intact!
        barcodes = {r[0] for r in live_db.execute("SELECT barcode FROM tapes").fetchall()}
        assert "WAL_BEFORE_CKPT" in barcodes
        assert "UNCKPT_WAL_TAPE" in barcodes
        assert "BK001" not in barcodes
    finally:
        live_db.close()
