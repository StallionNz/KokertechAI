"""services/session_exporter.py — Headless Session Export & Rendering Service [REW-13].

ANTI-FRAGILITY / REGRESSION GUARD (per KNOWLEDGE.md §12):
Extracts chat history and session transcript formatting from PyQt6 GUI widgets
into a pure, headless service. Allows exporting session records to:
1. Styled dark-theme HTML (with metadata, timestamps, badges, and safe HTML escaping)
2. Clean GitHub-flavored Markdown (hierarchical sections and emoji role headers)
3. Structured JSON schemas (versioned payload with timestamp and session tree)
4. Single-entry Markdown (for focused clipping and note-taking)

Completely decoupled from PyQt6 widgets; usable from CLI, web APIs, and desktop UI.
"""
from __future__ import annotations

import html
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


def _norm_text(val: Any) -> str:
    """Flatten str / multimodal list / None into plain text for export renderers."""
    if isinstance(val, str):
        return val
    if isinstance(val, list):
        parts = []
        for p in val:
            if isinstance(p, dict):
                if p.get("type") == "text" or "text" in p:
                    parts.append(str(p.get("text", "")))
                elif p.get("type") == "image_url":
                    parts.append("[image]")
            elif isinstance(p, str):
                parts.append(p)
        return " ".join(s for s in parts if s)
    if val is None:
        return ""
    return str(val)


def _norm_tags(tags: Any) -> List[str]:
    """Normalize tags from list, tuple, JSON array string, or scalar to list[str]."""
    if isinstance(tags, str):
        s = tags.strip()
        if not s:
            return []
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                return [str(t) for t in parsed if t is not None]
        except (json.JSONDecodeError, TypeError, ValueError):
            return [s]
        return [s]
    if isinstance(tags, (list, tuple)):
        return [str(t) for t in tags if t is not None]
    return []


def render_html(
    data: List[Dict[str, Any]],
    title: str = "Chat History Export",
    exported_at: Optional[datetime] = None,
) -> str:
    """Render structured chat tree data into styled HTML [REW-13].

    Args:
        data: List of section dicts, each with 'section' (str) and 'items' (list of dicts).
        title: Page heading and document title.
        exported_at: Optional timestamp; defaults to current UTC time.

    Returns:
        Self-contained HTML string.
    """
    if exported_at is None:
        exported_at = datetime.now(timezone.utc)

    ts_str = exported_at.strftime("%Y-%m-%d %H:%M:%S")

    html_parts = [
        "<!DOCTYPE html>",
        '<html lang="en">',
        "<head>",
        '<meta charset="UTF-8">',
        '<meta name="viewport" content="width=device-width, initial-scale=1.0">',
        f"<title>{html.escape(title, quote=True)}</title>",
        "<style>",
        "  body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; ",
        "         background: #0d1117; color: #c9d1d9; padding: 20px; line-height: 1.6; }",
        "  h1 { color: #58a6ff; border-bottom: 1px solid #30363d; padding-bottom: 8px; }",
        "  h2 { color: #f0c674; margin-top: 24px; }",
        "  h3 { color: #8b949e; font-size: 14px; }",
        "  .message { background: #161b22; border: 1px solid #30363d; border-radius: 6px; ",
        "             padding: 8px; margin: 6px 0; }",
        "  .user { border-left: 3px solid #58a6ff; }",
        "  .assistant { border-left: 3px solid #3fb950; }",
        "  .episodic { border-left: 3px solid #f0c674; }",
        "  .vault { border-left: 3px solid #8b5cf6; }",
        "  .meta { color: #8b949e; font-size: 12px; margin-bottom: 4px; }",
        "  .content { white-space: pre-wrap; }",
        "  .tag { display: inline-block; background: #21262d; color: #8b949e; ",
        "         border-radius: 10px; padding: 0 6px; font-size: 11px; }",
        "  hr { border: none; border-top: 1px solid #30363d; margin: 16px 0; }",
        "</style>",
        "</head>",
        "<body>",
        f"<h1>{html.escape(title, quote=True)}</h1>",
        f"<p style='color: #8b949e;'>Exported on {ts_str}</p>",
        "<hr>",
    ]

    for section in data:
        sec_title = html.escape(str(section.get("section", "")), quote=True)
        html_parts.append(f"<h2>{sec_title}</h2>")
        for item in section.get("items", []):
            msg_type = item.get("type", "")
            role = item.get("role", "")
            ts = html.escape(str(item.get("timestamp") or ""), quote=True)
            content = html.escape(_norm_text(item.get("content") or item.get("summary") or ""), quote=True)
            importance = html.escape(str(item.get("importance") if item.get("importance") is not None else ""), quote=True)
            tags = _norm_tags(item.get("tags"))
            tags_str = (
                " ".join(f'<span class="tag">{html.escape(t, quote=True)}</span>' for t in tags)
                if tags
                else ""
            )

            if msg_type == "message":
                emoji = "🤖" if role == "assistant" else "👤"
                role_label = html.escape(str(role).upper() if role else "?", quote=True)
                css_class = role if role in ("user", "assistant") else ""
                html_parts.append(
                    f'<div class="message {css_class}">'
                    f'<div class="meta">{emoji} {role_label} — {ts}</div>'
                    f"{tags_str}"
                    f'<div class="content">{content}</div>'
                    f"</div>"
                )
            elif msg_type == "episodic":
                html_parts.append(
                    f'<div class="message episodic">'
                    f'<div class="meta">📓 Episodic — {ts} | Importance: {importance}/10</div>'
                    f"{tags_str}"
                    f'<div class="content">{content}</div>'
                    f"</div>"
                )
            elif msg_type == "vault":
                html_parts.append(
                    f'<div class="message vault">'
                    f'<div class="meta">📦 Memory Vault Entry</div>'
                    f'<div class="content">{content}</div>'
                    f"</div>"
                )

        html_parts.append("<hr>")

    html_parts.extend(["</body>", "</html>"])
    return "\n".join(html_parts)


