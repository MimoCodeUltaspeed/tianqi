# 天启 V2.1 · Docker 镜像（纯标准库，无需安装任何 pip 依赖）
# 包含：网页聊天网关（agent.gateway）+ 天启code 终端编码智能体 + 天启 CLI
FROM python:3.12-slim

LABEL org.opencontainers.image.title="tianqi" \
      org.opencontainers.image.version="2.1" \
      org.opencontainers.image.description="天启 V2.1 — 网页聊天网关 + 天启code + CLI（纯标准库）"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    TIANQI_HOST=0.0.0.0 \
    TIANQI_PORT=8765

WORKDIR /app

COPY pyproject.toml README_内测.md ./
COPY agent ./agent
COPY docker ./docker

RUN mkdir -p /workspace /root/.tianqi

# /root/.tianqi 存接入配置与会话；/workspace 是默认工作目录（挂载你的项目）
VOLUME ["/root/.tianqi", "/workspace"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=8s --retries=3 \
  CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('TIANQI_PORT','8765')+'/api/health', timeout=3)" || exit 1

ENTRYPOINT ["python", "/app/docker/entrypoint.py"]
CMD ["web"]
