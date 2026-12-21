"""No paid providers. Exercise the real journal, session, plan and route."""
import json
from types import SimpleNamespace

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import director_followup, production_chain
from little_crew.runtime.director_brief import production_plan
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.production_state import closing_state, validate_carry


def board(code):
    req, plan, edits, _, _ = production_plan({
        "format": "漫剧", "style": "手绘", "audience": "大众", "seconds": 10, "theme": "她等船", "sharedBrief": "蓝桥码头，红外套",
        "preproduction": True, "skipPrevis": True, "shotTarget": 2, "sceneTarget": 1,
        "episodeArc": {"previous": "她等船" if code == "E02" else "", "next": "她等船" if code == "E01" else ""},
        "frameDefaults": {"visionModel": "fixture", "imageService": "registry-image:fixture"},
    }, code)
    return {"confirmedHash": plan["hash"], "context": {"boardId": "board"+code, "request": req, "edits": edits,
            "seriesKey": "53ab651d-6dec-47e2-8a0b-aa03dff85e17"}}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path/"runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path/"outputs"))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT", str(tmp_path/"series"))
    api = ApiServer()
    boards = [board("E01"), board("E02")]
    ctx = boards[0]["context"]
    code, session = api.route("POST", "/v1/director/session", dict(
        projectId=ctx["seriesKey"], episodeId="E01", mode="propose", context=ctx))
    assert code in (200, 201)
    def action(op, **data):
        return api.route("POST", "/v1/director/"+session["id"]+"/season", dict(op="chain-"+op, **data))
    return api, boards, action


def test_joint_approval_binds_versions_and_archives_old_review(client, monkeypatch):
    from little_crew.runtime import production_review
    api, boards, act = client
    code, pre = act("preview", boards=boards)
    assert code == 200
    key = pre["chainId"]
    with api.director_sessions.journal.connect(write=True) as db:
        db.execute("UPDATE production_chains SET phase='review' WHERE id=?", (key,))
    calls = []
    shot = dict(comparisonKey="before", changedFrames=[], frameReceipts={"E01": {}, "E02": {}},
                verified=["E01", "E02"], metrics={}, reviews=[])
    monkeypatch.setattr(production_chain, "_review_snapshot", lambda *_: dict(shot))
    monkeypatch.setattr(production_chain, "_review_models", lambda _: "independent")
    monkeypatch.setattr(production_review, "collect", lambda *_: [(1,), (2,)])
    def compare(frames, model):
        calls.append(model)
        return dict(verdict="pass")
    monkeypatch.setattr(production_review, "compare", compare)
    monkeypatch.setattr(production_chain, "Thread", lambda target, args, daemon: SimpleNamespace(
        start=lambda: target(*args)))
    args = dict(chainId=key, boards=boards)
    assert act("check", **args)[1]["comparisonKey"] == "before" and not calls
    auth = dict(**args, confirmed=True, model="independent", comparisonKey="before")
    for mutation in (dict(model="primary"), dict(confirmed=False), dict(automatic=True)):
        assert act("compare", **{**auth, **mutation})[0] >= 400
    assert act("compare", **auth)[0] == 200
    assert act("compare", **auth)[1]["phase"] == "completed"
    assert calls == ["independent"]
    shot.update(comparisonKey="after", changedFrames=["E02 第1镜"])
    stale = act("check", **args)[1]
    assert stale["comparisonStale"] and stale["comparison"]["snapshot"] == "before"
    assert act("compare", **auth)[0] >= 400
    auth.update(comparisonKey="after")
    assert act("compare", **auth)[0] == 200
    assert act("check", **args)[1]["comparison"]["snapshot"] == "after"
    assert calls == ["independent"] * 2
    with api.director_sessions.journal.connect() as db:
        old, = db.execute("SELECT payload FROM events WHERE kind='chain-comparison-archived'")
        assert json.loads(old[0])["comparison"]["snapshot"] == "before"


