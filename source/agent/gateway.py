"""网关化多端（L6）：本地 HTTP 服务 + 单页网页聊天。

- 启动：python -m agent.gateway [--host 127.0.0.1] [--port 8765]
- GET  /            → 内嵌单页聊天 UI（无外部资源）
- POST /api/chat    → {message, history[]} → {reply, history[]}
- GET  /api/health  → {"ok": true}
- 复用 cli.build_chat_messages（上下文压缩 + L2 图片路径）与同一接入配置
- 默认仅绑 127.0.0.1；--host 0.0.0.0 开放局域网（手机同 WiFi 访问，无鉴权，
  仅在可信网络使用）
"""
from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .cli import build_chat_messages
from .llm import LLMError, LLMClient

HISTORY_CAP = 400
_client_holder: dict = {"client": None}


def _get_client():
    """懒加载 LLM 客户端（测试可 monkeypatch 本函数）。"""
    if _client_holder["client"] is None:
        _client_holder["client"] = LLMClient.from_provider()
    return _client_holder["client"]


PAGE = """<!DOCTYPE html>
<html lang="zh">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>天启 · 网页聊天</title>
<style>
  body { font-family: "Microsoft YaHei UI", sans-serif; margin: 0;
         background: #f4f6fb; color: #1f2430; }
  .wrap { max-width: 760px; margin: 0 auto; padding: 16px; }
  h1 { font-size: 20px; color: #2f6bff; }
  #log { background: #fff; border: 1px solid #dde3f0; border-radius: 10px;
         padding: 14px; min-height: 300px; max-height: 60vh;
         overflow-y: auto; }
  .msg { margin: 8px 0; white-space: pre-wrap; line-height: 1.5; }
  .who { font-weight: bold; color: #2f6bff; }
  .err { color: #d93025; }
  .row { display: flex; gap: 8px; margin-top: 10px; }
  textarea { flex: 1; height: 64px; padding: 10px; border: 1px solid #ccd4e8;
             border-radius: 8px; font-family: inherit; resize: none; }
  button { padding: 0 22px; background: #2f6bff; color: #fff; border: 0;
           border-radius: 8px; font-size: 15px; cursor: pointer; }
  button:disabled { background: #9db4f5; }
</style>
</head>
<body>
<div class="wrap">
  <h1>天启 · 网页聊天 <small style="color:#889">L6 网关</small></h1>
  <div id="log"></div>
  <div class="row">
    <textarea id="inp" placeholder="输入消息，回车发送（Shift+Enter 换行）"></textarea>
    <button id="btn" onclick="send()">发送</button>
  </div>
</div>
<script>
let history = [];
const log = document.getElementById('log');
function append(who, text, cls) {
  const d = document.createElement('div');
  d.className = 'msg' + (cls ? ' ' + cls : '');
  const w = document.createElement('span');
  w.className = 'who'; w.textContent = who + '：';
  d.appendChild(w);
  d.appendChild(document.createTextNode(text));
  log.appendChild(d);
  log.scrollTop = log.scrollHeight;
}
async function send() {
  const inp = document.getElementById('inp');
  const btn = document.getElementById('btn');
  const msg = inp.value.trim();
  if (!msg) return;
  append('你', msg);
  inp.value = ''; btn.disabled = true;
  try {
    const res = await fetch('/api/chat', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({message: msg, history: history})
    });
    const data = await res.json();
    if (data.error) { append('错误', data.error, 'err'); }
    else { history = data.history || []; append('天启', data.reply); }
  } catch (e) { append('错误', String(e), 'err'); }
  btn.disabled = false; inp.focus();
}
document.getElementById('inp').addEventListener('keydown', function (e) {
  if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(); }
});
</script>
</body>
</html>
"""


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):  # 静默访问日志
        pass

    def _send_json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        if self.path in ("/", "/index.html"):
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif self.path == "/api/health":
            self._send_json({"ok": True})
        else:
            self._send_json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        if self.path != "/api/chat":
            self._send_json({"error": "not found"}, 404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            data = json.loads(self.rfile.read(length) or b"{}")
        except (ValueError, json.JSONDecodeError):
            self._send_json({"error": "请求体不是合法 JSON"}, 400)
            return
        message = str(data.get("message") or "").strip()
        if not message:
            self._send_json({"error": "message 为空"}, 400)
            return
        history = data.get("history")
        if not isinstance(history, list):
            history = []
        history = [m for m in history[-HISTORY_CAP:]
                   if isinstance(m, dict) and m.get("role")
                   in ("user", "assistant") and m.get("content")]
        try:
            client = _get_client()
            msgs = build_chat_messages(history, message)
            raw = client.chat(msgs).get("content") or ""
            if isinstance(raw, list):  # 多模态回复 → 拼文本部件
                raw = "\n".join(str(p.get("text") or "")
                                for p in raw
                                if isinstance(p, dict)
                                and p.get("type") == "text")
            reply = str(raw)
        except LLMError as e:
            self._send_json({"error": str(e)}, 502)
            return
        except Exception as e:  # 兜底：不让网关崩溃
            self._send_json({"error": f"内部错误：{e}"}, 500)
            return
        new_history = history + [
            {"role": "user", "content": message},
            {"role": "assistant", "content": reply},
        ]
        self._send_json({"reply": reply, "history": new_history[-HISTORY_CAP:]})


def make_server(host: str = "127.0.0.1",
                port: int = 8765) -> ThreadingHTTPServer:
    return ThreadingHTTPServer((host, port), _Handler)


def serve(host: str = "127.0.0.1", port: int = 8765) -> int:
    try:
        server = make_server(host, port)
    except OSError as e:
        print(f"网关启动失败（端口 {port}）：{e}")
        return 1
    actual = server.server_address[1]
    print(f"天启网关已启动：http://{host}:{actual}/")
    if host not in ("127.0.0.1", "localhost"):
        print("注意：已开放局域网访问（无鉴权），仅在可信网络使用。")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n网关已停止")
    finally:
        server.server_close()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="python -m agent.gateway",
                                description="天启网页聊天网关（L6）")
    p.add_argument("--host", default="127.0.0.1",
                   help="监听地址；0.0.0.0 开放局域网（默认仅本机）")
    p.add_argument("--port", type=int, default=8765, help="端口（默认 8765）")
    args = p.parse_args(argv)
    return serve(args.host, args.port)


if __name__ == "__main__":
    raise SystemExit(main())
