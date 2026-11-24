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

import json
import os
import re
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import unquote, urlparse

__all__ = ["RunState", "RunRegistry", "ApiServer", "serve"]

#: 集号的合法形状。它会进 shotId、检查点账本与报告 ——
#: 放行任意字符串等于把那三处都交给调用方决定。
_EPISODE_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

#: 静态托管（`--web`）要认的后缀 → Content-Type。
#:
#: 只列 Vite 产物里会出现的类型：漏了会退化成 `application/octet-stream`，
#: 而浏览器对 `text/javascript` 之外的 js 会**拒绝执行** —— 页面白屏、控制台报
#: "MIME type" 错，很难联想到是服务端的问题。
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
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".txt": "text/plain; charset=utf-8",
    ".map": "application/json; charset=utf-8",
}


def content_type_for(path: str) -> str:
    """按请求路径给出 `Content-Type`（工作流媒体 / 静态前端 / 兜底）。

    抽成函数是为了**能被自检直接断言** —— 类型错了的表现是"页面白屏 +
    控制台 MIME 报错"，而那看起来不像服务端问题，很难查。
    """
    suffix = Path(unquote(path)).suffix.lower()
    if path.startswith("/v1/workflow-media/"):
        from little_crew.runtime.node_workflow_media import MEDIA_TYPES

        return MEDIA_TYPES.get(suffix, "application/octet-stream")
    # `/` 与目录路径最终都发 `index.html`，按 HTML 标注
    return _STATIC_TYPES.get(suffix or ".html", "application/octet-stream")


def out_root() -> Path:
    """`POST /v1/episode` 允许写盘的**唯一根目录**。

    默认 `outputs/`（相对进程工作目录）；可用 `LITTLE_CREW_OUT_ROOT` 覆盖。
    存在的理由见 `safe_out()` —— 写盘范围必须有一处**可声明**的边界。
    """
    raw = os.environ.get("LITTLE_CREW_OUT_ROOT") or "outputs"
    return Path(raw).expanduser().resolve()


def _episode_media(body: Mapping[str, Any]) -> dict[str, Any]:
    from little_crew.runtime.run_options import media_options

    maximum = body.get("visionMax")
    return media_options(voice=bool(body.get("voice", False)),
                         vision_review=bool(body.get("visionReview", False)),
                         vision_model=str(body.get("visionModel") or ""),
                         vision_max=int(maximum) if maximum is not None else 12,
                         lipsync=bool(body.get("lipsync", False)))


def resolve_out(raw: Any) -> Path:
    """**只解析与校验** `out`，不建目录；越界抛 `ValueError`。

    分成两步的理由：路由层要在**开后台任务之前**就拦住越界请求 ——
    否则客户端拿到 `runId`、任务在后台失败，它永远等不到结果
    （而"错在客户端"这种情况本来能立刻说清）。
    """
    root = out_root()
    want = Path(str(raw or "outputs/api")).expanduser()
    target = (want if want.is_absolute() else Path.cwd() / want).resolve()
    try:
        target.relative_to(root)
    except ValueError:
        raise ValueError(
            f"out 越界：{raw!r} 不在允许的根目录 {root} 之内"
            f"（要改根目录请设 LITTLE_CREW_OUT_ROOT）") from None
    return target


def resolve_series_dir(raw: Any) -> Path | None:
    """API 系列目录只能由配置的根目录承接。"""
    value = str(raw or os.environ.get("LITTLE_CREW_SERIES_DIR") or "").strip()
    if not value:
        return None
    root = Path(os.environ.get("LITTLE_CREW_SERIES_ROOT") or out_root()).expanduser().resolve()
    target = Path(value).expanduser().resolve()
    if not target.is_relative_to(root):
        raise ValueError(f"seriesDir 必须位于系列根目录 {root}")
    return target


def episode_series_dir(body: Mapping[str, Any]) -> Path | None:
    series_key = body.get("seriesKey")
    if series_key is None:
        return resolve_series_dir(body.get("seriesDir"))
    if not isinstance(series_key, str) or not re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", series_key):
        raise ValueError("seriesKey 必须是项目标识")
    root = Path(os.environ.get("LITTLE_CREW_SERIES_ROOT") or out_root()).expanduser().resolve()
    return resolve_series_dir(root / "frontend-series" / series_key)


class WorkdirBusy(RuntimeError):
    """已有 API 任务正在使用同一目录或上下级目录。"""


def safe_out(raw: Any) -> Path:
    """把请求体里的 `out` 变成**根目录之内**的真实路径并建目录；越界就拒。

    ## 为什么必须有（2026-10-23 审计 M-25）

    原来是：

        out = Path(str(body.get("out") or "outputs/api"))
        out.mkdir(parents=True, exist_ok=True)

    于是请求体里的 `out` 可以是**绝对路径**（`C:\\Windows\\...`）或含 `..`
    的相对路径（`../../.ssh`）—— `mkdir(parents=True)` 会照单创建，
    而它随后成为整集的**工作目录**（产物、缓存、检查点、报告全写进去）。
    本服务**没有鉴权**，默认只绑 127.0.0.1，但同机任何进程/网页都能打它。

    判据与 `runtime.studio._static` 一致：`resolve()` 之后必须 `relative_to(root)`。
    相对路径仍按**进程 cwd** 解析（保持既有调用方的行为不变），
    只是解析完必须落在根目录里 —— 这才是把 `..` 夹住的地方。
    """
    target = resolve_out(raw)
    target.mkdir(parents=True, exist_ok=True)
    return target


class RunState:
    """任务状态。**五态，不是三态** —— 理由与作业状态机一致。"""

    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    #: 服务重启后**无法确定**是否跑过 -> 必须对账，不可重试
    UNKNOWN = "unknown"

    TERMINAL = frozenset({SUCCEEDED, FAILED, UNKNOWN})


@dataclass
class Run:
    """一次后台任务。"""

    run_id: str
    kind: str
    state: str = RunState.PENDING
    created_at: float = field(default_factory=time.time)
    finished_at: float = 0.0
    #: 人类可读的阶段（"分镜"/"渲染 3/8"/"门禁"）
    stage: str = ""
    #: 结构化结果（成功时是 `EpisodeResult.as_dict()`）
    result: Mapping[str, Any] | None = None
    error: str = ""
    #: 进度事件（SSE 从这里读）
    events: list[dict[str, Any]] = field(default_factory=list)

    def emit(self, stage: str, **extra: Any) -> None:
        """记一条进度。**同时更新 `stage`** —— 轮询与 SSE 看到的是同一份数据。"""
        self.stage = stage
        self.events.append({"at": time.time(), "stage": stage, **extra})

    def as_dict(self) -> dict[str, Any]:
        return {
            "runId": self.run_id,
            "kind": self.kind,
            "state": self.state,
            "stage": self.stage,
            "createdAt": self.created_at,
            "finishedAt": self.finished_at,
            "seconds": (round(self.finished_at - self.created_at, 2)
                        if self.finished_at else None),
            "error": self.error,
            "result": self.result,
        }


class RunRegistry:
    """任务表。**线程安全** —— 后台线程写，HTTP 线程读。

    **落盘（2026-11-12）**：以前任务表只在内存，服务重启后 runId 全丢 ——
    客户端拿着旧 runId 来查会得到 404，看起来像"任务没跑过"。
    现在每次状态变化原子写一份 `runs.json`，启动时加载；
    重启后仍在 `running` 的任务标 `unknown`（**不可假定成功**，与作业状态机一致）。
    """

    def __init__(self, state_dir: Any = None) -> None:
        self._lock = threading.Lock()
        self._runs: dict[str, Run] = {}
        self._active_workdirs: dict[str, Path] = {}
        self._path = (Path(str(state_dir)) / "runs.json") if state_dir else None
        if self._path is not None:
            self._load()

    # ---- 落盘 ----------------------------------------------------------

    def _load(self) -> None:
        try:
            if not self._path or not self._path.is_file():
                return
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except Exception:                                     # noqa: BLE001
            return
        if not isinstance(data, dict):
            return
        for item in data.get("runs") or ():
            try:
                r = Run(run_id=str(item["runId"]), kind=str(item.get("kind") or ""),
                        state=str(item.get("state") or RunState.PENDING),
                        created_at=float(item.get("createdAt") or 0) or time.time(),
                        finished_at=float(item.get("finishedAt") or 0),
                        stage=str(item.get("stage") or ""),
                        result=item.get("result"),
                        error=str(item.get("error") or ""))
            except Exception:                                 # noqa: BLE001
                continue
            # 重启前还在跑 -> 无法确定是否跑完（产物可能已落盘）
            if r.state in (RunState.PENDING, RunState.RUNNING):
                r.state = RunState.UNKNOWN
                r.error = r.error or "服务重启，未能确认该任务是否完成"
            self._runs[r.run_id] = r

    def _save(self) -> None:
        if self._path is None:
            return
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"kind": "api.runs", "savedAt": time.time(),
                       "runs": [r.as_dict() for r in self._runs.values()]}
            tmp = self._path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False, default=str),
                           encoding="utf-8")
            os.replace(tmp, self._path)
        except Exception:                                     # noqa: BLE001
            pass

    # ---- 接口 ----------------------------------------------------------

    def create(self, kind: str, *, workdir: Path | None = None,
               episode_id: str = "", allow_reuse: bool = False) -> Run:
        rid = uuid.uuid4().hex[:12]
        r = Run(run_id=rid, kind=kind)
        with self._lock:
            if workdir is not None:
                if any(workdir.is_relative_to(active) or active.is_relative_to(workdir)
                       for active in self._active_workdirs.values()):
                    raise WorkdirBusy("输出目录正在运行任务，请等待完成或指定另一目录")
                if episode_id and not allow_reuse:
                    from little_crew.runtime.episode import check_workdir_episode

                    _, conflict = check_workdir_episode(workdir, episode_id)
                    if conflict:
                        raise ValueError(f"{conflict}（换一个 out，或传 allowReuse=true）")
                self._active_workdirs[rid] = workdir
            self._runs[rid] = r
            self._save()
        return r

    def touch(self, run: Run) -> None:
        """状态变了之后调一下（落盘用；失败不影响主流程）。"""
        with self._lock:
            self._save()

    def get(self, rid: str) -> Run | None:
        with self._lock:
            return self._runs.get(rid)

    def all(self) -> list[Run]:
        with self._lock:
            return sorted(self._runs.values(), key=lambda r: r.created_at,
                          reverse=True)

    def workdir(self, rid: str) -> "Path | None":
        """这次任务的工作目录（运行中取内存表，结束后从 deliveryDir 反推）。

        GET /v1/runs/{id}/graph 与暂停/继续都要它 —— 运行中 _active_workdirs
        有值；跑完会被释放，但交付目录 delivery/ 的父目录就是工作目录。
        """
        wd = self._active_workdirs.get(rid)
        if wd is not None:
            return wd
        run = self._runs.get(rid)
        if run is None:
            return None
        delivery = str((run.result or {}).get("deliveryDir") or "")
        if not delivery:
            return None
        return Path(delivery).parent

    def start(self, run: Run, fn: Callable[[Run], Any]) -> None:
        """执行后台任务，保存业务结果并释放输出目录。"""
        def _wrap() -> None:
            with self._lock:
                run.state = RunState.RUNNING
                run.emit("开始")
                self._save()
            out = None
            error = ""
            try:
                out = fn(run)
                if isinstance(out, Mapping) and out.get("ok") is False:
                    error = str(out.get("reason") or out.get("error") or "任务未交付")
            except Exception as exc:                            # noqa: BLE001
                error = f"{type(exc).__name__}: {exc}"
                traceback.print_exc()
            finally:
                with self._lock:
                    if out is not None:
                        run.result = out
                    run.error = error
                    run.finished_at = time.time()
                    state = RunState.FAILED if error else RunState.SUCCEEDED
                    run.emit("失败" if error else "完成", state=state, error=error)
                    run.state = state
                    self._active_workdirs.pop(run.run_id, None)
                    self._save()

        try:
            threading.Thread(target=_wrap, daemon=True, name=f"run-{run.run_id}").start()
        except RuntimeError as exc:
            with self._lock:
                run.error = str(exc)
                run.finished_at = time.time()
                run.state = RunState.FAILED
                self._active_workdirs.pop(run.run_id, None)
                self._save()
            raise


