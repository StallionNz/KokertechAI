"""
config.py — Centralized configuration for KokertechAI.

Merges CONFIG and IDENTITY_CONFIG from 6 modules into one source of truth.
"""

import copy
import os
import json
import math
import time
import shutil
import zipfile
import zlib
import logging
import tempfile
from datetime import datetime, timezone
from typing import Any

__version__ = "0.42.0"

WEB_SAFE_CONFIG_KEYS: tuple[str, ...] = (
    "active_provider",
    "model_name",
    "tts_enabled",
    "notifications_enabled",
    "wake_word_enabled",
    "theme",
    "temperature",
    "max_tokens",
    "system_prompt",
    "active_persona",
    "allow_network_tools",
)

# Use stdlib logging (not logging_config) to avoid circular imports —
# logging_config.py imports from config.py, so importing it here would cycle.
_logger = logging.getLogger("Config")


def _is_dir_writable(path: str) -> bool:
    try:
        if not os.path.isdir(path) or not os.access(path, os.W_OK):
            return False
        probe = os.path.join(path, f".kt_write_probe_{os.getpid()}")
        with open(probe, "w", encoding="utf-8") as handle:
            handle.write("ok")
        os.remove(probe)
        return True
    except OSError as e:
        # A False here can relocate the whole workspace (settings, identity,
        # vault), so an unexpected failure is reported instead of being folded
        # into the boolean. A directory that is absent or read-only returns
        # above without noise; only a failed probe write/remove lands here.
        _logger.warning("Workspace write probe failed for %s: %s", path, e)
        return False


def _detect_workspace_dir() -> str:
    env_ws = os.environ.get("KOKERTECH_WORKSPACE_DIR", "").strip()
    if env_ws:
        return env_ws

    import sys
    if getattr(sys, "frozen", False):
        exe_path = os.path.abspath(sys.executable)
        exe_dir = os.path.dirname(exe_path)
        # Check if running inside repo's dist directory (e.g. C:\KokertechAI\dist\KokertechAI\KokertechAI.exe)
        parent = os.path.dirname(exe_dir)
        grandparent = os.path.dirname(parent)
        if os.path.basename(parent).lower() == "dist":
            for marker in ("app_settings.json", "kokertech_vault.db", "models"):
                if os.path.exists(os.path.join(grandparent, marker)) and _is_dir_writable(grandparent):
                    return grandparent
        if os.path.exists(os.path.join(exe_dir, ".portable")) and _is_dir_writable(exe_dir):
            return exe_dir
        if os.path.exists(os.path.join(exe_dir, "app_settings.json")) and _is_dir_writable(exe_dir):
            return exe_dir
        if os.path.exists(os.path.join(parent, "app_settings.json")) and _is_dir_writable(parent):
            return parent
        prog_files = tuple(
            os.path.normcase(os.path.abspath(p))
            for p in (
                os.environ.get("ProgramFiles", ""),
                os.environ.get("ProgramFiles(x86)", ""),
            )
            if p
        )
        norm_exe = os.path.normcase(exe_dir)
        under_prog_files = any(norm_exe.startswith(pf + os.sep) or norm_exe == pf for pf in prog_files)
        if not under_prog_files and _is_dir_writable(exe_dir):
            return exe_dir
        user_data = os.path.join(
            os.environ.get("LOCALAPPDATA") or os.path.expanduser("~") or tempfile.gettempdir(),
            "KokertechAI",
        )
        try:
            os.makedirs(user_data, exist_ok=True)
            # Normal for an installed build (Program Files is not writable);
            # recorded so the user can find where their settings went.
            _logger.info("Using fallback workspace %s", user_data)
            return user_data
        except OSError as e:
            _logger.error("Could not create fallback workspace %s: %s", user_data, e)
            meipass = getattr(sys, "_MEIPASS", None)
            if meipass and os.path.exists(meipass):
                _logger.warning(
                    "Using read-only bundle dir %s as workspace; saves will fail",
                    meipass,
                )
                return meipass
        _logger.error(
            "No writable workspace directory found; using %s -- saving settings will likely fail",
            exe_dir,
        )
        return exe_dir

    return os.path.dirname(os.path.abspath(__file__))


def _resolve_bundled_dir(subpath: str) -> str:
    """Resolve bundled directory, checking WORKSPACE_DIR first then PyInstaller _MEIPASS when frozen."""
    candidate = os.path.join(WORKSPACE_DIR, subpath)
    if os.path.exists(candidate):
        return candidate
    import sys
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        bundled = os.path.join(meipass, subpath)
        if os.path.exists(bundled):
            return bundled
    return candidate


WORKSPACE_DIR = _detect_workspace_dir()
BUNDLE_DIR = getattr(__import__("sys"), "_MEIPASS", WORKSPACE_DIR)
SETTINGS_PATH = os.path.join(WORKSPACE_DIR, "app_settings.json")
IDENTITY_PATH = os.path.join(WORKSPACE_DIR, "user_identity.json")
DB_PATH = os.path.join(WORKSPACE_DIR, "kokertech_vault.db")
PLUGIN_DIR = _resolve_bundled_dir("plugins")
SUMMARY_FILE = os.environ.get("KOKERTECH_TEST_SUMMARY_FILE") or os.path.join(WORKSPACE_DIR, "context_summary.txt")


def get_summary_file_path() -> str:
    """Return active context summary file path, evaluating test isolation dynamically."""
    return os.environ.get("KOKERTECH_TEST_SUMMARY_FILE") or SUMMARY_FILE
LOG_FILE = os.path.join(WORKSPACE_DIR, "execution_log.txt")
PERSONAS_PATH = os.path.join(WORKSPACE_DIR, "personas.json")
DEFAULT_SYSTEM_PERSONAS: list[str] = [
    "You are a helpful AI assistant.",
    "You are an expert software engineer offering concise code reviews.",
    "You are a sarcastic and cynical assistant.",
    "You are the orchestrator: classify the user's intent, dispatch to the matching sub-agent (Coder, Researcher, Auditor, Planner), then hand the raw output to the Synthesizer to assemble a coherent final answer.",
    "You are the synthesizer: take raw sub-agent output and any user source text, and assemble it into a single coherent, well-structured final response.",
]
LOG_DIR = os.path.join(WORKSPACE_DIR, "data", "logs")
SETTINGS_BACKUP_DIR = os.path.join(WORKSPACE_DIR, "settings_backups")
GRAMMAR_DIR = os.path.join(WORKSPACE_DIR, "data", "grammars")
SAVE_MARKER_PATH = os.path.join(LOG_DIR, ".save_complete")
MAX_BACKUPS = 20
_CONFIG_LOG_MAX_BYTES = 2 * 1024 * 1024


def _attach_project_log_handler() -> None:
    """Send config's own breadcrumbs to ``data/logs/config.log``.

    This module uses stdlib logging on purpose (importing ``logging_config``
    here would cycle, since it imports ``config``). A stdlib logger with no
    handler only reaches stderr, which a ``--windowed`` build does not have, so
    a failed save or a relocated workspace left no trace the user could read.

    One generation of rotation happens at startup, never mid-session: several
    processes share the file in the packaged app, and renaming it under a
    running writer is how log files get lost on Windows.
    """
    log_path = os.path.join(LOG_DIR, "config.log")
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        for handler in _logger.handlers:
            if getattr(handler, "baseFilename", None) == os.path.abspath(log_path):
                return
        if os.path.isfile(log_path) and os.path.getsize(log_path) > _CONFIG_LOG_MAX_BYTES:
            os.replace(log_path, log_path + ".1")
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        _logger.addHandler(handler)
        _logger.setLevel(logging.DEBUG)
        # The relocation breadcrumbs above fire before this handler can exist
        # (the log path depends on the workspace), so record the resolved
        # location here: config.log still answers "where did my settings go?".
        _logger.info("Workspace directory: %s", WORKSPACE_DIR)
    except OSError as e:
        _logger.warning("Could not open the config log %s: %s", log_path, e)


_attach_project_log_handler()


def is_within_workspace(path: str, root: str | None = None) -> bool:
    """Return True only if ``path`` resolves to ``root`` or something inside it.

    Canonical path-containment check for every caller that accepts a
    user-supplied path (plugins, tool executors, web handlers). Replaces the
    historical ``os.path.abspath(p).startswith(WORKSPACE_DIR)`` idiom, which is
    a STRING prefix test and therefore fails OPEN on any sibling directory whose
    name merely begins with the workspace name -- ``C:\\KokertechAI_backup`` and
    ``C:\\KokertechAI_cleanup_20261009`` both passed the old guard.

    Uses ``os.path.realpath`` (resolves symlinks and NTFS junctions, so a link
    into another tree cannot smuggle a path through) and ``os.path.normcase``
    (Windows case-insensitive compare), matching the house defense in
    ``services/code_intelligence.py::_validate_path``.

    ``root`` defaults to ``WORKSPACE_DIR``. Callers that hold their own copy of
    the root (plugins do, so tests can monkeypatch it) must pass it explicitly.

    ANTI-FRAGILITY: locked by tests/test_plugin_workspace_guard.py::
    test_prefix_sibling_directory_is_blocked and
    test_absolute_escape_is_blocked.
    """
    if not path:
        return False
    base = root if root is not None else WORKSPACE_DIR
    if not base:
        return False
    try:
        resolved = os.path.normcase(os.path.realpath(path))
        resolved_root = os.path.normcase(os.path.realpath(base))
        return os.path.commonpath([resolved, resolved_root]) == resolved_root
    except (OSError, ValueError):
        # ValueError: mixed absolute/relative paths, or different drives
        # (C: vs D:) which commonpath refuses to compare.
        # OSError: realpath failed on a malformed or unreadable path.
        return False


_PROTECTED_WORKSPACE_DIRS: tuple[str, ...] = (
    "plugins",
    "models/lp",
    "services",
    "tabs",
    "vault",
    "templates",
    ".agents",
    ".blackbox",
    ".git",
)

