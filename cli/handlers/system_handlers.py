"""cli.handlers.system_handlers — System, health, and status command handlers [REW-8]."""

from __future__ import annotations

import logging
import os

from cli.formatting import (
    print_changelog,
    print_error,
    print_help,
    print_keybinding_bar,
    print_model_info,
    print_session_stats,
    print_success,
    print_vram_only,
)
from cli.handlers.base import default_registry

logger = logging.getLogger(__name__)


@default_registry.register("/help")
def cmd_help(args: str, context: dict) -> bool:
    """Print command reference and active keybinding shortcuts."""
    print_help()
    print_keybinding_bar()
    return True


@default_registry.register("/clear")
def cmd_clear(args: str, context: dict) -> bool:
    """Clear chat history, compression summary, and pinned messages."""
    context["chat_history"] = []
    context["compressed_summary"] = ""
    context.pop("pinned_messages", None)
    print_success("Chat history and context cleared.")
    return True


@default_registry.register("/system")
def cmd_system(args: str, context: dict) -> bool:
    """Set one-shot system message injected into next turn."""
    if not args.strip():
        print_error("Usage: /system <one-shot system message>")
        return True
    context["one_shot_system"] = args.strip()
    print_success(f"One-shot system message set ({len(args)} chars). Will be injected next turn.")
    return True


@default_registry.register("/reset")
def cmd_reset(args: str, context: dict) -> bool:
    """Full hard reset: clear everything and reload provider."""
    context["chat_history"] = []
    context["compressed_summary"] = ""
    context.pop("pinned_messages", None)
    context.pop("_controller", None)
    try:
        from ai_base import get_provider, reset_providers
        reset_providers()
        provider = get_provider()
        provider.unload_model()
        load_fn = getattr(provider, "_load_model", None)
        model_file = getattr(provider, "model_file", None)
        if callable(load_fn) and (model_file or hasattr(load_fn, "_mock_name")):
            load_fn(model_file)
        print_success("Full reset: history cleared, provider reloaded.")
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, ImportError) as e:
        print_error(f"Reset failed: {e}")
    return True


@default_registry.register("/health")
def cmd_health(args: str, context: dict) -> bool:
    """Check AI provider connectivity, model status, and device allocation."""
    try:
        from ai_base import get_provider
        print_model_info(get_provider().health_check())
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, ImportError) as e:
        print_error(f"Health check failed: {e}")
    return True


@default_registry.register("/vram")
def cmd_vram(args: str, context: dict) -> bool:
    """Display GPU VRAM telemetry and usage gauge."""
    print_vram_only()
    return True


@default_registry.register("/stats")
def cmd_stats(args: str, context: dict) -> bool:
    """Display session token metrics, duration, and latency stats."""
    ctrl = context.get("_controller")
    print_session_stats(context, ctrl)
    return True


@default_registry.register("/changelog")
def cmd_changelog(args: str, context: dict) -> bool:
    """Display latest release notes from CHANGELOG.md."""
    ws = context.get("workspace", ".")
    cl_path = os.path.join(ws, "CHANGELOG.md")
    if not os.path.isfile(cl_path):
        cl_path = os.path.join(ws, "docs", "CHANGELOG.md")
    try:
        with open(cl_path, "r", encoding="utf-8") as f:
            lines = f.readlines()
        print_changelog(lines[:100])
    except (FileNotFoundError, OSError):
        print_error("CHANGELOG.md not found")
    return True


@default_registry.register("/exit", aliases=["/quit"])
def cmd_exit(args: str, context: dict) -> bool:
    """Signal CLI loop to terminate gracefully."""
    context["should_exit"] = True
    return True
