"""
tabs/activity_rail.py — Modern Vertical Activity Rail for KokertechAI.

Organizes 22+ dashboard tabs into 5 curated executive workspaces:
1. Command Core (Core, Workspace)
2. Knowledge Vault (Neural Graph, Memory, RAG, Chat History, Sessions, Session Log)
3. Autonomous Ops (Workflows, Scheduler, Doc Pipeline, Git, Computer)
4. Cognitive Lab (Agency, RLHF, A/B Test, Health)
5. System Studio (Settings, Plugins, Plugin Store, Theme Builder, Web View)

Provides:
- Collapsible sidebar rail (54px collapsed vs 160px expanded)
- Visual active workspace indicator with accent glow
- Workspace notification badges
- Zero-drift PyQt6 GUI thread affinity
"""

from typing import Dict, List, Optional
from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QPushButton,
    QLabel,
    QFrame,
)

WORKSPACES: List[Dict[str, object]] = [
    {
        "id": "core",
        "name": "Core",
        "icon": "⚡",
        "tooltip": "Command Core (Alt+1) — Conversational canvas & workspace",
        "tabs": ["Core", "Workspace"],
    },
    {
        "id": "vault",
        "name": "Vault",
        "icon": "🧠",
        "tooltip": "Knowledge Vault (Alt+2) — Neural graph, memory & search",
        "tabs": ["Neural Graph", "Memory", "RAG", "Chat History", "Sessions", "Session Log", "Session Journal"],
    },
    {
        "id": "ops",
        "name": "Ops",
        "icon": "🛠️",
        "tooltip": "Autonomous Ops (Alt+3) — Workflows, scheduler & computer use",
        "tabs": ["Workflows", "Scheduler", "Doc Pipeline", "Git", "Computer", "MCP Client"],
    },
    {
        "id": "lab",
        "name": "Lab",
        "icon": "🔬",
        "tooltip": "Cognitive Lab (Alt+4) — RLHF, agency, A/B tests & health",
        "tabs": ["Agency", "RLHF", "A/B Test", "Health"],
    },
    {
        "id": "system",
        "name": "System",
        "icon": "⚙️",
        "tooltip": "System Studio (Alt+5) — Settings, plugins & themes",
        "tabs": ["Settings", "Plugins", "Plugin Store", "Theme Builder", "Web View", "Tool Audit"],
    },
]


