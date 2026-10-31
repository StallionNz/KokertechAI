"""tests/test_plugin_delete_file.py - Unit tests for soft delete and trash quarantine [ENH-12]."""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

import plugins.delete_file as pdf


class TestSoftDeleteFilePlugin(unittest.TestCase):
    """ANTI-FRAGILITY: Unit tests for [ENH-12] soft delete and trash quarantine."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="koker_del_test_")
        self._orig_ws = pdf.WORKSPACE_DIR
        pdf.WORKSPACE_DIR = self.tmp

    def tearDown(self):
        pdf.WORKSPACE_DIR = self._orig_ws
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_soft_delete_default_moves_to_trash_dir(self):
        """Soft delete by default moves target file to .trash/ inside workspace."""
        fpath = os.path.join(self.tmp, "target.txt")
        with open(fpath, "w", encoding="utf-8") as f:
            f.write("data")

        # Mock send2trash so it falls back to workspace quarantine
        with patch.dict("sys.modules", {"send2trash": None}):
            res = pdf.execute({"path": "target.txt"})
            self.assertIn("Successfully", res)
            self.assertIn("trash quarantine", res)
            self.assertFalse(os.path.exists(fpath))

            trash_dir = os.path.join(self.tmp, ".trash")
            self.assertTrue(os.path.isdir(trash_dir))
            trash_files = os.listdir(trash_dir)
            self.assertEqual(len(trash_files), 1)
            self.assertTrue(trash_files[0].endswith("target.txt"))

    def test_soft_delete_uses_send2trash_when_available(self):
        """When send2trash is available, invokes send2trash without creating .trash dir."""
        fpath = os.path.join(self.tmp, "recycled.txt")
        with open(fpath, "w", encoding="utf-8") as f:
            f.write("recyclable")

        from unittest.mock import MagicMock
        mock_mod = MagicMock()
        with patch.dict("sys.modules", {"send2trash": mock_mod}):
            res = pdf.execute({"path": "recycled.txt", "soft_delete": True})
            self.assertIn("recycled to OS trash", res)
            mock_mod.send2trash.assert_called_once_with(os.path.abspath(fpath))

    def test_permanent_delete_removes_file_directly(self):
        """Passing permanent=True or soft_delete=False permanently unlinks target."""
        fpath = os.path.join(self.tmp, "perm.txt")
        with open(fpath, "w", encoding="utf-8") as f:
            f.write("permanent")

        res = pdf.execute({"path": "perm.txt", "permanent": True})
        self.assertIn("Permanently deleted file", res)
        self.assertFalse(os.path.exists(fpath))

        trash_dir = os.path.join(self.tmp, ".trash")
        self.assertFalse(os.path.exists(trash_dir))

    def test_permanent_delete_directory(self):
        """Passing permanent=True on directory deletes directory tree directly."""
        dpath = os.path.join(self.tmp, "subfolder")
        os.makedirs(dpath, exist_ok=True)
        with open(os.path.join(dpath, "item.txt"), "w", encoding="utf-8") as f:
            f.write("inner")

        res = pdf.execute({"path": "subfolder", "permanent": True})
        self.assertIn("Permanently deleted directory and contents", res)
        self.assertFalse(os.path.exists(dpath))


if __name__ == "__main__":
    unittest.main()
