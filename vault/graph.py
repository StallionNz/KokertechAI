"""
vault/graph.py — Knowledge Graph (GraphRAG) and Neural Memory Graph Layer for KokertechAI.

Provides:
    - Neural memory graph links and temporal weight decay (link_memories, reinforce_link, apply_link_decay, traverse_subgraph)
    - Structured RDF semantic triple extraction and storage (extract_semantic_triples, store_semantic_triple)
    - GraphRAG entity and relationship extraction (regex + LLM)
    - Knowledge graph entities and relationships storage, search, and traversal
    - Community detection, fuzzy entity merging, and graph import/export
    - Graph-aware search and contextual summarization
"""

import sys
import os
import threading
import sqlite3
import json
import copy
import re
import math
from datetime import datetime, timezone
from typing import Union, Optional
from collections import deque, defaultdict

from config import CONFIG
from logging_config import get_logger
from ai_base import get_provider
from vault.db import auto_checkpoint_wal, ensure_tables_exist, get_conn

logger = get_logger(name="MemoryVault")

# ── Module-level flags & state ─────────────────────────────────────────
_GRAPHRAG_ENABLED: bool = True
_graph_extraction_count: int = 0
_entity_model_lock = threading.RLock()
_entity_model_state = {"model": None, "model_name": None, "load_attempted": False}


def _get_entity_embedding_model():
    """Retrieve or load specialized named-entity embedding model [EXT-16]."""
    model_name = CONFIG.get("graphrag_entity_embedding_model")
    if not model_name:
        return None
    with _entity_model_lock:
        if _entity_model_state.get("model") is not None and _entity_model_state.get("model_name") == model_name:
            return _entity_model_state.get("model")
        if os.environ.get("KOKERTECH_SKIP_EMBEDDINGS"):
            return None
        try:
            from sentence_transformers import SentenceTransformer
            dev = CONFIG.get("embedding_device", "cpu")
            model = SentenceTransformer(model_name, local_files_only=True, device=dev)
            _entity_model_state["model"] = model
            _entity_model_state["model_name"] = model_name
            _entity_model_state["load_attempted"] = True
            return model
        except (ImportError, OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
            _get_logger().debug(f"Failed to load specialized entity embedding model '{model_name}': {e}")
            return None


def _get_mv():
    """Return memory_vault module if loaded, allowing dynamic test monkeypatch access."""
    return sys.modules.get("memory_vault")


def _get_logger():
    """Return logger, prioritizing memory_vault.logger if patched during tests."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "logger"):
        return mv.logger
    return logger


def _is_graphrag_enabled() -> bool:
    """Check _GRAPHRAG_ENABLED flag, honoring memory_vault attribute if patched."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "_GRAPHRAG_ENABLED"):
        return bool(mv._GRAPHRAG_ENABLED)
    return _GRAPHRAG_ENABLED


def _call_get_embedding(text: str):
    """Compute embedding vector, delegating to memory_vault or vault.core."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "_get_embedding"):
        return mv._get_embedding(text)
    from vault.core import _get_embedding
    return _get_embedding(text)


def _call_encode_embedding(emb):
    """Encode embedding vector to bytes blob, delegating to memory_vault or vault.core."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "_encode_embedding"):
        return mv._encode_embedding(emb)
    from vault.core import _encode_embedding
    return _encode_embedding(emb)


def _call_store_memory(content: str, node_type: str = "concept") -> int:
    """Store new memory node, delegating to memory_vault or vault.core."""
    mv = _get_mv()
    if mv is not None and hasattr(mv, "store_memory"):
        return mv.store_memory(content, node_type=node_type)
    from vault.core import store_memory
    return store_memory(content, node_type=node_type)


# ── Extraction Patterns & Canonical Schemas ────────────────────────────
_ENTITY_PATTERNS = [
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9]+(?:\.[0-9]+)?)+)\b'), 'technology'),
    (re.compile(r'\b([A-Z][a-zA-Z0-9_\-\.]+(?:\s+[A-Z][a-zA-Z0-9_\-\.]+){0,3})\b'), 'concept'),
    (re.compile(r'"([^"]{2,60})"'), 'concept'),
    (re.compile(r'\b(\d{4}-\d{2}-\d{2})\b'), 'date'),
    (re.compile(r'(https?://[^\s]+)'), 'url'),
    (re.compile(r'([A-Za-z]:\\[^\s]+|/[^\s]+\.\w+)'), 'filepath'),
]

_RELATIONSHIP_PATTERNS = [
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9]+(?:\.[0-9]+)?)+|[A-Z][a-zA-Z0-9_\-\.]+(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:is|are|was|were)\s+(.+)', re.IGNORECASE), 'IS_A'),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9]+(?:\.[0-9]+)?)+|[A-Z][a-zA-Z0-9_\-\.]+(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:has|have|had)\s+(.+)', re.IGNORECASE), 'HAS'),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9]+(?:\.[0-9]+)?)+|[A-Z][a-zA-Z0-9_\-\.]+(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:uses?|used)\s+(.+)', re.IGNORECASE), 'USES'),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9]+(?:\.[0-9]+)?)+|[A-Z][a-zA-Z0-9_\-\.]+(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:created?|built|made)\s+(.+)', re.IGNORECASE), 'CREATED'),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9]+(?:\.[0-9]+)?)+|[A-Z][a-zA-Z0-9_\-\.]+(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:depends?\s+on|requires?|needs?)\s+(.+)', re.IGNORECASE), 'DEPENDS_ON'),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9]+(?:\.[0-9]+)?)+|[A-Z][a-zA-Z0-9_\-\.]+(?:\s+[A-Za-z0-9_\-\.]+){0,2})\s+(?:implements?|supports?|enables?)\s+(.+)', re.IGNORECASE), 'IMPLEMENTS'),
]

_ENTITY_TYPE_PATTERNS = {
    'project': re.compile(r'\b(project|initiative|sprint|release)\b', re.IGNORECASE),
    'module': re.compile(r'\b(class|function|module|package|file|script)\b', re.IGNORECASE),
    'api': re.compile(r'\b(api|endpoint|route|interface)\b', re.IGNORECASE),
    'config': re.compile(r'\b(config|setting|option|parameter|env var)\b', re.IGNORECASE),
    'error': re.compile(r'\b(error|exception|bug|crash|fault)\b', re.IGNORECASE),
    'metric': re.compile(r'\b(metric|benchmark|score|rate|latency|throughput)\b', re.IGNORECASE),
    'database': re.compile(r'\b(database|table|schema|column|index)\b', re.IGNORECASE),
    'service': re.compile(r'\b(service|server|host|container|pod)\b', re.IGNORECASE),
}

_ENTITY_KEYWORD_TYPES = {
    'large language model': 'concept',
    'language model': 'concept',
    'application programming interface': 'concept',
    'database': 'technology',
    'graphical user interface': 'concept',
    'machine learning': 'concept',
    'natural language processing': 'concept',
    'knowledge graph': 'concept',
    'retrieval augmented generation': 'concept',
}

CANONICAL_RELATION_TYPES = (
    "IS_A",
    "PART_OF",
    "DEPENDS_ON",
    "CAUSES",
    "RELATES_TO",
    "USES",
    "IMPLEMENTS",
    "CREATED_BY",
    "LOCATED_IN",
    "HAS_ATTRIBUTE",
    "PRECEDES",
    "INTERACTS_WITH",
)

TRIPLE_EXTRACTION_JSON_SCHEMA = {
    "$schema": "http://json-schema.org/draft-07/schema#",
    "title": "SemanticTripleExtraction",
    "description": "Structured RDF semantic triples extracted from memory text",
    "type": "object",
    "properties": {
        "triples": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "subject": {
                        "type": "string",
                        "description": "Subject entity or concept",
                    },
                    "predicate": {
                        "type": "string",
                        "enum": list(CANONICAL_RELATION_TYPES),
                        "description": "Explicit canonical relationship predicate",
                    },
                    "object": {
                        "type": "string",
                        "description": "Object entity, concept, or target value",
                    },
                    "timestamp": {
                        "type": "string",
                        "description": "ISO 8601 timestamp string",
                    },
                    "confidence": {
                        "type": "number",
                        "minimum": 0.0,
                        "maximum": 1.0,
                        "default": 1.0,
                        "description": "Extraction confidence or relationship strength",
                    },
                },
                "required": ["subject", "predicate", "object"],
                "additionalProperties": True,
            },
        },
    },
    "required": ["triples"],
}

TRIPLE_EXTRACTION_GBNF_GRAMMAR = r'''root ::= "{" ws "\"triples\":" ws "[" ws (triple ("," ws triple)*)? ws "]" ws "}"
triple ::= "{" ws "\"subject\":" ws string "," ws "\"predicate\":" ws predicate "," ws "\"object\":" ws string ("," ws "\"timestamp\":" ws string)? ("," ws "\"confidence\":" ws number)? ws "}"
predicate ::= "\"IS_A\"" | "\"PART_OF\"" | "\"DEPENDS_ON\"" | "\"CAUSES\"" | "\"RELATES_TO\"" | "\"USES\"" | "\"IMPLEMENTS\"" | "\"CREATED_BY\"" | "\"LOCATED_IN\"" | "\"HAS_ATTRIBUTE\"" | "\"PRECEDES\"" | "\"INTERACTS_WITH\""
string ::= "\"" ([^"\\] | "\\" (["\\/bfnrt] | "u" [0-9a-fA-F] [0-9a-fA-F] [0-9a-fA-F] [0-9a-fA-F]))* "\""
number ::= [0-9]+ ("." [0-9]+)?
ws ::= [ \t\n\r]*
'''

