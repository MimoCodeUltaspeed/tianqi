# 天启 API 网关 · Docker 自托管版

把 Cloudflare Worker 网关（`worker.js`）放进一个 Node 24 容器里跑：
**D1 → 本地 SQLite（`node:sqlite`，零 npm 依赖）**，数据落在 Docker volume 里，不依赖 Cloudflare。

## 启动（V2.1 配套，镜像 `tianqi-gw:2.1`）

```bash
cd gateway
docker compose up -d --build
# 或一键脚本：bash docker/install.sh
```

镜像自带 `HEALTHCHECK`（每 30s 探测 `http://127.0.0.1:8787/`），`docker compose ps` 可看到 healthy 状态。

- 管理后台：http://localhost:8787/admin （首次访问设置管理密钥；渠道 / 收款码 / 订单 / 福利中心都在这里）
- OpenAI 兼容接口：`http://localhost:8787/v1`（`/v1/models`、`/v1/chat/completions`）
- 用户页面：`/register` 一键注册、`/redeem` 兑换码、`/order` 下单、`/status` 额度、`/docs` 文档

数据持久化在命名卷 `tianqi-gw-data`（容器内 `/data/tianqi.sqlite`）。

## 首次配置步骤

1. 打开 `http://localhost:8787/admin`，输入并设置管理密钥（≥8 位）。
2. 「上游渠道」里添加一个 OpenAI 兼容上游：名称、Base URL（如 `https://api.deepseek.com/v1`）、
   上游 API Key、模型名（逗号分隔）、通道档位（standard / priority / flagship）。
3. 「生成兑换码」或「API Key 列表」里给测试 Key，或让用户到 `/register` 领免费 Key。
4. 客户端里把接口地址填 `http://localhost:8787/v1` 即可使用。

## 环境变量

| 变量 | 默认值 | 说明 |
|---|---|---|
| `PORT` | `8787` | 容器内监听端口 |
| `HOST` | `0.0.0.0` | 监听地址 |
| `DB_PATH` | `/data/tianqi.sqlite` | SQLite 数据文件路径 |
| `WORKER_PATH` | `./worker.mjs` | Worker 脚本路径（镜像内由 `worker.js` 复制） |

## 不用 Docker 直接跑（需要 Node 24+）

```bash
cd gateway/docker
cp ../worker.js ./worker.mjs
PORT=8787 DB_PATH=./data/tianqi.sqlite node server.mjs
```

## 说明

- `worker.js` 与 Cloudflare 线上版是同一份文件：业务逻辑（计费、套餐、X1、福利中心、注册防刷）完全一致。
- 与线上版的差异：D1 → 本地 SQLite；`cf-connecting-ip` 取真实对端 IP（注册每日 1 次 / 全站 24h 上限照常生效）；
  没有 Cloudflare 的 `ctx.waitUntil` 后台执行保证（用量记账在响应后由进程内 promise 完成，进程正常运行时不受影响）。
- 想放到公网服务器上，前面加一层 Nginx/Caddy 反代并配 HTTPS 即可；`/admin` 请自行加访问限制。
