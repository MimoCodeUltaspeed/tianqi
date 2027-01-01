"""V2.0 深度研究模块测试（零网络：假客户端 + 假工具）。"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from agent import research as rs


class _FakeTools:
    def __init__(self):
        self.calls = []
        self.closed = False

    def schemas(self):
        return [{"type": "function",
                 "function": {"name": "web_search",
                              "parameters": {"type": "object", "properties": {}}}}]

    def execute(self, name, args):
        self.calls.append((name, args))
        if name == "web_search":
            return "“测试”的搜索结果：\n1. 资料A https://a.example/1\n2. 资料B https://b.example/2"
        if name == "web_fetch":
            return "精读内容：事实一；数据 42%。"
        raise AssertionError("unexpected tool " + name)

    def close_all(self):
        self.closed = True


class _FakeClient:
    def __init__(self, replies):
        self._replies = list(replies)
        self.sent = []
        self.on_delta = None

    def chat(self, messages, tools=None):
        self.sent.append([dict(m) for m in messages])
        idx = min(len(self.sent) - 1, len(self._replies) - 1)
        return self._replies[idx]


def _tool_call(name, args, cid="c1"):
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": cid, "type": "function",
         "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}]}


def test_research_messages_and_system():
    msgs = rs.build_research_messages("AI 芯片市场")
    assert msgs[0]["role"] == "system" and "深度研究员" in msgs[0]["content"]
    assert "AI 芯片市场" in msgs[1]["content"]
    assert "web_search" in msgs[0]["content"]


def test_research_messages_effort_hint():
    assert "推理强度：High" in rs.build_research_messages("t", effort="High")[0]["content"]
    assert "推理强度：Low" in rs.build_research_messages("t", effort="Low")[0]["content"]
    assert "推理强度：Max" in rs.build_research_messages("t", effort="Max")[0]["content"]
    assert "推理强度：Ultra" in rs.build_research_messages("t", effort="Ultra")[0]["content"]
    assert "推理强度" not in rs.build_research_messages("t", effort="Medium")[0]["content"]


def test_research_tools_subset_and_policy(tmp_path):
    tb = rs.research_tools(tmp_path)
    try:
        assert tb._allowed == frozenset({"web_search", "web_fetch"})
        action, _ = tb._policy.decide("web_search", {"query": "x"})
        assert action == "allow"          # 研究模式免逐条人工确认
        action2, _ = tb._policy.decide("run_command", {"cmd": "rm -rf /"})
        assert action2 == "confirm"       # 其它危险命令仍需确认（策略本身未被放宽）
    finally:
        tb.close_all()


def test_ensure_report_markdown():
    assert rs.ensure_report_markdown("正文内容", "主题") == "# 主题\n\n正文内容\n"
    assert rs.ensure_report_markdown("# 已有标题\n\n正文", "主题").startswith("# 已有标题")
    wrapped = "```markdown\n# 标题\n\n内容\n```"
    assert rs.ensure_report_markdown(wrapped, "主题") == "# 标题\n\n内容\n"
    assert rs.ensure_report_markdown("", "主题") == ""


def test_save_report_filename_and_collision(tmp_path):
    p1 = rs.save_report(tmp_path, "AI/芯片: 市场?", "# r1")
    p2 = rs.save_report(tmp_path, "AI/芯片: 市场?", "# r2")
    assert Path(p1).is_file() and Path(p2).is_file() and p1 != p2
    assert Path(p1).name.startswith("研究-AI-芯片-市场-")
    assert Path(p2).read_text(encoding="utf-8") == "# r2"


def test_run_research_success(tmp_path, monkeypatch):
    fake_tools = _FakeTools()
    monkeypatch.setattr(rs, "research_tools", lambda wd, client=None: fake_tools)
    events = []
    client = _FakeClient([
        _tool_call("web_search", {"query": "AI 芯片 市场 2026"}),
        _tool_call("web_fetch", {"url": "https://a.example/1"}),
        {"role": "assistant", "content":
            "# AI 芯片市场报告\n\n## 摘要\n\n- 要点一\n\n## 参考资料\n\n- https://a.example/1\n"},
    ])
    out = rs.run_research(client, tmp_path, "AI 芯片市场",
                          on_event=lambda r, t: events.append((r, t)))
    assert out["ok"] is True and out["error"] == ""
    assert out["report"].startswith("# AI 芯片市场报告")
    assert Path(out["file"]).is_file()
    assert "参考资料" in Path(out["file"]).read_text(encoding="utf-8")
    assert [c[0] for c in fake_tools.calls] == ["web_search", "web_fetch"]
    assert ("tool", "web_search") in events
    assert fake_tools.closed is True
    # 报告在 system + user 之后正确回传工具结果
    assert any(m.get("role") == "tool" and "搜索结果" in m.get("content", "")
               for m in client.sent[-1])


def test_run_research_empty_topic(tmp_path):
    out = rs.run_research(_FakeClient([]), tmp_path, "   ")
    assert out["ok"] is False and "不能为空" in out["error"]


def test_run_research_llm_error(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "research_tools", lambda wd, client=None: _FakeTools())

    class _Bad:
        on_delta = None

        def chat(self, messages, tools=None):
            raise RuntimeError("上游炸了")

    out = rs.run_research(_Bad(), tmp_path, "主题")
    assert out["ok"] is False and "上游炸了" in out["error"]
    assert out["report"] == ""


def test_run_research_round_limit_keeps_partial(tmp_path, monkeypatch):
    monkeypatch.setattr(rs, "research_tools", lambda wd, client=None: _FakeTools())
    r1 = _tool_call("web_search", {"query": "q"})
    r1["content"] = "阶段性发现：已检索到两批资料。"
    r2 = _tool_call("web_search", {"query": "q2"}, cid="c2")
    client = _FakeClient([r1, r2])
    out = rs.run_research(client, tmp_path, "主题", max_rounds=2)
    assert "阶段性发现" in out["report"]
    assert "轮次上限" in out["error"]
    assert Path(out["file"]).is_file()


def test_run_research_cancel_precheck(tmp_path, monkeypatch):
    import threading
    monkeypatch.setattr(rs, "research_tools", lambda wd, client=None: _FakeTools())

    class _C:
        on_delta = None

    ev = threading.Event()
    ev.set()
    with pytest.raises(Exception) as ei:
        rs.run_research(_C(), tmp_path, "主题", cancel=ev)
    assert type(ei.value).__name__ == "Cancelled"
