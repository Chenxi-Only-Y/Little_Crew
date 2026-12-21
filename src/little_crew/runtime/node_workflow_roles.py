"""Adapt registered crew roles and local media tools to single canvas outputs.

This module acts as the stable public facade (``RoleRun``, ``ROLE_RUNNERS``,
and patchable adapter attributes) over the domain-split implementations in
``little_crew.runtime.workflow_engines``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from little_crew.agent.llm import LLMError, extract_json
from little_crew.agent.orchestrator import CrewOrchestrator
from little_crew.agent.roles import role_implementation
from little_crew.agent import blender_plugin
from little_crew.ir.canonical import content_hash
from little_crew.ir.image_request import image_request_ir, validate_prop_bindings
from little_crew.runtime.canvas_models import REFERENCE_PROMPT_PRODUCTS
from little_crew.runtime.generation_intent import check_mentions, creative_instructions
from little_crew.runtime.node_workflow_media import (
    assemble_clips,  # noqa: F401
    media_path,
    render_references,
    uploaded_images,
)
from little_crew.runtime.role_overrides import workflow_role_client
from little_crew.runtime.video_operator import render  # noqa: F401

def as_data(value: Any) -> Any:
    return value.as_dict() if hasattr(value, "as_dict") else value


def script_source(draft: Any) -> str:
    return "\n".join(f"[场{row.get('index', i)}] {row.get('heading', '')}\n{row.get('text', '')}"
                     for i, row in enumerate(draft.scenes, 1))


def build_image_prompt(node: dict, prompt: str) -> str:
    from little_crew.ir.visual_language import visual_bible_text

    params = node.get("params", {})
    bible = node.get("visualBible") if isinstance(node.get("visualBible"), dict) else {}
    style = params.get("stylePreset") or bible.get("stylePreset", "")
    lighting = params.get("lighting") or bible.get("lighting", "")
    color = params.get("colorPreset") or bible.get("colorPreset", "")
    visual = visual_bible_text(style, lighting, color)
    if visual and visual in prompt:
        visual = ""
    return "\n".join(dict.fromkeys(part for part in (
        prompt, visual, node.get("projectStyle"), node.get("sourceText", ""), params.get("prompt", "").strip(),
    ) if part))


@dataclass
class RoleRun:
    engine: CrewOrchestrator
    node: dict
    payload: dict
    media_root: Path | None
    ffmpeg: str | None
    render_image: Callable[[dict], Path] | None
    providers: list[str] = field(default_factory=list)
    on_previs: Callable[[dict, int, int], None] | None = None
    vision: Any = None
    image_ir_hash: str = ""
    creative_variants: list[str] = field(default_factory=list)
    generation_details: list[dict] = field(default_factory=list)
    frame_patch: dict | None = None
    frame_anchor: dict | None = None
    review_interval: tuple[float, float] | None = None

    @property
    def strategy(self) -> str:
        return self.params.get("promptStrategy", "smart")

    @property
    def creative_index(self) -> int:
        return self.params.get("promptVariant", 1) - 1 if self.strategy == "explore" else 0

    def select_variant(self, rows: Any) -> str:
        count = 3 if self.strategy == "explore" else 1
        if (not isinstance(rows, list) or len(rows) not in (count, 3)
                or any(not isinstance(v, str) or not v.strip() for v in rows)):
            raise ValueError(f"提示词模型须返回 {count} 条有效补充")
        # Accept legacy three-item responses without retaining unused alternatives.
        self.creative_variants = [v.strip()[:500] for v in rows[:count]]
        return self.creative_variants[self.creative_index]

    def validate_mentions(self, count: int, video: bool = False) -> None:
        for text in (self.node.get("sourceText"), self.params.get("prompt")):
            if text:
                check_mentions(text, count, video)

    @property
    def output(self) -> str:
        return self.node["output"]

    @property
    def params(self) -> dict:
        return self.node.get("params", {})

    def run(self, capability: str, key: str, *, variant: str = "default",
            actor: str | None = None, implementation: tuple[str, str] | None = None,
            use_model: bool = True, **options: Any) -> Any:
        """跑一个能力，并把结果写到黑板。

        `implementation`（2026-11-24）：执行入口可以来自**隐藏 provider**。
        节点归属的职位（`role`）负责画布/报告口径，`implementation=(旧id, variant)`
        指定真正的实现 —— 例如分镜师节点产出 `previs.layouts` 时，
        实现仍用 `previs`（白模预演师已并入分镜师，实现不重写）。
        """
        role = actor or self.node["role"]
        impl_agent, impl_variant = implementation or (role, variant)
        if use_model and self.params.get("model"):
            settings = {key: self.params[key] for key in ("model", "prompt", "temperature", "reasoningEffort", "maxTokens")
                        if key in self.params}
            impl_variant = "llm"
            from little_crew.runtime.crew_fit import planning_context
            client = workflow_role_client(role, settings)
            if brief := planning_context(self.node, self.payload):
                client.production_brief = brief
            options = {"client": client, **options.pop("llm_options", {})}
        else:
            options.pop("llm_options", None)
        self.providers.append(f"{impl_agent}/{impl_variant}")
        self.engine.bind(role, role_implementation(impl_agent, impl_variant)(**options))
        stage = self.engine.run_stage(role, capability, self.payload)
        if not stage.ok:
            raise ValueError(stage.error)
        value = self.engine.blackboard.value(key)
        if value is None:
            raise ValueError(f"没有生成 {key}")
        return value

    def directory(self, *, encode: bool = False) -> Path:
        if self.media_root is None:
            raise ValueError("工作流产物目录不可用")
        if encode and not self.ffmpeg:
            raise ValueError("找不到本地 FFmpeg，请配置 FFMPEG_BIN")
        self.media_root.mkdir(parents=True, exist_ok=True)
        return self.media_root

    def image(self, prompt: str, *, linked_images: list[str] | None = None, require_references: bool = False,
              reference_images: list[str] | None = None, scene_stage: str = "", prop_bindings: dict | None = None,
              compilation: dict | None = None, camera: dict | None = None, four_view: bool = False) -> Path:
        if self.node.get("adoptReference") and (reference := self.reference_image()):
            self.providers.append("image/import")
            return reference
        if self.render_image is None:
            raise ValueError("当前实例没有配置本地出图通道")
        artifact = self.node.get("output")
        from little_crew.runtime import prompt_compiler

        if not compilation and not four_view:
            prompt = self.image_prompt(prompt)
        if not four_view and self.node.get("storyFacts"):
            from little_crew.runtime.story_bible import media_brief
            if (guide := media_brief(self.node)) and guide not in prompt:
                prompt += "\n本集视觉约束：" + guide
        settings = {"width": 1536, "height": 1024} if prop_bindings or artifact in REFERENCE_PROMPT_PRODUCTS else {}
        if artifact == "shot.image" and self.node.get("executionVersion"):
            from little_crew.runtime.frame_finish import frame_dimensions
            settings.update(frame_dimensions(self.node))
        settings.update({key: self.params[key] for key in ("width", "height", "steps", "seed", "negativePrompt") if key in self.params})
        if four_view:
            settings.update(width=2048, height=1152)
        if reference_images is not None:
            settings["referenceImages"] = reference_images
        else:
            for key in ("referenceImage", "referenceImages"):
                if self.node.get(key):
                    settings[key] = self.node[key]
        if linked_images:
            settings["linkedReferenceImages"] = linked_images
        if require_references:
            settings["requireReferenceImages"] = True
        if scene_stage:
            settings["sceneStage"] = scene_stage
        if str(self.params.get("imageService", "")).startswith("registry-image:"):
            settings["role"] = self.node["role"]
        request = {"prompt": prompt, "model": self.params.get("imageService"), **settings}
        mode = self.params.get("comfyInput")
        if mode in ("image", "layout", "multi"):
            request = {**self.node.get("comfySize", {}), **request, "comfyInput": mode,
                       "comfyStrength": self.params["comfyStrength"]}
        references = render_references(request)
        if mode in ("image", "multi") and references and not {"width", "height"}.intersection(settings):
            from little_crew.runtime.comfy_inputs import reference_size
            request["width"], request["height"] = reference_size(
                media_path(self.directory(), references[0]), request["width"], request["height"])
        # Reject unsupported mandatory inputs before creative prompting or any image call.
        capacity = self.node.get("frameGuideLimit")
        if artifact == "shot.image" and compilation and capacity is not None:
            if len(references) > capacity:
                raise ValueError(f"当前模型最多接收 {capacity} 张参考图，本镜已指定 {len(references)} 张，请调整素材或切换模型。")
            if self.frame_patch and self.frame_patch["file"] not in references and len(references) >= capacity:
                raise ValueError("当前模型无法同时接收原图与所选素材，请减少参考图或切换模型。")
            if references:
                request["requireReferenceImages"] = True
        if not scene_stage or scene_stage == "生成场景原图":
            self.validate_mentions(len(references))
        if mode == "layout" and (not compilation or self.frame_patch or self.frame_anchor
                or ((camera or {}).get("frameDecision", {}).get("layout") or {}).get("mode") != "guide"):
            raise ValueError("本镜无法自动绘制构图底图，请使用单人分镜或改用参考图重绘。")
        if prop_bindings and self.output == "shot.image":
            positions = {f"/v1/workflow-media/{name}": index for index, name in enumerate(references, start=1)}
            assignments = [f"图片 {positions[image]} 是「{binding['name']}」的道具外观参考。"
                           for binding in prop_bindings.values() for image in binding["anchorSet"].values()
                           if image in positions]
            existing = set(request["prompt"].splitlines())
            missing = [line for line in dict.fromkeys(assignments) if line not in existing]
            if missing:
                request["prompt"] = "\n".join([request["prompt"], *missing])
        if artifact not in REFERENCE_PROMPT_PRODUCTS | {"shot.video"}:
            base = request["prompt"]
            request["prompt"] = self.creative_prompt(base)
            if compilation:
                request["prompt"], compilation = prompt_compiler.finish_creative(
                    base, request["prompt"], compilation, camera or {})
        guide = None
        layout = ((camera or {}).get("frameDecision") or {}).get("layout") or {}
        if self.frame_patch:
            from little_crew.runtime.frame_finish import attach_source
            references = attach_source(request, self.frame_patch, self.directory())
        elif self.frame_anchor:
            from little_crew.runtime.frame_finish import attach_anchor
            references = attach_anchor(request, self.frame_anchor, self.directory())
        if mode not in ("image", "multi") and artifact == "shot.image" and compilation and layout.get("mode") == "guide":
            if self.frame_patch or (self.frame_anchor and not self.frame_anchor.get("reframe")):
                if (self.frame_patch or self.frame_anchor)["file"] in references:
                    guide = dict(mode="original", reason="保留原版构图")
                else:
                    guide = dict(mode="text", reason="参考位不足，原图仅用于比对")
            elif mode != "layout" and self.node.get("frameGuideMode") == "text":
                guide = dict(mode="text", reason="本镜已关闭构图示意，保留人物与场景参考")
            elif self.node.get("frameGuideLimit"):
                from little_crew.runtime.frame_layout import attach
                guide = attach(request, layout, self.directory(), self.node["frameGuideLimit"],
                               (self.frame_anchor or {}).get("adjustment"))
                references = render_references(request)
            else:
                guide = dict(mode="text", reason="当前通道未声明参考图能力")
        if mode == "layout" and (guide or {}).get("mode") != "guide":
            raise ValueError((guide or {}).get("reason") or "未能生成构图底图，已停止出图。")
        if prop_bindings:
            ir = image_request_ir(request, scope="scene" if self.output == "prop.image" else "shot", props=prop_bindings)
            validate_prop_bindings(ir, references)
            self.image_ir_hash = content_hash(ir)
            request["ir"] = ir
        bindings = (compilation or {}).get("bindings", [])
        if compilation:
            notes = list(compilation["decisions"])
            if self.frame_anchor and self.frame_anchor.get("reframe"):
                if self.frame_anchor["file"] in references:
                    notes.append("原图已由用户连接，保留该素材，按新景别取景。")
                else:
                    notes.append("重新取景，原图只用于返修比对，不占生图参考位。")
            if guide and guide["mode"] == "text":
                notes.append(guide["reason"])
            compilation = dict(compilation, decisions=notes)
        recipe = self.node.get("comfyRecipe")
        parameters = {}
        if recipe:
            from little_crew.runtime.comfy_workflows import parameters as workflow_parameters
            parameters = workflow_parameters(recipe, request)
        parameters.update({k: request[k] for k in ("width", "height", "seed", "steps", "negativePrompt", "comfyStrength") if k in request})
        self.generation_details.append({
            **({"workflow": recipe["id"], "workflowName": recipe["name"]} if recipe else {}),
            "stage": scene_stage or {"layout": "分镜构图", "image": "参考图重绘", "multi": "多图参考"}.get(mode, "参考图生图" if references else "文生图"),
            "model": self.node.get("executionModel") or request["model"] or "默认出图模型",
            "prompt": request["prompt"],
            **({"compilation": prompt_compiler.stamp(compilation, request["prompt"])} if compilation else {}),
            "parameters": parameters,
            **({"frameDecision": camera["frameDecision"]} if layout else {}),
            **({"frameGuide": guide} if guide else {}),
            "references": [f"图片 {i} · " + (
                "构图示意" if (guide or {}).get("image") == "/v1/workflow-media/" + ref else
                "底图" if mode == "multi" and i == 1 else
                "辅助参考" if mode in ("multi", "layout") else
                "返工原图" if (self.frame_patch or self.frame_anchor or {}).get("file") == ref else
                "系列定妆" if self.output == "character.anchor_set" and self.payload.get("workflow.seriesReference") else
                bindings[i-1] if i <= len(bindings) else "上传" if ref in uploaded_images(self.node) else "上游")
                           for i, ref in enumerate(references, 1)],
        })
        if self.frame_anchor:
            self.generation_details[-1]["frameLock"] = {
                "revision": self.frame_anchor["revision"],
                "targets": self.frame_anchor.get("targets", []),
                "reframe": bool(self.frame_anchor.get("reframe")),
                "mode": "reference" if self.frame_anchor["file"] in references else "prompt",
            }
        return self.render_image(request)

    def image_prompt(self, prompt: str) -> str:
        return build_image_prompt(self.node, prompt)

    def reference_image(self) -> Path | None:
        return next(iter(self.reference_images()), None)

    def reference_images(self) -> list[Path]:
        return [media_path(self.directory(), name) for name in uploaded_images(self.node)]

    def design_json(self, prompt: str) -> dict:
        settings = {key: self.params[key] for key in ("model", "prompt", "temperature", "reasoningEffort", "maxTokens")
                    if key in self.params}
        client = workflow_role_client(self.node["role"], settings)
        from little_crew.runtime.crew_fit import planning_context
        if brief := planning_context(self.node, self.payload):
            client.production_brief = brief
        self.providers.append(f"{self.node['role']}/llm")
        return client.chat_json(prompt)

    def creative_prompt(self, prompt: str, *, context: str | None = None, vision_fallback: bool = False) -> str:
        model = self.node["visionModel"] if vision_fallback else self.params.get("promptModel")
        if not model or self.strategy == "original":
            return prompt
        if not self.creative_variants:
            from little_crew.agent.llm import LlmClient

            client = self.vision if vision_fallback else LlmClient(model)
            if not client.configured:
                raise ValueError("创意提示词模型尚未配置密钥")
            if not vision_fallback:
                client.model_parameters = {
                    "temperature": self.params["promptTemperature"],
                    "reasoningEffort": self.params["promptEffort"],
                    "maxTokens": self.params["promptMaxTokens"],
                }
            product = "自由创作" + ("图片" if self.output == "shot.image" else "视频") if self.node.get("freeCreation") else self.output
            request = f"目标产物：{product}\n镜头或美术要求：\n{context if context is not None else prompt}"
            instructions = creative_instructions(self.strategy)
            try:
                if vision_fallback:
                    system = instructions + "当前只收到文字。不要猜测或声称已看到参考图的内容。"
                    reply = extract_json(client.chat(request, system=system).text, what="创意提示词")
                else:
                    reply = client.chat_json(request, system=instructions, what="创意提示词")
            except LLMError as exc:
                raise ValueError(f"创意提示词模型调用失败（{exc.kind}）") from exc
            self.select_variant(reply.get("variants"))
            self.providers.append(f"{self.node['role']}/creative-prompt")
        from little_crew.runtime.prompt_compiler import CREATIVE_PREFIX
        return f"{prompt}\n{CREATIVE_PREFIX}{self.creative_variants[self.creative_index]}"


from little_crew.runtime.workflow_engines.audio import _audio, _composer, _dialogue  # noqa: E402,F401
from little_crew.runtime.workflow_engines.compose import _film_editor, _post_production, _reviewed_video_digests  # noqa: E402,F401
from little_crew.runtime.workflow_engines.image import (  # noqa: E402,F401
    _character_reference_assignments, _characters, _cover, _first_frame, _optimize_reference_prompt,
    _prop_reference, _reference_details, _render_first_frame, _render_reference_image,
    _reuse_series_reference, _scene_designer, _scene_reference_stages, _use_series_reference,
    _visual_check, revise_character_reference,
)
from little_crew.runtime.workflow_engines.review import (  # noqa: E402,F401
    _VISUAL_VERDICTS, _check_media_frames, _compliance, _continuity, _review, _review_visual_frames,
)
from little_crew.runtime.workflow_engines.text import (  # noqa: E402,F401
    _apply_local_shot_context, _director, _fill_scene_cast, _gaffer, _line_producer, _producer,
    _production_designer, _screenwriter, _script_planner, _shot_characters, _stable_shot_ids, _storyboard,
)
from little_crew.runtime.workflow_engines.video import _camera, _review_video  # noqa: E402,F401

def _previs(run):
    return blender_plugin.implementation("runner", source="little_crew.runtime.workflow_engines.previs")._previs(run)


def _previs_motion(layout, shot):
    return blender_plugin.implementation("runner", source="little_crew.runtime.workflow_engines.previs")._previs_motion(layout, shot)


def normalize_layout(*args, **kwargs):
    return blender_plugin.implementation("agent").normalize_layout(*args, **kwargs)


ROLE_RUNNERS = {
    "screenwriter": _screenwriter,
    "script_planner": _script_planner,
    "production_designer": _production_designer,
    "scene_designer": _scene_designer,
    "character_designer": _characters,
    "prop_designer": _prop_reference,
    "gaffer": _gaffer,
    "storyboard_artist": _storyboard,
    "first_frame_designer": _first_frame,
    "previs": _previs,
    "camera_operator": _camera,
    "continuity_supervisor": _continuity,
    "dialogue_editor": _audio,
    "composer": _audio,
    "post_production": _post_production,
    "film_editor": _film_editor,
    "producer": _producer,
    "compliance_officer": _compliance,
    "review_board": _review,
    "technical_reviewer": _review,
    "cover_designer": _cover,
}
