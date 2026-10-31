"""
tests/test_read_file_slicing.py

Tests line slicing capabilities for plugins/read_file.py (ENH-15).
"""

import os
import shutil
import tempfile
import unittest

import plugins.read_file


class TestReadFileSlicing(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="kokertech_read_slice_")
        self.old_workspace = plugins.read_file.WORKSPACE_DIR
        plugins.read_file.WORKSPACE_DIR = self.tmp

        # Create a sample multi-line file
        self.sample_file = os.path.join(self.tmp, "sample.txt")
        with open(self.sample_file, "w", encoding="utf-8") as f:
            for i in range(1, 101):
                f.write(f"Line {i} content\n")

    def tearDown(self):
        plugins.read_file.WORKSPACE_DIR = self.old_workspace
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_read_file_default_full_read(self):
        result = plugins.read_file.execute({"path": "sample.txt"})
        self.assertIn("Line 1 content", result)
        self.assertIn("Line 100 content", result)

    def test_read_file_slice_range(self):
        result = plugins.read_file.execute({
            "path": "sample.txt",
            "start_line": 10,
            "end_line": 15
        })
        self.assertIn("Line 10 content", result)
        self.assertIn("Line 15 content", result)
        self.assertNotIn("Line 9 content", result)
        self.assertNotIn("Line 16 content", result)

    def test_read_file_slice_start_only(self):
        result = plugins.read_file.execute({
            "path": "sample.txt",
            "start_line": 95
        })
        self.assertIn("Line 95 content", result)
        self.assertIn("Line 100 content", result)
        self.assertNotIn("Line 94 content", result)

    def test_read_file_slice_invalid_range(self):
        result = plugins.read_file.execute({
            "path": "sample.txt",
            "start_line": 50,
            "end_line": 20
        })
        self.assertIn("Invalid line range", result)