def test_review_snapshot_rejects_swaps_and_detects_frame_revision(monkeypatch, tmp_path):
    from little_crew.runtime.visual_comparison import evidence
    ctx = {"request": {"episodeId": "E01"}, "seriesKey": "series", "boardId": "one", "edits": {}}
    data = dict(boards=[dict(context=ctx, confirmedHash="plan", closing={"state": "saved"})],
                limits=[dict(episode="E01", frames=1, visionModel="primary")])
    plan = dict(hash="plan", episodeId="E01", nodes=[dict(id="A", artifact="shot.image")])
    path = tmp_path / ("a" * 32 + ".png")
    path.write_bytes(b"frame")
    value = dict(image="/v1/workflow-media/"+path.name, shotNumber=1,
                 visualReview=dict(model="primary", inputs=evidence([("frame", path)], "")))
    record = dict(status="ready", mediaRevision="first", value=value)
    runs = []
    s = SimpleNamespace(harness=SimpleNamespace(_canvas_runs=lambda *_: runs))
    monkeypatch.setattr(production_chain, "build_engine_plan", lambda _: plan)
    monkeypatch.setattr(production_chain, "_current", lambda *_: {"A": record})
    monkeypatch.setattr(director_followup, "frame_progress", lambda *a, **kw: None)
    before = production_chain._review_snapshot(s, data, tmp_path)
    data.update(before)
    assert not production_chain._review_snapshot(s, data, tmp_path)["changedFrames"]
    record.update(mediaRevision="next")
    after = production_chain._review_snapshot(s, data, tmp_path)
    assert after["comparisonKey"] != before["comparisonKey"] and after["changedFrames"] == ["E01 第1镜"]
    for change in (dict(boardId="other"), dict(edits=[])):
        with pytest.raises(ValueError):
            production_chain._review_snapshot(s, data, tmp_path,
                [dict(context={**ctx, **change}, confirmedHash="plan")])
    newer = dict(record, type="shot.image", mediaRevision="another")
    runs.append((SimpleNamespace(state="succeeded", result={"nodes": {"A": newer}}), True))
    with pytest.raises(ValueError, match="更新的首帧"):
        production_chain._review_snapshot(s, data, tmp_path)
    runs.clear()
    path.write_bytes(b"changed")
    with pytest.raises(ValueError, match="原图"):
        production_chain._review_snapshot(s, data, tmp_path)


def test_only_reuse_original_repair_storyboard_on_same_inputs():
    from little_crew.runtime.engine_workflow_service import _repair_storyboards
    records = dict(frame=dict(mediaRevision="original", status="ready"),
                   listing=dict(type="shot.list", value={"shots": []}, status="ready", inputVersion="v1"))
    run = SimpleNamespace(kind="engine-workflow", state="succeeded", workflow_board="b", workflow_scope="scope",
                          result=dict(nodes=records))
    def resolve(**kw):
        args = dict(runs={"run": run}, source={"runId": "run"}, revision="original", board="b", scope="scope",
                    target=dict(id="frame", output="shot.image", shotIdentity={"signature": "v1"}),
                    versions=dict(listing="v1"))
        return _repair_storyboards(**{**args, **kw})
    assert resolve() == {"listing": {"shots": []}}
    for change in (dict(revision="other"), dict(board="new"), dict(scope="new"),
                   dict(versions={"listing": "v2"}), dict(source={})):
        assert not resolve(**change)


def test_reviewer_must_be_independent_and_configured(monkeypatch):
    from little_crew.runtime import visual_comparison, frame_acceptance
    choices = {"deepseek-flash": ("DeepSeek", "primary", True)}
    monkeypatch.setattr(visual_comparison, "_choices", lambda: choices)
    data = dict(limits=[dict(visionModel="deepseek-flash", frames=3)] * 2)
    for backend, configured in [("PRIMARY", True), ("different", False)]:
        choices[frame_acceptance.SECOND] = ("MiMo", backend, configured)
        with pytest.raises(ValueError, match="独立"):
            production_chain._review_models(data)
    choices[frame_acceptance.SECOND] = ("MiMo", "different", True)
    assert production_chain._review_models(data) == frame_acceptance.SECOND


