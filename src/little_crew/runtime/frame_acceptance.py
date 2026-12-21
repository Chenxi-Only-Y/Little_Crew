"""Per-shot review policy. No I/O, no delivery or billing authority."""
from hashlib import sha256
import json
import re

from little_crew.runtime import frame_character_evidence, frame_release, frame_scoring
from little_crew.runtime.frame_direction import inspection_scope
from little_crew.runtime.frame_quality import grade_frame

POLICY = "frame/v1"
SECOND = "mimo-v2.6-flash"
ORDER = ["用户明确要求", "开场状态与剧情", "身份与连续性", "镜头语言", "参考图可变细节"]
CHECKS = {
    "user": "本镜明确要求", "opening": "开场动作与持物", "identity": "人物身份",
    "setting": "场地结构与固定道具", "wardrobe": "发型、服装与持续状态",
    "camera": "景别与机位", "anatomy": "可见肢体结构", "detail": "非关键纹样、反光与细节",
}
FAULTS = ("missing", "extra", "wrong_identity", "distorted", "wrong_color", "wrong_shape",
          "reversed", "looking_at_camera", "behind", "on", "off", "wrong_pose", "too_wide", "too_tight")


def contract(shot, decision, instructions="", bindings=(), *, mode=None, explicit="", visible_only=False, correction=None):
    """Describe the first instant only. Never import a previous opinion into the contract."""
    checks = dict(CHECKS, style="画风与渲染质感", light="本镜时段与布光")
    if decision.get("eyeline"):
        checks["gaze"] = "头部、视线与目标方位"
    if (decision.get("layout") or {}).get("kind") == "overlap":
        checks["occlusion"] = "指定的前后遮挡与轮廓连续性"
    if decision.get("placements"):
        checks["setting"] = "指定物件、可见边界与人物站位"
    if decision.get("viewpoint") in ("pov", "over_shoulder") and decision.get("eyeline"):
        checks["gaze"] = "可见的观察方向与视野"
    if decision.get("light"):
        checks["light"] = "指定光源开关"
    body = dict(version=POLICY, shotId=shot.get("shotId") or shot.get("id"),
                size=shot.get("shotSize"), opening=(shot.get("direction") or {}).get("startState") or shot.get("openingState"),
                cast=shot.get("characters") or [], direction=decision, priority=ORDER, checks=checks,
                visibility=inspection_scope(shot, decision), references=list(bindings),
                user=instructions[:3500])
    layout = decision.get("layout") or {}
    if layout.get("kind") == "standing" and layout.get("mode") == "guide":
        # A one-actor layout by itself is not an instruction to remove background extras.
        subject = re.escape(str(layout.get("subject") or ""))
        only = re.compile(
            rf"(?:只有|仅有|只允许|仅允许)(?:{subject}|他|她|主角)?(?:一人|一个人)(?:出镜|入镜|出现)|"
            r"单人出镜|禁止路人入镜|不允许其他人出镜|画面中仅一人")
        text = "。".join((instructions, explicit or "", str(body["opening"] or "")))
        solo = any(only.search(phrase) and not re.search("不要求|不必|无需|不限制|取消|并非|不是|不止", phrase)
                   for phrase in re.split("[，。；,;\n]", text))
        body["direction"] = {**decision, "layout": {**layout, "spaceCheck": "single/v1", "solo": solo}}
    direction = shot.get("direction") or {}
    if direction.get("startHoldings"):
        body["requiredHoldings"] = True
    if state := shot.get("continuityState"):
        # Only opening facts enter inspection. Never leak planned end actions.
        body["observationPolicy"] = "spatial-evidence/v1"
        from little_crew.runtime.frame_state import opening_targets
        body["targets"] = opening_targets(state["start"])
    body["scoring"] = frame_scoring.profile(shot, checks, instructions, mode=mode, explicit=explicit)
    if visible_only and mode == "production":
        body["releasePolicy"] = frame_release.VERSION
        pinned = frame_scoring.pinned_checks(checks, explicit, mode)
        if decision.get("strictFraming"):
            pinned.add("camera")
        body["pinnedChecks"] = sorted(pinned)
        if any(side in instructions or side in explicit for side in ("左手", "右手", "双手")):
            body["pinnedHand"] = True
    if mode and frame_character_evidence.targets(body):
        body["characterCheck"] = frame_character_evidence.VERSION
    if decision.get("strictFraming"):
        body["scoring"]["required"] = sorted(set(body["scoring"]["required"]) | {"camera"})
    if correction:
        body["identityCorrection"] = correction
    body["hash"] = sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return body


