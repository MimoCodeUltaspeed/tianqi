"""loop.run_react 工具循环测试。"""
from __future__ import annotations

from agent.loop import LoopLimitError, run_react
from agent.tools import ToolBox

from .fake import FakeClient, assistant, tool_call


def _tool_msgs(msgs):
    return [m for m in msgs if m["role"] == "tool"]


def test_text_only_returns_content(tmp_path):
    client = FakeClient([assistant("你好")])
    out = run_react(client, [{"role": "user", "content": "hi"}], ToolBox(tmp_path))
    assert out == "你好"


def test_single_tool_then_finish(tmp_path):
    client = FakeClient([
        assistant(tool_calls=[tool_call(
            "write_file", {"path": "a.txt", "content": "x"})]),
        assistant(tool_calls=[tool_call("finish", {"summary": "完成"})]),
    ])
    msgs = [{"role": "user", "content": "写文件"}]
    out = run_react(client, msgs, ToolBox(tmp_path))
    assert out == "完成"
    assert (tmp_path / "a.txt").read_text(encoding="utf-8") == "x"
    tool_msgs = _tool_msgs(msgs)
    assert len(tool_msgs) == 1
    assert "已写入" in tool_msgs[0]["content"]
    assert tool_msgs[0]["tool_call_id"] == "call_1"


def test_unknown_tool_error_fed_back(tmp_path):
    client = FakeClient([
        assistant(tool_calls=[tool_call("no_such_tool", {})]),
        assistant(tool_calls=[tool_call("finish", {"summary": "ok"})]),
    ])
    msgs = [{"role": "user", "content": "x"}]
    out = run_react(client, msgs, ToolBox(tmp_path))
    assert out == "ok"
    tool_msgs = _tool_msgs(msgs)
    assert tool_msgs[0]["content"].startswith("ERROR:")
    assert "未知工具" in tool_msgs[0]["content"]


def test_invalid_json_arguments(tmp_path):
    client = FakeClient([
        {"role": "assistant", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "read_file", "arguments": "{bad json"}}]},
        assistant(tool_calls=[tool_call("finish", {"summary": "ok"})]),
    ])
    msgs = [{"role": "user", "content": "x"}]
    out = run_react(client, msgs, ToolBox(tmp_path))
    assert out == "ok"
    assert "arguments 不是合法 JSON" in _tool_msgs(msgs)[0]["content"]


def test_finish_arguments_must_be_object(tmp_path):
    client = FakeClient([
        {"role": "assistant", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "finish", "arguments": '"just a string"'}}]},
        assistant(tool_calls=[tool_call("finish", {"summary": "ok"})]),
    ])
    msgs = [{"role": "user", "content": "x"}]
    out = run_react(client, msgs, ToolBox(tmp_path))
    assert out == "ok"
    assert "arguments 不是合法 JSON" in _tool_msgs(msgs)[0]["content"]


def test_finish_stops_later_tools(tmp_path):
    client = FakeClient([
        assistant(tool_calls=[
            tool_call("write_file", {"path": "a.txt", "content": "1"}, id="c1"),
            tool_call("finish", {"summary": "done"}, id="c2"),
        ]),
    ])
    msgs = [{"role": "user", "content": "x"}]
    out = run_react(client, msgs, ToolBox(tmp_path))
    assert out == "done"
    tool_msgs = _tool_msgs(msgs)
    assert len(tool_msgs) == 1  # finish 本身不执行，只执行它之前的前缀
    assert (tmp_path / "a.txt").exists()


def test_parallel_results_keep_order(tmp_path):
    (tmp_path / "b.txt").write_text("BB", encoding="utf-8")
    client = FakeClient([
        assistant(tool_calls=[
            tool_call("list_dir", {"path": "."}, id="c1"),
            tool_call("read_file", {"path": "b.txt"}, id="c2"),
        ]),
        assistant(tool_calls=[tool_call("finish", {"summary": "ok"})]),
    ])
    msgs = [{"role": "user", "content": "x"}]
    run_react(client, msgs, ToolBox(tmp_path))
    tool_msgs = _tool_msgs(msgs)
    assert tool_msgs[0]["tool_call_id"] == "c1"
    assert "b.txt" in tool_msgs[0]["content"]
    assert tool_msgs[1]["tool_call_id"] == "c2"
    assert "BB" in tool_msgs[1]["content"]


def test_loop_limit_raises(tmp_path):
    tc = [tool_call("list_dir", {"path": "."})]
    client = FakeClient([assistant(tool_calls=tc), assistant(tool_calls=tc)])
    msgs = [{"role": "user", "content": "x"}]
    try:
        run_react(client, msgs, ToolBox(tmp_path), max_rounds=2)
    except LoopLimitError as e:
        assert "2" in str(e)
    else:
        raise AssertionError("未抛出 LoopLimitError")


def test_events_order(tmp_path):
    events = []
    client = FakeClient([
        assistant(tool_calls=[tool_call(
            "write_file", {"path": "a.txt", "content": "1"})]),
        assistant(tool_calls=[tool_call("finish", {"summary": "done"})]),
    ])
    run_react(client, [{"role": "user", "content": "x"}], ToolBox(tmp_path),
              on_event=lambda k, t: events.append((k, t)))
    kinds = [k for k, _ in events]
    assert "timing" in kinds          # FakeClient 有 last_timing → 必发
    assert "tool" in kinds
    assert "executor" in kinds
    assert kinds.index("tool") < kinds.index("executor")  # 先报工具再报完成


def test_usage_event_emitted(tmp_path):
    events = []
    client = FakeClient([assistant("ok")])
    client.last_usage = {"prompt_tokens": 7, "completion_tokens": 3,
                         "total_tokens": 10, "source": "api"}
    run_react(client, [{"role": "user", "content": "x"}], ToolBox(tmp_path),
              on_event=lambda k, t: events.append((k, t)))
    usage = [t for k, t in events if k == "usage"]
    assert usage, "有 last_usage 时必须发 usage 事件"
    assert "prompt=7" in usage[0] and "completion=3" in usage[0]
    assert "API" in usage[0]


def test_usage_event_absent_is_skipped(tmp_path):
    events = []
    client = FakeClient([assistant("ok")])  # FakeClient 无 last_usage
    run_react(client, [{"role": "user", "content": "x"}], ToolBox(tmp_path),
              on_event=lambda k, t: events.append((k, t)))
    assert not [k for k, _ in events if k == "usage"]
