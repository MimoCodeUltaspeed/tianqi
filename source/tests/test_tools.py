"""tools.ToolBox 文件/命令工具与路径沙箱测试。"""
from __future__ import annotations

import shutil
import sys

import pytest

from agent.tools import MAX_OUTPUT, ToolBox, ToolError


def test_write_read_roundtrip(tmp_path):
    box = ToolBox(tmp_path)
    out = box.execute("write_file", {"path": "sub/a.txt", "content": "你好"})
    assert "已写入" in out
    text = box.execute("read_file", {"path": "sub/a.txt"})
    assert text == "你好"


def test_write_absolute_inside_workdir_ok(tmp_path):
    box = ToolBox(tmp_path)
    target = str(tmp_path / "inside.txt")
    box.execute("write_file", {"path": target, "content": "ok"})
    assert (tmp_path / "inside.txt").read_text(encoding="utf-8") == "ok"


def test_path_escape_relative(tmp_path):
    box = ToolBox(tmp_path)
    with pytest.raises(ToolError, match="越界"):
        box.execute("read_file", {"path": "../outside.txt"})


def test_path_escape_absolute(tmp_path):
    box = ToolBox(tmp_path)
    evil = str(tmp_path.parent / "evil.txt")
    with pytest.raises(ToolError, match="越界"):
        box.execute("write_file", {"path": evil, "content": "x"})


def test_read_missing_file(tmp_path):
    box = ToolBox(tmp_path)
    with pytest.raises(ToolError, match="不存在"):
        box.execute("read_file", {"path": "nope.txt"})


def test_read_truncates_long_file(tmp_path):
    box = ToolBox(tmp_path)
    long_text = "line\n" * 3000
    (tmp_path / "long.txt").write_text(long_text, encoding="utf-8")
    out = box.execute("read_file", {"path": "long.txt"})
    assert "截断" in out
    assert len(out) < MAX_OUTPUT * 3


def test_replace_unique(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "t.txt").write_text("abc def ghi", encoding="utf-8")
    out = box.execute("replace", {"path": "t.txt", "old": "abc", "new": "XYZ"})
    assert "已替换 1 处" in out
    assert (tmp_path / "t.txt").read_text(encoding="utf-8") == "XYZ def ghi"


def test_replace_ambiguous_requires_count(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "t.txt").write_text("aa aa aa", encoding="utf-8")
    with pytest.raises(ToolError, match="出现 3 次"):
        box.execute("replace", {"path": "t.txt", "old": "aa", "new": "b"})
    out = box.execute("replace", {"path": "t.txt", "old": "aa", "new": "b",
                                  "count": 2})
    assert "已替换 2 处" in out


def test_replace_no_hit(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "t.txt").write_text("hello", encoding="utf-8")
    with pytest.raises(ToolError, match="未找到"):
        box.execute("replace", {"path": "t.txt", "old": "zzz", "new": "y"})


def test_search(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "a.py").write_text("def foo(): pass\n# TODO fix", encoding="utf-8")
    (tmp_path / "b.py").write_text("x = 1", encoding="utf-8")
    out = box.execute("search", {"pattern": "TODO", "glob": "*.py"})
    assert "a.py:2" in out
    assert "无匹配" not in out
    miss = box.execute("search", {"pattern": "qqqqnotfound"})
    assert miss == "无匹配"


def test_search_bad_regex(tmp_path):
    box = ToolBox(tmp_path)
    with pytest.raises(ToolError, match="正则错误"):
        box.execute("search", {"pattern": "[unclosed"})


