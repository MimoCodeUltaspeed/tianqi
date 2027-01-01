"""天启 V1.0 — 三角色编排：Planner → Executor（逐步 ReAct）→ Supervisor 验收。"""

from __future__ import annotations

import json
from pathlib import Path

from .evolve import with_lessons
from .loop import LoopLimitError, emit_timing, run_react

PROMPTS_DIR = Path.home() / ".tianqi" / "prompts"


def load_prompt(name: str, default: str) -> str:
    """~/.tianqi/prompts/<name>.md 存在则覆盖默认提示词（用户定制/自迭代落地）。"""
    try:
        p = Path(PROMPTS_DIR) / f"{name}.md"
        if p.is_file():
            text = p.read_text(encoding="utf-8").strip()
            if text:
                return text
    except OSError:
        pass
    return default


PLANNER_SYSTEM = (
    "你是天启的规划者（Planner）。把用户任务拆成有序、可执行的步骤。"
    "只输出一个严格 JSON 字符串数组，不要解释、不要 Markdown 代码块。"
    '示例：["读取 main.py", "修复其中的 bug 并保存", "运行 python main.py 验证"]'
    "涉及代码修改的任务，计划必须包含「编写或更新测试并运行（优先用 "
    "run_tests 工具，要求通过）」的验证步骤；没有测试的项目先补最小测试。"
)

EXECUTOR_SYSTEM = (
    "你是天启的执行者（Executor）。用提供的工具完成给定步骤："
    "先 search/read 摸清现状，再 write_file/replace 修改，最后 run_command 验证；"
    "有测试时优先用 run_tests 工具跑测试，以 exit=0 为通过标准。"
    "遇到工具返回的 ERROR：分析原因并自我修正后重试。"
    "步骤完成时调用 finish 工具，summary 写成给用户的简短中文回复"
    "（像朋友聊天一样自然，一两句话说清结果即可，不要罗列验证步骤、命令名和文件路径细节）；"
    "不得虚构未执行的结果。"
)

SUPERVISOR_SYSTEM = (
    "你是天启的验收者（Supervisor）。对照任务目标审查执行记录，判断是否完成。"
    '只输出严格 JSON：{"passed": true, "reason": "一句话依据"} 或 '
    '{"passed": false, "reason": "未完成的具体原因"}，不要 Markdown。'
    "涉及代码修改的任务：执行记录必须有测试运行通过的证据（exit=0），"
    "缺失则判未通过并在 reason 写明缺什么证据。"
)


def _strip_fence(text: str) -> str:
    s = text.strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s.startswith("json") or s.startswith("JSON"):
            s = s[4:]
        s = s.strip()
    return s


def _parse_steps(text: str) -> list:
    s = _strip_fence(text)
    try:
        data = json.loads(s)
    except json.JSONDecodeError:
        return [text.strip()] if text.strip() else []
    if isinstance(data, list):
        steps = []
        for item in data:
            if isinstance(item, str) and item.strip():
                steps.append(item.strip())
            elif isinstance(item, dict) and str(item.get("step", "")).strip():
                steps.append(str(item["step"]).strip())
        if steps:
            return steps
    return [text.strip()] if text.strip() else []


def _parse_verdict(text: str) -> dict:
    s = _strip_fence(text)
    try:
        data = json.loads(s)
    except json.JSONDecodeError:
        data = None
    if isinstance(data, dict) and "passed" in data:
        return {"passed": bool(data["passed"]), "reason": str(data.get("reason", ""))}
    return {"passed": False, "reason": f"验收输出无法解析：{text[:300]}"}


def _emit(on_event, role: str, text: str) -> None:
    if on_event:
        on_event(role, text)


def plan(client, task: str, feedback: str = "", on_event=None) -> list:
    user = f"任务：{task}"
    if feedback:
        user += (
            f"\n上一轮验收未通过，原因：{feedback}\n"
            "请针对该原因修正计划（可增补验证步骤）。"
        )
    _emit(on_event, "planner", "思考中…")
    message = client.chat([
        {"role": "system",
         "content": with_lessons(load_prompt("planner", PLANNER_SYSTEM),
                                 query=user)},
        {"role": "user", "content": user},
    ])
    emit_timing(client, on_event)
    steps = _parse_steps(message.get("content") or "")
    _emit(on_event, "planner", f"计划 {len(steps)} 步")
    return steps


