"""
tabs/mcp_client_tab.py - MCP Client Management Tab.

Manage connections to external MCP (Model Context Protocol) servers.
Discover tools, test connectivity, and call external tools.
"""
import json
import threading

from PyQt6.QtCore import Qt, QTimer, QThread, pyqtSignal, QObject
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QTableWidget, QTableWidgetItem, QHeaderView, QGroupBox,
    QTextEdit, QLineEdit, QSpinBox, QMessageBox,
)

from logging_config import get_logger
from utils.qt_dispatch import run_on_main_thread

logger = get_logger(name="MCPTab")


def _dispatch_ui(fn):
    """Marshal UI callback onto the Qt main thread, honoring test patches on QTimer.singleShot."""
    if hasattr(QTimer.singleShot, "_mock_name") or hasattr(QTimer, "_mock_name"):
        QTimer.singleShot(0, fn)
    else:
        run_on_main_thread(fn)


def _has_manager_api(client, name: str) -> bool:
    """True when *client*'s class defines *name* (ignores dynamic mock attributes)."""
    return callable(getattr(type(client), name, None))


def _servers_snapshot(client) -> dict:
    """Copy of client.servers taken under MCPClientManager._lock when available."""
    if _has_manager_api(client, "get_servers_snapshot"):
        return client.get_servers_snapshot()
    return dict(client.servers)


class MCPDiscoveryWorker(QThread):
    """Background worker for non-blocking MCP tool discovery across servers [ENH-38]."""

    discovery_finished = pyqtSignal(dict)  # results: {server_name: tool_count}
    discovery_failed = pyqtSignal(str)     # error message

    def __init__(self, client, parent=None):
        super().__init__(parent)
        self.client = client
        self._interrupted = False

    def requestInterruption(self):
        self._interrupted = True
        super().requestInterruption()

    def isInterruptionRequested(self) -> bool:
        return self._interrupted or super().isInterruptionRequested()

    def run(self):
        try:
            if self.isInterruptionRequested():
                return
            results = self.client.discover_all()
            if self.isInterruptionRequested():
                return
            self.client.sync_to_registry()
            from config import CONFIG, save_settings
            CONFIG["mcp_servers"] = self.client.to_config()
            if not save_settings():
                logger.warning(
                    "MCP server list could not be saved to disk "
                    "(discovered servers will not survive a restart)"
                )
            if not self.isInterruptionRequested():
                self.discovery_finished.emit(results)
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, TimeoutError, ConnectionError) as e:
            # best-effort fail-soft discovery error handling
            logger.warning(f"MCP discovery worker error: {e}")
            if not self.isInterruptionRequested():
                self.discovery_failed.emit(str(e))


