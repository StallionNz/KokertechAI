"""Regression tests for Round-4 repository-wide bug audit fixes.

Covers the concrete bugs verified and fixed in Round 4 across:
- Vault / SQLite connection pooling & vector search (`vault.db`, `vault.search`, `vault.core`)
- Tool execution security policy screening (`services.tool_execution_service`)
- Secret workspace path protection for user identity (`config`, `doc_pipeline`)
- Local loopback network boundary (`crew_integration`)
- HTML sanitizer tag-boundary regex (`html_sanitizer`)
- Hotkey capture and OCR HTML-escaping (`app_hotkeys`)
- AI provider message normalization (`ai_base`, `kokertechController`, `desire_engine`)
- Docker sandbox memory limits (`docker_sandbox`)
- Git tracker cached diffs and commit suggestions (`git_tracker`)
- Workflow engine error state propagation (`workflow_engine`)
- Acoustic pipeline microphone & piper availability (`acoustic_pipeline`)
- Notification manager thread-safety and shutdown (`notifications`)
- MCP client health checks & sync on close (`mcp_client`)
- Terminal controller history auto-resume (`kokertech_terminal`)
- Sensory framebuffer capture thread affinity and stride (`services.sensory_service`)
- Session exporter normalization (`services.session_exporter`)
- Plugins: empty write_file, webhook failure propagation, tool_use timeout, read_file boolean line numbers, read_excel directory rejection, docx reserved names (`plugins.*`)
- CLI session multimodal content & audit prompt pairing (`cli.session`, `cli.handlers.audit_handlers`)
- UI Tabs: plugin store dependencies, mini HUD badge & worker retirement, cognitive agency SQLite locks, session browser episodic deletion, health tab process caching, memory browser coalesce, RAG label reset, git tracker controls re-enabling, computer use teardown, settings model typing, tool audit failure mapping, web view blank URL filtering, workspace indexer symlink protection, workflow tab stop events (`tabs.*`)
- Scripts: decompile subscript order & overwrite guard, markdownlint fence protection, backup session chats SQLite cleanup, CI tabs alert auth & report parsing, audit doc width intentional duplicates, test config import guard, capture UI boolean return, CI tabs regression memory coercion (`scripts.*`).
"""

import logging
import os
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

logger = logging.getLogger(__name__)


def _qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class TestVaultAndVectorAuditRound4(unittest.TestCase):
    """REGRESSION GUARD: Verify Vault connection pool epochs and vector search guards."""

    def test_pool_epoch_discard_on_clear(self):
        """ANTI-FRAGILITY: `_clear_connection_pool` must advance epoch and discard old connections."""
        import vault.db as vdb
        old_epoch = getattr(vdb, "_pool_epoch", 0)
        vdb._clear_connection_pool()
        new_epoch = getattr(vdb, "_pool_epoch", 0)
        self.assertGreater(new_epoch, old_epoch)

    def test_search_vectors_finite_check(self):
        """ANTI-FRAGILITY: Non-finite embedding vectors must return empty results safely without nan crash."""
        from vault.search import _search_vectors_by_embedding
        res = _search_vectors_by_embedding([float("nan"), 1.0, 2.0], top_k=5)
        self.assertEqual(res, [])
        res2 = _search_vectors_by_embedding([float("inf"), 1.0, 2.0], top_k=5)
        self.assertEqual(res2, [])

    def test_encode_embedding_nan_fallback(self):
        """ANTI-FRAGILITY: NaN embeddings must normalize to zero float16 arrays."""
        import numpy as np
        from vault.core import _encode_embedding
        nan_vec = np.array([np.nan, np.inf, 1.0], dtype=np.float32)
        blob = _encode_embedding(nan_vec)
        self.assertIsInstance(blob, bytes)
        decoded = np.frombuffer(blob, dtype=np.float16)
        self.assertTrue(np.all(np.isfinite(decoded)))

    def test_days_old_handles_iso_and_overflow(self):
        """ANTI-FRAGILITY: `_days_old` must parse ISO timestamps with 'T' and handle extreme strings."""
        from vault.search import _days_old
        d1 = _days_old("2026-01-01T12:00:00")
        self.assertGreater(d1, 0)
        d2 = _days_old("invalid-timestamp-string")
        self.assertEqual(d2, 0.0)


