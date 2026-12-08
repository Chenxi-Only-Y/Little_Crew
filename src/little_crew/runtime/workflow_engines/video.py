"""Video-domain workflow runners (`camera_operator`)."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from little_crew.agent.shot_direction import apply_opening_holdings, video_prompt
from little_crew.runtime.canvas_models import REGISTRY_VIDEO, local_video_reference_error, registered_video_backend, video_duration_range
from little_crew.runtime.node_workflow_media import camera_payload, media_path, render_reference_clip, sample_video_frames, uploaded_images
from little_crew.runtime.workflow_engines.image import _visual_check

if TYPE_CHECKING:
    from little_crew.runtime.node_workflow_roles import RoleRun


def _review_video(run: RoleRun, result: dict, intent: str) -> dict:
    if not run.vision:
        return result
    root = run.directory(encode=True)
    with TemporaryDirectory(dir=root) as directory:
        frames, issues = sample_video_frames(root, run.ffmpeg, result, Path(directory), "镜头样本", (0.0, 0.25, 0.5, 0.75, 0.9))
        if len(frames) < 2:
            report = {"model": run.node["visionModel"], "verdict": "unverified",
                      "findings": [], "error": "可用的视频样本不足，无法比较时序"}
        else:
            report = _visual_check(run, [(label, Path(path)) for label, path in frames.items()], (
                "按时间标签检查同一镜头的起始、中间和结束附近画面。"
                "核对能从这些样本验证的动作先后、角色或道具状态、空间连续性以及结尾。"
                "样本之间的过程和对白或音效不可验证。"
                f"\n镜头意图：{intent[:5000]}"
            ), what="镜头视频时序抽检")
        if issues:
            report["samplingIssues"] = [issue["problem"] for issue in issues]
            if report["verdict"] == "pass":
                report["verdict"] = "unverified"
    return {**result, "visualReview": report}


def _camera(run: RoleRun) -> dict:
    from little_crew.runtime import node_workflow_roles as _facade

    adopt = bool(run.node.get("adoptReference") and run.node.get("referenceVideo"))
    root = run.directory(encode=not adopt)
    shot_list = run.payload.get("shot.list")
    frame = run.payload.get("workflow.frame") or {}
    shot_number = run.params.get("shotNumber") or frame.get("shotNumber") or 1
    shot_index = 0 if run.payload.get("workflow.localShot") else shot_number - 1
    if shot_list and shot_index >= len(shot_list.shots):
        raise ValueError("镜头表中没有指定序号的镜头")
    canvas_video = run.node.get("engine") == "video"
    planned_shot = shot_list.shots[shot_index].as_dict() if shot_list else None
    frame_shot = frame.get("shot")
    if planned_shot and frame_shot and planned_shot["shotId"] != frame_shot["shotId"]:
        raise ValueError("镜头表选中的镜头与接入的首帧不一致")
    authoritative_plan = canvas_video and planned_shot and not run.payload.get("workflow.localShot")
    shot = planned_shot if authoritative_plan else frame_shot or planned_shot or {}
    if (holding_edits := run.node.get("continuityEdits", {}).get(shot.get("shotId"))) is not None:
        shot = apply_opening_holdings(shot, holding_edits)
    if canvas_video:
        from little_crew.runtime.engine_canvas import video_render_profile

        size, fps = video_render_profile(run.node)
        seconds = shot.get("durationSec") or run.node.get("seconds", 4)
    else:
        size = (640, 360)
        duration = shot.get("durationSec") or 2
        seconds = run.node.get("seconds", duration if run.node.get("shotIdentity") else min(6, duration))
        fps = run.node.get("fps", 24)
    identity = {"shotId": shot["shotId"], "sceneId": shot["sceneId"], "shotNumber": shot_number,
                "transition": shot.get("transition", "cut"), "cutOnAction": shot.get("cutOnAction", False),
                "colorPreset": shot.get("colorPreset", ""),
                "width": size[0], "height": size[1]} if shot else {"shotNumber": shot_number}
    backend = run.params.get("videoModel", "kenburns")
    cloud = backend.startswith(REGISTRY_VIDEO) and not adopt
    reference = run.node.get("referenceVideo")
    if not cloud and not adopt and (error := local_video_reference_error(len(uploaded_images(run.node)), bool(reference))):
        raise ValueError(error)
    if reference and (adopt or not cloud):
        source = media_path(root, reference)
        if adopt and not run.ffmpeg:
            run.providers.append("camera_operator/import")
            return {"video": "/v1/workflow-media/" + source.name, "seconds": seconds, "fps": fps, **identity}
        run.providers.append("camera_operator/ffmpeg-reference")
        video = render_reference_clip(root, run.ffmpeg, source, seconds, fps, size=size)
        result = {"video": video, "seconds": seconds, "fps": fps, **identity}
        return result if adopt else _review_video(run, result, run.node.get("sourceText") or shot.get("description") or "")
    images = run.reference_images()
    if not images and (linked_image := run.payload.get("shot.image")) is not None:
        images = [linked_image]
    image = next(iter(images), None)
    if image is None and not cloud:
        image = run.image("生成镜头起始画面")
    previs = None
    focus_x = 0.5
    if "previs.layouts" in run.payload:
        shot_id = shot.get("shotId") or (run.node.get("shotIdentity") or {}).get("id")
        layouts = run.payload["previs.layouts"]
        layout = next((row for row in layouts if row["shotId"] == shot_id), None)
        if layout is None and len(layouts) == 1 and layouts[0].get("standalone"):
            layout = layouts[0]
        if layout is None:
            raise ValueError("白模中没有此镜头的布局，请核对镜头表与白模节点")
        shot_id = layout["shotId"]
        if patch := run.node.get("previsReferenceEdits", {}).get(shot_id):
            from little_crew.runtime.workflow_previs import edit_layout

            layout = edit_layout(layout, patch)
        centers = [point["u"] for point in layout.get("projected", []) if point.get("inFrameX")]
        if centers:
            focus_x = (min(centers) + max(centers)) / 2
        movement = layout["shot"]["camera_movement"]
        previs = {"shotId": shot_id, "movement": movement}
    motion = str(run.params.get("motion") or "") if not canvas_video else ""
    movement = ({"static": "static", "zoom": "push_in"}[motion] if motion
                else previs["movement"] if previs else shot.get("cameraMovement", ""))
    if canvas_video or previs and not motion:
        # 2026-12-05 两集成片实测：`render()` 默认在片段头尾各加 0.12s 淡入/淡出，
        # 而画布片段会按 cut 直接首尾拼接 —— 于是每个接缝处出现**单帧纯黑**
        # （E02 成片终审因此被 blocker 判 reject）。画布片段不叠加边缘淡变，
        # 转场交给合成层（assemble_clips 的 fade/xfade）决定。
        render_clip = partial(_facade.render, camera_motion=movement, focus_x=focus_x, fade=0.0)
    else:
        render_clip = partial(_facade.render, zoom_max=1.0 if movement == "static" else 1.12)
    prompt_shot = {**shot}
    if movement:
        prompt_shot["cameraMovement"] = movement
    bible = run.node.get("visualBible") if isinstance(run.node.get("visualBible"), dict) else {}
    for key in ("stylePreset", "lighting", "colorPreset"):
        if not prompt_shot.get(key):
            prompt_shot[key] = run.params.get(key) or bible.get(key, "")
    original = "\n".join(dict.fromkeys(part for part in (
        shot.get("description"), run.node.get("sourceText"), run.params.get("prompt"),
    ) if part))
    if cloud:
        from math import ceil

        from little_crew.config import env_value
        from little_crew.models.concurrency import backend_slot
        from little_crew.models.providers_builtin import api_88_origin
        from little_crew.runtime.video_88api import render_video, validate_inputs

        model, connection, modes = registered_video_backend(backend)
        duration_lo, duration_hi = video_duration_range(model)
        if seconds < duration_lo - 1e-6 or seconds > duration_hi + 1e-6:
            raise ValueError(
                f"{model.display_name} 单段时长范围 {duration_lo:g}–{duration_hi:g}s"
                f"（模型自身范围），当前镜头 {seconds:g}s；请调整镜头时长或拆分。")
        validate_inputs(model.display_name, modes, has_images=bool(images), has_video=bool(reference))
        if not images and not reference and not original.strip():
            raise ValueError("请填写镜头描述，或接入首帧、分镜表")
        prompt = run.creative_prompt(video_prompt(original, prompt_shot, seconds=max(4, ceil(seconds)), native_audio=True))
        with backend_slot(connection, model.model_id):
            video = render_video(root, run.ffmpeg, origin=api_88_origin(connection.endpoint),
                                 key=env_value(connection.api_key_env), model=model.model_id, prompt=prompt,
                                 seconds=seconds, size=size, fps=fps, images=tuple(images),
                                 video=media_path(root, reference) if reference else None,
                                 node_id=f"{run.node['episodeId']}:{run.node['id']}")
        run.providers.append("camera_operator/88api-video")
        result = {"video": video, "seconds": seconds, "fps": fps, "videoPrompt": prompt, **identity,
                  **({"previsReference": previs} if previs else {})}
        return _review_video(run, result, prompt)
    prompt = run.creative_prompt(video_prompt(original, prompt_shot, seconds=seconds, native_audio=backend == "h3"))
    if backend == "h3":
        render_clip = partial(_facade.render, prompt=prompt, export_h3=canvas_video)
    run.payload, name = camera_payload(root, image, seconds)
    try:
        batch = run.run("shot.video", "shot.video", variant="rules",
                        render_clip=render_clip, backend=backend, ffmpeg=run.ffmpeg, size=size, fps=fps)
        if batch.get("clipCount") != 1:
            issues = batch.get("failed", [])
            raise ValueError((issues[0].get("error") if issues else "") or "摄影片段生成失败，请检查首帧与视频服务")
    except Exception:
        (root / name).unlink(missing_ok=True)
        raise
    result = {"video": f"/v1/workflow-media/{name}", "seconds": batch["clips"][0]["seconds"], "fps": fps,
              "videoPrompt": prompt, **identity, **({"previsReference": previs} if previs and not motion else {})}
    return _review_video(run, result, prompt)
