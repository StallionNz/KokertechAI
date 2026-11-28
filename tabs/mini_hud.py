"""
tabs/mini_hud.py — Desktop mini-Kokertechai / Floating Command Palette.

Lightweight, frameless, spotlight-style HUD overlay providing:
  - Rapid AI prompts with streaming response & latency tracking
  - Safe shell command execution (prefixed with '!')
  - Plugin actions and discovery (prefixed with '/')
  - Memory vault search (prefixed with '?')
  - In-app and global hotkey invocation (Ctrl+Space / Ctrl+Alt+Space)
  - Zero-Trust Invariant compliance: PyQt6 GUI thread affinity,
    canonical layout pattern, high-DPI scaling, and explicit exception tuples.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Any, List, Optional, Tuple

from PyQt6.QtCore import (
    QEvent,
    QPoint,
    QSettings,
    QThread,
    QTimer,
    Qt,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QAction,
    QGuiApplication,
    QColor,
    QIcon,
    QKeyEvent,
    QKeySequence,
    QPainter,
    QPen,
    QPixmap,
    QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QPushButton,
    QSizeGrip,
    QSystemTrayIcon,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from config import CONFIG, _resolve_bundled_dir
from logging_config import get_logger

logger = get_logger(name="MiniHUD")

_HUD_STYLE = """
QDialog {
    background-color: transparent;
}
QFrame#hud_container {
    background-color: rgba(15, 23, 42, 0.97);
    border: 2px solid #3B82F6;
    border-radius: 12px;
}
QLabel#hud_title {
    font-size: 11pt;
    font-weight: bold;
    color: #60A5FA;
}
QLabel#hud_badge {
    background-color: #1E293B;
    border: 1px solid #334155;
    border-radius: 10px;
    padding: 2px 8px;
    font-size: 8pt;
    color: #94A3B8;
}
QLabel#hud_mode_badge {
    background-color: #1E3A8A;
    border: 1px solid #3B82F6;
    border-radius: 10px;
    padding: 2px 10px;
    font-size: 8pt;
    font-weight: bold;
    color: #93C5FD;
}
QPushButton#hud_btn_close {
    background-color: transparent;
    border: none;
    color: #94A3B8;
    font-size: 11pt;
    font-weight: bold;
    padding: 2px 6px;
    border-radius: 4px;
}
QPushButton#hud_btn_close:hover {
    background-color: #EF4444;
    color: #FFFFFF;
}
QLineEdit#hud_input {
    background-color: #1E293B;
    border: 1px solid #3B82F6;
    border-radius: 6px;
    padding: 8px 12px;
    font-size: 12pt;
    color: #F8FAFC;
    selection-background-color: #3B82F6;
}
QLineEdit#hud_input:focus {
    border: 2px solid #60A5FA;
    background-color: #0F172A;
}
QPushButton#hud_btn_run {
    background-color: #2563EB;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 6px 14px;
    font-weight: bold;
    font-size: 9pt;
}
QPushButton#hud_btn_run:hover {
    background-color: #3B82F6;
}
QPushButton#hud_btn_stop {
    background-color: #DC2626;
    color: #FFFFFF;
    border: none;
    border-radius: 6px;
    padding: 6px 14px;
    font-weight: bold;
    font-size: 9pt;
}
QPushButton#hud_btn_stop:hover {
    background-color: #EF4444;
}
QPushButton.hud_chip {
    background-color: #1E293B;
    border: 1px solid #334155;
    border-radius: 11px;
    padding: 2px 10px;
    font-size: 8pt;
    color: #CBD5E1;
}
QPushButton.hud_chip:hover {
    background-color: #334155;
    border-color: #60A5FA;
    color: #FFFFFF;
}
QTextBrowser#hud_output {
    background-color: #0B0F19;
    border: 1px solid #1E293B;
    border-radius: 6px;
    color: #E2E8F0;
    font-family: 'Consolas', 'Cascadia Code', monospace;
    font-size: 9.5pt;
    padding: 8px;
}
QPushButton.hud_action_btn {
    background-color: #1E293B;
    border: 1px solid #334155;
    border-radius: 4px;
    color: #CBD5E1;
    padding: 3px 8px;
    font-size: 8.5pt;
}
QPushButton.hud_action_btn:hover {
    background-color: #334155;
    color: #FFFFFF;
}
QLabel#hud_status {
    color: #94A3B8;
    font-size: 8.5pt;
}
QLabel#hud_hints {
    color: #64748B;
    font-size: 8pt;
}
QListWidget#hud_action_list {
    background-color: #0B0F19;
    border: 1px solid #1E293B;
    border-radius: 6px;
    color: #E2E8F0;
    font-size: 9.5pt;
    padding: 4px;
}
QListWidget#hud_action_list::item {
    background-color: transparent;
    border-radius: 4px;
    padding: 6px 10px;
    color: #CBD5E1;
}
QListWidget#hud_action_list::item:hover {
    background-color: #1E293B;
    color: #FFFFFF;
}
QListWidget#hud_action_list::item:selected {
    background-color: #1E3A8A;
    border: 1px solid #3B82F6;
    color: #FFFFFF;
}
"""


@dataclass
class OmniAction:
    """Represents an executable action, tab navigation, or setting in the Spotlight Omnibar."""

    id: str
    category: str  # "Tab", "Action", "Setting", "Vault"
    title: str
    description: str = ""
    shortcut: str = ""
    icon: str = "⚡"
    keywords: List[str] = field(default_factory=list)
    callback: Optional[Any] = None


def fuzzy_score(query: str, target: str) -> float:
    """Compute fuzzy match score between query and target string.

    Returns 0.0 if not a match, or a score up to 1.0.
    """
    q = query.lower().strip()
    t = target.lower().strip()
    if not q:
        return 1.0
    if q == t:
        return 1.0
    if t.startswith(q):
        return 0.95
    if q in t:
        words = t.split()
        if any(w.startswith(q) for w in words):
            return 0.90
        return 0.80
    # Subsequence matching
    idx = 0
    score = 0.0
    streak = 0
    for char in q:
        found = t.find(char, idx)
        if found == -1:
            return 0.0
        if found == idx:
            streak += 1
            score += 0.2 + (streak * 0.1)
        else:
            streak = 0
            score += 0.1
        idx = found + 1
    return min(0.75, score / (len(q) * 0.5 + len(t) * 0.1))


def score_action(query: str, action: OmniAction) -> float:
    """Score an action against a query across title, description, and keywords."""
    scores = [
        fuzzy_score(query, action.title) * 1.2,
        fuzzy_score(query, action.description) * 0.8,
    ]
    for kw in action.keywords:
        scores.append(fuzzy_score(query, kw) * 1.1)
    return max(scores) if scores else 0.0


class CommandWorker(QThread):
    """Executes a system shell command safely in a background thread."""

    output_signal = pyqtSignal(str, int)  # output_text, exit_code
    error_signal = pyqtSignal(str)

    def __init__(self, command: str, timeout: int = 15):
        super().__init__()
        self.command = command
        self.timeout = timeout

    def run(self):
        try:
            from scripts.safe_subprocess import run_with_limits, MemoryLimitExceeded
            start = time.time()
            creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            proc = run_with_limits(  # noqa: S604
                self.command,
                shell=True,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                creationflags=creationflags,
            )
            elapsed = time.time() - start
            out = proc.stdout or ""
            err = proc.stderr or ""
            combined = (out + ("\n" + err if err else "")).strip()
            if not combined:
                combined = f"(Command completed with exit code {proc.returncode} in {elapsed:.2f}s, no output)"
            self.output_signal.emit(combined, proc.returncode)
        except subprocess.TimeoutExpired:
            self.error_signal.emit(f"Command timed out after {self.timeout}s.")
        except MemoryLimitExceeded as e:
            self.error_signal.emit(f"Memory limit exceeded: {e}")
        except (subprocess.SubprocessError, OSError, ValueError, RuntimeError, UnicodeDecodeError, TypeError, AttributeError) as e:
            self.error_signal.emit(f"Execution error: {e}")


class PluginWorker(QThread):
    """Executes a Kokertech plugin safely in a background thread."""

    result_signal = pyqtSignal(str, bool)  # result_text, is_success
    error_signal = pyqtSignal(str)

    def __init__(self, action: str, params: dict):
        super().__init__()
        self.action = action
        self.params = params

    def run(self):
        try:
            import plugin_registry
            reg = getattr(plugin_registry, "registry", None)
            if reg is None:
                self.error_signal.emit("Plugin registry not available.")
                return

            # Case-insensitive resolution
            target_cmd = self.action.upper()
            if target_cmd not in reg.plugins:
                matches = [k for k in reg.plugins if k.upper() == target_cmd]
                if matches:
                    target_cmd = matches[0]
                else:
                    avail = ", ".join(sorted(reg.plugins.keys())[:10])
                    self.error_signal.emit(
                        f"Plugin '{self.action}' not found. Available: {avail}..."
                    )
                    return

            intent = {"action": target_cmd}
            if self.params and isinstance(self.params, dict):
                intent.update(self.params)

            if hasattr(reg, "execute"):
                res = reg.execute(target_cmd, self.params)
            elif hasattr(reg, "execute_command"):
                res = reg.execute_command(intent)
            else:
                self.error_signal.emit(
                    f"Plugin registry has no execution method for '{target_cmd}'."
                )
                return

            from plugin_registry import result_indicates_failure
            # Same predicate the registry uses for health scoring: ❌ refusals
            # and [BLOCKED] denials are failures, not successes.
            success = not result_indicates_failure(res)
            self.result_signal.emit(str(res), success)
        except (RuntimeError, ValueError, KeyError, OSError, TypeError, AttributeError, IndexError, ImportError) as e:
            self.error_signal.emit(f"Plugin error: {e}")


class SearchWorker(QThread):
    """Searches memory vault in a background thread."""

    result_signal = pyqtSignal(str)
    error_signal = pyqtSignal(str)

    def __init__(self, query: str):
        super().__init__()
        self.query = query

    def run(self):
        try:
            import memory_vault
            start = time.time()
            hits = memory_vault.fts5_search(self.query, top_k=5)
            elapsed = (time.time() - start) * 1000

            if not hits:
                self.result_signal.emit(f"🔍 No memory vault matches found for '{self.query}'.")
                return

            lines = [f"🔍 Found {len(hits)} memory result(s) in {elapsed:.1f}ms:\n"]
            for idx, hit in enumerate(hits, 1):
                if isinstance(hit, dict):
                    category = hit.get("category", "memory")
                    summary = hit.get("summary", "")
                    snippet = hit.get("snippet", hit.get("content", ""))
                    ts = hit.get("timestamp", "")
                elif isinstance(hit, (tuple, list)):
                    # memory_vault.fts5_search returns: (rowid, source, content, score)
                    category = str(hit[1]) if len(hit) > 1 else "memory"
                    content = str(hit[2]) if len(hit) > 2 else ""
                    score = hit[3] if len(hit) > 3 else 0.0
                    summary = content[:80].strip()
                    snippet = content
                    ts = f"score: {float(score):.2f}" if isinstance(score, (int, float)) else str(score)
                else:
                    category = "memory"
                    summary = str(hit)[:80].strip()
                    snippet = str(hit)
                    ts = ""

                lines.append(f"[{idx}] [{category.upper()}] {summary} ({ts})")
                if snippet and snippet != summary:
                    lines.append(f"    {snippet[:200].strip()}\n")
            self.result_signal.emit("\n".join(lines))
        except (RuntimeError, ValueError, OSError, KeyError, AttributeError, TypeError, IndexError) as e:
            self.error_signal.emit(f"Search error: {e}")


from tabs.neon_companion import NeonCompanionWidget  # [REW-4]


class MiniHudDialog(QDialog):
    """Desktop Mini-HUD / Floating Command Palette overlay.

    Non-modal floating spotlight window for instantaneous AI prompts,
    quick shell commands, plugin triggering, and memory search without
    disrupting main desktop activities.

    Signals:
        send_to_main_requested(str): Emitted when prompt or result is sent
            to the main window chat input.
        action_completed(str, str): Emitted on completion with (mode, result).
        hud_closed(): Emitted when HUD closes or hides.
    """

    send_to_main_requested = pyqtSignal(str)
    action_completed = pyqtSignal(str, str)
    hud_closed = pyqtSignal()
    tab_switch_requested = pyqtSignal(str)
    action_triggered = pyqtSignal(str)
    setting_toggled = pyqtSignal(str, bool)

    MODE_AI = "ai"
    MODE_CMD = "cmd"
    MODE_PLUGIN = "plugin"
    MODE_SEARCH = "search"
    MODE_PALETTE = "palette"

    def __init__(self, parent: Optional[QWidget] = None, controller: Optional[Any] = None):
        super().__init__(None)
        self._parent = parent
        self._controller = controller
        self._active_worker: Optional[QThread] = None
        self._retired_workers: List[QThread] = []
        self._cancel_event = threading.Event()
        self._history: List[str] = []
        self._history_index: int = -1
        self._last_mode: str = self.MODE_AI
        self._omnibar_action_explicitly_selected: bool = False
        self._start_time: float = 0.0
        self._initial_positioned = False
        self._drag_offset: Optional[QPoint] = None
        self._click_through = False
        self._companion_only = False
        self._closing = False
        self._tray: Optional[QSystemTrayIcon] = None
        self._tray_menu: Optional[QMenu] = None
        self._tray_companion_action: Optional[QAction] = None
        self._tray_click_through_action: Optional[QAction] = None
        self._tray_roaming_action: Optional[QAction] = None
        self._companion_settings = QSettings("KokertechAI", "Kokertech Ai Hub")
        self._state_reset_timer = QTimer(self)
        self._state_reset_timer.setSingleShot(True)
        self._state_reset_timer.timeout.connect(self._restore_idle_state)
        self._pending_state_reset_ms = 0
        self.companion: Optional[NeonCompanionWidget] = None
        self._actions: List[OmniAction] = []
        self._setup_omni_registry()

        self._setup_window_properties()
        self._setup_ui()
        self._setup_shortcuts()
        self._setup_companion()
        self._setup_tray_controls()
        self._update_mode_indicator("")

    def _setup_window_properties(self):
        """Configure a resizable, frameless floating companion window."""
        self.setWindowTitle("Kokertech Ai Hub")
        self.setMinimumSize(220, 240)
        self.setWindowFlags(
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(False)
        self.setStyleSheet(_HUD_STYLE)

    def _setup_ui(self):
        """Build canonical UI layout conforming to PyQt6 canary invariant."""
        root_layout = QVBoxLayout()
        root_layout.setContentsMargins(6, 6, 6, 6)
        root_layout.setSpacing(0)

        # Outer rounded container frame
        self.container_frame = QFrame()
        self.container_frame.setObjectName("hud_container")
        self.container_frame.setMinimumSize(480, 300)
        container_layout = QVBoxLayout()
        container_layout.setContentsMargins(14, 12, 14, 12)
        container_layout.setSpacing(10)
        self.container_frame.setLayout(container_layout)
        root_layout.addWidget(self.container_frame)

        # ── 1. Header Bar ──
        header_layout = QHBoxLayout()
        header_layout.setSpacing(8)

        self.title_label = QLabel("[-K-] ♉ Kokertech Ai Hub")
        self.title_label.setObjectName("hud_title")
        self.title_label.setToolTip("Drag here to move the Hub")
        header_layout.addWidget(self.title_label)

        self.mode_badge = QLabel("💬 Ask AI")
        self.mode_badge.setObjectName("hud_mode_badge")
        header_layout.addWidget(self.mode_badge)

        active_provider = CONFIG.get("active_provider", "local_llm")
        self.provider_badge = QLabel(f"⚪ {active_provider}")
        self.provider_badge.setObjectName("hud_badge")
        header_layout.addWidget(self.provider_badge)

        header_layout.addStretch(1)

        self.btn_close = QPushButton("✕")
        self.btn_close.setObjectName("hud_btn_close")
        self.btn_close.setToolTip("Close HUD (Esc)")
        self.btn_close.clicked.connect(self.hide_hud)
        header_layout.addWidget(self.btn_close)

        self.header_bar = QWidget()
        self.header_bar.setLayout(header_layout)
        container_layout.addWidget(self.header_bar)
        self._drag_widgets = [self.header_bar, self.title_label, self.mode_badge, self.provider_badge]
        for drag_widget in self._drag_widgets:
            drag_widget.installEventFilter(self)

        # ── 2. Input Row ──
        input_layout = QHBoxLayout()
        input_layout.setSpacing(8)

        self.prompt_icon = QLabel("⚡")
        self.prompt_icon.setStyleSheet("font-size: 13pt; color: #60A5FA;")
        input_layout.addWidget(self.prompt_icon)

        self.input_edit = QLineEdit()
        self.input_edit.setObjectName("hud_input")
        self.input_edit.setPlaceholderText(
            "Ask AI, >actions, !command, /plugin, ?search... (↵ Run, Esc Close, Ctrl+↵ Main)"
        )
        self.input_edit.setClearButtonEnabled(True)
        self.input_edit.textChanged.connect(self._on_input_text_changed)
        self.input_edit.returnPressed.connect(self.submit)
        self.input_edit.installEventFilter(self)
        input_layout.addWidget(self.input_edit, stretch=1)

        self.btn_run = QPushButton("▶ Run")
        self.btn_run.setObjectName("hud_btn_run")
        self.btn_run.setToolTip("Execute prompt or command (Enter)")
        self.btn_run.clicked.connect(self.submit)
        input_layout.addWidget(self.btn_run)

        self.btn_stop = QPushButton("⏹ Stop")
        self.btn_stop.setObjectName("hud_btn_stop")
        self.btn_stop.setToolTip("Cancel execution")
        self.btn_stop.clicked.connect(self.stop_execution)
        self.btn_stop.hide()
        input_layout.addWidget(self.btn_stop)

        container_layout.addLayout(input_layout)

        # ── 3. Quick Action Chips Row ──
        chips_layout = QHBoxLayout()
        chips_layout.setSpacing(6)

        chip_actions = QPushButton("⚡ Actions")
        chip_actions.setProperty("class", "hud_chip")
        chip_actions.setToolTip("Command palette / actions & workspaces (or type >)")
        chip_actions.clicked.connect(lambda: self._set_input_prefix(">"))
        chips_layout.addWidget(chip_actions)

        chip_ai = QPushButton("💬 AI")
        chip_ai.setProperty("class", "hud_chip")
        chip_ai.clicked.connect(lambda: self._set_input_prefix(""))
        chips_layout.addWidget(chip_ai)

        chip_cmd = QPushButton("! Shell")
        chip_cmd.setProperty("class", "hud_chip")
        chip_cmd.clicked.connect(lambda: self._set_input_prefix("!"))
        chips_layout.addWidget(chip_cmd)

        chip_plugin = QPushButton("/ Plugins")
        chip_plugin.setProperty("class", "hud_chip")
        chip_plugin.clicked.connect(lambda: self._set_input_prefix("/"))
        chips_layout.addWidget(chip_plugin)

        chip_search = QPushButton("? Vault")
        chip_search.setProperty("class", "hud_chip")
        chip_search.clicked.connect(lambda: self._set_input_prefix("?"))
        chips_layout.addWidget(chip_search)

        chip_sys = QPushButton("🖥️ SysStatus")
        chip_sys.setProperty("class", "hud_chip")
        chip_sys.clicked.connect(lambda: self._quick_trigger("/system_status"))
        chips_layout.addWidget(chip_sys)

        chip_voice = QPushButton("🎙️ Voice")
        chip_voice.setProperty("class", "hud_chip")
        chip_voice.setToolTip("Start voice dictation (hands-free VAD)")
        chip_voice.clicked.connect(self._toggle_voice_dictation)
        chips_layout.addWidget(chip_voice)

        chips_layout.addStretch(1)
        container_layout.addLayout(chips_layout)

        # ── 3b. Omnibar Action List (Command Palette) ──
        self.action_list = QListWidget()
        self.action_list.setObjectName("hud_action_list")
        self.action_list.setMinimumHeight(140)
        self.action_list.setMaximumHeight(360)
        self.action_list.itemClicked.connect(self._on_action_item_clicked)
        self.action_list.itemDoubleClicked.connect(self._on_action_item_clicked)
        self.action_list.hide()
        container_layout.addWidget(self.action_list)

        # ── 4. Output Display Area ──
        self.output_view = QTextBrowser()
        self.output_view.setObjectName("hud_output")
        self.output_view.setOpenExternalLinks(False)
        self.output_view.setMinimumHeight(140)
        self.output_view.setMaximumHeight(360)
        self.output_view.setPlaceholderText("AI output and responses appear here...")
        container_layout.addWidget(self.output_view)

        # ── 5. Footer & Status Bar ──
        footer_layout = QHBoxLayout()
        footer_layout.setSpacing(8)

        self.status_label = QLabel("⚡ Ready")
        self.status_label.setObjectName("hud_status")
        footer_layout.addWidget(self.status_label)

        footer_layout.addStretch(1)

        self.btn_speak = QPushButton("🔊 Speak")
        self.btn_speak.setProperty("class", "hud_action_btn")
        self.btn_speak.setToolTip("Read response aloud via Piper TTS")
        self.btn_speak.clicked.connect(self._speak_output)
        footer_layout.addWidget(self.btn_speak)

        self.btn_copy = QPushButton("📋 Copy")
        self.btn_copy.setProperty("class", "hud_action_btn")
        self.btn_copy.clicked.connect(self._copy_output)
        footer_layout.addWidget(self.btn_copy)

        self.btn_send_main = QPushButton("↗ Send to Main")
        self.btn_send_main.setProperty("class", "hud_action_btn")
        self.btn_send_main.setToolTip("Send content to main chat input (Ctrl+Enter)")
        self.btn_send_main.clicked.connect(self._send_to_main)
        footer_layout.addWidget(self.btn_send_main)

        self.btn_clear = QPushButton("🗑️ Clear")
        self.btn_clear.setProperty("class", "hud_action_btn")
        self.btn_clear.clicked.connect(self.clear)
        footer_layout.addWidget(self.btn_clear)

        self.hints_label = QLabel("↵ Run | Esc Close | Ctrl+↵ Main")
        self.hints_label.setObjectName("hud_hints")
        footer_layout.addWidget(self.hints_label)

        self.resize_grip = QSizeGrip(self)
        self.resize_grip.setToolTip("Drag to resize the Hub")
        footer_layout.addWidget(self.resize_grip, alignment=Qt.AlignmentFlag.AlignBottom)

        container_layout.addLayout(footer_layout)

        # Canonical binding invariant
        self.setLayout(root_layout)

        # Zero-Trust Dialog Invariant: In QDialog, push buttons default to autoDefault=True,
        # which causes Enter/Return key presses to trigger the first button (btn_close)
        # or call accept(), dismissing the HUD. Explicitly disable autoDefault and default.
        for btn in self.findChildren(QPushButton):
            btn.setAutoDefault(False)
            btn.setDefault(False)

    def _setup_companion(self):
        """Create the independent transparent mascot window."""
        self.companion = NeonCompanionWidget()
        self.companion.setWindowTitle("Kokertech Ai Hub Companion")
        self.companion.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.companion.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.companion.resize(260, 292)
        self.companion.activated.connect(self._open_from_companion)
        self.companion.context_requested.connect(self._show_companion_menu)
        self.companion.roaming_changed.connect(self._sync_roaming_action)
        self.companion.destroyed.connect(self._on_companion_destroyed)
        self._load_companion_preferences()

    def _on_companion_destroyed(self, *_args):
        self.companion = None
        self._state_reset_timer.stop()
        self._pending_state_reset_ms = 0

    def _setup_tray_controls(self):
        """Add tray recovery controls when the desktop provides a system tray."""
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return
        icon_path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
            "kokertech_icon.png",
        )
        icon = QIcon(icon_path) if os.path.isfile(icon_path) else QApplication.windowIcon()
        if icon.isNull():
            pixmap = QPixmap(32, 32)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(92, 255, 190), 3))
            painter.setBrush(QColor(7, 24, 34, 235))
            painter.drawEllipse(3, 3, 26, 26)
            painter.setPen(QPen(QColor(133, 255, 210), 2))
            painter.drawLine(10, 13, 13, 13)
            painter.drawLine(19, 13, 22, 13)
            painter.drawArc(10, 15, 12, 9, 200 * 16, 140 * 16)
            painter.end()
            icon = QIcon(pixmap)
        self._tray = QSystemTrayIcon(icon, self)
        self._tray.setToolTip("Kokertech Ai Hub — click to show controls")
        self._tray.activated.connect(self._on_tray_activated)
        self._tray_menu = QMenu()
        show_action = QAction("Show Kokertech Ai Hub", self._tray_menu)
        show_action.triggered.connect(self.show_hud)
        self._tray_menu.addAction(show_action)
        self._tray_click_through_action = self._create_click_through_action(self._tray_menu)
        self._tray_menu.addAction(self._tray_click_through_action)
        self._tray_companion_action = self._create_companion_mode_action(self._tray_menu)
        self._tray_menu.addAction(self._tray_companion_action)
        self._tray_roaming_action = self._create_roaming_action(self._tray_menu)
        self._tray_menu.addAction(self._tray_roaming_action)
        self._create_character_pack_menu(self._tray_menu)
        pause_action = QAction("Pause mascot animation", self._tray_menu)
        pause_action.setCheckable(True)
        pause_action.toggled.connect(self._set_animation_paused)
        self._tray_menu.addAction(pause_action)
        self._tray_menu.addSeparator()
        exit_action = QAction("Exit Kokertech Ai Hub", self._tray_menu)
        exit_action.triggered.connect(QApplication.quit)
        self._tray_menu.addAction(exit_action)
        self._tray.setContextMenu(self._tray_menu)
        self._tray.show()

    def _sync_companion_action(self, enabled: bool):
        if self._tray_companion_action is not None:
            was_blocked = self._tray_companion_action.blockSignals(True)
            self._tray_companion_action.setChecked(enabled)
            self._tray_companion_action.blockSignals(was_blocked)

    def _create_click_through_action(self, parent):
        action = QAction("Click-through (Ctrl+Alt+Shift+X)", parent)
        action.setCheckable(True)
        action.toggled.connect(self.set_click_through)
        return action

    def _create_roaming_action(self, parent):
        action = QAction("Roam within screen", parent)
        action.setCheckable(True)
        action.setChecked(self.companion.roaming if self.companion is not None else False)
        action.toggled.connect(self._set_roaming)
        return action

    def _create_character_pack_menu(self, parent):
        menu = QMenu("Character artwork", parent)
        if parent is not None:
            parent.addMenu(menu)
        choose_action = QAction("Choose character pack folder…", menu)
        choose_action.setToolTip(
            "Folder of Qt-supported animated or still images named idle, working, "
            "attention, or success; a shared idle, mascot, or animation image is also supported."
        )
        choose_action.triggered.connect(self._choose_character_pack)
        menu.addAction(choose_action)
        reset_action = QAction("Use built-in neon mascot", menu)
        reset_action.triggered.connect(self._reset_character_pack)
        menu.addAction(reset_action)
        return menu

    def _reset_character_pack(self):
        if self.companion is not None:
            self.companion.set_character_pack(None)
            self._companion_settings.setValue("companion/pack_root", "builtin")
            self._set_companion_state(self.companion.animation_state)

    def _load_companion_preferences(self):
        if self.companion is None:
            return
        pack_root = self._companion_settings.value("companion/pack_root", "", type=str)
        if pack_root == "builtin":
            self.companion.set_character_pack(None)
        elif pack_root:
            if not self.companion.set_character_pack(pack_root):
                self._companion_settings.remove("companion/pack_root")
        else:
            default_pack = os.path.join(_resolve_bundled_dir("assets"), "mascot")
            if os.path.isdir(default_pack):
                self.companion.set_character_pack(default_pack)
        self.companion.set_roaming(
            self._companion_settings.value("companion/roaming", False, type=bool)
        )

    def _choose_character_pack(self):
        start_dir = self.companion.character_pack if self.companion.character_pack else os.path.expanduser("~")
        dialog_parent = self if self.isVisible() else (
            self.companion if self.companion is not None and self.companion.isVisible() else None
        )
        folder = QFileDialog.getExistingDirectory(
            dialog_parent,
            "Choose a Kokertech Ai Hub character pack",
            start_dir,
            QFileDialog.Option.ShowDirsOnly,
        )
        if folder and self.companion is not None:
            if self.companion.set_character_pack(folder):
                self._companion_settings.setValue("companion/pack_root", self.companion.character_pack)
                self._set_companion_state(self.companion.animation_state)
                self.status_label.setText(f"Mascot pack: {os.path.basename(folder)}")
            else:
                self.status_label.setText(
                    "Pack not loaded — add Qt-supported idle/working/attention/success images, "
                    "or one shared idle, mascot, or animation image."
                )
                self.show_hud()

    def _set_roaming(self, enabled: bool):
        if self.companion is not None:
            self.companion.set_roaming(enabled)
            self._companion_settings.setValue("companion/roaming", enabled)

    def _sync_roaming_action(self, enabled: bool):
        if self._tray_roaming_action is not None:
            blocked = self._tray_roaming_action.blockSignals(True)
            self._tray_roaming_action.setChecked(enabled)
            self._tray_roaming_action.blockSignals(blocked)

    # ── Public preference API for external panels (Settings tab) ──
    # The Settings panel drives the same code paths as the tray/context
    # menus, so both surfaces stay in sync through roaming_changed and
    # _sync_roaming_action.

    def companion_roaming(self) -> bool:
        """Current companion roaming preference (False without a companion)."""
        return self.companion.roaming if self.companion is not None else False

    def set_companion_roaming(self, enabled: bool):
        """Enable/disable companion roaming and persist the preference."""
        self._set_roaming(enabled)

    def companion_pack_root(self) -> str:
        """Selected character-pack folder ('' = built-in procedural mascot)."""
        return self.companion.character_pack if self.companion is not None else ""

    def set_companion_pack_root(self, pack_root: str) -> bool:
        """Apply a character-pack folder; return False if it was rejected.

        Pass the empty string to fall back to the built-in procedural
        mascot; use _reset_character_pack() instead when the user wants
        the built-in mascot persisted as their explicit choice.
        """
        if self.companion is None:
            return False
        if not self.companion.set_character_pack(pack_root):
            return False
        self._companion_settings.setValue("companion/pack_root", self.companion.character_pack)
        self._set_companion_state(self.companion.animation_state)
        return True

    def _open_from_companion(self):
        self._set_companion_state("attention", reset_after_ms=1100)
        self.show_hud()

    def _set_companion_state(self, state: str, reset_after_ms: int = 0):
        if self._closing:
            return
        if self.companion is not None:
            self.companion.set_animation_state(state)
            self._state_reset_timer.stop()
            self._pending_state_reset_ms = max(0, reset_after_ms) if state != "idle" else 0
            self._resume_state_reset()

    def _pause_state_reset(self):
        if self._state_reset_timer.isActive():
            remaining = self._state_reset_timer.remainingTime()
            if remaining > 0:
                self._pending_state_reset_ms = remaining
            self._state_reset_timer.stop()

    def _resume_state_reset(self):
        if (
            self._pending_state_reset_ms > 0
            and self.companion is not None
            and self.companion.isVisible()
            and not self._closing
        ):
            self._state_reset_timer.start(self._pending_state_reset_ms)
            self._pending_state_reset_ms = 0

    def _restore_idle_state(self):
        self._pending_state_reset_ms = 0
        self._set_companion_state("idle")

    def _create_companion_mode_action(self, parent):
        action = QAction("Show floating companion", parent)
        action.setCheckable(True)
        action.setChecked(True)
        action.toggled.connect(self.set_companion_only)
        return action

    def _show_companion_menu(self, global_pos: QPoint):
        menu = QMenu(self)
        show_action = QAction("Open Kokertech Ai Hub", menu)
        show_action.triggered.connect(self.show_hud)
        menu.addAction(show_action)
        click_through_action = self._create_click_through_action(menu)
        click_through_action.setChecked(self._click_through)
        menu.addAction(click_through_action)
        menu.addAction(self._create_roaming_action(menu))
        self._create_dock_snap_menu(menu)
        self._create_character_pack_menu(menu)
        pause_action = QAction("Pause mascot animation", menu)
        pause_action.setCheckable(True)
        pause_action.setChecked(self.companion._paused)
        pause_action.toggled.connect(self._set_animation_paused)
        menu.addAction(pause_action)
        hide_action = QAction("Hide companion", menu)
        hide_action.triggered.connect(self._hide_companion)
        menu.addAction(hide_action)
        menu.exec(global_pos)

    def _create_dock_snap_menu(self, parent_menu: QMenu):
        """Create 'Snap to Screen...' submenu for multi-monitor dock placement [EXT-27]."""
        screens = QGuiApplication.screens()
        if not screens:
            return None

        snap_menu = parent_menu.addMenu("Snap to Screen...")
        primary_screen = QGuiApplication.primaryScreen()

        corners = [
            ("Top-Left", "top_left"),
            ("Top-Right", "top_right"),
            ("Bottom-Left", "bottom_left"),
            ("Bottom-Right", "bottom_right"),
        ]

        for idx, scr in enumerate(screens):
            geo = scr.availableGeometry()
            is_primary = (scr == primary_screen)
            scr_title = f"Screen {idx + 1}"
            if is_primary:
                scr_title += " (Primary)"
            scr_title += f" [{geo.width()}x{geo.height()}]"

            screen_menu = snap_menu.addMenu(scr_title)
            for corner_name, corner_key in corners:
                action = QAction(corner_name, screen_menu)
                action.triggered.connect(
                    lambda _checked=False, s_idx=idx, c_key=corner_key: self.snap_companion_to(s_idx, c_key)
                )
                screen_menu.addAction(action)

        return snap_menu

    def snap_companion_to(self, screen_index: int, corner: str):
        """Snap companion widget to a specified screen and corner [EXT-27].

        Args:
            screen_index: Target monitor index in QGuiApplication.screens().
            corner: One of 'top_left', 'top_right', 'bottom_left', 'bottom_right'.
        """
        if self.companion is None:
            return
        if not self.companion.snap_to_screen(screen_index, corner):
            return

        try:
            self._companion_settings.setValue("companion/dock_screen", screen_index)
            self._companion_settings.setValue("companion/dock_corner", corner)
        except (AttributeError, RuntimeError):
            # intentional: settings persistence error fallback
            pass

    def _on_tray_activated(self, reason):
        if reason in (QSystemTrayIcon.ActivationReason.Trigger,
                      QSystemTrayIcon.ActivationReason.DoubleClick):
            self.show_hud()

    def set_companion_only(self, enabled: bool):
        """Show only the mascot while keeping the Hub available in the tray."""
        if self.companion is None:
            self.show_hud()
            return
        self._companion_only = enabled
        self._sync_companion_action(enabled)
        self.hide()
        if enabled:
            self._position_companion_once()
            self.companion.show()
            self.companion.raise_()
            self._resume_state_reset()
        else:
            self._pause_state_reset()
            self.companion.hide()
            self.show_hud()

    def _position_companion_once(self):
        if self.companion is None or self.companion.property("initialPositioned"):
            return
        screen = QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            x = area.right() - self.companion.width() - 28
            y = area.y() + max(32, (area.height() - self.companion.height()) // 2)
            self.companion.move(x, y)
        self.companion.setProperty("initialPositioned", True)

    def _set_animation_paused(self, paused: bool):
        if self.companion is not None:
            self.companion.set_animation_paused(paused)

    def _hide_companion(self):
        if self.companion is not None:
            self._pause_state_reset()
            self.companion.hide()
        self._companion_only = False
        self._sync_companion_action(False)

    def set_click_through(self, enabled: bool):
        """Toggle native input transparency; tray/hotkey restores interaction."""
        self._click_through = bool(enabled)
        if self._tray_click_through_action is not None:
            was_blocked = self._tray_click_through_action.blockSignals(True)
            self._tray_click_through_action.setChecked(self._click_through)
            self._tray_click_through_action.blockSignals(was_blocked)
        if self.companion is not None:
            was_visible = self.companion.isVisible()
            self.companion.setWindowFlag(Qt.WindowType.WindowTransparentForInput, self._click_through)
            if was_visible:
                self.companion.show()
        if self._tray is not None:
            self._tray.setToolTip(
                "Kokertech Ai Hub — click-through ON; use Ctrl+Alt+Shift+X or tray menu to restore"
                if enabled else "Kokertech Ai Hub — click to show controls"
            )

    def _setup_shortcuts(self):
        """Configure keyboard accelerators."""
        esc_shortcut = QShortcut(QKeySequence("Escape"), self)
        esc_shortcut.activated.connect(self.hide_hud)

        ctrl_enter_shortcut = QShortcut(QKeySequence("Ctrl+Return"), self)
        ctrl_enter_shortcut.activated.connect(self._send_to_main)

        up_shortcut = QShortcut(QKeySequence("Up"), self)
        up_shortcut.activated.connect(self._history_up)

        down_shortcut = QShortcut(QKeySequence("Down"), self)
        down_shortcut.activated.connect(self._history_down)

    # ── Mode Detection & Affordances ───────────────────────────────────

    def _detect_mode(self, raw_text: str) -> str:
        text = raw_text.strip()
        if text.startswith(">"):
            return self.MODE_PALETTE
        if text.startswith("!"):
            return self.MODE_CMD
        if text.startswith("/"):
            return self.MODE_PLUGIN
        if text.startswith("?"):
            return self.MODE_SEARCH
        return self.MODE_AI

    def _on_input_text_changed(self, text: str):
        mode = self._detect_mode(text)
        if mode == self.MODE_PALETTE:
            self._omnibar_action_explicitly_selected = True
            query = text.strip()[1:].strip()
            self._update_action_list(query, select_first=True)
            self.action_list.show()
            self.output_view.hide()
        elif text.strip() and not text.strip().startswith(("!", "/", "?")):
            self._omnibar_action_explicitly_selected = False
            matches = self.search_actions(text.strip())
            if matches and matches[0][1] >= 0.70:
                self._update_action_list(text.strip(), select_first=False)
                self.action_list.show()
                self.output_view.hide()
            else:
                self.action_list.hide()
                self.output_view.show()
        else:
            self._omnibar_action_explicitly_selected = False
            self.action_list.hide()
            self.output_view.show()
        self._update_mode_indicator(text)

    def _update_mode_indicator(self, text: str):
        mode = self._detect_mode(text)
        action_exec_active = mode == self.MODE_PALETTE or (
            getattr(self, "_omnibar_action_explicitly_selected", False)
            and hasattr(self, "action_list")
            and not self.action_list.isHidden()
            and self.action_list.currentRow() >= 0
        )
        self._last_mode = self.MODE_PALETTE if action_exec_active else mode
        if action_exec_active:
            self.mode_badge.setText("⚡ Omnibar / Actions")
            self.mode_badge.setStyleSheet(
                "background-color: #312E81; border: 1px solid #818CF8; "
                "border-radius: 10px; padding: 2px 10px; font-size: 8pt; "
                "font-weight: bold; color: #C7D2FE;"
            )
            self.container_frame.setStyleSheet(
                "QFrame#hud_container { background-color: rgba(15, 23, 42, 0.97); "
                "border: 2px solid #818CF8; border-radius: 12px; }"
            )
        elif mode == self.MODE_CMD:
            self.mode_badge.setText("⚡ Shell Command")
            self.mode_badge.setStyleSheet(
                "background-color: #581C87; border: 1px solid #A855F7; "
                "border-radius: 10px; padding: 2px 10px; font-size: 8pt; "
                "font-weight: bold; color: #E9D5FF;"
            )
            self.container_frame.setStyleSheet(
                "QFrame#hud_container { background-color: rgba(15, 23, 42, 0.97); "
                "border: 2px solid #A855F7; border-radius: 12px; }"
            )
        elif mode == self.MODE_PLUGIN:
            self.mode_badge.setText("🧩 Plugin Action")
            self.mode_badge.setStyleSheet(
                "background-color: #064E3B; border: 1px solid #10B981; "
                "border-radius: 10px; padding: 2px 10px; font-size: 8pt; "
                "font-weight: bold; color: #A7F3D0;"
            )
            self.container_frame.setStyleSheet(
                "QFrame#hud_container { background-color: rgba(15, 23, 42, 0.97); "
                "border: 2px solid #10B981; border-radius: 12px; }"
            )
        elif mode == self.MODE_SEARCH:
            self.mode_badge.setText("🔍 Vault Search")
            self.mode_badge.setStyleSheet(
                "background-color: #78350F; border: 1px solid #F59E0B; "
                "border-radius: 10px; padding: 2px 10px; font-size: 8pt; "
                "font-weight: bold; color: #FDE68A;"
            )
            self.container_frame.setStyleSheet(
                "QFrame#hud_container { background-color: rgba(15, 23, 42, 0.97); "
                "border: 2px solid #F59E0B; border-radius: 12px; }"
            )
        else:
            self.mode_badge.setText("💬 Ask AI")
            self.mode_badge.setStyleSheet(
                "background-color: #1E3A8A; border: 1px solid #3B82F6; "
                "border-radius: 10px; padding: 2px 10px; font-size: 8pt; "
                "font-weight: bold; color: #93C5FD;"
            )
            self.container_frame.setStyleSheet(
                "QFrame#hud_container { background-color: rgba(15, 23, 42, 0.97); "
                "border: 2px solid #3B82F6; border-radius: 12px; }"
            )

    def _set_input_prefix(self, prefix: str):
        current = self.input_edit.text()
        stripped = current.lstrip("!/?> ")
        self.input_edit.setText(f"{prefix}{stripped}" if prefix else stripped)
        self.input_edit.setFocus()
        self.input_edit.setCursorPosition(len(self.input_edit.text()))
        if prefix == ">":
            self._update_action_list(stripped)
            self.action_list.show()
            self.output_view.hide()

    def _quick_trigger(self, command_str: str):
        self.input_edit.setText(command_str)
        self.submit()

    # ── History Navigation ─────────────────────────────────────────────

    def _history_up(self):
        if not self._history:
            return
        if self._history_index > 0:
            self._history_index -= 1
        else:
            self._history_index = len(self._history) - 1
        self.input_edit.setText(self._history[self._history_index])

    def _history_down(self):
        if not self._history:
            return
        if self._history_index < len(self._history) - 1:
            self._history_index += 1
            self.input_edit.setText(self._history[self._history_index])
        else:
            self._history_index = len(self._history)
            self.input_edit.clear()

    # ── Geometry & Positioning ─────────────────────────────────────────

    def reposition(self):
        """Set the Hub's first-show position near the upper center of the screen."""
        screen = QApplication.primaryScreen()
        if screen is None:
            return
        geo = screen.availableGeometry()
        width = min(740, max(520, int(geo.width() * 0.55)))
        x = geo.x() + (geo.width() - width) // 2
        y = geo.y() + max(40, int(geo.height() * 0.15))
        target_h = max(260, self.sizeHint().height() if self.sizeHint().height() > 0 else 320)
        self.resize(width, target_h)
        self.move(x, y)

    def toggle_visibility(self):
        """Toggle between the compact mascot and expanded Hub panel."""
        if self.isVisible():
            self.set_companion_only(True)
        elif self.companion is not None and self.companion.isVisible():
            self.show_hud()
        else:
            self.set_companion_only(True)

    def show_hud(self):
        self._pause_state_reset()
        if not self._initial_positioned:
            self.reposition()
            self._initial_positioned = True
        self._companion_only = False
        self._sync_companion_action(False)
        if self.companion is not None:
            self.companion.hide()
        self.show()
        self.raise_()
        self.activateWindow()
        self.input_edit.setFocus()
        self.input_edit.selectAll()

    def hide_hud(self):
        self.hide()
        if self.companion is not None:
            self._position_companion_once()
            self.companion.show()
            self.companion.raise_()
            self._companion_only = True
            self._resume_state_reset()
        self.hud_closed.emit()

    # ── Omnibar & Action Registry ──────────────────────────────────────

    def _setup_omni_registry(self):
        """Populate the default registry of tabs, system actions, and settings toggles."""
        self._actions.clear()

        # 1. Workspaces & Tabs
        tabs_data = [
            ("tab:chat", "💬 Chat", "Main conversational canvas & prompt flow", "Alt+1", "💬", ["chat", "core", "conversation", "prompt", "talk"]),
            ("tab:quick_actions", "⚡ Quick Actions", "One-click automation recipes & utilities", "", "⚡", ["quick", "actions", "recipes", "macros"]),
            ("tab:audio", "🎙️ Audio / Speech", "Voice synthesis, transcription & wake words", "", "🎙️", ["audio", "voice", "speech", "tts", "stt", "mic"]),
            ("tab:computer_use", "👁️ Computer Use", "Screen capture & desktop vision control", "", "👁️", ["computer", "vision", "screen", "mouse", "ocr"]),
            ("tab:memory_vault", "🧠 Memory Vault", "Hybrid vector + FTS5 long-term memory", "Alt+2", "🧠", ["vault", "memory", "fts5", "vector", "search", "recall"]),
            ("tab:neural_graph", "🕸️ Neural Graph", "Knowledge graph visualization & connections", "", "🕸️", ["graph", "knowledge", "nodes", "graphrag", "neural"]),
            ("tab:session_journal", "📜 Session Journal", "Episodic memory timeline & logs", "", "📜", ["journal", "episodic", "history", "sessions"]),
            ("tab:doc_pipeline", "📁 Document Pipeline", "Ingest & chunk PDFs, markdown, code", "", "📁", ["doc", "pipeline", "pdf", "ingest", "files", "rag"]),
            ("tab:health", "⚙️ System Health", "Diagnostics, GPU, CPU, RAM & locks", "Alt+3", "⚙️", ["health", "diagnostics", "cpu", "ram", "gpu", "vram"]),
            ("tab:mcp_client", "🔌 MCP Client", "Model Context Protocol tools & servers", "", "🔌", ["mcp", "tools", "servers", "protocols"]),
            ("tab:git_tracker", "🗂️ Git Tracker", "Repository diffs, snapshots & commits", "", "🗂️", ["git", "tracker", "commits", "diff", "branch"]),
            ("tab:workflows", "🔄 Workflows", "Multi-step YAML automation pipelines", "", "🔄", ["workflow", "pipeline", "dag", "automation", "yaml"]),
            ("tab:scheduled_tasks", "🕒 Scheduled Tasks", "Cron jobs & recurring automation tasks", "", "🕒", ["schedule", "cron", "timer", "tasks"]),
            ("tab:rag_lab", "🧪 RAG Lab", "Retrieval experimentation & benchmarks", "Alt+4", "🧪", ["rag", "retrieval", "search", "lab"]),
            ("tab:rlhf_trainer", "🎯 RLHF Tuning", "Feedback collection & alignment scoring", "", "🎯", ["rlhf", "tuning", "reward", "alignment", "feedback"]),
            ("tab:persona_ab", "🎭 Persona A/B", "Side-by-side agent persona comparison", "", "🎭", ["persona", "ab", "compare", "agents"]),
            ("tab:theme_studio", "🎨 Theme Studio", "Custom styling, fonts & color palettes", "", "🎨", ["theme", "style", "css", "colors", "dark"]),
            ("tab:settings", "🔧 Settings", "Model selection, API keys & preferences", "Alt+5", "🔧", ["settings", "config", "preferences", "model"]),
            ("tab:plugin_store", "🧩 Plugin Store", "Discover, enable & manage plugins", "", "🧩", ["plugins", "store", "marketplace"]),
            ("tab:session_stats", "📊 Session Stats", "Token usage, speed & latency analytics", "", "📊", ["stats", "analytics", "tokens", "velocity"]),
            ("tab:tool_audit", "🛠️ Tool Audit", "Security log of tool executions", "", "🛠️", ["audit", "security", "tools", "calls"]),
            ("tab:web_view", "🌐 Web View", "Embedded browser preview & docs", "", "🌐", ["web", "browser", "html", "preview"]),
        ]
        for tid, title, desc, shortcut, icon, kws in tabs_data:
            self.register_action(OmniAction(
                id=tid,
                category="Tab",
                title=f"Go to {title}",
                description=desc,
                shortcut=shortcut,
                icon=icon,
                keywords=kws,
                callback=lambda t=title: self._execute_switch_tab(t),
            ))

        # 2. Executive Actions
        actions_data = [
            ("act:inspector", "Toggle Inspector Drawer", "Open/close right-hand telemetry & audit drawer", "Ctrl+\\", "📊", ["inspector", "drawer", "sidebar", "audit"], self._execute_toggle_inspector),
            ("act:run_gates", "Run All 12 Quality Gates", "Execute python scripts/run_all_gates.py", "Ctrl+Shift+G", "🛡️", ["gates", "quality", "test", "verification"], lambda: self._execute_script_action("python scripts/run_all_gates.py")),
            ("act:run_tests", "Run Chunked Full Test Suite", "Execute python scripts/run_parallel_chunked.py", "Ctrl+Shift+T", "🧪", ["test", "pytest", "chunked", "suite"], lambda: self._execute_script_action("python scripts/run_parallel_chunked.py")),
            ("act:rebuild_fts5", "Rebuild Memory Vault FTS5 Index", "Regenerate SQLite full-text search tables", "Ctrl+Shift+R", "🔄", ["fts5", "index", "rebuild", "vault", "sqlite"], self._execute_rebuild_fts5),
            ("act:ui_preview", "Capture UI Snapshot Preview", "Execute scripts/capture_ui_preview.py offscreen", "", "📸", ["snapshot", "screenshot", "preview", "ui"], lambda: self._execute_script_action("python scripts/capture_ui_preview.py")),
            ("act:benchmark_spec", "Benchmark Speculative Drafting", "Run multi-provider speculative inference benchmark", "", "⚡", ["speculative", "benchmark", "drafting", "speedup"], lambda: self._execute_script_action("python scripts/benchmark_speculative.py --synthetic")),
            ("act:clear_chat", "Clear Current Chat Canvas", "Reset active chat conversation and message cards", "Ctrl+Shift+X", "🧹", ["clear", "reset", "wipe", "clean", "chat"], self._execute_clear_chat),
            ("act:global_search", "Open Global Vault Deep Search", "Search across history, journal, and vault", "Ctrl+Shift+F", "🔍", ["global", "search", "history", "journal", "deep"], self._execute_open_global_search),
            ("act:voice_dictation", "Start Voice Dictation", "Toggle speech-to-text dictation listener", "Ctrl+Alt+V", "🎙️", ["voice", "dictation", "listen", "speech"], self._toggle_voice_dictation),
        ]
        for aid, title, desc, shortcut, icon, kws, cb in actions_data:
            self.register_action(OmniAction(
                id=aid,
                category="Action",
                title=title,
                description=desc,
                shortcut=shortcut,
                icon=icon,
                keywords=kws,
                callback=cb,
            ))

        # 3. Settings Toggles
        toggles_data = [
            ("toggle:freeform", "Toggle Freeform Mode", "Uncensored direct model completion without system framing", "freeform_mode", "🔓", ["freeform", "uncensored", "raw"]),
            ("toggle:intent_router", "Toggle Intent Router", "Pre-routing user queries to specialized sub-agents", "intent_router_enabled", "🧭", ["intent", "router", "subagents"]),
            ("toggle:mock_mode", "Toggle Mock Mode", "Simulate LLM outputs for rapid offline testing", "mock_mode", "🎭", ["mock", "simulate", "offline", "test"]),
            ("toggle:kv_cache_prefix", "Toggle KV Cache Static Prefix", "Preserve static system message for 0-latency KV cache reuse", "kv_cache_static_prefix", "⚡", ["kv", "cache", "prefix", "static", "speed"]),
            ("toggle:roaming_mascot", "Toggle Roaming Companion Mascot", "Allow procedural neon mascot to roam screen boundaries", "companion/roaming", "👾", ["roam", "mascot", "companion", "neon"]),
        ]
        for tid, title, desc, config_key, icon, kws in toggles_data:
            self.register_action(OmniAction(
                id=tid,
                category="Setting",
                title=title,
                description=f"{desc} (Key: {config_key})",
                shortcut="",
                icon=icon,
                keywords=kws,
                callback=lambda k=config_key, t=title: self._execute_toggle_setting(k, t),
            ))

    def register_action(self, action: OmniAction):
        """Register a new action in the Omnibar registry."""
        self._actions.append(action)

    def get_actions(self) -> List[OmniAction]:
        """Return all registered actions."""
        return list(self._actions)

    def search_actions(self, query: str) -> List[Tuple[OmniAction, float]]:
        """Fuzzy search actions matching query, sorted descending by score."""
        q = query.strip()
        if not q:
            return [(a, 1.0) for a in self._actions]
        results = []
        for a in self._actions:
            sc = score_action(q, a)
            if sc > 0.0:
                results.append((a, sc))
        results.sort(key=lambda x: x[1], reverse=True)
        return results

    def _update_action_list(self, query: str, select_first: bool = True):
        """Populate self.action_list with matching actions."""
        self.action_list.clear()
        matches = self.search_actions(query)
        for action, _ in matches[:25]:
            item = QListWidgetItem()
            shortcut_str = f"  [{action.shortcut}]" if action.shortcut else ""
            item.setText(f"{action.icon}  {action.title}{shortcut_str}  •  {action.description}")
            item.setData(Qt.ItemDataRole.UserRole, action.id)
            item.setToolTip(f"{action.title}\n{action.description}\nCategory: {action.category}\nShortcut: {action.shortcut}")
            self.action_list.addItem(item)
        if self.action_list.count() > 0:
            self.action_list.setCurrentRow(0 if select_first else -1)

    def _on_action_item_clicked(self, item: QListWidgetItem):
        self._execute_selected_action(item)

    def _execute_selected_action(self, item: Optional[QListWidgetItem] = None):
        target_item = item or self.action_list.currentItem()
        if target_item is None:
            return
        action_id = target_item.data(Qt.ItemDataRole.UserRole)
        action = next((a for a in self._actions if a.id == action_id), None)
        if action is None:
            return
        self.status_label.setText(f"⚡ Executed: {action.title}")
        self.action_triggered.emit(action.id)
        if callable(action.callback):
            try:
                action.callback()
            except (RuntimeError, OSError, ValueError, TypeError, KeyError, AttributeError) as e:
                self.status_label.setText(f"❌ Error: {e}")
                self.output_view.setText(f"Action execution error:\n{e}")
                self.output_view.show()
                self.action_list.hide()

    def set_palette_mode(self):
        """Open HUD and immediately switch into Omnibar command palette mode."""
        self.show_hud()
        self._set_input_prefix(">")

    def _execute_switch_tab(self, tab_title: str):
        """Switch parent main window to target tab and close HUD."""
        clean_name = tab_title.strip()
        if self._parent and hasattr(self._parent, "_switch_to_tab_by_name"):
            self._parent._switch_to_tab_by_name(clean_name)
        self.tab_switch_requested.emit(clean_name)
        self.status_label.setText(f"📂 Navigated to: {clean_name}")
        self.hide_hud()

    def _execute_toggle_inspector(self):
        """Toggle right-side inspector drawer on main window."""
        if self._parent and hasattr(self._parent, "_toggle_inspector_drawer"):
            self._parent._toggle_inspector_drawer()
            self.status_label.setText("📊 Inspector drawer toggled")
        else:
            self.status_label.setText("Inspector drawer not available")
        self.hide_hud()

    def _execute_toggle_setting(self, config_key: str, title: str):
        """Toggle boolean setting and persist immediately."""
        if config_key.startswith("companion/"):
            new_val = not self.companion_roaming()
            self.set_companion_roaming(new_val)
        else:
            current = bool(CONFIG.get(config_key, False))
            new_val = not current
            CONFIG[config_key] = new_val
            try:
                from config import save_settings
                if not save_settings():
                    logger.warning(
                        f"Failed to save setting {config_key}: config write failed"
                    )
            except (RuntimeError, OSError, TypeError) as e:
                logger.warning(f"Failed to save setting {config_key}: {e}")
        state_str = "ON" if new_val else "OFF"
        self.status_label.setText(f"⚙️ {title}: {state_str}")
        self.setting_toggled.emit(config_key, new_val)
        self.output_view.setText(f"⚙️ Setting Updated:\n  {title}\n  Key: {config_key}\n  Value: {state_str}")
        self.output_view.show()
        self.action_list.hide()

    def _execute_rebuild_fts5(self):
        """Rebuild SQLite FTS5 full-text search index."""
        try:
            import memory_vault
            rebuilder = getattr(memory_vault, "rebuild_fts_index", None) or getattr(memory_vault, "rebuild_fts5_index", None)
            if rebuilder is not None:
                res = rebuilder()
                self.status_label.setText(f"🔄 FTS5 Index rebuilt ({res})")
                self.output_view.setText(f"Memory Vault FTS5 Index rebuilt successfully.\nResult: {res}")
            else:
                self.status_label.setText("🔄 FTS5 rebuilder not found")
                self.output_view.setText("memory_vault.rebuild_fts_index() not found.")
        except (RuntimeError, OSError, ValueError, TypeError) as e:
            self.status_label.setText(f"❌ Rebuild error: {e}")
            self.output_view.setText(f"FTS5 rebuild error:\n{e}")
        self.output_view.show()
        self.action_list.hide()

    def _execute_clear_chat(self):
        """Clear the current conversational chat history in main window."""
        if self._parent:
            target_canvas = getattr(self._parent, "chat_display", None)
            if target_canvas is None:
                target_canvas = getattr(self._parent, "output_history", None)
            if target_canvas is not None and hasattr(target_canvas, "clear"):
                try:
                    target_canvas.clear()
                    for reg_attr in ("_code_blocks", "code_registry"):
                        reg_obj = getattr(self._parent, reg_attr, None)
                        if isinstance(reg_obj, dict):
                            reg_obj.clear()
                    self.status_label.setText("🧹 Chat canvas cleared")
                    self.hide_hud()
                    return
                except (RuntimeError, AttributeError) as exc:
                    logger.debug("Chat canvas clear ignored: %s", exc)
        self.status_label.setText("Chat canvas not accessible")

    def _execute_open_global_search(self):
        """Open the 3-way historical global vault search dialog."""
        if self._parent and hasattr(self._parent, "_open_global_search"):
            self.hide_hud()
            self._parent._open_global_search()
        else:
            self.status_label.setText("Global Search available when main window active")

    def _execute_script_action(self, script_cmd: str):
        """Execute a Python utility script via background CommandWorker."""
        self.output_view.clear()
        self.output_view.show()
        self.action_list.hide()
        self._execute_command(script_cmd)

    def eventFilter(self, watched, event):
        """Move the frameless Hub by dragging its header, with a Qt fallback."""
        if watched == self.input_edit and event.type() == QEvent.Type.KeyPress:
            key = event.key()
            if key == Qt.Key.Key_Down:
                if not self.action_list.isHidden() and self.action_list.count() > 0:
                    cur = self.action_list.currentRow()
                    nxt = (cur + 1) % self.action_list.count() if cur >= 0 else 0
                    self.action_list.setCurrentRow(nxt)
                    self._omnibar_action_explicitly_selected = True
                    self._update_mode_indicator(self.input_edit.text())
                    return True
            elif key == Qt.Key.Key_Up:
                if not self.action_list.isHidden() and self.action_list.count() > 0:
                    cur = self.action_list.currentRow()
                    prv = (cur - 1 + self.action_list.count()) % self.action_list.count() if cur >= 0 else self.action_list.count() - 1
                    self.action_list.setCurrentRow(prv)
                    self._omnibar_action_explicitly_selected = True
                    self._update_mode_indicator(self.input_edit.text())
                    return True
            elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                raw_text = self.input_edit.text().strip()
                if (
                    not self.action_list.isHidden()
                    and self.action_list.currentRow() >= 0
                    and (raw_text.startswith(">") or self._omnibar_action_explicitly_selected)
                ):
                    self._execute_selected_action()
                    return True
            elif key == Qt.Key.Key_Escape:
                if not self.action_list.isHidden():
                    if self.input_edit.text().strip().startswith(">"):
                        self.input_edit.clear()
                    self._omnibar_action_explicitly_selected = False
                    self.action_list.hide()
                    self.output_view.show()
                    self._update_mode_indicator(self.input_edit.text())
                    return True

        if watched in self._drag_widgets:
            if event.type() == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                global_pos = event.globalPosition().toPoint()
                handle = self.windowHandle()
                if handle is not None and handle.startSystemMove():
                    self._drag_offset = None
                else:
                    self._drag_offset = global_pos - self.frameGeometry().topLeft()
                    return True
            elif event.type() == QEvent.Type.MouseMove and self._drag_offset is not None:
                self.move(event.globalPosition().toPoint() - self._drag_offset)
                return True
            elif event.type() == QEvent.Type.MouseButtonRelease:
                self._drag_offset = None
        return super().eventFilter(watched, event)

    # ── Action Execution ───────────────────────────────────────────────

    def submit(self):
        """Parse input, route to target execution engine, and track latency."""
        # If Ctrl is held, user triggered send-to-main (Ctrl+Enter); do not execute in HUD
        if QApplication.keyboardModifiers() & Qt.KeyboardModifier.ControlModifier:
            return

        raw_text = self.input_edit.text().strip()
        if not raw_text:
            return

        # Record history
        if not self._history or self._history[-1] != raw_text:
            self._history.append(raw_text)
        self._history_index = len(self._history)

        mode = self._detect_mode(raw_text)
        if mode == self.MODE_PALETTE:
            self.btn_run.show()
            self.btn_stop.hide()
            self._execute_selected_action()
            return
        elif (
            not self.action_list.isHidden()
            and self.action_list.currentRow() >= 0
            and self._omnibar_action_explicitly_selected
        ):
            self.btn_run.show()
            self.btn_stop.hide()
            self._execute_selected_action()
            return

        if not self.action_list.isHidden():
            self.action_list.hide()
            self.output_view.show()
        self._omnibar_action_explicitly_selected = False

        self._state_reset_timer.stop()
        self._set_companion_state("working")
        self._start_time = time.time()
        self._cancel_event.clear()

        # UI state during execution
        self.btn_run.hide()
        self.btn_stop.show()

        if mode == self.MODE_CMD:
            cmd = raw_text[1:].strip()
            self._execute_command(cmd)
        elif mode == self.MODE_PLUGIN:
            plugin_cmd = raw_text[1:].strip()
            self._execute_plugin(plugin_cmd)
        elif mode == self.MODE_SEARCH:
            query = raw_text[1:].strip()
            self._execute_search(query)
        else:
            self._execute_ai(raw_text)

    def _execute_command(self, command: str):
        if not command:
            self._on_action_completed("cmd", "No command provided.", is_success=False)
            return

        try:
            from services.tool_execution_service import CommandPolicyGuard, RiskLevel
            risk, reason = CommandPolicyGuard.screen_command(command)
            if risk == RiskLevel.DESTRUCTIVE:
                self._on_action_completed(
                    "cmd",
                    f"⛔ Blocked by CommandPolicyGuard: {reason}",
                    is_success=False,
                )
                return
        except (ImportError, OSError, ValueError, RuntimeError, TypeError):
            pass  # graceful fallback

        self.status_label.setText(f"⏳ Executing: !{command[:30]}...")
        self.output_view.clear()

        worker = CommandWorker(command)
        self._active_worker = worker
        worker.output_signal.connect(
            lambda out, code: self._on_action_completed(
                "cmd", out, is_success=(code == 0)
            )
        )
        worker.error_signal.connect(
            lambda err: self._on_action_completed("cmd", err, is_success=False)
        )
        worker.finished.connect(self._reset_worker_state)
        worker.start()

    def _execute_plugin(self, plugin_str: str):
        if not plugin_str:
            self._on_action_completed("plugin", "No plugin specified.", is_success=False)
            return

        parts = plugin_str.split(maxsplit=1)
        action = parts[0].strip()
        raw_params = parts[1].strip() if len(parts) > 1 else ""

        # Quick discovery helper
        if action.lower() in ("help", "list", "?"):
            self._list_available_plugins()
            return

        # Simple parameter dictionary construction
        params = {}
        if raw_params:
            if raw_params.startswith("{") and raw_params.endswith("}"):
                try:
                    import json
                    params = json.loads(raw_params)
                except (ValueError, json.JSONDecodeError):
                    params = {"query": raw_params}
            else:
                params = {"query": raw_params}

        self.status_label.setText(f"⏳ Running plugin: /{action}...")
        self.output_view.clear()

        worker = PluginWorker(action, params)
        self._active_worker = worker
        worker.result_signal.connect(
            lambda res, ok: self._on_action_completed("plugin", res, is_success=ok)
        )
        worker.error_signal.connect(
            lambda err: self._on_action_completed("plugin", err, is_success=False)
        )
        worker.finished.connect(self._reset_worker_state)
        worker.start()

    def _list_available_plugins(self):
        try:
            import plugin_registry
            reg = getattr(plugin_registry, "registry", None)
            if reg and reg.plugins:
                cmds = sorted(reg.plugins.keys())
                lines = [f"🧩 Available Native Plugins ({len(cmds)} total):\n"]
                for c in cmds:
                    meta = reg.metadata.get(c, {})
                    desc = meta.get("description", "No description")
                    lines.append(f"  • /{c.lower()}: {desc}")
                res = "\n".join(lines)
            else:
                res = "No plugins registered or registry unavailable."
            self._on_action_completed("plugin", res, is_success=True)
        except (RuntimeError, ValueError, OSError) as e:
            self._on_action_completed("plugin", f"Plugin list error: {e}", is_success=False)

    def _execute_search(self, query: str):
        if not query:
            self._on_action_completed("search", "No query provided.", is_success=False)
            return

        self.status_label.setText(f"🔍 Searching vault: {query[:30]}...")
        self.output_view.clear()

        worker = SearchWorker(query)
        self._active_worker = worker
        worker.result_signal.connect(
            lambda res: self._on_action_completed("search", res, is_success=True)
        )
        worker.error_signal.connect(
            lambda err: self._on_action_completed("search", err, is_success=False)
        )
        worker.finished.connect(self._reset_worker_state)
        worker.start()

    def _execute_ai(self, prompt: str):
        self.status_label.setText("🧠 Thinking...")
        self.output_view.clear()

        # Route through AIWorker if controller available
        if self._controller is not None:
            try:
                from workers import AIWorker
                worker = AIWorker(
                    self._controller,
                    prompt,
                    cancel_event=self._cancel_event,
                    enable_streaming=True,
                )
                self._active_worker = worker
                worker.stream_signal.connect(self._on_ai_stream_token)
                worker.reply_signal.connect(self._on_ai_reply)
                worker.finished.connect(self._reset_worker_state)
                worker.start()
                return
            except (RuntimeError, ImportError) as e:
                logger.warning(f"AIWorker initialization failed: {e}")

        # Fallback provider path
        self._execute_ai_fallback(prompt)

    def _execute_ai_fallback(self, prompt: str):
        try:
            from ai_base import get_provider
            provider = get_provider(name="local_llm")

            class DirectAIWorker(QThread):
                reply_signal = pyqtSignal(dict)
                error_signal = pyqtSignal(str)

                def __init__(self, prov, p, cancel):
                    super().__init__()
                    self.prov = prov
                    self.p = p
                    self.cancel = cancel

                def run(self):
                    try:
                        if hasattr(self.prov, "chat_completion"):
                            res = self.prov.chat_completion(
                                messages=[{"role": "user", "content": self.p}],
                                cancel_event=self.cancel,
                            )
                        elif hasattr(self.prov, "generate_response"):
                            res = self.prov.generate_response(self.p, cancel_event=self.cancel)
                        else:
                            self.error_signal.emit("Provider has no compatible completion method.")
                            return

                        if not isinstance(res, dict):
                            self.reply_signal.emit({"final": str(res)})
                            return
                        if res.get("error"):
                            self.error_signal.emit(str(res.get("error")))
                            return
                        content = res.get("content", "")
                        self.reply_signal.emit({"final": content, "thinking": "", "command": None})
                    except (RuntimeError, ValueError, OSError, AttributeError, TypeError, KeyError, TimeoutError) as err:
                        self.error_signal.emit(str(err))

            worker = DirectAIWorker(provider, prompt, self._cancel_event)
            self._active_worker = worker
            worker.reply_signal.connect(self._on_ai_reply)
            worker.error_signal.connect(
                lambda err: self._on_action_completed("ai", f"❌ AI Error: {err}", is_success=False)
            )
            worker.finished.connect(self._reset_worker_state)
            worker.start()
        except (RuntimeError, ValueError, OSError, ImportError) as e:
            self._on_action_completed("ai", f"❌ AI Fallback Error: {e}", is_success=False)

    def _on_ai_stream_token(self, token: str):
        cursor = self.output_view.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(token)
        self.output_view.setTextCursor(cursor)
        self.output_view.ensureCursorVisible()

    def _on_ai_reply(self, reply_dict: dict):
        if not isinstance(reply_dict, dict):
            reply_dict = {"final": str(reply_dict)}
        final_text = reply_dict.get("final") or ""
        if not self.output_view.toPlainText().strip():
            self.output_view.setPlainText(final_text)
        is_success = not reply_dict.get("stopped", False) and not final_text.startswith("❌")
        self._on_action_completed("ai", final_text, is_success=is_success)

    def _on_action_completed(self, mode: str, result_text: str, is_success: bool = True):
        elapsed = (time.time() - self._start_time) * 1000 if self._start_time > 0 else 0
        if not self.output_view.toPlainText().strip():
            self.output_view.setPlainText(result_text)

        status_prefix = "✅" if is_success else "❌"
        self.status_label.setText(f"{status_prefix} Done ({elapsed:.0f}ms)")
        self.btn_stop.hide()
        self.btn_run.show()
        self._set_companion_state("success" if is_success else "attention", reset_after_ms=2200)
        self.action_completed.emit(mode, result_text)

        if is_success and CONFIG.get("voice_auto_speak", False) and mode == "ai":
            try:
                from acoustic_pipeline import get_acoustic_pipeline
                get_acoustic_pipeline().speak(result_text[:400])
            except (RuntimeError, OSError, ValueError):
                pass

    def _toggle_voice_dictation(self):
        """Toggle voice dictation using VAD recorder."""
        if hasattr(self, "_voice_worker") and self._voice_worker is not None and self._voice_worker.isRunning():
            self._voice_worker.stop_recording()
            self._voice_worker = None
            self.status_label.setText("Voice dictation stopped.")
            return

        try:
            from workers import VoiceRecorderWorker
            self._voice_worker = VoiceRecorderWorker()
            self._voice_worker.status_signal.connect(lambda s: self.status_label.setText(s))
            self._voice_worker.transcription_signal.connect(self._on_voice_transcribed)
            self._voice_worker.start_recording()
            self.status_label.setText("🎙️ Listening... (Speak now)")
        except (RuntimeError, OSError, ImportError) as e:
            self.status_label.setText(f"Voice error: {e}")

    def _on_voice_transcribed(self, text: str):
        if text and not text.startswith("Error:"):
            self.input_edit.setText(text)
            self.status_label.setText(f"🗣️ Heard: \"{text[:40]}\"")
            if CONFIG.get("voice_auto_submit", True):
                self.submit()
        elif text.startswith("Error:"):
            self.status_label.setText(text[:50])

    def _speak_output(self):
        """Read the current output text aloud using the acoustic pipeline."""
        content = self.output_view.toPlainText().strip()
        if content:
            try:
                from acoustic_pipeline import get_acoustic_pipeline
                get_acoustic_pipeline().speak(content[:500])
                self.status_label.setText("🔊 Speaking...")
            except (RuntimeError, OSError, ValueError) as e:
                self.status_label.setText(f"Speech error: {e}")

    def _reset_worker_state(self):
        self._active_worker = None
        self.btn_stop.hide()
        self.btn_run.show()

    def stop_execution(self):
        """Halt in-flight generation or command worker."""
        self._cancel_event.set()
        if self._active_worker is not None:
            worker = self._active_worker
            if hasattr(worker, "cancel_event") and hasattr(worker.cancel_event, "set"):
                try:
                    worker.cancel_event.set()
                except (RuntimeError, AttributeError):
                    pass
            if hasattr(worker, "requestInterruption"):
                try:
                    worker.requestInterruption()
                except (RuntimeError, AttributeError):
                    pass
            if worker.isRunning():
                try:
                    worker.wait(200)
                except (RuntimeError, AttributeError):
                    pass
            if worker.isRunning():
                self._retired_workers.append(worker)
                worker.finished.connect(
                    lambda w=worker: self._retired_workers.remove(w) if w in self._retired_workers else None
                )
            self.status_label.setText("⏹ Stopped by user.")
            self._set_companion_state("attention", reset_after_ms=2200)
        self._reset_worker_state()

    def accept(self):
        """Prevent QDialog default accept behavior from closing the HUD overlay.

        The Mini-HUD is a non-modal floating command palette; Enter key executions must
        never dismiss the HUD overlay.
        """
        pass

    def reject(self):
        """Handle Esc or reject by cleanly calling hide_hud."""
        self.hide_hud()

    def keyPressEvent(self, event: QKeyEvent):
        """Handle keyboard interactions, preventing premature overlay dismissal.

        Zero-Trust Invariant: In Qt, QDialog automatically intercepts Enter/Return
        and calls accept() or invokes autoDefault buttons, dismissing the window.
        We intercept Key_Return and Key_Enter:
        - If Ctrl is pressed, route to _send_to_main()
        - If a focused button exists (via keyboard tab navigation), click it
        - If input_edit is not focused, trigger submit() (if input_edit is focused,
          its returnPressed signal already dispatched submit())
        - Consume (accept) the event to prevent QDialog.accept() from closing the HUD.
        """
        if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self._send_to_main()
            else:
                focused = self.focusWidget()
                if isinstance(focused, QPushButton):
                    focused.click()
                elif focused != self.input_edit:
                    self.submit()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        """Clean teardown on dialog close."""
        self._closing = True
        self._pending_state_reset_ms = 0
        self._state_reset_timer.stop()
        self.stop_execution()
        if hasattr(self, "_voice_worker") and self._voice_worker is not None and self._voice_worker.isRunning():
            try:
                self._voice_worker.stop_recording()
                self._voice_worker.wait(1000)
            except (RuntimeError, AttributeError):
                pass
        if self.companion is not None:
            self.companion.set_roaming(False)
            self.companion.hide()
            self.companion.close()
        if self._tray is not None:
            self._tray.hide()
        self.hud_closed.emit()
        super().closeEvent(event)

    # ── Clipboard & Integration ────────────────────────────────────────

    def _copy_output(self):
        text = self.output_view.toPlainText().strip()
        if text:
            clipboard = QApplication.clipboard()
            if clipboard is not None:
                clipboard.setText(text)
                self.status_label.setText("📋 Copied to clipboard!")

    def _send_to_main(self):
        """Transmit current output (or input if output is empty) to main window."""
        content = self.output_view.toPlainText().strip() or self.input_edit.text().strip()
        if content:
            self.send_to_main_requested.emit(content)
            self.status_label.setText("↗ Sent to main chat!")
            self.hide_hud()

    def clear(self):
        self.input_edit.clear()
        self.output_view.clear()
        self.status_label.setText("⚡ Ready")
        self._reset_worker_state()
