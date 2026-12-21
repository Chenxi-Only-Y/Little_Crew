"""Shared local comparison of verified versions belonging to the same shot."""
from __future__ import annotations

from hashlib import file_digest
import json

from little_crew.runtime import editor_analysis as editor, media_history
from little_crew.runtime.film_editor_story import LABELS
from little_crew.runtime.node_workflow_media import media_path


_FLAGS = {"identity": "人物不一致", "deformation": "形体异常", "continuity": "穿帮",
          "motion": "动作异常", "duplicate": "重复画面", "timing": "节奏问题", "none": "无明显问题"}
_BLOCK = {"identity", "deformation", "continuity", "motion"}


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _history(body, cache, names):
    from little_crew.runtime.engine_canvas import engine_workflow, workflow_board_identity
    from little_crew.runtime import generation_quality

    workflow = body.get("workflow")
    if workflow is None:
        return {}
    scope = json.loads(body["scope"])
    if (not isinstance(workflow, dict) or not isinstance(scope, list) or len(scope) != 3
            or scope[:2] != [workflow.get("seriesKey"), workflow.get("boardId")]):
        raise ValueError("版本来源与当前画布不一致。")
    plan, graph = engine_workflow(workflow, validate_dispatch=False)
    board = workflow_board_identity(workflow, plan["episodeId"])
    indexed = {}
    for node in graph["nodes"]:
        if node["output"] != "shot.video":
            continue
        page = media_history.history(cache, board, node)
        rows = generation_quality.decorate(cache, workflow.get("seriesKey"), board, node, page)["versions"]
        for row in rows:
            name = str(row["value"].get("video", "")).split("/")[-1]
            if name in names and not any(match[1]["id"] == node["id"] for match in indexed.get(name, [])):
                indexed.setdefault(name, []).append((board, node, row, rows))
    return indexed


def _take(media, cache, board, node, row):
    value = media_history.read(cache, media, board, node, row["id"])["value"]
    url = value["video"]
    if not url.endswith(".mp4"):
        raise ValueError("仅支持 MP4 视频版本。")
    path = media_path(media, url)
    shot = value.get("shotId") or (value.get("shot") or {}).get("shotId")
    reviews = [value.get(k) or {} for k in ("visualReview", "consistencyReview")]
    from little_crew.runtime.motion_timeline import handoff
    return dict(path=path, url=url, sha=digest(path), shot=tuple(value.get("shotIds") or [shot]) if shot else (),
                version=row["id"], motionHandoff=handoff(value),
                blocked=(row.get("quality") or {}).get("rating") == "poor" or any(r.get("verdict") in ("revise", "reject") for r in reviews))


def _group(clip, path, matches, cache, media):
    original = dict(path=path, sha=digest(path), version="", blocked=False)
    group = dict(clip=clip, node="", takes=[original])
    if len(matches) != 1:
        return group
    board, node, anchor, rows = matches[0]
    try:
        current = _take(media, cache, board, node, anchor)
    except (OSError, ValueError):
        return group
    if current["sha"] != original["sha"]:
        return group
    group["node"] = node["id"]
    original.update(version=current["version"], blocked=current["blocked"], motionHandoff=current["motionHandoff"])
    if not current["shot"]:
        return group
    seen = {original["sha"]}
    for row in rows:
        if row["id"] == current["version"] or len(group["takes"]) >= 3:
            continue
        try:
            alt = _take(media, cache, board, node, row)
        except (OSError, ValueError):
            continue
        if alt["sha"] in seen or alt["shot"] != current["shot"] or alt["blocked"]:
            continue
        group["takes"].append(alt)
        seen.add(alt["sha"])
    return group


def _technical(frames):
    from PIL import ImageChops, ImageStat

    black = sum(editor._black(f) for f in frames) / len(frames)
    small = [f.convert("L").resize((64, 36)) for f in frames]
    motion = [ImageStat.Stat(ImageChops.difference(a, b)).mean[0] for a, b in zip(small, small[1:])]
    frozen = sum(v < .6 for v in motion) / max(1, len(motion))
    return dict(motion=sum(motion) / max(1, len(motion)), black=black, frozen=frozen,
                score=round(100 - 80 * black - 18 * frozen), issue="none",
                evidence=f"黑场采样 {black:.0%}，近静止 {frozen:.0%}")


def _choose(groups):
    report, selected, seen = [], {}, set()
    for group in groups:
        clip = group["clip"]
        for t in group["takes"]:
            t["invalid"] = t["blocked"] or t["black"] >= .65 or t["issue"] in _BLOCK
            t["duplicate"] = (t["sha"], clip["start"], clip["end"]) in seen or t["issue"] == "duplicate"
        options = [t for t in group["takes"] if not t["invalid"]]
        best = max(options, key=lambda t: t["score"] - 25 * t["duplicate"], default=group["takes"][0])
        selected[clip["id"]] = best
        seen.add((best["sha"], clip["start"], clip["end"]))
        report.append(dict(id=clip["id"], label=clip["label"], node=group["node"],
                           selected=best["id"], retake=not options, duplicate=best["duplicate"],
                           **({"motionHandoff": best["motionHandoff"]} if options and best.get("motionHandoff") else {}),
                           role=LABELS.get(best.get("role"), ""),
                           versions=[dict(id=t["id"], version=t["version"][:8], score=t["score"],
                                          issue="已有差评或退回意见" if t["blocked"] else "黑场过多" if t["black"] >= .65 else _FLAGS[t["issue"]],
                                          excluded=t["invalid"], evidence=t["evidence"]) for t in group["takes"]]))
    return report, selected
