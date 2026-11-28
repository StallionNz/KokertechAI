"""
vault/search.py — Vector, FTS5, and Hybrid Search Layer for KokertechAI.

Provides:
    - Pure vector search via cached embedding matrix (_search_vectors_by_embedding, semantic_search)
    - Full-text search via SQLite FTS5 (fts5_search, rebuild_fts_index, check_fts_health)
    - FTS synchronization hooks (_fts_sync_core_*, _fts_sync_episodic_*)
    - Reciprocal Rank Fusion hybrid search (hybrid_search, adaptive_alpha)
    - Query expansion, snippet extraction, and result deduplication
    - Cross-encoder reranker with fallback diagnostics
    - Global multi-tier search (global_search, search_explanation)
"""

import sys
import threading
import sqlite3
import os
import re
import json
import math
import time
import heapq
import importlib.util
from datetime import datetime, timezone
from typing import Any, Optional
from collections import defaultdict

try:
    import numpy as np
except ImportError:
    np = None

from config import CONFIG
from logging_config import get_logger
from vault.db import ensure_tables_exist, get_conn
from vault.core import _get_vector_matrix, _decode_embedding

logger = get_logger(name="MemoryVault")

# ── Module-level flags & state ─────────────────────────────────────────
_FTS_SYNC_ENABLED: bool = True
_CROSS_ENCODER_WARNED: bool = False
_cross_encoder_cache: dict = {}
_cross_encoder_cache_name = None


def _get_mv():
    """Return memory_vault module if loaded, allowing dynamic test monkeypatch access."""
    return sys.modules.get("memory_vault")


def _days_old(ts, now: Optional[datetime] = None) -> float:
    """Compute days elapsed since timestamp `ts` relative to `now` (defaulting to UTC now)."""
    if ts is None or isinstance(ts, bool):
        return 0.0
    if now is None:
        now = datetime.now(timezone.utc)
    try:
        if isinstance(ts, (int, float)):
            dt = datetime.fromtimestamp(ts, tz=timezone.utc)
        elif isinstance(ts, str):
            s = ts.strip()
            if "T" in s:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            elif len(s) >= 19 and s[4:5] == "-" and s[7:8] == "-":
                dt = datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            else:
                return 0.0
        else:
            return 0.0
        return max(0.0, (now - dt).total_seconds() / 86400.0)
    except (ValueError, TypeError, IndexError, OverflowError, OSError):
        return 0.0


def _get_logger():
    """Return logger, prioritizing memory_vault.logger if patched during tests."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "logger"):
        return mv.logger
    return logger


def _get_config():
    """Return CONFIG, prioritizing memory_vault.CONFIG if patched during tests."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "CONFIG"):
        return mv.CONFIG
    return CONFIG


def _get_util():
    """Return importlib.util, prioritizing memory_vault.importlib.util if patched."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "importlib") and hasattr(mv.importlib, "util"):
        return mv.importlib.util
    return importlib.util


def _get_warned() -> bool:
    """Check _CROSS_ENCODER_WARNED flag, honoring memory_vault attribute if patched."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "_CROSS_ENCODER_WARNED"):
        return bool(mv._CROSS_ENCODER_WARNED)
    return _CROSS_ENCODER_WARNED


def _set_warned(val: bool) -> None:
    """Set _CROSS_ENCODER_WARNED flag on both this module and memory_vault."""
    global _CROSS_ENCODER_WARNED
    _CROSS_ENCODER_WARNED = val
    mv = _get_mv()
    if mv is not None:
        mv._CROSS_ENCODER_WARNED = val


def _is_fts_sync_enabled() -> bool:
    """Check _FTS_SYNC_ENABLED flag, honoring memory_vault attribute if set."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "_FTS_SYNC_ENABLED"):
        return bool(mv._FTS_SYNC_ENABLED)
    return _FTS_SYNC_ENABLED


def _call_get_embedding(query):
    """Retrieve embedding vector, delegating to memory_vault or vault.core."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "_get_embedding"):
        return mv._get_embedding(query)
    from vault.core import _get_embedding as core_get_embedding
    return core_get_embedding(query)


# ═══════════════════════════════════════════════════════════════════════
# 1. VECTOR SEARCH
# ═══════════════════════════════════════════════════════════════════════

def _search_vectors_by_embedding(query_emb, top_k: int) -> list:
    """Two-phase vector search: matrix-vector product, then fetch content.

    Replaces the per-row ``_cosine_similarity`` Python loop (Sprint 19.8).
    Cached rows are pre-normalized (see ``_get_vector_matrix``), so the
    score is ``unit_row @ (q / |q|)`` — exactly cosine, computed in ONE
    matrix pass per query. Returns ``[(id, 'core', content, score)]``
    sorted by descending score.
    """
    if np is None or query_emb is None:
        return []
    mv = _get_mv()
    get_vm = getattr(mv, "_get_vector_matrix", _get_vector_matrix) if mv else _get_vector_matrix
    ids, matrix, _dims = get_vm()
    if ids is None or matrix.size == 0:
        return []
    q = np.asarray(query_emb, dtype=np.float32)
    if q.ndim != 1 or q.shape[0] != matrix.shape[1]:
        return []
    if not np.all(np.isfinite(q)):
        return []
    q_norm = float(np.linalg.norm(q))
    if not np.isfinite(q_norm) or q_norm == 0.0:
        return []
    q = q / q_norm
    scores = matrix @ q
    if not np.all(np.isfinite(scores)):
        scores = np.nan_to_num(scores, nan=-np.inf, posinf=1.0, neginf=-np.inf)
    if top_k < scores.shape[0]:
        top_idx = np.argpartition(-scores, top_k)[:top_k]
    else:
        top_idx = np.arange(scores.shape[0])
    top_idx = top_idx[np.argsort(-scores[top_idx])]
    top_ids = ids[top_idx].tolist()
    if not top_ids:
        return []
    placeholders = ",".join("?" * len(top_ids))
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT id, node_type, content FROM core_memories WHERE id IN ({placeholders})",  # noqa: S608
            top_ids,
        ).fetchall()
    by_id = {r["id"]: (r["node_type"], r["content"]) for r in rows}
    return [
        (mem_id, by_id[mem_id][0], by_id[mem_id][1], float(scores[idx]))
        for idx, mem_id in zip(top_idx.tolist(), top_ids, strict=False)
        if mem_id in by_id
    ]


