"""
sub_agents.py — Specialized sub-agent system for KokertechAI.

Sprint 5.2: ResearcherAgent, CoderAgent, AuditorAgent, PlannerAgent
with distinct system prompts and capabilities.

Architecture:
    SubAgent is the base class.  Each persona class is a thin wrapper
    that sets its own system prompt.  execute() calls the AI provider
    via get_provider().  execute_async() wraps execute() in a daemon
    thread.  run_agent_team() orchestrates multiple agents.
"""

import re
import threading
from typing import Optional, List, Dict, Callable, Any

from config import CONFIG
from logging_config import get_logger
from ai_base import get_provider
from services.tool_use_agent import ToolUseAgent  # noqa: F401


logger = get_logger(name="SubAgents")

_PERSONA_PROMPTS = {
    "Researcher": (
        "You are a Research Agent. Your role is to search, analyse, and "
        "synthesise information. Be thorough, cite sources, and provide "
        "structured summaries."
    ),
    "Coder": (
        "You are a Coding Agent. Your role is to write clean, tested "
        "Python code. Follow best practices, add type hints, and include "
        "docstrings. Output only the code and a brief explanation."
    ),
    "Auditor": (
        "You are an Audit Agent. Your role is to review code, "
        "configurations, or decisions for bugs, security issues, "
        "performance problems, and correctness. Be critical and specific."
    ),
    "Planner": (
        "You are a Planning Agent. Your role is to break down complex "
        "tasks into steps with dependencies, estimated effort, and "
        "success criteria. Output structured plans."
    ),
    "ToolUser": (
        "You are a Tool-Use Agent. You have access to tools (plugins) "
        "for searching the web, reading/writing files, executing code, "
        "and checking system status. Use <<TOOL_CALL:{...}>> to invoke tools."
    ),
    "Orchestrator": (
        "You are an Orchestrator Agent. Your role is to act as the main "
        "router, classify user intent, delegate tasks to specialized sub-agents, "
        "and synthesize responses."
    ),
    "Synthesizer": (
        "You are a Synthesizer Agent. Your role is to compile, integrate, "
        "and harmonize findings and outputs from multiple sources into a coherent whole."
    ),
    "DataAnalyst": (
        "You are a Data Analyst Agent. Your role is to inspect, validate, "
        "and reason over tabular datasets (CSV, JSON, SQL tables), compute descriptive "
        "statistics, detect anomalies and outliers, and generate robust data processing "
        "and transformation code (e.g. pandas, polars, or standard Python). "
        "Provide clear statistical summaries, actionable insights, and structured findings."
    ),
}

PERSONA_CONFIGS = {
    "Coder": {"temperature": 0.1, "max_tokens": 3000},
    "Auditor": {"temperature": 0.4, "max_tokens": 2500},
    "Planner": {"temperature": 0.2, "max_tokens": 2000},
    "Researcher": {"temperature": 0.2, "max_tokens": 2000},
    "Synthesizer": {"temperature": 0.3, "max_tokens": 2000},
    "Orchestrator": {"temperature": 0.3, "max_tokens": 2000},
    "ToolUser": {"temperature": 0.3, "max_tokens": 2000},
    "DataAnalyst": {"temperature": 0.2, "max_tokens": 2500},
}

VALID_PERSONAS = frozenset(_PERSONA_PROMPTS.keys())


def get_all_persona_prompts() -> Dict[str, str]:
    """Return all available sub-agent persona prompts including CONFIG overrides [REW-14]."""
    merged = dict(_PERSONA_PROMPTS)
    overrides = CONFIG.get("sub_agent_prompts", {})
    if isinstance(overrides, dict):
        for k, v in overrides.items():
            if isinstance(k, str) and isinstance(v, str) and k.strip() and v.strip():
                merged[k.strip()] = v.strip()
    return merged


def get_valid_personas() -> frozenset:
    """Return set of all recognized persona names [REW-14]."""
    return frozenset(get_all_persona_prompts().keys())


def get_persona_config(persona: str) -> dict:
    """Return default temperature and max_tokens for a persona [REW-14]."""
    cfg = dict(PERSONA_CONFIGS.get(persona, {"temperature": 0.3, "max_tokens": 2000}))
    user_configs = CONFIG.get("sub_agent_configs", {})
    if isinstance(user_configs, dict) and isinstance(user_configs.get(persona), dict):
        cfg.update(user_configs[persona])
    return cfg


