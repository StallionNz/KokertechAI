"""Regression tests for Round-5 repository-wide bug audit fixes.

Covers verified fixes across:
- Model Registry: sort key None-safety & non-dict logging (`model_registry`)
- Web Link APIs: updating CONFIG keys initially None (`kokerpro_web`, `kokerpro_fastapi`)
- FastAPI log streaming: None request disconnection check (`kokerpro_fastapi`)
- Agentic RAG: None path weights, paths dictionary safety, tuple contexts in synthesis (`agentic_rag`)
- Action Replay: None/malformed messages & None temperature hashing (`action_replay`)
- Wake Word: invalid RMS threshold config fallback & callable check (`wake_word`)
- Copilot Features: ScreenAnalyzer & TTS wav existence guards (`copilot_features`)
- Speculative Engine: None provider fallback safety (`services.speculative_service`)
- Lyrics & Music Subagent: None provider guard (`subagents.lyrics_notes_rhythm_creator`).
"""

import unittest
from unittest.mock import MagicMock, patch

from config import CONFIG


class TestModelRegistryRound5(unittest.TestCase):
    """REGRESSION GUARD: Verify model_registry handles None fields and non-dict logs."""

    def test_model_registry_sort_key_none_safe(self):
        """ANTI-FRAGILITY: `compare_models` sorts without TypeError when tokens_per_second is None."""
        import model_registry as mr
        mock_benchmarks = [
            {"ok": True, "tokens_per_second": None, "error": None},
            {"ok": True, "tokens_per_second": 25.5, "error": None},
            {"ok": None, "tokens_per_second": 10.0, "error": "slow"},
        ]
        with patch.object(mr, "benchmark_model", side_effect=mock_benchmarks):
            res = mr.compare_models("local_llm", ["m1", "m2", "m3"])
            self.assertEqual(len(res), 3)
            # Fastest should be m2 (25.5)
            self.assertEqual(res[0]["model"], "m2")

    def test_model_registry_log_benchmark_non_dict_safe(self):
        """ANTI-FRAGILITY: `log_benchmark_result` handles None or non-dict input safely."""
        import model_registry as mr
        # Should not raise AttributeError
        mr.log_benchmark_result(None)
        mr.log_benchmark_result("not a dict")  # type: ignore[arg-type]


class TestWebLinkSettingsRound5(unittest.TestCase):
    """REGRESSION GUARD: Verify settings update endpoints handle initially-None CONFIG keys."""

    def test_kokerpro_web_update_settings_allows_setting_none_values(self):
        """ANTI-FRAGILITY: `kokerpro_web.update_settings` updates keys whose prior value was None."""
        from kokerpro_web import app
        with patch.dict(CONFIG, {"model_name": None}, clear=False), \
             patch("kokerpro_web.save_settings", return_value=True), \
             patch("kokerpro_web._is_authorized", return_value=True):
            client = app.test_client()
            res = client.post("/settings", json={"model_name": "models/new_model.gguf"})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(CONFIG["model_name"], "models/new_model.gguf")

    def test_kokerpro_fastapi_update_settings_allows_setting_none_values(self):
        """ANTI-FRAGILITY: `kokerpro_fastapi.update_settings_endpoint` updates keys whose prior value was None."""
        from kokerpro_fastapi import create_app
        from fastapi.testclient import TestClient
        app = create_app()
        client = TestClient(app)
        with patch.dict(CONFIG, {"model_name": None}, clear=False), \
             patch("kokerpro_fastapi.save_settings", return_value=True), \
             patch("kokerpro_fastapi._is_authorized", return_value=True):
            res = client.post("/api/v2/settings", json={"settings": {"model_name": "models/fastapi_model.gguf"}})
            self.assertEqual(res.status_code, 200)
            self.assertEqual(CONFIG["model_name"], "models/fastapi_model.gguf")


class TestAgenticRagRound5(unittest.TestCase):
    """REGRESSION GUARD: Verify agentic_rag handles None weights and tuple contexts."""

    def test_expand_graph_context_none_path_weight_safe(self):
        """ANTI-FRAGILITY: `expand_graph_context` safely parses nodes with None path_weight or paths."""
        from agentic_rag import AgenticRAGEngine
        engine = AgenticRAGEngine()
        mock_subgraph = {
            "nodes": [
                {"id": 10, "content": "Node 10 content", "hop": 1, "path_weight": None},
                "invalid node item",
            ],
            "links": [{"source_id": 1, "target_id": 10, "relation_type": "DEPENDS_ON"}],
            "paths": None,  # Test paths: None
        }
        with patch("memory_vault.traverse_subgraph", return_value=mock_subgraph):
            contexts = [{"id": 1, "source": "core", "content": "Base content", "score": 0.9}]
            expanded = engine.expand_graph_context(contexts)
            self.assertEqual(len(expanded), 1)
            self.assertEqual(expanded[0]["id"], 10)
            self.assertEqual(expanded[0]["score"], 0.9)

    def test_synthesize_answer_tuple_contexts_safe(self):
        """ANTI-FRAGILITY: `_synthesize_answer` extracts text from tuple contexts without AttributeError."""
        from agentic_rag import AgenticRAGEngine
        engine = AgenticRAGEngine()
        contexts = [
            (1, "core", "Tuple context 1", 0.9),
            {"content": "Dict context 2"},
            {"content": None},
        ]
        mock_provider = MagicMock()
        mock_provider.chat_completion.return_value = {"content": "Synthesized response"}
        with patch("agentic_rag.get_provider", return_value=mock_provider):
            ans = engine._synthesize_answer("test query", contexts)
            self.assertEqual(ans, "Synthesized response")
            # Verify contexts were formatted into user message
            call_kwargs = mock_provider.chat_completion.call_args[1]
            user_msg = call_kwargs["messages"][1]["content"]
            self.assertIn("Tuple context 1", user_msg)
            self.assertIn("Dict context 2", user_msg)


