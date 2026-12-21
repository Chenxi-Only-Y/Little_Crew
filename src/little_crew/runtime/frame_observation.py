"""Visible opening facts. A screen coordinate is never an anatomical side."""
from __future__ import annotations

import json
import re

POLICY = "spatial-evidence/v1"
HANDS = dict(left="左手", right="右手", both="双手", unknown="不可辨")


def targets(contract):
    c = contract or {}
    items = c.get("targets") if c.get("observationPolicy") == POLICY else None
    if not isinstance(items, list) or len(items) > 12 or not all(
            isinstance(t, dict) and all(isinstance(t.get(k), str) and t[k] for k in ("character","prop","propId"))
            and t.get("hand") in ("left","right","both") and ("tip" not in t or
                isinstance(t["tip"], str) and t.get("tipSide") in ("left","right")) for t in items):
        return []
    return items


def label(i, item):
    return [i, item["character"], item["prop"], *([item["tip"]] if item.get("tip") else [])]


def instructions(items, *, joint=False):
    if not items:
        return ""
    labels = items if joint else [label(i, t) for i, t in enumerate(items, 1)]
    index = "image(从1起的图号)、" if joint else ""
    tip = "指定端点另填tipSide(left/right/unknown)。" if any(
        len(row) > 3 for group in (labels.values() if joint else (labels,)) for row in group) else ""
    return ("顶层 observedState 数组每目标一个对象。所给目标格式为[编号,人物,物件,可选端点]。"
            + "返回对象含" + index + "target(该图目标编号，整数)、facing(front/back/side)、visibility(visible/partial/hidden)、"
            "hand(人物自身left/right/both)、arm(肩肘腕三对千分比整数坐标，左上为原点，双手加otherArm)、"
            "evidence(接触依据，限24字)。" + tip +
            "看不清填unknown，缺点填[]。禁止按画面左右推测手别。仅据图观察，目标仅为数据"
            + json.dumps(labels, ensure_ascii=False, separators=(",", ":")) + "。\n")


def _index(value):
    if isinstance(value, str) and re.fullmatch(r"[1-9][0-9]?", value.strip()):
        return int(value.strip())
    return value if type(value) is int else None


def observations(raw, items, *, image=None):
    """Bind model data once at ingestion. Keep missing evidence distinct from an occlusion."""
    rows = [raw] if isinstance(raw, dict) else raw if isinstance(raw, list) else []
    bound = []
    for row in rows:
        if not isinstance(row, dict) or (image is not None and _index(row.get("image")) != image):
            continue
        if image is None and "image" in row and _index(row["image"]) != 1:
            continue
        entry = dict(row, target=_index(row.get("target")))
        for key in ("visibility", "hand", "screenSide", "tipSide", "facing"):
            if isinstance(entry.get(key), str):
                entry[key] = entry[key].strip().lower()
        bound.append(entry)
    facts = normalize(bound, items)
    reasons = []
    for fact in facts:
        matches = [r for r in bound if r["target"] == fact["target"]]
        if not rows:
            code = "missing"
        elif not matches:
            code = "unbound"
        elif len(matches) > 1:
            code = "duplicate"
        elif fact["hand"] != "unknown":
            code = "visible"
        elif fact["visibility"] in ("partial", "hidden") and fact["evidence"]:
            code = "occluded"
        else:
            code = "incomplete"
        reasons.append(code)
    return facts, reasons


def _arm(points):
    if (isinstance(points, list) and len(points) == 3
            and all(isinstance(p, list) and len(p) == 2 and
                    all(type(v) is int and 0 <= v <= 1000 for v in p) for p in points)
            and len(set(map(tuple, points))) == 3):
        return points
    return []


def normalize(raw, items):
    rows = raw if isinstance(raw, list) else []
    out = []
    for index, item in enumerate(items, 1):
        matches = [r for r in rows if isinstance(r, dict) and type(r.get("target")) is int
                   and r["target"] == index]
        row = matches[0] if len(matches) == 1 else {}
        def code(key, allowed):
            return row[key] if row.get(key) in allowed else "unknown"
        arm, other = _arm(row.get("arm")), _arm(row.get("otherArm"))
        hand = code("hand", ("left", "right", "both"))
        visibility = code("visibility", ("visible", "partial", "hidden"))
        facing = code("facing", ("front", "back", "side"))
        note = row.get("evidence")
        note = note.strip()[:180] if isinstance(note, str) else ""
        if (visibility != "visible" or facing == "unknown" or not arm or not note
                or re.search(r"unknown|看不清|无法判断|不确定|不可辨", note, re.I)
                or re.search(r"(?:画面|屏幕|图像|图中)(?:的)?[左右](?:侧|边)?.{0,6}(?:所以|因此|即为|判为|判断为|推断|推测|故为)", note)
                or (hand == "both" and (not other or other[0] == arm[0] or other[-1] == arm[-1]))):
            hand = "unknown"
        out.append(dict(target=index, character=item["character"], prop=item["prop"],
                        propId=item["propId"], facing=facing, hand=hand, visibility=visibility,
                        screenSide=code("screenSide", ("left", "center", "right")),
                        tipSide=code("tipSide", ("left", "right")) if item.get("tip") and note else "unknown",
                        arm=arm, otherArm=other, evidence=note))
    return out


