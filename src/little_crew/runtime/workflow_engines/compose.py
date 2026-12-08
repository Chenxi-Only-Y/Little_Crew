"""Compose-domain workflow runners (`post_production`: post plan, master assembly, cover)."""

from __future__ import annotations

import json
from hashlib import file_digest
from pathlib import Path
from typing import TYPE_CHECKING

from little_crew.runtime.node_workflow_media import media_path
from little_crew.runtime.workflow_engines.image import _cover

if TYPE_CHECKING:
    from little_crew.runtime.node_workflow_roles import RoleRun


def _reviewed_video_digests(root: Path, sources) -> list[str]:
    digests = set()
    for source in set(sources):
        with media_path(root, source).open("rb") as stream:
            digests.add(file_digest(stream, "sha256").hexdigest())
    return sorted(digests)


def _post_production(run: RoleRun) -> dict:
    """后期统筹（2026-11-24 合并封面设计师）：按节点产物分派。"""
    from little_crew.runtime import node_workflow_roles as _facade

    if run.output == "cover.image":
        return _cover(run)
    if run.output == "episode.master":
        independent_review = run.payload.get("review.precompose")
        verdict = independent_review if independent_review is not None else run.payload.get("review.verdict") or {}
        decision = str(verdict.get("effectiveVerdict") or verdict.get("verdict") or "").strip().casefold()
        if decision == "reject":
            raise ValueError("上游审片已退回，处理意见后再合成")
        if run.node.get("directorRequireReview"):
            if independent_review is None or decision != "pass":
                raise ValueError("总导演调度的成片需要独立合成前检查通过")
            sources = ([row["source"] for row in run.node["timelineEdit"]["clips"]] if "timelineEdit" in run.node
                       else [clip["video"] for clip in run.payload.get("shot.video", [])])
            reviewed = verdict.get("reviewedVideoDigests")
            if not sources or not reviewed or reviewed != _reviewed_video_digests(run.directory(), sources):
                raise ValueError("成片所用的视频与审核版本不一致，请用当前片段重新运行独立合成前检查")
        if "timelineEdit" in run.node:
            from little_crew.runtime.edit_timeline import render_timeline

            return render_timeline(run.directory(encode=True), run.ffmpeg, run.node["timelineEdit"])
        if not run.payload.get("shot.video"):
            raise ValueError("合成成片前请连接镜头视频")
        return _facade.assemble_clips(run.directory(encode=True), run.ffmpeg, run.payload["shot.video"],
                                      run.payload.get("shot.music"), run.payload.get("shot.voice"),
                                      (run.payload.get("post.plan") or {}).get("bgm"),
                                      transition=str(run.params.get("transition") or ""),
                                      color_preset=str(run.params.get("colorPreset")
                                                       or (run.node.get("visualBible") or {}).get("colorPreset", "")))
    if not run.payload.get("shot.list") or not run.payload.get("script.final"):
        raise ValueError("后期方案需要连接镜头表和终稿剧本")
    run.payload["shot.list"] = run.payload["shot.list"].shots
    plan = run.run("post.plan", "post.plan", variant="rules", use_model=False)
    review = run.payload.get("review.precompose") or run.payload.get("review.verdict")
    if run.params.get("model"):
        context = {"plan": plan, "shots": [shot.as_dict() for shot in run.payload["shot.list"]],
                   "review": review or {}}
        notes = run.design_json('根据镜头、声音设计和审片意见补充后期执行方案。返回 JSON '
                                '{"gainDb":-16,"colorNote":"调色方向"}。音乐增益在 -30 到 -6 dB 之间。\n'
                                + json.dumps(context, ensure_ascii=False, default=str)[:12000])
        gain = notes.get("gainDb")
        color = notes.get("colorNote")
        if type(gain) not in (int, float) or not -30 <= gain <= -6 or not isinstance(color, str) or not color.strip():
            raise ValueError("模型未返回可执行的后期方案")
        plan = {**plan, "bgm": {**plan["bgm"], "gainDb": gain},
                "colorGrade": {**plan["colorGrade"], "note": color.strip()[:1000]}}
    return {**plan, "reviewIssues": review.get("issues", [])} if review else plan
