"""tests/test_context_overflow_defense.py — Regression guard for context overflow & JSON unwrapping.

Tests:
1. parse_ai unwraps freeform JSON responses with 'response'/'message' key instead of raw JSON.
2. inject_progressive_disclosure proactively queues tool categories for system/health queries.
3. Controller dynamically evicts oldest history turns to prevent Context overflow on multi-turn chats.
4. Large long-term memory snippets are capped to snippet_max_chars before prompt compilation.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from config import CONFIG
from services.prompt_service import PromptService


class TestFreeformUnwrapping(unittest.TestCase):
    """Test parse_ai unwraps JSON-wrapped conversational responses in freeform mode."""

    def test_unwraps_response_key(self):
        content = '{"response": "Yo, Jacques! How is it going?"}'
        parsed = PromptService.parse_ai(content, freeform=True)
        self.assertEqual(parsed["final"], "Yo, Jacques! How is it going?")
        self.assertIsNone(parsed["command"])

    def test_unwraps_message_key(self):
        content = '{"message": "System status is healthy."}'
        parsed = PromptService.parse_ai(content, freeform=True)
        self.assertEqual(parsed["final"], "System status is healthy.")
        self.assertIsNone(parsed["command"])

    def test_preserves_action_commands(self):
        content = '{"action": "SYSTEM_STATUS"}'
        parsed = PromptService.parse_ai(content, freeform=True)
        self.assertEqual(parsed["command"], {"action": "SYSTEM_STATUS"})

    def test_preserves_mixed_prose_with_embedded_json_example(self):
        content = (
            "Here is how the API responds when a token expires:\n"
            '```json\n{"message": "Token expired"}\n```\n'
            "Make sure to refresh the token before retrying."
        )
        parsed = PromptService.parse_ai(content, freeform=True)
        self.assertEqual(parsed["final"], content)
        self.assertIsNone(parsed["command"])

    def test_preserves_multi_key_json_payload(self):
        content = '{"status": 500, "message": "Token expired"}'
        parsed = PromptService.parse_ai(content, freeform=True)
        self.assertEqual(parsed["final"], content)
        self.assertIsNone(parsed["command"])


class TestProgressiveDisclosureIntent(unittest.TestCase):
    """Test proactive intent tool category detection in progressive disclosure."""

    def test_detects_system_health(self):
        svc = PromptService()
        mock_registry = MagicMock()
        mock_registry.progressive_disclosure_system_prompt.return_value = "CATEGORIES"
        mock_registry.get_tools_for_llm.return_value = [{"name": "SYSTEM_STATUS"}]

        prompt = svc.inject_progressive_disclosure(
            "System Prompt", mock_registry, user_query="Check system health"
        )
        self.assertIn("SYSTEM_STATUS", prompt)
        mock_registry.get_tools_for_llm.assert_called_once()
        called_cats = mock_registry.get_tools_for_llm.call_args[0][0]
        self.assertIn("system", called_cats)

    def test_word_boundary_prevents_false_positive_substring_matches(self):
        svc = PromptService()
        mock_registry = MagicMock()
        mock_registry.progressive_disclosure_system_prompt.return_value = "CATEGORIES"

        prompt = svc.inject_progressive_disclosure(
            "System Prompt",
            mock_registry,
            user_query="Write a Python program to frame a profile picture",
        )
        self.assertEqual(prompt, "System PromptCATEGORIES")
        mock_registry.get_tools_for_llm.assert_not_called()


class TestContextHistoryPruning(unittest.TestCase):
    """Test controller evicts older history turns to prevent context overflow."""

    @patch("memory_vault.ensure_tables_exist")
    @patch("memory_vault.get_current_session_id", return_value=1)
    @patch("kokertechController.get_provider")
    def test_multi_turn_history_prunes_old_messages_to_fit_budget(
        self, mock_get_provider, mock_session, mock_tables
    ):
        from kokertechController import KokertechController

        ctrl = KokertechController()
        ctrl.provider = MagicMock()
        ctrl.provider.chat_completion.return_value = {"content": "ok"}
        ctrl.provider.active_n_ctx = 4096

        # Populate history with multiple turns
        for i in range(8):
            ctrl.history.append({"role": "user", "content": f"User question {i} " + "X" * 1200})
            ctrl.history.append({"role": "assistant", "content": f"Assistant reply {i} " + "Y" * 1200})

        with patch.dict(CONFIG, {"freeform_mode": True, "mock_mode": False}, clear=False):
            with patch.object(ctrl, "_load_target_model", return_value="Qwen3-4B-Q4_K_M.gguf"):
                with patch.object(ctrl, "parse_ai", return_value={"final": "All systems operational", "command": None, "thinking": ""}):
                    result = ctrl.process_input("Check system health")

        # Must not overflow; must successfully complete
        self.assertNotIn("Context overflow", result.get("final", ""))
        self.assertIsNone(result.get("error"))
        self.assertEqual(result["final"], "All systems operational")
        call_args = ctrl.provider.chat_completion.call_args
        sent_messages = call_args.kwargs.get("messages") or call_args.args[0]
        self.assertEqual(sent_messages[0]["role"], "system")
        self.assertEqual(sent_messages[1]["role"], "user")

    def test_normalize_chat_messages_drops_leading_assistant_after_system(self):
        from ai_base import _normalize_chat_messages

        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "assistant", "content": "orphaned reply"},
            {"role": "user", "content": "latest question"},
        ]
        norm = _normalize_chat_messages(msgs)
        self.assertEqual([m["role"] for m in norm], ["system", "user"])
        self.assertEqual(norm[1]["content"], "latest question")

    @patch("memory_vault.ensure_tables_exist")
    @patch("memory_vault.get_current_session_id", return_value=1)
    @patch("kokertechController.get_provider")
    def test_metadata_echo_and_dynamic_context_and_snippet_guards(
        self, mock_get_provider, mock_session, mock_tables
    ):
        from kokertechController import KokertechController

        ctrl = KokertechController()
        # F5: legitimate code parentheses with score= or importance= must not trigger sentinel
        self.assertFalse(ctrl._is_sentinel_response("Use model.fit(score=0.95) or rank(importance=1)."))
        self.assertTrue(ctrl._is_sentinel_response("Memory entry (importance=5, score=0.82)"))
        self.assertTrue(ctrl._is_sentinel_response("Memory entry (score=0.82, importance=5)"))

        # F12: legitimate memory containing 'no relevant' substring must be preserved
        dyn = ctrl._build_dynamic_context_text(
            "No episodic journal available.",
            "Note: there is no relevant RFC for this internal protocol.",
        )
        self.assertIn("no relevant RFC", dyn)
        dyn_empty = ctrl._build_dynamic_context_text(
            "No episodic journal available.",
            "No relevant memories found.",
        )
        self.assertEqual(dyn_empty, "")

        # F6: _fetch_context_components applies fts_snippet to long memories around query match
        long_doc = "A" * 400 + " special_keyword_target " + "B" * 400
        with patch("memory_vault.semantic_search", return_value=[(1, "fact", long_doc, 0.9)]):
            with patch.dict(CONFIG, {"snippet_max_chars": 200}, clear=False):
                comp = ctrl._fetch_context_components("special_keyword_target", "default")
        self.assertIn("special_keyword_target", comp["context"])
        self.assertLessEqual(len(comp["context"]), 210)


if __name__ == "__main__":
    unittest.main()
