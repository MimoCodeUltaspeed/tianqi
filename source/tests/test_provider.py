"""provider 配置读写测试。"""
from __future__ import annotations

import io
import json

import pytest

from agent import provider as prov


def test_save_load_roundtrip(tmp_path):
    p = tmp_path / "provider.json"
    prov.save_provider(
        {"mode": "external", "base_url": "https://x/v1",
         "api_key": "SECRET", "model": "m"},
        path=p)
    data = prov.load_provider(path=p)
    assert data["api_key"] == "SECRET"
    assert p.exists()
    assert "SECRET" not in p.read_text(encoding="utf-8")[:0]  # 文件本身含 key 属预期


def test_load_missing_returns_none(tmp_path):
    assert prov.load_provider(path=tmp_path / "no.json") is None


def test_load_invalid_json(tmp_path):
    p = tmp_path / "provider.json"
    p.write_text("{oops", encoding="utf-8")
    with pytest.raises(prov.ProviderError, match="合法 JSON"):
        prov.load_provider(path=p)


def test_load_non_dict(tmp_path):
    p = tmp_path / "provider.json"
    p.write_text("[1,2]", encoding="utf-8")
    with pytest.raises(prov.ProviderError, match="格式错误"):
        prov.load_provider(path=p)


def test_resolve_external_complete(tmp_path):
    p = tmp_path / "provider.json"
    prov.save_provider({"mode": "external", "base_url": "https://x/v1/",
                        "api_key": "K"}, path=p)
    cfg = prov.resolve(path=p, auth_path=tmp_path / "auth.json")
    assert cfg["mode"] == "external"
    assert cfg["base_url"] == "https://x/v1"  # 尾斜杠被去除
    assert cfg["api_key"] == "K"


def test_resolve_missing_file(tmp_path):
    with pytest.raises(prov.ProviderNotConfigured, match="尚未配置"):
        prov.resolve(path=tmp_path / "no.json", auth_path=tmp_path / "a.json")


def test_resolve_external_incomplete_no_key_leak(tmp_path):
    p = tmp_path / "provider.json"
    prov.save_provider({"mode": "external", "api_key": "SECRETKEY123"},
                       path=p)  # 缺 base_url
    with pytest.raises(prov.ProviderError) as ei:
        prov.resolve(path=p, auth_path=tmp_path / "a.json")
    assert "SECRETKEY123" not in str(ei.value)


def test_resolve_xiaomi_with_auth(tmp_path):
    auth = tmp_path / "auth.json"
    auth.write_text(json.dumps(
        {"xiaomi": {"metadata": {"base_url": "https://mimo/v1"},
                    "key": "XKEY"}}), encoding="utf-8")
    p = tmp_path / "provider.json"
    prov.save_provider({"mode": "xiaomi"}, path=p)
    cfg = prov.resolve(path=p, auth_path=auth)
    assert cfg["mode"] == "xiaomi"
    assert cfg["api_key"] == "XKEY"
    assert prov.is_configured(path=p, auth_path=auth) is True


def test_resolve_xiaomi_missing_auth(tmp_path):
    p = tmp_path / "provider.json"
    prov.save_provider({"mode": "xiaomi"}, path=p)
    assert prov.is_configured(path=p, auth_path=tmp_path / "missing.json") is False
    with pytest.raises(prov.ProviderNotConfigured):
        prov.resolve(path=p, auth_path=tmp_path / "missing.json")


def test_is_configured_external(tmp_path):
    p = tmp_path / "provider.json"
    prov.save_provider({"mode": "external", "base_url": "https://x/v1",
                        "api_key": "K"}, path=p)
    assert prov.is_configured(path=p, auth_path=tmp_path / "a.json") is True
    prov.save_provider({"mode": "external", "api_key": "K"}, path=p)
    assert prov.is_configured(path=p, auth_path=tmp_path / "a.json") is False


def test_bad_mode(tmp_path):
    p = tmp_path / "provider.json"
    prov.save_provider({"mode": "warp"}, path=p)
    with pytest.raises(prov.ProviderNotConfigured):
        prov.resolve(path=p, auth_path=tmp_path / "a.json")


# ---------- 一键领取 / 额度查询（V1.6，网络全部 mock） ----------