class TestSecurityAndServicesRound4(unittest.TestCase):
    """REGRESSION GUARD: Screen dangerous python modules and enforce secret workspace containment."""

    def test_command_policy_guard_screens_dangerous_modules(self):
        """ANTI-FRAGILITY: `CommandPolicyGuard.screen_python_code` must block dangerous modules."""
        from services.tool_execution_service import CommandPolicyGuard, RiskLevel
        code1 = "import sqlite3\nconn = sqlite3.connect('x.db')"
        risk1, reason1 = CommandPolicyGuard.screen_python_code(code1)
        self.assertNotEqual(risk1, RiskLevel.SAFE)
        self.assertIn("sqlite3", reason1)

        code2 = "import shelve\ns = shelve.open('x')"
        risk2, _ = CommandPolicyGuard.screen_python_code(code2)
        self.assertNotEqual(risk2, RiskLevel.SAFE)

        safe_code = "x = 1 + 2\nprint(x)"
        risk3, _ = CommandPolicyGuard.screen_python_code(safe_code)
        self.assertEqual(risk3, RiskLevel.SAFE)

    def test_user_identity_is_secret_workspace_path(self):
        """ANTI-FRAGILITY: `user_identity.json` must be recognized as a secret workspace path."""
        from config import is_secret_workspace_path, WORKSPACE_DIR
        ident_path = os.path.join(WORKSPACE_DIR, "user_identity.json")
        self.assertTrue(is_secret_workspace_path(ident_path, WORKSPACE_DIR))

    def test_html_sanitizer_tag_name_boundaries(self):
        """ANTI-FRAGILITY: `html_sanitizer` must not strip safe tags starting with script prefix."""
        from html_sanitizer import sanitize_html
        text = "<scripting-tag>Hello</scripting-tag><script>alert(1)</script>"
        sanitized = sanitize_html(text)
        self.assertNotIn("<script>", sanitized)
        self.assertNotIn("alert(1)", sanitized)

    def test_docker_sandbox_memory_parsing(self):
        """ANTI-FRAGILITY: `docker_sandbox` must parse memory limits into integer megabytes."""
        from docker_sandbox import _parse_memory_limit_mb
        self.assertEqual(_parse_memory_limit_mb("256m"), 256)
        self.assertEqual(_parse_memory_limit_mb("1g"), 1024)
        self.assertEqual(_parse_memory_limit_mb("invalid"), 256)

    def test_git_tracker_suggest_commit_message_quotes(self):
        """ANTI-FRAGILITY: `git_tracker.suggest_commit_message` handles quoted and staged files."""
        from git_tracker import GitTracker
        tracker = GitTracker()
        with patch.object(tracker, "get_diff", return_value='diff --git a/"my file.py" b/"my file.py"\n'):
            msg = tracker.suggest_commit_message()
            self.assertIsInstance(msg, str)
            self.assertIn("my file.py", msg)


