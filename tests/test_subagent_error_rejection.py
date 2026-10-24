"""
tests/test_subagent_error_rejection.py — Sprint 9 regression guard.

ANTI-FRAGILITY / REGRESSION GUARD:
Guards against false-positive Mode 2 approvals when local LLM providers return
error strings ("Error: ...", "Failed: ...", "[ERROR]"), or when the planner fails.
"""
import unittest
from unittest.mock import MagicMock
from sub_agents import OrchestratorAgent, Mode2DeadlockError


class TestSubagentErrorRejection(unittest.TestCase):
    def setUp(self):
        self.orchestrator = OrchestratorAgent()

    def test_run_mode2_raises_on_planner_error(self):
        planner = MagicMock()
        planner.execute.return_value = "Error: Provider offline (Connection refused)"

        coder = MagicMock()
        auditor = MagicMock()

        with self.assertRaises(Mode2DeadlockError) as cm:
            self.orchestrator.run_mode2(
                goal="Refactor authentication handler",
                planner=planner,
                coder=coder,
                auditor=auditor,
            )
        self.assertIn("planner failed", str(cm.exception).lower())
        self.assertEqual(coder.execute.call_count, 0)
        self.assertEqual(auditor.execute.call_count, 0)

    def test_run_mode2_retries_and_deadlocks_on_coder_error(self):
        planner = MagicMock()
        planner.execute.return_value = "Step 1: Write test\nStep 2: Implement"

        coder = MagicMock()
        coder.execute.return_value = "Error: Out of memory during generation"

        auditor = MagicMock()

        with self.assertRaises(Mode2DeadlockError) as cm:
            self.orchestrator.run_mode2(
                goal="Implement feature",
                planner=planner,
                coder=coder,
                auditor=auditor,
                max_retries=2,
            )
        self.assertIn("Coder failed with error", str(cm.exception))
        self.assertEqual(coder.execute.call_count, 2)
        # Auditor should never be asked to evaluate raw error strings
        self.assertEqual(auditor.execute.call_count, 0)

    def test_run_mode2_rejects_auditor_error_string(self):
        planner = MagicMock()
        planner.execute.return_value = "Valid plan"

        coder = MagicMock()
        coder.execute.return_value = "def add(a, b): return a + b"

        auditor = MagicMock()
        # Auditor returns an error string instead of an approval
        auditor.execute.return_value = "Error: No model loaded"

        with self.assertRaises(Mode2DeadlockError) as cm:
            self.orchestrator.run_mode2(
                goal="Add two numbers",
                planner=planner,
                coder=coder,
                auditor=auditor,
                max_retries=2,
            )
        self.assertIn("Auditor rejected", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
