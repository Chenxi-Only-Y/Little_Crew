"""Offline paired-frame checks, real canvas API and a deterministic visual test double."""
from __future__ import annotations

import json
from time import monotonic, sleep
from types import SimpleNamespace

import pytest
from PIL import Image

from little_crew.api.server import ApiServer
from little_crew.models.spec import Backend, BackendKind
from little_crew.runtime.canvas_continuity import audit_holdings
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.node_workflow_media import publish_image
from little_crew.runtime.visual_continuity import evaluate

PROBLEM = {"category": "costume", "subject": "林夏", "severity": "major", "side": "right",
           "problem": "上镜黄雨衣，下镜红外套", "suggestion": "恢复黄色雨衣"}


def shots(n):
    return [{"characters": ["林夏"], "sceneId": "S1", "shotId": f"s{i}",
             "direction": {"propRefs": [{"propId": "key", "prop": "钥匙"}]}} for i in range(n)]


@pytest.mark.parametrize("raw", [None, True, {}, {"consistent": 1, "issues": []},
                                  {"consistent": False, "issues": []}, {"consistent": True, "issues": [PROBLEM]},
                                  {"consistent": False, "issues": [None]}])
def test_incomplete_evidence(raw):
    assert evaluate(raw, shots(2), (), 1, "frames")["status"] == "unverified"


@pytest.mark.parametrize("patch", [{"subject": "其他人"}, {"severity": "minor"}, {"side": "unknown"},
                                   {"category": "action"}, {"category": "prop", "subject": "杯子"}])
def test_no_model_selected_target(patch):
    row = {**PROBLEM, "targetNodeId": "fake", **patch}
    finding, = evaluate({"consistent": False, "issues": [row]}, shots(2), (), 1, "frames")["findings"]
    assert "targetNodeId" not in finding


@pytest.mark.parametrize("category,subject", [("identity", "林夏"), ("prop", "钥匙"), ("scene", "场景"), ("action", "林夏")])
def test_clip_address(category, subject):
    issue = {**PROBLEM, "category": category, "subject": subject, "side": "left", "targetNodeId": "fake"}
    result = evaluate({"consistent": False, "issues": [issue]}, shots(2),
                      ({"nodeId": "clipA", "video": "a.mp4"}, {}), 3, "clips")
    finding, = result["findings"]
    assert (finding["shotNumber"], finding["targetNodeId"], finding["sourceMedia"]) == (3, "clipA", "a.mp4")


@pytest.mark.parametrize("mode,key", [("frames", "startFacts"), ("clips", "endFacts")])
@pytest.mark.parametrize("kind,subject,one,two", [
    ("costume", "林夏", {"character": "林夏", "wardrobe": "黄雨衣"}, {"character": "林夏", "wardrobe": "红外套"}),
    ("prop", "钥匙", {"prop": "钥匙", "propId": "key", "position": "桌面"},
     {"prop": "钥匙", "propId": "key", "position": "口袋"}),
])
def test_authored_change_needs_manual_check(mode, key, kind, subject, one, two):
    left, right = shots(2)
    left["direction"][key] = [one]
    right["direction"]["startFacts"] = [two]
    issue = {**PROBLEM, "subject": subject, "category": kind}
    result = evaluate({"consistent": False, "issues": [issue]}, (left, right), (), 1, mode)
    assert result["status"] == "unverified" and "targetNodeId" not in result["findings"][0]
    assert "剧情安排" in result["findings"][0]["suggestion"]


@pytest.mark.parametrize("returned", [
    None, {}, [], [{"id": "2.1", "observed": "戴帽", "verdict": "mismatch"}],
    [{"id": "1.1", "observed": " ", "verdict": "mismatch"}],
    [{"id": "1.1", "observed": "戴帽", "verdict": "match"}] * 2,
    [{"id": "1.1", "observed": "戴帽", "verdict": "fail"}],
])
def test_unreliable_opening_cannot_pass_or_trigger_repair(returned):
    from little_crew.runtime import frame_constraints

    shot = {"shotId": "a", "characters": ["林夏"], "direction": {"startState": "林夏放下帽兜"}}
    spec = frame_constraints.specifications([shot], None, set())
    frame = {"frameSource": "generated", "nodeId": "n", "image": "i"}
    checks = frame_constraints.verify(spec, returned, [shot], [frame], [1])
    assert len(checks) == 1 and checks[0]["verdict"] == "unknown" and "targetNodeId" not in checks[0]
    visual = {"status": "pass", "findings": []}
    frame_constraints.merge_checks(visual, checks)
    assert visual["status"] == "unverified" and not visual["findings"]


