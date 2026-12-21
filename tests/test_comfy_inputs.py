"""Text, single image and shot layout use the same approved local workflow."""
from hashlib import sha256
from io import BytesIO
import os
from pathlib import Path
import re

import pytest
from PIL import Image, PngImagePlugin

from little_crew.api.server import ApiServer
from little_crew.runtime import comfy_inputs as inputs, comfy_jobs as jobs, comfy_plugin as plugin
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.generation_preview import generation_preview
from test_comfy_plugin import KEY, local, service, board, replay, apply, start, settle
from test_comfy_workflows import register


@pytest.fixture
def captured(service, monkeypatch):
    original = jobs._request
    service.update(uploads=[], graphs=[])

    def request(base, path, body=None, **kwargs):
        if path == "/upload/image":
            assert kwargs["boundary"].encode() in body
            assert b'name="overwrite"\r\n\r\nfalse' in body
            name = re.search(rb'filename="([0-9a-f]{64}\.png)"', body)[1].decode()
            payload = body.split(b"Content-Type: image/png\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            assert sha256(payload).hexdigest() + ".png" == name
            service["uploads"].append(name)
            return dict(type="input", subfolder=service.get("folder", "LittleCrew"), name=name)
        if path == "/prompt":
            service["graphs"].append(body["prompt"])
        return original(base, path, body, **kwargs)

    monkeypatch.setattr(jobs, "_request", request)
    return service


def manual(**patch):
    plan = {"manual": True, "additions": [{"artifact": "shot.image", "freeCreation": True,
            "id": "sample", "position": {"x": 0, "y": 0}}]}
    return dict(plan=plan, confirmedHash=build_engine_plan(plan)["hash"], target=KEY, boardId="board01",
                edits={KEY: dict(imageService=plugin.CHOICE, sourceText="晨雾", comfyInput="image", **patch)})


def photo():
    root = Path(os.environ["LITTLE_CREW_OUT_ROOT"]) / "_workflow_media"
    root.mkdir(exist_ok=True, parents=True)
    target = root / ("a" * 32 + ".png")
    meta = PngImagePlugin.PngInfo()
    meta.add_text("prompt", "private")
    Image.new("RGB", (200, 100), "red").save(target, pnginfo=meta)
    return target


def test_pad_and_strip(local):
    path = photo()
    assert inputs.reference_size(path, 768, 1024) == (1024, 512)
    assert inputs.reference_size(path, 1024, 576) == (1024, 512)
    with Image.open(BytesIO(inputs.prepare(path, 128, 128))) as img:
        assert not img.info and img.size == (128, 128)
        assert img.getpixel((0, 0)) == (180, 180, 180)
        assert img.getpixel((0, 32)) == img.getpixel((127, 95)) == (255, 0, 0)
    with pytest.raises(ValueError):
        inputs.prepare(path, 136, 128)


@pytest.mark.parametrize("patch", [
    {"comfyStrength": True}, {"comfyStrength": 91}, {"comfyStrength": 4}, {"comfyStrength": 0.35},
    {"comfyInput": "layout"}, {"comfyInput": "text", "comfyStrength": 55},
    {"imageService": "cloud"}, {"comfyInput": "unknown"},
])
def test_invalid_inputs(patch):
    with pytest.raises(ValueError):
        inputs.options({**manual()["edits"][KEY], **patch}, professional=False)


def test_missing_vae_encode_rejected_before_upload(captured, monkeypatch):
    request = jobs._request
    monkeypatch.setattr(jobs, "_request", lambda base, path, *a, **kw:
                        {} if path == "/object_info/VAEEncode" else request(base, path, *a, **kw))
    api = ApiServer()
    run = settle(api, start(api, manual(referenceImage=photo().name)))
    assert run.state == "failed" and "VAEEncode" in str(run.error)
    assert not captured["uploads"] and not captured["graphs"]


def test_missing_reference_blocks_preview_and_run(captured):
    api = ApiServer()
    with pytest.raises(ValueError, match="一张"):
        generation_preview(manual())
    run = settle(api, start(api, manual()))
    assert run.state == "failed" and "一张" in str(run.error)
    assert not captured["uploads"] and not captured["graphs"]


def test_reference_and_cache(captured):
    body = manual(referenceImage=photo().name)
    preview = generation_preview(body)
    assert preview["parameters"]["comfyStrength"] == 55 and "width" not in preview["parameters"]
    api = ApiServer()
    for _ in range(2):
        run = settle(api, start(api, body))
        assert run.state == "succeeded", str(run.error)
    assert captured["sent"] == 1
    details, = run.result["nodes"][KEY]["value"]["generationDetails"]
    assert (details["parameters"]["width"], details["parameters"]["height"]) == (1024, 512)
    graph, = captured["graphs"]
    assert graph["4"] == {"class_type": "VAEEncode", "inputs": {"pixels": ["8", 0], "vae": ["1", 2]}}
    assert graph["8"]["inputs"]["image"] == "LittleCrew/" + captured["uploads"][0]
    assert graph["5"]["inputs"]["denoise"] == .45
    body["edits"][KEY]["comfyStrength"] = 60
    run = settle(api, start(api, body))
    assert run.state == "succeeded" and captured["sent"] == 2
    assert captured["graphs"][-1]["5"]["inputs"]["denoise"] == .4


def test_bad_upload_path_stops_before_charge(captured):
    captured["folder"] = "../elsewhere"
    api = ApiServer()
    run = settle(api, start(api, manual(referenceImage=photo().name)))
    assert run.state == "failed" and "底图路径" in str(run.error)
    assert not captured["graphs"]


def test_linked_image(captured):
    body = manual()
    plan = body["plan"]
    first = "shot.image:manual-a"
    plan["additions"].insert(0, dict(plan["additions"][0], id="a"))
    plan["links"] = [{"from": first, "to": KEY}]
    body["confirmedHash"] = build_engine_plan(plan)["hash"]
    body["edits"][first] = dict(imageService=plugin.CHOICE, sourceText="清晨")
    api = ApiServer()
    run = settle(api, start(api, body))
    assert run.state == "succeeded", str(run.error)
    assert len(captured["uploads"]) == 1 and captured["sent"] == 2
    assert [g["4"]["class_type"] for g in captured["graphs"]] == ["EmptyLatentImage", "VAEEncode"]
    body["edits"][KEY]["referenceImage"] = photo().name
    with pytest.raises(ValueError, match="一张"):
        generation_preview(body)
    run = settle(api, start(api, body))
    assert run.state == "failed" and "一张" in str(run.error)
    assert captured["sent"] == 2


def test_redraw_cycle_rejected_before_apply():
    plan = manual()["plan"]
    plan["additions"].append(dict(plan["additions"][0], id="b"))
    second = "shot.image:manual-b"
    plan["links"] = [{"from": KEY, "to": second}, {"from": second, "to": KEY}]
    with pytest.raises(ValueError, match="循环"):
        build_engine_plan(plan)


def test_storyboard_layout(captured):
    request = {"script": "[场1] 站台\n@林夏 拿着信等待。", "shotCount": 3, "pace": "fast",
               "products": ["shot.image", "character.sheet"]}
    key = "shot.image:shot-001"
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": key,
            "boardId": "triptych", "edits": {key: {"imageService": plugin.CHOICE, "comfyInput": "layout", "frameGuideMode": "text"}}}
    api = ApiServer()
    run = settle(api, start(api, body))
    assert run.state == "succeeded", str(run.error)
    details, = run.result["nodes"][key]["value"]["generationDetails"]
    assert details["frameGuide"]["mode"] == "guide"
    graph, = captured["graphs"]
    assert graph["5"]["inputs"]["denoise"] == .58
    assert graph["4"]["class_type"] == "VAEEncode"
    assert "示意图" not in graph["2"]["inputs"]["text"]


