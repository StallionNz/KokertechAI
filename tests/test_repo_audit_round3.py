"""Regression tests for Round-3 repository-wide bug audit fixes.

Covers the concrete bugs verified and fixed in Round 3 across:
- JSON action extraction (`kokertech_bridge.extract_valid_actions`)
- Plugin registry LLM-tool cache staleness / aliasing and usage-count locking (`plugin_registry`)
- Resource history load validation + atomic writes (`resource_history.ResourceHistoryRingBuffer`)
- Session stats SVG escaping and bool duration parsing (`session_stats`)
- Sub-agent config/result type guards (`sub_agents`, `subagents.lyrics_notes_rhythm_creator`)
- Prompt pipeline / skill service / code-intelligence factory hardening (`services.*`)
- Delegate/research plugin persona aliases and failure propagation (`plugins.delegate_task`, `plugins.research_topic`)
- Desktop UI crashes: session log/journal tabs, canvas tool cards, multimodal chat history,
  global search, neural graph import + node 0, progress tab teardown, mermaid export path,
  chat-history badge tooltip and malformed model entries (`tabs.*`, `app_ui`, `ui_components`).
"""

import json
import logging
import os
import sqlite3
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def _qapp():
    from PyQt6.QtWidgets import QApplication
    return QApplication.instance() or QApplication([])


class TestBridgeExtractionRound3(unittest.TestCase):
    """REGRESSION GUARD: `kokertech_bridge.extract_valid_actions` must be string-aware."""

    def test_braces_inside_string_values_are_preserved(self):
        from kokertech_bridge import extract_valid_actions
        text = 'Do it: {"action": "WRITE_FILE", "path": "a.py", "content": "d = {\'k\': 1}"} done'
        actions = extract_valid_actions(text)
        self.assertEqual(len(actions), 1)
        self.assertEqual(actions[0]["content"], "d = {'k': 1}")

    def test_stray_closing_brace_before_object(self):
        from kokertech_bridge import extract_valid_actions
        actions = extract_valid_actions('} {"action": "SYSTEM_STATUS"}')
        self.assertEqual(actions, [{"action": "SYSTEM_STATUS"}])

    def test_non_string_and_invalid_inputs(self):
        from kokertech_bridge import extract_valid_actions
        self.assertEqual(extract_valid_actions(None), [])
        self.assertEqual(extract_valid_actions("{not json} {\"x\": 1}"), [])
        two = extract_valid_actions('{"action": "A"} and {"action": "B", "n": {"x": 1}}')
        self.assertEqual([a["action"] for a in two], ["A", "B"])


class TestPluginRegistryRound3(unittest.TestCase):
    """REGRESSION GUARD: `PluginRegistry.get_tools_for_llm` cache + `get_tool_usage_counts` lock."""

    def test_tools_cache_tracks_schema_mutation_and_deep_copies(self):
        from plugin_registry import registry
        saved_schemas = dict(registry.schemas)
        try:
            first = registry.get_tools_for_llm()
            if first:
                first[0]["parameters"]["properties"]["__poison__"] = {"type": "string"}
                again = registry.get_tools_for_llm()
                self.assertNotIn("__poison__", again[0]["parameters"]["properties"])
            # Dynamic registration (no PLUGIN_DIR mtime change) must change the cache key.
            with patch.object(registry, "get_skill_categories",
                              return_value={"zz": [{"command": "ZZ_DYNAMIC", "description": "d"}]}):
                registry.schemas["ZZ_DYNAMIC"] = {"action": "ZZ_DYNAMIC", "q": "query text"}
                tools = registry.get_tools_for_llm()
            self.assertIn("ZZ_DYNAMIC", [t["name"] for t in tools])
        finally:
            registry.schemas.clear()
            registry.schemas.update(saved_schemas)
            with registry._cache_lock:
                registry._tools_llm_cache.clear()

    def test_usage_counts_snapshot_under_lock(self):
        import plugin_registry
        fake = SimpleNamespace(
            _exec_lock=MagicMock(),
            _execution_successes={"A": {"count": 2, "last_time": "2026-01-02"}},
            _execution_errors={"A": {"count": 1, "last_time": "2026-01-01"}},
        )
        with patch.object(plugin_registry, "registry", fake):
            counts = plugin_registry.get_tool_usage_counts()
        fake._exec_lock.__enter__.assert_called()
        self.assertEqual(counts["A"], {"successes": 2, "errors": 1, "last_used": "2026-01-02"})


