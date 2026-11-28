"""Tests for kokerpro_web.py — Flask web server routes and helpers."""

import json
import unittest
from unittest.mock import patch, MagicMock



class TestClassifyText(unittest.TestCase):
    """_classify_text() — JSONDecodeError and Exception paths.
    The success path is already tested in test_classify_intent.py.
    """

    def test_json_decode_error_returns_error_dict(self):
        """Plugin returns non-JSON string -> returns {"error": result}."""
        from kokerpro_web import _classify_text
        with patch("plugins.classify_intent.execute", return_value="Some error occurred"):
            result = _classify_text("hello")
        self.assertEqual(result, {"error": "Some error occurred"})

    def test_unexpected_exception_returns_error_dict(self):
        """Plugin raises unexpected exception -> returns {"error": str(e)}."""
        from kokerpro_web import _classify_text
        with patch("plugins.classify_intent.execute", side_effect=ImportError("No module")):
            result = _classify_text("hello")
        self.assertEqual(result, {"error": "No module"})


class TestHomeRoute(unittest.TestCase):
    """GET / — returns HTML."""

    def test_home_returns_html(self):
        """GET / returns 200 with text/html."""
        from kokerpro_web import app
        with app.test_client() as client:
            resp = client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("text/html", resp.content_type or "")
        self.assertIn("KOKERPRO SECURE LINK", resp.data.decode())


class TestClassifyRoute(unittest.TestCase):
    """POST /classify — text classification endpoint."""

    def test_classify_success(self):
        """Valid text -> returns 200 with intent result."""
        from kokerpro_web import app
        with patch("kokerpro_web._classify_text", return_value={
            "intent": "Greeting",
            "confidence": 0.95,
            "probabilities": {"Greeting": 0.95, "Other": 0.05},
        }):
            with app.test_client() as client:
                resp = client.post(
                    "/classify",
                    data=json.dumps({"text": "Hello!"}),
                    content_type="application/json",
                )
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data["intent"], "Greeting")
        self.assertAlmostEqual(data["confidence"], 0.95)

    def test_classify_missing_text(self):
        """No 'text' field -> returns 400 error."""
        from kokerpro_web import app
        with app.test_client() as client:
            resp = client.post(
                "/classify",
                data=json.dumps({}),
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 400)
        data = json.loads(resp.data)
        self.assertIn("error", data)

    def test_classify_empty_text(self):
        """Empty text string -> returns 400 error."""
        from kokerpro_web import app
        with app.test_client() as client:
            resp = client.post(
                "/classify",
                data=json.dumps({"text": ""}),
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 400)
        data = json.loads(resp.data)
        self.assertIn("error", data)

    def test_classify_non_string_text(self):
        """Non-string text -> returns 400 error."""
        from kokerpro_web import app
        with app.test_client() as client:
            resp = client.post(
                "/classify",
                data=json.dumps({"text": 123}),
                content_type="application/json",
            )
        self.assertEqual(resp.status_code, 400)
        data = json.loads(resp.data)
        self.assertIn("error", data)

    def test_classify_returns_error(self):
        """_classify_text returns error -> returns 500."""
        from kokerpro_web import app
        with patch("kokerpro_web._classify_text", return_value={"error": "Model not loaded"}):
            with app.test_client() as client:
                resp = client.post(
                    "/classify",
                    data=json.dumps({"text": "Hello"}),
                    content_type="application/json",
                )
        self.assertEqual(resp.status_code, 500)
        data = json.loads(resp.data)
        self.assertIn("error", data)


