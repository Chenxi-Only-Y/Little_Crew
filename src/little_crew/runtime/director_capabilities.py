"""Public production capabilities. Discovery never starts programs or calls a model."""
from __future__ import annotations

import ipaddress
import re
from urllib.parse import urlsplit

from little_crew.models import http_image
from little_crew.runtime import canvas_models


def local_endpoint(address):
    try:
        url = urlsplit(address)
        if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
                or url.query or url.fragment or url.port == 0):
            return False
        return url.hostname == "localhost" or ipaddress.ip_address(url.hostname).is_loopback
    except (TypeError, ValueError):
        return False


_NO_CLOUD = re.compile(
    r"(?:不要|不许|不能|不得|禁止|不允许|拒绝|别|不)(?:再)?"
    r"(?:联网|上网|(?:调用|使用|用|走|上|转到?|转至|发到?|发往|上传到?|发送到?|切换到?)"
    r"云(?:端|模型|服务|上|(?=$|[，,。.!！?？])))"
)


def offline_reply(message):
    """A restriction on sending the message itself is stronger than a local media preference."""
    text = re.sub(r"\s+", "", message).lower()
    if not _NO_CLOUD.search(text) and not re.search(
            r"(?:全程|完全|必须|仅限)(?:在)?(?:离线|本机|本地)|^localonly", text):
        return None
    return {"kind": "clarification", "risk": "low",
            "reply": "这条消息未发送到云端。小导当前使用云端对话模型，无法全程离线处理。"
                     "可以直接在画布选择本机服务，或说明是否允许云端对话、仅在本机制作。"}


def channel_for(intent, message):
    """User restrictions take precedence over a planner's suggestion. Never parse the script/prompt."""
    channel = intent.get("channel", "auto")
    if channel not in {"auto", "cloud", "local", "comfyui"}:
        raise ValueError("请选择本地、云端或自动。")
    # These are channel restrictions only. Creative intent and target selection stay with the planner.
    text = re.sub(r"\s+", "", message.lower())
    text = re.sub(r"(?:不(?:要|能)?|别|禁止|跳过|禁)(?:使用|用|走)?(?:comfyui|本[地机])", "", text)
    if channel == "comfyui" or re.search(r"(?:用|走|通过|在|指定|只要)comfyui|^comfyui", text):
        return "comfyui"
    if _NO_CLOUD.search(text) or re.search(
                 r"(?:只|仅|限|用|走|必须|全程|纯|在)(?:使用|用|走|在)?本[地机]|"
                 r"本[地机](?:生成|生图|出图|运行|跑)|^本[地机]|localonly|全程离线", text):
        return "local"
    return channel


def model_id(options, name):
    """Prefer a full ID. Never pick the first of several matching titles or short IDs."""
    if not name or any(row["id"] == name for row in options):
        return name
    key = name.strip().casefold()
    if not key or ":" in key:
        return name
    matches = {row["id"] for row in options
               if key in (row["id"].rsplit(":", 1)[-1].casefold(), str(row.get("title", "")).strip().casefold())}
    if len(matches) > 1:
        return None
    return next(iter(matches), name)


_REFERENCE_ROLES = {
    "character.anchor_set": "character_designer",
    "scene.image": "scene_designer",
    "prop.image": "prop_designer",
}


def frame_route(prior, explicit, products, *, review=None, series=False, workflow=None, channel="auto"):
    """Plan only. Explicit and inherited pins outrank automatic registry choices."""
    settings = {**prior, **explicit}
    if "imageService" in explicit:
        settings.pop("comfyInput", None)
    if review is False:
        settings.pop("visionModel", None)
    issues = []
    if review or settings.get("visionModel"):
        pinned = settings.get("visionModel")
        vision = next((row for row in canvas_models.canvas_vision_choices()["verdict"]
                       if row["configured"] and (row["id"] == pinned if pinned else not row.get("local"))), None)
        if vision:
            settings["visionModel"] = vision["id"]
        else:
            issues.append("请在运行前配置可用的首帧抽检模型。")
    elif series:
        issues.append("未启用首帧抽检。可逐步制作，整季连续制作需要先选择抽检模型。")
    if workflow:
        settings.update(imageService=workflow["id"], comfyInput="layout")
    if settings.get("comfyInput") == "layout":
        return settings, issues
    references = set(products).intersection(_REFERENCE_ROLES)
    roles = {"first_frame_designer", *(_REFERENCE_ROLES[key] for key in references)}
    images = canvas_models.image_model_choices()
    selected = settings.get("imageService")
    if channel == "cloud" and selected and any(row["id"] == selected and row.get("local") for row in images):
        raise ValueError("已选出图服务是本机服务，请指定云端出图模型。")
    # Registry order breaks ties. Capacity is a lower bound until actual shots are known.
    suitable = next((row for row in images
                     if row["configured"] and (not selected or row["id"] == selected)
                     and (bool(row.get("local")) == (channel == "local") or (channel == "auto" and bool(selected)))
                     and roles.issubset(row.get("roles", ()))
                     and row.get("maxReferences", int(bool(row.get("sceneReferenceEdits")))) >= len(references)), None)
    if suitable:
        settings["imageService"] = suitable["id"]
    else:
        reason = "已选出图模型不满足要求，保留原选择。" if selected else "没有匹配的云端出图模型。"
        capacity = f"并支持至少 {len(references)} 张参考图" if references else ""
        issues.append(reason + f"请在运行前选择已配置、可供相关职业使用{capacity}的模型。")
    return settings, issues


