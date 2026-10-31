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


if __name__ == "__main__":
    unittest.main()
