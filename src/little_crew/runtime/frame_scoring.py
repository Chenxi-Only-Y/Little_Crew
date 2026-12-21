"""Deterministic first-frame production score. No authority over delivery or billing."""
import re

VERSION = "frame-score/v2"
PROFILES = {
    "key": ("核心剧情", 90), "emotion": ("情绪特写", 85), "normal": ("普通叙事", 80),
    "transition": ("过渡", 75), "ambient": ("环境空镜", 70),
}
DIMENSIONS = {
    "identity": ("角色一致性", 25), "opening": ("剧情与动作", 20),
    "setting": ("场景一致性", 15), "anatomy": ("画面质量", 15),
    "camera": ("镜头语言", 10), "wardrobe": ("服装与造型", 5),
    "light": ("光影与色彩", 5), "style": ("画风一致性", 5),
}
# Maximum loss per dimension, including repeated descriptions of the same defect.
LOSS = {"S0": 100, "S1": 80, "S2": 20, "S3": 10}
ALIASES = {"occlusion": "setting", "user": "opening", "gaze": "opening", "detail": "style"}


PRODUCTION_VERSION = "frame-score/v3"
PRODUCTION_DIMENSIONS = {
    "identity": ("人物身份与一致性", 25), "structure": ("自然度与结构", 25),
    "opening": ("剧情与动作", 20), "camera": ("构图与镜头语言", 15),
    "style": ("画风与光影", 10), "detail": ("次要细节", 5),
}
PRODUCTION_ALIASES = {"wardrobe": "identity", "setting": "structure", "anatomy": "structure",
                      "occlusion": "camera", "light": "style", "gaze": "opening", "user": "opening"}
# Versioned by characterCheck in the hashed contract. Old scores remain reproducible.
SEPARATE_DIMENSIONS = {
    "identity": ("人物身份", 20), "wardrobe": ("造型连续性", 5),
    "structure": ("自然度与结构", 25), "opening": ("剧情与动作", 20),
    "camera": ("构图与镜头语言", 15), "style": ("画风一致性", 7),
    "light": ("光影", 3), "detail": ("次要细节", 5),
}
MODES = {"production": "成片可用", "strict": "严格还原"}
PASS_MARK = 70
PRODUCTION_LOSS = {"S0": 100, "S1": 80, "S2": 40, "S3": 10}


def pinned_checks(checks, explicit, mode):
    """Separate user constraints from the storyboard's suggested scoring priorities."""
    required = {"user"}
    if "occlusion" in checks and (mode != "production" or
            re.search("遮挡|挡住|遮住|遮去|遮蔽|掩住|露出|无遮挡", explicit)):
        required.add("occlusion")
    if re.search("指定景别|景别要求|构图|取景|特写|全景|近景|中景|入镜|入画|拍到|裁切|画面下沿", explicit):
        required.add("camera")
    return required


def profile(shot, checks, user, *, mode=None, explicit=""):
    direction = shot.get("direction") or {}
    kind = direction.get("importance")
    if not isinstance(kind, str) or kind not in PROFILES:
        kind = "normal"
    if kind == "ambient" and shot.get("characters"):
        kind = "normal"
    if kind != "key" and shot.get("characters") and shot.get("shotSize") in ("close", "extreme_close"):
        kind = "emotion"
    required = pinned_checks(checks, explicit if mode else user, mode)
    marked = direction.get("criticalChecks")
    if isinstance(marked, list):
        required.update(k for k in marked if isinstance(k, str) and k in checks)
    if direction.get("startHoldings"):
        required.add("opening")
    if direction.get("openingLight") and "light" in checks:
        required.add("light")
    label, threshold = PROFILES[kind]
    if mode is not None:
        if not isinstance(mode, str) or mode not in MODES:
            raise ValueError("首帧验收模式无效")
        if mode == "strict":
            required.update(checks)
        return dict(version=PRODUCTION_VERSION, mode=mode, kind=kind, label=MODES[mode] + " · " + label,
                    threshold=PASS_MARK, required=sorted(required))
    return dict(version=VERSION, kind=kind, label=label, threshold=threshold, required=sorted(required))


def _veto(row, level, required):
    check, fault = row.get("checkId"), row.get("fault")
    if level == "S0" or fault == "wrong_identity":
        return "主体、身份或画面结构严重错误"
    if check in required or row.get("category") == "story" or fault == "reversed":
        return "明确要求或叙事重点未满足"
    if row.get("category") == "prop" and fault in ("missing", "reversed", "wrong_pose"):
        return "道具缺失或状态错误"
    if check in ("identity", "anatomy") and fault in ("missing", "extra", "distorted"):
        return "需核对身份或肢体结构"
    if level == "S1":
        # A size deviation alone can be affordable. Never waive a different viewpoint,
        # a missing actor/prop, a concealed action or a user's explicit framing rule.
        if (check == "camera" and fault in ("too_wide", "too_tight")
                and row.get("visibility") == "visible" and row.get("impact") == "S1"
                and row.get("category") in (None, "other", "scene")
                and not re.search("缺失|不见|遗漏|看不到|未入镜|遮住|无法确认|机位错误|角度错误", row.get("problem") or "")):
            return ""
        return "关键要求未满足"
    return ""