# ---------------------------------------------------------------------------
# 业务处理
# ---------------------------------------------------------------------------

class _Handlers:
    """业务处理。**只做纯函数式的事情**，不碰 HTTP。"""

    def capabilities(self) -> dict[str, Any]:
        """能力清单：调用方据此知道"这平台能做什么、用哪些模型"。"""
        from little_crew.agent.roster import DEFAULT_ROSTER
        from little_crew.config import breeze_tts_endpoint
        from little_crew.governance.model_routing import ROUTES

        chain = {"screenwriter", "producer", "production_designer",
                 "scene_designer", "previs",
                 "storyboard_artist", "gaffer", "producer",
                 "audio_engineer", "audio_engineer", "review_board"}
        return {
            "platform": "little-crew",
            "roster": len(DEFAULT_ROSTER),
            "inChain": len([a for a in DEFAULT_ROSTER
                            if a.agent_id in chain]),
            "modelsByTask": {k: v.get("model") for k, v in ROUTES.items()},
            "endpoints": {
                "comfyui": (__import__("little_crew.config", fromlist=["x"])
                            .env_value("COMFYUI_ENDPOINT", "")
                            or "http://127.0.0.1:8188"),
                "tts": breeze_tts_endpoint(),
            },
            "api": ["POST /v1/episode", "GET /v1/runs",
                    "GET /v1/runs/{id}", "GET /v1/runs/{id}/artifacts",
                    "GET /v1/runs/{id}/artifacts/{name}",
                    "GET /v1/runs/{id}/events (SSE)",
                    # 2026-11-24：先建画布再跑 / 实时图 / 暂停继续 / 打回
                    "POST /v1/plan", "GET /v1/params/schema", "GET /v1/runs/{id}/graph",
                    "POST /v1/runs/{id}/pause", "POST /v1/runs/{id}/resume",
                    "POST /v1/runs/{id}/rework",
                    "POST /v1/compile", "POST /v1/shot", "POST /v1/workflow", "GET /v1/env",
                    "GET /v1/crew", "GET /v1/settings", "POST /v1/settings",
                    "POST /v1/settings/test", "GET /v1/capabilities", "GET /healthz"],
        }

    def shot(self, body: Mapping[str, Any], *, backend: Any = None,
             render: bool = False) -> dict[str, Any]:
        """单镜：**先编译**（IR 出口），`render=true` 时再提交渲染。

        为什么先编译：编译会做校验（提示词为空、缺首帧等）并给出内容哈希；
        跳过编译直接提交，错误只能在远端报出来（而且没有哈希可审计）。
        """
        from little_crew.compiler.exits import compile_ir

        ir = body.get("ir")
        if not isinstance(ir, Mapping):
            prompt = str(body.get("prompt") or "").strip()
            if not prompt:
                raise ValueError("请求体缺少 `ir` 或 `prompt`")
            ir = {"irVersion": "little_crew.ir/v1", "graphId": "G-API-SHOT",
                  "nodes": [
                      {"id": "p", "kind": "prompt.text", "params": {"text": prompt}},
                      {"id": "n", "kind": "prompt.negative",
                       "params": {"text": str(body.get("negativePrompt") or "")}},
                      {"id": "l", "kind": "latent.empty",
                       "params": {"width": int(body.get("width") or 768),
                                  "height": int(body.get("height") or 1024)}},
                      {"id": "s", "kind": "sample.ksampler",
                       "params": {"steps": int(body.get("steps") or 8)}}],
                  "provenance": {"generator": "little_crew.api"}}
        out = compile_ir(ir, backend, kind="image",
                         seed=(int(body["seed"]) if body.get("seed") is not None else None))
        if not out.ok:
            raise ValueError(f"IR 编译失败：{out.error}")
        result: dict[str, Any] = {"ok": True, "dryRun": not render,
                                  "contentHash": out.content_hash,
                                  "notices": list(out.notices),
                                  "body": out.body}
        if not render:
            return result
        if backend is None or not backend.endpoint:
            raise ValueError("出图服务未连接，请在设置里配置程序路径并启动连接")
        from little_crew.runtime.backend_select import make_channel
        from little_crew.runtime.render import RenderSession

        ch = make_channel(backend, timeout_s=300)
        values = {"prompt": str(out.params.get("prompt") or ""),
                  "negative_prompt": str(out.params.get("negative_prompt") or ""),
                  "width": int(out.params.get("width") or 768),
                  "height": int(out.params.get("height") or 1024),
                  "steps": int(out.params.get("steps") or 8),
                  "seed": int(out.params.get("seed") or 0)}
        sess = RenderSession(ch, None)
        o = sess.render_http(values, backend=backend, job_id=str(body.get("shotId") or "api-shot"))
        result.update({"rendered": o.ok, "failure": str(o.failure),
                       "reason": o.reason[:300],
                       "artifacts": sorted(a.uri for a in o.artifacts)})
        if o.ok and body.get("saveImage") is True:
            if not o.images:
                raise RuntimeError("渲染没有返回图片")
            from little_crew.runtime.cached_render import artifact_fetcher_for

            content = artifact_fetcher_for(ch)(o.images[0])
            if content.startswith(b"\x89PNG\r\n\x1a\n"):
                suffix = "png"
            elif content.startswith(b"\xff\xd8\xff"):
                suffix = "jpg"
            elif content.startswith(b"RIFF") and content[8:12] == b"WEBP":
                suffix = "webp"
            else:
                raise ValueError("渲染通道返回了无法识别的图片")
            name = f"{uuid.uuid4().hex}.{suffix}"
            directory = out_root() / "_canvas_images"
            if not directory.resolve().is_relative_to(out_root()):
                raise ValueError("画布产物目录越界")
            directory.mkdir(parents=True, exist_ok=True)
            temporary = directory / (name + ".tmp")
            try:
                temporary.write_bytes(content)
                temporary.replace(directory / name)
            finally:
                temporary.unlink(missing_ok=True)
            result["image"] = "/v1/canvas-images/" + name
        return result

    def artifacts(self, root: str) -> dict[str, Any]:
        """列交付目录里的文件（名/大小）。**不递归**，防意外遍历。"""
        from pathlib import Path
        from little_crew.runtime.scene_concepts import concept_assets

        d = Path(str(root or ""))
        if not root or not d.is_dir():
            return {"files": [], "count": 0,
                    "note": "该 run 没有交付目录（可能还没跑完）"}
        files = []
        for f in sorted(d.iterdir()):
            if f.is_file():
                files.append({"name": f.name, "bytes": f.stat().st_size})
        for name in concept_assets(d):
            f = d / name
            if f.resolve().is_relative_to(d.resolve()) and f.is_file():
                files.append({"name": name, "bytes": f.stat().st_size})
        return {"dir": str(d), "count": len(files), "files": files}

    def artifact_file(self, root: str, name: str):
        """读一个交付文件。**路径穿越必须挡住**（只允许单层文件名）。"""
        from pathlib import Path
        from little_crew.runtime.scene_concepts import concept_assets, is_concept_asset

        d = Path(str(root or ""))
        nested = is_concept_asset(name)
        if not nested and (not name or any(ch in name for ch in ("/", "\\", ":", "\x00")) or name in (".", "..")):
            return 400, {"error": f"非法文件名 {name!r}"}
        f = d / name
        if not root or not f.resolve().is_relative_to(d.resolve()) or not f.is_file():
            return 404, {"error": f"没有这个产物 {name!r}"}
        if nested and name not in concept_assets(d):
            return 404, {"error": f"概念图未列入本次交付 {name!r}"}
        try:
            return 200, f.read_bytes()
        except Exception as e:                                # noqa: BLE001
            return 500, {"error": f"{type(e).__name__}: {e}"}
    """把 HTTP 请求映射到各层的调用。

    **本类不含业务规则** —— 与 CLI 同理：
    规则若写在这里，就永远不会被测到（测试测的是层）。
    """

    @staticmethod
    def healthz() -> dict[str, Any]:
        """存活检查。**刻意不碰外部服务** ——
        它回答的是"这个进程还活着吗"，不是"依赖都好吗"。
        把依赖检查混进来，会让"服务挂了"与"ComfyUI 没起"无法区分。
        """
        from little_crew.version import VERSION

        return {"ok": True, "version": VERSION}

    @staticmethod
    def env(body: Mapping[str, Any]) -> dict[str, Any]:
        """当前配置概况（**密钥一律打码**）。

        ⚠️ 原来用的是 `describe()`，它返回**明文 `value`**（含 `LLM_API_KEY`
        / `VLM_API_KEY`）—— 而 `config.describe` 的 docstring 明写
        「包括密钥，只该用在本机排查里」。本服务**没有鉴权**，
        一旦有人按提示 `--host 0.0.0.0` 对外暴露，密钥即公开可读
        （2026-10-23 审计 H-5）。

        项目早就写了 `config.masked()`（值只留头尾），这里改用它 ——
        "配没配、从哪来、像不像"这三件排查需要的事一点都不少。
        """
        from little_crew.config import env_value, local_gen_endpoint, masked

        keys = ("COMFYUI_ENDPOINT", "LOCAL_GEN_ENDPOINT", "LLM_API_KEY",
                "VLM_API_KEY")
        return {"config": masked(keys),
                "comfyui": env_value("COMFYUI_ENDPOINT", "") or "(默认)",
                "localGen": local_gen_endpoint()}

    @staticmethod
    def compile(body: Mapping[str, Any],
                compile_impl: Any = None) -> dict[str, Any]:
        """编译 IR（**不提交**）。

        `compile_impl` 可注入 —— 让 HTTP 契约（400 还是 500）**不依赖
        ComfyUI 是否在跑**。见 `ApiServer._compile_impl`。

        ⚠️ **判序很重要：先校验 IR，再查环境。**
        早期版本先查 ComfyUI、后校验 IR —— 结果在没跑 ComfyUI 的机器上，
        连"IR 明显无效"都会报 **500（服务端挂了）**，而正确答案是
        **400（你的输入错了）**。客户端据此会去查服务端，方向完全错。

        **语义上**：调用方给的输入不合法，这个结论**与依赖在不在无关**，
        所以任何时候都该先答它。
        """
        ir = body.get("ir")
        if not isinstance(ir, Mapping):
            # 与编译失败同样**对称地**返回 ok:false（而不是抛异常变成 500）
            return {"ok": False, "error": "请求体缺少 `ir`（对象）"}

        impl = compile_impl or _real_compile
        try:
            return impl(ir)
        except _CompileFailed as e:
            # **编译失败是业务结果，不是服务器错误** ——
            # 调用方给了一个编不过的 IR，那是 4xx 语义。
            #
            # ⚠️ 失败响应也带 `ok: False` —— 与成功响应**对称**。
            # 不对称的代价：客户端要写
            # `if resp.get("ok", True) and "error" not in resp`
            # 这种"猜"的逻辑，而少写一个分支就变成"把失败当成功"。
            return {"ok": False, "error": str(e),
                    "hint": "检查 IR 的必填字段与节点类型；"
                            "`POST /v1/compile` 只编译不提交，可安全反复试"}


    @staticmethod
    def episode(body: Mapping[str, Any], run: Run) -> dict[str, Any]:
        """跑一集。**同步执行，由 `RunRegistry.start` 放进后台线程。**"""
        from little_crew.agent.crew_stubs import default_crew_stubs
        from little_crew.agent.orchestrator import CrewOrchestrator
        from little_crew.config import env_value
        from little_crew.models.spec import Backend, BackendKind
        from little_crew.runtime.cache import ContentCache
        from little_crew.runtime.cached_render import (CachingRenderer,
                                                       artifact_fetcher_for)
        from little_crew.runtime.checkpoint import RenderCheckpoint
        from little_crew.runtime.channels.http import HttpChannel
        from little_crew.runtime.episode import EpisodeRunner, artifact_resolver
        from little_crew.runtime.render import RenderSession
        from pathlib import Path

        source = str(body.get("script") or "").strip()
        if not source:
            raise ValueError("请求体缺少 `script`")
        limit = int(body.get("limit") or 0) or None
        steps = int(body.get("steps") or 8)
        seed = int(body.get("seed") or 7)
        gate = bool(body.get("gate", True))
        media = _episode_media(body)
        voice = media["voice_enabled"]
        # 写盘范围必须夹在 `out_root()` 里 —— 见 `safe_out()` 的说明（审计 M-25）
        out = safe_out(body.get("out"))
        # 集号可指定（审计 H-4 的同一类问题）：原来写死 `"API"`，
        # 于是**每一次 API 调用**都进同一个 shotId / 检查点 / 缓存命名空间。
        ep_id = str(body.get("episodeId") or "API")

        # ⚠️ **从注册表取后端声明，不要在这里另写一份。**
        #
        # 手写 `body_template` 会与 `EpisodeRunner._values()` 实际发的字段
        # 漂移（实测：模板少写 `negative_prompt` -> local-gen 回 **HTTP 422**）。
        # 那类缺陷的表现是"服务端说参数不对，可参数看着都对" ——
        # 因为不对的那个参数根本不在你写的那份模板里。
        from little_crew.models.registry import build_default_registry

        # 主渲染模型（2026-11-14 A1）：`renderModel` 可换云端模型。
        from little_crew.runtime.run_options import (
            is_local_backend as _is_local_be2,
            pick_main_spec as _pick_main2,
        )

        spec, be = _pick_main2(str(body.get("renderModel") or ""),
                               str(body.get("renderPath") or "local"))
        if not be.endpoint:
            raise ValueError("未配置 HTTP 出图服务，请在设置里添加出图地址")
        ch = HttpChannel(be, timeout_s=1800)
        if _is_local_be2(be):
            ok, why = ch.available()
            if not ok:
                raise RuntimeError(f"本地渲染后端不可用：{why}")
        else:
            run.emit("提示", note=f"云端渲染 {spec.model_id}（跳过探活）")

        renderer = CachingRenderer(
            RenderSession(ch, None), ContentCache(out / "cache"),
            fetcher=artifact_fetcher_for(ch),
            checkpoint=RenderCheckpoint(out / "checkpoint",
                                        episode_id=ep_id))

        _stubs0 = default_crew_stubs()
        from little_crew.runtime import crew_profile as _cp0
        from little_crew.runtime.role_overrides import bind_role_settings, parse_role_settings

        role_settings = parse_role_settings(body.get("crewLlm"))
        _crew0 = _cp0.resolve(
            feature_roles=("audio_engineer",) if voice else (),
            profile=str(body.get("crewProfile") or "standard"),
            add=tuple(dict.fromkeys((*(body.get("crewAdd") or ()), *role_settings))),
            remove=body.get("crewRemove") or (),
            commercial=bool(body.get("commercial", False)))
        if not _crew0["ok"]:
            raise RuntimeError("编制不可用：" + "；".join(_crew0["errors"]))
        if voice:
            if not _cp0.feature_allowed(_crew0, "audio_engineer"):
                raise ValueError("voice 需要启用 dialogue_editor")
            from little_crew.agent.roles import role_implementation

            _stubs0["audio_engineer"] = role_implementation("audio_engineer", "rules")()
        _cp0.apply_to_stubs(_stubs0, _crew0)
        families = bind_role_settings(_stubs0, role_settings, active=set(_crew0["active"]))
        orch = CrewOrchestrator(max_rounds=3, model_families=families)
        orch.bind_many(_stubs0)

        class _R(EpisodeRunner):
            def engine_backend(self) -> Any:
                return be

        runner = _R(orch, renderer, episode_id=ep_id, title=f"API {ep_id}")
        runner.workdir = out
        runner.crew_profile = _crew0
        runner.engine_steps = steps
        runner.engine_seed = seed
        # 后期开关（P1，2026-11-24）：字幕/响度默认开，请求体可关。
        runner.subtitles_enabled = bool(body.get("subtitles", True))
        runner.loudnorm_enabled = bool(body.get("loudnorm", True))
        # 人工打回（2026-11-24）：同一份请求重开时，给一个**新随机数**，
        # 让被打回（及其下游）的产物真的重算 —— 否则内容缓存会原样返回上一版。
        # 但"从音频/合成阶段重做"时不要动图：图应命中缓存，只重跑声音与交付。
        from little_crew.runtime.stage_resume import (checkpoint_options as _ck_opts,
                                                      inputs_for as _ck_inputs,
                                                      payload as _ck_payload)

        _from_stage = str(body.get("from") or "").strip()
        _rework = body.get("rework") if isinstance(body.get("rework"), dict) else None
        _rw_shots = [str(x) for x in ((_rework or {}).get("shots") or ()) if str(x)]
        if _rework:
            _nonce = int(_rework.get("nonce") or 0) or 1
            # 有 shots：只给这几镜的 IR 加 attempt（缓存 miss 只发生在它们身上），
            # 不动全局 seed；否则按阶段整体换种子重渲。
            if _rw_shots:
                runner.rework_shots = set(_rw_shots)
                runner.rework_attempt = 1
            elif _from_stage in ("", "script", "storyboard", "render"):
                runner.engine_seed = int(seed) + _nonce * 7919
            # 音频打回（2026-11-24）：TTS 对同一文本可能确定性输出，换一个种子
            # 才会真的重新合成出不同的声音（voice_track 会把 seed 传给合成后端）。
            _rw_arts = {str(a) for a in (_rework.get("artifacts") or ())}
            if _rw_arts & {"shot.voice", "shot.music"}:
                runner.voice_rework_seed = 1 + int(_nonce) % 99991
            runner.rework = dict(_rework)
            try:
                from little_crew.runtime.progress import clear_rework as _clr_rw

                _clr_rw(out)
            except Exception:                                 # noqa: BLE001
                pass
            try:
                (out / "rework.json").write_text(
                    json.dumps({"kind": "episode.rework", "applied": _rework},
                               ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
        # 按阶段续跑（2026-11-24）：把 `from` 之前已完成的阶段产物交给 runner 复用，
        # 让"打回"只重跑受影响段（剧本/分镜/白模不再重算）。
        _resume_meta: dict[str, Any] = {}
        _ck = _ck_inputs(episode_id=ep_id, script=source,
                         options=_ck_opts(body))
        runner.checkpoint_inputs = _ck
        if _from_stage:
            _resume = _ck_payload(out, _from_stage, inputs=_ck)
            if _resume.get("resume"):
                runner.resume_data = _resume["resume"]
                _resume_meta = {"from": _from_stage,
                                "reusedStages": list(_resume.get("reuse") or ()),
                                "recomputeStages": list(_resume.get("recompute") or ())}
                print(f"  ↩ 按阶段续跑：from={_from_stage}"
                      f" 复用 {', '.join(_resume_meta['reusedStages']) or '无'}")
            else:
                print(f"  ⚠️ 续跑不可用（{_resume.get('reason')}），改为完整重跑")
        runner.verify_artifacts = gate
        # 视频/配音/白模（2026-11-12）：以前这三个开关在 API 里**写死**，
        # 客户端没法选；现在按请求体来，默认与以前一致（只出图、不配音）。
        # ⚠️ 白模（previs）只在 ComfyUI 通道有意义 —— API 走 HTTP 通道，
        # 因此 `whiteModel` 传了也只记录到 emit 里，不做静默忽略。
        # ---- 运行选项（2026-11-14 A1）：与 demo/CLI 共用 ----
        from little_crew.runtime.run_options import (
            apply_options as _apply_run_opts2,
            normalize as _norm_run_opts2,
        )

        try:
            _opts2 = _norm_run_opts2(
                render_path=str(body.get("renderPath") or "local"),
                cast_anchors=body.get("castAnchor"),
                style_hint=str(body.get("styleHint") or ""),
                render_model=str(body.get("renderModel") or ""),
                shots_target=int(body.get("shotsTarget") or 0),
                target_seconds=float(body.get("targetSeconds") or 0.0),
                cover=bool(body.get("cover", False)),
                cover_title=str(body.get("coverTitle") or ""),
                cover_mode=str(body.get("coverMode") or "poster"),
                cover_variants=int(body.get("coverVariants") or 2),
                cover_title_style=str(body.get("coverTitleStyle") or "banner"),
                cover_subtitle=str(body.get("coverSubtitle") or ""),
                cover_badge=str(body.get("coverBadge") or ""),
                camera_focal=str(body.get("cameraFocal") or ""),
                camera_aperture=str(body.get("cameraAperture") or ""),
                camera_body=str(body.get("cameraBody") or ""),
                camera_lens=str(body.get("cameraLens") or ""),
                camera_angle=str(body.get("cameraAngle") or ""),
                camera_map=body.get("cameraMap") or None,
                scene_cards=body.get("sceneCards") or None,
                costume_map=body.get("costumeMap") or None,
                lipsync=bool(body.get("lipsync", False)),
                lipsync_resolution=str(body.get("lipsyncResolution") or "480P"),
                lipsync_style=str(body.get("lipsyncStyle") or ""),
                lipsync_max_shots=int(body.get("lipsyncMaxShots") or 0),
                lipsync_all_shots=bool(body.get("lipsyncAllShots", False)),
                char_sheets=bool(body.get("charSheets", False)),
                char_sheet_style=str(body.get("charSheetStyle") or ""),
                char_sheet_refine=bool(body.get("charSheetRefine", False)),
                char_sheet_qc=bool(body.get("charSheetQc", False)),
                voice=voice, vision_review=media["vision_review_enabled"], vision_model=media["vision_model"],
                vision_max=media["vision_max_shots"],
                script_threshold=float(body.get("scriptThreshold") or 0.0),
                scene_views=bool(body.get("sceneViews", False)),
                scene_concepts=body.get("sceneConcepts") is True,
            )
            _eff2 = _apply_run_opts2(runner, _opts2)
            run.emit("运行选项", **{k: v for k, v in _eff2.items() if v})
        except Exception as _e_opt2:                          # noqa: BLE001
            raise ValueError(f"运行选项装配失败：{_e_opt2}") from _e_opt2

        runner.assemble_video = bool(body.get("video", False))
        runner.resolve_artifact = artifact_resolver(out) if runner.assemble_video else None
        try:
            from little_crew.runtime.run_options import parse_scene_tiers as _pst2
            runner.scene_views_tiers = _pst2(body.get("sceneViewsTiers"))
        except Exception:                                # noqa: BLE001
            pass
        runner.scene_views_llm = not bool(body.get("sceneViewsNoLlm", False))
        runner.series_dir = str(episode_series_dir(body) or "")
        _wm = bool(body.get("whiteModel", False))
        if _wm:
            run.emit("提示", note="whiteModel 仅 ComfyUI 通道生效；API 走 HTTP 通道，本次忽略")

        run.emit("剧本与分镜")
        res = runner.run(source, limit=limit,
                         on_progress=lambda *a, **k: run.emit("渲染中"))
        # ---- 交付落盘 ----
        #
        # ⚠️ 与 CLI / demo 共用同一份实现（审计 M-28）。这里原来**一个字都不写** ——
        # 于是 API 跑完一集，`<out>/delivery/` 是空的，报告页与任何下游
        # 都看不到这一集。修 CLI 时漏了这个入口，复核时才发现。
        try:
            from little_crew.runtime.episode import write_delivery

            write_delivery(out, result=res, manifest=res.manifest,
                           evidence=res.evidence)
            # 尾帧导出（P2，2026-11-24）：镜头衔接/剪辑要拿上一镜结尾画面。
            try:
                from little_crew.runtime.tail_frames import export_tail_frames

                _tails = export_tail_frames(
                    out, res.manifest,
                    enabled=bool(body.get("tailFrames", True)))
                run.emit("尾帧导出", ok=not _tails.get("skipped") or bool(_tails.get("count")),
                         count=_tails.get("count", 0),
                         skipped=len(_tails.get("skipped") or ()))
            except Exception as _tail_e:                      # noqa: BLE001
                run.emit("尾帧导出失败", error=str(_tail_e)[:120])
        except Exception as exc:                              # noqa: BLE001
            # 落盘失败不该让"跑完了"变成"失败了" —— 但要留痕
            run.emit("交付落盘失败", error=f"{type(exc).__name__}: {exc}")
        _out = res.as_dict()
        # 产物接口要知道去哪找 —— 交付目录必须进结果（2026-11-11）
        _out["deliveryDir"] = str((out / "delivery")) if out else ""
        report = out / "report" / "index.html"
        if report.is_file():
            _out["reportPath"] = str(report.resolve())
        # 人工介入留痕（2026-11-24）：报告/结果里能回答"这版是打回来的第几版、
        # 重跑了哪些段、只重算了哪几镜" —— 否则续跑省了多少无从核对。
        if _rework:
            _out["rework"] = {"applied": _rework, "shots": _rw_shots,
                              "mode": ("shots" if _rw_shots else
                                       ("seed" if _from_stage in
                                        ("", "script", "storyboard", "render")
                                        else "resume"))}
        if _resume_meta:
            _out["resume"] = _resume_meta
        # 写一份人干预证据到交付目录，并重建报告页（报告里要有这一段）
        try:
            _hc = {
                "kind": "human.control",
                "rework": _out.get("rework") or {},
                "resume": _out.get("resume") or {},
                "cache": {"hits": int(getattr(res, "cache_hits", 0) or 0),
                          "rendered": int(getattr(res, "rendered", 0) or 0),
                          "secondsSaved": float(getattr(res, "seconds_saved", 0.0) or 0.0)},
            }
            _delivery_dir = out / "delivery"
            _delivery_dir.mkdir(parents=True, exist_ok=True)
            (_delivery_dir / "human_control.json").write_text(
                json.dumps(_hc, ensure_ascii=False, indent=2), encoding="utf-8")
            # 参数证据（P0，2026-11-24）：报告要能回答"这版用了什么参数"。
            _params_used = body.get("params") if isinstance(body.get("params"), dict) else {}
            if _params_used or body.get("crewLlm"):
                (_delivery_dir / "params.json").write_text(json.dumps({
                    "kind": "episode.params",
                    "project": _params_used,
                    "crewLlm": body.get("crewLlm") or {},
                }, ensure_ascii=False, indent=2), encoding="utf-8")
            from little_crew.runtime.report_html import build_report as _br

            _br(out)
        except Exception as _hc_e:                            # noqa: BLE001
            run.emit("人工干预证据写入失败", error=str(_hc_e)[:120])
        run.emit("完成", ok=res.ok)
        return _out


class _CompileFailed(Exception):
    """编译失败的**规范化**异常 —— 把多种原因收敛成一种呈现。

    IR 不合法的表现有好几种：缺必填字段走 `canonicalize` 抛 `ValueError`，
    结构问题走编译器抛 `CompileError`，节点类型错抛 `KeyError`/`TypeError`。

    **它们对调用方是同一件事**（"你给的 IR 有问题"），所以必须统一呈现；
    漏掉一种就会变成 500，让客户端把"我的输入错了"读成"服务端挂了"。
    """


def _real_compile(ir: Mapping[str, Any]) -> dict[str, Any]:
    """真实编译路径：连 ComfyUI 取能力矩阵，然后编译。"""
    from little_crew.capability.capability import probe_from_object_info
    from little_crew.compiler.compiler import ComfyCompiler, CompileError
    from little_crew.config import env_value
    from little_crew.models.spec import Backend, BackendKind
    from little_crew.runtime.channels.comfy import ComfyChannel

    ep = (env_value("COMFYUI_ENDPOINT", "")
          or "http://127.0.0.1:8188").rstrip("/")
    ch = ComfyChannel(Backend(kind=BackendKind.COMFYUI, endpoint=ep,
                              is_local_by_default=True),
                      endpoint=ep, timeout_s=120)
    ok, why = ch.available()
    if not ok:
        # ⚠️ **环境不可用是 5xx**（服务端的依赖没起来），与 4xx 区分开
        raise RuntimeError(f"ComfyUI 不可用：{why}")

    m = probe_from_object_info(ch.probe_catalog(), endpoint=ep,
                               comfy_version="unknown")
    try:
        res = ComfyCompiler(m).compile(ir)
    except (CompileError, ValueError, KeyError, TypeError) as e:
        raise _CompileFailed(str(e)) from e

    return {"ok": True, "graphHash": res.graph_hash,
            "irHash": res.ir_hash, "nodeCount": len(res.graph),
            "notices": [n.as_dict() for n in res.notices],
            "graph": res.graph}



# ---------------------------------------------------------------------------
# HTTP 服务
# ---------------------------------------------------------------------------

class ApiServer:
    """把 `RunRegistry` 与 `_Handlers` 组装成 HTTP 服务。"""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 8787,
                 web_root: Any = None) -> None:
        self.host = host
        self.port = port
        #: 前端构建产物的根目录（可选）。设了它，`/` 与静态资源就由本服务托管；
        #: 不设则与 0.9.0 之前一样只有 API（`/v1/*`）。
        #:
        #: 为什么由后端托管：`npm run build` 产出的 `frontend/dist/` 之前**没有
        #: 部署路径** —— 只能 `npm run dev`（5173 代理）。而"前后端分离"不等于
        #: "必须两个进程"：同一个域下由后端发静态文件，同时省掉跨域与反代配置。
        #: 反过来，纯静态部署（nginx/CDN + 反代 `/v1`）也照样支持 —— 这个开关只是
        #: 给"单进程能跑"的场合一个答案。
        self.web_root = Path(str(web_root)).expanduser().resolve() if web_root else None
        # 任务表落盘目录（2026-11-12）：默认 `outputs/.api-runs`，
        # 可用 `LITTLE_CREW_RUNS_DIR` 改。落盘失败不影响服务（只丢重启可见性）。
        import os as _os_runs

        _rd = str(_os_runs.environ.get("LITTLE_CREW_RUNS_DIR") or "outputs/.api-runs")
        self.runs = RunRegistry(_rd)
        self.handlers = _Handlers()
        #: `/v1/compile` 的实际编译实现。**可替换** ——
        #:
        #: 为什么留这个缝：HTTP 契约测试（"编译失败是 400 还是 500"）
        #: **不该依赖 ComfyUI 是否在跑**。否则别人 clone 下来跑测试必失败，
        #: 而那与契约对不对毫无关系。
        self._compile_impl: Any = _real_compile
        # A/B 双运行组（2026-11-24）：内存态。运行本身在 runs.json 里，
        # 重启后"哪两版是一组"会丢 —— 对比页拿不到组时提示重新发起即可。
        self.compares: dict[str, dict[str, Any]] = {}
        self._compare_lock = threading.RLock()

    # ---- 静态前端（可选）----

    def _static(self, parts: list[str]) -> tuple[int, Any]:
        """把 `GET` 的路径当**前端构建产物**找文件；找不到就回退 `index.html`。

        三条边界，缺一条都会出事：
          · **只接受 GET**，且只在 `web_root` 已配置时启用（否则 `/` 仍是 404）；
          · **不许越界**：`..`、绝对路径、符号链接解析后都必须落在 `web_root` 内；
          · **回退有上限**：SPA 回退只给"不像静态资源"的路径（带后缀的 404 就 404，
            否则一个拼错的 `/assets/x.js` 会返回 index.html 的 HTML ——
            浏览器报 MIME 错，人却以为文件在）。
        """
        from urllib.parse import unquote as _unquote

        root = self.web_root
        if root is None:
            return 404, {"error": "未配置前端目录（用 --web 指定构建产物）"}
        rel = Path(*[_unquote(p) for p in parts]) if parts else Path()
        target = (root / rel).resolve()
        if target != root and not target.is_relative_to(root):
            return 403, {"error": "越界：静态路径不在前端目录内"}
        if target.is_dir():
            target = target / "index.html"
        if not target.is_file():
            if rel.suffix:
                return 404, {"error": f"没有这个静态文件：{'/'.join(parts)}"}
            index = root / "index.html"
            if not index.is_file():
                return 404, {"error": "前端目录里没有 index.html（先 npm run build）"}
            target = index
        try:
            return 200, target.read_bytes()
        except OSError as e:
            return 500, {"error": f"读取静态文件失败：{e}"}

    def _workflow_image(self, body: dict) -> Path:
        status, response = self.route("POST", "/v1/shot", {**body, "render": True, "saveImage": True})
        name = str(response.get("image") or "").removeprefix("/v1/canvas-images/")
        if status != 200 or not re.fullmatch(r"[a-f0-9]{32}\.(png|jpg|webp)", name):
            raise ValueError(response.get("error") or response.get("reason") or "本地出图失败")
        return resolve_out(out_root() / "_canvas_images" / name)

    # ---- 路由 ----

    def route(self, method: str, path: str,
              body: Mapping[str, Any]) -> tuple[int, Any]:
        """返回 `(status, payload)`。

        ⚠️ **默认绑 `127.0.0.1`**：本服务没有鉴权（见 README 的已知限制），
        绑到 `0.0.0.0` 等于把无人看守的 GPU 提交口暴露到局域网。
        """
        parts = [p for p in path.split("/") if p]

        if method == "GET" and parts == ["healthz"]:
            return 200, self.handlers.healthz()

        if method == "POST" and parts == ["v1", "previs", "preview"]:
            from little_crew.runtime.workflow_previs import render_preview

            return 200, render_preview(body, resolve_out(out_root() / "_workflow_media"))

        if parts in (["v1", "previs", "health"], ["v1", "previs", "render"]):
            from little_crew.config import blender_executable
            from little_crew.runtime.previs_http import blender_ready, render_request

            executable = blender_executable()
            ready = blender_ready(executable)
            if method == "GET" and parts[-1] == "health":
                return (200 if ready else 503), {"ready": ready}
            if method == "POST" and parts[-1] == "render":
                if not ready:
                    return 503, {"ok": False, "reason": "白模服务端尚未配置 Blender 程序。"}
                return 200, render_request(body, executable=executable)

        if method == "GET" and parts == ["v1", "crew"]:
            from little_crew.agent.roster import positions
            from little_crew.models.http_image import image_service_choices
            from little_crew.runtime.role_overrides import configurable_roles, model_choices

            configurable = configurable_roles()
            departments = dict(director="导演组", screenplay="编剧组", art="美术组",
                               camera="摄影组", sound="录音组", editorial="剪辑组",
                               production="制片组", review="审片组")
            return 200, {"roles": [
                {"id": spec.agent_id, "title": spec.crew_title,
                 "department": departments[spec.department.value],
                 "summary": spec.real_world_duty or spec.notes or spec.crew_title,
                 "requires": spec.requires, "produces": spec.produces,
                 "llmConfigurable": spec.agent_id in configurable}
                for spec in positions()], "textModels": model_choices(), "imageServices": image_service_choices()}
        if method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "canvas-images"]:
            if not re.fullmatch(r"[a-f0-9]{32}\.(png|jpg|webp)", parts[2]):
                return 404, {"error": "没有这个画布产物"}
            directory = (out_root() / "_canvas_images").resolve()
            if not directory.is_relative_to(out_root()):
                return 404, {"error": "没有这个画布产物"}
            return self.handlers.artifact_file(str(directory), parts[2])

        if parts[:2] == ["v1", "settings"]:
            from little_crew.api.settings import read_settings, save_settings, start_service, test_service

            if len(parts) == 2 and method == "GET":
                return 200, read_settings()
            if len(parts) == 2 and method == "POST":
                return 200, save_settings(body)
            if parts[2:] == ["test"] and method == "POST":
                return 200, test_service(body.get("key"))
            if parts[2:] == ["start"] and method == "POST":
                return 200, start_service(body.get("key"), out_root())

        if method == "GET" and parts == ["v1", "env"]:
            return 200, self.handlers.env(body)

        if method == "POST" and parts == ["v1", "workflow"]:
            from little_crew.runtime.node_workflow import execute_node_workflow

            try:
                return 200, execute_node_workflow(body, media_root=resolve_out(out_root() / "_workflow_media"),
                                                  render_image=self._workflow_image)
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if method == "POST" and parts == ["v1", "workflow-frames"]:
            from little_crew.runtime.node_workflow_media import save_frame

            try:
                return 201, {"frame": save_frame(resolve_out(out_root() / "_workflow_media"), body.get("image"))}
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "workflow-media"]:
            from little_crew.runtime.node_workflow_media import MEDIA_NAME

            if not MEDIA_NAME.fullmatch(parts[2]):
                return 404, {"error": "没有这个工作流产物"}
            return self.handlers.artifact_file(str(resolve_out(out_root() / "_workflow_media")), parts[2])

        if method == "POST" and parts == ["v1", "compile"]:
            out = self.handlers.compile(body,
                                        compile_impl=self._compile_impl)
            # 编译失败 -> 400（**客户端给了编不过的 IR**，不是服务器故障）
            return (200 if out.get("ok") else 400), out

        if method == "POST" and parts == ["v1", "shot"]:
            from little_crew.models.http_image import IMAGE_SELECTION, local_image_backend

            model = body.get("model")
            selection = re.fullmatch(IMAGE_SELECTION, model) if isinstance(model, str) else None
            if model not in (None, "", "z-image-turbo") and selection is None:
                return 400, {"error": "请选择设置中登记的出图模型。"}
            try:
                be = local_image_backend(selection[1], selection[2] or "") if selection else local_image_backend()
            except ValueError as exc:
                return 400, {"error": str(exc)}
            try:
                return 200, self.handlers.shot(
                    body, backend=be, render=bool(body.get("render")))
            except ValueError as e:
                return 400, {"error": str(e)}

        if method == "POST" and parts == ["v1", "episode"]:
            # **同步**校验"客户端能自己发现"的错误，再开后台任务：
            #   · 缺 script      -> 400（否则后台失败，客户端拿着 runId 干等）
            #   · out 越界       -> 400（审计 M-25；绝不能在任意目录建目录）
            #   · episodeId 非法 -> 400（它会进 shotId 与检查点）
            #   · 换集进老目录   -> 400（审计 H-4 的同一类；显式 allowReuse 才放行）
            if not str(body.get("script") or "").strip():
                return 400, {"error": "请求体缺少 `script`"}
            ep_id = str(body.get("episodeId") or "API")
            if not _EPISODE_ID.match(ep_id):
                return 400, {"error": (f"episodeId 非法：{ep_id!r}"
                                       "（只允许字母数字与 _-，1~32 字符）")}
            # 计划画布（2026-11-24）：带上 plan = "按计划跑"。
            # 校验在这里做完 —— 关掉了别人还需要的产物生产者，必须**开跑前**就拒绝，
            # 而不是跑一半才发现（那正是计划画布要消灭的失败形态）。
            plan_payload: Any = None
            if body.get("plan") is not None:
                from little_crew.runtime.canvas_plan import body_from_plan, validate_plan

                patch, plan_errors = validate_plan(body.get("plan"))
                if plan_errors:
                    return 400, {"error": "计划不可执行：" + "；".join(plan_errors)}
                body = {**body, **body_from_plan(patch)}
                plan_payload = body.get("plan")
            # 项目级参数（P0，2026-11-24）：schema 在 contracts/role_params.json，
            # 校验后翻译成请求字段；显式请求体里的同名字段优先（不被默认值覆盖）。
            if body.get("params") is not None:
                from little_crew.runtime.role_params import (
                    crew_defaults as _params_crew,
                    to_episode_body as _params_body,
                    validate as _params_validate,
                )

                _clean, _param_errors = _params_validate(body.get("params"))
                if _param_errors:
                    return 400, {"error": "参数不可用：" + "；".join(_param_errors)}
                # 项目级文本温度 → 所有可配置文本岗位的 crewLlm 默认值；
                # 单个岗位显式设置的 crewLlm 优先（不被默认值覆盖）。
                _crew_patch = _params_crew(_clean)
                _existing_crew = {str(k): dict(v) for k, v in (body.get("crewLlm") or {}).items()
                                  if isinstance(v, dict)}
                if _crew_patch:
                    _merged_crew = {**_existing_crew}
                    for _role, _values in _crew_patch.items():
                        _merged_crew[_role] = {**_values, **(_existing_crew.get(_role) or {})}
                    body["crewLlm"] = _merged_crew
                body = {**_params_body(_clean), **body, "params": _clean}
            try:
                from little_crew.runtime.role_overrides import parse_role_settings

                parse_role_settings(body.get("crewLlm"))
                _episode_media(body)
                target = resolve_out(body.get("out"))
                episode_series_dir(body)
                # 按阶段续跑（2026-11-24）：显式要 `from` 却没检查点/输入不一致时
                # 必须在**开跑前** 400 —— 否则客户端以为"只重跑受影响段"，
                # 实际却整条链路重算，费用和等待都翻倍。
                _from_req = str(body.get("from") or "").strip()
                if _from_req:
                    from little_crew.runtime import stage_checkpoint as _sc_req
                    from little_crew.runtime.stage_resume import (
                        checkpoint_options as _cp_req,
                        inputs_for as _in_req,
                        payload as _pl_req,
                    )

                    if _from_req not in _sc_req.STAGES:
                        raise ValueError(
                            f"from 必须是 {list(_sc_req.STAGES)} 之一，收到 {_from_req!r}")
                    _chk_req = _pl_req(
                        target, _from_req,
                        inputs=_in_req(episode_id=ep_id,
                                       script=str(body.get("script") or ""),
                                       options=_cp_req(body)))
                    if not _chk_req.get("resume"):
                        raise ValueError(
                            f"无法从 {_from_req} 续跑：{_chk_req.get('reason')}"
                            "（去掉 from 可完整重跑）")
            except (TypeError, ValueError) as e:
                return 400, {"error": str(e)}
            try:
                run = self.runs.create("episode", workdir=target, episode_id=ep_id,
                                       allow_reuse=body.get("allowReuse") is True)
            except WorkdirBusy as exc:
                return 409, {"error": str(exc)}
            except ValueError as exc:
                return 400, {"error": str(exc)}
            if plan_payload is not None:
                # 计划落盘：跑完的交付目录里能对账"当初是按哪份计划跑的"
                try:
                    (target / "plan.json").write_text(
                        json.dumps({"kind": "canvas.plan.used", "plan": plan_payload},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
                except OSError:
                    pass
            # 原始请求落盘（2026-11-24）：人工打回后要用**同一份请求**重开一个运行。
            # 不存它，"暂停 -> 打回"就只能靠调用方重新拼参数，而拼错是静默的。
            # ⚠️ **按 runId 存**：工作目录会被同一集重跑/重开复用，只存一份
            # `run.request.json` 会被后来者覆盖，导致打回旧 run 时重放新请求。
            try:
                base = {k: v for k, v in body.items() if k != "rework"}
                payload = json.dumps(base, ensure_ascii=False, indent=2)
                runs_dir = target / "runs"
                runs_dir.mkdir(parents=True, exist_ok=True)
                (runs_dir / f"{run.run_id}.request.json").write_text(
                    payload, encoding="utf-8")
                # 兼容旧路径（已有工具/测试按这个位置找）
                (target / "run.request.json").write_text(payload, encoding="utf-8")
            except (OSError, TypeError):
                pass
            # 直接传函数（返回值会被 `start` 当作结果）——
            # 不要用 lambda 包一层去赋值 `run.result`，那会绕过异常处理机制。
            self.runs.start(run, lambda r: self.handlers.episode(body, r))
            return 202, {"runId": run.run_id, "state": run.state}

        if method == "POST" and parts == ["v1", "plan"]:
            from little_crew.runtime.canvas_plan import build_plan
            from little_crew.runtime.role_params import (
                to_episode_body as _params_body,
                validate as _params_validate,
            )

            _clean_params: dict[str, Any] = {}
            if body.get("params") is not None:
                _clean_params, _param_errors = _params_validate(body.get("params"))
                if _param_errors:
                    return 400, {"error": "参数不可用：" + "；".join(_param_errors)}

            try:
                plan = build_plan(
                    episode_id=str(body.get("episodeId") or ""),
                    script=str(body.get("script") or ""),
                    profile=str(body.get("crewProfile") or "standard"),
                    crew_add=body.get("crewAdd") or (),
                    crew_remove=body.get("crewRemove") or (),
                    commercial=bool(body.get("commercial")),
                    options={k: bool(body.get(k)) for k in (
                        "cover", "visionReview", "voice", "lipsync",
                        "charSheets", "sceneConcepts")})
            except (TypeError, ValueError) as exc:
                return 400, {"error": str(exc)}
            plan["params"] = _clean_params
            plan["paramsApplied"] = _params_body(_clean_params)
            return 200, plan

        if method == "GET" and parts == ["v1", "params", "schema"]:
            from little_crew.runtime.role_params import schema as _params_schema

            return 200, {"kind": "role.params", **_params_schema()}

        # ---- A/B：双计划对比 + 双运行编排（2026-11-24）----
        if method == "POST" and parts == ["v1", "compare"]:
            from uuid import uuid4

            from little_crew.runtime.canvas_plan import build_plan as _build_plan
            from little_crew.runtime.compare import diff_plans as _diff_plans
            from little_crew.runtime.role_params import (
                to_episode_body as _cmp_body,
                validate as _cmp_validate,
            )

            _script = str(body.get("script") or "").strip()
            if not _script:
                return 400, {"error": "请求体缺少 `script`"}
            _ep = str(body.get("episodeId") or "API")
            if not _EPISODE_ID.match(_ep):
                return 400, {"error": f"episodeId 非法：{_ep!r}"}
            _pa, _pa_err = _cmp_validate(body.get("paramsA"))
            _pb, _pb_err = _cmp_validate(body.get("paramsB"))
            if _pa_err or _pb_err:
                return 400, {"error": "参数不可用：" + "；".join(list(_pa_err) + list(_pb_err))}

            def _mk_plan(_params: Any) -> Any:
                _plan = _build_plan(
                    episode_id=_ep, script=_script,
                    profile=str(body.get("crewProfile") or "standard"),
                    crew_add=body.get("crewAdd") or (),
                    crew_remove=body.get("crewRemove") or (),
                    commercial=bool(body.get("commercial")),
                    options={k: bool(_params.get(k)) for k in (
                        "cover", "visionReview", "voice", "lipsync",
                        "charSheets", "sceneConcepts")})
                _plan["params"] = _params
                _plan["paramsApplied"] = _cmp_body(_params)
                return _plan

            _plan_a, _plan_b = _mk_plan(_pa), _mk_plan(_pb)
            _diff = _diff_plans(_plan_a, _plan_b)
            _gid = uuid4().hex[:8]
            if bool(body.get("planOnly")):
                return 200, {"kind": "compare.plan", "groupId": _gid,
                             "plans": {"a": _plan_a, "b": _plan_b},
                             "params": {"a": _pa, "b": _pb},
                             "planDiff": _diff}

            try:
                _base = safe_out(str(body.get("out")
                                     or f"outputs/compare/{_gid}"))
            except (TypeError, ValueError) as exc:
                return 400, {"error": str(exc)}
            _dirs = {"a": _base / "A", "b": _base / "B"}
            for _d in _dirs.values():
                _d.mkdir(parents=True, exist_ok=True)
            _bodies: dict[str, dict[str, Any]] = {}
            for _side, _params, _out in (("a", _pa, _dirs["a"]),
                                         ("b", _pb, _dirs["b"])):
                _req = {k: v for k, v in body.items()
                        if k not in ("paramsA", "paramsB", "planOnly", "plan")}
                _req.update({"params": _params, "out": str(_out), "episodeId": _ep,
                             "allowReuse": True})
                _bodies[_side] = _req
            _runs: dict[str, Any] = {}
            try:
                for _side in ("a", "b"):
                    _runs[_side] = self.runs.create(
                        "episode", workdir=_dirs[_side], episode_id=_ep,
                        allow_reuse=True)
            except WorkdirBusy as exc:
                return 409, {"error": str(exc)}
            except ValueError as exc:
                return 400, {"error": str(exc)}
            for _side in ("a", "b"):
                _req = _bodies[_side]
                self.runs.start(_runs[_side],
                                lambda r, _x=_req: self.handlers.episode(_x, r))
            _group = {"groupId": _gid, "createdAt": time.time(),
                      "episodeId": _ep,
                      "params": {"a": _pa, "b": _pb},
                      "planDiff": _diff, "baseDir": str(_base),
                      "runs": {k: v.run_id for k, v in _runs.items()},
                      "chosen": ""}
            with self._compare_lock:
                self.compares[_gid] = _group
            return 202, {"kind": "compare.group", "groupId": _gid,
                         "runs": _group["runs"], "params": _group["params"],
                         "planDiff": _diff}

        if method == "GET" and parts == ["v1", "compare"]:
            with self._compare_lock:
                _items = [{"groupId": g.get("groupId"), "createdAt": g.get("createdAt"),
                           "episodeId": g.get("episodeId"),
                           "runs": g.get("runs"), "chosen": g.get("chosen")}
                          for g in self.compares.values()]
            return 200, {"groups": sorted(_items, key=lambda x: x.get("createdAt") or 0,
                                          reverse=True)}

        if (method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "compare"]):
            _group = self.compares.get(str(parts[2]))
            if _group is None:
                return 404, {"error": f"未知对比组 {parts[2]!r}"}
            _sides: dict[str, Any] = {}
            for _side, _rid in (_group.get("runs") or {}).items():
                _run = self.runs.get(_rid)
                if _run is None:
                    _sides[_side] = {"runId": _rid, "state": "unknown",
                                     "error": "运行记录不存在（服务重启过？）"}
                    continue
                _res = dict(_run.result or {})
                _artifacts: list[Any] = []
                try:
                    _listing = self.handlers.artifacts(
                        str(_res.get("deliveryDir") or ""))
                    _artifacts = [f.get("name") for f in _listing.get("files") or ()]
                except Exception:                                 # noqa: BLE001
                    _artifacts = []
                _sides[_side] = {
                    "runId": _rid, "state": _run.state, "stage": _run.stage,
                    "error": _run.error,
                    "result": {k: _res.get(k) for k in (
                        "ok", "coverage", "totalSeconds", "wallSeconds",
                        "rendered", "plannedShots", "cacheHits") if k in _res},
                    "artifacts": _artifacts,
                }
            return 200, {"kind": "compare.group", **_group, "sides": _sides}

        if (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "compare"]
                and parts[3] == "promote"):
            _group = self.compares.get(str(parts[2]))
            if _group is None:
                return 404, {"error": f"未知对比组 {parts[2]!r}"}
            _side = str(body.get("side") or "").lower()
            if _side not in ("a", "b"):
                return 400, {"error": "side 必须是 a 或 b"}
            _group["chosen"] = _side
            try:
                (Path(_group["baseDir"]) / "chosen.json").write_text(
                    json.dumps({"kind": "compare.chosen", "groupId": _group["groupId"],
                                "chosen": _side,
                                "runId": (_group.get("runs") or {}).get(_side)},
                               ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
            return 200, {"ok": True, "chosen": _side,
                         "runId": (_group.get("runs") or {}).get(_side)}

        if (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "compare"]
                and parts[3] == "cancel"):
            from little_crew.runtime.progress import request_cancel

            _group = self.compares.get(str(parts[2]))
            if _group is None:
                return 404, {"error": f"未知对比组 {parts[2]!r}"}
            _side = str(body.get("side") or "").lower()
            if _side not in ("a", "b"):
                return 400, {"error": "side 必须是 a 或 b"}
            _rid = (_group.get("runs") or {}).get(_side) or ""
            _run = self.runs.get(_rid)
            if _run is None:
                return 404, {"error": f"未知 runId {_rid!r}"}
            _wd = self.runs.workdir(_rid)
            if _wd is None:
                return 409, {"error": "该运行已结束，不能取消"}
            request_cancel(_wd, "A/B 对比：取消该版")
            return 200, {"ok": True, "cancelled": True, "runId": _rid}

        if (method == "GET" and len(parts) == 4 and parts[:2] == ["v1", "runs"]
                and parts[3] == "graph"):
            from little_crew.runtime.pipeline_graph import build_graph
            from little_crew.runtime.progress import (pause_effective,
                                                      pause_requested)

            r = self.runs.get(parts[2])
            if r is None:
                return 404, {"error": f"未知 runId {parts[2]!r}"}
            wd = self.runs.workdir(r.run_id)
            graph = build_graph(roster=None, workdir=wd,
                                episode_id=str((r.result or {}).get("episodeId") or ""))
            # 镜头清单（2026-11-24）：前端打回要能选"只重算哪几镜"。
            # 来源是交付清单 `episode.master.json` 的 `shots`；运行中还没写就返回空。
            _shots: list[dict[str, str]] = []
            try:
                if wd is not None:
                    _man = wd / "delivery" / "episode.master.json"
                    if _man.is_file():
                        _mj = json.loads(_man.read_text(encoding="utf-8")) or {}
                        for _s in (_mj.get("shots") or ()):
                            if not isinstance(_s, dict):
                                continue
                            _sid = str(_s.get("shotId") or _s.get("shot_id")
                                       or _s.get("id") or "")
                            if _sid:
                                _shots.append({"id": _sid,
                                               "title": str(_s.get("title") or _sid)})
            except (OSError, json.JSONDecodeError, TypeError):
                _shots = []
            return 200, {"graph": graph, "view": "position",
                         "paused": bool(wd and pause_effective(wd)),
                         "pauseRequested": bool(wd and pause_requested(wd)),
                         "shots": _shots,
                         "state": r.state, "stage": r.stage}

        if (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "runs"]
                and parts[3] in ("pause", "resume")):
            from little_crew.runtime.progress import (pause_requested,
                                                      request_pause,
                                                      request_resume)

            r = self.runs.get(parts[2])
            if r is None:
                return 404, {"error": f"未知 runId {parts[2]!r}"}
            if r.state not in (RunState.PENDING, RunState.RUNNING):
                return 409, {"error": "该任务已结束，不能暂停/继续"}
            wd = self.runs.workdir(r.run_id)
            if wd is None:
                return 409, {"error": "找不到该任务的工作目录"}
            if parts[3] == "pause":
                request_pause(wd, "来自 API 的人工暂停")
                r.emit("人工暂停请求", note="将在下一个阶段边界停住")
            else:
                request_resume(wd)
                r.emit("人工继续", note="若在等待中则立即继续")
            from little_crew.runtime.progress import pause_effective as _pe

            return 200, {"ok": True,
                         "pauseRequested": pause_requested(wd),
                         "paused": bool(_pe(wd))}

        # 人工打回（2026-11-24）：暂停之后，指定某个产物/职位"重做"。
        # 做法：写 REWORK 标记 -> 暂停中的运行在阶段边界停下 -> 用**落盘的原始请求**
        # + 新随机数在同一工作目录重开一个运行。不做原地回退（会绕开门禁/检查点语义）。
        if (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "runs"]
                and parts[3] == "rework"):
            from little_crew.runtime.canvas_plan import stage_for_artifacts
            from little_crew.runtime.progress import (clear_rework, pause_requested,
                                                      write_rework)

            r = self.runs.get(parts[2])
            if r is None:
                return 404, {"error": f"未知 runId {parts[2]!r}"}
            if r.state not in (RunState.PENDING, RunState.RUNNING):
                return 409, {"error": "该任务已结束，不能打回"}
            wd = self.runs.workdir(r.run_id)
            if wd is None:
                return 409, {"error": "找不到该任务的工作目录"}
            if not pause_requested(wd):
                return 409, {"error": "请先暂停任务，再在运行图上打回（暂停发生在上一个阶段边界）"}
            artifacts = [str(a) for a in (body.get("artifacts") or ()) if str(a)]
            roles = [str(x) for x in (body.get("roles") or ()) if str(x)]
            shots = [str(x) for x in (body.get("shots") or ()) if str(x)]
            if not artifacts and not roles and not shots:
                return 400, {"error": "要打回哪个产物/职位/镜头？请给 artifacts、roles 或 shots"}
            # ⚠️ 按 runId 找原始请求：工作目录会被复用，只存一份会被后来者覆盖。
            request_file = wd / "runs" / f"{r.run_id}.request.json"
            if not request_file.is_file():
                request_file = wd / "run.request.json"       # 兼容老路径
            if not request_file.is_file():
                return 409, {"error": "该任务没有保存原始请求，无法自动重开；请重新提交一集"}
            try:
                original = json.loads(request_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                return 409, {"error": "原始请求损坏，无法重开；请重新提交一集"}
            if not isinstance(original, dict):
                return 409, {"error": "原始请求格式不对，无法重开"}
            # 能只重跑受影响段吗？看上一轮有没有留下该阶段之前的检查点。
            from little_crew.runtime.stage_resume import (
                checkpoint_options as _cp_opts,
                checkpoint_stage as _ck_stage,
                inputs_for as _ck_inputs2,
                payload as _ck_payload2,
            )

            _canvas_stage = stage_for_artifacts(artifacts, roles)
            _cp_stage = _ck_stage(_canvas_stage)
            _ckinfo = _ck_payload2(
                wd, _cp_stage,
                inputs=_ck_inputs2(episode_id=str(original.get("episodeId") or "API"),
                                   script=str(original.get("script") or ""),
                                   options=_cp_opts(original)))
            _resumed = bool(_ckinfo.get("resume"))
            rework = {
                "kind": "episode.rework",
                "artifacts": artifacts,
                "roles": roles,
                "shots": shots,
                "note": str(body.get("note") or "")[:500],
                "stage": _canvas_stage,
                "checkpointStage": _cp_stage,
                "resumed": _resumed,
                "reuse": list(_ckinfo.get("reuse") or ()),
                "recompute": list(_ckinfo.get("recompute") or ()),
                "nonce": int(time.time() * 1000) % 1_000_000,
                "requestedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
            }
            write_rework(wd, rework)
            # 等暂停中的运行在边界停下（正常 <1s；慢阶段给 60s 上限）
            _wait_s = float(os.environ.get("LITTLE_CREW_REWORK_WAIT") or 60.0)
            deadline = time.time() + _wait_s
            while time.time() < deadline:
                cur = self.runs.get(r.run_id)
                if cur is not None and cur.state in RunState.TERMINAL:
                    break
                time.sleep(0.2)
            cur = self.runs.get(r.run_id)
            if cur is not None and cur.state not in RunState.TERMINAL:
                # 等不到边界就把标记撤掉 —— 否则会留下"标记在、运行已结束"的死状态，
                # 用户再点打回只会得到"任务已结束，不能打回"。
                clear_rework(wd)
                return 409, {"error": f"任务未能在 {_wait_s:.0f} 秒内停在阶段边界，"
                                     "已撤销本次打回标记；请等阶段边界后再试"}
            rebody = {**original, "rework": rework, "allowReuse": True}
            if _resumed:
                rebody["from"] = _cp_stage
            # 版本留痕（2026-11-24）：打回会在同一目录覆盖 delivery/。用**硬链接**
            # 把上一版拷到 revisions/<时间>/（同盘零拷贝）；硬链接不可用就只记
            # 文件清单 —— 绝不为了"留证"把几百 MB 视频真拷一遍。
            revision = ""
            try:
                delivery = wd / "delivery"
                if delivery.is_dir() and any(delivery.iterdir()):
                    rev = wd / "revisions" / time.strftime("%Y%m%d-%H%M%S")
                    rev.mkdir(parents=True, exist_ok=True)
                    import shutil as _shutil

                    try:
                        _shutil.copytree(delivery, rev / "delivery",
                                         copy_function=os.link)
                    except Exception:                       # noqa: BLE001
                        files = sorted(str(p.relative_to(delivery))
                                       for p in delivery.rglob("*") if p.is_file())
                        (rev / "filelist.json").write_text(
                            json.dumps({"files": files}, ensure_ascii=False,
                                       indent=2), encoding="utf-8")
                    (rev / "meta.json").write_text(json.dumps(
                        {"kind": "revision", "runId": r.run_id, "rework": rework},
                        ensure_ascii=False, indent=2), encoding="utf-8")
                    revision = str(rev)
            except Exception:                               # noqa: BLE001
                pass
            try:
                new_run = self.runs.create(
                    "episode", workdir=wd,
                    episode_id=str(rebody.get("episodeId") or "API"),
                    allow_reuse=True)
            except WorkdirBusy as exc:
                return 409, {"error": str(exc)}
            except ValueError as exc:
                return 400, {"error": str(exc)}
            self.runs.start(new_run, lambda rr: self.handlers.episode(rebody, rr))
            try:
                new_run.emit("人工打回",
                             note=rework["note"] or "无备注",
                             target="、".join(shots or roles or artifacts),
                             scope=("只重跑受影响段" if _resumed else "完整重跑"))
            except Exception:                               # noqa: BLE001
                pass
            return 200, {"ok": True, "runId": new_run.run_id,
                         "previousRunId": r.run_id,
                         "from": _canvas_stage, "checkpointStage": _cp_stage,
                         "resumed": _resumed,
                         "reusedStages": list(_ckinfo.get("reuse") or ()),
                         "recomputeStages": list(_ckinfo.get("recompute") or ()),
                         "artifacts": artifacts, "roles": roles, "shots": shots,
                         "revision": revision,
                         "note": rework["note"]}

        if method == "GET" and parts == ["v1", "capabilities"]:
            return 200, self.handlers.capabilities()

        if (method == "GET" and len(parts) >= 4 and parts[:2] == ["v1", "runs"]
                and parts[3] == "artifacts"):
            r = self.runs.get(parts[2])
            if r is None:
                return 404, {"error": f"未知 runId {parts[2]!r}"}
            root = str((r.result or {}).get("deliveryDir") or "")
            if len(parts) == 4:
                return 200, self.handlers.artifacts(root)
            return self.handlers.artifact_file(root, unquote("/".join(parts[4:])))

        if method == "GET" and parts == ["v1", "runs"]:
            return 200, {"runs": [r.as_dict() for r in self.runs.all()]}

        if (method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "runs"]):
            r = self.runs.get(parts[2])
            if r is None:
                return 404, {"error": f"未知 runId {parts[2]!r}"}
            payload = dict(r.as_dict())
            # 暂停状态（2026-11-24）：`pauseRequested` 是"请求了"，`paused` 是
            # "runner 真停在边界上等" —— 两者分开，UI 才不会在渲染中途谎报已暂停。
            try:
                from little_crew.runtime.progress import (pause_effective,
                                                          pause_requested)

                wd = self.runs.workdir(r.run_id)
                payload["pauseRequested"] = bool(wd and pause_requested(wd))
                payload["paused"] = bool(wd and pause_effective(wd))
            except Exception:                                 # noqa: BLE001
                payload["pauseRequested"] = False
                payload["paused"] = False
            return 200, payload

        # 静态前端（可选）：**只兜底非 `/v1` 的 GET**。
        # `/v1/nope` 必须继续是 404 JSON，不能被 SPA 回退吞成 index.html。
        if method == "GET" and self.web_root is not None and not (parts and parts[0] == "v1"):
            return self._static(parts)

        return 404, {"error": f"未知路径 {method} {path}"}