@pytest.mark.parametrize("mode", [None, "production"])
def test_calibration_reports_exact_scoring_version(mode):
    from little_crew.runtime import frame_acceptance, frame_calibration
    contract = frame_acceptance.contract(dict(shotId="A", characters=[], shotSize="medium"), {}, mode=mode)
    sample = dict(image="a"*64, group="G", contract=contract, review=dict(verdict="pass", findings=[]))
    assert frame_calibration.calibrate([sample])["version"] == contract["scoring"]["version"]


def test_usage_binds_preview_to_estimated_calls(client, monkeypatch):
    from little_crew.runtime import production_usage as usage
    _, boards, act = client
    monkeypatch.setattr(usage, "_scene_calls", lambda *_: (3, 3))
    code, pre = act("preview", boards=boards)
    assert code == 200
    assert pre["estimates"] == act("status", chainId=pre["chainId"])[1]["estimates"]
    for row in pre["estimates"]:
        assert not row["expanded"] and row["frames"] == 2
        assert row["references"]["scene"] == 3 and row["low"] == row["high"] == 5
    monkeypatch.setattr(usage, "_scene_calls", lambda *_: (1, 1))
    code, error = act("start", boards=boards, chainId=pre["chainId"], confirmed=True)
    assert code >= 400 and "生图用量" in error["error"]


def test_remaining_usage_counts_only_outstanding_inputs(monkeypatch):
    from little_crew.runtime import production_usage as usage
    def node(key, kind):
        return {"id": key, "artifact": kind}
    nodes = [node("A", "shot.image"), node("B", "shot.image"), node("C", "shot.image"),
             node("set", "scene.image"), node("actor", "character.anchor_set"),
             node("prop", "prop.image"), node("spare", "prop.image")]
    monkeypatch.setattr(usage, "_frame_sources", lambda *_: {"A", "B", "C", "set", "actor", "prop"})
    monkeypatch.setattr(usage, "_scene_calls", lambda *_: (3, 3))
    scope = {"frames": 3, "episode": "E02", "imageService": "fixture"}
    def estimate(ready, edits, reuse):
        return usage.estimate(None, None, {"edits": edits}, {"nodes": nodes}, ready, scope,
                              assets=[{"node": k, "mode": "reusable"} for k in reuse])
    row = estimate([], {}, [])
    assert row["references"] == {"character": 1, "scene": 3, "prop": 1}
    assert row["low"] == row["high"] == 8
    row = estimate(["A", "prop"], {"B": {"adoptReference": True}}, ["set", "actor"])
    assert row["low"] == row["high"] == 1 and row["ready"] == row["adopted"] == 1
    assert row["reuse"] == 2 and row["expanded"]


def test_scene_call_count_follows_adapter(monkeypatch):
    from little_crew.runtime import production_usage as usage
    model = "registry-image:fixture"
    monkeypatch.setattr(usage.canvas_models, "registered_image_backend", lambda *_: object())
    monkeypatch.setattr(usage.canvas_models, "image_reference_limit", lambda _: 2)
    assert usage._scene_calls(model, {}) == (3, 3)
    assert usage._scene_calls(model, {"referenceImages": ["one"]}) == (2, 2)
    assert usage._scene_calls(model, {"referenceImages": ["one", "two"]}) == (3, 3)
    monkeypatch.setattr(usage.canvas_models, "image_reference_limit", lambda _: 0)
    assert usage._scene_calls(model, {}) == (1, 1)
    def unavailable(*args):
        raise ValueError("unavailable")
    monkeypatch.setattr(usage.canvas_models, "registered_image_backend", unavailable)
    assert usage._scene_calls(model, {}) == (1, 3)


