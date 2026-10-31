"""
tests/test_canvas_renderer.py — Unit Tests for CanvasBlockRenderer and PromptChipsBar.

Tests:
- Markdown code block parsing, registry population, copy & run link generation.
- Reasoning trace (<think>) and tool call (<<TOOL_CALL>>) card rendering.
- PromptChipsBar population, emission, and clearing.
"""

import sys
import unittest
from PyQt6.QtWidgets import QApplication

from tabs.canvas_renderer import CanvasBlockRenderer, PromptChipsBar

app = QApplication.instance()
if app is None:
    app = QApplication(sys.argv)


class TestCanvasBlockRenderer(unittest.TestCase):
    """Test suite for CanvasBlockRenderer markdown and card parser."""

    def test_empty_string(self):
        registry = {}
        out = CanvasBlockRenderer.render_assistant_content("", registry)
        self.assertEqual(out, "")
        self.assertEqual(registry, {})

    def test_plain_text_escaping(self):
        registry = {}
        raw = "Hello <world> & friends"
        out = CanvasBlockRenderer.render_assistant_content(raw, registry)
        self.assertIn("Hello &lt;world&gt; &amp; friends", out)
        self.assertEqual(registry, {})

    def test_think_tag_rendering(self):
        registry = {}
        raw = "<think>Let me calculate 2+2=4</think>\nThe answer is 4."
        out = CanvasBlockRenderer.render_assistant_content(raw, registry)
        self.assertIn("Reasoning Trace", out)
        self.assertIn("Let me calculate 2+2=4", out)
        self.assertIn("The answer is 4.", out)

    def test_tool_call_tag_rendering(self):
        registry = {}
        raw = '<<TOOL_CALL:{"name": "list_files", "arguments": {"path": "tabs/"}}>>\nDone.'
        out = CanvasBlockRenderer.render_assistant_content(raw, registry)
        self.assertIn("Tool Invocation", out)
        self.assertIn("list_files", out)
        self.assertIn("tabs/", out)
        self.assertIn("Done.", out)

    def test_python_code_block_interactive(self):
        registry = {}
        raw = (
            "Here is the function:\n"
            "```python\n"
            "def add(a, b):\n"
            "    return a + b\n"
            "```\n"
            "Enjoy coding!"
        )
        out = CanvasBlockRenderer.render_assistant_content(raw, registry)

        # Registry must have the code block
        self.assertEqual(len(registry), 1)
        block_id = "cb_1"
        self.assertIn(block_id, registry)
        self.assertEqual(registry[block_id], "def add(a, b):\n    return a + b")

        # HTML must contain Copy link and Run link
        self.assertIn(f"href='kokertech-copy-code://{block_id}'", out)
        self.assertIn(f"href='kokertech-run-code://{block_id}'", out)
        self.assertIn("PYTHON", out)
        self.assertIn("Enjoy coding!", out)

    def test_json_code_block_copy_only(self):
        registry = {}
        raw = "```json\n{\"status\": \"ok\"}\n```"
        out = CanvasBlockRenderer.render_assistant_content(raw, registry)

        block_id = "cb_1"
        self.assertIn(f"href='kokertech-copy-code://{block_id}'", out)
        # JSON is not in EXECUTABLE_LANGUAGES, so no run link
        self.assertNotIn("kokertech-run-code://", out)
        self.assertIn("JSON", out)

    def test_mermaid_code_block_export_link(self):
        """ANTI-FRAGILITY: Mermaid blocks emit kokertech-export-mermaid:// action link."""
        registry = {}
        raw = "```mermaid\ngraph TD\nA-->B\n```"
        out = CanvasBlockRenderer.render_assistant_content(raw, registry)
        block_id = "cb_1"
        self.assertIn(f"href='kokertech-export-mermaid://{block_id}'", out)
        self.assertIn(f"href='kokertech-copy-code://{block_id}'", out)
        self.assertIn("Export Diagram", out)

    def test_unclosed_streaming_code_block(self):
        """ANTI-FRAGILITY: In-progress unclosed code fences render in container during streaming [ENH-5]."""
        registry = {}
        raw = "Here is the code in progress:\n```python\ndef stream_token():\n    return 1"
        out = CanvasBlockRenderer.render_assistant_content(raw, registry)

        self.assertEqual(len(registry), 1)
        block_id = "cb_1"
        self.assertIn(block_id, registry)
        self.assertEqual(registry[block_id], "def stream_token():\n    return 1")
        self.assertIn(f"href='kokertech-copy-code://{block_id}'", out)
        self.assertIn("PYTHON ⚡", out)
        # Sandbox execution link is suppressed while code is actively streaming
        self.assertNotIn("kokertech-run-code://", out)
        self.assertIn("def stream_token():", out)

    def test_format_mode2_canvas(self):
        from sub_agents import format_mode2_canvas
        mode2_res = {
            "status": "approved",
            "plan": "Step 1: Write code\nStep 2: Verify",
            "code": "```python\nprint('hello from mode 2')\n```",
            "audit": "VERDICT: APPROVED. Everything looks solid.",
            "retries": 1,
        }
        reg = {}
        html = format_mode2_canvas(mode2_res, reg)
        self.assertIn("Execution Plan", html)
        self.assertIn("Auditor Verdict: APPROVED", html)
        self.assertIn("kokertech-run-code://", html)
        self.assertIn("print('hello from mode 2')", list(reg.values())[0])

    def test_format_workflow_canvas(self):
        from workflow_engine import format_workflow_canvas, WorkflowResult, StepResult
        sr1 = StepResult(step_name="fetch_data", status="success", output="Fetched 10 items")
        sr2 = StepResult(step_name="generate_code", status="success", output="```python\ndef run(): pass\n```")
        res = WorkflowResult(workflow_name="Test Pipeline", overall="success", steps=[sr1, sr2])
        reg = {}
        html = format_workflow_canvas(res, reg)
        self.assertIn("Workflow Pipeline: SUCCESS", html)
        self.assertIn("fetch_data", html)
        self.assertIn("generate_code", html)
        self.assertIn("kokertech-run-code://", html)

    def test_canvas_block_types(self):
        from tabs.canvas_renderer import CanvasBlockType
        self.assertEqual(CanvasBlockType.OUTPUT, "output")
        self.assertEqual(CanvasBlockType.CODE, "code")
        self.assertEqual(CanvasBlockType.THINK, "think")
        self.assertEqual(CanvasBlockType.TOOL_CALL, "tool_call")

    def test_output_card_rendering(self):
        registry = {}
        raw = "<<OUTPUT:{\"title\": \"Build Output\", \"duration_ms\": 340}>>Finished successfully.<</OUTPUT>>"
        out = CanvasBlockRenderer.render_assistant_content(raw, registry)
        self.assertIn("Build Output", out)
        self.assertIn("340ms", out)
        self.assertIn("Finished successfully.", out)
        self.assertIn("kokertech-copy-code://", out)
        self.assertIn("cb_out_1", registry)
        self.assertEqual(registry["cb_out_1"], "Finished successfully.")


class TestPromptChipsBar(unittest.TestCase):
    """Test suite for PromptChipsBar component."""

    def setUp(self):
        self.bar = PromptChipsBar()

    def tearDown(self):
        self.bar.deleteLater()

    def test_initial_hidden(self):
        self.assertFalse(self.bar.isVisible())

    def test_set_chips_and_click(self):
        clicked = []
        self.bar.chip_clicked.connect(clicked.append)

        chips = ["Run tests", "Check health", "Review diff"]
        self.bar.set_chips(chips)

        self.assertTrue(self.bar.isVisible())
        self.assertEqual(self.bar.chips_layout.count(), 3)

        # Simulate click on first chip button
        first_btn = self.bar.chips_layout.itemAt(0).widget()
        first_btn.click()

        self.assertEqual(clicked, ["Run tests"])

    def test_clear_chips(self):
        self.bar.set_chips(["Chip 1"])
        self.assertTrue(self.bar.isVisible())

        self.bar.clear_chips()
        self.assertFalse(self.bar.isVisible())
        self.assertEqual(self.bar.chips_layout.count(), 0)


if __name__ == "__main__":
    unittest.main()
