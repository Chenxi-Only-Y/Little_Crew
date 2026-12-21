"""Validate and execute typed episode canvas graphs."""

from __future__ import annotations

from little_crew.agent.production_limits import MAX_EPISODE_SCRIPT, MAX_SHOT_TARGET

import json
import re
from collections import defaultdict, deque
from dataclasses import replace
from functools import partial
from time import perf_counter
from pathlib import Path
from typing import Any, Callable, Mapping

from little_crew.agent.orchestrator import CrewOrchestrator
from little_crew.agent.llm import LLMError
from little_crew.agent.messages import Shot, ShotList
from little_crew.agent.roles import role_implementation
from little_crew.agent.roles.script_rules import _characters_of
from little_crew.agent.roster import build_registry
from little_crew.runtime.node_workflow_media import DEMO_FRAMES, FRAME_ID, frame_path, media_path, reference_ids, uploaded_images
from little_crew.runtime.node_workflow_roles import ROLE_RUNNERS, RoleRun, as_data, revise_character_reference
from little_crew.runtime import engine_node_cache, series_assets as asset_library, series_bible, series_characters, series_continuity
from little_crew.runtime import process_runner
from little_crew.agent.shot_direction import normalize_prop_refs, shot_prop_refs
from little_crew.runtime.canvas_models import MEDIA_CHOICES, REFERENCE_PROMPT_PRODUCTS, REGISTRY_IMAGE, REGISTRY_VIDEO
from little_crew.runtime.video import find_ffmpeg

SCRIPT = "script.final"
FRAME = "shot.image"
SOURCE = "source.novel"


def load_role_contracts() -> dict[str, Any]:
    """读画布"职业 → 产物"契约。**唯一真源在仓库根 `contracts/`。**

    这是前后端之间**唯一**的共享面：
      · 后端（本模块）在运行期读它；
      · 前端 `frontend/src/features/canvas/workflowContracts.ts` 在构建期读它。
    两边读**同一份文件**，所以不存在"两套契约漂移"。

    为什么不再放在 `runtime/` 里：放在后端包里，前端就只能用
    `../../../../src/little_crew/runtime/...` 这种相对路径伸手进来 ——
    那是 0.9.0 之前"前后端分离"唯一没断开的地方。移到 `contracts/` 之后
    边界是**结构性的**，并由 `tests/test_architecture.py` 的前后端边界守卫强制。

    打包说明：wheel 由 `pyproject.toml` 的 `force-include` 把这份文件投进
    `little_crew/runtime/`，安装后仍从包内读到；源码树（editable / 直接运行）
    读仓库根的 `contracts/`。
    """
    packaged = Path(__file__).with_name("workflow_contracts.json")
    if packaged.is_file():
        return json.loads(packaged.read_text(encoding="utf-8"))
    from little_crew.config import repo_root

    return json.loads((repo_root() / "contracts" / "workflow_contracts.json").read_text(encoding="utf-8"))


def _load_engine_catalog() -> dict[str, Any]:
    """Read shared engine catalog contract without creating a circular import with engine_canvas."""
    packaged = Path(__file__).with_name("engines.json")
    if packaged.is_file():
        return json.loads(packaged.read_text(encoding="utf-8"))
    from little_crew.config import repo_root

    return json.loads((repo_root() / "contracts" / "engines.json").read_text(encoding="utf-8"))


ROLE_CONTRACTS = load_role_contracts()
_ENGINE_CATALOG = _load_engine_catalog()
FREE_CREATION = _ENGINE_CATALOG["freeCreation"]
PARAM_TEXT = {"text": MAX_EPISODE_SCRIPT, "title": 200, "model": 100, "prompt": 5000, "voice": 100,
              "negativePrompt": 5000, "imageService": 100, "instruction": 5000, "motion": 10,
              "videoModel": 200, "voiceModel": 200, "musicModel": 200, "viewGrid": 4, "promptModel": 100,
              "videoResolution": 12, "videoInput": 4}
TEMPERATURE_FIELDS = {"temperature", "visionTemperature", "promptTemperature"}
EFFORT_FIELDS = {"reasoningEffort", "visionEffort", "promptEffort"}
_CATALOG_NUMERIC = {
    key: (spec["min"], spec["max"])
    for key, spec in _ENGINE_CATALOG.get("numericControls", {}).items()
}
PARAM_NUMBERS = {
    "shotBudget": (2, MAX_SHOT_TARGET),
    "maxLine": (10, 200),
    **_CATALOG_NUMERIC,
    "shotNumber": (1, MAX_SHOT_TARGET),
    "visionTemperature": (0, 2),
    "promptTemperature": (0, 2),
    "maxTokens": (512, 65536),
    "visionMaxTokens": (512, 65536),
    "promptMaxTokens": (512, 65536),
}
WORKFLOW_LIMITS = (128, 512)
ENGINE_WORKFLOW_LIMITS = (1024, 8192)


_LEGACY_ROLE_OWNERS = {
    ("storyboard_artist", "previs.layouts"): "previs",
    ("post_production", "cover.image"): "cover_designer",
    ("post_production", "episode.master"): "film_editor",
    ("review_board", "continuity.report"): "continuity_supervisor",
    ("review_board", "review.precompose"): "technical_reviewer",
    ("audio_engineer", "shot.voice"): "dialogue_editor",
    ("audio_engineer", "shot.music"): "composer",
}


def _node_role(node: dict) -> str | None:
    role, output = node.get("role"), node.get("output")
    if isinstance(role, str) and isinstance(output, str):
        return _LEGACY_ROLE_OWNERS.get((role, output), role)
    return None


def _contract(node: dict) -> dict:
    spec = ROLE_CONTRACTS.get(_node_role(node), {})
    contract = spec | spec.get("variants", {}).get(node["output"], {})
    if node.get("freeCreation"):
        free = FREE_CREATION.get(node.get("engine"))
        if not free or free["artifact"] != node["output"]:
            raise ValueError("自由创作的类型与产物不匹配")
        return {**contract, "required": [], "optional": free["inputs"], "any": [], "many": free["many"]}
    if node.get("role") == "camera_operator" and not node.get("engine"):
        return {**contract, "required": [FRAME], "optional": [kind for kind in contract["optional"] if kind != FRAME]}
    return contract


