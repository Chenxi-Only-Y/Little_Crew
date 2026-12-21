"""Evidence-bound video repair. Never infer a provider failure from a visual symptom."""
from __future__ import annotations

import re
from math import isfinite

from little_crew.runtime import motion_timeline, video_inspection

_FRAME = re.compile(r"镜头样本 (\d+(?:\.\d+)?)s")
_FIXES = {
    "penetration": "接触前先留出运动空间，接触后保持身体与物体的遮挡次序和承重点。",
    "anatomy": "保持肩、肘、腕的连续连接和关节朝向，遮挡时让肢体自然留在遮挡物后方。",
    "teleport": "从原站位连续移动到落点，保持运动方向，重心随支撑脚转移。",
    "continuity": "从起势连续接到收势，保持持物手和物体状态，交接过程清晰可见。",
}
_LABELS = {"penetration": "穿模", "anatomy": "肢体异常", "teleport": "位置跳变",
           "continuity": "动作衔接", "identity": "人物一致性", "story": "剧情偏差"}


def _rows(value):
    return [r for r in value if isinstance(r, dict)] if isinstance(value, list) else []


def _time(value):
    return type(value) in (int, float) and isfinite(value) and value >= 0


def _times(labels, length):
    if not isinstance(labels, list) or not _time(length):
        return []
    return sorted({float(m[1]) for s in labels if isinstance(s, str) and (m := _FRAME.fullmatch(s))
                   and float(m[1]) < length})


def _window(clip, report, issue):
    """Revalidate the stored receipt, including both planned and detected cut points."""
    frames, samples = issue.get("evidenceFrames"), report.get("samples")
    times = _times(frames, clip.get("seconds"))
    if (issue.get("severity") != "major" or issue.get("visibility") != "clear"
            or issue.get("kind") not in video_inspection.BLOCKING
            or not all(isinstance(issue.get(k), str) and issue[k].strip() for k in ("problem", "evidence"))
            or len(times) < 2 or len(times) != len(frames) or issue.get("sample") not in frames
            or not isinstance(samples, list) or not all(s in samples for s in frames)
            or any(not _time(t) or times[0] < round(t, 2) <= times[-1] for t in motion_timeline.boundaries(clip))):
        return None
    return times[0], times[-1]


def advisory_pass(report):
    """A minor motion preference stays visible without putting an approved clip on hold."""
    rows = report.get("findings")
    return (report.get("verdict") == "pass" and report.get("motionPolicy") == video_inspection.VERSION
            and bool(report.get("model")) and not report.get("samplingIssues") and not report.get("error")
            and bool(rows) and isinstance(rows, list)
            and all(isinstance(r, dict) and r.get("severity") == "minor" for r in rows))


def _visual(clip, report, index, issue, prior):
    kind = issue.get("kind")
    base = dict(index=index, label=_LABELS.get(kind, "画面表现"))
    if issue.get("severity") == "minor":
        return dict(base, route="note", action="保留原片，按创作意图决定是否调整。")
    window = _window(clip, report, issue)
    if (not window or not report.get("model") or report.get("motionPolicy") != video_inspection.VERSION
            or report.get("verdict") != "reject" or report.get("samplingIssues") or report.get("error")):
        return dict(base, route="inspect", action="缺少同镜内可对照的清晰画面，请回看原片。")
    a, b = window
    base.update(startSec=a, endSec=b)
    if clip.get("shotIds") or clip.get("plannedCutSec"):
        return dict(base, route="storyboard", action="两镜共用一条视频。先核对切点，拆开后再单独重拍。")
    if prior.get("motionKind") == kind and prior.get("status") == "same_category":
        return dict(base, route="compare", action="同一时段返修后仍有同类问题。对比原片和参考，考虑拆动作或换模型。")
    if kind == "identity":
        return dict(base, route="reference", action="先核对本镜人物参考、定妆和首帧是否一致。")
    if kind == "story":
        return dict(base, route="storyboard", action="先对照原稿和镜头表，核对关键动作是否遗漏。")
    plan = clip.get("motionPlan") or {}
    events = [e for e in _rows(plan.get("events")) if _time(e.get("startSec")) and _time(e.get("endSec"))
              and e["startSec"] <= b and e["endSec"] >= a]
    if len(events) > 1 and any(e["startSec"] < other["endSec"] and other["startSec"] < e["endSec"]
                               and e.get("actor") and e.get("actor") == other.get("actor")
                               for i, e in enumerate(events) for other in events[:i]):
        return dict(base, route="storyboard", action="该时段同一人物有重叠动作，先核对节拍与支点，再决定是否拆镜。")
    if plan.get("syncSec") is not None:
        return dict(base, route="reference", action="已绑定动作参考，先核对原片段的起势、落点和同步标记。")
    if kind not in _FIXES:
        return dict(base, route="inspect", action="回看该时段后再决定修法。")
    constraint = _FIXES[kind]
    if kind == "penetration" and any(e.get("support") == "seat" for e in events):
        constraint = "保持坐骨落在座面上，躯干从髋部倾斜，肩臂沿椅背前方移动。"
    return dict(base, route="retake", action="可只重拍本镜，保留上游和原片。",
                instruction=f"{a:g}–{b:g} 秒，{constraint}其余节拍、机位与对白沿用原设定。")


