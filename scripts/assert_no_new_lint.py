#!/usr/bin/env python3
"""
assert_no_new_lint.py — Gate 7: static-analysis drift gate (Sprint 19.8).

Runs ``ruff check`` with the project rule set (ruff.toml) and fails only on
violations NOT present in ``scripts/lint_baseline.json``. Existing debt is
baselined (triaged on touch); NEW violations hard-fail the gate. This is
how a 23k-LOC codebase adopts linting without a 900-error wall.

Rebaseline ONLY after intentionally fixing a batch:
    python scripts/assert_no_new_lint.py --rebaseline

``--rebaseline`` only ratchets DOWN by default: it refuses to record a
violation key the committed baseline does not already contain, so regenerating
the file cannot absorb new debt. Pass ``--allow-baseline-growth`` to accept a
new violation on purpose. A ruff that is missing or produces no JSON is a
tool failure (exit 2), never a clean tree.

Exit codes:
    0  no new violations (or rebaseline succeeded)
    1  NEW violations found (fix them or, knowingly, rebaseline)
    2  ruff not runnable / unexpected tool failure / rebaseline growth refused

# Version: 1.0.0 — 2026-09-21 — initial release (Sprint 19.8 audit)
"""
from __future__ import annotations

import argparse
import ast
import functools
import json
import os
import subprocess
import sys

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BASELINE_PATH = os.path.join(PROJECT_ROOT, "scripts", "lint_baseline.json")


def _run_ruff() -> tuple[int, str, str]:
    """Run ruff in JSON format; returns (rc, stdout, stderr)."""
    proc = subprocess.run(
        [sys.executable, "-m", "ruff", "check", ".", "--output-format", "json"],
        cwd=PROJECT_ROOT, capture_output=True, text=True, encoding="utf-8",
        errors="replace",
    )
    return proc.returncode, proc.stdout, proc.stderr


def _relpath(filename: str) -> str:
    """Normalize a ruff filename to a repo-relative POSIX path.

    ruff emits ABSOLUTE paths, so a baseline keyed on them is not
    portable: in any other checkout (a fresh clone, another drive) every
    key misses and the whole baseline re-reports as NEW. Relativizing
    against PROJECT_ROOT keeps the baseline machine-independent and stops
    it publishing the author's local root path.
    """
    if not filename:
        return filename
    try:
        rel = os.path.relpath(filename, PROJECT_ROOT)
    except (ValueError, OSError):
        rel = filename
    if rel == ".." or rel.startswith(".." + os.sep):
        return filename.replace("\\", "/")
    return rel.replace("\\", "/")


def _violations() -> list[dict]:
    rc, out, err = _run_ruff()
    if rc not in (0, 1):  # ruff: 0=clean, 1=violations, >=2 = tool failure
        sys.stderr.write(err or out)
        raise SystemExit(2)
    try:
        data = json.loads(out) if out.strip() else []
    except json.JSONDecodeError:
        sys.stderr.write("ruff produced non-JSON output — tool failure.\n")
        raise SystemExit(2) from None
    if not isinstance(data, list):
        sys.stderr.write("ruff produced unexpected JSON shape — tool failure.\n")
        raise SystemExit(2)
    # Fail CLOSED on a silent tool failure: `python -m ruff` exits 1 with an
    # empty stdout when the module is not installed. That used to parse as
    # "no violations" and pass the gate while linting nothing at all.
    if rc == 1 and not data:
        sys.stderr.write(
            "ruff exited 1 with no violation JSON — tool failure, not a clean "
            "tree. Install ruff (`python -m pip install ruff`) and re-run.\n"
        )
        if err.strip():
            sys.stderr.write(err)
        raise SystemExit(2)
    for v in data:
        if "filename" in v:
            v["filename"] = _relpath(v["filename"])
    return data


@functools.lru_cache(maxsize=None)
def _symbol_spans(rel_filename: str) -> tuple[tuple[int, int, str], ...]:
    """Return sorted (start_line, end_line, qualified_name) spans for a Python file."""
    if not rel_filename or not rel_filename.endswith(".py"):
        return ()
    full_path = os.path.join(PROJECT_ROOT, rel_filename)
    if not os.path.isfile(full_path):
        return ()
    try:
        with open(full_path, encoding="utf-8", errors="replace") as f:
            tree = ast.parse(f.read(), filename=rel_filename)
    except (OSError, SyntaxError, ValueError):
        return ()
    spans: list[tuple[int, int, str]] = []

    def _walk(node: ast.AST, prefix: str = "") -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                end_line = getattr(child, "end_lineno", child.lineno) or child.lineno
                spans.append((child.lineno, end_line, qual))
                _walk(child, qual)
            else:
                _walk(child, prefix)

    _walk(tree)
    return tuple(spans)


