"""HTTP 服务实现（标准库 `http.server`，零第三方依赖）。

核心设计：**长任务异步 + 进度可订阅**
------------------------------------
```
POST /v1/episode            -> 立刻返回 {runId}，后台线程开跑
GET  /v1/runs/{id}          -> 轮询状态（给简单客户端）
GET  /v1/runs/{id}/events   -> SSE 流（给要实时进度的客户端）
```

**为什么不做成同步**：跑一集是分钟级的。同步接口的三种结局都很糟：
  · 客户端等超时 -> 重试 -> **同一个作业被提交两次，烧两份 GPU**
  · 客户端等到了，但服务端中途崩了 -> 客户端无法区分"还在跑"与"挂了"
  · 网关有超时上限 -> 长任务必然失败

异步 + 可查询解决了这三条，且**复用平台已有的检查点机制**
（作业状态落盘，服务重启后仍可对账）。
"""

from __future__ import annotations

import os
import re
import ssl
import threading
import uuid
from pathlib import Path
from typing import Any
from typing import Mapping
from little_crew.api.web_frontend import content_type_for
from little_crew.api.web_frontend import read_frontend_file
from little_crew.runtime.run_registry import Run
from little_crew.runtime.run_registry import RunRegistry
from little_crew.runtime.run_registry import RunState
from little_crew.runtime.run_registry import WorkdirBusy
from little_crew.api.api_paths import (
    _EPISODE_ID,
    _SCRIPT_ARTIFACT_EXTS,
    _SENSITIVE_DIR_NAMES,
    _apply_episode_params,
    _episode_media,
    _is_sensitive_script_path,
    episode_series_dir,
    out_root,
    resolve_out,
    resolve_series_dir,
    run_state_dir,
    safe_out,
    workbench_identity,
)
from little_crew.api.api_handlers import (
    _CompileFailed,
    _Handlers,
    _real_compile,
)
from little_crew.api.http_transport import (
    RequestBodyError,
    WorkbenchHTTPServer,
    _Handler,
)
from little_crew.api import (
    workspace_routes,
    engine_routes,
    director_routes,
    media_routes,
    episode_routes,
    run_routes,
)

__all__ = ["RunState", "RunRegistry", "ApiServer", "serve"]



# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------

