"""
mcp_server.py — MCP (Model Context Protocol) server for KokertechAI plugins.

Sprint 5.1: Exposes all 24 plugins as MCP tools via HTTP (REST) and stdio transports.
Supports tools/list and tools/call JSON-RPC methods.

CLI Usage
----------
Run as a standalone MCP server:

    python mcp_server.py --http                       # HTTP mode on 127.0.0.1:9100 (default)
    python mcp_server.py --http --port 8080            # Custom port
    python mcp_server.py --http --host 0.0.0.0         # Bind to all interfaces
    python mcp_server.py --http --host 0.0.0.0 --port 8080  # Full custom
    python mcp_server.py --help                         # Show this help and exit
    python mcp_server.py                               # stdio mode (default, reads JSON-RPC from stdin)

Keyboard shortcuts:
    Ctrl+C  — graceful shutdown (closes socket, releases port)
    kill <pid>     — Unix: same graceful shutdown path (SIGTERM handler)
    kill -HUP <pid> — Unix: same graceful shutdown path (SIGHUP handler)
"""

import hmac
import json
import sys
import threading
import time
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
from urllib.parse import urlparse

from config import CONFIG, __version__
from logging_config import get_logger
from plugin_registry import registry, result_indicates_failure


logger = get_logger(name="MCPServer")

try:
    from mcp_client import MCP_PROTOCOL_VERSION
except ImportError:
    MCP_PROTOCOL_VERSION = "2024-11-05"

# Module-level state for HTTP server lifecycle
_http_server = None
_http_server_thread = None
_http_server_running = False

_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
_MAX_CONTENT_LENGTH = 10 * 1024 * 1024  # 10 MB cap


def _plugin_to_mcp_tool(cmd, meta):
    """Convert a plugin to MCP tool format."""
    schema = meta.get("schema", {})
    properties = {}
    for k, v in schema.items():
        if k == "action":
            continue
        desc = str(v).replace("<", "&lt;").replace(">", "&gt;")
        properties[k] = {"type": "string", "description": desc}
    return {
        "name": cmd,
        "description": meta.get("description", ""),
        "inputSchema": {
            "type": "object",
            "properties": properties,
        },
    }


def handle_list_tools():
    """Return all enabled plugins as MCP tools."""
    tools = []
    for cmd in registry.plugins:
        if registry.is_enabled(cmd):
            meta = registry.metadata.get(cmd, {})
            tools.append(_plugin_to_mcp_tool(cmd, meta))
    return {"tools": tools}


def handle_call_tool(name, arguments):
    """Execute a plugin and return MCP-formatted result."""
    if name not in registry.plugins:
        return {"isError": True, "content": [{"type": "text", "text": f"Unknown tool: {name}"}]}
    if not registry.is_enabled(name):
        return {"isError": True, "content": [{"type": "text", "text": f"Tool disabled: {name}"}]}
    try:
        args = dict(arguments) if isinstance(arguments, dict) else {}
        intent = {**args, "action": name}
        result = registry.execute_command(intent)
        res_str = str(result)
        # In-band refusals (❌ security exceptions, [BLOCKED] policy denials)
        # must be isError too: an MCP client that sees them as success reports
        # a blocked delete as a completed one.
        if result_indicates_failure(res_str):
            return {"isError": True, "content": [{"type": "text", "text": res_str}]}
        return {"content": [{"type": "text", "text": res_str}]}
    except (OSError, ValueError, RuntimeError, TypeError, KeyError) as e:
        return {"isError": True, "content": [{"type": "text", "text": str(e)}]}


