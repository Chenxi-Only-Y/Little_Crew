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

import base64
import json
import os
import re
import shutil
import socket
import threading
import time
import uuid
from hashlib import sha256
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qs, unquote, urlparse

from little_crew.api.web_frontend import content_type_for, read_frontend_file
from little_crew.runtime.run_registry import Run, RunRegistry, RunState, WorkdirBusy

__all__ = ["RunState", "RunRegistry", "ApiServer", "serve"]

#: 集号的合法形状。它会进 shotId、检查点账本与报告 ——
#: 放行任意字符串等于把那三处都交给调用方决定。
_EPISODE_ID = re.compile(r"^[A-Za-z0-9_-]{1,32}$")

_SCRIPT_ARTIFACT_EXTS = frozenset({".html", ".htm", ".svg", ".xml", ".js", ".mjs", ".xhtml"})
_SENSITIVE_DIR_NAMES = frozenset({".git", ".ssh", ".gnupg", ".aws", ".kube", ".docker"})


def _apply_episode_params(body: Mapping[str, Any], *, prevalidated: bool = False) -> tuple[dict[str, Any], list[str]]:
    out = dict(body)
    if out.get("params") is None:
        return out, []
    from little_crew.runtime.role_params import (
        crew_defaults as _params_crew,
        to_episode_body as _params_body,
        validate as _params_validate,
    )

    if prevalidated and isinstance(out.get("params"), Mapping):
        clean = dict(out["params"])
    else:
        clean, errors = _params_validate(out.get("params"))
        if errors:
            return out, list(errors)
    crew_patch = _params_crew(clean)
    existing_crew = {
        str(k): dict(v)
        for k, v in (out.get("crewLlm") or {}).items()
        if isinstance(v, Mapping)
    }
    if crew_patch:
        merged_crew = {**existing_crew}
        for role, values in crew_patch.items():
            merged_crew[role] = {**values, **(existing_crew.get(role) or {})}
        out["crewLlm"] = merged_crew
    elif existing_crew:
        out["crewLlm"] = existing_crew
    return {**_params_body(clean), **out, "params": clean}, []


def _is_sensitive_script_path(raw_path: Path, resolved: Path) -> bool:
    if raw_path.is_symlink() or resolved.name.startswith("."):
        return True
    if any(part.lower() in _SENSITIVE_DIR_NAMES or part.lower().startswith(".env") for part in resolved.parts):
        return True
    from little_crew.config import env_path, repo_root, secrets_path

    protected = [env_path().resolve(), secrets_path().resolve(), (repo_root() / "config").resolve()]
    custom_cfg = str(os.environ.get("LITTLE_CREW_CONFIG_DIR") or "").strip()
    if custom_cfg:
        protected.append(Path(custom_cfg).expanduser().resolve())
    return any(resolved == target or resolved.is_relative_to(target) for target in protected)


def run_state_dir() -> Path:
    return Path(os.environ.get("LITTLE_CREW_RUNS_DIR") or "outputs/.api-runs")


def workbench_identity() -> str:
    """Identify the local service data so desktop clients can safely reuse it."""
    from little_crew.config import env_path
    from little_crew.models.custom_providers import resolve_path

    paths = (env_path(), resolve_path(), run_state_dir(), out_root())
    values = [os.path.normcase(str(path.expanduser().resolve())) for path in paths]
    return sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()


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


