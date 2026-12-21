"""Ground director decisions in the current engine contracts and execution graph."""

from __future__ import annotations

from collections import Counter

from little_crew.runtime.director_context import json_bytes
from little_crew.runtime.engine_canvas import node_creator, CATALOG, PRODUCTS, _ports, inspection_edges


def catalog(artifact: str | None = None) -> dict:
    if artifact and artifact not in PRODUCTS:
        raise ValueError("未知产物类型，请不带 artifact 读取 catalog。")
    from little_crew.agent import blender_plugin
    from little_crew.runtime import editor_backend
    products = {}
    for key, product in PRODUCTS.items():
        if key == "episode.master" and not editor_backend.enabled():
            if artifact == key:
                editor_backend.require_enabled()
            continue
        if key == "previs.layouts" and not blender_plugin.enabled():
            if artifact == key:
                raise ValueError(blender_plugin.DISABLED)
            continue
        if artifact and key != artifact:
            continue
        products[key] = {field: product[field] for field in ("title", "engine", "provider", "scope")}
        if artifact:
            ports = _ports(key)
            products[key].update(controls=product.get("controls", []), required=ports["required"],
                                 optional=ports["optional"], references=product.get("references", []))
    free = {kind: item for kind, item in CATALOG["freeCreation"].items() if item["artifact"] in products}
    result = {"products": products, "freeCreation": free, "protected": CATALOG["gateArtifacts"]}
    if artifact == "shot.image":
        from little_crew.runtime.director_capabilities import image_options
        result["imageModels"] = image_options(CATALOG["engines"]["image"]["products"][artifact]["provider"])
    if artifact == "shot.video":
        from little_crew.runtime.director_capabilities import video_options
        result["videoModels"] = video_options()
    return result


def page(rows, edges, *, offset=0, limit=100, edgeOffset=0, budget=16000, counts=None) -> dict:
    """Page edges separately. A dense graph must not crowd out every node."""
    result = {"plan": [], "edges": [], "byArtifact": counts or dict(Counter(row["artifact"] for row in rows)),
              "nodeCount": len(rows), "edgeCount": len(edges), "offset": offset, "edgeOffset": edgeOffset}
    spare = budget - json_bytes(result) - 160
    for name, items, start, cap, cursor in (
        ("plan", rows, offset, limit, "nextOffset"),
        ("edges", edges, edgeOffset, 100, "nextEdgeOffset"),
    ):
        for item in items[start:start + cap]:
            size = json_bytes(item) + 1
            if size > spare and result[name]:
                break
            result[name].append(item)
            spare -= size
        end = start + len(result[name])
        result[cursor] = end if end < len(items) else None
    result["truncated"] = result["nextOffset"] is not None
    result["edgesTruncated"] = result["nextEdgeOffset"] is not None
    return result


def _status(node_id, live, active):
    row = live["nodes"].get(node_id, {})
    if node_id in active:
        return "running"
    if row.get("previousPlan"):
        return "retained"
    return row.get("status", "unrun")


