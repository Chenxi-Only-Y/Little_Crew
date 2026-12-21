"""Evidence-based decisions after an engine receipt. No direct dispatch or spending."""
from __future__ import annotations

from little_crew.runtime import director_batch, director_visual_repair, generation_quality, media_history
from little_crew.runtime.engine_canvas import _selection, build_engine_plan, effective_workflow, node_creator

_REFERENCES = {
    "identity": ("character.anchor_set", "角色设计师", "角色参考图"),
    "costume": ("character.anchor_set", "角色设计师", "角色参考图"),
    "scene": ("scene.image", "场景设计师", "场景参考图"),
    "prop": ("prop.image", "道具设计师", "道具参考图"),
}


def expected_canvas(previous, context, plan, detail):
    if detail.get("nextPlanHash") != plan["hash"]:
        return False
    live = {node["id"] for node in plan["nodes"]}
    expected = {k: v for k, v in previous["edits"].items() if k in live}
    expected.update(detail.get("inheritedEdits", {}))
    return (expected == context["edits"] and all(previous.get(k, {}) == context.get(k, {})
                                                for k in ("continuityEdits", "previsEdits")))


def continuation_limit(detail):
    """Only distinct verified outputs of a delegated frame goal earn extra turns."""
    return 5 + min(5, len(detail.get("milestones", []))) if "frameTarget" in detail else 5


def advance_frames(prior, phase, detail):
    if "frameTarget" not in prior:
        return
    detail["frameTarget"] = prior["frameTarget"]
    milestones = list(prior.get("milestones", []))
    if phase in {"ready", "waiting_canvas"} and detail.get("state") in {"verified", "needs-confirmation"}:
        milestones.extend(detail.get("verifiedNodes", []))
        milestones.extend(detail.get("usableWithNotes", []))
    detail["milestones"] = list(dict.fromkeys(milestones))[:5]


def coordination_warning(harness, context, proposal):
    """Only a downstream run depends on unresolved quotas. The owner can still fix them."""
    if not proposal.workflow or not proposal.steps:
        return None
    plan = build_engine_plan(context["request"])
    live = harness.observe(context, plan)
    decisions = {key: r for key, row in live["nodes"].items()
                 for r in row.get("crewReturns", ()) if r.get("needsDecision")}
    if not decisions:
        return None
    from little_crew.runtime.engine_canvas import engine_workflow
    _, graph = engine_workflow(proposal.workflow, validate_dispatch=False)
    parents = {}
    for edge in graph["edges"]:
        parents.setdefault(edge["to"], set()).add(edge["from"])
    frontier = list(proposal.steps)
    visited = set()
    while frontier:
        key = frontier.pop()
        for parent in sorted(parents.get(key, ())):
            if issue := decisions.get(parent):
                return f"{issue['name']} · {issue['reason']}。请确认沿用当前分配，或先调整上游。"
            if parent not in visited:
                visited.add(parent)
                frontier.append(parent)
    return None


def next_steps(harness, context, plan, verified):
    """One hop only. Pending work is a candidate for the model, never an authorization."""
    if not verified:
        return []
    parents = {}
    for edge in effective_workflow(context, plan)["edges"]:
        parents.setdefault(edge["to"], set()).add(edge["from"])
    roots = set(verified)
    adjacent = {key for key, inputs in parents.items() if inputs & roots} - roots
    if not adjacent:
        return []
    live = harness.observe(context, plan)
    active = {key for run in live["runs"] if run["state"] in ("running", "pending")
              for key in run.get("activeNodeIds", [])}
    ready = set(roots)
    for key, item in live["nodes"].items():
        ready.discard(key)
        if (item.get("status") == "ready" and not item.get("previousPlan") and not item.get("staleInputs")
                and all((item[name].get("verdict") == "pass" and not item[name].get("findingCount")
                         and item[name].get("action", "pass") == "pass")
                        or (name == "visualReview" and item[name].get("action") == "keep"
                            and (item[name].get("verdict") == "revise" or item[name].get("advisories")))
                        for name in ("visualReview", "consistencyReview") if name in item)):
            ready.add(key)
    ready -= active
    result = []
    for node in plan["nodes"]:
        key = node["id"]
        if key not in adjacent or key in active or key in live["nodes"]:
            continue
        missing = sorted(parents[key] - ready)
        routes = [dict(row, sourceId=parent) for parent in sorted(parents[key] & ready)
                  for row in live["nodes"].get(parent, {}).get("crewReturns", [])]
        routes.sort(key=lambda issue: not issue["needsDecision"])
        advice = [{"nodeId": parent, **live["nodes"][parent]["crewAdvice"]}
                  for parent in sorted(parents[key] & ready)
                  if live["nodes"].get(parent, {}).get("crewAdvice") and not live["nodes"][parent].get("staleInputs")]
        attention = [{"nodeId": parent, "detail": live["nodes"][parent]["crewAttention"]}
                     for parent in sorted(parents[key] & ready)
                     if live["nodes"].get(parent, {}).get("crewAttention") and not live["nodes"][parent].get("staleInputs")]
        result.append({"nodeId": key, "title": node["title"], "agent": node_creator(node),
                       **({"upstreamAttention": attention[:3]} if attention else {}),
                       **({"upstreamAdvice": advice[:3]} if advice else {}),
                       **({"crewReturns": routes[:3]} if routes else {}),
                       "missing": missing[:6], "available": not missing and not any(r["needsDecision"] for r in routes)})
    return sorted(result, key=lambda row: not row["available"])[:12]


