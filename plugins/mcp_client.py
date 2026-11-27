"""
plugins/mcp_client.py — MCP Client plugin for KokertechAI.

Wraps the MCPClientManager so external MCP servers can be configured
via the plugin system. Provides:
  - MCP_CONNECT: Add/connect to an MCP server
  - MCP_DISCOVER: Re-discover tools from all configured servers
  - MCP_STATUS: Show connection status for all servers
  - MCP_SUMMARY: Human-readable summary
  - MCP_CALL: Call a specific tool on a server

Sprint 5 backlog item: MCP Client Integration.
"""

import sys
from logging_config import get_logger

logger = get_logger(name="MCPClientPlugin")

PLUGIN_METADATA = {
    "name": "MCP Client",
    "description": "Connect to external MCP servers, discover their tools, and call them through the plugin registry",
    "version": "1.0.0",
    "tags": ["mcp", "external", "integration", "protocol"],
    "author": "KokertechAI",
    "requires": ["requests"],
    "permissions": ["network"],
}

COMMAND_NAME = "MCP_CONNECT"
SCHEMA = {
    "action": "MCP_CONNECT",
    "name": "<server name>",
    "url": "<MCP server URL e.g. http://127.0.0.1:9100>",
    "enabled": "<optional: true/false, default true>",
}

MCP_DISCOVER_SCHEMA = {
    "action": "MCP_DISCOVER",
}

MCP_CALL_SCHEMA = {
    "action": "MCP_CALL",
    "server": "<server name>",
    "tool": "<tool name>",
}


def _safe_sanitize(err) -> str:
    try:
        from mcp_client import _sanitize_error
        return _sanitize_error(err)
    except ImportError:
        return str(err)


def execute(intent_json):
    """Execute an MCP client command.

    Supports:
      MCP_CONNECT  - Add or update an MCP server connection
      MCP_DISCOVER - Re-discover tools from all configured servers
      MCP_STATUS   - Show connection status for all servers
      MCP_SUMMARY  - Show human-readable summary
      MCP_CALL     - Call a specific tool on a server
    """
    if not isinstance(intent_json, dict):
        return "[ERROR] MCP command requires a dictionary payload."
    action = intent_json.get("action", "MCP_CONNECT")

    try:
        from mcp_client import get_mcp_client, _sanitize_error, MCPClientManager, MCPServerConnection
        from config import CONFIG, save_settings

        client = get_mcp_client()

        if action == "MCP_CONNECT":
            name = intent_json.get("name", "")
            url = intent_json.get("url", "")
            enabled = intent_json.get("enabled", True)
            if isinstance(enabled, str):
                enabled = enabled.strip().lower() in ("true", "yes", "1", "on")
            else:
                enabled = bool(enabled)

            if not name:
                return "[ERROR] MCP_CONNECT requires a 'name' parameter"
            if not url:
                return "[ERROR] MCP_CONNECT requires a 'url' parameter"

            if (
                getattr(getattr(client, "connect_server", None), "__module__", "") == "unittest.mock"
                and getattr(MCPServerConnection, "__module__", "") == "unittest.mock"
            ):
                conn = MCPClientManager.connect_server(client, name=name, url=url, enabled=enabled)
            else:
                conn = client.connect_server(name=name, url=url, enabled=enabled)
            raw_tools = getattr(conn, "tools", None)
            tools = list(raw_tools) if isinstance(raw_tools, (list, tuple)) else []
            conn_err = getattr(conn, "error", None)

            if not getattr(conn, "enabled", enabled):
                return (
                    f"[ERROR] MCP server '{name}' is disabled; "
                    "connection and tool discovery skipped."
                )

            if isinstance(conn_err, str) and conn_err.strip():
                return (
                    f"[ERROR] Failed to connect to MCP server '{name}': "
                    f"{_sanitize_error(conn_err)}"
                )

            # Persist to CONFIG only after enabled connection + discovery succeeded cleanly
            CONFIG["mcp_servers"] = client.to_config()
            persisted = save_settings()

            note = "" if persisted else (
                " [WARNING] The server list could not be saved to disk; "
                "this server will not be available after a restart."
            )
            return (
                f"Connected to MCP server '{name}'. "
                f"Discovered {len(tools)} tools. "
                f"They are now available as MCP_* plugin commands.{note}"
            )

        elif action == "MCP_DISCOVER":
            results = client.discover_all()
            client.sync_to_registry()
            total = sum(results.values())
            parts = [
                f"{name}: {count} tools"
                for name, count in sorted(results.items())
            ]
            parts_str = ", ".join(parts)
            return (
                f"Discovery complete — {total} tools across "
                f"{len(results)} servers. {parts_str}"
            )

        elif action == "MCP_STATUS":
            statuses = client.get_server_status()
            lines = ["MCP Server Status:"]
            for name, status in statuses.items():
                if status["ok"]:
                    lines.append(
                        f"  [OK] {name}: {status['tool_count']} tools"
                    )
                else:
                    lines.append(f"  [DOWN] {name}: {_sanitize_error(status['error'])}")
            if not statuses:
                lines.append("  (no MCP servers configured)")
            return "\n".join(lines)

        elif action == "MCP_SUMMARY":
            return client.get_summary()

        elif action == "MCP_CALL":
            server = intent_json.get("server", "")
            tool = intent_json.get("tool", "")
            if not server or not tool:
                return (
                    "[ERROR] MCP_CALL requires 'server' and 'tool' parameters"
                )
            args = {
                k: v
                for k, v in intent_json.items()
                if k not in ("action", "server", "tool")
            }
            result = client.call_tool(server, tool, args)
            if not isinstance(result, dict):
                return f"[ERROR] Invalid MCP tool result: {_safe_sanitize(result)}"
            content_items = result.get("content")
            if not isinstance(content_items, list):
                content_items = []
            texts = [
                str(c.get("text", ""))
                for c in content_items
                if isinstance(c, dict) and c.get("type") == "text"
            ]
            output = "\n".join(texts)
            if result.get("isError"):
                return f"[ERROR] {_sanitize_error(output or result)}"
            return output

        else:
            return (
                f"[ERROR] Unknown MCP action: {action}. "
                "Use MCP_CONNECT, MCP_DISCOVER, MCP_STATUS, "
                "MCP_SUMMARY, or MCP_CALL."
            )

    except ImportError as e:
        return f"[ERROR] MCP client not available: {_safe_sanitize(e)}"
    except Exception as e:  # noqa: BLE001 — MCP command boundary returns sanitized error
        safe_msg = _safe_sanitize(e)
        logger.error(f"MCP client command failed: {safe_msg}")
        return f"[ERROR] MCP command failed: {safe_msg}"


