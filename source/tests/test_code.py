"""天启code 前端测试（渲染 / 分支探测 / 面板 / 解析器 / Agent 循环，零网络）。"""
from __future__ import annotations

import json

from agent.code import (VERSION, CodePanel, banner, build_code_parser,
                        git_branch, render_markdown)
from agent.panel import Paint


def _plain() -> Paint:
    return Paint(enabled=False)


# ── Markdown 渲染 ──

def test_render_fence_with_lang():
    out = render_markdown("```py\nx = 1\n```", _plain())
    assert "┌── py" in out
    assert "│ x = 1" in out
    assert "└──" in out


def test_render_fence_no_lang_and_unclosed():
    out = render_markdown("```\ncode", _plain())
    assert "┌──" in out
    assert "└──" in out  # 未闭合自动补边


def test_render_bold_and_inline_code_plain():
    out = render_markdown("这是 **重点** 和 `code`", _plain())
    assert "重点" in out and "code" in out
    assert "**" not in out and "`" not in out  # 标记被消费


def test_render_ansi_enabled():
    out = render_markdown("**重点** 与 `x`", Paint(enabled=True))
    assert "\x1b[1m重点" in out      # 粗体
    assert "\x1b[36mx\x1b[0m" in out  # 青色行内码


def test_render_heading_and_list():
    out = render_markdown("# 标题\n- 甲\n- 乙", _plain())
    lines = out.splitlines()
    assert lines[0] == "标题"        # # 被剥掉
    assert "• 甲" in lines[1]
    assert "• 乙" in lines[2]


def test_render_plain_disabled_no_ansi():
    out = render_markdown("# 标题\n**重**\n```sh\nls\n```", _plain())
    assert "\x1b[" not in out


def test_render_empty():
    assert render_markdown("", _plain()) == ""


# ── git 分支 ──

def test_git_branch_returns_str(tmp_path):
    assert git_branch(tmp_path) == ""          # 非 git 目录
    assert isinstance(git_branch("."), str)    # 绝不抛异常


# ── 面板 ──

def test_code_panel_branding(capsys):
    p = CodePanel("m", ".")
    p.draw_topbar()
    out = capsys.readouterr().out
    assert "天启code" in out and VERSION in out
    pl = p.prompt_label()
    assert "❯ " in pl or "> " in pl              # 提示符（按编码降级）


def test_code_panel_assistant_markdown(capsys):
    import re
    p = CodePanel("m", ".")
    p.assistant_line("结果：\n```py\nok\n```")
    out = capsys.readouterr().out
    clean = re.sub(r"\x1b\[[0-9;]*m", "", out)   # 剥 ANSI 再断言
    assert "天启code：" in clean
    assert "┌── py" in clean and "│ ok" in clean


def test_plain_panel_prompt_label():
    from agent.panel import Panel
    assert "你" in Panel("m", ".").prompt_label()


def test_banner_contains_brand(capsys):
    banner("Qwen/Qwen3-8B", "/tmp/x", branch="main*")
    out = capsys.readouterr().out
    assert "天启code" in out
    assert "Qwen/Qwen3-8B" in out
    assert "main*" in out
    assert "TIANQI CODE" in out


# ── 解析器 ──

def test_code_parser_defaults():
    args = build_code_parser().parse_args([])
    assert args.workdir == "."
    assert args.session is None
    assert args.new_session is False
    assert args.max_rounds == 20


def test_code_parser_flags():
    args = build_code_parser().parse_args(
        ["--model", "m", "--new-session", "--max-rounds", "5"])
    assert args.model == "m"
    assert args.new_session is True
    assert args.max_rounds == 5


# ── 编码导向与版本（v0.1.0） ──

def test_version_is_010():
    from agent.code import VERSION
    assert VERSION == "0.1.0"


def test_code_chat_system_is_coding_oriented():
    from agent.code import CODE_CHAT_SYSTEM
    assert "天启code" in CODE_CHAT_SYSTEM
    assert "代码块" in CODE_CHAT_SYSTEM        # 代码优先
    assert "项目概况" in CODE_CHAT_SYSTEM      # 项目感知


def test_agent_system_prompt():
    from agent.code import CODE_AGENT_SYSTEM
    assert "工具" in CODE_AGENT_SYSTEM         # 直接用工具
    assert "finish" in CODE_AGENT_SYSTEM       # finish 收尾
    assert "run_tests" in CODE_AGENT_SYSTEM    # 验证闸
    assert "不编造" in CODE_AGENT_SYSTEM