STILL_RULE = "只核对可见位置和接触点，指尖有间隙不算触碰。运动方向、速度与先后顺序留待视频核对。"


def review_brief(c, shot, labels, *, style="", blocking=(), match_light=False, explicit=None, shared=""):
    """One view of the original brief. Exclude generator instructions, repair text and scores."""
    from little_crew.agent.shot_direction import holding_caption
    from little_crew.ir.shot_lexicon import angle_prompt, shot_size_prompt
    from little_crew.runtime.frame_direction import opening_description
    from little_crew.runtime.frame_facts import select
    from little_crew.runtime.prompt_compiler import SHARED, compact_composition

    decision, spec = c["direction"], c["scoring"]
    direction = shot.get("direction") or {}
    angle = decision.get("viewpoint") or shot.get("cameraAngle")
    explicit = c["user"] if explicit is None else explicit
    opening = ["首帧状态：" + c["opening"]] if c["opening"] else []
    opening, visible, shared, _ = select(shot, [explicit], opening, shot.get("continuityFacts") or [],
                                         shared, [], SHARED, [])
    # Visibility already specifies the crop. The full lexicon may suggest a conflicting boundary.
    size = shot_size_prompt(c["size"], language="zh").split("，", 1)[0] if c["size"] else ""
    required = "、".join(spec["required"])
    focus = ("严格核对全部可见要求。" if spec["mode"] == "strict" else
             "先判断是否影响叙事和剪辑。非必需的取景、遮挡范围和细节偏差记轻微，正常透视与自然遮挡不扣分。")
    references = "、".join(f"图{i+2}={role}" for i, role in enumerate(labels))
    rows = [
        f"逐镜验收 {POLICY}。只评图1开场，逐项报告可见证据，不给分。{focus}", STILL_RULE,
        f"必查 {required}。明确要求不符标 user，关键项看不清标 uncertain。身份错、严重崩坏或剧情错误不可略过。",
        "检查项：" + "、".join(k + "=" + v for k, v in c["checks"].items()),
        "用户要求：" + explicit if explicit else "", shared,
        *opening, opening_description(shot),
        "持物：" + holding_caption(direction["startHoldings"]) if direction.get("startHoldings") else "",
        "、".join(c["cast"]), *visible,
        *blocking, style,
        size if decision.get("viewpoint") != "pov" else ("观察目标景别：" + size if size else ""),
        angle_prompt(angle, language="zh", direction=direction) if angle and not blocking else "",
        f"焦距 {int(shot['lensMm'])}mm" if shot.get("lensMm") and not blocking else "",
        compact_composition(decision, None, c["opening"] or ""),
        "以明确布局为准，参考图冲突单列。墙面方位随机位投影，左右手按人物自身判断，勿仅凭画面左右判反。"
        if c.get("releasePolicy") in (frame_release.SPATIAL_VERSION, frame_release.VERSION) else "",
        c["visibility"],
        "用户图1对应图2。按参考用途核对可见差异，标出图号和部位。" + references if references else "",
        "同一时段沿用环境光，明确换光优先。" if match_light else "",
    ]
    return "\n".join(dict.fromkeys(x.strip() for x in rows if x and x.strip()))


def brief(c):
    required = "、".join(c["checks"][k] for k in c.get("scoring", {}).get("required", []) if k in c["checks"])
    focus = ("必查项：" + required + "。用户明确指定的要求未满足时标 user。只报告证据，不给总分。") if required else ""
    return ("逐镜验收 " + c["version"] + "。冲突时优先级从高到低：" + " > ".join(c["priority"]) +
            "。只判断开场瞬间，不提前要求后续动作。参考图仅锁定对应主体，轻微遮挡、合理裁切、"
            "指定换装或换光不扣分。画外细节免查，明确必见却无法核实的关键项标 uncertain。"
            + STILL_RULE + focus + c["visibility"] + "\n本镜开场：" + str(c["opening"] or "按分镜") +
            "\n" + c["direction"].get("composition", "") + "\n检查项：" +
            "、".join(k + "=" + v for k, v in c["checks"].items()) + "\n")


