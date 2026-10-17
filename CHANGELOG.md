# Changelog

For the complete historical changelog spanning all prior releases, see [docs/CHANGELOG.md](docs/CHANGELOG.md).

---

## [0.24.3] - 2026-10-18 — Sprint 8: Ambient Cockpit Telemetry & Fluid Audio Waveforms

- **Ambient Cockpit Telemetry Sparklines (`tabs/telemetry_sparkline.py`)**: Real-time micro-sparkline graph in the status bar rendering rolling token generation velocity (t/s), dynamic VRAM utilization bar with warning thresholds (Crimson >90%, Amber >70%, Emerald normal), and speculative drafting multiplier badge (`⚡ Nx` / `⚡ Direct`). High-DPI QPainter antialiased rendering with smooth gradient fills and rich tooltip telemetry.
- **Fluid Audio Waveform Push-to-Talk Visualizer (`tabs/audio_waveform.py`)**: Animated 7-bar equalizer widget docked in the input row next to `btn_mic`. Features 25 FPS wave physics reacting to microphone recording, VAD voice input, and TTS playback states (`idle`, `recording`, `speaking`). Emits click and recording toggle signals with smooth sinusoidal height interpolation.
- **Executive App Wiring & Synchronization (`app_ui.py`, `app_hotkeys.py`, `app_lifecycle.py`)**: Integrated sparkline into `statusBar().addPermanentWidget()` and audio waveform into `input_row`. Synchronized live token velocity callbacks in `_on_stream_token` and `handle_ai_reply`, real-time VRAM polling in `update_vram`, push-to-talk toggling in `start_voice_record`/`stop_voice_record`, and TTS speaking states.
- **Dedicated Ambient Telemetry Test Suite (`tests/test_ambient_telemetry.py`)**: Authored 12 unit tests covering ring buffer management, t/s samples, VRAM MB/GB calculations, speculative decoding badges, waveform state machine, RMS amplitude normalization, mouse click toggles, and crash-free offscreen paint events.
- **Conductor Milestone Archival**: Completed, verified, and archived Sprint 8 tracks in `conductor/archive/`.

## [0.24.2] - 2026-10-18 — Sprint 7: Spotlight Omnibar & Universal Command Palette

- **Spotlight Omnibar & Action Registry (`tabs/mini_hud.py`)**: Supercharged the floating Mini-HUD overlay into a full Raycast-grade Command Palette (`>`) with fuzzy matching across 22 tabs, executive system actions, and instant settings toggles.
- **Fuzzy Search & Subsequence Matching (`tabs/mini_hud.py`)**: Zero-dependency deterministic fuzzy matching scoring across titles, descriptions, and keywords, ranking actions by prefix and word-boundary priority.
- **Global Shortcut & Keyboard Navigation (`app_ui.py`, `app_hotkeys.py`)**: Rebound `Ctrl+K` to open the Spotlight Omnibar directly in command palette mode (`>`), `Ctrl+Shift+F` for deep 3-way historical search, and enabled arrow-key navigation (Up/Down) with instant Enter execution.
- **Dedicated Omnibar Test Suite (`tests/test_omnibar.py`)**: Authored 15 unit tests covering fuzzy scoring, action registration, palette mode detection, tab routing, setting toggling, and keyboard event filter handling.
- **Conductor Milestone Archival**: Completed, verified, and archived Sprint 7 track in `conductor/archive/`.

## [0.24.1] - 2026-10-18 — Sprint 6: Conversational Canvas, Interactive Code Blocks & Reasoning Accordions

- **Interactive Code Blocks & 1-Click Sandbox Execution (`tabs/canvas_renderer.py`)**: Assistant code blocks are now styled with dark glass styling, language tags, line numbers, and custom clickable action pills (`kokertech-copy-code://` and `kokertech-run-code://`) to copy or dispatch directly to the code sandbox.
- **Collapsible Reasoning Accordions & Tool Execution Cards (`tabs/canvas_renderer.py`)**: Local model `<think>` reasoning traces are automatically parsed into foldable violet accordions showing token/character count. Tool invocations (`<<TOOL_CALL:...>>`) render into interactive amber cards with formatted JSON payload inspection.
- **Proactive Next-Action Prompt Chips (`tabs/canvas_renderer.py`)**: Floating proactive prompt suggestion bar anchored above chat input with smooth hover animations. Emits 1-click prompt seeds to immediately populate the input box.
- **Dedicated Canvas Renderer Test Suite (`tests/test_canvas_renderer.py`)**: 9 unit tests verifying syntax highlighting, custom URI scheme routing, code block registry, `<think>` accordion generation, tool execution card formatting, and prompt chip clicks.
- **Conductor Milestone Archival**: Completed, verified, and archived Sprint 6 tracks in `conductor/archive/`.

## [0.24.0] - 2026-10-18 — Sprint 5: Quantum Leap Spatial Architecture (Activity Rail & Collapsible Inspector)

