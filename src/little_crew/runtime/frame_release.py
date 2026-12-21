"""First-frame production decisions. Preserve the original score and all reviewer evidence."""
import re

from little_crew.runtime import frame_character_evidence, frame_scoring

VERSION = "visible-defects/v5"
SPATIAL_VERSION = "visible-defects/v4"
RELATION_VERSION = "visible-defects/v3"
MOTION_VERSION = "visible-defects/v2"


def needs_motion(row, contract):
    """A still can show position, not travel direction. Leave concrete defects intact."""
    if (contract.get("releasePolicy") not in (MOTION_VERSION, RELATION_VERSION, SPATIAL_VERSION, VERSION) or row.get("checkId") != "opening"
            or row.get("fault") not in ("reversed", "wrong_pose", "off", "other")
            or row.get("severity") in ("critical", "blocker") or row.get("impact") == "S0"):
        return False
    problem = row.get("problem", "")
    if not isinstance(problem, str) or not re.search(
            r"运动方向|摆动方向|移动方向|行进方向|回摆|荡回|摆回|回弹|转速|速度|快慢|先后顺序|"
            r"(?:向|往|朝)(?:画面)?[左右上下前后](?:侧|方|边)?(?:移动|行驶|摆动|滑动|飘动|旋转|行走|跑动)", problem):
        return False
    # Do not weaken an explicitly specified starting position, contact or holding.
    start = str(contract.get("opening") or "")
    return not (contract.get("requiredHoldings") or re.search(
        r"(?:接触|触碰|握住|拿着|缺失|消失|站位|位置错误|未出现|穿模|左右手|拿反|朝向错误)", problem)
        or re.search(r"(?:停在|位于|静止|放在|立在|站在|置于|固定在)(?:画面)?(?:偏)?[左右上下前后]", start))


def _spatial_note(row, contract, problem, evidence):
    check, fault = row.get("checkId"), row.get("fault")
    category = row.get("category")
    if check == "setting" and category == "scene" and fault == "reversed":
        from little_crew.runtime.frame_set import wall_conflict
        if wall_conflict(str(contract.get("user") or ""), problem, evidence):
            return "可见方位与指定墙面同侧，仅凭画面左右不能认定布局颠倒"
    if (check != "opening" or category != "action" or contract.get("cast") != [row.get("subject")]
            or contract.get("requiredHoldings")):
        return ""
    if (fault == "reversed" and "左右手" in problem and "画面左" in evidence and "画面右" in evidence
            and not re.search("拇指|虎口|手腕|掌心|手背|左肩|右肩|自身|持物|缺失|缺少", evidence)):
        return "画面左右不能证明人物左右手颠倒，需核对手部与身体的连接"
    if fault == "off" and "接触" in problem and "间隙" in evidence:
        opening = str(contract.get("opening") or "")
        if re.search("抵|触|贴|握|抓|按|压|拿|扶|搭|碰|捏|扣", opening + str(contract.get("user") or "")):
            return ""
        for hand, target in re.findall(r"([左右]手)[^，。；]{0,6}伸向([^，。；、]{1,12})", opening):
            if all(hand in s and target in s for s in (problem, evidence)):
                return "开场只要求伸向目标，指尖留有间隙不能证明动作错误"
    return ""


