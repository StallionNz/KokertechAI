# Changelog

Historical pre-git release notes live in the local-only `docs/` archive (not distributed in this public tree; see [README.md](README.md)).

---

## [Unreleased]

- No unreleased changes yet.

---

## [0.43.1] - 2026-11-29

- **Python 3.11 CI restored**: two session-journal f-strings embedded backslashes in their expressions (PEP 701 only allows that from 3.12), so the CI interpreter rejected the module, importing `app_core` failed, and all 5,233 tests errored at setup. `unload_model` now serialises its lazy `torch` import — two concurrent unloads crashed inside `create_module` and hung a test chunk until its 900 s timeout. Session IDs gained an `os.urandom` suffix so two IDs minted in the same clock tick no longer collide on `session_metadata`'s primary key, and `closeEvent` tolerates a missing optional `keyboard` module instead of raising `ImportError` at shutdown.
- **CI diagnostics and test determinism**: `run_parallel_chunked.py` echoes the tail of a failing chunk's log (CI previously reported counts and names with no traceback) and survives characters the cp1252 console cannot encode. Tests no longer assume optional packages (`keyboard`, `pyperclip`) or a machine-specific `lms` binary, pin the local `execute_script` backend instead of depending on Docker being absent, force mtimes instead of trusting filesystem timestamp granularity, use the deterministic `RLock` probe available before 3.14, and map embedding-cache stub queries to fixed values instead of `hash()` modulo.

---

## [0.43.0] - 2026-11-29

- **Repository-wide bug-audit sweep (rounds 4–5)**: Closed verified defects across the vault (`db`, `search`, `core` connection-pool epochs, non-finite vector guards), tool-execution policy screening, secret-workspace path protection, loopback network boundaries, HTML sanitizer tag boundaries, provider message normalization, Docker sandbox memory limits, git-tracker caching, workflow error propagation, notification/MCP lifecycle, sensory framebuffer affinity, session export normalization, plugin edge cases (empty `write_file`, webhook failure propagation, `tool_use` timeout, `read_file`/`read_excel`/`generate_docx` arguments), CLI session/audit pairing, fourteen dashboard tabs, and six maintenance scripts. Regression coverage lives in `tests/test_repo_audit_round4.py` and `tests/test_repo_audit_round5.py`.
- **Suite determinism**: the CrewAI import-probe test now reloads `crew_integration` under the failing import instead of trusting cached module state, and the two non-blocking UI contracts (`update_vram`, deferred TTS voice catalog) assert "returned before the 350 ms worker finished" rather than racing a 50 ms wall-clock budget. `tests/test_classify_intent.py` injects a stub model, so intent classification no longer skips without a model file.
- **Windows setup-wizard packaging**: added `scripts/build_installer_exe.py`, which wraps the frozen PyInstaller bundle, Piper voices and ggml/Vulkan runtime libraries into a single portable `KokertechAI_Setup.exe` (built-in `csc.exe` WinForms wizard, Zip64 streaming install, SHA-256 starter-model download, `--silent` install for CI). Fixed standalone execution (`python scripts/build_installer_exe.py`) by bootstrapping the repo root onto `sys.path`.
- **Frozen-bundle smoke check repaired**: `scripts/build_exe.py` now re-stages bundle data idempotently (a rebuild over an existing `build/staged_data` hit WinError 183), drains the child's stdout/stderr with `communicate()` instead of deadlocking on a full pipe while llama.cpp loads the model, and allows 60 s for a cold start. Headless mock runs (`KOKERTECH_MOCK_MODE=1`) now skip the modal first-run onboarding wizard, which previously blocked the smoke check forever in a pristine workspace.
- **Gate 9 silent-catch paydown complete**: Drove `scripts/silent_catch_baseline.json` from 228 to 97 entries and eliminated every bare `except Exception` handler from the baseline. All previously silent catch-alls now either log a breadcrumb (with `exc_info` where the traceback is safe), carry a `silent-catch audit: intentional` marker for log-failure and teardown guards, or were resolved by narrowing to specific exception types. The final audit of the 124 specific-exception entries added 14 breadcrumbs, marked 13 legitimate no-log guards, and retained 97 documented best-effort guards.

---

## [0.42.0] - 2026-11-18

- **Sprint 29: MCP Resilience, CLI Hardening & UI Polish**:
  - Hardened `MCPServerConnection` (`mcp_client.py`) with `ipaddress`-based link-local, unspecified, and cloud-metadata SSRF filtering (`_validate_mcp_url`), persistent `requests.Session` connection pooling with `close()`, `allow_redirects=False` with `3xx` redirect blocking, and thread-safe monotonic JSON-RPC request IDs.
  - Synchronized `MCPClientManager` (`mcp_client.py`, `plugins/mcp_client.py`) with `threading.RLock()` across registry/manager accessors and mutators, added `connect_server()`, rebound synced `MCP_*` closures on server replacement in `sync_to_registry`, and surfaced `conn.error` failures in `MCP_CONNECT`.
  - Escaped dynamic strings with `rich.markup.escape` in `print_system`, `print_error`, `print_success` (with opt-in `markup=True`), and `print_user` (`cli/formatting.py`), persisted `context["last_audit_report"] = report` in `cmd_audit` (`cli/handlers/audit_handlers.py`), and added 21 unit tests in `tests/test_cli_handlers_and_formatting.py`.
  - Capped `self._progress_log_display.document().setMaximumBlockCount(500)` (`app_ui.py`) and extracted luminance-aware `_card_text_color()` for user, assistant, and error chat cards across dark and light themes (`app_ui.py`, `tests/test_app_ui.py`).

- **Universal Audit & Pre-Release Hardening (Release, CI, Packaging, DR & Docs)**:
  - Hardened CI/CD workflows (`.github/workflows/ci.yml`, `.github/workflows/release.yml`, `tox.ini`, `install.bat`, `kokertechai.cmd`) to install from SHA-256 hash-verified `requirements.lock`, enforce `--ci --strict` pre-flight gates, verify release tag parity against `get_project_version()`, isolate `contents: write` into a draft-release publish job, and run frozen-EXE smoke tests before packaging.
  - Updated `scripts/build_exe.py` to stage clean data without `__pycache__`/`*.pyc` or dev graph artifacts, use `os.pathsep`, fix `--onefile` `dist_dir`, bundle dynamic plugin dependencies (`bs4`, `docx`, `openpyxl`, `pandas`, `pypdf`, `send2trash`, `joblib`, `duckduckgo_search`, `flask`, `fastapi`, `uvicorn`, `starlette`, `networkx`, conditional `pyarrow`), and collect `PyQt6.QtWebEngineCore`/`Widgets` properly.
  - Hardened `scripts/safe_subprocess.py` (no `shell=True` to `Popen`, metacharacter rejection, validated `argv` allowlist), `utils/gpu.py` (`timeout=5`), `scripts/download_starter_model.py` (exact SHA-256 + byte-length verification), and DR scripts (`backup_session_chats.py`, `restore_session_chats_backup.py`, `verify_snapshot_roundtrip.py`, `cron_nightly_dr_smoke.*`) with dynamic workspace paths and SQLite `-wal`/`-shm` sidecar cleanup.

- **Universal Audit & Pre-Release Hardening**:
  - Hardened CI/CD pipelines (`.github/workflows/ci.yml`, `.github/workflows/release.yml`) with SHA-pinned actions, explicit permissions, dependency installation, pre-release quality gates, and SHA-256 artifact checksums.
  - Resolved PyInstaller frozen `_MEIPASS` resource and plugin resolution (`config.py`, `scripts/build_exe.py`), added WebEngine bundling, and included `LICENSE` in release archives.
  - Propagated unit test failure exit codes in `scripts/run_parallel_chunked.py` and pinned all open-ended and plugin dependencies in `requirements.txt`.
  - Moved chat-history serialization, provider process-table scans, and knowledge-graph imports off the GUI thread (`app_lifecycle.py`, `tabs/neural_graph_tab.py`), and cached parsed session-journal events against the journal's stat signature so the 5s refresh no longer re-reads the file from byte 0.
  - Bounded `search_log` retention in `vault_cleaner.py`, added a pre-upgrade vault snapshot plus `PRAGMA user_version` in `vault_upgrade.py`, and switched `.db` files in `scripts/backup_session_chats.py` to SQLite's online backup API.
  - Declared the `allow_network_tools` consent key in `config.py` so the existing plugin network-permission gate is user-configurable.
  - Reconfirmation sweep closed the last audit gaps: session filtering now hides rows instead of rebuilding 4,000 items per keystroke, the parallel-context fallback catches explicit exception types, chat import states that messages stay in-memory, window geometry is persisted (debounced) on move/resize rather than only at close, theme contrast warnings surface in the save dialog, and the unused duplicate graph template was removed.
  - Committed `requirements.lock` — the resolved transitive dependency closure for the pinned top-level manifest — so clean installs are reproducible (`requirements.txt` documents the regenerate command).
  - Global Search now scans in-memory chat history inside the worker thread (`tabs/global_search.py`), graph-node drags persist in one `executemany` transaction (`tabs/neural_graph_tab.py`), and MCP errors redact URLs, host addresses and filesystem paths (`mcp_client.py`).
  - Memory Browser now reads both tables on a worker thread and renders the preloaded rows on the GUI thread (`tabs/memory_browser_tab.py`); document ingestion batches chunks into one embedding pass and one transaction via `memory_vault.store_memories_batch` (`doc_pipeline.py`, `memory_vault.py`).

