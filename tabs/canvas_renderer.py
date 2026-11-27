"""
tabs/canvas_renderer.py — Interactive Conversational Canvas & Code Block Engine.

Provides:
- CanvasBlockRenderer: Parses assistant messages to render rich syntax containers
  with language pills, line numbers, Copy button (kokertech-copy-code://), 1-click
  sandbox execution (kokertech-run-code://), collapsible reasoning accordions (<think>),
  and tool call tiles (<<TOOL_CALL>>).
- PromptChipsBar: Proactive 1-click prompt suggestion chips positioned directly
  above the input box, fed by real-time Desire Engine heuristics.
"""

import json
import re
import uuid
from collections import OrderedDict
from enum import Enum
from typing import Dict, List, Optional
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget,
    QHBoxLayout,
    QPushButton,
    QLabel,
)

from html_sanitizer import escape_message_html

EXECUTABLE_LANGUAGES = frozenset({
    "python", "py", "bash", "sh", "shell", "powershell", "ps1"
})

_RENDERED_BLOCK_CACHE: "OrderedDict[tuple, str]" = OrderedDict()
_MAX_BLOCK_CACHE = 256

_FENCE_PATTERN = re.compile(r"```([a-zA-Z0-9_\-\+#]*)\n(.*?)```", re.DOTALL)
_UNCLOSED_FENCE_PATTERN = re.compile(r"```([a-zA-Z0-9_\-\+#]*)\n(.*)$", re.DOTALL)


def _cache_get(key: tuple) -> Optional[str]:
    if key in _RENDERED_BLOCK_CACHE:
        _RENDERED_BLOCK_CACHE.move_to_end(key)
        return _RENDERED_BLOCK_CACHE[key]
    return None


def _cache_set(key: tuple, html_str: str) -> str:
    _RENDERED_BLOCK_CACHE[key] = html_str
    _RENDERED_BLOCK_CACHE.move_to_end(key)
    while len(_RENDERED_BLOCK_CACHE) > _MAX_BLOCK_CACHE:
        _RENDERED_BLOCK_CACHE.popitem(last=False)
    return html_str


def clear_rendered_block_cache() -> None:
    """Clear the bounded HTML memoization cache for completed canvas blocks."""
    _RENDERED_BLOCK_CACHE.clear()


class CanvasBlockType(str, Enum):
    """Categorized block types supported by the Conversational Canvas."""
    THINK = "think"
    TOOL_CALL = "tool_call"
    CODE = "code"
    OUTPUT = "output"


