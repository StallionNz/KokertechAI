"""tests/test_vault_core.py - Unit tests for vault/core.py embedding cache and LRU behavior [ENH-9]."""
import collections
import unittest
from unittest.mock import MagicMock, patch

from config import CONFIG
import vault.core as vc


class TestEmbeddingCacheLRU(unittest.TestCase):
    """ANTI-FRAGILITY: True LRU cache eviction in vault.core.get_embedding [ENH-9]."""

    def setUp(self):
        self._orig_cache = vc._embedding_cache
        vc._embedding_cache = collections.OrderedDict()

    def tearDown(self):
        vc._embedding_cache = self._orig_cache

    def test_embedding_cache_is_ordered_dict(self):
        """_embedding_cache must be an OrderedDict for O(1) move_to_end and popitem(last=False)."""
        self.assertIsInstance(vc._embedding_cache, collections.OrderedDict)

    def test_lru_access_protects_from_fifo_eviction(self):
        """Accessing a cached embedding moves it to MRU, protecting it when new items arrive."""
        mock_model = MagicMock()
        mock_model.encode.side_effect = lambda t: [float(ord(t[0]))]

        with patch.object(vc, "_get_mv", return_value=None), \
             patch.object(vc, "_get_model", return_value=mock_model), \
             patch.dict(CONFIG, {"embedding_cache_max": 3}):

            # 1. Fill cache with item1, item2, item3
            vc._get_embedding("item1")
            vc._get_embedding("item2")
            vc._get_embedding("item3")

            self.assertEqual(len(vc._embedding_cache), 3)
            self.assertEqual(list(vc._embedding_cache.keys()), ["item1", "item2", "item3"])

            # 2. Touch item1 (cache hit -> move_to_end)
            emb1 = vc._get_embedding("item1")
            self.assertEqual(emb1, [float(ord("i"))])
            # Order should now have item1 at the end (MRU)
            self.assertEqual(list(vc._embedding_cache.keys()), ["item2", "item3", "item1"])

            # 3. Add item4 -> item2 must be evicted (not item1)
            vc._get_embedding("item4")
            self.assertEqual(len(vc._embedding_cache), 3)
            self.assertIn("item1", vc._embedding_cache)
            self.assertNotIn("item2", vc._embedding_cache)
            self.assertIn("item3", vc._embedding_cache)
            self.assertIn("item4", vc._embedding_cache)
            self.assertEqual(list(vc._embedding_cache.keys()), ["item3", "item1", "item4"])


class TestBatchEmbeddingSize(unittest.TestCase):
    """ANTI-FRAGILITY: Unit tests for [EXT-5] batch_embedding_size configuration."""

    def test_get_embeddings_batch_respects_batch_size(self):
        """get_embeddings_batch batches uncached texts using CONFIG['batch_embedding_size']."""
        mock_model = MagicMock()
        mock_model.encode.side_effect = lambda batch: [[float(len(t))] for t in batch]

        texts = [f"text_{i}" for i in range(10)]
        with patch.object(vc, "_get_mv", return_value=None), \
             patch.object(vc, "_get_model", return_value=mock_model), \
             patch.dict(CONFIG, {"batch_embedding_size": 4}):

            results = vc.get_embeddings_batch(texts)
            self.assertEqual(len(results), 10)
            self.assertEqual(mock_model.encode.call_count, 3)  # 4 + 4 + 2 = 10 items in 3 batches
            first_call_args = mock_model.encode.call_args_list[0][0][0]
            self.assertEqual(len(first_call_args), 4)

    def test_get_embeddings_batch_explicit_batch_size(self):
        """Passing explicit batch_size overrides the config default."""
        mock_model = MagicMock()
        mock_model.encode.side_effect = lambda batch: [[1.0] for _ in batch]

        texts = ["a", "b", "c", "d", "e"]
        with patch.object(vc, "_get_mv", return_value=None), \
             patch.object(vc, "_get_model", return_value=mock_model):

            results = vc.get_embeddings_batch(texts, batch_size=2)
            self.assertEqual(len(results), 5)
            self.assertEqual(mock_model.encode.call_count, 3)  # 2 + 2 + 1 = 5 items in 3 batches


