"""
mcp_client.py — MCP (Model Context Protocol) Client for KokertechAI.

Connects to external MCP servers via HTTP, discovers their tools,
and makes them callable through the plugin registry.

Supports:
  - Multiple concurrent server connections
  - Automatic tool discovery via tools/list
  - Tool invocation via tools/call
  - JSON-RPC 2.0 protocol
  - Per-server enable/disable
  - Connection health checks

Sprint 5 backlog item: MCP Client Integration.
"""

import ipaddress
import itertools
import json
import re
import socket
import threading
import urllib.parse
from typing import Optional, List, Dict, Tuple, Any

import requests

from logging_config import get_logger


logger = get_logger(name="MCPClient")

MCP_PROTOCOL_VERSION = "2024-11-05"
DEFAULT_TIMEOUT = 30
DISCOVERY_TIMEOUT = 10

_BLOCKED_METADATA_HOSTS = frozenset({
    "169.254.169.254",
    "metadata.google.internal",
    "100.100.100.200",
    "fd00:ec2::254",
    "metadata.goog",
})

_IPV6_ULA_NET = ipaddress.IPv6Network("fc00::/7")
_NON_CANONICAL_IPV4_RE = re.compile(
    r"^(?:0[xX][0-9a-fA-F]+|0[0-7]*|[0-9]+)"
    r"(?:\.(?:0[xX][0-9a-fA-F]+|0[0-7]*|[0-9]+)){0,3}$"
)
_EMBEDDED_SSRF_HOST_RE = re.compile(
    r"(?:(?<!\d)(?:169[.-]254[.-]\d+[.-]\d+"
    r"|100[.-]100[.-]100[.-]200"
    r"|127[.-]\d+[.-]\d+[.-]\d+"
    r"|10[.-]\d+[.-]\d+[.-]\d+"
    r"|192[.-]168[.-]\d+[.-]\d+"
    r"|172[.-](?:1[6-9]|2\d|3[01])[.-]\d+[.-]\d+"
    r"|0[.-]0[.-]0[.-]0)(?!\d)"
    r"|(?<![0-9a-fA-F])fd00[:.-]ec2[:.-]+254(?![0-9a-fA-F])"
    r"|metadata\.google\.internal)",
    re.IGNORECASE,
)


def _sanitize_error(message: Any) -> str:
    """Strip internal paths, URLs, credentials and host addresses from error strings.

    MCP failures are surfaced to the UI and fed back into the model, so raw
    request exceptions must not disclose loopback ports, private endpoints,
    credentials, or filesystem layout.
    """
    clean = str(message)
    clean = re.sub(r"\b[A-Za-z][A-Za-z0-9+.-]*://\S+", "<redacted-url>", clean)
    clean = re.sub(r"[^\s/@:]+:[^\s/@]+@[^\s/'\"]+", "<redacted-url>", clean)
    clean = re.sub(r"[^\s/@]+@[^\s/'\"]+", "<redacted-url>", clean)
    clean = re.sub(r"\\\\[^\s\\/'\"]+\\[^\s'\"]*", "<redacted_path>", clean)
    clean = re.sub(r"[A-Za-z]:(?:\\|/)[^\s'\"]+", "<redacted_path>", clean)
    clean = re.sub(
        r"\[[0-9a-fA-F:]+(?:%[A-Za-z0-9_.-]+)?\](?::\d+)?",
        "<redacted-host>",
        clean,
    )
    clean = re.sub(
        r"(?<![\w:])(?:(?:[0-9a-fA-F]{1,4}:){1,7}:(?:[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4})*)?"
        r"|::(?:[0-9a-fA-F]{1,4}:){0,6}[0-9a-fA-F]{1,4}|::1"
        r"|(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4})(?:%[A-Za-z0-9_.-]+)?(?![\w:])",
        "<redacted-host>",
        clean,
    )
    clean = re.sub(r"\b\d{1,3}(?:\.\d{1,3}){3}(?::\d+)?\b", "<redacted-host>", clean)
    clean = re.sub(
        r"(?:(?<=^)|(?<=[\s(\['\"=]))/(?:(?:etc|var|usr|home|tmp|opt|root|proc|sys|dev|mnt|srv|Users)(?:/[^\s'\"]*)?|(?:[A-Za-z0-9._-]+/)+[^\s'\"]*)",
        "<redacted_path>",
        clean,
    )
    return clean