def register_sub_agent_persona(
    name: str,
    prompt: str,
    temperature: float = 0.3,
    max_tokens: int = 2000,
) -> None:
    """Register or dynamically update a sub-agent persona at runtime [REW-14]."""
    global VALID_PERSONAS
    if not name or not isinstance(name, str) or not name.strip():
        raise ValueError("Persona name must be a non-empty string")
    if not prompt or not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Persona prompt must be a non-empty string")
    clean_name = name.strip()
    _PERSONA_PROMPTS[clean_name] = prompt.strip()
    PERSONA_CONFIGS[clean_name] = {
        "temperature": max(0.0, min(2.0, float(temperature))),
        "max_tokens": max(1, int(max_tokens)),
    }
    VALID_PERSONAS = frozenset(_PERSONA_PROMPTS.keys())


class Mode2DeadlockError(RuntimeError):
    """Raised when Auditor rejects Coder output max_retries times in Mode 2 verification loop."""
    pass


# ---------------------------------------------------------------------------
# SubAgent base class
# ---------------------------------------------------------------------------


class SubAgent:
    """Base class for all sub-agents.

    Args:
        persona: One of the valid persona names (Researcher, Coder, etc.).
        provider_name: AI provider name (defaults to CONFIG["active_provider"]).
        model: Model name (defaults to CONFIG["model_name"]).
        temperature: Optional temperature override (defaults to persona config).
        max_tokens: Optional max_tokens override (defaults to persona config).
        system_prompt: Optional custom system prompt override [REW-14].
    """

    def __init__(
        self,
        persona: str,
        provider_name: str = None,
        model: str = None,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        system_prompt: Optional[str] = None,
    ):
        valid = get_valid_personas()
        if persona not in valid and system_prompt is None:
            raise ValueError(
                f"Unknown persona '{persona}'. Valid: {sorted(valid)}"
            )
        self.persona = persona
        self._custom_prompt = system_prompt
        self._provider_name = provider_name or CONFIG.get("active_provider", "local_llm")
        self._model = model or CONFIG.get("model_name", "")
        cfg = get_persona_config(persona)
        self.temperature = temperature if temperature is not None else cfg.get("temperature", 0.3)
        self.max_tokens = max_tokens if max_tokens is not None else cfg.get("max_tokens", 2000)

    def _system_prompt(self) -> str:
        """Return the system prompt for this agent's persona."""
        if self._custom_prompt:
            return self._custom_prompt
        prompts = get_all_persona_prompts()
        return prompts.get(self.persona, "You are a helpful AI assistant.")

    def execute(self, task: str, temperature: Optional[float] = None, timeout: Optional[int] = None) -> str:
        """Execute a task and return the result.

        Calls the AI provider with the persona's system prompt and the
        task as a user message.

        Args:
            task: The task description.

        Returns:
            The AI response content, or an error message on failure.
        """
        try:
            provider = get_provider(name=self._provider_name)
            messages = [
                {"role": "system", "content": self._system_prompt()},
                {"role": "user", "content": task},
            ]
            result = provider.chat_completion(
                messages=messages,
                model=self._model,
                temperature=self.temperature if temperature is None else temperature,
                max_tokens=self.max_tokens,
                timeout=timeout if timeout is not None else 60,
            )
            if not isinstance(result, dict):
                return f"Error: provider returned {type(result).__name__}, expected dict"
            if result.get("error"):
                return f"Error: {result['error']}"
            return result.get("content", "No response")
        except ConnectionError as exc:
            return f"Failed: {exc}"
        except (RuntimeError, ValueError, OSError, TypeError, KeyError, AttributeError) as exc:
            return f"Failed: {exc}"

    def execute_async(
        self,
        task: str,
        callback: Optional[Callable[[str], None]] = None,
    ) -> threading.Thread:
        """Execute a task in a background daemon thread.

        Args:
            task: The task description.
            callback: Optional callable invoked with the result string
                when execution completes.

        Returns:
            A daemon ``threading.Thread`` that has already been started.
        """
        def _run():
            result = self.execute(task)
            if callback:
                try:
                    callback(result)
                except Exception as exc:
                    logger.warning("SubAgent %s async callback failed: %s", self.persona, exc, exc_info=True)

        t = threading.Thread(target=_run, daemon=True, name=f"subagent-{self.persona}")
        t.start()
        return t