class _Handler(BaseHTTPRequestHandler):
    server_version = "LittleCrew/1"
    protocol_version = "HTTP/1.1"

    #: 由 `serve()` 注入
    api: ApiServer

    def log_message(self, fmt: str, *args: Any) -> None:      # noqa: A003
        # 默认实现往 stderr 写，格式与平台日志不一致。压掉，交调用方决定。
        pass

    # ---- 工具 ----

    def _read_body(self) -> dict[str, Any]:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0:
            return {}
        raw = self.rfile.read(n)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ValueError(f"请求体不是合法 JSON：{e}") from e
        if not isinstance(obj, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return obj

    def _send(self, status: int, payload: Any) -> None:
        if isinstance(payload, (bytes, bytearray)):
            data = bytes(payload)
            self.send_response(status)
            path = urlparse(self.path).path
            self.send_header("Content-Type", content_type_for(path))
            if self.api.web_root is not None and not path.startswith("/v1/"):
                # `index.html` 每次都要回源（它引用带哈希的 js）；
                # `assets/` 下的文件名带内容哈希，可以长缓存。
                self.send_header(
                    "Cache-Control",
                    "public, max-age=31536000, immutable"
                    if path.startswith("/assets/") else "no-store")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if self._is_settings_route(urlparse(self.path).path):
            self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    # ---- 方法 ----

    def _authorized(self, path: str) -> bool:
        """可选 token 鉴权（2026-11-12）。

        规则：设了 `LITTLE_CREW_API_TOKEN` 就必须带
        `Authorization: Bearer <token>`；没设则放行（本机默认）。
        `/healthz` **永远放行** —— 探活不该要凭据。
        """
        import os as _os_auth

        want = str(_os_auth.environ.get("LITTLE_CREW_API_TOKEN") or "")
        if not want or path.rstrip("/") == "/healthz":
            return True
        got = str(self.headers.get("Authorization") or "")
        if got.lower().startswith("bearer "):
            got = got[7:].strip()
        return got == want

    @staticmethod
    def _is_settings_route(path: str) -> bool:
        return [part for part in path.split("/") if part][:2] == ["v1", "settings"]

    def _check_settings_request(self, path: str, *, write: bool = False) -> bool:
        previs = [part for part in path.split("/") if part][:2] == ["v1", "previs"]
        if not self._is_settings_route(path) and not previs:
            return True
        from little_crew.api.settings import allow_settings_request
        from little_crew.runtime.previs_http import RENDER_HEADER

        if allow_settings_request(self.server.server_address[0], self.client_address[0], self.headers, write=write,
                                  write_header=RENDER_HEADER if previs else "X-Little-Crew-Settings"):
            return True
        self.close_connection = True
        self._send(403, {"error": "此接口只接受本机同源请求。"})
        return False

    def do_GET(self) -> None:                                 # noqa: N802
        path = urlparse(self.path).path
        if not self._authorized(path):
            return self._send(401, {"error": "缺少或错误的 Authorization"
                                             "（需要 Bearer <LITTLE_CREW_API_TOKEN>）"})
        if not self._check_settings_request(path):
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
        try:
            status, payload = self.api.route("GET", path, {})
        except Exception as e:                                # noqa: BLE001
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        self._send(status, payload)

    def do_POST(self) -> None:                                # noqa: N802
        path = urlparse(self.path).path
        if not self._authorized(path):
            return self._send(401, {"error": "缺少或错误的 Authorization"
                                             "（需要 Bearer <LITTLE_CREW_API_TOKEN>）"})
        if not self._check_settings_request(path, write=True):
            return
        try:
            settings_limit = 1024 * 1024 if path.rstrip("/") == "/v1/settings" else 32768
            if self._is_settings_route(path) and not 0 < int(self.headers.get("Content-Length") or 0) <= settings_limit:
                self.close_connection = True
                return self._send(413, {"error": "设置请求超出允许大小。"})
            limits = {"/v1/workflow": 2 * 1024 * 1024, "/v1/workflow-frames": 9 * 1024 * 1024,
                      "/v1/previs/render": 1024 * 1024, "/v1/previs/preview": 256 * 1024}
            if path.rstrip("/") in limits and not 0 < int(self.headers.get("Content-Length") or 0) <= limits[path.rstrip("/")]:
                self.close_connection = True
                return self._send(413, {"error": "工作流请求超出允许大小。"})
            body = self._read_body()
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        try:
            status, payload = self.api.route("POST", path, body)
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:                                # noqa: BLE001
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        self._send(status, payload)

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
                while sent < len(r.events):
                    msg = json.dumps(r.events[sent], ensure_ascii=False)
                    # SSE 的 `id:` 让浏览器能在重连时自动带 Last-Event-ID
                    self.wfile.write(f"id: {sent + 1}\ndata: {msg}\n\n".encode("utf-8"))
                    self.wfile.flush()
                    sent += 1
                if r.state in RunState.TERMINAL:
                    self.wfile.write(
                        f"data: {json.dumps({'state': r.state}, ensure_ascii=False)}\n\n"
                        .encode("utf-8"))
                    self.wfile.flush()
                    return
                time.sleep(0.3)
        except (BrokenPipeError, ConnectionResetError, OSError):
            # 客户端走了 —— **正常情况，不是错误**。静默退出即可。
            return


def serve(*, host: str = "127.0.0.1", port: int = 8787,
          api: ApiServer | None = None) -> ThreadingHTTPServer:
    """起服务并返回 server 对象（**已在后台线程里 serve**）。

    调用方负责 `server.shutdown()`。
    """
    a = api or ApiServer(host=host, port=port)

    class _H(_Handler):
        pass

    _H.api = a
    httpd = ThreadingHTTPServer((host, port), _H)
    threading.Thread(target=httpd.serve_forever, daemon=True,
                     name="api-serve").start()
    return httpd