def relation_note(row, contract):
    """Scope ambiguous spatial claims to review only. Preserve the raw opinion and strict score."""
    if (contract.get("releasePolicy") not in (RELATION_VERSION, SPATIAL_VERSION, VERSION)
            or (contract.get("scoring") or {}).get("mode") != "production"
            or row.get("impact") == "S0" or row.get("severity") in ("critical", "blocker")
            or row.get("visibility") != "visible"):
        return ""
    check, fault = row.get("checkId"), row.get("fault")
    problem, evidence, area = (str(row.get(k) or "") for k in ("problem", "evidence", "area"))
    if not evidence.strip():
        return ""
    spatial = contract.get("releasePolicy") in (SPATIAL_VERSION, VERSION)
    if spatial and (note := _spatial_note(row, contract, problem, evidence)):
        return note
    direction = contract.get("direction") or {}
    if check == "gaze" and fault in ("other", "looking_at_camera", "off"):
        eye = direction.get("eyeline") or {}
        if not isinstance(eye, dict) or eye.get("character") != row.get("subject"):
            return ""
        side = {"left": "左", "right": "右"}.get(str(eye.get("side")))
        if not side or re.search(r"直视|看向镜头|看镜头|正对镜头|背对|反向|相反", evidence):
            return ""
        other = "右" if side == "左" else "左"
        cues = re.findall(r"(?:瞳孔|视线|目光|眼睛|头部|鼻尖)[^，。；左右]{0,8}([左右])", evidence)
        if side in cues and other not in cues and (fault == "looking_at_camera"
                or (spatial and re.search(r"未(?:看向|锁向|对准)画内" + side, problem)
                    and not re.search(r"偏上|偏下|错开|落在别处|看向镜头|直视|另一", evidence))
                or re.search(r"未明确|不确定|难以|无法确认|不能确定|看不清", problem)):
            return "观察方向与分镜一致，无法据此确认精确落点"
    cast = contract.get("cast")
    if check == "user" and fault == "wrong_pose" and isinstance(cast, list) and row.get("subject") in cast:
        brief = str(contract.get("opening") or "") + "。" + str(contract.get("user") or "")
        subject = re.escape(str(row.get("subject")))
        placements = direction.get("placements") or []
        if (isinstance(placements, list) and re.search(r"站位|站在|位于", problem)
                and re.search(r"居中|正中|中央", problem)
                and re.search(r"(?:中央|正中)(?:的)?[^，。；]{0,6}(?:台|桌|柜|椅|门|窗)前", brief)
                and not re.search(r"(?:" + subject + r"|人物|主角|她|他)[^，。；]{0,12}(?:居中|画面(?:正中|中央)|(?:前|侧|边)(?:的)?(?:正中|中央))", brief)
                and not any(isinstance(p, dict) and p.get("subject") == row.get("subject")
                            for p in placements)
                and not re.search("背后|后方|反向|相反|手势|接触|持物|坐姿|缺失", problem)):
            return "居中约束可能指场景物件，未确认人物必须居中"
    if (check == "setting" and fault == "extra" and row.get("category") == "scene"
            and re.search(r"(?:台|桌|架|柜)(?:面|上)?.{0,20}(?:只有|仅有|仅放|只放|仅限|除)", problem)
            and re.search(r"窗边|窗台|背景|后方|远处|后景", area + evidence)
            and not re.search(r"同一|紧挨|紧邻|并排|主桌|主台|前景|中央(?:的)?[^，。；]{0,5}(?:桌|台)|多出人物", evidence)):
        return "未确认背景物件与指定物件在同一台面"
    return ""


def defer_repair(row, contract):
    return needs_motion(row, contract) or bool(relation_note(row, contract))


def _partial_correction(report, contract):
    """A limited view can be advice only after both independent locks were satisfied."""
    target = contract.get("identityCorrection")
    lock = report.get("preservation")
    if (not isinstance(target, dict) or not isinstance(lock, dict)
            or contract.get("releasePolicy") not in (SPATIAL_VERSION, VERSION) or not contract.get("characterCheck")
            or report.get("reportedVerdict") != "pass" or report.get("verdict") != "unverified"
            or report.get("findings") != [] or lock.get("composition") != "same"
            or lock.get("identity") != "same" or lock.get("reframe")
            or type(target.get("ref")) is not int or not re.fullmatch("[a-f0-9]{64}", str(target.get("sha256") or ""))
            or lock.get("identityRef") != target["ref"] or not lock.get("reason")):
        return False
    name = target.get("name")
    if (not isinstance(name, str) or contract.get("cast") != [name]
            or frame_character_evidence.targets(contract) != {name: [target.get("ref")]}):
        return False
    reason = name + "的可见身份特征不足"
    if report.get("error") != reason or frame_character_evidence.compare(report, contract).get("hold") != [reason]:
        return False
    actor = report["continuity"]["actors"][0]
    cues = set(actor["same"])
    return (actor["view"] in ("partial", "side") and not actor["diff"]
            and {"hair", "clothes"} <= cues and bool(cues & frame_character_evidence.FACE))


