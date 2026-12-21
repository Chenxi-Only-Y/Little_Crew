"""Content checks for production handoffs. No role calls or workflow writes."""
from collections import defaultdict, deque

from little_crew.runtime.engine_canvas import digest, engine_workflow


def content(record):
    """Reuse the execution cache's content hash, ignoring billing and run timestamps."""
    if record.get("status") != "ready":
        return None
    return record.get("contentHash") or digest(record.get("value"))


def stale_inputs(latest, *, obsolete=()):
    """Propagate a changed input only along edges actually consumed by the result."""
    users = defaultdict(set)
    changed = defaultdict(set)
    for key, row in latest.items():
        if row.get("status") != "ready":
            continue
        handoff = row.get("handoff") or {}
        if handoff.get("mode") in ("revision", "upload"):
            continue
        for src in handoff.get("inputs") or ():
            parent = src.get("nodeId")
            if not parent or src.get("status") != "ready":
                continue
            users[parent].add(key)
            upstream = latest.get(parent)
            if upstream is None:
                # History pruning alone does not prove that an input changed.
                if src.get("shotHashes") and parent in obsolete:
                    changed[key].add(parent)
                continue
            expected = src.get("contentHash")
            if (upstream.get("status") == "ready" and src.get("artifact") == "shot.list"
                    and src.get("shotHashes") and upstream.get("shotHashes")):
                if any(upstream["shotHashes"].get(sid) != stamp for sid, stamp in src["shotHashes"].items()):
                    changed[key].add(parent)
                continue
            version = upstream.get("mediaRevision") or upstream.get("textRevision") or upstream.get("inputVersion")
            if (upstream.get("status") != "ready"
                    or (expected and expected != content(upstream))
                    or (not expected and src.get("version") and version and src["version"] != version)):
                changed[key].add(parent)
    queue = deque(changed)
    while queue:
        parent = queue.popleft()
        for child in users[parent]:
            if child not in changed:
                queue.append(child)
            changed[child].add(parent)
    return {key: sorted(parents) for key, parents in changed.items()}


def dependencies(workflow, steps):
    """Use the executor's filtered wiring, including read-only prerequisites."""
    _, graph = engine_workflow(workflow, validate_dispatch=False)
    parents = defaultdict(list)
    for edge in graph["edges"]:
        parents[edge["to"]].append(edge["from"])
    seen = set(steps)
    queue = deque(seen)
    while queue:
        key = queue.popleft()
        for parent in parents[key]:
            if parent not in seen:
                seen.add(parent)
                queue.append(parent)
    return seen


def snapshot(keys, records):
    latest = {}
    for key, row, _, current in records:
        if key in keys and current and key not in latest:
            latest[key] = [row.get("status"), row.get("inputVersion"), row.get("textRevision"),
                           row.get("mediaRevision"), content(row)]
    return digest(latest)


def superseded(run, records):
    """Check a late goal receipt against the latest evidence for its own nodes."""
    produced = (run.result or {}).get("nodes", {})
    for key, record, owner, current in records:
        previous = produced.get(key)
        if not previous or previous.get("status") != "ready":
            continue
        if owner.run_id == run.run_id:
            if record.get("staleInputs"):
                return key
        # A repair may use a temporary prompt. A matching older canvas result
        # cannot supersede that newer take.
        elif current and owner.created_at > run.created_at and content(previous) != content(record):
            return key
    return None
