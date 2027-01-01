"""delegate 子代理委派测试（P3 多智能体）。"""
from __future__ import annotations

import pytest

from agent.delegate import DelegateError, QuietClient, run_subagent
from agent.loop import run_react
from agent.tools import ALL_TOOL_NAMES, ToolBox, ToolError

from .fake import FakeClient, assistant, tool_call


def test_all_tool_names_matches_schemas(tmp_path):
    names = {s["function"]["name"] for s in ToolBox(tmp_path).schemas()}
    assert names == set(ALL_TOOL_NAMES)  # 常量与 schema 同步


def test_delegate_without_client(tmp_path):
    box = ToolBox(tmp_path)
    with pytest.raises(ToolError, match="LLM 客户端"):
        box.execute("delegate", {"task": "x"})


def test_delegate_via_loop(tmp_path):
    def script(messages):
        last = str(messages[-1].get("content") or "")
        if "子任务A" in last:  # 子代理上下文
            return assistant(tool_calls=[tool_call("finish",
                                                  {"summary": "A完成"})])
        return assistant(tool_calls=[tool_call("delegate",
                                              {"task": "子任务A"})])

    client = FakeClient([script, script, assistant("全部完成")])
    box = ToolBox(tmp_path, client=client)
    msgs = [{"role": "user", "content": "请委派子任务"}]
    out = run_react(client, msgs, box)
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    assert len(tool_msgs) == 1
    assert "子代理返回（成功）" in tool_msgs[0]["content"]
    assert "A完成" in tool_msgs[0]["content"]
    assert out == "全部完成"


def test_delegate_parallel(tmp_path):
    def main_script(messages):
        return assistant(tool_calls=[
            tool_call("delegate", {"task": "子任务A"}, id="c1"),
            tool_call("delegate", {"task": "子任务B"}, id="c2"),
        ])

    def sub_script(messages):
        last = str(messages[-1].get("content") or "")
        summary = "A完成" if "子任务A" in last else "B完成"
        return assistant(tool_calls=[tool_call("finish", {"summary": summary})])

    client = FakeClient([main_script, sub_script, sub_script,
                         assistant("并行完成")])
    box = ToolBox(tmp_path, client=client)
    msgs = [{"role": "user", "content": "并行委派"}]
    out = run_react(client, msgs, box)
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    assert len(tool_msgs) == 2
    # pool.map 保持提交顺序：c1→子任务A、c2→子任务B
    assert tool_msgs[0]["tool_call_id"] == "c1"
    assert "A完成" in tool_msgs[0]["content"]
    assert tool_msgs[1]["tool_call_id"] == "c2"
    assert "B完成" in tool_msgs[1]["content"]
    assert out == "并行完成"


def test_delegate_nesting_blocked_by_depth(tmp_path):
    # 子代理（depth=1）内再委派 → 深度超限 → ERROR 回喂后收尾，不崩溃
    def sub_script(messages):
        # 子代理第一轮：尝试嵌套委派（应被深度门禁拒绝）
        assert not [m for m in messages if m.get("role") == "tool"]
        return assistant(tool_calls=[tool_call("delegate",
                                              {"task": "嵌套"})])

    client = FakeClient([
        assistant(tool_calls=[tool_call("delegate", {"task": "外层"})]),
        sub_script,  # 子代理第 1 轮：嵌套委派 → ERROR 回喂
        assistant(tool_calls=[tool_call("finish",
                                       {"summary": "到顶为止"})]),  # 子代理第 2 轮
        assistant("外层完成"),  # 主循环收尾
    ])
    box = ToolBox(tmp_path, client=client)
    msgs = [{"role": "user", "content": "x"}]
    out = run_react(client, msgs, box)
    assert out == "外层完成"
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    assert "到顶为止" in tool_msgs[0]["content"]


def test_delegate_depth_direct(tmp_path):
    box = ToolBox(tmp_path, client=FakeClient([]), depth=1)
    with pytest.raises(ToolError, match="嵌套委派深度"):
        box.execute("delegate", {"task": "x"})


def test_delegate_subset_validation(tmp_path):
    box = ToolBox(tmp_path, client=FakeClient([]))
    with pytest.raises(ToolError, match="未知工具子集"):
        box.execute("delegate", {"task": "x", "tools": ["nope"]})
    with pytest.raises(ToolError, match="task"):
        box.execute("delegate", {"task": "  "})


def test_toolbox_allowed_filter(tmp_path):
    box = ToolBox(tmp_path, allowed=frozenset({"read_file"}))
    names = {s["function"]["name"] for s in box.schemas()}
    assert names == {"read_file", "finish"}  # finish 恒保留
    with pytest.raises(ToolError, match="不允许"):
        box.execute("write_file", {"path": "a", "content": "x"})
    (tmp_path / "a").write_text("ok", encoding="utf-8")
    assert box.execute("read_file", {"path": "a"}) == "ok"


def test_quiet_client_restores_stream():
    inner = FakeClient([assistant("hi")])
    inner.on_delta = "ORIG"
    q = QuietClient(inner)
    q.on_delta = None
    msg = q.chat([{"role": "user", "content": "x"}])
    assert msg["content"] == "hi"
    assert inner.on_delta == "ORIG"   # 调用后恢复共享回调
    assert q.last_timing is not None  # 计时透传


def test_run_subagent_loop_limit(tmp_path):
    client = FakeClient([assistant(tool_calls=[tool_call("list_dir",
                                                        {"path": "."})])] * 3)
    box = ToolBox(tmp_path)
    result = run_subagent(client, box, "任务", max_rounds=2)
    assert result["ok"] is False
    assert "轮次" in result["output"]


def test_run_subagent_client_error(tmp_path):
    client = FakeClient([])  # 脚本耗尽 → 内部异常 → 回喂不炸
    box = ToolBox(tmp_path)
    result = run_subagent(client, box, "任务")
    assert result["ok"] is False
    assert "子代理错误" in result["output"]


def test_run_subagent_empty_task(tmp_path):
    with pytest.raises(DelegateError):
        run_subagent(FakeClient([]), ToolBox(tmp_path), "  ")
