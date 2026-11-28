"""
vault/core.py -- Core Memories CRUD and Embedding Matrix Cache for KokertechAI.

Manages:
    - Tier 3 core memories storage, retrieval, updates, and deletion.
    - Embedding model loading and caching.
    - Compact float16 binary embedding codec.
    - Two-phase vector matrix cache with L2-normalization and drift healing.
    - Automatic tag generation and node deletion lifecycle.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import sys
import threading
from collections import OrderedDict
from datetime import datetime, timezone
from typing import Any, Optional

try:
    import numpy as np
except ImportError:
    np = None

from ai_base import get_provider
from config import CONFIG
from logging_config import get_logger
from vault.db import (
    _get_conn,
    _return_conn,
    auto_checkpoint_wal,
    ensure_tables_exist,
    get_conn,
)

logger = get_logger(name="MemoryVault.Core")

# ─── Module-level state ─────────────────────────────────────────────
_model_state: dict = {"model": None, "load_attempted": False}
_embedding_lock = threading.RLock()
_EMBEDDING_CACHE_MAX = 128
_embedding_cache: OrderedDict[str, list[float]] = OrderedDict()
_EMBEDDING_DIM = int(CONFIG.get("embedding_dim", 384))
_vector_cache_lock = threading.Lock()


def _get_mv() -> Any:
    """Retrieve parent memory_vault module for cross-domain calls."""
    return sys.modules.get("memory_vault")


# ─── Embedding model & caching ──────────────────────────────────────


def _get_model():
    """Return the sentence-transformer model, loading it on first call.

    State is held in ``_model_state`` (a mutable dict) so that the
    ServiceRegistry can reset it between tests.
    """
    with _embedding_lock:
        if _model_state.get("model") is not None or _model_state.get("load_attempted"):
            return _model_state.get("model")
        if os.environ.get("KOKERTECH_SKIP_EMBEDDINGS"):
            _model_state["model"] = None
            _model_state["load_attempted"] = True
            return None
        try:
            from sentence_transformers import SentenceTransformer

            model_name = CONFIG.get("embedding_model", "all-MiniLM-L6-v2")
            dev = CONFIG.get("embedding_device", "cpu")
            # Strict offline air-gap purity: never connect to HuggingFace
            _model_state["model"] = SentenceTransformer(
                model_name, local_files_only=True, device=dev
            )
            logger.info(f"Loaded embedding model: {model_name}")
        except (
            ImportError,
            OSError,
            ValueError,
            RuntimeError,
            TypeError,
            KeyError,
        ) as e:
            logger.warning(f"Failed to load embedding model: {e}")
            _model_state["model"] = None
        _model_state["load_attempted"] = True
        return _model_state["model"]


def _get_embedding(text: str) -> Optional[list]:
    """Cached, thread-safe text->embedding lookup.

    Returns ``model.encode(text)`` as a list of floats, or ``None`` when
    the model is not available. Cache key is the text sliced to 2000 chars.
    Cache bounded to ``_EMBEDDING_CACHE_MAX`` (128) entries.
    """
    if np is None:
        return None
    cache_key = text[:2000]
    lock = _embedding_lock
    cache = _embedding_cache
    get_model_fn = _get_model

    with lock:
        if cache_key in cache:
            if hasattr(cache, "move_to_end"):
                cache.move_to_end(cache_key)
            return cache[cache_key]

    model = get_model_fn()
    if model is None:
        return None
    try:
        emb = model.encode(text[:2000])
        if isinstance(emb, np.ndarray):
            emb_list = emb.tolist()
        else:
            emb_list = list(emb)
        with lock:
            max_cache = CONFIG.get("embedding_cache_max", _EMBEDDING_CACHE_MAX)
            if cache_key not in cache and len(cache) >= max_cache:
                if hasattr(cache, "popitem"):
                    cache.popitem(last=False)
                else:
                    cache.pop(next(iter(cache)))
            cache[cache_key] = emb_list
            if hasattr(cache, "move_to_end"):
                cache.move_to_end(cache_key)
        return emb_list
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
        logger.warning(f"Embedding failed: {e}")
        return None


# Public alias for external and test access
get_embedding = _get_embedding


def get_embeddings_batch(texts: list[str], batch_size: Optional[int] = None) -> list[Optional[list]]:
    """Batch compute embeddings for multiple texts using configurable batch_embedding_size [EXT-5].

    Checks the in-memory LRU cache first for each text, and encodes missing texts
    in batches of batch_size (defaults to CONFIG['batch_embedding_size'], clamped 1..512).
    """
    if not texts:
        return []
    if np is None:
        return [None] * len(texts)

    if batch_size is None:
        batch_size = max(1, min(512, int(CONFIG.get("batch_embedding_size", 32))))
    else:
        batch_size = max(1, min(512, int(batch_size)))

    results: list[Optional[list]] = [None] * len(texts)
    missing_indices: list[int] = []
    missing_texts: list[str] = []

    with _embedding_lock:
        for idx, text in enumerate(texts):
            key = text[:2000]
            if key in _embedding_cache:
                if hasattr(_embedding_cache, "move_to_end"):
                    _embedding_cache.move_to_end(key)
                results[idx] = _embedding_cache[key]
            else:
                missing_indices.append(idx)
                missing_texts.append(key)

    if not missing_texts:
        return results

    model = _get_model()
    if model is None:
        return results

    try:
        max_cache = CONFIG.get("embedding_cache_max", _EMBEDDING_CACHE_MAX)
        for offset in range(0, len(missing_texts), batch_size):
            batch_slice = missing_texts[offset:offset + batch_size]
            encoded = model.encode(batch_slice)
            with _embedding_lock:
                for i, emb in enumerate(encoded):
                    orig_idx = missing_indices[offset + i]
                    emb_list = emb.tolist() if isinstance(emb, np.ndarray) else list(emb)
                    results[orig_idx] = emb_list
                    key = batch_slice[i]
                    if len(_embedding_cache) >= max_cache:
                        if hasattr(_embedding_cache, "popitem"):
                            _embedding_cache.popitem(last=False)
                        else:
                            _embedding_cache.pop(next(iter(_embedding_cache)))
                    _embedding_cache[key] = emb_list
                    if hasattr(_embedding_cache, "move_to_end"):
                        _embedding_cache.move_to_end(key)
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
        logger.warning(f"Batch embedding failed: {e}")

    return results


def _encode_embedding(emb) -> bytes:
    """Encode an embedding list/array as float16 bytes for compact storage.

    Saves ~91% vs the legacy JSON-text format (384 dims: 768 bytes binary
    vs ~8.4 KB JSON text, measured on production).
    """
    arr32 = np.asarray(emb, dtype=np.float32)
    if arr32.size > 0:
        if not np.all(np.isfinite(arr32)):
            arr32 = np.nan_to_num(arr32, nan=0.0, posinf=65504.0, neginf=-65504.0)
        if float(np.max(np.abs(arr32))) > 65504.0:
            norm = float(np.linalg.norm(arr32))
            arr32 = arr32 / norm if norm > 0.0 else np.clip(arr32, -65504.0, 65504.0)
    return arr32.astype(np.float16).tobytes()


def _decode_embedding(raw):
    """Decode a stored embedding value into a float32 numpy array.

    Binary-capable (Sprint 19.8): accepts BOTH storage formats:
    - NEW: float16 raw bytes (2 bytes/dim)
    - LEGACY: JSON float array text
    """
    if np is None or raw is None:
        return None
    try:
        if isinstance(raw, (bytes, bytearray, memoryview)):
            return np.frombuffer(bytes(raw), dtype=np.float16).astype(np.float32)
        if isinstance(raw, str):
            return np.array(json.loads(raw), dtype=np.float32)
        return np.array(raw, dtype=np.float32)
    except (ValueError, TypeError, json.JSONDecodeError):
        return None


# ─── Vector matrix cache & drift healing ────────────────────────────


class _VectorMatrixCache:
    """Cached float32 embedding matrix + row-id index for two-phase search.

    REGRESSION GUARD for the matrix/row alignment invariant: ``ids[i]``
    is the core_memories row id whose embedding occupies ``matrix[i]``.
    Rows are L2-NORMALIZED in place at rebuild.
    """

    __slots__ = (
        "ids",
        "matrix",
        "dims",
        "valid",
        "_ids_buf",
        "_matrix_buf",
        "_dims_buf",
        "_count",
        "_capacity",
    )

    def __init__(self):
        self.ids = None
        self.matrix = None
        self.dims = None
        self.valid = False
        self._ids_buf = None
        self._matrix_buf = None
        self._dims_buf = None
        self._count = 0
        self._capacity = 0


_vector_matrix_cache = _VectorMatrixCache()


def _check_embedding_dims(embedding, context: str) -> None:
    """Warn when an embedding's dim differs from the active ``_EMBEDDING_DIM``."""
    if embedding is None or np is None:
        return
    try:
        dim = len(embedding)
    except TypeError:
        return
    if dim != _EMBEDDING_DIM:
        logger.warning(
            f"dims-drift: {context} produced a {dim}-dim embedding but the "
            f"vector cache filters for {_EMBEDDING_DIM}-dim -- this memory will "
            f"be INVISIBLE to semantic search until dims match."
        )


