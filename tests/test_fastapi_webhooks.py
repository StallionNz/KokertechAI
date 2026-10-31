"""
tests/test_fastapi_webhooks.py

Tests FastAPI webhook router registration in plugins/webhook.py and kokerpro_fastapi.py (EXT-19).
"""

import unittest
from fastapi.testclient import TestClient
from kokerpro_fastapi import create_app


class TestFastAPIWebhooks(unittest.TestCase):
    def setUp(self):
        self.app = create_app()
        self.client = TestClient(self.app)

    def test_webhook_endpoints_registered(self):
        # Inspect registered routes on app by checking openapi schema or router
        openapi_schema = self.app.openapi()
        paths = list(openapi_schema.get("paths", {}).keys())
        webhook_paths = [p for p in paths if p.startswith("/webhook")]
        self.assertTrue(len(webhook_paths) > 0, "Expected at least one /webhook route in OpenAPI schema")

    def test_webhook_call_system_status_uppercase(self):
        response = self.client.post("/webhook/SYSTEM_STATUS", json={})
        self.assertIn(response.status_code, (200, 403))
        data = response.json()
        if response.status_code == 200:
            self.assertTrue(data.get("ok"))
            self.assertEqual(data.get("command"), "SYSTEM_STATUS")

    def test_webhook_call_system_status_lowercase(self):
        response = self.client.post("/webhook/system_status", json={})
        self.assertIn(response.status_code, (200, 403))
        data = response.json()
        if response.status_code == 200:
            self.assertTrue(data.get("ok"))
            self.assertEqual(data.get("command"), "SYSTEM_STATUS")
