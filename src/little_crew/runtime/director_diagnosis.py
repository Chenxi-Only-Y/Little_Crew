"""Read-only post-run failure and review rejection diagnosis for the workbench director."""

from __future__ import annotations

from typing import Any, Mapping

from little_crew.runtime import director_policy

_NON_TERMINAL_STATES = frozenset({
    "pending", "waiting", "running", "pause-requested", "paused", "stop-requested", "stopped",
})


def _is_gate(artifact: str) -> bool:
    return artifact.startswith("review.") or artifact == "compliance.report"


def _finding_summary(item: Any) -> str:
    if isinstance(item, str):
        return item.strip()[:220]
    if isinstance(item, Mapping):
        parts = [str(item.get(key) or "").strip()
                 for key in ("problem", "issue", "title", "reason", "suggestion")
                 if item.get(key)]
        if parts:
            return "：".join(parts)[:240]
        return str(dict(item))[:240]
    return str(item)[:220]


def diagnose_task(task: Mapping[str, Any], run: Any) -> dict | None:
    """Build a read-only diagnostic summary when a terminal run has failures or review rejections."""
    state = str(task.get("state") or "")
    if state in _NON_TERMINAL_STATES:
        return None
    steps = list(task.get("steps") or ())
    artifacts = (getattr(run, "result", None) or {}).get("nodes", {})

    failed_steps: list[dict[str, str]] = []
    review_findings: list[dict[str, Any]] = []
    quick_rerun_node: str | None = None

    for step in steps:
        node_id = str(step.get("id") or "")
        title = str(step.get("title") or node_id)
        artifact = str(step.get("artifact") or "")
        status = str(step.get("status") or "")
        record = artifacts.get(node_id) or {}
        if status == "failed":
            err = director_policy.redact(str(step.get("error") or record.get("error") or "执行失败"))[:300]
            failed_steps.append({"nodeId": node_id, "title": title, "artifact": artifact, "error": err})
            if quick_rerun_node is None and not _is_gate(artifact):
                quick_rerun_node = node_id
        verdict = str(step.get("verdict") or "").strip().lower()
        if _is_gate(artifact) and verdict in {"reject", "revise"}:
            value = record.get("value") if isinstance(record.get("value"), Mapping) else {}
            raw_findings = value.get("findings") or value.get("issues") or []
            findings = [_finding_summary(item) for item in raw_findings[:4] if item]
            unchecked = [str(item)[:100] for item in (value.get("unchecked") or ())[:4]]
            review_findings.append({
                "nodeId": node_id, "title": title, "verdict": verdict,
                "findings": director_policy.redact(findings),
                "unchecked": director_policy.redact(unchecked),
            })

    if task.get("checkOriginal") and not review_findings:
        return {
            "kind": "check_original", "runId": task["runId"],
            "headline": "请先在任务中心核对原任务，已有产物可直接取回。",
            "failedSteps": failed_steps, "reviewFindings": [], "quickRerunNodeId": None,
            "suggestedPrompt": "请核对原任务和下载状态，保留原产物。",
        }
    if not failed_steps and not review_findings:
        return None

    run_id = str(task.get("runId") or "")
    if failed_steps:
        kind = "failed"
        first = failed_steps[0]
        headline = f"{first['title']} 失败：{first['error'][:80]}"
        names = "、".join(f"{item['title']}({item['nodeId']})" for item in failed_steps[:3])
        suggested_prompt = (
            f"任务 {run_id} 中 {names} 执行失败。"
            "请先核对完整报错和上游产物，分析根因并给出合规的返修或参数调整提案卡。"
        )
    else:
        worst = review_findings[0]
        kind = "review_rejected" if worst["verdict"] == "reject" else "review_revise"
        verdict_label = "退回" if worst["verdict"] == "reject" else "需修改"
        headline = f"{worst['title']} 判定「{verdict_label}」"
        if worst["findings"]:
            headline += f"：{worst['findings'][0][:80]}"
        suggested_prompt = (
            f"任务 {run_id} 中独立审片/合规节点 {worst['title']}({worst['nodeId']}) 给出「{verdict_label}」结论。"
            "请先用 read_artifact 读取完整审片报告和对应上游产物，说明具体问题并提出受影响上游节点的返工提案卡（注意不得删除或跳过审片门禁）。"
        )

    return {
        "kind": kind,
        "runId": run_id,
        "headline": headline,
        "failedSteps": failed_steps,
        "reviewFindings": review_findings,
        "quickRerunNodeId": quick_rerun_node,
        "suggestedPrompt": suggested_prompt,
    }
