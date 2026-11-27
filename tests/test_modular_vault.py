"""
tests/test_modular_vault.py -- Unit and integration tests for modular vault package.

Tests submodules directly:
    - vault.db: connection pool, WAL mode, tables, migration
    - vault.core: memories CRUD, embeddings codec, vector matrix cache
    - vault.journal: episodic journal, consolidation, temporal decay
    - vault.search: FTS5 BM25, vector search, hybrid RRF, query expansion
    - vault.graph: neural links, semantic triples, traversal, entity extraction
    - vault.sessions: session lifecycle, bias/growth ledgers, persona voting
"""

import unittest
from unittest.mock import patch, MagicMock

import vault
import vault.core
import vault.db
import vault.graph
import vault.journal
import vault.search
import vault.sessions


class TestVaultPackageExports(unittest.TestCase):
    """Verify that vault package re-exports all essential public API symbols."""

    def test_package_exports_count_and_presence(self):
        self.assertGreaterEqual(len(vault.__all__), 120)
        expected_symbols = [
            "DB_PATH",
            "ensure_tables_exist",
            "_get_conn",
            "store_memory",
            "get_all_core_memories",
            "store_episodic",
            "consolidate_episodic",
            "hybrid_search",
            "semantic_search",
            "link_memories",
            "traverse_subgraph",
            "store_semantic_triple",
            "start_new_session",
            "get_current_session_id",
            "generate_daily_summary",
        ]
        for sym in expected_symbols:
            self.assertTrue(hasattr(vault, sym), f"vault missing expected export {sym}")


class TestVaultDBSubmodule(unittest.TestCase):
    """Test vault.db connection pooling and WAL checkpointing."""

    def test_ensure_tables_creates_schema(self):
        vault.db.ensure_tables_exist()
        conn = vault.db._get_conn()
        try:
            cursor = conn.cursor()
            cursor.execute("SELECT name FROM sqlite_master WHERE type='table'")
            tables = {row[0] for row in cursor.fetchall()}
            self.assertIn("core_memories", tables)
            self.assertIn("episodic_journal", tables)
            self.assertIn("memory_links", tables)
            self.assertIn("kg_entities", tables)
            self.assertIn("kg_relationships", tables)
            self.assertIn("session_metadata", tables)
        finally:
            vault.db._return_conn(conn)

    def test_connection_pooling_and_path_check(self):
        vault.db.ensure_tables_exist()
        active_path = vault.db.get_db_path()
        conn1 = vault.db._get_conn()
        self.assertTrue(vault.db._conn_is_for_path(conn1, active_path))
        vault.db._return_conn(conn1)
        conn2 = vault.db._get_conn()
        self.assertIs(conn1, conn2)
        vault.db._return_conn(conn2)


class TestVaultCoreSubmodule(unittest.TestCase):
    """Test vault.core memories CRUD and embedding caching."""

    def setUp(self):
        vault.db.ensure_tables_exist()

    def test_store_and_retrieve_memory(self):
        mem_id = vault.core.store_memory(
            content="Modular architecture verification",
            node_type="fact",
            importance=9,
        )
        self.assertIsNotNone(mem_id)
        mem = vault.core.get_core_memory_by_id(mem_id)
        self.assertIsNotNone(mem)
        self.assertEqual(mem["content"], "Modular architecture verification")
        self.assertEqual(mem["importance_score"], 9)

    def test_update_and_delete_memory(self):
        mem_id = vault.core.store_memory(
            content="Initial content",
            node_type="fact",
            importance=5,
        )
        success = vault.core.update_entry_content(
            entry_id=mem_id,
            new_content="Updated content",
            source="core",
        )
        self.assertTrue(success)
        mem = vault.core.get_core_memory_by_id(mem_id)
        self.assertEqual(mem["content"], "Updated content")

        del_ok = vault.core.delete_entry(mem_id, source="core")
        self.assertTrue(del_ok)
        self.assertIsNone(vault.core.get_core_memory_by_id(mem_id))


