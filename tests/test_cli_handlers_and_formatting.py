"""Tests for CLI Rich markup safety, SafeConsole recovery, and audit/system handlers."""

import io
import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

import cli.formatting
from cli.handlers.audit_handlers import cmd_audit, cmd_scan
from cli.handlers.system_handlers import (
    cmd_changelog,
    cmd_clear,
    cmd_exit,
    cmd_health,
    cmd_help,
    cmd_reset,
    cmd_stats,
    cmd_system,
    cmd_vram,
)


class TestCLIFormattingMarkupSafety(unittest.TestCase):
    """Ensure dynamic strings containing Rich-like brackets render literally without MarkupError."""

    def setUp(self):
        self._orig_console = cli.formatting.console
        self.buf = io.StringIO()
        cli.formatting.console = cli.formatting.SafeConsole(
            file=self.buf,
            theme=cli.formatting._PRESET_THEMES["dark"],
            highlight=False,
        )

    def tearDown(self):
        cli.formatting.console = self._orig_console

    def test_print_system_escapes_unmatched_brackets_by_default(self):
        cli.formatting.print_system("Progress [1/2] status [/unmatched] [bold]literal[/bold]")
        rendered = self.buf.getvalue()
        self.assertIn("[1/2]", rendered)
        self.assertIn("[/unmatched]", rendered)
        self.assertIn("[bold]literal[/bold]", rendered)

    def test_print_system_opt_in_markup(self):
        cli.formatting.print_system("[bold]Styled[/bold]", markup=True)
        rendered = self.buf.getvalue()
        self.assertIn("Styled", rendered)
        self.assertNotIn("[bold]", rendered)

    def test_print_error_escapes_brackets(self):
        cli.formatting.print_error("Usage: /tab [list|switch <N>] [/bad]")
        rendered = self.buf.getvalue()
        self.assertIn("ERROR:", rendered)
        self.assertIn("[list|switch <N>]", rendered)
        self.assertIn("[/bad]", rendered)

    def test_print_success_escapes_brackets(self):
        cli.formatting.print_success("Saved snapshot [alpha] [/unclosed]")
        rendered = self.buf.getvalue()
        self.assertIn("Saved snapshot [alpha] [/unclosed]", rendered)

    def test_print_user_escapes_brackets(self):
        cli.formatting.print_user("Fix array[0] and [/broken]", turn_num=3)
        rendered = self.buf.getvalue()
        self.assertIn("You:", rendered)
        self.assertIn("3", rendered)
        self.assertIn("array[0]", rendered)
        self.assertIn("[/broken]", rendered)


class TestSafeConsoleClosedFdRecovery(unittest.TestCase):
    """Verify SafeConsole and _ensure_live_console survive closed stream descriptors."""

    def setUp(self):
        self._orig_console = cli.formatting.console

    def tearDown(self):
        cli.formatting.console = self._orig_console

    def test_safe_console_survives_closed_stream_on_write_buffer(self):
        buf = io.StringIO()
        sc = cli.formatting.SafeConsole(
            file=buf,
            theme=cli.formatting._PRESET_THEMES["dark"],
            highlight=False,
        )
        buf.close()
        sc.print("survives closed stream")
        self.assertIs(sc.file, buf)

    def test_ensure_live_console_recreates_when_file_closed(self):
        closed_buf = io.StringIO()
        closed_buf.close()
        cli.formatting.console = cli.formatting.SafeConsole(
            file=closed_buf,
            theme=cli.formatting._PRESET_THEMES["dark"],
            highlight=False,
        )
        live = cli.formatting._ensure_live_console()
        self.assertIsNotNone(live)
        self.assertFalse(getattr(live.file, "closed", False))


