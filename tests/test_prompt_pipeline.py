"""Unit tests for services.prompt_pipeline — Prompt assembly middleware [REW-12]."""

import os
import tempfile
import unittest
from unittest.mock import MagicMock, patch

from services.prompt_pipeline import (
    BudgetTruncator,
    MemoryFilter,
    PersonaFilter,
    PromptContext,
    PromptFilter,
    PromptPipeline,
    ToolSchemaFilter,
)


class TestBudgetTruncator(unittest.TestCase):
    """Verifies context budget calculation and newline-aware truncation."""

    def test_truncate_text_within_budget(self):
        text = "Short text within budget."
        result = BudgetTruncator.truncate_text(text, 100)
        self.assertEqual(result, text)

    def test_truncate_text_clean_newline_boundary(self):
        text = "Line 1: System info\nLine 2: Context notes\nLine 3: Extra data\nLine 4: Overflow text"
        # Truncate around line 3
        result = BudgetTruncator.truncate_text(text, 55)
        self.assertTrue(result.endswith("\n... [TRUNCATED FOR CONTEXT BUDGET]"))
        self.assertIn("Line 2: Context notes", result)
        self.assertNotIn("Line 4: Overflow text", result)

    def test_truncate_text_no_convenient_newline(self):
        text = "A" * 100
        result = BudgetTruncator.truncate_text(text, 50)
        self.assertEqual(result, "A" * 50 + "\n... [TRUNCATED FOR CONTEXT BUDGET]")

    def test_budget_truncator_applies_to_context_text(self):
        ctx = PromptContext(
            system_prompt="System instructions: " + ("X" * 500),
            context_text="Context details: " + ("Y" * 4000),
            budget_chars=2000,
        )
        truncator = BudgetTruncator()
        result_ctx = truncator.apply(ctx)
        self.assertLessEqual(len(result_ctx.system_prompt) + len(result_ctx.context_text), 2100)
        self.assertTrue(result_ctx.context_text.endswith("... [TRUNCATED FOR CONTEXT BUDGET]"))


