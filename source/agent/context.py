"""天启上下文内核：token 估算、历史压缩、工具输出裁剪。

压缩策略（逐级，保证 system 与最近消息永远保留）：
  0. 预算内 → 原样返回
  1. 截断较老的 tool 消息输出（保头尾 + 占位说明）
  2. 中间段合并为一条摘要（summarizer 可用 LLM；失败则确定性拼接）
  3. 仍超预算 → 从最老的近期消息往后丢（至少保留 system + 摘要 + 最后一条）
"""
from __future__ import annotations

import json

# ── 上下文预算（128K 窗口：GLM-4.7 / MiMo / DeepSeek 同级） ──
# 窗口 = 输入 + 输出：预留 8K 给模型回复，输入预算 120K。
# 估算按「1 汉字≈1 token」偏保守，120K 之外仍有安全余量，不会撞模型上限。
CONTEXT_WINDOW = 128_000
OUTPUT_RESERVE = 8_000
DEFAULT_BUDGET = CONTEXT_WINDOW - OUTPUT_RESERVE   # 120_000 输入预算
DEFAULT_KEEP_RECENT = 48_000   # 压缩时「最近段」保底额度（老对话进摘要）
TOOL_KEEP_CHARS = 1200         # 超预算后老工具输出保留字符数
SUMMARY_MAX_CHARS = 4000

# 近似按“1 个 CJK/全角字符 ≈ 1 token，4 个 ASCII ≈ 1 token”估算
_CJK_RANGES = (
    (0x2E80, 0x9FFF),   # CJK 部首、汉字、假名、谚文
    (0x3000, 0x303F),   # CJK 标点
    (0xAC00, 0xD7AF),   # 谚文字母
    (0xFF00, 0xFFEF),   # 全角字符
    (0x20000, 0x2FA1F), # 扩展区汉字
)


def estimate_tokens(text) -> int:
    """粗估 token 数（CJK 1字≈1token，ASCII 4字符≈1token）。"""
    if not text:
        return 0
    cjk = other = 0
    for ch in str(text):
        o = ord(ch)
        if any(a <= o <= b for a, b in _CJK_RANGES):
            cjk += 1
        else:
            other += 1
    return cjk + (other + 3) // 4


def estimate_messages(messages) -> int:
    """估算消息列表的 token 占用（含每条 4 token 的消息开销）。"""
    total = 0
    for m in messages:
        total += 4
        c = m.get("content")
        if isinstance(c, list):  # 多模态：文本部件累加 + 图片固定开销
            for part in c:
                if not isinstance(part, dict):
                    continue
                if part.get("type") == "text":
                    total += estimate_tokens(str(part.get("text") or ""))
                elif part.get("type") == "image_url":
                    total += 765  # 图片 token 通用估算
        else:
            total += estimate_tokens(str(c or ""))
        tc = m.get("tool_calls")
        if tc:
            # tool_calls 的 JSON 体积按一半计
            total += estimate_tokens(json.dumps(tc, ensure_ascii=False)) // 2
    return total


def _truncate_tool_content(content: str, keep: int = TOOL_KEEP_CHARS) -> str:
    if len(content) <= keep:
        return content
    head = content[: keep // 2]
    tail = content[-(keep - keep // 2):]
    return (f"{head}\n…（历史工具输出已压缩，原长 {len(content)} 字符）\n"
            f"{tail}")


def _deterministic_summary(messages) -> str:
    """无 LLM 时的确定性摘要：每条取角色 + 首行片段。"""
    parts = []
    for m in messages:
        role = m.get("role", "?")
        content = str(m.get("content") or "").replace("\n", " ").strip()
        if content:
            parts.append(f"{role}: {content[:120]}")
        elif m.get("tool_calls"):
            parts.append(f"{role}: [调用工具]")
    text = "\n".join(parts)
    if len(text) > SUMMARY_MAX_CHARS:
        text = text[:SUMMARY_MAX_CHARS] + "…"
    return text or "（无内容）"


def compress(messages, budget: int = DEFAULT_BUDGET,
             keep_recent: int = DEFAULT_KEEP_RECENT,
             summarizer=None) -> list:
    """把 messages 压到 budget 个 token 以内，返回新列表（不修改入参）。

    summarizer: 可选 callable(list[dict]) -> str，用于阶段 2 的 LLM 摘要；
    抛异常或返回空则回退确定性摘要。最近一条消息即使超预算也保留。
    """
    out = [dict(m) for m in messages]
    if not out or estimate_messages(out) <= budget:
        return out

    # 阶段 1：截断较老的 tool 输出
    for i, m in enumerate(out):
        if estimate_messages(out) <= budget:
            return out
        if m.get("role") == "tool":
            c = str(m.get("content") or "")
            if len(c) > TOOL_KEEP_CHARS:
                out[i] = {**m, "content": _truncate_tool_content(c)}
    if estimate_messages(out) <= budget:
        return out

    # 阶段 2：拆 system / 中间段 / 最近段
    has_system = bool(out) and out[0].get("role") == "system"
    body = out[1:] if has_system else out
    if not body:
        return out
    recent_rev: list = []
    tokens = 0
    for m in reversed(body):
        t = estimate_messages([m])
        if recent_rev and tokens + t > keep_recent:
            break
        recent_rev.append(m)
        tokens += t
    recent = list(reversed(recent_rev))
    middle = body[: len(body) - len(recent)]
    if not middle:
        # 整个 body 都进了最近段 → 摘要“除最后一条外”的部分
        middle = body[:-1]
        recent = [body[-1]]
        if not middle:
            return out  # 只有一条消息，无法压缩

    text = None
    if summarizer is not None:
        try:
            text = summarizer(middle)
        except Exception:
            text = None
    if not text:
        text = _deterministic_summary(middle)
    cap = max(100, budget // 2)
    if len(text) > cap:
        text = text[:cap] + "…"
    summary_msg = {"role": "user",
                   "content": "【早期对话自动压缩摘要】\n" + text}

    sys_part = [out[0]] if has_system else []
    result = sys_part + [summary_msg] + recent

    # 阶段 3：仍超预算 → 从最老的近期消息往后丢
    floor = len(sys_part) + 2  # system? + 摘要 + 最后一条
    while estimate_messages(result) > budget and len(result) > floor:
        result.pop(len(sys_part) + 1)
    return result