- **Vertical Activity Rail (`tabs/activity_rail.py`)**: Replaced the congested 22-tab horizontal bar with a sleek, collapsible Activity Rail organizing tabs into 5 curated workspaces (`Core`, `Vault`, `Ops`, `Lab`, `System`). Features live micro-badges, tooltip popups, and keyboard shortcuts `Alt+1` through `Alt+5`.
- **Collapsible Inspector Drawer (`tabs/inspector_drawer.py`)**: Consolidated the Desire Engine suggestions and Executive Audit logs into a unified, collapsible right-side drawer toggleable via `Ctrl+\\` or header button. Reclaims over 500px of horizontal space for the central conversational reading canvas.
- **Dedicated Spatial UI Test Suite (`tests/test_spatial_ui.py`)**: Authored 9 unit and UI tests verifying rail workspace selection, collapse/expand width transitions (54px vs 160px), badge manipulation, tab lookup routing, and drawer audit logging.
- **Conductor Milestone Scaffolding & Archival**: Scaffolded Quantum Leap tracks for Sprints 5 through 8 in `conductor/tracks/`. Implemented, verified, and archived Sprint 5 tracks in `conductor/archive/`.

## [0.23.1] - 2026-10-18 — Sprint 4: Modular Services Dedicated Test Coverage & Speculative Benchmarking

- **PromptService Test Suite**: Authored `tests/test_prompt_service.py` with 19 comprehensive unit tests covering PromptBuilder delegations, progressive tool disclosure (`<<LOAD_TOOLS:...>>`), TTL decay/eviction, structured XML/regex response parsing, and tool call extraction.
- **HistoryService Test Suite**: Authored `tests/test_history_service.py` with 12 unit tests verifying thread-safe history mutation, model-aware dynamic cap scaling (4x multiplier for large-context tags), message truncation, summary disk persistence, and the fail-fast `model_lookup` callable guard.
- **SkillService Test Suite**: Authored `tests/test_skill_service.py` with 8 unit tests covering `.blackbox/skills/` policy injection into system prompts, whitespace-only/missing file fallbacks, delimiter safety, and the lazy singleton reset pattern (`_reset_skill_service_for_tests`).
- **ProviderService Test Suite**: Authored `tests/test_provider_service.py` with 9 unit tests verifying token budgeting tag hierarchy (Decision 8 Layer B), post-flight sentinel response detection (Layer C), mtime-keyed TTL JSON caching, and provider fallback execution.
- **Speculative Drafting Benchmark Harness**: Implemented `scripts/benchmark_speculative.py` supporting synthetic mock and live local inference benchmarks. Evaluates baseline vs decoupled speculative latencies, token throughput, draft acceptance percentage, and safety RAM guard thresholds (>90% RAM bypass).
- **Quality Gates Compliance**: 48 new unit tests passing with zero regressions across all 12 pre-flight verification quality gates.

## [0.23.0] - 2026-10-17 — Tri-Scale Audit Sprints 1–3 Complete: Multi-Provider Speculative Drafting, SVG Hardening, UI Sweep & Quality Gates

- **Multi-Provider Speculative Drafting**: Decoupled `draft_provider` and `verifier_provider` in `services/speculative_service.py` to allow pair-inference across distinct local models or engines. Added dynamic RAM memory guard (>90% memory bypasses drafting to preserve host stability). Unit tests verified across single, dual, cancellation, and error fallback execution paths (`tests/test_speculative_service.py`).
- **SVG & Data URI Security Hardening**: Sanitizer defense-in-depth in `html_sanitizer.py`. Enforced safe data URI filtering (`data:image/{png,jpeg,webp,gif}` allowed; `data:image/svg+xml`, `data:text/html`, and unregistered schemes strictly blocked). Neutralized unescaped single quotes (`'`) and entity-quoted attributes (`&quot;`, `&#39;`). Defaulted tag allowlist to safe subsets with 19/19 passing tests (`tests/test_html_sanitizer.py`).
- **Headless UI Sweep & Verification**: Offscreen dashboard initialization and visual snapshot pipeline verified via `scripts/capture_ui_preview.py` rendering high-fidelity dashboard preview `assets/dashboard_preview.png`. 12/12 tabs passed offscreen UI regression sweep (`scripts/ci_tabs_regression.py`) with 0 errors, 0 timeouts, and 0 memory leaks.
- **Neural Graph Physics & Accessibility**: Added Barnes-Hut quadtree repulsion and velocity damping in `ui_components.py` for stable force-directed physics layout. Implemented High-Contrast accessible styling and palette toggles in `tabs/neural_graph_tab.py`.
- **Resource History Ring Buffer**: Enforced fixed-capacity ring buffer eviction and clear mechanics in `resource_history.py` with full unit test coverage (`tests/test_resource_history.py`).
- **Git Tracker Traversal Optimization**: Pruned directory traversal in `git_tracker.py:108-120` to bypass `.git`, `dist`, `__pycache__`, and build artifact folders during snapshot walks.
- **CLI Commands & Diff Viewer Test Suites**: Authored comprehensive test suites for CLI interactive commands (`tests/test_cli_commands.py` - 16 tests) and diff viewer rendering (`tests/test_cli_diff_viewer.py` - 11 tests). Fixed CLI session ordering descending by timestamp in `cli/session.py`.
- **Async Chat History Loading**: Background non-blocking pagination and message loading in `tabs/chat_history_tab.py`.
- **Conductor Milestone Archiving**: Completed and archived 24 tracks across Sprint 1, Sprint 2, Sprint 3, and Foundation milestones in `conductor/archive/`.
- **Pre-Flight Quality Gates**: All 12 automated gates verified passing in `scripts/run_all_gates.py` (0 lint drift, 0 silent catches, clean anchor links, clean table rendering).
