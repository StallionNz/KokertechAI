"""services.prompt_pipeline — Composable middleware pipeline for prompt assembly [REW-12].

Provides a clean filter-chain architecture decoupling prompt assembly from
kokertechController.py:
- PromptContext: Strongly typed prompt state container.
- PromptFilter: Abstract base filter protocol.
- BudgetTruncator: Context window character/token budgeting and newline-aware truncation.
- PersonaFilter: Agent behavior contract injection and YAML/blockquote stripping.
- MemoryFilter: Memory metric stripping and structured context/KV-cache separation.
- ToolSchemaFilter: Progressive disclosure tool schema injection and bias feedback.
- PromptPipeline: Sequencer executing filters and assembling chat messages.
"""

from __future__ import annotations

import os
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from config import CONFIG
from logging_config import get_logger

logger = get_logger("PromptPipeline")

_METRIC_RE = re.compile(
    r'\s*\((?:importance=\d+(?:\.\d+)?(?:,\s*score=[\d\.]+)?|score=[\d\.]+(?:,\s*importance=\d+(?:\.\d+)?)?)\)',
    flags=re.IGNORECASE,
)
_BRACKET_METRIC_RE = re.compile(
    r'\s*\[(?:METRIC:[^\]\r\n]*|importance=\d+(?:\.\d+)?|score=[\d\.]+)(?:\]|(?=\r?\n)|$)',
    flags=re.IGNORECASE,
)
_THINK_RE = re.compile(r'<think(?:ing)?>.*?</think(?:ing)?>\s*', flags=re.DOTALL | re.IGNORECASE)


@dataclass
class PromptContext:
    """Encapsulates all mutable state for system prompt and context assembly."""

    system_prompt: str = ""
    persona: str = ""
    user_profile: str = ""
    episodic_context: str = ""
    weighted_episodic: str = ""
    long_term_context: str = ""
    scbe_text: str = ""
    growth_text: str = ""
    past_summary: str = ""
    user_query: str = ""
    bias_feedback: str = ""
    extra_sys_ctx: str = ""
    context_text: str = ""
    dynamic_context_text: str = ""
    budget_chars: int = 4096
    contract_cap: int = 2500
    active_agent: str = ""
    workspace: str = ""
    freeform: bool = False
    static_prefix: bool = True
    metadata: Dict[str, Any] = field(default_factory=dict)


class PromptFilter(ABC):
    """Abstract base class for all prompt assembly filters."""

    @abstractmethod
    def apply(self, ctx: PromptContext) -> PromptContext:
        """Process and mutate or return updated PromptContext."""
        ...


class BudgetTruncator(PromptFilter):
    """Context window character budget defense with clean line-boundary truncation."""

    @staticmethod
    def truncate_text(
        text: str,
        max_chars: int,
        suffix: str = "\n... [TRUNCATED FOR CONTEXT BUDGET]",
    ) -> str:
        """Adaptively truncate text at the last newline boundary before max_chars."""
        if not text or len(text) <= max_chars:
            return text
        trimmed = text[:max_chars]
        last_nl = trimmed.rfind("\n")
        if last_nl > max_chars // 2:
            trimmed = trimmed[:last_nl]
        return trimmed + suffix

    def apply(self, ctx: PromptContext) -> PromptContext:
        """Enforce character budget limits across context_text and prompt."""
        if ctx.budget_chars <= 0:
            return ctx

        total_chars = len(ctx.system_prompt) + len(ctx.context_text)
        if total_chars > ctx.budget_chars:
            avail_for_ctx = max(200, ctx.budget_chars - len(ctx.system_prompt))
            if len(ctx.context_text) > avail_for_ctx:
                ctx.context_text = self.truncate_text(ctx.context_text, avail_for_ctx)
                logger.debug(
                    "BudgetTruncator: context_text truncated to %d chars (budget: %d)",
                    len(ctx.context_text),
                    ctx.budget_chars,
                )
        return ctx


