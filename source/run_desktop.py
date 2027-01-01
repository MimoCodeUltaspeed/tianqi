"""PyInstaller 打包入口：双击/直接运行 → 天启桌面窗口。"""
from __future__ import annotations

from agent.desktop import main

if __name__ == "__main__":
    raise SystemExit(main())
