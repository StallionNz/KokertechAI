"""
app_core.py — KokertechAI Dashboard entry point.
Refactored: orchestrates mixins from app_ui, app_hotkeys, app_plugins, app_lifecycle.
"""
import os
import sys
import time
import threading
import sqlite3

from utils.tls_guard import reserve_pyarrow_tls_slots

reserve_pyarrow_tls_slots()

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QMainWindow, QMessageBox

from kokertechController import KokertechController
from logging_config import get_logger
from config import (
    CONFIG, WORKSPACE_DIR, check_last_save_integrity, integrity_issue_messages,
    restore_backup,
)
from copilot_features import VoiceOutput

# Tab mixins
from tabs import (
    WorkspaceTabMixin, NeuralGraphTabMixin, SettingsTabMixin,
    CognitiveAgencyTabMixin, RLHFTrainerTabMixin, DocumentPipelineTabMixin,
    WorkflowTabMixin, ComputerUseTabMixin, HealthTabMixin, GitTrackerTabMixin,
    ChatHistoryTabMixin, ThemeBuilderTabMixin, RagTabMixin,
    SessionBrowserTabMixin, WebViewTabMixin, SessionLogTabMixin,
    SessionJournalTabMixin, MemoryBrowserTabMixin,
    ScheduledActionsTabMixin, PluginStoreTabMixin,
    PersonaABTestingTabMixin, MCPClientTabMixin,
    ToolAuditTabMixin, ProgressTabMixin,
    DashboardContext,
)

# New app mixins
from app_ui import AppUIMixin
from app_hotkeys import AppHotkeysMixin
from app_plugins import AppPluginMixin
from app_lifecycle import AppLifecycleMixin

logger = get_logger(name="AppCore")