def test_krea_uses_decoder_vae(local):
    from little_crew.runtime import comfy_workflows
    plugin.configure(local)
    choice = register()
    with plugin.workflow() as original:
        graph, slots, _ = comfy_workflows.resolve(choice, original)
        inputs.bind(graph, slots, "LittleCrew/test.png", 42)
        assert graph["8"]["inputs"]["vae"] == ["3", 0]
        assert graph["9"]["inputs"]["denoise"] == .58
        assert graph["9"]["inputs"]["model"] == ["4", 0]
        assert all(n["class_type"] != "LoadImage" for n in comfy_workflows.resolve(choice, original)[0].values())


@pytest.mark.parametrize("current", [True, False])
def test_director_mentioned_frame_pins_only_current_image(local, board, monkeypatch, current):
    from types import SimpleNamespace
    from test_director_routing import FRAME, add_source

    plugin.configure(local)
    api, ctx = board
    monkeypatch.setattr(api.director, "_probe_service", lambda key: True)
    add_source(ctx, FRAME)
    name = photo().name
    record = {"status": "ready", "value": {"image": "/v1/workflow-media/" + name}}
    monkeypatch.setattr(api.director, "_node_records", lambda *a: [(FRAME, record, SimpleNamespace(run_id="p"), current)])
    args = {"creation": {"output": "image", "prompt": "黄昏", "sourceKind": "image"}}
    card = replay(board, monkeypatch, "用 ComfyUI 重绘 @原图", args, attachments=[
        {"kind": "node", "nodeId": FRAME, "mention": "原图"}])
    if not current:
        assert card["kind"] == "clarification" and not api.director._pending
        return
    plan, change = apply(board, card)
    new, = [n for n in plan["nodes"] if n["id"] != FRAME]
    edit = change["edits"][new["id"]]
    assert edit["comfyInput"] == "image" and edit["referenceImage"] == name
    assert change["edits"][FRAME] == ctx["edits"][FRAME]


def test_director_received_reference(local, board, monkeypatch):
    plugin.configure(local)
    monkeypatch.setattr(board[0].director, "_probe_service", lambda key: True)
    name = photo().name
    args = {"creation": {"output": "image", "prompt": "清晨", "sourceKind": "image"}}
    card = replay(board, monkeypatch, "用 ComfyUI 重绘这张图", args, attachments=[
        {"kind": "image", "name": "车站", "url": "/v1/workflow-media/" + name}])
    plan, change = apply(board, card)
    edit = change["edits"][plan["nodes"][0]["id"]]
    assert edit["comfyInput"] == "image" and edit["imageService"] == plugin.CHOICE
    assert edit["referenceImage"] == name and not edit.get("adoptReference")
