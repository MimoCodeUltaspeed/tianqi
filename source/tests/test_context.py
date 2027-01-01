"""context 上下文压缩测试。"""
from __future__ import annotations

import json

from agent.context import (compress, estimate_messages, estimate_tokens)


def test_estimate_tokens_empty():
    assert estimate_tokens("") == 0
    assert estimate_tokens(None) == 0


def test_estimate_tokens_cjk_vs_ascii():
    assert estimate_tokens("你好世界") == 4      # CJK 1字≈1token
    assert estimate_tokens("abcd") == 1          # ASCII 4字符≈1token
    assert estimate_tokens("ab你") == 2          # 2 ASCII→1 + 1 CJK


def test_estimate_messages_multimodal():
    msgs = [{"role": "user", "content": [
        {"type": "text", "text": "你好世界"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,xx"}},
    ]}]
    total = estimate_messages(msgs)
    # 4 开销 + 4 文本 + 765 图片
    assert total == 4 + 4 + 765


def test_estimate_messages_overhead():
    msgs = [{"role": "user", "content": "abcd"}]
    assert estimate_messages(msgs) == 5          # 4 开销 + 1 内容


def _big_chat(n=10, size=300):
    msgs = [{"role": "system", "content": "SYS"}]
    for i in range(n):
        msgs.append({"role": "user", "content": f"问{i}" + "好" * size})
        msgs.append({"role": "assistant", "content": f"答{i}" + "好" * size})
    return msgs


def test_compress_noop_under_budget():
    msgs = [{"role": "system", "content": "S"},
            {"role": "user", "content": "hi"}]
    out = compress(msgs, budget=8000)
    assert out == msgs
    assert out is not msgs  # 返回新列表


def test_compress_keeps_system_and_last():
    msgs = _big_chat()
    msgs.append({"role": "user", "content": "最后一句"})
    original_len = len(msgs)
    out = compress(msgs, budget=500, keep_recent=200)
    assert out[0] == {"role": "system", "content": "SYS"}
    assert out[-1] == {"role": "user", "content": "最后一句"}
    assert any("压缩摘要" in str(m.get("content")) for m in out)
    assert estimate_messages(out) <= 500
    # 不修改入参
    assert len(msgs) == original_len


def test_compress_truncates_old_tool_outputs():
    msgs = [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "读文件"},
        {"role": "tool", "content": "T" * 5000},
        {"role": "assistant", "content": "好的"},
    ]
    out = compress(msgs, budget=400)
    tool = [m for m in out if m["role"] == "tool"][0]
    assert "已压缩" in tool["content"]
    assert len(tool["content"]) < 5000
    assert estimate_messages(out) <= 400


def test_compress_summarizer_hook():
    msgs = _big_chat()

    def boom(_middle):
        raise RuntimeError("网络失败")

    out1 = compress(msgs, budget=400, summarizer=boom)
    assert any("压缩摘要" in str(m.get("content")) for m in out1)  # 回退确定性

    def ok(_middle):
        return "LLM摘要内容"

    out2 = compress(msgs, budget=400, summarizer=ok)
    assert any("LLM摘要内容" in str(m.get("content")) for m in out2)


def test_compress_does_not_mutate_input():
    msgs = _big_chat()
    snapshot = json.loads(json.dumps(msgs, ensure_ascii=False))
    compress(msgs, budget=400)
    assert msgs == snapshot


def test_compress_single_message_over_budget():
    # 一条超大消息（无 system）→ 保留最后一条，不崩
    msgs = [{"role": "user", "content": "大" * 9000}]
    out = compress(msgs, budget=100)
    assert out[-1]["content"] == "大" * 9000
