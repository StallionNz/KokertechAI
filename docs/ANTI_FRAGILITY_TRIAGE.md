# Anti-Fragility Orphan Triage

Per-row verdicts for every id in `scripts/anti_fragility_baseline.json`.
Contract: `KNOWLEDGE.md` §12 (Testing Patterns) — "Enforcement and the baseline
ratchet". A REGRESSION GUARD is an orphan when no ANTI-FRAGILITY doc cross-links
it by test name. A cross-link is only legitimate when the consumer's setup (or
the meaning of its assertions) actually depends on the guard's invariant; a link
added just to empty the baseline is documentation fiction.

Status after this triage: **35 accepted, 5 linked**.

| Guard | Verdict | Evidence / reason |
| --- | --- | --- |
| `tests/test_app_core.py::test_fatal_exception_handler_logs_to_crash_log` | keep | The module's AF docs cover discovery-probe dispatch; nothing raises during their startup, so the crash-log path is never on an AF test's path. |
| `tests/test_app_core.py::test_run_onboarding_exception_logs_warning` | keep | Same module; no AF or test exercises the onboarding exception branch. |
| `tests/test_assert_no_corrupted_files.py::test_baseline_match_returns_ok` | keep | The cascade AF docs synthesize gate stdout instead of invoking the producer, so none depends on the OK path of `validate_quarantine_baseline`. |
| `tests/test_assert_singleton_reset_pattern.py::test_flags_singleton_in_root_tabs_plugins_vault_without_reset_helper` | keep | Repo-wide static gate over other modules; no per-test AF setup can depend on being flagged. |
| `tests/test_cascade_summary.py::test_classify_detection_order_corrupt_preempts_off_byone` | keep | Each AF marker test feeds exactly one marker, so detection ordering is not load-bearing for them. |
| `tests/test_cascade_summary.py::test_read_excerpt_SETUP_falls_through_to_generic_first_line` | keep | No AF assertion reads the excerpt text. |
| `tests/test_check_knowledge_anchors.py::test_gate_ignores_anchors_in_code_spans` | keep | Documentation gate; no runtime path that an AF test consumes. |
| `tests/test_code_intelligence.py::test_read_file_full_read_enforces_byte_cap` | keep | The oversized-read AF in `test_read_file_slicing.py` guards `plugins/read_file.py`, a separate implementation with its own `MAX_FULL_READ_BYTES`. |
| `tests/test_code_intelligence.py::test_read_file_line_slice_streams_past_byte_cap` | keep | Same cross-module distinction; the slicing tests there are untagged and target `plugins/read_file.py`. |
| `tests/test_code_intelligence.py::test_edit_file_success_emits_edit_file_AND_write_file_audit_entries` | keep | The audit AF docs drive `write_file` / `git_commit` directly and never call `edit_file`. |
| `tests/test_conn_pool_path_guard.py::test_get_conn_discards_stale_pooled_conn` | **linked** | `tests/test_auto_linker.py::test_get_conn_respects_memory_vault_db_path` switches `DB_PATH` under isolation and asserts a fresh connect; a stale pooled handle would break it. |
| `tests/test_context_service.py::test_fetch_components_injected_fns_return_all_5_keys` | keep | No AF doc consumes `fetch_components`; the controller facade that reads the 5-key shape has no AF docs. |
| `tests/test_desire_engine.py::test_desire_suggestions_plain_text_bullets_regression` | keep | No AF doc in the suite touches `desire_engine`. |
| `tests/test_docker_sandbox.py::test_fail_closed_by_default_when_docker_unavailable` | keep | The badge AF docs construct `ExecutionResult` directly, bypassing `execute_code`. |
| `tests/test_fastapi_templates.py::test_dashboard_template_wcag_and_safe_model_attribute` | keep | The dashboard AF asserts Alpine wiring; it does not depend on `data-model-name` or the WCAG classes. |
| `tests/test_fastapi_templates.py::test_graph_viewer_template_wcag_auth_export_and_error_banner` | keep | The alert-banner AF owns the HTMX partial, not `graph_viewer.html`. |
| `tests/test_fastapi_templates.py::test_graph_visualizer_and_repo_map_accessibility_and_lifecycle` | keep | AF docs only assert that `graph_visualizer.js` is included, not its lifecycle/cleanup. |
| `tests/test_gpu.py::test_ttl_cache_coalesces_gpu_memory_and_vram_usage` | keep | The cache-bypass AF patches `subprocess` directly; the health-tab AF patches `get_gpu_memory`. Neither depends on coalescing. |
| `tests/test_hive_orchestration.py::test_should_not_route_normal_query` | keep | `test_controller_bypasses_hive_for_standard_input` mocks `should_route_to_hive`, so it does not rely on the real routing gate. |
| `tests/test_hive_orchestration.py::test_hive_execution_mode2_revision_loop` | keep | No AF doc drives `execute_hive_flow`'s Mode 2 loop. |
| `tests/test_hive_orchestration.py::test_hive_execution_mode2_deadlock_guard` | keep | Same; no AF consumes the deadlock branch. |
| `tests/test_kokerpro_fastapi.py::test_destructive_bridge_actions_blocked_from_auto_execution` | keep | The Flask chat AF names the Flask destructive guard; no AF consumes the FastAPI bridge block. |
| `tests/test_mini_hud.py::test_direct_ai_worker_chat_completion_regression` | keep | The HUD AF docs cover `PluginWorker` and `SearchWorker`, not `DirectAIWorker`. |
| `tests/test_project_context.py::test_wrong_shape_dependencies_does_not_crash` | keep | No AF doc touches `project_context.detect`. |
| `tests/test_prompt_pipeline.py::test_persona_filter_uses_resolve_bundled_dir_when_no_workspace` | keep | The contract-injection AF resolves `CONFIG["active_agent"]`; it does not exercise the bundled-dir fallback. |
| `tests/test_prompt_pipeline.py::test_strip_thinking_blocks_supports_thinking_tag_and_case_insensitive` | keep | No AF doc relies on think-block stripping. |
| `tests/test_run_pre_flight.py::test_json_mode_with_stubbed_failure_includes_failed_gate_status` | keep | No AF doc in the module; the JSON-mode contract has no behavioral consumer. |
| `tests/test_sensory_mesh.py::test_should_detect_target_monitors` | **linked** | `tests/test_user_experience_simulation.py::test_ux_see_monitor_targeting_simulation` asserts the `full screen` / `primary monitor` synonyms route to `full` / `primary`. |
| `tests/test_sensory_mesh.py::test_should_route_targeted_monitor` | **linked** | Same UX test parses `<<SEE:monitor(2): …>>` into target `monitor:2` and the clean goal text. |
| `tests/test_sensory_mesh.py::test_capture_framebuffer_synthetic_fallback` | keep | The downsampling AF patches `ImageGrab.grab` to succeed, so the synthetic fallback is never on its path. |
| `tests/test_sensory_mesh.py::test_frame_hashing_and_diffing` | keep | No AF assertion reads the frame hash or the diff cache. |
| `tests/test_sensory_mesh.py::test_capture_framebuffer_targeted_monitor` | **linked** | Same UX test captures target `monitor:2` and asserts `mss` grabs `monitors[2]`, not `monitors[0]`. |
| `tests/test_sensory_mesh.py::test_controller_process_input_injects_sensory` | keep | No AF or UX test drives controller-side sensory injection end to end. |
| `tests/test_services.py::test_register_canonical_services_restores_after_full_wipe` | **linked** | `tests/test_call_chain_e2e.py::test_full_call_chain_structured_mode` builds a `KokertechController()` in `setUp`; that construction fails without the canonical factories this guard pins. Link added in the AF doc. |
| `tests/test_sprint13_writer.py::test_entity_embedding_update_preserves_prior_when_flag_disabled` | keep | No AF doc covers `store_entity` embedding preservation. |
| `tests/test_tls_guard.py::test_conftest_reserves_pyarrow_tls_slots_at_import` | keep | Process-global conftest ordering; it has no per-test consumer whose setup can own it. |
| `tests/test_tool_execution_service.py::test_execute_python_script_blocks_untrusted_docker_image` | keep | The script AF docs own the screener allow-list and AST bypass; policy on Docker image trust is separate. |
| `tests/test_tool_use_agent.py::test_openai_tool_schemas_not_double_converted` | keep | No AF doc consumes `registry.get_tools_for_llm()`. |
| `tests/test_tool_use_agent.py::test_webhook_mcp_connect_and_nested_payload_destructive_guard` | keep | Destructive AF docs cover `DELETE_FILE` confirmation and recursive `WEBHOOK`, not nested-payload classification. |
| `tests/test_ui_components.py::test_dblclick_callback_clearing_scene_does_not_crash` | keep | No AF test exercises the cluster double-click path. |

