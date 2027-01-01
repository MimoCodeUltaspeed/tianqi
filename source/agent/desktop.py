"""天启 V1.8 — 桌面版（tkinter，深空浩瀚配色，DeepSeek 式布局）。"""

from __future__ import annotations

import copy
import hashlib
import json
import queue
import re
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .cli import (
    _GREETING_RE,
    _GREETING_REPLY,
    _is_task_like,
    _needs_clarification,
    CHAT_BUDGET_TOKENS,
    CHAT_SYSTEM,
    CLARIFY_SYSTEM,
    build_chat_messages,
    pairs_to_history,
    looks_like_fake_tool,
    parse_clarify,
    route_task,
)
from .context import estimate_messages
from .evolve import (REFLECT_THRESHOLD, load_proposals, maybe_observe,
                     pending_count, reflect, status_summary)
from .llm import DEFAULT_MODEL, LLMClient, LLMError
from . import effort as effort_mod
from . import permissions, provider as provider_mod, scheduler
from .code import code_task_runner, expand_mentions, undo_last_change
from .roles import run_task
from .loop import emit_timing
from .runlog import RunLogger
from .sessions import SessionStore
from .tools import ToolBox

APP_VERSION = "2.1"  # 桌面端版本号（V2.1：Docker 镜像版正式纳入发布 + 工作台体验打磨）

# ── V2.0 工作台 / 自主智能体 辅助常量与纯函数 ──

TOOL_ICONS = {
    "read_file": "📖", "write_file": "✍", "replace": "🔧", "apply_patch": "🩹",
    "ast_replace": "🩹", "outline": "🗂", "find_symbol": "🔎",
    "run_command": "▶", "run_tests": "🧪", "git": "🌿",
    "web_search": "🔎", "web_fetch": "🌐", "browse": "🖥",
    "todo": "📝", "delegate": "🤖", "question": "❓", "finish": "🏁",
}


def tool_card_text(name: str) -> str:
    """工具调用可视化卡片文案：图标 + 工具名。"""
    name = str(name or "tool")
    return f"{TOOL_ICONS.get(name, '🛠')} {name}"


def research_topic_of(text: str) -> str | None:
    """识别深度研究指令：/research 主题 或 /研究 主题 → 主题；否则 None。"""
    m = re.match(r"^\s*/(?:research|研究)\s+(.+)$", str(text or ""), flags=re.I | re.S)
    return m.group(1).strip() if m else None


def _clone_client(client):
    """每个后台任务一份浅拷贝客户端：on_delta / last_timing 互不干扰（多会话并行流式）。"""
    try:
        return copy.copy(client)
    except Exception:
        return client


def _ensure_session_id(sess: dict) -> str:
    if not sess.get("id"):
        sess["id"] = _new_session_id()
    return sess["id"]


def _session_index(sessions: list, sid: str) -> int:
    for i, s in enumerate(sessions):
        if s.get("id") == sid:
            return i
    return -1


# 工作区文件树：跳过的重型/隐藏目录
WS_SKIP_DIRS = frozenset({
    ".git", "__pycache__", "node_modules", "venv", ".venv", "dist", "build",
    ".pytest_cache", ".wrangler", "site-deploy", ".idea", ".vscode", ".tianqi",
})


def build_workspace_tree(root, max_depth: int = 3, max_entries: int = 300) -> list:
    """扫描工作目录生成文件树（纯函数；跳过重型目录，深度/条目有上限）。"""
    root = Path(root).resolve()
    state = {"n": 0}

    def walk(d: Path, depth: int) -> list:
        if depth > max_depth:
            return []
        try:
            children = sorted(d.iterdir(),
                              key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return []
        out = []
        for p in children:
            if state["n"] >= max_entries:
                break
            try:
                is_dir = p.is_dir()
            except OSError:
                continue
            if is_dir and (p.name in WS_SKIP_DIRS or p.name.startswith(".")):
                continue
            state["n"] += 1
            node = {"name": p.name, "path": str(p),
                    "rel": p.relative_to(root).as_posix(),
                    "is_dir": is_dir, "children": []}
            if is_dir:
                node["children"] = walk(p, depth + 1)
            out.append(node)
        return out

    return walk(root, 1)


def load_todo_items(workdir, todo_root=None) -> list:
    """读取当前工作目录的待办（与 tools.ToolBox._todo 同一存储文件）。"""
    root = Path(todo_root) if todo_root else (Path.home() / ".tianqi" / "todos")
    key = hashlib.sha1(str(Path(workdir).resolve()).encode("utf-8")).hexdigest()[:16]
    path = root / f"{key}.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError):
        return []
    if not isinstance(data, list):
        return []
    out = []
    for it in data:
        if isinstance(it, dict):
            out.append({"text": str(it.get("text") or ""),
                        "done": bool(it.get("done"))})
        else:
            out.append({"text": str(it), "done": False})
    return out


def format_queue_time(ts) -> str:
    """定时任务时间戳 → 本地 'MM-DD HH:MM'。"""
    try:
        import datetime as _dt
        return _dt.datetime.fromtimestamp(float(ts)).strftime("%m-%d %H:%M")
    except Exception:
        return "-"


# ── 推理强度（Low / Medium / High / Max / Ultra）：持久化 + 滑块映射 + 模型名短写 ──

EFFORT_PATH = Path.home() / ".tianqi" / "effort.json"


def load_effort(path=None) -> str:
    p = Path(path) if path else EFFORT_PATH
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        data = None
    val = data.get("effort") if isinstance(data, dict) else ""
    return effort_mod.normalize_effort(val)


def save_effort(level: str, path=None) -> None:
    p = Path(path) if path else EFFORT_PATH
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"effort": effort_mod.normalize_effort(level)},
                                ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def effort_index(x: float, width: float, n: int = 5, pad: float = 16.0) -> int:
    """滑块横坐标 → 档位索引（0..n-1）。"""
    usable = max(1.0, float(width) - 2 * pad)
    frac = min(1.0, max(0.0, (float(x) - pad) / usable))
    return int(round(frac * max(0, n - 1)))


def short_model_name(model: str, max_len: int = 17) -> str:
    """模型名短写：去前缀取末段；超长截断加省略号（胶囊展示用）。"""
    s = str(model or "").strip()
    if "/" in s:
        s = s.rsplit("/", 1)[-1]
    if not s:
        return "未选模型"
    return s if len(s) <= max_len else s[:max_len - 1] + "…"


class Cancelled(Exception):
    """用户点击「停止」触发的协作式取消（在流式增量或下一次模型/工具调用前生效）。"""


class _CancelProxy:
    """LLM 客户端代理：每次 chat 前检查取消事件；on_delta / last_timing / last_usage 透传内层。"""

    def __init__(self, inner, cancel: threading.Event):
        self._inner = inner
        self._cancel = cancel

    @property
    def on_delta(self):
        return getattr(self._inner, "on_delta", None)

    @on_delta.setter
    def on_delta(self, fn):
        self._inner.on_delta = fn

    @property
    def on_reasoning(self):
        return getattr(self._inner, "on_reasoning", None)

    @on_reasoning.setter
    def on_reasoning(self, fn):
        self._inner.on_reasoning = fn

    @property
    def last_timing(self):
        return getattr(self._inner, "last_timing", None)

    @property
    def last_usage(self):
        return getattr(self._inner, "last_usage", None)

    def chat(self, *a, **k):
        if self._cancel.is_set():
            raise Cancelled()
        return self._inner.chat(*a, **k)

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _CancelTools:
    """ToolBox 代理：每个工具执行前检查取消事件（已开始的长命令无法打断，步骤间可中断）。"""

    def __init__(self, inner, cancel: threading.Event):
        self._inner = inner
        self._cancel = cancel

    @property
    def workdir(self):
        return self._inner.workdir

    def schemas(self):
        return self._inner.schemas()

    def close_all(self):
        return self._inner.close_all()

    def execute(self, name, args):
        if self._cancel.is_set():
            raise Cancelled()
        return self._inner.execute(name, args)

    def __getattr__(self, name):
        return getattr(self._inner, name)


def export_session_markdown(session: dict, version: str = APP_VERSION,
                            exported_at: str | None = None) -> str:
    """V1.9：把会话导出为 Markdown（只含 user / assistant 消息，不导状态行/系统提示）。"""
    title = str((session or {}).get("title") or "新对话")
    if exported_at is None:
        import datetime as _dt
        exported_at = _dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    out = [f"# {title}", "", f"> 导出自 天启 V{version} · {exported_at}", ""]
    for who, text in (session or {}).get("messages") or []:
        if who == "user":
            out += ["## 🧑 用户", "", str(text), ""]
        elif who == "assistant":
            out += ["## 🤖 天启", "", str(text), ""]
    if len(out) <= 4:
        out.append("（暂无对话内容）")
    return "\n".join(out).rstrip() + "\n"

# ── 深空浩瀚配色（与官网一致：深色底 + 星蓝渐变点缀） ──
# 注：WHITE 为历史变量名，现表示「主表面色」（顶栏/输入区/弹窗底）
WHITE = "#0E1527"        # 主表面色
CANVAS_BG = "#0A101E"    # 对话画布底
SIDEBAR_BG = "#070B16"   # 侧栏底
BORDER = "#232C45"
BLUE = "#5B8CFF"         # 主蓝（星蓝）
BLUE_DARK = "#436FDB"
BLUE_LIGHT = "#1C2A4A"   # 用户气泡/选中
BLUE_PALE = "#182036"    # 悬浮底
TEXT = "#EDF2FF"         # 主文字
TEXT_SUB = "#98A2BF"     # 次级文字
GREEN = "#3DDC97"
RED = "#FF7576"
CODE_BG = "#111A30"      # 代码块底
ON_BLUE = "#FFFFFF"      # 蓝底按钮上的文字

FONT = ("Microsoft YaHei UI", 11)
FONT_B = ("Microsoft YaHei UI", 11, "bold")
FONT_SM = ("Microsoft YaHei UI", 10)
FONT_MONO = ("Consolas", 11)

MODELS = [
    "xiaomi/mimo-v2.6-flash",
    "xiaomi/mimo-v2.6-pro",
    "xiaomi/mimo-v2.6-pro-ultraspeed",
]

HELP_TEXT = ("直接用文字输入即可：提问会直接回答；"
             "写清要做的事（例如创建、修改、运行某文件）会自动执行完整流程；"
             "需要补充信息时它会先问你。回车发送，Shift+Enter 换行。"
             "输入 @文件路径（如 @agent/code.py）可把文件内容带进对话；"
             "/undo 回滚最近一次文件修改，/mode 切换 Agent / 流水线执行模式。"
             "顶栏：■ 停止 可中断生成/任务，重试 重跑上一条，导出 把对话存成 Markdown。"
             "设置类快捷键（如 /设置）可在「设置」里修改。")

INPUT_HINT = "输入消息，回车发送（Shift+Enter 换行）…"
HINT_FG = "#59648A"        # 提示文字灰
BAR_BG = "#0B1122"         # 状态栏底
BAR_GREEN = "#3DDC97"
BAR_AMBER = "#FFC53D"
USER_BUBBLE_BORDER = "#34548F"  # 用户气泡描边
CODE_FG = "#7CDBFF"             # 代码块文字
LANGHDR_FG = "#8FA6CF"          # 代码块语言头
BAR_TRACK = "#1A2340"           # 上下文用量条底槽
SB_THUMB = "#2B3B66"            # 滚动条滑块

# ── 深 / 浅双主题调色板（BLUE/BLUE_DARK/ON_BLUE 两套共用，不参与切换） ──
DARK_PALETTE = {
    "WHITE": "#0E1527", "CANVAS_BG": "#0A101E", "SIDEBAR_BG": "#070B16",
    "BORDER": "#232C45", "BLUE_LIGHT": "#1C2A4A", "BLUE_PALE": "#182036",
    "TEXT": "#EDF2FF", "TEXT_SUB": "#98A2BF", "GREEN": "#3DDC97",
    "RED": "#FF7576", "CODE_BG": "#111A30", "HINT_FG": "#59648A",
    "BAR_BG": "#0B1122", "BAR_GREEN": "#3DDC97", "BAR_AMBER": "#FFC53D",
    "USER_BUBBLE_BORDER": "#34548F", "CODE_FG": "#7CDBFF",
    "LANGHDR_FG": "#8FA6CF", "BAR_TRACK": "#1A2340", "SB_THUMB": "#2B3B66",
}
LIGHT_PALETTE = {
    "WHITE": "#F4F6FB", "CANVAS_BG": "#FFFFFF", "SIDEBAR_BG": "#EDF1F9",
    "BORDER": "#D6DDEB", "BLUE_LIGHT": "#E4ECFF", "BLUE_PALE": "#EEF3FF",
    "TEXT": "#1B2438", "TEXT_SUB": "#5B6580", "GREEN": "#12B76A",
    "RED": "#E5484D", "CODE_BG": "#F1F4FA", "HINT_FG": "#98A2BF",
    "BAR_BG": "#F0F3FA", "BAR_GREEN": "#12B76A", "BAR_AMBER": "#D97706",
    "USER_BUBBLE_BORDER": "#B9CBF3", "CODE_FG": "#0E7490",
    "LANGHDR_FG": "#5B6580", "BAR_TRACK": "#DDE4F2", "SB_THUMB": "#A9B6D4",
}
THEME_PATH = Path.home() / ".tianqi" / "theme"


def _apply_palette(name: str) -> dict:
    """把整套调色板写入模块全局；返回 旧色→新色 映射（给已建控件换色）。"""
    pal = LIGHT_PALETTE if name == "light" else DARK_PALETTE
    mapping: dict = {}
    g = globals()
    for k, new in pal.items():
        old = g.get(k)
        if isinstance(old, str) and old.lower() != new.lower():
            mapping[old.lower()] = new
        g[k] = new
    return mapping


# 换色遍历：要跟随主题的控件配置项 / 其中属于「前景色」的子集
_RECOLOR_OPTS = ("bg", "fg", "highlightbackground", "highlightcolor",
                 "insertbackground", "selectbackground", "selectforeground",
                 "activebackground", "activeforeground")
_FG_OPTS = ("fg", "activeforeground", "selectforeground", "insertbackground")


SHORTCUTS_PATH = Path.home() / ".tianqi" / "shortcuts.json"
DEFAULT_SHORTCUTS = {
    "/设置": "settings",
    "/api": "api",
    "/帮助": "help",
    "/日志": "log",
    "/清屏": "clear",
    "/自迭代": "evolve",
    "/undo": "undo",
    "/mode": "mode",
    "/retry": "retry",
}
SHORTCUT_ACTION_LABELS = {
    "settings": "打开设置",
    "api": "打开 API 接入",
    "help": "显示帮助",
    "log": "打开过程日志",
    "clear": "清空当前对话",
    "evolve": "查看自迭代状态",
    "undo": "回滚刚才的修改（/undo）",
    "mode": "切换执行模式（/mode）",
    "retry": "重试上一条（/retry）",
}


def load_shortcuts(path=SHORTCUTS_PATH) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return dict(DEFAULT_SHORTCUTS)
    if not isinstance(data, dict):
        return dict(DEFAULT_SHORTCUTS)
    out = dict(DEFAULT_SHORTCUTS)
    for k, v in data.items():
        if isinstance(k, str) and k.startswith("/") and v in SHORTCUT_ACTION_LABELS:
            out[k] = v
    return out


def save_shortcuts(mapping: dict, path=SHORTCUTS_PATH) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = {}
    for k, v in (mapping or {}).items():
        if isinstance(k, str) and k.startswith("/") and v in SHORTCUT_ACTION_LABELS:
            clean[k] = v
    path.write_text(json.dumps(clean, ensure_ascii=False, indent=2),
                    encoding="utf-8")


def shortcut_action(text: str, mapping: dict) -> str | None:
    key = (text or "").strip()
    if not key.startswith("/"):
        return None
    return mapping.get(key)


# ── Markdown 表格（纯函数，便于测试） ──

_MD_TABLE_SEP_CELL_RE = re.compile(r":?-{3,}:?")


def _md_disp_units(s: str) -> int:
    """显示宽度：CJK 等宽字符按 2 列算（表格对齐用）。"""
    return sum(2 if ord(ch) > 0x2E7F else 1 for ch in s)


def format_md_table(lines: list[str]) -> list[str]:
    """把一组 | 表格行格式化为按显示宽度对齐的等宽文本。

    第二行全是 --- 样式时视为表头分隔行（不显示）；列数取各行最大值，缺列补空。
    """
    rows = [[c.strip() for c in ln.strip().strip("|").split("|")] for ln in lines]
    if len(rows) >= 2 and any(rows[1]) and all(
            _MD_TABLE_SEP_CELL_RE.fullmatch(c) for c in rows[1] if c):
        header, body = rows[0], rows[2:]
    else:
        header, body = rows[0], rows[1:]
    ncol = max(len(r) for r in rows)

    def _pad(r: list[str]) -> list[str]:
        return r + [""] * (ncol - len(r))

    header = _pad(header)
    body = [_pad(r) for r in body]
    widths = [max(_md_disp_units(r[i]) for r in [header] + body)
              for i in range(ncol)]

    def _line(cells: list[str]) -> str:
        return "  ".join(c + " " * (widths[i] - _md_disp_units(c))
                         for i, c in enumerate(cells)).rstrip()

    out = [_line(header), "─" * max(1, sum(widths) + 2 * (ncol - 1))]
    out.extend(_line(r) for r in body)
    return out


def parse_questions(raw: str) -> list:
    """从模型输出提取澄清问题列表（严格 JSON 数组）；失败返回 []。"""
    s = (raw or "").strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s.lower().startswith("json"):
            s = s[4:]
        s = s.strip()
    try:
        data = json.loads(s)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, list):
        return []
    return [str(q).strip() for q in data if str(q).strip()][:3]


