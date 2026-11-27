"""tests/test_window_geometry_e2e.py — Regression tests for window geometry save/restore lifecycle."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from PyQt6.QtWidgets import QMainWindow

import app_lifecycle
import app_ui
import config


class _GeometryHarnessWindow(QMainWindow, app_lifecycle.AppLifecycleMixin, app_ui.AppUIMixin):
    """Minimal QMainWindow mixing AppLifecycleMixin and AppUIMixin for geometry tests."""

    def __init__(self):
        super().__init__()
        self._shutting_down = False
        self._applied_default = False

    def _apply_default_window_geometry(self):
        self._applied_default = True
        self.resize(1024, 700)


@pytest.mark.usefixtures("qapp")
class TestWindowGeometryE2E:
    """Roundtrip persistence and resilience checks for window geometry helpers."""

    def test_save_and_restore_geometry_roundtrip(self, tmp_path):
        settings_file = tmp_path / "app_settings.json"
        with patch.object(config, "SETTINGS_PATH", str(settings_file)), \
             patch("config.save_settings") as mock_save:
            win1 = _GeometryHarnessWindow()
            # Keep dimensions within Qt's 800x600 offscreen screen bounds so
            # restoreGeometry() roundtrips exact width/height in headless CI.
            win1.setGeometry(40, 30, 640, 480)
            win1._save_window_geometry()

            assert mock_save.called
            saved_geom = app_lifecycle.CONFIG.get("_window_geometry")
            assert isinstance(saved_geom, str) and len(saved_geom) > 0

            win2 = _GeometryHarnessWindow()
            win2._restore_window_geometry()
            assert win2.width() == 640
            assert win2.height() == 480
            assert not win2._applied_default
            win1.deleteLater()
            win2.deleteLater()

    def test_restore_falls_back_to_default_when_no_saved_geometry(self):
        with patch.dict(app_ui.CONFIG, {"_window_geometry": None, "_window_maximized": False}):
            win = _GeometryHarnessWindow()
            win._restore_window_geometry()
            assert win._applied_default is True

    def test_restore_ignores_corrupt_base64_geometry(self):
        with patch.dict(app_ui.CONFIG, {"_window_geometry": "!!!not-valid-base64!!!", "_window_maximized": False}):
            win = _GeometryHarnessWindow()
            win._restore_window_geometry()
            assert isinstance(win.width(), int)

    def test_schedule_geometry_save_respects_shutting_down(self):
        win = _GeometryHarnessWindow()
        win._shutting_down = True
        win._schedule_geometry_save()
        assert getattr(win, "_geometry_save_timer", None) is None

        win._shutting_down = False
        win._schedule_geometry_save()
        timer = getattr(win, "_geometry_save_timer", None)
        assert timer is not None
        assert timer.isSingleShot()
        assert timer.isActive()
        timer.stop()
