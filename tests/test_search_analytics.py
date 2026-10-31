"""tests/test_search_analytics.py - Unit tests for search analytics telemetry [EXT-15]."""
import unittest
from unittest.mock import patch

from config import CONFIG
import vault
from vault.search import semantic_search, log_search_query
from vault.db import get_conn


class TestSearchAnalytics(unittest.TestCase):
    """ANTI-FRAGILITY: Unit tests for [EXT-15] search_analytics_enabled telemetry."""

    def setUp(self):
        vault.ensure_tables_exist()
        with get_conn() as conn:
            conn.execute("DELETE FROM search_log")
            conn.commit()

    def test_log_search_query_inserts_row(self):
        """Direct call to log_search_query inserts query, hit count and latency into search_log."""
        success = log_search_query("test query", 4, 12.5)
        self.assertTrue(success)

        with get_conn() as conn:
            rows = conn.execute("SELECT query, result_count, latency_ms FROM search_log").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["query"], "test query")
            self.assertEqual(rows[0]["result_count"], 4)
            self.assertAlmostEqual(rows[0]["latency_ms"], 12.5)

    def test_semantic_search_records_analytics_when_enabled(self):
        """semantic_search automatically records telemetry to search_log when search_analytics_enabled is True."""
        vault.core.store_memory("Python concurrency with asyncio and multiprocessing")

        with patch.dict(CONFIG, {"search_analytics_enabled": True}):
            results = semantic_search("concurrency", top_k=2)
            self.assertIsInstance(results, list)

        with get_conn() as conn:
            rows = conn.execute("SELECT query, result_count, latency_ms FROM search_log").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["query"], "concurrency")
            self.assertEqual(rows[0]["result_count"], len(results))
            self.assertGreaterEqual(rows[0]["latency_ms"], 0.0)

    def test_semantic_search_skips_analytics_when_disabled(self):
        """semantic_search does not insert into search_log when search_analytics_enabled is False."""
        vault.core.store_memory("Offline edge AI computing")

        with patch.dict(CONFIG, {"search_analytics_enabled": False}):
            _ = semantic_search("edge computing", top_k=2)

        with get_conn() as conn:
            rows = conn.execute("SELECT * FROM search_log").fetchall()
            self.assertEqual(len(rows), 0)


if __name__ == "__main__":
    unittest.main()
