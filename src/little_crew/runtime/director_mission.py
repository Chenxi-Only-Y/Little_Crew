"""Read-only production breakdowns and delivery receipts derived from canvas evidence."""
from __future__ import annotations

from graphlib import CycleError, TopologicalSorter

from little_crew.runtime.engine_canvas import build_engine_plan, effective_workflow, inspection_edges, node_creator


def requirements(context, plan, layout, inspect=False):
    parents={n["id"]:[] for n in plan["nodes"]}
    # Draft nodes can still lack a model. Show planned wiring without invoking runtime validation.
    edges=inspection_edges(context,plan) if inspect else (plan if layout else effective_workflow(context,plan))["edges"]
    for edge in edges:
        src,dst=edge["from"],edge["to"]
        if src in parents and dst in parents and src not in parents[dst]:
            parents[dst].append(src)
    return parents


def breakdown(context, plan, targets, *, expand=False, live=None, layout=False):
    """Parallel waves are descriptive. Only the existing execution scheduler dispatches tasks."""
    nodes={n["id"]:n for n in plan["nodes"]}
    parents=requirements(context,plan,layout,inspect=expand and not layout)
    selected=set(targets)
    if not selected or selected-nodes.keys():
        raise ValueError("请先指定当前画布上实际存在的交付节点")
    if expand:
        stack=list(selected)
        while stack:
            for parent in parents[stack.pop()]:
                if parent not in selected:
                    selected.add(parent)
                    stack.append(parent)
    # Preserve layout order within a parallel wave.
    deps={key:[p for p in parents[key] if p in selected] for key in nodes if key in selected}
    try:
        order=list(TopologicalSorter(deps).static_order())
    except CycleError:
        raise ValueError("执行路径中出现循环依赖，请先检查接线") from None
    levels={}
    steps=[]
    live=live or {}
    active={k for run in live.get("runs",[]) if run.get("state") in ("running","pending")
            for k in run.get("activeNodeIds",[])}
    for key in order:
        n=nodes[key]
        level=1+max((levels[p] for p in deps[key]),default=0)
        levels[key]=level
        status=live.get("nodes",{}).get(key,{})
        state="planned"
        if key in active:
            state="running"
        elif status.get("previousPlan") or status.get("staleInputs"):
            state="stale"
        elif status.get("status") in ("ready","failed","blocked"):
            state=status["status"]
        inputs=[{"nodeId":p,"title":nodes[p]["title"],"role":node_creator(nodes[p]),
                 "external":p not in selected} for p in parents[key]]
        steps.append(dict(nodeId=key,title=n["title"],role=node_creator(n),artifact=n["artifact"],
                          level=level,state=state,inputs=inputs[:8],inputCount=len(inputs)))
    return {"count":len(steps),"waves":max(levels.values()),"steps":steps}


def stage_card(context, proposal, card):
    """Scope the draft to its actual operation. A downstream impact is not an order to run."""
    if card["op"] not in ("run","retry","rework","plan","add","edit","batch","link","unlink"):
        return None
    updated={**context,**{k:v for k,v in proposal.change.items() if k in ("request","edits")}}
    plan=build_engine_plan(updated["request"])
    ids={n["id"] for n in plan["nodes"]}
    if proposal.workflow:
        selected=set(proposal.steps)
    else:
        selected={n["id"] for n in card.get("affected",[]) if n.get("defaultSelected")}
        selected.update(n["id"] for n in card.get("previewNodes",[]))
    if not selected & ids:
        return None
    stages=breakdown(updated,plan,selected & ids,layout=not proposal.workflow)
    return {**stages,"mode":"run" if proposal.workflow else "layout"}


def delivery(task,outcome):
    missing=set(outcome.get("missingMedia",[]))
    passed=set(outcome.get("verifiedNodes",[]))
    advisory=set(outcome.get("usableWithNotes",[]))
    steps=[]
    for row in task["steps"]:
        key=row["id"]
        state=("missing" if key in missing else "verified" if key in passed else
               "advisory" if key in advisory else "review" if row.get("visualCheck") or row.get("repairCheck")
               else row["status"] if row["status"] in ("failed","blocked") else "unverified")
        steps.append(dict(nodeId=key,title=row.get("title") or key,state=state,artifact=row["artifact"]))
    return dict(runId=task["runId"],steps=steps,expected=len(steps),accepted=len(passed|advisory))


def recovery(task, outcome):
    """A provider reconciliation always takes precedence over a replacement generation."""
    if task.get("checkOriginal") or task.get("continuedBy"):
        return dict(kind="original",label="核对原任务",runId=task.get("continuedBy") or task["runId"],
                    reason="原任务的受理或下载状态尚待核对，未重新提交。")
    if outcome["transition"]=="missing":
        return dict(kind="original",label="检查文件与原任务",runId=task["runId"],
                    reason="产物文件缺失或为空，请先检查原任务。")
    diagnosis=task.get("diagnosis") or {}
    if diagnosis.get("reviewFindings") or outcome["transition"]=="review":
        return dict(kind="review",label="核对审片意见",runId=task["runId"])
    if outcome["transition"]!="blocked":
        return None
    failed=[step for step in task["steps"] if step["status"]=="failed" and
            not step["artifact"].startswith(("compliance.","review."))]
    if failed and task["state"]=="failed":
        return dict(kind="retry",label="预览单节点重试",runId=task["runId"],
                    nodeIds=[s["id"] for s in failed])
    return dict(kind="inspect",label="查看任务记录",runId=task["runId"])


