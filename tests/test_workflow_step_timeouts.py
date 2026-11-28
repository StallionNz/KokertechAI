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
        self.assertLess(elapsed, 1.6)

    def test_step_timeout_releases_caller_promptly_without_blocking_on_worker(self):
        """ANTI-FRAGILITY: Ensure ThreadPoolExecutor shutdown does NOT wait
        for the blocked worker thread to finish when a step times out.

        The timeout firing at all -- status='failed' with the informative
        ``timed out after Ns`` message -- is owned by
        ``test_step_timeout_fires_when_exceeded``; this test then measures how
        promptly the caller is released from that fired timeout.
        """
        step = WorkflowStep(
            name="hung_worker_step",
            action="HANG",
            params={},
            timeout=0.1,
        )

        def _hung_run(s):
            time.sleep(1.0)
            from workflow_engine import StepResult
            return StepResult(step_name=s.name, status="success")

        with patch("workflow_engine._run_single_step", side_effect=_hung_run):
            start = time.time()
            res = execute_step(step)
            elapsed = time.time() - start

        self.assertEqual(res.status, "failed")
        self.assertIn("timed out after 0.1s", res.error)
        self.assertLess(elapsed, 0.45)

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

    def test_timed_out_step_with_retries_does_not_spawn_overlapping_retries(self):
        """ANTI-FRAGILITY: A step that times out while its worker thread is still
        running must NOT immediately retry and spawn overlapping mutations.

        The ``timed_out`` flag this retry-gate reads is only set because the
        timeout itself fires, owned by ``test_step_timeout_fires_when_exceeded``.
        """
        step = WorkflowStep(
            name="hung_retry_step",
            action="HANG",
            params={},
            timeout=0.05,
            max_retries=2,
            retry_delay=0.01,
        )
        calls = []

        def _hung_run(s):
            calls.append(1)
            time.sleep(0.5)
            from workflow_engine import StepResult
            return StepResult(step_name=s.name, status="success")

        with patch("workflow_engine._run_single_step", side_effect=_hung_run):
            res = execute_step(step)

        self.assertEqual(res.status, "failed")
        self.assertTrue(getattr(res, "timed_out", False))
        self.assertEqual(len(calls), 1)

    def test_parallel_workflow_bounded_by_wallclock_and_no_duplicates(self):
        """ANTI-FRAGILITY: Parallel execution bounded by wall-clock deadline;
        delayed workers do not append duplicate results after timeout.

        The wall-clock bound holds only while each step's own timeout fires,
        owned by ``test_step_timeout_fires_when_exceeded``.
        """
        step1 = WorkflowStep(name="p_step1", action="SLOW", timeout=0.1)
        step2 = WorkflowStep(name="p_step2", action="SLOW", timeout=0.1)
        wf = WorkflowDefinition(name="ParallelBoundedWF", steps=[step1, step2], parallel=True)

        def _slow_run(s):
            time.sleep(0.3)
            from workflow_engine import StepResult
            return StepResult(step_name=s.name, status="success", output="delayed")

        with patch("workflow_engine._run_single_step", side_effect=_slow_run):
            start = time.time()
            res = execute_workflow(wf)
            elapsed = time.time() - start

        # Wall-clock bound: should be bounded by parallel deadline (~0.1s + scheduler jitter),
        # not sequential execution (0.3s + 0.3s = 0.6s)
        self.assertLess(elapsed, 0.5)
        self.assertEqual(len(res.steps), 2)
        names = [s.step_name for s in res.steps]
        self.assertEqual(sorted(names), ["p_step1", "p_step2"])
        # Wait a moment for delayed threads to finish and verify no duplicate entries appeared
        time.sleep(0.35)
        self.assertEqual(len(res.steps), 2)


if __name__ == "__main__":
    unittest.main()