def handle_jsonrpc(request_body):
    """Handle a JSON-RPC request, return JSON-RPC response."""
    try:
        req = json.loads(request_body)
    except (json.JSONDecodeError, ValueError, TypeError):
        return json.dumps({"jsonrpc": "2.0", "error": {"code": -32700, "message": "Parse error"}, "id": None})

    if not isinstance(req, dict):
        return json.dumps({"jsonrpc": "2.0", "error": {"code": -32600, "message": "Invalid Request"}, "id": None})

    method = req.get("method", "")
    req_id = req.get("id")

    # Notifications (no id) return None per JSON-RPC spec
    if req_id is None:
        return None

    if method == "initialize":
        return json.dumps({
            "jsonrpc": "2.0",
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {
                    "name": "kokertech-mcp",
                    "version": str(__version__),
                },
            },
            "id": req_id,
        })

    if method == "tools/list":
        try:
            result = handle_list_tools()
            return json.dumps({"jsonrpc": "2.0", "result": result, "id": req_id})
        except Exception as e:  # noqa: BLE001 — JSON-RPC tools/list boundary returns error object
            logger.warning(f"JSON-RPC tools/list failed: {e}")
            return json.dumps({"jsonrpc": "2.0", "error": {"code": -32603, "message": str(e)}, "id": req_id})

    if method == "tools/call":
        try:
            params = req.get("params")
            if not isinstance(params, dict):
                return json.dumps({
                    "jsonrpc": "2.0",
                    "error": {"code": -32602, "message": "Invalid params: expected JSON object"},
                    "id": req_id,
                })
            tool_name = params.get("name", "")
            arguments = params.get("arguments", {})
            if not isinstance(tool_name, str) or not isinstance(arguments, dict):
                return json.dumps({
                    "jsonrpc": "2.0",
                    "error": {"code": -32602, "message": "Invalid params: 'name' must be string and 'arguments' must be object"},
                    "id": req_id,
                })
            result = handle_call_tool(tool_name, arguments)
            return json.dumps({"jsonrpc": "2.0", "result": result, "id": req_id})
        except Exception as e:  # noqa: BLE001 — JSON-RPC tools/call boundary returns error object
            logger.warning(f"JSON-RPC tools/call failed: {e}")
            return json.dumps({"jsonrpc": "2.0", "error": {"code": -32603, "message": str(e)}, "id": req_id})

    return json.dumps({"jsonrpc": "2.0", "error": {"code": -32601, "message": "Method not found"}, "id": req_id})


class _MCPHandler(BaseHTTPRequestHandler):
    """HTTP request handler that dispatches JSON-RPC requests with DNS-rebinding & Origin defense."""

    def _authenticate(self):
        """Validate Host, Origin, and mcp_api_key before processing requests.

        Returns (allowed: bool, status_code: int, message: str).
        """
        expected_key = str(CONFIG.get("mcp_api_key", "") or "").strip() if isinstance(CONFIG, dict) else ""
        require_key = bool(CONFIG.get("mcp_require_api_key", False)) if isinstance(CONFIG, dict) else False
        bound_addr = getattr(getattr(self, "server", None), "server_address", ("127.0.0.1", 0))
        bound_host = str(bound_addr[0]).strip().lower() if isinstance(bound_addr, tuple) and bound_addr else "127.0.0.1"

        raw_host = (self.headers.get("Host") or "").strip().lower()
        if not raw_host:
            logger.warning("MCP HTTP request rejected: missing Host header")
            return False, 403, "Forbidden: missing Host header"
        if raw_host.startswith("["):
            if "]" not in raw_host:
                logger.warning(f"MCP HTTP request rejected: malformed IPv6 Host header '{raw_host}'")
                return False, 403, "Forbidden: untrusted Host header"
            host_only = raw_host.split("]")[0] + "]"
        elif raw_host.count(":") > 1:
            host_only = f"[{raw_host}]"
        else:
            host_only = raw_host.split(":")[0]

        if not host_only.strip("[]"):
            logger.warning(f"MCP HTTP request rejected: empty host in Host header '{raw_host}'")
            return False, 403, "Forbidden: untrusted Host header"

        wildcard_hosts = ("0.0.0.0", "::", "[::]")  # noqa: S104
        lan_key_mode = bool(expected_key) and bound_host not in _LOOPBACK_HOSTS
        allowed_hosts = set(_LOOPBACK_HOSTS)
        if lan_key_mode and bound_host not in wildcard_hosts:
            allowed_hosts.add(bound_host)
        if host_only not in allowed_hosts and not (lan_key_mode and bound_host in wildcard_hosts):
            logger.warning(f"MCP HTTP request rejected: untrusted Host header '{raw_host}'")
            return False, 403, "Forbidden: untrusted Host header"

        raw_origin = (self.headers.get("Origin") or "").strip().lower()
        if raw_origin:
            if raw_origin == "null":
                logger.warning("MCP HTTP request rejected: null Origin header")
                return False, 403, "Forbidden: cross-origin request rejected"
            parsed = urlparse(raw_origin)
            origin_host = (parsed.hostname or "").lower()
            if parsed.scheme not in ("http", "https") or not origin_host:
                logger.warning(f"MCP HTTP request rejected: invalid Origin header '{raw_origin}'")
                return False, 403, "Forbidden: cross-origin request rejected"
            if origin_host not in allowed_hosts and not (lan_key_mode and origin_host == host_only.strip("[]")):
                logger.warning(f"MCP HTTP request rejected: cross-origin '{raw_origin}'")
                return False, 403, "Forbidden: cross-origin request rejected"

        if not expected_key and (require_key or bound_host not in _LOOPBACK_HOSTS):
            return False, 401, "Unauthorized: mcp_api_key is required for MCP HTTP access"
        if expected_key:
            auth_header = (self.headers.get("Authorization") or "").strip()
            token = ""
            if auth_header.lower().startswith("bearer "):
                token = auth_header[7:].strip()
            else:
                token = (self.headers.get("X-API-Key") or "").strip()
            if not token or not hmac.compare_digest(token, expected_key):
                return False, 401, "Unauthorized: invalid or missing API key"

        return True, 200, "OK"

    def do_POST(self):
        allowed, status_code, reason = self._authenticate()
        if not allowed:
            self.send_response(status_code)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            err = json.dumps({"jsonrpc": "2.0", "error": {"code": -32001, "message": reason}, "id": None})
            self.wfile.write(err.encode("utf-8"))
            return

        try:
            content_length = int(self.headers.get("Content-Length", 0))
        except (ValueError, TypeError):
            content_length = 0
        if content_length < 0 or content_length > _MAX_CONTENT_LENGTH:
            self.send_response(413)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            err = json.dumps({"jsonrpc": "2.0", "error": {"code": -32600, "message": "Payload too large"}, "id": None})
            self.wfile.write(err.encode("utf-8"))
            return

        body = self.rfile.read(content_length).decode("utf-8", errors="replace")
        response = handle_jsonrpc(body)
        if response is None:
            self.send_response(204)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(response.encode("utf-8"))

    def log_message(self, format, *args):
        pass  # Suppress HTTP server log output


