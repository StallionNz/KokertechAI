"""

workflow_engine.py — YAML-based workflow pipeline engine for KokertechAI.

Sprint 5.3: Defines, validates, and executes YAML workflow pipelines
that chain sub-agents, plugins, and decisions.

"""

import os
import threading
import time
from typing import Optional, List, Dict, Any

from logging_config import get_logger


logger = get_logger(name="WorkflowEngine")


import json

try:
    from pydantic import BaseModel, Field, model_validator
    _PYDANTIC_AVAILABLE = True
except ImportError:
    _PYDANTIC_AVAILABLE = False


if _PYDANTIC_AVAILABLE:
    class WorkflowStepModel(BaseModel):
        """Typed Pydantic model for a workflow step [REW-11]."""
        name: str
        action: str
        params: Dict[str, Any] = Field(default_factory=dict)
        depends_on: List[str] = Field(default_factory=list)
        on_failure: str = "stop"
        timeout: int = 120
        max_retries: int = 0
        retry_delay: float = 0.5
        if_condition: Optional[str] = None

    class WorkflowDAGModel(BaseModel):
        """Typed Pydantic DAG model with topological validation [REW-11]."""
        name: str
        steps: List[WorkflowStepModel]
        parallel: bool = False
        description: str = ""

        @model_validator(mode="after")
        def validate_dag_structure(self) -> "WorkflowDAGModel":
            step_names: set[str] = set()
            for step in self.steps:
                if step.name in step_names:
                    raise ValueError(f"Duplicate step name '{step.name}' in workflow '{self.name}'.")
                step_names.add(step.name)
            for step in self.steps:
                if step.name in step.depends_on:
                    raise ValueError(f"Step '{step.name}' cannot depend on itself.")
                for dep in step.depends_on:
                    if dep not in step_names:
                        raise ValueError(f"Step '{step.name}' depends on unknown step '{dep}'.")

            in_deg = {s.name: len(s.depends_on) for s in self.steps}
            succs: Dict[str, set] = {}
            for s in self.steps:
                for d in s.depends_on:
                    succs.setdefault(d, set()).add(s.name)

            q = [name for name, deg in in_deg.items() if deg == 0]
            visited_count = 0
            while q:
                node = q.pop(0)
                visited_count += 1
                for succ in succs.get(node, set()):
                    in_deg[succ] -= 1
                    if in_deg[succ] == 0:
                        q.append(succ)

            if visited_count < len(self.steps):
                unresolved = [name for name, deg in in_deg.items() if deg > 0]
                raise ValueError(f"Cyclic dependency detected involving steps: {sorted(unresolved)}")

            return self

        def to_workflow_definition(self) -> "WorkflowDefinition":
            steps = [
                WorkflowStep(
                    name=s.name,
                    action=s.action,
                    params=s.params,
                    depends_on=s.depends_on,
                    on_failure=s.on_failure,
                    timeout=s.timeout,
                    max_retries=s.max_retries,
                    retry_delay=s.retry_delay,
                    if_condition=s.if_condition,
                )
                for s in self.steps
            ]
            return WorkflowDefinition(
                name=self.name,
                steps=steps,
                parallel=self.parallel,
                description=self.description,
            )
else:
    WorkflowStepModel = None  # type: ignore[assignment,misc]
    WorkflowDAGModel = None  # type: ignore[assignment,misc]


class WorkflowStep:
    """
    WorkflowStep — a single step in a workflow pipeline.
    """
    def __init__(
        self,
        name: str = "",
        action: str = "",
        params: Optional[dict] = None,
        depends_on: Optional[list] = None,
        on_failure: str = "stop",
        timeout: int = 120,
        max_retries: int = 0,
        retry_delay: float = 0.5,
        if_condition: Optional[str] = None,
    ):
        self.name = name
        self.action = action
        self.params = params or {}
        self.depends_on = depends_on or []
        self.on_failure = on_failure
        self.timeout = timeout
        self.max_retries = max(0, int(max_retries))
        self.retry_delay = max(0.0, float(retry_delay))
        self.if_condition = str(if_condition).strip() if if_condition else None


