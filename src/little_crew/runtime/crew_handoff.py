"""Produce a per-node handoff from the actual run graph, independent of conversation state."""
from __future__ import annotations

from little_crew.agent.roster import DEFAULT_ROSTER
from little_crew.runtime.crew_lineage import content
from little_crew.runtime.engine_canvas import digest

_NAMES = {item.agent_id: item.crew_title for item in DEFAULT_ROSTER}


def owner(node):
    if node.get("freeCreation"):
        return "free." + node["engine"]
    return node.get("role") or "source"


def _source(node, result):
    role = owner(node)
    binding = node.get("sceneBinding") or {}
    assets = {k: node[k] for k in ("seriesAssetId", "seriesReferenceIds") if node.get(k)}
    if binding:
        assets["sceneBinding"] = {k: binding[k] for k in ("id", "location", "version", "time", "weather") if binding.get(k)}
    return {"nodeId": node["id"], "artifact": node["output"], "role": role, "assets": assets,
            "name": _NAMES.get(role, "自由创作" if node.get("freeCreation") else "素材输入"),
            "status": result.get("status", "missing"), "version": result.get("mediaRevision")
            or result.get("textRevision") or result.get("inputVersion")}


def review_incomplete(product, value):
    """Distinguish a review record from an affirmative, usable verdict."""
    if product not in {"review.verdict", "review.precompose", "compliance.report"}:
        return False
    if not isinstance(value, dict) or value.get("error") or value.get("samplingIssues"):
        return True
    if product == "compliance.report":
        audit = value.get("contentFirstPass")
        return not isinstance(audit, dict) or audit.get("performed") is not True
    verdict = value.get("effectiveVerdict") or value.get("verdict")
    if not isinstance(verdict, str) or verdict.lower() not in ("pass", "revise", "reject"):
        return True
    if product == "review.verdict" and verdict.lower() == "pass":
        count = value.get("visualSampleCount")
        return value.get("mediaJudgment") != "sampled" or type(count) is not int or count < 1
    return False


def _review(value, product):
    if not isinstance(value, dict):
        return []
    reviews = []
    for kind in ("visualReview", "consistencyReview", "review"):
        check = value if kind == "review" else value.get(kind)
        if not isinstance(check, dict):
            continue
        verdict = check.get("effectiveVerdict") or check.get("verdict")
        if (check.get("error") or check.get("samplingIssues") or (kind != "review" and not verdict)
                or kind == "review" and review_incomplete(product, check)):
            verdict = "unverified"
        if not verdict:
            continue
        reviews.append({"kind": product if kind == "review" else kind, "verdict": str(verdict),
                        "model": check.get("model"), "fingerprint": digest(check)})
    return reviews


def describe(node, result, sources, records, versions, receipt, run_id, *, goal=None):
    """Never infer approval from successful generation. Only retry a failed producer."""
    key = node["id"]
    evidence = result.get("evidence") or {}
    inputs = []
    for src in sources:
        upstream = records.get(src["id"], {})
        item = _source(src, upstream)
        if stamp := content(upstream):
            item["contentHash"] = stamp
        if src.get("output") == "shot.list" and node["output"] in ("shot.image", "shot.video") and node.get("shotIdentity"):
            ids = [row["id"] for row in (node["shotIdentity"], node.get("pairedShot")) if row]
            hashes = upstream.get("shotHashes") or {}
            if all(hashes.get(key) for key in ids):
                item["shotHashes"] = {key: hashes[key] for key in ids}
        inputs.append(item)
    adopted = bool(node.get("mediaRevision") or node.get("textRevision"))
    if adopted:
        inputs = []  # A pinned revision doesn't consume today's upstream results.
    missing = [s["nodeId"] for s in inputs if s["status"] != "ready"]
    status = result.get("status")
    reviews = _review(result.get("value"), node["output"])
    verdicts = {r["verdict"].lower() for r in reviews}
    if status != "ready":
        decision = "waiting_input" if missing else "check_node"
    elif verdicts.intersection({"revise", "reject", "escalate", "block", "blocked"}):
        decision = "needs_revision"
    elif verdicts.intersection({"unverified", "unknown", "inconclusive", "error"}):
        decision = "verify_review"
    else:
        decision = "produced"
    reused = result.get("cacheHit") or "series/reused-reference" in (evidence.get("implementations") or [])
    imported = node.get("adoptReference") or (node.get("referenceAudio") and node["output"] in {"shot.voice", "shot.music"})
    mode = "revision" if adopted else "upload" if imported else "reuse" if reused else "execute"
    value = result.get("value")
    value = value if isinstance(value, dict) else {}
    shot = value.get("shot")
    shot = shot if isinstance(shot, dict) else {}
    trace = {**_source(node, result), "runId": run_id, "inputVersion": versions[key], "inputs": inputs,
             "mode": mode, "decision": decision, "reviews": reviews,
             "shotId": (node.get("shotIdentity") or {}).get("id") or value.get("shotId") or shot.get("shotId"),
             "shotNumber": node.get("params", {}).get("shotNumber") or value.get("shotNumber"),
             "missing": missing}
    if mode in ("execute", "reuse") and result.get("selfCheck"):
        trace["selfCheck"] = result["selfCheck"]
    if status == "ready" and not node.get("freeCreation"):
        from little_crew.runtime.crew_fit import report
        from little_crew.runtime.crew_decisions import recommend
        from little_crew.runtime.crew_coordination import coordinate
        try:
            fit = report(node["output"], result.get("value"), goal or node)
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            # An old or incomplete optional field must never abort a finished media job.
            fit = {"facts": [], "advice": ["缺少有效的产物数据，请核对该版本。"]}
        try:
            if owner(node) in _NAMES and (note := recommend(node, result.get("value"), goal or node,
                                                            sources, records, trace)):
                fit["recommendation"] = note
            if owner(node) in _NAMES and mode in ("execute", "reuse") and decision == "produced":
                if routes := coordinate(node, value, goal or node, sources, records, _NAMES):
                    trace["coordination"] = routes
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, IndexError):
            fit["advice"].append("该版本的交接信息不完整，请人工核对上游产物。")
        if fit["facts"] or fit["advice"] or fit.get("recommendation"):
            trace["productionFit"] = fit
    if node.get("storyWarning"):
        trace["storyWarning"] = node["storyWarning"]
    if node.get("storyEvidence") or node.get("styleBinding") or node.get("voiceBindings"):
        trace["story"] = {"input": node.get("storyEvidence"), "fields": sorted(node.get("storyFacts", {})),
                          "documents":[{k:r[k] for k in ("source","location")} for r in node.get("storyFacts",{}).get("documents",[])],
                          "style": (node.get("styleBinding") or {}).get("id"),
                          "voices": [v.get("id") for v in node.get("voiceBindings", [])]}
    if node["output"] == "shot.video":
        from little_crew.runtime.motion_timeline import handoff
        if timing := handoff(value):
            trace["motion"] = timing
    if evidence.get("sourceRunId") and evidence.get("taskId"):
        trace["job"] = {k: evidence[k] for k in ("sourceRunId", "taskId", "model", "workflow", "requestHash")
                        if isinstance(evidence.get(k), str)}
    elif mode == "execute" and receipt:
        trace["job"] = {k: receipt[k] for k in ("taskId", "model", "workflow", "requestHash", "output")
                        if k in receipt and isinstance(receipt[k], str)}
    return trace
