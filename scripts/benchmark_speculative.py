#!/usr/bin/env python3
"""scripts/benchmark_speculative.py — Speculative Drafting Benchmark Harness.

Measures latency, token throughput, draft acceptance, and speedup across
single-pass vs decoupled speculative drafting configurations.

Usage:
    python scripts/benchmark_speculative.py --mock --iterations 3
    python scripts/benchmark_speculative.py --draft-model qwen2.5-0.5b --verifier-model llama-3.1-8b
"""

from __future__ import annotations

import argparse
import difflib
import json
import os
import sys
import time
from typing import Any, Dict, List
from unittest.mock import MagicMock, patch

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from config import CONFIG
from logging_config import get_logger
from services.speculative_service import SpeculativeDraftEngine

logger = get_logger(name="SpeculativeBenchmark")

DEFAULT_BENCHMARK_PROMPT = (
    "Write a high-performance Python function with type hints to compute "
    "the Levenshtein distance between two strings using dynamic programming with O(min(N, M)) memory."
)


class MockBenchmarkProvider:
    """Simulated local LLM provider for synthetic performance benchmarks."""

    def __init__(self, name: str, token_latency_ms: float = 10.0, output_tokens: int = 120) -> None:
        self.name = name
        self.token_latency_ms = token_latency_ms
        self.output_tokens = output_tokens

    def chat_completion(self, messages: list, model: str = "", **kwargs: Any) -> Dict[str, Any]:
        time.sleep((self.token_latency_ms * self.output_tokens) / 1000.0)
        content = (
            "def levenshtein_distance(s1: str, s2: str) -> int:\n"
            "    if len(s1) < len(s2):\n"
            "        return levenshtein_distance(s2, s1)\n"
            "    if not s2:\n"
            "        return len(s1)\n"
            "    previous_row = list(range(len(s2) + 1))\n"
            "    for i, c1 in enumerate(s1):\n"
            "        current_row = [i + 1]\n"
            "        for j, c2 in enumerate(s2):\n"
            "            insertions = previous_row[j + 1] + 1\n"
            "            deletions = current_row[j] + 1\n"
            "            substitutions = previous_row[j] + (c1 != c2)\n"
            "            current_row.append(min(insertions, deletions, substitutions))\n"
            "        previous_row = current_row\n"
            "    return previous_row[-1]\n"
        )
        return {"content": content, "tokens": self.output_tokens}


def compute_acceptance_ratio(draft_text: str, final_text: str) -> float:
    """Compute token-level similarity ratio between draft and final text."""
    if not draft_text or not final_text:
        return 0.0
    matcher = difflib.SequenceMatcher(None, draft_text.split(), final_text.split())
    return round(matcher.ratio() * 100.0, 1)


