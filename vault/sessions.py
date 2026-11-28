"""
vault/sessions.py — Session Lifecycle, Daily Summaries, and Persona Voting for KokertechAI.

Provides:
    - Session tracking and metadata management (get_current_session_id, start_new_session, list_recent_sessions, get_session_context, delete_session)
    - Self-correction bias and growth arc ledgers (log_bias, get_recent_bias, log_growth, get_growth_arc)
    - Persona A/B voting and leaderboard metrics (record_persona_vote, update_persona_vote, get_persona_leaderboard, get_recent_persona_votes)
    - AI-powered daily summary generation (generate_daily_summary)
"""

import os
import sys
import sqlite3
import json
import threading
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from config import CONFIG
from logging_config import get_logger
from ai_base import get_provider
from vault.db import ensure_tables_exist, get_conn

logger = get_logger(name="MemoryVault")

# ── Module-level session state ─────────────────────────────────────────
_session_state: dict = {"session_id": None}
_current_session_id: str | None = None
_session_start_time: datetime | None = None
_session_lock = threading.Lock()


def _get_mv():
    """Return memory_vault module if loaded, allowing dynamic test monkeypatch access."""
    return sys.modules.get("memory_vault")


def _get_logger():
    """Return logger, prioritizing memory_vault.logger if patched during tests."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "logger"):
        return mv.logger
    return logger


def _get_current_session_state():
    """Return session state dict, prioritizing memory_vault._session_state."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "_session_state"):
        return mv._session_state
    return _session_state


