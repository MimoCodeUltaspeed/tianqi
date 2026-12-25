-- ============================================================
-- 天启 API 网关 · D1 数据库结构（参考）
-- 说明：Worker 首次收到请求时会自动建表（幂等），本文件仅作参考，
--       无需手动执行。
-- ============================================================

CREATE TABLE IF NOT EXISTS meta (
  k TEXT PRIMARY KEY,
  v TEXT NOT NULL
);

-- 兑换码（管理后台生成；用户扫码付款后由客服发放）
CREATE TABLE IF NOT EXISTS codes (
  code         TEXT PRIMARY KEY,   -- TQ-XXXXX-XXXXX-XXXXX
  plan         TEXT NOT NULL,     -- spark/firefly/sun/galaxy/universe/infinite
  used         INTEGER DEFAULT 0,
  created_at   INTEGER,
  redeemed_at  INTEGER,
  redeemed_key TEXT
);

-- API Key（兑换而来，用户身份）
CREATE TABLE IF NOT EXISTS keys (
  key          TEXT PRIMARY KEY,  -- sk-tq-xxxx
  plan         TEXT NOT NULL,
  quota_month  INTEGER NOT NULL, -- 每周期额度（token 数，1AP = 10万）
  used         INTEGER DEFAULT 0,
  period_start INTEGER NOT NULL, -- 30 天一轮自动刷新
  created_at   INTEGER,
  status       TEXT DEFAULT 'active',
  note         TEXT DEFAULT ''
);

-- 福利发放记录（管理后台按 Key 直接发放生效；客户端首页横幅/弹窗展示）
-- type：reset 重置卡 / double 双倍额度 / bonus 加量额度（value 单位 AP）
--       extend 延期卡（value 单位天：下次刷新时间顺延，period_start 对应后移）
-- seen：0=客户端尚未弹窗展示，1=已展示（客户端 POST /api/grants/ack 标记）
CREATE TABLE IF NOT EXISTS cards (
  code       TEXT PRIMARY KEY,  -- GRT-XXXXX-XXXXX-XXXXX（记录编号）
  type       TEXT NOT NULL,     -- reset | double | bonus
  value      INTEGER DEFAULT 0,
  used       INTEGER DEFAULT 1, -- 已直接生效
  created_at INTEGER,
  used_at    INTEGER,
  used_by    TEXT DEFAULT '',   -- 发放到的 API Key
  seen       INTEGER DEFAULT 0,
  seen_at    INTEGER
);

-- 上游渠道（聚合的模型服务商，管理后台配置）
CREATE TABLE IF NOT EXISTS channels (
  id       INTEGER PRIMARY KEY AUTOINCREMENT,
  name     TEXT,
  base_url TEXT,                 -- 如 https://api.deepseek.com/v1
  api_key  TEXT,
  models   TEXT,                 -- JSON 数组，如 ["deepseek-chat"]
  tier     TEXT DEFAULT 'standard', -- 模型通道：standard/priority/flagship
                               --   standard = 星火/流萤可用，priority = 曜日起，flagship = 星河起
  enabled  INTEGER DEFAULT 1
);
