"""
tests/test_spatial_ui.py — Dedicated Unit Tests for ActivityRailWidget and InspectorDrawerWidget.

Tests:
- ActivityRail: selection, collapse/expand toggle, tab mapping, and badges.
- InspectorDrawer: tab switching, collapse toggle, width changes, and audit logs.
"""

import sys
import unittest
from PyQt6.QtWidgets import QApplication

from tabs.activity_rail import ActivityRailWidget, WORKSPACES
from tabs.inspector_drawer import InspectorDrawerWidget

app = QApplication.instance()
if app is None:
    app = QApplication(sys.argv)


class TestActivityRailWidget(unittest.TestCase):
    """Test suite for ActivityRailWidget."""

    def setUp(self):
        self.rail = ActivityRailWidget()

    def tearDown(self):
        self.rail.deleteLater()

    def test_initial_state(self):
        """Verify initial workspace selection and collapsed width."""
        self.assertEqual(self.rail.current_workspace_index, 0)
        self.assertTrue(self.rail.is_collapsed)
        self.assertEqual(self.rail.width(), 54)
        self.assertEqual(len(self.rail._buttons), len(WORKSPACES))

    def test_workspace_selection_signal(self):
        """Verify selecting a workspace updates index and emits signal."""
        selected_indices = []
        self.rail.workspace_selected.connect(selected_indices.append)

        self.rail.select_workspace(2)
        self.assertEqual(self.rail.current_workspace_index, 2)
        self.assertEqual(selected_indices, [2])

        # Out-of-bounds selection is safely ignored
        self.rail.select_workspace(99)
        self.assertEqual(self.rail.current_workspace_index, 2)

    def test_collapse_toggle(self):
        """Verify toggling collapse state expands to 160px and back."""
        collapse_states = []
        self.rail.collapse_toggled.connect(collapse_states.append)

        self.rail.toggle_collapse()
        self.assertFalse(self.rail.is_collapsed)
        self.assertEqual(self.rail.width(), 160)
        self.assertEqual(collapse_states, [False])

        self.rail.toggle_collapse()
        self.assertTrue(self.rail.is_collapsed)
        self.assertEqual(self.rail.width(), 54)
        self.assertEqual(collapse_states, [False, True])

    def test_select_workspace_for_tab(self):
        """Verify tab name lookup selects the appropriate workspace domain."""
        # 'Settings' belongs to System (index 4)
        idx = self.rail.select_workspace_for_tab("Settings")
        self.assertEqual(idx, 4)
        self.assertEqual(self.rail.current_workspace_index, 4)

        # 'Neural Graph' belongs to Vault (index 1)
        idx = self.rail.select_workspace_for_tab("Neural Graph")
        self.assertEqual(idx, 1)
        self.assertEqual(self.rail.current_workspace_index, 1)

        # 'Workflows' belongs to Ops (index 2)
        idx = self.rail.select_workspace_for_tab("Workflows")
        self.assertEqual(idx, 2)

        # Unknown tab returns None
        self.assertIsNone(self.rail.select_workspace_for_tab("NonExistentTab123"))

    def test_badge_and_workspace_tabs(self):
        """Verify badge setting and tab querying."""
        self.rail.set_badge(1, "3", "#EF4444")
        self.assertEqual(self.rail._buttons[1].badge_text, "3")

        vault_tabs = self.rail.get_workspace_tabs(1)
        self.assertIn("Neural Graph", vault_tabs)
        self.assertIn("Memory", vault_tabs)


class TestInspectorDrawerWidget(unittest.TestCase):
    """Test suite for InspectorDrawerWidget."""

    def setUp(self):
        self.drawer = InspectorDrawerWidget()

    def tearDown(self):
        self.drawer.deleteLater()

    def test_initial_state(self):
        """Verify initial width, stack count, and open state."""
        self.assertFalse(self.drawer.is_collapsed)
        self.assertEqual(self.drawer.width(), 300)
        self.assertEqual(self.drawer.stack.count(), 3)
        self.assertEqual(self.drawer.stack.currentIndex(), 0)

    def test_tab_switching(self):
        """Verify switching tabs updates stack currentIndex."""
        self.drawer.set_current_tab(1)
        self.assertEqual(self.drawer.stack.currentIndex(), 1)

        self.drawer.set_current_tab(2)
        self.assertEqual(self.drawer.stack.currentIndex(), 2)

        # Out-of-bounds tab index is ignored
        self.drawer.set_current_tab(99)
        self.assertEqual(self.drawer.stack.currentIndex(), 2)

    def test_collapse_toggle(self):
        """Verify collapse/expand toggles width and emits visibility_toggled."""
        states = []
        self.drawer.visibility_toggled.connect(states.append)

        self.drawer.toggle_collapse()
        self.assertTrue(self.drawer.is_collapsed)
        self.assertEqual(self.drawer.width(), 0)
        self.assertEqual(states, [False])

        self.drawer.toggle_collapse()
        self.assertFalse(self.drawer.is_collapsed)
        self.assertEqual(self.drawer.width(), 300)
        self.assertEqual(states, [False, True])

    def test_audit_log_append(self):
        """Verify appending text to the audit display."""
        self.drawer.append_audit_log("Test audit message 123")
        self.assertIn("Test audit message 123", self.drawer.audit_display.toPlainText())


if __name__ == "__main__":
    unittest.main()
