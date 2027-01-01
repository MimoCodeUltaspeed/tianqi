"""sessions 统一会话存储测试。"""
from __future__ import annotations

from agent.sessions import SessionStore, format_list


def test_create_save_load(tmp_path):
    st = SessionStore(tmp_path / "s")
    s = st.create(title="T1", meta={"model": "m"})
    assert (tmp_path / "s" / f"{s['id']}.json").exists()
    got = st.load(s["id"])
    assert got["title"] == "T1"
    assert got["meta"] == {"model": "m"}
    # 指针指向最近会话
    assert (tmp_path / "s" / "last.txt").read_text(encoding="utf-8") == s["id"]


def test_append_and_persist(tmp_path):
    st = SessionStore(tmp_path / "s")
    s = st.create()
    st.append(s, "user", "你好")
    st.append(s, "assistant", "你好呀")
    got = st.load(s["id"])
    assert got["messages"] == [{"role": "user", "content": "你好"},
                               {"role": "assistant", "content": "你好呀"}]
    assert got["updated"] >= s["created"]


def test_load_last_and_pointer_fallback(tmp_path):
    st = SessionStore(tmp_path / "s")
    s1 = st.create("一")
    s2 = st.create("二")
    assert st.load_last()["id"] == s2["id"]
    # 指针失效 → 回退到最近更新的会话
    (tmp_path / "s" / "last.txt").write_text("gone-id", encoding="utf-8")
    assert st.load_last()["id"] == s2["id"]
    # 全空 → None
    st2 = SessionStore(tmp_path / "empty")
    assert st2.load_last() is None


def test_list_sorted_and_skips_corrupt(tmp_path):
    st = SessionStore(tmp_path / "s")
    s1 = st.create("一")
    s2 = st.create("二")
    (tmp_path / "s" / "bad.json").write_text("{oops", encoding="utf-8")
    items = st.list()
    ids = [i["id"] for i in items]
    assert ids == [s2["id"], s1["id"]]  # 按更新时间倒序
    assert "bad" not in ids


def test_delete(tmp_path):
    st = SessionStore(tmp_path / "s")
    s = st.create()
    assert st.delete(s["id"]) is True
    assert st.load(s["id"]) is None
    assert st.delete(s["id"]) is False


def test_message_cap(tmp_path):
    st = SessionStore(tmp_path / "s")
    s = st.create()
    s["messages"] = [{"role": "user", "content": str(i)} for i in range(600)]
    st.save(s)
    got = st.load(s["id"])
    assert len(got["messages"]) == 500
    assert got["messages"][-1]["content"] == "599"  # 保最新


def test_load_missing_and_corrupt(tmp_path):
    st = SessionStore(tmp_path / "s")
    assert st.load("nope") is None
    (tmp_path / "s").mkdir(parents=True)
    (tmp_path / "s" / "x.json").write_text("{broken", encoding="utf-8")
    assert st.load("x") is None


def test_format_list():
    assert format_list([]) == "（暂无会话）"
    text = format_list([{"id": "s1", "title": "标题", "updated": 0,
                         "count": 3}])
    assert "s1" in text and "标题" in text and "3 条" in text