def guidance(clip, prior=None):
    """Non-executable UI hints. Model-provided suggestions are never executable instructions."""
    if not isinstance(clip, dict):
        return []
    out = []
    report = clip.get("visualReview") or {}
    audit = clip.get("motionAudit") or {}
    try:
        planned, candidate = audit.get("plannedCutSec"), audit.get("candidateSec")
        if _time(planned) and _time(candidate) and type(audit.get("offsetFrames")) is int and abs(audit["offsetFrames"]) > 2:
            offset = audit["offsetFrames"]
            out.append(dict(label="切点待核对", route="edit", startSec=min(planned, candidate),
                            endSec=max(planned, candidate),
                            action=f"候选切点比计划{'晚' if offset > 0 else '早'} {abs(offset)} 帧。先回看片段，再调整剪辑点。"))
        elif _time(planned) and audit.get("cuts") == []:
            out.append(dict(label="未定位到硬切", route="edit", action="请先检查两镜交界处是否采用连续运镜或柔和转场。"))
        if (clip.get("soundPlan") or {}).get("mode") == "native" and clip["soundPlan"].get("lines"):
            if any(r.get("hasAudioTrack") is False for r in _rows(clip.get("generationDetails"))):
                out.append(dict(label="缺少音轨", route="audio", action="保留画面，交给对白剪辑师单独补配音。"))
            else:
                for row in _rows(audit.get("dialogue")):
                    if row.get("signal") is False or row.get("matched") is False:
                        out.append(dict(label="对白待听验", route="audio", startSec=row["startSec"], endSec=row["endSec"],
                                        action="该时段接近静音或转写未匹配。先试听，必要时单独补配音。"))
        for index, issue in enumerate(report.get("findings") or []):
            if isinstance(issue, dict):
                out.append(_visual(clip, report, index, issue, prior or {}))
        if not out and (report.get("error") or report.get("verdict") == "unverified"):
            out.append(dict(label="抽检待核实", route="inspect", action="检查抽样帧和原片，暂不重拍。"))
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
        return [dict(label="抽检待核实", route="inspect", action="原版本核验记录不完整，请对照原片。")]
    return out


def selection(source, pointer):
    clip = source["value"]
    item = next((r for r in guidance(clip, source.get("repairCheck"))
                 if r["route"] == "retake" and r.get("index") == pointer["index"]), None)
    if pointer["report"] != "visualReview" or not item:
        raise ValueError("请选择同一镜头中有清晰时序证据的单项问题，先核对分镜、素材或旧版。")
    report = clip["visualReview"]
    issue = report["findings"][pointer["index"]]
    return dict(pointer, model=report["model"], sample=issue["sample"], category=issue.get("category") or "action",
                instruction=item["instruction"],
                motionKind=issue["kind"], interval=[item["startSec"], item["endSec"]], shotId=clip.get("shotId"),
                seconds=clip["seconds"])


def sample_positions(positions, seconds, interval):
    """Keep the two evidence times without adding samples or removing the opening/end."""
    if not interval or not seconds or len(positions) < 4:
        return positions
    keep = {positions[0], positions[-1]}
    for stamp in interval:
        if 0 <= stamp < seconds:
            keep.add(next((p for p in positions if round(p * seconds, 2) == stamp), stamp / seconds))
    while len(keep) < len(set(positions)):
        keep.add(max(set(positions) - keep, key=lambda p: (min(abs(p - q) for q in keep), p)))
    return tuple(sorted(keep))


def compare(finding, clip):
    # Rechecking an incomplete receipt must never discard a downloaded video.
    try:
        return _compare(finding, clip)
    except (ValueError, TypeError, AttributeError, KeyError, OverflowError):
        return "unverified"


def _compare(finding, clip):
    report = clip.get("visualReview") or {}
    if (report.get("model") != finding["model"] or report.get("error") or report.get("samplingIssues")
            or finding["shotId"] != clip.get("shotId") or finding["seconds"] != clip.get("seconds")
            or clip.get("shotIds") or not isinstance(report.get("findings"), list)):
        return "unverified"
    a, b = finding["interval"]
    for row in _rows(report["findings"]):
        if (report.get("verdict") == "reject" and row.get("kind") == finding["motionKind"]
                and (span := _window(clip, report, row))):
            if span[0] <= b and span[1] >= a:
                return "same_category"
    stamps = _times(report.get("samples"), clip["seconds"])
    if (not all(t in stamps for t in (a, b))
            or any(a < round(t, 2) <= b for t in motion_timeline.boundaries(clip))):
        return "unverified"
    if report.get("verdict") == "pass" and (not report["findings"] or advisory_pass(report)):
        return "sample_pass"
    return "needs_review" if report.get("verdict") in ("reject", "revise") else "unverified"