class TestPersonaFilter(unittest.TestCase):
    """Verifies agent behavior contract injection and sanitization."""

    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.agent_dir = os.path.join(self.temp_dir.name, "agent")
        os.makedirs(self.agent_dir, exist_ok=True)

        contract_content = (
            "---\n"
            "name: Kokertech\n"
            "version: 4.2\n"
            "---\n"
            "> Changelog: updated gates\n"
            "> Note: internal only\n\n"
            "## Persona Invariants\n"
            "Zero-trust engineering always.\n"
            "Always verify with tests.\n"
        )
        with open(os.path.join(self.agent_dir, "Kokertech.agent.md"), "w", encoding="utf-8") as f:
            f.write(contract_content)

    def tearDown(self):
        self.temp_dir.cleanup()

    @patch.dict("config.CONFIG", {"god_reviewer_contract": False}, clear=False)
    def test_contract_disabled_via_config(self):
        ctx = PromptContext(system_prompt="Base prompt", workspace=self.temp_dir.name)
        flt = PersonaFilter(workspace=self.temp_dir.name)
        res = flt.apply(ctx)
        self.assertEqual(res.system_prompt, "Base prompt")

    @patch.dict("config.CONFIG", {"god_reviewer_contract": True, "active_agent": "Kokertech"}, clear=False)
    def test_contract_injected_and_frontmatter_stripped(self):
        """ANTI-FRAGILITY: contract injection depends on the empty-agent
        fallback — this context never sets ``active_agent``, so the filter
        must resolve ``CONFIG["active_agent"]`` (``Kokertech``) to find the
        contract file. That fallback is owned by
        ``test_active_agent_default_empty_honors_config_buffy``.
        """
        ctx = PromptContext(system_prompt="Base prompt", workspace=self.temp_dir.name)
        flt = PersonaFilter(workspace=self.temp_dir.name)
        res = flt.apply(ctx)
        self.assertIn("[AGENT CONTRACT: Kokertech]", res.system_prompt)
        self.assertIn("## Persona Invariants", res.system_prompt)
        self.assertIn("Zero-trust engineering always.", res.system_prompt)
        self.assertNotIn("Changelog: updated gates", res.system_prompt)
        self.assertNotIn("name: Kokertech", res.system_prompt)
        self.assertTrue(res.system_prompt.endswith("[END AGENT CONTRACT]"))

    @patch.dict("config.CONFIG", {"god_reviewer_contract": True}, clear=False)
    def test_contract_missing_file_fails_soft(self):
        ctx = PromptContext(system_prompt="Base prompt", active_agent="NonExistentAgent", workspace=self.temp_dir.name)
        flt = PersonaFilter(workspace=self.temp_dir.name)
        res = flt.apply(ctx)
        self.assertEqual(res.system_prompt, "Base prompt")

    @patch.dict("config.CONFIG", {"god_reviewer_contract": True, "active_agent": "Kokertech"}, clear=False)
    def test_contract_skipped_when_budget_deficit(self):
        """When avail_contract <= 0, contract injection is cleanly omitted to defend context window."""
        ctx = PromptContext(
            system_prompt="Base prompt " + ("A" * 2000),
            budget_chars=3000,
            workspace=self.temp_dir.name,
        )
        flt = PersonaFilter(workspace=self.temp_dir.name)
        res = flt.apply(ctx)
        self.assertNotIn("[AGENT CONTRACT: Kokertech]", res.system_prompt)


    @patch.dict("config.CONFIG", {"god_reviewer_contract": True, "active_agent": "Buffy"}, clear=False)
    def test_active_agent_default_empty_honors_config_buffy(self):
        """REGRESSION GUARD (Batch 2B): PromptContext.active_agent='' lets CONFIG['active_agent']='Buffy' take effect."""
        with open(os.path.join(self.agent_dir, "Buffy.agent.md"), "w", encoding="utf-8") as f:
            f.write("## Buffy Rules\nMinimal targeted edits.\n")
        ctx = PromptContext(system_prompt="Base prompt", workspace=self.temp_dir.name)
        self.assertEqual(ctx.active_agent, "")
        flt = PersonaFilter(workspace=self.temp_dir.name)
        res = flt.apply(ctx)
        self.assertIn("[AGENT CONTRACT: Buffy]", res.system_prompt)
        self.assertIn("Minimal targeted edits.", res.system_prompt)

    @patch.dict("config.CONFIG", {"god_reviewer_contract": True, "active_agent": "Kokertech"}, clear=False)
    def test_persona_filter_uses_resolve_bundled_dir_when_no_workspace(self):
        """REGRESSION GUARD (Batch 2B): PersonaFilter resolves bundled agent/ dir via config._resolve_bundled_dir."""
        with patch("config._resolve_bundled_dir", return_value=self.agent_dir) as mock_resolve:
            ctx = PromptContext(system_prompt="Base prompt", workspace="")
            flt = PersonaFilter()
            res = flt.apply(ctx)
        mock_resolve.assert_called_with("agent")
        self.assertIn("[AGENT CONTRACT: Kokertech]", res.system_prompt)


