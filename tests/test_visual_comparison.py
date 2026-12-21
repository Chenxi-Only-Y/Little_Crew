"""Local-only acceptance of independently reviewed single-frame repair chains."""
from time import sleep, monotonic

from PIL import Image

from little_crew.api.server import ApiServer
from little_crew.models.spec import Backend, BackendKind
from little_crew.runtime import visual_comparison
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow import execute_node_workflow


def test_empty_scene_does_not_repeat_actor_or_story_props(tmp_path):
    request = {"script": "[场1] 灯塔值班室\n[道具] 黄铜罗盘\n@林夏 握着黄铜罗盘。", "products": ["scene.image"]}
    plan = build_engine_plan(request)
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": "scene.image:scene-1"})
    sample = tmp_path / "test.png"
    Image.new("RGB", (320, 180), "green").save(sample)
    calls = []
    execute_node_workflow(workflow, media_root=tmp_path, render_image=lambda req: calls.append(req) or sample)
    prompt = calls[0]["prompt"]
    assert "灯塔值班室" in prompt and "空景底图" in prompt
    assert "黄铜罗盘" not in prompt and "林夏" not in prompt


def test_repair_keeps_better_asset_and_review_does_not_render(tmp_path, monkeypatch):
    import json

    out = tmp_path / "out"
    media = out / "_workflow_media"
    media.mkdir(parents=True)
    ref = "e" * 32 + ".png"
    Image.new("RGB", (32, 32), "red").save(media / ref)
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(out))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    backend = Backend(BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture")
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: backend)
    renders, checks = [], []

    def render(body, **kwargs):
        renders.append(body)
        pic = tmp_path / "fixture.png"
        Image.new("RGB", (64, 32), (0, len(renders), 0)).save(pic)
        return pic

    class Vision:
        configured = True

        def __init__(self, model, **kwargs):
            self.model = model

        def require_license(self, *, vision):
            assert vision

        def chat_image(self, prompt, *args, **kwargs):
            checks.append((self.model, prompt))
            comparing = self.model != "other" and len(renders) > 1
            assert len(kwargs["additional_images"]) == (2 if comparing else 1)
            assert ("返工原图" in prompt) == comparing
            n = 0 if self.model == "other" else len(renders)
            return json.dumps({"verdict": "revise" if n else "pass", "findings": [
                {"image": 1, "category": "prop", "problem": f"纹路偏差{i}", "suggestion": "修正纹路"} for i in range(n)]})

    monkeypatch.setattr(api, "_workflow_image", render)
    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    monkeypatch.setattr(visual_comparison, "_choices", lambda: {
        "vlm-judge-cloud": ("first", "alpha", True), "alias": ("also first", "ALPHA", True),
        "other": ("second", "beta", True), "disabled": ("third", "gamma", False)})
    target = "shot.image:manual-frame"
    plan = {"episodeId": "E01", "manual": True, "additions": [
        {"id": "frame", "artifact": "shot.image", "shotNumber": 1, "position": {"x": 0, "y": 0}}]}
    edit = {"vision": True, "visionModel": "vlm-judge-cloud", "sourceText": "罗盘", "referenceImages": [ref]}
    body = {"boardId": "board", "plan": plan, "confirmedHash": build_engine_plan(plan)["hash"],
            "target": target, "edits": {target: edit}, "confirmModelUse": True}

    def submit(**extra):
        status, ticket = api.route("POST", "/v1/engine-workflow", {**body, **extra})
        assert status == 202, ticket
        run = api.runs.get(ticket["runId"])
        deadline = monotonic() + 8
        while run.state in ("pending", "running", "queued"):
            assert monotonic() < deadline
            sleep(.01)
        assert run.state == "succeeded", run.as_dict()
        return run.result["nodes"][target]

    first = submit()
    revision = first["mediaRevision"]
    repaired = {"prompt": "【本镜抽检返工】修正纹路【返工要求结束】"}
    second = submit(repairFrom=revision, confirmQualityRepair=True, force=True, reuseInputs=True,
                    edits={target: {**edit, **repaired}})
    assert second["retainedVersion"]["mediaRevision"] == revision
    assert second["mediaRevision"] != revision
    pinned = submit(edits={target: {**edit, "mediaRevision": revision}})
    assert pinned["value"]["image"] == first["value"]["image"] and len(renders) == 2
    status, page = api.route("POST", "/v1/engine-media-history", body)
    assert status == 200 and page["total"] == 2
    assert page["versions"][0]["reviewers"] == [{"id": "other", "title": "second"}]
    check = {**body, "revision": revision, "reviewer": "other", "confirmSecondOpinion": True}
    url = "/v1/engine-media-recheck"
    for patch in ({"confirmModelUse": False}, {"confirmSecondOpinion": False}, {"reviewer": "alias"},
                  {"reviewer": "disabled"}, {"boardId": "other"}, {"reviewer": "vlm-judge-cloud"}):
        assert api.route("POST", url, {**check, **patch})[0] == 400
    assert len(checks) == 2
    status, review = api.route("POST", url, check)
    assert status == 200 and review["state"] == "different", review
    assert checks[-1] == ("other", checks[0][1])
    assert api.route("POST", url, check)[1] == review
    page = api.route("POST", "/v1/engine-media-history", body)[1]
    v = next(row for row in page["versions"] if row["id"] == revision)
    assert v["secondOpinion"] == review and v["value"]["visualReview"]["verdict"] == "revise"
    Image.new("RGB", (32, 32), "blue").save(media / ref)
    assert api.route("POST", url, {**check, "revision": second["mediaRevision"]})[0] == 400
    assert len(checks) == 3 and len(renders) == 2


def test_disputed_or_interrupted_opinion_cannot_auto_pin(tmp_path, monkeypatch):
    import json

    node = {"id": "image", "output": "shot.image"}
    key = "b" * 64
    report = {"inputs": {"brief": "校对", "images": [{"label": "首帧"}]}, "model": "main",
              "verdict": "pass", "findings": []}
    row = {"value": {"visualReview": report}, "runId": "first", "attempt": 0}
    monkeypatch.setattr(visual_comparison.media_history, "read", lambda *args: row)
    candidate = {"value": {"visualReview": {**report, "verdict": "revise", "findings": [{}]}}}

    def choice():
        return visual_comparison.retained(tmp_path, tmp_path, "episode", node, candidate, key, exclude=lambda _: False)

    path = visual_comparison._path(tmp_path, "episode", node, key)
    path.parent.mkdir(parents=True)
    assert choice()["mediaRevision"] == key
    for record in ("", "null", '{"state":"pending","started":1}', '{"state":"different"}'):
        path.write_text(record, encoding="utf8")
        assert choice() is None
    path.write_text(json.dumps({"state": "same"}), encoding="utf8")
    assert choice()["mediaRevision"] == key
    candidate["value"]["visualReview"]["model"] = "changed"
    assert choice() is None
