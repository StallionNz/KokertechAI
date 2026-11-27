"""
Tests for mcp_client.py -- MCPClientManager + MCPServerConnection.
"""
import json
import threading
import unittest
from unittest.mock import patch, MagicMock

from mcp_client import (
    MCPServerConnection, MCPClientManager,
    get_mcp_client, reset_mcp_client, initialize_from_config,
    DEFAULT_TIMEOUT,
)


class TestMCPServerConnectionInit(unittest.TestCase):
    def test_defaults(self):
        conn = MCPServerConnection(name="Test", url="http://localhost:9100")
        self.assertEqual(conn.name, "Test")
        self.assertTrue(conn.enabled)
        self.assertEqual(conn.timeout, DEFAULT_TIMEOUT)
        self.assertEqual(conn.tools, [])
    def test_custom_params(self):
        conn = MCPServerConnection(name="X", url="http://127.0.0.1:3000/", enabled=False, timeout=5)
        self.assertFalse(conn.enabled)
        self.assertEqual(conn.url, "http://127.0.0.1:3000")
    def test_repr(self):
        conn = MCPServerConnection(name="A", url="http://127.0.0.1:9101")
        self.assertIn("A", repr(conn))

    def test_rejects_unsupported_url_schemes(self):
        with self.assertRaises(ValueError):
            MCPServerConnection(name="Bad1", url="file:///etc/passwd")
        with self.assertRaises(ValueError):
            MCPServerConnection(name="Bad2", url="ftp://example.com/mcp")
        with self.assertRaises(ValueError):
            MCPServerConnection(name="Bad3", url="javascript:alert(1)")

    def test_rejects_ssrf_and_unspecified_hosts(self):
        blocked_urls = [
            "http://169.254.169.254/latest/meta-data/",
            "http://169.254.10.20:8080/mcp",
            "http://[fe80::1]/mcp",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://100.100.100.200/latest/meta-data/",
            "http://0.0.0.0:8080/mcp",
            "http://[::]:8080/mcp",
        ]
        for bad_url in blocked_urls:
            with self.subTest(url=bad_url):
                with self.assertRaises(ValueError):
                    MCPServerConnection(name="Blocked", url=bad_url)

    def test_allows_local_loopback_servers(self):
        for ok_url in [
            "http://127.0.0.1:8080/mcp",
            "http://localhost:9100/mcp",
            "http://[::1]:8080/mcp",
        ]:
            with self.subTest(url=ok_url):
                conn = MCPServerConnection(name="Local", url=ok_url)
                self.assertEqual(conn.url, ok_url)