def safe_out(raw: Any) -> Path:
    """把请求体里的 `out` 变成**根目录之内**的真实路径并建目录；越界就拒。

    ## 为什么必须有（2026-10-23 审计 M-25）

    原来是：

        out = Path(str(body.get("out") or "outputs/api"))
        out.mkdir(parents=True, exist_ok=True)

    于是请求体里的 `out` 可以是**绝对路径**（`C:\\Windows\\...`）或含 `..`
    的相对路径（`../../.ssh`）—— `mkdir(parents=True)` 会照单创建，
    而它随后成为整集的**工作目录**（产物、缓存、检查点、报告全写进去）。
    HTTP 请求经过来源检查，输出路径仍由运行时独立校验。

    判据与 `runtime.studio._static` 一致：`resolve()` 之后必须 `relative_to(root)`。
    相对路径仍按**进程 cwd** 解析（保持既有调用方的行为不变），
    只是解析完必须落在根目录里 —— 这才是把 `..` 夹住的地方。
    """
    target = resolve_out(raw)
    target.mkdir(parents=True, exist_ok=True)
    return target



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

        # "在链路" = 默认单集流水线会真正调用的职位。
        # 2026-11-24 第一批职业合并后：白模预演/封面/场记的实现归合并职位
        # （storyboard_artist / post_production / review_board），不再单算职位；
        # 现默认 15 个职位全部在链路（各自都有绑定实现）。
        from little_crew.agent.roles.core_crew import PLUGIN as _CORE_PLUGIN

        in_chain = {a.agent_id for a in DEFAULT_ROSTER
                    if a.agent_id in _CORE_PLUGIN.implementations}
        return {
            "platform": "little-crew",
            "roster": len(DEFAULT_ROSTER),
            "inChain": len([a for a in DEFAULT_ROSTER
                            if a.agent_id in in_chain]),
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
                    "POST /v1/settings/test", "GET /v1/providers",
                    "POST /v1/providers", "POST /v1/providers/models",
                    "GET /v1/capabilities", "GET /healthz"],
        }

    def shot(self, body: Mapping[str, Any], *, backend: Any = None,
             render: bool = False) -> dict[str, Any]:
        """单镜：**先编译**（IR 出口），`render=true` 时再提交渲染。

        为什么先编译：编译会做校验（提示词为空、缺首帧等）并给出内容哈希；
        跳过编译直接提交，错误只能在远端报出来（而且没有哈希可审计）。
        """
        from little_crew.compiler.exits import HttpImageCompiler
        from little_crew.ir.image_request import image_request_ir, validate_prop_bindings

        ir = body.get("ir")
        if not isinstance(ir, Mapping):
            prompt = str(body.get("prompt") or "").strip()
            if not prompt:
                raise ValueError("请求体缺少 `ir` 或 `prompt`")
            ir = image_request_ir(body)
        from little_crew.runtime.node_workflow_media import media_path, render_references

        reference_images = []
        references = render_references(body)
        validate_prop_bindings(ir, references)
        if references:
            template = getattr(backend, "body_template", None) or ""
            accepts_multiple = "{reference_images}" in template
            accepts_single = "{reference_image}" in template
            required = bool(body.get("referenceImage") or body.get("referenceImages") or body.get("requireReferenceImages"))
            if required and not (accepts_single or accepts_multiple):
                raise ValueError("当前出图模型不支持参考图，请切换到支持图生图的模型")
            if required and len(references) > 1 and not accepts_multiple:
                raise ValueError("当前出图模型只支持一张参考图，请切换到支持多图的模型")
            if accepts_multiple or accepts_single:
                media_root = resolve_out(out_root() / "_workflow_media")
                for reference in references if accepts_multiple else references[:1]:
                    path = media_path(media_root, reference)
                    reference_images.append("data:image/png;base64," + base64.b64encode(path.read_bytes()).decode("ascii"))
        out = HttpImageCompiler().compile(ir, backend, reference_image=reference_images[0] if reference_images else None,
                                          reference_images=reference_images,
                                          seed=int(body["seed"]) if body.get("seed") is not None else None)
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
        sess = RenderSession(ch, None)
        o = sess.render_http(out.params, backend=backend, job_id=str(body.get("shotId") or "api-shot"))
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

    def artifact_path(self, root: str, name: str):
        """校验并解析交付文件路径。**路径穿越必须挡住**（只允许单层文件名或概念图相对路径）。"""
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
        return 200, f

    def artifact_file(self, root: str, name: str):
        """读一个交付文件（字节返回，用于直接路由调用与兼容接口）。"""
        status, target = self.artifact_path(root, name)
        if status != 200:
            return status, target
        try:
            return 200, target.read_bytes()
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
        「包括密钥，只该用在本机排查里」。接口始终返回打码后的值。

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
                runner.rework_attempt = max(1, _nonce)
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
        try:
            res = runner.run(source, limit=limit,
                             on_progress=lambda *a, **k: run.emit("渲染中"))
        except Exception as _exc_run:
            from little_crew.runtime.episode import StopRequested as _Stop
            if not isinstance(_exc_run, _Stop):
                raise
            from little_crew.runtime.partial_report import write_partial as _write_partial

            _pth = _write_partial(out, episode_id=str(body.get("episodeId") or ""),
                                  title=str(body.get("title") or ""),
                                  stage=getattr(runner, "stage", ""),
                                  reason=str(_exc_run),
                                  trace=getattr(runner, "trace", {}),
                                  started_at=getattr(runner, "_t0", None))
            run.emit("已中断", reason=str(_exc_run), partialReport=str(_pth))
            return {"ok": False, "interrupted": True, "cancelled": True,
                    "reason": str(_exc_run) or "用户中断", "partialReport": str(_pth),
                    "stage": getattr(runner, "stage", "")}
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
        self._engine_controls = self.engine_workflows.controls
        from little_crew.runtime.director_harness import DirectorHarness
        from little_crew.runtime.director_session import DirectorSessions

        self.director = DirectorHarness(Path(_rd) / "director-confirmations.jsonl", self.runs,
                                        episode_series_dir, self.route, self._engine_controls)
        self.director_sessions = DirectorSessions(Path(_rd), self.director, episode_series_dir)
        self._backup_lock = threading.Lock()
        self._backup_downloads = {}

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
        parts = [p for p in path.split("/") if p]

        if method == "GET" and parts == ["healthz"]:
            health = self.handlers.healthz()
            if self.workbench_id:
                health["workbenchIdentity"] = self.workbench_id
            return 200, health

        if method == "POST" and parts == ["v1", "script-file", "read"]:
            try:
                raw = body.get("path")
                if not isinstance(raw, str) or not raw.strip() or "\x00" in raw:
                    raise ValueError("请填写剧本文件路径")
                raw_path = Path(raw).expanduser()
                if not raw_path.is_absolute():
                    raise ValueError("剧本文件必须是绝对路径")
                path = raw_path.resolve()
                if _is_sensitive_script_path(raw_path, path):
                    return 403, {"error": "拒绝读取敏感路径或配置文件"}
                if path.suffix.lower() not in {".txt", ".md", ".text"} or not path.is_file():
                    raise ValueError("请选择 TXT 或 Markdown 剧本文件")
                if path.stat().st_size > 2 * 1024 * 1024:
                    raise ValueError("剧本文件不能超过 2 MB")
                text = path.read_text(encoding="utf-8", errors="replace")
                return 200, {"path": str(path), "text": text}
            except (OSError, ValueError) as exc:
                return 400, {"error": str(exc)}

        if parts == ["v1", "workspaces", "prepare"] or parts == ["v1", "workspaces", "collect"] or parts == ["v1", "workspaces", "rename"]:
            from little_crew.runtime import workspace_folders

            try:
                if method != "POST":
                    return 405, {"error": "只支持 POST"}
                if parts[-1] == "prepare":
                    return 200, workspace_folders.prepare(body.get("root"), body.get("season"), body.get("episode", ""))
                if parts[-1] == "rename":
                    return 200, workspace_folders.rename(body.get("root"), body.get("oldSeason"), body.get("newSeason"),
                                                         body.get("oldEpisode", ""), body.get("newEpisode", ""))
                return 200, workspace_folders.collect(body.get("root"), body.get("season"), body.get("episode"),
                                                      body.get("entries"), resolve_out(out_root() / "_workflow_media"))
            except (OSError, ValueError) as exc:
                return 400, {"error": str(exc)}

        if parts[:2] == ["v1", "series-assets"]:
            from little_crew.runtime import series_assets

            try:
                if method == "GET" and (len(parts) in (3, 4) or len(parts) == 5 and parts[4] == "project.blend"):
                    series_dir = episode_series_dir({"seriesKey": parts[2]})
                    if len(parts) == 3:
                        return 200, series_assets.list_assets(series_dir, resolve_out(out_root() / "_workflow_media"))
                    if len(parts) == 5:
                        project = series_assets.project_file(series_dir, parts[3], resolve_out(out_root() / "_previs_projects"))
                        return (200, project.read_bytes()) if project else (404, {"error": "白模工程已移除或文件不可用"})
                    value = series_assets.document(series_dir, parts[3])
                    return (200, {"value": value}) if value is not None else (404, {"error": "文档已移除"})
                if method == "POST" and len(parts) == 2:
                    if not body.get("seriesKey"):
                        raise ValueError("请先打开小说项目")
                    series_dir = episode_series_dir(body)
                    if "removeId" in body:
                        series_assets.remove(series_dir, body["removeId"])
                    elif "renameId" in body:
                        series_assets.rename(series_dir, body["renameId"], body.get("title"))
                    else:
                        series_assets.archive(series_dir, resolve_out(out_root() / "_workflow_media"),
                                              body.get("episode"), body.get("entries"))
                    return 200, {"ok": True}
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if (method == "GET" and len(parts) in (3, 4) and parts[:2] == ["v1", "series-characters"]
                and (len(parts) == 3 or parts[3] == "references")
                or method == "POST" and parts == ["v1", "series-characters"]):
            from little_crew.runtime import series_characters

            series_key = parts[2] if method == "GET" else body.get("seriesKey")
            if not series_key:
                raise ValueError("请先打开小说项目")
            series_dir = episode_series_dir({"seriesKey": series_key})
            media_root = resolve_out(out_root() / "_workflow_media")
            if method == "GET":
                return 200, {"assets": series_characters.list_assets(series_dir, media_root, include_removed=len(parts) == 4)}
            if "preferredId" in body:
                series_characters.set_preferred(series_dir, media_root, body["preferredId"])
                return 200, {"ok": True}
            return 201, {"asset": series_characters.save_asset(series_dir, media_root, body)}

        if method == "POST" and parts == ["v1", "previs", "preview"]:
            from little_crew.runtime import series_assets
            from little_crew.runtime.workflow_previs import render_preview

            series_dir = episode_series_dir(body) if body.get("seriesKey") else None
            media_root = resolve_out(out_root() / "_workflow_media")
            result = render_preview(body, media_root)
            if series_dir:
                series_assets.archive(series_dir, media_root, body.get("episode"),
                                      [{"title": f"白模预演 · {result['shotId']}", "type": "previs.preview", "value": result}], auto=True)
            return 200, result

        if method == "POST" and parts == ["v1", "previs", "project"]:
            from little_crew.runtime import series_assets
            from little_crew.runtime.workflow_previs import create_and_open_project

            series_dir = episode_series_dir(body) if body.get("seriesKey") else None
            project_root = resolve_out(out_root() / "_previs_projects")
            result = create_and_open_project(body, project_root)
            if series_dir:
                series_assets.archive(series_dir, resolve_out(out_root() / "_workflow_media"), body.get("episode"),
                                      [{"title": "白模 Blender 工程", "type": "previs.project", "value": result}],
                                      project_root=project_root, auto=True)
            return 200, result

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
            from little_crew.runtime.canvas_models import canvas_media_choices, canvas_vision_choices, image_model_choices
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
                for spec in positions()], "textModels": model_choices(), "imageServices": image_service_choices(),
                "canvasImageModels": image_model_choices(), "canvasMediaModels": canvas_media_choices(),
                "canvasVisionModels": canvas_vision_choices()}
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

        if parts[:2] == ["v1", "providers"]:
            from little_crew.api.provider_settings import probe_models, read_providers, save_provider

            if len(parts) == 2 and method == "GET":
                return 200, read_providers()
            if len(parts) == 2 and method == "POST":
                return 200, save_provider(body)
            if parts[2:] == ["models"] and method == "POST":
                return 200, probe_models(body)

        if method == "GET" and parts == ["v1", "env"]:
            return 200, self.handlers.env(body)

        if method == "POST" and parts == ["v1", "engine-plan"]:
            from little_crew.runtime.engine_canvas import build_engine_plan

            try:
                return 200, build_engine_plan(body)
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if method == "POST" and parts == ["v1", "engine-input-versions"]:
            from little_crew.runtime.engine_canvas import workflow_input_versions

            try:
                return 200, workflow_input_versions(body)
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if method == "POST" and parts == ["v1", "engine-text-artifact"]:
            from little_crew.runtime import workflow_text_artifacts as text_artifacts
            from little_crew.runtime.engine_canvas import build_engine_plan, reconcile_preproduction, reconcile_storyboard
            from little_crew.runtime.node_workflow import _validate_node
            from little_crew.runtime.node_workflow_roles import script_source

            try:
                series_key = body.get("seriesKey")
                if series_key is not None:
                    episode_series_dir({"seriesKey": series_key})
                request, plan = body.get("plan"), None
                if isinstance(request, dict):
                    plan = build_engine_plan(request)
                    if plan["hash"] != body.get("confirmedHash"):
                        raise ValueError("画布已变化，请重新打开产物")
                    node = next((node for node in plan["nodes"] if node["id"] == body.get("nodeId")), None)
                    if not node or node["artifact"] not in text_artifacts.EDITABLE:
                        raise ValueError("这个节点不支持编辑制作文字")
                    scope = {"series": series_key, "episode": plan["episodeId"], "node": node["id"], "type": node["artifact"]}
                else:
                    workflow = body.get("workflow")
                    if not isinstance(workflow, dict) or not isinstance(workflow.get("nodes"), list):
                        raise ValueError("缺少画布计划")
                    node = next((node for node in workflow["nodes"] if isinstance(node, dict)
                                 and node.get("id") == body.get("nodeId")), None)
                    _validate_node(node, {})
                    scope = text_artifacts.workflow_scope(body.get("boardId"), series_key, body.get("episode"), node)
                product = scope["type"]
                root = resolve_out(out_root() / "_engine_cache" / "text_revisions")
                if "directText" in body:
                    if product not in text_artifacts.SCRIPT_TYPES:
                        raise ValueError("该节点不支持直接上传剧本产物")
                    raw_text = body.get("directText")
                    if not isinstance(raw_text, str) or not 0 < len(raw_text.strip()) <= 12000:
                        raise ValueError("直接上传的剧本须为 1–12000 字文本")
                    updated = text_artifacts.script_for_edit(raw_text.strip(), scope["episode"])
                    replan = None
                    if plan and product == "script.final":
                        if "source" in node:
                            revised = {**request, "script": script_source(text_artifacts.restore(product, updated))}
                            revised.pop("shotLayoutBasis", None)
                            next_plan = build_engine_plan(revised)
                            if revised.get("shotLayout"):
                                revised["shotLayoutBasis"] = next_plan["storyboardBasis"]
                            replan = {"request": revised, "plan": next_plan}
                        else:
                            replan = reconcile_preproduction(request, plan, final_script=updated)
                    revision = text_artifacts.write_revision(root, scope, updated, "")
                    return 200, {"revisionId": revision, "value": updated, "replan": replan}
                origin = body.get("revisionId")
                if origin is not None:
                    record = text_artifacts.read_revision(root, scope, origin)
                    value, run_id = record["value"], record["origin"]
                else:
                    ids = body.get("runIds", [])
                    if not isinstance(ids, list) or len(ids) > 25 or any(not isinstance(key, str) for key in ids):
                        raise ValueError("产物来源无效")
                    for run_id in ids:
                        run = self.runs.get(run_id)
                        item = (run.result or {}).get("nodes", {}).get(node["id"], {}) if run and run.kind == "engine-workflow" else {}
                        if (item.get("status") == "ready" and item.get("type") == product and isinstance(item.get("value"), dict)
                                and ("base" not in body or item["value"] == body["base"])):
                            value = item["value"]
                            break
                    else:
                        if product not in text_artifacts.SCRIPT_TYPES:
                            raise ValueError("找不到这份文字的生成记录，请先运行节点生成产物")
                        value = text_artifacts.script_for_edit(body.get("base"), scope["episode"])
                        run_id = ""
                if "changes" not in body and "removeIndices" not in body:
                    return 200, {"fields": text_artifacts.editable_fields_meta(product, value), "runId": run_id}
                updated = text_artifacts.apply_text_edit(
                    product, value, body.get("changes"), remove_indices=body.get("removeIndices")
                )
                replan = None
                if plan and product == "shot.list" and plan.get("shotMode") == "storyboard":
                    replan = reconcile_storyboard(request, plan, {"value": updated})
                elif plan and product == "script.final" and "source" in node:
                    revised = {**request, "script": script_source(text_artifacts.restore(product, updated))}
                    revised.pop("shotLayoutBasis", None)
                    next_plan = build_engine_plan(revised)
                    if revised.get("shotLayout"):
                        revised["shotLayoutBasis"] = next_plan["storyboardBasis"]
                    replan = {"request": revised, "plan": next_plan}
                elif plan and product == "character.sheet":
                    replan = reconcile_preproduction(request, plan, character_sheet=updated)
                revision = text_artifacts.write_revision(root, scope, updated, run_id)
                return 200, {"revisionId": revision, "value": updated, "replan": replan}
            except (OSError, ValueError, TypeError, KeyError) as exc:
                return 400, {"error": str(exc)}

        if parts[:2] == ["v1", "director"] and (parts[2:] == ["session"]
                or len(parts) == 4 and re.fullmatch(r"[a-f0-9]{32}", parts[2])):
            from little_crew.runtime.director_harness import DirectorBlocked
            from little_crew.runtime.director_session import SessionConflict, SessionMissing

            try:
                if method == "POST" and parts[2:] == ["session"]:
                    return (200 if body.get("sessionId") else 201), self.director_sessions.create(body)
                if len(parts) == 4:
                    session_id, operation = parts[2:]
                    if method == "GET" and operation == "state":
                        return 200, self.director_sessions.state(session_id)
                    if method == "GET" and operation == "audit":
                        return 200, self.director_sessions.audit(session_id, max(0, int(body.get("after", 0))))
                    if method == "GET" and operation == "notes":
                        return 200, self.director_sessions.notes(session_id)
                    if method == "POST" and operation == "message":
                        return self.director_sessions.message(session_id, body)
                    if method == "POST" and operation == "confirm":
                        return self.director_sessions.confirm(session_id, body)
                    if method == "POST" and operation == "notes":
                        return 200, self.director_sessions.update_notes(session_id, body)
            except DirectorBlocked as exc:
                return 403, {"error": str(exc)}
            except SessionMissing as exc:
                return 404, {"error": str(exc)}
            except SessionConflict as exc:
                return 409, {"error": str(exc)}
            except ValueError as exc:
                return 400, {"error": str(exc)}
            return 404, {"error": "未知的小导会话操作。"}

        if method == "GET" and parts == ["v1", "director", "models"]:
            from little_crew.runtime.director_dialogue import available_models

            return 200, {"models": available_models()}

        if method == "GET" and len(parts) == 4 and parts[:3] == ["v1", "director", "tasks"]:
            task = self.director.task(parts[3])
            return (200, task) if task else (404, {"error": "找不到小导任务。"})

        if method == "POST" and parts[:2] == ["v1", "director"]:
            try:
                if parts[2:] == ["episodes", "preview"]:
                    from little_crew.agent.episode_showrunner import split_episode_scripts

                    return 200, {"episodes": split_episode_scripts(body.get("script"), body.get("episodeCount"))}
                if parts[2:] == ["propose"]:
                    return 200, self.director.propose(body)
                if parts[2:] == ["model-offer"]:
                    return 200, self.director.model_offer(body)
                if parts[2:] == ["confirm"]:
                    return self.director.apply(body)
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if method == "POST" and parts[:2] == ["v1", "engine-workflow"]:
            if len(parts) == 2:
                return self.engine_workflows.submit(body, director_task=director_task)
            if len(parts) == 4:
                return self.engine_workflows.control(parts[2], parts[3])

        if method == "POST" and parts == ["v1", "workflow"]:
            from little_crew.runtime import series_assets, workflow_text_artifacts as text_artifacts
            from little_crew.runtime.node_workflow import execute_node_workflow

            try:
                series_dir = episode_series_dir(body) if body.get("seriesKey") else None
                media_root = resolve_out(out_root() / "_workflow_media")
                revisions = {}
                if isinstance(body.get("nodes"), list):
                    root = resolve_out(out_root() / "_engine_cache" / "text_revisions")
                    for node in body["nodes"]:
                        if isinstance(node, dict) and node.get("textRevision"):
                            scope = text_artifacts.workflow_scope(body.get("boardId"), body.get("seriesKey"), body.get("episode"), node)
                            revision = text_artifacts.read_revision(root, scope, node["textRevision"])
                            revisions[node["id"]] = text_artifacts.restore(node["output"], revision["value"])
                if revisions and isinstance(body.get("edges"), list):
                    body = {**body, "edges": [edge for edge in body["edges"] if not isinstance(edge, dict)
                                              or not isinstance(edge.get("to"), str) or edge["to"] not in revisions]}
                result = execute_node_workflow(body, media_root=media_root, render_image=self._workflow_image, text_revisions=revisions)
                if series_dir:
                    entries = [{**row, "title": row["type"]} for row in result["nodes"].values() if row["status"] == "ready"]
                    series_assets.archive(series_dir, media_root, body.get("episode"), entries, auto=True)
                return 200, result
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if method == "POST" and parts in (["v1", "reference-search"], ["v1", "reference-search", "image"]):
            from little_crew.runtime import reference_search

            try:
                if len(parts) == 2:
                    return 200, reference_search.search(body.get("query"), body.get("kind", "image"))
                root = resolve_out(out_root() / "_workflow_media")
                return 201, {"frame": reference_search.import_image(root, body.get("image"))}
            except ValueError as exc:
                return 400, {"error": str(exc)}
            except reference_search.ReferenceSearchUnavailable as exc:
                return 502, {"error": str(exc)}

        if method == "POST" and parts == ["v1", "workflow-frames"]:
            from little_crew.runtime.node_workflow_media import save_frame

            try:
                return 201, {"frame": save_frame(resolve_out(out_root() / "_workflow_media"), body.get("image"))}
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if method == "POST" and parts in (["v1", "workflow-videos"], ["v1", "workflow-audio"]) and body.get("timeline") is True:
            from little_crew.runtime.edit_timeline import save_timeline_media
            from little_crew.runtime.video import find_ffmpeg

            kind = "video" if parts[1] == "workflow-videos" else "audio"
            try:
                return 201, save_timeline_media(resolve_out(out_root() / "_workflow_media"), body.get(kind), find_ffmpeg(), kind=kind)
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if method == "POST" and parts == ["v1", "workflow-videos"]:
            from little_crew.runtime.node_workflow_media import save_reference_video
            from little_crew.runtime.video import find_ffmpeg

            try:
                return 201, {"video": save_reference_video(resolve_out(out_root() / "_workflow_media"),
                                                           body.get("video"), find_ffmpeg())}
            except ValueError as exc:
                return 400, {"error": str(exc)}

        if method == "POST" and parts == ["v1", "workflow-audio"]:
            from little_crew.runtime.node_workflow_media import save_reference_audio

            try:
                return 201, {"audio": save_reference_audio(resolve_out(out_root() / "_workflow_media"), body.get("audio"))}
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
            from little_crew.models.http_image import select_image_backend
            from little_crew.runtime import series_assets

            try:
                be = select_image_backend(body.get("model"))
            except ValueError as exc:
                return 400, {"error": str(exc)}
            try:
                series_dir = episode_series_dir(body) if body.get("seriesKey") else None
                result = self.handlers.shot(body, backend=be, render=bool(body.get("render")))
                if series_dir and result.get("image"):
                    series_assets.archive(series_dir, resolve_out(out_root() / "_workflow_media"), body.get("episode"),
                                          [{"title": body.get("assetTitle", "画布出图"), "type": "canvas.image", "value": result}], auto=True)
                return 200, result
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
                body, _param_errors = _apply_episode_params(body)
                if _param_errors:
                    return 400, {"error": "参数不可用：" + "；".join(_param_errors)}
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
            handler = self.handlers.episode
            self.runs.start(run, lambda r: handler(body, r))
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
                _req, _req_errs = _apply_episode_params(_req, prevalidated=True)
                if _req_errs:
                    return 400, {"error": "参数不可用：" + "；".join(_req_errs)}
                _bodies[_side] = _req
            _runs: dict[str, Any] = {}
            try:
                for _side in ("a", "b"):
                    _runs[_side] = self.runs.create(
                        "episode", workdir=_dirs[_side], episode_id=_ep,
                        allow_reuse=True)
            except WorkdirBusy as exc:
                for _created in _runs.values():
                    self.runs.abort_pending(_created.run_id, "对比组另一侧创建失败，已取消")
                return 409, {"error": str(exc)}
            except ValueError as exc:
                for _created in _runs.values():
                    self.runs.abort_pending(_created.run_id, "对比组另一侧创建失败，已取消")
                return 400, {"error": str(exc)}
            handler = self.handlers.episode
            try:
                for _side in ("a", "b"):
                    _req = _bodies[_side]
                    self.runs.start(_runs[_side],
                                    lambda r, _x=_req: handler(_x, r))
            except Exception as exc:                                # noqa: BLE001
                for _created in _runs.values():
                    self.runs.abort_pending(_created.run_id, f"对比组启动失败：{exc}")
                return 500, {"error": f"{type(exc).__name__}: {exc}"}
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
            with self._compare_lock:
                _group = self.compares.get(str(parts[2]))
                if _group is None:
                    return 404, {"error": f"未知对比组 {parts[2]!r}"}
                _group = dict(_group)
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
            _side = str(body.get("side") or "").lower()
            if _side not in ("a", "b"):
                return 400, {"error": "side 必须是 a 或 b"}
            with self._compare_lock:
                _group = self.compares.get(str(parts[2]))
                if _group is None:
                    return 404, {"error": f"未知对比组 {parts[2]!r}"}
                _group["chosen"] = _side
                _group_id = _group["groupId"]
                _base_dir = _group["baseDir"]
                _run_id = (_group.get("runs") or {}).get(_side)
            try:
                (Path(_base_dir) / "chosen.json").write_text(
                    json.dumps({"kind": "compare.chosen", "groupId": _group_id,
                                "chosen": _side,
                                "runId": _run_id},
                               ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
            return 200, {"ok": True, "chosen": _side,
                         "runId": _run_id}

        if (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "compare"]
                and parts[3] == "cancel"):
            from little_crew.runtime.progress import request_cancel

            _side = str(body.get("side") or "").lower()
            if _side not in ("a", "b"):
                return 400, {"error": "side 必须是 a 或 b"}
            with self._compare_lock:
                _group = self.compares.get(str(parts[2]))
                if _group is None:
                    return 404, {"error": f"未知对比组 {parts[2]!r}"}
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
            handler = self.handlers.episode
            self.runs.start(new_run, lambda rr: handler(rebody, rr))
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
            return 200, {"runs": [r.as_dict() for r in self.runs.all() if r.kind != "engine-workflow"]}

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
            return read_frontend_file(self.web_root, parts)

        return 404, {"error": f"未知路径 {method} {path}"}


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

    def _read_body(self, limit: int) -> dict[str, Any]:
        lengths = self.headers.get_all("Content-Length") or ["0"]
        if self.headers.get("Transfer-Encoding") or len(lengths) != 1 or not re.fullmatch(r"[0-9]{1,20}", lengths[0]):
            raise RequestBodyError(400, "请求长度无效。")
        remaining = int(lengths[0])
        if remaining > limit:
            raise RequestBodyError(413, "请求体超出允许大小。")
        if not remaining:
            return {}
        deadline = time.monotonic() + self.timeout
        raw = bytearray()
        try:
            while remaining:
                left = deadline - time.monotonic()
                if left <= 0:
                    raise TimeoutError
                self.connection.settimeout(left)
                chunk = self.rfile.read1(min(remaining, 65_536))
                if not chunk:
                    raise RequestBodyError(400, "请求体未发送完整。")
                raw.extend(chunk)
                remaining -= len(chunk)
        except TimeoutError as e:
            raise RequestBodyError(408, "读取请求体超时。") from e
        finally:
            self.connection.settimeout(self.timeout)
        try:
            obj = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as e:
            raise ValueError(f"请求体不是合法 JSON：{e}") from e
        if not isinstance(obj, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return obj

    def _send(self, status: int, payload: Any) -> None:
        if isinstance(payload, (bytes, bytearray)):
            return self._send_bytes(status, bytes(payload))
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        if self._is_settings_route(urlparse(self.path).path):
            self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _send_bytes(self, status: int, data: bytes) -> None:
        path = urlparse(self.path).path
        media_type = content_type_for(path)
        seekable = status == 200 and path.startswith("/v1/workflow-media/") and media_type == "video/mp4"
        content_range = ""
        if seekable and "If-Range" not in self.headers:
            match = re.fullmatch(r"bytes=([0-9]{0,20})-([0-9]{0,20})", self.headers.get("Range", ""))
            if match and any(match.groups()):
                first, last = match.groups()
                size = len(data)
                start = int(first) if first else max(0, size - int(last))
                end = min(int(last), size - 1) if first and last else size - 1
                if start <= end:
                    status, data = 206, data[start:end + 1]
                    content_range = f"bytes {start}-{end}/{size}"
                else:
                    status, data = 416, b""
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
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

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
        got = str(self.headers.get("Authorization") or "")
        return got.lower().startswith("bearer ") and compare_digest(got[7:].strip().encode(), want.encode())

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
                  "previs": RENDER_HEADER, "director": "X-Little-Crew-Director",
                  **({"series-assets": "X-Little-Crew-Assets",
                      "script-file": "X-Little-Crew-Workspace",
                      "workspaces": "X-Little-Crew-Workspace"} if write else {})}.get(namespace)
        server, client = self.server.server_address[0], self.client_address[0]
        allowed = len(self.headers.get_all("Host") or []) == 1 and len(self.headers.get_all("Origin") or []) <= 1 and (
            allow_settings_request(server, client, self.headers, write=write, write_header=header,
                                   local_only=namespace in ("settings", "providers"))
            if header else allow_api_origin(server, client, self.headers)
        )
        if not allowed:
            self.close_connection = True
            self._send(403, {"error": "此 API 拒绝当前来源。"})
            return False
        if write and self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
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
            status, payload = self.api.route("GET", path, request)
        except Exception as e:                                # noqa: BLE001
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})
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
            limits = {"/v1/workflow": 2 * 1024 * 1024, "/v1/workflow-frames": 9 * 1024 * 1024,
                      "/v1/workflow-videos": 33 * 1024 * 1024,
                      "/v1/workflow-audio": 22 * 1024 * 1024,
                      "/v1/reference-search": 16 * 1024, "/v1/reference-search/image": 16 * 1024,
                      "/v1/engine-plan": 256 * 1024, "/v1/engine-workflow": 512 * 1024, "/v1/engine-input-versions": 512 * 1024,
                      "/v1/engine-text-artifact": 1024 * 1024,
                      "/v1/director/session": 512 * 1024, "/v1/director/propose": 512 * 1024, "/v1/director/confirm": 512 * 1024,
                      "/v1/director/model-offer": 512 * 1024, "/v1/director/model-stream": 512 * 1024,
                      "/v1/director/episodes/preview": 768 * 1024,
                      "/v1/series-characters": 64 * 1024,
                      "/v1/series-assets": 8 * 1024 * 1024,
                      "/v1/previs/render": 1024 * 1024, "/v1/previs/preview": 256 * 1024,
                      "/v1/previs/project": 2 * 1024 * 1024}
            if path == "/v1/settings/workspace-archive":
                from little_crew.runtime.workspace_backup import LAYOUT_LIMIT
                limit = LAYOUT_LIMIT
            elif self._is_settings_route(path):
                limit = 1024 * 1024 if path == "/v1/settings" else 32_768
            elif re.fullmatch(r"/v1/director/[a-f0-9]{32}/(?:message|confirm|notes)", path):
                limit = 512 * 1024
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
        except Exception as e:                                # noqa: BLE001
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})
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
    allow_reuse_address = os.name != "nt"

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(*, host: str = "127.0.0.1", port: int = 8787,
          api: ApiServer | None = None, web_root: str | Path | None = None) -> WorkbenchHTTPServer:
    """起服务并返回 server 对象（**已在后台线程里 serve**）。

    调用方负责 `server.shutdown()`。
    """
    from little_crew.api.settings import _loopback

    if host != "localhost" and not _loopback(host) and not str(os.environ.get("LITTLE_CREW_API_TOKEN") or "").strip():
        raise ValueError("对外监听前必须配置 LITTLE_CREW_API_TOKEN。")
    if api is not None and web_root is not None:
        raise ValueError("请在 ApiServer 或 serve 中配置一个前端目录。")
    class _H(_Handler):
        pass

    httpd = WorkbenchHTTPServer((host, port), _H)
    try:
        httpd.api = api or ApiServer(host=host, port=httpd.server_port, web_root=web_root)
        _H.api = httpd.api
        threading.Thread(target=httpd.serve_forever, daemon=True, name="api-serve").start()
    except BaseException:
        httpd.server_close()
        raise
    return httpd
