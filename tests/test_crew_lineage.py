"""Local regressions for handoff identity, batch reads and Director confirmation."""
from time import monotonic, sleep
from types import SimpleNamespace as NS

import pytest

from little_crew.runtime import crew_handoff, crew_lineage
from little_crew.runtime.director_harness import DirectorBlocked, DirectorHarness
from little_crew.runtime.engine_canvas import build_engine_plan, digest, engine_workflow, workflow_board_identity
from little_crew.runtime.node_workflow import execute_node_workflow
from little_crew.runtime.run_registry import Run

A, B = "script.final:manual-a", "shot.list:manual-b"


def project():
    return {"request": {"episodeId": "E01", "manual": True, "additions": [
        {"id": "a", "artifact": "script.final", "position": {"x": 1, "y": 0}},
        {"id": "b", "artifact": "shot.list", "position": {"x": 2, "y": 1}}],
        "links": [{"from": A, "to": B}]}, "boardId": "b1", "edits": {}}


def ready(value, **fields):
    return dict(status="ready", value=value, **fields)


def downstream(source, record):
    item = ready({"shots": []})
    item["handoff"] = crew_handoff.describe(
        dict(id=B, output="shot.list"), item, [dict(id=source, output="script.final")],
        {source: record}, {B: "v1"}, {}, "first")
    return item


def test_lineage_follows_only_consumed_inputs_and_respects_pins():
    upstream = ready("稿一", contentHash="first")
    middle = downstream(A, upstream)
    last = downstream(B, middle)
    pinned = downstream(B, middle)
    pinned["handoff"]["mode"] = "revision"
    records = {A: dict(upstream, cacheHit=True), B: middle, "last": last, "pin": pinned}
    assert not crew_lineage.stale_inputs(records)
    records[A] = ready("稿二", contentHash="next")
    assert crew_lineage.stale_inputs(records) == {B: [A], "last": [B]}
    records[A] = {"status": "failed"}
    assert crew_lineage.stale_inputs(records) == {B: [A], "last": [B]}


@pytest.fixture
def director(tmp_path):
    ctx = project()
    plan = build_engine_plan(ctx["request"])
    first = ready("原稿")
    run = Run("r1", "engine-workflow", state="succeeded", workflow_board=workflow_board_identity(ctx, "E01"),
              workflow_scope=digest([None, plan["hash"]]), result={"nodes": {A: first, B: downstream(A, first)}})
    runs = [run]
    calls = []

    def dispatch(*args, **kwargs):
        calls.append(args)
        return 202, {"runId": "run"}

    harness = DirectorHarness(tmp_path / "audit.jsonl", NS(all=lambda: runs), None, dispatch, None)
    return harness, ctx, plan, runs, calls


def test_conflicting_handoff_holds_only_the_suggested_next_step(director):
    from little_crew.runtime.director_canvas_view import canvas_view
    from little_crew.runtime.director_followup import next_steps

    harness, ctx, plan, runs, calls = director
    records = runs[0].result["nodes"]
    del records[B]
    row = dict(code="quota", name="编剧", reason="配额待核对", nodeId=A, needsDecision=True, tool="run_nodes")
    records[A]["handoff"] = {"coordination": [row, dict(row, nodeId="unrelated")]}
    candidate, = next_steps(harness, ctx, plan, [A])
    assert not candidate["available"] and candidate["missing"] == []
    route, = candidate["crewReturns"]
    assert route["nodeId"] == route["sourceId"] == A and "tool" not in route
    from little_crew.runtime.director_followup import coordination_warning
    proposal = NS(steps=(B,), workflow={"plan": ctx["request"], "confirmedHash": plan["hash"], "target": B})
    assert "配额待核对" in coordination_warning(harness, ctx, proposal)
    assert not coordination_warning(harness, ctx, NS(steps=(A,), workflow=proposal.workflow))
    focus = canvas_view(ctx, plan, harness.observe(ctx, plan), {"view": "focus", "nodeId": A})
    assert focus["plan"][0]["crewReturns"][0]["code"] == "quota"
    row["needsDecision"] = False
    assert not coordination_warning(harness, ctx, proposal)
    assert next_steps(harness, ctx, plan, [A])[0]["available"]
    records[A]["inputVersion"] = "old"
    assert "crewReturns" not in harness.observe(ctx, plan)["nodes"][A] and not calls