def canvas_view(context: dict, plan: dict, live: dict, args: dict, *, budget=16000) -> dict:
    """Use the complete, uncompressed observation even for a short model turn."""
    view = args.get("view", "status")
    artifact = args.get("artifact")
    if view == "catalog":
        return catalog(artifact)
    if artifact and artifact not in PRODUCTS:
        raise ValueError("未知产物类型，请先查询 catalog。")
    active = {key for run in live["runs"] if run["state"] == "running" for key in run["activeNodeIds"]}
    edits = context.get("edits", {})
    nodes = {node["id"]: node for node in plan["nodes"]}
    selected = context.get("selected")
    focus = args.get("nodeId")
    if focus and focus not in nodes:
        raise ValueError("节点不属于当前画布，请先读取当前 plan 核实 ID。")
    if view == "focus":
        focus = focus or selected
        if focus not in nodes:
            raise ValueError("请指定要追踪的节点 ID。")
    facts = {key: live[key] for key in ("nodeCount", "byArtifact", "sceneCount", "shotCount", "readyCount",
                                        "failedCount", "retainedCount", "activeCount", "style") if key in live}
    facts.update(episodeId=plan["episodeId"], selected=selected, awaitingStoryboard=bool(plan.get("awaitingStoryboard")))
    if view == "project":
        return {**facts, "pace": context["request"].get("pace"), "assets": live.get("assets", [])[:40]}
    edges = plan["edges"]
    if view == "focus":
        edges = inspection_edges(context, plan)
        def reachable(start, end):
            links = {}
            for edge in edges:
                links.setdefault(edge[start], []).append(edge[end])
            found, queue = {focus}, [focus]
            while queue:
                for key in links.get(queue.pop(), ()):
                    if key not in found:
                        found.add(key)
                        queue.append(key)
            return [k for k in nodes if k != focus and k in found]
        upstream = reachable("to","from")
        impact = reachable("from","to")
        unresolved = [key for key in upstream if _status(key, live, active) != "ready"]
        facts.update(graph="effective", upstreamCount=len(upstream), unresolvedUpstream=unresolved[:12],
                     unresolvedUpstreamCount=len(unresolved), downstreamCount=len(impact),
                     affectedDownstream=impact[:12])
        edges = [edge for edge in edges if focus in (edge["from"], edge["to"])]
        linked = {key for edge in edges for key in (edge["from"], edge["to"])}
        facts["focus"] = focus
        missing = [edge["from"] for edge in edges if edge["to"] == focus
                   and not edge.get("optional") and _status(edge["from"], live, active) != "ready"]
        facts.update(missingRequired=missing[:12], missingRequiredCount=len(missing))
    else:
        linked = set(nodes)
    rows = []
    for key, node in nodes.items():
        if (key not in linked and key != focus) or (artifact and node["artifact"] != artifact):
            continue
        status = _status(key, live, active)
        if args.get("status") and status != args["status"]:
            continue
        item = {name: node[name] for name in ("id", "artifact", "title")}
        item.update(status=status, agent=node_creator(node))
        if node.get("freeCreation"):
            item["freeCreation"] = True
        if shot := node["params"].get("shotNumber"):
            item["shotNumber"] = shot
        if identity := node.get("shotIdentity"):
            item["shotId"] = identity.get("id")
        if node.get("videoStrategy") and (view == "plan" or key == focus):
            item["plannedVideoStrategy"] = node["videoStrategy"]
            item["plannedVideoModel"] = node["params"].get("videoModel")
        if view in {"status", "focus"}:
            record = live["nodes"].get(key, {})
            if status == "ready" and record.get("crewAdvice") and not record.get("staleInputs"):
                item["crewAdvice"] = record["crewAdvice"]
            if status == "ready" and record.get("crewAttention") and not record.get("staleInputs"):
                item["crewAttention"] = record["crewAttention"]
            if status == "ready" and record.get("crewReturns") and not record.get("staleInputs"):
                item["crewReturns"] = record["crewReturns"]
            if record.get("staleInputs"):
                item["staleInputs"] = record["staleInputs"][:12]
            if record.get("runId"):
                item["runId"] = record["runId"]
            if record.get("error") and status != "running":
                item["error"] = str(record["error"])[:240]
        if key == focus or view == "plan":
            edit = edits.get(key, {})
            if override := {k: v for k, v in edit.items() if k in {
                "model", "videoModel", "videoInput", "imageService", "inputMode", "reasoningEffort", "videoResolution",
            }}:
                item["settings"] = override
            if prompt := edit.get("sourceText") or edit.get("prompt"):
                item["promptPreview"] = str(prompt)[:240 if key == focus else 80]
        rows.append(item)
    # Keep cursors stable even as nodes finish. A changing selection must not reorder pages.
    if view == "status":
        edges = []
    elif artifact or args.get("status"):
        ids = {row["id"] for row in rows}
        edges = [edge for edge in edges if edge["from"] in ids or edge["to"] in ids]
    if focus:
        rows.sort(key=lambda item: item["id"] != focus)
    result = page(rows, edges, budget=budget, **{k: args[k] for k in ("offset", "limit", "edgeOffset") if k in args})
    runs = [{k: run[k] for k in ("runId", "state", "stage", "previousPlan")} for run in live["runs"]]
    return {**result, "matchedCount": len(rows), "runs": runs, **facts}
