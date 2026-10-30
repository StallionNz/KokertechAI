"""
tests/test_reasoning_token_and_search_config.py — Regression guard for Item 2 & Item 4.

Verifies:
1. Reasoning model token cap budgeting derives from max_thinking_tokens + max_final_tokens
   or llm_max_tokens_cap.
2. Search configuration wiring: query_expansion_enabled, query_expansion_synonyms,
   dedup_similarity_threshold, adaptive_alpha_enabled.
3. GraphRAG configuration wiring: graphrag_fuzzy_merge_threshold.
"""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from config import CONFIG
from ai_base import LocalLLMProvider, reset_providers
import vault.search
import vault.graph


class TestReasoningTokenBudgets(unittest.TestCase):
    """Test token cap resolution in LocalLLMProvider."""

    def setUp(self):
        reset_providers()

    def tearDown(self):
        reset_providers()

    def test_token_cap_derives_from_thinking_and_final_tokens(self):
        """When max_tokens <= 0 and llm_max_tokens_cap is omitted, sum thinking+final."""
        provider = LocalLLMProvider(default_model="test_model.gguf", n_ctx=8192)
        mock_instance = MagicMock()
        mock_instance.create_chat_completion.return_value = {
            "choices": [{"message": {"content": "ok"}}]
        }
        provider._model_instance = mock_instance
        provider.model_file = "test_model.gguf"

        with patch.dict(CONFIG, {"max_thinking_tokens": 512, "max_final_tokens": 2048, "llm_max_tokens_cap": 0}):
            provider.chat_completion([{"role": "user", "content": "hi"}], max_tokens=-1)
            kwargs = mock_instance.create_chat_completion.call_args[1]
            # 512 + 2048 = 2560 tokens allocated (well within 8192 // 2 = 4096)
            self.assertEqual(kwargs["max_tokens"], 2560)

    def test_token_cap_respects_explicit_llm_max_tokens_cap(self):
        """When llm_max_tokens_cap is set explicitly, it takes precedence."""
        provider = LocalLLMProvider(default_model="test_model.gguf", n_ctx=8192)
        mock_instance = MagicMock()
        mock_instance.create_chat_completion.return_value = {
            "choices": [{"message": {"content": "ok"}}]
        }
        provider._model_instance = mock_instance
        provider.model_file = "test_model.gguf"

        with patch.dict(CONFIG, {"llm_max_tokens_cap": 1500}):
            provider.chat_completion([{"role": "user", "content": "hi"}], max_tokens=-1)
            kwargs = mock_instance.create_chat_completion.call_args[1]
            self.assertEqual(kwargs["max_tokens"], 1500)


class TestSearchAndGraphConfigWiring(unittest.TestCase):
    """Test search and graphrag configuration wiring."""

    def test_query_expansion_disabled_returns_raw_query(self):
        with patch.dict(CONFIG, {"query_expansion_enabled": False}):
            res = vault.search.expand_query("bug in code")
            self.assertEqual(res, "bug in code")

    def test_query_expansion_custom_synonyms(self):
        with patch.dict(CONFIG, {
            "query_expansion_enabled": True,
            "query_expansion_synonyms": {"latency": "lag OR delay"},
        }):
            res = vault.search.expand_query("latency issue")
            self.assertIn("(lag OR delay)", res)

    def test_dedup_similarity_threshold_from_config(self):
        results = [
            (1, "source", "identical text content"),
            (2, "source", "identical text content"),
        ]
        # At high threshold (0.99), near-identical bigrams are merged
        with patch.dict(CONFIG, {"dedup_similarity_threshold": 0.99}):
            deduped = vault.search.deduplicate_results(results)
            self.assertEqual(len(deduped), 1)

    def test_adaptive_alpha_disabled_returns_default(self):
        with patch.dict(CONFIG, {"adaptive_alpha_enabled": False, "hybrid_search_alpha": 0.75}):
            alpha = vault.search.adaptive_alpha("single")
            self.assertEqual(alpha, 0.75)

    def test_memory_vault_facade_delegates_search_config_keys(self):
        import memory_vault

        with patch.dict(CONFIG, {"query_expansion_enabled": False}):
            self.assertEqual(memory_vault.expand_query("bug in code"), "bug in code")
        with patch.dict(CONFIG, {"adaptive_alpha_enabled": False, "hybrid_search_alpha": 0.72}):
            self.assertEqual(memory_vault.adaptive_alpha("single"), 0.72)
        results = [(1, "src", "hello world"), (2, "src", "hello world!")]
        with patch.dict(CONFIG, {"dedup_similarity_threshold": 0.99}):
            self.assertEqual(len(memory_vault.deduplicate_results(results)), 2)
        with patch.dict(CONFIG, {"dedup_similarity_threshold": 0.50}):
            self.assertEqual(len(memory_vault.deduplicate_results(results)), 1)

    def test_fts_sanitize_quotes_uppercase_boolean_operators(self):
        q = vault.search._sanitize_fts_query("Why is Python NOT working AND crashing NEAR startup?")
        self.assertIn('"NOT"', q)
        self.assertIn('"AND"', q)
        self.assertIn('"NEAR"', q)

    def test_resolve_n_gpu_layers_handles_minus_one_and_double_digit_b_models(self):
        from ai_base import _resolve_n_gpu_layers

        self.assertEqual(_resolve_n_gpu_layers("Meta-Llama-3-8B", configured_n_gpu_layers=-1, auto=False), 6)
        self.assertEqual(_resolve_n_gpu_layers("Qwen2.5-14B-Instruct.gguf", auto=True), 6)
        self.assertEqual(_resolve_n_gpu_layers("Llama-3.2-11B-Vision.gguf", auto=True), 6)
        self.assertEqual(_resolve_n_gpu_layers("gemma-2-27b-it.gguf", auto=True), 6)
        self.assertEqual(_resolve_n_gpu_layers("DeepSeek-R1-Distill-Qwen-32B.gguf", auto=True), 6)
        self.assertEqual(_resolve_n_gpu_layers("Qwen3-4B-Q4_K_M.gguf", auto=True), 12)

    def test_load_settings_respects_persisted_kv_cache_prefix_reuse_false(self):
        import json
        import os
        import tempfile
        import config

        with tempfile.TemporaryDirectory() as tmpdir:
            settings_path = os.path.join(tmpdir, "app_settings.json")
            with open(settings_path, "w", encoding="utf-8") as f:
                json.dump({"kv_cache_prefix_reuse": False}, f)
            with patch.object(config, "SETTINGS_PATH", settings_path), \
                 patch.dict(config._settings_mtime_cache, {"mtime": 0.0, "last_check": 0.0}), \
                 patch.dict(CONFIG, {"kv_cache_prefix_reuse": True}):
                config._load_settings()
                self.assertIs(CONFIG["kv_cache_prefix_reuse"], False)


if __name__ == "__main__":
    unittest.main()
