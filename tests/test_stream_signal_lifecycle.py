"""
tests/test_stream_signal_lifecycle.py — Sprint 9 regression guard.

ANTI-FRAGILITY / REGRESSION GUARD:
Guards against the bug where `_on_stream_token()` repeatedly re-connected
`self.worker.log_signal.connect(self._update_progress_step)` on every token chunk,
multiplying slot invocations per response.
"""
import unittest
from unittest.mock import MagicMock
from PyQt6.QtCore import QObject, pyqtSignal


class DummySignal(QObject):
    signal = pyqtSignal(str)


class TestStreamSignalLifecycle(unittest.TestCase):
    def test_stream_token_does_not_reconnect_log_signal(self):
        from app_lifecycle import AppLifecycleMixin

        # Create dummy host implementing the minimum AppLifecycleMixin interface
        host = AppLifecycleMixin()
        host._raw_stream_buffer = ""
        host.thinking_display = MagicMock()
        host._stream_token_count = 0
        host._gen_token_count = 0
        host._gen_first_token_time = None
        host._gen_last_token_time = None
        host._update_progress_step = MagicMock()

        # Mock worker with pyqtSignal-like mock
        worker = MagicMock()
        host.worker = worker

        # Simulate 10 streamed tokens
        for i in range(10):
            host._on_stream_token(f"word{i} ")

        # worker.log_signal.connect must NOT be called inside _on_stream_token
        self.assertEqual(worker.log_signal.connect.call_count, 0)
        self.assertEqual(host._stream_token_count, 10)
        self.assertIn("word0 word1", host._raw_stream_buffer)


if __name__ == "__main__":
    unittest.main()
