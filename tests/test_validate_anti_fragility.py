"""Regression tests for the ANTI-FRAGILITY contract validator.

``scripts/validate_anti_fragility.py`` is the gate that keeps ANTI-FRAGILITY
cross-links honest, so a bug in its own resolution logic either blocks good
commits (false STALE) or waves drift through (silent audit misses). These
tests pin the fixed behaviours: duplicate test names across files, self
references, async tests, recursive discovery, pragma scoping, token noise,
parse errors, the CLI contract, and the baseline ratchet.
"""

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
VALIDATOR_PATH = REPO_ROOT / "scripts" / "validate_anti_fragility.py"

_spec = importlib.util.spec_from_file_location("anti_fragility_validator", VALIDATOR_PATH)
validator = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(validator)


# ---------------------------------------------------------------------------
# Fixture helpers
# ---------------------------------------------------------------------------


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _audit(root: Path):
    tests, errors = validator.parse_tests([root])
    return tests, errors, validator.find_violations(tests)


def _run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(  # noqa: S603 -- fixed argv, no shell, no untrusted input
        [sys.executable, str(VALIDATOR_PATH), *args],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=180,
    )


# ---------------------------------------------------------------------------
# Cross-link resolution
# ---------------------------------------------------------------------------


def test_duplicate_test_name_does_not_shadow_the_real_guard(tmp_path):
    """A same-named non-guard parsed last must not turn a valid link STALE."""
    _write(
        tmp_path / "test_consumer.py",
        'def test_consumer():\n'
        '    """ANTI-FRAGILITY: consumer doc.\n\n'
        "    Invariant: ``_write_entry`` writes under the lock.\n\n"
        "    see ``test_shared_guard``\n"
        '    """\n'
        "    assert True\n",
    )
    _write(
        tmp_path / "test_plain.py",
        'def test_shared_guard():\n'
        '    """Plain doc, same name as the real guard."""\n'
        "    assert True\n",
    )
    _write(
        tmp_path / "test_guard.py",
        'def test_shared_guard():\n'
        '    """REGRESSION GUARD for ``_write_entry`` lock serialization.\n\n'
        "    Invariant: ``_write_entry`` holds ``self._lock``.\n"
        '    """\n'
        "    assert True\n",
    )

    _tests, errors, violations = _audit(tmp_path)

    assert errors == []
    assert violations["stale"] == []
    # The real guard is consumed by the cross-link, so it is not an orphan.
    assert violations["orphan"] == []


def test_doc_naming_itself_is_not_a_stale_cross_link(tmp_path):
    """A doc that quotes its own test name references no sibling guard."""
    _write(
        tmp_path / "test_self.py",
        'def test_self():\n'
        '    """ANTI-FRAGILITY: a self reference is not a cross-link.\n\n'
        "    Invariant: ``run`` resets state.\n\n"
        "    see ``test_self``\n"
        '    """\n'
        "    assert True\n",
    )

    tests, _errors, violations = _audit(tmp_path)

    assert len(tests) == 1
    assert violations["stale"] == []


def test_cross_link_to_missing_test_is_still_stale(tmp_path):
    """Broken links remain hard failures after the resolution rewrite."""
    _write(
        tmp_path / "test_consumer.py",
        'def test_consumer():\n'
        '    """ANTI-FRAGILITY: consumer doc.\n\n'
        "    Invariant: ``run`` resets state.\n\n"
        "    see ``test_does_not_exist``\n"
        '    """\n'
        "    assert True\n",
    )

    _tests, _errors, violations = _audit(tmp_path)

    assert len(violations["stale"]) == 1
    assert "does not exist" in violations["stale"][0]["detail"]


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def test_async_tests_are_discovered_and_tagged(tmp_path):
    """``async def`` tests used to be invisible to the validator."""
    _write(
        tmp_path / "test_async.py",
        "class TestAsync:\n"
        "    async def test_guard_regression(self):\n"
        '        """REGRESSION GUARD for ``fetch`` awaiting injected callables.\n\n'
        "        Invariant: ``fetch`` awaits every injected callable.\n"
        '        """\n'
        "        assert True\n",
    )

    tests, _errors, _violations = _audit(tmp_path)

    assert [t.name for t in tests] == ["test_guard_regression"]
    assert tests[0].is_regression_guard is True


