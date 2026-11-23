"""HTTP transport for a Blender-backed white-model renderer."""

from __future__ import annotations

import base64
import json
import re
import shutil
import tempfile
import threading
import urllib.request
from pathlib import Path
from typing import Any, Mapping

from little_crew.config import env_value

HEALTH_PATH = "/v1/previs/health"
RENDER_PATH = "/v1/previs/render"
RENDER_HEADER = "X-Little-Crew-Previs"
_RESPONSE_LIMIT = 96 * 1024 * 1024
_FILES = {"mp4": "previs.mp4", "first": "previs_first.png", "control": "previs_control.png"}
_RENDER_LOCK = threading.Lock()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def render_remote(endpoint: str, layout: Mapping[str, Any], out_dir: Path, *,
                  resolution: tuple[int, int], fps: int, with_control: bool) -> dict[str, Any]:
    headers = {"Content-Type": "application/json", RENDER_HEADER: "1"}
    if token := env_value("BLENDER_API_KEY"):
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(
        endpoint + RENDER_PATH,
        data=json.dumps({"layout": layout, "resolution": resolution, "fps": fps,
                         "withControl": with_control}, ensure_ascii=False).encode(),
        headers=headers,
    )
    try:
        opener = urllib.request.build_opener(_NoRedirect())
        with opener.open(request, timeout=1800) as response:
            raw = response.read(_RESPONSE_LIMIT + 1)
        if len(raw) > _RESPONSE_LIMIT:
            raise ValueError("白模服务返回的产物超过大小限制")
        reply = json.loads(raw)
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            reason = reply.get("reason") if isinstance(reply, dict) else ""
            raise ValueError(str(reason or "白模服务未完成渲染"))
        media = reply.get("media")
        if not isinstance(media, dict) or not all(isinstance(media.get(key), str) for key in ("mp4", "first")):
            raise ValueError("白模服务须返回视频和首帧")
        files = {}
        for key, filename in _FILES.items():
            if key not in media:
                continue
            content = base64.b64decode(media[key], validate=True)
            valid = content[4:8] == b"ftyp" if key == "mp4" else content.startswith(b"\x89PNG\r\n\x1a\n")
            if not valid:
                raise ValueError(f"白模服务返回的 {filename} 格式无效")
            files[key] = (filename, content)
        outputs = {}
        with tempfile.TemporaryDirectory(dir=out_dir) as directory:
            for key, (filename, content) in files.items():
                temporary = Path(directory) / filename
                temporary.write_bytes(content)
                final = out_dir / filename
                temporary.replace(final)
                outputs[key] = str(final)
        warnings = reply.get("warnings")
        return {"ok": True, "reason": "", "warnings": [str(item) for item in warnings] if isinstance(warnings, list) else [],
                "frames": reply.get("frames", 0), **outputs}
    except (OSError, ValueError, TypeError) as error:
        return {"ok": False, "reason": f"Blender HTTP 调用失败：{error}"[:300], "warnings": []}


def blender_ready(executable: str) -> bool:
    return bool(executable and (Path(executable).is_file() or shutil.which(executable)))


def render_request(body: Mapping[str, Any], *, executable: str) -> dict[str, Any]:
    """Run the local adapter with caller-independent paths and a fixed Blender script."""
    from little_crew.runtime.previs import render_layout

    layout, size, fps = body.get("layout"), body.get("resolution"), body.get("fps")
    if (not isinstance(layout, dict) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", str(layout.get("shotId") or ""))
            or not isinstance(layout.get("shot"), dict) or not isinstance(layout.get("subjects"), list)
            or not all(isinstance(item, dict) for item in layout["subjects"])
            or not isinstance(size, list) or len(size) != 2
            or not all(type(value) is int and 64 <= value <= 4096 for value in size)
            or type(fps) is not int or not 1 <= fps <= 60):
        raise ValueError("白模布局、尺寸或帧率无效。")
    duration = layout["shot"].get("duration_sec") or 3
    if type(duration) not in (int, float) or not 0.1 <= duration <= 30:
        raise ValueError("白模时长须在 0.1–30 秒之间。")
    with _RENDER_LOCK, tempfile.TemporaryDirectory(prefix="little-crew-previs-") as directory:
        result = render_layout(layout, blender=executable, out_root=directory,
                               resolution=(size[0], size[1]), fps=fps, with_control=body.get("withControl") is True)
        reply = {key: result[key] for key in ("ok", "reason", "warnings", "frames") if key in result}
        if result.get("ok"):
            outputs = {key: Path(result[key]) for key in _FILES if result.get(key)}
            if sum(path.stat().st_size for path in outputs.values()) > _RESPONSE_LIMIT * 2 // 3:
                return {"ok": False, "reason": "白模产物超过 HTTP 返回大小限制。"}
            reply["media"] = {key: base64.b64encode(path.read_bytes()).decode("ascii") for key, path in outputs.items()}
        return reply
