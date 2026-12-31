/**
 * ============================================================
 * 天启 API 网关 · 聚合类订阅平台（Cloudflare Workers + D1）
 * ============================================================
 * 架构：
 *   用户：官网扫码订阅 → 客服发兑换码 → 门户兑换 → 得到 sk-tq-xxx Key
 *   天启软件：API 接入 → 外部 OpenAI 兼容 → 填本网关地址 + Key + 模型名
 *   网关：认 Key → 计量扣 AP 额度（30 天一轮自动刷新）→ 转发上游模型渠道
 *
 * 路由：
 *   GET  /                    门户首页
 *   GET  /subscribe           订阅页（价格 + 收款码 + 流程）
 *   GET  /redeem              兑换页（兑换码 → API Key）
 *   GET  /status              额度查询页
 *   GET  /docs                API 文档页
 *   GET  /admin               管理后台（首次访问设置管理密钥）
 *   POST /api/redeem          兑换码 → API Key
 *   GET  /api/grants?key=     查询该 Key 的福利记录（重置卡 / 双倍额度 / 加量额度）
 *   POST /api/grants/ack      客户端弹窗展示后标记已读
 *   GET  /api/status?key=     查询 Key 额度（含福利汇总 welfare）
 *   GET  /v1/models           OpenAI 兼容 · 模型列表
 *   POST /v1/chat/completions OpenAI 兼容 · 对话（流式 + 非流式）
 *   /api/admin/*              管理 API（请求头 X-Admin-Key）
 *   POST /api/admin/reset-all 一键重置全部 Key 额度（送福利）
 *   POST /api/admin/grant-all 全员福利：一键给全部 Key 发 双倍 / 加量 / 延期
 *   GET|POST /api/admin/cards 福利发放：列表 / 按 Key 发放
 */

const AP = 100000; // 1 AP = 10 万 tokens（对齐真实模型成本：零售约 ¥3~4.5/百万 tokens）
const PERIOD_MS = 30 * 24 * 60 * 60 * 1000; // 额度周期：30 天自动刷新

const PLANS = {
  spark: { id: 'spark', name: '星火', en: 'Free', ap: 100, price: '0' },
  firefly: { id: 'firefly', name: '流萤', en: 'Firefly', ap: 300, price: '26.8' },
  sun: { id: 'sun', name: '曜日', en: 'Sun', ap: 1000, price: '86.5' },
  galaxy: { id: 'galaxy', name: '星河', en: 'Galaxy', ap: 2000, price: '158.6' },
  universe: { id: 'universe', name: '寰宇', en: 'Universe', ap: 5000, price: '335.8' },
  infinite: { id: 'infinite', name: '无穷', en: 'Infinite', ap: 9000, price: '528.8' },
  /* 星耀计划：送 100 亿 tokens 活动套餐（100 人 × 1 亿），一次性额度不刷新，
   * 仅限 ×1 免费模型；hidden = 不出现在订阅/下单页，仅管理后台与兑换码可用 */
  xingyao: { id: 'xingyao', name: '星耀', en: 'Nova', ap: 1000, price: '0', once: true, hidden: true },
};

/* AP → 人类可读 token 数（1AP = 10 万 tokens） */
function apToTokens(ap) {
  const t = ap * AP;
  if (t >= 100000000) return (t / 100000000).toFixed(t % 100000000 === 0 ? 0 : 1) + ' 亿';
  return (t / 10000).toLocaleString('en-US') + ' 万';
}

/* ---------- 模型专属扣费倍率（每个模型单独定比） ----------
 * 口径：1AP = 10 万 tokens；倍率 = 每 1 token 实扣的名义 token 数。
 * 定比公式：倍率 ≈ 上游混合成本(入:出=3:1) ÷ 售价下限(¥0.59/百万，
 * 即无穷档 ×5 后单价) ÷ 0.4（留 60% 毛利），向上取整；
 * 免费模型成本 0 → 恒为 ×1。
 * 未列出的模型走 TIER_MULT 档位默认（接新模型时在此补专属行）。 */
const MODEL_MULT = {
  /* —— 免费 · 标准档（成本 0）—— */
  'GLM-4.7-Flash': 1,
  'GLM-4.6V-Flash': 1,
  'GLM-4.1V-Thinking-Flash': 1,
  'GLM-4-Flash-250414': 1,
  'GLM-Z1-Flash': 1,
  'GLM-4V-Flash': 1,
  /* —— 低价付费 · 优先档候选（混合成本 ¥0.5~1.3/百万）—— */
  'GLM-4.6V-FlashX': 3,   // ¥0.15/¥1.5 → ≈¥0.51
  'GLM-4.7-FlashX': 4,    // ¥0.5/¥3    → ≈¥1.13
  'GLM-4.5-Air': 4,       // ¥0.8/¥2    → ≈¥1.10
  'GLM-4.6V': 5,          // ¥1/¥3      → ≈¥1.50
  'GLM-5.3-Flash': 5,     // ¥0.8/¥2.8  → ≈¥1.30
  /* —— 旗舰付费（¥1.75~13/百万）—— */
  'deepseek-flash': 8,     // 底层已升级 DeepSeek-V4.1-Flash-1214(调用名不变,价格不变); ¥1/¥4(闲) ¥2/¥8(峰) → ≈¥1.75~3.5
  'GLM-4.7': 12,          // ¥2/¥8(短输出) ¥3/¥14(长输出) → ≈¥3.5~7.25
  'deepseek-v4-pro': 24,  // ¥4.5/¥13.5 → ≈¥6.75~13.5
  'GLM-5': 20,            // ¥4/¥18     → ≈¥7.5
  'GLM-5.1': 26,          // ¥6/¥24     → ≈¥10.5
  'GLM-5.3': 32,          // ¥8/¥28     → ≈¥13
  /* —— 小米 MiMo（单价 元/百万 tokens：入/出/缓存命中）——
   * 混合成本按入:出=3:1；毛利 = (倍率×0.59 − 混合成本) ÷ 倍率×0.59
   * 兜底(priority ×4 / flagship ×8)对 pro/ultraspeed 会亏本，必须用专属值 */
  'mimo-v2.6-flash': 5,            // ¥1/¥2/¥0.02     → 混合¥1.25 → 毛利58%
  'xiaomi/mimo-v2.6-flash': 5,     // 带前缀别名（客户端内置列表写法）
  'mimo-v2.6-pro': 13,             // ¥3/¥6/¥0.025    → 混合¥3.75 → 毛利51%
  'xiaomi/mimo-v2.6-pro': 13,
  'mimo-v2.6-pro-ultraspeed': 100, // ¥30/¥60/¥0.25   → 混合¥37.5 → 毛利36%（=GLM-5水平）
  'xiaomi/mimo-v2.6-pro-ultraspeed': 100,
  /* —— 硅基流动免费模型（上游 ¥0，档位提升仅作套餐权益，扣费仍 ×1）—— */
  'deepseek-ai/DeepSeek-R1-0528-Qwen3-8B': 1, // 优先档（从标准档抽出）
  'Qwen/Qwen3-VL-8B-Thinking': 1,             // 优先档（从标准档抽出）
  'XingChenAGI/Xing4.1-Preview': 1,           // 天翼AI · 上游永久免费（含缓存）
  /* —— 硅基流动扩展（2026-12 · 价格=硅基流动标价，混合成本按入:出=3:1，倍率=round(成本÷0.236)，毛利≈60%）—— */
  /* 优先档 · 低价（混合 ¥1.1~2.25/百万） */
  'Qwen/Qwen3-Coder-30B-A3B-Instruct': 5,     // ¥0.7/¥2.8 → ¥1.225
  'Qwen/Qwen3-30B-A3B-Instruct-2507': 5,      // ¥0.7/¥2.8 → ¥1.225
  'Qwen/Qwen3-VL-30B-A3B-Instruct': 5,        // ¥0.7/¥2.8 → ¥1.225
  'Qwen/Qwen3-Omni-30B-A3B-Instruct': 5,      // ¥0.7/¥2.8 → ¥1.225
  'Qwen/Qwen3-Omni-30B-A3B-Thinking': 5,      // ¥0.7/¥2.8 → ¥1.225
  'Qwen/Qwen3.5-35B-A3B': 5,                  // ¥0.4/¥3.2 → ¥1.10
  'Qwen/Qwen3.5-9B': 6,                       // ¥0.5/¥4 → ¥1.375
  'zai-org/GLM-5.3-Flash': 6,                 // ¥0.8/¥2.8 → ¥1.30
  'Qwen/Qwen3.5-27B': 7,                      // ¥0.6/¥4.8 → ¥1.65
  'Qwen/Qwen3-32B': 7,                        // ¥1/¥4 → ¥1.75
  'Qwen/Qwen3-VL-32B-Instruct': 7,            // ¥1/¥4 → ¥1.75
  'inclusionAI/Ling-flash-2.0': 7,             // ¥1/¥4 → ¥1.75
  'THUDM/GLM-4-32B-0414': 8,                  // ¥1.89/¥1.89 → ¥1.89
  'ByteDance-Seed/Seed-OSS-36B-Instruct': 9,  // ¥1.5/¥4 → ¥2.125
  'zai-org/GLM-4.5-Air': 10,                  // ¥1/¥6 → ¥2.25
  /* 优先档 · 中价（混合 ¥3.25~6.75/百万） */
  'Qwen/Qwen3-VL-32B-Thinking': 14,           // ¥1/¥10 → ¥3.25
  'deepseek-ai/DeepSeek-V3': 15,               // ¥2/¥8 → ¥3.50
  'deepseek-ai/DeepSeek-V4.1-Flash': 15,       // 峰¥2/¥8 → ¥3.50（按峰价定，谷价更赚）
  'Qwen/Qwen3.6-35B-A3B': 17,                 // ¥1.8/¥10.8 → ¥4.05
  'deepseek-ai/DeepSeek-V3.2': 19,             // ¥4/¥6 → ¥4.50
  'deepseek-ai/DeepSeek-V4-Flash': 19,         // 峰¥3/¥9 → ¥4.50
  'Qwen/Qwen3.8-27B': 22,                     // ¥3/¥12 → ¥5.25
  'Qwen/Qwen3.6-27B': 29,                     // ¥3/¥18 → ¥6.75
  /* 旗舰档（混合 ¥6~15/百万） */
  'deepseek-ai/DeepSeek-V3.1-Terminus': 25,    // ¥4/¥12 → ¥6.00
  'deepseek-ai/DeepSeek-R1': 30,               // ¥4/¥16 → ¥7.00
  'meituan-longcat/LongCat-2.0': 37,           // ¥5/¥20 → ¥8.75
  'moonshotai/Kimi-K2.7-Code': 49,             // ¥6.5/¥27 → ¥11.625
  'Pro/moonshotai/Kimi-K2.6': 49,              // ¥6.5/¥27 → ¥11.625（Pro 专享推理通道）
  'zai-org/GLM-5.3': 55,                      // ¥8/¥28 → ¥13.00
  'zai-org/GLM-5.2': 55,                      // ¥8/¥28 → ¥13.00
  'deepseek-ai/DeepSeek-V4-Pro': 64,           // ¥12/¥24 → ¥15.00（官方直连 deepseek-v4-pro 仅 ×24，此处为备用上游）
  /* —— 天启 X1 · 旗舰专线（新体系，独立于 V 系列）——
   * 底座 GLM-5.3（硅基流动 zai-org/GLM-5.3，原 ×55），倍率 = 原模型 ×1.2 = 66；
   * 仅旗舰通道（星河/寰宇/无穷）可用；X1 为网关别名，上游收到底座模型名 */
  'X1': 66,
};
/* 档位默认倍率（新模型未在 MODEL_MULT 列出时的兜底） */
const TIER_MULT = { standard: 1, priority: 4, flagship: 8 };

function apMult(model, tier) {
  const m = MODEL_MULT[model];
  if (m) return m;
  return TIER_MULT[tier] || 1;
}

/* ---------- 套餐 → 模型通道白名单 ----------
 * 与官网套餐文案对应：星火/流萤=标准通道，曜日=+优先，星河及以上=+旗舰
 * 渠道(channels.tier)决定模型属于哪档通道，网关按 Key 套餐硬性拦截 */
const TIER_NAMES = { standard: '标准', priority: '优先', flagship: '旗舰' };
const TIER_UNLOCK = { priority: '曜日', flagship: '星河' }; // 解锁该通道的最低套餐
const PLAN_TIERS = {
  spark: ['standard'],
  firefly: ['standard'],
  sun: ['standard', 'priority'],
  galaxy: ['standard', 'priority', 'flagship'],
  universe: ['standard', 'priority', 'flagship'],
  infinite: ['standard', 'priority', 'flagship'],
};
function planTiers(planId) {
  return PLAN_TIERS[planId] || ['standard', 'priority', 'flagship'];
}

/* 备注含 x1only 标记的 Key：只能调用 ×1 免费模型（与星耀活动同一口径，但保留原套餐/额度周期） */
function isX1OnlyKey(row) {
  return /\bx1only\b/i.test(String((row && row.note) || ''));
}

/* ---------- X1 · 天启旗舰专线（新体系，独立于 V 系列） ----------
 * 主打极致性能 / 超高速 / 高并发 / 高思考；仅旗舰通道（星河及以上）可用。
 * 网关别名路由：对外模型名 X1，转发上游时换成底座模型名；倍率 = 原模型 ×1.2 */
const X1_MODEL = { id: 'X1', base: 'zai-org/GLM-5.3', tier: 'flagship' };

/* ---------- 基础工具 ---------- */

const CORS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET,POST,OPTIONS',
  'Access-Control-Allow-Headers': 'Authorization,Content-Type,X-Admin-Key',
};

function R(status, obj) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { 'content-type': 'application/json; charset=utf-8', ...CORS },
  });
}

function errR(status, message, type) {
  return R(status, { error: { message, type: type || 'gateway_error' } });
}

function pageR(html) {
  return new Response(html, { headers: { 'content-type': 'text/html; charset=utf-8' } });
}

function randomHex(n) {
  const b = crypto.getRandomValues(new Uint8Array(n));
  return [...b].map((x) => x.toString(16).padStart(2, '0')).join('');
}

function genApiKey() {
  return 'sk-tq-' + randomHex(24);
}

const CODE_ALPHABET = '23456789ABCDEFGHJKMNPQRSTUVWXYZ';
function genCode() {
  const pick = (n) =>
    [...crypto.getRandomValues(new Uint8Array(n))].map((x) => CODE_ALPHABET[x % CODE_ALPHABET.length]).join('');
  return 'TQ-' + pick(5) + '-' + pick(5) + '-' + pick(5);
}

/* ---------- 福利发放（后台按 Key 直接生效，客户端首页横幅/弹窗展示） ----------
 * reset  重置卡：已用额度归零 + 重新开始 30 天周期（一次性套餐只归零）
 * double 双倍额度：额度上限 ×2（可叠加）
 * bonus  加量额度：额度上限 + value AP
 * extend 延期卡：下次额度刷新时间顺延 + value 天（一次性套餐无周期，不能延期） */
const CARD_TYPES = {
  reset: { id: 'reset', name: '重置卡', desc: '已用额度归零，重新开始 30 天周期（一次性套餐只归零）' },
  double: { id: 'double', name: '双倍额度', desc: '额度上限翻倍（×2，可叠加）' },
  bonus: { id: 'bonus', name: '加量额度', desc: '额度上限增加指定 AP' },
  extend: { id: 'extend', name: '延期卡', desc: '下次额度刷新时间顺延指定天数' },
};
function genCardCode() {
  /* 福利记录编号：GRT-XXXXX-XXXXX-XXXXX（仅后台审计用，不再对外兑换） */
  return 'GRT-' + genCode().slice(3);
}
/* 福利汇总（供 /api/status 与 /api/grants 共用） */
function sumGrants(rows) {
  const s = { reset: 0, double: 0, bonus_ap: 0, extend_days: 0, total: 0 };
  for (const g of rows || []) {
    s.total++;
    if (g.type === 'reset') s.reset++;
    else if (g.type === 'double') s.double++;
    else if (g.type === 'bonus') s.bonus_ap += parseInt(g.value, 10) || 0;
    else if (g.type === 'extend') s.extend_days += parseInt(g.value, 10) || 0;
  }
  return s;
}