_MCPHTTPHandler = _MCPHandler


class _ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """HTTP server with threading support for concurrent requests."""
    allow_reuse_address = True


def start_http_server(host="127.0.0.1", port=9100):
    """Start MCP server in HTTP mode on a background thread.

    Stores server reference for graceful shutdown via stop_http_server().
    Returns (server, thread).
    """
    global _http_server, _http_server_thread, _http_server_running

    # If already running, return existing server
    if _http_server is not None and _http_server_running:
        return _http_server, _http_server_thread

    norm_host = str(host or "").strip().lower()
    expected_key = str(CONFIG.get("mcp_api_key", "") or "").strip() if isinstance(CONFIG, dict) else ""
    if norm_host not in _LOOPBACK_HOSTS and not expected_key:
        raise ValueError(
            "Refusing to bind MCP HTTP server to non-loopback address without 'mcp_api_key' configured."
        )

    server = _ThreadedHTTPServer((host, port), _MCPHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    _http_server = server
    _http_server_thread = thread
    _http_server_running = True

    return server, thread


def stop_http_server(timeout=5):
    """Gracefully shut down the MCP HTTP server.

    Calls server.shutdown() and waits for the thread to finish.
    """
    global _http_server, _http_server_thread, _http_server_running

    if _http_server is None:
        return

    try:
        _http_server.shutdown()
        _http_server.server_close()
    except Exception:  # noqa: BLE001, S110 — HTTP server shutdown cleanup
        pass

    if _http_server_thread is not None and _http_server_thread.is_alive():
        _http_server_thread.join(timeout=timeout)

    _http_server = None
    _http_server_thread = None
    _http_server_running = False


def start_stdio_server():
    """Run MCP server in stdio mode (blocking). Reads JSON-RPC from stdin, writes to stdout."""
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        response = handle_jsonrpc(line)
        if response is not None:
            sys.stdout.write(response + "\n")
            sys.stdout.flush()


def _handle_sigterm(signum, frame):
    """Convert SIGTERM (Unix kill) into a KeyboardInterrupt for graceful shutdown."""
    raise KeyboardInterrupt()


def _handle_sighup(signum, frame):
    """Convert SIGHUP (Unix terminal disconnect / reload) into a KeyboardInterrupt."""
    raise KeyboardInterrupt()


def _parse_args(argv):
    """Parse CLI arguments for standalone MCP server invocation.

    Returns a dict with keys:
        http: bool — run in HTTP mode
        host: str — bind address (default 127.0.0.1)
        port: int — HTTP port (default 9100)
    """
    result = {"http": False, "host": "127.0.0.1", "port": 9100}
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--http":
            result["http"] = True
        elif arg == "--host":
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                result["host"] = argv[i + 1]
                i += 1
            # else keep default
        elif arg == "--port":
            if i + 1 < len(argv) and not argv[i + 1].startswith("--"):
                try:
                    result["port"] = int(argv[i + 1])
                except (ValueError, TypeError):
                    pass  # Keep default on invalid port
                i += 1
            # else keep default
        elif arg == "--help":
            _print_usage()
        i += 1
    return result


def _print_usage():
    """Print usage information and exit."""
    print(__doc__)
    sys.exit(0)


if __name__ == "__main__":
    opts = _parse_args(sys.argv[1:])
    if opts["http"]:
        start_http_server(host=opts["host"], port=opts["port"])
        print(f"MCP HTTP Server running on http://{opts['host']}:{opts['port']}/")
        try:
            while _http_server_running:
                time.sleep(0.5)
        except KeyboardInterrupt:
            stop_http_server()
    else:
        start_stdio_server()
