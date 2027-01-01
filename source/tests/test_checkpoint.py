"""checkpoint 断点测试。"""
from __future__ import annotations

from agent import checkpoint as ck


def test_save_load_clear(tmp_path):
    p = tmp_path / "cp.json"
    ck.save({"task": "T", "round": 0, "feedback": "",
             "steps": ["a"], "results": []}, path=p)
    st = ck.load(path=p)
    assert st is not None
    assert st["task"] == "T"
    assert st["steps"] == ["a"]
    assert "saved_at" in st
    ck.clear(path=p)
    assert ck.load(path=p) is None


def test_load_missing(tmp_path):
    assert ck.load(path=tmp_path / "no.json") is None


def test_load_corrupt(tmp_path):
    p = tmp_path / "cp.json"
    p.write_text("{broken", encoding="utf-8")
    assert ck.load(path=p) is None
    p.write_text('{"no_steps": 1}', encoding="utf-8")
    assert ck.load(path=p) is None


def test_clear_missing_no_throw(tmp_path):
    ck.clear(path=tmp_path / "gone.json")  # 不应抛异常


def test_save_overwrites_atomically(tmp_path):
    p = tmp_path / "cp.json"
    ck.save({"task": "A", "round": 0, "feedback": "", "steps": [], "results": []}, path=p)
    ck.save({"task": "B", "round": 1, "feedback": "", "steps": [], "results": []}, path=p)
    assert ck.load(path=p)["task"] == "B"
    assert not (tmp_path / "cp.json.tmp").exists()  # 临时文件已替换
