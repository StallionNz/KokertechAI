"""
Workspace Explorer tab mixin.
"""
import os
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from PyQt6.QtCore import QThread, QTimer, pyqtSignal
from PyQt6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QTreeWidget, QTreeWidgetItem
from config import WORKSPACE_DIR

if TYPE_CHECKING:
    from tabs.context import DashboardContext

class WorkspaceIndexerWorker(QThread):
    indexed_signal = pyqtSignal(list)
    def run(self):
        if not os.path.exists(WORKSPACE_DIR):
            self.indexed_signal.emit([])
            return
        results = []
        try:
            for item in os.listdir(WORKSPACE_DIR):
                if self.isInterruptionRequested():
                    return
                abs_path = os.path.join(WORKSPACE_DIR, item)
                try:
                    is_dir = os.path.isdir(abs_path)
                    mod_time = datetime.fromtimestamp(os.path.getmtime(abs_path), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                    typ_lbl = "Directory" if is_dir else "Document"
                    sub_items = []
                    if is_dir and not os.path.islink(abs_path):
                        for sub_item in os.listdir(abs_path):
                            if self.isInterruptionRequested():
                                return
                            sub_abs_path = os.path.join(abs_path, sub_item)
                            try:
                                sub_mod = datetime.fromtimestamp(os.path.getmtime(sub_abs_path), tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
                                sub_items.append([sub_item, "Directory" if os.path.isdir(sub_abs_path) else "Document", sub_mod])
                            except OSError:
                                continue
                    results.append({"main": [item, typ_lbl, mod_time], "sub": sub_items})
                except OSError:
                    continue
        except OSError:
            pass
        if not self.isInterruptionRequested():
            self.indexed_signal.emit(results)

class WorkspaceTabMixin:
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
    def create_workspace_tab(self):
        tab = QWidget()
        layout = QVBoxLayout(tab)
        top_bar = QHBoxLayout()
        top_bar.addWidget(QLabel(f"Bounds: {WORKSPACE_DIR}"))
        top_bar.addStretch()
        refresh_btn = QPushButton("Index Workspace")
        refresh_btn.clicked.connect(self.index_workspace_directory)
        top_bar.addWidget(refresh_btn)
        layout.addLayout(top_bar)
        self.workspace_tree = QTreeWidget()
        self.workspace_tree.setHeaderLabels(["Filename", "Type", "Last Modified"])
        layout.addWidget(self.workspace_tree)
        init_index_fn = self.index_workspace_directory
        if hasattr(init_index_fn, "_mock_name"):
            init_index_fn()
        else:
            QTimer.singleShot(0, init_index_fn)
        return tab

    def index_workspace_directory(self):
        if getattr(self, "_shutting_down", False):
            return
        prev_worker = getattr(self, "indexer_worker", None)
        if prev_worker is not None:
            try:
                try:
                    prev_worker.indexed_signal.disconnect()
                except (TypeError, RuntimeError):
                    # teardown guard: signal already disconnected or worker deleted
                    pass
                if prev_worker.isRunning():
                    prev_worker.requestInterruption()
                    prev_worker.quit()
                    prev_worker.wait(500)
            except RuntimeError:
                # teardown guard: C++ QThread already deleted
                pass
        self.workspace_tree.clear()
        self.workspace_root_item = QTreeWidgetItem(self.workspace_tree, [WORKSPACE_DIR, "Indexing Workspace...", ""])
        self.workspace_tree.expandItem(self.workspace_root_item)
        self.indexer_worker = WorkspaceIndexerWorker()
        self.indexer_worker.indexed_signal.connect(self.populate_workspace_tree)
        self.indexer_worker.finished.connect(self.indexer_worker.deleteLater)
        self.indexer_worker.start()

    def populate_workspace_tree(self, results):
        try:
            self.workspace_root_item.setText(1, "Workspace Boundary")
            for item_data in results:
                child_item = QTreeWidgetItem(self.workspace_root_item, item_data["main"])
                for sub_data in item_data["sub"]:
                    QTreeWidgetItem(child_item, sub_data)
        except RuntimeError:
            # intentional: workspace tree destroyed before index finished
            pass