def _validate_common_node(node: Any, by_id: dict) -> tuple[str, str | None, str | None, dict]:
    if not isinstance(node, dict):
        raise ValueError("节点格式无效")
    node_id = node.get("id")
    if not isinstance(node_id, str) or not node_id.strip() or len(node_id) > 100 or node_id in by_id:
        raise ValueError("节点 ID 无效或重复")
    role, output = node.get("role"), node.get("output")
    if "freeCreation" in node and (
        node["freeCreation"] is not True or ":manual-" not in node_id or not role
        or not isinstance(node.get("engine"), str)
        or FREE_CREATION.get(node["engine"], {}).get("artifact") != output
    ):
        raise ValueError("此节点不支持自由创作")
    if output == FRAME:
        frame = node.get("frame", "")
        if not isinstance(frame, str) or (frame and frame not in DEMO_FRAMES and not FRAME_ID.fullmatch(frame)):
            raise ValueError("首帧引用无效")
    if role is None:
        if output != FRAME and (output not in (SOURCE, SCRIPT) or not isinstance(node.get("text"), str) or len(node["text"]) > MAX_EPISODE_SCRIPT):
            raise ValueError("文本来源须提供不超过 60000 字的原始故事或终稿剧本")
        return node_id, None, output, {}
    spec = ROLE_CONTRACTS.get(_node_role(node), {})
    # 2026-11-23：`legacyOutputs`（分镜师直接出首帧那一代）已随旧画布删除，
    # 现在只认契约声明的 `outputs`。
    if not spec or output not in spec["outputs"]:
        raise ValueError(f"节点 {node_id} 的职业或产物不受支持")
    prop = node.get("prop")
    if prop is not None:
        if output != "prop.image" or [prop] != normalize_prop_refs([prop]):
            raise ValueError("节点的道具身份无效")
    scene = node.get("scene")
    if scene is not None and (type(scene) is not int or not 1 <= scene <= 999):
        raise ValueError("场次号须为 1–999 之间的整数")
    params = node.get("params", {})
    if not isinstance(params, dict):
        raise ValueError(f"节点 {node_id} 的参数必须为对象")
    from little_crew.runtime.generation_intent import STRATEGIES

    if "comfyInput" in params or "comfyStrength" in params:
        from little_crew.runtime import comfy_inputs
        if output != FRAME:
            raise ValueError("ComfyUI 底图仅适用于图片或镜头首帧。")
        comfy_inputs.options(params, professional=not node.get("freeCreation"))
    for key, value in params.items():
        if key == "motionReference":
            from little_crew.runtime.motion_reference import validate_binding
            if output != "shot.video" or node.get("engine") != "video":
                raise ValueError("动作参考仅用于视频节点")
            validate_binding(value, params, node.get("referenceVideo"), node.get("adoptReference"))
            continue
        if key in ("comfyInput", "comfyStrength"):
            continue
        if key in ("promptStrategy", "promptVariant", "audioPolicy"):
            valid = (node.get("engine") in ("image", "video") and (
                key == "promptStrategy" and value in STRATEGIES or
                key == "promptVariant" and type(value) is int and 1 <= value <= 3 or
                key == "audioPolicy" and output == "shot.video" and value in ("auto", "silent", "native")))
            if not valid:
                raise ValueError(f"节点 {node_id} 的生成策略 {key} 无效")
            continue
        if key in EFFORT_FIELDS and value in ("none", "low", "medium", "high", "max"):
            continue
        if key in PARAM_TEXT and isinstance(value, str) and len(value) <= PARAM_TEXT[key]:
            continue
        if key in PARAM_NUMBERS:
            low, high = PARAM_NUMBERS[key]
            accepted = (int, float) if key in TEMPERATURE_FIELDS else (int,)
            if type(value) in accepted and low <= value <= high:
                continue
        raise ValueError(f"节点 {node_id} 的参数 {key} 无效")
    if params.get("model") and not _contract(node).get("model"):
        raise ValueError(f"节点 {node_id} 不支持文本模型")
    if params.get("imageService") and output not in REFERENCE_PROMPT_PRODUCTS | {FRAME, "cover.image", "shot.video"}:
        raise ValueError(f"节点 {node_id} 不支持出图服务")
    if "motion" in params and params["motion"] not in ("", "static", "zoom"):
        raise ValueError("请选择可用的镜头运镜")
    if "viewGrid" in params and (output != "scene.image" or params["viewGrid"] not in ("four", "nine")):
        raise ValueError("场景参考图支持四宫格或九宫格")
    if "previsEdits" in node:
        edits = node["previsEdits"]
        # 2026-11-24 职业合并：白模预演归分镜师 —— 新画布节点是
        # role=storyboard_artist / output=previs.layouts；旧画布 role=previs 仍接受。
        is_previs = role == "previs" or (role == "storyboard_artist"
                                         and output == "previs.layouts")
        if not is_previs or not isinstance(edits, dict) or len(edits) > 500 or not all(isinstance(edit, dict) for edit in edits.values()):
            raise ValueError(f"节点 {node_id} 的白模编辑参数无效")
    if role == "camera_operator":
        seconds, fps = node.get("seconds", 2), node.get("fps", 24)
        low, high = 1, 6
        if node.get("freeCreation") and not node.get("adoptReference"):
            from little_crew.runtime.canvas_models import REGISTRY_VIDEO, registered_video_choices

            selection = params.get("videoModel", "")
            if isinstance(selection, str) and selection.startswith(REGISTRY_VIDEO):
                choice = next((row for row in registered_video_choices()
                               if row["id"] == selection and row["configured"]), None)
                if choice:
                    low, high = choice["minDurationS"], choice["maxDurationS"]
        if type(seconds) not in (float, int) or not low <= seconds <= high:
            raise ValueError(f"视频时长须在 {low:g}–{high:g} 秒之间")
        if type(fps) is not int or fps not in (12, 24, 30):
            raise ValueError("视频帧率须为 12、24 或 30 FPS")
    return node_id, role, output, params


def validate_engine_node(node: Any, by_id: dict) -> str:
    node_id, role, output, params = _validate_common_node(node, by_id)
    references = reference_ids(node)
    if references:
        from little_crew.runtime.engine_canvas import PRODUCTS

        product = PRODUCTS.get(output, {})
        allowed = set(product.get("references", ()))
        if product.get("multipleImages"):
            allowed.add("referenceImages")
        if not role or set(references) - allowed:
            raise ValueError("此节点不支持所选参考素材组合")
    if role is None:
        return node_id
    if "timelineEdit" in node:
        from little_crew.runtime.edit_timeline import validate_timeline

        if output != "episode.master":
            raise ValueError("时间线只能交给成片节点")
        validate_timeline(node["timelineEdit"])
    if params.get("promptModel") and (node.get("engine") not in ("image", "video") or
                                     not {"promptTemperature", "promptEffort", "promptMaxTokens"} <= params.keys()):
        raise ValueError(f"节点 {node_id} 不支持此创意提示词模型配置")
    for field, artifact in (("videoModel", "shot.video"), ("voiceModel", "shot.voice"), ("musicModel", "shot.music")):
        registered_video = field == "videoModel" and node.get("engine") == "video" and params.get(field, "").startswith(REGISTRY_VIDEO)
        native_audio = field in ("musicModel", "voiceModel") and params.get(field, "").startswith("registry-audio:")
        if field in params and (output != artifact or params[field] not in MEDIA_CHOICES[field] and not registered_video and not native_audio):
            raise ValueError(f"节点 {node_id} 不支持此执行模型")
    if "videoResolution" in params and (output != "shot.video" or node.get("engine") != "video"):
        raise ValueError("视频分辨率只能用于镜头视频节点")
    if "videoInput" in params and (output != "shot.video" or node.get("engine") != "video"
                                    or params["videoInput"] not in ("auto", "text")):
        raise ValueError("视频取材方式须为自动或文生视频")
    return node_id


def validate_legacy_role_node(node: Any, by_id: dict) -> str:
    node_id, role, output, params = _validate_common_node(node, by_id)
    references = reference_ids(node)
    if references:
        allowed = ["referenceImage"] if output in REFERENCE_PROMPT_PRODUCTS | {FRAME, "cover.image", "shot.video"} else []
        if output == "shot.video":
            allowed.append("referenceVideo")
        if not role or set(references) - set(allowed) or (
            output == "shot.video" and {"referenceImage", "referenceVideo"} <= set(references)
        ):
            raise ValueError("此节点不支持所选参考素材组合")
    if role is None:
        return node_id
    if "timelineEdit" in node:
        raise ValueError("时间线只能交给成片节点")
    if params.get("promptModel"):
        raise ValueError(f"节点 {node_id} 不支持此创意提示词模型配置")
    for field, artifact in (("videoModel", "shot.video"), ("voiceModel", "shot.voice"), ("musicModel", "shot.music")):
        if field in params and (output != artifact or params[field] not in MEDIA_CHOICES[field]):
            raise ValueError(f"节点 {node_id} 不支持此执行模型")
    if {"videoResolution", "videoInput"} & params.keys():
        raise ValueError("视频分辨率只能用于镜头视频节点")
    return node_id


def _validate_node(node: Any, by_id: dict) -> str:
    if isinstance(node, dict) and node.get("engine"):
        return validate_engine_node(node, by_id)
    return validate_legacy_role_node(node, by_id)