def schema():
    return ("每条问题附 checkId（上表英文）、subject（人物原名或物件原名）、"
            "fault（选 " + "/".join(FAULTS) + "，不适用填 other）、"
            "visibility（visible/partial/hidden/unknown）及 impact。impact 分级为 S0 主体缺失、换人或严重崩坏，"
            "S1 明显违反叙事或硬约束，二者 severity=major。S2 不影响剧情的细微差异、S3 可选美术建议均为 minor。"
            "U 关键证据不足，severity=uncertain。每条附 area（画面位置或可见部位）和 evidence（可见依据），不推断遮挡处。")


def annotate(item, raw):
    for k in ("checkId", "subject", "fault", "visibility", "impact", "area", "evidence", "lowestVisible"):
        v = raw.get(k)
        if isinstance(v, str) and v.strip():
            item[k] = v.strip()[:64]
    if impact := item.get("impact"):
        # Some providers echo the description next to the code.
        if match := re.fullmatch(r"(S[0-3]|U)(?:[ ：:·-].*)?", impact):
            item["impact"] = match[1]
    if str(raw.get("severity")).lower() in ("blocker", "critical"):
        item["impact"] = "S0"


_FEET = r"鞋(?:面|子|底|尖)?|脚尖|脚部|双脚|足部|脚踝"
_HANDS = r"双手|两手|左手|右手|手部|手指|手掌|手腕"
_LEGS = r"裤装|长裤|裤腿|双腿|膝盖|膝部"
_VISIBILITY = r"必须|务必|特写|入镜|可见|看清|露出|展示|拍到|画内|全身|同框|完整呈现|看到|入画"


def cropped_observation(row, c):
    """Only an absence of evidence below the intended crop, never a visible error."""
    if (row.get("sample") != "待审镜头首帧" or row.get("visibility") != "hidden"
            or row.get("severity") not in ("major", "minor", "uncertain")
            or row.get("impact") == "S0" or row.get("category") in ("story", "prop", "identity")
            or row.get("checkId") not in ("wardrobe", "opening", "detail", "anatomy")):
        return False
    problem = row.get("problem")
    if not isinstance(problem, str) or not re.search("画外|裁切|截在|镜外|未入镜|未出现|不可见|看不到|无法看|未拍到|无法核", problem):
        return False
    if re.search("畸形|多指|断裂|错位|反向|多出|变形|崩坏|缺失|错误|不一致|颠倒|互换|道具|拿着|握着|持有|偏紧|偏宽|不符|画反|相反|多余|颜色变|缺少|断指", problem):
        return False
    size = c.get("size")
    allowed = [_FEET] if size in ("medium", "medium_full") else []
    if size in ("close", "medium_close", "extreme_close"):
        allowed = [_FEET, _HANDS, _LEGS]
    parts = [part for part in (_FEET, _HANDS, _LEGS) if re.search(part, problem)]
    if not parts or any(part not in allowed for part in parts):
        return False
    text = str(c.get("user") or "") + "。" + str(c.get("opening") or "")
    if _HANDS in parts and (c.get("requiredHoldings") or re.search("持物|拿着|握着|手持|手中|捧着|手里", text)):
        return False
    if re.search("全身入镜|全身可见|从头到脚|拍全身", text):
        return False
    for phrase in re.split(r"[，,。；;\n]", text):
        if re.search(_VISIBILITY, phrase) and any(re.search(part, phrase) for part in parts):
            return False
    return True


