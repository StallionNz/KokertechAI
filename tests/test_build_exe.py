"""tests/test_build_exe.py — Dedicated unit tests for PyInstaller packaging helper."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, mock_open, patch

from scripts import build_exe


class TestBuildExeCommandConstruction(unittest.TestCase):
    """Test command construction and flag configuration in scripts/build_exe.py."""

    def test_build_exe_detects_running_process_and_aborts(self):
        """ANTI-FRAGILITY: build_exe aborts with error 1 if kokertechai.exe is currently active."""
        mock_proc = MagicMock()
        mock_proc.info = {"name": "kokertechai.exe", "pid": 12345}

        with patch("sys.argv", ["build_exe.py"]), \
             patch("psutil.process_iter", return_value=[mock_proc]):
            ret = build_exe.main()

        self.assertEqual(ret, 1)

    def test_build_exe_constructs_onedir_command_with_all_data_and_hidden_imports(self):
        """ANTI-FRAGILITY: build_exe passes required bundle data paths and hidden imports."""
        captured_cmd = []

        def fake_call(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return 0

        with patch("sys.argv", ["build_exe.py", "--onedir"]), \
             patch("psutil.process_iter", return_value=[]), \
             patch("subprocess.call", side_effect=fake_call), \
             patch("os.makedirs"), \
             patch("builtins.open", mock_open()):
            ret = build_exe.main()

        self.assertEqual(ret, 0)
        self.assertIn("--name=KokertechAI", captured_cmd)
        self.assertIn("--onedir", captured_cmd)
        self.assertIn("--windowed", captured_cmd)

        # Verify key data bundle entries
        add_data_entries = [arg for arg in captured_cmd if arg.startswith("--add-data=")]
        for folder in ("assets", "plugins", "vault", "services", "tabs", "cli", "static"):
            self.assertTrue(
                any(folder in entry for entry in add_data_entries),
                f"Expected {folder} in PyInstaller --add-data bundle",
            )

        # Verify hidden imports
        hidden_imports = [arg.replace("--hidden-import=", "") for arg in captured_cmd if arg.startswith("--hidden-import=")]
        for mod in ("PyQt6", "config", "memory_vault", "vault", "services", "tabs", "cli", "cli.commands", "cli.session"):
            self.assertIn(mod, hidden_imports)

    def test_build_exe_supports_onefile_flag(self):
        """ANTI-FRAGILITY: build_exe --onefile sets the --onefile flag."""
        captured_cmd = []

        def fake_call(cmd, **kwargs):
            captured_cmd.extend(cmd)
            return 0

        with patch("sys.argv", ["build_exe.py", "--onefile"]), \
             patch("psutil.process_iter", return_value=[]), \
             patch("subprocess.call", side_effect=fake_call), \
             patch("os.makedirs"), \
             patch("builtins.open", mock_open()):
            ret = build_exe.main()

        self.assertEqual(ret, 0)
        self.assertIn("--onefile", captured_cmd)
        self.assertNotIn("--onedir", captured_cmd)


if __name__ == "__main__":
    unittest.main()