class TestVaultJournalSubmodule(unittest.TestCase):
    """Test vault.journal episodic storage and consolidation."""

    def setUp(self):
        vault.db.ensure_tables_exist()

    def test_store_and_search_episodic(self):
        vault.journal.store_episodic(
            summary="Completed modular vault transition",
            session_id="test_sess_1",
            importance=8,
        )
        recent = vault.journal.get_recent_episodic(limit=5)
        self.assertGreaterEqual(len(recent), 1)
        matching = [r for r in recent if r.get("session_id") == "test_sess_1"]
        self.assertTrue(len(matching) >= 1)

        search_results = vault.journal.search_episodic("modular")
        self.assertGreaterEqual(len(search_results), 1)

    def test_store_episodic_rolls_back_when_fts_sync_fails(self):
        """ANTI-FRAGILITY: ``vault.journal.store_episodic`` commits the journal
        row and its FTS entry as ONE transaction.

        The 2026-11-19 audit found the row committed first and the FTS helper
        swallowing ``sqlite3.OperationalError``: a failed sync left a stored
        entry that no FTS-backed search could ever find, with nothing to repair
        it. ``_get_mv`` is pinned to None so the modular ``vault.search``
        branch runs regardless of whether ``memory_vault`` happens to be
        imported by another test module.

        The ``assertEqual`` fires if the commit moves back in front of the sync
        or the helper starts swallowing the error again.
        """
        import sqlite3

        before = {e["id"] for e in vault.journal.get_recent_episodic(limit=1000)}
        with patch.object(vault.journal, "_get_mv", return_value=None), \
             patch.object(
                 vault.search,
                 "_fts_sync_episodic_insert",
                 side_effect=sqlite3.OperationalError("fts unavailable"),
             ):
            with self.assertRaises(sqlite3.OperationalError):
                vault.journal.store_episodic(
                    summary="atomic modular episode",
                    session_id="test_sess_atomic",
                    importance=8,
                )
        after = {e["id"] for e in vault.journal.get_recent_episodic(limit=1000)}
        self.assertEqual(
            before,
            after,
            "the journal row must be rolled back together with its FTS entry",
        )


class TestVaultSearchSubmodule(unittest.TestCase):
    """Test vault.search query expansion, BM25, and hybrid search."""

    def test_expand_query_splits_and_preserves(self):
        expanded = vault.search.expand_query("modular architecture vault")
        self.assertIn("modular", expanded)
        self.assertIn("architecture", expanded)

    def test_deduplicate_results_removes_dupes(self):
        results = [
            (1, "sess", "alpha redundant message"),
            (2, "sess", "alpha redundant message"),
            (3, "sess", "beta distinct content"),
        ]
        deduped = vault.search.deduplicate_results(results)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0][0], 1)
        self.assertEqual(deduped[1][0], 3)

    def test_time_decay_rerank_with_timestamps(self):
        from datetime import datetime, timedelta, timezone
        now = datetime.now(timezone.utc)
        recent_ts = (now - timedelta(days=1)).strftime("%Y-%m-%d %H:%M:%S")
        old_ts = (now - timedelta(days=60)).strftime("%Y-%m-%d %H:%M:%S")

        # 5-tuple format: (id, node_type, content, score, timestamp)
        results = [
            (1, "core", "older entry", 1.0, old_ts),
            (2, "core", "newer entry", 0.9, recent_ts),
        ]
        reranked = vault.search.time_decay_rerank(results, decay_days=30.0)
        self.assertEqual(len(reranked), 2)
        # newer entry score decay is much smaller than 60 days old entry
        self.assertEqual(reranked[0][0], 2)
        self.assertEqual(reranked[1][0], 1)

    def test_cross_encoder_cached(self):
        vault.search._clear_cross_encoder_cache()
        import sys
        mock_st = MagicMock()
        mock_ce_cls = MagicMock()
        mock_inst = MagicMock()
        mock_ce_cls.return_value = mock_inst
        mock_st.CrossEncoder = mock_ce_cls
        with unittest.mock.patch.dict(sys.modules, {"sentence_transformers": mock_st}):
            enc1 = vault.search._get_cross_encoder("test-model")
            enc2 = vault.search._get_cross_encoder("test-model")
            self.assertIs(enc1, enc2)
            mock_ce_cls.assert_called_once_with("test-model")
        vault.search._clear_cross_encoder_cache()


class TestVaultGraphSubmodule(unittest.TestCase):
    """Test vault.graph link weights, semantic triples, and entity regex extraction."""

    def setUp(self):
        vault.db.ensure_tables_exist()

    def test_link_memories_and_traverse(self):
        id1 = vault.core.store_memory(content="Node 1", importance=5)
        id2 = vault.core.store_memory(content="Node 2", importance=5)
        vault.graph.link_memories(id1, id2, weight=1.0)

        subgraph = vault.graph.traverse_subgraph(start_node_id=id1, max_hops=1)
        node_ids = {n["id"] for n in subgraph["nodes"]}
        self.assertIn(id2, node_ids)

    def test_extract_and_store_semantic_triple(self):
        trip = vault.graph.store_semantic_triple(
            subject="KokertechAI",
            predicate="USES",
            object_="SQLite",
            confidence=0.99,
        )
        self.assertIsNotNone(trip)
        triples = vault.graph.get_semantic_triples()
        self.assertGreaterEqual(len(triples), 1)
        matches = [t for t in triples if t.get("predicate") == "USES"]
        self.assertGreaterEqual(len(matches), 1)


