"""Tests for scripts/safe_subprocess.py -- Safe subprocess execution."""
import sys
import unittest
from scripts.safe_subprocess import (
    sanitize_shell_command,
    run_with_limits,
)


class TestSafeSubprocess(unittest.TestCase):
    """Tests for safe_subprocess functions and shell execution."""

    def test_sanitize_shell_command_list(self):
        """ANTI-FRAGILITY: [ENH-49] sanitize_shell_command quotes tokens with spaces."""
        tokens = ["python", "-c", "print('hello world')"]
        cmd_str = sanitize_shell_command(tokens)
        self.assertIn("python -c", cmd_str)
        self.assertTrue(cmd_str.startswith("python"))

    def test_sanitize_shell_command_str(self):
        """ANTI-FRAGILITY: [ENH-49] sanitize_shell_command strips whitespace from strings."""
        cmd_str = sanitize_shell_command("  echo test  ")
        self.assertEqual(cmd_str, "echo test")

    def test_sanitize_shell_command_invalid_type(self):
        """ANTI-FRAGILITY: [ENH-49] sanitize_shell_command raises TypeError on invalid types."""
        with self.assertRaises(TypeError):
            sanitize_shell_command(12345)

    def test_run_with_limits_shell_true_list_command(self):
        """ANTI-FRAGILITY: [ENH-49] run_with_limits converts list to properly quoted shell command."""
        res = run_with_limits(  # noqa: S604
            [sys.executable, "-c", "import sys; sys.stdout.write('safe_subprocess_ok')"],
            shell=True,  # noqa: S604
            timeout=10,
        )
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout.strip(), "safe_subprocess_ok")

    def test_run_with_limits_shell_true_string_command(self):
        """ANTI-FRAGILITY: [ENH-49] run_with_limits executes sanitized string command under shell=True."""
        cmd = f'"{sys.executable}" -c "print(1 + 1)"'
        res = run_with_limits(cmd, shell=True, timeout=10)  # noqa: S604
        self.assertEqual(res.returncode, 0)
        self.assertEqual(res.stdout.strip(), "2")


if __name__ == "__main__":
    unittest.main()
