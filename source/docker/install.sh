#!/usr/bin/env bash
# 天启 V2.1 · Docker 一键安装/启动（Linux / macOS）
# 用法：bash docker/install.sh        （自动读取 源码/.env 里的 TIANQI_API_KEY 等）
set -euo pipefail
cd "$(dirname "$0")/.."

if ! command -v docker >/dev/null 2>&1; then
  echo "未检测到 docker，请先安装 Docker：https://docs.docker.com/get-docker/" >&2
  exit 1
fi
if docker compose version >/dev/null 2>&1; then
  COMPOSE="docker compose"
elif command -v docker-compose >/dev/null 2>&1; then
  COMPOSE="docker-compose"
else
  echo "缺少 docker compose 插件，请升级 Docker Desktop / 安装 compose 插件" >&2
  exit 1
fi

KEY="${TIANQI_API_KEY:-}"
if [ -z "$KEY" ] && [ -f .env ]; then
  set -a; . ./.env; set +a
  KEY="${TIANQI_API_KEY:-}"
fi
if [ -z "$KEY" ]; then
  echo "提示：未设置 TIANQI_API_KEY（网页能打开，但聊天需要 Key）。"
  echo "  · 免费领取：https://tianqi-agent.com/register"
  echo "  · 或编辑 源码/.env 填入 TIANQI_API_KEY 后重新运行本脚本"
fi

mkdir -p workspace
$COMPOSE up -d --build
echo
echo "天启 V2.1 已启动：http://localhost:8765/"
echo "  网页聊天：浏览器打开上面的地址"
echo "  天启code：docker compose run --rm tianqi code --workdir /workspace"
echo "  查看状态：docker compose ps   /   日志：docker compose logs -f tianqi"
