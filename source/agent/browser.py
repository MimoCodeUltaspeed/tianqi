"""浏览器操控（L3）：纯标准库 Chrome DevTools Protocol 客户端。

- 拉起 Edge/Chrome（临时 profile + 远程调试端口，headless 可选）
- 自实现 RFC6455 WebSocket 客户端（握手/掩码/分帧/ping-pong/大包）
- 动作：open / eval / text / click / screenshot / close
- 截图落盘后可经 L2 vision 直接喂给模型
- 进程纳入 JobSandbox（若注入）或退出时终止，避免残留
"""
from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import struct
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path


class BrowserError(Exception):
    """浏览器操控失败；由 tools 转成 ERROR 回喂 LLM。"""


# ---------- 浏览器可执行文件发现 ----------

def find_browser() -> str | None:
    candidates = [
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("ProgramFiles", r"C:\Program Files")
        + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("LOCALAPPDATA", "")
        + r"\Microsoft\Edge\Application\msedge.exe",
        os.environ.get("ProgramFiles", r"C:\Program Files")
        + r"\Google\Chrome\Application\chrome.exe",
        os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        + r"\Google\Chrome\Application\chrome.exe",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return shutil.which("msedge") or shutil.which("chrome") or shutil.which(
        "chrome.exe")


# ---------- RFC6455 WebSocket 客户端（最小实现） ----------

def encode_text_frame(payload: bytes, mask: bool = True) -> bytes:
    """构造单帧（FIN=1, opcode=1）。客户端必须掩码。"""
    header = bytearray([0x81])  # FIN + text
    n = len(payload)
    mask_bit = 0x80 if mask else 0
    if n < 126:
        header.append(mask_bit | n)
    elif n < 65536:
        header.append(mask_bit | 126)
        header += struct.pack(">H", n)
    else:
        header.append(mask_bit | 127)
        header += struct.pack(">Q", n)
    if mask:
        key = os.urandom(4)
        header += key
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(header) + payload


class FrameParser:
    """增量帧解析：feed(bytes) → [(opcode, payload|None), ...]。"""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data: bytes) -> list:
        self.buf += data
        out = []
        while True:
            frame = self._try_one()
            if frame is None:
                break
            out.append(frame)
        return out

    def _try_one(self):
        """返回 (fin, opcode, payload)；数据不足返回 None。"""
        buf = self.buf
        if len(buf) < 2:
            return None
        b0, b1 = buf[0], buf[1]
        fin = bool(b0 & 0x80)
        opcode = b0 & 0x0F
        masked = bool(b1 & 0x80)
        n = b1 & 0x7F
        idx = 2
        if n == 126:
            if len(buf) < idx + 2:
                return None
            n = struct.unpack(">H", bytes(buf[idx:idx + 2]))[0]
            idx += 2
        elif n == 127:
            if len(buf) < idx + 8:
                return None
            n = struct.unpack(">Q", bytes(buf[idx:idx + 8]))[0]
            idx += 8
        key = b""
        if masked:
            if len(buf) < idx + 4:
                return None
            key = bytes(buf[idx:idx + 4])
            idx += 4
        if len(buf) < idx + n:
            return None
        payload = bytes(buf[idx:idx + n])
        if masked:
            payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
        del buf[: idx + n]
        return fin, opcode, payload


class WebSocket:
    """CDP 用 WebSocket 客户端（text 帧、ping→pong、close）。"""

    def __init__(self, host: str, port: int, path: str, timeout: float = 20):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.parser = FrameParser()
        self._fragments = bytearray()
        self._frag_opcode = 0
        key = base64.b64encode(os.urandom(16)).decode()
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise BrowserError("WebSocket 握手连接被关闭")
            resp += chunk
        status = resp.split(b"\r\n", 1)[0]
        if b"101" not in status:
            raise BrowserError(f"WebSocket 握手失败：{status.decode('latin-1')}")

    @classmethod
    def from_url(cls, url: str, timeout: float = 20) -> "WebSocket":
        # 仅支持 ws://（CDP 本地不走 wss）
        if not url.startswith("ws://"):
            raise BrowserError(f"仅支持 ws:// URL：{url}")
        rest = url[5:]
        hostport, _, path = rest.partition("/")
        host, _, port = hostport.partition(":")
        return cls(host or "127.0.0.1", int(port or 80), "/" + path,
                   timeout=timeout)

    def send_text(self, text: str) -> None:
        self.sock.sendall(encode_text_frame(text.encode("utf-8")))

    def recv_text(self, timeout: float = 20) -> str:
        """读一条完整 text 消息（FIN 聚合分片；处理 ping/pong/close）。"""
        deadline = time.time() + timeout
        message = bytearray()
        started = False
        while True:
            self.sock.settimeout(max(0.1, deadline - time.time()))
            try:
                chunk = self.sock.recv(65536)
            except socket.timeout:
                raise BrowserError("WebSocket 读取超时")
            if not chunk:
                raise BrowserError("WebSocket 连接已关闭")
            for fin, opcode, payload in self.parser.feed(chunk):
                if opcode == 0x8:
                    raise BrowserError("WebSocket 收到 close 帧")
                if opcode == 0x9:  # ping → pong（掩码回发）
                    pong = bytearray([0x8A])
                    n = len(payload)
                    if n < 126:
                        pong.append(0x80 | n)
                    else:
                        pong.append(0x80 | 126)
                        pong += struct.pack(">H", n)
                    key = os.urandom(4)
                    pong += key
                    pong += bytes(b ^ key[i % 4]
                                  for i, b in enumerate(payload))
                    self.sock.sendall(bytes(pong))
                    continue
                if opcode == 0xA:  # pong
                    continue
                if opcode in (0x1, 0x2):
                    message = bytearray(payload)
                    started = True
                elif opcode == 0x0:
                    message += payload
                if fin and started:
                    return bytes(message).decode("utf-8", "replace")

    def close(self) -> None:
        try:
            # close 帧：FIN+opcode8, 无负载
            self.sock.sendall(bytes([0x88, 0x00]))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


