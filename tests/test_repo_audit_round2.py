"""Regression tests for Round-2 repository-wide bug audit fixes.

Covers all 30 concrete bugs verified and fixed in Round 2 across:
- MCP HTTP Host/Origin validation edge cases (`mcp_server._MCPHTTPHandler._authenticate`)
- FastAPI & Flask non-dict JSON guards, `<think>` tag extraction, and CONFIG rollback (`kokerpro_fastapi`, `kokerpro_web`)
- Auto-logger Enum category serialization, bare-filename `os.makedirs` guards, and non-dict JSONL lines (`auto_logger`)
- Agentic RAG `sqlite3.Error` resilience (`agentic_rag.AgenticRAGEngine.expand_graph_context`)
- Cognitive auditor non-dict JSON, float-string confidence scores, and `sqlite3.Error` handling (`cognitive_auditor`)
- Vault sessions fresh-DB `start_new_session`, active-session invalidation on `delete_session`, and full `get_persona_leaderboard` metrics (`vault.sessions`, `memory_vault`)
- Vault graph legacy `rowid` fallback in `traverse_subgraph_multi` and boolean rejection in `store_semantic_triple` (`vault.graph`)
- Vault explorer NULL `node_type` guard and dynamic `DB_PATH` resolution in `vault_upgrade.upgrade_schema`
- Hardware/Desktop resource cleanup (`copilot_features.ScreenCapture.capture`, `VisionAnalyzer.analyze`, `computer_use._pyautogui`)
- JSONL/Journal type guards (`action_replay._find_replay`, `model_registry.get_benchmark_history`)
- Service layer hardening (`HistoryService.summarize_and_evict`, `SettingsCacheService`, `ContextService`, `PromptService`, `SpeculativeDraftEngine`, `CodeIntelligence`)
- Plugin security & boolean parsing (`delete_file`, `execute_script`, `index_document`, `extract_audio`, `extract_image_text`, `read_pdf`, `list_files`, `link_nodes`, `mcp_client`)
- PyQt6 GUI thread-affinity, UI tab handlers, CLI Rich markup escaping, read-only SQLite URI hardening, backup restore symlink/root guards, and silent-catch gate line-1 slicing.
"""

import io
import json
import os
import sqlite3
import tempfile
import threading
import unittest
import warnings
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch


class TestMCPAndWebHardeningRound2(unittest.TestCase):
    """REGRESSION GUARD: `mcp_server._MCPHTTPHandler._authenticate`, `kokerpro_fastapi`, and `kokerpro_web`."""

    def _make_mcp_handler(self, headers: dict, bound_host: str = "127.0.0.1"):
        from mcp_server import _MCPHTTPHandler

        handler = object.__new__(_MCPHTTPHandler)
        handler.headers = headers
        handler.server = MagicMock()
        handler.server.server_address = (bound_host, 8765)
        return handler

    def test_mcp_rejects_empty_host_and_non_http_origin_in_wildcard_lan_mode(self):
        with patch.dict("mcp_server.CONFIG", {"mcp_api_key": "secret123", "mcp_require_api_key": True}):
            # Host ':8765' yields empty host_only and must be rejected even on 0.0.0.0
            h1 = self._make_mcp_handler(
                {"Host": ":8765", "Authorization": "Bearer secret123"},
                bound_host="0.0.0.0",  # noqa: S104
            )
            allowed1, code1, _ = h1._authenticate()
            self.assertFalse(allowed1)
            self.assertEqual(code1, 403)

            # Malformed IPv6 Host header without closing bracket
            h2 = self._make_mcp_handler(
                {"Host": "[::1", "Authorization": "Bearer secret123"},
                bound_host="127.0.0.1",
            )
            allowed2, code2, _ = h2._authenticate()
            self.assertFalse(allowed2)
            self.assertEqual(code2, 403)

            # Non-http(s) Origin scheme such as file:/// must be rejected
            h3 = self._make_mcp_handler(
                {
                    "Host": "192.168.1.50:8765",
                    "Origin": "file:///C:/evil.html",
                    "Authorization": "Bearer secret123",
                },
                bound_host="0.0.0.0",  # noqa: S104
            )
            allowed3, code3, _ = h3._authenticate()
            self.assertFalse(allowed3)
            self.assertEqual(code3, 403)

    def test_fastapi_think_extraction_non_dict_htmx_and_settings_rollback(self):
        from fastapi.testclient import TestClient
        import kokerpro_fastapi
        from config import CONFIG

        app = kokerpro_fastapi.create_app()
        client = TestClient(app)

        # 1. htmx_chat with non-dict JSON array/null must not raise AttributeError (500)
        resp_arr = client.post(
            "/htmx/chat",
            content=b'["not", "a", "dict"]',
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(resp_arr.status_code, 200)
        self.assertEqual(resp_arr.text, "")

        # 2. /api/v2/chat preserves prefix/suffix text around multiple <think> blocks
        fake_prov = MagicMock()
        fake_prov.chat_completion.return_value = {
            "content": "Intro text. <think>step 1</think> Middle <think>step 2</think> Outro.",
            "error": None,
        }
        with patch("kokerpro_fastapi.get_provider", return_value=fake_prov):
            chat_http = client.post("/api/v2/chat", json={"text": "hello"})
        self.assertEqual(chat_http.status_code, 200)
        chat_res = chat_http.json()
        self.assertEqual(chat_res["thinking"], "step 1\n\nstep 2")
        self.assertIn("Intro text.", chat_res["reply"])
        self.assertIn("Middle", chat_res["reply"])
        self.assertIn("Outro.", chat_res["reply"])
        self.assertNotIn("<think>", chat_res["reply"])

        # 3. Failed save_settings() rolls back in-memory CONFIG
        orig_theme = CONFIG.get("active_theme", "cyberpunk")
        CONFIG["active_theme"] = "theme_before_fail"
        try:
            with patch("kokerpro_fastapi.save_settings", return_value=False):
                fail_resp = client.post(
                    "/api/v2/settings",
                    json={"settings": {"active_theme": "mutated_unsaved_theme"}},
                )
            self.assertEqual(fail_resp.status_code, 500)
            self.assertEqual(CONFIG["active_theme"], "theme_before_fail")
        finally:
            CONFIG["active_theme"] = orig_theme

    def test_flask_web_non_dict_payloads_and_settings_rollback(self):
        import kokerpro_web
        from config import CONFIG

        client = kokerpro_web.app.test_client()
        # Non-dict JSON list on /classify and /chat returns 400 instead of 500 AttributeError
        r1 = client.post("/classify", data='["list"]', content_type="application/json")
        self.assertEqual(r1.status_code, 400)

        r2 = client.post("/chat", data='["list"]', content_type="application/json")
        self.assertEqual(r2.status_code, 400)

        r3 = client.post("/chat", data='{"history": ["not-a-dict"]}', content_type="application/json")
        self.assertEqual(r3.status_code, 400)

        # Failed save_settings() rolls back in-memory CONFIG in Flask /settings
        orig_theme = CONFIG.get("active_theme", "cyberpunk")
        CONFIG["active_theme"] = "flask_theme_before"
        try:
            with patch("kokerpro_web.save_settings", return_value=False):
                r4 = client.post(
                    "/settings",
                    data=json.dumps({"active_theme": "flask_unsaved"}),
                    content_type="application/json",
                )
            self.assertEqual(r4.status_code, 500)
            self.assertEqual(CONFIG["active_theme"], "flask_theme_before")
        finally:
            CONFIG["active_theme"] = orig_theme


class TestVaultRAGAndLoggerRound2(unittest.TestCase):
    """REGRESSION GUARD: `auto_logger`, `agentic_rag`, `cognitive_auditor`, `vault`, `vault_explorer`, `vault_upgrade`."""

    def test_auto_logger_enum_category_bare_filename_and_non_dict_stats(self):
        import auto_logger

        with tempfile.TemporaryDirectory() as tmpdir:
            prev_cwd = os.getcwd()
            os.chdir(tmpdir)
            try:
                with patch.object(auto_logger, "JOURNAL_PATH", "bare_journal.jsonl"):
                    auto_logger.journal_event(auto_logger.EventCategory.SESSION, "started")
                    with open("bare_journal.jsonl", "a", encoding="utf-8") as f:
                        f.write("null\n[1, 2, 3]\n")
                    events = auto_logger.get_session_events(category="session")
                    self.assertEqual(len(events), 1)
                    self.assertEqual(events[0]["category"], "session")
                    stats = auto_logger.get_session_stats()
                    self.assertEqual(stats["total_events"], 1)
                    self.assertEqual(stats["by_category"].get("session"), 1)
            finally:
                os.chdir(prev_cwd)

    def test_agentic_rag_expand_graph_catches_sqlite_error(self):
        from agentic_rag import AgenticRAGEngine

        rag = AgenticRAGEngine()
        with patch("agentic_rag.memory_vault") as mock_mv:
            mock_mv.traverse_subgraph.side_effect = sqlite3.OperationalError("database is locked")
            out = rag.expand_graph_context([{"id": 1, "source": "core", "content": "alpha", "score": 0.9}])
            self.assertEqual(out, [])

    def test_cognitive_auditor_non_dict_json_and_float_confidence(self):
        import cognitive_auditor

        logs = []
        # Non-dict JSON array must not crash with AttributeError
        cognitive_auditor._process_audit_result('["not", "dict"]', logs.append)
        self.assertTrue(any("No actionable data" in m for m in logs))

        # Float string confidence_score ("85.5") inserts cleanly
        cognitive_auditor.ensure_agency_tables()
        logs.clear()
        payload = json.dumps({
            "biases": [{"bias_type": "Anchoring", "confidence_score": "85.5", "description": "desc"}, "bad_item"],
            "growths": [{"event_description": "grew", "energy_shift": "0.5"}, 123],
        })
        cognitive_auditor._process_audit_result(payload, logs.append)
        self.assertTrue(any("1 bias(es), 1 growth event(s)" in m for m in logs))

    def test_vault_sessions_fresh_start_delete_active_and_leaderboard_metrics(self):
        import memory_vault
        import vault.sessions as vs

        sid = vs.start_new_session()
        self.assertEqual(vs.get_current_session_id(), sid)
        vs.delete_session(sid)
        # Deleting active session invalidates cached _current_session_id so next call creates a fresh one
        sid2 = vs.get_current_session_id()
        self.assertNotEqual(sid, sid2)

        # Persona A/B leaderboard tracks 'A', 'B', 'tie', losses, and win_rate
        vs.record_persona_vote("p1", "Alpha", "Beta", winner="A")
        vs.record_persona_vote("p2", "Alpha", "Beta", winner="B")
        vs.record_persona_vote("p3", "Alpha", "Beta", winner="tie")

        for lb in (vs.get_persona_leaderboard(), memory_vault.get_persona_leaderboard()):
            by_name = {row["persona"]: row for row in lb}
            self.assertEqual(by_name["Alpha"]["wins"], 1)
            self.assertEqual(by_name["Alpha"]["losses"], 1)
            self.assertEqual(by_name["Alpha"]["ties"], 1)
            self.assertEqual(by_name["Alpha"]["total"], 3)
            self.assertAlmostEqual(by_name["Alpha"]["win_rate"], round(1 / 3, 4))

    def test_vault_graph_legacy_rowid_and_boolean_subject_rejected(self):
        import vault.graph as vg

        with self.assertRaises(ValueError):
            vg.store_semantic_triple(True, "USES", "Python")
        with self.assertRaises(ValueError):
            vg.store_semantic_triple("Kokertech", "USES", False)

        res = vg.store_semantic_triple("NodeSubj", "USES", "NodeObj")
        self.assertIn("source_id", res)
        sub = vg.traverse_subgraph(res["source_id"], max_hops=1)
        self.assertGreaterEqual(len(sub["nodes"]), 2)
        self.assertTrue(all("id" in lk and lk["id"] is not None for lk in sub["links"]))

    def test_vault_upgrade_uses_dynamic_db_path(self):
        import config
        import vault_upgrade

        with tempfile.TemporaryDirectory() as tmpdir:
            dyn_db = os.path.join(tmpdir, "dyn_vault.db")
            conn = sqlite3.connect(dyn_db, timeout=15.0)
            try:
                conn.execute("CREATE TABLE core_memories (id INTEGER PRIMARY KEY, content TEXT)")
                conn.commit()
            finally:
                conn.close()

            with patch.dict(config.CONFIG, {"db_path": dyn_db, "freeform_mode": False, "mock_mode": False}):
                vault_upgrade.upgrade_schema()

            conn = sqlite3.connect(dyn_db, timeout=15.0)
            try:
                cols = {r[1] for r in conn.execute("PRAGMA table_info(core_memories)").fetchall()}
            finally:
                conn.close()
            self.assertIn("tags", cols)
            self.assertIn("metadata", cols)


class TestServicesHardwareAndPluginsRound2(unittest.TestCase):
    """REGRESSION GUARD: `copilot_features`, `action_replay`, `model_registry`, `services`, and `plugins`."""

    def test_screen_capture_closes_mss_and_vision_analyzer_passes_max_tokens(self):
        from copilot_features import ScreenCapture, VisionAnalyzer

        with tempfile.TemporaryDirectory() as tmpdir:
            mock_sct = Mock()
            mock_sct.monitors = [{}, {"left": 0, "top": 0, "width": 10, "height": 10}]
            mock_img = Mock(rgb=b"\x00" * 300, size=(10, 10))
            mock_sct.grab.return_value = mock_img
            with patch("mss.MSS", return_value=mock_sct), patch("mss.tools.to_png"):
                sc = ScreenCapture(tmpdir)
                sc.capture(monitor_index=-2)
            mock_sct.close.assert_called_once()

            img_file = os.path.join(tmpdir, "sample.png")
            from PIL import Image

            im = Image.new("RGBA", (8, 8), (255, 0, 0, 255))
            im.save(img_file)
            im.close()

            mock_prov = Mock()
            mock_prov.chat_completion.return_value = {"content": "red square", "error": None}
            with patch("copilot_features.get_provider", return_value=mock_prov) as mock_gp:
                va = VisionAnalyzer(provider_name="local_llm", model_name="llava")
                ans = va.analyze(img_file, max_tokens=256)
            self.assertEqual(ans, "red square")
            mock_gp.assert_called_once_with("local_llm")
            self.assertEqual(mock_prov.chat_completion.call_args.kwargs["max_tokens"], 256)

    def test_action_replay_and_model_registry_ignore_non_dict_entries(self):
        import action_replay
        import model_registry

        with tempfile.TemporaryDirectory() as tmpdir:
            rp = os.path.join(tmpdir, "replay.jsonl")
            with open(rp, "w", encoding="utf-8") as f:
                f.write('null\n["bad"]\n{"hash": "abc", "response": {"ok": 1}}\n')
            self.assertEqual(action_replay._find_replay("abc", rp), {"ok": 1})

        fake_events = [
            "corrupt_event",
            {"data": "model tokens_per_second string"},
            {"data": {"model": "qwen", "tokens_per_second": 42.5}},
        ]
        with patch("auto_logger.get_session_events", return_value=fake_events):
            hist = model_registry.get_benchmark_history()
        self.assertEqual(len(hist), 1)
        self.assertEqual(hist[0]["model"], "qwen")

    def test_services_guards_prompt_xml_speculative_fallback_and_multi_import_ast(self):
        from services.code_intelligence import CodeIntelligence
        from services.context_service import ContextService
        from services.history_service import HistoryService
        from services.prompt_service import PromptService
        from services.settings_cache_service import SettingsCacheService, _DEFAULT_MODEL
        from services.speculative_service import SpeculativeDraftEngine

        # PromptService XML preserves inline child tags and ignores non-dict JSON tool calls
        parsed = PromptService.parse_ai(
            "<response><thinking>plan</thinking><final_output>Hello <b>world</b>! [1, 2]</final_output></response>"
        )
        self.assertIn("<b>world</b>", parsed["final"])
        self.assertIsNone(parsed["command"])
        self.assertEqual(PromptService.parse_tool_calls("<<TOOL_CALL: [1, 2]>> <<TOOL_CALL: null>>"), [])

        # HistoryService strips <think> blocks and tolerates non-dict app_settings.json
        with tempfile.TemporaryDirectory() as tmpdir:
            # SettingsCacheService & ContextService non-dict JSON resilience
            scs = SettingsCacheService(tmpdir)
            self.assertIn("No specific", scs.load_user_profile(cached_json_reader=lambda _p: ["bad"]))
            self.assertEqual(scs.load_target_model(cached_json_reader=lambda _p: ["bad"])[0], _DEFAULT_MODEL)
            cs = ContextService(tmpdir)
            self.assertIn("No specific", cs.load_user_profile(lambda _p: "not-a-dict"))

            with open(os.path.join(tmpdir, "app_settings.json"), "w", encoding="utf-8") as f:
                f.write('["not_a_dict"]')
            hs = HistoryService()
            hs.workspace = tmpdir
            hs.summary_file = os.path.join(tmpdir, "context_summary.txt")
            hs.history = [
                {"role": "user", "content": f"detailed conversation message {i} " * 8}
                for i in range(6)
            ]
            fake_psvc = MagicMock()
            fake_psvc.execute_with_fallback.return_value = (
                {"content": "<think>secret reasoning</think>Clean summary.", "error": None},
                "local_llm",
            )
            hs.summarize_and_evict(
                log=lambda _m: None,
                provider_svc=fake_psvc,
                episodic_store=lambda **_kw: None,
                session_id_fn=lambda: "s1",
                model_lookup=lambda: "qwen3",
            )
            self.assertIn("Clean summary.", hs.compressed_context_summary)
            self.assertNotIn("secret reasoning", hs.compressed_context_summary)

            # CodeIntelligence records all modules in multi-target `import os, sys, json`
            py_path = os.path.join(tmpdir, "multi_imp.py")
            with open(py_path, "w", encoding="utf-8") as f:
                f.write("import os, sys as _sys, json\n")
            ci = CodeIntelligence(tmpdir)
            ast_res = ci.analyze_ast("multi_imp.py")
            mods = [i["module"] for i in ast_res["imports"]]
            self.assertEqual(mods, ["os", "sys", "json"])

        # SpeculativeDraftEngine falls back to draft when verifier returns error dict or empty content
        spec = SpeculativeDraftEngine()
        draft_p = MagicMock()
        draft_p.chat_completion.return_value = {"content": "Solid draft answer", "error": None}
        ver_p = MagicMock()
        ver_p.chat_completion.return_value = {"content": "", "error": "Verifier timeout"}
        with patch("services.speculative_service.get_provider", side_effect=[draft_p, ver_p]):
            s_out = spec.draft_and_verify("Explain X", draft_model="d", verifier_model="v")
        self.assertEqual(s_out["final"], "Solid draft answer")
        self.assertFalse(s_out["verified"])

    def test_plugins_bool_parsing_node_zero_warning_scope_and_mcp_null_content(self):
        from plugins import delete_file, extract_audio, link_nodes, list_files, mcp_client

        with tempfile.TemporaryDirectory() as tmpdir:
            victim = os.path.join(tmpdir, "keep_me.txt")
            with open(victim, "w", encoding="utf-8") as f:
                f.write("important")
            with patch.object(delete_file, "WORKSPACE_DIR", tmpdir):
                res = delete_file.execute({
                    "path": "keep_me.txt",
                    "permanent": "true",
                    "confirmed": "false",
                })
            self.assertIn("requires explicit user confirmation", res)
            self.assertTrue(os.path.exists(victim))

            # list_files dirs_first="false" parses as False
            os.makedirs(os.path.join(tmpdir, "z_dir"), exist_ok=True)
            with open(os.path.join(tmpdir, "a_file.txt"), "w", encoding="utf-8") as f:
                f.write("a")
            with patch.object(list_files, "WORKSPACE_DIR", tmpdir):
                lf_out = list_files.execute({"path": "", "dirs_first": "false"})
            self.assertLess(lf_out.index("a_file.txt"), lf_out.index("z_dir"))

            # extract_audio scopes warnings.filterwarnings inside catch_warnings
            wav = os.path.join(tmpdir, "clip.wav")
            with open(wav, "wb") as f:
                f.write(b"RIFF")
            fake_whisper = MagicMock()
            fake_whisper.load_model.return_value.transcribe.return_value = {"text": "hello"}
            before_filters = list(warnings.filters)
            with patch.object(extract_audio, "WORKSPACE_DIR", tmpdir), patch.dict(
                "sys.modules", {"whisper": fake_whisper}
            ):
                tr = extract_audio.execute({"path": "clip.wav"})
            self.assertIn("hello", tr)
            self.assertEqual(warnings.filters, before_filters)

        # link_nodes accepts integer ID 0 and rejects booleans
        with patch("plugins.link_nodes.memory_vault.link_memories") as mock_link:
            ok_zero = link_nodes.execute({"source_id": 0, "target_id": 1, "relationship_type": "USES"})
            self.assertIn("✅", ok_zero)
            mock_link.assert_called_once_with(0, 1, relationship_type="USES")
            bad_bool = link_nodes.execute({"source_id": True, "target_id": 1})
            self.assertIn("Missing", bad_bool)

        # plugins.mcp_client handles content=None without TypeError
        fake_cli = MagicMock()
        fake_cli.call_tool.return_value = {"content": None, "isError": True}
        with patch("mcp_client.get_mcp_client", return_value=fake_cli):
            mcp_res = mcp_client.execute({"action": "MCP_CALL", "server": "s1", "tool": "t1"})
        self.assertIn("[ERROR]", mcp_res)


class TestDesktopUICLIAndScriptsRound2(unittest.TestCase):
    """REGRESSION GUARD: PyQt6 thread-affinity, UI tab handlers, CLI Rich markup, and scripts."""

    def test_off_thread_audit_dispatch_never_calls_widget_slot_on_worker_thread(self):
        from app_lifecycle import AppLifecycleMixin
        from tabs.context import DashboardContext

        called_threads = []
        emitted = []

        class _Sig:
            def emit(self, msg):
                emitted.append((threading.current_thread().name, msg))

        class _Owner(AppLifecycleMixin):
            def __init__(self):
                self.audit_signal = _Sig()

            def log_to_audit(self, msg, **_kw):
                called_threads.append(threading.current_thread().name)

        owner = _Owner()
        ctx = DashboardContext(log_to_audit=owner.log_to_audit, audit_signal=owner.audit_signal)

        def _worker():
            owner._safe_emit_audit("from lifecycle worker")
            ctx.log("from context worker")

        t = threading.Thread(target=_worker, name="BgAuditWorker")
        t.start()
        t.join(timeout=5)

        self.assertEqual(called_threads, [])
        self.assertEqual(len(emitted), 2)

    def test_qt_tabs_persona_ab_scheduled_rlhf_doc_pipeline_mcp_and_vault_explorer(self):
        from PyQt6.QtWidgets import QLabel, QLineEdit, QListWidget, QTableWidget, QTextEdit
        import memory_vault
        from onboarding_wizard import TTSTestPage, is_first_run
        from tabs.document_pipeline_tab import DocumentPipelineTabMixin
        from tabs.mcp_client_tab import MCPClientTabMixin
        from tabs.persona_ab_tab import PersonaABTestingTabMixin
        from tabs.rlhf_trainer_tab import RLHFTrainerTabMixin
        from tabs.theme_builder_tab import load_custom_themes
        from vault_explorer import InteractiveNode

        # 1. Persona A/B tab renders live SQLite votes without KeyError('losses')
        memory_vault.record_persona_vote("prompt", "PersonaOne", "PersonaTwo", winner="A")
        ab = PersonaABTestingTabMixin()
        ab.ab_leaderboard_table = QTableWidget(0, 6)
        ab.ab_history_text = QTextEdit()
        ab.ab_history_count = QLabel()
        ab._refresh_ab_leaderboard()
        self.assertGreaterEqual(ab.ab_leaderboard_table.rowCount(), 2)
        self.assertNotIn("Error", ab.ab_leaderboard_table.item(0, 0).text())

        # 2. DocumentPipelineTabMixin strips full variation-selector emoji ('🖼️') cleanly
        dp = DocumentPipelineTabMixin()
        dp.pipeline_file_list = QListWidget()
        dp.pipeline_file_list.addItem("🖼️ photo.png")
        res_obj = Mock(status="success")
        dp._update_file_list_status([res_obj])
        updated_label = dp.pipeline_file_list.item(0).text()
        self.assertEqual(updated_label, "✅ photo.png")
        self.assertNotIn("\ufe0f", updated_label)

        # 3. InteractiveNode tolerates NULL node_type and content from SQLite
        node = InteractiveNode(0, 0, 15, 1, None, None, None)
        self.assertIn("FACT", node.toolTip())

        # 4. Onboarding is_first_run & custom themes tolerate non-dict JSON
        with tempfile.TemporaryDirectory() as tmpdir:
            bad_json = os.path.join(tmpdir, "bad.json")
            with open(bad_json, "w", encoding="utf-8") as f:
                f.write('["not", "dict"]')
            with patch("onboarding_wizard.SETTINGS_PATH", bad_json):
                self.assertTrue(is_first_run())
            with patch("tabs.theme_builder_tab._get_custom_themes_path", return_value=bad_json):
                self.assertEqual(load_custom_themes(), {})

            # 5. RLHF import rejects non-dict JSON root cleanly with warning dialog
            rlhf = RLHFTrainerTabMixin()
            with patch("PyQt6.QtWidgets.QFileDialog.getOpenFileName", return_value=(bad_json, "")), patch(
                "PyQt6.QtWidgets.QMessageBox.warning"
            ) as mock_warn:
                RLHFTrainerTabMixin._rlhf_import_dataset(rlhf)
            mock_warn.assert_called_once()

        # 6. TTSTestPage.initializePage stops probe VoiceOutput instance immediately
        page = TTSTestPage()
        fake_vo = Mock()
        with patch("copilot_features.VoiceOutput", return_value=fake_vo):
            page.initializePage()
        fake_vo.stop.assert_called_once()

        # 7. MCPClientTabMixin rejects non-dict JSON args & handles null inputSchema
        from PyQt6.QtCore import Qt
        from PyQt6.QtWidgets import QTableWidgetItem

        mcp_tab = MCPClientTabMixin()
        mcp_tab._mcp_table = QTableWidget(1, 5)
        srv_item = QTableWidgetItem("srv")
        srv_item.setData(Qt.ItemDataRole.UserRole, "srv")
        mcp_tab._mcp_table.setItem(0, 0, srv_item)
        mcp_tab._mcp_table.setCurrentCell(0, 0)
        mcp_tab._mcp_detail_text = QTextEdit()
        mcp_tab._mcp_call_tool_input = QLineEdit("echo")
        mcp_tab._mcp_call_args_input = QLineEdit("[1, 2, 3]")
        with patch("PyQt6.QtWidgets.QMessageBox.warning") as mock_mcp_warn:
            mcp_tab._mcp_call_tool()
        mock_mcp_warn.assert_called_once()

    def test_scheduled_action_marks_error_prefixed_plugin_output_as_failed(self):
        from tabs.scheduled_actions_tab import ScheduledActionsTabMixin

        sa = ScheduledActionsTabMixin()
        sa._sa_tasks_in_flight = set()
        sa._sa_refresh_tasks = Mock()
        sa._sa_result_label = Mock()
        sa.context = Mock()
        with tempfile.TemporaryDirectory() as tmpdir:
            db_p = os.path.join(tmpdir, "sched.db")
            sa._sa_get_db_path = lambda: db_p
            sa._sa_ensure_table()
            conn = sqlite3.connect(db_p, timeout=15.0)
            try:
                cur = conn.execute(
                    "INSERT INTO scheduled_tasks (name, action, params, interval_seconds) VALUES (?, ?, ?, ?)",
                    ("fail_job", "TEST_FAIL_PLUGIN", '["non_dict_params"]', 60),
                )
                tid = cur.lastrowid
                conn.commit()
            finally:
                conn.close()

            fake_plugin = Mock()
            fake_plugin.execute.return_value = "❌ Failed to execute task"
            fake_reg = Mock(plugins={"TEST_FAIL_PLUGIN": fake_plugin}, disabled=set())
            with patch("plugin_registry.registry", fake_reg), patch(
                "tabs.scheduled_actions_tab.threading.Thread"
            ) as mock_thread:
                mock_thread.side_effect = lambda target, **_kw: Mock(start=target)
                sa._sa_run_task({
                    "id": tid,
                    "name": "fail_job",
                    "action": "TEST_FAIL_PLUGIN",
                    "params": '["non_dict_params"]',
                    "interval_seconds": 60,
                })

            sa.context.log.assert_called_once()
            self.assertIn("❌ TEST_FAIL_PLUGIN failed", sa.context.log.call_args[0][0])
            self.assertIn("❌ TEST_FAIL_PLUGIN failed", sa._sa_result_label.setText.call_args[0][0])

    def test_cli_rich_markup_escape_and_sql_query_only_and_backup_restore_guards(self):
        from cli import commands, diff_viewer, formatting
        from scripts import assert_no_new_silent_catches, restore_session_chats_backup

        # Rich markup escaping survives unmatched closing/style tags like [/bad]
        buf = io.StringIO()
        test_console = formatting.SafeConsole(file=buf, theme=formatting._PRESET_THEMES["dark"], highlight=False)
        with patch.object(formatting, "console", test_console):
            formatting.print_search_results(
                [{"file": "a[/system].py", "line": 1, "text": "x = arr[/bad]"}],
                pattern="arr[/bad]",
            )
            formatting.print_memory_results([(1, "fact", "note with [/system] tag")])
            formatting.print_log_entries(["2026-01-01 [/timestamp] crash"], "app[/system]")
        diff_viewer.render_diff("--- a/x\n+++ b/x\n@@ -1 +1 @@\n-old\n+new\n", title="fix[/green]", console_override=test_console)
        self.assertIn("arr", buf.getvalue())

        # /sql handles '#' in workspace directory and enforces PRAGMA query_only = ON
        with tempfile.TemporaryDirectory(prefix="ws#hash_") as tmpdir:
            db_p = os.path.join(tmpdir, "kokertech_vault.db")
            conn = sqlite3.connect(db_p, timeout=15.0)
            try:
                conn.execute("CREATE TABLE t (x INT)")
                conn.execute("INSERT INTO t VALUES (7)")
                conn.commit()
            finally:
                conn.close()

            with patch.object(commands, "console", test_console), patch.object(
                commands, "print_error"
            ) as mock_err:
                commands.cmd_sql("SELECT x FROM t", {"workspace": tmpdir})
                mock_err.assert_not_called()

        # restore_session_chats_backup rejects '.' and '..' paths
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            self.assertFalse(restore_session_chats_backup.is_path_safe(".", root))
            self.assertFalse(restore_session_chats_backup.is_path_safe("", root))
            self.assertFalse(restore_session_chats_backup.is_path_safe("../outside.txt", root))
            self.assertTrue(restore_session_chats_backup.is_path_safe("chats/s1.json", root))

        # assert_no_new_silent_catches honors justification comment on line 1-2 handler
        with tempfile.TemporaryDirectory() as tmpdir:
            top_py = Path(tmpdir) / "top_handler.py"
            top_py.write_text(
                "try:\n    x = 1\nexcept ValueError:  # graceful fallback: top-of-file test\n    pass\n",
                encoding="utf-8",
            )
            with patch.object(assert_no_new_silent_catches, "REPO", Path(tmpdir)), patch.object(
                assert_no_new_silent_catches, "targets", return_value=[top_py]
            ):
                sites = assert_no_new_silent_catches.silent_sites()
            self.assertEqual(sites, [])


if __name__ == "__main__":
    unittest.main()