def missing_media(task, records, root):
    """Check persisted media pointers, including retained files after cache cleanup."""
    from little_crew.runtime.node_workflow_media import media_path

    missing = []
    for step in task["steps"]:
        if step["artifact"] not in media_history.PRODUCTS or step["status"] not in ("verified", "unverified"):
            continue
        record = records.get(step["id"], {})
        if not record and task.get("state") == "needs-confirmation" and step["status"] == "unverified":
            # The engine stopped before executing downstream steps to request a new plan.
            continue
        if record.get("status") != "ready" and "status" in record:
            continue
        field = "video" if step["artifact"] == "shot.video" else "image"
        value = record.get("value")
        url = value.get(field) if isinstance(value, dict) else None
        try:
            if isinstance(url, str) and url and media_path(root, url).stat().st_size > 0:
                continue
        except (ValueError, OSError):
            pass
        missing.append(step["id"])
    return missing


def receipt(task, run, root):
    """One transition policy for node, episode and continuous production receipts."""
    records = (run.result or {}).get("nodes", {})
    verified = [s["id"] for s in task["steps"] if s["status"] == "verified"]
    state = task["state"]
    missing = missing_media(task, records, root) if root is not None and state in (
        "verified", "unverified", "needs-confirmation") and not task.get("diagnosis") else []
    review = any(step.get("visualCheck") or (step.get("repairCheck") or {}).get("status") not in (None, "sample_pass")
                 for step in task["steps"])
    retained = []
    if review and state == "unverified" and not task.get("error"):
        from little_crew.runtime.frame_acceptance import assess
        for step in task["steps"]:
            if step["status"] == "verified":
                continue
            rec = records.get(step["id"], {})
            value = rec.get("value") or {}
            report = value.get("visualReview") if isinstance(value, dict) else None
            if (step["artifact"] != "shot.image" or step["status"] != "unverified"
                    or (step.get("visualCheck") or {}).get("report") != "visualReview"
                    or rec.get("status") != "ready" or not isinstance(report, dict) or not report.get("contract")
                    or not value.get("image") or rec.get("retainedVersion") or step.get("repairCheck")
                    or ("consistencyReview" in value and not _clean(value["consistencyReview"]))
                    or assess(report, report["contract"], report.get("secondOpinion"))["action"] != "keep"):
                retained.clear()
                break
            retained.append(step["id"])
    if missing:
        transition = "missing"
    elif task.get("diagnosis") or task.get("checkOriginal") or run.state != "succeeded":
        transition = "blocked"
    elif retained:
        return {"transition": "advance", "verifiedNodes": verified, "missingMedia": [],
                "usableWithNotes": retained, "reason": "保留首帧与验收意见，继续制作。"}
    elif review:
        transition = "review"
    elif state == "needs-confirmation" and verified and (run.result or {}).get("replan"):
        transition = "expand"
    elif state == "verified" and verified:
        transition = "advance"
    else:
        transition = "blocked"
    return {"transition": transition, "verifiedNodes": [k for k in verified if k not in missing],
            "missingMedia": missing}


def _clean(report):
    return (isinstance(report, dict) and report.get("verdict") == "pass" and not report.get("error")
            and not report.get("samplingIssues") and not report.get("findings"))


