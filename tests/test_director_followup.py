"""Only fresh evidence from the user's current run may authorize a suggestion."""
from types import SimpleNamespace

import pytest

from little_crew.runtime import director_followup as follow
from little_crew.runtime.engine_canvas import build_engine_plan


@pytest.fixture
def scene():
    request = {"shotMode": "storyboard", "sceneContinuity": True, "scriptMode": "direct",
               "script": "[场1] 站台·白天\n@林夏 等车。", "products": ["script.final", "shot.list", "shot.image"]}
    opening = build_engine_plan(request)
    request["shotLayout"] = [dict(id="a", sceneId=opening["sceneBindings"][0]["occurrenceId"],
                                  signature="a"*64, characters=["林夏"], props=[dict(propId="ticket", prop="车票")])]
    plan = build_engine_plan(request)
    target = next(n for n in plan["nodes"] if n["artifact"] == "shot.image")
    return {"request": request, "edits": {}}, plan, target


@pytest.mark.parametrize("kind,expected", [
    ("scene", "scene.image"), ("identity", "character.anchor_set"), ("costume", "character.anchor_set"),
    ("prop", "prop.image"),
])
def test_reference_is_only_suggested_when_the_shot_can_use_it(scene, kind, expected):
    context, plan, target = scene
    products, _, _ = follow._reference_plan(context, plan, target, kind)
    assert products == context["request"]["products"] + [expected]
    after = build_engine_plan({**context["request"], "products": products})
    assert any(edge["to"] == target["id"] and edge["label"] == expected for edge in after["edges"])
    assert not follow._reference_plan({**context, "request": {**context["request"], "products": products}},
                                      after, target, kind)
    context["edits"][target["id"]] = {"inputMode": "manual", "sourceText": "保留手动模式"}
    assert not follow._reference_plan(context, plan, target, kind)


def test_frontier_omits_completed_and_manually_disconnected_work(scene):
    context, plan, target = scene
    live = {"nodes": {}, "runs": []}
    harness = SimpleNamespace(observe=lambda *_: live)
    result = follow.next_steps(harness, context, plan, ["shot.list:E01"])
    assert [row["nodeId"] for row in result] == [target["id"]]
    live["nodes"][target["id"]] = {"status": "ready", "previousPlan": True}
    assert not follow.next_steps(harness, context, plan, ["shot.list:E01"])
    live["nodes"].clear()
    context["edits"][target["id"]] = {"inputMode": "manual", "sourceText": "单独生成"}
    assert not follow.next_steps(harness, context, plan, ["shot.list:E01"])


def test_supplement_proposal_preserves_existing_nodes_and_links_the_reference(scene, monkeypatch, tmp_path):
    from little_crew.api.server import ApiServer

    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    harness = ApiServer().director
    context, plan, target = scene
    monkeypatch.setattr(follow.director_visual_repair, "resolve", lambda *args: None)
    decision = {"pointer": {"nodeId": target["id"], "report": "visualReview", "revision": "c"*64, "index": 0},
                "category": "identity", "model": "fixture"}
    card = follow.propose_adjustment(harness, context, plan, decision, allow_roles=True)
    assert decision["kind"] == "reference" and card["op"] == "plan"
    assert not card["autoApply"] and not card["autoRun"]
    status, result = harness.apply({"id": card["id"], "context": context, "confirmed": True})
    assert status == 200 and "runId" not in result
    after = build_engine_plan(result["request"])
    assert {n["id"] for n in plan["nodes"]} <= {n["id"] for n in after["nodes"]}
    assert any(e["to"] == target["id"] and e["label"] == "character.anchor_set" for e in after["edges"])


def test_replan_does_not_treat_not_started_steps_as_missing_files(tmp_path):
    task, _, _ = evidence()
    task["state"] = "needs-confirmation"
    assert not follow.missing_media(task, {}, tmp_path)
    task["steps"][0]["status"] = "verified"
    assert follow.missing_media(task, {}, tmp_path) == ["x"]


