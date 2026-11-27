"""Regression tests for full-repo audit bug fixes."""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class TestCoreAndServicesAuditFixes(unittest.TestCase):
    """Regression coverage for controller, config, and service-layer bug fixes."""

    def test_validate_json_serialisable_config_repairs_without_silent_pass(self):
        import config

        sample = {
            "vram_limit_mb": {1, 2, 3},
            "custom_nonserializable": Path("foo"),
            "active_theme": "Cyberpunk Neon",
        }
        repairs = config.validate_json_serialisable_config(sample)
        repaired_keys = {r[0] for r in repairs}
        self.assertEqual(repaired_keys, {"vram_limit_mb", "custom_nonserializable"})
        self.assertEqual(sample["vram_limit_mb"], config.CONFIG_DEFAULTS["vram_limit_mb"])
        self.assertNotIn("custom_nonserializable", sample)
        self.assertEqual(sample["active_theme"], "Cyberpunk Neon")

    def test_controller_inject_skill_policy_blocks_path_traversal(self):
        from kokertechController import KokertechController
        from services.skill_service import SkillService

        with tempfile.TemporaryDirectory() as tmpdir:
            outside_skill = os.path.join(tmpdir, "SKILL.md")
            with open(outside_skill, "w", encoding="utf-8") as f:
                f.write("SECRET OUTSIDE SKILL")
            ws = os.path.join(tmpdir, "ws", "sub", "leaf")
            os.makedirs(ws, exist_ok=True)
            skill_svc = SkillService()
            skill_svc.set_workspace(ws)
            stub = type("Stub", (), {"workspace": ws, "_skill_svc": skill_svc})()
            out = KokertechController._inject_skill_policy(stub, "BASE", "../../..")
            self.assertEqual(out, "BASE")
            self.assertNotIn("SECRET OUTSIDE SKILL", out)

    def test_provider_service_load_target_model_handles_non_dict_json(self):
        from services.provider_service import ProviderService

        with tempfile.TemporaryDirectory() as tmpdir:
            p = os.path.join(tmpdir, "app_settings.json")
            with open(p, "w", encoding="utf-8") as f:
                json.dump(["not", "a", "dict"], f)
            svc = ProviderService(workspace=tmpdir)
            self.assertEqual(svc.load_target_model(), "")

    def test_tool_use_agent_retry_closure_isolation_and_zero_retries(self):
        from services.tool_use_agent import ToolUseAgent

        agent = ToolUseAgent(provider_name="local_llm", model="test")
        # Zero retries must still return a string error or result, never None
        with patch("plugin_registry.registry.execute_command", return_value="ok-zero"):
            res0 = agent._run_one_tool({"action": "TEST"}, tool_timeout=2, max_retries=0)
        self.assertEqual(res0, "ok-zero")

        # Attempt 1 times out and finishes late during attempt 2: must not overwrite attempt 2's output
        call_num = {"n": 0}
        allow_late_finish = threading.Event()

        def _fake_exec(_intent):
            call_num["n"] += 1
            if call_num["n"] == 1:
                allow_late_finish.wait(timeout=2.0)
                return "STALE_ATTEMPT_1"
            allow_late_finish.set()
            time.sleep(0.05)
            return "FRESH_ATTEMPT_2"

        with patch("plugin_registry.registry.execute_command", side_effect=_fake_exec):
            with patch("services.tool_use_agent.time.sleep"):
                out = agent._run_one_tool({"action": "TEST"}, tool_timeout=0.05, max_retries=2)
        self.assertEqual(out, "FRESH_ATTEMPT_2")

    def test_command_policy_guard_format_word_and_indirect_ast_builtins(self):
        from services.tool_execution_service import CommandPolicyGuard, RiskLevel
        from services.tool_use_agent import ToolUseAgent

        # English word 'format' and Python .format() must be SAFE
        r_word, _ = CommandPolicyGuard.screen_command("echo please format output nicely")
        self.assertEqual(r_word, RiskLevel.SAFE)
        r_py, _ = CommandPolicyGuard.screen_python_code("msg = 'hello {}'.format('world')\nprint(msg)")
        self.assertEqual(r_py, RiskLevel.SAFE)

        # Actual disk format command remains DESTRUCTIVE
        r_disk, _ = CommandPolicyGuard.screen_command("format C: /q")
        self.assertEqual(r_disk, RiskLevel.DESTRUCTIVE)

        # Indirect builtin references and __class__/__base__ traversal must be DESTRUCTIVE
        for bad_code in (
            "f = eval\nf('1+1')",
            "list(map(eval, ['1+1']))",
            "x = ().__class__.__base__",
        ):
            risk, _ = CommandPolicyGuard.screen_python_code(bad_code)
            self.assertEqual(risk, RiskLevel.DESTRUCTIVE, msg=f"Expected DESTRUCTIVE for: {bad_code}")

        # Non-code source path must not false-positive as Python SyntaxError, while malicious content is caught
        self.assertFalse(ToolUseAgent._is_destructive_tool({"action": "READ_FILE", "source": "notes/todo.md"}))
        self.assertFalse(ToolUseAgent._is_destructive_tool({"action": "STORE_MEMORY", "content": "Use JSON format"}))
        self.assertTrue(
            ToolUseAgent._is_destructive_tool(
                {"action": "CUSTOM_TOOL", "cmd": "echo safe", "content": "format D: /q"}
            )
        )

    def test_hook_bus_guards_generate_docx_and_read_excel_secret_paths(self):
        from config import WORKSPACE_DIR
        from services.hook_bus import workspace_containment_hook

        err_docx = workspace_containment_hook(
            "GENERATE_DOCX", {"filename": os.path.join(WORKSPACE_DIR, "config.py")}
        )
        self.assertIsNotNone(err_docx)
        err_excel = workspace_containment_hook(
            "READ_EXCEL", {"path": os.path.join(WORKSPACE_DIR, "Backups", "snap.csv")}
        )
        self.assertIsNotNone(err_excel)


