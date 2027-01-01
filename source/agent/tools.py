"""天启 V1.0 — 工具集：OpenAI function schema + 沙箱内执行 + 权限门控。

执行前经 permissions.Policy 裁决（allow/confirm/deny）：
- 读写类工具由 workdir 沙箱兜底
- exec 类（run_command/git）经危险命令识别，safe 模式需人工确认
- net 类（web_*）safe 模式需确认；黑名单 deny 两种模式都生效
"""
from __future__ import annotations

import hashlib
import html
import json
import re
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import pdftext, permissions as perm, pyast
from .sandbox import JobSandbox, docker_available, wrap_docker

MAX_OUTPUT = 8000
MAX_READ_LINES = 2000
MAX_SEARCH_HITS = 100
MAX_LIST_ENTRIES = 500
COMMAND_TIMEOUT = 120
WEB_TIMEOUT = 15
WEB_FETCH_MAX = 200_000
TODO_ROOT = Path.home() / ".tianqi" / "todos"

_todo_lock = threading.Lock()

# 与 schemas() 保持一致的工具全集（tests 有同步断言）
ALL_TOOL_NAMES = frozenset({
    "read_file", "write_file", "list_dir", "run_command", "search", "replace",
    "outline", "ast_replace", "find_symbol", "run_tests", "browse",
    "apply_patch", "git", "web_fetch", "web_search", "todo", "delegate",
    "finish",
})


class ToolError(Exception):
    """工具执行失败，由 loop 转成 ERROR: 回喂 LLM。"""


def _truncate(text: str, limit: int = MAX_OUTPUT) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n...（截断，共 {len(text)} 字符）"


# ---------- unified diff 解析/应用 ----------

def _clean_hdr_path(hdr: str) -> str | None:
    """去掉 diff 头部时间戳与 a/ b/ 前缀；/dev/null → None。"""
    path = hdr.split("\t")[0].strip()
    if not path or path == "/dev/null":
        return None
    if path.startswith(("a/", "b/")):
        path = path[2:]
    return path


