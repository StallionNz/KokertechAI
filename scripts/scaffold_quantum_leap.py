#!/usr/bin/env python3
"""scaffold_quantum_leap.py — Scaffold Quantum Leap development tracks (Sprints 5–8) in conductor/tracks/."""

import json
from datetime import datetime, timezone
from pathlib import Path

root = Path(__file__).resolve().parent.parent
tracks_dir = root / "conductor" / "tracks"
tracks_dir.mkdir(parents=True, exist_ok=True)
now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

tracks_data = [
    # ── Sprint 5: Spatial Hierarchy & Navigation ──────────────────────────────
    {
        "id": "spatial_activity_rail_navigation_20261018",
        "type": "feature",
        "title": "Activity Rail & Multi-Domain Workspace Navigation",
        "desc": "Implement a vertical Activity Rail (collapsible/expandable) grouping 22 tabs into 5 curated workspaces, eliminating horizontal tab squishing.",
        "spec": """# Specification: Activity Rail & Multi-Domain Workspace Navigation

## Overview
Replaces the congested 22-tab horizontal `QTabWidget` with a modern vertical Activity Rail. The rail organizes the application into 5 executive workspace domains (Command Core, Knowledge Vault, Autonomous Ops, Cognitive Lab, System Studio) with hotkey navigation (Alt+1 through Alt+5) and active status micro-badges.

## Functional Requirements
- **ActivityRailWidget** in `tabs/activity_rail.py`:
  - 5 Workspace buttons with distinct SVG/Unicode icons and tooltips.
  - Active workspace indicator with accent glow.
  - Collapsible mode (52px width) with tooltip labels, expanding to 180px with text labels on toggle.
  - Badging API: `set_badge(workspace_id, count_or_status, color)` for live status.
- **Integration in `app_ui.py`**:
  - Insert ActivityRailWidget to the left of the central area.
  - Sub-tab switcher or stacked widget switching between domains without breaking any of the existing 22 tabs.
  - Hotkeys: `Alt+1` (Core), `Alt+2` (Vault), `Alt+3` (Ops), `Alt+4` (Lab), `Alt+5` (System).
- **Zero-Trust Compliance**:
  - Thread-safe badge updates via Qt dispatch.
  - State persistence in `CONFIG["ui_activity_rail_collapsed"]`.
""",
        "plan": """# Implementation Plan: Activity Rail & Multi-Domain Workspace Navigation

## Phase 1: Core ActivityRailWidget Implementation
- [ ] Create `tabs/activity_rail.py` implementing `ActivityRailWidget` with PyQt6.
- [ ] Implement workspace domain buttons, hover tooltips, and badge rendering.
- [ ] Implement collapse/expand toggle animation and signal emission.

## Phase 2: AppUI Integration & Workspace Grouping
- [ ] Wire `ActivityRailWidget` into `app_ui.py` central layout.
- [ ] Group the 22 tabs into the 5 workspace categories.
- [ ] Wire `Alt+1` through `Alt+5` shortcuts.

## Phase 3: Verification
- [ ] Verify tab switching and visual layout without clipping.
- [ ] Verify all 12 pre-flight quality gates pass.
""",
    },
    {
        "id": "collapsible_inspector_drawer_20261018",
        "type": "feature",
        "title": "Collapsible Telemetry & Audit Inspector Drawer",
        "desc": "Consolidate Desire Engine and Executive Audit logs into a collapsible right-hand drawer (Ctrl+\\), expanding primary chat canvas width.",
        "spec": """# Specification: Collapsible Telemetry & Audit Inspector Drawer

## Overview
Eliminate the 4-column screen squeeze by moving the Desire Engine suggestions and Executive Audit logs into a unified, collapsible right-hand inspector panel. This frees over 500px of horizontal space for the central chat canvas.

## Functional Requirements
- **InspectorDrawerWidget** in `tabs/inspector_drawer.py`:
  - Tabbed interior: Tab 1 "Desire / Suggestions", Tab 2 "Executive Audit", Tab 3 "Telemetry / Context".
  - Collapse / Expand toggle button pinned to the header.
  - Global hotkey `Ctrl+\\` (or `Ctrl+B`) to toggle drawer visibility.
  - Width splitter with durable state persistence in settings.
- **Integration in `app_ui.py`**:
  - Replace side-by-side Desire and Audit panels with `InspectorDrawerWidget`.
  - Maintain all existing signals (`log_to_audit`, suggestions updates).
""",
        "plan": """# Implementation Plan: Collapsible Telemetry & Audit Inspector Drawer

## Phase 1: InspectorDrawerWidget Component
- [ ] Author `tabs/inspector_drawer.py` with PyQt6.
- [ ] Include tabs for Desire Engine suggestions and Executive Audit logs.
- [ ] Add header with collapse button and title bar.

## Phase 2: Wiring in AppUI
- [ ] Replace static panels in `app_ui.py` with `InspectorDrawerWidget`.
- [ ] Re-route `log_to_audit` and `suggestions_panel` widgets to the inspector drawer.
- [ ] Wire `Ctrl+\\` shortcut for drawer toggle.

## Phase 3: Verification
- [ ] Verify drawer collapse/expand, splitter resizing, and signal updates.
- [ ] Verify all 12 pre-flight quality gates pass.
""",
    },
    {
        "id": "test_spatial_ui_components_coverage_20261018",
        "type": "quality",
        "title": "Spatial UI Components Dedicated Test Suite",
        "desc": "Author comprehensive unit and UI tests for ActivityRailWidget and InspectorDrawerWidget exercising signals, collapse states, and thread safety.",
        "spec": """# Specification: Spatial UI Components Dedicated Test Suite

## Overview
Provides automated test coverage for the new `ActivityRailWidget` and `InspectorDrawerWidget` components, ensuring high-DPI scaling, signal emission, keyboard shortcut triggering, and zero thread-affinity violations.

## Functional Scope
- `test_rail_workspace_selection`: Verify clicking rail buttons emits `workspace_changed` signal with correct index.
- `test_rail_collapse_toggle`: Verify width transitions between collapsed (52px) and expanded (180px).
- `test_rail_badges`: Test setting and clearing notification badges.
- `test_drawer_tabs_and_toggle`: Test tab switching and collapse/expand visibility.
- `test_drawer_audit_logging`: Test log message appending in audit tab.
""",
        "plan": """# Implementation Plan: Spatial UI Components Dedicated Test Suite

## Phase 1: Test Suite Implementation
- [ ] Author `tests/test_spatial_ui.py` with pytest-qt / QSignalSpy harnesses.
- [ ] Cover rail workspace transitions and badge updates.
- [ ] Cover drawer collapse, tab switching, and log formatting.

## Phase 2: Verification
- [ ] Execute `pytest tests/test_spatial_ui.py`.
- [ ] Run full 12 quality gates runner `python scripts/run_all_gates.py`.
""",
    },

    # ── Sprint 6: Conversational Canvas & Code Blocks ─────────────────────────
    {
        "id": "interactive_canvas_code_sandbox_20261018",
        "type": "feature",
        "title": "Interactive Code Blocks & 1-Click Sandbox Execution",
        "desc": "Render code blocks in chat with syntax highlighting, line numbers, Copy button, and 1-click 'Run in Sandbox' execution.",
        "spec": """# Specification: Interactive Code Blocks & 1-Click Sandbox Execution

## Overview
Enhance markdown rendering in the chat canvas to parse code blocks into distinct styled containers featuring language pills, copy-to-clipboard buttons, and 1-click execution in the local Python/Docker sandbox with inline execution results.
""",
        "plan": """# Implementation Plan: Interactive Code Blocks
- [ ] Enhance HTML/Markdown parser to generate interactive code block cards.
- [ ] Implement clipboard copy and sandbox execution bridge.
- [ ] Verify with unit tests and quality gates.
""",
    },
    {
        "id": "collapsible_reasoning_tool_cards_20261018",
        "type": "feature",
        "title": "Collapsible Reasoning & Tool Execution Cards",
        "desc": "Foldable accordions for model chain-of-thought (<think>) and tool call execution traces (<<TOOL_CALL>>) with duration and status pills.",
        "spec": """# Specification: Collapsible Reasoning & Tool Execution Cards

## Overview
Provide collapsible accordions for chain-of-thought `<think>` blocks and structured `<<TOOL_CALL:...>>` executions, displaying elapsed execution time, status badges, and expandable inputs/outputs.
""",
        "plan": """# Implementation Plan: Collapsible Reasoning & Tool Cards
- [ ] Implement collapsible card component in chat canvas.
- [ ] Parse `<think>` tags and format into timing accordion.
- [ ] Format tool invocations with status badges and inputs/outputs viewer.
- [ ] Verify with tests and quality gates.
""",
    },
    {
        "id": "proactive_prompt_chips_20261018",
        "type": "feature",
        "title": "Proactive Next-Action Prompt Suggestion Chips",
        "desc": "Dynamic 1-click prompt suggestion chips positioned directly above the input box, populated by real-time Desire Engine heuristics.",
        "spec": """# Specification: Proactive Next-Action Prompt Suggestion Chips

## Overview
Expose Desire Engine curiosity and next-step recommendations as interactive clickable pill chips right above the chat input box for instant 1-click interaction.
""",
        "plan": """# Implementation Plan: Proactive Prompt Chips
- [ ] Build PromptChipsBar widget above chat input in `app_ui.py`.
- [ ] Connect Desire Engine recommendation signals to chip updates.
- [ ] Wire chip click to auto-populate or auto-execute input.
- [ ] Verify with tests and quality gates.
""",
    },

    # ── Sprint 7: Universal Omnibar ───────────────────────────────────────────
    {
        "id": "spotlight_omnibar_command_palette_20261018",
        "type": "feature",
        "title": "Spotlight Omnibar & Universal Command Palette",
        "desc": "Supercharge Mini-HUD (Ctrl+K / Ctrl+Space) into a fuzzy-searching global command palette across tabs, actions, memory vault, and settings.",
        "spec": """# Specification: Spotlight Omnibar & Universal Command Palette

## Overview
Expand `tabs/mini_hud.py` into a full keyboard-first Omnibar command palette with fuzzy search across all application tabs, actions, settings toggles, and memory vault records.
""",
        "plan": """# Implementation Plan: Spotlight Omnibar
- [ ] Implement fuzzy action registry in `tabs/mini_hud.py`.
- [ ] Add tab navigation, settings toggling, and memory search actions.
- [ ] Wire global shortcuts `Ctrl+K` and `Ctrl+Space`.
- [ ] Verify with tests and quality gates.
""",
    },

    # ── Sprint 8: Ambient Telemetry & Waveforms ───────────────────────────────
    {
        "id": "ambient_cockpit_telemetry_sparklines_20261018",
        "type": "feature",
        "title": "Ambient Cockpit Telemetry Sparklines",
        "desc": "Real-time micro-sparkline graphing tokens/second generation speed, VRAM utilization, and speculative draft speedup in the status bar.",
        "spec": """# Specification: Ambient Cockpit Telemetry Sparklines

## Overview
Upgrade the status bar with compact, high-performance QPainter sparklines showing live token generation speed (t/s), VRAM capacity percentage, and speculative draft acceptance ratio.
""",
        "plan": """# Implementation Plan: Telemetry Sparklines
- [ ] Build `TelemetrySparklineWidget` in `ui_components.py`.
- [ ] Hook streaming latency and token generation callbacks to sparkline.
- [ ] Integrate into status bar permanent widgets.
- [ ] Verify with tests and quality gates.
""",
    },
    {
        "id": "audio_waveform_visualizer_20261018",
        "type": "feature",
        "title": "Fluid Audio Waveform Push-to-Talk Visualizer",
        "desc": "Animated multi-bar audio waveform visualizer for push-to-talk voice recording and TTS playback.",
        "spec": """# Specification: Fluid Audio Waveform Push-to-Talk Visualizer

## Overview
Replace the static 'Mic' button with an animated audio waveform widget that reacts dynamically to microphone input volume and TTS speech playback.
""",
        "plan": """# Implementation Plan: Audio Waveform Visualizer
- [ ] Implement `AudioWaveformWidget` in `ui_components.py`.
- [ ] Hook into audio recording input buffer RMS volume.
- [ ] Integrate with push-to-talk button state.
- [ ] Verify with tests and quality gates.
""",
    },
]

for t in tracks_data:
    t_dir = tracks_dir / t["id"]
    t_dir.mkdir(parents=True, exist_ok=True)

    meta = {
        "id": t["id"],
        "type": t["type"],
        "title": t["title"],
        "status": "active",
        "created_at": now_iso,
        "updated_at": now_iso,
        "summary": t["desc"],
    }
    with open(t_dir / "metadata.json", "w", encoding="utf-8") as f:
        json.dump(meta, f, indent=2)

    with open(t_dir / "spec.md", "w", encoding="utf-8") as f:
        f.write(t["spec"].strip() + "\n")

    with open(t_dir / "plan.md", "w", encoding="utf-8") as f:
        f.write(t["plan"].strip() + "\n")

print(f"Scaffolded {len(tracks_data)} Quantum Leap development tracks in conductor/tracks/.")
