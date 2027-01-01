"""MCP 客户端测试（P5/2d，本地假服务器，无外网）。"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from agent.mcp import McpError, McpRegistry, load_mcp_config
from agent.tools import ToolBox, ToolError

FAKE_SERVER = Path(__file__).parent / "fake_mcp_server.py"


def _cfg(name="fake"):
    return [{"name": name, "command": sys.executable,
             "args": [str(FAKE_SERVER)], "env": {}}]


def test_load_config_missing(tmp_path):
    assert load_mcp_config(tmp_path / "no.json") == []


def test_load_config_corrupt(tmp_path):
    p = tmp_path / "mcp.json"
    p.write_text("{broken", encoding="utf-8")
    assert load_mcp_config(p) == []


def test_load_config_valid(tmp_path):
    p = tmp_path / "mcp.json"
    p.write_text(
        '{"servers": [{"name": "a", "command": "python", "args": ["x"],'
        ' "env": {"K": "V"}}, {"command": "缺name"}, "bad"]}',
        encoding="utf-8")
    servers = load_mcp_config(p)
    assert len(servers) == 1
    s = servers[0]
    assert s["name"] == "a" and s["command"] == "python"
    assert s["args"] == ["x"] and s["env"] == {"K": "V"}
    assert s["url"] == "" and s["headers"] == {}


def test_registry_e2e():
    reg = McpRegistry(_cfg())
    try:
        schemas = reg.schemas()
        names = [s["function"]["name"] for s in schemas]
        assert "mcp_fake_echo" in names
        desc = [s for s in schemas
                if s["function"]["name"] == "mcp_fake_echo"][0]
        assert "[MCP]" in desc["function"]["description"]
        assert desc["function"]["parameters"]["type"] == "object"
        out = reg.execute("mcp_fake_echo", {"text": "你好"})
        assert out == "echo:你好"
        # 工具返回 isError → McpError
        with pytest.raises(McpError, match="返回错误"):
            reg.execute("mcp_fake_echo", {"text": "FAIL"})
        # 未知工具 → 不可用
        with pytest.raises(McpError, match="不可用"):
            reg.execute("mcp_fake_nope", {})
        # 重复 ensure 不重复拉起
        before = len(reg._clients)
        reg.ensure_started()
        assert len(reg._clients) == before
    finally:
        reg.close()


def test_registry_bad_server_isolated():
    reg = McpRegistry([{"name": "bad", "command": "tianqi_no_such_bin",
                        "args": [], "env": {}}])
    try:
        assert reg.schemas() == []          # 启动失败 → 无工具、不炸
        assert "bad" in reg.failures
        with pytest.raises(McpError, match="不可用"):
            reg.execute("mcp_bad_x", {})
    finally:
        reg.close()


def test_toolbox_mcp_e2e(tmp_path):
    box = ToolBox(tmp_path, mcp_config=_cfg())
    try:
        names = [s["function"]["name"] for s in box.schemas()]
        assert "mcp_fake_echo" in names
        out = box.execute("mcp_fake_echo", {"text": "测试"})
        assert out == "echo:测试"
    finally:
        box.close_mcp()


def test_toolbox_mcp_disabled_by_empty_config(tmp_path):
    box = ToolBox(tmp_path, mcp_config=[])
    try:
        names = [s["function"]["name"] for s in box.schemas()]
        assert not any(n.startswith("mcp_") for n in names)
        with pytest.raises(ToolError, match="不可用"):
            box.execute("mcp_fake_echo", {"text": "x"})
    finally:
        box.close_mcp()


def _start_mcp_http():
    """本地 MCP Streamable HTTP 服务器（JSON 与 SSE 双端点）。"""
    import json as _json
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            msg = _json.loads(self.rfile.read(n) or b"{}")
            mid = msg.get("id")
            method = msg.get("method", "")
            if mid is None:  # 通知 → 202
                self.send_response(202)
                self.end_headers()
                return
            if method == "initialize":
                result = {"protocolVersion": "2024-11-05",
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "h", "version": "0"}}
            elif method == "tools/list":
                result = {"tools": [{
                    "name": "ping", "description": "回显数字",
                    "inputSchema": {"type": "object",
                                    "properties": {"n": {"type": "integer"}},
                                    "required": ["n"]}}]}
            elif method == "tools/call":
                n = ((msg.get("params") or {}).get("arguments") or {}).get("n")
                result = {"content": [{"type": "text",
                                       "text": f"pong:{n}"}],
                          "isError": False}
            else:
                result = {}
            payload = _json.dumps(
                {"jsonrpc": "2.0", "id": mid, "result": result},
                ensure_ascii=False).encode("utf-8")
            if self.path.endswith("/sse"):
                body = b"data: " + payload + b"\n\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_load_config_with_url(tmp_path):
    p = tmp_path / "mcp.json"
    p.write_text(
        '{"servers": [{"name": "h", "url": "http://x/mcp",'
        ' "headers": {"Authorization": "Bearer t"}}]}', encoding="utf-8")
    servers = load_mcp_config(p)
    assert servers[0]["url"] == "http://x/mcp"
    assert servers[0]["headers"]["Authorization"] == "Bearer t"
    assert servers[0]["command"] == ""


def test_mcp_http_json_transport():
    srv = _start_mcp_http()
    port = srv.server_address[1]
    try:
        reg = McpRegistry([{"name": "api",
                            "url": f"http://127.0.0.1:{port}/mcp"}])
        try:
            names = [s["function"]["name"] for s in reg.schemas()]
            assert "mcp_api_ping" in names
            assert reg.execute("mcp_api_ping", {"n": 7}) == "pong:7"
        finally:
            reg.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_mcp_http_sse_transport():
    srv = _start_mcp_http()
    port = srv.server_address[1]
    try:
        reg = McpRegistry([{"name": "sse",
                            "url": f"http://127.0.0.1:{port}/sse"}])
        try:
            names = [s["function"]["name"] for s in reg.schemas()]
            assert "mcp_sse_ping" in names
            assert reg.execute("mcp_sse_ping", {"n": 9}) == "pong:9"
        finally:
            reg.close()
    finally:
        srv.shutdown()
        srv.server_close()


def test_toolbox_mcp_allowed_filter(tmp_path):
    box = ToolBox(tmp_path, mcp_config=_cfg(),
                  allowed=frozenset({"read_file"}))
    try:
        names = [s["function"]["name"] for s in box.schemas()]
        assert not any(n.startswith("mcp_") for n in names)
    finally:
        box.close_mcp()