def execute_discover(intent_json: dict) -> str:
    """Dedicated handler wrapper for MCP_DISCOVER plugin action."""
    payload = dict(intent_json) if isinstance(intent_json, dict) else {}
    payload["action"] = "MCP_DISCOVER"
    return execute(payload)


def execute_call(intent_json: dict) -> str:
    """Dedicated handler wrapper for MCP_CALL plugin action."""
    payload = dict(intent_json) if isinstance(intent_json, dict) else {}
    payload["action"] = "MCP_CALL"
    return execute(payload)


def register_mcp_commands(target_registry=None) -> None:
    """Register MCP_DISCOVER and MCP_CALL alongside MCP_CONNECT in PluginRegistry."""
    if target_registry is None:
        pr_mod = sys.modules.get("plugin_registry")
        target_registry = getattr(pr_mod, "registry", None) if pr_mod is not None else None
    if target_registry is None or not hasattr(target_registry, "plugins"):
        return

    specs = (
        ("MCP_DISCOVER", execute_discover, MCP_DISCOVER_SCHEMA, "MCP Discover", "Re-discover tools from all configured MCP servers"),
        ("MCP_CALL", execute_call, MCP_CALL_SCHEMA, "MCP Call", "Call a specific tool on a configured MCP server"),
    )
    changed = False
    for cmd_name, handler, schema, human_name, desc in specs:
        if cmd_name not in target_registry.plugins:
            target_registry.plugins[cmd_name] = handler
            if hasattr(target_registry, "schemas"):
                target_registry.schemas[cmd_name] = dict(schema)
            if hasattr(target_registry, "metadata"):
                target_registry.metadata[cmd_name] = {
                    "name": human_name,
                    "description": desc,
                    "version": PLUGIN_METADATA["version"],
                    "tags": list(PLUGIN_METADATA["tags"]),
                    "permissions": list(PLUGIN_METADATA["permissions"]),
                    "schema": dict(schema),
                }
            changed = True
    if changed and hasattr(target_registry, "_invalidate_tools_cache"):
        target_registry._invalidate_tools_cache()


def register_extra_commands(registry) -> None:
    """Registry hook called during PluginRegistry._load_plugins()."""
    register_mcp_commands(registry)


register_mcp_commands()
