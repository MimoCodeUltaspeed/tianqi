"""天启 V1.0-pro-smart — 终端交互面板（纯标准库 ANSI，无表情符号）。"""

from __future__ import annotations

import os
import sys


def enable_ansi() -> bool:
    """Windows 下开启 VT/ANSI 处理；失败返回 False（纯文本降级）。"""
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
            return True
    except Exception:
        pass
    os.system("")  # 兜底：部分终端靠这条激活
    return True


class Paint:
    """ANSI 上色工具；不支持时全部降级为原文。"""

    def __init__(self, enabled: bool = True):
        self.enabled = enabled

    def _wrap(self, codes: str, text: str) -> str:
        if not self.enabled:
            return text
        return f"\x1b[{codes}m{text}\x1b[0m"

    def bold(self, t): return self._wrap("1", t)
    def dim(self, t): return self._wrap("2", t)
    def cyan(self, t): return self._wrap("36", t)
    def green(self, t): return self._wrap("32", t)
    def yellow(self, t): return self._wrap("33", t)
    def blue(self, t): return self._wrap("34", t)
    def magenta(self, t): return self._wrap("35", t)
    def red(self, t): return self._wrap("31", t)
    def bold_cyan(self, t): return self._wrap("1;36", t)
    def bold_green(self, t): return self._wrap("1;32", t)
    def bold_yellow(self, t): return self._wrap("1;33", t)
    def bold_red(self, t): return self._wrap("1;31", t)
    def bold_magenta(self, t): return self._wrap("1;35", t)


HELP_TEXT = """可用命令：
  /help      显示本帮助
  /model     查看或切换模型（/model xiaomi/mimo-v2.6-pro）
  /settings  查看当前设置
  /log       查看上一个任务的完整过程日志
  /new       开启新会话（当前会话已自动保存）
  /sessions  查看本机会话列表（最近 10 个）
  /stats     本次运行统计（LLM 调用 / tokens / 工具）
  /memory    查看长期记忆    /remember 内容  记入长期记忆
  /queue     定时任务队列    /queue add 14:30 任务  /queue del ID
  /evolve    自迭代状态（反馈/教训/待审批提案）
  /clear     清屏
  /proj      项目概况（天启code）    /tests  运行测试    /diff  变更摘要
  /init      生成项目说明（天启code） /undo  回滚刚才的修改 /review 审查变更
  /run 命令  直接执行命令（天启code）  /mode  Agent/流水线 模式切换
  q / quit   退出

直接输入问题 → 秒回；输入任务（含 创建/修改/运行 等词）→ 走执行流水线。
模糊任务（含 优化/性能 等词）会先问清要求再动手。
天启code 中任务默认走直连 Agent 循环（/mode 可切换）；输入 @文件路径 可引用文件。"""


