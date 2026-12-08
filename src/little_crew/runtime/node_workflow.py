"""Validate and execute typed episode canvas graphs."""

from __future__ import annotations

import json
import re
from collections import defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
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
PARAM_TEXT = {"text": 12000, "title": 200, "model": 100, "prompt": 5000, "voice": 100,
              "negativePrompt": 5000, "imageService": 100, "instruction": 5000, "motion": 10,
              "videoModel": 100, "voiceModel": 30, "musicModel": 30, "viewGrid": 4, "promptModel": 100, "videoResolution": 12}
TEMPERATURE_FIELDS = {"temperature", "visionTemperature", "promptTemperature"}
EFFORT_FIELDS = {"reasoningEffort", "visionEffort", "promptEffort"}
_CATALOG_NUMERIC = {
    key: (spec["min"], spec["max"])
    for key, spec in _load_engine_catalog().get("numericControls", {}).items()
}
PARAM_NUMBERS = {
    "shotBudget": (2, 80),
    "maxLine": (10, 200),
    **_CATALOG_NUMERIC,
    "shotNumber": (1, 200),
    "visionTemperature": (0, 2),
    "promptTemperature": (0, 2),
    "maxTokens": (512, 65536),
    "visionMaxTokens": (512, 65536),
    "promptMaxTokens": (512, 65536),
}
WORKFLOW_LIMITS = (128, 512)
ENGINE_WORKFLOW_LIMITS = (1024, 8192)


def _contract(node: dict) -> dict:
    spec = ROLE_CONTRACTS.get(node.get("role"), {})
    return spec | spec.get("variants", {}).get(node["output"], {})


def _validate_common_node(node: Any, by_id: dict) -> tuple[str, str | None, str | None, dict]:
    if not isinstance(node, dict):
        raise ValueError("节点格式无效")
    node_id = node.get("id")
    if not isinstance(node_id, str) or not node_id.strip() or len(node_id) > 100 or node_id in by_id:
        raise ValueError("节点 ID 无效或重复")
    role, output = node.get("role"), node.get("output")
    if output == FRAME:
        frame = node.get("frame", "")
        if not isinstance(frame, str) or (frame and frame not in DEMO_FRAMES and not FRAME_ID.fullmatch(frame)):
            raise ValueError("首帧引用无效")
    if role is None:
        if output != FRAME and (output not in (SOURCE, SCRIPT) or not isinstance(node.get("text"), str) or len(node["text"]) > 12000):
            raise ValueError("文本来源须提供不超过 12000 字的原始故事或终稿剧本")
        return node_id, None, output, {}
    spec = ROLE_CONTRACTS.get(role, {}) if isinstance(role, str) else {}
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
    for key, value in params.items():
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
        if type(seconds) not in (float, int) or not 1 <= seconds <= 6:
            raise ValueError("视频时长须在 1–6 秒之间")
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
        if field in params and (output != artifact or params[field] not in MEDIA_CHOICES[field] and not registered_video):
            raise ValueError(f"节点 {node_id} 不支持此执行模型")
    if "videoResolution" in params and (output != "shot.video" or node.get("engine") != "video"):
        raise ValueError("视频分辨率只能用于镜头视频节点")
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
    if "videoResolution" in params:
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

        draft = replace(draft, scenes=tuple({**row, "dialogue": [
            {"character": line["character"], "line": line["text"]}
            for line in parse_dialogue(row.get("text", ""))
        ]} for row in draft.scenes))
    return draft


def _role(run: RoleRun, contract: dict) -> Any:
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
    role = run.node["role"]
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
            size = next((size for word, size in (("特写", "close"), ("全景", "wide"), ("远景", "wide")) if word in brief), "")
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


