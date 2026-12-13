"""計測の記録に添える、機材とメモリの情報(標準ライブラリだけ)。ホスト名や利用者名は取らない。"""
from __future__ import annotations

import os
import platform
import sys


def peak_memory_bytes() -> int | None:
    """このプロセスが使ったメモリの最大値(分からなければ None)。"""
    try:
        if os.name == "nt":
            import ctypes
            from ctypes import wintypes

            class Counters(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                            ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                            ("QuotaNonPagedPoolUsage", ctypes.c_size_t), ("PagefileUsage", ctypes.c_size_t),
                            ("PeakPagefileUsage", ctypes.c_size_t)]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetCurrentProcess.restype = wintypes.HANDLE
            k32.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD]
            c = Counters()
            c.cb = ctypes.sizeof(c)
            if k32.K32GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(c), c.cb):
                return int(c.PeakWorkingSetSize)
            return None
        import resource
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return int(peak if sys.platform == "darwin" else peak * 1024)
    except Exception:
        return None


def cpu_name() -> str:
    if os.name == "nt":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except OSError:
            pass
    return platform.processor() or platform.machine()


def host_info() -> dict:
    return {"os": platform.system(), "os_release": platform.release(), "cpu": cpu_name(),
            "cpu_count": os.cpu_count(), "python": platform.python_version()}


def pid_alive(pid: int) -> bool | None:
    """そのプロセスが動いているか。分からなければ None(ctxf.py の _pid_alive と同じ判定)。"""
    if pid <= 0:
        return False
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            h = k32.OpenProcess(0x1000, False, pid)       # PROCESS_QUERY_LIMITED_INFORMATION
            if not h:
                # 権限が足りないだけのこともある(ERROR_ACCESS_DENIED)。そのときは分からない
                return None if ctypes.get_last_error() == 5 else False
            try:
                code = wintypes.DWORD()
                if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                    return None
                return code.value == 259                  # STILL_ACTIVE
            finally:
                k32.CloseHandle(h)
        except (AttributeError, OSError):
            return None
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, OverflowError):          # OverflowError: pid として大きすぎる数
        return False
    except OSError:                                       # 権限が無いなど
        return None


FILE_WRITER_SLACK_SECONDS = 2.0      # 時計とファイルの時刻の粗さの分


def process_started_at(pid: int) -> float | None:
    """そのプロセスが始まった時刻(1970 年からの秒)。分からなければ None(macOS など)。"""
    ident = process_start_id(pid)
    try:
        if ident and ident.startswith("windows:"):
            # FILETIME(1601 年からの 100 ナノ秒)
            return (int(ident[len("windows:"):], 16) - 116444736000000000) / 1e7
        if ident and ident.startswith("linux:"):
            with open("/proc/stat", encoding="ascii") as f:
                boot = next(int(line.split()[1]) for line in f if line.startswith("btime "))
            return boot + int(ident.rsplit(":", 1)[1]) / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, StopIteration, AttributeError):
        pass
    return None


def file_writer_alive(path, pid: int) -> bool | None:
    """path を書いている(名前に pid を入れた途中のファイルの)プロセスが、まだ動いているか。分からなければ None。
    pid が生きていても、そのプロセスが、ファイルが最後に書かれた後に始まっていれば、別のプロセス(pid の
    使い回し)なので False。"""
    alive = pid_alive(pid)
    if alive is False:
        return False
    started = process_started_at(pid)
    if started is not None:
        try:
            if started > os.stat(path).st_mtime + FILE_WRITER_SLACK_SECONDS:
                return False
        except OSError:
            pass
    return alive


def process_start_id(pid: int) -> str | None:
    """PID が同じ別プロセスかを見分ける識別子。取得できない OS・権限では None。"""
    if pid <= 0:
        return None
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class FileTime(ctypes.Structure):
                _fields_ = [("low", wintypes.DWORD), ("high", wintypes.DWORD)]

            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.OpenProcess.restype = wintypes.HANDLE
            k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            k32.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(FileTime),
                                            ctypes.POINTER(FileTime), ctypes.POINTER(FileTime),
                                            ctypes.POINTER(FileTime)]
            k32.GetProcessTimes.restype = wintypes.BOOL
            k32.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            try:
                created = FileTime()
                exited, kernel, user = FileTime(), FileTime(), FileTime()
                if not k32.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(exited),
                                           ctypes.byref(kernel), ctypes.byref(user)):
                    return None
                ticks = (created.high << 32) | created.low
                return f"windows:{ticks:x}"
            finally:
                k32.CloseHandle(handle)
        except (AttributeError, OSError):
            return None
    if sys.platform.startswith("linux"):
        try:
            with open(f"/proc/{pid}/stat", encoding="ascii") as f:
                stat = f.read()
            fields = stat[stat.rfind(")") + 2:].split()
            if len(fields) <= 19 or not fields[19].isdigit():
                return None
            with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as f:
                boot_id = f.read().strip()
            return f"linux:{boot_id}:{fields[19]}" if boot_id else None
        except OSError:
            return None
    return None
