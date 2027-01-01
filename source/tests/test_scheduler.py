"""scheduler 长程自治测试（L4）。"""
from __future__ import annotations

import threading
import time
from datetime import datetime

import pytest

from agent.scheduler import (QueueRunner, add_task, due_tasks, load_queue,
                             mark_done, parse_when, remove_task, run_due,
                             save_queue)


def test_parse_when_relative():
    now = datetime(2026, 1, 1, 12, 0, 0)
    assert parse_when("+30m", now) == now.timestamp() + 1800
    assert parse_when("+2h", now) == now.timestamp() + 7200


def test_parse_when_clock():
    now = datetime(2026, 1, 1, 12, 0, 0)
    # 未来时刻 → 今天
    assert parse_when("13:30", now) == datetime(2026, 1, 1, 13, 30).timestamp()
    # 已过时刻 → 明天
    assert parse_when("08:00", now) == datetime(2026, 1, 2, 8, 0).timestamp()


def test_parse_when_invalid():
    with pytest.raises(ValueError):
        parse_when("乱写")
    with pytest.raises(ValueError):
        parse_when("+5x")


def test_add_list_remove_roundtrip(tmp_path):
    p = tmp_path / "queue.json"
    t = add_task("跑测试", time.time() + 60, workdir=str(tmp_path),
                 repeat="daily", path=p)
    items = load_queue(p)
    assert len(items) == 1
    assert items[0]["text"] == "跑测试"
    assert items[0]["repeat"] == "daily"
    assert items[0]["workdir"] == str(tmp_path)
    assert remove_task(t["id"], path=p) is True
    assert load_queue(p) == []
    assert remove_task("nope", path=p) is False


def test_add_validation(tmp_path):
    p = tmp_path / "queue.json"
    with pytest.raises(ValueError, match="为空"):
        add_task("  ", time.time(), path=p)
    with pytest.raises(ValueError, match="重复"):
        add_task("x", time.time(), repeat="weekly", path=p)


def test_due_filtering(tmp_path):
    p = tmp_path / "queue.json"
    now = time.time()
    add_task("到期", now - 10, path=p)
    add_task("未到", now + 3600, path=p)
    due = due_tasks(now=now, path=p)
    assert len(due) == 1 and due[0]["text"] == "到期"


def test_mark_done_once_removed(tmp_path):
    p = tmp_path / "queue.json"
    t = add_task("一次性", time.time() - 1, path=p)
    mark_done(t, path=p)
    assert load_queue(p) == []  # 一次性任务执行后移除


def test_mark_done_repeat_reschedules(tmp_path):
    p = tmp_path / "queue.json"
    t = add_task("每日", time.time() - 1, repeat="daily", path=p)
    now = time.time()
    mark_done(t, now=now, path=p)
    items = load_queue(p)
    assert len(items) == 1
    assert items[0]["run_at"] == pytest.approx(now + 86400)
    assert items[0]["last_run"] == pytest.approx(now)
    assert items[0]["last_status"] == "done"


def test_run_due_with_fake_executor(tmp_path):
    p = tmp_path / "queue.json"
    add_task("任务A", time.time() - 1, path=p)
    add_task("任务B", time.time() - 1, repeat="hourly", path=p)
    add_task("未到", time.time() + 9999, path=p)
    seen = []

    def fake(task):
        seen.append(task["text"])
        return {"ok": True, "report": "搞定"}

    results = run_due(executor=fake, path=p)
    assert sorted(seen) == ["任务A", "任务B"]
    assert len(results) == 2
    assert all(r["ok"] for r in results)
    remaining = load_queue(p)
    # 一次性移除、hourly 保留、未到保留
    texts = sorted(t["text"] for t in remaining)
    assert texts == ["任务B", "未到"]


def test_run_due_executor_failure_isolated(tmp_path):
    p = tmp_path / "queue.json"
    add_task("坏任务", time.time() - 1, path=p)
    add_task("好任务", time.time() - 1, path=p)

    def fake(task):
        if task["text"] == "坏任务":
            raise RuntimeError("炸了")
        return {"ok": True, "report": "ok"}

    results = run_due(executor=fake, path=p)
    assert len(results) == 2
    by_text = {r["task"]["text"]: r for r in results}
    assert by_text["坏任务"]["ok"] is False
    assert "炸了" in by_text["坏任务"]["report"]
    assert by_text["好任务"]["ok"] is True
    assert load_queue(p) == []  # 两者都被落账移除


def test_queue_runner_fires_once(tmp_path):
    p = tmp_path / "queue.json"
    add_task("触发", time.time() - 1, path=p)
    fired = threading.Event()
    results_box = []

    def on_done(results):
        results_box.extend(results)
        fired.set()

    runner = QueueRunner(interval=0.05,
                         executor=lambda t: {"ok": True, "report": "r"},
                         on_done=on_done, path=p)
    runner.start()
    try:
        assert fired.wait(timeout=3), "Runner 未在时限内触发"
    finally:
        runner.stop()
    assert len(results_box) == 1
    assert results_box[0]["ok"] is True
    assert load_queue(p) == []  # 已消费
    # stop 后不再执行
    time.sleep(0.15)
    assert runner._thread is None


def test_queue_runner_should_run_gate(tmp_path):
    p = tmp_path / "queue.json"
    add_task("被拦截", time.time() - 1, path=p)
    runner = QueueRunner(interval=0.05,
                         executor=lambda t: {"ok": True, "report": "r"},
                         should_run=lambda: False, path=p)
    runner.start()
    time.sleep(0.2)
    runner.stop()
    assert len(load_queue(p)) == 1  # 门关闭 → 未消费
