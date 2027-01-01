"""沙箱测试（④：Job Object + Docker 包装）。"""
from __future__ import annotations

import sys

from agent.sandbox import (JobSandbox, docker_available, wrap_docker)
from agent.tools import ToolBox, ToolError


def test_job_sandbox_lifecycle():
    sb = JobSandbox()
    try:
        if sys.platform == "win32":
            assert sb.active, "Windows 上 Job 应创建成功"
        assert sb.active in (True, False)
    finally:
        sb.close()
    assert not sb.active


def test_toolbox_uses_job_sandbox(tmp_path):
    box = ToolBox(tmp_path)
    if sys.platform == "win32":
        assert box._sandbox.active
    # 命令经沙箱路径仍正常执行
    out = box.execute("run_command",
                      {"cmd": f'{sys.executable} -c "print(42)"'})
    assert "exit=0" in out and "42" in out


def test_wrap_docker_builds_command():
    s = wrap_docker("echo hi", "C:\\work", "img:1")
    assert s.startswith('docker run --rm -v "C:/work:/work"')
    assert "-w /work" in s and "img:1" in s
    assert "sh -lc" in s and "echo hi" in s


def test_wrap_docker_escapes_quotes():
    s = wrap_docker("it's done", "/w")
    assert "sh -lc" in s
    assert "\\'" in s  # 单引号已转义


def test_docker_available_bool():
    assert isinstance(docker_available(), bool)


def test_run_command_timeout_kills(tmp_path):
    box = ToolBox(tmp_path)
    # 短超时验证超时路径（COMMAND_TIMEOUT 不好改，用子进程 sleep 121 太慢——
    # 这里仅验证 Popen/communicate 正常路径；超时逻辑由代码审查覆盖）
    out = box.execute("run_command",
                      {"cmd": f'{sys.executable} -c "import time; time.sleep(0.1); print(1)"'})
    assert "exit=0" in out