def test_frame_goal_requires_current_files_and_visual_evidence(scene, tmp_path):
    ctx, _, target = scene
    key = target["id"]
    name = "a"*32 + ".png"
    value = {"image": "/v1/workflow-media/" + name}
    ctx["edits"][key] = {"vision": True}
    record = {"status": "ready", "value": value}
    rows = [(key, record, None, True)]
    harness = SimpleNamespace(_node_records=lambda *_: rows)
    assert follow.frame_progress(harness, ctx, 2, tmp_path)
    assert follow.frame_progress(harness, ctx, 1, tmp_path)
    (tmp_path / name).write_bytes(b"content")
    assert follow.frame_progress(harness, ctx, 1, tmp_path)
    value["visualReview"] = {"verdict": "pass", "findings": []}
    assert not follow.frame_progress(harness, ctx, 1, tmp_path)
    value["visualReview"]["samplingIssues"] = ["incomplete"]
    assert follow.frame_progress(harness, ctx, 1, tmp_path)
    value["visualReview"].pop("samplingIssues")
    rows[0] = (key, record, None, False)
    assert follow.frame_progress(harness, ctx, 1, tmp_path)


def evidence():
    report = {"verdict": "revise", "model": "judge", "samples": ["首帧"],
              "findings": [{"category": "scene", "severity": "major", "sample": "首帧", "problem": "窗户缺失"}]}
    task = {"steps": [{"visualCheck": {"report": "visualReview"}, "id": "x", "title": "首帧",
                       "status": "unverified", "artifact": "shot.image"}]}
    return task, {"x": {"mediaRevision": "b"*64, "value": {"visualReview": report}}}, report


@pytest.mark.parametrize("case", ["minor", "uncertain", "no-sample", "ambiguous", "other-report", "limit", "repair"])
def test_incomplete_or_ambiguous_evidence_does_not_trigger_paid_rework(case):
    task, records, report = evidence()
    if case in {"minor", "uncertain"}:
        report["findings"][0]["severity"] = case
    elif case == "no-sample":
        report["samples"] = []
    elif case == "ambiguous":
        report["findings"] *= 2
    elif case == "other-report":
        records["x"]["value"]["consistencyReview"] = {"verdict": "unverified"}
    elif case == "limit":
        records["x"]["repairAttempt"] = 2
    else:
        task["steps"][0]["repairCheck"] = {"status": "same_category"}
    decision = follow.visual_decision(task, records)
    assert decision["kind"] == "inspect" and "pointer" not in decision


@pytest.mark.parametrize("problem,decision", [
    ("人物视线偏左，与要求的画面右方相反", {}),
    ("水面太阳亮斑等同于要求留在画外的光源", {"light": {"source": "车灯", "offscreen": True}}),
    ("参考图暖色晚霞与本镜天光要求不同", {}),
])
def test_disputed_frame_evidence_needs_review_not_an_automatic_repair(problem, decision):
    task, records, report = evidence()
    report["findings"][0]["problem"] = problem
    records["x"]["value"]["generationDetails"] = [{"frameDecision": decision}]
    action = follow.visual_decision(task, records)
    assert action["kind"] == "inspect" and "pointer" not in action
    assert report["findings"][0]["severity"] == "major"


def test_missing_media_is_not_a_verified_result(tmp_path):
    task, records, _ = evidence()
    assert follow.missing_media(task, records, tmp_path) == ["x"]
    name = "a"*32 + ".png"
    records["x"]["value"]["image"] = "/v1/workflow-media/" + name
    path = tmp_path / name
    path.touch()
    assert follow.missing_media(task, records, tmp_path) == ["x"]
    path.write_bytes(b"content")
    assert not follow.missing_media(task, records, tmp_path)


def test_only_new_verified_nodes_extend_a_delegated_frame_goal():
    prior = {"frameTarget": 2}
    assert follow.continuation_limit(prior) == 5
    for phase, state, ids, limit in [
        ("waiting_canvas", "needs-confirmation", ["script.final"], 6),
        ("ready", "verified", ["script.final"], 6),
        ("waiting_approval", "verified", ["ignored"], 6),
        ("paused", "unverified", ["broken"], 6),
        ("ready", "verified", ["scene", "prop", "character", "list", "frame"], 10),
    ]:
        detail = {"state": state, "verifiedNodes": ids}
        follow.advance_frames(prior, phase, detail)
        assert follow.continuation_limit(detail) == limit
        prior = detail
    assert follow.continuation_limit({"milestones": ["script.final"]}) == 5
