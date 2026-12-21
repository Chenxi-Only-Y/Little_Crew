from time import monotonic, sleep

from PIL import Image
import pytest

from little_crew.api.server import ApiServer
from little_crew.models.spec import Backend, BackendKind
from little_crew.runtime import media_history, node_workflow_vision
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow_media import media_path, publish_image


def test_media_history_api(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    picture = tmp_path / "fixture.png"
    backend = Backend(BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture")
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: backend)
    calls = []

    def render(body, **kwargs):
        calls.append(body)
        Image.new("RGB", (32, 32), "teal" if len(calls) == 1 else "red").save(picture)
        return picture

    monkeypatch.setattr(api, "_workflow_image", render)
    target = "scene.image:manual-set"
    request = {"manual": True, "additions": [{"artifact": "scene.image", "id": "set", "position": {"x": 0, "y": 0}}]}
    edit = {"sourceText": "候车室", "inputMode": "manual"}
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": target,
            "boardId": "test", "edits": {target: edit}, "force": True}

    def submit(data):
        status, response = api.route("POST", "/v1/engine-workflow", data)
        assert status == 202, response
        run = api.runs.get(response["runId"])
        deadline = monotonic() + 5
        while monotonic() < deadline and run.state in ("queued", "running", "pending"):
            sleep(0.02)
        assert run.result and run.result.get("nodes"), run.as_dict()
        row = run.result["nodes"][target]
        assert row["status"] == "ready", row
        return row

    first = submit(body)
    second = submit(body)
    assert first["mediaRevision"] != second["mediaRevision"]
    cached = submit({**body, "force": False})
    assert cached["mediaRevision"] == second["mediaRevision"]
    path = "/v1/engine-media-history"
    status, page = api.route("POST", path, body)
    assert status == 200 and page["total"] == 2, page
    assert api.route("POST", path, {**body, "boardId": "else"})[1]["total"] == 0
    revision = first["mediaRevision"]
    assert api.route("POST", path, {**body, "revision": revision})[1]["value"] == first["value"]
    feedback = "/v1/engine-media-feedback"
    summary = "/v1/engine-model-quality"
    vote = {**body, "revision": revision, "rating": "poor", "issues": ["scene"]}
    assert api.route("POST", feedback, {**vote, "boardId": "else"})[0] == 400
    assert api.route("POST", feedback, {**vote, "issues": ["invalid"]})[0] == 400
    assert api.route("POST", feedback, vote)[0] == 200
    assert api.route("POST", feedback, vote)[0] == 200
    page = api.route("POST", path, body)[1]
    assert next(v for v in page["versions"] if v["id"] == revision)["quality"]["rating"] == "poor"
    status, data = api.route("POST", summary, body)
    assert status == 200 and len(data["rows"]) == 1, data
    stats = data["rows"][0]
    assert stats["rated"] == stats["poor"] == 1 and stats["count"] == 2
    assert stats["issues"] == {"scene": 1} and not stats["recommended"]
    assert api.route("POST", feedback, {**vote, "rating": None, "issues": []})[0] == 200
    assert api.route("POST", summary, body)[1]["rows"][0]["rated"] == 0
    assert api.route("POST", summary, {**body, "boardId": "else"})[1]["rows"] == []
    pinned = {**body, "edits": {target: {**edit, "mediaRevision": revision}}}
    assert submit(pinned)["value"] == first["value"]
    assert len(calls) == 2
    assert api.route("POST", "/v1/engine-workflow", {**pinned, "boardId": "else"})[0] == 400
    assert api.route("POST", "/v1/engine-workflow", {**body, "repairFrom": revision})[0] == 400
    assert len(calls) == 2

    from little_crew.runtime.workflow_engines import image
    def review(run, result):
        return {**result, "consistencyReview": {"verdict": "revise", "findings": [
            {"sample": "原图", "problem": "偏色", "suggestion": "保留蓝色"}]}}
    monkeypatch.setattr(image, "review_generated_reference", review)
    monkeypatch.setattr("little_crew.runtime.node_workflow.review_generated_reference", review, raising=False)
    class LocalVision:
        configured = True
        def __init__(self, *args, **kwargs):
            pass

        def chat_image(self, *args, **kwargs):
            return '{"observations":[{"image":1,"details":"蓝色"}],"optimizedPrompt":"保留蓝色"}'

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", LocalVision)
    checked = {**edit, "vision": True, "visionModel": "vlm-judge-cloud", "checkConsistency": True,
               "referenceImages": [first["value"]["image"].split("/")[-1]]}
    reviewed = submit({**body, "edits": {target: checked}, "confirmModelUse": True})
    repair = {**body, "reuseInputs": True, "confirmModelUse": True, "repairFrom": reviewed["mediaRevision"],
              "edits": {target: {**checked, "prompt": "保留蓝色"}}}
    assert api.route("POST", "/v1/engine-workflow", repair)[0] == 400
    repair["confirmQualityRepair"] = True
    repair["repairFinding"] = {"report": "consistencyReview", "index": 1}
    assert api.route("POST", "/v1/engine-workflow", repair)[0] == 400
    repair["repairFinding"]["index"] = 0
    for attempt in (1, 2):
        row = submit(repair)
        assert row["repairAttempt"] == attempt
        assert row["repairCheck"]["status"] == "unverified"
        repair["repairFrom"] = row["mediaRevision"]
    assert api.route("POST", "/v1/engine-workflow", repair)[0] == 400