def _cosine_similarity(a, b) -> float:
    """Compute cosine similarity between two vectors.

    REGRESSION GUARD for the decode-compatibility invariant: ``b`` may be
    a JSON string (legacy rows) or raw bytes (2.1.0+ rows); both must
    score identically for identical vectors.
    """
    if np is None:
        return 0.0
    try:
        if isinstance(a, str):
            a = json.loads(a)
        a_arr = np.asarray(a, dtype=np.float32)
        mv = _get_mv()
        decode_emb = getattr(mv, "_decode_embedding", _decode_embedding) if mv else _decode_embedding
        b_arr = decode_emb(b)
        if b_arr is None or a_arr.shape != b_arr.shape:
            return 0.0
        norm_a = np.linalg.norm(a_arr)
        norm_b = np.linalg.norm(b_arr)
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return float(np.dot(a_arr, b_arr) / (norm_a * norm_b))
    except (ValueError, TypeError, json.JSONDecodeError, RuntimeError) as e:
        _get_logger().debug(f"_cosine_similarity failed (graceful fallback to 0.0): {e}")
        return 0.0


def vectorized_cosine_similarity(query_emb: Any, vectors: Any) -> np.ndarray:
    """Compute vectorized cosine similarity between a query vector and a matrix of candidate vectors [ENH-47].

    Computes normalized dot-product across all rows in a single BLAS matrix-vector operation,
    accelerating bulk similarity evaluations.

    Args:
        query_emb: 1D query vector (list, ndarray, or JSON string).
        vectors: 2D array or list of candidate vectors of shape (N, D).

    Returns:
        1D float32 numpy array of cosine similarity scores of length N.
    """
    if np is None or query_emb is None or vectors is None:
        return np.array([], dtype=np.float32)
    try:
        if isinstance(query_emb, str):
            query_emb = json.loads(query_emb)
        q = np.asarray(query_emb, dtype=np.float32)
        if q.ndim != 1:
            q = q.ravel()
        mat = np.asarray(vectors, dtype=np.float32)
        if mat.ndim == 1:
            mat = mat.reshape(1, -1)
        if mat.ndim != 2 or mat.shape[1] != q.shape[0] or mat.shape[0] == 0:
            return np.zeros(mat.shape[0] if mat.ndim == 2 else 0, dtype=np.float32)

        q_norm = float(np.linalg.norm(q))
        if q_norm == 0.0:
            return np.zeros(mat.shape[0], dtype=np.float32)

        mat_norms = np.linalg.norm(mat, axis=1)
        zero_mask = mat_norms == 0.0
        safe_norms = np.where(zero_mask, 1.0, mat_norms)

        scores = np.dot(mat, q) / (safe_norms * q_norm)
        scores[zero_mask] = 0.0
        return scores.astype(np.float32, copy=False)
    except (ValueError, TypeError, json.JSONDecodeError, RuntimeError) as e:
        _get_logger().debug(f"vectorized_cosine_similarity failed (fallback to zeros): {e}")
        return np.array([], dtype=np.float32)


def log_search_query(query: str, results_count: int, latency_ms: float) -> bool:
    """Record search query telemetry into the SQLite search_log table [EXT-15]."""
    try:
        log_search(query=query, result_count=int(results_count), latency_ms=float(latency_ms))
        return True
    except (sqlite3.Error, OSError, ValueError, TypeError) as e:
        _get_logger().debug(f"Failed to record search analytics: {e}")
        return False