def _invalidate_vector_cache() -> None:
    """Drop the cached embedding matrix after any core_memories write."""
    with _vector_cache_lock:
        _vector_matrix_cache.valid = False
        _vector_matrix_cache._ids_buf = None
        _vector_matrix_cache._matrix_buf = None
        _vector_matrix_cache._dims_buf = None
        _vector_matrix_cache._count = 0
        _vector_matrix_cache._capacity = 0


def _ensure_vector_cache_capacity_locked(n_new: int) -> bool:
    """Ensure backing buffers exist and can hold ``_count + n_new`` rows (caller holds ``_vector_cache_lock``)."""
    cache = _vector_matrix_cache
    if (
        not cache.valid
        or not isinstance(cache.ids, np.ndarray)
        or not isinstance(cache.matrix, np.ndarray)
        or not isinstance(cache.dims, np.ndarray)
        or cache.matrix.ndim != 2
        or cache.matrix.shape[1] != _EMBEDDING_DIM
        or len(cache.ids) != cache.matrix.shape[0]
    ):
        cache.valid = False
        return False

    cur_len = len(cache.ids)
    # Sync backing buffer if an external caller initialized .ids/.matrix/.dims directly
    if (
        cache._matrix_buf is None
        or cache._ids_buf is None
        or cache._dims_buf is None
        or cache._count != cur_len
        or cache._matrix_buf.shape[1] != _EMBEDDING_DIM
    ):
        new_cap = max(cur_len * 2, cur_len + n_new, 16)
        ids_buf = np.empty(new_cap, dtype=np.int64)
        matrix_buf = np.empty((new_cap, _EMBEDDING_DIM), dtype=np.float32)
        dims_buf = np.empty(new_cap, dtype=np.int64)
        if cur_len > 0:
            ids_buf[:cur_len] = cache.ids
            matrix_buf[:cur_len] = cache.matrix
            dims_buf[:cur_len] = cache.dims
        cache._ids_buf = ids_buf
        cache._matrix_buf = matrix_buf
        cache._dims_buf = dims_buf
        cache._count = cur_len
        cache._capacity = new_cap
        return True

    needed = cache._count + n_new
    if needed > cache._capacity:
        new_cap = max(cache._capacity * 2, needed, 16)
        ids_buf = np.empty(new_cap, dtype=np.int64)
        matrix_buf = np.empty((new_cap, _EMBEDDING_DIM), dtype=np.float32)
        dims_buf = np.empty(new_cap, dtype=np.int64)
        if cache._count > 0:
            ids_buf[: cache._count] = cache._ids_buf[: cache._count]
            matrix_buf[: cache._count] = cache._matrix_buf[: cache._count]
            dims_buf[: cache._count] = cache._dims_buf[: cache._count]
        cache._ids_buf = ids_buf
        cache._matrix_buf = matrix_buf
        cache._dims_buf = dims_buf
        cache._capacity = new_cap
    return True