---

## [0.41.0] - 2026-11-03 — Sprint 28: CLI Command Handler Registry, FastAPI Jinja2 Externalization, Prompt Assembly Middleware & Mini-HUD Dead Import Purge

- **CLI Command Handler Registry Pattern (`cli/handlers/`, `cli/commands.py`) [REW-8]**:
  - Extracted modular `HandlerRegistry` pattern with `@default_registry.register(name, aliases=...)`.
  - Extracted audit commands into `cli/handlers/audit_handlers.py` and system commands (`/help`, `/clear`, `/system`, `/reset`, `/health`, `/vram`, `/stats`, `/changelog`, `/exit`, `/quit`) into `cli/handlers/system_handlers.py`.
  - Retained 100% backward compatibility with `cli.commands.dispatch` and legacy handler functions.
  - Verified with 13/13 passing tests in `tests/test_cli_handlers.py`.
- **FastAPI Jinja2 Template Externalization (`services/template_service.py`, `templates/`, `kokerpro_fastapi.py`) [REW-9]**:
  - Implemented `TemplateEngine` in `services/template_service.py` supporting Jinja2 template rendering with offline string-replacement fallback.
  - Externalized monolithic inline HTML/HTMX string templates into `templates/` (`templates/partials/plugin_table.html`, `templates/partials/plugin_row.html`, etc.).
  - Preserved exact API and dashboard contracts for Alpine.js and HTMX stream integration.
  - Verified with 7/7 passing tests in `tests/test_fastapi_templates.py` and 40/40 tests in `tests/test_kokerpro_fastapi.py`.
- **Composable Prompt Assembly Middleware Pipeline (`services/prompt_pipeline.py`, `kokertechController.py`) [REW-12]**:
  - Implemented `PromptContext` dataclass and `PromptFilter` ABC with 4 discrete filters:
    - `BudgetTruncator`: Newline-boundary aware context budgeting with safe truncation.
    - `PersonaFilter`: Agent contract loading (`Kokertech.agent.md`, `Buffy.agent.md`), frontmatter/blockquote stripping, and character budget enforcement.
    - `MemoryFilter`: Memory score/importance metric stripping (`_clean_memory_metrics`) and KV-cache static/dynamic retrieval separation.
    - `ToolSchemaFilter`: Progressive disclosure schema injection and cognitive loop bias feedback.
  - Implemented `PromptPipeline` orchestrator with filter chaining and message assembly (`assemble_messages`).
  - Registered `prompt_pipeline` in canonical service registry (`services/registry.py`) and wired into `kokertechController.py`.
  - Verified with 21/21 passing tests in `tests/test_prompt_pipeline.py` and 205/205 tests in `tests/test_kokertechController.py`.
- **Dead Import Purge in Mini-HUD (`tabs/mini_hud.py`, `tests/test_mini_hud.py`) [ENH-51]**:
  - Purged 11 unused imports in `tabs/mini_hud.py` to restore Gate 7 (Ruff baseline lint gate) to 0 new violations.
  - Decoupled `NeonCompanionWidget` in `tabs/neon_companion.py` and updated gaze tracking cursor mock in `tests/test_mini_hud.py`.
  - Verified with 76/76 passing tests in `tests/test_mini_hud.py`.
- **Repository Interactive Architecture Graph Map (`assets/repo_graph_map.html`, `scripts/generate_repo_graph.py`)**:
  - Generated standalone 100% offline interactive force-directed graph visualizer of the repository (206 modules, 599 dependency edges across 10 subsystems).

---

## [0.40.0] - 2026-11-03 — Sprint 27: Vectorized Cosine Similarity, Temporal Decay Hoisting, Glob Pattern Filtering, Tool Audit Tail Seeking, HookBus Middleware, Pydantic DAG Engine & Sub-Agent Registry

- **Single Reference Timestamp in Journal Temporal Decay (`vault/journal.py`) [ENH-31]**:
  - Implemented `calculate_temporal_decay()` supporting ISO timestamps, datetime objects, formatted strings, and unix epochs with configurable half-life.
  - Hoisted single reference timestamp `now = datetime.now(timezone.utc)` outside the iteration loop in `get_episodic_context`, eliminating repetitive clock syscalls and ensuring deterministic scoring across all records.
  - Verified with 7/7 passing unit tests in `tests/test_sprint27_enhancements.py`.
- **Vectorized NumPy Cosine Similarity in Memory Search (`vault/search.py`, `vault/__init__.py`) [ENH-47]**:
  - Implemented `vectorized_cosine_similarity()` evaluating normalized dot products over 2D candidate embedding matrices in a single vectorized BLAS pass.
  - Handles 0-norm vectors, dimension mismatches, and JSON string embeddings safely with exact scalar equivalence to `_cosine_similarity`.
  - Verified with 6/6 passing unit tests in `tests/test_sprint27_enhancements.py`.
- **Glob Pattern Filtering in List Files Plugin (`plugins/list_files.py`) [EXT-21]**:
  - Added `pattern: str = "*"` support with `fnmatch.fnmatch` filtering, pagination, and `dirs_first` sorting.
  - Verified with unit tests in `tests/test_list_files.py`.
- **Tail-Seeking Chunked Ingestion for Tool Audit Log (`services/tool_execution_service.py`, `tabs/tool_audit_tab.py`) [ENH-39]**:
  - Implemented `tail_read_jsonl()` seeking backwards from EOF in 8KB chunks to read the last $N$ audit entries without loading multi-megabyte files into memory.
  - Added persistent fallback in `tabs/tool_audit_tab.py` to restore recent audit trail entries on startup from `data/tool_execution_audit.jsonl`.
  - Verified with 5/5 passing unit tests in `tests/test_sprint27_enhancements.py` and 15/15 tests in `tests/test_tool_audit_tab.py`.
- **Event-Driven HookBus Plugin Middleware (`services/hook_bus.py`, `plugin_registry.py`) [REW-10]**:
  - Extracted modular `HookBus` lifecycle bus supporting `register_before()` and `register_after()` lifecycle callbacks for pre-execution parameter inspection/security guards and post-execution output transformation.
  - Implemented `workspace_containment_hook` blocking path traversal attempts outside `WORKSPACE_DIR` and preventing workspace root deletion.
  - Verified with 5/5 passing unit tests in `tests/test_plugin_registry.py`.
- **Typed Pydantic DAG Validation and Cycle Detection (`workflow_engine.py`) [REW-11]**:
  - Implemented `WorkflowStepModel` and `WorkflowDAGModel` with Kahn's topological sort for DAG cycle detection and dependency validation.
  - Verified with 14/14 passing unit tests in `tests/test_workflow_engine.py`.
- **Configurable Sub-Agent Persona Registry & Dynamic Overrides (`sub_agents.py`) [REW-14]**:
  - Implemented `register_sub_agent_persona()` enabling runtime dynamic registration of custom sub-agents with dedicated prompts, temperature, and token budgets.
  - Added `get_all_persona_prompts()`, `get_valid_personas()`, and `get_persona_config()` supporting user overrides via `CONFIG["sub_agent_prompts"]` and `CONFIG["sub_agent_configs"]`.
  - Verified with 59/59 passing unit tests in `tests/test_sub_agents.py`.