async function sha256(s) {
  const d = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s));
  return [...new Uint8Array(d)].map((b) => b.toString(16).padStart(2, '0')).join('');
}

/* 粗略估算 token 数（流式响应无 usage 字段时的兜底方案） */
function estimateTokens(text) {
  if (!text) return 0;
  let cjk = 0;
  let other = 0;
  for (const ch of text) {
    if (/[\u2E80-\u9FFF\uF900-\uFAFF\uFF00-\uFFEF]/.test(ch)) cjk++;
    else other++;
  }
  return Math.ceil((cjk * 1.2 + other / 4) * 1.1);
}

/* ---------- 数据库 ---------- */

let __inited = false;
async function ensureInit(env) {
  if (__inited) return;
  const db = env.DB;
  await db.batch([
    db.prepare('CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL)'),
    db.prepare(
      'CREATE TABLE IF NOT EXISTS codes (code TEXT PRIMARY KEY, plan TEXT NOT NULL, used INTEGER DEFAULT 0, created_at INTEGER, redeemed_at INTEGER, redeemed_key TEXT)'
    ),
    db.prepare(
      "CREATE TABLE IF NOT EXISTS keys (key TEXT PRIMARY KEY, plan TEXT NOT NULL, quota_month INTEGER NOT NULL, used INTEGER DEFAULT 0, period_start INTEGER NOT NULL, created_at INTEGER, status TEXT DEFAULT 'active', note TEXT DEFAULT '')"
    ),
    db.prepare(
      "CREATE TABLE IF NOT EXISTS channels (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, base_url TEXT, api_key TEXT, models TEXT, tier TEXT DEFAULT 'standard', enabled INTEGER DEFAULT 1)"
    ),
    db.prepare(
      "CREATE TABLE IF NOT EXISTS orders (order_no TEXT PRIMARY KEY, plan TEXT NOT NULL, price TEXT DEFAULT '', contact TEXT DEFAULT '', note TEXT DEFAULT '', status TEXT DEFAULT 'pending', created_at INTEGER, done_at INTEGER, key TEXT DEFAULT '')"
    ),
    db.prepare(
      'CREATE TABLE IF NOT EXISTS visits (day TEXT NOT NULL, ip TEXT NOT NULL, ts INTEGER NOT NULL, path TEXT DEFAULT \'\', ref TEXT DEFAULT \'\')'
    ),
    db.prepare(
      "CREATE TABLE IF NOT EXISTS applies (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, contact TEXT NOT NULL, platform TEXT NOT NULL, note TEXT DEFAULT '', status TEXT DEFAULT 'pending', code TEXT DEFAULT '', created_at INTEGER, done_at INTEGER)"
    ),
    db.prepare(
      "CREATE TABLE IF NOT EXISTS cards (code TEXT PRIMARY KEY, type TEXT NOT NULL, value INTEGER DEFAULT 0, used INTEGER DEFAULT 0, created_at INTEGER, used_at INTEGER, used_by TEXT DEFAULT '', seen INTEGER DEFAULT 0, seen_at INTEGER)"
    ),
  ]);
  /* 兼容旧库：cards 缺 seen/seen_at 列时自动补上（福利发放 → 客户端弹窗已读标记） */
  try {
    const ccols = await db.prepare('PRAGMA table_info(cards)').all();
    const cnames = (ccols.results || []).map((c) => c.name);
    if (cnames.length && !cnames.includes('seen')) {
      await db.prepare('ALTER TABLE cards ADD COLUMN seen INTEGER DEFAULT 0').run();
    }
    if (cnames.length && !cnames.includes('seen_at')) {
      await db.prepare('ALTER TABLE cards ADD COLUMN seen_at INTEGER').run();
    }
  } catch {}
  /* 兼容旧库：channels 缺 tier 列时自动补上 */
  try {
    const cols = await db.prepare('PRAGMA table_info(channels)').all();
    if (!(cols.results || []).some((c) => c.name === 'tier')) {
      await db.prepare("ALTER TABLE channels ADD COLUMN tier TEXT DEFAULT 'standard'").run();
    }
  } catch {}
  /* 兼容旧库：visits 缺 path/ref 列时自动补上 */
  try {
    const vcols = await db.prepare('PRAGMA table_info(visits)').all();
    if (!(vcols.results || []).some((c) => c.name === 'path')) {
      await db.prepare("ALTER TABLE visits ADD COLUMN path TEXT DEFAULT ''").run();
    }
    if (!(vcols.results || []).some((c) => c.name === 'ref')) {
      await db.prepare("ALTER TABLE visits ADD COLUMN ref TEXT DEFAULT ''").run();
    }
  } catch {}
  __inited = true;
}

/* ---------- 访问统计（PV/UV，IP 仅存哈希不存明文） ---------- */
function __ipHash(ip) {
  let h = 0x811c9dc5;
  for (let i = 0; i < ip.length; i++) h = Math.imul(h ^ ip.charCodeAt(i), 0x01000193);
  return (h >>> 0).toString(16);
}
function __dayCN(offsetDays) {
  const d = new Date(Date.now() + 8 * 3600e3 - (offsetDays || 0) * 86400e3);
  return d.toISOString().slice(0, 10);
}
async function trackVisit(env, request) {
  try {
    const ip =
      request.headers.get('x-track-ip') ||
      request.headers.get('cf-connecting-ip') ||
      '0.0.0.0';
    const u = new URL(request.url);
    const path = String(u.searchParams.get('p') || (u.pathname !== '/api/track' ? u.pathname : '')).slice(0, 120);
    const ref = String(u.searchParams.get('r') || request.headers.get('referer') || '').slice(0, 160);
    await env.DB.prepare('INSERT INTO visits (day, ip, ts, path, ref) VALUES (?,?,?,?,?)').bind(
      __dayCN(0), __ipHash(ip), Date.now(), path, ref
    ).run();
  } catch {}
}

async function getSettings(env) {
  const row = await env.DB.prepare("SELECT v FROM meta WHERE k='settings'").first();
  if (!row) return {};
  try { return JSON.parse(row.v); } catch { return {}; }
}

async function setSettings(env, obj) {
  await env.DB.prepare(
    "INSERT INTO meta (k, v) VALUES ('settings', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v"
  ).bind(JSON.stringify(obj)).run();
}

/* ---------- 门户页面 ---------- */

function layout(title, active, body) {
  const nav = [
    ['/', '首页', 'home'],
    ['/register', '免费注册', 'register'],
    ['/subscribe', '订阅', 'subscribe'],
    ['/order', '下单', 'order'],
    ['/redeem', '兑换', 'redeem'],
    ['/status', '额度', 'status'],
    ['/docs', '文档', 'docs'],
  ]
    .map((n) => '<a href="' + n[0] + '" class="' + (active === n[2] ? 'on' : '') + '">' + n[1] + '</a>')
    .join('');

  return pageR(
    '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">' +
    '<meta name="viewport" content="width=device-width, initial-scale=1.0">' +
    '<title>' + title + ' · 天启 API</title>' +
    '<link rel="icon" href="https://mimocodeultaspeed.github.io/tianqi/favicon.ico">' +
    '<style>' +
    ':root{--bg:#04060f;--card:rgba(255,255,255,.03);--bd:rgba(255,255,255,.1);--tx:#f2f5ff;--t2:rgba(242,245,255,.66);--t3:rgba(242,245,255,.4);--grad:linear-gradient(120deg,#5b8cff,#9d7bff,#4fe3ff);--mono:"Space Grotesk",Consolas,monospace}' +
    '*{margin:0;padding:0;box-sizing:border-box}html{scroll-behavior:smooth}' +
    'body{font-family:"Noto Sans SC","PingFang SC","Microsoft YaHei",sans-serif;background:var(--bg);color:var(--tx);line-height:1.8;-webkit-font-smoothing:antialiased;overflow-x:hidden}' +
    'body::before{content:"";position:fixed;inset:0;z-index:-1;background:radial-gradient(1100px 700px at 78% -8%,rgba(91,140,255,.14),transparent 60%),radial-gradient(900px 650px at 8% 108%,rgba(157,123,255,.1),transparent 60%)}' +
    'a{color:inherit;text-decoration:none}ul{list-style:none}button{font-family:inherit;cursor:pointer;border:none;background:none;color:inherit}' +
    '.wrap{width:min(980px,92%);margin:0 auto}' +
    'header{position:sticky;top:0;z-index:10;backdrop-filter:blur(14px);background:rgba(4,6,15,.75);border-bottom:1px solid var(--bd)}' +
    '.hbar{display:flex;align-items:center;gap:28px;padding:14px 0}' +
    '.brand{display:flex;align-items:center;gap:10px;font-weight:900}' +
    '.bi{width:34px;height:34px;border-radius:10px;background:var(--grad);display:flex;align-items:center;justify-content:center;font-size:1.05rem}' +
    '.bt em{font-style:normal;font-size:.8rem;letter-spacing:.14em;color:var(--t3);margin-left:6px}' +
    'nav{display:flex;gap:22px;margin-left:auto}' +
    'nav a{font-size:.92rem;color:var(--t2);padding:4px 2px}' +
    'nav a.on,nav a:hover{color:var(--tx)}' +
    '.hero{padding:86px 0 30px;text-align:center}' +
    '.hero h1{font-size:clamp(2rem,5.5vw,3.2rem);font-weight:900;line-height:1.25}' +
    '.hero .en{font-family:var(--mono);font-size:.78rem;letter-spacing:.34em;color:var(--t3);margin-top:12px}' +
    '.grad{background:var(--grad);-webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent}' +
    '.sect{padding:46px 0 90px}' +
    '.card{border:1px solid var(--bd);border-radius:10px;background:var(--card);padding:26px}' +
    '.grid2{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:16px}' +
    '.grid3{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:16px}' +
    '.k{font-family:var(--mono);font-size:.82rem;letter-spacing:.2em;color:var(--t3)}' +
    'h2.st{font-size:1.5rem;font-weight:900;margin:10px 0 26px}' +
    '.btn{display:inline-flex;align-items:center;justify-content:center;gap:.4em;border-radius:999px;font-weight:500;transition:all .25s;white-space:nowrap}' +
    '.btn-s{background:var(--grad);color:#fff;box-shadow:0 10px 30px rgba(107,122,255,.3)}' +
    '.btn-s:hover{transform:translateY(-2px);box-shadow:0 14px 38px rgba(107,122,255,.42)}' +
    '.btn-g{border:1px solid rgba(255,255,255,.22);color:var(--tx)}' +
    '.btn-g:hover{background:rgba(255,255,255,.07)}' +
    '.btn-lg{padding:.9em 2.1em;font-size:1rem}' +
    'input,select,textarea{width:100%;background:rgba(255,255,255,.04);border:1px solid var(--bd);border-radius:9px;color:var(--tx);padding:12px 16px;font-family:inherit;font-size:.95rem;outline:none}' +
    'input:focus,textarea:focus,select:focus{border-color:rgba(91,140,255,.6)}' +
    'label{display:block;font-size:.84rem;color:var(--t2);margin:16px 0 7px}' +
    'table{width:100%;border-collapse:collapse;font-size:.88rem}' +
    'th{text-align:left;font-weight:700;color:var(--t3);font-size:.78rem;letter-spacing:.12em;padding:10px 12px;border-bottom:1px solid var(--bd)}' +
    'td{padding:11px 12px;border-bottom:1px solid rgba(255,255,255,.06);color:var(--t2);word-break:break-all}' +
    '.mono{font-family:var(--mono)}' +
    '.tag{display:inline-block;font-size:.72rem;padding:2px 10px;border-radius:999px;border:1px solid var(--bd);color:var(--t2);margin-right:6px}' +
    '.ok{color:#57e0ae}.bad{color:#ff8080}.warn{color:#ffc46b}' +
    '.note{font-size:.82rem;color:var(--t3)}' +
    '.pre{background:rgba(0,0,0,.35);border:1px solid var(--bd);border-radius:9px;padding:16px;font-family:var(--mono);font-size:.82rem;overflow-x:auto;line-height:1.7;white-space:pre-wrap;color:rgba(242,245,255,.85)}' +
    '.bar{height:9px;border-radius:999px;background:rgba(255,255,255,.08);overflow:hidden;margin:8px 0}' +
    '.bar i{display:block;height:100%;border-radius:999px;background:var(--grad)}' +
    'footer{border-top:1px solid var(--bd);padding:26px 0;text-align:center;font-size:.8rem;color:var(--t3)}' +
    '@media(max-width:640px){nav{gap:14px}nav a{font-size:.85rem}}' +
    '</style></head><body>' +
    '<header><div class="wrap hbar"><a class="brand" href="/"><span class="bi">天</span><span class="bt">天启<em>API</em></span></a><nav>' + nav + '</nav></div></header>' +
    body +
    '<footer><div class="wrap">© 2026 天启 TianQi · 聚合类 API 平台 · TIANQI API GATEWAY</div></footer>' +
    '</body></html>'
  );
}

function pageHome(request) {
  return layout('首页', 'home',
    '<div class="wrap"><section class="hero">' +
    '<p class="k">TIANQI API GATEWAY</p>' +
    '<h1>一个 Key，<span class="grad">直连所有大模型</span></h1>' +
    '<p class="hero .en" style="font-size:.78rem;letter-spacing:.3em;color:var(--t3);margin-top:12px">ONE KEY · ALL MODELS · FROM A SPARK TO THE INFINITE</p>' +
    '<div style="display:flex;gap:14px;justify-content:center;flex-wrap:wrap;margin-top:36px">' +
    '<a class="btn btn-s btn-lg" href="/subscribe">立即订阅 →</a>' +
    '<a class="btn btn-g btn-lg" href="/redeem">兑换 API Key</a>' +
    '</div></section>' +
    '<section class="sect grid3">' +
    '<a class="card" href="/subscribe"><p class="k">01 / SUBSCRIBE</p><h3 style="margin:8px 0">订阅套餐</h3><p class="note">从星火到无穷，六档额度任选，扫码即订</p></a>' +
    '<a class="card" href="/redeem"><p class="k">02 / REDEEM</p><h3 style="margin:8px 0">兑换 Key</h3><p class="note">输入兑换码，立即获得 API Key 与当月额度</p></a>' +
    '<a class="card" href="/status"><p class="k">03 / STATUS</p><h3 style="margin:8px 0">额度查询</h3><p class="note">输入 Key 查看剩余额度与刷新时间</p></a>' +
    '</section>' +
    '<section class="sect grid3" style="padding-top:0">' +
    '<a class="card" href="/docs"><p class="k">04 / DOCS</p><h3 style="margin:8px 0">API 文档</h3><p class="note">OpenAI 兼容接口，天启软件直接填入即用</p></a>' +
    '<a class="card" href="/status"><p class="k">05 / MODELS</p><h3 style="margin:8px 0">模型聚合</h3><p class="note">MiMo / DeepSeek / 通义千问…持续接入中</p></a>' +
    '<a class="card" href="/subscribe"><p class="k">06 / FREE</p><h3 style="margin:8px 0">星火免费档</h3><p class="note">每月 100AP 免费额度，零成本上手</p></a>' +
    '</section></div>'
  );
}

