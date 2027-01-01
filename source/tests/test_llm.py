"""llm 用量核算 + 模型列表测试（P4）。"""
from __future__ import annotations

import io
import json
from unittest import mock

from agent.llm import LLMClient, build_usage


def test_build_usage_api_value():
    u = build_usage({"prompt_tokens": 10, "completion_tokens": 5,
                     "total_tokens": 15},
                    [{"role": "user", "content": "x"}],
                    {"role": "assistant", "content": "y"})
    assert u == {"prompt_tokens": 10, "completion_tokens": 5,
                 "total_tokens": 15, "source": "api"}


def test_build_usage_estimate_fallback():
    u = build_usage(None,
                    [{"role": "user", "content": "你好世界"}],
                    {"role": "assistant", "content": "回复内容"})
    assert u["source"] == "estimate"
    assert u["prompt_tokens"] >= 8   # 4 内容 + 4 消息开销
    assert u["completion_tokens"] == 4
    assert u["total_tokens"] == u["prompt_tokens"] + u["completion_tokens"]


def test_build_usage_estimate_with_tool_calls():
    u = build_usage(None, [],
                    {"role": "assistant",
                     "tool_calls": [{"id": "c1", "type": "function",
                                     "function": {"name": "read_file",
                                                  "arguments": "{}"}}]})
    assert u["source"] == "estimate"
    assert u["completion_tokens"] > 0


def _client() -> LLMClient:
    return LLMClient(base_url="https://gw.example/v1", api_key="sk-test")


def _resp(payload: bytes):
    """伪 urllib 响应对象（list_models 只用 read()/上下文管理器）。"""
    class R:
        def read(self):
            return payload

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False
    return R()


class _SseResp:
    """伪流式响应：按行返回 SSE。"""

    def __init__(self, lines):
        self._lines = list(lines)
        self.closed = False

    def readline(self):
        return self._lines.pop(0) if self._lines else b""

    def close(self):
        self.closed = True


def test_chat_streams_reasoning_and_content():
    sse = [
        b'data: {"choices":[{"delta":{"reasoning_content":"\xe5\x85\x88\xe6\x83\xb3"}}]}\n',
        b'data: {"choices":[{"delta":{"reasoning":"\xe5\x86\x8d\xe6\x83\xb3"}}]}\n',
        b'data: {"choices":[{"delta":{"content":"\xe7\xad\x94\xe6\xa1\x88\xe6\x98\xaf"}}]}\n',
        b'data: {"choices":[{"delta":{"content":"42"},"finish_reason":"stop"}],'
        b' "usage":{"total_tokens":9}}\n',
        b"data: [DONE]\n",
    ]
    with mock.patch("urllib.request.urlopen", return_value=_SseResp(sse)):
        c = _client()
        think, deltas = [], []
        c.on_reasoning = think.append
        c.on_delta = deltas.append
        msg = c.chat([{"role": "user", "content": "问题"}])
    assert think == ["先想", "再想"]
    assert deltas == ["答案是", "42"]
    assert msg["content"] == "答案是42"
    assert msg["reasoning_content"] == "先想再想"


def test_chat_without_reasoning_has_no_field():
    sse = [
        b'data: {"choices":[{"delta":{"content":"hi"},"finish_reason":"stop"}]}\n',
        b"data: [DONE]\n",
    ]
    with mock.patch("urllib.request.urlopen", return_value=_SseResp(sse)):
        msg = _client().chat([{"role": "user", "content": "hi"}])
    assert msg["content"] == "hi"
    assert "reasoning_content" not in msg


def test_list_models_ok():
    body = json.dumps({"object": "list",
                       "data": [{"id": "GLM-4.7-Flash", "object": "model"},
                                {"id": "GLM-Z1-Flash", "object": "model"}]}
                      ).encode()
    with mock.patch("urllib.request.urlopen",
                    return_value=_resp(body)) as m:
        ids = _client().list_models()
    assert ids == ["GLM-4.7-Flash", "GLM-Z1-Flash"]
    # 请求必须带 Authorization 头且打到 /models
    req = m.call_args[0][0]
    assert req.full_url == "https://gw.example/v1/models"
    assert req.get_header("Authorization") == "Bearer sk-test"


def test_list_models_dedup_and_filters_bad_entries():
    body = json.dumps({"data": [{"id": "a"}, {"id": "a"}, {"id": ""},
                                {"no_id": 1}, "str-entry"]}).encode()
    with mock.patch("urllib.request.urlopen", return_value=_resp(body)):
        assert _client().list_models() == ["a"]


def test_list_models_network_fail_returns_empty():
    with mock.patch("urllib.request.urlopen",
                    side_effect=OSError("boom")):
        assert _client().list_models() == []


def test_list_models_bad_json_returns_empty():
    with mock.patch("urllib.request.urlopen",
                    return_value=_resp(b"<html>502</html>")):
        assert _client().list_models() == []


def test_list_models_wrong_shape_returns_empty():
    with mock.patch("urllib.request.urlopen",
                    return_value=_resp(b'{"error": "unauthorized"}')):
        assert _client().list_models() == []
