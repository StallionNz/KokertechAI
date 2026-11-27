"""
vault_upgrade.py — Schema migration runner for the KokertechAI vault.

Runs ALTER TABLE migrations against kokertech_vault.db, adding columns
that the current version of memory_vault.py expects. Audit-before-mutate
invariant: scan_execution_log runs BEFORE sqlite3.connect so the audit
warning surfaces even if a downstream operation fails.

This is the schema-upgrade counterpart to vault_cleaner.py.
Both share the same audit-before-mutate pattern via utils.log_scanner.
"""

import os
import sqlite3

from config import CONFIG, DB_PATH
from logging_config import get_logger
from utils.log_scanner import scan_execution_log

logger = get_logger(name="MemoryVault")

LOG_FILE = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "execution_log.txt",
)

db_path = CONFIG.get("db_path") or DB_PATH
_INITIAL_DB_PATH = db_path


def upgrade_schema():
    """Run schema migration: audit log, then add columns.

    Audit-before-mutate invariant: scan_execution_log runs BEFORE
    sqlite3.connect so the RuntimeWarning audit surfaces even if
    a downstream ALTER TABLE statement fails.
    """
    # ── Audit ────────────────────────────────────────────────────
    warning_count = scan_execution_log(LOG_FILE, logger)
    import config as _cfg
    target_db = db_path if db_path != _INITIAL_DB_PATH else (CONFIG.get("db_path") or _cfg.DB_PATH)

    # ── Snapshot before mutating ─────────────────────────────────
    # ALTER TABLE is not reversible; keep one point-in-time online SQLite
    # backup (including WAL frames) and abort if snapshotting fails.
    if os.path.isfile(target_db):
        backup_path = target_db + ".pre_upgrade.bak"
        try:
            src_conn = sqlite3.connect(target_db, timeout=15.0)
            try:
                dst_conn = sqlite3.connect(backup_path, timeout=15.0)
                try:
                    src_conn.backup(dst_conn)
                finally:
                    dst_conn.close()
            finally:
                src_conn.close()
            logger.info(f"Pre-upgrade snapshot written: {backup_path}")
        except (sqlite3.Error, OSError) as exc:
            logger.error(f"Pre-upgrade snapshot failed (aborting upgrade): {exc}")
            raise

    # ── Mutate ───────────────────────────────────────────────────
    conn = sqlite3.connect(target_db, timeout=15.0)
    try:
        cursor = conn.cursor()
        try:
            existing_cols = {
                row[1]
                for row in cursor.execute("PRAGMA table_info(core_memories)").fetchall()
            }
            for col, col_type in [
                ("last_accessed", "TEXT"),
                ("metadata", "TEXT"),
                ("tags", "TEXT"),
            ]:
                if col not in existing_cols:
                    cursor.execute(
                        f"ALTER TABLE core_memories ADD COLUMN {col} {col_type}"
                    )

            cur_ver_row = cursor.execute("PRAGMA user_version").fetchone()
            cur_ver = int(cur_ver_row[0]) if cur_ver_row else 0
            if cur_ver < 3:
                cursor.execute("PRAGMA user_version = 3")
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise
        logger.ok(
            f"Schema expansion complete: added last_accessed, metadata, tags "
            f"to core_memories (warnings={warning_count})"
        )
    finally:
        conn.close()
