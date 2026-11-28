#!/usr/bin/env python3
"""ANTI-FRAGILITY + REGRESSION GUARD doc-comment validator.

Contract: ``KNOWLEDGE.md §12`` (Testing Patterns). Every heavy-setup test
carries an ``ANTI-FRAGILITY:`` doc (documents the invariant its setup
implicitly relies on) or a ``REGRESSION GUARD:`` doc (owns the invariant with
an end-state assertion). ANTI-FRAGILITY docs cross-link stricter guards by
test name so a rename surfaces as a STALE finding instead of silent drift.

Findings
--------
STALE         ANTI-FRAGILITY doc cross-links a ``test_<name>`` that does not
              exist, or no test with that name is tagged REGRESSION GUARD.
              HARD FAIL, always.
PARSE-ERROR   A test module could not be read or parsed, so none of its docs
              were audited. HARD FAIL, always -- an unread file must never be
              reported as clean.
MISSING       ANTI-FRAGILITY doc anchors an invariant that a REGRESSION GUARD
              also covers but does not cross-link to that guard. ADVISORY.
ORPHAN        REGRESSION GUARD nobody cross-links from an ANTI-FRAGILITY doc
              anywhere in the scanned set. ADVISORY (or opt out with a
              ``# pragma: anti-fragility-orphan-ok`` line above the ``def``).
UNTRIAGED     A baselined ORPHAN id has no verdict row in the triage file
              (default ``docs/ANTI_FRAGILITY_TRIAGE.md``). HARD FAIL under
              ``--baseline``: accepted debt must carry a recorded verdict.

Advisories escalate to a hard fail under ``--strict``, or when they are NEW
relative to ``--baseline`` (the ratchet used by the pre-commit hook and
``scripts/run_all_gates.py``). A baseline entry whose finding no longer exists
is reported as RESOLVED and also fails the ratchet: the file must be pruned in
the same change that fixes the finding, so accepted debt can only shrink.
Baselined debt is triaged on touch: every baselined ORPHAN needs a verdict row
in ``--triage`` (default ``docs/ANTI_FRAGILITY_TRIAGE.md``), and MISSING rows
are reported as UNTRIAGED (hard fail under ``--baseline``).

Usage
-----
  python scripts/validate_anti_fragility.py tests/
  python scripts/validate_anti_fragility.py tests/test_log_rotation.py --json
  python scripts/validate_anti_fragility.py tests/ --strict
  python scripts/validate_anti_fragility.py tests/ \\
      --baseline scripts/anti_fragility_baseline.json
  python scripts/validate_anti_fragility.py tests/ \\
      --write-baseline scripts/anti_fragility_baseline.json

``--write-baseline`` only ratchets DOWN: it refuses to write ids that the
committed baseline does not already contain, so regenerating the file can
never quietly absorb new debt. Pass ``--allow-baseline-growth`` when a new
advisory really is accepted on purpose.

Exit codes
----------
  0  clean, or only baselined advisories
  1  STALE / PARSE-ERROR, NEW advisory under --baseline, RESOLVED baseline
     id (prune the baseline), or any advisory with --strict
  2  usage error, no test files matched, --baseline missing under
     --require-baseline, or --write-baseline growth without
     --allow-baseline-growth

A *missing* --baseline file without --require-baseline does NOT abort: the
run degrades to advisory mode (STALE / PARSE-ERROR still hard-fail) and says
so, so a checkout that predates the baseline can still be audited instead of
turning the whole gate red. CI should pass --require-baseline once the file
is committed, so the ratchet can never silently disappear there.
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path
from typing import Iterable, NamedTuple, Sequence

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BASELINE = PROJECT_ROOT / "scripts" / "anti_fragility_baseline.json"
DEFAULT_TRIAGE = PROJECT_ROOT / "docs" / "ANTI_FRAGILITY_TRIAGE.md"
BASELINE_VERSION = 1

# Backtick-quoted Python identifier tokens inside docstrings.
# Captures: ``_write_entry``, ``self._lock``, ``KokertechLogger._write_entry``.
INVARIANT_TOKEN_RE = re.compile(
    r"`+([A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)*)`+"
)

# Cross-link references -- backtick-quoted ``test_<method_name>`` form.
CROSS_LINK_RE = re.compile(r"`+(test_[A-Za-z_0-9]+)`+")

# Triage table row: the first cell is a backtick-quoted ``<file>::<test>`` key.
# Anchored to a leading ``|`` so a prose mention of the same key is not a row.
TRIAGE_ROW_RE = re.compile(r"^\s*\|\s*`([^`]+)`\s*\|", re.MULTILINE)

# Opt-out pragma: a leading line comment ``# pragma: anti-fragility-orphan-ok``
# above a REGRESSION GUARD signals that the guard's invariant is intentionally
# not cross-linked from any ANTI-FRAGILITY consumer. The character class
# ``[ \t]*`` (NOT ``\s*``) restricts inter-token whitespace to spaces and tabs,
# so a stray two-line ``# / pragma:`` comment cannot opt out a guard. The
# pragma must sit at the same indentation as the ``def`` (module level or
# method level) and must be contiguous with it except for blank lines and
# decorators -- a trailing comment inside the previous test cannot leak.
PRAGMA_ORPHAN_OK_RE = re.compile(r"#[ \t]*pragma:[ \t]*anti-fragility-orphan-ok")

_AF_TAG = "ANTI-FRAGILITY"
_RG_TAG = "REGRESSION GUARD"


class TestInfo(NamedTuple):
    """One ``test_*`` callable and everything the contract check needs."""

    name: str
    file: str  # repo-relative POSIX path, so ids/baselines are machine independent
    doc: str
    is_regression_guard: bool
    is_anti_fragility: bool
    has_orphan_ok_pragma: bool = False
    params: frozenset[str] = frozenset()  # fixture/argument names, never invariants


class Report(NamedTuple):
    """Everything one audit run found, after baseline filtering."""

    stale: list[dict]
    missing: list[dict]
    orphan: list[dict]
    parse_errors: list[dict]
    strict: bool
    baselined_count: int = 0
    resolved_ids: Sequence[str] = ()
    tests_analyzed: int = 0
    regression_guards: int = 0
    ratchet: bool = False
    untriaged: Sequence[dict] = ()  # baselined orphans with no triage row

    @property
    def hard_fail(self) -> bool:
        """STALE and PARSE-ERROR always fail; --strict escalates MISSING.

        ORPHAN stays advisory in every mode. Under the baseline ratchet, any
        surviving advisory is by definition NEW, and a resolved id means the
        baseline still lists debt that is already paid -- both fail, so the
        accepted set can only ever shrink.
        """
        if self.stale or self.parse_errors or self.untriaged:
            return True
        if self.strict and self.missing:
            return True
        return self.ratchet and bool(
            self.missing or self.orphan or self.resolved_ids
        )


# --------------------------------------------------------------------------
# Discovery + parsing
# --------------------------------------------------------------------------


def _display_path(path: Path) -> str:
    """Repo-relative POSIX path when possible, else the resolved path."""
    try:
        return path.resolve().relative_to(PROJECT_ROOT).as_posix()
    except ValueError:
        return path.resolve().as_posix()


def _collect_files(paths: Iterable[Path]) -> list[Path]:
    """Expand dirs recursively (test_*.py) and keep explicit files as given."""
    files: list[Path] = []
    seen: set[Path] = set()

    def _add(path: Path) -> None:
        key = path.resolve()
        if key not in seen:
            seen.add(key)
            files.append(path)

    for path in paths:
        if path.is_dir():
            for candidate in sorted(path.rglob("test_*.py")):
                if "__pycache__" not in candidate.parts:
                    _add(candidate)
        elif path.is_file():
            _add(path)
        else:
            print(
                f"validate_anti_fragility: not found: {path}",
                file=sys.stderr,
            )
            raise SystemExit(2)
    return files


def _first_line(doc: str) -> str:
    """First non-blank docstring line, stripped of indentation."""
    for line in doc.splitlines():
        if line.strip():
            return line.strip()
    return ""


def _has_tag(doc: str, tag: str) -> bool:
    """True when the docstring's first non-blank line starts with ``tag``.

    Anchoring on the first line is what separates a real tag from prose that
    merely mentions the other tag (an ANTI-FRAGILITY doc explaining which
    REGRESSION GUARD owns the invariant must not count as a guard itself).
    """
    return _first_line(doc).startswith(tag)


def _is_regression_guard_tag(doc: str) -> bool:
    """True if the docstring is *tagged* as a REGRESSION GUARD test."""
    return _has_tag(doc, _RG_TAG)


def _is_anti_fragility_tag(doc: str) -> bool:
    """True if the docstring is *tagged* as an ANTI-FRAGILITY test."""
    return _has_tag(doc, _AF_TAG)


def _has_pragma_before(lines: list[str], def_lineno: int) -> bool:
    """True if the pragma comment sits immediately above ``def_lineno`` (1-based).

    Walks upward over blank lines, decorator lines and comment lines at the
    same indentation as the ``def``. Stops at the first line of actual code,
    so a pragma that belongs to the previous test's body cannot opt out the
    following guard.
    """
    def_idx = def_lineno - 1
    if def_idx >= len(lines):
        return False
    def_indent = len(lines[def_idx]) - len(lines[def_idx].lstrip())
    idx = def_idx - 1
    while idx >= 0:
        raw = lines[idx]
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip())
        if not stripped:
            idx -= 1
            continue
        if indent != def_indent:
            return False
        if stripped.startswith("@"):
            idx -= 1
            continue
        if not stripped.startswith("#"):
            return False
        if PRAGMA_ORPHAN_OK_RE.search(raw):
            return True
        idx -= 1
    return False


def _argument_names(node: ast.FunctionDef | ast.AsyncFunctionDef) -> set[str]:
    """Every parameter name except ``self``/``cls`` (fixture names, not anchors)."""
    args = node.args
    names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs)}
    if args.vararg is not None:
        names.add(args.vararg.arg)
    if args.kwarg is not None:
        names.add(args.kwarg.arg)
    return names - {"self", "cls"}


def parse_tests(paths: Iterable[Path]) -> tuple[list[TestInfo], list[dict]]:
    """AST-parse every target and return (tests, parse_errors).

    Handles ``async def`` tests and nested test functions (``ast.walk``), and
    reports unreadable/unparsable files instead of skipping them silently.
    """
    files = _collect_files(paths)
    if not files:
        print("validate_anti_fragility: no test files matched", file=sys.stderr)
        raise SystemExit(2)

    tests: list[TestInfo] = []
    parse_errors: list[dict] = []

    for path in files:
        try:
            raw = path.read_text(encoding="utf-8")
            tree = ast.parse(raw, filename=str(path))
        except (SyntaxError, UnicodeDecodeError, OSError) as exc:
            parse_errors.append(
                {
                    "file": _display_path(path),
                    "detail": f"{type(exc).__name__}: {exc}",
                }
            )
            continue

        lines = raw.split("\n")
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if not node.name.startswith("test_"):
                continue
            doc = ast.get_docstring(node) or ""
            tests.append(
                TestInfo(
                    name=node.name,
                    file=_display_path(path),
                    doc=doc,
                    is_regression_guard=_is_regression_guard_tag(doc),
                    is_anti_fragility=_is_anti_fragility_tag(doc),
                    has_orphan_ok_pragma=_has_pragma_before(lines, node.lineno),
                    params=frozenset(_argument_names(node)),
                )
            )

    return tests, parse_errors


# --------------------------------------------------------------------------
# Docstring extraction helpers
# --------------------------------------------------------------------------


# unittest/pytest assertion methods quoted in prose (``assertEqual``) are
# never invariant anchors, even inside an ``Invariant:`` block.
ASSERTION_TOKEN_RE = re.compile(r"^(?:.*\.)?assert[A-Z_][A-Za-z_0-9]*$")


def _is_invariant_token(token: str, params: frozenset[str] = frozenset()) -> bool:
    """False for tokens that cannot name an invariant anchor.

    Rejected: file references (``kokertech_logger.py``) -- they appear in
    nearly every doc, so treating them as tokens suggested every guard in the
    module; assertion methods (``assertEqual``) -- test plumbing, not source
    behavior; and the test's own fixture/parameter names (``memory_vault``),
    which are setup inputs rather than invariants.
    """
    if token.endswith(".py") or token in {"self", "cls", "py"}:
        return False
    if ASSERTION_TOKEN_RE.match(token):
        return False
    return token not in params


def extract_invariant_tokens(
    doc: str, params: frozenset[str] = frozenset()
) -> set[str]:
    """Return identifier tokens inside the docstring's ``Invariant:`` block.

    The block runs from ``Invariant:`` to the next blank line / BEFORE / AFTER
    marker. A docstring without an ``Invariant:`` block has no anchors to
    compare, so it contributes no tokens -- the previous all-backticks fallback
    matched incidental prose words (``assertEqual``, module names) and produced
    MISSING advisories pointing at unrelated guards. Keeping the heuristic on
    declared anchors is what makes it trustworthy.
    """
    inv_start = doc.find("Invariant:")
    if inv_start < 0:
        return set()

    after = doc[inv_start:]
    block_end = len(after)
    for marker in ("\nBEFORE:", "\nAFTER:", "\n\n"):
        idx = after.find(marker, len("Invariant:"))
        if idx >= 0 and idx < block_end:
            block_end = idx
    block = after[:block_end]
    return {
        m.group(1)
        for m in INVARIANT_TOKEN_RE.finditer(block)
        if _is_invariant_token(m.group(1), params)
    }


def extract_cross_link_targets(doc: str) -> set[str]:
    """Return backtick-quoted ``test_<method>`` names referenced by the doc."""
    return {m.group(1) for m in CROSS_LINK_RE.finditer(doc)}


# --------------------------------------------------------------------------
# Contract checks
# --------------------------------------------------------------------------


def _finding_id(kind: str, file: str, test: str, key: str) -> str:
    """Stable id: repo-relative file + test + category + anchored key."""
    return f"{file}::{test}::{kind}::{key}"


def find_violations(tests: list[TestInfo]) -> dict[str, list[dict]]:
    """Return ``{"stale": [...], "missing": [...], "orphan": [...]}``.

    Cross-links are matched by test name across the whole suite (the name is
    the cross-link vocabulary), and a link is valid when ANY same-named test
    is tagged REGRESSION GUARD. A duplicate name in another file therefore
    cannot shadow the real guard, which used to raise a false STALE.
    """
    by_name: dict[str, list[TestInfo]] = {}
    guard_by_token: dict[str, set[str]] = {}
    for info in tests:
        by_name.setdefault(info.name, []).append(info)
        if info.is_regression_guard:
            for tok in extract_invariant_tokens(info.doc, info.params):
                guard_by_token.setdefault(tok, set()).add(info.name)

    stale: list[dict] = []
    missing: list[dict] = []
    consumed: set[tuple[str, str]] = set()

    for info in tests:
        if not info.is_anti_fragility:
            continue
        tokens = extract_invariant_tokens(info.doc, info.params)
        # A doc naming itself is not a cross-link (and must not read as STALE).
        targets = {
            target
            for target in extract_cross_link_targets(info.doc)
            if target != info.name
        }

        # Check 1 -- every referenced ``test_<name>`` must exist somewhere and
        # at least one same-named test must be a REGRESSION GUARD.
        for target in sorted(targets):
            candidates = by_name.get(target, [])
            guards = [c for c in candidates if c.is_regression_guard]
            if guards:
                for guard in guards:
                    consumed.add((guard.file, guard.name))
                continue
            if not candidates:
                detail = f"cross-link ``{target}`` does not exist"
            else:
                places = ", ".join(sorted({c.file for c in candidates}))
                detail = (
                    f"cross-link ``{target}`` exists in {places} but no "
                    "same-named test is tagged REGRESSION GUARD"
                )
            stale.append(
                {
                    "id": _finding_id("stale", info.file, info.name, target),
                    "test": info.name,
                    "file": info.file,
                    "detail": detail,
                }
            )

        # Check 2 -- every guard covering an anchored invariant must be named.
        for tok in sorted(tokens):
            guards = guard_by_token.get(tok, set()) - {info.name}
            if not guards or guards & targets:
                continue
            missing.append(
                {
                    "id": _finding_id("missing", info.file, info.name, tok),
                    "test": info.name,
                    "file": info.file,
                    "detail": (
                        f"invariant ``{tok}`` has REGRESSION GUARD(s) "
                        f"{sorted(guards)!r} but ANTI-FRAGILITY doc does not "
                        "cross-link to any of them"
                    ),
                }
            )

    orphan = [
        {
            "id": _finding_id("orphan", info.file, info.name, "self"),
            "test": info.name,
            "file": info.file,
            "detail": (
                "REGRESSION GUARD has no ANTI-FRAGILITY consumer cross-link "
                "anywhere in the suite"
            ),
        }
        for info in tests
        if info.is_regression_guard
        and not info.has_orphan_ok_pragma
        and (info.file, info.name) not in consumed
    ]
    orphan.sort(key=lambda finding: (finding["file"], finding["test"]))

    return {"stale": stale, "missing": missing, "orphan": orphan}


# --------------------------------------------------------------------------
# Baseline ratchet
# --------------------------------------------------------------------------


def load_baseline(path: Path) -> tuple[set[str], set[str]]:
    """Return (known_missing_ids, known_orphan_ids) from a baseline file."""
    if not path.is_file():
        print(
            f"validate_anti_fragility: baseline not found: {path}\n"
            f"  create it once with --write-baseline {path}",
            file=sys.stderr,
        )
        raise SystemExit(2)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(
            f"validate_anti_fragility: unreadable baseline {path}: "
            f"{type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        raise SystemExit(2) from exc
    if not isinstance(payload, dict):
        print(
            f"validate_anti_fragility: baseline {path} is not a JSON object",
            file=sys.stderr,
        )
        raise SystemExit(2)
    return (
        {str(item) for item in payload.get("missing", [])},
        {str(item) for item in payload.get("orphan", [])},
    )


def load_triage_keys(path: Path) -> set[str] | None:
    """Return the ``<file>::<test>`` keys of the triage table, None if absent.

    Only table rows count: the first cell must be a backtick-quoted guard key,
    so prose that merely mentions an id cannot satisfy the coverage check.
    """
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return None
    return {match.group(1).strip() for match in TRIAGE_ROW_RE.finditer(text)}


def find_untriaged(known_orphan: set[str], triage_path: Path) -> list[dict]:
    """Return a finding per baselined ORPHAN id with no verdict row.

    The row key is the baselined id without its ``::orphan::self`` suffix, so
    a row survives the finding kind/key being reworded while still naming the
    exact guard the debt belongs to.
    """
    keys = load_triage_keys(triage_path)
    if keys is None:
        return [
            {
                "id": finding_id,
                "detail": (
                    "triage file not found: "
                    f"{_display_path(triage_path)}; every baselined ORPHAN "
                    "needs a verdict row"
                ),
            }
            for finding_id in sorted(known_orphan)
        ]
    untriaged: list[dict] = []
    for finding_id in sorted(known_orphan):
        guard_key = finding_id.rsplit("::orphan::", 1)[0]
        if guard_key not in keys:
            untriaged.append(
                {
                    "id": finding_id,
                    "detail": (
                        f"baselined ORPHAN ``{guard_key}`` has no row in "
                        f"{_display_path(triage_path)}"
                    ),
                }
            )
    return untriaged


def _advisory_ids(violations: dict[str, list[dict]]) -> set[str]:
    """Every MISSING/ORPHAN id in one violations dict (STALE is never baselined)."""
    return {
        finding["id"]
        for kind in ("missing", "orphan")
        for finding in violations[kind]
    }


def added_ids(path: Path, violations: dict[str, list[dict]]) -> set[str]:
    """Ids the audit found now but the committed baseline at ``path`` lacks.

    An absent file has no history to protect, so everything counts as
    additive-free (the caller decides what to do with a first write).
    """
    if not path.is_file():
        return set()
    known_missing, known_orphan = load_baseline(path)
    return _advisory_ids(violations) - (known_missing | known_orphan)


def write_baseline(path: Path, violations: dict[str, list[dict]]) -> None:
    """Persist the accepted advisory ids so only NEW findings fail the gate."""
    payload = {
        "version": BASELINE_VERSION,
        "note": (
            "Accepted ANTI-FRAGILITY advisories (MISSING cross-link, ORPHAN "
            "guard). keys are '<file>::<test>::<kind>::<key>'. Ratchet down "
            "with: python scripts/validate_anti_fragility.py tests/ "
            f"--write-baseline {path.as_posix()} (growth needs "
            "--allow-baseline-growth)"
        ),
        "missing": sorted(finding["id"] for finding in violations["missing"]),
        "orphan": sorted(finding["id"] for finding in violations["orphan"]),
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def apply_baseline(
    violations: dict[str, list[dict]], known: tuple[set[str], set[str]]
) -> tuple[dict[str, list[dict]], int, list[str]]:
    """Drop baselined advisories; return (remaining, known_count, resolved_ids)."""
    known_missing, known_orphan = known
    remaining: dict[str, list[dict]] = {"stale": violations["stale"]}
    baselined = 0
    seen: set[str] = set()
    for kind, known_ids in (("missing", known_missing), ("orphan", known_orphan)):
        kept: list[dict] = []
        for finding in violations[kind]:
            if finding["id"] in known_ids:
                baselined += 1
                seen.add(finding["id"])
            else:
                kept.append(finding)
        remaining[kind] = kept
    resolved = sorted((known_missing | known_orphan) - seen)
    return remaining, baselined, resolved


# --------------------------------------------------------------------------
# Rendering + CLI
# --------------------------------------------------------------------------


def render_human(report: Report) -> str:
    """Render a human-readable report (stdout; JSON is opt-in via --json)."""
    finding_count = (
        len(report.stale)
        + len(report.missing)
        + len(report.orphan)
        + len(report.untriaged)
        + len(report.parse_errors)
    )
    if not finding_count and not report.resolved_ids:
        suffix = (
            f" ({report.baselined_count} baselined advisor"
            f"{'y' if report.baselined_count == 1 else 'ies'} accepted)"
            if report.baselined_count
            else ""
        )
        return (
            "OK: anti-fragility cross-link invariants satisfied across all "
            f"{report.tests_analyzed} tests{suffix}."
        )

    lines: list[str] = []
    verdict = "FAIL" if report.hard_fail else "INFO"
    lines.append(
        f"{verdict}: {len(report.stale)} stale, {len(report.missing)} "
        f"advisory-missing, {len(report.orphan)} advisory-orphan, "
        f"{len(report.untriaged)} untriaged, "
        f"{len(report.parse_errors)} parse-error finding(s) across "
        f"{report.tests_analyzed} tests "
        f"({report.regression_guards} REGRESSION GUARD)"
    )
    if report.baselined_count or report.resolved_ids:
        lines.append(
            f"baseline: {report.baselined_count} known advisor"
            f"{'y' if report.baselined_count == 1 else 'ies'} accepted, "
            f"{len(report.resolved_ids)} resolved "
            "(prune with --write-baseline to ratchet down)"
        )

    sections = (
        ("STALE (must fix)", report.stale),
        ("PARSE-ERROR (must fix)", report.parse_errors),
        ("UNTRIAGED (must fix)", report.untriaged),
        (
            "MISSING (advisory"
            + ("" if report.strict else "; hard-fail with --strict")
            + ")",
            report.missing,
        ),
        ("ORPHAN (advisory)", report.orphan),
    )
    for title, findings in sections:
        if not findings:
            continue
        lines.append("")
        lines.append(f"=== {title} ===")
        for finding in findings:
            where = finding.get("file") or finding.get("id", "?")
            test = finding.get("test")
            if test:
                where = f"{where}::{test}"
            lines.append(f"  {where}: {finding['detail']}")

    if report.resolved_ids:
        lines.append("")
        lines.append("=== RESOLVED since baseline (prune with --write-baseline) ===")
        for resolved_id in report.resolved_ids:
            lines.append(f"  {resolved_id}")

    lines.append("")
    lines.append(
        "See KNOWLEDGE.md §12 (Testing Patterns) for the pattern contract."
    )
    return "\n".join(lines)


def _configure_console() -> None:
    """Best-effort UTF-8 console so ``§`` never raises on cp1252 terminals."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            # silent-catch audit: intentional — console reconfigure is
            # best-effort; a redirected or closed stream must not abort the
            # audit that is about to run.
            pass


