"""evolve 自迭代反馈/教训/提案测试。"""
from __future__ import annotations

import json

from agent import evolve, memory as memory_mod, roles as roles_mod, skills as skills_mod

from .fake import FakeClient, assistant

FENCE = chr(96) * 3


def _wire(tmp_path, monkeypatch):
    monkeypatch.setattr(evolve, "FEEDBACK_PATH", tmp_path / "feedback.json")
    monkeypatch.setattr(evolve, "LESSONS_PATH", tmp_path / "lessons.json")
    monkeypatch.setattr(evolve, "PROPOSALS_PATH", tmp_path / "proposals.json")


def test_record_and_pending(tmp_path, monkeypatch):
    _wire(tmp_path, monkeypatch)
    entry = evolve.record_feedback("用户：上一轮", "助手：回复", "纠正内容")
    assert entry["handled"] is False
    assert evolve.pending_count() == 1


def test_correction_detection(tmp_path, monkeypatch):
    _wire(tmp_path, monkeypatch)
    assert evolve.looks_like_correction("不对，我要的是 A 文件")
    assert evolve.looks_like_correction("你理解错了")
    assert not evolve.looks_like_correction("好的谢谢")
    assert not evolve.looks_like_correction("错")  # 太短
    # 无前文 → 不记录
    assert evolve.maybe_observe("", "你说错了", "chat") is None
    # 非纠正 → 不记录
    assert evolve.maybe_observe("上一轮", "今天天气不错", "chat") is None
    # 纠正 → 记录
    assert evolve.maybe_observe("上一轮", "你理解错了", "chat") is not None
    assert evolve.pending_count() == 1


def test_feedback_cap(tmp_path, monkeypatch):
    _wire(tmp_path, monkeypatch)
    monkeypatch.setattr(evolve, "FEEDBACK_CAP", 3)
    for i in range(5):
        evolve.record_feedback("u", "a", f"c{i}")
    items = evolve.load_feedback()
    assert len(items) == 3
    assert items[-1]["correction"] == "c4"  # FIFO 保留最新


def test_lessons_trim(tmp_path, monkeypatch):
    _wire(tmp_path, monkeypatch)
    monkeypatch.setattr(evolve, "LESSON_CAP", 2)
    evolve.save_lessons([{"text": "教训1"}, {"text": "教训2"}, {"text": "教训3"}])
    lessons = evolve.load_lessons()
    assert len(lessons) == 2
    assert lessons[-1]["text"] == "教训3"


def _isolate(tmp_path, monkeypatch):
    monkeypatch.setattr(skills_mod, "SKILLS_DIR", tmp_path / "skills")
    monkeypatch.setattr(memory_mod, "MEMORY_PATH", tmp_path / "memory.md")