def render_markdown(
    data: List[Dict[str, Any]],
    title: str = "Chat History Export",
    exported_at: Optional[datetime] = None,
) -> str:
    """Render structured chat tree data into Markdown [REW-13].

    Args:
        data: List of section dicts, each with 'section' (str) and 'items' (list of dicts).
        title: Document header title.
        exported_at: Optional timestamp; defaults to current UTC time.

    Returns:
        Formatted Markdown string.
    """
    if exported_at is None:
        exported_at = datetime.now(timezone.utc)

    ts_str = exported_at.strftime("%Y-%m-%d %H:%M:%S")

    lines = [
        f"# {title}",
        "",
        f"*Exported on {ts_str}*",
        "",
        "---",
        "",
    ]

    for section in data:
        lines.append(f"## {section.get('section', '')}")
        lines.append("")

        for item in section.get("items", []):
            msg_type = item.get("type", "")
            role = item.get("role", "")
            ts = str(item.get("timestamp") or "")
            content = _norm_text(item.get("content") or item.get("summary") or "")
            importance = item.get("importance") if item.get("importance") is not None else ""
            tags = _norm_tags(item.get("tags"))

            if msg_type == "message":
                emoji = "🤖" if role == "assistant" else "👤"
                role_label = str(role).upper() if role else "?"
                lines.append(f"### {emoji} {role_label} — {ts}")
                lines.append("")
                lines.append(content)
                lines.append("")
            elif msg_type == "episodic":
                tags_str = ", ".join(tags) if tags else "—"
                lines.append(f"### 📓 Episodic Summary — {ts}")
                lines.append(f"- **Importance:** {importance}/10")
                lines.append(f"- **Tags:** {tags_str}")
                lines.append("")
                lines.append(content)
                lines.append("")
            elif msg_type == "vault":
                lines.append("### 📦 Memory Vault Entry")
                lines.append("")
                lines.append(content)
                lines.append("")

        lines.append("---")
        lines.append("")

    return "\n".join(lines)


