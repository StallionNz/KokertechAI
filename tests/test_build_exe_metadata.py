"""tests/test_build_exe_metadata.py -- Unit tests for Windows executable metadata generation [EXT-34]."""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from scripts.build_exe import (
    create_version_info_file,
    get_project_version,
    main,
)


class TestBuildExeMetadata(unittest.TestCase):
    """Test suite for Windows version info resource generation and PyInstaller integration [EXT-34]."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="kt_test_version_info_")

    def tearDown(self):
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_get_project_version_fallback_when_no_changelog(self):
        """ANTI-FRAGILITY: [EXT-34] Gracefully returns default version if CHANGELOG.md is absent."""
        v_tuple, v_str = get_project_version(workspace_dir=self.temp_dir)
        self.assertEqual(v_tuple, (0, 42, 0, 0))
        self.assertEqual(v_str, "0.42.0")

    def test_get_project_version_parses_changelog(self):
        """ANTI-FRAGILITY: [EXT-34] Successfully parses latest release version from CHANGELOG.md."""
        changelog_path = os.path.join(self.temp_dir, "CHANGELOG.md")
        with open(changelog_path, "w", encoding="utf-8") as f:
            f.write("# Changelog\n\n## [1.2.3] - 2026-11-03\n- Feature notes\n")

        v_tuple, v_str = get_project_version(workspace_dir=self.temp_dir)
        self.assertEqual(v_tuple, (1, 2, 3, 0))
        self.assertEqual(v_str, "1.2.3")

    def test_create_version_info_file_writes_expected_tokens(self):
        """ANTI-FRAGILITY: [EXT-34] Generates file with VSVersionInfo, FileVersion, and CompanyName."""
        out_path = os.path.join(self.temp_dir, "version_info.txt")
        res = create_version_info_file(
            output_path=out_path,
            version_tuple=(0, 37, 0, 0),
            version_str="0.37.0",
            company_name="KokertechAI",
            file_description="KokertechAI Desktop Automation System",
            copyright_str="Copyright (c) 2026 Jacques de Koker",
            product_name="KokertechAI",
        )
        self.assertEqual(res, out_path)
        self.assertTrue(os.path.isfile(out_path))

        with open(out_path, "r", encoding="utf-8") as f:
            content = f.read()

        self.assertIn("VSVersionInfo", content)
        self.assertIn("FixedFileInfo", content)
        self.assertIn("StringFileInfo", content)
        self.assertIn("VarFileInfo", content)
        self.assertIn("CompanyName", content)
        self.assertIn("KokertechAI", content)
        self.assertIn("0.37.0", content)
        self.assertIn("Copyright (c) 2026 Jacques de Koker", content)

    def test_version_info_file_parses_via_pyinstaller_deserializer(self):
        """ANTI-FRAGILITY: [EXT-34] Generated file is valid and deserializable by PyInstaller."""
        import PyInstaller.utils.win32.versioninfo as vi

        out_path = os.path.join(self.temp_dir, "version_info.txt")
        create_version_info_file(
            output_path=out_path,
            version_tuple=(0, 37, 0, 0),
            version_str="0.37.0",
        )

        loaded = vi.load_version_info_from_text_file(out_path)
        self.assertIsInstance(loaded, vi.VSVersionInfo)
        self.assertEqual(len(loaded.kids), 2)

        # Inspect StringTable kids
        string_table = loaded.kids[0].kids[0]
        string_dict = {item.name: item.val for item in string_table.kids}
        self.assertEqual(string_dict.get("FileVersion"), "0.37.0")
        self.assertEqual(string_dict.get("ProductVersion"), "0.37.0")
        self.assertEqual(string_dict.get("CompanyName"), "KokertechAI")

    def test_main_passes_version_file_flag(self):
        """ANTI-FRAGILITY: [EXT-34] main() constructs PyInstaller command containing --version-file."""
        captured_cmd = []

        def mock_call(cmd, cwd=None):
            captured_cmd.extend(cmd)
            return 0

        with patch("subprocess.call", side_effect=mock_call), \
             patch("psutil.process_iter", return_value=[]), \
             patch("sys.argv", ["build_exe.py", "--onedir"]), \
             patch("scripts.build_exe.WORKSPACE_DIR", self.temp_dir):
            ret = main()

        self.assertEqual(ret, 0)
        has_version_flag = any(arg.startswith("--version-file=") for arg in captured_cmd)
        self.assertTrue(has_version_flag, f"--version-file flag missing in cmd: {captured_cmd}")


if __name__ == "__main__":
    unittest.main()
