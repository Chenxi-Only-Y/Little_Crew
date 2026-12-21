"""Build and reconcile deterministic workbench graphs."""
from __future__ import annotations

from little_crew.agent.production_limits import MAX_EPISODE_SCRIPT, MAX_SCENE_TARGET

import hashlib
import json
from math import isfinite
import re
from pathlib import Path
from typing import Any
from typing import Mapping
from little_crew.agent import video_strategy
from little_crew.agent.episode_showrunner import plan_episode_outline
from little_crew.agent.roles.script_rules import nonvisual_label
from little_crew.agent.shot_direction import STORYBOARD_PACE
from little_crew.agent.shot_direction import declared_props
from little_crew.agent.shot_direction import normalize_prop_refs
from little_crew.agent.shot_direction import prop_refs_in_description
from little_crew.agent.shot_direction import shot_prop_refs
from little_crew.config import repo_root
from little_crew.runtime.canvas_models import REFERENCE_PROMPT_PRODUCTS
from little_crew.runtime.canvas_models import REGISTRY_IMAGE
from little_crew.runtime.canvas_models import REGISTRY_VIDEO
from little_crew.runtime.canvas_models import video_pairing_profile
from little_crew.runtime.video_pairing import JOIN
from little_crew.runtime.video_pairing import SEPARATE
from little_crew.runtime.video_pairing import pair_boundary
from little_crew.runtime.video_pairing import short_pairs
from little_crew.runtime.video_pairing import solo_reason
from little_crew.runtime.engine_node_cache import shot_signature
from little_crew.runtime.node_workflow import ENGINE_WORKFLOW_LIMITS
from little_crew.runtime.node_workflow import PARAM_NUMBERS
from little_crew.runtime.node_workflow import _contract
from little_crew.runtime.series_continuity import SCENE_TIMES
from little_crew.runtime.series_continuity import SCENE_WEATHER
from little_crew.runtime.series_continuity import character_states
from little_crew.runtime.series_continuity import name_key
from little_crew.runtime.series_continuity import reference_key
from little_crew.runtime.series_continuity import reference_looks
from little_crew.runtime.series_continuity import scene_binding
from little_crew.runtime.workflow_text_artifacts import script_for_edit


_PACKAGED = Path(__file__).with_name("engines.json")
CATALOG = json.loads((_PACKAGED if _PACKAGED.is_file() else repo_root() / "contracts/engines.json")
                     .read_text(encoding="utf-8"))
PRODUCTS = {artifact: {**product, "engine": engine}
            for engine, entry in CATALOG["engines"].items() for artifact, product in entry["products"].items()}


def video_render_profile(node: Mapping[str, Any]) -> tuple[tuple[int, int], int]:
    params = node.get("params", {})
    model = "kenburns" if (node.get("referenceVideo") or node.get("adoptReference")) else params.get("videoModel", "kenburns")
    profiles = CATALOG["videoRenderProfiles"]
    if not isinstance(model, str) or model not in profiles and not model.startswith(REGISTRY_VIDEO):
        raise ValueError("请选择已接入的视频模型")
    resolutions = CATALOG["videoOutputResolutions"]
    saved = params.get("videoResolution", "480p")
    if isinstance(saved, str) and "x" in saved:
        dimensions = {f"{width}x{height}": tier for tier, (width, height) in resolutions.items()}
        saved = "480p" if saved in {"640x360", "480x640", "640x384"} else dimensions.get(saved, saved)
    if not isinstance(saved, str) or saved not in resolutions:
        raise ValueError("输出视频分辨率须为 480p、720p、1080p 或 4K")
    width, height = resolutions[saved]
    return (width, height), profiles.get(model, profiles["kenburns"])["fps"]


# Plan revisions need not invalidate cached nodes with identical execution inputs.
ENGINE_EXECUTION_VERSION = "engine-canvas/v1"

# Production dependencies point to earlier phases. Manual redraws also allow an acyclic image chain.
PHASES = CATALOG["phases"]
DEFAULT_PRODUCTS = set(CATALOG["defaultProducts"])
STORYBOARD_DEFAULT_EXTRAS = tuple(CATALOG["storyboardDefaultExtras"])
STORYBOARD_CAPACITY = PARAM_NUMBERS["shotNumber"][1]
MAX_SHOTS = STORYBOARD_CAPACITY
MAX_NODES, MAX_LINKS = ENGINE_WORKFLOW_LIMITS
_ORDER = {artifact: (column, row) for column, phase in enumerate(PHASES) for row, artifact in enumerate(phase)}