def test_blind_review_cannot_be_added_after_confirmation(client):
    _, boards, act = client
    for item in boards:
        ctx = item["context"]
        ctx["request"]["frameDefaults"]["visionModel"] = "deepseek-flash"
        item["confirmedHash"] = build_engine_plan(ctx["request"])["hash"]
    code, preview = act("preview", boards=boards, secondReviewer="mimo-v2.6-flash")
    assert code == 200 and preview["secondReviewer"] == "mimo-v2.6-flash"
    assert act("start", boards=boards, chainId=preview["chainId"], confirmed=True)[0] >= 400
    assert act("preview", boards=boards, secondReviewer="unknown")[0] >= 400
    _, preview = act("preview", boards=boards)
    assert act("start", boards=boards, chainId=preview["chainId"], confirmed=True, secondReviewer="mimo-v2.6-flash")[0] >= 400


def test_confirmation_version_and_replay(client, monkeypatch):
    api, boards, act = client
    starts = []
    monkeypatch.setattr(production_chain, "Thread", lambda **kw: SimpleNamespace(start=lambda: starts.append(kw)))
    code, pre = act("preview", boards=boards)
    assert code == 200, pre
    args = dict(boards=boards, chainId=pre["chainId"])
    assert act("start", **args)[0] >= 400
    assert act("start", **args, confirmed=True, automatic=True)[0] >= 400
    import copy
    original = copy.deepcopy(boards[0]["context"]["edits"])
    boards[0]["context"]["edits"].setdefault("script.final:E01", {})["prompt"] = "changed"
    assert act("start", **args, confirmed=True)[0] >= 400
    boards[0]["context"]["edits"] = original
    for _ in range(2):
        assert act("start", **args, confirmed=True)[1]["phase"] == "running"
    assert len(starts) == 1
    assert act("pause", chainId=pre["chainId"])[1]["phase"] == "pausing"
    api.director_sessions.chain_workers.clear()
    api.director_sessions.recover_goals()
    assert act("status")[1]["phase"] == "interrupted"
    assert act("start", **args, confirmed=True)[1]["phase"] == "interrupted"
    assert len(starts) == 1


@pytest.mark.parametrize("bad", ["duplicate", "series", "version", "video", "vision"])
def test_scope(client, bad):
    _, boards, act = client
    ctx = boards[1]["context"]
    if bad == "duplicate":
        boards.append(boards[1])
    if bad == "series":
        ctx["seriesKey"] = "different"
    if bad == "version":
        boards[1]["confirmedHash"] = "old"
    if bad == "video":
        ctx["request"]["products"].append("shot.video")
    if bad == "vision":
        del ctx["request"]["frameDefaults"]["visionModel"]
    if bad in ("video", "vision"):
        boards[1]["confirmedHash"] = build_engine_plan(ctx["request"])["hash"]
    assert act("preview", boards=boards)[0] >= 400
    assert act("status")[1]["phase"] == "idle"


@pytest.mark.parametrize("label", ["暮", "薄暮", "暮色", "日暮", "黄昏时分"])
def test_scene_alias_is_not_a_new_building(label):
    from little_crew.runtime.series_continuity import scene_binding
    base = scene_binding("外景·蓝桥码头·傍晚")
    assert scene_binding("外景·蓝桥码头·" + label) == base
    assert scene_binding("外景·暮光码头·" + label)["id"] != base["id"]
    assert scene_binding("外景·蓝桥码头·夜")["time"] != base["time"]


@pytest.mark.parametrize("enabled", [True, False])
def test_only_selected_prop_workflows_receive_previous_inventory(enabled):
    first = build_engine_plan(board("E01")["context"]["request"])
    prop = dict(propId="clock", prop="木节拍器")
    carry = closing_state(first, {
        "script.final:E01": dict(type="script.final", status="ready", value=dict(scenes=[dict(text="听声。")])),
        "shot.list:E01": dict(type="shot.list", status="ready", value=dict(shots=[
            dict(direction=dict(endState="松手", propRefs=[prop]))])),
    })
    req = dict(board("E02")["context"]["request"], productionCarry=carry)
    if not enabled:
        req["products"] = [kind for kind in req["products"] if kind != "prop.image"]
    plan = build_engine_plan(req)
    _, flow = engine_workflow({"plan": req, "confirmedHash": plan["hash"], "edits": {}}, validate_dispatch=False)
    nodes = {node["output"]: node for node in flow["nodes"]}
    assert nodes["shot.list"].get("previousProps") == ([prop] if enabled else None)
    for kind in ("script.draft", "script.final", "shot.list"):
        assert "她等船" in nodes[kind]["storySource"]
        assert "不得为制造冲突" in nodes[kind]["params"]["prompt"]