class ApiServer:
    """把 `RunRegistry` 与 `_Handlers` 组装成 HTTP 服务。"""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 8787,
                 web_root: Any = None) -> None:
        self.host = host
        self.port = port
        self.web_root = Path(web_root).expanduser().resolve() if web_root else None
        self.workbench_id = (workbench_identity() if self.web_root is not None
                             and host in {"127.0.0.1", "::1", "localhost"} else None)
        _rd = run_state_dir()
        self.runs = RunRegistry(_rd)
        self.handlers = _Handlers()
        #: `/v1/compile` 的实际编译实现。**可替换** ——
        #:
        #: 为什么留这个缝：HTTP 契约测试（"编译失败是 400 还是 500"）
        #: **不该依赖 ComfyUI 是否在跑**。否则别人 clone 下来跑测试必失败，
        #: 而那与契约对不对毫无关系。
        self._compile_impl: Any = _real_compile
        # A/B 双运行组（2026-11-24）：内存态。运行本身在 runs.sqlite3 里，
        # 重启后"哪两版是一组"会丢 —— 对比页拿不到组时提示重新发起即可。
        self.compares: dict[str, dict[str, Any]] = {}
        self._compare_lock = threading.RLock()
        from little_crew.api.local_services import local_host
        from little_crew.runtime.engine_workflow_service import EngineWorkflowService

        self.engine_workflows = EngineWorkflowService(self.runs, out_root=out_root, resolve_out=resolve_out,
                                                      series_dir=episode_series_dir,
                                                      render_image=lambda body, **options: self._workflow_image(body, **options),
                                                      is_local_host=local_host)
        from little_crew.runtime.task_center import TaskCenter
        self.tasks = TaskCenter(self.runs, self.engine_workflows)
        self._engine_controls = self.engine_workflows.controls
        from little_crew.runtime.director_harness import DirectorHarness
        from little_crew.runtime.director_session import DirectorSessions

        from little_crew.api.settings import director_service_ready
        def director_media_root():
            return resolve_out(out_root() / "_workflow_media")

        self.director = DirectorHarness(Path(_rd) / "director-confirmations.jsonl", self.runs,
                                        episode_series_dir, self.route, self._engine_controls,
                                        probe_service=director_service_ready, media_root=director_media_root,
                                        quality_cache=lambda: resolve_out(out_root() / "_engine_cache"))
        self.director_sessions = DirectorSessions(Path(_rd), self.director, episode_series_dir, self.runs,
                                                  media_root=director_media_root)
        self.runs.on_node_settled(self.director_sessions.crew.node_settled)
        self.runs.on_finished(self.director_sessions.run_finished)
        self._backup_lock = threading.Lock()
        self._backup_downloads = {}
        self._storage_lock = threading.Lock()
        self._active_posts = 0
        self._storage_busy = False
        self.director_sessions.recover_goals()

    def workspace_archive(self, body: Mapping[str, Any]) -> tuple[int, dict]:
        from tempfile import TemporaryDirectory
        from little_crew.runtime.workspace_backup import write_archive

        if not self._backup_lock.acquire(blocking=False):
            return 409, {"error": "已有工作台备份正在准备"}
        folder = None
        try:
            active = lambda: any(run.state in (RunState.PENDING, RunState.RUNNING) for run in self.runs.all()) or self.director_sessions.has_active_work()
            if active():
                return 409, {"error": "请等待制作任务结束后再备份工作台"}
            for temporary, _ in self._backup_downloads.values():
                temporary.cleanup()
            self._backup_downloads.clear()
            root = out_root()
            root.mkdir(parents=True, exist_ok=True)
            initial_runs = [(run.run_id, run.state, run.finished_at) for run in self.runs.all()]
            folder = TemporaryDirectory(prefix=".workspace-backup-", dir=root)
            archive = Path(folder.name) / "workspace.zip"
            write_archive(archive, body, outputs=root, state=run_state_dir(),
                          series=Path(os.environ.get("LITTLE_CREW_SERIES_ROOT") or root))
            if active() or initial_runs != [(run.run_id, run.state, run.finished_at) for run in self.runs.all()]:
                return 409, {"error": "备份期间有制作任务变动，请待任务结束后重试"}
            token = uuid.uuid4().hex
            self._backup_downloads[token] = (folder, archive)
            folder = None
            return 201, {"download": f"/v1/settings/workspace-archive/{token}"}
        finally:
            if folder is not None:
                folder.cleanup()
            self._backup_lock.release()

    def take_workspace_archive(self, token: str):
        with self._backup_lock:
            return self._backup_downloads.pop(token, None)

    def storage_cleanup(self, body: Mapping[str, Any]) -> tuple[int, dict]:
        import sqlite3

        from little_crew.runtime import storage_cleanup

        if not self._backup_lock.acquire(blocking=False):
            return 409, {"error": "备份或清理正在运行，请稍后重试"}
        try:
            with self._storage_lock:
                runs = self.runs.all()
                if (self._active_posts or self.director_sessions.has_active_work()
                        or any(run.state in (RunState.PENDING, RunState.RUNNING) for run in runs)):
                    return 409, {"error": "请等制作、导入或保存结束后再清理"}
                self._storage_busy = True
            root = out_root()
            series = Path(os.environ.get("LITTLE_CREW_SERIES_ROOT") or root).resolve()
            roots = tuple(dict.fromkeys((root, series / "frontend-series", run_state_dir().resolve())))
            restored = Path.cwd() / "workspace.json"
            action = body.get("action")
            workspace = body.get("workspace")
            if action == "list":
                return 200, {"batches": storage_cleanup.batches(root)}
            if action == "restore":
                restored_items = storage_cleanup.finish_batch(root, body.get("batch"), restore=True)
                return 200, {**restored_items, "batches": storage_cleanup.batches(root)}
            if not isinstance(workspace, dict):
                raise ValueError("需要当前工作台的画布清单")
            journal = self.director_sessions.journal
            if action == "purge":
                if body.get("confirmed") is not True:
                    raise ValueError("永久清理隔离文件前需要确认")
                protected = storage_cleanup.references(roots, workspace, runs, journal, restored=restored)
                removed = storage_cleanup.finish_batch(root, body.get("batch"), restore=False, protected=protected)
                return 200, {**removed, "batches": storage_cleanup.batches(root)}
            if action not in ("preview", "quarantine"):
                raise ValueError("未知的存储清理操作")
            scan = storage_cleanup.plan(root, roots, workspace, runs, journal, restored=restored)
            summary = storage_cleanup.summarize(scan["rows"])
            if action == "preview":
                return 200, {**summary, "token": scan["token"], "batches": storage_cleanup.batches(root)}
            if body.get("confirmed") is not True or body.get("token") != scan["token"] or not scan["rows"]:
                return 409, {"error": "待清理内容已变化，请重新扫描并确认"}
            batch = storage_cleanup.quarantine(root, scan["rows"])
            return 200, {**summary, "batch": batch, "batches": storage_cleanup.batches(root)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        except (OSError, sqlite3.Error):
            return 409, {"error": "工作台可能有文件正在使用或无法读取，请刷新清理状态后重试"}
        finally:
            with self._storage_lock:
                self._storage_busy = False
            self._backup_lock.release()

    def _workflow_image(self, body: dict, *, backend=None) -> Path:
        request = {**body, "render": True, "saveImage": True}
        if backend is None:
            status, response = self.route("POST", "/v1/shot", request)
        else:
            status, response = 200, self.handlers.shot(request, backend=backend, render=True)
        name = str(response.get("image") or "").removeprefix("/v1/canvas-images/")
        if status != 200 or not re.fullmatch(r"[a-f0-9]{32}\.(png|jpg|webp)", name):
            raise ValueError(response.get("error") or response.get("reason") or "本地出图失败")
        return resolve_out(out_root() / "_canvas_images" / name)

    # ---- 路由 ----

    def route(self, method: str, path: str, body: Mapping[str, Any], *,
              director_task: dict | None = None) -> tuple[int, Any]:
        """返回 `(status, payload)`。

        HTTP 鉴权和同源检查由请求处理器在分发前统一执行。
        """
        if method != "POST":
            return self._route(method, path, body, director_task=director_task)
        if path.rstrip("/") == "/v1/settings/storage-cleanup":
            return self.storage_cleanup(body)
        with self._storage_lock:
            if self._storage_busy:
                return 409, {"error": "工作台正在扫描或清理存储，请稍后重试"}
            self._active_posts += 1
        try:
            return self._route(method, path, body, director_task=director_task)
        finally:
            with self._storage_lock:
                self._active_posts -= 1

    def _route(self, method: str, path: str, body: Mapping[str, Any], *,
               director_task: dict | None = None, stream_files: bool = False) -> tuple[int, Any]:
        parts = [p for p in path.split("/") if p]

        if parts[:2] == ["v1", "tasks"]:
            return self.tasks.route(method, parts, body)

        if method == "GET" and parts == ["healthz"]:
            health = self.handlers.healthz()
            if self.workbench_id:
                health["workbenchIdentity"] = self.workbench_id
            return 200, health

        for routes in (workspace_routes, engine_routes, director_routes, media_routes, episode_routes, run_routes):
            response = routes.route(self, method, path, body, parts, director_task=director_task, stream_files=stream_files)
            if response is not None:
                return response


        # 静态前端（可选）：**只兜底非 `/v1` 的 GET**。
        # `/v1/nope` 必须继续是 404 JSON，不能被 SPA 回退吞成 index.html。
        if method == "GET" and self.web_root is not None and not (parts and parts[0] == "v1"):
            return read_frontend_file(self.web_root, parts)

        return 404, {"error": f"未知路径 {method} {path}"}

def serve(*, host: str = "127.0.0.1", port: int = 8787,
          api: ApiServer | None = None, web_root: str | Path | None = None,
          tls_cert: str | Path | None = None, tls_key: str | Path | None = None) -> WorkbenchHTTPServer:
    """起服务并返回 server 对象（**已在后台线程里 serve**）。

    调用方负责 `server.shutdown()`。
    """
    from little_crew.api.settings import _loopback

    external = host != "localhost" and not _loopback(host)
    protected = bool(str(os.environ.get("LITTLE_CREW_API_TOKEN") or "").strip())
    if external and not protected:
        raise ValueError("对外监听前必须配置 LITTLE_CREW_API_TOKEN。")
    if bool(tls_cert) != bool(tls_key):
        raise ValueError("TLS 证书与私钥必须同时提供。")
    if external and (web_root or api and api.web_root) and not tls_cert:
        raise ValueError("对外托管浏览器工作台需要 TLS 证书和私钥。")
    if api is not None and web_root is not None:
        raise ValueError("请在 ApiServer 或 serve 中配置一个前端目录。")
    class _H(_Handler):
        pass

    httpd = WorkbenchHTTPServer((host, port), _H)
    try:
        if tls_cert and tls_key:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            try:
                context.load_cert_chain(tls_cert, tls_key)
            except (OSError, ValueError) as exc:
                raise ValueError("无法加载工作台 TLS 证书或私钥。") from exc
            httpd.socket = context.wrap_socket(httpd.socket, server_side=True, do_handshake_on_connect=False)
            httpd.tls_enabled = True
            httpd.browser_auth = protected
        httpd.api = api or ApiServer(host=host, port=httpd.server_port, web_root=web_root)
        httpd.api.port = httpd.server_port
        _H.api = httpd.api
        threading.Thread(target=httpd.serve_forever, daemon=True, name="api-serve").start()
    except BaseException:
        httpd.server_close()
        raise
    return httpd
