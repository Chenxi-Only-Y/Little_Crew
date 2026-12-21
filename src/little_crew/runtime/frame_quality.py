"""Advisory priorities for frame review. Never grant a pass or authorize a paid repair."""
import re

from little_crew.runtime.frame_direction import compile_frame


def evidence_hold(rows, decision):
    """One visual model can invert screen directions or conflate distinct light sources."""
    for row in rows:
        if row.get("severity") not in ("major", "blocker", "critical"):
            continue
        problem = str(row.get("problem", ""))
        if (re.search("脸(?:部)?(?:朝|向|转)|视线|眼神|瞳孔|头部朝|面朝|朝向|目光", problem)
                and re.search("画面[左右]|朝[左右]|偏[左右]|反向|方向.*相反", problem)):
            return "左右判断需核对原图，先比对鼻尖、耳朵与视线目标。"
        if decision.get("light") and re.search("灯罩|灯光|光源|主动发光|明暗|亮斑", problem):
            if (re.search("疑似|无法区分|不能确定|无法确认|等同|太阳|路灯|吊灯", problem)
                    or decision["light"].get("offscreen")):
                return "请核对指定光源与环境光，单次抽检不足以决定重画。"
        if re.search("参考图.{0,30}(暖|冷|色温|日落|天光|晚霞)", problem) and re.search("天光|时段|色温", problem):
            return "请核对分镜光色与场景参考图，再决定是否重画。"
    return ""


def grade_frame(report: dict, decision: dict) -> dict:
    verdict = report.get("verdict")
    rows = report.get("findings", [])
    if (report.get("samplingIssues") or not isinstance(rows, list)
            or any(not isinstance(f, dict) for f in rows)):
        return {"level": "recheck", "label": "抽检不完整，先补检原图"}
    if verdict == "pass" and not rows and not report.get("error"):
        return {"level": "clear", "label": "抽检通过"}
    if verdict == "reject" or any(f.get("severity") in ("major", "blocker", "critical") for f in rows):
        if reason := evidence_hold(rows, decision):
            return {"level": "verify", "label": reason}
        return {"level": "major", "label": "严重偏差，优先处理"}
    if verdict == "unverified" and rows:
        return {"level": "uncertain", "label": "细节待核实，保留原图"}
    if verdict != "revise" or not rows:
        return {"level": "recheck", "label": "抽检不完整，先补检原图"}
    if any(f.get("severity") != "minor" for f in rows):
        return {"level": "uncertain", "label": "证据不足，需人工核对"}
    for finding in rows:
        problem = str(finding.get("problem", ""))
        if (decision.get("eyeline") and re.search("视线|凝视|眼神|瞳孔|目光|看向|正视", problem)
                or decision.get("light") and re.search("发光|点亮|亮起|熄灭|明暗|光源", problem)
                or finding.get("category") == "story" or "叙事核心" in problem):
            return {"level": "narrative", "label": "涉及叙事重点，请人工复核"}
    return {"level": "minor", "label": "轻微偏差，可保留原图"}


def review_priority(value: dict) -> dict:
    report = value.get("visualReview")
    if not isinstance(report, dict):
        return {}
    if report.get("contract", {}).get("version") == "frame/v1":
        from little_crew.runtime.frame_acceptance import priority
        return priority(report, report["contract"], report.get("secondOpinion"))
    details = value.get("generationDetails") or []
    decision = None
    if isinstance(details, list) and details and isinstance(details[-1], dict):
        decision = details[-1].get("frameDecision")
    if not isinstance(decision, dict):
        try:
            decision = compile_frame(value.get("shot") or {}, {})
        except ValueError:
            decision = {}
    return grade_frame(report, decision)
