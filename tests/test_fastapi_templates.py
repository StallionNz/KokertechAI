"""Unit tests for services.template_service and REW-9 FastAPI Jinja2 template rendering."""

import os

from services.template_service import TemplateEngine, get_template_engine


def test_template_engine_singleton():
    """Verify get_template_engine returns a configured singleton."""
    engine1 = get_template_engine()
    engine2 = get_template_engine()
    assert engine1 is engine2
    assert os.path.isdir(engine1.templates_dir)


def test_render_dashboard_template():
    """Verify dashboard.html renders context variables and offline vendor assets."""
    engine = get_template_engine()
    ctx = {
        "active_persona": "Auditor",
        "active_provider": "local_llm",
        "model_name": "Gemma-4-E2B",
        "model_name_js": '"Gemma-4-E2B"',
    }
    rendered = engine.render("dashboard.html", context=ctx)
    assert "KokertechAI — Neural Web Link (V2)" in rendered
    assert "/static/vendor/tailwind.min.js" in rendered
    assert "/static/vendor/htmx.min.js" in rendered
    assert "/static/vendor/alpine.min.js" in rendered
    assert "/static/vendor/graph_visualizer.js" in rendered
    assert "Auditor" in rendered
    assert "Gemma-4-E2B" in rendered


def test_render_chat_message_with_thinking():
    """Verify partials/chat_message.html renders thinking disclosure when present."""
    engine = get_template_engine()
    ctx = {
        "user_escaped": "Explain quantum computing",
        "model_escaped": "Gemma-4-E2B",
        "duration_ms": 142,
        "thinking_escaped": "Analyzing quantum states...",
        "reply_escaped": "Quantum computing utilizes qubits.",
        "sys_escaped": "RESEARCH",
    }
    rendered = engine.render("partials/chat_message.html", context=ctx)
    assert "Explain quantum computing" in rendered
    assert "142ms" in rendered
    assert "Cognitive Trace (142ms)" in rendered
    assert "Analyzing quantum states..." in rendered
    assert "Quantum computing utilizes qubits." in rendered
    assert "⚡ Action: RESEARCH" in rendered


def test_render_chat_message_without_thinking():
    """Verify partials/chat_message.html omits thinking disclosure when empty."""
    engine = get_template_engine()
    ctx = {
        "user_escaped": "Hi",
        "model_escaped": "KokertechAI",
        "duration_ms": 35,
        "thinking_escaped": "",
        "reply_escaped": "Hello! How can I help?",
        "sys_escaped": "",
    }
    rendered = engine.render("partials/chat_message.html", context=ctx)
    assert "Hi" in rendered
    assert "Hello! How can I help?" in rendered
    assert "Cognitive Trace" not in rendered
    assert "⚡ Action:" not in rendered


def test_render_status_badge():
    """Verify partials/status_badge.html renders health status and VRAM."""
    engine = get_template_engine()
    health_mock = type(
        "Health",
        (),
        {"status": "healthy", "provider": "local_llm", "vram_usage_mb": 2048},
    )()
    ctx = {
        "status_color": "emerald",
        "health": health_mock,
        "vram_mb": 2048,
    }
    rendered = engine.render("partials/status_badge.html", context=ctx)
    assert "healthy" in rendered
    assert "local_llm" in rendered
    assert "2048 MB VRAM" in rendered
    assert "border-emerald-500/30" in rendered


def test_template_engine_fallback_when_template_missing():
    """Verify fallback_str is returned when a requested template does not exist."""
    engine = get_template_engine()
    fallback = "<div>Fallback Content</div>"
    result = engine.render("non_existent_template.html", context={}, fallback_str=fallback)
    assert result == fallback


def test_template_engine_offline_string_substitution():
    """Verify key replacement fallback works when Jinja2 environment is None."""
    engine = TemplateEngine()
    engine._env = None  # simulate missing jinja2 package
    fallback = engine.render(
        "partials/status_badge.html",
        context={"status_color": "rose", "vram_mb": "512"},
        fallback_str=None,
    )
    assert "border-rose-500/30" in fallback
    assert "512 MB VRAM" in fallback


def test_dashboard_template_wcag_and_safe_model_attribute():
    """REGRESSION GUARD (Fixes 1 & 8): dashboard.html uses data-model-name, WCAG contrast, and roving tablist."""
    engine = get_template_engine()
    rendered = engine.render(
        "dashboard.html",
        context={
            "active_persona": "Coder",
            "active_provider": "local_llm",
            "model_name": 'Test"Model`${1+1}`',
        },
    )
    assert "data-model-name=" in rendered
    assert "text-zinc-500" not in rendered
    assert "text-zinc-600" not in rendered
    assert 'aria-hidden="true" class="w-4 h-4"' in rendered
    assert '@keydown="onTabKeydown($event)"' in rendered
    assert ":tabindex=\"tab === 'chat' ? 0 : -1\"" in rendered
    # Ensure #api-token-input retains a visible focus ring without focus:outline-none
    token_idx = rendered.index('id="api-token-input"')
    token_end = rendered.index(">", token_idx) + 1
    token_snippet = rendered[token_idx:token_end]
    assert "focus:ring-2" in token_snippet
    assert "focus:outline-none" not in token_snippet


def test_graph_viewer_template_wcag_auth_export_and_error_banner():
    """REGRESSION GUARD (Fixes 7 & 8): graph_viewer.html has error alert, min-h-[24px] pills, and downloadCsv buttons."""
    engine = get_template_engine()
    rendered = engine.render(
        "graph_viewer.html",
        context={
            "node_count": 3,
            "link_count": 2,
            "entity_type_count": 1,
            "relationship_type_count": 1,
            "triples": [],
            "triples_error": "sqlite locked",
        },
    )
    assert "text-zinc-500" not in rendered
    assert "text-zinc-600" not in rendered
    assert "min-h-[24px]" in rendered
    assert "downloadCsv('/api/v2/graph/export/nodes.csv', 'knowledge_graph_nodes.csv')" in rendered
    assert "downloadCsv('/api/v2/graph/export/edges.csv', 'knowledge_graph_edges.csv')" in rendered
    assert 'role="alert"' in rendered
    assert "sqlite locked" in rendered
    assert "No semantic triples found." not in rendered


def test_graph_visualizer_and_repo_map_accessibility_and_lifecycle():
    """REGRESSION GUARD (Fix 8): graph_visualizer.js lifecycle cleanup & repo_graph_map.html WCAG fixes."""
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    viz_src = open(os.path.join(root, "static", "vendor", "graph_visualizer.js"), encoding="utf-8").read()
    assert "window.__activeGraphViz" in viz_src
    assert "AbortController" in viz_src
    assert "destroy()" in viz_src
    assert "this.canvas.isConnected" in viz_src
    assert "downloadCsv(" in viz_src
    assert 'badgeText: "#09090B"' in viz_src

    map_src = open(os.path.join(root, "assets", "repo_graph_map.html"), encoding="utf-8").read()
    assert '<label for="search-input" class="sr-only">' in map_src
    assert 'id="graph-canvas" tabindex="0"' in map_src
    assert "BRIGHT_BADGE_COLORS" in map_src
    assert "#09090B" in map_src
    assert "item.setAttribute('tabindex', '0')" in map_src
    assert "item.setAttribute('role', 'button')" in map_src
    assert 'class="link-item" tabindex="0" role="button"' in map_src