def test_opening_external_frame_is_review_only():
    from little_crew.runtime import frame_constraints

    shot = {"shotId": "a", "characters": ["林夏"], "direction": {"startState": "双手插在口袋"}}
    spec = frame_constraints.specifications([shot], None, set())
    assert not frame_constraints.specifications([shot], None, {"a"})
    reply = [{"id": "1.1", "verdict": "mismatch", "observed": "左手提包", "targetNodeId": "forged"}]
    checks = frame_constraints.verify(spec, reply, [shot], [{"nodeId": "uploaded"}], [1])
    assert checks[0]["verdict"] == "mismatch" and "targetNodeId" not in checks[0]


def test_sample_cap_and_recheck(tmp_path):
    file = tmp_path / "color.png"
    Image.new("RGB", (40, 32), "green").save(file)
    url = publish_image(tmp_path, file)
    calls = []

    def look(*args, **kwargs):
        calls.append(args[0])
        return '{"visual":{"consistent":true,"issues":[]}}'

    data = shots(7)
    inputs = [SimpleNamespace(as_dict=lambda s=s: s) for s in data]
    frames = [{"shot": row, "image": url} for row in data]

    def check(**opts):
        return audit_holdings(inputs, frames, [], root=tmp_path, ffmpeg=None, vision=SimpleNamespace(chat_image=look), **opts)

    data[0]["transition"] = "jump_cut"
    pairs = check()
    assert len(calls) == 3 and len(pairs) == 5 and pairs[-1]["deferred"]
    assert pairs[0]["status"] == "pass" and "首帧" in calls[0]
    assert len(check(around="s5")) == 2 and len(calls) == 5
    frames.append(frames[-1])
    assert check(around="s6")[0]["status"] == "unverified" and len(calls) == 5


@pytest.mark.requires_ffmpeg
def test_video_and_hands_share_one_request(tmp_path, monkeypatch):
    from dataclasses import replace

    from little_crew.runtime import node_workflow_roles
    from little_crew.runtime.engine_canvas import engine_workflow
    from little_crew.runtime.node_workflow import execute_node_workflow
    from little_crew.runtime.video import find_ffmpeg

    if not find_ffmpeg():
        pytest.skip("FFmpeg needed to sample adjacent clips")
    original = node_workflow_roles.ROLE_RUNNERS["storyboard_artist"]
    key = {"character": "林夏", "prop": "钥匙", "propId": "key", "hand": "right"}

    def storyboard(run):
        listing = original(run)
        return replace(listing, shots=tuple(replace(s, characters=("林夏",), direction={
            "startHoldings": [key], "endHoldings": [key]}) for s in listing.shots))

    calls = []

    class Vision:
        configured = True

        def __init__(self, model):
            self.model_id = model

        def chat_image(self, prompt, image, **kwargs):
            assert "上镜末段" in prompt and "下镜开场" in prompt and "钥匙" in prompt
            calls.append(kwargs["what"])
            pos = {"torsoX": 500, "facing": "front", "propX": 100, "uncrossed": True}
            return json.dumps({"holdings": {"key": [pos, pos, pos]},
                               "visual": {"consistent": False, "issues": [PROBLEM]}})

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    monkeypatch.setitem(node_workflow_roles.ROLE_RUNNERS, "storyboard_artist", storyboard)
    frame = tmp_path / "sample.png"
    Image.new("RGB", (128, 72), "green").save(frame)
    request = {"script": "[场1] 站台\n@林夏 等车。", "shotCount": 2, "products": ["shot.video", "continuity.report"]}
    report = "continuity.report:E01"
    _, graph = engine_workflow({"plan": request, "confirmedHash": build_engine_plan(request)["hash"],
                                "target": report, "confirmModelUse": True,
                                "edits": {report: {"vision": True, "visionModel": "mimo-v2.6-flash"}}})
    rows = execute_node_workflow(graph, media_root=tmp_path / "media", cache_dir=tmp_path / "cache",
                                 render_image=lambda _: frame, allow_vision=True)["nodes"]
    pair, = rows[report]["value"]["pairs"]
    assert calls == ["镜头持物衔接"] and len(pair["evidence"]) == 2
    assert pair["status"] == "revise" and not pair["issues"]
    assert pair["visual"]["findings"][0]["targetNodeId"] == "shot.video:shot-002"


