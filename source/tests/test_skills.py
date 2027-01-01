"""skills 技能包测试。"""
from __future__ import annotations

from agent.skills import inject_skills, load_skills


def _mk(root, name, text):
    d = root / name
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text(text, encoding="utf-8")


def test_load_missing_dir(tmp_path):
    assert load_skills(tmp_path / "none") == []


def test_load_with_frontmatter(tmp_path):
    _mk(tmp_path, "git-flow",
        "---\nname: git-workflow\ndescription: 提交规范\n---\n"
        "提交前先跑测试。")
    skills = load_skills(tmp_path)
    assert len(skills) == 1
    s = skills[0]
    assert s["name"] == "git-workflow"      # frontmatter name 优先于目录名
    assert s["description"] == "提交规范"
    assert "提交前先跑测试" in s["body"]


def test_load_without_frontmatter(tmp_path):
    _mk(tmp_path, "plain-skill", "正文即指令。")
    skills = load_skills(tmp_path)
    assert skills[0]["name"] == "plain-skill"  # 目录名兜底
    assert skills[0]["body"] == "正文即指令。"


def test_load_skips_invalid(tmp_path):
    (tmp_path / "notdir.md").write_text("x", encoding="utf-8")  # 非目录
    d = tmp_path / "empty"
    d.mkdir()                                # 无 SKILL.md
    _mk(tmp_path, "no-body", "---\nname: x\n---\n   ")  # 空正文
    assert load_skills(tmp_path) == []


def test_inject_empty_is_identity(tmp_path):
    assert inject_skills("BASE", root=tmp_path) == "BASE"


def test_inject_appends_block(tmp_path):
    _mk(tmp_path, "s1", "---\nname: 规范A\n---\n指令A")
    _mk(tmp_path, "s2", "指令B")
    out = inject_skills("BASE", root=tmp_path)
    assert out.startswith("BASE")
    assert "【技能包】" in out
    assert "规范A" in out and "指令A" in out and "指令B" in out


def test_inject_truncates_at_cap(tmp_path):
    _mk(tmp_path, "big", "x" * 10000)
    out = inject_skills("BASE", root=tmp_path, cap=500)
    assert len(out) <= len("BASE") + 500 + 30
    assert "截断" in out


def test_inject_order_sorted(tmp_path):
    _mk(tmp_path, "zebra", "Z指令")
    _mk(tmp_path, "alpha", "A指令")
    out = inject_skills("BASE", root=tmp_path)
    assert out.index("A指令") < out.index("Z指令")
