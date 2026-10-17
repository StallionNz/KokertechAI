#!/usr/bin/env python3
"""scaffold_sprint4.py — Scaffold Sprint 4 development tracks in conductor/tracks/."""

import json
from datetime import datetime, timezone
from pathlib import Path

root = Path(__file__).resolve().parent.parent
tracks_dir = root / "conductor" / "tracks"
tracks_dir.mkdir(parents=True, exist_ok=True)
now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

tracks_data = [
    {
        "id": "test_prompt_service_coverage_20261018",
        "type": "quality",
        "title": "PromptService Dedicated Test Suite",
        "desc": "Author comprehensive unit tests for services/prompt_service.py covering progressive disclosure, tool schemas, parsing, and tag extraction.",
        "spec": """# Specification: PromptService Unit Test Suite

## Overview
Author comprehensive unit tests for `services/prompt_service.py` to ensure high-fidelity testing of progressive tool disclosure, TTL eviction counters, structured XML/regex parsing, and tool call extraction.

## Functional Scope
- `test_progressive_disclosure_lifecycle`: Register tool requests (`<<LOAD_TOOLS:...>>`), assert pending categories, decay TTL, and verify eviction on expiration.
- `test_inject_progressive_disclosure`: Verify tool schemas injected into system prompt properly formatted with JSON.
- `test_parse_ai_structured`: Test XML parsing with `<thinking>` and `<final_output>` tags, regex fallback for unclosed tags, and command extraction.
- `test_parse_ai_freeform`: Test freeform mode with embedded JSON actions and plain text.
- `test_parse_tool_calls`: Test `<<TOOL_CALL:...>>` extraction, JSON parsing, error tolerance on malformed payloads.
""",
        "plan": """# Implementation Plan: PromptService Unit Test Suite

## Phase 1: Test Implementation
- [ ] Author `tests/test_prompt_service.py` covering all core PromptService methods.
- [ ] Test progressive disclosure register, decay, finalize, and category combinations.
- [ ] Test structured XML and freeform AI parsing modes.
- [ ] Test tool call extraction and error resilience.

## Phase 2: Verification
- [ ] Run `python -m pytest tests/test_prompt_service.py`.
- [ ] Verify zero regressions across all 12 pre-flight quality gates.
""",
    },
    {
        "id": "test_history_service_coverage_20261018",
        "type": "quality",
        "title": "HistoryService Dedicated Test Suite",
        "desc": "Author comprehensive unit tests for services/history_service.py covering thread-safe history mutation, model-aware dynamic cap, summarization eviction, and file persistence.",
        "spec": """# Specification: HistoryService Unit Test Suite

## Overview
Author dedicated unit tests for `services/history_service.py` verifying thread-safe conversation history management, model-aware dynamic message cap scaling, summarization and memory eviction, and disk serialization.

## Functional Scope
- `test_history_append_and_snapshot`: Thread-safe append and shallow copy operations.
- `test_dynamic_cap_and_truncation`: Verify 4x scaling multiplier for large-context model tags (qwen, llama3.1, claude, etc.) vs standard models.
- `test_pop_last_user`: Safely dropping trailing user turn.
- `test_wipe_memory_and_load_summary`: Verify clean reset and disk persistence roundtrips for summary files.
- `test_summarize_and_evict`: Verify eviction logic under memory limits with mock provider summarization.
""",
        "plan": """# Implementation Plan: HistoryService Unit Test Suite

## Phase 1: Test Implementation
- [ ] Author `tests/test_history_service.py` with mock workspace and provider dependencies.
- [ ] Test append, snapshot, pop, and wipe under thread locks.
- [ ] Test model-aware dynamic cap calculation and message truncation.
- [ ] Test summarization and eviction pipeline.

## Phase 2: Verification
- [ ] Run `python -m pytest tests/test_history_service.py`.
- [ ] Verify zero quality gate regressions.
""",
    },
    {
        "id": "test_skill_service_coverage_20261018",
        "type": "quality",
        "title": "SkillService Dedicated Test Suite",
        "desc": "Author comprehensive unit tests for services/skill_service.py covering workspace policy injection, fallbacks, and singleton reset.",
        "spec": """# Specification: SkillService Unit Test Suite

## Overview
Author dedicated unit tests for `services/skill_service.py` verifying skill policy discovery from `.blackbox/skills/`, delimiter safety, fallback behavior when skills are missing or empty, and singleton lifecycle management.

## Functional Scope
- `test_inject_skill_policy_success`: Appending `[SKILL POLICY: <name>]` block with valid `SKILL.md` content.
- `test_inject_skill_policy_missing_or_empty`: Prompt returned untouched when skill directory or file is missing or whitespace-only.
- `test_delimiter_safety`: Verify existing delimiters are safely handled and wrapped.
- `test_singleton_and_reset`: Verify `get_skill_service()` returns cached instance and `_reset_skill_service_for_tests()` cleans state safely.
""",
        "plan": """# Implementation Plan: SkillService Unit Test Suite

## Phase 1: Test Implementation
- [ ] Author `tests/test_skill_service.py`.
- [ ] Test skill injection with mock filesystem.
- [ ] Test fallback when skill file is missing, empty, or unreadable.
- [ ] Test singleton access and reset pattern.

## Phase 2: Verification
- [ ] Run `python -m pytest tests/test_skill_service.py`.
- [ ] Verify zero quality gate regressions.
""",
    },
    {
        "id": "test_provider_service_coverage_20261018",
        "type": "quality",
        "title": "ProviderService Dedicated Test Suite",
        "desc": "Author comprehensive unit tests for services/provider_service.py covering token budgeting, sentinel responses, and fallback chains.",
        "spec": """# Specification: ProviderService Unit Test Suite

## Overview
Author dedicated unit tests for `services/provider_service.py` covering model token budgeting tables (Decision 8 Layer B), post-flight sentinel response detection (Layer C), JSON cache TTL eviction, and provider fallback execution.

## Functional Scope
- `test_model_input_budget`: Tag-matching order and fallback token budgets (qwen2.5-0.5b -> 1024, llama3.1 -> 8192, default -> 4096).
- `test_is_sentinel_response`: Detection of empty, truncated, or error responses.
- `test_json_cache_ttl`: Fast caching and TTL expiration for `app_settings.json` and identity configs.
- `test_execute_with_fallback`: Fallback dispatch when primary provider raises exceptions.
""",
        "plan": """# Implementation Plan: ProviderService Unit Test Suite

## Phase 1: Test Implementation
- [ ] Author `tests/test_provider_service.py`.
- [ ] Test token budgeting matching hierarchy.
- [ ] Test sentinel response detection.
- [ ] Test JSON caching with mock timestamps.
- [ ] Test provider fallback dispatch.

## Phase 2: Verification
- [ ] Run `python -m pytest tests/test_provider_service.py`.
- [ ] Verify zero quality gate regressions.
""",
    },
    {
        "id": "benchmark_speculative_drafting_20261018",
        "type": "feature",
        "title": "Speculative Drafting Benchmark Harness",
        "desc": "Author a benchmark harness in scripts/benchmark_speculative.py measuring latency, acceptance rate, RAM guard thresholds, and speedup multipliers.",
        "spec": """# Specification: Speculative Drafting Benchmark Harness

## Overview
Author `scripts/benchmark_speculative.py` to evaluate the performance of the newly decoupled `SpeculativeDraftEngine` (`services/speculative_service.py`). Measure token latency, acceptance ratios, RAM guard bypass behavior, and speedup across single vs dual provider configurations.

## Functional Scope
- CLI arguments: `--draft-provider`, `--verifier-provider`, `--iterations`, `--mock`, `--prompt`.
- Measure latency (ms), drafted tokens, verified tokens, acceptance count, and effective speedup.
- Test memory guard bypass when simulated RAM exceeds threshold (>90%).
- Output structured Markdown and JSON benchmark summary reports.
""",
        "plan": """# Implementation Plan: Speculative Drafting Benchmark Harness

## Phase 1: Benchmark Harness Implementation
- [ ] Create `scripts/benchmark_speculative.py`.
- [ ] Implement synthetic and mock provider benchmark runners.
- [ ] Compute metrics: draft time, verification time, speedup ratio, acceptance percentage.
- [ ] Add CLI flags and output formatting.

## Phase 2: Verification
- [ ] Run `python scripts/benchmark_speculative.py --mock --iterations 3`.
- [ ] Verify zero quality gate regressions.
""",
    },
]

for t in tracks_data:
    tdir = tracks_dir / t["id"]
    tdir.mkdir(parents=True, exist_ok=True)
    meta = {
        "track_id": t["id"],
        "type": t["type"],
        "status": "in_progress",
        "created_at": now_iso,
        "updated_at": now_iso,
        "description": t["desc"],
        "notes": "Scaffolded for Sprint 4.",
    }
    (tdir / "metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    (tdir / "spec.md").write_text(t["spec"].strip() + "\n", encoding="utf-8")
    (tdir / "plan.md").write_text(t["plan"].strip() + "\n", encoding="utf-8")
    print(f"Scaffolded track: {t['id']}")

print("Sprint 4 scaffolding complete.")
