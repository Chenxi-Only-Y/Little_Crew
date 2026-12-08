"""Verify an approved director task against the engine's recorded results."""

from __future__ import annotations

from typing import Any, Mapping

from little_crew.runtime.director_diagnosis import diagnose_task


def task_snapshot(run: Any, control: str | None) -> dict:
    task = run.director_task
    result = run.result or {}
    artifacts = result.get("nodes", {})
    active = set(run.active_node_ids) if run.state == "running" else set()
    terminal = run.state not in {"pending", "running"}
    changed_plan = bool(result.get("replan"))
    stopped = (result.get("reason") or run.error) == "运行已停止"
    matches_plan = result.get("planHash") == task["planHash"]
    steps = []
    for step in task["steps"]:
        node_id = step["id"]
        artifact = artifacts.get(node_id, {})
        status = artifact.get("status")
        value = artifact.get("value")
        if status == "ready" and matches_plan and artifact.get("type") == step["artifact"] and value is not None:
            status = "verified"
        elif status == "ready":
            status = "unverified"
        elif status is None:
            status = "running" if node_id in active else "unverified" if terminal else "waiting"
        gate = step["artifact"].startswith("review.") or step["artifact"] == "compliance.report"
        verdict = (value.get("effectiveVerdict") or value.get("verdict")) if gate and isinstance(value, dict) else None
        steps.append({**step, "status": status, "error": artifact.get("error"), "verdict": verdict if isinstance(verdict, str) else None,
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
    if diagnosis := diagnose_task(payload, run):
        payload["diagnosis"] = diagnosis
    return payload