def _graph(by_id: dict, edges: list) -> tuple[dict, dict, list]:
    incoming = {key: defaultdict(list) for key in by_id}
    successors = defaultdict(list)
    seen = set()
    for edge in edges:
        if not isinstance(edge, dict):
            raise ValueError("连线格式无效")
        source, target = edge.get("from"), edge.get("to")
        if not isinstance(source, str) or not isinstance(target, str) or source not in by_id or target not in by_id:
            raise ValueError("连线引用了不存在的节点")
        contract = _contract(by_id[target])
        artifact = by_id[source]["output"]
        if not contract or artifact not in contract["required"] + contract["optional"]:
            raise ValueError(f"节点 {target} 无法接收 {artifact}")
        if (source, target) in seen or (incoming[target][artifact] and artifact not in contract.get("many", [])):
            raise ValueError(f"节点 {target} 的 {artifact} 输入只能连接一份产物或存在重复连线")
        seen.add((source, target))
        incoming[target][artifact].append(source)
        successors[source].append(target)
    counts = {node_id: sum(map(len, edges_by_type.values())) for node_id, edges_by_type in incoming.items()}
    ready = deque(node_id for node_id, count in counts.items() if count == 0)
    order = []
    while ready:
        node_id = ready.popleft()
        order.append(node_id)
        for target in successors[node_id]:
            counts[target] -= 1
            if counts[target] == 0:
                ready.append(target)
    if len(order) != len(by_id):
        raise ValueError("工作流包含循环连线")
    return incoming, successors, order


def _scope(body: Mapping[str, Any], incoming: dict, successors: dict, order: list) -> list:
    target = body.get("target")
    if target is None:
        return order
    if not isinstance(target, str) or target not in incoming:
        raise ValueError("要运行的节点不存在")
    needed = {target}
    if body.get("downstream") is True:
        for node_id in order:
            if node_id in needed:
                needed.update(successors.get(node_id, []))
    for node_id in reversed(order):
        if node_id in needed:
            needed.update(source for ids in incoming[node_id].values() for source in ids)
    return [node_id for node_id in order if node_id in needed]


def _source(node: dict, engine: CrewOrchestrator, media_root: Path | None) -> Any:
    if node["output"] == FRAME:
        path = frame_path(media_root, node.get("frame", "")) if media_root is not None else None
        if path is None:
            raise ValueError("请上传可用的镜头首帧")
        return path
    text = node["text"].strip()
    if not text:
        raise ValueError("请填写文本")
    if node["output"] == SOURCE:
        return text
    engine.bind("screenwriter", role_implementation("screenwriter", "default")(introduce_flaw=False))
    stage = engine.run_stage("screenwriter", "script.draft", {"source.novel": text, "episodeId": node.get("episodeId", "E01")})
    if not stage.ok:
        raise ValueError(stage.error)
    draft = engine.blackboard.value("script.draft")
    if node.get("engine"):
        from little_crew.runtime.voice_track import parse_dialogue
        from little_crew.agent.manuscript import prose_dialogue

        draft = replace(draft, scenes=tuple({**row, "dialogue": prose_dialogue(row["text"])
            if row.get("heading", "").startswith("原文段落 ") else [
            {"character": line["character"], "line": line["text"]}
            for line in parse_dialogue(row.get("text", ""))
        ]} for row in draft.scenes))
    return draft


def _role(run: RoleRun, contract: dict) -> Any:
    if run.node.get("freeCreation"):
        from little_crew.runtime.workflow_engines.free import create_media, create_text

        return create_text(run) if run.output == "script.draft" else create_media(run)
    draft = run.payload.get(SCRIPT)
    if draft is not None and run.node.get("scene") is not None:
        scene_num = run.node["scene"]
        rows = tuple(row for row in draft.scenes if row.get("index") == scene_num)
        if not rows and isinstance(scene_num, int) and 1 <= scene_num <= len(draft.scenes) and all(
            row.get("index") is None for row in draft.scenes
        ):
            rows = (draft.scenes[scene_num - 1],)
        if not rows:
            raise ValueError(f"剧本中没有场次 {scene_num}")
        draft = replace(draft, scenes=rows)
    if draft is not None:
        run.payload.update({SCRIPT: draft, "script.draft": draft})
    role = _node_role(run.node)
    if role != run.node["role"]:
        run.node = {**run.node, "role": role}
    if role in ROLE_RUNNERS:
        return ROLE_RUNNERS[role](run)
    return run.run(contract["capability"], run.output)


def _input_value(artifact: str, value: Any, root: Path | None) -> Any:
    if artifact == FRAME and isinstance(value, dict) and root is not None:
        return media_path(root, value["image"])
    return value


def _local_inputs(node: dict) -> tuple[str, set[str]]:
    """Return the required ports that the engine can satisfy from node inputs."""
    if not node.get("engine"):
        direct_frame = node.get("referenceImage") or node.get("referenceVideo")
        return "", {FRAME} if direct_frame and node["output"] in {"cover.image", "shot.video"} else set()
    output, params = node["output"], node["params"]
    brief = (node.get("sourceText") or (params.get("text") if output == "shot.music" else "") or "").strip()
    image = uploaded_images(node) or node.get("seriesReferenceIds")
    video, audio = (node.get(key) for key in ("referenceVideo", "referenceAudio"))
    contract = _contract(node)
    inputs = set()
    if brief or (image and output in REFERENCE_PROMPT_PRODUCTS):
        inputs.update({SCRIPT, "script.draft", "shot.list", "scene.library"})
    if image and output in {"previs.layouts", FRAME}:
        inputs.add("shot.list")
    if audio and output == "shot.voice":
        inputs.add(SCRIPT)
    if audio and output == "shot.music":
        inputs.add("shot.list")
    if video or "timelineEdit" in node:
        inputs.update({"shot.video", "episode.master"})
    if image or (output == "shot.video" and video) or (brief and output in {"cover.image", "shot.video"}):
        inputs.add(FRAME)
    if output == "shot.video" and params.get("videoModel", "").startswith(REGISTRY_VIDEO):
        inputs.add(FRAME)
    if node.get("adoptReference") is True:
        inputs.update(contract.get("required", ()))
        if alternatives := contract.get("any"):
            inputs.add(alternatives[0])
    return brief, inputs & set(contract.get("required", []) + contract.get("optional", []) + contract.get("any", []))


