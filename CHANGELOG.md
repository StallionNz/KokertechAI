# Changelog

For the complete historical changelog spanning all prior releases, see [docs/CHANGELOG.md](docs/CHANGELOG.md).

---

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
