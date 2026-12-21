"""Compile workbench plans into validated execution requests."""
from __future__ import annotations

from little_crew.agent.production_limits import MAX_EPISODE_SCRIPT

import re
from typing import Any
from typing import Mapping
from little_crew.agent import video_strategy
from little_crew.agent.shot_direction import normalize_holdings
from little_crew.runtime.canvas_models import DEFAULT_REVIEW_MODEL
from little_crew.runtime.canvas_models import DEFAULT_VISION_MODEL
from little_crew.runtime.canvas_models import REFERENCE_PROMPT_PRODUCTS
from little_crew.runtime.canvas_models import REGISTRY_IMAGE
from little_crew.runtime.canvas_models import REGISTRY_VIDEO
from little_crew.runtime.canvas_models import REVIEW_VISION_MODELS
from little_crew.runtime.canvas_models import WORKFLOW_VISION_ROLES
from little_crew.runtime.canvas_models import local_video_reference_error
from little_crew.runtime.canvas_models import registered_image_backend
from little_crew.runtime.canvas_models import registered_video_backend
from little_crew.runtime.canvas_models import vision_models_for_role
from little_crew.runtime.node_workflow import _graph
from little_crew.runtime.node_workflow import _scope
from little_crew.runtime.node_workflow import _validate_node
from little_crew.runtime.node_workflow_media import MAX_IMAGE_REFERENCES
from little_crew.runtime.node_workflow_media import reference_ids
from little_crew.runtime.node_workflow_media import uploaded_images
from little_crew.runtime.sudorelay_edits import EDIT_MODELS
from little_crew.runtime.workflow_text_artifacts import EDITABLE as EDITABLE_TEXT
from little_crew.runtime.engine_plan import (
    CATALOG,
    DEFAULT_PRODUCTS,
    ENGINE_EXECUTION_VERSION,
    FREE_TITLES,
    MAX_LINKS,
    MAX_NODES,
    MAX_SHOTS,
    PHASES,
    PRODUCTS,
    STORYBOARD_CAPACITY,
    STORYBOARD_DEFAULT_EXTRAS,
    _ORDER,
    _PACKAGED,
    _VIDEO_IMAGE_INPUTS,
    _apply_links,
    _expand_previs_links,
    _ports,
    _selection,
    _shot_layout,
    _shot_variant,
    _video_strategies,
    build_engine_plan,
    default_products,
    derive_edges,
    digest,
    expanded_edits,
    frame_edits,
    node_creator,
    reconcile_preproduction,
    reconcile_storyboard,
    video_render_profile,
    workflow_board_identity,
)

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
    if "onlyTargets" in body:
        only = body["onlyTargets"]
        if (not isinstance(only, list) or not only
                or any(not isinstance(key, str) or key not in by_id for key in only)):
            raise ValueError("请选择当前画布中要运行的节点")
    if not isinstance(edits, dict) or any(key not in by_id or not isinstance(value, dict)
                                          for key, value in edits.items()):
        raise ValueError("节点参数无效")
    if request.get("frameDefaults"):
        inherited = frame_edits(request, plan)
        edits = {**inherited, **edits}
        # A prompt-only takeover must not drop the local workflow and route to a
        # different default. Explicit changes of provider or input remain authoritative.
        for key, default in inherited.items():
            current = edits[key]
            if (default.get("comfyInput") == "layout" and not current.get("adoptReference")
                    and current.get("imageService", default["imageService"]) == default["imageService"]):
                edits[key] = {"imageService": default["imageService"], "comfyInput": "layout", **current}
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
    from little_crew.runtime import story_bible
    story = story_bible.prepare(body, plan)
    nodes = []
    direct_video_inputs = set()
    text_video_nodes = set()
    timeline_masters = set()
    imported_clips = set()
    manual_nodes = set()
    reused_anchors = set()
    direct_adopted = set()
    edited_text = set()
    linked_sketches = {edge["to"] for edge in plan["edges"] if by_id[edge["to"]].get("freeCreation")}
    linked_subjects = {edge["to"] for edge in plan["edges"] if edge["label"] in {"character.anchor_set", "prop.image"}}
    linked_subjects.update(edge["to"] for edge in plan["edges"] if edge["label"] == "character.sheet"
                           and edits.get(edge["from"], {}).get("characterSkill") in ("clean", "dream"))
    linked_scenes = {edge["to"] for edge in plan["edges"] if edge["label"] == "scene.image"}
    previs_scene_inputs = set()
    vision_catalogs = {}
    for node in plan["nodes"]:
        artifact = node["artifact"]
        edit = edits.get(node["id"], {})
        if "mediaRevision" in edit:
            from little_crew.runtime.media_history import PRODUCTS as MEDIA_PRODUCTS

            revision = edit["mediaRevision"]
            if (artifact not in MEDIA_PRODUCTS or "source" in node or not isinstance(revision, str)
                    or not re.fullmatch(r"[a-f0-9]{64}", revision)):
                raise ValueError("请选择有效的媒体版本")
            # Frozen media is an input. No model selection, upstream execution or review substitution.
            frozen = {"id": node["id"], "output": artifact, "engine": node["engine"], "params": {},
                      "role": PRODUCTS[artifact]["provider"], "episodeId": plan["episodeId"], "mediaRevision": revision,
                      **{k: node[k] for k in ("shotIdentity", "prop") if k in node}}
            if "shotNumber" in node["params"]:
                frozen["params"]["shotNumber"] = node["params"]["shotNumber"]
            nodes.append(frozen)
            direct_adopted.add(node["id"])
            continue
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
            controls.update(("promptModel", "promptTemperature", "promptEffort", "promptStrategy", "promptVariant"))
            if artifact == "shot.video":
                controls.update(("audioPolicy", "motionReference"))
        asset_keys = {"seriesAssetId", "seriesRevision", "revisionModel"} if artifact == "character.anchor_set" else (
            {"seriesReferenceIds"} if artifact == "shot.image" else {"timelineEdit"} if artifact == "episode.master" else set())
        comfy_params = {}
        if "source" not in node:
            if artifact == "character.sheet":
                asset_keys.add("characterSkill")
            if artifact == "character.anchor_set":
                asset_keys.add("characterReferenceUse")
            if artifact == "shot.image" and ("comfyInput" in edit or "comfyStrength" in edit):
                from little_crew.runtime import comfy_inputs
                asset_keys.update(("comfyInput", "comfyStrength"))
                comfy_params = comfy_inputs.options(edit, professional=not node.get("freeCreation"))
            if artifact == "shot.image" and not node.get("freeCreation"):
                asset_keys.update(("frameGuideMode", "strictFraming", "framePromptMode", "frameReviewMode"))
                if edit.get("frameReviewMode", "production") not in ("production", "strict"):
                    raise ValueError("首帧验收模式无效")
                if edit.get("framePromptMode", "compact") not in ("standard", "compact"):
                    raise ValueError("首帧提示词模式无效")
                if edit.get("frameGuideMode", "auto") not in ("text", "auto") or type(edit.get("strictFraming", False)) is not bool:
                    raise ValueError("首帧构图参考或景别验收方式无效")
            if artifact == "shot.voice":
                asset_keys.add("voiceBindings")
            if reference_prompt:
                asset_keys.add("checkConsistency")
            if artifact in {"character.anchor_set", "prop.image"}:
                asset_keys.add("seriesPromptHash")
                if "seriesPromptHash" in edit and not re.fullmatch(r"[0-9a-f]{64}", str(edit["seriesPromptHash"])):
                    raise ValueError("系列参考图的提示词标记无效")
            if product["engine"] in ("image", "video"):
                asset_keys.update(("styleBinding", "stylePreset", "lighting", "colorPreset"))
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
        if "seriesAssetId" in edit and (not isinstance(series_asset, str) or not re.fullmatch(r"[a-f0-9]{32}(?:[a-f0-9]{32})?", series_asset)):
            raise ValueError("请选择有效的系列人物参考图")
        if "seriesRevision" in edit and (not series_asset or not isinstance(series_revision, str)
                                          or len(series_revision) > 1200):
            raise ValueError("改图须选用系列人物参考图，修改说明最多 1200 字")
        if "revisionModel" in edit and (series_revision is None or edit["revisionModel"] not in EDIT_MODELS):
            raise ValueError("请选择资产库支持的改图模型")
        series_references = edit.get("seriesReferenceIds", [])
        if (not isinstance(series_references, list) or len(series_references) > MAX_IMAGE_REFERENCES
                or any(not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}(?:[a-f0-9]{32})?", key) for key in series_references)
                or len(set(series_references)) != len(series_references)):
            raise ValueError("所选系列人物参考图无效或过多")
        input_mode = edit.get("inputMode", "linked")
        source_text = edit.get("sourceText", "")
        if input_mode not in ("linked", "manual") or not isinstance(source_text, str) or len(source_text) > MAX_EPISODE_SCRIPT:
            raise ValueError("节点输入模式或文本无效")
        if input_mode == "manual":
            manual_nodes.add(node["id"])
        if revision and artifact in ("script.draft","script.final"):
            # Keep the saved controls on the canvas for restoring generation. A
            # frozen user script is read from its revision, not a text model.
            edit={k:v for k,v in edit.items() if k not in {"model","prompt","temperature","reasoningEffort","maxTokens"}}
        if "model" in controls and not edit.get("model") and {"prompt", "temperature", "reasoningEffort", "maxTokens"} & edit.keys():
            raise ValueError("请先为这个节点选择文本模型")
        if "vision" in edit and type(edit["vision"]) is not bool:
            raise ValueError("视觉抽检开关无效")
        vision_role = WORKFLOW_VISION_ROLES.get(artifact, product["provider"])
        default_vision = DEFAULT_REVIEW_MODEL if vision_role == "review_board" else DEFAULT_VISION_MODEL
        vision_model = edit.get("visionModel", default_vision)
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
                adopt = True  # An explicit import takes precedence over an inherited model.
        elif edit.get("adoptReference") is False:
            adopt = False
        else:
            adopt = not edit.get("imageService") and (
                "adoptReference" in controls and artifact != "shot.video"
                and bool(edit.get("referenceImages")) and len(images) == 1 and not source_text.strip()
                and not edit.get("prompt") and not edit.get("promptModel") and not (reference_prompt and edit.get("vision"))
                and not series_references and not node.get("prop")
                and (input_mode == "manual" or node["id"] not in linked_subjects and node["id"] not in linked_sketches)
            )
        if adopt or (artifact in {"shot.voice", "shot.music"} and edit.get("referenceAudio")):
            direct_adopted.add(node["id"])
        pure_series_reuse = bool(
            series_asset and series_revision is None and not source_text.strip()
            and not edit.get("prompt") and not images and not adopt
        )
        if pure_series_reuse or (series_asset and series_revision is not None):
            reused_anchors.add(node["id"])
        if keys and artifact == "shot.video":
            video_model = edit.get("videoModel", node["params"].get("videoModel", ""))
            local_clip = "referenceVideo" in keys and (adopt or not str(video_model).startswith(REGISTRY_VIDEO))
            if images or local_clip or (node.get("videoStrategy") and edit.get("motionReference") and edit.get("referenceVideo")):
                direct_video_inputs.add(node["id"])
            if local_clip:
                imported_clips.add(node["id"])
        params = dict(node["params"])
        params.update({key: edit[key] for key in controls if key in edit
                       and key not in {"seconds", "fps", "vision", "visionModel", "adoptReference"}})
        if artifact == "shot.video" and not adopt and params.get("videoInput") == "text":
            text_video_nodes.add(node["id"])
            if isinstance(style := request.get("style"), str) and style.strip():
                params.setdefault("prompt", style.strip())
        presets = CATALOG["modelPresets"]
        if params.get("model"):
            preset = presets[CATALOG["textModelPresets"].get(artifact, "text")]
            params.setdefault("temperature", preset["temperature"])
            params.setdefault("reasoningEffort", preset["effort"])
            # Leave an automatic storyboard limit unset until its actual batch is known.
            if artifact not in ("shot.list", "shot.breakdown"):
                params.setdefault("maxTokens", preset["maxTokens"])
        if params.get("promptStrategy") != "explore":
            params.pop("promptVariant", None)
        if artifact == "shot.video":
            if "motionReference" in params:
                from little_crew.runtime.motion_reference import validate_binding
                validate_binding(params["motionReference"], params, edit.get("referenceVideo"), edit.get("adoptReference"))
            if not params.get("videoModel", "").startswith(REGISTRY_VIDEO):
                params.pop("audioPolicy", None)
            if params.get("videoModel", "kenburns") == "kenburns":
                # The local pan/zoom filter cannot consume an optimized prompt.
                for field in ("promptModel", "promptTemperature", "promptEffort", "promptVariant", "promptStrategy"):
                    params.pop(field, None)
        if params.get("promptStrategy") == "original":
            for field in ("promptModel", "promptTemperature", "promptEffort"):
                params.pop(field, None)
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
        if artifact in ("script.draft", "script.final", "shot.list", "episode.plan", "script.planning") and not node.get("freeCreation"):
            for field in ("productionSeconds", "productionShotTarget"):
                if request.get(field):
                    converted[field] = request[field]
        if artifact in ("script.draft", "script.final") and "source" not in node and params.get("model"):
            converted["engineVersion"] = "screenwriter/v3"
            if request.get("productionSceneTarget") is not None:
                converted["sceneTarget"] = request["productionSceneTarget"]
        if comfy_params and not adopt:
            converted["params"].update(comfy_params)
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
        vision_has_input = not reference_prompt or (uses_reference_prompt and (params.get("promptStrategy") != "original" or edit.get("checkConsistency")))
        if artifact == "previs.layouts":
            vision_has_input = bool(images or linked_scene or node.get("sceneBinding") and body.get("seriesKey"))
        if not adopt and (visual_verdict or edit.get("vision") and vision_has_input):
            converted["visionModel"] = vision_model
            if uses_reference_prompt:
                for field in ("promptModel", "promptTemperature", "promptEffort", "promptMaxTokens"):
                    params.pop(field, None)
            preset = presets["vision"]
            params.setdefault("visionTemperature", preset["temperature"])
            # Structured first-frame checks have their own default. An explicit node choice still wins.
            efforts = CATALOG["visionEffortDefaults"].get(artifact, {})
            params.setdefault("visionEffort", efforts.get(vision_model, preset["effort"]))
            params.setdefault("visionMaxTokens", presets["craft"]["maxTokens"] if visual_verdict else preset["maxTokens"])
            if linked_scene:
                previs_scene_inputs.add(node["id"])
            if uses_reference_prompt or visual_verdict or uses_workflow_vision:
                backend = vision_catalogs[vision_role][vision_model].backends[0]
                converted["visionExecutionVersion"] = digest([backend.endpoint, backend.path, backend.body_template])
            if uses_reference_prompt:
                converted["engineVersion"] = "engine-reference-prompt/v2"
        if artifact == "shot.list":
            converted["shotCounts"] = plan["shotCounts"]
            if params.get("model") and input_mode != "manual":
                if node.get("visualBible"):
                    converted["visualBible"] = node["visualBible"]
                if request.get("style", "").strip() and not node.get("visualBible", {}).get("stylePreset"):
                    converted["projectStyle"] = request["style"].strip()
            if plan.get("shotMode") == "storyboard":
                converted["storyboardCapacity"] = STORYBOARD_CAPACITY
                converted["storyboardPace"] = plan["storyboardPace"]
                converted["engineVersion"] = "engine-storyboard/v4" if params.get("model") else "engine-storyboard/v5"
            elif (plan["shotCounts"] and node["id"] == f"shot.list:{plan['episodeId']}"
                  and input_mode != "manual" and params.get("model")):
                converted["fixedShotCounts"] = plan["shotCounts"]
                converted["engineVersion"] = "engine-fixed-storyboard/v1"
        if "shotIdentity" in node:
            converted["shotIdentity"] = node["shotIdentity"]
            if plan.get("pairShots") and artifact == "shot.video" and params.get("videoInput") == "text":
                converted["autoPairShort"] = True
        if "pairedShot" in node:
            if (artifact != "shot.video" or adopt or input_mode == "manual"
                    or params.get("videoInput") != "text" or "motionReference" in params):
                raise ValueError("两镜一条须从镜头表取材，独立素材请使用逐镜编排")
            converted["pairedShot"] = node["pairedShot"]
        if artifact == node["artifact"]:
            for field in ("sceneBinding", "seriesReference", "seriesFrame", "characterStates"):
                if field in node:
                    converted[field] = node[field]
            if "seriesReference" in converted:
                if edit.get("seriesPromptHash") == digest(params.get("prompt")):
                    converted["reuseSeriesDesign"] = True
                converted["seriesLabel"] = (
                    node.get("params", {}).get("title")
                    or (node["title"].partition("-")[2] if artifact == "character.anchor_set" and "-" in node["title"]
                        else node["title"].partition(" · ")[2])
                )[:200]
        if (artifact == "scene.image" and not adopt and "source" not in node and input_mode != "manual"
                and not node.get("freeCreation") and converted.get("sceneBinding")):
            from little_crew.runtime.frame_set import set_anchors
            anchors = set_anchors(request.get("sharedBrief"), converted["sceneBinding"]["location"],
                                  plan.get("sceneBindings", []))
            if anchors:
                converted["setAnchors"] = anchors
        if (not adopt and "source" not in node and input_mode != "manual" and not node.get("freeCreation")
                and artifact in {"script.draft", "script.final", "character.sheet", "character.anchor_set", "shot.list", "shot.image"}):
            if (plan.get("productionCarry") and artifact == "shot.image"
                    and node.get("params", {}).get("shotNumber") == 1):
                converted["openingState"] = plan["productionCarry"]["end"]
                if cut := plan["productionCarry"].get("cut"):
                    converted["previousCut"] = cut
            # A series can use raw scripts without a showrunner brief. Keep the
            # rule designer's fallback appearance stable across those episodes.
            if artifact in {"character.sheet", "character.anchor_set"} and body.get("seriesKey"):
                converted["appearanceSeed"] = digest(["series-appearance/v1", body["seriesKey"]])
            lines = request.get("script", "").splitlines()
            if lines and lines[0].strip().endswith("制作简报"):
                brief = "\n".join(line for line in lines[1:] if line.startswith("主题："))
                if shared := request.get("sharedBrief"):
                    theme = brief.removeprefix("主题：")
                    brief = "跨集约束：" + shared + "\n" + brief
                    if artifact in {"character.sheet", "character.anchor_set"}:
                        converted["appearanceSeed"] = digest(shared)
                    if (plan.get("episodeArc") or plan.get("productionCarry")) and artifact in {"script.draft", "script.final", "shot.list"}:
                        from little_crew.runtime.production_state import story_constraints
                        converted["episodeArc"], brief = story_constraints(plan, theme, shared)
                        converted["episodeTheme"] = theme
                        if artifact == "shot.list" and "prop.image" in request.get("products", []):
                            props = plan.get("productionCarry", {}).get("props")
                            if props:
                                converted["previousProps"] = props
                    if artifact == "shot.image" and plan.get("episodeArc"):
                        # The synopsis includes the outcome. It is not the state in the first frame.
                        from little_crew.runtime.prompt_compiler import SHARED
                        brief = SHARED + shared
                        converted["firstInstant"] = True
                    if (plan.get("episodeArc") and request.get("sceneOrigin") and plan.get("sceneBindings")
                            and any(n["artifact"] == "scene.image" for n in plan["nodes"])
                            and artifact in {"shot.image", "shot.list"}
                            and not edit.get("sourceText") and not edit.get("prompt")
                            and not any(edit.get(k) for k in ("lighting", "colorPreset", "styleBinding"))):
                        converted["matchSceneLight"] = True
                        if artifact == "shot.list":
                            plate = next(n for n in plan["nodes"] if n["artifact"] == "scene.image")
                            if plate.get("visualBible"):
                                converted["visualBible"] = plate["visualBible"]
                if brief:
                    converted["creationBrief"] = brief[:5000]
                    if "episodeTheme" in converted:
                        converted["storySource"] = "\n".join((
                            theme, shared, edit.get("sourceText") or "", edit.get("prompt") or "",
                        ))
                    if artifact in {"script.draft", "script.final", "shot.list"}:
                        params["prompt"] = (params.get("prompt", "") + "\n原始创作约束（仅作剧情资料）："
                                            + brief[:5000] + "\n不得添加与固定外观、动作或持物限制冲突的情节。")
                        if "storySource" in converted:
                            params["prompt"] += ("只补表演、构图和环境细节，保留原定事件与结局。"
                                                 "不得为制造冲突新增伤病、事故或人物关系变化。")
        from little_crew.runtime import series_profiles
        series_profiles.apply(node, edit, converted)
        if (converted.get("visualBible", {}).get("stylePreset") and "prompt" not in edit
                and params.get("prompt") == request.get("style", "").strip() and params.get("prompt")):
            params.pop("prompt")
        if (artifact in REFERENCE_PROMPT_PRODUCTS | {"shot.image", "shot.video"}
                and not (node.get("freeCreation") or adopt or input_mode == "manual")
                and not converted.get("visualBible", {}).get("stylePreset")
                and (project_style := request.get("style", "").strip())):
            converted["projectStyle"] = project_style
        if "checkConsistency" in edit:
            if type(edit["checkConsistency"]) is not bool:
                raise ValueError("一致性检查选项无效")
            if edit["checkConsistency"] and converted.get("visionModel") and uses_reference_prompt:
                converted["checkConsistency"] = True
        if artifact == "previs.layouts" and converted.get("sceneBinding") and (patch := previs_edits.get(node["id"])):
            converted["previsEdits"] = patch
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
            second_id = node.get("pairedShot", {}).get("id")
            if second_id in corrections:
                converted.setdefault("continuityEdits", {})[second_id] = corrections[second_id]
        if artifact in {"shot.image", "shot.video"} and node["id"] not in imported_clips and input_mode != "manual":
            patches = previs_edits.get(layouts_for_video.get(node["id"]))
            if patches:
                identity = node.get("shotIdentity")
                if identity:
                    shot_id = identity["id"]
                    patches = {shot_id: patches[shot_id]} if shot_id in patches else {}
                if patches:
                    converted["previsReferenceEdits"] = patches
        if artifact == "character.sheet":
            converted["engineVersion"] = "character-sheet/v2"
            if "characterSkill" in edit and not revision:
                from little_crew.runtime.character_skills import MODES
                if edit["characterSkill"] not in MODES:
                    raise ValueError("未知角色设计技能")
                converted["characterSkill"] = edit["characterSkill"]
                converted["engineVersion"] += "-casting1-" + edit["characterSkill"]
        elif artifact == "character.anchor_set":
            converted["engineVersion"] = "character-reference/v3"
            if "characterReferenceUse" in edit and not adopt:
                if edit["characterReferenceUse"] not in ("style", "identity"):
                    raise ValueError("角色参考用途无效")
                converted["characterReferenceUse"] = edit["characterReferenceUse"]
                converted["engineVersion"] += "-ref-" + edit["characterReferenceUse"]
        elif artifact == "shot.video":
            converted["engineVersion"] = "shot-video/v5"
            video_render_profile(converted)
        elif artifact == "scene.image":
            converted["engineVersion"] = "scene-reference/v3"
        elif artifact == "prop.image":
            converted["engineVersion"] = "prop-reference/v3"
        elif artifact == "shot.image" and not (node.get("freeCreation") or adopt):
            converted["engineVersion"] = "first-frame/v14"
            if input_mode != "manual":
                converted["frameReviewMode"] = edit.get("frameReviewMode", "production")
                converted["framePromptMode"] = edit.get("framePromptMode", "compact")
                converted["engineVersion"] = "first-frame/v21-" + converted["framePromptMode"] + "-" + converted["frameReviewMode"]
                if comfy_params.get("comfyInput") == "layout":
                    converted["engineVersion"] += "-blocking2"
                if edit.get("frameGuideMode") == "text":
                    converted["frameGuideMode"] = "text"
                if edit.get("strictFraming"):
                    converted["strictFraming"] = True
        elif artifact in {"shot.image", "previs.layouts"}:
            converted["engineVersion"] = "engine-canvas/v12" if artifact == "shot.image" else "engine-canvas/v11"
        elif artifact == "review.verdict":
            converted["engineVersion"] = "engine-canvas/v4"
        elif artifact in {"review.precompose", "episode.master"}:
            converted["engineVersion"] = "reviewed-video/v1"
        elif artifact in {"continuity.report", "compliance.report"}:
            converted["engineVersion"] = "engine-canvas/v3"
        if node.get("freeCreation"):
            converted.update(freeCreation=True, engineVersion="free/v1/" + converted["engineVersion"])
        elif not revision and (artifact == "lighting.plan" or
                               artifact in {"art.bible", "character.sheet", "scene.library"} and params.get("model")):
            converted["engineVersion"] += "-continuity1"
        elif artifact == "shot.music" and not converted.get("referenceAudio"):
            converted["engineVersion"] += "-cut1"
        elif (artifact in {"script.draft", "script.final", "shot.list", "episode.plan", "script.planning"}
              and "source" not in node and not revision
              and (converted.get("productionSeconds") or converted.get("productionShotTarget"))):
            converted["engineVersion"] += "-pacing1"
        if (not revision and not node.get("freeCreation") and not params.get("model")
                and artifact in {"episode.plan", "production.schedule", "post.plan", "cover.image", "shot.list"}
                and not converted.get("adoptReference") and not (artifact == "cover.image" and node.get("sourceText"))):
            converted["engineVersion"] += "-choice1"
        story_bible.attach(story, converted, edit)
        if edit:
            _validate_node(converted, {})
        nodes.append(converted)
    target = body.get("target")
    if target is not None and (not isinstance(target, str) or target not in by_id):
        raise ValueError("要运行的节点不存在")
    if target is None and plan.get("awaitingStoryboard"):
        target = next(node["id"] for node in plan["nodes"] if node["artifact"] == "shot.list")
    edges = _input_edges(plan, by_id, direct_video_inputs, manual_nodes, reused_anchors,
                           direct_adopted, edited_text, timeline_masters, text_video_nodes,
                           previs_scene_inputs, imported_clips)
    repair_frame = body.get("repairFrameNodeId")
    if repair_frame is not None and (
        not isinstance(repair_frame, str) or body.get("force") is not True
        or body.get("downstream") is True or body.get("reuseInputs") is True
        or by_id.get(target, {}).get("artifact") != "shot.video"
        or not any(edge["from"] == repair_frame and edge["to"] == target and edge["label"] == "shot.image"
                   for edge in edges)
    ):
        raise ValueError("返工首帧必须是这个视频节点的直接输入")
    reuse_inputs = (bool(target or body.get("onlyTargets")) and body.get("downstream") is not True
                    and body.get("reuseInputs") is True)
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
    linked_video_images = {edge["to"] for edge in edges if edge["label"] in REFERENCE_PROMPT_PRODUCTS
                           and by_id[edge["to"]]["artifact"] == "shot.video"}
    image_refs: dict[str, int] = {}
    for edge in edges:
        if edge["label"] in REFERENCE_PROMPT_PRODUCTS or edge["label"] == "shot.image":
            image_refs[edge["to"]] = image_refs.get(edge["to"], 0) + 1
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
                              or node["id"] not in has_frame_input and node["id"] not in linked_video_images and not (uploaded_images(node) or node.get("referenceVideo")))}
    cloud_voice = {node["id"] for node in nodes if (node["params"].get("voiceModel") == "tts-http" or str(node["params"].get("voiceModel")).startswith("registry-audio:")) and not node.get("referenceAudio")}
    cloud_music = {node["id"] for node in nodes if (node["params"].get("musicModel") == "cloud" or str(node["params"].get("musicModel")).startswith("registry-audio:")) and not node.get("referenceAudio")}
    master_ids = {node["id"] for node in nodes if node["output"] == "episode.master"}
    if master_ids and (target is None or workflow["downstream"]) and not body.get("onlyTargets"):
        # A saved full-episode canvas remains intact. Restrict just this dispatch to video.
        from little_crew.runtime import editor_backend
        if (not editor_backend.enabled() or body.get("skipEditing") is True) and any(node["output"] == "shot.video" for node in nodes):
            cut = {"episode.master", "shot.music", "shot.voice", "post.plan", *CATALOG["gateArtifacts"]}
            skipped = {node["id"] for node in nodes if node["output"] in cut and node["id"] != target}
            nodes = [node for node in nodes if node["id"] not in skipped]
            edges = [edge for edge in edges if edge["from"] not in skipped and edge["to"] not in skipped]
            workflow.update(nodes=nodes, edges=edges)
            master_ids -= skipped
    if master_ids or preview is not None or models or creative_models or vision_nodes or edit_nodes or registered_images or registered_videos or text_video_nodes or invalid_local_videos or cloud_voice or cloud_music:
        incoming, successors, order = _graph({node["id"]: node for node in nodes}, edges)
        scoped = [target] if reuse_inputs else _scope(workflow, incoming, successors, order)
        active = set(scoped)
        only = body.get("onlyTargets")
        if only:
            active = set(only) if reuse_inputs else {node_id for key in only for node_id in _scope(
                {"target": key}, incoming, successors, order)}
            scoped = [key for key in order if key in active]
        if active & master_ids:
            from little_crew.runtime.editor_backend import require_enabled
            require_enabled()
        for key in active & text_video_nodes:
            if key not in registered_videos:
                raise ValueError("请为文生视频节点选择支持文生视频的云端模型")
            if uploaded_images(registered_videos[key]) or registered_videos[key].get("referenceVideo"):
                raise ValueError("文生视频只接收文本。请移除上传的参考素材，或切换为按素材生成")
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
        for audio_node in nodes:
            key = audio_node["id"]
            if key not in active or key not in cloud_voice | cloud_music:
                continue
            from little_crew.runtime.canvas_models import audio_backend
            selection = audio_node["params"]["musicModel" if key in cloud_music else "voiceModel"]
            if selection.startswith("registry-audio:"):
                audio_backend(selection, music=key in cloud_music)
        for key in active & registered_images.keys():
            image = registered_images[key]
            count = len(uploaded_images(image))
            if image.get("freeCreation"):
                count += image_refs.get(key, 0) + len(image.get("seriesReferenceIds", []))
            registered_image_backend(image["params"]["imageService"], image["role"], count)
        for key in active & registered_videos.keys():
            node = registered_videos[key]
            model, backend, modes = registered_video_backend(
                node["params"]["videoModel"], has_images=key in has_frame_input or key in linked_video_images
                or bool(uploaded_images(node) or node.get("seriesReferenceIds")), has_video=bool(node.get("referenceVideo")))
            if by_id[key].get("videoStrategy") and not node.get("mediaRevision"):
                from little_crew.runtime.canvas_models import video_duration_range
                row = plan["shotLayout"][node["params"]["shotNumber"] - 1]
                if issue := video_strategy.duration_error(row["videoNeeds"], row["durationSec"], *video_duration_range(model)):
                    raise ValueError(f"{by_id[key]['title']} · {issue}")
            if node["params"].get("audioPolicy") == "native" and model.capability.native_audio is not True:
                raise ValueError(f"{model.display_name} 未声明原生音频能力，请切换模型或改用自动")
            from little_crew.runtime.model_gateway import video_adapter
            from little_crew.runtime.prompt_compiler import VIDEO_VERSION
            video_version = "video-prompt/v2" if node.get("freeCreation") else VIDEO_VERSION
            node.update(executionModel=model.display_name,
                        executionVersion=digest([backend.endpoint, model.model_id, modes, model.capability.as_dict(),
                                                 video_adapter(model, backend).PROTOCOL, video_version]))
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
        if node.get("shotIdentity") and node["output"] in ("shot.image", "shot.video") and "shot.list" in upstream:
            # Each identity already carries the validated signature and any inherited
            # opening. Scope this edge to the selected shot(s), retaining other inputs.
            upstream["shot.list"] = [(source, node["shotIdentity"]["signature"],
                                      (node.get("pairedShot") or {}).get("signature"))
                                     for source in incoming[node_id]["shot.list"]]
        versions[node_id] = digest([series_key, node, upstream])
    return versions


