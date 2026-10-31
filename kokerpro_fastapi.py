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

import asyncio
import html
import json
import os
import sqlite3
import threading
import time
from typing import Any, AsyncGenerator, Dict, List, Literal, Optional

from fastapi import FastAPI, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from ai_base import get_provider
import auto_logger
from config import CONFIG, save_settings
from logging_config import get_logger
import memory_vault
import kokertech_bridge
from plugin_registry import registry as plugin_registry
from services import get_services
from utils.gpu import get_vram_usage

logger = get_logger(name="FastAPIWeb")

# Safe configuration keys permitted to be queried or updated over the web API
SAFE_CONFIG_KEYS = [
    "active_provider",
    "model_name",
    "tts_enabled",
    "notifications_enabled",
    "chat_history_enabled",
    "freeform_mode",
    "vram_limit_mb",
    "keepalive_max_ticks",
    "active_theme",
    "active_persona",
]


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


def _is_authorized(request: Request) -> bool:
    """Validate bearer token or X-API-Key if web authentication is configured."""
    expected = str(CONFIG.get("web_api_token") or os.environ.get("KOKERTECH_WEB_TOKEN", "")).strip()
    if not expected:
        return True
    auth_header = request.headers.get("Authorization", "").strip()
    token = auth_header[7:].strip() if auth_header.startswith("Bearer ") else request.headers.get("X-API-Key", "").strip()
    return token == expected