class WorkflowDefinition:
    """
    WorkflowDefinition — a YAML workflow pipeline definition.
    """
    def __init__(self, name="", steps=None, parallel=False, description=""):
        self.name = name
        self.steps = steps or []
        self.parallel = parallel
        self.description = description
        self.step_map = {getattr(s, "name", ""): s for s in self.steps}
        seen_names: set[str] = set()
        self._duplicate_step_names: list[str] = []
        for s in self.steps:
            sn = getattr(s, "name", "")
            if sn in seen_names and sn not in self._duplicate_step_names:
                self._duplicate_step_names.append(sn)
            seen_names.add(sn)
        # Pre-compile dependency graph: step_name -> list of dependency step names [ENH-25]
        self.dependency_graph = {
            getattr(s, "name", ""): list(getattr(s, "depends_on", []) or [])
            for s in self.steps
        }
        # Successors adjacency mapping: dep_name -> set of dependent step names [ENH-25]
        self.successors = {}
        for s_name, deps in self.dependency_graph.items():
            for d in deps:
                self.successors.setdefault(d, set()).add(s_name)

    def get_dependencies(self, step_name: str) -> list:
        """Return direct dependencies for a given step name [ENH-25]."""
        return self.dependency_graph.get(step_name, [])

    def get_successors(self, step_name: str) -> set:
        """Return steps that depend on the given step name [ENH-25]."""
        return self.successors.get(step_name, set())

    def validate_dag(self) -> List[str]:
        """Validate workflow dependencies and detect cycles [REW-11].

        Checks that:
        1. No step depends directly on itself.
        2. All dependency references in depends_on exist in self.step_map.
        3. The dependency graph has no directed cycles (Kahn's topological sort).

        Returns:
            Topologically sorted list of step names on success.

        Raises:
            ValueError: If an unknown dependency, self-cycle, or cyclic graph is detected.
        """
        if getattr(self, "_duplicate_step_names", None):
            raise ValueError(
                f"Workflow '{self.name}': Duplicate step name(s) detected: {self._duplicate_step_names}"
            )
        for s_name, deps in self.dependency_graph.items():
            for d in deps:
                if d == s_name:
                    raise ValueError(f"Workflow '{self.name}': Step '{s_name}' cannot depend on itself.")
                if d not in self.step_map:
                    raise ValueError(f"Workflow '{self.name}': Step '{s_name}' depends on unknown step '{d}'.")

        in_degree = {name: len(deps) for name, deps in self.dependency_graph.items()}
        queue = [name for name, deg in in_degree.items() if deg == 0]
        topological_order: List[str] = []

        while queue:
            node = queue.pop(0)
            topological_order.append(node)
            for succ in self.successors.get(node, set()):
                in_degree[succ] -= 1
                if in_degree[succ] == 0:
                    queue.append(succ)

        if len(topological_order) < len(self.dependency_graph):
            unresolved = [name for name, deg in in_degree.items() if deg > 0]
            raise ValueError(
                f"Workflow '{self.name}': Cyclic dependency detected involving steps: {sorted(unresolved)}"
            )

        return topological_order

    def to_pydantic(self) -> Optional["WorkflowDAGModel"]:
        """Convert this definition to a validated Pydantic WorkflowDAGModel [REW-11]."""
        if not _PYDANTIC_AVAILABLE or WorkflowDAGModel is None:
            return None
        steps_models = [
            WorkflowStepModel(
                name=getattr(s, "name", ""),
                action=getattr(s, "action", ""),
                params=getattr(s, "params", {}) or {},
                depends_on=list(getattr(s, "depends_on", []) or []),
                on_failure=getattr(s, "on_failure", "stop"),
                timeout=getattr(s, "timeout", 120),
                max_retries=getattr(s, "max_retries", 0),
                retry_delay=getattr(s, "retry_delay", 0.5),
                if_condition=getattr(s, "if_condition", None),
            )
            for s in self.steps
        ]
        return WorkflowDAGModel(
            name=self.name,
            steps=steps_models,
            parallel=self.parallel,
            description=self.description,
        )


class StepResult:
    """
    StepResult — result of executing a single workflow step.
    """
    def __init__(self, step_name="", status="", output="", error=""):
        self.step_name = step_name
        self.status = status
        self.output = output
        self.error = error

class WorkflowResult:
    """
    WorkflowResult — overall result of executing a workflow.
    """
    def __init__(self, workflow_name="", overall="", steps=None):
        self.workflow_name = workflow_name
        self.overall = overall
        self.steps = steps if steps is not None else []