## Second pass (2026-11-28)

Every `keep` verdict was re-derived from the guard and the AF doc bodies rather
than inherited from the first pass. The rows re-opened because a consumer looked
plausible, and the outcome:

| Guard | Challenged with | Outcome |
| --- | --- | --- |
| `test_conn_pool_path_guard.py::test_get_conn_discards_stale_pooled_conn` | `test_auto_linker.py::test_get_conn_respects_memory_vault_db_path` moves `DB_PATH` and expects a fresh connect | **linked** — a stale pooled handle fails the assertion |
| `test_prompt_pipeline.py::test_strip_thinking_blocks_supports_thinking_tag_and_case_insensitive` | every AF doc mentioning summaries or controller history | keep — the helper is only called from prompt-pipeline summary paths and no AF doc covers those |
| `test_gpu.py::test_ttl_cache_coalesces_gpu_memory_and_vram_usage` | GPU cache-bypass AF and health-tab VRAM AFs | keep — they patch `subprocess` / `get_gpu_memory`, never the coalescing path |
| `test_docker_sandbox.py::test_fail_closed_by_default_when_docker_unavailable` | the Docker/Local badge AFs | keep — both construct `ExecutionResult` directly |
| `test_code_intelligence.py::test_read_file_full_read_enforces_byte_cap` | the oversized-read AF in `test_read_file_slicing.py` | keep — that AF guards `plugins/read_file.py`, not `services/code_intelligence.py` |
| `test_context_service.py::test_fetch_components_injected_fns_return_all_5_keys` | the call-chain E2E AF, whose prompt has the 5 sections | keep — its `setUp` patches `context_service.fetch_components`, so the dispatch under test never runs |
| `test_sensory_mesh.py::test_controller_process_input_injects_sensory` | the `<<SEE>>` UX simulation | keep — the simulation calls `SensoryService` directly and never goes through the controller |
| `test_tool_use_agent.py::test_webhook_mcp_connect_and_nested_payload_destructive_guard` | destructive-guard AFs (DELETE_FILE, recursive WEBHOOK) | keep — those own plain-action confirmation and recursion, not nested-payload classification |
| `test_hive_orchestration.py::test_should_not_route_normal_query` | `test_controller_bypasses_hive_for_standard_input` | keep — that AF mocks `should_route_to_hive` |

The remaining rows were re-checked by symbol search across every AF doc
(`visual context`, `fetch_components`, `crash.log`, `onboarding`, `read_file(`,
`run_mode2`, `get_tools_for_llm`, `monotonic`, `store_entity`, `dblclick`,
`desire`, `pre_flight`); no AF doc references them, confirming the first pass.

## Re-triaging

1.. `python scripts/validate_anti_fragility.py tests/ --baseline scripts/anti_fragility_baseline.json`
   lists any id that is new or resolved.
1.. When an AF doc is added to one of the files above, re-read the matching row:
   if the new test's setup now depends on the guard, add the backticked
   `test_<name>` link and run `--write-baseline` to prune the id.
1.. Do not link a guard from a test that mocks the guarded branch — that is the
   fiction this page exists to prevent.