_SEMANTIC_TRIPLE_PATTERNS = [
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:is\s+an?|are\s+an?|is\s+a\s+type\s+of|are\s+types?\s+of)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "IS_A"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:depends?\s+on|relies?\s+on|requires?|needs?)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "DEPENDS_ON"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:causes?|leads?\s+to|results?\s+in|triggers?)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "CAUSES"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:uses?|utilizes?|operates?\s+with)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "USES"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:implements?|supports?|enables?)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "IMPLEMENTS"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:is\s+part\s+of|are\s+parts?\s+of|belongs?\s+to|is\s+a?\s*components?\s+of|are\s+components?\s+of)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "PART_OF"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:was\s+created\s+by|were\s+created\s+by|is\s+built\s+by|are\s+built\s+by|authored\s+by)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "CREATED_BY"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:is\s+located\s+in|are\s+located\s+in|runs?\s+on|hosted\s+at)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "LOCATED_IN"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:has\s+attribute|has\s+property|has\s+feature|features)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "HAS_ATTRIBUTE"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:precedes?|runs?\s+before|followed\s+by)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "PRECEDES"),
    (re.compile(r'\b([A-Za-z0-9]+(?:[\-_][A-Za-z0-9\.]+)+|[A-Z][A-Za-z0-9_\-\.\s]{1,40}?)\s+(?:relates?\s+to|associated\s+with|linked\s+to)\s+([A-Za-z0-9_\-\.\s]{2,40})\b', re.IGNORECASE), "RELATES_TO"),
]


# ═══════════════════════════════════════════════════════════════════════
# 1. NEURAL MEMORY GRAPH — LINKS & TRAVERSAL
# ═══════════════════════════════════════════════════════════════════════

def link_memories(source_id: int, target_id: int,
                  relationship_type: str = "RELATES_TO",
                  weight: float = 1.0,
                  relation_type: str = None,
                  timestamp: str = None,
                  confidence: float = None) -> int:
    """Create or update a link between two memories with temporal and weight attributes."""
    ensure_tables_exist()
    if source_id is None or target_id is None:
        raise ValueError("source_id and target_id must not be None")
    source_id = int(source_id)
    target_id = int(target_id)
    rel = relation_type or relationship_type or "RELATES_TO"
    w = float(weight if weight is not None else 1.0)
    conf = float(confidence if confidence is not None else w)
    ts = timestamp or datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        cursor = conn.execute(
            "INSERT INTO memory_links (source_id, target_id, relationship_type, relation_type, weight, confidence, created_at, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source_id, target_id, rel, rel, w, conf, ts, ts)
        )
        conn.commit()
        return cursor.lastrowid


def reinforce_link(source_id: int, target_id: int, delta: float = 0.1,
                   relation_type: str = None) -> float:
    """Reinforce the connection weight between two memories."""
    ensure_tables_exist()
    if source_id is None or target_id is None:
        raise ValueError("source_id and target_id must not be None")
    source_id = int(source_id)
    target_id = int(target_id)
    ts = datetime.now(timezone.utc).isoformat()
    with get_conn() as conn:
        query = "SELECT rowid AS id, weight FROM memory_links WHERE source_id = ? AND target_id = ?"
        params = [source_id, target_id]
        if relation_type:
            query += " AND (relation_type = ? OR relationship_type = ?)"
            params.extend([relation_type, relation_type])
        query += " ORDER BY rowid DESC LIMIT 1"
        row = conn.execute(query, params).fetchone()

        if row:
            current_w = float(row["weight"] if row["weight"] is not None else 1.0)
            new_w = max(0.0, round(current_w + delta, 4))
            conn.execute(
                "UPDATE memory_links SET weight = ?, confidence = ?, timestamp = ? WHERE rowid = ?",
                (new_w, new_w, ts, row["id"])
            )
            conn.commit()
            return new_w

        # Check reverse link
        rev_query = "SELECT rowid AS id, weight FROM memory_links WHERE source_id = ? AND target_id = ?"
        rev_params = [target_id, source_id]
        if relation_type:
            rev_query += " AND (relation_type = ? OR relationship_type = ?)"
            rev_params.extend([relation_type, relation_type])
        rev_query += " ORDER BY rowid DESC LIMIT 1"
        rev_row = conn.execute(rev_query, rev_params).fetchone()
        if rev_row:
            current_w = float(rev_row["weight"] if rev_row["weight"] is not None else 1.0)
            new_w = max(0.0, round(current_w + delta, 4))
            conn.execute(
                "UPDATE memory_links SET weight = ?, confidence = ?, timestamp = ? WHERE rowid = ?",
                (new_w, new_w, ts, rev_row["id"])
            )
            conn.commit()
            return new_w

        # Create new link
        new_w = max(0.0, round(1.0 + delta, 4))
        rel = relation_type or "RELATES_TO"
        conn.execute(
            "INSERT INTO memory_links (source_id, target_id, relationship_type, relation_type, weight, confidence, created_at, timestamp) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source_id, target_id, rel, rel, new_w, new_w, ts, ts)
        )
        conn.commit()
        return new_w


def apply_link_decay(decay_factor: float = 0.95, min_weight: float = 0.05,
                     prune_zero: bool = False) -> int:
    """Apply temporal exponential decay to all link weights in the graph."""
    ensure_tables_exist()
    if decay_factor < 0:
        raise ValueError("decay_factor must be non-negative")
    factor = float(decay_factor)
    with get_conn() as conn:
        cursor = conn.execute(
            "UPDATE memory_links SET weight = ROUND(COALESCE(weight, 1.0) * ?, 4), "
            "confidence = ROUND(COALESCE(confidence, 1.0) * ?, 4)",
            (factor, factor)
        )
        updated_count = cursor.rowcount
        if prune_zero:
            conn.execute("DELETE FROM memory_links WHERE weight < ?", (min_weight,))
        conn.commit()
        auto_checkpoint_wal(conn)
        return updated_count


def delete_memory_links_for_node(node_id: int) -> int:
    """Delete all inbound and outbound memory links connected to node_id [EXT-12].

    Returns the count of deleted memory_links rows.
    """
    ensure_tables_exist()
    if node_id is None:
        return 0
    with get_conn() as conn:
        cursor = conn.execute(
            "DELETE FROM memory_links WHERE source_id = ? OR target_id = ?",
            (int(node_id), int(node_id)),
        )
        conn.commit()
        auto_checkpoint_wal(conn)
        return cursor.rowcount


def get_memory_links(node_id: int = None, direction: str = "both",
                     min_weight: float = 0.0) -> list:
    """Retrieve memory links, optionally filtered by node_id, direction, and min_weight."""
    ensure_tables_exist()
    min_w = float(min_weight) if min_weight is not None else 0.0
    with get_conn() as conn:
        if node_id is None:
            rows = conn.execute(
                "SELECT rowid AS id, source_id, target_id, relationship_type, "
                "COALESCE(relation_type, relationship_type) AS relation_type, "
                "COALESCE(weight, 1.0) AS weight, COALESCE(confidence, 1.0) AS confidence, "
                "COALESCE(timestamp, created_at) AS timestamp, created_at "
                "FROM memory_links WHERE COALESCE(weight, 1.0) >= ? "
                "ORDER BY weight DESC, rowid DESC",
                (min_w,)
            ).fetchall()
        else:
            if direction == "outgoing":
                rows = conn.execute(
                    "SELECT rowid AS id, source_id, target_id, relationship_type, "
                    "COALESCE(relation_type, relationship_type) AS relation_type, "
                    "COALESCE(weight, 1.0) AS weight, COALESCE(confidence, 1.0) AS confidence, "
                    "COALESCE(timestamp, created_at) AS timestamp, created_at "
                    "FROM memory_links WHERE source_id = ? AND COALESCE(weight, 1.0) >= ? "
                    "ORDER BY weight DESC, rowid DESC",
                    (node_id, min_w)
                ).fetchall()
            elif direction == "incoming":
                rows = conn.execute(
                    "SELECT rowid AS id, source_id, target_id, relationship_type, "
                    "COALESCE(relation_type, relationship_type) AS relation_type, "
                    "COALESCE(weight, 1.0) AS weight, COALESCE(confidence, 1.0) AS confidence, "
                    "COALESCE(timestamp, created_at) AS timestamp, created_at "
                    "FROM memory_links WHERE target_id = ? AND COALESCE(weight, 1.0) >= ? "
                    "ORDER BY weight DESC, rowid DESC",
                    (node_id, min_w)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT rowid AS id, source_id, target_id, relationship_type, "
                    "COALESCE(relation_type, relationship_type) AS relation_type, "
                    "COALESCE(weight, 1.0) AS weight, COALESCE(confidence, 1.0) AS confidence, "
                    "COALESCE(timestamp, created_at) AS timestamp, created_at "
                    "FROM memory_links WHERE (source_id = ? OR target_id = ?) AND COALESCE(weight, 1.0) >= ? "
                    "ORDER BY weight DESC, rowid DESC",
                    (node_id, node_id, min_w)
                ).fetchall()
        return [dict(r) for r in rows]


