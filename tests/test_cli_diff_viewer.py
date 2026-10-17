"""tests/test_cli_diff_viewer.py — Comprehensive unit tests for CLI diff viewer."""

import unittest
from unittest.mock import patch, MagicMock

from cli import diff_viewer


class TestComputeUnifiedDiff(unittest.TestCase):
    """Test unified diff calculation."""

    def test_identical_strings_return_empty_diff(self):
        text = "line 1\nline 2\nline 3\n"
        diff = diff_viewer.compute_unified_diff(text, text)
        self.assertEqual(diff, "")

    def test_differing_strings_produce_unified_diff(self):
        old = "hello world\nline 2\n"
        new = "hello universe\nline 2\n"
        diff = diff_viewer.compute_unified_diff(old, new, from_file="test.py", to_file="test.py")
        self.assertIn("--- a/test.py", diff)
        self.assertIn("+++ b/test.py", diff)
        self.assertIn("-hello world", diff)
        self.assertIn("+hello universe", diff)

    def test_empty_inputs(self):
        diff = diff_viewer.compute_unified_diff("", "")
        self.assertEqual(diff, "")

        diff_added = diff_viewer.compute_unified_diff("", "new line\n")
        self.assertIn("+new line", diff_added)


class TestSummarizeDiff(unittest.TestCase):
    """Test unified diff parsing and metrics summarization."""

    def test_empty_or_whitespace_diff(self):
        summary = diff_viewer.summarize_diff("")
        self.assertEqual(summary["additions"], 0)
        self.assertEqual(summary["deletions"], 0)
        self.assertEqual(summary["files_changed"], [])
        self.assertEqual(summary["total_hunks"], 0)

        summary_ws = diff_viewer.summarize_diff("   \n\t  ")
        self.assertEqual(summary_ws["additions"], 0)

    def test_single_file_diff_summary(self):
        diff_text = """--- a/foo.py
+++ b/foo.py
@@ -1,3 +1,4 @@
 line 1
-old line
+new line 1
+new line 2
 line 3
"""
        summary = diff_viewer.summarize_diff(diff_text)
        self.assertEqual(summary["additions"], 2)
        self.assertEqual(summary["deletions"], 1)
        self.assertEqual(summary["total_hunks"], 1)
        self.assertEqual(summary["files_changed"], ["foo.py"])

    def test_multi_file_diff_summary(self):
        diff_text = """--- a/foo.py
+++ b/foo.py
@@ -1,2 +1,2 @@
-foo
+bar
--- a/bar.py
+++ b/bar.py
@@ -10,3 +10,4 @@
 a
+b
 c
"""
        summary = diff_viewer.summarize_diff(diff_text)
        self.assertEqual(summary["additions"], 2)
        self.assertEqual(summary["deletions"], 1)
        self.assertEqual(summary["total_hunks"], 2)
        self.assertEqual(set(summary["files_changed"]), {"foo.py", "bar.py"})


class TestRenderDiff(unittest.TestCase):
    """Test diff rendering and Rich panel output."""

    def test_render_empty_diff(self):
        mock_console = MagicMock()
        diff_viewer.render_diff("", console_override=mock_console)
        mock_console.print.assert_called_once()
        self.assertIn("No changes to display", str(mock_console.print.call_args))

    def test_render_valid_diff(self):
        mock_console = MagicMock()
        diff_text = """--- a/x.py
+++ b/x.py
@@ -1 +1 @@
-old
+new
"""
        diff_viewer.render_diff(diff_text, title="Test Patch", console_override=mock_console)
        mock_console.print.assert_called_once()


class TestConfirmDiff(unittest.TestCase):
    """Test interactive confirmation prompts."""

    @patch("cli.diff_viewer.render_diff")
    def test_auto_confirm_returns_true(self, mock_render):
        result = diff_viewer.confirm_diff("diff content", auto_confirm=True)
        self.assertTrue(result)
        mock_render.assert_called_once_with("diff content")

    @patch("cli.diff_viewer.render_diff")
    @patch("sys.stdin.isatty", return_value=False)
    def test_non_tty_returns_default_yes(self, mock_isatty, mock_render):
        self.assertTrue(diff_viewer.confirm_diff("diff", default_yes=True))
        self.assertFalse(diff_viewer.confirm_diff("diff", default_yes=False))

    @patch("cli.diff_viewer.render_diff")
    @patch("sys.stdin.isatty", return_value=True)
    def test_tty_user_input_responses(self, mock_isatty, mock_render):
        with patch("builtins.input", return_value="y"):
            self.assertTrue(diff_viewer.confirm_diff("diff"))

        with patch("builtins.input", return_value="yes"):
            self.assertTrue(diff_viewer.confirm_diff("diff"))

        with patch("builtins.input", return_value="n"):
            self.assertFalse(diff_viewer.confirm_diff("diff"))

        with patch("builtins.input", return_value=""):
            self.assertFalse(diff_viewer.confirm_diff("diff", default_yes=False))
            self.assertTrue(diff_viewer.confirm_diff("diff", default_yes=True))

        with patch("builtins.input", side_effect=EOFError):
            self.assertFalse(diff_viewer.confirm_diff("diff"))

        with patch("builtins.input", side_effect=KeyboardInterrupt):
            self.assertFalse(diff_viewer.confirm_diff("diff"))