class TestVaultAndUIAuditFixes(unittest.TestCase):
    """Regression coverage for vault pool, cleaner, sanitizer, and tab fixes."""

    def test_memory_vault_clear_pool_closes_worker_thread_connections(self):
        import memory_vault

        worker_conn_holder = []

        def _worker():
            with memory_vault.get_conn() as c:
                c.execute("SELECT 1").fetchone()
                worker_conn_holder.append(c)

        t = threading.Thread(target=_worker)
        t.start()
        t.join(timeout=5.0)
        self.assertEqual(len(worker_conn_holder), 1)
        memory_vault._clear_connection_pool()
        with self.assertRaises(sqlite3.ProgrammingError):
            worker_conn_holder[0].execute("SELECT 1")

    def test_vault_cleaner_resets_session_and_vector_cache(self):
        import memory_vault
        import vault_cleaner

        memory_vault.ensure_tables_exist()
        mid = memory_vault.store_memory("vault cleaner test item", node_type="fact")
        self.assertIsInstance(mid, int)
        _ = memory_vault.get_current_session_id()
        self.assertIsNotNone(memory_vault._current_session_id)

        vault_cleaner.run()
        self.assertIsNone(memory_vault._current_session_id)

    def test_visualize_graph_truncate_handles_none(self):
        import visualize_graph

        self.assertEqual(visualize_graph._truncate(None), "")
        self.assertEqual(visualize_graph._truncate("short"), "short")

    def test_html_sanitizer_preserves_entities_idempotently(self):
        from html_sanitizer import sanitize_html

        saved_qt_html = "<p>Code: <code>a &lt; b &amp;&amp; c &gt; d</code>&nbsp;ok</p>"
        once = sanitize_html(saved_qt_html)
        twice = sanitize_html(once)
        self.assertEqual(once, twice)
        self.assertIn("&lt;", twice)
        self.assertNotIn("&amp;lt;", twice)

        # Entity-encoded javascript: scheme inside href must still be blocked
        xss = '<a href="&#x6a;avascript:alert(1)">click</a>'
        self.assertIn("#blocked", sanitize_html(xss, allow_tags=["a"]))

    def test_rag_tab_uses_action_send_prompt_and_mini_hud_clears_chat_display(self):
        from tabs.cognitive_agency_tab import CognitiveAgencyTabMixin
        from tabs.mini_hud import MiniHudDialog
        from tabs.rag_tab import RagTabMixin

        rag_obj = RagTabMixin()
        rag_obj.rag_query_input = MagicMock()
        rag_obj.rag_query_input.text.return_value = "test question"
        rag_obj.rag_preview = MagicMock()
        rag_obj.txt_input = MagicMock()
        rag_obj.action_send_prompt = MagicMock()
        with patch("tabs.rag_tab.QTimer.singleShot"):
            rag_obj._run_rag_query()
        rag_obj.action_send_prompt.assert_called_once()

        hud_dummy = MagicMock()
        hud_dummy._parent = type(
            "DashStub",
            (),
            {"chat_display": MagicMock(), "code_registry": {"b1": "print(1)"}},
        )()
        hud_dummy.status_label = MagicMock()
        hud_dummy.hide_hud = MagicMock()
        MiniHudDialog._execute_clear_chat(hud_dummy)
        hud_dummy._parent.chat_display.clear.assert_called_once()
        self.assertEqual(hud_dummy._parent.code_registry, {})

        ca = CognitiveAgencyTabMixin()
        ca.available_models = [{"id": "local-7b"}]
        ca._discovery_status = "ok"
        ca._discovery_diagnostic = ""
        ca.models_status_label = MagicMock()
        ca.models_table = MagicMock()
        ca._refresh_available_models()
        self.assertIn("1 online", ca.models_status_label.setText.call_args[0][0])


