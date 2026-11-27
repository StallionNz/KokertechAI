import sqlite3
import os
import re

from config import DB_PATH, WORKSPACE_DIR
from logging_config import get_logger

LOG_FILE = os.path.join(WORKSPACE_DIR, "execution_log.txt")

logger = get_logger(name="MemoryVault")

# Regex for RuntimeWarning lines
_RT_WARNING_RE = re.compile(r"^RuntimeWarning:")


def _count_runtime_warnings(log_path: str) -> int:
    """Count RuntimeWarning lines in the given log file."""
    if not os.path.isfile(log_path):
        return 0
    try:
        with open(log_path, "r", encoding="utf-8", errors="replace") as f:
            return sum(1 for line in f if _RT_WARNING_RE.match(line))
    except (OSError, UnicodeDecodeError, ValueError):
        return 0


def _wipe_tables(conn: sqlite3.Connection) -> None:
    """Delete all rows from known vault tables and FTS5 indexes atomically."""
    existing_tables = {
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        ).fetchall()
    }
    target_tables = (
        "core_memories",
        "memory_links",
        "bias_ledger",
        "growth_arcs",
        "episodic_journal",
        "session_metadata",
        "persona_votes",
        "kg_entities",
        "kg_relationships",
    )
    try:
        for table in target_tables:
            if table in existing_tables:
                conn.execute(f"DELETE FROM {table}")  # noqa: S608 — table comes from the fixed target_tables tuple
        for fts_table in ("core_memories_fts", "episodic_journal_fts"):
            if fts_table in existing_tables:
                conn.execute(f"INSERT INTO {fts_table}({fts_table}) VALUES('delete-all')")
        conn.commit()
    except sqlite3.Error:
        conn.rollback()
        raise


def _prune_search_log(conn: sqlite3.Connection, keep: int = 5000) -> None:
    """Retain only the newest ``keep`` search telemetry rows.

    ``search_log`` grows on every search and is never otherwise pruned, so a
    long-lived install accumulates rows indefinitely. Capping it keeps the
    database and WAL checkpoints bounded without losing recent telemetry.
    """
    try:
        conn.execute(
            "DELETE FROM search_log WHERE id NOT IN "
            "(SELECT id FROM search_log ORDER BY id DESC LIMIT ?)",
            (keep,),
        )
        conn.commit()
    except sqlite3.OperationalError:
        # Deliberate (silent-catch audit): older vaults may predate the
        # search_log table, so there is nothing to prune.
        pass


def _resolve_active_db_path() -> str:
    """Resolve active vault DB path, honoring runtime/test patches on vault_cleaner or memory_vault."""
    import sys as _sys
    import config as _cfg
    if DB_PATH != _cfg.DB_PATH:
        return DB_PATH
    mv = _sys.modules.get("memory_vault")
    if mv is not None and getattr(mv, "DB_PATH", None):
        return mv.DB_PATH
    return DB_PATH


def _reset_in_memory_vault_state() -> None:
    """Invalidate cached vector matrices and active session pointers after wiping tables."""
    import sys as _sys
    mv = _sys.modules.get("memory_vault")
    if mv is not None:
        inv = getattr(mv, "_invalidate_vector_cache", None)
        if callable(inv):
            inv()
        if hasattr(mv, "_embedding_cache") and hasattr(mv._embedding_cache, "clear"):
            mv._embedding_cache.clear()
        mv._current_session_id = None
        mv._session_start_time = None
        if isinstance(getattr(mv, "_session_state", None), dict):
            mv._session_state["session_id"] = None
    vs = _sys.modules.get("vault.search")
    if vs is not None and callable(getattr(vs, "_invalidate_vector_cache", None)):
        vs._invalidate_vector_cache()
    vsess = _sys.modules.get("vault.sessions")
    if vsess is not None:
        vsess._current_session_id = None
        vsess._session_start_time = None


def run():
    """
    Daily housekeeping: scan the execution log for RuntimeWarning
    counts and wipe the vault database tables.
    """
    count = _count_runtime_warnings(LOG_FILE)

    if count > 0:
        logger.warning(f"RuntimeWarning scan complete: {count} warning(s) found in log")

    active_db_path = _resolve_active_db_path()
    if not os.path.isfile(active_db_path):
        logger.warning("Vault database does not exist yet — skipping wipe.")
        return

    try:
        conn = sqlite3.connect(active_db_path, timeout=15.0)
        try:
            _wipe_tables(conn)
            _prune_search_log(conn)
            _reset_in_memory_vault_state()
            logger.ok("Vault Memory and Cognitive Ledgers wiped clean.")
        finally:
            conn.close()
    except sqlite3.Error as e:
        logger.warning(f"Failed to wipe vault database: {e}")