def _check_ip_address(ip_obj: ipaddress._BaseAddress, host: str, *, allow_loopback: bool) -> None:
    """Validate an IP address (and any IPv4-mapped form) against SSRF ranges."""
    candidates = [ip_obj]
    mapped = getattr(ip_obj, "ipv4_mapped", None)
    if mapped is not None:
        candidates.append(mapped)
    for addr in candidates:
        if addr.is_loopback:
            if not allow_loopback:
                raise ValueError(
                    f"Blocked DNS resolution to loopback address for MCP server host: '{host}'"
                )
            continue
        if addr.is_link_local:
            raise ValueError(f"Blocked link-local address in MCP server URL: '{host}'")
        if addr.is_unspecified:
            raise ValueError(f"Blocked unspecified address in MCP server URL: '{host}'")
        if addr.is_multicast or addr.is_reserved:
            raise ValueError(f"Blocked reserved/multicast address in MCP server URL: '{host}'")
        if isinstance(addr, ipaddress.IPv6Address) and (addr in _IPV6_ULA_NET or addr.is_site_local):
            raise ValueError(f"Blocked IPv6 ULA/site-local address in MCP server URL: '{host}'")
        if addr.is_private:
            raise ValueError(f"Blocked private network address in MCP server URL: '{host}'")
        if not addr.is_global:
            raise ValueError(f"Blocked non-global address in MCP server URL: '{host}'")