class PersonaFilter(PromptFilter):
    """Agent contract injection filter loading and adapting agent behavioral contracts."""

    _AGENT_FILES = {
        "Kokertech": "Kokertech.agent.md",
        "Buffy": "Buffy.agent.md",
    }

    def __init__(
        self,
        active_agent: Optional[str] = None,
        workspace: Optional[str] = None,
        contract_cap: Optional[int] = None,
    ) -> None:
        self.active_agent = active_agent
        self.workspace = workspace
        self.contract_cap = contract_cap

    def apply(self, ctx: PromptContext) -> PromptContext:
        """Inject agent behavior contract if enabled in configuration."""
        if not CONFIG.get("god_reviewer_contract", True):
            return ctx

        agent_name = self.active_agent or ctx.active_agent or CONFIG.get("active_agent", "Kokertech")
        agent_file = self._AGENT_FILES.get(agent_name, f"{agent_name}.agent.md")
        from config import WORKSPACE_DIR, _resolve_bundled_dir
        custom_ws = self.workspace or ctx.workspace

        try:
            if custom_ws:
                contract_path = os.path.join(custom_ws, "agent", agent_file)
                if not os.path.exists(contract_path):
                    bundled_candidate = os.path.join(_resolve_bundled_dir("agent"), agent_file)
                    if (
                        WORKSPACE_DIR
                        and os.path.normcase(os.path.abspath(custom_ws))
                        == os.path.normcase(os.path.abspath(WORKSPACE_DIR))
                        and os.path.exists(bundled_candidate)
                    ):
                        contract_path = bundled_candidate
            else:
                contract_path = os.path.join(_resolve_bundled_dir("agent"), agent_file)
            if not os.path.exists(contract_path):
                logger.debug("Agent contract not found: %s", contract_path)
                return ctx

            with open(contract_path, "r", encoding="utf-8") as f:
                raw = f.read()

            # Strip YAML frontmatter (between first two --- delimiters)
            if raw.startswith("---"):
                second = raw.find("---", 3)
                if second != -1:
                    raw = raw[second + 3:].lstrip()

            # Strip blockquotes before the first heading (changelog + project context)
            lines = raw.split("\n")
            body_lines = []
            found_heading = False
            for line in lines:
                if not found_heading and line.startswith("## "):
                    found_heading = True
                if found_heading:
                    body_lines.append(line)
                elif not line.startswith("> ") and line.strip() != "":
                    found_heading = True
                    body_lines.append(line)

            body = "\n".join(body_lines).strip()
            if not body:
                return ctx

            # Compute remaining contract budget
            safety_buf = int(CONFIG.get("contract_safety_buffer", 1500))
            avail_contract = ctx.budget_chars - len(ctx.system_prompt) - safety_buf
            cap = self.contract_cap if self.contract_cap is not None else ctx.contract_cap
            if avail_contract <= 0:
                logger.debug("PersonaFilter: Contract budget exhausted (avail=%d); skipping injection", avail_contract)
                return ctx

            max_chars = min(cap, avail_contract)
            if len(body) > max_chars:
                body = BudgetTruncator.truncate_text(body, max_chars)

            contract_block = f"\n\n[AGENT CONTRACT: {agent_name}]\n{body}\n[END AGENT CONTRACT]"
            ctx.system_prompt += contract_block
            logger.info("Agent contract injected: %s", agent_name)
        except (OSError, ValueError, UnicodeDecodeError, KeyError) as exc:
            logger.debug("Agent contract injection skipped: %s", exc)

        return ctx