function pageSubscribe(env, settings) {
  const rows = Object.values(PLANS).filter((p) => !p.hidden).map((p) =>
    '<tr><td style="color:var(--tx);font-weight:700">' + p.name + ' ' + (p.id === 'spark' ? '<span class="tag" style="border-color:rgba(52,211,153,.4);color:#57e0ae">Free</span>' : '') + '</td>' +
    '<td class="mono">¥' + p.price + '/月</td>' +
    '<td class="mono">' + p.ap + 'AP <span class="note">(' + apToTokens(p.ap) + ' tokens)</span></td>' +
    '</tr>'
  ).join('');

  const wechat = settings.wechatQr ? '<img src="' + settings.wechatQr + '" alt="微信收款码">' : '<div class="qrbox">微信收款码<small>待配置</small></div>';
  const alipay = settings.alipayQr ? '<img src="' + settings.alipayQr + '" alt="支付宝收款码">' : '<div class="qrbox">支付宝收款码<small>待配置</small></div>';

  return layout('订阅', 'subscribe',
    '<div class="wrap"><section class="hero">' +
    '<p class="k">SUBSCRIBE</p>' +
    '<h1>从一点星火，<span class="grad">到浩瀚无穷</span></h1>' +
    '</section>' +
    '<section class="sect">' +
    '<div class="card"><h2 class="st">套餐一览</h2>' +
    '<table><tr><th>套餐</th><th>价格</th><th>每月额度</th></tr>' + rows + '</table>' +
    '<p class="note" style="margin-top:14px">* 1AP = 100,000 tokens（10 万 tokens），额度每 30 天自动刷新。' +
    '<b>每个模型有专属扣费倍率</b>：免费模型（GLM-4.7-Flash、Qwen3-8B 等 16 款）一律 ×1，1 token 扣 1 token；' +
    '付费模型按上游进货成本单独定比（×5 起，最高 ×100），每款倍率见「API 文档」页模型列表或 /v1/models 的 multiplier 字段。</p></div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">订阅四步走</h2>' +
    '<div class="grid3">' +
    '<div class="card"><p class="k">01</p><p>扫码支付对应档位金额</p></div>' +
    '<div class="card"><p class="k">02</p><p>到「下单」页提交订单（选套餐 + 联系方式）</p></div>' +
    '<div class="card"><p class="k">03</p><p>管理员确认收款，系统<b>自动发 Key</b></p></div>' +
    '<div class="card"><p class="k">04</p><p>凭订单号在「下单」页领取 Key，填入天启软件即用</p></div>' +
    '</div></div>' +
    '<div class="card" style="margin-top:16px;text-align:center"><h2 class="st">扫码支付</h2>' +
    '<div style="display:flex;gap:26px;justify-content:center;flex-wrap:wrap">' +
    '<div class="qrcol">' + wechat + '<p class="note" style="margin-top:10px">微信支付</p></div>' +
    '<div class="qrcol">' + alipay + '<p class="note" style="margin-top:10px">支付宝</p></div>' +
    '</div>' +
    (settings.contact ? '<p class="note" style="margin-top:18px">客服联系：' + settings.contact + '</p>' : '<p class="note" style="margin-top:18px">客服联系方式即将公布</p>') +
    '<p style="margin-top:18px"><a class="btn btn-s btn-lg" href="/order">去下单页提交订单 →</a></p>' +
    '<style>.qrbox{width:160px;height:160px;border:1px dashed rgba(255,255,255,.22);border-radius:10px;display:flex;flex-direction:column;align-items:center;justify-content:center;color:var(--t3);font-size:.85rem}.qrcol{display:flex;flex-direction:column;align-items:center}.qrcol img{width:160px;height:160px;border-radius:10px;border:1px solid var(--bd)}</style>' +
    '</div></section></div>'
  );
}

function pageRedeem() {
  return layout('兑换', 'redeem',
    '<div class="wrap"><section class="hero">' +
    '<p class="k">REDEEM</p>' +
    '<h1>兑换码 → <span class="grad">API Key</span></h1>' +
    '<p class="note" style="margin-top:12px">输入客服发给你的兑换码，立即生成你的专属 API Key</p>' +
    '</section>' +
    '<section class="sect" style="max-width:620px">' +
    '<div class="card">' +
    '<label>兑换码（形如 TQ-XXXXX-XXXXX-XXXXX）</label>' +
    '<input id="code" placeholder="TQ-XXXXX-XXXXX-XXXXX" autocomplete="off">' +
    '<button class="btn btn-s btn-lg" id="btn" style="width:100%;margin-top:18px">立即兑换</button>' +
    '<div id="out" style="margin-top:20px"></div>' +
    '</div>' +
    '<p class="note" style="text-align:center;margin-top:16px">兑换后请妥善保管 Key · 每个兑换码只能用一次 · <a href="/docs" style="text-decoration:underline">怎么用？看文档</a></p>' +
    '</section></div>' +
    '<script>' +
    'document.getElementById("btn").addEventListener("click", function(){' +
    'var out=document.getElementById("out"),code=document.getElementById("code").value.trim().toUpperCase();' +
    'if(!code){out.innerHTML="<p class=warn>请输入兑换码</p>";return}' +
    'out.innerHTML="<p class=note>兑换中…</p>";' +
    'fetch("/api/redeem",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({code:code})})' +
    '.then(function(r){return r.json().then(function(j){return {s:r.status,j:j}})})' +
    '.then(function(x){' +
    'if(x.s!==200){out.innerHTML="<p class=bad>✕ "+(x.j&&x.j.error?x.j.error.message:"兑换失败")+"</p>";return}' +
    'var d=x.j;' +
    'out.innerHTML="<p class=k style=letter-spacing:.2em>CONGRATULATIONS · 兑换成功</p>"+' +
    '"<p style=margin:6px 0 2px>套餐：<b>"+d.plan_name+"</b>（"+d.plan_en+"）· 每月 "+d.quota_ap+"AP</p>"+' +
    '"<div class=pre id=keybox>"+d.key+"</div>"+' +
    '"<button class=btn id=copybtn style=margin-top:14px;border:1px solid rgba(255,255,255,.22);border-radius:999px;padding:.6em 1.8em>复制 Key</button>"+' +
    '"<p class=note style=margin-top:14px>下一步：天启软件「API 接入」→ 外部 OpenAI 兼容 → 地址填 <b>"+location.origin+"</b> → 粘贴此 Key → 填模型名（见<a href=/docs style=text-decoration:underline>文档</a>）</p>";' +
    'document.getElementById("copybtn").addEventListener("click",function(){' +
    'var t=document.createElement("textarea");t.value=d.key;document.body.appendChild(t);t.select();try{document.execCommand("copy")}catch(e){}t.remove();this.innerText="已复制 ✓";' +
    '});' +
    '});' +
    '});' +
    '</script>'
  );
}

function pageOrder(env, settings) {
  const paidPlans = Object.values(PLANS)
    .filter((p) => p.id !== 'spark' && !p.hidden)
    .map((p) => '<option value="' + p.id + '">' + p.name + ' · ¥' + p.price + '/月 · ' + p.ap + 'AP（' + apToTokens(p.ap) + '）</option>')
    .join('');
  const wechat = settings.wechatQr ? '<img src="' + settings.wechatQr + '" alt="微信收款码">' : '<div class="qrbox">微信收款码<small>管理员后台上传后显示</small></div>';
  const alipay = settings.alipayQr ? '<img src="' + settings.alipayQr + '" alt="支付宝收款码">' : '<div class="qrbox">支付宝收款码<small>管理员后台上传后显示</small></div>';

  return layout('下单', 'order',
    '<div class="wrap"><section class="hero">' +
    '<p class="k">ORDER</p>' +
    '<h1>下单 · <span class="grad">自动发 Key</span></h1>' +
    '<p class="note" style="margin-top:12px">扫码支付 → 提交订单 → 管理员确认 → 自动发 Key → 凭订单号随时找回</p>' +
    (settings.contact ? '<p class="note" style="margin-top:8px">客服联系：' + settings.contact + '</p>' : '') +
    '</section>' +
    '<section class="sect grid2" style="align-items:start">' +
    '<div class="card"><h2 class="st">① 提交订单</h2>' +
    '<label>套餐</label><select id="oplan">' + paidPlans + '</select>' +
    '<div style="display:flex;gap:20px;justify-content:center;margin-top:18px;flex-wrap:wrap">' +
    '<div class="qrcol">' + wechat + '<p class="note" style="margin-top:8px">微信支付</p></div>' +
    '<div class="qrcol">' + alipay + '<p class="note" style="margin-top:8px">支付宝</p></div>' +
    '</div>' +
    '<label>你的联系方式（微信 / QQ / 邮箱，用于对账）</label><input id="ocontact" placeholder="如 wxid_xxx 或 you@qq.com">' +
    '<label>备注（可选：付款金额、留言）</label><input id="onote" placeholder="如 已付 26.8">' +
    '<button class="btn btn-s btn-lg" id="obtn" style="width:100%;margin-top:18px">我已扫码付款，提交订单</button>' +
    '<div id="oout" style="margin-top:16px"></div>' +
    '</div>' +
    '<div class="card"><h2 class="st">② 订单找回 / 领 Key</h2>' +
    '<label>订单号（形如 TQO-XXXXX-XXXXX）</label><input id="olno" placeholder="TQO-XXXXX-XXXXX" autocomplete="off">' +
    '<button class="btn btn-s btn-lg" id="lbtn" style="width:100%;margin-top:18px">查询订单 / 领取 Key</button>' +
    '<div id="lout" style="margin-top:16px"></div>' +
    '<p class="note" style="margin-top:16px">管理员确认收款后这里直接显示 API Key；也可用 <a href="/redeem" style="text-decoration:underline">兑换码</a> 兑换。天启软件接入见 <a href="/docs" style="text-decoration:underline">文档</a>。</p>' +
    '</div></section></div>' +
    '<style>.qrbox{width:150px;height:150px;border:1px dashed rgba(255,255,255,.22);border-radius:10px;display:flex;flex-direction:column;align-items:center;justify-content:center;color:var(--t3);font-size:.82rem;text-align:center;padding:8px}.qrcol img{width:150px;height:150px;border-radius:10px;border:1px solid var(--bd)}</style>' +
    '<script>' +
    'function $(id){return document.getElementById(id)}' +
    'function copyTxt(t,btn){var ta=document.createElement("textarea");ta.value=t;document.body.appendChild(ta);ta.select();try{document.execCommand("copy")}catch(e){}ta.remove();if(btn){btn.innerText="已复制 ✓"}}' +
    '$("obtn").addEventListener("click",function(){' +
    'var plan=$("oplan").value,contact=$("ocontact").value.trim(),note=$("onote").value.trim(),out=$("oout");' +
    'if(!contact){out.innerHTML="<p class=warn>请填联系方式（对账用）</p>";return}' +
    'out.innerHTML="<p class=note>提交中…</p>";' +
    'fetch("/api/order",{method:"POST",headers:{"content-type":"application/json"},body:JSON.stringify({plan:plan,contact:contact,note:note})})' +
    '.then(function(r){return r.json().then(function(j){return{s:r.status,j:j}})})' +
    '.then(function(x){' +
    'if(x.s!==200){out.innerHTML="<p class=bad>✕ "+(x.j&&x.j.error?x.j.error.message:"提交失败")+"</p>";return}' +
    'var d=x.j;' +
    'out.innerHTML="<p class=k style=letter-spacing:.2em>ORDER CREATED · 订单已创建</p>"+' +
    '"<div class=pre>订单号："+d.order_no+"</div>"+' +
    '"<button class=btn id=ocopy style=margin-top:12px;border:1px solid rgba(255,255,255,.22);border-radius:999px;padding:.6em 1.8em>复制订单号</button>"+' +
    '"<p class=note style=margin-top:12px>请保存好订单号！管理员确认收款后，用它在右侧查询并领取 API Key。</p>";' +
    '$("ocopy").addEventListener("click",function(){copyTxt(d.order_no,this)});' +
    '}).catch(function(){out.innerHTML="<p class=bad>网络错误，请重试</p>"});' +
    '});' +
    '$("lbtn").addEventListener("click",function(){' +
    'var no=$("olno").value.trim().toUpperCase(),out=$("lout");' +
    'if(!no){out.innerHTML="<p class=warn>请输入订单号</p>";return}' +
    'out.innerHTML="<p class=note>查询中…</p>";' +
    'fetch("/api/order?no="+encodeURIComponent(no))' +
    '.then(function(r){return r.json().then(function(j){return{s:r.status,j:j}})})' +
    '.then(function(x){' +
    'if(x.s!==200){out.innerHTML="<p class=bad>✕ "+(x.j&&x.j.error?x.j.error.message:"查询失败")+"</p>";return}' +
    'var d=x.j,stTxt=d.status==="pending"?"<b class=warn>待管理员确认</b>":d.status==="paid"?"<b class=ok>已确认 · 已发 Key</b>":"<b class=bad>已拒绝（请联系客服）</b>";' +
    'var h="<p>套餐：<b>"+d.plan_name+"</b> · 金额：¥"+d.price+"</p><p>状态："+stTxt+"</p><p class=note>提交时间："+new Date(d.created_at).toLocaleString()+"</p>";' +
    'if(d.status==="paid"&&d.key){h+="<div class=pre>"+d.key+"</div><button class=btn id=kcopy style=margin-top:12px;border:1px solid rgba(255,255,255,.22);border-radius:999px;padding:.6em 1.8em>复制 Key</button>"}' +
    'out.innerHTML=h;' +
    'if(d.status==="paid"&&d.key){$("kcopy").addEventListener("click",function(){copyTxt(d.key,this)})}' +
    '}).catch(function(){out.innerHTML="<p class=bad>网络错误，请重试</p>"});' +
    '});' +
    '</script>'
  );
}

