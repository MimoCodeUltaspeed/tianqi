/* 天启站点合并层（Pages Advanced Mode）
 * tianqi-agent.com 单域名入口：
 *   - 静态资源（首页/文章/css/js/img）→ env.ASSETS 原样返回
 *   - 网关路径（/v1 /api /docs /subscribe /order /redeem /status /admin）→ 反代 tianqi-gw
 * api.tianqi-agent.com 仍直连网关（桌面端 base_url / 旧链接零破坏）
 */
const GW = 'https://api.tianqi-agent.com';
const GW_PREFIXES = ['/v1', '/api', '/docs', '/subscribe', '/order', '/redeem', '/register', '/status', '/admin'];

function isGatewayPath(p) {
  return GW_PREFIXES.some((x) => p === x || p.startsWith(x + '/'));
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);

    if (isGatewayPath(url.pathname)) {
      const fwd = new Request(GW + url.pathname + url.search, {
        method: request.method,
        headers: request.headers,
        body: request.method === 'GET' || request.method === 'HEAD' ? undefined : request.body,
        redirect: 'manual',
      });
      const resp = await fetch(fwd);
      return new Response(resp.body, resp);
    }

    // 其余全部交给静态资源（含 /article → article.html 的干净 URL 解析）
    return env.ASSETS.fetch(request);
  },
};
