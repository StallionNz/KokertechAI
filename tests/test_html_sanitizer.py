"""tests/test_html_sanitizer.py — Comprehensive unit tests for html_sanitizer."""

import unittest
from html_sanitizer import (
    SAFE_TAGS,
    SAFE_ATTRS,
    VOID_ELEMENTS,
    DANGEROUS_TAGS_WITH_CONTENT,
    DANGEROUS_TAGS_STRIP_TAG_ONLY,
    sanitize_html,
    sanitize_plain,
)


class TestHtmlSanitizerAllowLists(unittest.TestCase):
    """Verify constants and allow-lists."""

    def test_safe_tags_presence(self):
        self.assertIn("b", SAFE_TAGS)
        self.assertIn("i", SAFE_TAGS)
        self.assertIn("a", SAFE_TAGS)
        self.assertIn("code", SAFE_TAGS)
        self.assertIn("pre", SAFE_TAGS)
        self.assertIn("table", SAFE_TAGS)

    def test_dangerous_tags_with_content(self):
        self.assertIn("script", DANGEROUS_TAGS_WITH_CONTENT)
        self.assertIn("style", DANGEROUS_TAGS_WITH_CONTENT)
        self.assertIn("iframe", DANGEROUS_TAGS_WITH_CONTENT)
        self.assertIn("object", DANGEROUS_TAGS_WITH_CONTENT)

    def test_safe_attrs_and_elements(self):
        self.assertIn("href", SAFE_ATTRS)
        self.assertIn("alt", SAFE_ATTRS)
        self.assertIn("img", VOID_ELEMENTS)
        self.assertIn("br", VOID_ELEMENTS)
        self.assertIn("marquee", DANGEROUS_TAGS_STRIP_TAG_ONLY)


class TestHtmlSanitizerBasic(unittest.TestCase):
    """Verify basic HTML sanitization paths."""

    def test_empty_and_none(self):
        self.assertEqual(sanitize_html("", allow_tags=None), "")
        self.assertEqual(sanitize_html(None, allow_tags=None), "")
        self.assertEqual(sanitize_plain(""), "")
        self.assertEqual(sanitize_plain(None), "")

    def test_plain_text_passthrough(self):
        text = "Hello world, this is a plain text prompt."
        self.assertEqual(sanitize_html(text, allow_tags=None), text)
        self.assertEqual(sanitize_plain(text), text)

    def test_allowed_tags_restored(self):
        raw = "<b>Bold</b> and <i>Italic</i> and <code>code()</code>"
        sanitized = sanitize_html(raw, allow_tags=["b", "i", "code"])
        self.assertIn("<b>Bold</b>", sanitized)
        self.assertIn("<i>Italic</i>", sanitized)
        self.assertIn("<code>code()</code>", sanitized)

    def test_disallowed_tag_encoded(self):
        raw = "<h1>Header</h1> and <p>Paragraph</p>"
        sanitized = sanitize_html(raw, allow_tags=["p"])
        # h1 should be encoded, p should be restored
        self.assertIn("<p>Paragraph</p>", sanitized)
        self.assertNotIn("<h1>", sanitized)
        self.assertIn("&lt;h1&gt;", sanitized)

    def test_sanitize_plain_encodes_all_tags(self):
        raw = "<b>Bold</b> and <script>alert(1)</script>"
        plain = sanitize_plain(raw)
        self.assertNotIn("<b>", plain)
        self.assertNotIn("<script>", plain)
        self.assertNotIn("alert(1)", plain)  # dangerous tag content stripped