def test_directory_scan_is_recursive(tmp_path):
    """Nested test modules under tests/<area>/ are part of the audit."""
    _write(
        tmp_path / "pkg" / "deeper" / "test_nested.py",
        'def test_nested_guard():\n'
        '    """REGRESSION GUARD for ``helper`` clamping.\n\n'
        "    Invariant: ``helper`` clamps input.\n"
        '    """\n'
        "    assert True\n",
    )

    tests, _errors, _violations = _audit(tmp_path)

    assert [t.name for t in tests] == ["test_nested_guard"]


def test_missing_path_exits_two(tmp_path):
    result = _run_cli(str(tmp_path / "absent.py"))

    assert result.returncode == 2


# ---------------------------------------------------------------------------
# Pragma scoping
# ---------------------------------------------------------------------------


def test_pragma_inside_previous_test_does_not_opt_out_next_guard(tmp_path):
    """Only a pragma directly above the def may suppress an orphan advisory."""
    _write(
        tmp_path / "test_pragma.py",
        'def test_prev():\n'
        '    """ANTI-FRAGILITY: unrelated previous test."""\n'
        "    value = 1\n"
        "    # pragma: anti-fragility-orphan-ok\n\n"
        'def test_guard():\n'
        '    """REGRESSION GUARD for ``rotate`` ordering.\n\n'
        "    Invariant: ``rotate`` runs before the write.\n"
        '    """\n'
        "    assert value\n",
    )

    _tests, _errors, violations = _audit(tmp_path)

    assert [o["test"] for o in violations["orphan"]] == ["test_guard"]


def test_pragma_above_decorator_opts_out_guard(tmp_path):
    """A pragma above a decorator still belongs to the guard below it."""
    _write(
        tmp_path / "test_pragma_ok.py",
        "class TestGuard:\n"
        "    # pragma: anti-fragility-orphan-ok\n"
        "    @staticmethod\n"
        "    def test_guard():\n"
        '        """REGRESSION GUARD for ``rotate`` ordering.\n\n'
        "        Invariant: ``rotate`` runs before the write.\n"
        '        """\n'
        "        assert True\n",
    )

    _tests, _errors, violations = _audit(tmp_path)

    assert violations["orphan"] == []


# ---------------------------------------------------------------------------
# Invariant-token noise
# ---------------------------------------------------------------------------


def _tokens_are_ignored(tmp_path, anchor: str) -> None:
    """Shared body: an anchor the guard also cites must not raise MISSING."""
    _write(
        tmp_path / "test_consumer.py",
        "def test_consumer(memory_vault):\n"
        '    """ANTI-FRAGILITY: consumer doc.\n\n'
        f"    Invariant: ``{anchor}`` is the contract.\n"
        '    """\n'
        "    assert memory_vault\n",
    )
    _write(
        tmp_path / "test_guard.py",
        'def test_guard():\n'
        '    """REGRESSION GUARD for the same anchor.\n\n'
        f"    Invariant: ``{anchor}`` is the contract.\n"
        '    """\n'
        "    assert True\n",
    )

    _tests, _errors, violations = _audit(tmp_path)

    assert violations["missing"] == []


def test_file_reference_is_not_an_invariant_token(tmp_path):
    _tokens_are_ignored(tmp_path, "logger.py")


def test_assertion_method_is_not_an_invariant_token(tmp_path):
    _tokens_are_ignored(tmp_path, "assertEqual")


def test_fixture_name_is_not_an_invariant_token(tmp_path):
    _tokens_are_ignored(tmp_path, "memory_vault")