def _enclosing_symbol(rel_filename: str, row: int) -> str:
    """Resolve the innermost enclosing class/function name for ``(rel_filename, row)``."""
    if not rel_filename or row <= 0:
        return ""
    best_name = ""
    best_len = sys.maxsize
    for start, end, name in _symbol_spans(rel_filename):
        if start <= row <= end and (end - start) < best_len:
            best_name = name
            best_len = end - start
    return best_name


def _key(v: dict) -> tuple:
    # path:code:enclosing symbol; message text is ignored so trivial rewordings
    # between ruff versions do not re-trigger baselined debt. When Ruff omits
    # logical_location (standard JSON output), resolve the enclosing class or
    # function via AST from (filename, location.row) for both current and
    # baseline entries.
    filename = v.get("filename", "")
    code = v.get("code", "")
    sym = (v.get("logical_location") or {}).get("name", "")
    if not sym:
        row = (v.get("location") or {}).get("row") or 0
        if isinstance(row, int) and row > 0:
            sym = _enclosing_symbol(filename, row)
    return (filename, code, sym)


def main() -> int:
    parser = argparse.ArgumentParser(description="Gate 7: no NEW lint violations")
    parser.add_argument("--rebaseline", action="store_true",
                        help="overwrite the baseline with current violations")
    parser.add_argument(
        "--allow-baseline-growth",
        action="store_true",
        help="with --rebaseline: accept NEW violations on purpose (default "
        "refuses, so debt cannot be absorbed silently)",
    )
    args = parser.parse_args()

    current = _violations()
    if args.rebaseline:
        for v in current:
            if not (v.get("logical_location") or {}).get("name"):
                row = (v.get("location") or {}).get("row") or 0
                if isinstance(row, int) and row > 0:
                    sym = _enclosing_symbol(v.get("filename", ""), row)
                    if sym:
                        v["logical_location"] = {"name": sym}
        previous: dict[tuple, int] = {}
        if os.path.exists(BASELINE_PATH):
            try:
                with open(BASELINE_PATH, encoding="utf-8") as f:
                    prior = json.load(f)
            except (OSError, json.JSONDecodeError, ValueError) as exc:
                print(f"Baseline unreadable: {BASELINE_PATH}: {exc}")
                return 2
            if not isinstance(prior, list):
                print(f"Baseline {BASELINE_PATH} is not a JSON list.")
                return 2
            for entry in prior:
                key = _key(entry)
                previous[key] = previous.get(key, 0) + 1

        remaining = dict(previous)
        growth: dict[tuple, int] = {}
        for violation in current:
            key = _key(violation)
            if remaining.get(key, 0) > 0:
                remaining[key] -= 1
            else:
                growth[key] = growth.get(key, 0) + 1
        if growth and not args.allow_baseline_growth:
            print(f"Refusing to grow the lint baseline by "
                  f"{sum(growth.values())} violation(s):")
            for (filename, code, symbol), extra in sorted(growth.items())[:40]:
                print(f"  +{extra}  {filename}:{code}:{symbol}")
            print("Fix them, or accept explicitly with --allow-baseline-growth.")
            return 2

        with open(BASELINE_PATH, "w", encoding="utf-8") as f:
            json.dump(current, f, indent=1)
        print(f"Rebaselined {len(current)} violations -> {BASELINE_PATH}")
        return 0

    if not os.path.exists(BASELINE_PATH):
        print(f"Baseline missing: {BASELINE_PATH}\n"
              f"Run once: python scripts/assert_no_new_lint.py --rebaseline")
        return 2

    with open(BASELINE_PATH, encoding="utf-8") as f:
        baseline = json.load(f)

    from collections import Counter
    base_counts = Counter(map(_key, baseline))
    curr_counts = Counter(map(_key, current))

    new = []
    for key, count in curr_counts.items():
        extra = count - base_counts.get(key, 0)
        if extra > 0:
            new.extend([v for v in current if _key(v) == key][-extra:])

    if not new:
        print(f"Gate 7 CLEAN — {len(current)} baselined, 0 new lint violations.")
        return 0

    print(f"Gate 7 FAILED — {len(new)} NEW lint violation(s):\n")
    for v in new[:40]:
        loc = os.path.relpath(v.get("filename", ""), PROJECT_ROOT)
        print(f"  {loc}:{v.get('location', {}).get('row')}  "
              f"[{v.get('code')}]  {v.get('message')}")
    if len(new) > 40:
        print(f"  ... and {len(new) - 40} more.")
    print("\nFix the violations, or (knowingly) rebaseline with --rebaseline.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
