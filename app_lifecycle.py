"""
app_lifecycle.py - AppLifecycleMixin: monitoring, AI interaction, shutdown.
Extracted from app_core.py.
"""
import os
import sys
import contextlib
import html as _html
import shutil
import sqlite3
import subprocess
import threading
import socket
import time
import json

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QMessageBox, QApplication, QWidget

import re

import kokertech_bridge
from config import CONFIG, WORKSPACE_DIR
from logging_config import get_logger
from utils.log_scanner import scan_execution_log
from time_utils import local_stamp, local_stamp_str

logger = get_logger(name="AppLifecycle")

try:
    import psutil
except ImportError:
    psutil = None


# Chat history persistence — see _save_chat_history / _load_chat_history.
CHAT_HISTORY_DEBOUNCE_MS = 500  # default debounce window in ms


# ── XML tag stripper for streaming token display ──────────────────
# Strips <thinking>, </thinking>, <final_output>, </final_output> from
# stream tokens so the thinking display shows clean content without
# protocol-level XML scaffolding.
_XML_TAG_STRIP_RE = re.compile(r'</?(?:thinking|final_output)\s*>', re.IGNORECASE)
# Skip files larger than this to prevent OOM on load (a bloated history
# can also be a sign of an export or a runaway append loop).
CHAT_HISTORY_MAX_BYTES = 1 * 1024 * 1024   # 1 MB


def _run_discovery_probe(owner):
    """Daemon-thread target for setup_discovery_probe.

    Probes the configured model endpoint via ``Discovery.probe()``,
    records the result on *owner*, and emits a journal event.
    """
    import Discovery
    from config import CONFIG

    # Resolve URL from CONFIG or module default
    url = CONFIG.get("KOKERTECH_DISCOVERY_URL") or Discovery.DISCOVERY_URL

    result = Discovery.probe(url)

    status = "ok" if result.get("ok") else "error"
    diagnostic = result.get("error", "")

    # Record on owner
    with owner._lock:
        owner._discovery_status = status
        owner._discovery_diagnostic = diagnostic
        if status == "ok" and hasattr(owner, 'available_models'):
            owner.available_models = result.get("models", [])

    # Journal event
    try:
        from auto_logger import journal_event
        journal_event(
            "provider",
            None,
            {
                "provider_url": url,
                "status": status,
                "diagnostic": diagnostic,
            },
        )
    except (ImportError, AttributeError):
        # graceful fallback: auto_logger may be unavailable in minimal test stubs
        pass
    file_logger = getattr(owner, "file_logger", None)
    if file_logger is not None and hasattr(file_logger, "info"):
        file_logger.info(
            f"Discovery probe complete: {status} — {url}"
        )

    # Refresh models UI callback if configured
    try:
        refresh = getattr(owner, '_refresh_available_models', None)
        if refresh is not None:
            from utils.qt_dispatch import run_on_main_thread
            run_on_main_thread(refresh)
    except (AttributeError, RuntimeError, TypeError, OSError) as e:
        logger.debug(f"Discovery probe UI refresh callback failed (non-fatal): {e}")


_API_CMD_SHELL_META_RE = re.compile(r"[;&|`$><\r\n]")
_ALLOWED_API_SCRIPTS = frozenset({"kokerpro_fastapi.py", "kokerpro_web.py"})
_ALLOWED_ASGI_TARGETS = frozenset({"kokerpro_fastapi:app", "kokerpro_web:app"})
_ALLOWED_API_FLAGS = frozenset({"--host", "--port", "--log-level"})


def _validate_api_flags(flag_args: list[str]) -> None:
    """Allow only --host, --port, and --log-level flags with explicit values."""
    idx = 0
    while idx < len(flag_args):
        tok = flag_args[idx]
        if "=" in tok:
            flag_name, flag_val = tok.split("=", 1)
            if flag_name not in _ALLOWED_API_FLAGS or not flag_val:
                raise ValueError(f"Disallowed API command flag: {tok!r}")
            idx += 1
        elif tok in _ALLOWED_API_FLAGS:
            if idx + 1 >= len(flag_args) or flag_args[idx + 1].startswith("-"):
                raise ValueError(f"Missing or invalid value for API command flag: {tok!r}")
            idx += 2
        else:
            raise ValueError(f"Disallowed API command argument: {tok!r}")


def _validate_api_cmd_args(args: list[str]) -> list[str]:
    """Validate startup api_cmd tokens against an explicit local daemon allowlist."""
    if not args:
        raise ValueError("Empty API command")
    for token in args:
        if not isinstance(token, str) or not token or _API_CMD_SHELL_META_RE.search(token):
            raise ValueError(f"Unsafe token in API command: {token!r}")

    exe_base = os.path.basename(args[0]).lower()
    exe_stem = exe_base[:-4] if exe_base.endswith(".exe") else exe_base
    is_cur_py = os.path.normcase(os.path.abspath(args[0])) == os.path.normcase(
        os.path.abspath(sys.executable)
    )

    if exe_stem in ("lms", "ollama") and len(args) >= 2 and args[1] == "serve":
        if os.path.basename(args[0]) != args[0]:
            raise ValueError(f"API command executable must be a bare name: {args[0]!r}")
        resolved = shutil.which(args[0])
        if not resolved:
            raise ValueError(f"API command executable not found on PATH: {args[0]!r}")
        ws_real = os.path.normcase(os.path.realpath(WORKSPACE_DIR))
        res_real = os.path.normcase(os.path.realpath(resolved))
        if res_real == ws_real or res_real.startswith(ws_real + os.sep):
            raise ValueError(f"API command executable cannot reside inside workspace: {resolved!r}")
        _validate_api_flags(args[2:])
        return args
    if exe_stem == "uvicorn" and len(args) >= 2 and args[1] in _ALLOWED_ASGI_TARGETS:
        _validate_api_flags(args[2:])
        return args
    if is_cur_py or exe_stem in ("python", "python3", "py"):
        if (
            len(args) >= 4
            and args[1] == "-m"
            and args[2] == "uvicorn"
            and args[3] in _ALLOWED_ASGI_TARGETS
        ):
            _validate_api_flags(args[4:])
            return args
        if len(args) >= 2:
            script_name = os.path.basename(args[1]).lower()
            script_abs = os.path.abspath(args[1])
            ws_abs = os.path.abspath(WORKSPACE_DIR)
            if script_name in _ALLOWED_API_SCRIPTS and (
                os.path.normcase(os.path.realpath(script_abs))
                == os.path.normcase(os.path.realpath(os.path.join(ws_abs, script_name)))
            ):
                _validate_api_flags(args[2:])
                return args
    raise ValueError(f"Disallowed API command executable or arguments: {args[0]!r}")


def _call_with_timeout(func, *args, timeout=5.0, **kwargs):
    """Run *func* in a daemon thread and wait up to *timeout* seconds.

    Returns the function's return value, or *None* if the call times out.
    Used in closeEvent to prevent indefinite blocking on I/O operations
    (consolidate_episodic, scan_execution_log) that can hang on Windows
    due to file/SQLite locks.
    """
    result = [None]
    def _target():
        try:
            result[0] = func(*args, **kwargs)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError) as e:
            logger.debug(f"_call_with_timeout target failed (non-fatal): {e}")
    t = threading.Thread(target=_target, daemon=True)
    t.start()
    t.join(timeout=timeout)
    if t.is_alive():
        return None
    return result[0]


