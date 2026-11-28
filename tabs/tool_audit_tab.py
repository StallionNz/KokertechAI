"""
tabs/tool_audit_tab.py - Tool-Call Audit Trail Tab.

Displays every executed plugin action with its schema, parameters,
result, and side effects. Uses the per-execution audit log from
PluginRegistry (get_execution_log / clear_execution_log).

Sprint 14 backlog item (#9).
"""

from typing import TYPE_CHECKING

from PyQt6.QtCore import Qt, QTimer, QObject
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QGroupBox,
    QTextEdit, QComboBox, QCheckBox,
)

from logging_config import get_logger

if TYPE_CHECKING:
    from tabs.context import DashboardContext

logger = get_logger(name="ToolAuditTab")


class ToolAuditTabMixin:
    """Mixin that adds a Tool-Call Audit Trail tab for execution history."""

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

    def create_tool_audit_tab(self):
        """Build and return the Tool Audit Trail tab widget."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(6, 6, 6, 6)

        # Header
        header = QHBoxLayout()
        title = QLabel("Tool-Call Audit Trail")
        title.setStyleSheet("font-size: 13pt; font-weight: bold; color: #F59E0B;")
        header.addWidget(title)
        header.addStretch()

        # Command filter dropdown
        self._ta_cmd_filter = QComboBox()
        self._ta_cmd_filter.setMinimumWidth(180)
        self._ta_cmd_filter.setToolTip("Filter by plugin command")
        self._ta_cmd_filter.currentTextChanged.connect(self._ta_refresh_table)
        header.addWidget(QLabel("Filter:"))
        header.addWidget(self._ta_cmd_filter)

        # Auto-refresh checkbox
        self._ta_auto_refresh = QCheckBox("Auto-refresh")
        self._ta_auto_refresh.setChecked(True)
        self._ta_auto_refresh.toggled.connect(self._ta_on_auto_refresh_toggle)
        header.addWidget(self._ta_auto_refresh)

        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._ta_refresh_table)
        header.addWidget(btn_refresh)

        btn_clear = QPushButton("Clear All")
        btn_clear.setStyleSheet("background-color: #7f1d1d; border-color: #991b1b;")
        btn_clear.clicked.connect(self._ta_clear_log)
        header.addWidget(btn_clear)

        layout.addLayout(header)

        # Stats bar + Telemetry Latency Sparkline [EXT-35]
        stats_layout = QHBoxLayout()
        self._ta_stats_label = QLabel("Total: -- | Success: -- | Failed: -- | Avg ms: --")
        self._ta_stats_label.setStyleSheet("font-size: 9pt; color: #9CA3AF;")
        stats_layout.addWidget(self._ta_stats_label)
        stats_layout.addStretch()

        try:
            from tabs.telemetry_sparkline import TelemetrySparklineWidget
            self._ta_sparkline = TelemetrySparklineWidget(max_samples=40)
            self._ta_sparkline.setToolTip("Historical Tool Call Execution Latencies (ms)")
            stats_layout.addWidget(self._ta_sparkline)
        except (ImportError, OSError, RuntimeError, TypeError):
            self._ta_sparkline = None

        layout.addLayout(stats_layout)

        # Audit table
        self._ta_table = QTableWidget(0, 6)
        self._ta_table.setHorizontalHeaderLabels([
            "Time", "Command", "Params", "Result", "Status", "ms"
        ])
        self._ta_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self._ta_table.horizontalHeader().setSectionResizeMode(
            2, QHeaderView.ResizeMode.Stretch
        )
        self._ta_table.horizontalHeader().setSectionResizeMode(
            3, QHeaderView.ResizeMode.Stretch
        )
        self._ta_table.setSelectionBehavior(
            QTableWidget.SelectionBehavior.SelectRows
        )
        self._ta_table.setEditTriggers(
            QTableWidget.EditTrigger.NoEditTriggers
        )
        self._ta_table.currentCellChanged.connect(self._ta_on_selection_changed)
        self._ta_table.setMinimumHeight(250)
        layout.addWidget(self._ta_table)

        # Detail panel
        detail_group = QGroupBox("Entry Details")
        detail_layout = QVBoxLayout(detail_group)

        self._ta_detail_text = QTextEdit()
        self._ta_detail_text.setReadOnly(True)
        self._ta_detail_text.setMaximumHeight(130)
        self._ta_detail_text.setPlaceholderText("Select an entry to see full details")
        self._ta_detail_text.setStyleSheet("font-size: 9pt;")
        detail_layout.addWidget(self._ta_detail_text)
        layout.addWidget(detail_group)

        # Footer legend
        footer = QHBoxLayout()
        footer.addWidget(QLabel("OK = Success   FAIL = Failed"))
        footer.addStretch()
        footer.addWidget(QLabel("Max 500 entries retained in memory"))
        layout.addLayout(footer)

        # Auto-refresh timer
        timer_parent = self if isinstance(self, QObject) else None
        self._ta_refresh_timer = QTimer(timer_parent)
        self._ta_refresh_timer.timeout.connect(self._ta_refresh_table)
        self._ta_refresh_timer.start(3000)

        # Initial load
        QTimer.singleShot(100, self._ta_refresh_table)

        return tab

    def _ta_get_registry(self):
        """Get the plugin registry singleton."""
        try:
            import plugin_registry
            return plugin_registry.registry
        except ImportError:
            return None

    def _ta_refresh_table(self):  # noqa: C901 — legacy god-function; decomposition tracked in LINT_DEBT_REPORT_KokertechAI_20261125.md §8
        """Reload the audit table from the registry, applying command filter."""
        pr = self._ta_get_registry()
        if not pr:
            self._ta_stats_label.setText("Plugin registry unavailable")
            return

        # Update command filter dropdown only when items changed and popup is closed
        current_filter = self._ta_cmd_filter.currentText()
        desired_cmds = ["-- All --"] + sorted(pr.plugins.keys())
        popup_open = False
        try:
            view = self._ta_cmd_filter.view() if hasattr(self._ta_cmd_filter, "view") else None
            if view is not None and hasattr(view, "isVisible") and view.isVisible() is True:
                popup_open = True
        except (RuntimeError, AttributeError, TypeError) as err:
            logger.debug(f"Dropdown popup check skipped: {err}")

        existing_cmds = []
        if hasattr(self._ta_cmd_filter, "count") and hasattr(self._ta_cmd_filter, "itemText"):
            try:
                cnt = self._ta_cmd_filter.count()
                if isinstance(cnt, int):
                    existing_cmds = [self._ta_cmd_filter.itemText(i) for i in range(cnt)]
            except (RuntimeError, AttributeError, TypeError) as err:
                logger.debug(f"Dropdown item check skipped: {err}")

        if not popup_open and existing_cmds != desired_cmds:
            self._ta_cmd_filter.blockSignals(True)
            self._ta_cmd_filter.clear()
            for cmd in desired_cmds:
                self._ta_cmd_filter.addItem(cmd)
            idx = self._ta_cmd_filter.findText(current_filter)
            if isinstance(idx, int) and idx >= 0:
                self._ta_cmd_filter.setCurrentIndex(idx)
            self._ta_cmd_filter.blockSignals(False)

        cmd_filter = None if current_filter in ("", "-- All --") else current_filter
        entries = pr.get_execution_log(limit=200, cmd_filter=cmd_filter)
        jsonl_sig = None
        if entries:
            self._ta_cleared = False
        elif not getattr(self, "_ta_cleared", False):
            try:
                import os, json
                from config import WORKSPACE_DIR
                from services.tool_execution_service import tail_read_jsonl
                jsonl_path = os.path.join(WORKSPACE_DIR, "data", "tool_execution_audit.jsonl")
                if os.path.isfile(jsonl_path):
                    st = os.stat(jsonl_path)
                    jsonl_sig = (st.st_mtime_ns, st.st_size, cmd_filter)
                if jsonl_sig is not None and jsonl_sig == getattr(self, "_ta_jsonl_sig", None):
                    entries = getattr(self, "_ta_jsonl_cache", [])
                else:
                    raw_entries = tail_read_jsonl(jsonl_path, limit=200)
                    if raw_entries:
                        entries = [
                            {
                                "ts": e.get("ts", ""),
                                "command": e.get("command", e.get("event", "UNKNOWN")),
                                "params": json.dumps(e.get("details") or e, default=str),
                                "result": e.get("status", "logged"),
                                "success": (
                                    e.get("event") not in ("blocked", "error", "timeout", "memory_kill", "containment_violation", "script_blocked")
                                    and e.get("status") not in ("blocked", "error", "timeout", "failed", "kill")
                                    and e.get("exit_code") in (None, 0)
                                ),
                                "duration_ms": e.get("duration_ms", 0.0),
                            }
                            for e in raw_entries
                            if e.get("event") != "start" and (not cmd_filter or e.get("command") == cmd_filter)
                        ]
                    if jsonl_sig is not None:
                        self._ta_jsonl_sig = jsonl_sig
                        self._ta_jsonl_cache = entries
            except (ImportError, OSError, ValueError, TypeError) as err:
                logger.debug(f"Audit log fallback tail read failed: {err}")

        render_sig = (
            len(entries),
            entries[0].get("ts") if entries else None,
            entries[-1].get("ts") if entries else None,
            cmd_filter,
        )
        if (
            render_sig == getattr(self, "_ta_last_render_sig", None)
            and hasattr(self._ta_table, "rowCount")
            and self._ta_table.rowCount() == len(entries)
        ):
            return
        self._ta_last_render_sig = render_sig

        # Preserve selection across table refreshes
        selected_entry_ts = None
        if hasattr(self._ta_table, "currentRow"):
            try:
                curr_row = self._ta_table.currentRow()
                if curr_row >= 0:
                    it = self._ta_table.item(curr_row, 0)
                    if it and hasattr(it, "text"):
                        selected_entry_ts = it.text()
            except (AttributeError, TypeError):
                selected_entry_ts = None

        self._ta_table.setRowCount(len(entries))

        success_count = 0
        fail_count = 0
        total_ms = 0

        for i, entry in enumerate(entries):
            # Time
            time_item = QTableWidgetItem(entry.get("ts", ""))
            time_item.setToolTip(entry.get("ts", ""))
            self._ta_table.setItem(i, 0, time_item)

            # Command
            cmd_item = QTableWidgetItem(entry.get("command", ""))
            cmd_item.setToolTip(entry.get("command", ""))
            self._ta_table.setItem(i, 1, cmd_item)

            # Params
            params = entry.get("params", "--")
            params_item = QTableWidgetItem(params[:80])
            params_item.setToolTip(params)
            self._ta_table.setItem(i, 2, params_item)

            # Result
            result = entry.get("result", "--")
            result_item = QTableWidgetItem(result[:80])
            result_item.setToolTip(result)
            self._ta_table.setItem(i, 3, result_item)

            # Status
            success = entry.get("success", False)
            if success:
                success_count += 1
                status_item = QTableWidgetItem("OK")
                status_item.setForeground(Qt.GlobalColor.green)
            else:
                fail_count += 1
                status_item = QTableWidgetItem("FAIL")
                status_item.setForeground(Qt.GlobalColor.red)
            self._ta_table.setItem(i, 4, status_item)

            # Duration
            dur_ms = entry.get("duration_ms", 0)
            total_ms += dur_ms
            dur_item = QTableWidgetItem(str(dur_ms) if dur_ms else "--")
            dur_item.setTextAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            if dur_ms > 5000:
                dur_item.setForeground(Qt.GlobalColor.red)
            elif dur_ms > 1000:
                dur_item.setForeground(Qt.GlobalColor.yellow)
            self._ta_table.setItem(i, 5, dur_item)

            # Store full entry for detail view
            self._ta_table.item(i, 0).setData(
                Qt.ItemDataRole.UserRole, entry
            )

        # Update stats
        total = len(entries)
        avg_ms = round(total_ms / total) if total > 0 else 0
        self._ta_stats_label.setText(
            f"Total: {total} | Success: {success_count} | "
            f"Failed: {fail_count} | Avg ms: {avg_ms}"
        )

        # Feed latency telemetry to sparkline widget [EXT-35]
        if getattr(self, "_ta_sparkline", None) is not None and entries:
            for entry in reversed(entries[-40:]):
                dur = entry.get("duration_ms", 0)
                if isinstance(dur, (int, float)):
                    self._ta_sparkline.add_tps_sample(float(dur))

        # Restore preserved selection
        if selected_entry_ts is not None and hasattr(self._ta_table, "rowCount") and hasattr(self._ta_table, "setCurrentCell"):
            try:
                for r in range(self._ta_table.rowCount()):
                    it = self._ta_table.item(r, 0)
                    if it and hasattr(it, "text") and it.text() == selected_entry_ts:
                        self._ta_table.setCurrentCell(r, 0)
                        break
            except (AttributeError, TypeError):
                # intentional: best-effort selection restoration
                pass

    def _ta_on_selection_changed(self, row, col):
        """Show full details for the selected audit entry."""
        if row < 0:
            self._ta_detail_text.setPlainText("Select an entry to see full details")
            return

        item = self._ta_table.item(row, 0)
        if not item:
            return

        entry = item.data(Qt.ItemDataRole.UserRole)
        if not entry:
            return

        pr = self._ta_get_registry()

        success_str = "Yes" if entry.get("success") else "No"
        lines = [
            f"Timestamp:  {entry.get('ts', '--')}",
            f"Command:    {entry.get('command', '--')}",
            f"Duration:   {entry.get('duration_ms', '--')} ms",
            f"Success:    {success_str}",
            "",
            "Parameters:",
            f"  {entry.get('params', '--')}",
            "",
            "Result:",
            f"  {entry.get('result', '--')}",
        ]

        # Look up schema from plugin metadata
        if pr:
            cmd = entry.get("command", "")
            meta = pr.metadata.get(cmd, {})
            schema = meta.get("schema", {})
            perms = meta.get("permissions", [])
            if schema:
                lines.append("")
                lines.append("Schema:")
                for k, v in schema.items():
                    lines.append(f"  {k}: {v}")
            if perms:
                lines.append("")
                lines.append(f"Permissions: {', '.join(perms)}")

        self._ta_detail_text.setPlainText("\n".join(lines))

    def _ta_clear_log(self):
        """Clear the in-memory audit trail with confirmation."""
        import os
        from PyQt6.QtWidgets import QMessageBox, QWidget
        if "PYTEST_CURRENT_TEST" not in os.environ:
            parent = self if isinstance(self, QWidget) else getattr(self, "ta_tree", None)
            if parent is not None and not isinstance(parent, QWidget):
                parent = None
            reply = QMessageBox.question(
                parent,
                "Confirm Clear Audit Trail",
                "Are you sure you want to clear the tool execution audit trail?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        pr = self._ta_get_registry()
        if pr:
            self._ta_cleared = True
            pr.clear_execution_log()
            if "PYTEST_CURRENT_TEST" not in os.environ:
                try:
                    from config import WORKSPACE_DIR
                    jsonl_path = os.path.join(WORKSPACE_DIR, "data", "tool_execution_audit.jsonl")
                    if os.path.isfile(jsonl_path):
                        with open(jsonl_path, "w", encoding="utf-8") as f:
                            f.truncate(0)
                except OSError as err:
                    logger.debug(f"Could not truncate disk tool audit log: {err}")
            self._ta_refresh_table()
            self.context.log("Tool audit trail cleared")

    def _ta_on_auto_refresh_toggle(self, enabled):
        """Start or stop the auto-refresh timer."""
        if enabled:
            self._ta_refresh_timer.start(3000)
        else:
            self._ta_refresh_timer.stop()

    def teardown_tool_audit(self) -> None:
        """Stop auto-refresh timer during application shutdown."""
        timer = getattr(self, "_ta_refresh_timer", None)
        if timer is not None:
            try:
                timer.stop()
            except (RuntimeError, AttributeError):
                pass

    def teardown(self) -> None:
        """Alias for teardown_tool_audit."""
        self.teardown_tool_audit()

