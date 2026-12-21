"""Read-only progress and usage projection of approved canvas runs and their continuations."""
from __future__ import annotations

from collections import Counter
from math import isfinite

from little_crew.runtime.canvas_scheduler import parents
from little_crew.runtime.run_registry import RunState


def _media_billed(node):
    params = node.get("params") or {}
    return bool(node.get("seriesRevision") or str(params.get("imageService")).startswith("registry-image:")
                or str(params.get("videoModel")).startswith("registry-video:")
                or str(params.get("voiceModel") or params.get("musicModel")).startswith("registry-audio:")
                or params.get("voiceModel") == "tts-http" or params.get("musicModel") == "cloud")


def _metered(node):
    params = node.get("params") or {}
    return bool(_media_billed(node) or node.get("visionModel") or params.get("promptModel") or params.get("model"))


def account(node, result, calls, elapsed):
    """Only amounts explicitly returned in CNY are reportable. A missing price is not zero."""
    result.setdefault("seconds", round(elapsed, 3))
    if result.get("status") == "blocked" and not calls:
        result.setdefault("costCny", 0)
    if not calls:
        return
    priced = [r["costCny"] for r in calls if "costCny" in r]
    subtotal = round(sum(priced), 8)
    result["usage"] = {"calls": len(calls), "reportedCny": subtotal, "unpricedCalls": len(calls)-len(priced),
                       **{key: sum(max(0, r[key]) for r in calls) for key in ("input", "output", "cached")}}
    result["costCny"] = subtotal if len(priced) == len(calls) and not _media_billed(node) else None


def manifest(selected, nodes, incoming, parallelism):
    """Persist the exact dispatch scope without credentials, prompts or media URLs."""
    dependencies = parents(selected, incoming)
    entries = {}
    for key in selected:
        node = nodes[key]
        number = node.get("params", {}).get("shotNumber")
        numbers = [number] if type(number) is int and number > 0 else []
        if numbers and node.get("pairedShot"):
            numbers.append(number+1)
        entries[key] = dict(artifact=node["output"], parents=dependencies[key], shots=numbers,
                            metered=_metered(node))
    return dict(parallelism=parallelism, entries=entries)


def _amount(n):
    return type(n) in (int, float) and isfinite(n) and n >= 0


def totals(run):
    counts = Counter()
    records = (run.result or {}).get("nodes", {})
    jobs = run.context.get("schedule", {}).get("entries", {})
    for key, row in records.items():
        if not isinstance(row, dict):
            continue
        usage = row.get("usage") or {}
        for unit in ("calls", "input", "output", "cached"):
            if _amount(usage.get(unit)):
                counts[unit] += usage[unit]
        if row.get("cacheHit") or row.get("textRevision"):
            counts["reused"] += 1
        if _amount(row.get("costCny")):
            counts["confirmedCny"] += row["costCny"]
        else:
            if _amount(usage.get("reportedCny")):
                counts["confirmedCny"] += usage["reportedCny"]
            if (usage or jobs.get(key, {}).get("metered") or key in run.receipts or "costCny" in row):
                counts["unknown"] += 1
    # A provider can have accepted work before a receipt was reconciled with a result.
    in_flight = set((run.recovery or {}).get("inFlight", [])) | set(run.active_node_ids)
    for key in (set(run.receipts) | in_flight) - records.keys():
        if jobs.get(key, {}).get("metered") or key in run.receipts:
            counts["unknown"] += 1
    return counts


def history_costs(run, index):
    counts, seen = Counter(), set()
    current = run
    complete = True
    while current and current.run_id not in seen:
        seen.add(current.run_id)
        counts.update(totals(current))
        prior = (current.recovery or {}).get("fromRunId")
        if not prior:
            break
        current = index.get(prior)
        if (not current or current.run_id in seen or current.workflow_board != run.workflow_board
                or current.kind != run.kind):
            complete = False
            break
    return dict(attempts=len(seen), confirmedCny=round(counts["confirmedCny"], 8), complete=complete,
                **{key: counts[key] for key in ("input", "output", "cached", "calls", "unknown")})


def board_costs(runs, visible):
    """All recorded runs of this canvas episode, independent of page or active filter."""
    boards = {r.workflow_board for r in visible if r.kind == "engine-workflow" and r.workflow_board}
    amounts = {board: Counter() for board in boards}
    for run in runs:
        if run.kind != "engine-workflow" or run.workflow_board not in boards:
            continue
        total = amounts[run.workflow_board]
        if not run.context.get("schedule"):
            total["legacy"] += 1
            continue
        total["runs"] += 1
        total.update(totals(run))
    return {board: dict(confirmedCny=round(total["confirmedCny"], 8),
                       **{key: total[key] for key in ("runs", "legacy", "unknown", "calls", "input", "output", "cached")})
            for board, total in amounts.items()}


def describe(run, index, recovered):
    schedule = run.context.get("schedule")
    if not schedule:
        return None
    jobs = schedule["entries"]
    result = run.result or {}
    records = result.get("nodes", {})
    terminal = run.state in RunState.TERMINAL
    active = set(run.active_node_ids) if not terminal else set()
    unresolved = run.unsettled_jobs().difference(recovered) if terminal else set()
    statuses, causes, rows = {}, {}, []
    for key, job in jobs.items():
        row = records.get(key, {})
        status = row.get("status")
        links = [dep for dep in job["parents"] if statuses.get(dep) not in {"ready", "recovered"}]
        if key in unresolved:
            status = "reconcile"
        elif key in recovered:
            status = "recovered"
        elif status == "ready":
            pass
        elif key in active:
            status = "running"
        elif status == "blocked" and any(parent in recovered for parent in job["parents"]) and not links:
            status = "pending"
        elif status is None:
            status = "pending" if terminal else "waiting" if links else "queued"
        statuses[key] = status
        roots = list(dict.fromkeys(root for parent in links for root in causes.get(parent, ())))
        if status == "blocked" and not roots and any(statuses.get(p) == "pending" for p in links):
            status = "pending"
            statuses[key] = status
        if status in {"failed", "reconcile", "blocked"} and not roots:
            roots = [key]
        causes[key] = roots
        rows.append(dict(nodeId=key, title=run.context.get("titles", {}).get(key, job["artifact"]),
                         artifact=job["artifact"], shots=job["shots"], status=status,
                         reused=bool(row.get("cacheHit") or row.get("textRevision")),
                         seconds=row.get("seconds"), costCny=row.get("costCny"), causes=roots[:5],
                         **({"usage": row["usage"]} if row.get("usage") else {})))
    coverage = []
    for product in ("shot.image", "shot.video"):
        all_shots, done = set(), set()
        for item in rows:
            if item["artifact"] == product:
                all_shots.update(item["shots"])
                if item["status"] in ("ready", "recovered"):
                    done.update(item["shots"])
        if all_shots:
            coverage.append(dict(artifact=product, total=len(all_shots), ready=len(done), missing=sorted(all_shots-done)))
    counts = Counter(statuses.values())
    roots = [key for key, sources in causes.items() if sources == [key]]
    return dict(parallelism=schedule["parallelism"], counts=dict(counts), nodes=rows, coverage=coverage,
                roots=roots, reused=totals(run)["reused"], costs=history_costs(run, index),
                replan=bool(result.get("replan")), fromRunId=(run.recovery or {}).get("fromRunId"))