# ---------- CDP 会话 ----------

class BrowserSession:
    """浏览器会话：启动 → page 级 WebSocket → CDP 动作。"""

    def __init__(self, headless: bool = True, timeout: float = 20):
        self.headless = headless
        self.timeout = timeout
        self.proc: subprocess.Popen | None = None
        self.ws: WebSocket | None = None
        self._id = 0
        self._profile: str | None = None
        self._port: int | None = None

    @property
    def active(self) -> bool:
        return self.ws is not None

    def start(self) -> None:
        if self.ws:
            return
        exe = find_browser()
        if not exe:
            raise BrowserError("未找到 Edge/Chrome 浏览器")
        # 随机空闲端口
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        self._profile = tempfile.mkdtemp(prefix="tq-browser-")
        cmd = [
            exe,
            f"--remote-debugging-port={port}",
            f"--user-data-dir={self._profile}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-extensions",
            "--window-size=1280,800",
        ]
        if self.headless:
            cmd.append("--headless=new")
        cmd.append("about:blank")
        try:
            self.proc = subprocess.Popen(
                cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError as e:
            self._cleanup_profile()
            raise BrowserError(f"浏览器启动失败：{e}")
        # 轮询 /json/list 直到出现 page 目标
        page_ws = None
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(
                        f"http://127.0.0.1:{port}/json/list",
                        timeout=2) as resp:
                    targets = json.loads(resp.read().decode("utf-8", "replace"))
                pages = [t for t in targets if t.get("type") == "page"]
                if pages and pages[0].get("webSocketDebuggerUrl"):
                    page_ws = pages[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                pass
            if self.proc.poll() is not None:
                break  # 进程已死
            time.sleep(0.3)
        if not page_ws:
            self.close()
            raise BrowserError("浏览器调试端口未就绪（启动超时或进程退出）")
        self.ws = WebSocket.from_url(page_ws, timeout=self.timeout)
        self._port = port

    def send(self, method: str, params: dict | None = None) -> dict:
        if not self.ws:
            raise BrowserError("浏览器未启动")
        self._id += 1
        mid = self._id
        self.ws.send_text(json.dumps(
            {"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + self.timeout
        while time.time() < deadline:
            raw = self.ws.recv_text(
                timeout=max(0.5, deadline - time.time()))
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if msg.get("id") != mid:
                continue  # 事件通知或乱序响应 → 忽略
            if "error" in msg:
                raise BrowserError(
                    f"{method} 失败：{msg['error'].get('message', msg['error'])}")
            return msg.get("result") or {}
        raise BrowserError(f"{method} 响应超时")

    def open(self, url: str) -> str:
        if not url.startswith(("http://", "https://", "data:", "about:",
                               "file://")):
            raise BrowserError(f"不支持的 URL：{url}")
        self.send("Page.navigate", {"url": url})
        state = ""
        t0 = time.time()
        while time.time() - t0 < 15:
            state = str(self.eval("document.readyState") or "")
            if state in ("complete", "interactive"):
                break
            time.sleep(0.2)
        return f"已打开 {url}（readyState={state or '未知'}）"

    def eval(self, js: str):
        res = self.send("Runtime.evaluate",
                        {"expression": js, "returnByValue": True,
                         "awaitPromise": True})
        details = res.get("exceptionDetails")
        if details:
            raise BrowserError(
                f"JS 异常：{details.get('text') or details.get('exception', {})}")
        return res.get("result", {}).get("value")

    def text(self) -> str:
        v = self.eval("(document.body ? document.body.innerText "
                      ": document.title) || ''")
        return str(v if v is not None else "")

    def click(self, selector: str | None = None,
              x: int | None = None, y: int | None = None) -> str:
        if selector:
            ok = self.eval(
                "(() => {"
                f"  const el = document.querySelector({json.dumps(selector)});"
                "  if (!el) return false;"
                "  el.scrollIntoView({block: 'center'});"
                "  el.click();"
                "  return true;"
                "})()")
            if not ok:
                raise BrowserError(f"找不到元素：{selector}")
            return f"已点击 {selector}"
        if x is None or y is None:
            raise BrowserError("click 需要 selector 或 x/y 坐标")
        for et in ("mousePressed", "mouseReleased"):
            self.send("Input.dispatchMouseEvent",
                      {"type": et, "x": int(x), "y": int(y),
                       "button": "left", "clickCount": 1})
        return f"已点击坐标 ({x}, {y})"

    def screenshot(self, path: str) -> str:
        res = self.send("Page.captureScreenshot", {"format": "png"})
        data = base64.b64decode(res.get("data") or "")
        if not data:
            raise BrowserError("截图数据为空")
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return (f"截图已保存：{path}（{len(data)} 字节）。"
                f"可在消息中附该路径让模型查看（L2 视觉）")

    def close(self) -> None:
        if self.ws:
            try:
                self.ws.close()
            except Exception:
                pass
            self.ws = None
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
            self.proc = None
        self._cleanup_profile()
        self._port = None

    def _cleanup_profile(self) -> None:
        if self._profile:
            shutil.rmtree(self._profile, ignore_errors=True)
            self._profile = None
