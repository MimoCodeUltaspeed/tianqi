"""gateway 网页聊天网关测试（L6）：本地 HTTP 往返。"""
from __future__ import annotations

import json
import threading
import urllib.request

import pytest

from agent import gateway


class FakeClient:
    def __init__(self, reply="回什么好呢"):
        self.reply = reply
        self.calls = []

    def chat(self, msgs, tools=None):
        self.calls.append(msgs)
        return {"content": self.reply}


@pytest.fixture()
def server(tmp_path, monkeypatch):
    fake = FakeClient()
    monkeypatch.setattr(gateway, "_get_client", lambda: fake)
    srv = gateway.make_server("127.0.0.1", 0)  # 临时端口
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    yield srv, base, fake
    srv.shutdown()
    srv.server_close()


def _get(url):
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.read()


def _post(url, payload):
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode("utf-8"))


def test_index_page(server):
    _srv, base, _fake = server
    status, body = _get(base + "/")
    assert status == 200
    assert "天启 · 网页聊天".encode("utf-8") in body


def test_health(server):
    _srv, base, _fake = server
    status, body = _get(base + "/api/health")
    assert status == 200 and json.loads(body) == {"ok": True}


def test_chat_roundtrip(server):
    _srv, base, fake = server
    status, data = _post(base + "/api/chat",
                         {"message": "你好", "history": []})
    assert status == 200
    assert data["reply"] == "回什么好呢"
    roles = [m["role"] for m in data["history"]]
    assert roles == ["user", "assistant"]
    # 第二轮：历史透传进 build_chat_messages（system + 2 历史 + 新消息）
    status2, data2 = _post(base + "/api/chat",
                           {"message": "第二句", "history": data["history"]})
    assert status2 == 200
    last_call = fake.calls[-1]
    assert last_call[-1]["content"] == "第二句"
    assert len(last_call) == 1 + 2 + 1  # system + 历史2 + 新1


def test_chat_validation_errors(server):
    _srv, base, _fake = server
    status, data = _post(base + "/api/chat", {"message": "  "})
    assert status == 400 and "message" in data["error"]
    status, data = _post(base + "/nope", {"message": "x"})
    assert status == 404


def test_chat_llm_error_maps_502(server, monkeypatch):
    _srv, base, _fake = server
    from agent.llm import LLMError

    def boom():
        raise LLMError("接入未配置")

    monkeypatch.setattr(gateway, "_get_client", boom)
    status, data = _post(base + "/api/chat", {"message": "x"})
    assert status == 502
    assert "接入未配置" in data["error"]
