"""桌面端会话统一（2b）与权限确认弹窗（2a）测试。"""
from __future__ import annotations

import json
import threading
import time

import pytest

import agent.desktop as dm
from agent.sessions import SessionStore


# ── 2b：会话适配与迁移 ──

def test_session_roundtrip():
    sess = {"title": "对话一", "messages": [("user", "你好"),
                                            ("assistant", "在"),
                                            ("status", "规划中...")],
            "log": ["[planner] 思考中"]}
    entry = dm.session_to_store(sess)
    assert entry["id"]
    assert entry["messages"][0] == {"role": "user", "content": "你好"}
    back = dm.session_from_store(entry)
    assert back["id"] == entry["id"]
    assert back["title"] == "对话一"
    assert back["messages"] == sess["messages"]
    assert back["log"] == sess["log"]


def test_load_migrates_legacy(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    legacy = tmp_path / "legacy.json"
    legacy.write_text(json.dumps(
        [{"title": "旧会话", "messages": [["user", "旧问题"],
                                          ["assistant", "旧回答"]],
          "log": ["[x] y"]}], ensure_ascii=False), encoding="utf-8")
    sessions = dm.load_desktop_sessions(store, legacy)
    assert len(sessions) == 1
    assert sessions[0]["title"] == "旧会话"
    assert sessions[0]["messages"][0] == ("user", "旧问题")
    assert sessions[0]["id"]  # 分配了 id
    # 已迁移到 store（二次加载走 store，不再依赖 legacy）
    assert len(store.list()) == 1
    again = dm.load_desktop_sessions(store, tmp_path / "gone.json")
    assert again[0]["title"] == "旧会话"


def test_load_prefers_store_over_legacy(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    store.save({"id": "s1", "title": "新库会话",
                "messages": [{"role": "user", "content": "x"}], "log": []})
    legacy = tmp_path / "legacy.json"
    legacy.write_text('[{"title": "旧", "messages": [], "log": []}]',
                      encoding="utf-8")
    sessions = dm.load_desktop_sessions(store, legacy)
    assert sessions[0]["title"] == "新库会话"


def test_load_fresh_when_nothing(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    # legacy 不存在 → load_sessions 返回默认空会话 → 迁移一份空的
    sessions = dm.load_desktop_sessions(store, tmp_path / "no.json")
    assert len(sessions) == 1
    assert sessions[0]["title"] == "新对话"


def test_save_backfills_id(tmp_path):
    store = SessionStore(tmp_path / "sessions")
    sessions = [{"title": "t", "messages": [("user", "m")], "log": []}]
    dm.save_desktop_sessions(store, sessions)
    assert sessions[0]["id"]  # 回填
    sid = sessions[0]["id"]
    sessions[0]["messages"].append(("assistant", "r"))
    dm.save_desktop_sessions(store, sessions)
    assert sessions[0]["id"] == sid  # id 稳定
    data = store.load(sid)
    assert len(data["messages"]) == 2


# ── 2a：权限确认弹窗 ──

def test_confirm_dialog_full(tmp_path, monkeypatch):
    """单实例顺序覆盖：注册 → 允许 → 拒绝 → 超时 → 关闭清除。

    （同一进程反复创建/销毁 Tk 在本机会触发 init.tcl 误报，故合并为单实例。）
    """
    from agent import permissions as perm
    from agent.runlog import RunLogger as _RL
    monkeypatch.setattr(dm, "SessionStore",
                        lambda: SessionStore(tmp_path / "sessions"))
    monkeypatch.setattr(dm, "SESSIONS_PATH", tmp_path / "legacy.json")
    monkeypatch.setattr(
        dm, "RunLogger",
        lambda tag="x": _RL(root=tmp_path / "runs", tag=tag))
    monkeypatch.setattr(dm, "EFFORT_PATH", tmp_path / "effort.json")
    try:
        app = dm.DesktopApp(model=None, workdir=str(tmp_path))
    except Exception as e:  # 无图形环境时跳过
        pytest.skip(f"桌面环境不可用：{e}")
    try:
        assert perm._confirmer is not None  # init 已注册

        # 允许
        monkeypatch.setattr(dm.messagebox, "askyesno",
                            lambda *a, **k: True)
        r1, d1 = {}, threading.Event()
        app.q.put(("confirm", "rm -rf 测试", r1, d1))
        app._poll()  # 主线程处理 confirm 事件
        assert d1.is_set() and r1["ok"] is True

        # 拒绝
        monkeypatch.setattr(dm.messagebox, "askyesno",
                            lambda *a, **k: False)
        r2, d2 = {}, threading.Event()
        app.q.put(("confirm", "危险操作", r2, d2))
        app._poll()
        assert d2.is_set() and r2["ok"] is False

        # 超时（无人处理队列）→ fail-safe 拒绝
        app.CONFIRM_TIMEOUT = 0.2
        assert app._confirm_via_dialog("无人响应") is False

        # 统计面板（③）
        app.logger.event("timing", "llm ttft=0.1s total=0.2s")
        app.logger.event("usage", "prompt=10 completion=5 total=15（API）")
        assert "LLM 调用：1 次" in app.logger.stats_summary()
        app._show_stats()
        app._run_shortcut("stats")

        # V1.9：福利横幅显示 / 关闭
        app._show_welfare_banner("🎁 天启福利已生效：重置卡 ×1")
        assert app._welfare_banner.winfo_manager() == "pack"
        assert "重置卡 ×1" in app._welfare_banner_lbl.cget("text")
        app._hide_welfare_banner()
        assert app._welfare_banner.winfo_manager() == ""

        # V1.8：版本号 / /mode 切换 / /undo 友好提示（无快照）
        assert dm.APP_VERSION in str(app.root.title())
        assert app.exec_mode == "agent"
        app._run_shortcut("mode")
        assert app.exec_mode == "pipeline"
        app._run_shortcut("mode")
        assert app.exec_mode == "agent"
        app._run_shortcut("undo")
        sys_texts = [t for w, t in app.sessions[app.active]["messages"] if w == "sys"]
        assert any("执行模式：直连 Agent" in t for t in sys_texts)
        assert any("没有可回滚" in t for t in sys_texts)

        # V2.0：工作台侧栏三标签 / 多会话标签 / 文件树 / 计划面板
        assert dm.APP_VERSION == "2.1"
        assert app._side_tab == "sessions"
        app._switch_side_tab("files")
        assert app._side_tab == "files"
        app._switch_side_tab("plans")
        assert app._side_tab == "plans"
        app._switch_side_tab("sessions")
        assert app.tab_bar.winfo_children()          # 顶部多会话标签栏已渲染
        before_tabs = len(app._open_tabs)
        app._new_chat()
        assert len(app._open_tabs) == before_tabs + 1

        # V2.2：⚡ 推理强度滑块 + ⚡ 模型 · 档位 胶囊
        assert app.effort == "Medium"
        assert app.effort_canvas.winfo_exists() and app.pill_canvas.winfo_exists()
        pill_items = [app.pill_canvas.itemcget(i, "text") for i in app.pill_canvas.find_all()
                      if app.pill_canvas.type(i) == "text"]
        assert any("⚡" in t and "Medium" in t for t in pill_items), pill_items
        app._set_effort("High")
        assert app.effort == "High" and app.effort_lbl.cget("text") == "High"
        pill_items = [app.pill_canvas.itemcget(i, "text") for i in app.pill_canvas.find_all()
                      if app.pill_canvas.type(i) == "text"]
        assert any("High" in t for t in pill_items), pill_items
        assert json.loads((tmp_path / "effort.json").read_text(encoding="utf-8"))["effort"] == "High"
        # 模拟拖动到滑块最左端 → Low 档
        import types as _types
        app._on_effort_drag(_types.SimpleNamespace(x=10))
        assert app.effort == "Low" and app.effort_lbl.cget("text") == "Low"
        # 拖到最右端 → Ultra 档（5 档）
        app._on_effort_drag(_types.SimpleNamespace(x=210))
        assert app.effort == "Ultra" and app.effort_lbl.cget("text") == "Ultra"
        app._set_effort("Medium")

        # V2.3：思考过程灰色可折叠 + 流式思考/正文事件
        head, body = app._render_reasoning("先分析问题，再给结论。")
        assert "思考过程" in head.cget("text") and "点击展开" in head.cget("text")
        assert body.winfo_manager() == ""            # 默认折叠
        head.invoke()
        app.root.update()
        assert body.winfo_manager() == "pack"
        assert body.cget("fg") == dm.TEXT_SUB        # 灰色字体
        head.invoke()
        app.root.update()
        assert body.winfo_manager() == ""
        import tkinter as tk
        lt = tk.Text(app.root)
        dm.DesktopApp._render_live_think(lt, "想想想", "正文")
        assert "想想想" in lt.get("1.0", "end") and "正文" in lt.get("1.0", "end")
        assert lt.tag_cget("think", "foreground") == dm.TEXT_SUB
        lt.destroy()
        # 模拟流式事件（reasoning + delta + stream_done）→ 落库为 reasoning / assistant 消息
        app._new_chat()
        sid_m = dm._ensure_session_id(app.sessions[app.active])
        job_m = app._new_job(sid_m, "chat", streaming=True)
        app.streaming = True
        app._stream_buf = ""
        app._live_row = app._new_live_assistant()
        job_m["live_row"] = app._live_row
        app.q.put(("reasoning", sid_m, "第一步：理解题意。"))
        app.q.put(("delta", sid_m, "最终答案：42"))
        app.q.put(("stream_done", sid_m))
        app._poll()
        msgs_m = app.sessions[app.active]["messages"]
        assert ("reasoning", "第一步：理解题意。") in msgs_m
        assert any(w == "assistant" and "最终答案：42" in t for w, t in msgs_m)
        assert app.busy is False

        # V1.9：代码块复制按钮 / 导出 Markdown / 停止生成
        import tkinter as tk
        t = tk.Text(app.root)
        app._insert_markdown(t, "```python\nprint(1)\n```")
        app._add_code_copy_buttons(t)
        wins = t.window_names()
        assert len(wins) == 1
        cbtn = t.nametowidget(wins[0])
        cbtn.invoke()
        app.root.update()
        assert app.root.clipboard_get() == "print(1)"
        assert "已复制" in cbtn.cget("text")
        t.destroy()
        monkeypatch.setattr(dm.filedialog, "asksaveasfilename",
                            lambda **k: str(tmp_path / "out.md"))
        app._export_markdown()
        exported = (tmp_path / "out.md").read_text(encoding="utf-8")
        assert "导出自 天启 V2.1" in exported
        app._set_busy(True)
        app._stop_generation()
        assert app._cancel.is_set()
        app._set_busy(False)
        assert app.stop_btn.cget("state") == "disabled"

        # 图片按钮（L2）：选图插入路径
        monkeypatch.setattr(dm.filedialog, "askopenfilename",
                            lambda **k: str(tmp_path / "pic.png"))
        app._pick_image()
        assert "pic.png" in app.input.get("1.0", "end")

        # 关闭：清除确认回调
        app._on_close()
        assert perm._confirmer is None
    finally:
        try:
            app.root.destroy()
        except Exception:
            pass


# ── V1.9：体验增强（停止生成 / 导出 Markdown / 代码块复制 / 失败重试） ──

def test_app_version_is_21():
    assert dm.APP_VERSION == "2.1"


def test_export_session_markdown():
    sess = {"title": "修复登录 bug", "messages": [
        ("user", "你好"), ("status", "规划中..."), ("assistant", "在的"),
        ("sys", "工具 → 日志"), ("user", "帮我改代码"),
        ("assistant", "```python\nprint(1)\n```"),
    ]}
    md = dm.export_session_markdown(sess, exported_at="2026-12-26 10:00")
    assert md.startswith("# 修复登录 bug\n")
    assert "导出自 天启 V2.1 · 2026-12-26 10:00" in md
    assert "## 🧑 用户\n\n你好" in md
    assert "## 🤖 天启\n\n在的" in md
    assert "```python\nprint(1)\n```" in md
    assert "规划中..." not in md and "工具 → 日志" not in md
    empty = dm.export_session_markdown({"title": "空", "messages": [
        ("status", "x")]}, exported_at="t")
    assert "暂无对话内容" in empty


def test_cancel_proxy_raises_and_forwards_on_delta():
    ev = threading.Event()
    inner = type("C", (), {"on_delta": None, "last_timing": {"ttft": 1},
                           "last_usage": {"total_tokens": 2},
                           "chat": lambda self, m: {"role": "assistant"}})()
    proxy = dm._CancelProxy(inner, ev)
    assert proxy.chat([]) == {"role": "assistant"}
    assert proxy.last_timing == {"ttft": 1}
    assert proxy.last_usage == {"total_tokens": 2}
    seen = []

    def cb(t):
        seen.append(t)

    proxy.on_delta = cb
    assert inner.on_delta is cb
    ev.set()
    with pytest.raises(dm.Cancelled):
        proxy.chat([])


def test_cancel_tools_raises_before_execute():
    ev = threading.Event()
    calls = []

    class Inner:
        workdir = "/tmp/wd"

        def schemas(self):
            return [1]

        def close_all(self):
            calls.append("close")

        def execute(self, name, args):
            calls.append(name)
            return "ok"

    proxy = dm._CancelTools(Inner(), ev)
    assert proxy.workdir == "/tmp/wd"
    assert proxy.schemas() == [1]
    assert proxy.execute("read_file", {}) == "ok"
    ev.set()
    with pytest.raises(dm.Cancelled):
        proxy.execute("write_file", {})
    assert calls == ["read_file"]


def test_stop_generation_sets_cancel_event():
    st = {}
    fake = type("F", (), {})()
    fake.busy = True
    fake.streaming = False
    fake._cancel = threading.Event()
    fake._set_state = lambda text, color=None: st.setdefault("state", text)
    dm.DesktopApp._stop_generation(fake)
    assert fake._cancel.is_set()
    assert st["state"] == "正在停止…"


def test_chat_worker_cancel_mid_stream():
    q = []

    class Q:
        def put(self, x):
            q.append(x)

    ev = threading.Event()

    class FakeClient:
        on_delta = None

        def chat(self, messages, tools=None):
            self.on_delta("前半段")
            ev.set()                 # 用户点「停止」
            self.on_delta("后半段")   # 下一次增量触发取消
            return {"content": "x"}

    fake = type("F", (), {})()
    fake._cancel = ev
    fake.q = Q()
    fake.client = FakeClient()
    fake.sessions = [{"title": "t", "messages": [], "log": []}]
    fake.active = 0
    fake.logger = type("L", (), {"event": lambda *a: None})()
    dm.DesktopApp._chat_worker(fake, "问题")
    kinds = [x[0] for x in q]
    sid = fake.sessions[0]["id"]
    assert kinds == ["delta", "sys", "stream_done"]
    assert q[0] == ("delta", sid, "前半段")
    assert q[1][0] == "sys" and "已停止生成" in q[1][2]
    assert q[2] == ("stream_done", sid)
    assert fake.client.on_delta is None


def test_agent_worker_cancel_before_run(tmp_path, monkeypatch):
    class Q:
        def __init__(self):
            self.items = []

        def put(self, x):
            self.items.append(x)

    ev = threading.Event()
    ev.set()   # 已点停止：代理 client 在 chat 前拦截，不发起任何请求
    fake = type("F", (), {})()
    fake.client = type("C", (), {"on_delta": None,
                                 "chat": lambda self, *a, **k: (_ for _ in ()).throw(AssertionError("不应发起 chat"))})()
    class _FakeTools:
        workdir = str(tmp_path)

        def schemas(self):
            return []

    fake.tools = _FakeTools()
    fake.q = Q()
    fake.max_rework = 2
    fake.max_rounds = 20
    fake.active = 0
    fake.sessions = [{"title": "t", "messages": [], "log": []}]
    fake.logger = type("L", (), {"event": lambda self, r, t: None})()
    fake._cancel = ev
    monkeypatch.setattr(dm, "route_task", lambda t: "fast")
    dm.DesktopApp._agent_worker(fake, "任务")
    kinds = [e[0] for e in fake.q.items]
    sid = fake.sessions[0]["id"]
    assert kinds == ["stream_done", "sys", "busy"]
    assert fake.q.items[0] == ("stream_done", sid)
    assert "已停止任务" in fake.q.items[1][2]
    assert fake.q.items[2] == ("busy", sid, False)


def test_default_shortcuts_include_undo_and_mode(tmp_path):
    sc = dm.load_shortcuts(tmp_path / "none.json")
    assert sc["/undo"] == "undo" and sc["/mode"] == "mode"
    assert sc["/retry"] == "retry"
    dm.save_shortcuts({"/undo": "undo", "/mode": "mode", "/retry": "retry",
                       "/x": "bogus"}, tmp_path / "s.json")
    saved = json.loads((tmp_path / "s.json").read_text(encoding="utf-8"))
    assert saved == {"/undo": "undo", "/mode": "mode", "/retry": "retry"}   # 非法动作被过滤
    assert dm.shortcut_action("/undo", sc) == "undo"
    assert dm.shortcut_action("/mode", sc) == "mode"
    assert dm.shortcut_action("/retry", sc) == "retry"


def test_md_disp_units_cjk():
    assert dm._md_disp_units("ab") == 2
    assert dm._md_disp_units("中文") == 4


def test_format_md_table_aligned():
    out = dm.format_md_table(["| 模型 | 倍率 |", "|---|---|", "| X1 | ×66 |"])
    assert len(out) == 3
    assert out[0].startswith("模型") and "倍率" in out[0]
    assert set(out[1]) == {"─"} and len(out[1]) > 5
    assert "X1" in out[2] and "×66" in out[2]
    assert "|" not in "".join(out)                     # 管道符被消费
    # 无分隔行也能渲染；列宽按 CJK 双宽对齐（表头宽度 4 → X1 后补 2 空格）
    out2 = dm.format_md_table(["| 名字 | 值 |", "| X1 | 1 |"])
    assert len(out2) == 3
    assert out2[2].startswith("X1  ")                   # X1 占 2 列，补齐到 4 列
    # 缺列补空不崩
    out3 = dm.format_md_table(["| a | b |", "|---|---|", "| 1 |"])
    assert len(out3) == 3 and "1" in out3[2]


def test_agent_worker_streams_and_reports(tmp_path, monkeypatch):
    """直连 Agent 工作线程：增量→delta、工具→status、结束→stream_done+result+busy。"""
    class _Q:
        def __init__(self):
            self.items = []

        def put(self, x):
            self.items.append(x)

    sess = {"title": "t", "messages": [], "log": []}

    class FakeSelf:
        pass

    fake = FakeSelf()
    fake.client = type("C", (), {"on_delta": None})()
    fake.tools = object()
    fake.q = _Q()
    fake.max_rework = 2
    fake.max_rounds = 20
    fake.active = 0
    fake.sessions = [sess]
    fake._cancel = threading.Event()

    class FakeLogger:
        def __init__(self):
            self.events = []

        def event(self, r, t):
            self.events.append((r, t))

    fake.logger = FakeLogger()
    seen = {}

    def fake_runner(client, tools, task, **kw):
        seen["task"] = task
        kw["on_delta"]("第一段")
        kw["on_event"]("tool", "write_file")
        kw["on_event"]("timing", "llm ttft=0.1s")
        return {"passed": True, "echoed": True, "rounds": 1, "agent": True,
                "steps": [{"step": task, "ok": True, "output": "完成"}],
                "report": "完成"}

    monkeypatch.setattr(dm, "route_task", lambda t: "fast")
    monkeypatch.setattr(dm, "code_task_runner", fake_runner)
    (tmp_path / "a.py").write_text("x = 1", encoding="utf-8")
    dm.DesktopApp._agent_worker(fake, "改 @a.py")
    sid = sess["id"]
    types = [e[0] for e in fake.q.items]
    assert types == ["delta", "tool", "stream_done", "result", "busy"]
    assert fake.q.items[0] == ("delta", sid, "第一段")
    assert fake.q.items[1] == ("tool", sid, dm.tool_card_text("write_file"))
    assert fake.q.items[3][1] == sid and fake.q.items[3][2]["echoed"] is True
    assert fake.q.items[4] == ("busy", sid, False)
    assert fake.client.on_delta is None                  # 收尾清理
    assert sess["log"][0] == "第一段"                     # 增量进过程日志
    assert "[tool] write_file" in sess["log"]
    assert ("timing", "llm ttft=0.1s") in fake.logger.events


# ── V1.9：客户端福利展示（后台发放 → 首页横幅 + 弹窗公告） ──

def test_welfare_line():
    assert dm.DesktopApp._welfare_line(
        {"reset": 1, "double": 2, "bonus_ap": 100, "extend_days": 7, "total": 5}
    ) == "重置卡 ×1 · 双倍额度 ×2 · 加量 +100AP · 延期 +7天"
    assert dm.DesktopApp._welfare_line({}) == ""
    assert dm.DesktopApp._welfare_line(None) == ""


def test_apply_welfare_shows_banner_popup_and_acks(monkeypatch):
    shown = {}
    acks = []
    fake = type("F", (), {})()
    fake.root = object()
    fake._welfare_line = dm.DesktopApp._welfare_line
    fake._show_welfare_banner = lambda t: shown.setdefault("banner", t)
    monkeypatch.setattr(dm.messagebox, "showinfo",
                        lambda *a, **k: shown.setdefault("popup", a[1]))

    def fake_ack(key, ids=None, base_url=None):
        acks.append((key, ids, base_url))
        return {"ok": True, "acked": len(ids or [])}

    monkeypatch.setattr(dm.provider_mod, "ack_grants", fake_ack)
    data = {
        "grants": [{"id": "GRT-1", "type": "reset"},
                   {"id": "GRT-2", "type": "double"},
                   {"id": "GRT-3", "type": "bonus", "value": 100},
                   {"id": "GRT-4", "type": "extend", "value": 7}],
        "unseen": [{"id": "GRT-1", "type": "reset"},
                   {"id": "GRT-2", "type": "double"},
                   {"id": "GRT-3", "type": "bonus", "value": 100},
                   {"id": "GRT-4", "type": "extend", "value": 7}],
        "welfare": {"reset": 1, "double": 1, "bonus_ap": 100, "extend_days": 7, "total": 4},
    }
    dm.DesktopApp._apply_welfare(fake, data, "sk-tq-k", "https://base")
    assert "重置卡 ×1" in shown["banner"]
    assert "双倍额度 ×1" in shown["banner"] and "+100AP" in shown["banner"]
    assert "延期 +7天" in shown["banner"]
    assert "重置卡 ×1" in shown["popup"]
    assert "双倍额度 ×1" in shown["popup"] and "+100AP" in shown["popup"]
    assert "延期卡 +7 天" in shown["popup"]
    for _ in range(100):
        if acks:
            break
        time.sleep(0.02)
    assert acks and acks[0][0] == "sk-tq-k"
    assert acks[0][1] == ["GRT-1", "GRT-2", "GRT-3", "GRT-4"]
    assert acks[0][2] == "https://base"


def test_apply_welfare_seen_only_updates_banner(monkeypatch):
    shown = {}
    fake = type("F", (), {})()
    fake.root = object()
    fake._welfare_line = dm.DesktopApp._welfare_line
    fake._show_welfare_banner = lambda t: shown.setdefault("banner", t)

    def _fail(*a, **k):
        raise AssertionError("已读福利不应再弹窗/回执")

    monkeypatch.setattr(dm.messagebox, "showinfo", _fail)
    monkeypatch.setattr(dm.provider_mod, "ack_grants", _fail)
    data = {"grants": [{"id": "GRT-1", "type": "double", "seen": 1}],
            "unseen": [],
            "welfare": {"reset": 0, "double": 1, "bonus_ap": 0, "total": 1}}
    dm.DesktopApp._apply_welfare(fake, data, "sk-tq-k", "https://base")
    assert "双倍额度 ×1" in shown["banner"]
    assert "popup" not in shown


def test_check_welfare_async_skips_non_gateway(monkeypatch):
    """非 external 模式/无 Key 时不发请求。"""
    calls = []
    monkeypatch.setattr(dm.provider_mod, "load_provider",
                        lambda: {"mode": "xiaomi", "api_key": "x"})
    monkeypatch.setattr(dm.provider_mod, "fetch_grants",
                        lambda *a, **k: calls.append(1))
    fake = type("F", (), {"q": None})()
    dm.DesktopApp._check_welfare_async(fake)
    time.sleep(0.1)
    assert calls == []


def test_agent_worker_error_path(tmp_path, monkeypatch):
    class _Q:
        def __init__(self):
            self.items = []

        def put(self, x):
            self.items.append(x)

    fake = type("F", (), {})()
    fake.client = type("C", (), {"on_delta": None})()
    fake.tools = object()
    fake.q = _Q()
    fake.max_rework = 2
    fake.max_rounds = 20
    fake.active = 0
    fake.sessions = [{"title": "t", "messages": [], "log": []}]
    fake._cancel = threading.Event()

    class FakeLogger:
        def event(self, r, t):
            pass

    fake.logger = FakeLogger()

    def boom(*a, **k):
        raise RuntimeError("炸了")

    monkeypatch.setattr(dm, "route_task", lambda t: "fast")
    monkeypatch.setattr(dm, "code_task_runner", boom)
    dm.DesktopApp._agent_worker(fake, "任务")
    types = [e[0] for e in fake.q.items]
    assert types == ["stream_done", "err", "busy"]
    assert "炸了" in fake.q.items[1][2]


# ── V2.2：推理强度（Low/Medium/High/Max/Ultra）滑块与胶囊 ──

def test_effort_hints_and_normalize():
    from agent import effort as ef
    assert ef.EFFORT_LEVELS == ("Low", "Medium", "High", "Max", "Ultra")
    assert "简洁" in ef.effort_hint("Low")
    assert ef.effort_hint("Medium") == ""
    assert "深入思考" in ef.effort_hint("High")
    assert "最高推理深度" in ef.effort_hint("Max")
    assert "极限推理强度" in ef.effort_hint("Ultra")
    assert ef.effort_hint(None) == "" and ef.effort_hint("乱写") == ""
    assert ef.normalize_effort("High") == "High"
    assert ef.normalize_effort("ultra") == "Ultra"
    # 旧版中文档位兼容
    assert ef.normalize_effort("高") == "High"
    assert ef.normalize_effort("低") == "Low"
    assert ef.normalize_effort("中") == "Medium"
    assert ef.normalize_effort("other") == ef.DEFAULT_EFFORT


def test_short_model_name():
    assert dm.short_model_name("xiaomi/mimo-v2.6-pro") == "mimo-v2.6-pro"
    assert dm.short_model_name("GLM-4.7-Flash") == "GLM-4.7-Flash"
    assert dm.short_model_name("") == "未选模型"
    long_name = "a" * 30
    assert dm.short_model_name(long_name) == "a" * 16 + "…"


def test_effort_index_mapping():
    assert dm.effort_index(10, 216, 5) == 0
    assert dm.effort_index(16, 216, 5) == 0
    assert dm.effort_index(62, 216, 5) == 1
    assert dm.effort_index(108, 216, 5) == 2
    assert dm.effort_index(154, 216, 5) == 3
    assert dm.effort_index(200, 216, 5) == 4
    assert dm.effort_index(999, 216, 5) == 4
    assert dm.effort_index(-50, 216, 5) == 0
    # 默认档位数为 5
    assert dm.effort_index(108, 216) == 2


def test_load_save_effort(tmp_path):
    p = tmp_path / "effort.json"
    assert dm.load_effort(p) == "Medium"
    dm.save_effort("High", p)
    assert dm.load_effort(p) == "High"
    # 旧版中文存档自动兼容
    p.write_text('{"effort": "高"}', encoding="utf-8")
    assert dm.load_effort(p) == "High"
    dm.save_effort("Ultra", p)
    assert dm.load_effort(p) == "Ultra"
    p.write_text('{"effort": "乱写"}', encoding="utf-8")
    assert dm.load_effort(p) == "Medium"
    p.write_text("not json", encoding="utf-8")
    assert dm.load_effort(p) == "Medium"


def test_build_chat_messages_effort_hint():
    from agent.cli import build_chat_messages
    sys_high = build_chat_messages([], "问题", effort="High")[0]["content"]
    sys_low = build_chat_messages([], "问题", effort="Low")[0]["content"]
    sys_max = build_chat_messages([], "问题", effort="Max")[0]["content"]
    sys_ultra = build_chat_messages([], "问题", effort="Ultra")[0]["content"]
    sys_mid = build_chat_messages([], "问题", effort="Medium")[0]["content"]
    sys_none = build_chat_messages([], "问题")[0]["content"]
    assert "推理强度：High" in sys_high and "深入思考" in sys_high
    assert "推理强度：Low" in sys_low and "简洁直接" in sys_low
    assert "推理强度：Max" in sys_max and "最高推理深度" in sys_max
    assert "推理强度：Ultra" in sys_ultra and "极限推理强度" in sys_ultra
    assert "推理强度" not in sys_mid and sys_mid == sys_none


def test_chat_messages_wrapper_passes_effort():
    msgs = dm.chat_messages([("user", "你好"), ("assistant", "嗨")], "继续", effort="High")
    assert "推理强度：High" in msgs[0]["content"]


# ── V2.0：工作台 / 自主智能体 ──

def test_build_workspace_tree(tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("x", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("x", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "README.md").write_text("hi", encoding="utf-8")
    deep = tmp_path / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    (deep / "deep.txt").write_text("x", encoding="utf-8")
    nodes = dm.build_workspace_tree(tmp_path)
    names = [n["name"] for n in nodes]
    assert "src" in names and "README.md" in names
    assert ".git" not in names and "__pycache__" not in names
    assert all(n["is_dir"] for n in nodes[:-1]) and nodes[-1]["is_dir"] is False  # 目录在前、文件在后
    src = next(n for n in nodes if n["name"] == "src")
    assert src["children"][0]["name"] == "app.py"
    assert src["children"][0]["rel"] == "src/app.py"

    def all_names(ns):
        for n in ns:
            yield n["name"]
            yield from all_names(n["children"])

    t2 = dm.build_workspace_tree(tmp_path, max_depth=2)
    flat2 = list(all_names(t2))
    assert "a" in flat2 and "b" in flat2 and "c" not in flat2 and "d" not in flat2
    assert len(dm.build_workspace_tree(tmp_path, max_entries=1)) == 1


def test_load_todo_items(tmp_path):
    import hashlib
    wd = tmp_path / "wd"
    wd.mkdir()
    tdir = tmp_path / "todos"
    tdir.mkdir()
    key = hashlib.sha1(str(wd.resolve()).encode("utf-8")).hexdigest()[:16]
    (tdir / f"{key}.json").write_text(json.dumps(
        [{"text": "写测试", "done": False}, {"text": "改 bug", "done": True}],
        ensure_ascii=False), encoding="utf-8")
    items = dm.load_todo_items(wd, todo_root=tdir)
    assert items == [{"text": "写测试", "done": False},
                     {"text": "改 bug", "done": True}]
    assert dm.load_todo_items(tmp_path / "other", todo_root=tdir) == []


def test_tool_card_text_and_research_topic():
    assert dm.tool_card_text("write_file").startswith("✍")
    assert dm.tool_card_text("unknown_tool") == "🛠 unknown_tool"
    assert dm.research_topic_of("/research AI 芯片") == "AI 芯片"
    assert dm.research_topic_of("/研究 2026 市场") == "2026 市场"
    assert dm.research_topic_of("普通问题") is None
    assert dm.research_topic_of("/research") is None


def test_format_queue_time():
    import datetime as _dt
    ts = 1700000000
    assert dm.format_queue_time(ts) == _dt.datetime.fromtimestamp(ts).strftime("%m-%d %H:%M")
    assert dm.format_queue_time("bad") == "-"


def test_session_helpers():
    sess = {"title": "t", "messages": [], "log": []}
    sid = dm._ensure_session_id(sess)
    assert sess["id"] == sid and sid
    assert dm._ensure_session_id(sess) == sid
    arr = [{"id": "a"}, {"id": sid}]
    assert dm._session_index(arr, sid) == 1
    assert dm._session_index(arr, "nope") == -1


def test_push_message_background_session():
    fake = type("F", (), {})()
    fake.sessions = [
        {"id": "s1", "title": "a", "messages": [], "log": []},
        {"id": "s2", "title": "b", "messages": [], "log": []},
    ]
    fake.active = 0
    saved = []
    fake._save = lambda: saved.append(1)
    dm.DesktopApp._push_message(fake, "s2", "assistant", "后台完成")
    assert fake.sessions[1]["messages"] == [("assistant", "后台完成")]
    assert fake.sessions[0]["messages"] == []
    assert saved == [1]
    dm.DesktopApp._push_message(fake, "ghost", "sys", "丢弃")
    assert len(saved) == 1


def test_research_worker_success(tmp_path, monkeypatch):
    from agent import research as research_mod
    q = []

    class Q:
        def put(self, x):
            q.append(x)

    fake = type("F", (), {})()
    fake.sessions = [{"id": "s1", "title": "t", "messages": [], "log": []}]
    fake.active = 0
    fake.q = Q()
    fake.client = type("C", (), {"on_delta": None})()
    fake.logger = type("L", (), {"event": lambda self, r, t: None})()
    fake._cancel = threading.Event()
    fake.workdir = tmp_path

    def fake_run_research(client, workdir, topic, **kw):
        kw["on_event"]("tool", "web_search")
        return {"ok": True, "topic": topic, "report": f"# {topic}\n\n报告",
                "file": str(tmp_path / "r.md"), "error": ""}

    monkeypatch.setattr(research_mod, "run_research", fake_run_research)
    dm.DesktopApp._research_worker(fake, "主题", "s1", fake._cancel)
    types = [e[0] for e in q]
    assert types == ["tool", "research_done", "busy"]
    assert q[0] == ("tool", "s1", dm.tool_card_text("web_search"))
    assert q[1][2]["report"].startswith("# 主题")
    assert q[2] == ("busy", "s1", False)


# ── 模型下拉动态刷新（后台拉 /models，主线程轮询落地） ──

def test_model_dropdown_refresh_from_upstream(tmp_path, monkeypatch):
    """启动后从上游 /models 拉模型填充下拉。

    后台线程只写普通属性，after 轮询全程留在主线程——回归点：
    若改回「后台线程直接调 widget.after」，非 mainloop 环境会抛
    RuntimeError: main thread is not in main loop 并被静默吞掉。
    """
    from agent.runlog import RunLogger as _RL
    monkeypatch.setattr(dm, "SessionStore",
                        lambda: SessionStore(tmp_path / "sessions"))
    monkeypatch.setattr(dm, "SESSIONS_PATH", tmp_path / "legacy.json")
    monkeypatch.setattr(dm, "RunLogger",
                        lambda tag="x": _RL(root=tmp_path / "runs", tag=tag))

    class StubClient:
        """假上游：构造零网络，list_models 立即返回两个模型。"""

        model = "m0"
        base_url = "https://stub/v1"

        def list_models(self):
            return ["UP-MODEL-A", "UP-MODEL-B"]

        def chat(self, *a, **k):
            raise AssertionError("刷新过程不应调用 chat")

    monkeypatch.setattr(
        dm.LLMClient, "from_provider",
        staticmethod(lambda model=None: StubClient()))
    monkeypatch.setattr(dm, "EFFORT_PATH", tmp_path / "effort.json")
    try:
        app = dm.DesktopApp(model=None, workdir=str(tmp_path))
    except Exception as e:
        pytest.skip(f"桌面环境不可用：{e}")
    try:
        vals: list = []
        for _ in range(100):  # 泵事件等后台线程 + 主线程轮询落地（≤5s）
            app.root.update()
            vals = list(app.model_combo.cget("values"))
            if "UP-MODEL-A" in vals:
                break
            time.sleep(0.05)
        assert "UP-MODEL-A" in vals and "UP-MODEL-B" in vals
        # 上游不含当前选中（m0）时置顶保留，选中项始终在列表内
        assert vals[0] == "m0"
        assert app.model_var.get() in vals
    finally:
        # _on_close：清除 permissions._confirmer 对 app 的模块级引用，
        # 否则 app 活到本测试之外，GC 在后续测试的后台线程回收 Tk
        # Variable 会抛 RuntimeError: main thread is not in main loop
        try:
            app._on_close()
        except Exception:
            pass
        try:
            app.root.destroy()
        except Exception:
            pass
