"""MCP（Model Context Protocol）stdio 客户端 —— JSON-RPC 2.0 换行分隔。

配置文件：~/.tianqi/mcp.json
  {"servers": [{"name": "demo", "command": "python",
                "args": ["-m", "some.server"], "env": {}}]}

- 懒启动：首次 schemas() 时 spawn 子进程并完成 initialize 握手
- tools/list 拉取工具清单，tools/call 调用；失败的服务器跳过不炸主流程
- ToolBox.close_mcp() 或进程退出时关闭子进程
"""
from __future__ import annotations

import json
import queue
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path

MCP_CONFIG_PATH = Path.home() / ".tianqi" / "mcp.json"
START_TIMEOUT = 15.0
CALL_TIMEOUT = 60.0
PROTOCOL_VERSION = "2024-11-05"


class McpError(Exception):
    """MCP 交互失败；由 tools 转成 ERROR 回喂 LLM。"""


def load_mcp_config(path: Path | None = None) -> list:
    """读取服务器清单；缺失/损坏 → []（MCP 可选，静默降级）。"""
    p = Path(path) if path else MCP_CONFIG_PATH
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeDecodeError):
        return []
    servers = data.get("servers") if isinstance(data, dict) else None
    if not isinstance(servers, list):
        return []
    out = []
    for s in servers:
        if not isinstance(s, dict) or not s.get("name"):
            continue
        if not (s.get("command") or s.get("url")):
            continue
        out.append({
            "name": str(s["name"]),
            "command": str(s.get("command") or ""),
            "args": [str(a) for a in (s.get("args") or [])],
            "env": {str(k): str(v)
                    for k, v in (s.get("env") or {}).items()},
            "url": str(s.get("url") or ""),
            "headers": {str(k): str(v)
                        for k, v in (s.get("headers") or {}).items()},
        })
    return out


class McpServer:
    """单个 MCP 服务器的 stdio 会话（线程安全的请求队列）。"""

    def __init__(self, name: str, command: str, args: list | None = None,
                 env: dict | None = None):
        self.name = name
        self.command = command
        self.args = list(args or [])
        self.env = dict(env or {})
        self.proc: subprocess.Popen | None = None
        self.tools: list = []
        self._id = 0
        self._lock = threading.Lock()
        self._inbox: queue.Queue = queue.Queue()
        self._reader: threading.Thread | None = None

    # ---------- 生命周期 ----------

    def start(self) -> None:
        if self.proc is not None:
            return
        import os
        env = dict(os.environ)
        env.update(self.env)
        try:
            self.proc = subprocess.Popen(
                [self.command, *self.args],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding="utf-8",
                errors="replace", env=env, bufsize=1)
        except OSError as e:
            raise McpError(f"服务器 {self.name} 启动失败：{e}")
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()
        # initialize 握手
        self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "tianqi", "version": "1.5"},
        }, timeout=START_TIMEOUT)
        self._notify("notifications/initialized")
        self.tools = self._request("tools/list", {},
                                   timeout=START_TIMEOUT).get("tools") or []

    def _read_loop(self) -> None:
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    self._inbox.put(json.loads(line))
                except json.JSONDecodeError:
                    continue
        except (ValueError, OSError):
            pass
        self._inbox.put({"__eof__": True})

    def close(self) -> None:
        if self.proc is None:
            return
        try:
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.terminate()
        except OSError:
            pass
        self.proc = None

    # ---------- JSON-RPC ----------

    def _send(self, payload: dict) -> None:
        if self.proc is None or self.proc.stdin is None:
            raise McpError(f"服务器 {self.name} 未启动")
        try:
            self.proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
            self.proc.stdin.flush()
        except (OSError, ValueError) as e:
            raise McpError(f"服务器 {self.name} 写入失败：{e}")

    def _notify(self, method: str) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": {}})

    def _request(self, method: str, params: dict,
                 timeout: float = CALL_TIMEOUT) -> dict:
        with self._lock:
            self._id += 1
            rid = self._id
            self._send({"jsonrpc": "2.0", "id": rid,
                        "method": method, "params": params})
            import time
            deadline = time.time() + timeout
            while True:
                remaining = deadline - time.time()
                if remaining <= 0:
                    raise McpError(
                        f"服务器 {self.name} 响应超时（{method}，{timeout}s）")
                try:
                    msg = self._inbox.get(timeout=min(remaining, 1.0))
                except queue.Empty:
                    if self.proc is None or self.proc.poll() is not None:
                        raise McpError(f"服务器 {self.name} 已退出")
                    continue
                if msg.get("__eof__"):
                    raise McpError(f"服务器 {self.name} 连接断开")
                if msg.get("id") == rid:
                    err = msg.get("error")
                    if err:
                        raise McpError(
                            f"服务器 {self.name} 错误："
                            f"{err.get('message', err)}")
                    return msg.get("result") or {}
                # 其它消息（通知/乱序响应）→ 忽略

    # ---------- 对外 ----------

    def list_tools(self) -> list:
        return list(self.tools)

    def call_tool(self, tool: str, arguments: dict) -> str:
        result = self._request("tools/call",
                               {"name": tool, "arguments": arguments or {}})
        parts = []
        for block in result.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
        text = "\n".join(parts).strip()
        if result.get("isError"):
            raise McpError(f"工具 {tool} 返回错误：{text or '无输出'}")
        return text or "（无文本输出）"


