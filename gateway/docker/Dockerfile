# 天启 API 网关 · Docker 自托管版（Node 24，零 npm 依赖，内置 SQLite 替代 D1）
FROM node:24-slim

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

CMD ["node", "server.mjs"]