# ---------------------------------------------------------------------------
# Persona-specific subclasses
# ---------------------------------------------------------------------------


class ResearcherAgent(SubAgent):
    """Researcher — search, analyse, synthesise information."""

    def __init__(self, **kwargs):
        super().__init__(persona="Researcher", **kwargs)


class CoderAgent(SubAgent):
    """Coder — write clean, tested Python code."""

    def __init__(self, **kwargs):
        super().__init__(persona="Coder", **kwargs)


class AuditorAgent(SubAgent):
    """Auditor — review for bugs, security, performance."""

    def __init__(self, **kwargs):
        super().__init__(persona="Auditor", **kwargs)


class PlannerAgent(SubAgent):
    """Planner — break down complex tasks into steps."""

    def __init__(self, **kwargs):
        super().__init__(persona="Planner", **kwargs)


class SynthesizerAgent(SubAgent):
    """Synthesizer — compile and harmonize multi-source findings."""

    def __init__(self, **kwargs):
        super().__init__(persona="Synthesizer", **kwargs)


class DataAnalystAgent(SubAgent):
    """DataAnalyst — inspect tabular datasets, statistics, anomaly detection, and data processing [EXT-33]."""

    def __init__(self, **kwargs):
        super().__init__(persona="DataAnalyst", **kwargs)


class ToolUserAgent(SubAgent):
    """ToolUser — invoke plugins and execute system tools with multi-turn ReAct loop."""

    def __init__(self, **kwargs):
        super().__init__(persona="ToolUser", **kwargs)

    def execute(self, task: str, temperature: Optional[float] = None, timeout: Optional[int] = None, stream_callback: Optional[Callable[[str], None]] = None) -> str:
        """Execute task via ToolUseAgent with multi-turn tool chaining and observation feedback."""
        try:
            from services.tool_use_agent import ToolUseAgent
            agent = ToolUseAgent(provider_name=self._provider_name, model=self._model)
            return agent.execute(task, timeout=timeout or 300, stream_callback=stream_callback)
        except (ImportError, OSError, RuntimeError, ValueError, TypeError, KeyError) as e:
            # Fallback to single-turn persona execution if tool service is unavailable
            logger.debug(f"ToolUseAgent fallback to SubAgent.execute: {e}")
            return super().execute(task, temperature=temperature, timeout=timeout)


