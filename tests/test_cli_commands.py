"""tests/test_cli_commands.py — Comprehensive unit tests for CLI slash commands."""

import json
import os
import shutil
import tempfile
import unittest
from unittest.mock import MagicMock, patch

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
            with patch("cli.handlers.system_handlers.print_help") as mock_help:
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
        with patch("cli.handlers.system_handlers.print_help") as mock_help:
            with patch("cli.handlers.system_handlers.print_keybinding_bar") as mock_kb:
                res = commands.dispatch("/help", self.context)
                self.assertTrue(res)
                mock_help.assert_called_once()
                mock_kb.assert_called_once()

    def test_cmd_clear(self):
        """The /clear command resets active chat history."""
        self.assertEqual(len(self.context["chat_history"]), 2)
        with patch("cli.handlers.system_handlers.print_success"):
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
        """The /persona command lists or switches persona.

        personas.json is git-ignored user state, so this provisions its own file
        next to a stand-in commands.py instead of depending on the machine's
        local personas (a clean checkout has none).
        """
        from config import CONFIG
        import cli.commands as _commands

        with tempfile.TemporaryDirectory() as td:
            os.makedirs(os.path.join(td, "cli"), exist_ok=True)
            with open(os.path.join(td, "personas.json"), "w", encoding="utf-8") as f:
                # Same shape as a real personas.json (a list of persona prompts).
                json.dump(["helpful assistant", "writes code"], f)
            with patch.object(_commands, "__file__", os.path.join(td, "cli", "commands.py")):
                res = commands.dispatch("/persona", self.context)
                self.assertTrue(res)

                with patch("cli.commands.print_success") as mock_success:
                    res = commands.dispatch("/persona Assistant", self.context)
                    self.assertTrue(res)
                    mock_success.assert_called()
                    self.assertEqual(CONFIG.get("active_persona"), "Assistant")

    def test_cmd_stats(self):
        """The /stats command prints session analytics."""
        with patch("cli.handlers.system_handlers.print_session_stats") as mock_stats:
            res = commands.dispatch("/stats", self.context)
            self.assertTrue(res)
            mock_stats.assert_called_once()


class TestSprint16CLIPowerTools(unittest.TestCase):
    """Tests for Sprint 16 CLI Power Tools (/mcp and /benchmark)."""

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
            "session_name": "test_power_tools",
            "model": "test-model",
            "persona": "default",
        }

    def tearDown(self):
        import cli.formatting
        cli.formatting.console = self._orig_fmt_console
        commands.console = self._orig_cmd_console

    def test_mcp_list_no_servers(self):
        with patch("mcp_client.get_mcp_client") as mock_client_fn:
            mock_client = mock_client_fn.return_value
            mock_client.servers = {}
            with patch("cli.commands.print_system") as mock_print:
                res = commands.dispatch("/mcp list", self.context)
                self.assertTrue(res)
                mock_print.assert_any_call("No MCP servers configured.")

    def test_mcp_list_with_servers(self):
        with patch("mcp_client.get_mcp_client") as mock_client_fn:
            mock_client = mock_client_fn.return_value
            mock_conn = MagicMock()
            mock_conn.enabled = True
            mock_conn.url = "http://localhost:8000"
            mock_conn.tools = [{"name": "fetch"}]
            mock_conn.check_health.return_value = {"ok": True, "tool_count": 1, "error": None}
            mock_client.servers = {"local_srv": mock_conn}

            with patch("cli.commands.print_system") as mock_print:
                res = commands.dispatch("/mcp list", self.context)
                self.assertTrue(res)
                printed = " ".join(call.args[0] for call in mock_print.call_args_list)
                self.assertIn("local_srv", printed)
                self.assertIn("8000", printed)

    def test_mcp_tools(self):
        with patch("mcp_client.get_mcp_client") as mock_client_fn:
            mock_client = mock_client_fn.return_value
            mock_conn = MagicMock()
            mock_conn.enabled = True
            mock_conn.tools = [{"name": "read_doc", "description": "Read documentation"}]
            mock_client.servers = {"doc_srv": mock_conn}

            with patch("cli.commands.print_system") as mock_print:
                res = commands.dispatch("/mcp tools doc_srv", self.context)
                self.assertTrue(res)
                printed = " ".join(call.args[0] for call in mock_print.call_args_list)
                self.assertIn("read_doc", printed)

    def test_mcp_call(self):
        with patch("mcp_client.get_mcp_client") as mock_client_fn:
            mock_client = mock_client_fn.return_value
            mock_conn = MagicMock()
            mock_conn.call_tool.return_value = {
                "isError": False,
                "content": [{"type": "text", "text": "result text from tool"}],
            }
            mock_client.servers = {"demo": mock_conn}

            with patch("cli.commands.print_success") as mock_success:
                res = commands.dispatch('/mcp call demo tool_x {"query": "hello"}', self.context)
                self.assertTrue(res)
                mock_conn.call_tool.assert_called_once_with("tool_x", {"query": "hello"})
                mock_success.assert_called()

    def test_mcp_discover(self):
        with patch("mcp_client.get_mcp_client") as mock_client_fn:
            mock_client = mock_client_fn.return_value
            mock_client.discover_all.return_value = {"srv_a": 3, "srv_b": 2}

            with patch("cli.commands.print_success") as mock_success:
                res = commands.dispatch("/mcp discover", self.context)
                self.assertTrue(res)
                mock_client.discover_all.assert_called_once()
                mock_client.sync_to_registry.assert_called_once()
                mock_success.assert_called()

    def test_benchmark_command(self):
        with patch("ai_base.get_provider") as mock_provider_fn:
            mock_provider = mock_provider_fn.return_value
            mock_provider.model_file = "test_model.gguf"
            mock_provider.is_loaded = True
            mock_provider.health_check.return_value = {"latency_ms": 25.0}
            mock_provider.chat_completion.return_value = {
                "usage": {"completion_tokens": 16},
                "choices": [{"message": {"content": "1 2 3 4 5 6 7 8 9 10"}}],
            }

            with patch("cli.commands.print_success") as mock_success, \
                 patch("cli.commands.print_system") as mock_system:
                res = commands.dispatch("/benchmark --tokens 16", self.context)
                self.assertTrue(res)
                mock_success.assert_called()
                printed = " ".join(call.args[0] for call in mock_system.call_args_list)
                self.assertIn("tokens/sec", printed)


