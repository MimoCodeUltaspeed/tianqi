/**
 * 天启 API 网关 · Docker 自托管版服务端（Node.js 24，零 npm 依赖）
 * ------------------------------------------------------------
 * 把 Cloudflare Worker（worker.js，ESM）直接跑在 Node HTTP 服务里：
 *   - env.DB：用 Node 24 内置 node:sqlite 实现的 D1 兼容适配层（本地 SQLite 文件）
 *   - env 其它：worker.js 只使用 env.DB（渠道 / 模型密钥都存库）
 *   - 流式响应（SSE）原样透传
 *   - cf-connecting-ip 取真实对端地址（注册防刷 / 访问统计按 IP 生效）
 *
 * 环境变量：PORT（默认 8787） HOST（默认 0.0.0.0） DB_PATH（默认 /data/tianqi.sqlite）
 *          WORKER_PATH（默认 ./worker.mjs，Docker 构建时由 worker.js 复制而来）
 */
import http from 'node:http';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import zlib from 'node:zlib';
import { DatabaseSync } from 'node:sqlite';
import { pathToFileURL } from 'node:url';

const PORT = parseInt(process.env.PORT || '8787', 10);
const HOST = process.env.HOST || '0.0.0.0';
const DB_PATH = process.env.DB_PATH || '/data/tianqi.sqlite';
const WORKER_PATH = process.env.WORKER_PATH || '';
const WORKER_DATA = process.env.WORKER_DATA || '';

/* ── D1 兼容适配层（node:sqlite） ── */
function norm(v) {
  if (v === undefined) return null;
  if (typeof v === 'boolean') return v ? 1 : 0;
  return v;
}

class D1Statement {
  constructor(db, sql, params = []) {
    this.db = db;
    this.sql = sql;
    this.params = params;
  }

  bind(...args) {
    return new D1Statement(this.db, this.sql, args.map(norm));
  }

  _stmt() {
    return this.db.prepare(this.sql);
  }

  _runSync() {
    const info = this._stmt().run(...this.params);
    return {
      success: true,
      results: [],
      meta: {
        changes: Number((info && info.changes) || 0),
        last_row_id: Number((info && info.lastInsertRowid) || 0),
        duration: 0,
      },
    };
  }

  async first() {
    const row = this._stmt().get(...this.params);
    return row === undefined ? null : { ...row };
  }

  async all() {
    const rows = this._stmt().all(...this.params);
    return { results: rows.map((r) => ({ ...r })), success: true, meta: {} };
  }

  async run() {
    return this._runSync();
  }
}

class D1Database {
  constructor(file) {
    try { fs.mkdirSync(path.dirname(path.resolve(file)), { recursive: true }); } catch {}
    this.db = new DatabaseSync(file);
    try { this.db.exec('PRAGMA journal_mode=WAL;'); } catch {}
    try { this.db.exec('PRAGMA busy_timeout=5000;'); } catch {}
  }

  prepare(sql) {
    return new D1Statement(this.db, sql);
  }

  async batch(statements) {
    this.db.exec('BEGIN');
    try {
      const out = [];
      for (const s of statements) out.push(s._runSync());
      this.db.exec('COMMIT');
      return out;
    } catch (e) {
      try { this.db.exec('ROLLBACK'); } catch {}
      throw e;
    }
  }
}

/* ── 加载 Worker ──
 * 两种来源：
 *   1) 明文 ES 模块 worker.mjs（开发/自用：WORKER_PATH 或 ./worker.mjs）
 *   2) 去源码化数据文件 worker.dat（转发版：gzip+base64 的 ESM，启动时解码到临时文件
 *      导入后立即删除；WORKER_DATA 或当前目录自动发现）
 */
async function loadWorker() {
  const autoData = path.join(process.cwd(), 'worker.dat');
  const dataFile = WORKER_DATA || (!WORKER_PATH && fs.existsSync(autoData) ? autoData : '');
  if (dataFile) {
    const js = zlib.gunzipSync(Buffer.from(fs.readFileSync(dataFile, 'utf8').trim(), 'base64')).toString('utf8');
    const tmp = path.join(os.tmpdir(), `tq-worker-${process.pid}-${Date.now()}.mjs`);
    fs.writeFileSync(tmp, js, { mode: 0o600 });
    try {
      return (await import(pathToFileURL(tmp).href)).default;
    } finally {
      try { fs.unlinkSync(tmp); } catch {}
    }
  }
  const wp = WORKER_PATH || path.join(process.cwd(), 'worker.mjs');
  return (await import(pathToFileURL(path.resolve(wp)).href)).default;
}

const worker = await loadWorker();
const env = { DB: new D1Database(DB_PATH) };

/* ── HTTP → Web Request / Response 桥 ── */
function readBody(req) {
  return new Promise((resolve, reject) => {
    const chunks = [];
    req.on('data', (c) => chunks.push(c));
    req.on('end', () => resolve(chunks.length ? Buffer.concat(chunks) : null));
    req.on('error', reject);
  });
}

function clientIp(req) {
  const raw = (req.socket && req.socket.remoteAddress) || '0.0.0.0';
  return raw.startsWith('::ffff:') ? raw.slice(7) : raw;
}

const server = http.createServer(async (req, res) => {
  try {
    const host = req.headers.host || `localhost:${PORT}`;
    const url = `http://${host}${req.url || '/'}`;
    const headers = new Headers();
    for (const [k, v] of Object.entries(req.headers)) {
      if (v === undefined) continue;
      if (Array.isArray(v)) for (const x of v) headers.append(k, x);
      else headers.set(k, v);
    }
    if (!headers.has('cf-connecting-ip')) headers.set('cf-connecting-ip', clientIp(req));
    const hasBody = !(req.method === 'GET' || req.method === 'HEAD');
    const body = hasBody ? await readBody(req) : undefined;
    const request = new Request(url, {
      method: req.method,
      headers,
      body: hasBody && body && body.length ? body : undefined,
      redirect: 'manual',
    });
    const pending = [];
    const ctx = { waitUntil(p) { try { Promise.resolve(p).catch(() => {}); } catch {} } };
    const resp = await worker.fetch(request, env, ctx);
    res.statusCode = resp.status || 200;
    resp.headers.forEach((value, key) => {
      if (key.toLowerCase() === 'content-encoding') return;
      try { res.setHeader(key, value); } catch {}
    });
    if (!resp.body) {
      res.end();
      return;
    }
    const reader = resp.body.getReader();
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (!res.write(Buffer.from(value))) {
        await new Promise((r) => res.once('drain', r));
      }
    }
    res.end();
  } catch (e) {
    try {
      if (!res.headersSent) res.statusCode = 500;
      res.setHeader('content-type', 'application/json; charset=utf-8');
      res.end(JSON.stringify({ error: { message: '网关内部错误：' + (e && e.message ? e.message : String(e)), type: 'gateway_error' } }));
    } catch {}
  }
});

server.listen(PORT, HOST, () => {
  console.log(`[tianqi-gw] Docker 版已启动：http://${HOST === '0.0.0.0' ? 'localhost' : HOST}:${PORT}/`);
  console.log(`[tianqi-gw] SQLite 数据文件：${DB_PATH}`);
  console.log(`[tianqi-gw] 管理后台：http://localhost:${PORT}/admin（首次访问设置管理密钥）`);
});