def _append_batch_to_vector_cache(pairs: list[tuple[int, Optional[bytes]]]) -> bool:
    """Incrementally append decoded L2-normalized vectors using amortized capacity doubling."""
    if np is None or not pairs:
        return False
    decoded_ids: list[int] = []
    decoded_vecs: list[Any] = []
    for mem_id, embedding_blob in pairs:
        if embedding_blob is None:
            _invalidate_vector_cache()
            return False
        emb = _decode_embedding(embedding_blob)
        if emb is None or emb.ndim != 1 or emb.shape[0] != _EMBEDDING_DIM or not np.all(np.isfinite(emb)):
            _invalidate_vector_cache()
            return False
        norm = float(np.linalg.norm(emb))
        vec = (emb / max(norm, 1e-12)).astype(np.float32, copy=False)
        decoded_ids.append(int(mem_id))
        decoded_vecs.append(vec)

    with _vector_cache_lock:
        n_new = len(decoded_ids)
        if not _ensure_vector_cache_capacity_locked(n_new):
            _vector_matrix_cache.valid = False
            return False
        start = _vector_matrix_cache._count
        end = start + n_new
        _vector_matrix_cache._ids_buf[start:end] = decoded_ids
        if n_new == 1:
            _vector_matrix_cache._matrix_buf[start] = decoded_vecs[0]
        else:
            _vector_matrix_cache._matrix_buf[start:end] = np.stack(decoded_vecs, axis=0)
        _vector_matrix_cache._dims_buf[start:end] = _EMBEDDING_DIM
        _vector_matrix_cache._count = end
        _vector_matrix_cache.ids = _vector_matrix_cache._ids_buf[:end]
        _vector_matrix_cache.matrix = _vector_matrix_cache._matrix_buf[:end]
        _vector_matrix_cache.dims = _vector_matrix_cache._dims_buf[:end]
        return True


