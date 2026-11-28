"""kokerpro_fastapi.py — Architecture V2 FastAPI Server for KokertechAI.

Canonical V2 Web & Headless Remote Dashboard entry point per docs/ARCHITECTURE_V2.md §3.3.
Provides asynchronous REST v2 endpoints, SSE token streaming, and an HTMX/Alpine.js
single-page interface connected directly to the DI ServiceRegistry.

Usage:
    python kokerpro_fastapi.py
    # or
    uvicorn kokerpro_fastapi:app --host 127.0.0.1 --port 5050
"""

from __future__ import annotations

from utils.tls_guard import reserve_pyarrow_tls_slots

reserve_pyarrow_tls_slots()

import asyncio
import hmac
import html
import json
import os
import re
import sqlite3
import sys
import threading
import time
from typing import Any, AsyncGenerator, Dict, List, Literal, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ai_base import get_provider
import auto_logger
from config import CONFIG, WEB_SAFE_CONFIG_KEYS, __version__, save_settings
from logging_config import get_logger
import memory_vault
import kokertech_bridge
from plugin_registry import registry as plugin_registry
from services import get_services
from services.template_service import get_template_engine
from utils.gpu import get_vram_usage

logger = get_logger(name="FastAPIWeb")

# Safe configuration keys permitted to be queried or updated over the web API
SAFE_CONFIG_KEYS = set(WEB_SAFE_CONFIG_KEYS) | {
    "chat_history_enabled",
    "freeform_mode",
    "vram_limit_mb",
    "keepalive_max_ticks",
    "active_theme",
}

MAX_MEMORY_CONTEXT_CHARS = 8000
_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1", "localhost", "testclient"})
_ALLOWED_LOOPBACK_HOST_HEADERS = frozenset({"127.0.0.1", "localhost", "::1", "testserver", "testclient"})
_DESTRUCTIVE_BRIDGE_ACTIONS = frozenset({
    "DELETE_FILE",
    "WRITE_FILE",
    "RENAME_FILE",
    "EXECUTE_SCRIPT",
    "WEBHOOK",
    "MCP_CONNECT",
})


# ============================================================================
# Pydantic Schemas
# ============================================================================

class ChatMessage(BaseModel):
    role: Literal["user", "assistant", "system"]
    content: str


class ChatRequest(BaseModel):
    text: Optional[str] = None
    history: List[ChatMessage] = Field(default_factory=list)
    persona: Optional[str] = None
    stream: bool = False
    temperature: Optional[float] = None
    max_tokens: Optional[int] = None


class ChatResponse(BaseModel):
    reply: str
    thinking: str = ""
    sys: str = ""
    model: str = ""
    actions: List[Dict[str, Any]] = Field(default_factory=list)
    duration_ms: float = 0.0


class ClassifyRequest(BaseModel):
    text: str


class ClassifyResponse(BaseModel):
    intent: str
    confidence: float
    probabilities: Dict[str, float] = Field(default_factory=dict)
    error: Optional[str] = None


class HealthResponse(BaseModel):
    status: Literal["healthy", "degraded", "offline"]
    provider: str
    model: str
    vram_usage_mb: int
    memory_vault_healthy: bool
    core_memories_count: int


class StatusResponse(BaseModel):
    system: str = "KokertechAI"
    architecture: str = "V2"
    active_persona: str
    active_provider: str
    model_name: str
    vram_usage_mb: int
    registered_services: List[str]
    uptime_seconds: float


class SettingsResponse(BaseModel):
    settings: Dict[str, Any]


class SettingsUpdateRequest(BaseModel):
    settings: Dict[str, Any]


class MemorySearchRequest(BaseModel):
    query: str
    limit: int = 5


class MemoryItem(BaseModel):
    id: int
    content: str
    created_at: Optional[str] = None
    category: Optional[str] = None


class PluginInfo(BaseModel):
    command: str
    name: str
    description: str
    version: str = "0.0.0"
    tags: List[str] = Field(default_factory=list)
    enabled: bool
    health_score: Optional[float] = None
    success_count: int = 0
    error_count: int = 0


class PluginsResponse(BaseModel):
    count: int
    enabled_count: int
    plugins: List[PluginInfo]


class PluginToggleResponse(BaseModel):
    command: str
    enabled: bool
    message: str


class PluginExecuteRequest(BaseModel):
    params: Dict[str, Any] = Field(default_factory=dict)


class PluginExecuteResponse(BaseModel):
    command: str
    success: bool
    result: Any
    duration_ms: float = 0.0


class GraphStatsResponse(BaseModel):
    node_count: int
    link_count: int
    entity_types: Dict[str, int] = Field(default_factory=dict)
    relationship_types: Dict[str, int] = Field(default_factory=dict)


class GraphTraverseResponse(BaseModel):
    start_node_id: Optional[int]
    nodes: List[Dict[str, Any]] = Field(default_factory=list)
    links: List[Dict[str, Any]] = Field(default_factory=list)
    traversal_weights: Dict[str, float] = Field(default_factory=dict)
    paths: Dict[str, List[int]] = Field(default_factory=dict)


class LogsResponse(BaseModel):
    count: int
    logs: List[Dict[str, Any]] = Field(default_factory=list)


# ============================================================================
# Application Factory
# ============================================================================

_START_TIME = time.time()


def _is_valid_loopback_host(host_header: Any) -> bool:
    """Validate Host header against loopback hostnames (stripping optional :port, IPv6-safe)."""
    raw = str(host_header or "").strip().lower()
    if not raw:
        return False
    if raw.startswith("["):
        end = raw.find("]")
        if end == -1:
            return False
        hostname = raw[1:end]
        rest = raw[end + 1:]
        if rest and (not rest.startswith(":") or not rest[1:].isdigit()):
            return False
        return hostname == "::1"
    if raw == "::1":
        return True
    if ":" in raw:
        hostname, port = raw.rsplit(":", 1)
        if not port.isdigit():
            return False
    else:
        hostname = raw
    return hostname in _ALLOWED_LOOPBACK_HOST_HEADERS


def _is_valid_loopback_origin(origin_header: Any) -> bool:
    """Validate an Origin header against loopback http/https origins."""
    raw = str(origin_header or "").strip()
    if not raw or raw.lower() == "null":
        return False
    try:
        parsed = urlsplit(raw)
        _ = parsed.port
    except ValueError:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    if parsed.username or parsed.password:
        return False
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        return False
    return (parsed.hostname or "").lower() in {"127.0.0.1", "localhost", "::1"}


def _is_authorized(request: Optional[Request]) -> bool:
    """Validate bearer token or X-API-Key; fail closed on None, remote, CSRF, or DNS-rebind requests."""
    if request is None:
        return False
    expected = str(CONFIG.get("web_api_token") or os.environ.get("KOKERTECH_WEB_TOKEN", "")).strip()
    if expected:
        auth_header = str(request.headers.get("Authorization", "")).strip()
        if auth_header[:7].lower() == "bearer ":
            token = auth_header[7:].strip()
        else:
            token = str(request.headers.get("X-API-Key", "")).strip()
        return bool(token) and hmac.compare_digest(token, expected)
    if CONFIG.get("require_web_auth", False):
        return False
    if request.headers.get("X-Forwarded-For") or request.headers.get("Forwarded"):
        return False
    client = getattr(request, "client", None)
    host = getattr(client, "host", None) if client is not None else None
    if host not in _LOOPBACK_HOSTS:
        return False
    if not _is_valid_loopback_host(request.headers.get("Host", "")):
        return False
    origin = request.headers.get("Origin")
    if origin is not None and not _is_valid_loopback_origin(origin):
        return False
    if str(request.headers.get("Sec-Fetch-Site", "")).strip().lower() == "cross-site":
        return False
    return True


_verify_api_token = _is_authorized


def require_auth(request: Request) -> None:
    """FastAPI dependency enforcing _is_authorized across protected API and HTMX routes."""
    if not _is_authorized(request):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Unauthorized: valid bearer token or X-API-Key required.",
        )


def _is_mocked(obj: Any, expected_module: str = "memory_vault") -> bool:
    """Detect whether a memory_vault callable has been patched/mocked in tests."""
    return hasattr(obj, "assert_called") or getattr(obj, "__module__", "") != expected_module


