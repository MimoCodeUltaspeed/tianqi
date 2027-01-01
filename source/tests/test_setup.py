"""agent.setup 配置向导测试。"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout

from agent.setup import main, mask_key


def run_main(argv) -> tuple[int, str]:
    buf, err = io.StringIO(), io.StringIO()
    with redirect_stdout(buf), redirect_stderr(err):
        code = main(argv)
    return code, buf.getvalue() + err.getvalue()


def _paths(tmp_path):
    return [str(tmp_path / "provider.json"), str(tmp_path / "auth.json")]


def test_configure_external_noninteractive(tmp_path):
    p, a = _paths(tmp_path)
    code, out = run_main(["--mode", "external",
                          "--base-url", "https://example.invalid/v1",
                          "--model", "m", "--key", "SECRETKEY123",
                          "--path", p, "--auth-path", a])
    assert code == 0
    assert "SECRETKEY123" not in out  # Key 绝不进输出
    data = json.loads(open(p, encoding="utf-8").read())
    assert data["mode"] == "external"
    assert data["base_url"] == "https://example.invalid/v1"
    assert data["api_key"] == "SECRETKEY123"


def test_configure_external_missing_key(tmp_path):
    p, a = _paths(tmp_path)
    code, out = run_main(["--mode", "external", "--base-url", "https://x/v1",
                          "--path", p, "--auth-path", a])
    assert code == 1
    assert "API Key" in out
    assert not (tmp_path / "provider.json").exists()


def test_show_unconfigured(tmp_path):
    p, a = _paths(tmp_path)
    code, out = run_main(["--show", "--path", p, "--auth-path", a])
    assert code == 0
    assert "未配置" in out


def test_show_masks_key(tmp_path):
    p, a = _paths(tmp_path)
    run_main(["--mode", "external", "--base-url", "https://x/v1",
              "--model", "m", "--key", "SECRETKEY123",
              "--path", p, "--auth-path", a])
    code, out = run_main(["--show", "--path", p, "--auth-path", a])
    assert code == 0
    assert "已配置" in out
    assert "SECRETKEY123" not in out
    assert mask_key("SECRETKEY123") in out  # 打码形式出现在输出里


def test_reset(tmp_path):
    p, a = _paths(tmp_path)
    run_main(["--mode", "external", "--base-url", "https://x/v1",
              "--key", "K1234567890", "--path", p, "--auth-path", a])
    code, out = run_main(["--reset", "--path", p, "--auth-path", a])
    assert code == 0 and "已清除" in out
    assert not (tmp_path / "provider.json").exists()


def test_xiaomi_without_auth_fails(tmp_path):
    p, a = _paths(tmp_path)
    code, out = run_main(["--mode", "xiaomi", "--path", p, "--auth-path", a])
    assert code == 1
    assert "认证" in out or "凭证" in out


def test_non_interactive_without_args(tmp_path):
    p, a = _paths(tmp_path)
    code, out = run_main(["--path", p, "--auth-path", a])
    # pytest 环境 stdin 非 TTY → 引导用参数模式
    assert code == 2
    assert "--mode" in out


def test_mask_key():
    assert mask_key("short") == "***"
    m = mask_key("SECRETKEY123456")
    assert "SECRETKEY123456" not in m
    assert m.startswith("SECR") and m.endswith("3456")
