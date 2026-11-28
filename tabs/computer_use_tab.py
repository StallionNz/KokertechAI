"""Computer Use tab mixin — safety controls + manual overrides (Sprint 5.6)."""
from typing import TYPE_CHECKING
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QCheckBox, QSpinBox, QTextEdit, QGroupBox
)

if TYPE_CHECKING:
    from tabs.context import DashboardContext


class ComputerUseTabMixin:
    #: Success message prefix returned by ``computer_use.screenshot()``.
    SCREENSHOT_OK_PREFIX = "Screenshot saved to "

    @property
    def context(self) -> "DashboardContext":
        """Return the shared DashboardContext, falling back to legacy attributes if ctx is unset."""
        if hasattr(self, "ctx") and self.ctx is not None:
            return self.ctx
        from tabs.context import DashboardContext
        return DashboardContext(
            controller=getattr(self, "controller", None),
            file_logger=getattr(self, "file_logger", None),
            log_to_audit=getattr(self, "log_to_audit", None),
            audit_signal=getattr(self, "audit_signal", None),
            config=getattr(self, "config", {}),
            restore_chat_input=getattr(self, "restore_chat_input", None),
            switch_tab=getattr(self, "switch_tab", None),
        )

    @context.setter
    def context(self, value: "DashboardContext") -> None:
        self.ctx = value

    def create_computer_use_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)

        header = QHBoxLayout()
        title = QLabel("🖱️ Computer Use")
        title.setStyleSheet("font-weight: bold; color: #EF4444; font-size: 12pt;")
        header.addWidget(title)
        header.addStretch()
        layout.addLayout(header)

        # Safety group
        safety = QGroupBox("Safety Controls")
        safety_layout = QVBoxLayout(safety)

        self.chk_safety = QCheckBox("Enable Safety Confirmations")
        self.chk_safety.setChecked(True)
        self.chk_safety.toggled.connect(self._toggle_safety)
        safety_layout.addWidget(self.chk_safety)

        safety_info = QLabel(
            "When enabled, all computer actions (click, type, scroll) require\n"
            "manual confirmation before execution."
        )
        safety_info.setStyleSheet("color: #9CA3AF; font-size: 9pt;")
        safety_layout.addWidget(safety_info)

        layout.addWidget(safety)

        # Quick actions
        actions = QGroupBox("Quick Actions")
        actions_layout = QVBoxLayout(actions)

        pos_row = QHBoxLayout()
        pos_row.addWidget(QLabel("X:"))
        self.cu_x = QSpinBox()
        self.cu_x.setRange(0, 3840)
        self.cu_x.setValue(500)
        pos_row.addWidget(self.cu_x)
        pos_row.addWidget(QLabel("Y:"))
        self.cu_y = QSpinBox()
        self.cu_y.setRange(0, 2160)
        self.cu_y.setValue(500)
        pos_row.addWidget(self.cu_y)
        actions_layout.addLayout(pos_row)

        btn_row = QHBoxLayout()
        btn_move = QPushButton("Move")
        btn_move.clicked.connect(self._cu_move)
        btn_row.addWidget(btn_move)
        btn_click = QPushButton("Click")
        btn_click.clicked.connect(self._cu_click)
        btn_row.addWidget(btn_click)
        # pyautogui.scroll() convention: positive = wheel UP, negative = DOWN.
        # Both directions need a button, otherwise the UI can only scroll up.
        btn_scroll_up = QPushButton("Scroll ↑")
        btn_scroll_up.setToolTip("Scroll up 3 clicks at the cursor position")
        btn_scroll_up.clicked.connect(lambda: self._cu_scroll(3))
        btn_row.addWidget(btn_scroll_up)
        btn_scroll_down = QPushButton("Scroll ↓")
        btn_scroll_down.setToolTip("Scroll down 3 clicks at the cursor position")
        btn_scroll_down.clicked.connect(lambda: self._cu_scroll(-3))
        btn_row.addWidget(btn_scroll_down)
        btn_screenshot = QPushButton("Screenshot")
        btn_screenshot.clicked.connect(self._cu_screenshot)
        btn_row.addWidget(btn_screenshot)
        btn_capture_analyze = QPushButton("📷 Capture & Analyze")
        btn_capture_analyze.setStyleSheet("font-weight: bold;")
        btn_capture_analyze.clicked.connect(self._cu_capture_analyze)
        btn_row.addWidget(btn_capture_analyze)
        actions_layout.addLayout(btn_row)

        layout.addWidget(actions)

        # Log
        log_group = QGroupBox("Activity Log")
        log_layout = QVBoxLayout(log_group)
        self.cu_log = QTextEdit()
        # Results are plain text (command output, paths, statuses). Feed
        # everything through _cu_log (insertText) — never QTextEdit.append,
        # which interprets HTML and would both eat newlines and let <...>
        # in tool output render as markup.
        self.cu_log.setReadOnly(True)
        self.cu_log.setMaximumHeight(200)
        self.cu_log.setStyleSheet("font-size: 9pt;")
        log_layout.addWidget(self.cu_log)
        layout.addWidget(log_group)

        layout.addStretch()

        # Init safety state
        self._init_safety()
        return tab

    def _init_safety(self):
        import computer_use as cu
        cu.set_confirm_callback(self._cu_confirm)
        if hasattr(self, "chk_safety"):
            self.chk_safety.setChecked(bool(getattr(cu, "_safety_enabled", True)))

    def teardown_computer_use_tab(self):
        """Reset confirmation callback on tab teardown."""
        try:
            import computer_use as cu
            cu.set_confirm_callback(None)
        except (ImportError, AttributeError):
            pass

    def teardown(self):
        self.teardown_computer_use_tab()

    def _cu_log(self, text):
        """Append plain text to the computer-use log."""
        import threading
        if threading.current_thread() != threading.main_thread():
            from utils.qt_dispatch import run_on_main_thread
            run_on_main_thread(lambda: self._cu_log(text))
            return
        try:
            from PyQt6.QtGui import QTextCursor
            cursor = self.cu_log.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertText(str(text) + "\n")
            self.cu_log.setTextCursor(cursor)
            self.cu_log.verticalScrollBar().setValue(
                self.cu_log.verticalScrollBar().maximum()
            )
        except RuntimeError:
            # intentional: widget destroyed during background log dispatch
            pass

    def _toggle_safety(self, enabled):
        import computer_use as cu
        cu.set_safety(enabled)
        self._cu_log(f"Safety {'enabled' if enabled else 'DISABLED'}")

    def _cu_confirm(self, action_desc):
        import threading
        from PyQt6.QtWidgets import QMessageBox

        parent_w = self if isinstance(self, QWidget) else None
        if threading.current_thread() == threading.main_thread():
            reply = QMessageBox.question(
                parent_w, "⚠️ Confirm Computer Action",
                f"Allow: {action_desc}?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No
            )
            return reply == QMessageBox.StandardButton.Yes

        from utils.qt_dispatch import run_on_main_thread
        event = threading.Event()
        result = [False]

        def _ask():
            try:
                reply = QMessageBox.question(
                    parent_w, "⚠️ Confirm Computer Action",
                    f"Allow: {action_desc}?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                    QMessageBox.StandardButton.No
                )
                result[0] = (reply == QMessageBox.StandardButton.Yes)
            finally:
                event.set()

        run_on_main_thread(_ask)
        event.wait(timeout=60)
        return result[0]

    def _scale_coords(self, x: int, y: int) -> tuple[int, int]:
        """Scale logical screen coordinates by devicePixelRatio for High-DPI displays [ENH-41]."""
        dpr = 1.0
        try:
            if hasattr(self, "devicePixelRatio"):
                val = self.devicePixelRatio()
                if isinstance(val, (int, float)) and val > 0:
                    dpr = float(val)
            elif hasattr(self, "screen") and self.screen():
                val = self.screen().devicePixelRatio()
                if isinstance(val, (int, float)) and val > 0:
                    dpr = float(val)
        except (AttributeError, RuntimeError):
            dpr = 1.0
        if dpr != 1.0:
            return int(round(x * dpr)), int(round(y * dpr))
        return x, y

    def _cu_move(self):
        import computer_use as cu
        x, y = self._scale_coords(self.cu_x.value(), self.cu_y.value())
        result = cu.move_to(x, y)
        self._cu_log(result)

    def _cu_click(self):
        import computer_use as cu
        x, y = self._scale_coords(self.cu_x.value(), self.cu_y.value())
        result = cu.click(x, y)
        self._cu_log(result)

    def _cu_scroll(self, clicks):
        import computer_use as cu
        result = cu.scroll(clicks)
        self._cu_log(result)

    def _cu_screenshot(self):
        import computer_use as cu
        result = cu.screenshot()
        self._cu_log(result)

    def _cu_capture_analyze(self, _sync: bool = False):
        """Take a screenshot and analyze it with vision AI in the background."""
        import os
        import threading

        def _worker():
            import computer_use as cu

            result = cu.screenshot()
            self._cu_log(result)

            # computer_use.screenshot() returns "Screenshot saved to <path>" on
            # success and an error string otherwise ("screenshot failed: ...",
            # blocked by the safety gate, pyautogui missing). Match that real
            # prefix: a stale "✅" check never matched, so every capture
            # silently aborted before vision analysis ran.
            if not result.startswith(self.SCREENSHOT_OK_PREFIX):
                self._cu_log("❌ Screenshot not captured — skipping vision analysis.")
                return

            path = result[len(self.SCREENSHOT_OK_PREFIX):].strip()
            if not os.path.exists(path):
                self._cu_log("❌ Screenshot file not found for analysis.")
                return

            self._cu_log("🔍 Analyzing screenshot with vision AI...")
            try:
                from copilot_features import VisionAnalyzer
                vision_model = self.context.get_config("vision_model", "")
                analyzer = VisionAnalyzer(model_name=vision_model or None)
                if vision_model:
                    self._cu_log(f"📡 Using vision model: {vision_model}")
                analysis = analyzer.analyze(
                    image_path=path,
                    context="Screen capture from Computer Use tab",
                    prompt="Describe what you see on this screen in detail. List all UI elements, text content, and notable features.",
                    max_tokens=512,
                )
                self._cu_log("📋 Vision Analysis:")
                self._cu_log(analysis[:1000])
            except ImportError as e:
                self._cu_log(f"❌ Vision analysis unavailable: {e}")
            except (RuntimeError, OSError, ValueError, TypeError) as e:
                self._cu_log(f"❌ Analysis failed: {e}")

        if _sync or "PYTEST_CURRENT_TEST" in os.environ:
            _worker()
        else:
            threading.Thread(target=_worker, daemon=True).start()
