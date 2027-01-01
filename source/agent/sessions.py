"""统一会话存储：~/.tianqi/sessions/（CLI 与桌面共用）。

每个会话一个 JSON 文件：{id, title, created, updated, meta, messages}
原子写（tmp + replace），last.txt 指针记录最近使用的会话。
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import datetime
from pathlib import Path

SESSIONS_DIR = Path.home() / ".tianqi" / "sessions"
MAX_MESSAGES = 500


class SessionStore:
    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else SESSIONS_DIR
        self._last_ts = 0.0  # updated 单调递增（Windows 时钟同刻兜底）

    # ---------- 基本操作 ----------

    def create(self, title: str = "", meta: dict | None = None) -> dict:
        now = time.time()
        session = {
            "id": f"s{int(now * 1000)}-{uuid.uuid4().hex[:6]}",
            "title": title,
            "created": now,
            "updated": now,
            "meta": meta or {},
            "messages": [],
        }
        self.save(session)
        return session

    def save(self, session: dict) -> Path:
        self.root.mkdir(parents=True, exist_ok=True)
        # 消息封顶，防止会话文件无限膨胀
        msgs = session.get("messages") or []
        if len(msgs) > MAX_MESSAGES:
            session["messages"] = msgs[-MAX_MESSAGES:]
        now = time.time()
        if now <= self._last_ts:
            now = self._last_ts + 1e-6
        self._last_ts = now
        session["updated"] = now
        path = self.root / f"{session['id']}.json"
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(session, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(path)  # 原子替换，崩溃不留半截文件
        try:
            (self.root / "last.txt").write_text(session["id"],
                                                encoding="utf-8")
        except OSError:
            pass
        return path

    def load(self, session_id: str) -> dict | None:
        path = self.root / f"{session_id}.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("id") else None

    def load_last(self) -> dict | None:
        try:
            sid = (self.root / "last.txt").read_text(encoding="utf-8").strip()
        except OSError:
            sid = ""
        if sid:
            s = self.load(sid)
            if s:
                return s
        # 指针失效 → 取最近更新的会话
        items = self.list()
        if items:
            return self.load(items[0]["id"])
        return None

    def list(self) -> list:
        """会话摘要，按更新时间倒序。损坏文件跳过。"""
        if not self.root.is_dir():
            return []
        out = []
        for path in self.root.glob("*.json"):
            s = self.load(path.stem)
            if s:
                out.append({
                    "id": s["id"],
                    "title": str(s.get("title") or "")[:40],
                    "updated": s.get("updated") or 0,
                    "count": len(s.get("messages") or []),
                })
        out.sort(key=lambda x: x["updated"], reverse=True)
        return out

    def delete(self, session_id: str) -> bool:
        path = self.root / f"{session_id}.json"
        try:
            path.unlink()
            return True
        except OSError:
            return False

    def append(self, session: dict, role: str, content: str) -> dict:
        session.setdefault("messages", []).append(
            {"role": role, "content": content})
        self.save(session)
        return session


def format_list(items: list) -> str:
    """把 list() 结果渲染成终端可读文本。"""
    if not items:
        return "（暂无会话）"
    lines = []
    for it in items:
        ts = datetime.fromtimestamp(it["updated"]).strftime("%m-%d %H:%M")
        title = it["title"] or "（无标题）"
        lines.append(f"  {it['id']}  {ts}  {it['count']} 条  {title}")
    return "\n".join(lines)