class TestGraphRAGCascadeCleanup(unittest.TestCase):
    """ANTI-FRAGILITY: Unit tests for [EXT-12] GraphRAG cascade cleanup on node deletion."""

    def test_delete_entry_cascades_when_config_enabled(self):
        """When graphrag_cascade_cleanup is True, delete_entry deletes associated memory_links and kg_relationships."""
        from vault.db import get_conn, ensure_tables_exist
        ensure_tables_exist()

        with get_conn() as conn:
            cur = conn.execute("INSERT INTO core_memories (content, node_type) VALUES ('test cascade node', 'concept')")
            node_id = cur.lastrowid
            conn.execute("INSERT INTO memory_links (source_id, target_id, relation_type) VALUES (?, 9999, 'relates_to')", (node_id,))
            conn.execute("INSERT INTO kg_relationships (source_entity_id, target_entity_id, relationship_type, source_memory_id) VALUES (1, 2, 'relates_to', ?)", (node_id,))
            conn.commit()

        with patch.dict(CONFIG, {"graphrag_cascade_cleanup": True}):
            success = vc.delete_entry(node_id, source="core")
            self.assertTrue(success)

        with get_conn() as conn:
            node_rows = conn.execute("SELECT id FROM core_memories WHERE id = ?", (node_id,)).fetchall()
            link_rows = conn.execute("SELECT id FROM memory_links WHERE source_id = ? OR target_id = ?", (node_id, node_id)).fetchall()
            rel_rows = conn.execute("SELECT id FROM kg_relationships WHERE source_memory_id = ?", (node_id,)).fetchall()

        self.assertEqual(len(node_rows), 0)
        self.assertEqual(len(link_rows), 0)
        self.assertEqual(len(rel_rows), 0)

    def test_delete_entry_does_not_cascade_when_config_disabled(self):
        """When graphrag_cascade_cleanup is False, delete_entry leaves links untouched."""
        from vault.db import get_conn, ensure_tables_exist
        ensure_tables_exist()

        with get_conn() as conn:
            cur = conn.execute("INSERT INTO core_memories (content, node_type) VALUES ('test no cascade node', 'concept')")
            node_id = cur.lastrowid
            conn.execute("INSERT INTO memory_links (source_id, target_id, relation_type) VALUES (?, 9998, 'relates_to')", (node_id,))
            conn.commit()

        with patch.dict(CONFIG, {"graphrag_cascade_cleanup": False}):
            success = vc.delete_entry(node_id, source="core")
            self.assertTrue(success)

        with get_conn() as conn:
            node_rows = conn.execute("SELECT id FROM core_memories WHERE id = ?", (node_id,)).fetchall()
            link_rows = conn.execute("SELECT id FROM memory_links WHERE source_id = ? OR target_id = ?", (node_id, node_id)).fetchall()

        self.assertEqual(len(node_rows), 0)
        self.assertEqual(len(link_rows), 1)

    def test_vault_graph_delete_node_cascade(self):
        """vault.graph.delete_node deletes the node and cascades link deletion when cascade=True."""
        from vault.db import get_conn, ensure_tables_exist
        import vault.graph as vg
        ensure_tables_exist()

        with get_conn() as conn:
            cur = conn.execute("INSERT INTO core_memories (content, node_type) VALUES ('test graph delete_node', 'concept')")
            node_id = cur.lastrowid
            conn.execute("INSERT INTO memory_links (source_id, target_id, relation_type) VALUES (?, 9997, 'relates_to')", (node_id,))
            conn.commit()

        success = vg.delete_node(node_id, cascade=True)
        self.assertTrue(success)

        with get_conn() as conn:
            node_rows = conn.execute("SELECT id FROM core_memories WHERE id = ?", (node_id,)).fetchall()
            link_rows = conn.execute("SELECT id FROM memory_links WHERE source_id = ? OR target_id = ?", (node_id, node_id)).fetchall()

        self.assertEqual(len(node_rows), 0)
        self.assertEqual(len(link_rows), 0)


