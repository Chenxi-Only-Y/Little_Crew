"""HTTP request limits, local access checks and event streams."""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import time
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from typing import Any
from urllib.parse import parse_qs
from urllib.parse import unquote
from urllib.parse import urlparse
from little_crew.api.web_frontend import content_type_for
from little_crew.runtime.run_registry import RunState
from little_crew.api.api_paths import (
    _SCRIPT_ARTIFACT_EXTS,
)
from typing import TYPE_CHECKING
if TYPE_CHECKING:
    from little_crew.api.server import ApiServer


from little_crew.runtime.node_workflow_media import MAX_AUDIO_IMPORT_BYTES, MAX_FRAME_BYTES, MAX_VIDEO_IMPORT_BYTES

_UPLOADS = {
    "/v1/workflow-frames": ("image", MAX_FRAME_BYTES),
    "/v1/workflow-videos": ("video", MAX_VIDEO_IMPORT_BYTES),
    "/v1/workflow-audio": ("audio", MAX_AUDIO_IMPORT_BYTES),
}
_UPLOAD_SLOTS = BoundedSemaphore(4)
# A request may include both the source manuscript and materialized scenes.
_CANVAS_BODY = 4 * 1024 * 1024


class RequestBodyError(ValueError):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


class _Handler(BaseHTTPRequestHandler):
    server_version = "LittleCrew/1"
    protocol_version = "HTTP/1.1"
    timeout = 15

    #: 由 `serve()` 注入
    api: ApiServer

    def log_message(self, fmt: str, *args: Any) -> None:      # noqa: A003
        # 默认实现往 stderr 写，格式与平台日志不一致。压掉，交调用方决定。
        pass

    # ---- 工具 ----

    def _read_chunks(self, limit: int, *, upload: bool = False):
        lengths = self.headers.get_all("Content-Length") or ["0"]
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,20}", lengths[0]):
            raise RequestBodyError(400, "请求长度无效。")
        remaining = int(lengths[0])
        if remaining > limit:
            raise RequestBodyError(413, f"素材不能超过 {limit // 1024**2} MB" if upload else "请求体超出允许大小。")
        deadline = time.monotonic() + (120 if upload else self.timeout)
        try:
            while remaining:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                self.connection.settimeout(left)
                chunk = self.rfile.read1(min(remaining, 65_536))
                if not chunk:
                    raise RequestBodyError(400, "请求体未发送完整。")
                yield chunk
                remaining -= len(chunk)
        except TimeoutError as e:
            raise RequestBodyError(408, "读取请求体超时。") from e
        finally:
            self.connection.settimeout(self.timeout)

    def _read_body(self, limit: int) -> dict[str, Any]:
        raw = bytearray()
        for chunk in self._read_chunks(limit):
            raw.extend(chunk)
        if not raw:
            return {}
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ValueError(f"请求体不是合法 JSON：{e}") from e
        if not isinstance(obj, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return obj

    def _receive_media(self, path: str):
        key, limit = _UPLOADS[path]
        options = self.headers.get_all("X-Little-Crew-Upload") or ["{}"]
        if len(options) != 1 or len(options[0]) > 1024:
            raise RequestBodyError(400, "素材参数无效")
        try:
            body = json.loads(options[0])
        except (ValueError, RecursionError) as exc:
            raise RequestBodyError(400, "素材参数无效") from exc
        if not isinstance(body, dict) or not (
            not body or (key in ("video", "audio") and set(body) == {"timeline"} and body["timeline"] is True)
            or (key == "video" and set(body) == {"motionReference"} and isinstance(body["motionReference"], dict))
        ):
            raise RequestBodyError(400, "素材参数无效")
        if not _UPLOAD_SLOTS.acquire(blocking=False):
            raise RequestBodyError(429, "同时导入的素材过多，请等待当前上传完成")
        try:
            with TemporaryDirectory(prefix="little-crew-upload-") as folder:
                source = Path(folder) / "upload"
                with source.open("xb") as output:
                    for chunk in self._read_chunks(limit, upload=True):
                        output.write(chunk)
                # Never accept a caller-supplied filesystem path.
                return self.api.route("POST", path, {**body, key: source})
        finally:
            _UPLOAD_SLOTS.release()

    def _send(self, status: int, payload: Any) -> None:
        if isinstance(payload, (bytes, bytearray)):
            return self._send_bytes(status, bytes(payload))
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        if status == 401 and getattr(self.server, "browser_auth", False):
            self.send_header("WWW-Authenticate", 'Basic realm="Little Crew", charset="UTF-8"')
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if self._is_settings_route(urlparse(self.path).path) or urlparse(self.path).path in ("/v1/openfilm", "/v1/jianying"):
            self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        try:
            self.end_headers()
            self.wfile.write(data)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # A canvas switch can abort the old request after it has been processed.
            self.close_connection = True

    def _send_bytes(self, status: int, data: bytes, *, source=None) -> None:
        size = os.fstat(source.fileno()).st_size if source is not None else len(data)
        start, end = 0, size - 1
        path = self._request_path()
        media_type = content_type_for(path)
        seekable = status == 200 and path.startswith("/v1/workflow-media/") and media_type == "video/mp4"
        content_range = ""
        if seekable and "If-Range" not in self.headers:
            match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", self.headers.get("Range", ""))
            if match and any(match.groups()):
                first, last = match.groups()
                start = int(first) if first else max(0, size - int(last))
                end = min(int(last), size - 1) if first and last else size - 1
                if start <= end:
                    status = 206
                    content_range = f"bytes {start}-{end}/{size}"
                else:
                    status, start, end = 416, 0, -1
                    content_range = f"bytes */{size}"

        self.send_response(status)
        if re.fullmatch(r"/v1/runs/[^/]+/artifacts/.+", path):
            suffix = Path(unquote(path)).suffix.lower()
            if suffix in _SCRIPT_ARTIFACT_EXTS:
                media_type = "application/octet-stream"
            safe_name = re.sub(r"[^\w.\-]+", "_", Path(unquote(path)).name).strip("._") or "artifact"
            self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
        self.send_header("Content-Type", media_type)
        self.send_header("X-Content-Type-Options", "nosniff")
        if seekable:
            self.send_header("Accept-Ranges", "bytes")
        if content_range:
            self.send_header("Content-Range", content_range)
        if self.api.web_root is not None and not path.startswith("/v1/"):
            # `index.html` 每次都要回源，带哈希的静态资源可以长缓存。
            self.send_header("Cache-Control", "public, max-age=31536000, immutable"
                             if path.startswith("/assets/") else "no-store")
        remaining = end - start + 1
        self.send_header("Content-Length", str(remaining))
        self.end_headers()
        if source is None:
            self.wfile.write(data[start:end + 1])
            return
        source.seek(start)
        while remaining:
            chunk = source.read(min(remaining, 128 * 1024))
            if not chunk:
                self.close_connection = True
                break
            self.wfile.write(chunk)
            remaining -= len(chunk)

    def _send_file(self, file_path: Path, download_name: str) -> None:
        suffix = file_path.suffix.lower()
        media_type = ("application/octet-stream" if suffix in _SCRIPT_ARTIFACT_EXTS
                      else content_type_for(file_path.name))
        safe_name = re.sub(r"[^\w.\-]+", "_", Path(download_name).name).strip("._") or "artifact"
        try:
            size = file_path.stat().st_size
            with file_path.open("rb") as source:
                self.send_response(200)
                self.send_header("Content-Type", media_type)
                self.send_header("Content-Disposition", f'attachment; filename="{safe_name}"')
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(size))
                self.end_headers()
                shutil.copyfileobj(source, self.wfile, length=65_536)
        except OSError as exc:
            return self._send(500, {"error": f"{type(exc).__name__}: {exc}"})

    # ---- 方法 ----

    def _authorized(self, path: str) -> bool:
        """可选 token 鉴权（2026-11-12）。

        对外监听要求 `LITTLE_CREW_API_TOKEN`，客户端通过 Bearer 请求头认证。
        回环监听可使用本机同源模式。
        `/healthz` **永远放行** —— 探活不该要凭据。
        """
        from little_crew.api.settings import _loopback

        want = str(os.environ.get("LITTLE_CREW_API_TOKEN") or "").strip()
        if path == "/healthz":
            return True
        if not want:
            return _loopback(self.server.server_address[0])
        values = self.headers.get_all("Authorization") or []
        if len(values) != 1:
            return False
        kind, separator, credentials = values[0].partition(" ")
        if not separator:
            return False
        if kind.lower() == "bearer":
            return compare_digest(credentials.strip().encode(), want.encode())
        if kind.lower() != "basic" or not getattr(self.server, "browser_auth", False):
            return False
        try:
            received = base64.b64decode(credentials, validate=True)
        except ValueError:
            return False
        return compare_digest(received, b"little-crew:" + want.encode())

    @staticmethod
    def _is_settings_route(path: str) -> bool:
        head = [part for part in path.split("/") if part][:2]
        return head in (["v1", "settings"], ["v1", "providers"])

    def _check_api_request(self, path: str, *, write: bool = False) -> bool:
        if not (path == "/v1" or path.startswith("/v1/")):
            return True
        from little_crew.api.settings import allow_api_origin, allow_settings_request
        from little_crew.runtime.previs_http import RENDER_HEADER

        namespace = path.split("/")[2] if path != "/v1" else ""
        header = {"settings": "X-Little-Crew-Settings", "providers": "X-Little-Crew-Settings",
                  "previs": RENDER_HEADER, "openfilm": "X-Little-Crew-OpenFilm", "jianying": "X-Little-Crew-Jianying",
                  "director": "X-Little-Crew-Director", "editor-polish": "X-Little-Crew-Workspace",
                  "episode-continuity": "X-Little-Crew-Workspace",
                  **({"engine-media-recheck": "X-Little-Crew-Workspace",
                      "tasks": "X-Little-Crew-Workspace",
                      "series-assets": "X-Little-Crew-Assets",
                      "story-bible": "X-Little-Crew-Workspace",
                      "script-file": "X-Little-Crew-Workspace",
                      "workspaces": "X-Little-Crew-Workspace"} if write else {})}.get(namespace)
        server, client = self.server.server_address[0], self.client_address[0]
        scheme = "https" if getattr(self.server, "tls_enabled", False) else "http"
        allowed = len(self.headers.get_all("Host") or []) == 1 and len(self.headers.get_all("Origin") or []) <= 1 and (
            allow_settings_request(server, client, self.headers, write=write, write_header=header,
                                   local_only=namespace in ("settings", "providers", "story-bible", "script-file", "workspaces", "openfilm", "jianying", "editor-polish", "episode-continuity")
                                   or namespace == "previs" and path.rstrip("/").endswith(("/plugin", "/live", "/project"))
                                   or path == "/v1/director/bridge"
                                   or namespace == "director" and path.endswith("/external-link"), scheme=scheme)
            if header else allow_api_origin(server, client, self.headers, scheme=scheme)
        )
        if not allowed:
            self.close_connection = True
            self._send(403, {"error": "此 API 拒绝当前来源。"})
            return False
        if write and len(self.headers.get_all("Content-Type") or []) == 1 and path in _UPLOADS and self.headers.get_content_type() == "application/octet-stream":
            return True
        if write and (len(self.headers.get_all("Content-Type") or []) != 1 or self.headers.get_content_type() != "application/json"):
            self.close_connection = True
            self._send(415, {"error": "写入接口需要 application/json。"})
            return False
        return True

    def _request_path(self) -> str:
        return "/" + "/".join(part for part in urlparse(self.path).path.split("/") if part)

    def do_GET(self) -> None:                                 # noqa: N802
        path = self._request_path()
        if not self._authorized(path):
            return self._send(401, {"error": "缺少或错误的 Authorization"
                                             "（需要 Bearer <LITTLE_CREW_API_TOKEN>）"})
        if not self._check_api_request(path):
            return
        if path == "/v1/settings/workspace-archive/restored":
            from little_crew.runtime.workspace_backup import LAYOUT_LIMIT
            document = Path.cwd() / "workspace.json"
            if not document.is_file() or document.is_symlink() or document.stat().st_size > LAYOUT_LIMIT:
                return self._send(404, {"error": "当前工作目录没有已恢复的画布清单"})
            try:
                return self._send(200, json.loads(document.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                return self._send(400, {"error": "已恢复的画布清单无法读取"})
        if match := re.fullmatch(r"/v1/settings/workspace-archive/([a-f0-9]{32})", path):
            archive = self.api.take_workspace_archive(match[1])
            if archive is None:
                return self._send(404, {"error": "备份链接已失效，请重新导出"})
            temporary, file = archive
            try:
                with file.open("rb") as source:
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Disposition", 'attachment; filename="Little-Crew-workspace.zip"')
                    self.send_header("Cache-Control", "no-store")
                    self.send_header("Content-Length", str(file.stat().st_size))
                    self.end_headers()
                    shutil.copyfileobj(source, self.wfile, length=1024 * 1024)
            finally:
                temporary.cleanup()
            return
        # SSE 单独处理（它是长连接，不是一问一答）
        parts = [p for p in path.split("/") if p]
        if (len(parts) == 4 and parts[:2] == ["v1", "runs"]
                and parts[3] == "events"):
            _q = urlparse(self.path).query
            _from = 0
            try:
                import urllib.parse as _up

                _from = int((_up.parse_qs(_q).get("from") or ["0"])[0])
            except Exception:                                 # noqa: BLE001
                _from = 0
            _hdr = str(self.headers.get("Last-Event-ID") or "").strip()
            if _hdr.isdigit():
                _from = max(_from, int(_hdr))
            return self._sse(parts[2], _from)
        if len(parts) >= 5 and parts[:2] == ["v1", "runs"] and parts[3] == "artifacts":
            r = self.api.runs.get(parts[2])
            if r is None:
                return self._send(404, {"error": f"未知 runId {parts[2]!r}"})
            root = str((r.result or {}).get("deliveryDir") or "")
            status, target = self.api.handlers.artifact_path(root, unquote("/".join(parts[4:])))
            if status != 200:
                return self._send(status, target)
            return self._send_file(target, parts[-1])
        request = {}
        if parts in (["v1", "runs"], ["v1", "tasks"]):
            query = parse_qs(urlparse(self.path).query, keep_blank_values=True)
            for key in ("limit", "offset", "group" if parts[1] == "tasks" else "archive"):
                if key in query:
                    values = query[key]
                    if len(values) != 1 or not re.fullmatch(r"[0-9]{1,9}", values[0]):
                        return self._send(400, {"error": "运行记录分页参数无效。"})
                    request[key] = int(values[0])
        if len(parts) == 4 and parts[:2] == ["v1", "director"] and parts[3] in ("audit", "events"):
            cursor = (parse_qs(urlparse(self.path).query).get("after") or ["0"])[0]
            if not re.fullmatch(r"\d{1,16}", cursor):
                return self._send(400, {"error": "审计游标无效。"})
            request["after"] = int(cursor)
            if parts[3] == "events":
                header = self.headers.get("Last-Event-ID") or ""
                if re.fullmatch(r"\d{1,16}", header):
                    request["after"] = max(request["after"], int(header))
                return self._director_events(parts[2], request["after"])
        try:
            if ((len(parts) == 3 and parts[:2] == ["v1", "workflow-media"]) or
                    (len(parts) == 5 and parts[:2] == ["v1", "series-assets"] and parts[4] == "project.blend")):
                status, payload = self.api._route("GET", path, request, stream_files=True)
                if status == 200:
                    with payload.open("rb") as stream:
                        try:
                            self._send_bytes(status, b"", source=stream)
                        except OSError:
                            self.close_connection = True
                    return
            else:
                status, payload = self.api.route("GET", path, request)
        except ValueError as exc:
            return self._send(400, {"error": str(exc)})
        except FileNotFoundError:
            return self._send(404, {"error": "文件已移除"})
        except Exception:
            return self._send(500, {"error": "读取失败，请检查服务日志。"})
        self._send(status, payload)

    def do_POST(self) -> None:                                # noqa: N802
        path = self._request_path()
        if not self._authorized(path):
            self.close_connection = True
            return self._send(401, {"error": "缺少或错误的 Authorization"
                                             "（需要 Bearer <LITTLE_CREW_API_TOKEN>）"})
        if not self._check_api_request(path, write=True):
            return
        try:
            if path in _UPLOADS and self.headers.get_content_type() == "application/octet-stream":
                try:
                    status, payload = self._receive_media(path)
                except RequestBodyError:
                    raise
                except Exception:
                    self.close_connection = True
                    return self._send(500, {"error": "素材导入失败，请检查磁盘空间和服务日志。"})
                return self._send(status, payload)
            limits = {"/v1/script-file/parse": 32 * 1024**2 + 4096,
                      "/v1/story-bible": _CANVAS_BODY, "/v1/workflow": 2 * 1024 * 1024, "/v1/workflow-frames": (MAX_FRAME_BYTES + 2) // 3 * 4 + 1024,
                      "/v1/workflow-videos": 33 * 1024 * 1024,
                      "/v1/workflow-audio": 22 * 1024 * 1024,
                      "/v1/reference-search": 16 * 1024, "/v1/reference-search/image": 16 * 1024,
                      "/v1/engine-plan": _CANVAS_BODY, "/v1/engine-workflow": _CANVAS_BODY, "/v1/engine-input-versions": _CANVAS_BODY,
                      "/v1/engine-generation-preview": _CANVAS_BODY, "/v1/engine-media-history": 512 * 1024,
                      "/v1/engine-media-recheck": 512 * 1024,
                      "/v1/engine-media-feedback": 512 * 1024, "/v1/engine-model-quality": 512 * 1024,
                      "/v1/engine-text-artifact": _CANVAS_BODY,
                      "/v1/director/session": _CANVAS_BODY, "/v1/director/propose": _CANVAS_BODY, "/v1/director/confirm": _CANVAS_BODY,
                      "/v1/director/model-offer": _CANVAS_BODY, "/v1/director/model-stream": _CANVAS_BODY,
                      "/v1/director/episodes/preview": 2 * 1024 * 1024, "/v1/director/bridge": 128 * 1024,
                      "/v1/series-characters": 64 * 1024,
                      "/v1/series-assets": 8 * 1024 * 1024,
                      "/v1/previs/render": 1024 * 1024, "/v1/previs/preview": 256 * 1024, "/v1/previs/scene-geometry": 128 * 1024,
                      "/v1/previs/project": 2 * 1024 * 1024, "/v1/previs/plugin": 3 * 1024 * 1024,
                      "/v1/previs/live": 512 * 1024, "/v1/openfilm": _CANVAS_BODY, "/v1/jianying": _CANVAS_BODY}
            if path in ("/v1/settings/workspace-archive", "/v1/settings/storage-cleanup"):
                from little_crew.runtime.workspace_backup import LAYOUT_LIMIT
                limit = LAYOUT_LIMIT
            elif self._is_settings_route(path):
                limit = 1024 * 1024 if path in ("/v1/settings", "/v1/settings/comfy-workflows") else 32_768
            elif re.fullmatch(r"/v1/director/[a-f0-9]{32}/(?:message|confirm|notes|crew|season)", path):
                limit = _CANVAS_BODY if path.endswith(("/message", "/confirm")) else 512 * 1024
            else:
                limit = limits.get(path, 2 * 1024 * 1024)
            body = self._read_body(limit)
        except RequestBodyError as e:
            self.close_connection = True
            return self._send(e.status, {"error": str(e)})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        if path == "/v1/director/model-stream":
            return self._director_stream(body)
        try:
            status, payload = (self.api.workspace_archive(body) if path == "/v1/settings/workspace-archive"
                               else self.api.route("POST", path, body))
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except Exception:
            return self._send(500, {"error": "操作失败，请检查服务日志。"})
        self._send(status, payload)

    def _director_events(self, session_id: str, cursor: int) -> None:
        from little_crew.runtime.director_session import SessionMissing

        try:
            batch = self.api.director_sessions.audit(session_id, cursor, stream=True)
        except SessionMissing as exc:
            return self._send(404, {"error": str(exc)})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()
        until = time.monotonic() + 45
        heartbeat = 0
        try:
            while time.monotonic() < until:
                for event in batch["events"]:
                    payload = json.dumps(event, ensure_ascii=False)
                    self.wfile.write(f"id: {event['seq']}\ndata: {payload}\n\n".encode("utf-8"))
                cursor = batch["next"]
                if time.monotonic() >= heartbeat:
                    self.wfile.write(b": keepalive\n\n")
                    heartbeat = time.monotonic() + 10
                self.wfile.flush()
                if len(batch["events"]) < 120:
                    time.sleep(0.25)
                batch = self.api.director_sessions.audit(session_id, cursor, stream=True)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return

    def _director_stream(self, body: dict) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()

        def emit(event):
            self.wfile.write((json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))
            self.wfile.flush()

        try:
            self.api.director.model_reply(body, emit)
        except (BrokenPipeError, ConnectionResetError):
            return
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            try:
                emit({"kind": "error", "reply": str(exc) if isinstance(exc, ValueError) else "模型连接中断，请核对服务状态和账单。"})
            except OSError:
                pass

    def _sse(self, run_id: str, start_at: int = 0) -> None:
        """Server-Sent Events 进度流。

        **标准库实现**：`text/event-stream` 就是"长连接 + 逐条写文本"。
        每条消息形如 `data: {...}\\n\\n`。

        终止条件有三个，缺一不可：
          · 任务进入终态 -> 推完最后一条就结束
          · 客户端断开 -> 写失败即退出（**必须捕获**，否则线程泄漏）
          · 兜底超时 -> 防止任务卡死导致连接永久占用
        """
        r = self.api.runs.get(run_id)
        if r is None:
            return self._send(404, {"error": f"未知 runId {run_id!r}"})

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.close_connection = True
        self.end_headers()

        # 断线续传（2026-11-12）：客户端可带 `?from=N` 或 `Last-Event-ID: N`
        # 从第 N 条事件接着收 —— 否则断一次就得从头重放（长跑里很浪费）。
        sent = max(0, int(start_at))
        deadline = time.time() + 3600
        try:
            while time.time() < deadline:
                events, state = r.events_since(sent)
                for ev in events:
                    msg = json.dumps(ev, ensure_ascii=False)
                    # SSE 的 `id:` 让浏览器能在重连时自动带 Last-Event-ID
                    self.wfile.write(f"id: {sent + 1}\ndata: {msg}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    sent += 1
                if state in RunState.TERMINAL:
                    tail, _ = r.events_since(sent)
                    for ev in tail:
                        msg = json.dumps(ev, ensure_ascii=False)
                        self.wfile.write(f"id: {sent + 1}\ndata: {msg}\n\n".encode("utf-8"))
                        self.wfile.flush()
                        sent += 1
                    self.wfile.write(
                        f"data: {json.dumps({'state': state}, ensure_ascii=False)}\n\n"
                        .encode("utf-8"))
                    self.wfile.flush()
                    return
                time.sleep(0.3)
        except (BrokenPipeError, ConnectionResetError, OSError):
            # 客户端走了 —— **正常情况，不是错误**。静默退出即可。
            return


class WorkbenchHTTPServer(ThreadingHTTPServer):
    api: ApiServer
    tls_enabled = False
    browser_auth = False
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()
