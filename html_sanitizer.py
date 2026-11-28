"""
html_sanitizer.py — HTML sanitization for KokertechAI chat output.

Uses a regex-based allow-list approach:
  1. Entity-encode the entire input (so raw HTML is neutralized)
  2. Restore only explicitly allowed tags from their encoded form
  3. Strip dangerous attributes (event handlers, javascript: URLs)
  4. Strip dangerous tag content (<script>, <style>, etc.)

This is a defense-in-depth layer — QTextBrowser itself does not execute
JavaScript, but sanitization prevents attribute-injection attacks and
keeps chat output well-formed.

Safe tags allowed by default:
  b, i, em, strong, u, a, pre, code, span, div, br, hr, ul, ol, li,
  table, thead, tbody, tr, th, td, h1-h6, blockquote, p, sub, sup

Safe attributes:
  href, target, rel, title, style, class, id, align, border, colspan,
  rowspan, width, height, alt
"""

import html as _std_html
from html.parser import HTMLParser
import re

from logging_config import get_logger

logger = get_logger(name="HtmlSanitizer")

# ---------------------------------------------------------------------------
# Allow lists
# ---------------------------------------------------------------------------

SAFE_TAGS = frozenset({
    "b", "i", "em", "strong", "u", "a", "pre", "code", "span", "div",
    "br", "hr", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th",
    "td", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "p", "sub",
    "sup", "del", "ins", "mark", "small", "q", "cite", "abbr",
})

SAFE_ATTRS = frozenset({
    "href", "target", "rel", "title", "style", "class", "id", "align",
    "border", "colspan", "rowspan", "width", "height", "alt", "dir",
    "lang", "xml:lang", "summary",
})

# Void (self-closing) elements that should not be restored with </...> closing tags
VOID_ELEMENTS = frozenset({"br", "hr", "img", "input", "meta", "link"})

# Tags whose entire content (including child HTML) should be removed
DANGEROUS_TAGS_WITH_CONTENT = frozenset({
    "script", "style", "iframe", "object", "embed", "applet", "frame",
    "frameset", "noframes", "noscript", "form", "input", "select",
    "textarea", "button", "canvas", "svg", "math",
})

# Tags that are unsafe — remove the tag but keep inner content
DANGEROUS_TAGS_STRIP_TAG_ONLY = frozenset({
    "base", "basefont", "blink", "marquee", "template", "slot",
})

_DANGEROUS_URL_PATTERN = re.compile(
    r"\s*(?:javascript|data|vbscript|file|mk|unknown)\s*:",
    re.IGNORECASE,
)

_DANGEROUS_SCHEMES = re.compile(
    r"^\s*(?:javascript|vbscript|file|mk|unknown)\s*:",
    re.IGNORECASE,
)

_SAFE_DATA_IMAGE_PREFIX = re.compile(
    r"^\s*data:image/(?:png|jpeg|jpg|webp|gif);base64,",
    re.IGNORECASE,
)


_SAFE_CSS_PROPERTIES = frozenset({
    "color", "background-color", "background", "font-size", "font-weight",
    "font-style", "font-family", "text-align", "text-decoration", "margin",
    "margin-top", "margin-bottom", "margin-left", "margin-right", "padding",
    "padding-top", "padding-bottom", "padding-left", "padding-right", "border",
    "border-color", "border-width", "border-style", "border-radius",
    "display", "white-space", "line-height", "width", "height",
    "max-width", "max-height", "vertical-align", "list-style-type", "opacity",
})

_DANGEROUS_CSS_PATTERN = re.compile(
    r"(?:url\s*\(|expression\s*\(|-moz-binding\b|behavior\b|@import\b|"
    r"javascript\s*:|vbscript\s*:|data\s*:)",
    re.IGNORECASE,
)


