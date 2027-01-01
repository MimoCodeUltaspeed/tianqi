"""memory 长期记忆测试（P5）。"""
from __future__ import annotations

from agent.memory import append_memory, inject_memory, load_memory


def test_load_missing(tmp_path):
    assert load_memory(tmp_path / "no.md") == ""


def test_append_and_load(tmp_path):
    p = tmp_path / "memory.md"
    append_memory("管理员偏好中文回复", path=p)
    append_memory("  ", path=p)  # 空内容忽略
    text = load_memory(p)
    assert "管理员偏好中文回复" in text
    assert text.startswith("- [")  # 带时间戳条目
    assert load_memory(p).count("- [") == 1


def test_inject_identity_when_empty(tmp_path):
    assert inject_memory("BASE", path=tmp_path / "no.md") == "BASE"


def test_inject_appends_block(tmp_path):
    p = tmp_path / "memory.md"
    append_memory("项目代号天启", path=p)
    out = inject_memory("BASE", path=p)
    assert out.startswith("BASE")
    assert "【长期记忆】" in out
    assert "项目代号天启" in out


def test_split_entries_bullets():
    from agent.memory import split_entries
    text = "- 第一条：中文偏好\n- 第二条：OAuth 登录\n- 第三条：其他"
    entries = split_entries(text)
    assert len(entries) == 3
    assert "OAuth" in entries[1]


def test_split_entries_paragraphs():
    from agent.memory import split_entries
    entries = split_entries("段落甲内容\n\n段落乙内容")
    assert entries == ["段落甲内容", "段落乙内容"]
    assert split_entries("") == []


def test_score_and_retrieve():
    from agent.memory import retrieve, score_entry
    entries = ["管理员喜欢中文简洁回复",
               "登录模块使用 OAuth2 授权码模式",
               "部署用 Docker 容器"]
    q = "登录 OAuth bug"
    assert score_entry(q, entries[1]) > score_entry(q, entries[0])
    hits = retrieve(q, entries, k=2)
    assert len(hits) == 1  # 仅一条相关（只返回得分>0 的，不补满 k）
    assert "OAuth2" in hits[0]  # 最相关排最前
    # 全不相关 → 回退最近 2 条
    no_hit = retrieve("完全无关的查询内容", entries)
    assert no_hit == entries[-2:]


def test_inject_with_query_filters(tmp_path):
    from agent.memory import inject_memory
    p = tmp_path / "memory.md"
    p.write_text("- 管理员喜欢中文简洁回复\n- 登录模块使用 OAuth2 授权码模式\n",
                 encoding="utf-8")
    out = inject_memory("BASE", path=p, query="登录 OAuth 怎么修")
    assert "【长期记忆·相关】" in out
    assert "OAuth2" in out
    assert "中文简洁" not in out  # 不相关条目不注入
    # 无 query → 原行为（全量）
    out2 = inject_memory("BASE", path=p)
    assert "【长期记忆】" in out2 and "中文简洁" in out2


def test_inject_caps_long_memory(tmp_path):
    p = tmp_path / "memory.md"
    p.write_text("旧" * 5000 + "最近这条", encoding="utf-8")
    out = inject_memory("BASE", path=p, cap=200)
    assert len(out) < 1000
    assert "最近这条" in out  # 保留最近部分
    assert "前文省略" in out