class CanvasBlockRenderer:
    """Parses markdown responses into interactive HTML blocks."""

    @staticmethod
    def render_assistant_content(
        text: str,
        code_registry: Dict[str, str],
        block_prefix: str = "cb"
    ) -> str:
        """Parse markdown assistant response into styled HTML blocks."""
        if not text:
            return ""

        # Hold pre-rendered card HTML outside plain-text escaping so Step 3
        # does not double-escape <think>, <<TOOL_CALL>>, or <output> cards.
        nonce = uuid.uuid4().hex
        rendered_cards: Dict[str, tuple[str, str]] = {}

        def _stash_card(html_card: str, raw_match: str) -> str:
            token = f"\x00KOKER_CARD_{nonce}_{len(rendered_cards)}\x00"
            rendered_cards[token] = (html_card, raw_match)
            return token

        def _restore_cards_in_html(plain_chunk: str) -> str:
            escaped = escape_message_html(plain_chunk)
            for token, (html_card, _raw) in rendered_cards.items():
                if token in escaped:
                    escaped = escaped.replace(token, html_card)
            return escaped

        def _restore_raw_in_code(code_str: str) -> str:
            for token, (_html_card, raw_match) in rendered_cards.items():
                if token in code_str:
                    code_str = code_str.replace(token, raw_match)
            return code_str

        # Step 1: Extract and render <think> / <thinking> tags
        def _replace_think(match: re.Match) -> str:
            raw_think = match.group(1).strip()
            ck = ("think", raw_think)
            cached = _cache_get(ck)
            if cached is not None:
                return _stash_card(cached, match.group(0))
            char_count = len(raw_think)
            escaped_think = escape_message_html(raw_think)
            card_html = _cache_set(ck, (
                f"<div style='margin: 8px 0; border: 1px solid rgba(139, 92, 246, 0.35); "
                f"border-radius: 4px; background-color: rgba(139, 92, 246, 0.07);'>"
                f"<div style='padding: 5px 10px; font-size: 8.5pt; font-weight: bold; "
                f"color: #A78BFA; background-color: rgba(139, 92, 246, 0.12); border-radius: 3px 3px 0 0;'>"
                f"🧠 Reasoning Trace ({char_count} chars)"
                f"</div>"
                f"<div style='padding: 8px 12px; font-size: 9.5pt; color: #D1D5DB; font-style: italic; "
                f"line-height: 1.45;'>{escaped_think}</div>"
                f"</div>"
            ))
            return _stash_card(card_html, match.group(0))

        processed = re.sub(
            r"<(?:think|thinking)>(.*?)</(?:think|thinking)>",
            _replace_think,
            text,
            flags=re.DOTALL | re.IGNORECASE
        )

        # Step 2: Extract and render <<TOOL_CALL:{...}>>
        def _replace_tool(match: re.Match) -> str:
            payload_str = match.group(1).strip()
            ck = ("tool", payload_str)
            cached = _cache_get(ck)
            if cached is not None:
                return _stash_card(cached, match.group(0))
            try:
                payload = json.loads(payload_str)
                if not isinstance(payload, dict):
                    raise ValueError("tool payload is not a JSON object")
                # Native protocol: {"action": "CMD", ...flat args}; also accept
                # OpenAI-style {"name": ..., "arguments": {...}}.
                tool_name = str(payload.get("name") or payload.get("action") or "tool")
                if "arguments" in payload:
                    args = payload.get("arguments")
                else:
                    args = {k: v for k, v in payload.items() if k not in ("action", "name")}
                args_formatted = json.dumps(args, indent=2, default=str)
            except (json.JSONDecodeError, ValueError, TypeError, KeyError, AttributeError):
                tool_name = "tool_call"
                args_formatted = payload_str

            escaped_args = escape_message_html(args_formatted)
            card_html = _cache_set(ck, (
                f"<div style='margin: 8px 0; border: 1px solid rgba(245, 158, 11, 0.35); "
                f"border-radius: 4px; background-color: rgba(245, 158, 11, 0.06);'>"
                f"<div style='padding: 5px 10px; font-size: 8.5pt; font-weight: bold; "
                f"color: #FBBF24; background-color: rgba(245, 158, 11, 0.12); border-radius: 3px 3px 0 0;'>"
                f"🔧 Tool Invocation: <code>{escape_message_html(tool_name)}</code>"
                f"</div>"
                f"<pre style='padding: 8px 12px; margin: 0; font-size: 8.5pt; color: #E5E7EB; "
                f"font-family: Consolas, monospace;'>{escaped_args}</pre>"
                f"</div>"
            ))
            return _stash_card(card_html, match.group(0))

        processed = re.sub(
            r"<<TOOL_CALL:(.*?)>>",
            _replace_tool,
            processed,
            flags=re.DOTALL
        )

        # Step 2.5: Extract and render output cards (<<OUTPUT:...>> or <output>)
        def _replace_output(match: re.Match) -> str:
            raw_meta = match.group(1).strip() if match.group(1) else ""
            raw_content = match.group(2).strip()
            title = "Execution Output"
            duration_ms = None
            if raw_meta:
                try:
                    meta = json.loads(raw_meta)
                    if isinstance(meta, dict):
                        title = meta.get("title", title)
                        duration_ms = meta.get("duration_ms")
                except (json.JSONDecodeError, ValueError, TypeError):
                    title = raw_meta
            block_idx = len(code_registry) + 1
            block_id = f"{block_prefix}_out_{block_idx}"
            code_registry[block_id] = raw_content
            card_html = CanvasBlockRenderer.format_output_card(
                block_id=block_id,
                title=title,
                content=raw_content,
                duration_ms=duration_ms,
                collapsed=False,
            )
            return _stash_card(card_html, match.group(0))

        processed = re.sub(
            r"<<OUTPUT(?::(.*?))?>>(.*?)(?:<<|<)/OUTPUT>>",
            _replace_output,
            processed,
            flags=re.DOTALL
        )

        def _replace_output_tag(match: re.Match) -> str:
            raw_content = match.group(2).strip()
            block_id = f"{block_prefix}_out_{len(code_registry) + 1}"
            code_registry[block_id] = raw_content
            card_html = CanvasBlockRenderer.format_output_card(
                block_id=block_id,
                title="Execution Output",
                content=raw_content,
                duration_ms=int(match.group(1)) if match.group(1) else None,
                collapsed=False,
            )
            return _stash_card(card_html, match.group(0))

        processed = re.sub(
            r"<output(?:\s+duration=['\"]?([0-9]+)m?s?['\"]?)?>(.*?)</output>",
            _replace_output_tag,
            processed,
            flags=re.DOTALL | re.IGNORECASE
        )

        # Step 3: Parse fenced code blocks
        # Split text by pre-compiled code fence pattern: ```[lang]\n...\n```
        parts = []
        last_idx = 0

        for match in _FENCE_PATTERN.finditer(processed):
            start, end = match.span()
            # Text preceding the code block
            if start > last_idx:
                prefix_text = processed[last_idx:start]
                parts.append(_restore_cards_in_html(prefix_text))

            lang = (match.group(1) or "code").strip().lower()
            code_content = _restore_raw_in_code(match.group(2).rstrip())
            block_idx = len(code_registry) + 1
            block_id = f"{block_prefix}_{block_idx}"
            code_registry[block_id] = code_content

            # Format code block HTML
            block_html = CanvasBlockRenderer._format_code_block(
                block_id=block_id,
                lang=lang,
                code=code_content,
            )
            parts.append(block_html)
            last_idx = end

        # Remainder of the text — detect in-progress unclosed code fences during streaming
        if last_idx < len(processed):
            suffix_text = processed[last_idx:]
            unclosed_match = _UNCLOSED_FENCE_PATTERN.search(suffix_text)
            if unclosed_match:
                u_start = unclosed_match.start()
                if u_start > 0:
                    parts.append(_restore_cards_in_html(suffix_text[:u_start]))
                u_lang = (unclosed_match.group(1) or "code").strip().lower()
                u_code = _restore_raw_in_code(unclosed_match.group(2))
                block_idx = len(code_registry) + 1
                block_id = f"{block_prefix}_{block_idx}"
                code_registry[block_id] = u_code
                parts.append(CanvasBlockRenderer._format_code_block(
                    block_id=block_id,
                    lang=u_lang,
                    code=u_code,
                    in_progress=True,
                ))
            else:
                parts.append(_restore_cards_in_html(suffix_text))

        return "".join(parts)

    @staticmethod
    def _format_code_block(
        block_id: str,
        lang: str,
        code: str,
        in_progress: bool = False,
    ) -> str:
        """Format an interactive code container with language pill and actions."""
        ck = ("code", block_id, lang, code, in_progress)
        cached = _cache_get(ck)
        if cached is not None:
            return cached

        base_lang = lang.upper() if lang else "CODE"
        display_lang = f"{base_lang} ⚡" if in_progress else base_lang
        escaped_code = escape_message_html(code)

        # Actions: Copy button is always available; Run button for executable langs; Export for mermaid
        run_btn = ""
        if lang in EXECUTABLE_LANGUAGES and not in_progress:
            run_btn = (
                f"<a href='kokertech-run-code://{block_id}' style='"
                f"color: #10B981; font-weight: bold; text-decoration: none; margin-left: 10px;'>"
                f"⚡ Run in Sandbox</a>"
            )

        mermaid_btn = ""
        if lang == "mermaid":
            mermaid_btn = (
                f"<a href='kokertech-export-mermaid://{block_id}' style='"
                f"color: #EC4899; font-weight: bold; text-decoration: none; margin-left: 10px;'>"
                f"📊 Export Diagram</a>"
            )

        copy_btn = (
            f"<a href='kokertech-copy-code://{block_id}' style='"
            f"color: #60A5FA; font-weight: bold; text-decoration: none;'>"
            f"📋 Copy</a>"
        )

        return _cache_set(ck, (
            f"<div style='margin: 10px 0; border: 1px solid rgba(255, 255, 255, 0.12); "
            f"border-radius: 5px; background-color: #0A0E17;'>"
            # Header
            f"<div style='padding: 5px 12px; background-color: rgba(255, 255, 255, 0.05); "
            f"border-bottom: 1px solid rgba(255, 255, 255, 0.08); font-size: 8pt;'>"
            f"<span style='color: #9CA3AF; font-weight: bold; letter-spacing: 0.5px;'>{display_lang}</span>"
            f"<span style='float: right;'>{copy_btn}{run_btn}{mermaid_btn}</span>"
            f"</div>"
            # Body
            f"<pre style='margin: 0; padding: 10px 14px; font-family: Consolas, monospace; "
            f"font-size: 9.5pt; color: #E5E7EB; line-height: 1.45; overflow-x: auto;'>"
            f"{escaped_code}</pre>"
            f"</div>"
        ))

    @staticmethod
    def format_output_card(
        block_id: str,
        title: str,
        content: str,
        duration_ms: Optional[int] = None,
        collapsed: bool = False,
    ) -> str:
        """Format terminal or subagent execution output into a styled canvas card."""
        ck = ("output", block_id, title, content, duration_ms, collapsed)
        cached = _cache_get(ck)
        if cached is not None:
            return cached

        escaped_content = escape_message_html(content)
        duration_badge = (
            f"<span style='float: right; color: #9CA3AF; font-size: 8pt; margin-left: 8px;'>"
            f"⏱️ {duration_ms}ms</span>"
            if duration_ms is not None
            else ""
        )
        copy_btn = (
            f"<a href='kokertech-copy-code://{block_id}' style='"
            f"color: #60A5FA; font-weight: bold; text-decoration: none; margin-left: 8px;'>"
            f"📋 Copy</a>"
        )
        display_style = "display: none;" if collapsed else "display: block;"
        return _cache_set(ck, (
            f"<div style='margin: 8px 0; border: 1px solid rgba(148, 163, 184, 0.25); "
            f"border-radius: 4px; background-color: #0A0E17;'>"
            f"<div style='padding: 6px 12px; background-color: rgba(255, 255, 255, 0.04); "
            f"border-bottom: 1px solid rgba(255, 255, 255, 0.08); font-size: 8.5pt; font-weight: bold; color: #CBD5E1;'>"
            f"<span>💻 {escape_message_html(title)}</span>"
            f"<span style='float: right;'>{copy_btn}{duration_badge}</span>"
            f"</div>"
            f"<pre style='margin: 0; padding: 10px 14px; font-family: Consolas, monospace; "
            f"font-size: 9pt; color: #E2E8F0; line-height: 1.4; overflow-x: auto; {display_style}'>"
            f"{escaped_content}</pre>"
            f"</div>"
        ))