def test_only_fresh_role_advice_reaches_director_without_dispatch(director):
    from little_crew.runtime.director_canvas_view import canvas_view
    from little_crew.runtime.director_followup import next_steps

    harness, ctx, plan, runs, calls = director
    node = runs[0].result["nodes"][A]
    note = {"kind": "coordinate", "basis": "对白估计超时", "action": "核对保留原句"}
    node["handoff"] = {"productionFit": {"recommendation": {**note, "tool": "run_nodes"}},
                       "selfCheck": {"status": "attention", "detail": "时长需核对", "tool": "run_nodes"}}
    del runs[0].result["nodes"][B]
    live = harness.observe(ctx, plan)
    assert live["nodes"][A]["crewAdvice"] == note
    focus = canvas_view(ctx, plan, live, {"view": "focus", "nodeId": A})
    assert focus["plan"][0]["crewAdvice"] == note
    assert focus["plan"][0]["crewAttention"] == "时长需核对"
    candidate, = next_steps(harness, ctx, plan, [A])
    assert candidate["nodeId"] == B and candidate["upstreamAdvice"] == [{"nodeId": A, **note}]
    assert candidate["upstreamAttention"] == [{"nodeId": A, "detail": "时长需核对"}]
    runs[0].state = "running"
    runs[0].active_node_ids = (A,)
    assert "crewAttention" not in harness.observe(ctx, plan)["nodes"][A]
    assert "crewAdvice" not in harness.observe(ctx, plan)["nodes"][A]
    assert not next_steps(harness, ctx, plan, [A])[0]["available"]
    runs[0].state = "succeeded"
    node["inputVersion"] = "expired"
    assert "crewAttention" not in harness.observe(ctx, plan)["nodes"][A]
    assert "crewAdvice" not in harness.observe(ctx, plan)["nodes"][A]
    assert not calls


def propose(harness, ctx):
    return harness.propose({"message": "运行分镜", "context": ctx},
                           change_action=dict(op="run", target=B, scope="reuse"), from_model=True)


def test_same_plan_new_content_retires_downstream_and_blocks_old_card(director):
    harness, ctx, plan, runs, calls = director
    assert harness.observe(ctx, plan)["readyCount"] == 2
    card = propose(harness, ctx)
    previous = runs[0]
    runs.insert(0, Run("r2", "engine-workflow", state="succeeded", workflow_board=previous.workflow_board,
                       created_at=previous.created_at + 1,
                       workflow_scope=previous.workflow_scope, result={"nodes": {A: ready("新稿")}}))
    live = harness.observe(ctx, plan)
    assert live["readyCount"] == live["retainedCount"] == 1
    assert live["nodes"][B]["previousPlan"] and live["nodes"][B]["staleInputs"] == [A]
    assert crew_lineage.superseded(previous, harness._node_records(ctx, plan)) in (A, B)
    with pytest.raises(ValueError, match="产物已变化"):
        harness.apply(dict(context=ctx, id=card["id"], confirmed=True))
    assert not calls


def test_old_canvas_take_cannot_overrule_a_later_scoped_repair(director):
    _, _, _, runs, _ = director
    repair = Run("r2", "engine-workflow", created_at=runs[0].created_at + 1,
                 result={"nodes": {A: ready("返工稿")}})
    assert crew_lineage.superseded(repair, [(A, ready("原稿"), runs[0], True)]) is None
    assert crew_lineage.superseded(runs[0], [(A, ready("返工稿"), repair, True)]) == A


def test_cache_hit_does_not_revoke_identical_proposal(director):
    harness, ctx, _, runs, calls = director
    card = propose(harness, ctx)
    runs[0].result["nodes"][A].update(cacheHit=True, seconds=0, costCny=0)
    assert harness.apply(dict(context=ctx, id=card["id"], confirmed=True))[0] == 202
    assert len(calls) == 1


@pytest.mark.parametrize("selection", [[], [""], "x", ["unrelated"]])
def test_empty_or_unapproved_selection_cannot_start_all(director, selection):
    harness, ctx, _, _, calls = director
    card = propose(harness, ctx)
    with pytest.raises(ValueError):
        harness.apply(dict(context=ctx, id=card["id"], selectedNodeIds=selection, confirmed=True))
    assert not calls