def test_list_dir(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    (tmp_path / "d").mkdir()
    out = box.execute("list_dir", {"path": "."})
    assert "f.txt" in out and "d/" in out
    empty = tmp_path / "empty"
    empty.mkdir()
    assert box.execute("list_dir", {"path": "empty"}) == "（空目录）"


def test_run_command(tmp_path):
    box = ToolBox(tmp_path)
    out = box.execute("run_command", {"cmd": f'{sys.executable} -c "print(42)"'})
    assert "exit=0" in out
    assert "42" in out


def test_run_command_failure_has_exit_code(tmp_path):
    box = ToolBox(tmp_path)
    out = box.execute("run_command",
                      {"cmd": f'{sys.executable} -c "import sys; sys.exit(3)"'})
    assert "exit=3" in out


def test_unknown_tool(tmp_path):
    box = ToolBox(tmp_path)
    with pytest.raises(ToolError, match="未知工具"):
        box.execute("finish", {"summary": "x"})


def test_schemas_shape(tmp_path):
    box = ToolBox(tmp_path)
    schemas = box.schemas()
    names = [s["function"]["name"] for s in schemas]
    assert names == ["read_file", "write_file", "list_dir", "run_command",
                     "search", "replace", "outline", "ast_replace",
                     "find_symbol", "run_tests", "browse", "apply_patch",
                     "git", "web_fetch", "web_search", "todo", "delegate",
                     "finish"]
    for s in schemas:
        assert s["type"] == "function"
        assert "parameters" in s["function"]


# ---------- 权限门控（P2） ----------

def test_permission_deny_blacklist(tmp_path):
    from agent import permissions as perm
    box = ToolBox(tmp_path, policy=perm.Policy(
        {"mode": "auto", "deny": ["evil"]}))
    with pytest.raises(ToolError, match="权限拒绝"):
        box.execute("run_command", {"cmd": "echo evil"})


def test_permission_confirm_denied_without_callback(tmp_path):
    from agent import permissions as perm
    box = ToolBox(tmp_path, policy=perm.Policy({"mode": "safe"}))
    with pytest.raises(ToolError, match="未获确认"):
        box.execute("run_command", {"cmd": "taskkill /f /im no_such_x.exe"})


def test_permission_confirm_allowed_with_callback(tmp_path):
    from agent import permissions as perm
    perm.set_confirmer(lambda d: True)
    box = ToolBox(tmp_path, policy=perm.Policy({"mode": "safe"}))
    out = box.execute("run_command", {"cmd": "taskkill /f /im no_such_x.exe"})
    assert "exit=" in out  # 确认后确实执行了


def test_permission_normal_command_needs_no_confirm(tmp_path):
    from agent import permissions as perm
    box = ToolBox(tmp_path, policy=perm.Policy({"mode": "safe"}))  # 无回调
    out = box.execute("run_command",
                      {"cmd": f'{sys.executable} -c "print(7)"'})
    assert "exit=0" in out and "7" in out


def test_permission_net_gate(tmp_path):
    from agent import permissions as perm
    safe = ToolBox(tmp_path, policy=perm.Policy({"mode": "safe"}))
    with pytest.raises(ToolError, match="未获确认"):
        safe.execute("web_fetch", {"url": "http://127.0.0.1:1/"})
    # auto 模式放行（连接失败发生在权限门之后，证明已过门）
    auto = ToolBox(tmp_path, policy=perm.Policy({"mode": "auto"}))
    with pytest.raises(ToolError, match="抓取失败"):
        auto.execute("web_fetch", {"url": "http://127.0.0.1:1/"})


# ---------- apply_patch（P2） ----------

def test_apply_patch_modify(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "a.py").write_text("line1\nline2\nline3\n",
                                   encoding="utf-8")
    patch = ("--- a/a.py\n+++ b/a.py\n@@ -1,3 +1,3 @@\n"
             " line1\n-line2\n+LINE2\n line3\n")
    out = box.execute("apply_patch", {"patch": patch})
    assert "已应用" in out
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == (
        "line1\nLINE2\nline3\n")


def test_apply_patch_new_file(tmp_path):
    box = ToolBox(tmp_path)
    patch = ("--- /dev/null\n+++ b/new.txt\n@@ -0,0 +1,2 @@\n"
             "+hello\n+world\n")
    box.execute("apply_patch", {"patch": patch})
    assert (tmp_path / "new.txt").read_text(encoding="utf-8") == (
        "hello\nworld\n")


def test_apply_patch_context_mismatch(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "x.txt").write_text("aaa\n", encoding="utf-8")
    patch = ("--- a/x.txt\n+++ b/x.txt\n@@ -1,1 +1,1 @@\n"
             " bbb\n")
    with pytest.raises(ToolError, match="不匹配"):
        box.execute("apply_patch", {"patch": patch})


def test_apply_patch_path_escape(tmp_path):
    box = ToolBox(tmp_path)
    patch = ("--- a/../evil.txt\n+++ b/../evil.txt\n@@ -0,0 +1,1 @@\n"
             "+x\n")
    with pytest.raises(ToolError, match="越界"):
        box.execute("apply_patch", {"patch": patch})


def test_apply_patch_invalid(tmp_path):
    box = ToolBox(tmp_path)
    with pytest.raises(ToolError, match="为空"):
        box.execute("apply_patch", {"patch": "  "})
    with pytest.raises(ToolError, match="未解析到补丁"):
        box.execute("apply_patch", {"patch": "just garbage"})


# ---------- web_fetch（P2，本地回环服务器） ----------

def test_web_fetch_local_server(tmp_path):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = ("<html><head><style>x{}</style></head>"
                    "<body><h1>标题</h1><p>正文内容</p></body></html>"
                    ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    from agent import permissions as perm
    srv = HTTPServer(("127.0.0.1", 0), Handler)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        box = ToolBox(tmp_path, policy=perm.Policy({"mode": "auto"}))
        out = box.execute("web_fetch", {"url": f"http://127.0.0.1:{port}/"})
        assert "标题" in out and "正文内容" in out
        assert "<h1>" not in out  # HTML 标签已剥离
    finally:
        srv.shutdown()
        srv.server_close()


def test_parse_bing_rss():
    from agent.tools import _parse_bing_rss
    xml = (
        '<?xml version="1.0"?><rss version="2.0"><channel>'
        "<title>q</title>"
        "<item><title>T1</title><link>https://a/1</link></item>"
        "<item><title>T2</title><link>https://a/2</link></item>"
        "<item><title></title><link>https://skip</link></item>"
        "</channel></rss>")
    out = _parse_bing_rss(xml)
    assert out == [("T1", "https://a/1"), ("T2", "https://a/2")]
    with pytest.raises(ToolError, match="解析失败"):
        _parse_bing_rss("not xml at all <<<")


def _mini_pdf(text: str = "Hello PDF") -> bytes:
    import zlib
    stream = zlib.compress(f"BT /F1 12 Tf ({text}) Tj ET".encode("utf-8"))
    return (b"%PDF-1.4\n1 0 obj\n<< /Length %d /Filter /FlateDecode >>\n"
            b"stream\n" + stream + b"\nendstream\nendobj\n%%EOF")


def test_read_file_pdf_extraction(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "doc.pdf").write_bytes(_mini_pdf("你好 PDF"))
    out = box.execute("read_file", {"path": "doc.pdf"})
    assert "你好 PDF" in out


def test_read_file_pdf_encrypted(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "enc.pdf").write_bytes(b"%PDF-1.4\n/Encrypt 5 0 obj\nx")
    with pytest.raises(ToolError, match="加密"):
        box.execute("read_file", {"path": "enc.pdf"})


def test_outline_tool(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "m.py").write_text(
        "class A:\n    def b(self):\n        pass\n", encoding="utf-8")
    out = box.execute("outline", {"path": "m.py"})
    assert "class" in out and "A" in out and "A.b" in out


def test_ast_replace_tool(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "m.py").write_text(
        "def f():\n    return 1\n", encoding="utf-8")
    out = box.execute("ast_replace", {"path": "m.py", "name": "f",
                                      "new_code": "def f():\n    return 2"})
    assert "已按 AST 替换" in out
    assert "return 2" in (tmp_path / "m.py").read_text(encoding="utf-8")


def test_ast_replace_errors(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "m.py").write_text("def f():\n    pass\n", encoding="utf-8")
    with pytest.raises(ToolError, match="找不到符号"):
        box.execute("ast_replace", {"path": "m.py", "name": "zz",
                                    "new_code": "x = 1"})
    with pytest.raises(ToolError, match="需要 name"):
        box.execute("ast_replace", {"path": "m.py", "name": "",
                                    "new_code": "x = 1"})


def test_find_symbol_across_repo(tmp_path):
    box = ToolBox(tmp_path)
    (tmp_path / "a.py").write_text("def alpha():\n    pass\n",
                                   encoding="utf-8")
    sub = tmp_path / "pkg"
    sub.mkdir()
    (sub / "b.py").write_text("class Beta:\n    def alpha(self):\n"
                              "        pass\n", encoding="utf-8")
    (sub / "broken.py").write_text("def bad(:\n", encoding="utf-8")
    out = box.execute("find_symbol", {"pattern": "alpha"})
    assert "a.py:1" in out
    assert "pkg/b.py:2" in out
    assert "broken" not in out  # 语法错误文件跳过
    assert box.execute("find_symbol", {"pattern": "qqqnope"}) == "无匹配"


def test_run_tests_pass_fail_none(tmp_path):
    box = ToolBox(tmp_path)
    # 无测试
    assert "未发现测试文件" in box.execute("run_tests", {})
    # 通过
    (tmp_path / "test_ok.py").write_text("def test_ok():\n    assert True\n",
                                         encoding="utf-8")
    out = box.execute("run_tests", {})
    assert "exit=0" in out
    # 失败
    (tmp_path / "test_bad.py").write_text("def test_bad():\n    assert False\n",
                                          encoding="utf-8")
    out = box.execute("run_tests", {})
    assert "exit=1" in out


def test_parse_baidu_html():
    from agent.tools import _parse_baidu_html
    html = ("<div>"
            '<h3 class="t"><a href="https://example.com/a">结果一</a></h3>'
            '<h3 class="t c-title"><a href="https://example.com/b">'
            "<em>结果</em>二</a></h3>"
            '<h3 class="t"><a href="/local-skip">本地</a></h3>'
            "</div>")
    out = _parse_baidu_html(html)
    assert out[0] == ("结果一", "https://example.com/a")
    # 标签剥离可能在标签处留空格
    assert out[1][0].replace(" ", "") == "结果二"
    assert out[1][1] == "https://example.com/b"
    assert len(out) == 2                                  # 非 http 跳过
    with pytest.raises(ToolError, match="百度无结果"):
        _parse_baidu_html("<html>风控验证页</html>")


def test_web_search_validation(tmp_path):
    from agent import permissions as perm
    box = ToolBox(tmp_path, policy=perm.Policy({"mode": "auto"}))
    with pytest.raises(ToolError, match="query 为空"):
        box.execute("web_search", {"query": "  "})
    with pytest.raises(ToolError, match="仅支持"):
        box.execute("web_fetch", {"url": "ftp://x"})


# ---------- todo（P2） ----------

def test_todo_roundtrip(tmp_path, monkeypatch):
    import agent.tools as tools_mod
    monkeypatch.setattr(tools_mod, "TODO_ROOT", tmp_path / "todos")
    box = ToolBox(tmp_path)
    assert "待办为空" in box.execute("todo", {"action": "read"})
    box.execute("todo", {"action": "add", "text": "写周报"})
    box.execute("todo", {"action": "add", "text": "跑步"})
    out = box.execute("todo", {"action": "read"})
    assert "1. [ ] 写周报" in out and "2. [ ] 跑步" in out
    done = box.execute("todo", {"action": "done", "index": 1})
    assert "已完成 #1" in done
    out2 = box.execute("todo", {"action": "read"})
    assert "1. [x] 写周报" in out2
    assert box.execute("todo", {"action": "clear"}) == "已清空待办"
    assert "待办为空" in box.execute("todo", {"action": "read"})


def test_todo_errors(tmp_path, monkeypatch):
    import agent.tools as tools_mod
    monkeypatch.setattr(tools_mod, "TODO_ROOT", tmp_path / "todos")
    box = ToolBox(tmp_path)
    with pytest.raises(ToolError, match="text"):
        box.execute("todo", {"action": "add"})
    with pytest.raises(ToolError, match="序号无效"):
        box.execute("todo", {"action": "done", "index": 9})
    with pytest.raises(ToolError, match="未知 todo 动作"):
        box.execute("todo", {"action": "fly"})


# ---------- git（P2） ----------

def test_git_tool(tmp_path):
    box = ToolBox(tmp_path)
    if shutil.which("git") is None:
        with pytest.raises(ToolError, match="git"):
            box.execute("git", {"action": "status"})
        return
    box.execute("git", {"action": "init"})
    (tmp_path / "f.txt").write_text("x", encoding="utf-8")
    out = box.execute("git", {"action": "commit", "message": "初始提交"})
    assert out.startswith("exit=")  # 契约：无论成败都是 exit= 形式
    log = box.execute("git", {"action": "log"})
    assert log.startswith("exit=")


def test_git_unknown_action(tmp_path):
    box = ToolBox(tmp_path)
    with pytest.raises(ToolError, match="不支持"):
        box.execute("git", {"action": "push"})
