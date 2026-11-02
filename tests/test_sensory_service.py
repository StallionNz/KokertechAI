"""tests/test_sensory_service.py — Unit tests for SensoryService handle pooling.

Validates:
- [ENH-21] Lazy instantiation and pooling of mss.MSS handle across captures.
- Thread-safe acquisition of mss handle under internal lock.
- Clean handle teardown and reset via _reset_sct(), clear_cache(), and close().
- Auto-reset of pooled handle on ScreenShotError or capture failures.
"""

from __future__ import annotations

import threading
import unittest
from unittest.mock import MagicMock, patch

from services.sensory_service import SensoryService


class TestSensoryServicePooling(unittest.TestCase):
    """Unit tests for SensoryService MSS handle pooling."""

    def setUp(self) -> None:
        self.svc = SensoryService()

    def tearDown(self) -> None:
        self.svc.close()

    def test_initial_state_sct_is_none(self) -> None:
        """Verify SensoryService initializes with no active mss handle."""
        self.assertIsNone(self.svc._sct)

    def test_get_sct_lazy_instantiation_and_reuse(self) -> None:
        """Verify _get_sct creates an mss instance and reuses it on subsequent calls."""
        mock_mss_cls = MagicMock()
        mock_instance = MagicMock()
        mock_instance.__enter__.return_value = mock_instance
        mock_mss_cls.MSS.return_value = mock_instance

        with patch.dict("sys.modules", {"mss": mock_mss_cls}):
            sct1 = self.svc._get_sct()
            sct2 = self.svc._get_sct()

            self.assertIs(sct1, mock_instance)
            self.assertIs(sct2, mock_instance)
            mock_mss_cls.MSS.assert_called_once()

    def test_reset_sct_closes_and_clears_handle(self) -> None:
        """Verify _reset_sct closes existing instance and sets _sct to None."""
        mock_instance = MagicMock()
        self.svc._sct = mock_instance

        self.svc._reset_sct()

        mock_instance.close.assert_called_once()
        self.assertIsNone(self.svc._sct)

    def test_reset_sct_handles_close_exception_gracefully(self) -> None:
        """Verify _reset_sct swallows OSError or RuntimeError during close."""
        mock_instance = MagicMock()
        mock_instance.close.side_effect = OSError("GDI DC error")
        self.svc._sct = mock_instance

        self.svc._reset_sct()
        self.assertIsNone(self.svc._sct)

    def test_clear_cache_and_close_reset_sct(self) -> None:
        """Verify clear_cache and close release pooled mss handle."""
        mock_instance = MagicMock()
        self.svc._sct = mock_instance

        self.svc.clear_cache()
        mock_instance.close.assert_called_once()
        self.assertIsNone(self.svc._sct)

        mock_instance2 = MagicMock()
        self.svc._sct = mock_instance2
        self.svc.close()
        mock_instance2.close.assert_called_once()
        self.assertIsNone(self.svc._sct)

    def test_thread_safe_get_sct(self) -> None:
        """Verify concurrent calls to _get_sct in separate threads return identical instance."""
        mock_mss_cls = MagicMock()
        mock_instance = MagicMock()
        mock_instance.__enter__.return_value = mock_instance
        mock_mss_cls.MSS.return_value = mock_instance

        results = []

        def worker():
            with patch.dict("sys.modules", {"mss": mock_mss_cls}):
                sct = self.svc._get_sct()
                results.append(sct)

        threads = [threading.Thread(target=worker) for _ in range(10)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(results), 10)
        for sct in results:
            self.assertIs(sct, mock_instance)
        mock_mss_cls.MSS.assert_called_once()

    def test_capture_framebuffer_resets_sct_on_screenshot_error(self) -> None:
        """Verify capture_framebuffer invokes _reset_sct on ScreenShotError."""
        mock_sct = MagicMock()
        mock_sct.monitors = [{"left": 0, "top": 0, "width": 1920, "height": 1080}]

        from mss.exception import ScreenShotError

        mock_sct.grab.side_effect = ScreenShotError("BitBlt failed")
        self.svc._sct = mock_sct

        with patch.object(self.svc, "_resolve_active_window_bounds", return_value=(None, "")):
            # Capture with synthetic fallback allowed so it returns synthetic frame after mss fails
            frame = self.svc.capture_framebuffer(allow_synthetic_fallback=True)

        self.assertIsNotNone(frame)
        # Verify handle was closed and reset
        mock_sct.close.assert_called_once()
        self.assertIsNone(self.svc._sct)


if __name__ == "__main__":
    unittest.main()