class TestResourceHistoryRound3(unittest.TestCase):
    """REGRESSION GUARD: `ResourceHistoryRingBuffer.load` validation and atomic `_write`."""

    def test_load_rejects_non_list_and_non_dict_entries(self):
        from resource_history import ResourceHistoryRingBuffer
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "h.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump({"not": "a list"}, f)
            buf = ResourceHistoryRingBuffer.load(p)
            self.assertEqual(len(buf), 0)
            buf.push(1, 2, 3, 4)
            self.assertEqual(buf.get_series("cpu"), [1])
            with open(p, "w", encoding="utf-8") as f:
                json.dump([1, "x", {"cpu": 5}], f)
            buf2 = ResourceHistoryRingBuffer.load(p)
            self.assertEqual(buf2.get_series("cpu"), [5])

    def test_write_is_atomic_and_leaves_no_tmp(self):
        from resource_history import ResourceHistoryRingBuffer
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "sub", "h.json")
            buf = ResourceHistoryRingBuffer(max_entries=5, save_path=p)
            buf.push(1, 1, 1, 1)
            buf.save_immediate()
            self.assertFalse(os.path.exists(p + ".tmp"))
            with open(p, encoding="utf-8") as f:
                self.assertEqual(len(json.load(f)), 1)


class TestSessionStatsRound3(unittest.TestCase):
    """REGRESSION GUARD: `session_stats._badge_svg` escaping and `_parse_duration_hours` bool."""

    def test_badge_svg_escapes_text(self):
        import xml.etree.ElementTree as ET
        from session_stats import _badge_svg
        svg = _badge_svg("Top Tag", "<script>&x</script> (2)")
        # The input is the SVG this test generated, not untrusted XML;
        # parsing it is how well-formedness gets asserted.
        ET.fromstring(svg)  # noqa: S314
        self.assertNotIn("<script>", svg)

    def test_bool_duration_is_zero(self):
        from session_stats import _parse_duration_hours
        self.assertEqual(_parse_duration_hours(True), 0.0)
        self.assertEqual(_parse_duration_hours(2), 2.0)


class TestSubAgentGuardsRound3(unittest.TestCase):
    """REGRESSION GUARD: `sub_agents.get_persona_config` / `SubAgent.execute` type guards."""

    def test_malformed_user_config_ignored(self):
        from config import CONFIG
        from sub_agents import get_persona_config
        with patch.dict(CONFIG, {"sub_agent_configs": {"Researcher": "oops"}}):
            cfg = get_persona_config("Researcher")
        self.assertIn("temperature", cfg)

    def test_non_dict_provider_result(self):
        from sub_agents import SubAgent
        provider = MagicMock()
        provider.chat_completion.return_value = None
        with patch("sub_agents.get_provider", return_value=provider):
            out = SubAgent(persona="Researcher").execute("task")
        self.assertTrue(out.startswith("Error:"))

    def test_lyrics_creator_non_dict_result(self):
        from subagents import lyrics_notes_rhythm_creator as mod
        provider = MagicMock()
        provider.chat_completion.return_value = "raw"
        # ``execute`` imports get_provider function-locally from ai_base, so the
        # patch target must be the defining module, not this module's namespace.
        with patch("ai_base.get_provider", return_value=provider):
            out = mod.LyricsNotesRhythmCreator().execute("write a song")
        self.assertTrue(out.startswith("Error:"))


