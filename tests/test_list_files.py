"""tests/test_list_files.py - Unit tests for plugins/list_files.py pagination and safety bounds [ENH-14]."""
import os
import tempfile
import unittest
from unittest.mock import patch

from config import WORKSPACE_DIR
import plugins.list_files as list_files_plugin


class TestListFilesPagination(unittest.TestCase):
    """ANTI-FRAGILITY: list_files pagination, sorting, and truncation safeguards [ENH-14]."""

    def setUp(self):
        self.tmpdir = tempfile.mkdtemp(prefix="koker_list_files_")
        self._orig_workspace = WORKSPACE_DIR

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmpdir, ignore_errors=True)

    def test_default_limit_caps_at_100_with_truncation_notice(self):
        """Directories with >100 items default to limit=100 and append a truncation note."""
        # Create 120 files
        for i in range(120):
            open(os.path.join(self.tmpdir, f"file_{i:03d}.txt"), "w").close()

        with patch.object(list_files_plugin, "WORKSPACE_DIR", self.tmpdir):
            result = list_files_plugin.execute({"path": "."})

        self.assertIn("120 total, showing 100", result)
        self.assertIn("[... 20 more items truncated. Use limit=... or offset=... to view more]", result)
        lines = [l for l in result.splitlines() if l.startswith("[FILE]")]
        self.assertEqual(len(lines), 100)

    def test_limit_clamped_to_500_max(self):
        """Requesting limit=1000 is safely clamped to 500."""
        for i in range(550):
            open(os.path.join(self.tmpdir, f"dense_{i:03d}.txt"), "w").close()

        with patch.object(list_files_plugin, "WORKSPACE_DIR", self.tmpdir):
            result = list_files_plugin.execute({"path": ".", "limit": 1000})

        self.assertIn("550 total, showing 500", result)
        self.assertIn("[... 50 more items truncated.", result)
        lines = [l for l in result.splitlines() if l.startswith("[FILE]")]
        self.assertEqual(len(lines), 500)

    def test_offset_pagination(self):
        """Offset skips the first N items."""
        for i in range(10):
            open(os.path.join(self.tmpdir, f"page_{i:02d}.txt"), "w").close()

        with patch.object(list_files_plugin, "WORKSPACE_DIR", self.tmpdir):
            result = list_files_plugin.execute({"path": ".", "limit": 3, "offset": 5})

        self.assertIn("10 total, showing 3", result)
        self.assertIn("[offset 5, limit 3]", result)
        self.assertIn("page_05.txt", result)
        self.assertIn("page_06.txt", result)
        self.assertIn("page_07.txt", result)
        self.assertNotIn("page_04.txt", result)
        self.assertNotIn("page_08.txt", result)

    def test_dirs_first_sorting(self):
        """Directories appear before files when dirs_first=True (default)."""
        os.makedirs(os.path.join(self.tmpdir, "z_dir"), exist_ok=True)
        os.makedirs(os.path.join(self.tmpdir, "a_dir"), exist_ok=True)
        open(os.path.join(self.tmpdir, "a_file.txt"), "w").close()
        open(os.path.join(self.tmpdir, "z_file.txt"), "w").close()

        with patch.object(list_files_plugin, "WORKSPACE_DIR", self.tmpdir):
            result = list_files_plugin.execute({"path": ".", "dirs_first": True})

        lines = [l for l in result.splitlines() if l.startswith("[DIR]") or l.startswith("[FILE]")]
        self.assertEqual(lines[0], "[DIR] a_dir")
        self.assertEqual(lines[1], "[DIR] z_dir")
        self.assertEqual(lines[2], "[FILE] a_file.txt")
        self.assertEqual(lines[3], "[FILE] z_file.txt")

    def test_path_traversal_blocked(self):
        """Attempting to list files outside workspace returns security exception."""
        with patch.object(list_files_plugin, "WORKSPACE_DIR", self.tmpdir):
            result = list_files_plugin.execute({"path": "../../"})

        self.assertIn("Security Exception", result)

    def test_glob_pattern_filtering(self):
        """[EXT-21] Verify glob pattern filtering in list_files plugin."""
        open(os.path.join(self.tmpdir, "script_1.py"), "w").close()
        open(os.path.join(self.tmpdir, "script_2.py"), "w").close()
        open(os.path.join(self.tmpdir, "notes.txt"), "w").close()
        open(os.path.join(self.tmpdir, "data.json"), "w").close()

        with patch.object(list_files_plugin, "WORKSPACE_DIR", self.tmpdir):
            res_py = list_files_plugin.execute({"path": ".", "pattern": "*.py"})
            res_txt = list_files_plugin.execute({"path": ".", "pattern": "*.txt"})
            res_none = list_files_plugin.execute({"path": ".", "pattern": "*.csv"})

        self.assertIn("script_1.py", res_py)
        self.assertIn("script_2.py", res_py)
        self.assertNotIn("notes.txt", res_py)
        self.assertNotIn("data.json", res_py)

        self.assertIn("notes.txt", res_txt)
        self.assertNotIn("script_1.py", res_txt)

        self.assertIn("No files in", res_none)
        self.assertIn("match pattern '*.csv'", res_none)



if __name__ == "__main__":
    unittest.main()