class PromptChipsBar(QWidget):
    """Proactive prompt suggestion pills positioned above the chat input box."""

    chip_clicked = pyqtSignal(str)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setObjectName("PromptChipsBar")
        self._build_ui()
        self.hide()

    def _build_ui(self) -> None:
        self.layout = QHBoxLayout(self)
        self.layout.setContentsMargins(4, 2, 4, 4)
        self.layout.setSpacing(6)

        self.label = QLabel("⚡ Proactive:")
        self.label.setStyleSheet(
            "font-size: 8pt; color: #60A5FA; font-weight: bold; padding: 1px 2px;"
        )
        self.layout.addWidget(self.label)

        self.chips_container = QWidget()
        self.chips_layout = QHBoxLayout(self.chips_container)
        self.chips_layout.setContentsMargins(0, 0, 0, 0)
        self.chips_layout.setSpacing(6)
        self.layout.addWidget(self.chips_container)

        self.layout.addStretch()

    def set_chips(self, chips: List[str]) -> None:
        """Populate suggestion pills."""
        # Clear existing chips
        while self.chips_layout.count():
            item = self.chips_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        clean_chips = [c.strip() for c in chips if c and c.strip()]
        self._active_chips = clean_chips[:4]
        if not clean_chips:
            self.hide()
            return

        for chip_text in clean_chips[:4]:  # Max 4 chips to fit display
            btn = QPushButton(chip_text)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.setFixedHeight(24)
            btn.setToolTip(f"Click to run: {chip_text}")
            btn.setStyleSheet(
                "QPushButton {"
                "  background-color: rgba(59, 130, 246, 0.15);"
                "  color: #93C5FD;"
                "  border: 1px solid rgba(59, 130, 246, 0.35);"
                "  border-radius: 12px;"
                "  padding: 2px 10px;"
                "  font-size: 8pt;"
                "}"
                "QPushButton:hover {"
                "  background-color: rgba(59, 130, 246, 0.35);"
                "  color: #FFFFFF;"
                "  border-color: #60A5FA;"
                "}"
            )
            btn.clicked.connect(lambda _, t=chip_text: self.chip_clicked.emit(t))
            self.chips_layout.addWidget(btn)

        self.show()

    def clear_chips(self) -> None:
        """Clear chips and hide bar."""
        self.set_chips([])