class MCPClientTabMixin:
    """Mixin that adds an MCP Client management tab."""

    @property
    def context(self):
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
            restore_chat_input=(
                (lambda text: self.txt_input.setPlainText(text))
                if hasattr(self, "txt_input")
                else None
            ),
            switch_tab=(
                (lambda index: self.tabs.setCurrentIndex(index))
                if hasattr(self, "tabs")
                else None
            ),
        )

    @context.setter
    def context(self, value):
        self.ctx = value

    def create_mcp_client_tab(self):
        """Build and return the MCP Client tab widget."""
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(6, 6, 6, 6)

        # -- Header --
        header = QHBoxLayout()
        title = QLabel("MCP Client")
        title.setStyleSheet("font-size: 13pt; font-weight: bold; color: #8B5CF6;")
        header.addWidget(title)
        header.addStretch()
        self._mcp_status_label = QLabel("No servers configured")
        self._mcp_status_label.setStyleSheet("font-size: 9pt; color: #9CA3AF;")
        header.addWidget(self._mcp_status_label)
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._mcp_refresh)
        header.addWidget(btn_refresh)
        btn_discover = QPushButton("Discover All")
        btn_discover.setStyleSheet("background-color: #1e3a5f; border-color: #2563eb;")
        btn_discover.clicked.connect(self._mcp_discover_all)
        self._mcp_btn_discover = btn_discover
        header.addWidget(btn_discover)
        layout.addLayout(header)

        # -- Server table --
        self._mcp_table = QTableWidget(0, 5)
        self._mcp_table.setHorizontalHeaderLabels(["Name", "URL", "Tools", "Status", "Enabled"])
        self._mcp_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeMode.ResizeToContents
        )
        self._mcp_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.ResizeMode.Stretch
        )
        self._mcp_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._mcp_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._mcp_table.currentCellChanged.connect(self._mcp_on_selection_changed)
        self._mcp_table.setMaximumHeight(200)
        layout.addWidget(self._mcp_table)

        # -- Add server form --
        form_group = QGroupBox("Add / Edit MCP Server")
        form_layout = QHBoxLayout(form_group)
        self._mcp_name_input = QLineEdit()
        self._mcp_name_input.setPlaceholderText("Server name...")
        self._mcp_name_input.setMaximumWidth(160)
        form_layout.addWidget(self._mcp_name_input)
        self._mcp_url_input = QLineEdit()
        self._mcp_url_input.setPlaceholderText("URL (e.g. http://127.0.0.1:9100)")
        form_layout.addWidget(self._mcp_url_input)
        self._mcp_timeout_spin = QSpinBox()
        self._mcp_timeout_spin.setRange(1, 120)
        self._mcp_timeout_spin.setValue(15)
        self._mcp_timeout_spin.setSuffix("s")
        self._mcp_timeout_spin.setMaximumWidth(60)
        form_layout.addWidget(self._mcp_timeout_spin)
        btn_connect = QPushButton("Connect")
        btn_connect.setStyleSheet("background-color: #1e3a5f; border-color: #2563eb;")
        btn_connect.clicked.connect(self._mcp_add_server)
        self._mcp_btn_connect = btn_connect
        form_layout.addWidget(btn_connect)
        btn_delete = QPushButton("Remove")
        btn_delete.setStyleSheet("background-color: #7f1d1d; border-color: #991b1b;")
        btn_delete.clicked.connect(self._mcp_remove_selected)
        form_layout.addWidget(btn_delete)
        btn_test = QPushButton("Test")
        btn_test.clicked.connect(self._mcp_test_selected)
        self._mcp_btn_test = btn_test
        form_layout.addWidget(btn_test)
        layout.addWidget(form_group)

        # -- Detail panel --
        detail_group = QGroupBox("Server Details & Discovered Tools")
        detail_layout = QVBoxLayout(detail_group)
        self._mcp_detail_text = QTextEdit()
        self._mcp_detail_text.setReadOnly(True)
        self._mcp_detail_text.setMaximumHeight(180)
        self._mcp_detail_text.setPlaceholderText("Select a server to see its details.")
        self._mcp_detail_text.setStyleSheet("font-size: 9pt;")
        detail_layout.addWidget(self._mcp_detail_text)

        # -- Call tool form --
        call_layout = QHBoxLayout()
        call_layout.addWidget(QLabel("Call Tool:"))
        self._mcp_call_tool_input = QLineEdit()
        self._mcp_call_tool_input.setPlaceholderText("Tool name...")
        self._mcp_call_tool_input.setMaximumWidth(200)
        call_layout.addWidget(self._mcp_call_tool_input)
        self._mcp_call_args_input = QLineEdit()
        self._mcp_call_args_input.setPlaceholderText('JSON args (e.g. {"query": "test"})')
        call_layout.addWidget(self._mcp_call_args_input)
        btn_call = QPushButton("Call")
        btn_call.setStyleSheet("background-color: #1e3a5f; border-color: #2563eb;")
        btn_call.clicked.connect(self._mcp_call_tool)
        self._mcp_btn_call = btn_call
        call_layout.addWidget(btn_call)
        detail_layout.addLayout(call_layout)
        layout.addWidget(detail_group)

        # -- Stats bar --
        self._mcp_stats_label = QLabel("Servers: 0 | Synced tools: 0")
        self._mcp_stats_label.setStyleSheet("font-size: 9pt; color: #6B7280;")
        layout.addWidget(self._mcp_stats_label)
        layout.addStretch()

        QTimer.singleShot(100, self._mcp_refresh)
        return tab

    def _get_mcp_client(self):
        """Get the MCP client manager singleton."""
        try:
            from mcp_client import get_mcp_client
            return get_mcp_client()
        except ImportError:
            return None

    def _mcp_refresh(self):
        """Reload the server table from the MCP client.
        Guarded against deleted C++ widgets (e.g. during test teardown
        or shutdown when a QTimer.singleShot fires late)."""
        try:
            self._mcp_status_label.text()
        except RuntimeError:
            return  # C++ widget already deleted
        client = self._get_mcp_client()
        if not client:
            self._mcp_status_label.setText("MCP client not available")
            return
        servers = _servers_snapshot(client)
        self._mcp_table.setRowCount(len(servers))
        for i, (name, conn) in enumerate(sorted(servers.items())):
            self._mcp_table.setItem(i, 0, QTableWidgetItem(conn.name))
            self._mcp_table.setItem(i, 1, QTableWidgetItem(conn.url))
            self._mcp_table.setItem(i, 2, QTableWidgetItem(str(len(conn.tools))))
            if not conn.enabled:
                si = QTableWidgetItem("Disabled")
                si.setForeground(Qt.GlobalColor.gray)
            elif conn.error:
                si = QTableWidgetItem("Error")
                si.setForeground(Qt.GlobalColor.red)
            elif getattr(conn, "server_info", None) is not None or getattr(conn, "tools", None):
                si = QTableWidgetItem("Connected")
                si.setForeground(Qt.GlobalColor.green)
            else:
                si = QTableWidgetItem("Not Connected")
                si.setForeground(Qt.GlobalColor.yellow)
            self._mcp_table.setItem(i, 3, si)
            self._mcp_table.setItem(i, 4, QTableWidgetItem("Yes" if conn.enabled else "No"))
            self._mcp_table.item(i, 0).setData(Qt.ItemDataRole.UserRole, name)
        total_tools = sum(len(c.tools) for c in servers.values())
        synced = (client.get_synced_count() if _has_manager_api(client, "get_synced_count")
                  else len(client._synced_commands))
        self._mcp_stats_label.setText(
            "Servers: {} | Total tools: {} | Synced: {}".format(
                len(servers), total_tools, synced))
        self._mcp_status_label.setText(
            "{} servers, {} tools".format(len(servers), synced))

    def _mcp_on_selection_changed(self, row, col):
        """Show details for the selected server."""
        if row < 0:
            self._mcp_detail_text.setPlainText("Select a server to see details.")
            return
        item = self._mcp_table.item(row, 0)
        if not item:
            return
        server_name = item.data(Qt.ItemDataRole.UserRole)
        client = self._get_mcp_client()
        if not client:
            return
        servers = _servers_snapshot(client)
        if server_name not in servers:
            return
        conn = servers[server_name]
        lines = [
            "Name: {}".format(conn.name),
            "URL: {}".format(conn.url),
            "Enabled: {}".format(conn.enabled),
            "Timeout: {}s".format(conn.timeout),
            "Tools: {}".format(len(conn.tools)),
        ]
        if conn.server_info:
            lines.append("Server info: {}".format(
                json.dumps(conn.server_info, indent=2)))
        if conn.error:
            lines.append("Last error: {}".format(conn.error))
        if conn.tools:
            lines.append("Discovered tools ({}):".format(len(conn.tools)))
            for tool in conn.tools:
                if not isinstance(tool, dict):
                    continue
                tname = tool.get("name", "?")
                tdesc = str(tool.get("description") or "")[:80]
                lines.append("  {}: {}".format(tname, tdesc))
                schema = tool.get("inputSchema")
                if not isinstance(schema, dict):
                    schema = {}
                props = schema.get("properties")
                if not isinstance(props, dict):
                    props = {}
                for pname, pinfo in props.items():
                    if not isinstance(pinfo, dict):
                        continue
                    ptype = pinfo.get("type", "?")
                    pdesc = str(pinfo.get("description") or "")[:40]
                    lines.append("    {} ({}): {}".format(pname, ptype, pdesc))
        else:
            lines.append("No tools discovered. Click Discover All.")
        self._mcp_detail_text.setPlainText("\n".join(lines))

    def _mcp_add_server(self):
        """Add or update an MCP server connection."""
        name = self._mcp_name_input.text().strip()
        url = self._mcp_url_input.text().strip()
        timeout = self._mcp_timeout_spin.value()
        if not name:
            QMessageBox.warning(self._mcp_table, "Missing Name",
                                "Enter a server name.")
            return
        if not url:
            QMessageBox.warning(self._mcp_table, "Missing URL",
                                "Enter a server URL.")
            return
        import urllib.parse
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme.lower() not in ("http", "https"):
            QMessageBox.warning(self._mcp_table, "Invalid URL",
                                "MCP server URL must use http:// or https://")
            return
        client = self._get_mcp_client()
        if not client:
            QMessageBox.critical(self._mcp_table, "Error",
                                 "MCP client not available.")
            return
        from config import CONFIG, save_settings
        from mcp_client import MCPServerConnection
        conn = MCPServerConnection(name=name, url=url, enabled=True,
                                   timeout=timeout)
        lock = getattr(client, "_lock", None)
        if lock is not None:
            with lock:
                old_conn = client.servers.get(name)
                if old_conn is not None and old_conn is not conn and hasattr(old_conn, "close"):
                    old_conn.close()
                client.servers[name] = conn
        else:
            old_conn = client.servers.get(name)
            if old_conn is not None and old_conn is not conn and hasattr(old_conn, "close"):
                old_conn.close()
            client.servers[name] = conn

        def _connect():
            try:
                ok = conn.initialize()
                if ok:
                    tools = conn.discover_tools()
                    client.sync_to_registry()
                    CONFIG["mcp_servers"] = client.to_config()
                    if not save_settings():
                        logger.warning(
                            "MCP server list could not be saved to disk "
                            "(new connection will not survive a restart)"
                        )
                    _dispatch_ui(lambda: (
                        self._mcp_refresh(),
                        self.context.log(
                            "MCP connected: {} -- {} tools".format(
                                name, len(tools))),
                    ))
                else:
                    _dispatch_ui(lambda: (
                        self._mcp_refresh(),
                        self.context.log(
                            "MCP connect failed: {} -- {}".format(
                                name, conn.error)),
                    ))
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, TimeoutError, ConnectionError) as e:
                err_str = str(e)
                _dispatch_ui(lambda err=err_str: (
                    self._mcp_refresh(),
                    self.context.log("MCP error: {}".format(err)),
                ))

        self._mcp_status_label.setText(
            "Connecting to {}...".format(name))
        threading.Thread(target=_connect, daemon=True).start()
        self._mcp_name_input.clear()
        self._mcp_url_input.clear()

    def _mcp_remove_selected(self):
        """Remove the selected MCP server."""
        row = self._mcp_table.currentRow()
        if row < 0:
            QMessageBox.information(self._mcp_table, "No Selection",
                                    "Select a server.")
            return
        item = self._mcp_table.item(row, 0)
        if not item:
            return
        server_name = item.data(Qt.ItemDataRole.UserRole)
        reply = QMessageBox.question(
            self._mcp_table, "Remove Server",
            "Remove MCP server '{}'?".format(server_name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        client = self._get_mcp_client()
        if not client:
            return
        if _has_manager_api(client, "remove_server"):
            client.remove_server(server_name)
        else:
            lock = getattr(client, "_lock", None)
            if lock is not None:
                with lock:
                    old_conn = client.servers.pop(server_name, None)
                    if old_conn is not None and hasattr(old_conn, "close"):
                        old_conn.close()
            else:
                old_conn = client.servers.pop(server_name, None)
                if old_conn is not None and hasattr(old_conn, "close"):
                    old_conn.close()
            from plugin_registry import registry
            server_slug = server_name.upper().replace(" ", "_")
            prefix = "MCP_{}_".format(server_slug)
            raw_prefix = "MCP_{}_".format(server_name.upper())
            to_remove = [
                c for c in list(client._synced_commands)
                if c.startswith(prefix) or c.startswith(raw_prefix)
            ]
            for cmd in to_remove:
                if cmd in registry.plugins:
                    del registry.plugins[cmd]
                registry.disabled.discard(cmd)
                client._synced_commands.pop(cmd, None)
            for cmd in [
                c for c in list(registry.plugins)
                if c.startswith(prefix) or c.startswith(raw_prefix)
            ]:
                del registry.plugins[cmd]
                registry.disabled.discard(cmd)
        from config import CONFIG, save_settings
        CONFIG["mcp_servers"] = client.to_config()
        if not save_settings():
            self.context.log(
                "⚠️ MCP server list could not be saved to disk "
                "(the removal will not survive a restart)"
            )
        self._mcp_refresh()
        self._mcp_detail_text.clear()
        self.context.log(
            "MCP server removed: {}".format(server_name))

    def _mcp_test_selected(self):
        """Test connectivity to the selected server."""
        row = self._mcp_table.currentRow()
        if row < 0:
            QMessageBox.information(self._mcp_table, "No Selection",
                                    "Select a server.")
            return
        item = self._mcp_table.item(row, 0)
        if not item:
            return
        server_name = item.data(Qt.ItemDataRole.UserRole)
        client = self._get_mcp_client()
        if not client:
            return
        conn = _servers_snapshot(client).get(server_name)
        if conn is None:
            return
        self._mcp_detail_text.setPlainText(
            "Testing {}...".format(conn.name))

        def _test():
            try:
                health = conn.check_health()
                _dispatch_ui(lambda:
                    self._mcp_show_test_result(conn.name, health))
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, TimeoutError, ConnectionError) as e:
                err_str = str(e)
                _dispatch_ui(lambda err=err_str:
                    self._mcp_detail_text.setPlainText(
                        "Test failed: {}".format(err)))

        threading.Thread(target=_test, daemon=True).start()

    def _mcp_show_test_result(self, name, health):
        """Display health check result."""
        if health["ok"]:
            text = "{} is reachable! Tools: {}".format(
                name, health["tool_count"])
            self.context.log(
                "MCP test passed: {} ({} tools)".format(
                    name, health["tool_count"]))
        else:
            text = "{} is not reachable! Error: {}".format(
                name, health["error"])
            self.context.log(
                "MCP test failed: {} -- {}".format(
                    name, health["error"]))
        self._mcp_detail_text.setPlainText(text)

    def _mcp_discover_all(self):
        """Re-discover tools from all servers via background MCPDiscoveryWorker [ENH-38]."""
        client = self._get_mcp_client()
        if not client:
            return

        worker = getattr(self, "_mcp_discovery_worker", None)
        if worker is not None and hasattr(worker, "isRunning") and worker.isRunning():
            self._mcp_status_label.setText("Discovery already in progress...")
            return

        self._mcp_status_label.setText("Discovering tools...")
        btn_discover = getattr(self, "_mcp_btn_discover", None)
        if btn_discover is not None and hasattr(btn_discover, "setEnabled"):
            btn_discover.setEnabled(False)

        parent = self if isinstance(self, QObject) else None
        worker = MCPDiscoveryWorker(client, parent=parent)
        self._mcp_discovery_worker = worker

        worker.discovery_finished.connect(self._on_mcp_discovery_finished)
        worker.discovery_failed.connect(self._on_mcp_discovery_failed)
        worker.start()

    def _on_mcp_discovery_finished(self, results: dict):
        """Handle successful MCP discovery results on GUI thread [ENH-38]."""
        btn_discover = getattr(self, "_mcp_btn_discover", None)
        if btn_discover is not None and hasattr(btn_discover, "setEnabled"):
            btn_discover.setEnabled(True)
        total = sum(results.values())
        parts = ["{}: {}".format(n, c) for n, c in sorted(results.items())]
        msg = "Discovery complete -- {} tools across {} servers".format(total, len(results))
        text = msg + "\n\n" + "\n".join(parts)
        self._mcp_refresh()
        self._mcp_detail_text.setPlainText(text)
        self.context.log("MCP discovery: {}".format(msg))

    def _on_mcp_discovery_failed(self, err: str):
        """Handle MCP discovery failure on GUI thread [ENH-38]."""
        btn_discover = getattr(self, "_mcp_btn_discover", None)
        if btn_discover is not None and hasattr(btn_discover, "setEnabled"):
            btn_discover.setEnabled(True)
        self._mcp_refresh()
        diagnostic = (
            f"❌ MCP Discovery Failed:\n{err}\n\n"
            "Troubleshooting:\n"
            "- Ensure configured MCP server executables exist in system PATH.\n"
            "- Verify network host/port availability for SSE transport servers.\n"
            "- Check settings.json for valid MCP server arguments and environment variables."
        )
        if hasattr(self, "_mcp_detail_text") and self._mcp_detail_text is not None:
            self._mcp_detail_text.setPlainText(diagnostic)
        self.context.log("MCP discovery failed: {}".format(err))

    def teardown_mcp(self):
        """Stop background discovery worker on teardown [ENH-38]."""
        worker = getattr(self, "_mcp_discovery_worker", None)
        if worker is not None and hasattr(worker, "isRunning") and worker.isRunning():
            worker.requestInterruption()
            worker.wait(500)

    def _mcp_call_tool(self):
        """Call a tool on the selected server."""
        row = self._mcp_table.currentRow()
        if row < 0:
            QMessageBox.information(self._mcp_table, "No Selection",
                                    "Select a server.")
            return
        item = self._mcp_table.item(row, 0)
        if not item:
            return
        server_name = item.data(Qt.ItemDataRole.UserRole)
        tool_name = self._mcp_call_tool_input.text().strip()
        if not tool_name:
            QMessageBox.warning(self._mcp_table, "Missing Tool",
                                "Enter a tool name.")
            return
        args_text = self._mcp_call_args_input.text().strip()
        try:
            args = json.loads(args_text) if args_text else {}
        except json.JSONDecodeError as e:
            QMessageBox.warning(self._mcp_table, "Invalid JSON",
                                "Args must be valid JSON: {}".format(e))
            return
        if not isinstance(args, dict):
            QMessageBox.warning(self._mcp_table, "Invalid JSON",
                                "Args must be a JSON object {...}.")
            return
        client = self._get_mcp_client()
        if not client:
            return
        conn = _servers_snapshot(client).get(server_name)
        if conn is None:
            return
        self._mcp_detail_text.setPlainText(
            "Calling {} on {}...".format(tool_name, conn.name))
        btn_call = getattr(self, "_mcp_btn_call", None)
        if btn_call is not None and hasattr(btn_call, "setEnabled"):
            btn_call.setEnabled(False)

        def _call():
            try:
                result = conn.call_tool(tool_name, args)
                if not isinstance(result, dict):
                    result = {"content": [{"type": "text", "text": str(result)}]}
                content_items = result.get("content")
                if not isinstance(content_items, list):
                    content_items = []
                texts = [str(c.get("text", ""))
                         for c in content_items
                         if isinstance(c, dict) and c.get("type") == "text"]
                output = ("\n".join(texts) if texts
                          else json.dumps(result, indent=2))
                is_error = result.get("isError", False)
                label = "Error" if is_error else "Result"
                msg = "MCP call: {} on {} {}".format(
                    tool_name, conn.name,
                    "failed" if is_error else "ok")
                _dispatch_ui(lambda: (
                    btn_call.setEnabled(True) if btn_call is not None and hasattr(btn_call, "setEnabled") else None,
                    self._mcp_detail_text.setPlainText(
                        "{} from {}:\n\n{}".format(
                            label, tool_name, output)),
                    self.context.log(msg),
                ))
            except (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, TimeoutError, ConnectionError) as e:
                err_str = str(e)
                _dispatch_ui(lambda err=err_str: (
                    btn_call.setEnabled(True) if btn_call is not None and hasattr(btn_call, "setEnabled") else None,
                    self._mcp_detail_text.setPlainText(
                        "Call failed: {}".format(err)),
                ))

        threading.Thread(target=_call, daemon=True).start()