class TestMemoryFilter(unittest.TestCase):
    """Verifies memory metrics cleaning, KV-cache prefixing, and context construction."""

    def test_clean_memory_metrics(self):
        raw = "User preference (importance=0.85, score=0.92) for dark mode (score=0.7)."
        cleaned = MemoryFilter.clean_memory_metrics(raw)
        self.assertEqual(cleaned, "User preference for dark mode.")

    def test_clean_memory_metrics_handles_unclosed_and_bracketed_tags(self):
        raw = "Memory item [METRIC: score=0.92, importance=5 with trailing text [METRIC: truncated"
        cleaned = MemoryFilter.clean_memory_metrics(raw)
        self.assertNotIn("[METRIC:", cleaned)

    def test_clean_memory_metrics_empty(self):
        self.assertEqual(MemoryFilter.clean_memory_metrics(""), "")
        self.assertEqual(MemoryFilter.clean_memory_metrics("No metrics"), "No metrics")

    def test_strip_thinking_blocks(self):
        raw = "Summary preamble <think>internal reasoning process</think> final summary."
        cleaned = MemoryFilter.strip_thinking_blocks(raw)
        self.assertEqual(cleaned, "Summary preamble final summary.")

    def test_strip_thinking_blocks_supports_thinking_tag_and_case_insensitive(self):
        """REGRESSION GUARD (Batch 2B): _THINK_RE strips both <think> and <thinking> case-insensitively."""
        raw = "<THINKING>chain of thought\nline 2</THINKING>  Final answer."
        cleaned = MemoryFilter.strip_thinking_blocks(raw)
        self.assertEqual(cleaned, "Final answer.")

    def test_build_dynamic_context_text_omits_empty_sentinels(self):
        flt = MemoryFilter()
        empty_episodic = "No episodic journal available."
        empty_context = "No relevant memories found."
        dyn = flt.build_dynamic_context_text(empty_episodic, empty_context)
        self.assertEqual(dyn, "")

    def test_build_dynamic_context_text_formats_valid_entries(self):
        flt = MemoryFilter()
        epi = "Discussed Sprint 28 tasks."
        ctx_mem = "User prefers offline workflows."
        dyn = flt.build_dynamic_context_text(epi, ctx_mem, bias_feedback="[BIAS] Focus on TDD")
        self.assertIn("[INTERNAL CONTEXT - DO NOT REPEAT IN OUTPUT]", dyn)
        self.assertIn("[TOP RELEVANT ENTRIES]\nDiscussed Sprint 28 tasks.", dyn)
        self.assertIn("[LONG-TERM MEMORY]\nUser prefers offline workflows.", dyn)
        self.assertIn("[BIAS] Focus on TDD", dyn)

    def test_apply_static_prefix_separation(self):
        ctx = PromptContext(
            persona="Kokertech Persona",
            user_profile="Developer Profile",
            episodic_context="Recent session notes",
            weighted_episodic="Top query hit",
            long_term_context="Deep archival memory",
            static_prefix=True,
        )
        flt = MemoryFilter()
        res = flt.apply(ctx)
        # Static context block should not contain dynamic per-turn entries
        self.assertNotIn("Top query hit", res.context_text)
        self.assertNotIn("Deep archival memory", res.context_text)
        # Dynamic block contains them
        self.assertIn("Top query hit", res.dynamic_context_text)
        self.assertIn("Deep archival memory", res.dynamic_context_text)

    def test_apply_non_static_prefix_inlines_memories(self):
        ctx = PromptContext(
            persona="Kokertech Persona",
            episodic_context="Recent session notes",
            weighted_episodic="Top query hit",
            long_term_context="Deep archival memory",
            static_prefix=False,
        )
        flt = MemoryFilter()
        res = flt.apply(ctx)
        self.assertIn("[TOP RELEVANT ENTRIES (weighted by importance + topic match)]\nTop query hit", res.context_text)
        self.assertIn("[LONG-TERM MEMORY]\nDeep archival memory", res.context_text)
        self.assertEqual(res.dynamic_context_text, "")