_PROTECTED_ROOT_RUNTIME_FILES: frozenset[str] = frozenset({
    "main.py",
    "config.py",
    "plugin_registry.py",
    "kokertech_bridge.py",
    "kokerpro_fastapi.py",
    "kokerpro_web.py",
    "mcp_server.py",
    "ai_base.py",
    "app_core.py",
    "app_lifecycle.py",
    "app_ui.py",
})

_SECRET_WORKSPACE_EXTENSIONS: tuple[str, ...] = (
    ".key",
    ".pem",
    ".pfx",
    ".p12",
    ".kdbx",
)

# Workspace databases. The vault lives at ``kokertech_vault.db``, but tools and
# tab modules open their own SQLite files, and any of them can hold vault rows or
# ingested secrets. SQLite also keeps live state in sidecar files beside the
# database; those carry committed rows after a crash, so ``-wal``/``-shm``/
# ``-journal`` are as sensitive as the ``.db`` itself.
_SECRET_WORKSPACE_DB_EXTENSIONS: tuple[str, ...] = (".db", ".sqlite", ".sqlite3")
_SECRET_WORKSPACE_DB_SIDECAR_SUFFIXES: tuple[str, ...] = ("-wal", "-shm", "-journal")

# Backup snapshots copy whole state (``.env``, settings, identity, the vault
# database), so a file inside a backup directory is as sensitive as the original
# it was copied from -- regardless of the name it was given.
_SECRET_WORKSPACE_DIRS: tuple[str, ...] = ("settings_backups", "backups")


def _is_workspace_database_name(base_lower: str) -> bool:
    """True for a database file (``*.db``/``*.sqlite``/``*.sqlite3``) or its sidecar."""
    for ext in _SECRET_WORKSPACE_DB_EXTENSIONS:
        if base_lower.endswith(ext):
            return True
        if any(
            base_lower.endswith(ext + sidecar)
            for sidecar in _SECRET_WORKSPACE_DB_SIDECAR_SUFFIXES
        ):
            return True
    return False

# ── Derived code protection (2026-11-19 audit) ──────────────────────────────
# The two lists above are a snapshot of the tree. They go stale as modules are
# added, and a stale entry is a live exploit: a model-initiated WRITE_FILE to
# an unlisted module (memory_vault.py, cli/commands.py, utils/gpu.py, ...) is
# accepted, and the payload runs on the next application start. These rules
# close that gap WITHOUT blocking the normal authoring path (creating a brand
# new file at the workspace root stays allowed).
_PROTECTED_CODE_SUFFIXES: tuple[str, ...] = (".py", ".pyw", ".pyi", ".pyd")

# Names Python imports without anyone importing them: the interpreter loads
# sitecustomize/usercustomize during startup, and pytest loads conftest. A
# newly created file with one of these names executes implicitly, so it is
# protected even at the workspace root.
_AUTO_IMPORTED_ROOT_MODULES: frozenset[str] = frozenset({
    "sitecustomize.py",
    "usercustomize.py",
    "conftest.py",
    "__init__.py",
})


def _dir_has_authored_python(directory: str) -> bool:
    """True when ``directory`` directly contains a Python source file.

    Answers "would a NEW module placed here join an importable package?". Uses
    ``os.scandir`` with an early exit. Deliberately NOT cached: a cached "no
    Python here" is exactly the stale answer an attacker would want after the
    directory gains its first module.
    """
    if not directory or not os.path.isdir(directory):
        return False
    try:
        with os.scandir(directory) as entries:
            for entry in entries:
                try:
                    if entry.is_file() and entry.name.lower().endswith(_PROTECTED_CODE_SUFFIXES):
                        return True
                except OSError:
                    continue
    except OSError:
        return False
    return False


def _canonical_workspace_relpath(full_path: str, root: str | None = None) -> tuple[str, str] | None:
    """Resolve ``full_path`` under ``root`` and return ``(rel_norm_lower, base_lower)`` or None."""
    if not full_path:
        return None
    base = root if root is not None else WORKSPACE_DIR
    if not base:
        return None
    try:
        resolved = os.path.normcase(os.path.realpath(full_path))
        resolved_root = os.path.normcase(os.path.realpath(base))
        if os.path.commonpath([resolved, resolved_root]) != resolved_root:
            return None
        rel_norm = os.path.relpath(resolved, resolved_root).replace("\\", "/").lower()
        base_lower = os.path.basename(resolved).lower()
        return rel_norm, base_lower
    except (OSError, ValueError):
        return None


def is_protected_workspace_path(
    full_path: str, root: str | None = None, derived: bool = True
) -> bool:
    """Return True if ``full_path`` is code, config, or runtime state a tool call
    must not create, overwrite, rename, or delete.

    Explicit rules: sensitive filenames, the vault, the fixed directory list,
    and the root runtime modules above.

    ``derived=False`` answers only the structural question -- is this path in a
    protected namespace? -- instead of "is this path protected right now?".
    A file the agent authored is structurally allowed but protected once it
    exists, so the derived rules cannot tell an honest entry from a forged one;
    CodeIntelligence uses this mode to reject persisted authored-path entries
    that could never have been legitimately authored (``config.py``,
    ``services/...``, secrets).

    Derived rules: a Python module that ALREADY EXISTS anywhere inside the
    workspace (overwriting or deleting it is code planting -- it is imported on
    a later start), a NEW Python module placed in a directory that already
    holds authored Python (it would join an importable package), and a newly
    created auto-imported root module (``sitecustomize``, ``usercustomize``,
    ``conftest``, ``__init__``). Creating an ordinary new file at the workspace
    root -- ``foo.py`` -- stays allowed: that is the normal authoring path and
    nothing imports it implicitly.

    ANTI-FRAGILITY: locked by
    tests/test_plugin_workspace_guard.py::TestDerivedCodeProtection.
    """
    rel_info = _canonical_workspace_relpath(full_path, root)
    if rel_info is None:
        return False
    rel_norm, base_lower = rel_info
    if (
        base_lower in (".env", "app_settings.json", "user_identity.json")
        or base_lower.startswith(".env.")
        or base_lower.startswith("kokertech_vault.db")
    ):
        return True
    for protected_dir in _PROTECTED_WORKSPACE_DIRS:
        if rel_norm == protected_dir or rel_norm.startswith(protected_dir + "/"):
            return True
    if "/" not in rel_norm and rel_norm in _PROTECTED_ROOT_RUNTIME_FILES:
        return True

    if not derived:
        return False

    # ── Derived: importable Python is never a writable target ──────────────
    if base_lower.endswith(_PROTECTED_CODE_SUFFIXES):
        try:
            resolved = os.path.realpath(full_path)
            resolved_root = os.path.realpath(root if root is not None else WORKSPACE_DIR)
        except (OSError, ValueError):
            # Cannot establish what this path is -- refuse rather than guess.
            return True
        if os.path.exists(resolved):
            return True
        if base_lower in _AUTO_IMPORTED_ROOT_MODULES:
            return True
        parent = os.path.dirname(resolved)
        if os.path.normcase(parent) != os.path.normcase(resolved_root):
            if _dir_has_authored_python(parent):
                return True
    return False


def is_secret_workspace_path(full_path: str, root: str | None = None) -> bool:
    """Return True if ``full_path`` resolves to a secret file, backup, or key material.

    Covers ``.env``/``.env.*``, settings and identity files, key material
    (``_SECRET_WORKSPACE_EXTENSIONS``), workspace databases and their SQLite
    sidecars (``kokertech_vault.db``, ``*.db-wal``, ``*.sqlite``, ...), and
    everything inside a backup directory (``Backups/``, ``settings_backups/``),
    whose snapshots contain copies of all of the above.

    ANTI-FRAGILITY: locked by
    tests/test_config.py::test_workspace_path_classification_helpers.
    """
    rel_info = _canonical_workspace_relpath(full_path, root)
    if rel_info is None:
        return False
    rel_norm, base_lower = rel_info
    if (
        base_lower in (".env", "app_settings.json", "user_identity.json")
        or base_lower.startswith(".env.")
        or base_lower.endswith(_SECRET_WORKSPACE_EXTENSIONS)
        or _is_workspace_database_name(base_lower)
    ):
        return True
    for secret_dir in _SECRET_WORKSPACE_DIRS:
        if rel_norm == secret_dir or rel_norm.startswith(secret_dir + "/"):
            return True
    return False


def _env_mock_mode_enabled() -> bool:
    """Return True when KOKERTECH_MOCK_MODE explicitly enables headless/smoke mock mode."""
    return os.environ.get("KOKERTECH_MOCK_MODE", "").strip().lower() in ("1", "true", "yes")

# mtime + TTL cache for _load_settings() — prevents redundant disk I/O
# when called repeatedly within the min-interval window.
_settings_mtime_cache: dict = {"mtime": 0.0, "last_check": 0.0}
settings_load_min_interval_sec: float = 1.0

# The last settings load that failed, as (path, "ExceptionType: detail").
# check_last_save_integrity() folds this into ``settings_valid``: a file that
# parses but was never applied (read error, non-object JSON) leaves the app on
# defaults, which must not be reported as "everything is fine". Keyed by path
# so a failure recorded for another workspace cannot taint this one.
_settings_load_error: tuple[str, str] | None = None

# Same contract for user_identity.json. The identity loader only applies a
# dict and keeps the last values on any failure, so a file that exists and
# parses is not proof that its contents are in effect.
_identity_load_error: tuple[str, str] | None = None