def test_running_branch_can_share_read_only_source_but_not_write_it(director):
    harness, ctx, _, runs, _ = director
    runs[0].state = "running"
    runs[0].context = {"nodeScope": {"reads": [A], "writes": ["other"]}}
    assert propose(harness, ctx)["kind"] == "proposal"
    runs[0].context["nodeScope"] = {"reads": [], "writes": [A]}
    with pytest.raises(DirectorBlocked, match="共用"):
        propose(harness, ctx)


def test_batch_preview_and_run_keep_upstream_read_only(tmp_path):
    ctx = project()
    req = ctx["request"]
    payload = dict(plan=req, confirmedHash=build_engine_plan(req)["hash"], onlyTargets=[B], reuseInputs=True)
    preview = {}
    _, workflow = engine_workflow(payload, preview=preview)
    assert preview["scope"] == [B] and workflow["reuseInputs"]
    assert crew_lineage.dependencies(payload, [B]) == {A, B}
    payload["edits"] = {B: {"inputMode": "manual", "sourceText": "夜色。"}}
    assert crew_lineage.dependencies(payload, [B]) == {B}
    # A cache miss is not permission to write the scene library.
    graph = dict(nodes=[dict(id="s", output="script.final", text="[场1] 站台\n下雨。"),
                        dict(id="scene", role="scene_designer", output="scene.library"),
                        dict(id="shots", role="storyboard_artist", output="shot.list")],
                 edges=[{"from": "s", "to": "scene"}, {"from": "s", "to": "shots"},
                        {"from": "scene", "to": "shots"}], reuseInputs=True)
    writes = []
    opts = dict(media_root=tmp_path, cache_dir=tmp_path / "cache", before_node=writes.append)
    out = execute_node_workflow(graph, batch_targets=frozenset(["shots"]), **opts)["nodes"]
    assert not writes and out["scene"]["status"] == out["shots"]["status"] == "blocked"
    out = execute_node_workflow(graph, batch_targets=frozenset(["scene", "shots"]), **opts)["nodes"]
    assert writes == ["scene", "shots"] and out["shots"]["status"] == "ready", out
    writes.clear()
    out = execute_node_workflow(dict(graph, force=True), batch_targets=frozenset(["shots"]), **opts)["nodes"]
    assert writes == ["shots"] and out["scene"]["cacheHit"] and out["scene"]["contentHash"]


def test_local_service_multi_target_read_scope_and_receipts(tmp_path, monkeypatch):
    from little_crew.api.server import ApiServer

    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "out"))
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)
    api = ApiServer()
    req = dict(script="[场1] 站台\n@林夏 在站台等车。", shotCount=2, preserveScript=False,
               products=["script.draft", "script.final", "scene.library", "character.sheet"])
    targets = ["scene.library:E01", "character.sheet:E01"]
    source = "script.final:E01"

    def submit(**params):
        code, result = api.route("POST", "/v1/engine-workflow", {
            "plan": req, "boardId": "scopeboard", "confirmedHash": build_engine_plan(req)["hash"], **params})
        assert code == 202, result
        run = api.runs.get(result["runId"])
        end = monotonic() + 10
        while run.state in ("running", "pending") and monotonic() < end:
            sleep(.02)
        assert run.result, run.error
        return result["nodeScope"], run.result["nodes"]

    scope, blocked = submit(onlyTargets=targets, reuseInputs=True)
    assert set(scope["writes"]) == set(targets)
    assert set(scope["reads"]) == {source, "script.draft:E01"}
    assert all(record["status"] == "blocked" for record in blocked.values()), blocked
    _, built = submit(target=source)
    _, current = submit(onlyTargets=targets, reuseInputs=True)
    assert current[source]["cacheHit"] and current[source]["contentHash"] == built[source]["contentHash"]
    for target in targets:
        assert current[target]["status"] == "ready", current[target]
        linked, = current[target]["handoff"]["inputs"]
        assert linked["nodeId"] == source and linked["contentHash"] == built[source]["contentHash"]
    assert not crew_lineage.stale_inputs(current)
