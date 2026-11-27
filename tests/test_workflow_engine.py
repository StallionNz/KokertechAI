"""Unit tests for workflow_engine.py."""
import os, threading, unittest
from unittest.mock import MagicMock, patch


class TestParseYaml(unittest.TestCase):
    def test_parse_valid(self):
        from workflow_engine import parse_yaml
        y = """
name: Test WF
description: A test
parallel: true
steps:
  - name: step1
    action: RESEARCH_TOPIC
    params: {query: "AI"}
  - name: step2
    action: sub_agent
    params: {persona: Coder, task: "write code"}
    depends_on: [step1]
"""
        wf = parse_yaml(y)
        self.assertEqual(wf.name, "Test WF")
        self.assertEqual(len(wf.steps), 2)
        self.assertTrue(wf.parallel)
        self.assertEqual(wf.steps[0].action, "RESEARCH_TOPIC")

    def test_empty_raises(self):
        from workflow_engine import parse_yaml
        with self.assertRaises(ValueError):
            parse_yaml("")

    def test_no_steps_raises(self):
        from workflow_engine import parse_yaml
        with self.assertRaises(ValueError):
            parse_yaml("name: orphan")

    def test_defaults(self):
        from workflow_engine import parse_yaml
        wf = parse_yaml("""name: M
steps:
  - name: only
    action: TEST
""")
        self.assertFalse(wf.parallel)
        self.assertEqual(wf.steps[0].on_failure, "stop")
        self.assertEqual(wf.steps[0].timeout, 120)

class TestExecuteStep(unittest.TestCase):
    def test_plugin_action(self):
        from workflow_engine import execute_step, WorkflowStep
        s = WorkflowStep(name="s1", action="LIST_FILES", params={"path": "data"})
        with patch("plugin_registry.registry.execute_command", return_value="files"):
            r = execute_step(s)
        self.assertEqual(r.status, "success")
        self.assertEqual(r.output, "files")

    def test_sub_agent_action(self):
        from workflow_engine import execute_step, WorkflowStep
        s = WorkflowStep(name="s1", action="sub_agent", params={"persona": "Researcher", "task": "find"})
        with patch("sub_agents.SubAgent") as MockSubAgent:
            ma = MagicMock()
            ma.execute.return_value = "result"
            MockSubAgent.return_value = ma
            r = execute_step(s)
        self.assertEqual(r.status, "success")
        ma.execute.assert_called_once_with("find", timeout=120)

    def test_failure(self):
        from workflow_engine import execute_step, WorkflowStep
        s = WorkflowStep(name="f", action="CRASH")
        with patch("plugin_registry.registry.execute_command", side_effect=RuntimeError("boom")):
            r = execute_step(s)
        self.assertEqual(r.status, "failed")