def _validate_mcp_url(url: str) -> str:
    """Validate an MCP server URL against scheme, userinfo, and SSRF targets."""
    if not isinstance(url, str) or not url.strip():
        raise ValueError("Invalid MCP server URL: empty URL.")
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() not in ("http", "https"):
        raise ValueError(
            f"Invalid MCP server URL scheme: '{parsed.scheme}'. Only 'http' and 'https' are allowed."
        )
    if parsed.username is not None or parsed.password is not None or "@" in (parsed.netloc or ""):
        raise ValueError("Blocked URL credentials (userinfo) in MCP server URL.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("Invalid MCP server URL: missing hostname.")
    stripped_host = host.split("%", 1)[0]
    if host in _BLOCKED_METADATA_HOSTS or stripped_host in _BLOCKED_METADATA_HOSTS:
        raise ValueError(f"Blocked cloud metadata endpoint in MCP server URL: '{host}'")

    try:
        ip = ipaddress.ip_address(stripped_host)
    except ValueError:
        ip = None

    if ip is not None:
        _check_ip_address(ip, host, allow_loopback=True)
        return url.rstrip("/")

    if stripped_host.endswith((".internal", ".local")) or _EMBEDDED_SSRF_HOST_RE.search(stripped_host):
        raise ValueError(f"Blocked internal/metadata hostname in MCP server URL: '{host}'")

    # Reject non-canonical numeric/octal/hex/shorthand IPv4 notations
    if _NON_CANONICAL_IPV4_RE.fullmatch(stripped_host):
        raise ValueError(f"Blocked non-canonical IPv4 address in MCP server URL: '{host}'")
    try:
        socket.inet_aton(stripped_host)
    except OSError:
        pass
    else:
        raise ValueError(f"Blocked non-canonical IPv4 address in MCP server URL: '{host}'")

    if stripped_host == "localhost" or stripped_host.endswith(".localhost"):
        return url.rstrip("/")

    # Resolve all non-loopback hostnames (including single-label names like
    # "metadata" or "redis") and fail closed on DNS failure or empty results.
    try:
        infos = socket.getaddrinfo(stripped_host, None, 0, socket.SOCK_STREAM)
    except OSError as exc:
        raise ValueError(
            f"Blocked MCP server URL: DNS resolution failed for '{host}'"
        ) from exc
    if not infos:
        raise ValueError(
            f"Blocked MCP server URL: DNS resolution returned no addresses for '{host}'"
        )
    valid_ip_checked = False
    for info in infos:
        sockaddr = info[4]
        if not sockaddr:
            continue
        raw_ip = str(sockaddr[0]).split("%", 1)[0]
        try:
            resolved_ip = ipaddress.ip_address(raw_ip)
        except ValueError:
            continue
        valid_ip_checked = True
        if str(resolved_ip) in _BLOCKED_METADATA_HOSTS:
            raise ValueError(f"Blocked cloud metadata IP resolved for '{host}'")
        _check_ip_address(resolved_ip, host, allow_loopback=False)
    if not valid_ip_checked:
        raise ValueError(
            f"Blocked MCP server URL: DNS resolution yielded no valid IP addresses for '{host}'"
        )

    return url.rstrip("/")


class MCPServerConnection:
    """Connection to a single MCP server."""

    def __init__(self, name: str, url: str, enabled: bool = True,
                 timeout: int = DEFAULT_TIMEOUT):
        clean_url = _validate_mcp_url(url)
        self.name = name
        self.url = clean_url
        self.enabled = enabled
        self.timeout = timeout
        self.tools: list = []
        self.server_info: Optional[dict] = None
        self.error: Optional[str] = None
        self._session = requests.Session()
        self._id_counter = itertools.count(1)
        self._req_lock = threading.Lock()

    def close(self):
        """Close the underlying HTTP session."""
        session = getattr(self, "_session", None)
        if session is not None:
            session.close()

    def __repr__(self) -> str:
        return f"MCPServerConnection({self.name}, {self.url})"

    def _send_request(self, method: str, params: dict = None,
                      timeout: Optional[int] = None) -> dict:
        """Send a JSON-RPC request to the MCP server and return the result."""
        _validate_mcp_url(self.url)
        req_timeout = self.timeout if timeout is None else timeout
        with self._req_lock:
            req_id = next(self._id_counter)
            payload = {
                "jsonrpc": "2.0",
                "id": req_id,
                "method": method,
            }
            if params is not None:
                payload["params"] = params

            try:
                resp = self._session.post(
                    self.url,
                    json=payload,
                    timeout=req_timeout,
                    allow_redirects=False,
                )
                status_code = getattr(resp, "status_code", None)
                if isinstance(status_code, int) and 300 <= status_code < 400:
                    raise RuntimeError(f"MCP server redirect blocked (HTTP {status_code})")
                resp.raise_for_status()
                data = resp.json()
                if not isinstance(data, dict):
                    raise RuntimeError(
                        f"Invalid MCP JSON-RPC response: expected dict, got {type(data).__name__}"
                    )
                if data.get("id") != req_id:
                    raise RuntimeError(
                        f"MCP JSON-RPC response id mismatch: expected {req_id!r}, got {data.get('id')!r}"
                    )
            except requests.Timeout as exc:
                raise TimeoutError(f"MCP request timed out: {method}") from exc
            except requests.ConnectionError as e:
                raise ConnectionError(f"MCP connection failed: {_sanitize_error(e)}") from e
            except (requests.RequestException, OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
                raise RuntimeError(f"MCP request failed: {_sanitize_error(e)}") from e

        error = data.get("error")
        if error:
            if isinstance(error, dict):
                err_code = error.get("code", "?")
                err_msg = _sanitize_error(error.get("message", "?"))
            else:
                err_code = "?"
                err_msg = _sanitize_error(error)
            raise RuntimeError(f"MCP error {err_code}: {err_msg}")
        result = data.get("result", {})
        return result if isinstance(result, dict) else {"value": result}

    def initialize(self) -> bool:
        """Initialize the connection with the MCP server."""
        if not self.enabled:
            return False
        try:
            result = self._send_request("initialize", {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "KokertechAI", "version": "1.0"},
            }, timeout=DISCOVERY_TIMEOUT)
            self.server_info = result.get("serverInfo", {})
            self.error = None
            return True
        except Exception as e:  # noqa: BLE001 — MCP initialize failure stored in self.error
            self.error = _sanitize_error(e)
            logger.debug(f"MCP initialize failed: {self.error}")
            return False

    def discover_tools(self) -> list:
        """Discover tools from the MCP server."""
        if not self.enabled:
            return []
        if self.server_info is None:
            if not self.initialize():
                return []
        try:
            result = self._send_request("tools/list", timeout=DISCOVERY_TIMEOUT)
            tools = result.get("tools", [])
            self.tools = tools if isinstance(tools, list) else []
            self.error = None
            return self.tools
        except Exception as e:  # noqa: BLE001 — MCP tool discovery failure stored in self.error
            self.error = _sanitize_error(e)
            logger.debug(f"MCP tool discovery failed: {self.error}")
            return []

    def call_tool(self, name: str, arguments: dict) -> dict:
        """Call a tool on the MCP server."""
        if not self.enabled:
            return {"isError": True, "content": [{"type": "text", "text": "Server is disabled"}]}
        try:
            result = self._send_request("tools/call", {
                "name": name,
                "arguments": arguments,
            })
            if "content" not in result:
                result["content"] = [{"type": "text", "text": json.dumps(result)}]
            return result
        except Exception as e:  # noqa: BLE001 — MCP tool call failure returned as isError
            err_text = _sanitize_error(e)
            logger.warning(f"MCP tool call failed: {err_text}")
            return {"isError": True, "content": [{"type": "text", "text": err_text}]}

    def check_health(self) -> dict:
        """Check if the MCP server is healthy."""
        if not self.enabled:
            return {"ok": False, "error": "Server is disabled", "tool_count": 0}
        try:
            result = self._send_request("tools/list", timeout=DISCOVERY_TIMEOUT)
            tools = result.get("tools") if isinstance(result, dict) else []
            tool_count = len(tools) if isinstance(tools, list) else 0
            return {"ok": True, "error": None, "tool_count": tool_count}
        except (OSError, ValueError, RuntimeError, TypeError, KeyError, requests.RequestException) as e:
            return {"ok": False, "error": _sanitize_error(e), "tool_count": 0}


def _coerce_bool_flag(val: Any, default: bool = True) -> bool:
    """Normalize config boolean flags (including string values like 'false')."""
    if val is None:
        return default
    if isinstance(val, bool):
        return val
    if isinstance(val, str):
        s = val.strip().lower()
        if s in ("true", "1", "yes", "on"):
            return True
        if s in ("false", "0", "no", "off", ""):
            return False
        raise ValueError(f"Invalid boolean flag for 'enabled': {val!r}")
    if isinstance(val, (int, float)):
        return bool(val)
    return bool(val)


def _coerce_timeout(val: Any, default: int = DEFAULT_TIMEOUT) -> float:
    """Validate positive numeric server timeout."""
    if val is None:
        return default
    if isinstance(val, bool):
        raise ValueError(f"Invalid timeout value: {val!r}")
    try:
        parsed = int(val) if isinstance(val, int) else float(val)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"Invalid timeout value: {val!r}") from exc
    if parsed <= 0:
        raise ValueError(f"Timeout must be positive, got {parsed}")
    return parsed