def traverse_subgraph_multi(
    start_node_ids: list[int],
    max_hops: int = 2,
    min_weight: float = 0.1,
    direction: str = "both",
) -> dict:
    """Multi-source level-batched BFS traversal over core_memories and memory_links."""
    ensure_tables_exist()
    unique_seeds = []
    seen_seeds = set()
    for sid in start_node_ids or []:
        if isinstance(sid, int) and sid not in seen_seeds:
            seen_seeds.add(sid)
            unique_seeds.append(sid)

    if not unique_seeds:
        return {"start_node_ids": [], "nodes": [], "links": [], "traversal_weights": {}, "paths": {}, "seed_map": {}}

    with get_conn() as conn:
        ph = ",".join("?" for _ in unique_seeds)
        seed_rows = conn.execute(
            f"SELECT id, content, node_type, importance_score, timestamp FROM core_memories WHERE id IN ({ph})",  # noqa: S608
            tuple(unique_seeds),
        ).fetchall()
        seed_by_id = {r["id"]: r for r in seed_rows}
        if not seed_by_id:
            return {"start_node_ids": unique_seeds, "nodes": [], "links": [], "traversal_weights": {}, "paths": {}, "seed_map": {}}

        visited_weights: dict[int, float] = {}
        visited_nodes: dict[int, dict] = {}
        collected_links: dict[int, dict] = {}
        paths: dict[int, list[int]] = {}
        seed_map: dict[int, int] = {}
        frontier: list[tuple[int, float, list[int], int]] = []

        for sid in unique_seeds:
            sr = seed_by_id.get(sid)
            if not sr:
                continue
            visited_weights[sid] = 1.0
            visited_nodes[sid] = {
                "id": sr["id"],
                "content": sr["content"],
                "node_type": sr["node_type"],
                "importance_score": sr["importance_score"],
                "timestamp": sr["timestamp"],
                "hop": 0,
                "path_weight": 1.0,
            }
            paths[sid] = [sid]
            seed_map[sid] = sid
            frontier.append((sid, 1.0, [sid], sid))

        for hop in range(max(0, int(max_hops))):
            if not frontier:
                break
            frontier_ids = list({item[0] for item in frontier})
            fph = ",".join("?" for _ in frontier_ids)
            if direction == "outgoing":
                sql = f"SELECT rowid AS _rowid, * FROM memory_links WHERE source_id IN ({fph})"  # noqa: S608
                params = tuple(frontier_ids)
            elif direction == "incoming":
                sql = f"SELECT rowid AS _rowid, * FROM memory_links WHERE target_id IN ({fph})"  # noqa: S608
                params = tuple(frontier_ids)
            else:
                sql = f"SELECT rowid AS _rowid, * FROM memory_links WHERE source_id IN ({fph}) OR target_id IN ({fph})"  # noqa: S608
                params = tuple(frontier_ids) + tuple(frontier_ids)

            raw_links = [dict(lr) for lr in conn.execute(sql, params).fetchall()]
            links_by_node: dict[int, list[dict]] = defaultdict(list)
            for link in raw_links:
                rowid_val = link.pop("_rowid", None)
                if link.get("id") is None:
                    link["id"] = rowid_val
                w = float(link.get("weight") if link.get("weight") is not None else 1.0)
                if w < min_weight:
                    continue
                link["relation_type"] = link.get("relation_type") or link.get("relationship_type") or "RELATES_TO"
                link["relationship_type"] = link["relation_type"]
                link["weight"] = w
                link["confidence"] = float(link.get("confidence") if link.get("confidence") is not None else w)
                src = link["source_id"]
                tgt = link["target_id"]
                if direction in ("outgoing", "both"):
                    links_by_node[src].append(link)
                if direction in ("incoming", "both") and tgt != src:
                    links_by_node[tgt].append(link)

            pending_candidates: list[tuple[int, float, list[int], int]] = []
            missing_ids: list[int] = []
            missing_seen: set[int] = set()
            for curr_id, curr_weight, curr_path, root_seed in frontier:
                for link in links_by_node.get(curr_id, ()):
                    src = link["source_id"]
                    tgt = link["target_id"]
                    neighbor_id = tgt if src == curr_id else src
                    if neighbor_id == curr_id or neighbor_id in curr_path:
                        continue
                    next_weight = round(curr_weight * link["weight"], 4)
                    if next_weight < min_weight:
                        continue
                    collected_links[link["id"]] = link
                    pending_candidates.append((neighbor_id, next_weight, curr_path + [neighbor_id], root_seed))
                    if neighbor_id not in visited_nodes and neighbor_id not in missing_seen:
                        missing_seen.add(neighbor_id)
                        missing_ids.append(neighbor_id)

            fetched_rows = {}
            if missing_ids:
                mph = ",".join("?" for _ in missing_ids)
                nrows = conn.execute(
                    f"SELECT id, content, node_type, importance_score, timestamp FROM core_memories WHERE id IN ({mph})",  # noqa: S608
                    tuple(missing_ids),
                ).fetchall()
                fetched_rows = {nrow["id"]: nrow for nrow in nrows}

            next_frontier_map: dict[int, tuple[int, float, list[int], int]] = {}
            for neighbor_id, next_weight, new_path, root_seed in pending_candidates:
                if neighbor_id not in visited_weights or next_weight > visited_weights[neighbor_id]:
                    if neighbor_id not in visited_nodes:
                        nrow = fetched_rows.get(neighbor_id)
                        if not nrow:
                            continue
                        visited_nodes[neighbor_id] = {
                            "id": nrow["id"],
                            "content": nrow["content"],
                            "node_type": nrow["node_type"],
                            "importance_score": nrow["importance_score"],
                            "timestamp": nrow["timestamp"],
                            "hop": hop + 1,
                            "path_weight": next_weight,
                        }
                    else:
                        visited_nodes[neighbor_id]["path_weight"] = next_weight
                        visited_nodes[neighbor_id]["hop"] = min(visited_nodes[neighbor_id]["hop"], hop + 1)
                    visited_weights[neighbor_id] = next_weight
                    paths[neighbor_id] = new_path
                    seed_map[neighbor_id] = root_seed
                    if hop + 1 < max_hops:
                        next_frontier_map[neighbor_id] = (neighbor_id, next_weight, new_path, root_seed)
            frontier = list(next_frontier_map.values())

        return {
            "start_node_ids": unique_seeds,
            "nodes": list(visited_nodes.values()),
            "links": list(collected_links.values()),
            "traversal_weights": visited_weights,
            "paths": paths,
            "seed_map": seed_map,
        }


def traverse_subgraph(start_node_id: int, max_hops: int = 2,
                      min_weight: float = 0.1, direction: str = "both") -> dict:
    """Multi-hop graph traversal from a starting core_memory node."""
    if start_node_id is None:
        ensure_tables_exist()
        return {"start_node_id": None, "nodes": [], "links": [], "traversal_weights": {}, "paths": {}}
    res = traverse_subgraph_multi(
        [start_node_id],
        max_hops=max_hops,
        min_weight=min_weight,
        direction=direction,
    )
    return {
        "start_node_id": start_node_id,
        "nodes": res["nodes"],
        "links": res["links"],
        "traversal_weights": res["traversal_weights"],
        "paths": res["paths"],
    }


# ═══════════════════════════════════════════════════════════════════════
# 2. RDF SEMANTIC TRIPLES
# ═══════════════════════════════════════════════════════════════════════

def get_triple_extraction_schema() -> dict:
    """Return a deep copy of the JSON schema contract for RDF semantic triple extraction."""
    return copy.deepcopy(TRIPLE_EXTRACTION_JSON_SCHEMA)


def get_triple_extraction_gbnf() -> str:
    """Return the GBNF grammar specification for structured LLM triple extraction."""
    return TRIPLE_EXTRACTION_GBNF_GRAMMAR