def _parse_steps_list(lines):
    """Parse a list of YAML step definitions.

    Each step starts with ``- name: ...`` and its properties are
    indented lines following it.  Handles multi-step lists with
    arbitrary indent depths as long as all steps share the same
    base indent.
    """
    steps: list[WorkflowStep] = []
    current: dict[str, Any] = {}
    base_indent: int | None = None

    def _flush():
        nonlocal current
        if not current:
            return
        # Parse scalar values that might be list/JSON strings
        depends_on_raw = current.get("depends_on", [])
        if isinstance(depends_on_raw, str):
            depends_on_raw = depends_on_raw.strip()
            if depends_on_raw.startswith("[") and depends_on_raw.endswith("]"):
                inner = depends_on_raw[1:-1]
                depends_on_raw = [
                    v.strip().strip("'\"")
                    for v in inner.split(",")
                    if v.strip()
                ]
            else:
                depends_on_raw = [depends_on_raw] if depends_on_raw else []

        params_raw = current.get("params", {})
        if isinstance(params_raw, str):
            params_raw = params_raw.strip()
            if params_raw.startswith("{") and params_raw.endswith("}"):
                try:
                    params_raw = json.loads(params_raw)
                except json.JSONDecodeError:
                    logger.debug("Step params JSON invalid; keeping raw string", exc_info=True)

        step = WorkflowStep(
            name=current.get("name", ""),
            action=current.get("action", ""),
            params=params_raw,
            depends_on=depends_on_raw,
            on_failure=current.get("on_failure", "stop"),
            timeout=int(current.get("timeout", 120)),
            max_retries=int(current.get("max_retries", 0)),
            retry_delay=float(current.get("retry_delay", 0.5)),
            if_condition=current.get("if_condition", None),
        )
        steps.append(step)
        current = {}

    for line in lines:
        stripped = line.strip()
        if not stripped:
            continue

        indent = len(line) - len(line.lstrip())
        if base_indent is None:
            base_indent = indent

        # Check if this line starts a new step item
        if stripped.startswith("- "):
            _flush()
            rest = stripped[2:].strip()
            if ":" in rest:
                key, val = rest.split(":", 1)
                current[key.strip()] = val.strip()
        elif indent >= base_indent + 2 and ":" in stripped:
            # Property line (indented under a step)
            key, val = stripped.split(":", 1)
            current[key.strip()] = val.strip()
        elif indent < base_indent:
            # Back to parent level - stop processing
            break

    _flush()
    return steps


def parse_yaml(yaml_text):
    """
    Parse a simple YAML workflow definition.
    """
    if not yaml_text or not yaml_text.strip():
        raise ValueError("Empty YAML text")

    lines = yaml_text.split("\n")
    data = {}
    i = 0
    while i < len(lines):
        line = lines[i]
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            i += 1
            continue
        if ":" in stripped:
            key, val = stripped.split(":", 1)
            key = key.strip()
            val = val.strip()
            if val == "":
                # Check next lines for list
                j = i + 1
                sub_lines = []
                while j < len(lines):
                    sub = lines[j]
                    sub_stripped = sub.strip()
                    if not sub_stripped or sub_stripped.startswith("#"):
                        j += 1
                        continue
                    if sub.startswith("  ") or sub.startswith("\t"):
                        sub_lines.append(sub)
                    else:
                        break
                    j += 1
                i = j - 1
                if sub_lines and sub_lines[0].strip().startswith("- "):
                    data[key] = _parse_steps_list(sub_lines)
                else:
                    data[key] = "\n".join(sub_lines) if sub_lines else ""
            else:
                # Try to parse as JSON-like dict
                if val.startswith("{") and val.endswith("}"):
                    try:
                        data[key] = json.loads(val)
                    except json.JSONDecodeError:
                        data[key] = val
                elif val.startswith("[") and val.endswith("]"):
                    val_clean = val.strip("[]")
                    if val_clean:
                        data[key] = [v.strip().strip("'\"") for v in val_clean.split(",")]
                    else:
                        data[key] = []
                elif val.lower() == "true":
                    data[key] = True
                elif val.lower() == "false":
                    data[key] = False
                elif val.isdigit():
                    data[key] = int(val)
                else:
                    data[key] = val
        i += 1

    if "name" not in data:
        raise ValueError("Workflow must have a name")
    if "steps" not in data or not data["steps"]:
        raise ValueError("Workflow must have at least one step")

    steps = data.get("steps", [])
    # Ensure defaults
    for s in steps:
        if not hasattr(s, 'on_failure') or not s.on_failure:
            s.on_failure = "stop"
        if not hasattr(s, 'timeout') or not s.timeout:
            s.timeout = 120

    wf = WorkflowDefinition(
        name=data["name"],
        steps=steps,
        parallel=data.get("parallel", False),
        description=data.get("description", ""),
    )
    wf.validate_dag()
    return wf