def frame_progress(harness, context, requested, root, *, counts=None):
    """Verify the latest receipt for every storyboard frame, including prior rounds."""
    plan = build_engine_plan(context["request"])
    frames = {n["id"] for n in plan["nodes"] if n["artifact"] == "shot.image" and n.get("shotIdentity")}
    expected = requested or len(plan.get("shotLayout") or [])
    if not frames or len(frames) != expected:
        return "首帧尚未按目标展开，请核对镜头表与画布。"
    records = {}
    for key, record, run, current in harness._node_records(context, plan):
        if key in frames and key not in records and current:
            records[key] = record
    valid, usable, unreviewed = set(), set(), set()
    for key, rec in records.items():
        value = rec.get("value")
        if rec.get("status") != "ready" or not isinstance(value, dict) or not value.get("image"):
            continue
        if rec.get("retainedVersion") or (rec.get("repairCheck") and rec["repairCheck"].get("status") != "sample_pass"):
            continue
        checks = [value[name] for name in ("visualReview", "consistencyReview") if name in value]
        edit = context["edits"].get(key)
        requires_review = (edit.get("vision") if edit is not None and "vision" in edit
                           else context["request"].get("frameDefaults", {}).get("visionModel"))
        if (requires_review and "visualReview" not in value) or (context["request"].get("sharedBrief")
                and context["request"].get("frameDefaults", {}).get("visionModel")
                and not isinstance(value.get("visualReview"), dict)):
            continue
        primary = value.get("visualReview")
        if isinstance(primary, dict) and primary.get("contract"):
            from little_crew.runtime.frame_acceptance import assess
            outcome = assess(primary, primary["contract"], primary.get("secondOpinion"))
            if root is not None:
                from little_crew.runtime.production_review import collect
                try:
                    collect({"episodeId": plan.get("episodeId", ""), "nodes": [{"id": key, "artifact": "shot.image"}]},
                            records, root)
                except (ValueError, OSError, KeyError, TypeError):
                    continue
            if not outcome["usable"] or ("consistencyReview" in value and not _clean(value["consistencyReview"])):
                continue
            usable.add(key)
            if not outcome["strict"]:
                continue
        if all(_clean(report) for report in checks):
            usable.add(key)
            if primary is None:
                # File readiness alone is not evidence of visual quality.
                unreviewed.add(key)
            else:
                valid.add(key)
    if root is not None:
        task = {"steps": [{"artifact": "shot.image", "status": "verified", "id": key} for key in usable]}
        missing = missing_media(task, records, root)
        valid.difference_update(missing)
        usable.difference_update(missing)
        unreviewed.difference_update(missing)
    if counts is not None:
        counts.update(strict=len(valid), usable=len(usable), total=expected)
        if unreviewed:
            counts["unreviewed"] = len(unreviewed)
    if unreviewed:
        return (f"首帧可用 {len(usable)}/{expected} 张，未抽检 {len(unreviewed)} 张，"
                f"严格通过 {len(valid)} 张。")
    if len(valid) != expected:
        return (f"首帧可用 {len(usable)}/{expected} 张，其中严格通过 {len(valid)} 张，"
                f"带提示可用 {len(usable - valid)} 张。待核对 {expected - len(usable)} 张。")
    return None


def frame_reviews(plan, records):
    """Split by shot. Only validated, revision-bound findings can offer a repair."""
    from little_crew.runtime.frame_quality import review_priority
    reviews = []
    for node in plan["nodes"]:
        if node["artifact"] != "shot.image":
            continue
        rec = records.get(node["id"], {})
        value = rec.get("value") or {}
        reports = [value.get("visualReview")]
        if "consistencyReview" in value:
            reports.append(value["consistencyReview"])
        if (not rec.get("retainedVersion") and rec.get("repairCheck", {}).get("status", "sample_pass") == "sample_pass"
                and all(_clean(x) for x in reports) and review_priority(value).get("level") == "clear"):
            continue
        step = {**node, "visualCheck": {"report": "visualReview"}, "repairCheck": rec.get("repairCheck")}
        decision = visual_decision({"steps": [step]}, records)
        if any(not isinstance(x, dict) or x.get("samplingIssues") or
               (x.get("verdict") == "unverified" and not x.get("findings")) for x in reports):
            decision = {"kind": "recheck", "reason": "抽检未完成，请用原图补检，无需重新生成。"}
        elif any(x.get("verdict") == "unverified" for x in reports):
            decision = {"kind": "inspect", "reason": "可见细节不足，请对照原图和参考图人工核对。"}
        elif rec.get("retainedVersion") or not rec.get("mediaRevision"):
            decision = {"kind": "inspect", "reason": "请先核对原版本与返工记录。"}
        issues = [str(row.get("problem", ""))[:240] for report in reports if isinstance(report, dict)
                  for row in (report.get("findings") or []) if isinstance(row, dict)]
        priority = review_priority(value)
        if priority.get("level") == "clear":
            priority = {}
        elif (priority.get("assessment") or {}).get("repairBlocked"):
            decision = {"kind": "inspect", "reason": priority["label"]}
        secondary = (reports[0] or {}).get("secondOpinion") if isinstance(reports[0], dict) else None
        if secondary:
            decision["second"] = {k: secondary[k] for k in ("model", "state", "error", "findings", "verdict", "assessment") if k in secondary}
        if ((priority.get("assessment") or {}).get("action") == "keep" and all(_clean(x) for x in reports[1:])
                and not rec.get("repairCheck") and not rec.get("retainedVersion")):
            decision = {"kind": "keep", "reason": priority["label"]}
        reviews.append({**decision, "priority": priority, "episode": plan["episodeId"], "nodeId": node["id"], "title": node["title"],
                        "issues": issues[:8], "revision": rec.get("mediaRevision")})
    return reviews


