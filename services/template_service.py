"""services.template_service — Jinja2 template rendering engine for FastAPI V2 Web Link [REW-9]."""

from __future__ import annotations

import html
import logging
import os
import re
from typing import Any, Optional

try:
    import jinja2
except ImportError:
    jinja2 = None  # graceful fallback

logger = logging.getLogger(__name__)

TEMPLATES_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "templates")
)


class TemplateEngine:
    """Jinja2 template rendering service with deterministic offline caching and fallbacks."""

    def __init__(self, templates_dir: Optional[str] = None) -> None:
        self.templates_dir = templates_dir or TEMPLATES_DIR
        self._env: Optional[Any] = None
        self._init_env()

    def _init_env(self) -> None:
        if jinja2 is None:
            logger.debug("Jinja2 package not found; template engine will use fallback rendering.")
            return

        try:
            if os.path.isdir(self.templates_dir):
                self._env = jinja2.Environment(
                    loader=jinja2.FileSystemLoader(self.templates_dir),
                    autoescape=jinja2.select_autoescape(["html", "xml"]),
                    trim_blocks=True,
                    lstrip_blocks=True,
                )
            else:
                logger.debug("Templates directory %s does not exist; using fallback.", self.templates_dir)
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            logger.warning("Failed to initialize Jinja2 environment: %s", exc)
            self._env = None

    def render(
        self,
        template_name: str,
        context: Optional[dict[str, Any]] = None,
        fallback_str: Optional[str] = None,
    ) -> str:
        """Render a Jinja2 template by name, returning fallback_str on error."""
        ctx = context or {}
        if self._env is not None:
            try:
                template = self._env.get_template(template_name)
                return template.render(**ctx)
            except (jinja2.TemplateError, OSError, ValueError, KeyError, TypeError) as exc:
                logger.debug("Template render failed for %s: %s; using fallback.", template_name, exc)

        if fallback_str is not None:
            return fallback_str

        # Path traversal guard for template_name
        norm_dir = os.path.normcase(os.path.realpath(self.templates_dir))
        template_path = os.path.abspath(os.path.join(self.templates_dir, template_name))
        norm_target = os.path.normcase(os.path.realpath(template_path))
        if not norm_target.startswith(norm_dir + os.sep) and norm_target != norm_dir:
            logger.warning("Path traversal rejected for template_name: %s", template_name)
            return ""

        # Basic key substitution fallback if Jinja2 is unavailable
        if os.path.isfile(template_path):
            try:
                with open(template_path, "r", encoding="utf-8") as f:
                    content = f.read()

                def _token_replacer(match):
                    expr = match.group(1)
                    parts = expr.split(".")
                    val: Any = ctx
                    for part in parts:
                        if isinstance(val, dict) and part in val:
                            val = val[part]
                        elif hasattr(val, part):
                            val = getattr(val, part)
                        else:
                            return match.group(0)
                    return html.escape(str(val))

                return re.sub(r"\{\{\s*([\w.]+)\s*\}\}", _token_replacer, content)
            except OSError as err:
                logger.debug("Fallback file read failed for %s: %s", template_name, err)

        return ""


_GLOBAL_ENGINE: Optional[TemplateEngine] = None


def get_template_engine() -> TemplateEngine:
    """Retrieve the global TemplateEngine singleton."""
    global _GLOBAL_ENGINE
    if _GLOBAL_ENGINE is None:
        _GLOBAL_ENGINE = TemplateEngine()
    return _GLOBAL_ENGINE


def _reset_template_engine() -> None:
    """Reset the global TemplateEngine singleton (for tests and teardown)."""
    global _GLOBAL_ENGINE
    _GLOBAL_ENGINE = None


_reset_template_engine_for_tests = _reset_template_engine