def render_json(
    data: List[Dict[str, Any]],
    exported_at: Optional[datetime] = None,
    indent: int = 2,
) -> str:
    """Render structured chat tree data into JSON [REW-13].

    Args:
        data: List of section dicts.
        exported_at: Optional timestamp; defaults to current UTC time.
        indent: Indentation spaces for formatted JSON output.

    Returns:
        Formatted JSON string.
    """
    if exported_at is None:
        exported_at = datetime.now(timezone.utc)

    export_obj = {
        "exported_at": exported_at.isoformat(),
        "version": "1.0",
        "sessions": data,
    }
    return json.dumps(export_obj, indent=indent, ensure_ascii=False, default=str)


def render_single_entry_markdown(
    item: Dict[str, Any],
    exported_at: Optional[datetime] = None,
) -> str:
    """Render a single selected chat/episodic/vault entry into Markdown [REW-13].

    Args:
        item: Entry dictionary with type, role, timestamp, content, etc.
        exported_at: Optional timestamp; defaults to current UTC time.

    Returns:
        Formatted Markdown entry string.
    """
    if not item:
        return ""

    if exported_at is None:
        exported_at = datetime.now(timezone.utc)

    ts_str = exported_at.strftime("%Y-%m-%d %H:%M:%S")

    msg_type = item.get("type", "")
    role = item.get("role", "")
    ts = str(item.get("timestamp") or item.get("ts") or "")
    content = _norm_text(item.get("content") or item.get("summary") or "")

    title = "Chat History Entry"
    if msg_type == "message":
        title = f"Message — {str(role).upper() if role else 'ROLE'}"
    elif msg_type == "episodic":
        title = "Episodic Summary"
    elif msg_type == "vault":
        title = "Memory Vault Entry"

    lines = [
        f"# {title}",
        f"*Exported on {ts_str}*",
        "",
    ]

    if ts:
        lines.append(f"- **Time:** {ts}")
        lines.append("")

    if msg_type == "episodic":
        importance = item.get("importance") if item.get("importance") is not None else ""
        tags = _norm_tags(item.get("tags"))
        tags_str = ", ".join(tags) if tags else "—"
        lines.append(f"- **Importance:** {importance}/10")
        lines.append(f"- **Tags:** {tags_str}")
        lines.append("")

    lines.append(content)
    return "\n".join(lines).strip() + "\n"


def export_to_file(content: str, file_path: str) -> None:
    """Write rendered string content to file using UTF-8 encoding [REW-13].

    Args:
        content: Text content to write.
        file_path: Absolute or relative target destination path.

    Raises:
        OSError: If writing to the filesystem fails.
    """
    with open(file_path, "w", encoding="utf-8") as f:
        f.write(content)


class SessionExportService:
    """Stateless export service providing headless chat transcript serialization [REW-13]."""

    @staticmethod
    def render_html(data: List[Dict[str, Any]], title: str = "Chat History Export", exported_at: Optional[datetime] = None) -> str:
        return render_html(data, title=title, exported_at=exported_at)

    @staticmethod
    def render_markdown(data: List[Dict[str, Any]], title: str = "Chat History Export", exported_at: Optional[datetime] = None) -> str:
        return render_markdown(data, title=title, exported_at=exported_at)

    @staticmethod
    def render_json(data: List[Dict[str, Any]], exported_at: Optional[datetime] = None, indent: int = 2) -> str:
        return render_json(data, exported_at=exported_at, indent=indent)

    @staticmethod
    def render_single_entry_markdown(item: Dict[str, Any], exported_at: Optional[datetime] = None) -> str:
        return render_single_entry_markdown(item, exported_at=exported_at)

    @staticmethod
    def export_to_file(content: str, file_path: str) -> None:
        export_to_file(content, file_path)


def get_session_exporter() -> SessionExportService:
    """Return a SessionExportService instance."""
    return SessionExportService()
