"""测试用极简 MCP 服务器（stdio，换行分隔 JSON-RPC 2.0）。"""
import json
import sys


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


for _line in sys.stdin:
    _line = _line.strip()
    if not _line:
        continue
    try:
        msg = json.loads(_line)
    except json.JSONDecodeError:
        continue
    mid = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}
    if mid is None:
        continue  # 通知（initialized 等）
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "0.1"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": "echo", "description": "回显文本",
             "inputSchema": {"type": "object",
                             "properties": {"text": {"type": "string"}},
                             "required": ["text"]}}]}})
    elif method == "tools/call":
        text = str((params.get("arguments") or {}).get("text", ""))
        is_err = text == "FAIL"
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text",
                         "text": ("错误：" if is_err else "echo:") + text}],
            "isError": is_err}})
    else:
        send({"jsonrpc": "2.0", "id": mid,
              "error": {"code": -32601, "message": f"未知方法 {method}"}})
