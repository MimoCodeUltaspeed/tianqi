# 天启 API 网关 · Docker 自托管版（Node 24，零 npm 依赖，内置 SQLite 替代 D1）
# 与天启 V2.1 配套发布（镜像标签 tianqi-gw:2.1）
FROM node:24-slim

LABEL org.opencontainers.image.title="tianqi-gw" \
      org.opencontainers.image.version="2.1" \
      org.opencontainers.image.description="天启 API 网关 Docker 自托管版（worker.js + node:sqlite）"

ENV NODE_ENV=production \
    PORT=8787 \
    HOST=0.0.0.0 \
    DB_PATH=/data/tianqi.sqlite

WORKDIR /app

# server.mjs = D1→SQLite 适配层 + HTTP 桥；worker.js 以 ESM 形式复制为 worker.mjs
COPY docker/server.mjs ./server.mjs
COPY worker.js ./worker.mjs

RUN mkdir -p /data
VOLUME ["/data"]
EXPOSE 8787

HEALTHCHECK --interval=30s --timeout=5s --start-period=8s --retries=3 \
  CMD node -e "fetch('http://127.0.0.1:'+(process.env.PORT||8787)+'/').then(r=>process.exit(r.ok?0:1)).catch(()=>process.exit(1))"

CMD ["node", "server.mjs"]