def _attach_local_inputs(run: RoleRun, brief: str, available: set[str]) -> None:
    node, payload, output = run.node, run.payload, run.output
    absent = available - payload.keys()
    episode = node["episodeId"]
    if brief and output in ("script.draft", SCRIPT):
        payload.setdefault("source.novel", brief)
    if brief and output == "shot.voice" and SCRIPT in absent:
        lines = []
        for row in brief.splitlines():
            if not row.strip():
                continue
            match = re.fullmatch(r"\s*([^：:]{1,30})[：:]\s*(.+)", row)
            character, line = match.groups() if match else ("旁白", row.strip())
            lines.append({"character": character.strip(), "line": line.strip().strip("「」“”")})
        draft = _source({"output": SCRIPT, "text": brief, "episodeId": episode, "engine": node["engine"]},
                        CrewOrchestrator(registry=run.engine.registry), run.media_root)
        payload[SCRIPT] = replace(draft, scenes=({**draft.scenes[0], "dialogue": lines},))
        return
    if brief or absent & {SCRIPT, "script.draft", "shot.list", "scene.library"}:
        text = brief or "沿用参考图的外观与构图"
        if output in {"character.sheet", "character.anchor_set"} and "@" not in text:
            text = f"@{run.params.get('title') or '角色'} {text}"
        # Use the same scene and dialogue normalization as an imported script.
        if output != "shot.voice" and node.get("scene") and not re.match(r"\s*\[场", text):
            text = f"[场{node['scene']}] 新场景\n{text}"
        draft = None
        if absent & {SCRIPT, "script.draft", "shot.list", "scene.library"} or output in {"lighting.plan", "previs.layouts"}:
            draft = _source({"output": SCRIPT, "text": text, "episodeId": episode, "engine": node["engine"]},
                            CrewOrchestrator(registry=run.engine.registry), run.media_root)
            scene = draft.scenes[0]
        for kind in absent & {SCRIPT, "script.draft"}:
            payload[kind] = draft
        if draft and output in {"lighting.plan", "previs.layouts"}:
            payload.setdefault(SCRIPT, draft)
        if "scene.library" in absent:
            payload["scene.library"] = {"scenes": [{"sceneId": row["id"], "space": row["text"]} for row in draft.scenes]}
        if "shot.list" in absent:
            shot_id = (node.get("shotIdentity") or {}).get("id") or f"SH-{episode}-manual-{run.params.get('shotNumber', 1):03d}"
            seconds = node.get("seconds", 4)
            characters = _characters_of(scene)
            if output == "previs.layouts" and not characters:
                characters = ("占位角色",)
            sizes = (("特写", "close"), ("全景", "wide"), ("远景", "wide"))
            if output == FRAME:
                sizes = (("插入镜头", "insert"), ("中近景", "medium_close"), *sizes)
            size = next((size for word, size in sizes if word in brief), "")
            if not size and output == "previs.layouts" and (reference := run.reference_image()):
                from PIL import Image

                with Image.open(reference) as image:
                    size = "wide" if image.width >= image.height * 1.5 else "medium_close" if image.height > image.width else "medium"
            from little_crew.agent.shot_direction import blocking_action, blocking_camera

            action = blocking_action(brief)
            movement = blocking_camera(brief) or ("follow" if action in {"walk", "run"} else "static")
            if movement == "push_in":
                movement = "dolly_in"
            shot = Shot(frm="engine", to="*", shot_id=shot_id, scene_id=scene["id"], shot_size=size or "medium",
                        camera_movement=movement, action=action, duration_sec=seconds, characters=characters, description=text[:280])
            payload["shot.list"] = ShotList(frm="engine", to="*", episode_id=episode, shots=(shot,), total_seconds=seconds)
            payload["workflow.localShot"] = True
    if node.get("referenceVideo") and output in {"episode.master", "review.precompose", "review.verdict", "compliance.report"}:
        url = "/v1/workflow-media/" + node["referenceVideo"]
        media_path(run.directory(), url)
        clip = {"video": url, "seconds": 6, "fps": 24}
        if output == "compliance.report":
            payload.setdefault("episode.master", clip)
        else:
            payload["shot.video"] = [*payload.get("shot.video", []), clip]
    if uploaded_images(node) and output in {"continuity.report", "review.precompose", "review.verdict", "compliance.report"}:
        payload[FRAME] = [*payload.get(FRAME, []), *run.reference_images()]
    if node.get("referenceAudio") and output == "episode.master":
        url = "/v1/workflow-media/" + node["referenceAudio"]
        media_path(run.directory(), url)
        payload.setdefault("shot.music", {"audio": url})


def _reference_for_attempt(node, key, previous, *, force, explicit_images):
    """Keep committed identities. An unapproved local casting attempt is not a lock."""
    if not previous or key.get("locationId"):
        return previous
    if (force and node["output"] == "character.anchor_set" and node.get("episodeId")
            and previous.get("episode") == node["episodeId"]
            and not previous.get("approved") and not previous.get("pinned")
            and not node.get("reuseSeriesDesign") and not key.get("change")
            and not node.get("mediaRevision") and not explicit_images):
        return None
    if force or "design" in key and previous.get("approved"):
        return {**previous, "exact": False}
    return previous


