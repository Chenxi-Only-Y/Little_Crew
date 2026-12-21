"""线程内取消上下文（agent 层可用的最小依赖）。

runtime 层把用户的取消信号（CANCEL 文件 / cancel Event）绑到当前线程；
agent 层的模型调用和子进程执行只读取这个上下文，不反向依赖 runtime。
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Callable, Iterator

_CANCEL_CHECK: ContextVar[Callable[[], bool] | None] = ContextVar(
    "little_crew_cancel_check", default=None
)


def bind(check: Callable[[], bool] | None) -> Any:
    previous = _CANCEL_CHECK.get()
    _CANCEL_CHECK.set(check)
    return previous


def restore(previous: Any) -> None:
    _CANCEL_CHECK.set(previous)


@contextmanager
def scope(check: Callable[[], bool] | None) -> Iterator[None]:
    previous = bind(check)
    try:
        yield
    finally:
        restore(previous)


def current() -> Callable[[], bool] | None:
    return _CANCEL_CHECK.get()


def cancelled() -> bool:
    check = current()
    return bool(check and check())


def wait(seconds: float) -> bool:
    """Wait between provider requests. False means the caller must stop."""
    check = current()
    if check is None:
        time.sleep(seconds)
        return True
    remaining = seconds
    while remaining > 0 and not check():
        delay = min(0.2, remaining)
        time.sleep(delay)
        remaining -= delay
    return not check()
