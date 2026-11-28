"""tests/test_kokerpro_fastapi.py — Unit and integration tests for Architecture V2 FastAPI web server."""

from __future__ import annotations

import threading
import unittest
from unittest.mock import MagicMock, patch

import pytest
try:
    from fastapi.testclient import TestClient
    from kokerpro_fastapi import create_app
except ImportError:
    pytest.skip("fastapi not installed in this environment", allow_module_level=True)


class TestFastAPISystemEndpoints(unittest.TestCase):
    """Test health, status, and service discovery endpoints."""

    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_health_endpoint_healthy(self):
        """GET /api/v2/health returns 200 with system telemetry."""
        with patch("kokerpro_fastapi.get_provider", return_value=MagicMock()), \
             patch("kokerpro_fastapi.memory_vault.get_all_core_memories", return_value=[{"id": i} for i in range(12)]), \
             patch("kokerpro_fastapi.get_vram_usage", return_value=1024):
            resp = self.client.get("/api/v2/health")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "healthy")
        self.assertEqual(data["vram_usage_mb"], 1024)
        self.assertEqual(data["core_memories_count"], 12)
        self.assertTrue(data["memory_vault_healthy"])

    def test_health_endpoint_degraded(self):
        """ANTI-FRAGILITY: GET /api/v2/health reports degraded when AI provider is unavailable.

        The unloaded-provider branch, including the amber HTMX badge, is owned
        by ``test_health_degraded_when_provider_not_loaded``.
        """
        with patch("kokerpro_fastapi.get_provider", return_value=None), \
             patch("kokerpro_fastapi.memory_vault.get_all_core_memories", return_value=[{"id": 1}]):
            resp = self.client.get("/api/v2/health")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["status"], "degraded")

    def test_status_endpoint(self):
        """GET /api/v2/status returns comprehensive Architecture V2 status."""
        resp = self.client.get("/api/v2/status")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["system"], "KokertechAI")
        self.assertEqual(data["architecture"], "V2")
        self.assertIn("registered_services", data)
        self.assertIsInstance(data["registered_services"], list)

    def test_services_endpoint(self):
        """GET /api/v2/services lists DI container services."""
        resp = self.client.get("/api/v2/services")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("services", data)
        self.assertIn("history_service", data["services"])
        self.assertIn("prompt_service", data["services"])


