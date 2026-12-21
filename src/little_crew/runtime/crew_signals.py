"""Local checks on direct workflow handoffs. No model calls or production side effects."""
from math import isfinite

PARTNERS = {
    "script.planning": ("script.draft", "script.final"),
    "script.final": ("script.planning",),
    "scene.image": ("art.bible", "script.final"),
    "character.anchor_set": ("art.bible", "script.final"),
    "prop.image": ("shot.list", "art.bible", "script.final"),
    "shot.list": ("script.final", "episode.plan"),
    "shot.image": ("shot.list", "character.anchor_set", "scene.image", "prop.image"),
    "shot.video": ("shot.image", "shot.list", "previs.layouts"),
    "continuity.report": ("shot.list", "shot.video"),
}


def _dict(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return value if isinstance(value, (list, tuple)) else ()


def _one(candidates, kinds, records, shot=None):
    for kind in kinds:
        options = [n for n in candidates if n["artifact"] == kind]
        if len(options) > 1 and shot:
            options = [n for n in options if _dict(records.get(n["id"], {}).get("value")).get("shotId") == shot]
        if len(options) == 1:
            return options[0]
    return None


def _detail(items):
    for item in _rows(items):
        text = item if isinstance(item, str) else _dict(item).get("problem") or _dict(item).get("reason")
        if isinstance(text, str) and text.strip():
            return text.strip()[:220]
    return "请查看原报告中的问题与依据。"


def _duration(value):
    return type(value) in (float, int) and 0 < value < 86400 and isfinite(value)


def detect(node, upstream, records):
    """Return (partner, trigger, evidence) only when the handoff can be identified."""
    record = records[node["id"]]
    kind = node["artifact"]
    value = _dict(record.get("value"))
    shot = value.get("shotId")
    ready = [n for n in upstream if records.get(n["id"], {}).get("status") == "ready"]
    trace = _dict(record.get("handoff"))
    if trace and trace.get("mode") in ("revision", "upload"):
        return
    if trace and trace.get("decision") == "check_node":
        return  # A local execution fault is not evidence against an upstream author.
    if record.get("status") in ("blocked", "failed") and trace.get("decision") == "waiting_input":
        failed = [n for n in upstream if n["id"] in trace["missing"] and
                  records.get(n["id"], {}).get("status") in ("failed", "blocked")]
        if len(failed) == 1:
            return failed[0], "failure", f'{node["title"]}等待{failed[0]["title"]}恢复，先核对该上游节点。'
        return
    if record.get("status") == "failed":
        missing = [n for n in upstream if n not in ready]
        pool = missing or upstream
        partner = pool[0] if len(pool) == 1 else _one(pool, PARTNERS.get(kind, ()), records, shot)
        if partner:
            return partner, "failure", f'{node["title"]}运行失败，请核对{partner["title"]}的输入与版本。' + str(record.get("error") or "")[:240]
        return
    if record.get("status") != "ready":
        return
    if kind == "shot.list":
        script = _one(ready, ("script.final",), records)
        if script:
            scenes = _rows(_dict(records[script["id"]].get("value")).get("scenes"))
            ids = [_dict(s).get("id") or _dict(s).get("sceneId") or _dict(s).get("scene_id") for s in scenes]
            if ids and all(isinstance(x, str) and x for x in ids):
                known = set(ids)
                unknown = sorted({s["sceneId"][:64] for s in _rows(value.get("shots"))
                                  if isinstance(_dict(s).get("sceneId"), str) and s["sceneId"] and s["sceneId"] not in known})
                if unknown:
                    return script, "scene-reference", "分镜引用了终稿中不存在的场次 " + "、".join(unknown[:5])
            fit = _dict(trace.get("productionFit"))
            if fit.get("pacing") and fit.get("advice"):
                return script, "pacing", "请核对分镜与终稿的时间分配。" + " ".join(fit["advice"][:2])
    if kind == "shot.video" and isinstance(shot, str) and shot:
        board = _one(ready, ("shot.list",), records)
        if board:
            rows = _rows(_dict(records[board["id"]].get("value")).get("shots"))
            ids = value.get("shotIds") or [shot]
            if not (isinstance(ids, list) and len(ids) in (1, 2) and ids[0] == shot
                    and all(isinstance(s, str) and s for s in ids) and len(set(ids)) == len(ids)):
                ids = []
            matched = [s for s in rows if _dict(s).get("shotId") in ids]
            durations = [s.get("durationSec") for s in matched]
            actual = value.get("seconds")
            if ids and [s["shotId"] for s in matched] == ids and all(map(_duration, durations)) and _duration(actual):
                planned = sum(durations)
                if abs(actual - planned) > max(.5, planned * .1):
                    names = "、".join(s[:64] for s in ids)
                    return board, "duration", f"镜头 {names} 的分镜时长为 {planned:g} 秒，视频记录为 {actual:g} 秒。"
    partner = _one(ready, PARTNERS.get(kind, ()), records, shot)
    if not partner and len(ready) == 1:
        partner = ready[0]
    if not partner:
        return
    if kind == "script.planning" and str(value.get("effectiveVerdict") or value.get("verdict")).lower() in (
            "revise", "reject", "escalate"):
        return partner, "script-review", "剧本审读提出修改意见。" + _detail(value.get("issues"))
    fit = _dict(trace.get("productionFit"))
    if kind == "script.final" and fit.get("pacing") and fit.get("advice"):
        return partner, "pacing", "请核对终稿篇幅。" + " ".join(fit["advice"][:2])
    if kind == "continuity.report" and value.get("performed") is True and _rows(value.get("issues")):
        return partner, "continuity", "连续性报告提示问题。" + _detail(value["issues"])
    for key, label in (("visualReview", "视觉检查"), ("consistencyReview", "一致性检查")):
        review = _dict(value.get(key))
        if review.get("verdict") in ("revise", "reject"):
            return partner, key, label + "建议返工。" + _detail(review.get("findings"))