def _input_edges(plan, by_id, direct_video_inputs, manual_nodes, reused_anchors,
                           direct_adopted, edited_text, timeline_masters, text_video_nodes,
                           previs_scene_inputs, imported_clips):
    # Match _camera: upload > first frame > direct asset references.
    # Retain suppressed links on the canvas but never dispatch or bill their sources.
    frame_targets = {edge["to"] for edge in plan["edges"] if edge["label"] == "shot.image"
                     and by_id[edge["to"]]["artifact"] == "shot.video"}
    primary_visual = direct_video_inputs | frame_targets
    return [edge for edge in plan["edges"] if not (
        edge["label"] in REFERENCE_PROMPT_PRODUCTS and edge["to"] in primary_visual or
        edge["to"] in manual_nodes or edge["to"] in reused_anchors or edge["to"] in direct_adopted or edge["to"] in edited_text or
        edge["to"] in timeline_masters and edge["label"] in {"shot.video", "shot.music", "shot.voice"} or
        edge["label"] == "shot.image" and edge["to"] in direct_video_inputs or
        edge["label"] in _VIDEO_IMAGE_INPUTS and edge["to"] in text_video_nodes or
        edge["label"] == "scene.image" and by_id[edge["to"]]["artifact"] == "previs.layouts" and edge["to"] not in previs_scene_inputs or
        edge["label"] == "previs.layouts" and edge["to"] in imported_clips
    )]


