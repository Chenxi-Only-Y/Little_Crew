"""Static files for the browser and desktop workbench."""

from pathlib import Path
from urllib.parse import unquote


_STATIC_TYPES: dict[str, str] = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".ico": "image/x-icon",
    ".woff": "font/woff",
    ".woff2": "font/woff2",
    ".ttf": "font/ttf",
    ".otf": "font/otf",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".txt": "text/plain; charset=utf-8",
    ".map": "application/json; charset=utf-8",
}



def content_type_for(path: str) -> str:
    suffix = Path(unquote(path)).suffix.lower()
    if path.startswith("/v1/workflow-media/"):
        from little_crew.runtime.node_workflow_media import MEDIA_TYPES

        return MEDIA_TYPES.get(suffix, "application/octet-stream")
    return _STATIC_TYPES.get(suffix or ".html", "application/octet-stream")


def read_frontend_file(root: Path, parts: list[str]) -> tuple[int, bytes | dict]:
    """Resolve an asset or an extensionless SPA route within the built directory."""
    try:
        relative = Path(*(unquote(part) for part in parts))
        target = (root / relative).resolve()
        if not target.is_relative_to(root):
            return 403, {"error": "越界：静态路径不在前端目录内"}
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            if relative.suffix:
                return 404, {"error": f"没有这个静态文件：{'/'.join(parts)}"}
            target = root / "index.html"
        target = target.resolve()
        if not target.is_relative_to(root):
            return 403, {"error": "越界：静态路径不在前端目录内"}
        if not target.is_file():
            return 404, {"error": "前端目录里没有 index.html（先 npm run build）"}
        return 200, target.read_bytes()
    except (OSError, RuntimeError, ValueError):
        return 404, {"error": "无法读取请求的前端文件"}
