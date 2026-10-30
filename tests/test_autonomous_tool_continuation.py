"""
test_autonomous_tool_continuation.py — Unit tests for autonomous single-step
tool result continuation in app_lifecycle.py.
"""
import unittest
from unittest.mock import MagicMock, patch

from PyQt6.QtCore import QObject
from PyQt6.QtWidgets import QApplication

from config import CONFIG
from app_lifecycle import AppLifecycleMixin

# Ensure QApplication exists for QObject/QTimer
_app = QApplication.instance() or QApplication([])


class MockApp(QObject, AppLifecycleMixin):
    """Host simulating AppLifecycleMixin dependencies."""

    def __init__(self):
        super().__init__()
        self.chat_display = MagicMock()
        self.thinking_display = MagicMock()
        self.btn_send = MagicMock()
        self.chk_desire_engine = MagicMock()
        self.chk_desire_engine.isChecked.return_value = False
        self.controller = MagicMock()
        self.last_user_text = "What is the system disk status?"
        self.logs = []
        self._shutting_down = False
        self._active_keepalive = None
        self._in_tool_continuation = False
        self.worker = None

    def log_to_audit(self, msg: str):
        self.logs.append(msg)

    def _on_stream_token(self, token: str):
        pass

    def _append_assistant_message(self, *args, **kwargs):
        pass

    def _hide_typing_indicator(self):
        pass

    def _hide_progress_panel(self):
        pass


class TestAutonomousToolContinuation(unittest.TestCase):

    def test_continuation_skipped_when_config_disabled(self):
        """When autonomous_tool_continuation is False, handle_ai_response does not trigger continuation."""
        app = MockApp()
        ai_data = {
            "final": "Executing command now.",
            "command": {"action": "SYSTEM_STATUS"},
        }

        with patch.dict(CONFIG, {"autonomous_tool_continuation": False, "tts_enabled": False}, clear=False), \
             patch("kokertech_bridge.handle_ai_intent", return_value="Disk: 120GB free"), \
             patch.object(app, "_trigger_tool_continuation") as mock_cont, \
             patch.object(app, "_schedule_chat_history_save"):
            app.handle_ai_response(ai_data)
            mock_cont.assert_not_called()

    def test_continuation_triggered_when_config_enabled(self):
        """When autonomous_tool_continuation is True, handle_ai_response triggers continuation."""
        app = MockApp()
        ai_data = {
            "final": "Executing command now.",
            "command": {"action": "SYSTEM_STATUS"},
        }

        with patch.dict(CONFIG, {"autonomous_tool_continuation": True, "tts_enabled": False}, clear=False), \
             patch("kokertech_bridge.handle_ai_intent", return_value="Disk: 120GB free"), \
             patch.object(app, "_trigger_tool_continuation") as mock_cont, \
             patch.object(app, "_schedule_chat_history_save"):
            app.handle_ai_response(ai_data)
            mock_cont.assert_called_once_with("SYSTEM_STATUS", "Disk: 120GB free")

    def test_continuation_suppressed_if_already_in_continuation(self):
        """Ensure recursive runaway loops are prevented if _in_tool_continuation is already True."""
        app = MockApp()
        app._in_tool_continuation = True
        ai_data = {
            "final": "Executing second command.",
            "command": {"action": "SYSTEM_STATUS"},
        }

        with patch.dict(CONFIG, {"autonomous_tool_continuation": True, "tts_enabled": False}, clear=False), \
             patch("kokertech_bridge.handle_ai_intent", return_value="Disk: 120GB free"), \
             patch.object(app, "_trigger_tool_continuation") as mock_cont, \
             patch.object(app, "_schedule_chat_history_save"):
            app.handle_ai_response(ai_data)
            mock_cont.assert_not_called()

    def test_trigger_tool_continuation_creates_worker_and_sets_flag(self):
        """_trigger_tool_continuation sets _in_tool_continuation, creates worker with observation prompt."""
        app = MockApp()
        mock_worker = MagicMock()

        with patch("workers.AIWorker", return_value=mock_worker) as mock_worker_cls, \
             patch("keepalive_helper.KeepaliveContext"):
            app._trigger_tool_continuation("LIST_FILES", "file1.py\nfile2.py")

            self.assertTrue(app._in_tool_continuation)
            mock_worker_cls.assert_called_once()
            call_prompt = mock_worker_cls.call_args[0][1]
            self.assertIn("[SYSTEM TOOL OBSERVATION (LIST_FILES)]", call_prompt)
            self.assertIn("file1.py", call_prompt)
            self.assertIn("What is the system disk status?", call_prompt)
            mock_worker.start.assert_called_once()


if __name__ == "__main__":
    unittest.main()
