"""
tests/test_neural_graph_checkbox_scope.py — Sprint 9 regression guard.

ANTI-FRAGILITY / REGRESSION GUARD:
Guards against `_sync_type_checkboxes()` querying `self.findChildren(QCheckBox)`
and mutating unrelated checkboxes across other tabs or dashboard controls.
"""
import unittest
from PyQt6.QtWidgets import QApplication, QWidget, QCheckBox, QVBoxLayout
from tabs.neural_graph_tab import NeuralGraphTabMixin


class DummyDashboard(QWidget, NeuralGraphTabMixin):
    def __init__(self):
        super().__init__()
        layout = QVBoxLayout(self)

        # Unrelated checkbox (e.g. cluster checkbox or settings checkbox)
        self.unrelated_cb = QCheckBox("Unrelated Checkbox", self)
        self.unrelated_cb.setChecked(True)
        layout.addWidget(self.unrelated_cb)

        # Type checkboxes dictionary
        self._type_checkboxes = {
            "concept": QCheckBox("Concept", self),
            "fact": QCheckBox("Fact", self),
        }
        for cb in self._type_checkboxes.values():
            cb.setChecked(True)
            layout.addWidget(cb)

        self._type_visibility = {"concept": True, "fact": True}


class TestNeuralGraphCheckboxScope(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_sync_type_checkboxes_does_not_mutate_unrelated_checkboxes(self):
        widget = DummyDashboard()

        # Collapse all types (sets checked=False)
        widget._sync_type_checkboxes(checked=False)

        # Verify type checkboxes were unchecked
        self.assertFalse(widget._type_checkboxes["concept"].isChecked())
        self.assertFalse(widget._type_checkboxes["fact"].isChecked())

        # CRITICAL INVARIANT: The unrelated checkbox must remain checked!
        self.assertTrue(widget.unrelated_cb.isChecked(), "Unrelated checkbox was mutated by _sync_type_checkboxes!")

        # Show all types (sets checked=True)
        widget.unrelated_cb.setChecked(False)
        widget._sync_type_checkboxes(checked=True)

        self.assertTrue(widget._type_checkboxes["concept"].isChecked())
        self.assertTrue(widget._type_checkboxes["fact"].isChecked())
        # Unrelated checkbox must stay False
        self.assertFalse(widget.unrelated_cb.isChecked())


if __name__ == "__main__":
    unittest.main()