def separate_crops(report, c):
    """Keep the original opinion as evidence, outside repairable findings. Never award a pass."""
    if (not c or c.get("version") != POLICY or report.get("verdict") != "revise"
            or report.get("error") or report.get("samplingIssues")):
        return report
    rows = report.get("findings")
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        return report
    kept, cropped = [], []
    for row in rows:
        (cropped if cropped_observation(row, c) else kept).append(row)
    if not cropped:
        return report
    return {**report, "findings": kept, "cropObservations": cropped}


def _level(row, c):
    severity = row.get("severity")
    if severity in ("blocker", "critical") or row.get("impact") == "S0":
        return "S0"
    if cropped_observation(row, c):
        return "S3"
    if (severity not in ("major", "minor") or row.get("visibility") in ("hidden", "unknown")
            or row.get("sample") != "待审镜头首帧" or row.get("checkId") not in c["checks"]):
        return "U"
    impact = row.get("impact")
    if impact == "U":
        return "U"
    if severity == "major" or impact == "S1":
        return "S1"
    if (c.get("scoring") and row["checkId"] == "identity" and impact in ("S2", "S3")
            and row.get("fault") in ("wrong_shape", "wrong_color", "other") and row.get("visibility") == "visible"):
        return impact
    if (c.get("scoring") and row["checkId"] == "light" and not c["direction"].get("light")
            and impact in ("S2", "S3") and row.get("visibility") == "visible"):
        return impact
    if ((c.get("scoring") or {}).get("version") == frame_scoring.PRODUCTION_VERSION
            and row["checkId"] == "opening" and row.get("category") in ("action", "other")
            and row.get("fault") in ("wrong_pose", "other") and row.get("visibility") == "visible"
            and impact in ("S2", "S3")):
        return impact
    if row["checkId"] in ("user", "opening", "identity", "gaze", "light", "anatomy") or row.get("category") == "story":
        return "U"
    if impact in ("S2", "S3") and row.get("visibility") in ("visible", "partial"):
        return impact
    return "U"


def evidence_issue(report, c):
    """Recompute from stored observations, including when replaying an older review."""
    rows = report.get("findings")
    if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
        return "抽检记录不完整"
    if not isinstance(c.get("direction"), dict):
        return "缺少镜头依据"
    layout = c["direction"].get("layout") or {}
    if not isinstance(layout, dict):
        return "构图依据无效"
    if c.get("characterCheck"):
        comparison = frame_character_evidence.compare(report, c)
        if comparison["hold"]:
            return "、".join(comparison["hold"])
    if "pixelGeometry" in report:
        from little_crew.runtime.frame_lines import conflict as line_conflict
        metadata = report.get("inputs")
        inputs = metadata.get("images") if isinstance(metadata, dict) else None
        if metadata is not None and (not isinstance(inputs, list) or not inputs or not isinstance(inputs[0], dict)
                                     or not isinstance(inputs[0].get("sha256"), str) or not inputs[0]["sha256"]):
            return "缺少首帧测量对应的图片指纹"
        digest = inputs[0].get("sha256") if inputs and isinstance(inputs[0], dict) else None
        geom = report.get("geometry")
        if issue := line_conflict(report["pixelGeometry"], layout, geom if isinstance(geom,dict) else {}, digest):
            return issue
    if "localGeometry" in report:
        from little_crew.runtime.frame_landmarks import conflict
        if issue := conflict(report, layout):
            return issue
    if layout.get("mode") == "guide" or layout.get("kind") == "overlap":
        from little_crew.runtime.frame_layout import measure
        observed = measure(layout, report.get("geometry"), rows)
        if not observed or observed["state"] == "unknown":
            return "构图证据不足"
        if observed["state"] == "conflict":
            return "构图记录与意见矛盾，" + observed["summary"]
    opposites = {"too_wide":"too_tight", "on":"off", "missing":"extra"}
    opposites.update({v:k for k,v in opposites.items()})
    faults = set()
    for row in rows:
        key = tuple(str(row.get(k) or "") for k in ("sample", "subject", "checkId"))
        fault = str(row.get("fault") or "")
        if key[1] and (key, opposites.get(fault)) in faults:
            return "同一主体收到相反的修改意见"
        faults.add((key, fault))
    return ""


