"""Reconstruct immutable canvas inputs after an interrupted or failed workflow."""
from __future__ import annotations

from pathlib import Path

from little_crew.runtime import media_history
from little_crew.runtime.run_registry import RunRegistry, RunState, latest_retrievals


def text_outputs(runs, source_id, by_node, versions, media_root):
    """Recover original producer results even when the shared cache was cleared or replaced."""
    from little_crew.runtime.engine_node_cache import _restore, fingerprint

    source = runs.get(source_id)
    parents = {**source.context.get("resumeText", {})}
    for key, row in (source.result or {}).get("nodes", {}).items():
        if (key in by_node and by_node[key].get("engine") == "text" and row.get("status") == "ready"
                and row.get("contentHash") and row.get("value") is not None and not by_node[key].get("textRevision")):
            parents[key] = source_id
    restored = {}
    for key, run_id in parents.items():
        origin = runs.get(run_id)
        if (not origin or origin.kind != "engine-workflow" or origin.workflow_board != source.workflow_board
                or key not in by_node or by_node[key].get("engine") != "text"):
            raise ValueError("无法确认原任务的文字来源，请核对画布。")
        row = (origin.result or {}).get("nodes", {}).get(key, {})
        try:
            if (row.get("status") != "ready" or row.get("inputVersion") != versions[key]
                    or row["type"] != by_node[key]["output"]
                    or fingerprint(row["value"], media_root) != row["contentHash"]):
                raise ValueError()
            restored[key] = {**row, "runId": run_id, "restored": _restore(row["type"], row["value"])}
        except (TypeError, OSError, KeyError, ValueError, AttributeError) as exc:
            raise ValueError("原任务文字产物或版本已变化，已停止续跑。") from exc
    return restored


def restore(runs: RunRegistry, source_id: str, board: str, checkpoint: dict, by_node: dict,
            cache_dir: Path, media_root: Path) -> tuple[dict, dict, set]:
    """Load only original versions. No provider code or model authorization belongs here."""
    source = runs.get(source_id) if isinstance(source_id, str) else None
    if (source is None or source.kind != "engine-workflow" or source.workflow_board != board
            or source.state not in (RunState.INTERRUPTED, RunState.FAILED) or not source.recovery
            or source.recovery.get("signature") != checkpoint["signature"]):
        raise ValueError("原任务无法续跑，或画布计划及参数已经变更。请确认当前画布后重新运行。")
    recovered = source.recovered_versions(latest_retrievals(runs.all()))
    if source.unsettled_jobs() - recovered.keys():
        raise ValueError("原任务仍有未核对的请求。请先到任务中心取回原产物，未重新提交。")
    if checkpoint["scope"].get("repairBatch") or checkpoint["scope"].get("repairFrom"):
        raise ValueError("返工任务请从原版本重新核对并确认。")
    snapshots = {}
    ready = {key: item for key, item in (source.result or {}).get("nodes", {}).items()
             if item.get("status") == "ready"}
    # Carry pinned versions forward even if this continuation is interrupted before dispatch.
    pinned = {**source.context.get("resumeVersions", {}),
              **{k: item["mediaRevision"] for k, item in ready.items() if item.get("mediaRevision")},
              **recovered}
    for key, revision in pinned.items():
        if key not in by_node:
            raise ValueError("画布中缺少原任务节点，请重新核对。")
        version = media_history.read(cache_dir, media_root, board, by_node[key], revision)
        # Existing ready versions may predate receipt metadata in media history.
        # Join by the original immutable revision, never by the current node title.
        origin = runs.get(version.get("runId"))
        if origin and origin.workflow_board == board and key in origin.receipts:
            record = (origin.result or {}).get("nodes", {}).get(key, {})
            receipt = origin.receipts[key]
            if record.get("mediaRevision") == revision and receipt.get("taskId"):
                version["evidence"] = {**version.get("evidence", {}), "sourceRunId": origin.run_id,
                                       **{k: receipt[k] for k in ("taskId", "model", "workflow", "requestHash")
                                          if receipt.get(k)}}
        snapshots[key] = {**version, "resumeRevision": revision}
    return snapshots, pinned, set(ready) | set(pinned) | set(source.context.get("resumeReady", ()))