class MemoryFilter(PromptFilter):
    """Memory metric cleaning and structured context assembly filter."""

    _EPISODIC_EMPTY = {
        "no episodic journal available.",
        "no episodic journal entries yet.",
        "no actionable data in response",
        "no actionable data (empty arrays)",
    }

    _CONTEXT_EMPTY = {
        "no prior history found.",
        "no relevant memories found.",
    }

    @staticmethod
    def clean_memory_metrics(text: str) -> str:
        """Strip raw database importance/score metrics from memory context before LLM injection."""
        if not text:
            return ""
        cleaned = _METRIC_RE.sub('', text)
        return _BRACKET_METRIC_RE.sub('', cleaned).strip()

    @staticmethod
    def strip_thinking_blocks(text: str) -> str:
        """Strip <think>...</think> chain-of-thought blocks from summaries."""
        if not text:
            return ""
        return _THINK_RE.sub('', text).strip()

    def build_dynamic_context_text(
        self,
        weighted_episodic: str,
        long_term_context: str,
        bias_feedback: str = "",
    ) -> str:
        """Build the per-turn dynamic retrieval block placed before the latest user query."""
        clean_episodic = self.clean_memory_metrics(weighted_episodic)
        clean_context = self.clean_memory_metrics(long_term_context)

        parts = []
        if clean_episodic and clean_episodic.strip().lower() not in self._EPISODIC_EMPTY:
            parts.append(f"[TOP RELEVANT ENTRIES]\n{clean_episodic}")
        if clean_context and clean_context.strip().lower() not in self._CONTEXT_EMPTY:
            parts.append(f"[LONG-TERM MEMORY]\n{clean_context}")
        if bias_feedback and bias_feedback.strip():
            parts.append(bias_feedback.strip())

        return (
            ("[INTERNAL CONTEXT - DO NOT REPEAT IN OUTPUT]\n" + "\n\n".join(parts))
            if parts
            else ""
        )

    def apply(self, ctx: PromptContext) -> PromptContext:
        """Clean memory blocks and assemble context_text and dynamic_context_text."""
        raw_summary = ctx.past_summary if isinstance(ctx.past_summary, str) else ""
        past_summary = (
            self.strip_thinking_blocks(raw_summary).strip()
            if ctx.freeform
            else raw_summary.strip()
        )
        clean_episodic_ctx = self.clean_memory_metrics(ctx.episodic_context)
        clean_weighted = self.clean_memory_metrics(ctx.weighted_episodic)
        clean_context = self.clean_memory_metrics(ctx.long_term_context)

        if not ctx.static_prefix:
            ctx.context_text = (
                f"[AGENT INITIALIZATION]\n{ctx.persona}\n\n"
                f"[PERSONAL IDENTITY LAYER (PIL)]\n{ctx.user_profile}\n\n"
                f"[PAST CONTEXT SUMMARY]\n{past_summary}\n\n"
                f"[EPISODIC JOURNAL (Recent Session Summaries)]\n{clean_episodic_ctx}\n\n"
                f"[TOP RELEVANT ENTRIES (weighted by importance + topic match)]\n{clean_weighted}\n\n"
                f"[LONG-TERM MEMORY]\n{clean_context}\n\n"
                f"[SELF-CONSISTENT BIAS ENGINE (SCBE)]\n{ctx.scbe_text}\n\n"
                f"[GROWTH ARC TIMELINE]\n{ctx.growth_text}"
            )
            ctx.dynamic_context_text = ""
        else:
            ctx.context_text = (
                f"[AGENT INITIALIZATION]\n{ctx.persona}\n\n"
                f"[PERSONAL IDENTITY LAYER (PIL)]\n{ctx.user_profile}\n\n"
                f"[PAST CONTEXT SUMMARY]\n{past_summary}\n\n"
                f"[EPISODIC JOURNAL (Recent Session Summaries)]\n{clean_episodic_ctx}\n\n"
                f"[SELF-CONSISTENT BIAS ENGINE (SCBE)]\n{ctx.scbe_text}\n\n"
                f"[GROWTH ARC TIMELINE]\n{ctx.growth_text}"
            )
            if ctx.extra_sys_ctx:
                ctx.context_text += ctx.extra_sys_ctx
            ctx.dynamic_context_text = self.build_dynamic_context_text(
                clean_weighted,
                clean_context,
                bias_feedback=ctx.bias_feedback,
            )

        return ctx


