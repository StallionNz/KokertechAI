"""Tests for plugins/index_document.py -- Smart sentence-boundary chunking & batched embeddings."""
import os
import shutil
import tempfile
import unittest
from unittest.mock import patch

from plugins.index_document import chunk_text, execute, COMMAND_NAME, PLUGIN_METADATA


class TestIndexDocumentChunking(unittest.TestCase):
    """Unit tests for chunk_text sentence and paragraph boundary preservation [ENH-17]."""

    def test_chunk_text_empty_and_whitespace(self):
        """ANTI-FRAGILITY: [ENH-17] Empty or pure whitespace text returns empty list."""
        self.assertEqual(chunk_text(""), [])
        self.assertEqual(chunk_text("   \n\n\t  "), [])

    def test_chunk_text_single_short_sentence(self):
        """ANTI-FRAGILITY: [ENH-17] Short text within chunk_size returns single intact chunk."""
        text = "This is a single short sentence."
        chunks = chunk_text(text, chunk_size=100)
        self.assertEqual(len(chunks), 1)
        self.assertEqual(chunks[0], text)

    def test_chunk_text_preserves_sentence_boundaries_no_midword_splits(self):
        """ANTI-FRAGILITY: [ENH-17] Sentences are grouped without splitting words in half."""
        sentences = [
            "The quick brown fox jumps over the lazy dog.",
            "Sphinx of black quartz, judge my vow.",
            "Pack my box with five dozen liquor jugs.",
            "How vexingly quick daft zebras jump!",
        ]
        text = " ".join(sentences)
        chunks = chunk_text(text, chunk_size=90, overlap_pct=0.0)

        # Verify no word is truncated or broken
        all_words = set(re_word for s in sentences for re_word in s.replace(".", "").replace(",", "").replace("!", "").split())
        for c in chunks:
            chunk_words = c.replace(".", "").replace(",", "").replace("!", "").split()
            for w in chunk_words:
                self.assertIn(w, all_words, f"Word '{w}' was mangled or sliced in chunk: {c}")

        self.assertGreater(len(chunks), 1)

    def test_chunk_text_with_overlap(self):
        """ANTI-FRAGILITY: [ENH-17] Successive chunks share overlap context."""
        sentences = [
            f"Sentence number {i} describes important system concepts."
            for i in range(1, 10)
        ]
        text = " ".join(sentences)
        chunks = chunk_text(text, chunk_size=120, overlap_pct=0.25)
        self.assertGreater(len(chunks), 1)
        # Check that chunk 2 shares content with chunk 1
        words_c1 = set(chunks[0].split())
        words_c2 = set(chunks[1].split())
        self.assertTrue(len(words_c1 & words_c2) > 0, "Chunks should have overlap words")

    def test_chunk_text_long_sentence_splits_by_words(self):
        """ANTI-FRAGILITY: [ENH-17] Massive sentences exceeding chunk_size split on whitespace words."""
        long_sentence = " ".join([f"word_{i}" for i in range(100)])
        chunks = chunk_text(long_sentence, chunk_size=50)
        self.assertGreater(len(chunks), 1)
        for c in chunks:
            self.assertLessEqual(len(c), 60)
            for w in c.split():
                self.assertTrue(w.startswith("word_"), f"Unexpected word token: {w}")


class TestIndexDocumentPluginExecution(unittest.TestCase):
    """Integration and error handling tests for INDEX_DOCUMENT execute() [ENH-17]."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="kt_test_index_doc_")
        self.orig_workspace = os.environ.get("KOKERTECH_WORKSPACE_DIR")
        os.environ["KOKERTECH_WORKSPACE_DIR"] = self.temp_dir

    def tearDown(self):
        if self.orig_workspace:
            os.environ["KOKERTECH_WORKSPACE_DIR"] = self.orig_workspace
        else:
            os.environ.pop("KOKERTECH_WORKSPACE_DIR", None)
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_metadata_and_command_name(self):
        """ANTI-FRAGILITY: [ENH-17] Metadata contract and command name consistency."""
        self.assertEqual(COMMAND_NAME, "INDEX_DOCUMENT")
        self.assertIn("fs_read", PLUGIN_METADATA["permissions"])
        self.assertIn("memory", PLUGIN_METADATA["permissions"])

    def test_missing_path_returns_error(self):
        """ANTI-FRAGILITY: [ENH-17] Missing path returns validation error."""
        res = execute({})
        self.assertIn("Missing 'path'", res)

    def test_outside_workspace_blocked(self):
        """ANTI-FRAGILITY: [ENH-17] Path traversal outside workspace returns security exception."""
        res = execute({"path": "../outside.txt"})
        self.assertIn("Security Exception", res)

    def test_nonexistent_file_returns_error(self):
        """ANTI-FRAGILITY: [ENH-17] Non-existent file returns not found."""
        import plugins.index_document as pid
        pid.WORKSPACE_DIR = self.temp_dir
        res = pid.execute({"path": "does_not_exist.txt"})
        self.assertIn("File not found", res)

    def test_empty_file_returns_warning(self):
        """ANTI-FRAGILITY: [ENH-17] Empty file returns empty warning."""
        import plugins.index_document as pid
        pid.WORKSPACE_DIR = self.temp_dir
        test_file = os.path.join(self.temp_dir, "empty.txt")
        with open(test_file, "w", encoding="utf-8") as f:
            f.write("   \n\t  ")

        res = pid.execute({"path": "empty.txt"})
        self.assertIn("empty", res.lower())

    def test_successful_indexing_with_batched_embeddings(self):
        """ANTI-FRAGILITY: [ENH-17] Document chunks are pre-embedded in batches and stored."""
        import plugins.index_document as pid
        pid.WORKSPACE_DIR = self.temp_dir

        test_file = os.path.join(self.temp_dir, "notes.txt")
        with open(test_file, "w", encoding="utf-8") as f:
            f.write(
                "Paragraph 1 explains the system architecture in detail.\n\n"
                "Paragraph 2 outlines the zero trust principles.\n\n"
                "Paragraph 3 covers quality gates and automated verification."
            )

        with patch("vault.core.get_embeddings_batch") as mock_batch, \
             patch("memory_vault.store_memory", side_effect=[101, 102, 103]) as mock_store:
            res = pid.execute({"path": "notes.txt", "chunk_size": 80, "overlap": 0.1})

        self.assertIn("Document indexed into", res)
        self.assertIn("Starting Node ID: 101", res)
        self.assertTrue(mock_batch.called)
        self.assertTrue(mock_store.called)


if __name__ == "__main__":
    unittest.main()
