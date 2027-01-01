"""Python AST 感知编辑（L1）：符号大纲、按名替换、跨文件符号检索。

纯标准库（ast），字符串级 replace 的互补升级：
- outline：文件的函数/类/方法大纲（含限定名与行号）
- replace_symbol：按限定名精确替换整个定义（含装饰器，自动缩进，写回前验证可解析）
- iter_symbols：单文件符号遍历（供 find_symbol 全仓检索）
"""
from __future__ import annotations

import ast
import re

SYMBOL_TYPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


class PyAstError(Exception):
    """AST 编辑失败；由 tools 转成 ERROR 回喂 LLM。"""


def _kind(node) -> str:
    if isinstance(node, ast.ClassDef):
        return "class"
    if isinstance(node, ast.AsyncFunctionDef):
        return "async def"
    return "def"


def iter_symbols(text: str):
    """遍历符号 → (node, qualname, kind)。语法错误抛 PyAstError。"""
    try:
        tree = ast.parse(text)
    except SyntaxError as e:
        raise PyAstError(f"Python 语法错误（行 {e.lineno}）：{e.msg}")

    def walk(node, prefix):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, SYMBOL_TYPES):
                qual = f"{prefix}.{child.name}" if prefix else child.name
                yield child, qual, _kind(child)
                if isinstance(child, ast.ClassDef):
                    yield from walk(child, qual)
            elif isinstance(child, (ast.If, ast.With, ast.For, ast.While)):
                # try/with/for 内的定义也收（如 __main__ 守卫内）
                yield from walk(child, prefix)

    yield from walk(tree, "")


def outline(text: str) -> list:
    """文件符号大纲：[{name, qualname, kind, line, end}]。"""
    out = []
    for node, qual, kind in iter_symbols(text):
        start = node.lineno
        if getattr(node, "decorator_list", None):
            start = min(d.lineno for d in node.decorator_list)
        out.append({"name": node.name, "qualname": qual, "kind": kind,
                    "line": start, "end": node.end_lineno})
    return out


def _find_symbol_node(text: str, name: str):
    """按限定名（或唯一短名）找符号；歧义/缺失抛 PyAstError。"""
    matches = [(node, qual, kind)
               for node, qual, kind in iter_symbols(text)
               if qual == name or node.name == name]
    if not matches:
        available = ", ".join(q for _n, q, _k in iter_symbols(text))[:400]
        raise PyAstError(f"找不到符号：{name}。现有符号：{available or '（空）'}")
    if len(matches) > 1:
        quals = ", ".join(q for _n, q, _k in matches)
        raise PyAstError(
            f"符号名 {name} 有歧义（{len(matches)} 处），请用限定名：{quals}")
    return matches[0]


def replace_symbol(text: str, name: str, new_code: str) -> str:
    """把匹配的定义整体替换为 new_code，返回新文件文本。

    - 含装饰器一并替换；按原缩进自动对齐 new_code
    - new_code 写回前必须能通过 ast.parse 验证
    """
    node, qual, _kind_s = _find_symbol_node(text, name)
    new_code = (new_code or "").rstrip() + "\n"
    try:
        ast.parse(new_code)
    except SyntaxError as e:
        raise PyAstError(f"新代码无法解析（行 {e.lineno}）：{e.msg}")

    start = node.lineno
    if getattr(node, "decorator_list", None):
        start = min(d.lineno for d in node.decorator_list)
    end = node.end_lineno
    col = node.col_offset

    lines = text.splitlines()
    new_lines = new_code.splitlines()
    if col > 0 and not new_lines[0].startswith((" ", "\t")):
        pad = " " * col
        new_lines = [(pad + ln) if ln.strip() else ln for ln in new_lines]

    out = lines[: start - 1] + new_lines + lines[end:]
    result = "\n".join(out)
    if text.endswith("\n"):
        result += "\n"
    # 写回前自检：替换后整文件必须仍可解析
    try:
        ast.parse(result)
    except SyntaxError as e:
        raise PyAstError(
            f"替换后文件无法解析（行 {e.lineno}）：{e.msg}（缩进或代码结构不匹配）")
    return result
