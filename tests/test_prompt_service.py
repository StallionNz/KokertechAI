"""tests/test_prompt_service.py — Unit tests for PromptService.

ANTI-FRAGILITY / REGRESSION GUARD (per KNOWLEDGE.md §12):
Covers services/prompt_service.py:
1. Delegation to PromptBuilder (system prompt, summarization prompt, context, messages).
2. Progressive disclosure tool category registration (<<LOAD_TOOLS:...>>), TTL decay, eviction,
   and schema injection into system prompt.
3. parse_ai() in structured XML mode (XML parser + regex fallback) and freeform mode.
4. parse_tool_calls() extracting <<TOOL_CALL:...>> directives with malformed-input tolerance.
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from services.prompt_service import PromptService


class TestPromptServiceDelegations(unittest.TestCase):
    """REGRESSION GUARD: Verify PromptService delegations to PromptBuilder."""

    def setUp(self) -> None:
        self.svc = PromptService()

    def test_build_system_prompt_default(self) -> None:
        prompt = self.svc.build_system_prompt(mode="structured")
        self.assertIsInstance(prompt, str)
        self.assertIn("Kokertech", prompt)

    def test_build_summarization_prompt(self) -> None:
        prompt = self.svc.build_summarization_prompt()
        self.assertIsInstance(prompt, str)
        self.assertIn("summary", prompt.lower())

    def test_build_context_text(self) -> None:
        ctx = self.svc.build_context_text(
            persona="God Reviewer v4.2",
            context="Critical SQLite lock defense invariant",
        )
        self.assertIsInstance(ctx, str)
        self.assertIn("God Reviewer v4.2", ctx)
        self.assertIn("Critical SQLite lock defense invariant", ctx)

    def test_build_messages_structure(self) -> None:
        messages = self.svc.build_messages(
            system_prompt="System instructions",
            context_text="Runtime context",
            history=[{"role": "user", "content": "hello"}],
            user_input="How are you?",
        )
        self.assertIsInstance(messages, list)
        self.assertGreaterEqual(len(messages), 2)
        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[-1]["role"], "user")

    def test_build_messages_with_dynamic_model_budget(self) -> None:
        """Dynamic budget from model_name evicts older history for compact models."""
        long_history = [
            {"role": "user", "content": "A" * 1500},
            {"role": "assistant", "content": "B" * 1500},
            {"role": "user", "content": "C" * 1500},
            {"role": "assistant", "content": "D" * 1500},
        ]
        # qwen2.5-0.5b has token limit 1024 => 2867 chars budget
        messages = self.svc.build_messages(
            system_prompt="sys",
            context_text="ctx",
            history=long_history,
            user_input="latest",
            model_name="qwen2.5-0.5b",
        )
        total_chars = sum(len(m["content"]) for m in messages)
        self.assertLessEqual(total_chars, 2867)
        self.assertEqual(messages[0]["role"], "system")
        # Invariant: Turn alternation must never leave an orphaned assistant turn after system
        self.assertEqual(messages[1]["role"], "user")
        self.assertEqual(messages[-1]["content"], "latest")

    def test_build_messages_with_explicit_budget_override(self) -> None:
        """Explicit budget parameter overrides model budget calculation."""
        history = [
            {"role": "user", "content": "X" * 1000},
            {"role": "assistant", "content": "Y" * 1000},
            {"role": "user", "content": "Z" * 1000},
        ]
        messages = self.svc.build_messages(
            system_prompt="sys",
            context_text="ctx",
            history=history,
            user_input="final",
            budget=800,
        )
        total_chars = sum(len(m["content"]) for m in messages)
        self.assertLessEqual(total_chars, 800)
        self.assertEqual(messages[-1]["content"], "final")

    def test_compute_model_input_budget_tag_resolution(self) -> None:
        """Verify model tags resolve to correct character budgets."""
        from services.provider_service import compute_model_input_budget
        # 1024 * 4 * 0.7 = 2867
        self.assertEqual(compute_model_input_budget("qwen2.5-0.5b-chat"), 2867)
        # 2048 * 4 * 0.7 = 5734
        self.assertEqual(compute_model_input_budget("gemma:2b-instruct"), 5734)
        # 4096 * 4 * 0.7 = 11468 (unknown default)
        self.assertEqual(compute_model_input_budget("unknown-model-xyz"), 11468)
        self.assertEqual(compute_model_input_budget(None), 11468)
        # 100000 * 4 * 0.7 = 280000
        self.assertEqual(compute_model_input_budget("claude-3-opus"), 280000)


class TestPromptServiceProgressiveDisclosure(unittest.TestCase):
    """REGRESSION GUARD: Verify progressive tool disclosure lifecycle & TTL management."""

    def setUp(self) -> None:
        self.svc = PromptService()

    def test_register_pending_load_single_and_multi(self) -> None:
        ai_text = "I need files. <<LOAD_TOOLS: file_io, git_tracker >>"
        logs = []
        self.svc.register_pending_load(ai_text, log=logs.append)
        self.assertIn("file_io", self.svc._pending_tool_loads)
        self.assertIn("git_tracker", self.svc._pending_tool_loads)
        self.assertEqual(len(logs), 1)

    def test_register_pending_load_no_match(self) -> None:
        self.svc.register_pending_load("No tool requests here")
        self.assertEqual(len(self.svc._pending_tool_loads), 0)

    def test_finalize_loaded_categories_and_ttl(self) -> None:
        self.svc._pending_tool_loads.update(["file_io", "terminal"])
        self.svc.finalize_loaded_categories()
        self.assertEqual(len(self.svc._pending_tool_loads), 0)
        self.assertEqual(self.svc._loaded_tool_categories["file_io"], 3)
        self.assertEqual(self.svc._loaded_tool_categories["terminal"], 3)

    def test_decay_pending_tool_loads_eviction(self) -> None:
        self.svc._loaded_tool_categories = {
            "active_tool": 2,
            "expiring_tool": 0,
        }
        evicted_logs = []
        evicted = self.svc.decay_pending_tool_loads(log=evicted_logs.append)
        self.assertIn("expiring_tool", evicted)
        self.assertNotIn("expiring_tool", self.svc._loaded_tool_categories)
        self.assertEqual(self.svc._loaded_tool_categories["active_tool"], 1)

    def test_categories_to_load_union(self) -> None:
        self.svc._pending_tool_loads.add("network")
        self.svc._loaded_tool_categories = {"filesystem": 2, "expired": 0}
        combined = self.svc.categories_to_load()
        self.assertIn("network", combined)
        self.assertIn("filesystem", combined)
        self.assertNotIn("expired", combined)

    def test_inject_progressive_disclosure_appends_schemas(self) -> None:
        mock_registry = MagicMock()
        mock_registry.progressive_disclosure_system_prompt.return_value = "\n[Tool categories available]"
        mock_registry.get_tools_for_llm.return_value = [
            {"name": "read_file", "description": "Read file contents"}
        ]
        self.svc._pending_tool_loads.add("filesystem")

        base_prompt = "Base system prompt."
        result = self.svc.inject_progressive_disclosure(base_prompt, mock_registry)
        self.assertIn("Base system prompt.", result)
        self.assertIn("[Tool categories available]", result)
        self.assertIn("[LOADED TOOL SCHEMAS", result)
        self.assertIn("read_file", result)
        self.assertEqual(self.svc._loaded_tool_categories.get("filesystem"), 3)


class TestPromptServiceParsing(unittest.TestCase):
    """REGRESSION GUARD: Structured XML and freeform AI parsing."""

    def test_parse_ai_freeform_plain(self) -> None:
        res = PromptService.parse_ai("Just plain response.", freeform=True)
        self.assertEqual(res["final"], "Just plain response.")
        self.assertEqual(res["thinking"], "")
        self.assertIsNone(res["command"])
        self.assertIn("ts", res)

    def test_parse_ai_freeform_with_action(self) -> None:
        text = 'Here is the answer: {"action": "RUN_CMD", "cmd": "dir"}'
        res = PromptService.parse_ai(text, freeform=True)
        self.assertIsNotNone(res["command"])
        self.assertEqual(res["command"]["action"], "RUN_CMD")

    def test_parse_ai_freeform_malformed_json_fallback(self) -> None:
        text = 'Bad json: {"action": broken...'
        res = PromptService.parse_ai(text, freeform=True)
        self.assertIsNone(res["command"])
        self.assertEqual(res["final"], text)

    def test_parse_ai_structured_xml_clean(self) -> None:
        content = (
            "<thinking>Reasoning step</thinking>\n"
            "<final_output>Final answer text</final_output>"
        )
        res = PromptService.parse_ai(content, freeform=False)
        self.assertEqual(res["thinking"], "Reasoning step")
        self.assertEqual(res["final"], "Final answer text")
        self.assertIsNone(res["command"])

    def test_parse_ai_structured_xml_with_command(self) -> None:
        content = (
            "<thinking>Planning tool call</thinking>\n"
            '<final_output>Executing: {"action": "SEARCH", "query": "python"}</final_output>'
        )
        res = PromptService.parse_ai(content, freeform=False)
        self.assertEqual(res["thinking"], "Planning tool call")
        self.assertIsNotNone(res["command"])
        self.assertEqual(res["command"]["action"], "SEARCH")

    def test_parse_ai_structured_regex_fallback(self) -> None:
        content = (
            "<thinking>Unclosed thinking tag\n"
            "<final_output>Valid output with & unescaped entity</final_output>"
        )
        res = PromptService.parse_ai(content, freeform=False)
        self.assertIn("Valid output", res["final"])

    def test_parse_ai_structured_no_tags_raw_content(self) -> None:
        content = "Raw conversational response without any XML tags"
        res = PromptService.parse_ai(content, freeform=False)
        self.assertEqual(res["final"], content)
        self.assertEqual(res["thinking"], "Synthesizing...")

    def test_parse_tool_calls_clean(self) -> None:
        content = (
            'I will check status:\n'
            '<<TOOL_CALL:{"action": "GET_STATUS", "target": "memory"}>>\n'
            'And search:\n'
            '<<TOOL_CALL:{"action": "SEARCH", "term": "sqlite"}>>'
        )
        calls = PromptService.parse_tool_calls(content)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["action"], "GET_STATUS")
        self.assertEqual(calls[1]["action"], "SEARCH")

    def test_parse_tool_calls_empty_or_malformed(self) -> None:
        self.assertEqual(PromptService.parse_tool_calls("No tools requested"), [])
        self.assertEqual(PromptService.parse_tool_calls('<<TOOL_CALL:{"no_action_field": 1}>>'), [])
        self.assertEqual(PromptService.parse_tool_calls('<<TOOL_CALL:{invalid_json}>>'), [])


class TestPromptServiceSchemaCaching(unittest.TestCase):
    """ANTI-FRAGILITY: [ENH-32] Cache token length estimates and schemas in progressive disclosure."""

    def setUp(self) -> None:
        self.svc = PromptService()
        self.mock_registry = MagicMock()
        self.mock_registry.progressive_disclosure_system_prompt.return_value = ""
        self.mock_registry.get_tools_for_llm.return_value = [
            {"action": "READ_FILE", "path": "test.txt"},
            {"action": "WRITE_FILE", "path": "out.txt"},
        ]

    def test_schema_cache_memoizes_and_reduces_calls(self) -> None:
        """Sequential turns with the same categories reuse cached JSON and token estimates."""
        self.svc.register_pending_load("<<LOAD_TOOLS:filesystem>>")
        prompt1 = self.svc.inject_progressive_disclosure("Base system prompt", self.mock_registry)
        self.assertIn("READ_FILE", prompt1)
        self.assertEqual(self.mock_registry.get_tools_for_llm.call_count, 1)

        # Second turn: filesystem is still persisting
        prompt2 = self.svc.inject_progressive_disclosure("Base system prompt", self.mock_registry)
        self.assertEqual(prompt1, prompt2)
        # Should NOT have called get_tools_for_llm again
        self.assertEqual(self.mock_registry.get_tools_for_llm.call_count, 1)

        estimate = self.svc.get_cached_schema_token_estimate(["filesystem"])
        self.assertGreater(estimate, 0)

    def test_clear_schema_cache(self) -> None:
        """Clearing schema cache purges memoized schemas."""
        self.svc.register_pending_load("<<LOAD_TOOLS:code>>")
        self.svc.inject_progressive_disclosure("System", self.mock_registry)
        self.assertGreater(self.svc.get_cached_schema_token_estimate(["code"]), 0)

        self.svc.clear_schema_cache()
        self.assertEqual(self.svc.get_cached_schema_token_estimate(["code"]), 0)

    def test_concurrent_schema_caching(self) -> None:
        """Concurrent threads calling progressive disclosure execute thread-safely."""
        import threading
        errors = []

        def worker(cat: str):
            try:
                for _ in range(5):
                    self.svc.register_pending_load(f"<<LOAD_TOOLS:{cat}>>")
                    self.svc.inject_progressive_disclosure("Prompt", self.mock_registry)
            except Exception as e:
                errors.append(e)

        threads = [threading.Thread(target=worker, args=(f"cat_{i}",)) for i in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