class MCPClientManager:
    """Manages multiple MCP server connections."""

    def __init__(self):
        self.servers: Dict[str, MCPServerConnection] = {}
        self._lock = threading.RLock()
        self._synced_commands: Dict[str, str] = {}

    def connect_server(self, name: str, url: str, enabled: bool = True,
                       timeout: int = DEFAULT_TIMEOUT) -> MCPServerConnection:
        """Validate, register, discover, and sync an MCP server connection."""
        enabled_bool = _coerce_bool_flag(enabled, default=True)
        timeout_val = _coerce_timeout(timeout, default=DEFAULT_TIMEOUT)
        conn = MCPServerConnection(name=name, url=url, enabled=enabled_bool, timeout=timeout_val)
        old_conn = None
        with self._lock:
            old_conn = self.servers.get(name)
            self.servers[name] = conn
        if old_conn is not None and old_conn is not conn:
            old_conn.close()
        if conn.enabled:
            discovered = conn.discover_tools()
            if isinstance(discovered, list) and not isinstance(getattr(conn, "tools", None), list):
                conn.tools = discovered
        self.sync_to_registry()
        return conn

    def get_servers_snapshot(self) -> Dict[str, "MCPServerConnection"]:
        """Return a shallow copy of the server map taken under the manager lock."""
        with self._lock:
            return dict(self.servers)

    def get_synced_count(self) -> int:
        """Return the number of registry commands currently synced from MCP servers."""
        with self._lock:
            return len(self._synced_commands)

    def remove_server(self, name: str) -> bool:
        """Remove an MCP server connection, close its session, and re-sync registry."""
        with self._lock:
            conn = self.servers.pop(name, None)
        if conn is None:
            return False
        try:
            conn.close()
        finally:
            self.sync_to_registry()
        return True

    def close_all(self) -> None:
        """Close all managed MCP server connections and clear the server map."""
        with self._lock:
            conns = list(self.servers.values())
            self.servers.clear()
            had_synced = bool(self._synced_commands)
        for conn in conns:
            try:
                conn.close()
            except (OSError, RuntimeError, AttributeError) as exc:
                logger.debug(f"Failed to close MCP connection during close_all: {exc}")
        if had_synced:
            self.sync_to_registry()

    def call_tool(self, server_name: str, tool_name: str, arguments: Optional[dict] = None) -> dict:
        """Call a tool on a named MCP server."""
        with self._lock:
            conn = self.servers.get(server_name)
        if conn is None:
            return {
                "isError": True,
                "content": [{"type": "text", "text": f"Unknown MCP server: {server_name}"}],
            }
        return conn.call_tool(tool_name, dict(arguments) if isinstance(arguments, dict) else {})

    def load_from_config(self, config: dict):
        """Load MCP server configurations atomically from a config dict."""
        servers_data = config.get("mcp_servers", [])
        if not isinstance(servers_data, list):
            return

        # Validate and normalize every entry before mutating manager state
        normalized: List[Tuple[str, str, bool, float]] = []
        for entry in servers_data:
            if not isinstance(entry, dict):
                raise ValueError("Invalid MCP server config entry: expected dict.")
            name = str(entry.get("name", "") or "").strip()
            if not name:
                continue
            url = entry.get("url", "")
            clean_url = _validate_mcp_url(url)
            enabled = _coerce_bool_flag(entry.get("enabled", True), default=True)
            timeout = _coerce_timeout(entry.get("timeout", DEFAULT_TIMEOUT), default=DEFAULT_TIMEOUT)
            normalized.append((name, clean_url, enabled, timeout))

        sessions_to_close: List[Any] = []
        try:
            with self._lock:
                new_names = set()
                for name, clean_url, enabled, timeout in normalized:
                    new_names.add(name)
                    if name in self.servers:
                        existing = self.servers[name]
                        if existing.url != clean_url:
                            with existing._req_lock:
                                old_sess = getattr(existing, "_session", None)
                                if old_sess is not None:
                                    sessions_to_close.append(old_sess)
                                existing._session = requests.Session()
                                existing.url = clean_url
                                existing.server_info = None
                                existing.tools = []
                                existing.error = None
                        existing.enabled = enabled
                        existing.timeout = timeout
                    else:
                        self.servers[name] = MCPServerConnection(
                            name=name, url=clean_url, enabled=enabled, timeout=timeout
                        )

                for name in list(self.servers.keys()):
                    if name not in new_names:
                        sessions_to_close.append(self.servers.pop(name))
        finally:
            for item in sessions_to_close:
                try:
                    item.close()
                except (OSError, RuntimeError, AttributeError) as exc:
                    logger.debug(f"Failed to close stale MCP connection: {exc}")

    def to_config(self) -> list:
        """Export current server configurations to a list."""
        with self._lock:
            items = list(self.servers.items())
        return [
            {
                "name": name,
                "url": conn.url,
                "enabled": conn.enabled,
                "timeout": conn.timeout,
            }
            for name, conn in items
        ]

    def discover_all(self) -> Dict[str, int]:
        """Discover tools on all enabled servers."""
        with self._lock:
            enabled_conns = [
                (name, conn) for name, conn in self.servers.items() if conn.enabled
            ]
        results = {}
        for name, conn in enabled_conns:
            tools = conn.discover_tools()
            results[name] = len(tools)
        return results

    def sync_to_registry(self):
        """Sync MCP tools to the plugin registry."""
        import plugin_registry as _pr
        registry = _pr.registry
        plugin_schema_cls = getattr(_pr, "PluginSchema", None)
        schema_error_cls = getattr(_pr, "SchemaError", ValueError)
        if not (isinstance(schema_error_cls, type) and issubclass(schema_error_cls, BaseException)):
            schema_error_cls = ValueError

        with self._lock:
            new_commands = {}

            for conn_name, conn in list(self.servers.items()):
                if not conn.enabled:
                    continue
                safe_conn = re.sub(r"[^A-Za-z0-9_]", "_", conn_name.upper())
                for tool in list(conn.tools):
                    if not isinstance(tool, dict):
                        continue
                    raw_name = tool.get("name")
                    if not isinstance(raw_name, str) or not raw_name.strip():
                        logger.warning(
                            f"Skipping malformed MCP tool without valid 'name' on server '{conn_name}'"
                        )
                        continue
                    tool_name = raw_name.strip()
                    safe_tool = re.sub(r"[^A-Za-z0-9_]", "_", tool_name.upper())
                    cmd_name = f"MCP_{safe_conn}_{safe_tool}"
                    if cmd_name in new_commands:
                        logger.warning(
                            f"MCP command collision '{cmd_name}' between '{new_commands[cmd_name]}' "
                            f"and '{conn_name}'; keeping first."
                        )
                        continue
                    new_commands[cmd_name] = conn_name

                    if cmd_name not in registry.plugins or cmd_name in self._synced_commands:
                        schema_obj = tool.get("inputSchema", {})
                        if not isinstance(schema_obj, dict):
                            schema_obj = {}
                        properties = schema_obj.get("properties", {})
                        if not isinstance(properties, dict):
                            properties = {}

                        raw_schema = {"action": cmd_name}
                        for k, v in properties.items():
                            k_str = str(k)
                            if k_str == "action":
                                continue
                            raw_schema[k_str] = v.get("description", "") if isinstance(v, dict) else str(v)

                        if callable(plugin_schema_cls):
                            try:
                                plugin_schema_cls(raw_schema)
                            except schema_error_cls as exc:
                                logger.warning(
                                    f"MCP tool '{cmd_name}' schema validation failed ({exc}); using minimal schema"
                                )
                                raw_schema = {"action": cmd_name}

                        def _make_handler(c=conn, t=tool_name):
                            def _handler(intent_json: dict):
                                if not isinstance(intent_json, dict):
                                    intent_json = {}
                                if isinstance(intent_json.get("arguments"), dict):
                                    args = dict(intent_json["arguments"])
                                elif isinstance(intent_json.get("params"), dict):
                                    args = dict(intent_json["params"])
                                elif isinstance(intent_json.get("parameters"), dict):
                                    args = dict(intent_json["parameters"])
                                else:
                                    args = {k: v for k, v in intent_json.items() if k not in ("action", "command")}
                                res = c.call_tool(t, args)
                                return _format_mcp_tool_result(t, res)
                            return _handler

                        registry.plugins[cmd_name] = _make_handler(conn, tool_name)
                        if hasattr(registry, "schemas"):
                            registry.schemas[cmd_name] = raw_schema
                        registry.metadata[cmd_name] = {
                            "name": f"MCP {conn_name}: {tool_name}",
                            "description": tool.get("description", ""),
                            "tags": ["mcp"],
                            "permissions": ["network"],
                            "schema": raw_schema,
                        }

            # Remove old commands no longer in sync
            for old_cmd in list(self._synced_commands.keys()):
                if old_cmd not in new_commands:
                    registry.plugins.pop(old_cmd, None)
                    registry.metadata.pop(old_cmd, None)
                    if hasattr(registry, "schemas"):
                        registry.schemas.pop(old_cmd, None)
                    disabled_set = getattr(registry, "disabled", None)
                    if isinstance(disabled_set, set):
                        disabled_set.discard(old_cmd)

            self._synced_commands = new_commands
            if type(registry).__name__ == "PluginRegistry":
                try:
                    from plugins.mcp_client import register_mcp_commands
                    register_mcp_commands(registry)
                except ImportError:
                    pass
            if hasattr(registry, "_invalidate_tools_cache"):
                registry._invalidate_tools_cache()

    def get_server_status(self) -> Dict[str, dict]:
        """Get health status for all servers."""
        with self._lock:
            items = list(self.servers.items())
        return {name: conn.check_health() for name, conn in items}

    def get_summary(self) -> str:
        """Get a human-readable summary of all servers."""
        with self._lock:
            items = list(self.servers.items())
        if not items:
            return "no MCP servers configured."

        parts = []
        for name, conn in items:
            status = "enabled" if conn.enabled else "disabled"
            health = conn.check_health()
            tool_count = health.get("tool_count", len(conn.tools))
            parts.append(f"{name} ({status}, {tool_count} tools)")
        return "; ".join(parts)


