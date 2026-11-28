"""
vault/db.py -- SQLite connection management, pooling, and schema definitions.

Part of the modular memory vault architecture. Manages thread-local connection
pooling, Write-Ahead Log (WAL) mode, WAL checkpointing, schema creation,
and migrations.
"""

from __future__ import annotations

import os
import sqlite3
import sys
import threading
from contextlib import contextmanager
from typing import Iterator, Optional, Union

from config import CONFIG
from logging_config import get_logger

logger = get_logger(name="MemoryVault")

WORKSPACE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(WORKSPACE_DIR, "kokertech_vault.db")

_db_initialized: bool = False

# Connection pooling for better performance (thread-local to avoid SQLite threading issues)
_connection_pool = threading.local()
_pool_lock = threading.Lock()
_all_active_conns: set[sqlite3.Connection] = set()
_pool_epoch: int = 0
_MAX_POOL_SIZE = 5


def get_db_path() -> str:
    """Return the active DB_PATH, dynamically checking memory_vault if patched."""
    mv = sys.modules.get("memory_vault")
    if mv is not None and hasattr(mv, "DB_PATH"):
        return mv.DB_PATH
    return DB_PATH


def is_db_initialized() -> bool:
    """Return whether tables have been initialized, checking memory_vault if set."""
    mv = sys.modules.get("memory_vault")
    if mv is not None and hasattr(mv, "_db_initialized"):
        return mv._db_initialized
    return _db_initialized


def set_db_initialized(val: bool) -> None:
    """Update initialized flag on both db and memory_vault."""
    global _db_initialized
    _db_initialized = val
    mv = sys.modules.get("memory_vault")
    if mv is not None:
        mv._db_initialized = val


def _conn_is_for_path(conn: sqlite3.Connection, path: str) -> bool:
    """Return True if ``conn`` is attached to ``path`` (PRAGMA database_list).

    Stale-connection guard: pooled connections remember the file they were
    opened against. A connection whose file does not match the active DB_PATH
    is not reused and must be closed.
    """
    try:
        rows = conn.execute("PRAGMA database_list").fetchall()
        main_file = rows[0][2] if rows else ""
        if not main_file:
            return False
        return os.path.normcase(os.path.abspath(main_file)) == os.path.normcase(
            os.path.abspath(path)
        )
    except (sqlite3.Error, OSError, ValueError) as e:
        logger.debug(f"Pool probe failed for a cached connection: {e}")
        return False


def _get_conn() -> sqlite3.Connection:
    """Get a SQLite connection from the pool or create a new one.

    Configures timeout=15.0, WAL mode, synchronous=NORMAL, and wal_autocheckpoint=1000.
    """
    active_path = get_db_path()

    while True:
        with _pool_lock:
            if getattr(_connection_pool, "epoch", 0) != _pool_epoch or not hasattr(_connection_pool, "pool"):
                _connection_pool.pool = []
                _connection_pool.epoch = _pool_epoch
            if not _connection_pool.pool:
                break
            conn = _connection_pool.pool.pop()
        if _conn_is_for_path(conn, active_path):
            return conn
        with _pool_lock:
            _all_active_conns.discard(conn)
        try:
            conn.close()
        except (sqlite3.Error, OSError) as exc:
            logger.debug(f"Stale pooled connection close failed: {exc}")

    conn = sqlite3.connect(active_path, timeout=15.0)
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA synchronous = NORMAL")
    conn.execute("PRAGMA wal_autocheckpoint = 1000")
    conn.row_factory = sqlite3.Row
    with _pool_lock:
        _all_active_conns.add(conn)
    return conn


