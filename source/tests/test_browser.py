"""browser CDP 浏览器测试（L3）：帧编解码单测 + 真 Edge headless e2e。"""
from __future__ import annotations

import struct
from urllib.parse import quote

import pytest

from agent.browser import (BrowserSession, FrameParser, encode_text_frame,
                           find_browser)
from agent.permissions import Policy
from agent.tools import ToolBox, ToolError


def _server_frame(payload: bytes, opcode=0x1, fin=True, mask=False) -> bytes:
    b0 = (0x80 if fin else 0) | opcode
    n = len(payload)
    hdr = bytearray([b0])
    mask_bit = 0x80 if mask else 0
    if n < 126:
        hdr.append(mask_bit | n)
    elif n < 65536:
        hdr.append(mask_bit | 126)
        hdr += struct.pack(">H", n)
    else:
        hdr.append(mask_bit | 127)
        hdr += struct.pack(">Q", n)
    if mask:
        key = b"\x01\x02\x03\x04"
        hdr += key
        payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(hdr) + payload


# ---------- 帧编解码 ----------

def test_encode_masked_roundtrip():
    frame = encode_text_frame("你好".encode("utf-8"))
    fin, op, payload = FrameParser().feed(frame)[0]
    assert fin and op == 0x1
    assert payload.decode("utf-8") == "你好"  # 解析器自动去掩码


def test_length_boundaries():
    for size in (0, 125, 126, 65535, 65536):
        data = b"x" * size
        frame = encode_text_frame(data, mask=False)
        fin, op, payload = FrameParser().feed(frame)[0]
        assert fin and op == 0x1 and payload == data


def test_parser_incremental_feeds():
    frame = encode_text_frame(b"hello world", mask=False)
    p = FrameParser()
    assert p.feed(frame[:3]) == []      # 数据不足不吐帧
    out = p.feed(frame[3:])
    assert len(out) == 1 and out[0][2] == b"hello world"


def test_fragment_fin_flags():
    f1 = _server_frame(b"AB", opcode=0x1, fin=False)
    f2 = _server_frame(b"CD", opcode=0x0, fin=True)
    p = FrameParser()
    r1 = p.feed(f1)[0]
    r2 = p.feed(f2)[0]
    assert r1[0] is False and r1[1] == 0x1 and r1[2] == b"AB"
    assert r2[0] is True and r2[1] == 0x0 and r2[2] == b"CD"


def test_masked_server_frame():
    frame = _server_frame(b"secret", mask=True)
    fin, op, payload = FrameParser().feed(frame)[0]
    assert payload == b"secret"


# ---------- 真浏览器 e2e（无浏览器则跳过） ----------

@pytest.mark.skipif(find_browser() is None, reason="本机无 Edge/Chrome")
def test_browser_e2e_headless(tmp_path):
    sess = BrowserSession(headless=True)
    page = (
        "<html><head><title>TQ标题</title></head><body>"
        "<h1 id='h'>你好世界</h1>"
        "<button id='b' onclick=\"document.title='clicked'\">点我</button>"
        "</body></html>")
    url = "data:text/html;charset=utf-8," + quote(page)
    try:
        sess.start()
        assert sess.active
        out = sess.open(url)
        assert "已打开" in out
        assert "你好世界" in sess.text()
        assert sess.eval("document.title") == "TQ标题"
        assert sess.click(selector="#b") == "已点击 #b"
        assert sess.eval("document.title") == "clicked"
        png = tmp_path / "shot.png"
        out = sess.screenshot(str(png))
        assert "截图已保存" in out
        assert png.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    finally:
        sess.close()
    assert not sess.active


# ---------- 工具分发（注入假会话，不起真浏览器） ----------

class FakeSess:
    def __init__(self):
        self.active = False
        self.proc = None
        self.calls = []

    def start(self):
        self.active = True
        self.calls.append("start")

    def open(self, u):
        self.calls.append(("open", u))
        return f"已打开 {u}"

    def text(self):
        return "页面文本"

    def eval(self, js):
        return "evaled"

    def click(self, selector=None, x=None, y=None):
        return f"已点击 {selector or (x, y)}"

    def screenshot(self, p):
        with open(p, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\nxxxx")
        return "截图已保存"

    def close(self):
        self.active = False
        self.calls.append("close")


def test_browse_tool_dispatch(tmp_path):
    box = ToolBox(tmp_path, policy=Policy({"mode": "auto"}))
    fake = FakeSess()
    box._browser = fake
    assert "已打开" in box.execute("browse",
                                  {"action": "open", "url": "https://x"})
    assert box.execute("browse", {"action": "text"}) == "页面文本"
    assert box.execute("browse", {"action": "eval", "js": "1+1"}) == "evaled"
    assert "点击" in box.execute("browse",
                                {"action": "click", "selector": "#x"})
    out = box.execute("browse", {"action": "screenshot", "path": "s.png"})
    assert "截图已保存" in out
    assert (tmp_path / "s.png").exists()
    assert "已关闭" in box.execute("browse", {"action": "close"})
    with pytest.raises(ToolError, match="未知 action"):
        box.execute("browse", {"action": "fly"})


def test_browse_requires_args(tmp_path):
    box = ToolBox(tmp_path, policy=Policy({"mode": "auto"}))
    box._browser = FakeSess()
    with pytest.raises(ToolError, match="url"):
        box.execute("browse", {"action": "open"})
    with pytest.raises(ToolError, match="js"):
        box.execute("browse", {"action": "eval"})


# ---------- 权限分支 ----------

def test_browse_permission_branch():
    safe = Policy({"mode": "safe"})
    assert safe.decide("browse", {"action": "open",
                                  "url": "https://x"})[0] == "confirm"
    assert safe.decide("browse", {"action": "text"})[0] == "allow"
    auto = Policy({"mode": "auto"})
    assert auto.decide("browse", {"action": "open",
                                  "url": "https://x"})[0] == "allow"
