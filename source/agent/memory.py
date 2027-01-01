"""长期记忆：~/.tianqi/memory.md —— 跨会话持久记忆，注入所有提示词。

- /remember <内容> 追加带时间戳的条目
- inject_memory 在 with_lessons 链路里自动注入（经验教训 → 长期记忆 → 技能包）
"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path

MEMORY_PATH = Path.home() / ".tianqi" / "memory.md"
INJECT_CAP = 3000


def load_memory(path: Path | None = None) -> str:
    p = Path(path) if path else MEMORY_PATH
    try:
        return p.read_text(encoding="utf-8").strip()
    except (FileNotFoundError, OSError, UnicodeDecodeError):
        return ""


def append_memory(line: str, path: Path | None = None) -> None:
    text = str(line or "").strip()
    if not text:
        return
    p = Path(path) if path else MEMORY_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    with open(p, "a", encoding="utf-8") as f:
        f.write(f"- [{stamp}] {text}\n")


def split_entries(text: str) -> list:
    """记忆分条：以 "- " 列表项为界；无列表项则按空行分段。"""
    text = (text or "").strip()
    if not text:
        return []
    if "\n- " in text or text.startswith("- "):
        entries = []
        cur = []
        for line in text.splitlines():
            if line.startswith("- ") and cur:
                entries.append("\n".join(cur).strip())
                cur = [line]
            else:
                cur.append(line)
        if cur:
            entries.append("\n".join(cur).strip())
        return [e for e in entries if e]
    parts = [p.strip() for p in text.split("\n\n")]
    return [p for p in parts if p]


def _bigrams(s: str) -> set:
    s = s.lower()
    if len(s) < 2:
        return {s} if s else set()
    return {s[i:i + 2] for i in range(len(s) - 1)}


def score_entry(query: str, entry: str) -> float:
    """查询×条目 的字符二元组覆盖率（中文友好，纯标准库）。"""
    q = _bigrams(query or "")
    if not q:
        return 0.0
    e = _bigrams(entry)
    return len(q & e) / len(q)


def retrieve(query: str, entries: list, k: int = 5) -> list:
    """按相关度取 top-k；全不相关 → 回退最近 2 条（新近性兜底）。"""
    scored = [(score_entry(query, e), i, e) for i, e in enumerate(entries)]
    hits = [(s, i, e) for s, i, e in scored if s > 0]
    if not hits:
        return entries[-2:]
    hits.sort(key=lambda x: (-x[0], -x[1]))
    return [e for _s, _i, e in hits[:k]]


def inject_memory(base_prompt: str, path: Path | None = None,
                  cap: int = INJECT_CAP, query: str | None = None) -> str:
    """把长期记忆追加到提示词尾部；无记忆则原样返回。

    - query 给定 → 分条检索 top-k 相关条目（L5 语义注入）
    - query 为空 → 保留原行为：截断后全量注入（最近部分优先）
    """
    text = load_memory(path)
    if not text:
        return base_prompt
    if query:
        entries = split_entries(text)
        selected = retrieve(str(query), entries)
        block = "\n".join(selected)
        if len(block) > cap:
            block = block[:cap] + "\n…（截断）"
        if not block.strip():
            return base_prompt
        return base_prompt + "\n\n【长期记忆·相关】\n" + block
    if len(text) > cap:
        text = "…（前文省略）\n" + text[-cap:]  # 超长只保留最近部分
    return base_prompt + "\n\n【长期记忆】\n" + text