class TestServicesRound3(unittest.TestCase):
    """REGRESSION GUARD: `MemoryFilter.apply`, `PromptPipeline.assemble_messages`, `SkillService.inject`, `CodeIntelligenceFactory`."""

    def test_memory_filter_none_summary(self):
        from services.prompt_pipeline import MemoryFilter, PromptContext
        ctx = PromptContext()
        ctx.past_summary = None
        ctx.freeform = False
        out = MemoryFilter().apply(ctx)
        self.assertIn("[PAST CONTEXT SUMMARY]", out.context_text)

    def test_assemble_messages_multimodal_and_non_dict(self):
        from services.prompt_pipeline import PromptContext, PromptPipeline
        history = [
            "garbage",
            {"role": "user", "content": [{"type": "text", "text": "x" * 50},
                                          {"type": "image_url", "image_url": {"url": "data:"}}]},
        ]
        msgs = PromptPipeline(filters=[]).assemble_messages(PromptContext(), history=history, msg_cap=10)
        self.assertEqual(len(msgs), 2)
        self.assertEqual(msgs[1]["content"], "x" * 10 + "...")

    def test_skill_service_non_string_active_skill(self):
        from config import CONFIG
        from services.skill_service import SkillService
        svc = SkillService()
        with tempfile.TemporaryDirectory() as td:
            self.assertEqual(svc.inject("BASE", td, active_skill=123), "BASE")
            with patch.dict(CONFIG, {"active_skill": 123}):
                self.assertEqual(svc.inject("BASE", td), "BASE")

    def test_factory_reads_hold_lock(self):
        from services.code_intelligence_factory import CodeIntelligenceFactory
        fac = CodeIntelligenceFactory()
        lock = MagicMock()
        fac._lock = lock
        fac.has("x")
        fac.registered_patterns()
        self.assertEqual(lock.__enter__.call_count, 2)


class TestPluginsRound3(unittest.TestCase):
    """REGRESSION GUARD: `plugins.delegate_task.execute` aliases + failures, `plugins.research_topic.execute`."""

    def test_delegate_aliases_codegen_and_qa(self):
        from plugins.delegate_task import _resolve_persona
        self.assertEqual(_resolve_persona("CodeGen"), "Coder")
        self.assertEqual(_resolve_persona("qa"), "Auditor")
        self.assertEqual(_resolve_persona("Researcher"), "Researcher")

    def test_delegate_propagates_subagent_failure(self):
        from plugins.delegate_task import execute
        agent = MagicMock()
        agent.execute.return_value = "Failed: connection refused"
        with patch("sub_agents.SubAgent", return_value=agent) as cls:
            out = execute({"task": "x", "persona": "CodeGen"})
        cls.assert_called_once_with(persona="Coder")
        self.assertTrue(out.startswith("❌"))
        self.assertNotIn("Task Complete", out)

    def test_research_topic_missing_content(self):
        provider = MagicMock()
        provider.chat_completion.return_value = {"error": None}
        with patch("plugins.research_topic.get_provider", return_value=provider), \
             patch("plugins.research_topic.requests.get",
                   return_value=MagicMock(status_code=200, text="<html></html>")):
            from plugins.research_topic import execute
            out = execute({"topic": "t"})
        self.assertTrue(out.startswith("❌"))


class TestSessionLogTabRound3(unittest.TestCase):
    """REGRESSION GUARD: `SessionLogTabMixin._slog_update_ui` with real `aggregate()` string session_list."""

    def test_real_aggregate_shape_does_not_crash(self):
        _qapp()
        import tabs.session_log_tab as slt
        saved = {k: getattr(slt, k) for k in ("_count_files",)}
        try:
            slt._count_files = lambda s: (1, 2, [], [])
            with patch("tabs.session_log_tab.QTimer", return_value=MagicMock()), \
                 patch("tabs.session_log_tab._load_session_stats", return_value=False):
                obj = slt.SessionLogTabMixin()
                obj._tab = obj.create_session_log_tab()
            obj.findChild = MagicMock()
            obj._slog_sessions = [{"session": 7, "date": "2026-01-01", "duration": "1h", "focus": "f"}]
            obj._slog_stats = {
                "sessions": 1, "hours": 1, "created": 0, "modified": 0, "changed": 0,
                "session_list": ["7"], "sprint_hours": {}, "tag_frequency": {},
                "created_files": [], "modified_files": [], "date_range": ("a", "b"),
            }
            obj._slog_update_ui()
            self.assertEqual(obj.slog_table.rowCount(), 1)
            self.assertEqual(obj.slog_table.item(0, 0).text(), "7")
            self.assertEqual(obj.slog_table.item(0, 1).text(), "2026-01-01")
            # Without raw sessions, plain strings still render.
            obj._slog_sessions = None
            obj._slog_update_ui()
            self.assertEqual(obj.slog_table.item(0, 0).text(), "7")
        finally:
            for k, v in saved.items():
                setattr(slt, k, v)


