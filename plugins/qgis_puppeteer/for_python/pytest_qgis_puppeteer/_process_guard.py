"""pytest が片付けをしないまま終わっても、起こした QGIS と Hub を残さない。

ふつうは fixture の後片付けが止める。IDE の停止ボタン、CI の打ち切り、Windows の
pytest-timeout（``os._exit``）、後片付けの途中の Ctrl+C では、それが走らない。

- Windows: 起こしたプロセスを Job Object に入れる（``KILL_ON_JOB_CLOSE``）。Job の
  ハンドルは pytest だけが持つので、pytest がどう終わっても OS が閉じ、中のプロセス
  （``.bat`` から起きた QGIS も）を止める。Job に入るのは、pytest が起こしたプロセスと、
  そこから起きたものだけ
- Windows 以外と、Job に入れられなかったとき: Python がふつうに終わるときだけ、残っている
  ものを止める（``atexit``）。強制終了された pytest の QGIS は残る

片付けが済んだら `ProcessGuard.release` で外す。そのあとは何も止めない（ランチャーが
わざと残したプロセスを巻き込まない）。
"""

from __future__ import annotations

import atexit
import contextlib

# ここで読み込んでおく。初めて読むと 10 ms ほどかかり、起こしたあとで読むと、すぐ終わる
# ランチャー（``start`` だけの .bat）が、Job に入れる前に終わってしまう
import ctypes
import logging
import os
import subprocess
import sys
from ctypes import wintypes
from functools import lru_cache
from typing import Any

from qgis_puppeteer.hub_spawn import windows_tool_path

logger = logging.getLogger("pytest_qgis_puppeteer._process_guard")

_JOB_OBJECT_LIMIT_BREAKAWAY_OK = 0x0800
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9

# まだ外していない guard。fork した子では止めないように、起こした pid も覚える
_active: set[ProcessGuard] = set()


class ProcessGuard:
    """起こしたプロセス 1 つと、そこから起きたものを、pytest と一緒に終わらせる。"""

    def __init__(self, proc: subprocess.Popen[bytes]) -> None:
        self._proc = proc
        self._owner = os.getpid()
        self._job: int | None = None
        if sys.platform == "win32":
            try:
                self._job = _job_with(proc)
            except OSError as exc:
                # 入れられなくても、ふつうの後片付けは今までどおり働く
                logger.debug("Could not put pid=%d in a job object: %s", proc.pid, exc)
        _active.add(self)

    @property
    def survives_a_kill(self) -> bool:
        """pytest が強制終了されても、起こしたプロセスを止められるか。"""
        return self._job is not None

    def release(self) -> None:
        """片付けが済んだので外す。残っているプロセスがあっても、もう止めない。"""
        _active.discard(self)
        job, self._job = self._job, None
        if job is not None:
            _disarm(job)

    def kill(self) -> None:
        """残っているプロセスを、待たずに止める（pytest の終わりに、片付けが済んでいないとき）。"""
        _active.discard(self)
        if os.getpid() != self._owner:
            return  # fork した子。起こしたのは親
        job, self._job = self._job, None
        if job is not None:
            _close(job)  # KILL_ON_JOB_CLOSE
        elif sys.platform == "win32":
            if self._proc.poll() is None:
                # シェルを通さず、引数は自分で起こしたプロセスの pid だけ
                subprocess.run(  # nosec B603
                    [windows_tool_path("taskkill"), "/PID", str(self._proc.pid), "/T", "/F"],
                    check=False,
                    capture_output=True,
                )
        else:
            import signal as _signal

            # 起こすときに start_new_session で自分のグループにしてある
            with contextlib.suppress(OSError):
                os.killpg(self._proc.pid, _signal.SIGKILL)


def guard(proc: subprocess.Popen[bytes]) -> ProcessGuard:
    """``proc`` を見張る。起こした直後に呼ぶ（中から起きるプロセスも入るように）。"""
    return ProcessGuard(proc)


@atexit.register
def _kill_what_is_left() -> None:
    for item in list(_active):
        if isinstance(item._proc, subprocess.Popen):
            with contextlib.suppress(Exception):
                item.kill()


# ============================================================
# Job Object（Windows）
# ============================================================


@lru_cache(maxsize=1)
def _kernel32() -> Any:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined]
    kernel32.CreateJobObjectW.restype = wintypes.HANDLE
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    kernel32.SetInformationJobObject.restype = wintypes.BOOL
    kernel32.SetInformationJobObject.argtypes = [
        wintypes.HANDLE,
        ctypes.c_int,
        ctypes.c_void_p,
        wintypes.DWORD,
    ]
    kernel32.AssignProcessToJobObject.restype = wintypes.BOOL
    kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    return kernel32


def _last_error(what: str) -> OSError:
    code = ctypes.get_last_error()  # type: ignore[attr-defined]
    return OSError(f"{what} failed (error {code})")


def _set_limits(job: int, flags: int) -> bool:
    class _BasicLimits(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", wintypes.DWORD),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", wintypes.DWORD),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", wintypes.DWORD),
            ("SchedulingClass", wintypes.DWORD),
        ]

    class _ExtendedLimits(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", _BasicLimits),
            ("IoInfo", ctypes.c_uint64 * 6),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    info = _ExtendedLimits()
    info.BasicLimitInformation.LimitFlags = flags
    return bool(
        _kernel32().SetInformationJobObject(
            job, _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION, ctypes.byref(info), ctypes.sizeof(info)
        )
    )


def _job_with(proc: subprocess.Popen[bytes]) -> int | None:
    """``proc`` だけを入れた Job を作り、ハンドルを返す。

    プロセスは Popen の持つハンドルで指す（pid で開くと、使い回された pid の無関係な
    プロセスを入れうる）。pytest 自身が Job の中（CI・IDE）でも、Windows 8 以降は
    入れ子にできる。ハンドルは子に引き継がれない。
    """
    handle = getattr(proc, "_handle", None)
    if handle is None:
        return None
    kernel32 = _kernel32()
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        raise _last_error("CreateJobObject")
    try:
        if not _set_limits(
            job, _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | _JOB_OBJECT_LIMIT_BREAKAWAY_OK
        ):
            raise _last_error("SetInformationJobObject")
        if not kernel32.AssignProcessToJobObject(job, int(handle)):
            raise _last_error("AssignProcessToJobObject")
    except BaseException:
        _disarm(job)
        raise
    return job


def _disarm(job: int) -> None:
    """中のプロセスを止めずに Job を閉じる。"""
    if _set_limits(job, _JOB_OBJECT_LIMIT_BREAKAWAY_OK):
        _close(job)
    # 外せなければ閉じない（閉じると止まる）。pytest が終わるときに OS が閉じる


def _close(job: int) -> None:
    _kernel32().CloseHandle(job)
