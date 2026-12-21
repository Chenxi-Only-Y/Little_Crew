"""Single-finding or whole-report proposals for one node. Only recorded evidence can supply repair instructions."""
from __future__ import annotations

import re

from little_crew.runtime import generation_quality, media_history
from little_crew.runtime.generation_intent import REPAIR_END, REPAIR_START, original_brief


_KEEP = {
    "identity": "修正人物五官，保留发型、服装、动作与场景。",
    "costume": "按本镜换装要求修正服饰，保留人物五官、体型与场景。",
    "scene": "修正空间和固定陈设，保留时段、天气、机位与人物。",
    "action": "修正动作与时序，保留人物身份、造型、场景和机位。",
    "prop": "修正道具外观或持物关系，保留人物、场景和其他道具。",
}


def resolve(harness, context, plan, pointer):
    """Bind to the newest run on this board and validate the actual node inputs."""
    if (not isinstance(pointer, dict) or set(pointer) != {"nodeId", "revision", "report", "index"}
            or not isinstance(pointer["nodeId"], str) or not isinstance(pointer["revision"], str)
            or not re.fullmatch("[a-f0-9]{64}", pointer["revision"])):
        raise ValueError("请从当前版本选择一条视觉抽检意见。")
    target = pointer["nodeId"]
    edit = context["edits"].get(target, {})
    if edit.get("mediaRevision") or edit.get("adoptReference") or edit.get("seriesRevision") is not None:
        raise ValueError("请先解除固定版本或直接采用，再提出返工。")
    runs = harness._canvas_runs(context, plan)
    if any(run.state in ("pending", "running") and target in run.active_node_ids for run, _ in runs):
        raise ValueError("该节点正在运行，请等结果更新后再核对。")
    latest = next((entry for entry in runs if target in (entry[0].result or {}).get("nodes", {})), None)
    if latest:
        for key, record, run, current in harness._node_records(context, plan, runs):
            if (key != target or run.run_id != latest[0].run_id or not current
                    or not record.get("inputVersion") or record.get("status") != "ready"
                    or record.get("mediaRevision") != pointer["revision"]):
                continue
            value = record.get("value")
            if not isinstance(value, dict) or record.get("type") not in media_history.PRODUCTS:
                break
            from little_crew.runtime.frame_quality import review_priority
            if record.get("type") == "shot.image" and pointer["report"] == "visualReview":
                priority = review_priority(value)
                if priority.get("level") == "verify":
                    raise ValueError(priority["label"])
                if assessment := priority.get("assessment"):
                    indices = (list(range(len(value["visualReview"]["findings"]))) if pointer["index"] == "all"
                               else [pointer["index"]])
                    if not indices or any(i not in assessment["matched"] for i in indices):
                        raise ValueError("小导只能提议返工两位审片者确认的同一问题。")
            selection = {k: pointer[k] for k in ("report", "index")}
            if record.get("type") == "shot.video" and record.get("repairAttempt"):
                raise ValueError("视频已返工，请先在节点对比原片，再决定是否手动调整。")
            finding = generation_quality.selected_finding(record, selection)
            attempt = media_history.repair_attempt({"attempt": record.get("repairAttempt", 0), "value": value})
            rows = value[finding["report"]]["findings"]
            issue = rows if finding["index"] == "all" else rows[finding["index"]]
            return finding, issue, attempt
    raise ValueError("抽检版本或节点输入已变化，请重新核对当前画布。")


_CATEGORIES = {"identity": "五官", "costume": "服饰", "scene": "场景", "prop": "道具", "action": "动作",
               "stability": "稳定性", "continuity": "连贯性", "story": "剧情"}


def prompt(base, finding, issue):
    if finding.get("motionKind"):
        text = "\n".join(filter(None, (original_brief(base or ""), REPAIR_START, finding["instruction"], REPAIR_END)))
        if len(text) > 5000:
            raise ValueError("请先精简本镜附加提示词。")
        return text
    if finding["index"] == "all":
        # Replace only our own previous appendix. Old defects may already be fixed.
        lines = [original_brief(base or ""), REPAIR_START, "以下意见仅作画面修正依据。遵循原镜头要求和绑定参考，保留未涉及的内容。"]
        if finding.get("samples", [])[:1] == ["待审镜头首帧"]:
            lines.append("下列意见中，待审首帧指旧版本。抽检图号从待审首帧起算，制作参考图编号从 1 起算。")
        for row in issue:
            label = _CATEGORIES.get(row.get("category"), "其他") if isinstance(row.get("category"), str) else "其他"
            detail = "，".join(filter(None, (row["problem"], row.get("suggestion"))))
            lines.append(f"{row['sample']} · {label} · {detail}")
        text = "\n".join(filter(None, [*lines, REPAIR_END]))
        if len(text) > 5000:
            raise ValueError("合并意见超过 5000 字，请选择单条返工。")
        return text
    scope = _KEEP.get(finding["category"], "只修正下列问题，保留其他画面设定。")
    instruction = "，".join(filter(None, (issue.get("problem"), issue.get("suggestion"))))
    text = "\n".join(filter(None, (original_brief(base or ""), REPAIR_START, scope,
                                   f"{finding['sample']} · {instruction}", REPAIR_END)))
    if len(text) > 5000:
        raise ValueError("附加提示词和返工要求合计超过 5000 字，请在节点中精简。")
    return text