def test_frozen_frame_is_read_by_cover(tmp_path):
    from little_crew.runtime.node_workflow import execute_node_workflow
    source = "shot.image:manual-original"
    target = "cover.image:manual-result"
    request = {"manual": True, "additions": [
        {"artifact": "shot.image", "id": "original", "shotNumber": 1, "position": {"x": 0, "y": 0}},
        {"artifact": "cover.image", "id": "result", "position": {"x": 300, "y": 0}}],
        "links": [{"from": source, "to": target}]}
    plan = build_engine_plan(request)
    _, graph = engine_workflow({"plan": request, "target": target, "confirmedHash": plan["hash"],
                                "edits": {source: {"mediaRevision": "a" * 64}}})
    path = tmp_path / "fixture.png"
    Image.effect_noise((640, 360), 50).convert("RGB").save(path)
    value = {"image": publish_image(tmp_path, path)}
    snapshots = {source: {"type": "shot.image", "attempt": 0, "value": value, "evidence": {}}}
    result = execute_node_workflow(graph, media_root=tmp_path, media_revisions=snapshots)["nodes"]
    assert result[target]["status"] == "ready", result
    assert result[target]["value"]["candidateCount"] == 1
    with Image.open(media_path(tmp_path, result[target]["value"]["image"])) as cover, Image.open(path) as original:
        assert cover.tobytes() == original.tobytes()
    assert execute_node_workflow(graph, media_root=tmp_path)["nodes"][source]["status"] == "blocked"


def test_video_repair_prompt_is_in_model_input():
    from little_crew.runtime.workflow_engines.video import prepare_shot
    target = "shot.video:manual-test"
    request = {"manual": True, "additions": [
        {"artifact": "shot.video", "id": "test", "shotNumber": 1, "position": {"x": 0, "y": 0}}]}
    _, graph = engine_workflow({"plan": request, "target": target, "confirmedHash": build_engine_plan(request)["hash"],
                                "edits": {target: {"prompt": "保持背景稳定", "videoModel": "registry-video:test"}}},
                               validate_dispatch=False)
    _, prompt = prepare_shot(graph["nodes"][0], {"description": "抬手"}, None)
    assert "保持背景稳定" in prompt and "抬手" in prompt