def summarize(detail):
    """Keep only bounded action-relevant details in the model context."""
    result={k:v for k,v in detail.items() if k not in ("assignment","deliveries")}
    if plan:=detail.get("assignment"):
        result["assignment"]={k:plan[k] for k in ("count","waves","mode")}
    if queue:=detail.get("deliveries"):
        result["previousOutputs"]=[dict(runId=item["runId"],accepted=item["accepted"],expected=item["expected"],
                                        unresolved=[step for step in item["steps"] if step["state"] not in
                                                    ("verified","advisory")][:5]) for item in queue[-3:]]
    return result


def verify_retry(owner, db, row, goal_id, node_id, run_id):
    """Recheck the original run both before offering a retry and at confirmation."""
    import json
    from little_crew.runtime.director_session_types import SessionConflict

    goal=db.execute("SELECT * FROM goals WHERE session=? AND id=?", (row["id"],goal_id)).fetchone()
    if (not goal or goal["phase"]!="failed" or goal["run_id"]!=run_id or goal["version"]!=row["version"]
            or not isinstance(node_id,str)):
        raise SessionConflict("失败记录与当前画布不一致，请重新检查。")
    original=json.loads(goal["detail"]).get("recovery") or {}
    if original.get("kind")!="retry" or node_id not in original.get("nodeIds",[]):
        raise SessionConflict("该节点不属于可重试的失败项。")
    task=owner.harness.task(run_id)
    if not task or task.get("checkOriginal") or task.get("continuedBy") or task.get("state")!="failed":
        raise SessionConflict("请核对原任务和供应商记录，暂不重新生成。")
    context=json.loads(row["context"])
    plan=build_engine_plan(context["request"])
    run=owner._runs.get(run_id)
    if (not run or task["planHash"]!=plan["hash"] or not owner.harness._canvas_runs(context,plan,[run])
            or not any(s["id"]==node_id and s["status"]=="failed" for s in task["steps"])):
        raise SessionConflict("任务已失效，请核对当前画布。")
    for other,_ in owner.harness._canvas_runs(context,plan):
        if other.run_id==run_id:
            continue
        if (node_id in other.active_node_ids or
                other.created_at>=run.created_at and (node_id in (other.result or {}).get("nodes",{})
                    or any(s.get("id")==node_id for s in (other.director_task or {}).get("steps",[])))):
            raise SessionConflict("这个节点已有其他运行或更新的结果，请先核对。")
    return context


def preview_retry(owner, session_id, body):
    import json
    from little_crew.runtime import director_policy
    from little_crew.runtime.director_session_types import SessionConflict

    goal_id=owner._key(body.get("retryGoalId"))
    run_id=owner._key(body.get("runId"))
    target=body.get("nodeId")
    with owner._lock, owner.journal.connect(write=True) as db:
        row=owner._session(db,session_id)
        if row["version"]!=body.get("expectedPlanVersion"):
            raise SessionConflict("画布已更新，请先同步。")
        context=verify_retry(owner,db,row,goal_id,target,run_id)
        link=dict(goalId=goal_id,runId=run_id,nodeId=target)
        for prior in db.execute("""SELECT card,status FROM actions WHERE session=?
                      AND json_extract(card,'$.retryOf.goalId')=? AND json_extract(card,'$.retryOf.nodeId')=?""",
                      (session_id,goal_id,target)):
            if prior["status"]=="pending":
                return json.loads(prior["card"])
            if prior["status"]!="rejected":
                raise SessionConflict("重试已提交，请先核对新任务。")
        from little_crew.runtime.director_capabilities import channel_for
        seed=json.loads(owner._action(db,session_id,goal_id)["proposal"])["change"]
        local=channel_for({},seed.get("message","")) in {"local","comfyui"}
        draft=owner.harness.propose({"message":"预览失败节点重试","context":context,"brief":None},
             node_references={},restricted_targets={target},allowed_actions=director_policy.TOOL_ACTIONS["rerun"],
             from_model=True,tool="rerun",local_only=local,change_action={"op":"retry","target":target,"scope":"node"})
        if draft.get("kind")!="proposal":
            raise ValueError("该节点暂不能单独重试，请检查上游输入。")
        if any(item["id"]!=target for item in draft.get("affected",[]) if item.get("defaultSelected")):
            owner.harness.detach(draft["id"])
            raise SessionConflict("本次重试还涉及其他节点，未提交。请核对上游。")
        draft.update(retryOf=link,highRisk=True,continueGoal=False)
        draft["risks"]=["只重试所选失败节点。确认后可能产生新的模型费用。",*draft.get("risks",[])]
        card=owner._save_card(db,row,context,draft,workflow_automation="suggest")
        if (not card.get("assignment") or card["assignment"]["count"]!=1
                or card["assignment"]["steps"][0]["nodeId"]!=target):
            raise SessionConflict("重试会启动额外的上游节点，已停止。请先核对原产物。")
        db.execute("INSERT INTO goals(id,session,version,phase,action_id) VALUES (?,?,?,?,?)",
                   (card["id"],session_id,row["version"],"waiting_approval",card["id"]))
        owner._goal_transition(db,owner._goal(db,card["id"]),"waiting_approval",
                               detail={"op":"retry","assignment":card.get("assignment"),"objective":"重试 · "+card["assignment"]["steps"][0]["title"]})
        return json.loads(owner._action(db,session_id,card["id"])["card"])