class TestSessionJournalTabRound3(unittest.TestCase):
    """REGRESSION GUARD: `SessionJournalTabMixin._sj_populate_table` with ``message: None``."""

    def test_none_message_renders(self):
        _qapp()
        from PyQt6.QtWidgets import QLabel, QTableWidget
        from tabs.session_journal_tab import SessionJournalTabMixin
        obj = SessionJournalTabMixin.__new__(SessionJournalTabMixin)
        obj._sj_table = QTableWidget(0, 5)
        obj._sj_stats = QLabel()
        obj._sj_sort_newest = True
        events = [{"timestamp": "2026-01-01T00:00:00", "session_offset_s": 0,
                   "category": "provider", "message": None, "data": {}}]
        SessionJournalTabMixin._sj_populate_table(obj, events)
        self.assertEqual(obj._sj_table.item(0, 3).text(), "")


class TestCanvasRendererRound3(unittest.TestCase):
    """REGRESSION GUARD: `CanvasBlockRenderer.render_assistant_content` tool-call payloads."""

    def test_non_dict_payload_and_native_action_protocol(self):
        from tabs.canvas_renderer import CanvasBlockRenderer
        out = CanvasBlockRenderer.render_assistant_content("<<TOOL_CALL:[1,2]>>", {})
        self.assertIn("Tool Invocation", out)
        out2 = CanvasBlockRenderer.render_assistant_content(
            '<<TOOL_CALL:{"action": "READ_FILE", "path": "notes.txt"}>>', {})
        self.assertIn("READ_FILE", out2)
        self.assertIn("notes.txt", out2)


class TestChatHistoryAndSearchRound3(unittest.TestCase):
    """REGRESSION GUARD: `tabs.chat_history_tab._content_to_text` + `GlobalSearchDialog._search_session_history`."""

    def test_content_to_text(self):
        from tabs.chat_history_tab import _content_to_text
        self.assertEqual(_content_to_text("a"), "a")
        self.assertEqual(_content_to_text(None), "")
        mm = [{"type": "text", "text": "hello"}, {"type": "image_url", "image_url": {"url": "x"}}]
        self.assertEqual(_content_to_text(mm), "hello [image]")

    def test_global_search_multimodal_history(self):
        from tabs.global_search import GlobalSearchDialog
        dlg = GlobalSearchDialog.__new__(GlobalSearchDialog)
        ctrl = SimpleNamespace(history=[
            {"role": "user", "content": [{"type": "text", "text": "find the sqlite bug"}]},
            "junk",
        ])
        dlg.context = SimpleNamespace(controller=ctrl)
        dlg._controller = ctrl
        results = GlobalSearchDialog._search_session_history(dlg, "sqlite")
        self.assertTrue(any("sqlite" in r["content"] for r in results))