CONFIG = {
    "vram_limit_mb": 2048,
    "vram_warning_pct": 88,
    "vram_critical_pct": 95,
    "ram_warning_pct": 80,
    "ram_critical_pct": 95,
    "disk_warning_pct": 85,
    "disk_critical_pct": 95,
    "notifications_enabled": True,
    "vram_notifications_enabled": True,
    "ram_notifications_enabled": True,
    "disk_notifications_enabled": True,
    # 12 ticks × 30s = 6min keepalive patience (raised from 4 on 2026-09-25:
    # 2min+ generations were hitting the old 120s auto-abort mid-stream).
    "keepalive_max_ticks": 12,
    "active_agent": "Buffy",
    "hive_orchestration_enabled": False,
    "hive_max_retries": 2,
    "speculative_drafting_enabled": False,
    "speculative_draft_model": "",
    "speculative_draft_provider": "local_llm",
    "speculative_verifier_provider": "local_llm",
    "sensory_mesh_enabled": False,
    "sensory_capture_target": "active_window",
    "sensory_max_dimension": 1024,
    "duplex_barge_in_enabled": True,
    "duplex_energy_multiplier": 2.0,
    "duplex_min_speech_duration": 0.2,
    "api_cmd": "",
    "api_port": 8080,
    "code_intelligence_audit_log": False,
    "KOKERTECH_DISCOVERY_URL": "http://127.0.0.1:1337/v1/models",
    "discovery_timeout_seconds": 5,
    "discovery_probe_on_startup": False,
    "model_prewarm_enabled": False,
    "response_cache_enabled": False,
    "retry_max_attempts": 3,
    "retry_base_delay_ms": 500,
    "retry_max_delay_ms": 10000,
    "retry_backoff_factor": 2.0,
    "retry_jitter": True,
    "embedding_cache_max": 512,
    "summarize_evict_threshold": 200,
    "summarize_evict_skip_recent": True,
    "llm_n_ctx_auto": False,
    "llm_n_gpu_layers_auto": False,
    "llm_n_batch": 512,
    "llm_n_threads_batch": 4,
    "llm_flash_attn": True,
    "llm_kv_cache_quant": True,
    "llm_use_mlock": False,
    "llm_use_mmap": True,
    "llm_prompt_lookup_decoding": False,
    "llm_prompt_lookup_num_tokens": 3,
    "kv_cache_prefix_reuse": True,
    "kv_cache_static_prefix": True,
    "kv_cache_ram_mb": 512,
    "embedding_device": "cpu",
    "agent_contract_max_chars": 2500,
    "contract_safety_buffer": 1500,
    "prompt_size_budget_chars": 12000,
    "intent_router_enabled": False,
    "allow_network_tools": False,
    "vault_llm_tag_extraction": False,
    "cognitive_auditor_enabled": False,
    "desire_engine_enabled": False,
    "daily_summary_llm_enabled": False,
    "vault_wal_autocheckpoint_threshold_mb": 16,
    "vault_wal_checkpoint_on_close": True,
    "vault_fts_self_heal": True,
    "batch_embedding_size": 32,
    "_window_geometry": "",
    "_window_maximized": False,
    "name": "User",
    "tone": "Direct, blunt, and highly conversational.",
    "preferences": "Keep it concise and skip the safety lectures.",
    "background": "User and developer of KokertechAI.",
    "active_theme": "Terminal (Amber/Orange)",
    "active_provider": "local_llm",
    "desire_model_name": "qwen2.5-0.5b-instruct",
    "auditor_model_name": "qwen2.5-0.5b-instruct",
    "desire_prompt": "Predict up to 10 helpful actions the user might want to do NEXT. Include options for executing Python scripts, searching the web for specific topics, listing files, or checking system status. Keep descriptions short.",
    "active_persona": "You are a helpful AI assistant.",
    "saved_personas": [],
    "freeform_mode": False,
    "mock_mode": _env_mock_mode_enabled(),
    "structured_format": "xml",
    "tool_use_stream_progress": True,
    "tool_use_destructive_confirm": True,
    "tool_use_per_tool_timeout": 30,
    "tool_call_budget": 0,
    "tool_use_audit_log": False,
    "tool_use_max_retries": 3,
    "tool_use_summarize_results": True,
    "tool_schema_prewarm": True,
    "tool_sandbox_enabled": True,
    "tool_sandbox_memory_mb": 512,
    "tool_sandbox_timeout_s": 30,
    "tool_require_hitl_for_destructive": True,
    "tool_execution_audit_log": True,
    "autonomous_tool_continuation": False,
    "stream_buffer_size": 4,
    "grammar_hot_reload": True,
    "hybrid_search_enabled": True,
    "hybrid_search_alpha": 0.6,
    "fts_rebuild_on_start": False,
    "graphrag_enabled": True,
    "graphrag_llm_extraction": True,
    "cross_encoder_model": "all-MiniLM-L6-v2",
    "query_expansion_enabled": True,
    "query_expansion_synonyms": {},
    "fts_content_weight": 10,
    "fts_summary_weight": 1,
    "adaptive_alpha_enabled": False,
    "snippet_max_chars": 200,
    "dedup_similarity_threshold": 0.85,
    "time_decay_half_life_days": 30,
    "search_analytics_enabled": False,
    "graphrag_entity_embeddings": False,
    "graphrag_entity_embedding_model": "all-MiniLM-L6-v2",
    "graphrag_fuzzy_merge_threshold": 0.92,
    "graphrag_confidence_propagation": False,
    "graphrag_community_detection": False,
    "graphrag_relationship_decay_days": 90,
    "graphrag_llm_fallback_model": "",
    "graphrag_cascade_cleanup": False,
    "god_reviewer_contract": True,
    "chat_history_enabled": True,
    "chat_history_debounce_ms": 500,
    "max_thinking_tokens": 512,
    "max_final_tokens": 2048,
    "llm_max_tokens_cap": 2560,
    "trigger_hotkey": "ctrl+alt+a",
    "read_hotkey": "ctrl+alt+s",
    "voice_hotkey": "ctrl+alt+v",
    "hud_hotkey": "ctrl+alt+space",
    "wake_word": "hey koker",
    "wake_word_enabled": False,
    "always_on_top": False,
    "debug_logging": False,
    "autosave_logs": True,
    "resource_monitor_enabled": True,
    "tts_enabled": True,
    "tts_speed": 180,
    "tts_voice": "",
    "tts_model_dir": "",
    "whisper_model": "tiny.en",
    "voice_vad_enabled": True,
    "voice_vad_silence_seconds": 1.2,
    "voice_vad_energy_threshold": 120.0,
    "voice_auto_speak": False,
    "voice_auto_submit": True,
    "voice_max_record_seconds": 60.0,
    "vision_model": "",
    "docker_sandbox_enabled": True,
    "docker_sandbox_image": "python:3.11-slim",
    "docker_sandbox_timeout": 30,
    "docker_sandbox_memory": "256m",
    "mcp_servers": [],
    "custom_themes": {},
    "protocol_prompt": "",
    "protocol_presets": {},
    "active_skill": "",
    "web_server_enabled": False,
    "web_server_port": 5050,
    "models_dir": os.path.join(WORKSPACE_DIR, "models"),
    # No default model: the user must explicitly pick one at startup
    # (Settings → Apply). Empty string means "no model loaded yet".
    "model_file": "",
    "llm_n_ctx": 4096,
    "llm_n_gpu_layers": 0,
    "llm_n_threads": 4,
    "model_name": "",
}

# Pristine defaults, captured before any settings file is merged in. The
# validators revert rejected values to these instead of leaving a wrong-typed
# value for a consumer to trip over. DEEP copy: a shallow copy shares the
# list/dict objects with CONFIG, so persona seeding (or any consumer append)
# would rewrite the baseline itself and a later revert would restore the
# mutated data as if it were the default.
CONFIG_DEFAULTS = copy.deepcopy(CONFIG)


IDENTITY_CONFIG = {
    "name": "User",
    "tone": "Direct, blunt, and highly conversational.",
    "preferences": "Keep it concise and skip the safety lectures.",
    "background": "User and developer of KokertechAI."
}