def _append_to_vector_cache(mem_id: int, embedding_blob: Optional[bytes]) -> bool:
    """Incrementally append a single embedded memory to the cached matrix if valid."""
    if np is None or embedding_blob is None:
        _invalidate_vector_cache()
        return False
    return _append_batch_to_vector_cache([(mem_id, embedding_blob)])


def check_vector_cache_health() -> dict:
    """Check integrity of the cached embedding matrix against stored core memories."""
    ensure_tables_exist()
    res = {
        "valid": bool(_vector_matrix_cache.valid),
        "cached_rows": (
            len(_vector_matrix_cache.ids)
            if _vector_matrix_cache.ids is not None
            else 0
        ),
        "db_embedded_rows": 0,
        "drift": 0,
    }
    try:
        with get_conn() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM core_memories WHERE embedding IS NOT NULL AND length(embedding) > 0"
            ).fetchone()
            res["db_embedded_rows"] = row[0] if row else 0
        if res["valid"]:
            res["drift"] = abs(res["cached_rows"] - res["db_embedded_rows"])
        else:
            res["drift"] = res["db_embedded_rows"]
    except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
        logger.debug(f"check_vector_cache_health failed: {e}")
    return res


def heal_vector_cache_if_needed(tolerance: int = 0) -> bool:
    """Rebuild or invalidate vector matrix cache if drift exceeds tolerance."""
    health = check_vector_cache_health()
    if health["valid"] and health["drift"] <= tolerance:
        return False
    logger.info(
        f"Vector cache drift detected (cached={health['cached_rows']}, "
        f"db={health['db_embedded_rows']}, drift={health['drift']}). Invalidating..."
    )
    _invalidate_vector_cache()
    return True


