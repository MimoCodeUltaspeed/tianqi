# 天启 API 网关 · 部署手册（Cloudflare Workers + D1）

> 全程免费。部署完成后 7×24 永久在线，无需任何服务器。

## 一、前置条件

1. **Cloudflare 账号**（免费注册：https://dash.cloudflare.com/sign-up ，邮箱即可）
2. **域名 tianqi-agent.com**，且 DNS 托管到 Cloudflare：
   - Cloudflare 控制台 → Add a site（添加站点）→ 输入 `tianqi-agent.com` → 选 **Free 免费计划**
   - 按提示到域名注册商（腾讯云/阿里云等）把 **Nameserver（DNS 服务器）** 改成 Cloudflare 给的两个地址
   - 等待生效（几分钟到几小时）
3. **API Token**：控制台右上角头像 → My Profile → API Tokens → Create Token：
   - 用模板 **Edit Cloudflare Workers**（含 Workers Scripts 等权限）
   - 额外添加：Account → **D1 → Edit**；Account → **Workers Domains → Edit**；Zone → **DNS → Edit**（选 tianqi-agent.com）；User → **User Details → Read**
   - 生成后复制保存（只显示一次）

## 二、部署（命令行）

```powershell
# 1. 安装 wrangler（Node.js 自带 npm）
npm.cmd install -g wrangler

# 2. 创建 D1 数据库（把返回的 database_id 填进 wrangler.toml）
$env:CLOUDFLARE_API_TOKEN = "你的token"
wrangler d1 create tianqi-gw

# 3. 部署（在 gateway 目录下）
wrangler deploy
```

> 数据表无需手动创建：Worker 首次收到请求会自动建表（见 worker.js 的 ensureInit）。

## 三、绑定自定义域名

Cloudflare 控制台 → Workers & Pages → **tianqi-gw** → Settings → **Domains & Routes** → **Add** → Custom Domain → 填 `api.tianqi-agent.com`（自动配好 HTTPS 证书）。

> 不绑域名时只能用 `tianqi-gw.你的子域.workers.dev`，该域名在国内无法访问，**正式使用必须绑域名**。

## 四、初始化运营数据

1. 打开 `https://api.tianqi-agent.com/admin`
2. 首次访问：输入一个**管理密钥**（至少 8 位，自己记牢）→ 完成初始化
3. **上游渠道**：添加渠道（名称 / Base URL / 上游 API Key / 模型名列表）
   - 例：DeepSeek，`https://api.deepseek.com/v1`，Key 为 DeepSeek 的 sk-...，模型 `deepseek-chat, deepseek-reasoner`
   - 例：小米 MiMo 开放平台，`https://api.xiaomimimo.com/v1`，模型 `mimo-v2.6` 等
4. **设置**：填客服联系方式、收款码图片地址（收款码图片可传到官网仓库 img/ 下，用 GitHub Pages 链接）
5. **生成兑换码**：选套餐 → 数量 → 生成 → 发给付款用户

## 五、官网对接

官网 `js/config.js` 填入：

```js
window.TQ_API_BASE = "https://api.tianqi-agent.com";
```

提交推送后，官网所有「立即订阅 / 注册兑换 / API 文档」按钮自动生效。

## 六、用户使用流程

1. 官网价格区 → 订阅四步走 → 扫码付款 → 联系客服拿兑换码
2. 打开网关 `/redeem` → 输入兑换码 → 得到 `sk-tq-...` Key
3. 天启软件 → API 接入 → **外部 OpenAI 兼容**：
   - 接口地址：`https://api.tianqi-agent.com`
   - Key：`sk-tq-...`
   - 模型名：见网关 `/docs` 或 `/v1/models`
4. 额度在网关 `/status` 实时查询，每 30 天自动刷新

## 七、日常运营备忘

- 查看用户 Key 用量：`/admin` → API Key 列表
- 停用/启用某个 Key：列表右侧按钮
- 每天免费额度：10 万次请求 / 500 万次数据库读，内测绰绰有余
- 超出后升级 Workers 付费版 $5/月，无需改代码
