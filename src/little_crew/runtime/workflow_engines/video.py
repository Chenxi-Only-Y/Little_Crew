"""Video-domain workflow runners (`camera_operator`)."""

from __future__ import annotations

from functools import partial
from pathlib import Path
from subprocess import TimeoutExpired
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from little_crew.runtime.shot_handoff import resolve_opening
from little_crew.runtime import motion_timeline
from little_crew.runtime.canvas_models import REGISTRY_VIDEO, local_video_reference_error, registered_video_backend, video_duration_range
from little_crew.runtime.node_workflow_media import MAX_IMAGE_REFERENCES, camera_payload, media_path, render_reference_clip, sample_video_frames, uploaded_images
from little_crew.runtime.workflow_engines.image import _visual_check
from little_crew.runtime.generation_intent import ShotIntent

if TYPE_CHECKING:
    from little_crew.runtime.node_workflow_roles import RoleRun


_DEFAULT_SAMPLES = (0.0, 0.25, 0.5, 0.75, 0.9)


def _review_plan(compilation, seconds, fps):
    """Sample the mapped action window, never treat its intended outcome as evidence."""
    from little_crew.agent.directing import ACTION_CRAFT
    from little_crew.agent.shot_staging import TRACKING

    parts = ((compilation or {}).get("task") or {}).get("segments") or []
    if len(parts) == 2 and seconds:
        cut = parts[0]["endSec"]
        radius = min(.25, cut / 3, (seconds - cut) / 3)
        return (0., cut / (2 * seconds), (cut - radius) / seconds, (cut + radius) / seconds,
                1 - radius / seconds), f"计划在{cut:g}秒切到第二镜，核对前后两段的动作和人物。正常切镜不算跳变。"
    if len(parts) != 1:
        return _DEFAULT_SAMPLES, ""
    part = parts[0]
    event = part["shot"].get("actionIntent")
    craft = ACTION_CRAFT.get(event)
    note = craft.review if craft else ""
    exchange = event in ("contact", "bind", "evade", "stop")
    check_body = exchange and not compilation.get("skipStagingReview")
    if check_body:
        note += "比较双方肩胯朝向、重心和反应顺序。"
        if part["shot"].get("shotSize") in ("full", "long", "wide"):
            note += "脚部可见时，对照固定地标看落脚、承重和缓冲。"
        note += "遮挡或缺帧处标待核，只报告有画面依据的明显异常。"
    if recovery := compilation.get("recovery"):
        if seconds and fps and seconds * fps >= 8:
            note += "比较交会、分离与下一拍的重心变化。姿态延续仅作观察，遮挡时不推断命中。"
            return _sync_samples(recovery["targetSec"], seconds, fps, recovery=recovery), note
    keys = [b for b in part["taskBeats"] if b.get("keyAction") and b.get("action")]
    # The original five-frame budget also covers a single focus pull or delayed reaction.
    # Ambiguous cues must not silently privilege one performer over another.
    if not keys and not event and not compilation.get("skipStagingReview"):
        for field, question in (
                ("focus", "比较前后景清晰度是否有可见交接。"),
                ("track", "观察跟随主体是否转移。"),
                ("react", "观察触发前后可见的反应变化。")):
            if field == "track" and (compilation.get("motion") or {}).get("move") not in TRACKING:
                continue
            keys = [b for b in part["taskBeats"] if b.get("action") and
                    (b.get("phase") == "react" if field == "react" else b.get(field))]
            if keys:
                if len(keys) == 1:
                    note = question + "抽帧看不清时留作待核，不按表演偏好判错。"
                break
    if len(keys) != 1 or not seconds or not fps or seconds * fps < 8:
        return _DEFAULT_SAMPLES, note
    start, end = keys[0]["startSec"], keys[0]["endSec"]
    if not 0 <= start < end <= seconds or end - start >= seconds * .6:
        return _DEFAULT_SAMPLES, note
    # Keep the opening and ending. Near either boundary use spare samples in the widest gap.
    gap = max(1 / fps, .011)
    mid = (start + end) / 2
    margin = max(gap, min(.15, seconds * .05))
    last = min(seconds - gap, max(.9 * seconds, end + 2 * margin))
    times = [0., last]
    response = end + margin
    if check_body and not part["shot"].get("cutOnAction"):
        # Sample inside the first recovery beat. A fixed 150 ms offset can
        # still be the very start of a step, before the foot takes weight.
        after = next((b for b in part["taskBeats"] if b.get("action") and b["startSec"] >= end), None)
        if after and after.get("phase") in ("react", "settle"):
            response = after["startSec"] + min(.5, (after["endSec"] - after["startSec"]) / 2)
    # The middle of a strike can still be the approach. Compare two phases inside
    # the exchange, then its outcome. Very short windows have only one usable frame.
    if event in ("contact", "bind", "evade") and end - start >= max(.6, 4 * gap):
        # Broad action windows can hide a brief exchange between the two quartiles.
        targets = (mid, start + (end - start) / 4, response)
    elif event in ("contact", "bind", "evade") and end - start >= 2 * gap:
        quarter = (end - start) / 4
        targets = (start + quarter, end - quarter, response)
    else:
        targets = (mid, start - margin, response)
    for t in targets:
        if 0 < t < last and all(abs(t - x) >= gap for x in times):
            times.append(t)
    while len(times) < len(_DEFAULT_SAMPLES):
        times.sort()
        left, right = max(zip(times, times[1:]), key=lambda ab: ab[1] - ab[0])
        times.append((left + right) / 2)
    return tuple(t / seconds for t in sorted(times)), note