class McpHttpServer:
    """MCP Streamable HTTP 客户端（POST-JSON 或 SSE 响应，无状态）。"""

    def __init__(self, name: str, url: str, headers: dict | None = None,
                 timeout: float = CALL_TIMEOUT):
        self.name = name
        self.url = url
        self.headers = dict(headers or {})
        self.timeout = timeout
        self.tools: list = []
        self._id = 0

    def start(self) -> None:
        self._post({"jsonrpc": "2.0", "id": self._next(),
                    "method": "initialize", "params": {
                        "protocolVersion": PROTOCOL_VERSION,
                        "capabilities": {},
                        "clientInfo": {"name": "tianqi", "version": "1.5"}}})
        self._post({"jsonrpc": "2.0",
                    "method": "notifications/initialized", "params": {}})
        listed = self._post({"jsonrpc": "2.0", "id": self._next(),
                             "method": "tools/list", "params": {}})
        self.tools = listed.get("tools") or []

    def _next(self) -> int:
        self._id += 1
        return self._id

    def _post(self, payload: dict) -> dict:
        is_notify = payload.get("id") is None
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            self.url, data=body, method="POST",
            headers={"Content-Type": "application/json",
                     "Accept": "application/json, text/event-stream",
                     **self.headers})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                status = resp.status
                ctype = str(resp.headers.get("Content-Type") or "")
                if status in (202, 204) or is_notify:
                    if "json" not in ctype and "event" not in ctype:
                        return {}
                msg = self._read_response(resp, ctype, payload.get("id"))
        except urllib.error.HTTPError as e:
            detail = ""
            try:
                detail = e.read().decode("utf-8", "replace")[:300]
            except Exception:
                pass
            raise McpError(f"服务器 {self.name} HTTP {e.code}: {detail}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise McpError(f"服务器 {self.name} 不可达：{e}")
        if msg is None:
            return {}
        err = msg.get("error")
        if err:
            raise McpError(
                f"服务器 {self.name} 错误：{err.get('message', err)}")
        return msg.get("result") or {}

    @staticmethod
    def _read_response(resp, ctype: str, want_id):
        if "text/event-stream" in ctype:
            for line in resp:  # 逐行读，命中即断开（防流不关闭）
                if isinstance(line, bytes):
                    line = line.decode("utf-8", "replace")
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    obj = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if want_id is None or obj.get("id") == want_id:
                    return obj
            raise McpError("SSE 流中未找到对应响应")
        raw = resp.read().decode("utf-8", "replace")
        if not raw.strip():
            return None
        try:
            return json.loads(raw)
        except json.JSONDecodeError as e:
            raise McpError(f"响应不是合法 JSON：{e}")

    def close(self) -> None:
        pass  # 无状态，无子进程

    def list_tools(self) -> list:
        return list(self.tools)

    def call_tool(self, tool: str, arguments: dict) -> str:
        result = self._post({"jsonrpc": "2.0", "id": self._next(),
                             "method": "tools/call",
                             "params": {"name": tool,
                                        "arguments": arguments or {}}})
        parts = []
        for block in result.get("content") or []:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text") or ""))
        text = "\n".join(parts).strip()
        if result.get("isError"):
            raise McpError(f"工具 {tool} 返回错误：{text or '无输出'}")
        return text or "（无文本输出）"


class McpRegistry:
    """多服务器注册表：懒启动、名称映射、失败隔离（stdio 与 HTTP 皆可）。"""

    def __init__(self, servers: list):
        self._specs = list(servers)
        self._clients: dict = {}
        self._tool_map: dict = {}   # "mcp_<srv>_<tool>" -> (McpServer, tool)
        self._lock = threading.Lock()
        self._failed: dict = {}

    def ensure_started(self) -> None:
        """启动全部未启动服务器（失败的记入 _failed 并跳过）。"""
        with self._lock:
            for spec in self._specs:
                name = spec["name"]
                if name in self._clients or name in self._failed:
                    continue
                if spec.get("url"):
                    client = McpHttpServer(spec["name"], spec["url"],
                                           spec.get("headers"))
                else:
                    client = McpServer(spec["name"], spec["command"],
                                       spec["args"], spec.get("env"))
                try:
                    client.start()
                except Exception as e:  # 启动失败隔离
                    self._failed[name] = str(e)
                    try:
                        client.close()
                    except Exception:
                        pass
                    continue
                self._clients[name] = client
                for t in client.list_tools():
                    if not isinstance(t, dict) or not t.get("name"):
                        continue
                    full = f"mcp_{name}_{t['name']}"
                    self._tool_map[full] = (client, str(t["name"]),
                                            t.get("description") or "",
                                            t.get("inputSchema") or {})

    @property
    def failures(self) -> dict:
        return dict(self._failed)

    def schemas(self) -> list:
        if not self._specs:
            return []
        self.ensure_started()
        out = []
        for full, (_c, _t, desc, schema) in sorted(self._tool_map.items()):
            params = schema if isinstance(schema, dict) and schema.get(
                "type") else {"type": "object", "properties": {}}
            out.append({"type": "function", "function": {
                "name": full,
                "description": f"[MCP] {desc or full}",
                "parameters": params,
            }})
        return out

    def execute(self, full_name: str, arguments: dict) -> str:
        entry = self._tool_map.get(full_name)
        if entry is None:
            self.ensure_started()
            entry = self._tool_map.get(full_name)
        if entry is None:
            why = self.failures or "未配置或未启动"
            raise McpError(f"MCP 工具不可用：{full_name}（{why}）")
        client, tool, _d, _s = entry
        return client.call_tool(tool, arguments or {})

    def close(self) -> None:
        with self._lock:
            for client in self._clients.values():
                try:
                    client.close()
                except Exception:
                    pass
            self._clients.clear()
            self._tool_map.clear()
