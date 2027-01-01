"""子代理委派：独立上下文执行子任务（P3 多智能体）。

- delegate 工具在工具循环内启动子代理：独立消息历史、工具子集、结果回传
- 子代理复用同一个 LLM 客户端（经 QuietClient 隔离流式回调，避免并发串扰）
- 嵌套深度由 ToolBox.depth 传递（线程安全），MAX_DEPTH 限制递归委派
"""
from __future__ import annotations

import threading

from .loop import LoopLimitError, run_react

MAX_DEPTH = 1

SUBAGENT_SYSTEM = (
    "你是天启的子代理（SubAgent），负责完成被委派的单个子任务。"
    "先用 search/read 摸清现状，再用 write_file/replace 修改，最后 run_command 验证。"
    "遇到 ERROR：分析原因自我修正后重试。"
    "完成时调用 finish，summary 用一两句中文说清结果与关键证据；"
    "不得虚构未执行的结果。"
)

_stream_lock = threading.Lock()


class DelegateError(Exception):
    """委派失败，由 tools 转成 ERROR 回喂 LLM。"""


class QuietClient:
    """包裹 LLM 客户端：子代理调用期间挂起流式回调，调用后恢复。"""

    def __init__(self, inner):
        self._inner = inner
        self.model = getattr(inner, "model", "")
        self.on_delta = None
        self.last_timing = None
        self.last_usage = None

    def chat(self, messages, tools=None):
        with _stream_lock:
            saved = getattr(self._inner, "on_delta", None)
            self._inner.on_delta = None
            try:
                msg = self._inner.chat(messages, tools=tools)
                self.last_timing = getattr(self._inner, "last_timing", None)
                self.last_usage = getattr(self._inner, "last_usage", None)
                return msg
            finally:
                self._inner.on_delta = saved


def run_subagent(client, tools, task: str, max_rounds: int = 15,
                 on_event=None) -> dict:
    """在独立上下文中执行子任务，返回 {ok, output}。

    - 正常完成 → {"ok": True, "output": 最终文本}
    - 轮次耗尽/内部异常 → {"ok": False, "output": 原因}（回喂主循环，不抛）
    """
    if not str(task or "").strip():
        raise DelegateError("子任务描述为空")
    try:
        quiet = client if isinstance(client, QuietClient) else QuietClient(client)
        messages = [
            {"role": "system", "content": SUBAGENT_SYSTEM},
            {"role": "user", "content": task},
        ]
        out = run_react(quiet, messages, tools, max_rounds=max_rounds,
                        on_event=on_event)
        return {"ok": True, "output": out}
    except LoopLimitError as e:
        return {"ok": False, "output": str(e)}
    except DelegateError:
        raise
    except Exception as e:  # 子代理内部错误 → 回喂，不炸主循环
        return {"ok": False, "output": f"子代理错误：{e}"}
