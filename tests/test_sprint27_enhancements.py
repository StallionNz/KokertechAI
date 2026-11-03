"""Unit tests for Sprint 27 enhancements [ENH-31, ENH-47, ENH-39].

Tests cover:
1. calculate_temporal_decay in vault.journal (timestamp hoisting, multiple formats, deterministic now)
2. vectorized_cosine_similarity in vault.search (2D matrix, zero vectors, mathematical equivalence)
3. tail_read_jsonl and read_recent_audit_entries in services.tool_execution_service
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import os
import shutil
import tempfile
import unittest

import numpy as np

from vault.journal import calculate_temporal_decay
from vault.search import _cosine_similarity, vectorized_cosine_similarity
from services.tool_execution_service import ToolExecutionService, tail_read_jsonl


class TestTemporalDecayOptimization(unittest.TestCase):
    """[ENH-31] Tests for calculate_temporal_decay single-timestamp optimization."""

    def test_decay_iso_string(self):
        now = datetime(2026, 11, 3, 12, 0, 0, tzinfo=timezone.utc)
        ts_past = (now - timedelta(hours=24)).isoformat()
        decay = calculate_temporal_decay(ts_past, half_life_hours=24.0, now=now)
        # exp(-24 / 24) = exp(-1) ≈ 0.367879
        self.assertAlmostEqual(decay, 0.367879, places=4)

    def test_decay_formatted_string(self):
        now = datetime(2026, 11, 3, 12, 0, 0, tzinfo=timezone.utc)
        ts_past = (now - timedelta(hours=48)).strftime("%Y-%m-%d %H:%M:%S")
        decay = calculate_temporal_decay(ts_past, half_life_hours=24.0, now=now)
        # exp(-48 / 24) = exp(-2) ≈ 0.135335
        self.assertAlmostEqual(decay, 0.135335, places=4)

    def test_decay_datetime_object(self):
        now = datetime(2026, 11, 3, 12, 0, 0, tzinfo=timezone.utc)
        ts_past = now - timedelta(hours=12)
        decay = calculate_temporal_decay(ts_past, half_life_hours=24.0, now=now)
        # exp(-12 / 24) = exp(-0.5) ≈ 0.60653
        self.assertAlmostEqual(decay, 0.60653, places=4)

    def test_decay_unix_timestamp(self):
        now = datetime(2026, 11, 3, 12, 0, 0, tzinfo=timezone.utc)
        ts_past = (now - timedelta(hours=24)).timestamp()
        decay = calculate_temporal_decay(ts_past, half_life_hours=24.0, now=now)
        self.assertAlmostEqual(decay, 0.367879, places=4)

    def test_decay_invalid_inputs_return_one(self):
        self.assertEqual(calculate_temporal_decay(None), 1.0)
        self.assertEqual(calculate_temporal_decay(""), 1.0)
        self.assertEqual(calculate_temporal_decay("invalid-date-string"), 1.0)
        self.assertEqual(calculate_temporal_decay([], half_life_hours=24.0), 1.0)

    def test_decay_future_timestamp_clamped(self):
        now = datetime(2026, 11, 3, 12, 0, 0, tzinfo=timezone.utc)
        future_ts = (now + timedelta(hours=5)).isoformat()
        decay = calculate_temporal_decay(future_ts, half_life_hours=24.0, now=now)
        self.assertEqual(decay, 1.0)

    def test_decay_deterministic_across_loop(self):
        now = datetime.now(timezone.utc)
        ts = (now - timedelta(hours=10)).isoformat()
        results = [calculate_temporal_decay(ts, half_life_hours=24.0, now=now) for _ in range(50)]
        self.assertEqual(len(set(results)), 1)


class TestVectorizedCosineSimilarity(unittest.TestCase):
    """[ENH-47] Tests for vectorized_cosine_similarity."""

    def test_single_vector_matches_scalar_cosine(self):
        q = np.array([1.0, 2.0, 3.0], dtype=np.float32)
        v = np.array([4.0, 5.0, 6.0], dtype=np.float32)
        scalar = _cosine_similarity(q, v)
        vectorized = vectorized_cosine_similarity(q, v)
        self.assertEqual(vectorized.shape, (1,))
        self.assertAlmostEqual(float(vectorized[0]), scalar, places=5)

    def test_2d_matrix_bulk_computation(self):
        q = np.array([1.0, 0.0, 0.0], dtype=np.float32)
        matrix = np.array([
            [1.0, 0.0, 0.0],   # identical -> 1.0
            [-1.0, 0.0, 0.0],  # opposite -> -1.0
            [0.0, 1.0, 0.0],   # orthogonal -> 0.0
            [0.5, 0.5, 0.0],   # diagonal -> ~0.7071
        ], dtype=np.float32)
        scores = vectorized_cosine_similarity(q, matrix)
        self.assertEqual(scores.shape, (4,))
        self.assertAlmostEqual(scores[0], 1.0, places=5)
        self.assertAlmostEqual(scores[1], -1.0, places=5)
        self.assertAlmostEqual(scores[2], 0.0, places=5)
        self.assertAlmostEqual(scores[3], float(1.0 / np.sqrt(2.0)), places=4)

    def test_zero_norm_vectors_handled_gracefully(self):
        q = np.array([1.0, 1.0], dtype=np.float32)
        matrix = np.array([
            [0.0, 0.0],
            [1.0, 1.0],
        ], dtype=np.float32)
        scores = vectorized_cosine_similarity(q, matrix)
        self.assertEqual(scores.shape, (2,))
        self.assertEqual(scores[0], 0.0)
        self.assertAlmostEqual(scores[1], 1.0, places=5)

    def test_zero_norm_query_returns_zeros(self):
        q = np.array([0.0, 0.0], dtype=np.float32)
        matrix = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32)
        scores = vectorized_cosine_similarity(q, matrix)
        self.assertTrue(np.all(scores == 0.0))

    def test_dimension_mismatch_returns_zeros(self):
        q = np.array([1.0, 2.0, 3.0], dtype=np.float32)
        matrix = np.array([[1.0, 2.0]], dtype=np.float32)  # Dim 2 vs Dim 3
        scores = vectorized_cosine_similarity(q, matrix)
        self.assertTrue(np.all(scores == 0.0))

    def test_empty_or_none_inputs_safe(self):
        self.assertEqual(len(vectorized_cosine_similarity(None, np.array([[1.0]]))), 0)
        self.assertEqual(len(vectorized_cosine_similarity(np.array([1.0]), None)), 0)
        self.assertEqual(len(vectorized_cosine_similarity(np.array([1.0]), np.empty((0, 1)))), 0)


class TestTailReadJsonl(unittest.TestCase):
    """[ENH-39] Tests for tail_read_jsonl and ToolExecutionService."""

    def setUp(self):
        self.td = tempfile.mkdtemp()
        self.log_path = os.path.join(self.td, "test_audit.jsonl")

    def tearDown(self):
        shutil.rmtree(self.td, ignore_errors=True)

    def test_tail_read_reads_last_n_lines_in_order(self):
        # Write 50 lines with index
        with open(self.log_path, "w", encoding="utf-8") as f:
            for i in range(50):
                f.write(json.dumps({"idx": i, "msg": f"event_{i}"}) + "\n")

        # Read last 10 entries
        entries = tail_read_jsonl(self.log_path, limit=10, chunk_size=128)
        self.assertEqual(len(entries), 10)
        # Most recent first: index 49, 48, ... 40
        self.assertEqual(entries[0]["idx"], 49)
        self.assertEqual(entries[-1]["idx"], 40)

    def test_tail_read_empty_file(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write("")
        self.assertEqual(tail_read_jsonl(self.log_path, limit=10), [])

    def test_tail_read_single_line_without_trailing_newline(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"single": True}))
        entries = tail_read_jsonl(self.log_path, limit=5)
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0]["single"])

    def test_tail_read_skips_corrupted_lines(self):
        with open(self.log_path, "w", encoding="utf-8") as f:
            f.write(json.dumps({"idx": 1}) + "\n")
            f.write("{corrupt json line\n")
            f.write(json.dumps({"idx": 2}) + "\n")
            f.write("not even json\n")
            f.write(json.dumps({"idx": 3}) + "\n")

        entries = tail_read_jsonl(self.log_path, limit=10)
        self.assertEqual(len(entries), 3)
        self.assertEqual([e["idx"] for e in entries], [3, 2, 1])

    def test_tool_execution_service_audit_and_tail_read(self):
        service = ToolExecutionService(workspace=self.td)
        # Trigger audit logging
        service.audit_log("test_cmd_1", {"command": "dir", "duration_ms": 12.5})
        service.audit_log("test_cmd_2", {"command": "echo", "duration_ms": 5.0})

        entries = service.read_recent_audit_entries(limit=5)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["event"], "test_cmd_2")
        self.assertEqual(entries[1]["event"], "test_cmd_1")


if __name__ == "__main__":
    unittest.main()