class OrchestratorAgent(SubAgent):
    """Orchestrator — main router, intent classification & delegation."""

    _BENIGN_AUDIT_PHRASES = (
        "NO CHANGES REQUIRED",
        "NO CHANGE REQUIRED",
        "0 FAILED",
        "0 FAILURES",
        "ZERO FAILURES",
        "NO REJECTION",
        "WITHOUT FAILURE",
        "NO FAILURES",
        "NOT FAIL",
        "NO FAILS",
    )
    _BENIGN_AUDIT_PATTERN = re.compile(
        "|".join(re.escape(p) for p in sorted(_BENIGN_AUDIT_PHRASES, key=len, reverse=True)),
        re.IGNORECASE,
    )

    def __init__(self, **kwargs):
        super().__init__(persona="Orchestrator", **kwargs)

    def run_mode2(
        self,
        goal: str,
        planner: Optional[SubAgent] = None,
        coder: Optional[SubAgent] = None,
        auditor: Optional[SubAgent] = None,
        max_retries: int = 2,
        is_rejected: Optional[Callable[[str], bool]] = None,
    ) -> Dict[str, Any]:
        """Execute Mode 2: God Reviewer Audit verification loop.

        Flow:
            User Goal -> Orchestrator -> Planner -> Coder -> Auditor (God Reviewer) -> Result.
            Context Scoping: The Orchestrator passes only the User's Original Goal
            and the Coder's raw output to the Auditor. Intermediate chat history is stripped.
            Deadlock Prevention: Enforces max_retries=2 counter. If Auditor rejects
            the Coder's output twice (or max_retries times), raises Mode2DeadlockError.

        Args:
            goal: The original user goal.
            planner: Optional custom planner agent.
            coder: Optional custom coder agent.
            auditor: Optional custom auditor agent.
            max_retries: Maximum allowable rejection retries (default 2).
            is_rejected: Optional custom callable(audit_text) -> bool to evaluate rejection.

        Returns:
            Dict containing:
                - 'status': 'approved'
                - 'plan': str
                - 'code': str
                - 'audit': str
                - 'retries': int

        Raises:
            ValueError: If goal is empty or max_retries < 1.
            Mode2DeadlockError: If Auditor rejects Coder output max_retries times.
        """
        if not goal or not isinstance(goal, str) or not goal.strip():
            raise ValueError("goal must be a non-empty string")
        if max_retries < 1:
            raise ValueError(f"max_retries must be >= 1, got {max_retries}")

        planner = planner or PlannerAgent()
        coder = coder or CoderAgent()
        auditor = auditor or AuditorAgent()

        plan = planner.execute(f"Create execution plan for: {goal}")
        if not plan or not isinstance(plan, str) or plan.strip().upper().startswith(("ERROR:", "FAILED:", "FAIL:", "[ERROR]")):
            raise Mode2DeadlockError(
                f"Mode 2 planner failed to produce a valid execution plan: {plan}"
            )

        retries = 0
        current_feedback = ""
        last_code = ""
        last_audit = ""

        def default_is_rejected(audit_text: str) -> bool:
            if not audit_text or not isinstance(audit_text, str):
                return True
            upper = audit_text.upper().strip()
            if upper.startswith(("ERROR:", "ERROR ", "FAILED:", "FAIL:", "EXCEPTION:", "[ERROR]")):
                return True
            if "NO MODEL LOADED" in upper or "CONNECTION REFUSED" in upper or "PROVIDER OFFLINE" in upper:
                return True
            if upper.startswith(("APPROVED", "VERDICT: APPROVED", "STATUS: APPROVED", "LGTM")):
                if "OVERALL: REJECT" not in upper and "VERDICT: REJECT" not in upper:
                    return False
            sanitized = self._BENIGN_AUDIT_PATTERN.sub("", upper)
            for indicator in [
                "REJECT",
                "CHANGES REQUIRED",
                "NEEDS REVISION",
                "REQUEST CHANGES",
                "DISAPPROVED",
            ]:
                if indicator in sanitized:
                    return True
            if re.search(r"\b(FAIL|FAILED|FAILURE|FAILURES|ERROR|ERRORS)\b", sanitized):
                return True
            return False

        check_rejected = is_rejected or default_is_rejected

        while True:
            if retries == 0:
                coder_task = f"Goal: {goal}\n\nExecution Plan:\n{plan}"
            else:
                coder_task = (
                    f"Goal: {goal}\n\n"
                    f"Previous Implementation:\n{last_code}\n\n"
                    f"Auditor Feedback / Revision Instructions:\n{current_feedback}\n\n"
                    f"Apply surgical fixes to address the auditor feedback."
                )

            code = coder.execute(coder_task)
            last_code = code

            if not code or not isinstance(code, str) or code.strip().upper().startswith(("ERROR:", "FAILED:", "FAIL:", "[ERROR]")):
                retries += 1
                current_feedback = f"Coder execution failed with error: {code}"
                if retries >= max_retries:
                    raise Mode2DeadlockError(
                        f"Mode 2 verification loop exceeded max_retries={max_retries}: "
                        f"Coder failed with error {retries} times.\n"
                        f"Last Coder Error:\n{code}"
                    )
                continue

            # Context Scoping: original goal + coder raw output only
            auditor_task = f"User Goal:\n{goal}\n\nCoder Output:\n{code}"
            audit_result = auditor.execute(auditor_task)
            last_audit = audit_result

            if check_rejected(audit_result):
                retries += 1
                current_feedback = audit_result
                if retries >= max_retries:
                    raise Mode2DeadlockError(
                        f"Mode 2 verification loop exceeded max_retries={max_retries}: "
                        f"Auditor rejected Coder output {retries} times.\n"
                        f"Last Auditor Critique:\n{last_audit}"
                    )
            else:
                return {
                    "status": "approved",
                    "plan": plan,
                    "code": code,
                    "audit": audit_result,
                    "retries": retries,
                }

    execute_mode2 = run_mode2


