"""
tabs/inspector_drawer.py — Collapsible Telemetry & Audit Inspector Drawer.

Consolidates the Desire Engine suggestions, Executive Audit logs, and real-time
telemetry into a unified, collapsible right-hand drawer (toggleable via Ctrl+\\).
Frees ~500px of horizontal space on the central chat canvas.
"""

from typing import Optional
from PyQt6.QtCore import pyqtSignal
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QPushButton,
    QLabel,
    QStackedWidget,
    QTextEdit,
    QFrame,
)


class InspectorDrawerWidget(QWidget):
    """Unified right-side inspector drawer with tabbed telemetry and audit panels."""

    visibility_toggled = pyqtSignal(bool)  # Emits True if visible/open, False if collapsed

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._collapsed = False
        self._default_width = 300

        self.setObjectName("InspectorDrawerWidget")
        self.setFixedWidth(self._default_width)
        self.setStyleSheet(
            "QWidget#InspectorDrawerWidget {"
            "  background-color: #0E131F;"
            "  border-left: 1px solid rgba(255, 255, 255, 0.08);"
            "}"
        )
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(6)

        # ── Header ──
        header = QHBoxLayout()
        header.setSpacing(4)

        self.title_lbl = QLabel("INSPECTOR")
        self.title_lbl.setStyleSheet(
            "font-size: 8.5pt; font-weight: bold; color: #60A5FA; letter-spacing: 1px;"
        )
        header.addWidget(self.title_lbl)
        header.addStretch()

        self.btn_tab_desire = QPushButton("🧠 Desire")
        self.btn_tab_desire.setToolTip("Desire Engine suggestions & curiosity")
        self.btn_tab_desire.setFixedHeight(24)
        self.btn_tab_desire.setStyleSheet(self._btn_style(True))
        self.btn_tab_desire.clicked.connect(lambda: self.set_current_tab(0))
        header.addWidget(self.btn_tab_desire)

        self.btn_tab_audit = QPushButton("📋 Audit")
        self.btn_tab_audit.setToolTip("Executive audit logs & system traces")
        self.btn_tab_audit.setFixedHeight(24)
        self.btn_tab_audit.setStyleSheet(self._btn_style(False))
        self.btn_tab_audit.clicked.connect(lambda: self.set_current_tab(1))
        header.addWidget(self.btn_tab_audit)

        self.btn_tab_telemetry = QPushButton("📊 Metrics")
        self.btn_tab_telemetry.setToolTip("Hardware & context metrics")
        self.btn_tab_telemetry.setFixedHeight(24)
        self.btn_tab_telemetry.setStyleSheet(self._btn_style(False))
        self.btn_tab_telemetry.clicked.connect(lambda: self.set_current_tab(2))
        header.addWidget(self.btn_tab_telemetry)

        self.btn_close = QPushButton("✕")
        self.btn_close.setToolTip("Collapse Inspector Drawer (Ctrl+\\)")
        self.btn_close.setFixedSize(24, 24)
        self.btn_close.setStyleSheet(
            "QPushButton { background: transparent; color: #9CA3AF; border: none; font-size: 9pt; }"
            "QPushButton:hover { color: #EF4444; background-color: rgba(239, 68, 68, 0.15); border-radius: 3px; }"
        )
        self.btn_close.clicked.connect(self.toggle_collapse)
        header.addWidget(self.btn_close)

        layout.addLayout(header)

        # Separator
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: rgba(255, 255, 255, 0.06);")
        layout.addWidget(sep)

        # ── Stacked Content Panels ──
        self.stack = QStackedWidget()

        # Tab 0: Desire Suggestions Container (host widget for suggestions_panel)
        self.panel_desire = QWidget()
        self.desire_layout = QVBoxLayout(self.panel_desire)
        self.desire_layout.setContentsMargins(0, 0, 0, 0)
        self.stack.addWidget(self.panel_desire)

        # Tab 1: Executive Audit Logs Container
        self.panel_audit = QWidget()
        audit_layout = QVBoxLayout(self.panel_audit)
        audit_layout.setContentsMargins(0, 0, 0, 0)
        self.audit_display = QTextEdit()
        self.audit_display.setReadOnly(True)
        self.audit_display.setObjectName("InspectorAuditLog")
        doc = self.audit_display.document()
        if doc is not None:
            doc.setMaximumBlockCount(500)
        self.audit_display.setStyleSheet(
            "QTextEdit#InspectorAuditLog {"
            "  background-color: rgba(0, 0, 0, 0.25);"
            "  border: 1px solid rgba(255, 255, 255, 0.05);"
            "  border-radius: 4px;"
            "  color: #D1D5DB;"
            "  font-family: 'Consolas', 'Courier New', monospace;"
            "  font-size: 8.5pt;"
            "}"
        )
        audit_layout.addWidget(self.audit_display)
        self.stack.addWidget(self.panel_audit)

        # Tab 2: Hardware & Context Telemetry Container
        self.panel_telemetry = QWidget()
        telem_layout = QVBoxLayout(self.panel_telemetry)
        telem_layout.setContentsMargins(4, 4, 4, 4)
        telem_layout.setSpacing(8)

        self.lbl_vram = QLabel("VRAM: Monitoring...")
        self.lbl_vram.setStyleSheet("font-size: 9pt; color: #10B981; font-weight: bold;")
        telem_layout.addWidget(self.lbl_vram)

        self.lbl_context = QLabel("Context Window: Active")
        self.lbl_context.setStyleSheet("font-size: 8.5pt; color: #9CA3AF;")
        telem_layout.addWidget(self.lbl_context)

        self.lbl_speedup = QLabel("Speculative Speedup: Decoupled")
        self.lbl_speedup.setStyleSheet("font-size: 8.5pt; color: #60A5FA;")
        telem_layout.addWidget(self.lbl_speedup)

        telem_layout.addStretch()
        self.stack.addWidget(self.panel_telemetry)

        layout.addWidget(self.stack)

    def _btn_style(self, active: bool) -> str:
        bg = "rgba(59, 130, 246, 0.25)" if active else "transparent"
        color = "#60A5FA" if active else "#9CA3AF"
        border = "1px solid #3B82F6" if active else "1px solid rgba(255, 255, 255, 0.08)"
        return (
            f"QPushButton {{"
            f"  background-color: {bg};"
            f"  color: {color};"
            f"  border: {border};"
            f"  border-radius: 3px;"
            f"  padding: 2px 6px;"
            f"  font-size: 7.5pt;"
            f"  font-weight: {'bold' if active else 'normal'};"
            f"}}"
            f"QPushButton:hover {{"
            f"  background-color: rgba(59, 130, 246, 0.35);"
            f"  color: #FFFFFF;"
            f"}}"
        )

    def set_current_tab(self, index: int) -> None:
        """Switch active inspector tab (0: Desire, 1: Audit, 2: Telemetry)."""
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            self.btn_tab_desire.setStyleSheet(self._btn_style(index == 0))
            self.btn_tab_audit.setStyleSheet(self._btn_style(index == 1))
            self.btn_tab_telemetry.setStyleSheet(self._btn_style(index == 2))

    def append_audit_log(self, text: str) -> None:
        """Append log message to the audit display."""
        if hasattr(self, "audit_display") and self.audit_display:
            self.audit_display.append(text)

    def toggle_collapse(self) -> None:
        """Toggle drawer visibility."""
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, collapsed: bool) -> None:
        """Collapse (hide/0px) or expand (show/default_width) the drawer."""
        self._collapsed = collapsed
        if self._collapsed:
            self.setFixedWidth(0)
            self.hide()
        else:
            self.show()
            self.setFixedWidth(self._default_width)
        self.visibility_toggled.emit(not self._collapsed)

    @property
    def is_collapsed(self) -> bool:
        return self._collapsed