class TestWebMcpWorkflowCliAndScriptFixes(unittest.TestCase):
    """Regression coverage for MCP, plugins, workflow, acoustic, git, CLI, and backup fixes."""

    def test_mcp_ssrf_regex_word_boundaries_and_null_content(self):
        import mcp_client

        self.assertIsNone(
            mcp_client._EMBEDDED_SSRF_HOST_RE.search("ec2-210-12-34-56.compute-1.amazonaws.com")
        )
        self.assertIsNotNone(mcp_client._EMBEDDED_SSRF_HOST_RE.search("10-12-34-56.nip.io"))

        mgr = mcp_client.MCPClientManager()
        fake_conn = MagicMock()
        fake_conn.connected = True
        fake_conn.tools = [{"name": "img_tool", "description": "returns image"}]
        fake_conn.call_tool.return_value = {"content": [{"type": "image", "text": None}]}
        mgr.servers["srv"] = fake_conn
        fake_reg = type("Reg", (), {"plugins": {}, "metadata": {}, "schemas": {}, "disabled": set()})()
        with patch("plugin_registry.registry", fake_reg):
            mgr.sync_to_registry()
        self.assertEqual(fake_reg.plugins["MCP_SRV_IMG_TOOL"]({}), "")

    def test_mcp_server_allows_lan_bound_with_valid_api_key(self):
        from config import CONFIG
        from mcp_server import _MCPHandler

        handler = _MCPHandler.__new__(_MCPHandler)
        all_ifaces = "0.0.0.0"  # noqa: S104
        handler.server = type("Srv", (), {"server_address": (all_ifaces, 8765)})()
        handler.headers = {"Host": "192.168.1.25:8765", "Authorization": "Bearer secret-lan-token"}
        with patch.dict(CONFIG, {"mcp_api_key": "secret-lan-token", "mcp_require_api_key": True}):
            allowed, code, _ = handler._authenticate()
        self.assertTrue(allowed)
        self.assertEqual(code, 200)

        handler.headers = {"Host": "192.168.1.25:8765", "Authorization": "Bearer wrong"}
        with patch.dict(CONFIG, {"mcp_api_key": "secret-lan-token", "mcp_require_api_key": True}):
            allowed2, code2, _ = handler._authenticate()
        self.assertFalse(allowed2)
        self.assertEqual(code2, 401)

    def test_plugin_string_booleans_and_crew_subagent_kwarg(self):
        from crew_integration import CrewOrchestrator
        from plugins import capture_screen, rename_file, write_file

        self.assertFalse(rename_file._as_bool("false", default=True))
        self.assertFalse(write_file._as_bool("0", default=True))
        self.assertFalse(capture_screen._as_bool("no", default=True))
        self.assertTrue(rename_file._as_bool("true", default=False))

        orch = CrewOrchestrator()
        fake_agent = MagicMock()
        fake_agent.execute.return_value = "done"
        with patch("sub_agents.SubAgent", return_value=fake_agent) as mock_sa:
            res = orch._run_fallback("build feature", ["Coder"])
        mock_sa.assert_called_once_with(persona="Coder")
        self.assertIn("done", res)

    def test_docker_sandbox_cleans_temp_dir_on_run_failure(self):
        import docker_sandbox

        created_dirs = []
        real_mkdtemp = tempfile.mkdtemp

        def _spy_mkdtemp(*args, **kwargs):
            d = real_mkdtemp(*args, **kwargs)
            created_dirs.append(d)
            return d

        fake_client = MagicMock()
        fake_client.containers.run.side_effect = RuntimeError("daemon boom")
        fake_docker = MagicMock()
        fake_docker.from_env.return_value = fake_client

        cfg = docker_sandbox.SandboxConfig(image="python:3.11-slim")
        with patch.dict("sys.modules", {"docker": fake_docker}):
            with patch("docker_sandbox._try_pull_image", return_value=True):
                with patch("tempfile.mkdtemp", side_effect=_spy_mkdtemp):
                    with self.assertRaises(RuntimeError):
                        docker_sandbox._execute_in_docker("print(1)", cfg)
        self.assertEqual(len(created_dirs), 1)
        self.assertFalse(os.path.exists(created_dirs[0]))

    def test_workflow_yaml_blank_lines_topological_resume_and_html_escape(self):
        import workflow_engine as we

        yaml_src = (
            "name: demo\n"
            "steps:\n"
            "  - name: step_b\n"
            "    plugin: ECHO\n"
            "    depends_on: [step_a]\n"
            "\n"
            "  # comment between steps\n"
            "  - name: step_a\n"
            "    plugin: ECHO\n"
        )
        wf = we.parse_yaml(yaml_src)
        self.assertEqual(len(wf.steps), 2)

        sr = we.StepResult(step_name="<img onerror=1>", status="failed", error="<script>x</script>")
        wr = we.WorkflowResult(workflow_name="w", overall="failed", steps=[sr])
        html_out = we.format_workflow_canvas(wr)
        self.assertNotIn("<script>", html_out)
        self.assertIn("&lt;img onerror=1&gt;", html_out)

    def test_discovery_http_error_acoustic_abbreviations_and_empty_wake_word(self):
        import requests
        import Discovery
        from acoustic_pipeline import SentenceChunker
        from config import CONFIG
        import wake_word

        err_resp = MagicMock()
        err_resp.status_code = 500
        err_resp.json.return_value = {"error": "Internal Server Error"}
        with patch("Discovery.requests.get", return_value=err_resp):
            probe_res = Discovery.probe("http://127.0.0.1:1337/v1/models")
        self.assertFalse(probe_res["ok"])
        self.assertIn("HTTP 500", probe_res["error"])

        with patch("Discovery.requests.get", side_effect=requests.exceptions.InvalidURL("bad url")):
            probe_bad = Discovery.probe("http://:bad")
        self.assertFalse(probe_bad["ok"])

        chunker = SentenceChunker()
        emitted = chunker.add_token("Hello world. Dr. Smith arrived.")
        self.assertEqual(emitted, ["Hello world.", "Dr. Smith arrived."])

        with patch.dict(CONFIG, {"wake_word": ""}):
            self.assertFalse(wake_word._match_wake_word("random background noise"))
            self.assertTrue(wake_word._match_wake_word("hey koker open chat"))

    def test_cli_session_index_guard_agent_abs_undo_and_backup_zero_byte_db(self):
        from cli import session as cli_session
        from cli.agent import CodingAgent
        from scripts import backup_session_chats as bsc

        with tempfile.TemporaryDirectory() as tmpdir:
            sess_dir = os.path.join(tmpdir, ".sessions")
            with patch.object(cli_session, "SESSIONS_DIR", sess_dir), patch.object(
                cli_session, "ARCHIVE_DIR", os.path.join(sess_dir, "archived")
            ), patch.object(
                cli_session, "BACKUP_DIR", os.path.join(sess_dir, "backups")
            ), patch.object(
                cli_session, "TEMPLATES_DIR", os.path.join(sess_dir, "templates")
            ):
                cli_session.save_session("index", [{"role": "user", "content": "kept"}])
                loaded = cli_session.load_session("index")
                self.assertIsNotNone(loaded)
                self.assertEqual(loaded["chat_history"][0]["content"], "kept")

                bad_json = os.path.join(tmpdir, "exported_list.json")
                with open(bad_json, "w", encoding="utf-8") as f:
                    json.dump([{"role": "user", "content": "list"}], f)
                self.assertIsNone(cli_session.import_session(bad_json))

            agent = CodingAgent(workspace=tmpdir)
            abs_target = os.path.join(tmpdir, "agent_output", "hello.txt")
            ok_w, _ = agent.write_file_with_checkpoint(abs_target, "v1")
            self.assertTrue(ok_w)
            self.assertTrue(os.path.isfile(abs_target))
            ok_u, _ = agent.undo()
            self.assertTrue(ok_u)
            self.assertFalse(os.path.exists(abs_target))

            # backup_session_chats must flag a 0-byte destination DB when source DB is non-empty
            src_root = Path(tmpdir) / "src"
            snap_dir = Path(tmpdir) / "snap"
            src_root.mkdir()
            snap_dir.mkdir()
            src_db = src_root / "kokertech_vault.db"
            conn = sqlite3.connect(str(src_db), timeout=15.0)
            try:
                conn.execute("CREATE TABLE t (x INT)")
                conn.commit()
            finally:
                conn.close()
            (snap_dir / "kokertech_vault.db").write_bytes(b"")
            vf = bsc.verify_copied(snap_dir, src_root, [src_db])
            self.assertEqual(len(vf), 1)
            self.assertIn("0-byte", vf[0][1])


if __name__ == "__main__":
    unittest.main()