def test_end_state_and_compiler():
    first = build_engine_plan(board("E01")["context"]["request"])
    def result(kind, **value):
        return dict(type=kind, status="ready", value=value)
    carry = closing_state(first, {
        "script.final:E01": result("script.final", scenes=[{"text": "远处灯亮了"}]),
        "shot.list:E01": result("shot.list", shots=[{"direction": {
            "endState": "渔船灯亮着", "endFacts": [{"environment": "雾散"}], "endHoldings": ["伞"]}}]),
    })
    assert "雾散" in carry["facts"] and "伞" in carry["holdings"]
    with pytest.raises(ValueError):
        validate_carry({**carry, "end": "未亮"}, "E02")
    with pytest.raises(ValueError):
        validate_carry(carry, "E01")
    second = board("E02")
    req = dict(second["context"]["request"], productionCarry=carry)
    plan = build_engine_plan(req)
    assert second["confirmedHash"] != plan["hash"]
    _, flow = engine_workflow({"plan": req, "confirmedHash": plan["hash"], "edits": {}}, validate_dispatch=False)
    for node in flow["nodes"]:
        if node["output"] in {"script.final", "shot.list", "script.draft"}:
            assert "渔船灯亮着" in node["params"]["prompt"] and "雾散" in node["params"]["prompt"]
            assert node["episodeArc"]["previous"] == "渔船灯亮着"


@pytest.mark.parametrize("state,expected", [("unverified","blocked"), ("verified","advance"),
                                            ("needs-confirmation","expand"), ("failed","blocked")])
def test_receipts(state, expected, tmp_path):
    step = dict(id="a", status="verified", artifact="shot.list")
    task = dict(state=state, steps=[step])
    run = SimpleNamespace(state="succeeded", result={"replan":{"plan":{}}})
    assert director_followup.receipt(task, run, tmp_path)["transition"] == expected
    step.update(artifact="shot.image")
    assert director_followup.receipt(task, run, tmp_path)["transition"] != "advance"
    run.state = "unknown"
    assert director_followup.receipt(task, run, None)["transition"] == "blocked"


def test_joint_review_rejects_changed_media(tmp_path):
    from little_crew.runtime.production_review import collect
    from little_crew.runtime.visual_comparison import evidence
    file = tmp_path / ("a"*32 + ".png")
    file.write_bytes(b"sample")
    proof = evidence([("first", file)], "review")
    value = {"shotNumber": 1, "image": "/v1/workflow-media/" + file.name, "visualReview": {"inputs": proof}}
    plan = {"episodeId": "E01", "nodes": [{"id": "f", "artifact": "shot.image"}]}
    assert collect(plan, {"f": {"value": value}}, tmp_path)[0][0] == 1
    file.write_bytes(b"changed")
    with pytest.raises(ValueError, match="原图"):
        collect(plan, {"f": {"value": value}}, tmp_path)


def test_unverified_is_not_permission_to_repaint():
    plan = {"episodeId": "E01", "nodes": [{"id": "f", "artifact": "shot.image", "title": "第一镜"}]}
    records = {"f": {"value": {"visualReview": {"verdict": "unverified", "error": "network"}}}}
    review, = director_followup.frame_reviews(plan, records)
    assert review["kind"] == "recheck" and not review.get("pointer")
    records["f"]["value"]["visualReview"]["findings"] = [{"severity": "uncertain", "problem": "看不清"}]
    assert director_followup.frame_reviews(plan, records)[0]["kind"] == "inspect"
    records["f"]["value"]["visualReview"]["findings"] = []
    records["f"]["value"]["visualReview"]["verdict"] = "pass"
    assert director_followup.frame_reviews(plan, records)[0]["kind"] == "inspect"
    records["f"]["value"]["visualReview"].pop("error")
    assert director_followup.frame_reviews(plan, records) == []
