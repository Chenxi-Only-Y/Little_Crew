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
from little_crew.agent.roles.previs import normalize_layout  # noqa: F401
from little_crew.ir.canonical import content_hash
from little_crew.ir.image_request import image_request_ir, validate_prop_bindings
from little_crew.runtime.canvas_models import REFERENCE_PROMPT_PRODUCTS
from little_crew.runtime.node_workflow_media import (
    assemble_clips,  # noqa: F401
    media_path,
    render_references,
    uploaded_images,
)
from little_crew.runtime.role_overrides import workflow_role_client
from little_crew.runtime.video_operator import render  # noqa: F401

_CREATIVE_INSTRUCTIONS = (
    "为下游生成模型写三种可执行的创意补充，按推荐顺序排列。"
    "保留原文的身份、参考图编号与分工、场景结构、镜头参数、时间和版式等硬约束。"
    "只补充兼容的细节，每项 500 字以内。仅输出 JSON {\"variants\":[\"方案一\",\"方案二\",\"方案三\"]}。"
)


def as_data(value: Any) -> Any:
    return value.as_dict() if hasattr(value, "as_dict") else value


def script_source(draft: Any) -> str:
    return "\n".join(f"[场{row.get('index', i)}] {row.get('heading', '')}\n{row.get('text', '')}"
                     for i, row in enumerate(draft.scenes, 1))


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
            options = {"client": workflow_role_client(role, settings), **options.pop("llm_options", {})}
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
              reference_images: list[str] | None = None, scene_stage: str = "", prop_bindings: dict | None = None) -> Path:
        if self.node.get("adoptReference") and (reference := self.reference_image()):
            self.providers.append("image/import")
            return reference
        if self.render_image is None:
            raise ValueError("当前实例没有配置本地出图通道")
        artifact = self.node.get("output")
        prompt = self.image_prompt(prompt)
        if (not scene_stage or scene_stage == "生成场景原图") and artifact not in REFERENCE_PROMPT_PRODUCTS | {"shot.video"}:
            prompt = self.creative_prompt(prompt)
        settings = {"width": 1536, "height": 1024} if prop_bindings or artifact in REFERENCE_PROMPT_PRODUCTS else {}
        settings.update({key: self.params[key] for key in ("width", "height", "steps", "seed", "negativePrompt") if key in self.params})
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
        if prop_bindings:
            references = render_references(request)
            if self.output == "shot.image":
                positions = {f"/v1/workflow-media/{name}": index for index, name in enumerate(references, start=1)}
                assignments = [f"图片 {positions[image]} 是「{binding['name']}」的道具外观参考。"
                               for binding in prop_bindings.values() for image in binding["anchorSet"].values()
                               if image in positions]
                request["prompt"] = "\n".join([prompt, *assignments])
            ir = image_request_ir(request, scope="scene" if self.output == "prop.image" else "shot", props=prop_bindings)
            validate_prop_bindings(ir, references)
            self.image_ir_hash = content_hash(ir)
            request["ir"] = ir
        return self.render_image(request)

    def image_prompt(self, prompt: str) -> str:
        from little_crew.ir.visual_language import visual_bible_text

        bible = self.node.get("visualBible") if isinstance(self.node.get("visualBible"), dict) else {}
        style = self.params.get("stylePreset") or bible.get("stylePreset", "")
        lighting = self.params.get("lighting") or bible.get("lighting", "")
        color = self.params.get("colorPreset") or bible.get("colorPreset", "")
        visual = visual_bible_text(style, lighting, color)
        return "\n".join(dict.fromkeys(part for part in (
            prompt, visual, self.node.get("sourceText", ""), self.params.get("prompt", "").strip(),
        ) if part))

    def reference_image(self) -> Path | None:
        return next(iter(self.reference_images()), None)

    def reference_images(self) -> list[Path]:
        return [media_path(self.directory(), name) for name in uploaded_images(self.node)]

    def design_json(self, prompt: str) -> dict:
        settings = {key: self.params[key] for key in ("model", "prompt", "temperature", "reasoningEffort", "maxTokens")
                    if key in self.params}
        client = workflow_role_client(self.node["role"], settings)
        self.providers.append(f"{self.node['role']}/llm")
        return client.chat_json(prompt)

    def creative_prompt(self, prompt: str, *, context: str | None = None, vision_fallback: bool = False) -> str:
        model = self.node["visionModel"] if vision_fallback else self.params.get("promptModel")
        if not model:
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
            request = f"目标产物：{self.output}\n镜头或美术要求：\n{context if context is not None else prompt}"
            try:
                if vision_fallback:
                    system = _CREATIVE_INSTRUCTIONS + "当前只收到文字。不要猜测或声称已看到参考图的内容。"
                    reply = extract_json(client.chat(request, system=system).text, what="创意提示词")
                else:
                    reply = client.chat_json(request, system=_CREATIVE_INSTRUCTIONS, what="创意提示词")
            except LLMError as exc:
                raise ValueError(f"创意提示词模型调用失败（{exc.kind}）") from exc
            rows = reply.get("variants")
            if not isinstance(rows, list) or len(rows) != 3 or any(not isinstance(row, str) or not row.strip() for row in rows):
                raise ValueError("创意提示词模型须返回三个有效变体")
            self.creative_variants = [row.strip()[:500] for row in rows]
            self.providers.append(f"{self.node['role']}/creative-prompt")
        return f"{prompt}\n创意补充（遵守前面的全部约束）：{self.creative_variants[0]}"


from little_crew.runtime.workflow_engines.audio import _audio, _composer, _dialogue  # noqa: E402,F401
from little_crew.runtime.workflow_engines.compose import _post_production, _reviewed_video_digests  # noqa: E402,F401
from little_crew.runtime.workflow_engines.image import (  # noqa: E402,F401
    _character_reference_assignments, _characters, _cover, _first_frame, _optimize_reference_prompt,
    _prop_reference, _reference_details, _render_first_frame, _render_reference_image,
    _reuse_series_reference, _scene_designer, _scene_reference_stages, _use_series_reference,
    _visual_check, revise_character_reference,
)
from little_crew.runtime.workflow_engines.previs import _previs, _previs_motion  # noqa: E402,F401
from little_crew.runtime.workflow_engines.review import (  # noqa: E402,F401
    _VISUAL_VERDICTS, _check_media_frames, _compliance, _continuity, _review, _review_visual_frames,
)
from little_crew.runtime.workflow_engines.text import (  # noqa: E402,F401
    _apply_local_shot_context, _director, _fill_scene_cast, _gaffer, _line_producer, _producer,
    _production_designer, _screenwriter, _script_planner, _shot_characters, _stable_shot_ids, _storyboard,
)
from little_crew.runtime.workflow_engines.video import _camera, _review_video  # noqa: E402,F401

#: 职位 -> 节点执行器。
#:
#: 末尾三条（previs / continuity_supervisor / cover_designer）是**隐藏 provider** 的
#: 旧入口：2026-11-24 合并后它们不再是职位，只由合并职位的 `_storyboard` /
#: `_review` / `_post_production` 按节点产物分派调用（保存的旧画布仍能跑）。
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
    "audio_engineer": _audio,
    "post_production": _post_production,
    "producer": _producer,
    "compliance_officer": _compliance,
    "review_board": _review,
    "cover_designer": _cover,
}