def _return_conn(conn: Optional[sqlite3.Connection]) -> None:
    """Return a connection to the pool for reuse."""
    if conn is not None:
        try:
            conn.rollback()
        except (sqlite3.Error, OSError) as exc:
            logger.debug(f"Rollback before pool return failed: {exc}")

        with _pool_lock:
            if getattr(_connection_pool, "epoch", 0) != _pool_epoch or not hasattr(_connection_pool, "pool"):
                _connection_pool.pool = []
                _connection_pool.epoch = _pool_epoch
            if conn in _all_active_conns and len(_connection_pool.pool) < _MAX_POOL_SIZE:
                _connection_pool.pool.append(conn)
            else:
                _all_active_conns.discard(conn)
                try:
                    conn.close()
                except (sqlite3.Error, OSError) as exc:
                    logger.debug(f"Overflow/retired connection close failed: {exc}")


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    """Yield a pooled connection, then RETURN it to the pool -- never close it.

    ``with closing(_get_conn()) as conn`` reads like the safe idiom but is the
    opposite: ``closing`` calls ``conn.close()`` on exit, so the connection can
    never re-enter ``_connection_pool``. Every caller then pays a fresh
    ``sqlite3.connect`` plus its three PRAGMA round-trips, and the pool stays
    empty forever -- which makes ``_MAX_POOL_SIZE`` and ``_conn_is_for_path``
    dead code guarded by a mutex nobody contends.

    On exit ``_return_conn`` rolls the connection back, so a caller that leaves
    a transaction open cannot leak it into the next borrower.

    ANTI-FRAGILITY: locked by
    tests/test_vault_connection_pool.py::test_get_conn_reuses_one_connection and
    ::test_no_module_bypasses_the_pool.
    """
    conn = _get_conn()
    try:
        yield conn
    finally:
        _return_conn(conn)


def _clear_connection_pool() -> None:
    """Close all pooled connections across all threads and empty the pool."""
    global _pool_epoch
    with _pool_lock:
        _pool_epoch += 1
        if hasattr(_connection_pool, "pool"):
            _connection_pool.pool.clear()
        _connection_pool.epoch = _pool_epoch
        for conn in list(_all_active_conns):
            try:
                conn.close()
            except (sqlite3.Error, OSError) as exc:
                logger.debug(f"Pool teardown connection close failed: {exc}")
        _all_active_conns.clear()

    # Wire vault_wal_checkpoint_on_close (EXT-6)
    try:
        from config import CONFIG
        if CONFIG.get("vault_wal_checkpoint_on_close", False):
            checkpoint_wal(mode="TRUNCATE")
    except (ImportError, sqlite3.Error, OSError, ValueError):
        pass


def checkpoint_wal(
    mode: str = "PASSIVE", db_path: Optional[str] = None
) -> tuple[int, int, int]:
    """Execute SQLite WAL checkpoint and return (busy, log_frames, checkpointed_frames)."""
    mode_upper = mode.upper()
    valid_modes = {"PASSIVE", "FULL", "RESTART", "TRUNCATE"}
    if mode_upper not in valid_modes:
        raise ValueError(
            f"Invalid WAL checkpoint mode: {mode}. Must be one of {valid_modes}"
        )

    target_path = db_path or get_db_path()
    if not os.path.isfile(target_path):
        return (0, 0, 0)

    try:
        conn = sqlite3.connect(target_path, timeout=15.0)
        try:
            cursor = conn.execute(f"PRAGMA wal_checkpoint({mode_upper})")
            row = cursor.fetchone()
            if row:
                busy, log_frames, checkpointed = int(row[0]), int(row[1]), int(row[2])
                logger.debug(
                    f"wal_checkpoint({mode_upper}) on {os.path.basename(target_path)}: "
                    f"busy={busy}, log={log_frames}, checkpointed={checkpointed}"
                )
                return (busy, log_frames, checkpointed)
            return (0, 0, 0)
        finally:
            conn.close()
    except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
        logger.warning(f"wal_checkpoint({mode_upper}) failed on {target_path}: {e}")
        return (1, 0, 0)