- **Atomic Application Settings Persistence (`config.py`) [ENH-50]**:
  - Enforced atomic JSON configuration saving via staging `.tmp` write and `os.replace` to prevent corrupted configs on process termination.
- **Capture Screen Monitor Bounds Validation & Multi-Monitor Guard (`plugins/capture_screen.py`) [ENH-11]**:
  - Added monitor index validation and safe fallback to primary screen.

---

## [0.39.0] - 2026-11-03 — Sprint 26: Acoustic VAD Pre-Filter, Headless Session Export, Async MCP Discovery, Audio Stream Resilience, Multi-Monitor Snapping & Drag-and-Drop Ingestion

- **Lightweight Acoustic VAD Pre-Filter (`wake_word.py`) [ENH-19]**:
  - Implemented `_is_voice_candidate()` combining RMS energy thresholding with normalized Zero-Crossing Rate (ZCR, `_compute_zcr()`) in `wake_word.py`.
  - Rejects low-frequency mechanical rumble, HVAC hum, and high-frequency hiss prior to Whisper STT inference, reducing background CPU load by >20% during quiet periods.
  - Verified with 7/7 passing unit tests in `tests/test_wake_word_vad.py` including rumble, tone, and noise rejection assertions.
- **Headless Session Export & Rendering Service (`services/session_exporter.py`, `tabs/chat_history_tab.py`) [REW-13]**:
  - Extracted pure headless export service `SessionExportService` with `render_html()`, `render_markdown()`, `render_json()`, and `render_single_entry_markdown()`.
  - Decoupled session export and serialization from Qt widgets, enabling seamless CLI, headless script, and API consumption.
  - Refactored `ChatHistoryTabMixin` to delegate export rendering to `services/session_exporter.py` with robust character escaping and badge styling.
  - Verified with 6/6 passing unit tests in `tests/test_session_exporter.py` and 19/19 passing tests in `tests/test_chat_history_tab.py`.
- **Background MCP Tool Discovery Worker (`tabs/mcp_client_tab.py`) [ENH-38]**:
  - Implemented `MCPDiscoveryWorker(QThread)` offloading server connectivity checks and tool registration from the PyQt GUI thread.
  - Provided cooperative interruption (`requestInterruption()`) and clean signal marshaling (`discovery_finished`, `discovery_failed`) preventing desktop interface lockup during slow server responses.
  - Added duplicate call guards to ignore redundant discovery requests while a worker is actively executing.
  - Verified with 4/4 passing unit tests in `tests/test_mcp_client_tab.py`.
- **Microphone Audio Stream Read Recovery & Duration Safety Guard (`acoustic_pipeline.py`, `workers.py`) [ENH-48]**:
  - Added consecutive read error limit (`_MAX_READ_ERRORS = 3`) to `VoiceLoopWorker.run()` in `acoustic_pipeline.py`, emitting diagnostic `error_signal` on USB disconnect or overflow rather than looping infinitely.
  - Implemented `voice_max_record_seconds` duration guard in `VoiceRecorderWorker.run()` (`workers.py`) preventing unbounded memory buffer accumulation if recording is left active.
  - Verified with unit tests in `tests/test_acoustic_pipeline.py` and `tests/test_workers.py`.
- **Spectral Gating Audio Noise Suppression (`acoustic_pipeline.py`) [EXT-28]**:
  - Added `suppress_noise()` using spectral gating and background noise subtraction over incoming 16-bit PCM streams when `audio_noise_suppression` is enabled in configuration.
  - Verified with 6/6 passing unit tests in `tests/test_acoustic_pipeline.py`.
- **Logger Safe Rename & File-Lock Retry Extraction (`kokertech_logger.py`) [ENH-20]**:
  - Extracted `_safe_rename_with_retry()` in `KokertechLogger` consolidating rollover file renaming and linear backoff retries on Windows file locks, eliminating duplicate code paths.
  - Verified with 13/13 passing unit tests in `tests/test_log_rotation.py` and 7/7 tests in `tests/test_kokertech_logger.py`.
- **Multi-Monitor Dock Snapping for Mini HUD Companion (`tabs/mini_hud.py`) [EXT-27]**:
  - Added `_create_dock_snap_menu()` and `snap_companion_to()` in `tabs/mini_hud.py` supporting all connected displays discovered via `QGuiApplication.screens()`.
  - Added corner presets (Top-Left, Top-Right, Bottom-Left, Bottom-Right) with monitor coordinate clamping and QSettings persistence.
  - Verified with 3/3 passing unit tests in `tests/test_mini_hud.py`.
- **Drag-and-Drop Batch File Ingestion (`tabs/document_pipeline_tab.py`) [EXT-32]**:
  - Implemented `PipelineFileListWidget` and `DocPipelineDropZone` supporting drag-and-drop ingestion with external file and folder drop handling, directory recursion, and automatic queueing directly into the file list widget.
  - Verified with 31/31 passing unit tests in `tests/test_document_pipeline_tab.py`.
- **Persona Schema Validation & Corruption Quarantine (`config.py`, `tabs/settings_tab.py`) [ENH-24]**:
  - Implemented `validate_and_sanitize_personas()` in `config.py` with type guards, string trimming, and automatic quarantine of corrupt `personas.json` files.
  - Verified with 128/128 passing unit tests in `tests/test_config.py`.

---

## [0.38.0] - 2026-11-03 — Sprint 25: Progressive Schema Token Caching, Persistent Circuit Breaker, Granular Chunk Progress & Single-Pass Replacements

- **Progressive Disclosure Schema Token & String Caching (`services/prompt_service.py`) [ENH-32]**:
  - Implemented thread-safe `_schema_cache` in `PromptService` memoizing formatted tool schemas and token character budgets keyed by category set tuples.
  - Added `clear_schema_cache()` and `get_cached_schema_token_estimate()` reducing JSON serialization overhead to <0.1ms after initial turn.
  - Verified with 25/25 passing unit tests in `tests/test_prompt_service.py` including multi-threaded race condition tests.
- **Persistent AI Provider Circuit Breaker Across Restarts (`ai_base.py`, `services/provider_service.py`) [ENH-33]**:
  - Added atomic state file persistence (`circuit_breaker_state.json`) to `CircuitBreaker` retaining failure trip states and remaining cooldowns across restarts.
  - Expired cooldowns automatically reset to closed state on startup; `reset()` cleanly purges state files.
  - Verified with 9/9 passing unit tests in `tests/test_circuit_breaker.py`.
- **Granular Document Chunk Progress & Intra-Batch Fractional Feedback (`doc_pipeline.py`, `tabs/document_pipeline_tab.py`) [ENH-35]**:
  - Upgraded document pipeline batch indexing to chunk extracted text via `plugins.index_document.chunk_text()` before vault storage.
  - Dispatches live chunk-by-chunk progress events (`Indexing chunk X/Y: file.pdf`) and computes fractional percentage progress across multi-page documents.
  - Updated `DocumentPipelineTabMixin._pipeline_update_progress()` displaying live chunk details in the GUI status header.
  - Verified with 28/28 passing unit tests in `tests/test_doc_pipeline.py`.
- **Single-Pass String and Placeholder Replacements (`prompt_builder.py`, `sub_agents.py`) [ENH-46]**:
  - Added `replace_placeholders(template, mapping)` to `prompt_builder.py` compiling regex patterns for single-pass template placeholder substitutions with longest-prefix precedence.
  - Refactored `sub_agents.OrchestratorAgent.default_is_rejected()` replacing 10 sequential string replacements with pre-compiled `_BENIGN_AUDIT_PATTERN`.
  - Verified with 20/20 passing unit tests in `tests/test_prompt_builder.py` and 54/54 passing unit tests in `tests/test_sub_agents.py`.

---

## [0.37.0] - 2026-11-03 — Sprint 24: Smart Document Chunking, Sensory Handle Pooling, Build Version Info & Audit Sparklines

- **Smart Sentence-Boundary Document Chunking & Batched Embeddings (`plugins/index_document.py`) [ENH-17]**:
  - Implemented `chunk_text()` grouping text along natural paragraph and sentence (`.!?`) boundaries with configurable overlap ratio (default 0.1) and non-mangling word fallback for oversized sentences.
  - Pre-batches embedding extraction using `batch_embedding_size` via `vault.core.get_embeddings_batch`.
  - Replaced broad exceptions with explicit tuple `(OSError, ValueError, TypeError, RuntimeError, KeyError)` per Zero-Trust Invariant 5.
  - Verified with 11/11 passing unit tests in `tests/test_index_document.py`.