@pytest.mark.parametrize("persists", [False, True, "cut", "fade", "different"])
def test_canvas_cross_shot_repair(tmp_path, monkeypatch, persists):
    grouped = isinstance(persists, str)
    if grouped:
        from little_crew.runtime import node_workflow_roles
        from dataclasses import replace
        original = node_workflow_roles.ROLE_RUNNERS["storyboard_artist"]

        def storyboard(run):
            listing = original(run)
            return replace(listing, shots=tuple(replace(s, characters=("林夏",),
                transition="fade" if persists == "fade" else "cut",
                direction={"startState": "林夏帽兜垂在颈后" if i == 0 or persists != "different" else "林夏戴着帽子"})
                for i, s in enumerate(listing.shots)))

        monkeypatch.setitem(node_workflow_roles.ROLE_RUNNERS, "storyboard_artist", storyboard)
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    backend = Backend(BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture")
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: backend)
    calls, reviews = [], []

    def render(body, **kwargs):
        calls.append(body)
        path = tmp_path / (str(len(calls)) + ".png")
        Image.new("RGB", (64, 48), "red" if len(calls) == 2 else "yellow").save(path)
        return path

    class Vision:
        configured = True

        def __init__(self, model):
            self.model_id = model

        def chat_image(self, prompt, image, **kwargs):
            assert "林夏" in prompt and kwargs["what"] == "跨镜一致性审计"
            reviews.append(prompt)
            if grouped:
                assert "开场放下帽兜" in prompt
                mismatch = len(reviews) == 1
                return json.dumps({"visual": {"consistent": True, "issues": []},
                    "checks": [{"id": f"{i}.1", "verdict": "mismatch" if mismatch else "match",
                                "observed": "黄色帽兜罩住头部" if mismatch else "头发露出，帽兜在颈后",
                                "targetNodeId": "forged"} for i in (1, 2)]})
            drift = persists or len(reviews) == 1
            return json.dumps({"visual": {"consistent": not drift, "issues": [PROBLEM] if drift else []}})

    monkeypatch.setattr(api, "_workflow_image", render)
    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    request = {"script": "[场1] 站台\n@林夏 站在灯下。", "shotCount": 2, "products": ["shot.image", "continuity.report"]}
    plan = build_engine_plan(request)
    report, target = "continuity.report:E01", "shot.image:shot-002"
    assert {e["label"] for e in plan["edges"] if e["to"] == report} == {"shot.list", "shot.image"}
    edits = {report: {"vision": True, "visionModel": "mimo-v2.6-flash"}}
    base = {"plan": request, "boardId": "paired", "confirmedHash": plan["hash"], "edits": edits, "confirmModelUse": True}

    def post(**opts):
        return api.route("POST", "/v1/engine-workflow", {**base, **opts})

    def run(**opts):
        status, msg = post(**opts)
        assert status == 202, msg
        task = api.runs.get(msg["runId"])
        deadline = monotonic() + 15
        while monotonic() < deadline and task.state in ("queued", "running", "pending"):
            sleep(.02)
        assert task.state == "succeeded", (task.error, task.result and task.result.get("reason"))
        return task.run_id, task.result["nodes"]

    assert post(target=report, confirmModelUse=False)[0] == 400
    rid, records = run(target=report)
    assert len(reviews) == 1
    pair, = records[report]["value"]["pairs"]
    if grouped:
        assert pair["status"] == "revise" and bool(pair.get("openingOnly")) == (persists == "fade")
        assert pair["visual"].get("boundaryStatus") == (None if persists == "fade" else "pass")
        targets = [f["targetNodeId"] for f in pair["visual"]["findings"]]
        assert targets == ["shot.image:shot-001", target]
        items = [dict(target=k, source=records[k]["mediaRevision"],
                      boundary=dict(runId=rid, reportId=report, pairIndex=0, findingIndex=i))
                 for i, k in enumerate(targets)]
        batch = dict(onlyTargets=targets, force=True, reuseInputs=True, repairBatch=items,
                     edits={**edits, **{k: {"prompt": "放下帽兜，保持原有服饰"} for k in targets}},
                     confirmQualityRepair=True)
        count = len(calls)
        if persists == "different":
            assert post(**batch)[0] == 400 and len(calls) == count
            return
        for patch in ({"confirmQualityRepair": False}, {"confirmModelUse": False}, {"downstream": True},
                      {"onlyTargets": [target, target]}, {"repairBatch": items[::-1]},
                      {"repairBatch": [items[0], dict(items[1], source=items[0]["source"])]}):
            assert post(**{**batch, **patch})[0] == 400
        assert len(calls) == count
        _, changed = run(**batch)
        assert len(calls) == count + 2 and report not in changed and len(reviews) == 1
        assert all(changed[k]["repairAttempt"] == 1 and changed[k]["mediaRevision"] != records[k]["mediaRevision"] for k in targets)
        _, checked = run(target=report, force=True, reuseInputs=True, edits=batch["edits"])
        assert checked[report]["value"]["pairs"][0]["status"] == "pass"
        assert len(calls) == count + 2 and len(reviews) == 2
        return
    finding, = pair["visual"]["findings"]
    assert finding["targetNodeId"] == target and pair["status"] == "revise" and len(pair["evidence"]) == 2
    ref = {"runId": rid, "reportId": report, "pairIndex": 0, "findingIndex": 0}
    repair = dict(target=target, reuseInputs=True, force=True, repairFrom=records[target]["mediaRevision"],
                  confirmQualityRepair=True, repairBoundary=ref, edits={**edits, target: {"prompt": "恢复黄色雨衣"}})
    for patch in ({"confirmQualityRepair": False}, {"downstream": True}, {"boardId": "other"},
                  {"repairBoundary": {**ref, "pairIndex": -1}}, {"repairBoundary": {**ref, "findingIndex": False}},
                  {"target": "shot.image:shot-001", "repairFrom": records["shot.image:shot-001"]["mediaRevision"]}):
        assert post(**{**repair, **patch})[0] == 400
    count = len(calls)
    _, changed = run(**repair)
    assert len(calls) == count + 1 and changed[target]["repairAttempt"] == 1
    assert changed[target]["mediaRevision"] != repair["repairFrom"] and report not in changed
    assert post(**{**repair, "repairFrom": changed[target]["mediaRevision"]})[0] == 400
    recheck = dict(target=report, force=True, reuseInputs=True, edits=repair["edits"], reviewAroundShotId=finding["shotId"])
    latest, checked = run(**recheck)
    assert checked[report]["value"]["pairs"][0]["status"] == ("revise" if persists else "pass")
    assert checked[target]["mediaRevision"] == changed[target]["mediaRevision"]
    assert checked[target]["repairAttempt"] == 1
    assert len(reviews) == 2 and len(calls) == count + 1
    if persists:
        repair.update(repairBoundary={**ref, "runId": latest}, repairFrom=checked[target]["mediaRevision"])
        _, second = run(**repair)
        assert second[target]["repairAttempt"] == 2
        latest, checked = run(**recheck)
        assert checked[target]["mediaRevision"] == second[target]["mediaRevision"]
        repair.update(repairBoundary={**ref, "runId": latest}, repairFrom=checked[target]["mediaRevision"])
        status, response = post(**repair)
        assert status == 400 and "已返工两次" in str(response)
        assert len(calls) == count + 2
