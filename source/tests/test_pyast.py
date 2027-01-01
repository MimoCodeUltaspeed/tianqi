"""pyast AST 感知编辑测试（L1）。"""
from __future__ import annotations

import pytest

from agent.pyast import PyAstError, outline, replace_symbol

SRC = '''import deco

@deco
def top():
    pass


class Foo:
    def bar(self):
        return 1

    async def baz(self):
        return 2


class Same:
    pass


class Other:
    pass
'''


def test_outline_kinds_and_qualnames():
    rows = outline(SRC)
    quals = [r["qualname"] for r in rows]
    assert quals == ["top", "Foo", "Foo.bar", "Foo.baz", "Same", "Other"]
    kinds = {r["qualname"]: r["kind"] for r in rows}
    assert kinds["top"] == "def"
    assert kinds["Foo"] == "class"
    assert kinds["Foo.baz"] == "async def"
    top = rows[0]
    assert top["line"] < rows[0]["end"]


def test_outline_includes_decorator_start():
    rows = outline(SRC)
    top = rows[0]
    # 装饰器行应为起始行（SRC 第 3 行 @deco）
    assert top["line"] == 3


def test_outline_syntax_error():
    with pytest.raises(PyAstError, match="语法错误"):
        outline("def broken(:\n  pass")


def test_replace_method():
    new_src = replace_symbol(SRC, "Foo.bar",
                             "def bar(self):\n    return 42")
    assert "return 42" in new_src
    ns = {}
    exec(compile(new_src.replace("import deco", "deco=lambda f: f"),
                 "<t>", "exec"), ns)  # 替换后可执行解析
    assert ns["Foo"]().bar() == 42


def test_replace_includes_decorator():
    new_src = replace_symbol(SRC, "top", "def top():\n    return 'new'")
    assert "@deco" not in new_src  # 装饰器随旧定义一并移除
    assert "return 'new'" in new_src


def test_replace_ambiguous_requires_qualified():
    # 构造歧义：两个类都有 bar 方法
    src = SRC + "\nclass Other2:\n    def bar(self):\n        pass\n"
    with pytest.raises(PyAstError, match="歧义"):
        replace_symbol(src, "bar", "def bar(self):\n    pass")
    # 限定名消歧
    out = replace_symbol(src, "Foo.bar",
                         "def bar(self):\n    return 42")
    assert "return 42" in out


def test_replace_not_found_lists_symbols():
    with pytest.raises(PyAstError, match="现有符号"):
        replace_symbol(SRC, "nope", "x = 1")


def test_replace_invalid_new_code():
    with pytest.raises(PyAstError, match="无法解析"):
        replace_symbol(SRC, "top", "def broken(:")


def test_replace_bad_indent_selfcheck():
    # 替换方法却给模块级无缩进且结构不合法的代码 → 自检拦截
    with pytest.raises(PyAstError):
        replace_symbol(SRC, "Foo.bar", "    return\n  bad indent")