def digest(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def workflow_board_identity(context: Mapping[str, Any], episode: str) -> str:
    board = context.get("boardId")
    if board is not None and (not isinstance(board, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,72}", board)):
        raise ValueError("画布标识无效。")
    series = context.get("seriesKey")
    if series is None and board is None:
        return ""
    # Series episodes have a unique code. Local scratch canvases use their own ID.
    return digest(["series", series, episode]) if series is not None else digest(["board", board, episode])


def _ports(artifact: str) -> dict:
    product = PRODUCTS[artifact]
    return _contract({"role": product["provider"], "output": artifact, "engine": product["engine"]})


FREE_TITLES = {item["artifact"]: item["title"] for item in CATALOG["freeCreation"].values()}


def node_creator(node: Mapping[str, Any]) -> str:
    """Storage type and creator differ on a manual free creation."""
    if node.get("freeCreation"):
        return "free." + node["engine"]
    return PRODUCTS[node["artifact"]]["provider"]


def _shot_variant(entry: dict) -> bool:
    if entry.get("freeCreation") is True:
        return False
    artifact = entry["artifact"]
    return PRODUCTS[artifact]["scope"] == "shot" or (
        artifact == "previs.layouts" and (entry.get("shotId") is not None or entry.get("shotNumber") is not None)
    )


_VIDEO_IMAGE_INPUTS = {"shot.image", *REFERENCE_PROMPT_PRODUCTS}


def default_products() -> set[str]:
    from little_crew.runtime import editor_backend
    if editor_backend.enabled():
        return set(DEFAULT_PRODUCTS)
    return DEFAULT_PRODUCTS - {"episode.master", *CATALOG["gateArtifacts"]}


def _selection(body: Mapping[str, Any], script_mode: str | None = None) -> set[str]:
    requested = body.get("products")
    text_video = body.get("videoInput") == "text"
    if requested is None:
        selected = default_products()
        if text_video:
            selected.discard("shot.image")
        if body.get("shotMode") == "storyboard":
            selected.update(STORYBOARD_DEFAULT_EXTRAS)
        if body.get("voice") is True and "episode.master" in selected:
            selected.add("shot.voice")
    elif isinstance(requested, list) and all(isinstance(x, str) and x in PRODUCTS for x in requested):
        selected = set(requested) | {"script.final"}
    else:
        raise ValueError("请选择已登记的产物类型")
    if script_mode in {"direct", "review"}:
        selected.difference_update({"script.draft", "script.planning"})
        if script_mode == "review":
            selected.add("script.planning")
    elif script_mode == "revise" and body.get("scriptMode") == "revise":
        selected.update(("script.draft", "script.planning"))
    if "script.planning" in selected and script_mode != "review":
        selected.add("script.draft")
    if body.get("shotMode") == "storyboard" and "prop.image" in selected:
        selected.add("shot.list")
    while True:
        closed = selected | {key for artifact in selected for key in _ports(artifact)["required"]}
        # Automatic plans still start with the default first-frame workflow. On a manual canvas,
        # video can take a direct reference or a text brief without requiring a first-frame node.
        if "shot.video" in closed:
            closed.add("shot.list" if text_video or body.get("videoInput") == "smart" else "shot.image")
        if closed == selected:
            return closed
        selected = closed


def derive_edges(nodes: list[dict], *, fixed_scenes: dict | None = None) -> list[dict]:
    seen: dict[str, list[dict]] = {}
    edges: list[dict] = []
    for node in nodes:
        # Free sketches only participate through explicit links.
        if node.get("freeCreation"):
            continue
        artifact = node["artifact"]
        scene = (fixed_scenes or {}).get(node.get("scene"), {}) if artifact == "shot.image" else {}
        ports = _ports(artifact)
        kinds = () if "source" in node else dict.fromkeys(ports["required"] + ports["optional"])
        if artifact == "script.planning" and any("source" in item for item in seen.get("script.final", [])):
            kinds = ("script.final",)
        for kind in kinds:
            if kind == artifact:
                continue
            if artifact == "shot.video" and kind in REFERENCE_PROMPT_PRODUCTS:
                # Direct visual references are explicit connections. The default pipeline uses its first frame.
                continue
            if artifact == "shot.video" and kind in _VIDEO_IMAGE_INPUTS and (
                    node["params"].get("videoInput") == "text" or node.get("videoStrategy", {}).get("method") == "text"):
                continue
            candidates = seen.get(kind, [])
            if not candidates:
                continue
            if node["scope"] == "shot" and any(item["scope"] == "shot" for item in candidates):
                matches = [item for item in candidates if item["scope"] == "shot" and item["target"] == node["target"]]
                candidates = matches or [item for item in candidates if item["scope"] != "shot"]
                candidates = sorted(candidates, key=lambda item: (
                    abs(item["position"]["y"] - node["position"]["y"]),
                    abs(item["position"]["x"] - node["position"]["x"]), item["id"],
                ))
            elif artifact == "episode.master" and kind == "shot.video":
                by_shot = {}
                for item in candidates:
                    by_shot.setdefault(item["target"], item)
                candidates = sorted(by_shot.values(), key=lambda item: item["params"]["shotNumber"])
            elif kind in ("scene.image", "scene.library") and node.get("scene") is not None:
                candidates = [item for item in candidates if item.get("scene") in (None, node["scene"])]
            elif kind == "prop.image":
                refs = node.get("shotIdentity", {}).get("props", [])
                if scene and "shotIdentity" not in node:
                    refs = [item["prop"] for item in candidates if item.get("prop")
                            and item["prop"]["prop"] in scene["text"]]
                candidates = [item for item in candidates if item.get("prop") in refs]
            elif kind == "character.anchor_set":
                cast = set(node.get("shotIdentity", {}).get("characters", scene.get("characters", [])))
                candidates = [item for item in candidates if item["params"].get("title") in cast]
            if kind not in ports.get("many", []):
                candidates = candidates[:1]
            for upstream in candidates:
                edges.append({"from": upstream["id"], "to": node["id"], "label": kind,
                              "optional": kind not in ports["required"]})
        seen.setdefault(artifact, []).append(node)
    return edges


def _expand_previs_links(links: list, nodes: list[dict], legacy_id: str) -> list:
    """Translate links saved against the former episode-wide automatic preview."""
    by_id = {node["id"]: node for node in nodes}
    previews = [node for node in nodes if node["artifact"] == "previs.layouts" and node["scope"] == "shot"]
    translated = []
    for link in links:
        if not isinstance(link, dict) or legacy_id not in (link.get("from"), link.get("to")):
            translated.append(link)
            continue
        key = "from" if link.get("from") == legacy_id else "to"
        other_id = link.get("to" if key == "from" else "from")
        if not isinstance(other_id, str):
            raise ValueError("手动连线无效")
        if other := by_id.get(other_id):
            translated.extend({**link, key: node["id"]} for node in previews if (
                node["target"] == other["target"] if other["scope"] == "shot"
                else other.get("scene") in (None, node.get("scene"))
            ))
    return translated


def _apply_links(nodes: list[dict], edges: list[dict], links: Any, changed_products: set[str], *, awaiting_layout: bool = False) -> list[dict]:
    if not isinstance(links, list) or len(links) > MAX_LINKS:
        raise ValueError("手动连线清单无效")
    by_id = {node["id"]: node for node in nodes}
    for link in links:
        if not isinstance(link, dict):
            raise ValueError("手动连线无效")
        start, end = link.get("from"), link.get("to")
        if not all(isinstance(key, str) and re.fullmatch(r"[a-z._]+:[A-Za-z0-9_-]{1,100}", key)
                   for key in (start, end)):
            raise ValueError("手动连线无效")
        if start not in by_id or end not in by_id:
            if awaiting_layout:
                continue
            raise ValueError("手动连线的节点不存在")
        source, target = by_id[start], by_id[end]
        artifact = source["artifact"]
        ports = _ports(target["artifact"])
        if target.get("freeCreation"):
            ports = _contract({"role": PRODUCTS[target["artifact"]]["provider"], "engine": target["engine"],
                               "output": target["artifact"], "freeCreation": True})
        review_uploaded_script = artifact == "script.final" and "source" in source and target["artifact"] == "script.planning"
        redraw = target.get("freeCreation") and artifact == target["artifact"] == "shot.image"
        if (artifact not in ports["required"] + ports["optional"] or "source" in target
                or (_ORDER[artifact] >= _ORDER[target["artifact"]] and not review_uploaded_script and not redraw)):
            if start in changed_products or end in changed_products:
                continue
            raise ValueError("下游引擎不接收该产物，或连线会改变工序顺序")
        if source["scope"] == target["scope"] == "shot" and source["target"] != target["target"]:
            if start in changed_products or end in changed_products:
                continue
            raise ValueError("逐镜节点需连接同一镜头编号")
        if artifact in {"scene.image", "previs.layouts"} and (left := source.get("sceneBinding")) and (right := target.get("sceneBinding")):
            if (left["id"], left["version"]) != (right["id"], right["version"]):
                raise ValueError("场景参考和白模必须连接到相同地点、相同结构版本的镜头")
        ordered_video = target["artifact"] == "episode.master" and artifact == "shot.video"
        edges = [edge for edge in edges if not (
            edge["to"] == end and edge["label"] == artifact and (
                edge["from"] == start or artifact not in ports.get("many", [])
                or ordered_video and by_id[edge["from"]]["target"] == source["target"]
            )
        )]
        edges.append({"from": start, "to": end, "label": artifact, "optional": artifact not in ports["required"]})
        if ordered_video:
            clips = [edge for edge in edges if edge["to"] == end and edge["label"] == "shot.video"]
            edges = [edge for edge in edges if edge not in clips]
            edges.extend(sorted(clips, key=lambda edge: by_id[edge["from"]]["params"].get("shotNumber", MAX_SHOTS + 1)))
    return edges


def _shot_layout(raw: Any) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > STORYBOARD_CAPACITY:
        raise ValueError(f"本集镜头表的处理容量为 {STORYBOARD_CAPACITY} 镜，请拆分本集")
    ids = set()
    prop_names = {}
    for row in raw:
        fields = {"id", "sceneId", "signature"}
        if (not isinstance(row, dict) or row.keys() - {"props", "characters", "durationSec", "pairBefore", "videoNeeds"} != fields
                or not all(isinstance(row[key], str) for key in fields)
                or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,100}", row[key]) for key in ("id", "sceneId"))
                or not re.fullmatch(r"[a-f0-9]{64}", row["signature"])
                or row["id"] in ids):
            raise ValueError("镜头表包含无效或重复的镜头标识")
        ids.add(row["id"])
        if "videoNeeds" in row and not video_strategy.validate(row["videoNeeds"], row.get("durationSec")):
            raise ValueError("镜头取材依据无效，请更新分镜。")
        if "pairBefore" in row and (not isinstance(row["pairBefore"], str)
                                    or row["pairBefore"] not in JOIN.keys() | SEPARATE.keys()):
            raise ValueError("镜头表包含无效的合镜依据")
        if "durationSec" in row and (type(row["durationSec"]) not in (int, float)
                                     or not 0 < row["durationSec"] <= 3600):
            raise ValueError("镜头表包含无效的镜头时长")
        cast = row.get("characters", [])
        if not isinstance(cast, list) or len(cast) > 100 or any(
            not isinstance(name, str) or not 0 < len(name) <= 100 for name in cast
        ):
            raise ValueError("镜头表包含无效的角色名称")
        props = row.get("props", [])
        if props != normalize_prop_refs(props):
            raise ValueError("镜头表包含无效或重复的道具引用")
        for prop in props:
            if prop_names.setdefault(prop["propId"], prop["prop"]) != prop["prop"]:
                raise ValueError(f"镜头表对道具 {prop['propId']} 使用了不同名称，请统一后重跑分镜")
    return raw


def frame_edits(request, plan, previous=None):
    """Materialize only approved routing choices, never prompts, uploads or media revisions."""
    defaults = request.get("frameDefaults", {})
    edits = {}
    previous = previous or {}
    for node in plan["nodes"]:
        artifact, key = node["artifact"], node["id"]
        if (artifact not in {"character.anchor_set", "scene.image", "prop.image", "shot.image"}
                or node.get("freeCreation") or ":manual-" in key or "source" in node or key in previous):
            continue
        edit = {}
        if defaults.get("comfyInput") == "layout":
            if artifact != "shot.image":
                continue
            edit.update(imageService=defaults["imageService"], comfyInput="layout")
        elif defaults.get("imageService"):
            edit["imageService"] = defaults["imageService"]
        if artifact == "shot.image" and defaults.get("visionModel"):
            edit.update(vision=True, visionModel=defaults["visionModel"])
        if edit:
            edits[key] = edit
    return edits


def expanded_edits(request, plan, old_plan, edits):
    old = {n["id"]: n for n in old_plan["nodes"]}
    defaults = dict(request.get("frameDefaults", {}))
    candidates = [edit for key, edit in edits.items() if key in old and not old[key].get("freeCreation")
                  and ":manual-" not in key and old[key]["artifact"] in REFERENCE_PROMPT_PRODUCTS | {"shot.image"}
                  and not (edit.get("adoptReference") or edit.get("mediaRevision") or edit.get("seriesAssetId"))]
    services = {e["imageService"] for e in candidates if isinstance(e.get("imageService"), str)}
    if len(services) == 1 and next(iter(services)).startswith(REGISTRY_IMAGE):
        defaults.setdefault("imageService", next(iter(services)))
    frames = [e for k, e in edits.items() if k in old and old[k]["artifact"] == "shot.image"
              and not old[k].get("freeCreation") and ":manual-" not in k and not e.get("adoptReference")]
    if frames and frames[0].get("visionModel") and all(
            e.get("vision") is True and e.get("visionModel") == frames[0]["visionModel"] for e in frames):
        defaults.setdefault("visionModel", frames[0]["visionModel"])
    return frame_edits({"frameDefaults": defaults}, plan, old)


def _video_strategies(layout, selection, selected):
    from little_crew.runtime.canvas_models import registered_video_choices
    profile = next((m for m in registered_video_choices() if m["id"] == selection), None)
    if not profile or not {video_strategy.TEXT, video_strategy.FRAME}.intersection(profile["videoModes"]):
        raise ValueError("逐镜选择需要指定支持文生或图生的云端视频模型。")
    frames = "shot.image" in selected
    if not frames and video_strategy.TEXT not in profile["videoModes"]:
        raise ValueError("该模型需要首帧，请选中镜头首帧或更换支持文生视频的模型。")
    routes = {}
    for row in layout:
        routes[row["id"]] = video_strategy.choose(
            row["videoNeeds"], row["durationSec"], profile, frames=frames,
            bind_cast=bool(row.get("characters") and "character.anchor_set" in selected
                           or row.get("props") and "prop.image" in selected))
    return routes


def build_engine_plan(body: Mapping[str, Any]) -> dict:
    video_input = body.get("videoInput", "auto")
    if video_input not in ("auto", "text", "smart"):
        raise ValueError("视频取材方式须为按素材、文生视频或小导逐镜选择")
    video_model = body.get("videoModel", "")
    if not isinstance(video_model, str) or len(video_model) > 200:
        raise ValueError("视频模型选择无效")
    script = body.get("script", "")
    episode = body.get("episodeId", "E01")
    requested = body.get("shotCount", 6)
    style = body.get("style", "")
    pace = body.get("pace", "steady")
    production_seconds = body.get("productionSeconds")
    production_scenes_target, production_shots_target = body.get("productionSceneTarget"), body.get("productionShotTarget")
    manual = body.get("manual") is True
    storyboard = not manual and body.get("shotMode") == "storyboard"
    paired = body.get("pairShots", False)
    if type(paired) is not bool or paired and (not storyboard or video_input != "text"):
        raise ValueError("两镜一条需要按分镜编排并选择文生视频")
    links = body.get("links", [])
    manual_revision = isinstance(links, list) and any(
        isinstance(link, dict) and link.get("to") == f"script.final:{episode}" for link in links
    )
    preserve_script = body.get("preserveScript", not manual_revision)
    if type(preserve_script) is not bool:
        raise ValueError("保留原剧本的选项无效")
    if not isinstance(script, str) or len(script.strip()) > MAX_EPISODE_SCRIPT or not (manual or script.strip()):
        raise ValueError("请填写 1–60000 字的剧本")
    if not isinstance(episode, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", episode):
        raise ValueError("集号须为 1–32 个字母、数字、横线或下划线")
    if not storyboard and (type(requested) is not int or not 2 <= requested <= MAX_SHOTS):
        raise ValueError(f"工作台支持 2–{MAX_SHOTS} 镜")
    if not isinstance(style, str) or len(style) > 500 or not isinstance(pace, str) or pace not in STORYBOARD_PACE:
        raise ValueError("画风或节奏参数无效")
    visual_bible = body.get("visualBible") or {}
    if not isinstance(visual_bible, dict):
        raise ValueError("项目视觉圣经参数无效")
    if visual_bible:
        from little_crew.ir.visual_language import canonical_color, canonical_lighting, canonical_style

        validators = {"stylePreset": canonical_style, "lighting": canonical_lighting, "colorPreset": canonical_color}
        normalized: dict[str, str] = {}
        for key, validate in validators.items():
            value = visual_bible.get(key)
            if value in (None, ""):
                continue
            if not isinstance(value, str):
                raise ValueError(f"视觉圣经 {key} 参数无效")
            try:
                normalized[key] = validate(value)
            except ValueError as exc:
                raise ValueError(f"视觉圣经 {key} 参数无效") from exc
        visual_bible = normalized
    if production_seconds is not None and (type(production_seconds) is not int or not 1 <= production_seconds <= 600):
        raise ValueError("成片目标时长须为 1–600 秒")
    if production_scenes_target is not None and (type(production_scenes_target) is not int or not 1 <= production_scenes_target <= MAX_SCENE_TARGET):
        raise ValueError(f"编剧场次目标支持 1–{MAX_SCENE_TARGET} 场，请调整场数或拆分单集。")
    if production_shots_target is not None and (type(production_shots_target) is not int
                                                or not 2 <= production_shots_target <= STORYBOARD_CAPACITY):
        raise ValueError(f"分镜目标须为 2–{STORYBOARD_CAPACITY} 镜")
    if production_scenes_target and production_shots_target and production_shots_target < production_scenes_target * 2:
        raise ValueError("每场至少两镜，请调整场数或镜头数。")
    # A previously materialized script has its own scene identities. Preserve its
    # storyboard basis until the user explicitly reimports the original text.
    outline = plan_episode_outline(script.strip(), episode, None if storyboard else requested,
                                   split_prose=not body.get("productionScenes")) if script.strip() else {"scenes": [], "characters": []}
    brief_scenes = outline["scenes"]
    production_scenes = body.get("productionScenes")
    if production_scenes is not None:
        if not storyboard:
            raise ValueError("制作场次须来自分镜驱动的单集")
        normalized = script_for_edit({"scenes": production_scenes}, episode)["scenes"]
        source_text = "\n".join(f"[场{row['index']}] {row['heading']}\n{row['text']}" for row in normalized)
        if sum(len(row["text"]) for row in normalized) > MAX_EPISODE_SCRIPT:
            raise ValueError("定稿超过 60000 字，请先缩减剧本")
        parsed = plan_episode_outline(source_text, episode, None)
        scenes = [{**row, "id": final["id"], "characters": list(dict.fromkeys([*row["characters"], *final.get("characters", [])]))}
                  for row, final in zip(parsed["scenes"], normalized, strict=True)]
        outline = {"scenes": scenes, "characters": list(dict.fromkeys(name for row in scenes for name in row["characters"]))}
    character_roster = body.get("characterRoster")
    if character_roster is not None:
        if isinstance(character_roster, list) and len(character_roster) > 200:
            raise ValueError("角色名单超过 200 人，请按集整理角色后再导入。")
        if (not isinstance(character_roster, list)
                or any(not isinstance(item, str) or not 0 < len(item.strip()) <= 40 for item in character_roster)):
            raise ValueError("角色名单格式无效")
    scenes = outline["scenes"]
    script_mode = script_reason = None
    if storyboard:
        from little_crew.agent.episode_showrunner import script_readiness

        requested_mode = body.get("scriptMode", "auto" if preserve_script else "revise")
        if not isinstance(requested_mode, str) or requested_mode not in {"auto", "direct", "review", "revise"}:
            raise ValueError("无效的剧本处理方式")
        if requested_mode == "auto":
            script_mode, script_reason = script_readiness(script, scenes)
        else:
            script_mode = requested_mode
            script_reason = {"direct": "沿用提交的原剧本", "review": "对原剧本安排独立审读",
                             "revise": "编排草稿、审读和终稿"}[script_mode]
    shot_counts = {} if storyboard else {row["id"]: row["shotCount"] for row in scenes}
    saved_layout = _shot_layout(body.get("shotLayout", [])) if storyboard else []
    scene_by_id = {row["id"]: row["index"] for row in scenes}
    source = "\n".join(f"[场{scene['index']}] {scene['heading']}\n{scene['text']}" for scene in brief_scenes)
    selected = set() if manual else _selection(body, script_mode)
    use_uploaded_script = "script.draft" not in selected or storyboard and script_mode != "revise"
    basis = ["direction-v3" if "prop.image" in selected else "direction-v2", episode, source, pace, use_uploaded_script]
    if production_scenes is not None:
        basis.append(production_scenes)
    storyboard_basis = digest(basis) if storyboard else None
    saved_basis = body.get("shotLayoutBasis")
    if storyboard and saved_basis is not None and (
        not isinstance(saved_basis, str) or not re.fullmatch(r"[a-f0-9]{64}", saved_basis)
    ):
        raise ValueError("镜头表版本无效")
    layout_stale = bool(saved_layout) and (
        (saved_basis is not None and saved_basis != storyboard_basis)
        or any(row["sceneId"] not in scene_by_id for row in saved_layout)
    )
    smart = video_input == "smart" and "shot.video" in selected
    if smart and any("videoNeeds" not in row for row in saved_layout):
        # Reconcile a legacy layout against the actual cached shots rather than
        # guessing a route from the cast or changing a reviewed graph in place.
        layout_stale = True
    layout = [] if layout_stale else saved_layout
    if smart and not storyboard:
        raise ValueError("小导逐镜选择需要按分镜表编排。")
    strategies = _video_strategies(layout, video_model, selected) if smart else {}
    profile = video_pairing_profile(video_model) if paired and layout else None
    pair_starts = short_pairs(layout, *profile) if profile else {}
    shots = ([{"index": scene_by_id.get(row["sceneId"]), "identity": row} for row in layout] if storyboard
             else [row for row in scenes for _ in range(shot_counts[row["id"]])])
    characters = list(dict.fromkeys(item.strip() for item in character_roster)) if character_roster is not None else outline["characters"]
    characters = [name for name in characters if not nonvisual_label(name)]
    if body.get("sharedBrief") and not production_scenes and character_roster is None:
        characters = []  # Resolve the cast from the delivered script, not the brief's field labels.
    states = character_states(scenes)
    looks = reference_looks(states)
    scene_versions = body.get("sceneVersions", {})
    if not isinstance(scene_versions, dict) or len(scene_versions) > 4096 or any(
        not isinstance(key, str) or not re.fullmatch(r"loc-[a-f0-9]{20}", key)
        or type(version) is not int or not 1 <= version <= 999 for key, version in scene_versions.items()
    ):
        raise ValueError("系列场景版本清单无效")
    scene_overrides = body.get("sceneOverrides", {})
    if not isinstance(scene_overrides, dict) or len(scene_overrides) > MAX_NODES or any(
        not isinstance(key, str) or len(key) > 100 or not isinstance(state, dict)
        or not set(state) <= {"id", "version", "time", "weather"}
        or not isinstance(state.get("id"), str) or not re.fullmatch(r"loc-[a-f0-9]{20}", state["id"])
        or type(state.get("version")) is not int or not 1 <= state["version"] <= 999
        or not isinstance(state.get("time"), str) or state["time"] not in SCENE_TIMES | {""}
        or not isinstance(state.get("weather"), str) or state["weather"] not in SCENE_WEATHER | {""}
        for key, state in scene_overrides.items()
    ):
        raise ValueError("系列场景绑定无效")
    scene_bindings = {}
    if body.get("sceneContinuity") is True:
        for row in scenes:
            override = scene_overrides.get(row["id"])
            pins = {override["id"]} if override else scene_versions
            origin = body.get("sceneOrigin") if len(scenes) == 1 and not override else ""
            if binding := scene_binding(row["heading"], row["text"], pinned_ids=pins, source_location=origin):
                binding["version"] = scene_versions.get(binding["id"], 1)
                if override and override["id"] == binding["id"]:
                    binding.update(override)
                scene_bindings[row["index"]] = {**binding, "occurrenceId": row["id"]}
    scenes_by_index = {row["index"]: row for row in scenes}
    awaiting_storyboard = storyboard and "shot.list" in selected and not layout
    nodes: list[dict] = []
    column = 0
    lane = 0

    def add(artifact: str, *, target: str = "", name: str = "", scene: int | None = None,
            character: str = "", shot: int | None = None, identity: dict | None = None, prop: dict | None = None) -> None:
        nonlocal lane
        spec = PRODUCTS[artifact]
        params: dict[str, Any] = {}
        if (artifact in REFERENCE_PROMPT_PRODUCTS | {"art.bible", "shot.image"} and style.strip()
                and not visual_bible.get("stylePreset")):
            params["prompt"] = style.strip()
        if artifact == "shot.video":
            if video_input == "text":
                params["videoInput"] = video_input
            if video_model:
                params["videoModel"] = video_model
        if production_seconds and artifact in {"script.draft", "script.final", "shot.list"}:
            params["prompt"] = f"成片目标约 {production_seconds} 秒。整体控制节奏与时长，各镜按动作与对白需要独立分配。"
            if artifact == "shot.list" and production_shots_target:
                params["prompt"] += f"镜头数目标为 {production_shots_target} 镜。"
            if artifact in {"script.draft", "script.final"} and production_scenes_target:
                params["prompt"] += f"剧本场次目标为 {production_scenes_target} 场。"
        if shot is not None:
            params["shotNumber"] = shot
        if character:
            params["title"] = character
        title_sep = "-" if artifact == "character.anchor_set" else " · "
        node = {"id": f"{artifact}:{target or episode}", "engine": spec["engine"], "artifact": artifact,
                "scope": "shot" if artifact == "previs.layouts" and shot is not None else spec["scope"], "target": target or episode,
                "title": spec["title"] + (f"{title_sep}{name}" if name else ""), "params": params,
                "position": {"x": column * 310 + 80, "y": lane * 185 + 90}}
        if visual_bible:
            node["visualBible"] = visual_bible
        if scene is not None:
            node["scene"] = scene
        binding = scene_bindings.get(scene)
        if binding and artifact in {"scene.image", "previs.layouts", "shot.image", "shot.video"}:
            node["sceneBinding"] = binding
        if identity:
            node["shotIdentity"] = {k: v for k, v in identity.items() if k != "videoNeeds"}
        if prop:
            node["prop"] = prop
        if artifact == "character.anchor_set" and character:
            key = name_key(character)
            variants = {looks[row["id"]].get(key, "") for row in scenes if character in row["characters"]}
            node["seriesReference"] = reference_key(artifact, character, style=style,
                                                   change=next(iter(variants)) if len(variants) == 1 else "")
        elif artifact == "scene.image" and name:
            node["seriesReference"] = reference_key(artifact, name, style=style, binding=binding)
        elif artifact == "prop.image" and prop:
            node["seriesReference"] = reference_key(artifact, prop["prop"], style=style)
        elif artifact == "shot.image" and (scene_row := scenes_by_index.get(scene)):
            node["seriesFrame"] = {"scene": reference_key("scene.image", scene_row["heading"], style=style, binding=binding),
                                   "wardrobe": looks[scene_row["id"]], "style": style}
        if artifact in {"shot.image", "shot.video"} and (scene_row := scenes_by_index.get(scene)):
            cast = (identity or {}).get("characters", scene_row["characters"])
            look = states[scene_row["id"]]
            if visible := {key: look[key] for name in cast if (key := name_key(name)) in look}:
                node["characterStates"] = visible
        if artifact == "shot.video" and not identity:
            node["seconds"] = 4.0
        if artifact == "script.final" and source.strip() and use_uploaded_script:
            node["source"] = source
        if artifact == "script.draft":
            params["text"] = source
        nodes.append(node)
        lane += 1

    phases = PHASES
    if script_mode == "review":
        earlier = _ORDER["script.planning"][0]
        later = _ORDER["script.final"][0]
        phases = list(PHASES)
        phases[earlier], phases[later] = phases[later], phases[earlier]
    for phase in phases:
        before = len(nodes)
        lane = 0
        for artifact in phase:
            if artifact not in selected or (awaiting_storyboard and artifact != "episode.master"
                                            and _ORDER[artifact][0] > _ORDER["shot.list"][0]):
                continue
            if artifact in ("shot.image", "shot.video") or (storyboard and artifact == "previs.layouts"):
                for index, row in enumerate(shots, 1):
                    identity = row.get("identity")
                    strategy = strategies.get(identity["id"]) if identity else None
                    if strategy and artifact == "shot.image" and strategy["method"] == "text":
                        continue
                    if paired and artifact == "shot.video":
                        if index - 1 in pair_starts:
                            continue
                        if index in pair_starts:
                            following = shots[index]["identity"]
                            target = "pair-" + digest([identity["id"], following["id"]])[:20]
                            add(artifact, target=target, name=f"{index:02d}–{index + 1:02d}",
                                scene=row["index"], shot=index, identity=identity)
                            nodes[-1]["pairedShot"] = following
                            nodes[-1]["savedSeconds"] = pair_starts[index]
                            nodes[-1]["pairReason"] = JOIN[following.get("pairBefore", "same")]
                            continue
                    target = f"shot-{digest(identity['id'])[:20]}" if identity else f"shot-{index:03d}"
                    add(artifact, target=target, name=f"{index:02d}", scene=row["index"], shot=index, identity=identity)
                    if strategy and artifact == "shot.video":
                        nodes[-1]["videoStrategy"] = strategy
                    if profile and artifact == "shot.video":
                        if reason := solo_reason(layout, index - 1, *profile):
                            nodes[-1]["soloReason"] = reason
            elif artifact == "scene.image":
                for row in scenes:
                    add(artifact, target=f"scene-{row['index']}", name=row["heading"] or str(row["index"]), scene=row["index"])
            elif artifact == "character.anchor_set":
                for name in characters:
                    add(artifact, target=f"character-{digest(name)[:12]}", name=name, character=name)
            elif artifact == "prop.image" and storyboard:
                placements = {}
                for row in shots:
                    for prop in row["identity"].get("props", []):
                        placements.setdefault(prop["propId"], (prop, row["index"]))
                for key, (prop, scene) in placements.items():
                    add(artifact, target=f"prop-{digest(key)[:16]}", name=prop["prop"], scene=scene, prop=prop)
            elif artifact == "prop.image":
                props = declared_props(source)
                if len(props) == 1 and (refs := prop_refs_in_description(props, source)):
                    add(artifact, name=props[0], prop=refs[0])
                else:
                    add(artifact)
            else:
                add(artifact)
        if len(nodes) > before:
            column += 1
    excluded = body.get("excludedNodes", [])
    if not isinstance(excluded, list) or len(excluded) > MAX_NODES or any(
        not isinstance(node_id, str) or not re.fullmatch(r"[a-z._]+:[A-Za-z0-9_-]{1,100}", node_id)
        for node_id in excluded
    ):
        raise ValueError("删除节点清单无效")
    excluded_ids = set(excluded)
    legacy_previs = f"previs.layouts:{episode}"
    nodes = [node for node in nodes if node["id"] not in excluded_ids and not (
        storyboard and node["artifact"] == "previs.layouts" and node["scope"] == "shot" and legacy_previs in excluded_ids
    )]

    overrides = body.get("productOverrides", {})
    if not isinstance(overrides, dict) or len(overrides) > MAX_NODES or any(
        not isinstance(key, str) or not re.fullmatch(r"[a-z._]+:[A-Za-z0-9_-]{1,100}", key)
        or not isinstance(edit, dict) or set(edit) - {"artifact", "shotNumber", "shotId", "freeCreation"}
        or "freeCreation" in edit and (edit["freeCreation"] is not True or ":manual-" not in key)
        or not isinstance(edit.get("artifact"), str) or edit["artifact"] not in PRODUCTS
        for key, edit in overrides.items()
    ):
        raise ValueError("节点产物切换清单无效")
    additions = body.get("additions", [])
    if not isinstance(additions, list) or len(additions) > MAX_NODES:
        raise ValueError("新建节点清单无效")
    shot_numbers = {row["id"]: number for number, row in enumerate(layout, 1)}

    def add_variant(base: str, entry: dict, node_id: str, position: dict, scene: int | None = None) -> None:
        artifact = entry["artifact"]
        if PRODUCTS[artifact]["engine"] != PRODUCTS[base]["engine"]:
            raise ValueError("只能切换到同一引擎的产物")
        if "freeCreation" in entry:
            if entry["freeCreation"] is not True or artifact not in FREE_TITLES or ":manual-" not in node_id:
                raise ValueError("仅手动添加的文字、图片和视频可使用自由创作")
            add(artifact)
            free = nodes[-1]
            free.update(id=node_id, title=FREE_TITLES[artifact], scope="episode", target=node_id,
                        freeCreation=True, position=position)
            # A sketch has no storyboard identity, production targets or inherited script.
            if artifact == "shot.video" and "durationSec" in entry:
                duration = entry["durationSec"]
                if type(duration) is not int or not 1 <= duration <= 600:
                    raise ValueError("自由视频时长须为 1–600 秒的整数")
                free["seconds"] = duration
            free["params"] = {k: v for k, v in free["params"].items() if k == "videoModel"}
            return
        shot = None
        if _shot_variant(entry):
            if storyboard and entry.get("shotId") is not None:
                shot = shot_numbers.get(entry["shotId"]) if isinstance(entry["shotId"], str) else None
            else:
                shot = entry.get("shotNumber")
            if type(shot) is not int or not 1 <= shot <= (len(layout) if storyboard else MAX_SHOTS):
                raise ValueError("请从镜头表选择有效镜头" if storyboard else f"镜头编号须为 1–{MAX_SHOTS}")
        row = shots[shot - 1] if shot is not None and shot <= len(shots) else {}
        identity = row.get("identity")
        target = f"shot-{digest(identity['id'])[:20]}" if identity else f"shot-{shot:03d}" if shot is not None else ""
        add(artifact, target=target, name=f"{shot:02d}" if shot is not None else "", scene=row.get("index", scene),
            shot=shot, identity=identity)
        nodes[-1].update(id=node_id, position=position)

    deferred_overrides = set()
    for index, original in enumerate(nodes):
        override = overrides.get(original["id"])
        if override and (override["artifact"] != original["artifact"] or
                         original["scope"] != "shot" and _shot_variant(override)):
            if layout_stale and _shot_variant(override):
                deferred_overrides.add(original["id"])
                continue
            add_variant(original["artifact"], override, original["id"], original["position"], original.get("scene"))
            nodes[index] = nodes.pop()
    if deferred_overrides:
        nodes = [node for node in nodes if node["id"] not in deferred_overrides]

    for entry in additions:
        if not isinstance(entry, dict):
            raise ValueError("节点无效")
        artifact, uid, position = entry.get("artifact"), entry.get("id"), entry.get("position")
        if not isinstance(artifact, str) or artifact not in PRODUCTS or not isinstance(uid, str) or not re.fullmatch(r"[a-z0-9-]{1,40}", uid):
            raise ValueError("请选择已登记的引擎产物")
        if not isinstance(position, dict) or not all(
            type(position.get(axis)) in (int, float) and abs(position[axis]) <= 1_000_000 and isfinite(position[axis])
            for axis in ("x", "y")
        ):
            raise ValueError("节点坐标无效")
        node_id = f"{artifact}:manual-{uid}"
        variant = overrides.get(node_id, entry)
        if layout_stale and _shot_variant(variant):
            continue
        add_variant(artifact, variant, node_id, {axis: position[axis] for axis in ("x", "y")})
    for artifact in ("shot.list", "script.final"):
        if sum(node["artifact"] == artifact for node in nodes) > 1:
            raise ValueError("本集已存在这个节点")
    if len({node["id"] for node in nodes}) != len(nodes):
        raise ValueError("节点 ID 重复")
    if additions or overrides:
        phase_order = {artifact: (column, row) for column, phase in enumerate(phases) for row, artifact in enumerate(phase)}
        nodes.sort(key=lambda node: (phase_order[node["artifact"]], node["target"]))
    if storyboard and script_mode in {"direct", "review"} and isinstance(links, list):
        omitted = {f"{artifact}:{episode}" for artifact in ("script.draft", "script.planning") if artifact not in selected}
        links = [link for link in links if not isinstance(link, dict) or not any(
            isinstance(link.get(end), str) and link[end] in omitted for end in ("from", "to")
        )]
    migrate_previs = storyboard and "previs.layouts" in selected
    if migrate_previs and isinstance(links, list) and len(links) <= MAX_LINKS:
        links = _expand_previs_links(links, nodes, legacy_previs)
    fixed_scenes = scenes_by_index if not manual and not storyboard else None
    edges = _apply_links(nodes, derive_edges(nodes, fixed_scenes=fixed_scenes), links, set(overrides),
                         awaiting_layout=layout_stale)
    excluded_links = body.get("excludedLinks", [])
    if not isinstance(excluded_links, list) or len(excluded_links) > MAX_LINKS or any(
        not isinstance(link, dict) or any(not isinstance(link.get(key), str) or
            not re.fullmatch(r"[a-z._]+:[A-Za-z0-9_-]{1,100}", link[key]) for key in ("from", "to"))
        for link in excluded_links
    ):
        raise ValueError("删除连线清单无效")
    if migrate_previs:
        excluded_links = _expand_previs_links(excluded_links, nodes, legacy_previs)
    removed = {(link["from"], link["to"]) for link in excluded_links}
    edges = [edge for edge in edges if (edge["from"], edge["to"]) not in removed]
    if len(nodes) > MAX_NODES or len(edges) > MAX_LINKS:
        raise ValueError("计划过大，请拆分单集或减少产物")
    inputs: dict[str, list[str]] = {node["id"]: [] for node in nodes}
    for edge in edges:
        inputs[edge["to"]].append(edge["from"])
    # Image-to-image is the one same-stage link. Check the final graph after exclusions.
    if any(edge["label"] == "shot.image" for edge in edges):
        from graphlib import CycleError, TopologicalSorter
        try:
            TopologicalSorter(inputs).prepare()
        except CycleError as exc:
            raise ValueError("画布包含循环连线，请检查参考图来源") from exc
    for node in nodes:
        node["inputs"] = inputs[node["id"]]
        if visual_bible and node["engine"] in ("image", "video", "compose"):
            node.setdefault("visualBible", visual_bible)
    plan = {"version": CATALOG["version"], "episodeId": episode, "nodes": nodes, "edges": edges,
            "shotCounts": shot_counts, "sceneCount": len(scenes), "characters": characters,
            "shotCount": len(layout) if storyboard else requested, "cost": {"estimatedCny": 0, "status": "local-only"}}
    if "sharedBrief" in body:
        if not isinstance(body["sharedBrief"], str) or not 1 <= len(body["sharedBrief"].strip()) <= 4000:
            raise ValueError("跨集设定需要 1 至 4000 字。")
        plan["sharedBrief"] = body["sharedBrief"]
    if "episodeArc" in body:
        arc = body["episodeArc"]
        if (not body.get("sharedBrief") or not isinstance(arc, dict) or set(arc) != {"previous", "next"}
                or any(not isinstance(v, str) or len(v) > 600 for v in arc.values())):
            raise ValueError("分集衔接信息无效，请核对前后集梗概。")
        plan["episodeArc"] = arc
    if "productionCarry" in body:
        from little_crew.runtime.production_state import validate_carry
        if not body.get("sharedBrief"):
            raise ValueError("收场记录仅适用于连续制作。")
        plan["productionCarry"] = validate_carry(body["productionCarry"], plan["episodeId"])
    if "frameDefaults" in body:
        defaults = body["frameDefaults"]
        if (not isinstance(defaults, dict) or set(defaults) - {"imageService", "visionModel", "comfyInput"}
                or any(not isinstance(v, str) or not v.strip() or len(v) > 160 for v in defaults.values())
                or ("comfyInput" in defaults and (
                    defaults["comfyInput"] != "layout"
                    or not re.fullmatch(r"comfyui:(?:sdxl-base|wf-[a-f0-9]{64})", defaults.get("imageService", ""))))
                or ("comfyInput" not in defaults and "imageService" in defaults
                    and not defaults["imageService"].startswith(REGISTRY_IMAGE))):
            raise ValueError("请核对出图和首帧抽检模型。")
        plan["frameDefaults"] = defaults
    if scene_bindings:
        plan["sceneBindings"] = list(scene_bindings.values())
    if paired:
        plan["pairShots"] = True
    if smart:
        plan["smartVideoModel"] = video_model
    if storyboard:
        plan.update(shotMode="storyboard", storyboardBasis=storyboard_basis, storyboardPace=pace,
                    scriptDecision={"mode": script_mode, "reason": script_reason},
                    shotLayout=layout, awaitingStoryboard=not layout and any(
            node["artifact"] == "shot.list" for node in nodes
        ))
    return {**plan, "hash": digest(plan)}


def reconcile_preproduction(request: Mapping[str, Any], plan: dict, *,
                          final_script: dict | None = None, character_sheet: dict | None = None) -> dict | None:
    if plan.get("shotMode") != "storyboard":
        return None
    updated = dict(request)
    changed = False
    script_node = next((node for node in plan["nodes"] if node["artifact"] == "script.final"), None)
    llm_script = script_node is not None and "source" not in script_node
    if isinstance(final_script, dict) and isinstance(final_script.get("scenes"), list) and final_script["scenes"] and (
        llm_script or request.get("productionSeconds") or request.get("productionScenes")
    ):
        scenes = []
        for idx, row in enumerate(final_script["scenes"], 1):
            if not isinstance(row, dict):
                continue
            sid = row.get("id") or row.get("scene_id") or row.get("sceneId") or f"SC-{plan['episodeId']}-{idx:03d}"
            entry: dict[str, Any] = {
                "id": str(sid),
                "index": row["index"] if type(row.get("index")) is int and 1 <= row["index"] <= 999 else idx,
                "heading": str(row.get("heading") or "")[:300],
                "text": str(row.get("text") or ""),
            }
            if isinstance(row.get("characters"), list):
                entry["characters"] = [str(name).strip() for name in row["characters"] if str(name).strip()]
            scenes.append(entry)
        if scenes and scenes != request.get("productionScenes"):
            updated["productionScenes"] = scenes
            updated.pop("shotLayoutBasis", None)
            changed = True
    if isinstance(character_sheet, dict) and isinstance(character_sheet.get("sheets"), list):
        roster = list(dict.fromkeys(
            str(row.get("name") or "").strip()
            for row in character_sheet["sheets"]
            if isinstance(row, dict) and str(row.get("name") or "").strip()
        ))
        if roster != list(plan.get("characters", [])) and roster != request.get("characterRoster"):
            updated["characterRoster"] = roster
            changed = True
    if not changed:
        return None
    expanded = build_engine_plan(updated)
    if expanded["hash"] == plan["hash"]:
        return None
    live = {node["id"] for node in expanded["nodes"]}
    links = [link for link in request.get("links", []) if link.get("from") in live and link.get("to") in live]
    if links != updated.get("links", []):
        updated["links"] = links
        expanded = build_engine_plan(updated)
    return {"request": updated, "plan": expanded, "reason": "assets"}


def reconcile_storyboard(request: Mapping[str, Any], plan: dict, result: dict, final_script: dict | None = None,
                         character_sheet: dict | None = None) -> dict | None:
    shots = result["value"]["shots"]
    if not shots:
        raise ValueError("镜头表没有交付镜头")
    smart = bool(plan.get("smartVideoModel"))
    if smart:
        from little_crew.runtime.shot_handoff import inherit_opening
    layout = _shot_layout([{"id": shot["shotId"], "sceneId": shot["sceneId"], "signature": shot_signature(shot, shots[i - 1] if i else None),
                            **({"durationSec": shot.get("durationSec"), "videoNeeds": video_strategy.requirements(
                                inherit_opening(shot, shots[i - 1] if i else None))} if smart else {}),
                            **({"durationSec": shot["durationSec"]} if request.get("pairShots") and "durationSec" in shot else {}),
                            **({"pairBefore": pair_boundary(shots[i - 1], shot)} if i and request.get("pairShots") else {}),
                            **({"characters": shot["characters"]} if shot.get("characters") else {}),
                            **({"props": props} if (props := shot_prop_refs(shot)) else {})}
                           for i, shot in enumerate(shots)])
    production_scenes = request.get("productionScenes")
    if final_script is not None and (
        request.get("productionSeconds") or request.get("productionScenes")
        or any(node["artifact"] == "script.draft" for node in plan["nodes"])
    ):
        production_scenes = [{**{key: row[key] for key in ("index", "heading", "text", "characters") if key in row},
                              "id": row.get("id") or row.get("scene_id") or f"SC-{plan['episodeId']}-{idx:03d}"}
                             for idx, row in enumerate(final_script["scenes"], 1) if isinstance(row, dict)]
        for idx, row in enumerate(production_scenes, 1):
            if type(row.get("index")) is not int or not 1 <= row["index"] <= 999:
                row["index"] = idx
    roster = request.get("characterRoster")
    if isinstance(character_sheet, dict) and isinstance(character_sheet.get("sheets"), list):
        extracted = list(dict.fromkeys(
            str(row.get("name") or "").strip()
            for row in character_sheet["sheets"]
            if isinstance(row, dict) and str(row.get("name") or "").strip()
        ))
        if extracted != list(plan.get("characters", [])):
            roster = extracted
    if layout == plan["shotLayout"] and production_scenes == request.get("productionScenes") and roster == request.get("characterRoster"):
        return None

    ids = {row["id"] for row in layout}
    identities = {node["id"]: node["shotIdentity"]["id"] for node in plan["nodes"] if "shotIdentity" in node}
    previous_layout = request.get("shotLayout", [])
    stale = bool(previous_layout) and not plan["shotLayout"]

    def previous_shot(variant: dict) -> str:
        number = variant.get("shotNumber")
        by_number = previous_layout[number - 1]["id"] if type(number) is int and 1 <= number <= len(previous_layout) else ""
        return variant.get("shotId") or by_number

    product_overrides = request.get("productOverrides", {})
    removed_additions = set()
    additions = []
    for entry in request.get("additions", []):
        node_id = f"{entry['artifact']}:manual-{entry['id']}"
        variant = product_overrides.get(node_id, entry)
        shot_id = identities.get(node_id)
        if stale and _shot_variant(variant):
            shot_id = previous_shot(variant)
            if shot_id not in ids:
                removed_additions.add(node_id)
                continue
        if shot_id is None:
            additions.append(entry)
        elif shot_id in ids:
            additions.append({**entry, "shotId": shot_id})
    overrides = {}
    for node_id, variant in product_overrides.items():
        if node_id in removed_additions:
            continue
        if stale and _shot_variant(variant):
            shot_id = previous_shot(variant)
            if shot_id not in ids:
                continue
            variant = {**variant, "shotId": shot_id}
        elif variant.get("shotId") and variant["shotId"] not in ids:
            variant = {key: value for key, value in variant.items() if key != "shotId"}
            number = variant.get("shotNumber", 1)
            variant["shotNumber"] = min(len(layout), max(1, number)) if type(number) is int else 1
        overrides[node_id] = variant
    updated = {**request, "shotLayout": layout, "shotLayoutBasis": plan["storyboardBasis"], "additions": additions,
               "productOverrides": overrides, "links": []}
    if production_scenes is not None:
        updated["productionScenes"] = production_scenes
        updated.pop("shotLayoutBasis", None)
    if roster is not None:
        updated["characterRoster"] = roster
    expanded = build_engine_plan(updated)
    if expanded["shotLayout"] != layout:
        raise ValueError("镜头表的场次与当前剧本不一致，请重新生成镜头表")
    updated["shotLayoutBasis"] = expanded["storyboardBasis"]
    live = {node["id"] for node in expanded["nodes"]}
    links = request.get("links", [])
    if not request.get("manual") and "previs.layouts" in _selection(request):
        links = _expand_previs_links(links, expanded["nodes"], f"previs.layouts:{plan['episodeId']}")
    links = [link for link in links if link["from"] in live and link["to"] in live]
    if links:
        updated["links"] = links
        expanded = build_engine_plan(updated)
    return {"request": updated, "plan": expanded}
