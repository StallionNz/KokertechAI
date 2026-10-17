"""
tests/test_omnibar.py — Unit Tests for Spotlight Omnibar & Universal Command Palette.

Tests:
- Fuzzy matching scoring across queries, titles, descriptions, and keywords.
- OmniAction registration and retrieval.
- Palette mode detection and mode badge indicator styling.
- Action list filtering and ranking.
- Action execution (tab switching, setting toggling, executive scripts).
- Signal emissions (tab_switch_requested, action_triggered, setting_toggled).
- Key navigation (Arrow Up/Down, Enter, Escape).
"""

import sys
import unittest
from unittest.mock import MagicMock
from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtWidgets import QApplication, QWidget

from config import CONFIG
from tabs.mini_hud import MiniHudDialog, OmniAction, fuzzy_score, score_action

app = QApplication.instance()
if app is None:
    app = QApplication(sys.argv)


class TestFuzzyMatching(unittest.TestCase):
    """Test suite for fuzzy matching algorithms."""

    def test_fuzzy_score_exact(self):
        self.assertEqual(fuzzy_score("chat", "chat"), 1.0)
        self.assertEqual(fuzzy_score("", "anything"), 1.0)

    def test_fuzzy_score_prefix(self):
        score = fuzzy_score("set", "settings")
        self.assertGreaterEqual(score, 0.90)

    def test_fuzzy_score_word_boundary(self):
        score = fuzzy_score("graph", "Neural Graph Visualization")
        self.assertGreaterEqual(score, 0.85)

    def test_fuzzy_score_subsequence(self):
        score = fuzzy_score("fts", "Full Text Search")
        self.assertGreater(score, 0.0)

    def test_fuzzy_score_no_match(self):
        score = fuzzy_score("xyz", "Neural Graph")
        self.assertEqual(score, 0.0)

    def test_score_action_keyword_boost(self):
        action = OmniAction(
            id="tab:neural_graph",
            category="Tab",
            title="Go to Neural Graph",
            description="Knowledge nodes",
            keywords=["graphrag", "network"],
        )
        score_title = score_action("neural", action)
        score_kw = score_action("graphrag", action)
        self.assertGreater(score_title, 0.8)
        self.assertGreater(score_kw, 0.8)
        self.assertEqual(score_action("nomatch", action), 0.0)


class TestOmniRegistryAndActions(unittest.TestCase):
    """Test suite for OmniAction registry, tab navigation, and toggles."""

    def setUp(self):
        self.mock_parent = QWidget()
        self.mock_parent._switch_to_tab_by_name = MagicMock()
        self.mock_parent._toggle_inspector_drawer = MagicMock()
        self.dialog = MiniHudDialog(parent=self.mock_parent)

    def tearDown(self):
        self.dialog.close()
        self.mock_parent.deleteLater()
        self.dialog.deleteLater()

    def test_initial_registry_populated(self):
        actions = self.dialog.get_actions()
        self.assertGreater(len(actions), 25)
        categories = {a.category for a in actions}
        self.assertIn("Tab", categories)
        self.assertIn("Action", categories)
        self.assertIn("Setting", categories)

    def test_register_custom_action(self):
        custom = OmniAction(
            id="test:custom",
            category="Action",
            title="Custom Test Action",
            description="Performs test operation",
            keywords=["custom", "unit"],
        )
        self.dialog.register_action(custom)
        matches = self.dialog.search_actions("custom")
        self.assertTrue(any(a.id == "test:custom" for a, _ in matches))

    def test_detect_mode_palette(self):
        self.assertEqual(self.dialog._detect_mode(">"), MiniHudDialog.MODE_PALETTE)
        self.assertEqual(self.dialog._detect_mode(">settings"), MiniHudDialog.MODE_PALETTE)
        self.assertEqual(self.dialog._detect_mode("> run tests"), MiniHudDialog.MODE_PALETTE)

    def test_mode_indicator_palette(self):
        self.dialog.input_edit.setText(">")
        self.assertIn("Omnibar", self.dialog.mode_badge.text())
        self.assertFalse(self.dialog.action_list.isHidden())
        self.assertTrue(self.dialog.output_view.isHidden())

    def test_action_list_filtering(self):
        self.dialog.input_edit.setText(">settings")
        count = self.dialog.action_list.count()
        self.assertGreater(count, 0)
        top_item = self.dialog.action_list.item(0)
        self.assertIn("Settings", top_item.text())

    def test_action_tab_switch_execution(self):
        signal_received = []
        self.dialog.tab_switch_requested.connect(lambda t: signal_received.append(t))

        # Search and find Neural Graph tab
        matches = self.dialog.search_actions("neural graph")
        self.assertTrue(len(matches) > 0)
        action, _ = matches[0]
        self.dialog.register_action(action)

        # Trigger execution directly
        action.callback()
        self.mock_parent._switch_to_tab_by_name.assert_called_with("🕸️ Neural Graph")
        self.assertIn("🕸️ Neural Graph", signal_received)

    def test_action_toggle_setting_execution(self):
        signal_received = []
        self.dialog.setting_toggled.connect(lambda k, v: signal_received.append((k, v)))

        initial = bool(CONFIG.get("mock_mode", False))
        self.dialog._execute_toggle_setting("mock_mode", "Toggle Mock Mode")
        self.assertEqual(CONFIG.get("mock_mode"), not initial)
        self.assertEqual(len(signal_received), 1)
        self.assertEqual(signal_received[0], ("mock_mode", not initial))

        # Revert back
        self.dialog._execute_toggle_setting("mock_mode", "Toggle Mock Mode")
        self.assertEqual(CONFIG.get("mock_mode"), initial)

    def test_key_navigation_arrows_and_enter(self):
        self.dialog.input_edit.setText(">")
        self.dialog._update_action_list("")
        self.assertGreater(self.dialog.action_list.count(), 1)
        self.dialog.action_list.setCurrentRow(0)

        # Down arrow
        down_event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier)
        handled = self.dialog.eventFilter(self.dialog.input_edit, down_event)
        self.assertTrue(handled)
        self.assertEqual(self.dialog.action_list.currentRow(), 1)

        # Up arrow
        up_event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Up, Qt.KeyboardModifier.NoModifier)
        handled = self.dialog.eventFilter(self.dialog.input_edit, up_event)
        self.assertTrue(handled)
        self.assertEqual(self.dialog.action_list.currentRow(), 0)

        # Enter key triggers action
        executed_action_ids = []
        self.dialog.action_triggered.connect(lambda aid: executed_action_ids.append(aid))
        enter_event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Return, Qt.KeyboardModifier.NoModifier)
        handled = self.dialog.eventFilter(self.dialog.input_edit, enter_event)
        self.assertTrue(handled)
        self.assertEqual(len(executed_action_ids), 1)

    def test_set_palette_mode(self):
        self.dialog.set_palette_mode()
        self.assertEqual(self.dialog.input_edit.text(), ">")
        self.assertTrue(self.dialog.action_list.isVisible())