def execute_step(client, tools, step: str, max_rounds: int = 20,
                 on_event=None) -> dict:
    _emit(on_event, "executor", f"执行：{step}")
    messages = [
        {"role": "system",
         "content": with_lessons(load_prompt("executor", EXECUTOR_SYSTEM),
                                 query=step)},
        {"role": "user", "content": step},
    ]
    try:
        out = run_react(client, messages, tools, max_rounds=max_rounds,
                        on_event=on_event)
        return {"step": step, "ok": True, "output": out}
    except LoopLimitError as e:
        return {"step": step, "ok": False, "output": str(e)}


def supervise(client, task: str, results: list, on_event=None) -> dict:
    user = (
        f"任务：{task}\n"
        f"执行记录：{json.dumps(results, ensure_ascii=False)}\n"
        "请验收。"
    )
    _emit(on_event, "supervisor", "验收中…")
    message = client.chat([
        {"role": "system",
         "content": with_lessons(load_prompt("supervisor", SUPERVISOR_SYSTEM),
                                 query=task)},
        {"role": "user", "content": user},
    ])
    emit_timing(client, on_event)
    verdict = _parse_verdict(message.get("content") or "")
    _emit(on_event, "supervisor",
          "通过" if verdict["passed"] else f"未通过：{verdict['reason']}")
    return verdict


def run_task(client, tools, task: str, max_rework: int = 2,
             max_rounds: int = 20, on_event=None, fast: bool = False,
             checkpoint_cb=None, resume_state=None) -> dict:
    """执行任务。验收未过 → 带反馈回到 planner，最多 max_rework 轮返工。

    fast=True：快速通道（简单任务）——跳过 planner/supervisor 两次 LLM 调用，
    整个任务作为单步直接执行，墙钟约减半。
    checkpoint_cb(state)：计划生成/每步完成/验收未过时回调，用于断点落盘；
        回调抛异常不阻塞任务。
    resume_state：断点状态（checkpoint.load() 结果），跳过已完成步骤续跑。
    """
    if fast:
        _emit(on_event, "planner", "计划 1 步（快速通道）")
        result = execute_step(client, tools, task, max_rounds=max_rounds,
                              on_event=on_event)
        return {"passed": result["ok"], "steps": [result],
                "report": result["output"], "rounds": 1, "fast": True}
    feedback = ""
    results: list = []
    steps: list = []
    start_round = 0
    if resume_state and (resume_state.get("steps")
                         or resume_state.get("feedback")):
        feedback = str(resume_state.get("feedback") or "")
        steps = list(resume_state.get("steps") or [])
        results = list(resume_state.get("results") or [])
        start_round = int(resume_state.get("round") or 0)
        _emit(on_event, "planner",
              f"断点续跑：第 {start_round + 1} 轮，"
              f"已完成 {len(results)}/{len(steps)} 步")

    def _ckpt() -> None:
        if checkpoint_cb:
            try:
                # 快照拷贝：回调持有后，后续 append 不得污染已保存状态
                checkpoint_cb({"task": task, "round": round_i,
                               "feedback": feedback,
                               "steps": list(steps),
                               "results": list(results)})
            except Exception:
                pass  # 断点失败不阻塞任务

    for round_i in range(start_round, max_rework + 1):
        if not steps:
            steps = plan(client, task, feedback=feedback, on_event=on_event)
            results = []
            _ckpt()
        for step in steps[len(results):]:
            results.append(execute_step(client, tools, step,
                                        max_rounds=max_rounds,
                                        on_event=on_event))
            _ckpt()
        verdict = supervise(client, task, results, on_event=on_event)
        if verdict["passed"]:
            return {"passed": True, "steps": results,
                    "report": verdict["reason"], "rounds": round_i + 1}
        feedback = verdict["reason"]
        steps = []
        results = []
        _ckpt()
    return {"passed": False, "steps": results, "report": feedback,
            "rounds": max_rework + 1}
