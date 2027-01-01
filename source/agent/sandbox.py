"""命令沙箱：Windows Job Object（进程树归组 + 父亡即杀）+ 可选 Docker 包装。

- Job 模式（默认，best-effort）：所有 run_command 子进程进同一 Job；
  Job 句柄随进程退出关闭 → KILL_ON_JOB_CLOSE 连带清理残留子进程树
- Docker 模式（permissions.json 配 use_docker 且本机有 docker 时）：
  命令包进 docker run --rm（工作目录挂载到 /work）
- 任何沙箱失败都不阻塞命令执行（降级为无沙箱）
"""
from __future__ import annotations

import ctypes
import shutil

JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class JobSandbox:
    """Windows Job Object：把子进程树归组，父进程退出即连带清理。"""

    def __init__(self, kill_on_close: bool = True):
        self._handle = None
        self._k32 = None
        if not hasattr(ctypes, "windll"):
            return  # 非 Windows：静默不启用
        try:
            k32 = ctypes.windll.kernel32
            handle = k32.CreateJobObjectW(None, None)
            if not handle:
                return
            info = _ExtendedLimitInformation()
            if kill_on_close:
                info.BasicLimitInformation.LimitFlags = (
                    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
            ok = k32.SetInformationJobObject(
                handle, JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info), ctypes.sizeof(info))
            if not ok:
                k32.CloseHandle(handle)
                return
            self._handle = handle
            self._k32 = k32
        except Exception:
            self._handle = None

    @property
    def active(self) -> bool:
        return bool(self._handle)

    def apply(self, proc) -> bool:
        """把 Popen 子进程放入 Job；失败返回 False（不影响命令执行）。"""
        if not self._handle:
            return False
        try:
            return bool(self._k32.AssignProcessToJobObject(
                self._handle, int(proc._handle)))
        except Exception:
            return False

    def close(self) -> None:
        if self._handle and self._k32:
            try:
                self._k32.CloseHandle(self._handle)  # 触发 KILL_ON_JOB_CLOSE
            except Exception:
                pass
        self._handle = None


def docker_available() -> bool:
    return bool(shutil.which("docker"))


def wrap_docker(cmd: str, workdir, image: str = "python:3.12-slim") -> str:
    """把命令包成 docker run --rm（工作目录挂载 /work）。仅在可用时被调用。"""
    workdir = str(workdir).replace("\\", "/")
    escaped = cmd.replace("'", "'\\''")
    return (f'docker run --rm -v "{workdir}:/work" -w /work '
            f"{image} sh -lc '{escaped}'")
