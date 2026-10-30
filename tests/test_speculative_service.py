"""tests/test_speculative_service.py — Comprehensive unit tests for SpeculativeDraftEngine."""

import threading
import unittest
from unittest.mock import MagicMock, patch

from services.speculative_service import SpeculativeDraftEngine


class MockProvider:
    """Mock provider simulating LLM completions."""

    def __init__(self, response_text: str = "Mock response"):
        self.response_text = response_text
        self.chat_completion = MagicMock(return_value={"content": response_text})


class TestSpeculativeDraftEngine(unittest.TestCase):
    """Unit tests for speculative drafting workflows and provider dispatch."""

    def setUp(self):
        self.engine = SpeculativeDraftEngine(
            default_draft_model="tiny-draft",
            default_verifier_model="large-verifier",
        )
        self._vm_patch = patch("psutil.virtual_memory")
        mock_vm = self._vm_patch.start()
        mock_vm.return_value.percent = 45.0
        self.addCleanup(self._vm_patch.stop)

    @patch("services.speculative_service.CONFIG", {
        "speculative_drafting_enabled": False,
        "active_provider": "test_provider",
    })
    @patch("services.speculative_service.get_provider")
    def test_single_pass_when_speculative_disabled(self, mock_get_provider):
        mock_p = MockProvider("Direct verifier answer")
        mock_get_provider.return_value = mock_p

        res = self.engine.draft_and_verify(
            prompt="Hello world",
            verifier_model="large-verifier",
        )
        self.assertFalse(res["verified"])
        self.assertEqual(res["final"], "Direct verifier answer")
        self.assertEqual(res["draft"], "")
        mock_get_provider.assert_called_once_with(name="test_provider")

    @patch("services.speculative_service.CONFIG", {
        "speculative_drafting_enabled": True,
        "active_provider": "local_llm",
    })
    @patch("services.speculative_service.get_provider")
    def test_two_stage_speculative_drafting_success(self, mock_get_provider):
        draft_p = MockProvider("Preliminary draft content")
        verifier_p = MockProvider("Polished final content")

        def side_effect(name):
            if name == "draft_prov":
                return draft_p
            return verifier_p

        mock_get_provider.side_effect = side_effect

        res = self.engine.draft_and_verify(
            prompt="Explain gravity",
            draft_model="tiny-draft",
            verifier_model="large-verifier",
            draft_provider="draft_prov",
            verifier_provider="verify_prov",
        )
        self.assertTrue(res["verified"])
        self.assertEqual(res["final"], "Polished final content")
        self.assertEqual(res["draft"], "Preliminary draft content")
        self.assertEqual(res["draft_provider"], "draft_prov")
        self.assertEqual(res["verifier_provider"], "verify_prov")

    @patch("services.speculative_service.CONFIG", {
        "speculative_drafting_enabled": True,
        "active_provider": "local_llm",
    })
    @patch("services.speculative_service.get_provider")
    def test_cancellation_before_draft(self, mock_get_provider):
        cancel_event = threading.Event()
        cancel_event.set()

        res = self.engine.draft_and_verify(
            prompt="Cancel me",
            cancel_event=cancel_event,
        )
        self.assertTrue(res.get("cancelled"))
        self.assertIn("cancelled by user", res["final"])
        mock_get_provider.assert_not_called()

    @patch("services.speculative_service.CONFIG", {
        "speculative_drafting_enabled": True,
        "active_provider": "local_llm",
    })
    @patch("services.speculative_service.get_provider")
    def test_draft_failure_falls_back_to_verifier(self, mock_get_provider):
        failing_draft_p = MockProvider()
        failing_draft_p.chat_completion.side_effect = RuntimeError("OOM in draft")

        fallback_verifier_p = MockProvider("Direct verifier fallback")

        def side_effect(name):
            if name == "fail_draft":
                return failing_draft_p
            return fallback_verifier_p

        mock_get_provider.side_effect = side_effect

        res = self.engine.draft_and_verify(
            prompt="Test prompt",
            draft_model="tiny-draft",
            verifier_model="large-verifier",
            draft_provider="fail_draft",
            verifier_provider="verify_prov",
        )
        self.assertFalse(res["verified"])
        self.assertEqual(res["final"], "Direct verifier fallback")
        self.assertEqual(res["draft"], "")

    @patch("services.speculative_service.CONFIG", {
        "speculative_drafting_enabled": True,
        "active_provider": "local_llm",
    })
    @patch("psutil.virtual_memory")
    @patch("services.speculative_service.get_provider")
    def test_memory_guard_bypasses_draft_when_critical(self, mock_get_provider, mock_vm):
        mock_mem = MagicMock()
        mock_mem.percent = 95.0
        mock_vm.return_value = mock_mem

        mock_p = MockProvider("Single pass answer due to memory guard")
        mock_get_provider.return_value = mock_p

        res = self.engine.draft_and_verify(
            prompt="Test prompt",
            draft_model="tiny-draft",
            verifier_model="large-verifier",
        )
        self.assertFalse(res["verified"])
        self.assertEqual(res["final"], "Single pass answer due to memory guard")