def test_doc_without_invariant_block_contributes_no_tokens(tmp_path):
    """Incidental prose words are not anchors; no MISSING may be invented."""
    _write(
        tmp_path / "test_consumer.py",
        "def test_consumer(memory_vault):\n"
        '    """ANTI-FRAGILITY: prose only, no anchor block.\n\n'
        "    The ``memory_vault`` fixture is pinned to None here.\n"
        '    """\n'
        "    assert memory_vault\n",
    )
    _write(
        tmp_path / "test_guard.py",
        'def test_guard():\n'
        '    """REGRESSION GUARD for the pinned fixture.\n\n'
        "    Invariant: ``memory_vault`` is pinned.\n"
        '    """\n'
        "    assert True\n",
    )

    _tests, _errors, violations = _audit(tmp_path)

    assert violations["missing"] == []


# ---------------------------------------------------------------------------
# Parse errors
# ---------------------------------------------------------------------------


def test_unparsable_test_module_is_reported_not_skipped(tmp_path):
    """A syntax error must fail the audit, not vanish from it."""
    _write(tmp_path / "test_broken.py", "def test_broken(:\n    pass\n")

    tests, errors = validator.parse_tests([tmp_path])

    assert tests == []
    assert len(errors) == 1
    assert "SyntaxError" in errors[0]["detail"]
    assert validator.main([str(tmp_path)]) == 1


# ---------------------------------------------------------------------------
# CLI contract
# ---------------------------------------------------------------------------


def test_help_exits_zero():
    result = _run_cli("--help")

    assert result.returncode == 0
    assert "anti-fragility" in result.stdout.lower()


def test_unknown_flag_exits_two():
    """Unknown flags used to be replayed as nonexistent paths."""
    result = _run_cli("--definitely-not-a-flag")

    assert result.returncode == 2


def test_json_report_is_utf8_safe(tmp_path):
    _write(
        tmp_path / "test_guard.py",
        'def test_guard():\n'
        '    """REGRESSION GUARD for ``run``.\n\n'
        "    Invariant: ``run`` resets state.\n"
        '    """\n'
        "    assert True\n",
    )

    result = _run_cli(str(tmp_path), "--json")

    assert result.returncode == 0
    payload = json.loads(result.stdout)
    assert payload["totals"]["tests_analyzed"] == 1
    assert payload["totals"]["regression_guards"] == 1


# ---------------------------------------------------------------------------
# Baseline ratchet
# ---------------------------------------------------------------------------


def test_baseline_roundtrip_accepts_known_and_flags_new(tmp_path):
    violations = {
        "stale": [],
        "missing": [{"id": "f::a::missing::tok", "test": "a", "file": "f", "detail": ""}],
        "orphan": [{"id": "f::g::orphan::self", "test": "g", "file": "f", "detail": ""}],
    }
    baseline_path = tmp_path / "baseline.json"

    validator.write_baseline(baseline_path, violations)
    known = validator.load_baseline(baseline_path)
    remaining, baselined, resolved = validator.apply_baseline(violations, known)

    assert (baselined, remaining["missing"], remaining["orphan"], resolved) == (2, [], [], [])

    new_findings = {
        "stale": [],
        "missing": [],
        "orphan": [{"id": "f::h::orphan::self", "test": "h", "file": "f", "detail": ""}],
    }
    remaining, baselined, resolved = validator.apply_baseline(new_findings, known)

    assert baselined == 0
    assert [o["id"] for o in remaining["orphan"]] == ["f::h::orphan::self"]
    assert resolved == ["f::a::missing::tok", "f::g::orphan::self"]


def test_baseline_mode_fails_on_new_advisory(tmp_path):
    _write(
        tmp_path / "test_guard.py",
        'def test_guard():\n'
        '    """REGRESSION GUARD for ``run``.\n\n'
        "    Invariant: ``run`` resets state.\n"
        '    """\n'
        "    assert True\n",
    )
    baseline_path = tmp_path / "baseline.json"
    assert _run_cli(str(tmp_path), "--write-baseline", str(baseline_path)).returncode == 0
    triage_path = _write_triage_for(baseline_path, tmp_path / "TRIAGE.md")

    assert (
        _run_cli(
            str(tmp_path), "--baseline", str(baseline_path), "--triage", str(triage_path)
        ).returncode
        == 0
    )

    _write(
        tmp_path / "test_new_guard.py",
        'def test_new_guard():\n'
        '    """REGRESSION GUARD for ``rotate``.\n\n'
        "    Invariant: ``rotate`` runs before the write.\n"
        '    """\n'
        "    assert True\n",
    )

    result = _run_cli(
        str(tmp_path), "--baseline", str(baseline_path), "--triage", str(triage_path)
    )

    assert result.returncode == 1
    assert "test_new_guard" in result.stdout