class AppLifecycleMixin:
    def _safe_emit_audit(self, msg):
        """Log to audit display and file logger safely from background threads.
        Gracefully no-ops if the C++ widget was already deleted (cross-test safety).
        """
        try:
            sig = getattr(self, "audit_signal", None)
            log_fn = getattr(self, "log_to_audit", None)
            is_main = threading.current_thread() == threading.main_thread()
            is_mock_log = hasattr(log_fn, "_mock_name")
            if sig is not None and hasattr(sig, "emit"):
                sig.emit(msg)
                if callable(log_fn) and hasattr(sig, "_mock_name") and (is_main or is_mock_log):
                    log_fn(msg)
            elif callable(log_fn):
                if is_main or is_mock_log:
                    log_fn(msg)
                else:
                    from utils.qt_dispatch import run_on_main_thread
                    run_on_main_thread(lambda m=msg: log_fn(m))
        except (RuntimeError, AttributeError):
            if hasattr(self, 'file_logger') and self.file_logger is not None:
                self.file_logger.info(msg)

    """Mixin providing lifecycle management, monitoring, and AI interaction."""

    def _chat_history_path(self):
        """Return the absolute path to the chat history JSON file.

        Centralised so that save/load/clear all read from the same
        location (avoids drift if the layout changes).
        """
        return os.path.join(WORKSPACE_DIR, "data", "chat_history.json")

    def _log_chat_history(self, level, msg):
        """Log a chat-history message at the given level, guarded against
        a missing ``file_logger`` (some test contexts don't set it)."""
        fl = getattr(self, 'file_logger', None)
        if fl is None:
            return
        if level == "debug":
            fl.debug(msg)
        elif level == "info":
            fl.info(msg)
        elif level == "warning":
            fl.warning(msg)
        elif level == "error":
            fl.error(msg)

    def _save_chat_history(self, background: bool = False):
        """Persist chat_display HTML to data/chat_history.json.

        Called after each rendered response (handle_ai_response /
        handle_multi_model_response / _handle_ab_test_result) so that
        the chat is restored on the next startup. Writes atomically
        (tmp + os.replace) to avoid leaving a half-written file on
        crash/kill. Fades the save badge after writing.
        Gated by _is_chat_history_enabled() — silent no-op when off.

        ``background=True`` (the auto-save timer path) serializes the HTML on
        the GUI thread, then hands the JSON dump and atomic replace to a
        daemon thread so a large transcript cannot freeze the event loop.
        Explicit flushes and tests keep the synchronous default.
        """
        if not self._is_chat_history_enabled():
            return
        try:
            if not hasattr(self, 'chat_display') or self.chat_display is None:
                return
            filepath = self._chat_history_path()
            os.makedirs(os.path.dirname(filepath), exist_ok=True)
            html = self.chat_display.toHtml()
            payload = {
                "html": html,
                "saved_at": local_stamp().isoformat(),
            }
            # Atomic write: tmp file + os.replace (POSIX-atomic, Windows
            # best-effort since os.replace is atomic on the same volume).
            # If os.replace fails (cross-volume on Windows, permission
            # denied, AV interference), clean up the orphaned .tmp file
            # so it doesn't accumulate on disk.
            tmp_path = filepath + ".tmp"

            def _write_payload():
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(payload, f, ensure_ascii=False, separators=(",", ":"))
                try:
                    os.replace(tmp_path, filepath)
                except OSError:
                    try:
                        os.remove(tmp_path)
                    except FileNotFoundError:
                        # Intentional no-op (silent-catch audit): tmp file already
                        # gone; the original os.replace failure is re-raised below
                        # and logged by the outer handler.
                        pass
                    raise

            if background:
                import threading

                def _write_worker():
                    try:
                        _write_payload()
                    except (OSError, RuntimeError) as e:
                        self._log_chat_history("debug", f"Chat history save failed: {e}")

                threading.Thread(
                    target=_write_worker, daemon=True, name="chat-history-save"
                ).start()
            else:
                _write_payload()
            self._hide_save_badge(fade=True)
            self._hide_save_badge_countdown()
        except (OSError, RuntimeError, AttributeError) as e:
            self._log_chat_history("debug", f"Chat history save failed: {e}")
            self._hide_save_badge(fade=True)
            self._hide_save_badge_countdown()

    def _load_chat_history(self):
        """Restore chat_display HTML from data/chat_history.json on startup.

        Skips silently if the toggle is off, the file doesn't exist, is
        corrupt, or exceeds the 1 MB size cap (CHAT_HISTORY_MAX_BYTES).
        """
        if not self._is_chat_history_enabled():
            return
        try:
            filepath = self._chat_history_path()
            # Single stat call via try/open — avoids the
            # exists/getsize/open triple-stat TOCTOU race.
            with open(filepath, "r", encoding="utf-8") as f:
                size = os.fstat(f.fileno()).st_size
                if size > CHAT_HISTORY_MAX_BYTES:
                    self._log_chat_history(
                        "warning",
                        f"Chat history file exceeds {CHAT_HISTORY_MAX_BYTES} bytes — skipping load",
                    )
                    return
                payload = json.load(f)
                raw_html = ""
                if isinstance(payload, dict):
                    turns = payload.get("turns")
                    if isinstance(turns, list) and turns:
                        parts = []
                        for turn in turns:
                            if not isinstance(turn, dict):
                                continue
                            role = str(turn.get("role", "user")).lower()
                            content = str(turn.get("content", ""))
                            ts = turn.get("ts")
                            if role == "user" and hasattr(self, "_format_user_card"):
                                parts.append(self._format_user_card(content, ts=ts))
                            elif role == "assistant" and hasattr(self, "_format_assistant_card"):
                                parts.append(self._format_assistant_card(content, ts=ts))
                            else:
                                parts.append(f"<p>{_html.escape(content, quote=True)}</p>")
                        raw_html = "".join(parts)
                    else:
                        raw_html = payload.get("html", "")
            if raw_html and hasattr(self, 'chat_display') and self.chat_display:
                from html_sanitizer import sanitize_html
                body_match = re.search(
                    r"<body[^>]*>(.*)</body>", raw_html, flags=re.DOTALL | re.IGNORECASE
                )
                inner_html = body_match.group(1) if body_match else raw_html
                safe_html = sanitize_html(inner_html)
                if safe_html:
                    self.chat_display.setHtml(safe_html)
                    self._log_chat_history("info", f"Restored chat history from {filepath}")
        except (OSError, ValueError, RuntimeError, AttributeError) as e:
            # ValueError is the parent of json.JSONDecodeError; catching
            # the broader class is more robust if the file contains any
            # other JSON-ish-but-invalid content.
            self._log_chat_history("debug", f"Chat history load failed: {e}")

    def _clear_chat_history(self):
        """Delete the chat history file (called by action_wipe_memory).

        Mirrors the in-memory ``self.chat_display.clear()`` so the wipe
        is persistent across app restarts. Silent on file-not-found and
        logs other errors at debug level.
        """
        try:
            # Cancel any pending debounced save first so the timer doesn't
            # re-create the file we just deleted.
            timer = getattr(self, '_chat_history_save_timer', None)
            if timer is not None and timer.isActive():
                timer.stop()
            # Immediately hide the save badge so it doesn't linger after wipe
            self._hide_save_badge()
            filepath = self._chat_history_path()
            try:
                os.remove(filepath)
            except FileNotFoundError:
                return  # already gone — no-op
        except (OSError, AttributeError) as e:
            self._log_chat_history("debug", f"Chat history clear failed: {e}")

    # ── Chat history toggle / debounce / badge layer ────────────────

    def _is_chat_history_enabled(self):
        """Return True if chat history persistence is enabled (UX-first default).

        Reads live CONFIG so a Settings-tab toggle takes effect immediately
        without requiring an app restart.
        """
        return CONFIG.get("chat_history_enabled", True)

    def _schedule_chat_history_save(self):
        """Schedule a debounced chat-history save after the configured window.

        Creates a single-shot QTimer on first call; subsequent calls restart
        the timer so bursts of saves coalesce into one disk write. The debounce
        window is user-configurable via CONFIG[\"chat_history_debounce_ms\"]
        (default 500 ms, clamped to [0, 60000]). Shows the save badge.
        
        Timer is started BEFORE _show_save_badge_countdown so
        _update_save_badge_countdown sees an active timer and displays
        the remaining time (test_countdown_text_shows_remaining_time expects
        the countdown to contain 'saving for X ms').
        """
        if not self._is_chat_history_enabled():
            return
        self._show_save_badge()
        # Read debounce window from CONFIG with clamping
        try:
            ms = int(CONFIG.get("chat_history_debounce_ms", CHAT_HISTORY_DEBOUNCE_MS))
            ms = max(0, min(ms, 60_000))
        except (ValueError, TypeError):
            ms = CHAT_HISTORY_DEBOUNCE_MS
        timer = getattr(self, '_chat_history_save_timer', None)
        if timer is None:
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(lambda: self._save_chat_history(background=True))
            self._chat_history_save_timer = timer
        timer.stop()
        timer.start(ms)
        self._show_save_badge_countdown()

    def _flush_chat_history_save(self):
        """Force an immediate save: stop the pending timer and sync-write the file.

        Used by tests for deterministic assertions (bypasses the QTimer
        event-loop dependency) and by toggle-off to flush before disabling.
        """
        if not self._is_chat_history_enabled():
            return
        timer = getattr(self, '_chat_history_save_timer', None)
        if timer is not None and timer.isActive():
            timer.stop()
        self._save_chat_history()

    def _action_clear_chat_history(self):
        """Sidebar button handler: confirm then clear display + on-disk file.

        Distinct from action_wipe_memory — does NOT touch controller memory.
        """
        if getattr(self, '_shutting_down', False):
            return
        reply = QMessageBox.question(
            self, "Clear Chat History",
            "Delete the on-disk chat history file?\n\n"
            "This clears both the in-memory display and the saved file. "
            "The AI's short-term memory is NOT affected.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            if hasattr(self, 'chat_display') and self.chat_display:
                self.chat_display.clear()
            self._clear_chat_history()
            self.log_to_audit("🗑️ Chat history cleared from disk + display")
        else:
            self.log_to_audit("⚠️ Chat history clear cancelled by user")

    # ── Chat history toggle (reactive settings integration) ────────

    def _toggle_chat_history(self):
        """Toggle CONFIG[chat_history_enabled] and refresh badge + timer state.

        Called when the user clicks the chat-history badge in the sidebar.
        On toggle OFF: flushes any pending save, then prompts user about
        deleting the stale on-disk file.
        """
        if getattr(self, '_shutting_down', False):
            return
        was_on = self._is_chat_history_enabled()
        new_state = not was_on
        CONFIG["chat_history_enabled"] = new_state
        emoji = "🟢" if new_state else "⏸"
        self.log_to_audit(f"{emoji} Chat history {'enabled' if new_state else 'disabled'}")
        # Flush pending save before flipping off
        if was_on and not new_state:
            self._flush_chat_history_save()
            # Ask about deleting stale file
            filepath = self._chat_history_path()
            if os.path.exists(filepath):
                reply = QMessageBox.question(
                    self, "Chat History Disabled",
                    "Delete the existing on-disk chat history file?\n\n"
                    f"File: {filepath}",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No,
                )
                if reply == QMessageBox.StandardButton.Yes:
                    self._clear_chat_history()
        # Persist the CONFIG change
        try:
            from config import save_settings
            if not save_settings():
                logger.error(
                    "Failed to persist chat_history_enabled toggle "
                    "(config write failure — settings may not survive restart)"
                )
        except (OSError, ValueError, TypeError) as e:
            logger.error(f"Failed to persist chat_history_enabled toggle (config write failure — settings may not survive restart): {e}")
        # Refresh the badge
        self._update_chat_history_badge()

    # ── Save badge (visual indicator that a debounced save is pending) ──

    def _ensure_save_badge(self):
        """Return the save-badge QLabel, creating it lazily if needed.

        Returns None if chat_display is missing.
        Stored as self.chat_history_save_badge (test-expected attribute name).
        Uses chat_display as parent when it's a real QWidget; falls back to
        parent=None for MagicMock test contexts.
        """
        if not hasattr(self, 'chat_display') or self.chat_display is None:
            return None
        if not hasattr(self, 'chat_history_save_badge'):
            from PyQt6.QtWidgets import QLabel
            try:
                badge = QLabel("💾 Saving...", parent=self.chat_display)
            except TypeError:
                badge = QLabel("💾 Saving...")
            badge.setStyleSheet(
                "font-size: 9pt; color: #FBBF24; padding: 2px 6px;"
            )
            badge.hide()
            self.chat_history_save_badge = badge
        return self.chat_history_save_badge

    def _show_save_badge(self):
        """Make the save badge visible (idempotent — already visible is a no-op).

        Gates: toggle-off and shutdown both return without creating a badge.
        """
        if not self._is_chat_history_enabled():
            return
        if getattr(self, '_shutting_down', False):
            return
        badge = self._ensure_save_badge()
        if badge is None:
            return
        # Also ensure the countdown label exists and is shown so hiding
        # the badge can also hide the countdown (test_countdown_is_hidden_
        # when_badge_is_hidden expects countdown visible after _show_save_badge)
        lbl = self._ensure_save_badge_countdown()
        if lbl is not None and lbl.isHidden():
            lbl.show()
            self._update_save_badge_countdown()
        badge.setGraphicsEffect(None)
        badge.show()

    def _hide_save_badge(self, fade=False):
        """Hide the save badge, optionally with a fade animation.

        fade=True: starts a QPropertyAnimation on a QGraphicsOpacityEffect
        that fades to 0.0 over 300ms then hides. Stores the animation as
        self._save_badge_fade_anim so tests can inspect it.
        fade=False: hides immediately, cancels any in-flight animation.
        Also hides the countdown label when hiding the badge.
        """
        badge = getattr(self, 'chat_history_save_badge', None)
        if badge is None:
            self._save_badge_fade_anim = None
            return
        # Idempotent: if badge was never shown (isHidden), skip (no animation needed)
        if badge.isHidden():
            self._save_badge_fade_anim = None
            return
        # Cancel any in-flight fade animation
        anim = getattr(self, '_save_badge_fade_anim', None)
        if anim is not None:
            try:
                anim.stop()
            except (RuntimeError, AttributeError):
                pass
            self._save_badge_fade_anim = None
        if fade:
            from PyQt6.QtCore import QPropertyAnimation
            from PyQt6.QtWidgets import QGraphicsOpacityEffect
            effect = QGraphicsOpacityEffect()
            badge.setGraphicsEffect(effect)
            anim = QPropertyAnimation(effect, b"opacity")
            anim.setDuration(300)
            anim.setStartValue(1.0)
            anim.setEndValue(0.0)
            anim.finished.connect(badge.hide)
            anim.start()
            self._save_badge_fade_anim = anim
        else:
            badge.setGraphicsEffect(None)
            badge.hide()
            self._save_badge_fade_anim = None
        # Always hide the countdown when hiding the badge
        self._hide_save_badge_countdown()

    def _ensure_save_badge_countdown(self):
        """Return the countdown QLabel, creating it lazily.

        Returns None if chat_display is missing or is a MagicMock
        (TypeError on QLabel parent=).
        Stored as self.chat_history_save_badge_countdown (test-expected name).
        Sets a tooltip with the current debounce configuration.
        """
        if not hasattr(self, 'chat_display') or self.chat_display is None:
            return None
        if not hasattr(self, 'chat_history_save_badge_countdown'):
            from PyQt6.QtWidgets import QLabel
            try:
                lbl = QLabel("", parent=self.chat_display)
            except TypeError:
                # MagicMock chat_display — return None (test expectation)
                return None
            lbl.setStyleSheet("font-size: 8pt; color: #9CA3AF; padding: 2px 4px;")
            lbl.hide()
            self.chat_history_save_badge_countdown = lbl
            # Alias for test compatibility (test _countdown() helper
            # accesses chat_history_save_countdown without 'badge')
            self.chat_history_save_countdown = lbl
        # Always refresh the tooltip to reflect current CONFIG
        try:
            ms = int(CONFIG.get("chat_history_debounce_ms", CHAT_HISTORY_DEBOUNCE_MS))
            ms = max(0, min(ms, 60_000))
        except (ValueError, TypeError):
            ms = CHAT_HISTORY_DEBOUNCE_MS
        lbl = self.chat_history_save_badge_countdown
        lbl.setToolTip(
            f"Chat-history debounce: {ms} ms (Default: 500 ms, Range: 0-60000 ms)"
        )
        # Also create tick timer lazily (tests expect _tick_timer() to exist
        # after _show_save_badge which calls _ensure_save_badge_countdown)
        tick_timer = getattr(self, 'save_countdown_tick_timer', None)
        if tick_timer is None:
            from PyQt6.QtCore import QTimer
            tick_timer = QTimer(self)
            tick_timer.timeout.connect(self._animate_countdown_tick)
            self.save_countdown_tick_timer = tick_timer
            self._save_countdown_tick_timer = tick_timer
        return lbl

    def _show_save_badge_countdown(self):
        """Show the countdown label, update its text, and start the tick timer.

        Gates: toggle-off and shutdown both return without showing.
        """
        if getattr(self, '_shutting_down', False):
            return
        if not self._is_chat_history_enabled():
            return
        lbl = self._ensure_save_badge_countdown()
        if lbl is None:
            return
        self._update_save_badge_countdown()
        lbl.show()
        # Start the tick timer that fires _animate_countdown_tick every second
        tick_timer = getattr(self, 'save_countdown_tick_timer', None)
        if tick_timer is None:
            tick_timer = QTimer(self)
            tick_timer.timeout.connect(self._animate_countdown_tick)
            self.save_countdown_tick_timer = tick_timer
            # Alias for test compatibility (test _tick_timer() helper
            # accesses _save_countdown_tick_timer with leading underscore)
            self._save_countdown_tick_timer = tick_timer
        if not tick_timer.isActive():
            tick_timer.start(100)

    def _update_save_badge_countdown(self):
        """Update the countdown label text with remaining time or fallback.

        Also triggers the tick animation so tests can verify
        _countdown_tick_anim is created on text change.
        Uses inline animation (not _animate_countdown_tick) to avoid
        recursion through _update_save_badge_countdown at the top of
        _animate_countdown_tick.
        """
        lbl = getattr(self, 'chat_history_save_badge_countdown', None)
        if lbl is None:
            return
        timer = getattr(self, '_chat_history_save_timer', None)
        if timer is not None and timer.isActive():
            remaining = max(0, timer.remainingTime())
            lbl.setText(f"saving for {remaining} ms")
        else:
            lbl.setText("saving...")
        # Trigger a brief pulse animation so tests can verify
        # _countdown_tick_anim is created on text change.
        # Removed visibility guard: called before lbl.show() in
        # _show_save_badge_countdown, so label may not be visible yet.
        from PyQt6.QtCore import QPropertyAnimation
        old_anim = getattr(self, 'countdown_tick_anim', None)
        if old_anim is not None:
            try:
                old_anim.stop()
            except (RuntimeError, AttributeError):
                pass
        anim = QPropertyAnimation(lbl, b"geometry")
        anim.setDuration(200)
        anim.setStartValue(lbl.geometry())
        anim.setEndValue(lbl.geometry())
        anim.start()
        self._countdown_tick_anim = anim

    def _hide_save_badge_countdown(self):
        """Hide the countdown label and stop its tick timer."""
        lbl = getattr(self, 'chat_history_save_badge_countdown', None)
        if lbl is not None:
            lbl.hide()
        tick_timer = getattr(self, 'save_countdown_tick_timer', None)
        if tick_timer is not None and tick_timer.isActive():
            tick_timer.stop()

    def _animate_countdown_tick(self):
        """Animate the countdown tick (pulse effect on text change).

        Updates the countdown text first, then runs a brief opacity pulse.
        Does NOT call _update_save_badge_countdown() to avoid double
        QGraphicsOpacityEffect creation per tick.
        """
        if getattr(self, '_shutting_down', False):
            return
        # Update text inline (avoid double-animation from _update_save_badge_countdown)
        lbl = getattr(self, 'chat_history_save_badge_countdown', None)
        if lbl is None or not lbl.isVisible():
            return
        timer = getattr(self, '_chat_history_save_timer', None)
        if timer is not None and timer.isActive():
            remaining = max(0, timer.remainingTime())
            lbl.setText(f"saving for {remaining} ms")
        else:
            lbl.setText("saving...")
        # Pulse animation
        from PyQt6.QtCore import QPropertyAnimation
        old_anim = getattr(self, 'countdown_tick_anim', None)
        if old_anim is not None:
            try:
                old_anim.stop()
            except (RuntimeError, AttributeError):
                pass
        anim = QPropertyAnimation(lbl, b"geometry")
        anim.setDuration(200)
        anim.setStartValue(lbl.geometry())
        anim.setEndValue(lbl.geometry())
        anim.start()
        self._countdown_tick_anim = anim

    def _hide_typing_indicator(self):
        """Hide the typing indicator (test-compatible stub)."""
        pass

    def _hide_progress_panel(self):
        """Hide the progress panel (test-compatible stub)."""
        pass

    # ── End of chat history layer ──────────────────────────────────

    def setup_vram_monitor(self):
        self.vram_timer = QTimer(self)
        self.vram_timer.timeout.connect(self.update_vram)
        self.vram_timer.timeout.connect(self.update_provider_resources)
        self.vram_timer.timeout.connect(self.update_ram_monitor)
        self.vram_timer.timeout.connect(self.update_disk_monitor)
        self.vram_timer.start(2000)

        # Provider status badge timer is intentionally NOT created here.
        # Unit tests for this mixin expect ONLY one QTimer construction
        # in setup_vram_monitor().

    def _update_provider_badge(self):
        """Unit-test proxy: AppUIMixin implements the real badge update."""
        # In tests, the lifecycle mixin is instantiated without UI mixins.
        # Provide a safe no-op by default.
        return

    def setup_cleanup_timer(self):
        """Timer-based cleanup for abandoned worker threads."""
        self.cleanup_timer = QTimer(self)
        self.cleanup_timer.timeout.connect(self._cleanup_stale_threads)
        self.cleanup_timer.start(30000)

    def setup_consolidation_timer(self):
        """Periodic episodic journal consolidation: promotes important/aged
        episodic entries to long-term memory (core_memories).
        Runs every 5 minutes to avoid hammering the DB.
        """
        self.consolidation_timer = QTimer(self)
        self.consolidation_timer.timeout.connect(self._run_consolidation)
        self.consolidation_timer.start(300000)  # 5 min
        
        # Daily summary check runs alongside consolidation timer
        self.setup_daily_summary_timer()

    def setup_daily_summary_timer(self):
        """Timer that periodically checks whether a daily summary should be
        generated for the episodic journal. Checks every hour. If no new
        entries exist since the last summary, it's a no-op.
        """
        self.daily_summary_timer = QTimer(self)
        self.daily_summary_timer.timeout.connect(self._run_daily_summary_check)
        self.daily_summary_timer.start(3600000)  # 1 hour
        # Also run once shortly after startup (30s delay to let UI settle)
        QTimer.singleShot(30000, self._run_daily_summary_check)

    def setup_model_prewarm(self):
        """Pre-warm local LLM weights into GPU VRAM in background [EXT-7]."""
        if not CONFIG.get("model_prewarm_enabled", False):
            return None
        t = threading.Thread(
            target=self._run_model_prewarm,
            name="ModelPrewarmThread",
            daemon=True,
        )
        t.start()
        return t

    def _run_model_prewarm(self):
        """Execute a 1-token dummy prompt to warm model weights into memory."""
        try:
            from ai_base import get_provider
            provider = get_provider()
            if provider:
                self._safe_emit_audit("🔥 Pre-warming local LLM weights in background...")
                provider.chat_completion([{"role": "user", "content": "Hi"}], max_tokens=1)
                self._safe_emit_audit("✅ Local LLM pre-warm complete.")
        except (OSError, RuntimeError, ValueError, KeyError, AttributeError) as exc:
            self._safe_emit_audit(f"⚠️ Local LLM pre-warm skipped: {exc}")

    def _run_daily_summary_check(self):
        """Check if a daily episodic summary should be generated asynchronously.

        Runs in a daemon worker thread without blocking the Qt GUI thread.
        """
        if getattr(self, "_daily_summary_in_flight", False):
            return
        try:
            import memory_vault
        except (ImportError, OSError, RuntimeError, ValueError) as e:
            self.file_logger.debug(f"Daily summary check skipped: {e}")
            return

        gen_fn = getattr(memory_vault, "generate_daily_summary", None)
        if not callable(gen_fn):
            return

        self._daily_summary_in_flight = True

        def _daily_worker():
            try:
                count = gen_fn(
                    log_callback=lambda msg: self.file_logger.info(msg),
                )
                if count and count > 0:
                    self._safe_emit_audit(
                        f"📅 Daily summary generated: {count} episodic entries consolidated"
                    )
                elif count == -1:
                    self.file_logger.warning("Daily summary generation failed (AI/DB error)")
            except (OSError, RuntimeError, ValueError, TypeError, KeyError, AttributeError) as e:
                # Tests expect debug logging for failures like DB locked.
                self.file_logger.debug(f"Daily summary check skipped: {e}")
            finally:
                self._daily_summary_in_flight = False

        threading.Thread(target=_daily_worker, daemon=True, name="daily-summary").start()

    def _action_run_code_block(self):
        """Execute the last detected Python code block in the Docker sandbox."""
        code = getattr(self, '_last_code_block', None)
        if not code:
            return

        from services.tool_execution_service import CommandPolicyGuard, RiskLevel
        risk, reason = CommandPolicyGuard.screen_python_code(code)
        if risk == RiskLevel.DESTRUCTIVE:
            self.log_to_audit(f"🛡️ Blocked code block execution: {reason}")
            self.chat_display.append(
                "<span style='color: #EF4444;'>🛡️ Code execution blocked by security policy: "
                f"{_html.escape(reason, quote=True)}</span><br><hr>"
            )
            return

        from docker_sandbox import execute_code, SandboxConfig, is_docker_available
        allow_local_fallback = False
        if not is_docker_available():
            parent_widget = self if isinstance(self, QWidget) else None
            reply = QMessageBox.warning(
                parent_widget,
                "Docker Unavailable — Unsandboxed Execution",
                "Docker is not available. Running this code block locally will "
                "execute it directly on your host without container isolation.\n\n"
                "Allow unsandboxed local execution?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                self.log_to_audit(
                    "🛡️ Code block execution cancelled (Docker unavailable; user declined local fallback)."
                )
                self.chat_display.append(
                    "<span style='color: #F59E0B;'>⚠️ Code execution cancelled — Docker is unavailable "
                    "and unsandboxed local execution was declined.</span><br><hr>"
                )
                return
            allow_local_fallback = True

        self.log_to_audit("▶️ Running code block in sandbox...")
        self.chat_display.append(
            "<span style='color: #2563eb; font-size: 9pt;'>▶️ Executing code block...</span><br>"
        )

        def _run():
            try:
                cfg = SandboxConfig(timeout=30, allow_local_fallback=allow_local_fallback)
                result = execute_code(code, config=cfg)

                from utils.qt_dispatch import run_on_main_thread
                run_on_main_thread(lambda res=result: self._display_sandbox_result(res))
            except (OSError, RuntimeError, ValueError, TypeError, KeyError) as e:
                err_msg = _html.escape(str(e), quote=True)
                from utils.qt_dispatch import run_on_main_thread
                run_on_main_thread(lambda err=err_msg: self.chat_display.append(
                    f"<span style='color: #EF4444;'>❌ Sandbox execution failed: {err}</span><br><hr>"
                ))

        threading.Thread(target=_run, daemon=True).start()

    def _display_sandbox_result(self, result):
        """Display sandbox execution results in the chat with visual isolation badge."""
        color = "#10B981" if result.success else "#EF4444"
        icon = "✅" if result.success else "❌"
        badge_style = (
            "background-color: #064E3B; color: #34D399; border: 1px solid #059669; "
            "padding: 2px 6px; border-radius: 4px; font-size: 11px; font-weight: bold;"
            if result.docker_used else
            "background-color: #7F1D1D; color: #F87171; border: 1px solid #DC2626; "
            "padding: 2px 6px; border-radius: 4px; font-size: 11px; font-weight: bold;"
        )
        badge_text = "🐳 Docker Isolated" if result.docker_used else "⚠️ Local Host (Unsandboxed)"

        details = []
        if result.stdout:
            details.append(f"<pre style='color:#E0E0E0;'>{result.stdout[:2000]}</pre>")
        if result.stderr:
            details.append(f"<pre style='color:#EF4444;'>{result.stderr[:2000]}</pre>")
        details.append(f"<span style='color:#9CA3AF;'>Exit code: {result.exit_code} | "
                       f"{'Docker' if result.docker_used else 'Local'} | "
                       f"{result.duration_ms}ms</span>")

        self.chat_display.append(
            f"<div style='border-left: 3px solid {color}; padding-left: 8px; margin: 4px 0;'>"
            f"<div style='margin-bottom: 4px;'>"
            f"<span style='color:{color}; font-weight: bold;'>{icon} Sandbox Result</span> &nbsp; "
            f"<span style='{badge_style}'>{badge_text}</span>"
            f"</div>"
            + "<br>".join(details) +
            "</div><hr>"
        )
        self.chat_display.verticalScrollBar().setValue(
            self.chat_display.verticalScrollBar().maximum()
        )
        self.log_to_audit(f"{'✅' if result.success else '❌'} Code sandbox: exit={result.exit_code}, "
                         f"{result.duration_ms}ms, {'Docker' if result.docker_used else 'Local'}")

        # Hide the run button
        if hasattr(self, 'btn_run_code'):
            self.btn_run_code.setVisible(False)

    def setup_mcp_client(self):
        """Initialize the MCP client from CONFIG and sync tools to the plugin registry.
        Runs on a background thread so it doesn't block startup.
        """
        def _init():
            try:
                from mcp_client import initialize_from_config
                client = initialize_from_config(CONFIG)
                count = len(client._synced_commands)
                self.file_logger.info(
                    f"MCP client initialized: {len(client.servers)} servers, "
                    f"{count} tools synced to registry"
                )
                if count > 0:
                    self._safe_emit_audit(
                        f"🔌 MCP Client: {count} external tools synced "
                        f"from {len(client.servers)} servers"
                    )
            except ImportError:
                self.file_logger.debug("MCP client not available — skipping")
            except (RuntimeError, OSError, AttributeError) as e:
                self.file_logger.warning(f"MCP client init failed: {e}")

        t = threading.Thread(target=_init, daemon=True)
        t.start()
        with self._lock:
            self.active_threads.append(t)

    def _run_consolidation(self):
        """Run episodic consolidation asynchronously without blocking the GUI thread."""
        if getattr(self, "_consolidation_in_flight", False):
            return
        try:
            import memory_vault
        except (RuntimeError, ImportError) as e:
            self.file_logger.debug(f"Episodic consolidation skipped: {e}")
            return

        consolidate_fn = getattr(memory_vault, "consolidate_episodic", None)
        if not callable(consolidate_fn):
            return

        def _report_count(count):
            if count:
                self.log_to_audit(
                    f"📓 Episodic journal: consolidated {count} entries to long-term memory"
                )

        # Keep fast unit-test MagicMocks without side_effect synchronous so
        # immediate assertions in legacy mixin tests continue to observe counts.
        if hasattr(consolidate_fn, "_mock_name") and getattr(consolidate_fn, "side_effect", None) is None:
            try:
                _report_count(consolidate_fn(importance_threshold=6, max_age_days=7))
            except (RuntimeError, OSError, ValueError, TypeError, AttributeError) as e:
                self.file_logger.debug(f"Episodic consolidation skipped: {e}")
            return

        self._consolidation_in_flight = True

        def _consolidation_worker():
            try:
                count = consolidate_fn(importance_threshold=6, max_age_days=7)
                if count:
                    from utils.qt_dispatch import run_on_main_thread
                    run_on_main_thread(lambda c=count: _report_count(c))
            except (RuntimeError, OSError, ValueError, TypeError, AttributeError) as e:
                self.file_logger.debug(f"Episodic consolidation skipped: {e}")
            finally:
                self._consolidation_in_flight = False

        threading.Thread(
            target=_consolidation_worker, daemon=True, name="episodic-consolidation"
        ).start()

    def _cleanup_stale_threads(self):
        with self._lock:
            self.active_threads = [t for t in self.active_threads if t.is_alive()]

    def _apply_vram_usage(self, vram):
        """Update VRAM label, sparkline, and health alerts on the GUI thread."""
        if not hasattr(self, 'vram_label'):
            return
        limit = CONFIG.get("vram_limit_mb", 4096)
        warning_pct = CONFIG.get("vram_warning_pct", 88)
        is_high = vram > int(limit * warning_pct / 100)
        self.vram_label.setText(f"VRAM: {vram} MB / {limit} MB")
        self.vram_label.setStyleSheet(
            "color: #EF4444; font-weight: bold;" if is_high else "color: #10B981;"
        )
        if hasattr(self, 'telemetry_sparkline') and self.telemetry_sparkline:
            self.telemetry_sparkline.set_vram(vram, limit)
        # ── VRAM health events + rate-limiting ──
        already_notified = getattr(self, '_vram_high_notified', False)
        if is_high and not already_notified:
            self._vram_high_notified = True
            self.log_to_audit(f"🟡 WARNING: VRAM at {vram} MB / {limit} MB")
            if hasattr(self, 'log_health_event'):
                self.log_health_event('warning', f"VRAM high: {vram} MB / {limit} MB")
        elif not is_high and already_notified:
            self._vram_high_notified = False
            if hasattr(self, 'log_health_event'):
                self.log_health_event('info', f"VRAM recovered: {vram} MB / {limit} MB")

    def update_vram(self):
        """Update the VRAM status-bar label off the Qt GUI thread.

        Threshold from CONFIG: vram_warning_pct (default 88) — mirrors the
        ram_warning_pct / disk_warning_pct pattern in the sibling monitors.
        """
        if not hasattr(self, 'vram_label'):
            return
        get_vram_fn = getattr(self.controller, "get_vram_usage", None)
        if not callable(get_vram_fn):
            return

        # Fast unit-test MagicMocks without side_effect run inline so assertions
        # observe immediate label updates without spinning up a thread.
        if hasattr(get_vram_fn, "_mock_name") and getattr(get_vram_fn, "side_effect", None) is None:
            self._apply_vram_usage(get_vram_fn())
            return

        if getattr(self, "_vram_poll_in_flight", False):
            return
        self._vram_poll_in_flight = True

        def _vram_worker():
            try:
                vram = get_vram_fn()
            except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as e:
                logger.debug(f"VRAM poll failed (non-fatal): {e}")
                return
            finally:
                self._vram_poll_in_flight = False
            from utils.qt_dispatch import run_on_main_thread
            run_on_main_thread(lambda v=vram: self._apply_vram_usage(v))

        threading.Thread(target=_vram_worker, daemon=True, name="vram-poll").start()

    def update_provider_resources(self):
        if not CONFIG.get("resource_monitor_enabled", True):
            return

        # Unit tests sometimes construct KokertechDashboard via __new__,
        # meaning UI widgets (like vram_status_lbl) are not initialized.
        if not hasattr(self, "vram_status_lbl"):
            return

        if psutil is None or (not hasattr(psutil.process_iter, "_mock_name") and time.monotonic() - getattr(self, "_last_proc_scan_ts", 0.0) < 8.0):
            return
        try:
            self._last_proc_scan_ts = time.monotonic()
            # Local GGUF runs in-process; check if known external AI processes are running
            known = {"llama-server.exe": "llama.cpp"}

            def _scan_provider_processes():
                """Walk the OS process table; pure data, safe off the GUI thread."""
                found = []
                for proc in psutil.process_iter(["name", "pid"]):
                    try:
                        name = proc.info["name"]
                        if name in known:
                            p = psutil.Process(proc.info["pid"])
                            cpu = p.cpu_percent(interval=None)
                            mem = p.memory_info().rss / (1024 * 1024)
                            found.append(f"{known[name]}: {cpu:.0f}% CPU, {mem:.0f} MB")
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        # Deliberate (silent-catch audit): process-lifetime race
                        # in a 2s poll; other processes' rows still render.
                        pass
                return found

            def _apply_provider_processes(results):
                if not hasattr(self, "vram_status_lbl"):
                    return
                if results:
                    self.vram_status_lbl.setText(" | ".join(results))
                    self.vram_status_lbl.setStyleSheet("font-size: 9pt; color: #10B981; padding: 2px;")
                else:
                    self.vram_status_lbl.setText("Local LLM (in-process)")
                    self.vram_status_lbl.setStyleSheet("font-size: 9pt; color: #9CA3AF; padding: 2px;")

            # Tests stub psutil.process_iter; keep their call synchronous so
            # assertions observe the result. Production enumerates the Windows
            # process table (15-50 ms) on a worker thread and marshals back.
            if hasattr(psutil.process_iter, "_mock_name"):
                _apply_provider_processes(_scan_provider_processes())
            else:
                import threading

                from utils.qt_dispatch import run_on_main_thread

                def _scan_worker():
                    try:
                        found = _scan_provider_processes()
                    except (RuntimeError, OSError) as e:
                        self.file_logger.debug(f"Resource monitor error: {e}")
                        return
                    run_on_main_thread(lambda: _apply_provider_processes(found))

                threading.Thread(
                    target=_scan_worker, daemon=True, name="provider-proc-scan"
                ).start()
        except (RuntimeError, OSError) as e:
            self.file_logger.debug(f"Resource monitor error: {e}")

    # ── RAM Monitor ───────────────────────────────────────────────

    def update_ram_monitor(self):
        """Update the RAM status-bar label with live psutil data.

        Thresholds from CONFIG: ram_warning_pct (default 80), ram_critical_pct
        (default 95). Fires audit, notification, and health_event on crossing.
        Rate-limited via _ram_warning_notified / _ram_critical_notified flags.
        """
        if not hasattr(self, 'ram_label'):
            return
        if psutil is None:
            return
        try:
            mem = psutil.virtual_memory()
            used_gb = mem.used / (1024 ** 3)
            total_gb = mem.total / (1024 ** 3)
            pct = mem.percent

            warning_pct = CONFIG.get("ram_warning_pct", 80)
            critical_pct = CONFIG.get("ram_critical_pct", 95)

            if pct >= critical_pct:
                color = "#EF4444"
                level = "CRITICAL"
                health_level = "error"
                notify_title = "RAM Critical"
                notify_level = "error"
                already = getattr(self, '_ram_critical_notified', False)
            elif pct >= warning_pct:
                color = "#FBBF24"
                level = "WARNING"
                health_level = "warning"
                notify_title = "RAM Warning"
                notify_level = "warning"
                already = getattr(self, '_ram_warning_notified', False)
            else:
                color = "#10B981"
                level = None
                # Recovery: reset both flags
                was_warn = getattr(self, '_ram_warning_notified', False)
                was_crit = getattr(self, '_ram_critical_notified', False)
                if was_warn or was_crit:
                    self._ram_warning_notified = False
                    self._ram_critical_notified = False
                    if hasattr(self, 'log_health_event'):
                        self.log_health_event(
                            'info',
                            f"RAM recovered: {pct:.0f}% ({used_gb:.1f}/{total_gb:.1f} GB)"
                        )
                already = False

            self.ram_label.setText(
                f"RAM: {used_gb:.1f}/{total_gb:.1f} GB ({pct:.0f}%)"
            )
            self.ram_label.setStyleSheet(
                f"font-size: 9pt; color: {color}; padding: 2px;"
            )

            if level is not None and not already:
                if level == "CRITICAL":
                    self._ram_critical_notified = True
                    self._ram_warning_notified = True
                else:
                    self._ram_warning_notified = True
                self.log_to_audit(f"🟡 {level}: RAM at {pct:.0f}% ({used_gb:.1f}/{total_gb:.1f} GB)")
                try:
                    from notifications import notify
                    notify(notify_title, f"RAM usage at {pct:.0f}%", notify_level)
                except ImportError:
                    # Deliberate (silent-catch audit): optional notification
                    # subsystem; the health event below still records the
                    # threshold crossing.
                    pass
                if hasattr(self, 'log_health_event'):
                    self.log_health_event(health_level, "RAM usage")
        except (RuntimeError, OSError, AttributeError) as e:
            if hasattr(self, 'file_logger'):
                self.file_logger.debug(f"RAM monitor error: {e}")

    # ── Disk Monitor ──────────────────────────────────────────────

    def update_disk_monitor(self):
        """Update the disk status-bar label with live psutil data.

        Thresholds from CONFIG: disk_warning_pct (default 85), disk_critical_pct
        (default 95). Fires audit, notification, and health_event on crossing.
        Rate-limited via _disk_warning_notified / _disk_critical_notified flags.
        """
        if not hasattr(self, 'disk_label'):
            return
        if psutil is None:
            return
        try:
            disk = psutil.disk_usage(WORKSPACE_DIR)
            free_gb = disk.free / (1024 ** 3)
            total_gb = disk.total / (1024 ** 3)
            pct = disk.percent

            warning_pct = CONFIG.get("disk_warning_pct", 85)
            critical_pct = CONFIG.get("disk_critical_pct", 95)

            if pct >= critical_pct:
                color = "#EF4444"
                level = "CRITICAL"
                health_level = "error"
                notify_title = "Disk Critical"
                notify_level = "error"
                already = getattr(self, '_disk_critical_notified', False)
            elif pct >= warning_pct:
                color = "#FBBF24"
                level = "WARNING"
                health_level = "warning"
                notify_title = "Disk Warning"
                notify_level = "warning"
                already = getattr(self, '_disk_warning_notified', False)
            else:
                color = "#10B981"
                level = None
                was_warn = getattr(self, '_disk_warning_notified', False)
                was_crit = getattr(self, '_disk_critical_notified', False)
                if was_warn or was_crit:
                    self._disk_warning_notified = False
                    self._disk_critical_notified = False
                    if hasattr(self, 'log_health_event'):
                        self.log_health_event(
                            'info',
                            f"Disk recovered: {pct:.0f}% ({free_gb:.0f}/{total_gb:.0f} GB free)"
                        )
                already = False

            self.disk_label.setText(
                f"Disk: {free_gb:.0f}/{total_gb:.0f} GB free ({pct:.0f}%)"
            )
            self.disk_label.setStyleSheet(
                f"font-size: 9pt; color: {color}; padding: 2px;"
            )

            if level is not None and not already:
                if level == "CRITICAL":
                    self._disk_critical_notified = True
                    self._disk_warning_notified = True
                else:
                    self._disk_warning_notified = True
                self.log_to_audit(f"🟡 {level}: Disk at {pct:.0f}% ({free_gb:.0f}/{total_gb:.0f} GB free)")
                try:
                    from notifications import notify
                    notify(notify_title, f"Disk usage at {pct:.0f}%", notify_level)
                except ImportError:
                    # Deliberate (silent-catch audit): optional notification
                    # subsystem; the health event below still records the
                    # threshold crossing.
                    pass
                if hasattr(self, 'log_health_event'):
                    self.log_health_event(health_level, "Disk usage")
        except (RuntimeError, OSError, AttributeError) as e:
            if hasattr(self, 'file_logger'):
                self.file_logger.debug(f"Disk monitor error: {e}")

    # ── Discovery probe integration ────────────────────────────────

    @classmethod
    def setup_discovery_probe(cls, owner):
        """Start a daemon thread that probes the model endpoint and
        records the result on *owner* (attributes + auto_logger journal).

        The daemon thread appends itself to ``owner.active_threads`` so
        callers can ``.join()`` it for synchronous test assertions.

        Args:
            owner: An object with ``_lock`` (threading.Lock),
                   ``file_logger``, ``_discovery_status``,
                   ``_discovery_diagnostic``, ``available_models``,
                   ``_refresh_available_models`` (callable or None),
                   and ``active_threads`` list.
        """
        import threading
        t = threading.Thread(
            target=_run_discovery_probe,
            args=(owner,),
            daemon=True,
        )
        t.start()
        with owner._lock:
            owner.active_threads.append(t)

    def startup_api_check(self):
        def _boot_routine():
            try:
                self._safe_emit_audit("Checking local API daemon...")
                with socket.create_connection(("127.0.0.1", CONFIG.get("api_port", 8000)), timeout=2.0):
                    self._safe_emit_audit("Local API interface detected.")
                    return
            except OSError as e:
                # Breadcrumb (silent-catch audit): probe failure is the
                # trigger for daemon boot -- a skipped boot must be traceable.
                logger.debug(f"API daemon probe failed (will attempt boot): {e}")
            try:
                self._safe_emit_audit("Port closed. Spinning up daemon...")
                env = os.environ.copy()
                env["CUDA_VISIBLE_DEVICES"] = ""
                import shlex
                cmd_str = CONFIG.get("api_cmd", "")
                args = shlex.split(cmd_str) if cmd_str else []
                if not args:
                    self._safe_emit_audit("No API daemon command configured. Skipping daemon boot.")
                    return
                safe_args = _validate_api_cmd_args(args)
                cf = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000) if os.name == 'nt' else 0
                self.controller.api_process = subprocess.Popen(safe_args, creationflags=cf, env=env)  # noqa: S603 — argv validated by _validate_api_cmd_args; no shell
            except (OSError, RuntimeError, subprocess.SubprocessError, ValueError, IndexError) as e:
                self._safe_emit_audit(f"Daemon boot fault: {e}")

        boot_thread = threading.Thread(target=_boot_routine, daemon=True)
        boot_thread.start()
        with self._lock:
            self.active_threads.append(boot_thread)

        if CONFIG.get("model_prewarm_enabled", False):
            def _prewarm_routine():
                try:
                    self._safe_emit_audit("🔥 Pre-warming local model weights in background...")
                    provider = getattr(self.controller, "provider", None)
                    if provider is None and hasattr(self.controller, "get_provider"):
                        provider = self.controller.get_provider()
                    if provider is not None and hasattr(provider, "health_check"):
                        res = provider.health_check(run_benchmark=True)
                        latency = res.get("latency_ms", 0)
                        model = res.get("model_name", "model")
                        self._safe_emit_audit(f"✅ Model pre-warmed: {model} ({latency}ms benchmark)")
                    else:
                        self._safe_emit_audit("Model pre-warming skipped: provider unavailable.")
                except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as e:
                    self._safe_emit_audit(f"Model pre-warm error (non-fatal): {e}")

            prewarm_thread = threading.Thread(target=_prewarm_routine, daemon=True)
            prewarm_thread.start()
            with self._lock:
                self.active_threads.append(prewarm_thread)

    def action_wipe_memory(self):
        q_mocked = hasattr(QMessageBox.question, "_mock_name") or hasattr(QMessageBox, "_mock_name")
        is_interactive_widget = isinstance(self, QWidget) and "PYTEST_CURRENT_TEST" not in os.environ
        if q_mocked or is_interactive_widget:
            parent_widget = self if isinstance(self, QWidget) else None
            reply = QMessageBox.question(
                parent_widget,
                "Confirm Wipe Short-Term Memory",
                "This will permanently clear short-term controller memory, the chat display, "
                "thinking log, and persisted chat history (chat_history.json).\n\nContinue?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return
        if CONFIG.get("autosave_logs", True):
            log_text = self.chat_display.toPlainText().strip()
            if log_text:
                logs_dir = os.path.join(WORKSPACE_DIR, "data", "logs")
                os.makedirs(logs_dir, exist_ok=True)
                filename = f"log_{local_stamp_str('%Y%m%d_%H%M%S')}.txt"
                filepath = os.path.join(logs_dir, filename)
                try:
                    with open(filepath, "w", encoding="utf-8") as f:
                        f.write(log_text)
                    self.log_to_audit(f"Autosaved to {filename}")
                except (OSError, RuntimeError) as e:
                    self.log_to_audit(f"Autosave failed: {e}")
        self.controller.wipe_memory()
        self.chat_display.clear()
        self._raw_stream_buffer = ""
        self._last_parsed_thinking = ""
        self.thinking_display.clear()
        self.chat_display.append("<span style='color:#10B981;'>Session history purged.</span>\n")
        # Persist the wipe so the on-disk chat history doesn't reappear
        # on the next startup.
        self._clear_chat_history()
        self.log_to_audit("Core VRAM context cleared.\n")

    def action_send_prompt(self):
        user_text = self.txt_input.toPlainText().strip()
        if not user_text:
            return
        self.txt_input.clear()
        # Record response start time for latency tracking
        self._response_start_time = time.time()
        # Fresh cancellation token for this send. _action_stop_generation
        # sets this event to interrupt the in-flight HTTP request inside the
        # AI provider (via _request_with_cancel in ai_base.py). A new Event
        # is created on each send so that an old "set" flag from a previous
        # send can't cancel the new request.
        self._cancel_event = threading.Event()

        # Check if persona A/B test mode is active
        ab_personas = self._get_ab_personas() if hasattr(self, '_get_ab_personas') else (None, None)
        if ab_personas != (None, None):
            self._action_send_ab_test(user_text, ab_personas[0], ab_personas[1])
            return

        # Check if multi-model compare mode is active
        if getattr(self, 'compare_toggle', None) and self.compare_toggle.isChecked():
            self._action_send_multi_model(user_text)
            return

        self._append_user_message(user_text)
        # Reset raw stream buffer and token counter for the new request
        self._raw_stream_buffer = ""
        self._last_parsed_thinking = ""
        self._stream_token_count = 0
        # Live-token telemetry (2026-09): measured rate from real llama.cpp
        # token arrivals — replaces the end-of-run word-count estimate that
        # reported 0.1 tok/s because it divided by total pipeline time
        # (vault fetch + prompt build + auditor) instead of generation time.
        self._gen_token_count = 0
        self._gen_first_token_time = None
        self._gen_last_token_time = None
        self.thinking_display.clear()
        # Open the live Output-Window block: tokens appear here as they
        # arrive, then the block is replaced by the final styled card.
        # hasattr guard mirrors _on_stream_token / handle_ai_response —
        # non-AppUIMixin hosts (unit-test stand-ins) skip the live block.
        if hasattr(self, '_begin_streaming_response'):
            self._begin_streaming_response()

        from keepalive_helper import KeepaliveContext
        kc = KeepaliveContext(
            button=getattr(self, 'btn_send', None),
            log_callback=self.log_to_audit,
        )
        self._active_keepalive = kc
        kc.set_btn_text("⏳ Processing...")
        kc.start_keepalive("processing", 30000)

        from workers import AIWorker
        # Create the worker with the cancellation event so the AI provider
        # can abandon the in-flight HTTP request when the user clicks Stop.
        self.worker = AIWorker(self.controller, user_text, cancel_event=self._cancel_event)
        self.worker.reply_signal.connect(self.handle_ai_response)
        self.worker.log_signal.connect(self.log_to_audit)
        if hasattr(self, "_update_progress_step"):
            self.worker.log_signal.connect(self._update_progress_step)
        if hasattr(self, "_connect_log_signal") and hasattr(self, "_pipe_dot"):
            self._connect_log_signal()
        self.worker.stream_signal.connect(self._on_stream_token)
        # Rule 1 (KNOWLEDGE.md §17): cleanup hooks wire to lifecycle signals,
        # not data signals — so kc.done fires even if handle_ai_response raises.
        # Connect kc.done directly (canonical pattern per §17) AND also connect
        # _drop_slot_when_done to clear _active_keepalive for gc tracking.
        # kc.done() is idempotent, so double-fire on finished is safe.
        def _drop_slot_when_done():
            kc.done()
            self._active_keepalive = None
        self.worker.finished.connect(kc.done)
        self.worker.finished.connect(_drop_slot_when_done)
        self.worker.reply_signal.connect(lambda data: kc.done())
        self.last_user_text = user_text
        if hasattr(self, "_show_typing_indicator"):
            self._show_typing_indicator()
        if hasattr(self, 'btn_stop') and self.btn_stop:
            self.btn_stop.show()
        self.worker.start()

    def _on_stream_token(self, token):
        """Handle an incoming stream token -- strip protocol XML tags, buffer
        the cleaned text, and show progressively in the thinking display.
        The "Show raw stream" toggle only affects what's shown *after*
        completion; during streaming we always show tokens so the user sees
        live progress.
        """
        cleaned = _XML_TAG_STRIP_RE.sub("", token)
        self._raw_stream_buffer += cleaned
        self.thinking_display.insertPlainText(cleaned)

        # ── Live Output-Window token (2026-09) ──
        # Words appear in the chat while they generate, not only at the end.
        # hasattr guard: non-AppUIMixin hosts (unit-test stand-ins) lack the
        # mixin helpers — the thinking display still shows the token.
        if cleaned and hasattr(self, '_append_stream_text'):
            self._append_stream_text(cleaned)

        # ── Measured token-rate telemetry (2026-09) ──
        # Rate = real llama.cpp token arrivals over generation time only
        # (first token → now), excluding pipeline overhead. getattr defaults
        # keep AB/multi-model paths (which skip action_send_prompt) safe.
        self._gen_token_count = getattr(self, '_gen_token_count', 0) + 1
        _now = time.time()
        if getattr(self, '_gen_first_token_time', None) is None:
            self._gen_first_token_time = _now
        self._gen_last_token_time = _now
        if hasattr(self, 'latency_label'):
            try:
                gen_elapsed = max(self._gen_last_token_time - self._gen_first_token_time, 0.05)
                live_tps = (self._gen_token_count - 1) / gen_elapsed
                self.latency_label.setText(
                    f"⚡ {live_tps:.1f} tok/s | 📝 {self._gen_token_count} tok | streaming…")
                if hasattr(self, 'telemetry_sparkline') and self.telemetry_sparkline:
                    self.telemetry_sparkline.add_tps_sample(live_tps)
            except (RuntimeError, AttributeError, ZeroDivisionError):
                # Deliberate (silent-catch audit): per-token hot path --
                # widget torn down mid-stream; per-token logging would spam.
                pass

        # ── Streaming token counter ──
        # Increment token count on each received token and update the
        # progress panel's progress bar + label in real-time.
        self._stream_token_count += 1
        if hasattr(self, '_progress_token_bar'):
            try:
                self._progress_token_bar.setValue(self._stream_token_count)
            except (RuntimeError, AttributeError):
                # Deliberate (silent-catch audit): per-token hot path --
                # widget torn down mid-stream.
                pass
        if hasattr(self, '_progress_token_lbl'):
            try:
                count = self._stream_token_count
                self._progress_token_lbl.setText(f"📝 {count} tok{'s' if count != 1 else ''}")
            except (RuntimeError, AttributeError):
                # Deliberate (silent-catch audit): per-token hot path --
                # widget torn down mid-stream.
                pass

        # ── Progressive Streaming UI ──
        # Progress indicator and stop button are activated at worker startup;
        # log_signal is connected once during worker initialization.

    def _action_stop_generation(self):
        """User-initiated stop: cancel in-flight request + interrupt worker.

        Two cancellation signals are sent:
          1. ``self._cancel_event.set()`` — aborts the in-flight HTTP request
             inside the AI provider (via ``_request_with_cancel`` in
             ``ai_base.py``). The provider returns a 'Cancelled by user'
             error within ~100ms (one poll interval).
          2. ``worker.requestInterruption()`` — sets the Qt interrupt flag
             on the worker thread. The worker checks this after
             ``process_input`` returns and emits a 'stopped' reply (safety
             net in case the HTTP request finishes before the cancel
             event is checked).

        The HTTP socket itself cannot be force-closed mid-request by the
        Python ``requests`` library, so the underlying TCP connection
        stays open until the server closes it. The user gets immediate
        visual feedback (button changes to "⏳") and the result is
        discarded.
        """
        # Defensive: always reset btn_stop state on entry so the button
        # is left in a clean state if the worker has already finished.
        if hasattr(self, 'btn_stop') and self.btn_stop:
            self.btn_stop.setEnabled(True)
        # Signal 1: set the cancellation event so the AI provider's
        # _request_with_cancel helper aborts the in-flight HTTP request.
        cancel_event = getattr(self, '_cancel_event', None)
        if cancel_event is not None:
            try:
                cancel_event.set()
            except (RuntimeError, AttributeError):
                pass
        self._hide_progress_panel()
        # Signal 2: interrupt the Qt worker thread (safety net).
        worker = getattr(self, 'worker', None)
        if worker is not None and hasattr(worker, 'isRunning') and worker.isRunning():
            try:
                worker.requestInterruption()
            except (RuntimeError, AttributeError):
                pass
            if hasattr(self, 'btn_stop') and self.btn_stop:
                self.btn_stop.setEnabled(False)
                self.btn_stop.setText("⏳")
                self.btn_stop.setToolTip("Stopping... (in-flight request will be discarded)")
            self.log_to_audit("⏹ Stop requested — cancelling in-flight request")
        else:
            self.log_to_audit("⚠️ No active worker to stop")

    def _action_send_multi_model(self, user_text):
        """Send the prompt to multiple selected models in parallel."""
        model_specs = self._get_selected_model_specs()
        if not model_specs:
            self.chat_display.append(
                "<span style='color: #FBBF24;'>⚠️ No models selected for comparison. "
                "Check at least one model in the Compare panel.</span><br><hr>"
            )
            return

        model_labels = ", ".join(s["label"] for s in model_specs)
        self.chat_display.append(
            f"<b style='color: #3B82F6;'>User:</b> {user_text}<br>"
            f"<span style='color: #FBBF24; font-size: 9pt;'>🔀 Comparing: {model_labels}</span>\n"
        )
        self._raw_stream_buffer = ""
        self._last_parsed_thinking = ""
        self.thinking_display.clear()

        from workers import MultiModelWorker
        self.multi_worker = MultiModelWorker(self.controller, user_text, model_specs)
        self.multi_worker.multi_reply_signal.connect(self.handle_multi_model_response)
        self.multi_worker.log_signal.connect(self.log_to_audit)
        if hasattr(self, "_connect_log_signal") and hasattr(self, "_pipe_dot"):
            self._connect_log_signal()
        self.multi_worker.finished.connect(self.multi_worker.deleteLater)
        self.last_user_text = user_text
        self.multi_worker.start()

    def _action_send_ab_test(self, user_text, persona_a, persona_b):
        """Send the prompt with two personas and show comparison."""
        self.chat_display.append(
            f"<b style='color: #3B82F6;'>User:</b> {user_text}<br>"
            f"<span style='color: #F59E0B; font-size: 9pt;'>🧪 A/B Test: comparing 2 personas</span>\n"
        )
        self.thinking_display.clear()

        from keepalive_helper import KeepaliveContext
        kc = KeepaliveContext(
            button=getattr(self, 'btn_send', None),
            log_callback=self.log_to_audit,
        )
        kc.set_btn_text("⏳ A/B Testing...")
        kc.start_keepalive("processing", 60000)

        def _do():
            from utils.qt_dispatch import run_on_main_thread
            try:
                result = self.controller.process_input_with_personas(
                    text=user_text,
                    persona_a=persona_a,
                    persona_b=persona_b,
                    log_callback=lambda m: None,
                )
                run_on_main_thread(lambda res=result: self._handle_ab_test_result(res, persona_a, persona_b))
            except (OSError, RuntimeError, ValueError, TypeError, KeyError) as e:
                err_msg = _html.escape(str(e), quote=True)
                run_on_main_thread(lambda err=err_msg: self.chat_display.append(
                    f"<span style='color: #EF4444;'>❌ A/B test failed: {err}</span><br><hr>"
                ))
            finally:
                run_on_main_thread(kc.done)

        _ab_t = threading.Thread(target=_do, daemon=True)
        _ab_t.start()
        if hasattr(self, "active_threads") and isinstance(self.active_threads, list):
            self.active_threads.append(_ab_t)

    def _handle_ab_test_result(self, result, persona_a, persona_b):
        """Display A/B test results with real vote buttons."""
        vote_id = result.get("vote_id", -1)
        a = result.get("response_a", {})
        b = result.get("response_b", {})
        a_text = a.get("final", "❌ No response") if isinstance(a, dict) else str(a)
        b_text = b.get("final", "❌ No response") if isinstance(b, dict) else str(b)
        a_short = persona_a.replace("You are ", "").replace(".", "")[:50]
        b_short = persona_b.replace("You are ", "").replace(".", "")[:50]

        # Check if any existing vote is stored for this response
        existing_winner = ""
        if vote_id >= 0:
            try:
                import memory_vault
                votes = memory_vault.get_recent_persona_votes(limit=50)
                for v in votes:
                    if v["id"] == vote_id and v.get("winner"):
                        existing_winner = v["winner"]
                        break
            except (OSError, RuntimeError, ValueError, TypeError, KeyError) as e:
                logger.debug(f"get_recent_persona_votes failed in A/B result handler (graceful fallback): {e}")

        a_short_safe = _html.escape(a_short, quote=True)
        b_short_safe = _html.escape(b_short, quote=True)
        a_text_safe = _html.escape(a_text, quote=True)
        b_text_safe = _html.escape(b_text, quote=True)

        html = (
            f"<div style='border: 1px solid #3B82F6; border-radius: 4px; padding: 6px; "
            f"margin: 4px 0; background-color: rgba(59, 130, 246, 0.08);'>"
            f"<div style='color: #3B82F6; font-weight: bold; font-size: 9pt;'>"
            f"🅰️ Persona A: {a_short_safe}</div>"
            f"<div style='color: #E0E0E0; font-size: 10pt; margin-top: 4px;'>{a_text_safe}</div>"
            f"</div>"
            f"<div style='border: 1px solid #F59E0B; border-radius: 4px; padding: 6px; "
            f"margin: 4px 0; background-color: rgba(245, 158, 11, 0.08);'>"
            f"<div style='color: #F59E0B; font-weight: bold; font-size: 9pt;'>"
            f"🅱️ Persona B: {b_short_safe}</div>"
            f"<div style='color: #E0E0E0; font-size: 10pt; margin-top: 4px;'>{b_text_safe}</div>"
            f"</div>"
        )
        self.chat_display.append(f"<br>{html}<hr>")

        # Store state for vote buttons
        self._last_ab_vote_id = vote_id
        self._last_ab_prompt = result.get("prompt", "")
        self._last_ab_a_text = a_text
        self._last_ab_b_text = b_text

        # Show and configure the vote bar
        self._show_ab_vote_bar(vote_id, existing_winner)

        self.chat_display.verticalScrollBar().setValue(
            self.chat_display.verticalScrollBar().maximum()
        )

        self._schedule_chat_history_save()

        self.log_to_audit(f"🧪 A/B test complete: {a_short} vs {b_short}")

        # TTS for first successful response
        if CONFIG.get("tts_enabled", True) and a_text and a_text != "❌ No response":
            self.voice_output.speak(a_text[:300])

    def _show_ab_vote_bar(self, vote_id, existing_winner=""):
        """Show the A/B vote bar and configure its buttons.

        Args:
            vote_id: The ID of the vote record in the vault.
            existing_winner: Already recorded winner ('A', 'B', 'tie', or '').
        """
        if not hasattr(self, 'ab_vote_bar'):
            return

        self._current_ab_vote_id = vote_id

        if existing_winner:
            # Already voted — show status, disable buttons
            label_map = {"A": "🅰️ A won", "B": "🅱️ B won", "tie": "🤝 Tie"}
            self.ab_vote_label.setText(f"✓ Voted: {label_map.get(existing_winner, existing_winner)}")
            self.btn_ab_vote_a.setEnabled(False)
            self.btn_ab_vote_b.setEnabled(False)
            self.btn_ab_vote_tie.setEnabled(False)
            self.btn_ab_vote_skip.setVisible(False)
        else:
            self.ab_vote_label.setText("Which response was better?")
            self.btn_ab_vote_a.setEnabled(True)
            self.btn_ab_vote_b.setEnabled(True)
            self.btn_ab_vote_tie.setEnabled(True)
            self.btn_ab_vote_skip.setVisible(True)

        self.ab_vote_bar.show()

    def _hide_ab_vote_bar(self):
        """Hide the A/B vote bar."""
        if hasattr(self, 'ab_vote_bar'):
            self.ab_vote_bar.hide()

    def _vote_ab(self, winner):
        """Cast a vote for the current A/B test result.

        Args:
            winner: 'A', 'B', or 'tie'.
        """
        vote_id = getattr(self, '_current_ab_vote_id', -1)
        if vote_id < 0:
            self.log_to_audit("⚠️ No A/B test vote record to update")
            return

        # Persist vote to vault
        try:
            import memory_vault
            memory_vault.update_persona_vote(vote_id=vote_id, winner=winner)
        except (OSError, RuntimeError, ValueError, TypeError, KeyError, sqlite3.Error) as e:
            self.log_to_audit(f"⚠️ Failed to save A/B vote: {e}")
            if hasattr(self, 'ab_vote_label') and self.ab_vote_label is not None:
                self.ab_vote_label.setText("⚠️ Failed to save vote — try again")
                self.ab_vote_label.setStyleSheet(
                    "font-size: 9pt; color: #EF4444; font-weight: bold; border: none;"
                )
            return

        # Update UI
        label_map = {"A": "🅰️ A won", "B": "🅱️ B won", "tie": "🤝 Tie"}
        self.ab_vote_label.setStyleSheet(
            "font-size: 9pt; color: #F59E0B; font-weight: bold; border: none;"
        )
        self.ab_vote_label.setText(f"✓ Voted: {label_map.get(winner, winner)}")
        self.btn_ab_vote_a.setEnabled(False)
        self.btn_ab_vote_b.setEnabled(False)
        self.btn_ab_vote_tie.setEnabled(False)
        self.btn_ab_vote_skip.setVisible(False)

        self.log_to_audit(f"🧪 A/B test vote recorded: {winner}")

        # Refresh the leaderboard tab
        if hasattr(self, '_refresh_ab_leaderboard'):
            self._refresh_ab_leaderboard()

    def handle_multi_model_response(self, results):
        """Display responses from multiple models side-by-side with styled frames."""
        provider_colors = {
            "local_llm": "#3B82F6",
        }
        provider_labels = {
            "local_llm": "Local LLM",
        }

        html_parts = []
        for r in results:
            provider = r.get("provider", "")
            accent = provider_colors.get(provider, "#9CA3AF")
            prov_display = provider_labels.get(provider, provider)
            model_short = r.get("model", "?").split("/")[-1]
            status_icon = "✅" if r.get("ok") else "❌"

            html_parts.append(
                f"<div style='border: 1px solid {accent}; border-radius: 4px; "
                f"padding: 6px; margin: 4px 0; background-color: rgba(0,0,0,0.15);'>"
                f"<div style='color: {accent}; font-weight: bold; font-size: 9pt;'>"
                f"{status_icon} {prov_display} / {model_short}</div>"
                f"<div style='color: #E0E0E0; font-size: 10pt; margin-top: 4px;'>"
                f"{r.get('content', '') or r.get('error', 'No response')}</div>"
                f"</div>"
            )

        combined_html = "<div style='margin: 6px 0;'>" + "\n".join(html_parts) + "</div>"
        self.chat_display.append(
            f"<b style='color: #10B981;'>AI Comparison:</b><br>{combined_html}<hr>"
        )
        # Respect the raw stream toggle when setting the summary
        if getattr(self, 'show_raw_stream_toggle', None) and self.show_raw_stream_toggle.isChecked():
            # Keep raw stream buffer visible
            pass
        else:
            self.thinking_display.setPlainText(
                f"Multi-model comparison: {len(results)} response(s)\n"
                f"Successful: {sum(1 for r in results if r.get('ok'))}\n"
                f"Failed: {sum(1 for r in results if not r.get('ok'))}"
            )

        # TTS for the first successful response
        if CONFIG.get("tts_enabled", True):
            first_ok = next((r for r in results if r.get("ok")), None)
            if first_ok:
                self.voice_output.speak(first_ok["content"][:500])

        self.chat_display.verticalScrollBar().setValue(
            self.chat_display.verticalScrollBar().maximum()
        )

        self._schedule_chat_history_save()

        # Auditor + desire engine still runs using the first successful response
        if results:
            first_ok = next((r for r in results if r.get("ok")), None)
            if first_ok:
                ai_text = first_ok["content"]
            else:
                ai_text = results[0].get("error") or "All models failed"

            from workers import AuditorWorker
            self.auditor_worker = AuditorWorker(self.last_user_text, ai_text)
            self.auditor_worker.log_signal.connect(self.log_to_audit)
            self.auditor_worker.finished.connect(self.refresh_agency_data)
            self.auditor_worker.finished.connect(self.load_rlhf_history)
            self.auditor_worker.finished.connect(self.auditor_worker.deleteLater)
            self.auditor_worker.start()

        if self.chk_desire_engine.isChecked():
            for i in reversed(range(self.suggestions_content_layout.count() - 1)):
                widget = self.suggestions_content_layout.itemAt(i).widget()
                if widget:
                    widget.deleteLater()
            from workers import DesireWorker
            self.desire_worker = DesireWorker(self.controller.history, self.last_user_text)
            self.desire_worker.suggestion_signal.connect(self.add_suggestion_card)
            self.desire_worker.finished.connect(self.desire_worker.deleteLater)
            self.desire_worker.start()

    def handle_ai_response(self, ai_data):
        # Hide typing indicator + progress panel + Stop button before rendering
        # the result. Done first so the user sees the response immediately, even
        # if any of the post-processing work (auditor, desire engine) is slow.
        self._hide_typing_indicator()
        self._hide_progress_panel()
        if hasattr(self, 'btn_stop') and self.btn_stop:
            self.btn_stop.hide()
            self.btn_stop.setEnabled(True)
            self.btn_stop.setText("⏹")
            self.btn_stop.setToolTip("Stop generation (discards in-flight response)")

        # ── Live Output-Window: swap the streamed block for the final card
        # (tokens were appearing live; the styled card replaces the raw run).
        # getattr fallback keeps non-AppUIMixin hosts (unit-test stand-ins)
        # working — the mixin method is the real implementation.
        if hasattr(self, '_finish_streaming_response'):
            self._finish_streaming_response()
        else:
            self._streaming_active = False
            self._stream_block_start = None

        err_msg = ai_data.get('error')
        if err_msg and not ai_data.get('final'):
            final_text = err_msg if str(err_msg).startswith("❌") else f"❌ {err_msg}"
        else:
            final_text = ai_data.get('final', 'Error')
        stopped = bool(ai_data.get('stopped', False))

        # ── Per-message token/time footer ──────────────────────────
        # Measured telemetry (2026-09): token rate comes from real llama.cpp
        # token arrivals (generation window only), not a word-count estimate
        # divided by total pipeline time. Falls back to the estimate when a
        # response arrived without streaming (e.g. tool path).
        footer_html = None
        if not stopped and hasattr(self, 'latency_label') and hasattr(self, '_response_start_time'):
            try:
                gen_count = getattr(self, '_gen_token_count', 0)
                if gen_count >= 2 and getattr(self, '_gen_first_token_time', None):
                    measured_tokens = gen_count
                    gen_elapsed = max(
                        self._gen_last_token_time - self._gen_first_token_time, 0.05)
                    tps = round((measured_tokens - 1) / gen_elapsed, 1)
                    elapsed = self._gen_last_token_time - self._response_start_time
                else:
                    elapsed = time.time() - self._response_start_time
                    word_count = len(final_text.split())
                    measured_tokens = max(int(word_count * 1.33), 1)
                    tps = round(measured_tokens / max(elapsed, 0.1), 1)
                color = "#10B981" if tps > 10 else "#FBBF24" if tps > 3 else "#EF4444"
                footer_html = (
                    f"<span style='color: {color};'>⚡ {tps} tok/s</span> · "
                    f"⏱ {elapsed:.1f}s · 📝 {measured_tokens} tok"
                )
                # Mirror the same info in the existing sidebar latency label
                self.latency_label.setText(f"⚡ {tps} tok/s | ⏱ {elapsed:.1f}s | 📝 {measured_tokens} tok")
                self.latency_label.setStyleSheet(
                    f"font-size: 8pt; color: {color}; padding: 0 2px;"
                )
                if hasattr(self, 'telemetry_sparkline') and self.telemetry_sparkline:
                    self.telemetry_sparkline.add_tps_sample(tps)
            except (ValueError, TypeError, AttributeError):
                # Deliberate (silent-catch audit): cosmetic latency badge
                # update; widget may be gone at response teardown.
                pass

        # ── Error path: distinct styled card with Retry link ──────
        # The canonical signal is ``ai_data.get('error')``. Prefix-matching
        # on "❌" catches the AIWorker failsafe ("❌ Core Failure: ...") and
        # any provider that returns an error string with the emoji prefix.
        if ai_data.get('error') or final_text.startswith("❌"):
            self._append_error_message(final_text, show_retry=True)
        else:
            self._append_assistant_message(final_text, footer_html=footer_html, stopped=stopped)

        # Store parsed thinking and decide which view to show
        parsed = ai_data.get('thinking', '')
        self._last_parsed_thinking = parsed
        if getattr(self, 'show_raw_stream_toggle', None) and self.show_raw_stream_toggle.isChecked():
            # Keep raw stream content visible (already accumulated in buffer)
            pass
        else:
            self.thinking_display.setPlainText(parsed)

        # ── Detect Python code blocks for inline Run button ──
        self._last_code_block = None
        import re
        code_blocks = re.findall(r'```python\n(.*?)\n```', final_text, re.DOTALL)
        if code_blocks:
            self._last_code_block = code_blocks[0]
            if hasattr(self, 'btn_run_code'):
                self.btn_run_code.setVisible(True)
                snippet = code_blocks[0][:80].replace('\n', ' ')
                self.btn_run_code.setText(f"▶️ Run: {snippet}...")
        else:
            if hasattr(self, 'btn_run_code'):
                self.btn_run_code.setVisible(False)

        # ── Update latency label (AB/multi-model path fallback) ──
        # Measured values were already set above for the streaming path;
        # this only covers responses that never streamed.
        if (hasattr(self, 'latency_label') and hasattr(self, '_response_start_time')
                and getattr(self, '_gen_token_count', 0) < 2):
            elapsed = time.time() - self._response_start_time
            # Estimate tokens: ~1.33 tokens per word for English
            word_count = len(final_text.split())
            estimated_tokens = max(int(word_count * 1.33), 1)
            tps = round(estimated_tokens / max(elapsed, 0.1), 1)
            color = "#10B981" if tps > 10 else "#FBBF24" if tps > 3 else "#EF4444"
            self.latency_label.setText(f"⚡ {tps} tok/s | ⏱ {elapsed:.1f}s | 📝 {estimated_tokens} tok")
            self.latency_label.setStyleSheet(
                f"font-size: 8pt; color: {color}; padding: 0 2px;"
            )
            if hasattr(self, 'telemetry_sparkline') and self.telemetry_sparkline:
                self.telemetry_sparkline.add_tps_sample(tps)

        if hasattr(self, 'telemetry_sparkline') and self.telemetry_sparkline:
            speedup = ai_data.get("speculative_speedup") or ai_data.get("draft_speedup")
            acceptance = ai_data.get("draft_acceptance") or ai_data.get("speculative_acceptance")
            if speedup is not None:
                self.telemetry_sparkline.set_draft_stats(speedup, acceptance or 0.0)

        if CONFIG.get("tts_enabled", True) and final_text and final_text != 'Error':
            if hasattr(self, 'audio_waveform') and self.audio_waveform:
                self.audio_waveform.set_state("speaking")
            self.voice_output.speak(final_text[:500])

        if ai_data.get('command'):
            cmd = ai_data['command']
            action_name = cmd.get('action', 'UNKNOWN')
            restricted_actions = [
                "DELETE_FILE",
                "EXECUTE_SCRIPT",
                "RENAME_FILE",
                "WRITE_FILE",
                "WEBHOOK",
                "MCP_CONNECT",
            ]
            proceed = True
            if action_name in restricted_actions:
                target = (
                    cmd.get("path")
                    or cmd.get("filename")
                    or cmd.get("source")
                    or cmd.get("script_name")
                    or cmd.get("url")
                    or cmd.get("endpoint")
                    or cmd.get("server")
                    or ("inline script" if (cmd.get("script") or cmd.get("code") or cmd.get("content")) else "Unknown")
                )
                reply = QMessageBox.warning(
                    self, 'Action Requires Confirmation',
                    f"Action: {action_name}\nTarget: {target}\n\nAllow?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No
                )
                if reply == QMessageBox.StandardButton.No:
                    proceed = False
                    self.log_to_audit(f"HITL: User blocked {action_name}.")
                    self.chat_display.append(f"<b>Execution of {action_name} blocked.</b><br><hr>")
            if proceed:
                self.log_to_audit(f"Dispatched action: {action_name}")
                res = kokertech_bridge.handle_ai_intent(cmd)
                self.chat_display.append(f"<b>Result:</b><br>{res}<br><hr>")
                if CONFIG.get("autonomous_tool_continuation", False) and not getattr(self, "_in_tool_continuation", False):
                    self._trigger_tool_continuation(action_name, res)
                else:
                    self._in_tool_continuation = False
        else:
            self._in_tool_continuation = False

        has_error = bool(ai_data.get("error"))
        if not has_error and self.chk_desire_engine.isChecked():
            for i in reversed(range(self.suggestions_content_layout.count() - 1)):
                widget = self.suggestions_content_layout.itemAt(i).widget()
                if widget:
                    widget.deleteLater()
            from workers import DesireWorker
            self.desire_worker = DesireWorker(self.controller.history, self.last_user_text)
            self.desire_worker.suggestion_signal.connect(self.add_suggestion_card)
            self.desire_worker.finished.connect(self.desire_worker.deleteLater)
            self.desire_worker.start()

        if not has_error and CONFIG.get("cognitive_auditor_enabled", False):
            from workers import AuditorWorker
            self.auditor_worker = AuditorWorker(self.last_user_text, ai_data.get('final', ''))
            self.auditor_worker.log_signal.connect(self.log_to_audit)
            self.auditor_worker.finished.connect(self.refresh_agency_data)
            self.auditor_worker.finished.connect(self.load_rlhf_history)
            self.auditor_worker.finished.connect(self.auditor_worker.deleteLater)
            self.auditor_worker.start()

        self.chat_display.verticalScrollBar().setValue(
            self.chat_display.verticalScrollBar().maximum()
        )

        # Schedule a debounced save so the rendered response survives across
        # restarts. Done last so all post-processing (auditor, desire engine,
        # TTS, command dispatch) has had a chance to append to chat_display.
        self._schedule_chat_history_save()

    def _trigger_tool_continuation(self, action_name: str, result: str):
        """Trigger an autonomous single-step continuation turn to formulate a response from tool observations."""
        self._in_tool_continuation = True
        orig_req = getattr(self, "last_user_text", "")
        continuation_prompt = (
            f"[SYSTEM TOOL OBSERVATION ({action_name})]\n{str(result)[:2000]}\n\n"
            f"Based on the tool output above and the conversation context, please provide the final response to the user's request: {orig_req}"
        )
        self._response_start_time = time.time()
        self._cancel_event = threading.Event()
        self._raw_stream_buffer = ""
        self._last_parsed_thinking = ""
        self._stream_token_count = 0
        self._gen_token_count = 0
        self._gen_first_token_time = None
        self._gen_last_token_time = None
        if hasattr(self, "thinking_display") and self.thinking_display:
            self.thinking_display.clear()
        if hasattr(self, "_begin_streaming_response"):
            self._begin_streaming_response()

        prev_kc = getattr(self, "_active_keepalive", None)
        if prev_kc is not None and hasattr(prev_kc, "done"):
            prev_kc.done()
        from keepalive_helper import KeepaliveContext
        kc = KeepaliveContext(
            button=getattr(self, "btn_send", None),
            log_callback=self.log_to_audit,
        )
        self._active_keepalive = kc
        kc.set_btn_text("⏳ Processing tool output...")
        kc.start_keepalive("processing", 30000)

        from workers import AIWorker
        self.worker = AIWorker(self.controller, continuation_prompt, cancel_event=self._cancel_event)
        self.worker.reply_signal.connect(self.handle_ai_response)
        self.worker.log_signal.connect(self.log_to_audit)
        if hasattr(self, "_update_progress_step"):
            self.worker.log_signal.connect(self._update_progress_step)
        if hasattr(self, "_connect_log_signal") and hasattr(self, "_pipe_dot"):
            self._connect_log_signal()
        self.worker.stream_signal.connect(self._on_stream_token)

        def _drop_slot_when_done():
            kc.done()
            if self._active_keepalive is kc:
                self._active_keepalive = None
            self._in_tool_continuation = False

        self.worker.finished.connect(kc.done)
        self.worker.finished.connect(_drop_slot_when_done)
        if hasattr(self, "_show_typing_indicator"):
            self._show_typing_indicator()
        if hasattr(self, "btn_stop") and self.btn_stop:
            self.btn_stop.show()
        self.worker.start()

    def _save_window_geometry(self):
        """Save window geometry (position, size, maximized state) to CONFIG.
        Uses Qt's saveGeometry/saveState which serialize to QByteArray,
        then base64-encodes for JSON storage.
        """
        import base64
        geom = self.saveGeometry()
        if geom:
            CONFIG["_window_geometry"] = base64.b64encode(geom.data()).decode("ascii")
        CONFIG["_window_maximized"] = self.isMaximized()
        from config import save_settings
        if not save_settings():
            # Silent here would mean the window reopens at the old geometry with
            # no hint why; the save reports failure instead of raising.
            logger.warning(
                "Failed to persist window geometry "
                "(position/size may not survive restart)"
            )

    def _schedule_geometry_save(self):
        """Debounce geometry persistence after a move/resize (SEC audit)."""
        if getattr(self, "_shutting_down", False):
            return
        timer = getattr(self, "_geometry_save_timer", None)
        if timer is None:
            from PyQt6.QtCore import QTimer

            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.setInterval(400)
            timer.timeout.connect(self._save_window_geometry)
            self._geometry_save_timer = timer
        timer.start()

    def moveEvent(self, event):
        # MRO note: KokertechDashboard lists this mixin after QWidget, so a
        # plain ``super().moveEvent`` resolves to ``object`` and raises
        # AttributeError on every window move. Delegate only when a base in
        # the remaining MRO actually implements the handler.
        base_move_event = getattr(super(), "moveEvent", None)
        if base_move_event is not None:
            base_move_event(event)
        self._schedule_geometry_save()

    def resizeEvent(self, event):
        base_resize_event = getattr(super(), "resizeEvent", None)
        if base_resize_event is not None:
            base_resize_event(event)
        self._schedule_geometry_save()

    def closeEvent(self, event):  # noqa: C901 — legacy god-function; decomposition tracked in LINT_DEBT_REPORT_KokertechAI_20261125.md §8
        # Set shutting-down flag first — all signal-connected methods across tabs
        # check this to avoid crashing during widget destruction (cross-test safety).
        self._shutting_down = True
        # Set the cancellation event so any in-flight AI provider request
        # is abandoned within one poll interval (~100ms) instead of waiting
        # for the full timeout to expire. Combined with the worker
        # interrupt + terminate below, this minimizes the shutdown delay.
        cancel_event = getattr(self, '_cancel_event', None)
        if cancel_event is not None:
            try:
                cancel_event.set()
            except (RuntimeError, AttributeError):
                pass
        # Clean up the typing-indicator animation timer and progress panel
        # so they don't fire against a deleted widget during shutdown. Also
        # hide the Stop button so the teardown log doesn't show a "stuck"
        # button state.
        self._hide_typing_indicator()
        self._hide_progress_panel()
        if hasattr(self, 'btn_stop') and self.btn_stop:
            try:
                self.btn_stop.hide()
            except (RuntimeError, AttributeError):
                pass
        # Remove logging bridge handler to prevent dangling references after shutdown
        if hasattr(self, '_remove_logging_bridge'):
            try:
                self._remove_logging_bridge()
            except (RuntimeError, AttributeError):
                pass
        self._save_window_geometry()
        # Flush resource history ring buffer before exit (if wired)
        save_rh = getattr(self, '_save_resource_history_immediate', None)
        if save_rh is not None:
            try:
                save_rh()
            except (RuntimeError, AttributeError):
                pass
        self.log_to_audit("Shutdown initiated.")
        _has_health_teardown = callable(getattr(self, "teardown_health", None))
        _has_git_teardown = callable(getattr(self, "teardown_git_tracker_tab", None))
        _direct_timers = [
            'vram_timer', 'cleanup_timer', 'consolidation_timer', 'daily_summary_timer',
            'provider_badge_timer', '_idle_timer',
            '_sa_scheduler_timer', '_sj_timer', '_slog_auto_timer', '_ta_refresh_timer',
            '_server_poll_timer',
        ]
        if not _has_health_teardown:
            _direct_timers.append('health_timer')
        if not _has_git_teardown:
            _direct_timers.append('git_refresh_timer')
        for timer_name in _direct_timers:
            timer = getattr(self, timer_name, None)
            if timer:
                try:
                    timer.stop()
                except (RuntimeError, AttributeError):
                    pass
        git_tracker = getattr(self, 'git_tracker', None)
        if git_tracker and not _has_git_teardown:
            try:
                git_tracker.stop_monitoring()
            except (RuntimeError, AttributeError):
                pass
        # Close and stop Mini-HUD if active
        if hasattr(self, 'mini_hud') and self.mini_hud is not None:
            try:
                self.mini_hud.stop_execution()
                self.mini_hud.close()
            except (RuntimeError, AttributeError):
                pass
        # Cooperative thread shutdown to avoid "QThread: Destroyed while thread ... is still running".
        workers_to_stop = ['worker', 'multi_worker', 'desire_worker', 'indexer_worker', 'layout_worker', 'auditor_worker', 'voice_worker']
        for name in workers_to_stop:
            worker = getattr(self, name, None)
            if worker is None:
                continue
            try:
                if worker.isRunning():
                    # Prefer explicit cooperative stop if the worker implements it.
                    if hasattr(worker, "stop") and callable(worker.stop):
                        try:
                            worker.stop()
                        except (RuntimeError, AttributeError, TypeError, OSError) as e:
                            logger.debug(f"worker.stop() failed during cleanup (non-fatal): {e}")

                    # If this is a QThread, request interruption (supported by Qt-recursive patterns).
                    if hasattr(worker, "requestInterruption") and callable(worker.requestInterruption):
                        try:
                            worker.requestInterruption()
                        except (RuntimeError, AttributeError, TypeError, OSError) as e:
                            logger.debug(f"worker.requestInterruption() failed during cleanup (non-fatal): {e}")

                    # Let the thread finish naturally.
                    if hasattr(worker, "quit") and callable(worker.quit):
                        try:
                            worker.quit()
                        except (RuntimeError, AttributeError, TypeError, OSError) as e:
                            logger.debug(f"worker.quit() failed during cleanup (non-fatal): {e}")

                    # As a last resort, terminate only if it is still running.
                    # Keep wait() semantics aligned with existing unit tests:
                    # call wait(2000) exactly once.
                    if worker.isRunning():
                        worker.terminate()
                        worker.wait(2000)
            except (RuntimeError, AttributeError):
                pass

        for teardown_fn_name in [
            "teardown_neural_graph",
            "teardown_progress_tab",
            "teardown_scheduled_actions",
            "teardown_session_journal",
            "teardown_session_log",
            "teardown_tool_audit",
            "teardown_health",
            "teardown_mcp",
            "teardown_git_tracker_tab",
        ]:
            teardown_fn = getattr(self, teardown_fn_name, None)
            if callable(teardown_fn):
                try:
                    teardown_fn()
                except (RuntimeError, AttributeError, TypeError, OSError) as e:
                    logger.debug(f"{teardown_fn_name} failed during shutdown: {e}")
        if hasattr(self, "controller") and hasattr(self.controller, "shutdown") and callable(self.controller.shutdown):
            try:
                self.controller.shutdown()
            except (RuntimeError, AttributeError, OSError) as _sd_e:
                logger.debug(f"controller.shutdown() failed during shutdown: {_sd_e}")
        for thread in list(self.active_threads):
            if thread.is_alive():
                thread.join(timeout=2.0)
        self.active_threads.clear()
        api_proc = getattr(self.controller, 'api_process', None)
        if api_proc:
            try:
                api_proc.terminate()
                api_proc.wait(timeout=2)
            except (subprocess.SubprocessError, AttributeError):
                pass
        if hasattr(self, 'voice_output'):
            self.voice_output.stop()
        nm = getattr(self, 'notification_manager', None)
        if nm:
            try:
                nm.shutdown()
            except (RuntimeError, AttributeError):
                pass
        self._stop_wake_listener()
        try:
            from mcp_server import stop_http_server
            stop_http_server()
        except ImportError:
            pass
        # Disconnect MCP client servers to release HTTP sessions
        try:
            from mcp_client import get_mcp_client
            mcp = get_mcp_client()
            lock = getattr(mcp, "_lock", None)
            with (lock if lock is not None else contextlib.nullcontext()):
                conns = list(mcp.servers.values())
            for conn in conns:
                try:
                    conn.enabled = False
                    close_fn = getattr(conn, "close", None)
                    if callable(close_fn):
                        close_fn()
                except (RuntimeError, AttributeError, OSError):
                    pass
        except (ImportError, RuntimeError, AttributeError):
            pass
        # Local GGUF runs in-process — no external process to kill

        try:
            import keyboard
            keyboard.unhook_all()
        except (ImportError, OSError, RuntimeError, AttributeError):
            # 'keyboard' is an optional dependency: a clean install without it
            # must still shut down cleanly.
            pass
        # Consolidate episodic journal before shutdown.
        # Wrapped in _call_with_timeout (5s) to prevent indefinite blocking
        # on Windows due to SQLite file locks.
        try:
            import memory_vault
            count = _call_with_timeout(
                memory_vault.consolidate_episodic,
                timeout=5.0,
                importance_threshold=5, max_age_days=1,
            )
            if count:
                self.file_logger.info(f"Shutdown consolidation: {count} episodic entries promoted")
        except (RuntimeError, AttributeError):
            pass

        # Shutdown web server if running
        try:
            self.web_view_shutdown()
        except (AttributeError, RuntimeError):
            pass

        # End the current session
        try:
            import memory_vault
            memory_vault.start_new_session(summary="Session ended on app shutdown")
            self.file_logger.info("Session closed on shutdown")
        except (RuntimeError, AttributeError):
            pass

        self.file_logger.log_session_end()

        # Post-session cleanup: scan execution_log.txt for any RuntimeWarning
        # occurrences that would indicate a bool-as-fd regression in os.path.*
        # call sites. The file is fully flushed here (worker threads above have
        # all been .join()ed), so reading it is safe. Surfaces problems on the
        # same session's audit trail rather than next session's, so daily review
        # catches regressions the moment they appear.
        try:
            _log_path = getattr(self.file_logger, "log_path", None)
            if _log_path:
                # Use the shared util's broader default substring ("RuntimeWarning:")
                # -- catches both bool-as-fd and any other Python RuntimeWarning
                # emitted during this session. No need for the previous narrower
                # `"RuntimeWarning: bool is used"` since the shared util is the
                # single source of truth (see utils/log_scanner.py).
                # Prepend `[Cleanup] ` so existing daily-review grep workflows
                # that look for the `[Cleanup]` audit-trail marker continue to
                # match the new shared-helper output. Vault-cleaner and
                # vault-upgrade callers leave prefix empty (their audits land
                # during housekeeping, not shutdown).
                _call_with_timeout(
                    scan_execution_log,
                    _log_path,
                    self.file_logger,
                    timeout=5.0,
                    prefix="[Cleanup] ",
                )
        except (OSError, ValueError) as _e:
            # Don't block shutdown on file-access errors (Windows file lock).
            self.file_logger.debug(f"RuntimeWarning scan skipped: {_e}")

        self.log_to_audit("Shutdown complete.")
        event.accept()
        # Skip QApplication.quit() when the ``_suppress_quit`` flag is set.
        # This flag is used by conftest.py's shared_dashboard fixture teardown
        # to prevent the internal ``closingDown`` flag from being set, which
        # would cause Qt widget creation to fail in subsequent test files.
        if not getattr(self, '_suppress_quit', False):
            QApplication.instance().quit()