class TestFastAPIChatEndpoints(unittest.TestCase):
    """Test /api/v2/chat and /api/v2/chat/stream endpoints."""

    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_chat_success_with_thinking(self):
        """POST /api/v2/chat parses <thinking> and returns clean reply."""
        mock_provider = MagicMock()
        mock_provider.chat_completion.return_value = {
            "content": "<thinking>Analyzing user input</thinking><final_output>All systems green.</final_output>"
        }

        with patch("kokerpro_fastapi.get_provider", return_value=mock_provider), \
             patch("kokerpro_fastapi.memory_vault.retrieve_all_memories", return_value="Core context"):
            resp = self.client.post("/api/v2/chat", json={"text": "System status check"})

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["reply"], "All systems green.")
        self.assertEqual(data["thinking"], "Analyzing user input")
        self.assertGreaterEqual(data["duration_ms"], 0.0)

    def test_chat_no_provider_fallback(self):
        """POST /api/v2/chat returns graceful Link Error message if no provider."""
        with patch("kokerpro_fastapi.get_provider", return_value=None):
            resp = self.client.post("/api/v2/chat", json={"text": "Hello"})

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("Link Error", data["reply"])
        self.assertEqual(data["sys"], "Offline")

    def test_chat_empty_request_rejected(self):
        """POST /api/v2/chat with empty text and history returns 400 Bad Request."""
        resp = self.client.post("/api/v2/chat", json={})
        self.assertEqual(resp.status_code, 400)

    def test_chat_stream_endpoint(self):
        """ANTI-FRAGILITY: POST /api/v2/chat/stream returns text/event-stream chunks.

        Persona / temperature / max_tokens forwarding and SSE error
        sanitisation on this same endpoint are owned by
        ``test_chat_and_stream_honor_persona_temperature_max_tokens_and_sanitize_errors``.
        """
        mock_provider = MagicMock()
        mock_provider.chat_completion_stream.return_value = [
            {"content": "Chunk 1 "},
            {"content": "Chunk 2"},
        ]

        with patch("kokerpro_fastapi.get_provider", return_value=mock_provider):
            resp = self.client.post("/api/v2/chat/stream", json={"text": "Stream test"})

        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
        self.assertIn("Chunk 1", resp.text)
        self.assertIn("[DONE]", resp.text)

    def test_chat_stream_with_token_dict_format(self):
        """POST /api/v2/chat/stream correctly streams chunks formatted with 'token' key (LocalLLMProvider format)."""
        mock_provider = MagicMock()
        mock_provider.chat_completion_stream.return_value = [
            {"token": "Hello "},
            {"token": "there!"},
        ]

        with patch("kokerpro_fastapi.get_provider", return_value=mock_provider):
            resp = self.client.post("/api/v2/chat/stream", json={"text": "Stream test"})

        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
        self.assertIn("Hello ", resp.text)
        self.assertIn("there!", resp.text)
        self.assertIn("[DONE]", resp.text)

    def test_chat_stream_get_endpoint(self):
        """GET /api/v2/chat/stream?text=... supports SSE EventSource clients."""
        mock_provider = MagicMock()
        mock_provider.chat_completion_stream.return_value = [
            {"content": "Get Chunk A "},
            {"content": "Get Chunk B"},
        ]

        with patch("kokerpro_fastapi.get_provider", return_value=mock_provider):
            resp = self.client.get("/api/v2/chat/stream?text=Get+Stream+Test")

        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/event-stream", resp.headers.get("content-type", ""))
        self.assertIn("Get Chunk A", resp.text)
        self.assertIn("[DONE]", resp.text)

    def test_concurrent_health_during_chat_stream(self):
        """Verify GET /api/v2/health responds while /api/v2/chat/stream is actively streaming."""
        stream_started = threading.Event()
        proceed_event = threading.Event()

        def slow_generator(messages):
            stream_started.set()
            proceed_event.wait(timeout=2.0)
            yield {"content": "Delayed token"}

        mock_provider = MagicMock()
        mock_provider.chat_completion_stream.side_effect = slow_generator

        with patch("kokerpro_fastapi.get_provider", return_value=mock_provider):
            with self.client.stream("POST", "/api/v2/chat/stream", json={"text": "Test"}) as stream_resp:
                self.assertEqual(stream_resp.status_code, 200)
                self.assertTrue(stream_started.wait(timeout=2.0))
                health_resp = self.client.get("/api/v2/health")
                self.assertEqual(health_resp.status_code, 200)
                proceed_event.set()
                lines = list(stream_resp.iter_lines())
                self.assertTrue(any("Delayed token" in line for line in lines))

    def test_dashboard_renders_streaming_chat_app(self):
        """ANTI-FRAGILITY: GET / returns the HTML dashboard wired with the Alpine streaming client.

        The script this page embeds is only runnable while the dashboard stays
        valid JS with an escaped ``model_name``, owned by
        ``test_dashboard_script_valid_js_and_xss_safe_model_name``.
        """
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("dashboardApp()", resp.text)
        self.assertIn("sendChat()", resp.text)
        self.assertIn("/api/v2/chat/stream", resp.text)

    def test_chat_requires_auth_when_token_configured(self):
        """ANTI-FRAGILITY: POST /api/v2/chat enforces auth token if web_api_token is set.

        The loopback host / Origin / cross-site gate that runs ahead of this
        token check is owned by ``test_loopback_csrf_and_dns_rebinding_defense``.
        """
        from config import CONFIG
        with patch.dict(CONFIG, {"web_api_token": "secret_vault_token_42"}):
            # Unauthorized call fails with 401
            resp_no_auth = self.client.post("/api/v2/chat", json={"text": "Hello"})
            self.assertEqual(resp_no_auth.status_code, 401)

            # Authorized call with Bearer token passes
            mock_prov = MagicMock()
            mock_prov.chat_completion.return_value = {"content": "Authorized response", "model": "test"}
            with patch("kokerpro_fastapi.get_provider", return_value=mock_prov):
                resp_auth = self.client.post(
                    "/api/v2/chat",
                    json={"text": "Hello"},
                    headers={"Authorization": "Bearer secret_vault_token_42"},
                )
            self.assertEqual(resp_auth.status_code, 200)
            self.assertIn("Authorized response", resp_auth.json()["reply"])

    def test_chat_stream_requires_auth_when_token_configured(self):
        """POST /api/v2/chat/stream enforces auth token if web_api_token is set."""
        from config import CONFIG
        with patch.dict(CONFIG, {"web_api_token": "secret_vault_token_42"}):
            resp_no_auth = self.client.post("/api/v2/chat/stream", json={"text": "Hello"})
            self.assertEqual(resp_no_auth.status_code, 401)