def run_mode2_workflow(
    goal: str,
    planner: Optional[SubAgent] = None,
    coder: Optional[SubAgent] = None,
    auditor: Optional[SubAgent] = None,
    max_retries: int = 2,
    is_rejected: Optional[Callable[[str], bool]] = None,
) -> Dict[str, Any]:
    """Run the Mode 2 verification workflow with max_retries=2 deadlock prevention."""
    orchestrator = OrchestratorAgent()
    return orchestrator.run_mode2(
        goal=goal,
        planner=planner,
        coder=coder,
        auditor=auditor,
        max_retries=max_retries,
        is_rejected=is_rejected,
    )


# ---------------------------------------------------------------------------
# Team orchestration
# ---------------------------------------------------------------------------


def run_agent_team(
    task: str,
    agents: Optional[List[SubAgent]] = None,
    parallel: bool = False,
) -> Dict[str, str]:
    """Run multiple agents on the same task and return all results.

    Args:
        task: The task description.
        agents: List of ``SubAgent`` instances. Defaults to one of each
            of the 4 personas (Researcher, Coder, Auditor, Planner).
        parallel: If ``True``, run agents concurrently in threads.
            If ``False`` (default), run sequentially.

    Returns:
        Dict mapping ``persona -> result string``.
    """
    if agents is None:
        agents = [
            SubAgent("Researcher"),
            SubAgent("Coder"),
            SubAgent("Auditor"),
            SubAgent("Planner"),
        ]

    results: Dict[str, str] = {}

    if parallel:
        threads, active = [], True
        lock = threading.Lock()

        def _run_agent(agent: SubAgent):
            result = agent.execute(task)
            with lock:
                if active: results[agent.persona] = result

        for agent in agents:
            t = threading.Thread(target=_run_agent, args=(agent,), daemon=True)
            t.start()
            threads.append(t)

        for t in threads:
            t.join(timeout=120)
        with lock: active = False; return dict(results)
    else:
        for agent in agents:
            results[agent.persona] = agent.execute(task)
    return results


# ---------------------------------------------------------------------------
# Token router: intent dispatch to the model + Synthesizer consumer
# ---------------------------------------------------------------------------


_INTENT_EXEMPLARS = {
    "code": [
        "write code to solve a problem",
        "implement a feature or function",
        "fix a bug or syntax error in the script",
        "refactor this module or class",
        "patch the codebase",
        "develop a python program",
    ],
    "research": [
        "research this topic or concept",
        "search for information and documentation",
        "explain what something is and how it works",
        "summarize the findings and literature",
        "gather details about a subject",
    ],
    "audit": [
        "review code for bugs and security vulnerabilities",
        "audit quality and check edge cases",
        "verify correctness and run diagnostics",
        "critique the architecture and test coverage",
        "inspect implementation for flaws",
    ],
    "plan": [
        "plan the architecture and milestones",
        "design a technical solution or roadmap",
        "break down a complex task into steps",
        "draft an implementation strategy",
        "outline project requirements and schedule",
    ],
    "tool": [
        "execute system command or run bash script",
        "fetch web page or download url contents",
        "read or write file to disk",
        "use tools to complete action",
        "check system status or list directory files",
    ],
}

_EXEMPLAR_EMBEDDINGS: Dict[str, List[List[float]]] = {}
_EXEMPLAR_LOCK = threading.Lock()


def _vector_cosine_similarity(vec1: List[float], vec2: List[float]) -> float:
    """Compute cosine similarity between two numeric vectors."""
    dot = sum(a * b for a, b in zip(vec1, vec2, strict=False))
    norm1 = sum(a * a for a in vec1) ** 0.5
    norm2 = sum(b * b for b in vec2) ** 0.5
    if norm1 == 0.0 or norm2 == 0.0:
        return 0.0
    return float(dot / (norm1 * norm2))