def _guard_module(path: Path, name: str, anchor: str = "run") -> Path:
    """One unlinked REGRESSION GUARD module (a predictable ORPHAN advisory)."""
    return _write(
        path,
        f"def {name}():\n"
        f'    """REGRESSION GUARD for ``{anchor}``.\n\n'
        f"    Invariant: ``{anchor}`` resets state.\n"
        '    """\n'
        "    assert True\n",
    )


def test_write_baseline_refuses_to_absorb_new_advisory(tmp_path):
    """Regenerating the ratchet file must not be a way to swallow new debt."""
    _guard_module(tmp_path / "test_guard.py", "test_guard")
    baseline_path = tmp_path / "baseline.json"
    assert _run_cli(str(tmp_path), "--write-baseline", str(baseline_path)).returncode == 0
    accepted = baseline_path.read_text(encoding="utf-8")

    _guard_module(tmp_path / "test_new_guard.py", "test_new_guard", "rotate")

    result = _run_cli(str(tmp_path), "--write-baseline", str(baseline_path))

    assert result.returncode == 2
    assert "test_new_guard" in result.stderr
    assert "--allow-baseline-growth" in result.stderr
    assert baseline_path.read_text(encoding="utf-8") == accepted


def test_write_baseline_accepts_explicit_growth(tmp_path):
    """Growth is still possible, but only when it is spelled out."""
    _guard_module(tmp_path / "test_guard.py", "test_guard")
    baseline_path = tmp_path / "baseline.json"
    assert _run_cli(str(tmp_path), "--write-baseline", str(baseline_path)).returncode == 0

    _guard_module(tmp_path / "test_new_guard.py", "test_new_guard", "rotate")

    result = _run_cli(
        str(tmp_path),
        "--write-baseline",
        str(baseline_path),
        "--allow-baseline-growth",
    )

    assert result.returncode == 0
    assert "accepted growth" in result.stdout
    _missing_ids, orphan_ids = validator.load_baseline(baseline_path)
    assert any("test_new_guard" in finding_id for finding_id in orphan_ids)


def test_write_baseline_prunes_resolved_ids(tmp_path):
    """A fixed guard drops out of the ratchet file, so the debt can shrink."""
    _guard_module(tmp_path / "test_guard.py", "test_guard")
    _guard_module(tmp_path / "test_new_guard.py", "test_new_guard", "rotate")
    baseline_path = tmp_path / "baseline.json"
    assert _run_cli(str(tmp_path), "--write-baseline", str(baseline_path)).returncode == 0

    (tmp_path / "test_new_guard.py").unlink()

    result = _run_cli(str(tmp_path), "--write-baseline", str(baseline_path))

    assert result.returncode == 0
    assert "resolved id(s) removed" in result.stdout
    _missing_ids, orphan_ids = validator.load_baseline(baseline_path)
    assert len(orphan_ids) == 1


def test_baseline_mode_fails_while_resolved_id_remains(tmp_path):
    """Paying down debt must prune the ratchet file in the same change."""
    _guard_module(tmp_path / "test_guard.py", "test_guard")
    baseline_path = tmp_path / "baseline.json"
    assert _run_cli(str(tmp_path), "--write-baseline", str(baseline_path)).returncode == 0
    triage_path = _write_triage_for(baseline_path, tmp_path / "TRIAGE.md")
    assert (
        _run_cli(
            str(tmp_path), "--baseline", str(baseline_path), "--triage", str(triage_path)
        ).returncode
        == 0
    )

    # The guard doc is retired: the module stays (an empty scan is exit 2,
    # "cannot audit"), but the orphan advisory is gone.
    _write(
        tmp_path / "test_guard.py",
        'def test_guard():\n'
        '    """Plain test after the REGRESSION GUARD doc was retired."""\n'
        "    assert True\n",
    )

    result = _run_cli(
        str(tmp_path), "--baseline", str(baseline_path), "--triage", str(triage_path)
    )

    assert result.returncode == 1
    assert "RESOLVED" in result.stdout
    assert "test_guard" in result.stdout


