"""Review-domain workflow runners (continuity, compliance, visual sampling, review board)."""

from __future__ import annotations

import base64
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from little_crew.agent.shot_direction import SAMPLE_REVIEW_RULES
from little_crew.runtime.node_workflow_media import sample_video_frames
from little_crew.runtime.workflow_engines.compose import _reviewed_video_digests
from little_crew.runtime.workflow_engines.text import _shot_characters

if TYPE_CHECKING:
    from little_crew.runtime.node_workflow_roles import RoleRun

_VISUAL_VERDICTS = ("pass", "unverified", "revise", "reject")


def _continuity(run: RoleRun) -> dict:
    from PIL import Image

    items = []
    for path in run.payload.get("shot.image", []):
        with Image.open(path) as image:
            items.append({"width": image.width, "height": image.height, "format": image.format})
            image.verify()
    characters = _shot_characters(run)
    listing = run.payload.get("shot.list")
    pairs = []
    if listing:
        from little_crew.runtime.canvas_continuity import audit_holdings

        sources = run.payload.get("workflow.continuityMedia", [])
        pairs = audit_holdings(listing.shots, sources, sources, root=run.directory(), ffmpeg=run.ffmpeg,
                               vision=run.vision, edits=run.node.get("continuityEdits"),
                               around=run.node.get("reviewAroundShotId"), plan_node=run.payload.get("workflow.continuityPlanNode"))
        run.providers.append("continuity_supervisor/holding-rules")
        if any(pair.get("visualAttempted") for pair in pairs):
            run.providers.append("continuity_supervisor/boundary-vision")
    return {"scope": "分镜开场、跨镜画面与持物", "visualJudgment": "sampled" if any(pair.get("visualChecked") for pair in pairs)
            else "unverified", "pairs": pairs, "aroundShotId": run.node.get("reviewAroundShotId"),
            "frames": items, "characterCount": len({sheet["name"] for sheet in characters if sheet.get("name")}),
            "shotCount": len(listing.shots) if listing else None}


def _check_media_frames(frames: dict[str, str], issues: list[dict]) -> list[dict]:
    from PIL import Image

    checked = []
    for label, path in frames.items():
        try:
            with Image.open(path) as image:
                image.load()
                thumbnail = image.convert("L")
                thumbnail.thumbnail((128, 128))
                checked.append({"label": label, "width": image.width, "height": image.height})
                if thumbnail.getextrema()[1] < 20:
                    issues.append({"problem": f"{label} 画面接近全黑", "severity": "warning"})
        except (OSError, ValueError):
            issues.append({"problem": f"{label} 图片无法读取", "severity": "blocker"})
    return checked


def _compliance(run: RoleRun) -> dict:
    master = run.payload["episode.master"]
    root = run.directory(encode=True)
    with TemporaryDirectory(dir=root) as directory:
        frames, issues = sample_video_frames(root, run.ffmpeg, master, Path(directory), "成片", (0.1, 0.5, 0.9))
        frames.update({f"首帧 {i + 1}": str(path) for i, path in enumerate(run.payload.get("shot.image", []))})
        checked = _check_media_frames(frames, issues)
        run.payload["shot.image"] = {entry["label"]: frames[entry["label"]] for entry in checked}
        audit = run.run("compliance.check", "compliance.report", client=run.vision)
    if run.vision and not (audit.get("contentFirstPass") or {}).get("performed"):
        raise ValueError("成片内容抽检未完成，请检查视觉模型或输入画面")
    return {**audit, "reviewedSeconds": master["seconds"], "mediaChecks": checked, "mediaIssues": issues}


