"""Unit tests for per-step execution timeouts in workflow_engine.py."""
import time
import unittest
from unittest.mock import patch

from workflow_engine import (
    WorkflowStep,
    execute_step,
    WorkflowDefinition,
    execute_workflow,
)


class TestWorkflowStepTimeouts(unittest.TestCase):
    """REGRESSION GUARD for per-step execution timeouts in
    ``workflow_engine.execute_step`` (Sprint 12 Phase 2).
    """

    def test_step_timeout_fires_when_exceeded(self):
        """REGRESSION GUARD for step timeout enforcement.

        Ensures that a workflow step taking longer than its configured
        timeout value fails fast with status='failed' and an informative
        timeout error message rather than hanging indefinitely.
        """
        step = WorkflowStep(
            name="slow_step",
            action="CUSTOM_DELAY",
            params={"delay": 2.0},
            timeout=1,
        )

        def _slow_run(s):
            time.sleep(2.0)
            from workflow_engine import StepResult
            return StepResult(step_name=s.name, status="success", output="done")

        with patch("workflow_engine._run_single_step", side_effect=_slow_run):
            start = time.time()
            res = execute_step(step)
            elapsed = time.time() - start

        self.assertEqual(res.status, "failed")
        self.assertIn("timed out after 1s", res.error)
        self.assertLess(elapsed, 2.5)

    def test_step_succeeds_within_timeout(self):
        """Verify that a step completing before the timeout returns success."""
        step = WorkflowStep(
            name="fast_step",
            action="FAST_ACTION",
            params={},
            timeout=5,
        )

        def _fast_run(s):
            from workflow_engine import StepResult
            return StepResult(step_name=s.name, status="success", output="ok")

        with patch("workflow_engine._run_single_step", side_effect=_fast_run):
            res = execute_step(step)

        self.assertEqual(res.status, "success")
        self.assertEqual(res.output, "ok")

    def test_zero_or_negative_timeout_bypasses_future_wrapper(self):
        """Verify that timeout=0 or None runs directly without thread overhead."""
        step = WorkflowStep(
            name="unbounded_step",
            action="FAST_ACTION",
            params={},
            timeout=0,
        )

        def _fast_run(s):
            from workflow_engine import StepResult
            return StepResult(step_name=s.name, status="success", output="direct")

        with patch("workflow_engine._run_single_step", side_effect=_fast_run):
            res = execute_step(step)

        self.assertEqual(res.status, "success")
        self.assertEqual(res.output, "direct")

    def test_workflow_pipeline_handles_step_timeout(self):
        """Verify that execute_workflow stops or continues appropriately on timeout."""
        step1 = WorkflowStep(
            name="step1",
            action="SLOW",
            timeout=1,
            on_failure="stop",
        )
        step2 = WorkflowStep(
            name="step2",
            action="FAST",
            depends_on=["step1"],
        )
        wf = WorkflowDefinition(name="TimeoutWF", steps=[step1, step2], parallel=False)

        def _mock_run(s):
            from workflow_engine import StepResult
            if s.name == "step1":
                time.sleep(2.0)
                return StepResult(step_name=s.name, status="success")
            return StepResult(step_name=s.name, status="success", output="s2_ok")

        with patch("workflow_engine._run_single_step", side_effect=_mock_run):
            result = execute_workflow(wf)

        self.assertEqual(result.overall, "failed")
        self.assertEqual(len(result.steps), 2)
        self.assertEqual(result.steps[0].status, "failed")
        self.assertIn("timed out after 1s", result.steps[0].error)
        self.assertEqual(result.steps[1].status, "skipped")


if __name__ == "__main__":
    unittest.main()