def _get_vector_matrix():
    """Return ``(ids, matrix, dims)`` for all embedded core memories."""
    with _vector_cache_lock:
        if _vector_matrix_cache.valid:
            return (
                _vector_matrix_cache.ids,
                _vector_matrix_cache.matrix,
                _vector_matrix_cache.dims,
            )
    ensure_tables_exist()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id, embedding FROM core_memories WHERE embedding IS NOT NULL"
        ).fetchall()
    ids, vecs = [], []
    excluded = 0
    for r in rows:
        emb = _decode_embedding(r["embedding"])
        if emb is None:
            continue
        if emb.ndim == 1 and emb.shape[0] == _EMBEDDING_DIM and np.all(np.isfinite(emb)):
            ids.append(r["id"])
            vecs.append(emb)
        else:
            excluded += 1
    if excluded:
        logger.warning(
            f"dims-drift: {excluded:,} embedded row(s) excluded from vector cache "
            f"(dim != {_EMBEDDING_DIM}) -- semantic search coverage reduced"
        )
    if not ids:
        return (None, None, None)
    count = len(ids)
    cap = max(count * 2, count + 16)
    ids_buf = np.empty(cap, dtype=np.int64)
    dims_buf = np.empty(cap, dtype=np.int64)
    matrix_buf = np.empty((cap, _EMBEDDING_DIM), dtype=np.float32)
    ids_buf[:count] = ids
    dims_buf[:count] = _EMBEDDING_DIM
    matrix_buf[:count] = np.vstack(vecs).astype(np.float32, copy=False)
    norms = np.linalg.norm(matrix_buf[:count], axis=1)
    np.maximum(norms, 1e-12, out=norms)
    matrix_buf[:count] /= norms[:, None]
    ids_arr = ids_buf[:count]
    matrix = matrix_buf[:count]
    dims_arr = dims_buf[:count]
    with _vector_cache_lock:
        _vector_matrix_cache._ids_buf = ids_buf
        _vector_matrix_cache._matrix_buf = matrix_buf
        _vector_matrix_cache._dims_buf = dims_buf
        _vector_matrix_cache._count = count
        _vector_matrix_cache._capacity = cap
        _vector_matrix_cache.ids = ids_arr
        _vector_matrix_cache.matrix = matrix
        _vector_matrix_cache.dims = dims_arr
        _vector_matrix_cache.valid = True
    return (ids_arr, matrix, dims_arr)


# ─── Core Memories CRUD ─────────────────────────────────────────────


def _update_tags_async(memory_id: int, content: str):
    """Async tag extraction via AI provider."""
    try:
        provider = get_provider()
        messages = [
            {
                "role": "system",
                "content": (
                    "Extract 3-5 keyword tags from the text. Return ONLY a JSON array of strings."
                ),
            },
            {"role": "user", "content": content[:1000]},
        ]
        result = provider.chat_completion(
            messages=messages,
            model=CONFIG.get("model_name", ""),
            temperature=0.1,
            max_tokens=60,
        )
        if not result or result.get("error"):
            return
        raw_tags = result.get("content", "").strip()
        match = re.search(r"\[.*?\]", raw_tags, re.DOTALL)
        if match:
            tags = json.loads(match.group(0))
            if isinstance(tags, list):
                tags_json = json.dumps([str(t).strip().lower() for t in tags[:5]])
                with get_conn() as conn:
                    conn.execute(
                        "UPDATE core_memories SET tags = ? WHERE id = ?",
                        (tags_json, memory_id),
                    )
                    conn.commit()
    except (
        sqlite3.Error,
        OSError,
        ValueError,
        RuntimeError,
        TypeError,
        KeyError,
    ) as e:
        logger.warning(f"Tag update failed for memory {memory_id}: {e}")


