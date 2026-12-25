/* 天启站点合并层（Pages Advanced Mode）
 * tianqi-agent.com 单域名入口：
 *   - 静态资源（首页/文章/css/js/img）→ env.ASSETS 原样返回
 *   - 网关路径（/v1 /api /docs /subscribe /order /redeem /status /admin）→ 转发 tianqi-gw
 *
 * 网关路径三级转发（按优先级）：
 *   1) Pages 服务绑定 env.GW → tianqi-gw（同账号内部直连，不依赖 DNS/域名，域名挂起也能用）
 *   2) HTTPS 反代 api.tianqi-agent.com（主域直连）
 *   3) HTTPS 反代 tianqi-gw.tianqigw.workers.dev（workers.dev 备域，国内网络可能不可达）
 */
const GW_PRIMARY = 'https://api.tianqi-agent.com';
const GW_FALLBACK = 'https://tianqi-gw.tianqigw.workers.dev';
const GW_PREFIXES = ['/v1', '/api', '/docs', '/subscribe', '/order', '/redeem', '/register', '/status', '/admin'];

function isGatewayPath(p) {
  return GW_PREFIXES.some((x) => p === x || p.startsWith(x + '/'));
}

function forward(request, target, body) {
  const hasBody = !(request.method === 'GET' || request.method === 'HEAD');
  return new Request(target, {
    method: request.method,
    headers: request.headers,
    body: hasBody ? body : undefined,
    redirect: 'manual',
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (isGatewayPath(url.pathname)) {
      // 请求体先读成内存，多次重试时不会被消费掉
      const hasBody = !(request.method === 'GET' || request.method === 'HEAD');
      const body = hasBody ? await request.arrayBuffer() : undefined;

      // 1) 服务绑定直连（保留原始 URL 作为 origin，返回里的 api_base/文档链接指向当前访问域名）
      if (env && env.GW && typeof env.GW.fetch === 'function') {
        try {
          return await env.GW.fetch(forward(request, url.toString(), body));
        } catch (e) { /* 绑定异常 → 走 HTTPS 回退 */ }
      }

      // 2) HTTPS 反代：主域 → workers.dev 备域
      let lastErr = null;
      for (const base of [GW_PRIMARY, GW_FALLBACK]) {
        try {
          return await fetch(forward(request, base + url.pathname + url.search, body));
        } catch (e) {
          lastErr = e;
        }
      }
      return new Response(
        JSON.stringify({
          error: {
            message: '网关暂不可用：' + ((lastErr && lastErr.message) || 'unknown'),
            type: 'gateway_unavailable',
          },
        }),
        { status: 502, headers: { 'Content-Type': 'application/json; charset=utf-8' } },
      );
    }

    // 其余全部交给静态资源（含 /article → article.html 的干净 URL 解析）
    return env.ASSETS.fetch(request);
  },
};
