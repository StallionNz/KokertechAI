"""tests/test_history_service.py — Unit tests for HistoryService.

ANTI-FRAGILITY / REGRESSION GUARD (per KNOWLEDGE.md §12):
Covers services/history_service.py:
1. Thread-safe conversation history operations (append, pop_last_user, snapshot, wipe).
2. Dynamic model-aware message cap scaling (4x multiplier for large-context tags).
3. Text truncation preserving the tail with marker format.
4. Summary persistence and loading from summary_file.
5. summarize_and_evict fail-fast guard (callable model_lookup requirement), threshold bypass,
   and full eviction pipeline with mock provider.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from services.history_service import HistoryService


class TestHistoryServiceCore(unittest.TestCase):
    """REGRESSION GUARD: Basic conversation history lifecycle and operations."""

    def setUp(self) -> None:
        self.svc = HistoryService()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.svc.workspace = self.temp_dir.name
        self.svc.summary_file = os.path.join(self.temp_dir.name, "context_summary.txt")

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_append_and_snapshot(self) -> None:
        self.svc.append_history("user", "Hello world")
        self.svc.append_history("assistant", "Greetings, mate")
        snapshot = self.svc.history_snapshot()
        self.assertEqual(len(snapshot), 2)
        self.assertEqual(snapshot[0]["role"], "user")
        self.assertEqual(snapshot[1]["role"], "assistant")
        # Ensure snapshot is a copy
        snapshot.clear()
        self.assertEqual(len(self.svc.history_snapshot()), 2)

    def test_pop_last_user_pops_only_user(self) -> None:
        self.svc.append_history("user", "prompt 1")
        self.svc.pop_last_user()
        self.assertEqual(len(self.svc.history_snapshot()), 0)

        # Assistant turn should NOT be popped
        self.svc.append_history("assistant", "response 1")
        self.svc.pop_last_user()
        self.assertEqual(len(self.svc.history_snapshot()), 1)

    def test_summary_read_write(self) -> None:
        self.assertEqual(self.svc.load_summary(), "")
        self.svc.compressed_context_summary = "Key facts about project architecture"
        self.svc.write_summary("Key facts about project architecture")
        loaded = self.svc.load_summary()
        self.assertEqual(loaded, "Key facts about project architecture")

    def test_wipe_memory_clears_state_and_removes_file(self) -> None:
        self.svc.append_history("user", "Hello")
        self.svc.compressed_context_summary = "Existing summary"
        self.svc.write_summary("Existing summary")
        self.assertTrue(os.path.exists(self.svc.summary_file))

        cache_cleared = []
        status = self.svc.wipe_memory(clear_api_cache_fn=lambda: cache_cleared.append(True))
        self.assertIn("Short-term history wiped", status)
        self.assertEqual(len(self.svc.history_snapshot()), 0)
        self.assertEqual(self.svc.compressed_context_summary, "")
        self.assertFalse(os.path.exists(self.svc.summary_file))
        self.assertEqual(len(cache_cleared), 1)


class TestHistoryServiceDynamicCapAndTruncate(unittest.TestCase):
    """REGRESSION GUARD: Model-aware dynamic cap and message truncation."""

    def setUp(self) -> None:
        self.svc = HistoryService()

    def test_dynamic_cap_standard_model(self) -> None:
        base = 1500
        self.assertEqual(self.svc.dynamic_cap("mistral-7b", base), base)
        self.assertEqual(self.svc.dynamic_cap("", base), base)
        self.assertEqual(self.svc.dynamic_cap(None, base), base)

    def test_dynamic_cap_large_context_models(self) -> None:
        base = 1500
        expected = base * 4
        for tag in ["qwen2.5-coder", "llama-3.1-8b", "gpt-4o", "claude-sonnet-3.5"]:
            self.assertEqual(
                self.svc.dynamic_cap(tag, base),
                expected,
                f"Model {tag} must receive 4x cap scaling",
            )

    def test_message_cap_lookup_and_fallback(self) -> None:
        self.assertEqual(self.svc.message_cap(lambda: "qwen-7b", 1000), 4000)

        # Non-callable or throwing lookup falls back cleanly to base
        def bad_lookup():
            raise RuntimeError("lookup error")

        self.assertEqual(self.svc.message_cap(bad_lookup, 1500), 1500)

    def test_truncate_bounds(self) -> None:
        self.assertIsNone(self.svc.truncate(None))
        self.assertEqual(self.svc.truncate("short", 100), "short")
        long_text = "A" * 50 + "B" * 50
        truncated = self.svc.truncate(long_text, cap=20)
        self.assertTrue(truncated.startswith("...[TRUNCATED] "))
        self.assertTrue(truncated.endswith("B" * 20))


class TestHistoryServiceSummarizeAndEvict(unittest.TestCase):
    """REGRESSION GUARD: Eviction thresholding, model_lookup guard, and summarization."""

    def setUp(self) -> None:
        self.svc = HistoryService()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.svc.workspace = self.temp_dir.name
        self.svc.summary_file = os.path.join(self.temp_dir.name, "context_summary.txt")
        self.svc.memory_limit = 2  # Eviction threshold = memory_limit * 2 = 4

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def test_summarize_and_evict_requires_callable_model_lookup(self) -> None:
        """KNOWLEDGE.md §3 Decision 8: Must fail fast if model_lookup is not callable."""
        with self.assertRaises(TypeError):
            self.svc.summarize_and_evict(
                log=lambda s: None,
                provider_svc=MagicMock(),
                episodic_store=MagicMock(),
                session_id_fn=lambda: "sess-1",
                model_lookup=None,
            )

    def test_summarize_and_evict_noop_under_threshold(self) -> None:
        # Less than 4 messages -> no eviction
        self.svc.append_history("user", "1")
        self.svc.append_history("assistant", "2")
        mock_provider = MagicMock()
        mock_episodic = MagicMock()

        self.svc.summarize_and_evict(
            log=lambda s: None,
            provider_svc=mock_provider,
            episodic_store=mock_episodic,
            session_id_fn=lambda: "sess-1",
            model_lookup=lambda: "qwen",
        )
        self.assertEqual(len(self.svc.history_snapshot()), 2)
        mock_provider.execute_with_fallback.assert_not_called()

    def test_summarize_and_evict_short_eviction_bypass(self) -> None:
        # 5 messages, short text (< 200 chars) -> fast quick-summary path without provider LLM call
        for i in range(5):
            self.svc.append_history("user" if i % 2 == 0 else "assistant", f"Turn {i}")

        mock_provider = MagicMock()
        mock_episodic = MagicMock()
        logs = []

        with patch.dict("config.CONFIG", {"summarize_evict_skip_recent": True, "summarize_evict_threshold": 200}):
            self.svc.summarize_and_evict(
                log=logs.append,
                provider_svc=mock_provider,
                episodic_store=mock_episodic,
                session_id_fn=lambda: "sess-123",
                model_lookup=lambda: "qwen",
            )

        # 3 evicted, 2 remaining
        self.assertEqual(len(self.svc.history_snapshot()), 2)
        mock_provider.execute_with_fallback.assert_not_called()
        mock_episodic.assert_called_once()
        self.assertIn("quick summary", "".join(logs))

    def test_summarize_and_evict_full_pipeline(self) -> None:
        # Long content triggering actual provider summarization
        for i in range(5):
            self.svc.append_history("user", f"Long prompt {i} " + "data " * 50)

        mock_provider = MagicMock()
        mock_provider.execute_with_fallback.return_value = (
            {"content": "<thinking>Summary</thinking>Conversation focused on database schemas."},
            None,
        )
        mock_episodic = MagicMock()
        logs = []

        with patch.dict("config.CONFIG", {"summarize_evict_skip_recent": False}):
            self.svc.summarize_and_evict(
                log=logs.append,
                provider_svc=mock_provider,
                episodic_store=mock_episodic,
                session_id_fn=lambda: "sess-abc",
                model_lookup=lambda: "llama-3.1",
            )

        self.assertEqual(len(self.svc.history_snapshot()), 2)
        mock_provider.execute_with_fallback.assert_called_once()
        mock_episodic.assert_called_once()
        self.assertIn("Conversation focused on database schemas", self.svc.compressed_context_summary)


if __name__ == "__main__":
    unittest.main()