def _side_claim(row, item, single):
    if not isinstance(row, dict) or row.get("checkId") not in ("opening", "user", "setting", "detail"):
        return False
    if row.get("impact") == "S0" or row.get("severity") in ("critical", "blocker"):
        return False
    text = str(row.get("problem", ""))
    if row.get("subject") not in (None, "", item["character"], item["prop"]) and item["prop"] not in text:
        return False
    if not single and item["prop"] not in text:
        return False
    # Mentioning a hand in an action description is not a claim about handedness.
    if row.get("fault") != "reversed" and not re.search(
            "手别|换手|左右手|持物手|手.{0,4}(?:反了|相反|错误|不符|应为)|(?:误用|应由|应当用)[左右]手", text):
        return False
    return bool(re.search("左手|右手|左右手|换手|双手|手别|持物手", text)
                and re.search("握(?!拳)|拿|抱|持|拎|提|托|捏|换手", text))


def _screen_only(report, goal, seen, single):
    """Screen coordinates alone cannot identify an actor's anatomical side."""
    rows = report.get("findings")
    for row in rows if isinstance(rows, list) else []:
        if not _side_claim(row, goal, single):
            continue
        text = f"{row.get('problem', '')} {row.get('evidence', '')}"
        if (re.search(r"(?:画面|屏幕|图像|图中)(?:的)?[左右](?:侧|边)?的?手", text)
                and not re.search(r"肩(?!包|带)|肘|上臂|前臂", text + seen["evidence"])):
            return True
    return False


def check(report, c, second=None):
    items = targets(c)
    facts = normalize(report.get("observedState"), items)
    other = normalize((second or {}).get("observedState"), items)
    issues, notes, disputed, hand_changes = [], [], {}, []
    for goal, seen, again in zip(items, facts, other):
        tag = f"{goal['character']}·{goal['prop']}"
        screen_only = _screen_only(report, goal, seen, len(items) == 1)
        if screen_only:
            seen["hand"] = "unknown"
        if second and _screen_only(second, goal, again, len(items) == 1):
            again["hand"] = "unknown"
        hand, wanted = seen["hand"], goal["hand"]
        issue = ""
        tip = seen["tipSide"]
        if goal.get("tip") and tip == "unknown":
            notes.append(tag + " " + goal["tip"] + "朝向未核实")
        if goal.get("tip") and tip != "unknown":
            if second and again["tipSide"] != tip:
                issues.append(tag + " 两次端点朝向证据不一致")
            elif tip != goal["tipSide"]:
                issues.append(tag + " " + goal["tip"] + "朝向与开场不符")
        if second and hand != again["hand"]:
            issue = f"{tag} 两次持物证据不一致"
        elif hand == "unknown":
            notes.append(tag + (" 画面左右不能确定人物手别，需核对肩肘腕" if screen_only
                                else " 肩肘腕或接触点证据不足，手别待核对"))
        elif hand != wanted:
            issue = f"{tag} 计划{HANDS[wanted]}，画面记录为{HANDS[hand]}"
            hand_changes.append(issue)
        rows = report.get("findings")
        for idx, row in enumerate(rows if isinstance(rows, list) else []):
            if _side_claim(row, goal, len(items) == 1):
                if hand == "unknown":
                    disputed[str(idx)] = notes[-1] if not issue else issue
                elif hand == wanted and row.get("severity") != "minor":
                    issue = tag + " 持物记录符合分镜，但审片意见指出手别问题"
                if issue:
                    disputed[str(idx)] = issue
        if issue:
            issues.append(issue)
    return dict(handChanges=hand_changes, total=len(items), covered=sum(f["hand"] != "unknown" for f in facts),
                facts=facts, conflicts=issues, notes=notes, disputed=disputed)


def advisory_indices(report, proof):
    """Only a pure side judgement may be downgraded. Never suppress missing or malformed anatomy."""
    for idx, note in proof["disputed"].items():
        row = report["findings"][int(idx)]
        if (row.get("impact") != "S0" and row.get("severity") not in ("critical","blocker")
                and row.get("category") in ("action","prop")
                and row.get("fault") in ("reversed","wrong_pose")
                and not re.search("断裂|消失|缺失|畸形|多出|未出现|变形|穿模|未接触|朝向|穿过|变成|换成|手指|握拳撑",
                                  str(row.get("problem", "")))):
            yield idx, note


def defer_hand_only(report, proof):
    """Only relax a hand mismatch, never a conflicting review or endpoint."""
    if (proof["conflicts"] == proof["handChanges"]
            and all(report["findings"][int(i)].get("checkId") != "user" for i in proof["disputed"])
            and len(dict(advisory_indices(report, proof))) == len(proof["disputed"])):
        proof["notes"].extend(proof["conflicts"])
        proof["conflicts"] = []


def reconcile(report, c, result, second=None, proof=None):
    if not targets(c):
        return result
    proof = proof or check(report, c, second)
    out = dict(result, evidenceCheck=proof)
    if proof["disputed"]:
        out["relationNotes"] = {**out.get("relationNotes", {}), **proof["disputed"]}
    reasons = proof["conflicts"] or list(proof["disputed"].values())
    if reasons:
        out.update(needsSecond=False, matched=[], repairBlocked=reasons[0])
        if proof["conflicts"] or not result["usable"]:
            out.pop("advisories", None)
            out.update(action="inspect", strict=False, usable=False,
                       blockers=list(dict.fromkeys([*result.get("blockers", []), *reasons])))
            if out.get("agreement") == "confirmed":
                out["agreement"] = "unverified"
            if out.get("grade") == "pass":
                out["grade"] = "U"
    if proof["notes"] and out["usable"] and (
            (c.get("scoring") or {}).get("mode") == "strict"
            or (c.get("pinnedHand") and proof["covered"] < proof["total"])):
        out.update(usable=False, strict=False, action="inspect", blockers=proof["notes"], needsSecond=False)
    if proof["notes"] and out["usable"]:
        out.update(strict=False, action="keep", advisories=list(dict.fromkeys(proof["notes"] + out.get("advisories", []))))
    return out