class TestMCPServerConnectionSendRequest(unittest.TestCase):
    def _conn(self):
        return MCPServerConnection(name="T", url="http://127.0.0.1:9101")

    @patch("requests.Session.post")
    def test_success(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
        mock_resp.raise_for_status = MagicMock()
        mock_post.return_value = mock_resp
        result = self._conn()._send_request("initialize", {"foo": "bar"})
        self.assertEqual(result, {"ok": True})
        mock_post.assert_called_once()

    @patch("requests.Session.post")
    def test_jsonrpc_error(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 200
        mock_resp.json.return_value = {"jsonrpc": "2.0", "id": 1, "error": {"code": -32600, "message": "Bad"}}
        mock_resp.raise_for_status = MagicMock()
        mock_post.return_value = mock_resp
        with self.assertRaises(RuntimeError) as ctx:
            self._conn()._send_request("test")
        self.assertIn("-32600", str(ctx.exception))

    @patch("requests.Session.post")
    def test_timeout(self, mock_post):
        import requests as real_requests
        mock_post.side_effect = real_requests.Timeout("timed out")
        with self.assertRaises(TimeoutError):
            self._conn()._send_request("test")

    @patch("requests.Session.post")
    def test_connection_error(self, mock_post):
        import requests as real_requests
        mock_post.side_effect = real_requests.ConnectionError("refused")
        with self.assertRaises(ConnectionError):
            self._conn()._send_request("test")

    @patch("requests.Session.post")
    def test_monotonic_request_ids_and_no_redirects(self, mock_post):
        mock_resp1 = MagicMock(status_code=200)
        mock_resp1.json.return_value = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
        mock_resp1.raise_for_status = MagicMock()
        mock_resp2 = MagicMock(status_code=200)
        mock_resp2.json.return_value = {"jsonrpc": "2.0", "id": 2, "result": {"ok": True}}
        mock_resp2.raise_for_status = MagicMock()
        mock_post.side_effect = [mock_resp1, mock_resp2]

        conn = self._conn()
        conn._send_request("initialize")
        conn._send_request("tools/list")

        self.assertEqual(mock_post.call_count, 2)
        first_call = mock_post.call_args_list[0]
        second_call = mock_post.call_args_list[1]
        self.assertFalse(first_call.kwargs.get("allow_redirects", True))
        self.assertEqual(first_call.kwargs["json"]["id"], 1)
        self.assertEqual(second_call.kwargs["json"]["id"], 2)

    @patch("requests.Session.post")
    def test_rejects_3xx_redirect_response(self, mock_post):
        mock_resp = MagicMock()
        mock_resp.status_code = 302
        mock_post.return_value = mock_resp

        with self.assertRaises(RuntimeError) as ctx:
            self._conn()._send_request("tools/list")
        self.assertIn("redirect", str(ctx.exception).lower())

    @patch("requests.Session.post")
    def test_rejects_non_dict_json_and_id_mismatch(self, mock_post):
        mock_resp = MagicMock(status_code=200)
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = [1, 2, 3]
        mock_post.return_value = mock_resp
        with self.assertRaises(RuntimeError):
            self._conn()._send_request("ping")

        mock_resp.json.return_value = {"jsonrpc": "2.0", "id": 99999, "result": {"ok": True}}
        with self.assertRaises(RuntimeError) as ctx:
            self._conn()._send_request("ping")
        self.assertIn("mismatch", str(ctx.exception).lower())

    @patch("requests.Session.post")
    def test_timeout_zero_honored_explicitly(self, mock_post):
        mock_resp = MagicMock(status_code=200)
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {"jsonrpc": "2.0", "id": 1, "result": {"ok": True}}
        mock_post.return_value = mock_resp
        self._conn()._send_request("ping", timeout=0)
        self.assertEqual(mock_post.call_args.kwargs["timeout"], 0)

    def test_session_initialized_and_close(self):
        conn = self._conn()
        self.assertIsNotNone(conn._session)
        with patch.object(conn._session, "close") as mock_close:
            conn.close()
            mock_close.assert_called_once()

    def test_real_loopback_http_server_roundtrip(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer

        class _Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                req = json.loads(self.rfile.read(length).decode("utf-8"))
                method = req.get("method")
                if method == "initialize":
                    result = {"serverInfo": {"name": "loopback-mcp", "version": "1.0"}}
                elif method == "tools/list":
                    result = {"tools": [{"name": "echo", "description": "Echo", "inputSchema": {"properties": {"q": {"description": "text"}}}}]}
                else:
                    result = {"content": [{"type": "text", "text": f"echo:{req.get('params', {}).get('arguments', {}).get('q', '')}"}]}
                body = json.dumps({"jsonrpc": "2.0", "id": req["id"], "result": result}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format, *args):
                pass

        srv = HTTPServer(("127.0.0.1", 0), _Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        conn = MCPServerConnection(name="Loop", url=f"http://127.0.0.1:{srv.server_port}/mcp")
        try:
            tools = conn.discover_tools()
            self.assertEqual(len(tools), 1)
            res = conn.call_tool("echo", {"q": "hi"})
            self.assertEqual(res["content"][0]["text"], "echo:hi")
        finally:
            conn.close()
            srv.shutdown()
            srv.server_close()
            t.join(timeout=2)

class TestMCPServerConnectionLifecycle(unittest.TestCase):
    def _mock_conn(self):
        return MCPServerConnection(name="S", url="http://127.0.0.1:9102")

    @patch.object(MCPServerConnection, "_send_request")
    def test_initialize_success(self, mock_req):
        mock_req.return_value = {"serverInfo": {"name": "srv", "version": "1.0"}}
        conn = self._mock_conn()
        self.assertTrue(conn.initialize())
        self.assertEqual(conn.server_info["name"], "srv")

    def test_initialize_disabled(self):
        conn = self._mock_conn()
        conn.enabled = False
        self.assertFalse(conn.initialize())

    @patch.object(MCPServerConnection, "_send_request")
    def test_initialize_failure(self, mock_req):
        mock_req.side_effect = ConnectionError("nope")
        conn = self._mock_conn()
        self.assertFalse(conn.initialize())
        self.assertIn("nope", conn.error)

    @patch.object(MCPServerConnection, "_send_request")
    def test_discover_tools(self, mock_req):
        mock_req.return_value = {"tools": [{"name": "t1", "description": "d"}]}
        conn = self._mock_conn()
        conn.server_info = {"name": "x"}
        tools = conn.discover_tools()
        self.assertEqual(len(tools), 1)
        self.assertEqual(tools[0]["name"], "t1")

    def test_discover_tools_disabled(self):
        conn = self._mock_conn()
        conn.enabled = False
        self.assertEqual(conn.discover_tools(), [])

    @patch.object(MCPServerConnection, "_send_request")
    def test_call_tool_success(self, mock_req):
        mock_req.return_value = {"content": [{"type": "text", "text": "result"}]}
        result = self._mock_conn().call_tool("my_tool", {"arg1": "val"})
        self.assertFalse(result.get("isError"))
        self.assertEqual(result["content"][0]["text"], "result")

    def test_call_tool_disabled(self):
        conn = self._mock_conn()
        conn.enabled = False
        result = conn.call_tool("t", {})
        self.assertTrue(result["isError"])

    @patch.object(MCPServerConnection, "_send_request")
    def test_call_tool_error(self, mock_req):
        mock_req.side_effect = RuntimeError("fail")
        result = self._mock_conn().call_tool("t", {})
        self.assertTrue(result["isError"])
        self.assertIn("fail", result["content"][0]["text"])

    @patch.object(MCPServerConnection, "_send_request")
    def test_call_tool_wraps_no_content(self, mock_req):
        mock_req.return_value = {"data": "raw"}
        result = self._mock_conn().call_tool("t", {})
        self.assertIn("content", result)

    @patch.object(MCPServerConnection, "_send_request")
    def test_check_health_ok(self, mock_req):
        mock_req.return_value = {"tools": [{"name": "a"}, {"name": "b"}]}
        health = self._mock_conn().check_health()
        self.assertTrue(health["ok"])
        self.assertEqual(health["tool_count"], 2)

    def test_check_health_disabled(self):
        conn = self._mock_conn()
        conn.enabled = False
        self.assertFalse(conn.check_health()["ok"])

    @patch.object(MCPServerConnection, "_send_request")
    def test_check_health_offline(self, mock_req):
        mock_req.side_effect = ConnectionError("down")
        health = self._mock_conn().check_health()
        self.assertFalse(health["ok"])
        self.assertIn("down", health["error"])

    @patch.object(MCPServerConnection, "_send_request")
    def test_discover_tools_auto_init(self, mock_req):
        call_count = [0]
        def _se(method, params=None, timeout=None):
            call_count[0] += 1
            if method == "initialize":
                return {"serverInfo": {"name": "x"}}
            elif method == "tools/list":
                return {"tools": [{"name": "t1"}]}
            return {}
        mock_req.side_effect = _se
        tools = self._mock_conn().discover_tools()
        self.assertEqual(len(tools), 1)
        self.assertEqual(call_count[0], 2)

class TestMCPClientManager(unittest.TestCase):
    def setUp(self):
        reset_mcp_client()

    def test_load_from_config(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [
            {"name": "A", "url": "http://127.0.0.1:9101", "enabled": True, "timeout": 10},
            {"name": "B", "url": "http://127.0.0.1:9102", "enabled": False},
        ]})
        self.assertEqual(len(mgr.servers), 2)
        self.assertEqual(mgr.servers["A"].timeout, 10)
        self.assertFalse(mgr.servers["B"].enabled)

    def test_load_empty(self):
        mgr = MCPClientManager()
        mgr.load_from_config({})
        self.assertEqual(len(mgr.servers), 0)

    def test_load_non_list(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": "bad"})
        self.assertEqual(len(mgr.servers), 0)

    def test_load_removes_old(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [{"name": "A", "url": "http://127.0.0.1:9101"}]})
        self.assertIn("A", mgr.servers)
        mgr.load_from_config({"mcp_servers": []})
        self.assertNotIn("A", mgr.servers)

    def test_load_updates_existing(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [{"name": "A", "url": "http://127.0.0.1:9101", "timeout": 5}]})
        mgr.load_from_config({"mcp_servers": [{"name": "A", "url": "http://127.0.0.1:9102", "timeout": 20}]})
        self.assertEqual(mgr.servers["A"].url, "http://127.0.0.1:9102")

    def test_to_config(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [{"name": "A", "url": "http://127.0.0.1:9101", "enabled": True, "timeout": 15}]})
        cfg = mgr.to_config()
        self.assertEqual(len(cfg), 1)

    def test_discover_all(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [
            {"name": "A", "url": "http://127.0.0.1:9101"},
            {"name": "B", "url": "http://127.0.0.1:9102", "enabled": False},
        ]})
        with patch.object(MCPServerConnection, "discover_tools", return_value=[{"name": "t1"}]):
            results = mgr.discover_all()
        self.assertEqual(results["A"], 1)
        self.assertNotIn("B", results)

    def test_sync_to_registry(self):
        mock_reg = MagicMock()
        mock_reg.plugins = {}
        mock_reg.disabled = set()
        mock_reg.metadata = {}
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [{"name": "Test", "url": "http://127.0.0.1:9101"}]})
        mgr.servers["Test"].tools = [{
            "name": "my_tool", "description": "A tool",
            "inputSchema": {"properties": {"q": {"type": "string", "description": "query"}}},
        }]
        with patch.dict("sys.modules", {"plugin_registry": MagicMock(registry=mock_reg)}):
            mgr.sync_to_registry()
        self.assertIn("MCP_TEST_MY_TOOL", mock_reg.plugins)
        self.assertEqual(len(mgr._synced_commands), 1)
        handler = mock_reg.plugins["MCP_TEST_MY_TOOL"]
        self.assertTrue(callable(handler))
        with patch.object(mgr.servers["Test"], "call_tool", return_value={"content": [{"type": "text", "text": "result"}]}) as mock_call:
            res = handler({"action": "MCP_TEST_MY_TOOL", "q": "search"})
            self.assertEqual(res, "result")
            mock_call.assert_called_once_with("my_tool", {"q": "search"})

    def test_sync_rebinds_handler_on_server_replacement(self):
        mgr = MCPClientManager()
        old_conn = MCPServerConnection(name="Test", url="http://127.0.0.1:9101")
        old_conn.tools = [{"name": "my_tool", "description": "old desc", "inputSchema": {"properties": {}}}]
        mgr.servers["Test"] = old_conn

        mock_reg = MagicMock()
        mock_reg.plugins = {}
        mock_reg.metadata = {}

        with patch.dict("sys.modules", {"plugin_registry": MagicMock(registry=mock_reg)}):
            mgr.sync_to_registry()

            new_conn = MCPServerConnection(name="Test", url="http://127.0.0.1:9102")
            new_conn.tools = [{"name": "my_tool", "description": "new desc", "inputSchema": {"properties": {}}}]
            mgr.servers["Test"] = new_conn
            mgr.sync_to_registry()

        handler = mock_reg.plugins["MCP_TEST_MY_TOOL"]
        with patch.object(old_conn, "call_tool", return_value={"content": [{"type": "text", "text": "old"}]}) as old_call, \
             patch.object(new_conn, "call_tool", return_value={"content": [{"type": "text", "text": "new"}]}) as new_call:
            res = handler({"action": "MCP_TEST_MY_TOOL", "q": "x"})
            self.assertEqual(res, "new")
            old_call.assert_not_called()
            new_call.assert_called_once_with("my_tool", {"q": "x"})
            self.assertEqual(mock_reg.metadata["MCP_TEST_MY_TOOL"]["description"], "new desc")

    def test_connect_server_replaces_and_syncs(self):
        mgr = MCPClientManager()
        old_conn = MCPServerConnection(name="Test", url="http://127.0.0.1:9101")
        mgr.servers["Test"] = old_conn

        mock_reg = MagicMock()
        mock_reg.plugins = {}
        mock_reg.metadata = {}

        def _fake_discover(self_conn):
            self_conn.tools = [{"name": "ping", "description": "p", "inputSchema": {}}]
            return self_conn.tools

        with patch.object(old_conn, "close") as mock_old_close, \
             patch.object(MCPServerConnection, "discover_tools", autospec=True, side_effect=_fake_discover), \
             patch.dict("sys.modules", {"plugin_registry": MagicMock(registry=mock_reg)}):
            conn = mgr.connect_server("Test", "http://127.0.0.1:9102", enabled=True)
            mock_old_close.assert_called_once()
            self.assertEqual(conn.url, "http://127.0.0.1:9102")
            self.assertIs(mgr.servers["Test"], conn)
            self.assertIn("MCP_TEST_PING", mock_reg.plugins)

    def test_sync_clears_old(self):
        mock_reg = MagicMock()
        mock_reg.plugins = {"OLD_CMD": MagicMock()}
        mock_reg.disabled = set()
        mock_reg.metadata = {}
        mgr = MCPClientManager()
        mgr._synced_commands = {"OLD_CMD": "Old"}
        mgr.servers = {}
        with patch.dict("sys.modules", {"plugin_registry": MagicMock(registry=mock_reg)}):
            mgr.sync_to_registry()
        self.assertNotIn("OLD_CMD", mock_reg.plugins)

    def test_get_server_status(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [{"name": "A", "url": "http://127.0.0.1:9101"}]})
        with patch.object(MCPServerConnection, "check_health",
                          return_value={"ok": True, "error": None, "tool_count": 3}):
            status = mgr.get_server_status()
        self.assertTrue(status["A"]["ok"])

    def test_get_summary_empty(self):
        self.assertIn("no MCP servers", MCPClientManager().get_summary())

    def test_get_summary_with_servers(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [{"name": "A", "url": "http://127.0.0.1:9101"}]})
        with patch.object(MCPServerConnection, "check_health",
                          return_value={"ok": True, "error": None, "tool_count": 5}):
            s = mgr.get_summary()
        self.assertIn("A", s)
        self.assertIn("5 tools", s)