class Panel:
    """终端面板：顶部状态栏 + 彩色对话 + 斜杠命令 + 过程日志。"""

    def __init__(self, model: str, workdir: str,
                 title: str = "天启 V2.1"):
        self.paint = Paint(enable_ansi())
        self.model = model
        self.workdir = workdir
        self.title = title
        self.process_log: list[str] = []
        self._step_idx = 0
        self._total_steps = 0

    # ── 顶部状态栏 ──

    @staticmethod
    def _disp_width(s: str) -> int:
        """显示宽度：东亚全角字符按 2 列计。"""
        import unicodedata
        return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1
                   for c in s)

    def prompt_label(self) -> str:
        """输入提示符（天启code 可覆写为 ❯）。"""
        return self.paint.bold_green("你：")

    def draw_topbar(self) -> None:
        p = self.paint
        title_plain = self.title
        title = p.bold_cyan(title_plain)
        model = p.dim(f"模型: {self.model}")
        wd = p.dim(f"目录: {self.workdir}")
        hint = p.dim("输入 /help 查看命令")
        bar = f"{title}  |  {model}  |  {wd}"
        barw = (self._disp_width(title_plain)
                + self._disp_width(f"模型: {self.model}")
                + self._disp_width(f"目录: {self.workdir}") + 10)
        width = max(78, barw + 5)  # 内容过长时盒子随内容加宽
        pad = max(0, width - 2 - 3 - barw)  # 边框2 + 前导空格1 + bar 后2空格
        print(p.cyan("╭" + "─" * (width - 2) + "╮"))
        print(p.cyan("│") + f" {bar}  " + " " * pad + p.cyan("│"))
        hint_pad = max(0, width - 3 - self._disp_width("输入 /help 查看命令"))
        print(p.cyan("│") + f" {hint}" + " " * hint_pad + p.cyan("│"))
        print(p.cyan("╰" + "─" * (width - 2) + "╯"))
        print()

    # ── 对话区 ──

    def user_line(self, text: str) -> None:
        print(f"{self.paint.bold_green('你：')}{text}")

    def assistant_line(self, text: str) -> None:
        """回复用「天启：」标签，多行时第二行起缩进对齐。"""
        lines = text.splitlines() or [""]
        p = self.paint
        print(f"{p.bold_cyan('天启：')}{lines[0]}")
        for line in lines[1:]:
            print(f"      {line}")

    def assistant_stream_start(self) -> None:
        """流式回复：先打标签，后续 delta 直接写。"""
        print(f"{self.paint.bold_cyan('天启：')}", end="", flush=True)

    def stream_close(self) -> None:
        """流式结束后补换行（若还有未闭合的流）。"""
        sys.stdout.write("\n")
        sys.stdout.flush()

    # ── 状态行（规划/执行/验收，无表情） ──

    def status(self, kind: str, text: str = "") -> None:
        p = self.paint
        if kind == "plan_start":
            print(p.yellow("规划中..."))
        elif kind == "plan_done":
            m = text
            try:
                import re
                mm = re.search(r"计划 (\d+) 步", m)
                if mm:
                    self._total_steps = int(mm.group(1))
                    self._step_idx = 0
                    print(p.green(f"规划完成，共 {self._total_steps} 步"))
                else:
                    print(p.green("规划完成"))
            except Exception:
                print(p.green("规划完成"))
        elif kind == "step":
            self._step_idx += 1
            idx = self._step_idx
            total = self._total_steps or "?"
            short = text[:40] + ("..." if len(text) > 40 else "")
            print(p.blue(f"执行 {idx}/{total}：{short}"))
        elif kind == "sup_start":
            print(p.yellow("验收中..."))
        elif kind == "sup_pass":
            print(p.green("验收通过"))
        elif kind == "sup_fail":
            short = text[:40] + ("..." if len(text) > 40 else "")
            print(p.red(f"验收未通过：{short}"))
        elif kind == "done_hint":
            print(p.dim("[/log 查看完整过程]"))
        elif kind == "error":
            print(p.red(f"出错：{text}"))

    # ── 过程日志 ──

    def log_event(self, role: str, text: str) -> None:
        self.process_log.append(f"[{role}] {text}")

    def log_delta(self, text: str) -> None:
        self.process_log.append(text)

    def show_log(self) -> None:
        p = self.paint
        if not self.process_log:
            print(p.dim("（暂无过程记录）"))
            return
        print(p.cyan("─" * 40))
        for line in self.process_log:
            if line.startswith("[timing]"):
                print(p.dim(line))
            elif line.startswith("[tool]"):
                print(p.dim(f"  {line}"))
            elif line.startswith("[planner]") or line.startswith("[supervisor]"):
                print(p.yellow(line))
            elif line.startswith("[executor]"):
                print(p.blue(line))
            else:
                print(line)
        print(p.cyan("─" * 40))
        print(p.dim(f"共 {len(self.process_log)} 条"))

    # ── 设置展示 ──

    def show_settings(self) -> None:
        p = self.paint
        print(p.cyan("─" * 40))
        print(f"  模型:   {self.model}")
        print(f"  目录:   {self.workdir}")
        print(p.cyan("─" * 40))

    def clear(self) -> None:
        os.system("cls" if os.name == "nt" else "clear")
        self.draw_topbar()