def _decode_css_escapes(value: str) -> str:
    """Strip CSS comments and decode backslash escapes for security checking."""
    cleaned = re.sub(r"/\*.*?\*/", "", value, flags=re.DOTALL)

    def _hex_repl(match):
        try:
            cp = int(match.group(1), 16)
            return chr(cp) if 0 < cp <= 0x10FFFF else ""
        except ValueError:
            return ""

    cleaned = re.sub(r"\\([0-9a-fA-F]{1,6})\s?", _hex_repl, cleaned)
    cleaned = re.sub(r"\\(.)", r"\1", cleaned)
    return cleaned


def _sanitize_style(style_val: str) -> str:
    """Keep only safe CSS declarations and strip url(), expression(), overlays, etc."""
    if not style_val:
        return ""
    raw = _std_html.unescape(str(style_val))
    had_trailing_semi = raw.rstrip().endswith(";")
    safe_decls = []
    for decl in raw.split(";"):
        part = decl.strip()
        if not part or ":" not in part:
            continue
        prop, val = part.split(":", 1)
        prop_clean = _decode_css_escapes(prop).strip().lower()
        val_norm = _decode_css_escapes(val).strip()
        val_compact = re.sub(r"[\x00-\x20]+", "", val_norm)
        if prop_clean not in _SAFE_CSS_PROPERTIES:
            continue
        if _DANGEROUS_CSS_PATTERN.search(val_norm) or _DANGEROUS_CSS_PATTERN.search(val_compact):
            continue
        if prop_clean == "display" and val_clean_lower(val_norm) in {"none"}:
            continue
        safe_decls.append(f"{prop.strip()}: {val.strip()}")
    if not safe_decls:
        return ""
    joined = "; ".join(safe_decls)
    return f"{joined};" if had_trailing_semi else joined


def val_clean_lower(val: str) -> str:
    return val.strip().lower()


def _normalize_url_for_check(url: str) -> str:
    """Decode HTML entities repeatedly and strip control/whitespace for scheme checks."""
    decoded = str(url or "")
    for _ in range(3):
        next_decoded = _std_html.unescape(decoded)
        if next_decoded == decoded:
            break
        decoded = next_decoded
    decoded = decoded.strip().strip("\"'")
    return re.sub(r"[\x00-\x20]+", "", decoded)


def _is_dangerous_url(url: str) -> bool:
    """Return True if URL is dangerous (executable script, local file, or unsafe data URI)."""
    if not url:
        return False
    normalized = _normalize_url_for_check(url)
    if not normalized:
        return False
    if _DANGEROUS_SCHEMES.match(normalized):
        return True
    if re.match(r"^data:", normalized, re.IGNORECASE):
        # Allow safe raster image data URIs only; block SVG, HTML, XML, or unknown data URIs
        if not _SAFE_DATA_IMAGE_PREFIX.match(normalized):
            return True
    return False


