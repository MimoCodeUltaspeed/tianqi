"""天启 V1.0 — ReAct 工具循环。"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor


class LoopLimitError(Exception):
    """达到单步最大工具轮次。"""


def emit_timing(client, on_event) -> None:
    """读取 client.last_timing/last_usage 发 timing/usage 事件；缺属性则跳过。"""
    t = getattr(client, "last_timing", None)
    if t and on_event:
        on_event("timing",
                 f"llm ttft={t['ttft']:.2f}s total={t['total']:.2f}s")
    u = getattr(client, "last_usage", None)
    if u and on_event:
        src = "API" if u.get("source") == "api" else "估算"
        on_event("usage",
                 f"prompt={u.get('prompt_tokens', 0)} "
                 f"completion={u.get('completion_tokens', 0)} "
                 f"total={u.get('total_tokens', 0)}（{src}）")


def run_react(client, messages: list, tools, max_rounds: int = 20,
              on_event=None) -> str:
    """在 messages 上运行工具循环（原地追加消息），返回最终文本。

    - 模型调用 finish → 立即返回 summary
    - 模型不带 tool_calls 返回文本 → 返回 content
    - 工具失败 → 以 "ERROR: ..." 回喂，继续循环
    - 超过 max_rounds → 抛 LoopLimitError
    """
    schemas = tools.schemas()
    for _ in range(max_rounds):
        message = client.chat(messages, tools=schemas)
        emit_timing(client, on_event)
        messages.append(message)
        tool_calls = message.get("tool_calls") or []
        if not tool_calls:
            return message.get("content") or ""

        # 预解析：定位首个合法 finish，并解析各调用参数
        parsed = []  # (call, name, args|None, err|None)
        finish_at = None
        for call in tool_calls:
            fn = call.get("function") or {}
            name = fn.get("name", "")
            try:
                args = json.loads(fn.get("arguments") or "{}")
                if not isinstance(args, dict):
                    raise ValueError("arguments 不是对象")
            except (ValueError, TypeError):
                parsed.append((call, name, None,
                               "ERROR: arguments 不是合法 JSON 对象"))
                continue
            parsed.append((call, name, args, None))
            if name == "finish" and finish_at is None:
                finish_at = len(parsed) - 1

        stop = finish_at if finish_at is not None else len(parsed)
        prefix = parsed[:stop]

        def _worker(item):
            _call, name, args, err = item
            if err:
                return err
            try:
                return tools.execute(name, args)
            except Exception as e:  # 工具错误回喂，不中断
                return f"ERROR: {e}"

        # 事件与 V1.0 一致：仅解析成功的调用发 tool 事件（执行前）
        for _call, _name, _args, err in prefix:
            if err is None and on_event:
                on_event("tool", _name)

        if prefix:
            if len(prefix) == 1:
                results = [_worker(prefix[0])]
            else:
                with ThreadPoolExecutor(
                        max_workers=min(4, len(prefix))) as pool:
                    # map 保持提交顺序 = 原始 tool_calls 顺序
                    results = list(pool.map(_worker, prefix))
            for (call, _n, _a, _e), result in zip(prefix, results):
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": result,
                })

        if finish_at is not None:
            call, _name, args, err = parsed[finish_at]
            if err:
                # finish 参数非法：按 V1.0 回喂 ERROR 并继续下一轮
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id", ""),
                    "content": err,
                })
                continue
            summary = str(args.get("summary", ""))
            if on_event:
                on_event("executor", f"finish: {summary}")
            return summary
    raise LoopLimitError(f"达到单步最大轮次 {max_rounds}，停止")