class TestChatRoute(unittest.TestCase):
    """POST /chat — conversation endpoint."""

    def setUp(self):
        self.mock_provider = MagicMock()
        self.mock_memories = "Some core memories"

    def test_chat_with_history(self):
        """ANTI-FRAGILITY: valid history returns a reply with no sys note.

        The success path requires ``error: None`` to be treated as success,
        owned by ``test_chat_and_classify_succeed_when_error_key_is_none``, and
        rides the loopback CSRF / DNS-rebinding gate owned by
        ``test_loopback_csrf_and_dns_rebinding_rejected``.
        """
        self.mock_provider.chat_completion.return_value = {
            "content": "Hello Jacques!"
        }
        from kokerpro_web import app
        patches = [
            patch("kokerpro_web.memory_vault.retrieve_all_memories",
                  return_value=self.mock_memories),
            patch("kokerpro_web.get_provider", return_value=self.mock_provider),
            patch("kokerpro_web.kokertech_bridge.extract_valid_actions",
                  return_value=[]),
        ]
        for p in patches:
            p.start()
        try:
            with app.test_client() as client:
                resp = client.post(
                    "/chat",
                    data=json.dumps({
                        "history": [{"role": "user", "content": "Hello"}]
                    }),
                    content_type="application/json",
                )
        finally:
            for p in patches:
                p.stop()

        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data["reply"], "Hello Jacques!")
        self.assertEqual(data["sys"], "")

    def test_chat_with_command(self):
        """ANTI-FRAGILITY: a reply containing a valid command populates the sys note.

        Destructive commands must never reach ``handle_ai_intent`` from this
        path; that block is owned by
        ``test_destructive_bridge_action_blocked_in_flask_chat``.
        """
        self.mock_provider.chat_completion.return_value = {
            "content": '{"action": "STORE_MEMORY", "content": "test"}'
        }
        from kokerpro_web import app
        patches = [
            patch("kokerpro_web.memory_vault.retrieve_all_memories",
                  return_value=self.mock_memories),
            patch("kokerpro_web.get_provider", return_value=self.mock_provider),
            patch("kokerpro_web.kokertech_bridge.extract_valid_actions",
                  return_value=[{"action": "STORE_MEMORY", "content": "test"}]),
            patch("kokerpro_web.kokertech_bridge.handle_ai_intent",
                  return_value="Memory stored"),
        ]
        for p in patches:
            p.start()
        try:
            with app.test_client() as client:
                resp = client.post(
                    "/chat",
                    data=json.dumps({
                        "history": [{"role": "user", "content": "Remember this"}]
                    }),
                    content_type="application/json",
                )
        finally:
            for p in patches:
                p.stop()

        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data["sys"], "Memory stored")

    def test_chat_provider_error(self):
        """Provider returns error -> reply contains error message."""
        self.mock_provider.chat_completion.return_value = {
            "error": "Context length exceeded"
        }
        from kokerpro_web import app
        patches = [
            patch("kokerpro_web.memory_vault.retrieve_all_memories",
                  return_value=self.mock_memories),
            patch("kokerpro_web.get_provider", return_value=self.mock_provider),
        ]
        for p in patches:
            p.start()
        try:
            with app.test_client() as client:
                resp = client.post(
                    "/chat",
                    data=json.dumps({"history": []}),
                    content_type="application/json",
                )
        finally:
            for p in patches:
                p.stop()

        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertIn("Link Error", data["reply"])
        self.assertIn("Context length exceeded", data["reply"])

    def test_chat_exception_handled(self):
        """Any exception -> reply contains error message."""
        from kokerpro_web import app
        patches = [
            patch("kokerpro_web.memory_vault.retrieve_all_memories",
                  return_value=self.mock_memories),
            patch("kokerpro_web.get_provider",
                  side_effect=RuntimeError("AI crash")),
        ]
        for p in patches:
            p.start()
        try:
            with app.test_client() as client:
                resp = client.post(
                    "/chat",
                    data=json.dumps({"history": []}),
                    content_type="application/json",
                )
        finally:
            for p in patches:
                p.stop()

        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertIn("Link Error", data["reply"])
        self.assertIn("AI crash", data["reply"])


class TestRegisterWebhook(unittest.TestCase):
    """register_webhook_endpoints() — webhook registration wrapper."""

    def test_register_success(self):
        """Webhooks register successfully."""
        from kokerpro_web import register_webhook_endpoints
        mock_app = MagicMock()
        with patch("plugins.webhook.register_all", return_value=3) as mock_reg:
            register_webhook_endpoints(mock_app)
        mock_reg.assert_called_once_with(mock_app)

    def test_register_exception(self):
        """Webhook registration fails -> exception caught."""
        from kokerpro_web import register_webhook_endpoints
        mock_app = MagicMock()
        with patch("plugins.webhook.register_all",
                   side_effect=ImportError("No webhook plugin")):
            register_webhook_endpoints(mock_app)  # Should not raise

    def test_webhook_route_requires_configured_token(self):
        """Fail closed with 403 when no webhook bearer token is configured."""
        from flask import Flask
        from plugins.webhook import _register_route
        test_app = Flask("test_webhook_app_no_token")
        test_app.config["TESTING"] = True
        dummy_fn = MagicMock(return_value="executed")
        _register_route(test_app, "TEST_CMD_NOTOK", dummy_fn)

        with patch.dict("config.CONFIG", {"web_api_token": ""}), \
             patch.dict("os.environ", {"KOKERTECH_WEB_TOKEN": ""}), \
             patch("plugin_registry.registry.is_enabled", return_value=True), \
             test_app.test_client() as client:
            resp = client.post("/webhook/TEST_CMD_NOTOK", json={"key": "val"})
            self.assertEqual(resp.status_code, 403)
            data = resp.get_json()
            self.assertFalse(data["ok"])
            self.assertIn("web_api_token", data["error"])
        dummy_fn.assert_not_called()

    def test_webhook_route_disabled_plugin_rejected(self):
        """ANTI-FRAGILITY: Webhook endpoint returns 403 when plugin is disabled in registry."""
        from flask import Flask
        from plugins.webhook import _register_route
        test_app = Flask("test_webhook_app")
        test_app.config["TESTING"] = True
        dummy_fn = MagicMock(return_value="executed")
        _register_route(test_app, "TEST_CMD", dummy_fn)

        with patch.dict("config.CONFIG", {"web_api_token": "test-webhook-token"}), \
             patch("plugin_registry.registry.is_enabled", return_value=False), \
             test_app.test_client() as client:
            resp = client.post(
                "/webhook/TEST_CMD",
                json={"key": "val"},
                headers={"Authorization": "Bearer test-webhook-token"},
            )
            self.assertEqual(resp.status_code, 403)
            data = resp.get_json()
            self.assertFalse(data["ok"])
            self.assertIn("disabled", data["error"])

    def test_webhook_route_non_dict_rejected(self):
        """ANTI-FRAGILITY: Webhook endpoint returns 400 when payload is not a JSON dictionary."""
        from flask import Flask
        from plugins.webhook import _register_route
        test_app = Flask("test_webhook_app2")
        test_app.config["TESTING"] = True
        dummy_fn = MagicMock(return_value="executed")
        _register_route(test_app, "TEST_CMD2", dummy_fn)

        with patch.dict("config.CONFIG", {"web_api_token": "test-webhook-token"}), \
             patch("plugin_registry.registry.is_enabled", return_value=True), \
             test_app.test_client() as client:
            resp = client.post(
                "/webhook/TEST_CMD2",
                json=["list", "payload"],
                headers={"Authorization": "Bearer test-webhook-token"},
            )
            self.assertEqual(resp.status_code, 400)
            data = resp.get_json()
            self.assertFalse(data["ok"])
            self.assertIn("must be a dictionary", data["error"])


