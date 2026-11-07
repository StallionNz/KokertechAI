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
