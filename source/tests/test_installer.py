"""安装程序逻辑测试（解压/防穿越/快捷方式）。"""
from __future__ import annotations

import subprocess
import zipfile
from pathlib import Path

import pytest

from installer import make_installer as mi


def _make_payload(tmp_path, entries: dict) -> Path:
    p = tmp_path / "payload.zip"
    with zipfile.ZipFile(p, "w") as z:
        for name, content in entries.items():
            z.writestr(name, content)
    return p


def test_extract_payload(tmp_path):
    payload = _make_payload(tmp_path, {
        "天启.exe": b"EXE",
        "sub/readme.txt": "说明".encode("utf-8"),
    })
    dest = tmp_path / "install"
    names = mi.extract_payload(dest, payload)
    assert sorted(names) == ["sub/readme.txt", "天启.exe"]
    assert (dest / "天启.exe").read_bytes() == b"EXE"
    assert (dest / "sub" / "readme.txt").read_text(encoding="utf-8") == "说明"


def test_extract_blocks_path_traversal(tmp_path):
    payload = tmp_path / "evil.zip"
    with zipfile.ZipFile(payload, "w") as z:
        z.writestr("../evil.txt", "x")
    with pytest.raises(ValueError):  # relative_to 越界即抛
        mi.extract_payload(tmp_path / "install", payload)
    assert not (tmp_path / "evil.txt").exists()


def test_extract_missing_payload(tmp_path):
    with pytest.raises(FileNotFoundError):
        mi.extract_payload(tmp_path / "d", tmp_path / "no.zip")


def _has_com() -> bool:
    try:
        r = subprocess.run(
            ["powershell", "-NoProfile", "-Command",
             "$w = New-Object -ComObject WScript.Shell; Write-Output ok"],
            capture_output=True, timeout=15)
        return b"ok" in (r.stdout or b"")
    except Exception:
        return False


def test_create_shortcut(tmp_path):
    if not _has_com():
        pytest.skip("无 COM 环境")
    target = tmp_path / "app.exe"
    target.write_bytes(b"MZ")
    lnk = tmp_path / "app.lnk"
    mi.create_shortcut(target, lnk, tmp_path)
    assert lnk.is_file()
    assert lnk.stat().st_size > 0


def test_install_no_shortcuts(tmp_path):
    payload = _make_payload(tmp_path, {"天启.exe": b"MZ",
                                       "README_内测.md": "说明"})
    dest = tmp_path / "prog"
    names = mi.extract_payload(dest, payload)
    assert len(names) == 2
    assert (dest / "天启.exe").exists()


def test_default_dest():
    d = mi.default_dest()
    assert "Programs" in str(d)
    assert mi.APP_NAME in str(d)


def test_payload_path_source_mode():
    p = mi.payload_path()
    assert p.name == "payload.zip"  # 源码模式：脚本同目录