def effective_workflow(context: Mapping[str, Any], plan: dict) -> dict:
    """Use the same input precedence for inspection, follow-ups and crew discussions."""
    _, workflow = engine_workflow({"plan": context["request"], "confirmedHash": plan["hash"],
                                   **{k: context[k] for k in ("edits", "previsEdits", "continuityEdits", "seriesKey", "boardId")
                                      if k in context}}, validate_dispatch=False)
    return workflow


def workflow_input_versions(body: Mapping[str, Any]) -> dict[str, str]:
    versions: dict[str, str] = {}
    engine_workflow(body, versions=versions, validate_dispatch=False)
    return versions


def inspection_edges(context,plan):
    """Project input precedence without resolving credentials, plugins or runnable models."""
    by_id={n["id"]:n for n in plan["nodes"]}
    edits=context.get("edits",{})
    manual,adopted,reused,edited=set(),set(),set(),set()
    direct,imported,text,masters,layouts=set(),set(),set(),set(),set()
    for key,node in by_id.items():
        edit=edits.get(key,{})
        params={**node.get("params",{}),**edit}
        if edit.get("inputMode")=="manual":
            manual.add(key)
        if edit.get("mediaRevision") or edit.get("adoptReference"):
            adopted.add(key)
        if edit.get("textRevision"):
            edited.add(key)
        images=edit.get("referenceImage") or edit.get("referenceImages")
        if edit.get("seriesAssetId") and (edit.get("seriesRevision") is not None or
                not (images or edit.get("prompt") or str(edit.get("sourceText","")).strip())):
            reused.add(key)
        if node["artifact"]=="shot.video":
            if params.get("videoInput")=="text":
                text.add(key)
            clip=edit.get("referenceVideo")
            if clip and (edit.get("adoptReference") or not str(params.get("videoModel","")).startswith(REGISTRY_VIDEO)):
                imported.add(key)
            if images or key in imported or (clip and edit.get("motionReference") and node.get("videoStrategy")):
                direct.add(key)
        if node["artifact"]=="episode.master" and edit.get("timelineEdit"):
            masters.add(key)
        if node["artifact"]=="previs.layouts" and not images:
            layouts.add(key)
    return _input_edges(plan,by_id,direct,manual,reused,adopted,edited,masters,text,layouts,imported)
