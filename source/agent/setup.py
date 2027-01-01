"""天启 API 接入配置向导。

用法：
  python -m agent.setup                 # 交互向导
  python -m agent.setup --show          # 查看当前配置（Key 打码）
  python -m agent.setup --check         # 连通性测试
  python -m agent.setup --reset         # 清除接入配置
  python -m agent.setup --mode xiaomi [--model 模型ID]
  python -m agent.setup --mode external --base-url URL --model NAME --key KEY

Key 只进配置文件与请求头，任何输出一律打码。
"""
from __future__ import annotations

import argparse
import getpass
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

from . import provider as prov
from .llm import USER_AGENT


def mask_key(key: str) -> str:
    """Key 打码：只保留前后各 4 位；短 Key 全遮。"""
    k = str(key or "")
    if len(k) <= 10:
        return "***"
    return f"{k[:4]}...{k[-4:]}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m agent.setup",
        description="天启 API 接入配置向导",
    )
    p.add_argument("--mode", choices=list(prov.MODES), help="接入模式")
    p.add_argument("--base-url", help="外部模式：接口地址（以 /v1 结尾）")
    p.add_argument("--model", help="模型 ID（缺省用各模式默认值）")
    p.add_argument("--key", help="外部模式：API Key（不回显到日志）")
    p.add_argument("--show", action="store_true", help="查看当前配置")
    p.add_argument("--check", action="store_true", help="连通性测试")
    p.add_argument("--reset", action="store_true", help="清除接入配置")
    p.add_argument("--path", help="配置文件路径（默认 ~/.tianqi/provider.json）")
    p.add_argument("--auth-path", help="小米凭证路径（默认本机 mimocode auth.json）")
    return p


def configure(mode: str, base_url: str | None = None, model: str | None = None,
              key: str | None = None, provider_path: Path | None = None,
              auth_path: Path | None = None) -> None:
    """校验并保存接入配置；失败抛 ProviderError（消息不含 Key）。"""
    ppath = Path(provider_path) if provider_path else prov.PROVIDER_PATH
    apath = Path(auth_path) if auth_path else prov.DEFAULT_AUTH_PATH
    if mode not in prov.MODES:
        raise prov.ProviderError(f"未知接入模式：{mode}")
    if mode == "xiaomi":
        # 先验证本机凭证可用，避免存下坏配置
        _base, _key = prov.read_xiaomi_auth(apath)
        if not _key:
            raise prov.ProviderError("本机 MiMo 凭证中的 key 为空")
        data: dict = {"mode": "xiaomi"}
        if model:
            data["model"] = model
    else:
        if not base_url or not str(base_url).strip():
            raise prov.ProviderError("外部接入需要接口地址（--base-url）")
        if not key or not str(key).strip():
            raise prov.ProviderError("外部接入需要 API Key（--key）")
        data = {
            "mode": "external",
            "base_url": str(base_url).strip().rstrip("/"),
            "api_key": str(key).strip(),
        }
        if model:
            data["model"] = model
    prov.save_provider(data, path=ppath)


def show_status(provider_path: Path | None = None,
                auth_path: Path | None = None) -> int:
    ppath = Path(provider_path) if provider_path else prov.PROVIDER_PATH
    apath = Path(auth_path) if auth_path else prov.DEFAULT_AUTH_PATH
    try:
        data = prov.load_provider(path=ppath)
    except prov.ProviderError as e:
        print(f"接入状态：配置文件异常 — {e}")
        return 1
    if not data or data.get("mode") not in prov.MODES:
        print("接入状态：未配置（运行 python -m agent.setup 完成接入）")
        return 0
    mode = data["mode"]
    print(f"接入状态：已配置（{mode}）")
    print(f"  配置文件：{ppath}")
    if mode == "external":
        print(f"  接口地址：{data.get('base_url', '')}")
        print(f"  模型：{data.get('model') or '（默认）'}")
        print(f"  Key：{mask_key(data.get('api_key', ''))}")
    else:
        try:
            base, k = prov.read_xiaomi_auth(apath)
            print(f"  接口地址：{base}")
            print(f"  模型：{data.get('model') or '（默认）'}")
            print(f"  凭证：本机 MiMo 登录（{mask_key(k)}）")
        except prov.ProviderError as e:
            print(f"  警告：本机凭证不可用 — {e}")
            return 1
    return 0