def _pair(a, b):
    """Two generic 'revise' verdicts are not agreement."""
    if (not a.get("subject") or a.get("fault") not in FAULTS or not a.get("category")
            or any(x.get("visibility") != "visible" or x.get("severity") != "major"
                   for x in (a, b))):
        return False
    if any(a.get(k) != b.get(k) for k in ("sample", "checkId", "subject", "fault", "category")):
        return False
    x, y = a.get("region"), b.get("region")
    if bool(x) != bool(y):
        return False
    if x and y:
        from little_crew.runtime.frame_finish import validate_region
        try:
            validate_region(x)
            validate_region(y)
        except ValueError:
            return False
        return all(min(x[i+2], y[i+2]) > max(x[i], y[i]) for i in (0, 1))
    return a["fault"] not in ("distorted", "wrong_color", "wrong_shape", "missing", "extra", "wrong_pose")


def _inspect(report, c):
    rows = report.get("findings")
    cropped = report.get("cropObservations")
    crop_only = (report.get("verdict") == "revise" and rows == [] and isinstance(cropped, list) and bool(cropped)
                 and all(isinstance(row, dict) and cropped_observation(row, c) for row in cropped))
    if (c.get("version") != POLICY or not isinstance(c.get("checks"), dict) or not isinstance(rows, list) or any(not isinstance(x, dict) for x in rows)
            or report.get("samplingIssues") or report.get("error") or report.get("verdict") not in ("pass", "revise", "reject")
            or (not crop_only and (report["verdict"] == "pass") != (not rows))):
        return ["U"], []
    if evidence_issue(report, c):
        return ["U"], []
    if lock := report.get("preservation"):
        from little_crew.runtime.node_workflow_vision import preserved
        if not preserved(lock):
            return ["U"], []
    levels = [_level(row, c) for row in rows]
    if report["verdict"] == "reject" and "S0" not in levels and "S1" not in levels:
        return ["U"], []
    if grade_frame(report, c["direction"])["level"] == "narrative":
        return ["U"] * len(rows), []
    return levels, [i for i, code in enumerate(levels) if code in ("S0", "S1")]


def _missing_measurement(local):
    return local.get("kind") in ("close", "gate") and (
        local.get("state") != "measured" or local.get("poseUnavailable") or
        ("pose" in local and "box" not in local["pose"]))


def reframe_issue(report, contract=None):
    """Check the requested change separately from score and identity preservation."""
    geometry = report.get("geometry") or {}
    contract = contract or report.get("contract") or {}
    layout = (contract.get("direction") or {}).get("layout") or {}
    if report.get("error") or geometry.get("state") in ("unknown", "conflict"):
        return "返修构图证据存在冲突或缺失"
    if (any(r.get("checkId") == "camera" for r in report.get("findings", []))
            or geometry.get("state") == "deviation"):
        return "本次返修的构图要求仍未满足"
    local = report.get("localGeometry") or {}
    if layout.get("mode") == "guide" or layout.get("kind") == "overlap":
        if issue := evidence_issue(report, contract):
            return issue
        if layout.get("kind") == "gate" and geometry.get("knees") != "complete":
            from little_crew.runtime.frame_layout import natural_gate_overlap
            if not natural_gate_overlap(layout, geometry):
                return "返修后仍需确认膝部在画内，区分遮挡与裁切"
        if layout.get("kind") == "close" and (
                geometry.get("crown") != "complete" or geometry.get("lowestVisible") != "shoulder"):
            return "返修后需确认头顶完整且下沿止于肩颈"
    if _missing_measurement(local):
        return "缺少独立构图证据"
    return ""


def assess(report, c, second=None):
    result = _assess(report, c, second)
    from little_crew.runtime import frame_observation as obs
    proof = obs.check(report, c, second) if obs.targets(c) else None
    if proof and not second and proof["conflicts"] and frame_release.allow_hand_note(report, c, result):
        obs.defer_hand_only(report, proof)
    if proof and not proof["conflicts"] and proof["disputed"] and not second:
        notes = dict(obs.advisory_indices(report, proof))
        if notes:
            result["relationNotes"] = {**result.get("relationNotes", {}), **notes}
    decision = result if second else frame_release.decide(report, c, result, _level)
    return obs.reconcile(report, c, decision, second, proof)