function pageRegister() {
  return layout('注册', 'register',
    '<div class="wrap"><section class="hero">' +
    '<p class="k">REGISTER · 免费注册</p>' +
    '<h1>注册即领 <span class="grad">100AP</span><br>每月刷新的免费额度</h1>' +
    '<p class="sub">100AP = 1000 万 tokens · 16 个 ×1 免费模型随便用 · 不绑卡、每月自动重置</p>' +
    '</section>' +
    '<section class="sect"><div class="card">' +
    '<h2 class="st">一键领取</h2>' +
    '<p class="note" style="margin-bottom:14px">无需填任何信息，点一下立即生成你的专属 Key（每设备每天限领 1 次）。</p>' +
    '<button class="btn btn-s btn-lg" id="reggo" style="width:100%">🚀 免费领取星火 Key</button>' +
    '<div id="regout" style="margin-top:16px"></div>' +
    '<div id="regnext" style="display:none;margin-top:18px">' +
    '<h2 class="st" style="margin-top:6px">拿到 Key 后，三步开跑</h2>' +
    '<ol style="padding-left:1.3em;line-height:2;color:var(--t2)">' +
    '<li><b>复制上面的 Key</b>（形如 <span class="mono">sk-tq-…</span>，就是你的额度，别泄露）</li>' +
    '<li>下载桌面端 → 左侧「API 接入」→ 选「外部 OpenAI 兼容」</li>' +
    '<li>接口地址填 <span class="mono">https://api.tianqi-agent.com</span>，粘贴 Key，选模型，保存即用</li>' +
    '</ol>' +
    '<div style="display:flex;gap:10px;flex-wrap:wrap;margin-top:14px">' +
    '<a class="btn btn-g" href="https://github.com/MimoCodeUltaspeed/tianqi/releases/latest">下载桌面端 ↓</a>' +
    '<a class="btn btn-g" href="/docs">查看 API 文档</a>' +
    '<a class="btn btn-g" href="/status">查询额度</a>' +
    '</div></div>' +
    '</div>' +
    '<p class="note" style="text-align:center;margin-top:14px">只想用网页试试？<a href="/docs" style="text-decoration:underline">三行代码接入 API</a> · ' +
    '<a href="/xingyao" style="text-decoration:underline">星耀计划送 1 亿 tokens</a></p>' +
    '</section></div>' +
    '<script>' +
    'var $=function(i){return document.getElementById(i)};' +
    '$("reggo").addEventListener("click",function(){' +
    'var b=this;b.disabled=true;b.textContent="生成中…";' +
    'fetch("/api/register",{method:"POST"}).then(function(r){return r.json().then(function(j){return{s:r.status,j:j}})})' +
    '.then(function(x){' +
    'if(x.s!==200){b.disabled=false;b.textContent="🚀 免费领取星火 Key";$(' +
    '"regout").innerHTML="<p class=bad>✕ "+(x.j&&x.j.error?x.j.error.message:"领取失败，请稍后再试")+"</p>";return}' +
    'var d=x.j;' +
    'b.textContent="✅ 已领取";' +
    '$("regout").innerHTML="<p class=ok>领取成功！你的 Key（100AP / 月，仅限免费模型）：</p>"+' +
    '"<div class=pre>"+d.key+"</div>"+' +
    '"<button class=btn id=kcopy style=margin-top:12px;border:1px solid rgba(255,255,255,.22);border-radius:999px;padding:.6em 1.8em>复制 Key</button>";' +
    '$("regnext").style.display="block";' +
    '$("kcopy").addEventListener("click",function(){copyTxt(d.key,this)});' +
    '}).catch(function(){b.disabled=false;b.textContent="🚀 免费领取星火 Key";$(' +
    '"regout").innerHTML="<p class=bad>网络错误，请重试</p>"})' +
    '});' +
    '</script>'
  );
}

function pageStatus() {
  return layout('额度', 'status',
    '<div class="wrap"><section class="hero">' +
    '<p class="k">STATUS</p>' +
    '<h1>我的<span class="grad">额度</span></h1>' +
    '<p class="note" style="margin-top:12px">输入你的 API Key，查询剩余额度与刷新时间</p>' +
    '</section>' +
    '<section class="sect" style="max-width:620px">' +
    '<div class="card">' +
    '<label>API Key（sk-tq-…）</label>' +
    '<input id="key" placeholder="sk-tq-..." autocomplete="off">' +
    '<button class="btn btn-s btn-lg" id="btn" style="width:100%;margin-top:18px">查询额度</button>' +
    '<div id="out" style="margin-top:20px"></div>' +
    '</div></section></div>' +
    '<script>' +
    'document.getElementById("btn").addEventListener("click",function(){' +
    'var out=document.getElementById("out"),k=document.getElementById("key").value.trim();' +
    'if(!k){out.innerHTML="<p class=warn>请输入 Key</p>";return}' +
    'out.innerHTML="<p class=note>查询中…</p>";' +
    'fetch("/api/status?key="+encodeURIComponent(k)).then(function(r){return r.json().then(function(j){return{s:r.status,j:j}})})' +
    '.then(function(x){' +
    'if(x.s!==200){out.innerHTML="<p class=bad>✕ "+(x.j&&x.j.error?x.j.error.message:"查询失败")+"</p>";return}' +
    'var d=x.j, pct=Math.min(100,Math.round(d.used/d.quota*100));' +
    'out.innerHTML="<p>套餐：<b>"+d.plan_name+"</b>（"+d.plan_en+"）· 状态：<b class="+(d.status==="active"?"ok>正常":"bad>已停用")+"</b></p>"+' +
    '"<div class=bar><i style=width:"+pct+"%></i></div>"+' +
    '"<p class=note>"+(d.once?"已用 ":"本月已用 ")+(d.used/100000).toFixed(3)+"AP / 共 "+d.quota_ap+"AP（"+pct+"%）</p>"+' +
    '"<p class=note>"+(d.once?"星耀计划一次性额度 · 用完为止，不自动刷新":"额度刷新："+new Date(d.resets_at).toLocaleString())+"</p>";' +
    '});' +
    '});' +
    '</script>'
  );
}

function pageDocs(request) {
  const origin = new URL(request.url).origin;
  return layout('文档', 'docs',
    '<div class="wrap"><section class="hero">' +
    '<p class="k">DOCS</p>' +
    '<h1>API <span class="grad">接入文档</span></h1>' +
    '<p class="note" style="margin-top:12px">OpenAI 兼容接口 · 天启软件 / 任何 OpenAI 客户端均可直接使用</p>' +
    '</section>' +
    '<section class="sect">' +
    '<div class="card"><h2 class="st">接入信息</h2>' +
    '<label>API 地址（Base URL）</label><div class="pre">' + origin + '</div>' +
    '<p class="note" style="margin-top:6px">天启软件里填的「接口地址」就是上面这个（不带 /v1 也能用，网关自动兼容）。</p>' +
    '<label>API Key</label><div class="pre">sk-tq-xxxxxxxx（兑换页获取，Authorization: Bearer &lt;Key&gt;）</div>' +
    '<label>模型列表（动态）</label><div class="pre" id="models">加载中…</div>' +
    '</div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">天启软件接入（3 步）</h2>' +
    '<div class="grid3">' +
    '<div class="card"><p class="k">01</p><p>打开天启 → 左侧「API 接入」→ 选「外部 OpenAI 兼容」</p></div>' +
    '<div class="card"><p class="k">02</p><p>接口地址填 <b>' + origin + '</b>，Key 粘贴你的 sk-tq-…，模型名从上方列表选</p></div>' +
    '<div class="card"><p class="k">03</p><p>保存即可使用，额度在本站「额度」页实时可查</p></div>' +
    '</div></div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">cURL 示例</h2>' +
    '<div class="pre">curl ' + origin + '/v1/chat/completions \\\n' +
    '  -H "Authorization: Bearer sk-tq-xxxx" \\\n' +
    '  -H "Content-Type: application/json" \\\n' +
    '  -d \'{\n' +
    '    "model": "GLM-4.7-Flash",\n' +
    '    "messages": [{"role": "user", "content": "你好"}]\n' +
    '  }\'' +
    '</div>' +
    '<p class="note" style="margin-top:10px">额度规则：1AP = 10 万 tokens；<b>每个模型有专属扣费倍率</b>（免费模型一律 ×1，付费模型按上游成本 ×5~×100，见上方模型列表与 /v1/models 的 multiplier 字段）；按实际用量计量（流式响应按字符估算，略有浮动）；每 30 天自动重置。模型通道按套餐开放：星火/流萤=标准，曜日=+优先，星河及以上=全部（含 X1 旗舰专线 ×66）。</p>' +
    '</div>' +
    '</section></div>' +
    '<script>fetch("/v1/models").then(function(r){return r.json()}).then(function(j){' +
    'var el=document.getElementById("models");' +
    'if(j&&j.data&&j.data.length){el.innerText=j.data.map(function(m){return m.id+" ×"+(m.multiplier||1)}).join("  ·  ")}else{el.innerText="暂无模型（管理员尚未配置上游渠道）"}' +
    '});</script>'
  );
}