def test_repair_chain_and_file_integrity(tmp_path):
    node = {"output": "shot.image", "id": "n"}
    picture = tmp_path / "fixture.png"
    Image.new("RGB", (32, 32), "teal").save(picture)
    url = publish_image(tmp_path, picture)
    value = {"image": url, "visualReview": {"verdict": "revise"}}
    ready = {"status": "ready", "type": node["output"], "value": value}
    args = tmp_path, tmp_path, "board", node
    key = media_history.save(*args, ready, "run", attempt=1, repair_from="previous")
    row = media_history.read(*args, key)
    assert media_history.repair_attempt(row) == 2
    assert media_history.save(*args, ready, "cached") == key and ready["repairAttempt"] == 1
    with pytest.raises(ValueError, match="两次"):
        media_history.repair_attempt({**row, "attempt": 2})
    with pytest.raises(ValueError, match="返工意见"):
        media_history.repair_attempt({**row, "value": {"visualReview": {"verdict": "unverified"}}})
    media_path(tmp_path, url).write_bytes(b"broken")
    with pytest.raises(ValueError, match="失效"):
        media_history.read(*args, key)


def test_visual_categories_keep_evidence(monkeypatch, tmp_path):
    issue = {"image": 1, "problem": "帽子消失", "suggestion": "保留红帽", "category": "costume"}
    monkeypatch.setattr(node_workflow_vision, "inspect_images", lambda *a, **kw: {"verdict": "revise", "findings": [issue]})
    report = node_workflow_vision.audit_images(None, [("第 2 秒", tmp_path)], "核对服装", what="视频")
    assert report["findings"] == [{"sample": "第 2 秒", "problem": "帽子消失", "suggestion": "保留红帽", "category": "costume"}]


def test_contradictory_visual_pass_is_not_accepted(monkeypatch, tmp_path):
    issue = {"image": 1, "problem": "背景变了", "suggestion": "还原门口", "category": "scene"}
    monkeypatch.setattr(node_workflow_vision, "inspect_images", lambda *a, **kw: {"verdict": "pass", "findings": [issue]})
    report = node_workflow_vision.audit_images(None, [("首帧", tmp_path)], "核对场景", what="首帧")
    assert report["verdict"] == "unverified" and report["findings"][0]["category"] == "scene"


def test_same_pixels_still_advance_repairs(tmp_path):
    picture = tmp_path / "fixture.png"
    Image.new("RGB", (32, 32), "teal").save(picture)
    value = {"image": publish_image(tmp_path, picture), "visualReview": {"verdict": "revise"}}
    args = tmp_path, tmp_path, "board", {"output": "shot.image", "id": "n"}
    ready = {"status": "ready", "type": "shot.image", "value": value}
    key = media_history.save(*args, ready, "original")
    keys = {key}
    for attempt in (1, 2):
        key = media_history.save(*args, ready, "repair", repair_from=key, attempt=attempt)
        keys.add(key)
    assert len(keys) == 3
    with pytest.raises(ValueError, match="两次"):
        media_history.repair_attempt(media_history.read(*args, key))


def test_repair_result_needs_comparable_evidence():
    from little_crew.runtime.generation_quality import compare_repair, selected_finding

    report = {"model": "judge", "verdict": "revise", "samples": ["首帧"], "findings": [{"sample": "首帧", "category": "identity"}]}
    pointer = {"report": "visualReview", "index": 0}
    finding = selected_finding({"value": {"visualReview": report}}, pointer)

    def check(**patch):
        return compare_repair(finding, {"visualReview": {**report, **patch}})["status"]

    assert check() == "same_category"
    assert check(verdict="pass", findings=[]) == "sample_pass"
    assert check(verdict="pass", findings=[], samplingIssues=["缺帧"]) == "unverified"
    assert check(verdict="pass", findings=[], samples=["尾帧"]) == "unverified"
    assert check(verdict="pass", findings=[], model="other") == "unverified"
    assert check(findings=[{"category": "scene"}]) == "needs_review"
    for patch in ({"report": "review.verdict"}, {"index": True}, {"index": -1}, {"index": 1}):
        with pytest.raises(ValueError):
            selected_finding({"value": {"visualReview": report}}, {**pointer, **patch})
