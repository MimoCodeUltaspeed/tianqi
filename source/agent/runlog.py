"""结构化运行日志（JSONL）：~/.tianqi/runs/<时间>-<标签>.jsonl。

每行一条事件：{ts, dt, kind, text, meta?}
日志失败永不阻塞主流程（降级为 no-op）。
"""
from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

RUNS_DIR = Path.home() / ".tianqi" / "runs"
TEXT_MAX = 4000
_USAGE_RE = re.compile(
    r"prompt=(\d+) completion=(\d+) total=(\d+)（(API|估算)）")


class RunLogger:
    def __init__(self, root: Path | None = None, tag: str = "run"):
        self.root = Path(root) if root else RUNS_DIR
        self.path: Path | None = None
        self._fh = None
        self._t0 = time.time()
        self.counts: dict = {}
        self.tool_calls: dict = {}
        self.tokens = {"prompt": 0, "completion": 0, "total": 0}
        self.usage_api = 0
        self.usage_est = 0
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.path = self.root / f"{stamp}-{tag}.jsonl"
            self._fh = open(self.path, "a", encoding="utf-8")
        except OSError:
            self.path = None
            self._fh = None

    def event(self, kind, text, **meta) -> None:
        k = str(kind)
        self.counts[k] = self.counts.get(k, 0) + 1
        if k == "usage":
            self._add_usage(str(text))
        elif k == "tool":
            name = str(text).strip()
            self.tool_calls[name] = self.tool_calls.get(name, 0) + 1
        if not self._fh:
            return
        now = time.time()
        rec = {
            "ts": round(now, 3),
            "dt": round(now - self._t0, 3),
            "kind": str(kind),
            "text": str(text)[:TEXT_MAX],
        }
        if meta:
            rec["meta"] = meta
        try:
            self._fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
            self._fh.flush()
        except OSError:
            pass

    def _add_usage(self, text: str) -> None:
        m = _USAGE_RE.search(text)
        if not m:
            return
        self.tokens["prompt"] += int(m.group(1))
        self.tokens["completion"] += int(m.group(2))
        self.tokens["total"] += int(m.group(3))
        if m.group(4) == "API":
            self.usage_api += 1
        else:
            self.usage_est += 1

    def stats_summary(self) -> str:
        """P4 /stats：本次运行的调用/用量/工具统计。"""
        elapsed = time.time() - self._t0
        lines = [f"本次运行 {elapsed:.0f}s，事件 {sum(self.counts.values())} 条"]
        lines.append(f"LLM 调用：{self.counts.get('timing', 0)} 次")
        if self.tokens["total"] or self.usage_api or self.usage_est:
            src = []
            if self.usage_api:
                src.append(f"API实测 {self.usage_api}")
            if self.usage_est:
                src.append(f"估算 {self.usage_est}")
            lines.append(
                f"tokens：prompt={self.tokens['prompt']} "
                f"completion={self.tokens['completion']} "
                f"total={self.tokens['total']}（{'、'.join(src)}）")
        if self.tool_calls:
            top = sorted(self.tool_calls.items(), key=lambda x: -x[1])
            lines.append("工具调用："
                         + "、".join(f"{k}×{v}" for k, v in top))
        if self.path:
            lines.append(f"日志：{self.path}")
        return "\n".join(lines)

    def wrap(self, on_event):
        """生成兼容 on_event(role, text) 的回调：同时写日志与转发。"""
        def _cb(role: str, text: str) -> None:
            self.event(role, text)
            if on_event:
                on_event(role, text)
        return _cb

    def close(self) -> None:
        if self._fh:
            try:
                self._fh.close()
            except OSError:
                pass
            self._fh = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False
