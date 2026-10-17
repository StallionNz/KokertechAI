"""tests/test_provider_service.py — Unit tests for ProviderService.

ANTI-FRAGILITY / REGRESSION GUARD (per KNOWLEDGE.md §12):
Covers services/provider_service.py:
1. Model-aware token input budget table hierarchy (Decision 8 Layer B).
2. Sentinel response detection (Decision 8 Layer C).
3. Thread-safe mtime-keyed JSON cache with TTL invalidation.
4. Model change detection and provider cache invalidation.
5. Provider fallback execution, cooperative cancellation, and error handling.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from services.provider_service import ProviderService


class TestProviderServiceTokenBudgetAndSentinel(unittest.TestCase):
    """REGRESSION GUARD: Layer B token budgeting & Layer C sentinel response detection."""

    def setUp(self) -> None:
        self.svc = ProviderService()

    def test_model_input_budget_tag_hierarchy(self) -> None:
        """KNOWLEDGE.md §3 Decision 8 Layer B: specific tags must precede generic tags."""
        # Specific sub-tag qwen2.5-0.5b (1024 tokens) must NOT be swallowed by generic 'qwen' (8192 tokens)
        budget_small = self.svc.model_input_budget("qwen2.5-0.5b-chat")
        budget_large = self.svc.model_input_budget("qwen2.5-72b-instruct")
        self.assertEqual(budget_small, int(1024 * 4 * 0.7))
        self.assertEqual(budget_large, int(8192 * 4 * 0.7))
        self.assertLess(budget_small, budget_large)

    def test_model_input_budget_unknown_fallback(self) -> None:
        # Default unknown model budget: 4096 tokens
        budget_default = self.svc.model_input_budget("unknown-exotic-model")
        budget_none = self.svc.model_input_budget(None)
        expected = int(4096 * 4 * 0.7)
        self.assertEqual(budget_default, expected)
        self.assertEqual(budget_none, expected)

    def test_is_sentinel_response_exact_greetings(self) -> None:
        """KNOWLEDGE.md §3 Decision 8 Layer C: Echoed template greetings detected."""
        self.assertTrue(self.svc.is_sentinel_response("Yo! What's on the bench today, mate?"))
        self.assertTrue(self.svc.is_sentinel_response("  yo! what's on the bench today, mate?  \n"))

    def test_is_sentinel_response_anchored_examples(self) -> None:
        self.assertTrue(self.svc.is_sentinel_response("Example 1 (Using a Tool):"))
        self.assertTrue(self.svc.is_sentinel_response("  Example 2 (Conversational Reply):"))
        self.assertTrue(self.svc.is_sentinel_response("Example 42:"))

    def test_is_sentinel_response_legitimate_content_bypass(self) -> None:
        # Mid-sentence examples or regular text must NOT be falsely identified as sentinels
        self.assertFalse(self.svc.is_sentinel_response("Here is an example 1 of working code."))
        self.assertFalse(self.svc.is_sentinel_response("For example, 42 is the answer."))
        self.assertFalse(self.svc.is_sentinel_response(None))
        self.assertFalse(self.svc.is_sentinel_response(""))


class TestProviderServiceJsonCacheAndModelLookup(unittest.TestCase):
    """REGRESSION GUARD: mtime-keyed TTL JSON cache & active model synchronization."""

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.svc = ProviderService(workspace=self.temp_dir.name)
        self.settings_file = os.path.join(self.temp_dir.name, "app_settings.json")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_read_cached_json_caching_and_invalidation(self) -> None:
        with open(self.settings_file, "w", encoding="utf-8") as f:
            json.dump({"model_name": "qwen2.5-7b"}, f)

        # First read loads into cache
        data1 = self.svc.read_cached_json(self.settings_file, ttl=10.0)
        self.assertEqual(data1.get("model_name"), "qwen2.5-7b")

        # Modifying file updates mtime, bypassing cache
        time.sleep(0.05)  # Ensure distinct mtime timestamp
        with open(self.settings_file, "w", encoding="utf-8") as f:
            json.dump({"model_name": "llama-3.1-8b"}, f)

        data2 = self.svc.read_cached_json(self.settings_file, ttl=10.0)
        self.assertEqual(data2.get("model_name"), "llama-3.1-8b")

    def test_load_target_model_triggers_provider_invalidation(self) -> None:
        with open(self.settings_file, "w", encoding="utf-8") as f:
            json.dump({"model_name": "model-alpha"}, f)

        self.svc._last_loaded_model = "model-alpha"
        model = self.svc.load_target_model()
        self.assertEqual(model, "model-alpha")

        # Update model in settings
        time.sleep(0.05)
        with open(self.settings_file, "w", encoding="utf-8") as f:
            json.dump({"model_name": "model-beta"}, f)

        with patch("ai_base.invalidate_provider") as mock_inval:
            model2 = self.svc.load_target_model()
            self.assertEqual(model2, "model-beta")
            mock_inval.assert_called_once()


class TestProviderServiceFallbackExecution(unittest.TestCase):
    """REGRESSION GUARD: Provider execution fallback chain & cooperative cancellation."""

    def setUp(self) -> None:
        self.svc = ProviderService(active_provider_name="local_llm")

    def test_execute_with_fallback_success(self) -> None:
        self.svc.provider = MagicMock()
        mock_completion = MagicMock(return_value={"content": "Generated completion"})
        mock_lookup = MagicMock(return_value=MagicMock())
        logs = []

        res, provider_used = self.svc.execute_with_fallback(
            messages=[{"role": "user", "content": "hi"}],
            model="local-model",
            temperature=0.2,
            max_tokens=100,
            timeout=30,
            log=logs.append,
            cached_chat_completion_fn=mock_completion,
            provider_lookup_fn=mock_lookup,
        )
        self.assertEqual(provider_used, "local_llm")
        self.assertEqual(res.get("content"), "Generated completion")

    def test_execute_with_fallback_cancellation(self) -> None:
        import threading
        cancel_event = threading.Event()
        cancel_event.set()

        res, provider_used = self.svc.execute_with_fallback(
            messages=[],
            model="test",
            temperature=0.1,
            max_tokens=10,
            timeout=10,
            log=lambda s: None,
            cancel_event=cancel_event,
        )
        self.assertIsNone(provider_used)
        self.assertIn("Cancelled", res.get("error", ""))


if __name__ == "__main__":
    unittest.main()