def extract_semantic_triples(text: str, timestamp: str = None,
                             use_llm: bool = False, provider=None) -> list:
    """Extract structured RDF semantic triples (<Subject, Predicate, Object, Timestamp>) from text."""
    if not text or not text.strip():
        return []

    ts = timestamp or datetime.now(timezone.utc).isoformat()
    triples = []
    seen = set()

    if use_llm:
        try:
            prov = provider or get_provider()
            prompt = (
                f"Extract structured RDF semantic triples from the following text according to this schema:\n"
                f"{json.dumps(TRIPLE_EXTRACTION_JSON_SCHEMA, indent=2)}\n\n"
                f"Allowed predicates: {list(CANONICAL_RELATION_TYPES)}\n\n"
                f"Text:\n{text[:2000]}\n\n"
                f"Return JSON adhering strictly to: {{\"triples\": [ {{\"subject\": \"...\", \"predicate\": \"...\", \"object\": \"...\", \"timestamp\": \"{ts}\", \"confidence\": 1.0}} ]}}.\n"
                f"Return ONLY valid JSON."
            )
            messages = [
                {"role": "system", "content": "You are an RDF semantic triple extraction engine."},
                {"role": "user", "content": prompt}
            ]
            result = prov.chat_completion(messages=messages, temperature=0.1, max_tokens=400)
            content = result.get("content", "") or result.get("text", "")
            if content:
                raw = content.strip()
                if raw.startswith("```"):
                    lines = raw.split("\n")
                    raw = "\n".join(lines[1:-1]) if len(lines) > 2 else lines[-1]
                    raw = raw.strip()
                parsed = json.loads(raw)
                extracted_list = parsed.get("triples", []) if isinstance(parsed, dict) else parsed if isinstance(parsed, list) else []
                for item in extracted_list:
                    if isinstance(item, dict) and "subject" in item and "predicate" in item and "object" in item:
                        pred = str(item["predicate"]).strip().upper().replace(" ", "_")
                        if pred not in CANONICAL_RELATION_TYPES:
                            pred = "RELATES_TO"
                        s = str(item["subject"]).strip()
                        o = str(item["object"]).strip()
                        key = (s.lower(), pred, o.lower())
                        if key not in seen and s and o:
                            seen.add(key)
                            triples.append({
                                "subject": s,
                                "predicate": pred,
                                "relation_type": pred,
                                "object": o,
                                "timestamp": item.get("timestamp") or ts,
                                "confidence": float(item.get("confidence") or 1.0),
                            })
        except (ValueError, TypeError, KeyError, OSError, RuntimeError, json.JSONDecodeError) as e:
            _get_logger().debug(f"LLM triple extraction failed (falling back to pattern matching): {e}")

    # Fallback / heuristic pattern matcher
    if not triples:
        for pattern, rel_type in _SEMANTIC_TRIPLE_PATTERNS:
            for match in pattern.finditer(text):
                s = match.group(1).strip()
                o = match.group(2).strip().rstrip(".,;!? ")
                if s and o:
                    key = (s.lower(), rel_type, o.lower())
                    if key not in seen:
                        seen.add(key)
                        triples.append({
                            "subject": s,
                            "predicate": rel_type,
                            "relation_type": rel_type,
                            "object": o,
                            "timestamp": ts,
                            "confidence": 1.0,
                        })

    return triples


def store_semantic_triple(subject: Union[str, int], predicate: str,
                          object_: Union[str, int], timestamp: str = None,
                          weight: float = 1.0, confidence: float = 1.0,
                          create_nodes: bool = True) -> dict:
    """Store a structured RDF semantic triple in the vault."""
    ensure_tables_exist()
    if subject is None or isinstance(subject, bool) or not str(subject).strip():
        raise ValueError("Subject must not be empty, boolean, or None")
    if object_ is None or isinstance(object_, bool) or not str(object_).strip():
        raise ValueError("Object must not be empty, boolean, or None")

    ts = timestamp or datetime.now(timezone.utc).isoformat()
    w = float(weight if weight is not None else 1.0)
    conf = float(confidence if confidence is not None else w)
    pred = str(predicate).strip().upper().replace(" ", "_") if predicate else "RELATES_TO"
    if pred not in CANONICAL_RELATION_TYPES:
        pred = "RELATES_TO"

    source_id = None
    target_id = None
    with get_conn() as conn:
        # Resolve subject
        if isinstance(subject, int):
            source_id = subject
            row = conn.execute("SELECT content FROM core_memories WHERE id = ?", (subject,)).fetchone()
            if not row:
                if not create_nodes:
                    raise ValueError(f"Subject memory ID {subject} does not exist and create_nodes is False")
                subj_text = str(subject)
            else:
                subj_text = row["content"]
        else:
            subj_text = str(subject).strip()
            row = conn.execute(
                "SELECT id FROM core_memories WHERE LOWER(content) = LOWER(?) LIMIT 1",
                (subj_text,)
            ).fetchone()
            if row:
                source_id = row["id"]
            elif not create_nodes:
                raise ValueError(f"Subject '{subj_text}' does not exist and create_nodes is False")

        # Resolve object
        if isinstance(object_, int):
            target_id = object_
            row = conn.execute("SELECT content FROM core_memories WHERE id = ?", (object_,)).fetchone()
            if not row:
                if not create_nodes:
                    raise ValueError(f"Object memory ID {object_} does not exist and create_nodes is False")
                obj_text = str(object_)
            else:
                obj_text = row["content"]
        else:
            obj_text = str(object_).strip()
            row = conn.execute(
                "SELECT id FROM core_memories WHERE LOWER(content) = LOWER(?) LIMIT 1",
                (obj_text,)
            ).fetchone()
            if row:
                target_id = row["id"]
            elif not create_nodes:
                raise ValueError(f"Object '{obj_text}' does not exist and create_nodes is False")

    if source_id is None:
        source_id = _call_store_memory(subj_text, node_type="concept")
    if target_id is None:
        target_id = _call_store_memory(obj_text, node_type="concept")

    # Create link
    link_id = link_memories(
        source_id=source_id,
        target_id=target_id,
        relationship_type=pred,
        weight=w,
        relation_type=pred,
        timestamp=ts,
        confidence=conf,
    )

    # Sync with knowledge graph if enabled
    if _is_graphrag_enabled() and CONFIG.get("graphrag_enabled", True):
        try:
            s_eid = store_entity(subj_text, entity_type="concept")
            o_eid = store_entity(obj_text, entity_type="concept")
            if s_eid > 0 and o_eid > 0:
                store_relationship(
                    s_eid, o_eid, pred,
                    confidence=conf,
                    evidence=f"Triple: <{subj_text}, {pred}, {obj_text}>",
                    source_memory_id=source_id,
                    source_type="triple"
                )
        except (sqlite3.Error, OSError, ValueError, KeyError) as e:
            _get_logger().debug(f"KG sync for triple failed: {e}")

    return {
        "link_id": link_id,
        "source_id": source_id,
        "target_id": target_id,
        "subject": subj_text,
        "predicate": pred,
        "relation_type": pred,
        "object": obj_text,
        "timestamp": ts,
        "weight": w,
        "confidence": conf,
    }


store_triple = store_semantic_triple


def get_semantic_triples(node_id: int = None, limit: int = 100) -> list:
    """Retrieve structured RDF semantic triples joined with core memory contents."""
    ensure_tables_exist()
    with get_conn() as conn:
        if node_id is None:
            rows = conn.execute(
                "SELECT l.rowid AS link_id, l.source_id, l.target_id, "
                "COALESCE(l.relation_type, l.relationship_type) AS predicate, "
                "COALESCE(l.relation_type, l.relationship_type) AS relation_type, "
                "COALESCE(l.weight, 1.0) AS weight, COALESCE(l.confidence, 1.0) AS confidence, "
                "COALESCE(l.timestamp, l.created_at) AS timestamp, "
                "s.content AS subject, o.content AS object "
                "FROM memory_links l "
                "LEFT JOIN core_memories s ON l.source_id = s.id "
                "LEFT JOIN core_memories o ON l.target_id = o.id "
                "ORDER BY l.rowid DESC LIMIT ?",
                (limit,)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT l.rowid AS link_id, l.source_id, l.target_id, "
                "COALESCE(l.relation_type, l.relationship_type) AS predicate, "
                "COALESCE(l.relation_type, l.relationship_type) AS relation_type, "
                "COALESCE(l.weight, 1.0) AS weight, COALESCE(l.confidence, 1.0) AS confidence, "
                "COALESCE(l.timestamp, l.created_at) AS timestamp, "
                "s.content AS subject, o.content AS object "
                "FROM memory_links l "
                "LEFT JOIN core_memories s ON l.source_id = s.id "
                "LEFT JOIN core_memories o ON l.target_id = o.id "
                "WHERE l.source_id = ? OR l.target_id = ? "
                "ORDER BY l.rowid DESC LIMIT ?",
                (node_id, node_id, limit)
            ).fetchall()
    return [dict(r) for r in rows]


# ═══════════════════════════════════════════════════════════════════════
# 3. GRAPHRAG — ENTITY & RELATIONSHIP EXTRACTION
# ═══════════════════════════════════════════════════════════════════════

def extract_entities_regex(text: str) -> list:
    """Extract entities from text using regex patterns."""
    if not text:
        return []
    found = {}
    for pattern, ent_type in _ENTITY_PATTERNS:
        for m in pattern.finditer(text):
            name = m.group(1).strip()
            name_lower = name.lower()
            if name_lower in _ENTITY_KEYWORD_TYPES:
                ent_type = _ENTITY_KEYWORD_TYPES[name_lower]
            key = (name, ent_type)
            if key not in found:
                found[key] = {"name": name, "entity_type": ent_type}
    pattern_types = {pt for _, pt in _ENTITY_PATTERNS}
    for _name, ent in list(found.items()):
        if ent["entity_type"] not in pattern_types:
            ent["entity_type"] = detect_entity_type_from_text(ent["name"], text)
    return list(found.values())


def detect_entity_type_from_text(name: str, context: str) -> str:
    """Detect entity type by matching context keywords around the entity name."""
    for ent_type, pattern in _ENTITY_TYPE_PATTERNS.items():
        if pattern.search(context):
            return ent_type
    return "concept"


