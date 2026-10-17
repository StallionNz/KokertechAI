"""tests/test_cli_commands.py — Comprehensive unit tests for CLI slash commands."""

import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from cli import commands, session


class TestCLICommandDispatch(unittest.TestCase):
    """Test dispatching mechanics, aliases, and error safety in cli.commands."""

    def setUp(self):
        import io
        from rich.console import Console
        import cli.formatting
        self._orig_fmt_console = cli.formatting.console
        self._orig_cmd_console = commands.console
        buf = io.StringIO()
        fresh = Console(file=buf, highlight=False)
        cli.formatting.console = fresh
        commands.console = fresh

        self.context = {
            "chat_history": [],
            "running": True,
            "session_name": "test_session",
            "model": "test-model",
            "persona": "default",
        }
        self.temp_dir = tempfile.mkdtemp(prefix="koker_cli_test_")
        self.sessions_patcher = patch.object(session, "SESSIONS_DIR", self.temp_dir)
        self.sessions_patcher.start()
        session._ensure_dirs()

    def tearDown(self):
        import cli.formatting
        cli.formatting.console = self._orig_fmt_console
        commands.console = self._orig_cmd_console
        self.sessions_patcher.stop()
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_non_slash_input_returns_false(self):
        """Plain user messages should return False to allow AI inference."""
        res = commands.dispatch("Hello there, how are you?", self.context)
        self.assertFalse(res)

    def test_unknown_command_returns_true(self):
        """Unknown commands should return True to skip AI processing without crashing."""
        with patch("cli.commands.print_system") as mock_print:
            res = commands.dispatch("/nonexistent_command_xyz", self.context)
            self.assertTrue(res)
            mock_print.assert_called_once()
            self.assertIn("Unknown command", mock_print.call_args[0][0])

    def test_rag_syntax_trigger(self):
        """Special <<RAG:query>> syntax should be detected."""
        with patch("cli.commands.print_system"):
            res = commands.dispatch("<<RAG:what is KokertechAI?>>", self.context)
            self.assertFalse(res)
            self.assertIn("pending_input", self.context)
            self.assertEqual(self.context["pending_input"], "<<RAG:what is KokertechAI?>>")

    def test_alias_resolution(self):
        """Aliases like /c should resolve to /code."""
        with patch.dict(commands._ALIASES, {"/test_alias": "/help"}):
            with patch("cli.commands.print_help") as mock_help:
                res = commands.dispatch("/test_alias", self.context)
                self.assertTrue(res)
                mock_help.assert_called_once()

    def test_command_exception_handling(self):
        """A command throwing an unhandled exception should be caught cleanly by dispatch."""
        def buggy_handler(args, ctx):
            raise ValueError("Simulated handler crash")

        with patch.dict(commands._HANDLERS, {"/buggy": buggy_handler}):
            with patch("cli.commands.print_error") as mock_err:
                res = commands.dispatch("/buggy", self.context)
                self.assertTrue(res)
                mock_err.assert_called_once()
                self.assertIn("Command '/buggy' failed", mock_err.call_args[0][0])


class TestCoreCLICommands(unittest.TestCase):
    """Test execution of core slash commands."""

    def setUp(self):
        import io
        from rich.console import Console
        import cli.formatting
        self._orig_fmt_console = cli.formatting.console
        self._orig_cmd_console = commands.console
        buf = io.StringIO()
        fresh = Console(file=buf, highlight=False)
        cli.formatting.console = fresh
        commands.console = fresh

        self.context = {
            "chat_history": [
                {"role": "user", "content": "hello"},
                {"role": "assistant", "content": "hi"},
            ],
            "running": True,
            "session_name": "test_session",
            "model": "test-model",
            "persona": "default",
        }
        self.temp_dir = tempfile.mkdtemp(prefix="koker_cli_core_")
        self.sessions_patcher = patch.object(session, "SESSIONS_DIR", self.temp_dir)
        self.sessions_patcher.start()
        session._ensure_dirs()

    def tearDown(self):
        import cli.formatting
        cli.formatting.console = self._orig_fmt_console
        commands.console = self._orig_cmd_console
        self.sessions_patcher.stop()
        if os.path.exists(self.temp_dir):
            shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_cmd_help(self):
        """The /help command prints help and keybindings."""
        with patch("cli.commands.print_help") as mock_help:
            with patch("cli.commands.print_keybinding_bar") as mock_kb:
                res = commands.dispatch("/help", self.context)
                self.assertTrue(res)
                mock_help.assert_called_once()
                mock_kb.assert_called_once()

    def test_cmd_clear(self):
        """The /clear command resets active chat history."""
        self.assertEqual(len(self.context["chat_history"]), 2)
        with patch("cli.commands.print_success"):
            res = commands.dispatch("/clear", self.context)
            self.assertTrue(res)
            self.assertEqual(len(self.context["chat_history"]), 0)

    def test_cmd_exit_and_quit(self):
        """The /exit and /quit commands set should_exit=True."""
        res_exit = commands.dispatch("/exit", self.context)
        self.assertTrue(res_exit)
        self.assertTrue(self.context.get("should_exit"))

        self.context["should_exit"] = False
        res_quit = commands.dispatch("/quit", self.context)
        self.assertTrue(res_quit)
        self.assertTrue(self.context.get("should_exit"))

    def test_cmd_save_and_load_session(self):
        """The /save and /load commands serialize and restore sessions."""
        with patch("cli.commands.print_success") as mock_success:
            # Save session
            res_save = commands.dispatch("/save my_snapshot", self.context)
            self.assertTrue(res_save)
            mock_success.assert_called()

            # Clear context
            self.context["chat_history"] = []

            # Load session
            res_load = commands.dispatch("/load my_snapshot", self.context)
            self.assertTrue(res_load)
            self.assertEqual(len(self.context["chat_history"]), 2)

    def test_cmd_sessions_listing(self):
        """The /sessions command lists existing sessions."""
        session.save_session(name="Session_Alpha", chat_history=[])
        session.save_session(name="Session_Beta", chat_history=[])

        with patch("cli.commands.print_sessions") as mock_print_sessions:
            res = commands.dispatch("/sessions", self.context)
            self.assertTrue(res)
            mock_print_sessions.assert_called_once()

    def test_cmd_config(self):
        """The /config command views or sets configuration keys."""
        from config import CONFIG
        CONFIG["test_sample_limit"] = 100

        res = commands.dispatch("/config test_sample_limit", self.context)
        self.assertTrue(res)

        with patch("cli.commands.print_success") as mock_success:
            res = commands.dispatch("/config test_sample_limit 200", self.context)
            self.assertTrue(res)
            mock_success.assert_called()
            self.assertEqual(CONFIG.get("test_sample_limit"), 200)

    def test_cmd_persona(self):
        """The /persona command lists or switches persona."""
        res = commands.dispatch("/persona", self.context)
        self.assertTrue(res)

        from config import CONFIG
        with patch("cli.commands.print_success") as mock_success:
            res = commands.dispatch("/persona Assistant", self.context)
            self.assertTrue(res)
            mock_success.assert_called()
            self.assertEqual(CONFIG.get("active_persona"), "Assistant")

    def test_cmd_stats(self):
        """The /stats command prints session analytics."""
        with patch("cli.commands.print_session_stats") as mock_stats:
            res = commands.dispatch("/stats", self.context)
            self.assertTrue(res)
            mock_stats.assert_called_once()


if __name__ == "__main__":
    unittest.main()