def _production_veto(row, level, spec, geometry):
    check, fault = row.get("checkId"), row.get("fault")
    # A different amount of overlap is negotiable only when the foreground is intact.
    # Never downgrade a reversal, story beat, injury to the subject or a requested edit.
    if (spec["mode"] == "production" and check == "occlusion" and check not in spec["required"]
            and level == "S1" and row.get("impact") == "S1" and row.get("visibility") == "visible"
            and row.get("category") in (None, "scene", "other")
            and geometry.get("structure") == "intact"
            and (geometry.get("overlap"), fault) in (("missing", "missing"), ("misplaced", "wrong_pose"))):
        return ""
    if check == "setting" and fault in ("missing", "distorted") and spec["mode"] == "production":
        if level == "S1" or check in spec["required"]:
            return "场地关键结构缺失或畸变"
    if check == "occlusion" and fault == "distorted":
        return "前景结构破损"
    return _veto(row, level, spec["required"])


def evaluate(report, contract, levels, *, ignored=()):
    spec = contract["scoring"]
    kind = spec.get("kind")
    current = spec.get("version") == PRODUCTION_VERSION
    dimensions = PRODUCTION_DIMENSIONS if current else DIMENSIONS
    aliases = PRODUCTION_ALIASES if current else ALIASES
    if current and contract.get("characterCheck"):
        dimensions = SEPARATE_DIMENSIONS
        aliases = {k: v for k, v in aliases.items() if k not in ("wardrobe", "light")}
    costs = PRODUCTION_LOSS if current else LOSS
    valid = (isinstance(kind, str) and kind in PROFILES
             and (spec.get("mode") in ("production", "strict") if current else spec.get("version") in ("frame-score/v1", VERSION))
             and spec.get("threshold") == (PASS_MARK if current else PROFILES[kind][1]) and isinstance(spec.get("required"), list)
             and "user" in spec["required"] and all(isinstance(x, str) for x in spec["required"]))
    rows = report.get("findings")
    if (not valid or "U" in levels or not isinstance(rows, list) or len(rows) != len(levels)
            or any(not isinstance(row.get("problem"), str) or not row["problem"].strip() for row in rows)):
        return dict(score=None, passed=False, band="待核实", reasons=["验收证据不足或规则不匹配"], breakdown=[])
    reasons = ["主审退回"] if report.get("verdict") == "reject" else []
    layout = (contract.get("direction") or {}).get("layout") or {}
    geometry = report["geometry"] if isinstance(report.get("geometry"), dict) else {}
    if layout.get("gatePattern") == "regular/v1" and (geometry.get("bars") in ("broken", "both")
            or (geometry.get("bars") == "gap" and (not current or spec.get("mode") == "strict"))):
        reasons.append("门杆间距或连续性不符合场景结构")
    vetoes = []
    losses = {}
    for i, (row, level) in enumerate(zip(rows, levels)):
        if i in ignored:
            continue
        reason = _production_veto(row, level, spec, geometry) if current else _veto(row, level, spec["required"])
        if reason:
            reasons.append(reason)
            vetoes.append(i)
        check = row.get("checkId")
        dim = aliases.get(check, check)
        if current and check == "occlusion" and row.get("fault") == "distorted":
            dim = "structure"
        if dim not in dimensions:
            dim = "opening"
        loss = max(1, (dimensions[dim][1] * costs[level] + 50) // 100)
        # When the same issue is attached to multiple checks, use only its largest loss.
        fingerprint = (row.get("sample"), " ".join(row["problem"].split()))
        if spec["version"] != "frame-score/v1":
            # Same observation repeated with different punctuation. Do not merge
            # separate people or unrelated comments on the same check.
            text = re.sub(r"\s+", " ", row["problem"]).strip().rstrip("。.!！；; ")
            fingerprint = (row.get("sample"), str(row.get("subject") or ""), text or row["problem"])
        prior = losses.get(fingerprint)
        if not prior or loss > prior[0] or (spec["version"] != "frame-score/v1" and loss == prior[0] and dim < prior[1]):
            losses[fingerprint] = (loss, dim, i)
    breakdown = []
    for dim, (label, weight) in dimensions.items():
        loss, index = max(((cost, i) for cost, key, i in losses.values() if dim == key), default=(0, None))
        breakdown.append(dict(key=dim, label=label, weight=weight, loss=loss, finding=index))
    score = 100 - sum(x["loss"] for x in breakdown)
    band = next(name for floor, name in ((90, "优秀"), (80, "合格"), (70, "基本可用"),
                                         (60, "建议返工"), (0, "不合格")) if score >= floor)
    if current:
        band = next(name for floor, name in ((90, "优秀"), (80, "可用"), (70, "保留并提示"),
                                             (60, "建议局部返修"), (0, "优先返工")) if score >= floor)
        if reasons:
            band = "硬性要求未通过"
    if score < spec["threshold"]:
        reasons.append("低于本镜通过线")
    return dict(score=score, passed=not reasons, band=band, reasons=list(dict.fromkeys(reasons)), breakdown=breakdown,
                veto=any(reason != "低于本镜通过线" for reason in reasons),
                **({"vetoFindings": vetoes} if current else {}),
                duplicates=len(rows) - len(ignored) - len(losses))