def _review_visual_frames(run: RoleRun, frames: dict[str, str], checked: list[dict], *, verdict: bool = False,
                          sequences=None, clips_by_label=None) -> int:
    from PIL import Image
    from little_crew.agent.roles.compliance_officer import _json_of

    if not run.vision:
        return 0
    if not checked:
        raise ValueError("没有可用于视觉抽检的画面")
    run.providers.append(f"{run.node['role']}/visual-samples")
    prompt = (
        "只检查实际看到的画面，找出构图遮挡、人物形体错误和渲染异常。"
        "pass 表示本画面可通过，revise 表示有可返工的问题，reject 表示严重缺陷导致画面不可用。"
        '只返回 JSON 对象 {"verdict":"pass","findings":["具体问题和位置"]}，'
        "通过时 findings 可为空，退回时写明原因。"
    ) if verdict else (
        "仅审查所给定格画面。找出明显构图遮挡、人物形体错误或渲染异常。"
        '只返回 JSON 对象，格式为 {"findings":["问题和画面位置"]}。未发现明显问题时返回空数组。'
    )
    if verdict and (focus := run.node.get("sourceText", "").strip()):
        prompt += "\n用户要求重点检查：" + focus
    limit = min(len(checked), 4)
    for index in range(limit):
        record = checked[index]
        labels = (sequences or {}).get(record["label"], [record["label"]])
        if len(labels) > 1:
            from little_crew.runtime import motion_timeline, video_inspection
            from little_crew.runtime.node_workflow_vision import audit_images
            clip = (clips_by_label or {}).get(record["label"], {})
            cuts = motion_timeline.boundaries(clip)
            question = ("按时序抽帧，正常切镜不算跳位。疑似或计划切点（秒）"
                        + str(cuts) + "。" + video_inspection.GUIDE)
            if verdict and run.node.get("sourceText"):
                question += "\n用户要求重点检查：" + run.node["sourceText"]
            try:
                result = audit_images(run.vision, [(s, Path(frames[s])) for s in labels], question,
                                      what="镜头画面抽检", contract=video_inspection.contract(clip, len(labels)),
                                      allow_recovery=False)
                report = video_inspection.classify(result, labels, cuts)
            except ValueError:
                report = dict(verdict="unverified", findings=[], error="多帧意见缺少有效证据，请人工核对。")
            findings = [f["sample"] + " · " + f["problem"] for f in report["findings"]]
            if report.get("error"):
                findings.append(report["error"])
            record.update(samples=labels, motionReview=report, findings=findings, verdict=report["verdict"])
            continue
        images = []
        for label in labels:
            with Image.open(frames[label]) as image, BytesIO() as buffer:
                image.thumbnail((768, 768))
                image.convert("RGB").save(buffer, "PNG")
                images.append(("image/png", base64.b64encode(buffer.getvalue()).decode("ascii")))
        response = _json_of(run.vision.chat_image(
            prompt + SAMPLE_REVIEW_RULES, images[0][1], what="镜头画面抽检", temperature=0.2, json_mode=verdict))
        if not isinstance(response, dict) or not isinstance(response.get("findings"), list):
            raise ValueError("视觉模型没有返回可用的抽检结论")
        record["findings"] = [item[:180] for item in response["findings"][:5] if isinstance(item, str) and item.strip()]
        if verdict:
            decision = response.get("verdict")
            if decision not in _VISUAL_VERDICTS or decision != "pass" and not record["findings"]:
                raise ValueError("VLM 没有返回完整的审片判定与理由")
            record["verdict"] = decision
    return limit


