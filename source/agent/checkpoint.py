"""任务断点：规划/步骤完成时落盘，支持 --resume 续跑。

状态结构：
  {task, workdir, round, feedback, steps, results, saved_at}
  - round: 当前轮次（0 起）
  - steps: 本轮已生成的计划
  - results: 已执行完的步骤 [{step, ok, output}]
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

CHECKPOINT_PATH = Path.home() / ".tianqi" / "checkpoint.json"


def save(state: dict, path: Path | None = None) -> None:
    p = Path(path) if path else CHECKPOINT_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = dict(state)
    payload["saved_at"] = datetime.now().isoformat(timespec="seconds")
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(p)


def load(path: Path | None = None) -> dict | None:
    p = Path(path) if path else CHECKPOINT_PATH
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
        return None
    return data if isinstance(data, dict) and data.get("steps") is not None else None


def clear(path: Path | None = None) -> None:
    p = Path(path) if path else CHECKPOINT_PATH
    try:
        p.unlink(missing_ok=True)
    except OSError:
        pass
