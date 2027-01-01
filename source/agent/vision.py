"""视觉输入（L2）：识别文本中的图片路径 → 转 base64 图片消息部件。

- CLI 与桌面共用（经 cli.build_chat_messages 接入）
- 支持 png/jpg/jpeg/gif/webp/bmp；单图 ≤15MB；最多 4 张
- 路径无法读取/超限 → 跳过并在文本里附注（不静默丢图）
"""
from __future__ import annotations

import base64
from pathlib import Path

IMAGE_EXTS = {".png": "image/png", ".jpg": "image/jpeg",
              ".jpeg": "image/jpeg", ".gif": "image/gif",
              ".webp": "image/webp", ".bmp": "image/bmp"}
MAX_IMAGE_BYTES = 15 * 1024 * 1024
MAX_IMAGES = 4


def find_image_paths(text: str) -> list:
    """按行扫描图片文件路径（支持引号包裹；绝对/相对当前目录）。"""
    out = []
    for line in (text or "").splitlines():
        tok = line.strip().strip('"').strip("'")
        if not tok or " " in tok:
            continue  # 路径独占一行（含空格路径也在此列）
        p = Path(tok)
        if p.suffix.lower() in IMAGE_EXTS and p.is_file():
            out.append(str(p.resolve()))
        if len(out) >= MAX_IMAGES:
            break
    return out


def build_image_part(path: str) -> dict:
    """单个图片路径 → image_url 部件；失败抛 ValueError（调用方附注）。"""
    p = Path(path)
    if p.suffix.lower() not in IMAGE_EXTS:
        raise ValueError(f"不支持的图片格式：{p.suffix}")
    size = p.stat().st_size
    if size > MAX_IMAGE_BYTES:
        raise ValueError(f"图片过大（{size // 1024 // 1024}MB > 15MB）")
    mime = IMAGE_EXTS[p.suffix.lower()]
    b64 = base64.b64encode(p.read_bytes()).decode("ascii")
    return {"type": "image_url",
            "image_url": {"url": f"data:{mime};base64,{b64}"}}


def attach_images(task: str) -> object:
    """无图 → 原样返回 str；有图 → OpenAI 多模态 content 数组。"""
    paths = find_image_paths(task)
    if not paths:
        return task
    parts = [{"type": "text", "text": task}]
    notes = []
    for path in paths:
        try:
            parts.append(build_image_part(path))
        except (ValueError, OSError) as e:
            notes.append(f"{Path(path).name}: {e}")
    if notes:
        parts[0]["text"] += "\n（图片未附带：" + "；".join(notes) + "）"
    return parts