- **Reusable Desktop Capture Handle Pooling in Sensory Service (`services/sensory_service.py`) [ENH-21]**:
  - Implemented lazy handle initialization and thread-safe reuse of `mss.MSS` under `self._lock` in `_get_sct()`, eliminating Windows GDI device context churn during high-frequency visual perception.
  - Added deterministic cleanup and reset via `_reset_sct()` on `ScreenShotError`, capture failures, cache clearing, and explicit `close()`.
  - Verified with 7/7 passing unit tests in `tests/test_sensory_service.py`.
- **Windows Executable Version Info & File Metadata in PyInstaller Packaging (`scripts/build_exe.py`) [EXT-34]**:
  - Implemented `create_version_info_file()` generating valid `VSVersionInfo`, `FileVersion`, `ProductVersion`, `CompanyName`, and `LegalCopyright` resources deserializable by PyInstaller.
  - Added `get_project_version()` dynamically extracting the latest release version from `CHANGELOG.md` with fallback to `(0, 37, 0, 0)`.
  - Wired `--version-file` into PyInstaller command invocation producing inspectable Windows executable binaries.
  - Verified with 5/5 passing unit tests in `tests/test_build_exe_metadata.py`.
- **Live Execution Latency Sparklines in Tool Audit Tab (`tabs/tool_audit_tab.py`) [EXT-35]**:
  - Embedded `TelemetrySparklineWidget` into the stats bar of the Tool-Call Audit Trail tab to visualize real-time tool execution latencies.
  - Fed chronological execution durations into the sparkline during audit table refreshes with tooltip status reporting.
  - Verified with 15/15 passing unit tests in `tests/test_tool_audit_tab.py`.

---

## [0.36.0] - 2026-11-01 — Sprint 23: High-DPI Computer Use Scaling, Settings Cache Mutex, Subprocess Sanitization & Search Worker

- **High-DPI Coordinate Scaling for Computer Use (`tabs/computer_use_tab.py`, `computer_use.py`) [ENH-41]**:
  - Implemented `_scale_coords(x, y)` in `tabs/computer_use_tab.py` scaling logical input coordinates by `devicePixelRatio()` with a non-zero guard fallback to 1.0.
  - Added support for `scale: float = 1.0` in `computer_use.click` and `computer_use.move_to` to preserve pixel accuracy across high-DPI Windows displays.
  - Verified with 22/22 passing unit tests in `tests/test_computer_use_tab.py`.
- **Synchronized Settings Cache Invalidation with Mutex (`services/settings_cache_service.py`) [ENH-34]**:
  - Implemented explicit `invalidate(path: Optional[str] = None)` method to atomically purge individual paths or clear the entire cached JSON dictionary.
  - Thread-safe serialization guaranteed under `self._json_cache_lock`.
  - Verified with 25/25 passing unit tests in `tests/test_settings_cache_service.py` including multi-threaded race condition tests.
- **Shell Argument Sanitization in SafeSubprocess (`scripts/safe_subprocess.py`) [ENH-49]**:
  - Added `sanitize_shell_command()` converting list tokens to quoted shell strings via `subprocess.list2cmdline` and stripping control characters when `shell=True`.
  - Hardened execution path in `run_with_limits()` to prevent unintended argument injection or shell splitting vulnerabilities.
  - Verified with 5/5 passing unit tests in `tests/test_safe_subprocess.py`.
- **Global Search Progress Feedback and Async Cancellation (`tabs/global_search.py`) [EXT-24]**:
  - Added indeterminate `QProgressBar` animation in global search header indicating active query status.
  - Implemented `GlobalSearchWorker(QThread)` offloading vault and episodic search from the Qt GUI thread.
  - Added cooperative cancellation on Escape key press and dialog close (`cancel_search()` calling `requestInterruption()`), preventing background search worker leaks.
  - Verified with 43/43 passing unit tests in `tests/test_global_search.py`.

---

## [0.35.0] - 2026-11-01 — Sprint 22: Audio Idle Power, GraphRAG Entity Embeddings, AutoLink Cancellation, Plugin Safety & Session Stability

- **Batch Session Context Querying (`vault/sessions.py`) [ENH-30]**:
  - Refactored `get_session_context(limit)` to query all active sessions' episodic entries using a single parameterized SQL `WHERE session_id IN (...)` statement.
  - Eliminated repetitive per-session database connections and roundtrips ($O(N) \to O(1)$ DB queries), grouping results by `session_id` in-memory.
  - Verified with 31/31 passing tests in `tests/test_session_stats.py` and dedicated unit test `TestSessionContextBatching` in `tests/test_modular_vault.py`.
- **Workflow Execution Checkpointing & Resumption (`workflow_engine.py`) [EXT-26]**:
  - Implemented checkpoint persistence with atomic temp-file replace via `save_workflow_checkpoint()` and `load_workflow_checkpoint()`.
  - Wired `checkpoint_id`, `resume_from_step`, `workflow_path`, and `checkpoint_dir` into `execute_workflow()` and `execute_workflow_async()`.
  - Added high-level `resume(checkpoint_id)` method to `WorkflowEngine` to resume failed/interrupted pipelines without re-running successful prior steps.
  - Added 5 unit tests in `TestWorkflowCheckpointAndResume` in `tests/test_workflow_engine.py`.
- **Regular Expression Filtering in Session Journal Dashboard (`tabs/session_journal_tab.py`) [EXT-31]**:
  - Upgraded search filter in `_sj_refresh()` to compile and evaluate regular expressions (case-insensitive) against event messages and serialized data payloads.
  - Provided graceful fallback to substring search on `re.error` for invalid pattern queries without crashing or degrading UI state.
  - Added unit tests for regex matching, case-insensitivity, and syntax error fallback in `tests/test_session_journal_tab.py`.
- **Dedicated 'DataAnalyst' Sub-Agent Persona (`sub_agents.py`, `prompt_builder.py`) [EXT-33]**:
  - Added `DataAnalyst` persona configuration and prompt specialization to `_PERSONA_PROMPTS` and `PERSONA_CONFIGS` in `sub_agents.py` and `SUB_AGENT_PERSONAS` in `prompt_builder.py`.
  - Implemented `DataAnalystAgent` subclass of `SubAgent` specializing in tabular data inspection, CSV/JSON structures, descriptive statistics, anomaly detection, and data processing code generation.
  - Added unit tests in `tests/test_sub_agents.py`.
- **Memory Links Deletion for Graph Nodes (`vault/graph.py`, `vault/__init__.py`) [EXT-12]**:
  - Implemented `delete_memory_links_for_node(node_id)` to atomically prune inbound and outbound memory links connected to a deleted or merged node.
  - Exported `delete_memory_links_for_node` in `vault/__init__.py`.
- **Specialized Entity Embedding Model Support (`vault/graph.py`, `vault/__init__.py`) [EXT-16]**:
  - Implemented `_get_entity_embedding_model()` and upgraded `compute_entity_embedding()` / `embed_entity` alias to utilize `CONFIG["graphrag_entity_embedding_model"]` when available.
  - Thread-safe lazy loading guarded by `RLock`.
- **Off-Screen Audio Waveform Visualizer Idle Timer Pause (`tabs/audio_waveform.py`) [ENH-42]**:
  - Paused animation timer during `STATE_IDLE` and dynamically started timer only during active recording or playback, eliminating background CPU/GPU raster cycles.
  - Added unit tests in `tests/test_audio_waveform.py`.
- **Cooperative Worker Thread Interruption in Semantic Auto-Linker (`tabs/neural_graph_tab.py`, `auto_linker.py`) [ENH-22]**:
  - Added `check_interrupted` polling callback in `suggest_links()` pairwise loops to abort large graph computation instantly upon user cancellation.
  - Added unit tests in `tests/test_neural_graph.py`.
- **Plugin Dependency Confirmation Warning Dialog (`tabs/plugin_store_tab.py`) [ENH-40]**:
  - Added safety confirmation dialog before disabling plugins that have active dependents via `_ps_get_dependent_plugins()`, preventing broken downstream plugin dependencies.
  - Verified with 20/20 passing tests in `tests/test_plugin_store_tab.py`.
- **Session Log Table Selection Preservation Across Refresh (`tabs/session_log_tab.py`) [ENH-45]**:
  - Tracked and restored active session row selection across UI refreshes and sorting via `_slog_render_data()`, avoiding visual jump and lost selection state.
  - Verified with 13/13 passing tests in `tests/test_session_log_tab.py`.

