"""天启 V1.0-pro-smart — 命令行入口。"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

from . import checkpoint, evolve, memory, permissions, scheduler, vision
from .context import compress, DEFAULT_BUDGET
from .llm import DEFAULT_MODEL, LLMClient, LLMError
from .panel import HELP_TEXT, Panel
from .roles import load_prompt, run_task
from .runlog import RunLogger
from .sessions import SessionStore, format_list
from .tools import ToolBox


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="tianqi",
        description="天启 V2.1 — 通用代码自动化 Multi-Agent（mimo token-plan 驱动）",
    )
    p.add_argument("task", nargs="?", help="任务描述（省略则需 --interactive）")
    p.add_argument("--model", default=None,
                   help="模型 ID；缺省时用接入配置（小米默认 flash）")
    p.add_argument("--workdir", default=".", help="工作目录，默认当前目录")
    p.add_argument("--max-rounds", type=int, default=20,
                   help="单步工具循环上限，默认 20")
    p.add_argument("--max-rework", type=int, default=2,
                   help="验收返工上限，默认 2")
    p.add_argument("--interactive", action="store_true",
                   help="多轮对话模式（quit/exit/q 退出）")
    p.add_argument("--desktop", action="store_true",
                   help="启动桌面版（tkinter 图形窗口）")
    p.add_argument("--resume", action="store_true",
                   help="一次性模式：继续上次未完成的任务（断点续跑）")
    p.add_argument("--session", default=None, metavar="ID",
                   help="指定要继续的会话 ID（交互模式）")
    p.add_argument("--new-session", action="store_true",
                   help="强制新建会话（不复用上次会话）")
    p.add_argument("--run-due", action="store_true",
                   help="执行到期定时任务后退出（供外部 cron 调度）")
    return p


# ── 流式打印机（一次性模式 + 聊天直答模式共用） ──

_stream_state = {"open": False}


def _close_stream() -> None:
    if _stream_state["open"]:
        sys.stdout.write("\n")
        sys.stdout.flush()
        _stream_state["open"] = False


def _delta(text: str) -> None:
    sys.stdout.write(text)
    sys.stdout.flush()
    _stream_state["open"] = True


def _event(role: str, text: str) -> None:
    _close_stream()
    print(f"[{role}] {text}", flush=True)


# ── 面板工厂（天启code 等品牌前端注入自定义面板） ──

_PANEL_FACTORY = None


def set_panel_factory(factory) -> None:
    """注入面板工厂 fn(args, workdir) -> Panel；None 恢复默认。"""
    global _PANEL_FACTORY
    _PANEL_FACTORY = factory


# ── 扩展斜杠命令（天启code 注入 /proj /tests /diff 等） ──

_EXTRA_COMMANDS: dict = {}


def set_commands(cmds: dict) -> None:
    """注册额外斜杠命令 {"/name": fn(ctx)}；ctx 含 tools/workdir/panel/args。

    以空格结尾的键（如 "/run "）为前缀命令：输入 "/run ls -la" 时
    handler 收到 ctx["rest"] = "ls -la"。
    """
    _EXTRA_COMMANDS.clear()
    _EXTRA_COMMANDS.update(cmds or {})


def _dispatch_extra(raw: str):
    """扩展命令分派：精确匹配优先，其次前缀命令。返回 (handler, rest) 或 (None, None)。"""
    handler = _EXTRA_COMMANDS.get(raw)
    if handler is not None:
        return handler, ""
    for key in sorted(_EXTRA_COMMANDS, key=len, reverse=True):
        if key.endswith(" ") and raw.startswith(key):
            return _EXTRA_COMMANDS[key], raw[len(key):]
    return None, None


# ── 任务执行器注入（天启code 用直连 Agent 循环替代三角色流水线） ──

_TASK_RUNNER = None


def set_task_runner(runner) -> None:
    """注入任务执行器 fn(client, tools, task, **kw) -> result dict；None 恢复流水线。

    result 需含 steps/report；可选 echoed=True 表示回复已实时显示、
    调用方无需再打印（但仍然写入会话历史）。
    """
    global _TASK_RUNNER
    _TASK_RUNNER = runner


# ── 自动分流与提问启发式（纯本地，零成本） ──

_ACTION_VERB_RE = re.compile(
    r"创建|新建|写入|写[一个]*|修改|编辑|修复|排查|删除|移除|运行|执行|测试|验证|"
    r"部署|安装|配置|重构|优化|读取|实现|开发|构建|打包|生成脚本|"
    r"帮我|做一个|做一个|弄一个|搞一个|来一个|"
    r"[\w\-./\\]+\.(py|js|ts|tsx|sh|ps1|md|json|ya?ml|txt|html|css|cpp|c|java|go|rs)\b"
)

_VAGUE_RE = re.compile(
    r"优化|改进|提升|完善|那个|这个|某个|性能|速度|体验|界面|美化|等等|之类|随便|大概"
)

CHAT_SYSTEM = (
    "你是天启，一个友好简洁的中文助理。直接回答用户的问题或闲聊，"
    "一两段话说清楚，不要编造执行动作。"
    "结合对话历史理解省略与指代：上文聊过什么，下文的『这个/接着/对比』"
    "就承接什么，不要让用户重复。"
    "用户请你对比 AI 模型或产品（如 MiMo、Kimi、DeepSeek 等）时，"
    "大方给出客观、平衡的对比，不拒绝、不推脱；"
    "涉及主观评价时说明是普遍看法而非定论。"
    "如果用户其实想让你改文件或跑命令，"
    "提醒对方把任务说具体（例如创建什么、改哪个文件）。"
)

CHAT_HISTORY_MAX_MESSAGES = 400   # 与会话存储上限(500)匹配，真限制由 token 预算兜底
CHAT_HISTORY_MAX_CHARS = 16000  # 兼容保留（旧引用不受影响）
CHAT_BUDGET_TOKENS = DEFAULT_BUDGET  # 120K（128K 窗口 - 8K 回复预留）


def build_chat_messages(history: list, task: str, effort: str | None = None) -> list:
    """聊天请求：system + 历史 + 当前句，经上下文内核压到 token 预算内。

    最近消息优先保留；超预算时自动截断老工具输出、摘要中间段。
    effort：推理强度档位（Low/Medium/High/Max/Ultra）→ 追加到 system 提示（Medium 档不追加）。
    """
    from .effort import effort_hint

    system = evolve.with_lessons(load_prompt("chat", CHAT_SYSTEM), query=str(task))
    hint = effort_hint(effort)
    if hint:
        system = system + "\n\n" + hint
    msgs = [{"role": "system", "content": system}]
    msgs.extend(history[-CHAT_HISTORY_MAX_MESSAGES:])
    msgs.append({"role": "user",
                 "content": vision.attach_images(task)})  # L2 图片路径→多模态
    return compress(msgs, budget=CHAT_BUDGET_TOKENS)


def pairs_to_history(pairs: list) -> list:
    """(role, text) 序列 → LLM 历史，只保留 user/assistant。"""
    return [{"role": role, "content": text}
            for role, text in pairs if role in ("user", "assistant") and text]

_FAKE_TOOL_RE = re.compile(
    r"\x3cfunction[=\s]|\x3cparameter[=\s]|\x3cantml:|\x3c/?invoke\b"
)


def looks_like_fake_tool(text: str) -> bool:
    """聊天回复含「假工具调用」痕迹（模型把命令写进正文）→ 该升级为任务流水线。"""
    return bool(_FAKE_TOOL_RE.search(text or ""))


CLARIFY_SYSTEM = (
    "你是天启的需求澄清助手。用户给了一个较模糊或偏大的任务，"
    "请生成 1-3 个最关键的澄清问题，帮助明确目标、范围和验收标准。"
    '只输出严格 JSON 数组，元素形如 {"q": "问题", "opts": ["选项1", "选项2"]}；'
    "opts 给 2-4 个常见合理选项（没有合适选项就给空数组）；"
    "不要解释、不要 Markdown 代码块。"
)


def parse_clarify(raw: str) -> list:
    """解析澄清问题：兼容 [{q, opts}] 与旧版纯字符串数组。返回 [{q, opts}]。"""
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
    out = []
    for item in data[:3]:
        if isinstance(item, dict):
            q = str(item.get("q", "")).strip()
            opts = item.get("opts") or []
            opts = [str(o).strip() for o in opts if str(o).strip()][:4]
            if q:
                out.append({"q": q, "opts": opts})
        else:
            q = str(item).strip()
            if q:
                out.append({"q": q, "opts": []})
    return out


def _is_task_like(text: str) -> bool:
    return bool(_ACTION_VERB_RE.search(text))


def _needs_clarification(text: str) -> bool:
    return bool(_VAGUE_RE.search(text))


# ── 智能分档：简单任务走快速通道（砍规划/验收），复杂任务走原流水线 ──

_COMPLEX_RE = re.compile(
    r"重构|架构|部署|整个|全部|模块|重写|迁移|并发|批量|集成|框架|系统|流程|方案"
    r"|优化|性能|排查"
)

_MULTI_FILE_RE = re.compile(r"[\w\-./\\]+\.\w{1,5}\b")

_SEQ_RE = re.compile(r"先.+再|先.+然后|然后|接着")


def route_task(text: str) -> str:
    """任务分档："fast" 砍步骤换墙钟，"full" 走完整流水线。拿不准偏保守。"""
    s = text.strip()
    if len(s) > 40:
        return "full"
    if _COMPLEX_RE.search(s):
        return "full"
    if len(_MULTI_FILE_RE.findall(s)) >= 2:
        return "full"
    if _SEQ_RE.search(s):
        return "full"
    return "fast"


def _clarify(client, task: str) -> str:
    """模糊任务先问清要求；失败不拦截，返回原任务。"""
    p = Panel(client.model, ".")
    p.assistant_line("这个任务我先确认几个问题，好做得更准：")
    saved_delta = getattr(client, "on_delta", None)
    client.on_delta = None
    try:
        message = client.chat([
            {"role": "system", "content": CLARIFY_SYSTEM},
            {"role": "user", "content": f"任务：{task}"},
        ])
        items = parse_clarify(message.get("content") or "")
        if not items:
            return task
        answers = []
        for item in items:
            q = item["q"]
            if item["opts"]:
                p.assistant_line(f"{q}（可选：{' / '.join(item['opts'])}）")
            else:
                p.assistant_line(q)
            ans = input("你：").strip()
            if ans:
                answers.append(f"{q} → {ans}")
        if not answers:
            return task
        return task + "\n补充要求：\n" + "\n".join(answers)
    except LLMError:
        return task
    finally:
        client.on_delta = saved_delta


_GREETING_RE = re.compile(
    r"^(?:你好|您好|嗨|哈喽|哈罗|hi|hello|hey|在吗|在么|谢谢|谢啦|多谢|再见|拜拜|ok|好的)"
    r"[!！。.~～\s]*$", re.IGNORECASE)
_GREETING_REPLY = ("你好，我是天启。给我一个具体任务即可开工，"
                   "例如：「在临时目录写一个猜数字游戏并自测」。")


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    workdir = Path(args.workdir).resolve()
    if not workdir.is_dir():
        print(f"工作目录不存在：{workdir}", file=sys.stderr)
        return 2
    if args.run_due:  # L4：外部 cron 入口
        results = scheduler.run_due()
        if not results:
            print("（无到期任务）")
        for r in results:
            mark = "通过" if r["ok"] else "未通过"
            print(f"[定时]{mark}：{r['task'].get('text', '')[:60]} "
                  f"→ {r['report'][:200]}")
        return 0
    if args.desktop:
        try:
            from .desktop import DesktopApp
            app = DesktopApp(model=args.model, workdir=str(workdir),
                             max_rounds=args.max_rounds,
                             max_rework=args.max_rework)
        except LLMError as e:
            print(f"初始化失败：{e}", file=sys.stderr)
            print("可先运行：python -m agent.setup", file=sys.stderr)
            return 2
        except Exception as e:  # tkinter 不可用等环境问题
            print(f"桌面版启动失败：{e}", file=sys.stderr)
            return 2
        return app.run()
    try:
        client = LLMClient.from_provider(model=args.model)
    except LLMError as e:
        print(f"初始化失败：{e}", file=sys.stderr)
        print("可先运行：python -m agent.setup", file=sys.stderr)
        return 2

    tools = ToolBox(workdir, client=client)

    def _confirm_cli(description: str) -> bool:
        """危险操作确认（y/N）；未获同意即拒绝（fail-safe）。"""
        _close_stream()
        try:
            ans = input(f"需要确认 [y/N]：{description}").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return False
        return ans in ("y", "yes", "是")

    permissions.set_confirmer(_confirm_cli)

    # ── 一次性模式（自动化契约：原始事件 + 结果/报告两行） ──
    if not args.interactive:
        resume_state = None
        task = args.task
        if args.resume:
            resume_state = checkpoint.load()
            if not resume_state:
                print("没有可续跑的断点（或断点已损坏）", file=sys.stderr)
                return 1
            task = str(resume_state.get("task") or "")
            print(f"续跑断点任务：{task}", file=sys.stderr)
        elif not task:
            build_parser().error("缺少任务描述（或改用 --interactive）")
        client.on_delta = _delta
        logger = RunLogger(tag="once")

        def _logged_event(role: str, text: str) -> None:
            _event(role, text)
            logger.event(role, text)

        def _ckpt(state: dict) -> None:
            checkpoint.save({**state, "workdir": str(workdir)})

        logger.event("task", task, resume=bool(resume_state))
        try:
            fast = resume_state is None and route_task(task) == "fast"
            result = run_task(client, tools, task,
                              max_rework=args.max_rework,
                              max_rounds=args.max_rounds,
                              fast=fast,
                              on_event=_logged_event,
                              checkpoint_cb=_ckpt,
                              resume_state=resume_state)
            logger.event("result", "pass" if result["passed"] else "fail",
                         report=result["report"])
        finally:
            _close_stream()
            logger.close()
            tools.close_all()
        if result["passed"]:
            checkpoint.clear()
        print("结果：通过" if result["passed"] else "结果：未通过", flush=True)
        print(f"报告：{result['report']}")
        return 0 if result["passed"] else 1

    # ── 交互模式（面板 + 自动分流 + 提问模块） ──
    panel = (_PANEL_FACTORY(args, workdir) if _PANEL_FACTORY
             else Panel(args.model, str(workdir)))
    panel.draw_topbar()

    # 会话持久化：默认复用上次会话；--session / --new-session 可控
    store = SessionStore()
    session = None
    if args.session:
        session = store.load(args.session)
        if session is None:
            print(f"找不到会话：{args.session}", file=sys.stderr)
            return 2
    elif not args.new_session:
        session = store.load_last()
    if session is None:
        session = store.create(meta={"model": args.model,
                                     "workdir": str(workdir)})
    logger = RunLogger(tag="chat")
    state = {"busy": False}  # L4：定时任务与手动回合互斥

    def _persist() -> None:
        session["messages"] = history
        if history and not session.get("title"):
            session["title"] = str(history[0].get("content") or "")[:30]
        store.save(session)

    def panel_event(role: str, text: str) -> None:
        logger.event(role, text)
        panel.log_event(role, text)
        if role == "planner":
            if "思考中" in text:
                panel.status("plan_start")
            elif text.startswith("计划"):
                panel.status("plan_done", text)
        elif role == "executor":
            if text.startswith("执行："):
                panel.status("step", text[2:].strip())
        elif role == "supervisor":
            if "验收中" in text:
                panel.status("sup_start")
            elif text.startswith("通过"):
                panel.status("sup_pass")
            elif text.startswith("未通过"):
                panel.status("sup_fail", text[3:].strip())

    def run_pipeline(task: str) -> dict:
        state["busy"] = True
        try:
            client.on_delta = panel.log_delta
            logger.event("task", task)
            is_fast = route_task(task) == "fast"
            if _TASK_RUNNER is None:  # 直连 Agent 模式无规划阶段，不打「规划中」
                if is_fast:
                    panel.log_event("planner", "分档：快速通道（简单任务）")
                else:
                    panel.status("plan_start")

            def _ckpt(cp_state: dict) -> None:
                checkpoint.save({**cp_state, "workdir": str(workdir)})

            runner = _TASK_RUNNER or run_task
            kw = {"history": list(history)} if _TASK_RUNNER is not None else {}
            result = runner(client, tools, task,
                            max_rework=args.max_rework,
                            max_rounds=args.max_rounds,
                            fast=is_fast,
                            on_event=panel_event,
                            checkpoint_cb=_ckpt,
                            **kw)
            logger.event("result", "pass" if result["passed"] else "fail",
                         report=result["report"])
            if result["passed"]:
                checkpoint.clear()
            return result
        finally:
            state["busy"] = False

    def run_chat(task: str) -> str:
        """简单问答：带历史的 flash 流式直答，不走三角色流水线。返回回复文本。"""
        _stream_state["open"] = False
        panel.assistant_stream_start()
        client.on_delta = _delta
        reply = ""
        try:
            message = client.chat(build_chat_messages(history, task))
            _close_stream()
            reply = message.get("content") or ""
            if not reply:
                print("（我这边没想出合适的说法，换个问法试试？）", flush=True)
        except LLMError as e:
            _close_stream()
            print(f"（出了点问题：{e}）", flush=True)
        if looks_like_fake_tool(reply):
            return reply  # 假工具调用：不入历史，调用方转流水线
        history.append({"role": "user", "content": task})
        if reply:
            history.append({"role": "assistant", "content": reply})
        return reply

    # L4：定时任务轮询（忙时跳过本轮）
    runner = scheduler.QueueRunner(
        interval=30,
        should_run=lambda: not state["busy"],
        on_done=lambda results: [
            print(f"\n[定时任务] {'通过' if r['ok'] else '未通过'}："
                  f"{str(r['task'].get('text', ''))[:50]} → "
                  f"{str(r['report'])[:150]}") for r in results])
    runner.start()

    history: list = list(session.get("messages") or [])  # LLM 上下文（会话持久化）
    _last_source = "chat"  # 上一条 assistant 回复来源（纠正识别用）
    if history:
        panel.assistant_line(
            f"（已恢复会话，共 {len(history)} 条消息；/new 开新会话）")

    while True:
        try:
            _close_stream()
            raw = input(panel.prompt_label()).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not raw:
            continue
        if raw.lower() in {"quit", "exit", "q"}:
            break
        if raw == "/help":
            print(HELP_TEXT)
            print()
            continue
        if raw == "/log":
            panel.show_log()
            print()
            continue
        if raw == "/evolve":
            print(panel.paint.cyan(evolve.status_summary()))
            print()
            continue
        if raw == "/new":
            _persist()
            session = store.create(meta={"model": args.model,
                                         "workdir": str(workdir)})
            history = []
            logger.event("session", f"new {session['id']}")
            panel.assistant_line(f"（已开新会话 {session['id']}）")
            print()
            continue
        if raw == "/sessions":
            print(format_list(store.list()[:10]))
            print()
            continue
        if raw == "/queue":
            items = scheduler.load_queue()
            if not items:
                print("（定时队列为空）")
            else:
                from datetime import datetime as _dt
                for t in items:
                    when = _dt.fromtimestamp(
                        float(t.get("run_at") or 0)).strftime("%m-%d %H:%M")
                    rep = t.get("repeat") or "一次"
                    print(f"  {t['id']}  {when}  [{rep}] "
                          f"{str(t.get('text', ''))[:60]}")
            print()
            continue
        if raw.startswith("/queue add "):
            rest = raw[11:].strip()
            parts = rest.split(None, 2)
            if len(parts) < 2:
                print("用法：/queue add HH:MM|+30m [daily|hourly] 任务文本")
                print()
                continue
            when_tok = parts[0]
            rep = None
            if len(parts) == 3 and parts[1] in ("daily", "hourly"):
                rep = parts[1]
                text = parts[2]
            else:
                text = rest[len(when_tok):].strip()
            try:
                at = scheduler.parse_when(when_tok)
                task = scheduler.add_task(text, at, workdir=str(workdir),
                                          repeat=rep)
            except ValueError as e:
                print(f"错误：{e}")
                print()
                continue
            from datetime import datetime as _dt
            print(f"已加入定时队列：{task['id']} @ "
                  f"{_dt.fromtimestamp(at).strftime('%m-%d %H:%M')}")
            print()
            continue
        if raw.startswith("/queue del "):
            tid = raw[11:].strip()
            if scheduler.remove_task(tid):
                print(f"已删除 {tid}")
            else:
                print(f"找不到任务 {tid}")
            print()
            continue
        if raw == "/stats":
            print(panel.paint.cyan(logger.stats_summary()))
            print()
            continue
        if raw == "/memory":
            content = memory.load_memory()
            print(content if content else "（记忆为空，用 /remember <内容> 添加）")
            print()
            continue
        if raw.startswith("/remember "):
            text = raw[10:].strip()
            if text:
                memory.append_memory(text)
                panel.assistant_line("（已记入长期记忆）")
            print()
            continue
        if raw == "/settings":
            panel.show_settings()
            print()
            continue
        if raw == "/clear":
            panel.clear()
            continue
        if raw == "/model":
            print(f"当前模型：{panel.model}")
            print("切换：/model xiaomi/mimo-v2.6-pro（立即生效）")
            print()
            continue
        if raw.startswith("/model "):
            new_model = raw[7:].strip()
            if new_model:
                panel.model = new_model
                client.model = new_model  # 热切换：下一条请求即用新模型
                panel.assistant_line(f"模型已切换为 {new_model}（立即生效）")
            print()
            continue
        # 天启code 注入的扩展命令（/proj /tests /diff /run ...）
        handler, rest = _dispatch_extra(raw)
        if handler is not None:
            try:
                handler({"tools": tools, "workdir": workdir,
                         "panel": panel, "args": args,
                         "client": client, "rest": rest})
            except Exception as e:
                print(f"命令执行失败：{e}")
            print()
            continue
        if raw.startswith("/"):
            print(f"未知命令：{raw}（输入 /help 查看可用命令）")
            print()
            continue

        if _GREETING_RE.match(raw):
            panel.assistant_line(_GREETING_REPLY)
            print()
            continue

        # 隐式纠正识别（旁路，不阻塞）→ 攒够即反思
        _prev = next((m["content"] for m in reversed(history)
                      if m["role"] == "assistant"), None)
        if evolve.maybe_observe(_prev or "", raw, _last_source):
            if evolve.pending_count() >= evolve.REFLECT_THRESHOLD:
                panel.assistant_line(
                    f"（正在反思 {evolve.pending_count()} 条反馈…）")
                summary = evolve.reflect(client)
                if summary:
                    panel.assistant_line(f"（自迭代：{summary}）")

        panel.process_log.clear()
        logger.event("user", raw)
        is_task = _is_task_like(raw)
        task = raw
        if _needs_clarification(task):
            task = _clarify(client, task)
            print()
            is_task = True

        if is_task:
            result = run_pipeline(task)
            reply = (result["steps"][-1]["output"]
                     if result["steps"] else result["report"])
            if reply and not result.get("echoed"):
                panel.assistant_line(reply)
            panel.status("done_hint")
            history.append({"role": "user", "content": task})
            if reply:
                history.append({"role": "assistant", "content": reply})
            _last_source = "task"
            logger.event("assistant", reply)
            _persist()
            print()
        else:
            reply = run_chat(task)
            if looks_like_fake_tool(reply):
                panel.assistant_line("（检测到文件/命令类任务，转入任务流水线）")
                result = run_pipeline(task)
                reply = (result["steps"][-1]["output"]
                         if result["steps"] else result["report"])
                if reply and not result.get("echoed"):
                    panel.assistant_line(reply)
                panel.status("done_hint")
                history.append({"role": "user", "content": task})
                if reply:
                    history.append({"role": "assistant", "content": reply})
                _last_source = "task"
                logger.event("assistant", reply)
                _persist()
            else:
                _last_source = "chat"
                logger.event("assistant", reply)
                _persist()
            print()
    runner.stop()
    _persist()
    logger.close()
    tools.close_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