def _assess(report, c, second=None):
    levels, hard = _inspect(report, c)
    worst = next((k for k in ("S0", "S1", "U", "S2", "S3") if k in levels), "pass")
    strict = not levels and report.get("verdict") == "pass"
    if not strict and not levels:
        worst = "S3"
    usable = not hard and "U" not in levels
    out = dict(policy=POLICY, contractHash=c["hash"], levels=levels, grade=worst, strict=strict,
               usable=usable, action="pass" if strict else "keep" if usable else "inspect",
               needsSecond=not usable and bool(report.get("findings")), matched=[])
    if "scoring" in c:
        # Archived contracts keep their original policy. Never trust a client-supplied score.
        expected = sha256(json.dumps({k: v for k, v in c.items() if k != "hash"},
                                     sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        if not isinstance(c["scoring"], dict) or expected != c["hash"]:
            return dict(out, strict=False, usable=False, action="inspect", grade="U", needsSecond=False)
        rows = report.get("findings")
        ignored = {i for i, row in enumerate(rows) if isinstance(row, dict) and cropped_observation(row, c)
                   } if isinstance(rows, list) else set()
        rating = frame_scoring.evaluate(report, c, levels, ignored=ignored)
        if "vetoFindings" in rating:
            hard = [i for i in hard if i in rating["vetoFindings"]]
        if isinstance(rows, list) and isinstance(c.get("direction"), dict):
            notes = {str(i): reason for i, row in enumerate(rows)
                     if isinstance(row, dict) and (reason := frame_release.relation_note(row, c))}
            if notes:
                out["relationNotes"] = notes
        hard = [i for i in hard if not frame_release.defer_repair(rows[i], c)
                and not frame_release.production_detail(rows[i], c)]
        usable = rating["passed"]
        out.update(rating=rating, usable=usable, action="pass" if strict else "keep" if usable else "inspect",
                   needsSecond=not usable and bool(rows))
        if c["scoring"].get("version") == frame_scoring.PRODUCTION_VERSION and not hard:
            out["needsSecond"] = False
        if rating["score"] is None:
            out.update(strict=False, action="inspect")
            diag = report.get("reviewDiagnostics") or {}
            if diag.get("stage") in ("request","decode","schema") and diag.get("code"):
                from little_crew.runtime.frame_review_response import CODES
                rating["reasons"] = [CODES.get(diag["code"], "未取得有效审片结果")]
                out["needsSecond"] = False
            elif issue := evidence_issue(report, c):
                rating["reasons"] = [issue]
                out["needsSecond"] = False
            elif "U" in levels and diag.get("code") == "uncertain":
                rating["reasons"] = ["关键证据待核实，保留原图"]
                out["needsSecond"] = False
            return out
    # A camera correction must clear its own check, regardless of the overall score.
    local = report.get("localGeometry")
    local = local if isinstance(local, dict) else {}
    unsupported = _missing_measurement(local)
    lock = report.get("preservation") or {}
    if out["usable"] and isinstance(lock, dict) and lock.get("reframe") is True:
        if issue := reframe_issue(report, c):
            out.update(strict=False, usable=False, action="inspect", needsSecond=False, grade="U" if strict else worst)
            if rating := out.get("rating"):
                rating.update(passed=False, veto=True)
                rating["reasons"].append(issue)
    if unsupported and any(report["findings"][i].get("checkId") == "camera" for i in hard):
        out["needsSecond"] = False
    layout = (c.get("direction") or {}).get("layout") or {}
    from little_crew.runtime.frame_layout import zoom_issue
    if out["needsSecond"] and hard:
        if issue := zoom_issue(report, layout, [report["findings"][i] for i in hard]):
            out.update(needsSecond=False, repairBlocked=issue)
    if not out["needsSecond"] or not second:
        return out
    others, severe = _inspect(second, c)
    if ((c.get("scoring") or {}).get("version") == frame_scoring.PRODUCTION_VERSION
            and "U" not in others):
        second_rating = frame_scoring.evaluate(second, c, others)
        severe = [i for i in severe if i in second_rating.get("vetoFindings", ())
                  and not frame_release.defer_repair(second["findings"][i], c)
                  and not frame_release.production_detail(second["findings"][i], c)]
    out["secondLevels"] = others
    out["agreement"] = "disputed"
    if (not second.get("model") or second["model"] == report.get("model") or
            (report.get("model") == "deepseek-flash" and second["model"] != SECOND) or
            "U" in levels or "U" in others or not hard or len(hard) != len(severe)):
        return out
    available = set(severe)
    for i in hard:
        matches = [j for j in available if _pair(report["findings"][i], second["findings"][j])]
        if len(matches) != 1:
            return out
        if issue := frame_character_evidence.independent_issue(report, second, c, report["findings"][i]):
            return dict(out, repairBlocked=issue)
        available.remove(matches[0])
    if issue := zoom_issue(second, layout, [second["findings"][i] for i in severe]):
        return dict(out, repairBlocked=issue)
    if layout.get("kind") == "gate" and any(report["findings"][i].get("checkId") == "camera"
            and report["findings"][i].get("fault") in ("too_tight", "too_wide") for i in hard):
        first_edge = (report.get("geometry") or {}).get("lowestVisible")
        if first_edge != (second.get("geometry") or {}).get("lowestVisible"):
            return dict(out, repairBlocked="两次抽检的最低可见部位不一致")
    return dict(out, agreement="confirmed", action="repair", matched=hard)


def metrics(frames, records):
    """Report latest frame-node receipts only. Missing supplier prices are not zero."""
    rated = passed = repaired = 0
    cost = 0
    for node in frames:
        rec = records.get(node["id"], {})
        repaired += int(bool(rec.get("repairAttempt")))
        fee = rec.get("costCny")
        cost = cost + fee if cost is not None and type(fee) in (int, float) and 0 <= fee < float("inf") else None
        value = rec.get("value")
        report = value.get("visualReview") if isinstance(value, dict) else None
        if not isinstance(report, dict) or not (c := report.get("contract")) or not c.get("scoring"):
            continue
        result = assess(report, c, report.get("secondOpinion"))
        if (result.get("rating") or {}).get("score") is not None:
            rated += 1
            passed += int(result["usable"] and result["rating"]["passed"])
    return dict(rated=rated, passed=passed, repaired=repaired, costCny=None if cost is None else round(cost, 4))


def priority(report, c, second=None):
    assessment = assess(report, c, second)
    action = assessment["action"]
    if (not report.get("error") and not report.get("samplingIssues")
            and isinstance(report.get("findings"), list) and isinstance(c.get("direction"), dict)):
        from little_crew.runtime.frame_layout import zoom_issue
        layout = c["direction"].get("layout") or {}
        if isinstance(layout, dict) and all(isinstance(row, dict) for row in report["findings"]):
            blocked = {str(i): reason for i, row in enumerate(report["findings"])
                       if (reason := zoom_issue(report, layout, [row]))}
            if blocked:
                assessment["blockedZoom"] = blocked
    label = {"pass": "严格通过", "keep": "可继续制作，保留原图与意见",
             "inspect": "意见不一致或证据不足，请人工核对" if second else "需要独立复核，保留原图",
             "repair": "两次抽检确认同一问题，待确认返工"}[action]
    if rating := assessment.get("rating"):
        if action == "keep":
            label = ("保留原图，建议优化" if rating.get("band") == "保留并提示" else "加权通过，保留原图与意见")
        elif action == "inspect":
            if not assessment["needsSecond"]:
                label = "请核对首帧与抽检记录"
            label = "、".join(rating["reasons"]) + "，" + label
            if rating.get("band") in ("建议局部返修", "优先返工"):
                label = rating["band"] + "，" + label
    if assessment.get("advisories"):
        label = "可继续制作 · " + "、".join(assessment["advisories"][:3])
    elif assessment.get("blockers"):
        label = "需复核 · " + assessment["blockers"][0]
    return {"level": {"pass": "clear", "keep": "minor", "inspect": "verify", "repair": "major"}[action],
            "label": label, "assessment": assessment}