def chat_messages(sess_pairs: list, task: str, effort: str | None = None) -> list:
    """会话 (who, text) 序列 + 当前句 → 带记忆的 LLM 消息列表。

    当前 user 句可能已被 _add_message 落地（真实流程），此时不重复追加。
    effort：推理强度档位（Low/Medium/High/Max/Ultra）。
    """
    history = pairs_to_history(sess_pairs)
    if history and history[-1] == {"role": "user", "content": task}:
        history = history[:-1]
    return build_chat_messages(history, task, effort=effort)


# ── 会话持久化（重启桌面后历史仍在） ──

SESSIONS_PATH = Path.home() / ".tianqi" / "sessions.json"
_LOG_CAP = 2000
_SESSION_DEFAULT = {"title": "新对话", "messages": [], "log": []}


def save_sessions(path, sessions: list) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(sessions, ensure_ascii=False, indent=1),
                    encoding="utf-8")


def load_sessions(path) -> list:
    path = Path(path)
    if not path.is_file():
        return [dict(_SESSION_DEFAULT)]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return [dict(_SESSION_DEFAULT)]
    if not isinstance(data, list) or not data:
        return [dict(_SESSION_DEFAULT)]
    out = []
    for s in data:
        if not isinstance(s, dict):
            continue
        # JSON 里元组变回了列表，这里恢复 (who, text) 元组
        msgs = [(str(w), str(t)) for w, t in s.get("messages", [])]
        log = [str(x) for x in s.get("log", [])][-_LOG_CAP:]
        out.append({"title": str(s.get("title", "新对话")),
                    "messages": msgs, "log": log})
    return out or [dict(_SESSION_DEFAULT)]


# ── SessionStore 适配（V1.5：与 CLI 统一存储；旧 sessions.json 自动迁移） ──

def _new_session_id() -> str:
    import time as _t
    import uuid as _u
    return f"d{int(_t.time() * 1000)}-{_u.uuid4().hex[:6]}"


def session_to_store(sess: dict) -> dict:
    """桌面会话（(who, text) 元组）→ SessionStore 条目。"""
    return {
        "id": sess.get("id") or _new_session_id(),
        "title": str(sess.get("title") or "新对话"),
        "messages": [{"role": str(w), "content": str(t)}
                     for w, t in sess.get("messages", [])],
        "log": [str(x) for x in sess.get("log", [])],
        "meta": {"source": "desktop"},
    }


def session_from_store(data: dict) -> dict:
    """SessionStore 条目 → 桌面会话（兼容旧元组格式）。"""
    msgs = []
    for m in (data.get("messages") or []):
        if isinstance(m, dict):
            msgs.append((str(m.get("role", "")), str(m.get("content", ""))))
        elif isinstance(m, (list, tuple)) and len(m) == 2:
            msgs.append((str(m[0]), str(m[1])))
    return {"id": data.get("id"),
            "title": str(data.get("title") or "新对话"),
            "messages": msgs,
            "log": [str(x) for x in (data.get("log") or [])]}


def load_desktop_sessions(store: SessionStore, legacy_path=SESSIONS_PATH) -> list:
    """优先读 SessionStore；否则迁移旧 sessions.json；都没有 → 新会话。"""
    items = store.list()
    if items:
        out = []
        for it in items:
            data = store.load(it["id"])
            if data:
                out.append(session_from_store(data))
        if out:
            return out
    legacy = load_sessions(Path(legacy_path))
    migrated = []
    for d in legacy:
        entry = session_to_store(d)
        try:
            store.save(entry)
        except OSError:
            continue
        migrated.append(session_from_store(entry))
    if migrated:
        return migrated
    return [session_from_store(session_to_store({}))]


def save_desktop_sessions(store: SessionStore, sessions: list) -> None:
    for d in sessions:
        entry = session_to_store(d)
        d["id"] = entry["id"]  # 回填，保证后续保存 id 稳定
        store.save(entry)


def is_evolv_command(text: str) -> bool:
    return text.strip() == "自迭代"