class TestNeuralGraphRound3(unittest.TestCase):
    """REGRESSION GUARD: `NeuralGraphTabMixin.action_delete_node` node 0 and `_import_graph_json` non-dict."""

    def test_node_zero_is_deletable(self):
        from tabs.neural_graph_tab import NeuralGraphTabMixin
        obj = SimpleNamespace(current_node_id=0, current_node_content="c",
                              context=MagicMock(), render_knowledge_graph=MagicMock())
        from PyQt6.QtWidgets import QMessageBox
        with patch("tabs.neural_graph_tab.QMessageBox.question",
                   return_value=QMessageBox.StandardButton.Yes), \
             patch("memory_vault.delete_memory_node") as deleter:
            NeuralGraphTabMixin.action_delete_node(obj)
        deleter.assert_called_once_with(0)

    def test_import_non_dict_json_rejected(self):
        from tabs.neural_graph_tab import NeuralGraphTabMixin
        with tempfile.TemporaryDirectory() as td:
            p = os.path.join(td, "g.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump([1, 2], f)
            obj = SimpleNamespace(context=MagicMock())
            with patch("tabs.neural_graph_tab.QFileDialog.getOpenFileName", return_value=(p, "")), \
                 patch("tabs.neural_graph_tab.QMessageBox.critical") as crit, \
                 patch("tabs.neural_graph_tab.QMessageBox.question") as question:
                NeuralGraphTabMixin._import_graph_json(obj)
            crit.assert_called_once()
            question.assert_not_called()


class TestProgressTabRound3(unittest.TestCase):
    """REGRESSION GUARD: `ProgressTabMixin.on_rag_progress` non-dict and `teardown_progress_tab` bridge removal."""

    def test_on_rag_progress_none(self):
        from tabs.progress_tab import ProgressTabMixin
        obj = SimpleNamespace(_rag_signal=MagicMock(), _progress_log_signal=MagicMock())
        ProgressTabMixin.on_rag_progress(obj, None)
        obj._rag_signal.emit.assert_not_called()

    def test_teardown_removes_logging_bridge(self):
        from tabs.progress_tab import ProgressTabMixin, _QtLogHandler
        obj = SimpleNamespace(_log_bridge_signal=MagicMock(), _idle_timer=None)
        obj._remove_logging_bridge = lambda: ProgressTabMixin._remove_logging_bridge(obj)
        ProgressTabMixin._install_logging_bridge(obj)
        # WATCHED_LOGGERS is a set (unordered token set), so pick deterministically.
        name = sorted(_QtLogHandler.WATCHED_LOGGERS)[0]
        self.assertIn(obj._log_handler_bridge, logging.getLogger(name).handlers)
        ProgressTabMixin.teardown_progress_tab(obj)
        for n in _QtLogHandler.WATCHED_LOGGERS:
            self.assertNotIn(obj._log_handler_bridge, logging.getLogger(n).handlers)


class TestGraphLayoutWorkerRound3(unittest.TestCase):
    """REGRESSION GUARD: `GraphLayoutWorker.run` honours an explicit `db_path`."""

    def test_reads_explicit_db_path(self):
        _qapp()
        from ui_components import GraphLayoutWorker
        with tempfile.TemporaryDirectory() as td:
            db = os.path.join(td, "other.db")
            conn = sqlite3.connect(db, timeout=15.0)
            try:
                conn.execute("CREATE TABLE core_memories (id INTEGER PRIMARY KEY, content TEXT, node_type TEXT)")
                conn.execute("INSERT INTO core_memories VALUES (42, 'only-here', 'fact')")
                conn.commit()
            finally:
                conn.close()
            worker = GraphLayoutWorker(iterations=5)
            worker.db_path = db
            captured = {}
            worker.layout_ready_signal = MagicMock()
            worker.layout_ready_signal.emit.side_effect = lambda pos, nodes, links: captured.update(nodes)
            with patch("memory_vault.get_conn", side_effect=AssertionError("pool DB must not be used")):
                worker.run()
            self.assertIn(42, captured)
            self.assertEqual(captured[42]["content"], "only-here")


class TestAppUIRound3(unittest.TestCase):
    """REGRESSION GUARD: `AppUIMixin` mermaid export path sanitization + ON badge tooltip."""

    def test_on_tooltip_not_contradictory(self):
        import app_ui
        src = open(app_ui.__file__, encoding="utf-8").read()
        self.assertNotIn("persistence is ON — NOT being persisted", src)

    def test_mermaid_block_id_cannot_traverse(self):
        import app_ui
        src = open(app_ui.__file__, encoding="utf-8").read()
        self.assertIn('mermaid_{safe_id}.mmd', src)
        self.assertNotIn('mermaid_{block_id}.mmd', src)


class TestOperationalScriptsRound3(unittest.TestCase):
    """REGRESSION GUARD: `scripts.benchmark_speculative.run_benchmark`, `scripts.generate_repo_graph.generate_html`, and `scripts.safe_subprocess.run_with_limits`."""

    def test_benchmark_speculative_reports_actual_ram_guard_status(self):
        from services.speculative_service import SpeculativeDraftEngine
        from scripts.benchmark_speculative import run_benchmark

        with patch.object(
            SpeculativeDraftEngine,
            "draft_and_verify",
            return_value={"draft": "non-empty-draft", "final": "out", "verified": True},
        ):
            summary = run_benchmark(iterations=0, mock=True)
        self.assertFalse(summary["ram_guard_bypassed"])

    def test_generate_repo_graph_escapes_closing_script_tags(self):
        from scripts.generate_repo_graph import generate_html

        html_out = generate_html(
            {"m": {"id": "m", "subsystem": "infrastructure", "doc": "bad </script><script>alert(1)</script>"}},
            [],
            {"subsystems": {}, "macro_links": []},
        )
        self.assertNotIn("</script><script>", html_out)
        self.assertIn("<\\/script>", html_out)

    def test_safe_subprocess_propagates_observed_rss_mb(self):
        import threading
        from scripts.safe_subprocess import (
            MemoryLimitExceeded,
            _monitor_memory_worker,
            run_with_limits,
        )

        with self.assertRaises(ValueError):
            run_with_limits(["cmd.exe", "/c", "echo", "hi"], shell=True)  # noqa: S604

        fake_proc = MagicMock()
        fake_proc.memory_info.return_value = SimpleNamespace(rss=600 * 1024 * 1024)
        stop_event = threading.Event()
        kill_event = threading.Event()
        observed_rss = [-1.0]
        with patch("scripts.safe_subprocess.psutil.Process", return_value=fake_proc), \
             patch("scripts.safe_subprocess.kill_process_tree"):
            _monitor_memory_worker(12345, 256.0, stop_event, kill_event, observed_rss=observed_rss)
        self.assertTrue(kill_event.is_set())
        self.assertEqual(observed_rss[0], 600.0)

        fake_popen = MagicMock(
            pid=12345,
            returncode=-9,
            communicate=MagicMock(return_value=("", "")),
            poll=MagicMock(return_value=-9),
        )

        def _fake_worker(pid, memory_mb, stop_evt, kill_evt, observed=None):
            if observed is not None and observed:
                observed[0] = 600.0
            kill_evt.set()

        with patch("scripts.safe_subprocess.subprocess.Popen", return_value=fake_popen), \
             patch("scripts.safe_subprocess._PSUTIL_AVAILABLE", True), \
             patch("scripts.safe_subprocess._monitor_memory_worker", side_effect=_fake_worker):
            with self.assertRaises(MemoryLimitExceeded) as ctx:
                run_with_limits(["python", "-c", "pass"], timeout=5, memory_mb=256.0)
        self.assertEqual(ctx.exception.rss_mb, 600.0)

    def test_vault_maintenance_health_report_without_journal_table(self):
        from scripts.vault_maintenance import health_report

        conn = sqlite3.connect(":memory:", timeout=15.0)
        try:
            self.assertEqual(health_report(conn), 0)
        finally:
            conn.close()

    def test_alignment_trainer_db_path_uses_workspace_env(self):
        import importlib
        import scripts.alignment_trainer as at

        with tempfile.TemporaryDirectory() as td:
            with patch.dict(os.environ, {"KOKERTECH_WORKSPACE_DIR": td}, clear=False):
                os.environ.pop("KOKERTECH_VAULT_DB", None)
                reloaded = importlib.reload(at)
                self.assertEqual(reloaded.DB_PATH, os.path.join(td, "kokertech_vault.db"))
        importlib.reload(at)


if __name__ == "__main__":
    unittest.main()