---

## [0.34.0] - 2026-11-01 — Sprint 21: GraphRAG Reasoning, RRF Search Optimization & Safe Workflow Execution

- **Early Termination & Heap Top-K Extraction in Hybrid RRF Search (`vault/search.py`) [ENH-28]**:
  - Bound semantic vector and FTS5 keyword candidate pools to `candidate_limit` (clamped between `top_k` and 100) before rank calculation.
  - Replaced $O(N \log N)$ sorting of all combined keys with `heapq.nlargest(top_k, ...)` for $O(N \log K)$ performance.
  - Verified with dedicated unit test in `tests/test_sprint13_hybrid_search.py`.
- **Broaden GraphRAG Entity & Triple Extraction Patterns (`vault/graph.py`) [ENH-29]**:
  - Broadened `_SEMANTIC_TRIPLE_PATTERNS` to extract hyphenated and technical identifiers (`GPT-4`, `Claude-3.5`, `PyQt6-WebEngine`, `llama-3.1-8b`) as single first-class nodes.
  - Verified with passing unit tests in `tests/test_neural_graph.py`.
- **GraphRAG Community Detection Clustering & Metadata Persistence (`vault/graph.py`) [EXT-9]**:
  - Wired `CONFIG["graphrag_community_detection"]` in `detect_communities(persist_metadata=True)` and `extract_and_store_graph()`.
  - Persists clustered `community_id` directly to `kg_entities.metadata` JSON payload.
  - Verified with unit tests in `tests/test_neural_graph.py`.
- **GraphRAG Multi-Hop Confidence Propagation & Branch Pruning (`vault/graph.py`) [EXT-10]**:
  - Wired `CONFIG["graphrag_confidence_propagation"]` into `graph_traverse(min_confidence)`.
  - Propagates compound confidence $C_{path} = \prod C_i$ along traversal paths and prunes branches below `min_confidence`.
  - Verified with unit tests in `tests/test_neural_graph.py`.
- **Temporal Knowledge Relationship Decay & Related Node Discovery (`vault/graph.py`, `vault/__init__.py`) [EXT-11]**:
  - Wired `CONFIG["graphrag_relationship_decay_days"]` into `get_entity_relationships()` and `find_related_nodes()`.
  - Attenuates edge confidence exponentially by elapsed calendar days ($\exp(-\Delta t / \tau)$).
  - Exported `find_related_nodes()` in `vault/__init__.py`.
  - Verified with unit tests in `tests/test_neural_graph.py`.
- **Hardened File Writing & Explicit Backup Logging (`plugins/write_file.py`) [EXT-20]**:
  - Added explicit parameter handling for `append: bool = False` and `create_backup: bool = False`.
  - Replaced silent pass in backup copy failure with structured debug logging.
  - Verified with 8 passing unit tests in `tests/test_plugin_execute.py`.
- **Word Document Markdown Table Parsing (`plugins/generate_docx.py`) [EXT-22]**:
  - Converted markdown pipe-delimited tables (`| Header | ... |`) into native Word document tables with bold headers and styled borders.
  - Verified with unit test in `tests/test_plugin_execute.py`.
- **Pre-Compiled Topological Dependency Graph (`workflow_engine.py`) [ENH-25]**:
  - Pre-computed step adjacency and dependency resolution dictionaries in `WorkflowDefinition` for $O(1)$ step lookups.
  - Verified with 32 passing unit tests in `tests/test_workflow_engine.py`.
- **Dynamic Controller Fallback API URL Resolution (`kokertechController.py`) [ENH-27]**:
  - Synchronized fallback URL with `CONFIG["api_port"]` (defaulting to 8080) and `CONFIG["api_url"]` before defaulting to hardcoded port.
  - Verified with 3 unit tests in `tests/test_kokertechController.py`.
- **Telemetry Sparkline Sample Clamping (`tabs/telemetry_sparkline.py`) [ENH-43]**:
  - Sanitized tokens-per-second inputs to clamp negative, NaN, Inf, and non-numeric inputs safely to 0.0.
  - Verified with unit tests in `tests/test_ambient_telemetry.py`.
- **Full-Text Search Self-Healing Startup Rebuild (`vault/search.py`, `app_core.py`) [EXT-14]**:
  - Implemented `init_search()` in `vault.search` wired to `CONFIG["fts_rebuild_on_start"]`.
  - Rebuilds both `core_memories_fts` and `episodic_journal_fts` index tables upon startup or search initialization after crash/corruption, and cleanly resets the flag.
  - Exported `init_search` in `vault/__init__.py`.
  - Verified with 2 unit tests in `tests/test_modular_vault.py`.
- **Web Search Retry & Rate-Limit Resilience (`plugins/search_web.py`) [ENH-44]**:
  - Added bounded retry loop (up to 3 attempts) with backoff and User-Agent rotation for DuckDuckGo HTTP 202/429 rate limits and transient connection drops.
  - Verified with 2 unit tests in `tests/test_plugin_execute.py`.

---

## [0.33.0] - 2026-11-01 — Sprint 20: Plugin Safety, Soft Delete & Search Analytics

- **Soft Delete and Trash Quarantine in File Deletion (`plugins/delete_file.py`) [ENH-12]**:
  - Implemented soft deletion by default (`soft_delete=True`, `permanent=False`), attempting to recycle files via `send2trash` or staging them into `.trash/` timestamped quarantine inside the workspace.
  - Supports `permanent=True` / `soft_delete=False` for unrecoverable `os.remove` and `shutil.rmtree` operations.
  - Verified with 4 unit tests in `tests/test_plugin_delete_file.py`.
- **Search Analytics & Query Latency Telemetry (`vault/search.py`) [EXT-15]**:
  - Wired `CONFIG["search_analytics_enabled"]` into `vault.search.semantic_search()`.
  - Automatically records search query text, hit count, and round-trip execution latency in milliseconds to SQLite `search_log` table.
  - Exported `log_search_query()` helper in `vault.search`.
  - Verified with 3 unit tests in `tests/test_search_analytics.py`.
- **Persona Preset Type Guards and Corrupted Configuration Defense (`tabs/settings_tab.py`) [ENH-24]**:
  - Added robust type guards around `CONFIG["saved_personas"]` on startup, selection, and mutation.
  - Defends against non-list structures or malformed items in `app_settings.json` causing SettingsTab initialization failure.
  - Preserves all 14 canonical `_create_*_group` methods.
- **Screen Capture Monitor Index Validation & Explicit Exception Tuples (`plugins/capture_screen.py`) [ENH-11]**:
  - Sanitizes `monitor` input to positive integer >= 1, falling back safely to primary monitor (1) on non-digit or negative input.
  - Replaced bare `except Exception:` handlers with explicit exception tuples.
  - Verified with dedicated unit test in `tests/test_plugin_execute.py`.
- **Markdown Headings and Bullet Lists Parsing in Word Document Generator (`plugins/generate_docx.py`) [ENH-16]**:
  - Parses markdown heading levels (`# `, `## `, `### `) into `doc.add_heading(text, level=N)`.
  - Parses markdown list items (`- `, `* `, `• `) into `doc.add_paragraph(text, style='List Bullet')`.
  - Verified with formatting unit test in `tests/test_plugin_execute.py`.
- **HTML Export Tag Escaping & Message Metadata (`tabs/chat_history_tab.py`) [ENH-23]**:
  - Escaped user and assistant messages in `_export_as_html()` and rendered category/tag metadata badges (`tags_str`) across both episodic and message items.
  - Verified with 19 passing unit tests in `tests/test_chat_history_tab.py`.
- **Strict 5-Field Cron Syntax Validation (`tabs/scheduled_actions_tab.py`) [ENH-37]**:
  - Enforced `strict=True` in `zip(field_specs, fields)` during cron expression validation to prevent mismatched field counts.
  - Verified with unit tests in `tests/test_scheduled_actions_tab.py`.
- **In-Memory Configuration & Exception Hardening in Research Topic Plugin (`plugins/research_topic.py`) [ENH-18]**:
  - Replaced unbuffered disk reads from `app_settings.json` with canonical `CONFIG.get("model_name")` in-memory lookup.
  - Replaced bare `except Exception:` handlers with explicit exception tuples `(requests.RequestException, OSError, ValueError, RuntimeError)` and `(RuntimeError, OSError, ValueError, KeyError, TypeError)`.
  - Verified with unit test in `tests/test_plugin_execute.py`.