def test_resolved_id_only_fails_in_ratchet_mode():
    """A resolved id is a lag problem, so only --baseline escalates it."""
    empty = {"stale": [], "missing": [], "orphan": [], "parse_errors": [], "strict": False}
    resolved = ("f::test_g::orphan::self",)

    assert validator.Report(**empty, resolved_ids=(), ratchet=False).hard_fail is False
    assert validator.Report(**empty, resolved_ids=resolved, ratchet=False).hard_fail is False
    assert validator.Report(**empty, resolved_ids=resolved, ratchet=True).hard_fail is True


def test_missing_baseline_degrades_to_advisory_mode(tmp_path):
    """A checkout that predates the baseline is audited, not blocked.

    Only the RATCHET needs history. STALE and PARSE-ERROR still hard-fail,
    so degrading the ratchet must not be a way to pass a broken tree.
    """
    _write(
        tmp_path / "test_guard.py",
        'def test_guard():\n'
        '    """REGRESSION GUARD for ``run``.\n\n'
        "    Invariant: ``run`` resets state.\n"
        '    """\n'
        "    assert True\n",
    )

    result = _run_cli(str(tmp_path), "--baseline", str(tmp_path / "absent.json"))

    assert result.returncode == 0
    assert "ratchet INACTIVE" in result.stderr


def test_advisory_mode_still_fails_on_stale_cross_link(tmp_path):
    """Missing baseline disables the ratchet, never the STALE contract."""
    _write(
        tmp_path / "test_stale.py",
        'def test_consumer():\n'
        '    """ANTI-FRAGILITY: depends on the guard.\n\n'
        "    Invariant: ``run`` cannot fail.\n\n"
        "    Guard: `test_missing_guard`.\n"
        '    """\n'
        "    assert True\n",
    )

    result = _run_cli(str(tmp_path), "--baseline", str(tmp_path / "absent.json"))

    assert result.returncode == 1
    assert "STALE" in result.stdout


def test_missing_baseline_fails_when_explicitly_required(tmp_path):
    """CI can demand the ratchet: --require-baseline makes absence an error."""
    _write(
        tmp_path / "test_guard.py",
        'def test_guard():\n'
        '    """REGRESSION GUARD for ``run``.\n\n'
        "    Invariant: ``run`` resets state.\n"
        '    """\n'
        "    assert True\n",
    )

    result = _run_cli(
        str(tmp_path),
        "--baseline",
        str(tmp_path / "absent.json"),
        "--require-baseline",
    )

    assert result.returncode == 2


def _triage_doc(path: Path, rows: list[str]) -> Path:
    header = "# Triage\n\n| Guard | Verdict | Why |\n| --- | --- | --- |\n"
    return _write(path, header + "".join(f"| `{row}` | keep | test |\n" for row in rows))


def _write_triage_for(baseline_path: Path, triage_path: Path) -> Path:
    """Write a minimal triage table covering every baselined orphan id."""
    _missing_ids, orphan_ids = validator.load_baseline(baseline_path)
    rows = [finding_id.rsplit("::orphan::", 1)[0] for finding_id in sorted(orphan_ids)]
    return _triage_doc(triage_path, rows=rows)


def _baselined_guard_key(baseline_path: Path) -> str:
    """Return the single baselined orphan's ``<file>::<test>`` triage key."""
    _missing_ids, orphan_ids = validator.load_baseline(baseline_path)
    (finding_id,) = orphan_ids
    return finding_id.rsplit("::orphan::", 1)[0]