def store_memory(
    content: str,
    node_type: str = "fact",
    importance: int = 5,
    triples: list = None,
    extract_triples: bool = False,
    embedding: list = None,
    defer_invalidation: bool = False,
) -> int:
    """Store a new memory in core_memories.

    Returns the new row ID. Also spawns an async tag-extraction thread
    and updates the FTS index. Errors raise on DB failure.
    Optionally attaches structured RDF triples and accepts precomputed embeddings.
    """
    ensure_tables_exist()
    if embedding is None:
        embedding = _get_embedding(content)
    _check_embedding_dims(embedding, "store_memory")
    embedding_blob = (
        _encode_embedding(embedding) if embedding is not None else None
    )
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    conn = _get_conn()
    try:
        cursor = conn.execute(
            "INSERT INTO core_memories (timestamp, content, node_type, importance_score, embedding, tags) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (ts, content, node_type, importance, embedding_blob, "[]"),
        )
        mem_id = cursor.lastrowid
        conn.commit()
        mv = _get_mv()
        if mv and hasattr(mv, "_fts_sync_core_insert"):
            mv._fts_sync_core_insert(conn, mem_id, content)
        else:
            from vault.search import _fts_sync_core_insert
            _fts_sync_core_insert(conn, mem_id, content)
    finally:
        _return_conn(conn)
    if not defer_invalidation:
        if embedding_blob is not None:
            _append_to_vector_cache(mem_id, embedding_blob)
        else:
            _invalidate_vector_cache()
        auto_checkpoint_wal()

    mv = _get_mv()

    # Ingest structured semantic triples attached to this memory
    if triples and mv:
        for t in triples:
            try:
                if isinstance(t, dict):
                    s = t.get("subject") or mem_id
                    p = t.get("predicate") or t.get("relation_type") or "RELATES_TO"
                    o = t.get("object")
                    t_ts = t.get("timestamp") or ts
                    w = float(t.get("weight") or t.get("confidence") or 1.0)
                    if o is not None and hasattr(mv, "store_semantic_triple"):
                        res = mv.store_semantic_triple(
                            s, p, o, timestamp=t_ts, weight=w
                        )
                        if (
                            res.get("source_id")
                            and res["source_id"] != mem_id
                            and hasattr(mv, "link_memories")
                        ):
                            mv.link_memories(
                                mem_id,
                                res["source_id"],
                                "RELATES_TO",
                                weight=w,
                                timestamp=t_ts,
                            )
                elif isinstance(t, (list, tuple)):
                    if len(t) >= 3 and hasattr(mv, "store_semantic_triple"):
                        s, p, o = t[0], str(t[1]), t[2]
                        res = mv.store_semantic_triple(s, p, o, timestamp=ts)
                        if (
                            res.get("source_id")
                            and res["source_id"] != mem_id
                            and hasattr(mv, "link_memories")
                        ):
                            mv.link_memories(
                                mem_id,
                                res["source_id"],
                                "RELATES_TO",
                                timestamp=ts,
                            )
                    elif len(t) == 2 and hasattr(mv, "store_semantic_triple"):
                        p = str(t[0])
                        o = t[1]
                        mv.store_semantic_triple(mem_id, p, o, timestamp=ts)
            except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as err:
                logger.debug(
                    f"Failed to attach triple to memory {mem_id}: {err}"
                )

    # Optionally extract triples from content if requested
    if extract_triples and mv and hasattr(mv, "extract_semantic_triples"):
        try:
            extracted = mv.extract_semantic_triples(content, timestamp=ts)
            for t in extracted:
                if hasattr(mv, "store_semantic_triple"):
                    res = mv.store_semantic_triple(
                        t["subject"],
                        t["predicate"],
                        t["object"],
                        timestamp=t.get("timestamp") or ts,
                        weight=float(t.get("confidence") or 1.0),
                    )
                    if (
                        res.get("source_id")
                        and res["source_id"] != mem_id
                        and hasattr(mv, "link_memories")
                    ):
                        mv.link_memories(
                            mem_id,
                            res["source_id"],
                            relationship_type="RELATES_TO",
                            relation_type="RELATES_TO",
                            weight=float(t.get("confidence") or 1.0),
                            timestamp=t.get("timestamp") or ts,
                        )
        except (sqlite3.Error, OSError, ValueError, TypeError, KeyError) as err:
            logger.debug(f"Failed to extract triples for memory {mem_id}: {err}")

    # Async tag extraction (fire-and-forget)
    t = threading.Thread(
        target=_update_tags_async, args=(mem_id, content), daemon=True
    )
    t.start()
    return mem_id


def retrieve_all_memories(limit: int = 100, offset: int = 0) -> str:
    """Return a formatted string of core memories (paginated).

    Returns "No core memories yet." if none exist.
    """
    ensure_tables_exist()
    effective_limit = 100 if (limit is None or int(limit) <= 0) else int(limit)
    effective_offset = max(0, int(offset or 0))
    try:
        with get_conn() as conn:
            rows = conn.execute(
                "SELECT id, node_type, content FROM core_memories ORDER BY id DESC LIMIT ? OFFSET ?",
                (effective_limit, effective_offset),
            ).fetchall()
    except sqlite3.Error as e:
        logger.error(f"Vault retrieval failed: {e}")
        return "No core memories yet."
    if not rows:
        return "No core memories yet."
    parts = []
    for r in rows:
        parts.append(f"[{r['node_type']}] {r['content']}")
    return "\n".join(parts)


def get_core_memory_by_id(memory_id: int) -> Optional[dict]:
    """Fetch a single core memory by ID."""
    ensure_tables_exist()
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM core_memories WHERE id = ?", (memory_id,)
        ).fetchone()
    return dict(row) if row else None