class KokertechDashboard(
    QMainWindow,
    # UI & Interaction
    AppUIMixin,
    AppHotkeysMixin,
    AppPluginMixin,
    AppLifecycleMixin,
    # Tab mixins
    WorkspaceTabMixin, NeuralGraphTabMixin, SettingsTabMixin,
    CognitiveAgencyTabMixin, RLHFTrainerTabMixin, DocumentPipelineTabMixin,
    WorkflowTabMixin, ComputerUseTabMixin, HealthTabMixin, GitTrackerTabMixin,
    ChatHistoryTabMixin, RagTabMixin, SessionBrowserTabMixin,
    ThemeBuilderTabMixin, WebViewTabMixin,
    SessionLogTabMixin, SessionJournalTabMixin, ProgressTabMixin,
    MemoryBrowserTabMixin, ScheduledActionsTabMixin, PluginStoreTabMixin,
    PersonaABTestingTabMixin, MCPClientTabMixin, ToolAuditTabMixin,
):
    """Main KokertechAI desktop dashboard window.

    Coordinates core lifecycle, themes, and tab mixins via shared ``self.ctx``
    (``DashboardContext``) and ``ContextAwareTabMixin`` composition boundaries.
    """
    audit_signal = pyqtSignal(str)

    def __init__(self):
        super().__init__()
        self._init_core_components()
        self._init_ui_and_state()
        self._init_timers()
        self._init_async_and_deferred_tasks()
        self._init_startup_checks()

        self.file_logger.info("Dashboard initialized")

    def _init_core_components(self):
        """Initialize core non-UI components like controller, logger, etc."""
        self.controller = KokertechController()
        self.file_logger = get_logger(name="Dashboard")
        self.audit_signal.connect(self.log_to_audit)
        self.ctx = DashboardContext(
            controller=self.controller,
            file_logger=self.file_logger,
            log_to_audit=self.log_to_audit,
            audit_signal=self.audit_signal,
            config=CONFIG,
            restore_chat_input=self._restore_chat_input_bridge,
            switch_tab=lambda idx: self.tabs.setCurrentIndex(idx) if hasattr(self, "tabs") else None,
        )
        self.active_threads = []
        self._lock = threading.Lock()
        self.tts_enabled = CONFIG.get("tts_enabled", True)
        self.voice_output = VoiceOutput()

        self.file_logger.info(
            f"[Startup] Config + vault initialised: "
            f"provider={CONFIG.get('active_provider', '?')}, "
            f"vault={self.controller.workspace}\\kokertech_vault.db"
        )

    def _restore_chat_input_bridge(self, text: str) -> None:
        """Composition bridge allowing tabs to restore chat text without direct widget coupling."""
        if hasattr(self, "txt_input"):
            self.txt_input.setPlainText(text)
            self.txt_input.setFocus()
        if hasattr(self, "tabs"):
            self.tabs.setCurrentIndex(0)

    def _prewarm_model(self):
        """Pre-warm the AI model in a daemon thread at startup.

        Loads the configured GGUF model in a background thread so it's ready
        before the user sends their first message.  Without this, the first
        chat message pays a 5-30s cold-start penalty while llama.cpp loads
        the model from disk.

        Logs progress to ``execution_log.txt`` so startup behaviour is
        auditable without needing the GUI to be fully painted.

        No hardcoded default (config change 2026-09): when no model has
        been explicitly applied (CONFIG["model_file"] empty) the pre-warm
        is skipped with a neutral status — the user must pick a model in
        Settings → ⚡ Apply. An applied selection persists and pre-warms
        on subsequent starts as before.
        """
        def _load_in_background():
            try:
                from ai_base import get_provider
                self.file_logger.info("[Pre-warm] Resolving model provider …")
                self._set_model_status("🔵 Loading model…", "#3B82F6")
                provider = get_provider(name="local_llm")
                target_model = (
                    (provider.model_file or "").strip()
                    or (CONFIG.get("model_file", "") or "").strip()
                    or (CONFIG.get("model_name", "") or "").strip()
                )
                if not target_model:
                    # No default model (config change 2026-09): startup must
                    # NOT auto-load anything. The user explicitly picks a
                    # model in Settings → ⚡ Apply; an applied selection
                    # persists in CONFIG and pre-warms as before.
                    self.file_logger.info(
                        "[Pre-warm] No model selected — skipping auto-load "
                        "(user must pick one in Settings)"
                    )
                    self._set_model_status("⚪ No model selected", "#9CA3AF")
                    return
                if not (provider.model_file or "").strip():
                    provider.model_file = target_model

                start = time.time()
                prewarm_fn = getattr(provider, "prewarm", None)
                if callable(prewarm_fn):
                    ok, elapsed = prewarm_fn(target_model)
                elif callable(getattr(provider, "is_loaded", None)) and provider.is_loaded():
                    self.file_logger.info("[Pre-warm] Model already loaded — skipping")
                    self._set_model_status("🟢 Model ready", "#10B981")
                    if hasattr(self, "refresh_model_status_ui"):
                        from utils.qt_dispatch import run_on_main_thread
                        run_on_main_thread(self.refresh_model_status_ui)
                    return
                elif callable(getattr(provider, "swap_model", None)):
                    self.file_logger.info(
                        f"[Pre-warm] Loading model: {os.path.basename(target_model)} …"
                    )
                    res = provider.swap_model(target_model)
                    if not isinstance(res, dict):
                        res = {"ok": bool(res)}
                    elapsed = float(res.get("load_time_ms", 0) or 0) / 1000.0
                    if elapsed <= 0:
                        elapsed = time.time() - start
                    ok = bool(res.get("ok", False))
                    if not ok and "not found" in str(res.get("error", "")).lower():
                        self.file_logger.warning(
                            f"[Pre-warm] Model file not found: {target_model} "
                            f"(searched in {getattr(provider, 'models_dir', '')})"
                        )
                        self._set_model_status("❌ Model file not found", "#EF4444")
                        return
                else:
                    self.file_logger.warning("[Pre-warm] Provider does not support prewarm/swap_model")
                    return

                if ok:
                    self.file_logger.info(
                        f"[Pre-warm] Model loaded in {elapsed:.1f}s "
                        f"(ctx={getattr(provider, 'configured_n_ctx', 0)}, "
                        f"gpu={getattr(provider, 'n_gpu_layers', 0)})"
                    )
                    self._set_model_status(
                        f"🟢 Model ready ({elapsed:.1f}s)", "#10B981"
                    )
                    if hasattr(self, "refresh_model_status_ui"):
                        from utils.qt_dispatch import run_on_main_thread
                        run_on_main_thread(self.refresh_model_status_ui)
                else:
                    self.file_logger.error(
                        f"[Pre-warm] Failed to load model after {elapsed:.1f}s"
                    )
                    self._set_model_status("❌ Model load failed", "#EF4444")
            except (RuntimeError, ValueError, TypeError, OSError, AttributeError, ImportError) as e:
                self.file_logger.error(f"[Pre-warm] Unexpected error: {e}")
                self._set_model_status(f"❌ {e}"[:60], "#EF4444")

        def _prewarm_embeddings():
            try:
                from memory_vault import _get_model
                _get_model()
                self.file_logger.info("[Pre-warm] Embedding model pre-warmed successfully")
            except (ImportError, RuntimeError, OSError, ValueError) as emb_err:
                self.file_logger.debug(f"[Pre-warm] Embedding pre-warm non-fatal: {emb_err}")

        threading.Thread(target=_load_in_background, daemon=True, name="prewarm-model").start()
        threading.Thread(target=_prewarm_embeddings, daemon=True, name="prewarm-embeddings").start()

    def _init_ui_and_state(self):
        """Initialize UI, window geometry, theme, and other UI-related state."""
        self.init_ui()

        # Set window icon
        from config import _resolve_bundled_dir
        ws_icon = os.path.join(getattr(self.controller, "workspace", WORKSPACE_DIR), "kokertech.ico")
        icon_path = ws_icon if os.path.exists(ws_icon) else _resolve_bundled_dir("kokertech.ico")
        if os.path.exists(icon_path):
            self.setWindowIcon(QIcon(icon_path))

        self._restore_window_geometry()
        # Defer clamping until after show() for reliability
        QTimer.singleShot(0, self._clamp_window_to_screen)

        self.apply_theme(CONFIG.get("active_theme", "Cyberpunk (Default)"))
        self._load_chat_history()
        self._show_welcome_card_if_empty()

        if CONFIG.get("always_on_top", False):
            self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
            self.show()

    def _init_timers(self):
        """Set up and start all background timers."""
        self.setup_vram_monitor()
        self.setup_cleanup_timer()
        self.setup_consolidation_timer()
        self.setup_model_prewarm()

        _armed = [
            _n for _n in (
                "vram_timer", "cleanup_timer",
                "consolidation_timer", "daily_summary_timer",
            )
            if getattr(self, _n, None) is not None
        ]
        self.file_logger.info(
            f"[Startup] Timers armed: {len(_armed)}/4 "
            f"({','.join(_armed)})"
        )

    def _init_async_and_deferred_tasks(self):
        """Initialize tasks that run asynchronously or are deferred."""
        self._prewarm_model()
        self.setup_mcp_client()
        self.file_logger.info(
            "[Startup] MCP client init scheduled "
            "(count reported async from background thread)"
        )

        # Defer tasks that might block or require an active event loop
        QTimer.singleShot(0, self._deferred_init_dashboard)

        self.file_logger.log_session_start()

        try:
            from notifications import get_notification_manager
            self.notification_manager = get_notification_manager(parent=self)
            if self.notification_manager:
                self.notification_manager.initialize()
        except (ImportError, RuntimeError, OSError, ValueError, TypeError, AttributeError) as e:
            self.file_logger.debug(f"Notification init skipped: {e}")

    def _init_startup_checks(self):
        """Run onboarding for first-time users or check save integrity."""
        def _safe_onboarding():
            try:
                self._run_onboarding_or_show()
            except RuntimeError:
                pass  # silent-catch audit: intentional — dashboard already deleted

        try:
            from onboarding_wizard import is_first_run
            if CONFIG.get("mock_mode", False):
                # Headless smoke/mock runs (KOKERTECH_MOCK_MODE=1) must never open
                # the modal first-run wizard: its exec() waits for input that never
                # arrives, so the frozen-bundle smoke test hangs in a pristine
                # workspace until the timeout kills it.
                self.file_logger.info("[Startup] Onboarding skipped (mock mode)")
                QTimer.singleShot(200, self._check_save_integrity)
            elif is_first_run():
                self.file_logger.info(
                    "[Startup] Onboarding wizard scheduled (first run detected)"
                )
                self.hide()
                QTimer.singleShot(100, _safe_onboarding)
            else:
                self.file_logger.info(
                    "[Startup] Save-integrity check scheduled "
                    "(non-first-run path)"
                )
                QTimer.singleShot(200, self._check_save_integrity)
        except (ImportError, RuntimeError, OSError, ValueError, TypeError, AttributeError) as e:
            self.file_logger.debug(f"Onboarding check skipped: {e}")
            self.file_logger.info(
                "[Startup] Save-integrity check scheduled "
                "(onboarding check errored)"
            )
            QTimer.singleShot(200, self._check_save_integrity)

    # closeEvent, moveEvent, and resizeEvent must be defined on
    # KokertechDashboard to override QMainWindow/QWidget in the MRO.
    def moveEvent(self, event):
        QMainWindow.moveEvent(self, event)
        self._schedule_geometry_save()

    def resizeEvent(self, event):
        QMainWindow.resizeEvent(self, event)
        self._schedule_geometry_save()

    def closeEvent(self, event):
        AppLifecycleMixin.closeEvent(self, event)

    def _deferred_init_dashboard(self):
        """Deferred initialisation that runs after the event loop starts.
        Called once via QTimer.singleShot(0) at the end of __init__().
        Performs hotkey registration, API startup, and discovery probe which can block or hang
        before the Qt event loop is running.
        """
        self.apply_hotkey()
        if CONFIG.get("auto_start_api", False):
            self.startup_api_check()
        if CONFIG.get("discovery_probe_on_startup", False):
            self.setup_discovery_probe(self)
        if CONFIG.get("fts_rebuild_on_start", False):
            try:
                import vault.search
                vault.search.init_search()
            except (sqlite3.Error, OSError, ValueError, RuntimeError, TypeError) as e:
                self.file_logger.warning(f"Deferred FTS index rebuild failed: {e}")

    def _run_onboarding_or_show(self):
        try:
            from onboarding_wizard import run_onboarding
            run_onboarding(self)
        except (ImportError, RuntimeError, OSError, ValueError, TypeError, AttributeError) as e:
            # Silent-catch audit convention: a failed onboarding run must leave a
            # breadcrumb. Severity `warning` -- the app deliberately continues to
            # the dashboard, but the wizard did not run. Module-level logger (not
            # self.file_logger): tests construct instances via __new__.
            logger.warning(f"Onboarding wizard failed, continuing to dashboard: {e}")
        self.show()
        self.raise_()
        self.activateWindow()
        # Re-clamp after show() — onboarding may have resized or the
        # deferred clamp from __init__ may have fired while hidden.
        self._clamp_window_to_screen()
        # Ensure welcome card is present if user skipped onboarding model load
        self._show_welcome_card_if_empty()
        # Run integrity check after onboarding completes
        self._check_save_integrity()

    def _check_save_integrity(self):
        """Check if the last save completed successfully.
        If files are corrupt (interrupted save), prompt to restore from backup.
        Runs 200ms after init so the UI is fully ready for dialogs.
        """
        # Guard: tests sometimes construct KokertechDashboard via __new__ (no QObject init),
        # so even getattr() can raise "super-class __init__ was never called".
        # Also guard against timers firing after closeEvent.
        try:
            if getattr(self, '_shutting_down', False):
                return
        except RuntimeError:
            return
        try:
            result = check_last_save_integrity()
            if result["ok"]:
                return

            # Build a descriptive error message. A file that failed to LOAD is
            # not necessarily corrupt, and the shared helper says which is which.
            issues = integrity_issue_messages(result)

            msg = (
                "The previous session may have crashed while saving.\n\n"
                "Issues detected:\n" + "\n".join(f"  • {i}" for i in issues) + "\n\n"
            )

            if result["backups_available"]:
                msg += (
                    f"A backup from {result['latest_backup_label']} is available.\n"
                    "Would you like to restore it now?"
                )
                reply = QMessageBox.question(
                    self, "Save Integrity Warning",
                    msg + "\n\nChoose Yes to restore from backup, or No to continue with current (possibly broken) files.",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.Yes,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    success = restore_backup(result["latest_backup_ts"])
                    if success:
                        QMessageBox.information(
                            self, "Backup Restored",
                            f"Settings restored from {result['latest_backup_label']}.\n\n"
                            "The UI has been refreshed with the restored values."
                        )
                        self.file_logger.info(
                            f"Auto-restored from backup after crash: {result['latest_backup_ts']}"
                        )
                        # Sync UI to reflect restored config
                        if hasattr(self, '_sync_ui_from_config'):
                            self._sync_ui_from_config()
                    else:
                        QMessageBox.critical(
                            self, "Restore Failed",
                            "Could not restore from backup. The backup files may be missing or corrupt."
                        )
            else:
                msg += (
                    "No backups are available.\n"
                    "The app will continue but some settings may not load correctly.\n"
                    "You can manually fix these files or delete them to start fresh."
                )
                QMessageBox.warning(self, "Save Integrity Warning", msg)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as e:
            self.file_logger.debug(f"Save integrity check error: {e}")


_MAX_CRASH_LOG_BYTES = 1_048_576  # 1 MiB rotation cap per crash log


def _crash_log_candidate_dirs(source_file: str) -> tuple[str, ...]:
    """Return writable candidate directories for crash.log, avoiding frozen _MEI*."""
    import tempfile
    if getattr(sys, "frozen", False):
        local_app_data = os.path.join(
            os.environ.get("LOCALAPPDATA") or os.path.expanduser("~") or tempfile.gettempdir(),
            "KokertechAI",
        )
        return (WORKSPACE_DIR, local_app_data, tempfile.gettempdir())
    return (os.path.dirname(os.path.abspath(source_file)), tempfile.gettempdir())


def _write_crash_log(
    exc_type,
    exc_value,
    exc_traceback,
    candidate_dirs=None,
    thread=None,
    max_bytes: int = _MAX_CRASH_LOG_BYTES,
) -> bool:
    """Append an exception traceback to a bounded-size crash.log with tempdir fallback."""
    import traceback
    from datetime import datetime, timezone

    ts = datetime.now(timezone.utc).isoformat()
    dirs = candidate_dirs if candidate_dirs is not None else _crash_log_candidate_dirs(__file__)
    header = (
        f"\n--- FATAL EXCEPTION ({ts}) [thread={getattr(thread, 'name', thread)}] ---\n"
        if thread is not None
        else f"\n--- FATAL EXCEPTION ({ts}) ---\n"
    )
    for target_dir in dirs:
        try:
            os.makedirs(target_dir, exist_ok=True)
            crash_log = os.path.join(target_dir, "crash.log")
            if os.path.exists(crash_log) and os.path.getsize(crash_log) > max_bytes:
                backup = crash_log + ".1"
                try:
                    os.replace(crash_log, backup)
                except OSError:
                    logger.debug("Crash log rotation failed; truncating in place", exc_info=True)
                    with open(crash_log, "w", encoding="utf-8") as f:
                        f.write("")
            with open(crash_log, "a", encoding="utf-8") as f:
                f.write(header)
                traceback.print_exception(exc_type, exc_value, exc_traceback, file=f)
            return True
        except OSError as err:
            logger.debug("Failed to write crash.log in %s: %s", target_dir, err)
            continue
    return False


def _fatal_exception_handler(exc_type, exc_value, exc_traceback, candidate_dirs=None):
    """Log fatal uncaught exceptions to crash.log and prevent PyQt6 qFatal abort."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_traceback)
        return
    _write_crash_log(
        exc_type,
        exc_value,
        exc_traceback,
        candidate_dirs=candidate_dirs if candidate_dirs is not None else _crash_log_candidate_dirs(__file__),
    )
    sys.__excepthook__(exc_type, exc_value, exc_traceback)


def _thread_exception_handler(args, candidate_dirs=None):
    """Log uncaught background thread exceptions to crash.log."""
    exc_type = getattr(args, "exc_type", None)
    if exc_type is not None and issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
        return
    _write_crash_log(
        exc_type,
        getattr(args, "exc_value", None),
        getattr(args, "exc_traceback", None),
        candidate_dirs=candidate_dirs if candidate_dirs is not None else _crash_log_candidate_dirs(__file__),
        thread=getattr(args, "thread", None),
    )
    orig_hook = getattr(threading, "__excepthook__", None)
    if callable(orig_hook):
        orig_hook(args)


def install_exception_hooks(sys_hook=None, thread_hook=None) -> None:
    """Register sys.excepthook and threading.excepthook for runtime entry points."""
    sys.excepthook = sys_hook or _fatal_exception_handler
    threading.excepthook = thread_hook or _thread_exception_handler


if __name__ == "__main__":
    install_exception_hooks()
    from PyQt6.QtGui import QGuiApplication
    if hasattr(QGuiApplication, "setHighDpiScaleFactorRoundingPolicy"):
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
        )
    app = QApplication(sys.argv)
    window = KokertechDashboard()
    window.show()
    sys.exit(app.exec())