class TestFlaskAuditBatch1Regressions(unittest.TestCase):
    """REGRESSION GUARDS for 2026-11-18 Universal Audit Batch 1 fixes in kokerpro_web.py."""

    def test_chat_and_classify_succeed_when_error_key_is_none(self):
        """REGRESSION GUARD (Fix 2): {'content': ..., 'error': None} succeeds on Flask /chat & /classify."""
        from kokerpro_web import app

        mock_provider = MagicMock()
        mock_provider.chat_completion.return_value = {"content": "OK from local LLM", "error": None}
        with patch("kokerpro_web.memory_vault.retrieve_all_memories", return_value=""), \
             patch("kokerpro_web.get_provider", return_value=mock_provider), \
             patch("kokerpro_web.kokertech_bridge.extract_valid_actions", return_value=[]):
            with app.test_client() as client:
                resp = client.post(
                    "/chat",
                    data=json.dumps({"history": [{"role": "user", "content": "Hi"}]}),
                    content_type="application/json",
                )
        self.assertEqual(resp.status_code, 200)
        data = json.loads(resp.data)
        self.assertEqual(data["reply"], "OK from local LLM")
        self.assertNotIn("Link Error", data["reply"])

        with patch("kokerpro_web._classify_text", return_value={"intent": "Chat", "confidence": 0.9, "error": None}):
            with app.test_client() as client:
                c_resp = client.post(
                    "/classify",
                    data=json.dumps({"text": "Hello"}),
                    content_type="application/json",
                )
        self.assertEqual(c_resp.status_code, 200)
        self.assertEqual(json.loads(c_resp.data)["intent"], "Chat")

    def test_loopback_csrf_and_dns_rebinding_rejected(self):
        """REGRESSION GUARD (Fix 3): Unauthenticated Flask loopback rejects evil Host, Origin, and cross-site."""
        from kokerpro_web import app

        with app.test_client() as client:
            self.assertEqual(client.get("/settings", headers={"Host": "evil.example:5050"}).status_code, 401)
            self.assertEqual(client.get("/settings", headers={"Origin": "https://evil.example"}).status_code, 401)
            self.assertEqual(client.get("/settings", headers={"Origin": "null"}).status_code, 401)
            self.assertEqual(client.get("/settings", headers={"Sec-Fetch-Site": "cross-site"}).status_code, 401)
            self.assertEqual(client.get("/settings", headers={"Host": "[::1]:5050"}).status_code, 200)
            self.assertEqual(
                client.get(
                    "/settings",
                    headers={
                        "Host": "127.0.0.1:5050",
                        "Origin": "http://127.0.0.1:5050",
                        "Sec-Fetch-Site": "same-origin",
                    },
                ).status_code,
                200,
            )

    def test_destructive_bridge_action_blocked_in_flask_chat(self):
        """REGRESSION GUARD (Fix 4): Destructive bridge actions are blocked without calling handle_ai_intent."""
        from kokerpro_web import app

        mock_provider = MagicMock()
        mock_provider.chat_completion.return_value = {
            "content": '{"action": "DELETE_FILE", "path": "secret.txt"}',
            "error": None,
        }
        with patch("kokerpro_web.memory_vault.retrieve_all_memories", return_value=""), \
             patch("kokerpro_web.get_provider", return_value=mock_provider), \
             patch("kokerpro_web.kokertech_bridge.handle_ai_intent") as mock_handle:
            with app.test_client() as client:
                resp = client.post(
                    "/chat",
                    data=json.dumps({"history": [{"role": "user", "content": "Delete file"}]}),
                    content_type="application/json",
                )

        self.assertEqual(resp.status_code, 200)
        mock_handle.assert_not_called()
        data = json.loads(resp.data)
        self.assertIn("Action 'DELETE_FILE' requires explicit confirmation", data["sys"])
