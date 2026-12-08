"""统一的子进程执行器：独立进程组 + 可取消 + 先礼后兵终止。

背景（2026-12-06）：画布/管线里很多 ffmpeg、TTS、H3 调用直接用
``subprocess.run``。取消任务时只能等它们自己跑完，或者只杀掉外层进程，
派生进程会变成孤儿并占住文件/端口。这里统一成：

1. 每次启动都建独立进程组（POSIX ``start_new_session`` / Windows
   ``CREATE_NEW_PROCESS_GROUP``）；
2. 等待期间轮询线程内绑定的取消信号，收到取消立即终止整组；
3. 先 ``SIGTERM`` / ``CTRL_BREAK_EVENT``，宽限 3 秒再 ``SIGKILL`` /
   ``taskkill /T /F``；
4. 超时同样按整组终止，不留下孤儿进程。
"""

from __future__ import annotations

import os
import signal
import subprocess
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator

from little_crew.agent import cancellation as agent_cancellation

_CANCEL_CHECK: ContextVar[Callable[[], bool] | None] = ContextVar(
    "little_crew_proc_cancel_check", default=None
)
_GRACE_SECONDS = 3.0


class ProcessCancelled(RuntimeError):
    """任务被用户取消；调用方可以把它映射成 blocked/stopped。"""


def bind_cancel(check: Callable[[], bool] | None) -> Any:
    previous = (_CANCEL_CHECK.get(), agent_cancellation.bind(check))
    _CANCEL_CHECK.set(check)
    return previous


def restore_cancel(previous: Any) -> None:
    try:
        local_previous, agent_previous = previous
    except (TypeError, ValueError):
        local_previous, agent_previous = previous, None
    _CANCEL_CHECK.set(local_previous)
    agent_cancellation.restore(agent_previous)


@contextmanager
def cancellation(check: Callable[[], bool] | None) -> Iterator[None]:
    previous = bind_cancel(check)
    try:
        yield
    finally:
        restore_cancel(previous)


def _cancelled() -> bool:
    check = _CANCEL_CHECK.get()
    return bool((check and check()) or agent_cancellation.cancelled())


def _popen_options() -> dict[str, Any]:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def _terminate_group(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    try:
        if os.name == "nt":
            if hasattr(subprocess, "CTRL_BREAK_EVENT"):
                process.send_signal(subprocess.CTRL_BREAK_EVENT)
        else:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
    except (OSError, ValueError):
        pass
    try:
        process.wait(timeout=_GRACE_SECONDS)
        return
    except subprocess.TimeoutExpired:
        pass
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                           capture_output=True, timeout=10)
        else:
            os.killpg(os.getpgid(process.pid), signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass


def run(args: Any, *, input: Any = None, capture_output: bool = False, text: bool = False,
        check: bool = False, timeout: float | None = None, cwd: Any = None,
        env: Any = None, stdin: Any = None, **kwargs: Any) -> subprocess.CompletedProcess:
    """``subprocess.run`` 的兼容版本；额外支持线程内绑定的取消信号。"""
    stdout = kwargs.pop("stdout", subprocess.PIPE if capture_output else None)
    stderr = kwargs.pop("stderr", subprocess.PIPE if capture_output else None)
    process = subprocess.Popen(
        args,
        stdin=stdin if stdin is not None else (subprocess.PIPE if input is not None else subprocess.DEVNULL),
        stdout=stdout, stderr=stderr, cwd=cwd, env=env,
        text=text, **_popen_options(), **kwargs,
    )
    deadline = None if timeout is None else time.monotonic() + float(timeout)
    out: Any = None
    err: Any = None
    try:
        while True:
            if _cancelled():
                _terminate_group(process)
                raise ProcessCancelled("任务已取消")
            if deadline is not None and time.monotonic() > deadline:
                _terminate_group(process)
                raise subprocess.TimeoutExpired(args, timeout)
            try:
                out, err = process.communicate(input=input, timeout=0.2)
                break
            except subprocess.TimeoutExpired:
                input = None                      # 只能喂一次；后续轮询不再重复写
                continue
    finally:
        if process.poll() is None:
            _terminate_group(process)
    result = subprocess.CompletedProcess(args, process.returncode, out, err)
    if check and process.returncode:
        raise subprocess.CalledProcessError(process.returncode, args, output=out, stderr=err)
    return result
