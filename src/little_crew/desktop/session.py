"""Choose desktop state and run or attach to the local workbench service."""

from __future__ import annotations

import errno
import json
import os
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException
from pathlib import Path

from little_crew.api.server import WorkbenchHTTPServer, serve, workbench_identity
from little_crew.config import repo_root
from little_crew.runtime.run_registry import RunState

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


def _same_workbench(port: int) -> bool:
    try:
        status, data = read_local(port, "/healthz")
        health = json.loads(data)
        if (status != 200 or not isinstance(health, dict) or health.get("ok") is not True
                or health.get("workbenchIdentity") != workbench_identity()):
            return False
        status, html = read_local(port, "/")
        return status == 200 and b'type="module"' in html
    except (OSError, HTTPException, ValueError):
        return False


@contextmanager
def open_service(paths: DesktopPaths):
    try:
        server = serve(host=LOOPBACK, port=paths.port, web_root=paths.web)
    except OSError as exc:
        if not paths.port or exc.errno not in {errno.EADDRINUSE, errno.EACCES, 10013, 10048}:
            raise
        if not _same_workbench(paths.port):
            raise ValueError(f"端口 {paths.port} 未运行这个工作目录的工作台，请关闭占用程序或指定其他端口。") from exc
        yield DesktopService(paths.port)
        return
    try:
        yield DesktopService(server.server_port, server)
    finally:
        try:
            server.shutdown()
        finally:
            server.server_close()