---

## [0.32.0] - 2026-11-01 — Sprint 19: Hardware Probe Unification, Batch Embeddings & Theme Portability

- **Hardware Probe Unification (`tabs/health_tab.py`, `utils/gpu.py`) [ENH-4]**:
  - Refactored `HealthTabMixin._get_vram()` to delegate to the canonical `utils.gpu.get_gpu_memory()` probe, eliminating redundant and duplicate `nvidia-smi` subprocess invocations.
  - Gracefully falls back to GPUtil and returns `(0, 0)` when no dedicated GPU is available.
  - Verified with updated unit tests in `tests/test_health_tab.py`.
- **Startup Discovery Probe Scheduling (`app_core.py`) [EXT-13]**:
  - Wired `discovery_probe_on_startup` configuration setting in `KokertechDashboard._deferred_init_dashboard()`.
  - Dispatches non-blocking model endpoint discovery probe thread after the Qt event loop starts when setting is enabled.
  - Verified with dedicated unit tests in `tests/test_app_core.py`.
- **Batch Embeddings Support (`vault/core.py`, `plugins/index_document.py`) [EXT-5]**:
  - Implemented `get_embeddings_batch(texts, batch_size)` with LRU cache integration and batch chunking driven by `CONFIG["batch_embedding_size"]` (clamped 1..512).
  - Integrated into `plugins/index_document.py` to pre-compute document chunk embeddings in batches rather than sequential one-by-one model encode calls.
  - Verified with dedicated unit tests in `tests/test_vault_core.py`.
- **GraphRAG Cascade Cleanup on Node Deletion (`vault/core.py`, `vault/graph.py`, `memory_vault.py`) [EXT-12]**:
  - Implemented `delete_node(node_id, cascade=None)` in `vault/graph.py` and exported in `vault/__init__.py`.
  - Wired cascade deletion of associated `memory_links` and `kg_relationships` on core memory deletion when `graphrag_cascade_cleanup` is enabled.
  - Maintained 100% line count neutrality in frozen legacy `memory_vault.py` (3,852 lines).
  - Verified with unit tests in `tests/test_vault_core.py` and `tests/test_neural_graph.py`.
- **Custom Theme JSON Import and Export (`tabs/theme_builder_tab.py`) [EXT-29]**:
  - Added "📤 Export Theme..." and "📥 Import Theme..." buttons and action dialogs to Custom Theme Builder tab.
  - Implemented `export_theme_to_file()` and `import_theme_from_file()` with support for both structured and flat theme schemas and full 7-slot hex validation.
  - Headless-tolerant helpers with automatic preset refresh and persistence to disk.
  - Verified with 21 unit tests in `tests/test_theme_builder_tab.py`.
- **Global Search Return-Key Immediate Trigger and Keystroke Debounce (`tabs/global_search.py`) [ENH-36]**:
  - Optimized keystroke debounce timer to 250ms and wired `returnPressed` on search input to immediately bypass debounce delay and execute search.
  - Verified with dedicated unit tests in `tests/test_global_search.py`.

---

## [0.31.0] - 2026-11-01 — Sprint 18: Reliability & Audio/Scheduling Power Tools

- **Scheduled Actions 'Run Now' Button (`tabs/scheduled_actions_tab.py`) [EXT-30]**:
  - Added `▶ Run Now` immediate execution button allowing out-of-band execution of any selected scheduled task without waiting for periodic timer ticks.
  - Spawns background worker thread, executes action through plugin registry, updates database last_run/next_run/run_count/last_result, and flushes UI status on Qt main thread.
  - Verified with 4 dedicated unit tests in `tests/test_scheduled_actions_tab.py`.
- **Asynchronous Windows SAPI Speech Fallback (`acoustic_pipeline.py`) [ENH-1]**:
  - Dispatches Windows SAPI TTS fallback to background daemon worker thread to prevent freezing the caller or PyQt6 GUI thread when Piper TTS voice models are missing or offline.
  - Preserves thread-safe COM lifecycle initialization and uninitialization with MTA/RPC_E_CHANGED_MODE tolerance.
  - Verified with dedicated non-blocking test in `tests/test_acoustic_pipeline.py`.
- **Atomic File Checkpoint Restores in CLI Coding Agent (`cli/agent.py`) [ENH-7]**:
  - Upgraded `undo()` and `redo()` checkpoint operations to stage restored content to a PID-namespaced `.tmp` file before performing atomic `os.replace`.
  - Protects against power interruption or SIGKILL leaving source files truncated to 0 bytes during rollback.
  - Verified with dedicated atomic staging unit test in `tests/test_cli_agent.py`.
- **Responsive Cooperative Cancellation in AI Retry Sleep (`ai_base.py`) [ENH-26]**:
  - Replaced blocking `time.sleep` in `retry_with_backoff()` with cooperative `cancel_event.wait(delay / 1000.0)`.
  - Immediately breaks backoff sleep in <50ms when cancellation is requested, avoiding multi-second delays on user cancel.
  - Verified with dedicated cancellation interrupt test in `tests/test_ai_base.py`.
- **Hyphenated and Alphanumeric Entity Extraction in GraphRAG (`vault/graph.py`, `memory_vault.py`) [ENH-29]**:
  - Broadened `_ENTITY_PATTERNS` and `_RELATIONSHIP_PATTERNS` to extract hyphenated and technical identifiers (e.g. `Claude-3.5-Sonnet`, `GPT-4`, `PyQt6-WebEngine`, `fastapi-users`).
  - Preserved 100% line count neutrality in legacy `memory_vault.py` (3,852 lines).
  - Verified with dedicated unit tests in `tests/test_neural_graph.py`.
- **Shared Connection Pool Reuse in Auto-Linker (`auto_linker.py`) [ENH-8]**:
  - Replaced ad-hoc `sqlite3.connect` with canonical thread-pooled `vault.db.get_conn()`, eliminating connection thrashing and manual lock tracking.
  - Verified with dedicated connection pool return unit test in `tests/test_auto_linker.py`.
- **Structured Error Logging in Async SubAgent Callbacks (`sub_agents.py`) [ENH-10]**:
  - Replaced silent `except Exception: pass` in `execute_async()` with structured `logger.warning` with stack trace.
  - Verified with dedicated unit test in `tests/test_sub_agents.py`.
- **Dynamic Context Sizing based on VRAM Headroom (`ai_base.py`) [EXT-8]**:
  - Automatically scales model context window between 2048 and 32768 tokens proportional to free VRAM headroom when `llm_n_ctx_auto` is enabled.
  - Verified with dynamic scaling unit tests in `tests/test_ai_base.py`.
- **Speculative Prompt Lookup Decoding (`ai_base.py`) [EXT-4]**:
  - Wired `LlamaPromptLookupDraftModel` / `LlamaPromptLookupDecoding` draft model into `LocalLLMProvider._load_model()` when `llm_prompt_lookup_decoding` is active.
  - Verified with draft kwargs unit test in `tests/test_ai_base.py`.
- **Background Model Pre-warming on Boot (`app_lifecycle.py`) [EXT-7]**:
  - Dispatches background daemon pre-warming thread during application startup when `model_prewarm_enabled` is active, executing a 1-token warm-up benchmark without delaying UI readiness.
  - Verified with dedicated background pre-warm unit test in `tests/test_app_lifecycle.py`.
- **Token Streaming Micro-Batching with Punctuation Flush (`ai_base.py`) [EXT-17]**:
  - Implemented token streaming micro-batching (`stream_buffer_size`) with immediate punctuation and code-block flush triggers.
  - Verified with micro-batching unit tests in `tests/test_ai_base.py`.
- **Pre-compiled Code Fence Regex & Live Unclosed Streaming Block Rendering (`tabs/canvas_renderer.py`) [ENH-5]**:
  - Hoisted code fence regexes to module constants `_FENCE_PATTERN` and `_UNCLOSED_FENCE_PATTERN`.
  - Formats in-progress unclosed code blocks into structured interactive containers with streaming badge during active generation, eliminating raw text flickering.
  - Verified with dedicated unclosed code block streaming tests in `tests/test_canvas_renderer.py`.

---

## [0.30.0] - 2026-11-01 — Sprint 16: Performance & High Priority Enhancements

