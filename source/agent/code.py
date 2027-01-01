"""天启code — 终端编码智能体（天启的 Code Agent 形态）。

v0.1.0：直连 Agent 循环（实时流式 + 工具事件 + finish 总结）为默认执行模式，
三角色流水线经 /mode 保留；品牌前端（ASCII 框 splash + Markdown 渲染 + ❯ 提示符
+ git 分支状态），内核复用 agent.cli（会话 / 定时 / 自迭代 / 权限门控）。

入口：python -m agent.code  或  tianqi-code（pip 安装后）
一次性：tianqi-code "任务"（跑完即退，退出码 0=通过）
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import threading
from pathlib import Path

from .llm import DEFAULT_MODEL, LLMClient, LLMError
from .panel import Paint, Panel, enable_ansi

VERSION = "0.1.0"  # 天启code 独立版本号（与主程序版本解耦）

# ── 编码导向系统提示（天启code 聊天模式：代码优先） ──

CODE_CHAT_SYSTEM = (
    "你是天启code，天启的终端编码助手，精通 Python/JavaScript/Shell 等"
    "常见语言与软件工程实践。回答以编程为中心："
    "涉及代码的问题直接给出可运行的代码块并标注语言；"
    "调试类问题先给结论再给修复代码；技术选型给简明对比与推荐理由。"
    "结合对话历史与【当前项目概况】理解省略与指代，"
    "涉及本项目的提问尽量贴合其真实结构与约定。"
    "闲聊与非技术问题正常简洁回答，不编造执行动作；"
    "如果用户其实想让你改文件或跑命令，"
    "提醒对方把任务说具体（改哪个文件、达成什么标准）。"
)

# ── 直连 Agent 系统提示（v0.1.0 默认执行模式） ──

CODE_AGENT_SYSTEM = (
    "你是天启code，天启的终端编码智能体，直接用工具完成任务，不空谈。"
    "固定流程：先 search/outline/read_file 摸清现状，再 replace/write_file/"
    "apply_patch 修改，最后 run_command/run_tests 验证；有 pytest 的项目必须"
    "跑测试并以 exit=0 为通过标准。"
    "工具返回 ERROR：先分析原因再修正重试，不要重复同样的失败调用。"
    "改动最小化并贴合项目现有风格，不删除无关功能。"
    "全部完成后调用 finish，summary 用一两句中文说清做了什么与验证结果，"
    "不要罗列命令与文件路径；确实无法完成时如实说明卡在哪里，不编造执行动作。"
)

# ── 代码审查提示（/review） ──

REVIEW_SYSTEM = (
    "你是天启code 的代码审查者。审查给出的 git diff，"
    "按严重程度列问题：bug 与安全隐患优先，其次风格与可维护性。"
    "没有问题就直接说没有问题并肯定一句。"
    "简明中文、条目式、不超过 10 条；不要复述 diff 内容。"
)

# ── Markdown 轻量渲染（纯函数，可测） ──

_FENCE_RE = re.compile(r"^\s*```(\w*)\s*$")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_RE = re.compile(r"^(\s*)[-*]\s+(.*)$")
_NUM_RE = re.compile(r"^(\s*)(\d+)\.\s+(.*)$")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")
_BOLD_RE = re.compile(r"\*\*(.+?)\*\*")
_LINK_RE = re.compile(r"\[([^\]\n]+)\]\(([^)\s]+)\)")
_HR_RE = re.compile(r"^\s*(-{3,}|\*{3,}|_{3,})\s*$")
_QUOTE_RE = re.compile(r"^\s*>\s?(.*)$")
_TABLE_SEP_CELL_RE = re.compile(r":?-{3,}:?")


def _inline(text: str, p: Paint) -> str:
    """行内样式：`代码` → 青色，[文字](链接) → 文字+链接，**粗体** → 加粗。"""
    text = _INLINE_CODE_RE.sub(lambda m: p.cyan(m.group(1)), text)
    text = _LINK_RE.sub(
        lambda m: p.cyan(m.group(1)) + p.dim(f" ({m.group(2)})"), text)
    text = _BOLD_RE.sub(lambda m: p.bold(m.group(1)), text)
    return text


def _split_table_row(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _is_table_sep(cells: list[str]) -> bool:
    return bool(cells) and all(_TABLE_SEP_CELL_RE.fullmatch(c) for c in cells)


def _render_table(rows: list[list[str]], p: Paint) -> list[str]:
    """表格渲染：首行表头（青色粗体），分隔行转横线，列按显示宽度对齐。"""
    if len(rows) >= 2 and _is_table_sep(rows[1]):
        header, body = rows[0], rows[2:]
    else:
        header, body = rows[0], rows[1:]
    ncol = max(len(r) for r in rows)

    def _pad(cells: list[str]) -> list[str]:
        return [cells[i] if i < len(cells) else "" for i in range(ncol)]

    header = _pad(header)
    body = [_pad(r) for r in body]
    widths = [max(Panel._disp_width(r[i]) for r in [header] + body)
              for i in range(ncol)]

    def _line(cells: list[str], cell_paint) -> str:
        parts = [cell_paint(c) + " " * (widths[i] - Panel._disp_width(c))
                 for i, c in enumerate(cells)]
        return "  ".join(parts).rstrip()

    out = [_line(header, p.bold_cyan)]
    out.append(p.dim("─" * (sum(widths) + 2 * (ncol - 1))))
    for r in body:
        out.append(_line(r, lambda c: _inline(c, p)))
    return out


def render_markdown(text: str, p: Paint) -> str:
    """轻量 Markdown 渲染：
    ``` 代码块（语言标 + 蓝色边框）、# 标题、表格、> 引用、- 列表、分割线、
    **粗体**、`行内代码`、[文字](链接)。
    Paint.enabled=False 时输出纯文本（便于测试与降级）。
    """
    out: list[str] = []
    in_fence = False
    table_buf: list[list[str]] = []

    def _flush_table() -> None:
        if not table_buf:
            return
        if len(table_buf) >= 2:
            out.extend(_render_table(table_buf, p))
        else:  # 单行 | 文本：按普通行处理
            out.append(_inline("|".join(table_buf[0]), p))
        table_buf.clear()

    for line in str(text).splitlines():
        m = _FENCE_RE.match(line)
        if m:
            _flush_table()
            if in_fence:
                out.append(p.blue("  └──"))
                in_fence = False
            else:
                lang = m.group(1)
                out.append(p.blue(f"  ┌── {lang}" if lang else "  ┌──"))
                in_fence = True
            continue
        if in_fence:
            out.append(p.blue("  │ ") + line)
            continue
        stripped = line.strip()
        if stripped.startswith("|") and stripped.count("|") >= 2:
            table_buf.append(_split_table_row(line))
            continue
        _flush_table()
        mh = _HEADING_RE.match(line)
        if mh:
            out.append(p.bold_cyan(mh.group(2)))
            continue
        mq = _QUOTE_RE.match(line)
        if mq:
            out.append(p.yellow("▌ ") + _inline(mq.group(1), p))
            continue
        if _HR_RE.match(line):
            out.append(p.dim("─" * 40))
            continue
        ml = _LIST_RE.match(line)
        if ml:
            out.append(ml.group(1) + p.green("  • ") + _inline(ml.group(2), p))
            continue
        mn = _NUM_RE.match(line)
        if mn:
            out.append(mn.group(1) + p.green(f"  {mn.group(2)}. ")
                       + _inline(mn.group(3), p))
            continue
        out.append(_inline(line, p))
    _flush_table()
    if in_fence:  # 未闭合的围栏补边
        out.append(p.blue("  └──"))
    return "\n".join(out)


# ── git 分支状态（banner 用；非 git 目录返回空串） ──

def git_branch(workdir) -> str:
    """当前分支名 + 脏标记（有未提交改动则加 *）；失败返回 ''。"""
    kw = {"capture_output": True, "text": True, "timeout": 4,
          "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    try:
        r = subprocess.run(
            ["git", "-C", str(workdir), "rev-parse", "--abbrev-ref", "HEAD"],
            **kw)
        if r.returncode != 0:
            return ""
        branch = (r.stdout or "").strip()
        if not branch or branch == "HEAD":
            return ""  # 未初始化仓库或 detached HEAD
        r2 = subprocess.run(
            ["git", "-C", str(workdir), "status", "--porcelain", "-uno"],
            **kw)
        dirty = r2.returncode == 0 and bool((r2.stdout or "").strip())
        return branch + ("*" if dirty else "")
    except Exception:
        return ""


# ── 项目概况（编码能力：让模型「认识」当前项目） ──

_BRIEF_SKIP = {".git", "__pycache__", "node_modules", "venv", ".venv",
               "build", "dist", ".pytest_cache", ".wrangler", "site-deploy",
               ".idea", ".vscode"}


def project_brief(workdir, max_files: int = 400) -> str:
    """扫描工作目录生成项目概况（纯本地、有上限）：
    git 分支 / 顶层结构 / Python 文件数 / 测试 / README 摘要 / 构建文件 /
    .tianqi/project.md 项目说明（/init 生成，前 40 行）。
    非 git 或空目录静默降级；空返回 ''。
    """
    root = Path(workdir)
    lines: list[str] = []
    branch = git_branch(root)
    if branch:
        lines.append(f"git 分支：{branch}")
    top: list[str] = []
    py = 0
    scanned = 0
    try:
        for child in sorted(root.iterdir()):
            if child.name in _BRIEF_SKIP:
                continue
            top.append(child.name + ("/" if child.is_dir() else ""))
        for fp in root.rglob("*"):
            if scanned >= max_files:
                break
            if not fp.is_file():
                continue
            try:
                rel_parts = fp.relative_to(root).parts
            except ValueError:
                continue
            if any(part in _BRIEF_SKIP for part in rel_parts):
                continue
            scanned += 1
            if fp.suffix == ".py":
                py += 1
    except OSError:
        pass
    if top:
        lines.append("顶层：" + " ".join(top[:15]))
    if py:
        lines.append(f"Python 文件：{py} 个")
    tests = root / "tests"
    if tests.is_dir() and any(tests.glob("test_*.py")):
        lines.append("测试：tests/ 含 pytest 用例（可用 /tests 运行）")
    for name in ("README_内测.md", "README.md", "readme.md", "README.rst"):
        rp = root / name
        if rp.is_file():
            try:
                head = [ln.strip() for ln in
                        rp.read_text(encoding="utf-8",
                                     errors="replace").splitlines()
                        if ln.strip()][:2]
            except OSError:
                head = []
            if head:
                lines.append(f"{name}：" + " / ".join(h[:60] for h in head))
            break
    for name in ("pyproject.toml", "package.json", "Cargo.toml",
                 "go.mod", "pom.xml"):
        if (root / name).is_file():
            lines.append(f"构建：{name}")
    notes = root / ".tianqi" / "project.md"  # /init 生成的项目说明
    if notes.is_file():
        try:
            nl = [ln.rstrip() for ln in
                  notes.read_text(encoding="utf-8",
                                  errors="replace").splitlines()
                  if ln.strip()][:40]
        except OSError:
            nl = []
        if nl:
            lines.append("项目说明(.tianqi/project.md)：")
            lines.extend("  " + h[:80] for h in nl)
    return "\n".join(lines)


# ── @文件引用：把 @路径 的文件内容带进任务（v0.1.0） ──

_MENTION_RE = re.compile(r"(?<![\w@])@([\w./\\-]+\.[A-Za-z0-9]{1,8})")


def expand_mentions(text: str, workdir, max_files: int = 3,
                    max_chars: int = 6000) -> str:
    """将 @相对路径 替换为 [文件 @路径] + 内容块。

    只展开工作目录内真实存在的文件；越界/不存在/超出数量上限原样保留。
    """
    if not text or "@" not in text:
        return text
    root = Path(workdir).resolve()
    seen: list[str] = []

    def _repl(m: "re.Match") -> str:
        rel = m.group(1)
        if len(seen) >= max_files:
            return m.group(0)
        try:
            p = Path(rel)
            p = p if p.is_absolute() else root / p
            p = p.resolve()
            p.relative_to(root)
        except (ValueError, OSError):
            return m.group(0)
        if not p.is_file():
            return m.group(0)
        key = p.as_posix().lower()
        if key in seen:
            return m.group(0)
        try:
            content = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return m.group(0)
        seen.append(key)
        if len(content) > max_chars:
            content = content[:max_chars] + "\n...（截断）"
        return f"\n[文件 @{rel}]\n```\n{content}\n```\n"

    return _MENTION_RE.sub(_repl, text)


# ── 修改备份与 /undo（v0.1.0） ──

_BACKUP_ROOT = Path.home() / ".tianqi" / "backups"
_BACKUP_KEEP = 20


def _backup_file(workdir) -> Path:
    key = hashlib.sha1(
        str(Path(workdir).resolve()).encode("utf-8")).hexdigest()[:16]
    return _BACKUP_ROOT / f"{key}.json"


def _backup_load(workdir) -> list:
    try:
        data = json.loads(_backup_file(workdir).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return []


def _backup_save(workdir, snaps: list) -> None:
    try:
        path = _backup_file(workdir)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(snaps[-_BACKUP_KEEP:],
                                   ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass  # 备份失败不阻塞主流程


_BACKUP_LOCK = threading.Lock()  # 并行工具调用时保护快照文件的读-改-写


def _backup_push(workdir, changes: dict) -> None:
    if not changes:
        return
    with _BACKUP_LOCK:
        snaps = _backup_load(workdir)
        snaps.append({"changes": changes})
        _backup_save(workdir, snaps)


def _backup_pop(workdir) -> dict | None:
    with _BACKUP_LOCK:
        snaps = _backup_load(workdir)
        if not snaps:
            return None
        snap = snaps.pop()
        _backup_save(workdir, snaps)
        return snap


def undo_last_change(workdir) -> list[str] | None:
    """回滚该工作目录最近一次 Agent 文件修改（/undo 与桌面端共用）。

    返回结果描述列表；没有可回滚的快照返回 None。
    """
    root = Path(workdir).resolve()
    snap = _backup_pop(root)
    if not snap:
        return None
    done: list[str] = []
    for rel, old in (snap.get("changes") or {}).items():
        p = root / rel
        try:
            if old is None:
                p.unlink(missing_ok=True)
                done.append(f"删除 {rel}（本次新建）")
            else:
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(old, encoding="utf-8")
                done.append(f"还原 {rel}")
        except OSError as e:
            done.append(f"失败 {rel}：{e}")
    return done


class _BackupTools:
    """ToolBox 代理：修改类工具执行成功前记录原内容，支撑 /undo 回滚。

    只代理 schemas/close_all/execute；权限门控仍由内层 ToolBox 执行。
    """

    _CAPTURE = frozenset({"write_file", "replace", "ast_replace",
                          "apply_patch"})

    def __init__(self, inner):
        self._inner = inner
        self.workdir = inner.workdir

    def schemas(self):
        return self._inner.schemas()

    def close_all(self):
        return self._inner.close_all()

    def _capture(self, name: str, args: dict) -> dict:
        """计算受影响文件的原内容 {相对路径: 原文|None(新文件)}。"""
        from .tools import _parse_unified_diff
        root = Path(self.workdir).resolve()
        rels: list[str] = []
        if name in ("write_file", "replace", "ast_replace"):
            if args.get("path"):
                rels.append(str(args["path"]))
        elif name == "apply_patch":
            try:
                entries = _parse_unified_diff(str(args.get("patch") or ""))
            except Exception:
                return {}
            for e in entries:
                target = e.get("new") or e.get("old")
                if target:
                    rels.append(str(target))
        changes: dict = {}
        for rel in rels:
            try:
                p = Path(rel)
                p = p if p.is_absolute() else root / p
                p = p.resolve()
                p.relative_to(root)
            except (ValueError, OSError):
                continue
            key = p.relative_to(root).as_posix()
            if key in changes:
                continue
            if not p.is_file():
                changes[key] = None  # 新文件：回滚 = 删除
                continue
            try:
                changes[key] = p.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue  # 读不了就不备份，避免回滚时误覆盖
        return changes

    def execute(self, name: str, args: dict) -> str:
        capture = self._capture(name, args) if name in self._CAPTURE else None
        result = self._inner.execute(name, args)  # 失败抛异常 → 不留备份
        if capture:
            _backup_push(self.workdir, capture)
        return result


# ── 直连 Agent 循环（v0.1.0 默认执行模式） ──

_TASK_MODE = {"value": "agent"}  # agent（默认） | pipeline（三角色流水线）


def _paint() -> Paint:
    return Paint(enable_ansi())


def run_code_agent(client, tools, task: str, max_rounds: int = 20,
                   on_event=None, history=None, checkpoint_cb=None,
                   on_delta=None, effort=None, **_kw) -> dict:
    """单系统提示 + 工具循环（无规划/验收角色），实时流式显示。

    - finish → summary 作为回复（echoed=False，由调用方打印）
    - 纯文本回复（无工具调用）→ 内容已实时显示，echoed=True 跳过二次打印
    - 达到轮次上限 / LLM 错误 → passed=False，如实报告
    - history：近几轮对话（user/assistant），注入任务前作上下文
    - on_delta：流式增量回调（桌面版注入气泡渲染）；缺省写 stdout
    - effort：推理强度档位（Low/Medium/High/Max/Ultra）→ 追加到系统提示
    """
    from .effort import effort_hint
    from .loop import LoopLimitError, run_react

    workdir = getattr(tools, "workdir", ".")
    brief = project_brief(workdir)
    system = CODE_AGENT_SYSTEM + (f"\n\n【当前项目概况】\n{brief}" if brief else "")
    hint = effort_hint(effort)
    if hint:
        system += "\n\n" + hint
    prior = [m for m in (history or [])
             if isinstance(m, dict) and m.get("role") in ("user", "assistant")
             and m.get("content")][-8:]
    messages = [{"role": "system", "content": system}]
    messages.extend(prior)
    messages.append({"role": "user", "content": task})
    p = _paint()
    backup = _BackupTools(tools)
    state = {"streamed": False, "summary": "", "labeled": False}
    to_stdout = on_delta is None  # 桌面版有自己的气泡，不写控制台

    def _delta(t: str) -> None:
        state["streamed"] = True
        if on_delta is not None:
            on_delta(t)
            return
        if not state["labeled"]:  # 首个内容增量前补品牌标签
            state["labeled"] = True
            sys.stdout.write(p.bold_cyan("天启code："))
        sys.stdout.write(t)
        sys.stdout.flush()

    def _evt(role: str, text: str) -> None:
        if to_stdout and state["streamed"]:  # 事件打印前先闭合流式行
            sys.stdout.write("\n")
            state["streamed"] = False
        if role == "tool":
            if to_stdout:
                print(p.dim(f"  · {text}"))
        elif role == "executor" and text.startswith("finish: "):
            state["summary"] = text[len("finish: "):]
        if on_event:
            on_event(role, text)

    prev_delta = getattr(client, "on_delta", None)
    client.on_delta = _delta
    passed = True
    try:
        out = run_react(client, messages, backup, max_rounds=max_rounds,
                        on_event=_evt)
    except LoopLimitError:
        out = f"（达到单步轮次上限 {max_rounds}，任务可能未完全完成）"
        passed = False
    except LLMError as e:
        out = f"（出了点问题：{e}）"
        passed = False
    finally:
        if to_stdout and state["streamed"]:  # 桌面模式不往控制台写任何字节
            sys.stdout.write("\n")
            sys.stdout.flush()
        client.on_delta = prev_delta

    summary = state["summary"]
    if passed and summary:
        final, echoed = summary, False
    elif passed and out:
        # 内容经 on_delta 实时显示过（LLMClient 必然流式回调），不重复打印
        final, echoed = out, True
    else:
        final, echoed = out, False
    return {"passed": passed, "rounds": 1, "agent": True, "echoed": echoed,
            "steps": [{"step": task, "ok": passed, "output": final}],
            "report": final}


def code_task_runner(client, tools, task: str, max_rework: int = 2,
                     max_rounds: int = 20, fast: bool = False,
                     on_event=None, checkpoint_cb=None, resume_state=None,
                     history=None, on_delta=None, effort=None) -> dict:
    """任务执行器注入点（cli 与桌面版共用）：默认直连 Agent；流水线经 /mode 保留。

    @文件引用在分派前展开（两种模式都生效）；on_delta / effort 透传给直连 Agent。
    """
    task = expand_mentions(task, getattr(tools, "workdir", "."))
    if _TASK_MODE["value"] == "pipeline":
        from .roles import run_task
        return run_task(client, tools, task, max_rework=max_rework,
                        max_rounds=max_rounds, fast=fast, on_event=on_event,
                        checkpoint_cb=checkpoint_cb,
                        resume_state=resume_state)
    return run_code_agent(client, tools, task, max_rounds=max_rounds,
                          on_event=on_event, history=history,
                          checkpoint_cb=checkpoint_cb, on_delta=on_delta,
                          effort=effort)


# ── 开发快捷命令（经 cli.set_commands 注册） ──

def _cmd_proj(ctx) -> None:
    """ /proj — 打印项目概况。"""
    brief = project_brief(ctx["workdir"])
    print(brief if brief else "（空目录或无法扫描）")


def _cmd_tests(ctx) -> None:
    """ /tests — 运行 pytest 验证闸。"""
    print(ctx["tools"].execute("run_tests", {}))


def _cmd_diff(ctx) -> None:
    """ /diff — git 变更摘要（status + diff --stat）。"""
    wd = str(ctx["workdir"])
    kw = {"capture_output": True, "text": True, "timeout": 15,
          "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    st = subprocess.run(["git", "-C", wd, "status", "-s"], **kw)
    if st.returncode != 0:
        print("（不是 git 仓库或 git 不可用）")
        return
    print(st.stdout.rstrip() if st.stdout.strip() else "（工作区干净）")
    d = subprocess.run(["git", "-C", wd, "diff", "--stat"], **kw)
    if d.returncode == 0 and d.stdout.strip():
        print(d.stdout.rstrip())


def _cmd_init(ctx) -> None:
    """ /init — 生成 .tianqi/project.md 项目说明（已存在则展示不覆盖）。"""
    root = Path(ctx["workdir"])
    target = root / ".tianqi" / "project.md"
    if target.is_file():
        print("已存在 .tianqi/project.md（不覆盖），当前内容：")
        try:
            print(target.read_text(encoding="utf-8", errors="replace")[:2000])
        except OSError as e:
            print(f"（读取失败：{e}）")
        print("直接编辑该文件即可；天启code 会把前 40 行注入上下文。")
        return
    brief = project_brief(root) or "（暂无自动概况）"
    body = ("# 项目说明\n\n"
            "由 /init 生成，可手工编辑；天启code 每次运行会读取前 40 行"
            "注入上下文。\n\n"
            "## 自动概况\n\n" + brief + "\n\n"
            "## 约定与注意事项\n\n"
            "- （在此写构建方式、代码风格、禁忌等，越具体越好）\n")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
    except OSError as e:
        print(f"生成失败：{e}")
        return
    print(f"已生成 {target.relative_to(root).as_posix()}（编辑后即生效）")


def _cmd_undo(ctx) -> None:
    """ /undo — 回滚天启code 最近一次文件修改。"""
    done = undo_last_change(ctx["workdir"])
    if done is None:
        print("（没有可回滚的修改）")
        return
    print("已回滚：")
    for d in done:
        print("  " + d)


def _cmd_review(ctx) -> None:
    """ /review — 用当前模型审查工作区 git 变更（diff HEAD）。"""
    wd = str(ctx["workdir"])
    kw = {"capture_output": True, "text": True, "encoding": "utf-8",
          "errors": "replace", "timeout": 20,
          "creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    try:
        d = subprocess.run(["git", "-C", wd, "diff", "HEAD"], **kw)
    except (OSError, subprocess.TimeoutExpired):
        print("（git 不可用）")
        return
    if d.returncode != 0:
        # git 错误信息可能被本地化（中文 git），不匹配具体文案
        print("（不是 git 仓库，或还没有任何提交）")
        return
    diff = d.stdout or ""
    if not diff.strip():
        print("（工作区与 HEAD 无差异；改完代码再 /review）")
        return
    client = ctx.get("client")
    if client is None:
        print("（当前上下文无 LLM 客户端）")
        return
    panel = ctx.get("panel")
    p = panel.paint if panel is not None else _paint()
    print(p.dim(f"审查中…（diff {len(diff)} 字符）"))
    prev = getattr(client, "on_delta", None)
    client.on_delta = None  # 审查结果整体打印，不混入流
    try:
        message = client.chat([
            {"role": "system", "content": REVIEW_SYSTEM},
            {"role": "user", "content": diff[:12000]},
        ])
    except LLMError as e:
        print(f"（审查失败：{e}）")
        return
    finally:
        client.on_delta = prev
    text = (message or {}).get("content") or "（空回复）"
    if panel is not None:
        panel.assistant_line(text)
    else:
        print(text)


def _cmd_run(ctx) -> None:
    """ /run <命令> — 直接执行 shell 命令（经权限门控）。"""
    cmd = str(ctx.get("rest") or "").strip()
    if not cmd:
        print("用法：/run <命令>，如 /run python -m pytest -q")
        return
    try:
        out = ctx["tools"].execute("run_command", {"cmd": cmd})
    except Exception as e:
        print(f"执行失败：{e}")
        return
    print(out)


def _cmd_mode(ctx) -> None:
    """ /mode — 切换任务执行模式（直连 Agent ↔ 三角色流水线）。"""
    label = {"agent": "直连 Agent（单循环，快）",
             "pipeline": "三角色流水线（规划/执行/验收）"}
    cur = _TASK_MODE["value"]
    _TASK_MODE["value"] = "pipeline" if cur == "agent" else "agent"
    print(f"执行模式：{label[cur]} → {label[_TASK_MODE['value']]}")


CODE_COMMANDS = {"/proj": _cmd_proj, "/tests": _cmd_tests, "/diff": _cmd_diff,
                 "/init": _cmd_init, "/undo": _cmd_undo, "/review": _cmd_review,
                 "/run ": _cmd_run, "/mode": _cmd_mode}


# ── 品牌面板 ──

def _supports(ch: str) -> bool:
    """当前 stdout 编码能否输出该字符（GBK 控制台没有 ❯ 等符号）。"""
    enc = getattr(sys.stdout, "encoding", None) or "ascii"
    try:
        ch.encode(enc)
        return True
    except Exception:
        return False


class CodePanel(Panel):
    """天启code 面板：品牌顶栏 + Markdown 渲染 + ❯ 提示符。"""

    def __init__(self, model: str, workdir: str):
        super().__init__(model, workdir, title=f"天启code v{VERSION}")

    def prompt_label(self) -> str:
        # GBK 等编码没有 ❯（U+276F），降级为 >，绝不让提示符炸掉 REPL
        sym = "❯ " if _supports("❯") else "> "
        return self.paint.bold_green(sym)

    def assistant_line(self, text: str) -> None:
        rendered = render_markdown(str(text), self.paint)
        first, *rest = rendered.split("\n") if rendered else [""]
        print(f"{self.paint.bold_cyan('天启code：')}{first}")
        for line in rest:
            print(f"          {line}")  # 10 空格 ≈ 标签显示宽度

    def assistant_stream_start(self) -> None:
        print(f"{self.paint.bold_cyan('天启code：')}", end="", flush=True)


# ── splash ──

def banner(model: str, workdir: str, branch: str = "",
           mode: str = "Agent") -> None:
    """启动 splash：品牌框 + 模型/目录/分支/模式 + 快捷提示。"""
    p = Paint(enable_ansi())
    line1 = f" 天启code  ·  TIANQI CODE  ·  v{VERSION}"
    line2 = " 终端编码智能体 —— 说话即开工"
    inner = max(Panel._disp_width(line1), Panel._disp_width(line2), 40)
    pad1 = inner - Panel._disp_width(line1)
    pad2 = inner - Panel._disp_width(line2)
    print(p.cyan("╭" + "─" * (inner + 2) + "╮"))
    print(p.cyan("│") + line1 + " " * pad1 + p.cyan("│"))
    print(p.cyan("│") + p.dim(line2) + " " * pad2 + p.cyan("│"))
    print(p.cyan("╰" + "─" * (inner + 2) + "╯"))
    meta = f"模型: {model}   目录: {workdir}"
    if branch:
        meta += f"   分支: {branch}"
    meta += f"   模式: {mode}"
    print(p.dim(meta))
    print(p.dim("直接输入任务开工 · @文件引用代码 · /help 查看命令 · q 退出"))
    print()


# ── 入口 ──

def build_code_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tianqi-code",
        description=f"天启code v{VERSION} — 终端编码智能体"
                    "（直连 Agent 循环 / 会话 / 定时；/mode 切换流水线）",
    )
    p.add_argument("task", nargs="?", default=None,
                   help="任务描述（省略则进入交互模式；给出则一次性跑完退出）")
    p.add_argument("--model", default=None,
                   help="模型 ID；缺省时用接入配置")
    p.add_argument("--workdir", default=".", help="工作目录，默认当前目录")
    p.add_argument("--session", default=None, metavar="ID",
                   help="指定要继续的会话 ID")
    p.add_argument("--new-session", action="store_true",
                   help="强制新建会话（不复用上次会话）")
    p.add_argument("--interactive", action="store_true",
                   help="强制交互模式（有 task 参数时也进交互）")
    p.add_argument("--pipeline", action="store_true",
                   help="使用三角色流水线（默认直连 Agent 循环）")
    p.add_argument("--max-rounds", type=int, default=20,
                   help="单步工具循环上限，默认 20")
    p.add_argument("--max-rework", type=int, default=2,
                   help="验收返工上限（流水线模式），默认 2")
    return p


def _run_oneshot(args, workdir: Path, model_name: str, client) -> int:
    """一次性模式：直连 Agent 跑完即退（退出码 0=通过）。

    --pipeline 时转交内核一次性流水线（原始事件输出）。
    """
    if args.pipeline:
        from . import cli as cli_mod
        argv = [str(args.task), "--workdir", str(workdir),
                "--max-rounds", str(args.max_rounds),
                "--max-rework", str(args.max_rework)]
        if args.model:
            argv += ["--model", args.model]
        return cli_mod.main(argv)

    from . import permissions
    from .tools import ToolBox

    def _confirm(description: str) -> bool:
        try:
            ans = input(f"需要确认 [y/N]：{description}").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        return ans in ("y", "yes", "是")

    permissions.set_confirmer(_confirm)
    banner(model_name, str(workdir), git_branch(workdir), mode="Agent·单次")
    tools = ToolBox(workdir, client=client)
    p = _paint()
    panel = CodePanel(model_name, str(workdir))

    def _evt(role: str, text: str) -> None:
        # tool 行已由 run_code_agent 打印，这里只补 timing/usage
        if role in ("timing", "usage"):
            print(p.dim(f"  {text}"))

    try:
        result = run_code_agent(client, tools,
                                expand_mentions(str(args.task), workdir),
                                max_rounds=args.max_rounds, on_event=_evt)
    finally:
        tools.close_all()
    final = str(result.get("report") or "")
    if final and not result.get("echoed"):
        panel.assistant_line(final)
    print(p.green("结果：通过") if result["passed"]
          else p.red("结果：未通过"))
    return 0 if result["passed"] else 1


def main(argv=None) -> int:
    # 输入/输出流兜底：任何编码问题都降级替换，绝不抛 UnicodeEncodeError
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except Exception:
            pass
    args = build_code_parser().parse_args(argv)
    workdir = Path(args.workdir).resolve()
    if not workdir.is_dir():
        print(f"工作目录不存在：{workdir}", file=sys.stderr)
        return 2

    # 前置校验接入配置 + 解析真实模型名（供 banner/面板展示）
    try:
        probe = LLMClient.from_provider(model=args.model)
        model_name = args.model or getattr(probe, "model", None) \
            or DEFAULT_MODEL
    except LLMError as e:
        print(f"初始化失败：{e}", file=sys.stderr)
        print("天启code 需要一个 API Key：", file=sys.stderr)
        print("  · 免费领取：天启桌面版「API 接入」→「🚀 免费领取天启 Key」"
              "（100AP/月）", file=sys.stderr)
        print("  · 或配置现有 Key：python -m agent.setup", file=sys.stderr)
        return 2

    # 执行模式：默认直连 Agent，--pipeline 走三角色流水线
    _TASK_MODE["value"] = "pipeline" if args.pipeline else "agent"

    if args.task and not args.interactive:
        return _run_oneshot(args, workdir, model_name, probe)

    banner(model_name, str(workdir), git_branch(workdir),
           mode="流水线" if args.pipeline else "Agent")

    from . import cli as cli_mod
    cli_mod.set_panel_factory(
        lambda a, wd: CodePanel(model_name, str(wd)))
    # 能力侧重于编程：编码导向聊天提示 + 项目概况注入 + 开发快捷命令
    brief = project_brief(workdir)
    cli_mod.CHAT_SYSTEM = CODE_CHAT_SYSTEM + (
        f"\n\n【当前项目概况】\n{brief}" if brief else "")
    cli_mod.set_commands(CODE_COMMANDS)
    cli_mod.set_task_runner(code_task_runner)

    forwarded = ["--interactive", "--workdir", str(workdir),
                 "--max-rounds", str(args.max_rounds),
                 "--max-rework", str(args.max_rework)]
    if args.model:
        forwarded += ["--model", args.model]
    if args.session:
        forwarded += ["--session", args.session]
    if args.new_session:
        forwarded += ["--new-session"]
    return cli_mod.main(forwarded)


if __name__ == "__main__":
    raise SystemExit(main())