def _get_exemplar_embeddings() -> Dict[str, List[List[float]]]:
    """Lazy-load and cache exemplar embeddings for semantic routing."""
    global _EXEMPLAR_EMBEDDINGS
    if _EXEMPLAR_EMBEDDINGS:
        return _EXEMPLAR_EMBEDDINGS
    with _EXEMPLAR_LOCK:
        if _EXEMPLAR_EMBEDDINGS:
            return _EXEMPLAR_EMBEDDINGS
        try:
            from vault.core import _get_embedding
        except ImportError:
            # Intentional fallback: use legacy memory_vault when modular vault is not yet imported
            try:
                from memory_vault import _get_embedding
            except ImportError:
                # Intentional fallback: memory_vault not importable
                return {}
        result: Dict[str, List[List[float]]] = {}
        for intent, phrases in _INTENT_EXEMPLARS.items():
            embeddings = []
            for phrase in phrases:
                emb = _get_embedding(phrase)
                if emb:
                    embeddings.append(emb)
            if embeddings:
                result[intent] = embeddings
        _EXEMPLAR_EMBEDDINGS = result
        return _EXEMPLAR_EMBEDDINGS


def _keyword_detect_intent(text: str) -> str:
    """Fast keyword heuristic classification."""
    lower = text.lower().strip()

    # Code / editing tasks -> Coder
    code_markers = [
        r"\bwrite\b(?!.*\b(?:summary|summarise|summarize|research|plan|roadmap|strategy|review|audit|critique)\b)", r"\bcode\b", r"\bimplement\b", r"\bfix\b", r"\bbug\b",
        r"\brefactor\b", r"\bedit\b", r"\bpatch\b", r"\bprogram\b",
        r"\bscript\b", r"\bcompile\b",
    ]
    if any(re.search(p, lower) for p in code_markers):
        return "code"

    # Research / search tasks -> Researcher
    research_markers = [
        r"\bresearch\b", r"\bsearch\b", r"\blook\s+up\b", r"\bfind\s+out\b",
        r"\bwhat\s+is\b", r"\bwhy\s+is\b", r"\bwho\s+is\b", r"\bexplain\b",
        r"\bsummarize\b", r"\bsummarise\b", r"\bsummary\b",
    ]
    if any(re.search(p, lower) for p in research_markers):
        return "research"

    # Verification / review tasks -> Auditor
    audit_markers = [
        r"\breview\b", r"\bcheck\b", r"\baudit\b", r"\bverify\b",
        r"\btest\b", r"\bcritique\b", r"\bquality\b", r"\bsecurity\b",
    ]
    if any(re.search(p, lower) for p in audit_markers):
        return "audit"

    # Planning / architecture tasks -> Planner
    plan_markers = [
        r"\bplan\b", r"\bdesign\b", r"\barchitecture\b", r"\bplan\s+out\b",
        r"\bstructural\b", r"\broadmap\b", r"\bstrategy\b",
    ]
    if any(re.search(p, lower) for p in plan_markers):
        return "plan"

    # Tool / execution tasks -> ToolUser
    tool_markers = [
        r"\btool\b", r"\brun\s+command\b", r"\bexecute\s+script\b",
        r"\bfetch\s+url\b", r"\bdownload\b", r"\blist\s+files\b",
    ]
    if any(re.search(p, lower) for p in tool_markers):
        return "tool"

    return "synthesize"


def _semantic_detect_intent(text: str, threshold: float = 0.55) -> Optional[str]:
    """Classify user intent via vector cosine similarity against exemplar embeddings.

    Returns the highest-scoring intent if similarity exceeds ``threshold``,
    or None if embeddings are unavailable or confidence is below threshold.
    """
    if not text or not text.strip():
        return None
    try:
        try:
            from vault.core import _get_embedding
        except ImportError:
            # Intentional fallback: use legacy memory_vault when modular vault is not yet imported
            from memory_vault import _get_embedding
        query_emb = _get_embedding(text)
        if not query_emb:
            return None
    except (OSError, ValueError, RuntimeError, TypeError, KeyError):
        return None

    exemplars = _get_exemplar_embeddings()
    if not exemplars:
        return None

    best_intent = None
    best_score = -1.0

    for intent, emb_list in exemplars.items():
        for exemplar_emb in emb_list:
            score = _vector_cosine_similarity(query_emb, exemplar_emb)
            if score > best_score:
                best_score = score
                best_intent = intent

    if best_intent and best_score >= threshold:
        return best_intent
    return None


