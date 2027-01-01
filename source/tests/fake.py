"""无网络的脚本化 LLM 客户端，供测试编排用。"""
from __future__ import annotations

import copy
import json


class FakeClient:
    """按脚本依次返回消息；记录每次收到的 messages 快照。

    脚本元素：dict（直接返回）或 callable(messages)->dict。
    脚本耗尽仍被调用 → 抛 AssertionError（暴露多余调用）。
    """

    def __init__(self, script, model: str = "fake/test-model"):
        self.script = list(script)
        self.model = model
        self.on_delta = None
        self.last_timing = {"ttft": 0.01, "total": 0.02}
        self.calls: list = []

    def chat(self, messages: list, tools: list | None = None) -> dict:
        self.calls.append(copy.deepcopy(messages))
        if not self.script:
            raise AssertionError("FakeClient 脚本耗尽：出现计划外的 LLM 调用")
        item = self.script.pop(0)
        if callable(item):
            return copy.deepcopy(item(copy.deepcopy(messages)))
        return copy.deepcopy(item)


def assistant(text=None, tool_calls=None) -> dict:
    msg: dict = {"role": "assistant"}
    if text is not None:
        msg["content"] = text
    if tool_calls:
        msg["tool_calls"] = tool_calls
    return msg


def tool_call(name: str, args: dict, id: str = "call_1") -> dict:
    return {"id": id, "type": "function",
            "function": {"name": name,
                         "arguments": json.dumps(args, ensure_ascii=False)}}
