"""
tests/test_sprint14_ux_and_cli_graph_extensions.py — Regression & unit tests for Sprint 14 (`F-7`..`F-9`).
"""

import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication


class TestF7OmnibarEscapeInCommandMode(unittest.TestCase):
    """REGRESSION GUARD (F-7): Pressing Escape in Mini-HUD Spotlight Omnibar while in '>' command mode dismisses the popup."""

    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_escape_dismisses_command_palette_popup(self):
        from tabs.mini_hud import MiniHudDialog
        dialog = MiniHudDialog(MagicMock())
        try:
            dialog.set_palette_mode()
            self.assertEqual(dialog.input_edit.text(), ">")
            self.assertFalse(dialog.action_list.isHidden())

            esc_event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Escape, Qt.KeyboardModifier.NoModifier)
            handled = dialog.eventFilter(dialog.input_edit, esc_event)
            self.assertTrue(handled)
            self.assertTrue(dialog.action_list.isHidden())
            self.assertEqual(dialog.input_edit.text(), "")
        finally:
            dialog.close()


class TestF8CanvasRendererBlockMemoization(unittest.TestCase):
    """REGRESSION GUARD (F-8): CanvasBlockRenderer memoizes completed blocks across streaming frames."""

    def test_completed_code_and_think_blocks_cached(self):
        from tabs.canvas_renderer import (
            CanvasBlockRenderer,
            _RENDERED_BLOCK_CACHE,
            clear_rendered_block_cache,
        )
        clear_rendered_block_cache()
        self.assertEqual(len(_RENDERED_BLOCK_CACHE), 0)

        registry1 = {}
        frame1 = "<think>step 1</think>\n```python\nprint(1)\n```\nStreaming tail..."
        html1 = CanvasBlockRenderer.render_assistant_content(frame1, registry1, block_prefix="turn1")
        self.assertGreaterEqual(len(_RENDERED_BLOCK_CACHE), 2)

        registry2 = {}
        frame2 = "<think>step 1</think>\n```python\nprint(1)\n```\nStreaming tail... more tokens"
        with patch("tabs.canvas_renderer.escape_message_html", wraps=__import__("html_sanitizer").escape_message_html) as spy_escape:
            html2 = CanvasBlockRenderer.render_assistant_content(frame2, registry2, block_prefix="turn1")
            # Completed <think> and ```python blocks hit cache, so escape_message_html is only called for surrounding text
            self.assertLessEqual(spy_escape.call_count, 2)
        self.assertIn("print(1)", html1)
        self.assertIn("more tokens", html2)


class TestF9CLIGraphCommand(unittest.TestCase):
    """REGRESSION GUARD (F-9): CLI /graph command displays Knowledge Graph stats and 1-hop entity neighborhood."""

    def test_graph_stats_command(self):
        from cli import commands
        fake_stats = {
            "entity_count": 12,
            "relationship_count": 34,
            "entity_types": {"concept": 8, "module": 4},
            "relationship_types": {"USES": 20, "DEPENDS_ON": 14},
        }
        with patch("memory_vault.get_graph_stats", return_value=fake_stats), \
             patch("cli.commands.print_system") as mock_sys, \
             patch("cli.commands.console.print"):
            res = commands.dispatch("/graph stats", {})
        self.assertTrue(res)
        self.assertTrue(mock_sys.called)
        self.assertIn("12 entities, 34 relationships", mock_sys.call_args[0][0])

    def test_graph_entity_query_command(self):
        from cli import commands
        fake_entities = [{"id": 7, "name": "MemoryVault", "entity_type": "module", "mention_count": 5}]
        fake_rels = [
            {"direction": "outgoing", "relationship_type": "USES", "target_name": "SQLite", "target_entity_id": 8},
            {"direction": "incoming", "relationship_type": "DEPENDS_ON", "source_name": "AutoLinker", "source_entity_id": 9},
        ]
        with patch("vault.graph.search_entities", return_value=fake_entities), \
             patch("vault.graph.get_entity_relationships", return_value=fake_rels), \
             patch("cli.commands.print_system") as mock_sys, \
             patch("cli.commands.console.print") as mock_print:
            res = commands.dispatch("/graph MemoryVault", {})
        self.assertTrue(res)
        self.assertTrue(mock_sys.called)
        printed = " ".join(str(c[0][0]) for c in mock_print.call_args_list)
        self.assertIn("MemoryVault", printed)
        self.assertIn("SQLite", printed)
        self.assertIn("AutoLinker", printed)


if __name__ == "__main__":
    unittest.main()
