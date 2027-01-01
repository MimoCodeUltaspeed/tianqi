"""天启权限与安全策略。

- 分级：read/write（受 workdir 沙箱约束）/ exec（命令）/ net（网络）
- 模式：safe（默认——危险命令与网络访问需人工确认）/ auto（放行，黑名单仍生效）
- 危险命令识别：classify_command（Windows + Unix 常见破坏性命令）
- 确认回调：set_confirmer(fn)；未注册回调时危险操作一律拒绝（fail-safe）

配置文件：~/.tianqi/permissions.json（mode / deny / confirm_net）
命令行：python -m agent.permissions [--show | --mode safe|auto]
"""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path

POLICY_PATH = Path.home() / ".tianqi" / "permissions.json"

NET_TOOLS = frozenset({"web_search", "web_fetch"})
EXEC_TOOLS = frozenset({"run_command", "git", "run_tests"})

DEFAULT_POLICY = {
    "mode": "safe",        # safe | auto
    "deny": [],            # 黑名单子串（两种模式下都生效）
    "confirm_net": True,   # safe 模式下网络工具需确认
}


class PermissionDenied(Exception):
    """权限拒绝；由 tools 转成 ERROR 回喂 LLM。"""


# 危险命令特征（任一命中即视为危险）
DANGEROUS_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\brm\s+-[a-z]*r", re.I), "递归删除（rm -r*）"),
    (re.compile(r"\brm\s+-[a-z]*f", re.I), "强制删除（rm -f）"),
    (re.compile(r"\bdel\b[^\n]*/[sfq]", re.I), "递归/强制删除（del /s|/f）"),
    (re.compile(r"\brd\s+/s", re.I), "递归删除目录（rd /s）"),
    (re.compile(r"\bRemove-Item\b[^\n]*-Recurse", re.I),
     "递归删除（Remove-Item -Recurse）"),
    (re.compile(r"\bformat\s+[a-z]:", re.I), "格式化磁盘"),
    (re.compile(r"\bmkfs\b", re.I), "格式化文件系统（mkfs）"),
    (re.compile(r"\bdiskpart\b", re.I), "磁盘分区操作（diskpart）"),
    (re.compile(r"\bdd\b[^\n]*of=", re.I), "直接写磁盘（dd）"),
    (re.compile(r"\breg\s+delete\b", re.I), "删除注册表"),
    (re.compile(r"\bshutdown\b", re.I), "关机/重启"),
    (re.compile(r"\breboot\b|\bpoweroff\b|\bhalt\b", re.I), "关机/重启"),
    (re.compile(r"\btaskkill\b\s+/f", re.I), "强杀进程（taskkill /f）"),
    (re.compile(r"\bicacls\b", re.I), "修改权限（icacls）"),
    (re.compile(r"\bcipher\s+/w", re.I), "擦除磁盘数据（cipher /w）"),
    (re.compile(r"\bsudo\b", re.I), "提权执行（sudo）"),
    (re.compile(r">\s*/dev/sd[a-z]", re.I), "直写块设备"),
    (re.compile(r"\bgit\s+push\b[^\n]*--force", re.I), "强制推送（push --force）"),
    (re.compile(r"\bgit\s+reset\s+--hard", re.I), "硬重置（git reset --hard）"),
    (re.compile(r"\bgit\s+clean\s+-[a-z]*f", re.I), "强制清理（git clean -f）"),
]


def classify_command(cmd: str) -> str | None:
    """返回危险原因；正常命令返回 None。"""
    for rx, reason in DANGEROUS_RULES:
        if rx.search(cmd or ""):
            return reason
    return None


# ---------- 确认回调（fail-safe：无回调即拒绝） ----------

_confirmer = None


def set_confirmer(fn) -> None:
    """注册确认回调 fn(description) -> bool；fn=None 清除。"""
    global _confirmer
    _confirmer = fn


def request_confirm(description: str) -> bool:
    if _confirmer is None:
        return False
    try:
        return bool(_confirmer(description))
    except Exception:
        return False


def _git_command_line(args: dict) -> str:
    """为 git 工具拼一条用于分类的命令行（不执行）。"""
    action = str((args or {}).get("action") or "status")
    if action == "commit":
        return f"git commit -m {(args or {}).get('message') or ''}"
    return f"git {action}"


class Policy:
    """权限策略：load 自配置文件，缺省用默认值。"""

    def __init__(self, data: dict | None = None, path: Path | None = None):
        self.path = Path(path) if path else POLICY_PATH
        merged = dict(DEFAULT_POLICY)
        if isinstance(data, dict):
            merged.update(data)
        self.data = merged

    @classmethod
    def load(cls, path: Path | None = None) -> "Policy":
        p = Path(path) if path else POLICY_PATH
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError, ValueError):
            data = None
        return cls(data if isinstance(data, dict) else None, path=p)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        tmp.replace(self.path)

    @property
    def mode(self) -> str:
        return "auto" if self.data.get("mode") == "auto" else "safe"

    def decide(self, tool_name: str, args: dict | None = None) -> tuple[str, str]:
        """返回 (allow|confirm|deny, 原因)。"""
        args = args or {}
        if tool_name == "browse":
            # open 是真实导航 → 按网络处理；其余动作（已开页面内）放行
            if args.get("action") == "open" and self.mode != "auto":
                if self.data.get("confirm_net", True):
                    target = args.get("url") or "browse"
                    return "confirm", f"网络访问：{target}"
            return "allow", ""
        if tool_name in NET_TOOLS:
            if self.mode == "auto":
                return "allow", ""
            if self.data.get("confirm_net", True):
                target = args.get("url") or args.get("query") or tool_name
                return "confirm", f"网络访问：{target}"
            return "allow", ""
        if tool_name in EXEC_TOOLS:
            cmd = (_git_command_line(args) if tool_name == "git"
                   else str(args.get("cmd") or ""))
            for pat in (self.data.get("deny") or []):
                pat = str(pat).strip()
                if pat and pat.lower() in cmd.lower():
                    return "deny", f"命令命中黑名单：{pat}"
            reason = classify_command(cmd)
            if reason:
                if self.mode == "auto":
                    return "allow", ""
                return "confirm", reason
            return "allow", ""
        # read/write 类工具：workdir 沙箱兜底
        return "allow", ""


# ---------- 命令行入口 ----------

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="python -m agent.permissions",
        description="天启权限策略查看与调整")
    p.add_argument("--show", action="store_true", help="查看当前策略（默认）")
    p.add_argument("--mode", choices=["safe", "auto"], help="切换模式")
    p.add_argument("--path", help="策略文件路径（默认 ~/.tianqi/permissions.json）")
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    path = Path(args.path) if args.path else POLICY_PATH
    policy = Policy.load(path)
    if args.mode:
        policy.data["mode"] = args.mode
        policy.save()
        print(f"已切换为 {args.mode} 模式：{path}")
        return 0
    print(f"策略文件：{path}")
    print(f"  模式：{policy.mode}" + ("（危险命令与网络访问需确认）"
                                     if policy.mode == "safe" else "（放行，黑名单仍生效）"))
    deny = policy.data.get("deny") or []
    print(f"  黑名单：{len(deny)} 条" + (f" {deny}" if deny else ""))
    print(f"  网络确认：{'开' if policy.data.get('confirm_net', True) else '关'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
