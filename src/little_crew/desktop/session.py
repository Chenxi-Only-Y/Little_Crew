"""Choose desktop state and run or attach to the local workbench service."""

from __future__ import annotations

import errno
import json
import os
import re
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from little_crew.api.server import WorkbenchHTTPServer, serve, workbench_identity
from little_crew.config import repo_root
from little_crew.runtime.run_registry import RunState
from little_crew.version import VERSION, desktop_build_id

LOOPBACK = "127.0.0.1"


@dataclass(frozen=True)
class DesktopPaths:
    data: Path
    web: Path
    port: int


def resolve_paths(workspace: Path | None, port: int | None, web_root: Path | None = None) -> DesktopPaths:
    resources = repo_root()
    frozen = getattr(sys, "frozen", False)
    if frozen:
        candidate = repo_root(Path(sys.executable))
        source = candidate if (candidate / "src" / "little_crew").is_dir() else None
    else:
        source = resources
    web = (web_root or resources / "workbench").expanduser().resolve()
    local_data = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    data = (workspace or source or local_data / "Little Crew").expanduser().resolve()
    source_workspace = (data / "src" / "little_crew").is_dir()
    chosen_port = port if port is not None else (8792 if source_workspace else 8793)
    return DesktopPaths(data, web, chosen_port)


def configure(paths: DesktopPaths) -> None:
    if not (paths.web / "index.html").is_file():
        raise ValueError("找不到工作台资源，请构建前端并用 --web-root 指定构建目录。")
    paths.data.mkdir(parents=True, exist_ok=True)
    os.chdir(paths.data)
    os.environ.setdefault("LITTLE_CREW_CONFIG_DIR", str(paths.data / "config"))
    if not (paths.data / "src" / "little_crew").is_dir():
        os.environ.setdefault("LC_SECRETS_FILE", str(paths.data / "secrets.env"))


@dataclass(frozen=True)
class DesktopService:
    port: int
    server: WorkbenchHTTPServer | None = None

    @property
    def origin(self) -> str:
        return f"http://{LOOPBACK}:{self.port}"

    def is_busy(self) -> bool:
        if self.server is None:
            return False
        api = self.server.api
        return any(run.state in {RunState.PENDING, RunState.RUNNING} for run in api.runs.all()) or api.director_sessions.has_active_work()


def read_local(port: int, path: str, *, limit: int = 65536) -> tuple[int, bytes]:
    connection = HTTPConnection(LOOPBACK, port, timeout=3)
    headers = {"Host": f"{LOOPBACK}:{port}"}
    token = str(os.environ.get("LITTLE_CREW_API_TOKEN") or "").strip()
    if token and path != "/healthz":
        headers["Authorization"] = f"Bearer {token}"
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        data = response.read(limit + 1)
        if len(data) > limit:
            raise ValueError("本机服务返回的数据超出预期。")
        return response.status, data
    finally:
        connection.close()


def _same_workbench(port: int, web: Path | None = None) -> bool:
    try:
        status, data = read_local(port, "/healthz")
        health = json.loads(data)
        if (status != 200 or not isinstance(health, dict) or health.get("ok") is not True
                or health.get("version") != VERSION or health.get("desktopBuild", "") != desktop_build_id()
                or health.get("workbenchIdentity") != workbench_identity()):
            return False
        status, html = read_local(port, "/")
        # Vite embeds the fingerprinted JS and CSS entry points in index.html.
        return (status == 200 and b'type="module"' in html
                and (web is None or html == (web / "index.html").read_bytes()))
    except (OSError, HTTPException, ValueError):
        return False


def verify_desktop(port: int, web: Path) -> None:
    """Exercise the actual entry points, including the server's static file routing."""
    if not _same_workbench(port, web):
        raise ValueError("本机服务版本或工作台资源不匹配。")
    for endpoint in ("/v1/jianying", "/v1/openfilm"):
        status, payload = read_local(port, endpoint)
        plugin = json.loads(payload) if status == 200 else {}
        if not isinstance(plugin, dict) or not all(type(plugin.get(k)) is bool for k in ("enabled", "installed", "available")):
            raise ValueError(f"剪辑插件状态接口异常 {endpoint}")
    html = (web / "index.html").read_text(encoding="utf-8")
    entries = re.findall(r'\b(?:src|href)="(/assets/[a-zA-Z0-9._-]+\.(?:js|css))"', html)
    if not {".js", ".css"} <= {Path(name).suffix for name in entries}:
        raise ValueError("工作台缺少脚本或样式入口。")
    for name in entries:
        entry = web / name[1:]
        if not entry.is_file() or not 0 < entry.stat().st_size <= 32 * 1024 * 1024:
            raise ValueError(f"工作台资源缺失或大小异常 {name}")
        status, data = read_local(port, name, limit=entry.stat().st_size)
        if status != 200 or data != entry.read_bytes():
            raise ValueError(f"工作台资源加载失败 {name}")


@contextmanager
def open_service(paths: DesktopPaths):
    try:
        server = serve(host=LOOPBACK, port=paths.port, web_root=paths.web)
    except OSError as exc:
        if not paths.port or exc.errno not in {errno.EADDRINUSE, errno.EACCES, 10013, 10048}:
            raise
        if not _same_workbench(paths.port, paths.web):
            raise ValueError(f"端口 {paths.port} 被占用，工作目录、应用构建或前端版本不匹配。请先关闭旧版工作台或指定其他端口。") from exc
        yield DesktopService(paths.port)
        return
    try:
        yield DesktopService(server.server_port, server)
    finally:
        try:
            server.shutdown()
        finally:
            server.server_close()