def _run_single_step(step: WorkflowStep) -> StepResult:
    try:
        if step.action == "sub_agent":
            from sub_agents import SubAgent
            persona = step.params.get("persona", "Researcher")
            task = step.params.get("task", "")
            agent = SubAgent(persona)
            result = agent.execute(task, timeout=step.timeout)
            from plugin_registry import result_indicates_failure
            if isinstance(result, str) and (
                result.startswith(("Error:", "Failed:"))
                or result_indicates_failure(result)
            ):
                return StepResult(step_name=step.name, status="failed", error=result, output=result)
            return StepResult(step_name=step.name, status="success", output=result)

        elif step.action == "code_review":
            workspace_path = step.params.get("workspace_path", "")
            filepath = step.params.get("filepath", "")
            if not workspace_path or not filepath:
                return StepResult(
                    step_name=step.name, status="failed",
                    error="code_review requires {workspace_path, filepath}"
                )
            from services.code_intelligence_factory import get_code_intelligence_factory
            from code_review_workflow import review_file
            factory = get_code_intelligence_factory()
            factory.register(workspace_path)
            result = review_file(workspace_path, filepath)
            output = json.dumps(result.asdict()) if hasattr(result, 'asdict') else str(result)
            if getattr(result, "status", "") == "error":
                err_msg = getattr(result, "error_msg", "") or "code_review failed"
                return StepResult(step_name=step.name, status="failed", error=err_msg, output=output)
            return StepResult(step_name=step.name, status="success", output=output)

        else:
            from plugin_registry import registry, result_indicates_failure
            intent = dict(step.params) if isinstance(step.params, dict) else {}
            intent["action"] = step.action
            result = registry.execute_command(intent)
            res_str = str(result)
            if result_indicates_failure(res_str):
                return StepResult(step_name=step.name, status="failed", error=res_str, output=res_str)
            return StepResult(step_name=step.name, status="success", output=res_str)

    except Exception as e:  # noqa: BLE001
        logger.warning(f"Workflow step {step.name!r} failed: {e}", exc_info=True)
        return StepResult(step_name=step.name, status="failed", error=str(e))


def _run_single_step_timed(step: WorkflowStep) -> StepResult:
    """Run a single step bounded by step.timeout if configured."""
    timeout = getattr(step, "timeout", None)
    if not timeout or timeout <= 0:
        return _run_single_step(step)

    holder: Dict[str, StepResult] = {}

    def _target():
        holder["result"] = _run_single_step(step)

    worker = threading.Thread(
        target=_target,
        daemon=True,
        name=f"wf-step-{getattr(step, 'name', '')}",
    )
    worker.start()
    worker.join(timeout=float(timeout))
    if worker.is_alive():
        res = StepResult(
            step_name=getattr(step, "name", ""),
            status="failed",
            error=f"Step '{getattr(step, 'name', '')}' timed out after {timeout}s",
        )
        res.timed_out = True
        return res
    return holder.get("result") or StepResult(
        step_name=getattr(step, "name", ""),
        status="failed",
        error="Step exited without result",
    )


def execute_step(step: WorkflowStep) -> StepResult:
    """
    Execute a single workflow step with automatic retry on failure.
    Returns StepResult.
    """
    max_retries = max(0, getattr(step, "max_retries", 0))
    retry_delay = max(0.0, getattr(step, "retry_delay", 0.0))
    attempts = 1 + max_retries

    last_res = None
    for attempt in range(attempts):
        res = _run_single_step_timed(step)
        if res.status == "success" or getattr(res, "timed_out", False):
            return res
        last_res = res
        if attempt < attempts - 1 and retry_delay > 0:
            time.sleep(retry_delay)

    return last_res if last_res is not None else StepResult(
        step_name=getattr(step, "name", ""),
        status="failed",
        error="Execution failed",
    )


def _evaluate_if_condition(
    condition: Optional[str],
    step_results: List[StepResult],
    completed_map: Dict[str, str],
) -> bool:
    """
    Evaluate if a step should execute based on its if_condition string.
    Supports 'previous_failed', 'previous_success', and '<step_name>_{failed|success}'.
    """
    if not condition:
        return True
    trimmed = condition.strip()
    cond = trimmed.lower()
    if cond in ("previous_failed", "on_failure"):
        last_exec = next((sr for sr in reversed(step_results) if sr.status != "skipped"), None)
        return last_exec is not None and last_exec.status == "failed"
    elif cond in ("previous_success", "on_success"):
        last_exec = next((sr for sr in reversed(step_results) if sr.status != "skipped"), None)
        return last_exec is not None and last_exec.status == "success"
    elif cond.endswith("_failed"):
        target_name = trimmed[: -len("_failed")].strip()
        return completed_map.get(target_name) == "failed"
    elif cond.endswith("_success"):
        target_name = trimmed[: -len("_success")].strip()
        return completed_map.get(target_name) == "success"
    logger.warning(f"Unrecognized workflow if_condition '{condition}'; skipping step.")
    return False


DEFAULT_CHECKPOINT_DIR = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    ".scratch",
    "workflow_checkpoints",
)


