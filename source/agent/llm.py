"""天启 V1.0 — token-plan LLM 客户端（OpenAI 兼容）。

key 从 ~/.local/share/mimocode/auth.json 运行时读取，只进请求头，
绝不写入日志或异常消息。
"""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from pathlib import Path

from .context import estimate_messages, estimate_tokens

DEFAULT_MODEL = "xiaomi/mimo-v2.6-flash"
DEFAULT_AUTH_PATH = Path.home() / ".local" / "share" / "mimocode" / "auth.json"
# Cloudflare 会按 UA 拦截 Python 默认签名（error 1010），统一显式声明
USER_AGENT = "TianQi/1.0"


def build_usage(api_usage, messages, message) -> dict:
    """P4 用量核算：API 给了 usage 用真值，否则用上下文内核估算。

    返回 {prompt_tokens, completion_tokens, total_tokens, source}。
    """
    if api_usage and api_usage.get("total_tokens") is not None:
        return {
            "prompt_tokens": int(api_usage.get("prompt_tokens") or 0),
            "completion_tokens": int(api_usage.get("completion_tokens") or 0),
            "total_tokens": int(api_usage["total_tokens"]),
            "source": "api",
        }
    est_prompt = estimate_messages(messages)
    mc = message.get("content")
    if isinstance(mc, list):  # 多模态回复：只计文本部件
        est_completion = sum(
            estimate_tokens(str(p.get("text") or ""))
            for p in mc if isinstance(p, dict) and p.get("type") == "text")
    else:
        est_completion = estimate_tokens(str(mc or ""))
    tc = message.get("tool_calls")
    if tc:
        est_completion += estimate_tokens(
            json.dumps(tc, ensure_ascii=False)) // 2
    return {"prompt_tokens": est_prompt,
            "completion_tokens": est_completion,
            "total_tokens": est_prompt + est_completion,
            "source": "estimate"}


class LLMError(Exception):
    """LLM 调用失败。消息中绝不包含 api_key。"""