class TestFastAPIClassificationAndSettings(unittest.TestCase):
    """Test intent classification and configuration endpoints."""

    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_classify_success(self):
        """ANTI-FRAGILITY: POST /api/v2/classify returns intent classification.

        A provider result carrying ``error: None`` must still count as success,
        which is owned by ``test_sync_chat_and_classify_succeed_when_error_is_none``.
        """
        with patch("plugins.classify_intent.execute", return_value={
            "intent": "StatusCheck",
            "confidence": 0.98,
            "probabilities": {"StatusCheck": 0.98, "Chat": 0.02}
        }):
            resp = self.client.post("/api/v2/classify", json={"text": "Check status"})

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["intent"], "StatusCheck")
        self.assertEqual(data["confidence"], 0.98)

    def test_classify_empty_rejected(self):
        """POST /api/v2/classify rejects empty input with 400."""
        resp = self.client.post("/api/v2/classify", json={"text": "   "})
        self.assertEqual(resp.status_code, 400)

    def test_settings_get_and_post(self):
        """GET and POST /api/v2/settings operate only on whitelisted safe keys."""
        resp = self.client.get("/api/v2/settings")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("settings", data)
        self.assertIn("active_provider", data["settings"])

        with patch("kokerpro_fastapi.save_settings") as mock_save:
            update_resp = self.client.post("/api/v2/settings", json={
                "settings": {"active_theme": "dark_cyber", "malicious_injected_key": "bad"}
            })

        self.assertEqual(update_resp.status_code, 200)
        updated = update_resp.json()["settings"]
        self.assertIn("active_theme", updated)
        self.assertNotIn("malicious_injected_key", updated)
        mock_save.assert_called_once()

    def test_settings_post_type_guard_rejects_corrupted_types(self):
        """POST /api/v2/settings rejects mismatched types per Invariant 4."""
        from config import CONFIG
        original_limit = CONFIG.get("vram_limit_mb")
        try:
            with patch("kokerpro_fastapi.save_settings") as mock_save:
                resp = self.client.post("/api/v2/settings", json={
                    "settings": {"vram_limit_mb": "not_an_int"}
                })
            self.assertEqual(resp.status_code, 200)
            # vram_limit_mb should NOT be updated because type is str instead of int
            self.assertNotIn("vram_limit_mb", resp.json()["settings"])
            mock_save.assert_not_called()
        finally:
            if original_limit is not None:
                CONFIG["vram_limit_mb"] = original_limit

    def test_settings_post_reports_a_failed_persist(self):
        """A failed write must not be acknowledged as a successful update.

        A 200 here would tell the caller the change survives a restart when
        nothing reached disk.
        """
        from config import CONFIG
        original_theme = CONFIG.get("active_theme")
        try:
            with patch("kokerpro_fastapi.save_settings", return_value=False):
                resp = self.client.post("/api/v2/settings", json={
                    "settings": {"active_theme": "dark_cyber"}
                })
            self.assertEqual(resp.status_code, 500)
        finally:
            if original_theme is not None:
                CONFIG["active_theme"] = original_theme


class TestFastAPIMemoryAndHTMX(unittest.TestCase):
    """Test memory vault retrieval and HTMX view rendering."""

    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_memory_recent_endpoint(self):
        """GET /api/v2/memory/recent returns memory list."""
        with patch("kokerpro_fastapi.memory_vault.get_recent_episodic", return_value=[{"id": 1, "text": "Test"}]):
            resp = self.client.get("/api/v2/memory/recent?limit=5")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["count"], 1)

    def test_home_page_returns_htmx_dashboard(self):
        """GET / returns HTML dashboard with HTMX and Alpine.js assets."""
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/html", resp.headers.get("content-type", ""))
        self.assertIn("KOKERTECH", resp.text)
        self.assertIn("htmx.org", resp.text)
        self.assertIn("alpinejs", resp.text)

    def test_htmx_chat_fragment(self):
        """ANTI-FRAGILITY: POST /htmx/chat returns a rendered HTML fragment.

        Escaping exactly once (no double-escaped entities in the fragment) is
        owned by ``test_htmx_chat_escapes_html_once_without_double_escaping``.
        """
        mock_provider = MagicMock()
        mock_provider.chat_completion.return_value = {
            "content": "<thinking>Thinking</thinking><final_output>HTML Response</final_output>"
        }

        with patch("kokerpro_fastapi.get_provider", return_value=mock_provider):
            resp = self.client.post("/htmx/chat", data={"prompt": "Test HTMX"})

        self.assertEqual(resp.status_code, 200)
        self.assertIn("HTML Response", resp.text)
        self.assertIn("Cognitive Trace", resp.text)

    def test_htmx_status_badge(self):
        """GET /htmx/status-badge returns live status badge HTML."""
        with patch("kokerpro_fastapi.get_provider", return_value=MagicMock()), \
             patch("kokerpro_fastapi.get_vram_usage", return_value=2048):
            resp = self.client.get("/htmx/status-badge")

        self.assertEqual(resp.status_code, 200)
        self.assertIn("2048 MB VRAM", resp.text)