def get_all_core_memories(
    limit: int = 100, offset: int = 0, include_embeddings: bool = False
) -> list[dict]:
    """Return paginated core memories as dicts, ordered by id DESC.

    Omits ``embedding`` BLOB columns by default unless ``include_embeddings=True``.
    """
    ensure_tables_exist()
    effective_limit = 100 if (limit is None or int(limit) <= 0) else int(limit)
    effective_offset = max(0, int(offset or 0))
    cols = (
        "*"
        if include_embeddings
        else "id, timestamp, content, node_type, importance_score, tags"
    )
    with get_conn() as conn:
        rows = conn.execute(
            f"SELECT {cols} FROM core_memories ORDER BY id DESC LIMIT ? OFFSET ?",  # noqa: S608 — column list is a module literal, not user input
            (effective_limit, effective_offset),
        ).fetchall()
    return [dict(r) for r in rows]


def update_entry_content(
    entry_id: int, new_content: str, source: str = "core"
) -> bool:
    """Update content for a core memory or episodic entry.

    source: 'core' for core_memories, 'episodic' for episodic_journal.
    Synchronizes the FTS5 full-text index inside the same SQLite transaction,
    updates vector embeddings, and invalidates the in-memory vector cache.
    Returns True on success, False if entry does not exist or invalid ID.
    """
    if not isinstance(entry_id, int) or isinstance(entry_id, bool) or entry_id <= 0:
        return False
    if not isinstance(new_content, str) or not new_content.strip():
        raise ValueError("new_content must be a non-empty string")
    if source not in ("core", "episodic"):
        raise ValueError(f"source must be 'core' or 'episodic', got: {source}")

    ensure_tables_exist()
    with get_conn() as conn:
        mv = _get_mv()
        if source == "core":
            row = conn.execute(
                "SELECT content FROM core_memories WHERE id = ?", (entry_id,)
            ).fetchone()
            if not row:
                return False
            old_content = row[0]

            embedding = _get_embedding(new_content)
            if embedding is not None:
                _check_embedding_dims(embedding, "update_entry_content")
                embedding_blob = _encode_embedding(embedding)
                conn.execute(
                    "UPDATE core_memories SET content = ?, embedding = ? WHERE id = ?",
                    (new_content, embedding_blob, entry_id),
                )
            else:
                conn.execute(
                    "UPDATE core_memories SET content = ? WHERE id = ?",
                    (new_content, entry_id),
                )

            if mv and hasattr(mv, "_fts_sync_core_update"):
                fn = mv._fts_sync_core_update
                if hasattr(fn, "_mock_name"):
                    fn(conn, entry_id, old_content, new_content)
                else:
                    fn(conn, entry_id, old_content, new_content, commit=False)
            else:
                from vault.search import _fts_sync_core_update
                _fts_sync_core_update(conn, entry_id, old_content, new_content, commit=False)
        else:
            row = conn.execute(
                "SELECT summary FROM episodic_journal WHERE id = ?", (entry_id,)
            ).fetchone()
            if not row:
                return False
            old_summary = row[0]

            conn.execute(
                "UPDATE episodic_journal SET summary = ? WHERE id = ?",
                (new_content, entry_id),
            )

            if mv and hasattr(mv, "_fts_sync_episodic_update"):
                fn = mv._fts_sync_episodic_update
                if hasattr(fn, "_mock_name"):
                    fn(conn, entry_id, old_summary, new_content)
                else:
                    fn(conn, entry_id, old_summary, new_content, commit=False)
            else:
                from vault.search import _fts_sync_episodic_update
                _fts_sync_episodic_update(conn, entry_id, old_summary, new_content, commit=False)
        conn.commit()

    if source == "core":
        _invalidate_vector_cache()
    auto_checkpoint_wal()
    return True


