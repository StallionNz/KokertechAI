"""cli.handlers.base — Base classes and registry for KokertechAI CLI commands [REW-8]."""

from __future__ import annotations

import logging
import re
from typing import Callable, Optional

from cli.formatting import print_breadcrumb, print_error, print_system

logger = logging.getLogger(__name__)


class BaseCommandHandler:
    """Abstract interface for object-oriented CLI command handlers."""

    command: str = ""
    aliases: list[str] = []
    description: str = ""

    def handle(self, args: str, context: dict) -> bool:
        raise NotImplementedError


class HandlerRegistry:
    """Dynamic handler registry and dispatch router for CLI slash commands [REW-8]."""

    def __init__(self) -> None:
        self._handlers: dict[str, Callable[[str, dict], bool]] = {}
        self._aliases: dict[str, str] = {
            "c": "/code",
            "/c": "/code",
        }

    @property
    def handlers(self) -> dict[str, Callable[[str, dict], bool]]:
        return self._handlers

    @property
    def aliases(self) -> dict[str, str]:
        return self._aliases

    def register(self, cmd: str, aliases: Optional[list[str]] = None) -> Callable:
        """Decorator to register a command handler function."""
        cmd_norm = cmd.lower()

        def decorator(fn: Callable[[str, dict], bool]) -> Callable[[str, dict], bool]:
            self._handlers[cmd_norm] = fn
            if aliases:
                for alias in aliases:
                    alias_norm = alias.lower()
                    self._aliases[alias_norm] = cmd_norm
            return fn

        return decorator

    def register_handler(self, handler_instance: BaseCommandHandler) -> None:
        """Register a class-based command handler instance."""
        if not handler_instance.command:
            raise ValueError("CommandHandler must define a non-empty 'command' attribute.")
        self.register(handler_instance.command, aliases=handler_instance.aliases)(handler_instance.handle)

    def dispatch(
        self,
        user_input: str,
        context: dict,
        fallback_dispatcher: Optional[Callable[[str, dict], bool]] = None,
    ) -> bool:
        """Dispatch a slash command. Returns True to skip AI processing."""
        text = user_input.strip()
        if not text.startswith("/"):
            match = re.match(r"^<<RAG:(.+)>>$", text, re.IGNORECASE | re.DOTALL)
            if match:
                query = match.group(1).strip()
                print_system(f"Deep research mode: {query[:80]}{'...' if len(query) > 80 else ''}")
                context["pending_input"] = text
                return False
            return False

        parts = text.split(maxsplit=1)
        cmd = parts[0].lower()
        args = parts[1] if len(parts) > 1 else ""

        # Resolve aliases
        alias_lookup = cmd if cmd in self._aliases else cmd.lstrip("/")
        if alias_lookup in self._aliases:
            expanded = self._aliases[alias_lookup]
            print_breadcrumb(f"{cmd} → {expanded}")
            cmd = expanded.split(maxsplit=1)[0].lower()
            alias_args = expanded.split(maxsplit=1)[1] if " " in expanded else ""
            args = f"{alias_args} {args}".strip()

        handler = self._handlers.get(cmd)
        if handler:
            try:
                return handler(args, context)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError) as e:
                print_error(f"Command '{cmd}' failed: {e}")
                return True

        if fallback_dispatcher:
            return fallback_dispatcher(text, context)

        print_system(f"Unknown command: {cmd}. Type /help for available commands.")
        return True


default_registry = HandlerRegistry()
