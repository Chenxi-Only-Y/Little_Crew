"""线程内取消上下文（agent 层可用的最小依赖）。

runtime 层把用户的取消信号（CANCEL 文件 / cancel Event）绑到当前线程；
agent 层的模型调用和子进程执行只读取这个上下文，不反向依赖 runtime。
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator

_LOCAL = threading.local()


def bind(check: Callable[[], bool] | None) -> Any:
    previous = getattr(_LOCAL, "check", None)
    _LOCAL.check = check
    return previous


def restore(previous: Any) -> None:
    _LOCAL.check = previous


@contextmanager
def scope(check: Callable[[], bool] | None) -> Iterator[None]:
    previous = bind(check)
    try:
        yield
    finally:
        restore(previous)


def current() -> Callable[[], bool] | None:
    return getattr(_LOCAL, "check", None)


def cancelled() -> bool:
    check = current()
    return bool(check and check())
