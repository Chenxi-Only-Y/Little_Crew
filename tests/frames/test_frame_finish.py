"""No network. Verify final pixels, reference order, and inspection of the published version."""
import json
from time import monotonic, sleep

import pytest
from PIL import Image

from little_crew.api.server import ApiServer
from little_crew.models.spec import Backend, BackendKind
from little_crew.runtime import frame_finish, generation_quality, node_workflow_vision, visual_comparison
from little_crew.runtime.engine_canvas import build_engine_plan


@pytest.mark.parametrize("bad", [[], [False, 100, 500, 600], [0, 0, 1000, 1000], [0, 0, 500, 1001],
                                  [0, 0, 10, 200], [300, 300, 200, 600], None, "1,2,3,4"])
def test_bad_region_is_refused(bad):
    with pytest.raises(ValueError):
        frame_finish.validate_region(bad)


@pytest.mark.parametrize("source,target", [((1672, 941), (1536, 1024)), ((941, 1672), (1024, 1536))])
def test_close_aspects_have_no_blurred_border(source, target):
    from PIL import ImageOps
    original = Image.new("RGB", source, "white")
    original.paste("black", (0, 0, source[0] // 2, source[1] // 2))
    expected = ImageOps.fit(original, target, Image.Resampling.LANCZOS)
    assert frame_finish._fit(original, target).tobytes() == expected.tobytes()
    old = dict(received=list(source), output=list(target), adjusted=True)
    assert frame_finish.padded_format(old) == old
    mode = frame_finish.fit_mode(source, target)
    assert mode == "cover" and not frame_finish.padded_format(dict(old, fit=mode))
    assert not frame_finish.padded_format(dict(old, region=[0, 0, 500, 500]))


def test_full_composition_has_no_crop():
    original = Image.new("RGB", (90, 30), "green")
    original.paste("red", (0, 0, 4, 30))
    original.paste("blue", (86, 0, 90, 30))
    result = frame_finish._fit(original, (90, 60))
    assert result.size == (90, 60)
    assert result.getpixel((0, 30)) == (255, 0, 0)
    assert result.getpixel((89, 30)) == (0, 0, 255)
    assert result.getpixel((45, 0)) != (0, 0, 0)


def test_severity_and_regions(monkeypatch, tmp_path):
    issue = {"image": 1, "problem": "袖口", "suggestion": "修正", "severity": "minor", "region": [100, 50, 500, 650]}
    def audit():
        return node_workflow_vision.audit_images(None, [("首帧", tmp_path)], "核对", what="抽检")
    stub = {"verdict": "revise", "findings": [issue]}
    monkeypatch.setattr(node_workflow_vision, "inspect_images", lambda *args, **kw: stub)
    report = audit()
    assert report["findings"][0]["region"] == issue["region"]
    source = {"value": {"visualReview": report}}
    with pytest.raises(ValueError, match="轻微"):
        generation_quality.selected_finding(source, {"report": "visualReview", "index": "all"})
    assert generation_quality.selected_finding(source, {"report": "visualReview", "index": 0})
    issue.update(severity="major", region=[0, 0, 0, 0])
    assert "region" not in audit()["findings"][0]
    assert visual_comparison._score(audit()) > visual_comparison._score({**report, "findings": report["findings"] * 4})
    issue["severity"] = "uncertain"
    assert audit()["verdict"] == "unverified"
    stub["verdict"] = "reject"
    assert audit()["verdict"] == "reject"
    with pytest.raises(ValueError):
        generation_quality.selected_finding({"value": {"visualReview": audit()}}, {"report": "visualReview", "index": 0})


@pytest.mark.parametrize("free", (False, True))
def test_server_region_preserves_outside_and_checks_final_pixels(tmp_path, monkeypatch, free):
    out = tmp_path / "out"
    media = out / "_workflow_media"
    media.mkdir(parents=True)
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(out))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    backend = Backend(BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture",
                      body_template='{"images": {reference_images}}')
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: backend)
    requests, inspections = [], []

    def render(body, **kwargs):
        requests.append(body)
        path = tmp_path / f"img-{len(requests)}.png"
        Image.new("RGB", (512, 288), "red" if len(requests) == 1 else "blue").save(path)
        return path

    def inspect(client, paths, prompt, **kw):
        inspections.append(paths)
        rows = [{"image": 1, "category": "prop", "severity": "major", "problem": "位置偏移", "suggestion": "移回"}]
        return {"verdict": "revise", "findings": rows} if len(requests) == 1 else {"verdict": "pass", "findings": []}

    monkeypatch.setattr(node_workflow_vision, "inspect_images", inspect)
    monkeypatch.setattr(api, "_workflow_image", render)
    monkeypatch.setattr("little_crew.agent.llm.LlmClient", lambda *args, **kw: type("Fake", (), {"configured": True})())
    target = "shot.image:manual-frame"
    addition = {"id": "frame", "artifact": "shot.image", "position": {"x": 0, "y": 0}}
    addition.update({"freeCreation": True} if free else {"shotNumber": 1})
    plan = {"episodeId": "E01", "manual": True, "additions": [addition]}
    edit = {"vision": True, "visionModel": "vlm-judge-cloud", "sourceText": "罗盘", "width": 512, "height": 512}
    body = {"boardId": "board", "plan": plan, "confirmedHash": build_engine_plan(plan)["hash"],
            "target": target, "edits": {target: edit}, "confirmModelUse": True}
    url = "/v1/engine-workflow"

    def generate():
        status, ticket = api.route("POST", url, body)
        assert status == 202, ticket
        run = api.runs.get(ticket["runId"])
        until = monotonic() + 10
        while run.state in ("pending", "running", "queued"):
            assert monotonic() < until
            sleep(.01)
        assert run.state == "succeeded", run.as_dict()
        return run.result["nodes"][target]

    first = generate()
    original = inspections[0][0]
    assert original.name == first["value"]["image"].split("/")[-1]
    assert first["value"]["generationDetails"][0]["frameFormat"]["received"] == [512, 288]
    edit["prompt"] = "【本镜抽检返工】修正位置【返工要求结束】"
    body.update(repairFrom=first["mediaRevision"], confirmQualityRepair=True, force=True, reuseInputs=True,
                repairFinding={"report": "visualReview", "index": 0}, repairRegion=[250, 250, 750, 750], confirmRegion=True)
    for bad in ({"confirmRegion": False}, {"repairRegion": [250, 0, 100, 5]}, {"downstream": True}, {"boardId": "mismatch"}):
        assert api.route("POST", url, {**body, **bad})[0] == 400
    result = generate()
    assert len(requests) == 2 and requests[-1]["linkedReferenceImages"] == [original.name]
    assert inspections[-1][0].name == result["value"]["image"].split("/")[-1]
    assert result["repairCheck"]["status"] == "sample_pass"
    assert result["value"]["generationDetails"][0]["frameFormat"]["region"] == body["repairRegion"]
    assert len(result["value"]["generationDetails"][0]["frameFormat"]["outsideSha256"]) == 64
    with Image.open(original) as a, Image.open(inspections[-1][0]) as b:
        assert a.size == b.size == (512, 512)
        assert a.getpixel((256,256)) == (255,0,0) and b.getpixel((256,256)) == (0,0,255)
        for rect in [(0,0,512,128), (0,384,512,512), (0,0,128,512), (384,0,512,512)]:
            assert a.crop(rect).tobytes() == b.crop(rect).tobytes()