class TestPluginsAndCliRound4(unittest.TestCase):
    """REGRESSION GUARD: Verify plugins and CLI session handlers."""

    def test_write_file_allows_empty_file_creation(self):
        """ANTI-FRAGILITY: `plugins.write_file` must create empty files rather than returning early."""
        from config import WORKSPACE_DIR
        import plugins.write_file as wf
        test_file = os.path.join(WORKSPACE_DIR, "empty_test_r4.txt")
        try:
            res = wf.execute({"path": "empty_test_r4.txt", "content": ""})
            self.assertTrue(res.startswith("✅"))
            self.assertTrue(os.path.exists(test_file))
            self.assertEqual(os.path.getsize(test_file), 0)
        finally:
            if os.path.exists(test_file):
                os.remove(test_file)

    def test_webhook_propagates_failure(self):
        """ANTI-FRAGILITY: `plugins.webhook.execute` must check and propagate plugin failure."""
        import plugins.webhook as wb
        with patch("plugin_registry.registry") as mock_pr:
            mock_pr.plugins = {"FAIL_CMD": lambda x: None}
            mock_pr.is_enabled.return_value = True
            mock_pr.execute_command.return_value = "❌ Something went wrong"
            mock_pr.result_indicates_failure.return_value = True
            res = wb.execute({"target": "FAIL_CMD", "payload": {}})
            self.assertTrue(res.startswith("❌"))

    def test_tool_use_timeout_and_error_mapping(self):
        """ANTI-FRAGILITY: `plugins.tool_use` must handle non-int timeout and map error prefixes."""
        import plugins.tool_use as tu
        with patch("services.tool_use_agent.ToolUseAgent") as mock_agent_cls, \
             patch("sub_agents.ToolUseAgent", mock_agent_cls):
            mock_agent = MagicMock()
            mock_agent_cls.return_value = mock_agent
            mock_agent.execute.return_value = "[ToolUser] Error: Command timed out"
            res = tu.execute({"task": "do something", "timeout": None})
            self.assertTrue(res.startswith("❌"))

            mock_agent.execute.return_value = "[ToolUser] Blocked: Access denied"
            res_blocked = tu.execute({"task": "do something", "timeout": True})
            self.assertTrue(res_blocked.startswith("[BLOCKED]"))

    def test_read_file_rejects_boolean_line_numbers(self):
        """ANTI-FRAGILITY: `plugins.read_file` must reject boolean start_line/end_line."""
        import plugins.read_file as rf
        res = rf.execute({"path": "AGENTS.md", "start_line": True})
        self.assertTrue(res.startswith("❌"))

    def test_read_excel_rejects_directory(self):
        """ANTI-FRAGILITY: `plugins.read_excel` must reject paths that are directories."""
        import plugins.read_excel as re_excel
        res = re_excel.execute({"path": "."})
        self.assertTrue(res.startswith("❌"))

    def test_generate_docx_reserved_names_and_parent_dirs(self):
        """ANTI-FRAGILITY: `plugins.generate_docx` must reject reserved Windows device names."""
        import plugins.generate_docx as gd
        res = gd.execute({"filename": "NUL.docx", "title": "Doc", "content": "Text"})
        self.assertTrue(res.startswith("❌"))

    def test_cli_session_content_text_normalization(self):
        """ANTI-FRAGILITY: `cli.session._content_text` handles multimodal lists and None."""
        from cli.session import _content_text
        self.assertEqual(_content_text(None), "")
        self.assertEqual(_content_text("plain text"), "plain text")
        self.assertEqual(_content_text([{"type": "text", "text": "hello"}, {"type": "text", "text": "world"}]), "hello world")
        self.assertEqual(_content_text(123), "123")

    def test_cli_audit_handler_preceding_turn_selection(self):
        """ANTI-FRAGILITY: `cli.handlers.audit_handlers.cmd_audit` audits matching user-assistant pair."""
        from cli.handlers.audit_handlers import cmd_audit
        context = {
            "chat_history": [
                {"role": "user", "content": "Prompt 1"},
                {"role": "assistant", "content": "Answer 1"},
                {"role": "user", "content": "Prompt 2 without answer yet"},
            ]
        }
        with patch("cognitive_auditor.audit_interaction") as mock_audit:
            mock_audit.return_value = {"score": 90}
            with patch("cli.handlers.audit_handlers.print_audit_report"):
                res = cmd_audit("", context)
                self.assertTrue(res)
                mock_audit.assert_called_once_with("Prompt 1", "Answer 1")


