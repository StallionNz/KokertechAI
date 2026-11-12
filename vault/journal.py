"""
vault/journal.py -- Tier 2 Episodic Journal for KokertechAI.

Manages session-scoped journal summaries, recent entries lookup,
search with FTS5/fallback, importance consolidation, and
importance/recency-weighted context generation.
"""

from __future__ import annotations

import json
import math
import sqlite3
import sys
from datetime import datetime, timedelta, timezone

from logging_config import get_logger
from vault.db import (
    _ensure_promoted_column,
    auto_checkpoint_wal,
    ensure_tables_exist,
    get_conn,
)

logger = get_logger(name="MemoryVault.Journal")


def _get_mv():
    """Retrieve parent memory_vault module for cross-domain calls."""
    return sys.modules.get("memory_vault")


def store_episodic(
    summary: str,
    session_id: str = None,
    tags: list = None,
    metadata: dict = None,
    importance: int = 5,
) -> int:
    """Store an episodic journal entry.

    Returns the new entry ID.
    """
    ensure_tables_exist()
    if session_id is None:
        mv = _get_mv()
        session_id = mv.get_current_session_id() if mv else None
    tags_json = json.dumps(tags or [])
    meta_json = json.dumps(metadata or {})
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO episodic_journal (timestamp, session_id, summary, tags, importance_score, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (ts, session_id, summary, tags_json, importance, meta_json),
        )
        eid = cursor.lastrowid
        # Update session entry count inside the same transaction
        conn.execute(
            "UPDATE session_metadata SET entry_count = entry_count + 1 WHERE session_id = ?",
            (session_id,),
        )
        conn.commit()
        # FTS sync (inside with block while conn is open)
        mv = _get_mv()
        if mv and hasattr(mv, "_fts_sync_episodic_insert"):
            mv._fts_sync_episodic_insert(conn, eid, summary)
        else:
            from vault.search import _fts_sync_episodic_insert

            _fts_sync_episodic_insert(conn, eid, summary)
    return eid


def search_episodic(query: str, top_k: int = 5) -> list:
    """Search episodic journal entries.

    Uses FTS5 when available, falls back to simple substring matching.
    Returns a list of tuples: ``(id, 'episodic', summary, score)``.
    """
    ensure_tables_exist()
    mv = _get_mv()
    if mv and hasattr(mv, "fts5_search"):
        try:
            fts_results = mv.fts5_search(query, top_k)
            episodic_results = [
                (r[0], "episodic", r[2], r[3])
                for r in fts_results
                if r[1] == "episodic"
            ]
            if episodic_results:
                return episodic_results
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
            logger.debug(
                f"FTS5 episodic search failed, falling back to substring matching: {e}"
            )

    # Fallback: substring matching
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, summary, importance_score FROM episodic_journal "
            "WHERE INSTR(LOWER(summary), LOWER(?)) > 0 "
            "ORDER BY importance_score DESC, id DESC LIMIT ?",
            (query, top_k),
        ).fetchall()
    return [
        (r["id"], "episodic", r["summary"], float(r["importance_score"]) / 10.0)
        for r in rows
    ]


def get_recent_episodic(limit: int = 10, session_id: str = None) -> list:
    """Return the most recent episodic journal entries as dicts.

    Each dict has keys: id, timestamp, session_id, summary, tags,
    importance_score, metadata.
    """
    ensure_tables_exist()
    with get_conn() as conn:
        if session_id:
            rows = conn.execute(
                "SELECT * FROM episodic_journal WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM episodic_journal ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
    result = []
    for r in rows:
        d = dict(r)
        try:
            d["tags"] = json.loads(d.get("tags", "[]"))
        except (json.JSONDecodeError, TypeError):
            d["tags"] = []
        result.append(d)
    return result


def consolidate_episodic(
    importance_threshold: int = 6, max_age_days: int = 7
) -> int:
    """Promote high-importance or old episodic entries to core_memories.

    Entries with importance_score >= importance_threshold or timestamp
    older than max_age_days are copied to core_memories with a
    '[EPISODIC:]' prefix. Returns the count of entries promoted.
    """
    ensure_tables_exist()
    _ensure_promoted_column()
    cutoff = (datetime.now(timezone.utc) - timedelta(days=max_age_days)).strftime(
        "%Y-%m-%d %H:%M:%S"
    )
    mv = _get_mv()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, summary, importance_score FROM episodic_journal "
            "WHERE promoted = 0 "
            "AND (importance_score >= ? OR timestamp < ?)",
            (importance_threshold, cutoff),
        ).fetchall()
        count = 0
        for r in rows:
            content = f"[EPISODIC: {r['summary']}]"
            try:
                if mv and hasattr(mv, "store_memory"):
                    mv.store_memory(
                        content,
                        node_type="episodic",
                        importance=r["importance_score"],
                    )
            except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
                logger.warning(
                    f"Consolidation failed for episodic #{r['id']}: {e}"
                )
                continue
            conn.execute(
                "UPDATE episodic_journal SET promoted = 1 WHERE id = ?",
                (r["id"],),
            )
            conn.commit()
            count += 1
    if count > 0:
        auto_checkpoint_wal()
    return count


