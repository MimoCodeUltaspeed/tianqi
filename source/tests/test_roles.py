"""roles 三角色编排测试。"""
from __future__ import annotations

from agent import evolve, roles as roles_mod
from agent.roles import (_parse_steps, _parse_verdict, load_prompt, plan,
                         run_task, supervise)
from agent.tools import ToolBox

from .fake import FakeClient, assistant, tool_call

FENCE = chr(96) * 3  # 代码块围栏，避免源码中出现反引号


def _no_lessons(tmp_path, monkeypatch):
    monkeypatch.setattr(evolve, "LESSONS_PATH", tmp_path / "lessons.json")


def test_parse_steps_json_array():
    assert _parse_steps('["a", "b"]') == ["a", "b"]


def test_parse_steps_fenced():
    text = FENCE + 'json\n["a"]\n' + FENCE
    assert _parse_steps(text) == ["a"]


def test_parse_steps_garbage_falls_back():
    assert _parse_steps("随便说说") == ["随便说说"]
    assert _parse_steps("") == []


def test_parse_steps_dicts():
    assert _parse_steps('[{"step": "做"}]') == ["做"]


def test_parse_verdict_ok():
    v = _parse_verdict('{"passed": true, "reason": "完成"}')
    assert v == {"passed": True, "reason": "完成"}


def test_parse_verdict_fail_and_garbage():
    assert _parse_verdict('{"passed": false, "reason": "缺验证"}')["passed"] is False
    v = _parse_verdict("nonsense")
    assert v["passed"] is False and "无法解析" in v["reason"]