def execute_node_workflow(body: Mapping[str, Any], *, media_root: Path | None = None,
                          render_image: Callable[[dict], Path] | None = None,
                          cache_dir: Path | None = None,
                          on_node: Callable[[str, dict], None] | None = None,
                          on_previs: Callable[[str, dict, int, int], None] | None = None,
                          before_node: Callable[[str], None] | None = None,
                          on_boundary: Callable[[], bool] | None = None,
                          cancel: Callable[[], bool] | None = None,
                          limits: tuple[int, int] = WORKFLOW_LIMITS, allow_vision: bool = False,
                          series_assets: Mapping[str, dict] | None = None, series_dir: Path | None = None,
                          text_revisions: Mapping[str, Any] | None = None,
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
    registry = build_registry()
    ffmpeg = find_ffmpeg() if any(by_id[key]["output"] in {"shot.video", "episode.master", "shot.music",
                                                           "review.precompose", "review.verdict", "compliance.report"}
                                  for key in order) else None
    values: dict[str, Any] = {}
    results: dict[str, Any] = {}
    hashes: dict[str, str] = {}
    cached_run = cache_dir is not None and media_root is not None
    series_assets = series_assets or {}
    text_revisions = text_revisions or {}

    def record(node_id: str, result: dict) -> None:
        results[node_id] = result
        if on_node is not None:
            on_node(node_id, result)

    def run_node(node_id: str) -> dict:
        node = by_id[node_id]
        if node_id in text_revisions:
            value = text_revisions[node_id]
            values[node_id] = value
            if media_root is not None:
                hashes[node_id] = engine_node_cache.fingerprint(value, media_root)
            return {"status": "ready", "type": node["output"], "value": as_data(value), "textRevision": node["textRevision"],
                    "evidence": {"provider": node.get("role") or "uploaded-script", "engine": node.get("engine", "text"), "model": "用户编辑"},
                    "costCny": 0, "seconds": 0}
        key = node.get("seriesReference")
        if (not series_dir or not media_root or not key or not key["identity"]
                or node.get("inputMode") == "manual" or node.get("seriesAssetId")):
            return execute_node(node_id, node)
        product = node["output"]
        if (style := node["params"].get("prompt")) and series_continuity.name_key(style) != key["style"]:
            key = {**key, "style": series_continuity.name_key(style)}
        explicit_images = uploaded_images(node) or node.get("seriesReferenceIds")
        brief = node.get("sourceText", "")
        # A supplied picture or a new design brief may establish a separate variant.
        if explicit_images or brief or any(field in node["params"] for field in ("width", "height", "viewGrid")):
            key = {**key, "design": engine_node_cache.fingerprint(
                {"brief": brief, "images": explicit_images, "params": {field: node["params"][field] for field in
                 ("width", "height", "viewGrid") if field in node["params"]}}, media_root)}
        try:
            with series_continuity.asset_slot(series_dir, product, key):
                if on_boundary is not None and not on_boundary():
                    return {"status": "blocked", "error": "运行已停止"}
                previous = None if explicit_images else series_continuity.resolve(
                    series_dir, media_root, product, key, series_assets.values())
                override = body.get("force") is True and node_id == body.get("target")
                if previous and (override or "design" in key and previous.get("approved")):
                    previous = {**previous, "exact": False}
                result = execute_node(node_id, node, previous=previous)
                if result["status"] == "ready" and (not previous or not previous["exact"]):
                    try:
                        asset_library.archive(series_dir, media_root, node["episodeId"], [{
                            **result, "title": f"{series_continuity.LABELS[product]} · {node['seriesLabel']}"
                        }], continuity=key, auto=True)
                    except (OSError, ValueError, series_bible.LedgerLockTimeout) as exc:
                        result["assetWarning"] = f"系列参考图归档失败：{exc}"
                return result
        except (OSError, ValueError, series_bible.LedgerLockTimeout) as exc:
            return {"status": "failed", "error": f"读取系列参考图失败：{exc}"}

    def execute_node(node_id: str, node: dict, *, previous: dict | None = None) -> dict:
        contract = _contract(node)
        wiring = incoming[node_id]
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
                if body.get("reuseInputs") and body.get("target") == node_id:
                    reason += "。可先生成上游产物，或选择「补齐上游并运行」。"
            return {"status": "blocked", "error": reason}
        identity = node.get("shotIdentity")
        if identity and wiring.get("shot.list"):
            shot_list = values[wiring["shot.list"][0]]
            shot_index = node["params"]["shotNumber"] - 1
            if (not 0 <= shot_index < len(shot_list.shots)
                    or engine_node_cache.shot_signature(shot_list.shots[shot_index]) != identity["signature"]
                    or "props" in identity and identity["props"] != shot_prop_refs(shot_list.shots[shot_index].as_dict())):
                return {"status": "blocked", "error": "镜头表已更新，请重新编排后运行"}
        started = perf_counter()
        cache_key = ""
        preferred_anchors = []
        selected_anchors = [series_assets[key] for key in node.get("seriesReferenceIds", []) if key in series_assets]
        frame_refs = {}
        if (series_assets and node.get("engine") and node["output"] == FRAME and node.get("inputMode") != "manual"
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
                frame_refs = series_continuity.frame_references(series_dir, media_root, frame_plan, shots[shot_index],
                    {key: [values[source] for source in ids] for key, ids in wiring.items()}, preferred_anchors)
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
            if identity:
                if "shot.list" in input_hashes:
                    input_hashes["shot.list"] = [identity["signature"]]
                cache_node = {**node, "params": {key: value for key, value in node["params"].items() if key != "shotNumber"}}
            if all(all(entries) for entries in input_hashes.values()):
                cache_key = engine_node_cache.key_for(cache_node, input_hashes)
                force_node = (body.get("force") is True and node_id in (body.get("target"), body.get("repairFrameNodeId"))
                              and node_id not in body.get("recoveredReady", ()))
                try:
                    hit = None if force_node else (
                        engine_node_cache.load(cache_dir, cache_key, node["output"], media_root))
                except (OSError, ValueError) as exc:
                    return {"status": "failed", "error": f"节点缓存读取失败：{exc}"}
                if hit is not None:
                    value, hashes[node_id], evidence = hit
                    if identity and isinstance(value, dict) and value.get("shotNumber") != node["params"]["shotNumber"]:
                        value = {**value, "shotNumber": node["params"]["shotNumber"]}
                        hashes[node_id] = engine_node_cache.fingerprint(value, media_root)
                    values[node_id] = value
                    return {"status": "ready", "type": node["output"], "value": as_data(value),
                            "cacheHit": True, "evidence": evidence, "costCny": 0, "seconds": 0}
        if (body.get("reuseInputs") and node_id != body.get("target")
                and node.get("role") is not None and not (previous and previous["exact"])):
            return {"status": "blocked", "error": "上游暂无可复用产物"}
        engine = CrewOrchestrator(registry=registry)
        providers: list[str] = []
        run: RoleRun | None = None
        try:
            if before_node is not None and not (
                body.get("reuseInputs") and node.get("role") is None and node_id != body.get("target")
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
                if effective_node.get("engine"):
                    _attach_local_inputs(run, brief, manual_inputs)
                for key, value in payload.items():
                    engine.blackboard.put(key, value, owner=(wiring.get(key) or [node_id])[0])
                value = _role(run, contract)
                if run.creative_variants and isinstance(value, dict):
                    value["creativeVariants"] = run.creative_variants
            else:
                value = _source(node, engine, media_root)
        except ValueError as exc:
            return {"status": "failed", "error": str(exc)[:350]}
        except LLMError as exc:
            from little_crew.runtime.director_policy import redact
            credential = getattr(run.vision, "api_key", None) if run is not None else None
            return {"status": "failed", "error": redact(str(exc), credential=credential)[:350],
                    "retryable": exc.retryable}
        except Exception as exc:  # keep failures isolated to dependent branches
            return {"status": "failed", "error": f"节点执行失败（{type(exc).__name__}）"}
        values[node_id] = value
        result = {"status": "ready", "type": node["output"]}
        if not isinstance(value, Path):
            result["value"] = as_data(value)
        if cached_run:
            vision_model = node.get("visionModel")
            model = node.get("params", {}).get("model")
            if node["output"] not in REFERENCE_PROMPT_PRODUCTS | {"shot.image", "shot.video"}:
                model = model or vision_model
            reused_series = "series/reused-reference" in providers
            evidence = {"provider": node.get("role") or "uploaded-script", "engine": node.get("engine"),
                        "implementations": providers, "model": "系列资产库" if reused_series else (
                            model or node.get("executionModel") or "local")}
            hashes[node_id] = ""
            try:
                hashes[node_id] = engine_node_cache.fingerprint(value, media_root)
            except (OSError, ValueError, TypeError):
                pass
            if cache_key and hashes[node_id] and not reused_series:
                engine_node_cache.save(cache_dir, cache_key, value, hashes[node_id], evidence)
            params = node.get("params", {})
            metered = (model or vision_model or params.get("promptModel") or node.get("seriesRevision") or params.get("imageService", "").startswith(REGISTRY_IMAGE)
                       or params.get("videoModel", "").startswith(REGISTRY_VIDEO)
                       or params.get("voiceModel") == "tts-http" or params.get("musicModel") == "cloud")
            result.update(cacheHit=False, evidence=evidence, costCny=None if metered and not reused_series else 0,
                          seconds=round(perf_counter() - started, 3))
        return result

    def run_node_cancelled(node_id: str) -> dict:
        """在节点执行期间绑定取消信号：ffmpeg/TTS 等子进程可被整组终止。"""
        with process_runner.cancellation(cancel):
            return run_node(node_id)

    if max_workers <= 1 or len(order) <= 1:
        for node_id in order:
            if on_boundary is not None and not on_boundary():
                return {"ok": False, "reason": "运行已停止", "nodes": results}
            try:
                record(node_id, run_node_cancelled(node_id))
            except process_runner.ProcessCancelled:
                return {"ok": False, "reason": "运行已停止", "nodes": results}
        return {"nodes": results}

    upstream = {node_id: {source for ids in incoming[node_id].values() for source in ids} for node_id in order}
    resources = {node_id: _node_resources(by_id[node_id]) for node_id in order}
    pending = dict.fromkeys(order)
    in_flight: dict[Future[dict], str] = {}
    reserved: dict[str, int] = defaultdict(int)
    capacity = {"engine:cloud-image": 2}
    stopped = False
    # Only this coordinator publishes results. Workers can read completed upstream values and write their own.
    with ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="canvas-node") as workers:
        while pending or in_flight:
            if not stopped:
                for node_id in tuple(pending):
                    if len(in_flight) >= max_workers:
                        break
                    if not upstream[node_id] <= results.keys() or any(
                        reserved[key] >= capacity.get(key, 1) for key in resources[node_id]
                    ):
                        continue
                    if on_boundary is not None and not on_boundary():
                        stopped = True
                        break
                    pending.pop(node_id)
                    for key in resources[node_id]:
                        reserved[key] += 1
                    in_flight[workers.submit(run_node_cancelled, node_id)] = node_id
            if not in_flight:
                break
            finished, _ = wait(in_flight, return_when=FIRST_COMPLETED)
            for future in finished:
                node_id = in_flight.pop(future)
                for key in resources[node_id]:
                    reserved[key] -= 1
                try:
                    record(node_id, future.result())
                except process_runner.ProcessCancelled:
                    stopped = True
                    break
    if stopped:
        return {"ok": False, "reason": "运行已停止", "nodes": results}
    return {"nodes": results}


def _node_resources(node: dict) -> set[str]:
    params = node.get("params", {})
    engine = node.get("engine")
    if engine == "image" and (params.get("imageService", "").startswith(REGISTRY_IMAGE) or node.get("seriesRevision")):
        return {"engine:cloud-image"}
    if engine == "video" and params.get("videoModel", "").startswith(REGISTRY_VIDEO):
        return set()
    if (engine == "voice" and params.get("voiceModel") == "tts-http"
            or engine == "music" and params.get("musicModel") == "cloud"):
        return set()
    return {f"engine:{engine}"} if engine in {"image", "previs", "video", "voice", "music", "compose"} else set()