def build_parser() -> argparse.ArgumentParser:
    """CLI: proper --help/unknown-flag handling (argparse, exit 2 on misuse)."""
    parser = argparse.ArgumentParser(
        prog="validate_anti_fragility.py",
        description=(
            "Audit ANTI-FRAGILITY / REGRESSION GUARD doc-comments "
            "(KNOWLEDGE.md §12)."
        ),
    )
    parser.add_argument(
        "paths",
        nargs="*",
        type=Path,
        help="test files and/or directories (recursively scanned for test_*.py). "
        "Defaults to tests/.",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="treat advisory MISSING/ORPHAN findings as hard failures",
    )
    parser.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        help="emit a machine-readable JSON report on stdout",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        metavar="FILE",
        help="fail only on advisories absent from FILE (ratchet mode); every "
        "baselined ORPHAN must also have a row in --triage",
    )
    parser.add_argument(
        "--require-baseline",
        action="store_true",
        help="exit 2 when --baseline is absent instead of degrading to "
        "advisory mode (use in CI once the baseline is committed)",
    )
    parser.add_argument(
        "--triage",
        type=Path,
        metavar="FILE",
        default=DEFAULT_TRIAGE,
        help="verdict table every baselined ORPHAN must appear in "
        f"(default: {DEFAULT_TRIAGE.relative_to(PROJECT_ROOT).as_posix()})",
    )
    parser.add_argument(
        "--write-baseline",
        type=Path,
        metavar="FILE",
        help="ratchet FILE down to the current advisory ids and exit 0; living "
        "ids are preserved (growth is refused)",
    )
    parser.add_argument(
        "--allow-baseline-growth",
        action="store_true",
        help="with --write-baseline: accept NEW advisory ids on purpose "
        "(default is to refuse, so debt cannot be absorbed silently)",
    )
    return parser


