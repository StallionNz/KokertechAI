"""tests/test_resource_history.py — Comprehensive unit tests for ResourceHistoryRingBuffer."""

import json
import os
import tempfile
import unittest

from resource_history import ResourceHistoryRingBuffer


class TestResourceHistoryRingBuffer(unittest.TestCase):
    """Unit tests for ResourceHistoryRingBuffer operations and persistence."""

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.save_path = os.path.join(self.tmp_dir.name, "history.json")

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_push_and_len(self):
        buf = ResourceHistoryRingBuffer(max_entries=5, save_path=self.save_path)
        self.assertEqual(len(buf), 0)

        buf.push(cpu=10.0, ram=20.0, vram=30.0, disk=40.0)
        self.assertEqual(len(buf), 1)

        entry = buf[0]
        self.assertEqual(entry["cpu"], 10.0)
        self.assertEqual(entry["ram"], 20.0)
        self.assertEqual(entry["vram"], 30.0)
        self.assertEqual(entry["disk"], 40.0)
        self.assertIn("ts", entry)

    def test_ring_buffer_capacity_trim(self):
        buf = ResourceHistoryRingBuffer(max_entries=3, save_path=self.save_path)
        for i in range(5):
            buf.push(cpu=float(i), ram=0.0, vram=0.0, disk=0.0)

        self.assertEqual(len(buf), 3)
        series = buf.get_series("cpu")
        self.assertEqual(series, [2.0, 3.0, 4.0])

    def test_get_series_missing_metric(self):
        buf = ResourceHistoryRingBuffer(max_entries=5, save_path=self.save_path)
        buf.push(cpu=15.5, ram=45.0, vram=10.0, disk=5.0)

        series = buf.get_series("cpu")
        self.assertEqual(series, [15.5])

        empty_series = buf.get_series("non_existent")
        self.assertEqual(empty_series, [])

    def test_latest_entries(self):
        buf = ResourceHistoryRingBuffer(max_entries=10, save_path=self.save_path)
        for i in range(5):
            buf.push(cpu=float(i), ram=0.0, vram=0.0, disk=0.0)

        latest_two = buf.latest(n=2)
        self.assertEqual(len(latest_two), 2)
        self.assertEqual(latest_two[0]["cpu"], 3.0)
        self.assertEqual(latest_two[1]["cpu"], 4.0)

        # Empty buffer case
        empty_buf = ResourceHistoryRingBuffer(max_entries=5, save_path=self.save_path)
        self.assertEqual(empty_buf.latest(5), [])

    def test_clear(self):
        buf = ResourceHistoryRingBuffer(max_entries=5, save_path=self.save_path)
        buf.push(cpu=1.0, ram=2.0, vram=3.0, disk=4.0)
        self.assertEqual(len(buf), 1)

        buf.clear()
        self.assertEqual(len(buf), 0)
        self.assertEqual(buf.latest(), [])

    def test_save_and_load_roundtrip(self):
        buf = ResourceHistoryRingBuffer(max_entries=5, save_path=self.save_path)
        buf.push(cpu=12.0, ram=34.0, vram=56.0, disk=78.0)
        buf.save()

        self.assertTrue(os.path.exists(self.save_path))
        with open(self.save_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        self.assertEqual(len(data), 1)
        self.assertEqual(data[0]["cpu"], 12.0)

        # Load from disk
        loaded_buf = ResourceHistoryRingBuffer.load(self.save_path, max_entries=5)
        self.assertEqual(len(loaded_buf), 1)
        self.assertEqual(loaded_buf[0]["cpu"], 12.0)

    def test_save_immediate_creates_parent_dirs(self):
        nested_path = os.path.join(self.tmp_dir.name, "nested", "sub", "history.json")
        buf = ResourceHistoryRingBuffer(max_entries=5, save_path=nested_path)
        buf.push(cpu=1.0, ram=2.0, vram=3.0, disk=4.0)
        buf.save_immediate()

        self.assertTrue(os.path.exists(nested_path))

    def test_load_nonexistent_or_corrupt_file(self):
        nonexistent_path = os.path.join(self.tmp_dir.name, "nonexistent.json")
        buf1 = ResourceHistoryRingBuffer.load(nonexistent_path)
        self.assertEqual(len(buf1), 0)

        corrupt_path = os.path.join(self.tmp_dir.name, "corrupt.json")
        with open(corrupt_path, "w", encoding="utf-8") as f:
            f.write("{ not valid json ]")

        buf2 = ResourceHistoryRingBuffer.load(corrupt_path)
        self.assertEqual(len(buf2), 0)