def calculate_temporal_decay(
    timestamp: str | datetime | float | int,
    half_life_hours: float = 24.0,
    now: datetime | None = None,
) -> float:
    """Calculate exponential temporal decay multiplier in [0.0, 1.0] [ENH-31].

    Args:
        timestamp: Event creation timestamp as string (ISO or YYYY-MM-DD HH:MM:SS),
            datetime object, or unix epoch float/int.
        half_life_hours: Exponential decay half-life in hours (default 24.0).
        now: Reference timestamp. When provided by batch loops, ensures single
            reference syscall and deterministic decay across all records.

    Returns:
        Float decay multiplier between 0.0 and 1.0.
    """
    if timestamp is None:
        return 1.0
    if now is None:
        now = datetime.now(timezone.utc)
    try:
        if isinstance(timestamp, (int, float)):
            ts = datetime.fromtimestamp(timestamp, tz=timezone.utc)
        elif isinstance(timestamp, datetime):
            ts = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
        elif isinstance(timestamp, str):
            c_str = str(timestamp).strip()
            if not c_str:
                return 1.0
            if "T" in c_str:
                ts = datetime.fromisoformat(c_str.replace("Z", "+00:00"))
            else:
                ts = datetime.strptime(c_str[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        else:
            return 1.0

        hours_ago = max(0.0, (now - ts).total_seconds() / 3600.0)
        return float(math.exp(-hours_ago / max(float(half_life_hours), 0.001)))
    except (ValueError, TypeError, OverflowError, OSError):
        return 1.0


def get_episodic_context(
    limit: int = 10, session_id: str = None, query: str = ""
) -> str:
    """Get a formatted context string with importance-weighted and
    optionally query-relevant episodic entries.

    Composite score formula:
        score = 0.5 * (importance / 10) + 0.3 * exp(-hours_ago / 24) + 0.2 * query_relevance
    """
    ensure_tables_exist()
    with get_conn() as conn:
        if session_id:
            rows = conn.execute(
                "SELECT * FROM episodic_journal WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit * 2),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM episodic_journal ORDER BY id DESC LIMIT ?",
                (limit * 2,),
            ).fetchall()
    if not rows:
        return "No episodic journal entries yet."

    now = datetime.now(timezone.utc)
    scored = []
    for r in rows:
        d = dict(r)
        timestamp_str = d.get("timestamp", "")
        recency_factor = calculate_temporal_decay(timestamp_str, half_life_hours=24.0, now=now)
        importance = d.get("importance_score", 5)
        summary = d.get("summary", "")

        # Composite score
        importance_score = 0.5 * (importance / 10.0)
        recency_score = 0.3 * recency_factor
        query_score = 0.0
        if query:
            query_terms = query.lower().split()
            summary_lower = summary.lower()
            matches = sum(1 for t in query_terms if t in summary_lower)
            query_score = 0.2 * (matches / max(len(query_terms), 1))
        total_score = importance_score + recency_score + query_score
        scored.append((total_score, summary, importance))

    scored.sort(key=lambda x: x[0], reverse=True)
    scored = scored[:limit]

    parts = []
    for score, summary, importance in scored:
        parts.append(f"{summary} (importance={importance}, score={score:.2f})")
    return "\n".join(parts)