function pageAdmin() {
  return layout('管理', 'admin',
    '<div class="wrap"><section class="hero" style="padding-bottom:10px">' +
    '<p class="k">ADMIN CONSOLE</p>' +
    '<h1>管理<span class="grad">后台</span></h1>' +
    '</section>' +
    '<section class="sect" style="max-width:860px">' +
    '<div class="card" id="loginCard">' +
    '<label>管理密钥（Admin Key）</label>' +
    '<input id="akey" type="password" placeholder="首次访问请先设置一个管理密钥（至少 8 位）">' +
    '<button class="btn btn-s btn-lg" id="abtn" style="width:100%;margin-top:16px">进入后台 / 首次初始化</button>' +
    '<p class="note" style="margin-top:12px" id="lhint">首次访问：输入你想设置的管理密钥并点击，即完成初始化；之后每次用同一密钥登录。</p>' +
    '</div>' +
    '<div id="panel" style="display:none">' +
    '<div class="card"><h2 class="st">运营统计</h2><div id="stats" class="grid3"></div></div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">订单管理（确认收款 → 自动发 Key）</h2><div id="olist"><p class="note">加载中…</p></div></div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">星耀计划申请（通过 → 自动分配兑换码）</h2><div id="xpool" class="note" style="margin-bottom:10px">加载中…</div><div id="alist"><p class="note">加载中…</p></div></div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">🎁 福利中心（额度重置 / 发放福利）</h2>' +
    '<p class="note" id="wreset">加载中…</p>' +
    '<button class="btn btn-s" id="rallbtn" style="margin-top:10px;padding:.7em 1.8em;background:#3DDC97;color:#06231a;border:none">🎁 一键重置全部 Key 额度</button>' +
    '<p class="note" style="margin-top:8px">把全部 API Key 的已用额度归零，并重新开始 30 天周期（一次性套餐只归零）——送福利用；点击后二次确认，立即生效、不可撤销。</p>' +
    '<h2 class="st" style="margin-top:22px">全员福利（一键发放给全部 Key · 所有客户端弹窗展示）</h2>' +
    '<div class="grid3">' +
    '<div><label>全员福利类型</label><select id="btype">' +
    '<option value="double">全员双倍（所有 Key 额度上限 ×2）</option>' +
    '<option value="bonus">全员加量（所有 Key 上限 +N AP）</option>' +
    '<option value="extend">全员延期（所有 Key 刷新顺延 +N 天）</option>' +
    '</select></div>' +
    '<div><label>面值（加量=AP / 延期=天）</label><input id="bvalue" type="number" value="50" min="1" max="100000"></div>' +
    '<div><label>&nbsp;</label><button class="btn btn-s" id="ballbtn" style="width:100%;padding:.7em 0">🎉 全员发放</button></div>' +
    '</div>' +
    '<p class="note" id="wbulk" style="margin-top:8px">加载中…</p>' +
    '<div id="bout" style="margin-top:8px"></div>' +
    '<h2 class="st" style="margin-top:22px">发放福利（按 Key 直接生效 · 客户端首页横幅/弹窗展示）</h2>' +
    '<div class="grid3">' +
    '<div><label>发放给哪个 Key</label><select id="wkey"><option value="">（加载 Key 列表中…）</option></select></div>' +
    '<div><label>福利类型</label><select id="ftype">' +
    '<option value="reset">重置卡（已用归零 + 新周期）</option>' +
    '<option value="double">双倍额度（上限 ×2）</option>' +
    '<option value="bonus">加量额度（上限 +N AP）</option>' +
    '<option value="extend">延期卡（下次刷新顺延 +N 天）</option>' +
    '</select></div>' +
    '<div><label>面值（加量=AP / 延期=天）</label><input id="fvalue" type="number" value="100" min="1" max="100000"></div>' +
    '</div>' +
    '<button class="btn btn-s" id="fgen" style="margin-top:14px;padding:.7em 1.8em">发放福利</button>' +
    '<div id="fgout" style="margin-top:14px"></div>' +
    '<div id="fclist" style="margin-top:16px"></div>' +
    '</div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">上游渠道（模型聚合）</h2>' +
    '<div id="chlist"></div>' +
    '<div class="grid3" style="margin-top:14px">' +
    '<div><label>渠道名</label><input id="cname" placeholder="如 DeepSeek"></div>' +
    '<div><label>Base URL</label><input id="curl" placeholder="https://api.deepseek.com/v1"></div>' +
    '<div><label>上游 API Key</label><input id="ckey" placeholder="sk-..." type="password"></div>' +
    '</div>' +
    '<label>模型名（逗号分隔，OpenAI 兼容命名）</label><input id="cmodels" placeholder="deepseek-chat, deepseek-reasoner">' +
    '<label>模型通道（决定哪些套餐可用）</label><select id="ctier">' +
    '<option value="standard">标准通道（星火 / 流萤起可用）</option>' +
    '<option value="priority">优先通道（曜日起可用）</option>' +
    '<option value="flagship">旗舰通道（星河起可用）</option>' +
    '</select>' +
    '<button class="btn btn-s" id="cadd" style="margin-top:16px;padding:.7em 1.8em">添加渠道</button>' +
    '</div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">生成兑换码</h2>' +
    '<div class="grid3">' +
    '<div><label>套餐</label><select id="gplan">' + Object.values(PLANS).map((p) => '<option value="' + p.id + '">' + p.name + (p.once ? ' ⭐活动' : '') + '（' + p.ap + 'AP）</option>').join('') + '</select></div>' +
    '<div><label>数量</label><input id="gcount" type="number" value="5" min="1" max="100"></div>' +
    '<div><label>&nbsp;</label><button class="btn btn-s" id="gbtn" style="width:100%;padding:.7em 0">生成</button></div>' +
    '</div>' +
    '<div id="gout" style="margin-top:14px"></div>' +
    '<div id="clist" style="margin-top:16px"></div>' +
    '</div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">设置（客服联系方式 / 收款码）</h2>' +
    '<label>客服联系方式（将展示在订阅页）</label><input id="scontact" placeholder="如 微信 tianqi-kefu 或 邮箱 kefu@tianqi-agent.com">' +
    '<label>微信收款码图片地址（可选）</label><input id="swechat" placeholder="https://.../wechat-qr.png">' +
    '<label>支付宝收款码图片地址（可选）</label><input id="salipay" placeholder="https://.../alipay-qr.png">' +
    '<button class="btn btn-s" id="ssave" style="margin-top:16px;padding:.7em 1.8em">保存设置</button>' +
    '</div>' +
    '<div class="card" style="margin-top:16px"><h2 class="st">API Key 列表</h2><div id="klist"></div></div>' +
    '</div></section></div>' +
    '<script>' +
    'var AK=localStorage.getItem("tq_admin_key")||"";' +
    'function api(path,opts){opts=opts||{};return fetch(path,{method:opts.method||"GET",headers:{"content-type":"application/json","x-admin-key":AK},body:opts.body?JSON.stringify(opts.body):undefined}).then(function(r){return r.json().then(function(j){return{s:r.status,j:j}})}).catch(function(e){alert("网络请求失败，请重试（"+(e&&e.message?e.message:e)+"）");return{s:0,j:null}})}' +
    'function esc(s){return String(s==null?"":s).replace(/&/g,"&amp;").replace(/</g,"&lt;")}' +
    'function fmtAp(n){return (n/100000).toFixed(3)+"AP"}' +
    'function ts(t){return t?new Date(t).toLocaleString():"-"}' +
    'document.getElementById("abtn").addEventListener("click",function(){' +
    'AK=document.getElementById("akey").value.trim();' +
    'if(!AK){alert("请输入管理密钥");return}' +
    'api("/api/admin/check").then(function(x){' +
    'if(x.s===200){localStorage.setItem("tq_admin_key",AK);boot()}' +
    'else if(x.s===404){api("/api/admin/setup",{method:"POST",body:{adminKey:AK}}).then(function(y){if(y.s===200){localStorage.setItem("tq_admin_key",AK);boot()}else if(y.s!==0){alert(y.j&&y.j.error?y.j.error.message:"初始化失败")}})}' +
    'else if(x.s!==0){alert("管理密钥错误")}' +
    '});' +
    '});' +
    'function boot(){' +
    'document.getElementById("loginCard").style.display="none";document.getElementById("panel").style.display="block";' +
    'api("/api/admin/stats").then(function(x){' +
    'if(x.s!==200)return;' +
    'var s=x.j;' +
    'document.getElementById("stats").innerHTML=[["KEYS",s.keys_total,"生效 "+s.keys_active],["CODES",s.codes_used+"/"+s.codes_total,"已兑换/总数"],["TOKENS",fmtAp(s.tokens_used),"累计用量"],["VISITS · 访问","今日 "+s.visits_today_uv+" 人 / "+s.visits_today_pv+" 次","近7日 "+s.visits_7d_uv+" 人 / "+s.visits_7d_pv+" 次 · 累计 "+s.visits_total_uv+" 人 / "+s.visits_total_pv+" 次"],["ORDERS · 下单",s.orders_total+" 单 / "+s.orders_people+" 人","待确认 "+s.orders_pending+" · 已发Key "+s.orders_paid+" · 已收款 ¥"+s.revenue]].map(function(c){return "<div class=card><p class=k>"+c[0]+"</p><p style=font-size:1.7rem;font-weight:900>"+c[1]+"</p><p class=note>"+c[2]+"</p></div>"}).join("");' +
    '});' +
    'loadChannels();loadCodes();loadKeys();loadSettings();loadOrders();loadApplies();loadWelfare();' +
    '}' +
    'var CTN={reset:"重置卡",double:"双倍额度",bonus:"加量额度",extend:"延期卡"};' +
    'function loadWelfare(){api("/api/admin/cards").then(function(x){' +
    'if(x.s!==200)return;var r=x.j.reset,b=x.j.bulk;' +
    'document.getElementById("wreset").innerHTML=r?("上次全量重置："+ts(r.at)+" · 共 "+r.count+" 个 Key"):"尚未执行过全量重置";' +
    'document.getElementById("wbulk").innerHTML=b?("上次全员福利："+esc(CTN[b.type]||b.type)+(b.type==="double"?"":" +"+b.value+(b.type==="bonus"?"AP":"天"))+" · "+b.affected+" 个 Key"+(b.skipped?("（跳过 "+b.skipped+" 个一次性套餐）"):"")+" · "+ts(b.at)):"尚未执行过全员福利";' +
    'var h="<table><tr><th>编号</th><th>类型</th><th>面值</th><th>发放给 Key</th><th>生效时间</th><th>客户端展示</th></tr>";' +
    'x.j.cards.forEach(function(c){h+="<tr><td class=mono>"+esc(c.code)+"</td><td>"+esc(CTN[c.type]||c.type)+"</td><td>"+(c.type==="bonus"?("+"+c.value+"AP"):c.type==="extend"?("+"+c.value+"天"):c.type==="double"?"额度×2":"-")+"</td><td class=mono>"+esc(c.used_by||"-")+"</td><td class=note>"+ts(c.used_at||c.created_at)+"</td><td>"+(c.seen===1?"<span class=ok>已弹窗展示</span>":"<span class=warn>待展示</span>")+"</td></tr>"});' +
    'document.getElementById("fclist").innerHTML=x.j.cards.length?(h+"</table>"):"<p class=note>暂无福利发放记录——上面发放后会出现在这里</p>";' +
    '});' +
    'api("/api/admin/keys").then(function(x){if(x.s!==200)return;var ks=x.j.keys||[],sel=document.getElementById("wkey"),cur=sel.value;' +
    'sel.innerHTML=ks.length?ks.map(function(k){return "<option value="+esc(k.key)+">"+esc(PN[k.plan]||k.plan)+" · "+esc(k.key)+" · 已用 "+(k.used/100000).toFixed(1)+"/"+(k.quota_month/100000).toFixed(0)+"AP</option>"}).join(""):"<option value=>（还没有 Key）</option>";' +
    'if(cur)sel.value=cur;' +
    '});}' +
    'document.getElementById("rallbtn").addEventListener("click",function(){' +
    'if(!confirm("确认一键重置全部 API Key 的额度？\\n\\n所有 Key 的已用额度将归零并重新开始 30 天周期（送福利）。\\n此操作不可撤销！"))return;' +
    'if(!confirm("再确认一次：真的现在重置全部 Key 吗？"))return;' +
    'api("/api/admin/reset-all",{method:"POST",body:{}}).then(function(x){' +
    'if(x.s!==200){alert(x.j&&x.j.error?x.j.error.message:"重置失败");return}' +
    'alert("已重置 "+x.j.keys_reset+" 个 Key 的额度 ✓");loadWelfare();loadKeys();' +
    '});});' +
    'document.getElementById("ballbtn").addEventListener("click",function(){' +
    'var type=document.getElementById("btype").value,value=parseInt(document.getElementById("bvalue").value,10)||0;' +
    'var tip=type==="double"?"确认给【全部 Key】发放【双倍额度】：每个 Key 额度上限 ×2？":type==="extend"?"确认给【全部 Key】发放【延期卡】：刷新时间顺延 +"+value+" 天（一次性套餐跳过）？":"确认给【全部 Key】发放【加量额度】：每个 Key 额度上限 +"+value+"AP？";' +
    'if(!confirm(tip))return;' +
    'if(!confirm("再确认一次：对全部 Key 立即生效并弹窗通知，不可撤销！"))return;' +
    'api("/api/admin/grant-all",{method:"POST",body:{type:type,value:value}}).then(function(x){' +
    'if(x.s!==200){alert(x.j&&x.j.error?x.j.error.message:"全员发放失败");return}' +
    'document.getElementById("bout").innerHTML="<p class=ok>✓ "+esc(x.j.message)+"——各客户端下次启动/轮询即弹窗展示</p>";' +
    'loadWelfare();loadKeys();' +
    '});});' +
    'document.getElementById("fgen").addEventListener("click",function(){' +
    'var key=document.getElementById("wkey").value,type=document.getElementById("ftype").value,value=parseInt(document.getElementById("fvalue").value,10)||0;' +
    'if(!key){alert("请先选择要发放福利的 Key");return}' +
    'var tip=type==="reset"?"确认给该 Key 发放【重置卡】：已用额度归零并重新开始 30 天周期？":type==="double"?"确认给该 Key 发放【双倍额度】：额度上限翻倍（×2）？":type==="extend"?"确认给该 Key 发放【延期卡】：下次额度刷新时间顺延 +"+value+" 天？":"确认给该 Key 发放【加量额度】：额度上限 +"+value+"AP？";' +
    'if(!confirm(tip))return;' +
    'api("/api/admin/cards",{method:"POST",body:{key:key,type:type,value:value}}).then(function(x){' +
    'if(x.s!==200){alert(x.j&&x.j.error?x.j.error.message:"发放失败");return}' +
    'document.getElementById("fgout").innerHTML="<p class=ok>✓ "+esc(x.j.message)+"（当前额度 "+x.j.quota_ap+"AP，已用 "+(x.j.used/100000).toFixed(2)+"AP）——客户端下次启动/轮询即弹窗展示</p>";' +
    'loadWelfare();loadKeys();' +
    '});});' +
    'function loadOrders(){api("/api/admin/orders").then(function(x){if(x.s!==200)return;var os=x.j.orders||[];window.__orders=os;if(!os.length){document.getElementById("olist").innerHTML="<p class=note>暂无订单——买家在官网「下单」页提交后会出现在这里</p>";return}var h="<table><tr><th>订单号</th><th>套餐</th><th>金额</th><th>联系方式</th><th>备注</th><th>状态</th><th>时间</th><th></th></tr>";os.forEach(function(o,i){var st=o.status==="pending"?"<span class=warn>待确认</span>":o.status==="paid"?"<span class=ok>已发 Key</span>":"<span class=bad>已拒绝</span>";h+="<tr><td class=mono>"+esc(o.order_no)+"</td><td>"+esc(PN[o.plan]||o.plan)+"</td><td>¥"+esc(o.price)+"</td><td>"+esc(o.contact)+"</td><td>"+esc(o.note)+"</td><td>"+st+"</td><td>"+ts(o.created_at)+"</td><td>";if(o.status==="pending"){h+="<button class=btn-g style=padding:2px 10px;border:1px solid var(--bd);border-radius:999px;margin-right:6px onclick=odoIdx("+i+",1)>✓ 确认收款</button><button class=btn-g style=padding:2px 10px;border:1px solid var(--bd);border-radius:999px onclick=odoIdx("+i+",2)>拒绝</button>"}else if(o.status==="paid"&&o.key){h+="<button class=btn-g style=padding:2px 10px;border:1px solid var(--bd);border-radius:999px onclick=ckeyIdx("+i+")>复制 Key</button>"}h+="</td></tr>"});h+="</table>";document.getElementById("olist").innerHTML=h;});}' +
    'window.odoIdx=function(i,act){var o=(window.__orders||[])[i];if(!o)return;var a=act===1?"confirm":"reject";if(a==="confirm"&&!confirm("确认已收到 ¥"+o.price+"（套餐 "+o.plan+"）？\\n确认后自动生成 API Key 并展示给买家"))return;if(a==="reject"&&!confirm("拒绝该订单？"))return;api("/api/admin/order-do",{method:"POST",body:{no:o.order_no,action:a}}).then(function(x){if(x.s!==200){alert(x.j&&x.j.error?x.j.error.message:"操作失败");return}loadOrders()})};' +
    'window.ckeyIdx=function(i){var o=(window.__orders||[])[i];if(!o||!o.key)return;var ta=document.createElement("textarea");ta.value=o.key;document.body.appendChild(ta);ta.select();try{document.execCommand("copy")}catch(e){}ta.remove();alert("API Key 已复制，发给买家即可")};' +
    'function loadApplies(){api("/api/admin/applies").then(function(x){if(x.s!==200)return;var as=x.j.applies||[],p=x.j.pool||{};window.__applies=as;' +
    'document.getElementById("xpool").innerHTML="总名额 "+(p.total_slots||0)+" · 已占用 "+(p.used_slots||0)+" · <b style=color:#57e0ae>剩余 "+(p.left_slots||0)+" 名额</b>（"+((p.left_tokens||0)/100000000).toFixed(0)+" 亿 tokens 未发放）· 已申请 "+(p.applied_count||0)+" 人";' +
    'if(!as.length){document.getElementById("alist").innerHTML="<p class=note>暂无申请——用户在「星耀计划申请页」提交后会出现在这里</p>";return}' +
    'var h="<table><tr><th>昵称</th><th>联系方式</th><th>平台</th><th>说明</th><th>状态</th><th>时间</th><th></th></tr>";' +
    'as.forEach(function(a,i){var st=a.status==="pending"?"<span class=warn>待审核</span>":a.status==="approved"?"<span class=ok>已通过</span>":"<span class=bad>已拒绝</span>";' +
    'h+="<tr><td>"+esc(a.name)+"</td><td class=mono>"+esc(a.contact)+"</td><td>"+esc(a.platform)+"</td><td class=note>"+esc(a.note)+"</td><td>"+st+"</td><td class=note>"+ts(a.created_at)+"</td><td>";' +
    'if(a.status==="pending"){h+="<button class=btn-g style=padding:2px 10px;border:1px solid var(--bd);border-radius:999px;margin-right:6px onclick=adoIdx("+i+",1)>✓ 通过并发码</button><button class=btn-g style=padding:2px 10px;border:1px solid var(--bd);border-radius:999px onclick=adoIdx("+i+",2)>拒绝</button>"}' +
    'else if(a.status==="approved"&&a.code){h+="<button class=btn-g style=padding:2px 10px;border:1px solid var(--bd);border-radius:999px onclick=acopyIdx("+i+")>复制兑换码</button> <span class=mono style=color:#57e0ae>"+esc(a.code)+"</span>"}' +
    'h+="</td></tr>"});h+="</table>";document.getElementById("alist").innerHTML=h;});}' +
    'window.adoIdx=function(i,act){var a=(window.__applies||[])[i];if(!a)return;var m=act===1?"通过申请并自动分配一张星耀兑换码（发送给 "+a.contact+"）？":"拒绝该申请？";if(!confirm(m))return;api("/api/admin/applies",{method:"POST",body:{id:a.id,action:act===1?"approve":"reject"}}).then(function(x){if(x.s!==200){alert(x.j&&x.j.error?x.j.error.message:"操作失败");return}if(act===1&&x.j&&x.j.code){alert("已分配兑换码：\\n"+x.j.code+"\\n\\n请通过 "+a.contact+" 发送给申请人")}loadApplies()})};' +
    'window.acopyIdx=function(i){var a=(window.__applies||[])[i];if(!a||!a.code)return;var ta=document.createElement("textarea");ta.value=a.code;document.body.appendChild(ta);ta.select();try{document.execCommand("copy")}catch(e){}ta.remove();alert("兑换码已复制，发给申请人即可")};' +
    'function loadChannels(){api("/api/admin/channels").then(function(x){' +
    'if(x.s!==200)return;var h="<table><tr><th>渠道</th><th>通道</th><th>Base URL</th><th>模型</th><th>状态</th><th></th></tr>";' +
    'var TN={standard:"标准",priority:"优先",flagship:"旗舰"};' +
    'x.j.channels.forEach(function(c){var t=c.tier||"standard";h+="<tr><td>"+esc(c.name)+"</td><td>"+(TN[t]||t)+"</td><td class=mono>"+esc(c.base_url)+"</td><td>"+esc(JSON.parse(c.models).join(", "))+"</td><td>"+(c.enabled?"<span class=ok>启用</span>":"<span class=bad>停用</span>")+"</td><td><button class=btn-g style=padding:2px 10px;border:1px solid var(--bd);border-radius:999px onclick=tog("+c.id+")>"+(c.enabled?"停用":"启用")+"</button></td></tr>"});' +
    'document.getElementById("chlist").innerHTML=h+"</table>";' +
    '});}' +
    'window.tog=function(id){api("/api/admin/channel-toggle",{method:"POST",body:{id:id}}).then(loadChannels)};' +
    'document.getElementById("cadd").addEventListener("click",function(){' +
    'var name=document.getElementById("cname").value.trim(),base=document.getElementById("curl").value.trim().replace(/\\/$/,""),key=document.getElementById("ckey").value.trim(),models=document.getElementById("cmodels").value.split(/[,，、]+/).map(function(s){return s.trim()}).filter(Boolean),tier=document.getElementById("ctier").value;' +
    'if(!name||!base||!key||!models.length){alert("请完整填写渠道信息");return}' +
    'api("/api/admin/channels",{method:"POST",body:{name:name,baseUrl:base,apiKey:key,models:models,tier:tier}}).then(function(x){if(x.s===200){loadChannels();alert("渠道已添加")}else{alert(x.j&&x.j.error?x.j.error.message:"添加失败")}});' +
    '});' +
    'document.getElementById("gbtn").addEventListener("click",function(){' +
    'var plan=document.getElementById("gplan").value,count=parseInt(document.getElementById("gcount").value,10)||1;' +
    'api("/api/admin/codes",{method:"POST",body:{plan:plan,count:count}}).then(function(x){' +
    'if(x.s!==200){alert(x.j&&x.j.error?x.j.error.message:"生成失败");return}' +
    'document.getElementById("gout").innerHTML="<p class=ok>已生成 "+x.j.codes.length+" 个兑换码：</p><div class=pre>"+x.j.codes.join("\\n")+"</div>";' +
    'loadCodes();' +
    '});' +
    '});' +
    'var PN=' + JSON.stringify(Object.fromEntries(Object.values(PLANS).map((p) => [p.id, p.name]))) + ';' +
    'function loadCodes(){api("/api/admin/codes").then(function(x){' +
    'if(x.s!==200)return;var h="<table><tr><th>兑换码</th><th>套餐</th><th>状态</th><th>生成时间</th></tr>";' +
    'x.j.codes.forEach(function(c){h+="<tr><td class=mono>"+esc(c.code)+"</td><td>"+esc(PN[c.plan]||c.plan)+"</td><td>"+(c.used===1?"<span class=ok>已兑换</span>":c.used===2?"<span class=warn>已分配</span>":"<span class=note>未使用</span>")+"</td><td class=note>"+ts(c.created_at)+"</td></tr>"});' +
    'document.getElementById("clist").innerHTML=h+"</table>";' +
    '});}' +
    'function loadKeys(){api("/api/admin/keys").then(function(x){' +
    'if(x.s!==200)return;var ks=x.j.keys,h="<table><tr><th>Key</th><th>套餐</th><th>本月用量</th><th>状态</th><th>创建时间</th><th></th></tr>";' +
    'for(var i=0;i<ks.length;i++){var k=ks[i];h+="<tr><td class=mono>"+esc(k.key)+"</td><td>"+esc(PN[k.plan]||k.plan)+"</td><td>"+fmtAp(k.used)+" / "+fmtAp(k.quota_month)+"</td><td>"+(k.status==="active"?"<span class=ok>正常</span>":"<span class=bad>已停用</span>")+"</td><td class=note>"+ts(k.created_at)+"</td><td><button class=btn-g style=padding:2px 10px;border:1px solid var(--bd);border-radius:999px onclick=ktog("+i+")>"+(k.status==="active"?"停用":"启用")+"</button></td></tr>"}' +
    'window.__keys=ks;' +
    'document.getElementById("klist").innerHTML=h+"</table>";' +
    '});}' +
    'window.ktog=function(i){var key=window.__keys[i].key;api("/api/admin/key-toggle",{method:"POST",body:{key:key}}).then(loadKeys)};' +
    'function loadSettings(){api("/api/admin/settings").then(function(x){' +
    'if(x.s!==200)return;var s=x.j;' +
    'document.getElementById("scontact").value=s.contact||"";' +
    'document.getElementById("swechat").value=s.wechatQr||"";' +
    'document.getElementById("salipay").value=s.alipayQr||"";' +
    '});}' +
    'document.getElementById("ssave").addEventListener("click",function(){' +
    'api("/api/admin/settings",{method:"POST",body:{contact:document.getElementById("scontact").value.trim(),wechatQr:document.getElementById("swechat").value.trim(),alipayQr:document.getElementById("salipay").value.trim()}}).then(function(x){alert(x.s===200?"已保存":"保存失败")});' +
    '});' +
    'if(AK){api("/api/admin/check").then(function(x){if(x.s===200)boot()})}' +
    '</script>'
  );
}