class TestToolSchemaFilter(unittest.TestCase):
    """Verifies progressive disclosure tool schemas and bias feedback."""

    def test_bias_feedback_injected_when_not_static_prefix(self):
        ctx = PromptContext(
            system_prompt="Base instructions.",
            bias_feedback="\n[BIAS WARNING] High priority",
            static_prefix=False,
        )
        flt = ToolSchemaFilter(prompt_service=None, plugin_registry=None)
        res = flt.apply(ctx)
        self.assertIn("[BIAS WARNING] High priority", res.system_prompt)

    def test_bias_feedback_not_in_system_prompt_when_static_prefix(self):
        ctx = PromptContext(
            system_prompt="Base instructions.",
            bias_feedback="\n[BIAS WARNING] High priority",
            static_prefix=True,
        )
        flt = ToolSchemaFilter(prompt_service=None, plugin_registry=None)
        res = flt.apply(ctx)
        self.assertNotIn("[BIAS WARNING]", res.system_prompt)

    def test_delegates_to_prompt_service_disclosure(self):
        mock_svc = MagicMock()
        mock_svc.inject_progressive_disclosure.return_value = "Base instructions.\n[TOOLS]"
        mock_registry = MagicMock()

        ctx = PromptContext(system_prompt="Base instructions.", user_query="check system health")
        flt = ToolSchemaFilter(prompt_service=mock_svc, plugin_registry=mock_registry)
        res = flt.apply(ctx)

        mock_svc.inject_progressive_disclosure.assert_called_once()
        self.assertEqual(res.system_prompt, "Base instructions.\n[TOOLS]")


class TestPromptPipeline(unittest.TestCase):
    """Verifies pipeline orchestration, chaining, and message assembly."""

    def test_custom_filter_execution_sequence(self):
        class PrefixFilter(PromptFilter):
            def apply(self, ctx: PromptContext) -> PromptContext:
                ctx.system_prompt = "Prefix: " + ctx.system_prompt
                return ctx

        class SuffixFilter(PromptFilter):
            def apply(self, ctx: PromptContext) -> PromptContext:
                ctx.system_prompt = ctx.system_prompt + " :Suffix"
                return ctx

        pipeline = PromptPipeline([PrefixFilter(), SuffixFilter()])
        ctx = PromptContext(system_prompt="Body")
        res = pipeline.process(ctx)
        self.assertEqual(res.system_prompt, "Prefix: Body :Suffix")

    def test_filter_failure_fails_soft(self):
        class BrokenFilter(PromptFilter):
            def apply(self, ctx: PromptContext) -> PromptContext:
                raise ValueError("Filter crash")

        class SafeFilter(PromptFilter):
            def apply(self, ctx: PromptContext) -> PromptContext:
                ctx.system_prompt += " (safe)"
                return ctx

        pipeline = PromptPipeline([BrokenFilter(), SafeFilter()])
        ctx = PromptContext(system_prompt="Start")
        res = pipeline.process(ctx)
        self.assertEqual(res.system_prompt, "Start (safe)")

    def test_assemble_messages_with_dynamic_context(self):
        ctx = PromptContext(
            system_prompt="System instructions",
            context_text="Static context",
            dynamic_context_text="[DYNAMIC INTERNAL CONTEXT]",
            static_prefix=True,
        )
        history = [
            {"role": "user", "content": "Prior question"},
            {"role": "assistant", "content": "Prior answer"},
            {"role": "user", "content": "Current question"},
        ]
        pipeline = PromptPipeline([])
        messages = pipeline.assemble_messages(ctx, history=history)

        self.assertEqual(messages[0]["role"], "system")
        self.assertEqual(messages[0]["content"], "System instructions\n\nStatic context")
        self.assertEqual(messages[1], {"role": "user", "content": "Prior question"})
        self.assertEqual(messages[2], {"role": "assistant", "content": "Prior answer"})
        # Dynamic context should be prepended to the final user query
        self.assertEqual(messages[3]["role"], "user")
        self.assertEqual(
            messages[3]["content"],
            "[DYNAMIC INTERNAL CONTEXT]\n\nCurrent question",
        )

    def test_run_convenience_method(self):
        pipeline = PromptPipeline([])
        ctx = PromptContext(system_prompt="Sys", context_text="Ctx")
        history = [{"role": "user", "content": "Hello"}]
        processed_ctx, messages = pipeline.run(ctx, history=history)
        self.assertIs(processed_ctx, ctx)
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0]["content"], "Sys\n\nCtx")
        self.assertEqual(messages[1]["content"], "Hello")


if __name__ == "__main__":
    unittest.main()
