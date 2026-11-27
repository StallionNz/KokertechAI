"""
visualize_graph.py — Knowledge graph visualization for KokertechAI.
Provides visualize_ecosystem() to dump the current vault graph to logs.
"""

import os
import sqlite3

from config import CONFIG, DB_PATH as _CONFIG_DB_PATH
from logging_config import get_logger

logger = get_logger(name="MemoryVault")

_DEFAULT_DB_PATH = CONFIG.get("db_path") or _CONFIG_DB_PATH
DB_PATH = _DEFAULT_DB_PATH
_TRUNCATE_LIMIT = 20


def _truncate(text, limit=_TRUNCATE_LIMIT):
    """Truncate text, appending '...' if over limit."""
    s = "" if text is None else str(text)
    return s[:limit] + ("..." if len(s) > limit else "")


def _resolve_db_path() -> str:
    import sys as _sys
    if DB_PATH != _DEFAULT_DB_PATH:
        return DB_PATH
    cfg_override = CONFIG.get("db_path")
    if cfg_override:
        return cfg_override
    mv = _sys.modules.get("memory_vault")
    if mv is not None and getattr(mv, "DB_PATH", None):
        return mv.DB_PATH
    return DB_PATH


def visualize_ecosystem():
    """Log the current ecosystem graph (nodes + links + orphans)."""
    active_db = _resolve_db_path()
    if not os.path.exists(active_db):
        logger.error(f"Vault not found at {active_db}")
        return

    try:
        conn = sqlite3.connect(active_db, timeout=15.0)
        try:
            cursor = conn.cursor()

            # Fetch all nodes
            cursor.execute("SELECT id, node_type, content FROM core_memories")
            nodes = {row[0]: {"type": row[1], "content": row[2]} for row in cursor.fetchall()}

            # Fetch all links
            cursor.execute("SELECT source_id, target_id, relation_type FROM memory_links")
            links = cursor.fetchall()

        finally:
            conn.close()

        # Build set of linked node IDs
        linked_ids = set()
        for src, tgt, _ in links:
            linked_ids.add(src)
            linked_ids.add(tgt)

        # Log orphans (nodes with no relationships)
        orphans = [nid for nid in nodes if nid not in linked_ids]
        if orphans:
            orphan_contents = [_truncate(nodes[oid]["content"]) for oid in orphans]
            logger.info(f"Orphan nodes (No relationships): {', '.join(orphan_contents)}")
        else:
            logger.info("All nodes have relationships.")

        # Log each link
        for src, tgt, link_type in links:
            if src in nodes:
                src_content = _truncate(nodes[src]["content"])
            else:
                src_content = "Unknown"
            if tgt in nodes:
                tgt_content = _truncate(nodes[tgt]["content"])
            else:
                tgt_content = "Unknown"
            logger.info(
                f"  {src_content} --[{link_type}]--> {tgt_content}"
            )

    except Exception as e:  # noqa: BLE001 — visualization boundary (logged)
        logger.error(f"Ecosystem visualization failed: {e}")