- **Consolidated Background Git Status Polling (`git_tracker.py`) [ENH-2]**:
  - Replaced 3 sequential subprocess spawns (`git rev-parse`, `git rev-list`, `git status`) with a single `git status -b --porcelain=v2` invocation.
  - Reduces background polling process spawns by ~66% and eliminates 200–400ms of CPU overhead per poll interval on Windows.
  - Verified with 21 unit tests in `tests/test_git_tracker.py`.
- **Docker Availability Probe 30s TTL Caching (`docker_sandbox.py`) [ENH-3]**:
  - Added thread-safe 30-second TTL cache to `is_docker_available(force_refresh=False)`.
  - Eliminates repeated 2–3s socket timeout pauses when Docker Desktop is offline on Windows.
  - Added `_reset_docker_cache()` and test autouse fixture for clean test isolation.
  - Verified with 49 unit tests in `tests/test_docker_sandbox.py`.
- **True LRU Vector Embedding Cache (`vault/core.py`, `memory_vault.py`) [ENH-9]**:
  - Upgraded `_embedding_cache` to `collections.OrderedDict` with `move_to_end()` on cache hit and `popitem(last=False)` on capacity eviction.
  - Ensures accessed embeddings survive eviction past original insertion order during long conversational sessions.
  - Verified with dedicated LRU eviction tests in `tests/test_vault_core.py` and full suite in `tests/test_memory_vault.py`.
- **CodeIntelligence ripgrep Full-Line Consistency (`services/code_intelligence.py`) [ENH-6]**:
  - Ripgrep search extracts complete line text (`data['lines']['text']`) instead of isolated token match, falling back to regex match.
  - Aligns ripgrep results format with native Python regex fallback, providing complete variable and syntax context to agents.
  - Verified with 48 unit tests in `tests/test_code_intelligence.py`.
- **Context-Window Limit Cap & Dirs-First Sorting on `list_files` Plugin (`plugins/list_files.py`) [ENH-14]**:
  - Added safety limit cap (min 1, max 500, default 100) and offset pagination with clean continuation message `[... N more items truncated. Use limit=... or offset=... to view more]`.
  - Added deterministic alphabetical sorting with `dirs_first` option.
  - Verified with dedicated unit tests in `tests/test_list_files.py` and `tests/test_plugin_execute.py`.

---

## [0.29.0] - 2026-11-01 — Sprint 17: Core Plugin Tooling & Canvas Mermaid Export

- **Write File Append Mode & Auto-Backup (`plugins/write_file.py`) [EXT-20]**:
  - Added support for `"mode": "append"` allowing coding agents to append logs, entries, or code blocks without re-writing entire multi-megabyte files.
  - Added automatic `.bak` backup file creation when overwriting existing files, preventing accidental data loss during multi-turn refactors.
  - Verified with 2 dedicated unit tests in `tests/test_plugin_execute.py`.
- **List Files Glob Pattern Matching & Pagination (`plugins/list_files.py`) [EXT-21, ENH-14]**:
  - Added `pattern` glob filtering (`fnmatch`) to discover specific file types (e.g. `*.py`, `*.json`) across large workspace directories.
  - Added `limit` and `offset` pagination to bound output size and prevent context window exhaustion.
  - Fixed unhandled bare exception to explicit error tuple.
  - Verified with 2 dedicated unit tests in `tests/test_plugin_execute.py`.
- **Rename File Collision Guard & Overwrite Option (`plugins/rename_file.py`) [ENH-13]**:
  - Added target collision check rejecting destination overwrites unless `"overwrite": true` is explicitly provided.
  - Uses atomic `os.replace` when overwrite is enabled to ensure cross-platform safety on Windows.
  - Verified with 2 collision and overwrite unit tests in `tests/test_plugin_execute.py`.
- **Web Search Configurable Max Results (`plugins/search_web.py`) [EXT-23]**:
  - Added `max_results` parameter (clamped 1..20, default 3) for controlling DuckDuckGo search result volume.
  - Enhanced snippet and title extraction with graceful fallback for headless environments.
  - Verified with unit test in `tests/test_plugin_execute.py`.
- **Canvas Mermaid Diagram Export (`tabs/canvas_renderer.py`, `app_ui.py`) [EXT-25]**:
  - Rendered `📊 Export Diagram` action link for `mermaid` language code blocks.
  - Wired `kokertech-export-mermaid://` link handler in `app_ui.py` to copy diagram source code to clipboard and persist to `workspace/mermaid_<block_id>.mmd`.
  - Verified with dedicated unit test in `tests/test_canvas_renderer.py`.

---

## [0.28.0] - 2026-11-01 — Sprint 16: CLI Power Tools (Python Framework Detection, MCP Suite & Benchmark Probe)

- **Python Framework Detection in CLI Project Context (`cli/project_context.py`) [EXT-3]**:
  - Expanded `detect(root_path)` to inspect Python dependency manifests (`requirements.txt`, `pyproject.toml`, `Pipfile`, and `setup.py`).
  - Automatically identifies key frameworks (`fastapi`, `flask`, `django`, `pyqt6`, `pyside6`, `streamlit`, and `pytorch`) and maps them into the immutable `ProjectContext.frameworks` set.
  - Tolerates syntax quirks and unreadable manifests with zero-trust graceful fallbacks.
  - Verified with 5 dedicated unit tests in `tests/test_project_context.py`.
- **MCP CLI Command Suite (`cli/commands.py`) [EXT-1]**:
  - Added `@register("/mcp")` handling subcommands `list`, `tools [server]`, `call <server> <tool> [json_args]`, and `discover`.
  - Directly interfaces with `mcp_client.py:get_mcp_client()` for live server status, tool inspection, manual invocation, and dynamic registry re-synchronization.
  - Verified with 5 comprehensive dispatch tests in `tests/test_cli_commands.py`.
- **Model & Embedding Benchmark Probe (`cli/commands.py`) [EXT-2]**:
  - Added `@register("/benchmark")` measuring prompt generation throughput (tokens/second) and vector embedding latency.
  - Supports configurable `--tokens <N>` (clamped between 1 and 128) and `--embed` flags.
  - Displays formatted latency and generation rate statistics with graceful offline/mock fallback.
  - Verified with unit test in `tests/test_cli_commands.py`.

---

## [0.27.0] - 2026-11-01 — Sprint 15: Web Dashboard Interactive Graph, Streaming Thinking Cards & Shortlist Improvements

- **Line Slicing in Read File Plugin (`plugins/read_file.py`) [ENH-15]**:
  - Added optional `start_line` and `end_line` parameters to `READ_FILE` action.
  - Efficiently streams line windows with line-number formatting without loading entire multi-megabyte files into memory.
  - Verified with 4 new dedicated tests in `tests/test_read_file_slicing.py` and 5 existing tests in `tests/test_plugin_execute.py`.
- **Vault WAL Checkpoint on Pool Teardown (`vault/db.py`) [EXT-6]**:
  - Wired `vault_wal_checkpoint_on_close` setting into `vault/db.py:_clear_connection_pool()`.
  - Automatically executes `PRAGMA wal_checkpoint(TRUNCATE)` on application shutdown, eliminating lingering `-wal` and `-shm` handles and Windows file locking.
  - Verified with all connection pool tests in `tests/test_vault_connection_pool.py`.
- **Vault Maintenance CLI Quick Check (`scripts/vault_maintenance.py`) [EXT-18]**:
  - Added non-blocking `--quick-check` flag to `scripts/vault_maintenance.py` executing `PRAGMA quick_check;`.
  - Enables instant health verification in CI/CD pre-flight pipelines without locking the database for full VACUUM.
  - Verified with unit test in `tests/test_vault_maintenance_quick_check.py`.
- **FastAPI Architecture V2 Webhook Registration (`plugins/webhook.py`, `kokerpro_fastapi.py`) [EXT-19, REW-2]**:
  - Implemented `register_fastapi(app)` creating dynamic `/webhook/<cmd>` POST routes with case-insensitive routing for enabled plugins.
  - Wired webhook router into `kokerpro_fastapi.py:create_app()`.
  - Verified with 3 tests in `tests/test_fastapi_webhooks.py`.