_EVENT_HANDLER_PATTERN = re.compile(
    r"\s*on\w+\s*=",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Step 1: Entity encoding
# ---------------------------------------------------------------------------


def _escape_entities(text):
    """Encode HTML special characters to named/numeric entities.

    &, <, >, ", and ' are encoded so the input cannot inject raw HTML.

    Args:
        text: Raw input string.

    Returns:
        Entity-encoded string safe for HTML insertion.
    """
    if not text:
        return ""
    return (
        str(text)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def escape_message_html(text):
    """Escape text for HTML insertion while preserving its visible layout.

    Escape FIRST (so the <br> this generates survives as markup, not
    re-escaped content), then convert newlines to <br> and leading spaces
    per line to non-breaking spaces. Use for any multi-line message fed to
    an HTML-interpreting QTextEdit/QTextBrowser: in rich-text mode raw \n
    is whitespace and collapses to nothing, which is how multi-sentence
    messages end up as one run-on line.

    Args:
        text: Raw input string (any type; str() is applied).

    Returns:
        HTML-safe string with line breaks and indentation preserved.
    """
    safe = _escape_entities(text)
    safe = safe.replace("\r\n", "\n").replace("\r", "\n")
    lines = []
    for line in safe.split("\n"):
        stripped = line.lstrip(" ")
        indent = len(line) - len(stripped)
        lines.append("&nbsp;" * indent + stripped)
    return "<br>".join(lines)


# ---------------------------------------------------------------------------
# Step 2: Strip dangerous tags + their content
# ---------------------------------------------------------------------------


def _strip_dangerous_tags_content(html):
    """Remove specified tags AND all their inner content.

    Used for tags like ``<script>``, ``<style>``, ``<iframe>`` whose
    content is inherently unsafe regardless of escaping.

    Args:
        html: Encoded HTML string (entities already escaped).

    Returns:
        String with dangerous tag blocks removed.
    """
    for tag in DANGEROUS_TAGS_WITH_CONTENT:
        # Case-insensitive, handles attributes inside opening tag with tag-name boundary
        html = re.sub(
            rf"<{tag}(?=\s|>|/|$)[^>]*>.*?</{tag}\s*>",
            "",
            html,
            flags=re.IGNORECASE | re.DOTALL,
        )
        # Also handle self-closing variants
        html = re.sub(
            rf"<{tag}(?=\s|/)[^>]*/>",
            "",
            html,
            flags=re.IGNORECASE,
        )
    return html


# ---------------------------------------------------------------------------
# Step 3: Strip dangerous tags (keep inner content)
# ---------------------------------------------------------------------------


def _strip_dangerous_tags(html):
    """Remove dangerous tags but preserve their inner content.

    Args:
        html: Encoded HTML string.

    Returns:
        String with dangerous tag markers removed but content kept.
    """
    for tag in DANGEROUS_TAGS_STRIP_TAG_ONLY:
        html = re.sub(
            rf"</?{tag}(?=\s|>|/|$)[^>]*>",
            "",
            html,
            flags=re.IGNORECASE,
        )
    return html


# ---------------------------------------------------------------------------
# Step 4: Strip event handlers (onclick, onload, etc.)
# ---------------------------------------------------------------------------


def _strip_event_handlers(html):
    """Remove event-handler attributes from HTML tags.

    Matches ``on<eventname>=`` patterns (including quote-adjacent or
    slash-adjacent handlers like ``title="x"onmouseover=alert(1)``) and
    removes the entire attribute including its value.

    Args:
        html: Encoded HTML string.

    Returns:
        String with event handlers removed.
    """
    # Strip space-preceded handlers along with their leading whitespace so
    # `<b onclick="x">` becomes `<b>` without leaving trailing space.
    space_pattern = re.compile(
        r'\s+on\w+\s*=\s*(?:"[^"]*"|\'[^\']*\'|&quot;.*?&quot;|&#39;.*?&#39;|[^\s>]+)',
        re.IGNORECASE,
    )
    # Strip quote/slash/entity-quote-adjacent handlers while preserving the delimiter.
    adj_pattern = re.compile(
        r'(["\'/]|&quot;|&#39;)on\w+\s*=\s*(?:"[^"]*"|\'[^\']*\'|&quot;.*?&quot;|&#39;.*?&#39;|[^\s>]+)',
        re.IGNORECASE,
    )
    while True:
        updated = space_pattern.sub("", html)
        updated = adj_pattern.sub(r"\1", updated)
        if updated == html:
            break
        html = updated
    return html



# ---------------------------------------------------------------------------
# Step 5: Strip dangerous URLs (javascript:, data:, etc.)
# ---------------------------------------------------------------------------


def _strip_dangerous_urls(html):
    """Neutralize dangerous ``href``, ``src``, ``action``, ``formaction`` URLs and CSS ``style`` values.

    Replaces dangerous URLs with ``#blocked`` so the UI remains well-formed
    but the link is harmless. Handles double quotes, single quotes, entity quotes,
    unquoted attribute values, and CSS ``url(...)`` / ``expression(...)`` / ``-moz-binding``
    inside ``style`` attributes.

    Args:
        html: Encoded HTML string.

    Returns:
        String with dangerous URL attributes replaced by ``#blocked`` and unsafe styles scrubbed.
    """
    url_attrs = ("href", "src", "action", "formaction", "xlink:href")
    for attr in url_attrs:
        quoted_pattern = re.compile(
            rf'(\b{attr}\s*=\s*(?:"|\'|&quot;|&#39;))(.*?)(?="|\'|&quot;|&#39;)',
            re.IGNORECASE,
        )

        def _replace_quoted_url(match):
            prefix = match.group(1)
            url_val = match.group(2).strip()
            if _is_dangerous_url(url_val):
                return prefix + "#blocked"
            return match.group(0)

        html = quoted_pattern.sub(_replace_quoted_url, html)

        unquoted_pattern = re.compile(
            rf'(\b{attr}\s*=\s*)(?!["\']|&quot;|&#39;)([^\s>]+)',
            re.IGNORECASE,
        )

        def _replace_unquoted_url(match):
            prefix = match.group(1)
            url_val = match.group(2).strip()
            if _is_dangerous_url(url_val):
                return prefix + '"#blocked"'
            return match.group(0)

        html = unquoted_pattern.sub(_replace_unquoted_url, html)

    # Scrub unsafe CSS inside quoted style attributes
    style_pattern = re.compile(
        r'(\s*\bstyle\s*=\s*)(?:"([^"]*)"|\'([^\']*)\'|&quot;(.*?)&quot;|&#39;(.*?)&#39;)',
        re.IGNORECASE,
    )

    def _replace_style(match):
        raw_val = next((g for g in match.groups()[1:] if g is not None), "")
        clean = _sanitize_style(raw_val)
        if not clean:
            return ""
        return f' style="{_escape_attr_value(clean)}"'

    html = style_pattern.sub(_replace_style, html)
    return html


# ---------------------------------------------------------------------------
# Step 6: Restore safe tags (inverse of entity encoding for allowed tags)
# ---------------------------------------------------------------------------


def _restore_safe_tags(html, allowed_tags=None):
    """Restore allowed HTML tags from their entity-encoded form.

    After ``_escape_entities`` turns ``<b>`` into ``&lt;b&gt;``, this
    function converts the encoded form back to raw HTML for tags in
    *allowed_tags* (defaults to ``SAFE_TAGS``).

    The key insight is that ``&lt;`` and ``&gt;`` are tag *delimiters*,
    not content entities — they only need to match at tag boundaries.
    Content entities like ``&amp;``, ``&quot;``, ``&#39;`` inside the
    tag body are left encoded.

    Args:
        html: Entity-encoded HTML string.
        allowed_tags: Iterable of tag names to restore.  ``None`` restores
            all tags in the module-level ``SAFE_TAGS`` frozenset.

    Returns:
        String with safe tag markers restored to raw HTML.
    """
    tags = allowed_tags or SAFE_TAGS
    # Build a single pattern that matches <encoded_tag> or </encoded_tag>
    # for any tag in *tags*, optionally with attributes.
    tags_alt = "|".join(re.escape(t) for t in tags)

    # Opening tags: &lt;tag attr="value"&gt;
    html = re.sub(
        rf"&lt;({tags_alt})((?:\s+[^&<>]*(?:&(?:quot|#39|amp);[^&<>]*)*)?)\s*&gt;",
        r"<\1\2>",
        html,
        flags=re.IGNORECASE,
    )

    # Closing tags: &lt;/tag&gt;
    html = re.sub(
        rf"&lt;/({tags_alt})\s*&gt;",
        r"</\1>",
        html,
        flags=re.IGNORECASE,
    )

    # Self-closing: &lt;tag/&gt; or &lt;tag /&gt;
    html = re.sub(
        rf"&lt;({tags_alt})((?:\s+[^&<>]*(?:&(?:quot|#39|amp);[^&<>]*)*)?)\s*/&gt;",
        r"<\1\2/>",
        html,
        flags=re.IGNORECASE,
    )

    # Restore void elements (br, hr, img) that may appear without closing only if allowed
    allowed_voids = VOID_ELEMENTS & set(tags)
    for tag in allowed_voids:
        html = re.sub(
            rf"&lt;({re.escape(tag)})((?:\s+[^&<>]*(?:&(?:quot|#39|amp);[^&<>]*)*)?)\s*&gt;",
            rf"<{tag}\2>",
            html,
            flags=re.IGNORECASE,
        )

    return html


# ---------------------------------------------------------------------------
# Step 7: Restore safe attributes
# ---------------------------------------------------------------------------


def _escape_attr_value(val: str) -> str:
    """Escape an attribute value for safe double-quoted HTML serialization."""
    return (
        str(val)
        .replace("&", "&amp;")
        .replace('"', "&quot;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
    )


class _AllowlistHTMLSanitizer(HTMLParser):
    """DOM/token parser enforcing tag & attribute allowlists on restored HTML tags."""

    def __init__(self, allowed_tags: frozenset[str] | set[str]) -> None:
        super().__init__(convert_charrefs=False)
        self.allowed_tags = {t.lower() for t in allowed_tags}
        self.out: list[str] = []

    def _serialize_attrs(self, attrs: list[tuple[str, str | None]]) -> str:
        parts: list[str] = []
        for raw_name, raw_val in attrs:
            name = (raw_name or "").strip().lower()
            if not name or name.startswith("on") or name not in SAFE_ATTRS:
                continue
            val = "" if raw_val is None else raw_val
            if name in {"href", "src", "action", "formaction", "xlink:href"}:
                if _is_dangerous_url(val):
                    val = "#blocked"
            elif name == "style":
                val = _sanitize_style(val)
                if not val:
                    continue
            parts.append(f'{name}="{_escape_attr_value(val)}"')
        return (" " + " ".join(parts)) if parts else ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t not in self.allowed_tags:
            self.out.append(f"&lt;{tag}&gt;")
            return
        attr_str = self._serialize_attrs(attrs)
        self.out.append(f"<{t}{attr_str}>")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower()
        if t not in self.allowed_tags:
            self.out.append(f"&lt;{tag}/&gt;")
            return
        attr_str = self._serialize_attrs(attrs)
        self.out.append(f"<{t}{attr_str}/>")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t not in self.allowed_tags:
            self.out.append(f"&lt;/{tag}&gt;")
            return
        if t not in VOID_ELEMENTS:
            self.out.append(f"</{t}>")

    def handle_data(self, data: str) -> None:
        self.out.append(
            data.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        )

    def handle_entityref(self, name: str) -> None:
        self.out.append(f"&{name};")

    def handle_charref(self, name: str) -> None:
        self.out.append(f"&#{name};")

    def handle_comment(self, data: str) -> None:
        pass


def _sanitize_restored_tags(html: str, allowed_tags) -> str:
    """Re-parse restored HTML tags through an allowlist parser to strip sneaky attributes."""
    parser = _AllowlistHTMLSanitizer(allowed_tags)
    parser.feed(html)
    parser.close()
    return "".join(parser.out)


def _restore_safe_attrs(html):
    """Restore ``class``, ``style``, ``id`` and other safe attributes
    from their entity-encoded form within restored tags.

    After ``_escape_entities`` turns ``class="foo"`` into
    ``class=&quot;foo&quot;``, this converts only the safe attribute
    markers back so the HTML renders correctly.

    Only attributes in ``SAFE_ATTRS`` inside tag definitions are restored.
    Entity references in body text stay encoded (defense-in-depth).

    Args:
        html: HTML string with entity-encoded attributes.

    Returns:
        String with safe attribute names restored to raw form.
    """
    def _fix_tag_attrs(match):
        tag_str = match.group(0)
        for attr in SAFE_ATTRS:
            tag_str = re.sub(
                rf'(\b{re.escape(attr)}\s*=\s*)&quot;((?:(?!&quot;).)*)&quot;',
                r'\1"\2"',
                tag_str,
                flags=re.IGNORECASE,
            )
            tag_str = re.sub(
                rf"(\b{re.escape(attr)}\s*=\s*)&#39;((?:(?!&#39;).)*)&#39;",
                r"\1'\2'",
                tag_str,
                flags=re.IGNORECASE,
            )
        return tag_str

    # Process all opening or self-closing tags with attributes
    return re.sub(r'<[a-zA-Z0-9]+(?:\s+[^>]*)?>', _fix_tag_attrs, html)



# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def sanitize_html(text, allow_tags=None):
    """Sanitize HTML text, allowing only a specified set of tags.

    Pipeline:
      1. Strip dangerous tags + content BEFORE encoding
         (``_strip_dangerous_tags_content`` + ``_strip_dangerous_tags``)
      2. Entity-encode the entire input (``_escape_entities``)
      3. Restore only the tags in *allow_tags* (``_restore_safe_tags``)
      4. Restore safe attributes (``_restore_safe_attrs``)
      5. Strip event handlers (``_strip_event_handlers``)
      6. Strip dangerous URLs (``_strip_dangerous_urls``)

    Args:
        text: Raw HTML string to sanitise.
        allow_tags: Iterable of tag names to permit (e.g. ``["b", "i", "a"]``).
            Use ``None`` to allow all safe tags or ``[]`` for plain-text mode.

    Returns:
        Sanitized HTML string safe for rendering.
    """
    if not text:
        return ""

    # Step 1: strip dangerous tags BEFORE encoding (they're raw HTML here)
    result = _strip_dangerous_tags_content(text)
    result = _strip_dangerous_tags(result)

    # Step 2: preserve already-encoded named/numeric HTML entities so saving and
    # reloading QTextBrowser HTML does not exponentially double-escape &lt;/&amp;/&nbsp;
    # into &amp;lt;/&amp;amp;/&amp;nbsp;, while still escaping raw <, >, ", ', and bare &.
    _ENTITY_TOKEN_RE = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]{1,31});")
    _preserved_entities: list[str] = []

    def _stash_entity(m: re.Match) -> str:
        idx = len(_preserved_entities)
        _preserved_entities.append(m.group(0))
        return f"\x00ENT{idx}\x00"

    result = _ENTITY_TOKEN_RE.sub(_stash_entity, str(result))
    result = _escape_entities(result)

    # Step 3: restore allowed tags
    # ``allow_tags=[]`` means "restore nothing" (plain text mode).
    # ``allow_tags=None`` means "restore all SAFE_TAGS".
    # Must use ``is not None`` — an empty list is falsy in Python!
    allowed = set(allow_tags) & SAFE_TAGS if allow_tags is not None else SAFE_TAGS
    if allowed:
        result = _restore_safe_tags(result, allowed_tags=allowed)

    # Step 4: restore safe attributes
    result = _restore_safe_attrs(result)

    # Restore stashed entities before URL/handler checks so &#x6a;avascript: inside
    # href is decoded and caught by _strip_dangerous_urls / _AllowlistHTMLSanitizer.
    for idx, ent in enumerate(_preserved_entities):
        result = result.replace(f"\x00ENT{idx}\x00", ent)

    # Step 5: strip event handlers (on restored safe tags)
    result = _strip_event_handlers(result)

    # Step 6: strip dangerous URLs and unsafe CSS styles (on restored safe tags)
    result = _strip_dangerous_urls(result)

    # Step 7: DOM-parse restored tags to enforce strict attribute allowlist
    if allowed:
        result = _sanitize_restored_tags(result, allowed)

    return result


def sanitize_plain(text):
    """Strip ALL HTML tags, returning plain text only.

    This is a convenience wrapper around ``sanitize_html`` with an empty
    allow list — all tags are entity-encoded and never restored.

    Args:
        text: Raw HTML string.

    Returns:
        Plain text string with all HTML encoded.
    """
    return sanitize_html(text, allow_tags=[])
