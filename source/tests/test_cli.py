"""cli 辅助函数与聊天上下文测试。"""
from __future__ import annotations

from agent import evolve
from agent.cli import (_GREETING_RE, _is_task_like, _needs_clarification,
                       CHAT_BUDGET_TOKENS, build_chat_messages,
                       looks_like_fake_tool,
                       pairs_to_history, parse_clarify, route_task)
from agent.context import estimate_messages


def _no_lessons(tmp_path, monkeypatch):
    monkeypatch.setattr(evolve, "LESSONS_PATH", tmp_path / "lessons.json")


def test_pairs_to_history():
    pairs = [("user", "你好"), ("assistant", "在"),
             ("system", "忽略"), ("user", "")]
    assert pairs_to_history(pairs) == [
        {"role": "user", "content": "你好"},
        {"role": "assistant", "content": "在"}]


def test_build_chat_messages_small(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    history = [{"role": "user", "content": "你好"},
               {"role": "assistant", "content": "在"}]
    msgs = build_chat_messages(history, "接着聊")
    assert msgs[0]["role"] == "system"
    assert msgs[-1] == {"role": "user", "content": "接着聊"}
    assert len(msgs) == 4


def test_build_chat_messages_compresses(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    history = []
    for i in range(40):   # 32 万 token 级历史，远超 120K 预算 → 必须压缩
        history.append({"role": "user", "content": f"问{i}" + "字" * 4000})
        history.append({"role": "assistant", "content": f"答{i}" + "字" * 4000})
    msgs = build_chat_messages(history, "最新问题")
    assert msgs[0]["role"] == "system"
    assert msgs[-1] == {"role": "user", "content": "最新问题"}
    assert estimate_messages(msgs) <= CHAT_BUDGET_TOKENS  # 压到预算内
    assert any("压缩摘要" in str(m.get("content")) for m in msgs)


def test_build_chat_messages_with_image(tmp_path, monkeypatch):
    _no_lessons(tmp_path, monkeypatch)
    from agent import vision
    img = tmp_path / "shot.png"
    img.write_bytes(b"png-bytes")
    msgs = build_chat_messages([], f"这张图啥情况\n{img}")
    content = msgs[-1]["content"]
    assert isinstance(content, list)
    assert content[0]["type"] == "text"
    assert any(p.get("type") == "image_url" for p in content)
    # 无图时仍为纯文本
    msgs2 = build_chat_messages([], "普通问题")
    assert isinstance(msgs2[-1]["content"], str)


def test_route_task():
    assert route_task("重构整个模块并部署上线") == "full"
    assert route_task("优化性能") == "full"
    assert route_task("在a.py里写个函数") == "fast"
    assert route_task("先读取x.py再修改它然后运行") == "full"


def test_greeting():
    assert _GREETING_RE.match("你好")
    assert _GREETING_RE.match("Hello!")
    assert not _GREETING_RE.match("你好，帮我改下文件")


def test_task_like_and_vague():
    assert _is_task_like("帮我创建一个test.txt")
    assert not _is_task_like("今天天气怎么样")
    assert _needs_clarification("优化一下性能")
    assert not _needs_clarification("读取a.py")


def test_looks_like_fake_tool():
    assert looks_like_fake_tool("我将调用<function=name>来完成")
    assert not looks_like_fake_tool("直接回答即可")


def test_parse_clarify():
    items = parse_clarify('[{"q": "改哪个文件？", "opts": ["a.py", "b.py"]}]')
    assert items == [{"q": "改哪个文件？", "opts": ["a.py", "b.py"]}]
    assert parse_clarify("不是JSON") == []
    assert parse_clarify('[{"q": "只有问题"}]') == [
        {"q": "只有问题", "opts": []}]