def test_plan_calls_llm_and_parses(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([assistant('["步骤一", "步骤二"]')])
    steps = plan(client, "任务")
    assert steps == ["步骤一", "步骤二"]
    # 首次调用为 system 角色规划者提示词
    assert client.calls[0][0]["role"] == "system"
    assert "规划者" in client.calls[0][0]["content"]


def test_plan_with_feedback(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([assistant('["新步骤"]')])
    plan(client, "任务", feedback="缺验证")
    assert "验收未通过" in client.calls[0][1]["content"]


def test_supervise_parses(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([assistant('{"passed": false, "reason": "未完成"}')])
    v = supervise(client, "任务", [{"step": "s", "ok": False}])
    assert v["passed"] is False and v["reason"] == "未完成"


def test_run_task_fast_channel(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([
        assistant(tool_calls=[tool_call("finish", {"summary": "搞定"})]),
    ])
    result = run_task(client, ToolBox(tmp_path), "简单任务", fast=True)
    assert result["passed"] is True
    assert result["fast"] is True
    assert result["report"] == "搞定"
    assert result["rounds"] == 1
    assert len(client.calls) == 1  # 快速通道只调一次 LLM


def test_run_task_full_pass(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([
        assistant('["步骤一"]'),
        assistant(tool_calls=[tool_call("finish", {"summary": "步骤完成"})]),
        assistant('{"passed": true, "reason": "已完成"}'),
    ])
    result = run_task(client, ToolBox(tmp_path), "任务")
    assert result["passed"] is True
    assert result["rounds"] == 1
    assert result["steps"][0]["ok"] is True
    # 规划 / 执行 / 验收 三次调用
    assert len(client.calls) == 3


def test_run_task_rework_then_pass(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([
        assistant('["步骤一"]'),
        assistant(tool_calls=[tool_call("finish", {"summary": "done"})]),
        assistant('{"passed": false, "reason": "缺验证"}'),
        assistant('["步骤一", "补验证"]'),
        assistant(tool_calls=[tool_call("finish", {"summary": "done"})]),
        assistant(tool_calls=[tool_call("finish", {"summary": "验证通过"})]),
        assistant('{"passed": true, "reason": "通过"}'),
    ])
    result = run_task(client, ToolBox(tmp_path), "任务")
    assert result["passed"] is True
    assert result["rounds"] == 2
    # 第二轮计划应带反馈
    assert "缺验证" in client.calls[3][1]["content"]


def test_run_task_exhausted_rework(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([
        assistant('["步骤一"]'),
        assistant(tool_calls=[tool_call("finish", {"summary": "done"})]),
        assistant('{"passed": false, "reason": "仍未完成"}'),
    ])
    result = run_task(client, ToolBox(tmp_path), "任务", max_rework=0)
    assert result["passed"] is False
    assert result["report"] == "仍未完成"
    assert result["rounds"] == 1


def test_run_task_checkpoint_callback(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([
        assistant('["步骤一"]'),
        assistant(tool_calls=[tool_call("finish", {"summary": "done"})]),
        assistant('{"passed": true, "reason": "完成"}'),
    ])
    states = []
    result = run_task(client, ToolBox(tmp_path), "任务",
                      checkpoint_cb=states.append)
    assert result["passed"] is True
    # 计划后 1 次 + 步骤完成后 1 次（通过后不再写）
    assert len(states) == 2
    assert states[0]["steps"] == ["步骤一"]
    assert states[0]["results"] == []
    assert len(states[1]["results"]) == 1
    assert states[1]["task"] == "任务"
    assert states[1]["round"] == 0


def test_run_task_checkpoint_callback_exception_swallowed(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([
        assistant('["步骤一"]'),
        assistant(tool_calls=[tool_call("finish", {"summary": "done"})]),
        assistant('{"passed": true, "reason": "完成"}'),
    ])

    def bad_cb(_state):
        raise OSError("磁盘满")

    result = run_task(client, ToolBox(tmp_path), "任务", checkpoint_cb=bad_cb)
    assert result["passed"] is True  # 断点失败不影响任务


def test_run_task_resume_skips_done_steps(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    resume = {"task": "任务", "round": 0, "feedback": "",
              "steps": ["步骤一", "步骤二"],
              "results": [{"step": "步骤一", "ok": True, "output": "done"}]}
    client = FakeClient([
        assistant(tool_calls=[tool_call("finish", {"summary": "第二步完成"})]),
        assistant('{"passed": true, "reason": "通过"}'),
    ])
    result = run_task(client, ToolBox(tmp_path), "任务", resume_state=resume)
    assert result["passed"] is True
    assert len(result["steps"]) == 2
    # 计划调用被跳过：只有执行 + 验收两次 LLM 调用
    assert len(client.calls) == 2
    assert client.calls[0][-1]["content"] == "步骤二"


def test_run_task_resume_failed_round_replans(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    resume = {"task": "任务", "round": 1, "feedback": "缺验证",
              "steps": [], "results": []}
    client = FakeClient([
        assistant('["步骤一"]'),
        assistant(tool_calls=[tool_call("finish", {"summary": "done"})]),
        assistant('{"passed": true, "reason": "通过"}'),
    ])
    result = run_task(client, ToolBox(tmp_path), "任务",
                      resume_state=resume, max_rework=2)
    assert result["passed"] is True
    assert result["rounds"] == 2  # 从第 2 轮（0 起为 1）继续
    # 计划调用带上断点反馈
    assert "缺验证" in client.calls[0][1]["content"]


def test_prompts_require_test_evidence():
    from agent.roles import (EXECUTOR_SYSTEM, PLANNER_SYSTEM,
                             SUPERVISOR_SYSTEM)
    assert "run_tests" in PLANNER_SYSTEM    # 规划：代码任务必含测试步
    assert "run_tests" in EXECUTOR_SYSTEM   # 执行：优先用测试工具
    assert "exit=0" in SUPERVISOR_SYSTEM    # 验收：无证据不通过


def test_load_prompt_override(tmp_path, monkeypatch):
    monkeypatch.setattr(roles_mod, "PROMPTS_DIR", tmp_path)
    (tmp_path / "planner.md").write_text("覆盖版规划提示词", encoding="utf-8")
    assert load_prompt("planner", "默认") == "覆盖版规划提示词"
    assert load_prompt("executor", "默认") == "默认"  # 无覆盖文件
    (tmp_path / "empty.md").write_text("   ", encoding="utf-8")
    assert load_prompt("empty", "默认") == "默认"  # 空文件不覆盖


def test_plan_uses_prompt_override(tmp_path, monkeypatch):
    monkeypatch.setattr(roles_mod, "PROMPTS_DIR", tmp_path)
    (tmp_path / "planner.md").write_text("自定义规划者提示词", encoding="utf-8")
    _no_lessons(tmp_path, monkeypatch)
    client = FakeClient([assistant('["步骤一"]')])
    roles_mod.plan(client, "任务")
    assert client.calls[0][0]["content"] == "自定义规划者提示词"