def check_connectivity(provider_path: Path | None = None,
                       auth_path: Path | None = None) -> int:
    """GET {base_url}/models 连通性测试；0=可达，1=失败。"""
    ppath = Path(provider_path) if provider_path else prov.PROVIDER_PATH
    apath = Path(auth_path) if auth_path else prov.DEFAULT_AUTH_PATH
    try:
        cfg = prov.resolve(path=ppath, auth_path=apath)
    except prov.ProviderError as e:
        print(f"无法检查：{e}", file=sys.stderr)
        return 1
    url = cfg["base_url"].rstrip("/") + "/models"
    req = urllib.request.Request(
        url, headers={
            "Authorization": f"Bearer {cfg['api_key']}",
            "User-Agent": USER_AGENT,
        })
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            print("服务可达，但认证失败（401）：Key 无效、过期或已撤销")
            return 1
        if e.code in (403, 404, 405):
            print(f"服务可达（HTTP {e.code}），该接口不提供模型列表；接入可用")
            return 0
        print(f"服务返回异常：HTTP {e.code}")
        return 1
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"网络不可达：{e}")
        return 1
    try:
        ids = [str(m.get("id")) for m in json.loads(body).get("data", [])][:5]
    except (json.JSONDecodeError, AttributeError, TypeError):
        ids = []
    if ids:
        print(f"连通正常，可用模型示例：{', '.join(ids)}")
    else:
        print("连通正常（/models 返回非标准 JSON，无法列出模型）")
    return 0


def interactive(provider_path: Path | None = None,
                auth_path: Path | None = None) -> int:
    """交互向导（仅在 TTY 下进入）。"""
    ppath = Path(provider_path) if provider_path else prov.PROVIDER_PATH
    apath = Path(auth_path) if auth_path else prov.DEFAULT_AUTH_PATH
    print("天启 · API 接入向导")
    show_status(ppath, apath)
    print()
    print("选择接入方式：")
    print("  1. 小米 / MiMo（使用本机已登录账号）")
    print("  2. 外部 OpenAI 兼容服务（自填地址 / 模型 / Key）")
    try:
        choice = input("输入 1 或 2：").strip()
        if choice == "1":
            model = input("模型 ID（回车=默认）：").strip() or None
            configure("xiaomi", model=model, provider_path=ppath, auth_path=apath)
        elif choice == "2":
            base_url = input("接口地址 base_url（如 https://api.deepseek.com/v1）：").strip()
            model = input("模型名（如 deepseek-chat）：").strip()
            try:
                key = getpass.getpass("API Key（输入不回显）：").strip()
            except Exception:
                key = input("API Key：").strip()
            configure("external", base_url=base_url, model=model or None,
                      key=key, provider_path=ppath, auth_path=apath)
        else:
            print("已取消")
            return 2
    except (EOFError, KeyboardInterrupt):
        print()
        print("已取消")
        return 2
    except prov.ProviderError as e:
        print(f"配置失败：{e}", file=sys.stderr)
        return 1
    print(f"已保存到 {ppath}（Key 不会显示）")
    try:
        ans = input("现在做连通性测试？[Y/n]：").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print()
        return 0
    if ans in ("", "y", "yes"):
        return check_connectivity(ppath, apath)
    return 0


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    ppath = Path(args.path) if args.path else prov.PROVIDER_PATH
    apath = Path(args.auth_path) if args.auth_path else prov.DEFAULT_AUTH_PATH

    if args.reset:
        if ppath.is_file():
            ppath.unlink()
            print(f"已清除接入配置：{ppath}")
        else:
            print("接入配置本就不存在，无需清除")
        return 0
    if args.show:
        return show_status(ppath, apath)
    if args.check:
        return check_connectivity(ppath, apath)
    if args.mode:
        try:
            configure(args.mode, base_url=args.base_url, model=args.model,
                      key=args.key, provider_path=ppath, auth_path=apath)
        except prov.ProviderError as e:
            print(f"配置失败：{e}", file=sys.stderr)
            return 1
        print(f"已保存到 {ppath}（Key 不会显示）")
        # 非交互模式顺带做连通性测试（仅提示，不影响保存结果）
        check_connectivity(ppath, apath)
        return 0
    if not sys.stdin.isatty():
        print("非交互环境请带参数使用，例如：" + chr(10) +
              "  python -m agent.setup --mode external --base-url URL " +
              "--model NAME --key KEY" + chr(10) +
              "详见 python -m agent.setup --help", file=sys.stderr)
        return 2
    return interactive(ppath, apath)


if __name__ == "__main__":
    raise SystemExit(main())