def visual_decision(task, records):
    """Only unambiguous findings on one sampled image may produce a single-node proposal."""
    blocked = [s for s in task["steps"] if s.get("visualCheck") or (
        s.get("repairCheck") and s["repairCheck"].get("status") != "sample_pass")]
    if not blocked:
        return None
    item = blocked[0]
    result = {"kind": "inspect", "nodeId": item["id"], "title": item["title"],
              "reason": "抽检证据不足，请人工核对。"}
    if len(blocked) != 1:
        return {**result, "reason": f"{len(blocked)} 个节点需要核对，请选择先处理的节点。"}
    check = item.get("visualCheck") or {}
    if check.get("report") == "continuity.report":
        reason = "开场或跨镜画面存在差异，请在连续性报告中确认返工范围。" if check.get("verdict") == "revise" else "连续性证据不足，请核对待查镜头。"
        return {**result, "reason": reason}
    record = records.get(item["id"], {})
    attempt = record.get("repairAttempt", 0)
    if type(attempt) is not int or attempt >= media_history.MAX_REPAIRS:
        return {**result, "reason": "已达到本轮返工上限，请人工调整素材或镜头。"}
    if item.get("artifact") == "shot.video" or record.get("type") == "shot.video":
        from little_crew.runtime.video_repair import guidance
        clip = record.get("value") or {}
        hints = guidance(clip, record.get("repairCheck"))
        concerns = [r for r in hints if r["route"] != "note"]
        if not concerns:
            return result
        if len(concerns) > 1:
            return {**result, "reason": "本镜有多项待核对内容，请在视频节点按时段选择处理项。"}
        row = concerns[0]
        reason = row["label"] + " · " + row["action"]
        if (row["route"] != "retake" or attempt or record.get("repairCheck") or not record.get("mediaRevision")
                or check.get("report") != "visualReview" or clip.get("consistencyReview")):
            return {**result, "reason": reason if row["route"] != "retake" else "请先核对原片、参考和本次返工结果。"}
        pointer = dict(nodeId=item["id"], revision=record["mediaRevision"], report="visualReview", index=row["index"])
        return {**result, "kind": "repair", "pointer": pointer, "category": "action",
                "model": clip["visualReview"]["model"], "reason": reason}
    if item.get("repairCheck") and item["repairCheck"].get("status") != "sample_pass":
        return {**result, "reason": "返工后尚未通过复核，请先对比原图与新版本。"}
    value = record.get("value")
    if not isinstance(value, dict):
        return result
    from little_crew.runtime.frame_quality import review_priority
    priority = review_priority(value)
    if priority.get("level") == "verify":
        return {**result, "reason": priority["label"]}
    if (assessment := priority.get("assessment")) and assessment["action"] == "repair":
        matched = assessment["matched"]
        if len(matched) > 1 and len(matched) != len(value["visualReview"]["findings"]):
            return {**result, "reason": "多处严重偏差与建议混合，请逐项选择。"}
    if assessment and assessment["action"] == "keep":
        if "consistencyReview" in value and not _clean(value["consistencyReview"]):
            return {**result, "reason": "首帧可用，跨集一致性仍需复核。"}
        return {**result, "kind": "keep", "reason": priority["label"]}
    findings = []
    minor = False
    for name in ("visualReview", "consistencyReview"):
        report = value.get(name)
        if name not in value:
            continue
        if not isinstance(report, dict) or report.get("samplingIssues"):
            return result
        if report.get("verdict") == "pass" and not report.get("findings"):
            continue
        rows = report.get("findings")
        if (report.get("verdict") not in ("revise", "reject") or not isinstance(rows, list)
                or not rows or any(not isinstance(row, dict) for row in rows)):
            return result
        if any(row.get("severity") not in ("minor", "major") for row in rows):
            return result
        if all(row.get("severity") == "minor" for row in rows):
            minor = True
            continue
        try:
            generation_quality.selected_finding(record, {"report": name, "index": "all"})
        except (ValueError, TypeError):
            return result
        findings.extend((name, i, row) for i, row in enumerate(rows) if row["severity"] == "major")
    if not findings and not minor:
        return result
    if not findings:
        if priority.get("level") == "narrative":
            return {**result, "reason": "请对照开场构图核对叙事重点，原图已保留。"}
        return {**result, "reason": "只有轻微偏差，已保留当前版本，请决定是否调整。"}
    name, index, issue = findings[0]
    if len(findings) != 1:
        # One coherent group can be addressed by a single render, not one per finding.
        if (len({(n, row["sample"]) for n, _, row in findings}) != 1
                or len({row["problem"].strip() for _, _, row in findings}) != len(findings)
                or any(row.get("sample") != issue["sample"] for row in value[name]["findings"])):
            return {**result, "reason": "存在多处严重问题，请选择需要优先修复的一项。"}
        index = "all"
    pointer = {"nodeId": item["id"], "revision": record.get("mediaRevision"), "report": name, "index": index}
    if index == "all":
        return {**result, "kind": "repair", "pointer": pointer, "category": "other",
                "model": value[name]["model"], "reason": "同一张图有多处明确问题，建议合并一次返工并复核。"}
    return {**result, "kind": "repair", "pointer": pointer, "category": issue.get("category", "other"),
            "model": value[name]["model"], "reason": "抽检发现一处严重问题，建议只返工这个节点。"}