def frame_choices(settings, workflow=None):
    rows = []
    if settings.get("imageService"):
        local = settings.get("comfyInput") == "layout"
        rows.append({"label": "本机分镜构图" if local else "参考图与首帧",
                     "after": workflow["title"] if workflow else settings["imageService"]})
    if settings.get("visionModel"):
        rows.append({"label": "首帧抽检", "after": settings["visionModel"]})
    return rows


def image_options(role):
    options = [{"id": row["id"], "title": row["title"], "channel": "local" if row.get("local") else "cloud",
                "textToImage": True, "references": bool(row.get("sceneReferenceEdits"))}
               for row in canvas_models.image_model_choices() if row["configured"] and role in row["roles"]]
    for row in http_image.image_service_choices():
        try:
            backend = http_image.select_image_backend(row["id"])
        except ValueError:
            continue
        if local_endpoint(backend.endpoint):
            options.append({"id": row["id"], "title": row["title"][:96], "channel": "local",
                            "textToImage": True, "references": bool(canvas_models.image_reference_limit(backend))})
    return options


def video_options():
    return [{key: row[key] for key in ("id", "title", "videoModes", "minDurationS", "maxDurationS")}
            for row in canvas_models.registered_video_choices() if row["configured"]]


def summary():
    from little_crew.agent import blender_plugin
    from little_crew.runtime import jianying_plugin, openfilm_plugin
    from little_crew.runtime import comfy_plugin
    from little_crew.runtime.video_operator import _h3_url

    images = image_options("first_frame_designer")
    return {"comfyWorkflows": [{"id": item["id"], "name": item["title"], "inputs": ["text", "image"], "output": "image",
                                **{key: item[key] for key in ("inputModes", "maxImages", "layoutReferences",
                                                            "experimental", "width", "height", "layoutTrial") if key in item}}
                               for item in comfy_plugin.choices()[:16]],
            "plugins": {"blender": blender_plugin.enabled(), "openfilm": openfilm_plugin.editor_enabled(),
                        "jianying": jianying_plugin.enabled(),
                        "comfyui": comfy_plugin.enabled()},
            "cloudVideoModes": sorted({mode for row in video_options() for mode in row["videoModes"]}),
            "localTextSupported": False,
            "cloudImageConfigured": any(row["channel"] == "cloud" for row in images),
            "localImageConfigured": comfy_plugin.enabled() or any(row["channel"] == "local" for row in images),
            "localVideoModes": ["video.i2v"] if local_endpoint(_h3_url()) else [],
            "localStatus": "probe_on_selection"}


def select_image(harness, role, channel, specified, references):
    options = [row for row in image_options(role) if channel == "auto" or row["channel"] == channel]
    if specified:
        specified = model_id(options, specified)
        if not specified:
            return None
    candidates = [row for row in options if (not specified or row["id"] == specified)
                  and (not references or row["references"])]
    probed = {}
    for row in sorted(candidates, key=lambda item: item["channel"] != "cloud"):
        if row["channel"] == "cloud":
            return row
        if row["id"].startswith("registry-image:"):
            # A registry ID is not a service key. Never probe it as an installed plugin.
            if specified and channel in ("local", "auto"):
                return row
            continue
        key = row["id"].split(":")[1]
        if key not in probed:
            probed[key] = harness.service_ready(key)
        if probed[key]:
            return row
    return None


def local_video(harness):
    from little_crew.runtime.video_operator import _h3_url, duration_limit
    if local_endpoint(_h3_url()) and harness.service_ready("h3"):
        return {"id": "h3", "title": "MiniMax H3 · 本机", "videoModes": ["video.i2v"],
                "minDurationS": 1, "maxDurationS": duration_limit("h3")}
    return None
