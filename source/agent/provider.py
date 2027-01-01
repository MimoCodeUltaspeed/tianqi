"""天启个人版 API 接入配置。

- 配置文件：~/.tianqi/provider.json
- 无默认模式：未配置时拒绝启动对话，并引导 setup
- key 只进请求头 / 本机配置，不写日志
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

# TIANQI_HOME 可重定向配置目录（Docker 镜像 / 便携隔离环境用；缺省 ~/.tianqi）
_TQ_HOME = os.environ.get("TIANQI_HOME")
PROVIDER_PATH = (Path(_TQ_HOME) / "provider.json" if _TQ_HOME
                 else Path.home() / ".tianqi" / "provider.json")
DEFAULT_AUTH_PATH = Path.home() / ".local" / "share" / "mimocode" / "auth.json"
DEFAULT_MODE = None
MODES = ("xiaomi", "external")

# 天启官方网关（一键领取 / 额度查询）
GATEWAY_BASE = "https://api.tianqi-agent.com"
GATEWAY_V1 = GATEWAY_BASE + "/v1"
# Cloudflare 会 403 拦截 Python 默认 UA（Python-urllib/3.x）
GATEWAY_UA = "TianQi/2.1"

GET_KEY_STEPS = {
    "xiaomi": [
        "1. 打开小米 / MiMo 开放平台并登录你的账号",
        "2. 进入控制台，找到 API Key 或 Token Plan 页面",
        "3. 创建新 Key，或复制已有 Key（不要发到聊天群）",
        "4. 点登录录框，把 Key 粘贴进去并保存",
        "说明：小米模式会自动使用本机 MiMo 登录凭证；若使用共享 Key，可选填。",
    ],
    "external": [
        "0. 【推荐】天启官方网关：点下方「🚀 免费领取天启 Key」，"
        "一键拿 100AP/月（1000 万 tokens）免费额度，16 个免费模型随便用",
        "1. 或选一家 OpenAI 兼容服务商（如 DeepSeek、硅基流动等）",
        "2. 注册登录后，在控制台创建 API Key",
        "3. 复制文档里的接口地址（base_url，一般以 /v1 结尾）",
        "4. 复制可用的模型名（如 deepseek-chat）",
        "5. 在本向导里填写 base_url、模型名、Key 并保存",
    ],
}


class ProviderError(Exception):
    """配置读写失败。消息中绝不包含 api_key。"""


class ProviderNotConfigured(ProviderError):
    """尚未完成 API 接入配置。"""


def load_provider(path: Path = PROVIDER_PATH) -> dict | None:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except json.JSONDecodeError:
        raise ProviderError(f"接入配置不是合法 JSON：{path}")
    if not isinstance(data, dict):
        raise ProviderError(f"接入配置格式错误：{path}")
    return data


def save_provider(data: dict, path: Path = PROVIDER_PATH) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def read_xiaomi_auth(
    auth_path: Path = DEFAULT_AUTH_PATH,
) -> tuple[str, str]:
    """返回 (base_url, api_key)。"""
    try:
        data = json.loads(Path(auth_path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ProviderError(f"找不到认证文件：{auth_path}")
    except json.JSONDecodeError:
        raise ProviderError(f"认证文件不是合法 JSON：{auth_path}")
    try:
        entry = data["xiaomi"]
        base_url = entry["metadata"]["base_url"]
        api_key = entry["key"]
    except (KeyError, TypeError):
        raise ProviderError(
            f"认证文件缺少 xiaomi.metadata.base_url 或 xiaomi.key：{auth_path}"
        )
    if not api_key:
        raise ProviderError(f"认证文件中 xiaomi.key 为空：{auth_path}")
    return str(base_url), str(api_key)


def is_configured(
    path: Path = PROVIDER_PATH, auth_path: Path = DEFAULT_AUTH_PATH
) -> bool:
    data = load_provider(path)
    if not data:
        return False
    mode = data.get("mode")
    if mode == "xiaomi":
        try:
            read_xiaomi_auth(auth_path)
            return True
        except ProviderError:
            return False
    if mode == "external":
        return bool(data.get("api_key") and data.get("base_url"))
    return False


def resolve(
    path: Path = PROVIDER_PATH, auth_path: Path = DEFAULT_AUTH_PATH
) -> dict:
    """返回 {"mode","base_url","api_key","model"|None}。

    未配置时抛 ProviderNotConfigured。
    """
    data = load_provider(path)
    if not data or data.get("mode") not in MODES:
        raise ProviderNotConfigured(
            "尚未配置 API 接入。请运行 python -m agent.setup，"
            "或在桌面版打开「设置 → API 接入」。"
        )
    mode = data["mode"]
    if mode == "xiaomi":
        try:
            base_url, api_key = read_xiaomi_auth(auth_path)
        except ProviderError as e:
            # 凭证缺失/损坏 = 小米接入未就绪，按“未配置”语义上报
            raise ProviderNotConfigured(f"小米接入不可用：{e}") from e
        return {
            "mode": "xiaomi",
            "base_url": base_url,
            "api_key": api_key,
            "model": data.get("model") or None,
        }
    base_url = str(data.get("base_url") or "").rstrip("/")
    api_key = str(data.get("api_key") or "")
    if not base_url or not api_key:
        raise ProviderNotConfigured(
            "外部接入配置不完整（需要 base_url 与 api_key）。"
            "请运行 python -m agent.setup。"
        )
    return {
        "mode": "external",
        "base_url": base_url,
        "api_key": api_key,
        "model": data.get("model") or None,
    }


def _http_msg(e: urllib.error.HTTPError, prefix: str) -> str:
    """从网关 HTTP 错误响应提取 {error:{message}}；失败时退回状态码。"""
    try:
        body = json.loads(e.read().decode("utf-8"))
        msg = (body.get("error") or {}).get("message") or body.get("message") or ""
    except Exception:
        msg = ""
    return f"{prefix}：{msg}" if msg else f"{prefix}：HTTP {e.code}"


def gateway_root(base_url: str | None = None) -> str:
    """配置的 base_url（通常以 /v1 结尾）→ 网关根地址（/api/status、/api/grants 用）。"""
    b = str(base_url or "").strip().rstrip("/")
    if b.endswith("/v1"):
        b = b[:-3]
    return b or GATEWAY_BASE


def claim_free_key(base_url: str = GATEWAY_BASE, timeout: float = 15) -> dict:
    """一键注册领取天启免费星火 Key（100AP/月，仅 ×1 免费模型）。

    返回 {"key","plan","quota_ap"}；失败抛 ProviderError（消息绝不含 key）。
    """
    req = urllib.request.Request(
        base_url.rstrip("/") + "/api/register",
        data=b"{}",
        method="POST",
        headers={"Content-Type": "application/json",
                 "User-Agent": GATEWAY_UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ProviderError(_http_msg(e, "领取失败")) from e
    except Exception as e:
        raise ProviderError(f"网络错误，领取失败：{e}") from e
    key = str(data.get("key") or "") if isinstance(data, dict) else ""
    if not key:
        raise ProviderError("网关返回缺少 key，请稍后再试")
    return {
        "key": key,
        "plan": data.get("plan"),
        "quota_ap": data.get("quota_ap"),
    }


def fetch_quota(
    api_key: str, base_url: str = GATEWAY_BASE, timeout: float = 10
) -> dict:
    """查询天启网关额度。返回网关原始字段
    {plan, plan_name, quota_ap, quota, used, resets_at, ...}。
    """
    if not api_key:
        raise ProviderError("请先填写或领取 Key")
    url = (
        base_url.rstrip("/")
        + "/api/status?key="
        + urllib.parse.quote(api_key, safe="")
    )
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json",
                 "User-Agent": GATEWAY_UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ProviderError(_http_msg(e, "额度查询失败")) from e
    except Exception as e:
        raise ProviderError(f"网络错误，额度查询失败：{e}") from e
    if not isinstance(data, dict) or "quota" not in data:
        raise ProviderError("网关返回格式异常，请稍后再试")
    return data


def fetch_grants(
    api_key: str, base_url: str = GATEWAY_BASE, timeout: float = 10
) -> dict:
    """查询该 Key 的福利发放记录（客户端首页横幅 / 弹窗公告用）。

    返回网关原始字段 {grants, unseen, welfare}；
    失败抛 ProviderError（消息绝不含 key）。
    """
    if not api_key:
        raise ProviderError("请先填写或领取 Key")
    url = (
        base_url.rstrip("/")
        + "/api/grants?key="
        + urllib.parse.quote(api_key, safe="")
    )
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/json",
                 "User-Agent": GATEWAY_UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ProviderError(_http_msg(e, "福利查询失败")) from e
    except Exception as e:
        raise ProviderError(f"网络错误，福利查询失败：{e}") from e
    if not isinstance(data, dict) or "grants" not in data:
        raise ProviderError("网关返回格式异常，请稍后再试")
    return data


def ack_grants(
    api_key: str, ids=None, base_url: str = GATEWAY_BASE, timeout: float = 10
) -> dict:
    """客户端弹窗展示后标记福利已读（ids 省略 = 该 Key 全部未读）。"""
    if not api_key:
        raise ProviderError("请先填写或领取 Key")
    body = json.dumps({"key": api_key, "ids": list(ids or [])}).encode("utf-8")
    req = urllib.request.Request(
        base_url.rstrip("/") + "/api/grants/ack",
        data=body,
        method="POST",
        headers={"Content-Type": "application/json",
                 "Accept": "application/json",
                 "User-Agent": GATEWAY_UA},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        raise ProviderError(_http_msg(e, "福利确认失败")) from e
    except Exception as e:
        raise ProviderError(f"网络错误，福利确认失败：{e}") from e
    return data if isinstance(data, dict) else {}