class TestFastAPIPluginEndpoints(unittest.TestCase):
    """Test /api/v2/plugins endpoints."""

    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_plugins_list_endpoint(self):
        """GET /api/v2/plugins returns discovered plugins list."""
        resp = self.client.get("/api/v2/plugins")
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertIn("count", data)
        self.assertIn("enabled_count", data)
        self.assertIn("plugins", data)
        self.assertGreaterEqual(data["count"], 1)

    def test_plugin_toggle_success(self):
        """POST /api/v2/plugins/{name}/toggle toggles enabled state."""
        # Toggle SYSTEM_STATUS twice so its state restores
        resp1 = self.client.post("/api/v2/plugins/SYSTEM_STATUS/toggle")
        self.assertEqual(resp1.status_code, 200)
        data1 = resp1.json()
        self.assertEqual(data1["command"], "SYSTEM_STATUS")
        self.assertIn("enabled", data1)

        resp2 = self.client.post("/api/v2/plugins/SYSTEM_STATUS/toggle")
        self.assertEqual(resp2.status_code, 200)
        data2 = resp2.json()
        self.assertNotEqual(data1["enabled"], data2["enabled"])

    def test_plugin_toggle_not_found(self):
        """POST /api/v2/plugins/{name}/toggle returns 404 for unknown plugin."""
        resp = self.client.post("/api/v2/plugins/NON_EXISTENT_PLUGIN_XYZ/toggle")
        self.assertEqual(resp.status_code, 404)

    def test_plugin_execute_success(self):
        """POST /api/v2/plugins/{name}/execute runs plugin with parameters."""
        with patch("kokerpro_fastapi.plugin_registry.execute", return_value="Result: OK"):
            resp = self.client.post("/api/v2/plugins/SYSTEM_STATUS/execute", json={"params": {}})

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["command"], "SYSTEM_STATUS")
        self.assertTrue(data["success"])
        self.assertEqual(data["result"], "Result: OK")

    def test_plugin_execute_not_found(self):
        """POST /api/v2/plugins/{name}/execute returns 404 for unknown plugin."""
        resp = self.client.post("/api/v2/plugins/NON_EXISTENT_XYZ/execute", json={"params": {}})
        self.assertEqual(resp.status_code, 404)

    def test_plugin_execute_requires_auth_when_token_configured(self):
        """POST /api/v2/plugins/{name}/execute enforces auth token if web_api_token is set."""
        from config import CONFIG
        with patch.dict(CONFIG, {"web_api_token": "secret_vault_token_42"}):
            # Unauthorized call fails with 401
            resp_no_auth = self.client.post("/api/v2/plugins/SYSTEM_STATUS/execute", json={"params": {}})
            self.assertEqual(resp_no_auth.status_code, 401)

            # Authorized call with Bearer token passes
            with patch("kokerpro_fastapi.plugin_registry.execute", return_value="Result: OK"):
                resp_auth = self.client.post(
                    "/api/v2/plugins/SYSTEM_STATUS/execute",
                    json={"params": {}},
                    headers={"Authorization": "Bearer secret_vault_token_42"},
                )
            self.assertEqual(resp_auth.status_code, 200)
            self.assertEqual(resp_auth.json()["result"], "Result: OK")


