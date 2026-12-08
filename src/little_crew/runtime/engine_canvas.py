"""Deterministic engine plans backed by the shared product and workflow contracts."""

from __future__ import annotations

import hashlib
import json
from math import isfinite
import re
from pathlib import Path
from typing import Any, Mapping

from little_crew.agent.episode_showrunner import plan_episode_outline
from little_crew.agent.shot_direction import (
    STORYBOARD_PACE, declared_props, normalize_holdings, normalize_prop_refs, prop_refs_in_description, shot_prop_refs,
)
from little_crew.config import repo_root
from little_crew.runtime.canvas_models import (
    DEFAULT_VISION_MODEL, REFERENCE_PROMPT_PRODUCTS, REGISTRY_IMAGE, REGISTRY_VIDEO, REVIEW_VISION_MODELS,
    WORKFLOW_VISION_ROLES, local_video_reference_error, registered_image_backend, registered_video_backend, vision_models_for_role,
)
from little_crew.runtime.engine_node_cache import shot_signature
from little_crew.runtime.node_workflow import ENGINE_WORKFLOW_LIMITS, PARAM_NUMBERS, _contract, _graph, _scope, _validate_node
from little_crew.runtime.node_workflow_media import MAX_IMAGE_REFERENCES, reference_ids, uploaded_images
from little_crew.runtime.series_continuity import name_key, reference_key, wardrobe_states
from little_crew.runtime.sudorelay_edits import EDIT_MODELS
from little_crew.runtime.workflow_text_artifacts import EDITABLE as EDITABLE_TEXT, script_for_edit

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

# Optional inputs can only come from earlier phases, keeping the plan acyclic.
PHASES = CATALOG["phases"]
DEFAULT_PRODUCTS = set(CATALOG["defaultProducts"])
STORYBOARD_DEFAULT_EXTRAS = tuple(CATALOG["storyboardDefaultExtras"])
MAX_SHOTS = 32
STORYBOARD_CAPACITY = PARAM_NUMBERS["shotNumber"][1]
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
    return _contract({"role": PRODUCTS[artifact]["provider"], "output": artifact})


def _shot_variant(entry: dict) -> bool:
    artifact = entry["artifact"]
    return PRODUCTS[artifact]["scope"] == "shot" or (
        artifact == "previs.layouts" and (entry.get("shotId") is not None or entry.get("shotNumber") is not None)
    )


def _selection(body: Mapping[str, Any], script_mode: str | None = None) -> set[str]:
    requested = body.get("products")
    if requested is None:
        selected = set(DEFAULT_PRODUCTS)
        if body.get("shotMode") == "storyboard":
            selected.update(STORYBOARD_DEFAULT_EXTRAS)
        if body.get("voice") is True:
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
        if closed == selected:
            return closed
        selected = closed


def derive_edges(nodes: list[dict]) -> list[dict]:
    seen: dict[str, list[dict]] = {}
    edges: list[dict] = []
    for node in nodes:
        artifact = node["artifact"]
        ports = _ports(artifact)
        kinds = () if "source" in node else dict.fromkeys(ports["required"] + ports["optional"])
        if artifact == "script.planning" and any("source" in item for item in seen.get("script.final", [])):
            kinds = ("script.final",)
        for kind in kinds:
            if kind == artifact:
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
                candidates = [item for item in candidates if item.get("prop") in refs]
            elif kind == "character.anchor_set":
                cast = set(node.get("shotIdentity", {}).get("characters", []))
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
        review_uploaded_script = artifact == "script.final" and "source" in source and target["artifact"] == "script.planning"
        if (artifact not in ports["required"] + ports["optional"] or "source" in target
                or (_ORDER[artifact] >= _ORDER[target["artifact"]] and not review_uploaded_script)):
            if start in changed_products or end in changed_products:
                continue
            raise ValueError("下游引擎不接收该产物，或连线会改变工序顺序")
        if source["scope"] == target["scope"] == "shot" and source["target"] != target["target"]:
            if start in changed_products or end in changed_products:
                continue
            raise ValueError("逐镜节点需连接同一镜头编号")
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
            edges.extend(sorted(clips, key=lambda edge: by_id[edge["from"]]["params"]["shotNumber"]))
    return edges