def save_workflow_checkpoint(
    checkpoint_id: str,
    workflow_name: str,
    step_results: List[StepResult],
    workflow_path: Optional[str] = None,
    checkpoint_dir: Optional[str] = None,
    metadata: Optional[Dict[str, Any]] = None,
) -> str:
    """Save workflow execution state to a JSON checkpoint file [EXT-26].

    Returns the absolute file path to the saved checkpoint.
    """
    safe_id = "".join(c for c in checkpoint_id if c.isalnum() or c in ("-", "_", "."))
    if not safe_id:
        safe_id = f"cp_{int(time.time())}"
    target_dir = checkpoint_dir or DEFAULT_CHECKPOINT_DIR
    os.makedirs(target_dir, exist_ok=True)
    checkpoint_file = os.path.join(target_dir, f"{safe_id}.json")

    data = {
        "checkpoint_id": safe_id,
        "workflow_name": workflow_name,
        "workflow_path": workflow_path,
        "timestamp": time.time(),
        "step_results": [
            {
                "step_name": getattr(sr, "step_name", ""),
                "status": getattr(sr, "status", ""),
                "output": getattr(sr, "output", ""),
                "error": getattr(sr, "error", ""),
            }
            for sr in step_results
        ],
        "metadata": metadata or {},
    }

    temp_file = f"{checkpoint_file}.tmp_{os.getpid()}_{int(time.time() * 1000)}"
    try:
        with open(temp_file, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.replace(temp_file, checkpoint_file)
    except (OSError, ValueError, TypeError) as err:
        logger.error("Failed to save checkpoint %s: %s", safe_id, err)
        if os.path.exists(temp_file):
            try:
                os.remove(temp_file)
            except OSError as rm_err:
                logger.debug("Failed to remove temp file %s: %s", temp_file, rm_err)
    return checkpoint_file


def load_workflow_checkpoint(
    checkpoint_id: str,
    checkpoint_dir: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    """Load workflow execution state from a JSON checkpoint file [EXT-26]."""
    safe_id = "".join(c for c in checkpoint_id if c.isalnum() or c in ("-", "_", "."))
    if not safe_id:
        return None
    target_dir = checkpoint_dir or DEFAULT_CHECKPOINT_DIR
    checkpoint_file = os.path.join(target_dir, f"{safe_id}.json")
    if not os.path.isfile(checkpoint_file):
        return None
    try:
        with open(checkpoint_file, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data
    except (OSError, ValueError, TypeError) as e:
        logger.error("Failed to load checkpoint %s: %s", checkpoint_id, e)
    return None


def execute_workflow(  # noqa: C901 — legacy god-function; decomposition tracked in LINT_DEBT_REPORT_KokertechAI_20261125.md §8
    workflow,
    progress_callback=None,
    stop_event=None,
    checkpoint_id: Optional[str] = None,
    resume_from_step: Optional[str] = None,
    workflow_path: Optional[str] = None,
    checkpoint_dir: Optional[str] = None,
):
    """
    Execute a workflow definition, respecting dependencies and conditional branching [EXT-26].
    """
    result = WorkflowResult()
    step_results = []
    completed_map = {}  # step_name -> status
    stopped_due_to_failure, aborted_skip = False, False

    if stop_event and stop_event.is_set():
        for s in workflow.steps:
            step_results.append(StepResult(step_name=s.name, status="skipped"))
        result.steps = step_results
        result.overall = "skipped"
        return result

    if workflow.parallel:
        # Execute all steps in parallel (no dependency checking in parallel mode)
        threads = []
        lock = threading.Lock()
        completed_names = set()
        timed_out_names = set()

        def _run_step(s):
            sr = execute_step(s)
            with lock:
                if s.name not in timed_out_names:
                    step_results.append(sr)
                    completed_names.add(s.name)

        for s in workflow.steps:
            t = threading.Thread(target=_run_step, args=(s,), daemon=True)
            threads.append((t, s))
            t.start()

        # Wall-clock deadline bounding: do not sum timeouts sequentially
        max_timeout = max((getattr(s, "timeout", None) or 30) for s in workflow.steps) if workflow.steps else 30
        deadline = time.time() + max_timeout
        for t, _ in threads:
            remaining = max(0.0, deadline - time.time())
            t.join(timeout=remaining)

        # Fill in any missing/timed-out results with failure status under lock
        with lock:
            for s in workflow.steps:
                if s.name not in completed_names:
                    timed_out_names.add(s.name)
                    completed_names.add(s.name)
                    timeout_val = getattr(s, "timeout", None) or 30
                    step_results.append(
                        StepResult(
                            step_name=s.name,
                            status="failed",
                            error=f"Step '{s.name}' timed out after {timeout_val}s",
                        )
                    )

        if checkpoint_id:
            save_workflow_checkpoint(
                checkpoint_id=checkpoint_id,
                workflow_name=getattr(workflow, "name", ""),
                step_results=step_results,
                workflow_path=workflow_path,
                checkpoint_dir=checkpoint_dir,
            )

    else:
        # Sequential execution with pre-compiled dependency resolution and conditional branching [ENH-25, EXT-26]
        step_map = getattr(workflow, "step_map", None) or {s.name: s for s in workflow.steps}
        stopped_due_to_failure = False

        cached_results: Dict[str, StepResult] = {}
        resuming = bool(resume_from_step)

        if checkpoint_id and resume_from_step:
            cp_data = load_workflow_checkpoint(checkpoint_id, checkpoint_dir=checkpoint_dir)
            if cp_data and isinstance(cp_data.get("step_results"), list):
                for raw_sr in cp_data["step_results"]:
                    s_name = raw_sr.get("step_name", "")
                    if s_name:
                        cached_results[s_name] = StepResult(
                            step_name=s_name,
                            status=raw_sr.get("status", ""),
                            output=raw_sr.get("output", ""),
                            error=raw_sr.get("error", ""),
                        )

        ordered_steps = list(workflow.steps)
        if hasattr(workflow, "validate_dag"):
            try:
                topo_order = workflow.validate_dag()
                ordered_steps = [step_map[name] for name in topo_order if name in step_map]
            except ValueError:
                # Preserve declaration order so steps with missing dependencies still skip cleanly
                ordered_steps = list(workflow.steps)

        for s in ordered_steps:
            if stop_event and stop_event.is_set():
                step_results.append(StepResult(step_name=s.name, status="skipped")); aborted_skip = True
                continue

            # Check resume-from-step handling [EXT-26]
            if resuming:
                if s.name == resume_from_step:
                    resuming = False
                elif s.name in cached_results:
                    cached_sr = cached_results[s.name]
                    step_results.append(cached_sr)
                    completed_map[s.name] = cached_sr.status
                    if cached_sr.status == "failed" and s.on_failure == "stop":
                        stopped_due_to_failure = True
                    if progress_callback:
                        progress_callback(cached_sr)
                    continue

            is_failure_handler = bool(
                s.if_condition
                and ("failed" in s.if_condition.lower() or "failure" in s.if_condition.lower())
            )

            # If stopped due to failure, only explicit failure-handlers are eligible to run
            if stopped_due_to_failure and not is_failure_handler:
                step_results.append(StepResult(step_name=s.name, status="skipped"))
                completed_map[s.name] = "skipped"
                if checkpoint_id:
                    save_workflow_checkpoint(
                        checkpoint_id=checkpoint_id,
                        workflow_name=getattr(workflow, "name", ""),
                        step_results=step_results,
                        workflow_path=workflow_path,
                        checkpoint_dir=checkpoint_dir,
                    )
                continue

            # Check if_condition
            if s.if_condition:
                if not _evaluate_if_condition(s.if_condition, step_results, completed_map):
                    step_results.append(StepResult(step_name=s.name, status="skipped"))
                    completed_map[s.name] = "skipped"
                    if checkpoint_id:
                        save_workflow_checkpoint(
                            checkpoint_id=checkpoint_id,
                            workflow_name=getattr(workflow, "name", ""),
                            step_results=step_results,
                            workflow_path=workflow_path,
                            checkpoint_dir=checkpoint_dir,
                        )
                    continue

            # Check dependencies via pre-compiled graph [ENH-25]
            deps_met = True
            dep_names = workflow.get_dependencies(s.name) if hasattr(workflow, "get_dependencies") else s.depends_on
            for dep_name in dep_names:
                if dep_name not in step_map:
                    deps_met = False
                    break
                dep_status = completed_map.get(dep_name, "")
                if dep_status in ("failed", "skipped") and not is_failure_handler:
                    deps_met = False
                    break
                if not dep_status and not is_failure_handler:
                    deps_met = False
                    break

            if not deps_met:
                step_results.append(StepResult(step_name=s.name, status="skipped")); aborted_skip = True
                completed_map[s.name] = "skipped"
                if checkpoint_id:
                    save_workflow_checkpoint(
                        checkpoint_id=checkpoint_id,
                        workflow_name=getattr(workflow, "name", ""),
                        step_results=step_results,
                        workflow_path=workflow_path,
                        checkpoint_dir=checkpoint_dir,
                    )
                continue

            sr = execute_step(s)
            step_results.append(sr)
            completed_map[s.name] = sr.status

            if checkpoint_id:
                save_workflow_checkpoint(
                    checkpoint_id=checkpoint_id,
                    workflow_name=getattr(workflow, "name", ""),
                    step_results=step_results,
                    workflow_path=workflow_path,
                    checkpoint_dir=checkpoint_dir,
                )

            if sr.status == "failed" and s.on_failure == "stop":
                stopped_due_to_failure = True

    # Determine overall status
    result.steps = step_results
    if any(sr.status == "failed" for sr in step_results) or stopped_due_to_failure:
        result.overall = "failed"
    elif aborted_skip or (not any(sr.status == "success" for sr in step_results) and any(sr.status == "skipped" for sr in step_results)):
        result.overall = "skipped"
    elif any(sr.status == "success" for sr in step_results):
        result.overall = "success"
    else:
        result.overall = "success"

    if progress_callback:
        for sr in step_results:
            progress_callback(sr)

    return result


def execute_workflow_async(
    workflow,
    progress_callback=None,
    done_callback=None,
    stop_event=None,
    checkpoint_id: Optional[str] = None,
    resume_from_step: Optional[str] = None,
    workflow_path: Optional[str] = None,
    checkpoint_dir: Optional[str] = None,
):
    """
    Execute a workflow asynchronously in a background thread [EXT-26].
    """
    def _run():
        result = execute_workflow(
            workflow,
            progress_callback=progress_callback,
            stop_event=stop_event,
            checkpoint_id=checkpoint_id,
            resume_from_step=resume_from_step,
            workflow_path=workflow_path,
            checkpoint_dir=checkpoint_dir,
        )
        if done_callback:
            done_callback(result)

    t = threading.Thread(target=_run, daemon=True)
    t.start()
    return t


class WorkflowEngine:
    """
    High-level interface for listing, executing, and resuming workflows [EXT-26].
    """

    def __init__(self, workflows_dir: Optional[str] = None):
        if workflows_dir is None:
            base_dir = os.path.dirname(os.path.abspath(__file__))
            self.workflows_dir = os.path.join(base_dir, "workflows")
        else:
            self.workflows_dir = workflows_dir

    def list_workflows(self) -> List[str]:
        """
        List all available YAML workflows in the configured workflows directory.
        """
        if not os.path.isdir(self.workflows_dir):
            return []
        try:
            return sorted([
                f for f in os.listdir(self.workflows_dir)
                if (f.endswith(".yaml") or f.endswith(".yml"))
                and os.path.isfile(os.path.join(self.workflows_dir, f))
            ])
        except (OSError, ValueError) as e:
            logger.error("Failed to list workflows in %s: %s", self.workflows_dir, e)
            return []

    def execute(
        self,
        name_or_path: str,
        checkpoint_id: Optional[str] = None,
        checkpoint_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Execute a workflow by name or file path and return a summary result dictionary [EXT-26].
        """
        path = name_or_path
        if not os.path.isabs(path) and not os.path.isfile(path):
            candidate = os.path.join(self.workflows_dir, path)
            if os.path.isfile(candidate):
                path = candidate

        if not os.path.isfile(path):
            return {"ok": False, "error": f"Workflow file not found: {name_or_path}"}

        try:
            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            definition = parse_yaml(content)
            result = execute_workflow(
                definition,
                checkpoint_id=checkpoint_id,
                workflow_path=path,
                checkpoint_dir=checkpoint_dir,
            )
            is_ok = result.overall == "success"
            res = {
                "ok": is_ok,
                "overall": result.overall,
                "error": None if is_ok else "Workflow execution failed or skipped steps",
                "steps": [
                    {"name": s.step_name, "status": s.status, "output": s.output, "error": s.error}
                    for s in result.steps
                ],
            }
            if checkpoint_id:
                res["checkpoint_id"] = checkpoint_id
            return res
        except (ValueError, OSError, RuntimeError, TypeError, KeyError) as e:
            logger.error("WorkflowEngine execution error: %s", e)
            return {"ok": False, "error": str(e)}

    def resume(
        self,
        checkpoint_id: str,
        checkpoint_dir: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Resume a previously interrupted or failed workflow from its checkpoint [EXT-26].
        """
        try:
            cp = load_workflow_checkpoint(checkpoint_id, checkpoint_dir=checkpoint_dir)
            if not cp:
                return {"ok": False, "error": f"Checkpoint not found: {checkpoint_id}"}

            workflow_path = cp.get("workflow_path")
            workflow_name = cp.get("workflow_name")

            from config import is_within_workspace
            real_wf_dir = os.path.realpath(self.workflows_dir)

            # Resolve workflow file path strictly within self.workflows_dir
            path = None
            if workflow_path:
                real_cp_path = os.path.realpath(str(workflow_path))
                if not is_within_workspace(real_cp_path, real_wf_dir):
                    logger.warning(
                        "Rejected checkpoint workflow_path outside workflows_dir: %s",
                        workflow_path,
                    )
                    return {
                        "ok": False,
                        "error": f"Security Exception: Checkpoint workflow_path '{workflow_path}' is outside workflows directory.",
                    }
                if os.path.isfile(real_cp_path):
                    path = real_cp_path
            elif workflow_name:
                for ext in (".yaml", ".yml", ""):
                    cand = os.path.join(self.workflows_dir, f"{workflow_name}{ext}")
                    real_cand = os.path.realpath(cand)
                    if is_within_workspace(real_cand, real_wf_dir) and os.path.isfile(real_cand):
                        path = real_cand
                        break

            if not path or not os.path.isfile(path):
                return {"ok": False, "error": f"Workflow definition file not found for checkpoint: {checkpoint_id}"}

            with open(path, "r", encoding="utf-8") as f:
                content = f.read()
            definition = parse_yaml(content)

            # Determine resumption target step in topological execution order
            raw_steps = cp.get("step_results", [])
            completed_status = {s.get("step_name"): s.get("status") for s in raw_steps}

            ordered_names = [s.name for s in definition.steps]
            if hasattr(definition, "validate_dag"):
                try:
                    ordered_names = definition.validate_dag()
                except ValueError:
                    ordered_names = [s.name for s in definition.steps]

            resume_step = None
            for s_name in ordered_names:
                st = completed_status.get(s_name)
                if st != "success":
                    resume_step = s_name
                    break

            if not resume_step:
                return {
                    "ok": True,
                    "overall": "success",
                    "error": None,
                    "steps": raw_steps,
                    "checkpoint_id": checkpoint_id,
                }

            result = execute_workflow(
                definition,
                checkpoint_id=checkpoint_id,
                resume_from_step=resume_step,
                workflow_path=path,
                checkpoint_dir=checkpoint_dir,
            )
            is_ok = result.overall == "success"
            return {
                "ok": is_ok,
                "overall": result.overall,
                "error": None if is_ok else "Workflow execution failed or skipped steps",
                "steps": [
                    {"name": s.step_name, "status": s.status, "output": s.output, "error": s.error}
                    for s in result.steps
                ],
                "checkpoint_id": checkpoint_id,
            }
        except (ValueError, OSError, RuntimeError, TypeError, KeyError) as e:
            logger.error("WorkflowEngine resume error: %s", e)
            return {"ok": False, "error": str(e)}


def format_workflow_canvas(workflow_result, registry: Optional[dict] = None) -> str:
    """Format WorkflowResult into rich conversational canvas cards with code run actions."""
    import html as _html
    from tabs.canvas_renderer import CanvasBlockRenderer
    reg = registry if registry is not None else {}
    overall_safe = _html.escape(str(workflow_result.overall).upper())
    status_icon = "🟢" if workflow_result.overall == "success" else "🔴" if workflow_result.overall == "failed" else "⚪"
    header = (
        f"<div style='border: 1px solid rgba(16, 185, 129, 0.3); border-radius: 6px; padding: 8px; margin: 6px 0; background: rgba(16, 185, 129, 0.05);'>"
        f"<b style='font-size: 11pt; color: #34D399;'>{status_icon} Workflow Pipeline: {overall_safe}</b>"
        f" <span style='font-size: 8pt; color: #64748B;'>({len(workflow_result.steps)} steps)</span><br>"
    )
    step_rows = []
    for step in workflow_result.steps:
        s_icon = "✓" if step.status == "success" else "✗" if step.status == "failed" else "○"
        s_color = "#10B981" if step.status == "success" else "#EF4444" if step.status == "failed" else "#94A3B8"
        err = getattr(step, "error", None)
        step_name_safe = _html.escape(str(step.step_name))
        step_status_safe = _html.escape(str(step.status))
        row = (
            f"<div style='margin-top: 6px; padding: 4px 6px; border-left: 2px solid {s_color}; background: rgba(255, 255, 255, 0.02);'>"
            f"<b style='color: {s_color}; font-size: 9.5pt;'>{s_icon} Step: {step_name_safe}</b>"
            f" <span style='font-size: 8pt; color: #64748B;'>[{step_status_safe}]</span>"
        )
        if step.output:
            rendered_out = CanvasBlockRenderer.render_assistant_content(str(step.output), reg)
            row += f"<div style='margin-top: 3px; font-size: 9pt;'>{rendered_out}</div>"
        if err:
            row += f"<div style='color: #EF4444; font-size: 8.5pt; margin-top: 2px;'>⚠️ {_html.escape(str(err))}</div>"
        row += "</div>"
        step_rows.append(row)
    footer = "</div>"
    return header + "".join(step_rows) + footer
