"""tests/test_sprint15_web_dashboard.py — Sprint 15: Web Dashboard Interactive Graph & Streaming UI.

Tests cover:
  1. Graph serialization: node data sanitization, stripping binary embedding BLOBs,
     and type coercion for client-side force layout engines.
  2. Edge normalization: source/target ID coercion and relation_type mapping.
  3. Interactive Canvas DOM structure: checking offline Canvas mount and Alpine controllers
     in the rendered Web Dashboard HTML.
  4. Real-time reasoning card extraction and tag handling.
"""
from __future__ import annotations

import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient
import kokerpro_fastapi


class TestSprint15GraphDataContracts(unittest.TestCase):
    """Test data contract guarantees for client-side force-directed graph."""

    def setUp(self):
        self.app = kokerpro_fastapi.create_app()
        self.client = TestClient(self.app)

    def test_graph_nodes_sanitization_strips_blob_and_coerces_types(self):
        """ANTI-FRAGILITY: Node payload must strip binary embeddings and provide clean numeric types."""
        raw_nodes = [
            {
                "id": 42,
                "content": "Quantum Computing Architecture",
                "node_type": "concept",
                "importance_score": 9,
                "embedding": b"\x00\x01\x02\x03BINARY_EMBEDDING_DATA",
                "timestamp": "2026-10-31 10:00:00",
            },
            {
                "id": "99",
                "content": "Secondary Concept",
                "node_type": None,
                "importance_score": None,
                "importance": 7,
                "embedding": None,
            },
        ]
        with patch("kokerpro_fastapi.memory_vault.get_all_core_memories", return_value=raw_nodes):
            resp = self.client.get("/api/v2/graph/nodes")

        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertEqual(data["count"], 2)
        node0 = data["nodes"][0]
        self.assertEqual(node0["id"], 42)
        self.assertEqual(node0["node_type"], "concept")
        self.assertEqual(node0["importance"], 9)
        self.assertNotIn("embedding", node0)

        node1 = data["nodes"][1]
        self.assertEqual(node1["id"], 99)
        self.assertEqual(node1["node_type"], "concept")
        self.assertEqual(node1["importance"], 7)

    def test_graph_links_standardizes_relation_fields_and_ids(self):
        """ANTI-FRAGILITY: Link payloads must coerce integer IDs and provide consistent relation_type."""
        raw_links = [
            {
                "id": 1,
                "source_id": "10",
                "target_id": "20",
                "relationship_type": "IMPLEMENTS",
                "relation_type": None,
                "weight": "2.5",
            },
            {
                "id": 2,
                "source_id": 30,
                "target_id": 40,
                "relationship_type": None,
                "relation_type": "DEPENDS_ON",
                "weight": 1.0,
            },
        ]
        with patch("kokerpro_fastapi.memory_vault.get_memory_links", return_value=raw_links):
            resp = self.client.get("/api/v2/graph/links")

        self.assertEqual(resp.status_code, 200)
        links = resp.json()["links"]
        self.assertEqual(len(links), 2)
        self.assertEqual(links[0]["source_id"], 10)
        self.assertEqual(links[0]["target_id"], 20)
        self.assertEqual(links[0]["relation_type"], "IMPLEMENTS")
        self.assertEqual(links[0]["weight"], 2.5)

        self.assertEqual(links[1]["source_id"], 30)
        self.assertEqual(links[1]["target_id"], 40)
        self.assertEqual(links[1]["relation_type"], "DEPENDS_ON")

    def test_graph_empty_vault_returns_clean_arrays(self):
        """Graph endpoints handle empty vault cleanly without errors."""
        with patch("kokerpro_fastapi.memory_vault.get_all_core_memories", return_value=[]), \
             patch("kokerpro_fastapi.memory_vault.get_memory_links", return_value=[]):
            resp_nodes = self.client.get("/api/v2/graph/nodes")
            resp_links = self.client.get("/api/v2/graph/links")

        self.assertEqual(resp_nodes.status_code, 200)
        self.assertEqual(resp_nodes.json(), {"total": 0, "count": 0, "nodes": []})

        self.assertEqual(resp_links.status_code, 200)
        self.assertEqual(resp_links.json(), {"count": 0, "links": []})

    def test_dashboard_html_contains_graph_script_and_chat(self):
        """ANTI-FRAGILITY: GET / must include graph_visualizer.js and chat streaming containers."""
        resp = self.client.get("/")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("graph_visualizer.js", resp.text)
        self.assertIn("chat-messages", resp.text)
        self.assertIn("think-card", resp.text)
        self.assertIn("copy-btn", resp.text)

    def test_htmx_graph_partial_contains_interactive_canvas_and_controls(self):
        """ANTI-FRAGILITY: HTMX graph partial renders canvas and CSV download links."""
        resp = self.client.get("/htmx/graph")
        self.assertEqual(resp.status_code, 200)
        self.assertIn('id="graph-canvas"', resp.text)
        self.assertIn("window.graphVisualizer", resp.text)
        self.assertIn("/api/v2/graph/export/nodes.csv", resp.text)
        self.assertIn("/api/v2/graph/export/edges.csv", resp.text)

    def test_csv_export_nodes_and_edges(self):
        """ANTI-FRAGILITY: CSV export endpoints return valid text/csv with correct headers."""
        resp_nodes = self.client.get("/api/v2/graph/export/nodes.csv")
        self.assertEqual(resp_nodes.status_code, 200)
        self.assertIn("text/csv", resp_nodes.headers.get("content-type", ""))
        self.assertIn("id,type,importance,content", resp_nodes.text)

        resp_edges = self.client.get("/api/v2/graph/export/edges.csv")
        self.assertEqual(resp_edges.status_code, 200)
        self.assertIn("text/csv", resp_edges.headers.get("content-type", ""))
        self.assertIn("id,source_id,target_id,relation_type,weight", resp_edges.text)


if __name__ == "__main__":
    unittest.main()