def _shot_layout(raw: Any) -> list[dict]:
    if not isinstance(raw, list) or len(raw) > STORYBOARD_CAPACITY:
        raise ValueError(f"本集镜头表的处理容量为 {STORYBOARD_CAPACITY} 镜，请拆分本集")
    ids = set()
    prop_names = {}
    for row in raw:
        fields = {"id", "sceneId", "signature"}
        if (not isinstance(row, dict) or row.keys() - {"props", "characters"} != fields
                or not all(isinstance(row[key], str) for key in fields)
                or not all(re.fullmatch(r"[A-Za-z0-9_-]{1,100}", row[key]) for key in ("id", "sceneId"))
                or not re.fullmatch(r"[a-f0-9]{64}", row["signature"])
                or row["id"] in ids):
            raise ValueError("镜头表包含无效或重复的镜头标识")
        ids.add(row["id"])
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


def build_engine_plan(body: Mapping[str, Any]) -> dict:
    script = body.get("script", "")
    episode = body.get("episodeId", "E01")
    requested = body.get("shotCount", 6)
    style = body.get("style", "")
    pace = body.get("pace", "steady")
    production_seconds = body.get("productionSeconds")
    production_scenes_target, production_shots_target = body.get("productionSceneTarget"), body.get("productionShotTarget")
    manual = body.get("manual") is True
    storyboard = not manual and body.get("shotMode") == "storyboard"
    links = body.get("links", [])
    manual_revision = isinstance(links, list) and any(
        isinstance(link, dict) and link.get("to") == f"script.final:{episode}" for link in links
    )
    preserve_script = body.get("preserveScript", not manual_revision)
    if type(preserve_script) is not bool:
        raise ValueError("保留原剧本的选项无效")
    if not isinstance(script, str) or len(script.strip()) > 12000 or not (manual or script.strip()):
        raise ValueError("请填写 1–12000 字的剧本")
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
    if production_scenes_target is not None and (type(production_scenes_target) is not int or not 1 <= production_scenes_target <= 8):
        raise ValueError("单集制作支持 1–8 场，请调整场数或拆分单集。")
    if production_shots_target is not None and (type(production_shots_target) is not int
                                                or not 2 <= production_shots_target <= STORYBOARD_CAPACITY):
        raise ValueError(f"分镜目标须为 2–{STORYBOARD_CAPACITY} 镜")
    if production_scenes_target and production_shots_target and production_shots_target < production_scenes_target * 2:
        raise ValueError("每场至少两镜，请调整场数或镜头数。")
    outline = plan_episode_outline(script.strip(), episode, None if storyboard else requested) if script.strip() else {"scenes": [], "characters": []}
    brief_scenes = outline["scenes"]
    production_scenes = body.get("productionScenes")
    if production_scenes is not None:
        if not storyboard:
            raise ValueError("制作场次须来自分镜驱动的单集")
        normalized = script_for_edit({"scenes": production_scenes}, episode)["scenes"]
        source_text = "\n".join(f"[场{row['index']}] {row['heading']}\n{row['text']}" for row in normalized)
        if len(source_text) > 12000:
            raise ValueError("定稿超过 12000 字，请先缩减剧本")
        parsed = plan_episode_outline(source_text, episode, None)
        scenes = [{**row, "id": final["id"], "characters": list(dict.fromkeys([*row["characters"], *final.get("characters", [])]))}
                  for row, final in zip(parsed["scenes"], normalized, strict=True)]
        outline = {"scenes": scenes, "characters": list(dict.fromkeys(name for row in scenes for name in row["characters"]))}
    character_roster = body.get("characterRoster")
    if character_roster is not None:
        if (not isinstance(character_roster, list) or len(character_roster) > 64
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
    layout = [] if layout_stale else saved_layout
    shots = ([{"index": scene_by_id.get(row["sceneId"]), "identity": row} for row in layout] if storyboard
             else [row for row in scenes for _ in range(shot_counts[row["id"]])])
    characters = list(dict.fromkeys(item.strip() for item in character_roster)) if character_roster is not None else outline["characters"]
    wardrobe = wardrobe_states(scenes)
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
        if artifact in REFERENCE_PROMPT_PRODUCTS | {"art.bible", "shot.image"} and style.strip():
            params["prompt"] = style.strip()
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
        if identity:
            node["shotIdentity"] = identity
        if prop:
            node["prop"] = prop
        if artifact == "character.anchor_set" and character:
            key = name_key(character)
            clothes = {wardrobe[row["id"]].get(key, "") for row in scenes if character in row["characters"]}
            node["seriesReference"] = reference_key(artifact, character, style=style,
                                                   change=next(iter(clothes)) if len(clothes) == 1 else "")
        elif artifact == "scene.image" and name:
            node["seriesReference"] = reference_key(artifact, name, style=style)
        elif artifact == "prop.image" and prop:
            node["seriesReference"] = reference_key(artifact, prop["prop"], style=style)
        elif artifact == "shot.image" and (scene_row := scenes_by_index.get(scene)):
            node["seriesFrame"] = {"scene": reference_key("scene.image", scene_row["heading"], style=style),
                                   "wardrobe": wardrobe[scene_row["id"]], "style": style}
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
                    target = f"shot-{digest(identity['id'])[:20]}" if identity else f"shot-{index:03d}"
                    add(artifact, target=target, name=f"{index:02d}", scene=row["index"], shot=index, identity=identity)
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
        or not isinstance(edit, dict) or set(edit) - {"artifact", "shotNumber", "shotId"}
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
    edges = _apply_links(nodes, derive_edges(nodes), links, set(overrides), awaiting_layout=layout_stale)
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
    for node in nodes:
        node["inputs"] = inputs[node["id"]]
    plan = {"version": CATALOG["version"], "episodeId": episode, "nodes": nodes, "edges": edges,
            "shotCounts": shot_counts, "sceneCount": len(scenes), "characters": characters,
            "shotCount": len(layout) if storyboard else requested, "cost": {"estimatedCny": 0, "status": "local-only"}}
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
                "text": str(row.get("text") or "")[:12000],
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
        ))[:64]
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
    layout = _shot_layout([{"id": shot["shotId"], "sceneId": shot["sceneId"], "signature": shot_signature(shot),
                            **({"characters": shot["characters"]} if shot.get("characters") else {}),
                            **({"props": props} if (props := shot_prop_refs(shot)) else {})}
                           for shot in shots])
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
        ))[:64]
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