def auto_checkpoint_wal(
    threshold_bytes: Optional[Union[int, sqlite3.Connection]] = None,
    mode: str = "PASSIVE",
    db_path: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> bool:
    """Trigger WAL checkpoint if WAL file exceeds threshold_bytes."""
    if isinstance(threshold_bytes, sqlite3.Connection):
        conn = threshold_bytes
        threshold_bytes = None

    target_path = db_path
    if not target_path and conn is not None:
        try:
            row = conn.execute("PRAGMA database_list").fetchone()
            if row and len(row) > 2 and row[2]:
                target_path = row[2]
        except (sqlite3.Error, OSError, ValueError) as exc:
            logger.debug(f"Could not resolve DB path from connection; using configured path: {exc}")
    target_path = target_path or get_db_path()
    wal_path = f"{target_path}-wal"
    if not os.path.isfile(wal_path):
        return False

    if threshold_bytes is None:
        thresh_mb = CONFIG.get("vault_wal_autocheckpoint_threshold_mb", 16)
        threshold_bytes = int(thresh_mb) * 1024 * 1024

    try:
        wal_size = os.path.getsize(wal_path)
    except OSError:
        return False

    if wal_size >= threshold_bytes:
        size_mb = wal_size / (1024 * 1024)
        thresh_mb = threshold_bytes / (1024 * 1024)
        logger.info(
            f"WAL size ({size_mb:.2f} MB) >= threshold ({thresh_mb:.2f} MB); "
            f"triggering wal_checkpoint({mode})..."
        )
        busy, log_frames, checkpointed = checkpoint_wal(mode=mode, db_path=target_path)
        logger.info(
            f"WAL checkpoint complete: busy={busy}, log_frames={log_frames}, "
            f"checkpointed={checkpointed}"
        )
        return True
    return False


def close_vault(checkpoint_wal_first: bool = True) -> None:
    """Flush pending WAL frames and close all pooled connections."""
    active_path = get_db_path()
    if checkpoint_wal_first and os.path.isfile(active_path):
        try:
            checkpoint_wal(mode="PASSIVE", db_path=active_path)
        except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
            logger.debug(f"close_vault checkpoint failed: {e}")
    _clear_connection_pool()


def _ensure_promoted_column() -> None:
    """Add episodic_journal.promoted if the DB predates v2.2.0."""
    try:
        with get_conn() as conn:
            conn.execute(
                "ALTER TABLE episodic_journal ADD COLUMN promoted INTEGER NOT NULL DEFAULT 0"
            )
            conn.commit()
            logger.info("episodic_journal: added promoted column (v2.2.0 migration)")
    except sqlite3.OperationalError as e:
        if "duplicate column" not in str(e).lower():
            logger.warning(f"promoted-column migration check failed: {e}")


def ensure_tables_exist(force: bool = False) -> None:
    """Create all required SQLite tables if they don't exist."""
    if is_db_initialized() and not force:
        return
    conn = _get_conn()
    try:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS core_memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                content TEXT NOT NULL,
                node_type TEXT DEFAULT 'fact',
                importance_score INTEGER DEFAULT 5,
                embedding BLOB,
                tags TEXT DEFAULT '[]'
            );

            CREATE TABLE IF NOT EXISTS memory_links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_id INTEGER,
                target_id INTEGER,
                relationship_type TEXT DEFAULT 'RELATES_TO',
                relation_type TEXT DEFAULT 'RELATES_TO',
                weight REAL DEFAULT 1.0,
                confidence REAL DEFAULT 1.0,
                created_at TEXT DEFAULT (datetime('now','localtime')),
                timestamp TEXT DEFAULT (datetime('now','localtime'))
            );

            CREATE TABLE IF NOT EXISTS bias_ledger (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                agent_id TEXT NOT NULL,
                bias_type TEXT NOT NULL,
                confidence_score REAL DEFAULT 0.5,
                description TEXT
            );

            CREATE TABLE IF NOT EXISTS growth_arcs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                agent_id TEXT NOT NULL,
                event_description TEXT,
                energy_shift REAL DEFAULT 0.0
            );

            CREATE TABLE IF NOT EXISTS episodic_journal (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                session_id TEXT,
                summary TEXT NOT NULL,
                tags TEXT DEFAULT '[]',
                importance_score INTEGER DEFAULT 5,
                metadata TEXT DEFAULT '{}',
                promoted INTEGER NOT NULL DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS session_metadata (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id TEXT UNIQUE NOT NULL,
                start_time TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                end_time TEXT,
                summary TEXT DEFAULT '',
                entry_count INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS persona_votes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                prompt TEXT,
                persona_a TEXT,
                persona_b TEXT,
                response_a TEXT,
                response_b TEXT,
                winner TEXT,
                notes TEXT
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS core_memories_fts USING fts5(
                content,
                content='core_memories',
                content_rowid='id'
            );

            CREATE VIRTUAL TABLE IF NOT EXISTS episodic_journal_fts USING fts5(
                summary,
                content='episodic_journal',
                content_rowid='id'
            );

            CREATE TABLE IF NOT EXISTS kg_entities (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                entity_type TEXT DEFAULT 'unknown',
                description TEXT,
                metadata TEXT DEFAULT '{}',
                embedding BLOB,
                mention_count INTEGER DEFAULT 1,
                first_seen TEXT DEFAULT (datetime('now','localtime')),
                last_seen TEXT DEFAULT (datetime('now','localtime'))
            );

            CREATE TABLE IF NOT EXISTS kg_relationships (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                source_entity_id INTEGER NOT NULL,
                target_entity_id INTEGER NOT NULL,
                relationship_type TEXT NOT NULL,
                confidence REAL DEFAULT 1.0,
                evidence TEXT,
                source_memory_id INTEGER,
                source_type TEXT DEFAULT 'auto',
                metadata TEXT DEFAULT '{}',
                created_at TEXT DEFAULT (datetime('now','localtime'))
            );

            CREATE TABLE IF NOT EXISTS search_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL DEFAULT (datetime('now','localtime')),
                query TEXT,
                result_count INTEGER,
                latency_ms REAL,
                search_type TEXT,
                metadata TEXT DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_core_memories_importance ON core_memories(importance_score DESC);
            CREATE INDEX IF NOT EXISTS idx_core_memories_timestamp ON core_memories(timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_episodic_journal_session ON episodic_journal(session_id);
            CREATE INDEX IF NOT EXISTS idx_episodic_journal_timestamp ON episodic_journal(timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_kg_entities_name ON kg_entities(name);
            CREATE INDEX IF NOT EXISTS idx_kg_relationships_source ON kg_relationships(source_entity_id);
            CREATE INDEX IF NOT EXISTS idx_kg_relationships_target ON kg_relationships(target_entity_id);
            CREATE INDEX IF NOT EXISTS idx_memory_links_source ON memory_links(source_id);
            CREATE INDEX IF NOT EXISTS idx_memory_links_target ON memory_links(target_id);
            CREATE INDEX IF NOT EXISTS idx_bias_ledger_agent ON bias_ledger(agent_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_growth_arcs_agent ON growth_arcs(agent_id, id DESC);
            CREATE INDEX IF NOT EXISTS idx_persona_votes_a ON persona_votes(persona_a);
            CREATE INDEX IF NOT EXISTS idx_persona_votes_b ON persona_votes(persona_b);
            CREATE INDEX IF NOT EXISTS idx_persona_votes_winner ON persona_votes(winner);
            CREATE INDEX IF NOT EXISTS idx_search_log_timestamp ON search_log(timestamp DESC);
        """)
        backup_path: Optional[str] = None
        try:
            cursor = conn.execute("PRAGMA table_info(memory_links)")
            existing_cols = {
                row["name"] if isinstance(row, dict) else row[1]
                for row in cursor.fetchall()
            }
            needed_cols = {
                "relation_type",
                "weight",
                "confidence",
                "timestamp",
                "relationship_type",
                "created_at",
            }
            if needed_cols - existing_cols:
                backup_path = backup_before_migration()
            if "relation_type" not in existing_cols:
                conn.execute(
                    "ALTER TABLE memory_links ADD COLUMN relation_type TEXT DEFAULT ''"
                )
                if "relationship_type" in existing_cols:
                    conn.execute(
                        "UPDATE memory_links SET relation_type = COALESCE(relationship_type, 'RELATES_TO')"
                    )
                else:
                    conn.execute(
                        "UPDATE memory_links SET relation_type = 'RELATES_TO'"
                    )
            if "weight" not in existing_cols:
                conn.execute(
                    "ALTER TABLE memory_links ADD COLUMN weight REAL DEFAULT 1.0"
                )
            if "confidence" not in existing_cols:
                conn.execute(
                    "ALTER TABLE memory_links ADD COLUMN confidence REAL DEFAULT 1.0"
                )
                conn.execute(
                    "UPDATE memory_links SET confidence = weight WHERE confidence IS NULL"
                )
            if "timestamp" not in existing_cols:
                conn.execute(
                    "ALTER TABLE memory_links ADD COLUMN timestamp TEXT DEFAULT ''"
                )
                conn.execute(
                    "UPDATE memory_links SET timestamp = COALESCE(created_at, datetime('now','localtime')) "
                    "WHERE timestamp IS NULL OR timestamp = ''"
                )
            if "relationship_type" not in existing_cols:
                conn.execute(
                    "ALTER TABLE memory_links ADD COLUMN relationship_type TEXT DEFAULT ''"
                )
                conn.execute(
                    "UPDATE memory_links SET relationship_type = COALESCE(relation_type, 'RELATES_TO')"
                )
            if "created_at" not in existing_cols:
                conn.execute(
                    "ALTER TABLE memory_links ADD COLUMN created_at TEXT DEFAULT ''"
                )
                conn.execute(
                    "UPDATE memory_links SET created_at = datetime('now','localtime') "
                    "WHERE created_at IS NULL OR created_at = ''"
                )

            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memory_links_weight ON memory_links(weight)"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_memory_links_relation ON memory_links(relation_type)"
            )
            for opt_tbl, opt_idx, opt_col in (
                ("user_corrections", "idx_user_corrections_ts", "timestamp DESC"),
                ("system_instructions", "idx_system_instructions_ts", "timestamp DESC"),
                ("workflow_rules", "idx_workflow_rules_ts", "timestamp DESC"),
                ("failure_patterns", "idx_failure_patterns_ts", "timestamp DESC"),
            ):
                if conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                    (opt_tbl,),
                ).fetchone():
                    conn.execute(
                        f"CREATE INDEX IF NOT EXISTS {opt_idx} ON {opt_tbl}({opt_col})"
                    )
            cur_ver_row = conn.execute("PRAGMA user_version").fetchone()
            cur_ver = int(cur_ver_row[0]) if cur_ver_row else 0
            if cur_ver < 2:
                conn.execute("PRAGMA user_version = 2")
            conn.commit()
        except (sqlite3.Error, OSError, ValueError, KeyError) as e:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            logger.warning(f"memory_links schema migration failed: {e}")
            with _pool_lock:
                _all_active_conns.discard(conn)
            try:
                conn.close()
            except (sqlite3.Error, OSError):
                pass
            conn = None
            if backup_path:
                rollback_schema(backup_path)
            raise
    finally:
        _return_conn(conn)
    set_db_initialized(True)


SCHEMA_VERSION: int = 2


def get_schema_version(db_path: Optional[str] = None) -> int:
    """Return the current SQLite PRAGMA user_version for the vault database."""
    target_path = db_path or get_db_path()
    if not os.path.isfile(target_path):
        return 0
    conn = sqlite3.connect(target_path, timeout=15.0)
    try:
        row = conn.execute("PRAGMA user_version").fetchone()
        return int(row[0]) if row else 0
    except sqlite3.Error as e:
        logger.debug(f"get_schema_version failed: {e}")
        return 0
    finally:
        conn.close()


def backup_before_migration(db_path: Optional[str] = None) -> Optional[str]:
    """Create a safe online SQLite snapshot backup before running schema migrations."""
    target_path = db_path or get_db_path()
    if not os.path.isfile(target_path):
        return None
    backup_path = f"{target_path}.pre_migration.bak"
    src_conn = sqlite3.connect(target_path, timeout=15.0)
    try:
        dst_conn = sqlite3.connect(backup_path, timeout=15.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
        return backup_path
    except (sqlite3.Error, OSError) as e:
        logger.warning(f"Pre-migration backup failed for {target_path}: {e}")
        return None
    finally:
        src_conn.close()


def rollback_schema(backup_path: str, db_path: Optional[str] = None) -> bool:
    """Restore the vault database from a pre-migration snapshot on migration failure or downgrade."""
    target_path = db_path or get_db_path()
    if not backup_path or not os.path.isfile(backup_path):
        return False
    _clear_connection_pool()
    src_conn = sqlite3.connect(backup_path, timeout=15.0)
    try:
        dst_conn = sqlite3.connect(target_path, timeout=15.0)
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
        set_db_initialized(False)
        return True
    except (sqlite3.Error, OSError) as e:
        logger.error(f"Schema rollback from {backup_path} failed: {e}")
        return False
    finally:
        src_conn.close()
