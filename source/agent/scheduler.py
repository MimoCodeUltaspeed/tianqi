"""长程自治（L4）：任务队列 + 定时执行。

- 队列：~/.tianqi/queue.json（add / list / remove / run-due）
- 时间：HH:MM（今天，已过则明天）或 +Nm / +Nh 相对偏移
- 重复：repeat = None | "daily" | "hourly"（到点执行后自动重排）
- 执行：run_due() 消费到期任务；默认执行器走 fast 通道（LLM+工具+runlog）
- 轮询：QueueRunner 后台线程（CLI/桌面启动；外部 cron 可用 --run-due）
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path

QUEUE_PATH = Path.home() / ".tianqi" / "queue.json"


def load_queue(path: Path | None = None) -> list:
    p = Path(path) if path else QUEUE_PATH
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeDecodeError):
        return []
    return data if isinstance(data, list) else []


def save_queue(items: list, path: Path | None = None) -> None:
    p = Path(path) if path else QUEUE_PATH
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=1),
                   encoding="utf-8")
    tmp.replace(p)


def parse_when(text: str, now: datetime | None = None) -> float:
    """解析时间 → unix 秒。支持 HH:MM（今天，已过则明天）与 +Nm/+Nh。"""
    now = now or datetime.now()
    s = str(text or "").strip()
    if s.startswith("+"):
        unit = s[-1:].lower()
        try:
            val = float(s[1:-1])
        except ValueError:
            raise ValueError(f"无法解析时间：{text}")
        if unit == "m":
            delta = timedelta(minutes=val)
        elif unit == "h":
            delta = timedelta(hours=val)
        else:
            raise ValueError(f"未知时间单位：{unit}（支持 m/h）")
        return (now + delta).timestamp()
    try:
        hh, mm = s.split(":")
        target = now.replace(hour=int(hh), minute=int(mm), second=0,
                             microsecond=0)
        if target.timestamp() <= now.timestamp():
            target += timedelta(days=1)  # 已过 → 明天
        return target.timestamp()
    except Exception:
        raise ValueError(f"无法解析时间：{text}（用 HH:MM 或 +30m/+2h）")


def add_task(text: str, run_at: float, workdir: str | None = None,
             repeat: str | None = None, path: Path | None = None) -> dict:
    text = str(text or "").strip()
    if not text:
        raise ValueError("任务内容为空")
    if repeat not in (None, "daily", "hourly"):
        raise ValueError(f"未知重复模式：{repeat}")
    items = load_queue(path)
    task = {
        "id": f"q{int(time.time() * 1000)}-{uuid.uuid4().hex[:4]}",
        "text": text,
        "run_at": float(run_at),
        "workdir": str(workdir or "."),
        "repeat": repeat,
        "created": time.time(),
        "last_run": None,
        "last_status": None,
    }
    items.append(task)
    save_queue(items, path)
    return task


def remove_task(tid: str, path: Path | None = None) -> bool:
    items = load_queue(path)
    keep = [t for t in items if t.get("id") != tid]
    if len(keep) == len(items):
        return False
    save_queue(keep, path)
    return True


def due_tasks(now: float | None = None, path: Path | None = None) -> list:
    now = time.time() if now is None else now
    return [t for t in load_queue(path)
            if float(t.get("run_at") or 0) <= now]


def mark_done(task: dict, now: float | None = None,
              path: Path | None = None) -> None:
    """执行后落账：repeat 任务重排下次时间，一次性任务移除。"""
    now = time.time() if now is None else now
    items = load_queue(path)
    out = []
    for t in items:
        if t.get("id") != task.get("id"):
            out.append(t)
            continue
        t["last_run"] = now
        t["last_status"] = "done"
        rep = t.get("repeat")
        if rep == "daily":
            t["run_at"] = now + 86400
            out.append(t)
        elif rep == "hourly":
            t["run_at"] = now + 3600
            out.append(t)
        # 一次性 → 不回写（移除）
    save_queue(out, path)


def default_executor(task: dict) -> dict:
    """默认执行器：fast 通道跑一次任务（LLM + 工具 + runlog 留档）。"""
    from .llm import LLMClient
    from .roles import run_task
    from .runlog import RunLogger
    from .tools import ToolBox

    workdir = Path(task.get("workdir") or ".").resolve()
    if not workdir.is_dir():
        return {"ok": False, "report": f"工作目录不存在：{workdir}"}
    client = LLMClient.from_provider()
    tools = ToolBox(workdir)
    logger = RunLogger(tag="sched")
    try:
        result = run_task(client, tools, str(task.get("text") or ""),
                          fast=True, on_event=logger.wrap(None))
        logger.event("result", "pass" if result["passed"] else "fail",
                     report=result["report"],
                     task_id=str(task.get("id") or ""))
        return {"ok": bool(result["passed"]),
                "report": str(result.get("report") or "")}
    finally:
        logger.close()
        tools.close_all()


def run_due(executor=None, path: Path | None = None,
            now: float | None = None) -> list:
    """执行全部到期任务，返回 [{task, ok, report}]。"""
    executor = executor or default_executor
    done = []
    for task in due_tasks(now=now, path=path):
        try:
            result = executor(task)
            ok = bool(result.get("ok")) if isinstance(result, dict) else bool(
                result)
            report = str(result.get("report") if isinstance(result, dict)
                         else result)
        except Exception as e:  # 单任务失败不阻塞队列
            ok, report = False, f"执行异常：{e}"
        mark_done(task, path=path)
        done.append({"task": task, "ok": ok, "report": report})
    return done


class QueueRunner:
    """后台轮询线程：每 interval 秒检查到期任务并执行。

    should_run：可选回调（如桌面 busy 时返回 False，本轮跳过）。
    on_done：完成回调 fn(list[结果])（CLI 打印 / 桌面投递 q）。
    """

    def __init__(self, interval: float = 30, executor=None,
                 should_run=None, on_done=None, path: Path | None = None):
        self.interval = interval
        self.executor = executor
        self.should_run = should_run
        self.on_done = on_done
        self.path = path
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop,
                                        name="tq-queue", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.should_run is None or self.should_run():
                    results = run_due(executor=self.executor, path=self.path)
                    if results and self.on_done:
                        self.on_done(results)
            except Exception:
                pass  # 轮询永不崩溃
            self._stop.wait(self.interval)