class TestWebSecurityAndGitCommand(unittest.TestCase):
    """REGRESSION GUARDS for /web SSRF/scheme/consent hardening and /git registration."""

    def setUp(self):
        import io
        from rich.console import Console
        import cli.formatting
        self._orig_fmt_console = cli.formatting.console
        self._orig_cmd_console = commands.console
        fresh = Console(file=io.StringIO(), highlight=False)
        cli.formatting.console = fresh
        commands.console = fresh
        self.context = {
            "chat_history": [],
            "running": True,
            "workspace": ".",
        }

    def tearDown(self):
        import cli.formatting
        cli.formatting.console = self._orig_fmt_console
        commands.console = self._orig_cmd_console

    def test_web_blocked_when_allow_network_tools_disabled(self):
        """ANTI-FRAGILITY: /web refuses outbound fetch when allow_network_tools is False."""
        with patch.dict(
            "config.CONFIG",
            {"allow_network_tools": False, "freeform_mode": False, "mock_mode": False},
            clear=False,
        ), patch("cli.commands.print_error") as mock_err:
            res = commands.dispatch("/web https://example.com", self.context)
            self.assertTrue(res)
            mock_err.assert_called_once()
            self.assertIn("[BLOCKED]", mock_err.call_args[0][0])

    def test_web_blocks_file_redirect_even_with_allow_local_true(self):
        """ANTI-FRAGILITY: 302 -> file:// is rejected unconditionally even when allow_local_web_fetch=True."""
        import urllib.error

        # Case 1: response object returning 302 with Location: file:///etc/passwd
        fake_resp = MagicMock()
        fake_resp.status = 302
        fake_resp.headers = {"Location": "file:///etc/passwd"}
        fake_resp.__enter__.return_value = fake_resp
        fake_resp.__exit__.return_value = False

        with patch.dict(
            "config.CONFIG",
            {"allow_network_tools": True, "allow_local_web_fetch": True, "freeform_mode": False, "mock_mode": False},
            clear=False,
        ), patch("urllib.request.urlopen", return_value=fake_resp), \
             patch("cli.commands.print_error") as mock_err:
            res = commands.dispatch("/web https://example.com/start", self.context)
            self.assertTrue(res)
            self.assertIn("unsupported URL scheme", mock_err.call_args[0][0])

        # Case 2: HTTPError 302 with Location: file:///C:/Windows/win.ini
        http_err = urllib.error.HTTPError(
            url="https://example.com/start",
            code=302,
            msg="Found",
            hdrs={"Location": "file:///C:/Windows/win.ini"},
            fp=None,
        )
        with patch.dict(
            "config.CONFIG",
            {"allow_network_tools": True, "allow_local_web_fetch": True, "freeform_mode": False, "mock_mode": False},
            clear=False,
        ), patch("urllib.request.urlopen", side_effect=http_err), \
             patch("cli.commands.print_error") as mock_err:
            res = commands.dispatch("/web https://example.com/start", self.context)
            self.assertTrue(res)
            self.assertIn("unsupported URL scheme", mock_err.call_args[0][0])

    def test_safe_web_opener_excludes_file_and_ftp_handlers(self):
        """ANTI-FRAGILITY: _build_safe_web_opener permits only http and https schemes."""
        import urllib.request

        opener = commands._build_safe_web_opener()
        self.assertEqual(set(opener.handle_open.keys()), {"http", "https"})
        for h in opener.handlers:
            self.assertNotIsInstance(h, (urllib.request.FileHandler, urllib.request.FTPHandler))

    def test_git_command_registered_and_displays_status(self):
        """ANTI-FRAGILITY: /git is registered and prints branch/staged/unstaged/untracked status."""
        from git_tracker import FileChange, GitStatus

        self.assertIn("/git", commands._HANDLERS)
        fake_status = GitStatus(
            branch="main",
            dirty=True,
            staged=[FileChange(path="a.py", change_type="modified")],
            unstaged=[FileChange(path="b.py", change_type="modified")],
            untracked=["c.txt"],
            ahead=1,
            behind=0,
        )
        with patch("git_tracker.GitTracker") as mock_gt_cls, \
             patch("cli.commands.print_success") as mock_ok, \
             patch("cli.commands.print_system") as mock_sys:
            inst = mock_gt_cls.return_value
            inst.is_git_repo.return_value = True
            inst._get_git_status.return_value = fake_status
            res = commands.dispatch("/git", self.context)
            self.assertTrue(res)
            mock_ok.assert_called_once()
            self.assertIn("main", mock_ok.call_args[0][0])
            printed = " ".join(c.args[0] for c in mock_sys.call_args_list)
            self.assertIn("Staged: 1", printed)
            self.assertIn("Unstaged: 1", printed)
            self.assertIn("Untracked: 1", printed)


if __name__ == "__main__":
    unittest.main()