def _intact(report, contract):
    """Only uncertainty in an actual visual observation may become advice."""
    from little_crew.runtime import frame_landmarks, frame_lines
    diag = report.get("reviewDiagnostics") or {}
    partial = _partial_correction(report, contract)
    if (not isinstance(diag, dict) or diag.get("stage") != "evidence"
            or (diag.get("code") not in ("ok", "geometry", "contradiction", "uncertain")
                and not (partial and diag.get("code") == "preservation"))
            or (report.get("error") and diag.get("code") == "ok" and not diag.get("localConflict"))
            or report.get("samplingIssues") or ("preservation" in report and not partial)
            or (report.get("faceRatios") or {}).get("stale")):
        return False
    inputs = report.get("inputs")
    images = inputs.get("images") if isinstance(inputs, dict) else None
    if (not isinstance(images, list) or len(images) != 1 + len(contract["references"]) + int(partial)
            or any(not isinstance(im, dict) or not re.fullmatch("[a-f0-9]{64}", str(im.get("sha256") or ""))
                   for im in images) or images[0].get("label") != "待审镜头首帧"):
        return False
    if partial:
        correction = contract["identityCorrection"]
        if (images[-1].get("label") != "返工原图"
                or images[correction["ref"] - 1]["sha256"] != correction["sha256"]
                or len({images[0]["sha256"], images[-1]["sha256"], correction["sha256"]}) != 3
                or diag.get("localConflict") or (report.get("geometry") or {}).get("state") in ("unknown", "conflict")):
            return False
    layout = contract["direction"].get("layout") or {}
    for key, version, kind in (("localGeometry", frame_landmarks.VERSION, layout.get("kind") or "actor"),
                               ("pixelGeometry", frame_lines.VERSION, layout.get("kind"))):
        if key in report:
            data = report[key]
            if (not isinstance(data, dict) or data.get("version") != version or data.get("kind") != kind
                    or data.get("image") != images[0]["sha256"]):
                return False
            if key == "localGeometry" and data.get("state") not in ("unknown", "partial", "measured"):
                return False
    if contract.get("characterCheck"):
        targets = frame_character_evidence.targets(contract)
        continuity = report.get("continuity")
        actors = continuity.get("actors") if isinstance(continuity, dict) else None
        # Invalid feature lists are removed by the parser. Only the feature judgement
        # is unavailable. Missing references and mismatched actor bindings still stop.
        comparison = report.get("characterComparison") or {}
        dropped = (continuity is None and comparison.get("version") == frame_character_evidence.VERSION
                   and comparison.get("actors") == [] and comparison.get("hold") in (
                       [frame_character_evidence.INVALID_FEATURES], [frame_character_evidence.CONFLICTING_FEATURES]))
        if not dropped and (not isinstance(actors, list) or len(actors) != len(targets)
                or any(not isinstance(a, dict) or not isinstance(a.get("name"), str)
                       or a.get("ref") not in targets.get(a["name"], ()) for a in actors)
                or len({a["name"] for a in actors}) != len(targets)):
            return False
    rows = report.get("findings")
    if not isinstance(rows, list) or any(
            not isinstance(r, dict) or r.get("sample") != "待审镜头首帧"
            or not isinstance(r.get("checkId"), str) or r["checkId"] not in contract["checks"]
            or not isinstance(r.get("problem"), str) or not r["problem"].strip()
            for r in rows):
        return False
    verdict = report.get("verdict")
    if verdict == "unverified":
        # A concrete observation can be uncertain. An empty review cannot stand in for one.
        if rows:
            return True
        verdict = report.get("reportedVerdict")
    return ((verdict == "pass" and not rows) or (verdict == "revise" and bool(rows or report.get("cropObservations")))
            or (verdict == "reject" and bool(rows)))


def _major(row):
    return (row.get("visibility") == "visible" and row.get("impact") != "U"
            and (row.get("severity") in ("major", "critical", "blocker") or row.get("impact") in ("S0", "S1")))


def production_detail(row, contract):
    """An inferred framing, pose or small prop shift is advisory in production only."""
    if (contract.get("releasePolicy") != VERSION or (contract.get("scoring") or {}).get("mode") != "production"
            or row.get("impact") == "S0" or row.get("severity") in ("critical", "blocker")
            or row.get("category") == "story"):
        return False
    check, fault = row.get("checkId"), row.get("fault")
    if check in contract.get("pinnedChecks", contract["scoring"].get("required", [])):
        return False
    if check == "camera":
        return fault in ("too_wide", "too_tight", "off", "other", "wrong_pose")
    if check == "opening" and row.get("category") == "action":
        return fault in ("off", "wrong_pose")
    return check == "setting" and row.get("category") == "prop" and fault in ("wrong_shape", "off")


def allow_hand_note(report, contract, result):
    spec = contract.get("scoring") or {}
    return (contract.get("releasePolicy") == VERSION and spec.get("mode") == "production"
            and not contract.get("pinnedHand") and spec.get("version") == frame_scoring.PRODUCTION_VERSION
            and "rating" in result
            and not report.get("secondOpinion") and _intact(report, contract))


def _clear(row, visible, contract, actors):
    check, fault = row["checkId"], row.get("fault")
    who = row.get("subject")
    if production_detail(row, contract):
        return False
    if check in contract["scoring"]["required"]:
        return True
    if check == "identity" and fault == "wrong_identity":
        # An impression from a partial face alone is insufficient. Match cues to the same actor.
        corroborated = who and any(r["checkId"] == "wardrobe" and r.get("subject") == who
                                   and r.get("fault") in ("wrong_color", "wrong_shape") for r in visible)
        return corroborated or any(
            a["name"] == who and a["view"] in ("正脸", "侧脸") and len(a["identity"]["diff"]) >= 2
            and a["identity"]["score"] is not None for a in actors)
    if row.get("impact") == "S0" or row.get("severity") in ("critical", "blocker"):
        return True
    if check in ("anatomy", "identity", "setting") and fault in ("distorted", "missing", "extra", "reversed"):
        return True
    if check == "opening" and row.get("category") == "story" and fault == "reversed":
        return True
    if row.get("category") == "prop" and fault in ("missing", "reversed"):
        return True
    if check == "occlusion":
        # A substituted foreground object differs from a small change in overlap.
        target = (contract["direction"].get("layout") or {}).get("occluder")
        return fault == "distorted" or bool(target and who == target and re.search(
            r"(?:不是|并非|而非|缺少|未出现)(?:指定|要求|约定)?的?" + re.escape(target), row["problem"]))
    return False