class ToolSchemaFilter(PromptFilter):
    """Progressive tool disclosure and schema injection filter."""

    def __init__(
        self,
        prompt_service: Optional[Any] = None,
        plugin_registry: Optional[Any] = None,
    ) -> None:
        self.prompt_service = prompt_service
        self.plugin_registry = plugin_registry

    def apply(self, ctx: PromptContext) -> PromptContext:
        """Inject cognitive loop biases and progressive tool disclosure schemas."""
        # Non-static prefix bias feedback injection
        if ctx.bias_feedback and not ctx.static_prefix:
            ctx.system_prompt += ctx.bias_feedback
            if "log" in ctx.metadata:
                ctx.metadata["log"]("Injected recent biases (cognitive loop)")
            else:
                logger.debug("ToolSchemaFilter: Injected non-static bias feedback")

        # Progressive disclosure tool schemas
        prompt_svc = self.prompt_service
        if prompt_svc is None:
            try:
                from services.prompt_service import PromptService
                prompt_svc = PromptService()
                self.prompt_service = prompt_svc
            except (ImportError, OSError):
                prompt_svc = None

        registry = self.plugin_registry
        if registry is None:
            try:
                import plugin_registry
                registry = plugin_registry.registry
            except (ImportError, AttributeError):
                registry = None

        if prompt_svc is not None and registry is not None:
            log_cb = ctx.metadata.get("log") or (lambda msg: logger.debug("ToolSchemaFilter: %s", msg))
            try:
                ctx.system_prompt = prompt_svc.inject_progressive_disclosure(
                    ctx.system_prompt,
                    registry,
                    log=log_cb,
                    user_query=ctx.user_query,
                )
            except (AttributeError, TypeError, OSError) as exc:
                logger.debug("ToolSchemaFilter injection skipped: %s", exc)

        return ctx


class PromptPipeline:
    """Ordered filter pipeline for prompt construction, budgeting, and message assembly."""

    def __init__(self, filters: Optional[Sequence[PromptFilter]] = None) -> None:
        if filters is not None:
            self.filters: List[PromptFilter] = list(filters)
        else:
            self.filters = [
                PersonaFilter(),
                ToolSchemaFilter(),
                MemoryFilter(),
                BudgetTruncator(),
            ]

    def add_filter(self, filter_: PromptFilter) -> PromptPipeline:
        """Append a filter to the end of the pipeline and return self for chaining."""
        self.filters.append(filter_)
        return self

    def process(self, ctx: PromptContext) -> PromptContext:
        """Execute all filters sequentially across the given PromptContext."""
        for flt in self.filters:
            try:
                ctx = flt.apply(ctx)
            except (OSError, ValueError, RuntimeError, TypeError, KeyError) as exc:
                logger.warning("Prompt filter %s failed: %s", type(flt).__name__, exc)
        return ctx

    def assemble_messages(
        self,
        ctx: PromptContext,
        history: Optional[List[Dict[str, Any]]] = None,
        msg_cap: int = 1500,
    ) -> List[Dict[str, str]]:
        """Assemble the final list of chat messages for provider transmission."""
        system_content = f"{ctx.system_prompt}\n\n{ctx.context_text}".strip()
        messages: List[Dict[str, str]] = [{"role": "system", "content": system_content}]

        if history:
            for item in history:
                if not isinstance(item, dict):
                    continue
                role = item.get("role", "user")
                content = item.get("content", "")
                if isinstance(content, list):
                    # Multimodal turn: keep only the text parts for capping.
                    content = " ".join(
                        str(part.get("text", "")) for part in content
                        if isinstance(part, dict) and part.get("type") == "text"
                    )
                elif not isinstance(content, str):
                    content = "" if content is None else str(content)
                if msg_cap and len(content) > msg_cap:
                    content = content[:msg_cap] + "..."
                messages.append({"role": role, "content": content})

        if ctx.static_prefix and ctx.dynamic_context_text and messages and messages[-1].get("role") == "user":
            user_query = messages[-1]["content"]
            messages[-1]["content"] = f"{ctx.dynamic_context_text}\n\n{user_query}".strip()

        return messages

    def run(
        self,
        ctx: PromptContext,
        history: Optional[List[Dict[str, Any]]] = None,
        msg_cap: int = 1500,
    ) -> Tuple[PromptContext, List[Dict[str, str]]]:
        """Convenience method to execute filter pipeline and assemble final messages."""
        processed_ctx = self.process(ctx)
        messages = self.assemble_messages(processed_ctx, history=history, msg_cap=msg_cap)
        return processed_ctx, messages