def create_app() -> FastAPI:
    """Create and configure the canonical Architecture V2 FastAPI application."""
    app = FastAPI(
        title="KokertechAI Neural Web Link",
        version="2.0.0",
        description="Architecture V2 Headless & Remote Dashboard Control API",
        docs_url="/docs",
        redoc_url="/redoc",
    )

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

    @app.get("/api/v2/health", response_model=HealthResponse, tags=["System"])
    def get_health() -> HealthResponse:
        """Health probe inspecting provider readiness, GPU VRAM, and Vault connectivity."""
        provider_name = str(CONFIG.get("active_provider", "offline"))
        model_name = str(CONFIG.get("model_name", "unknown"))
        vram_mb = get_vram_usage()

        vault_ok = True
        core_count = 0
        try:
            core_count = len(memory_vault.get_all_core_memories())
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            logger.debug(f"Vault count probe failed in health check: {e}")
            vault_ok = False

        prov = None
        try:
            prov = get_provider()
        except (ImportError, RuntimeError, ValueError, OSError) as e:
            logger.debug(f"Provider probe failed in health check: {e}")

        is_healthy = prov is not None and vault_ok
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

    @app.get("/api/v2/status", response_model=StatusResponse, tags=["System"])
    def get_status() -> StatusResponse:
        """Detailed subsystem telemetry for remote dashboards."""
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

    @app.get("/api/v2/services", tags=["Services"])
    def list_services() -> Dict[str, List[str]]:
        """List all DI singletons registered in the ServiceRegistry."""
        return {"services": get_services().list()}

    # ------------------------------------------------------------------------
    # REST API v2: Inference & Intent
    # ------------------------------------------------------------------------

    @app.post("/api/v2/classify", response_model=ClassifyResponse, tags=["Intent"])
    def classify_intent_endpoint(req: ClassifyRequest) -> ClassifyResponse:
        """Classify user text using the intent model plugin or SubAgent router."""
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
                except json.JSONDecodeError:
                    return ClassifyResponse(intent="Unknown", confidence=0.0, error=result)

            if isinstance(result, dict) and "intent" in result:
                return ClassifyResponse(
                    intent=str(result.get("intent", "Unknown")),
                    confidence=float(result.get("confidence", 0.0)),
                    probabilities=dict(result.get("probabilities", {})),
                )
            return ClassifyResponse(intent="General", confidence=0.5, error=str(result))
        except (ImportError, ValueError, RuntimeError, TypeError, KeyError) as e:
            logger.debug(f"Intent classification failed: {e}")
            return ClassifyResponse(intent="General", confidence=0.0, error=str(e))

    @app.post("/api/v2/chat", response_model=ChatResponse, tags=["Chat"])
    def chat_endpoint(req: ChatRequest) -> ChatResponse:
        """Primary synchronous chat inference endpoint with memory context and bridge actions."""
        start_t = time.perf_counter()

        user_text = (req.text or "").strip()
        if not user_text and not req.history:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="No messages or prompt text provided.",
            )

        # Build message history
        messages: List[Dict[str, str]] = []

        # Retrieve core memories for context grounding
        memories = ""
        try:
            memories = memory_vault.retrieve_all_memories()
        except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
            logger.debug(f"Memory retrieval fallback in /api/v2/chat: {e}")

        if memories:
            messages.append({"role": "system", "content": f"Core memories: {memories}"})

        for msg in req.history:
            messages.append({"role": msg.role, "content": msg.content})

        if user_text:
            messages.append({"role": "user", "content": user_text})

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

        call_kwargs: Dict[str, Any] = {"messages": messages}
        if req.temperature is not None:
            call_kwargs["temperature"] = req.temperature
        if req.max_tokens is not None:
            call_kwargs["max_tokens"] = req.max_tokens

        response = provider.chat_completion(**call_kwargs)

        if "error" in response:
            return ChatResponse(
                reply=f"Link Error: {response['error']}",
                sys="Inference Failure",
                duration_ms=round((time.perf_counter() - start_t) * 1000, 2),
            )

        reply_content = response.get("content", "")

        # Extract thinking tags if present
        thinking = ""
        final_reply = reply_content
        if "<thinking>" in reply_content and "</thinking>" in reply_content:
            parts = reply_content.split("</thinking>", 1)
            thinking = parts[0].replace("<thinking>", "").strip()
            final_reply = parts[1].replace("<final_output>", "").replace("</final_output>", "").strip()
        elif "<think>" in reply_content and "</think>" in reply_content:
            parts = reply_content.split("</think>", 1)
            thinking = parts[0].replace("<think>", "").strip()
            final_reply = parts[1].replace("<final_output>", "").replace("</final_output>", "").strip()

        # Execute bridge actions if model requested tool execution
        actions_executed: List[Dict[str, Any]] = []
        sys_note = ""
        try:
            actions = kokertech_bridge.extract_valid_actions(final_reply)
            if actions:
                for action in actions:
                    act_result = kokertech_bridge.handle_ai_intent(action)
                    actions_executed.append({"action": action, "result": act_result})
                    sys_note = str(act_result)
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

    @app.get("/api/v2/chat/stream", tags=["Chat"])
    @app.post("/api/v2/chat/stream", tags=["Chat"])
    async def chat_stream_endpoint(
        req: Optional[ChatRequest] = None,
        text: Optional[str] = Query(default=None),
    ) -> StreamingResponse:
        """Token-by-token streaming inference using Server-Sent Events (SSE)."""
        messages: List[Dict[str, str]] = []
        user_text = ""
        if req is not None:
            for msg in req.history:
                messages.append({"role": msg.role, "content": msg.content})
            if req.text:
                user_text = req.text
        if not user_text and text:
            user_text = text
        if user_text:
            messages.append({"role": "user", "content": user_text})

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
                    queue: asyncio.Queue[Optional[Dict[str, Any]]] = asyncio.Queue()
                    loop = asyncio.get_running_loop()

                    def _stream_worker():
                        try:
                            for chunk in provider.chat_completion_stream(messages=messages):
                                loop.call_soon_threadsafe(queue.put_nowait, chunk)
                        except (OSError, ValueError, RuntimeError, TypeError, KeyError) as err:
                            loop.call_soon_threadsafe(queue.put_nowait, {"error": str(err)})
                        finally:
                            loop.call_soon_threadsafe(queue.put_nowait, None)

                    worker_thread = threading.Thread(target=_stream_worker, daemon=True)
                    worker_thread.start()

                    while True:
                        item = await queue.get()
                        if item is None:
                            break
                        if item.get("error"):
                            yield f"data: {json.dumps({'error': str(item['error'])})}\n\n"
                            break
                        token = item.get("token") or item.get("content", "")
                        if token:
                            yield f"data: {json.dumps({'token': token})}\n\n"
                else:
                    resp = await asyncio.to_thread(provider.chat_completion, messages=messages)
                    if isinstance(resp, dict) and resp.get("error"):
                        yield f"data: {json.dumps({'error': str(resp['error'])})}\n\n"
                    else:
                        token = resp.get("token") or resp.get("content", "") if isinstance(resp, dict) else str(resp)
                        if token:
                            yield f"data: {json.dumps({'token': token})}\n\n"
                yield "data: [DONE]\n\n"
            except (OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
                logger.warning(f"Streaming token generation error: {e}")
                yield f"data: {json.dumps({'error': str(e)})}\n\n"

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

    @app.get("/api/v2/memory/recent", tags=["Memory"])
    def get_recent_memories(limit: int = 10) -> Dict[str, Any]:
        """Fetch recently stored core and episodic memory records."""
        safe_limit = max(1, min(limit, 50))
        try:
            episodic_rows = memory_vault.get_recent_episodic(limit=safe_limit)
            return {"count": len(episodic_rows), "memories": episodic_rows}
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            logger.debug(f"Recent memory fetch failed: {e}")
            return {"count": 0, "memories": [], "error": str(e)}

    @app.post("/api/v2/memory/search", tags=["Memory"])
    def search_memories(req: MemorySearchRequest) -> Dict[str, Any]:
        """Hybrid vector and keyword search across Memory Vault."""
        query = req.query.strip()
        if not query:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Search query cannot be empty.",
            )

        safe_limit = max(1, min(req.limit, 20))
        try:
            results = memory_vault.hybrid_search(query=query, limit=safe_limit)
            return {"query": query, "count": len(results), "results": results}
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            logger.debug(f"Memory search error: {e}")
            return {"query": query, "count": 0, "results": [], "error": str(e)}

    # ------------------------------------------------------------------------
    # REST API v2: Settings
    # ------------------------------------------------------------------------

    @app.get("/api/v2/settings", response_model=SettingsResponse, tags=["Settings"])
    def get_settings_endpoint() -> SettingsResponse:
        """Return safe subset of CONFIG keys."""
        out: Dict[str, Any] = {}
        for k in SAFE_CONFIG_KEYS:
            if k in CONFIG:
                out[k] = CONFIG[k]
        return SettingsResponse(settings=out)

    @app.post("/api/v2/settings", response_model=SettingsResponse, tags=["Settings"])
    def update_settings_endpoint(req: SettingsUpdateRequest, request: Request) -> SettingsResponse:
        """Update CONFIG with validated keys and persist durably."""
        if not _is_authorized(request):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Unauthorized: valid bearer token or X-API-Key required.",
            )
        updated: Dict[str, Any] = {}
        for k in SAFE_CONFIG_KEYS:
            if k in req.settings:
                val = req.settings[k]
                # Enforce type guards per Zero-Trust Invariant 4
                if k in CONFIG and type(val) is not type(CONFIG[k]):
                    continue
                CONFIG[k] = val
                updated[k] = val

        if updated:
            save_settings()

        return SettingsResponse(settings=updated)

    # ------------------------------------------------------------------------
    # REST API v2: Plugins Management
    # ------------------------------------------------------------------------

    @app.get("/api/v2/plugins", response_model=PluginsResponse, tags=["Plugins"])
    def list_plugins_endpoint() -> PluginsResponse:
        """List all discovered plugins, enabled states, health scores, and metrics."""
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

    @app.post("/api/v2/plugins/{name}/toggle", response_model=PluginToggleResponse, tags=["Plugins"])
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

    @app.post("/api/v2/plugins/{name}/execute", response_model=PluginExecuteResponse, tags=["Plugins"])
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
        is_err = isinstance(res, str) and res.startswith("[ERROR]")
        return PluginExecuteResponse(
            command=cmd,
            success=not is_err,
            result=res,
            duration_ms=duration,
        )

    # ------------------------------------------------------------------------
    # REST API v2: Neural Memory Graph
    # ------------------------------------------------------------------------

    @app.get("/api/v2/graph/stats", response_model=GraphStatsResponse, tags=["Graph"])
    def get_graph_stats_endpoint() -> GraphStatsResponse:
        """Return neural memory graph statistics, hub counts, and distributions."""
        stats = memory_vault.get_graph_stats() or {}
        nodes_cnt = 0
        try:
            nodes_cnt = len(memory_vault.get_all_core_memories())
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError):
            nodes_cnt = stats.get("entity_count", 0)

        links_cnt = 0
        try:
            links_cnt = len(memory_vault.get_memory_links())
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError):
            links_cnt = stats.get("relationship_count", 0)

        return GraphStatsResponse(
            node_count=nodes_cnt,
            link_count=links_cnt,
            entity_types=dict(stats.get("entity_type_distribution", stats.get("entity_types", {}))),
            relationship_types=dict(stats.get("relationship_type_distribution", stats.get("relationship_types", {}))),
        )

    @app.get("/api/v2/graph/nodes", tags=["Graph"])
    def get_graph_nodes_endpoint(limit: int = 50, offset: int = 0, query: Optional[str] = None) -> Dict[str, Any]:
        """Fetch core memory nodes with optional filtering and stripped binary embeddings."""
        safe_limit = max(1, min(limit, 200))
        try:
            nodes = memory_vault.get_all_core_memories()
            if query:
                q_lower = query.lower()
                nodes = [n for n in nodes if q_lower in str(n.get("content", "")).lower()]
            total = len(nodes)
            sliced = nodes[offset: offset + safe_limit]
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
            return {"total": 0, "count": 0, "nodes": [], "error": str(e)}

    @app.get("/api/v2/graph/links", tags=["Graph"])
    def get_graph_links_endpoint(
        node_id: Optional[int] = None,
        direction: str = "both",
        min_weight: float = 0.0,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """Fetch relationship links across neural graph nodes with normalized endpoints."""
        safe_limit = max(1, min(limit, 500))
        try:
            links = memory_vault.get_memory_links(node_id=node_id, direction=direction, min_weight=min_weight)
            sanitized_links = []
            for link in links[:safe_limit]:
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
            return {"count": 0, "links": [], "error": str(e)}

    @app.get("/api/v2/graph/triples", tags=["Graph"])
    def get_graph_triples_endpoint(node_id: Optional[int] = None, limit: int = 50) -> Dict[str, Any]:
        """Fetch structured RDF semantic triples (<Subject, Predicate, Object>)."""
        safe_limit = max(1, min(limit, 200))
        try:
            triples = memory_vault.get_semantic_triples(node_id=node_id, limit=safe_limit)
            return {"count": len(triples), "triples": triples}
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            return {"count": 0, "triples": [], "error": str(e)}

    @app.get("/api/v2/graph/traverse/{node_id}", response_model=GraphTraverseResponse, tags=["Graph"])
    def traverse_graph_endpoint(
        node_id: int,
        max_hops: int = 2,
        min_weight: float = 0.1,
    ) -> GraphTraverseResponse:
        """Multi-hop subgraph traversal from a starting node."""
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
                detail=f"Graph traversal failed: {e}",
            ) from e

    @app.get("/api/v2/graph/export/nodes.csv", tags=["Graph"])
    def export_graph_nodes_csv() -> Response:
        """Export all core memory nodes as a CSV file."""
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
                    writer.writerow([r[0], r[1] or "fact", r[2] if r[2] is not None else 5, r[3] or ""])
        except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
            logger.warning(f"Error querying nodes for CSV export: {e}")

        return Response(
            content=out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="knowledge_graph_nodes.csv"'},
        )

    @app.get("/api/v2/graph/export/edges.csv", tags=["Graph"])
    def export_graph_edges_csv() -> Response:
        """Export all memory relation links as a CSV file."""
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
                    writer.writerow([r[0], r[1], r[2], r[3] or "RELATES_TO", r[4] if r[4] is not None else 1.0])
        except (sqlite3.Error, OSError, ValueError, RuntimeError) as e:
            logger.warning(f"Error querying edges for CSV export: {e}")

        return Response(
            content=out.getvalue(),
            media_type="text/csv",
            headers={"Content-Disposition": 'attachment; filename="knowledge_graph_edges.csv"'},
        )

    # ------------------------------------------------------------------------
    # REST API v2: System & Execution Logs
    # ------------------------------------------------------------------------

    @app.get("/api/v2/logs/recent", response_model=LogsResponse, tags=["Logs"])
    def get_recent_logs_endpoint(limit: int = 50, category: Optional[str] = None) -> LogsResponse:
        """Fetch recent session journal events or plugin execution logs."""
        safe_limit = max(1, min(limit, 200))
        events = []
        try:
            events = auto_logger.get_session_events(limit=safe_limit, category=category)
        except (OSError, ValueError, TypeError) as e:
            logger.debug(f"Session journal fetch failed; falling back to plugin registry: {e}")

        if not events:
            # Fallback to plugin registry execution audit trail
            raw_execs = plugin_registry.get_recent_executions(limit=safe_limit)
            events = [
                {
                    "timestamp": e.get("ts", ""),
                    "category": "plugin_execution",
                    "message": f"Executed {e.get('command')} (success={e.get('success')}) in {e.get('duration_ms')}ms",
                    "details": e,
                }
                for e in raw_execs
            ]

        return LogsResponse(count=len(events), logs=events)

    @app.get("/api/v2/logs/stream", tags=["Logs"])
    async def stream_logs_endpoint() -> StreamingResponse:
        """Stream live system log events via Server-Sent Events."""
        async def log_generator() -> AsyncGenerator[str, None]:
            last_count = 0
            for _ in range(30):
                events = []
                try:
                    events = auto_logger.get_session_events(limit=10)
                except (OSError, ValueError, TypeError) as e:
                    logger.debug(f"Log stream poll failed; emitting heartbeat: {e}")
                if len(events) != last_count:
                    last_count = len(events)
                    yield f"data: {json.dumps({'type': 'log_batch', 'events': events[:5]})}\n\n"
                else:
                    yield f"data: {json.dumps({'type': 'heartbeat', 'time': time.time()})}\n\n"
                import asyncio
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

    @app.post("/htmx/chat", response_class=HTMLResponse, tags=["HTMX"])
    async def htmx_chat(request: Request) -> str:
        """HTMX endpoint: receives form or json data, returns rendered message bubble."""
        body = await request.body()
        content_type = request.headers.get("content-type", "")
        user_text = ""
        if "application/json" in content_type:
            try:
                data = json.loads(body.decode("utf-8", errors="ignore"))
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

        # Invoke chat endpoint logic
        req = ChatRequest(text=user_text)
        resp = chat_endpoint(req)

        user_escaped = html.escape(str(user_text), quote=True)
        thinking_escaped = html.escape(str(resp.thinking), quote=True) if resp.thinking else ""
        reply_escaped = html.escape(str(resp.reply), quote=True) if resp.reply else ""
        model_escaped = html.escape(str(resp.model or 'KokertechAI'), quote=True)
        sys_escaped = html.escape(str(resp.sys), quote=True) if resp.sys else ""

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

        return f"""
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

    @app.get("/htmx/status-badge", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_status_badge() -> str:
        """HTMX partial for status polling."""
        health = get_health()
        status_color = "emerald" if health.status == "healthy" else ("amber" if health.status == "degraded" else "rose")
        return f"""
        <div class="flex items-center gap-2 px-3 py-1.5 rounded-full bg-zinc-900 border border-{status_color}-500/30 text-xs font-mono">
            <span class="h-2 w-2 rounded-full bg-{status_color}-400 animate-pulse"></span>
            <span class="text-{status_color}-300 capitalize">{health.status}</span>
            <span class="text-zinc-600">|</span>
            <span class="text-zinc-400">{health.provider}</span>
            <span class="text-zinc-600">|</span>
            <span class="text-zinc-400">{health.vram_usage_mb} MB VRAM</span>
        </div>
        """

    @app.get("/htmx/plugins", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_plugins() -> str:
        """HTMX partial: renders interactive plugin management table."""
        plugins_resp = list_plugins_endpoint()
        rows = []
        for p in plugins_resp.plugins:
            status_cls = "bg-emerald-950 text-emerald-300 border-emerald-800" if p.enabled else "bg-zinc-800 text-zinc-400 border-zinc-700"
            btn_cls = "bg-rose-900/80 hover:bg-rose-800 text-rose-200" if p.enabled else "bg-emerald-900/80 hover:bg-emerald-800 text-emerald-200"
            btn_txt = "Disable" if p.enabled else "Enable"
            rows.append(f"""
            <tr class="border-b border-zinc-800/50 hover:bg-zinc-900/40 text-xs font-mono">
                <td class="p-3 font-semibold text-zinc-200">{p.name} <span class="text-zinc-500 font-normal">({p.command})</span></td>
                <td class="p-3 text-zinc-400 max-w-xs truncate">{p.description}</td>
                <td class="p-3"><span class="px-2 py-0.5 rounded border text-[11px] {status_cls}">{'Active' if p.enabled else 'Disabled'}</span></td>
                <td class="p-3 text-zinc-400">{p.success_count} / {p.error_count}</td>
                <td class="p-3">
                    <button hx-post="/htmx/plugins/{p.command}/toggle"
                            hx-target="closest tr"
                            hx-swap="outerHTML"
                            class="px-2.5 py-1 rounded text-[11px] font-sans font-semibold transition-all {btn_cls}">
                        {btn_txt}
                    </button>
                </td>
            </tr>
            """)
        tbody = "\n".join(rows) if rows else "<tr><td colspan='5' class='p-4 text-center text-zinc-500'>No plugins loaded</td></tr>"
        return f"""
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

    @app.post("/htmx/plugins/{name}/toggle", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_plugin_toggle(name: str) -> str:
        """HTMX endpoint: toggles plugin and returns single updated <tr>."""
        cmd = name.strip()
        if cmd not in plugin_registry.plugins:
            return ""
        new_state = plugin_registry.toggle(cmd)
        meta = plugin_registry.metadata.get(cmd, {})
        status_cls = "bg-emerald-950 text-emerald-300 border-emerald-800" if new_state else "bg-zinc-800 text-zinc-400 border-zinc-700"
        btn_cls = "bg-rose-900/80 hover:bg-rose-800 text-rose-200" if new_state else "bg-emerald-900/80 hover:bg-emerald-800 text-emerald-200"
        btn_txt = "Disable" if new_state else "Enable"
        return f"""
        <tr class="border-b border-zinc-800/50 hover:bg-zinc-900/40 text-xs font-mono animate-fade-in">
            <td class="p-3 font-semibold text-zinc-200">{meta.get('name', cmd)} <span class="text-zinc-500 font-normal">({cmd})</span></td>
            <td class="p-3 text-zinc-400 max-w-xs truncate">{meta.get('description', '')}</td>
            <td class="p-3"><span class="px-2 py-0.5 rounded border text-[11px] {status_cls}">{'Active' if new_state else 'Disabled'}</span></td>
            <td class="p-3 text-zinc-400">-</td>
            <td class="p-3">
                <button hx-post="/htmx/plugins/{cmd}/toggle"
                        hx-target="closest tr"
                        hx-swap="outerHTML"
                        class="px-2.5 py-1 rounded text-[11px] font-sans font-semibold transition-all {btn_cls}">
                    {btn_txt}
                </button>
            </td>
        </tr>
        """

    @app.get("/htmx/graph", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_graph_summary() -> str:
        """HTMX partial: renders neural memory graph summary cards."""
        stats = get_graph_stats_endpoint()
        triples = []
        try:
            triples = memory_vault.get_semantic_triples(limit=5)
        except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
            logger.debug(f"Failed to fetch triples for HTMX graph card: {e}")

        triple_items = "".join([
            f"<li class='text-xs font-mono text-zinc-300 py-1 border-b border-zinc-800/40'>"
            f"<span class='text-blue-400 font-semibold'>[{t.get('predicate', 'RELATES_TO')}]</span> "
            f"{str(t.get('subject', ''))[:40]}... &rarr; {str(t.get('object', ''))[:40]}...</li>"
            for t in triples
        ]) if triples else "<li class='text-xs text-zinc-500'>No semantic triples found.</li>"

        return f"""
        <div class="space-y-4 p-4 flex flex-col h-full" x-data="window.graphVisualizer ? window.graphVisualizer() : {{}}" x-init="if (typeof initGraph === 'function') initGraph()">
            <div class="grid grid-cols-2 md:grid-cols-4 gap-3">
                <div class="bg-zinc-900/80 p-3 rounded-xl border border-zinc-800 text-center shadow-sm">
                    <span class="block text-2xl font-bold text-blue-400 font-mono">{stats.node_count}</span>
                    <span class="text-[11px] uppercase tracking-wider text-zinc-500">Core Nodes</span>
                </div>
                <div class="bg-zinc-900/80 p-3 rounded-xl border border-zinc-800 text-center shadow-sm">
                    <span class="block text-2xl font-bold text-purple-400 font-mono">{stats.link_count}</span>
                    <span class="text-[11px] uppercase tracking-wider text-zinc-500">Memory Links</span>
                </div>
                <div class="bg-zinc-900/80 p-3 rounded-xl border border-zinc-800 text-center shadow-sm">
                    <span class="block text-2xl font-bold text-emerald-400 font-mono">{len(stats.entity_types)}</span>
                    <span class="text-[11px] uppercase tracking-wider text-zinc-500">Entity Types</span>
                </div>
                <div class="bg-zinc-900/80 p-3 rounded-xl border border-zinc-800 text-center shadow-sm">
                    <span class="block text-2xl font-bold text-amber-400 font-mono">{len(stats.relationship_types)}</span>
                    <span class="text-[11px] uppercase tracking-wider text-zinc-500">Relation Types</span>
                </div>
            </div>

            <!-- Interactive Force-Directed Canvas + Detail Inspector -->
            <div class="bg-zinc-950/90 rounded-2xl border border-zinc-800/80 overflow-hidden relative flex flex-col lg:flex-row shadow-2xl min-h-[460px]">
                <!-- Canvas Viewport -->
                <div class="flex-1 relative overflow-hidden bg-black/40 min-h-[350px]">
                    <canvas id="graph-canvas" class="w-full h-full block cursor-grab active:cursor-grabbing"></canvas>
                    
                    <!-- Floating Type Filter Pills -->
                    <div class="absolute top-3 left-3 flex flex-wrap items-center gap-1.5 bg-zinc-900/95 backdrop-blur-md px-3 py-1.5 rounded-xl border border-zinc-800 text-[11px] font-mono shadow-lg">
                        <span class="text-zinc-500 font-semibold mr-1">Filter:</span>
                        <button type="button" @click="toggleType('concept')" :class="activeTypes && activeTypes.includes('concept') ? 'bg-emerald-500/20 text-emerald-400 border-emerald-500/40' : 'text-zinc-600 border-zinc-800/80'" class="px-2 py-0.5 rounded border transition-all">Concept</button>
                        <button type="button" @click="toggleType('system')" :class="activeTypes && activeTypes.includes('system') ? 'bg-indigo-500/20 text-indigo-400 border-indigo-500/40' : 'text-zinc-600 border-zinc-800/80'" class="px-2 py-0.5 rounded border transition-all">System</button>
                        <button type="button" @click="toggleType('entity')" :class="activeTypes && activeTypes.includes('entity') ? 'bg-pink-500/20 text-pink-400 border-pink-500/40' : 'text-zinc-600 border-zinc-800/80'" class="px-2 py-0.5 rounded border transition-all">Entity</button>
                        <button type="button" @click="toggleType('episodic')" :class="activeTypes && activeTypes.includes('episodic') ? 'bg-amber-500/20 text-amber-400 border-amber-500/40' : 'text-zinc-600 border-zinc-800/80'" class="px-2 py-0.5 rounded border transition-all">Episodic</button>
                    </div>

                    <!-- Floating View Controls -->
                    <div class="absolute bottom-3 left-3 flex items-center gap-1 bg-zinc-900/95 backdrop-blur-md px-2 py-1 rounded-xl border border-zinc-800 text-xs font-mono shadow-lg">
                        <button type="button" @click="zoomIn()" class="w-6 h-6 rounded hover:bg-zinc-800 text-zinc-300 font-bold" title="Zoom In">+</button>
                        <button type="button" @click="zoomOut()" class="w-6 h-6 rounded hover:bg-zinc-800 text-zinc-300 font-bold" title="Zoom Out">-</button>
                        <button type="button" @click="resetView()" class="px-2 h-6 rounded hover:bg-zinc-800 text-[11px] text-zinc-400" title="Reset View">Reset</button>
                    </div>

                    <!-- Loading / Error Overlay -->
                    <div x-show="loading" class="absolute inset-0 bg-zinc-950/80 flex items-center justify-center text-xs font-mono text-zinc-400">
                        <div class="flex items-center gap-2">
                            <span class="animate-spin text-purple-400">🌀</span>
                            <span>Simulating Neural Memory Topology...</span>
                        </div>
                    </div>
                    <div x-show="error" class="absolute inset-0 bg-zinc-950/90 flex items-center justify-center text-xs font-mono text-red-400 p-4 text-center" x-text="error"></div>
                </div>

                <!-- Node Inspector Sidebar -->
                <div class="w-full lg:w-80 bg-zinc-900/90 border-t lg:border-t-0 lg:border-l border-zinc-800 p-4 flex flex-col justify-between">
                    <div>
                        <div class="flex items-center justify-between pb-3 border-b border-zinc-800/80 mb-3">
                            <span class="text-xs font-bold uppercase tracking-wider text-zinc-400 font-mono">Node Inspector</span>
                            <span x-show="selectedNode" class="text-xs font-mono text-purple-400 font-semibold" x-text="'#' + (selectedNode ? selectedNode.id : '')"></span>
                        </div>
                        <template x-if="selectedNode">
                            <div class="space-y-3">
                                <div>
                                    <span class="text-[10px] uppercase font-bold font-mono px-2 py-0.5 rounded"
                                          :class="typeBadgeClass ? typeBadgeClass(selectedNode.node_type) : ''"
                                          x-text="selectedNode.node_type"></span>
                                </div>
                                <div>
                                    <h4 class="text-[10px] uppercase font-mono text-zinc-500 font-semibold mb-1">Content</h4>
                                    <p class="text-xs text-zinc-200 bg-zinc-950/80 p-2.5 rounded-lg border border-zinc-800/80 font-mono leading-relaxed max-h-32 overflow-y-auto" x-text="selectedNode.content"></p>
                                </div>
                                <div class="grid grid-cols-2 gap-2 text-xs font-mono">
                                    <div class="bg-zinc-950/60 p-2 rounded border border-zinc-800/60">
                                        <span class="text-zinc-500 text-[10px] block">Importance</span>
                                        <span class="text-emerald-400 font-bold" x-text="selectedNode.importance + '/10'"></span>
                                    </div>
                                    <div class="bg-zinc-950/60 p-2 rounded border border-zinc-800/60">
                                        <span class="text-zinc-500 text-[10px] block">Connected Links</span>
                                        <span class="text-purple-400 font-bold" x-text="selectedNodeNeighbors ? selectedNodeNeighbors.length : 0"></span>
                                    </div>
                                </div>
                                <div x-show="selectedNodeNeighbors && selectedNodeNeighbors.length > 0">
                                    <h4 class="text-[10px] uppercase font-mono text-zinc-500 font-semibold mb-1">Relationships</h4>
                                    <div class="space-y-1 max-h-28 overflow-y-auto">
                                        <template x-for="link in selectedNodeNeighbors" :key="link.id">
                                            <div class="text-[10px] font-mono p-1 rounded bg-zinc-950/50 border border-zinc-800/40 text-zinc-300 flex items-center justify-between">
                                                <span class="text-purple-400 font-semibold" x-text="link.relation_type"></span>
                                                <span class="text-zinc-500" x-text="'#' + (link.sourceId === selectedNode.id ? link.targetId : link.sourceId)"></span>
                                            </div>
                                        </template>
                                    </div>
                                </div>
                            </div>
                        </template>
                        <template x-if="!selectedNode">
                            <div class="py-12 text-center text-zinc-500 font-mono text-xs">
                                <span class="text-2xl block mb-2">🔍</span>
                                <p>Click any node in the canvas to inspect content and relations.</p>
                            </div>
                        </template>
                    </div>

                    <!-- Actions / CSV Download Links -->
                    <div class="pt-3 border-t border-zinc-800/80 flex items-center justify-between text-[11px] font-mono mt-4">
                        <a href="/api/v2/graph/export/nodes.csv" download class="text-blue-400 hover:text-blue-300 transition-colors flex items-center gap-1">
                            <span>📥</span> <span>Nodes CSV</span>
                        </a>
                        <a href="/api/v2/graph/export/edges.csv" download class="text-purple-400 hover:text-purple-300 transition-colors flex items-center gap-1">
                            <span>📥</span> <span>Edges CSV</span>
                        </a>
                    </div>
                </div>
            </div>

            <!-- Recent Triples List -->
            <div class="bg-zinc-900/60 p-4 rounded-xl border border-zinc-800/80">
                <h3 class="text-xs font-bold uppercase tracking-wider text-zinc-400 font-mono mb-2">Recent RDF Semantic Triples</h3>
                <ul class="space-y-1">{triple_items}</ul>
            </div>
        </div>
        """

    @app.get("/htmx/logs", response_class=HTMLResponse, tags=["HTMX"])
    def htmx_logs_summary() -> str:
        """HTMX partial: renders recent log entries."""
        logs_resp = get_recent_logs_endpoint(limit=15)
        items = []
        for l in logs_resp.logs:
            ts = l.get("timestamp", "")
            cat = l.get("category", "system")
            msg = l.get("message", "")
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
                <h3 class="text-xs font-bold uppercase tracking-wider text-zinc-400 font-mono">Live Session Logs ({logs_resp.count})</h3>
                <span class="text-[11px] text-zinc-500 font-mono">auto-refreshed</span>
            </div>
            <div class="space-y-1.5 max-h-[500px] overflow-y-auto">
                {body}
            </div>
        </div>
        """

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
    """Return the complete standalone HTML5/HTMX/Alpine dark-mode dashboard."""
    active_persona = html.escape(str(CONFIG.get("active_persona", "Coder")))
    active_provider = html.escape(str(CONFIG.get("active_provider", "local_llm")))
    raw_model_name = str(CONFIG.get("model_name", "Gemma-4-E2B"))
    model_name = html.escape(raw_model_name)
    model_name_js = json.dumps(raw_model_name)

    return f"""<!DOCTYPE html>
<html lang="en" class="dark">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>KokertechAI — Neural Web Link (V2)</title>
    <!-- Offline Local Assets with CDN Fallbacks -->
    <script src="/static/vendor/tailwind.min.js"></script>
    <script>window.tailwind || document.write('<script src="https://cdn.tailwindcss.com"><\\/script>')</script>
    <script src="/static/vendor/htmx.min.js"></script>
    <script>window.htmx || document.write('<script src="https://unpkg.com/htmx.org@1.9.10"><\\/script>')</script>
    <script defer src="/static/vendor/alpine.min.js" onerror="var s=document.createElement('script');s.defer=true;s.src='https://unpkg.com/alpinejs@3.x.x/dist/cdn.min.js';document.head.appendChild(s)"></script>
    <script src="/static/vendor/graph_visualizer.js"></script>
    <script>
        tailwind.config = {{
            darkMode: 'class',
            theme: {{
                extend: {{
                    colors: {{
                        brand: '#3b82f6',
                        darkBg: '#090a0f',
                        cardBg: '#12141c',
                    }}
                }}
            }}
        }};

        function escapeHtml(text) {{
            const div = document.createElement('div');
            div.textContent = text;
            return div.innerHTML;
        }}

        function dashboardApp() {{
            return {{
                tab: 'chat',
                promptText: '',
                streaming: false,
                chatHistory: [],
                async sendChat() {{
                    const text = this.promptText.trim();
                    if (!text || this.streaming) return;
                    this.promptText = '';
                    const chatBox = document.getElementById('chat-messages');

                    // 1. User message bubble
                    const userDiv = document.createElement('div');
                    userDiv.className = 'flex justify-end mb-4 animate-fade-in';
                    userDiv.innerHTML = `<div class="max-w-[80%] bg-blue-600/90 text-white px-4 py-3 rounded-2xl rounded-tr-sm shadow-md border border-blue-400/30"><p class="whitespace-pre-wrap leading-relaxed">${{escapeHtml(text)}}</p></div>`;
                    chatBox.appendChild(userDiv);
                    chatBox.scrollTop = chatBox.scrollHeight;

                    // 2. Assistant streaming container
                    this.streaming = true;
                    const botDiv = document.createElement('div');
                    botDiv.className = 'flex justify-start mb-6 animate-fade-in assistant-turn';
                    botDiv.innerHTML = `
                        <div class="max-w-[85%] bg-zinc-800/90 text-zinc-100 px-5 py-4 rounded-2xl rounded-tl-sm shadow-lg border border-zinc-700/50">
                            <div class="flex items-center justify-between mb-2 text-xs text-zinc-400 font-mono">
                                <div class="flex items-center gap-2">
                                    <span class="h-2 w-2 rounded-full bg-emerald-400 animate-pulse"></span>
                                    <span class="badge-label">{model_name} (Streaming)</span>
                                </div>
                                <button type="button" class="copy-btn hidden px-2 py-0.5 rounded text-[11px] bg-zinc-700/60 hover:bg-zinc-600 text-zinc-300 transition-colors" title="Copy response">Copy</button>
                            </div>
                            <details class="think-card hidden mb-3 bg-zinc-900/90 border border-amber-500/30 rounded-xl p-3 text-xs font-mono text-amber-200/90" open>
                                <summary class="cursor-pointer font-bold text-amber-400 flex items-center gap-2 select-none">
                                    <span>💭</span> <span>Reasoning Trace</span>
                                    <span class="think-badge px-1.5 py-0.5 rounded bg-amber-500/20 text-[10px]">thinking...</span>
                                </summary>
                                <div class="think-body mt-2 whitespace-pre-wrap text-zinc-400 font-sans leading-relaxed"></div>
                            </details>
                            <div class="stream-body whitespace-pre-wrap leading-relaxed text-[15px]"></div>
                        </div>`;
                    chatBox.appendChild(botDiv);
                    const bodyEl = botDiv.querySelector('.stream-body');
                    const pulseEl = botDiv.querySelector('.animate-pulse');
                    const badgeEl = botDiv.querySelector('.badge-label');
                    const copyBtn = botDiv.querySelector('.copy-btn');
                    const thinkCard = botDiv.querySelector('.think-card');
                    const thinkBody = botDiv.querySelector('.think-body');
                    const thinkBadge = botDiv.querySelector('.think-badge');
                    chatBox.scrollTop = chatBox.scrollHeight;

                    let inThink = false;
                    let finalReply = '';

                    try {{
                        const prevHistory = this.chatHistory.slice();
                        this.chatHistory.push({{ role: 'user', content: text }});

                        const resp = await fetch('/api/v2/chat/stream', {{
                            method: 'POST',
                            headers: {{ 'Content-Type': 'application/json' }},
                            body: JSON.stringify({{ text: text, history: prevHistory }})
                        }});
                        if (!resp.ok) throw new Error('HTTP ' + resp.status);
                        const reader = resp.body.getReader();
                        const decoder = new TextDecoder();
                        let buf = '';

                        while (true) {{
                            const {{ done, value }} = await reader.read();
                            if (done) break;
                            buf += decoder.decode(value, {{ stream: true }});
                            const lines = buf.split('\\n');
                            buf = lines.pop();

                            for (const line of lines) {{
                                const clean = line.trim();
                                if (!clean || clean.startsWith(':')) continue;
                                if (clean === 'data: [DONE]') break;
                                if (clean.startsWith('data: ')) {{
                                    try {{
                                        const parsed = JSON.parse(clean.slice(6));
                                        if (parsed.token) {{
                                            const tok = parsed.token;
                                            if (tok.includes('<think>') || tok.includes('<thinking>')) {{
                                                inThink = true;
                                                thinkCard.classList.remove('hidden');
                                                const rem = tok.replace(/<think(ing)?>/g, '');
                                                if (rem) thinkBody.textContent += rem;
                                            }} else if (tok.includes('</think>') || tok.includes('</thinking>')) {{
                                                inThink = false;
                                                thinkCard.removeAttribute('open');
                                                if (thinkBadge) thinkBadge.textContent = 'completed';
                                                const rem = tok.replace(/<\\/think(ing)?>/g, '');
                                                if (rem) {{
                                                    bodyEl.textContent += rem;
                                                    finalReply += rem;
                                                }}
                                            }} else if (inThink) {{
                                                thinkBody.textContent += tok;
                                            }} else {{
                                                bodyEl.textContent += tok;
                                                finalReply += tok;
                                            }}
                                            chatBox.scrollTop = chatBox.scrollHeight;
                                        }} else if (parsed.error) {{
                                            bodyEl.textContent += ' [Error: ' + parsed.error + ']';
                                        }}
                                    }} catch (e) {{}}
                                }}
                            }}
                        }}
                        if (finalReply || bodyEl.textContent) {{
                            this.chatHistory.push({{ role: 'assistant', content: finalReply || bodyEl.textContent }});
                        }}
                    }} catch (err) {{
                        bodyEl.textContent += ' [Stream connection error: ' + err.message + ']';
                    }} finally {{
                        this.streaming = false;
                        if (pulseEl) pulseEl.classList.remove('animate-pulse');
                        if (badgeEl) badgeEl.textContent = {model_name_js};
                        if (copyBtn) {{
                            copyBtn.classList.remove('hidden');
                            copyBtn.onclick = () => {{
                                navigator.clipboard.writeText(finalReply || bodyEl.textContent);
                                copyBtn.textContent = 'Copied!';
                                setTimeout(() => {{ copyBtn.textContent = 'Copy'; }}, 2000);
                            }};
                        }}
                        chatBox.scrollTop = chatBox.scrollHeight;
                    }}
                }}
            }};
        }}
    </script>
    <style>
        @keyframes fadeIn {{ from {{ opacity: 0; transform: translateY(6px); }} to {{ opacity: 1; transform: translateY(0); }} }}
        .animate-fade-in {{ animation: fadeIn 0.25s ease-out forwards; }}
    </style>
</head>
<body x-data="dashboardApp()" class="bg-darkBg text-zinc-100 min-h-screen flex flex-col font-sans selection:bg-blue-500/30 selection:text-blue-200">
    <!-- Top Navigation Bar -->
    <header class="h-16 border-b border-zinc-800/80 bg-zinc-950/70 backdrop-blur-md px-6 flex items-center justify-between sticky top-0 z-50">
        <div class="flex items-center gap-3">
            <div class="h-9 w-9 rounded-xl bg-gradient-to-tr from-blue-600 to-indigo-500 flex items-center justify-center font-black text-white shadow-lg shadow-blue-500/20">
                [OO]
            </div>
            <div>
                <h1 class="text-sm font-bold tracking-wide flex items-center gap-2">
                    KOKERTECH<span class="text-blue-500">AI</span>
                    <span class="text-[10px] font-mono uppercase bg-blue-500/10 text-blue-400 px-2 py-0.5 rounded border border-blue-500/20">Arch V2</span>
                </h1>
                <p class="text-[11px] text-zinc-400 font-mono">Headless & Remote Dashboard Link</p>
            </div>
        </div>

        <!-- Live Status Bar (Polled via HTMX) -->
        <div hx-get="/htmx/status-badge" hx-trigger="load, every 5s" hx-swap="outerHTML">
            <div class="flex items-center gap-2 px-3 py-1.5 rounded-full bg-zinc-900 border border-zinc-800 text-xs font-mono text-zinc-400">
                <span class="h-2 w-2 rounded-full bg-zinc-600"></span>
                <span>Connecting...</span>
            </div>
        </div>
    </header>

    <!-- Main Workspace Grid -->
    <div class="flex-1 flex max-w-7xl w-full mx-auto p-4 md:p-6 gap-6 overflow-hidden">
        <!-- Sidebar: System Stats & Quick Actions -->
        <aside class="w-72 hidden lg:flex flex-col gap-4">
            <div class="bg-cardBg border border-zinc-800/80 rounded-2xl p-4 shadow-sm">
                <h2 class="text-xs font-bold uppercase tracking-wider text-zinc-400 mb-3">Active Configuration</h2>
                <div class="space-y-3 text-xs font-mono">
                    <div class="flex justify-between border-b border-zinc-800/50 pb-2">
                        <span class="text-zinc-500">Persona</span>
                        <span class="font-semibold text-blue-400">{active_persona}</span>
                    </div>
                    <div class="flex justify-between border-b border-zinc-800/50 pb-2">
                        <span class="text-zinc-500">Provider</span>
                        <span class="font-semibold text-zinc-300">{active_provider}</span>
                    </div>
                    <div class="flex justify-between border-b border-zinc-800/50 pb-2">
                        <span class="text-zinc-500">Model</span>
                        <span class="font-semibold text-zinc-300 truncate max-w-[140px]">{model_name}</span>
                    </div>
                    <div class="flex justify-between">
                        <span class="text-zinc-500">Web Port</span>
                        <span class="font-semibold text-zinc-400">5050 (FastAPI)</span>
                    </div>
                </div>
            </div>

            <div class="bg-cardBg border border-zinc-800/80 rounded-2xl p-4 shadow-sm flex-1">
                <h2 class="text-xs font-bold uppercase tracking-wider text-zinc-400 mb-3">Service Registry</h2>
                <div hx-get="/api/v2/services" hx-trigger="load" hx-swap="innerHTML" class="text-xs font-mono space-y-1.5 text-zinc-400">
                    <span class="text-zinc-600">Querying DI container...</span>
                </div>
            </div>
        </aside>

        <!-- Central Multi-View Workspace -->
        <main class="flex-1 bg-cardBg border border-zinc-800/80 rounded-2xl flex flex-col overflow-hidden shadow-xl">
            <!-- Workspace Navigation Tabs -->
            <div class="flex items-center gap-2 border-b border-zinc-800/80 px-4 py-2.5 bg-zinc-950/40 text-xs font-mono">
                <button @click="tab = 'chat'"
                        :class="tab === 'chat' ? 'bg-blue-600/20 text-blue-400 border-blue-500/30' : 'text-zinc-400 hover:text-zinc-200 border-transparent'"
                        class="px-3 py-1.5 rounded-lg border font-semibold transition-all flex items-center gap-1.5">
                    <span>💬</span> <span>Chat Link</span>
                </button>
                <button @click="tab = 'graph'"
                        hx-get="/htmx/graph"
                        hx-trigger="click"
                        hx-target="#graph-panel"
                        :class="tab === 'graph' ? 'bg-purple-600/20 text-purple-400 border-purple-500/30' : 'text-zinc-400 hover:text-zinc-200 border-transparent'"
                        class="px-3 py-1.5 rounded-lg border font-semibold transition-all flex items-center gap-1.5">
                    <span>🧠</span> <span>Neural Graph</span>
                </button>
                <button @click="tab = 'plugins'"
                        hx-get="/htmx/plugins"
                        hx-trigger="click"
                        hx-target="#plugins-panel"
                        :class="tab === 'plugins' ? 'bg-emerald-600/20 text-emerald-400 border-emerald-500/30' : 'text-zinc-400 hover:text-zinc-200 border-transparent'"
                        class="px-3 py-1.5 rounded-lg border font-semibold transition-all flex items-center gap-1.5">
                    <span>🧩</span> <span>Plugins</span>
                </button>
                <button @click="tab = 'logs'"
                        hx-get="/htmx/logs"
                        hx-trigger="click"
                        hx-target="#logs-panel"
                        :class="tab === 'logs' ? 'bg-amber-600/20 text-amber-400 border-amber-500/30' : 'text-zinc-400 hover:text-zinc-200 border-transparent'"
                        class="px-3 py-1.5 rounded-lg border font-semibold transition-all flex items-center gap-1.5">
                    <span>📜</span> <span>Logs</span>
                </button>
            </div>

            <!-- Tab 1: Chat View -->
            <div x-show="tab === 'chat'" class="flex-1 flex flex-col overflow-hidden">
                <!-- Chat Transcript -->
                <div id="chat-messages" class="flex-1 p-6 overflow-y-auto space-y-4">
                    <div class="flex justify-start">
                        <div class="max-w-[85%] bg-zinc-800/60 text-zinc-300 px-5 py-4 rounded-2xl rounded-tl-sm border border-zinc-700/40 text-sm">
                            <p class="font-semibold text-blue-400 mb-1">KokertechAI Architecture V2 Connected.</p>
                            <p class="text-zinc-400 leading-relaxed text-xs">Ready for headless queries, memory retrieval, and remote execution. Type below to begin.</p>
                        </div>
                    </div>
                </div>

                <!-- Chat Input Form (Powered by Real-Time SSE Streaming + HTMX Fallback) -->
                <div class="p-4 border-t border-zinc-800/80 bg-zinc-900/40">
                    <form @submit.prevent="sendChat()"
                          hx-post="/htmx/chat"
                          hx-trigger="submit[!window.Alpine]"
                          hx-target="#chat-messages"
                          hx-swap="beforeend"
                          class="flex gap-3">
                        <input type="text"
                               name="prompt"
                               x-model="promptText"
                               placeholder="Send command or query to KokertechAI..."
                               required
                               autocomplete="off"
                               :disabled="streaming"
                               class="flex-1 bg-zinc-950/80 border border-zinc-700/60 rounded-xl px-4 py-3 text-sm focus:outline-none focus:border-blue-500 focus:ring-1 focus:ring-blue-500 transition-all text-zinc-100 placeholder:text-zinc-500 disabled:opacity-50">
                        <button type="submit"
                                :disabled="streaming"
                                class="bg-blue-600 hover:bg-blue-500 active:scale-95 text-white px-5 py-3 rounded-xl text-sm font-semibold transition-all shadow-lg shadow-blue-600/20 flex items-center gap-2 disabled:opacity-50">
                            <span x-text="streaming ? 'Streaming...' : 'Send'">Send</span>
                            <svg class="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24"><path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M14 5l7 7m0 0l-7 7m7-7H3"/></svg>
                        </button>
                    </form>
                </div>
            </div>

            <!-- Tab 2: Neural Graph View -->
            <div x-show="tab === 'graph'" id="graph-panel" class="flex-1 overflow-y-auto p-4">
                <div class="p-8 text-center text-zinc-500 text-xs font-mono">Click to load Neural Memory Graph...</div>
            </div>

            <!-- Tab 3: Plugins View -->
            <div x-show="tab === 'plugins'" id="plugins-panel" class="flex-1 overflow-y-auto p-4">
                <div class="p-8 text-center text-zinc-500 text-xs font-mono">Click to load Plugin Registry...</div>
            </div>

            <!-- Tab 4: Logs View -->
            <div x-show="tab === 'logs'" id="logs-panel" class="flex-1 overflow-y-auto p-4">
                <div class="p-8 text-center text-zinc-500 text-xs font-mono">Click to load System Logs...</div>
            </div>
        </main>
    </div>
</body>
</html>
"""


# Global application instance
app = create_app()


if __name__ == "__main__":
    import argparse
    import uvicorn
    parser = argparse.ArgumentParser(description="KokertechAI Architecture V2 FastAPI Server")
    parser.add_argument("--port", type=int, default=5050, help="Port to listen on")
    parser.add_argument("--host", default="127.0.0.1", help="Host address to bind")
    args = parser.parse_args()
    uvicorn.run(app, host=args.host, port=args.port, reload=False)