def _review(run: RoleRun) -> dict:
    """运行审片或合成前媒体检查。"""
    from little_crew.runtime import node_workflow_roles as _facade

    if run.output == "continuity.report":
        return _continuity(run)
    visual_verdict = bool(run.node.get("engine") and run.output == "review.verdict")
    report = {}
    if visual_verdict:
        if not run.vision:
            raise ValueError("请为审片结论选择视觉模型")
    elif run.payload.get("shot.list"):
        report = _facade.as_data(run.run("review.board", "review.verdict", actor="review_board"))
        if not run.params.get("model"):
            report.pop("reviewerModel", None)
            report.pop("generatorModel", None)
    elif run.params.get("model"):
        raise ValueError("模型审片需要连入镜头表")
    frames = run.payload.get("shot.image", [])
    clips = run.payload.get("shot.video", [])
    master = run.payload.get("episode.master")
    continuity = run.payload.get("continuity.report")
    breakdown = run.payload.get("shot.breakdown")
    if visual_verdict and not (frames or clips or master):
        raise ValueError("审片结论需要可查看的画面，请连接或上传首帧、镜头视频或成片")
    if not report and not (frames or clips or master or continuity or breakdown):
        raise ValueError("请连接镜头表、首帧、视频、成片或场记报告")
    frames_by_label = {f"首帧 {index + 1}": str(path) for index, path in enumerate(frames)}
    media_issues = []
    from little_crew.runtime.video_inspection import blocking_issue
    from little_crew.runtime import motion_timeline
    media_issues.extend(dict(problem="跨镜动作衔接", reason=note, severity="warning")
                        for note in motion_timeline.continuity(clips))
    for index, clip in enumerate(clips, 1):
        if issue := blocking_issue(clip):
            media_issues.append({"problem": f"片段 {index} 动态抽检退回", "reason": issue, "severity": "blocker"})
        for note in (clip.get("motionAudit") or {}).get("notes", []):
            media_issues.append({"problem": f"片段 {index} 音画提示", "reason": note, "severity": "warning"})
    reviewed_video = []
    if run.output == "review.precompose" and clips:
        try:
            reviewed_video = _reviewed_video_digests(run.directory(), (clip["video"] for clip in clips))
        except (OSError, ValueError, KeyError):
            media_issues.append({"problem": "无法确认待审视频版本", "severity": "blocker"})
    if clips or master:
        root = run.directory(encode=True)
        with TemporaryDirectory(dir=root) as directory:
            samples, sequences, clips_by_label = {}, {}, {}
            if master:
                stills, issues = sample_video_frames(root, run.ffmpeg, master, Path(directory), "成片", (0.1, 0.5, 0.9))
                samples.update(stills)
                media_issues.extend(issues)
            available = 4 - len(samples)
            for index, clip in enumerate(clips, 1):
                positions = (0.5,)
                if run.vision and index <= available:
                    planned = (clip.get("motionAudit") or {}).get("positions")
                    positions = (tuple(planned) if isinstance(planned, list) and 2 <= len(planned) <= 8
                                 and all(type(t) in (int, float) and 0 <= t < 1 for t in planned)
                                 else (0., .25, .5, .75, .9))
                stills, issues = sample_video_frames(root, run.ffmpeg, clip, Path(directory), f"片段 {index}", positions)
                if len(stills) > 1:
                    sequences[next(iter(stills))] = list(stills)
                    clips_by_label[next(iter(stills))] = clip
                samples.update(stills)
                media_issues.extend(issues)
            samples.update(frames_by_label)
            checked = _check_media_frames(samples, media_issues)
            folded = {label for labels in sequences.values() for label in labels[1:]}
            checked = [row for row in checked if row["label"] not in folded]
            reviewed = _review_visual_frames(run, samples, checked, verdict=visual_verdict,
                                             sequences=sequences, clips_by_label=clips_by_label)
    else:
        checked = _check_media_frames(frames_by_label, media_issues)
        reviewed = _review_visual_frames(run, frames_by_label, checked, verdict=visual_verdict)
    if "reject" in (report.get("effectiveVerdict"), report.get("verdict")) or any(
            issue["severity"] == "blocker" for issue in media_issues) or any(
            row.get("verdict") == "reject" for row in checked):
        report["effectiveVerdict"] = "reject"
    elif visual_verdict:
        report["effectiveVerdict"] = max((entry["verdict"] for entry in checked if "verdict" in entry),
                                         key=_VISUAL_VERDICTS.index)
    elif any(row.get("verdict") == "unverified" for row in checked):
        report["effectiveVerdict"] = "unverified"
    elif run.output == "review.precompose" and not report:
        report["effectiveVerdict"] = "pass"
    media_issues.extend({"problem": entry["label"], "reason": finding,
                         "severity": "blocker" if entry.get("verdict") == "reject" else "warning"}
                        for entry in checked for finding in entry.get("findings", []))
    report.pop("reviewedVideoDigests", None)
    return {**report, "issues": [*(report.get("issues") or []), *media_issues],
            **({"reviewedVideoDigests": reviewed_video} if reviewed_video else {}),
            "frameCount": len(frames), "clipCount": len(clips), "mediaChecks": checked,
            "masterSeconds": master["seconds"] if master else None,
            "continuity": continuity, "breakdown": breakdown,
            "mediaJudgment": "sampled" if reviewed else "unverified", "visualSampleCount": reviewed,
            "scope": "VLM 画面抽样审片" if visual_verdict else "分镜与媒体抽帧技术检查"}