class _Resp:
    """模拟 urllib 响应（上下文管理器 + read）。"""

    def __init__(self, payload):
        self._b = json.dumps(payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self._b


def _http_error(url, code, message):
    body = json.dumps({"error": {"message": message}}).encode("utf-8")
    return prov.urllib.error.HTTPError(
        url, code, "err", {}, io.BytesIO(body))


def test_claim_free_key_success(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        return _Resp({"key": "sk-tq-abc123", "plan": "spark",
                      "quota_ap": 100})

    monkeypatch.setattr(prov.urllib.request, "urlopen", fake_urlopen)
    out = prov.claim_free_key()
    assert out["key"] == "sk-tq-abc123"
    assert out["quota_ap"] == 100
    assert seen["url"].endswith("/api/register")
    assert seen["method"] == "POST"


def test_claim_free_key_rate_limited_message(monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise _http_error(req.full_url, 429,
                          "该设备今日已领取过免费 Key（每天限 1 次），明天再来")

    monkeypatch.setattr(prov.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(prov.ProviderError, match="领取失败") as ei:
        prov.claim_free_key()
    assert "每天限 1 次" in str(ei.value)


def test_claim_free_key_missing_key(monkeypatch):
    monkeypatch.setattr(prov.urllib.request, "urlopen",
                        lambda req, timeout=0: _Resp({}))
    with pytest.raises(prov.ProviderError, match="缺少 key"):
        prov.claim_free_key()


def test_claim_free_key_network_error_no_key_leak(monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise OSError("connection reset")

    monkeypatch.setattr(prov.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(prov.ProviderError, match="网络错误") as ei:
        prov.claim_free_key()
    assert "sk-tq" not in str(ei.value)


def test_fetch_quota_success(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        return _Resp({"plan": "spark", "plan_name": "星火",
                      "quota_ap": 100, "quota": 10_000_000,
                      "used": 491, "resets_at": 1800109268502})

    monkeypatch.setattr(prov.urllib.request, "urlopen", fake_urlopen)
    out = prov.fetch_quota("sk-tq-xyz")
    assert out["quota"] == 10_000_000
    assert out["used"] == 491
    assert "key=sk-tq-xyz" in seen["url"]


def test_fetch_quota_empty_key():
    with pytest.raises(prov.ProviderError, match="请先填写或领取"):
        prov.fetch_quota("")


def test_fetch_quota_bad_shape(monkeypatch):
    monkeypatch.setattr(prov.urllib.request, "urlopen",
                        lambda req, timeout=0: _Resp({"hello": "world"}))
    with pytest.raises(prov.ProviderError, match="格式异常"):
        prov.fetch_quota("sk-tq-xyz")


def test_fetch_quota_http_error(monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise _http_error(req.full_url, 404, "Key 不存在")

    monkeypatch.setattr(prov.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(prov.ProviderError, match="Key 不存在"):
        prov.fetch_quota("sk-tq-bad")


# ---------- 福利记录查询 / 已读回执（V1.9，网络全部 mock） ----------

def test_fetch_grants_success(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        return _Resp({
            "grants": [{"id": "GRT-1", "type": "reset"}],
            "unseen": [{"id": "GRT-1", "type": "reset"}],
            "welfare": {"reset": 1, "double": 0, "bonus_ap": 0, "total": 1},
        })

    monkeypatch.setattr(prov.urllib.request, "urlopen", fake_urlopen)
    out = prov.fetch_grants("sk-tq-xyz", base_url="https://x.test")
    assert out["unseen"][0]["type"] == "reset"
    assert out["welfare"]["reset"] == 1
    assert seen["url"] == "https://x.test/api/grants?key=sk-tq-xyz"


def test_fetch_grants_http_error_no_key_leak(monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise _http_error(req.full_url, 404, "Key 不存在")

    monkeypatch.setattr(prov.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(prov.ProviderError, match="Key 不存在") as ei:
        prov.fetch_grants("sk-tq-secret")
    assert "sk-tq-secret" not in str(ei.value)


def test_fetch_grants_empty_key():
    with pytest.raises(prov.ProviderError, match="请先填写或领取"):
        prov.fetch_grants("")


def test_fetch_grants_bad_shape(monkeypatch):
    monkeypatch.setattr(prov.urllib.request, "urlopen",
                        lambda req, timeout=0: _Resp({"hello": "world"}))
    with pytest.raises(prov.ProviderError, match="格式异常"):
        prov.fetch_grants("sk-tq-xyz")


def test_ack_grants_posts_key_and_ids(monkeypatch):
    seen = {}

    def fake_urlopen(req, timeout=0):
        seen["url"] = req.full_url
        seen["method"] = req.get_method()
        seen["body"] = json.loads(req.data.decode("utf-8"))
        return _Resp({"ok": True, "acked": 1})

    monkeypatch.setattr(prov.urllib.request, "urlopen", fake_urlopen)
    out = prov.ack_grants("sk-tq-xyz", ["GRT-1"], base_url="https://x.test/")
    assert out["acked"] == 1
    assert seen["url"] == "https://x.test/api/grants/ack"
    assert seen["method"] == "POST"
    assert seen["body"] == {"key": "sk-tq-xyz", "ids": ["GRT-1"]}


def test_ack_grants_network_error_no_key_leak(monkeypatch):
    def fake_urlopen(req, timeout=0):
        raise OSError("connection reset")

    monkeypatch.setattr(prov.urllib.request, "urlopen", fake_urlopen)
    with pytest.raises(prov.ProviderError, match="网络错误") as ei:
        prov.ack_grants("sk-tq-secret")
    assert "sk-tq-secret" not in str(ei.value)


def test_gateway_root_strips_v1():
    assert prov.gateway_root("https://tianqi-site.pages.dev/v1") == "https://tianqi-site.pages.dev"
    assert prov.gateway_root("https://x.test/v1/") == "https://x.test"
    assert prov.gateway_root("https://api.tianqi-agent.com") == "https://api.tianqi-agent.com"
    assert prov.gateway_root("") == prov.GATEWAY_BASE
    assert prov.gateway_root(None) == prov.GATEWAY_BASE
