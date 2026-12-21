"""Verify an approved director task against the engine's recorded results."""

from __future__ import annotations

from typing import Any, Mapping

from little_crew.runtime.crew_handoff import review_incomplete
from little_crew.runtime.director_diagnosis import diagnose_task
from little_crew.runtime.media_history import PRODUCTS as MEDIA_PRODUCTS


def task_snapshot(run: Any, control: str | None) -> dict:
    task = run.director_task
    result = run.result or {}
    artifacts = result.get("nodes", {})
    active = set(run.active_node_ids) if run.state == "running" else set()
    terminal = run.state not in {"pending", "running"}
    changed_plan = bool(result.get("replan"))
    stopped = result.get("cancelled") is True or (result.get("reason") or run.error) == "运行已停止"
    matches_plan = result.get("planHash") == task["planHash"]
    steps = []
    for step in task["steps"]:
        node_id = step["id"]
        artifact = artifacts.get(node_id, {})
        status = artifact.get("status")
        value = artifact.get("value")
        if status == "ready" and matches_plan and artifact.get("type") == step["artifact"] and (
                value is not None and (not isinstance(value, (str,dict,list)) or bool(value.strip() if isinstance(value,str) else value))):
            status = "verified"
        elif status == "ready":
            status = "unverified"
        elif status is None:
            status = "running" if node_id in active else "unverified" if terminal else "waiting"
        repair = artifact.get("repairCheck") if status == "verified" else None
        if status == "verified" and node_id == task.get("repairTarget") and (
                not repair or not artifact.get("mediaRevision") or not artifact.get("repairAttempt")
                or any(repair.get(k) != v for k, v in task["repairFinding"].items())):
            repair = {**task["repairFinding"], "status": "unverified"}
        if artifact.get("retainedVersion") and repair:
            repair = {**repair, "status": "needs_review"}
        if repair and repair.get("status") != "sample_pass":
            status = "unverified"
        visual = None
        if isinstance(value, dict) and status == "verified" and step["artifact"] in MEDIA_PRODUCTS:
            for key in ("visualReview", "consistencyReview"):
                report = value.get(key)
                if key not in value:
                    continue
                if not isinstance(report, dict):
                    report = {}
                verdict = report.get("verdict")
                if step["artifact"] == "shot.video" and key == "visualReview":
                    from little_crew.runtime.video_repair import advisory_pass
                    if advisory_pass(report):
                        continue
                if verdict == "pass" and not report.get("samplingIssues") and not report.get("findings") and not report.get("error"):
                    contract = report.get("contract")
                    if step["artifact"] != "shot.image" or key != "visualReview" or not contract:
                        continue
                    from little_crew.runtime.frame_acceptance import assess
                    if isinstance(contract, dict) and contract.get("hash") and assess(report, contract, report.get("secondOpinion"))["strict"]:
                        continue
                visual = {"report": key, "model": report.get("model"),
                          "verdict": verdict if verdict in ("revise", "reject") else "unverified"}
                status = "unverified"
                break
        if status == "verified" and step["artifact"] == "continuity.report":
            pairs = value.get("pairs") if isinstance(value, dict) else None
            checks = [p.get("status") if isinstance(p, dict) else None for p in pairs] if isinstance(pairs, list) else []
            if not checks or any(item != "pass" for item in checks):
                visual = {"report": "continuity.report", "verdict": "revise" if "revise" in checks else "unverified"}
                status = "unverified"
        gate = step["artifact"].startswith("review.") or step["artifact"] == "compliance.report"
        verdict = (value.get("effectiveVerdict") or value.get("verdict")) if gate and isinstance(value, dict) else None
        if gate and review_incomplete(step["artifact"], value):
            verdict = None
            if status == "verified":
                status = "unverified"
                visual = {"report": step["artifact"], "verdict": "unverified"}
        steps.append({**step, **({"visualCheck": visual} if visual else {}),
                      **({"repairCheck": repair, "repairRevision": artifact.get("mediaRevision"),
                          "repairAttempt": artifact.get("repairAttempt")} if repair else {}), "status": status, "error": artifact.get("error"), "verdict": verdict if isinstance(verdict, str) else None,
                      "evidence": artifact.get("evidence"), "cacheHit": artifact.get("cacheHit"),
                      "seconds": artifact.get("seconds"), "costCny": artifact.get("costCny")})
    if not terminal:
        state = {"pausing": "pause-requested", "paused": "paused", "cancelled": "stop-requested"}.get(control, run.state)
    elif run.state == "unknown":
        state = "unverified"
    elif stopped:
        state = "stopped"
    elif run.state == "failed" or any(step["status"] in {"failed", "blocked"} for step in steps):
        state = "failed"
    elif changed_plan:
        state = "needs-confirmation"
    else:
        state = "verified" if steps and all(step["status"] == "verified" for step in steps) else "unverified"
    payload = {"runId": run.run_id, "planHash": task["planHash"], "proposalId": task["proposalId"], "state": state,
               "followup": task.get("followup", "运行全图"),
               "steps": steps, "stage": run.stage, "error": run.error or result.get("reason"),
               "seconds": round(run.finished_at - run.created_at, 2) if run.finished_at else None,
               "trace": [{key: event[key] for key in ("at", "stage", "nodeId", "nodeStatus") if key in event}
                         for event in run.events if isinstance(event, Mapping)][-80:]}
    if terminal and getattr(run, "receipts", None) and run.needs_reconciliation():
        payload["checkOriginal"] = True
    if diagnosis := diagnose_task(payload, run):
        payload["diagnosis"] = diagnosis
    return payload