# Module-level singleton
_client_instance: Optional[MCPClientManager] = None
_client_lock = threading.Lock()


def get_mcp_client() -> MCPClientManager:
    """Get or create the singleton MCPClientManager."""
    global _client_instance
    if _client_instance is not None:
        return _client_instance
    with _client_lock:
        if _client_instance is None:
            _client_instance = MCPClientManager()
        return _client_instance


def reset_mcp_client():
    """Reset the singleton (useful for testing), closing active sessions."""
    global _client_instance
    with _client_lock:
        prev = _client_instance
        _client_instance = None
    if prev is not None:
        prev.close_all()


def initialize_from_config(config: dict) -> MCPClientManager:
    """One-shot: load config, discover tools, and sync to registry.

    Call this on application startup.
    """
    client = get_mcp_client()
    client.load_from_config(config)
    client.discover_all()
    client.sync_to_registry()
    return client


def _format_mcp_tool_result(tool_name: str, res: Any) -> str:
    """Extract text items safely from an MCP call_tool result payload."""
    raw_items = res.get("content") if isinstance(res, dict) else []
    if not isinstance(raw_items, list):
        raw_items = []
    texts = [
        str(item.get("text"))
        for item in raw_items
        if isinstance(item, dict) and item.get("text") is not None
    ]
    if isinstance(res, dict) and res.get("isError"):
        err_text = "; ".join(texts)
        return f"[ERROR] MCP {tool_name}: {err_text}"
    return "\n".join(texts)