class TestAuditHandlers(unittest.TestCase):
    """Unit tests for /audit and /scan handlers in cli.handlers.audit_handlers."""

    def test_cmd_audit_no_ai_response(self):
        ctx = {"chat_history": [{"role": "user", "content": "hi"}]}
        with patch("cli.handlers.audit_handlers.print_error") as mock_err:
            res = cmd_audit("", ctx)
        self.assertTrue(res)
        mock_err.assert_called_once_with("No AI response to audit.")

    def test_cmd_audit_stores_last_audit_report(self):
        report = {"verdict": "PASS", "score": 95}
        ctx = {
            "chat_history": [
                {"role": "user", "content": "q"},
                {"role": "assistant", "content": "a"},
            ]
        }
        with patch("cognitive_auditor.audit_interaction", return_value=report) as mock_audit:
            with patch("cli.handlers.audit_handlers.print_audit_report") as mock_print:
                res = cmd_audit("", ctx)
        self.assertTrue(res)
        mock_audit.assert_called_once_with("q", "a")
        mock_print.assert_called_once_with(report)
        self.assertEqual(ctx.get("last_audit_report"), report)

    def test_cmd_audit_exception_handled(self):
        ctx = {
            "chat_history": [
                {"role": "user", "content": "q"},
                {"role": "assistant", "content": "a"},
            ]
        }
        with patch("cognitive_auditor.audit_interaction", side_effect=RuntimeError("auditor boom")):
            with patch("cli.handlers.audit_handlers.print_error") as mock_err:
                res = cmd_audit("", ctx)
        self.assertTrue(res)
        mock_err.assert_called_once()
        self.assertIn("Audit failed: auditor boom", mock_err.call_args[0][0])

    def test_cmd_scan_outside_workspace_blocked(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            ctx = {"workspace": tmp_dir}
            with patch("cli.handlers.audit_handlers.print_error") as mock_err:
                res = cmd_scan("../outside", ctx)
        self.assertTrue(res)
        mock_err.assert_called_once()
        self.assertIn("outside workspace", mock_err.call_args[0][0])
        self.assertNotIn("pending_input", ctx)

    def test_cmd_scan_missing_path(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            ctx = {"workspace": tmp_dir}
            with patch("cli.handlers.audit_handlers.print_error") as mock_err:
                res = cmd_scan("missing_file.txt", ctx)
        self.assertTrue(res)
        mock_err.assert_called_once()
        self.assertIn("Path not found", mock_err.call_args[0][0])

    def test_cmd_scan_single_file_and_directory(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            sample_path = os.path.join(tmp_dir, "sample.txt")
            with open(sample_path, "w", encoding="utf-8") as f:
                f.write("hello")
            sub_dir = os.path.join(tmp_dir, "subdir")
            os.makedirs(sub_dir, exist_ok=True)
            with open(os.path.join(sub_dir, "nested.py"), "w", encoding="utf-8") as f:
                f.write("x = 1\n")
            with open(os.path.join(tmp_dir, ".hidden"), "w", encoding="utf-8") as f:
                f.write("secret")
            cache_dir = os.path.join(tmp_dir, "__pycache__")
            os.makedirs(cache_dir, exist_ok=True)
            with open(os.path.join(cache_dir, "x.pyc"), "wb") as f:
                f.write(b"\x00")

            file_ctx = {"workspace": tmp_dir}
            with patch("cli.handlers.audit_handlers.print_tree") as mock_tree:
                res_file = cmd_scan("sample.txt", file_ctx)
            self.assertFalse(res_file)
            mock_tree.assert_called_once()
            self.assertIn("5 bytes", file_ctx["pending_input"])

            dir_ctx = {"workspace": tmp_dir}
            with patch("cli.handlers.audit_handlers.print_tree") as mock_tree:
                res_dir = cmd_scan("", dir_ctx)
            self.assertFalse(res_dir)
            mock_tree.assert_called_once()
            pending = dir_ctx["pending_input"]
            self.assertIn("sample.txt", pending)
            self.assertIn("subdir/", pending)
            self.assertNotIn(".hidden", pending)
            self.assertNotIn("__pycache__", pending)


class TestSystemHandlers(unittest.TestCase):
    """Unit tests for cli.handlers.system_handlers commands."""

    def test_cmd_help(self):
        with patch("cli.handlers.system_handlers.print_help") as mock_help:
            with patch("cli.handlers.system_handlers.print_keybinding_bar") as mock_kb:
                res = cmd_help("", {})
        self.assertTrue(res)
        mock_help.assert_called_once()
        mock_kb.assert_called_once()

    def test_cmd_clear(self):
        ctx = {
            "chat_history": [{"role": "user", "content": "hi"}],
            "compressed_summary": "summary",
            "pinned_messages": ["pin1"],
        }
        with patch("cli.handlers.system_handlers.print_success") as mock_ok:
            res = cmd_clear("", ctx)
        self.assertTrue(res)
        self.assertEqual(ctx["chat_history"], [])
        self.assertEqual(ctx["compressed_summary"], "")
        self.assertNotIn("pinned_messages", ctx)
        mock_ok.assert_called_once()

    def test_cmd_system_empty_and_valid(self):
        ctx = {}
        with patch("cli.handlers.system_handlers.print_error") as mock_err:
            res_empty = cmd_system("   ", ctx)
        self.assertTrue(res_empty)
        mock_err.assert_called_once()
        self.assertNotIn("one_shot_system", ctx)

        with patch("cli.handlers.system_handlers.print_success") as mock_ok:
            res_ok = cmd_system("  Be concise [strict]  ", ctx)
        self.assertTrue(res_ok)
        self.assertEqual(ctx["one_shot_system"], "Be concise [strict]")
        mock_ok.assert_called_once()

    def test_cmd_reset_success_and_error(self):
        mock_provider = MagicMock()
        mock_provider.model_file = "model.gguf"
        ctx = {
            "chat_history": [{"role": "user", "content": "hi"}],
            "compressed_summary": "sum",
            "pinned_messages": ["p"],
            "_controller": MagicMock(),
        }
        with patch("ai_base.reset_providers") as mock_reset:
            with patch("ai_base.get_provider", return_value=mock_provider):
                with patch("cli.handlers.system_handlers.print_success") as mock_ok:
                    res = cmd_reset("", ctx)
        self.assertTrue(res)
        self.assertEqual(ctx["chat_history"], [])
        self.assertEqual(ctx["compressed_summary"], "")
        self.assertNotIn("pinned_messages", ctx)
        self.assertNotIn("_controller", ctx)
        mock_reset.assert_called_once()
        mock_provider.unload_model.assert_called_once()
        mock_provider._load_model.assert_called_once_with("model.gguf")
        mock_ok.assert_called_once()

        with patch("ai_base.reset_providers", side_effect=RuntimeError("reload err")):
            with patch("cli.handlers.system_handlers.print_error") as mock_err:
                res_err = cmd_reset("", {})
        self.assertTrue(res_err)
        self.assertIn("Reset failed: reload err", mock_err.call_args[0][0])

    def test_cmd_health_success_and_error(self):
        mock_provider = MagicMock()
        mock_provider.health_check.return_value = {"status": "ok"}
        with patch("ai_base.get_provider", return_value=mock_provider):
            with patch("cli.handlers.system_handlers.print_model_info") as mock_info:
                res = cmd_health("", {})
        self.assertTrue(res)
        mock_info.assert_called_once_with({"status": "ok"})

        with patch("ai_base.get_provider", side_effect=RuntimeError("probe fail")):
            with patch("cli.handlers.system_handlers.print_error") as mock_err:
                res_err = cmd_health("", {})
        self.assertTrue(res_err)
        self.assertIn("Health check failed: probe fail", mock_err.call_args[0][0])

    def test_cmd_vram_and_stats(self):
        with patch("cli.handlers.system_handlers.print_vram_only") as mock_vram:
            self.assertTrue(cmd_vram("", {}))
        mock_vram.assert_called_once()

        ctrl = MagicMock()
        ctx = {"_controller": ctrl}
        with patch("cli.handlers.system_handlers.print_session_stats") as mock_stats:
            self.assertTrue(cmd_stats("", ctx))
        mock_stats.assert_called_once_with(ctx, ctrl)

    def test_cmd_changelog_paths_and_missing(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            with open(os.path.join(tmp_dir, "CHANGELOG.md"), "w", encoding="utf-8") as f:
                f.write("# Changelog\n- Entry 1\n")
            with patch("cli.handlers.system_handlers.print_changelog") as mock_cl:
                self.assertTrue(cmd_changelog("", {"workspace": tmp_dir}))
            mock_cl.assert_called_once()
            self.assertEqual(mock_cl.call_args[0][0][0].strip(), "# Changelog")

        with tempfile.TemporaryDirectory() as tmp_dir:
            docs_dir = os.path.join(tmp_dir, "docs")
            os.makedirs(docs_dir, exist_ok=True)
            with open(os.path.join(docs_dir, "CHANGELOG.md"), "w", encoding="utf-8") as f:
                f.write("# Docs Changelog\n")
            with patch("cli.handlers.system_handlers.print_changelog") as mock_cl:
                self.assertTrue(cmd_changelog("", {"workspace": tmp_dir}))
            mock_cl.assert_called_once()
            self.assertEqual(mock_cl.call_args[0][0][0].strip(), "# Docs Changelog")

        with tempfile.TemporaryDirectory() as tmp_dir:
            with patch("cli.handlers.system_handlers.print_error") as mock_err:
                self.assertTrue(cmd_changelog("", {"workspace": tmp_dir}))
            mock_err.assert_called_once_with("CHANGELOG.md not found")

    def test_cmd_exit(self):
        ctx = {}
        self.assertTrue(cmd_exit("", ctx))
        self.assertTrue(ctx.get("should_exit"))