def _partial_breakdown(report, contract, relations, levels):
    """Only show deductions tied to direct observations. No composite mark or approval."""
    rows = report["findings"]
    if not rows or report.get("verdict") != "revise":
        return []
    omitted = {i for i, (row, level) in enumerate(zip(rows, levels))
               if level == "U" or row.get("visibility") != "visible" or not row.get("evidence")
               or str(i) in relations or needs_motion(row, contract)
               or row["checkId"] not in ("camera", "opening", "detail", "light", "anatomy")}
    if len(omitted) == len(rows):
        return []
    # Reuse exactly the same loss table and duplicate handling as the full review.
    selected = [i for i in range(len(rows)) if i not in omitted]
    subset = dict(report, findings=[rows[i] for i in selected])
    rating = frame_scoring.evaluate(subset, contract, [levels[i] for i in selected])
    return [dict(item, finding=selected[item["finding"]]) for item in rating["breakdown"]
            if item["finding"] is not None]


def decide(report, contract, result, level_for=None):
    spec = contract.get("scoring") or {}
    if (contract.get("releasePolicy") not in ("visible-defects/v1", MOTION_VERSION, RELATION_VERSION, SPATIAL_VERSION, VERSION) or "rating" not in result
            or spec.get("version") != frame_scoring.PRODUCTION_VERSION or spec.get("mode") != "production"
            or result["strict"] or result["action"] == "repair" or result.get("agreement")
            or report.get("secondOpinion") or not _intact(report, contract)):
        return result
    geometry = report.get("geometry") or {}
    if not isinstance(geometry, dict):
        return result
    deferred = [i for i, row in enumerate(report["findings"]) if needs_motion(row, contract)]
    if deferred:
        result = dict(result, motionReview=deferred)
    relations = result.get("relationNotes", {})
    visible = [r for i, r in enumerate(report["findings"])
               if i not in deferred and str(i) not in relations and _major(r)]
    comparison = frame_character_evidence.compare(report, contract) if contract.get("characterCheck") else {}
    actors = [] if comparison.get("hold") else comparison.get("actors", [])
    if (contract.get("releasePolicy") in (RELATION_VERSION, SPATIAL_VERSION, VERSION) and level_for and result["rating"]["score"] is None
            and report["reviewDiagnostics"]["code"] in ("ok", "uncertain")
            and not report["reviewDiagnostics"].get("localConflict")):
        levels = [level_for(row, contract) for row in report["findings"]]
        if parts := _partial_breakdown(report, contract, relations, levels):
            result = dict(result, partialBreakdown=parts)
    blockers = [r["problem"] for r in visible if _clear(r, visible, contract, actors)]
    if geometry.get("state") == "deviation" and geometry.get("bars") in ("broken", "both"):
        blockers.append("前景结构断裂")
    if blockers:
        return dict(result, action="inspect", strict=False, usable=False, blockers=list(dict.fromkeys(blockers)))
    notes = ["运动方向或时序待视频核对"] if deferred else []
    notes.extend(relations.values())
    if any(r.get("fault") == "wrong_identity" for r in report["findings"]):
        notes.append("人物相似度存疑，换人证据不足")
    if comparison.get("hold"):
        notes.append("侧脸或遮挡导致身份特征不足，建议核对新定妆图" if contract.get("identityCorrection") else "人物或画风对照不完整")
    if geometry.get("state") in ("unknown", "conflict") or report["reviewDiagnostics"].get("localConflict"):
        notes.append("构图或遮挡证据不足")
    labels = dict(opening="动作与持物", gaze="视线", camera="景别与机位", wardrobe="造型",
                  style="画风", setting="场景", light="光线", occlusion="前景遮挡", detail="局部细节")
    notes.extend(labels.get(r["checkId"], contract["checks"][r["checkId"]]) for r in report["findings"]
                 if r.get("fault") != "wrong_identity")
    if report.get("cropObservations"):
        notes.append("画外细节未核对")
    return dict(result, action="keep", strict=False, usable=True, needsSecond=False, matched=[],
                advisories=list(dict.fromkeys(notes)) or ["抽检存在不确定项"])