def run_benchmark(
    iterations: int = 3,
    prompt: str = DEFAULT_BENCHMARK_PROMPT,
    mock: bool = False,
    draft_model: str = "qwen2.5-0.5b",
    verifier_model: str = "llama-3.1-8b",
    draft_provider: str = "local_llm",
    verifier_provider: str = "local_llm",
) -> Dict[str, Any]:
    """Execute comparative benchmark runs."""
    print("=" * 65)
    print("  KokertechAI — Speculative Drafting Benchmark Harness")
    print("=" * 65)
    print(f"Iterations:        {iterations}")
    print(f"Mode:              {'Synthetic Mock' if mock else 'Live Provider'}")
    print(f"Draft Target:      {draft_model} ({draft_provider})")
    print(f"Verifier Target:   {verifier_model} ({verifier_provider})")
    print("-" * 65)

    engine = SpeculativeDraftEngine(
        default_draft_model=draft_model,
        default_verifier_model=verifier_model,
    )

    baseline_latencies: List[float] = []
    speculative_latencies: List[float] = []
    acceptance_ratios: List[float] = []
    bypassed: bool = False

    def mock_get_provider(name: str):
        if name == "mock_draft" or "draft" in name or "0.5b" in draft_model:
            return MockBenchmarkProvider("mock_draft", token_latency_ms=2.0, output_tokens=80)
        return MockBenchmarkProvider("mock_verifier", token_latency_ms=8.0, output_tokens=100)

    patcher = None
    if mock:
        patcher = patch("services.speculative_service.get_provider", side_effect=mock_get_provider)
        patcher.start()

    try:
        # Phase 1: Baseline Single-Pass Verifier Benchmarking
        print("[1/3] Benchmarking Baseline Single-Pass Verifier...")
        with patch.dict(CONFIG, {"speculative_drafting_enabled": False}):
            for i in range(iterations):
                t0 = time.perf_counter()
                res = engine.draft_and_verify(
                    prompt=prompt,
                    verifier_model=verifier_model,
                    verifier_provider=verifier_provider,
                )
                dt = (time.perf_counter() - t0) * 1000.0
                baseline_latencies.append(dt)
                print(f"  - Run {i+1}: {dt:.1f} ms (output length: {len(res['final'])} chars)")

        # Phase 2: Speculative Drafting Benchmarking
        print("\n[2/3] Benchmarking Decoupled Speculative Drafting...")
        with patch.dict(
            CONFIG,
            {
                "speculative_drafting_enabled": True,
                "speculative_draft_model": draft_model,
                "model_name": verifier_model,
                "speculative_draft_provider": draft_provider,
                "speculative_verifier_provider": verifier_provider,
            },
        ):
            for i in range(iterations):
                t0 = time.perf_counter()
                res = engine.draft_and_verify(
                    prompt=prompt,
                    draft_model=draft_model,
                    verifier_model=verifier_model,
                    draft_provider=draft_provider,
                    verifier_provider=verifier_provider,
                )
                dt = (time.perf_counter() - t0) * 1000.0
                speculative_latencies.append(dt)
                acc = compute_acceptance_ratio(res.get("draft", ""), res.get("final", ""))
                acceptance_ratios.append(acc)
                print(
                    f"  - Run {i+1}: {dt:.1f} ms | Draft: {len(res.get('draft', ''))} chars | "
                    f"Final: {len(res.get('final', ''))} chars | Acceptance: {acc}%"
                )

        # Phase 3: RAM Guard Verification
        print("\n[3/3] Verifying RAM Guard (>90% threshold bypass)...")
        with patch("psutil.virtual_memory") as mock_vm:
            mock_vm.return_value = MagicMock(percent=95.0)
            with patch.dict(CONFIG, {"speculative_drafting_enabled": True}):
                res = engine.draft_and_verify(
                    prompt=prompt,
                    draft_model=draft_model,
                    verifier_model=verifier_model,
                )
                bypassed = res.get("verified") is False and res.get("draft") == ""
                print(f"  - High RAM bypass verified: {bypassed}")

    finally:
        if patcher:
            patcher.stop()

    avg_baseline = sum(baseline_latencies) / len(baseline_latencies) if baseline_latencies else 0.0
    avg_speculative = sum(speculative_latencies) / len(speculative_latencies) if speculative_latencies else 0.0
    avg_acceptance = sum(acceptance_ratios) / len(acceptance_ratios) if acceptance_ratios else 0.0
    speedup = (avg_baseline / avg_speculative) if avg_speculative > 0 else 1.0

    summary = {
        "iterations": iterations,
        "mock_mode": mock,
        "draft_target": f"{draft_model} ({draft_provider})",
        "verifier_target": f"{verifier_model} ({verifier_provider})",
        "avg_baseline_ms": round(avg_baseline, 1),
        "avg_speculative_ms": round(avg_speculative, 1),
        "speedup_ratio": round(speedup, 2),
        "avg_acceptance_ratio": round(avg_acceptance, 1),
        "ram_guard_bypassed": bool(bypassed),
    }

    print("\n" + "=" * 65)
    print("  BENCHMARK RESULTS SUMMARY")
    print("=" * 65)
    print(f"Baseline Average Latency:    {avg_baseline:.1f} ms")
    print(f"Speculative Average Latency: {avg_speculative:.1f} ms")
    print(f"Effective Speedup Multiplier:{speedup:.2f}x")
    print(f"Draft Token Acceptance:      {avg_acceptance:.1f}%")
    ram_status = (
        "Confirmed (>90% RAM triggers single-pass)"
        if bypassed
        else "FAILED (RAM guard did not bypass draft)"
    )
    print(f"Safety RAM Guard Bypassed:   {ram_status}")
    print("=" * 65)

    return summary


def main():
    parser = argparse.ArgumentParser(description="Speculative Drafting Benchmark Harness")
    parser.add_argument("--iterations", "-n", type=int, default=3, help="Benchmark run iterations")
    parser.add_argument("--mock", action="store_true", help="Run with synthetic mock provider")
    parser.add_argument("--prompt", "-p", type=str, default=DEFAULT_BENCHMARK_PROMPT, help="Prompt text")
    parser.add_argument("--draft-model", default="qwen2.5-0.5b", help="Draft model name")
    parser.add_argument("--verifier-model", default="llama-3.1-8b", help="Verifier model name")
    parser.add_argument("--draft-provider", default="local_llm", help="Draft provider name")
    parser.add_argument("--verifier-provider", default="local_llm", help="Verifier provider name")
    parser.add_argument("--json", action="store_true", help="Output summary in JSON format")
    args = parser.parse_args()

    results = run_benchmark(
        iterations=args.iterations,
        prompt=args.prompt,
        mock=args.mock,
        draft_model=args.draft_model,
        verifier_model=args.verifier_model,
        draft_provider=args.draft_provider,
        verifier_provider=args.verifier_provider,
    )

    if args.json:
        print(json.dumps(results, indent=2))


if __name__ == "__main__":
    main()
