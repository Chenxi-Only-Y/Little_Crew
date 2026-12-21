"""Opt-in, pinned data-only ComfyUI workflow. Never extract or execute ZIP contents."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
import json
import os
from pathlib import Path
import re
import sys
import tempfile
from threading import RLock
from zipfile import ZipFile, ZipInfo

from little_crew.config import env_path, local_service_setting, repo_root

NAME = "LittleCrew-ComfyUI.zip"
KEY = "COMFYUI_ENDPOINT"
CHOICE = "comfyui:sdxl-base"
MODEL = "sdxl-base"
PROTOCOL = "comfyui-image-v1"
_LOCK = RLock()
_active = 0


def package(template: Path) -> bytes:
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        item = ZipInfo("workflow.json")
        item.create_system = 0
        archive.writestr(item, json.dumps(json.loads(template.read_text("utf8")), sort_keys=True).encode())
    return data.getvalue()


def _pin():
    try:
        if getattr(sys, "frozen", False):
            value = (repo_root() / "comfy-plugin.sha256").read_text("ascii").strip()
            return value if re.fullmatch("[a-f0-9]{64}", value) else None
        return sha256(package(repo_root() / "tools/desktop/comfy-workflow.json")).hexdigest()
    except (ValueError, OSError):
        return None


def _home():
    return env_path().parent / "extensions" / "comfyui"


def status():
    with _LOCK:
        pin = _pin()
        installed = active = False
        try:
            path = _home() / NAME
            installed = bool(pin and path.stat().st_size <= 20_000 and sha256(path.read_bytes()).hexdigest() == pin)
            active = installed and (_home() / "enabled").read_text("ascii") == pin
        except (OSError, UnicodeError):
            pass
        return dict(enabled=active, installed=installed, available=bool(pin), packageSha256=pin,
                    busy=bool(_active), source=not getattr(sys, "frozen", False))


def enabled():
    return (_home() / "enabled").is_file() and status()["enabled"]


def _write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    try:
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)


def configure(body):
    with _LOCK:
        if _active:
            raise ValueError("ComfyUI 正在处理小剧组任务，请稍后操作。")
        marker = _home() / "enabled"
        if body in ({"action": "disable"}, {"action": "uninstall"}):
            marker.unlink(missing_ok=True)
            if body["action"] == "uninstall":
                (_home() / NAME).unlink(missing_ok=True)
        elif body.get("action") == "enable" and set(body) <= {"action", "package"}:
            pin = _pin()
            if not pin:
                raise ValueError("请更新小剧组，缺少 ComfyUI 插件校验信息。")
            if "package" in body:
                encoded = body["package"]
                if not isinstance(encoded, str) or len(encoded) > 28000:
                    raise ValueError("ComfyUI 插件文件无效。")
                try:
                    data = base64.b64decode(encoded, validate=True)
                except ValueError:
                    raise ValueError("ComfyUI 插件编码无效。") from None
                if sha256(data).hexdigest() != pin:
                    raise ValueError("请安装当前版本配套的 " + NAME)
                _write(_home() / NAME, data)
            if not status()["installed"]:
                raise ValueError("请先安装 " + NAME)
            _write(marker, pin.encode("ascii"))
        else:
            raise ValueError("无效的 ComfyUI 插件操作。")
        return status()


def selected(choice):
    return isinstance(choice, str) and choice.startswith("comfyui:")


def probe_key(choice, mode="text"):
    if mode != "text":
        return choice + "/" + mode
    return KEY if choice == CHOICE else choice


def choices():
    from little_crew.runtime import comfy_profiles, comfy_workflows
    if not enabled():
        return []
    from collections import Counter
    with workflow() as template:
        default = comfy_workflows.resolve(CHOICE, template)[2]
    catalog = comfy_workflows.catalog()
    def limits(item):
        return {k: item[k] for k in ("model", "width", "height", "inputModes", "maxImages",
                                     "layoutReferences", "experimental")}
    counts = Counter(w["name"].casefold() for w in catalog)
    imported = []
    for w in catalog:
        title = w["name"]
        if counts[title.casefold()] > 1 or title.casefold() in ("sdxl base 1.0", "comfyui · sdxl base 1.0"):
            title += " · " + w["id"][-8:]
        imported.append(dict(id=w["id"], title=title, provider="ComfyUI", menuTitle=title,
                             roles=["first_frame_designer"], configured=True, sceneReferenceEdits=False,
                             **limits(w), **comfy_profiles.measurements(w)))
    return [dict(id=CHOICE, title="ComfyUI · SDXL Base 1.0", provider="ComfyUI", menuTitle="SDXL Base 1.0",
                  roles=["first_frame_designer"], configured=True, sceneReferenceEdits=False,
                  **limits(default)), *imported]


def endpoint():
    from urllib.parse import urlsplit
    address = local_service_setting(KEY, "http://127.0.0.1:8188")[2]
    url = urlsplit(address)
    if (url.scheme not in {"http", "https"} or url.hostname not in {"localhost", "127.0.0.1", "::1"}
            or url.username is not None or url.port == 0 or url.path not in ("", "/") or url.query or url.fragment):
        raise ValueError("ComfyUI 本地插件只接受本机地址。已保留原有外部连接。")
    return address.rstrip("/")


@contextmanager
def workflow():
    global _active
    with _LOCK:
        state = status()
        if not state["enabled"]:
            raise ValueError("请先在设置中安装并启用 ComfyUI 插件。")
        data = (_home() / NAME).read_bytes()
        if sha256(data).hexdigest() != state["packageSha256"]:
            raise ValueError("ComfyUI 插件已变化，请重新安装。")
        with ZipFile(BytesIO(data)) as archive:
            graph = json.loads(archive.read("workflow.json"))
        _active += 1
    try:
        yield graph
    finally:
        with _LOCK:
            _active -= 1