def _parse_unified_diff(patch: str) -> list:
    """解析 unified diff → [(old_path|None, new_path|None, hunks)]。
    hunk = (old_start, old_count, lines)。
    """
    files: list = []
    cur: dict | None = None
    lines = patch.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("--- "):
            old = _clean_hdr_path(line[4:])
            new = None
            if i + 1 < len(lines) and lines[i + 1].startswith("+++ "):
                new = _clean_hdr_path(lines[i + 1][4:])
                i += 1
            cur = {"old": old, "new": new, "hunks": []}
            files.append(cur)
        elif line.startswith("@@") and cur is not None:
            m = re.match(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", line)
            if not m:
                raise ToolError(f"hunk 头无法解析：{line[:80]}")
            old_start = int(m.group(1))
            old_count = int(m.group(2)) if m.group(2) is not None else 1
            i += 1
            hunk_lines: list = []
            consumed_old = 0
            while i < len(lines):
                l = lines[i]
                if l.startswith("\\"):
                    i += 1
                    continue
                is_add = l.startswith("+")
                is_old = l.startswith(" ") or l == "" or l.startswith("-")
                if is_add or (is_old and consumed_old < old_count):
                    hunk_lines.append(" " if l == "" else l)
                    if not is_add:
                        consumed_old += 1
                    i += 1
                    continue
                break
            cur["hunks"].append((old_start, old_count, hunk_lines))
            continue
        i += 1
    return files


def _apply_hunks(text: str, hunks: list) -> str:
    """把 hunk 应用到文本；上下文必须精确匹配，否则抛 ToolError。"""
    src = text.splitlines()
    out: list = []
    pos = 0
    for old_start, _old_count, hunk_lines in hunks:
        start = max(old_start - 1, 0)
        if start > len(src):
            raise ToolError(f"补丁行号超出文件范围（行 {old_start}）")
        if start < pos:
            raise ToolError("补丁 hunk 重叠或顺序错误")
        out.extend(src[pos:start])
        pos = start
        for l in hunk_lines:
            tag, body = (l[:1], l[1:]) if l else (" ", "")
            if tag == "+":
                out.append(body)
                continue
            if pos >= len(src):
                raise ToolError(f"上下文超出文件结尾（期望 {body[:60]!r}）")
            if src[pos] != body:
                raise ToolError(
                    f"上下文不匹配（行 {pos + 1}）：期望 {body[:60]!r}，"
                    f"实际 {src[pos][:60]!r}")
            if tag == " ":
                out.append(src[pos])  # 上下文行原样保留
            pos += 1                 # " " 与 "-" 都消费源行（"-" 不输出）
    out.extend(src[pos:])
    result = "\n".join(out)
    had_nl = True if not text else text.endswith("\n")
    if had_nl and result and not result.endswith("\n"):
        result += "\n"
    return result


def _strip_html(doc: str) -> str:
    """HTML → 粗糙纯文本：去脚本/样式/标签，实体反解，压缩空白。"""
    doc = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", doc)
    doc = re.sub(r"(?s)<!--.*?-->", " ", doc)
    doc = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>", "\n", doc)
    doc = re.sub(r"(?s)<[^>]+>", " ", doc)
    doc = html.unescape(doc)
    lines = [ln.strip() for ln in doc.splitlines()]
    lines = [ln for ln in lines if ln]
    out = "\n".join(lines)
    while "  " in out:
        out = out.replace("  ", " ")
    return out.strip()


def _parse_bing_rss(raw: str) -> list:
    """解析 Bing 搜索 RSS → [(title, link)]；格式异常抛 ToolError。"""
    import xml.etree.ElementTree as ET
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise ToolError(f"Bing RSS 解析失败：{e}")
    out = []
    for item in root.findall(".//item")[:8]:
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        if title and link:
            out.append((title, link))
    return out


def _parse_baidu_html(raw: str) -> list:
    """解析百度搜索结果页 → [(title, href)]；无结果抛 ToolError。"""
    out = []
    for m in re.finditer(
            r'<h3[^>]*class="t["\s][^>]*>\s*<a[^>]*href="([^"]+)"[^>]*>'
            r"(.*?)</a>",
            raw, re.S | re.I):
        href = m.group(1).strip()
        title = _strip_html(m.group(2)).strip()
        if title and href.startswith(("http://", "https://")):
            out.append((title, href))
        if len(out) >= 8:
            break
    if not out:
        raise ToolError("百度无结果（页面结构变更或触发风控）")
    return out


def _save_todo(path: Path, items: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(items, ensure_ascii=False, indent=1),
                    encoding="utf-8")


class ToolBox:
    def __init__(self, workdir: Path, policy=None, client=None,
                 allowed=None, depth: int = 0, mcp_config=None):
        self.workdir = Path(workdir).resolve()
        self._policy = policy  # None → 每次执行时加载 permissions.json（热生效）
        self._client = client  # 委派用 LLM 客户端；无则 delegate 不可用
        self._allowed = frozenset(allowed) if allowed is not None else None
        self._depth = depth      # 委派层级（0=主代理）
        # MCP：None=读默认配置，[]=显式禁用（子代理/测试常用）
        self._mcp_config = mcp_config
        self._mcp = None
        # 命令沙箱：Job Object 进程树归组（best-effort，失败自动降级）
        self._sandbox = JobSandbox()
        self._browser = None  # L3 浏览器会话（懒加载）

    @property
    def mcp(self):
        """MCP 注册表（懒初始化；子代理继承父级注册表避免重复拉起）。"""
        if self._mcp is None:
            from .mcp import McpRegistry, load_mcp_config
            specs = (load_mcp_config() if self._mcp_config is None
                     else list(self._mcp_config))
            self._mcp = McpRegistry(specs)
        return self._mcp

    def close_mcp(self) -> None:
        if self._mcp is not None:
            self._mcp.close()

    def close_all(self) -> None:
        """回收全部长资源：MCP + 浏览器。"""
        self.close_mcp()
        if self._browser is not None:
            try:
                self._browser.close()
            except Exception:
                pass
            self._browser = None

    # ---------- 路径安全 ----------
    def _resolve(self, path: str) -> Path:
        p = Path(path)
        resolved = p.resolve() if p.is_absolute() else (self.workdir / p).resolve()
        try:
            resolved.relative_to(self.workdir)
        except ValueError:
            raise ToolError(f"路径越界（必须位于工作目录内）：{path}")
        return resolved

    # ---------- 实现 ----------
    def _read_file(self, args: dict) -> str:
        p = self._resolve(args["path"])
        try:
            raw = p.read_bytes()
        except FileNotFoundError:
            raise ToolError(f"文件不存在：{args['path']}")
        except OSError as e:
            raise ToolError(f"读取失败：{e}")
        if raw.startswith(b"%PDF-"):  # L2：PDF 尽力提取文本
            try:
                text = pdftext.extract(raw)
            except pdftext.PdfError as e:
                raise ToolError(str(e))
        else:
            try:
                text = raw.decode("utf-8")
            except UnicodeDecodeError:
                raise ToolError(f"非 UTF-8 文本文件：{args['path']}")
        lines = text.splitlines()
        if len(lines) > MAX_READ_LINES:
            body = "\n".join(lines[:MAX_READ_LINES])
            return (
                f"{body}\n...（截断：共 {len(lines)} 行，只显示前 {MAX_READ_LINES} 行）"
            )[: MAX_OUTPUT * 2]
        return text

    def _write_file(self, args: dict) -> str:
        p = self._resolve(args["path"])
        content = args["content"]
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        rel = p.relative_to(self.workdir).as_posix()
        return f"已写入 {rel}（{len(content)} 字符）"

    def _list_dir(self, args: dict) -> str:
        p = self._resolve(args.get("path") or ".")
        if not p.is_dir():
            raise ToolError(f"不是目录：{args.get('path')}")
        entries = sorted(p.iterdir(), key=lambda e: e.name.lower())
        lines = []
        for e in entries[:MAX_LIST_ENTRIES]:
            suffix = "/" if e.is_dir() else ""
            lines.append(e.name + suffix)
        if len(entries) > MAX_LIST_ENTRIES:
            lines.append(f"...（共 {len(entries)} 项，只显示前 {MAX_LIST_ENTRIES}）")
        return "\n".join(lines) if lines else "（空目录）"

    def _run_command(self, args: dict) -> str:
        cmd = args["cmd"]
        # Docker 模式（配置开启且本机可用时才包容器）
        policy = self._policy if self._policy is not None else perm.Policy.load()
        if policy.data.get("use_docker") and docker_available():
            cmd = wrap_docker(cmd, self.workdir,
                              str(policy.data.get("docker_image")
                                  or "python:3.12-slim"))
        try:
            proc = subprocess.Popen(
                cmd,
                shell=True,
                cwd=self.workdir,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except OSError as e:
            raise ToolError(f"无法执行命令：{e}")
        self._sandbox.apply(proc)  # 进程树归组（失败降级，不阻塞）
        try:
            stdout, stderr = proc.communicate(timeout=COMMAND_TIMEOUT)
        except subprocess.TimeoutExpired:
            proc.kill()
            try:
                proc.communicate(timeout=5)
            except Exception:
                pass
            raise ToolError(f"命令超时（>{COMMAND_TIMEOUT}s）：{cmd}")
        out = stdout or ""
        if stderr:
            out += "\n[stderr]\n" + stderr
        return _truncate(f"exit={proc.returncode}\n{out}")

    def _search(self, args: dict) -> str:
        try:
            rx = re.compile(args["pattern"])
        except re.error as e:
            raise ToolError(f"正则错误：{e}")
        glob = args.get("glob") or "**/*"
        try:
            candidates = sorted(self.workdir.glob(glob))
        except (re.error, ValueError) as e:
            raise ToolError(f"glob 错误：{e}")
        hits = []
        for p in candidates:
            if not p.is_file() or ".git" in p.parts:
                continue
            try:
                text = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if rx.search(line):
                    rel = p.relative_to(self.workdir).as_posix()
                    hits.append(f"{rel}:{i}:{line.strip()[:200]}")
                    if len(hits) >= MAX_SEARCH_HITS:
                        return "\n".join(hits) + f"\n...（最多 {MAX_SEARCH_HITS} 条）"
        return "\n".join(hits) if hits else "无匹配"

    def _replace(self, args: dict) -> str:
        p = self._resolve(args["path"])
        try:
            text = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise ToolError(f"文件不存在：{args['path']}")
        old, new = args["old"], args["new"]
        hits = text.count(old)
        if hits == 0:
            raise ToolError("未找到 old 字符串；先用 search 确认原文")
        explicit = args.get("count")
        if explicit is None:
            if hits > 1:
                raise ToolError(
                    f"old 出现 {hits} 次，要求唯一；先 search 或显式传 count")
            n = 1
        else:
            n = min(int(explicit), hits)
        p.write_text(text.replace(old, new, n), encoding="utf-8")
        return f"已替换 {n} 处"

    # ---------- 补丁 ----------
    def _apply_patch(self, args: dict) -> str:
        patch = str(args.get("patch") or "")
        if not patch.strip():
            raise ToolError("patch 为空")
        entries = _parse_unified_diff(patch)
        if not entries:
            raise ToolError("未解析到补丁（需要标准 unified diff：---/+++/@@）")
        # 先全部计算，全部成功再落盘（避免半截补丁）
        planned = []
        for entry in entries:
            old_path = entry["old"]
            new_path = entry["new"]
            hunks = entry["hunks"]
            is_new = old_path is None
            target = new_path or old_path
            if target is None:
                raise ToolError("补丁缺少目标文件路径")
            p = self._resolve(target)
            if is_new:
                if p.exists():
                    raise ToolError(f"补丁要新建的文件已存在：{target}")
                orig = ""
            else:
                if not p.is_file():
                    raise ToolError(f"文件不存在：{old_path}")
                orig = p.read_text(encoding="utf-8")
            planned.append((p, target, _apply_hunks(orig, hunks)))
        for p, _t, text in planned:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text, encoding="utf-8")
        names = ", ".join(t for _p, t, _x in planned)
        return f"已应用 {len(planned)} 个文件的补丁：{names}"

    # ---------- git（本地操作，无网络副作用） ----------
    def _git(self, args: dict) -> str:
        action = str(args.get("action") or "status")
        allowed = ("init", "status", "diff", "log", "commit")
        if action not in allowed:
            raise ToolError(
                f"不支持的 git 动作：{action}（支持 {'/'.join(allowed)}）")
        if not shutil.which("git"):
            raise ToolError("未检测到 git，请先安装 Git")
        if action == "init":
            cmd = ["git", "init"]
        elif action == "status":
            cmd = ["git", "status", "--short", "--branch"]
        elif action == "diff":
            cmd = ["git", "diff"]
        elif action == "log":
            cmd = ["git", "log", "--oneline", "-10"]
        else:  # commit
            msg = str(args.get("message") or "").strip()
            if not msg:
                raise ToolError("commit 需要 message 参数")
            add = subprocess.run(
                ["git", "add", "-A"], cwd=self.workdir,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=COMMAND_TIMEOUT)
            if add.returncode != 0:
                raise ToolError(
                    f"git add 失败：{(add.stderr or '').strip()[:300]}")
            cmd = ["git", "commit", "-m", msg]
        try:
            proc = subprocess.run(
                cmd, cwd=self.workdir, capture_output=True, text=True,
                encoding="utf-8", errors="replace",
                timeout=COMMAND_TIMEOUT)
        except subprocess.TimeoutExpired:
            raise ToolError(f"git 命令超时（>{COMMAND_TIMEOUT}s）")
        except OSError as e:
            raise ToolError(f"无法执行 git：{e}")
        out = proc.stdout or ""
        if proc.stderr:
            out += "\n[stderr]\n" + proc.stderr
        return _truncate(f"exit={proc.returncode}\n{out}")

    # ---------- 网络 ----------
    def _web_fetch(self, args: dict) -> str:
        url = str(args.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            raise ToolError("仅支持 http/https URL")
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (compatible; tianqi/1.0)"})
        try:
            with urllib.request.urlopen(req, timeout=WEB_TIMEOUT) as resp:
                ctype = str(resp.headers.get("Content-Type") or "")
                raw = resp.read(WEB_FETCH_MAX)
        except urllib.error.HTTPError as e:
            raise ToolError(f"抓取失败：HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ToolError(f"抓取失败：{e}")
        text = raw.decode("utf-8", "replace")
        if "html" in ctype.lower() or text.lstrip()[:1] == "<":
            text = _strip_html(text)
        return _truncate(text.strip(), MAX_OUTPUT * 2)

    def _web_search(self, args: dict) -> str:
        """双引擎搜索：Bing RSS 主源（国内可达）→ DuckDuckGo lite 降级。"""
        query = str(args.get("query") or "").strip()
        if not query:
            raise ToolError("query 为空")
        errors = []
        for engine in (self._search_bing, self._search_baidu,
                       self._search_ddg):
            try:
                return engine(query)
            except ToolError as e:
                errors.append(str(e))
        raise ToolError("；".join(errors) or "搜索失败")

    def _search_bing(self, query: str) -> str:
        url = ("https://www.bing.com/search?q="
               + urllib.parse.quote(query) + "&format=rss")
        req = urllib.request.Request(
            url, headers={"User-Agent": "Mozilla/5.0 (compatible; tianqi/1.0)"})
        try:
            with urllib.request.urlopen(req, timeout=WEB_TIMEOUT) as resp:
                raw = resp.read(WEB_FETCH_MAX).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise ToolError(f"Bing HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ToolError(f"Bing 不可达：{e}")
        results = _parse_bing_rss(raw)
        if not results:
            raise ToolError("Bing 无结果")
        body = "\n\n".join(f"{t}\n{l}" for t, l in results)
        return f"“{query}”的搜索结果（Bing，前 {len(results)} 条）：\n\n{body}"

    def _search_baidu(self, query: str) -> str:
        url = ("https://www.baidu.com/s?wd="
               + urllib.parse.quote(query) + "&rn=8")
        req = urllib.request.Request(
            url, headers={
                "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                               "AppleWebKit/537.36 (KHTML, like Gecko) "
                               "Chrome/120.0 Safari/537.36"),
                "Accept-Language": "zh-CN,zh;q=0.9",
            })
        try:
            with urllib.request.urlopen(req, timeout=WEB_TIMEOUT) as resp:
                raw = resp.read(WEB_FETCH_MAX).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise ToolError(f"百度 HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ToolError(f"百度不可达：{e}")
        results = _parse_baidu_html(raw)
        body = "\n\n".join(f"{t}\n{h}" for t, h in results)
        return f"“{query}”的搜索结果（百度，前 {len(results)} 条）：\n\n{body}"

    def _search_ddg(self, query: str) -> str:
        data = urllib.parse.urlencode({"q": query}).encode("utf-8")
        req = urllib.request.Request(
            "https://lite.duckduckgo.com/lite/", data=data,
            headers={"User-Agent": "Mozilla/5.0 (compatible; tianqi/1.0)"})
        try:
            with urllib.request.urlopen(req, timeout=WEB_TIMEOUT) as resp:
                page = resp.read(WEB_FETCH_MAX).decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            raise ToolError(f"DDG HTTP {e.code}")
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise ToolError(f"DDG 不可达：{e}")
        results = []
        for m in re.finditer(
                r'<a[^>]*class="result-link"[^>]*href="([^"]+)"[^>]*>(.*?)</a>',
                page, re.S | re.I):
            href = m.group(1).strip()
            title = _strip_html(m.group(2)).strip()
            if href.startswith("//"):
                href = "https:" + href
            if "uddg=" in href:
                try:
                    qs = urllib.parse.parse_qs(
                        urllib.parse.urlparse(href).query)
                    if qs.get("uddg"):
                        href = qs["uddg"][0]
                except ValueError:
                    pass
            if title:
                results.append(f"{title}\n{href}")
            if len(results) >= 8:
                break
        if not results:
            raise ToolError("DDG 无结果（接口变更或被拦截）")
        body = "\n\n".join(results)
        return f"“{query}”的搜索结果（DuckDuckGo，前 {len(results)} 条）：\n\n{body}"

    # ---------- 待办 ----------
    def _todo_path(self) -> Path:
        key = hashlib.sha1(str(self.workdir).encode("utf-8")).hexdigest()[:16]
        return TODO_ROOT / f"{key}.json"

    def _todo(self, args: dict) -> str:
        action = str(args.get("action") or "read")
        path = self._todo_path()
        with _todo_lock:
            items: list = []
            if path.is_file():
                try:
                    loaded = json.loads(path.read_text(encoding="utf-8"))
                    if isinstance(loaded, list):
                        items = loaded
                except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                    items = []
            if action == "read":
                if not items:
                    return "（待办为空）"
                lines = []
                for i, it in enumerate(items, 1):
                    done = isinstance(it, dict) and it.get("done")
                    text = it.get("text", "") if isinstance(it, dict) else str(it)
                    lines.append(f"{i}. [{'x' if done else ' '}] {text}")
                return "\n".join(lines)
            if action == "add":
                text = str(args.get("text") or "").strip()
                if not text:
                    raise ToolError("add 需要 text 参数")
                items.append({"text": text, "done": False})
                _save_todo(path, items)
                return f"已添加待办 #{len(items)}：{text}"
            if action == "done":
                idx = int(args.get("index") or 0)
                if not 1 <= idx <= len(items):
                    raise ToolError(
                        f"序号无效：{args.get('index')}（共 {len(items)} 条）")
                items[idx - 1]["done"] = True
                _save_todo(path, items)
                return f"已完成 #{idx}：{items[idx - 1].get('text', '')}"
            if action == "clear":
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                return "已清空待办"
            raise ToolError(f"未知 todo 动作：{action}（read/add/done/clear）")

    # ---------- AST 编辑与符号（L1） ----------
    def _outline(self, args: dict) -> str:
        p = self._resolve(args["path"])
        try:
            text = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise ToolError(f"文件不存在：{args['path']}")
        except UnicodeDecodeError:
            raise ToolError(f"非 UTF-8 文本文件：{args['path']}")
        except OSError as e:
            raise ToolError(f"读取失败：{e}")
        try:
            rows = pyast.outline(text)
        except pyast.PyAstError as e:
            raise ToolError(str(e))
        if not rows:
            return "（该文件无函数/类定义）"
        return "\n".join(
            f"{r['line']:>5}-{r['end']:<5} {r['kind']:<9} {r['qualname']}"
            for r in rows)

    def _ast_replace(self, args: dict) -> str:
        p = self._resolve(args["path"])
        name = str(args.get("name") or "").strip()
        new_code = str(args.get("new_code") or "")
        if not name:
            raise ToolError("ast_replace 需要 name（限定名，如 Foo.bar）")
        try:
            text = p.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise ToolError(f"文件不存在：{args['path']}")
        except UnicodeDecodeError:
            raise ToolError(f"非 UTF-8 文本文件：{args['path']}")
        except OSError as e:
            raise ToolError(f"读取失败：{e}")
        try:
            new_text = pyast.replace_symbol(text, name, new_code)
        except pyast.PyAstError as e:
            raise ToolError(str(e))
        p.write_text(new_text, encoding="utf-8")
        n = len(new_code.splitlines())
        return f"已按 AST 替换 {name}（{args['path']}，新定义 {n} 行）"

    def _find_symbol(self, args: dict) -> str:
        pattern = str(args.get("pattern") or "").strip()
        if not pattern:
            raise ToolError("find_symbol 需要 pattern（符号名正则）")
        try:
            rx = re.compile(pattern)
        except re.error as e:
            raise ToolError(f"正则错误：{e}")
        hits = []
        scanned = 0
        for fp in sorted(self.workdir.rglob("*.py")):
            if len(hits) >= MAX_SEARCH_HITS or scanned >= 500:
                break
            if any(part in (".git", "__pycache__", "node_modules", "build")
                   for part in fp.parts):
                continue
            scanned += 1
            try:
                t = fp.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            try:
                symbols = pyast.outline(t)
            except pyast.PyAstError:
                continue  # 语法错误文件跳过
            for r in symbols:
                if rx.search(r["qualname"]) or rx.search(r["name"]):
                    rel = fp.relative_to(self.workdir).as_posix()
                    hits.append(f"{rel}:{r['line']}: {r['kind']} "
                                f"{r['qualname']}")
        if not hits:
            return "无匹配"
        return "\n".join(hits)

    def _run_tests(self, args: dict) -> str:
        """L1 验证工具：发现并运行 pytest（无测试时如实说明）。"""
        has_tests = False
        scanned = 0
        for fp in self.workdir.rglob("*.py"):
            if scanned >= 500:
                break
            if any(part in (".git", "__pycache__", "node_modules")
                   for part in fp.parts):
                continue
            scanned += 1
            name = fp.name
            if name.startswith("test_") or name.endswith("_test.py"):
                has_tests = True
                break
        if not has_tests:
            return "（工作目录未发现测试文件；先编写 test_*.py，再运行本工具）"
        import sys as _sys
        return self._run_command({"cmd": f'{_sys.executable} -m pytest -q'})

    # ---------- 浏览器操控（L3） ----------
    @property
    def browser(self):
        if self._browser is None:
            from .browser import BrowserSession
            self._browser = BrowserSession(headless=True)
        return self._browser

    def _browse(self, args: dict) -> str:
        from .browser import BrowserError
        action = str(args.get("action") or "open")
        sess = self.browser
        if action == "close":
            sess.close()
            return "浏览器已关闭"
        first = not sess.active
        try:
            sess.start()
            if first and sess.proc is not None:
                self._sandbox.apply(sess.proc)  # 纳入 Job：退出连带清理
            if action == "open":
                url = str(args.get("url") or "").strip()
                if not url:
                    raise BrowserError("open 需要 url 参数")
                return sess.open(url)
            if action == "eval":
                js = str(args.get("js") or "").strip()
                if not js:
                    raise BrowserError("eval 需要 js 参数")
                v = sess.eval(js)
                if isinstance(v, str):
                    return _truncate(v, 4000)
                return _truncate(json.dumps(v, ensure_ascii=False), 4000)
            if action == "text":
                return _truncate(sess.text() or "（页面无文本）", 6000)
            if action == "click":
                return sess.click(selector=args.get("selector"),
                                  x=args.get("x"), y=args.get("y"))
            if action == "screenshot":
                path = self._resolve(
                    str(args.get("path") or "screenshot.png"))
                return sess.screenshot(str(path))
            raise ToolError(
                f"未知 action：{action}"
                "（open/text/eval/click/screenshot/close）")
        except Exception as e:
            raise ToolError(str(e))  # 浏览器错误统一转 ToolError 回喂

    # ---------- 子代理委派 ----------
    def _delegate(self, args: dict) -> str:
        from .delegate import MAX_DEPTH, run_subagent
        if self._depth >= MAX_DEPTH:
            raise ToolError(f"超出嵌套委派深度（最多 {MAX_DEPTH} 层）")
        if self._client is None:
            raise ToolError("未注入 LLM 客户端，无法委派子代理")
        task = str(args.get("task") or "").strip()
        if not task:
            raise ToolError("delegate 需要 task 参数")
        subset = args.get("tools")
        if subset is not None:
            if (not isinstance(subset, list)
                    or not all(isinstance(x, str) for x in subset)):
                raise ToolError("tools 需要是工具名数组")
            unknown = [x for x in subset
                       if x not in ALL_TOOL_NAMES
                       and not x.startswith("mcp_")]
            if unknown:
                raise ToolError(f"未知工具子集：{unknown}")
            names = set(subset)
        else:
            names = set(ALL_TOOL_NAMES)
        names.discard("delegate")  # 子代理不得再委派
        names.add("finish")
        child = ToolBox(self.workdir, policy=self._policy,
                        allowed=frozenset(names), depth=self._depth + 1,
                        mcp_config=self._mcp_config)
        result = run_subagent(self._client, child, task)
        status = "成功" if result["ok"] else "失败"
        return f"子代理返回（{status}）：{result['output']}"

    # ---------- 对外 ----------
    def schemas(self) -> list:
        out = [
            {"type": "function", "function": {
                "name": "read_file",
                "description": "读取工作目录内的 UTF-8 文本文件",
                "parameters": {"type": "object",
                               "properties": {"path": {"type": "string"}},
                               "required": ["path"]}}},
            {"type": "function", "function": {
                "name": "write_file",
                "description": "覆盖写入文件（自动创建父目录）",
                "parameters": {"type": "object",
                               "properties": {"path": {"type": "string"},
                                              "content": {"type": "string"}},
                               "required": ["path", "content"]}}},
            {"type": "function", "function": {
                "name": "list_dir",
                "description": "列出目录内容",
                "parameters": {"type": "object",
                               "properties": {"path": {"type": "string"}},
                               "required": []}}},
            {"type": "function", "function": {
                "name": "run_command",
                "description": "在工作目录执行 shell 命令（超时 120 秒；"
                               "破坏性命令需人工确认）",
                "parameters": {"type": "object",
                               "properties": {"cmd": {"type": "string"}},
                               "required": ["cmd"]}}},
            {"type": "function", "function": {
                "name": "search",
                "description": "正则搜索文件，返回 文件:行号:内容",
                "parameters": {"type": "object",
                               "properties": {"pattern": {"type": "string"},
                                              "glob": {"type": "string"}},
                               "required": ["pattern"]}}},
            {"type": "function", "function": {
                "name": "replace",
                "description": "精确字符串替换；old 默认须唯一命中，"
                               "多处命中需传 count",
                "parameters": {"type": "object",
                               "properties": {"path": {"type": "string"},
                                              "old": {"type": "string"},
                                              "new": {"type": "string"},
                                              "count": {"type": "integer"}},
                               "required": ["path", "old", "new"]}}},
            {"type": "function", "function": {
                "name": "outline",
                "description": "列出 Python 文件的符号大纲（函数/类/方法、"
                               "限定名、行号范围）——改代码前先看结构",
                "parameters": {"type": "object",
                               "properties": {"path": {"type": "string"}},
                               "required": ["path"]}}},
            {"type": "function", "function": {
                "name": "ast_replace",
                "description": "AST 级整体替换：按限定名（如 foo 或 Foo.bar）"
                               "替换函数/类定义（含装饰器，自动缩进，写回前验证"
                               "可解析）——比字符串替换可靠，改整个定义时优先用",
                "parameters": {"type": "object",
                               "properties": {
                                   "path": {"type": "string"},
                                   "name": {"type": "string",
                                            "description": "限定名；重名时用 "
                                                           "类名.方法名"},
                                   "new_code": {"type": "string",
                                                "description": "新定义的完整 "
                                                               "源码（顶层缩进即可）"}},
                               "required": ["path", "name", "new_code"]}}},
            {"type": "function", "function": {
                "name": "find_symbol",
                "description": "全仓检索 Python 符号（函数/类/方法名正则），"
                               "返回 文件:行号:类型:限定名",
                "parameters": {"type": "object",
                               "properties": {"pattern": {"type": "string"}},
                               "required": ["pattern"]}}},
            {"type": "function", "function": {
                "name": "run_tests",
                "description": "发现并运行工作目录的 pytest 测试（L1 验证闸）："
                               "返回 exit 与摘要；无测试文件时如实说明",
                "parameters": {"type": "object",
                               "properties": {}, "required": []}}},
            {"type": "function", "function": {
                "name": "browse",
                "description": "浏览器操控（headless Edge/Chrome，CDP）："
                               "open 打开 URL / text 取页面文本 / eval 执行 JS / "
                               "click 点击（selector 或 x,y）/ screenshot 截图"
                               "（落工作目录，可附路径给模型看）/ close 关闭",
                "parameters": {"type": "object",
                               "properties": {
                                   "action": {"type": "string",
                                              "enum": ["open", "text", "eval",
                                                       "click", "screenshot",
                                                       "close"]},
                                   "url": {"type": "string"},
                                   "js": {"type": "string"},
                                   "selector": {"type": "string"},
                                   "x": {"type": "integer"},
                                   "y": {"type": "integer"},
                                   "path": {"type": "string",
                                            "description": "截图输出路径（工作目录内）"}},
                               "required": ["action"]}}},
            {"type": "function", "function": {
                "name": "apply_patch",
                "description": "应用标准 unified diff 补丁到工作目录内文件；"
                               "上下文必须与文件精确匹配",
                "parameters": {"type": "object",
                               "properties": {"patch": {
                                   "type": "string",
                                   "description": "unified diff 文本"}},
                               "required": ["patch"]}}},
            {"type": "function", "function": {
                "name": "git",
                "description": "本地 git 操作：init/status/diff/log/commit"
                               "（无网络副作用）",
                "parameters": {"type": "object",
                               "properties": {
                                   "action": {"type": "string",
                                              "enum": ["init", "status",
                                                       "diff", "log",
                                                       "commit"]},
                                   "message": {"type": "string",
                                               "description": "commit 时必填"}},
                               "required": ["action"]}}},
            {"type": "function", "function": {
                "name": "web_fetch",
                "description": "抓取 http/https 网页并转为纯文本"
                               "（网络操作需授权）",
                "parameters": {"type": "object",
                               "properties": {"url": {"type": "string"}},
                               "required": ["url"]}}},
            {"type": "function", "function": {
                "name": "web_search",
                "description": "DuckDuckGo 网页搜索，返回标题与链接"
                               "（网络操作需授权）",
                "parameters": {"type": "object",
                               "properties": {"query": {"type": "string"}},
                               "required": ["query"]}}},
            {"type": "function", "function": {
                "name": "todo",
                "description": "个人待办清单：read 读取 / add 添加（text）/ "
                               "done 完成（index 从 1 起）/ clear 清空",
                "parameters": {"type": "object",
                               "properties": {
                                   "action": {"type": "string",
                                              "enum": ["read", "add", "done",
                                                       "clear"]},
                                   "text": {"type": "string"},
                                   "index": {"type": "integer"}},
                               "required": ["action"]}}},
            {"type": "function", "function": {
                "name": "delegate",
                "description": "把独立的子任务委派给子代理（独立上下文，可并行多个）。"
                               "适合与当前对话耦合度低、可并行的子任务；"
                               "子代理不能再次委派",
                "parameters": {"type": "object",
                               "properties": {
                                   "task": {"type": "string",
                                            "description": "子任务的完整描述"
                                                           "（自包含：路径、目标、验收标准）"},
                                   "tools": {"type": "array",
                                             "items": {"type": "string"},
                                             "description": "可选：允许子代理使用的工具名子集"}},
                               "required": ["task"]}}},
            {"type": "function", "function": {
                "name": "finish",
                "description": "完成当前步骤，提交 summary",
                "parameters": {"type": "object",
                               "properties": {"summary": {"type": "string"}},
                               "required": ["summary"]}}},
        ]
        if self._allowed is not None:
            # 工具子集过滤；finish 永远保留（循环依赖它收尾）
            out = [s for s in out
                   if s["function"]["name"] in self._allowed
                   or s["function"]["name"] == "finish"]
        # MCP 动态工具（启动失败时静默跳过，不阻塞主流程）
        try:
            mcp_schemas = self.mcp.schemas()
            if self._allowed is not None:
                mcp_schemas = [s for s in mcp_schemas
                               if s["function"]["name"] in self._allowed]
            out += mcp_schemas
        except Exception:
            pass
        return out

    def execute(self, name: str, args: dict) -> str:
        handlers = {
            "read_file": self._read_file,
            "write_file": self._write_file,
            "list_dir": self._list_dir,
            "run_command": self._run_command,
            "search": self._search,
            "replace": self._replace,
            "outline": self._outline,
            "ast_replace": self._ast_replace,
            "find_symbol": self._find_symbol,
            "run_tests": self._run_tests,
            "browse": self._browse,
            "apply_patch": self._apply_patch,
            "git": self._git,
            "web_fetch": self._web_fetch,
            "web_search": self._web_search,
            "todo": self._todo,
            "delegate": self._delegate,
        }
        if name not in handlers:
            if name.startswith("mcp_"):
                if (self._allowed is not None and name not in self._allowed):
                    raise ToolError(f"当前工具子集不允许：{name}")
                policy = (self._policy if self._policy is not None
                          else perm.Policy.load())
                action, reason = policy.decide(name, args or {})
                if action == "deny":
                    raise ToolError(f"权限拒绝：{reason}")
                if action == "confirm" and not perm.request_confirm(
                        reason or name):
                    raise ToolError(f"未获确认，已取消：{reason or name}")
                from .mcp import McpError
                try:
                    return self.mcp.execute(name, args or {})
                except McpError as e:
                    raise ToolError(str(e))
            raise ToolError(f"未知工具：{name}")
        if (self._allowed is not None and name not in self._allowed
                and name != "finish"):
            raise ToolError(f"当前工具子集不允许：{name}")
        # 权限门控（policy 未注入时每次加载，配置热生效）
        policy = self._policy if self._policy is not None else perm.Policy.load()
        action, reason = policy.decide(name, args or {})
        if action == "deny":
            raise ToolError(
                f"权限拒绝：{reason}"
                f"（策略见 python -m agent.permissions --show）")
        if action == "confirm":
            desc = reason
            if name == "run_command":
                desc = f"{reason}：{args.get('cmd', '')}"
            if not perm.request_confirm(desc):
                raise ToolError(f"未获确认，已取消：{reason}")
        return handlers[name](args)
