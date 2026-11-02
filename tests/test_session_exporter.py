"""tests/test_session_exporter.py — Unit tests for headless SessionExportService [REW-13].

ANTI-FRAGILITY / REGRESSION GUARD (per KNOWLEDGE.md §12):
Covers:
1. render_html: renders valid HTML, includes title, timestamps, tags, and escapes HTML characters.
2. render_markdown: renders hierarchical markdown, user/assistant/episodic/vault sections.
3. render_json: serializes structured JSON with 'exported_at', 'version', and 'sessions'.
4. render_single_entry_markdown: formats individual message or episodic items.
5. export_to_file: verifies filesystem writes with UTF-8 encoding.
6. SessionExportService: delegates properly to all static methods and factory functions.
"""
from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime, timezone

from services.session_exporter import (
    SessionExportService,
    export_to_file,
    get_session_exporter,
    render_html,
    render_json,
    render_markdown,
    render_single_entry_markdown,
)


class TestSessionExporterHeadless(unittest.TestCase):
    """REGRESSION GUARD: Test headless session formatting and export."""

    def setUp(self) -> None:
        self.test_dir = tempfile.mkdtemp(prefix="export_test_")
        self.sample_data = [
            {
                "section": "Session 2026-11-03",
                "items": [
                    {
                        "type": "message",
                        "role": "user",
                        "timestamp": "2026-11-03 10:00:00",
                        "content": "Hello <script>alert('xss')</script> & world!",
                        "tags": ["greetings"],
                    },
                    {
                        "type": "message",
                        "role": "assistant",
                        "timestamp": "2026-11-03 10:00:05",
                        "content": "Greetings Jacques! All systems online.",
                        "tags": ["status"],
                    },
                    {
                        "type": "episodic",
                        "timestamp": "2026-11-03 10:00:10",
                        "summary": "Verified headless export architecture.",
                        "importance": 8,
                        "tags": ["architecture", "review"],
                    },
                    {
                        "type": "vault",
                        "content": "Core memory: Zero-trust engineering invariants.",
                    },
                ],
            }
        ]

    def tearDown(self) -> None:
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_render_html_escaping_and_badges(self) -> None:
        fixed_dt = datetime(2026, 11, 3, 10, 0, 0, tzinfo=timezone.utc)
        out = render_html(self.sample_data, title="Custom Export", exported_at=fixed_dt)
        self.assertIn("<title>Custom Export</title>", out)
        self.assertIn("Exported on 2026-11-03 10:00:00", out)
        # HTML escaping check
        self.assertNotIn("<script>", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertIn("&amp; world!", out)
        # Type and role check
        self.assertIn("USER", out)
        self.assertIn("ASSISTANT", out)
        self.assertIn("Episodic — 2026-11-03 10:00:10 | Importance: 8/10", out)
        self.assertIn("Memory Vault Entry", out)
        self.assertIn("architecture", out)

    def test_render_markdown_structure(self) -> None:
        fixed_dt = datetime(2026, 11, 3, 10, 0, 0, tzinfo=timezone.utc)
        out = render_markdown(self.sample_data, title="Sprint Review", exported_at=fixed_dt)
        self.assertTrue(out.startswith("# Sprint Review"))
        self.assertIn("## Session 2026-11-03", out)
        self.assertIn("### 👤 USER — 2026-11-03 10:00:00", out)
        self.assertIn("### 🤖 ASSISTANT — 2026-11-03 10:00:05", out)
        self.assertIn("### 📓 Episodic Summary — 2026-11-03 10:00:10", out)
        self.assertIn("- **Importance:** 8/10", out)
        self.assertIn("- **Tags:** architecture, review", out)
        self.assertIn("### 📦 Memory Vault Entry", out)

    def test_render_json_schema(self) -> None:
        fixed_dt = datetime(2026, 11, 3, 10, 0, 0, tzinfo=timezone.utc)
        json_str = render_json(self.sample_data, exported_at=fixed_dt)
        parsed = json.loads(json_str)
        self.assertEqual(parsed.get("version"), "1.0")
        self.assertEqual(parsed.get("exported_at"), fixed_dt.isoformat())
        self.assertEqual(len(parsed.get("sessions", [])), 1)
        self.assertEqual(parsed["sessions"][0]["section"], "Session 2026-11-03")

    def test_render_single_entry_markdown(self) -> None:
        item = {
            "type": "episodic",
            "ts": "2026-11-03 10:00:10",
            "summary": "Focus item for review.",
            "importance": 9,
            "tags": ["critical", "p0"],
        }
        out = render_single_entry_markdown(item)
        self.assertIn("# Episodic Summary", out)
        self.assertIn("- **Time:** 2026-11-03 10:00:10", out)
        self.assertIn("- **Importance:** 9/10", out)
        self.assertIn("- **Tags:** critical, p0", out)
        self.assertIn("Focus item for review.", out)

    def test_export_to_file(self) -> None:
        dest = os.path.join(self.test_dir, "export.md")
        content = "# Exported Content\nUTF-8 test: 🚀"
        export_to_file(content, dest)
        self.assertTrue(os.path.exists(dest))
        with open(dest, "r", encoding="utf-8") as f:
            read_back = f.read()
        self.assertEqual(read_back, content)

    def test_session_export_service_and_factory(self) -> None:
        svc = get_session_exporter()
        self.assertIsInstance(svc, SessionExportService)
        html_out = svc.render_html(self.sample_data)
        self.assertIn("<!DOCTYPE html>", html_out)
        md_out = svc.render_markdown(self.sample_data)
        self.assertIn("# Chat History Export", md_out)
        json_out = svc.render_json(self.sample_data)
        self.assertIn('"version": "1.0"', json_out)


if __name__ == "__main__":
    unittest.main()