def engine_workflow(body: Mapping[str, Any], *, preview: dict | None = None, versions: dict | None = None,
                    validate_dispatch: bool = True) -> tuple[dict, dict]:
    """Reconstruct the reviewed graph before invoking any provider."""
    request = body.get("plan")
    if not isinstance(request, dict):
        raise ValueError("缺少引擎计划")
    plan = build_engine_plan(request)
    if body.get("confirmedHash") != plan["hash"]:
        raise ValueError("计划已变化，请重新预览并确认")
    edits = body.get("edits", {})
    by_id = {node["id"]: node for node in plan["nodes"]}
    if not isinstance(edits, dict) or any(key not in by_id or not isinstance(value, dict)
                                          for key, value in edits.items()):
        raise ValueError("节点参数无效")
    continuity = body.get("continuityEdits", {})
    shot_key = re.compile(r"[A-Za-z0-9_-]{1,100}")
    if not isinstance(continuity, dict) or len(continuity) > STORYBOARD_CAPACITY:
        raise ValueError("接戏修正无效")
    corrections = {}
    by_number = {}
    for shot_id, change in continuity.items():
        if (not isinstance(shot_id, str) or not shot_key.fullmatch(shot_id) or not isinstance(change, dict)
                or type(change.get("shotNumber")) is not int or not 1 <= change["shotNumber"] <= STORYBOARD_CAPACITY):
            raise ValueError("接戏修正的镜头无效")
        rows = normalize_holdings(change.get("holdings"))
        if not rows or len(rows) != len(change["holdings"]) or change["shotNumber"] in by_number:
            raise ValueError("接戏修正的持物信息无效")
        corrections[shot_id] = rows
        by_number[change["shotNumber"]] = shot_id
    around = body.get("reviewAroundShotId")
    if around is not None and (
        not isinstance(around, str) or not shot_key.fullmatch(around)
        or not isinstance(body.get("target"), str)
        or by_id.get(body["target"], {}).get("artifact") != "continuity.report"
        or body.get("reuseInputs") is not True or body.get("downstream") is True
    ):
        raise ValueError("局部复核必须选中场记节点，并复用现成镜头")
    previs_edits = body.get("previsEdits", {})
    if not isinstance(previs_edits, dict) or any(
        key not in by_id or by_id[key]["artifact"] != "previs.layouts" or
        not isinstance(edits_by_shot, dict) or len(edits_by_shot) > STORYBOARD_CAPACITY or any(
            not isinstance(shot_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", shot_id) or not isinstance(patch, dict)
            for shot_id, patch in edits_by_shot.items()
        ) for key, edits_by_shot in previs_edits.items()
    ):
        raise ValueError("白模参考编辑无效")
    layouts_for_video = {edge["to"]: edge["from"] for edge in plan["edges"] if edge["label"] == "previs.layouts"}
    nodes = []
    direct_video_inputs = set()
    timeline_masters = set()
    imported_clips = set()
    manual_nodes = set()
    reused_anchors = set()
    direct_adopted = set()
    edited_text = set()
    linked_subjects = {edge["to"] for edge in plan["edges"] if edge["label"] in {"character.anchor_set", "prop.image"}}
    linked_scenes = {edge["to"] for edge in plan["edges"] if edge["label"] == "scene.image"}
    previs_scene_inputs = set()
    vision_catalogs = {}
    for node in plan["nodes"]:
        artifact = node["artifact"]
        edit = edits.get(node["id"], {})
        if artifact == "scene.image" and "viewGrid" in edit:
            edit = {key: value for key, value in edit.items() if key != "viewGrid"}
        if artifact == "shot.video" and {"seconds", "fps", "motion"} & edit.keys():
            edit = {key: value for key, value in edit.items() if key not in {"seconds", "fps", "motion"}}
        visual_verdict = artifact == "review.verdict"
        reference_prompt = artifact in REFERENCE_PROMPT_PRODUCTS
        uses_workflow_vision = artifact in WORKFLOW_VISION_ROLES
        if visual_verdict:
            previous_focus = edit.get("prompt")
            edit = {key: value for key, value in edit.items()
                    if key not in {"model", "prompt", "temperature", "reasoningEffort", "maxTokens", "vision"}}
            if not edit.get("sourceText") and isinstance(previous_focus, str) and previous_focus.strip():
                edit["sourceText"] = previous_focus.strip()
        product = PRODUCTS[artifact]
        controls = set(product.get("controls", ())) if "source" not in node else set()
        if "model" in controls:
            controls.update(("reasoningEffort", "maxTokens"))
        if "visionModel" in controls:
            controls.update(("visionTemperature", "visionEffort"))
        if "source" not in node and product["engine"] in {"image", "video"}:
            controls.update(("promptModel", "promptTemperature", "promptEffort"))
        asset_keys = {"seriesAssetId", "seriesRevision", "revisionModel"} if artifact == "character.anchor_set" else (
            {"seriesReferenceIds"} if artifact == "shot.image" else {"timelineEdit"} if artifact == "episode.master" else set())
        references = set(product.get("references", ()))
        if product.get("multipleImages"):
            references.add("referenceImages")
        revision = edit.get("textRevision")
        if "textRevision" in edit:
            if artifact not in EDITABLE_TEXT or not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{32}", revision):
                raise ValueError("此节点的文字版本无效")
            edited_text.add(node["id"])
        if set(edit) - {*controls, *references, "inputMode", "sourceText", "textRevision", *asset_keys}:
            raise ValueError("此引擎节点不支持所选参数或参考素材")
        series_asset = edit.get("seriesAssetId")
        series_revision = edit.get("seriesRevision")
        if "seriesAssetId" in edit and (not isinstance(series_asset, str) or not re.fullmatch(r"[a-f0-9]{32}", series_asset)):
            raise ValueError("请选择有效的系列人物参考图")
        if "seriesRevision" in edit and (not series_asset or not isinstance(series_revision, str)
                                          or len(series_revision) > 1200):
            raise ValueError("改图须选用系列人物参考图，修改说明最多 1200 字")
        if "revisionModel" in edit and (series_revision is None or edit["revisionModel"] not in EDIT_MODELS):
            raise ValueError("请选择资产库支持的改图模型")
        series_references = edit.get("seriesReferenceIds", [])
        if (not isinstance(series_references, list) or len(series_references) > MAX_IMAGE_REFERENCES
                or any(not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}", key) for key in series_references)
                or len(set(series_references)) != len(series_references)):
            raise ValueError("所选系列人物参考图无效或过多")
        input_mode = edit.get("inputMode", "linked")
        source_text = edit.get("sourceText", "")
        if input_mode not in ("linked", "manual") or not isinstance(source_text, str) or len(source_text) > 12000:
            raise ValueError("节点输入模式或文本无效")
        if input_mode == "manual":
            manual_nodes.add(node["id"])
        if "model" in controls and not edit.get("model") and {"prompt", "temperature", "reasoningEffort", "maxTokens"} & edit.keys():
            raise ValueError("请先为这个节点选择文本模型")
        if "vision" in edit and type(edit["vision"]) is not bool:
            raise ValueError("视觉抽检开关无效")
        vision_model = edit.get("visionModel", DEFAULT_VISION_MODEL)
        vision_role = WORKFLOW_VISION_ROLES.get(artifact, product["provider"])
        if visual_verdict or "visionModel" in edit or edit.get("vision"):
            vision_models = REVIEW_VISION_MODELS
            if visual_verdict or reference_prompt or uses_workflow_vision:
                if vision_role not in vision_catalogs:
                    from little_crew.models.registry import build_default_registry

                    vision_catalogs[vision_role] = {model.model_id: model for model in vision_models_for_role(build_default_registry(), vision_role)}
                vision_models = vision_catalogs[vision_role]
            if not isinstance(vision_model, str) or vision_model not in vision_models:
                raise ValueError("请选择受支持的视觉模型")
        keys = reference_ids(edit)
        images = uploaded_images(edit)
        if images or series_references or edit.get("referenceVideo") or edit.get("referenceAudio"):
            # Keep media mentions out of the script parser's @character syntax.
            source_text = re.sub(r"@(图片|视频|音频)([1-9][0-9]{0,2})(?![0-9])", r"\1 \2", source_text)
        if "adoptReference" in edit and type(edit["adoptReference"]) is not bool:
            raise ValueError("直接采用产物的开关无效")
        if edit.get("adoptReference") is True:
            if artifact == "shot.video":
                if not edit.get("referenceVideo"):
                    raise ValueError("请先上传要直接作为产物的视频")
                adopt = not str(edit.get("videoModel", "")).startswith(REGISTRY_VIDEO)
            else:
                if len(images) != 1:
                    raise ValueError("请先上传要直接采用的图片")
                adopt = not edit.get("imageService")
        elif edit.get("adoptReference") is False:
            adopt = False
        else:
            adopt = not edit.get("imageService") and (
                "adoptReference" in controls and artifact != "shot.video"
                and bool(edit.get("referenceImages")) and len(images) == 1 and not source_text.strip()
                and not edit.get("prompt") and not edit.get("promptModel") and not (reference_prompt and edit.get("vision"))
                and not series_references and not node.get("prop")
                and (node["id"] not in linked_subjects or input_mode == "manual")
            )
        if adopt:
            direct_adopted.add(node["id"])
        pure_series_reuse = bool(
            series_asset and series_revision is None and not source_text.strip()
            and not edit.get("prompt") and not images and not adopt
        )
        if pure_series_reuse or (series_asset and series_revision is not None):
            reused_anchors.add(node["id"])
        if keys and artifact == "shot.video":
            local_clip = "referenceVideo" in keys and (adopt or not str(edit.get("videoModel", "")).startswith(REGISTRY_VIDEO))
            if images or local_clip:
                direct_video_inputs.add(node["id"])
            if local_clip:
                imported_clips.add(node["id"])
        params = dict(node["params"])
        params.update({key: edit[key] for key in controls if key in edit
                       and key not in {"seconds", "fps", "vision", "visionModel", "adoptReference"}})
        presets = CATALOG["modelPresets"]
        if params.get("model"):
            preset = presets[CATALOG["textModelPresets"].get(artifact, "text")]
            params.setdefault("temperature", preset["temperature"])
            params.setdefault("reasoningEffort", preset["effort"])
            params.setdefault("maxTokens", preset["maxTokens"])
        if params.get("promptModel"):
            preset = presets["creative"]
            params.setdefault("promptTemperature", preset["temperature"])
            params.setdefault("promptEffort", preset["effort"])
            params["promptMaxTokens"] = preset["maxTokens"]
        if adopt:
            for key in ("imageService", "videoModel", "promptModel", "promptTemperature", "promptEffort", "promptMaxTokens"):
                params.pop(key, None)
        if series_revision is not None:
            params = {}
        converted = {"id": node["id"], "output": artifact, "params": params,
                     **{key: edit[key] for key in keys},
                     "engineVersion": ENGINE_EXECUTION_VERSION,
                     "engine": node["engine"], "episodeId": plan["episodeId"]}
        if revision:
            converted["textRevision"] = revision
        if "source" in node:
            converted["text"] = source_text.strip() or node["source"]
        else:
            converted["role"] = product["provider"]
            if series_asset:
                converted["seriesAssetId"] = series_asset
                if series_revision is not None:
                    converted["seriesRevision"] = series_revision.strip()
                    if "revisionModel" in edit:
                        converted["revisionModel"] = edit["revisionModel"]
            if series_references:
                converted["seriesReferenceIds"] = series_references
            if adopt:
                converted["adoptReference"] = True
            if source_text.strip() and series_revision is None:
                converted["sourceText"] = source_text.strip()
            if input_mode == "manual":
                converted["inputMode"] = "manual"
        if artifact in {"scene.image", "prop.image"} and "scene" in node:
            converted["scene"] = node["scene"]
        if artifact == "prop.image" and "prop" in node:
            converted["prop"] = node["prop"]
        if artifact == "episode.master" and "timelineEdit" in edit:
            converted["timelineEdit"] = edit["timelineEdit"]
            timeline_masters.add(node["id"])
        if artifact == "episode.master" and body.get("directorRequireReview") is True:
            converted["directorRequireReview"] = True
        if "seconds" in node or "seconds" in edit:
            converted["seconds"] = edit.get("seconds", node.get("seconds"))
        if "fps" in edit:
            converted["fps"] = edit["fps"]
        uses_reference_prompt = reference_prompt and not adopt and node["id"] not in reused_anchors
        linked_scene = artifact == "previs.layouts" and input_mode != "manual" and node["id"] in linked_scenes and not images
        vision_has_input = not reference_prompt or uses_reference_prompt
        if artifact == "previs.layouts":
            vision_has_input = bool(images or linked_scene)
        if not adopt and (visual_verdict or edit.get("vision") and vision_has_input):
            converted["visionModel"] = vision_model
            if uses_reference_prompt:
                for field in ("promptModel", "promptTemperature", "promptEffort", "promptMaxTokens"):
                    params.pop(field, None)
            preset = presets["vision"]
            params.setdefault("visionTemperature", preset["temperature"])
            params.setdefault("visionEffort", preset["effort"])
            params["visionMaxTokens"] = preset["maxTokens"]
            if linked_scene:
                previs_scene_inputs.add(node["id"])
            if uses_reference_prompt or visual_verdict or uses_workflow_vision:
                backend = vision_catalogs[vision_role][vision_model].backends[0]
                converted["visionExecutionVersion"] = digest([backend.endpoint, backend.path, backend.body_template])
            if uses_reference_prompt:
                converted["engineVersion"] = "engine-reference-prompt/v2"
        if artifact == "shot.list":
            converted["shotCounts"] = plan["shotCounts"]
            if plan.get("shotMode") == "storyboard":
                converted["storyboardCapacity"] = STORYBOARD_CAPACITY
                converted["storyboardPace"] = plan["storyboardPace"]
                converted["engineVersion"] = "engine-storyboard/v4"
        if "shotIdentity" in node:
            converted["shotIdentity"] = node["shotIdentity"]
        if artifact == node["artifact"]:
            for field in ("seriesReference", "seriesFrame"):
                if field in node:
                    converted[field] = node[field]
            if "seriesReference" in converted:
                converted["seriesLabel"] = (
                    node.get("params", {}).get("title")
                    or (node["title"].partition("-")[2] if artifact == "character.anchor_set" and "-" in node["title"]
                        else node["title"].partition(" · ")[2])
                )[:200]
        if artifact == "continuity.report":
            if corrections:
                converted["continuityEdits"] = corrections
            if around and node["id"] == body.get("target"):
                converted["reviewAroundShotId"] = around
        elif artifact in {"shot.image", "shot.video"}:
            identity = node.get("shotIdentity")
            shot_id = identity["id"] if identity else by_number.get(params.get("shotNumber"))
            if shot_id in corrections:
                converted["continuityEdits"] = {shot_id: corrections[shot_id]}
        if artifact in {"shot.image", "shot.video"} and node["id"] not in imported_clips and input_mode != "manual":
            patches = previs_edits.get(layouts_for_video.get(node["id"]))
            if patches:
                identity = node.get("shotIdentity")
                if identity:
                    shot_id = identity["id"]
                    patches = {shot_id: patches[shot_id]} if shot_id in patches else {}
                if patches:
                    converted["previsReferenceEdits"] = patches
        if artifact == "character.anchor_set":
            converted["engineVersion"] = "character-reference/v3"
        elif artifact == "shot.video":
            # v4：画布片段不再叠加首尾淡入淡出（拼接接缝会出单帧纯黑），
            # 版本号进缓存键，保证旧片段按新规则重渲。
            converted["engineVersion"] = "shot-video/v4"
            video_render_profile(converted)
        elif artifact == "scene.image":
            converted["engineVersion"] = "scene-reference/v2"
        elif artifact == "prop.image":
            converted["engineVersion"] = "prop-reference/v3"
        elif artifact in {"shot.image", "previs.layouts"}:
            converted["engineVersion"] = "engine-canvas/v11"
        elif artifact == "review.verdict":
            converted["engineVersion"] = "engine-canvas/v4"
        elif artifact in {"review.precompose", "episode.master"}:
            converted["engineVersion"] = "reviewed-video/v1"
        elif artifact in {"continuity.report", "compliance.report"}:
            converted["engineVersion"] = "engine-canvas/v3"
        if edit:
            _validate_node(converted, {})
        nodes.append(converted)
    target = body.get("target")
    if target is not None and (not isinstance(target, str) or target not in by_id):
        raise ValueError("要运行的节点不存在")
    if target is None and plan.get("awaitingStoryboard"):
        target = next(node["id"] for node in plan["nodes"] if node["artifact"] == "shot.list")
    edges = [edge for edge in plan["edges"] if not (
        edge["to"] in manual_nodes or edge["to"] in reused_anchors or edge["to"] in direct_adopted or edge["to"] in edited_text or
        edge["to"] in timeline_masters and edge["label"] in {"shot.video", "shot.music", "shot.voice"} or
        edge["label"] == "shot.image" and edge["to"] in direct_video_inputs or
        edge["label"] == "scene.image" and by_id[edge["to"]]["artifact"] == "previs.layouts" and edge["to"] not in previs_scene_inputs or
        edge["label"] == "previs.layouts" and edge["to"] in imported_clips
    )]
    repair_frame = body.get("repairFrameNodeId")
    if repair_frame is not None and (
        not isinstance(repair_frame, str) or body.get("force") is not True
        or body.get("downstream") is True or body.get("reuseInputs") is True
        or by_id.get(target, {}).get("artifact") != "shot.video"
        or not any(edge["from"] == repair_frame and edge["to"] == target and edge["label"] == "shot.image"
                   for edge in edges)
    ):
        raise ValueError("返工首帧必须是这个视频节点的直接输入")
    reuse_inputs = target is not None and body.get("downstream") is not True and body.get("reuseInputs") is True
    workflow = {"nodes": nodes, "edges": edges, "target": target,
                "downstream": body.get("downstream"), "force": body.get("force"), "reuseInputs": reuse_inputs,
                **({"repairFrameNodeId": repair_frame} if repair_frame else {})}
    if versions is not None:
        versions.update(_workflow_input_versions(workflow, body.get("seriesKey")))
    if not validate_dispatch:
        return plan, workflow
    models = {node["id"]: node["params"]["model"] for node in nodes
              if node["params"].get("model") and node["id"] not in edited_text}
    vision_nodes = {node["id"]: node["visionModel"] for node in nodes if node.get("visionModel")}
    edit_nodes = {node["id"] for node in nodes if node.get("seriesRevision")}
    has_frame_input = {edge["to"] for edge in edges if edge["label"] == "shot.image"}
    registered_videos = {node["id"]: node for node in nodes
                         if not node.get("adoptReference") and str(node["params"].get("videoModel", "")).startswith(REGISTRY_VIDEO)}
    invalid_local_videos = {node["id"]: error for node in nodes
                            if node["output"] == "shot.video" and not node.get("adoptReference") and node["id"] not in registered_videos
                            and (error := local_video_reference_error(len(uploaded_images(node)), bool(node.get("referenceVideo"))))}
    creative_models = {node["id"]: node["params"]["promptModel"] for node in nodes
                       if node["params"].get("promptModel") and not (
                           node.get("adoptReference") or node["id"] in reused_anchors or
                           node.get("referenceVideo") and node["id"] not in registered_videos or
                           node["output"] == "cover.image" and (node["id"] in has_frame_input or uploaded_images(node))
                       )}
    registered_images = {node["id"]: node for node in nodes
                         if node["params"].get("imageService", "").startswith(REGISTRY_IMAGE)
                         and node["id"] not in registered_videos
                         and not (node.get("adoptReference") or node["id"] in reused_anchors)
                         and (node["output"] not in {"cover.image", "shot.video"}
                              or node["id"] not in has_frame_input and not (uploaded_images(node) or node.get("referenceVideo")))}
    cloud_voice = {node["id"] for node in nodes if node["params"].get("voiceModel") == "tts-http" and not node.get("referenceAudio")}
    cloud_music = {node["id"] for node in nodes if node["params"].get("musicModel") == "cloud" and not node.get("referenceAudio")}
    if preview is not None or models or creative_models or vision_nodes or edit_nodes or registered_images or registered_videos or invalid_local_videos or cloud_voice or cloud_music:
        incoming, successors, order = _graph({node["id"]: node for node in nodes}, edges)
        scoped = [target] if reuse_inputs else _scope(workflow, incoming, successors, order)
        active = set(scoped)
        for key in active & invalid_local_videos.keys():
            raise ValueError(invalid_local_videos[key])
        active_models = {models[key] for key in active if key in models}
        active_models.update(creative_models[key] for key in active if key in creative_models)
        active_vision = {vision_nodes[key] for key in active if key in vision_nodes}
        active_cloud = active & (edit_nodes | registered_images.keys() | registered_videos.keys() | cloud_voice | cloud_music)
        if preview is not None:
            preview.update(scope=scoped, metered=bool(active_models or active_vision or active_cloud))
        if (active_models or active_vision or active_cloud) and body.get("confirmModelUse") is not True:
            raise ValueError("请先确认本次运行会调用所选模型")
        for key in active & registered_images.keys():
            image = registered_images[key]
            registered_image_backend(image["params"]["imageService"], image["role"])
        for key in active & registered_videos.keys():
            node = registered_videos[key]
            from little_crew.runtime.video_88api import validate_inputs

            model, backend, modes = registered_video_backend(node["params"]["videoModel"])
            validate_inputs(model.display_name, modes, has_images=key in has_frame_input or bool(uploaded_images(node)),
                            has_video=bool(node.get("referenceVideo")))
            node.update(executionModel=model.display_name,
                        executionVersion=digest([backend.endpoint, model.model_id, modes, "88api-video/v1"]))
        if active_models:
            from little_crew.runtime.role_overrides import model_choices

            available = {model["id"] for model in model_choices() if model["configured"]}
            if active_models - available:
                raise ValueError("有文本模型尚未配置或已移除，请重新选择")
        if active_vision:
            from little_crew.agent.llm import LlmClient

            if any(not LlmClient(model_id).configured for model_id in active_vision):
                raise ValueError("请先在设置中配置所选视觉模型的密钥")
    return plan, workflow


def _workflow_input_versions(workflow: dict, series_key: str | None) -> dict[str, str]:
    by_id = {node["id"]: node for node in workflow["nodes"]}
    incoming, _, order = _graph(by_id, workflow["edges"])
    versions = {}
    for node_id in order:
        node = {key: value for key, value in by_id[node_id].items() if key != "directorRequireReview"}
        upstream = {artifact: [versions[source] for source in sources]
                    for artifact, sources in incoming[node_id].items()}
        versions[node_id] = digest([series_key, node, upstream])
    return versions


def workflow_input_versions(body: Mapping[str, Any]) -> dict[str, str]:
    versions: dict[str, str] = {}
    engine_workflow(body, versions=versions, validate_dispatch=False)
    return versions
