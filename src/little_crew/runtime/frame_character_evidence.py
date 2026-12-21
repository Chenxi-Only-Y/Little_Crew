"""Character continuity from named visual references. Never infer a hidden feature."""
from __future__ import annotations

VERSION = "character-check/v1"
INVALID_FEATURES = "特征名称或列表无效"
CONFLICTING_FEATURES = "同一特征同时标记相符和有差异"
# Relative weights within one track, renormalized over visible observations only.
IDENTITY = {"outline": 25, "spacing": 25, "features": 20, "build": 15, "mark": 10}
LOOK = {"hair": 30, "clothes": 50, "state": 20}
STYLE = {"lines": 35, "paint": 35, "render": 30}
LABELS = dict(outline="脸型", spacing="五官比例", features="眉眼鼻唇", build="体型", mark="固定标记",
              hair="发型发色", clothes="服饰", state="剧情状态", lines="线条", paint="上色", render="渲染")
VIEWS = {"front": "正脸", "side": "侧脸", "back": "背影", "far": "远景",
         "partial": "局部可见", "hidden": "不可见", "absent": "未出现"}
FACE = {"outline", "spacing", "features"}


def targets(contract):
    result = {}
    for ref, role in enumerate(contract["references"], 2):
        if isinstance(role, str) and role.startswith("人物「") and role.endswith("」") and role[3:-1].strip():
            result.setdefault(role[3:-1], []).append(ref)
    return result


def instructions(contract):
    if not contract.get("characterCheck"):
        return ""
    return ('顶层 continuity={"actors":[{"name":"绑定名","ref":2,"view":"front","same":[],"diff":[],"note":"可见依据"}],'
            '"style":{"same":[],"diff":[],"note":"可见依据"}}。每位绑定人物一项，ref 选对应图号。'
            'view 选 front/side/back/far/partial/hidden/absent。按剧情比较，可见相符填 same、偏差填 diff，'
            '仅填英文键。侧脸省略spacing，远景背影不推断五官。看不清省略。身份 outline脸型 spacing五官比例 features眉眼鼻唇 build体型 mark固定标记；'
            '造型 hair发型发色 clothes服饰 state剧情状态；style 用 lines线条 paint上色 render渲染。'
            '指定变化算相符。对侧脸优先看可见轮廓、眉鼻唇与体型。衣着差异不算换人。差异分别列 identity/wardrobe/style 问题，subject 用绑定名。')


class EvidenceError(ValueError):
    """Only fixed strings from this module are shown to the user."""


def normalize_codes(row, *, style=False):
    """Only rewrite unambiguous display labels at ingress. Replay reads stored codes verbatim."""
    allowed = STYLE if style else {**IDENTITY, **LOOK}
    aliases = {alias: key for key in allowed for alias in (key, LABELS[key], key + LABELS[key])}
    for field in ("same", "diff"):
        values = row.get(field)
        if isinstance(values, list) and len(values) <= len(allowed):
            row[field] = [aliases.get("".join(v.lower().split()), v) if isinstance(v, str) else v
                          for v in values]
    if not style and isinstance(row.get("view"), str):
        view = row["view"].strip().lower()
        row["view"] = {label: code for code, label in VIEWS.items()}.get(view, view)
    return row


def _read(row, allowed):
    if not isinstance(row, dict):
        raise EvidenceError("缺少分项对照")
    same, diff = row.get("same"), row.get("diff")
    for values in (same, diff):
        if (not isinstance(values, list) or len(values) > len(allowed)
                or any(not isinstance(k, str) or k not in allowed for k in values)
                or len(set(values)) != len(values)):
            raise EvidenceError(INVALID_FEATURES)
    note = row.get("note")
    if not isinstance(note, str) or not note.strip() or len(note) > 300:
        raise EvidenceError("缺少可见依据或说明过长")
    if set(same).intersection(diff):
        raise EvidenceError(CONFLICTING_FEATURES)
    return set(same), set(diff), note.strip()


def _track(weights, same, diff, enough=True):
    visible = [k for k in weights if k in same or k in diff]
    total = sum(weights[k] for k in visible)
    points = sum(weights[k] for k in visible if k in same)
    return dict(score=round(points * 100 / total) if total and enough else None,
                same=[LABELS[k] for k in visible if k in same], diff=[LABELS[k] for k in visible if k in diff])


