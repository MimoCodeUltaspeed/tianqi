#!/usr/bin/env python3
"""天启 Docker 镜像入口（纯标准库，无第三方依赖）。

用法（容器内 / 镜像 ENTRYPOINT）：
  python docker/entrypoint.py            # 默认：启动网页聊天网关（agent.gateway）
  python docker/entrypoint.py web        # 同上（0.0.0.0:8765，浏览器打开即聊）
  python docker/entrypoint.py code ...   # 天启code 终端编码智能体（透传参数）
  python docker/entrypoint.py cli ...    # 天启 CLI（交互 / 一次性任务）
  python docker/entrypoint.py setup ...  # python -m agent.setup（--show / --check ...）
  python docker/entrypoint.py show       # 查看接入配置（Key 打码）

环境变量：
  TIANQI_API_KEY   API Key（天启官方网关 Key / 任意 OpenAI 兼容 Key）
  TIANQI_BASE_URL  接口地址（默认 https://api.tianqi-agent.com/v1；可指向自建 Docker 网关）
  TIANQI_MODEL     模型名（默认 GLM-4.7-Flash）
  TIANQI_MODE      external（默认）| xiaomi
  TIANQI_HOST / TIANQI_PORT   网页网关监听地址 / 端口（默认 0.0.0.0:8765）
  TIANQI_HOME      配置目录（默认 ~/.tianqi；容器内即 /root/.tianqi 卷）

给了 TIANQI_API_KEY 时，每次启动都会把配置写入 $TIANQI_HOME/provider.json（环境变量优先）；
没给时沿用挂载卷里已有的 provider.json。
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

DEFAULT_BASE = "https://api.tianqi-agent.com/v1"
DEFAULT_MODEL = "GLM-4.7-Flash"


def _config_dir() -> Path:
    home = os.environ.get("TIANQI_HOME")
    return Path(home) if home else (Path.home() / ".tianqi")


def write_provider_from_env() -> None:
    """按环境变量写入 provider.json（TIANQI_API_KEY 为空则不动已有配置）。"""
    api_key = (os.environ.get("TIANQI_API_KEY") or "").strip()
    if not api_key:
        return
    mode = (os.environ.get("TIANQI_MODE") or "external").strip().lower()
    if mode not in ("xiaomi", "external"):
        mode = "external"
    cfg_dir = _config_dir()
    cfg_dir.mkdir(parents=True, exist_ok=True)
    path = cfg_dir / "provider.json"
    data: dict = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}
    data["mode"] = mode
    data["api_key"] = api_key
    if mode == "external":
        data["base_url"] = (os.environ.get("TIANQI_BASE_URL")
                            or data.get("base_url") or DEFAULT_BASE).strip().rstrip("/")
        data["model"] = (os.environ.get("TIANQI_MODEL")
                         or data.get("model") or DEFAULT_MODEL).strip()
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    print(f"[tianqi] 已从环境变量写入接入配置：{path}"
          f"（mode={mode}, model={data.get('model', '-')}）", flush=True)


def build_command(args: list) -> list | None:
    """把入口参数翻译成实际命令行；help 返回 None。"""
    cmd = args[0].lower() if args else "web"
    rest = args[1:] if args else []
    if cmd in ("web", "gateway", "serve"):
        host = os.environ.get("TIANQI_HOST", "0.0.0.0")
        port = os.environ.get("TIANQI_PORT", "8765")
        return [sys.executable, "-m", "agent.gateway", "--host", host, "--port", str(port)]
    if cmd in ("code", "tianqi-code"):
        return [sys.executable, "-m", "agent.code", *rest]
    if cmd in ("cli", "tianqi"):
        return [sys.executable, "-m", "agent.cli", *rest]
    if cmd == "setup":
        return [sys.executable, "-m", "agent.setup", *rest]
    if cmd == "show":
        return [sys.executable, "-m", "agent.setup", "--show", *rest]
    if cmd in ("help", "-h", "--help"):
        print(__doc__)
        return None
    return [sys.executable, *args]


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    write_provider_from_env()
    cmdline = build_command(args)
    if cmdline is None:
        return 0
    print("[tianqi] 启动：" + " ".join(cmdline[1:]), flush=True)
    if os.name == "nt":  # Windows 本地调试：子进程调用便于回收
        import subprocess
        return subprocess.call(cmdline)
    os.execvp(cmdline[0], cmdline)  # 容器内替换 PID 1，SIGTERM 直达服务进程
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