class TestExecuteStepCodeReview(unittest.TestCase):
    """Sprint 17 R11: code_review step integration via code_review_workflow.

    Verifies the workflow_engine dispatches ``action="code_review"`` to
    the ``CodeIntelligenceFactory``-backed ``review_file`` (NOT direct
    ``CodeIntelligence(workspace=...)`` instantiation), and that the
    step output is a structured JSON payload that the agent loop can
    parse natively.

    Cross-file pollution guard: setUp + tearDown both call
    ``_reset_factory_for_tests`` so the workflow tests cannot leak
    registered workspace patterns into other test files (e.g.,
    ``tests/test_code_review_workflow.py``) -- matches the Sprint 17 R9
    conftest auto-wire for the global ``get_services().reset()``.
    """

    def setUp(self):
        from services.code_intelligence_factory import _reset_factory_for_tests
        _reset_factory_for_tests()
        self._tmpdirs = []

    def tearDown(self):
        from services.code_intelligence_factory import _reset_factory_for_tests
        import shutil
        for d in self._tmpdirs:
            # ignore_errors=True already swallows; no outer try/except needed
            shutil.rmtree(d, ignore_errors=True)
        _reset_factory_for_tests()

    def _make_tmpdir(self):
        import tempfile
        from pathlib import Path
        d = tempfile.mkdtemp(prefix="wf_engine_cr_")
        self._tmpdirs.append(d)
        return Path(d)

    def test_code_review_step_success(self):
        """Verify code_review step dispatches to review_file + returns JSON.

        Locks Sprint 17 R11: the workflow engine MUST route through
        ``code_review_workflow.register_workspace()`` + ``review_file()``
        (NOT direct ``CodeIntelligence(workspace=...)`` instantiation).
        Verified end-to-end: create tmpdir + .py file, build
        ``WorkflowStep``, execute, assert step.status="success" +
        result.output is valid JSON with the expected dataclass fields.

        REGRESSION GUARD: If a future refactor bypasses the factory
        (e.g., direct ``CodeIntelligence(workspace=workspace_path)``
        instantiation), this test still passes (the output structure is
        unchanged), BUT the cache-singleton invariant from
        ``tests/test_code_review_workflow.py::test_workflow_cache_singleton_resolution``
        catches the regression -- the two tests together lock the
        factory integration end-to-end.
        """
        import json
        from workflow_engine import execute_step, WorkflowStep

        tmpdir = self._make_tmpdir()
        (tmpdir / "hello.py").write_text(
            "def greet():\n    return 'hi'\n", encoding="utf-8"
        )

        step = WorkflowStep(
            name="review1",
            action="code_review",
            params={"workspace_path": str(tmpdir), "filepath": "hello.py"},
        )
        result = execute_step(step)

        self.assertEqual(
            result.status, "success",
            f"unexpected failure: {result.error!r}",
        )
        # Output must be valid JSON (not str(dataclass) ugly format).
        # The JSON shape matches CodeReviewResult.asdict() exactly.
        parsed = json.loads(result.output)
        self.assertEqual(parsed["status"], "success")
        self.assertEqual(parsed["filepath"], "hello.py")
        self.assertEqual(
            parsed["file_content_length"],
            len("def greet():\n    return 'hi'\n"),
        )
        self.assertIn("functions", parsed["ast_summary"])
        self.assertEqual(len(parsed["ast_summary"]["functions"]), 1)

    def test_code_review_step_missing_params_raises(self):
        """Verify code_review step fails fast on missing required params.

        Locks Sprint 17 R11 error contract: a code_review step missing
        ``workspace_path`` OR ``filepath`` raises ``ValueError``
        immediately (BEFORE calling ``review_file`` or the factory),
        which the workflow engine's outer ``try/except`` catches and
        maps to ``step.status="failed"`` + ``result.error`` containing
        the parameter guidance.

        REGRESSION GUARD: If a future refactor moves the param check
        AFTER ``register_workspace()`` or ``review_file()`` (e.g., to
        surface better errors), this test fires because the step would
        succeed (or fail with a different error) instead of failing
        fast at the param-validation boundary.
        """
        from workflow_engine import execute_step, WorkflowStep

        # Missing filepath -- should fail fast.
        step = WorkflowStep(
            name="bad_step",
            action="code_review",
            params={"workspace_path": "data/anything"},
        )
        result = execute_step(step)

        self.assertEqual(result.status, "failed")
        self.assertIn("workspace_path", result.error)
        self.assertIn("filepath", result.error)
        self.assertIn("requires", result.error)