class TestFastAPIGraphEndpoints(unittest.TestCase):
    """Test /api/v2/graph endpoints."""

    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_graph_stats_endpoint(self):
        """GET /api/v2/graph/stats returns neural graph summary."""
        with patch("kokerpro_fastapi.memory_vault.get_graph_stats", return_value={
            "entity_count": 5, "relationship_count": 4, "entity_types": {"concept": 5}, "relationship_types": {"RELATES_TO": 4}
        }), patch("kokerpro_fastapi.memory_vault.get_all_core_memories", return_value=[{"id": 1}]), \
           patch("kokerpro_fastapi.memory_vault.get_memory_links", return_value=[{"id": 1}]):
            resp = self.client.get("/api/v2/graph/stats")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["node_count"], 1)
        self.assertEqual(data["link_count"], 1)

    def test_graph_nodes_endpoint(self):
        """GET /api/v2/graph/nodes returns paginated memory nodes."""
        mock_nodes = [{"id": i, "content": f"Memory {i}", "node_type": "fact"} for i in range(10)]
        with patch("kokerpro_fastapi.memory_vault.get_all_core_memories", return_value=mock_nodes):
            resp = self.client.get("/api/v2/graph/nodes?limit=3&offset=2")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["total"], 10)
        self.assertEqual(data["count"], 3)
        self.assertEqual(data["nodes"][0]["id"], 2)

    def test_graph_links_endpoint(self):
        """GET /api/v2/graph/links returns relationship edges."""
        mock_links = [{"id": 1, "source_id": 10, "target_id": 20, "weight": 1.0}]
        with patch("kokerpro_fastapi.memory_vault.get_memory_links", return_value=mock_links):
            resp = self.client.get("/api/v2/graph/links")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["links"][0]["source_id"], 10)

    def test_graph_triples_endpoint(self):
        """GET /api/v2/graph/triples returns RDF semantic triples."""
        mock_triples = [{"link_id": 1, "subject": "FastAPI", "predicate": "IS_A", "object": "Framework"}]
        with patch("kokerpro_fastapi.memory_vault.get_semantic_triples", return_value=mock_triples):
            resp = self.client.get("/api/v2/graph/triples")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["triples"][0]["predicate"], "IS_A")

    def test_graph_traverse_endpoint(self):
        """GET /api/v2/graph/traverse/{node_id} returns multi-hop subgraph."""
        mock_traverse = {
            "start_node_id": 1,
            "nodes": [{"id": 1, "hop": 0}],
            "links": [],
            "traversal_weights": {"1": 1.0},
            "paths": {"1": [1]},
        }
        with patch("kokerpro_fastapi.memory_vault.traverse_subgraph", return_value=mock_traverse):
            resp = self.client.get("/api/v2/graph/traverse/1?max_hops=2")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["start_node_id"], 1)
        self.assertEqual(len(data["nodes"]), 1)

    def test_graph_export_nodes_csv(self):
        """ANTI-FRAGILITY: GET /api/v2/graph/export/nodes.csv returns text/csv with node headers.

        The DB-failure branch of both CSV exports (500 with a detail message,
        never a silently empty 200 CSV) is owned by
        ``test_csv_export_returns_500_on_sqlite_failure``.
        """
        resp = self.client.get("/api/v2/graph/export/nodes.csv")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/csv", resp.headers.get("content-type", ""))
        self.assertIn('attachment; filename="knowledge_graph_nodes.csv"', resp.headers.get("content-disposition", ""))
        self.assertTrue(resp.text.startswith("id,type,importance,content"))

    def test_graph_export_edges_csv(self):
        """GET /api/v2/graph/export/edges.csv returns text/csv with edge headers."""
        resp = self.client.get("/api/v2/graph/export/edges.csv")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/csv", resp.headers.get("content-type", ""))
        self.assertIn('attachment; filename="knowledge_graph_edges.csv"', resp.headers.get("content-disposition", ""))
        self.assertTrue(resp.text.startswith("id,source_id,target_id,relation_type,weight"))