/* ---------- 公开 API ---------- */

async function apiRedeem(request, env) {
  let body;
  try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
  const code = String((body && body.code) || '').trim().toUpperCase();
  if (!code) return errR(400, '请提供兑换码');

  const row = await env.DB.prepare('SELECT * FROM codes WHERE code=?').bind(code).first();
  if (!row) return errR(404, '兑换码不存在，请核对输入');
  if (row.used === 1) return errR(409, '该兑换码已被使用');
  /* used=2 = 星耀计划已分配给申请人（未兑换），允许其正常兑换 */

  const plan = PLANS[row.plan];
  if (!plan) return errR(400, '兑换码套餐无效，请联系管理员');

  const apiKey = genApiKey();
  const now = Date.now();

  const upd = await env.DB.prepare(
    'UPDATE codes SET used=1, redeemed_at=?, redeemed_key=? WHERE code=? AND used IN (0,2)'
  ).bind(now, apiKey, code).run();
  if (!upd.meta || upd.meta.changes !== 1) return errR(409, '该兑换码已被使用');

  await env.DB.prepare(
    'INSERT INTO keys (key, plan, quota_month, used, period_start, created_at, status, note) VALUES (?,?,?,?,?,?,?,?)'
  ).bind(apiKey, row.plan, plan.ap * AP, 0, now, now, 'active', 'code:' + code).run();

  return R(200, {
    key: apiKey,
    plan: row.plan,
    plan_name: plan.name,
    plan_en: plan.en,
    quota_ap: plan.ap,
    api_base: new URL(request.url).origin,
  });
}

/* 福利记录查询（客户端启动/定时轮询：拿未展示的福利弹窗 + 全部福利做首页横幅）
 * 返回 grants（最近 50 条，含 type_name）、unseen（seen=0）、welfare（汇总） */
async function apiGrants(request, env) {
  const key = (new URL(request.url).searchParams.get('key') || '').trim();
  if (!key) return errR(400, '请提供 key 参数');
  const row = await env.DB.prepare('SELECT key FROM keys WHERE key=?').bind(key).first();
  if (!row) return errR(404, 'Key 不存在');
  const rows = (await env.DB.prepare(
    'SELECT code AS id, type, value, created_at, seen, seen_at FROM cards WHERE used_by=? ORDER BY created_at DESC LIMIT 50'
  ).bind(key).all()).results;
  const grants = rows.map((r) => ({ ...r, type_name: (CARD_TYPES[r.type] || {}).name || r.type }));
  const unseen = grants.filter((g) => g.seen !== 1);
  return R(200, { grants, unseen, welfare: sumGrants(grants) });
}

/* 客户端弹窗展示后标记已读：body {key, ids?: [记录编号]}；省略 ids = 该 Key 全部未读 */
async function apiGrantsAck(request, env) {
  let body;
  try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
  const key = String((body && body.key) || '').trim();
  if (!key) return errR(400, '请提供 key');
  const row = await env.DB.prepare('SELECT key FROM keys WHERE key=?').bind(key).first();
  if (!row) return errR(404, 'Key 不存在');
  const now = Date.now();
  const ids = Array.isArray(body.ids) ? body.ids.map(String).filter(Boolean).slice(0, 100) : [];
  let acked = 0;
  if (ids.length) {
    const ph = ids.map(() => '?').join(',');
    const r = await env.DB.prepare(
      `UPDATE cards SET seen=1, seen_at=? WHERE used_by=? AND seen=0 AND code IN (${ph})`
    ).bind(now, key, ...ids).run();
    acked = (r.meta && r.meta.changes) || 0;
  } else {
    const r = await env.DB.prepare(
      'UPDATE cards SET seen=1, seen_at=? WHERE used_by=? AND seen=0'
    ).bind(now, key).run();
    acked = (r.meta && r.meta.changes) || 0;
  }
  return R(200, { ok: true, acked });
}

/* 一键注册：免费发星火 Key（100AP/月刷新，仅 ×1 免费模型）
   防刷：同 IP 每日 1 次 + 全站 24h 上限；note 记 register:<ip哈希> 便于审计 */
async function apiRegister(request, env) {
  const ip = request.headers.get('cf-connecting-ip') || '0.0.0.0';
  const ipTag = 'register:' + __ipHash(ip);

  const mine = await env.DB.prepare('SELECT COUNT(*) AS n FROM keys WHERE note=?').bind(ipTag).first();
  if (mine && mine.n >= 1) return errR(429, '该设备今日已领取过免费 Key（每天限 1 次），明天再来');

  const recent = await env.DB.prepare(
    "SELECT COUNT(*) AS n FROM keys WHERE note LIKE 'register:%' AND created_at >= ?"
  ).bind(Date.now() - 24 * 3600 * 1000).first();
  if (recent && recent.n >= 50) return errR(429, '今日注册通道已满，请稍后再试或联系客服');

  const apiKey = genApiKey();
  const now = Date.now();
  await env.DB.prepare(
    'INSERT INTO keys (key, plan, quota_month, used, period_start, created_at, status, note) VALUES (?,?,?,?,?,?,?,?)'
  ).bind(apiKey, 'spark', PLANS.spark.ap * AP, 0, now, now, 'active', ipTag).run();

  return R(200, {
    key: apiKey,
    plan: 'spark',
    plan_name: PLANS.spark.name,
    quota_ap: PLANS.spark.ap,
    api_base: new URL(request.url).origin,
  });
}

async function apiStatus(request, env) {
  const url = new URL(request.url);
  const key = (url.searchParams.get('key') || '').trim();
  if (!key) return errR(400, '请提供 key 参数');

  let row = await env.DB.prepare('SELECT * FROM keys WHERE key=?').bind(key).first();
  if (!row) return errR(404, 'Key 不存在');
  const once = !!(PLANS[row.plan] || {}).once;
  /* 福利记录（客户端查询额度时一并展示：重置卡 / 双倍额度 / 加量额度） */
  const grantRows = (await env.DB.prepare(
    'SELECT code AS id, type, value, created_at, seen FROM cards WHERE used_by=? ORDER BY created_at DESC LIMIT 50'
  ).bind(key).all()).results;
  return R(200, {
    plan: row.plan,
    plan_name: (PLANS[row.plan] || {}).name || row.plan,
    plan_en: (PLANS[row.plan] || {}).en || '',
    quota: row.quota_month,
    quota_ap: Math.round(row.quota_month / AP),
    used: row.used,
    resets_at: once ? null : row.period_start + PERIOD_MS,
    once,   // true = 一次性额度（星耀计划），用完为止不刷新
    status: row.status,
    welfare: sumGrants(grantRows),   // {reset, double, bonus_ap, total}
    grants: grantRows,
  });
}

/* ---------- 星耀计划：池子统计 + 创作者申请 ---------- */

async function xingyaoPool(env) {
  /* used: 0=未分配 1=已兑换 2=已分配给申请人(未兑换)；1 和 2 都占名额 */
  const total = (await env.DB.prepare("SELECT COUNT(*) AS c FROM codes WHERE plan='xingyao'").first()).c;
  const used = (await env.DB.prepare("SELECT COUNT(*) AS c FROM codes WHERE plan='xingyao' AND used IN (1,2)").first()).c;
  const applied = (await env.DB.prepare("SELECT COUNT(*) AS c FROM applies WHERE status IN ('pending','approved')").first()).c;
  const tokensPer = (PLANS.xingyao ? PLANS.xingyao.ap : 1000) * AP; // 每份 1 亿 tokens
  const left = Math.max(0, total - used);
  return {
    pool_tokens: total * tokensPer,        // 总池（发满 100 张 = 100 亿）
    tokens_per_person: tokensPer,          // 每人 1 亿
    total_slots: total,                    // 总名额（= 已生成码数）
    used_slots: used,                      // 已兑换
    left_slots: left,                      // 剩余名额
    left_tokens: left * tokensPer,         // 剩余额度
    applied_count: applied,                // 已申请（含待审/已通过）
    per_user_tokens: tokensPer,
  };
}

async function apiXingyaoStats(env) {
  return R(200, await xingyaoPool(env));
}

async function apiXingyaoApply(request, env) {
  let body;
  try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
  const name = String((body && body.name) || '').trim().slice(0, 40);
  const contact = String((body && body.contact) || '').trim().slice(0, 80);
  const platform = String((body && body.platform) || '').trim().slice(0, 80);
  const note = String((body && body.note) || '').trim().slice(0, 300);
  if (!name) return errR(400, '请填写昵称');
  if (!contact) return errR(400, '请填写联系方式（QQ / 微信 / 邮箱，用于发兑换码）');
  if (!platform) return errR(400, '请填写创作平台与账号（B站 / 抖音 / 小红书 / X 等）');

  /* 名额与重复申请校验 */
  const pool = await xingyaoPool(env);
  if (pool.total_slots > 0 && pool.left_slots <= 0) return errR(409, '星耀计划名额已满，关注后续活动');
  const dup = await env.DB.prepare(
    "SELECT id FROM applies WHERE contact=? AND status IN ('pending','approved')"
  ).bind(contact).first();
  if (dup) return errR(409, '该联系方式已提交过申请，请勿重复提交（审核结果会通过该联系方式通知）');

  const now = Date.now();
  await env.DB.prepare(
    'INSERT INTO applies (name, contact, platform, note, status, created_at) VALUES (?,?,?,?,?,?)'
  ).bind(name, contact, platform, note, 'pending', now).run();
  return R(200, {
    ok: true,
    message: '申请已提交，管理员审核通过后会通过你填写的联系方式发放兑换码',
    position_note: '当前剩余 ' + pool.left_slots + ' 个名额',
  });
}

/* ---------- OpenAI 兼容 ---------- */

async function apiModels(env, request) {
  const chans = (await env.DB.prepare('SELECT models, tier FROM channels WHERE enabled=1').all()).results;
  /* 带 Key 请求按套餐过滤通道；无 Key（文档页预览）返回全部模型 */
  let tiers = null;
  let xingyaoOnly = false;
  let x1Only = false;
  const auth = (request && request.headers.get('authorization')) || '';
  const authKey = auth.replace(/^Bearer\s+/i, '').trim();
  if (authKey) {
    const krow = await env.DB.prepare('SELECT plan, note FROM keys WHERE key=?').bind(authKey).first();
    if (!krow) return errR(401, 'API Key 无效', 'auth_error');
    tiers = planTiers(krow.plan);
    xingyaoOnly = !!(PLANS[krow.plan] || {}).once;
    x1Only = xingyaoOnly || isX1OnlyKey(krow);
  }
  const map = new Map();
  for (const c of chans) {
    const tier = c.tier || 'standard';
    if (tiers && !tiers.includes(tier)) continue;
    try {
      JSON.parse(c.models || '[]').forEach((m) => { if (!map.has(m)) map.set(m, tier); });
    } catch {}
  }
  let list = [...map];
  /* X1 · 旗舰专线：虚拟别名模型，旗舰通道（星河起）才列出；星耀 ×1 过滤紧随其后 */
  if ((!tiers || tiers.includes(X1_MODEL.tier)) && !list.some(([id]) => id === X1_MODEL.id)) {
    list.push([X1_MODEL.id, X1_MODEL.tier]);
  }
  /* 星耀计划 / x1only 标记 Key：仅列出 ×1 免费模型（与聊天门禁同一口径） */
  if (x1Only) list = list.filter(([id, tier]) => apMult(id, tier) === 1);
  return R(200, {
    object: 'list',
    data: list.map(([id, tier]) => ({
      id, object: 'model', created: 0, owned_by: tier,
      multiplier: apMult(id, tier),   // 模型消耗倍率：1 token 实扣的 token 数
    })),
  });
}

async function pickChannel(env, model, tiers) {
  const chans = (await env.DB.prepare('SELECT * FROM channels WHERE enabled=1').all()).results;
  if (!chans.length) return { error: '网关尚未配置上游模型渠道，请联系管理员（管理后台 → 上游渠道）' };
  const ok = tiers ? chans.filter((c) => tiers.includes(c.tier || 'standard')) : chans;
  if (!ok.length) return { error: '当前套餐没有可用的模型通道，请联系管理员' };
  if (!model) return { channel: ok[0], all: ok };
  for (const c of ok) {
    try {
      if (JSON.parse(c.models || '[]').includes(model)) return { channel: c, all: ok };
    } catch {}
  }
  /* 模型存在但所在通道未被当前套餐解锁 → 明确提示升级方向 */
  const locked = chans.find((c) => {
    if (tiers && tiers.includes(c.tier || 'standard')) return false;
    try { return JSON.parse(c.models || '[]').includes(model); } catch { return false; }
  });
  if (locked) {
    const tier = locked.tier || 'standard';
    return {
      locked: true,
      error: '模型 ' + model + ' 属于「' + (TIER_NAMES[tier] || tier) + '」通道，当前套餐未解锁（升级到' + (TIER_UNLOCK[tier] || '更高') + '套餐及以上可用）',
    };
  }
  return { error: '模型 ' + model + ' 不存在，可用模型见 /v1/models' };
}

async function recordUsage(env, key, tokens) {
  if (!tokens || tokens <= 0) return;
  await env.DB.prepare('UPDATE keys SET used = used + ? WHERE key=?').bind(tokens, key).run();
}