def semantic_search(query: str, top_k: int = 5, candidate_limit: int = 50) -> list:
    """Search across long-term memory using hybrid search (Sprint 13).

    When ``CONFIG["hybrid_search_enabled"]`` is True (default), this
    delegates to :func:`hybrid_search` which combines vector cosine
    similarity with FTS5 keyword matching via Reciprocal Rank Fusion.

    When hybrid search is disabled or FTS is unavailable, falls back
    to the original pure-vector approach.

    Returns a list of tuples: ``(id, node_type, content, score)`` sorted
    by descending relevance. Records telemetry when search_analytics_enabled is True [EXT-15].
    """
    ensure_tables_exist()
    cfg = _get_config()
    if cfg.get("fts_rebuild_on_start", False):
        init_search()
    start_time = time.perf_counter()
    results = None
    hybrid_enabled = cfg.get("hybrid_search_enabled", True)
    if hybrid_enabled:
        try:
            alpha = adaptive_alpha(query)
            results = hybrid_search(query, top_k, alpha, candidate_limit)
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            _get_logger().debug(f"hybrid_search failed, falling back to pure vector search: {e}")

    if results is None:
        # Fallback: pure vector search
        query_emb = _call_get_embedding(query)
        if query_emb is None:
            # No embeddings available — return recent memories sorted by importance
            with get_conn() as conn:
                rows = conn.execute(
                    "SELECT id, content, node_type, importance_score FROM core_memories "
                    "ORDER BY importance_score DESC, timestamp DESC LIMIT ?",
                    (top_k,)
                ).fetchall()
            results = [(r["id"], r["node_type"], r["content"], float(r["importance_score"]) / 10.0) for r in rows]
        else:
            # Vector search — Sprint 19.8 two-phase fast path
            vec_res = _search_vectors_by_embedding(query_emb, candidate_limit)
            if vec_res:
                imp_boost = 0.1 * (cfg.get("default_importance", 5) / 10.0)
                scored = [(rid, ntype, content, score + imp_boost)
                          for (rid, ntype, content, score) in vec_res]
                scored.sort(key=lambda x: x[3], reverse=True)
                results = scored[:top_k]
            else:
                # Fallback (no embeddings / dim mismatch): importance-ordered recents.
                with get_conn() as conn:
                    rows = conn.execute(
                        "SELECT id, content, node_type, importance_score FROM core_memories "
                        "ORDER BY importance_score DESC, timestamp DESC LIMIT ?",
                        (top_k,)
                    ).fetchall()
                results = [(r["id"], r["node_type"], r["content"], float(r["importance_score"]) / 10.0) for r in rows]

    if cfg.get("search_analytics_enabled", False):
        latency_ms = round((time.perf_counter() - start_time) * 1000.0, 2)
        log_search_query(query, len(results), latency_ms)

    return results


# ═══════════════════════════════════════════════════════════════════════
# 2. FTS5 SYNCHRONIZATION HOOKS & HEALTH
# ═══════════════════════════════════════════════════════════════════════

def _fts_sync_core_insert(conn, row_id: int, content: str, commit: bool = True):
    """Insert a row into core_memories_fts after a core_memories INSERT."""
    if not _is_fts_sync_enabled():
        return
    try:
        conn.execute(
            "INSERT INTO core_memories_fts (rowid, content) VALUES (?, ?)",
            (row_id, content)
        )
        if commit:
            conn.commit()
    except sqlite3.OperationalError as e:
        _get_logger().warning(f"_fts_sync_core_insert failed for row {row_id}: {e}")


_FTS_TABLES = {
    "core_memories_fts": ("core_memories", "content", "id"),
    "episodic_journal_fts": ("episodic_journal", "summary", "id"),
}