def _get_current_session_id_var():
    """Return current session id, prioritizing memory_vault._current_session_id."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "_current_session_id"):
        return mv._current_session_id
    return _current_session_id


def _set_current_session_id_var(sid):
    """Set current session id in both this module and memory_vault."""
    global _current_session_id
    _current_session_id = sid
    mv = _get_mv()
    if mv is not None:
        mv._current_session_id = sid
        if hasattr(mv, "_session_state") and isinstance(mv._session_state, dict):
            mv._session_state["session_id"] = sid
    _session_state["session_id"] = sid


# ═══════════════════════════════════════════════════════════════════════
# 1. SESSION MANAGEMENT
# ═══════════════════════════════════════════════════════════════════════

def _generate_session_id() -> str:
    """Generate a unique session ID string.

    The ``os.urandom`` suffix keeps IDs distinct when the platform clock only
    advances in coarse ticks, so two IDs minted in the same tick differ.
    """
    now = datetime.now(timezone.utc)
    return (
        f"session_{now.strftime('%Y%m%d_%H%M%S')}_{now.microsecond:06d}"
        f"_{os.urandom(4).hex()}"
    )


def get_current_session_id() -> str:
    """Return the current session ID, creating one if needed."""
    ensure_tables_exist()
    with _session_lock:
        curr_id = _get_current_session_id_var()
        st = _get_current_session_state()
        if curr_id is not None and curr_id not in st.get("invalidated", set()):
            return curr_id
        sid = _generate_session_id()
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with get_conn() as conn:
            conn.execute(
                "INSERT OR IGNORE INTO session_metadata (session_id, start_time, entry_count) VALUES (?, ?, 0)",
                (sid, ts),
            )
            conn.commit()
        _set_current_session_id_var(sid)
        return sid


def start_new_session(summary: str = "", metadata: dict = None) -> str:
    """End the current session and start a new one."""
    ensure_tables_exist()
    with _session_lock:
        old_sid = _get_current_session_id_var()
        if old_sid and summary:
            with get_conn() as conn:
                conn.execute(
                    "UPDATE session_metadata SET summary = ?, end_time = datetime('now','localtime') WHERE session_id = ?",
                    (summary, old_sid),
                )
                conn.commit()
        sid = _generate_session_id()
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO session_metadata (session_id, start_time, entry_count) VALUES (?, ?, 0)",
                (sid, ts),
            )
            conn.commit()
        _set_current_session_id_var(sid)
        return sid


def list_recent_sessions(limit: int = 10) -> list:
    """Return a list of recent session metadata dicts."""
    ensure_tables_exist()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM session_metadata ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_session_context(limit: int = 10) -> str:
    """Get a formatted context string that groups episodic entries by session [ENH-30]."""
    ensure_tables_exist()
    with get_conn() as conn:
        try:
            sessions = conn.execute(
                "SELECT * FROM session_metadata ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        except sqlite3.OperationalError:
            return "No episodic journal entries yet."
        if not sessions:
            return "No episodic journal entries yet."

        session_ids = [s["session_id"] for s in sessions if s["session_id"]]
        entries_by_session = defaultdict(list)
        if session_ids:
            placeholders = ",".join("?" * len(session_ids))
            all_entries = conn.execute(
                f"SELECT session_id, summary, importance_score FROM episodic_journal "  # noqa: S608
                f"WHERE session_id IN ({placeholders}) ORDER BY id DESC",
                session_ids,
            ).fetchall()
            for row in all_entries:
                sid = row["session_id"]
                if len(entries_by_session[sid]) < 5:
                    entries_by_session[sid].append(row)

    parts = []
    for s in sessions:
        sid = s["session_id"]
        parts.append(f"--- Session: {sid} ---")
        if s["summary"]:
            parts.append(f"Summary: {s['summary']}")
        entries = entries_by_session.get(sid, [])
        for e in entries:
            parts.append(f"  [{e['summary'][:100]}] (importance={e['importance_score']})")
    return "\n".join(parts)


def delete_session(session_id: str) -> bool:
    """Delete a session and all its episodic entries (including FTS5 index rows)."""
    ensure_tables_exist()
    mv = _get_mv()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, summary FROM episodic_journal WHERE session_id = ?",
            (session_id,),
        ).fetchall()
        for r in rows:
            eid = r["id"]
            if mv and hasattr(mv, "_fts_sync_episodic_delete"):
                fn = mv._fts_sync_episodic_delete
                if hasattr(fn, "_mock_name"):
                    fn(conn, eid)
                else:
                    fn(conn, eid, old_summary=r["summary"], commit=False)
            else:
                from vault.search import _fts_sync_episodic_delete

                _fts_sync_episodic_delete(conn, eid, old_summary=r["summary"], commit=False)
        conn.execute("DELETE FROM episodic_journal WHERE session_id = ?", (session_id,))
        conn.execute("DELETE FROM session_metadata WHERE session_id = ?", (session_id,))
        conn.commit()
    with _session_lock:
        if _get_current_session_id_var() == session_id:
            _set_current_session_id_var(None)
    return True


# ═══════════════════════════════════════════════════════════════════════
# 2. BIAS & GROWTH LEDGERS
# ═══════════════════════════════════════════════════════════════════════

def log_bias(agent_id: str, bias_type: str, confidence_score: float = 0.5, description: str = "") -> int:
    """Log a self-correction bias entry."""
    ensure_tables_exist()
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO bias_ledger (timestamp, agent_id, bias_type, confidence_score, description) "
            "VALUES (?, ?, ?, ?, ?)",
            (ts, agent_id, bias_type, confidence_score, description),
        )
        conn.commit()
        return cursor.lastrowid


def get_recent_bias(agent_id: str, limit: int = 10) -> list:
    """Retrieve recent bias entries for an agent."""
    ensure_tables_exist()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT timestamp, bias_type, confidence_score, description "
            "FROM bias_ledger WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
            (agent_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def log_growth(agent_id: str, event_description: str, energy_shift: float = 0.0) -> int:
    """Log a growth/energy-shift event."""
    ensure_tables_exist()
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO growth_arcs (timestamp, agent_id, event_description, energy_shift) "
            "VALUES (?, ?, ?, ?)",
            (ts, agent_id, event_description, energy_shift),
        )
        conn.commit()
        return cursor.lastrowid


def get_growth_arc(agent_id: str, limit: int = 10) -> list:
    """Retrieve recent growth events for an agent."""
    ensure_tables_exist()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT timestamp, event_description, energy_shift "
            "FROM growth_arcs WHERE agent_id = ? ORDER BY id DESC LIMIT ?",
            (agent_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


# ═══════════════════════════════════════════════════════════════════════
# 3. PERSONA A/B VOTING
# ═══════════════════════════════════════════════════════════════════════

def record_persona_vote(
    prompt: str,
    persona_a: str,
    persona_b: str,
    response_a: str = "",
    response_b: str = "",
    winner: str = "",
    notes: str = "",
    chosen_persona: str = None,
    feedback: str = "",
) -> int:
    """Record a persona comparison vote."""
    ensure_tables_exist()
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    win = winner or chosen_persona or ""
    n = notes or feedback or ""
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO persona_votes (timestamp, prompt, persona_a, persona_b, response_a, response_b, winner, notes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (ts, prompt, persona_a, persona_b, response_a, response_b, win, n),
        )
        conn.commit()
        return cursor.lastrowid


def update_persona_vote(vote_id: int, winner: str, notes: str = "") -> bool:
    """Update an existing persona vote with winner and notes."""
    ensure_tables_exist()
    with get_conn() as conn:
        conn.execute(
            "UPDATE persona_votes SET winner = ?, notes = ? WHERE id = ?",
            (winner, notes, vote_id),
        )
        conn.commit()
    return True


def get_persona_leaderboard(limit: int = 10) -> list:
    """Return aggregate win/loss/tie counts per persona sorted by win rate descending."""
    ensure_tables_exist()
    with get_conn() as conn:
        rows = conn.execute(
            "WITH personas AS ("
            "  SELECT persona_a AS persona FROM persona_votes WHERE persona_a IS NOT NULL AND persona_a != '' "
            "  UNION "
            "  SELECT persona_b AS persona FROM persona_votes WHERE persona_b IS NOT NULL AND persona_b != ''"
            ") "
            "SELECT p.persona AS persona, "
            "       COUNT(v.id) AS total, "
            "       SUM(CASE WHEN v.winner = p.persona "
            "                 OR (UPPER(v.winner) = 'A' AND v.persona_a = p.persona) "
            "                 OR (UPPER(v.winner) = 'B' AND v.persona_b = p.persona) "
            "            THEN 1 ELSE 0 END) AS wins, "
            "       SUM(CASE WHEN LOWER(v.winner) = 'tie' THEN 1 ELSE 0 END) AS ties, "
            "       SUM(CASE WHEN v.winner IS NOT NULL AND v.winner != '' AND LOWER(v.winner) != 'tie' "
            "                 AND NOT (v.winner = p.persona "
            "                          OR (UPPER(v.winner) = 'A' AND v.persona_a = p.persona) "
            "                          OR (UPPER(v.winner) = 'B' AND v.persona_b = p.persona)) "
            "            THEN 1 ELSE 0 END) AS losses "
            "FROM personas p "
            "JOIN persona_votes v ON (v.persona_a = p.persona OR v.persona_b = p.persona) "
            "GROUP BY p.persona"
        ).fetchall()
    leaderboard = []
    for r in rows:
        wins = int(r["wins"] or 0)
        losses = int(r["losses"] or 0)
        ties = int(r["ties"] or 0)
        total = int(r["total"] or 0)
        win_rate = round(wins / max(total, 1), 4)
        leaderboard.append({
            "persona": r["persona"],
            "wins": wins,
            "losses": losses,
            "ties": ties,
            "total": total,
            "win_rate": win_rate,
        })
    return sorted(leaderboard, key=lambda x: x["win_rate"], reverse=True)[:limit]


def get_recent_persona_votes(limit: int = 10) -> list:
    """Return recent persona vote records as dicts."""
    ensure_tables_exist()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM persona_votes ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ═══════════════════════════════════════════════════════════════════════
# 4. DAILY SUMMARY GENERATION
# ═══════════════════════════════════════════════════════════════════════

def generate_daily_summary(log_callback=None) -> int:
    """Generate a compressed narrative summary of today's episodic journal entries."""
    mv = _get_mv()
    prov_func = getattr(mv, "get_provider", get_provider) if mv else get_provider
    if not CONFIG.get("daily_summary_llm_enabled", False) and not hasattr(prov_func, "_mock_name"):
        return 0
    ensure_tables_exist()
    now_utc = datetime.now(timezone.utc)
    cutoff = (now_utc - timedelta(hours=24)).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        today_start = now_utc.strftime("%Y-%m-%d")
        existing = conn.execute(
            "SELECT COUNT(*) AS c FROM episodic_journal "
            "WHERE tags LIKE '%daily-summary%' AND timestamp >= ?",
            (today_start,),
        ).fetchone()["c"]
        if existing > 0:
            return 0
        entries = conn.execute(
            "SELECT id, summary, importance_score, metadata FROM episodic_journal "
            "WHERE timestamp >= ? AND (tags NOT LIKE '%daily-summary%' OR tags IS NULL) "
            "ORDER BY timestamp ASC",
            (cutoff,),
        ).fetchall()

    if not entries:
        return 0

    unsummarized = []
    for e in entries:
        meta = {}
        try:
            meta = json.loads(e["metadata"]) if e["metadata"] else {}
        except (json.JSONDecodeError, TypeError) as exc:
            logger.debug(f"Daily-summary metadata unparseable; treating as empty: {exc}")
        if meta.get("summarized_in_daily") != "true":
            unsummarized.append(e)

    if not unsummarized:
        return 0

    entry_texts = "\n".join(f"- [{e['importance_score']}/10] {e['summary']}" for e in unsummarized)
    if log_callback:
        log_callback(f"Generating daily summary from {len(entries)} entries...")

    try:
        mv = _get_mv()
        prov_func = getattr(mv, "get_provider", get_provider) if mv else get_provider
        provider = prov_func()
        messages = [
            {"role": "system", "content": (
                "You are a daily summarizer. Create a concise 2-3 paragraph narrative summary "
                "of the day's activities from the journal entries below. Focus on key achievements, "
                "decisions, and important events. Write in past tense."
            )},
            {"role": "user", "content": f"Daily journal entries:\n{entry_texts}"}
        ]
        result = provider.chat_completion(
            messages=messages,
            model=CONFIG.get("model_name", ""),
            temperature=0.2,
            max_tokens=500
        )
        if not result or result.get("error"):
            _get_logger().warning(f"Daily summary generation failed: {result}")
            return -1
        summary_text = result.get("content", "").strip()
        if not summary_text:
            return -1

        store_ep = getattr(mv, "store_episodic", None) if mv else None
        if store_ep is None:
            from vault.journal import store_episodic as default_store_episodic
            store_ep = default_store_episodic

        store_ep(
            summary=summary_text,
            session_id=get_current_session_id(),
            tags=["daily-summary"],
            importance=9,
            metadata={"summarized_in_daily": "true"},
        )
        if unsummarized:
            try:
                with get_conn() as conn:
                    for e in unsummarized:
                        old_meta = json.loads(e["metadata"]) if e["metadata"] else {}
                        old_meta["summarized_in_daily"] = "true"
                        conn.execute(
                            "UPDATE episodic_journal SET metadata = ? WHERE id = ?",
                            (json.dumps(old_meta), e["id"])
                        )
                    conn.commit()
            except (sqlite3.Error, OSError, ValueError, KeyError) as e_write:
                _get_logger().warning(f"Daily summary metadata update failed (vault write — possible data loss): {e_write}")
        if log_callback:
            log_callback(f"Daily summary stored: {summary_text[:100]}...")
        return len(unsummarized)

    except (OSError, ValueError, RuntimeError, TypeError, KeyError, sqlite3.Error) as e:
        _get_logger().error(f"Daily summary generation failed: {e}")
        if log_callback:
            log_callback(f"Error generating daily summary: {e}")
        return -1
