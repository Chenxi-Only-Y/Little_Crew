"""Local, opt-in Blender extension. Never load code supplied by a project."""
from __future__ import annotations

import base64
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from functools import lru_cache
from threading import RLock
from zipfile import ZipFile
from zipimport import zipimporter

from little_crew.config import blender_executable, env_path, repo_root

_LOCK = RLock()
DISABLED = "白模预演未启用。请安装 Blender 后，在设置中启用白模插件。"


def _home() -> Path:
    return env_path().parent / "extensions" / "blender"


def _pin() -> str:
    if not getattr(sys, "frozen", False):
        return "source"
    pin = (repo_root() / "blender-plugin.sha256").read_text(encoding="ascii").strip()
    if len(pin) != 64 or any(char not in "0123456789abcdef" for char in pin):
        raise ValueError("桌面版本的白模插件校验信息无效")
    return pin


def _package() -> Path:
    return _home() / _pin() / "LittleCrew-Blender.zip"


def executable() -> str:
    configured = blender_executable()
    from little_crew.config import executable_on_path
    candidates = [configured] if configured else [executable_on_path("blender")]
    if not configured and os.name == "nt":
        folder = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Blender Foundation"
        candidates.extend(sorted(folder.glob("Blender */blender.exe"), reverse=True))
    for candidate in candidates:
        if not candidate or str(candidate).startswith(("//", "\\\\")):
            continue
        path = Path(candidate).expanduser()
        if path.is_dir():
            path /= "blender.exe" if os.name == "nt" else "blender"
        if path.name.lower() in ("blender", "blender.exe") and path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
    return ""


def _installed() -> bool:
    if _pin() == "source":
        return True
    package = _package()
    if not package.is_file() or package.stat().st_size > 2_000_000:
        return False
    return hashlib.sha256(package.read_bytes()).hexdigest() == _pin()


def enabled() -> bool:
    try:
        marker = _home() / "enabled"
        return marker.is_file() and bool(path := executable()) and marker.read_text(encoding="utf-8") == _pin() + "\n" + path and _installed()
    except (OSError, ValueError):
        return False


def require_enabled() -> str:
    if not enabled():
        raise ValueError(DISABLED)
    path = executable()
    if not path:
        raise ValueError(DISABLED)
    return path


def status() -> dict:
    pin = _pin()
    return {"enabled": enabled(), "installed": _installed(), "available": bool(executable()), "source": pin == "source",
            "packageSha256": pin if pin != "source" else None}


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmp.write(data)
    os.replace(tmp.name, path)


def configure(body: dict) -> dict:
    with _LOCK:
        marker = _home() / "enabled"
        if body == {"action": "disable"}:
            marker.unlink(missing_ok=True)
            return status()
        if body.get("action") != "enable" or set(body) - {"action", "package"}:
            raise ValueError("插件操作无效")
        path = executable()
        if not path:
            raise ValueError("未找到 Blender，请在外置服务中设置本机安装路径。")
        try:
            check = subprocess.run([path, "--version"], capture_output=True, timeout=10,
                                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("无法启动 Blender，请检查程序路径。") from None
        if check.returncode or not check.stdout.lstrip().startswith(b"Blender "):
            raise ValueError("无法验证本机 Blender 版本，请检查程序路径。")
        if "package" in body:
            encoded = body["package"]
            if not isinstance(encoded, str) or len(encoded) > 2_800_000:
                raise ValueError("白模插件文件无效")
            data = base64.b64decode(encoded, validate=True)
            if hashlib.sha256(data).hexdigest() != _pin():
                raise ValueError("插件包与桌面版本不匹配，请选择同一版本的 LittleCrew-Blender.zip。")
            _write(_package(), data)
        if not _installed():
            raise ValueError("请先选择 LittleCrew-Blender.zip 插件包")
        _write(marker, (_pin() + "\n" + path).encode("utf-8"))
        return status()


def script(name: str) -> Path:
    if name not in ("render_previs_simple.py", "live_bridge.py"):
        raise ValueError("未知的白模工具")
    if _pin() == "source":
        return repo_root() / "src/little_crew/runtime/blender" / name
    require_enabled()
    package = _package()
    with _LOCK, ZipFile(package) as archive:
        target = package.parent / name
        data = archive.read(name)
        if not target.is_file() or target.read_bytes() != data:
            _write(target, data)
        return target


@lru_cache(maxsize=3)
def _load(archive: str, name: str):
    import importlib.util
    spec = zipimporter(archive).find_spec(name)
    if not spec or not spec.loader:
        raise ValueError("白模插件不完整")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def implementation(kind: str, *, source: str | None = None):
    require_enabled()
    if kind not in {"agent", "runner", "live"}:
        raise ValueError("未知的预演模块")
    if _pin() == "source":
        from importlib import import_module
        if kind == "agent":
            return import_module("little_crew.agent.roles.previs")
        if not source:
            raise ValueError("缺少预演模块")
        return import_module(source)
    return _load(str(_package()), "lc_previs_" + kind)
