"""天启 V2.1 安装程序（PyInstaller 自制，替代缺失原厂脚本）。

- 图形界面：选择目录 → 解压内嵌 payload.zip → 创建桌面/开始菜单快捷方式
- 源码模式：payload.zip 放本脚本同目录即可（便于测试与二次打包）
- 非交互：python installer/make_installer.py --cli [--dest 目录]
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

APP_NAME = "天启"
APP_VERSION = "2.1"


def payload_path() -> Path:
    """payload.zip 位置：PyInstaller 临时目录或脚本同目录。"""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / "payload.zip"
    return Path(__file__).parent / "payload.zip"


def default_dest() -> Path:
    return Path.home() / "AppData" / "Local" / "Programs" / APP_NAME


def extract_payload(dest: Path, payload: Path | None = None) -> list:
    """解压 payload 到目标目录（防路径穿越），返回文件名列表。"""
    p = Path(payload) if payload else payload_path()
    if not p.is_file():
        raise FileNotFoundError(f"缺少安装数据：{p}")
    dest = Path(dest).resolve()
    dest.mkdir(parents=True, exist_ok=True)
    names = []
    with zipfile.ZipFile(p) as z:
        for info in z.infolist():
            target = (dest / info.filename).resolve()
            target.relative_to(dest)  # 越界即抛
            if info.is_dir():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with z.open(info) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            names.append(info.filename)
    return names


def create_shortcut(target: Path, lnk_path: Path,
                    workdir: Path | None = None) -> None:
    """WScript.Shell COM 创建 .lnk（Windows 原生，无需额外依赖）。"""
    target = str(Path(target).resolve())
    lnk_path = str(Path(lnk_path).resolve())
    wd = str(Path(workdir).resolve()) if workdir else str(
        Path(target).parent)
    ps = (
        "$w = New-Object -ComObject WScript.Shell; "
        f"$s = $w.CreateShortcut('{lnk_path}'); "
        f"$s.TargetPath = '{target}'; "
        f"$s.WorkingDirectory = '{wd}'; "
        f"$s.IconLocation = '{target},0'; "
        "$s.Save()"
    )
    subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                   capture_output=True, timeout=30, check=False)
    if not Path(lnk_path).is_file():
        raise RuntimeError(f"快捷方式创建失败：{lnk_path}")


def install(dest: Path, make_desktop: bool = True,
            make_start_menu: bool = True) -> dict:
    """执行安装：解压 + 快捷方式。返回 {files, shortcuts, dest}。"""
    dest = Path(dest).resolve()
    files = extract_payload(dest)
    exe = dest / f"{APP_NAME}.exe"
    result = {"files": files, "shortcuts": [], "dest": str(dest)}
    if not exe.is_file():
        raise FileNotFoundError(f"安装包缺少 {APP_NAME}.exe：{exe}")
    if make_desktop:
        lnk = Path.home() / "Desktop" / f"{APP_NAME}.lnk"
        create_shortcut(exe, lnk, dest)
        result["shortcuts"].append(str(lnk))
    if make_start_menu:
        lnk = (Path.home() / "AppData" / "Roaming" / "Microsoft" / "Windows"
               / "Start Menu" / "Programs" / f"{APP_NAME}.lnk")
        create_shortcut(exe, lnk, dest)
        result["shortcuts"].append(str(lnk))
    return result


def run_gui() -> int:
    import tkinter as tk
    from tkinter import filedialog, messagebox

    root = tk.Tk()
    root.title(f"{APP_NAME} V{APP_VERSION} 安装程序")
    root.geometry("540x260")
    root.resizable(False, False)

    tk.Label(root, text=f"{APP_NAME} V{APP_VERSION}",
             font=("Microsoft YaHei UI", 16, "bold")).pack(pady=(18, 2))
    tk.Label(root, text="通用代码自动化 Multi-Agent — 选择安装目录",
             font=("Microsoft YaHei UI", 10)).pack()

    row = tk.Frame(root)
    row.pack(fill="x", padx=24, pady=14)
    dest_var = tk.StringVar(value=str(default_dest()))
    entry = tk.Entry(row, textvariable=dest_var, width=46)
    entry.pack(side="left", fill="x", expand=True)

    def browse():
        chosen = filedialog.askdirectory(initialdir=dest_var.get())
        if chosen:
            dest_var.set(chosen)

    tk.Button(row, text="浏览...", command=browse).pack(
        side="right", padx=(8, 0))

    log_var = tk.StringVar(value="点「安装」开始。")
    tk.Label(root, textvariable=log_var, fg="#666",
             font=("Microsoft YaHei UI", 9)).pack()

    def do_install():
        btn.configure(state="disabled")
        try:
            result = install(Path(dest_var.get()))
            log_var.set(f"完成：{len(result['files'])} 个文件，"
                        f"{len(result['shortcuts'])} 个快捷方式")
            messagebox.showinfo(
                f"{APP_NAME} 安装完成",
                f"已安装到：{result['dest']}" + chr(10) + chr(10) +
                "桌面与开始菜单已创建快捷方式。")
            root.destroy()
        except Exception as e:
            log_var.set(f"安装失败：{e}")
            btn.configure(state="normal")

    btn = tk.Button(root, text="安 装", width=16, command=do_install,
                    font=("Microsoft YaHei UI", 11, "bold"))
    btn.pack(pady=10)

    root.mainloop()
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="天启安装程序")
    p.add_argument("--cli", action="store_true", help="非交互安装")
    p.add_argument("--dest", help="安装目录（配合 --cli）")
    p.add_argument("--no-shortcuts", action="store_true",
                   help="不创建快捷方式（配合 --cli）")
    args = p.parse_args(argv)
    if args.cli:
        dest = Path(args.dest) if args.dest else default_dest()
        try:
            result = install(dest, make_desktop=not args.no_shortcuts,
                             make_start_menu=not args.no_shortcuts)
        except Exception as e:
            print(f"安装失败：{e}", file=sys.stderr)
            return 1
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    return run_gui()


if __name__ == "__main__":
    raise SystemExit(main())
