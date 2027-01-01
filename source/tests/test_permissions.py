"""permissions 权限策略测试。"""
from __future__ import annotations

import json

from agent import permissions as perm


def test_classify_dangerous():
    cases = [
        "rm -rf /", "rm -r build", "del /f /s /q C:\\temp",
        "rd /s /q x", "Remove-Item -Recurse -Force x",
        "format C:", "mkfs.ext4 /dev/sda1", "diskpart",
        "dd if=a of=/dev/sda", "reg delete HKLM\\Software\\X",
        "shutdown /s /t 0", "reboot", "taskkill /f /im notepad.exe",
        "icacls x /grant Everyone:F", "cipher /w:C", "sudo rm x",
        "git push --force origin main", "git reset --hard HEAD~1",
        "git clean -fd",
    ]
    for cmd in cases:
        assert perm.classify_command(cmd) is not None, f"应判危险：{cmd}"


def test_classify_normal():
    cases = [
        "echo hello", "python -m pytest", "dir", "git status", "git log",
        "pip install requests", "python -c \"print(1)\"",
        "where python", "tasklist", "add of=data.txt",  # dd 误报防护
        "git commit -m \"fix: 修复问题\"",
    ]
    for cmd in cases:
        assert perm.classify_command(cmd) is None, f"应判正常：{cmd}"


def test_decide_read_write_always_allow():
    p = perm.Policy({"mode": "safe"})
    assert p.decide("read_file", {"path": "a"})[0] == "allow"
    assert p.decide("write_file", {"path": "a"})[0] == "allow"
    assert p.decide("finish", {"summary": "x"})[0] == "allow"


def test_decide_run_command_safe_vs_auto():
    dangerous = {"cmd": "rm -rf build"}
    p_safe = perm.Policy({"mode": "safe"})
    assert p_safe.decide("run_command", dangerous) == (
        "confirm", perm.classify_command("rm -rf build"))
    p_auto = perm.Policy({"mode": "auto"})
    assert p_auto.decide("run_command", dangerous)[0] == "allow"
    # 正常命令两种模式都放行
    assert p_safe.decide("run_command", {"cmd": "echo hi"})[0] == "allow"
    assert p_auto.decide("run_command", {"cmd": "echo hi"})[0] == "allow"


def test_deny_blacklist_both_modes():
    data = {"mode": "auto", "deny": ["pip install"]}
    p = perm.Policy(data)
    action, reason = p.decide("run_command", {"cmd": "pip install evil"})
    assert action == "deny"
    assert "黑名单" in reason
    # 黑名单在 safe 模式同样生效
    p2 = perm.Policy({"mode": "safe", "deny": ["pip install"]})
    assert p2.decide("run_command", {"cmd": "pip install x"})[0] == "deny"


def test_decide_net():
    assert perm.Policy({"mode": "safe"}).decide(
        "web_fetch", {"url": "https://x.com"})[0] == "confirm"
    assert perm.Policy({"mode": "safe", "confirm_net": False}).decide(
        "web_fetch", {"url": "https://x.com"})[0] == "allow"
    assert perm.Policy({"mode": "auto"}).decide(
        "web_search", {"query": "q"})[0] == "allow"


def test_git_tool_classification():
    # 危险 git 动作在 safe 模式需确认
    p = perm.Policy({"mode": "safe"})
    assert p.decide("git", {"action": "commit", "message": "m"})[0] == "allow"
    # reset --hard 走分类（经 _git_command_line 拼不出 → 用普通规则兜底）
    assert perm.classify_command("git reset --hard HEAD") is not None


def test_confirmer_registry():
    perm.set_confirmer(None)
    assert perm.request_confirm("x") is False  # 无回调 → fail-safe 拒绝
    perm.set_confirmer(lambda d: True)
    assert perm.request_confirm("x") is True
    perm.set_confirmer(lambda d: False)
    assert perm.request_confirm("x") is False

    def boom(d):
        raise RuntimeError("炸")

    perm.set_confirmer(boom)
    assert perm.request_confirm("x") is False  # 回调异常 → 拒绝
    perm.set_confirmer(None)


def test_policy_load_save_roundtrip(tmp_path):
    p = tmp_path / "permissions.json"
    policy = perm.Policy({"mode": "auto", "deny": ["x"]}, path=p)
    policy.save()
    loaded = perm.Policy.load(p)
    assert loaded.mode == "auto"
    assert loaded.data["deny"] == ["x"]
    assert p.exists()


def test_policy_load_corrupt_and_missing(tmp_path):
    assert perm.Policy.load(tmp_path / "no.json").mode == "safe"
    bad = tmp_path / "bad.json"
    bad.write_text("{broken", encoding="utf-8")
    assert perm.Policy.load(bad).mode == "safe"


def test_cli_show_and_mode(tmp_path, capsys):
    from agent.permissions import main
    p = str(tmp_path / "permissions.json")
    assert main(["--show", "--path", p]) == 0
    out = capsys.readouterr().out
    assert "safe" in out
    assert main(["--mode", "auto", "--path", p]) == 0
    assert perm.Policy.load(tmp_path / "permissions.json").mode == "auto"