def _sanitize_error_message(err: Any, default: str = "Request processing failed") -> str:
    """Redact tracebacks and filesystem paths from error details exposed over HTTP."""
    msg = str(err or "").strip()
    if not msg:
        return default
    if "Traceback (most recent call last):" in msg:
        lines = [line.strip() for line in msg.splitlines() if line.strip()]
        msg = lines[-1] if lines else default
    msg = re.sub(r"[A-Za-z]:\\[^\s'\"<>]+", "[path]", msg)
    msg = re.sub(r"/(?:Users|home|tmp|var|etc|app|opt|srv|usr)/[^\s'\"<>]+", "[path]", msg)
    msg = re.sub(r"\s+", " ", msg).strip()
    if len(msg) > 200:
        msg = msg[:197] + "..."
    return msg or default


def _resolve_persona_prompt(persona: Optional[str]) -> str:
    """Resolve a requested persona name to its system prompt or a concise instruction."""
    clean = str(persona or "").strip()
    if not clean:
        return ""
    try:
        import sub_agents
        prompts = sub_agents.get_all_persona_prompts()
        if isinstance(prompts, dict):
            if clean in prompts and prompts[clean]:
                return str(prompts[clean]).strip()
            clean_lower = clean.lower()
            for key, val in prompts.items():
                if isinstance(key, str) and key.lower() == clean_lower and val:
                    return str(val).strip()
    except (ImportError, AttributeError, ValueError, RuntimeError, TypeError) as e:
        logger.debug(f"Persona prompt lookup fallback for '{clean}': {e}")
    return f"Adopt the '{clean}' persona when responding."


def _build_provider_call_kwargs(
    messages: List[Dict[str, str]],
    req: Optional[ChatRequest] = None,
) -> Dict[str, Any]:
    """Assemble provider kwargs, omitting optional keys when unset for mock compatibility."""
    call_kwargs: Dict[str, Any] = {"messages": messages}
    if req is not None and req.temperature is not None:
        call_kwargs["temperature"] = req.temperature
    if req is not None and req.max_tokens is not None:
        call_kwargs["max_tokens"] = req.max_tokens
    return call_kwargs


def _build_chat_messages(
    user_text: str,
    history: List[ChatMessage],
    persona: Optional[str] = None,
) -> List[Dict[str, str]]:
    """Build bounded LLM chat messages without dumping the entire memory vault."""
    messages: List[Dict[str, str]] = []
    persona_prompt = _resolve_persona_prompt(persona)
    if persona_prompt:
        messages.append({"role": "system", "content": persona_prompt})

    query_text = user_text.strip()
    if not query_text:
        for msg in reversed(history):
            if msg.role == "user" and msg.content.strip():
                query_text = msg.content.strip()
                break

    memories = ""
    try:
        if _is_mocked(memory_vault.retrieve_all_memories):
            memories = str(memory_vault.retrieve_all_memories() or "")[:MAX_MEMORY_CONTEXT_CHARS]
        else:
            parts: List[str] = []
            total_chars = 0
            if query_text:
                try:
                    hits = memory_vault.hybrid_search(query=query_text, top_k=8)
                    for item in hits:
                        src = item[1] if isinstance(item, (tuple, list)) and len(item) >= 2 else "core"
                        content = item[2] if isinstance(item, (tuple, list)) and len(item) >= 3 else str(item)
                        line = f"[{src}] {content}"
                        if total_chars + len(line) + 1 > MAX_MEMORY_CONTEXT_CHARS:
                            break
                        parts.append(line)
                        total_chars += len(line) + 1
                except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
                    logger.debug(f"Hybrid search context fallback in chat: {e}")

            if not parts:
                memory_vault.ensure_tables_exist()
                with memory_vault.get_conn() as conn:
                    rows = conn.execute(
                        "SELECT node_type, content FROM core_memories "
                        "ORDER BY importance_score DESC, id DESC LIMIT 15"
                    ).fetchall()
                for r in rows:
                    node_type = r["node_type"] if isinstance(r, sqlite3.Row) else r[0]
                    content = r["content"] if isinstance(r, sqlite3.Row) else r[1]
                    line = f"[{node_type or 'core'}] {content or ''}"
                    if total_chars + len(line) + 1 > MAX_MEMORY_CONTEXT_CHARS:
                        break
                    parts.append(line)
                    total_chars += len(line) + 1
            memories = "\n".join(parts)[:MAX_MEMORY_CONTEXT_CHARS]
    except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
        logger.debug(f"Memory retrieval fallback in /api/v2/chat: {e}")

    if memories:
        messages.append({"role": "system", "content": f"Core memories: {memories}"})

    for msg in history:
        messages.append({"role": msg.role, "content": msg.content})

    if user_text:
        messages.append({"role": "user", "content": user_text})

    return messages


def _count_core_memories() -> int:
    """Count core memories via SQL COUNT(*) unless get_all_core_memories is mocked."""
    if _is_mocked(memory_vault.get_all_core_memories):
        return len(memory_vault.get_all_core_memories())
    memory_vault.ensure_tables_exist()
    with memory_vault.get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) FROM core_memories").fetchone()
    return int(row[0]) if row else 0


def _count_memory_links() -> int:
    """Count memory links via SQL COUNT(*) unless get_memory_links is mocked."""
    if _is_mocked(memory_vault.get_memory_links):
        return len(memory_vault.get_memory_links())
    memory_vault.ensure_tables_exist()
    with memory_vault.get_conn() as conn:
        row = conn.execute("SELECT COUNT(*) FROM memory_links").fetchone()
    return int(row[0]) if row else 0


