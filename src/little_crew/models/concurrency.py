"""Process-wide limits for shared model backends."""

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from typing import Callable
from threading import Lock, local
from urllib.parse import urlsplit

from little_crew.models.spec import Backend

# Waiting for a serial model is interruptible even when another episode owns it.
_observer: ContextVar[Callable[[str], None] | None] = ContextVar("model_boundary", default=None)


@contextmanager
def observe_requests(observer):
    token = _observer.set(observer)
    try:
        yield
    finally:
        _observer.reset(token)


class _Slot:
    def __init__(self):
        self._lock = Lock()
        self._owner = local()
        self.acquire = self._lock.acquire
        self.release = self._lock.release

    def __enter__(self):
        return self.resume()

    def resume(self):
        observe = _observer.get()
        if observe is None:
            self.acquire()
            self._owner.held = True
            return True
        while True:
            observe("")
            if self.acquire(timeout=0.1):
                self._owner.held = True
                try:
                    observe("")
                except BaseException:
                    self.__exit__()
                    raise
                return True

    def park(self):
        """Yield a slot at a safe pause boundary, only from its owning worker."""
        if getattr(self._owner, "held", False):
            self.__exit__()
            return True
        return False

    def __exit__(self, *_):
        if getattr(self._owner, "held", False):
            self._owner.held = False
            self.release()


_local_slot = _Slot()
_serial_slots: dict[tuple[str, str], _Slot] = {}
_serial_slots_guard = Lock()


def local_model_slot():
    return _local_slot


def backend_slot(backend: Backend, model: str):
    if observer := _observer.get():
        observer(backend.request_model or model)
    if backend.is_local:
        return local_model_slot()
    if not backend.serial_only:
        return nullcontext()
    origin = urlsplit(backend.endpoint).netloc.lower()
    key = origin, backend.request_model or model
    with _serial_slots_guard:
        return _serial_slots.setdefault(key, _Slot())