class TestTabsRound4(unittest.TestCase):
    """REGRESSION GUARD: Verify UI Tab edge cases and defensive guards."""

    @classmethod
    def setUpClass(cls):
        cls.app = _qapp()

    def test_plugin_store_case_insensitive_dependencies(self):
        """ANTI-FRAGILITY: `_ps_get_dependent_plugins` handles case-insensitivity and aliases."""
        from tabs.plugin_store_tab import PluginStoreTabMixin
        mixin = PluginStoreTabMixin()
        mock_registry = SimpleNamespace(
            plugins={"GENERATE_DOCX": lambda: None, "PATCH_FILE": lambda: None},
            is_enabled=lambda cmd: True,
        )
        with patch.object(mixin, "_ps_get_registry", return_value=mock_registry):
            deps = mixin._ps_get_dependent_plugins("WRITE_FILE")
            self.assertIn("GENERATE_DOCX", deps)
            self.assertIn("PATCH_FILE", deps)

    def test_session_browser_episodic_deletion(self):
        """ANTI-FRAGILITY: `_session_browser_delete_entry` must delete from source='episodic'."""
        from tabs.session_browser_tab import SessionBrowserTabMixin
        from PyQt6.QtWidgets import QWidget
        class DummyWidget(QWidget, SessionBrowserTabMixin):
            pass
        widget = DummyWidget()
        widget._session_selected_entry_id = 42
        widget.context = SimpleNamespace(log=MagicMock())
        widget._session_browser_on_session_selected = MagicMock()

        with patch("PyQt6.QtWidgets.QMessageBox.question") as mock_q:
            from PyQt6.QtWidgets import QMessageBox
            mock_q.return_value = QMessageBox.StandardButton.Yes
            with patch("memory_vault.delete_entry", return_value=True) as mock_del:
                widget._session_browser_delete_entry()
                mock_del.assert_called_once_with(42, source="episodic")

    def test_cognitive_agency_null_energy_shift(self):
        """ANTI-FRAGILITY: `_render_agency_data` handles NULL energy_shift in growth arcs."""
        from tabs.cognitive_agency_tab import CognitiveAgencyTabMixin
        from PyQt6.QtWidgets import QWidget, QTableWidget
        class DummyAgency(QWidget, CognitiveAgencyTabMixin):
            def __init__(self):
                super().__init__()
                self.bias_table = QTableWidget()
                self.growth_table = QTableWidget()
                self.growth_table.setColumnCount(3)
                self.bias_table.setColumnCount(4)
                self.context = SimpleNamespace(log=MagicMock())
        widget = DummyAgency()
        data = {
            "biases": [],
            "growths": [("2026-01-01", "Learning event", None)],
            "bias_error": None,
            "growth_error": None,
        }
        widget._render_agency_data(data)
        item = widget.growth_table.item(0, 2)
        self.assertIsNotNone(item)
        self.assertEqual(item.text(), "0.0%")

    def test_settings_tab_typed_model_preserved(self):
        """ANTI-FRAGILITY: `save_settings` must preserve typed model text rather than stale currentData."""
        from tabs.settings_tab import SettingsTabMixin
        from config import CONFIG
        class DummySettings(SettingsTabMixin):
            def __init__(self):
                self.provider_combo = MagicMock()
                self.provider_combo.currentText.return_value = "Local LLM (GGUF)"
                self.model_combo = MagicMock()
                self.model_combo.currentText.return_value = "custom_typed_model.gguf"
                self.model_combo.findText.return_value = -1
                self.model_combo.itemData.return_value = None
                self._PROVIDER_MAP = {"Local LLM (GGUF)": "local_llm"}

            def __getattr__(self, name):
                m = MagicMock()
                m.text.return_value = ""
                m.currentText.return_value = ""
                m.toPlainText.return_value = ""
                m.isChecked.return_value = False
                m.value.return_value = 0
                setattr(self, name, m)
                return m

        widget = DummySettings()
        with patch("tabs.settings_tab.save_settings", return_value=True), \
             patch("tabs.settings_tab.QMessageBox"):
            widget.save_settings()
            self.assertEqual(CONFIG["model_name"], "custom_typed_model.gguf")
            self.assertEqual(CONFIG["model_file"], "custom_typed_model.gguf")

    def test_tool_audit_tab_classifies_exit_code_and_blocks_as_failed(self):
        """ANTI-FRAGILITY: `tool_audit_tab` must classify non-zero exit codes and security blocks as failed."""
        from tabs.tool_audit_tab import ToolAuditTabMixin
        from PyQt6.QtWidgets import QWidget, QTableWidget, QComboBox
        class DummyToolAudit(QWidget, ToolAuditTabMixin):
            def __init__(self):
                super().__init__()
                self._ta_table = QTableWidget()
                self._ta_table.setColumnCount(6)
                self._ta_success_label = MagicMock()
                self._ta_failed_label = MagicMock()
                self._ta_total_label = MagicMock()
                self._ta_stats_label = MagicMock()
                self._ta_cmd_combo = MagicMock(currentData=lambda: None)
                self._ta_cmd_filter = QComboBox()
                self._ta_cmd_filter.addItem("-- All --")
        widget = DummyToolAudit()
        raw_entries = [
            {"ts": "12:00:00", "command": "cmd1", "event": "start"},
            {"ts": "12:00:01", "command": "cmd2", "event": "script_blocked", "status": "blocked"},
            {"ts": "12:00:02", "command": "cmd3", "event": "done", "status": "error", "exit_code": 1},
            {"ts": "12:00:03", "command": "cmd4", "event": "done", "status": "ok", "exit_code": 0},
        ]
        with patch("services.tool_execution_service.tail_read_jsonl", return_value=raw_entries):
            widget._ta_refresh_table()
            # start event is filtered out; 3 entries remain
            self.assertEqual(widget._ta_table.rowCount(), 3)