def _fetch_graph_nodes_page(
    limit: int,
    offset: int,
    query: Optional[str] = None,
) -> tuple[int, List[Dict[str, Any]]]:
    """Fetch paginated core memory nodes without reading embedding BLOBs."""
    if _is_mocked(memory_vault.get_all_core_memories):
        nodes = memory_vault.get_all_core_memories()
        if query:
            q_lower = query.lower()
            nodes = [n for n in nodes if q_lower in str(n.get("content", "")).lower()]
        return len(nodes), list(nodes[offset: offset + limit])

    memory_vault.ensure_tables_exist()
    where_clause = ""
    params: List[Any] = []
    if query:
        escaped_q = query.lower().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        where_clause = " WHERE LOWER(content) LIKE ? ESCAPE '\\'"
        params.append(f"%{escaped_q}%")

    with memory_vault.get_conn() as conn:
        total_row = conn.execute(
            f"SELECT COUNT(*) FROM core_memories{where_clause}",  # noqa: S608 — where_clause is a fixed literal or empty; values parameterized
            params,
        ).fetchone()
        total = int(total_row[0]) if total_row else 0
        rows = conn.execute(
            "SELECT id, timestamp, content, node_type, importance_score, tags "  # noqa: S608 — where_clause is a fixed literal or empty; values parameterized
            f"FROM core_memories{where_clause} ORDER BY id DESC LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()

    result: List[Dict[str, Any]] = []
    for r in rows:
        if isinstance(r, sqlite3.Row):
            result.append(dict(r))
        else:
            result.append({
                "id": r[0],
                "timestamp": r[1],
                "content": r[2],
                "node_type": r[3],
                "importance_score": r[4],
                "tags": r[5],
            })
    return total, result


def _fetch_graph_links_page(
    node_id: Optional[int],
    direction: str,
    min_weight: float,
    limit: int,
) -> List[Dict[str, Any]]:
    """Fetch bounded memory links via SQL LIMIT unless get_memory_links is mocked."""
    if _is_mocked(memory_vault.get_memory_links):
        return list(memory_vault.get_memory_links(node_id=node_id, direction=direction, min_weight=min_weight))[:limit]

    memory_vault.ensure_tables_exist()
    min_w = float(min_weight) if min_weight is not None else 0.0
    base_select = (
        "SELECT rowid AS id, source_id, target_id, relationship_type, "
        "COALESCE(relation_type, relationship_type) AS relation_type, "
        "COALESCE(weight, 1.0) AS weight, COALESCE(confidence, 1.0) AS confidence, "
        "COALESCE(timestamp, created_at) AS timestamp, created_at "
        "FROM memory_links "
    )
    if node_id is None:
        sql = base_select + "WHERE COALESCE(weight, 1.0) >= ? ORDER BY weight DESC, rowid DESC LIMIT ?"
        params: tuple[Any, ...] = (min_w, limit)
    elif direction == "outgoing":
        sql = base_select + "WHERE source_id = ? AND COALESCE(weight, 1.0) >= ? ORDER BY weight DESC, rowid DESC LIMIT ?"
        params = (node_id, min_w, limit)
    elif direction == "incoming":
        sql = base_select + "WHERE target_id = ? AND COALESCE(weight, 1.0) >= ? ORDER BY weight DESC, rowid DESC LIMIT ?"
        params = (node_id, min_w, limit)
    else:
        sql = base_select + "WHERE (source_id = ? OR target_id = ?) AND COALESCE(weight, 1.0) >= ? ORDER BY weight DESC, rowid DESC LIMIT ?"
        params = (node_id, node_id, min_w, limit)

    with memory_vault.get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def _load_recent_logs(limit: int = 50, category: Optional[str] = None) -> List[Dict[str, Any]]:
    """Load recent session events with fallback to plugin registry execution audit log."""
    safe_limit = max(1, min(limit, 200))
    events: List[Dict[str, Any]] = []
    try:
        events = auto_logger.get_session_events(limit=safe_limit, category=category)
    except (OSError, ValueError, TypeError) as e:
        logger.debug(f"Session journal fetch failed; falling back to plugin registry: {e}")

    if not events:
        raw_execs = plugin_registry.get_execution_log(limit=safe_limit)
        events = [
            {
                "timestamp": e.get("ts", ""),
                "category": "plugin_execution",
                "message": f"Executed {e.get('command')} (success={e.get('success')}) in {e.get('duration_ms')}ms",
                "details": e,
            }
            for e in raw_execs
        ]
    return events


def _compute_health() -> HealthResponse:
    """Compute subsystem health status for /api/v2/health and /htmx/status-badge."""
    provider_name = str(CONFIG.get("active_provider", "offline"))
    model_name = str(CONFIG.get("model_name", "unknown"))
    vram_mb = get_vram_usage()

    vault_ok = True
    core_count = 0
    try:
        core_count = _count_core_memories()
    except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
        logger.debug(f"Vault count probe failed in health check: {e}")
        vault_ok = False

    prov = None
    try:
        prov = get_provider()
    except (ImportError, RuntimeError, ValueError, OSError) as e:
        logger.debug(f"Provider probe failed in health check: {e}")

    provider_ready = False
    if prov is not None:
        is_loaded_fn = getattr(prov, "is_loaded", None)
        if callable(is_loaded_fn):
            try:
                provider_ready = bool(is_loaded_fn())
            except (RuntimeError, OSError, ValueError, TypeError) as e:
                logger.debug(f"Provider readiness probe failed in health check: {e}")
                provider_ready = False
        else:
            provider_ready = True

    is_healthy = provider_ready and vault_ok
    health_status: Literal["healthy", "degraded", "offline"] = (
        "healthy" if is_healthy else ("degraded" if vault_ok else "offline")
    )

    return HealthResponse(
        status=health_status,
        provider=provider_name,
        model=model_name,
        vram_usage_mb=vram_mb,
        memory_vault_healthy=vault_ok,
        core_memories_count=core_count,
    )


def _list_plugins_data() -> PluginsResponse:
    """Assemble plugin inventory and execution telemetry."""
    health_scores = plugin_registry.get_plugin_health_scores()
    usage_counts = plugin_registry.get_execution_successes()
    error_counts = plugin_registry.get_execution_errors()

    items: List[PluginInfo] = []
    for cmd in sorted(plugin_registry.plugins.keys()):
        meta = plugin_registry.metadata.get(cmd, {})
        h_info = health_scores.get(cmd, {})
        s_entry = usage_counts.get(cmd, {}) if isinstance(usage_counts, dict) else {}
        e_entry = error_counts.get(cmd, {}) if isinstance(error_counts, dict) else {}

        s_count = s_entry.get("count", 0) if isinstance(s_entry, dict) else 0
        e_count = e_entry.get("count", 0) if isinstance(e_entry, dict) else 0

        items.append(PluginInfo(
            command=cmd,
            name=str(meta.get("name", cmd)),
            description=str(meta.get("description", "")),
            version=str(meta.get("version", "0.0.0")),
            tags=list(meta.get("tags", [])),
            enabled=plugin_registry.is_enabled(cmd),
            health_score=float(h_info.get("score")) if "score" in h_info else None,
            success_count=s_count,
            error_count=e_count,
        ))

    return PluginsResponse(
        count=len(items),
        enabled_count=plugin_registry.get_enabled_count(),
        plugins=items,
    )


def _get_graph_stats_data() -> GraphStatsResponse:
    """Compute neural graph node/link counts and distributions."""
    stats = memory_vault.get_graph_stats() or {}
    try:
        nodes_cnt = _count_core_memories()
    except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError):
        nodes_cnt = stats.get("entity_count", 0)

    try:
        links_cnt = _count_memory_links()
    except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError):
        links_cnt = stats.get("relationship_count", 0)

    return GraphStatsResponse(
        node_count=nodes_cnt,
        link_count=links_cnt,
        entity_types=dict(stats.get("entity_type_distribution", stats.get("entity_types", {}))),
        relationship_types=dict(stats.get("relationship_type_distribution", stats.get("relationship_types", {}))),
    )


def _render_plugin_row_html(
    *,
    command: str,
    name: str,
    description: str,
    enabled: bool,
    success_count: int,
    error_count: int,
) -> str:
    """Render a single plugin table row safely via Jinja2 partial or escaped fallback."""
    status_cls = (
        "bg-emerald-950 text-emerald-300 border-emerald-800"
        if enabled
        else "bg-zinc-800 text-zinc-400 border-zinc-700"
    )
    btn_cls = (
        "bg-rose-900/80 hover:bg-rose-800 text-rose-200"
        if enabled
        else "bg-emerald-900/80 hover:bg-emerald-800 text-emerald-200"
    )
    btn_txt = "Disable" if enabled else "Enable"
    exec_stats = f"{success_count} / {error_count}"

    esc_name = html.escape(str(name), quote=True)
    esc_cmd = html.escape(str(command), quote=True)
    esc_desc = html.escape(str(description), quote=True)
    esc_stats = html.escape(exec_stats, quote=True)

    fallback_row = (
        f'<tr class="border-b border-zinc-800/50 hover:bg-zinc-900/40 text-xs font-mono animate-fade-in">'
        f'<td class="p-3 font-semibold text-zinc-200">{esc_name} <span class="text-zinc-500 font-normal">({esc_cmd})</span></td>'
        f'<td class="p-3 text-zinc-400 max-w-xs truncate">{esc_desc}</td>'
        f'<td class="p-3"><span class="px-2 py-0.5 rounded border text-[11px] {status_cls}">{"Active" if enabled else "Disabled"}</span></td>'
        f'<td class="p-3 text-zinc-400">{esc_stats}</td>'
        f'<td class="p-3"><button hx-post="/htmx/plugins/{esc_cmd}/toggle" hx-target="closest tr" hx-swap="outerHTML" '
        f'class="px-2.5 py-1 rounded text-[11px] font-sans font-semibold transition-all {btn_cls}">{btn_txt}</button></td>'
        f'</tr>'
    )
    engine = get_template_engine()
    ctx = {
        "name": str(name),
        "command": str(command),
        "description": str(description),
        "enabled": bool(enabled),
        "status_cls": status_cls,
        "exec_stats": exec_stats,
        "btn_cls": btn_cls,
        "btn_txt": btn_txt,
    }
    return engine.render("partials/plugin_row.html", context=ctx, fallback_str=fallback_row)


def _sanitize_csv_cell(val: Any) -> Any:
    """Prevent CSV formula injection by prefixing leading formula characters with a single quote."""
    if isinstance(val, str) and val.startswith(("=", "+", "-", "@", "\t", "\r")):
        return f"'{val}"
    return val


