"""Opt-in OpenFilm integration. Only the matching desktop extension may run."""
from __future__ import annotations

import base64
from contextlib import contextmanager
import hashlib
from importlib import import_module
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import threading

from little_crew.config import env_path, repo_root

_LOCK = threading.RLock()
_active = 0
_NAME = "LittleCrew-OpenFilm.zip"
_DISABLED = "OpenFilm 插件未启用。请先安装 OpenFilm，并在设置 · 外置服务中启用剪辑插件。"


def _desktop_candidates():
    # OpenFilm's Windows installer registers a URL handler, including custom drives.
    if os.name != "nt":
        return
    import winreg
    try:
        handler = winreg.QueryValue(winreg.HKEY_CLASSES_ROOT, r"openfilm\shell\open\command")
        match = re.match(r'^"([^"]+)"', handler)
        if match:
            yield Path(match[1])
    except OSError:
        pass
    for name, subdir in (("LOCALAPPDATA", "Programs/OpenFilm"), ("ProgramFiles", "OpenFilm")):
        if root := os.environ.get(name):
            yield Path(root) / subdir / "OpenFilm.exe"
    yield Path(r"D:\OpenFilm\OpenFilm.exe")


def _desktop() -> Path | None:
    for exe in _desktop_candidates():
        if (exe.is_absolute() and not exe.drive.startswith("\\\\") and exe.name.lower() == "openfilm.exe"
                and exe.is_file() and (exe.parent / "resources/app.asar").is_file()):
            return exe
    return None


def command() -> list[str]:
    from little_crew.config import executable_on_path
    node = executable_on_path("node")
    if not node:
        return []
    local = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "Little Crew" / "tools"
    candidates = [local / "openfilm-0.5.5/node_modules/openfilm"]
    if binary := executable_on_path("openfilm"):
        base = Path(binary).parent
        candidates.extend([base / "node_modules/openfilm", base.parent / "lib/node_modules/openfilm"])
    for module in candidates:
        cli = module / "bin/openfilm.mjs"
        if cli.is_file() and (module / "package.json").is_file():
            return [node, str(cli.resolve())]
    return []


def _home():
    return env_path().parent / "extensions" / "openfilm"


def _pin():
    if not getattr(sys, "frozen", False):
        return "source"
    try:
        value = (repo_root() / "openfilm-plugin.sha256").read_text(encoding="ascii").strip()
    except (OSError, UnicodeError):
        return None
    return value if re.fullmatch("[0-9a-f]{64}", value) else None


def _package(pin):
    return _home() / pin / _NAME


def _installed(pin):
    if pin == "source":
        return True
    if not pin:
        return False
    try:
        path = _package(pin)
        return path.stat().st_size <= 350_000 and hashlib.sha256(path.read_bytes()).hexdigest() == pin
    except OSError:
        return False


def _identity():
    exe = _desktop()
    if exe:
        return "desktop", [str(exe.resolve())]
    cli = command()
    return ("cli", cli) if cli else (None, [])


def _binding(pin, mode, paths):
    return json.dumps([pin, mode, paths])


def status():
    with _LOCK:
        mode, paths = _identity()
        pin = _pin()
        installed = _installed(pin)
        marker = _home() / "enabled"
        try:
            active = bool(mode and installed and marker.read_text(encoding="utf8") == _binding(pin, mode, paths))
        except (OSError, UnicodeError):
            active = False
        return dict(enabled=active, installed=installed, available=bool(mode), mode=mode,
                    configured=marker.is_file(), source=pin == "source",
                    packageSha256=pin if pin != "source" else None)


def enabled():
    return (_home() / "enabled").is_file() and status()["enabled"]


def require_enabled():
    if not enabled():
        raise ValueError(_DISABLED)


def is_editing_action(action):
    op = action.get("op")
    return (op == "ensure-master" or (isinstance(action.get("patch"), dict) and "timelineEdit" in action["patch"]) or (op == "add" and action.get("artifact") == "episode.master")
            or (op == "plan" and isinstance(action.get("products"), list) and "episode.master" in action["products"]))


def require_action(action):
    if is_editing_action(action):
        require_enabled()


def editor_enabled():
    if not (_home() / "enabled").is_file():
        return False
    state = status()
    return state["enabled"] and state["mode"] == "desktop"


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
        marker = _home() / "enabled"
        if _active:
            raise ValueError("OpenFilm 正在处理请求，请先停止任务或等待请求完成。")
        if body == {"action": "plugin_disable"}:
            marker.unlink(missing_ok=True)
            studio = sys.modules.get("little_crew.runtime.openfilm_studio")
            if studio:
                studio.close()
            gateway = sys.modules.get("little_crew.runtime.film_gateway")
            if gateway:
                gateway.manage({"action": "gateway_close"})
            return status()
        if body.get("action") != "plugin_enable" or set(body) - {"action", "package"}:
            raise ValueError("无效的 OpenFilm 插件操作")
        mode, paths = _identity()
        if not mode:
            raise ValueError("未检测到本机 OpenFilm，请先安装。")
        pin = _pin()
        if not pin:
            raise ValueError("桌面版缺少 OpenFilm 插件校验信息，请更新小剧组。")
        if "package" in body:
            encoded = body["package"]
            if not isinstance(encoded, str) or len(encoded) > 470_000:
                raise ValueError("OpenFilm 插件文件无效")
            try:
                data = base64.b64decode(encoded, validate=True)
            except ValueError:
                raise ValueError("OpenFilm 插件文件无效") from None
            if hashlib.sha256(data).hexdigest() != pin:
                raise ValueError("插件包与桌面版本不匹配，请选择配套的 LittleCrew-OpenFilm.zip。")
            _write(_package(pin), data)
        if not _installed(pin):
            raise ValueError("请选择配套的 LittleCrew-OpenFilm.zip。")
        _write(marker, _binding(pin, mode, paths).encode("utf8"))
        return status()


@contextmanager
def integration():
    """Block configuration changes during requests, but allow parallel status/cancellation."""
    global _active
    with _LOCK:
        state = status()
        if not state["enabled"]:
            raise ValueError(_DISABLED)
        if not state["source"]:
            # Restrict the verified archive to the runtime namespace, never sys.path.
            from little_crew import runtime
            package = str(_package(_pin()))
            if package not in runtime.__path__:
                runtime.__path__.append(package)
        backend = import_module("little_crew.runtime.openfilm")
        _active += 1
    try:
        yield backend
    finally:
        with _LOCK:
            _active -= 1
