"""天启自迭代 — 反馈识别、经验教训、提案挂起（分级信任 A）。"""

from __future__ import annotations

import json
import re
from datetime import datetime
from pathlib import Path

FEEDBACK_PATH = Path.home() / ".tianqi" / "feedback.json"
LESSONS_PATH = Path.home() / ".tianqi" / "lessons.json"
PROPOSALS_PATH = Path.home() / ".tianqi" / "proposals.json"

FEEDBACK_CAP = 200
LESSON_CAP = 100
LESSON_MAX_LEN = 120
PROPOSAL_CAP = 20
LESSONS_INJECT = 10
REFLECT_THRESHOLD = 5


def _load(path: Path, default):
    try:
        if not path.is_file():
            return default if isinstance(default, list) else list(default)
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else default
    except (json.JSONDecodeError, OSError, UnicodeDecodeError):
        return default if isinstance(default, list) else list(default)


def _save(path: Path, data: list) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                        encoding="utf-8")
    except OSError:
        pass  # 落盘失败静默降级，功能继续


def load_feedback() -> list:
    return _load(FEEDBACK_PATH, [])


def save_feedback(items: list) -> None:
    _save(FEEDBACK_PATH, items[-FEEDBACK_CAP:])


def load_lessons() -> list:
    return _load(LESSONS_PATH, [])


def save_lessons(items: list) -> None:
    _save(LESSONS_PATH, trim_lessons(items))


def load_proposals() -> list:
    return _load(PROPOSALS_PATH, [])


def save_proposals(items: list) -> None:
    _save(PROPOSALS_PATH, items)


def trim_lessons(lessons: list) -> list:
    out = []
    for item in lessons[-LESSON_CAP:]:
        if isinstance(item, dict):
            text = str(item.get("text", ""))[:LESSON_MAX_LEN]
            if text:
                out.append({"text": text, "ts": item.get("ts", "")})
    return out


def record_feedback(context_user: str, context_assistant: str,
                    correction: str, source: str = "chat") -> dict:
    """追加一条反馈；超长截断、总数封顶（FIFO）。"""
    items = load_feedback()
    entry = {
        "id": f"{int(datetime.now().timestamp() * 1000)}",
        "ts": datetime.now().isoformat(timespec="seconds"),
        "context_user": str(context_user)[:2000],
        "context_assistant": str(context_assistant)[:2000],
        "correction": str(correction)[:2000],
        "source": source,
        "handled": False,
    }
    items.append(entry)
    save_feedback(items)
    return entry


def pending_count() -> int:
    return sum(1 for x in load_feedback() if not x.get("handled"))


_CORRECTION_RE = re.compile(
    r"不对(?!劲)|错了|不是这个|我说的是|应该是|谁让你|让你改|没让你"
    r"|理解错了|答非所问")


def looks_like_correction(text: str) -> bool:
    s = (text or "").strip()
    return len(s) >= 4 and bool(_CORRECTION_RE.search(s))


def maybe_observe(prev_assistant: str, user_text: str,
                  source: str = "chat") -> dict | None:
    """旁路识别：像纠正就记一条，永不抛错、永不阻塞。"""
    try:
        if not prev_assistant or not looks_like_correction(user_text):
            return None
        return record_feedback(user_text, prev_assistant, user_text, source)
    except Exception:
        return None


def with_lessons(base_prompt: str, lessons: list | None = None,
                 query: str | None = None) -> str:
    """提示词构建器：经验教训（最近 10 条）+ 记忆检索 + 技能包注入。

    query：当前任务文本（L5）——给定时记忆按相关度分条注入。
    """
    if lessons is None:
        lessons = load_lessons()
    texts = [str(x.get("text", ""))[:LESSON_MAX_LEN]
             for x in lessons[-LESSONS_INJECT:] if isinstance(x, dict)]
    texts = [t for t in texts if t]
    if texts:
        block = "\n\n【经验教训】\n" + "\n".join(f"- {t}" for t in texts)
        base_prompt = base_prompt + block
    from . import memory as _memory  # 局部导入，避免依赖纠缠
    from . import skills as _skills
    return _skills.inject_skills(
        _memory.inject_memory(base_prompt, query=query))


REFLECT_SYSTEM = (
    "你是天启的自迭代反思器。根据用户反馈清单，提炼经验教训并评估是否需要"
    "修改提示词。只输出严格 JSON，不要 Markdown 代码块："
    '{"lessons": ["教训（≤120字，面向未来任务的具体可执行建议）"],'
    ' "proposals": [{"type": "prompt|version",'
    ' "target": "PLANNER_SYSTEM|EXECUTOR_SYSTEM|SUPERVISOR_SYSTEM|'
    'CHAT_SYSTEM|route_task|version",'
    '"rationale": "为什么改", "new_text": "type=prompt 给完整新文本；'
    'type=version 给建议版本号如 V1.1；其余可空"}],'
    ' "summary": "一句话总结"}'
    "教训要可复用（描述用户偏好/易错点/策略修正），不要复述单次事件。"
    "教训很少时 proposals 给空数组，不要为改而改。"
)


def parse_reflect(raw: str) -> dict | None:
    s = (raw or "").strip()
    if s.startswith("```"):
        s = s.strip("`")
        if s.lower().startswith("json"):
            s = s[4:]
        s = s.strip()
    try:
        data = json.loads(s)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict) or "lessons" not in data:
        return None
    lessons = [str(x)[:LESSON_MAX_LEN] for x in data.get("lessons", [])
               if str(x).strip()][:20]
    proposals = []
    for p in data.get("proposals", [])[:5]:
        if isinstance(p, dict) and p.get("target"):
            proposals.append({
                "type": p.get("type", "prompt"),
                "target": str(p["target"]),
                "rationale": str(p.get("rationale", ""))[:500],
                "new_text": str(p.get("new_text", ""))[:8000],
            })
    return {"lessons": lessons, "proposals": proposals,
            "summary": str(data.get("summary", ""))[:300]}