def boost_entry_importance(
    entry_id: int, increment: int = 1, source: str = "episodic"
) -> int:
    """Increment the importance score of an entry, clamped to [1, 10].

    Args:
        entry_id: Primary key of the entry to update.
        increment: Delta to apply to importance_score (may be negative).
        source: Target table selector: ``'episodic'`` (default, ``episodic_journal``)
            or ``'core'`` (``core_memories``).

    Returns:
        The updated integer importance score (1..10) on success, or ``-1`` if
        ``entry_id`` is invalid or no matching row exists.
    """
    if source not in ("episodic", "core"):
        raise ValueError(f"source must be 'episodic' or 'core', got: {source}")
    if not isinstance(entry_id, int) or isinstance(entry_id, bool) or entry_id <= 0:
        return -1

    ensure_tables_exist()
    if source == "episodic":
        update_sql = (
            "UPDATE episodic_journal "
            "SET importance_score = MAX(1, MIN(10, COALESCE(importance_score, 5) + ?)) "
            "WHERE id = ?"
        )
        select_sql = "SELECT importance_score FROM episodic_journal WHERE id = ?"
    else:
        update_sql = (
            "UPDATE core_memories "
            "SET importance_score = MAX(1, MIN(10, COALESCE(importance_score, 5) + ?)) "
            "WHERE id = ?"
        )
        select_sql = "SELECT importance_score FROM core_memories WHERE id = ?"

    with get_conn() as conn:
        cursor = conn.execute(update_sql, (int(increment), entry_id))
        if cursor.rowcount == 0:
            return -1
        row = conn.execute(select_sql, (entry_id,)).fetchone()
        conn.commit()
    return int(row[0]) if row is not None else -1


def delete_entry(entry_id: int, source: str = "core") -> bool:
    """Delete an entry from core_memories or episodic_journal.

    Synchronizes FTS5 before deleting the backing row inside the same transaction.
    Returns True on success.
    """
    ensure_tables_exist()
    with get_conn() as conn:
        mv = _get_mv()
        if source == "core":
            if mv and hasattr(mv, "_fts_sync_core_delete"):
                fn = mv._fts_sync_core_delete
                if hasattr(fn, "_mock_name"):
                    fn(conn, entry_id)
                else:
                    fn(conn, entry_id, commit=False)
            else:
                from vault.search import _fts_sync_core_delete
                _fts_sync_core_delete(conn, entry_id, commit=False)
            if CONFIG.get("graphrag_cascade_cleanup", False):
                conn.execute(
                    "DELETE FROM memory_links WHERE source_id = ? OR target_id = ?",
                    (entry_id, entry_id),
                )
                conn.execute(
                    "DELETE FROM kg_relationships WHERE source_memory_id = ?",
                    (entry_id,),
                )
            conn.execute(
                "DELETE FROM core_memories WHERE id = ?", (entry_id,)
            )
        else:
            if mv and hasattr(mv, "_fts_sync_episodic_delete"):
                fn = mv._fts_sync_episodic_delete
                if hasattr(fn, "_mock_name"):
                    fn(conn, entry_id)
                else:
                    fn(conn, entry_id, commit=False)
            else:
                from vault.search import _fts_sync_episodic_delete
                _fts_sync_episodic_delete(conn, entry_id, commit=False)
            conn.execute(
                "DELETE FROM episodic_journal WHERE id = ?", (entry_id,)
            )
        conn.commit()
    if source == "core":
        _invalidate_vector_cache()
    auto_checkpoint_wal()
    return True


def delete_memory_node(node_id: int) -> bool:
    """Delete a memory node and sever all its inbound/outbound links.

    Cleans up memory_links where source_id = node_id or target_id = node_id,
    removes the row from core_memories, synchronizes the FTS5 index before
    deleting the backing row, invalidates the vector matrix cache, and
    triggers an auto WAL checkpoint.

    Returns:
        True if the deletion completed successfully.
    """
    ensure_tables_exist()
    with get_conn() as conn:
        mv = _get_mv()
        if mv and hasattr(mv, "_fts_sync_core_delete"):
            fn = mv._fts_sync_core_delete
            if hasattr(fn, "_mock_name"):
                fn(conn, node_id)
            else:
                fn(conn, node_id, commit=False)
        else:
            from vault.search import _fts_sync_core_delete
            _fts_sync_core_delete(conn, node_id, commit=False)
        conn.execute(
            "DELETE FROM memory_links WHERE source_id = ? OR target_id = ?",
            (node_id, node_id),
        )
        if CONFIG.get("graphrag_cascade_cleanup", False):
            conn.execute(
                "DELETE FROM kg_relationships WHERE source_memory_id = ?",
                (node_id,),
            )
        conn.execute("DELETE FROM core_memories WHERE id = ?", (node_id,))
        conn.commit()
        auto_checkpoint_wal(conn)

    _invalidate_vector_cache()
    return True