class ActivityRailButton(QPushButton):
    """Custom rail button with icon, optional label, and active accent bar."""

    def __init__(self, workspace_id: str, icon: str, name: str, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.workspace_id = workspace_id
        self.icon_text = icon
        self.name_text = name
        self.is_active = False
        self.badge_text: str = ""
        self.badge_color: str = "#3B82F6"
        self._collapsed = True

        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(44)
        self._update_appearance()

    def set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self._update_appearance()

    def set_active(self, active: bool) -> None:
        self.is_active = active
        self._update_appearance()

    def set_badge(self, text: str, color: str = "#3B82F6") -> None:
        self.badge_text = text
        self.badge_color = color
        self._update_appearance()

    def _update_appearance(self) -> None:
        text = self.icon_text if self._collapsed else f"{self.icon_text}  {self.name_text}"
        if self.badge_text and not self._collapsed:
            text += f" ({self.badge_text})"
        self.setText(text)
        accessible_label = f"{self.name_text} ({self.badge_text})" if self.badge_text else self.name_text
        self.setAccessibleName(accessible_label)

        active_bg = "rgba(59, 130, 246, 0.22)" if self.is_active else "transparent"
        active_border = "3px solid #3B82F6" if self.is_active else "3px solid transparent"
        text_color = "#60A5FA" if self.is_active else "#9CA3AF"

        self.setStyleSheet(
            f"QPushButton {{"
            f"  background-color: {active_bg};"
            f"  color: {text_color};"
            f"  border: none;"
            f"  border-left: {active_border};"
            f"  font-size: 11pt;"
            f"  font-weight: {'bold' if self.is_active else 'normal'};"
            f"  text-align: {'center' if self._collapsed else 'left'};"
            f"  padding-left: {'0px' if self._collapsed else '12px'};"
            f"  border-radius: 0px;"
            f"}}"
            f"QPushButton:hover {{"
            f"  background-color: rgba(59, 130, 246, 0.12);"
            f"  color: #FFFFFF;"
            f"}}"
        )


class ActivityRailWidget(QWidget):
    """Vertical Activity Rail managing workspace navigation across KokertechAI."""

    workspace_selected = pyqtSignal(int)  # Emits workspace index (0..4)
    collapse_toggled = pyqtSignal(bool)   # Emits True if collapsed, False if expanded

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self._collapsed = True
        self._current_index = 0
        self._buttons: List[ActivityRailButton] = []

        self.setObjectName("ActivityRailWidget")
        self.setFixedWidth(54)
        self.setStyleSheet(
            "QWidget#ActivityRailWidget {"
            "  background-color: #0E131F;"
            "  border-right: 1px solid rgba(255, 255, 255, 0.08);"
            "}"
        )
        self._build_ui()

    def _build_ui(self) -> None:
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 8)
        layout.setSpacing(4)

        # Brand / Top Icon
        self.top_logo = QLabel("⚖️")
        self.top_logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.top_logo.setStyleSheet("font-size: 14pt; padding: 6px 0;")
        self.top_logo.setToolTip("KokertechAI Sovereign Cybernetic Workstation")
        layout.addWidget(self.top_logo)

        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet("color: rgba(255, 255, 255, 0.06); margin: 4px 6px;")
        layout.addWidget(sep)

        # Workspace buttons
        for idx, ws in enumerate(WORKSPACES):
            btn = ActivityRailButton(
                workspace_id=str(ws["id"]),
                icon=str(ws["icon"]),
                name=str(ws["name"]),
                parent=self,
            )
            btn.setToolTip(str(ws["tooltip"]))
            btn.clicked.connect(lambda _, i=idx: self.select_workspace(i))
            self._buttons.append(btn)
            layout.addWidget(btn)

        layout.addStretch()

        # Collapse / Expand Toggle Button
        self.btn_toggle = QPushButton("▶")
        self.btn_toggle.setToolTip("Expand / Collapse Activity Rail")
        self.btn_toggle.setAccessibleName("Expand Activity Rail")
        self.btn_toggle.setFixedHeight(32)
        self.btn_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_toggle.setStyleSheet(
            "QPushButton {"
            "  background-color: transparent;"
            "  color: #9CA3AF;"
            "  border: none;"
            "  font-size: 8pt;"
            "}"
            "QPushButton:hover {"
            "  color: #60A5FA;"
            "  background-color: rgba(255, 255, 255, 0.05);"
            "}"
        )
        self.btn_toggle.clicked.connect(self.toggle_collapse)
        layout.addWidget(self.btn_toggle)

        # Initialize selection
        self.select_workspace(0)

    @property
    def is_collapsed(self) -> bool:
        return self._collapsed

    @property
    def current_workspace_index(self) -> int:
        return self._current_index

    def select_workspace(self, index: int) -> None:
        """Select a workspace by index (0..4). Updates visual state and emits signal."""
        if index < 0 or index >= len(WORKSPACES):
            return
        self._current_index = index
        for i, btn in enumerate(self._buttons):
            btn.set_active(i == index)
        self.workspace_selected.emit(index)

    def select_workspace_for_tab(self, tab_name: str) -> Optional[int]:
        """Find the workspace containing `tab_name` and select it. Returns workspace index."""
        for ws_idx, ws in enumerate(WORKSPACES):
            tabs = ws.get("tabs", [])
            if isinstance(tabs, list) and tab_name in tabs:
                self.select_workspace(ws_idx)
                return ws_idx
        return None

    def toggle_collapse(self) -> None:
        """Toggle collapsed / expanded state."""
        self.set_collapsed(not self._collapsed)

    def set_collapsed(self, collapsed: bool) -> None:
        """Set collapsed state and animate/resize rail width."""
        self._collapsed = collapsed
        new_width = 54 if self._collapsed else 160
        self.setFixedWidth(new_width)
        self.btn_toggle.setText("▶" if self._collapsed else "◀  Collapse")
        self.btn_toggle.setAccessibleName("Expand Activity Rail" if self._collapsed else "Collapse Activity Rail")
        self.top_logo.setText("⚖️" if self._collapsed else "⚖️ KOKERTECH")

        for btn in self._buttons:
            btn.set_collapsed(self._collapsed)

        self.collapse_toggled.emit(self._collapsed)

    def set_badge(self, workspace_index: int, text: str, color: str = "#3B82F6") -> None:
        """Set a badge on a workspace button."""
        if 0 <= workspace_index < len(self._buttons):
            self._buttons[workspace_index].set_badge(text, color)

    def get_workspace_tabs(self, workspace_index: int) -> List[str]:
        """Return list of tab titles belonging to workspace_index."""
        if 0 <= workspace_index < len(WORKSPACES):
            tabs = WORKSPACES[workspace_index].get("tabs", [])
            if isinstance(tabs, list):
                return [str(t) for t in tabs]
        return []
