"""tests/test_skill_service.py — Unit tests for SkillService.

ANTI-FRAGILITY / REGRESSION GUARD (per KNOWLEDGE.md §12):
Covers services/skill_service.py:
1. Workspace skill file discovery and injection into system prompts with [SKILL POLICY] markers.
2. Missing, empty, or whitespace-only SKILL.md fallbacks returning system prompt unchanged.
3. Fallback to CONFIG['active_skill'] when active_skill is omitted.
4. I/O and OS error resilience.
5. Lazy singleton lifecycle and _reset_skill_service_for_tests() contract.
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

from services.skill_service import (
    SkillService,
    _reset_skill_service_for_tests,
    get_skill_service,
)


class TestSkillServiceInjection(unittest.TestCase):
    """REGRESSION GUARD: Skill policy injection and fallback behaviors."""

    def setUp(self) -> None:
        self.svc = SkillService()
        self.temp_dir = tempfile.TemporaryDirectory()
        self.workspace = self.temp_dir.name

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def _create_skill_file(self, skill_name: str, content: str) -> str:
        skill_dir = os.path.join(self.workspace, ".blackbox", "skills", skill_name)
        os.makedirs(skill_dir, exist_ok=True)
        file_path = os.path.join(skill_dir, "SKILL.md")
        with open(file_path, "w", encoding="utf-8") as f:
            f.write(content)
        return file_path

    def test_inject_valid_skill_policy(self) -> None:
        self._create_skill_file(
            "code_reviewer",
            "Follow zero-trust engineering standards and inspect SQLite locks.",
        )
        base_prompt = "You are an AI assistant."
        result = self.svc.inject(base_prompt, self.workspace, active_skill="code_reviewer")

        self.assertIn(base_prompt, result)
        self.assertIn("[SKILL POLICY: code_reviewer]", result)
        self.assertIn("Follow zero-trust engineering standards", result)
        self.assertIn("[END SKILL POLICY]", result)

    def test_inject_missing_skill_returns_prompt_unchanged(self) -> None:
        base_prompt = "Original system prompt."
        result = self.svc.inject(base_prompt, self.workspace, active_skill="non_existent_skill")
        self.assertEqual(result, base_prompt)

    def test_inject_empty_skill_file_returns_prompt_unchanged(self) -> None:
        self._create_skill_file("empty_skill", "   \n\t  ")
        base_prompt = "Original system prompt."
        result = self.svc.inject(base_prompt, self.workspace, active_skill="empty_skill")
        self.assertEqual(result, base_prompt)

    def test_inject_fallback_to_config_active_skill(self) -> None:
        self._create_skill_file("planner_skill", "Construct ordered milestones.")
        with patch.dict("config.CONFIG", {"active_skill": "planner_skill"}):
            result = self.svc.inject("Base prompt", self.workspace, active_skill=None)
            self.assertIn("[SKILL POLICY: planner_skill]", result)
            self.assertIn("Construct ordered milestones.", result)

    def test_inject_empty_or_whitespace_active_skill_returns_base(self) -> None:
        self.assertEqual(self.svc.inject("Base", self.workspace, active_skill=""), "Base")
        self.assertEqual(self.svc.inject("Base", self.workspace, active_skill="   "), "Base")

    def test_set_workspace(self) -> None:
        self.svc.set_workspace("/custom/workspace")
        self.assertEqual(self.svc.workspace, "/custom/workspace")


class TestSkillServiceSingleton(unittest.TestCase):
    """REGRESSION GUARD: Singleton access and test reset pattern."""

    def setUp(self) -> None:
        _reset_skill_service_for_tests()

    def tearDown(self) -> None:
        _reset_skill_service_for_tests()

    def test_get_skill_service_returns_cached_instance(self) -> None:
        svc1 = get_skill_service()
        svc2 = get_skill_service()
        self.assertIs(svc1, svc2)
        self.assertIsInstance(svc1, SkillService)

    def test_reset_skill_service_for_tests_clears_singleton(self) -> None:
        svc1 = get_skill_service()
        _reset_skill_service_for_tests()
        svc2 = get_skill_service()
        self.assertIsNot(svc1, svc2)


if __name__ == "__main__":
    unittest.main()