def _load_dotenv() -> None:
    """Load .env file into os.environ (never overrides existing env vars)."""
    env_path = os.path.join(WORKSPACE_DIR, ".env")
    if not os.path.exists(env_path):
        return
    try:
        with open(env_path, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
    except (OSError, UnicodeDecodeError) as e:
        _logger.debug(f"Failed to load .env file (non-fatal): {e}")

# Numeric settings that are consumed as sizes, counts, percentages, ports or
# timeouts. A value of the wrong type (or a string that is not a number) raises
# at the point of use -- e.g. `int(CONFIG.get("stream_buffer_size"))` or
# `len(cache) >= max_size` -- long after the settings file was accepted, so the
# failure surfaces as a broken feature rather than a config error. Each entry is
# (kind, minimum, maximum); the range is a crash-safety range, not a
# recommendation, so legitimate small values are preserved.
_NUMERIC_CONFIG_SPECS: dict[str, tuple[str, float, float]] = {
    # Response cache. 0 means "disabled" and must stay 0.
    "response_cache_max_size": ("int", 0, 100_000),
    # Stream micro-batching: 0 makes the flusher degenerate per chunk.
    "stream_buffer_size": ("int", 1, 65_536),
    # Token budgets feed integer arithmetic; a str here raises TypeError.
    "llm_max_tokens_cap": ("int", 0, 4_000_000),
    "max_thinking_tokens": ("int", 0, 2_000_000),
    "max_final_tokens": ("int", 0, 2_000_000),
    "llm_n_ctx": ("int", 64, 16_000_000),
    "llm_n_batch": ("int", 1, 65_536),
    "llm_prompt_lookup_num_tokens": ("int", 0, 4_096),
    # Retry/keepalive budgets: str values break sleep() and range() arithmetic.
    "keepalive_max_ticks": ("int", 1, 100_000),
    "hive_max_retries": ("int", 0, 1_000),
    "retry_max_attempts": ("int", 1, 1_000),
    "retry_base_delay_ms": ("int", 0, 3_600_000),
    "retry_max_delay_ms": ("int", 0, 86_400_000),
    "retry_backoff_factor": ("float", 1.0, 1_000.0),
    # Cache/eviction sizes are compared with len(); 0 is a valid "off" where
    # the consumer documents it, so only negative/absurd values move.
    "embedding_cache_max": ("int", 0, 10_000_000),
    "summarize_evict_threshold": ("int", 0, 10_000_000),
    "batch_embedding_size": ("int", 1, 65_536),
    "kv_cache_ram_mb": ("int", 0, 1_048_576),
    "vram_limit_mb": ("int", 0, 1_048_576),
    "sensory_max_dimension": ("int", 64, 65_536),
    # Percentages are compared against 0-100 readings.
    "vram_warning_pct": ("int", 0, 100),
    "vram_critical_pct": ("int", 0, 100),
    "ram_warning_pct": ("int", 0, 100),
    "ram_critical_pct": ("int", 0, 100),
    "disk_warning_pct": ("int", 0, 100),
    "disk_critical_pct": ("int", 0, 100),
    # Ports and timeouts are handed straight to bind()/requests/sleep().
    "api_port": ("int", 1, 65_535),
    "web_server_port": ("int", 1, 65_535),
    "discovery_timeout_seconds": ("float", 0.0, 86_400.0),
    "tool_use_per_tool_timeout": ("int", 0, 86_400),
    "tool_sandbox_timeout_s": ("int", 1, 86_400),
    "tool_sandbox_memory_mb": ("int", 16, 1_048_576),
    "tool_call_budget": ("int", 0, 1_000_000),
    "tool_use_max_retries": ("int", 0, 1_000),
    # Prompt budgets: a negative budget truncates every prompt to nothing.
    "agent_contract_max_chars": ("int", 0, 10_000_000),
    "contract_safety_buffer": ("int", 0, 10_000_000),
    "prompt_size_budget_chars": ("int", 64, 100_000_000),
    "duplex_energy_multiplier": ("float", 0.0, 1_000.0),
    "duplex_min_speech_duration": ("float", 0.0, 3_600.0),
}

# ── Non-numeric types (2026-11-22) ──────────────────────────────────────────
# Same failure mode as the numeric keys above, different exception: the string
# "false" is truthy, so a hand-edited flag silently turns a feature ON;
# `CONFIG["saved_personas"].append(...)` on a string or a dict raises
# AttributeError; `CONFIG["model_name"].strip()` on a number raises
# AttributeError. None of those point at the settings file that caused them.
#
# The table is DERIVED from CONFIG_DEFAULTS instead of hand-written: a default
# of True/False, [], {} or a string IS the type contract, so a key added later
# is validated the moment it exists and the table cannot go stale. Ints and
# floats are skipped on purpose -- their ranges, and the -1/0 "auto" sentinels,
# belong to _NUMERIC_CONFIG_SPECS above.
_TYPED_CONFIG_SPECS: dict[str, str] = {
    key: {bool: "bool", list: "list", dict: "dict", str: "str"}[type(value)]
    for key, value in CONFIG_DEFAULTS.items()
    if type(value) in (bool, list, dict, str)
}

# Text and numeric spellings a settings file can plausibly hold for a flag.
_BOOL_TEXT_TRUE = frozenset({"true", "1", "yes", "on"})
_BOOL_TEXT_FALSE = frozenset({"false", "0", "no", "off", ""})


def _coerce_numeric(value: Any, kind: str) -> tuple[bool, float | int | None]:
    """Return ``(ok, number)`` for a raw config value.

    Accepts ints, floats, and numeric strings (a hand-edited settings file is
    the common source of the latter). Booleans are rejected even though they
    are ints in Python: ``True`` for a size is a mistake, not a value of 1.
    Non-finite floats are rejected so ``NaN`` cannot slip through the clamp
    comparisons (``NaN < low`` and ``NaN > high`` are both False).
    """
    if isinstance(value, bool):
        return False, None
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return False, None
        try:
            value = float(text) if any(ch in text.lower() for ch in (".", "e")) else int(text)
        except ValueError:
            return False, None
    if kind == "int":
        if isinstance(value, int):
            return True, value
        if isinstance(value, float):
            if not math.isfinite(value) or not value.is_integer():
                return False, None
            return True, int(value)
        return False, None
    if isinstance(value, (int, float)):
        number = float(value)
        if not math.isfinite(number):
            return False, None
        return True, number
    return False, None


def validate_numeric_config(settings: dict, defaults: dict | None = None) -> list[tuple]:
    """Clamp or reject numeric settings before they are used.

    Mutates ``settings`` in place and returns one ``(key, original, repaired,
    action)`` tuple per changed entry, where ``action`` is ``"clamped"``,
    ``"coerced"`` (numeric string -> number) or ``"rejected"`` (wrong type).

    Rejected values fall back to ``defaults[key]`` when a default exists; keys
    without a default are removed so the consumer's own ``CONFIG.get(key,
    fallback)`` applies. Unknown keys and non-numeric values are untouched.
    """
    repairs: list[tuple] = []
    if not isinstance(settings, dict):
        return repairs
    defaults = defaults or {}
    for key, (kind, low, high) in _NUMERIC_CONFIG_SPECS.items():
        if key not in settings:
            continue
        raw = settings[key]
        ok, value = _coerce_numeric(raw, kind)
        if not ok:
            if key in defaults:
                settings[key] = defaults[key]
                repairs.append((key, raw, defaults[key], "rejected"))
            else:
                del settings[key]
                repairs.append((key, raw, None, "rejected"))
            continue
        bounded = min(max(value, low), high)
        if bounded != value:
            settings[key] = bounded
            repairs.append((key, raw, bounded, "clamped"))
        elif bounded != raw:
            settings[key] = bounded
            repairs.append((key, raw, bounded, "coerced"))
    return repairs


def _coerce_typed(value: Any, kind: str) -> tuple[bool, Any]:
    """Return ``(ok, coerced)`` for a non-numeric config value of ``kind``.

    Coercion is limited to representations a settings file can plausibly hold:
    text booleans ("true"/"off"), numeric 0/1 for a flag, a tuple as a list, and
    JSON-encoded lists/dicts. Everything else is rejected rather than guessed
    at -- a surprising value is exactly what this pass exists to surface.
    """
    if kind == "bool":
        if isinstance(value, bool):
            return True, value
        if isinstance(value, int) and value in (0, 1):
            return True, bool(value)
        if isinstance(value, str):
            text = value.strip().lower()
            if text in _BOOL_TEXT_TRUE:
                return True, True
            if text in _BOOL_TEXT_FALSE:
                return True, False
        return False, None
    if kind in ("list", "dict"):
        expected = list if kind == "list" else dict
        if isinstance(value, expected):
            return True, value
        if kind == "list" and isinstance(value, tuple):
            return True, list(value)
        if isinstance(value, str) and value.strip():
            try:
                parsed = json.loads(value)
            except (TypeError, ValueError):
                return False, None
            if isinstance(parsed, expected):
                return True, parsed
        return False, None
    if isinstance(value, str):
        return True, value
    return False, None


def validate_typed_config(settings: dict, defaults: dict | None = None) -> list[tuple]:
    """Coerce or reject non-numeric settings before they are used.

    Same contract as :func:`validate_numeric_config`: mutates ``settings`` in
    place and returns one ``(key, original, repaired, action)`` tuple per change,
    with ``action`` set to ``"coerced"`` or ``"rejected"``. A rejected value
    reverts to its default; a key with no default is removed so the consumer's
    own ``CONFIG.get(key, fallback)`` applies.

    Container defaults are COPIED on revert: ``CONFIG_DEFAULTS`` shares the
    original list/dict object with ``CONFIG``, and aliasing it would let the
    live config mutate the pristine defaults for every later instance.
    """
    repairs: list[tuple] = []
    if not isinstance(settings, dict):
        return repairs
    defaults = defaults or {}
    for key, kind in _TYPED_CONFIG_SPECS.items():
        if key not in settings:
            continue
        raw = settings[key]
        ok, coerced = _coerce_typed(raw, kind)
        if not ok:
            if key in defaults:
                default = defaults[key]
                if isinstance(default, (list, dict)):
                    default = type(default)(default)
                settings[key] = default
                repairs.append((key, raw, default, "rejected"))
            else:
                del settings[key]
                repairs.append((key, raw, None, "rejected"))
            continue
        if type(coerced) is not type(raw) or coerced != raw:
            settings[key] = coerced
            repairs.append((key, raw, coerced, "coerced"))
    return repairs


def _apply_config_validation(settings: dict, defaults: dict | None = None,
                             source: str = "runtime") -> list[tuple]:
    """Validate every numeric, typed, container, and JSON-safe setting."""
    repairs = validate_numeric_config(settings, defaults)
    repairs += validate_typed_config(settings, defaults)
    repairs += validate_container_config(settings)
    repairs += validate_json_serialisable_config(settings)
    for key, original, repaired, action in repairs:
        if action == "unserialisable":
            _logger.warning(
                "Config %s held a non-JSON value (%s) in %s; %s",
                key, type(original).__name__, source,
                "reverted" if repaired is not None else "dropped",
            )
            continue
        if action == "filtered":
            # (dropped, remaining) counts -- never a container dump in the log.
            _logger.warning(
                "Config %s: dropped %d malformed entries in %s; %d remain",
                key, original, source, repaired,
            )
            continue
        _logger.warning(
            "Config %s=%r %s in %s; using %r",
            key, original, action, source, repaired,
        )
    return repairs


def _load_settings(force: bool = False) -> None:
    """Load settings from app_settings.json on disk with TTL + mtime caching.

    Two-layer short-circuit:
      1. TTL: skip entirely if less than ``settings_load_min_interval_sec``
         (1.0s) has elapsed since the last check.
      2. Mtime: if TTL has expired, compare the file's current mtime against
         the cached value — only re-read from disk when the file has changed.

    Pass ``force=True`` (used by ``reload()`` / ``restore_backup()``) to bypass
    both caches and refresh ``_settings_mtime_cache`` unconditionally.

    A read that fails -- or a file that parses to something other than an
    object -- leaves ``CONFIG`` on its defaults. That outcome is recorded in
    ``_settings_load_error`` (cleared by the next successful read) so
    ``check_last_save_integrity()`` can report it instead of calling the file
    healthy just because it parses.
    """
    global _settings_load_error
    now = time.time()
    elapsed = now - _settings_mtime_cache["last_check"]

    # Layer 1 — TTL short-circuit
    if not force and _settings_mtime_cache["last_check"] > 0 and elapsed < settings_load_min_interval_sec:
        return

    _settings_mtime_cache["last_check"] = now

    if not os.path.exists(SETTINGS_PATH):
        # Nothing on disk to be out of sync with: a stale failure from a file
        # that has since been deleted must not keep the integrity check red.
        _settings_load_error = None
        if _env_mock_mode_enabled():
            CONFIG["mock_mode"] = True
        return

    try:
        current_mtime = os.path.getmtime(SETTINGS_PATH)
    except OSError as e:
        _logger.debug(f"Could not stat {SETTINGS_PATH} for mtime: {e}")
        current_mtime = 0.0
    # Layer 2 — mtime short-circuit (file hasn't changed since last read)
    if not force and _settings_mtime_cache["mtime"] > 0 and current_mtime == _settings_mtime_cache["mtime"]:
        return
    try:
        with open(SETTINGS_PATH, encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, dict):
                CONFIG.update(data)
                # Startup pass: a hand-edited or half-written settings file is
                # sanitised here, once, instead of raising inside whichever
                # feature first reads the bad value.
                _apply_config_validation(CONFIG, CONFIG_DEFAULTS, source=SETTINGS_PATH)
                _settings_load_error = None
            else:
                _settings_load_error = (
                    SETTINGS_PATH, f"JSON {type(data).__name__}, not an object")
                _logger.warning(f"Settings file {SETTINGS_PATH} did not contain a JSON object (got {type(data).__name__})")
        _settings_mtime_cache["mtime"] = current_mtime
        if _env_mock_mode_enabled():
            CONFIG["mock_mode"] = True
    except (OSError, json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError) as e:
        _settings_load_error = (SETTINGS_PATH, f"{type(e).__name__}: {e}")
        _logger.warning(f"Failed to load settings from {SETTINGS_PATH}: {e}")

# ── Container element schemas (2026-11-22) ─────────────────────────────────
# The typed pass above guarantees the container's own type; these rules govern
# what may be INSIDE it. A dict inside saved_personas, an mcp_servers entry
# without a url (mcp_client requires name + url and raises on anything else), or
# a non-string protocol preset loads as JSON perfectly happily and then breaks
# -- or silently does nothing in -- the settings UI or the MCP client. Malformed
# ELEMENTS are dropped, never the whole container: one bad entry must not
# discard the user's other personas, servers, or presets.
def _clean_personas_for_config(value):
    """Return ``(personas, dropped)`` keeping only usable, de-duplicated names.

    A legacy dict entry is resolved through the persona sanitizer (it may carry
    ``prompt``/``persona``/``name``/...), but any other non-string value is
    DROPPED rather than stringified: the general sanitizer turns ``42`` into a
    persona called "42", which invents data instead of rejecting it.
    """
    if not isinstance(value, list):
        return value, 0
    cleaned: list[str] = []
    seen: set[str] = set()
    for item in value:
        if isinstance(item, str):
            name = item.strip()
        elif isinstance(item, dict):
            extracted = validate_and_sanitize_personas([item])
            name = extracted[0] if extracted else ""
        else:
            name = ""
        if name and name not in seen:
            seen.add(name)
            cleaned.append(name)
    return cleaned, max(0, len(value) - len(cleaned))


def _clean_mcp_servers(value):
    """Return ``(servers, dropped)`` keeping only valid ``name`` + ``url`` entries.

    Mirrors ``mcp_client.MCPClientManager.load_from_config``: servers are keyed
    by name and every connection needs a url, so a nameless, url-less, or
    duplicate-named entry can only raise there or silently replace a sibling.
    Optional fields (``enabled``, ``timeout``) are left to mcp_client's own
    coercion.
    """
    if not isinstance(value, list):
        return value, 0
    cleaned = []
    seen = set()
    for entry in value:
        if not isinstance(entry, dict):
            continue
        name, url = entry.get("name"), entry.get("url")
        if not isinstance(name, str) or not name.strip():
            continue
        if not isinstance(url, str) or not url.strip():
            continue
        if name in seen:
            continue
        seen.add(name)
        cleaned.append(entry)
    return cleaned, max(0, len(value) - len(cleaned))


def _clean_protocol_presets(value):
    """Return ``(presets, dropped)`` keeping only ``{str name: str content}``."""
    if not isinstance(value, dict):
        return value, 0
    cleaned = {
        name: content
        for name, content in value.items()
        if isinstance(name, str) and name.strip() and isinstance(content, str)
    }
    return cleaned, max(0, len(value) - len(cleaned))


def _clean_query_expansion_synonyms(value):
    """Return ``(synonyms, dropped)`` keeping only ``{str term: str expansion}``.

    ``vault.search.expand_query`` interpolates each value straight into an FTS5
    MATCH expression, so a list or dict value does not merely look odd -- it
    produces invalid FTS syntax and raises at query time.
    """
    if not isinstance(value, dict):
        return value, 0
    cleaned = {
        term: expansion
        for term, expansion in value.items()
        if isinstance(term, str) and term.strip()
        and isinstance(expansion, str) and expansion.strip()
    }
    return cleaned, max(0, len(value) - len(cleaned))


_CONTAINER_ELEMENT_CLEANERS = {
    "saved_personas": _clean_personas_for_config,
    "mcp_servers": _clean_mcp_servers,
    "protocol_presets": _clean_protocol_presets,
    "query_expansion_synonyms": _clean_query_expansion_synonyms,
}


def validate_container_config(settings: dict) -> list[tuple]:
    """Drop malformed entries inside the configured containers.

    Mutates ``settings`` in place and returns one ``(key, dropped, remaining,
    "filtered")`` tuple per changed key. The second and third fields are COUNTS
    rather than values, so a large container can never flood the log with a full
    dump. A container of the wrong type is left to
    :func:`validate_typed_config`, which reverts it wholesale.
    """
    repairs: list[tuple] = []
    if not isinstance(settings, dict):
        return repairs
    for key, cleaner in _CONTAINER_ELEMENT_CLEANERS.items():
        if key not in settings:
            continue
        cleaned, dropped = cleaner(settings[key])
        if not dropped:
            continue
        settings[key] = cleaned
        repairs.append((key, dropped, len(cleaned), "filtered"))
    return repairs


def validate_json_serialisable_config(settings: dict) -> list[tuple]:
    """Revert or drop settings values that ``json.dump`` cannot write.

    One set, ``Path``, or Qt object in CONFIG otherwise fails the dump at the
    very end of :func:`save_settings` -- after the snapshot and the marker
    removal -- so the exception is logged, the temp file deleted, and EVERY
    pending settings change is silently lost. The same value then blocks every
    later save. Reverting the key to its (detached) default, or removing it
    when it has none, keeps the rest of the save.
    """
    repairs: list[tuple] = []
    if not isinstance(settings, dict):
        return repairs
    for key in list(settings.keys()):
        value = settings[key]
        try:
            json.dumps(value)
        except (TypeError, ValueError):
            if key in CONFIG_DEFAULTS:
                repaired = copy.deepcopy(CONFIG_DEFAULTS[key])
                settings[key] = repaired
            else:
                repaired = None
                del settings[key]
            repairs.append((key, value, repaired, "unserialisable"))
    return repairs


# Only these fields are typed. Anything else in user_identity.json is preserved
# untouched so a legacy/future field is never silently erased by a load.
_IDENTITY_STRING_FIELDS = ("name", "tone", "preferences", "background")


def _load_identity() -> None:
    """Load user_identity.json, recording a failed load for the integrity check.

    Mirrors ``_load_settings``: a read that fails -- or a file that parses to
    something other than an object -- leaves IDENTITY_CONFIG (and the CONFIG
    keys seeded from it) on their previous values. That must not be reported as
    a healthy file just because it parses when the check later looks at it.
    Cleared by the next successful read and when the file is absent.
    """
    global _identity_load_error
    if not os.path.exists(IDENTITY_PATH):
        _identity_load_error = None
    else:
        try:
            with open(IDENTITY_PATH, encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    # A number or null here would otherwise become the live
                    # CONFIG value and reach every prompt/``.strip()`` consumer.
                    rejected = [
                        field for field in _IDENTITY_STRING_FIELDS
                        if field in data and not isinstance(data[field], str)
                    ]
                    if rejected:
                        _logger.warning(
                            "Identity fields %s in %s are not strings; keeping their defaults",
                            ", ".join(rejected), IDENTITY_PATH,
                        )
                        data = {k: v for k, v in data.items() if k not in rejected}
                    IDENTITY_CONFIG.update(data)
                    _identity_load_error = None
                else:
                    _identity_load_error = (
                        IDENTITY_PATH, f"JSON {type(data).__name__}, not an object")
                    _logger.warning(f"Identity file {IDENTITY_PATH} did not contain a JSON object (got {type(data).__name__})")
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, TypeError, ValueError) as e:
            _identity_load_error = (IDENTITY_PATH, f"{type(e).__name__}: {e}")
            _logger.warning(f"Failed to load identity from {IDENTITY_PATH}: {e}")
    for _k in ("name", "tone", "preferences", "background"):
        if _k in IDENTITY_CONFIG:
            CONFIG[_k] = IDENTITY_CONFIG[_k]

def validate_and_sanitize_personas(data: Any) -> list[str]:
    """Validate and sanitize persona definitions from raw JSON or configuration structures.

    Accepts lists of strings, lists of dictionaries (extracting 'prompt', 'persona', 'system',
    'text', 'content', 'description', or 'name'), or dictionary containers with 'personas' /
    'saved_personas' keys. Deduplicates entries and filters out empty/whitespace-only items.
    """
    if data is None:
        return []

    if isinstance(data, str):
        cleaned = data.strip()
        return [cleaned] if cleaned else []

    if isinstance(data, dict):
        if "personas" in data and isinstance(data["personas"], (list, dict)):
            return validate_and_sanitize_personas(data["personas"])
        if "saved_personas" in data and isinstance(data["saved_personas"], (list, dict)):
            return validate_and_sanitize_personas(data["saved_personas"])
        for key in ("prompt", "persona", "system", "text", "content", "description", "name"):
            val = data.get(key)
            if isinstance(val, str) and val.strip():
                return [val.strip()]
        return []

    if isinstance(data, (list, tuple, set)):
        result: list[str] = []
        seen: set[str] = set()
        for item in data:
            val = ""
            if isinstance(item, str):
                val = item.strip()
            elif isinstance(item, dict):
                for key in ("prompt", "persona", "system", "text", "content", "description", "name"):
                    candidate = item.get(key)
                    if isinstance(candidate, str) and candidate.strip():
                        val = candidate.strip()
                        break
            elif isinstance(item, (int, float)):
                val = str(item).strip()

            if val and val not in seen:
                seen.add(val)
                result.append(val)
        return result

    return []


def quarantine_corrupt_personas(path: str = PERSONAS_PATH) -> str | None:
    """Quarantine a corrupted personas file by copying to a timestamped backup."""
    if not os.path.exists(path) or os.path.isdir(path):
        return None
    try:
        ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        parent = os.path.dirname(os.path.abspath(path))
        quarantine_path = os.path.join(parent, f"{os.path.basename(path)}.corrupted_{ts}")
        shutil.copy2(path, quarantine_path)
        _logger.warning(f"Corrupted personas file quarantined to {quarantine_path}")
        return quarantine_path
    except (OSError, PermissionError) as e:
        _logger.warning(f"Failed to quarantine corrupted personas file: {e}")
        return None


def seed_default_personas(path: str = PERSONAS_PATH) -> list[str]:
    """Write DEFAULT_SYSTEM_PERSONAS to disk and return the list."""
    try:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(DEFAULT_SYSTEM_PERSONAS, f, indent=4)
        return DEFAULT_SYSTEM_PERSONAS[:]
    except (OSError, PermissionError) as e:
        _logger.warning(f"Failed to seed default personas to {path}: {e}")
        return DEFAULT_SYSTEM_PERSONAS[:]


def _load_personas() -> None:
    """Load personas list from disk, maintaining custom entries added via UI."""
    if os.path.exists(PERSONAS_PATH):
        try:
            with open(PERSONAS_PATH, encoding="utf-8") as f:
                static_personas = json.load(f)
            sanitized = validate_and_sanitize_personas(static_personas)
            if sanitized:
                # Only seed from static file if no saved personas yet
                existing = CONFIG.get("saved_personas", [])
                if not isinstance(existing, list):
                    existing = []
                if not existing:
                    CONFIG["saved_personas"] = sanitized[:]
                else:
                    # Merge: ensure static personas are present, keep custom ones
                    seen = set(existing)
                    for p in sanitized:
                        if p not in seen:
                            existing.append(p)
                            seen.add(p)
                    CONFIG["saved_personas"] = existing
                # Ensure active_persona is one of the available personas
                all_personas = CONFIG["saved_personas"]
                if CONFIG.get("active_persona") not in all_personas:
                    CONFIG["active_persona"] = all_personas[0] if all_personas else "You are a helpful AI assistant."
            elif isinstance(static_personas, list) and not static_personas:
                # Intentionally empty list in personas.json
                pass
            elif static_personas:
                # Non-empty corrupted/unusable structure in personas.json
                _logger.warning(f"Corrupted or invalid structure in {PERSONAS_PATH}; quarantining")
                quarantine_corrupt_personas(PERSONAS_PATH)
        except (OSError, json.JSONDecodeError, UnicodeDecodeError, ValueError, TypeError) as e:
            _logger.warning(f"Failed to load personas from {PERSONAS_PATH}: {e}")
            quarantine_corrupt_personas(PERSONAS_PATH)

def _backup_timestamp(fname: str) -> str | None:
    """Return the ``YYYYMMDD_HHMMSS`` stamp encoded in a backup filename.

    ``None`` for any other name, including one whose stamp is not a real
    datetime -- retention must not order by a value it cannot parse.
    """
    for prefix in ("app_settings_", "user_identity_"):
        if not (fname.startswith(prefix) and fname.endswith(".json")):
            continue
        ts_str = fname[len(prefix):-len(".json")]
        try:
            time.strptime(ts_str, "%Y%m%d_%H%M%S")
        except ValueError:
            return None
        return ts_str
    return None


def _snapshot_backups() -> None:
    """Snapshot both app_settings.json and user_identity.json into settings_backups/.
    Uses a common timestamp so they can be restored together.
    Also prunes old backup pairs to keep within MAX_BACKUPS.
    """
    if not os.path.exists(SETTINGS_PATH) and not os.path.exists(IDENTITY_PATH):
        return
    os.makedirs(SETTINGS_BACKUP_DIR, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")

    if os.path.exists(SETTINGS_PATH):
        backup_name = f"app_settings_{ts}.json"
        shutil.copy2(SETTINGS_PATH, os.path.join(SETTINGS_BACKUP_DIR, backup_name))
    if os.path.exists(IDENTITY_PATH):
        backup_name = f"user_identity_{ts}.json"
        shutil.copy2(IDENTITY_PATH, os.path.join(SETTINGS_BACKUP_DIR, backup_name))

    # Prune old backups — count unique FULL timestamps (each may have 2 files).
    # Splitting on "_" without re-joining the date kept only the time of day,
    # so every backup taken at 12:00:00 collapsed into one retention slot and a
    # prune could delete files from other days that merely shared that time.
    entries = [
        (_backup_timestamp(fname), fname)
        for fname in os.listdir(SETTINGS_BACKUP_DIR)
    ]
    timestamps = sorted({ts for ts, _fname in entries if ts is not None})
    while len(timestamps) > MAX_BACKUPS:
        old_ts = timestamps.pop(0)
        for ts, fname in entries:
            if ts != old_ts:
                continue
            try:
                os.remove(os.path.join(SETTINGS_BACKUP_DIR, fname))
            except OSError as e:
                _logger.debug(f"Could not prune old backup {fname}: {e}")


def _write_save_marker() -> None:
    """Write a marker file indicating the last save completed successfully.
    Creates the log directory if it doesn't exist yet.
    """
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(SAVE_MARKER_PATH, "w") as f:
            f.write(datetime.now(timezone.utc).isoformat())
    except OSError as e:
        _logger.debug(f"Failed to write save marker (non-fatal): {e}")


def _is_valid_json(filepath: str) -> bool:
    """Return True if the file exists and contains valid JSON."""
    if not os.path.isfile(filepath):
        return False
    try:
        with open(filepath, encoding="utf-8") as f:
            json.load(f)
        return True
    except (json.JSONDecodeError, OSError, UnicodeDecodeError) as e:
        _logger.debug(f"Invalid JSON in {filepath}: {e}")
        return False


def _is_valid_json_object(filepath: str) -> bool:
    """Return True if the file contains a JSON object (not a list/scalar).

    Matches what restore_backup() will accept, so a listing never advertises a
    backup that the restore would refuse. Silent on failure: this runs for every
    backup file during a listing.
    """
    try:
        with open(filepath, encoding="utf-8") as f:
            return isinstance(json.load(f), dict)
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return False


def check_last_save_integrity() -> dict:
    """Check whether the last save completed successfully.

    Returns a dict:
        {
            "ok": True/False,
            "settings_valid": True/False,
            "identity_valid": True/False,
            "marker_exists": True/False,
            "settings_path": str,
            "identity_path": str,
            "backups_available": True/False,
            "latest_backup_ts": str or None,
            "latest_backup_label": str or None,
        }

    "ok" is True only if both settings and identity are usable JSON objects
    and the last loads actually applied both files.
    A JSON array/string/number parses but is discarded by the loader, so it is
    not "valid" here; neither is a file that existed and failed to load. If
    files don't exist yet (first run), ok is True.

    ``backups_available`` and ``latest_backup_*`` describe the newest backup
    that restore_backup() would actually accept. A corrupt newest entry is
    skipped in favour of the newest usable one, so the recovery prompt is never
    offered a restore that can only fail.
    """
    settings_exists = os.path.isfile(SETTINGS_PATH)
    identity_exists = os.path.isfile(IDENTITY_PATH)

    # Match what the loaders accept: both apply dicts only, so a JSON list or
    # scalar that parses cleanly still leaves the app on defaults. A recorded
    # load failure (e.g. a locked file at startup) counts the same way.
    settings_load_failed = False
    if _settings_load_error is not None and _settings_load_error[0] == SETTINGS_PATH:
        settings_load_failed = True
        _logger.error(
            "Settings file %s is not in effect: the last load failed (%s); "
            "the app is running on defaults", SETTINGS_PATH, _settings_load_error[1],
        )
    settings_valid = (
        _is_valid_json_object(SETTINGS_PATH) if settings_exists else True
    ) and not settings_load_failed

    identity_load_failed = False
    if _identity_load_error is not None and _identity_load_error[0] == IDENTITY_PATH:
        identity_load_failed = True
        _logger.error(
            "Identity file %s is not in effect: the last load failed (%s); "
            "the app is running on the previous identity values",
            IDENTITY_PATH, _identity_load_error[1],
        )
    identity_valid = (
        _is_valid_json_object(IDENTITY_PATH) if identity_exists else True
    ) and not identity_load_failed
    marker_exists = os.path.isfile(SAVE_MARKER_PATH)

    # If no files exist at all, it's a fresh install — nothing to validate
    if not settings_exists and not identity_exists:
        return {
            "ok": True,
            "settings_valid": True,
            "identity_valid": True,
            "marker_exists": False,
            "settings_path": SETTINGS_PATH,
            "identity_path": IDENTITY_PATH,
            "backups_available": False,
            "latest_backup_ts": None,
            "latest_backup_label": None,
        }

    # Look for the most recent USABLE backup: a corrupt newest entry must not
    # send the auto-restore prompt into a refusal while an older good backup
    # sits right next to it. Enumerate newest-first and take the first that
    # restore_backup() would accept.
    backups, backup_error = list_backups_with_error()
    if backup_error:
        # backups_available=False is the safe answer for the recovery prompt,
        # but "the folder could not be read" must not pass as "no backups".
        _logger.error(
            "Backup availability unknown (could not read %s): %s",
            SETTINGS_BACKUP_DIR, backup_error,
        )
    usable = [b for b in backups if b.get("usable", True)]
    latest_backup_ts = usable[0]["ts"] if usable else None
    latest_backup_label = usable[0]["label"] if usable else None

    ok = settings_valid and identity_valid

    return {
        "ok": ok,
        "settings_valid": settings_valid,
        "identity_valid": identity_valid,
        "marker_exists": marker_exists,
        "settings_path": SETTINGS_PATH,
        "identity_path": IDENTITY_PATH,
        "backups_available": len(usable) > 0,
        "latest_backup_ts": latest_backup_ts,
        "latest_backup_label": latest_backup_label,
    }


def _integrity_file_issue(
    load_error: tuple[str, str] | None, path: str, label: str
) -> str:
    """Describe one unusable config file without calling a good file corrupt."""
    if load_error is not None and load_error[0] == path:
        return (
            f"{label} could not be loaded at startup ({load_error[1]}); "
            "the app is running on defaults"
        )
    return f"{label} is corrupted"


def integrity_issue_messages(result: dict | None = None) -> list[str]:
    """Return user-facing reasons for a failed integrity check.

    ``check_last_save_integrity()`` folds a failed LOAD into
    ``settings_valid``/``identity_valid``, because a file that never reached
    CONFIG is not usable. That is not corruption: a file locked by another
    process at startup is intact. Consumers used to print "is corrupted" for
    both, sending the user to restore a backup over a perfectly good file, so
    the distinction lives here instead of being re-derived (and mis-worded) at
    every call site.
    """
    if result is None:
        result = check_last_save_integrity()
    issues: list[str] = []
    if not result.get("settings_valid", True):
        issues.append(_integrity_file_issue(
            _settings_load_error, SETTINGS_PATH, "app_settings.json"))
    if not result.get("identity_valid", True):
        issues.append(_integrity_file_issue(
            _identity_load_error, IDENTITY_PATH, "user_identity.json"))
    return issues


def save_settings() -> bool:
    """Persist CONFIG to app_settings.json.
    Snapshots both settings and identity files before overwriting.

    Returns True when the file was written (and the save marker updated), False
    when the save failed. The error is logged here; the return value exists so a
    caller can tell the user their change did not reach disk instead of
    assuming success.
    """
    global _settings_load_error
    tmp_path = None
    try:
        _snapshot_backups()

        # Remove marker while saving — gets re-written on success
        if os.path.isfile(SAVE_MARKER_PATH):
            try:
                os.remove(SAVE_MARKER_PATH)
            except OSError as e:
                _logger.debug(f"Could not remove save marker before save: {e}")

        # A value set at runtime (settings UI, agent tool call, migration) must
        # not reach disk in a shape the next `_load_settings` would have to
        # repair: a reload happens seconds later at best, and anything that
        # reads the file directly (backup restore, an external editor, a second
        # process) would see the unvalidated value forever. Repair the live
        # CONFIG first, so the running session and the file cannot disagree.
        _apply_config_validation(CONFIG, CONFIG_DEFAULTS, source="save_settings")

        # Atomic write: write to .tmp first, then rename to target.
        # This prevents truncated/corrupted files if the write is interrupted
        # (e.g. disk full, system crash, Windows file lock contention).
        tmp_path = SETTINGS_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(CONFIG, f, indent=4)
        os.replace(tmp_path, SETTINGS_PATH)
        # The file now IS the live CONFIG, so an earlier failed load ceased to
        # be true. Without this, integrity kept reporting "running on defaults"
        # for the rest of the session after any successful save.
        _settings_load_error = None

        _write_save_marker()
        return True
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as e:
        # Clean up temp file if something went wrong
        _logger.error(f"Failed to save settings to {SETTINGS_PATH}: {e}")
        try:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError as e2:
            _logger.debug(f"Failed to clean up temp file {tmp_path}: {e2}")
        return False


def list_backups() -> list:
    """Return a list of backup entries grouped by timestamp, sorted newest-first.

    Returns an empty list when there are no backups -- and, for historical
    reasons, also when the backup folder cannot be read. Callers that must tell
    those two cases apart use ``list_backups_with_error()``.
    """
    return list_backups_with_error()[0]


def list_backups_with_error() -> tuple[list, str | None]:
    """Return ``(entries, error)`` for the settings backup folder.

    Each entry is a dict:
        {
            "ts": "20250101_120000",
            "display": "2025-01-01 12:00:00",
            "settings_path": str or None,
            "identity_path": str or None,
            "has_settings": bool,
            "has_identity": bool,
            "settings_valid": bool,
            "identity_valid": bool,
            "usable": bool,
            "label": "2025-01-01 12:00:00 (settings + identity)",
        }

    ``usable`` mirrors restore_backup()'s rule exactly: at least one half is
    present and every present half parses as a JSON object. A corrupt entry
    stays in the list (so it can be deleted or inspected) but is labelled.

    ``error`` is None on success, including "there are no backups". It carries a
    message when the folder exists but could not be enumerated: an unreadable
    folder and an empty one both yield ``[]``, and only this tells them apart.
    """
    if not os.path.isdir(SETTINGS_BACKUP_DIR):
        return [], None
    try:
        # Group files by timestamp
        groups = {}  # ts -> {settings_path, identity_path}
        for fname in os.listdir(SETTINGS_BACKUP_DIR):
            fpath = os.path.join(SETTINGS_BACKUP_DIR, fname)
            if not os.path.isfile(fpath):
                continue
            # Parse: app_settings_20250101_120000.json or user_identity_20250101_120000.json
            if fname.startswith("app_settings_") and fname.endswith(".json"):
                ts_str = fname[len("app_settings_"):-len(".json")]
                groups.setdefault(ts_str, {"settings_path": None, "identity_path": None})["settings_path"] = fpath
            elif fname.startswith("user_identity_") and fname.endswith(".json"):
                ts_str = fname[len("user_identity_"):-len(".json")]
                groups.setdefault(ts_str, {"settings_path": None, "identity_path": None})["identity_path"] = fpath

        entries = []
        for ts_str in sorted(groups.keys(), reverse=True):
            g = groups[ts_str]
            try:
                parsed = datetime.strptime(ts_str, "%Y%m%d_%H%M%S").replace(tzinfo=timezone.utc)
                display = parsed.strftime("%Y-%m-%d %H:%M:%S")
            except ValueError:
                display = ts_str

            # Build a descriptive label
            parts = []
            if g["settings_path"]:
                parts.append("settings")
            if g["identity_path"]:
                parts.append("identity")
            type_str = " + ".join(parts) if parts else "unknown"

            present_settings = g["settings_path"] is not None
            present_identity = g["identity_path"] is not None
            settings_valid = present_settings and _is_valid_json_object(g["settings_path"])
            identity_valid = present_identity and _is_valid_json_object(g["identity_path"])
            # Same rule restore_backup() enforces: one present half must be
            # readable, and no present half may be corrupt.
            usable = (
                (settings_valid or identity_valid)
                and not (present_settings and not settings_valid)
                and not (present_identity and not identity_valid)
            )
            label = f"{display} ({type_str})"
            if not usable:
                label += " — corrupt"

            entries.append({
                "ts": ts_str,
                "display": display,
                "settings_path": g["settings_path"],
                "identity_path": g["identity_path"],
                "has_settings": present_settings,
                "has_identity": present_identity,
                "settings_valid": settings_valid,
                "identity_valid": identity_valid,
                "usable": usable,
                "label": label,
            })
        return entries, None
    except OSError as e:
        # Not logged here: the caller knows whether the listing is critical and
        # would otherwise write the same failure twice. Plain list_backups()
        # callers keep their old empty-list behaviour.
        return [], str(e)


def _read_backup_bytes(path: str, label: str) -> tuple[bool, bytes | None]:
    """Read a backup file so it can be restored.

    Returns ``(present, payload)``. ``present`` is False when the file does not
    exist. ``payload`` is None when the file exists but must not be restored:
    it is not valid JSON, or not a JSON object.
    """
    if not os.path.isfile(path):
        return False, None
    with open(path, "rb") as f:
        payload = f.read()
    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        _logger.error("Refusing to restore %s backup %s: %s", label, path, e)
        return True, None
    if not isinstance(data, dict):
        _logger.error(
            "Refusing to restore %s backup %s: JSON %s, not an object",
            label, path, type(data).__name__,
        )
        return True, None
    return True, payload


def _replace_live_files(settings_bytes: bytes | None, identity_bytes: bytes | None) -> None:
    """Install already-validated payloads through sibling temp files.

    Every byte is written to ``<target>.restore.tmp`` BEFORE the first live
    file is renamed into place, so a disk-full or permission error leaves both
    live files untouched instead of replacing settings and then failing on
    identity. Each rename is atomic, so a crash cannot leave a truncated live
    file behind.
    """
    pending: list[tuple[str, str]] = []
    try:
        if settings_bytes is not None:
            tmp_path = SETTINGS_PATH + ".restore.tmp"
            with open(tmp_path, "wb") as f:
                f.write(settings_bytes)
            pending.append((tmp_path, SETTINGS_PATH))
        if identity_bytes is not None:
            tmp_path = IDENTITY_PATH + ".restore.tmp"
            with open(tmp_path, "wb") as f:
                f.write(identity_bytes)
            pending.append((tmp_path, IDENTITY_PATH))
        for tmp_path, dest in pending:
            os.replace(tmp_path, dest)
    finally:
        for tmp_path, _dest in pending:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError as e:
                    _logger.debug(
                        f"Failed to clean up restore temp file {tmp_path}: {e}")


def restore_backup(ts_str: str) -> bool:
    """Restore settings and/or identity from a backup timestamp.

    Args:
        ts_str: Timestamp string like "20250101_120000" to restore.

    If both settings and identity backups exist for this timestamp,
    both are restored. Returns True if at least one file was restored.

    The CURRENT state is snapshotted first, so restoring a wrong or corrupt
    backup is itself undoable instead of destroying the only good copy. The
    source bytes are read BEFORE that snapshot: snapshots share the same
    filename scheme, so a same-second timestamp would otherwise overwrite the
    very backup being restored.

    Both sources are validated before either is written. Copying a corrupt
    backup over the live files would otherwise report success and only show up
    as "my settings reset themselves" at the next load.
    """
    try:
        settings_backup = os.path.join(SETTINGS_BACKUP_DIR, f"app_settings_{ts_str}.json")
        identity_backup = os.path.join(SETTINGS_BACKUP_DIR, f"user_identity_{ts_str}.json")

        settings_present, settings_bytes = _read_backup_bytes(settings_backup, "settings")
        identity_present, identity_bytes = _read_backup_bytes(identity_backup, "identity")
        if not settings_present and not identity_present:
            return False
        if (settings_present and settings_bytes is None) or (
            identity_present and identity_bytes is None
        ):
            # Restoring only the readable half would leave settings and identity
            # out of step, so refuse the pair and leave the live files alone.
            return False

        _snapshot_backups()
        _replace_live_files(settings_bytes, identity_bytes)

        reload()
        return True
    except OSError as e:
        _logger.error(f"Failed to restore backup {ts_str}: {e}")
        return False


def _coerce_identity_string_fields() -> None:
    """Replace non-string typed identity fields with the last known good value.

    The load path rejects these too, but only on the NEXT start -- by then the
    bad value is already on disk and live in CONFIG. Sanitising before the
    write means user_identity.json can never carry one in the first place.
    """
    for field in _IDENTITY_STRING_FIELDS:
        if isinstance(IDENTITY_CONFIG.get(field), str):
            continue
        fallback = CONFIG.get(field)
        if not isinstance(fallback, str):
            fallback = CONFIG_DEFAULTS.get(field, "")
        _logger.warning(
            "Identity field %r is %s, not a string; keeping %r",
            field, type(IDENTITY_CONFIG.get(field)).__name__, fallback,
        )
        IDENTITY_CONFIG[field] = fallback


def _sanitise_identity_for_save() -> None:
    """Make IDENTITY_CONFIG writable: coerce typed fields, drop junk values.

    An extra identity key holding a set or object would otherwise raise inside
    the dump and lose the whole identity save, the same way it would for
    settings. Unknown keys are preserved when they ARE serialisable.
    """
    _coerce_identity_string_fields()
    for key in list(IDENTITY_CONFIG.keys()):
        try:
            json.dumps(IDENTITY_CONFIG[key])
        except (TypeError, ValueError):
            _logger.warning(
                "Dropping identity key %r: %s value is not JSON-serialisable",
                key, type(IDENTITY_CONFIG[key]).__name__,
            )
            del IDENTITY_CONFIG[key]


def save_identity() -> bool:
    """Persist IDENTITY_CONFIG to user_identity.json.
    Snapshots both identity and settings files before overwriting.

    Returns True on success, False when the write failed (and the error was
    logged). Callers that show a "saved" confirmation must check it.
    """
    global _identity_load_error
    tmp_path = None
    try:
        _sanitise_identity_for_save()
        _snapshot_backups()

        # Remove marker while saving — gets re-written on success
        if os.path.isfile(SAVE_MARKER_PATH):
            try:
                os.remove(SAVE_MARKER_PATH)
            except OSError as e:
                _logger.debug(f"Could not remove save marker before identity save: {e}")

        # Atomic write: write to .tmp first, then rename to target.
        tmp_path = IDENTITY_PATH + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            json.dump(IDENTITY_CONFIG, f, indent=4)
        os.replace(tmp_path, IDENTITY_PATH)
        # The file now IS the live IDENTITY_CONFIG; a previous failed load is
        # no longer an accurate description of what is on disk.
        _identity_load_error = None
        for _k in ("name", "tone", "preferences", "background"):
            if _k in IDENTITY_CONFIG:
                CONFIG[_k] = IDENTITY_CONFIG[_k]

        _write_save_marker()
        return True
    except (OSError, json.JSONDecodeError, TypeError, ValueError) as e:
        # Clean up temp file if something went wrong
        _logger.error(f"Failed to save identity to {IDENTITY_PATH}: {e}")
        try:
            if tmp_path and os.path.exists(tmp_path):
                os.remove(tmp_path)
        except OSError as e2:
            _logger.debug(f"Failed to clean up temp file {tmp_path}: {e2}")
        return False


def export_backup(ts_str: str, export_path: str) -> bool:
    """Export a backup as a .zip file.

    Args:
        ts_str: Timestamp string like "20250101_120000".
        export_path: Full path to the .zip file to create.

    Returns True on success, False on failure.
    The zip contains app_settings_TIMESTAMP.json and/or
    user_identity_TIMESTAMP.json.

    The archive is written under a temporary name and renamed into place, so a
    failure part-way through (disk full, source deleted mid-write) cannot leave
    a half-written .zip at export_path that later looks like a real backup --
    and that import_backup() would then reject entry by entry.
    """
    tmp_path = None
    try:
        settings_src = os.path.join(SETTINGS_BACKUP_DIR, f"app_settings_{ts_str}.json")
        identity_src = os.path.join(SETTINGS_BACKUP_DIR, f"user_identity_{ts_str}.json")

        files_to_add = []
        if os.path.isfile(settings_src):
            files_to_add.append((settings_src, f"app_settings_{ts_str}.json"))
        if os.path.isfile(identity_src):
            files_to_add.append((identity_src, f"user_identity_{ts_str}.json"))

        if not files_to_add:
            return False

        tmp_path = f"{export_path}.tmp"
        with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as zf:
            for src_path, arc_name in files_to_add:
                zf.write(src_path, arc_name)
        os.replace(tmp_path, export_path)
        tmp_path = None
        return True
    except (
        OSError, zipfile.BadZipFile, zipfile.LargeZipFile,
        RuntimeError, NotImplementedError,
    ) as e:
        _logger.error(f"Failed to export backup {ts_str} to {export_path}: {e}")
        return False
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError as e:
                _logger.debug(f"Failed to clean up partial export {tmp_path}: {e}")


# An imported backup is a restore point, so a single entry is expected to be a
# small JSON file; anything larger is not a settings backup and is not read into
# memory (zf.read would otherwise load an arbitrarily large entry).
_IMPORT_ENTRY_MAX_BYTES = 8 * 1024 * 1024


def _importable_backup_kind(info: zipfile.ZipInfo) -> str | None:
    """Return ``"app_settings"``/``"user_identity"`` for an importable entry."""
    name = info.filename
    if info.is_dir() or not name.endswith(".json"):
        return None
    if name.startswith("app_settings_"):
        return "app_settings"
    if name.startswith("user_identity_"):
        return "user_identity"
    return None


def import_backup(import_path: str) -> str | None:
    """Import a .zip backup file into the backups directory with a fresh timestamp.

    Args:
        import_path: Full path to a .zip file created by export_backup().

    Returns the new timestamp string on success, or None on failure.
    The extracted files get a new timestamp so they appear as a new
    backup entry (rather than overwriting existing ones).

    The destination name never comes from the archive, so a crafted path cannot
    escape the backup directory. The CONTENT is still untrusted, so each entry
    must parse as a JSON object before it is written: otherwise a foreign or
    corrupt zip becomes a listed backup that only fails when someone restores it
    over their live settings.
    """
    import_temps: list[str] = []
    try:
        if not os.path.isfile(import_path):
            return None

        os.makedirs(SETTINGS_BACKUP_DIR, exist_ok=True)
        new_ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        extracted_count = 0
        seen_kinds: set[str] = set()

        with zipfile.ZipFile(import_path, "r") as zf:
            for info in zf.infolist():
                kind = _importable_backup_kind(info)
                if kind is None:
                    continue
                if info.file_size > _IMPORT_ENTRY_MAX_BYTES:
                    _logger.warning(
                        "Skipping backup entry %r: %d bytes exceeds the import limit",
                        info.filename, info.file_size,
                    )
                    continue
                dest = os.path.join(SETTINGS_BACKUP_DIR, f"{kind}_{new_ts}.json")
                if kind in seen_kinds:
                    # Two entries of the same kind in ONE archive: keep the first
                    # and say so. A file already on disk at this timestamp is not
                    # a duplicate -- a same-second save/import is normal and the
                    # archive's own copy is the one to keep.
                    _logger.warning(
                        "Skipping duplicate backup entry %r; an earlier %s entry was kept",
                        info.filename, kind,
                    )
                    continue
                seen_kinds.add(kind)
                try:
                    payload = zf.read(info)
                except (zipfile.BadZipFile, RuntimeError, NotImplementedError, zlib.error) as e:
                    # Encrypted or unsupported-compression entry (RuntimeError).
                    _logger.warning("Skipping unreadable backup entry %r: %s", info.filename, e)
                    continue
                try:
                    data = json.loads(payload)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    _logger.warning("Skipping backup entry %r: not valid JSON", info.filename)
                    continue
                if not isinstance(data, dict):
                    _logger.warning(
                        "Skipping backup entry %r: JSON %s, not an object",
                        info.filename, type(data).__name__,
                    )
                    continue
                dest_tmp = dest + ".import.tmp"
                import_temps.append(dest_tmp)
                with open(dest_tmp, "wb") as f:
                    f.write(payload)
                os.replace(dest_tmp, dest)
                extracted_count += 1

        return new_ts if extracted_count > 0 else None
    except (
        OSError, zipfile.BadZipFile, zipfile.LargeZipFile,
        RuntimeError, NotImplementedError, zlib.error,
    ) as e:
        _logger.error(f"Failed to import backup from {import_path}: {e}")
        return None
    finally:
        for tmp_path in import_temps:
            if os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError as e:
                    _logger.debug(
                        f"Failed to clean up import temp file {tmp_path}: {e}")


def reload() -> None:
    _load_settings(force=True)
    _load_identity()
    _load_personas()

_load_dotenv()
_load_settings()
_load_identity()
_load_personas()
