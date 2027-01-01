"""runlog 结构化运行日志测试。"""
from __future__ import annotations

import json

from agent.runlog import RunLogger


def test_event_writes_jsonl(tmp_path):
    with RunLogger(root=tmp_path, tag="t") as lg:
        assert lg.path is not None
        lg.event("planner", "思考中")
        lg.event("tool", "write_file", step=1)
    lines = lg.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    rec = json.loads(lines[0])
    assert rec["kind"] == "planner"
    assert rec["text"] == "思考中"
    assert "ts" in rec and "dt" in rec
    rec2 = json.loads(lines[1])
    assert rec2["meta"] == {"step": 1}


def test_wrap_forwards_and_logs(tmp_path):
    seen = []
    with RunLogger(root=tmp_path, tag="w") as lg:
        cb = lg.wrap(lambda r, t: seen.append((r, t)))
        cb("executor", "执行：x")
    assert seen == [("executor", "执行：x")]
    assert "执行：x" in lg.path.read_text(encoding="utf-8")


def test_wrap_without_forward(tmp_path):
    with RunLogger(root=tmp_path, tag="w") as lg:
        cb = lg.wrap(None)
        cb("timing", "ttft=0.1")  # 无转发回调也不应崩
    assert "ttft=0.1" in lg.path.read_text(encoding="utf-8")


def test_degrades_when_root_invalid(tmp_path):
    f = tmp_path / "afile"
    f.write_text("x", encoding="utf-8")  # root 指向文件而非目录
    lg = RunLogger(root=f, tag="x")
    lg.event("k", "v")  # 不抛
    lg.close()
    assert lg.path is None


def test_text_truncated(tmp_path):
    with RunLogger(root=tmp_path) as lg:
        lg.event("k", "z" * 10000)
    rec = json.loads(lg.path.read_text(encoding="utf-8").splitlines()[0])
    assert len(rec["text"]) == 4000


def test_stats_aggregation(tmp_path):
    with RunLogger(root=tmp_path, tag="s") as lg:
        lg.event("user", "问题")
        lg.event("timing", "llm ttft=0.1s total=0.5s")
        lg.event("usage", "prompt=100 completion=50 total=150（API）")
        lg.event("timing", "llm ttft=0.2s total=0.6s")
        lg.event("usage", "prompt=200 completion=30 total=230（估算）")
        lg.event("tool", "write_file")
        lg.event("tool", "write_file")
        lg.event("tool", "read_file")
        s = lg.stats_summary()
    assert "LLM 调用：2 次" in s
    assert "prompt=300" in s and "completion=80" in s and "total=380" in s
    assert "API实测 1" in s and "估算 1" in s
    assert "write_file×2" in s and "read_file×1" in s
    assert "日志：" in s


def test_stats_degraded_without_file(tmp_path):
    f = tmp_path / "afile"
    f.write_text("x", encoding="utf-8")
    lg = RunLogger(root=f, tag="x")  # 打不开文件
    lg.event("timing", "llm ttft=0.1s total=0.2s")
    lg.event("usage", "prompt=1 completion=2 total=3（估算）")
    s = lg.stats_summary()
    assert "LLM 调用：1 次" in s and "total=3" in s
    lg.close()
