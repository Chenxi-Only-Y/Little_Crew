"""Application services shared by direct and HTTP callers."""
from __future__ import annotations

import base64
import json
import uuid
from pathlib import Path
from typing import Any
from typing import Mapping
from little_crew.runtime.run_registry import Run
from little_crew.api.api_paths import (
    _episode_media,
    episode_series_dir,
    out_root,
    resolve_out,
    safe_out,
)


class _Handlers:
    """业务处理。**只做纯函数式的事情**，不碰 HTTP。"""

    def capabilities(self) -> dict[str, Any]:
        """能力清单：调用方据此知道"这平台能做什么、用哪些模型"。"""
        from little_crew.agent.roster import DEFAULT_ROSTER
        from little_crew.config import breeze_tts_endpoint
        from little_crew.governance.model_routing import ROUTES

        # "在链路" = 默认单集流水线会真正调用的职位。
        # 可选插件职位按实际绑定统计。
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
                    "POST /v1/engine-plan", "POST /v1/engine-workflow", "POST /v1/engine-input-versions",
                    "POST /v1/engine-generation-preview", "POST /v1/engine-text-artifact",
                    "POST /v1/engine-media-history", "POST /v1/engine-media-recheck",
                    "POST /v1/engine-media-feedback", "POST /v1/engine-model-quality",
                    "GET /v1/tasks", "GET /v1/tasks/{id}", "POST /v1/tasks/{id}/retrieve",
                    "POST /v1/tasks/{id}/pause", "POST /v1/tasks/{id}/resume",
                    "POST /v1/tasks/{id}/cancel", "POST /v1/tasks/{id}/resolve-h3",
                    "GET /v1/director/models", "POST /v1/director/session",
                    "GET /v1/director/{id}/state", "POST /v1/director/{id}/message",
                    "POST /v1/director/{id}/confirm", "GET /v1/director/{id}/audit",
                    "GET /v1/director/{id}/events (SSE)", "POST /v1/director/{id}/season",
                    "POST /v1/director/{id}/crew", "POST /v1/director/bridge",
                    "GET /v1/series-assets/{id}", "POST /v1/series-assets",
                    "GET /v1/series-characters/{id}", "POST /v1/series-characters",
                    "GET /v1/workflow-media/{name}", "POST /v1/workflow-frames",
                    "POST /v1/workflow-videos", "POST /v1/workflow-audio",
                    "POST /v1/workspaces/prepare", "POST /v1/workspaces/collect",
                    "POST /v1/workspaces/rename", "POST /v1/script-file/read", "POST /v1/script-file/parse",
                    "POST /v1/previs/project", "POST /v1/previs/preview",
                    "POST /v1/openfilm", "POST /v1/jianying", "POST /v1/editor-polish",
                    "POST /v1/settings/comfy-workflows", "POST /v1/settings/storage-cleanup",
                    "POST /v1/settings/workspace-archive", "GET /v1/capabilities", "GET /healthz"],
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
        from little_crew.version import VERSION, desktop_build_id

        build = desktop_build_id()
        return {"ok": True, "version": VERSION, **({"desktopBuild": build} if build else {})}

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
