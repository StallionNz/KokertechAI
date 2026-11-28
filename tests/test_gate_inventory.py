"""Contract pin-tests for the pre-flight gate inventory.

The 2026-11-28 gate audit found the runner, ``AGENTS.md``, and CI had quietly
drifted apart (14 documented table rows, 13 runner gates, 9 CI-selected
gates, and a stale "315+ anchors" claim). These tests make the inventory a
deliberate contract: adding, renaming, or dropping a gate fails here until the
runner, the docs, and the CI selection agree.

``AGENTS.md`` is an internal working-set doc (gitignored, absent on a clean
clone), so its consistency check skips when the file is missing -- the same
skip-if-absent rule the continuity and corruption gates use.
"""
from __future__ import annotations

import importlib.util
import re
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
RUNNER_PATH = PROJECT_ROOT / "scripts" / "run_all_gates.py"

# The runner's public gate list, in execution order. Changing it is a
# deliberate act: update this tuple, AGENTS.md, and the CI expectations in the
# same change.
EXPECTED_GATE_IDS = (
    "section11",
    "freebuff_tables",
    "test_counts",
    "anchors",
    "known_anchors",
    "lint",
    "silent_catch",
    "singleton_reset",
    "no_corruption",
    "continuity",
    "doc_drift",
    "config_mode_pins",
    "anti_fragility",
)

# Gates whose only input is an unpublished working-set doc: they must stay out
# of the CI selection (they SKIP, and --strict would turn that into a failure).
WORKING_SET_GATE_IDS = {
    "section11",
    "freebuff_tables",
    "no_corruption",
    "continuity",
}

# Table rows of the form: | **Gate 1** | `python scripts/foo.py` | ...
_AGENTS_ROW_RE = re.compile(r"^\|\s*[^|]*\|\s*`python ([^`]+)`", re.MULTILINE)


def _load_runner():
    """Import the runner by path (scripts/ is not a package)."""
    spec = importlib.util.spec_from_file_location(
        "_run_all_gates_inventory_for_test_only", str(RUNNER_PATH)
    )
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class TestRunnerInventory(unittest.TestCase):
    """The runner's GATES list is the single source of the gate inventory."""

    @classmethod
    def setUpClass(cls):
        cls.runner = _load_runner()
        cls.gates = list(cls.runner.GATES)

    def test_gate_ids_are_the_pinned_contract(self):
        actual = tuple(str(g["id"]) for g in self.gates)
        self.assertEqual(
            actual,
            EXPECTED_GATE_IDS,
            "Runner gate ids changed. Update EXPECTED_GATE_IDS, the AGENTS.md "
            "gate table, and the CI contract together.",
        )

    def test_every_gate_script_exists(self):
        missing = [
            str(g["script"])
            for g in self.gates
            if not (PROJECT_ROOT / str(g["script"])).is_file()
        ]
        self.assertEqual(
            missing,
            [],
            f"Gate scripts referenced by the runner do not exist: {missing!r}",
        )

    def test_gate_scripts_are_unique(self):
        scripts = [str(g["script"]) for g in self.gates]
        self.assertEqual(
            len(scripts), len(set(scripts)), "Two gates point at one script."
        )

    def test_gate_args_reference_existing_paths(self):
        for gate in self.gates:
            for arg in gate.get("args", []):
                target = PROJECT_ROOT / str(arg)
                if str(arg).endswith((".py", ".json", ".md")) or str(arg).endswith("/"):
                    self.assertTrue(
                        target.exists(),
                        f"Gate {gate['id']!r} argument does not exist: {arg}",
                    )

    def test_working_set_gates_are_not_ci_selected(self):
        tracked = {str(g["id"]) for g in self.gates if g.get("tracked", True)}
        self.assertEqual(
            tracked & WORKING_SET_GATE_IDS,
            set(),
            "A working-set gate is marked tracked, so --ci would run it and "
            "--strict would fail its SKIP on a clean clone.",
        )

    def test_optional_tests_gate_is_declared_but_not_default(self):
        """Gate 5 is reachable via --with-tests without changing the inventory."""
        tests_gate = self.runner.TESTS_GATE
        self.assertEqual(str(tests_gate["id"]), "pytest")
        self.assertTrue(
            (PROJECT_ROOT / str(tests_gate["script"])).is_file(),
            f"Gate 5 script missing: {tests_gate['script']}",
        )
        self.assertIsNone(tests_gate.get("timeout"))
        self.assertNotIn(
            str(tests_gate["script"]),
            {str(g["script"]) for g in self.gates},
            "Gate 5 must stay out of the default 13-gate set.",
        )

    def test_ci_gate_count_is_pinned(self):
        tracked = [g for g in self.gates if g.get("tracked", True)]
        self.assertEqual(
            len(tracked),
            9,
            "CI gate selection changed; confirm the new gate is meaningful on "
            "a clean checkout, then update this pin.",
        )


class TestAgentsInventory(unittest.TestCase):
    """AGENTS.md documents the same gates the runner executes."""

    @classmethod
    def setUpClass(cls):
        cls.agents = PROJECT_ROOT / "AGENTS.md"
        cls.runner = _load_runner()
        cls.runner_scripts = {str(g["script"]) for g in cls.runner.GATES}

    def _text(self):
        if not self.agents.is_file():
            self.skipTest("AGENTS.md is a gitignored working-set doc; absent here")
        return self.agents.read_text(encoding="utf-8")

    def test_agents_documents_every_runner_gate(self):
        documented = {
            match.group(1).split()[0]
            for match in _AGENTS_ROW_RE.finditer(self._text())
        }
        missing = self.runner_scripts - documented
        self.assertEqual(
            missing,
            set(),
            f"AGENTS.md gate table is missing runner gate(s): {sorted(missing)}",
        )

    def test_agents_lists_no_gate_the_runner_lacks(self):
        documented = {
            match.group(1).split()[0]
            for match in _AGENTS_ROW_RE.finditer(self._text())
        }
        # Gate 5 is documented as `pytest` and runs through the chunked runner,
        # so it is not in GATES by design.
        stale = {
            script for script in documented
            if script.startswith("scripts/")
            and script not in self.runner_scripts
            and script != "scripts/run_parallel_chunked.py"
        }
        self.assertEqual(
            stale,
            set(),
            f"AGENTS.md documents gate script(s) the runner does not run: {sorted(stale)}",
        )

    def test_agents_gate_count_claim_matches_runner(self):
        text = self._text()
        self.assertEqual(len(self.runner.GATES), len(EXPECTED_GATE_IDS))
        self.assertIn(
            f"{len(self.runner.GATES)} script-based gates",
            text,
            "AGENTS.md must state the runner's real gate count "
            f"({len(self.runner.GATES)}).",
        )


if __name__ == "__main__":
    unittest.main()