def _fts_row_indexed(conn, fts_table: str, row_id: int) -> Optional[bool]:
    """Return whether *row_id* is present in an external-content FTS5 index.

    Uses the FTS5 ``<table>_docsize`` shadow table, which holds exactly one
    row per indexed document. Returns None when the shadow table is not
    available (e.g. ``columnsize=0`` or FTS5 missing) so callers can fall
    back to the legacy delete path.

    Issuing an external-content ``'delete'`` command for a rowid that was
    never indexed corrupts the index ("database disk image is malformed"),
    so deletes must be skipped for unindexed rows.
    """
    if fts_table not in _FTS_TABLES:
        raise ValueError(f"Unknown FTS table: {fts_table}")
    try:
        row = conn.execute(
            f"SELECT 1 FROM {fts_table}_docsize WHERE id = ?", (row_id,)  # noqa: S608 — fts_table validated against _FTS_TABLES (raises otherwise)
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    return row is not None


def _fts_remove_row(conn, fts_table: str, row_id: int, old_value: Optional[str]) -> None:
    """Remove *row_id* from an external-content FTS5 index if it is indexed."""
    content_table, column, key = _FTS_TABLES[fts_table]
    indexed = _fts_row_indexed(conn, fts_table, row_id)
    if indexed is False:
        return
    value = old_value
    if value is None:
        try:
            row = conn.execute(
                f"SELECT {column} FROM {content_table} WHERE {key} = ?", (row_id,)  # noqa: S608 — table, column and key come from the _FTS_TABLES allowlist
            ).fetchone()
            if row is not None:
                value = row[0]
        except sqlite3.OperationalError:
            value = None
    if value is not None:
        try:
            conn.execute(
                f"INSERT INTO {fts_table}({fts_table}, rowid, {column}) VALUES('delete', ?, ?)",
                (row_id, value),
            )
            return
        except sqlite3.DatabaseError as exc:
            _get_logger().debug(f"_fts_remove_row special delete failed for row {row_id}; falling back to plain DELETE: {exc}")
    conn.execute(f"DELETE FROM {fts_table} WHERE rowid = ?", (row_id,))  # noqa: S608 — fts_table validated against _FTS_TABLES (raises otherwise)


def _fts_sync_core_delete(
    conn, row_id: int, old_content: Optional[str] = None, commit: bool = True
):
    """Remove a row from core_memories_fts before (or with explicit content after) a core_memories DELETE."""
    if not _is_fts_sync_enabled():
        return
    try:
        _fts_remove_row(conn, "core_memories_fts", row_id, old_content)
        if commit:
            conn.commit()
    except sqlite3.OperationalError as e:
        _get_logger().warning(f"core_memories_fts delete failed for row {row_id}: {e}")
        if not commit:
            raise


def _fts_sync_core_update(
    conn, row_id: int, old_content: Optional[str], new_content: str, commit: bool = True
):
    """Update core_memories_fts within the core_memories UPDATE transaction."""
    if not _is_fts_sync_enabled():
        return
    try:
        # Preserve empty string "" old_content so FTS5 deletes using "" instead of re-reading mutated content.
        _fts_remove_row(conn, "core_memories_fts", row_id, old_content)
        conn.execute(
            "INSERT INTO core_memories_fts (rowid, content) VALUES (?, ?)",
            (row_id, new_content),
        )
        if commit:
            conn.commit()
    except sqlite3.DatabaseError as e:
        _get_logger().warning(f"_fts_sync_core_update failed for row {row_id}: {e}")
        if not commit:
            raise


def _fts_sync_episodic_insert(conn, row_id: int, summary: str, commit: bool = True):
    """Insert a row into episodic_journal_fts inside the journal INSERT transaction.

    ``commit=False`` means the CALLER owns the transaction: a failure is
    re-raised so the caller can roll the journal row back. Swallowing it there
    is what left an entry stored but permanently unsearchable.
    """
    if not _is_fts_sync_enabled():
        return
    try:
        conn.execute(
            "INSERT INTO episodic_journal_fts (rowid, summary) VALUES (?, ?)",
            (row_id, summary)
        )
        if commit:
            conn.commit()
    except sqlite3.OperationalError as e:
        _get_logger().warning(f"episodic_journal_fts insert failed for row {row_id}: {e}")
        if not commit:
            raise


def _fts_sync_episodic_delete(
    conn, row_id: int, old_summary: Optional[str] = None, commit: bool = True
):
    """Remove a row from episodic_journal_fts before (or with explicit summary after) an episodic_journal DELETE."""
    if not _is_fts_sync_enabled():
        return
    try:
        _fts_remove_row(conn, "episodic_journal_fts", row_id, old_summary)
        if commit:
            conn.commit()
    except sqlite3.OperationalError as e:
        _get_logger().warning(f"episodic_journal_fts delete failed for row {row_id}: {e}")
        if not commit:
            raise


def _fts_sync_episodic_update(
    conn, row_id: int, old_summary: Optional[str], new_summary: str, commit: bool = True
):
    """Update episodic_journal_fts within the episodic_journal UPDATE transaction."""
    if not _is_fts_sync_enabled():
        return
    try:
        # Preserve empty string "" old_summary so FTS5 deletes using "" instead of re-reading mutated summary.
        _fts_remove_row(conn, "episodic_journal_fts", row_id, old_summary)
        conn.execute(
            "INSERT INTO episodic_journal_fts (rowid, summary) VALUES (?, ?)",
            (row_id, new_summary),
        )
        if commit:
            conn.commit()
    except sqlite3.DatabaseError as e:
        _get_logger().warning(f"_fts_sync_episodic_update failed for row {row_id}: {e}")
        if not commit:
            raise


def rebuild_fts_index():
    """Rebuild FTS5 index from core_memories and episodic_journal content.

    Called on first use if FTS tables are empty, and as a fallback
    when sync issues are suspected. Safe to call multiple times.
    """
    ensure_tables_exist(force=True)
    with get_conn() as conn:
        try:
            conn.execute("INSERT INTO core_memories_fts(core_memories_fts) VALUES('rebuild')")
            conn.execute("INSERT INTO episodic_journal_fts(episodic_journal_fts) VALUES('rebuild')")
            conn.commit()
            _get_logger().info("FTS index rebuilt successfully")
        except sqlite3.OperationalError as e:
            _get_logger().warning(f"FTS rebuild failed: {e}")


def check_fts_health() -> dict:
    """Check row count consistency between source tables and FTS5 index tables."""
    ensure_tables_exist()
    res = {
        "healthy": True,
        "core_count": 0,
        "fts_core_count": 0,
        "core_diff": 0,
        "episodic_count": 0,
        "fts_episodic_count": 0,
        "episodic_diff": 0,
        "error": None,
    }
    try:
        with get_conn() as conn:
            c1 = conn.execute("SELECT COUNT(*) FROM core_memories").fetchone()[0]
            c2_row = conn.execute("SELECT COUNT(*) FROM core_memories_fts_docsize").fetchone()
            c2 = c2_row[0] if c2_row else 0

            e1 = conn.execute("SELECT COUNT(*) FROM episodic_journal").fetchone()[0]
            e2_row = conn.execute("SELECT COUNT(*) FROM episodic_journal_fts_docsize").fetchone()
            e2 = e2_row[0] if e2_row else 0

            res["core_count"] = c1
            res["fts_core_count"] = c2
            res["core_diff"] = abs(c1 - c2)
            res["episodic_count"] = e1
            res["fts_episodic_count"] = e2
            res["episodic_diff"] = abs(e1 - e2)
            if res["core_diff"] > 0 or res["episodic_diff"] > 0:
                res["healthy"] = False
    except (sqlite3.OperationalError, sqlite3.DatabaseError) as e:
        res["healthy"] = False
        res["error"] = str(e)
    return res


def heal_fts_index_if_needed(tolerance: int = 0) -> bool:
    """Inspect FTS health and execute rebuild_fts_index() if desync exceeds tolerance.

    Returns True if rebuild was triggered and succeeded, False if already healthy or failed.
    """
    health = check_fts_health()
    if health["healthy"] and health["core_diff"] <= tolerance and health["episodic_diff"] <= tolerance:
        return False

    _get_logger().warning(
        f"FTS index desync detected (core diff={health['core_diff']}, episodic diff={health['episodic_diff']}, "
        f"error={health['error']}). Triggering self-healing rebuild_fts_index()..."
    )
    try:
        rebuild_fts_index()
        return True
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
        _get_logger().error(f"FTS self-healing rebuild failed: {e}")
        return False


def init_search() -> bool:
    """Initialize search subsystem on startup and rebuild FTS if configured [EXT-14].

    Checks CONFIG['fts_rebuild_on_start']. If True, runs rebuild_fts_index()
    inside a try/finally block, resets the flag in CONFIG (and persists if save_settings
    is available), and returns True. Otherwise returns False.
    """
    ensure_tables_exist()
    cfg = _get_config()
    if not cfg.get("fts_rebuild_on_start", False):
        return False

    _get_logger().info("fts_rebuild_on_start is enabled. Executing FTS rebuild on startup...")
    try:
        rebuild_fts_index()
        return True
    finally:
        cfg["fts_rebuild_on_start"] = False
        try:
            from config import save_settings
            if not save_settings():
                _get_logger().debug(
                    "Could not persist reset fts_rebuild_on_start: config write failed"
                )
        except (ImportError, OSError, ValueError, RuntimeError, TypeError) as e:
            _get_logger().debug(f"Could not persist reset fts_rebuild_on_start: {e}")


# ═══════════════════════════════════════════════════════════════════════
# 3. FTS5 SEARCH & QUERY EXPANSION
# ═══════════════════════════════════════════════════════════════════════

def _sanitize_fts_query(query: str) -> str:
    """Sanitize user query for SQLite FTS5 MATCH syntax.

    Strips punctuation and special operators that cause FTS5 syntax errors
    (e.g. '?', ':', ',', '"', '-', '*', '(', ')'). Extracts alphanumeric tokens,
    wraps each in double quotes so FTS5 treats keywords (AND, NOT, NEAR) as
    literal terms, and combines them with OR for resilient recall.
    """
    if not query or not isinstance(query, str) or not query.strip():
        return ""
    words = [w for w in re.findall(r"\w+", query) if w.upper() != "OR"]
    if not words:
        return ""
    seen = set()
    deduped = []
    for w in words:
        wl = w.lower()
        if wl not in seen:
            seen.add(wl)
            deduped.append(w)
    return " OR ".join(f'"{w}"' for w in deduped)


def fts5_search(query: str, top_k: int = 10, allow_self_heal: bool = True) -> list:
    """Full-text search using SQLite FTS5 with BM25 ranking.

    Searches across both core_memories and episodic_journal FTS tables.
    Uses the built-in ``bm25()`` function for scoring (negated for consistency).
    """
    if not query or not isinstance(query, str) or not query.strip():
        return []
    search_q = _sanitize_fts_query(query)
    if not search_q:
        return []

    ensure_tables_exist()
    results = []
    need_heal = False

    cfg = _get_config()
    c_weight = float(cfg.get("fts_content_weight", 10.0))
    s_weight = float(cfg.get("fts_summary_weight", 1.0))

    with get_conn() as conn:
        try:
            fts_rows = conn.execute(
                "SELECT rowid, content, bm25(core_memories_fts) AS score "
                "FROM core_memories_fts WHERE core_memories_fts MATCH ? ORDER BY score LIMIT ?",
                (search_q, top_k),
            ).fetchall()
            for r in fts_rows:
                results.append((r["rowid"], "core", r["content"], -r["score"] * c_weight))
        except sqlite3.OperationalError as e:
            _get_logger().debug(f"core_memories_fts search error: {e}")
            if "syntax error" not in str(e).lower():
                need_heal = True

        try:
            fts_rows = conn.execute(
                "SELECT rowid, summary, bm25(episodic_journal_fts) AS score "
                "FROM episodic_journal_fts WHERE episodic_journal_fts MATCH ? ORDER BY score LIMIT ?",
                (search_q, top_k),
            ).fetchall()
            for r in fts_rows:
                results.append((r["rowid"], "episodic", r["summary"], -r["score"] * s_weight))
        except sqlite3.OperationalError as e:
            _get_logger().debug(f"episodic_journal_fts search error: {e}")
            if "syntax error" not in str(e).lower():
                need_heal = True

    cfg = _get_config()
    if need_heal and allow_self_heal and cfg.get("vault_fts_self_heal", True):
        _get_logger().info("Attempting self-healing FTS rebuild after search OperationalError...")
        try:
            rebuild_fts_index()
            return fts5_search(query, top_k, allow_self_heal=False)
        except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
            _get_logger().warning(f"Self-healing retry failed: {e}")

    results.sort(key=lambda x: x[3], reverse=True)
    return results[:top_k]


def expand_query(query: str) -> str:
    """Expand a search query with synonyms for better FTS5 recall."""
    cfg = _get_config()
    if not cfg.get("query_expansion_enabled", True):
        return query
    synonym_map = {
        "bug": "bug OR defect OR issue OR error OR fault",
        "fix": "fix OR repair OR patch OR resolve",
        "code": "code OR script OR implementation OR program",
        "doc": "doc OR documentation OR manual OR guide",
        "test": "test OR check OR verify OR validate",
        "ai": "ai OR artificial OR intelligence OR llm OR model",
        "memory": "memory OR recall OR context OR history",
        "search": "search OR query OR find OR retrieve OR lookup",
        "slow": "slow OR latency OR performance OR speed",
        "error": "error OR exception OR crash OR fail",
        "update": "update OR change OR modify OR edit OR upgrade",
        "create": "create OR add OR build OR generate OR make",
        "delete": "delete OR remove OR erase OR clear",
        "config": "config OR setting OR option OR parameter",
        "ui": "ui OR interface OR gui OR display",
    }
    custom_synonyms = cfg.get("query_expansion_synonyms", {})
    if isinstance(custom_synonyms, dict) and custom_synonyms:
        synonym_map.update(custom_synonyms)
    words = query.lower().split()
    expanded = []
    for w in words:
        if w in synonym_map:
            expanded.append(f"({synonym_map[w]})")
        else:
            expanded.append(w)
    return " ".join(expanded)


def fts_snippet(text: str, query: str, max_chars: int = 200) -> str:
    """Extract a highlighted context snippet from text around query match."""
    if not text or not query:
        return (text or "")[:max_chars]
    words = query.lower().split()
    lower_text = text.lower()
    best_pos = -1
    for w in words:
        pos = lower_text.find(w)
        if pos >= 0 and (best_pos < 0 or pos < best_pos):
            best_pos = pos
    if best_pos < 0:
        return text[:max_chars]
    half = max_chars // 2
    start = max(0, best_pos - half)
    end = min(len(text), best_pos + half)
    snippet = text[start:end]
    if start > 0:
        snippet = "..." + snippet
    if end < len(text):
        snippet = snippet + "..."
    return snippet


def _bigram_similarity(s1: str, s2: str) -> float:
    """Compute character bigram overlap similarity between two strings."""
    if not s1 or not s2:
        return 0.0
    s1 = s1.lower()
    s2 = s2.lower()
    bigrams1 = {s1[i : i + 2] for i in range(len(s1) - 1)}
    bigrams2 = {s2[i : i + 2] for i in range(len(s2) - 1)}
    if not bigrams1 or not bigrams2:
        return 0.0
    intersection = bigrams1 & bigrams2
    union = bigrams1 | bigrams2
    return len(intersection) / len(union)


def deduplicate_results(results: list, threshold: Optional[float] = None) -> list:
    """Deduplicate search results by content hash similarity."""
    if not results:
        return results
    if threshold is None:
        threshold = float(_get_config().get("dedup_similarity_threshold", 0.85))
    deduped = []
    seen = []
    for r in results:
        content = r[2] if len(r) > 2 else str(r)
        is_dup = False
        for s in seen:
            sim = _bigram_similarity(content, s)
            if sim >= threshold:
                is_dup = True
                break
        if not is_dup:
            seen.append(content)
            deduped.append(r)
    return deduped


def adaptive_alpha(query: str) -> float:
    """Dynamically adjust search blend weight based on query characteristics."""
    cfg = _get_config()
    default_alpha = float(cfg.get("hybrid_search_alpha", 0.6))
    if not cfg.get("adaptive_alpha_enabled", False):
        return default_alpha
    if not query or not query.strip():
        return default_alpha
    word_count = len(query.strip().split())
    if word_count <= 1:
        return 0.3
    if '"' in query:
        return 0.8
    if word_count >= 5:
        return 0.8
    stop_words = {
        "the", "a", "an", "is", "are", "was", "were", "be", "been",
        "being", "have", "has", "had", "do", "does", "did", "will",
        "would", "could", "should", "may", "might", "shall", "can",
        "to", "of", "in", "for", "on", "with", "at", "by", "from",
        "as", "into", "through", "during", "before", "after", "and",
        "or", "but", "not", "no", "if", "so", "than", "that", "this",
        "these", "those", "it", "its",
    }
    words = {w.lower().strip(".,;:!?\"'") for w in query.split()}
    if not words:
        return 0.6
    meaningful = words - stop_words
    keyword_ratio = len(meaningful) / len(words)
    if keyword_ratio > 0.8:
        return 0.4
    else:
        return 0.7


def time_decay_rerank(results: list, decay_days: Optional[float] = None) -> list:
    """Apply exponential time decay to search results."""
    if decay_days is None:
        decay_days = float(_get_config().get("time_decay_half_life_days", 30.0))
    decayed = []
    now = datetime.now(timezone.utc)

    # Batch-fetch timestamps for standard 4-tuple results (id, source, content, score)
    # where element 2 is content text rather than a timestamp.
    ts_by_source_id: dict[tuple[str, int], str] = {}
    core_ids: list[int] = []
    episodic_ids: list[int] = []
    for r in results:
        if isinstance(r, (tuple, list)) and len(r) == 4 and isinstance(r[0], int):
            src = str(r[1] or "core")
            if src == "episodic":
                episodic_ids.append(r[0])
            else:
                core_ids.append(r[0])

    if core_ids or episodic_ids:
        try:
            with get_conn() as conn:
                if core_ids:
                    ph = ",".join("?" for _ in core_ids)
                    for row in conn.execute(
                        f"SELECT id, timestamp FROM core_memories WHERE id IN ({ph})",  # noqa: S608
                        tuple(core_ids),
                    ).fetchall():
                        ts_by_source_id[("core", row["id"])] = row["timestamp"]
                if episodic_ids:
                    ph = ",".join("?" for _ in episodic_ids)
                    for row in conn.execute(
                        f"SELECT id, timestamp FROM episodic_journal WHERE id IN ({ph})",  # noqa: S608
                        tuple(episodic_ids),
                    ).fetchall():
                        ts_by_source_id[("episodic", row["id"])] = row["timestamp"]
        except (sqlite3.Error, OSError, TypeError, KeyError) as e:
            _get_logger().debug(f"Timestamp batch lookup in time_decay_rerank skipped: {e}")

    for r in results:
        if isinstance(r, dict):
            score = float(r.get("score", 1.0))
            ts = r.get("timestamp") or r.get("created_at")
            days_old = _days_old(ts, now=now)
            decay_factor = math.exp(-days_old / max(decay_days, 1.0))
            r_copy = dict(r)
            r_copy["score"] = score * decay_factor
            decayed.append(r_copy)
            continue

        score = r[3] if len(r) > 3 else 1.0
        ts = None
        if len(r) > 4:
            ts = r[4]
        elif len(r) == 4 and isinstance(r[0], int):
            src_key = "episodic" if str(r[1] or "") == "episodic" else "core"
            ts = ts_by_source_id.get((src_key, r[0]))
        elif len(r) == 3:
            ts = r[2]

        days_old = _days_old(ts)
        decay_factor = math.exp(-days_old / max(decay_days, 1.0))
        if len(r) > 4:
            decayed.append((r[0], r[1], r[2], score * decay_factor, *r[4:]))
        elif len(r) == 4:
            decayed.append((r[0], r[1], r[2], score * decay_factor))
        elif len(r) == 3:
            decayed.append((r[0], r[1], score * decay_factor))
        else:
            decayed.append(r)

    decayed.sort(
        key=lambda x: x.get("score", 0.0) if isinstance(x, dict) else (x[3] if len(x) > 3 else (x[2] if len(x) > 2 else 0.0)),
        reverse=True,
    )
    return decayed


def log_search(
    query: str,
    result_count: int,
    latency_ms: float,
    search_type: str = "hybrid",
    metadata: dict = None,
) -> int:
    """Log search query + metrics to search_log table with bounded retention."""
    ensure_tables_exist()
    meta_json = json.dumps(metadata or {})
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    max_rows = int(_get_config().get("search_log_max_rows", 5000))
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO search_log (timestamp, query, result_count, latency_ms, search_type, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (ts, query, result_count, latency_ms, search_type, meta_json),
        )
        row_id = cursor.lastrowid
        if max_rows > 0:
            conn.execute(
                "DELETE FROM search_log WHERE id <= (SELECT MAX(id) - ? FROM search_log)",
                (max_rows,),
            )
        conn.commit()
        return row_id


# ═══════════════════════════════════════════════════════════════════════
# 4. HYBRID SEARCH (RRF FUSION)
# ═══════════════════════════════════════════════════════════════════════

def hybrid_search(
    query: str, top_k: int = 5, alpha: float = 0.6, candidate_limit: int = 50
) -> list:
    """Hybrid search combining semantic (vector) and FTS5 (keyword) with RRF [ENH-28]."""
    ensure_tables_exist()
    k = 60
    rrf_scores = defaultdict(float)
    doc_meta = {}

    limit = max(top_k, min(100, int(candidate_limit if candidate_limit is not None else 50)))

    query_emb = _call_get_embedding(query)
    semantic_results = []
    if query_emb is not None:
        semantic_results = _search_vectors_by_embedding(query_emb, limit)
        if len(semantic_results) > limit:
            semantic_results = semantic_results[:limit]

    try:
        keyword_results = fts5_search(expand_query(query), limit)
        if len(keyword_results) > limit:
            keyword_results = keyword_results[:limit]
    except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
        _get_logger().debug(f"FTS5 keyword search failed in hybrid_search (graceful fallback): {e}")
        keyword_results = []

    for rank, result in enumerate(semantic_results):
        doc_id = f"core:{result[0]}"
        rrf_scores[doc_id] += alpha * (1.0 / (k + rank + 1))
        if doc_id not in doc_meta:
            doc_meta[doc_id] = (result[0], result[1], result[2])

    for rank, result in enumerate(keyword_results):
        doc_id = f"{result[1]}:{result[0]}"
        rrf_scores[doc_id] += (1.0 - alpha) * (1.0 / (k + rank + 1))
        if doc_id not in doc_meta:
            doc_meta[doc_id] = (result[0], result[1], result[2])

    # Extract top_k using min-heap (O(N log K) instead of O(N log N) full sort) [ENH-28]
    candidates = []
    for doc_id, score in rrf_scores.items():
        if score <= 0:
            continue
        if doc_id in doc_meta:
            row_id, src, content = doc_meta[doc_id]
        else:
            try:
                src, row_id_str = doc_id.split(":", 1)
                row_id = int(row_id_str)
            except (ValueError, IndexError):
                src, row_id = "core", 0
            content = ""
        candidates.append((row_id, src, content, score))

    if not candidates:
        return []

    return heapq.nlargest(top_k, candidates, key=lambda x: x[3])


# ═══════════════════════════════════════════════════════════════════════
# 5. CROSS-ENCODER RERANKER
# ═══════════════════════════════════════════════════════════════════════

def _check_cross_encoder_config():
    """Startup check: warn once if cross-encoder model configured but missing."""
    if _get_warned():
        return
    if os.environ.get("KOKERTECH_SKIP_EMBEDDINGS"):
        return
    cfg = _get_config()
    model = cfg.get("cross_encoder_model", "")
    if not model:
        return
    util = _get_util()
    if util.find_spec("sentence_transformers") is None:
        _get_logger().warning(
            f"cross_encoder_model '{model}' is configured but sentence-transformers is missing. "
            "Reranking will be disabled. Run 'pip install sentence-transformers' to enable it."
        )
        _set_warned(True)


_cross_encoder_lock = threading.Lock()


def _get_cross_encoder(model_name: str):
    """Retrieve or initialize a cached CrossEncoder instance."""
    with _cross_encoder_lock:
        if model_name not in _cross_encoder_cache:
            from sentence_transformers import CrossEncoder

            _cross_encoder_cache[model_name] = CrossEncoder(model_name)
        return _cross_encoder_cache[model_name]


def _clear_cross_encoder_cache() -> None:
    """Clear cached CrossEncoder instances."""
    with _cross_encoder_lock:
        _cross_encoder_cache.clear()


def _cross_encoder_rerank(
    query: str, results: list, max_candidates: int = 20
) -> list:
    """Rerank results using a cross-encoder model."""
    if not results:
        return results
    if os.environ.get("KOKERTECH_SKIP_EMBEDDINGS"):
        return results
    cfg = _get_config()
    model_name = cfg.get("cross_encoder_model", "")
    if not model_name:
        return results
    try:
        from sentence_transformers import CrossEncoder  # noqa: F401
    except (ImportError, ModuleNotFoundError):
        if not _get_warned():
            _get_logger().info("CrossEncoder unavailable; skipping rerank.")
            _set_warned(True)
        _get_logger().debug("CrossEncoder import failed (non-fatal)")
        return results
    try:
        model = _get_cross_encoder(model_name)
        candidates = results[:max_candidates]
        pairs = [(query, r[2] if len(r) > 2 else str(r)) for r in candidates]
        scores = model.predict(pairs)
        for i, score in enumerate(scores):
            score_val = float(score)
            if len(candidates[i]) > 3:
                candidates[i] = (
                    candidates[i][0],
                    candidates[i][1],
                    candidates[i][2],
                    score_val,
                )
            else:
                candidates[i] = candidates[i] + (score_val,)
        candidates.sort(key=lambda x: x[3] if len(x) > 3 else 0.0, reverse=True)
        return candidates + results[max_candidates:]
    except (OSError, ValueError, RuntimeError, TypeError) as e:
        _get_logger().warning(f"Cross-encoder rerank failed: {e}")
        return results


# ═══════════════════════════════════════════════════════════════════════
# 6. EXPLANATION & GLOBAL SEARCH
# ═══════════════════════════════════════════════════════════════════════

def search_explanation(query: str, result: tuple) -> str:
    """Generate an explanation for why a search result matched."""
    if not result or len(result) < 3:
        return "No match information available."
    row_id, source, content, score = (
        result[0],
        result[1],
        result[2],
        result[3] if len(result) > 3 else 0,
    )
    query_terms = query.lower().split()
    content_lower = content.lower()
    matched_terms = [t for t in query_terms if t in content_lower]
    if matched_terms:
        return (
            f"Matched {len(matched_terms)} of {len(query_terms)} terms "
            f"({', '.join(matched_terms)}) in {source} memory #{row_id} "
            f"(score: {score:.3f})"
        )
    else:
        return (
            f"Semantic match from {source} memory #{row_id} "
            f"(score: {score:.3f}, no exact term overlap)"
        )


def global_search(query: str, top_k: int = 5, include_keywords: bool = True) -> list:
    """Search across all memory tiers (core + episodic + graph)."""
    ensure_tables_exist()
    results = []

    try:
        semantic = semantic_search(query, top_k=top_k)
        for r in semantic:
            results.append(
                {"source": "core", "id": r[0], "content": r[2], "score": r[3]}
            )
    except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
        _get_logger().debug(
            f"Semantic search failed in global search (graceful fallback): {e}"
        )

    try:
        mv = _get_mv()
        if mv and hasattr(mv, "search_episodic"):
            episodic = mv.search_episodic(query, top_k=top_k)
        else:
            from vault.journal import search_episodic
            episodic = search_episodic(query, top_k=top_k)
        for r in episodic:
            results.append(
                {"source": "episodic", "id": r[0], "content": r[2], "score": r[3]}
            )
    except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
        _get_logger().debug(
            f"Episodic search failed in global search (graceful fallback): {e}"
        )

    if include_keywords:
        with get_conn() as conn:
            core_rows = []
            safe_q = _sanitize_fts_query(query)
            if safe_q:
                try:
                    core_rows = conn.execute(
                        "SELECT rowid AS id, content FROM core_memories_fts WHERE core_memories_fts MATCH ? LIMIT ?",
                        (safe_q, top_k),
                    ).fetchall()
                except sqlite3.OperationalError:
                    core_rows = []
            if not core_rows:
                core_rows = conn.execute(
                    "SELECT id, content FROM core_memories WHERE INSTR(LOWER(content), LOWER(?)) > 0 LIMIT ?",
                    (query, top_k),
                ).fetchall()
            for r in core_rows:
                if not any(
                    existing["id"] == r["id"] and existing["source"] == "core"
                    for existing in results
                ):
                    results.append(
                        {
                            "source": "core_keyword",
                            "id": r["id"],
                            "content": r["content"],
                            "score": 0.5,
                        }
                    )

    results.sort(key=lambda x: x.get("score", 0), reverse=True)
    return results[:top_k]