class TestExecuteWorkflow(unittest.TestCase):
    def test_sequential_success(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(name="Seq", steps=[
            WorkflowStep(name="a", action="A"),
            WorkflowStep(name="b", action="B", depends_on=["a"]),
        ])
        with patch("workflow_engine.execute_step") as me:
            me.side_effect = [
                MagicMock(status="success", step_name="a", output="a"),
                MagicMock(status="success", step_name="b", output="b"),
            ]
            r = execute_workflow(wf)
        self.assertEqual(r.overall, "success")
        self.assertEqual(len(r.steps), 2)

    def test_failure_stops(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(name="F", steps=[
            WorkflowStep(name="a", action="A"),
            WorkflowStep(name="b", action="B"),
        ])
        with patch("workflow_engine.execute_step") as me:
            me.side_effect = [MagicMock(status="failed", step_name="a", error="err")]
            r = execute_workflow(wf)
        self.assertEqual(r.overall, "failed")
        self.assertEqual(r.steps[1].status, "skipped")

    def test_skip_on_failure_continues(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(name="S", steps=[
            WorkflowStep(name="a", action="A", on_failure="skip"),
            WorkflowStep(name="b", action="B"),
        ])
        with patch("workflow_engine.execute_step") as me:
            def side(st):
                if st.name == "a":
                    return MagicMock(status="failed", step_name="a")
                return MagicMock(status="success", step_name="b")
            me.side_effect = side
            r = execute_workflow(wf)
        self.assertEqual(r.steps[1].status, "success")

    def test_unresolved_dep(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(name="D", steps=[
            WorkflowStep(name="a", action="A", depends_on=["ghost"]),
        ])
        r = execute_workflow(wf)
        self.assertEqual(r.steps[0].status, "skipped")

    def test_stop_event(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        stop = threading.Event()
        stop.set()
        wf = WorkflowDefinition(name="S", steps=[WorkflowStep(name="a", action="A")])
        r = execute_workflow(wf, stop_event=stop)
        self.assertEqual(r.steps[0].status, "skipped")

    def test_progress_callback(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(name="P", steps=[
            WorkflowStep(name="a", action="A"),
            WorkflowStep(name="b", action="B"),
        ])
        cb = MagicMock()
        with patch("workflow_engine.execute_step") as me:
            me.side_effect = [
                MagicMock(status="success", step_name="a"),
                MagicMock(status="success", step_name="b"),
            ]
            execute_workflow(wf, progress_callback=cb)
        self.assertEqual(cb.call_count, 2)

    def test_parallel(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(name="P", parallel=True, steps=[
            WorkflowStep(name="a", action="A"),
            WorkflowStep(name="b", action="B"),
        ])
        with patch("workflow_engine.execute_step", return_value=MagicMock(status="success")):
            r = execute_workflow(wf)
        self.assertEqual(r.overall, "success")

class TestExecuteWorkflowAsync(unittest.TestCase):
    def test_returns_thread(self):
        from workflow_engine import execute_workflow_async, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(name="A", steps=[WorkflowStep(name="a", action="A")])
        with patch("workflow_engine.execute_workflow", return_value=MagicMock(overall="success")):
            t = execute_workflow_async(wf)
            self.assertIsInstance(t, threading.Thread)
            t.join(timeout=5)

    def test_done_callback(self):
        from workflow_engine import execute_workflow_async, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(name="A", steps=[WorkflowStep(name="a", action="A")])
        done = MagicMock()
        with patch("workflow_engine.execute_workflow", return_value=MagicMock(overall="success")):
            t = execute_workflow_async(wf, done_callback=done)
            t.join(timeout=5)
        done.assert_called_once()


class TestWorkflowEngine(unittest.TestCase):
    def test_list_workflows_nonexistent(self):
        from workflow_engine import WorkflowEngine
        engine = WorkflowEngine("/nonexistent_dir_12345")
        self.assertEqual(engine.list_workflows(), [])

    def test_list_workflows_with_files(self, tmp_path_factory=None):
        import tempfile, shutil, os
        from workflow_engine import WorkflowEngine
        tmpdir = tempfile.mkdtemp()
        try:
            with open(os.path.join(tmpdir, "alpha.yaml"), "w") as f:
                f.write("name: a\nsteps:\n  - name: s\n    action: A\n")
            with open(os.path.join(tmpdir, "beta.yml"), "w") as f:
                f.write("name: b\nsteps:\n  - name: s\n    action: B\n")
            with open(os.path.join(tmpdir, "ignore.txt"), "w") as f:
                f.write("ignore")
            engine = WorkflowEngine(tmpdir)
            files = engine.list_workflows()
            self.assertEqual(files, ["alpha.yaml", "beta.yml"])
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)

    def test_execute_nonexistent(self):
        from workflow_engine import WorkflowEngine
        engine = WorkflowEngine()
        res = engine.execute("nonexistent_workflow_xyz.yaml")
        self.assertFalse(res["ok"])
        self.assertIn("not found", res["error"])

    def test_execute_success(self):
        import tempfile, shutil, os
        from workflow_engine import WorkflowEngine
        tmpdir = tempfile.mkdtemp()
        try:
            path = os.path.join(tmpdir, "test.yaml")
            with open(path, "w") as f:
                f.write("name: TestWF\nsteps:\n  - name: s1\n    action: TEST\n")
            engine = WorkflowEngine(tmpdir)
            with patch("workflow_engine.execute_step", return_value=MagicMock(status="success", step_name="s1", output="ok", error="")):
                res = engine.execute("test.yaml")
            self.assertTrue(res["ok"])
            self.assertEqual(res["overall"], "success")
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)


class TestWorkflowRetriesAndConditionals(unittest.TestCase):
    """
    Tests for autonomous reflection loop: step retries and conditional execution.
    """
    def test_parse_yaml_with_retries_and_if_condition(self):
        from workflow_engine import parse_yaml
        yaml_text = """
name: Autonomous Loop
steps:
  - name: attempt_fix
    action: FIX_CODE
    max_retries: 3
    retry_delay: 0.1
  - name: rollback
    action: ROLLBACK
    if_condition: previous_failed
  - name: deploy
    action: DEPLOY
    if_condition: previous_success
"""
        wf = parse_yaml(yaml_text)
        self.assertEqual(len(wf.steps), 3)
        self.assertEqual(wf.steps[0].max_retries, 3)
        self.assertAlmostEqual(wf.steps[0].retry_delay, 0.1)
        self.assertEqual(wf.steps[1].if_condition, "previous_failed")
        self.assertEqual(wf.steps[2].if_condition, "previous_success")

    def test_step_retry_succeeds_on_second_attempt(self):
        from workflow_engine import execute_step, WorkflowStep, StepResult
        s = WorkflowStep(name="flaky", action="FLAKY", max_retries=2, retry_delay=0.01)
        call_count = 0
        def fake_run(step):
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return StepResult(step_name=step.name, status="failed", error="transient error")
            return StepResult(step_name=step.name, status="success", output="fixed!")

        with patch("workflow_engine._run_single_step", side_effect=fake_run):
            res = execute_step(s)

        self.assertEqual(res.status, "success")
        self.assertEqual(res.output, "fixed!")
        self.assertEqual(call_count, 2)

    def test_step_retry_exhausted(self):
        from workflow_engine import execute_step, WorkflowStep, StepResult
        s = WorkflowStep(name="doomed", action="DOOMED", max_retries=2, retry_delay=0.01)
        call_count = 0
        def fake_run(step):
            nonlocal call_count
            call_count += 1
            return StepResult(step_name=step.name, status="failed", error="fatal error")

        with patch("workflow_engine._run_single_step", side_effect=fake_run):
            res = execute_step(s)

        self.assertEqual(res.status, "failed")
        self.assertEqual(res.error, "fatal error")
        self.assertEqual(call_count, 3)

    def test_workflow_conditional_branching_on_failure(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(
            name="BranchWF",
            steps=[
                WorkflowStep(name="step1", action="A", on_failure="stop"),
                WorkflowStep(name="recovery", action="B", if_condition="previous_failed"),
                WorkflowStep(name="happy_path", action="C", if_condition="previous_success"),
            ],
        )
        def fake_exec(step):
            from workflow_engine import StepResult
            if step.name == "step1":
                return StepResult(step_name=step.name, status="failed", error="err")
            return StepResult(step_name=step.name, status="success", output="recovered")

        with patch("workflow_engine.execute_step", side_effect=fake_exec):
            res = execute_workflow(wf)

        self.assertEqual(res.steps[0].status, "failed")
        self.assertEqual(res.steps[1].status, "success")
        self.assertEqual(res.steps[1].output, "recovered")
        self.assertEqual(res.steps[2].status, "skipped")

    def test_workflow_conditional_branching_on_success(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(
            name="BranchWF",
            steps=[
                WorkflowStep(name="step1", action="A"),
                WorkflowStep(name="recovery", action="B", if_condition="previous_failed"),
                WorkflowStep(name="happy_path", action="C", if_condition="previous_success"),
            ],
        )
        def fake_exec(step):
            from workflow_engine import StepResult
            return StepResult(step_name=step.name, status="success", output="ok")

        with patch("workflow_engine.execute_step", side_effect=fake_exec):
            res = execute_workflow(wf)

        self.assertEqual(res.steps[0].status, "success")
        self.assertEqual(res.steps[1].status, "skipped")
        self.assertEqual(res.steps[2].status, "success")

    def test_workflow_conditional_named_target(self):
        from workflow_engine import execute_workflow, WorkflowDefinition, WorkflowStep
        wf = WorkflowDefinition(
            name="TargetWF",
            steps=[
                WorkflowStep(name="compile", action="COMPILE"),
                WorkflowStep(name="lint", action="LINT"),
                WorkflowStep(name="fix_compile", action="FIX", if_condition="compile_failed"),
            ],
        )
        def fake_exec(step):
            from workflow_engine import StepResult
            if step.name == "compile":
                return StepResult(step_name=step.name, status="failed", error="syntax error")
            return StepResult(step_name=step.name, status="success", output="ok")

        with patch("workflow_engine.execute_step", side_effect=fake_exec):
            res = execute_workflow(wf)

        self.assertEqual(res.steps[0].status, "failed")
        self.assertEqual(res.steps[1].status, "skipped")
        self.assertEqual(res.steps[2].status, "success")

    def test_execute_step_plugin_action_flattens_params(self):
        """ANTI-FRAGILITY: Workflow engine must flatten step params with action
        and fail if plugin returns an [ERROR] prefix."""
        from workflow_engine import execute_step, WorkflowStep
        s = WorkflowStep(name="s1", action="LIST_FILES", params={"path": "/workspace", "filter": "*.py"})
        captured_intent = {}
        def fake_exec(intent):
            nonlocal captured_intent
            captured_intent = dict(intent)
            return "[ERROR] Action failed"

        with patch("plugin_registry.registry.execute_command", side_effect=fake_exec):
            r = execute_step(s)
        self.assertEqual(r.status, "failed")
        self.assertEqual(captured_intent.get("action"), "LIST_FILES")
        self.assertEqual(captured_intent.get("path"), "/workspace")
        self.assertEqual(captured_intent.get("filter"), "*.py")

    def test_execute_step_marks_refusal_and_blocked_as_failed(self):
        """ANTI-FRAGILITY: ❌ refusals and [BLOCKED] denials fail the step.

        The registry stopped counting these as successes; the workflow must not
        still report an overall "success" for a pipeline whose only step was a
        refused security gate.
        """
        from workflow_engine import execute_step, WorkflowStep
        for refusal in (
            "❌ Security Exception: Writing to secret, database, or backup path 'notes.db' is forbidden.",
            "[BLOCKED] Network tool execution requires explicit user authorization in Settings.",
        ):
            with self.subTest(refusal=refusal[:20]):
                s = WorkflowStep(
                    name="guard", action="WRITE_FILE", params={"path": "notes.db"}
                )
                with patch(
                    "plugin_registry.registry.execute_command", return_value=refusal
                ):
                    r = execute_step(s)
                self.assertEqual(r.status, "failed")
                self.assertEqual(r.error, refusal)

    def test_execute_step_subagent_error_marks_failed(self):
        """ANTI-FRAGILITY: Workflow engine must mark status=failed when SubAgent.execute returns Error/Failed."""
        from workflow_engine import execute_step, WorkflowStep
        s = WorkflowStep(name="s_agent", action="sub_agent", params={"persona": "Coder", "task": "do task"})
        with patch("sub_agents.SubAgent") as MockSubAgent:
            ma = MagicMock()
            ma.execute.return_value = "Error: Provider timeout"
            MockSubAgent.return_value = ma
            r = execute_step(s)
        self.assertEqual(r.status, "failed")
        self.assertIn("Provider timeout", r.error)


class TestWorkflowDependencyGraph(unittest.TestCase):
    """ANTI-FRAGILITY: [ENH-25] Unit tests for pre-compiled workflow dependency graph."""

    def test_precompiled_dependency_graph_and_successors(self):
        from workflow_engine import WorkflowDefinition, WorkflowStep
        steps = [
            WorkflowStep(name="init", action="INIT"),
            WorkflowStep(name="build", action="BUILD", depends_on=["init"]),
            WorkflowStep(name="test", action="TEST", depends_on=["build"]),
            WorkflowStep(name="deploy", action="DEPLOY", depends_on=["build"]),
        ]
        wf = WorkflowDefinition(name="Pipeline", steps=steps)

        # Verify dependency_graph
        self.assertEqual(wf.dependency_graph["init"], [])
        self.assertEqual(wf.dependency_graph["build"], ["init"])
        self.assertEqual(wf.dependency_graph["test"], ["build"])
        self.assertEqual(wf.dependency_graph["deploy"], ["build"])

        # Verify successors mapping
        self.assertEqual(wf.get_successors("init"), {"build"})
        self.assertEqual(wf.get_successors("build"), {"test", "deploy"})
        self.assertEqual(wf.get_successors("test"), set())
        self.assertEqual(wf.get_successors("deploy"), set())

    def test_get_dependencies_helper(self):
        from workflow_engine import WorkflowDefinition, WorkflowStep
        steps = [
            WorkflowStep(name="a", action="A"),
            WorkflowStep(name="b", action="B", depends_on=["a"]),
        ]
        wf = WorkflowDefinition(name="Pipe", steps=steps)
        self.assertEqual(wf.get_dependencies("a"), [])
        self.assertEqual(wf.get_dependencies("b"), ["a"])
        self.assertEqual(wf.get_dependencies("nonexistent"), [])


class TestWorkflowCheckpointAndResume(unittest.TestCase):
    """ANTI-FRAGILITY: [EXT-26] Unit tests for workflow execution checkpointing and resumption."""

    def setUp(self):
        import tempfile
        self._tmpdir = tempfile.mkdtemp(prefix="wf_cp_test_")

    def tearDown(self):
        import shutil
        shutil.rmtree(self._tmpdir, ignore_errors=True)

    def test_save_and_load_workflow_checkpoint(self):
        from workflow_engine import (
            StepResult,
            save_workflow_checkpoint,
            load_workflow_checkpoint,
        )
        srs = [
            StepResult(step_name="s1", status="success", output="ok1"),
            StepResult(step_name="s2", status="failed", error="err2"),
        ]
        cp_path = save_workflow_checkpoint(
            checkpoint_id="cp_123",
            workflow_name="TestPipe",
            step_results=srs,
            workflow_path=os.path.join(self._tmpdir, "pipe.yaml"),
            checkpoint_dir=self._tmpdir,
        )
        self.assertTrue(os.path.isfile(cp_path))

        loaded = load_workflow_checkpoint("cp_123", checkpoint_dir=self._tmpdir)
        self.assertIsNotNone(loaded)
        self.assertEqual(loaded["checkpoint_id"], "cp_123")
        self.assertEqual(loaded["workflow_name"], "TestPipe")
        self.assertEqual(len(loaded["step_results"]), 2)
        self.assertEqual(loaded["step_results"][0]["status"], "success")
        self.assertEqual(loaded["step_results"][1]["error"], "err2")

    def test_execute_workflow_creates_checkpoint(self):
        from workflow_engine import WorkflowDefinition, WorkflowStep, execute_workflow, load_workflow_checkpoint
        steps = [
            WorkflowStep(name="s1", action="CMD1"),
            WorkflowStep(name="s2", action="CMD2"),
        ]
        wf = WorkflowDefinition(name="CheckpointedPipe", steps=steps)

        with patch("workflow_engine.execute_step") as mock_exec:
            from workflow_engine import StepResult
            mock_exec.side_effect = [
                StepResult(step_name="s1", status="success", output="done1"),
                StepResult(step_name="s2", status="success", output="done2"),
            ]
            res = execute_workflow(
                wf,
                checkpoint_id="auto_cp_01",
                checkpoint_dir=self._tmpdir,
            )

        self.assertEqual(res.overall, "success")
        loaded = load_workflow_checkpoint("auto_cp_01", checkpoint_dir=self._tmpdir)
        self.assertIsNotNone(loaded)
        self.assertEqual(len(loaded["step_results"]), 2)
        self.assertEqual(loaded["step_results"][0]["step_name"], "s1")
        self.assertEqual(loaded["step_results"][1]["step_name"], "s2")

    def test_resume_from_failed_step_preserves_completed_and_runs_remaining(self):
        import os
        from workflow_engine import WorkflowEngine, StepResult

        # Create a sample yaml workflow in temp directory
        wf_content = """name: ResumePipeline
steps:
  - name: step1
    action: A1
  - name: step2
    action: A2
    depends_on: [step1]
  - name: step3
    action: A3
    depends_on: [step2]
"""
        wf_file = os.path.join(self._tmpdir, "resume_wf.yaml")
        with open(wf_file, "w", encoding="utf-8") as f:
            f.write(wf_content)

        engine = WorkflowEngine(workflows_dir=self._tmpdir)

        # First run: step1 succeeds, step2 fails, step3 is skipped
        with patch("workflow_engine.execute_step") as mock_exec:
            mock_exec.side_effect = [
                StepResult(step_name="step1", status="success", output="out1"),
                StepResult(step_name="step2", status="failed", error="out2 failure"),
            ]
            run1 = engine.execute(
                "resume_wf.yaml",
                checkpoint_id="res_001",
                checkpoint_dir=self._tmpdir,
            )

        self.assertFalse(run1["ok"])
        self.assertEqual(run1["overall"], "failed")
        self.assertEqual(len(run1["steps"]), 3)
        self.assertEqual(run1["steps"][0]["status"], "success")
        self.assertEqual(run1["steps"][1]["status"], "failed")
        self.assertEqual(run1["steps"][2]["status"], "skipped")

        # Second run (resume): step1 is loaded from checkpoint, step2 runs and succeeds, step3 runs and succeeds
        with patch("workflow_engine.execute_step") as mock_exec:
            mock_exec.side_effect = [
                StepResult(step_name="step2", status="success", output="out2 repaired"),
                StepResult(step_name="step3", status="success", output="out3 done"),
            ]
            resumed = engine.resume("res_001", checkpoint_dir=self._tmpdir)

        self.assertTrue(resumed["ok"])
        self.assertEqual(resumed["overall"], "success")
        self.assertEqual(len(resumed["steps"]), 3)
        self.assertEqual(resumed["steps"][0]["name"], "step1")
        self.assertEqual(resumed["steps"][0]["status"], "success")
        self.assertEqual(resumed["steps"][0]["output"], "out1")  # Preserved from checkpoint
        self.assertEqual(resumed["steps"][1]["name"], "step2")
        self.assertEqual(resumed["steps"][1]["status"], "success")
        self.assertEqual(resumed["steps"][1]["output"], "out2 repaired")
        self.assertEqual(resumed["steps"][2]["name"], "step3")
        self.assertEqual(resumed["steps"][2]["status"], "success")

    def test_resume_nonexistent_checkpoint_returns_error(self):
        from workflow_engine import WorkflowEngine
        engine = WorkflowEngine(workflows_dir=self._tmpdir)
        res = engine.resume("missing_checkpoint_id", checkpoint_dir=self._tmpdir)
        self.assertFalse(res["ok"])
        self.assertIn("Checkpoint not found", res["error"])

    def test_resume_already_succeeded_checkpoint(self):
        from workflow_engine import WorkflowEngine, save_workflow_checkpoint, StepResult
        srs = [StepResult(step_name="done_step", status="success", output="all done")]
        wf_file = os.path.join(self._tmpdir, "done_wf.yaml")
        with open(wf_file, "w", encoding="utf-8") as f:
            f.write("name: DoneWF\nsteps:\n  - name: done_step\n    action: NOP\n")

        save_workflow_checkpoint(
            checkpoint_id="all_done_cp",
            workflow_name="DoneWF",
            step_results=srs,
            workflow_path=wf_file,
            checkpoint_dir=self._tmpdir,
        )

        engine = WorkflowEngine(workflows_dir=self._tmpdir)
        res = engine.resume("all_done_cp", checkpoint_dir=self._tmpdir)
        self.assertTrue(res["ok"])
        self.assertEqual(res["overall"], "success")


class TestWorkflowDAGValidationAndPydantic(unittest.TestCase):
    """ANTI-FRAGILITY: [REW-11] Tests for DAG cycle detection and typed Pydantic models."""

    def test_validate_dag_valid_topological_sort(self):
        from workflow_engine import WorkflowDefinition, WorkflowStep

        steps = [
            WorkflowStep(name="prepare", action="INIT"),
            WorkflowStep(name="process", action="RUN", depends_on=["prepare"]),
            WorkflowStep(name="report", action="EXPORT", depends_on=["process"]),
        ]
        wf = WorkflowDefinition(name="LinearPipe", steps=steps)
        order = wf.validate_dag()
        self.assertEqual(order, ["prepare", "process", "report"])

    def test_validate_dag_self_dependency_raises(self):
        from workflow_engine import WorkflowDefinition, WorkflowStep

        steps = [
            WorkflowStep(name="loop", action="TEST", depends_on=["loop"]),
        ]
        wf = WorkflowDefinition(name="SelfLoop", steps=steps)
        with self.assertRaises(ValueError) as cm:
            wf.validate_dag()
        self.assertIn("cannot depend on itself", str(cm.exception))

    def test_validate_dag_unknown_dependency_raises(self):
        from workflow_engine import WorkflowDefinition, WorkflowStep

        steps = [
            WorkflowStep(name="stepA", action="TEST", depends_on=["nonexistent_step"]),
        ]
        wf = WorkflowDefinition(name="MissingDep", steps=steps)
        with self.assertRaises(ValueError) as cm:
            wf.validate_dag()
        self.assertIn("unknown step 'nonexistent_step'", str(cm.exception))

    def test_validate_dag_cycle_raises(self):
        from workflow_engine import WorkflowDefinition, WorkflowStep

        steps = [
            WorkflowStep(name="A", action="DO_A", depends_on=["C"]),
            WorkflowStep(name="B", action="DO_B", depends_on=["A"]),
            WorkflowStep(name="C", action="DO_C", depends_on=["B"]),
        ]
        wf = WorkflowDefinition(name="Cyclic", steps=steps)
        with self.assertRaises(ValueError) as cm:
            wf.validate_dag()
        self.assertIn("Cyclic dependency detected", str(cm.exception))

    def test_parse_yaml_cyclic_dependency_raises_on_parse(self):
        from workflow_engine import parse_yaml

        yaml_content = """
name: CyclicWF
steps:
  - name: step1
    action: TEST
    depends_on: [step2]
  - name: step2
    action: TEST
    depends_on: [step1]
"""
        with self.assertRaises(ValueError) as cm:
            parse_yaml(yaml_content)
        self.assertIn("Cyclic dependency detected", str(cm.exception))

    def test_pydantic_dag_model_round_trip(self):
        from workflow_engine import WorkflowStepModel, WorkflowDAGModel

        step1 = WorkflowStepModel(name="s1", action="FETCH", params={"k": "v"})
        step2 = WorkflowStepModel(name="s2", action="STORE", depends_on=["s1"])
        dag = WorkflowDAGModel(name="PydanticWF", steps=[step1, step2], parallel=False)

        wf_def = dag.to_workflow_definition()
        self.assertEqual(wf_def.name, "PydanticWF")
        self.assertEqual(len(wf_def.steps), 2)
        self.assertEqual(wf_def.steps[1].depends_on, ["s1"])

        # Test to_pydantic() facade on WorkflowDefinition
        round_trip_dag = wf_def.to_pydantic()
        self.assertIsNotNone(round_trip_dag)
        self.assertEqual(round_trip_dag.name, "PydanticWF")

    def test_pydantic_dag_model_cycle_validation_raises(self):
        from workflow_engine import WorkflowStepModel, WorkflowDAGModel

        step1 = WorkflowStepModel(name="x", action="DO_X", depends_on=["y"])
        step2 = WorkflowStepModel(name="y", action="DO_Y", depends_on=["x"])

        with self.assertRaises(ValueError):
            WorkflowDAGModel(name="BadDAG", steps=[step1, step2])



if __name__ == "__main__":
    unittest.main()