def _compare(report, contract):
    """Rebuild the scores on replay. Provider-supplied scores have no authority."""
    expected = targets(contract)
    raw = report.get("continuity")
    rows = raw.get("actors") if isinstance(raw, dict) else None
    if (contract.get("characterCheck") != VERSION or not expected or not isinstance(rows, list)
            or len(rows) != len(expected)):
        raise EvidenceError("人物对照缺失或数量与绑定不符")
    refs = {i: name for name, indices in expected.items() for i in indices}
    findings = report["findings"]
    # A malformed feature list must never hide a wrong binding on this or another actor.
    names = set()
    for row in rows:
        ref = row.get("ref") if isinstance(row, dict) else None
        name = refs.get(ref) if type(ref) is int else None
        if not name or row.get("name") != name or name in names:
            raise EvidenceError("人物参考图错配或重复")
        names.add(name)
    actors = {}
    hold = []
    for row in rows:
        same, diff, note = _read(row, IDENTITY | LOOK)
        ref, view = row.get("ref"), row.get("view")
        name = refs[ref]
        if not isinstance(view, str) or view not in VIEWS:
            raise EvidenceError("人物可见角度无效")
        visible = same | diff
        if ((view in ("back", "far") and visible & FACE) or (view in ("hidden", "absent") and visible)
                or (view == "side" and "spacing" in visible)):
            raise EvidenceError("人物角度与可见特征矛盾")
        # Two independent cues, with at least one facial cue or a permanent mark.
        cues = visible & IDENTITY.keys()
        enough = len(cues) >= 2 and bool(cues & (FACE | {"mark"}))
        identity = _track(IDENTITY, same, diff, enough)
        wardrobe = _track(LOOK, same, diff)
        issues = [f for f in findings if f.get("subject") == name]
        id_rows = [f for f in issues if f.get("checkId") == "identity"]
        missing = any(f.get("fault") == "missing" for f in id_rows)
        if (view == "absent") != missing:
            hold.append(name+"的出场记录与缺失意见不符")
        if not enough and view != "absent":
            hold.append(name+"的可见身份特征不足")
        if (len(diff & IDENTITY.keys()) >= 2 and not any(
                f.get("severity") == "major" or f.get("impact") in ("S0", "S1") for f in id_rows)):
            hold.append(name+"的多项身份差异与轻微意见不符")
        if any(f.get("fault") == "wrong_identity" for f in id_rows) and len(diff & IDENTITY.keys()) < 2:
            hold.append(name+"的换人判断缺少两项独立差异")
        for key, track in (("identity", identity), ("wardrobe", wardrobe)):
            found = any(f.get("checkId") == key and (key != "identity" or f.get("fault") not in ("missing", "extra"))
                        for f in issues)
            if found != bool(track["diff"]):
                hold.append(name+("的身份" if key == "identity" else "的造型")+"与审片意见不符")
        if wardrobe["score"] is None and "wardrobe" in contract["scoring"]["required"]:
            hold.append(name+"缺少必查造型证据")
        actors[name] = dict(name=name, ref=ref, view=VIEWS[view], identity=identity, wardrobe=wardrobe, note=note)
    for f in findings:
        if f.get("fault") == "wrong_identity" and f.get("checkId") != "identity":
            hold.append("换人意见未关联身份特征")
        if (f.get("checkId") in ("identity", "wardrobe") and (not isinstance(f.get("subject"), str) or f.get("subject") not in expected)
                and f.get("fault") != "extra"):
            hold.append("人物意见与参考图未对应")
    same, diff, note = _read(raw.get("style"), STYLE)
    style = dict(_track(STYLE, same, diff), note=note)
    if bool(diff) != any(f.get("checkId") == "style" for f in findings):
        hold.append("画风对照与审片意见不符")
    if style["score"] is None and "style" in contract["scoring"]["required"]:
        hold.append("缺少必查画风证据")
    return dict(version=VERSION, actors=list(actors.values()), style=style, hold=list(dict.fromkeys(hold)))


def compare(report, contract):
    try:
        return _compare(report, contract)
    except EvidenceError as exc:
        return dict(version=VERSION, actors=[], hold=[str(exc)])


def independent_issue(first, second, contract, finding):
    """Do not authorize an identity correction from different reference views or unrelated defects."""
    if not contract.get("characterCheck") or finding.get("checkId") != "identity" or finding.get("fault") in ("missing", "extra"):
        return ""
    def cues(report):
        for row in report["continuity"]["actors"]:
            if row["ref"] in targets(contract)[finding["subject"]]:
                return row["ref"], set(row["diff"]) & IDENTITY.keys()
    a, x = cues(first)
    b, y = cues(second)
    required = 2 if finding.get("fault") == "wrong_identity" else 1
    if a != b or len(x & y) < required:
        return "两次审片的身份参考或差异特征不一致"
    return ""