def _json_payload(report: Report, write_path: Path | None) -> dict:
    """Machine-readable report; also carries the baseline bookkeeping."""
    return {
        "stale": report.stale,
        "missing": report.missing,
        "orphan": report.orphan,
        "untriaged": report.untriaged,
        "parse_errors": report.parse_errors,
        "totals": {
            "tests_analyzed": report.tests_analyzed,
            "regression_guards": report.regression_guards,
            "stale_count": len(report.stale),
            "missing_count": len(report.missing),
            "orphan_count": len(report.orphan),
            "untriaged_count": len(report.untriaged),
            "parse_error_count": len(report.parse_errors),
            "baselined_count": report.baselined_count,
            "resolved_count": len(report.resolved_ids),
        },
        "strict": report.strict,
        "baseline": str(write_path) if write_path else None,
        "hard_fail": report.hard_fail,
    }


def main(argv: list[str] | None = None) -> int:
    """Run the audit; return the process exit code."""
    _configure_console()
    args = build_parser().parse_args(argv)

    tests, parse_errors = parse_tests(args.paths or [Path("tests")])
    violations = find_violations(tests)

    if args.write_baseline is not None:
        growth = added_ids(args.write_baseline, violations)
        if growth and not args.allow_baseline_growth:
            print(
                "validate_anti_fragility: refusing to grow the baseline "
                f"{args.write_baseline} by {len(growth)} id(s); new advisories "
                "must be fixed, or accepted explicitly with "
                "--allow-baseline-growth:",
                file=sys.stderr,
            )
            for finding in sorted(growth):
                print(f"  + {finding}", file=sys.stderr)
            return 2

        known_missing, known_orphan = (
            load_baseline(args.write_baseline)
            if args.write_baseline.is_file()
            else (set(), set())
        )
        dropped = (known_missing | known_orphan) - _advisory_ids(violations)
        write_baseline(args.write_baseline, violations)
        print(
            f"Wrote baseline: {args.write_baseline} "
            f"({len(violations['missing'])} missing, "
            f"{len(violations['orphan'])} orphan"
            + (f"; {len(growth)} accepted growth" if growth else "")
            + (f"; {len(dropped)} resolved id(s) removed" if dropped else "")
            + ")."
        )
        return 0

    baselined_count = 0
    resolved: list[str] = []
    untriaged: list[dict] = []
    ratchet = False
    if args.baseline is not None:
        if args.baseline.is_file():
            known = load_baseline(args.baseline)
            violations, baselined_count, resolved = apply_baseline(violations, known)
            untriaged = find_untriaged(known[1], args.triage)
            ratchet = True
        elif args.require_baseline:
            print(
                f"validate_anti_fragility: baseline not found: {args.baseline}\n"
                f"  create it once with --write-baseline {args.baseline}",
                file=sys.stderr,
            )
            return 2
        else:
            # Fail-open on HISTORY, never on findings: a checkout that
            # predates the baseline is still audited for STALE / PARSE-ERROR,
            # and the missing ratchet is announced rather than implied.
            print(
                "validate_anti_fragility: baseline not found "
                f"({args.baseline}); ratchet INACTIVE for this run. "
                "STALE / PARSE-ERROR still fail. Create it once with "
                f"--write-baseline {args.baseline}, or pass --require-baseline "
                "to make this an error.",
                file=sys.stderr,
            )
    # Under the ratchet, NEW advisories are hard failures; --strict stays
    # honoured as "every advisory fails".
    strict = args.strict

    report = Report(
        stale=violations["stale"],
        missing=violations["missing"],
        orphan=violations["orphan"],
        parse_errors=parse_errors,
        strict=strict,
        baselined_count=baselined_count,
        resolved_ids=resolved,
        tests_analyzed=len(tests),
        regression_guards=sum(1 for t in tests if t.is_regression_guard),
        ratchet=ratchet,
        untriaged=untriaged,
    )

    if args.as_json:
        print(json.dumps(_json_payload(report, args.baseline), indent=2))
    else:
        print(render_human(report))

    # Ratchet mode: any surviving advisory is NEW, so report.hard_fail covers it.
    return 1 if report.hard_fail else 0


if __name__ == "__main__":
    sys.exit(main())