- **Interactive Force-Directed Knowledge Graph Visualizer (`static/vendor/graph_visualizer.js`, `kokerpro_fastapi.py`)**:
  - Implemented 100% offline, zero-dependency HTML5 Canvas force-directed graph simulation with Coulomb repulsion, Hooke spring attraction, velocity damping, pan/zoom, and node dragging.
  - Added desktop-aligned node type color coding (`#10B981` concept, `#6366F1` system, `#EC4899` entity, `#F59E0B` episodic), floating type filter pills, and a real-time node inspector sidebar.
  - Verified with 6 unit and integration tests in `tests/test_sprint15_web_dashboard.py`.
- **Real-Time Collapsible Reasoning Cards & Clipboard Copy (`kokerpro_fastapi.py`)**:
  - Upgraded SSE streaming chat parser to dynamically extract `<think>` reasoning traces into collapsible amber/indigo accordions with live thinking status badges.
  - Automatically collapses reasoning traces when final response tokens start streaming, matching desktop `CanvasRenderer` ergonomics.
  - Added 1-click clipboard copy buttons to assistant responses.

---

## [0.26.0] - 2026-10-31 — Sprints 13–14: Security Hardening, Pool Migration, UX Extensions & Universal Audit

- **Sprint 13: Security & Pool Hardening (`conductor/archive/sprint_13_security_and_pool_hardening_20261030/`)**:
  - `F-1` MCP Host & Origin Validation: Enforced strict loopback binding checks, DNS-rebinding protection, cross-origin header validation, and bearer API key enforcement in `mcp_server.py`.
  - `F-2` ToolUseAgent Destructive Action Alignment: Synchronized destructive action classifications and system prompt safety barriers in `services/tool_use_agent.py`.
  - `F-3` CLI Workspace Containment: Enforced path containment guards (`is_within_workspace`) on `/export`, `/save`, and `/load` in `cli/commands.py` to prevent directory traversal.
  - `F-4` SQLite Pool Migration: Eliminated non-deterministic `closing()` connections in `auto_linker.py` and `tabs/neural_graph_tab.py` in favor of pooled `with get_conn()`.
  - `F-5` DockerSandbox Isolation: Routed `plugins/execute_script.py` through `ToolExecutionService` respecting `sandbox_prefer_docker` and scrubbed secrets from local execution environments.
  - `F-6` Document Extraction File & Row Caps: Enforced 50 MB file size caps and pagination limits on `plugins/read_pdf.py` and `plugins/read_excel.py`.
- **Sprint 14: UX & CLI Graph Extensions (`conductor/archive/sprint_14_ux_and_cli_graph_extensions_20261030/`)**:
  - `F-7` Spotlight Omnibar Escape Dismissal: Configured `Escape` key in command palette mode (`>`) to dismiss the popup while preserving input state in `tabs/mini_hud.py`.
  - `F-8` CanvasRenderer Block Memoization: Added hash-based memoization for completed `<think>` and code blocks in `tabs/canvas_renderer.py` to eliminate redundant re-rendering during SSE streaming.
  - `F-9` CLI `/graph` Explorer: Added terminal command for querying knowledge graph entities, relations, and topological summary statistics in `cli/commands.py`.
- **Universal Codebase Audit & Hardening (Waves 1–5, Findings F1–F19)**:
  - SSRF/Redirect Protection: Blocked private, loopback, mapped IPv6, and numeric IPv4 URLs, validating all HTTP 30x redirect hops in `plugins/fetch_web.py` (`F1`).
  - Context & History Normalization: Protected against prompt truncation in `services/prompt_service.py` (`F2`), normalized leading assistant messages and turn alternation in `kokertechController.py`, `ai_base.py`, and `prompt_builder.py` (`F3`, `F19`).
  - Concurrency & Thread Isolation: Replaced shared thread handles with isolated timeout contexts in `workflow_engine.py` (`F4`), and stabilized `KeepaliveContext` teardown in `app_lifecycle.py` (`F14`).
  - AST Screening Precision: Confined unqualified destructive method screening to `rmtree` and `rmdir` in `services/tool_execution_service.py` (`F17`), avoiding false positives on `list.remove` and `platform.system`.
  - SAPI COM Safety: Handled `pythoncom.com_error` and balanced thread COM initialization flags in `acoustic_pipeline.py` (`F18`).
  - Offline V2 Dashboard: Bundled local vendor assets (`htmx.min.js`, `alpine.min.js`, `tailwind.min.js`) in `static/vendor/` and eliminated double-submissions in `kokerpro_fastapi.py` (`F13`).
- **Empirical Verification**:
  - Full chunked test suite: **4,558 passed, 0 failed, 77 skipped** across all 14 chunks (`scripts/run_parallel_chunked.py`).
  - Pre-flight quality gates: **12/12 PASSED** (`scripts/run_all_gates.py`).
  - All 19 audit findings verified with regression guards in [REVIEW_KokertechAI_DIFF_20261029.md](file:///C:/Users/JDK%20Builders/.gemini/antigravity/brain/073ba429-276e-4a13-af4b-d9a356fe4d5b/REVIEW_KokertechAI_DIFF_20261029.md).

---

## [0.25.0] - 2026-10-25 — Sprints 9–12: Zero-Trust Defense, Storage Unification, Spatial Ergonomics & Autonomous Workflows

- **Sprint 12: Tooling, Autonomous Workflows & Developer Infrastructure (`conductor/archive/sprint_12_tooling_workflows_and_infrastructure_20261018/`)**:
  - Implemented per-step execution timeouts via `_run_single_step_timed` in `workflow_engine.py` using bounded thread executors.
  - Conformed MCP client tool parameter unpacking to official JSON-RPC schemas in `mcp_client.py` and added standalone CLI entrypoint in `mcp_server.py`.
  - Added OS pipe draining (`proc.communicate`) before process tree termination in `scripts/safe_subprocess.py` to prevent child process deadlocks.
  - Fixed reversed log slice in `plugin_registry.py` for correct reverse-chronological order.
  - Added `CanvasBlockType.OUTPUT` live streaming card with duration badges and copy links in `tabs/canvas_renderer.py`.
- **Sprint 11: Spatial GUI Decoupling & Ergonomics Hardening (`conductor/archive/sprint_11_spatial_gui_decoupling_and_ergonomics_20261018/`)**:
  - Offloaded synchronous `nvidia-smi` subprocesses and `VisionAnalyzer.analyze()` calls from the GUI event loop to background workers.
  - Injected agent persona contracts into single-model chat in `kokertechController.py`.
  - Added confirmation dialogs to destructive UI actions in `tabs/chat_history_tab.py` and `tabs/memory_browser_tab.py`.
  - Decoupled Git commit message text changes from diff viewing in `tabs/git_tracker_tab.py` and added batch cancellation tokens in `tabs/document_pipeline_tab.py`.
- **Sprint 10: Storage Architecture Unification & Dual-Vault Facade (`conductor/archive/sprint_10_storage_architecture_unification_20261018/`)**:
  - Replaced all 58 connection-destroying `with closing(_get_conn())` instances in `memory_vault.py` with pooled `with get_conn()`.
  - Unified `_connection_pool` and `_pool_lock` directly with `vault.db`, and `_vector_matrix_cache` with `vault.core`.
  - Upgraded `_clear_connection_pool()` in `memory_vault.py` to close handles across all threads via `vault.db._clear_connection_pool()`, satisfying SQLite Invariant 2.
  - Fixed `get_session_context` loop unindent in `vault/sessions.py` and `time_decay_rerank` timestamp parsing in `vault/search.py`.
  - Maintained 100% line-count neutrality in `memory_vault.py` (3,846 lines; net 0 line drift).
- **Sprint 9: Zero-Trust Runtime Defense & Invariant Hardening (`conductor/archive/sprint_9_zero_trust_runtime_defense_20261018/`)**:
  - Disconnected duplicate stream signal registrations in `app_lifecycle.py`.
  - Scoped Neural Graph type checkboxes strictly to local container in `tabs/neural_graph_tab.py`.
  - Added reject filters for provider error strings and offline responses in `sub_agents.py:default_is_rejected()`.
  - Enforced workspace root deletion and renaming protection in `plugins/delete_file.py` and `plugins/rename_file.py`.
  - Hardened default-deny test vault isolation in `conftest.py`.
- **Empirical Verification**:
  - All 14 chunked pytest suites passed cleanly (**4,460 passed, 0 failed, 80 skipped, 0 errors**).
  - All 12 tab test suites passed offscreen regression sweep (**12 PASS, 0 FAIL, 0 ERROR, 0 TIMEOUT**).
  - All 12 pre-flight quality gates passed in 22.59s.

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