def extract_entities_llm(text: str, timeout: int = 30) -> list:
    """Extract entities from text using the configured LLM provider."""
    try:
        provider = get_provider()
        prompt = (
            "Extract named entities from the following text. Return a JSON array of objects "
            'with "name" (the entity name) and "entity_type" (person, concept, technology, '
            "project, module, api, config, error, metric, database, service, or location). "
            "Only return the JSON array, no other text.\n\n"
            f"Text: {text[:2000]}"
        )
        messages = [
            {"role": "system", "content": "You are an entity extraction system. Return only valid JSON arrays."},
            {"role": "user", "content": prompt}
        ]
        result = provider.chat_completion(
            messages=messages,
            model=CONFIG.get("model_name", ""),
            temperature=0.1,
            timeout=timeout
        )
        if not result or result.get("error"):
            return []
        raw = result.get("content", "[]").strip()
        if raw.startswith("```"):
            lines = raw.split("\n")
            raw = "\n".join(lines[1:-1]) if len(lines) > 2 else lines[-1]
            raw = raw.strip()
        entities = json.loads(raw)
        if not isinstance(entities, list):
            return []
        return [{"name": e["name"], "entity_type": e.get("entity_type", "concept")}
                for e in entities if isinstance(e, dict) and "name" in e]
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, json.JSONDecodeError) as e:
        _get_logger().warning(f"LLM entity extraction failed: {e}")
        return []


def extract_entities(text: str, use_llm: bool = False) -> list:
    """Extract entities from text using regex + optional LLM fallback."""
    entities = extract_entities_regex(text)
    if use_llm and CONFIG.get("graphrag_enabled", True):
        llm_entities = extract_entities_llm(text)
        existing_names = {(e["name"], e["entity_type"]) for e in entities}
        for e in llm_entities:
            key = (e["name"], e["entity_type"])
            if key not in existing_names:
                entities.append(e)
                existing_names.add(key)
    return entities


def extract_relationships_regex(text: str, entities: list = None) -> list:
    """Extract relationships from text using verb-pattern matching."""
    if not text:
        return []
    if entities is None:
        entities = extract_entities_regex(text)
    results = []
    entity_names = {e["name"].lower() for e in entities}
    for pattern, rel_type in _RELATIONSHIP_PATTERNS:
        for m in pattern.finditer(text):
            subj = m.group(1).strip()
            obj = m.group(2).strip()
            if subj.lower() in entity_names or obj.lower() in entity_names:
                results.append({
                    "subject": subj,
                    "predicate": m.group(0),
                    "object": obj,
                    "rel_type": rel_type,
                })
    if not entity_names:
        for pattern, rel_type in _RELATIONSHIP_PATTERNS:
            for m in pattern.finditer(text):
                subj = m.group(1).strip()
                obj = m.group(2).strip()
                results.append({
                    "subject": subj,
                    "predicate": m.group(0),
                    "object": obj,
                    "rel_type": rel_type,
                })
    return results


def extract_relationships(text: str, entities: list, use_llm: bool = False) -> list:
    """Extract relationships from text using regex + optional LLM."""
    relationships = extract_relationships_regex(text, entities)
    if use_llm and CONFIG.get("graphrag_enabled", True):
        try:
            provider = get_provider()
            entity_names = [e["name"] for e in entities[:10]]
            prompt = (
                "Extract relationships between the following entities from the text. "
                'Return a JSON array of objects with "source", "target", "relationship". '
                f"Entities: {json.dumps(entity_names)}\n\n"
                f"Text: {text[:2000]}\n\n"
                "Only return the JSON array, no other text."
            )
            messages = [
                {"role": "system", "content": "You are an relationship extraction system."},
                {"role": "user", "content": prompt}
            ]
            result = provider.chat_completion(
                messages=messages,
                model=CONFIG.get("model_name", ""),
                temperature=0.1,
                timeout=30
            )
            if result and not result.get("error"):
                raw = result.get("content", "[]").strip()
                if raw.startswith("```"):
                    lines = raw.split("\n")
                    raw = "\n".join(lines[1:-1]) if len(lines) > 2 else lines[-1]
                    raw = raw.strip()
                llm_rels = json.loads(raw)
                if isinstance(llm_rels, list):
                    existing = {(r["subject"], r["predicate"], r["object"]) for r in relationships}
                    for r in llm_rels:
                        if isinstance(r, dict) and "source" in r and "target" in r:
                            key = (r["source"], r.get("relationship", ""), r["target"])
                            if key not in existing:
                                relationships.append({
                                    "subject": r["source"],
                                    "predicate": r.get("relationship", "related_to"),
                                    "object": r["target"],
                                    "rel_type": "llm_extracted",
                                })
                                existing.add(key)
        except (ValueError, TypeError, KeyError, OSError, RuntimeError, json.JSONDecodeError) as e:
            _get_logger().warning(f"LLM relationship extraction failed: {e}")
    return relationships


def store_entity(name: str, entity_type: str = "concept",
                 description: str = "", metadata: dict = None) -> int:
    """Store or update a knowledge graph entity."""
    if not name or not name.strip():
        return -1
    name = name.strip()
    ensure_tables_exist()
    meta_json = json.dumps(metadata or {})
    embedding = None
    if CONFIG.get("graphrag_entity_embeddings", False):
        try:
            embedding = compute_entity_embedding(name)
        except (ValueError, TypeError, OSError, RuntimeError) as e:
            _get_logger().debug(f"Entity embedding failed for '{name}' (graceful fallback): {e}")
            embedding = None
    embedding_blob = _call_encode_embedding(embedding) if embedding is not None else None
    ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id, mention_count FROM kg_entities WHERE name = ? AND entity_type = ?",
            (name, entity_type)
        ).fetchone()
        if existing:
            if embedding_blob is not None:
                conn.execute(
                    "UPDATE kg_entities SET mention_count = ?, last_seen = ?, embedding = ? WHERE id = ?",
                    (existing["mention_count"] + 1, ts, embedding_blob, existing["id"])
                )
            else:
                conn.execute(
                    "UPDATE kg_entities SET mention_count = ?, last_seen = ? WHERE id = ?",
                    (existing["mention_count"] + 1, ts, existing["id"])
                )
            conn.commit()
            return existing["id"]
        else:
            cursor = conn.execute(
                "INSERT INTO kg_entities (name, entity_type, description, metadata, embedding, mention_count, first_seen, last_seen) "
                "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                (name, entity_type, description, meta_json, embedding_blob, ts, ts)
            )
            conn.commit()
            return cursor.lastrowid


def store_relationship(source_entity_id: int, target_entity_id: int,
                       relationship_type: str, confidence: float = 1.0,
                       evidence: str = "", source_memory_id: int = None,
                       source_type: str = "auto", metadata: dict = None) -> int:
    """Store a relationship between two entities."""
    if relationship_type is None:
        relationship_type = "RELATES_TO"
    ensure_tables_exist()
    meta_json = json.dumps(metadata or {})
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id, confidence FROM kg_relationships WHERE source_entity_id = ? AND target_entity_id = ? AND relationship_type = ?",
            (source_entity_id, target_entity_id, relationship_type)
        ).fetchone()
        if existing:
            new_conf = min(1.0, existing["confidence"] + confidence * (1.0 - existing["confidence"]))
            conn.execute(
                "UPDATE kg_relationships SET confidence = ? WHERE id = ?",
                (new_conf, existing["id"])
            )
            conn.commit()
            return existing["id"]
        cursor = conn.execute(
            "INSERT INTO kg_relationships (source_entity_id, target_entity_id, relationship_type, confidence, evidence, source_memory_id, source_type, metadata) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (source_entity_id, target_entity_id, relationship_type, confidence, evidence,
             source_memory_id, source_type, meta_json)
        )
        conn.commit()
        return cursor.lastrowid


def get_entity(entity_id: int = None, name: str = None) -> dict:
    """Fetch a single entity by ID or name."""
    ensure_tables_exist()
    with get_conn() as conn:
        if entity_id is not None:
            row = conn.execute("SELECT * FROM kg_entities WHERE id = ?", (entity_id,)).fetchone()
        elif name is not None:
            row = conn.execute(
                "SELECT * FROM kg_entities WHERE LOWER(name) = LOWER(?) ORDER BY mention_count DESC LIMIT 1",
                (name,)
            ).fetchone()
        else:
            return None
    return dict(row) if row else None


def search_entities(query: str, entity_type: str = None, top_k: int = 10) -> list:
    """Search entities by name substring match or type filter."""
    ensure_tables_exist()
    with get_conn() as conn:
        if entity_type:
            rows = conn.execute(
                "SELECT * FROM kg_entities WHERE entity_type = ? AND INSTR(LOWER(name), LOWER(?)) > 0 "
                "ORDER BY mention_count DESC LIMIT ?",
                (entity_type, query, top_k)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM kg_entities WHERE INSTR(LOWER(name), LOWER(?)) > 0 "
                "ORDER BY mention_count DESC LIMIT ?",
                (query, top_k)
            ).fetchall()
    return [dict(r) for r in rows]