def test_with_lessons_identity(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    assert evolve.with_lessons("BASE", lessons=[]) == "BASE"


def test_with_lessons_appends_recent(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    lessons = [{"text": f"教训{i}"} for i in range(15)]
    out = evolve.with_lessons("BASE", lessons=lessons)
    assert out.startswith("BASE")
    assert "【经验教训】" in out
    assert "教训14" in out
    assert "教训0" not in out  # 只注入最近 LESSONS_INJECT 条
    assert out.count("- 教训") == evolve.LESSONS_INJECT


def test_with_lessons_appends_skills(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    d = tmp_path / "skills" / "s1"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(
        "---\nname: 技能甲\n---\n指令甲", encoding="utf-8")
    out = evolve.with_lessons("BASE", lessons=[])
    assert "【技能包】" in out and "技能甲" in out and "指令甲" in out


def test_with_lessons_query_memory_retrieval(tmp_path, monkeypatch):
    _isolate(tmp_path, monkeypatch)
    (tmp_path / "memory.md").write_text(
        "- 管理员喜欢中文简洁回复\n- 登录模块使用 OAuth2 授权码模式\n",
        encoding="utf-8")
    out = evolve.with_lessons("BASE", lessons=[],
                              query="登录 OAuth 报错怎么修")
    assert "【长期记忆·相关】" in out
    assert "OAuth2" in out
    assert "中文简洁" not in out


def test_parse_reflect_valid():
    raw = FENCE + 'json\n{"lessons": ["a"], "proposals": [], "summary": "s"}\n' + FENCE
    parsed = evolve.parse_reflect(raw)
    assert parsed is not None
    assert parsed["lessons"] == ["a"]
    assert parsed["summary"] == "s"


def test_parse_reflect_garbage():
    assert evolve.parse_reflect("不是 JSON") is None
    assert evolve.parse_reflect('{"no_lessons": 1}') is None


def test_reflect_below_threshold(tmp_path, monkeypatch):
    _wire(tmp_path, monkeypatch)
    evolve.record_feedback("u", "a", "c1")
    # 未达阈值 → 不应调用 LLM（脚本为空，调用即炸）
    assert evolve.reflect(FakeClient([])) is None
    assert evolve.pending_count() == 1


def test_reflect_success(tmp_path, monkeypatch):
    _wire(tmp_path, monkeypatch)
    for i in range(evolve.REFLECT_THRESHOLD):
        evolve.record_feedback("u", "a", f"c{i}")
    client = FakeClient([assistant(
        '{"lessons": ["教训甲"], "proposals": [], "summary": "提炼了一条"}')])
    out = evolve.reflect(client)
    assert out == "提炼了一条"
    assert evolve.pending_count() == 0
    assert evolve.load_lessons()[-1]["text"] == "教训甲"
    assert len(client.calls) == 1


def test_reflect_keeps_feedback_on_bad_output(tmp_path, monkeypatch):
    _wire(tmp_path, monkeypatch)
    for i in range(evolve.REFLECT_THRESHOLD):
        evolve.record_feedback("u", "a", f"c{i}")
    client = FakeClient([assistant("不是 JSON")])
    assert evolve.reflect(client) is None
    assert evolve.pending_count() == evolve.REFLECT_THRESHOLD  # 保留待下次


def test_reflect_proposals_stored(tmp_path, monkeypatch):
    _wire(tmp_path, monkeypatch)
    for i in range(evolve.REFLECT_THRESHOLD):
        evolve.record_feedback("u", "a", f"c{i}")
    raw = json.dumps({
        "lessons": [],
        "proposals": [{"type": "prompt", "target": "PLANNER_SYSTEM",
                       "rationale": "更好", "new_text": "新文本"}],
        "summary": "有提案"},
        ensure_ascii=False)
    client = FakeClient([assistant(raw)])
    evolve.reflect(client)
    props = evolve.load_proposals()
    assert len(props) == 1
    assert props[0]["status"] == "pending"
    assert props[0]["target"] == "PLANNER_SYSTEM"


def test_status_summary(tmp_path, monkeypatch):
    _wire(tmp_path, monkeypatch)
    s = evolve.status_summary()
    assert "反馈 0 条" in s
    evolve.record_feedback("u", "a", "c")
    s = evolve.status_summary()
    assert "未处理 1" in s


def test_evolve_main_list(tmp_path, monkeypatch, capsys):
    _wire(tmp_path, monkeypatch)
    assert evolve.main(["--list"]) == 0
    out = capsys.readouterr().out
    assert "反馈 0 条" in out and "无待审批提案" in out


def test_evolve_main_lessons(tmp_path, monkeypatch, capsys):
    _wire(tmp_path, monkeypatch)
    evolve.save_lessons([{"text": "教训甲", "ts": "2026-11-30"}])
    assert evolve.main(["--lessons"]) == 0
    assert "教训甲" in capsys.readouterr().out


def test_evolve_approve_prompt_proposal(tmp_path, monkeypatch, capsys):
    _wire(tmp_path, monkeypatch)
    monkeypatch.setattr(roles_mod, "PROMPTS_DIR", tmp_path / "prompts")
    evolve.save_proposals([{
        "id": "p1", "type": "prompt", "target": "PLANNER_SYSTEM",
        "rationale": "更好", "new_text": "新规划提示", "status": "pending",
        "ts": "t"}])
    assert evolve.main(["--approve", "p1"]) == 0
    out = capsys.readouterr().out
    assert "已应用提示词覆盖" in out
    assert (tmp_path / "prompts" / "planner.md").read_text(
        encoding="utf-8") == "新规划提示"
    assert evolve.load_proposals()[0]["status"] == "approved"
    # 重复审批 → 拒绝
    assert evolve.main(["--approve", "p1"]) == 1


def test_evolve_approve_unsupported_target(tmp_path, monkeypatch, capsys):
    _wire(tmp_path, monkeypatch)
    evolve.save_proposals([{
        "id": "p2", "type": "prompt", "target": "route_task",
        "rationale": "x", "new_text": "y", "status": "pending", "ts": "t"}])
    assert evolve.main(["--approve", "p2"]) == 1
    assert "不支持" in capsys.readouterr().out
    assert evolve.load_proposals()[0]["status"] == "pending"  # 不动状态


def test_evolve_reject(tmp_path, monkeypatch, capsys):
    _wire(tmp_path, monkeypatch)
    monkeypatch.setattr(roles_mod, "PROMPTS_DIR", tmp_path / "prompts")
    evolve.save_proposals([{
        "id": "p3", "type": "prompt", "target": "PLANNER_SYSTEM",
        "rationale": "x", "new_text": "y", "status": "pending", "ts": "t"}])
    assert evolve.main(["--reject", "p3"]) == 0
    assert evolve.load_proposals()[0]["status"] == "rejected"
    assert not (tmp_path / "prompts" / "planner.md").exists()  # 驳回不落地


def test_evolve_missing_proposal(tmp_path, monkeypatch, capsys):
    _wire(tmp_path, monkeypatch)
    assert evolve.main(["--approve", "nope"]) == 1
    assert "找不到提案" in capsys.readouterr().out
