"""Process-wide limits for shared model backends."""

from contextlib import nullcontext
from threading import Lock
from urllib.parse import urlsplit

from little_crew.models.spec import Backend

_local_slot = Lock()
_serial_slots: dict[tuple[str, str], Lock] = {}
_serial_slots_guard = Lock()


def local_model_slot():
    return _local_slot


def backend_slot(backend: Backend, model: str):
    if backend.is_local:
        return local_model_slot()
    if not backend.serial_only:
        return nullcontext()
    origin = urlsplit(backend.endpoint).netloc.lower()
    key = origin, backend.request_model or model
    with _serial_slots_guard:
        return _serial_slots.setdefault(key, Lock())
