"""天启 V2.0 · 深度研究模式：多步联网调研 → Markdown 报告。

流程：模型按「拆解子问题 → web_search 多角度检索 → web_fetch 精读 → 交叉验证 → 成稿」
自主完成调研，最终输出一份完整 Markdown 报告，并保存到工作目录 `研究-<主题>-<时间>.md`。

- 只开放只读联网工具（web_search / web_fetch），不触碰文件写入与命令执行
- 联网工具在本模式内免逐条人工确认（用户主动发起研究即视为授权只读联网）
- 达到轮次上限时保留阶段性发现并如实说明
"""
from __future__ import annotations

import re
from pathlib import Path

from . import permissions
from .loop import LoopLimitError, run_react

RESEARCH_SYSTEM = (
    "你是天启深度研究员。针对用户给出的主题，完成多步联网调研并输出一份可直接发布的中文 Markdown 报告。"
    "工作要求：1) 先在心里拆解 3~5 个关键子问题；2) 多次调用 web_search 从不同角度检索，"
    "必要时用 web_fetch 精读权威页面；3) 交叉验证关键数据，区分事实与推测，绝不编造来源；"
    "4) 报告结构：一级标题、摘要（3~5 条要点）、正文分节（含小标题与表格/列表）、风险与局限、"
    "参考资料（列出真实 URL）。最终回复只输出报告正文 Markdown，不要描述你的调研过程。"
)

RESEARCH_TOOL_NAMES = frozenset({"web_search", "web_fetch"})


def research_tools(workdir, client=None):
    """研究专用 ToolBox：仅 web_search / web_fetch，只读联网免人工确认。"""
    from .tools import ToolBox

    policy = permissions.Policy({"mode": "safe", "confirm_net": False, "deny": []})
    return ToolBox(workdir, policy=policy, client=client, allowed=RESEARCH_TOOL_NAMES)


def build_research_messages(topic: str, effort: str | None = None) -> list:
    from .effort import effort_hint

    topic = str(topic or "").strip()
    system = RESEARCH_SYSTEM
    hint = effort_hint(effort)
    if hint:
        system += "\n\n" + hint
    return [
        {"role": "system", "content": system},
        {"role": "user",
         "content": f"研究主题：{topic}\n\n请开始调研并输出完整 Markdown 报告（含参考资料）。"},
    ]


def ensure_report_markdown(report: str, topic: str) -> str:
    """规范化报告：去掉整体包裹的代码围栏；确保有一级标题。"""
    text = str(report or "").strip()
    m = re.match(r"^```(?:markdown|md)?\s*\n([\s\S]*?)\n```\s*$", text)
    if m:
        text = m.group(1).strip()
    if text and not text.lstrip().startswith("#"):
        text = f"# {topic}\n\n{text}"
    return text.rstrip() + "\n" if text else ""


def _slug(topic: str, max_len: int = 24) -> str:
    s = re.sub(r'[\\/:*?"<>|\s]+', "-", str(topic or "").strip())
    s = re.sub(r"-+", "-", s).strip("-")
    return (s or "未命名")[:max_len].strip("-") or "未命名"


def save_report(workdir, topic: str, markdown: str) -> str:
    """把报告写到工作目录 `研究-<slug>-<YYYYmmdd-HHMM>.md`，重名自动加序号。"""
    import datetime as _dt

    root = Path(workdir).resolve()
    root.mkdir(parents=True, exist_ok=True)
    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M")
    base = f"研究-{_slug(topic)}-{stamp}"
    path = root / f"{base}.md"
    n = 2
    while path.exists():
        path = root / f"{base}-{n}.md"
        n += 1
    path.write_text(markdown, encoding="utf-8")
    return str(path)


def run_research(client, workdir, topic: str, max_rounds: int = 8,
                 on_event=None, on_delta=None, cancel=None, effort=None) -> dict:
    """执行一次深度研究，返回 {ok, topic, report, file, error}。

    - cancel：threading.Event；置位后在下一轮流式增量/模型调用前抛 Cancelled（由调用方处理）
    - effort：推理强度档位（Low/Medium/High/Max/Ultra）→ 追加到研究系统提示
    - 模型无工具调用时返回的文本即报告；LoopLimitError 时取最后一条阶段性文本并标注 error
    """
    topic = str(topic or "").strip()
    if not topic:
        return {"ok": False, "topic": "", "report": "", "file": "", "error": "研究主题不能为空"}
    tools = research_tools(workdir, client)
    messages = build_research_messages(topic, effort=effort)
    prev_delta = getattr(client, "on_delta", None)
    if on_delta is not None:
        client.on_delta = on_delta
    report = ""
    error = ""
    try:
        if cancel is not None and cancel.is_set():
            raise _cancelled_type()()
        report = run_react(client, messages, tools, max_rounds=max_rounds, on_event=on_event)
    except LoopLimitError:
        error = f"达到研究轮次上限（{max_rounds} 轮），以下为阶段性发现"
        for m in reversed(messages):
            if (isinstance(m, dict) and m.get("role") == "assistant"
                    and str(m.get("content") or "").strip()):
                report = str(m["content"])
                break
    except Exception as e:
        if type(e).__name__ == "Cancelled":
            raise
        error = str(e)
    finally:
        if on_delta is not None:
            client.on_delta = prev_delta
        try:
            tools.close_all()
        except Exception:
            pass
    if not str(report or "").strip():
        return {"ok": False, "topic": topic, "report": "", "file": "", "error": error or "未生成报告"}
    md = ensure_report_markdown(report, topic)
    try:
        file = save_report(workdir, topic, md)
    except OSError as e:
        return {"ok": False, "topic": topic, "report": md, "file": "", "error": f"报告保存失败：{e}"}
    return {"ok": not error, "topic": topic, "report": md, "file": file, "error": error}


def _cancelled_type():
    """延迟引用桌面端的 Cancelled（避免模块循环依赖）；独立运行时退回内置异常。"""
    try:
        from .desktop import Cancelled
        return Cancelled
    except Exception:
        class _Cancelled(Exception):
            pass
        return _Cancelled