def _sync_samples(target: float, seconds: float, fps: int, *, recovery=None) -> tuple[float, ...]:
    """Inspect before, at and after the chosen beat without increasing the frame budget."""
    last = round(seconds * fps) - 1
    if last < 4:
        return _DEFAULT_SAMPLES
    center = min(last, max(0, round(target * fps)))
    delta = max(1, round(.18 * fps))
    frames = {0, last, center}
    if recovery and abs(target - recovery["targetSec"]) <= 1 / fps:
        # The reference mark is intended, not measured. A late exchange and
        # the return of weight need separate samples even when a mark is set.
        for key in ("releaseSec", "responseSec"):
            frames.add(min(last, round(recovery[key] * fps)))
    for frame in (max(0, center - delta), min(last, center + delta)):
        if len(frames) < 5:
            frames.add(frame)
    while len(frames) < 5:
        ordered = sorted(frames)
        left, right = max(zip(ordered, ordered[1:]), key=lambda pair: pair[1] - pair[0])
        frames.add((left + right) // 2)
    return tuple(frame / (fps * seconds) for frame in sorted(frames))


def _receipt_plan(compilation, shot, seconds, fps, sync=None):
    plan = motion_timeline.plan_for(compilation, sync=sync, shot=shot)
    positions, _ = _review_plan(compilation, seconds, fps)
    if sync is not None and sync != (compilation.get("recovery") or {}).get("targetSec"):
        positions = _sync_samples(sync, seconds, fps)
    return dict(plan, positions=list(positions))


def _review_video(run: RoleRun, result: dict, intent: str, references=(), *, compilation=None, sync=None) -> dict:
    from little_crew.runtime import video_inspection

    root = run.directory(encode=True)
    free = run.node.get("freeCreation")
    plan = None if free else compilation
    positions, question = _review_plan(plan, result.get("seconds"), result.get("fps"))
    if sync is not None:
        if sync != ((plan or {}).get("recovery") or {}).get("targetSec"):
            positions = _sync_samples(sync, result["seconds"], result["fps"])
        question += "观察标记落点前后的动作衔接和承重变化。标记仅代表意图，不据此认定接触或判定动作次数。"
    if plan and result.get("video") and "motionPlan" not in result:
        result = {**result, "motionPlan": motion_timeline.plan_for(plan, sync=sync)}
    result, positions = motion_timeline.inspect(root, run.ffmpeg, result, positions, visual=bool(run.vision))
    if run.vision and getattr(run, "review_interval", None):
        from little_crew.runtime.video_repair import sample_positions
        positions = sample_positions(positions, result["seconds"], run.review_interval)
        if "motionAudit" in result:
            result["motionAudit"]["positions"] = list(positions)
    signals = result.get("motionAudit") or {}
    cuts = signals.get("cuts", [])
    if cuts:
        question += "画面变化峰值（秒）" + "、".join(map(str, cuts[:6])) + "，仅供定位，先确认是否切镜。"
    if not run.vision:
        return result
    with TemporaryDirectory(dir=root) as directory:
        try:
            frames, issues = sample_video_frames(root, run.ffmpeg, result, Path(directory), "镜头样本", positions)
        except (OSError, ValueError):
            return {**result, "visualReview": {"model": run.node["visionModel"], "verdict": "unverified",
                    "findings": [], "error": "抽帧失败，请检查视频或解码器"}}
        if len(frames) < 2:
            report = {"model": run.node["visionModel"], "verdict": "unverified",
                      "findings": [], "error": "可用的视频样本不足，无法比较时序"}
        else:
            samples = [(label, Path(path)) for label, path in frames.items()]
            samples.extend((f"制作参考图 {i}", Path(path)) for i, path in enumerate(dict.fromkeys(references), 1))
            from little_crew.agent.directing import guide
            note = ("" if free else guide("review_board", "review-visible-action")) + question
            if signals.get("dialogue"):
                note += "对白区间留意发言人嘴部和听者反应，只记录可见变化，不能据此断定口型同步。"
            report = _visual_check(run, samples, (
                f"{note}{video_inspection.GUIDE}"
                "制作参考图不是视频帧。如有参考图，逐帧对照人物五官、服饰、空间、道具与画风；"
                "明确要求的变化除外。指出偏移时间和参考图号，无法验证的内容不要猜测。"
                "按时间标签检查各镜头的起始、中间和结束附近画面。"
                "核对能从这些样本验证的动作先后、角色或道具状态、空间连续性以及结尾。"
                "比较采样帧之间的异常形变、亮度突变与剧情偏差。不能凭稀疏样本断言逐帧无闪烁。样本之间的过程和对白或音效不可验证。"
                f"\n镜头意图：{intent[:5000]}"
            ), what="镜头视频时序抽检", contract=video_inspection.contract(result, len(frames)))
            report = video_inspection.classify(report, list(frames), motion_timeline.boundaries(result))
        report.setdefault("samples", list(frames))
        if issues:
            report["samplingIssues"] = [issue["problem"] for issue in issues]
            if report["verdict"] == "pass":
                report["verdict"] = "unverified"
    return {**result, "visualReview": report}


def prepare_shot(node: dict, shot: dict, movement: str | None) -> tuple[dict, str]:
    params = node.get("params", {})
    prompt_shot = {**shot}
    prompt_shot.pop("continuityFacts", None)
    if movement:
        prompt_shot["cameraMovement"] = movement
    from little_crew.runtime.series_profiles import apply_shot_style
    apply_shot_style(node, prompt_shot)
    from little_crew.runtime.frame_direction import opening_description
    description = opening_description(shot) if node.get("output") == "shot.image" else shot.get("description")
    original = "\n".join(dict.fromkeys(part for part in (
        node.get("projectStyle"), description, node.get("sourceText"), params.get("prompt"),
    ) if part))
    if node.get("output") == "shot.video" and not (prompt_shot.get("stylePreset") or node.get("projectStyle")):
        import re
        if not re.search(r"画风|风格|写实|国漫|动漫|真人|水墨|油画|定格|像素风|手绘|卡通|二次元|动画|水彩|赛博朋克|[23]D|anime|photoreal|live.action|style", original, re.I):
            prompt_shot["stylePreset"] = "guoman_3d"
    from little_crew.runtime.series_continuity import look_prompt, shot_look

    if look := shot_look(node, shot):
        prompt_shot["continuityFacts"] = look
        if original or shot:
            original = look_prompt(look, compact=node.get("output") == "shot.video") + "\n" + original
    # A bound first frame already establishes the scene. Preserve user instructions
    # separately so a timed shot need not repeat the storyboard's entire synopsis.
    prompt_shot.pop("motionBrief", None)
    prompt_shot.pop("manualMotion", None)
    if node.get("output") == "shot.video" and not node.get("freeCreation"):
        # Canvas defaults also put the series style in params.prompt. It is not a camera override.
        authored = (params.get("prompt") or "").strip()
        prompt_shot["manualMotion"] = bool(node.get("sourceText") or
                                          authored and authored != (node.get("projectStyle") or "").strip())
        prompt_shot["motionBrief"] = "\n".join(dict.fromkeys(part for part in (
            node.get("projectStyle"), node.get("sourceText"), params.get("prompt"),
        ) if part))
    if node.get("storyFacts"):
        from little_crew.runtime.story_bible import media_brief
        guide = media_brief(node)
        if guide and guide not in original:
            original += "\n本集约束：" + guide
            prompt_shot["motionBrief"] = (prompt_shot.get("motionBrief", "") + "\n" + guide).strip()
    return prompt_shot, original


def video_text(intent, original, model_id, *, duration, audio, structured):
    if structured and (intent.shot.get("shotId") or intent.shot.get("direction")):
        from little_crew.runtime import prompt_compiler
        return prompt_compiler.video(intent, original, model_id, duration=duration, audio=audio)
    return intent.video(original, duration=duration, audio=audio), None


def cloud_detail(model, params: dict, prompt_shot: dict, original: str, seconds: float, size: tuple[int, int],
                 fps: int, images: tuple[str, ...], reference: bool, direct_references: bool, planned_move="",
                 *, connection=None, structured=True, paired=None, auto_pair=False) -> dict:
    from little_crew.runtime.model_gateway import video_adapter, video_profile_adapter

    adapter = video_adapter(model, connection) if connection is not None else video_profile_adapter(model.model_id)

    from little_crew.agent.messages import MIN_INSERT_SECONDS, MIN_SHOT_SECONDS
    duration_lo, duration_hi = video_duration_range(model)
    short = (structured and prompt_shot.get("shotId") and prompt_shot.get("durationSec") == seconds
             and MIN_INSERT_SECONDS <= seconds
             and (auto_pair or (seconds < MIN_SHOT_SECONDS
                                and (prompt_shot.get("direction") or {}).get("shortInsert") is True)))
    if paired and (images or reference or not structured):
        raise ValueError("两镜一条仅支持分镜文生视频")
    if paired and seconds > duration_hi + 1e-6:
        raise ValueError(f"两镜合计 {seconds:g} 秒，超过模型上限 {duration_hi:g} 秒。请改用逐镜或更换模型。")
    if paired:
        from little_crew.runtime.video_pairing import SEPARATE, pair_boundary, pair_saving
        boundary = pair_boundary(prompt_shot, paired[0])
        if boundary in SEPARATE:
            raise ValueError(f"{SEPARATE[boundary]}，请重新编排后分别生成。")
        if abs(seconds - (prompt_shot["durationSec"] + paired[0]["durationSec"])) > 1e-6:
            raise ValueError("两镜合计时长与请求不一致，请重新编排。")
        saving = pair_saving(prompt_shot["durationSec"], paired[0]["durationSec"],
                             duration_lo, duration_hi, adapter.submission_duration)
        if not saving:
            raise ValueError("当前模型合并这两镜无法节省提交时长，请重新编排或改用逐镜生成。")
    if (seconds < duration_lo - 1e-6 and not short and not paired) or seconds > duration_hi + 1e-6:
        from little_crew.agent.directing import short_notice
        tip = short_notice(seconds, duration_lo) or "请调整镜头时长或拆分。"
        if structured and seconds > duration_hi and prompt_shot.get("durationSec") == seconds:
            from little_crew.agent.video_strategy import duration_error, requirements
            tip = duration_error(requirements(prompt_shot), seconds, duration_lo, duration_hi)
        raise ValueError(
            f"{model.display_name} 单段时长范围 {duration_lo:g}–{duration_hi:g}s"
            f"（模型自身范围），当前镜头 {seconds:g}s；{tip}")
    if not images and not reference and not original.strip():
        raise ValueError("请填写镜头描述，或接入首帧、分镜表")
    policy = params.get("audioPolicy", "auto")
    supports_audio = model.capability.native_audio is True
    if policy == "native" and not supports_audio:
        raise ValueError("所选模型未声明原生音频能力，请核实模型能力或改用自动")
    audio = supports_audio and policy != "silent"
    request = adapter.request_body(model.model_id, "", max(seconds, duration_lo), size, image_count=len(images),
                                   generate_audio=audio if supports_audio or policy == "silent" else None)
    if request["duration"] > duration_hi:
        raise ValueError(f"通道按整秒提交后超过 {duration_hi:g} 秒上限，请缩短或拆分镜头")
    first = adapter.uses_first_frame(model.model_id, len(images), bool(reference), direct_references)
    bindings = ("起始帧",) if first else images
    motion = None
    if "motionReference" in params:
        from little_crew.agent.shot_direction import timed_beats
        from little_crew.runtime.motion_reference import describe, validate_binding
        validate_binding(params["motionReference"], params, reference, False)
        if images and not direct_references:
            bindings = tuple("人物外观与场景构图" for _ in images)
        motion = describe(params["motionReference"], seconds, timed_beats(prompt_shot, seconds))
    intent = ShotIntent(prompt_shot, prompt_shot["durationSec"] if paired else seconds, bindings, bool(reference), first, motion)
    warnings = intent.warnings(planned_move)
    if (short or paired) and request["duration"] > seconds:
        warnings.append(f"短镜成片 {seconds:g} 秒，模型提交 {request['duration']:g} 秒，"
                        f"下载时保留前 {seconds:g} 秒。费用以供应商提交时长为准。")
    rows = (prompt_shot, paired[0]) if paired else (prompt_shot,)
    if not audio and any(b.get("line") or b.get("sound") for row in rows
                         for b in (row.get("direction") or {}).get("beats", [])):
        warnings.append("静音输出，请单独安排配音或音效" if policy == "silent" else
                        "未要求原声，模型仍可能返回对白或配乐。另配音前请核对音轨。")
    if paired:
        from little_crew.runtime.prompt_compiler import paired_video
        other, brief, notes = paired
        second = ShotIntent(other, other["durationSec"], ())
        warnings.extend([*notes, *second.warnings(offset=intent.seconds)])
        warnings.append(f"两镜合并少提交 {saving} 秒，重跑会重做两镜。实际切点以成片为准。")
        prompt, compilation = paired_video(intent, second, (original, brief), model.model_id,
                                            duration=request["duration"], audio=audio)
        characters = [*prompt_shot.get("characters", []), *other.get("characters", [])]
        summary = {"seconds": seconds, "characters": list(dict.fromkeys(characters))}
        if prompt_shot.get("handoff"):
            summary["handoff"] = prompt_shot["handoff"]
        if other.get("handoff"):
            summary["cutHandoff"] = other["handoff"]
    else:
        prompt, compilation = video_text(intent, original, model.model_id, duration=request["duration"],
                                         audio=audio, structured=structured)
        summary = intent.summary()
    if compilation and compilation.get("task"):
        from little_crew.runtime.canvas_models import enabled_video_modes
        modes = enabled_video_modes(model, adapter)
        compilation["modelPlan"] = dict(modes=modes, minSec=duration_lo, maxSec=duration_hi,
                                        source="动作参考" if motion else "视频参考" if reference else "首帧" if first else
                                        "参考图片" if images else "文字", nativeAudio=audio)
        from little_crew.agent.production_fit import assess_shot
        choices = []
        for i, row in enumerate(rows, 1):
            choice = assess_shot(row, modes=() if paired else modes, anchored=first,
                                 referenced=bool(reference), locked=bool(images))
            choices.append(dict(choice, shotId=row.get("shotId")))
            if choice["kind"] in ("stage", "motion", "frame", "simplify", "speech"):
                warnings.append((f"第{i}镜 · " if paired else "") + choice["advice"])
        compilation["modelPlan"]["choices"] = choices
        warnings.extend(note for block in compilation.get("blocking", []) for note in block["warnings"])
        summary["beats"] = [b for part in compilation["task"]["segments"] for b in part["taskBeats"]]
    stage = ("图文与视频混合参考" if images else "参考视频") if reference else (
        "首帧生视频" if first else "参考图生视频" if images else "文生视频")
    dialogue = [b for b in summary["beats"] if b.get("line")]
    if structured:
        written = [(str(b.get("speaker") or "").strip(), b["line"].strip())
                   for row in rows for b in (row.get("direction") or {}).get("beats", [])
                   if isinstance(b, dict) and isinstance(b.get("line"), str) and b["line"].strip()]
        if written != [(b["speaker"], b["line"]) for b in dialogue]:
            raise ValueError("有台词未进入视频请求，请检查分镜的说话人和时间段。")
    from little_crew.runtime.shot_sound import plan_sound
    sound = plan_sound(prompt_shot, summary["beats"], native=audio, silent=policy == "silent")
    if (prompt_shot.get("direction") or {}).get("soundLeadSec") and not sound["leadSec"]:
        warnings.append("环境声未提前，请核对原声、连续性和首拍音效，保留对白与动作同步。")
    return {
        "soundPlan": sound,
        **({"compilation": compilation} if compilation else {}),
        **({"generateAudio": request["generate_audio"]} if "generate_audio" in request else {}),
        **({"motionReference": {**params["motionReference"], "targetSec": motion.get("targetSec")}} if motion else {}),
        **summary, "stage": "两镜一条 · 文生视频" if paired else stage,
        "model": model.display_name, "prompt": prompt, "warnings": warnings,
        "parameters": {"duration": request["duration"], "resolution": request["resolution"],
                       "ratio": request["ratio"], "width": size[0], "height": size[1], "fps": fps,
                       "audio": "静音" if policy == "silent" else "原声对白" if audio and dialogue else
                                "原声指令" if audio else "未要求原声"}}


def prepare_pair(node, first, following):
    from little_crew.runtime.opening_continuity import prepare_opening
    from little_crew.runtime.video_pairing import SEPARATE, pair_boundary
    from little_crew.agent.shot_direction import apply_opening_holdings
    from math import isfinite

    if (not isinstance(following, dict) or following.get("shotId") != node["pairedShot"]["id"]
            or first.get("shotId") != node["shotIdentity"]["id"]
            or not isinstance(following.get("direction", {}), dict)
            or not isinstance(following.get("characters", []), list)
            or not all(isinstance(c, str) for c in following.get("characters", []))):
        raise ValueError("两镜与镜头表不匹配，请更新分镜")
    for item in (first, following):
        sec = item.get("durationSec")
        if type(sec) not in (float, int) or not isfinite(sec) or sec <= 0:
            raise ValueError("两镜均需有效的剪辑时长")
    edits = (node.get("continuityEdits") or {}).get(following.get("shotId"))
    boundary = pair_boundary(first, apply_opening_holdings(following, edits) if edits else following)
    if boundary in SEPARATE:
        raise ValueError(f"{SEPARATE[boundary]}，请重新编排后分别生成。")
    other_node = dict(node, shotIdentity=node["pairedShot"])
    other = resolve_opening(other_node, following, first)
    other, notes = prepare_opening(other_node, other)
    return (*prepare_shot(other_node, other, None), notes)


def check_video_audio(detail: dict, root: Path, url: str, ffmpeg: str) -> None:
    from little_crew.runtime.node_workflow_media import probe_media

    if detail.get("generateAudio") is not True:
        return
    try:
        _, _, present = probe_media(ffmpeg, media_path(root.resolve(), url), formats="mov,mp4,m4a,3gp,3g2,mj2")
    except (OSError, ValueError, TimeoutExpired):
        detail["warnings"].append("视频已保存，未能核对音轨，请试听。")
        return
    detail["hasAudioTrack"] = present
    if not present:
        detail["warnings"].append("视频已保存，但没有音轨。可保留画面并单独配音。")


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
    previous = shot_list.shots[shot_index - 1].as_dict() if shot is planned_shot and shot_index > 0 else None
    shot = resolve_opening(run.node, shot, previous)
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
    text_only = run.params.get("videoInput") == "text" and not adopt
    paired = None
    if run.node.get("pairedShot"):
        if not authoritative_plan or not cloud or not text_only or shot_index + 1 >= len(shot_list.shots):
            raise ValueError("两镜一条须连接镜头表并选择云端文生视频模型")
        following = shot_list.shots[shot_index + 1].as_dict()
        paired = prepare_pair(run.node, planned_shot, following)
        seconds = round(seconds + following["durationSec"], 3)
        identity.update(shotIds=[shot["shotId"], following["shotId"]], plannedCutSec=shot["durationSec"],
                        sceneIds=[shot["sceneId"], following["sceneId"]],
                        transition=following.get("transition", "cut"), cutOnAction=following.get("cutOnAction", False))
    if text_only and not cloud:
        raise ValueError("请为文生视频节点选择支持文生视频的云端模型")
    if not cloud and not adopt and (error := local_video_reference_error(len(uploaded_images(run.node)), bool(reference))):
        raise ValueError(error)
    if reference and (adopt or not cloud):
        source = media_path(root, reference)
        if adopt and not run.ffmpeg:
            run.providers.append("camera_operator/import")
            return {"video": "/v1/workflow-media/" + source.name, "seconds": seconds, "fps": fps, **identity}
        run.providers.append("camera_operator/ffmpeg-reference")
        video = render_reference_clip(root, run.ffmpeg, source, seconds, fps, size=size, keep_audio=adopt)
        result = {"video": video, "seconds": seconds, "fps": fps, **identity}
        return (motion_timeline.refresh(root, run.ffmpeg, result) if adopt else
                _review_video(run, result, run.node.get("sourceText") or shot.get("description") or ""))
    images = run.reference_images()
    if text_only and (images or reference):
        raise ValueError("文生视频只接收文本。请移除上传的参考素材，或切换为按素材生成")
    if not text_only and not images and (linked_image := run.payload.get("shot.image")) is not None:
        images = [linked_image]
    roles = {path: "按用户指定范围取材" for path in images}
    direct_references = False
    if not text_only and not images:
        linked = [*run.payload.get("character.anchor_set", ()), *run.payload.get("workflow.selectedCharacters", ()),
                  *run.payload.get("prop.image", ())]
        if scene := run.payload.get("scene.image"):
            linked.append(scene)
        for item in linked:
            if not isinstance(item, dict) or not item.get("image"):
                raise ValueError("连入的参考资产未交付图片，请核对上游")
            path = media_path(root, item["image"])
            if item is scene:
                label = "场景结构与固定陈设"
            elif prop := item.get("prop"):
                label = f"道具「{prop.get('name') or prop.get('prop') or '道具'}」的外观与材质"
            else:
                label = f"人物「{(item.get('sheet') or {}).get('name') or '角色'}」的身份与五官"
            if path in roles and roles[path] != label:
                raise ValueError("同一张图被绑定到多个不同主体，请核对连线")
            roles[path] = label
        images = list(roles)
        direct_references = bool(images)
        if len(images) > MAX_IMAGE_REFERENCES:
            raise ValueError(f"镜头视频最多接收 {MAX_IMAGE_REFERENCES} 张参考图")
        if not cloud and (error := local_video_reference_error(len(images), False)):
            raise ValueError(error)
    from little_crew.runtime.opening_continuity import prepare_opening
    shot, opening_notes = prepare_opening(run.node, shot)
    run.validate_mentions(len(images), bool(reference))
    image = next(iter(images), None)
    if image is None and not cloud:
        intro, text = prepare_shot({**run.node, "output": "shot.image"}, shot, None)
        image = run.image(ShotIntent(intro, seconds, ()).still(text) if shot else "生成镜头起始画面")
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
    # A local placeholder supplies bookkeeping, not a user-authored lens or camera direction.
    placeholder = run.payload.get("workflow.localShot") and not frame_shot and run.params.get("motionReference")
    prompt_shot, original = prepare_shot(run.node, {} if placeholder else shot,
                                         None if placeholder and not previs else movement)
    if cloud:
        from little_crew.runtime.model_gateway import render_video, video_adapter

        model, connection, _ = registered_video_backend(
            backend, has_images=bool(images), has_video=bool(reference))
        detail = cloud_detail(model, run.params, prompt_shot, original, seconds, size, fps,
                              tuple(roles[path] for path in images), bool(reference), direct_references,
                              shot.get("cameraMovement", "") if previs else "", connection=connection, paired=paired,
                              auto_pair=run.node.get("autoPairShort", False),
                              structured=not (run.node.get("freeCreation") or run.payload.get("workflow.localShot")
                                              and not (frame_shot and run.params.get("motionReference"))))
        source = media_path(root, reference) if reference else None
        adapter = video_adapter(model, connection)
        for path in [*images, *([source] if source else [])]:
            adapter.upload_spec(path)
        prompt = run.creative_prompt(detail["prompt"])
        if "compilation" in detail:
            from little_crew.runtime import prompt_compiler
            prompt, detail["compilation"] = prompt_compiler.finish_video(detail["prompt"], prompt, detail["compilation"])
        detail["warnings"].extend(opening_notes)
        detail["prompt"] = prompt
        run.generation_details.append(detail)
        identity["soundPlan"] = detail["soundPlan"]
        if compiled := detail.get("compilation"):
            sync = detail.get("motionReference", {}).get("targetSec")
            identity["motionPlan"] = _receipt_plan(compiled, prompt_shot, seconds, fps, sync)
        video = render_video(model, connection, selection=backend, identity=identity, root=root,
                             ffmpeg=run.ffmpeg, prompt=prompt, seconds=seconds, size=size, fps=fps,
                             request_seconds=detail["parameters"]["duration"],
                             images=tuple(images), video=source, silent=run.params.get("audioPolicy") == "silent",
                             node_id=f"{run.node['episodeId']}:{run.node['id']}",
                             reference_images=direct_references)
        check_video_audio(detail, root, video, run.ffmpeg)
        run.providers.append("camera_operator/" + adapter.PROTOCOL.split("/")[0])
        result = {"video": video, "seconds": seconds, "fps": fps, "videoPrompt": prompt, **identity,
                  **({"previsReference": previs} if previs else {})}
        return _review_video(run, result, prompt, images, compilation=detail.get("compilation"),
                             sync=detail.get("motionReference", {}).get("targetSec"))
    intent = ShotIntent(prompt_shot, seconds, ("起始帧",), first_frame=True)
    prompt, compilation = video_text(intent, original, backend, duration=seconds, audio=backend == "h3",
        structured=backend == "h3" and not (run.node.get("freeCreation") or run.payload.get("workflow.localShot")))
    if backend == "h3":
        proposed = run.creative_prompt(prompt)
        if compilation:
            from little_crew.runtime.prompt_compiler import finish_video
            prompt, compilation = finish_video(prompt, proposed, compilation)
        else:
            prompt = proposed
    from little_crew.runtime.shot_sound import plan_sound
    identity["soundPlan"] = plan_sound(prompt_shot, intent.summary()["beats"], native=backend == "h3")
    if compilation:
        identity["motionPlan"] = _receipt_plan(compilation, prompt_shot, seconds, fps)
    run.generation_details.append({**intent.summary(), "soundPlan": identity["soundPlan"],
                                   "stage": "首帧生视频" if backend == "h3" else "静帧运镜",
                                   **({"compilation": compilation} if compilation else {}),
                                   "model": backend, "prompt": prompt if backend == "h3" else "",
                                   "parameters": {"width": size[0], "height": size[1], "fps": fps},
                                   "warnings": opening_notes + intent.warnings(shot.get("cameraMovement", "") if previs else "")
                                   + [note for b in (compilation or {}).get("blocking", []) for note in b["warnings"]]})
    if backend == "h3":
        if canvas_video:
            from little_crew.runtime import video_h3_jobs
            video_h3_jobs.prepare(root, identity=identity, size=size, seconds=seconds, fps=fps)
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
    if backend == "h3" and canvas_video:
        video_h3_jobs.complete(result["video"])
    return _review_video(run, result, prompt, images, compilation=compilation)