def test_project_brief(tmp_path):
    from agent.code import project_brief
    (tmp_path / "a.py").write_text("x = 1", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.py").write_text("y = 2", encoding="utf-8")
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "test_a.py").write_text("def test_x(): pass", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Demo\n说明第二行", encoding="utf-8")
    (tmp_path / "pyproject.toml").write_text("[project]", encoding="utf-8")
    brief = project_brief(tmp_path)
    assert "Python 文件：3 个" in brief   # a.py + sub/b.py + tests/test_a.py
    assert "README.md" in brief
    assert "pyproject.toml" in brief
    assert "/tests 运行" in brief
    assert "git 分支" not in brief            # tmp 目录非 git


def test_project_brief_empty_dir(tmp_path):
    from agent.code import project_brief
    assert project_brief(tmp_path) == ""


def test_cmd_proj_and_diff_non_git(tmp_path, capsys):
    from agent.code import _cmd_diff, _cmd_proj
    _cmd_proj({"workdir": tmp_path})
    assert "（空目录或无法扫描）" in capsys.readouterr().out
    _cmd_diff({"workdir": tmp_path})          # 非 git：友好降级不抛异常
    assert "git" in capsys.readouterr().out


def test_cmd_tests_uses_toolbox(tmp_path, capsys):
    from agent.code import _cmd_tests

    class FakeTools:
        def execute(self, name, args):
            assert name == "run_tests"
            return "3 passed"

    _cmd_tests({"tools": FakeTools()})
    assert "3 passed" in capsys.readouterr().out


def test_cli_command_registry():
    from agent import cli

    def _h(ctx):
        pass

    cli.set_commands({"/x": _h})
    assert cli._EXTRA_COMMANDS["/x"] is _h
    cli.set_commands({})                      # 清理，避免泄漏到其他测试
    assert cli._EXTRA_COMMANDS == {}


# ── v0.1.0：Markdown 表格 / 引用 / 分割线 / 链接 ──

def test_render_table_aligned():
    md = "| 模型 | 倍率 |\n|---|---|\n| X1 | ×66 |"
    out = render_markdown(md, _plain())
    assert "模型" in out and "×66" in out
    assert "|" not in out                     # 管道符被消费
    assert "─" in out                         # 表头下横线


def test_render_table_without_sep():
    out = render_markdown("| a | b |", _plain())
    assert "a" in out and "b" in out


def test_render_quote_and_hr():
    out = render_markdown("> 引用一行\n\n---", _plain())
    lines = out.splitlines()
    assert lines[0].startswith("▌") and "引用一行" in lines[0]
    assert any(ln.startswith("─") and len(ln) >= 10 for ln in lines)


def test_render_link():
    out = render_markdown("见 [文档](https://x.com/a) 说明", _plain())
    assert "文档" in out and "https://x.com/a" in out
    assert "](" not in out                    # 链接标记被消费


def test_render_hr_not_inside_fence():
    out = render_markdown("```\n---\n```", _plain())
    assert "┌──" in out
    assert "─" * 10 not in out                # 围栏内不转分割线


# ── v0.1.0：@文件引用 ──

def test_expand_mentions_inline(tmp_path):
    from agent.code import expand_mentions
    (tmp_path / "a.py").write_text("x = 1", encoding="utf-8")
    out = expand_mentions("看看 @a.py 对不对", tmp_path)
    assert "[文件 @a.py]" in out and "x = 1" in out
    assert "@missing.py" in expand_mentions("@missing.py", tmp_path)


def test_expand_mentions_outside_workdir(tmp_path):
    from agent.code import expand_mentions
    wd = tmp_path / "wd"
    wd.mkdir()
    (tmp_path / "out.py").write_text("secret", encoding="utf-8")
    out = expand_mentions("看 @../out.py", wd)   # 越界：原样保留
    assert "[文件 @" not in out and "@../out.py" in out


def test_expand_mentions_cap(tmp_path):
    from agent.code import expand_mentions
    for i in range(5):
        (tmp_path / f"f{i}.py").write_text("1", encoding="utf-8")
    text = " ".join(f"@f{i}.py" for i in range(5))
    out = expand_mentions(text, tmp_path, max_files=3)
    assert out.count("[文件 @") == 3           # 上限生效
    assert "@f4.py" in out                     # 超限的原样保留


def test_expand_mentions_no_at_passthrough(tmp_path):
    from agent.code import expand_mentions
    assert expand_mentions("普通问题", tmp_path) == "普通问题"
    assert expand_mentions("", tmp_path) == ""


# ── v0.1.0：直连 Agent 循环（零网络） ──

class _FakeClient:
    """脚本化 LLM：按调用次序返回预设消息，收集传入 messages。"""

    def __init__(self, replies):
        self._replies = list(replies)
        self.sent: list[list] = []

    def chat(self, messages, tools=None):
        self.sent.append([dict(m) for m in messages])
        idx = min(len(self.sent) - 1, len(self._replies) - 1)
        return self._replies[idx]


def _tool_call(name: str, args: dict, cid: str = "c1") -> dict:
    return {"role": "assistant", "content": "", "tool_calls": [
        {"id": cid, "type": "function",
         "function": {"name": name,
                      "arguments": json.dumps(args, ensure_ascii=False)}}]}


def test_run_code_agent_finish(tmp_path, capsys):
    from agent.code import run_code_agent
    from agent.tools import ToolBox
    client = _FakeClient([
        _tool_call("write_file", {"path": "hi.py", "content": "print(1)"}),
        _tool_call("finish", {"summary": "写好了"}),
    ])
    result = run_code_agent(client, ToolBox(tmp_path), "创建 hi.py")
    assert result["passed"] is True
    assert result["echoed"] is False           # finish 走调用方打印
    assert result["steps"][0]["output"] == "写好了"
    assert (tmp_path / "hi.py").read_text(encoding="utf-8") == "print(1)"
    out = capsys.readouterr().out
    assert "· write_file" in out               # 工具事件可视


def test_run_code_agent_plain_reply_echoed(tmp_path):
    from agent.code import run_code_agent
    from agent.tools import ToolBox
    client = _FakeClient([{"role": "assistant", "content": "直接回答"}])
    result = run_code_agent(client, ToolBox(tmp_path), "问题")
    assert result["passed"] is True
    assert result["echoed"] is True            # 内容已实时显示
    assert result["report"] == "直接回答"


def test_run_code_agent_llm_error(tmp_path):
    from agent.code import run_code_agent
    from agent.llm import LLMError
    from agent.tools import ToolBox

    class _Bad(_FakeClient):
        def chat(self, messages, tools=None):
            raise LLMError("测试错误")

    result = run_code_agent(_Bad([]), ToolBox(tmp_path), "任务")
    assert result["passed"] is False
    assert "测试错误" in result["report"]


def test_run_code_agent_injects_history_and_brief(tmp_path):
    from agent.code import run_code_agent
    from agent.tools import ToolBox
    (tmp_path / "m.py").write_text("x = 1", encoding="utf-8")
    client = _FakeClient([_tool_call("finish", {"summary": "ok"})])
    history = [{"role": "user", "content": "上一轮"},
               {"role": "assistant", "content": "上轮回复"},
               {"role": "system", "content": "不该出现"}]  # 非法角色被滤掉
    run_code_agent(client, ToolBox(tmp_path), "继续", history=history)
    msgs = client.sent[0]
    assert msgs[0]["role"] == "system"
    assert "m.py" in msgs[0]["content"]        # 项目概况注入
    assert {"role": "user", "content": "上一轮"} in msgs
    assert {"role": "assistant", "content": "上轮回复"} in msgs
    assert not any(m.get("role") == "system" and m.get("content") == "不该出现"
                   for m in msgs[1:])
    assert msgs[-1] == {"role": "user", "content": "继续"}


def test_task_runner_defaults_to_agent():
    from agent.code import _TASK_MODE
    assert _TASK_MODE["value"] == "agent"


def test_run_code_agent_effort_hint(tmp_path):
    """推理强度档位注入 Agent 系统提示（Medium 档不追加）。"""
    from agent.code import run_code_agent
    from agent.tools import ToolBox
    c1 = _FakeClient([_tool_call("finish", {"summary": "ok"})])
    run_code_agent(c1, ToolBox(tmp_path), "任务", effort="High")
    assert "推理强度：High" in c1.sent[0][0]["content"]
    c2 = _FakeClient([_tool_call("finish", {"summary": "ok"})])
    run_code_agent(c2, ToolBox(tmp_path), "任务", effort="Medium")
    assert "推理强度" not in c2.sent[0][0]["content"]
    c3 = _FakeClient([_tool_call("finish", {"summary": "ok"})])
    run_code_agent(c3, ToolBox(tmp_path), "任务", effort="Low")
    assert "推理强度：Low" in c3.sent[0][0]["content"]
    c4 = _FakeClient([_tool_call("finish", {"summary": "ok"})])
    run_code_agent(c4, ToolBox(tmp_path), "任务", effort="Max")
    assert "推理强度：Max" in c4.sent[0][0]["content"]
    c5 = _FakeClient([_tool_call("finish", {"summary": "ok"})])
    run_code_agent(c5, ToolBox(tmp_path), "任务", effort="Ultra")
    assert "推理强度：Ultra" in c5.sent[0][0]["content"]


# ── V1.8：on_delta 透传（桌面版注入流式渲染）& undo_last_change 共享 ──

def test_code_task_runner_passes_on_delta(tmp_path, monkeypatch):
    from agent import code as code_mod
    seen = {}

    def _fake_run_code_agent(client, tools, task, **kw):
        seen.update(kw)
        return {"passed": True, "steps": [], "report": "ok"}

    monkeypatch.setattr(code_mod, "run_code_agent", _fake_run_code_agent)
    monkeypatch.setitem(code_mod._TASK_MODE, "value", "agent")

    class _T:
        workdir = tmp_path

    def cb(t):
        pass

    history = [{"role": "user", "content": "上一轮"}]
    code_mod.code_task_runner(None, _T(), "任务", on_delta=cb, history=history)
    assert seen["on_delta"] is cb
    assert seen["history"] == history


def test_run_code_agent_on_delta_callback_not_stdout(tmp_path, capsys):
    """桌面版注入 on_delta：增量只走回调，不写控制台；echoed=True 由调用方保留气泡。"""
    from agent.code import run_code_agent
    from agent.tools import ToolBox

    class _StreamClient:
        on_delta = None

        def chat(self, messages, tools=None):
            self.on_delta("你好")
            self.on_delta("，世界")
            return {"role": "assistant", "content": "你好，世界"}

    chunks: list[str] = []
    events: list[tuple] = []
    result = run_code_agent(_StreamClient(), ToolBox(tmp_path), "打个招呼",
                            on_delta=chunks.append,
                            on_event=lambda r, t: events.append((r, t)))
    assert chunks == ["你好", "，世界"]
    assert result["passed"] is True and result["echoed"] is True
    assert result["report"] == "你好，世界"
    out = capsys.readouterr().out
    assert "天启code" not in out and "你好" not in out   # 桌面模式不写 stdout


def test_undo_last_change_none_and_roundtrip(tmp_path):
    from agent.code import _BackupTools, _backup_file, undo_last_change
    from agent.tools import ToolBox
    try:
        assert undo_last_change(tmp_path) is None
        f = tmp_path / "b.py"
        f.write_text("旧", encoding="utf-8")
        _BackupTools(ToolBox(tmp_path)).execute(
            "write_file", {"path": "b.py", "content": "新"})
        done = undo_last_change(tmp_path)
        assert done == ["还原 b.py"]
        assert f.read_text(encoding="utf-8") == "旧"
        assert undo_last_change(tmp_path) is None       # 快照已耗尽
    finally:
        _backup_file(tmp_path).unlink(missing_ok=True)


def test_cmd_mode_toggles_and_restores(capsys):
    from agent.code import _TASK_MODE, _cmd_mode
    old = _TASK_MODE["value"]
    try:
        _cmd_mode({})
        assert _TASK_MODE["value"] != old
        _cmd_mode({})
        assert _TASK_MODE["value"] == old
    finally:
        _TASK_MODE["value"] = old
    out = capsys.readouterr().out
    assert "直连 Agent" in out and "流水线" in out


def test_task_runner_dispatch_pipeline(tmp_path, monkeypatch):
    from agent import code as code_mod
    from agent import roles
    seen = {}

    def _fake_run_task(client, tools, task, **kw):
        seen["task"] = task
        return {"passed": True, "steps": [], "report": "r"}

    monkeypatch.setattr(roles, "run_task", _fake_run_task)
    monkeypatch.setitem(code_mod._TASK_MODE, "value", "pipeline")

    class _T:
        workdir = tmp_path

    (tmp_path / "x.py").write_text("1", encoding="utf-8")
    code_mod.code_task_runner(None, _T(), "改 @x.py")
    assert "[文件 @x.py]" in seen["task"]       # 分派前展开引用


# ── v0.1.0：备份与 /undo ──

def test_backup_and_undo_roundtrip(tmp_path, capsys):
    from agent.code import _BackupTools, _backup_file, _cmd_undo
    from agent.tools import ToolBox
    f = tmp_path / "a.py"
    f.write_text("原内容", encoding="utf-8")
    try:
        tools = _BackupTools(ToolBox(tmp_path))
        tools.execute("write_file", {"path": "a.py", "content": "新内容"})
        assert f.read_text(encoding="utf-8") == "新内容"
        _cmd_undo({"workdir": tmp_path})
        assert f.read_text(encoding="utf-8") == "原内容"
        out = capsys.readouterr().out
        assert "已回滚" in out and "a.py" in out
        _cmd_undo({"workdir": tmp_path})        # 快照耗尽
        assert "没有可回滚" in capsys.readouterr().out
    finally:
        _backup_file(tmp_path).unlink(missing_ok=True)


def test_backup_undo_new_file_deletes(tmp_path, capsys):
    from agent.code import _BackupTools, _backup_file, _cmd_undo
    from agent.tools import ToolBox
    try:
        tools = _BackupTools(ToolBox(tmp_path))
        tools.execute("write_file", {"path": "new.py", "content": "x"})
        assert (tmp_path / "new.py").is_file()
        _cmd_undo({"workdir": tmp_path})
        assert not (tmp_path / "new.py").exists()
        assert "删除" in capsys.readouterr().out
    finally:
        _backup_file(tmp_path).unlink(missing_ok=True)


def test_backup_no_snapshot_on_tool_failure(tmp_path):
    from agent.code import _BackupTools, _backup_load, _backup_file
    from agent.tools import ToolBox
    try:
        tools = _BackupTools(ToolBox(tmp_path))
        try:
            tools.execute("replace",
                          {"path": "no.py", "old": "a", "new": "b"})
        except Exception:
            pass
        assert _backup_load(tmp_path) == []     # 失败不留备份
    finally:
        _backup_file(tmp_path).unlink(missing_ok=True)


# ── v0.1.0：新命令 ──

def test_cmd_init_creates_and_keeps(tmp_path, capsys):
    from agent.code import _cmd_init
    (tmp_path / "m.py").write_text("x", encoding="utf-8")
    _cmd_init({"workdir": tmp_path})
    target = tmp_path / ".tianqi" / "project.md"
    assert target.is_file()
    assert "自动概况" in target.read_text(encoding="utf-8")
    assert "已生成" in capsys.readouterr().out
    target.write_text("手写内容", encoding="utf-8")
    _cmd_init({"workdir": tmp_path})            # 已存在不覆盖
    out = capsys.readouterr().out
    assert "不覆盖" in out and "手写内容" in out
    assert target.read_text(encoding="utf-8") == "手写内容"


def test_cmd_run_with_rest(tmp_path, capsys):
    from agent.code import _cmd_run

    class _T:
        def execute(self, name, args):
            assert name == "run_command" and args["cmd"] == "echo hi"
            return "exit=0\nhi"

    _cmd_run({"tools": _T(), "rest": "echo hi"})
    assert "exit=0" in capsys.readouterr().out
    _cmd_run({"tools": _T(), "rest": ""})
    assert "用法" in capsys.readouterr().out


def test_cmd_review_non_git(tmp_path, capsys):
    from agent.code import _cmd_review
    _cmd_review({"workdir": tmp_path, "client": None})
    assert "git" in capsys.readouterr().out     # 友好降级，不抛异常


def test_dispatch_extra_prefix():
    from agent import cli

    def _h(ctx):
        pass

    cli.set_commands({"/proj": _h, "/run ": _h})
    try:
        h, rest = cli._dispatch_extra("/proj")
        assert h is _h and rest == ""
        h, rest = cli._dispatch_extra("/run pytest -q")
        assert h is _h and rest == "pytest -q"
        assert cli._dispatch_extra("/nope") == (None, None)
    finally:
        cli.set_commands({})


def test_help_text_lists_new_commands():
    from agent.panel import HELP_TEXT
    for cmd in ("/init", "/undo", "/review", "/run", "/mode"):
        assert cmd in HELP_TEXT


# ── v0.1.0：banner 与解析器 ──

def test_banner_shows_mode(capsys):
    banner("m", ".", mode="Agent")
    out = capsys.readouterr().out
    assert "模式: Agent" in out
    assert "@文件引用代码" in out


def test_parser_task_and_pipeline():
    args = build_code_parser().parse_args(["修复bug", "--pipeline"])
    assert args.task == "修复bug"
    assert args.pipeline is True
    assert args.interactive is False
    assert build_code_parser().parse_args([]).task is None