def _reference_plan(context, plan, target, category):
    """Only add an absent reference if the resulting graph really feeds this shot."""
    request = context["request"]
    if (not isinstance(category, str) or category not in _REFERENCES or request.get("manual") or plan.get("shotMode") != "storyboard"
            or target.get("freeCreation") or target["artifact"] != "shot.image"):
        return None
    artifact, role, title = _REFERENCES[category]
    edit = context["edits"].get(target["id"], {})
    if any(edit.get(k) for k in ("referenceImages", "referenceImage", "seriesReferenceIds", "seriesAssetId")):
        return None
    products = _selection(request, plan["scriptDecision"]["mode"])
    if artifact in products:
        return None
    products = list(dict.fromkeys([*(request.get("products") or sorted(products)), artifact]))
    candidate = {**context, "request": {**request, "products": products}}
    after = build_engine_plan(candidate["request"])
    if not any(e["to"] == target["id"] and e["label"] == artifact for e in effective_workflow(candidate, after)["edges"]):
        return None
    return products, role, title


def propose_adjustment(harness, context, plan, decision, *, allow_roles):
    pointer = decision["pointer"]
    director_visual_repair.resolve(harness, context, plan, pointer)
    target = next(n for n in plan["nodes"] if n["id"] == pointer["nodeId"])
    supplement = _reference_plan(context, plan, target, decision["category"]) if allow_roles else None
    if supplement:
        products, role, title = supplement
        reason = f"「{target['title']}」缺少{title}。建议先请{role}补参考，再核对这个镜头。"
        card = director_batch.propose_batch_changes(
            harness, context, [{"op": "plan", "products": products}], preserve_existing=True, summary=reason)
        decision.update(kind="reference", role=role, reason=reason)
    else:
        card = harness.propose_visual_repair(context, pointer, restricted_targets={pointer["nodeId"]})
    if card.get("kind") != "proposal":
        raise ValueError(card.get("reply") or "需要人工核对返工范围。")
    label = "同图合并" if pointer["index"] == "all" else f"第 {pointer['index'] + 1} 项"
    card["diff"].insert(0, {"label": "抽检来源", "nodeId": target["id"],
                            "after": f"{target['title']} · {decision['model']} · {label}"})
    return {**card, "adjustment": pointer, "continueGoal": True, "autoApply": False, "autoRun": False}