class TestBoostEntryImportance(unittest.TestCase):
    """ANTI-FRAGILITY: boost_entry_importance targets the right table, clamps [1,10], and returns int."""

    def test_boost_episodic_default_mutates_episodic_only_and_returns_int(self):
        """Default source='episodic' updates episodic_journal (not core_memories) and returns int score."""
        from vault.db import ensure_tables_exist, get_conn
        import memory_vault

        ensure_tables_exist()
        with get_conn() as conn:
            core_id = conn.execute(
                "INSERT INTO core_memories (content, node_type, importance_score) VALUES ('core row', 'fact', 5)"
            ).lastrowid
            ep_id = conn.execute(
                "INSERT INTO episodic_journal (session_id, summary, importance_score) VALUES ('s1', 'ep row', 5)"
            ).lastrowid
            conn.commit()

        new_score = vc.boost_entry_importance(ep_id, increment=2)
        self.assertIs(type(new_score), int)
        self.assertEqual(new_score, 7)

        # Also verify memory_vault delegation behaves identically
        new_score2 = memory_vault.boost_entry_importance(ep_id, increment=1)
        self.assertIs(type(new_score2), int)
        self.assertEqual(new_score2, 8)

        with get_conn() as conn:
            ep_row = conn.execute(
                "SELECT importance_score FROM episodic_journal WHERE id = ?", (ep_id,)
            ).fetchone()
            core_row = conn.execute(
                "SELECT importance_score FROM core_memories WHERE id = ?", (core_id,)
            ).fetchone()
        self.assertEqual(ep_row[0], 8)
        self.assertEqual(core_row[0], 5)

    def test_boost_core_source_mutates_core_only(self):
        """Explicit source='core' updates core_memories without touching episodic_journal."""
        from vault.db import ensure_tables_exist, get_conn

        ensure_tables_exist()
        with get_conn() as conn:
            core_id = conn.execute(
                "INSERT INTO core_memories (content, node_type, importance_score) VALUES ('core row', 'fact', 4)"
            ).lastrowid
            ep_id = conn.execute(
                "INSERT INTO episodic_journal (session_id, summary, importance_score) VALUES ('s1', 'ep row', 4)"
            ).lastrowid
            conn.commit()

        new_score = vc.boost_entry_importance(core_id, increment=3, source="core")
        self.assertIs(type(new_score), int)
        self.assertEqual(new_score, 7)

        with get_conn() as conn:
            core_row = conn.execute(
                "SELECT importance_score FROM core_memories WHERE id = ?", (core_id,)
            ).fetchone()
            ep_row = conn.execute(
                "SELECT importance_score FROM episodic_journal WHERE id = ?", (ep_id,)
            ).fetchone()
        self.assertEqual(core_row[0], 7)
        self.assertEqual(ep_row[0], 4)

    def test_boost_clamps_between_1_and_10(self):
        """Importance score is clamped cleanly to [1, 10] for large positive/negative increments."""
        from vault.db import ensure_tables_exist, get_conn

        ensure_tables_exist()
        with get_conn() as conn:
            ep_id = conn.execute(
                "INSERT INTO episodic_journal (session_id, summary, importance_score) VALUES ('s1', 'clamp row', 5)"
            ).lastrowid
            conn.commit()

        self.assertEqual(vc.boost_entry_importance(ep_id, increment=20), 10)
        self.assertEqual(vc.boost_entry_importance(ep_id, increment=-50), 1)

    def test_boost_missing_or_invalid_id_returns_minus_one(self):
        """Missing row or invalid ID returns -1; invalid source raises ValueError."""
        from vault.db import ensure_tables_exist

        ensure_tables_exist()
        self.assertEqual(vc.boost_entry_importance(999999, increment=1, source="episodic"), -1)
        self.assertEqual(vc.boost_entry_importance(999999, increment=1, source="core"), -1)
        self.assertEqual(vc.boost_entry_importance(0, increment=1), -1)
        self.assertEqual(vc.boost_entry_importance(-3, increment=1), -1)
        self.assertEqual(vc.boost_entry_importance(True, increment=1), -1)
        with self.assertRaises(ValueError):
            vc.boost_entry_importance(1, increment=1, source="unknown")


if __name__ == "__main__":
    unittest.main()