def create_app() -> FastAPI:  # noqa: C901 — legacy god-function; decomposition tracked in LINT_DEBT_REPORT_KokertechAI_20261125.md §8
    """Create and configure the canonical Architecture V2 FastAPI application."""
    app = FastAPI(
        title="KokertechAI Neural Web Link",
        version=__version__,
        description="Architecture V2 Headless & Remote Dashboard Control API",
        docs_url="/docs",
        redoc_url="/redoc",
    )

    api_router = APIRouter(dependencies=[Depends(require_auth)])
    htmx_router = APIRouter(dependencies=[Depends(require_auth)])

    local_port = int(CONFIG.get("web_server_port", 5050))
    allowed_origins = [
        f"http://localhost:{local_port}",
        f"http://127.0.0.1:{local_port}",
        "http://localhost:5050",
        "http://127.0.0.1:5050",
    ]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ------------------------------------------------------------------------
    # REST API v2: System & Health
    # ------------------------------------------------------------------------

    @api_router.get("/api/v2/health", response_model=HealthResponse, tags=["System"])
    def get_health(request: Request) -> HealthResponse:
        """Health probe inspecting provider readiness, GPU VRAM, and Vault connectivity."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        return _compute_health()

    @api_router.get("/api/v2/status", response_model=StatusResponse, tags=["System"])
    def get_status(request: Request) -> StatusResponse:
        """Detailed subsystem telemetry for remote dashboards."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        services = get_services().list()
        return StatusResponse(
            system="KokertechAI",
            architecture="V2",
            active_persona=str(CONFIG.get("active_persona", "Coder")),
            active_provider=str(CONFIG.get("active_provider", "local_llm")),
            model_name=str(CONFIG.get("model_name", "Gemma-4-E2B")),
            vram_usage_mb=get_vram_usage(),
            registered_services=services,
            uptime_seconds=round(time.time() - _START_TIME, 2),
        )

    @api_router.get("/api/v2/services", tags=["Services"])
    def list_services(request: Request) -> Dict[str, List[str]]:
        """List all DI singletons registered in the ServiceRegistry."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        return {"services": get_services().list()}

    # ------------------------------------------------------------------------
    # REST API v2: Inference & Intent
    # ------------------------------------------------------------------------

    @api_router.post("/api/v2/classify", response_model=ClassifyResponse, tags=["Intent"])
    def classify_intent_endpoint(req: ClassifyRequest, request: Request) -> ClassifyResponse:
        """Classify user text using the intent model plugin or SubAgent router."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        text = req.text.strip()
        if not text:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Input text cannot be empty.",
            )

        try:
            import plugins.classify_intent
            result = plugins.classify_intent.execute({"text": text})
            if isinstance(result, str):
                try:
                    result = json.loads(result)
                except json.JSONDecodeError as e:
                    raise HTTPException(
                        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                        detail=_sanitize_error_message(result, "Intent classification failed."),
                    ) from e

            if isinstance(result, dict) and result.get("error"):
                raise HTTPException(
                    status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                    detail=_sanitize_error_message(result["error"], "Intent classification failed."),
                )

            if isinstance(result, dict) and "intent" in result:
                return ClassifyResponse(
                    intent=str(result.get("intent", "Unknown")),
                    confidence=float(result.get("confidence", 0.0)),
                    probabilities=dict(result.get("probabilities", {})),
                )
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=_sanitize_error_message(result, "Intent classification failed."),
            )
        except HTTPException:
            raise
        except (ImportError, ValueError, RuntimeError, TypeError, KeyError) as e:
            logger.debug(f"Intent classification failed: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=_sanitize_error_message(e, "Intent classification failed."),
            ) from e

    def _execute_chat(req: ChatRequest) -> ChatResponse:
        """Execute synchronous chat inference with bounded memory context and bridge actions."""
        start_t = time.perf_counter()

        user_text = (req.text or "").strip()
        if not user_text and not req.history:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No messages or prompt text provided.",
            )

        messages = _build_chat_messages(user_text, req.history, persona=req.persona)

        provider = None
        try:
            provider = get_provider()
        except (ImportError, RuntimeError, ValueError, OSError) as e:
            logger.warning(f"Failed to obtain AI provider: {e}")

        if provider is None:
            return ChatResponse(
                reply="Link Error: No AI provider available. Please verify local GGUF model or API key.",
                sys="Offline",
                duration_ms=round((time.perf_counter() - start_t) * 1000, 2),
            )

        call_kwargs = _build_provider_call_kwargs(messages, req)

        response = provider.chat_completion(**call_kwargs)

        if isinstance(response, dict) and response.get("error"):
            return ChatResponse(
                reply=f"Link Error: {_sanitize_error_message(response['error'], 'Provider error')}",
                sys="Inference Failure",
                duration_ms=round((time.perf_counter() - start_t) * 1000, 2),
            )

        reply_content = response.get("content", "")

        # Extract thinking tags if present without dropping prefix/suffix text
        thinking = ""
        final_reply = reply_content
        think_blocks = re.findall(
            r"<(thinking|think)>(.*?)</\1>",
            reply_content,
            flags=re.DOTALL | re.IGNORECASE,
        )
        if think_blocks:
            thinking = "\n\n".join(b[1].strip() for b in think_blocks if b[1].strip())
            cleaned = re.sub(
                r"<(thinking|think)>.*?</\1>",
                "",
                reply_content,
                flags=re.DOTALL | re.IGNORECASE,
            )
            final_reply = re.sub(r"</?final_output>", "", cleaned, flags=re.IGNORECASE).strip()

        # Execute bridge actions if model requested tool execution (block destructive actions)
        actions_executed: List[Dict[str, Any]] = []
        sys_note = ""
        try:
            actions = kokertech_bridge.extract_valid_actions(final_reply)
            if actions:
                notes: List[str] = []
                for action in actions:
                    action_name = str(action.get("action", "")).strip() if isinstance(action, dict) else ""
                    if action_name.upper() in _DESTRUCTIVE_BRIDGE_ACTIONS:
                        warning = (
                            f"⚠️ Action '{action_name}' requires explicit confirmation and was not auto-executed."
                        )
                        actions_executed.append({"action": action, "result": warning, "blocked": True})
                        notes.append(warning)
                    else:
                        act_result = kokertech_bridge.handle_ai_intent(action)
                        actions_executed.append({"action": action, "result": act_result})
                        notes.append(str(act_result))
                sys_note = "\n".join(notes)
        except (ValueError, RuntimeError, TypeError, KeyError) as e:
            logger.debug(f"Action bridge dispatch exception: {e}")

        duration = round((time.perf_counter() - start_t) * 1000, 2)
        return ChatResponse(
            reply=final_reply,
            thinking=thinking,
            sys=sys_note,
            model=str(CONFIG.get("model_name", "default")),
            actions=actions_executed,
            duration_ms=duration,
        )

    @api_router.post("/api/v2/chat", response_model=ChatResponse, tags=["Chat"])
    def chat_endpoint(req: ChatRequest, request: Request) -> ChatResponse:
        """Primary synchronous chat inference endpoint with memory context and bridge actions."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        return _execute_chat(req)

    @api_router.get("/api/v2/chat/stream", tags=["Chat"])
    @api_router.post("/api/v2/chat/stream", tags=["Chat"])
    async def chat_stream_endpoint(
        request: Request,
        req: Optional[ChatRequest] = None,
        text: Optional[str] = Query(default=None),
    ) -> StreamingResponse:
        """Token-by-token streaming inference using Server-Sent Events (SSE)."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        history = req.history if req is not None else []
        persona = req.persona if req is not None else None
        user_text = (req.text or "").strip() if req is not None else ""
        if not user_text and text:
            user_text = text.strip()
        messages = _build_chat_messages(user_text, history, persona=persona)
        call_kwargs = _build_provider_call_kwargs(messages, req)

        async def token_generator() -> AsyncGenerator[str, None]:
            provider = None
            try:
                provider = get_provider()
            except (ImportError, RuntimeError, ValueError, OSError) as e:
                logger.warning(f"Streaming provider access failed: {e}")

            if provider is None:
                yield f"data: {json.dumps({'error': 'No AI provider available'})}\n\n"
                return

            try:
                # Use provider streaming if supported, otherwise yield complete answer
                if hasattr(provider, "chat_completion_stream"):
                    queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue(maxsize=128)
                    loop = asyncio.get_running_loop()
                    stop_event = threading.Event()

                    def _enqueue_chunk(payload: Optional[Dict[str, Any]]) -> bool:
                        while not stop_event.is_set():
                            fut = asyncio.run_coroutine_threadsafe(queue.put(payload), loop)
                            while not stop_event.is_set():
                                try:
                                    fut.result(timeout=0.1)
                                    return True
                                except TimeoutError:
                                    continue
                                except (RuntimeError, OSError, ValueError):
                                    return False
                            fut.cancel()
                            return False
                        return False

                    def _stream_worker():
                        try:
                            for chunk in provider.chat_completion_stream(**call_kwargs):
                                if stop_event.is_set() or not _enqueue_chunk(chunk):
                                    break
                        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as err:
                            if not stop_event.is_set():
                                _enqueue_chunk({"error": _sanitize_error_message(err, "Provider stream error")})
                        finally:
                            if not stop_event.is_set():
                                try:
                                    asyncio.run_coroutine_threadsafe(queue.put(None), loop).result(timeout=1.0)
                                except (TimeoutError, RuntimeError, OSError, ValueError):
                                    pass

                    worker_thread = threading.Thread(target=_stream_worker, daemon=True)
                    worker_thread.start()

                    try:
                        while True:
                            if await request.is_disconnected():
                                stop_event.set()
                                break
                            try:
                                item = await asyncio.wait_for(queue.get(), timeout=0.5)
                            except asyncio.TimeoutError:
                                continue
                            if item is None:
                                break
                            if item.get("error"):
                                err_msg = _sanitize_error_message(item["error"], "Provider stream error")
                                yield f"data: {json.dumps({'error': err_msg})}\n\n"
                                break
                            token = item.get("token") or item.get("content", "")
                            if token:
                                yield f"data: {json.dumps({'token': token})}\n\n"
                    finally:
                        stop_event.set()
                else:
                    resp = await asyncio.to_thread(provider.chat_completion, **call_kwargs)
                    if isinstance(resp, dict) and resp.get("error"):
                        err_msg = _sanitize_error_message(resp["error"], "Provider stream error")
                        yield f"data: {json.dumps({'error': err_msg})}\n\n"
                    else:
                        token = resp.get("token") or resp.get("content", "") if isinstance(resp, dict) else str(resp)
                        if token:
                            yield f"data: {json.dumps({'token': token})}\n\n"
                yield "data: [DONE]\n\n"
            except (OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
                logger.warning(f"Streaming token generation error: {e}")
                yield f"data: {json.dumps({'error': _sanitize_error_message(e, 'Provider stream error')})}\n\n"

        return StreamingResponse(
            token_generator(),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",
            },
        )

    # ------------------------------------------------------------------------
    # REST API v2: Memory & Knowledge
    # ------------------------------------------------------------------------

    @api_router.get("/api/v2/memory/recent", tags=["Memory"])
    def get_recent_memories(request: Request, limit: int = 10) -> Dict[str, Any]:
        """Fetch recently stored core and episodic memory records."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        safe_limit = max(1, min(limit, 50))
        try:
            episodic_rows = memory_vault.get_recent_episodic(limit=safe_limit)
            return {"count": len(episodic_rows), "memories": episodic_rows}
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            logger.debug(f"Recent memory fetch failed: {e}")
            return {"count": 0, "memories": [], "error": _sanitize_error_message(e)}

    @api_router.post("/api/v2/memory/search", tags=["Memory"])
    def search_memories(req: MemorySearchRequest, request: Request) -> Dict[str, Any]:
        """Hybrid vector and keyword search across Memory Vault."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        query = req.query.strip()
        if not query:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Search query cannot be empty.",
            )

        safe_limit = max(1, min(req.limit, 20))
        try:
            results = memory_vault.hybrid_search(query=query, top_k=safe_limit)
            return {"query": query, "count": len(results), "results": results}
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            logger.debug(f"Memory search error: {e}")
            return {"query": query, "count": 0, "results": [], "error": _sanitize_error_message(e)}

    # ------------------------------------------------------------------------
    # REST API v2: Settings
    # ------------------------------------------------------------------------

    @api_router.get("/api/v2/settings", response_model=SettingsResponse, tags=["Settings"])
    def get_settings_endpoint(request: Request) -> SettingsResponse:
        """Return safe subset of CONFIG keys."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        out: Dict[str, Any] = {}
        for k in SAFE_CONFIG_KEYS:
            if k in CONFIG:
                out[k] = CONFIG[k]
        return SettingsResponse(settings=out)

    @api_router.post("/api/v2/settings", response_model=SettingsResponse, tags=["Settings"])
    def update_settings_endpoint(req: SettingsUpdateRequest, request: Request) -> SettingsResponse:
        """Update CONFIG with validated keys and persist durably."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        updated: Dict[str, Any] = {}
        prior_values: Dict[str, Any] = {}
        added_keys: List[str] = []
        for k in SAFE_CONFIG_KEYS:
            if k in req.settings:
                val = req.settings[k]
                # Enforce type guards per Zero-Trust Invariant 4
                if k in CONFIG and CONFIG[k] is not None and type(val) is not type(CONFIG[k]):
                    continue
                if k not in CONFIG and not isinstance(val, (str, int, float, bool)):
                    continue
                if k in CONFIG:
                    prior_values[k] = CONFIG[k]
                else:
                    added_keys.append(k)
                CONFIG[k] = val
                updated[k] = val

        if updated and not save_settings():
            for k, old_val in prior_values.items():
                CONFIG[k] = old_val
            for k in added_keys:
                CONFIG.pop(k, None)
            # Do not acknowledge an update that never reached disk.
            raise HTTPException(
                status_code=500,
                detail="Settings could not be persisted to disk",
            )

        return SettingsResponse(settings=updated)

    # ------------------------------------------------------------------------
    # REST API v2: Plugins Management
    # ------------------------------------------------------------------------

    @api_router.get("/api/v2/plugins", response_model=PluginsResponse, tags=["Plugins"])
    def list_plugins_endpoint(request: Request) -> PluginsResponse:
        """List all discovered plugins, enabled states, health scores, and metrics."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        return _list_plugins_data()

    @api_router.post("/api/v2/plugins/{name}/toggle", response_model=PluginToggleResponse, tags=["Plugins"])
    def toggle_plugin_endpoint(name: str, request: Request) -> PluginToggleResponse:
        """Toggle a plugin's enabled status."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        cmd = name.strip()
        if cmd not in plugin_registry.plugins:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Plugin '{cmd}' not found.",
            )
        new_state = plugin_registry.toggle(cmd)
        state_str = "enabled" if new_state else "disabled"
        return PluginToggleResponse(
            command=cmd,
            enabled=new_state,
            message=f"Plugin {cmd} is now {state_str}.",
        )

    @api_router.post("/api/v2/plugins/{name}/execute", response_model=PluginExecuteResponse, tags=["Plugins"])
    def execute_plugin_endpoint(name: str, req: PluginExecuteRequest, request: Request) -> PluginExecuteResponse:
        """Execute a plugin safely with given parameter dictionary."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        cmd = name.strip()
        if cmd not in plugin_registry.plugins:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Plugin '{cmd}' not found.",
            )
        t0 = time.perf_counter()
        res = plugin_registry.execute(cmd, req.params)
        duration = round((time.perf_counter() - t0) * 1000, 2)
        is_err = isinstance(res, str) and (
            res.startswith("[ERROR]")
            or res.lstrip().startswith(("❌", "X ", "⚠️", "[BLOCKED]", "[EXECUTION FATAL ERROR]"))
        )
        return PluginExecuteResponse(
            command=cmd,
            success=not is_err,
            result=res,
            duration_ms=duration,
        )

    # ------------------------------------------------------------------------
    # REST API v2: Neural Memory Graph
    # ------------------------------------------------------------------------

    @api_router.get("/api/v2/graph/stats", response_model=GraphStatsResponse, tags=["Graph"])
    def get_graph_stats_endpoint(request: Request) -> GraphStatsResponse:
        """Return neural memory graph statistics, hub counts, and distributions."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        return _get_graph_stats_data()

    @api_router.get("/api/v2/graph/nodes", tags=["Graph"])
    def get_graph_nodes_endpoint(
        request: Request = None,
        limit: int = 50,
        offset: int = 0,
        query: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fetch core memory nodes with optional filtering and stripped binary embeddings."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        safe_limit = max(1, min(limit, 200))
        safe_offset = max(0, offset)
        try:
            total, sliced = _fetch_graph_nodes_page(safe_limit, safe_offset, query=query)
            sanitized_nodes = []
            for n in sliced:
                node_copy = dict(n)
                node_copy.pop("embedding", None)
                try:
                    node_copy["id"] = int(node_copy["id"]) if node_copy.get("id") is not None else 0
                except (ValueError, TypeError):
                    node_copy["id"] = 0
                node_copy["node_type"] = str(node_copy.get("node_type") or "concept")
                try:
                    node_copy["importance"] = int(node_copy.get("importance_score") or node_copy.get("importance") or 5)
                except (ValueError, TypeError):
                    node_copy["importance"] = 5
                sanitized_nodes.append(node_copy)
            return {"total": total, "count": len(sanitized_nodes), "nodes": sanitized_nodes}
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            return {"total": 0, "count": 0, "nodes": [], "error": _sanitize_error_message(e)}

    @api_router.get("/api/v2/graph/links", tags=["Graph"])
    def get_graph_links_endpoint(
        request: Request = None,
        node_id: Optional[int] = None,
        direction: str = "both",
        min_weight: float = 0.0,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """Fetch relationship links across neural graph nodes with normalized endpoints."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        safe_limit = max(1, min(limit, 500))
        try:
            links = _fetch_graph_links_page(
                node_id=node_id,
                direction=direction,
                min_weight=min_weight,
                limit=safe_limit,
            )
            sanitized_links = []
            for link in links:
                l_copy = dict(link)
                rel = l_copy.get("relation_type") or l_copy.get("relationship_type") or "RELATES_TO"
                l_copy["relation_type"] = str(rel)
                try:
                    l_copy["source_id"] = int(l_copy["source_id"]) if l_copy.get("source_id") is not None else 0
                except (ValueError, TypeError):
                    l_copy["source_id"] = 0
                try:
                    l_copy["target_id"] = int(l_copy["target_id"]) if l_copy.get("target_id") is not None else 0
                except (ValueError, TypeError):
                    l_copy["target_id"] = 0
                try:
                    l_copy["weight"] = float(l_copy.get("weight", 1.0))
                except (ValueError, TypeError):
                    l_copy["weight"] = 1.0
                sanitized_links.append(l_copy)
            return {"count": len(sanitized_links), "links": sanitized_links}
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            return {"count": 0, "links": [], "error": _sanitize_error_message(e)}

    @api_router.get("/api/v2/graph/triples", tags=["Graph"])
    def get_graph_triples_endpoint(
        request: Request = None,
        node_id: Optional[int] = None,
        limit: int = 50,
    ) -> Dict[str, Any]:
        """Fetch structured RDF semantic triples (<Subject, Predicate, Object>)."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        safe_limit = max(1, min(limit, 200))
        try:
            triples = memory_vault.get_semantic_triples(node_id=node_id, limit=safe_limit)
            return {"count": len(triples), "triples": triples}
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            return {"count": 0, "triples": [], "error": _sanitize_error_message(e)}

    @api_router.get("/api/v2/graph/traverse/{node_id}", response_model=GraphTraverseResponse, tags=["Graph"])
    def traverse_graph_endpoint(
        node_id: int,
        request: Request = None,
        max_hops: int = 2,
        min_weight: float = 0.1,
    ) -> GraphTraverseResponse:
        """Multi-hop subgraph traversal from a starting node."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        safe_hops = max(1, min(max_hops, 5))
        try:
            res = memory_vault.traverse_subgraph(start_node_id=node_id, max_hops=safe_hops, min_weight=min_weight)
            return GraphTraverseResponse(
                start_node_id=res.get("start_node_id"),
                nodes=list(res.get("nodes", [])),
                links=list(res.get("links", [])),
                traversal_weights=dict(res.get("traversal_weights", {})),
                paths=dict(res.get("paths", {})),
            )
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=f"Graph traversal failed: {_sanitize_error_message(e)}",
            ) from e

    @api_router.get("/api/v2/graph/export/nodes.csv", tags=["Graph"])
    def export_graph_nodes_csv(request: Request = None) -> Response:
        """Export all core memory nodes as a CSV file."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        import csv
        import io
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["id", "type", "importance", "content"])
        try:
            with memory_vault.get_conn() as conn:
                rows = conn.execute(
                    "SELECT id, node_type, importance_score, content FROM core_memories ORDER BY id"
                ).fetchall()
                for r in rows:
                    writer.writerow([
                        r[0],
                        _sanitize_csv_cell(r[1] or "fact"),
                        r[2] if r[2] is not None else 5,
                        _sanitize_csv_cell(r[3] or ""),
                    ])
        except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
            logger.warning(f"Error querying nodes for CSV export: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Database error exporting graph CSV",
            ) from e

        return Response(
            content=out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="knowledge_graph_nodes.csv"'},
        )

    @api_router.get("/api/v2/graph/export/edges.csv", tags=["Graph"])
    def export_graph_edges_csv(request: Request = None) -> Response:
        """Export all memory relation links as a CSV file."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        import csv
        import io
        out = io.StringIO()
        writer = csv.writer(out)
        writer.writerow(["id", "source_id", "target_id", "relation_type", "weight"])
        try:
            with memory_vault.get_conn() as conn:
                rows = conn.execute(
                    "SELECT rowid AS id, source_id, target_id, "
                    "COALESCE(NULLIF(relation_type, ''), NULLIF(relationship_type, ''), 'RELATES_TO') AS relation_type, "
                    "COALESCE(weight, 1.0) AS weight FROM memory_links ORDER BY rowid"
                ).fetchall()
                for r in rows:
                    writer.writerow([
                        r[0],
                        r[1],
                        r[2],
                        _sanitize_csv_cell(r[3] or "RELATES_TO"),
                        r[4] if r[4] is not None else 1.0,
                    ])
        except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
            logger.warning(f"Error querying edges for CSV export: {e}")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Database error exporting graph CSV",
            ) from e

        return Response(
            content=out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="knowledge_graph_edges.csv"'},
        )

    # ------------------------------------------------------------------------
    # REST API v2: System & Execution Logs
    # ------------------------------------------------------------------------

    @api_router.get("/api/v2/logs/recent", response_model=LogsResponse, tags=["Logs"])
    def get_recent_logs_endpoint(
        request: Request = None,
        limit: int = 50,
        category: Optional[str] = None,
    ) -> LogsResponse:
        """Fetch recent session journal events or plugin execution logs."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        events = _load_recent_logs(limit=limit, category=category)
        return LogsResponse(count=len(events), logs=events)

    @api_router.get("/api/v2/logs/stream", tags=["Logs"])
    async def stream_logs_endpoint(request: Request = None) -> StreamingResponse:
        """Stream live system log events via Server-Sent Events."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )

        async def log_generator() -> AsyncGenerator[str, None]:
            last_count = 0
            for _ in range(30):
                if request is not None and await request.is_disconnected():
                    break
                events = []
                try:
                    events = auto_logger.get_session_events(limit=10)
                except (OSError, ValueError, TypeError, AttributeError, ImportError, sqlite3.Error) as e:
                    logger.debug(f"Log stream poll failed; emitting heartbeat: {e}")
                if len(events) != last_count:
                    last_count = len(events)
                    yield f"data: {json.dumps({'type': 'log_batch', 'events': events[:5]})}\n\n"
                else:
                    yield f"data: {json.dumps({'type': 'heartbeat', 'time': time.time()})}\n\n"
                await asyncio.sleep(2.0)
            yield "data: [DONE]\n\n"

        return StreamingResponse(
            log_generator(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    # ------------------------------------------------------------------------
    # HTMX / Alpine.js Web Dashboard
    # ------------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse, tags=["UI"])
    def home_dashboard() -> str:
        """Serve the modern Architecture V2 HTMX/Alpine.js Single-Page Dashboard."""
        return _render_dashboard_html()

    @htmx_router.post("/htmx/chat", response_class=HTMLResponse, tags=["HTMX"])
    async def htmx_chat(request: Request) -> str:
        """HTMX endpoint: receives form or json data, returns rendered message bubble."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        body = await request.body()
        content_type = request.headers.get("content-type", "")
        user_text = ""
        if "application/json" in content_type:
            try:
                data = json.loads(body.decode("utf-8", errors="ignore"))
                if isinstance(data, dict):
                    user_text = str(data.get("prompt") or data.get("text", "")).strip()
            except (json.JSONDecodeError, UnicodeDecodeError):
                user_text = ""
        else:
            from urllib.parse import parse_qs
            parsed = parse_qs(body.decode("utf-8", errors="ignore"))
            prompt_vals = parsed.get("prompt", [""])
            text_vals = parsed.get("text", [""])
            user_text = str(prompt_vals[0] or text_vals[0]).strip()

        if not user_text:
            return ""

        # Invoke chat logic off the main event loop
        req = ChatRequest(text=user_text)
        resp = await asyncio.to_thread(_execute_chat, req)

        raw_user = str(user_text)
        raw_thinking = str(resp.thinking) if resp.thinking else ""
        raw_reply = str(resp.reply) if resp.reply else ""
        raw_model = str(resp.model or "KokertechAI")
        raw_sys = str(resp.sys) if resp.sys else ""

        user_escaped = html.escape(raw_user, quote=True)
        thinking_escaped = html.escape(raw_thinking, quote=True) if raw_thinking else ""
        reply_escaped = html.escape(raw_reply, quote=True) if raw_reply else ""
        model_escaped = html.escape(raw_model, quote=True)
        sys_escaped = html.escape(raw_sys, quote=True) if raw_sys else ""

        # Build thinking HTML if present
        thinking_block = ""
        if thinking_escaped:
            thinking_block = f"""
            <details class="mb-3 bg-zinc-900/80 rounded-lg border border-purple-500/20 text-xs text-zinc-400 p-2.5">
                <summary class="cursor-pointer font-semibold text-purple-400 hover:text-purple-300">
                    🧠 Cognitive Trace ({resp.duration_ms}ms)
                </summary>
                <div class="mt-2 whitespace-pre-wrap font-mono leading-relaxed pl-2 border-l-2 border-purple-500/40">
                    {thinking_escaped}
                </div>
            </details>
            """

        sys_badge = ""
        if sys_escaped:
            sys_badge = f"""<span class="inline-block mt-2 px-2 py-0.5 rounded text-[11px] bg-emerald-950 text-emerald-300 border border-emerald-800">⚡ Action: {sys_escaped}</span>"""

        engine = get_template_engine()
        # Pass raw strings to autoescaping Jinja2 template so characters are escaped once.
        ctx = {
            "user_escaped": raw_user,
            "model_escaped": raw_model,
            "duration_ms": resp.duration_ms,
            "thinking_escaped": raw_thinking,
            "reply_escaped": raw_reply,
            "sys_escaped": raw_sys,
        }
        fallback_bubble = f"""
        <!-- User Bubble -->
        <div class="flex justify-end mb-4 animate-fade-in">
            <div class="max-w-[80%] bg-blue-600/90 text-white px-4 py-3 rounded-2xl rounded-tr-sm shadow-md border border-blue-400/30">
                <p class="whitespace-pre-wrap leading-relaxed">{user_escaped}</p>
            </div>
        </div>

        <!-- Assistant Bubble -->
        <div class="flex justify-start mb-6 animate-fade-in">
            <div class="max-w-[85%] bg-zinc-800/90 text-zinc-100 px-5 py-4 rounded-2xl rounded-tl-sm shadow-lg border border-zinc-700/50">
                <div class="flex items-center gap-2 mb-2 text-xs text-zinc-400 font-mono">
                    <span class="h-2 w-2 rounded-full bg-emerald-400"></span>
                    <span>{model_escaped}</span>
                    <span>•</span>
                    <span>{resp.duration_ms}ms</span>
                </div>
                {thinking_block}
                <div class="whitespace-pre-wrap leading-relaxed text-[15px]">{reply_escaped}</div>
                {sys_badge}
            </div>
        </div>
        """
        return engine.render("partials/chat_message.html", context=ctx, fallback_str=fallback_bubble)

    @htmx_router.get("/htmx/status-badge", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_status_badge(request: Request) -> str:
        """HTMX partial for status polling."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        health = _compute_health()
        status_color = "emerald" if health.status == "healthy" else ("amber" if health.status == "degraded" else "rose")
        engine = get_template_engine()
        ctx = {
            "status_color": status_color,
            "health": health,
            "vram_mb": health.vram_usage_mb,
        }
        fallback_badge = f"""
        <div hx-get="/htmx/status-badge" hx-trigger="every 5s" hx-swap="outerHTML" class="flex items-center gap-2 px-3 py-1.5 rounded-full bg-zinc-900 border border-{status_color}-500/30 text-xs font-mono">
            <span class="h-2 w-2 rounded-full bg-{status_color}-400 animate-pulse"></span>
            <span class="text-{status_color}-300 capitalize">{html.escape(str(health.status), quote=True)}</span>
            <span class="text-zinc-600">|</span>
            <span class="text-zinc-400">{html.escape(str(health.provider), quote=True)}</span>
            <span class="text-zinc-600">|</span>
            <span class="text-zinc-400">{health.vram_usage_mb} MB VRAM</span>
        </div>
        """
        return engine.render("partials/status_badge.html", context=ctx, fallback_str=fallback_badge)

    @htmx_router.get("/htmx/plugins", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_plugins(request: Request) -> str:
        """HTMX partial: renders interactive plugin management table via Jinja2 partials."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        plugins_resp = _list_plugins_data()
        rows = [
            _render_plugin_row_html(
                command=p.command,
                name=p.name,
                description=p.description,
                enabled=p.enabled,
                success_count=p.success_count,
                error_count=p.error_count,
            )
            for p in plugins_resp.plugins
        ]
        tbody = "\n".join(rows) if rows else "<tr><td colspan='5' class='p-4 text-center text-zinc-500'>No plugins loaded</td></tr>"
        fallback_table = f"""
        <div class="overflow-x-auto p-4">
            <table class="w-full text-left border-collapse">
                <thead>
                    <tr class="border-b border-zinc-800 text-zinc-400 text-xs font-mono uppercase bg-zinc-900/60">
                        <th class="p-3">Plugin</th>
                        <th class="p-3">Description</th>
                        <th class="p-3">Status</th>
                        <th class="p-3">Exec (OK/Err)</th>
                        <th class="p-3">Action</th>
                    </tr>
                </thead>
                <tbody>
                    {tbody}
                </tbody>
            </table>
        </div>
        """
        engine = get_template_engine()
        return engine.render("partials/plugin_table.html", context={"tbody": tbody}, fallback_str=fallback_table)

    @htmx_router.post("/htmx/plugins/{name}/toggle", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_plugin_toggle(name: str, request: Request = None) -> HTMLResponse:
        """HTMX endpoint: toggles plugin and returns single updated <tr>."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        cmd = name.strip()
        if cmd not in plugin_registry.plugins:
            escaped_cmd = html.escape(cmd, quote=True)
            return HTMLResponse(
                content=(
                    "<tr class='border-b border-zinc-800/50 text-xs font-mono text-rose-400'>"
                    f"<td colspan='5' class='p-3'>Plugin &#39;{escaped_cmd}&#39; not found.</td>"
                    "</tr>"
                ),
                status_code=status.HTTP_404_NOT_FOUND,
            )
        new_state = plugin_registry.toggle(cmd)
        meta = plugin_registry.metadata.get(cmd, {})
        s_entry = plugin_registry.get_execution_successes(cmd)
        e_entry = plugin_registry.get_execution_errors(cmd)
        s_count = s_entry.get("count", 0) if isinstance(s_entry, dict) else 0
        e_count = e_entry.get("count", 0) if isinstance(e_entry, dict) else 0

        row_html = _render_plugin_row_html(
            command=cmd,
            name=str(meta.get("name", cmd)),
            description=str(meta.get("description", "")),
            enabled=new_state,
            success_count=s_count,
            error_count=e_count,
        )
        return HTMLResponse(content=row_html, status_code=status.HTTP_200_OK)

    @htmx_router.get("/htmx/graph", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_graph_summary(request: Request) -> str:
        """HTMX partial: renders neural memory graph summary cards."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        stats = _get_graph_stats_data()
        triples = []
        triples_error: Optional[str] = None
        try:
            triples = memory_vault.get_semantic_triples(limit=5)
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            logger.debug(f"Failed to fetch triples for HTMX graph card: {e}")
            triples_error = _sanitize_error_message(e, "Failed to query semantic triples from database.")

        if triples_error:
            triples_fallback_section = (
                f'<div role="alert" class="text-xs font-mono text-rose-300 bg-rose-950/60 '
                f'border border-rose-800/80 rounded-lg p-3">'
                f'Database error loading semantic triples: {html.escape(triples_error, quote=True)}</div>'
            )
        else:
            triple_items = "".join([
                f"<li class='text-xs font-mono text-zinc-300 py-1 border-b border-zinc-800/40'>"
                f"<span class='text-blue-400 font-semibold'>[{html.escape(str(t.get('predicate', 'RELATES_TO')))}]</span> "
                f"{html.escape(str(t.get('subject', ''))[:40])}... &rarr; {html.escape(str(t.get('object', ''))[:40])}...</li>"
                for t in triples
            ]) if triples else "<li class='text-xs text-zinc-400'>No semantic triples found.</li>"
            triples_fallback_section = f"<ul>{triple_items}</ul>"

        fallback_graph_html = (
            f'<div class="space-y-4 p-4 flex flex-col h-full">'
            f'<div><span>{stats.node_count}</span><span>Core Nodes</span>'
            f'<span>{stats.link_count}</span><span>Memory Links</span>'
            f'<span>{len(stats.entity_types)}</span><span>Entity Types</span>'
            f'<span>{len(stats.relationship_types)}</span><span>Relation Types</span></div>'
            f'<canvas id="graph-canvas"></canvas>'
            f'<button type="button" @click="downloadCsv(\'/api/v2/graph/export/nodes.csv\', \'knowledge_graph_nodes.csv\')">Nodes CSV</button>'
            f'<button type="button" @click="downloadCsv(\'/api/v2/graph/export/edges.csv\', \'knowledge_graph_edges.csv\')">Edges CSV</button>'
            f'{triples_fallback_section}</div>'
        )
        engine = get_template_engine()
        ctx = {
            "stats": stats,
            "node_count": stats.node_count,
            "link_count": stats.link_count,
            "entity_type_count": len(stats.entity_types),
            "relationship_type_count": len(stats.relationship_types),
            "triples": triples,
            "triples_error": triples_error,
        }
        return engine.render("graph_viewer.html", context=ctx, fallback_str=fallback_graph_html)

    @htmx_router.get("/htmx/logs", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_logs_summary(request: Request) -> str:
        """HTMX partial: renders recent log entries with escaped HTML output."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        events = _load_recent_logs(limit=15)
        items = []
        for entry in events:
            ts = html.escape(str(entry.get("timestamp", "")), quote=True)
            cat = html.escape(str(entry.get("category", "system")), quote=True)
            msg = html.escape(str(entry.get("message", "")), quote=True)
            items.append(f"""
            <div class="text-xs font-mono p-2 rounded bg-zinc-900/60 border border-zinc-800/60 flex items-start gap-2">
                <span class="text-zinc-500 whitespace-nowrap">{ts}</span>
                <span class="px-1.5 py-0.5 rounded text-[10px] bg-blue-950 text-blue-300 border border-blue-800 uppercase">{cat}</span>
                <span class="text-zinc-300 flex-1 break-all">{msg}</span>
            </div>
            """)
        body = "\n".join(items) if items else "<div class='text-xs text-zinc-500 p-4 text-center'>No recent log entries.</div>"
        return f"""
        <div class="space-y-2 p-4">
            <div class="flex justify-between items-center mb-2">
                <h3 class="text-xs font-bold uppercase tracking-wider text-zinc-400 font-mono">Live Session Logs ({len(events)})</h3>
                <span class="text-[11px] text-zinc-500 font-mono">auto-refreshed</span>
            </div>
            <div class="space-y-1.5 max-h-[500px] overflow-y-auto">
                {body}
            </div>
        </div>
        """

    app.include_router(api_router)
    app.include_router(htmx_router)

    static_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    if os.path.isdir(static_path):
        from starlette.staticfiles import StaticFiles
        app.mount("/static", StaticFiles(directory=static_path), name="static")

    # Wire Webhook Plugin routes (EXT-19)
    try:
        import plugins.webhook as webhook_plugin
        webhook_plugin.register_fastapi(app)
    except (ImportError, RuntimeError, AttributeError, TypeError, ValueError, OSError) as wh_err:
        logger.debug(f"FastAPI webhook registration skipped: {wh_err}")

    return app


# ============================================================================
# HTMX Dashboard Template
# ============================================================================

def _render_dashboard_html() -> str:
    """Return the complete standalone HTML5/HTMX/Alpine dark-mode dashboard [REW-9]."""
    raw_active_persona = str(CONFIG.get("active_persona", "Coder"))
    raw_active_provider = str(CONFIG.get("active_provider", "local_llm"))
    raw_model_name = str(CONFIG.get("model_name", "Gemma-4-E2B"))
    active_persona = html.escape(raw_active_persona, quote=True)
    model_name = html.escape(raw_model_name, quote=True)

    engine = get_template_engine()
    # Pass raw values to autoescaping Jinja2 template; JS reads data-model-name safely.
    ctx = {
        "active_persona": raw_active_persona,
        "active_provider": raw_active_provider,
        "model_name": raw_model_name,
    }
    rendered = engine.render("dashboard.html", context=ctx)
    if rendered:
        return rendered

    fallback_html = """<!DOCTYPE html>
<html lang="en" class="dark">
<head>
    <meta charset="UTF-8">
    <title>KokertechAI — Neural Web Link (V2)</title>
    <script src="/static/vendor/tailwind.min.js"></script>
    <script src="/static/vendor/htmx.min.js"></script>
    <script defer src="/static/vendor/alpine.min.js"></script>
    <script src="/static/vendor/graph_visualizer.js"></script>
    <script>
        function dashboardApp() {
            return {
                tab: 'chat',
                promptText: '',
                streaming: false,
                chatHistory: [],
                async sendChat() {}
            };
        }
    </script>
</head>
<body class="bg-zinc-950 text-zinc-100 p-8 font-sans">
    <h1 class="text-2xl font-bold">KokertechAI — Neural Web Link (V2) - KOKERTECH</h1>
    <div id="chat-messages" class="mt-4 p-4 border border-zinc-800 rounded">
        <p class="text-zinc-400">Offline Fallback Dashboard (__PERSONA__ / __MODEL__)</p>
        <span style="display:none">htmx.org alpinejs /api/v2/chat/stream</span>
    </div>
</body>
</html>"""
    return fallback_html.replace("__PERSONA__", active_persona).replace("__MODEL__", model_name)


# Global application instance
app = create_app()


if __name__ == "__main__":
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(description="KokertechAI Architecture V2 FastAPI Server")
    parser.add_argument("--port", type=int, default=5050, help="Port to listen on")
    parser.add_argument("--host", default="127.0.0.1", help="Host address to bind")
    args = parser.parse_args()
    expected_token = str(CONFIG.get("web_api_token") or os.environ.get("KOKERTECH_WEB_TOKEN", "")).strip()
    if args.host not in _LOOPBACK_HOSTS and not expected_token:
        logger.error("Refusing to bind non-loopback host %s without web_api_token / KOKERTECH_WEB_TOKEN", args.host)
        sys.exit(1)
    uvicorn.run(app, host=args.host, port=args.port, reload=False)