class TestFastAPILogsAndHTMX(unittest.TestCase):
    """Test logs endpoints and additional HTMX partial views."""

    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_logs_recent_endpoint(self):
        """GET /api/v2/logs/recent returns log list."""
        mock_events = [{"timestamp": "2026-10-04T12:00:00", "category": "system", "message": "Boot"}]
        with patch("kokerpro_fastapi.auto_logger.get_session_events", return_value=mock_events):
            resp = self.client.get("/api/v2/logs/recent")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["count"], 1)

    def test_htmx_plugins_table(self):
        """GET /htmx/plugins returns table HTML fragment."""
        resp = self.client.get("/htmx/plugins")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("<table", resp.text)
        self.assertIn("Plugin", resp.text)

    def test_htmx_plugin_toggle_row(self):
        """POST /htmx/plugins/{name}/toggle returns single updated table row."""
        resp = self.client.post("/htmx/plugins/SYSTEM_STATUS/toggle")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("<tr", resp.text)
        self.assertIn("SYSTEM_STATUS", resp.text)
        # Restore state
        self.client.post("/htmx/plugins/SYSTEM_STATUS/toggle")

    def test_htmx_graph_summary(self):
        """ANTI-FRAGILITY: GET /htmx/graph returns a graph cards HTML fragment.

        The ``role="alert"`` banner this fragment must render when the triple
        query fails is owned by
        ``test_htmx_graph_renders_alert_on_triple_query_error``.
        """
        resp = self.client.get("/htmx/graph")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("Core Nodes", resp.text)
        self.assertIn("Memory Links", resp.text)
        self.assertIn("/api/v2/graph/export/nodes.csv", resp.text)
        self.assertIn("/api/v2/graph/export/edges.csv", resp.text)

    def test_htmx_logs_summary(self):
        """GET /htmx/logs returns log stream HTML fragment."""
        mock_events = [{"timestamp": "12:00", "category": "test", "message": "Log test event"}]
        with patch("kokerpro_fastapi.auto_logger.get_session_events", return_value=mock_events):
            resp = self.client.get("/htmx/logs")

        self.assertEqual(resp.status_code, 200)
        self.assertIn("Live Session Logs", resp.text)
        self.assertIn("Log test event", resp.text)

    def test_dashboard_offline_vendor_assets(self):
        """GET / returns dashboard referencing local /static/vendor assets."""
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("/static/vendor/htmx.min.js", resp.text)
        self.assertIn("/static/vendor/alpine.min.js", resp.text)
        self.assertIn("/static/vendor/tailwind.min.js", resp.text)

    def test_static_vendor_assets_served_locally(self):
        """Static vendor assets (htmx, alpine, tailwind) return 200 OK from local mount."""
        resp_htmx = self.client.get("/static/vendor/htmx.min.js")
        self.assertEqual(resp_htmx.status_code, 200)
        self.assertGreater(len(resp_htmx.content), 1000)

        resp_alpine = self.client.get("/static/vendor/alpine.min.js")
        self.assertEqual(resp_alpine.status_code, 200)
        self.assertGreater(len(resp_alpine.content), 1000)

        resp_tailwind = self.client.get("/static/vendor/tailwind.min.js")
        self.assertEqual(resp_tailwind.status_code, 200)
        self.assertGreater(len(resp_tailwind.content), 1000)


