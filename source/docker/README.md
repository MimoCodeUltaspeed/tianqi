# 天启 V2.1 · Docker 镜像版（`tianqi:2.1`）

把天启核心（**网页聊天网关** + **天启code 终端编码智能体** + **天启 CLI**）打进一个 `python:3.12-slim` 镜像，
纯标准库零依赖，不用装 Python 环境；可直接在 Docker 容器里安装运行。

## 一键安装 / 启动（网页聊天）

```bash
cd source
# 方式 A：一键脚本（自动读取 .env）
cp .env.example .env && vi .env        # 填入 TIANQI_API_KEY（可留空，先打开网页）
bash docker/install.sh                 # Windows PowerShell：powershell -ExecutionPolicy Bypass -File docker\install.ps1

# 方式 B：手动
export TIANQI_API_KEY="sk-tq-..."        # Windows PowerShell: $env:TIANQI_API_KEY="sk-tq-..."
export TIANQI_BASE_URL="https://api.tianqi-agent.com/v1"   # 可选：自建 Docker 网关填 http://host.docker.internal:8787/v1
export TIANQI_MODEL="GLM-4.7-Flash"                        # 可选
docker compose up -d --build
```

- 镜像标签：`tianqi:2.1`，内置 `HEALTHCHECK`（探测 `/api/health`），`docker compose ps` 显示 healthy
- `.env.example`：环境变量模板（`TIANQI_API_KEY / TIANQI_BASE_URL / TIANQI_MODEL`）

浏览器打开 **http://localhost:8765/** → 网页聊天（单页、无外部资源、支持多轮上下文）。

- 数据卷：`tianqi-data` → `/root/.tianqi`（provider.json / 会话 / 记忆）
- 工作目录：`./workspace` → `/workspace`
- 日志：`docker compose logs -f tianqi`

## 终端版（天启code / CLI）

镜像 ENTRYPOINT 就是 `docker/entrypoint.py`，直接跟子命令：

```bash
# 天启code 编码智能体（交互）
docker compose run --rm tianqi code --workdir /workspace

# 天启code 一次性任务（退出码 0 = 通过，可进 CI）
docker compose run --rm tianqi code --workdir /workspace "创建 hello.py 并运行验证"

# 天启 CLI（三角色流水线 / 会话 / 定时）
docker compose run --rm tianqi cli --workdir /workspace

# 查看接入配置（Key 打码）/ 连通性测试
docker compose run --rm tianqi show
```

或者直接用 docker：

```bash
docker build -f docker/Dockerfile -t tianqi:2.0 .
docker run -it --rm -e TIANQI_API_KEY=sk-tq-... \
  -v "$PWD/workspace:/workspace" tianqi:2.0 code --workdir /workspace
```

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `TIANQI_API_KEY` | 空 | 给了就写入 `$TIANQI_HOME/provider.json`（优先于卷里已有配置） |
| `TIANQI_BASE_URL` | `https://api.tianqi-agent.com/v1` | OpenAI 兼容接口地址（可指向 `官网/gateway` 的 Docker 网关） |
| `TIANQI_MODEL` | `GLM-4.7-Flash` | 默认模型（天启code 可用 `--model` 覆盖） |
| `TIANQI_MODE` | `external` | `external` 或 `xiaomi` |
| `TIANQI_HOST` / `TIANQI_PORT` | `0.0.0.0` / `8765` | 网页网关监听 |
| `TIANQI_HOME` | `~/.tianqi` | 配置目录（容器内 `/root/.tianqi`） |

## 搭配自建 API 网关

配合 `官网/gateway` 的 Docker 网关（见 `官网/gateway/docker/README.md`）：

```bash
# 1) 起网关（端口 8787）
cd 官网/gateway && docker compose up -d --build
# 2) 起天启，指向网关
TIANQI_API_KEY="在网关后台生成的 Key" TIANQI_BASE_URL="http://host.docker.internal:8787/v1" docker compose up -d --build
```

## 说明

- 网页聊天网关**无鉴权**：请只在本机或可信内网暴露 8765 端口，公网请自行加反代 + 认证。
- 危险命令/网络访问在容器内沿用天启权限策略（无交互确认时默认拒绝；可 `docker exec` 进去运行 `python -m agent.permissions --mode auto` 调整）。
- Windows 专属的桌面 GUI（tkinter 版）不在镜像内，Docker 版提供的是网页聊天 + 终端形态。
