"""技能包加载与注入：~/.tianqi/skills/<name>/SKILL.md。

SKILL.md 格式（frontmatter 可选）：
---
name: git-workflow
description: 一句话说明
---
正文 = 注入 system prompt 的指令
"""
from __future__ import annotations

from pathlib import Path

SKILLS_DIR = Path.home() / ".tianqi" / "skills"
INJECT_CAP = 4000


def _parse_skill(text: str, fallback_name: str) -> dict | None:
    text = text.lstrip("\ufeff")
    name = fallback_name
    description = ""
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            front, body = parts[1], parts[2]
            for line in front.splitlines():
                if ":" in line:
                    key, _, value = line.partition(":")
                    key = key.strip().lower()
                    if key == "name" and value.strip():
                        name = value.strip()
                    elif key == "description" and value.strip():
                        description = value.strip()
    body = body.strip()
    if not body:
        return None
    return {"name": name, "description": description, "body": body}


def load_skills(root: Path | None = None) -> list:
    """扫描技能目录，返回 [{name, description, body, path}]；损坏项跳过。"""
    base = Path(root) if root else SKILLS_DIR
    if not base.is_dir():
        return []
    out = []
    for entry in sorted(base.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir():
            continue
        f = entry / "SKILL.md"
        if not f.is_file():
            continue
        try:
            parsed = _parse_skill(f.read_text(encoding="utf-8"), entry.name)
        except (OSError, UnicodeDecodeError):
            continue
        if parsed:
            parsed["path"] = str(f)
            out.append(parsed)
    return out


def inject_skills(base_prompt: str, root: Path | None = None,
                  cap: int = INJECT_CAP) -> str:
    """把全部技能包追加到提示词末尾；无技能则原样返回。"""
    skills = load_skills(root)
    if not skills:
        return base_prompt
    parts = []
    for s in skills:
        head = f"## {s['name']}"
        if s["description"]:
            head += f"（{s['description']}）"
        parts.append(head + "\n" + s["body"])
    block = "\n\n【技能包】\n" + "\n\n".join(parts)
    if len(block) > cap:
        block = block[:cap] + "\n…（技能包超长已截断）"
    return base_prompt + block