class TestHtmlSanitizerSecurity(unittest.TestCase):
    """Verify defense-in-depth security boundaries."""

    def test_script_tag_and_content_removed(self):
        raw = 'Normal text <script>alert("hacked")</script> more text'
        res = sanitize_html(raw, allow_tags=None)
        self.assertNotIn("<script>", res)
        self.assertNotIn("alert", res)
        self.assertIn("Normal text", res)
        self.assertIn("more text", res)

    def test_iframe_and_object_removed(self):
        raw = '<iframe src="http://evil.com">evil</iframe><object data="bad">bad</object>'
        res = sanitize_html(raw, allow_tags=None)
        self.assertNotIn("<iframe", res)
        self.assertNotIn("evil", res)
        self.assertNotIn("<object", res)

    def test_event_handlers_stripped(self):
        raw = '<b onclick="stealCookies()" onmouseover="runBad()">Click me</b>'
        res = sanitize_html(raw, allow_tags=["b"])
        self.assertIn("<b>Click me</b>", res)
        self.assertNotIn("onclick", res)
        self.assertNotIn("onmouseover", res)
        self.assertNotIn("stealCookies", res)

    def test_javascript_urls_blocked(self):
        raw = '<a href="javascript:alert(1)">Click</a>'
        res = sanitize_html(raw, allow_tags=["a"])
        self.assertNotIn("javascript:", res)
        self.assertIn("#blocked", res)

    def test_vbscript_urls_blocked(self):
        raw = '<a href="vbscript:msgbox(1)">Click</a>'
        res = sanitize_html(raw, allow_tags=["a"])
        self.assertNotIn("vbscript:", res)
        self.assertIn("#blocked", res)

    def test_safe_urls_allowed(self):
        raw = '<a href="https://example.com/page?x=1&y=2" title="Example">Link</a>'
        res = sanitize_html(raw, allow_tags=["a"])
        self.assertIn('href="https://example.com/page?x=1&amp;y=2"', res)
        self.assertIn('title="Example"', res)

    def test_single_and_entity_quoted_urls_blocked(self):
        raw1 = "<a href='javascript:alert(1)'>Click 1</a>"
        res1 = sanitize_html(raw1, allow_tags=["a"])
        self.assertNotIn("javascript:", res1)
        self.assertIn("#blocked", res1)

        raw2 = '<a href="vbscript:runBad()">Click 2</a>'
        res2 = sanitize_html(raw2)
        self.assertNotIn("vbscript:", res2)
        self.assertIn("#blocked", res2)

    def test_dangerous_data_uris_blocked(self):
        # SVG data URI with script
        svg_uri = 'data:image/svg+xml;base64,PHN2ZyBvbmxvYWQ9YWxlcnQoMSk+PC9zdmc+'
        raw = f'<a href="{svg_uri}">SVG Link</a>'
        res = sanitize_html(raw, allow_tags=["a"])
        self.assertNotIn("data:image/svg+xml", res)
        self.assertIn("#blocked", res)

        # HTML data URI
        html_uri = 'data:text/html;base64,PHNjcmlwdD5hbGVydCgxKTwvc2NyaXB0Pg=='
        raw2 = f'<a href="{html_uri}">HTML Link</a>'
        res2 = sanitize_html(raw2, allow_tags=["a"])
        self.assertNotIn("data:text/html", res2)
        self.assertIn("#blocked", res2)

    def test_safe_image_data_uri_allowed(self):
        png_uri = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAUAAAAFCAYAAACNbyblAAAAHElEQVQI12P4//8/w38GIAXDIBKE0DHxgljNBAAO9TXL0Y4OHwAAAABJRU5ErkJggg=='
        raw = f'<a href="{png_uri}">PNG Link</a>'
        res = sanitize_html(raw, allow_tags=["a"])
        self.assertIn(png_uri, res)
        self.assertIn("PNG Link", res)



class TestHtmlSanitizerQuotePreservation(unittest.TestCase):
    """Verify that quote entities in content are not globally mutilated."""

    def test_plain_text_quotes_preserved(self):
        raw = 'Here is some "quoted" text and a <b>bold "tag"</b>'
        res = sanitize_html(raw, allow_tags=["b"])
        # Inside bold tag, content is preserved
        self.assertIn("<b>", res)
        self.assertIn("</b>", res)
        self.assertIn("bold", res)
        self.assertIn("quoted", res)

    def test_safe_attribute_quotes_properly_formatted(self):
        raw = '<div class="btn btn-primary" id="main-btn" style="color: red;">Button</div>'
        res = sanitize_html(raw, allow_tags=["div"])
        self.assertIn('class="btn btn-primary"', res)
        self.assertIn('id="main-btn"', res)
        self.assertIn('style="color: red;"', res)

    def test_void_elements_restricted_to_allow_tags(self):
        raw = '<b>Hello</b><br><img src="http://evil.com/x.png"><meta http-equiv="refresh">'
        res = sanitize_html(raw, allow_tags=["b"])
        self.assertIn("<b>Hello</b>", res)
        self.assertNotIn("<br>", res)
        self.assertNotIn("<img", res)
        self.assertNotIn("<meta", res)
        self.assertIn("&lt;br&gt;", res)
        self.assertIn("&lt;img", res)