class DesktopApp:
    CONFIRM_TIMEOUT = 300  # 危险操作确认最长等待（秒），超时拒绝

    def __init__(self, model: str | None, workdir: str,
                 max_rounds: int = 20, max_rework: int = 2):
        self.client: LLMClient | None = None
        try:
            use = model if model and model != DEFAULT_MODEL else None
            self.client = LLMClient.from_provider(model=use)
        except LLMError:
            self.client = None
        self.workdir = Path(workdir).resolve()
        self.tools = ToolBox(self.workdir, client=self.client)
        permissions.set_confirmer(self._confirm_via_dialog)
        self.logger = RunLogger(tag="desktop")  # P4 统计（/stats 同源）
        # L4：定时任务轮询（忙时跳过本轮）
        self._runner = scheduler.QueueRunner(
            interval=30,
            should_run=lambda: not self.busy and not self.streaming,
            on_done=self._on_sched_done)
        self._runner.start()
        self.max_rounds = max_rounds
        self.max_rework = max_rework
        self.q: queue.Queue = queue.Queue()
        self.busy = False
        self.exec_mode = "agent"  # 任务执行模式：agent（直连 Agent 循环，默认）| pipeline（三角色流水线）
        self._reflect_pending = False  # 反思请求挂起（当前回合结束后触发）
        self._last_source = "chat"  # 上一条 assistant 回复来源（纠正识别用）
        self.streaming = False
        self._stream_buf = ""
        self._last_stream_appended = False  # 上一轮流式内容是否落成了助手气泡（空白内容不落）
        self._welfare_banner = None        # 首页福利横幅（收到后台发放的福利后出现）
        self._welfare_banner_lbl = None
        self._cancel = threading.Event()   # 当前活跃会话的取消事件（每会话任务独立）
        self._jobs: dict[str, dict] = {}   # V2.0：按会话 id 记录后台任务（多会话并行）
        self._step_idx = 0
        self._total_steps = 0
        # 会话历史：持久化到统一 SessionStore（~/.tianqi/sessions/），
        # 旧 sessions.json 首次启动自动迁移
        self._store = SessionStore()
        self.sessions = load_desktop_sessions(self._store, SESSIONS_PATH)
        self.active = 0
        self._open_tabs: list[str] = []    # V2.0：顶部多会话标签（打开的会话 id）
        self.effort = load_effort()        # 推理强度档位（Low/Medium/High/Max/Ultra，持久化）
        self.shortcuts = load_shortcuts()
        # 主题：读取上次选择；浅色则先换调色板再建 UI（否则全部按深色建）
        try:
            raw = (THEME_PATH.read_text(encoding="utf-8").strip()
                   if THEME_PATH.exists() else "dark")
        except OSError:
            raw = "dark"
        self.theme = "light" if raw == "light" else "dark"
        if self.theme == "light":
            _apply_palette("light")
        self._build_ui()
        self._render_session()
        self._sync_tabs()
        if self.client is None:
            self.root.after(80, self._show_api_setup)

    @staticmethod
    def _new_session(title: str) -> dict:
        return {"title": title, "messages": [], "log": []}

    # ── UI 搭建 ──

    def _build_ui(self) -> None:
        self.root = tk.Tk()
        self.root.title(f"天启 V{APP_VERSION}")
        self.root.geometry("900x640")
        self.root.minsize(720, 480)
        self.root.configure(bg=CANVAS_BG)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        # ttk 样式（模型下拉框 / 滚动条；切换主题时复用）
        self._style_ttk()

        # 左侧栏 + 右主区
        self.sidebar = tk.Frame(self.root, bg=SIDEBAR_BG, width=220)
        self.sidebar.pack(side="left", fill="y")
        self.sidebar.pack_propagate(False)
        main = tk.Frame(self.root, bg=CANVAS_BG)
        main.pack(side="left", fill="both", expand=True)

        self._build_sidebar()
        self._build_main(main)

    def _build_sidebar(self) -> None:
        tk.Label(self.sidebar, text=f"天启 V{APP_VERSION}", bg=SIDEBAR_BG, fg=BLUE,
                 font=("Microsoft YaHei UI", 12, "bold")).pack(
            anchor="w", padx=14, pady=(14, 8))

        new_btn = tk.Button(self.sidebar, text="+  新对话",
                            command=self._new_chat, bg=BLUE, fg=ON_BLUE,
                            activebackground=BLUE_DARK, activeforeground=ON_BLUE,
                            font=FONT_B, relief="flat", cursor="hand2",
                            anchor="w", padx=14)
        new_btn.pack(fill="x", padx=10, pady=(0, 8), ipady=5)

        # V2.0 工作台侧栏：三标签（会话 / 文件 / 计划）
        tabs = tk.Frame(self.sidebar, bg=SIDEBAR_BG)
        tabs.pack(fill="x", padx=8, pady=(0, 4))
        self._side_tab_btns: dict = {}
        for key, label in (("sessions", "会话"), ("files", "文件"), ("plans", "计划")):
            b = tk.Button(tabs, text=label,
                          command=lambda k=key: self._switch_side_tab(k),
                          bg=SIDEBAR_BG, fg=TEXT_SUB, activebackground=BLUE_LIGHT,
                          activeforeground=TEXT, font=FONT_SM, relief="flat",
                          cursor="hand2", bd=0)
            b.pack(side="left", expand=True, fill="x", ipady=3)
            self._side_tab_btns[key] = b

        self._side_body = tk.Frame(self.sidebar, bg=SIDEBAR_BG)
        self._side_body.pack(fill="both", expand=True)

        # —— 会话面板 ——
        self._sess_panel = tk.Frame(self._side_body, bg=SIDEBAR_BG)
        tk.Label(self._sess_panel, text="历史会话", bg=SIDEBAR_BG, fg=TEXT_SUB,
                 font=FONT_SM).pack(anchor="w", padx=14)
        list_frame = tk.Frame(self._sess_panel, bg=SIDEBAR_BG)
        list_frame.pack(fill="both", expand=True, padx=6, pady=(4, 0))
        scroll = ttk.Scrollbar(list_frame, orient="vertical")
        scroll.pack(side="right", fill="y")
        self.hist_list = tk.Listbox(
            list_frame, bg=SIDEBAR_BG, fg=TEXT, font=FONT_SM,
            selectbackground=BLUE_LIGHT, selectforeground=TEXT,
            selectborderwidth=0, highlightthickness=0, relief="flat",
            activestyle="none", yscrollcommand=scroll.set, bd=0)
        self.hist_list.pack(fill="both", expand=True)
        scroll.config(command=self.hist_list.yview)
        self.hist_list.bind("<<ListboxSelect>>", self._on_select_session)
        self.hist_list.bind("<Button-3>", self._on_hist_menu)

        # —— 文件面板（工作区文件树 → 点击预览） ——
        self._files_panel = tk.Frame(self._side_body, bg=SIDEBAR_BG)
        ws_head = tk.Frame(self._files_panel, bg=SIDEBAR_BG)
        ws_head.pack(fill="x", padx=8, pady=(0, 2))
        self._ws_label = tk.Label(ws_head, text="工作区", bg=SIDEBAR_BG,
                                  fg=TEXT_SUB, font=FONT_SM, anchor="w")
        self._ws_label.pack(side="left", padx=(6, 0))
        tk.Button(ws_head, text="刷新", command=self._refresh_file_tree,
                  bg=SIDEBAR_BG, fg=BLUE, activebackground=BLUE_LIGHT,
                  font=FONT_SM, relief="flat", cursor="hand2", bd=0).pack(
            side="right", padx=(0, 6))
        tf = tk.Frame(self._files_panel, bg=SIDEBAR_BG)
        tf.pack(fill="both", expand=True, padx=6, pady=(2, 0))
        tscroll = ttk.Scrollbar(tf, orient="vertical")
        tscroll.pack(side="right", fill="y")
        self.file_tree = ttk.Treeview(tf, show="tree", selectmode="browse",
                                      yscrollcommand=tscroll.set, height=12)
        self.file_tree.pack(side="left", fill="both", expand=True)
        tscroll.config(command=self.file_tree.yview)
        self.file_tree.bind("<ButtonRelease-1>", self._on_tree_click)
        self._tree_paths: dict = {}

        # —— 计划面板（待办 + 定时任务） ——
        self._plans_panel = tk.Frame(self._side_body, bg=SIDEBAR_BG)
        ph = tk.Frame(self._plans_panel, bg=SIDEBAR_BG)
        ph.pack(fill="x", padx=8, pady=(0, 2))
        tk.Label(ph, text="📋 待办（当前工作目录）", bg=SIDEBAR_BG, fg=BLUE,
                 font=FONT_SM, anchor="w").pack(side="left", padx=(6, 0))
        tk.Button(ph, text="刷新", command=self._refresh_plans, bg=SIDEBAR_BG,
                  fg=BLUE, activebackground=BLUE_LIGHT, font=FONT_SM,
                  relief="flat", cursor="hand2", bd=0).pack(side="right", padx=(0, 6))
        self._todo_box = tk.Frame(self._plans_panel, bg=SIDEBAR_BG)
        self._todo_box.pack(fill="x", padx=12)
        sh = tk.Frame(self._plans_panel, bg=SIDEBAR_BG)
        sh.pack(fill="x", padx=8, pady=(10, 2))
        tk.Label(sh, text="⏰ 定时任务", bg=SIDEBAR_BG, fg=BLUE,
                 font=FONT_SM, anchor="w").pack(side="left", padx=(6, 0))
        tk.Button(sh, text="＋ 添加", command=self._add_sched_dialog,
                  bg=SIDEBAR_BG, fg=BLUE, activebackground=BLUE_LIGHT,
                  font=FONT_SM, relief="flat", cursor="hand2", bd=0).pack(
            side="right", padx=(0, 6))
        self._sched_box = tk.Frame(self._plans_panel, bg=SIDEBAR_BG)
        self._sched_box.pack(fill="x", padx=12)

        # 侧栏底部功能按钮（两行 × 4）
        bottom = tk.Frame(self.sidebar, bg=SIDEBAR_BG)
        bottom.pack(fill="x", padx=6, pady=6)
        for i, (text, cmd) in enumerate((
                ("设置", self._show_settings), ("API 接入", self._show_api_setup),
                ("日志", self._show_log), ("统计", self._show_stats),
                ("图片", self._pick_image), ("研究", self._research_dialog),
                ("自迭代", self._show_evolve), ("帮助", self._show_help))):
            b = tk.Button(bottom, text=text, command=cmd, bg=WHITE, fg=TEXT_SUB,
                          activebackground=BLUE_LIGHT, activeforeground=TEXT,
                          font=FONT_SM, relief="flat", cursor="hand2",
                          bd=1, highlightbackground=BORDER)
            b.grid(row=i // 4, column=i % 4, sticky="ew", padx=2, pady=2, ipady=2)
        for c in range(4):
            bottom.grid_columnconfigure(c, weight=1)

        self._side_tab = ""
        self._switch_side_tab("sessions")
        self._refresh_file_tree()
        self._refresh_plans()

    # ── V2.0 工作台：侧栏标签 / 文件树预览 / 待办与定时计划 ──

    def _switch_side_tab(self, key: str) -> None:
        panels = {"sessions": self._sess_panel, "files": self._files_panel,
                  "plans": self._plans_panel}
        for p in panels.values():
            p.pack_forget()
        panel = panels.get(key)
        if panel is not None:
            panel.pack(fill="both", expand=True)
        self._side_tab = key
        for k, b in self._side_tab_btns.items():
            b.configure(fg=TEXT if k == key else TEXT_SUB,
                        bg=BLUE_LIGHT if k == key else SIDEBAR_BG)
        if key == "files":
            self._refresh_file_tree()
        elif key == "plans":
            self._refresh_plans()

    def _refresh_file_tree(self) -> None:
        tree = getattr(self, "file_tree", None)
        if tree is None:
            return
        try:
            tree.delete(*tree.get_children(""))
        except Exception:
            pass
        self._tree_paths = {}
        try:
            self._ws_label.configure(text=Path(self.workdir).name or str(self.workdir))
        except Exception:
            pass
        nodes = build_workspace_tree(self.workdir)

        def add(parent_iid, items):
            for n in items:
                iid = tree.insert(
                    parent_iid, "end",
                    text=(("📁 " if n["is_dir"] else "📄 ") + n["name"]),
                    open=False)
                self._tree_paths[iid] = (n["path"], n["is_dir"])
                add(iid, n.get("children") or [])

        try:
            add("", nodes)
        except Exception:
            pass

    def _on_tree_click(self, event) -> None:
        tree = self.file_tree
        iid = tree.identify_row(event.y)
        if not iid:
            return
        info = self._tree_paths.get(iid)
        if not info:
            return
        path, is_dir = info
        if is_dir:
            try:
                tree.item(iid, open=not bool(tree.item(iid, "open")))
            except Exception:
                pass
        else:
            self._preview_file(Path(path))

    def _preview_file(self, path: Path) -> None:
        """点击文件 → 弹窗只读预览（二进制/超大文件友好降级）。"""
        path = Path(path)
        try:
            data = path.read_bytes()
        except OSError as e:
            self._add_message("sys", f"预览失败：{e}")
            return
        if b"\x00" in data[:2048]:
            text = "（二进制文件，暂不支持预览）"
        else:
            text = data.decode("utf-8", "replace")
            if len(text) > 200000:
                text = text[:200000] + "\n\n...（内容过长，已截断，仅预览前 200000 字符）"
        win = tk.Toplevel(self.root)
        win.title(f"预览 · {path.name}")
        win.geometry("760x580")
        win.configure(bg=WHITE)
        win.transient(self.root)
        head = tk.Frame(win, bg=WHITE)
        head.pack(fill="x", padx=12, pady=(8, 4))
        tk.Label(head, text=str(path), bg=WHITE, fg=TEXT_SUB, font=FONT_SM,
                 anchor="w").pack(side="left", fill="x", expand=True)
        tk.Button(head, text="关闭", command=win.destroy, bg=WHITE, fg=BLUE,
                  activebackground=BLUE_PALE, font=FONT_SM, relief="flat",
                  cursor="hand2", bd=1, highlightbackground=BORDER).pack(
            side="right", ipady=2)
        frame = tk.Frame(win, bg=WHITE)
        frame.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        sb = ttk.Scrollbar(frame, orient="vertical")
        sb.pack(side="right", fill="y")
        txt = tk.Text(frame, bg=WHITE, fg=TEXT, font=FONT_MONO, wrap="none",
                      relief="flat", bd=0, yscrollcommand=sb.set)
        txt.pack(side="left", fill="both", expand=True)
        sb.config(command=txt.yview)
        txt.insert("1.0", text)
        txt.configure(state="disabled")
        self._preview_win = win

    def _refresh_plans(self) -> None:
        box = getattr(self, "_todo_box", None)
        if box is None:
            return
        for w in box.winfo_children():
            w.destroy()
        items = load_todo_items(self.workdir)
        if not items:
            tk.Label(box, text="（暂无待办——任务里用 todo 工具规划时会自动出现）",
                     bg=SIDEBAR_BG, fg=TEXT_SUB, font=FONT_SM, wraplength=180,
                     justify="left", anchor="w").pack(fill="x")
        else:
            for it in items[:12]:
                mark = "☑" if it["done"] else "☐"
                color = TEXT_SUB if it["done"] else TEXT
                tk.Label(box, text=f"{mark} {it['text']}", bg=SIDEBAR_BG,
                         fg=color, font=FONT_SM, wraplength=180,
                         justify="left", anchor="w").pack(fill="x", pady=1)
        sbox = getattr(self, "_sched_box", None)
        if sbox is None:
            return
        for w in sbox.winfo_children():
            w.destroy()
        try:
            q = scheduler.load_queue()
        except Exception:
            q = []
        if not q:
            tk.Label(sbox, text="（暂无定时任务——点「＋ 添加」设定时间与任务）",
                     bg=SIDEBAR_BG, fg=TEXT_SUB, font=FONT_SM, wraplength=180,
                     justify="left", anchor="w").pack(fill="x")
            return
        for t in q[:10]:
            row = tk.Frame(sbox, bg=SIDEBAR_BG)
            row.pack(fill="x", pady=1)
            tid = t.get("id")
            tk.Button(row, text="×", command=lambda x=tid: self._del_sched(x),
                      bg=SIDEBAR_BG, fg=RED, activebackground=BLUE_LIGHT,
                      font=FONT_SM, relief="flat", cursor="hand2", bd=0).pack(
                side="right")
            when = format_queue_time(t.get("run_at") or 0)
            rep = {"daily": "每天", "hourly": "每小时"}.get(t.get("repeat"), "一次")
            tk.Label(row, text=f"{when} · {rep} · {str(t.get('text') or '')[:16]}",
                     bg=SIDEBAR_BG, fg=TEXT, font=FONT_SM, wraplength=160,
                     justify="left", anchor="w").pack(side="left", fill="x",
                                                      expand=True)

    def _del_sched(self, tid) -> None:
        try:
            scheduler.remove_task(tid)
        except Exception:
            pass
        self._refresh_plans()

    def _add_sched_dialog(self) -> None:
        """V2.0 自主定时任务：桌面端可视化添加（时间 / 任务 / 重复）。"""
        win = tk.Toplevel(self.root)
        win.title("添加定时任务")
        win.configure(bg=WHITE)
        win.geometry("480x300")
        win.transient(self.root)
        tk.Label(win, text="让天启到点自动执行任务（后台轮询；忙时自动让路）",
                 bg=WHITE, fg=TEXT_SUB, font=FONT_SM, anchor="w").pack(
            fill="x", padx=16, pady=(14, 6))
        tk.Label(win, text="时间（HH:MM 或 +30m / +2h）", bg=WHITE, fg=TEXT,
                 font=FONT_SM, anchor="w").pack(fill="x", padx=16)
        when_var = tk.StringVar(value="+30m")
        tk.Entry(win, textvariable=when_var, font=FONT, bg=WHITE, fg=TEXT,
                 insertbackground=TEXT, relief="flat", highlightbackground=BORDER,
                 highlightthickness=1).pack(fill="x", padx=16, pady=(2, 8), ipady=4)
        tk.Label(win, text="任务内容", bg=WHITE, fg=TEXT, font=FONT_SM,
                 anchor="w").pack(fill="x", padx=16)
        text_entry = tk.Entry(win, font=FONT, bg=WHITE, fg=TEXT,
                              insertbackground=TEXT, relief="flat",
                              highlightbackground=BORDER, highlightthickness=1)
        text_entry.pack(fill="x", padx=16, pady=(2, 8), ipady=4)
        tk.Label(win, text="重复", bg=WHITE, fg=TEXT, font=FONT_SM,
                 anchor="w").pack(fill="x", padx=16)
        rep_var = tk.StringVar(value="一次")
        ttk.Combobox(win, textvariable=rep_var, values=["一次", "每天", "每小时"],
                     state="readonly", font=FONT_SM).pack(fill="x", padx=16,
                                                          pady=(2, 8))

        def ok():
            try:
                run_at = scheduler.parse_when(when_var.get().strip())
            except ValueError as e:
                messagebox.showinfo("定时任务", str(e), parent=win)
                return
            text = text_entry.get().strip()
            if not text:
                messagebox.showinfo("定时任务", "请填写任务内容", parent=win)
                return
            rep = {"一次": None, "每天": "daily", "每小时": "hourly"}[rep_var.get()]
            try:
                scheduler.add_task(text, run_at, workdir=str(self.workdir),
                                   repeat=rep)
            except Exception as e:
                messagebox.showinfo("定时任务", f"添加失败：{e}", parent=win)
                return
            win.destroy()
            self._refresh_plans()
            self._add_message("sys",
                              f"已添加定时任务：{format_queue_time(run_at)} · {text}")

        row = tk.Frame(win, bg=WHITE)
        row.pack(fill="x", padx=16, pady=10)
        tk.Button(row, text="添加", command=ok, bg=BLUE, fg=ON_BLUE,
                  activebackground=BLUE_DARK, font=FONT, relief="flat",
                  cursor="hand2", padx=16, pady=4).pack(side="right")
        tk.Button(row, text="取消", command=win.destroy, bg=WHITE, fg=TEXT_SUB,
                  activebackground=BLUE_PALE, font=FONT, relief="flat",
                  cursor="hand2", bd=1, highlightbackground=BORDER, padx=12,
                  pady=4).pack(side="right", padx=8)
        text_entry.focus_set()

    def _build_main(self, main: tk.Frame) -> None:
        # 顶栏：模型下拉 + 停止 / 重试 / 导出 / 清屏 / 主题
        top = tk.Frame(main, bg=WHITE, height=44, highlightbackground=BORDER,
                       highlightthickness=1)
        top.pack(fill="x")
        top.pack_propagate(False)
        self._main_frame = main   # 福利横幅挂载点（pack after=top）
        self._top_bar = top
        tk.Label(top, text="对话", bg=WHITE, fg=TEXT, font=FONT_B).pack(
            side="left", padx=(14, 6))
        self.title_lbl = tk.Label(top, text="", bg=WHITE, fg=TEXT_SUB,
                                  font=FONT_SM)
        self.title_lbl.pack(side="left", padx=(0, 10))
        self.model_var = tk.StringVar(
            value=self.client.model if self.client else "")  # client 未配置时不崩，稍后弹 API 设置
        self.model_combo = ttk.Combobox(top, textvariable=self.model_var,
                                        values=MODELS, state="readonly",
                                        width=26, font=FONT_SM)
        self.model_combo.pack(side="left", pady=8)
        self.model_combo.bind("<<ComboboxSelected>>", self._on_model_change)
        self._refresh_models_async()
        self.stop_btn = tk.Button(
            top, text="■ 停止", command=self._stop_generation,
            bg=WHITE, fg=RED, activebackground=BLUE_PALE, font=FONT_SM,
            relief="flat", cursor="hand2", bd=1, highlightbackground=BORDER,
            state="disabled", disabledforeground=TEXT_SUB)
        self.stop_btn.pack(side="right", padx=(4, 12), ipady=2)
        tk.Button(top, text="重试", command=self._regenerate,
                  bg=WHITE, fg=BLUE, activebackground=BLUE_PALE,
                  font=FONT_SM, relief="flat", cursor="hand2",
                  bd=1, highlightbackground=BORDER).pack(side="right", padx=4, ipady=2)
        tk.Button(top, text="导出", command=self._export_markdown,
                  bg=WHITE, fg=TEXT_SUB, activebackground=BLUE_PALE,
                  font=FONT_SM, relief="flat", cursor="hand2",
                  bd=1, highlightbackground=BORDER).pack(side="right", padx=4, ipady=2)
        tk.Button(top, text="清屏", command=self._clear,
                  bg=WHITE, fg=TEXT_SUB, activebackground=BLUE_PALE,
                  font=FONT_SM, relief="flat", cursor="hand2",
                  bd=1, highlightbackground=BORDER).pack(side="right", padx=4, ipady=2)
        self.theme_btn = tk.Button(
            top, text="☀ 浅色" if self.theme == "dark" else "☾ 深色",
            command=self._toggle_theme, bg=WHITE, fg=TEXT_SUB,
            activebackground=BLUE_PALE, font=FONT_SM, relief="flat",
            cursor="hand2", bd=1, highlightbackground=BORDER)
        self.theme_btn.pack(side="right", padx=4, ipady=2)

        # V2.0：多会话标签栏（打开多个会话标签，切换不打断后台任务）
        self.tab_bar = tk.Frame(main, bg=WHITE, highlightbackground=BORDER,
                                highlightthickness=1)
        self.tab_bar.pack(fill="x")

        # 对话画布（可滚动）
        body = tk.Frame(main, bg=CANVAS_BG)
        body.pack(fill="both", expand=True)
        self.canvas = tk.Canvas(body, bg=CANVAS_BG, highlightthickness=0,
                                bd=0)
        vsb = ttk.Scrollbar(body, orient="vertical",
                            command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.msg_frame = tk.Frame(self.canvas, bg=CANVAS_BG)
        self._canvas_win = self.canvas.create_window(
            (0, 0), window=self.msg_frame, anchor="nw")
        self.msg_frame.bind(
            "<Configure>",
            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind(
            "<Configure>",
            lambda e: self.canvas.itemconfigure(self._canvas_win, width=e.width))
        self.canvas.bind_all("<MouseWheel>", self._on_canvas_wheel)

        # 底部状态栏（先于输入区打包 → 落在窗口最底，输入区在其上方）
        status = tk.Frame(main, bg=BAR_BG, height=26,
                          highlightbackground=BORDER, highlightthickness=1)
        status.pack(fill="x", side="bottom")
        status.pack_propagate(False)
        self.status_model = tk.Label(status, text="", bg=BAR_BG, fg=TEXT_SUB,
                                     font=FONT_SM)
        self.status_model.pack(side="left", padx=(14, 0))
        self.status_state = tk.Label(status, text="空闲", bg=BAR_BG,
                                     fg=BAR_GREEN, font=FONT_SM)
        self.status_state.pack(side="right", padx=(0, 14))
        self.status_msgs = tk.Label(status, text="", bg=BAR_BG, fg=TEXT_SUB,
                                    font=FONT_SM)
        self.status_msgs.pack(side="right", padx=(0, 18))
        self.status_ctx = tk.Label(status, text="", bg=BAR_BG, fg=TEXT_SUB,
                                   font=FONT_SM)
        self.status_ctx.pack(side="right", padx=(0, 6))
        self.ctx_canvas = tk.Canvas(status, width=112, height=6, bg=BAR_BG,
                                    highlightthickness=0)
        self.ctx_canvas.pack(side="right", padx=(0, 10), pady=10)

        # 输入区
        input_bar = tk.Frame(main, bg=WHITE, highlightbackground=BORDER,
                             highlightthickness=1)
        input_bar.pack(fill="x", side="bottom")
        self.input = tk.Text(input_bar, height=3, font=FONT, wrap="word",
                             bg=WHITE, fg=TEXT, insertbackground=TEXT,
                             relief="flat", bd=8, highlightthickness=0)
        self.input.pack(side="left", fill="both", expand=True, padx=(10, 4),
                        pady=8)
        self.input.bind("<Return>", self._on_enter)
        self.input.bind("<Shift-Return>", lambda e: None)  # 换行
        # 占位提示（未聚焦且为空时灰字）+ 多行自动增高
        self._hint_on = False
        self.input.tag_configure("hint", foreground=HINT_FG)
        self._show_hint()
        self.input.bind("<FocusIn>", self._on_input_focus)
        self.input.bind("<FocusOut>", self._on_input_focus)
        self.input.bind("<KeyRelease>", self._on_input_key)
        self.send_btn = tk.Button(input_bar, text="发送\nCtrl+↵",
                                  command=self._send, bg=BLUE, fg=ON_BLUE,
                                  activebackground=BLUE_DARK,
                                  activeforeground=ON_BLUE, font=FONT_SM,
                                  relief="flat", cursor="hand2", width=7)
        self.send_btn.pack(side="right", padx=(4, 10), pady=8, ipady=2)

        # 输入区上方：⚡ 推理强度滑块（Low/Medium/High/Max/Ultra）+ ⚡ 模型 · 档位 胶囊
        effort_bar = tk.Frame(main, bg=WHITE, highlightbackground=BORDER,
                              highlightthickness=1)
        effort_bar.pack(fill="x", side="bottom")
        tk.Label(effort_bar, text="⚡ 推理强度", bg=WHITE, fg=BLUE,
                 font=FONT_SM).pack(side="left", padx=(12, 4), pady=4)
        self.effort_lbl = tk.Label(
            effort_bar, text=self.effort, bg=WHITE, fg=BLUE,
            font=("Microsoft YaHei UI", 10, "bold"), width=7)
        self.effort_lbl.pack(side="left", padx=(0, 2))
        self.effort_canvas = tk.Canvas(
            effort_bar, width=216, height=46, bg=WHITE,
            highlightthickness=0, cursor="hand2")
        self.effort_canvas.pack(side="left", padx=(0, 8), pady=(2, 0))
        self.effort_canvas.bind("<Button-1>", self._on_effort_drag)
        self.effort_canvas.bind("<B1-Motion>", self._on_effort_drag)
        self.pill_canvas = tk.Canvas(
            effort_bar, width=232, height=28, bg=WHITE, highlightthickness=0)
        self.pill_canvas.pack(side="right", padx=(4, 12), pady=(2, 0))
        self._draw_effort_slider()
        self._draw_effort_pill()

        tk.Label(main, text=HELP_TEXT, bg=WHITE, fg=TEXT_SUB, font=FONT_SM,
                 anchor="w").pack(fill="x", padx=14, pady=(0, 4))

    # ── 推理强度滑块（Low / Medium / High / Max / Ultra）──

    def _draw_effort_slider(self) -> None:
        cv = getattr(self, "effort_canvas", None)
        if cv is None:
            return
        cv.delete("all")
        W = int(cv.cget("width"))
        y = 15
        x0, x1 = 16, W - 16
        levels = effort_mod.EFFORT_LEVELS
        idx = levels.index(self.effort) if self.effort in levels else 1
        cv.create_line(x0, y, x1, y, width=14, fill=BAR_TRACK,
                       capstyle=tk.ROUND)
        kx = x0 + (x1 - x0) * idx / max(1, len(levels) - 1)
        if kx > x0 + 2:
            cv.create_line(x0, y, kx, y, width=14, fill=BLUE,
                           capstyle=tk.ROUND)
            # 星点装饰（星光轨道）
            span = kx - x0
            for frac, dy, r in ((0.10, -4, 1.6), (0.24, 3, 1.2),
                                (0.38, -3, 1.0), (0.52, 4, 1.4),
                                (0.66, -4, 1.0), (0.78, 2, 1.2)):
                sx = x0 + span * frac
                if sx < kx - 10:
                    cv.create_oval(sx - r, y + dy - r, sx + r, y + dy + r,
                                   fill="#D7E5FF", outline="")
        cv.create_oval(kx - 11, y - 11, kx + 11, y + 11, fill="#F5F8FF",
                       outline="#C8D8FF")
        for i, lab in enumerate(levels):
            tx = x0 + (x1 - x0) * i / max(1, len(levels) - 1)
            cv.create_text(tx, y + 21, text=lab,
                           fill=BLUE if i == idx else TEXT_SUB,
                           font=("Microsoft YaHei UI", 7,
                                 "bold" if i == idx else "normal"))

    def _draw_effort_pill(self) -> None:
        cv = getattr(self, "pill_canvas", None)
        if cv is None:
            return
        cv.delete("all")
        W = int(cv.cget("width"))
        model = ""
        try:
            model = self.model_var.get()
        except Exception:
            pass
        text = f"⚡ {short_model_name(model)} · {self.effort}"
        cv.create_line(14, 14, W - 14, 14, width=26, fill=BLUE_LIGHT,
                       capstyle=tk.ROUND)
        cv.create_text(W / 2, 14, text=text, fill=BLUE,
                       font=("Microsoft YaHei UI", 9, "bold"))

    def _on_effort_drag(self, event) -> None:
        cv = self.effort_canvas
        idx = effort_index(event.x, int(cv.cget("width")),
                           len(effort_mod.EFFORT_LEVELS))
        level = effort_mod.EFFORT_LEVELS[idx]
        if level != self.effort:
            self._set_effort(level)

    def _set_effort(self, level: str) -> None:
        """设置推理强度档位（Low/Medium/High/Max/Ultra）→ 更新滑块/胶囊并持久化。"""
        self.effort = effort_mod.normalize_effort(level)
        try:
            if hasattr(self, "effort_lbl"):
                self.effort_lbl.configure(text=self.effort)
            self._draw_effort_slider()
            self._draw_effort_pill()
        except tk.TclError:
            pass
        save_effort(self.effort)

    # ── 消息渲染（无表情、蓝白气泡） ──

    def _render_session(self) -> None:
        for w in self.msg_frame.winfo_children():
            w.destroy()
        for job in self._jobs.values():
            job["live_row"] = None          # 旧实时气泡已随界面销毁
        self._live_row = None
        sess = self.sessions[self.active]
        for i, (who, text) in enumerate(sess["messages"]):
            self._render_message(who, text, i)
        sid = _ensure_session_id(sess)
        job = self._jobs.get(sid)
        if job and job.get("streaming"):
            # 切回正在流式输出的会话：按已累积缓冲重建实时气泡
            row = self._new_live_assistant()
            job["live_row"] = row
            self._live_row = row
            if job.get("buf"):
                self._render_live(row, job["buf"])
        self._after_render()
        self._sync_title()
        self._update_status()

    def _render_message(self, who: str, text: str, idx: int | None = None) -> None:
        if who == "user":
            row = tk.Frame(self.msg_frame, bg=CANVAS_BG)
            row.pack(fill="x", padx=18, pady=(10, 0))
            bubble = tk.Frame(row, bg=BLUE_LIGHT, highlightthickness=1,
                              highlightbackground=USER_BUBBLE_BORDER)
            bubble.pack(anchor="e")
            lbl = tk.Label(bubble, text=text, bg=BLUE_LIGHT, fg=TEXT,
                           font=FONT, wraplength=520, justify="left",
                           padx=12, pady=8, anchor="w")
            lbl.pack()
            lbl.bind("<Button-3>",
                     lambda e, i=idx, t=text: self._user_msg_menu(e, i, t))
        elif who == "assistant":
            self._render_assistant(text)
        elif who == "reasoning":
            self._render_reasoning(text)
        elif who == "tool":
            # V2.0 工具调用可视化卡片
            row = tk.Frame(self.msg_frame, bg=CANVAS_BG)
            row.pack(fill="x", padx=54, pady=(4, 0))
            tk.Label(row, text=text, bg=BLUE_PALE, fg=TEXT_SUB, font=FONT_SM,
                     padx=10, pady=2, anchor="w",
                     highlightbackground=BORDER, highlightthickness=1).pack(
                side="left")
        elif who == "status":
            tk.Label(self.msg_frame, text=text, bg=CANVAS_BG, fg=TEXT_SUB,
                     font=FONT_SM, anchor="w", padx=22).pack(fill="x",
                                                             pady=(2, 0))
        elif who == "sys":
            tk.Label(self.msg_frame, text=text, bg=CANVAS_BG, fg=TEXT_SUB,
                     font=FONT_SM, anchor="w", wraplength=560, justify="left",
                     padx=22).pack(fill="x", pady=(6, 0))

    def _render_reasoning(self, text: str):
        """思考过程：默认折叠；灰色小字，点击标题展开/收起。返回 (head, body) 供测试。"""
        text = str(text or "").strip()
        if not text:
            return None
        row = tk.Frame(self.msg_frame, bg=CANVAS_BG)
        row.pack(fill="x", padx=18, pady=(8, 0))
        wrap = tk.Frame(row, bg=CANVAS_BG)
        wrap.pack(fill="x", padx=(38, 0))
        state = {"open": False, "text": text}
        head = tk.Button(
            wrap, text="", bg=CANVAS_BG, fg=TEXT_SUB, activebackground=CANVAS_BG,
            activeforeground=BLUE, font=FONT_SM, relief="flat", bd=0,
            cursor="hand2", anchor="w", padx=0, pady=1)
        head.pack(anchor="w")
        body = tk.Text(wrap, bg=CANVAS_BG, fg=TEXT_SUB, font=FONT_SM,
                       wrap="word", relief="flat", bd=0, height=1,
                       spacing1=1, spacing3=1, insertbackground=TEXT_SUB)
        body.insert("1.0", text)
        body.configure(state="disabled")

        def refresh():
            if state["open"]:
                head.configure(text="▾ 思考过程（点击收起）")
                if not body.winfo_manager():
                    body.pack(fill="x", pady=(2, 0))
                    try:
                        DesktopApp._fit_height(body)
                    except Exception:
                        pass
            else:
                head.configure(text=f"▸ 思考过程（{len(text)} 字，点击展开）")
                if body.winfo_manager():
                    body.pack_forget()

        def toggle(_e=None):
            state["open"] = not state["open"]
            refresh()

        head.configure(command=toggle)
        refresh()
        return head, body

    def _render_assistant(self, text: str) -> None:
        """助手消息：头像 + 白底内容区，支持 ```代码块``` 与 **加粗**。"""
        row = tk.Frame(self.msg_frame, bg=CANVAS_BG)
        row.pack(fill="x", padx=18, pady=(10, 0))
        avatar = tk.Canvas(row, width=30, height=30, bg=CANVAS_BG,
                           highlightthickness=0)
        avatar.create_oval(1, 1, 29, 29, fill=BLUE, outline="")
        avatar.create_text(15, 15, text="天", fill=ON_BLUE,
                           font=("Microsoft YaHei UI", 11, "bold"))
        avatar.pack(side="left", padx=(0, 8))
        body = tk.Frame(row, bg=CANVAS_BG)
        body.pack(side="left", fill="both", expand=True)
        tk.Label(body, text="天启", bg=CANVAS_BG, fg=BLUE, font=FONT_B,
                 anchor="w").pack(anchor="w")
        content = tk.Text(body, bg=CANVAS_BG, fg=TEXT, font=FONT,
                          wrap="word", relief="flat", bd=0,
                          state="normal", padx=0, pady=2,
                          spacing1=2, spacing3=2)
        content.pack(fill="both", expand=True)
        self._insert_markdown(content, text)
        try:
            self._add_code_copy_buttons(content)   # V1.9：每个代码块「复制代码」按钮
        except Exception:
            pass
        self._fit_height(content)
        content.configure(state="disabled")
        content.bind("<Button-3>", lambda e, c=text: self._msg_menu(e, c))

    @staticmethod
    def _insert_markdown(widget: tk.Text, text: str) -> None:
        """简版渲染：```代码块```、表格（等宽对齐）、**加粗**、行内 `code`、[文字](链接)。"""
        widget.tag_configure(
            "code", background=CODE_BG, foreground=CODE_FG, font=FONT_MONO,
            lmargin1=12, lmargin2=12, rmargin=8, spacing1=2, spacing3=2)
        widget.tag_configure(
            "langhdr", background=CODE_BG, foreground=LANGHDR_FG,
            font=("Microsoft YaHei UI", 9), lmargin1=12, lmargin2=12,
            rmargin=8, spacing1=5, spacing3=0)
        widget.tag_configure("bold", font=FONT_B)
        widget.tag_configure("inline", background=CODE_BG, foreground=CODE_FG)
        widget.tag_configure("table", font=FONT_MONO, lmargin1=12,
                             lmargin2=12, spacing1=2, spacing3=2)
        widget.tag_configure("link", foreground=BLUE, underline=True)
        parts = re.split(r"(```[a-zA-Z0-9+#._-]*\n?.*?```)", text, flags=re.S)
        for part in parts:
            if part.startswith("```"):
                m = re.match(r"^```([a-zA-Z0-9+#._-]*)\n?", part)
                lang = m.group(1) if m else ""
                body = re.sub(r"^```[a-zA-Z0-9+#._-]*\n?", "", part)
                body = body.rsplit("```", 1)[0]
                if lang:
                    widget.insert("end", f" {lang}\n", "langhdr")
                widget.insert("end", body.rstrip("\n") + "\n", "code")
            else:
                lines = part.split("\n")
                i = 0
                while i < len(lines):
                    ln = lines[i]
                    j = i
                    while (j < len(lines) and lines[j].strip().startswith("|")
                           and lines[j].count("|") >= 2):
                        j += 1
                    if j - i >= 2:  # 多行成表 → 等宽对齐渲染
                        widget.insert("end", "\n".join(format_md_table(lines[i:j])),
                                      "table")
                        i = j
                    else:
                        DesktopApp._insert_inline(widget, ln)
                        i += 1
                    if i < len(lines):
                        widget.insert("end", "\n")

    @staticmethod
    def _insert_inline(widget: tk.Text, text: str) -> None:
        """单行行内样式：**粗体**、`行内代码`、[文字](链接)；其余原样插入。"""
        sub = re.split(r"(\*\*.+?\*\*|`[^`\n]+`|\[[^\]\n]+\]\([^)\s]+\))", text)
        for seg in sub:
            if seg.startswith("**") and seg.endswith("**") and len(seg) > 4:
                widget.insert("end", seg[2:-2], "bold")
            elif seg.startswith("`") and seg.endswith("`") and len(seg) > 2:
                widget.insert("end", seg[1:-1], "inline")
            else:
                m = re.fullmatch(r"\[([^\]\n]+)\]\(([^)\s]+)\)", seg)
                if m:
                    widget.insert("end", m.group(1), "link")
                    widget.insert("end", f" ({m.group(2)})")
                elif seg:
                    widget.insert("end", seg)

    @staticmethod
    def _fit_height(widget: tk.Text) -> None:
        """按内容估算显示行数设置视口高度（Tk displaylines 在本机不可靠，自算）。"""
        text = widget.get("1.0", "end-1c")
        if not text:
            widget.configure(height=1)
            return
        try:
            avg = int(widget.tk.call("font", "measure", widget.cget("font"), "0"))
        except (tk.TclError, TypeError, ValueError):
            avg = 8
        px = widget.winfo_width()
        if px > 10:
            cols = max(1, px // max(avg, 1))
        else:
            try:
                cols = max(1, int(widget.cget("width") or 40))
            except (TypeError, ValueError):
                cols = 40
        lines = 0
        for seg in text.split("\n"):
            units = sum(2 if ord(ch) > 0x2E7F else 1 for ch in seg)
            lines += max(1, -(-units // cols))
        widget.configure(height=min(max(lines, 1), 500))

    @staticmethod
    def _render_live(widget: tk.Text, text: str) -> None:
        """流式重绘：清空重绘 + 视口高度跟随内容（否则 height=1 只见最后一行）。"""
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        DesktopApp._insert_markdown(widget, text)
        DesktopApp._fit_height(widget)
        widget.see("end")

    @staticmethod
    def _render_live_think(widget: tk.Text, reasoning: str, content: str) -> None:
        """流式重绘（带思考过程）：灰色小字思考在上，正文 Markdown 在下。"""
        widget.configure(state="normal")
        widget.delete("1.0", "end")
        widget.tag_configure("think", foreground=TEXT_SUB, font=FONT_SM,
                             spacing1=1, spacing3=1)
        if reasoning:
            widget.insert("end", "▾ 思考中…\n", "think")
            widget.insert("end", str(reasoning).strip() + "\n\n", "think")
        DesktopApp._insert_markdown(widget, content)
        DesktopApp._fit_height(widget)
        widget.see("end")

    def _on_canvas_wheel(self, event) -> None:
        """滚轮/触控板滚动聊天记录。

        Windows 触控板与高分辨率滚轮的 delta 通常远小于 120，
        直接整除 120 会得到 0（一格都滚不动）→ 至少滚 1 格。
        """
        d = getattr(event, "delta", 0) or 0
        if not d:
            return
        units = max(1, abs(d) // 40)
        self.canvas.yview_scroll(-units if d > 0 else units, "units")

    def _near_bottom(self) -> bool:
        """渲染前是否贴在底部（决定新内容是否自动跟随滚动）。"""
        self.canvas.update_idletasks()
        return self.canvas.yview()[1] >= 0.95

    def _after_render(self, follow: bool = True) -> None:
        self.canvas.update_idletasks()
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        if follow:
            self.canvas.yview_moveto(1.0)

    # ── 底部状态栏（模型 / 上下文占用 / 消息数 / 状态） ──

    def _set_state(self, text: str, color: str = BAR_GREEN) -> None:
        if hasattr(self, "status_state"):
            self.status_state.configure(text=text, fg=color)

    def _update_status(self) -> None:
        """刷新状态栏：上下文用量条按占预算比例变色（绿→琥珀→红）。"""
        if not hasattr(self, "status_ctx"):
            return
        try:
            self.status_model.configure(text=self.model_var.get())
        except (tk.TclError, AttributeError):
            pass
        sess = self.sessions[self.active]
        pairs = sess["messages"]
        toks = estimate_messages(pairs_to_history(pairs))
        frac = min(1.0, toks / max(1, CHAT_BUDGET_TOKENS))
        color = BAR_GREEN if frac < 0.6 else (
            BAR_AMBER if frac < 0.85 else RED)
        cv = self.ctx_canvas
        cv.delete("all")
        cv.create_rectangle(0, 0, 112, 6, fill=BAR_TRACK, outline="")
        if frac > 0:
            cv.create_rectangle(0, 0, max(4, round(112 * frac)), 6,
                                fill=color, outline="")
        self.status_ctx.configure(
            text=f"上下文 {toks / 1000:.1f}K / {CHAT_BUDGET_TOKENS // 1000}K",
            fg=RED if frac >= 0.85 else TEXT_SUB)
        self.status_msgs.configure(text=f"{len(pairs)} 条消息")

    def _sync_title(self) -> None:
        """顶栏显示当前会话标题。"""
        if hasattr(self, "title_lbl") and self.sessions:
            self.title_lbl.configure(text=self.sessions[self.active]["title"])

    def _add_message(self, who: str, text: str) -> None:
        sess = self.sessions[self.active]
        sess["messages"].append((who, text))
        if who == "user" and sess["title"] == "新对话":
            title = text[:14] + ("..." if len(text) > 14 else "")
            sess["title"] = title
            self._refresh_history()
        follow = self._near_bottom()
        self._render_message(who, text, len(sess["messages"]) - 1)
        self._after_render(follow=follow)
        self._save()
        self._update_status()

    def _push_message(self, sid: str | None, who: str, text: str) -> None:
        """把消息写进指定会话（sid=None → 当前活跃会话）；后台会话只落库不渲染。"""
        active_sid = _ensure_session_id(self.sessions[self.active])
        if sid is None:
            sid = active_sid
        idx = _session_index(self.sessions, sid)
        if idx < 0:
            return
        if sid == active_sid:
            self._add_message(who, text)
            return
        self.sessions[idx]["messages"].append((who, text))
        self._save()

    def _user_msg_menu(self, event, idx, text: str) -> None:
        """用户消息右键菜单：复制 / 编辑并重发（V2.0）。"""
        menu = tk.Menu(self.root, tearoff=0, bg=WHITE, fg=TEXT, font=FONT_SM,
                       activebackground=BLUE_LIGHT, activeforeground=TEXT,
                       relief="flat", borderwidth=1)

        def _copy():
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(str(text))
            except tk.TclError:
                pass

        menu.add_command(label="复制", command=_copy)
        if idx is not None and not self._jobs and not self.busy and not self.streaming:
            menu.add_command(label="✏ 编辑并重发",
                             command=lambda: self._open_edit_dialog(idx))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _open_edit_dialog(self, idx: int) -> None:
        """V2.0 消息编辑重发：弹窗修改某条用户消息，确认后截断后续并重新执行。"""
        sess = self.sessions[self.active]
        if not (0 <= idx < len(sess["messages"])):
            return
        who, old = sess["messages"][idx]
        if who != "user":
            return
        if self._jobs:
            self._add_message("sys", "有任务正在运行，完成后再编辑重发。")
            return
        win = tk.Toplevel(self.root)
        win.title("编辑并重发")
        win.configure(bg=WHITE)
        win.geometry("560x280")
        win.transient(self.root)
        tk.Label(win, text="修改后重发（该消息之后的回复会被重新生成）",
                 bg=WHITE, fg=TEXT_SUB, font=FONT_SM, anchor="w").pack(
            fill="x", padx=16, pady=(12, 4))
        box = tk.Text(win, height=5, font=FONT, wrap="word", bg=WHITE, fg=TEXT,
                      insertbackground=TEXT, relief="flat",
                      highlightbackground=BORDER, highlightthickness=1)
        box.insert("1.0", str(old))
        box.pack(fill="both", expand=True, padx=16, pady=4)

        def send():
            new = box.get("1.0", "end-1c").strip()
            if not new:
                return
            win.destroy()
            self._edit_and_resend(idx, new)

        row = tk.Frame(win, bg=WHITE)
        row.pack(fill="x", padx=16, pady=10)
        tk.Button(row, text="发送", command=send, bg=BLUE, fg=ON_BLUE,
                  activebackground=BLUE_DARK, font=FONT, relief="flat",
                  cursor="hand2", padx=16, pady=4).pack(side="right")
        tk.Button(row, text="取消", command=win.destroy, bg=WHITE, fg=TEXT_SUB,
                  activebackground=BLUE_PALE, font=FONT, relief="flat",
                  cursor="hand2", bd=1, highlightbackground=BORDER, padx=12,
                  pady=4).pack(side="right", padx=8)
        box.focus_set()

    def _edit_and_resend(self, idx: int, new_text: str) -> None:
        sess = self.sessions[self.active]
        if not (0 <= idx < len(sess["messages"])):
            return
        sess["messages"] = sess["messages"][:idx]   # 丢弃该条及之后内容
        self._render_session()
        self._dispatch_text(new_text)

    def _save(self) -> None:
        """落盘全部会话到统一 SessionStore（每次消息追加后即存）。"""
        try:
            save_desktop_sessions(self._store, self.sessions)
        except OSError:
            pass

    # ── 消息右键菜单（复制） ──

    def _msg_menu(self, event, text: str) -> None:
        menu = tk.Menu(self.root, tearoff=0, bg=WHITE, fg=TEXT, font=FONT_SM)
        menu.add_command(label="复制",
                         command=lambda: self.root.clipboard_append(text))
        menu.tk_popup(event.x_root, event.y_root)

    # ── 输入与分流 ──

    def _on_enter(self, event):
        if event.state & 0x0001:  # Shift 按下 → 换行
            return None
        self._send()
        return "break"

    # ── 输入框：占位提示 / 多行自动增高 ──

    def _show_hint(self) -> None:
        """空且未聚焦时显示灰色占位提示。"""
        try:
            if self.input.get("1.0", "end-1c").strip():
                return
            self.input.delete("1.0", "end")
            self.input.insert("1.0", INPUT_HINT, "hint")
            self._hint_on = True
        except tk.TclError:
            pass

    def _clear_hint(self) -> None:
        if self._hint_on:
            try:
                self.input.delete("1.0", "end")
            except tk.TclError:
                pass
            self._hint_on = False

    def _on_input_focus(self, event) -> None:
        if str(event.type) == "focusin":
            self._clear_hint()
        elif not self.input.get("1.0", "end-1c").strip():
            self._show_hint()   # focusout 且仍为空 → 提示放回

    def _on_input_key(self, _event) -> None:
        if self._hint_on:
            content = self.input.get("1.0", "end-1c")
            if content != INPUT_HINT:
                # 提示态下进了字（兜底路径）：剥掉提示、保留新输入
                self.input.delete("1.0", "end")
                self._hint_on = False
                self.input.insert(
                    "1.0", content[len(INPUT_HINT):]
                    if content.startswith(INPUT_HINT) else content)
        self._auto_resize_input()

    def _auto_resize_input(self) -> None:
        """按内容行数把输入框从 3 行撑到最多 10 行（避免长输入被折叠）。"""
        if self._hint_on:
            return
        try:
            n = int(self.input.index("end-1c").split(".")[0])
            h = max(3, min(n, 10))
            if int(self.input.cget("height")) != h:
                self.input.configure(height=h)
        except (ValueError, tk.TclError):
            pass

    def _send(self) -> None:
        if self.busy:
            return
        if self._hint_on:
            return          # 占位提示不是要发的内容
        if self.client is None:
            self._add_message("sys", "尚未配置 API 接入，已打开配置窗口。")
            self._show_api_setup()
            return
        text = self.input.get("1.0", "end-1c").strip()
        if not text:
            return
        self.input.delete("1.0", "end")
        act = shortcut_action(text, self.shortcuts)
        if act:
            self._run_shortcut(act)
            return
        self._dispatch_text(text)

    def _dispatch_text(self, text: str) -> None:
        """用户输入分派（_send / 编辑重发 / 研究对话框共用）。"""
        text = str(text or "").strip()
        if not text:
            return
        self._add_message("user", text)
        # 隐式纠正识别（旁路，不阻塞）→ 攒够则挂起，当前回合结束再反思
        sess = self.sessions[self.active]
        _prev = next((t for w, t in reversed(sess["messages"])
                      if w == "assistant"), None)
        if maybe_observe(_prev or "", text, self._last_source):
            if pending_count() >= REFLECT_THRESHOLD:
                self._reflect_pending = True
        topic = research_topic_of(text)
        if topic is not None:
            self._start_research(topic)
            return
        if _GREETING_RE.match(text):
            self._add_message("assistant", _GREETING_REPLY)
            return
        if _needs_clarification(text):
            self._start_clarify(text)
            return
        if _is_task_like(text):
            self._start_pipeline(text)  # @文件引用在 code_task_runner 内展开（两种模式都生效）
            return
        # V1.8：聊天里的 @文件路径 也展开（文件内容随问题一起带给模型）
        self._start_chat(expand_mentions(text, self.workdir))

    # ── 后台任务（V2.0：按会话 id 隔离，多会话可并行） ──

    def _new_job(self, sid: str, kind: str, streaming: bool = False) -> dict:
        """登记一个会话后台任务；取消事件按会话独立（并行任务互不干扰）。"""
        ev = threading.Event()
        job = {"busy": True, "streaming": streaming, "buf": "", "live_row": None,
               "cancel": ev, "kind": kind, "appended": False}
        self._jobs[sid] = job
        if sid == _ensure_session_id(self.sessions[self.active]):
            self._cancel = ev
        return job

    def _apply_busy_widgets(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        try:
            self.send_btn.configure(state=state)
            if hasattr(self, "stop_btn"):
                self.stop_btn.configure(state="normal" if busy else "disabled")
            self._set_state("思考中…" if busy else "空闲",
                            BAR_AMBER if busy else BAR_GREEN)
        except Exception:
            pass
        if not busy:
            try:
                self.input.focus_set()
            except Exception:
                pass

    def _sync_active_ui(self) -> None:
        """按当前活跃会话的后台任务状态同步输入区 / 停止按钮 / 流式标志。"""
        sid = _ensure_session_id(self.sessions[self.active])
        job = self._jobs.get(sid)
        busy = bool(job and job.get("busy"))
        self.streaming = bool(job and job.get("streaming"))
        self._stream_buf = job.get("buf", "") if job else ""
        self._cancel = job["cancel"] if job is not None else threading.Event()
        self.busy = busy
        self._apply_busy_widgets(busy)

    def _set_busy(self, flag: bool) -> None:
        # 兼容接口：仅设置活跃会话的界面忙闲态
        self.busy = flag
        self._apply_busy_widgets(flag)

    def _stop_generation(self) -> None:
        """停止生成 / 中断当前活跃会话的任务（流式下行或下一轮模型/工具调用前生效）。"""
        job = None
        sessions = getattr(self, "sessions", None)
        if sessions:
            sid = _ensure_session_id(sessions[self.active])
            job = getattr(self, "_jobs", {}).get(sid)
        if job is not None and job.get("cancel") is not None:
            job["cancel"].set()
        elif self.busy or self.streaming:
            self._cancel.set()
        if (job and job.get("busy")) or self.busy or self.streaming:
            self._set_state("正在停止…", BAR_AMBER)

    def _export_markdown(self) -> None:
        """V1.9：把当前会话导出为 Markdown 文件。"""
        sess = self.sessions[self.active]
        safe = re.sub(r'[\\/:*?"<>|\s]+', "_", str(sess.get("title") or "对话"))
        safe = safe.strip("_")[:24] or "对话"
        try:
            path = filedialog.asksaveasfilename(
                parent=self.root, title="导出对话为 Markdown",
                defaultextension=".md", initialfile=f"天启对话-{safe}.md",
                filetypes=[("Markdown 文件", "*.md"), ("文本文件", "*.txt"),
                           ("所有文件", "*.*")])
        except Exception:
            path = ""
        if not path:
            return
        try:
            text = export_session_markdown(sess)
            Path(path).write_text(text, encoding="utf-8")
            self._add_message("sys", f"已导出对话：{path}")
        except OSError as e:
            self._add_message("sys", f"导出失败：{e}")

    def _add_code_copy_buttons(self, widget: tk.Text) -> None:
        """V1.9：给助手气泡里的每个代码块末尾嵌一个「复制代码」按钮（一键复制到剪贴板）。"""
        try:
            ranges = widget.tag_ranges("code")
        except tk.TclError:
            return
        if not ranges:
            return
        for i in range(len(ranges) - 2, -1, -2):  # 倒序：先改后面的，前面的索引不漂移
            r0, r1 = ranges[i], ranges[i + 1]
            code = widget.get(r0, r1).rstrip("\n")
            if not code.strip():
                continue
            btn = tk.Button(
                widget, text="📋 复制代码", font=("Microsoft YaHei UI", 8),
                bg=CODE_BG, fg=CODE_FG, activebackground=BLUE_LIGHT,
                activeforeground=TEXT, relief="flat", cursor="hand2",
                bd=0, padx=8, pady=1, highlightthickness=0)

            def _copy(_code=code, _btn=btn):
                try:
                    self.root.clipboard_clear()
                    self.root.clipboard_append(_code)
                    _btn.configure(text="已复制 ✓")
                    self.root.after(
                        1500,
                        lambda: _btn.winfo_exists() and _btn.configure(text="📋 复制代码"))
                except tk.TclError:
                    pass

            btn.configure(command=_copy)
            widget.insert(r1, "\n")                      # 代码块后另起一行放按钮
            widget.window_create(r1, window=btn, align="baseline")

    def _on_sched_done(self, results: list) -> None:
        for r in results:
            mark = "通过" if r["ok"] else "未通过"
            self.q.put(("sys", None,
                        f"[定时任务{mark}] "
                        f"{str(r['task'].get('text', ''))[:40]} → "
                        f"{str(r['report'])[:150]}"))

    # ── 权限确认（工作线程 → 主线程对话框） ──

    def _confirm_via_dialog(self, description: str) -> bool:
        """危险操作确认：投递主线程弹 askyesno；超时/异常一律拒绝。"""
        result = {"ok": False}
        done = threading.Event()
        self.q.put(("confirm", description, result, done))
        if not done.wait(timeout=self.CONFIRM_TIMEOUT):
            return False
        return bool(result["ok"])

    def _start_chat(self, task: str, sid: str | None = None) -> None:
        active_sid = _ensure_session_id(self.sessions[self.active])
        if sid is None:
            sid = active_sid
        job = self._new_job(sid, "chat", streaming=True)
        if sid == active_sid:
            job["live_row"] = self._new_live_assistant()
            self._live_row = job["live_row"]
            self._sync_active_ui()
            self._set_busy(True)
        threading.Thread(target=self._chat_worker,
                         args=(task, sid, job["cancel"]), daemon=True).start()
        self._sync_tabs()

    def _new_live_assistant(self):
        """流式输出的实时气泡；返回 (frame, text_widget)。"""
        row = tk.Frame(self.msg_frame, bg=CANVAS_BG)
        row.pack(fill="x", padx=18, pady=(10, 0))
        avatar = tk.Canvas(row, width=30, height=30, bg=CANVAS_BG,
                           highlightthickness=0)
        avatar.create_oval(1, 1, 29, 29, fill=BLUE, outline="")
        avatar.create_text(15, 15, text="天", fill=ON_BLUE,
                           font=("Microsoft YaHei UI", 11, "bold"))
        avatar.pack(side="left", padx=(0, 8))
        body = tk.Frame(row, bg=CANVAS_BG)
        body.pack(side="left", fill="both", expand=True)
        tk.Label(body, text="天启", bg=CANVAS_BG, fg=BLUE, font=FONT_B,
                 anchor="w").pack(anchor="w")
        content = tk.Text(body, bg=CANVAS_BG, fg=TEXT, font=FONT,
                          wrap="word", relief="flat", bd=0, height=1,
                          spacing1=2, spacing3=2)
        content.pack(fill="both", expand=True)
        return content

    def _chat_worker(self, task: str, sid: str | None = None,
                     cancel: threading.Event | None = None) -> None:
        if sid is None:
            sid = _ensure_session_id(self.sessions[self.active])
        if cancel is None:
            cancel = getattr(self, "_cancel", None) or threading.Event()
        idx = _session_index(self.sessions, sid)
        sess = self.sessions[idx] if idx >= 0 else self.sessions[self.active]

        def on_delta(t: str) -> None:
            if cancel.is_set():
                raise Cancelled()
            self.q.put(("delta", sid, t))

        def on_reasoning(t: str) -> None:
            if cancel.is_set():
                raise Cancelled()
            self.q.put(("reasoning", sid, t))

        wclient = _clone_client(self.client)
        wclient.on_delta = on_delta
        wclient.on_reasoning = on_reasoning
        escalated = False
        try:
            message = wclient.chat(chat_messages(
                sess["messages"], task,
                effort=getattr(self, "effort", None)))
            emit_timing(wclient,
                        lambda r, t: self.logger.event(r, t))
            content = message.get("content") or ""
            if looks_like_fake_tool(content):
                escalated = True
                self.q.put(("escalate", sid, task))
            elif not content:
                self.q.put(("delta", sid, "（我这边没想出合适的说法，换个问法试试？）"))
        except Cancelled:
            self.q.put(("sys", sid, "已停止生成（已保留输出内容）"))
        except LLMError as e:
            self.q.put(("delta", sid, f"（出了点问题：{e}）"))
        finally:
            wclient.on_delta = None
            wclient.on_reasoning = None
            if not escalated:
                self.q.put(("stream_done", sid))

    def _start_clarify(self, task: str, sid: str | None = None) -> None:
        active_sid = _ensure_session_id(self.sessions[self.active])
        if sid is None:
            sid = active_sid
        job = self._new_job(sid, "clarify", streaming=False)
        if sid == active_sid:
            self._sync_active_ui()
            self._set_busy(True)
        threading.Thread(target=self._clarify_worker,
                         args=(task, sid, job["cancel"]), daemon=True).start()
        self._sync_tabs()

    def _reflect_worker(self, sid: str | None = None) -> None:
        """后台反思：占 busy 防并发，不污染流式，完成发 sys 消息。"""
        wclient = _clone_client(self.client)
        saved = getattr(wclient, "on_delta", None)
        wclient.on_delta = None
        try:
            summary = reflect(wclient)
            if summary:
                waiting = sum(1 for p in load_proposals()
                              if p.get("status") == "pending")
                self.q.put(("sys", sid,
                            f"自迭代：{summary}"
                            + (f"（{waiting} 条提案待审批）" if waiting else "")))
        finally:
            wclient.on_delta = saved
            self.q.put(("busy", sid, False))

    def _clarify_worker(self, task: str, sid: str | None = None,
                        cancel: threading.Event | None = None) -> None:
        if sid is None:
            sid = _ensure_session_id(self.sessions[self.active])
        if cancel is None:
            cancel = getattr(self, "_cancel", None) or threading.Event()
        wclient = _clone_client(self.client)
        saved = getattr(wclient, "on_delta", None)
        wclient.on_delta = None
        try:
            message = _CancelProxy(wclient, cancel).chat([
                {"role": "system", "content": CLARIFY_SYSTEM},
                {"role": "user", "content": f"任务：{task}"},
            ])
            items = parse_clarify(message.get("content") or "")
            if items:
                self.q.put(("clarify", sid, task, items))
            else:
                self.q.put(("fallback_pipeline", sid, task))
        except Cancelled:
            self.q.put(("sys", sid, "已停止"))
            self.q.put(("busy", sid, False))
        except LLMError:
            self.q.put(("fallback_pipeline", sid, task))
        finally:
            wclient.on_delta = saved

    # ── V2.0 深度研究（自主智能体） ──

    def _research_dialog(self) -> None:
        """侧栏「研究」按钮：输入主题 → 以 /研究 主题 分派（可重试/归档）。"""
        win = tk.Toplevel(self.root)
        win.title("🔬 深度研究")
        win.configure(bg=WHITE)
        win.geometry("540x270")
        win.transient(self.root)
        tk.Label(win, text="输入研究主题：天启会多步联网检索并输出 Markdown 报告"
                           "（自动保存到工作目录 研究-*.md）",
                 bg=WHITE, fg=TEXT_SUB, font=FONT_SM, wraplength=500,
                 justify="left").pack(anchor="w", padx=16, pady=(14, 6))
        box = tk.Text(win, height=3, font=FONT, wrap="word", bg=WHITE, fg=TEXT,
                      insertbackground=TEXT, relief="flat",
                      highlightbackground=BORDER, highlightthickness=1)
        box.pack(fill="x", padx=16, pady=4)

        def go():
            topic = box.get("1.0", "end-1c").strip()
            if not topic:
                messagebox.showinfo("深度研究", "请先填写研究主题", parent=win)
                return
            win.destroy()
            self._dispatch_text(f"/研究 {topic}")

        row = tk.Frame(win, bg=WHITE)
        row.pack(fill="x", padx=16, pady=10)
        tk.Button(row, text="开始研究", command=go, bg=BLUE, fg=ON_BLUE,
                  activebackground=BLUE_DARK, font=FONT, relief="flat",
                  cursor="hand2", padx=16, pady=4).pack(side="right")
        tk.Button(row, text="取消", command=win.destroy, bg=WHITE, fg=TEXT_SUB,
                  activebackground=BLUE_PALE, font=FONT, relief="flat",
                  cursor="hand2", bd=1, highlightbackground=BORDER, padx=12,
                  pady=4).pack(side="right", padx=8)
        box.focus_set()

    def _start_research(self, topic: str, sid: str | None = None) -> None:
        active_sid = _ensure_session_id(self.sessions[self.active])
        if sid is None:
            sid = active_sid
        topic = str(topic or "").strip()
        if not topic:
            self._push_message(sid, "sys", "请提供研究主题，例如：/研究 2026 年 AI 芯片市场")
            return
        job = self._new_job(sid, "research", streaming=False)
        if sid == active_sid:
            self._sync_active_ui()
            self._set_busy(True)
        self._push_message(sid, "status", f"🔬 深度研究开始：{topic}（多步联网检索中…）")
        threading.Thread(target=self._research_worker,
                         args=(topic, sid, job["cancel"]), daemon=True).start()
        self._sync_tabs()

    def _research_worker(self, topic: str, sid: str | None = None,
                         cancel: threading.Event | None = None) -> None:
        from . import research as research_mod

        if sid is None:
            sid = _ensure_session_id(self.sessions[self.active])
        if cancel is None:
            cancel = getattr(self, "_cancel", None) or threading.Event()
        idx = _session_index(self.sessions, sid)
        sess = self.sessions[idx] if idx >= 0 else self.sessions[self.active]
        cclient = _CancelProxy(_clone_client(self.client), cancel)

        def on_reasoning(t: str) -> None:
            if cancel.is_set():
                raise Cancelled()
            self.q.put(("reasoning", sid, t))

        cclient.on_reasoning = on_reasoning

        def on_event(role: str, text: str) -> None:
            self.logger.event(role, text)
            sess["log"].append(f"[{role}] {text}")
            if role == "tool":
                self.q.put(("tool", sid, tool_card_text(text)))

        try:
            res = research_mod.run_research(
                cclient, self.workdir, topic, max_rounds=10,
                on_event=on_event, cancel=cancel,
                effort=getattr(self, "effort", None))
            self.q.put(("research_done", sid, res))
        except Cancelled:
            self.q.put(("sys", sid, "已停止研究"))
        except Exception as e:
            self.q.put(("err", sid, str(e)))
        finally:
            cclient.on_delta = None
            cclient.on_reasoning = None
            self.q.put(("busy", sid, False))

    def _start_pipeline(self, task: str, sid: str | None = None) -> None:
        active_sid = _ensure_session_id(self.sessions[self.active])
        if sid is None:
            sid = active_sid
        self._step_idx = 0
        self._total_steps = 0
        if self.exec_mode == "agent":
            # V1.8 默认：直连 Agent 循环（无规划/验收角色；流式气泡 + 工具事件），/mode 可切回流水线
            job = self._new_job(sid, "task", streaming=True)
            if sid == active_sid:
                job["live_row"] = self._new_live_assistant()
                self._live_row = job["live_row"]
                self._sync_active_ui()
                self._set_busy(True)
            threading.Thread(target=self._agent_worker,
                             args=(task, sid, job["cancel"]), daemon=True).start()
            self._sync_tabs()
            return
        job = self._new_job(sid, "pipeline", streaming=False)
        if sid == active_sid:
            self._sync_active_ui()
            self._set_busy(True)
        if route_task(task) == "fast":
            self._push_message(sid, "status", "快速通道（简单任务，跳过规划验收）")
        else:
            self._push_message(sid, "status", "规划中...")
        threading.Thread(target=self._pipeline_worker,
                         args=(task, sid, job["cancel"]), daemon=True).start()
        self._sync_tabs()

    def _agent_worker(self, task: str, sid: str | None = None,
                      cancel: threading.Event | None = None) -> None:
        """直连 Agent 循环（任务默认执行路径，V2.0 起按会话 id 隔离事件）。

        流式增量 → ("delta", sid, t) 进实时气泡；工具事件 → ("tool", sid, 卡片文案)；
        结束发 ("stream_done", sid) 收尾气泡，再发 ("result", sid, result) 交给主线程。
        """
        if sid is None:
            sid = _ensure_session_id(self.sessions[self.active])
        if cancel is None:
            cancel = getattr(self, "_cancel", None) or threading.Event()
        idx = _session_index(self.sessions, sid)
        sess = self.sessions[idx] if idx >= 0 else self.sessions[self.active]
        wclient = _clone_client(self.client)
        cclient = _CancelProxy(wclient, cancel)
        ctools = _CancelTools(self.tools, cancel)

        def on_delta(t: str) -> None:
            if cancel.is_set():
                raise Cancelled()
            sess["log"].append(t)
            self.q.put(("delta", sid, t))

        def on_reasoning(t: str) -> None:
            if cancel.is_set():
                raise Cancelled()
            self.q.put(("reasoning", sid, t))

        wclient.on_reasoning = on_reasoning

        def on_event(role: str, text: str) -> None:
            self.logger.event(role, text)
            sess["log"].append(f"[{role}] {text}")
            if role == "tool":
                self.q.put(("tool", sid, tool_card_text(text)))

        try:
            result = code_task_runner(
                cclient, ctools, task,
                max_rework=self.max_rework, max_rounds=self.max_rounds,
                fast=route_task(task) == "fast",
                on_event=on_event, on_delta=on_delta,
                effort=getattr(self, "effort", None))
            self.q.put(("stream_done", sid))
            self.q.put(("result", sid, result))
        except Cancelled:
            self.q.put(("stream_done", sid))
            self.q.put(("sys", sid, "已停止任务（点顶栏「重试」可重新执行）"))
        except Exception as e:
            self.q.put(("stream_done", sid))
            self.q.put(("err", sid, str(e)))
        finally:
            wclient.on_delta = None
            wclient.on_reasoning = None
            self.q.put(("busy", sid, False))

    def _pipeline_worker(self, task: str, sid: str | None = None,
                         cancel: threading.Event | None = None) -> None:
        if sid is None:
            sid = _ensure_session_id(self.sessions[self.active])
        if cancel is None:
            cancel = getattr(self, "_cancel", None) or threading.Event()
        idx = _session_index(self.sessions, sid)
        sess = self.sessions[idx] if idx >= 0 else self.sessions[self.active]

        def on_event(role: str, text: str) -> None:
            self.logger.event(role, text)
            sess["log"].append(f"[{role}] {text}")
            if role == "planner":
                if "思考中" in text:
                    self.q.put(("status", sid, "规划中..."))
                elif text.startswith("计划"):
                    m = re.search(r"计划 (\d+) 步", text)
                    if m:
                        self._total_steps = int(m.group(1))
                        self._step_idx = 0
                        self.q.put(("status", sid,
                                    f"规划完成，共 {self._total_steps} 步"))
                    else:
                        self.q.put(("status", sid, "规划完成"))
            elif role == "executor" and text.startswith("执行："):
                self._step_idx += 1
                step = text[2:].strip()
                short = step[:40] + ("..." if len(step) > 40 else "")
                self.q.put(("status", sid,
                            f"执行 {self._step_idx}/{self._total_steps or '?'}：{short}"))
            elif role == "supervisor":
                if "验收中" in text:
                    self.q.put(("status", sid, "验收中..."))
                elif text.startswith("通过"):
                    self.q.put(("status", sid, "验收通过"))
                elif text.startswith("未通过"):
                    reason = text[3:].strip()
                    short = reason[:40] + ("..." if len(reason) > 40 else "")
                    self.q.put(("status", sid, f"验收未通过：{short}"))

        def on_delta(t: str) -> None:
            sess["log"].append(t)

        cclient = _CancelProxy(_clone_client(self.client), cancel)
        ctools = _CancelTools(self.tools, cancel)
        cclient.on_delta = on_delta
        try:
            result = run_task(cclient, tools=ctools, task=task,
                              max_rework=self.max_rework,
                              max_rounds=self.max_rounds,
                              fast=route_task(task) == "fast",
                              on_event=on_event)
            self.q.put(("result", sid, result))
        except Cancelled:
            self.q.put(("sys", sid, "已停止任务（点顶栏「重试」可重新执行）"))
        except Exception as e:
            self.q.put(("err", sid, str(e)))
        finally:
            cclient.on_delta = None
            self.q.put(("busy", sid, False))

    # ── 天启福利（首页横幅 / 弹窗公告） ──

    @staticmethod
    def _welfare_line(w) -> str:
        """福利汇总 → 展示文案：重置卡 ×1 · 双倍额度 ×1 · 加量 +100AP。"""
        if not isinstance(w, dict):
            return ""
        parts = []
        if w.get("reset"):
            parts.append(f"重置卡 ×{int(w['reset'])}")
        if w.get("double"):
            parts.append(f"双倍额度 ×{int(w['double'])}")
        if w.get("bonus_ap"):
            parts.append(f"加量 +{int(w['bonus_ap'])}AP")
        if w.get("extend_days"):
            parts.append(f"延期 +{int(w['extend_days'])}天")
        return " · ".join(parts)

    def _check_welfare_async(self) -> None:
        """查询本机 Key 的福利记录（后台线程；失败静默，不打扰用户）。"""
        try:
            cfg = provider_mod.load_provider() or {}
        except Exception:
            cfg = {}
        if not isinstance(cfg, dict) or cfg.get("mode") != "external":
            return
        key = str(cfg.get("api_key") or "").strip()
        if not key:
            return
        base = provider_mod.gateway_root(cfg.get("base_url"))

        def work() -> None:
            try:
                data = provider_mod.fetch_grants(key, base_url=base)
                self.q.put(("welfare", data, key, base))
            except Exception:
                pass

        threading.Thread(target=work, daemon=True).start()

    def _welfare_loop(self) -> None:
        """启动后查一次福利，此后每 5 分钟轮询（后台发福利无需重启客户端）。"""
        self._check_welfare_async()
        try:
            self.root.after(5 * 60 * 1000, self._welfare_loop)
        except Exception:
            pass

    def _show_welfare_banner(self, text: str) -> None:
        """首页顶部福利横幅（可点「知道了」关闭）。"""
        if not hasattr(self, "_main_frame"):
            return
        if self._welfare_banner is None:
            f = tk.Frame(self._main_frame, bg=BLUE_LIGHT,
                         highlightbackground=USER_BUBBLE_BORDER,
                         highlightthickness=1)
            lbl = tk.Label(f, text="", bg=BLUE_LIGHT, fg=TEXT, font=FONT_SM,
                           anchor="w", padx=12, pady=6)
            lbl.pack(side="left", fill="x", expand=True)
            tk.Button(f, text="知道了", command=self._hide_welfare_banner,
                      bg=BLUE_LIGHT, fg=BLUE, activebackground=BLUE_PALE,
                      font=FONT_SM, relief="flat", cursor="hand2").pack(
                side="right", padx=8)
            self._welfare_banner = f
            self._welfare_banner_lbl = lbl
        self._welfare_banner_lbl.configure(text=text)
        if not self._welfare_banner.winfo_manager():
            self._welfare_banner.pack(
                fill="x", after=getattr(self, "tab_bar", self._top_bar))

    def _hide_welfare_banner(self) -> None:
        if self._welfare_banner is not None:
            try:
                self._welfare_banner.pack_forget()
            except Exception:
                pass

    def _apply_welfare(self, data: dict, gkey: str, gbase: str) -> None:
        """处理 /api/grants：首页横幅展示已生效福利；未读福利弹窗公告并回执已读。"""
        line = self._welfare_line((data or {}).get("welfare") or {})
        if line:
            self._show_welfare_banner("🎁 天启福利已生效：" + line)
        unseen = (data or {}).get("unseen") or []
        if not unseen:
            return
        items = []
        for g in unseen:
            t = g.get("type")
            if t == "reset":
                items.append("🎁 重置卡 ×1 —— 已用额度归零，额度回满（30 天周期重新开始）")
            elif t == "double":
                items.append("⚡ 双倍额度 ×1 —— 额度上限已翻倍（×2）")
            elif t == "bonus":
                items.append(f"➕ 加量额度 +{int(g.get('value') or 0)}AP —— 额度上限已增加")
            elif t == "extend":
                items.append(f"⏳ 延期卡 +{int(g.get('value') or 0)} 天 —— 额度刷新时间已顺延")
        msg = ("恭喜获得天启福利（已自动生效）：\n\n"
               + "\n".join(items or ["· 新福利已发放"]))
        try:
            messagebox.showinfo("🎁 天启福利", msg, parent=self.root)
        except Exception:
            pass
        ids = [g.get("id") for g in unseen if g.get("id")]

        def ack() -> None:
            try:
                provider_mod.ack_grants(gkey, ids, base_url=gbase)
            except Exception:
                pass

        threading.Thread(target=ack, daemon=True).start()

    # ── 队列轮询 ──

    def _poll(self) -> None:
        try:
            while True:
                ev = self.q.get_nowait()
                kind = ev[0]
                if kind == "delta":
                    sid, t = ev[1], ev[2]
                    job = self._jobs.get(sid)
                    if job is None:
                        continue
                    job["buf"] = job.get("buf", "") + t
                    if sid == _ensure_session_id(self.sessions[self.active]):
                        self._stream_buf = job["buf"]
                        row = job.get("live_row")
                        if job.get("streaming") and row is not None:
                            follow = self._near_bottom()
                            if job.get("reasoning"):
                                self._render_live_think(row, job["reasoning"], job["buf"])
                            else:
                                self._render_live(row, job["buf"])
                            self._after_render(follow=follow)
                elif kind == "reasoning":
                    sid, t = ev[1], ev[2]
                    job = self._jobs.get(sid)
                    if job is None:
                        continue
                    job["reasoning"] = job.get("reasoning", "") + t
                    if sid == _ensure_session_id(self.sessions[self.active]):
                        row = job.get("live_row")
                        if job.get("streaming") and row is not None:
                            follow = self._near_bottom()
                            self._render_live_think(row, job["reasoning"], job.get("buf", ""))
                            self._after_render(follow=follow)
                elif kind == "stream_done":
                    sid = ev[1]
                    job = self._jobs.get(sid)
                    if job is not None and job.get("streaming"):
                        buf = job.get("buf", "")
                        reasoning = (job.get("reasoning") or "").strip()
                        appended = bool(buf.strip())
                        job["appended"] = appended
                        idx = _session_index(self.sessions, sid)
                        if idx >= 0 and reasoning:
                            self.sessions[idx]["messages"].append(("reasoning", reasoning))
                        if idx >= 0 and appended:
                            self.sessions[idx]["messages"].append(("assistant", buf))
                        if (reasoning or appended) and idx >= 0:
                            self._save()
                        row = job.get("live_row")
                        if row is not None:
                            if appended and not reasoning:
                                try:
                                    self._add_code_copy_buttons(row)
                                except Exception:
                                    pass
                            try:
                                row.configure(state="disabled")
                            except Exception:
                                pass
                        job["streaming"] = False
                        job["buf"] = ""
                        if sid == _ensure_session_id(self.sessions[self.active]):
                            self._last_stream_appended = appended
                            self.streaming = False
                            self._stream_buf = ""
                            self._last_source = "chat"
                            if reasoning:
                                # 思考完成 → 重绘为「可折叠灰色思考块 + 正文气泡」
                                self._render_session()
                    self.q.put(("busy", sid, False))
                elif kind == "tool":
                    self._push_message(ev[1], "tool", ev[2])
                elif kind == "status":
                    self._push_message(ev[1], "status", ev[2])
                elif kind == "sys":
                    self._push_message(ev[1], "sys", ev[2])
                elif kind == "result":
                    sid, result = ev[1], ev[2]
                    job = self._jobs.get(sid) or {}
                    reply = (result["steps"][-1]["output"]
                             if result.get("steps") else result.get("report", ""))
                    # 已流式显示且落成气泡的文本不重复打印；空白流内容被丢弃时补打
                    if not result.get("echoed") or not job.get("appended"):
                        self._push_message(sid, "assistant", reply)
                    if result.get("passed", True):
                        self._push_message(sid, "sys", "工具 → 日志 可看完整过程")
                    else:
                        self._push_message(
                            sid, "sys",
                            "任务未通过 —— 点顶栏「重试」按钮（或输入 /retry）再跑一次；工具 → 日志 可看完整过程")
                    if sid == _ensure_session_id(self.sessions[self.active]):
                        self._last_source = "task"
                elif kind == "research_done":
                    sid, res = ev[1], ev[2]
                    res = res or {}
                    job = self._jobs.get(sid) or {}
                    rtext = (job.get("reasoning") or "").strip()
                    if rtext:
                        self._push_message(sid, "reasoning", rtext)
                    if res.get("report"):
                        self._push_message(sid, "assistant", res["report"])
                        if res.get("file"):
                            self._push_message(sid, "sys", "📄 研究报告已保存：" + str(res["file"]))
                        if res.get("error"):
                            self._push_message(sid, "sys", "提示：" + str(res["error"]))
                    else:
                        self._push_message(sid, "sys",
                                           "研究失败：" + str(res.get("error") or "未知错误"))
                    if sid == _ensure_session_id(self.sessions[self.active]):
                        self._last_source = "task"
                elif kind == "err":
                    sid, msg = ev[1], ev[2]
                    self._push_message(sid, "sys", f"出错：{msg}（可点顶栏「重试」再试一次）")
                elif kind == "busy":
                    sid, flag = ev[1], ev[2]
                    job = self._jobs.get(sid)
                    if not flag:
                        if job is not None:
                            job["busy"] = False
                            if not job.get("streaming"):
                                self._jobs.pop(sid, None)
                        if sid == _ensure_session_id(self.sessions[self.active]):
                            self._sync_active_ui()
                        self._sync_tabs()
                        # 当前回合结束且无其它任务 → 执行挂起的反思（占 busy 防并发）
                        if self._reflect_pending and not self._jobs:
                            self._reflect_pending = False
                            if pending_count() >= REFLECT_THRESHOLD:
                                rsid = _ensure_session_id(self.sessions[self.active])
                                self._new_job(rsid, "reflect", streaming=False)
                                self._sync_active_ui()
                                threading.Thread(target=self._reflect_worker,
                                                 args=(rsid,), daemon=True).start()
                elif kind == "confirm":
                    desc, result, done = ev[1], ev[2], ev[3]
                    try:
                        ok = messagebox.askyesno(
                            "权限确认",
                            f"天启想执行以下操作：\n\n{desc}\n\n允许吗？",
                            parent=self.root)
                    except Exception:
                        ok = False
                    result["ok"] = bool(ok)
                    done.set()
                elif kind == "clarify":
                    sid, task, items = ev[1], ev[2], ev[3]
                    if (sid != _ensure_session_id(self.sessions[self.active])
                            and _session_index(self.sessions, sid) >= 0):
                        self._switch_session(sid)
                    self._open_clarify_dialog(task, items)
                elif kind == "escalate":
                    sid, task = ev[1], ev[2]
                    job = self._jobs.get(sid)
                    if job is not None:
                        job["streaming"] = False
                        row = job.get("live_row")
                        if row is not None:
                            try:
                                row.configure(state="disabled")
                            except Exception:
                                pass
                        job["live_row"] = None
                        job["buf"] = ""
                    self._push_message(
                        sid, "status",
                        "检测到文件/命令类任务，转入任务流水线（操作桌面文件请先把工作目录切到目标目录）")
                    self._start_pipeline(task, sid)
                elif kind == "fallback_pipeline":
                    self._start_pipeline(ev[2], ev[1])
                elif kind == "welfare":
                    self._apply_welfare(ev[1], ev[2], ev[3])
        except queue.Empty:
            pass
        self.root.after(50, self._poll)

    # ── 澄清对话框 ──

    def _open_clarify_dialog(self, task: str, items: list) -> None:
        """选题式对话框：每个问题带可点选项按钮 + 自定义输入（同 question 工具风格）。"""
        win = tk.Toplevel(self.root)
        win.title("确认要求")
        win.configure(bg=WHITE)
        win.transient(self.root)
        win.grab_set()
        win.geometry("560x")

        tk.Label(win, text="这个任务我先确认几个问题，好做得更准：",
                 bg=WHITE, fg=BLUE, font=FONT_B).pack(
            padx=18, pady=(16, 8), anchor="w")

        answers: dict = {}      # idx -> 选中/输入的答案
        custom_entries = []     # 自定义输入框（与按钮互斥）
        option_buttons = []     # 每题的按钮列表（互斥高亮）

        for i, item in enumerate(items):
            q, opts = item["q"], item.get("opts", [])
            box = tk.Frame(win, bg=WHITE, highlightbackground=BORDER,
                           highlightthickness=1)
            box.pack(fill="x", padx=18, pady=6)
            tk.Label(box, text=q, bg=WHITE, fg=TEXT, font=FONT_B,
                     wraplength=500, justify="left", anchor="w").pack(
                fill="x", padx=12, pady=(10, 6))

            btn_row = tk.Frame(box, bg=WHITE)
            btn_row.pack(fill="x", padx=12)
            btns = []

            def make_pick(idx=i, opt=None, btns_ref=btns):
                def pick():
                    answers[idx] = opt
                    custom_entries[idx].delete(0, "end")
                    for b, o in btns_ref:
                        if o == opt:
                            b.config(bg=BLUE, fg=ON_BLUE,
                                     activebackground=BLUE_DARK)
                        else:
                            b.config(bg=WHITE, fg=BLUE_DARK,
                                     activebackground=BLUE_LIGHT)
                return pick

            for opt in opts:
                b = tk.Button(btn_row, text=opt, command=make_pick(opt=opt),
                              bg=WHITE, fg=BLUE_DARK, font=FONT_SM,
                              activebackground=BLUE_LIGHT, relief="flat",
                              cursor="hand2", bd=1, highlightbackground=BORDER)
                b.pack(side="left", padx=(0, 6), pady=4, ipadx=8, ipady=3)
                btns.append((b, opt))
            option_buttons.append(btns)

            custom = tk.Entry(box, bg=BLUE_PALE, fg=TEXT, font=FONT,
                              insertbackground=TEXT, relief="flat", bd=4,
                              highlightbackground=BORDER, highlightthickness=1)
            custom.pack(fill="x", padx=12, pady=(0, 10), ipady=3)
            custom_entries.append(custom)

            def make_clear(idx=i):
                def _clear(_event):
                    answers.pop(idx, None)
                    for b, _o in option_buttons[idx]:
                        b.config(bg=WHITE, fg=BLUE_DARK,
                                 activebackground=BLUE_LIGHT)
                return _clear

            custom.bind("<Key>", make_clear())

        def collect() -> str:
            got = []
            for i, item in enumerate(items):
                ans = custom_entries[i].get().strip() or answers.get(i, "")
                if ans:
                    got.append(f"{item['q']} → {ans}")
            if not got:
                return task
            return task + "\n补充要求：\n" + "\n".join(got)

        def ok() -> None:
            augmented = collect()
            win.destroy()
            if augmented != task:
                self._add_message("status", "已补充要求，开始执行")
            self._start_pipeline(augmented)

        def skip() -> None:
            win.destroy()
            self._start_pipeline(task)

        btn_row = tk.Frame(win, bg=WHITE)
        btn_row.pack(pady=(6, 16))
        tk.Button(btn_row, text="开始执行", command=ok, bg=BLUE, fg=ON_BLUE,
                  activebackground=BLUE_DARK, activeforeground=ON_BLUE,
                  font=FONT_B, relief="flat", width=12, cursor="hand2",
                  padx=8, pady=4).pack(side="left", padx=8)
        tk.Button(btn_row, text="跳过，直接执行", command=skip, bg=WHITE,
                  fg=TEXT_SUB, activebackground=BLUE_PALE,
                  font=FONT, relief="flat", cursor="hand2",
                  bd=1, highlightbackground=BORDER, pady=4).pack(
            side="left", padx=8)

    # ── 会话历史 ──

    def _refresh_history(self) -> None:
        self.hist_list.delete(0, "end")
        for s in self.sessions:
            self.hist_list.insert("end", s["title"])
        self.hist_list.selection_clear(0, "end")
        self.hist_list.selection_set(self.active)
        self.hist_list.activate(self.active)
        self._sync_title()
        self._sync_tabs()

    # ── V2.0 多会话标签（可切换 / 关闭 / 新建；后台任务继续运行） ──

    def _sync_tabs(self) -> None:
        bar = getattr(self, "tab_bar", None)
        if bar is None or not self.sessions:
            return
        try:
            for w in bar.winfo_children():
                w.destroy()
        except Exception:
            return
        active_sid = _ensure_session_id(self.sessions[self.active])
        if active_sid in self._open_tabs:
            self._open_tabs.remove(active_sid)
        self._open_tabs.append(active_sid)
        self._open_tabs = [s for s in self._open_tabs
                           if _session_index(self.sessions, s) >= 0][-6:]
        for sid in self._open_tabs:
            idx = _session_index(self.sessions, sid)
            if idx < 0:
                continue
            s = self.sessions[idx]
            job = self._jobs.get(sid)
            running = bool(job and job.get("busy"))
            title = str(s.get("title") or "新对话")
            selected = sid == active_sid
            b = tk.Button(
                bar, text=("● " if running else "") + title[:10],
                command=lambda x=sid: self._switch_session(x),
                bg=BLUE_LIGHT if selected else WHITE,
                fg=BLUE if selected else (BAR_AMBER if running else TEXT_SUB),
                activebackground=BLUE_PALE, activeforeground=TEXT,
                font=FONT_SM, relief="flat", cursor="hand2", bd=0,
                padx=10, pady=4)
            b.pack(side="left", padx=(4, 0), pady=4)
            tk.Button(bar, text="×", command=lambda x=sid: self._close_tab(x),
                      bg=WHITE, fg=TEXT_SUB, activebackground=BLUE_PALE,
                      font=FONT_SM, relief="flat", cursor="hand2", bd=0,
                      padx=2).pack(side="left", pady=4)
        tk.Button(bar, text="＋", command=self._new_chat, bg=WHITE, fg=BLUE,
                  activebackground=BLUE_PALE, font=FONT_B, relief="flat",
                  cursor="hand2", bd=0, padx=8).pack(side="left", padx=4, pady=4)

    def _switch_session(self, sid: str) -> None:
        idx = _session_index(self.sessions, sid)
        if idx < 0 or idx == self.active:
            return
        self.active = idx
        self._render_session()
        self._sync_active_ui()
        self._refresh_history()
        if getattr(self, "_side_tab", "") == "plans":
            self._refresh_plans()

    def _close_tab(self, sid: str) -> None:
        if len(self._open_tabs) <= 1:
            return
        if sid in self._open_tabs:
            self._open_tabs.remove(sid)
        active_sid = _ensure_session_id(self.sessions[self.active])
        if sid == active_sid and self._open_tabs:
            self._switch_session(self._open_tabs[-1])
        else:
            self._sync_tabs()

    def _new_chat(self) -> None:
        # V2.0：可随时新建（旧会话若在运行，继续后台并行）
        self.sessions.append(self._new_session("新对话"))
        self.active = len(self.sessions) - 1
        self._refresh_history()
        self._render_session()
        self._sync_active_ui()
        self._save()

    def _on_select_session(self, _event) -> None:
        sel = self.hist_list.curselection()
        if not sel:
            return
        idx = sel[0]
        if 0 <= idx < len(self.sessions) and idx != self.active:
            self._switch_session(_ensure_session_id(self.sessions[idx]))

    def _on_hist_menu(self, event) -> None:
        """右键历史会话 → 上下文菜单（删除）。"""
        idx = self.hist_list.nearest(event.y)
        if idx < 0 or idx >= len(self.sessions):
            return
        menu = tk.Menu(self.root, tearoff=0, bg=WHITE, fg=TEXT, font=FONT_SM,
                       activebackground=BLUE_LIGHT, activeforeground=TEXT,
                       relief="flat", borderwidth=1)
        menu.add_command(label="删除会话",
                         command=lambda: self._delete_session(idx))
        try:
            menu.tk_popup(event.x_root, event.y_root)
        finally:
            menu.grab_release()

    def _delete_session(self, idx: int) -> None:
        if not (0 <= idx < len(self.sessions)):
            return
        sid = self.sessions[idx].get("id")
        if sid and sid in self._jobs:
            messagebox.showinfo("删除会话", "该会话任务进行中，无法删除。",
                                parent=self.root)
            return
        title = self.sessions[idx].get("title") or "新对话"
        if not messagebox.askyesno("删除会话",
                                   f"确定删除「{title}」吗？\n删除后不可恢复。",
                                   parent=self.root):
            return
        if sid:
            self._open_tabs = [x for x in self._open_tabs if x != sid]
            try:
                self._store.delete(sid)
            except OSError:
                pass  # 文件不存在/删不掉都不阻断界面侧删除
        del self.sessions[idx]
        if not self.sessions:  # 删的是最后一个 → 新建空会话
            self.sessions = [self._new_session("新对话")]
        if self.active >= len(self.sessions):
            self.active = len(self.sessions) - 1
        elif idx < self.active:
            self.active -= 1
        self._refresh_history()
        self._render_session()
        self._sync_active_ui()
        self._save()  # 新会话落盘；已删会话不在列表，不会被重写

    # ── 顶栏功能 ──

    def _on_model_change(self, _event) -> None:
        if self.client:
            self.client.model = self.model_var.get()
        self._update_status()
        try:
            self._draw_effort_pill()
        except Exception:
            pass

    def _refresh_models_async(self) -> None:
        """后台拉上游 /models 更新下拉；失败静默保留内置列表。

        Tk 控件只能在主线程操作：后台线程只写普通属性 self._models_result，
        由主线程 after 轮询取出（后台线程直接调 widget.after 会抛
        RuntimeError: main thread is not in main loop，且非 mainloop 环境
        下该异常会被静默吞掉导致刷新失败）。
        """
        try:
            cur = self.model_var.get()  # 主线程读取（后台线程不能碰 tk）
        except Exception:
            return
        self._models_result: list[str] | None = None

        def work() -> None:
            try:
                ids = self.client.list_models()
            except Exception:
                ids = []
            self._models_result = ids or []  # 纯属性写入，无线程 Tk 调用

        def poll() -> None:
            try:
                res = self._models_result
            except Exception:
                return  # 窗口已销毁
            if res is None:
                try:
                    self.model_combo.after(150, poll)  # 仍在主线程
                except Exception:
                    pass  # 窗口已销毁
                return
            if not res:
                return  # 上游不可用 → 保留内置列表
            vals = list(dict.fromkeys(res))
            if cur and cur not in vals:
                vals.insert(0, cur)  # 保留当前选中（可能是内置/手填模型）
            try:
                self.model_combo.configure(values=vals)
                if self.model_var.get() not in vals:
                    self.model_var.set(vals[0])
            except Exception:
                pass  # 窗口已销毁

        try:
            self.model_combo.after(0, poll)  # 主线程发起轮询
        except Exception:
            return  # 无 mainloop（测试环境）/ 窗口已销毁
        threading.Thread(target=work, daemon=True).start()

    def _regenerate(self) -> None:
        if self.busy or self.streaming:
            return
        sess = self.sessions[self.active]
        # 找最后一条用户消息
        last_user = None
        for i in range(len(sess["messages"]) - 1, -1, -1):
            if sess["messages"][i][0] == "user":
                last_user = sess["messages"][i][1]
                # 砍掉该用户消息之后的所有内容
                sess["messages"] = sess["messages"][:i + 1]
                break
        if last_user is None:
            return
        self._render_session()
        topic = research_topic_of(last_user)
        if topic is not None:
            self._start_research(topic)
        elif _needs_clarification(last_user):
            self._start_clarify(last_user)
        elif _is_task_like(last_user):
            self._start_pipeline(last_user)
        else:
            self._start_chat(last_user)

    def _clear(self) -> None:
        if self.busy or self.streaming:
            return
        old_sid = self.sessions[self.active].get("id")
        if old_sid:
            self._open_tabs = [x for x in self._open_tabs if x != old_sid]
        self.sessions[self.active] = self._new_session("新对话")
        self._refresh_history()
        self._render_session()
        self._sync_active_ui()

    # ── 侧栏功能 ──

    # ── 深 / 浅色主题 ──

    def _toggle_theme(self) -> None:
        if self.streaming:
            self._set_state("流式输出中，稍后再切换主题", BAR_AMBER)
            return
        self._set_theme("light" if self.theme == "dark" else "dark")

    def _set_theme(self, name: str) -> None:
        """切换主题：换调色板 → 全控件换色 → 重渲染会话 → 落盘。"""
        if name == self.theme:
            return
        mapping = _apply_palette(name)
        self.theme = name
        try:
            THEME_PATH.write_text(name, encoding="utf-8")
        except OSError:
            pass
        self._recolor(self.root, mapping)
        self._style_ttk()
        self._render_session()
        self._update_status()
        if hasattr(self, "theme_btn"):
            self.theme_btn.configure(
                text="☀ 浅色" if name == "dark" else "☾ 深色")
        lbl = getattr(self, "settings_theme_lbl", None)
        if lbl is not None:
            try:
                lbl.configure(text="深色" if name == "dark" else "浅色")
            except tk.TclError:
                pass  # 设置窗口已关闭

    def _recolor(self, w, mapping: dict) -> None:
        """按 旧色→新色 映射递归重配控件颜色（蓝底白字恒定不动）。

        ttk 控件颜色由 _style_ttk 统一处理，这里只走 tk 控件；
        Text 的 tag 与 Canvas 的图形单项单独换色。
        """
        if not isinstance(w, ttk.Widget):
            for opt in _RECOLOR_OPTS:
                try:
                    val = str(w.cget(opt) or "")  # cget 兼容别名（bg/fg）
                except tk.TclError:
                    continue  # 该控件无此选项
                if val.lower() not in mapping:
                    continue
                if opt in _FG_OPTS and val.lower() == ON_BLUE.lower():
                    continue  # ON_BLUE 两套主题恒为白（品牌蓝底按钮文字）
                try:
                    w.configure(**{opt: mapping[val.lower()]})
                except tk.TclError:
                    pass
            if isinstance(w, tk.Text):
                self._recolor_tags(w, mapping)
            elif isinstance(w, tk.Canvas):
                self._recolor_canvas(w, mapping)
        for child in w.winfo_children():
            self._recolor(child, mapping)

    @staticmethod
    def _recolor_tags(w: tk.Text, mapping: dict) -> None:
        for tag in w.tag_names():
            for opt in ("foreground", "background"):
                try:
                    val = str(w.tag_cget(tag, opt) or "")
                except tk.TclError:
                    continue
                if val.lower() in mapping:
                    try:
                        w.tag_configure(tag, **{opt: mapping[val.lower()]})
                    except tk.TclError:
                        pass

    @staticmethod
    def _recolor_canvas(w: tk.Canvas, mapping: dict) -> None:
        for iid in w.find_all():
            for opt in ("fill", "outline"):
                try:
                    val = str(w.itemcget(iid, opt) or "")
                except tk.TclError:
                    continue
                if val.lower() in mapping:
                    try:
                        w.itemconfigure(iid, **{opt: mapping[val.lower()]})
                    except tk.TclError:
                        pass

    def _style_ttk(self) -> None:
        """（重）配置 ttk 样式与下拉列表配色 —— 建 UI 与切换主题时共用。"""
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TCombobox", fieldbackground=WHITE, background=WHITE,
                        foreground=TEXT, arrowcolor=TEXT_SUB,
                        bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                        selectbackground=BLUE_LIGHT, selectforeground=TEXT)
        self.root.option_add("*TCombobox*Listbox.background", SIDEBAR_BG)
        self.root.option_add("*TCombobox*Listbox.foreground", TEXT)
        self.root.option_add("*TCombobox*Listbox.selectBackground", BLUE_LIGHT)
        self.root.option_add("*TCombobox*Listbox.selectForeground", TEXT)
        self.root.option_add("*TCombobox*Listbox.font", FONT_SM)
        # ttk 滚动条（聊天区 / 侧栏统一；ttk 会加 Vertical./Horizontal. 前缀找布局）
        style.configure("Vertical.TScrollbar", background=SB_THUMB,
                        troughcolor=BAR_BG, bordercolor=BAR_BG,
                        arrowcolor=TEXT_SUB, relief="flat")
        style.map("Vertical.TScrollbar",
                  background=[("active", BLUE_DARK), ("pressed", BLUE_DARK)])
        style.configure("Horizontal.TScrollbar", background=SB_THUMB,
                        troughcolor=BAR_BG, bordercolor=BAR_BG,
                        arrowcolor=TEXT_SUB, relief="flat")
        style.map("Horizontal.TScrollbar",
                  background=[("active", BLUE_DARK), ("pressed", BLUE_DARK)])

    def _show_settings(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("设置")
        win.configure(bg=WHITE)
        win.geometry("520x560")
        win.transient(self.root)
        mode = "未配置"
        try:
            cfg = provider_mod.load_provider()
            if cfg and cfg.get("mode"):
                mode = str(cfg["mode"])
        except provider_mod.ProviderError:
            mode = "配置损坏"
        model = self.client.model if self.client else "（未配置）"
        rows = [
            ("接入模式", mode),
            ("模型", model),
            ("工作目录", str(self.workdir)),
            ("轮次上限", str(self.max_rounds)),
            ("返工上限", str(self.max_rework)),
        ]
        for k, v in rows:
            r = tk.Frame(win, bg=WHITE)
            r.pack(fill="x", padx=16, pady=4)
            tk.Label(r, text=k, bg=WHITE, fg=TEXT_SUB, font=FONT,
                     width=10, anchor="w").pack(side="left")
            tk.Label(r, text=v, bg=WHITE, fg=TEXT, font=FONT,
                     anchor="w").pack(side="left", fill="x", expand=True)

        # 外观：深 / 浅色切换
        r = tk.Frame(win, bg=WHITE)
        r.pack(fill="x", padx=16, pady=4)
        tk.Label(r, text="外观", bg=WHITE, fg=TEXT_SUB, font=FONT,
                 width=10, anchor="w").pack(side="left")
        self.settings_theme_lbl = tk.Label(
            r, text="深色" if self.theme == "dark" else "浅色",
            bg=WHITE, fg=TEXT, font=FONT, anchor="w")
        self.settings_theme_lbl.pack(side="left", fill="x", expand=True)
        tk.Button(r, text="切换", command=self._toggle_theme, bg=WHITE,
                  fg=BLUE, activebackground=BLUE_PALE, font=FONT_SM,
                  relief="flat", cursor="hand2", bd=1,
                  highlightbackground=BORDER).pack(side="left", ipady=2)

        tk.Label(win, text="设置快捷键（以 / 开头，可改）", bg=WHITE,
                 fg=TEXT_SUB, font=FONT, anchor="w").pack(
            fill="x", padx=16, pady=(8, 2))
        shortcut_vars: dict[str, tk.StringVar] = {}
        for action, label in SHORTCUT_ACTION_LABELS.items():
            current = next((k for k, v in self.shortcuts.items() if v == action),
                           "")
            r = tk.Frame(win, bg=WHITE)
            r.pack(fill="x", padx=16, pady=2)
            tk.Label(r, text=label, bg=WHITE, fg=TEXT, font=FONT_SM,
                     width=16, anchor="w").pack(side="left")
            var = tk.StringVar(value=current)
            e = tk.Entry(r, textvariable=var, font=FONT_SM, relief="flat",
                         highlightbackground=BORDER, highlightthickness=1,
                         width=18)
            e.pack(side="left", ipady=2)
            shortcut_vars[action] = var

        def save_all() -> None:
            final = {}
            for action, var in shortcut_vars.items():
                key = var.get().strip()
                if not key:
                    continue
                if not key.startswith("/"):
                    key = "/" + key
                final[key] = action
            if not final:
                final = dict(DEFAULT_SHORTCUTS)
            save_shortcuts(final)
            self.shortcuts = load_shortcuts()
            self._add_message("sys", "快捷键已保存。")
            win.destroy()

        btns = tk.Frame(win, bg=WHITE)
        btns.pack(fill="x", padx=16, pady=10)
        tk.Button(btns, text="保存快捷键", command=save_all, bg=WHITE,
                  fg=BLUE, relief="flat", font=FONT, cursor="hand2",
                  highlightbackground=BORDER).pack(side="left", ipady=3)
        tk.Button(btns, text="API 接入...", command=lambda: (
            self._show_api_setup(), win.destroy()), bg=BLUE, fg=ON_BLUE,
            activebackground=BLUE_DARK, font=FONT, relief="flat",
            cursor="hand2").pack(side="left", padx=10, ipady=4)
        tk.Button(btns, text="切换工作目录...", command=lambda: (
            self._change_workdir(), win.destroy()), bg=WHITE, fg=BLUE,
            activebackground=BLUE_LIGHT, font=FONT, relief="flat",
            cursor="hand2", highlightbackground=BORDER).pack(
            side="left", ipady=4)

    def _change_workdir(self) -> None:
        chosen = filedialog.askdirectory(
            initialdir=str(self.workdir), parent=self.root,
            title="选择工作目录（工具沙箱）")
        if chosen:
            self.workdir = Path(chosen).resolve()
            self.tools = ToolBox(self.workdir, client=self.client)
            self._refresh_file_tree()   # V2.0：切换工作目录后刷新文件树 / 待办
            self._refresh_plans()

    def _show_api_setup(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("API 接入")
        win.configure(bg=WHITE)
        win.geometry("520x600")
        win.transient(self.root)

        existing = {}
        try:
            existing = provider_mod.load_provider() or {}
        except provider_mod.ProviderError:
            existing = {}

        mode_var = tk.StringVar(value=existing.get("mode") or "")
        tk.Label(win, text="接入模式", bg=WHITE, fg=TEXT_SUB, font=FONT,
                 anchor="w").pack(fill="x", padx=18, pady=(14, 2))
        for key, label in (
            ("xiaomi", "小米 / MiMo API"),
            ("external", "外部 OpenAI 兼容"),
        ):
            tk.Radiobutton(win, text=label, variable=mode_var, value=key,
                           bg=WHITE, fg=TEXT, font=FONT, anchor="w",
                           selectcolor=BLUE_LIGHT, activebackground=WHITE
                           ).pack(fill="x", padx=22)

        entries = {}
        for key, label, show in (
            ("base_url", "base_url（外部模式必填）", "*"),
            ("model", "模型名（可选）", ""),
            ("api_key", "API Key", "*"),
        ):
            tk.Label(win, text=label, bg=WHITE, fg=TEXT_SUB, font=FONT,
                     anchor="w").pack(fill="x", padx=18, pady=(8, 0))
            e = tk.Entry(win, font=FONT, show=show, relief="flat",
                         highlightbackground=BORDER, highlightthickness=1)
            e.pack(fill="x", padx=18, ipady=4)
            if key in existing and key != "api_key":
                e.insert(0, str(existing.get(key) or ""))
            elif key == "api_key" and existing.get("mode") == "xiaomi":
                e.insert(0, "")
            entries[key] = e

        steps_box = tk.Text(win, height=10, font=FONT_SM, bg=SIDEBAR_BG,
                            relief="flat", padx=8, pady=6, state="normal")
        steps_box.pack(fill="both", expand=True, padx=18, pady=10)
        steps_box.insert(
            "1.0",
            "没有 Key？点下方「🚀 免费领取天启 Key」一键获取（100AP/月免费）。\n"
            "选其他服务商则点「获取 Key 步骤」查看如何申请。")
        steps_box.configure(state="disabled")

        def show_steps() -> None:
            mode = mode_var.get() or "xiaomi"
            lines = provider_mod.GET_KEY_STEPS.get(mode, [])
            steps_box.configure(state="normal")
            steps_box.delete("1.0", "end")
            steps_box.insert("1.0", "\n".join(lines))
            steps_box.configure(state="disabled")

        def save() -> None:
            mode = mode_var.get()
            if mode not in provider_mod.MODES:
                self._add_message("sys", "请先选择接入模式。")
                return
            key = entries["api_key"].get().strip()
            if not key:
                self._add_message("sys", "API Key 为空，未保存。")
                return
            data: dict = {"mode": mode, "api_key": key}
            model = entries["model"].get().strip()
            if model:
                data["model"] = model
            if mode == "external":
                base = entries["base_url"].get().strip().rstrip("/")
                if not base:
                    self._add_message("sys", "外部模式需要填写 base_url。")
                    return
                data["base_url"] = base
            try:
                provider_mod.save_provider(data)
                self.client = LLMClient.from_provider(
                    model=data.get("model"))
                self._add_message("sys", f"API 接入已保存（{mode}）。")
                self._refresh_models_async()
                self._check_welfare_async()   # 保存后立即查一次福利（弹窗/横幅）
                win.destroy()
            except LLMError as e:
                self._add_message("sys", f"保存后加载失败：{e}")

        row = tk.Frame(win, bg=WHITE)
        row.pack(fill="x", padx=18, pady=(0, 6))
        tk.Button(row, text="获取 Key 步骤", command=show_steps, bg=WHITE,
                  fg=BLUE, relief="flat", font=FONT, cursor="hand2",
                  highlightbackground=BORDER).pack(side="left", ipady=3)
        tk.Button(row, text="保存", command=save, bg=BLUE, fg=ON_BLUE,
                  activebackground=BLUE_DARK, relief="flat", font=FONT,
                  cursor="hand2").pack(side="right", ipady=3)

        # V1.6：一键免费领取天启 Key / 查询额度（网络请求在后台线程，
        # Tk 控件只在主线程经 after 轮询更新，与 _refresh_models_async 同款模式）
        def claim() -> None:
            try:
                btn_claim.configure(state="disabled", text="领取中…")
            except Exception:
                return
            box: dict = {"err": None, "data": None}
            try:
                cbase = provider_mod.gateway_root(
                    (provider_mod.load_provider() or {}).get("base_url"))
            except Exception:
                cbase = provider_mod.GATEWAY_BASE

            def work() -> None:
                try:
                    box["data"] = provider_mod.claim_free_key(base_url=cbase)
                except provider_mod.ProviderError as e:
                    box["err"] = str(e)
                except Exception as e:
                    box["err"] = f"网络错误，领取失败：{e}"

            def _fill(text: str) -> None:
                try:
                    steps_box.configure(state="normal")
                    steps_box.delete("1.0", "end")
                    steps_box.insert("1.0", text)
                    steps_box.configure(state="disabled")
                except Exception:
                    pass

            def poll() -> None:
                if box["data"] is None and box["err"] is None:
                    try:
                        win.after(150, poll)
                    except Exception:
                        pass
                    return
                try:
                    btn_claim.configure(state="normal",
                                        text="🚀 免费领取天启 Key")
                except Exception:
                    return  # 窗口已销毁
                if box["err"]:
                    _fill("领取失败：" + box["err"])
                    self._add_message("sys", box["err"])
                    return
                d = box["data"] or {}
                mode_var.set("external")
                try:
                    for k in ("base_url", "api_key", "model"):
                        entries[k].delete(0, "end")
                    entries["base_url"].insert(0, provider_mod.GATEWAY_V1)
                    entries["api_key"].insert(0, str(d.get("key") or ""))
                except Exception:
                    return
                ap = d.get("quota_ap") or 100
                _fill(
                    f"领取成功！星火免费档 {ap}AP"
                    "（1000 万 tokens/月，仅限 16 个 ×1 免费模型，每月刷新）。\n"
                    "已自动填好 base_url 与 Key —— 点「保存」完成接入，"
                    "即可开始对话。")
                self._add_message(
                    "sys", "已免费领取天启 Key，点「保存」完成接入。")

            threading.Thread(target=work, daemon=True).start()
            try:
                win.after(150, poll)
            except Exception:
                pass

        def quota() -> None:
            key = ""
            try:
                key = entries["api_key"].get().strip()
            except Exception:
                return
            if not key:
                try:
                    key = str(
                        (provider_mod.load_provider() or {}).get("api_key")
                        or "")
                except Exception:
                    key = ""
            if not key:
                self._add_message("sys", "请先填写或领取 Key，再查询额度。")
                return
            try:
                btn_quota.configure(state="disabled", text="查询中…")
            except Exception:
                return
            box: dict = {"err": None, "data": None}
            try:
                qbase = provider_mod.gateway_root(
                    (provider_mod.load_provider() or {}).get("base_url"))
            except Exception:
                qbase = provider_mod.GATEWAY_BASE

            def work() -> None:
                try:
                    box["data"] = provider_mod.fetch_quota(key, base_url=qbase)
                except provider_mod.ProviderError as e:
                    box["err"] = str(e)
                except Exception as e:
                    box["err"] = f"网络错误：{e}"

            def _fill(text: str) -> None:
                try:
                    steps_box.configure(state="normal")
                    steps_box.delete("1.0", "end")
                    steps_box.insert("1.0", text)
                    steps_box.configure(state="disabled")
                except Exception:
                    pass

            def poll() -> None:
                if box["data"] is None and box["err"] is None:
                    try:
                        win.after(150, poll)
                    except Exception:
                        pass
                    return
                try:
                    btn_quota.configure(state="normal", text="查询额度")
                except Exception:
                    return
                if box["err"]:
                    _fill("查询失败：" + box["err"])
                    return
                d = box["data"]
                quota_total = int(d.get("quota") or 0)
                used = int(d.get("used") or 0)
                left = max(quota_total - used, 0)
                ap_left = left // 100000  # 1AP = 10 万 tokens
                lines = [
                    f"套餐：{d.get('plan_name') or d.get('plan')}"
                    f"（{d.get('quota_ap')}AP/月）",
                    f"剩余：{left:,} tokens（约 {ap_left} AP）",
                    f"已用：{used:,} tokens",
                ]
                reset = d.get("resets_at")
                if reset:
                    try:
                        import datetime as _dt
                        ts = _dt.datetime.fromtimestamp(
                            int(reset) / 1000).strftime("%Y-%m-%d %H:%M")
                        lines.append(f"下次刷新：{ts}")
                    except Exception:
                        pass
                wline = self._welfare_line(d.get("welfare") or {})
                if wline:
                    lines.append("🎁 天启福利：" + wline)
                _fill("\n".join(lines))

            threading.Thread(target=work, daemon=True).start()
            try:
                win.after(150, poll)
            except Exception:
                pass

        row2 = tk.Frame(win, bg=WHITE)
        row2.pack(fill="x", padx=18, pady=(0, 14))
        btn_claim = tk.Button(
            row2, text="🚀 免费领取天启 Key", command=claim, bg=BLUE,
            fg=ON_BLUE, activebackground=BLUE_DARK, relief="flat",
            font=FONT, cursor="hand2")
        btn_claim.pack(side="left", ipady=3)
        btn_quota = tk.Button(
            row2, text="查询额度", command=quota, bg=WHITE, fg=BLUE,
            relief="flat", font=FONT, cursor="hand2",
            highlightbackground=BORDER)
        btn_quota.pack(side="right", ipady=3)

    def _pick_image(self) -> None:
        """L2：选图并把路径插入输入框（经 build_chat_messages 转多模态）。"""
        path = filedialog.askopenfilename(
            title="选择图片",
            filetypes=[("图片", "*.png *.jpg *.jpeg *.gif *.webp *.bmp")])
        if path:
            self.input.insert("1.0", path + " ")

    def _show_stats(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("运行统计")
        win.configure(bg=WHITE)
        win.geometry("560x360")
        win.transient(self.root)
        text = tk.Text(win, bg=CODE_BG, fg=TEXT, font=FONT_MONO,
                       wrap="word", relief="flat", bd=8)
        scroll = tk.Scrollbar(win, command=text.yview, bg=BLUE_LIGHT,
                              troughcolor=WHITE, activebackground=BLUE_DARK)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(fill="both", expand=True, padx=6, pady=6)
        text.insert("end", self.logger.stats_summary()
                    + "\n\n（统计覆盖本次启动以来的全部回合）")
        text.configure(state="disabled")

    def _show_log(self) -> None:
        win = tk.Toplevel(self.root)
        win.title("过程日志")
        win.configure(bg=WHITE)
        win.geometry("640x420")
        win.transient(self.root)
        text = tk.Text(win, bg=CODE_BG, fg=TEXT, font=FONT_MONO,
                       wrap="none", relief="flat", bd=8)
        scroll = tk.Scrollbar(win, command=text.yview, bg=BLUE_LIGHT,
                              troughcolor=WHITE, activebackground=BLUE_DARK)
        text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        text.pack(fill="both", expand=True, padx=6, pady=6)
        log = self.sessions[self.active]["log"]
        text.insert("end", "\n".join(log) if log else "（暂无过程记录）")
        text.configure(state="disabled")

    def _show_help(self) -> None:
        self._add_message("sys", HELP_TEXT)

    def _show_evolve(self) -> None:
        self._add_message("sys", status_summary())

    def _undo_last(self) -> None:
        """V1.8 /undo：回滚 Agent 在本工作目录最近一次文件修改（写文件/打补丁前自动备份）。"""
        done = undo_last_change(self.workdir)
        if done is None:
            self._add_message("sys", "没有可回滚的修改（Agent 改写文件时会自动备份）")
            return
        self._add_message("sys", "已回滚：\n" + "\n".join(f"  {d}" for d in done))

    def _toggle_mode(self) -> None:
        """V1.8 /mode：切换任务执行模式（直连 Agent ↔ 三角色流水线）。"""
        label = {"agent": "直连 Agent（单循环，快）",
                 "pipeline": "三角色流水线（规划/执行/验收）"}
        self.exec_mode = "pipeline" if self.exec_mode == "agent" else "agent"
        self._add_message("sys", f"执行模式：{label[self.exec_mode]}")

    def _run_shortcut(self, action: str) -> None:
        if action == "settings":
            self._show_settings()
        elif action == "api":
            self._show_api_setup()
        elif action == "help":
            self._show_help()
        elif action == "log":
            self._show_log()
        elif action == "stats":
            self._show_stats()
        elif action == "clear":
            self._clear()
        elif action == "evolve":
            self._show_evolve()
        elif action == "undo":
            self._undo_last()
        elif action == "mode":
            self._toggle_mode()
        elif action == "retry":
            self._regenerate()

    # ── 生命周期 ──

    def _on_close(self) -> None:
        self._save()
        for job in list(getattr(self, "_jobs", {}).values()):
            try:
                job["cancel"].set()
            except Exception:
                pass
        try:
            self._runner.stop()
        except Exception:
            pass
        try:
            self.tools.close_all()
        except Exception:
            pass
        try:
            self.logger.close()
        except Exception:
            pass
        permissions.set_confirmer(None)
        self.root.destroy()

    def run(self) -> int:
        self._refresh_history()
        self.input.focus_set()
        self.root.after(50, self._poll)
        self.root.after(800, self._welfare_loop)   # 启动后查福利：弹窗 + 首页横幅
        self.root.mainloop()
        return 0


def main() -> int:
    """桌面版入口：python -m agent.desktop"""
    app = DesktopApp(model=None, workdir=".")
    return app.run()


if __name__ == "__main__":
    raise SystemExit(main())