def test_baselined_orphan_without_triage_row_fails(tmp_path):
    """Accepted debt must carry a recorded verdict, not just a baseline id."""
    _guard_module(tmp_path / "test_guard.py", "test_guard")
    baseline_path = tmp_path / "baseline.json"
    triage_path = _triage_doc(tmp_path / "TRIAGE.md", rows=[])
    assert _run_cli(str(tmp_path), "--write-baseline", str(baseline_path)).returncode == 0

    result = _run_cli(
        str(tmp_path),
        "--baseline",
        str(baseline_path),
        "--triage",
        str(triage_path),
    )

    assert result.returncode == 1
    assert "UNTRIAGED" in result.stdout
    assert "test_guard" in result.stdout


def test_triage_row_satisfies_baselined_orphan(tmp_path):
    _guard_module(tmp_path / "test_guard.py", "test_guard")
    baseline_path = tmp_path / "baseline.json"
    triage_path = tmp_path / "TRIAGE.md"
    assert _run_cli(str(tmp_path), "--write-baseline", str(baseline_path)).returncode == 0
    _triage_doc(triage_path, rows=[_baselined_guard_key(baseline_path)])

    result = _run_cli(
        str(tmp_path),
        "--baseline",
        str(baseline_path),
        "--triage",
        str(triage_path),
    )

    assert result.returncode == 0
    assert "UNTRIAGED" not in result.stdout
    assert "1 baselined advisor" in result.stdout


def test_triage_prose_mention_is_not_a_row(tmp_path):
    """Mentioning the guard in prose does not count as a recorded verdict."""
    _guard_module(tmp_path / "test_guard.py", "test_guard")
    baseline_path = tmp_path / "baseline.json"
    assert _run_cli(str(tmp_path), "--write-baseline", str(baseline_path)).returncode == 0
    guard_key = _baselined_guard_key(baseline_path)
    triage_path = _write(
        tmp_path / "TRIAGE.md",
        f"# Triage\n\nThe guard `{guard_key}` is discussed here but not tabled.\n",
    )

    result = _run_cli(
        str(tmp_path),
        "--baseline",
        str(baseline_path),
        "--triage",
        str(triage_path),
    )

    assert result.returncode == 1
    assert "UNTRIAGED" in result.stdout


def test_missing_triage_file_fails_for_baselined_orphans(tmp_path):
    _guard_module(tmp_path / "test_guard.py", "test_guard")
    baseline_path = tmp_path / "baseline.json"
    assert _run_cli(str(tmp_path), "--write-baseline", str(baseline_path)).returncode == 0

    result = _run_cli(
        str(tmp_path),
        "--baseline",
        str(baseline_path),
        "--triage",
        str(tmp_path / "absent.md"),
    )

    assert result.returncode == 1
    assert "triage file not found" in result.stdout
    assert "test_guard" in result.stdout


def test_triage_rows_are_not_required_without_a_baseline(tmp_path):
    """A plain audit has no accepted debt to account for."""
    _guard_module(tmp_path / "test_guard.py", "test_guard")

    result = _run_cli(
        str(tmp_path),
        "--triage",
        str(tmp_path / "absent.md"),
    )

    assert result.returncode == 0


def test_committed_baseline_is_well_formed():
    """The ratchet file must stay parseable and point at real test files.

    Kept deliberately cheap (no whole-suite rescan) so this module does not add
    load to the parallel suite; the ANTI-FRAGILITY gate in
    ``scripts/run_all_gates.py`` re-scans ``tests/`` and fails when a baselined
    finding is resolved or a new one appears.
    """
    missing_ids, orphan_ids = validator.load_baseline(
        REPO_ROOT / "scripts" / "anti_fragility_baseline.json"
    )

    assert not (missing_ids & orphan_ids)
    for finding_id in missing_ids | orphan_ids:
        file_part, test_name, kind, key = finding_id.split("::")
        assert kind in {"missing", "orphan"}, finding_id
        assert test_name.startswith("test_"), finding_id
        assert key, finding_id
        assert (REPO_ROOT / file_part).is_file(), finding_id

    triage_keys = validator.load_triage_keys(REPO_ROOT / "docs" / "ANTI_FRAGILITY_TRIAGE.md")
    assert triage_keys is not None, "the triage record must exist"
    for orphan_id in orphan_ids:
        assert orphan_id.rsplit("::orphan::", 1)[0] in triage_keys, orphan_id
