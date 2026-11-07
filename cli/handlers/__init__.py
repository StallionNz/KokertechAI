"""cli.handlers — Modular CLI slash command handlers and registry [REW-8]."""

from cli.handlers.base import BaseCommandHandler, HandlerRegistry, default_registry
from cli.handlers import audit_handlers, system_handlers

__all__ = [
    "BaseCommandHandler",
    "HandlerRegistry",
    "default_registry",
    "audit_handlers",
    "system_handlers",
]
