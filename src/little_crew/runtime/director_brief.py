"""Turn conversational production briefs into an episode request."""

from __future__ import annotations

from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.role_overrides import model_choices


REFERENCE_PRODUCTS = ("character.anchor_set", "scene.image", "prop.image")


def production_plan(brief: dict, episode: str, *, editing_backend=None) -> tuple[dict, dict, dict, str, str]:
    kind, seconds = brief["format"], brief["seconds"]
    theme = brief["theme"] or ("反食品浪费，从按需取餐开始" if kind.startswith("公益") else "")
    style = brief["style"] or ("写实纪实，克制表达" if kind.startswith("公益") else "")
    title = f"{kind} · {theme}"[:80]
    audience = brief["audience"] or "大众"
    script = "\n".join((
        f"{kind}制作简报",
        f"主题：{theme}",
        f"受众：{audience}。成片目标：约 {seconds} 秒。",
        f"风格：{style}。" if style else "画风由编剧和美术按主题提议。",
        ("仅拍本集主题，承接上集的结果，在下一集事件之前停下。无需片尾口号。" if brief.get("episodeArc") else
         "请编剧创作可拍摄的剧本。开头呈现一个具体情境，中段用可见行动推动变化，结尾落到清晰的行动号召或核心信息。给字幕和片尾留时间。"),
    ))
    products = ["script.draft", "script.planning", "script.final", "character.sheet", "character.anchor_set",
                "scene.library", "scene.image", "prop.image", "shot.list", "previs.layouts", "shot.image"]
    # ComfyUI's professional adapter consumes shot layouts and existing references.
    # Never enqueue separate reference generators on an unrelated default service.
    if brief.get("frameDefaults", {}).get("comfyInput") == "layout":
        products = [p for p in products if p not in REFERENCE_PRODUCTS]
    from little_crew.agent import blender_plugin
    if brief.get("skipPrevis") or not blender_plugin.enabled():
        products.remove("previs.layouts")
    if not brief["preproduction"]:
        from little_crew.runtime import editor_backend
        products.append("shot.video")
        if editor_backend.enabled(editing_backend):
            products += ["shot.voice", "episode.master", "review.precompose", "review.verdict", "compliance.report"]
        if brief.get("videoInput") == "text":
            products.remove("shot.image")
    request = {"episodeId": episode, "script": script, "shotMode": "storyboard", "scriptMode": "revise",
               "style": style, "pace": "steady", "voice": "shot.voice" in products,
               "products": products, "productionSeconds": seconds}
    for field in ("videoInput", "videoModel", "frameDefaults", "sceneContinuity", "sceneOrigin", "sceneVersions", "sharedBrief", "episodeArc"):
        if field in brief:
            request[field] = brief[field]
    for key, field in (("shotTarget", "productionShotTarget"), ("sceneTarget", "productionSceneTarget")):
        if key in brief:
            request[field] = brief[key]
    plan = build_engine_plan(request)
    models = [model["id"] for model in model_choices() if model["configured"]]
    model = next((key for key in ("deepseek-flash", "mimo-v2.6-flash") if key in models), models[0] if models else None)
    edits = {node["id"]: {"model": model} for node in plan["nodes"]
             if model and node["artifact"] in {"script.draft", "script.final", "shot.list"}}
    from little_crew.runtime.engine_canvas import frame_edits
    edits.update(frame_edits(request, plan))
    scope = "分镜、白模与首帧" if brief["preproduction"] else "分镜、白模、生成与合成，交付前保留独立审核"
    if not brief["preproduction"] and "episode.master" not in products:
        scope = "分镜、白模与镜头视频。" + ("本项目不剪辑" if editing_backend == "none" else "剪辑插件未启用") + "，本次到镜头视频结束"
    direction = f"主题暂拟「{theme}」" if not brief["theme"] else f"主题为「{theme}」"
    if "previs.layouts" not in products:
        scope = scope.replace("、白模", "")
    summary = f"按约 {seconds} 秒的{kind}安排。{direction}。编剧先出稿，独立审读后再定稿，再推进{scope}。"
    if not model:
        summary += " 正式创作前需要为编剧和分镜师选用已配置的文本模型。"
    return request, plan, edits, title, summary