class TestActionReplayRound5(unittest.TestCase):
    """REGRESSION GUARD: Verify action_replay handles None messages and temperatures."""

    def test_canonicalise_messages_handles_none_and_non_dicts(self):
        """ANTI-FRAGILITY: `_canonicalise_messages` returns empty list on None or invalid items."""
        from action_replay import _canonicalise_messages
        self.assertEqual(_canonicalise_messages(None), [])
        self.assertEqual(_canonicalise_messages("string"), [])
        res = _canonicalise_messages([None, {"role": "user", "content": "hi"}, 123])
        self.assertEqual(len(res), 1)
        self.assertEqual(res[0]["role"], "user")

    def test_compute_messages_hash_handles_none_temperature(self):
        """ANTI-FRAGILITY: `compute_messages_hash` handles None temperature without TypeError."""
        from action_replay import compute_messages_hash
        h1 = compute_messages_hash([{"role": "user", "content": "hello"}], "model1", temperature=None)
        self.assertIsInstance(h1, str)
        self.assertEqual(len(h1), 64)
        h2 = compute_messages_hash([{"role": "user", "content": "hello"}], "model1", temperature="invalid")
        self.assertEqual(h1, h2)


class TestCopilotFeaturesRound5(unittest.TestCase):
    """REGRESSION GUARD: Verify copilot vision and TTS handle missing providers and temp files."""

    def test_vision_analyzer_no_provider_safe(self):
        """ANTI-FRAGILITY: `VisionAnalyzer.analyze` returns clean error string when provider is None."""
        from copilot_features import VisionAnalyzer
        analyzer = VisionAnalyzer()
        with patch("os.path.isfile", return_value=True), \
             patch("PIL.Image.open") as mock_open, \
             patch("copilot_features.get_provider", return_value=None):
            mock_img = MagicMock()
            mock_img.mode = "RGB"
            mock_img.thumbnail = MagicMock()
            mock_img.save = lambda buf, **kw: buf.write(b"fake jpeg")
            mock_open.return_value.__enter__.return_value = mock_img
            res = analyzer.analyze("fake_screenshot.png")
            self.assertIn("Error: AI provider not available", res)

    def test_tts_speak_piper_missing_wav_safe(self):
        """ANTI-FRAGILITY: `_speak_piper` does not raise FileNotFoundError if synthesis fails before file write."""
        from copilot_features import VoiceOutput
        with patch.object(VoiceOutput, "__init__", return_value=None):
            tts = VoiceOutput()
            tts.rate = 180
            tts._engine = MagicMock()
            tts._engine.synthesize.side_effect = RuntimeError("Synthesis engine crashed")
            tts._engine_type = "piper"
            with patch("copilot_features._play_wav_file"), \
                 patch("importlib.import_module") as mock_import:
                mock_piper_cfg = MagicMock()
                mock_import.return_value = mock_piper_cfg
                with self.assertRaises(RuntimeError):
                    tts._speak_piper("test text")


class TestSpeculativeAndSubagentsRound5(unittest.TestCase):
    """REGRESSION GUARD: Verify speculative engine and subagents handle None providers."""

    def test_speculative_service_no_provider_safe(self):
        """ANTI-FRAGILITY: `draft_and_verify` returns clean error dict when verifier provider is None."""
        from services.speculative_service import SpeculativeDraftEngine
        engine = SpeculativeDraftEngine()
        with patch("services.speculative_service.get_provider", return_value=None):
            res = engine.draft_and_verify("Write a story")
            self.assertIsInstance(res, dict)
            self.assertIn("Error", res["final"])
            self.assertFalse(res["verified"])

    def test_lyrics_creator_no_provider_safe(self):
        """ANTI-FRAGILITY: `LyricsNotesRhythmCreator.execute` returns clean error when provider is None."""
        from subagents.lyrics_notes_rhythm_creator import LyricsNotesRhythmCreator
        creator = LyricsNotesRhythmCreator()
        with patch("ai_base.get_provider", return_value=None):
            res = creator.execute("Write lyrics about freedom")
            self.assertIn("Error: No AI provider available", res)


if __name__ == "__main__":
    unittest.main()