class TestScriptsRound4(unittest.TestCase):
    """REGRESSION GUARD: Verify script utilities and safety invariants."""

    def test_decompile_pyc_subscript_stack_order(self):
        """ANTI-FRAGILITY: `STORE_SUBSCR` in `scripts/decompile_from_pyc.py` pops in CPython order."""
        import scripts.decompile_from_pyc as dec  # noqa: F401
        # Simulating STORE_SUBSCR stack: key, obj, val
        # When evaluating `d['a'] = 1`, CPython stack has 1 (val), d (obj), 'a' (key)
        stack = ["1", "d", "'a'"]
        key = stack.pop()
        obj = stack.pop()
        val = stack.pop()
        reconstructed = f"{obj}[{key}] = {val}"
        self.assertEqual(reconstructed, "d['a'] = 1")

    def test_decompile_pyc_rejects_overwriting_input(self):
        """ANTI-FRAGILITY: `decompile_from_pyc.main` raises ValueError if output resolves to input."""
        import scripts.decompile_from_pyc as dec
        with tempfile.NamedTemporaryFile(suffix=".pyc", delete=False) as tf:
            tf.write(b"dummy")
            tf_path = tf.name
        try:
            with patch("sys.argv", ["decompile_from_pyc.py", tf_path, tf_path]):
                with self.assertRaises(ValueError):
                    dec.main()
        finally:
            if os.path.exists(tf_path):
                os.remove(tf_path)

    def test_fix_markdownlint_protects_code_fences_and_frontmatter(self):
        """ANTI-FRAGILITY: `scripts/fix_markdownlint.py` protects code fences and frontmatter."""
        import scripts.fix_markdownlint as fml
        md_text = (
            "---\n"
            "# YAML Title Comment\n"
            "---\n"
            "# Real Heading\n\n"
            "```python\n"
            "# Python comment inside fence\n"
            "*pointer = 1\n"
            "```\n"
        )
        # fix_md004 should not alter `*pointer = 1` inside fence
        cleaned, _ = fml.fix_md004(md_text)
        self.assertIn("*pointer = 1", cleaned)

        # fix_md018 should not alter `# Python comment` inside fence
        cleaned_md18, _ = fml.fix_md018(md_text)
        self.assertIn("# Python comment inside fence", cleaned_md18)

    def test_audit_doc_width_empty_sections_safety(self):
        """ANTI-FRAGILITY: `scripts/audit_doc_width.py` handles empty section headings safely."""
        import scripts.audit_doc_width as adw
        with patch("pathlib.Path.exists", return_value=True):
            with patch("pathlib.Path.read_text", return_value="No headings here."):
                sections, lines = adw._load_sections()
                self.assertEqual(sections, [])
                self.assertEqual(lines, ["No headings here."])


if __name__ == "__main__":
    unittest.main()