def reflect(client) -> str | None:
    """攒够 REFLECT_THRESHOLD 条反馈时反思一次；成功返回 summary。"""
    if pending_count() < REFLECT_THRESHOLD:
        return None
    pending = [x for x in load_feedback() if not x.get("handled")]
    existing_targets = [p.get("target", "") for p in load_proposals()]
    user = (
        f"现有教训（{len(load_lessons())} 条）：\n"
        + json.dumps(load_lessons()[-10:], ensure_ascii=False)
        + f"\n已有提案 target：{existing_targets}\n"
        + "未处理反馈：\n"
        + json.dumps(pending[:20], ensure_ascii=False)
    )
    saved_delta = getattr(client, "on_delta", None)
    client.on_delta = None
    try:
        message = client.chat([
            {"role": "system", "content": REFLECT_SYSTEM},
            {"role": "user", "content": user},
        ])
        parsed = parse_reflect(message.get("content") or "")
        if not parsed:
            return None  # 解析失败：反馈保留，下次重试
        save_lessons(load_lessons() + [
            {"text": t, "ts": datetime.now().isoformat(timespec="seconds")}
            for t in parsed["lessons"]])
        proposals = load_proposals()
        if len(proposals) < PROPOSAL_CAP:
            now = datetime.now().isoformat(timespec="seconds")
            for p in parsed["proposals"]:
                if len(proposals) >= PROPOSAL_CAP:
                    break
                proposals.append(
                    {**p, "id": f"p{len(proposals)}-{int(datetime.now().timestamp())}",
                     "status": "pending", "ts": now})
            save_proposals(proposals)
        # 反馈全部消化（教训是主产物；提案满额只是不再追加）
        items = load_feedback()
        for x in items:
            x["handled"] = True
        save_feedback(items)
        return parsed["summary"]
    except Exception:
        return None  # LLMError 等：保留未处理
    finally:
        client.on_delta = saved_delta


# 提案目标 → 提示词覆盖文件名（roles.load_prompt 消费）
_PROMPT_TARGETS = {
    "PLANNER_SYSTEM": "planner",
    "EXECUTOR_SYSTEM": "executor",
    "SUPERVISOR_SYSTEM": "supervisor",
    "CHAT_SYSTEM": "chat",
}


def _set_proposal_status(pid: str, status: str) -> int:
    """审批提案：approved 的 prompt 类提案落地为 prompts/<name>.md 覆盖。"""
    props = load_proposals()
    for pr in props:
        if pr.get("id") != pid:
            continue
        if pr.get("status") != "pending":
            print(f"提案 {pid} 已是 {pr.get('status')}，无需重复处理")
            return 1
        if status == "approved" and pr.get("type") == "prompt":
            target = _PROMPT_TARGETS.get(str(pr.get("target") or ""))
            new_text = str(pr.get("new_text") or "").strip()
            if not target:
                print(f"不支持的提示词目标：{pr.get('target')}")
                return 1
            if not new_text:
                print("提案缺少 new_text，无法落地")
                return 1
            from pathlib import Path as _Path
            from .roles import PROMPTS_DIR
            path = _Path(PROMPTS_DIR) / f"{target}.md"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(new_text, encoding="utf-8")
            print(f"已应用提示词覆盖 → {path}")
        elif status == "approved":
            print(f"type={pr.get('type')} 的提案仅记录（无需落地）")
        pr["status"] = status
        save_proposals(props)
        print(f"提案 {pid} → {status}")
        return 0
    print(f"找不到提案：{pid}")
    return 1


def build_parser():
    import argparse
    p = argparse.ArgumentParser(
        prog="python -m agent.evolve",
        description="天启自迭代：反馈/教训/提案管理")
    p.add_argument("--list", action="store_true", help="状态与待审批提案（默认）")
    p.add_argument("--lessons", action="store_true", help="列出全部教训")
    p.add_argument("--approve", metavar="ID", help="批准提案并落地")
    p.add_argument("--reject", metavar="ID", help="驳回提案")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    if args.lessons:
        items = load_lessons()
        if not items:
            print("（暂无教训）")
            return 0
        for i, x in enumerate(items, 1):
            print(f"{i}. {x.get('text', '')}  [{x.get('ts', '')}]")
        return 0
    if args.approve:
        return _set_proposal_status(args.approve, "approved")
    if args.reject:
        return _set_proposal_status(args.reject, "rejected")
    # 默认：状态 + 待审批列表
    print(status_summary())
    pending = [x for x in load_proposals() if x.get("status") == "pending"]
    for pr in pending:
        print(f"  [{pr.get('id')}] type={pr.get('type')} "
              f"target={pr.get('target')} — {pr.get('rationale', '')[:80]}")
    if not pending:
        print("  （无待审批提案）")
    return 0


def status_summary() -> str:
    fb = load_feedback()
    pending = sum(1 for x in fb if not x.get("handled"))
    waiting = sum(1 for p in load_proposals() if p.get("status") == "pending")
    return (f"反馈 {len(fb)} 条（未处理 {pending}）/ "
            f"教训 {len(load_lessons())} 条 / "
            f"提案 {waiting} 条待审批")
