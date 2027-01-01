"""Docker 镜像入口脚本单元测试（docker/entrypoint.py）。"""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load():
    spec = importlib.util.spec_from_file_location("tq_docker_entry", ROOT / "docker" / "entrypoint.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_build_command_web_uses_env(monkeypatch):
    ep = _load()
    monkeypatch.setenv("TIANQI_HOST", "0.0.0.0")
    monkeypatch.setenv("TIANQI_PORT", "9999")
    cmd = ep.build_command(["web"])
    assert cmd[1:4] == ["-m", "agent.gateway", "--host"]
    assert cmd[cmd.index("--host") + 1] == "0.0.0.0"
    assert cmd[cmd.index("--port") + 1] == "9999"
    # 默认（无参数）= web
    assert ep.build_command([]) == cmd


def test_build_command_subcommands():
    ep = _load()
    assert ep.build_command(["code", "--workdir", "/workspace", "任务"])[1:] == \
        ["-m", "agent.code", "--workdir", "/workspace", "任务"]
    assert ep.build_command(["cli", "--workdir", "."])[1:] == ["-m", "agent.cli", "--workdir", "."]
    assert ep.build_command(["setup", "--check"])[1:] == ["-m", "agent.setup", "--check"]
    assert ep.build_command(["show"])[1:] == ["-m", "agent.setup", "--show"]
    assert ep.build_command(["help"]) is None
    assert ep.build_command(["--help"]) is None
    # 未知参数透传 python
    assert ep.build_command(["-m", "agent.code", "--help"])[1:] == ["-m", "agent.code", "--help"]


def test_write_provider_from_env(tmp_path, monkeypatch):
    ep = _load()
    monkeypatch.setenv("TIANQI_HOME", str(tmp_path))
    monkeypatch.setenv("TIANQI_API_KEY", "sk-tq-docker")
    monkeypatch.setenv("TIANQI_BASE_URL", "http://localhost:8787/v1/")
    monkeypatch.setenv("TIANQI_MODEL", "deepseek-flash")
    monkeypatch.setenv("TIANQI_MODE", "external")
    ep.write_provider_from_env()
    p = tmp_path / "provider.json"
    assert p.is_file()
    d = json.loads(p.read_text(encoding="utf-8"))
    assert d == {"mode": "external", "api_key": "sk-tq-docker",
                 "base_url": "http://localhost:8787/v1", "model": "deepseek-flash"}

    # 不给 key：不动已有配置
    monkeypatch.delenv("TIANQI_API_KEY")
    p.write_text(json.dumps({"mode": "external", "api_key": "keep-me",
                             "base_url": "http://x/v1", "model": "m"}), encoding="utf-8")
    ep.write_provider_from_env()
    assert json.loads(p.read_text(encoding="utf-8"))["api_key"] == "keep-me"

    # 非法 mode 回退 external；缺省 base/model 用默认值
    monkeypatch.setenv("TIANQI_API_KEY", "sk-2")
    monkeypatch.setenv("TIANQI_MODE", "warp")
    monkeypatch.delenv("TIANQI_BASE_URL")
    monkeypatch.delenv("TIANQI_MODEL")
    (tmp_path / "provider.json").unlink()
    ep.write_provider_from_env()
    d2 = json.loads(p.read_text(encoding="utf-8"))
    assert d2["mode"] == "external"
    assert d2["base_url"] == ep.DEFAULT_BASE and d2["model"] == ep.DEFAULT_MODEL