class TestFastAPIAuditBatch1Regressions(unittest.TestCase):
    """REGRESSION GUARDS for 2026-11-18 Universal Audit Batch 1 fixes."""

    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_dashboard_script_valid_js_and_xss_safe_model_name(self):
        """REGRESSION GUARD (Fix 1): Malicious model_name must not cause JS SyntaxError or template-literal XSS."""
        import re
        import shutil
        import subprocess
        import kokerpro_fastapi
        from config import CONFIG

        payload = '${1+1}`"<script>alert(1)</script>'
        with patch.dict(CONFIG, {"model_name": payload}):
            rendered = kokerpro_fastapi._render_dashboard_html()

        self.assertIn("data-model-name=", rendered)
        scripts = [
            m.group(1)
            for m in re.finditer(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", rendered, re.S)
        ]
        self.assertGreaterEqual(len(scripts), 3)
        for sc in scripts:
            self.assertNotIn("&#34;", sc)
            self.assertNotIn("${1+1}", sc)
            self.assertNotIn("{{ model_name", sc)
            node_bin = shutil.which("node")
            if node_bin:
                proc = subprocess.run(  # noqa: S603
                    [node_bin, "-e", 'const fs=require("fs"); new Function(fs.readFileSync(0,"utf8"));'],
                    input=sc,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=f"Invalid JS in dashboard.html: {proc.stderr}")

    def test_sync_chat_and_classify_succeed_when_error_is_none(self):
        """REGRESSION GUARD (Fix 2): {'content': ..., 'error': None} must succeed instead of failing."""
        mock_provider = MagicMock()
        mock_provider.chat_completion.return_value = {"content": "Local LLM reply", "error": None}
        with patch("kokerpro_fastapi.get_provider", return_value=mock_provider), \
             patch("kokerpro_fastapi.memory_vault.retrieve_all_memories", return_value=""):
            resp = self.client.post("/api/v2/chat", json={"text": "Hello"})

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["reply"], "Local LLM reply")
        self.assertNotIn("Link Error", data["reply"])

        with patch("plugins.classify_intent.execute", return_value={
            "intent": "Chat", "confidence": 0.91, "probabilities": {"Chat": 0.91}, "error": None
        }):
            c_resp = self.client.post("/api/v2/classify", json={"text": "Hi"})
        self.assertEqual(c_resp.status_code, 200)
        self.assertEqual(c_resp.json()["intent"], "Chat")

    def test_loopback_csrf_and_dns_rebinding_defense(self):
        """REGRESSION GUARD (Fix 3): Unauthenticated loopback rejects evil Host, Origin, and cross-site Sec-Fetch-Site."""
        # DNS rebinding Host rejected
        self.assertEqual(self.client.get("/api/v2/services", headers={"Host": "evil.example:5050"}).status_code, 401)
        self.assertEqual(self.client.get("/api/v2/services", headers={"Host": "localhost.evil.com"}).status_code, 401)
        # Cross-origin Origin rejected
        self.assertEqual(
            self.client.get("/api/v2/services", headers={"Origin": "https://evil.example"}).status_code,
            401,
        )
        self.assertEqual(self.client.get("/api/v2/services", headers={"Origin": "null"}).status_code, 401)
        # Cross-site fetch metadata rejected
        self.assertEqual(
            self.client.get("/api/v2/services", headers={"Sec-Fetch-Site": "cross-site"}).status_code,
            401,
        )
        # Legitimate loopback Host / Origin / Sec-Fetch-Site accepted
        self.assertEqual(self.client.get("/api/v2/services", headers={"Host": "[::1]:5050"}).status_code, 200)
        self.assertEqual(
            self.client.get(
                "/api/v2/services",
                headers={
                    "Host": "127.0.0.1:5050",
                    "Origin": "http://127.0.0.1:5050",
                    "Sec-Fetch-Site": "same-origin",
                },
            ).status_code,
            200,
        )
        self.assertEqual(
            self.client.get(
                "/api/v2/services",
                headers={"Host": "localhost:5050", "Origin": "http://[::1]:5050"},
            ).status_code,
            200,
        )

    def test_destructive_bridge_actions_blocked_from_auto_execution(self):
        """REGRESSION GUARD (Fix 4): Destructive bridge intents require confirmation and are never auto-executed."""
        for action_name in ("DELETE_FILE", "WRITE_FILE", "RENAME_FILE", "EXECUTE_SCRIPT", "WEBHOOK", "MCP_CONNECT"):
            mock_provider = MagicMock()
            mock_provider.chat_completion.return_value = {
                "content": f'{{"action": "{action_name}", "path": "important.txt"}}',
                "error": None,
            }
            with patch("kokerpro_fastapi.get_provider", return_value=mock_provider), \
                 patch("kokerpro_fastapi.memory_vault.retrieve_all_memories", return_value=""), \
                 patch("kokerpro_fastapi.kokertech_bridge.handle_ai_intent") as mock_handle:
                resp = self.client.post("/api/v2/chat", json={"text": "Do thing"})

            self.assertEqual(resp.status_code, 200)
            mock_handle.assert_not_called()
            data = resp.json()
            self.assertIn(f"Action '{action_name}' requires explicit confirmation", data["sys"])
            self.assertEqual(len(data["actions"]), 1)
            self.assertTrue(data["actions"][0]["blocked"])

    def test_health_degraded_when_provider_not_loaded(self):
        """REGRESSION GUARD (Fix 5): Unloaded provider reports degraded status and amber HTMX badge."""
        unloaded_prov = MagicMock()
        unloaded_prov.is_loaded.return_value = False
        with patch("kokerpro_fastapi.get_provider", return_value=unloaded_prov), \
             patch("kokerpro_fastapi.memory_vault.get_all_core_memories", return_value=[{"id": 1}]), \
             patch("kokerpro_fastapi.get_vram_usage", return_value=0):
            health_resp = self.client.get("/api/v2/health")
            badge_resp = self.client.get("/htmx/status-badge")

        self.assertEqual(health_resp.status_code, 200)
        self.assertEqual(health_resp.json()["status"], "degraded")
        self.assertEqual(badge_resp.status_code, 200)
        self.assertIn("amber", badge_resp.text)
        self.assertIn("degraded", badge_resp.text)

    def test_chat_and_stream_honor_persona_temperature_max_tokens_and_sanitize_errors(self):
        """REGRESSION GUARD (Fix 6): persona/temperature/max_tokens forwarded and SSE errors sanitized."""
        mock_provider = MagicMock()
        mock_provider.chat_completion_stream.return_value = [
            {"error": r"Crash reading C:\Users\Secret\kokertech_vault.db"}
        ]
        with patch("kokerpro_fastapi.get_provider", return_value=mock_provider), \
             patch("kokerpro_fastapi.memory_vault.retrieve_all_memories", return_value=""):
            resp = self.client.post(
                "/api/v2/chat/stream",
                json={"text": "Review code", "persona": "Coder", "temperature": 0.2, "max_tokens": 256},
            )

        self.assertEqual(resp.status_code, 200)
        call_kwargs = mock_provider.chat_completion_stream.call_args.kwargs
        self.assertEqual(call_kwargs["temperature"], 0.2)
        self.assertEqual(call_kwargs["max_tokens"], 256)
        self.assertEqual(call_kwargs["messages"][0]["role"], "system")
        self.assertNotIn(r"C:\Users\Secret", resp.text)
        self.assertIn("[path]", resp.text)

        # Also test non-streaming fallback in chat_stream_endpoint sanitizes errors and forwards kwargs
        class SyncOnlyProvider:
            def __init__(self):
                self.seen_kwargs = None

            def chat_completion(self, **kwargs):
                self.seen_kwargs = kwargs
                return {"error": r"Disk error at C:\Private\model.gguf"}

        sync_prov = SyncOnlyProvider()
        with patch("kokerpro_fastapi.get_provider", return_value=sync_prov), \
             patch("kokerpro_fastapi.memory_vault.retrieve_all_memories", return_value=""):
            resp2 = self.client.post(
                "/api/v2/chat/stream",
                json={"text": "Hello", "persona": "CustomRole", "temperature": 0.5, "max_tokens": 128},
            )

        self.assertEqual(resp2.status_code, 200)
        self.assertEqual(sync_prov.seen_kwargs["temperature"], 0.5)
        self.assertEqual(sync_prov.seen_kwargs["max_tokens"], 128)
        self.assertIn("CustomRole", sync_prov.seen_kwargs["messages"][0]["content"])
        self.assertNotIn(r"C:\Private\model.gguf", resp2.text)
        self.assertIn("[path]", resp2.text)

    def test_csv_export_returns_500_on_sqlite_failure(self):
        """REGRESSION GUARD (Fix 7): CSV export returns 500 instead of silent empty 200 CSV on DB error."""
        import sqlite3

        with patch("kokerpro_fastapi.memory_vault.get_conn", side_effect=sqlite3.OperationalError("db locked")):
            r_nodes = self.client.get("/api/v2/graph/export/nodes.csv")
            r_edges = self.client.get("/api/v2/graph/export/edges.csv")

        self.assertEqual(r_nodes.status_code, 500)
        self.assertIn("Database error exporting graph CSV", r_nodes.json()["detail"])
        self.assertEqual(r_edges.status_code, 500)
        self.assertIn("Database error exporting graph CSV", r_edges.json()["detail"])

    def test_htmx_graph_renders_alert_on_triple_query_error(self):
        """REGRESSION GUARD (Fix 7): /htmx/graph shows explicit role='alert' banner on DB failure."""
        import sqlite3

        with patch("kokerpro_fastapi.memory_vault.get_semantic_triples", side_effect=sqlite3.OperationalError("corrupt")):
            resp = self.client.get("/htmx/graph")

        self.assertEqual(resp.status_code, 200)
        self.assertIn('role="alert"', resp.text)
        self.assertNotIn("No semantic triples found.", resp.text)

    def test_htmx_chat_escapes_html_once_without_double_escaping(self):
        """REGRESSION GUARD (Fix 7): /htmx/chat must escape special chars once (no &amp;amp; or &amp;lt;)."""
        mock_provider = MagicMock()
        mock_provider.chat_completion.return_value = {
            "content": "Tom & Jerry <script>alert(1)</script>",
            "error": None,
        }
        with patch("kokerpro_fastapi.get_provider", return_value=mock_provider), \
             patch("kokerpro_fastapi.memory_vault.retrieve_all_memories", return_value=""):
            resp = self.client.post("/htmx/chat", data={"prompt": "A & B <tag>"})

        self.assertEqual(resp.status_code, 200)
        self.assertIn("A &amp; B &lt;tag&gt;", resp.text)
        self.assertIn("Tom &amp; Jerry &lt;script&gt;alert(1)&lt;/script&gt;", resp.text)
        self.assertNotIn("&amp;amp;", resp.text)
        self.assertNotIn("&amp;lt;", resp.text)
        self.assertNotIn("<script>alert(1)</script>", resp.text)


if __name__ == "__main__":
    unittest.main()