class TestMCPSingleton(unittest.TestCase):
    def setUp(self):
        reset_mcp_client()
    def tearDown(self):
        reset_mcp_client()

    def test_singleton(self):
        self.assertIs(get_mcp_client(), get_mcp_client())

    def test_reset(self):
        a = get_mcp_client()
        reset_mcp_client()
        self.assertIsNot(a, get_mcp_client())

    def test_initialize_from_config(self):
        with patch.object(MCPClientManager, "discover_all", return_value={}), \
             patch.object(MCPClientManager, "sync_to_registry"):
            client = initialize_from_config({"mcp_servers": [{"name": "X", "url": "http://127.0.0.1:9101"}]})
        self.assertIn("X", client.servers)

class TestMCPThreadSafety(unittest.TestCase):
    def test_concurrent_discover(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [
            {"name": f"S{i}", "url": f"http://127.0.0.1:{9110 + i}"} for i in range(5)
        ]})
        with patch.object(MCPServerConnection, "discover_tools", return_value=[{"name": "t"}]):
            errors = []
            def _d():
                try:
                    mgr.discover_all()
                except Exception as e:
                    errors.append(e)
            ts = [threading.Thread(target=_d) for _ in range(10)]
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            self.assertEqual(errors, [])

    def test_concurrent_load_discover_and_status(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [
            {"name": f"S{i}", "url": f"http://127.0.0.1:{9120 + i}"} for i in range(4)
        ]})
        errors = []
        mock_reg = MagicMock()
        mock_reg.plugins = {}
        mock_reg.metadata = {}

        def _mutator():
            try:
                for step in range(25):
                    mgr.load_from_config({"mcp_servers": [
                        {"name": f"S{j}", "url": f"http://127.0.0.1:{9200 + step * 10 + j}"}
                        for j in range((step % 4) + 1)
                    ]})
            except Exception as e:
                errors.append(e)

        def _reader():
            try:
                for _ in range(25):
                    mgr.to_config()
                    mgr.get_server_status()
                    mgr.get_summary()
                    with patch.dict("sys.modules", {"plugin_registry": MagicMock(registry=mock_reg)}):
                        mgr.sync_to_registry()
            except Exception as e:
                errors.append(e)

        with patch.object(MCPServerConnection, "discover_tools", return_value=[]), \
             patch.object(MCPServerConnection, "check_health", return_value={"status": "ok", "tool_count": 0}):
            threads = [threading.Thread(target=_mutator), threading.Thread(target=_reader)]
            threads.extend(threading.Thread(target=mgr.discover_all) for _ in range(3))
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual(errors, [])