class TestVaultSessionsSubmodule(unittest.TestCase):
    """Test vault.sessions lifecycle, persona voting, and bias ledgers."""

    def setUp(self):
        vault.db.ensure_tables_exist()

    def test_session_lifecycle(self):
        sess_id = vault.sessions.start_new_session("test_modular_session")
        self.assertIsNotNone(sess_id)
        curr = vault.sessions.get_current_session_id()
        self.assertEqual(curr, sess_id)

    def test_persona_voting_and_leaderboard(self):
        vault.sessions.record_persona_vote(
            prompt="Optimize code",
            persona_a="Kokertech",
            persona_b="Buffy",
            winner="Kokertech",
        )
        lb = vault.sessions.get_persona_leaderboard()
        self.assertTrue(any(row["persona"] == "Kokertech" for row in lb))


class TestVaultDefaultDenyIsolation(unittest.TestCase):
    """Verify that autouse vault isolation protects the production database."""

    def test_all_modules_use_isolated_temp_vault(self):
        import config
        import memory_vault as mv
        import cognitive_auditor
        import tempfile
        from services.context_service import ContextService

        prod_db = r"C:\KokertechAI\kokertech_vault.db"
        self.assertNotEqual(mv.DB_PATH.lower(), prod_db.lower())
        self.assertNotEqual(vault.db.get_db_path().lower(), prod_db.lower())
        self.assertNotEqual(config.DB_PATH.lower(), prod_db.lower())
        self.assertNotEqual(cognitive_auditor.get_db_path().lower(), prod_db.lower())

        temp_ws = tempfile.mkdtemp(prefix="koker_ctx_test_")
        try:
            cs = ContextService(workspace=temp_ws)
            self.assertEqual(cs.get_recent_biases_inline(), "")
        finally:
            cs.shutdown()
            import shutil
            shutil.rmtree(temp_ws, ignore_errors=True)


class TestVaultInitSearch(unittest.TestCase):
    """ANTI-FRAGILITY: [EXT-14] Test fts_rebuild_on_start self-healing."""

    def test_init_search_disabled_returns_false(self):
        """When fts_rebuild_on_start is False, init_search returns False without rebuilding."""
        with patch.dict(vault.search._get_config(), {"fts_rebuild_on_start": False}):
            with patch("vault.search.rebuild_fts_index") as mock_rebuild:
                res = vault.search.init_search()
                self.assertFalse(res)
                mock_rebuild.assert_not_called()

    def test_init_search_enabled_triggers_rebuild_and_resets_config(self):
        """When fts_rebuild_on_start is True, init_search triggers rebuild and clears flag."""
        cfg = vault.search._get_config()
        with patch.dict(cfg, {"fts_rebuild_on_start": True}):
            with patch("vault.search.rebuild_fts_index") as mock_rebuild, \
                 patch("config.save_settings"):
                res = vault.search.init_search()
                self.assertTrue(res)
                mock_rebuild.assert_called_once()
                self.assertFalse(cfg.get("fts_rebuild_on_start"))


class TestSessionContextBatching(unittest.TestCase):
    """ANTI-FRAGILITY: [ENH-30] Test batched session context generation without N+1 queries."""

    def test_get_session_context_batched(self):
        vault.ensure_tables_exist()
        sid1 = vault.sessions.start_new_session()
        sid2 = vault.sessions.start_new_session()

        with vault.db.get_conn() as conn:
            conn.execute(
                "UPDATE session_metadata SET summary = ? WHERE session_id = ?",
                ("Session One Summary", sid1),
            )
            conn.execute(
                "UPDATE session_metadata SET summary = ? WHERE session_id = ?",
                ("Session Two Summary", sid2),
            )
            conn.execute(
                "INSERT INTO episodic_journal (timestamp, session_id, summary, importance_score) VALUES (?, ?, ?, ?)",
                ("2026-11-01 10:00:00", sid1, "Task A accomplished in session 1", 8)
            )
            conn.execute(
                "INSERT INTO episodic_journal (timestamp, session_id, summary, importance_score) VALUES (?, ?, ?, ?)",
                ("2026-11-01 10:05:00", sid2, "Task B accomplished in session 2", 9)
            )
            conn.commit()

        ctx = vault.sessions.get_session_context(limit=5)
        self.assertIn("Session One Summary", ctx)
        self.assertIn("Task A accomplished", ctx)
        self.assertIn("Session Two Summary", ctx)
        self.assertIn("Task B accomplished", ctx)


if __name__ == "__main__":
    unittest.main()

