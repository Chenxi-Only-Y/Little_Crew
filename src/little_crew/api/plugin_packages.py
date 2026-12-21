"""Discover only matching optional ZIPs shipped beside this desktop release."""
from __future__ import annotations

import base64
import hashlib
import sys
from pathlib import Path

_PACKAGES = {"comfy": ("LittleCrew-ComfyUI.zip", 20_000, "enable"),
             "blender": ("LittleCrew-Blender.zip", 2_000_000, "enable"),
             "openfilm": ("LittleCrew-OpenFilm.zip", 350_000, "plugin_enable")}


def _local_zip(kind: str, pin: str | None) -> bytes | None:
    if not getattr(sys, "frozen", False) or not pin:
        return None
    name, limit, _ = _PACKAGES[kind]
    folder = Path(sys.executable).resolve().parent
    for directory in (folder, folder.parent):
        file = directory / name
        try:
            if file.is_symlink() or not file.is_file() or file.stat().st_size > limit:
                continue
            with file.open("rb") as handle:
                data = handle.read(limit + 1)
            if 0 < len(data) <= limit and hashlib.sha256(data).hexdigest() == pin:
                return data
        except OSError:
            continue
    return None


def plugin_status(kind: str, state: dict) -> dict:
    if not state["installed"] and _local_zip(kind, state.get("packageSha256")):
        return {**state, "localPackage": True}
    return state


def plugin_request(kind: str, body: dict, status) -> dict:
    if "useLocalPackage" not in body:
        return body
    name, _, action = _PACKAGES[kind]
    if body != {"action": action, "useLocalPackage": True} or body["useLocalPackage"] is not True:
        raise ValueError("请选择一个有效的插件安装操作。")
    data = _local_zip(kind, status().get("packageSha256"))
    if not data:
        raise ValueError(f"未找到匹配的 {name}，请重新检测或手动选择插件包。")
    # The installer also validates the hash before writing to the extension store.
    return {"action": action, "package": base64.b64encode(data).decode("ascii")}
