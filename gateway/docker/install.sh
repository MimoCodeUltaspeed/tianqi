#!/usr/bin/env bash
# 天启 API 网关 · Docker 一键安装/启动（Linux / macOS）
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
  echo "缺少 docker compose 插件" >&2
  exit 1
fi

$COMPOSE up -d --build
echo
echo "天启 API 网关（Docker 版）已启动"
echo "  管理后台：http://localhost:8787/admin （首次访问设置管理密钥，再添加「上游渠道」）"
echo "  接口地址：http://localhost:8787/v1"
echo "  查看状态：docker compose ps   /   日志：docker compose logs -f tianqi-gw"