def execute_node_workflow(body: Mapping[str, Any], *, media_root: Path | None = None,
                          render_image: Callable[[dict], Path] | None = None,
                          cache_dir: Path | None = None,
                          on_node: Callable[[str, dict], None] | None = None,
                          on_previs: Callable[[str, dict, int, int], None] | None = None,
                          before_node: Callable[[str], None] | None = None,
                          on_boundary: Callable[[], bool] | None = None,
                          try_dispatch: Callable[[], bool | None] | None = None,
                          cancel: Callable[[], bool] | None = None,
                          provider_board: str = "",
                          provider_boundary: Callable[[str], bool | None] | None = None,
                          on_receipt: Callable[[str, dict], None] | None = None,
                          on_model: Callable[[str, str], None] | None = None,
                          limits: tuple[int, int] = WORKFLOW_LIMITS, allow_vision: bool = False,
                          series_assets: Mapping[str, dict] | None = None, series_dir: Path | None = None,
                          text_revisions: Mapping[str, Any] | None = None,
                          restored_text: Mapping[str, dict] | None = None,
                          restored_hashes: Mapping[str, str] | None = None,
                          repair_storyboards: Mapping[str, dict] | None = None,
                          media_revisions: Mapping[str, dict] | None = None,
                          frame_patch: dict | None = None,
                          review_interval: tuple[float, float] | None = None,
                          frame_anchors: Mapping[str, dict] | None = None,
                          repair_targets: frozenset[str] = frozenset(),
                          batch_targets: frozenset[str] = frozenset(),
                          max_workers: int = 1) -> dict[str, Any]:
    nodes, edges = body.get("nodes"), body.get("edges", [])
    max_nodes, max_edges = limits
    if not isinstance(nodes, list) or not 1 <= len(nodes) <= max_nodes:
        raise ValueError(f"工作流支持 1–{max_nodes} 个节点")
    if not isinstance(edges, list) or len(edges) > max_edges:
        raise ValueError(f"工作流支持最多 {max_edges} 条连线")
    by_id: dict[str, dict] = {}
    for node in nodes:
        by_id[_validate_node(node, by_id)] = node
    if sum(node["output"] == "shot.list" for node in by_id.values()) > 1:
        raise ValueError("一集只使用一张镜头表。请把首帧设计师接到同一张表。")

    incoming, successors, order = _graph(by_id, edges)
    order = _scope(body, incoming, successors, order)
    targets = batch_targets | repair_targets | ({body["target"]} if body.get("target") else set())
    if any(by_id[key]["output"] == "episode.master" and (not body.get("reuseInputs") or key in targets)
           for key in order):
        from little_crew.runtime.editor_backend import require_enabled as require_film
        require_film()
    if any(by_id[key]["output"] == "previs.layouts" for key in order):
        from little_crew.agent.blender_plugin import require_enabled
        require_enabled()
    registry = build_registry()
    ffmpeg = find_ffmpeg() if any(by_id[key]["output"] in {"shot.video", "episode.master", "shot.music", "shot.voice",
                                                           "review.precompose", "review.verdict", "compliance.report"}
                                  for key in order) else None
    values: dict[str, Any] = {}
    results: dict[str, Any] = {}
    hashes: dict[str, str] = {}
    cached_run = cache_dir is not None and media_root is not None
    series_assets = series_assets or {}
    text_revisions = text_revisions or {}

    def record(node_id: str, result: dict) -> None:
        if (result.get("status") == "ready" and result.get("type") == "shot.list"
                and isinstance(result.get("value"), dict) and result["value"].get("shots")):
            from little_crew.runtime.shot_execution import storyboard
            from little_crew.runtime.episode_continuity import hashes as shot_hashes
            result["executionPlans"] = storyboard(result["value"]["shots"])
            result["shotHashes"] = shot_hashes(result["value"]["shots"])
        if result.get("status") == "ready" and hashes.get(node_id):
            result["contentHash"] = hashes[node_id]
        results[node_id] = result
        if on_node is not None:
            on_node(node_id, result)

    def run_node(node_id: str) -> dict:
        node = by_id[node_id]
        snapshot = (media_revisions or {}).get(node_id)
        revision = node.get("mediaRevision") or (snapshot or {}).get("resumeRevision")
        if revision:
            if not snapshot or snapshot["type"] != node["output"]:
                return {"status": "blocked", "error": "所采用的媒体版本未通过校验"}
            value = snapshot["value"]
            if node["output"] == "shot.video":
                from little_crew.runtime import motion_timeline
                value = motion_timeline.refresh(media_root, ffmpeg, value)
            if "shotNumber" in value and node["params"].get("shotNumber"):
                value = {**value, "shotNumber": node["params"]["shotNumber"]}
            values[node_id] = value
            hashes[node_id] = engine_node_cache.fingerprint(value, media_root)
            return {"status": "ready", "type": node["output"], "value": value, "cacheHit": True,
                    "mediaRevision": revision, "repairAttempt": snapshot["attempt"],
                    "evidence": snapshot["evidence"], "costCny": 0, "seconds": 0}
        if node_id in text_revisions:
            value = text_revisions[node_id]
            values[node_id] = value
            if media_root is not None:
                hashes[node_id] = engine_node_cache.fingerprint(value, media_root)
            return {"status": "ready", "type": node["output"], "value": as_data(value), "textRevision": node["textRevision"],
                    "evidence": {"provider": node.get("role") or "uploaded-script", "engine": node.get("engine", "text"), "model": "用户编辑"},
                    "costCny": 0, "seconds": 0}
        if restored_text and node_id in restored_text:
            previous_text = restored_text[node_id]
            hashes[node_id] = previous_text["contentHash"]
            values[node_id] = previous_text["restored"]
            return {"status": "ready", "type": node["output"], "value": previous_text["value"],
                    "cacheHit": True, "costCny": 0, "seconds": 0, "evidence": previous_text.get("evidence") or {},
                    "restoredFrom": previous_text["runId"]}
        binding = node.get("sceneBinding")
        if series_dir and media_root and binding and node["output"] == "previs.layouts" and node.get("inputMode") != "manual":
            try:
                with series_continuity.asset_slot(series_dir, "previs.layouts", {"identity": series_continuity.geometry_scope(binding)}):
                    geometry = series_continuity.load_scene_geometry(series_dir, binding)
                    reference = series_continuity.resolve(series_dir, media_root, "scene.image",
                        series_continuity.reference_key("scene.image", binding["location"], binding=binding))
                    node = {**node, "sharedSceneGeometry": geometry, "sharedSceneReference": reference}
                    return execute_node(node_id, node, scene_store=series_dir)
            except (OSError, ValueError, series_bible.LedgerLockTimeout) as exc:
                return {"status": "failed", "error": f"读取系列白模失败：{exc}"}
        key = node.get("seriesReference")
        # Explicit adoption is local to this node. It must neither resolve an older master
        # nor promote the selected file to the shared geometry version.
        if node.get("adoptReference") and node["output"] in {"scene.image", "prop.image"}:
            return execute_node(node_id, node)
        if (not series_dir or not media_root or not key or not key["identity"]
                or node.get("inputMode") == "manual" and not key.get("locationId") or node.get("seriesAssetId")):
            return execute_node(node_id, node)
        product = node["output"]
        if not node.get("reuseSeriesDesign") and (style := node["params"].get("prompt")):
            key = {**key, "style": series_continuity.name_key(style)}
        if node.get("visualBible"):
            from little_crew.runtime.series_profiles import reference_style
            key = {**key, "style": reference_style(key["style"], node["visualBible"])}
        explicit_images = uploaded_images(node) or node.get("seriesReferenceIds")
        four_view = None
        if product == "character.anchor_set" and not node.get("adoptReference"):
            for src in incoming[node_id].get("character.sheet", []):
                library = as_data(values.get(src)) or {}
                if library.get("characterSkill") in ("clean", "dream"):
                    four_view = next((s.get("designCard") for s in library["sheets"]
                                      if s["name"] == node["seriesLabel"]), None)
        brief = node.get("sourceText", "")
        # A supplied picture or a new design brief may establish a separate variant.
        if not key.get("locationId") and (explicit_images or brief or any(field in node["params"] for field in ("width", "height", "viewGrid"))):
            key = {**key, "design": engine_node_cache.fingerprint(
                {"brief": brief, "images": explicit_images, "params": {field: node["params"][field] for field in
                 ("width", "height", "viewGrid") if field in node["params"]}}, media_root)}
        if four_view:
            key = {**key, "design": engine_node_cache.fingerprint(
                [key.get("design"), node.get("characterReferenceUse"), four_view], media_root)}
        try:
            with series_continuity.asset_slot(series_dir, product, key):
                if on_boundary is not None and not on_boundary():
                    return {"status": "blocked", "error": "运行已停止"}
                previous = None if explicit_images and not key.get("locationId") else series_continuity.resolve(
                    series_dir, media_root, product, key, series_assets.values(), brief=node.get("creationBrief", ""))
                override = body.get("force") is True and node_id in targets
                if four_view and previous:
                    if not previous.get("approved"):
                        previous = None
                    elif (override or previous["value"]["sheet"].get("designCard") != four_view):
                        previous = {**previous, "exact": False}
                else:
                    previous = _reference_for_attempt(node, key, previous, force=override, explicit_images=explicit_images)
                result = execute_node(node_id, node, previous=previous)
                if result["status"] == "ready" and (not previous or not previous["exact"]
                        or key.get("locationId") and not previous.get("pinned")):
                    try:
                        asset_library.archive(series_dir, media_root, node["episodeId"], [{
                            **result, "title": f"{series_continuity.LABELS[product]} · {node['seriesLabel']}"
                        }], continuity=key, auto=True)
                    except (OSError, ValueError, series_bible.LedgerLockTimeout) as exc:
                        result["assetWarning"] = f"系列参考图归档失败：{exc}"
                return result
        except (OSError, ValueError, series_bible.LedgerLockTimeout) as exc:
            return {"status": "failed", "error": f"读取系列参考图失败：{exc}"}

    def execute_node(node_id: str, node: dict, *, previous: dict | None = None, scene_store: Path | None = None) -> dict:
        contract = _contract(node)
        wiring = incoming[node_id]
        for src in wiring.get("character.anchor_set", []):
            candidate = values.get(src)
            if (isinstance(candidate, dict) and (candidate.get("fourView") or {}).get("status") == "candidate"
                    and not any(not asset.get("removed") and candidate.get("image") in
                                (asset.get("image"), asset.get("originImage")) for asset in series_assets.values())):
                return {"status": "blocked", "error": "请先在角色参考图中点击「登记为角色定妆」，再继续制作。"}

        def publish(value, result):
            from little_crew.runtime.crew_selfcheck import inspect

            inputs = {}
            if node["output"] in ("production.schedule", "post.plan") and wiring.get("shot.list"):
                inputs["shot.list"] = as_data(values[wiring["shot.list"][0]])
            check = inspect(node, result.get("value"), inputs)
            if check:
                result["selfCheck"] = check
                if check["status"] == "blocked":
                    result.update(status="failed", error="交付自检未通过：" + check["detail"], retryable=False)
                    return result
            values[node_id] = value
            return result

        brief, manual_inputs = _local_inputs(node)
        supplied = set(wiring) | manual_inputs
        series_asset = series_assets.get(node.get("seriesAssetId"))
        if series_asset:
            supplied.add(SCRIPT)
        missing = [key for key in contract.get("required", []) if key not in supplied]
        alternatives = contract.get("any", [])
        if alternatives and not supplied.intersection(alternatives):
            if not node.get("adoptReference"):
                missing.append(" 或 ".join(alternatives))
        failed = [source for ids in wiring.values() for source in ids if source not in values]
        if missing or failed:
            if missing:
                reason = "缺少输入：" + "、".join(missing)
                if node.get("engine"):
                    reason += "。请填写创作内容、上传此引擎支持的素材，或连接对应上游。"
            else:
                reason = "上游产物待就绪：" + "、".join(failed)
                if body.get("reuseInputs") and node_id in targets:
                    reason += "。可先生成上游产物，或选择「补齐上游并运行」。"
            return {"status": "blocked", "error": reason}
        identity = node.get("shotIdentity")
        if node.get("pairedShot") and not (identity and wiring.get("shot.list")):
            return {"status": "blocked", "error": "两镜一条需要连接完整镜头表"}
        if identity and wiring.get("shot.list"):
            shot_list = values[wiring["shot.list"][0]]
            shot_index = node["params"]["shotNumber"] - 1
            if (not 0 <= shot_index < len(shot_list.shots)
                    # Old canvases store only the raw signature. Also bind derived inputs below.
                    or (engine_node_cache.shot_signature(shot_list.shots[shot_index]) != identity["signature"]
                        and engine_node_cache.shot_signature(shot_list.shots[shot_index],
                            shot_list.shots[shot_index - 1] if shot_index else None) != identity["signature"])
                    or "props" in identity and identity["props"] != shot_prop_refs(shot_list.shots[shot_index].as_dict())):
                return {"status": "blocked", "error": "镜头表已更新，请重新编排后运行"}
            if pair := node.get("pairedShot"):
                if (shot_index + 1 >= len(shot_list.shots)
                        or shot_list.shots[shot_index + 1].shot_id != pair["id"]
                        or engine_node_cache.shot_signature(shot_list.shots[shot_index + 1],
                                                            shot_list.shots[shot_index]) != pair["signature"]):
                    return {"status": "blocked", "error": "第二镜已变化，请更新分镜后运行"}
        if (node["output"] in (FRAME, "shot.video") and wiring.get("shot.list")
                and not (node.get("freeCreation") or node.get("adoptReference") or node.get("frame")
                         or node.get("inputMode") == "manual")):
            from little_crew.runtime.episode_continuity import preflight
            from little_crew.runtime.shot_handoff import resolve_opening
            listing = values[wiring["shot.list"][0]].shots
            start_index = node.get("params", {}).get("shotNumber", 1) - 1
            for pos in range(start_index, min(len(listing), start_index + (2 if node.get("pairedShot") else 1))):
                try:
                    preflight(resolve_opening(node, listing[pos].as_dict(), listing[pos-1].as_dict() if pos else None))
                except ValueError as exc:
                    return {"status": "blocked", "error": f"场记 · 第 {pos+1} 镜 · {exc}", "retryable": False}
        started = perf_counter()
        cache_key = ""
        preferred_anchors = []
        selected_anchors = [series_assets[key] for key in node.get("seriesReferenceIds", []) if key in series_assets]
        frame_refs = {}
        if (series_assets and node.get("engine") and not node.get("freeCreation") and node["output"] == FRAME and node.get("inputMode") != "manual"
                and not (node.get("adoptReference") or node.get("frame") or wiring.get(FRAME))):
            shot_sources = wiring.get("shot.list")
            if shot_sources:
                listing = values[shot_sources[0]]
                index = node["params"]["shotNumber"] - 1
                cast = listing.shots[index].characters if index < len(listing.shots) else ()
            else:
                cast = _characters_of({"text": brief})
            linked_sources = wiring.get("character.anchor_set")
            linked = [values[source] for source in linked_sources or ()]
            preferred_anchors = series_characters.match_assets(series_assets.values(), cast, linked=[*linked, *selected_anchors])
        frame_plan = node.get("seriesFrame")
        shot_sources = wiring.get("shot.list")
        if (series_dir and media_root and frame_plan and shot_sources and node.get("inputMode") != "manual"
                and not (uploaded_images(node) or selected_anchors or node.get("frame") or wiring.get(FRAME))):
            shots = values[shot_sources[0]].shots
            shot_index = node["params"]["shotNumber"] - 1
            if 0 <= shot_index < len(shots):
                try:
                    frame_refs = series_continuity.frame_references(series_dir, media_root, frame_plan, shots[shot_index],
                        {key: [values[source] for source in ids] for key, ids in wiring.items()}, preferred_anchors,
                        brief=node.get("creationBrief", ""))
                except ValueError as exc:
                    return {"status": "blocked", "error": str(exc)}
        if (node.get("creationBrief") and node["output"] in {"character.anchor_set", FRAME}
                and not node.get("adoptReference") and node.get("inputMode") != "manual"):
            sheets = []
            wardrobe = (frame_plan or {}).get("wardrobe") or {}
            if node["output"] == FRAME:
                bound = [values[src] for src in wiring.get("character.anchor_set", [])]
                sheets.extend(a.get("sheet") for a in [*bound, *preferred_anchors, *selected_anchors])
                listing = values[shot_sources[0]].shots if shot_sources else ()
                index = node["params"].get("shotNumber", 0) - 1
                cast_names = listing[index].characters if 0 <= index < len(listing) else None
            else:
                title = node.get("seriesLabel") or node["params"].get("title")
                cast_names = [title] if title else None
                if title and (node.get("seriesReference") or {}).get("change"):
                    wardrobe = cast_names
                if previous:
                    sheets.append(previous["value"].get("sheet"))
                if series_asset:
                    sheets.append(series_asset.get("sheet"))
            for src in wiring.get("character.sheet", []):
                library = as_data(values[src])
                if isinstance(library, dict):
                    sheets.extend(library.get("sheets") or [])
            try:
                series_continuity.character_preflight(node["creationBrief"], sheets, cast=cast_names, wardrobe=wardrobe)
            except ValueError as exc:
                return {"status": "blocked", "error": str(exc)}
        if cached_run:
            input_hashes = {key: [hashes[source] for source in ids] for key, ids in wiring.items()}
            try:
                if previous or frame_refs:
                    input_hashes["series.continuity"] = [engine_node_cache.fingerprint([previous, frame_refs], media_root)]
                if preferred_anchors:
                    input_hashes["series.characterReferences"] = [
                        engine_node_cache.fingerprint(asset, media_root) for asset in preferred_anchors
                    ]
                if selected_anchors:
                    input_hashes["series.selectedCharacters"] = [
                        engine_node_cache.fingerprint(asset, media_root) for asset in selected_anchors
                    ]
                if series_asset:
                    input_hashes["series.characterAsset"] = [
                        engine_node_cache.fingerprint({key: series_asset[key] for key in ("image", "sheet")}, media_root)
                    ]
            except (OSError, ValueError) as exc:
                return {"status": "failed", "error": f"节点参考素材不可用：{exc}"}
            if node.get("directorRequireReview") and "timelineEdit" in node:
                try:
                    input_hashes["timeline.video"] = [engine_node_cache.fingerprint(
                        [row["source"] for row in node["timelineEdit"]["clips"]], media_root)]
                except (OSError, ValueError):
                    return {"status": "failed", "error": "剪辑台视频素材已不可用，请检查后重新审核"}
            cache_node = node
            if node["output"] == "continuity.report":
                # The evidence embeds media URLs and node IDs, even for identical pixels.
                cache_node = {**node, "boundarySources": [
                    (source, values[source].get(field), incoming[source].get(FRAME, ()))
                    for kind, field in ((FRAME, "image"), ("shot.video", "video"))
                    for source in wiring.get(kind, ()) if isinstance(values[source], dict)
                ]}
            if (node["output"] in {FRAME, "shot.video"} and shot_sources
                    and not (node.get("freeCreation") or node.get("adoptReference") or node.get("frame"))):
                from little_crew.runtime.opening_continuity import opening_sensitive

                items = values[shot_sources[0]].shots
                idx = node.get("params", {}).get("shotNumber", 1) - 1
                if 0 <= idx < len(items):
                    span = items[idx:idx + (2 if node.get("pairedShot") else 1)]
                    if node.get("continuityEdits") or any(opening_sensitive(shot.as_dict()) for shot in span):
                        input_hashes["shot.opening"] = ["opening/v1"]
                    if idx == 0 and node.get("openingState"):
                        input_hashes["episode.opening"] = [engine_node_cache.fingerprint(node["openingState"], media_root)]
                if 0 <= idx < len(items) and (node["output"] == FRAME or
                        str(node.get("params", {}).get("videoModel", "")).startswith("registry-video:")):
                    from little_crew.runtime.prompt_compiler import VERSION, VIDEO_VERSION
                    input_hashes["shot.prompt"] = [VERSION if node["output"] == FRAME else VIDEO_VERSION]
                if node["output"] == FRAME and 0 <= idx < len(items):
                    direction = items[idx].as_dict().get("direction") or {}
                    if any(k in direction for k in ("startState", "eyeline", "openingLight")):
                        input_hashes["shot.composition"] = ["composition/v1"]
                if 0 <= idx < len(items):
                    from little_crew.runtime.shot_execution import prompt_affected
                    from little_crew.runtime.shot_handoff import resolve_opening
                    for pos in range(idx, min(len(items), idx + (2 if node.get("pairedShot") else 1))):
                        effective = resolve_opening(node, items[pos].as_dict(), items[pos - 1].as_dict() if pos else None)
                        if prompt_affected(effective, still=node["output"] == FRAME):
                            input_hashes["shot.directing"] = ["directing/v1"]
                        handoff = effective.get("handoff")
                        if pos == idx and pos and handoff:
                            if node["output"] == FRAME and handoff.get("startState"):
                                input_hashes["shot.composition"] = ["composition/v1"]
                            input_hashes["shot.handoff"] = [engine_node_cache.fingerprint(handoff, media_root)]
            if identity:
                if "shot.list" in input_hashes:
                    input_hashes["shot.list"] = [identity["signature"]]
                    if node["output"] in {"shot.image", "shot.video"}:
                        # The stable graph identity predates camera/lighting fields. Include them
                        # in the per-shot cache without invalidating stored storyboard identities.
                        shot_data = values[wiring["shot.list"][0]].shots[node["params"]["shotNumber"] - 1].as_dict()
                        camera = {key: shot_data.get(key) for key in (
                            "cameraAngle", "angleDeg", "lensMm", "special", "motionAmplitude", "cameraRecipe",
                            "lighting", "colorPreset", "stylePreset", "transition", "cutOnAction")}
                        input_hashes["shot.camera"] = [engine_node_cache.fingerprint(camera, media_root)]
                        if node.get("pairedShot"):
                            other = values[wiring["shot.list"][0]].shots[node["params"]["shotNumber"]].as_dict()
                            other_camera = {k: other.get(k) for k in camera}
                            input_hashes["shot.camera"].append(engine_node_cache.fingerprint(other_camera, media_root))
                cache_node = {**node, "params": {key: value for key, value in node["params"].items() if key != "shotNumber"}}
            if all(all(entries) for entries in input_hashes.values()):
                # A confirmed patch is a new version of this node, not a separate cache namespace.
                # The approved repair is forced. Its output must remain discoverable
                # under the edited node key on a subsequent reuse-only continuity check.
                cache_key = engine_node_cache.key_for(cache_node, input_hashes)
                force_node = (bool(frame_patch and node_id == body.get("target")) or body.get("force") is True and (node_id in targets or
                              node_id == body.get("repairFrameNodeId"))
                              and node_id not in body.get("recoveredReady", ()))
                try:
                    hit = None if force_node else (
                        engine_node_cache.load(cache_dir, cache_key, node["output"], media_root))
                except (OSError, ValueError) as exc:
                    return {"status": "failed", "error": f"节点缓存读取失败：{exc}"}
                if hit is not None:
                    if restored_hashes and node_id in restored_hashes and hit[1] != restored_hashes[node_id]:
                        return {"status": "blocked", "error": "缓存已被另一版本替换，请核对原产物，未重新生成。"}
                    value, hashes[node_id], evidence = hit
                    if node["output"] == "shot.video" and isinstance(value, dict):
                        from little_crew.runtime import motion_timeline
                        refreshed = motion_timeline.refresh(media_root, ffmpeg, value)
                        if refreshed is not value:
                            value = refreshed
                            hashes[node_id] = engine_node_cache.fingerprint(value, media_root)
                    if identity and isinstance(value, dict) and value.get("shotNumber") != node["params"]["shotNumber"]:
                        value = {**value, "shotNumber": node["params"]["shotNumber"]}
                        hashes[node_id] = engine_node_cache.fingerprint(value, media_root)
                    return publish(value, {"status": "ready", "type": node["output"], "value": as_data(value),
                                           "cacheHit": True, "evidence": evidence, "costCny": 0, "seconds": 0})
        if node_id in body.get("recoveredReady", ()) and node.get("role") is not None:
            return {"status": "blocked", "error": "原任务已完成节点的缓存已失效，请核对原产物，未重新生成。"}
        if (body.get("reuseInputs") and node_id not in targets
                and node.get("role") is not None and not node.get("adoptReference")
                and not (previous and previous["exact"])):
            if node["output"] == "shot.list" and node_id in (repair_storyboards or {}) and cached_run:
                # The frame consumer still checks the shot signature and prop identities.
                from little_crew.runtime.workflow_text_artifacts import restore
                try:
                    listing = restore("shot.list", repair_storyboards[node_id])
                    hashes[node_id] = engine_node_cache.fingerprint(listing, media_root)
                except (KeyError, TypeError, ValueError, OSError):
                    return {"status": "blocked", "error": "原返工镜头表不可用，请核对原任务"}
                values[node_id] = listing
                return {"status": "ready", "type": "shot.list", "value": as_data(listing), "cacheHit": True,
                        "evidence": {"provider": "repair/original-storyboard"}, "costCny": 0, "seconds": 0}
            return {"status": "blocked", "error": "上游暂无可复用产物"}
        engine = CrewOrchestrator(registry=registry)
        providers: list[str] = []
        run: RoleRun | None = None
        try:
            if before_node is not None and not (
                body.get("reuseInputs") and node.get("role") is None and node_id not in targets
            ):
                before_node(node_id)
            pure_series = bool(
                series_asset and "seriesRevision" not in node and not node.get("adoptReference")
                and not (node.get("sourceText") or node["params"].get("prompt", "")).strip()
                and not uploaded_images(node)
            )
            if series_asset and "seriesRevision" in node:
                run = RoleRun(engine, node, {}, media_root, ffmpeg, render_image, providers)
                value = revise_character_reference(run, series_asset)
            elif pure_series:
                value = {key: series_asset[key] for key in ("image", "sheet")}
                value["seriesAssetId"] = series_asset["id"]
                providers.append("series/character-reference")
            elif contract:
                many = contract.get("many", [])
                payload = {}
                for key, ids in wiring.items():
                    entries = [_input_value(key, values[source], media_root) for source in ids]
                    payload[key] = entries if key in many else entries[0]
                effective_node = node
                if series_asset and not node.get("adoptReference"):
                    if "character.sheet" not in payload and series_asset.get("sheet"):
                        payload["character.sheet"] = {"count": 1, "sheets": [series_asset["sheet"]]}
                    if asset_image := series_asset.get("image"):
                        asset_filename = asset_image.rsplit("/", 1)[-1]
                        merged_images = list(dict.fromkeys([asset_filename, *uploaded_images(node)]))
                        effective_node = {**node, "referenceImages": merged_images}
                        effective_node.pop("referenceImage", None)
                if node["role"] == "camera_operator" and wiring.get(FRAME):
                    frame_id = wiring[FRAME][0]
                    original = values[frame_id]
                    payload["workflow.frame"] = original if isinstance(original, dict) else {}
                if node["output"] == "cover.image" and wiring.get(FRAME):
                    payload["workflow.coverReviews"] = [
                        values[source].get("visualReview") if isinstance(values[source], dict) else None
                        for source in wiring[FRAME]
                    ]
                if node["output"] == "continuity.report":
                    payload["workflow.continuityMedia"] = [
                        {**values[source], "nodeId": source,
                         "frameNodeId": next(iter(incoming[source].get(FRAME, ())), None)}
                        for kind in (FRAME, "shot.video") for source in wiring.get(kind, ())
                        if isinstance(values[source], dict)
                    ]
                    payload["workflow.continuityPlanNode"] = next(iter(wiring.get("shot.list", ())), None)
                if preferred_anchors:
                    payload["workflow.seriesCharacters"] = preferred_anchors
                if selected_anchors:
                    payload["workflow.selectedCharacters"] = selected_anchors
                if previous:
                    payload["workflow.seriesReference"] = previous
                if frame_refs:
                    payload["workflow.seriesFrame"] = frame_refs
                if scene_store:
                    payload["workflow.sceneStore"] = scene_store
                if node.get("engine"):
                    payload["episodeId"] = node["episodeId"]
                    if node.get("shotCounts"):
                        payload["workflow.shotCounts"] = node["shotCounts"]
                    if node.get("storyboardCapacity"):
                        payload["workflow.storyboardDriven"] = True
                        payload["workflow.storyboardPace"] = node.get("storyboardPace")
                preview = partial(on_previs, node_id) if on_previs and node["output"] == "previs.layouts" else None
                vision = None
                if node.get("visionModel"):
                    if not allow_vision:
                        raise ValueError("请从引擎画布确认并调用视觉模型")
                    from little_crew.agent.llm import LlmClient

                    vision = LlmClient(node["visionModel"])
                    tuning = node.get("params", {})
                    vision.model_parameters = {key: tuning[field] for key, field in
                                               (("temperature", "visionTemperature"), ("reasoningEffort", "visionEffort"),
                                                ("maxTokens", "visionMaxTokens")) if field in tuning}
                run = RoleRun(engine, effective_node, payload, media_root, ffmpeg, render_image, providers, preview, vision)
                if frame_patch and node_id == body.get("target"):
                    run.frame_patch = frame_patch
                run.frame_anchor = (frame_anchors or {}).get(node_id)
                if review_interval and node_id == body.get("target") and node["output"] == "shot.video":
                    run.review_interval = review_interval
                if effective_node.get("engine") and not effective_node.get("freeCreation"):
                    _attach_local_inputs(run, brief, manual_inputs)
                for key, value in payload.items():
                    engine.blackboard.put(key, value, owner=(wiring.get(key) or [node_id])[0])
                value = _role(run, contract)
                if node.get("checkConsistency") and node["output"] in {"scene.image", "prop.image", "character.anchor_set"}:
                    from little_crew.runtime.workflow_engines.image import review_generated_reference
                    value = review_generated_reference(run, value)
                if run.generation_details and isinstance(value, dict):
                    value["generationDetails"] = run.generation_details
                if run.creative_variants and isinstance(value, dict):
                    value["creativeSelection"] = run.creative_index + 1
                    value["creativeVariants"] = run.creative_variants
            else:
                value = _source(node, engine, media_root)
        except process_runner.ProcessCancelled:
            raise
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)[:350]}
        except LLMError as exc:
            from little_crew.runtime.director_policy import redact
            credential = getattr(run.vision, "api_key", None) if run is not None else None
            return {"status": "failed", "error": redact(str(exc), credential=credential)[:350],
                    "retryable": exc.retryable}
        except Exception as exc:  # keep failures isolated to dependent branches
            return {"status": "failed", "error": f"节点执行失败（{type(exc).__name__}）"}
        if scene_store and cache_key and not node.get("sharedSceneGeometry"):
            stored_geometry = series_continuity.load_scene_geometry(scene_store, node["sceneBinding"])
            if stored_geometry:
                cache_key = engine_node_cache.key_for({**cache_node, "sharedSceneGeometry": stored_geometry}, input_hashes)
        result = {"status": "ready", "type": node["output"]}
        if not isinstance(value, Path):
            result["value"] = as_data(value)
        publish(value, result)
        if cached_run:
            vision_model = node.get("visionModel")
            model = node.get("params", {}).get("model")
            if node["output"] not in REFERENCE_PROMPT_PRODUCTS | {"shot.image", "shot.video"}:
                model = model or vision_model
            reused_series = "series/reused-reference" in providers
            evidence = {"provider": ("free." + node["engine"]) if node.get("freeCreation") else node.get("role") or "uploaded-script", "engine": node.get("engine"),
                        "implementations": providers, "model": "系列资产库" if reused_series else (
                            model or node.get("executionModel") or "local")}
            hashes[node_id] = ""
            try:
                hashes[node_id] = engine_node_cache.fingerprint(value, media_root)
            except (OSError, ValueError, TypeError):
                pass
            if result["status"] == "ready" and cache_key and hashes[node_id] and not reused_series:
                engine_node_cache.save(cache_dir, cache_key, value, hashes[node_id], evidence)
            params = node.get("params", {})
            metered = (model or vision_model or params.get("promptModel") or node.get("seriesRevision") or params.get("imageService", "").startswith(REGISTRY_IMAGE)
                       or params.get("videoModel", "").startswith(REGISTRY_VIDEO)
                       or str(params.get("voiceModel") or params.get("musicModel")).startswith("registry-audio:")
                       or params.get("voiceModel") == "tts-http" or params.get("musicModel") == "cloud")
            result.update(cacheHit=False, evidence=evidence, costCny=None if metered and not reused_series else 0,
                          seconds=round(perf_counter() - started, 3))
        return result

    def run_node_cancelled(node_id: str) -> dict:
        """在节点执行期间绑定取消信号：ffmpeg/TTS 等子进程可被整组终止。"""
        from little_crew.runtime.model_gateway import job_scope
        from little_crew.agent.llm import collect_node_usage
        from little_crew.runtime.episode_progress import account

        with process_runner.cancellation(cancel), job_scope(
                node_id, on_receipt, provider_boundary, on_model, board=provider_board):
            started = perf_counter()
            with collect_node_usage() as usage:
                try:
                    result = run_node(node_id)
                except process_runner.ProcessCancelled:
                    raise
                except Exception as exc:
                    # A node-local failure outside the role call (e.g. invalidated
                    # media) must not stop siblings or publish a half-ready value.
                    values.pop(node_id, None)
                    hashes.pop(node_id, None)
                    result = {"status": "failed", "error": f"节点输入或产物处理失败（{type(exc).__name__}）"}
            node = by_id[node_id]
            account(node, result, usage, perf_counter()-started)
            clip = result.get("value")
            if (media_root and ffmpeg and result.get("status") == "ready" and node["output"] == "shot.video"
                    and not node.get("freeCreation") and not node.get("pairedShot")
                    and isinstance(clip, dict) and clip.get("shotId") and not clip.get("shotIds")
                    and (node.get("shotIdentity") or {}).get("id") == clip["shotId"]):
                from little_crew.runtime.node_workflow_media import video_tail
                try:
                    if tail := video_tail(media_root, ffmpeg, clip.get("video")):
                        result["tailFrame"] = tail
                except process_runner.ProcessCancelled:
                    # Tail extraction is optional. The clip has already been paid for.
                    pass
            return result

    if max_workers <= 1 or len(order) <= 1:
        for node_id in order:
            if on_boundary is not None and not on_boundary():
                return {"ok": False, "reason": "运行已停止", "nodes": results}
            try:
                record(node_id, run_node_cancelled(node_id))
            except process_runner.ProcessCancelled:
                return {"ok": False, "reason": "运行已停止", "nodes": results}
        return {"nodes": results}

    from little_crew.runtime import canvas_scheduler
    resources = {node_id: _node_resources(by_id[node_id]) for node_id in order}
    completed = canvas_scheduler.execute(order, incoming, resources, max_workers, run_node_cancelled,
                                         record, on_boundary, try_dispatch)
    if not completed:
        return {"ok": False, "reason": "运行已停止", "nodes": results}
    return {"nodes": results}


def _node_resources(node: dict) -> set[str]:
    params = node.get("params", {})
    engine = node.get("engine")
    if engine == "image" and (params.get("imageService", "").startswith(REGISTRY_IMAGE) or node.get("seriesRevision")):
        return {"engine:cloud-image"}
    if engine == "video" and params.get("videoModel", "").startswith(REGISTRY_VIDEO):
        return set()
    if (str(params.get("voiceModel") or params.get("musicModel")).startswith("registry-audio:")
            or engine == "voice" and params.get("voiceModel") == "tts-http"
            or engine == "music" and params.get("musicModel") == "cloud"):
        return set()
    return {f"engine:{engine}"} if engine in {"image", "previs", "video", "voice", "music", "compose"} else set()