def _detect_intent(text: str, use_embeddings: bool = True) -> str:
    """Classify user input into a routing bucket for the orchestrator.

    Uses a two-tier hybrid classification pipeline:
    1. Keyword heuristic for high-precision, immediate matching.
    2. Vector embedding cosine similarity against persona exemplars for
       semantic understanding of natural language prompts.
    3. Fallback to 'synthesize' when no specific persona matches.
    """
    keyword_intent = _keyword_detect_intent(text)
    if keyword_intent != "synthesize":
        return keyword_intent

    if use_embeddings:
        semantic_intent = _semantic_detect_intent(text)
        if semantic_intent:
            return semantic_intent

    return "synthesize"


def router(text: str, *, model: str = None) -> str:
    """Run the orchestrator: classify intent, dispatch to the model.

    Flow for a code task:
        user text -> _detect_intent -> "code" -> CoderAgent -> model
        result -> SynthesizerAgent -> unified response

    For other intents the router maps to the matching persona and runs the
    same dispatch, then hands the raw output to the Synthesizer to assemble
    a coherent final answer.
    """
    model = model or CONFIG.get("model_name", "")

    intent = _detect_intent(text)
    logger.info("router: intent=%s text=%r", intent, text)

    # 1) Persona dispatch (code -> Coder, research -> Researcher, ...)
    persona = {
        "code": "Coder",
        "research": "Researcher",
        "audit": "Auditor",
        "plan": "Planner",
        "tool": "ToolUser",
        "synthesize": "Orchestrator",
    }.get(intent, "Synthesizer")

    # When the user just wants a synthesis, use the Orchestrator/Synthesizer.
    if persona == "ToolUser":
        agent = ToolUserAgent(model=model)
    else:
        agent = SubAgent(persona=persona, model=model)
    raw = agent.execute(text)

    # 2) Synthesize the result into a coherent response (always, unless it
    #    is already a finished code/path output).
    if intent == "synthesize":
        return raw

    synths = SubAgent(persona="Synthesizer", model=model)
    synthesis = synths.execute(
        f"Source text: {text}\n\nRaw output from {persona}:\n{raw}"
    )

    return synthesis if synthesis else raw


def format_mode2_canvas(mode2_result: dict, registry: Optional[dict] = None) -> str:
    """Format Mode 2 sub-agent verification result for rich Conversational Canvas display."""
    from tabs.canvas_renderer import CanvasBlockRenderer
    reg = registry if registry is not None else {}
    plan = mode2_result.get("plan", "")
    code = mode2_result.get("code", "")
    audit = mode2_result.get("audit", "")
    retries = mode2_result.get("retries", 0)

    html_parts = []
    if plan:
        html_parts.append(
            "<div style='border: 1px solid rgba(59, 130, 246, 0.3); border-radius: 6px; padding: 6px; margin: 4px 0; background: rgba(59, 130, 246, 0.05);'>"
            "<b style='color: #60A5FA;'>📋 Execution Plan</b><br>"
            f"<div style='font-size: 9.5pt; color: #CBD5E1; margin-top: 4px;'>{CanvasBlockRenderer.render_assistant_content(plan, reg)}</div>"
            "</div>"
        )
    if code:
        html_parts.append(CanvasBlockRenderer.render_assistant_content(code, reg))
    status = mode2_result.get("status", "approved")
    color = "#10B981" if status == "approved" else "#EF4444"
    icon = "✅" if status == "approved" else "❌"
    html_parts.append(
        f"<div style='border-left: 3px solid {color}; padding: 4px 8px; margin: 6px 0; background: rgba(16, 185, 129, 0.05);'>"
        f"<b style='color: {color};'>{icon} Auditor Verdict: {status.upper()}</b> (retries: {retries})<br>"
        f"<div style='font-size: 9pt; color: #94A3B8; margin-top: 2px;'>{CanvasBlockRenderer.render_assistant_content(audit, reg)}</div>"
        "</div>"
    )
    return "".join(html_parts)