async function apiChat(request, env, ctx) {
  const auth = request.headers.get('authorization') || '';
  const key = auth.replace(/^Bearer\s+/i, '').trim();
  if (!key) return errR(401, '缺少 API Key：请在请求头携带 Authorization: Bearer <你的天启Key>', 'auth_error');

  let row = await env.DB.prepare('SELECT * FROM keys WHERE key=?').bind(key).first();
  if (!row) return errR(401, 'API Key 无效', 'auth_error');
  if (row.status !== 'active') return errR(403, '该 Key 已被停用，请联系管理员', 'auth_error');

  /* 30 天周期自动刷新（星耀等 once 套餐为一次性额度，永不清零） */
  const now = Date.now();
  const planDef = PLANS[row.plan] || {};
  if (!planDef.once && now - row.period_start >= PERIOD_MS) {
    row.used = 0;
    row.period_start = now;
    await env.DB.prepare('UPDATE keys SET used=0, period_start=? WHERE key=?').bind(now, key).run();
  }

  let body;
  try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON', 'invalid_request_error'); }
  if (!Array.isArray(body.messages) || !body.messages.length) {
    return errR(400, 'messages 不能为空', 'invalid_request_error');
  }

  /* X1 · 旗舰专线：单独门禁（仅星河起），随后按底座模型找上游 */
  const isX1 = body.model === X1_MODEL.id;
  if (isX1 && !planTiers(row.plan).includes(X1_MODEL.tier)) {
    return errR(403, '模型 X1 属于「旗舰」通道，当前套餐未解锁（升级到星河套餐及以上可用）', 'tier_locked');
  }
  const picked = await pickChannel(env, isX1 ? X1_MODEL.base : body.model, planTiers(row.plan));
  if (picked.error) return errR(picked.locked ? 403 : 400,
    isX1 ? 'X1 专线暂不可用（底座上游未配置），请联系管理员' : picked.error,
    picked.locked ? 'tier_locked' : 'invalid_request_error');
  const channel = picked.channel;
  const model = body.model || (() => { try { return JSON.parse(channel.models)[0]; } catch { return 'gpt-3.5-turbo'; } })();

  /* 星耀计划 / x1only 标记 Key 门禁：仅限 ×1 免费模型（上游成本为 0） */
  const x1Only = isX1OnlyKey(row);
  if ((planDef.once || x1Only) && apMult(model, channel.tier) !== 1) {
    const lockedMsg = planDef.once
      ? '星耀计划仅限 ×1 免费模型，' + model + ' 为 ×' + apMult(model, channel.tier) + ' 模型；升级套餐即可解锁全部 58 模型'
      : '该 Key 仅限 ×1 免费模型，' + model + ' 为 ×' + apMult(model, channel.tier) + ' 模型，请选择 ×1 免费模型';
    return errR(403, lockedMsg, 'plan_model_locked');
  }

  if (row.used >= row.quota_month) {
    const msg = planDef.once
      ? '星耀计划 ' + Math.round(row.quota_month / AP) + 'AP（1 亿 tokens）一次性额度已用完，可下单升级付费套餐继续使用'
      : '本月额度已用完（' + Math.round(row.quota_month / AP) + 'AP），额度每 30 天自动刷新，或升级套餐';
    return errR(429, msg, 'quota_exceeded');
  }

  const upBody = { ...body, model: isX1 ? X1_MODEL.base : model };
  const isStream = !!body.stream;
  const addedOpt = isStream && !upBody.stream_options;
  if (addedOpt) upBody.stream_options = { include_usage: true };

  /* base_url / api_key 防御性清洗：去掉录入时误带的引号/空白，避免拼出非法 URL 或 Bearer 失效（1101/401） */
  const cleanBase = String(channel.base_url || '').trim().replace(/^["']+|["']+$/g, '').replace(/\/+$/, '');
  const cleanKey = String(channel.api_key || '').trim().replace(/^["']+|["']+$/g, '');
  const doFetch = () =>
    fetch(cleanBase + '/chat/completions', {
      method: 'POST',
      headers: { 'content-type': 'application/json', authorization: 'Bearer ' + cleanKey },
      body: JSON.stringify(upBody),
    });

  let up = await doFetch();
  if (!up.ok && up.status === 400 && addedOpt) {
    delete upBody.stream_options;
    up = await doFetch();
  }
  if (!up.ok) {
    const t = await up.text();
    return new Response(t || JSON.stringify({ error: { message: '上游错误 ' + up.status } }), {
      status: up.status,
      headers: { 'content-type': 'application/json; charset=utf-8', ...CORS },
    });
  }

  if (!isStream) {
    const data = await up.json();
    const usage = data && data.usage && data.usage.total_tokens ? data.usage.total_tokens : 0;
    const tokens = usage || estimateTokens(JSON.stringify(body.messages)) + estimateTokens(JSON.stringify(data.choices || ''));
    ctx.waitUntil(recordUsage(env, key, tokens * apMult(model, channel.tier)));
    return new Response(JSON.stringify(data), {
      status: 200,
      headers: { 'content-type': 'application/json; charset=utf-8', ...CORS },
    });
  }

  /* 流式：透传并计量 */
  const { readable, writable } = new TransformStream();
  ctx.waitUntil(pipeAndMeter(up.body, writable, env, key, body, apMult(model, channel.tier)));
  return new Response(readable, {
    status: 200,
    headers: {
      'content-type': 'text/event-stream; charset=utf-8',
      'cache-control': 'no-cache',
      ...CORS,
    },
  });
}

async function pipeAndMeter(upstreamBody, writable, env, key, reqBody, mult) {
  const reader = upstreamBody.getReader();
  const writer = writable.getWriter();
  const dec = new TextDecoder();
  let buf = '';
  let usageTokens = 0;
  let outText = '';
  try {
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      await writer.write(value);
      const s = dec.decode(value, { stream: true });
      buf = (buf + s).slice(-8192);
      const um = buf.match(/"usage"\s*:\s*\{[^{}]*"total_tokens"\s*:\s*(\d+)/);
      if (um) usageTokens = parseInt(um[1], 10);
      const cm = s.match(/"content"\s*:\s*"((?:\\.|[^"\\])*)"/g);
      if (cm) for (const c of cm) outText += c;
    }
    await writer.close();
  } catch (e) {
    try { await writer.abort(e); } catch {}
    return;
  }
  const tokens = usageTokens || estimateTokens(JSON.stringify(reqBody.messages)) + estimateTokens(outText);
  await recordUsage(env, key, tokens * (mult || 1));
}

/* ---------- 订单（半自动：提交 → 管理员确认 → 自动发 Key） ---------- */

function genOrderNo() {
  const p = (n) => [...crypto.getRandomValues(new Uint8Array(n))].map((x) => CODE_ALPHABET[x % CODE_ALPHABET.length]).join('');
  return 'TQO-' + p(5) + '-' + p(5);
}

async function apiOrderCreate(request, env) {
  let body;
  try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
  const plan = String((body && body.plan) || '');
  const contact = String((body && body.contact) || '').trim().slice(0, 100);
  const note = String((body && body.note) || '').trim().slice(0, 200);
  if (!PLANS[plan] || plan === 'spark' || PLANS[plan].once) return errR(400, '请选择有效付费套餐（星火为免费档，无需下单；星耀为活动赠送档，请走兑换码）');
  if (!contact) return errR(400, '请留联系方式，便于对账');
  const no = genOrderNo();
  const now = Date.now();
  await env.DB.prepare(
    "INSERT INTO orders (order_no, plan, price, contact, note, status, created_at) VALUES (?,?,?,?,?,'pending',?)"
  ).bind(no, plan, PLANS[plan].price, contact, note, now).run();
  return R(200, { order_no: no, plan, plan_name: PLANS[plan].name, price: PLANS[plan].price });
}

async function apiOrderGet(request, env) {
  const no = new URL(request.url).searchParams.get('no') || '';
  if (!no) return errR(400, '请提供订单号');
  const row = await env.DB.prepare('SELECT * FROM orders WHERE order_no=?').bind(no.trim().toUpperCase()).first();
  if (!row) return errR(404, '订单不存在，请核对订单号');
  return R(200, {
    order_no: row.order_no,
    plan: row.plan,
    plan_name: (PLANS[row.plan] || {}).name || row.plan,
    price: row.price,
    status: row.status,
    created_at: row.created_at,
    key: row.status === 'paid' ? row.key : '',
  });
}

/* ---------- 管理 API ---------- */

async function isAdmin(env, request) {
  const h = request.headers.get('x-admin-key') || '';
  if (!h) return false;
  const row = await env.DB.prepare("SELECT v FROM meta WHERE k='admin_hash'").first();
  if (!row) return false;
  return (await sha256(h)) === row.v;
}

async function handleAdmin(request, env, path) {
  /* 首次初始化（仅当尚未设置管理密钥时可用） */
  if (path === '/api/admin/setup' && request.method === 'POST') {
    const row = await env.DB.prepare("SELECT v FROM meta WHERE k='admin_hash'").first();
    if (row) return errR(403, '管理员已初始化，无法重复设置');
    let body;
    try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
    const ak = String((body && body.adminKey) || '').trim();
    if (ak.length < 8) return errR(400, '管理密钥至少 8 位');
    await env.DB.prepare('INSERT INTO meta (k, v) VALUES (?,?)').bind('admin_hash', await sha256(ak)).run();
    return R(200, { ok: true });
  }

  if (path === '/api/admin/check') {
    if (!(await env.DB.prepare("SELECT v FROM meta WHERE k='admin_hash'").first())) {
      return errR(404, '未初始化');
    }
    if (!(await isAdmin(env, request))) return errR(401, '管理密钥无效');
    return R(200, { ok: true });
  }

  if (!(await isAdmin(env, request))) return errR(401, '管理密钥无效');

  if (path === '/api/admin/settings') {
    if (request.method === 'GET') return R(200, await getSettings(env));
    if (request.method === 'POST') {
      let body;
      try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
      await setSettings(env, {
        contact: String(body.contact || ''),
        wechatQr: String(body.wechatQr || ''),
        alipayQr: String(body.alipayQr || ''),
      });
      return R(200, { ok: true });
    }
  }

  if (path === '/api/admin/orders' && request.method === 'GET') {
    const rows = (await env.DB.prepare('SELECT * FROM orders ORDER BY created_at DESC LIMIT 100').all()).results;
    return R(200, { orders: rows });
  }

  if (path === '/api/admin/order-do' && request.method === 'POST') {
    let body;
    try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
    const no = String((body && body.no) || '').trim();
    const action = String((body && body.action) || '');
    const row = await env.DB.prepare('SELECT * FROM orders WHERE order_no=?').bind(no).first();
    if (!row) return errR(404, '订单不存在');
    if (row.status !== 'pending') return errR(409, '订单已处理，无需重复操作');

    if (action === 'reject') {
      await env.DB.prepare("UPDATE orders SET status='rejected', done_at=? WHERE order_no=? AND status='pending'")
        .bind(Date.now(), no).run();
      return R(200, { ok: true });
    }

    if (action === 'confirm') {
      const plan = PLANS[row.plan];
      if (!plan) return errR(400, '订单套餐无效，请联系管理员处理');
      const apiKey = genApiKey();
      const now = Date.now();
      await env.DB.prepare(
        'INSERT INTO keys (key, plan, quota_month, used, period_start, created_at, status, note) VALUES (?,?,?,?,?,?,?,?)'
      ).bind(apiKey, row.plan, plan.ap * AP, 0, now, now, 'active', 'order:' + no).run();
      const upd = await env.DB.prepare(
        "UPDATE orders SET status='paid', done_at=?, key=? WHERE order_no=? AND status='pending'"
      ).bind(now, apiKey, no).run();
      if (!upd.meta || upd.meta.changes !== 1) {
        await env.DB.prepare('DELETE FROM keys WHERE key=?').bind(apiKey).run();
        return errR(409, '订单状态已变化，请刷新后重试');
      }
      return R(200, { ok: true, key: apiKey });
    }
    return errR(400, 'action 须为 confirm 或 reject');
  }

  /* 星耀计划：创作者申请（列表 / 审批发码 / 拒绝） */
  if (path === '/api/admin/applies') {
    if (request.method === 'GET') {
      const rows = (await env.DB.prepare('SELECT * FROM applies ORDER BY created_at DESC LIMIT 200').all()).results;
      return R(200, { applies: rows, pool: await xingyaoPool(env) });
    }
    if (request.method === 'POST') {
      let body;
      try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
      const id = parseInt(body.id, 10);
      const action = String(body.action || '');
      if (!id) return errR(400, '缺少申请 id');
      const row = await env.DB.prepare('SELECT * FROM applies WHERE id=?').bind(id).first();
      if (!row) return errR(404, '申请不存在');
      if (row.status !== 'pending') return errR(409, '该申请已处理，请刷新');
      const now = Date.now();

      if (action === 'reject') {
        await env.DB.prepare("UPDATE applies SET status='rejected', done_at=? WHERE id=? AND status='pending'")
          .bind(now, id).run();
        return R(200, { ok: true });
      }
      if (action === 'approve') {
        /* 从码池挑一张未占用的星耀码（used 0→2 原子占用，防并发重复分配） */
        const pick = await env.DB.prepare(
          "SELECT code FROM codes WHERE plan='xingyao' AND used=0 ORDER BY created_at ASC LIMIT 1"
        ).first();
        if (!pick) return errR(409, '星耀码池已尽，无法通过该申请');
        const occ = await env.DB.prepare('UPDATE codes SET used=2 WHERE code=? AND used=0').bind(pick.code).run();
        if (!occ.meta || occ.meta.changes !== 1) return errR(409, '码池并发变动，请重试');
        const upd = await env.DB.prepare(
          "UPDATE applies SET status='approved', code=?, done_at=? WHERE id=? AND status='pending'"
        ).bind(pick.code, now, id).run();
        if (!upd.meta || upd.meta.changes !== 1) {
          /* 回滚码占用 */
          await env.DB.prepare('UPDATE codes SET used=0 WHERE code=? AND used=2').bind(pick.code).run();
          return errR(409, '申请状态已变化，请刷新');
        }
        return R(200, { ok: true, code: pick.code });
      }
      return errR(400, 'action 须为 approve 或 reject');
    }
  }

  /* 福利：一键重置全部 Key 额度（used 归零 + 重新开始 30 天周期；一次性套餐只归零） */
  if (path === '/api/admin/reset-all' && request.method === 'POST') {
    const now = Date.now();
    const r = await env.DB.prepare('UPDATE keys SET used=0, period_start=?').bind(now).run();
    const count = (r.meta && r.meta.changes) || 0;
    await env.DB.prepare(
      "INSERT INTO meta (k, v) VALUES ('welfare_reset', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v"
    ).bind(JSON.stringify({ at: now, count })).run();
    return R(200, { ok: true, at: now, keys_reset: count });
  }

  /* 全员福利：一键给全部 Key 发 双倍额度 / 加量额度 / 延期卡
   * 每个 Key 逐个生效并写入一条福利记录（seen=0）→ 各客户端启动/轮询时弹窗 + 横幅；
   * 延期卡对一次性套餐（无刷新周期）自动跳过。D1 batch 上限 100 条语句 → 分批执行 */
  if (path === '/api/admin/grant-all' && request.method === 'POST') {
    let body;
    try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
    const type = String(body.type || '');
    if (!['double', 'bonus', 'extend'].includes(type)) {
      return errR(400, '全员福利类型可选：double（双倍额度）/ bonus（加量额度）/ extend（延期卡）');
    }
    let value = 0;
    if (type === 'bonus') {
      value = parseInt(body.value, 10) || 0;
      if (value < 1 || value > 100000) return errR(400, '加量面值须为 1~100000 AP 的整数');
    }
    if (type === 'extend') {
      value = parseInt(body.value, 10) || 0;
      if (value < 1 || value > 3650) return errR(400, '延期天数须为 1~3650 的整数');
    }
    const rows = (await env.DB.prepare('SELECT key, plan, period_start FROM keys').all()).results || [];
    const now = Date.now();
    const stmts = [];
    let affected = 0, skipped = 0;
    for (const r of rows) {
      const oncePlan = !!(PLANS[r.plan] || {}).once;
      if (type === 'extend') {
        if (oncePlan) { skipped++; continue; }
        const curEnd = (r.period_start || now) + PERIOD_MS;
        const newEnd = Math.max(curEnd, now) + value * 24 * 3600 * 1000;
        stmts.push(env.DB.prepare('UPDATE keys SET period_start=? WHERE key=?').bind(newEnd - PERIOD_MS, r.key));
      } else if (type === 'double') {
        stmts.push(env.DB.prepare('UPDATE keys SET quota_month = quota_month * 2 WHERE key=?').bind(r.key));
      } else {
        stmts.push(env.DB.prepare('UPDATE keys SET quota_month = quota_month + ? WHERE key=?').bind(value * AP, r.key));
      }
      stmts.push(env.DB.prepare(
        'INSERT INTO cards (code, type, value, used, created_at, used_at, used_by, seen) VALUES (?,?,?,1,?,?,?,0)'
      ).bind(genCardCode(), type, value, now, now, r.key));
      affected++;
    }
    for (let i = 0; i < stmts.length; i += 80) {
      await env.DB.batch(stmts.slice(i, i + 80));
    }
    const msg = type === 'double'
      ? '已为全员发放【双倍额度】：' + affected + ' 个 Key 额度上限翻倍（×2）'
      : type === 'bonus'
        ? '已为全员发放【加量额度】：' + affected + ' 个 Key 额度上限 +' + value + 'AP'
        : '已为全员发放【延期卡】：' + affected + ' 个 Key 刷新时间顺延 +' + value + ' 天'
          + (skipped ? '（跳过 ' + skipped + ' 个一次性套餐）' : '');
    const last = JSON.stringify({ at: now, type, value, affected, skipped });
    await env.DB.prepare(
      "INSERT INTO meta (k, v) VALUES ('welfare_bulk_last', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v"
    ).bind(last).run();
    return R(200, { ok: true, type, value, affected, skipped, message: msg, at: now });
  }

  /* 福利发放：列表（含客户端展示状态）+ 按 Key 直接发放（重置卡 / 双倍额度 / 加量额度）
   * 发放即生效，同时写入 cards 记录（seen=0），客户端启动/轮询 /api/grants 时弹窗展示 */
  if (path === '/api/admin/cards') {
    if (request.method === 'GET') {
      const rows = (await env.DB.prepare(
        'SELECT code, type, value, used, created_at, used_at, used_by, seen, seen_at FROM cards ORDER BY created_at DESC LIMIT 200'
      ).all()).results;
      let reset = null, bulk = null;
      try {
        const rr = await env.DB.prepare("SELECT v FROM meta WHERE k='welfare_reset'").first();
        if (rr) reset = JSON.parse(rr.v);
        const br = await env.DB.prepare("SELECT v FROM meta WHERE k='welfare_bulk_last'").first();
        if (br) bulk = JSON.parse(br.v);
      } catch {}
      return R(200, { cards: rows, reset, bulk, types: CARD_TYPES });
    }
    if (request.method === 'POST') {
      let body;
      try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
      const key = String(body.key || '').trim();
      const type = String(body.type || '');
      if (!key) return errR(400, '请选择要发放福利的 API Key');
      if (!CARD_TYPES[type]) return errR(400, '福利类型无效，可选：' + Object.keys(CARD_TYPES).join(' / '));
      const krow = await env.DB.prepare('SELECT * FROM keys WHERE key=?').bind(key).first();
      if (!krow) return errR(404, 'API Key 不存在，请核对');
      let value = 0;
      if (type === 'bonus') {
        value = parseInt(body.value, 10) || 0;
        if (value < 1 || value > 100000) return errR(400, '加量面值须为 1~100000 AP 的整数');
      }
      if (type === 'extend') {
        value = parseInt(body.value, 10) || 0;
        if (value < 1 || value > 3650) return errR(400, '延期天数须为 1~3650 的整数');
        if ((PLANS[krow.plan] || {}).once) {
          return errR(400, '该 Key 为一次性额度套餐（无刷新周期），不能使用延期卡');
        }
      }
      const now = Date.now();
      if (type === 'reset') {
        await env.DB.prepare('UPDATE keys SET used=0, period_start=? WHERE key=?').bind(now, key).run();
      } else if (type === 'double') {
        await env.DB.prepare('UPDATE keys SET quota_month = quota_month * 2 WHERE key=?').bind(key).run();
      } else if (type === 'bonus') {
        await env.DB.prepare('UPDATE keys SET quota_month = quota_month + ? WHERE key=?').bind(value * AP, key).run();
      } else if (type === 'extend') {
        /* 延期：从当前刷新时间（若已过期则从现在）起顺延 value 天 → period_start = 新刷新时间 - 30 天 */
        const curEnd = (krow.period_start || now) + PERIOD_MS;
        const newEnd = Math.max(curEnd, now) + value * 24 * 3600 * 1000;
        await env.DB.prepare('UPDATE keys SET period_start=? WHERE key=?').bind(newEnd - PERIOD_MS, key).run();
      }
      const code = genCardCode();
      await env.DB.prepare(
        'INSERT INTO cards (code, type, value, used, created_at, used_at, used_by, seen) VALUES (?,?,?,1,?,?,?,0)'
      ).bind(code, type, value, now, now, key).run();
      const fresh = await env.DB.prepare('SELECT * FROM keys WHERE key=?').bind(key).first();
      const oncePlan = !!(PLANS[krow.plan] || {}).once;
      const msg = type === 'reset'
        ? '已发放【重置卡】：该 Key 已用额度归零，30 天周期重新开始'
        : type === 'double'
          ? '已发放【双倍额度】：该 Key 额度上限已翻倍（×2）'
          : type === 'extend'
            ? '已发放【延期卡】：该 Key 的额度刷新时间顺延 +' + value + ' 天'
            : '已发放【加量额度】：该 Key 额度上限 +' + value + 'AP';
      return R(200, {
        ok: true, id: code, type, type_name: CARD_TYPES[type].name, key, message: msg,
        quota_ap: Math.round(fresh.quota_month / AP), used: fresh.used,
        resets_at: oncePlan ? null : fresh.period_start + PERIOD_MS, created_at: now,
      });
    }
  }

  if (path === '/api/admin/channels') {
    if (request.method === 'GET') {
      const rows = (await env.DB.prepare('SELECT id, name, base_url, models, tier, enabled FROM channels ORDER BY id').all()).results;
      return R(200, { channels: rows });
    }
    if (request.method === 'POST') {
      let body;
      try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
      const name = String(body.name || '').trim();
      const baseUrl = String(body.baseUrl || '').trim().replace(/^["']+|["']+$/g, '').replace(/\/+$/, '');
      const apiKey = String(body.apiKey || '').trim().replace(/^["']+|["']+$/g, '');
      const models = Array.isArray(body.models) ? body.models.map(String).filter(Boolean) : [];
      const tier = ['standard', 'priority', 'flagship'].includes(body.tier) ? body.tier : 'standard';
      if (!name || !baseUrl || !apiKey || !models.length) return errR(400, 'name / baseUrl / apiKey / models 均不能为空');
      if (!/^https?:\/\//.test(baseUrl)) return errR(400, 'baseUrl 必须以 http(s):// 开头');
      await env.DB.prepare('INSERT INTO channels (name, base_url, api_key, models, tier, enabled) VALUES (?,?,?,?,?,1)')
        .bind(name, baseUrl, apiKey, JSON.stringify(models), tier).run();
      return R(200, { ok: true });
    }
  }

  if (path === '/api/admin/channel-toggle' && request.method === 'POST') {
    const body = await request.json().catch(() => ({}));
    await env.DB.prepare('UPDATE channels SET enabled = 1 - enabled WHERE id=?').bind(Number(body.id) || 0).run();
    return R(200, { ok: true });
  }

  if (path === '/api/admin/codes') {
    if (request.method === 'GET') {
      const rows = (await env.DB.prepare('SELECT code, plan, used, created_at, redeemed_at FROM codes ORDER BY created_at DESC LIMIT 200').all()).results;
      return R(200, { codes: rows });
    }
    if (request.method === 'POST') {
      let body;
      try { body = await request.json(); } catch { return errR(400, '请求体不是合法 JSON'); }
      const plan = String(body.plan || '');
      if (!PLANS[plan]) return errR(400, '套餐无效，可选：' + Object.keys(PLANS).join(', '));
      let count = Math.min(100, Math.max(1, parseInt(body.count, 10) || 1));
      /* 星耀计划：活动总池 100 亿 tokens = 100 张 × 1 亿，发码总量硬上限 100 张 */
      if (PLANS[plan].once) {
        const used = (await env.DB.prepare('SELECT COUNT(*) AS n FROM codes WHERE plan=?').bind(plan).first()) || { n: 0 };
        const left = 100 - used.n;
        if (left <= 0) return errR(400, '星耀计划兑换码已达 100 张总量上限（对应 100 亿 tokens 总池），不能再生成');
        count = Math.min(count, left);
      }
      const codes = [];
      for (let i = 0; i < count; i++) codes.push(genCode());
      const now = Date.now();
      await env.DB.batch(
        codes.map((c) => env.DB.prepare('INSERT INTO codes (code, plan, used, created_at) VALUES (?,?,0,?)').bind(c, plan, now))
      );
      return R(200, { codes });
    }
  }

  if (path === '/api/admin/keys' && request.method === 'GET') {
    const rows = (await env.DB.prepare(
      'SELECT key, plan, quota_month, used, period_start, created_at, status FROM keys ORDER BY created_at DESC LIMIT 200'
    ).all()).results;
    return R(200, { keys: rows });
  }

  if (path === '/api/admin/key-toggle' && request.method === 'POST') {
    const body = await request.json().catch(() => ({}));
    const k = String(body.key || '');
    if (!k) return errR(400, 'key 不能为空');
    await env.DB.prepare("UPDATE keys SET status = CASE WHEN status='active' THEN 'disabled' ELSE 'active' END WHERE key=?").bind(k).run();
    return R(200, { ok: true });
  }

  if (path === '/api/admin/stats' && request.method === 'GET') {
    const keysTotal = (await env.DB.prepare('SELECT COUNT(*) AS c FROM keys').first()).c;
    const keysActive = (await env.DB.prepare("SELECT COUNT(*) AS c FROM keys WHERE status='active'").first()).c;
    const codesTotal = (await env.DB.prepare('SELECT COUNT(*) AS c FROM codes').first()).c;
    const codesUsed = (await env.DB.prepare('SELECT COUNT(*) AS c FROM codes WHERE used=1').first()).c;
    const tokensUsed = (await env.DB.prepare('SELECT COALESCE(SUM(used),0) AS s FROM keys').first()).s;
    /* 访问统计（今日/近7日/累计 PV·UV） */
    const vToday = (await env.DB.prepare('SELECT COUNT(*) AS pv, COUNT(DISTINCT ip) AS uv FROM visits WHERE day = ?').bind(__dayCN(0)).first()) || {};
    const v7 = (await env.DB.prepare('SELECT COUNT(*) AS pv, COUNT(DISTINCT ip) AS uv FROM visits WHERE day >= ?').bind(__dayCN(6)).first()) || {};
    const vAll = (await env.DB.prepare('SELECT COUNT(*) AS pv, COUNT(DISTINCT ip) AS uv FROM visits').first()) || {};
    /* 下单统计（总数/待确认/已发Key/下单人数/已收款金额） */
    const oTotal = (await env.DB.prepare('SELECT COUNT(*) AS c FROM orders').first()).c;
    const oPending = (await env.DB.prepare("SELECT COUNT(*) AS c FROM orders WHERE status='pending'").first()).c;
    const oPaid = (await env.DB.prepare("SELECT COUNT(*) AS c FROM orders WHERE status='paid'").first()).c;
    const oPeople = (await env.DB.prepare("SELECT COUNT(DISTINCT contact) AS c FROM orders WHERE contact != ''").first()).c;
    const revenue = (await env.DB.prepare("SELECT COALESCE(SUM(CAST(price AS REAL)),0) AS s FROM orders WHERE status='paid'").first()).s;
    return R(200, {
      keys_total: keysTotal, keys_active: keysActive, codes_total: codesTotal, codes_used: codesUsed, tokens_used: tokensUsed,
      visits_today_pv: vToday.pv || 0, visits_today_uv: vToday.uv || 0,
      visits_7d_pv: v7.pv || 0, visits_7d_uv: v7.uv || 0,
      visits_total_pv: vAll.pv || 0, visits_total_uv: vAll.uv || 0,
      orders_total: oTotal, orders_pending: oPending, orders_paid: oPaid,
      orders_people: oPeople, revenue: revenue,
    });
  }

  return errR(404, '未知管理接口');
}

/* ---------- 主路由 ---------- */

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const path = url.pathname;
    const method = request.method;

    try {
      await ensureInit(env);

      if (method === 'OPTIONS') return new Response(null, { status: 204, headers: CORS });

      /* 页面 */
      if (method === 'GET') {
        if (path === '/' || path === '/index.html') { ctx.waitUntil(trackVisit(env, request)); return pageHome(request); }
        if (path === '/subscribe') {
          ctx.waitUntil(trackVisit(env, request));
          const settings = await getSettings(env);
          return pageSubscribe(env, settings);
        }
        if (path === '/redeem') { ctx.waitUntil(trackVisit(env, request)); return pageRedeem(); }
        if (path === '/register') { ctx.waitUntil(trackVisit(env, request)); return pageRegister(); }
        if (path === '/order') {
          ctx.waitUntil(trackVisit(env, request));
          const settings = await getSettings(env);
          return pageOrder(env, settings);
        }
        if (path === '/status') { ctx.waitUntil(trackVisit(env, request)); return pageStatus(); }
        if (path === '/docs') { ctx.waitUntil(trackVisit(env, request)); return pageDocs(request); }
        if (path === '/admin') return pageAdmin();
      }

      /* 公开 API */
      if (path === '/api/order' && method === 'POST') return apiOrderCreate(request, env);
      if (path === '/api/order' && method === 'GET') return apiOrderGet(request, env);
      if (path === '/api/redeem' && method === 'POST') return apiRedeem(request, env);
      if (path === '/api/grants' && method === 'GET') return apiGrants(request, env);
      if (path === '/api/grants/ack' && method === 'POST') return apiGrantsAck(request, env);
      if (path === '/api/register' && method === 'POST') return apiRegister(request, env);
      if (path === '/api/status' && method === 'GET') return apiStatus(request, env);
      if (path === '/api/xingyao/stats' && method === 'GET') return apiXingyaoStats(env);
      if (path === '/api/xingyao/apply' && method === 'POST') return apiXingyaoApply(request, env);
      if (path === '/api/track' && method === 'GET') { ctx.waitUntil(trackVisit(env, request)); return R(200, { ok: true }); }

      /* 管理 API */
      if (path.startsWith('/api/admin/')) return handleAdmin(request, env, path);

      /* OpenAI 兼容 */
      if (path === '/v1/models' && method === 'GET') return apiModels(env, request);
      if (path === '/v1/chat/completions' && method === 'POST') return apiChat(request, env, ctx);

      return errR(404, '接口不存在：' + method + ' ' + path, 'not_found');
    } catch (e) {
      return errR(500, '网关内部错误：' + (e && e.message ? e.message : String(e)));
    }
  },
};