class TestMCPHardeningRegressions(unittest.TestCase):
    """Regression guards for MCP SSRF, error redaction, atomicity, and registry sync."""

    def setUp(self):
        reset_mcp_client()

    def tearDown(self):
        reset_mcp_client()

    def test_validate_mcp_url_blocks_ssrf_variants_and_userinfo(self):
        from mcp_client import _validate_mcp_url
        bad_urls = [
            "http://[fd00:ec2::254]/latest/meta-data/",
            "http://[fd12:3456::1]/mcp",
            "http://0251.0376.0251.0376/latest/",
            "http://2852039166/latest/",
            "http://0x7f000001/mcp",
            "http://127.1/mcp",
            "http://user:secret@localhost:9100/mcp",
            "http://169.254.169.254.nip.io/latest/",
            "http://169-254-169-254.sslip.io/latest/",
            "http://metadata.google.internal.nip.io/computeMetadata/v1/",
            "http://10.0.0.5:8080/mcp",
            "http://192.168.1.1:8080/mcp",
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                with self.assertRaises(ValueError):
                    _validate_mcp_url(bad)

    def test_validate_mcp_url_blocks_dns_rebinding_resolution(self):
        from mcp_client import _validate_mcp_url
        with patch("mcp_client.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("169.254.169.254", 0))]):
            with self.assertRaises(ValueError):
                _validate_mcp_url("http://rebind.example.com/mcp")
        with patch("mcp_client.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 0))]):
            with self.assertRaises(ValueError):
                _validate_mcp_url("http://rebind-loopback.example.com/mcp")
        with patch("mcp_client.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 0))]):
            self.assertEqual(_validate_mcp_url("http://public.example.com/mcp/"), "http://public.example.com/mcp")

    def test_sanitize_error_redacts_ipv6_unc_posix_and_userinfo(self):
        from mcp_client import _sanitize_error
        raw = r"err [fe80::1]:9100 and fd00:ec2::254 \\fileserver\share\k /etc/passwd user:pass@secret.host C:\Users\Admin\secrets.db http://10.0.0.5:8080"
        out = _sanitize_error(raw)
        for leaked in ("fe80", "fd00:ec2", "fileserver", "share", "/etc/passwd", "pass", "secret.host", "Users", "10.0.0.5"):
            self.assertNotIn(leaked, out, f"Leaked {leaked!r} in {out!r}")

    @patch("requests.Session.post")
    def test_jsonrpc_error_and_exception_wrappers_sanitize(self, mock_post):
        mock_resp = MagicMock(status_code=200)
        mock_resp.raise_for_status = MagicMock()
        mock_resp.json.return_value = {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {"code": -32000, "message": r"Failed opening C:\Users\Admin\secrets.db on http://10.0.0.5:8080"},
        }
        mock_post.return_value = mock_resp
        conn = MCPServerConnection(name="S", url="http://localhost:9100")
        res = conn.call_tool("x", {})
        self.assertTrue(res["isError"])
        text = res["content"][0]["text"]
        self.assertNotIn("Users", text)
        self.assertNotIn("10.0.0.5", text)

        with patch.object(conn, "_send_request", side_effect=RuntimeError("boom /etc/shadow [fe80::1]:9100")):
            self.assertFalse(conn.initialize())
            self.assertNotIn("/etc/shadow", conn.error)
            self.assertNotIn("fe80", conn.error)
            health = conn.check_health()
            self.assertFalse(health["ok"])
            self.assertNotIn("/etc/shadow", health["error"])

    def test_load_from_config_atomic_coercion_and_session_reset(self):
        mgr = MCPClientManager()
        mgr.load_from_config({"mcp_servers": [{"name": "A", "url": "http://127.0.0.1:9101", "enabled": "true", "timeout": 10}]})
        old_conn = mgr.servers["A"]
        old_conn.tools = [{"name": "stale"}]
        old_sess = old_conn._session

        # Partial failure mid-list must NOT mutate existing servers
        with self.assertRaises(ValueError):
            mgr.load_from_config({
                "mcp_servers": [
                    {"name": "A", "url": "http://127.0.0.1:9102", "enabled": "false"},
                    {"name": "Evil", "url": "http://169.254.169.254/"},
                ]
            })
        self.assertEqual(mgr.servers["A"].url, "http://127.0.0.1:9101")
        self.assertTrue(mgr.servers["A"].enabled)
        self.assertEqual(mgr.servers["A"].tools, [{"name": "stale"}])

        # Valid URL change clears stale tools, closes old session, and coerces string "false"
        with patch.object(old_sess, "close") as mock_old_close:
            mgr.load_from_config({"mcp_servers": [{"name": "A", "url": "http://127.0.0.1:9102", "enabled": "false", "timeout": 20}]})
            mock_old_close.assert_called_once()
        self.assertFalse(mgr.servers["A"].enabled)
        self.assertEqual(mgr.servers["A"].tools, [])
        self.assertIsNot(mgr.servers["A"]._session, old_sess)

    def test_validate_mcp_url_blocks_single_label_dns_fail_closed_and_cgnat(self):
        from mcp_client import _validate_mcp_url

        # CGNAT 100.64.0.0/10 is non-global and must be blocked
        for bad_ip in ("http://100.64.0.1:8080/mcp", "http://100.100.100.200/latest/"):
            with self.subTest(url=bad_ip):
                with self.assertRaises(ValueError):
                    _validate_mcp_url(bad_ip)

        # Single-label non-localhost hosts must be resolved and fail closed on DNS error / empty result
        with patch("mcp_client.socket.getaddrinfo", side_effect=OSError("NXDOMAIN")):
            with self.assertRaises(ValueError):
                _validate_mcp_url("http://metadata/")
        with patch("mcp_client.socket.getaddrinfo", return_value=[]):
            with self.assertRaises(ValueError):
                _validate_mcp_url("http://redis:6379/")
        with patch("mcp_client.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("100.64.1.5", 0))]):
            with self.assertRaises(ValueError):
                _validate_mcp_url("http://redis:6379/")
        with patch("mcp_client.socket.getaddrinfo", return_value=[(2, 1, 6, "", ("127.0.0.1", 0))]):
            with self.assertRaises(ValueError):
                _validate_mcp_url("http://metadata/")

    def test_manager_remove_server_close_all_and_call_tool(self):
        mgr = MCPClientManager()
        conn = MCPServerConnection("Srv", "http://localhost:9100")
        mgr.servers["Srv"] = conn
        with patch.object(conn, "call_tool", return_value={"content": [{"type": "text", "text": "ok"}]}):
            res = mgr.call_tool("Srv", "ping", {"a": 1})
            self.assertEqual(res["content"][0]["text"], "ok")
        missing = mgr.call_tool("Missing", "ping", {})
        self.assertTrue(missing["isError"])

        with patch.object(conn, "close") as mock_close, patch.object(mgr, "sync_to_registry") as mock_sync:
            self.assertTrue(mgr.remove_server("Srv"))
            mock_close.assert_called_once()
            mock_sync.assert_called_once()
        self.assertFalse(mgr.remove_server("Srv"))

        c2 = MCPServerConnection("S2", "http://localhost:9101")
        mgr.servers["S2"] = c2
        with patch.object(c2, "close") as mock_close2:
            mgr.close_all()
            mock_close2.assert_called_once()
        self.assertEqual(mgr.servers, {})

    def test_reset_mcp_client_closes_connections(self):
        m = get_mcp_client()
        c = MCPServerConnection("x", "http://localhost:9100")
        m.servers["x"] = c
        with patch.object(c, "close") as mock_close:
            reset_mcp_client()
            mock_close.assert_called_once()

    def test_sync_to_registry_skips_malformed_tools_and_populates_schema_and_cache(self):
        from plugin_registry import PluginSchema, SchemaError
        mock_reg = MagicMock()
        mock_reg.plugins = {}
        mock_reg.schemas = {}
        mock_reg.metadata = {}
        mock_reg.disabled = set()

        mgr = MCPClientManager()
        conn = MCPServerConnection("Srv", "http://localhost:9100")
        conn.tools = [
            {"description": "missing name"},
            {"name": "good_tool", "description": "Works", "inputSchema": {"properties": {"q": {"description": "query"}}}},
        ]
        mgr.servers["Srv"] = conn

        fake_pr = MagicMock(registry=mock_reg, PluginSchema=PluginSchema, SchemaError=SchemaError)
        with patch.dict("sys.modules", {"plugin_registry": fake_pr}):
            mgr.sync_to_registry()

        self.assertIn("MCP_SRV_GOOD_TOOL", mock_reg.plugins)
        self.assertIn("MCP_SRV_GOOD_TOOL", mock_reg.schemas)
        self.assertEqual(mock_reg.metadata["MCP_SRV_GOOD_TOOL"]["permissions"], ["network"])
        mock_reg._invalidate_tools_cache.assert_called_once()


if __name__ == "__main__":
    unittest.main()