class LLMClient:
    def __init__(self, base_url: str, api_key: str, model: str = DEFAULT_MODEL,
                 timeout: float = 120):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.last_usage: dict | None = None

    @classmethod
    def from_auth(cls, model: str = DEFAULT_MODEL,
                  auth_path: Path = DEFAULT_AUTH_PATH) -> "LLMClient":
        try:
            data = json.loads(Path(auth_path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise LLMError(f"找不到认证文件：{auth_path}")
        except json.JSONDecodeError:
            raise LLMError(f"认证文件不是合法 JSON：{auth_path}")
        try:
            entry = data["xiaomi"]
            base_url = entry["metadata"]["base_url"]
            api_key = entry["key"]
        except (KeyError, TypeError):
            raise LLMError(
                f"认证文件缺少 xiaomi.metadata.base_url 或 xiaomi.key：{auth_path}"
            )
        if not api_key:
            raise LLMError(f"认证文件中 xiaomi.key 为空：{auth_path}")
        return cls(base_url=base_url, api_key=api_key, model=model)

    @classmethod
    def from_provider(cls, model: str | None = None,
                      provider_path=None,
                      auth_path: Path = DEFAULT_AUTH_PATH) -> "LLMClient":
        """按 ~/.tianqi/provider.json 加载；未配置抛 LLMError。"""
        from . import provider as prov

        ppath = Path(provider_path) if provider_path else prov.PROVIDER_PATH
        try:
            cfg = prov.resolve(path=ppath, auth_path=auth_path)
        except prov.ProviderNotConfigured as e:
            raise LLMError(str(e))
        except prov.ProviderError as e:
            raise LLMError(str(e))
        chosen = model or cfg.get("model")
        if not chosen:
            if cfg["mode"] == "xiaomi":
                chosen = DEFAULT_MODEL
            else:
                raise LLMError(
                    "外部接入未配置模型名。请运行 python -m agent.setup 补全。"
                )
        return cls(base_url=cfg["base_url"], api_key=cfg["api_key"], model=chosen)

    def list_models(self, timeout: float = 8) -> list[str]:
        """GET {base_url}/models 拉取可用模型 id 列表。

        失败（网络/404/格式不符）一律返回 []，调用方回落内置列表。
        key 只进请求头。
        """
        req = urllib.request.Request(
            f"{self.base_url}/models",
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "User-Agent": USER_AGENT,
            },
            method="GET",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except Exception:
            return []
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            return []
        out: list[str] = []
        for m in items:
            mid = m.get("id") if isinstance(m, dict) else None
            if isinstance(mid, str) and mid and mid not in out:
                out.append(mid)
        return out

    def chat(self, messages: list, tools: list | None = None) -> dict:
        """流式 POST /chat/completions，装配后返回 choices[0].message。

        传输始终 stream:true；content 增量回调实例属性 on_delta（若有）；
        成功后刷新 last_timing = {"ttft": 秒, "total": 秒}。
        """
        body: dict = {"model": self.model, "messages": messages, "stream": True}
        if tools:
            body["tools"] = tools
        payload = json.dumps(body).encode("utf-8")

        for attempt in range(2):
            req = urllib.request.Request(
                f"{self.base_url}/chat/completions",
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {self.api_key}",
                    "User-Agent": USER_AGENT,
                },
                method="POST",
            )
            try:
                resp = urllib.request.urlopen(req, timeout=self.timeout)
            except urllib.error.HTTPError as e:
                handled = self._raise_for_http(e, attempt)
                if handled:
                    continue  # 429 第一次：退避后重试
                raise AssertionError("unreachable")
            except TimeoutError:
                raise LLMError(f"请求超时（>{self.timeout}s）")
            except urllib.error.URLError as e:
                if "timed out" in str(e.reason).lower():
                    raise LLMError(f"请求超时（>{self.timeout}s）")
                raise LLMError(f"网络错误：{e.reason}")

            t0 = time.time()
            ttft: float | None = None
            parts: list = []
            reasoning_parts: list = []
            tool_acc: dict = {}
            finish: str | None = None
            usage: dict | None = None
            on_delta = getattr(self, "on_delta", None)
            on_reasoning = getattr(self, "on_reasoning", None)
            try:
                while True:
                    line = resp.readline()
                    if not line:
                        break
                    line = line.strip()
                    if not line.startswith(b"data:"):
                        continue
                    data = line[5:].strip()
                    if data == b"[DONE]":
                        break
                    try:
                        chunk = json.loads(data)
                    except (json.JSONDecodeError, UnicodeDecodeError):
                        continue
                    if ttft is None:
                        ttft = time.time() - t0
                    u = chunk.get("usage")
                    if (isinstance(u, dict)
                            and u.get("total_tokens") is not None):
                        usage = u
                    for ch in chunk.get("choices") or []:
                        delta = ch.get("delta") or {}
                        # 思考过程（DeepSeek/GLM 等推理模型：reasoning_content / reasoning 字段）
                        rtext = delta.get("reasoning_content") or delta.get("reasoning")
                        if rtext:
                            reasoning_parts.append(str(rtext))
                            if on_reasoning:
                                on_reasoning(str(rtext))
                        text = delta.get("content")
                        if text:
                            parts.append(text)
                            if on_delta:
                                on_delta(text)
                        for tc in delta.get("tool_calls") or []:
                            idx = int(tc.get("index", 0) or 0)
                            slot = tool_acc.setdefault(
                                idx, {"id": "", "name": "", "arguments": ""})
                            if tc.get("id"):
                                slot["id"] = tc["id"]
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                slot["name"] = fn["name"]
                            if fn.get("arguments"):
                                slot["arguments"] += fn["arguments"]
                        if ch.get("finish_reason"):
                            finish = ch["finish_reason"]
            except (TimeoutError, urllib.error.URLError, OSError) as e:
                raise LLMError(f"流中断：{e}")
            finally:
                try:
                    resp.close()
                except Exception:
                    pass

            total = time.time() - t0
            if finish is None:
                raise LLMError("流中断：未收到 finish_reason")
            self.last_timing = {
                "ttft": ttft if ttft is not None else total,
                "total": total,
            }
            message: dict = {"role": "assistant"}
            if reasoning_parts:
                message["reasoning_content"] = "".join(reasoning_parts)
            if parts:
                message["content"] = "".join(parts)
            if tool_acc:
                message["tool_calls"] = [
                    {"id": tool_acc[i]["id"], "type": "function",
                     "function": {"name": tool_acc[i]["name"],
                                  "arguments": tool_acc[i]["arguments"]}}
                    for i in sorted(tool_acc)
                ]
            self.last_usage = build_usage(usage, messages, message)
            return message

        raise LLMError("请求失败：429 限流，重试后仍失败")

    def _raise_for_http(self, e: urllib.error.HTTPError, attempt: int) -> bool:
        """返回 True 表示应重试（仅 429 第一次）；否则抛 LLMError。"""
        if e.code == 401:
            raise LLMError("认证失败（401）：token-plan key 无效、过期或已撤销")
        if e.code == 404:
            raise LLMError("模型不存在（404）：请检查 --model 是否为 provider/model 形式")
        if e.code == 429 and attempt == 0:
            try:
                e.read()
            except Exception:
                pass
            time.sleep(2)
            return True
        detail = ""
        try:
            detail = e.read().decode("utf-8", "replace")[:500]
        except Exception:
            pass
        raise LLMError(f"HTTP {e.code}: {detail}")