def _apply_relationship_decay(results: list, decay_days: int) -> None:
    """Apply exponential temporal decay to relationship confidences in-place."""
    if decay_days <= 0 or not results:
        return
    now_utc = datetime.now(timezone.utc)
    for d in results:
        created_val = d.get("created_at")
        if not created_val:
            continue
        try:
            c_str = str(created_val).strip()
            if "T" in c_str:
                c_dt = datetime.fromisoformat(c_str.replace("Z", "+00:00"))
            else:
                c_dt = datetime.strptime(c_str, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            delta_days = max(0.0, (now_utc - c_dt).total_seconds() / 86400.0)
            decay_mult = math.exp(-delta_days / float(decay_days))
            base_c = float(d.get("confidence", 1.0) if d.get("confidence") is not None else 1.0)
            d["base_confidence"] = base_c
            d["confidence"] = round(base_c * decay_mult, 4)
        except (ValueError, TypeError, OverflowError) as exc:
            logger.debug(f"Relationship decay skipped for unparseable timestamp: {exc}")


def get_entity_relationships(entity_id: int, direction: str = "both",
                              rel_type: str = None, top_k: int = 50,
                              apply_decay: Optional[bool] = None) -> list:
    """Get relationships involving an entity, optionally attenuated by temporal decay [EXT-11]."""
    ensure_tables_exist()
    results = []
    with get_conn() as conn:
        if direction in ("outgoing", "both"):
            if rel_type:
                rows = conn.execute(
                    "SELECT r.*, e.name AS target_name, e.entity_type AS target_type "
                    "FROM kg_relationships r JOIN kg_entities e ON r.target_entity_id = e.id "
                    "WHERE r.source_entity_id = ? AND r.relationship_type = ? "
                    "ORDER BY r.confidence DESC LIMIT ?",
                    (entity_id, rel_type, top_k)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT r.*, e.name AS target_name, e.entity_type AS target_type "
                    "FROM kg_relationships r JOIN kg_entities e ON r.target_entity_id = e.id "
                    "WHERE r.source_entity_id = ? ORDER BY r.confidence DESC LIMIT ?",
                    (entity_id, top_k)
                ).fetchall()
            for r in rows:
                d = dict(r)
                d["direction"] = "outgoing"
                results.append(d)
        if direction in ("incoming", "both"):
            if rel_type:
                rows = conn.execute(
                    "SELECT r.*, e.name AS source_name, e.entity_type AS source_type "
                    "FROM kg_relationships r JOIN kg_entities e ON r.source_entity_id = e.id "
                    "WHERE r.target_entity_id = ? AND r.relationship_type = ? "
                    "ORDER BY r.confidence DESC LIMIT ?",
                    (entity_id, rel_type, top_k)
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT r.*, e.name AS source_name, e.entity_type AS source_type "
                    "FROM kg_relationships r JOIN kg_entities e ON r.source_entity_id = e.id "
                    "WHERE r.target_entity_id = ? ORDER BY r.confidence DESC LIMIT ?",
                    (entity_id, top_k)
                ).fetchall()
            for r in rows:
                d = dict(r)
                d["direction"] = "incoming"
                results.append(d)

    decay_days = int(CONFIG.get("graphrag_relationship_decay_days", 90))
    if apply_decay is None:
        apply_decay = decay_days > 0

    if apply_decay and decay_days > 0 and results:
        _apply_relationship_decay(results, decay_days)
        results.sort(key=lambda x: x.get("confidence", 0.0), reverse=True)

    return results


def find_related_nodes(entity_id: int, top_k: int = 10, rel_type: str = None) -> list:
    """Find related entities applying temporal relationship decay [EXT-11]."""
    rels = get_entity_relationships(entity_id, rel_type=rel_type, top_k=top_k * 2, apply_decay=True)
    related = []
    seen = {entity_id}
    for r in rels:
        target_id = r["target_entity_id"] if r["source_entity_id"] == entity_id else r["source_entity_id"]
        if target_id not in seen:
            seen.add(target_id)
            target = get_entity(entity_id=target_id)
            if target:
                t_dict = dict(target)
                t_dict["relationship"] = r.get("relationship_type")
                t_dict["relationship_confidence"] = r.get("confidence", 1.0)
                related.append(t_dict)
        if len(related) >= top_k:
            break
    return related


def graph_traverse(start_entity_id: int, depth: int = 2,
                   rel_type: str = None, min_confidence: float = 0.0,
                   _get_conn_fn=None, _ensure_fn=None) -> dict:
    """Level-batched BFS traversal from a starting entity with confidence propagation [EXT-10]."""
    (_ensure_fn or ensure_tables_exist)()
    conn_cm = _get_conn_fn or get_conn
    propagate_conf = bool(CONFIG.get("graphrag_confidence_propagation", False))
    decay_days = int(CONFIG.get("graphrag_relationship_decay_days", 90))
    seen_entities: set[int] = set()
    seen_rels: set[int] = set()
    entities: list[dict] = []
    relationships: list[dict] = []

    frontier: dict[int, float] = {start_entity_id: 1.0}
    with conn_cm() as conn:
        for d in range(max(0, int(depth)) + 1):
            frontier_ids = [eid for eid in frontier if eid not in seen_entities]
            if not frontier_ids:
                break
            seen_entities.update(frontier_ids)

            ph = ",".join("?" for _ in frontier_ids)
            ent_rows = conn.execute(
                f"SELECT * FROM kg_entities WHERE id IN ({ph})",  # noqa: S608
                tuple(frontier_ids),
            ).fetchall()
            ent_by_id = {row["id"]: dict(row) for row in ent_rows}
            for eid in frontier_ids:
                ent = ent_by_id.get(eid)
                if ent is not None:
                    if propagate_conf:
                        ent["path_confidence"] = round(frontier[eid], 4)
                    entities.append(ent)

            if d >= depth or not ent_by_id:
                break

            base_sql = (
                "SELECT r.*, e_tgt.name AS target_name, e_tgt.entity_type AS target_type, "  # noqa: S608 — placeholders are '?' tokens; ids passed as parameters
                "e_src.name AS source_name, e_src.entity_type AS source_type "
                "FROM kg_relationships r "
                "LEFT JOIN kg_entities e_tgt ON r.target_entity_id = e_tgt.id "
                "LEFT JOIN kg_entities e_src ON r.source_entity_id = e_src.id "
                f"WHERE (r.source_entity_id IN ({ph}) OR r.target_entity_id IN ({ph}))"
            )
            params: list = list(frontier_ids) + list(frontier_ids)
            if rel_type:
                base_sql += " AND r.relationship_type = ?"
                params.append(rel_type)
            base_sql += " ORDER BY r.confidence DESC"

            raw_rels = [dict(r) for r in conn.execute(base_sql, tuple(params)).fetchall()]
            if decay_days > 0 and raw_rels:
                _apply_relationship_decay(raw_rels, decay_days)
                raw_rels.sort(key=lambda x: x.get("confidence", 0.0), reverse=True)

            frontier_set = set(frontier_ids)
            next_frontier: dict[int, float] = {}
            for r in raw_rels:
                rid = r["id"]
                src_id = r["source_entity_id"]
                tgt_id = r["target_entity_id"]
                rel_conf = float(r.get("confidence", 1.0) if r.get("confidence") is not None else 1.0)

                if src_id in frontier_set:
                    curr_conf = frontier[src_id]
                    step_conf = round(curr_conf * rel_conf, 4) if propagate_conf else rel_conf
                    if step_conf >= min_confidence:
                        if rid not in seen_rels:
                            seen_rels.add(rid)
                            r_out = dict(r)
                            r_out["direction"] = "outgoing"
                            if propagate_conf:
                                r_out["path_confidence"] = step_conf
                            relationships.append(r_out)
                        if tgt_id not in seen_entities:
                            next_conf = step_conf if propagate_conf else 1.0
                            if tgt_id not in next_frontier or next_conf > next_frontier[tgt_id]:
                                next_frontier[tgt_id] = next_conf

                if tgt_id in frontier_set and src_id != tgt_id:
                    curr_conf = frontier[tgt_id]
                    step_conf = round(curr_conf * rel_conf, 4) if propagate_conf else rel_conf
                    if step_conf >= min_confidence:
                        if rid not in seen_rels:
                            seen_rels.add(rid)
                            r_in = dict(r)
                            r_in["direction"] = "incoming"
                            if propagate_conf:
                                r_in["path_confidence"] = step_conf
                            relationships.append(r_in)
                        if src_id not in seen_entities:
                            next_conf = step_conf if propagate_conf else 1.0
                            if src_id not in next_frontier or next_conf > next_frontier[src_id]:
                                next_frontier[src_id] = next_conf

            frontier = next_frontier

    return {"entities": entities, "relationships": relationships}


def get_graph_stats() -> dict:
    """Return summary statistics of the knowledge graph."""
    ensure_tables_exist()
    with get_conn() as conn:
        entity_count = conn.execute("SELECT COUNT(*) AS c FROM kg_entities").fetchone()["c"]
        rel_count = conn.execute("SELECT COUNT(*) AS c FROM kg_relationships").fetchone()["c"]
        type_dist = conn.execute(
            "SELECT entity_type, COUNT(*) AS c FROM kg_entities GROUP BY entity_type ORDER BY c DESC"
        ).fetchall()
        rel_type_dist = conn.execute(
            "SELECT relationship_type, COUNT(*) AS c FROM kg_relationships GROUP BY relationship_type ORDER BY c DESC"
        ).fetchall()
    entity_types = {r["entity_type"]: r["c"] for r in type_dist}
    rel_types = {r["relationship_type"]: r["c"] for r in rel_type_dist}
    return {
        "entity_count": entity_count,
        "relationship_count": rel_count,
        "entity_type_distribution": entity_types,
        "relationship_type_distribution": rel_types,
        "entity_types": entity_types,
        "relationship_types": rel_types,
    }


def extract_and_store_graph(text: str, source_memory_id: int = None,
                            source_type: str = "auto", use_llm: bool = False) -> dict:
    """Extract entities and relationships from text and store in the knowledge graph."""
    global _graph_extraction_count
    if not _is_graphrag_enabled() or not CONFIG.get("graphrag_enabled", True):
        return {"entities_found": 0, "entities_stored": 0,
                "relationships_found": 0, "relationships_stored": 0}
    entities = extract_entities(text, use_llm=use_llm)
    relationships = extract_relationships(text, entities, use_llm=use_llm)
    entity_id_map = {}
    entity_count = 0
    for e in entities:
        if _graph_extraction_count >= CONFIG.get("graphrag_max_extractions_per_session", 100):
            break
        eid = store_entity(e["name"], e["entity_type"])
        entity_id_map[e["name"]] = eid
        entity_count += 1
        _graph_extraction_count += 1
    rel_count = 0
    for r in relationships:
        subj_id = entity_id_map.get(r["subject"])
        obj_id = entity_id_map.get(r["object"])
        if subj_id and obj_id:
            store_relationship(subj_id, obj_id, r["rel_type"],
                               evidence=r.get("predicate", ""),
                               source_memory_id=source_memory_id,
                               source_type=source_type)
            rel_count += 1
    if bool(CONFIG.get("graphrag_community_detection", False)) and rel_count > 0:
        try:
            detect_communities(persist_metadata=True)
        except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
            _get_logger().debug(f"Auto community detection skipped: {e}")
    return {
        "entities_found": len(entities),
        "entities_stored": entity_count,
        "relationships_found": len(relationships),
        "relationships_stored": rel_count,
    }


def compute_entity_embedding(name: str, description: str = "") -> list:
    """Compute and return an embedding vector for a KG entity [EXT-16].

    Uses specialized entity embedding model from CONFIG['graphrag_entity_embedding_model']
    when configured; otherwise delegates to the canonical vault embedding provider.
    """
    text = f"{name}: {description}" if description else name
    entity_model = _get_entity_embedding_model()
    if entity_model is not None:
        try:
            emb = entity_model.encode(text[:2000])
            if hasattr(emb, "tolist"):
                return emb.tolist()
            return list(emb)
        except (OSError, ValueError, RuntimeError, TypeError) as e:
            _get_logger().debug(f"Entity model encode failed for '{name}': {e}")
    return _call_get_embedding(text)


# Canonical alias for entity embedding consumers [EXT-16]
embed_entity = compute_entity_embedding


def fuzzy_merge_entities(threshold: Optional[float] = None,
                         _get_conn_fn=None, _ensure_fn=None) -> int:
    """Merge entities with similar names using bigram-indexed candidate blocking outside the write lock."""
    if threshold is None:
        threshold = float(CONFIG.get("graphrag_fuzzy_merge_threshold", 0.92))
    (_ensure_fn or ensure_tables_exist)()
    conn_cm = _get_conn_fn or get_conn
    with conn_cm() as conn:
        entities = [
            dict(r)
            for r in conn.execute(
                "SELECT id, name, mention_count FROM kg_entities ORDER BY mention_count DESC"
            ).fetchall()
        ]

    n = len(entities)
    if n < 2:
        return 0

    # Precompute lowercase bigram sets and an inverted index in read-only memory
    bigram_sets: list[frozenset[str]] = []
    inverted_index: dict[str, list[int]] = defaultdict(list)
    for idx, ent in enumerate(entities):
        s = (ent.get("name") or "").lower()
        bgs = frozenset(s[k : k + 2] for k in range(len(s) - 1)) if len(s) >= 2 else frozenset()
        bigram_sets.append(bgs)
        for bg in bgs:
            inverted_index[bg].append(idx)

    deleted_ids: set[int] = set()
    merges_to_apply: list[tuple[int, int]] = []
    eff_threshold = max(0.0, min(1.0, float(threshold)))

    for i, e1 in enumerate(entities):
        eid1 = e1["id"]
        if eid1 in deleted_ids:
            continue
        b1 = bigram_sets[i]
        m1 = len(b1)
        if m1 == 0:
            continue

        # Pigeonhole prefix filter: any set B2 with Jaccard(B1, B2) >= t must share at least
        # one of the (m1 - ceil(t * m1) + 1) rarest bigrams of B1.
        min_overlap = math.ceil(eff_threshold * m1) if eff_threshold > 0 else 1
        prefix_len = max(1, m1 - min_overlap + 1)
        probe_bgs = sorted(b1, key=lambda bg: len(inverted_index[bg]))[:prefix_len]

        candidates: set[int] = set()
        for bg in probe_bgs:
            for j in inverted_index[bg]:
                if j > i:
                    candidates.add(j)

        for j in sorted(candidates):
            e2 = entities[j]
            eid2 = e2["id"]
            if eid2 in deleted_ids:
                continue
            b2 = bigram_sets[j]
            m2 = len(b2)
            if m2 == 0:
                continue
            if eff_threshold > 0 and (m2 < eff_threshold * m1 or m1 < eff_threshold * m2):
                continue
            inter = len(b1 & b2)
            union = m1 + m2 - inter
            sim = (inter / union) if union > 0 else 0.0
            if sim >= eff_threshold:
                if e2["mention_count"] > e1["mention_count"]:
                    primary, secondary = e2, e1
                else:
                    primary, secondary = e1, e2
                merges_to_apply.append((primary["id"], secondary["id"]))
                deleted_ids.add(secondary["id"])
                if secondary["id"] == eid1:
                    break

    if not merges_to_apply:
        return 0

    with conn_cm() as conn:
        for primary_id, secondary_id in merges_to_apply:
            conn.execute(
                "UPDATE kg_relationships SET source_entity_id = ? WHERE source_entity_id = ?",
                (primary_id, secondary_id),
            )
            conn.execute(
                "UPDATE kg_relationships SET target_entity_id = ? WHERE target_entity_id = ?",
                (primary_id, secondary_id),
            )
            conn.execute("DELETE FROM kg_entities WHERE id = ?", (secondary_id,))
        conn.commit()
    return len(merges_to_apply)


def path_confidence(path: list) -> float:
    """Compute compound confidence along a traversal path."""
    if not path:
        return 0.0
    conf = 1.0
    for node in path:
        conf *= node.get("confidence", 0.5)
    return conf


def detect_communities(min_cluster_size: int = 3, persist_metadata: Optional[bool] = None) -> list:
    """Detect entity communities/clusters in the knowledge graph.

    When persist_metadata is True (or CONFIG['graphrag_community_detection'] is True),
    updates each entity's JSON metadata in kg_entities with 'community_id' [EXT-9].
    """
    ensure_tables_exist()
    if persist_metadata is None:
        persist_metadata = bool(CONFIG.get("graphrag_community_detection", False))

    with get_conn() as conn:
        rels = conn.execute(
            "SELECT source_entity_id, target_entity_id FROM kg_relationships"
        ).fetchall()
        entities = conn.execute("SELECT id, name, entity_type, metadata FROM kg_entities").fetchall()
    adj = defaultdict(set)
    for r in rels:
        adj[r["source_entity_id"]].add(r["target_entity_id"])
        adj[r["target_entity_id"]].add(r["source_entity_id"])
    visited = set()
    communities = []
    entity_map = {e["id"]: dict(e) for e in entities}
    community_id = 0
    for eid in entity_map:
        if eid in visited:
            continue
        component = set()
        queue = deque([eid])
        while queue:
            nid = queue.popleft()
            if nid in visited:
                continue
            visited.add(nid)
            component.add(nid)
            for neighbor in adj.get(nid, set()):
                if neighbor not in visited:
                    queue.append(neighbor)
        if len(component) >= min_cluster_size:
            community_id += 1
            member_entities = [entity_map[cid] for cid in component if cid in entity_map]
            comm = {
                "id": community_id,
                "members": [e["id"] for e in member_entities],
                "size": len(member_entities),
                "entities": member_entities,
            }
            communities.append(comm)
            if persist_metadata:
                with get_conn() as conn:
                    for cid in component:
                        try:
                            ent_row = entity_map.get(cid)
                            meta_str = ent_row.get("metadata") if ent_row else "{}"
                            meta = json.loads(meta_str) if meta_str else {}
                        except (json.JSONDecodeError, TypeError):
                            meta = {}
                        meta["community_id"] = community_id
                        conn.execute(
                            "UPDATE kg_entities SET metadata = ? WHERE id = ?",
                            (json.dumps(meta), cid),
                        )
                    conn.commit()
    return communities


def export_graph(fmt: str = "json") -> dict:
    """Export the knowledge graph as a dict."""
    ensure_tables_exist()
    with get_conn() as conn:
        entities = [dict(r) for r in conn.execute("SELECT * FROM kg_entities").fetchall()]
        relationships = [dict(r) for r in conn.execute("SELECT * FROM kg_relationships").fetchall()]
    for e in entities:
        if "embedding" in e:
            del e["embedding"]
    return {
        "format": "kokertech-kg-v1",
        "exported_at": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        "entity_count": len(entities),
        "relationship_count": len(relationships),
        "entities": entities,
        "relationships": relationships,
    }


def import_graph(data: str) -> dict:
    """Import a knowledge graph from exported JSON data."""
    ensure_tables_exist()
    try:
        graph = json.loads(data) if isinstance(data, str) else data
        if not isinstance(graph, dict):
            raise ValueError("Graph import payload must be a JSON object/dict")
        entity_count = 0
        rel_count = 0
        entity_id_map = {}
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        use_emb = bool(CONFIG.get("graphrag_entity_embeddings", False))
        with get_conn() as conn:
            for e in graph.get("entities", []):
                name = str(e["name"]).strip()
                if not name:
                    continue
                etype = e.get("entity_type") or "concept"
                desc = e.get("description", "")
                meta = e.get("metadata")
                meta_json = meta if isinstance(meta, str) else json.dumps(meta or {})
                embedding_blob = None
                if use_emb:
                    try:
                        emb = compute_entity_embedding(name)
                        embedding_blob = _call_encode_embedding(emb) if emb is not None else None
                    except (ValueError, TypeError, OSError, RuntimeError):
                        embedding_blob = None
                existing = conn.execute(
                    "SELECT id, mention_count FROM kg_entities WHERE name = ? AND entity_type = ?",
                    (name, etype),
                ).fetchone()
                if existing:
                    if embedding_blob is not None:
                        conn.execute(
                            "UPDATE kg_entities SET mention_count = ?, last_seen = ?, embedding = ? WHERE id = ?",
                            (existing["mention_count"] + 1, ts, embedding_blob, existing["id"]),
                        )
                    else:
                        conn.execute(
                            "UPDATE kg_entities SET mention_count = ?, last_seen = ? WHERE id = ?",
                            (existing["mention_count"] + 1, ts, existing["id"]),
                        )
                    eid = existing["id"]
                else:
                    cursor = conn.execute(
                        "INSERT INTO kg_entities (name, entity_type, description, metadata, embedding, mention_count, first_seen, last_seen) "
                        "VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                        (name, etype, desc, meta_json, embedding_blob, ts, ts),
                    )
                    eid = cursor.lastrowid
                entity_id_map[e.get("id")] = eid
                entity_count += 1

            for r in graph.get("relationships", []):
                src = entity_id_map.get(r.get("source_entity_id"))
                tgt = entity_id_map.get(r.get("target_entity_id"))
                if src and tgt:
                    rtype = r.get("relationship_type") or "related_to"
                    conf = float(r.get("confidence", 1.0))
                    evid = r.get("evidence", "")
                    smem = r.get("source_memory_id")
                    stype = r.get("source_type", "imported")
                    rmeta = r.get("metadata")
                    rmeta_json = rmeta if isinstance(rmeta, str) else json.dumps(rmeta or {})
                    existing_rel = conn.execute(
                        "SELECT id, confidence FROM kg_relationships WHERE source_entity_id = ? AND target_entity_id = ? AND relationship_type = ?",
                        (src, tgt, rtype),
                    ).fetchone()
                    if existing_rel:
                        new_conf = min(1.0, existing_rel["confidence"] + conf * (1.0 - existing_rel["confidence"]))
                        conn.execute(
                            "UPDATE kg_relationships SET confidence = ? WHERE id = ?",
                            (new_conf, existing_rel["id"]),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO kg_relationships (source_entity_id, target_entity_id, relationship_type, confidence, evidence, source_memory_id, source_type, metadata) "
                            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                            (src, tgt, rtype, conf, evid, smem, stype, rmeta_json),
                        )
                    rel_count += 1
            conn.commit()
        return {"entities_imported": entity_count, "relationships_imported": rel_count}
    except (sqlite3.Error, OSError, ValueError, KeyError, TypeError, json.JSONDecodeError) as e:
        _get_logger().error(f"Graph import failed: {e}")
        return {"entities_imported": 0, "relationships_imported": 0, "error": str(e)}


def graph_rag_search(query: str, top_k: int = 5) -> list:
    """GraphRAG-aware search: expand query to include entity neighbors."""
    ensure_tables_exist()
    entities = search_entities(query, top_k=top_k)
    results = []
    seen_entities = set()
    for e in entities:
        if e["id"] in seen_entities:
            continue
        seen_entities.add(e["id"])
        results.append({"source": "entity", "entity": e["name"],
                        "type": e["entity_type"], "relevance": 1.0})
        rels = get_entity_relationships(e["id"], top_k=3)
        for r in rels:
            neighbor_id = r.get("target_entity_id") or r.get("source_entity_id")
            if neighbor_id and neighbor_id not in seen_entities:
                neighbor = get_entity(entity_id=neighbor_id)
                if neighbor:
                    results.append({
                        "source": "relationship",
                        "entity": neighbor["name"],
                        "type": neighbor["entity_type"],
                        "relation": r.get("relationship_type"),
                        "relevance": r.get("confidence", 0.5),
                    })
    return results[:top_k]


def graph_aware_summary(text: str) -> str:
    """Generate a graph-aware summary that includes entity context."""
    entities = extract_entities_regex(text)
    context_parts = []
    for e in entities[:5]:
        entity = get_entity(name=e["name"])
        if entity:
            rels = get_entity_relationships(entity["id"], top_k=3)
            if rels:
                rel_strs = []
                for r in rels:
                    if r.get("direction") == "outgoing":
                        rel_strs.append(f"→ {r.get('target_name', '?')} ({r.get('relationship_type', 'related')})")
                    else:
                        rel_strs.append(f"← {r.get('source_name', '?')} ({r.get('relationship_type', 'related')})")
                context_parts.append(f"  {e['name']}: {'; '.join(rel_strs)}")
    if context_parts:
        return "Graph context:\n" + "\n".join(context_parts)
    return "No graph context found."


def cascade_cleanup_orphaned_entities() -> int:
    """Remove orphaned entities from the KG (entities with no relationships)."""
    ensure_tables_exist()
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT id FROM kg_entities e WHERE NOT EXISTS ("
            "SELECT 1 FROM kg_relationships WHERE source_entity_id = e.id OR target_entity_id = e.id"
            ")"
        ).fetchall()
        count = len(rows)
        for r in rows:
            conn.execute("DELETE FROM kg_entities WHERE id = ?", (r["id"],))
        conn.commit()
    return count


def llm_extract_with_fallback(text: str, timeout: int = 30) -> list:
    """Entity extraction with LLM fallback chain."""
    entities = extract_entities_llm(text, timeout=timeout)
    if entities:
        return entities
    fallback_model = CONFIG.get("graphrag_llm_fallback_model", "")
    if not fallback_model:
        return []
    try:
        provider = get_provider()
        prompt = (
            "Extract named entities from the following text. Return a JSON array of objects "
            'with "name" and "entity_type". Only return the JSON array.\n\n'
            f"Text: {text[:2000]}"
        )
        messages = [
            {"role": "system", "content": "You are an entity extraction system."},
            {"role": "user", "content": prompt}
        ]
        result = provider.chat_completion(
            messages=messages,
            model=fallback_model,
            temperature=0.1,
            timeout=timeout
        )
        if not result or result.get("error"):
            return []
        raw = result.get("content", "[]").strip()
        if raw.startswith("```"):
            lines = raw.split("\n")
            raw = "\n".join(lines[1:-1]) if len(lines) > 2 else lines[-1]
            raw = raw.strip()
        entities = json.loads(raw)
        if isinstance(entities, list):
            return [{"name": e["name"], "entity_type": e.get("entity_type", "concept")}
                    for e in entities if isinstance(e, dict) and "name" in e]
    except (ValueError, TypeError, KeyError, OSError, RuntimeError, json.JSONDecodeError) as e:
        _get_logger().warning(f"Fallback LLM extraction failed: {e}")
    return []


def delete_node(node_id: int, cascade: Optional[bool] = None) -> bool:
    """Delete a memory node and optionally its links/relationships [EXT-12].

    If cascade is True or CONFIG['graphrag_cascade_cleanup'] is True, cleans up
    all matching inbound/outbound links in memory_links and kg_relationships.
    Delegates node deletion to vault.core.delete_entry.
    """
    if cascade is None:
        cascade = bool(CONFIG.get("graphrag_cascade_cleanup", False))

    ensure_tables_exist()
    with get_conn() as conn:
        if cascade:
            conn.execute(
                "DELETE FROM memory_links WHERE source_id = ? OR target_id = ?",
                (node_id, node_id),
            )
            conn.execute(
                "DELETE FROM kg_relationships WHERE source_memory_id = ?",
                (node_id,),
            )
            conn.commit()

    from vault.core import delete_entry
    return delete_entry(node_id, source="core")


def delete_entity(entity_id: int, cascade: bool = True) -> bool:
    """Delete a KG entity and optionally cascade delete its relationships [EXT-12]."""
    ensure_tables_exist()
    with get_conn() as conn:
        if cascade or CONFIG.get("graphrag_cascade_cleanup", False):
            conn.execute(
                "DELETE FROM kg_relationships WHERE source_entity_id = ? OR target_entity_id = ?",
                (entity_id, entity_id),
            )
        conn.execute("DELETE FROM kg_entities WHERE id = ?", (entity_id,))
        conn.commit()
    auto_checkpoint_wal()
    return True
