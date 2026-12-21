import base64
import json
import wave
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace

from PIL import Image, ImageDraw
import pytest

from little_crew.agent.llm import LLMError, LLMReply, LlmClient
from little_crew.api.server import ApiServer
from little_crew.models.spec import Backend, BackendKind, ModelRegistry, ModelSpec, TaskKind
from little_crew.runtime.engine_canvas import CATALOG, PRODUCTS, build_engine_plan, engine_workflow, reconcile_storyboard
from little_crew.runtime.node_workflow import ROLE_CONTRACTS, execute_node_workflow
from little_crew.runtime import node_workflow_roles
from little_crew.runtime.node_workflow_media import ffmpeg_run, save_reference_audio, save_frame
from little_crew.runtime.video import find_ffmpeg


@pytest.fixture
def sudocode_image_provider(tmp_path, monkeypatch):
    path = tmp_path / "user-providers.json"
    path.write_text(json.dumps({"version": 2, "providers": [{
        "id": "sudocode-image", "displayName": "SudoCode", "baseUrl": "https://api.sudocode.chat/v1",
        "protocol": "openai.images", "apiKeyEnv": "SUDOCODE_API_KEY", "responseB64Path": "data.0.b64_json",
        "license": {"id": "sudocode-image-api", "verified": True},
        "models": [{"id": "gpt-image-2.6-sunburst", "task": "image.t2i"}],
    }]}), encoding="utf-8")
    monkeypatch.setenv("LITTLE_CREW_PROVIDERS_FILE", str(path))
    monkeypatch.setenv("SUDOCODE_API_KEY", "fixture-credential")


def test_engine_catalog_and_six_shot_plan():
    assert len(CATALOG["engines"]) == 8
    assert len(PRODUCTS) == 25
    assert all(artifact in ROLE_CONTRACTS[spec["provider"]]["outputs"]
               for artifact, spec in PRODUCTS.items())
    request = {"script": "[场1] 站台\n@林夏 等车。\n[场2] 车厢\n@林夏 坐下。", "shotCount": 6, "episodeId": "E10"}
    plan = build_engine_plan(request)
    assert plan == build_engine_plan(request)
    video_edges = [(edge["from"], edge["to"]) for edge in plan["edges"] if edge["to"].startswith("shot.video:")]
    assert [(source.split(":")[1], target.split(":")[1]) for source, target in video_edges
            if source.startswith("shot.image:")] == [(f"shot-{i:03d}", f"shot-{i:03d}") for i in range(1, 7)]
    assert plan["sceneCount"] == 2
    assert plan["characters"] == ["林夏"]


def test_text_video_plan_has_no_implicit_first_frames_and_keeps_optional_stills():
    request = {"script": "[场1] 站台\n@林夏 走向车门。", "shotCount": 2, "videoInput": "text"}
    plan = build_engine_plan(request)
    assert all(node["artifact"] != "shot.image" for node in plan["nodes"])
    assert {edge["label"] for edge in plan["edges"] if edge["to"].startswith("shot.video:")} == {"shot.list"}
    request["products"] = ["shot.image", "shot.video", "continuity.report"]
    plan = build_engine_plan(request)
    assert sum(node["artifact"] == "shot.image" for node in plan["nodes"]) == 2
    assert not any(edge["label"] == "shot.image" and edge["to"].startswith("shot.video:") for edge in plan["edges"])
    with pytest.raises(ValueError, match="支持文生视频"):
        engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": "shot.video:shot-001"})


def test_storyboard_keeps_uploaded_script_and_repairs_model_prop_id_collisions(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    request = {"script": "[场1] 雨夜站台\n[道具] 怀表、车票\n@林夏 看了看怀表，攥紧车票。",
               "shotMode": "storyboard", "products": ["script.draft", "shot.list", "prop.image"]}
    plan = build_engine_plan(request)
    final_id, storyboard_id = "script.final:E01", "shot.list:E01"
    final = next(node for node in plan["nodes"] if node["id"] == final_id)
    assert final["source"] == request["script"]
    assert final["inputs"] == []
    authored = build_engine_plan({**request, "preserveScript": False})
    assert next(node for node in authored["nodes"] if node["id"] == final_id)["inputs"] == ["script.draft:E01"]
    assert authored["storyboardBasis"] != plan["storyboardBasis"]

    watch = {"propId": "object", "prop": "怀表"}
    ticket = {"propId": "object", "prop": "车票"}
    holding = {"character": "林夏", "hand": "right"}
    shot = {"sceneId": "SC-E01-001", "shotSize": "medium", "cameraMovement": "static",
            "action": "stand", "durationSec": 4, "characters": ["林夏"]}
    shots = [
        {**shot, "description": "林夏低头看怀表。", "direction": {"propRefs": [watch],
          "endHoldings": [{**holding, **watch}, {**holding, **ticket, "hand": "left"}]}},
        {**shot, "description": "林夏攥紧车票。", "direction": {"propRefs": [ticket],
          "startHoldings": [{**holding, **watch}, {**holding, **ticket, "hand": "left"}]}},
    ]
    calls = []

    def reply(http_request, **_):
        calls.append(json.loads(http_request.data))
        return BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps({"shots": shots})},
                                                "finish_reason": "stop"}]}).encode())

    monkeypatch.setattr("little_crew.agent.llm._net.urlopen", reply)
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "confirmModelUse": True,
                                    "target": storyboard_id, "edits": {storyboard_id: {"model": "deepseek-flash"}}})
    nodes = execute_node_workflow(workflow, media_root=tmp_path, max_workers=3)["nodes"]
    assert set(nodes) == {final_id, storyboard_id}
    assert len(calls) == 1 and "@林夏 看了看怀表" in calls[0]["messages"][-1]["content"]
    result = nodes[storyboard_id]
    assert result["status"] == "ready", result
    first, second = [row["direction"] for row in result["value"]["shots"]]
    assert len(first["endHoldings"]) == len(second["startHoldings"]) == 2
    assert first["endHoldings"] == second["startHoldings"]
    assert first["propRefs"][0]["propId"] != second["propRefs"][0]["propId"]
    expanded = reconcile_storyboard(request, plan, result)["plan"]
    assert {node["prop"]["prop"] for node in expanded["nodes"] if "prop" in node} == {"怀表", "车票"}


@pytest.mark.parametrize("cloud", [False, True])
def test_engine_run_reports_independent_nodes_and_limits_parallel_images(tmp_path, monkeypatch, cloud):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    picture = tmp_path / "fixture.png"
    Image.new("RGB", (32, 32), "teal").save(picture)
    endpoint = "https://image.example.test" if cloud else "http://127.0.0.1:8100"
    backend = Backend(BackendKind.HTTP, endpoint=endpoint, request_model="fixture")
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: backend)
    monkeypatch.setattr("little_crew.runtime.canvas_models.registered_image_backend", lambda *_: backend)
    monkeypatch.setattr("little_crew.runtime.engine_canvas.registered_image_backend", lambda *_: backend)
    release, text_started, images_started = Event(), Event(), Event()
    image_limit = 2 if cloud else 1
    originals = node_workflow_roles.ROLE_RUNNERS
    character = originals["character_designer"]
    calls = []

    def design(run):
        text_started.set()
        assert release.wait(5)
        return character(run)

    def render(body, *, backend):
        calls.append(body["prompt"])
        if len(calls) >= image_limit:
            images_started.set()
        assert release.wait(5)
        return picture

    monkeypatch.setitem(originals, "character_designer", design)
    monkeypatch.setattr(api, "_workflow_image", render)
    request = {"manual": True, "additions": [
        {"artifact": artifact, "id": node, "position": {"x": 0, "y": 0}}
        for artifact, node in (("character.sheet", "cast"), *(("scene.image", f"scene-{i}") for i in range(3)))
    ]}
    image_ids = [f"scene.image:manual-scene-{i}" for i in range(3)]
    edits = {node: {"sourceText": f"候车区 {i}", "inputMode": "manual",
                    **({"imageService": "registry-image:fixture"} if cloud else {})}
             for i, node in enumerate(image_ids)}
    edits["character.sheet:manual-cast"] = {"sourceText": "@林夏 在站台。", "inputMode": "manual"}
    status, response = api.route("POST", "/v1/engine-workflow", {
        "plan": request, "confirmedHash": build_engine_plan(request)["hash"], "edits": edits, "confirmModelUse": cloud,
    })
    assert status == 202, response
    run = api.runs.get(response["runId"])
    try:
        assert text_started.wait(3) and images_started.wait(3), run.as_dict()
        assert set(run.as_dict()["activeNodeIds"]) == {"character.sheet:manual-cast", *image_ids[:image_limit]}
        assert len(calls) == image_limit
    finally:
        release.set()
    deadline = monotonic() + 5
    while run.state in {"pending", "running"} and monotonic() < deadline:
        sleep(.01)
    assert run.state == "succeeded" and run.as_dict()["activeNodeIds"] == []
    assert all(node["status"] == "ready" for node in run.result["nodes"].values()), run.result
    assert len(calls) == 3


def test_paused_canvas_publishes_inflight_outputs_before_resuming(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    picture = tmp_path / "fixture.png"
    Image.new("RGB", (32, 32), "teal").save(picture)
    backend = Backend(BackendKind.HTTP, endpoint="https://image.example.test", request_model="fixture")
    monkeypatch.setattr("little_crew.runtime.canvas_models.registered_image_backend", lambda *_: backend)
    monkeypatch.setattr("little_crew.runtime.engine_canvas.registered_image_backend", lambda *_: backend)
    started = [Event() for _ in range(3)]
    release = [Event() for _ in range(3)]

    def render(body, *, backend):
        index = next(i for i in range(3) if f"候车区 {i}" in body["prompt"])
        started[index].set()
        assert release[index].wait(8)
        return picture

    monkeypatch.setattr(api, "_workflow_image", render)
    request = {"manual": True, "additions": [
        {"artifact": "scene.image", "id": f"scene-{i}", "position": {"x": 0, "y": 0}}
        for i in range(3)
    ]}
    node_ids = [f"scene.image:manual-scene-{i}" for i in range(3)]
    status, response = api.route("POST", "/v1/engine-workflow", {
        "plan": request, "confirmedHash": build_engine_plan(request)["hash"], "confirmModelUse": True,
        "edits": {node: {"sourceText": f"候车区 {i}", "inputMode": "manual", "imageService": "registry-image:fixture"}
                  for i, node in enumerate(node_ids)},
    })
    assert status == 202, response
    path = f"/v1/runs/{response['runId']}"

    def wait_for_state(accept):
        deadline = monotonic() + 3
        while True:
            snapshot = api.route("GET", path, {})[1]
            if accept(snapshot):
                return snapshot
            assert monotonic() < deadline, snapshot
            sleep(.01)

    try:
        assert started[0].wait(3) and started[1].wait(3)
        assert api.route("POST", f"/v1/engine-workflow/{response['runId']}/pause", {})[0] == 200
        snapshot = api.route("GET", path, {})[1]
        assert snapshot["pauseRequested"] and not snapshot["paused"]
        release[0].set()
        snapshot = wait_for_state(lambda result: node_ids[0] in (result["result"] or {}).get("nodes", {}))
        assert not snapshot["paused"]
        release[1].set()
        snapshot = wait_for_state(lambda result: result["paused"])
        assert set(snapshot["result"]["nodes"]) == set(node_ids[:2])
        assert snapshot["activeNodeIds"] == [] and not started[2].is_set()
        assert api.route("POST", f"/v1/engine-workflow/{response['runId']}/resume", {})[0] == 200
        assert started[2].wait(3)
        assert not api.route("GET", path, {})[1]["paused"]
        release[2].set()
        snapshot = wait_for_state(lambda result: result["state"] == "succeeded")
        assert all(node["status"] == "ready" for node in snapshot["result"]["nodes"].values())
    finally:
        api.route("POST", path + "/cancel", {})
        for done in release:
            done.set()


@pytest.mark.parametrize(("first_content", "stop_reason", "second", "error"), [
    ("valid", "stop", None, None),
    ("", "stop", "valid", None),
    (None, None, "valid", None),
    ('{"shots":[{"sceneId":"S01"', "stop", "valid", None),
    (None, "length", "valid", None),
    (None, "content_filter", None, "content-blocked"),
    ("", "stop", "", "已自动重试 1 次"),
    ("", "stop", "invalid", "缺少必填字段"),
    (None, "length", "truncated", "达到输出上限"),
])
def test_canvas_storyboard_recovers_from_incomplete_model_replies(
    tmp_path, monkeypatch, first_content, stop_reason, second, error,
):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    shot = {"sceneId": "SC-E01-001", "shotSize": "medium", "cameraMovement": "static",
            "action": "stand", "durationSec": 4, "characters": ["林夏"], "description": "林夏在站台等车。"}
    valid = json.dumps({"shots": [shot, {**shot, "shotSize": "close", "description": "车灯照亮林夏。"}]})
    invalid = json.dumps({"shots": [{"sceneId": "S01"}]})
    completed = {"valid": valid, "invalid": invalid, "truncated": '{"shots": ['}
    responses = [(completed.get(first_content, first_content), stop_reason)]
    if second is not None:
        responses.append((completed.get(second, second), "length" if second == "truncated" else "stop"))
    calls = []

    def reply(request, **_):
        calls.append(json.loads(request.data))
        content, reason = responses[len(calls) - 1]
        return BytesIO(json.dumps({"model": "deepseek-flash", "choices": [{
            "message": {"content": content}, "finish_reason": reason,
        }]}).encode())

    monkeypatch.setattr("little_crew.agent.llm._net.urlopen", reply)
    request = {"manual": True, "additions": [
        {"artifact": "shot.list", "id": "board", "position": {"x": 0, "y": 0}},
    ]}
    target = "shot.list:manual-board"
    _, workflow = engine_workflow({
        "plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": target,
        "confirmModelUse": True,
        "edits": {target: {"sourceText": "[场1] 站台\n@林夏 等车，车灯亮起。",
                           "model": "deepseek-flash", "reasoningEffort": "max", "maxTokens": 4096}},
    })
    result = execute_node_workflow(workflow, media_root=tmp_path)["nodes"][target]
    assert len(calls) == len(responses)
    assert calls[0]["thinking"] == {"type": "enabled"}
    assert "sceneId 必须逐字使用本次剧本标注的场次 ID" in calls[0]["messages"][0]["content"]
    assert "SC-E01-001" in calls[0]["messages"][-1]["content"]
    if second is not None:
        assert calls[1]["model"] == calls[0]["model"]
        assert calls[1]["max_tokens"] == calls[0]["max_tokens"] == 4096
        assert calls[1]["thinking"] == {"type": "disabled"} and "reasoning_effort" not in calls[1]
        assert calls[1]["messages"][-1]["content"] == calls[0]["messages"][-1]["content"]
        assert "从头直接输出一个完整 JSON 对象" in calls[1]["messages"][0]["content"]
    assert workflow["nodes"][0]["params"]["reasoningEffort"] == "max"
    if error:
        assert result["status"] == "failed" and error in result["error"]
    else:
        assert result["status"] == "ready", result
        assert len(result["value"]["shots"]) == 2


def test_single_node_consumes_cached_upstream_through_links(tmp_path):
    request = {"script": "[场1] 站台\n@林夏 等车。", "products": ["scene.library", "scene.image"], "shotCount": 2}
    plan = build_engine_plan(request)
    target = "scene.image:scene-1"
    common = {"plan": request, "confirmedHash": plan["hash"]}
    picture = tmp_path / "source.png"
    Image.new("RGB", (640, 360), "teal").save(picture)
    runtime = {"media_root": tmp_path, "cache_dir": tmp_path / "cache", "render_image": lambda _: picture}

    def run(**options):
        _, workflow = engine_workflow({**common, **options})
        started = []
        outputs = execute_node_workflow(workflow, before_node=started.append, **runtime)["nodes"]
        return outputs, started

    cold, started = run(target=target, reuseInputs=True)
    assert cold[target]["status"] == "blocked" and started == []
    upstream, started = run(target="scene.library:E01")
    assert upstream["scene.library:E01"]["status"] == "ready" and target not in started
    linked, started = run(target=target, force=True, reuseInputs=True)
    assert linked[target]["status"] == "ready" and started == [target]
    assert linked["scene.library:E01"]["cacheHit"]

    independent, started = run(target=target, force=True, reuseInputs=True, edits={
        target: {"inputMode": "manual", "sourceText": "红砖仓库，下午逆光"},
    })
    assert independent[target]["status"] == "ready" and started == [target]
    assert set(independent) == {target}


@pytest.mark.requires_ffmpeg
@pytest.mark.parametrize(("artifact", "brief"), [
    ("script.final", "@林夏 等车。"),
    ("script.planning", "@林夏 等车。她终于决定上车。"),
    ("episode.plan", "@林夏 等车。"),
    ("art.bible", "雨夜，冷蓝色站台"),
    ("scene.library", "雨夜的砖墙站台"),
    ("scene.image", "雨夜的砖墙站台"),
    ("character.sheet", "短发检票员，身穿蓝色制服"),
    ("shot.list", "@林夏 等车。她听见广播。"),
    ("lighting.plan", "雨夜车厢，蓝色环境光"),
    ("post.plan", "@林夏 等车。"),
    ("production.schedule", "站台全景"),
    ("shot.music", "紧张的低音"),
    ("shot.image", "站台下雨"),
    ("cover.image", "雨夜列车最后一次停靠"),
    ("shot.video", "站台远景，缓慢推进"),
    ("previs.layouts", "全景，@林夏 等车，相机缓慢推进"),
])
def test_generation_engines_accept_standalone_text(blender_extension, artifact, brief, tmp_path):
    if artifact in {"shot.video", "shot.music"} and not find_ffmpeg():
        pytest.skip("FFmpeg needed for audio/video processing")
    picture = Path(__file__).resolve().parents[1] / "assets" / "demo" / "shot-01.jpg"
    target = f"{artifact}:manual-node"
    request = {"manual": True, "additions": [
        {"artifact": artifact, "id": "node", "position": {"x": 0, "y": 0}, "shotNumber": 4},
    ]}
    plan = build_engine_plan(request)
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": target,
                                   "edits": {target: {"inputMode": "manual", "sourceText": brief}}})
    calls = []

    def render_image(options):
        calls.append(options["prompt"])
        return picture

    result = execute_node_workflow(workflow, media_root=tmp_path, render_image=render_image)["nodes"][target]
    assert result["status"] == "ready", result
    if artifact in {"shot.image", "shot.video"}:
        assert result["value"]["shotNumber"] == 4 and brief in calls[-1]
    if artifact == "previs.layouts":
        assert result["value"][0]["subjects"][0]["who"] == "林夏"
        assert result["value"][0]["shot"]["camera_movement"] == "dolly_in"


def test_standalone_reference_material_is_used(blender_extension, tmp_path):
    image = BytesIO()
    Image.new("RGB", (64, 64), "purple").save(image, "PNG")
    image_id = save_frame(tmp_path, base64.b64encode(image.getvalue()).decode())
    wav = BytesIO()
    with wave.open(wav, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
        audio.writeframes(b"\x00\x00" * 8000)
    audio_id = save_reference_audio(tmp_path, base64.b64encode(wav.getvalue()).decode())
    settings = {"character.anchor_set": {"referenceImage": image_id}, "previs.layouts": {"referenceImage": image_id},
                "shot.voice": {"referenceAudio": audio_id}, "shot.music": {"referenceAudio": audio_id}}
    for artifact, edit in settings.items():
        request = {"manual": True, "additions": [{"artifact": artifact, "id": "node", "position": {"x": 0, "y": 0}}]}
        plan = build_engine_plan(request)
        target = f"{artifact}:manual-node"
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": target,
                                       "edits": {target: {**edit, "inputMode": "manual"}}})
        calls = []

        def render_image(options):
            calls.append(options)
            return tmp_path / image_id

        result = execute_node_workflow(workflow, media_root=tmp_path, render_image=render_image)["nodes"][target]
        assert result["status"] == "ready", result
        if artifact == "previs.layouts":
            assert result["value"][0]["referenceImage"].endswith(image_id)
        elif artifact == "character.anchor_set":
            assert calls[0]["referenceImage"] == image_id
        else:
            assert result["value"]["audio"].endswith(audio_id) and result["value"]["seconds"] == 1


def test_prop_reference_runs_independently_and_feeds_an_explicit_shot(tmp_path):
    from little_crew.runtime import series_assets

    position = {"x": 0, "y": 0}
    prop_id, shot_id = "prop.image:manual-prop", "shot.image:manual-shot"
    request = {"manual": True, "additions": [
        {"artifact": "prop.image", "id": "prop", "position": position},
        {"artifact": "shot.image", "id": "shot", "position": position, "shotNumber": 1},
    ]}
    assert not build_engine_plan(request)["edges"]
    request["links"] = [{"from": prop_id, "to": shot_id}]
    plan = build_engine_plan(request)
    assert {"from": prop_id, "to": shot_id, "label": "prop.image", "optional": True} in plan["edges"]
    assert PRODUCTS["prop.image"]["webReferenceSearch"] is True
    _, crew = ApiServer().route("GET", "/v1/crew", {})
    role = next(role for role in crew["roles"] if role["id"] == "prop_designer")
    assert role["produces"] == ("prop.image",) and role["department"] == "美术组"

    media_root = tmp_path / "media"
    media_root.mkdir()
    prop_model_output = tmp_path / "phone.png"
    Image.new("RGB", (64, 64), "black").save(prop_model_output)
    calls = []

    def render(options):
        calls.append(options)
        return prop_model_output

    brief = "民国时期的黑色电木转盘电话，转盘有轻微磨损"
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": shot_id,
                                  "edits": {prop_id: {"sourceText": brief},
                                            shot_id: {"sourceText": "近景，黑色转盘电话放在木桌上"}}})
    result = execute_node_workflow(workflow, media_root=media_root, render_image=render, cache_dir=tmp_path / "cache")["nodes"]
    prop = result[prop_id]
    assert prop["status"] == result[shot_id]["status"] == "ready", result
    assert prop["evidence"]["provider"] == "prop_designer"
    assert prop["value"]["prop"]["description"] == brief and calls[0]["prompt"].endswith(brief)
    assert calls[0]["width"] == 1536 and calls[0]["height"] == 1024
    assert all(text in calls[0]["prompt"] for text in ("左栏约 38%", "至少两张为正交视图", "四格 2×2", "18% 中性灰", "规格数字只出现一次"))
    assert calls[1]["linkedReferenceImages"] == [prop["value"]["image"].rsplit("/", 1)[-1]]
    assert calls[1]["requireReferenceImages"]
    series_assets.archive(tmp_path / "series", media_root, "E01", [{**prop, "title": "道具参考图"}])
    [asset] = series_assets.list_assets(tmp_path / "series", media_root)["assets"]
    assert asset["type"] == "prop.image" and asset["kind"] == "image"


def test_showrunner_binds_only_matching_shots_to_the_same_prop_ir(film_extension, tmp_path, monkeypatch):
    from little_crew.ir.image_request import validate_prop_bindings

    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    image = tmp_path / "render-fixture.png"
    Image.new("RGB", (80, 60), "peru").save(image)
    requests = []
    backend = Backend(BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture",
                      body_template='{"prompt":"{prompt}","size":"{size}","images":{reference_images}}')
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: backend)

    def render(options, *, backend):
        compiled = api.handlers.shot(options, backend=backend, render=False)
        requests.append((options, compiled["body"]))
        return image

    monkeypatch.setattr(api, "_workflow_image", render)
    products = ["scene.library", "prop.image", "shot.image"]
    if find_ffmpeg():
        products.append("episode.master")
    request = {"shotMode": "storyboard", "episodeId": "E98", "products": products,
               "script": "[场1] 小屋\n[道具] 转盘电话\n@林夏 拿起转盘电话。她走到窗边。"
                         "[场2] 书房\n[道具] 怀表、转盘电话\n怀表摆在桌上。转盘电话响起。"}

    def run(plan_request, plan):
        code, response = api.route("POST", "/v1/engine-workflow", {"plan": plan_request, "confirmedHash": plan["hash"]})
        assert code == 202, response
        active = api.runs.get(response["runId"])
        deadline = monotonic() + 8
        while active.state in ("pending", "running"):
            assert monotonic() < deadline
            sleep(.02)
        assert active.state == "succeeded", active.error
        return active.result

    initial = build_engine_plan(request)
    assert initial["awaitingStoryboard"] and all(node["artifact"] != "prop.image" for node in initial["nodes"])
    assert not requests
    first = run(request, initial)
    assert not requests
    revised = first["replan"]
    expanded = revised["plan"]
    props = {node["prop"]["prop"]: node for node in expanded["nodes"] if node["artifact"] == "prop.image"}
    frames = [node for node in expanded["nodes"] if node["artifact"] == "shot.image"]
    assert set(props) == {"转盘电话", "怀表"} and len(frames) == 4
    edges = expanded["edges"]
    assert {edge["to"] for edge in edges if edge["from"] == props["转盘电话"]["id"]} == {frames[0]["id"], frames[3]["id"]}
    assert {edge["to"] for edge in edges if edge["from"] == props["怀表"]["id"]} == {frames[2]["id"]}
    for node in props.values():
        assert {edge["label"] for edge in edges if edge["to"] == node["id"]} == {"script.final", "scene.library", "shot.list"}

    result = run(revised["request"], expanded)
    assert not result.get("replan") and all(node["status"] == "ready" for node in result["nodes"].values()), result
    prop_ids = {node["prop"]["propId"] for node in props.values()}
    bound = [(options, body) for options, body in requests if (options.get("ir") or {}).get("bindings")]
    assert len(bound) == 5
    assert {key for options, _ in bound for key in options["ir"]["bindings"]} == prop_ids
    assert all("图片 1 是「" in body["prompt"] and len(body["images"]) == 1
               for options, body in bound if options.get("linkedReferenceImages"))
    with pytest.raises(ValueError, match="绑定参考图"):
        options, _ = next((options, body) for options, body in bound if options.get("linkedReferenceImages"))
        validate_prop_bindings(options["ir"], [])
    for name, node in props.items():
        value = result["nodes"][node["id"]]["value"]
        assert value["prop"]["name"] == name and value["irHash"].startswith("sha256:")
    assert result["nodes"][frames[1]["id"]]["value"].get("irHash") is None
    if "episode.master" in products:
        clips = [result["nodes"][node["id"]]["value"] for node in expanded["nodes"] if node["artifact"] == "shot.video"]
        assert [clip["shotId"] for clip in clips] == [node["shotIdentity"]["id"] for node in frames]
        assert "这些道具" not in clips[1]["videoPrompt"]
        assert all("这些道具" in clips[index]["videoPrompt"] for index in (0, 2, 3))
        assert result["nodes"]["episode.master:E98"]["value"]["video"].endswith(".mp4")


def test_prop_edit_dispatches_references_and_size_from_ir(tmp_path, monkeypatch, sudocode_image_provider):
    from little_crew.runtime.sudorelay_edits import DEFAULT_EDIT_MODEL

    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    media = tmp_path / "_workflow_media"
    media.mkdir()
    reference = "a" * 32 + ".png"
    Image.new("RGB", (80, 60), "peru").save(media / reference)
    calls = []

    def send(request, *, timeout):
        calls.append(request)
        payload = {"data": [{"b64_json": base64.b64encode((media / reference).read_bytes()).decode()}]}
        return BytesIO(json.dumps(payload).encode())

    monkeypatch.setattr("little_crew.net.urlopen", send)
    request = {"manual": True, "additions": [{"artifact": "prop.image", "id": "prop", "position": {"x": 0, "y": 0}}]}
    target = "prop.image:manual-prop"
    status, response = api.route("POST", "/v1/engine-workflow", {"plan": request,
        "confirmedHash": build_engine_plan(request)["hash"], "confirmModelUse": True,
        "edits": {target: {"sourceText": "沿用转盘形制", "imageService": f"registry-image:{DEFAULT_EDIT_MODEL}",
                            "referenceImages": [reference], "width": 1024, "height": 1024, "negativePrompt": "文字"}}})
    assert status == 202, response
    active = api.runs.get(response["runId"])
    deadline = monotonic() + 8
    while active.state in ("pending", "running"):
        assert monotonic() < deadline
        sleep(.02)
    assert active.result["nodes"][target]["status"] == "ready", active.result
    [call] = calls
    assert call.full_url == "https://api.sudocode.chat/v1/images/edits"
    assert call.get_header("Authorization") == "Bearer fixture-credential"
    assert (media / reference).read_bytes() in call.data
    assert f'name="model"\r\n\r\n{DEFAULT_EDIT_MODEL}'.encode() in call.data
    assert b'name="size"\r\n\r\n1024x1024' in call.data
    assert "沿用转盘形制\n避免：文字".encode() in call.data


def test_character_anchor_lets_user_direct_ordered_references(tmp_path):
    from little_crew.agent.shot_direction import CHARACTER_REFERENCE_TEMPLATE

    refs = []
    for color in ("red", "blue"):
        buf = BytesIO()
        Image.new("RGB", (32, 32), color).save(buf, "PNG")
        refs.append(save_frame(tmp_path, base64.b64encode(buf.getvalue()).decode()))

    request = {"manual": True, "additions": [
        {"artifact": "character.anchor_set", "id": "anchor", "position": {"x": 0, "y": 0}},
    ]}
    target = "character.anchor_set:manual-anchor"
    plan = build_engine_plan(request)
    calls = []

    def render(options):
        calls.append(options)
        return tmp_path / refs[0]

    def run(instructions, references=refs):
        _, workflow = engine_workflow({
            "plan": request, "confirmedHash": plan["hash"], "target": target,
            "edits": {target: {"sourceText": instructions, **({"referenceImages": references} if references else {})}},
        })
        result = execute_node_workflow(workflow, media_root=tmp_path, render_image=render)["nodes"][target]
        assert result["status"] == "ready", result
        assert calls[-1]["prompt"].startswith(f"角色参考图固定交付要求：\n{CHARACTER_REFERENCE_TEMPLATE}\n")
        assert calls[-1]["prompt"].count(CHARACTER_REFERENCE_TEMPLATE) == 1
        assert (calls[-1]["width"], calls[-1]["height"]) == (1536, 1024)
        return result["value"]["sheet"]

    run("28岁，黑色短发和灰色长风衣", references=[])
    assert calls[-1]["prompt"].endswith("28岁，黑色短发和灰色长风衣")
    assert "【模板 B · 纯文生图】" in calls[-1]["prompt"]
    assert "referenceImages" not in calls[-1]

    generic_sheet = run("")
    assert generic_sheet["promptFragment"] in calls[-1]["prompt"]

    for instructions, expected in [
        ("图一是人物建模，脸型、眼距、鼻唇体积沿用参考图\n图二是衣服沿用参考图", None),
        ("服装用 @图片1；脸型、五官参考 @图片2", "服装用 图片 1；脸型、五官参考 图片 2"),
        ("两张图都只参考光线，人物造型按我下面写的来：银发、灰色西装", None),
    ]:
        sheet = run(instructions)
        assert calls[-1]["referenceImages"] == refs and calls[-1]["requireReferenceImages"]
        assert "【模板 A · 有参考图】" in calls[-1]["prompt"]
        assert "参考图按上传顺序编号" in calls[-1]["prompt"]
        assert calls[-1]["prompt"].rstrip().endswith(expected or instructions)
        assert generic_sheet["promptFragment"] not in calls[-1]["prompt"]
        assert not sheet["appearance"] and "沿用本角色定妆图" in sheet["promptFragment"]
        if "眼距" in instructions:
            face, clothing = [part for part in calls[-1]["prompt"].splitlines() if "取材范围" in part]
            assert "图 1" in face and "眼间距与眼宽" in face and "鼻部体积" in face and "上下唇体积" in face
            assert "图 2" in clothing and "服装范围" in clothing


@pytest.mark.parametrize("old_grid", [None, "nine"])
def test_scene_reference_saves_fixed_board_and_separate_front_view(tmp_path, old_grid):
    from little_crew.agent.shot_direction import SCENE_REFERENCE_TEMPLATE

    fixture = tmp_path / "grid.png"
    image = Image.new("RGB", (320, 180), "blue")
    image.paste("red", (0, 0, 106, 180))
    image.paste("yellow", (109, 0, 214, 85))
    image.save(fixture)
    request = {"script": "[场1] 站台\n站台入口有一张木椅。", "products": ["scene.image"]}
    plan = build_engine_plan(request)
    target = "scene.image:scene-1"
    brief = "入口木椅使用胡桃木，夜间灯光。"
    edits = {target: {"sourceText": brief, **({"viewGrid": old_grid} if old_grid else {})}}
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": target, "edits": edits})
    calls = []

    def render(options):
        calls.append(options)
        return fixture

    result = execute_node_workflow(workflow, render_image=render, media_root=tmp_path)["nodes"][target]["value"]
    prompt = calls[0]["prompt"]
    assert prompt.startswith(f"场景参考图固定交付要求：\n{SCENE_REFERENCE_TEMPLATE}\n") and prompt.endswith(brief)
    assert result["viewGrid"] == 2 and result["image"] != result["primaryImage"]
    with Image.open(tmp_path / result["image"].rsplit("/", 1)[1]) as board:
        assert board.size == (2048, 1152)
    with Image.open(tmp_path / result["primaryImage"].rsplit("/", 1)[1]) as primary:
        assert primary.size == (105, 85)
        assert primary.getpixel((0, 0)) == (255, 255, 0)


@pytest.mark.parametrize("use_upload", [False, True])
def test_scene_engine_shares_original_between_plan_and_camera_grid(tmp_path, monkeypatch, use_upload):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT", str(tmp_path / "series"))
    api = ApiServer()
    media = tmp_path / "outputs" / "_workflow_media"
    media.mkdir(parents=True)
    reference = "a" * 32 + ".png"
    original, top, cameras = (tmp_path / name for name in ("original.png", "top.png", "cameras.png"))
    Image.new("RGB", (320, 180), "red").save(original)
    Image.new("RGB", (320, 180), "green").save(top)
    Image.new("RGB", (320, 180), "blue").save(cameras)
    (media / reference).write_bytes(original.read_bytes())
    outputs = iter((top, cameras) if use_upload else (original, top, cameras))
    calls = []

    class Vision:
        configured = True

        def __init__(self, model):
            assert model == "deepseek-flash"

        def chat_image(self, prompt, image, *, what, additional_images, **_):
            if what == "场景参考图提示词增强":
                return '{"observations":[{"image":1,"details":"沙发在门口右侧"}],"optimizedPrompt":"保留门口右侧的沙发"}'
            assert what == "场景一致性验收" and len(additional_images) == 2
            assert "原图 A" in prompt and "俯视图 B" in prompt and "180°" in prompt
            return '{"verdict":"revise","findings":[{"image":3,"problem":"背面仍出现主墙","suggestion":"调整反向机位"}]}'

    def render(options, *, backend):
        calls.append(options)
        return next(outputs)

    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: Backend(
        BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture",
        body_template='{"images": {reference_images}}'))
    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    monkeypatch.setattr(api, "_workflow_image", render)
    request = {"manual": True, "additions": [
        {"artifact": "scene.image", "id": "scene", "position": {"x": 0, "y": 0}},
    ]}
    target = "scene.image:manual-scene"
    series = "12345678-1234-1234-1234-123456789abc"
    edit = {"sourceText": "木地板客厅，门口右侧有沙发。"}
    if use_upload:
        edit.update(referenceImages=[reference], vision=True, visionModel="deepseek-flash")
    status, started = api.route("POST", "/v1/engine-workflow", {"plan": request,
        "confirmedHash": build_engine_plan(request)["hash"], "target": target, "reuseInputs": True,
        "edits": {target: edit}, "seriesKey": series, "confirmModelUse": True})
    assert status == 202, started
    run = api.runs.get(started["runId"])
    deadline = monotonic() + 6
    while run.state in ("pending", "running"):
        assert monotonic() < deadline
        sleep(.02)
    result = run.result["nodes"][target]
    assert result["status"] == "ready", result
    value = result["value"]
    image_a = value["primaryImage"].rsplit("/", 1)[-1]
    image_b = value["topView"].rsplit("/", 1)[-1]
    assert calls[-2]["referenceImages"] == [image_a] and "90° 垂直正交俯视" in calls[-2]["prompt"]
    assert calls[-1]["referenceImages"] == [image_a, image_b] and "原主墙此时位于摄影机背后" in calls[-1]["prompt"]
    if use_upload:
        assert len(calls) == 2 and image_a == reference
        assert value["visualReview"]["verdict"] == "revise" and "保留门口右侧的沙发" in calls[-1]["prompt"]
        assert "保留门口右侧的沙发" in calls[-2]["prompt"]
    else:
        assert len(calls) == 3 and "referenceImages" not in calls[0] and "单幅场景原图" in calls[0]["prompt"]
    with Image.open(media / value["image"].rsplit("/", 1)[-1]) as board:
        assert board.size == (2048, 1152)
        assert board.getpixel((680, 500)) == (255, 255, 255)  # 24px divider.
        assert board.getpixel((1000, 240)) == (255, 0, 0)  # Front panel comes from A.
        assert board.getpixel((300, 500)) == (0, 128, 0)  # Plan panel comes from B.
        assert board.getpixel((1700, 240)) == (0, 0, 255)
    _, archived = api.route("GET", f"/v1/series-assets/{series}", {})
    assert {item["url"] for item in archived["assets"]} == {value["image"], value["primaryImage"], value["topView"]}


def test_character_engine_renders_full_ordered_references_in_one_pass(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    media = tmp_path / "outputs" / "_workflow_media"
    media.mkdir(parents=True)
    references = ["1" * 32 + ".png", "2" * 32 + ".png"]
    Image.new("RGB", (100, 100), "red").save(media / references[0])
    Image.new("RGB", (100, 100), "blue").save(media / references[1])
    generated = tmp_path / "generated.png"
    Image.new("RGB", (150, 100), "green").save(generated)
    vision_calls, renders = [], []

    class Vision:
        configured = True

        def __init__(self, model):
            assert model == "deepseek-flash"

        def chat_image(self, prompt, image, *, additional_images, what, **kwargs):
            vision_calls.append(what)
            assert len(additional_images) == 1
            return json.dumps({"observations": [{"image": 1, "details": "脸型偏窄"},
                                                 {"image": 2, "details": "长靴和长外套"}],
                               "optimizedPrompt": "沿用图一偏窄的脸型，搭配图二的长靴和长外套"})

    def render(options, *, backend):
        renders.append(options)
        return generated

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: Backend(
        BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture"))
    monkeypatch.setattr(api, "_workflow_image", render)
    request = {"manual": True, "additions": [
        {"artifact": "character.anchor_set", "id": "anchor", "position": {"x": 0, "y": 0}},
    ]}
    target = "character.anchor_set:manual-anchor"
    settings = {"sourceText": "图一参考眼距和脸型；图二参考衣服和鞋", "referenceImages": references,
                "vision": True, "visionModel": "deepseek-flash"}
    payload = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": target,
               "force": True, "reuseInputs": True, "confirmModelUse": True, "edits": {target: settings}}

    def start(body):
        return api.route("POST", "/v1/engine-workflow", body)

    def finish(started):
        status, info = started
        assert status == 202, info
        job = api.runs.get(info["runId"])
        deadline = monotonic() + 5
        while job.state in ("pending", "running"):
            assert monotonic() < deadline
            sleep(.02)
        assert job.state == "succeeded", job.as_dict()
        return job.result["nodes"][target]

    final = finish(start(payload))
    assert final["status"] == "ready" and final["value"]["image"]
    assert len(renders) == 1 and renders[0]["referenceImages"] == references
    prompt = renders[0]["prompt"]
    assert "左侧约占四成半" in prompt and "正面全身、严格侧面全身、背面全身" in prompt
    assert "四个视图为同一角色，脸型五官肤色发型服装结构与配饰完全一致。" in prompt
    assert "无文字、无水印、无标签、无边框、无信息栏。" in prompt and prompt.endswith(settings["sourceText"])
    assert "沿用图一偏窄的脸型，搭配图二的长靴和长外套" in prompt
    assert vision_calls == ["角色参考图提示词增强"]
    assert finish(start({**payload, "force": False}))["cacheHit"] is True


@pytest.mark.parametrize("model", ["mimo-v2.6-flash", "vlm-judge-cloud", "deepseek-flash"])
@pytest.mark.parametrize(("artifact", "product", "brief", "clues"), [
    ("character.anchor_set", "角色参考图", "图一参考五官，图二参考上衣", ("圆脸和较宽眼距", "斜纹外套的窄翻领")),
    ("scene.image", "场景参考图", "图一沿用站台布局，图二只参考灯光", ("立柱靠左，出口位于纵深处", "右上方暖色光源")),
    ("prop.image", "道具参考图", "图一沿用电话外壳，图二只参考黄铜部件", ("圆形转盘和斜面外壳", "黄铜指挡有磨痕")),
])
def test_reference_vision_adds_details_before_rendering(tmp_path, monkeypatch, model, artifact, product, brief, clues):
    refs = []
    for size, color in [((64, 40), "red"), ((32, 72), "blue")]:
        buffer = BytesIO()
        Image.new("RGB", size, color).save(buffer, "PNG")
        refs.append(save_frame(tmp_path, base64.b64encode(buffer.getvalue()).decode()))

    calls = []
    observations = [{"image": 2, "details": clues[1]}, {"image": 1, "details": clues[0]}]
    optimized = "按图号保留：" + "，".join(clues)
    creative = "按原文分配用途，套用统一的展示模板"
    read_error = False

    class Vision:
        configured = True

        def __init__(self, selected):
            assert selected in (model, "creative-model")

        def chat_image(self, prompt, first, *, mime, additional_images, what, **_):
            assert "optimizedPrompt" in prompt and what == f"{product}提示词增强"
            with Image.open(BytesIO(base64.b64decode(first))) as image:
                assert mime == "image/jpeg" and image.size == (64, 40)
            (second, second_mime), = additional_images
            with Image.open(BytesIO(base64.b64decode(second))) as image:
                assert second_mime == "image/jpeg" and image.size == (32, 72)
            calls.append("vision")
            if read_error:
                raise LLMError("bad-request", "fixture refuses images")
            return json.dumps({"observations": observations, "optimizedPrompt": optimized}, ensure_ascii=False)

        def chat(self, prompt, *, system):
            assert brief in prompt and "不要猜测" in system
            calls.append("text fallback")
            return SimpleNamespace(text=json.dumps({"variants": [creative, "第二条", "第三条"]}))

        def chat_json(self, prompt, *, system, what):
            assert brief in prompt and what == "创意提示词"
            calls.append("text only")
            return {"variants": [creative, "第二条", "第三条"]}

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    request = {"manual": True, "additions": [
        {"artifact": artifact, "id": "anchor", "position": {"x": 0, "y": 0}},
    ]}
    target = f"{artifact}:manual-anchor"
    edit = {"sourceText": brief, "prompt": "保留手绘风格", "referenceImages": refs,
            "vision": True, "visionModel": model}
    payload = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": target,
               "edits": {target: edit}}
    with pytest.raises(ValueError, match="确认"):
        engine_workflow(payload)

    def render(options):
        calls.append(options)
        return tmp_path / refs[0]

    def run(payload, *, allow_vision=True):
        _, workflow = engine_workflow(payload)
        return execute_node_workflow(workflow, media_root=tmp_path, render_image=render,
                                     allow_vision=allow_vision)["nodes"][target]

    confirmed = {**payload, "confirmModelUse": True}
    with_old_creative_model = {**confirmed, "edits": {target: {**edit, "promptModel": "old-creative-model"}}}
    _, vision_workflow = engine_workflow(with_old_creative_model)
    assert "promptModel" not in vision_workflow["nodes"][0]["params"]
    assert run(with_old_creative_model, allow_vision=False)["status"] == "failed"
    assert calls == []
    result = run(with_old_creative_model)
    assert result["status"] == "ready", result
    assert len(calls) == 2 and calls[0] == "vision"
    rendered = calls[1]
    details = f"图片 1：{clues[0]}\n图片 2：{clues[1]}"
    assert rendered["referenceImages"] == refs and rendered["requireReferenceImages"]
    assert rendered["prompt"].endswith(f"{optimized}\n{edit['sourceText']}\n{edit['prompt']}")
    assert result["value"]["referencePrompt"] == {
        "model": model, "mode": "vision", "details": details, "optimizedPrompt": optimized,
    }

    calls.clear()
    no_instructions = {**edit, "sourceText": "", "prompt": ""}
    assert run({**confirmed, "edits": {target: no_instructions}})["status"] == "ready"
    assert len(calls) == 2 and calls[0] == "vision"

    for rows, error, reason in [
        ([{"image": 3, "details": "无对应参考图"}], False, "VLM 返回的参考图编号无效"),
        ([], False, "VLM 未找到可用于优化的可见细节"),
        ([], True, "VLM 提示词增强失败（bad-request）"),
    ]:
        calls.clear()
        observations[:] = rows
        read_error = error
        result = run(with_old_creative_model)
        assert result["status"] == "ready", result
        assert calls[:2] == ["vision", "text fallback"] and len(calls) == 3
        assert calls[2]["referenceImages"] == refs and calls[2]["requireReferenceImages"]
        assert creative in calls[2]["prompt"] and brief in calls[2]["prompt"]
        assert result["value"]["referencePrompt"] == {
            "model": model, "mode": "text", "details": creative, "fallbackReason": reason,
        }

    calls.clear()
    adopted = {**edit, "referenceImages": refs[:1], "adoptReference": True}
    result = run({**payload, "edits": {target: adopted}})
    assert result["status"] == "ready" and "referencePrompt" not in result["value"]
    assert calls == []

    monkeypatch.setattr("little_crew.runtime.role_overrides.model_choices", lambda: [
        {"id": "creative-model", "configured": True},
    ])
    calls.clear()
    pure_text = {key: value for key, value in edit.items() if key != "referenceImages"}
    result = run({**confirmed, "edits": {target: pure_text}})
    assert result["status"] == "ready" and result["value"]["referencePrompt"]["fallbackReason"] == "没有参考图"
    assert len(calls) == 2 and calls[0] == "text fallback"
    assert creative in calls[1]["prompt"] and "referenceImages" not in calls[1]

    calls.clear()
    pure_text = {"sourceText": brief, "promptModel": "creative-model"}
    text_payload = {**confirmed, "edits": {target: pure_text}}
    _, text_workflow = engine_workflow(text_payload)
    assert text_workflow["nodes"][0]["params"]["promptModel"] == "creative-model"
    assert "visionModel" not in text_workflow["nodes"][0]
    assert run(text_payload)["status"] == "ready"
    assert len(calls) == 2 and calls[0] == "text only" and creative in calls[1]["prompt"]


def test_provider_model_type_reaches_workbench_after_save(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    monkeypatch.setenv("LITTLE_CREW_CUSTOM_PROVIDERS", "1")
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setattr("little_crew.api.provider_settings._fetch", lambda *_: {"data": [
        {"id": "test-captioner", "architecture": {"input_modalities": ["text", "image"], "output_modalities": ["text"]}},
        {"id": "test-writer", "input_modalities": ["text"], "output_modalities": ["text"]},
        {"id": "test-video", "input_modalities": ["image", "text"], "output_modalities": ["video"]},
        {"id": "test-video-both", "tasks": ["video.t2v", "video.i2v"], "output_modalities": ["video"]},
        {"id": "test-image", "input_modalities": ["text"], "output_modalities": ["image"]},
        {"id": "test-unknown"},
        {"id": "deepseek-flash"},
    ]})
    api = ApiServer()
    provider = {"id": "fixture", "baseUrl": "https://example.com/v1", "protocol": "openai.chat"}
    status, scanned = api.route("POST", "/v1/providers/models", provider)
    assert status == 200 and scanned["ok"]
    details = scanned["details"]
    assert details["test-captioner"] == {"task": "text.complete", "supportsVision": True}
    assert details["test-writer"] == {"task": "text.complete", "supportsVision": False}
    assert details["test-video"]["task"] == "video.i2v" and details["test-image"]["task"] == "image.t2i"
    assert details["test-video"]["videoModes"] == ["video.i2v"]
    assert details["test-video-both"]["videoModes"] == ["video.t2v", "video.i2v"]
    assert details["test-unknown"]["task"] == "" and details["deepseek-flash"]["supportsVision"]

    provider["models"] = [{"id": key, "task": details[key]["task"],
                           "capability": {"supports_reference_image": details[key]["supportsVision"]}}
                          for key in ("test-captioner", "test-writer")]
    provider["models"].append({"id": "test-video-both", "task": "video.t2v", "artifactKind": "video",
                               "path": "/video", "bodyTemplate": '{"model":"{model}","prompt":"{prompt}"}',
                               "responsePath": "data.0.url", "capability": {"video_modes": details["test-video-both"]["videoModes"]}})
    assert api.route("POST", "/v1/providers", {"provider": provider})[0] == 200
    monkeypatch.setenv("CUSTOM_FIXTURE_API_KEY", "fixture")
    _, saved_catalog = api.route("GET", "/v1/providers", {})
    saved_modes = {model["id"]: model["videoModes"] for model in saved_catalog["models"] if "videoModes" in model}
    assert saved_modes["test-video-both"] == saved_modes["wan22-5b-ti2v"] == ["video.t2v", "video.i2v"]
    _, catalog = api.route("GET", "/v1/crew", {})
    vision = {row["id"]: row for row in catalog["canvasVisionModels"]["referencePrompt"]}
    assert vision["test-captioner"]["configured"] and "test-writer" not in vision
    assert (vision["test-captioner"]["provider"], vision["test-captioner"]["menuTitle"]) == ("fixture", "test-captioner")
    assert vision["deepseek-flash"]["provider"] == "DeepSeek API"
    assert "（" not in vision["deepseek-flash"]["menuTitle"]
    assert {"deepseek-flash", "mimo-v2.6-flash", "vlm-judge-cloud"} <= vision.keys()
    assert "test-captioner" in {row["id"] for row in catalog["canvasVisionModels"]["verdict"]}
    assert catalog["canvasMediaModels"]["videoModel"][0]["videoModes"] == ["video.i2v"]
    assert {"test-captioner", "test-writer"} <= {model["id"] for model in catalog["textModels"]}

    request = {"manual": True, "additions": [
        {"artifact": "character.anchor_set", "id": "anchor", "position": {"x": 0, "y": 0}},
    ]}
    target = "character.anchor_set:manual-anchor"
    edit = {"vision": True, "visionModel": "test-captioner", "referenceImage": "a" * 32 + ".png",
            "sourceText": "沿用参考图的发型"}
    payload = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": target,
               "confirmModelUse": True, "edits": {target: edit}}
    _, workflow = engine_workflow(payload)
    assert workflow["nodes"][0]["visionModel"] == "test-captioner"
    edit["visionModel"] = "test-writer"
    with pytest.raises(ValueError, match="视觉模型"):
        engine_workflow(payload)


def test_standalone_voice_synthesizes_a_plain_narration(tmp_path, monkeypatch):
    lines = []

    def synth(text, path, **options):
        lines.append((text, options["instruction"]))
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x00\x00" * 800)
        return {"ok": True}

    monkeypatch.setattr("little_crew.runtime.voice_track.synth_with_pauses", synth)
    request = {"manual": True, "additions": [
        {"artifact": "shot.voice", "id": "voice", "position": {"x": 0, "y": 0}},
    ]}
    target = "shot.voice:manual-voice"
    _, workflow = engine_workflow({"plan": request, "confirmedHash": build_engine_plan(request)["hash"],
                                   "target": target, "edits": {target: {
                                       "sourceText": "末班车已经进站。", "instruction": "平静",
                                   }}})
    result = execute_node_workflow(workflow, media_root=tmp_path)["nodes"][target]
    assert result["status"] == "ready", result
    assert lines == [("末班车已经进站。", "平静")]


@pytest.mark.requires_ffmpeg
def test_uploaded_still_and_standalone_previs_handoff_to_video(blender_extension, tmp_path):
    if not find_ffmpeg():
        pytest.skip("FFmpeg needed for video processing")
    image = BytesIO()
    Image.new("RGB", (640, 360), "purple").save(image, "PNG")
    reference = save_frame(tmp_path, base64.b64encode(image.getvalue()).decode())
    request = {"manual": True, "additions": [
        {"artifact": artifact, "id": name, "position": {"x": index * 320, "y": 0}, "shotNumber": 4}
        for index, (artifact, name) in enumerate([("previs.layouts", "layout"), ("shot.image", "frame"), ("shot.video", "video")])
    ]}
    layout, still, video = "previs.layouts:manual-layout", "shot.image:manual-frame", "shot.video:manual-video"
    plan = build_engine_plan(request)
    common = {"plan": request, "confirmedHash": plan["hash"], "reuseInputs": True, "edits": {
        layout: {"inputMode": "manual", "sourceText": "@林夏 全景，相机推近"},
        still: {"inputMode": "manual", "referenceImage": reference, "adoptReference": True},
        video: {"seconds": 1},
    }}
    for target in (layout, still, video):
        _, workflow = engine_workflow({**common, "target": target})
        started = []
        results = execute_node_workflow(workflow, media_root=tmp_path, cache_dir=tmp_path / "cache",
                                        before_node=started.append)["nodes"]
        assert results[target]["status"] == "ready", results
        assert started == [target]
    assert results[still]["value"]["frameSource"] == "uploaded"
    assert results[video]["value"]["shotNumber"] == 4
    assert results[video]["value"]["previsReference"]["movement"] == "dolly_in"


def test_engine_routes_dialogue_and_both_review_stages():
    request = {"script": "[场1] 站台\n林夏：等车。", "shotCount": 2,
               "products": ["shot.voice", "review.precompose", "episode.master", "review.verdict"]}
    plan = build_engine_plan(request)
    links = [(edge["from"], edge["to"]) for edge in plan["edges"]]
    assert links.count(("script.final:E01", "shot.voice:E01")) == 1
    assert ("review.precompose:E01", "episode.master:E01") in links
    assert ("episode.master:E01", "review.verdict:E01") in links
    assert ("review.verdict:E01", "episode.master:E01") not in links


@pytest.mark.parametrize("override", [None, "mimo-v2.6-flash", "vlm-judge-cloud"])
def test_default_visual_reviewer_respects_node_overrides(override, monkeypatch):
    for key in ("DEEPSEEK_API_KEY", "MIMO_API_KEY", "DASHSCOPE_API_KEY"):
        monkeypatch.setenv(key, "offline-test")
    request = {"script": "[场1] 站台\n@林夏 等车。", "shotCount": 2, "products": ["shot.image", "shot.video"]}
    plan = build_engine_plan(request)
    targets = [n["id"] for n in plan["nodes"] if n["artifact"] in ("shot.image", "shot.video")]
    assert len(targets) == 4
    edit = {"vision": True, **({"visionModel": override} if override else {})}
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "confirmModelUse": True,
                                   "edits": {k: dict(edit) for k in targets}})
    assert {n["id"]: n.get("visionModel") for n in workflow["nodes"] if n["id"] in targets} == {
        key: override or "deepseek-flash" for key in targets}


@pytest.mark.requires_ffmpeg
def test_visual_review_requires_confirmation_and_reads_actual_media(film_extension, tmp_path, monkeypatch):
    if not find_ffmpeg():
        pytest.skip("FFmpeg needed to sample rendered clips")
    calls = []

    class Vision:
        configured = True

        def __init__(self, model):
            self.model = model

        def chat_image(self, prompt, image_b64, *, what, **kwargs):
            assert self.model == ("vlm-judge-cloud" if what == "内容合规初审" else "deepseek-flash")
            with Image.open(BytesIO(base64.b64decode(image_b64))) as image:
                assert image.size in {(640, 360), (768, 432), (854, 480), (64, 64)}
            calls.append(what)
            return '{"risk":"low","items":[]}' if what == "内容合规初审" else '{"verdict":"revise","findings":["示例观察"]}'

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    picture = tmp_path / "source.png"
    Image.new("RGB", (64, 64), "teal").save(picture)
    request = {"script": "[场1] 站台\n@林夏 等车。@林夏 登车。", "shotCount": 2, "pace": "fast",
               "products": ["review.precompose", "episode.master", "review.verdict", "compliance.report"]}
    plan = build_engine_plan(request)
    payload = {"plan": request, "confirmedHash": plan["hash"], "edits": {
        "review.verdict:E01": {"vision": False, "model": "old-text-model"},
        "compliance.report:E01": {"vision": True},
    }}
    with pytest.raises(ValueError, match="确认"):
        engine_workflow(payload)
    _, workflow = engine_workflow({**payload, "confirmModelUse": True})
    result = execute_node_workflow(workflow, media_root=tmp_path, render_image=lambda _: picture, allow_vision=True)["nodes"]
    assert all(node["status"] == "ready" for node in result.values()), result
    assert result["review.verdict:E01"]["value"]["visualSampleCount"] == 4
    assert result["review.verdict:E01"]["value"]["effectiveVerdict"] == "revise"
    assert result["compliance.report:E01"]["value"]["contentFirstPass"]["reviewed"] == 4
    assert calls.count("镜头画面抽检") == calls.count("内容合规初审") == 4


@pytest.mark.requires_ffmpeg
def test_three_shot_continuity_repair_reuses_neighbors_and_rechecks_cut_points(tmp_path, monkeypatch):
    if not find_ffmpeg():
        pytest.skip("FFmpeg needed to sample shot boundaries")
    original = node_workflow_roles.ROLE_RUNNERS["storyboard_artist"]
    right = {"character": "林夏", "propId": "letter", "prop": "信", "hand": "right"}

    def storyboard(run):
        listing = original(run)
        return replace(listing, shots=tuple(replace(shot, direction={
            "startHoldings": [{**right, "hand": "left"} if i == 1 else right],
            "endHoldings": [right],
        }) for i, shot in enumerate(listing.shots)))

    monkeypatch.setitem(node_workflow_roles.ROLE_RUNNERS, "storyboard_artist", storyboard)
    frames = {}
    for hand, color in (("right", "#1c9142"), ("left", "#982620")):
        path = tmp_path / f"{hand}.png"
        Image.new("RGB", (128, 72), color).save(path)
        frames[hand] = path
    calls = []
    observed = []
    drift = False

    def render_image(body):
        prompt = body["prompt"]
        calls.append(prompt)
        return frames["left" if drift or "左手持「信」" in prompt else "right"]

    class Vision:
        configured = True

        def __init__(self, model):
            assert model == "mimo-v2.6-flash"
            self.model_id = model

        def chat_image(self, prompt, image_b64, *, what, **kwargs):
            import json

            assert "letter" in prompt and what == "镜头持物衔接"
            locations = []
            inputs = [image_b64, *(encoded for encoded, _ in kwargs["additional_images"])]
            for encoded in inputs:
                with Image.open(BytesIO(base64.b64decode(encoded))) as image:
                    r, g, _ = image.getpixel((320, 200))
                locations.append({"propX": 290 if g > r else 710, "torsoX": 500,
                                  "facing": "front", "uncrossed": True, "both": False})
            observed.append(["right" if row["propX"] < 500 else "left" for row in locations])
            return json.dumps({"letter": locations})

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    request = {"script": "[场1] 站台\n@林夏 拿着信等待。", "shotCount": 3, "pace": "fast",
               "products": ["shot.video", "continuity.report"]}
    plan = build_engine_plan(request)
    report = "continuity.report:E01"
    middle = "shot.video:shot-002"
    assert {edge["label"] for edge in plan["edges"] if edge["to"] == report} >= {"shot.list", "shot.image", "shot.video"}

    def run(**options):
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], **options})
        return execute_node_workflow(workflow, media_root=tmp_path / "media", cache_dir=tmp_path / "cache",
                                     render_image=render_image, allow_vision=True)["nodes"]

    initial = run()
    assert all(row["status"] == "ready" for row in initial.values()), initial
    before, after = initial[report]["value"]["pairs"]
    assert before["status"] == "revise" and after["status"] == "unverified"
    issue, = before["issues"]
    assert issue["kind"] == "plan" and issue["actual"]["hand"] == "left" and issue["canApply"]
    assert issue["videoNodeId"] == middle
    assert len(before["evidence"]) == 2 and len(calls) == 3

    patches = {issue["shotId"]: {"shotNumber": issue["shotNumber"], "holdings": [issue["expected"]]}}
    frame_node = issue["frameNodeId"]
    with pytest.raises(ValueError, match="直接输入"):
        run(target=middle, force=True, repairFrameNodeId="shot.image:shot-001", continuityEdits=patches)

    drift = True
    wrong_pixels = run(target=middle, force=True, repairFrameNodeId=frame_node, continuityEdits=patches)
    assert wrong_pixels[middle]["status"] == "ready"
    review_options = {"target": report, "force": True, "reuseInputs": True, "reviewAroundShotId": issue["shotId"],
                      "edits": {report: {"vision": True, "visionModel": "mimo-v2.6-flash"}},
                      "confirmModelUse": True, "continuityEdits": patches}
    shown_wrong, _ = run(**review_options)[report]["value"]["pairs"]
    drift_issue, = shown_wrong["issues"]
    assert shown_wrong["status"] == "revise" and drift_issue["kind"] == "frame"
    assert drift_issue["frameNodeId"] == frame_node and len(shown_wrong["evidence"]) == 3

    drift = False
    repaired = run(target=middle, force=True, repairFrameNodeId=frame_node, continuityEdits=patches)
    assert repaired[middle]["status"] == "ready", repaired
    assert len(calls) == 5 and "右手持「信」" in calls[-1]
    assert not {"shot.video:shot-001", "shot.video:shot-003", report} & repaired.keys()
    assert repaired[middle]["value"]["video"] != initial[middle]["value"]["video"]

    verified = run(**review_options)
    assert verified[report]["status"] == "ready", verified
    assert all(result["cacheHit"] for key, result in verified.items() if key != report)
    for shot in ("shot.video:shot-001", "shot.video:shot-003"):
        assert verified[shot]["value"]["video"] == initial[shot]["value"]["video"]
    after_pairs = verified[report]["value"]["pairs"]
    assert [p["shotNumbers"] for p in after_pairs] == [[1, 2], [2, 3]]
    assert all(p["status"] == "pass" for p in after_pairs), after_pairs
    assert observed[-2:] == [["right", "right", "right"], ["right", "right", "right"]]


@pytest.mark.parametrize(("model", "budget_key"), [
    ("mimo-v2.6-flash", "max_completion_tokens"), ("deepseek-flash", "max_tokens"),
])
def test_visual_checks_request_a_final_json_answer(monkeypatch, model, budget_key):
    from little_crew.agent.llm import LLMReply, LlmClient

    body = {}
    client = LlmClient(model, api_key="unit-test")

    def post(url, request, timeout):
        body.update(request)
        return LLMReply('{"letter":["right","left"]}')

    monkeypatch.setattr(client, "_post_with_retry", post)
    assert client.chat_image("输出 JSON", "fixture", mime="image/jpeg", json_mode=True,
                             additional_images=(("second-fixture", "image/png"),)) == '{"letter":["right","left"]}'
    assert body["response_format"] == {"type": "json_object"}
    assert body["thinking"] == {"type": "disabled"}
    assert body["model"] == model and body[budget_key] == 400
    assert {"max_tokens", "max_completion_tokens"} & body.keys() == {budget_key}
    assert [item["image_url"]["url"] for item in body["messages"][0]["content"] if item["type"] == "image_url"] == [
        "data:image/jpeg;base64,fixture", "data:image/png;base64,second-fixture",
    ]


def test_json_vision_reads_public_answer_only(monkeypatch):
    from little_crew.agent.llm import LLMError, LLMReply, LlmClient
    client = LlmClient("deepseek-flash", api_key="unit-test")
    message = dict(content=None, reasoning_content='{"verdict":"pass"}')
    choice = dict(message=message)
    monkeypatch.setattr(client, "_post_with_retry",
                        lambda *args: LLMReply("", raw=dict(choices=[choice])))
    assert client.chat_image("test", "fixture", json_mode=True) == ""
    message["content"] = [dict(type="text", text='{"verdict":'), dict(type="output_text", text='"revise"}')]
    assert client.chat_image("test", "fixture", json_mode=True) == '{"verdict":"revise"}'
    for finish, kind in (("length", "output-limit"), ("content_filter", "content-blocked")):
        choice["finish_reason"] = finish
        with pytest.raises(LLMError) as caught:
            client.chat_image("test", "fixture", json_mode=True)
        assert caught.value.kind == kind


def test_deepseek_workbench_sampling_and_effort_reach_the_api(monkeypatch):
    from little_crew.agent.llm import LLMReply, LlmClient

    requests = []
    client = LlmClient("deepseek-flash", api_key="unit-test")
    monkeypatch.setattr(client, "_post_with_retry",
                        lambda url, body, timeout: requests.append(body) or LLMReply("{}"))
    client.model_parameters = {"temperature": 0.9, "reasoningEffort": "medium", "maxTokens": 16384}
    client.chat_json("JSON 剧本")
    client.model_parameters = {"temperature": 0.2, "reasoningEffort": "max", "maxTokens": 8192}
    client.chat_image("输出 JSON", "fixture", json_mode=True)
    client.model_parameters["reasoningEffort"] = "none"
    client.chat_image("输出 JSON", "fixture", json_mode=True)

    text, visual, unreasoned = requests
    assert text["reasoning_effort"] == "high" and text["max_tokens"] == 16384
    assert visual["reasoning_effort"] == "max" and visual["max_tokens"] == 8192
    assert visual["thinking"] == {"type": "enabled"} and visual["response_format"] == {"type": "json_object"}
    assert "temperature" not in text and "temperature" not in visual
    assert unreasoned["thinking"] == {"type": "disabled"} and unreasoned["temperature"] == 0.2
    assert "reasoning_effort" not in unreasoned


def test_mimo_hand_positions_use_actor_coordinates():
    from little_crew.runtime.canvas_continuity import _hand_from_position

    position = {"propX": 300, "torsoX": 500, "facing": "front", "uncrossed": True}
    assert _hand_from_position(position) == "right"
    assert _hand_from_position({**position, "facing": "back"}) == "left"
    assert _hand_from_position({**position, "propX": 700}) == "left"
    assert _hand_from_position({**position, "uncrossed": False}) is None
    assert _hand_from_position({**position, "facing": None}) is None
    assert _hand_from_position({**position, "propX": 490}) is None


@pytest.mark.requires_ffmpeg
def test_workbench_vision_flows_through_scene_layout_still_and_clip(blender_extension, tmp_path, monkeypatch):
    from little_crew.runtime.previs import layout_to_spec

    if not find_ffmpeg():
        pytest.skip("FFmpeg needed for video sampling")
    calls = []
    bad_frame_response = False

    class Vision:
        configured = True

        def __init__(self, model):
            assert model == "deepseek-flash"

        def chat_image(self, prompt, first, *, additional_images, what, **_):
            calls.append((what, prompt, len(additional_images) + 1))
            if what == "白模场景布局提取":
                return json.dumps({"set": [{"label": "立柱", "x": 2, "z": 7, "w": 0.5, "d": 0.5, "h": 3}],
                                   "summary": "柱子在站台右边"}, ensure_ascii=False)
            if what == "镜头首帧对照验收":
                if bad_frame_response:
                    return "not a JSON response"
                return '{"verdict":"revise","findings":[{"image":1,"problem":"构图偏右","suggestion":"移动主体到中间"}]}'
            return '{"verdict":"pass","findings":[]}'

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    request = {"script": "[场1] 站台\n@林夏 望向出口。@林夏 朝出口走。", "shotCount": 2,
               "products": ["scene.image", "previs.layouts", "shot.video"]}
    plan = build_engine_plan(request)
    scene, previs, frame, video = ("scene.image:scene-1", "previs.layouts:E01", "shot.image:shot-001", "shot.video:shot-001")
    assert any(edge["from"] == scene and edge["to"] == previs for edge in plan["edges"])
    payload = {"plan": request, "confirmedHash": plan["hash"], "target": video, "edits": {
        node: {"vision": True, "visionModel": "deepseek-flash"} for node in (previs, frame, video)
    }}
    with pytest.raises(ValueError, match="确认"):
        engine_workflow(payload)

    picture = tmp_path / "image.png"
    Image.new("RGB", (160, 90), "teal").save(picture)
    _, workflow = engine_workflow({**payload, "confirmModelUse": True})
    efforts = {n["id"]: n["params"]["visionEffort"] for n in workflow["nodes"] if n.get("visionModel")}
    assert efforts[frame] == "none" and efforts[previs] == efforts[video] == "high"
    payload["edits"][frame]["visionEffort"] = "high"
    _, custom = engine_workflow({**payload, "confirmModelUse": True})
    assert next(n for n in custom["nodes"] if n["id"] == frame)["params"]["visionEffort"] == "high"
    results = execute_node_workflow(workflow, media_root=tmp_path / "media", allow_vision=True,
                                    render_image=lambda _: picture)["nodes"]
    assert all(results[node]["status"] == "ready" for node in (scene, previs, frame, video)), results
    layout = results[previs]["value"][0]
    assert layout["referenceImage"] == results[scene]["value"]["primaryImage"]
    assert layout["referenceLayout"]["objectCount"] == 1
    blender, _ = layout_to_spec(layout, out_dir=str(tmp_path))
    assert blender["set"] == layout["set"] and blender["set"][0]["label"] == "立柱"
    assert results[frame]["value"]["visualReview"]["verdict"] == "revise"
    assert results[frame]["value"]["visualReview"]["findings"][0]["sample"] == "待审镜头首帧"
    movie_review = results[video]["value"]["visualReview"]
    assert movie_review["verdict"] == "pass" and len(movie_review["samples"]) >= 2
    assert "制作参考图 1" in movie_review["samples"]
    assert [item[0] for item in calls] == ["白模场景布局提取", "镜头首帧对照验收", "镜头视频时序抽检"]
    assert "制作参考图 1" in calls[1][1] and calls[1][2] == 2

    bad_frame_response = True
    _, workflow = engine_workflow({**payload, "confirmModelUse": True, "target": frame})
    failure = execute_node_workflow(workflow, media_root=tmp_path / "media", allow_vision=True,
                                    render_image=lambda _: picture)["nodes"][frame]
    assert failure["status"] == "ready" and failure["value"]["image"]
    assert failure["value"]["visualReview"]["verdict"] == "unverified"


def test_engine_first_frame_uses_edited_layout_and_matching_reference_images(blender_extension, tmp_path):
    request = {"script": "[场1] 站台\n@林夏 望向出口。@林夏 走向列车。", "shotCount": 2,
               "products": ["shot.image", "previs.layouts", "scene.library", "scene.image",
                            "character.sheet", "character.anchor_set"]}
    draft = build_engine_plan(request)
    anchor = next(node["id"] for node in draft["nodes"] if node["artifact"] == "character.anchor_set")
    target = "shot.image:shot-001"
    request["links"] = [{"from": anchor, "to": target}]
    plan = build_engine_plan(request)
    scene = "scene.image:scene-1"
    assert "scene.library:E01" in next(node["inputs"] for node in plan["nodes"] if node["id"] == scene)
    assert "character.sheet:E01" in next(node["inputs"] for node in plan["nodes"] if node["id"] == anchor)
    picture = tmp_path / "source.png"
    Image.new("RGB", (64, 64), "blue").save(picture)
    calls = []

    def renderer(options):
        calls.append(options)
        return picture

    _, listing_workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": "shot.list:E01"})
    listing = execute_node_workflow(listing_workflow)["nodes"]["shot.list:E01"]["value"]
    shot_id = listing["shots"][0]["shotId"]
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": target,
                                   "previsEdits": {"previs.layouts:E01": {shot_id: {"shot": {"lens_mm": 38}}}}})
    outputs = execute_node_workflow(workflow, media_root=tmp_path, render_image=renderer)["nodes"]
    assert outputs[target]["status"] == "ready", outputs
    assert "焦距 38.0 mm" in calls[-1]["prompt"]
    assert calls[-1]["linkedReferenceImages"] == [outputs[anchor]["value"]["image"].rsplit("/", 1)[-1],
                                                 outputs[scene]["value"]["primaryImage"].rsplit("/", 1)[-1]]


def test_first_frame_preserves_two_character_edges_and_batch_uploads(tmp_path):
    def upload(color):
        buf = BytesIO()
        Image.new("RGB", (32, 32), color).save(buf, "PNG")
        return save_frame(tmp_path, base64.b64encode(buf.getvalue()).decode())

    first, second, background = [upload(color) for color in ("red", "blue", "gray")]
    target = "shot.image:manual-frame"
    anchors = ["character.anchor_set:manual-left", "character.anchor_set:manual-right"]
    request = {"manual": True, "additions": [
        {"artifact": "shot.image", "id": "frame", "position": {"x": 240, "y": 0}, "shotNumber": 1},
        *[{"artifact": "character.anchor_set", "id": name, "position": {"x": 0, "y": i * 200}}
          for i, name in enumerate(("left", "right"))],
    ], "links": [{"from": node, "to": target} for node in anchors]}
    plan = build_engine_plan(request)
    assert [edge["from"] for edge in plan["edges"] if edge["to"] == target] == anchors
    calls = []

    def render(settings):
        calls.append(settings)
        return tmp_path / background

    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": target, "edits": {
        anchors[0]: {"referenceImages": [first]}, anchors[1]: {"referenceImages": [second]},
        target: {"sourceText": "@林夏 与 @周远 在站台", "referenceImages": [background, first]},
    }})
    results = execute_node_workflow(workflow, media_root=tmp_path, render_image=render)["nodes"]
    assert all(result["status"] == "ready" for result in results.values()), results
    assert len(calls) == 1 and calls[0]["referenceImages"] == [background, first]
    assert calls[0]["linkedReferenceImages"] == [results[node]["value"]["image"].rsplit("/", 1)[-1] for node in anchors]
    assert calls[0]["requireReferenceImages"]

    standalone = {**request, "links": []}
    plan = build_engine_plan(standalone)
    _, workflow = engine_workflow({"plan": standalone, "confirmedHash": plan["hash"], "target": target,
                                   "edits": {target: {"referenceImages": [first]}}})
    result = execute_node_workflow(workflow, media_root=tmp_path)["nodes"][target]
    assert result["value"]["frameSource"] == "uploaded"
    _, workflow = engine_workflow({"plan": standalone, "confirmedHash": plan["hash"], "target": target, "edits": {
        target: {"referenceImages": [first], "adoptReference": True, "imageService": "http-image:" + "a" * 32},
    }})
    result = execute_node_workflow(workflow, media_root=tmp_path, render_image=render)["nodes"][target]
    assert result["value"]["frameSource"] == "uploaded" and len(calls) == 1
    _, workflow = engine_workflow({"plan": standalone, "confirmedHash": plan["hash"], "target": target, "edits": {
        target: {"referenceImages": [first], "adoptReference": False, "imageService": "http-image:" + "a" * 32},
    }})
    result = execute_node_workflow(workflow, media_root=tmp_path, render_image=render)["nodes"][target]
    assert result["value"]["frameSource"] == "generated" and calls[-1]["referenceImages"] == [first]

    library = {key: {"id": key, "image": "/v1/workflow-media/" + image, "sheet": {"name": name, "promptFragment": ""},
                     "preferred": True, "label": "默认定妆"}
               for key, image, name in (("a" * 32, first, "林夏"), ("b" * 32, second, "周远"))}
    _, workflow = engine_workflow({"plan": standalone, "confirmedHash": plan["hash"], "target": target, "edits": {
        target: {"seriesReferenceIds": list(library), "sourceText": "参考 @图片1 和 @图片2，两人同框"},
    }})
    result = execute_node_workflow(workflow, media_root=tmp_path, render_image=render, series_assets=library)["nodes"][target]
    assert calls[-1]["linkedReferenceImages"] == [first, second]
    assert "参考 图片 1 和 图片 2" in calls[-1]["prompt"]
    assert not result["value"]["shot"]["characters"]
    assert [row["name"] for row in result["value"]["seriesCharacters"]] == ["林夏", "周远"]


def test_sudorelay_edit_sends_each_reference_in_the_same_request(tmp_path, monkeypatch):
    from little_crew.runtime.sudorelay_edits import edit_image
    monkeypatch.setenv("LITTLE_CREW_PROVIDERS_FILE", str(Path(__file__).resolve().parents[1] / "config/providers.custom.json"))

    monkeypatch.setenv("LITTLE_CREW_ALLOW_UNVERIFIED", "1")
    refs = [tmp_path / name for name in ("first.png", "second.png", "third.png")]
    for image, color in zip(refs, ("red", "green", "blue")):
        Image.new("RGB", (32, 32), color).save(image)
    calls = []

    def send(request, *, timeout):
        calls.append(request.data)
        result = {"data": [{"b64_json": base64.b64encode(refs[0].read_bytes()).decode()}]}
        return BytesIO(json.dumps(result).encode())

    monkeypatch.setattr("little_crew.net.urlopen", send)
    result = edit_image(refs, "三人同框", out_path=tmp_path / "output.png", api_key="fixture")
    assert result["ok"] and len(calls) == 1
    assert calls[0].count(b'name="image[]"') == 3
    assert all(ref.read_bytes() in calls[0] for ref in refs)
    assert [calls[0].index(ref.read_bytes()) for ref in refs] == sorted(calls[0].index(ref.read_bytes()) for ref in refs)


def test_deleted_link_stays_removed_when_deriving_engine_inputs():
    source = "scene.library:E01"
    target = "scene.image:scene-1"
    request = {"script": "[场1] 站台\n@林夏 等车。", "products": ["scene.library", "scene.image"]}
    link = {"from": source, "to": target}
    initial = build_engine_plan(request)
    assert any(edge["from"] == source and edge["to"] == target for edge in initial["edges"])
    deleted = {**request, "excludedLinks": [link]}
    plan, workflow = engine_workflow({"plan": deleted, "confirmedHash": build_engine_plan(deleted)["hash"]})
    assert source not in next(node["inputs"] for node in plan["nodes"] if node["id"] == target)
    assert not any(edge["from"] == source and edge["to"] == target for edge in workflow["edges"])
    restored = build_engine_plan({**deleted, "links": [link], "excludedLinks": []})
    assert any(edge["from"] == source and edge["to"] == target for edge in restored["edges"])


def test_product_switch_keeps_node_identity_and_reactivates_compatible_links():
    source = "character.sheet:manual-character"
    target = "character.anchor_set:manual-image"
    request = {"manual": True, "additions": [
        {"id": "character", "artifact": "character.sheet", "position": {"x": 20, "y": 40}},
        {"id": "image", "artifact": "character.anchor_set", "position": {"x": 260, "y": 40}},
    ], "links": [{"from": source, "to": target}]}
    initial = build_engine_plan(request)
    assert any(edge["from"] == source and edge["to"] == target for edge in initial["edges"])
    switched = {**request, "productOverrides": {target: {"artifact": "scene.image"}}}
    plan, workflow = engine_workflow({"plan": switched, "confirmedHash": build_engine_plan(switched)["hash"]})
    node = next(node for node in plan["nodes"] if node["id"] == target)
    assert node["artifact"] == "scene.image" and node["position"] == {"x": 260, "y": 40}
    assert not plan["edges"]
    assert next(node for node in workflow["nodes"] if node["id"] == target)["output"] == "scene.image"
    restored = build_engine_plan({**request, "productOverrides": {target: {"artifact": "character.anchor_set"}}})
    assert restored["edges"] == initial["edges"]

    automatic = {"script": "[场1] 站台\n@林夏 等车。", "products": ["scene.image"]}
    before = build_engine_plan(automatic)
    original = next(node for node in before["nodes"] if node["artifact"] == "scene.image")
    overridden = build_engine_plan({**automatic, "productOverrides": {
        original["id"]: {"artifact": "shot.image", "shotNumber": 2},
    }})
    new = next(node for node in overridden["nodes"] if node["id"] == original["id"])
    assert new["artifact"] == "shot.image" and new["params"]["shotNumber"] == 2
    assert new["position"] == original["position"]
    with pytest.raises(ValueError, match="同一引擎"):
        build_engine_plan({**request, "productOverrides": {target: {"artifact": "post.plan"}}})


def test_deleted_automatic_nodes_stay_excluded_from_the_execution_graph():
    request = {"script": "[场1] 站台\n@林夏 等车。", "episodeId": "E10", "shotMode": "storyboard"}
    before = build_engine_plan(request)
    assert before["awaitingStoryboard"]
    deleted = "shot.list:E10"
    request = {**request, "excludedNodes": [deleted]}
    plan = build_engine_plan(request)
    assert not plan["awaitingStoryboard"]
    assert all(node["id"] != deleted for node in plan["nodes"])
    assert all(deleted not in (edge["from"], edge["to"]) for edge in plan["edges"])
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"]})
    assert all(node["id"] != deleted for node in workflow["nodes"])
    replacement = {"id": "replacement", "artifact": "shot.list", "position": {"x": 80, "y": 90}}
    updated = build_engine_plan({**request, "additions": [replacement]})
    assert updated["awaitingStoryboard"]
    assert [node["id"] for node in updated["nodes"] if node["artifact"] == "shot.list"] == ["shot.list:manual-replacement"]


def test_manual_engines_connect_and_adapt_by_shot(film_extension, ):
    def placed(artifact, uid, x, y, number=None):
        return {"artifact": artifact, "id": uid, "position": {"x": x, "y": y}, "shotNumber": number}

    additions = [
        placed("shot.video", "video-2", 1000, 350, 2),
        placed("episode.master", "master", 1400, 0),
        placed("shot.image", "frame-alt", 700, 150, 1),
        placed("shot.video", "video-1", 1000, 10, 1),
        placed("shot.video", "video-alt", 1000, 150, 1),
        placed("script.final", "script", 10, 0),
        placed("shot.list", "shots", 350, 0),
        placed("shot.image", "frame-1", 700, 0, 1),
        placed("shot.image", "frame-2", 700, 350, 2),
    ]
    request = {"manual": True, "additions": additions, "shotCount": 2}
    plan = build_engine_plan(request)
    assert len(plan["nodes"]) == len(additions)
    response = {node["id"]: node for node in plan["nodes"]}
    for video, frame in (("video-1", "frame-1"), ("video-alt", "frame-alt"), ("video-2", "frame-2")):
        inputs = response[f"shot.video:manual-{video}"]["inputs"]
        assert [item for item in inputs if item.startswith("shot.image:")] == [f"shot.image:manual-{frame}"]
    assert response["episode.master:manual-master"]["inputs"] == [
        "shot.video:manual-video-1", "shot.video:manual-video-2"
    ]
    assert "source" not in response["script.final:manual-script"]
    assert response["shot.list:manual-shots"]["inputs"] == ["script.final:manual-script"]
    assert response["shot.image:manual-frame-1"]["position"] == {"x": 700, "y": 0}

    # Explicit choices beat the nearest inferred candidate but still obey the shot scope.
    frame = "shot.image:manual-frame-alt"
    video = "shot.video:manual-video-1"
    plan = build_engine_plan({**request, "links": [{"from": frame, "to": video}]})
    inputs = next(node for node in plan["nodes"] if node["id"] == video)["inputs"]
    assert frame in inputs and "shot.image:manual-frame-1" not in inputs
    with pytest.raises(ValueError, match="同一镜头编号"):
        build_engine_plan({**request, "links": [{"from": "shot.image:manual-frame-2", "to": video}]})


def test_engine_run_cache_reuses_unchanged_shots(film_extension, tmp_path: Path, monkeypatch):
    class Vision:
        configured = True

        def __init__(self, _model):
            pass

        def chat_image(self, *args, **kwargs):
            return '{"verdict":"pass","findings":[]}'

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    request = {"script": "[场1] 站台\n@林夏 等车。\n[场2] 车厢\n@林夏 坐下。",
               "shotCount": 6, "episodeId": "E10", "pace": "fast"}
    plan = build_engine_plan(request)
    calls: list[str] = []

    def render(request: dict) -> Path:
        prompt = request["prompt"]
        calls.append(prompt)
        path = tmp_path / "fixture.png"
        Image.new("RGB", (640, 360), tuple(sha256(prompt.encode()).digest()[:3])).save(path)
        return path

    def run(**control):
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "confirmModelUse": True, **control})
        nodes = execute_node_workflow(workflow, media_root=tmp_path / "media", cache_dir=tmp_path / "cache",
                                      render_image=render, allow_vision=True)["nodes"]
        assert all(value["status"] == "ready" for value in nodes.values()), {
            key: value for key, value in nodes.items() if value["status"] != "ready"
        }
        return nodes

    first = run()
    assert first["shot.list:E10"]["value"]["shotCount"] == 6
    assert len(calls) == 8
    second = run()
    assert not [key for key, value in second.items() if not value["cacheHit"]]
    assert len(calls) == 8
    target = "shot.image:shot-003"
    edited = run(target=target, downstream=True, edits={target: {"prompt": "close-up"}})
    assert len(calls) == 9
    assert not edited["shot.video:shot-003"]["cacheHit"]
    assert all(edited[f"shot.video:shot-{i:03d}"]["cacheHit"] for i in range(1, 7) if i != 3)


@pytest.mark.requires_ffmpeg
def test_retake_keeps_downstream_reuse_when_series_assets_are_archived(tmp_path):
    """局部重拍后「仅复用上游产物做审片」不能被阻塞。

    2026-12-05 两集样本实测缺陷：复用系列资产时值里会带 `seriesContinuity`
    记账字段；它一旦参与缓存指纹，系列里归档新资产就会改变上游（scene.image）
    指纹，进而让所有下游 shot.image 的缓存键失效。表现是 E01 局部重拍后，
    仅复用上游的审片运行被 blocked 为「上游暂无可复用产物」。
    """
    if not find_ffmpeg():
        pytest.skip("FFmpeg needed to produce shot.video for review.precompose")
    fixture = tmp_path / "fixture.png"
    Image.new("RGB", (854, 480), "navy").save(fixture)
    media, cache, series = tmp_path / "media", tmp_path / "cache", tmp_path / "series"
    rendered: list[str] = []

    def render(request: dict) -> Path:
        rendered.append(request["prompt"])
        return fixture

    request = {"script": "[场1] 山间邮局 · 清晨\n[道具] 黄铜铃\n@林夏 摇响黄铜铃。",
               "episodeId": "E01", "shotCount": 2, "style": "暖色写实，清晨自然光",
               "products": ["script.final", "scene.image", "shot.image", "shot.video", "review.precompose"]}
    plan = build_engine_plan(request)
    body = {"plan": request, "confirmedHash": plan["hash"], "boardId": "retake-reuse-test",
            "directorRequireReview": True}

    def run(**control):
        _, workflow = engine_workflow({**body, **control})
        return execute_node_workflow(workflow, media_root=media, cache_dir=cache, render_image=render,
                                     series_dir=series)["nodes"]

    first = run()
    assert all(row["status"] == "ready" for row in first.values()), first
    shot = "shot.image:shot-001"
    after_first = len(rendered)
    retake = run(target=shot, force=True, reuseInputs=True,
                 edits={shot: {"prompt": "窗边较柔和的晨光"}})
    assert retake[shot]["status"] == "ready" and len(rendered) == after_first + 1

    review = run(target="review.precompose:E01", force=True, reuseInputs=True)
    assert all(row["status"] == "ready" for row in review.values()), {
        node: row for node, row in review.items() if row["status"] != "ready"
    }
    assert review["shot.image:shot-001"]["cacheHit"] and review["shot.image:shot-002"]["cacheHit"]
    assert len(rendered) == after_first + 1


def test_model_shot_list_fills_scene_cast_when_characters_missing(tmp_path, monkeypatch):
    """模型分镜漏填 characters 时，用场次剧本的 @角色 兜底补齐。

    2026-12-05 两集样本：E02 第一镜 characters 为空，独立审片判 major 并给
    `update_binding` 返工指令。规则分镜路径本来就会给每镜填场次角色，
    模型路径漏填时补齐同一口径，避免首帧/审片因缺绑定反复返工。
    """
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    shot = {"sceneId": "SC-E01-001", "shotSize": "medium", "cameraMovement": "static",
            "action": "stand", "durationSec": 4, "characters": [], "description": "林夏在邮局柜台前。"}
    reply_shots = json.dumps({"shots": [shot, {**shot, "characters": ["林夏"], "description": "林夏摇响黄铜铃。"}]})

    def reply(_request, **_):
        return BytesIO(json.dumps({"choices": [{"message": {"content": reply_shots},
                                                "finish_reason": "stop"}]}).encode())

    monkeypatch.setattr("little_crew.agent.llm._net.urlopen", reply)
    request = {"script": "[场1] 山间邮局 · 清晨\n[道具] 黄铜铃\n@林夏 摇响黄铜铃。",
               "episodeId": "E01", "shotCount": 2, "products": ["shot.list"]}
    plan = build_engine_plan(request)
    target = "shot.list:E01"
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": target,
                                   "confirmModelUse": True,
                                   "edits": {target: {"model": "deepseek-flash"}}})
    result = execute_node_workflow(workflow, media_root=tmp_path)["nodes"][target]
    assert result["status"] == "ready", result
    assert result["value"]["shots"][0]["characters"] == ["林夏"]


@pytest.mark.requires_ffmpeg
def test_canvas_shots_have_no_black_frame_at_cut(film_extension, tmp_path):
    """画布片段按 cut 拼接时，接缝处不能出现单帧纯黑。

    2026-12-05 两集成片实测：`render()` 默认给每段加 0.12s 首尾淡入淡出，
    两段 cut 拼接后边界正好是一帧黑，E02 终审因此被 blocker 判 reject。
    画布片段应关闭边缘淡变（转场交给合成层）。
    """
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg needed to verify the assembled master")
    fixture = tmp_path / "frame.png"
    Image.new("RGB", (854, 480), (60, 120, 150)).save(fixture)
    request = {"script": "[场1] 山间邮局\n@林夏 摇响黄铜铃。", "episodeId": "E12", "shotCount": 2,
               "products": ["shot.image", "shot.video", "episode.master"]}
    plan = build_engine_plan(request)
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"]})
    nodes = execute_node_workflow(workflow, media_root=tmp_path / "media", cache_dir=tmp_path / "cache",
                                  render_image=lambda _request: fixture)["nodes"]
    master = (nodes["episode.master:E12"].get("value") or {}).get("video")
    assert master, nodes["episode.master:E12"]
    boundary = float(nodes["shot.video:shot-001"]["value"]["seconds"])
    source = (tmp_path / "media") / master.rsplit("/", 1)[-1]
    still = tmp_path / "boundary.png"
    ffmpeg_run(ffmpeg, ["-ss", f"{boundary:.3f}", "-i", str(source), "-frames:v", "1", str(still)])
    with Image.open(still) as image:
        pixels = image.convert("RGB").resize((16, 9)).tobytes()
    average = sum(pixels) / len(pixels)
    assert average > 10, f"拼接边界出现黑帧（亮度 {average:.1f}）"


@pytest.mark.requires_ffmpeg
def test_video_renders_from_frame_and_matching_previs_layout(blender_extension, tmp_path):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg needed to verify the rendered camera move")
    image = tmp_path / "frame.png"
    pixels = Image.new("RGB", (640, 360), "black")
    ImageDraw.Draw(pixels).rectangle((280, 0, 360, 359), fill="white")
    pixels.save(image)
    media_root = tmp_path / "media"
    request = {"script": "[场1] 站台\n@林夏 望向出口。@林夏 走上列车。", "episodeId": "E07",
               "shotMode": "storyboard", "products": ["shot.video", "previs.layouts"]}
    plan = build_engine_plan(request)

    def run(**options):
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], **options})
        result = execute_node_workflow(workflow, media_root=media_root, cache_dir=tmp_path / "cache",
                                       render_image=lambda _: image)["nodes"]
        assert all(node["status"] == "ready" for node in result.values()), result
        return result

    listing = run()["shot.list:E07"]
    expanded = reconcile_storyboard(request, plan, listing)
    request, plan = expanded["request"], expanded["plan"]
    videos = sorted((node for node in plan["nodes"] if node["artifact"] == "shot.video"),
                    key=lambda node: node["params"]["shotNumber"])
    first, second = videos[:2]
    shot_id = second["shotIdentity"]["id"]
    layout_node = f"previs.layouts:{second['target']}"
    for node in (first, second):
        incoming = [edge for edge in plan["edges"] if edge["to"] == node["id"]]
        assert {"shot.image", "shot.list", "previs.layouts"} <= {edge["label"] for edge in incoming}
        white_models = [edge["from"] for edge in incoming if edge["label"] == "previs.layouts"]
        assert white_models == [f"previs.layouts:{node['target']}"]

    def clip_offset(result, name):
        path = media_root / result["video"].rsplit("/", 1)[1]
        still = tmp_path / f"{name}.png"
        ffmpeg_run(ffmpeg, ["-ss", "1.7", "-i", str(path), "-frames:v", "1", str(still)])
        with Image.open(still) as frame:
            left, _, right, _ = frame.convert("L").point(lambda v: 255 if v > 200 else 0).getbbox()
            return (left + right) / 2

    runs = {}
    for movement in ("truck_left", "truck_right"):
        runs[movement] = run(edits={second["id"]: {"seconds": 1, "fps": 12, "motion": "static"}},
                             previsEdits={layout_node: {shot_id: {"shot": {"camera_movement": movement}}}})
        video = runs[movement][second["id"]]["value"]
        assert [layout["shotId"] for layout in runs[movement][layout_node]["value"]] == [shot_id]
        assert runs[movement][layout_node]["value"][0]["motion"]["tracks"][0]["action"] == "walk"
        assert video["shotId"] == shot_id
        assert video["fps"] == 24
        assert video["previsReference"] == {"shotId": shot_id, "movement": movement}
    assert runs["truck_right"][first["id"]]["cacheHit"]
    assert not runs["truck_right"][second["id"]]["cacheHit"]
    assert clip_offset(runs["truck_left"][second["id"]]["value"], "left") > (
        clip_offset(runs["truck_right"][second["id"]]["value"], "right") + 10
    )


@pytest.mark.parametrize("second_product", ["scene.library", "shot.list"])
@pytest.mark.parametrize("reuse", [True, False])
def test_single_node_runs_overlap_on_independent_branches(tmp_path, monkeypatch, second_product, reuse):
    from little_crew.runtime import node_workflow

    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    request = {"script": "[场1] 站台\n@林夏 等车。她看向车窗。", "shotMode": "storyboard",
               "products": ["character.sheet", second_product]}
    if second_product == "shot.list":
        request["excludedLinks"] = [{"from": "character.sheet:E01", "to": "shot.list:E01"}]
    plan = build_engine_plan(request)

    def start(target=None):
        return api.route("POST", "/v1/engine-workflow", {
            "plan": request, "confirmedHash": plan["hash"], "reuseInputs": bool(target) and reuse, "target": target,
        })

    def wait(started):
        run = api.runs.get(started["runId"])
        deadline = monotonic() + 5
        while run.state in ("running", "pending"):
            assert monotonic() < deadline
            sleep(.02)
        assert run.state == "succeeded", run.as_dict()
        return run.result["nodes"]

    script, characters, other = "script.final:E01", "character.sheet:E01", f"{second_product}:E01"
    status, prepared = start(script)
    assert status == 202
    assert wait(prepared)[script]["status"] == "ready"

    release = Event()
    entered = {characters: Event(), other: Event()}
    execute = node_workflow.execute_node_workflow

    def delayed(workflow, *, before_node, **options):
        def hold(node_id):
            before_node(node_id)
            if node_id == workflow["target"] and node_id in entered:
                entered[node_id].set()
                assert release.wait(5)

        return execute(workflow, before_node=hold, **options)

    monkeypatch.setattr(node_workflow, "execute_node_workflow", delayed)
    try:
        status, first = start(characters)
        assert status == 202 and entered[characters].wait(3)
        assert first["nodeScope"] == {"target": characters, "writes": [characters], "reads": [script]}
        status, second = start(other)
        assert status == 202 and entered[other].wait(3)
        assert start(characters)[0] == 409
        assert start(script)[0] == 409
        assert start()[0] == 409
    finally:
        release.set()
    assert wait(first)[characters]["status"] == "ready"
    assert wait(second)[other]["status"] == "ready"
    status, rerun = start(script)
    assert status == 202 and wait(rerun)[script]["status"] == "ready"


def test_fill_upstream_reserves_only_writable_branch(tmp_path, monkeypatch):
    from little_crew.runtime import node_workflow

    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    draft, final, other = "script.draft:manual-a", "script.final:manual-b", "script.draft:manual-c"
    request = {"manual": True, "episodeId": "E01", "additions": [
        {"id": key, "artifact": kind, "position": {"x": index * 300, "y": 0}}
        for index, (key, kind) in enumerate([("a", "script.draft"), ("b", "script.final"), ("c", "script.draft")])
    ], "links": [{"from": draft, "to": final}]}
    payload = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "boardId": "same-board"}
    release, started = Event(), {final: Event(), other: Event()}

    def hold(workflow, **kwargs):
        started[workflow["target"]].set()
        assert release.wait(8)
        return {"nodes": {}, "ok": True}

    def run(target, **options):
        return api.route("POST", "/v1/engine-workflow", {**payload, "target": target, **options})

    monkeypatch.setattr(node_workflow, "execute_node_workflow", hold)
    try:
        status, first = run(final)
        assert status == 202 and started[final].wait(3), first
        assert first["nodeScope"]["writes"] == [final, draft]
        assert run(draft, reuseInputs=True)[0] == 409
        assert run(final)[0] == 409
        assert run(other, downstream=True)[0] == 409
        status, second = run(other)
        assert status == 202 and started[other].wait(3), second
        assert run(None)[0] == 409
    finally:
        release.set()
    deadline = monotonic() + 5
    while any(item.state in ("running", "pending") for item in api.runs.all()):
        assert monotonic() < deadline
        sleep(.02)
    assert len(api.runs.all()) == 2


@pytest.mark.parametrize(("model", "key_env", "parallel"), [
    ("deepseek-flash", "DEEPSEEK_API_KEY", True),
    ("GLM-5.3-flash", "GLM_API_KEY", False),
])
def test_storyboards_in_different_episodes_share_only_limited_model_slots(tmp_path, monkeypatch, model, key_env, parallel):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv(key_env, "fixture")
    api = ApiServer()
    release = Event()
    entered = {"E01": Event(), "E02": Event()}

    def reply(self, url, body, timeout):
        prompt = body["messages"][-1]["content"]
        code = next(code for code in entered if f"SC-{code}-001" in prompt)
        entered[code].set()
        assert release.wait(8)
        shot = {"sceneId": f"SC-{code}-001", "shotSize": "medium", "cameraMovement": "static",
                "action": "stand", "durationSec": 4, "characters": ["林夏"], "description": "林夏等车。"}
        return LLMReply(json.dumps({"shots": [shot, {**shot, "description": "车灯亮起。"}]}), model=model)

    monkeypatch.setattr(LlmClient, "_post", reply)
    from little_crew.models.concurrency import backend_slot as _slot

    def stream_reply(self, url, body, timeout):
        with _slot(self.spec.backends[0], self.model_id):
            return reply(self, url, body, timeout)

    monkeypatch.setattr(LlmClient, "_stream_chat", stream_reply)

    def start(code):
        request = {"episodeId": code, "script": "[场1] 站台\n@林夏 等车。车灯亮起。",
                   "products": ["shot.list"], "shotMode": "storyboard"}
        target = f"shot.list:{code}"
        return api.route("POST", "/v1/engine-workflow", {
            "plan": request, "confirmedHash": build_engine_plan(request)["hash"],
            "seriesKey": "f8825906-c472-4614-aebf-1d69c7e8bef6", "target": target,
            "edits": {target: {"model": model}}, "confirmModelUse": True,
        })

    try:
        status, first = start("E01")
        assert status == 202 and entered["E01"].wait(3)
        assert start("E01")[0] == 409
        status, second = start("E02")
        assert status == 202, second
        other = api.runs.get(second["runId"])
        deadline = monotonic() + 3
        while "shot.list:E02" not in other.active_node_ids:
            assert monotonic() < deadline, other.as_dict()
            sleep(.01)
        if parallel:
            assert entered["E02"].wait(3)
        else:
            assert not entered["E02"].wait(.2)
    finally:
        release.set()
    assert entered["E02"].wait(3)
    for code, response in (("E01", first), ("E02", second)):
        run = api.runs.get(response["runId"])
        deadline = monotonic() + 4
        while run.state in {"pending", "running"}:
            assert monotonic() < deadline
            sleep(.01)
        assert run.state == "succeeded", run.as_dict()
        assert run.result["nodes"][f"shot.list:{code}"]["status"] == "ready", run.result
        assert run.result["replan"]["plan"]["episodeId"] == code


def test_engine_api_requires_confirmation_and_returns_run(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    request = {"script": "[场1] 站台\n@林夏 等车。", "episodeId": "E07", "products": ["shot.list"]}
    code, plan = api.route("POST", "/v1/engine-plan", request)
    assert code == 200
    assert api.route("POST", "/v1/engine-workflow", {"plan": request, "confirmedHash": "old"})[0] == 400
    code, started = api.route("POST", "/v1/engine-workflow", {"plan": request, "confirmedHash": plan["hash"]})
    assert code == 202
    deadline = monotonic() + 5
    while monotonic() < deadline:
        _, run = api.route("GET", "/v1/runs/" + started["runId"], {})
        if run["state"] not in {"pending", "running"}:
            break
        sleep(0.02)
    assert run["state"] == "succeeded", run
    assert run["result"]["planHash"] == plan["hash"]
    assert run["result"]["nodes"]["shot.list:E07"]["value"]["shotCount"] == 6


def test_series_character_references_reuse_assets_across_episodes(tmp_path, monkeypatch, sudocode_image_provider):
    monkeypatch.setenv("LITTLE_CREW_ALLOW_UNVERIFIED", "1")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    series = "3af18803-0000-4111-8000-000000000001"
    other = "3af18803-0000-4111-8000-000000000002"
    calls = []
    picture = tmp_path / "render.png"
    Image.new("RGB", (32, 32), "blue").save(picture)

    def render(body, *, backend):
        calls.append(body)
        return picture

    monkeypatch.setattr(api, "_workflow_image", render)
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: Backend(
        kind=BackendKind.HTTP, endpoint="http://127.0.0.1:7860", request_model="fixture"))

    def upload(color):
        source = BytesIO()
        Image.new("RGB", (32, 32), color).save(source, "PNG")
        status, value = api.route("POST", "/v1/workflow-frames", {
            "image": base64.b64encode(source.getvalue()).decode(),
        })
        assert status == 201
        return value["frame"]

    def save(image, label, name="林夏", aliases=("小夏",)):
        status, value = api.route("POST", "/v1/series-characters", {
            "seriesKey": series, "episode": "E01", "image": image, "label": label,
            "sheet": {"name": name, "aliases": list(aliases), "promptFragment": label},
        })
        assert status == 201
        return value["asset"]

    def run_request(artifact, key, edit, uid, *, confirm=True):
        request = {"episodeId": "E02", "manual": True, "script": "",
                   "additions": [{"id": uid, "artifact": artifact, "position": {"x": 10, "y": 10},
                                  **({"shotNumber": 1} if artifact == "shot.image" else {})}]}
        node = f"{artifact}:manual-{uid}"
        _, plan = api.route("POST", "/v1/engine-plan", request)
        status, result = api.route("POST", "/v1/engine-workflow", {
            "plan": request, "confirmedHash": plan["hash"], "target": node, "seriesKey": key,
            "edits": {node: edit}, "confirmModelUse": confirm,
        })
        if status != 202:
            return status, result
        deadline = monotonic() + 5
        while monotonic() < deadline:
            _, run = api.route("GET", "/v1/runs/" + result["runId"], {})
            if run["state"] not in {"pending", "running"}:
                break
            sleep(0.02)
        record = run["result"]["nodes"][node]
        assert run["state"] == ("succeeded" if record["status"] == "ready" else "failed"), run
        return status, record

    uploaded = upload("red")
    first = save(uploaded, "车站外套")
    assert save(uploaded, "车站外套")["id"] == first["id"]
    second = save(upload("yellow"), "工作服")
    another = save(upload("green"), "站务制服", name="周远", aliases=())
    assert first["preferred"] and not second["preferred"] and second["version"] == 2
    assert api.route("GET", f"/v1/series-characters/{other}", {}) == (200, {"assets": []})
    assert len(api.route("GET", f"/v1/series-characters/{series}", {})[1]["assets"]) == 3
    assert first["episode"] == "E01"
    assert api.route("GET", first["image"], {}) == api.route("GET", "/v1/workflow-media/" + uploaded, {})

    status, result = run_request("character.anchor_set", series, {"seriesAssetId": second["id"]}, "anchor")
    assert status == 202 and result["value"]["image"] == second["image"]
    assert result["value"]["sheet"]["aliases"] == ["小夏"]
    assert result["evidence"]["model"] == "资产库" and not calls
    assert run_request("character.anchor_set", other, {"seriesAssetId": second["id"]}, "anchor")[0] == 400

    edit = {"sourceText": "@小夏 与 @周远 在站台对视"}
    _, frame = run_request("shot.image", series, edit, "frame")
    assert [actor["assetId"] for actor in frame["value"]["seriesCharacters"]] == [first["id"], another["id"]]
    assert calls[-1]["linkedReferenceImages"] == [asset["image"].rsplit("/", 1)[-1] for asset in (first, another)]
    _, same = run_request("shot.image", series, edit, "frame")
    assert same["cacheHit"] and len(calls) == 1
    _, isolated = run_request("shot.image", other, edit, "frame")
    assert "seriesCharacters" not in isolated["value"] and "linkedReferenceImages" not in calls[-1]
    assert api.route("POST", "/v1/series-characters", {"seriesKey": series, "preferredId": second["id"]})[0] == 200
    _, revised = run_request("shot.image", series, edit, "frame")
    assert not revised["cacheHit"] and revised["value"]["seriesCharacters"][0]["assetId"] == second["id"]
    assert len(calls) == 3

    _, empty_revision = run_request("character.anchor_set", series, {
        "seriesAssetId": first["id"], "seriesRevision": " ",
    }, "anchor")
    assert empty_revision["status"] == "failed" and len(calls) == 3
    requests = []

    def cloud_response(request, *, timeout):
        requests.append(request)
        result = {"data": [{"b64_json": base64.b64encode(picture.read_bytes()).decode("ascii")}]}
        return BytesIO(json.dumps(result).encode("utf-8"))

    monkeypatch.setattr("little_crew.net.urlopen", cloud_response)
    base = {"seriesAssetId": first["id"], "seriesRevision": "换成深灰风衣", "sourceText": "之前用于生成定妆的草稿"}
    assert run_request("character.anchor_set", series, base, "anchor", confirm=False)[0] == 400
    assert requests == []
    _, first_edit = run_request("character.anchor_set", series, base, "anchor")
    assert first_edit["evidence"]["model"] == "gpt-image-2.6-sunburst"
    assert first_edit["costCny"] is None
    first_edit = first_edit["value"]
    assert first_edit["sourceAssetId"] == first["id"] and first_edit["image"] != first["image"]
    assert first_edit["sheet"]["characterId"] == first["sheet"]["characterId"]
    request = requests[-1]
    assert request.full_url == "https://api.sudocode.chat/v1/images/edits"
    assert request.get_header("Authorization") == "Bearer fixture-credential"
    assert b'name="model"\r\n\r\ngpt-image-2.6-sunburst' in request.data
    assert api.route("GET", first["image"], {})[1] in request.data
    assert "换成深灰风衣".encode() in request.data and base["sourceText"].encode() not in request.data

    _, saved = api.route("POST", "/v1/series-characters", {**first_edit, "episode": "E02", "seriesKey": series})
    first_variant = saved["asset"]
    _, second_edit = run_request("character.anchor_set", series, {
        "seriesAssetId": first_variant["id"], "seriesRevision": "把领口扣起来",
    }, "anchor")
    assert first_variant["sourceAssetId"] == first["id"] and not first_variant["preferred"]
    assert api.route("GET", first_variant["image"], {})[1] in requests[-1].data
    assert second_edit["value"]["sourceAssetId"] == first_variant["id"]
    assert "把领口扣起来" in second_edit["value"]["sheet"]["promptFragment"]
    assert len(calls) == 3 and len(requests) == 2

    monkeypatch.setattr("little_crew.runtime.sudorelay_edits.openai_image_key", lambda backend: "")
    _, missing_key = run_request("character.anchor_set", series, {**base, "seriesRevision": "换成白色衬衫"}, "anchor")
    assert missing_key["status"] == "failed" and "缺少 SUDOCODE_API_KEY" in missing_key["error"]
    assert len(requests) == 2


def test_showrunner_only_plans_the_script_stages_needed():
    from little_crew.ir.camera_lexicon import canonical_camera

    base = {"episodeId": "E01", "shotMode": "storyboard", "products": ["script.draft", "script.planning", "shot.list"]}
    script = "[场1] 灯塔\n@林夏 打开黄铜罗盘。"
    direct = build_engine_plan({**base, "script": script})
    assert direct["scriptDecision"]["mode"] == "direct"
    assert not {"script.draft", "script.planning"} & {node["artifact"] for node in direct["nodes"]}
    needs_read = {**base, "script": "故事发生在灯塔。"}
    review = build_engine_plan(needs_read)
    assert review["scriptDecision"]["mode"] == "review"
    assert {"from": "script.final:E01", "to": "script.planning:E01", "label": "script.final", "optional": True} in review["edges"]
    _, review_run = engine_workflow({"plan": needs_read, "confirmedHash": review["hash"], "target": "script.planning:E01"})
    assert execute_node_workflow(review_run)["nodes"]["script.planning:E01"]["status"] == "ready"
    revision = build_engine_plan({**base, "script": script, "scriptMode": "revise"})
    assert {edge["from"] for edge in revision["edges"] if edge["to"] == "script.final:E01"} == {
        "script.draft:E01", "script.planning:E01",
    }
    assert canonical_camera({"aperture": "f/ 2.00"}) == {"aperture": "f2"}
    with pytest.raises(ValueError, match="aperture"):
        canonical_camera({"aperture": "f2.07"})


def test_edit_text_artifact_keeps_origin_and_supplies_downstream(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    request = {"episodeId": "E01", "shotMode": "storyboard", "script": "[场1] 站台\n@林夏 看着罗盘。",
               "products": ["script.final", "shot.list"]}
    script_node, shot_node = "script.final:E01", "shot.list:E01"

    def run(request, plan, target, edits=None):
        code, reply = api.route("POST", "/v1/engine-workflow", {"plan": request, "confirmedHash": plan["hash"],
                                                               "target": target, "edits": edits or {}})
        assert code == 202, reply
        active = api.runs.get(reply["runId"])
        deadline = monotonic() + 5
        while active.state in {"pending", "running"}:
            assert monotonic() < deadline
            sleep(.02)
        assert active.state == "succeeded", (active.result, active.error)
        assert active.result["nodes"][target]["status"] == "ready", active.result
        return active

    plan = build_engine_plan(request)
    original = run(request, plan, script_node)
    original_value = original.result["nodes"][script_node]["value"]
    editor = {"plan": request, "confirmedHash": plan["hash"], "nodeId": script_node, "runIds": [original.run_id]}
    code, opened = api.route("POST", "/v1/engine-text-artifact", {**editor, "base": original_value})
    assert code == 200 and any(field["label"] == "场次 1 · 正文" for field in opened["fields"])
    code, _ = api.route("POST", "/v1/engine-text-artifact", {**editor, "changes": {'["scenes",0,"id"]': "changed"}})
    assert code == 400
    code, saved = api.route("POST", "/v1/engine-text-artifact", {**editor, "changes": {
        '["scenes",0,"text"]': "@林夏 拿起雨伞。\n林夏：等我一下。",
    }})
    assert code == 200, saved
    assert "罗盘" in original_value["scenes"][0]["text"]
    assert saved["value"]["scenes"][0]["dialogue"][0]["character"] == "林夏"
    edited_script = {script_node: {"textRevision": saved["revisionId"]}}
    revised = saved["replan"]
    story = run(revised["request"], revised["plan"], shot_node, edited_script)
    assert story.result["nodes"][script_node]["textRevision"] == saved["revisionId"]
    assert "雨伞" in str(story.result["nodes"][shot_node]["value"])

    expanded = story.result["replan"]
    code, updated = api.route("POST", "/v1/engine-text-artifact", {
        "plan": expanded["request"], "confirmedHash": expanded["plan"]["hash"], "nodeId": shot_node,
        "runIds": [story.run_id], "changes": {'["shots",0,"description"]': "镜头对准雨伞边缘"},
    })
    assert code == 200 and updated["replan"], updated
    assert updated["value"]["shots"][0]["description"] == "镜头对准雨伞边缘"
    updated_plan = updated["replan"]
    changes = {**edited_script, shot_node: {"textRevision": updated["revisionId"]}}
    rerun = run(updated_plan["request"], updated_plan["plan"], shot_node, changes)
    assert rerun.result["nodes"][shot_node]["value"]["shots"][0]["description"] == "镜头对准雨伞边缘"
    assert not rerun.result.get("replan")

    # The canvas can still edit a saved storyboard after the original run leaves the available history.
    stored = {"plan": updated_plan["request"], "confirmedHash": updated_plan["plan"]["hash"], "nodeId": shot_node,
              "base": rerun.result["nodes"][shot_node]["value"], "runIds": ["gone"]}
    code, opened = api.route("POST", "/v1/engine-text-artifact", stored)
    assert code == 200 and opened["runId"] == ""
    code, changed = api.route("POST", "/v1/engine-text-artifact", {
        **stored, "changes": {'["shots",0,"description"]': "镜头停在车窗上"},
    })
    assert code == 200 and changed["value"]["shots"][0]["description"] == "镜头停在车窗上"


def test_script_editor_removes_scene_and_keeps_surviving_binding(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    api = ApiServer()
    request = {"shotMode": "storyboard", "sceneContinuity": True,
               "script": "[场1] 站台·白天\n@林夏 等车。\n[场2] 车厢·夜\n@林夏 坐下。",
               "products": ["script.final", "shot.list", "shot.image"]}
    opening = build_engine_plan(request)
    station, carriage = opening["sceneBindings"]
    request["shotLayout"] = [
        {"id": "station", "sceneId": station["occurrenceId"], "signature": "a" * 64},
        {"id": "carriage", "sceneId": carriage["occurrenceId"], "signature": "b" * 64},
    ]
    plan = build_engine_plan(request)
    source = {"plan": request, "confirmedHash": plan["hash"], "nodeId": "script.final:E01", "base": request["script"]}
    status, opened = api.route("POST", "/v1/engine-text-artifact", source)
    assert status == 200 and {field["groupIndex"] for field in opened["fields"] if field.get("removable")} == {0, 1}
    denied, _ = api.route("POST", "/v1/engine-text-artifact", {**source, "removeIndices": [0, 1]})
    assert denied == 400
    status, edited = api.route("POST", "/v1/engine-text-artifact", {**source, "removeIndices": [0], "changes": {
        '["scenes",1,"text"]': "林夏：还有一站。",
    }})
    assert status == 200, edited
    assert edited["value"]["scenes"][0]["id"] == carriage["occurrenceId"]
    assert edited["value"]["scenes"][0]["index"] == 1
    assert edited["value"]["scenes"][0]["text"] == "林夏：还有一站。"
    replanned = edited["replan"]["plan"]
    assert replanned["sceneBindings"] == [carriage]
    assert replanned["sceneCount"] == 1
    assert replanned["awaitingStoryboard"]
    assert not any(node["artifact"] == "shot.image" for node in replanned["nodes"])


def test_script_editor_accepts_saved_text_without_a_run_history(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    api = ApiServer()
    script = '[场1] 站台\n@林夏 握住雨伞。\n[场2] 车厢\n林夏：到站了。'
    plan_request = {"shotMode": "storyboard", "script": script, "products": ["script.final", "shot.list"]}
    plan = build_engine_plan(plan_request)
    engine = {"plan": plan_request, "confirmedHash": plan["hash"], "nodeId": "script.final:E01", "base": script}
    code, opened = api.route("POST", "/v1/engine-text-artifact", engine)
    assert code == 200 and len([field for field in opened["fields"] if field["label"].endswith("正文")]) == 2
    code, saved = api.route("POST", "/v1/engine-text-artifact", {**engine, "changes": {
        '["scenes",1,"text"]': "林夏：还有一站。",
    }})
    assert code == 200 and "还有一站" in saved["replan"]["request"]["script"]

    workflow = {"nodes": [{"id": "legacy-script", "output": "script.final", "text": script},
                          {"id": "legacy-storyboard", "role": "storyboard_artist", "output": "shot.list"}],
                "edges": [{"from": "legacy-script", "to": "legacy-storyboard"}]}
    legacy_base = {"scenes": [{"scene_id": "S01", "heading": "站台", "text": "@林夏 握住雨伞。"},
                              {"scene_id": "S02", "heading": "车厢", "text": "林夏：到站了。"}]}
    legacy = {"workflow": workflow, "boardId": "legacy-board", "episode": "E01", "nodeId": "legacy-script", "base": legacy_base}
    code, legacy_saved = api.route("POST", "/v1/engine-text-artifact", {**legacy, "changes": {
        '["scenes",1,"text"]': "林夏：门打开了。",
    }})
    assert code == 200, legacy_saved
    workflow["nodes"][0]["textRevision"] = legacy_saved["revisionId"]
    code, output = api.route("POST", "/v1/workflow", {**workflow, "boardId": "legacy-board", "episode": "E01"})
    assert code == 200, output
    assert output["nodes"]["legacy-script"]["value"]["scenes"][1]["id"] == "S02"
    assert output["nodes"]["legacy-script"]["value"]["scenes"][1]["dialogue"] == [{"character": "林夏", "line": "门打开了"}]
    assert output["nodes"]["legacy-storyboard"]["status"] == "ready"
    assert api.route("POST", "/v1/workflow", {**workflow, "boardId": "another-board", "episode": "E01"})[0] == 400


def test_cross_episode_continuity_reuses_assets_and_keeps_changes_local(tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    root = tmp_path / "media"
    root.mkdir()
    fixture = tmp_path / "render.png"
    Image.new("RGB", (160, 90), "navy").save(fixture)
    rendered = []

    def render(request):
        rendered.append(request)
        return fixture

    def run(episode, heading, text, series="shared"):
        request = {"shotMode": "storyboard", "episodeId": episode, "style": "冷色写实",
                   "script": f"[场1] {heading}\n[道具] 黄铜罗盘\n{text}",
                   "products": ["script.final", "character.anchor_set", "scene.image", "prop.image", "shot.image"]}
        initial = build_engine_plan(request)
        _, first = engine_workflow({"plan": request, "confirmedHash": initial["hash"]})

        def execute(config):
            return execute_node_workflow(config, media_root=root, render_image=render, series_dir=tmp_path / series)

        actual = execute(first)["nodes"][f"shot.list:{episode}"]
        assert actual["status"] == "ready", actual
        assert actual["value"]["shots"]
        expanded = reconcile_storyboard(request, initial, actual)
        _, workflow = engine_workflow({"plan": expanded["request"], "confirmedHash": expanded["plan"]["hash"]})
        output = execute(workflow)["nodes"]
        assert all(result["status"] == "ready" for result in output.values()), output
        return {kind: [row["value"] for row in output.values() if row.get("type") == kind] for kind in
                ("character.anchor_set", "scene.image", "prop.image", "shot.image")}

    with ThreadPoolExecutor(2) as pool:
        shared = [pool.submit(run, episode, "灯塔观景台 · 入夜", "@林夏 打开黄铜罗盘。") for episode in ("E01", "E02")]
        first, second = (future.result() for future in shared)
    for kind in ("character.anchor_set", "scene.image", "prop.image"):
        assert len(first[kind]) == len(second[kind]) == 1
        assert first[kind][0]["image"] == second[kind][0]["image"]
    assert first["scene.image"][0]["scene"]["sceneId"] == "SC-E01-001"
    assert second["scene.image"][0]["scene"]["sceneId"] == "SC-E02-001"
    assert second["prop.image"][0]["prop"]["name"] == "黄铜罗盘"

    before = len(rendered)
    changed = run("E03", "灯塔观景台 · 清晨", "[换装] @林夏 红色雨衣。\n@林夏 打开黄铜罗盘。")
    assert changed["character.anchor_set"][0]["image"] != first["character.anchor_set"][0]["image"]
    assert changed["scene.image"][0]["image"] != first["scene.image"][0]["image"]
    assert changed["prop.image"][0]["image"] == first["prop.image"][0]["image"]
    variant_requests = [req for req in rendered[before:] if req.get("referenceImages")]
    assert any("红色雨衣" in req["prompt"] and "鼻唇体积" in req["prompt"] and req["referenceImages"] == [
        first["character.anchor_set"][0]["image"].rsplit("/", 1)[-1]] for req in variant_requests)
    assert any("清晨" in req["prompt"] and req["referenceImages"] == [
        first["scene.image"][0]["primaryImage"].rsplit("/", 1)[-1]] for req in variant_requests)
    assert any("红色雨衣" in req["prompt"] and req.get("linkedReferenceImages") for req in rendered[before:])

    alternate = run("E04", "灯塔内部楼梯 · 入夜", "@林夏 打开黄铜罗盘。")
    assert alternate["scene.image"][0]["image"] != first["scene.image"][0]["image"]
    assert alternate["character.anchor_set"][0]["image"] == first["character.anchor_set"][0]["image"]
    isolated = run("E01", "灯塔观景台 · 入夜", "@林夏 打开黄铜罗盘。", series="other")
    assert isolated["scene.image"][0]["image"] != first["scene.image"][0]["image"]


def test_series_asset_archive_preserves_output_and_removal(blender_extension, tmp_path, monkeypatch):
    root = tmp_path / "outputs"
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(root))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT", str(root))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    series = "3af18803-0000-4111-8000-000000000001"
    library = f"/v1/series-assets/{series}"
    request = {"episodeId": "E02", "script": "[场1] 站台\n林夏停下脚步。", "products": ["script.final"]}
    plan = build_engine_plan(request)
    response, started = api.route("POST", "/v1/engine-workflow", {
        "plan": request, "confirmedHash": plan["hash"], "seriesKey": series,
    })
    assert response == 202
    run = api.runs.get(started["runId"])
    deadline = monotonic() + 5
    while run.state in ("pending", "running"):
        assert monotonic() < deadline
        sleep(.02)
    assert run.state == "succeeded", run.as_dict()
    assert run.as_dict()["activeNodeId"] is None
    # 非资产图（剧本/镜头/白模等）不再自动进资产库。
    assert api.route("GET", library, {})[1]["assets"] == []
    script_value = run.result["nodes"]["script.final:E02"]["value"]
    assert api.route("POST", "/v1/series-assets", {"seriesKey": series, "episode": "E02", "entries": [
        {"type": "script.final", "title": "终稿剧本", "value": script_value},
    ]})[0] == 200
    doc, = api.route("GET", library, {})[1]["assets"]
    assert (doc["type"], doc["kind"], doc["episode"]) == ("script.final", "document", "E02")
    assert api.route("GET", f"{library}/{doc['id']}", {})[1]["value"] == script_value

    media = root / "_workflow_media"
    media.mkdir(exist_ok=True)
    image = "1" * 32 + ".png"
    video = "2" * 32 + ".mp4"
    audio = "3" * 32 + ".wav"
    for name in (image, video, audio):
        (media / name).write_bytes(b"fixture")
    value = {kind: "/v1/workflow-media/" + name for kind, name in zip(("image", "video", "audio"), (image, video, audio))}
    archive = {"seriesKey": series, "episode": "E01", "entries": [
        {"type": "previs.preview", "title": "预演", "value": value},
    ]}
    assert api.route("POST", "/v1/series-assets", archive)[0] == 200
    rows = api.route("GET", library, {})[1]["assets"]
    assert {row["kind"] for row in rows} == {"image", "video", "audio", "document"}
    video_asset = next(row for row in rows if row["kind"] == "video")
    assert video_asset["poster"] == value["image"]
    assert api.route("POST", "/v1/series-assets", {"seriesKey": series, "removeId": video_asset["id"]})[0] == 200
    assert api.route("POST", "/v1/series-assets", archive)[0] == 200
    assert {row["kind"] for row in ApiServer().route("GET", library, {})[1]["assets"]} == {"image", "audio", "document"}
    assert api.route("GET", value["video"], {}) == (200, b"fixture")

    saved = api.route("POST", "/v1/series-characters", {
        "seriesKey": series, "episode": "E01", "image": image, "sheet": {"name": "林夏"},
    })[1]["asset"]
    assert api.route("GET", library, {})[1]["characters"] == [saved]
    assert api.route("POST", "/v1/series-assets", {"seriesKey": series, "removeId": saved["id"]})[0] == 200
    assert api.route("GET", library, {})[1]["characters"] == []
    assert api.route("GET", f"/v1/series-characters/{series}/references", {})[1]["assets"][0]["id"] == saved["id"]

    def create_project(body, output_root):
        project = output_root / "fixture" / "shot.blend"
        project.parent.mkdir(parents=True)
        project.write_bytes(b"editable project")
        return {"path": str(project), "opened": True}

    monkeypatch.setattr("little_crew.runtime.workflow_previs.create_and_open_project", create_project)
    assert api.route("POST", "/v1/previs/project", {"seriesKey": series, "episode": "E02"})[0] == 200
    # 白模工程属于画布产物，不自动进共享资产库。
    assert not any(row.get("format") == "blend" for row in api.route("GET", library, {})[1]["assets"])


def test_storyboard_drives_canvas_expansion_and_reuses_an_existing_shot(film_extension, tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    picture = tmp_path / "fixture.png"
    Image.new("RGB", (64, 64), "teal").save(picture)
    rendered = []

    def render(body, *, backend):
        rendered.append(body["prompt"])
        return picture

    monkeypatch.setattr(api, "_workflow_image", render)
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: Backend(
        BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture"))
    base = {"script": "[场1] 站台\n@林夏 等车。她看了一眼站牌。", "episodeId": "E11",
            "shotMode": "storyboard", "products": ["episode.master"]}
    initial = build_engine_plan(base)
    assert initial["awaitingStoryboard"] and initial["shotCount"] == 0
    assert not any(node["scope"] == "shot" for node in initial["nodes"])

    def run(request, plan, **extra):
        status, started = api.route("POST", "/v1/engine-workflow",
                                    {"plan": request, "confirmedHash": plan["hash"], **extra})
        assert status == 202, started
        record = api.runs.get(started["runId"])
        deadline = monotonic() + 6
        while record.state == "pending" or record.state == "running":
            assert monotonic() < deadline
            sleep(.02)
        assert record.state == "succeeded", record.as_dict()
        return record.result

    first = run(base, initial)
    expanded = first["replan"]
    assert expanded["plan"]["shotCount"] == 2
    assert not rendered
    shotlist = next(node for node in expanded["plan"]["nodes"] if node["artifact"] == "shot.list")
    existing = next(node for node in expanded["plan"]["nodes"] if node["artifact"] == "shot.image")
    edit = {existing["id"]: {"prompt": "keep this prompt"}}
    frame = run(expanded["request"], expanded["plan"], target=existing["id"], edits=edit)
    assert frame["nodes"][existing["id"]]["status"] == "ready"
    assert len(rendered) == 1

    original = node_workflow_roles._apply_local_shot_context

    def insert(shots, role, sheets):
        listing = original(shots, role, sheets)
        new = replace(listing.shots[0], shot_id="SH-E11-inserted", description="插入的新镜头")
        return replace(listing, shots=(new, *listing.shots), total_seconds=listing.total_seconds + new.duration_sec)

    monkeypatch.setattr(node_workflow_roles, "_apply_local_shot_context", insert)
    updated = run(expanded["request"], expanded["plan"], target=shotlist["id"], force=True, downstream=True, edits=edit)
    next_plan = updated["replan"]
    assert next_plan["plan"]["shotCount"] == 3
    assert existing["id"] not in updated["nodes"], "新增节点等待下一次运行确认"
    by_id = {node["id"]: node for node in next_plan["plan"]["nodes"]}
    assert by_id[existing["id"]]["params"]["shotNumber"] == 2
    master = next(node for node in by_id.values() if node["artifact"] == "episode.master")
    assert [by_id[node]["params"]["shotNumber"] for node in master["inputs"] if by_id[node]["artifact"] == "shot.video"] == [1, 2, 3]
    reused = run(next_plan["request"], next_plan["plan"], target=existing["id"], edits=edit)
    assert reused["nodes"][existing["id"]]["cacheHit"] is True
    assert reused["nodes"][existing["id"]]["value"]["shotNumber"] == 2
    assert len(rendered) == 1


@pytest.mark.requires_ffmpeg
def test_storyboard_pace_changes_framing_without_setting_clip_duration(tmp_path):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg needed to check clip durations")
    picture = tmp_path / "frame.png"
    Image.new("RGB", (64, 64), "teal").save(picture)
    media = tmp_path / "media"
    runtime = {"media_root": media, "cache_dir": tmp_path / "cache", "render_image": lambda _: picture}
    request = {"script": "[场1] 站台\n@林夏 等车。她看了一眼站牌。", "episodeId": "E11",
               "shotMode": "storyboard", "products": ["shot.video"]}
    hashes = set()
    timings = []
    framing = set()
    for pace in ("fast", "steady", "slow"):
        request = {**request, "pace": pace}
        plan = build_engine_plan(request)
        assert plan["awaitingStoryboard"]
        hashes.add(plan["hash"])
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"]})
        listing = execute_node_workflow(workflow, **runtime)["nodes"]["shot.list:E11"]
        shots = listing["value"]["shots"]
        timings.append([shot["durationSec"] for shot in shots])
        framing.add(tuple((shot["shotSize"], shot["cameraMovement"]) for shot in shots))
        assert shots[0]["durationSec"] != shots[1]["durationSec"]
        expanded = reconcile_storyboard(request, plan, listing)
        target = next(node["id"] for node in expanded["plan"]["nodes"] if node["artifact"] == "shot.video")
        _, workflow = engine_workflow({"plan": expanded["request"], "confirmedHash": expanded["plan"]["hash"],
                                       "target": target, "edits": {target: {"seconds": 1, "fps": 12}}})
        clip = execute_node_workflow(workflow, **runtime)["nodes"][target]["value"]
        assert clip["seconds"] == shots[0]["durationSec"]
        assert clip["fps"] == 24
        assert (media / clip["video"].rsplit("/", 1)[1]).stat().st_size > 0
    assert len(hashes) == 3
    assert timings[0] == timings[1] == timings[2]
    assert len(framing) == 3


def test_revised_script_hides_previous_shots_until_reconciled(tmp_path):
    request = {"script": "[场1] 站台\n@林夏 等车。她看了一眼站牌。", "episodeId": "E11",
               "shotMode": "storyboard", "products": ["shot.video"]}

    def replan(request, plan):
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"]})
        listing = execute_node_workflow(workflow, media_root=tmp_path / "media", cache_dir=tmp_path / "cache")
        return reconcile_storyboard(request, plan, listing["nodes"]["shot.list:E11"])

    original = replan(request, build_engine_plan(request))
    first, removed = original["plan"]["shotLayout"]
    frame = next(node["id"] for node in original["plan"]["nodes"]
                 if node["artifact"] == "shot.image" and node["shotIdentity"] == first)
    position = {"x": 50, "y": 50}
    link = {"from": frame, "to": "shot.video:manual-keep"}
    old_request = {**original["request"], "additions": [
        {"id": "keep", "artifact": "shot.video", "shotNumber": 1, "position": position},
        {"id": "drop", "artifact": "shot.video", "shotNumber": 2, "position": position},
    ], "links": [link]}
    assert build_engine_plan(old_request)["shotCount"] == 2
    assert build_engine_plan({**old_request, "pace": "slow"})["awaitingStoryboard"]

    revised = {**old_request, "script": "[场1] 站台\n@林夏 等车。列车开走了。她走向出口。"}
    pending = build_engine_plan(revised)
    assert pending["awaitingStoryboard"] and pending["shotCount"] == 0
    assert pending["shotLayout"] == []
    assert not any(node["scope"] == "shot" for node in pending["nodes"])

    updated = replan(revised, pending)
    assert updated["plan"]["shotCount"] == 3
    assert updated["plan"]["shotLayout"][0]["id"] == first["id"]
    assert removed["id"] not in {row["id"] for row in updated["plan"]["shotLayout"]}
    assert updated["request"]["shotLayoutBasis"] == pending["storyboardBasis"]
    assert [node["id"] for node in updated["request"]["additions"]] == ["keep"]
    assert updated["request"]["links"] == [link]


def test_storyboard_mode_expands_over_32_shots(tmp_path):
    request = {"script": "[场1] 站台\n" + "。".join(f"第 {i + 1} 个动作" for i in range(40)),
               "episodeId": "E11", "shotMode": "storyboard"}
    plan = build_engine_plan(request)
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"]})
    results = execute_node_workflow(workflow, media_root=tmp_path / "media", cache_dir=tmp_path / "cache")["nodes"]
    expanded = reconcile_storyboard(request, plan, results["shot.list:E11"])["plan"]
    assert expanded["shotCount"] == 40
    assert sum(node["artifact"] == "shot.image" for node in expanded["nodes"]) == 40
    assert sum(node["artifact"] == "shot.video" for node in expanded["nodes"]) == 40


@pytest.mark.parametrize("registered", [False, True])
def test_engine_uses_selected_image_model_and_parameters(tmp_path, monkeypatch, registered):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    service = "a" * 32
    model = "b" * 32
    selected = f"http-image:{service}:{model}"
    if registered:
        selected = "registry-image:selected"
        spec = ModelSpec("selected", "Registered image model", TaskKind.IMAGE_T2I, (Backend(
            BackendKind.HTTP, endpoint="https://api.example.test", path="/v1/images/generations",
            api_key_env="TEST_IMAGE_KEY", artifact_kind="image",
            body_template='{"model":"{model}","size":"{size}","prompt":"{prompt}"}',
            allowed_agents=("render",),
        ),))
        monkeypatch.setenv("TEST_IMAGE_KEY", "fixture-credential")
        monkeypatch.setattr("little_crew.runtime.canvas_models.build_default_registry", lambda: ModelRegistry([spec]))
        assert api.route("GET", "/v1/crew", {})[1]["canvasImageModels"] == [{
            "id": selected, "title": spec.display_name, "configured": True,
            "provider": "其他服务", "menuTitle": spec.display_name,
            "roles": ["scene_designer", "prop_designer", "first_frame_designer", "post_production", "camera_operator", "cover_designer"],
        }]
        from little_crew.runtime.canvas_models import registered_image_backend

        with pytest.raises(ValueError, match="未授权"):
            registered_image_backend(selected, "character_designer")
    picture = tmp_path / "outputs" / "_canvas_images" / ("c" * 32 + ".png")
    picture.parent.mkdir(parents=True)
    Image.new("RGB", (64, 64), "teal").save(picture)
    calls = []

    from little_crew.models.http_image import local_image_backend

    def backend(service_id="", model_id=""):
        if not service_id:
            return local_image_backend(service_id, model_id)
        assert (service_id, model_id) == (service, model)
        return Backend(BackendKind.HTTP, endpoint="http://127.0.0.1:8101", request_model="selected")

    def shot(body, *, backend, render):
        calls.append((body, backend, render))
        return {"image": "/v1/canvas-images/" + picture.name}

    monkeypatch.setattr("little_crew.models.http_image.local_image_backend", backend)
    monkeypatch.setattr(api.handlers, "shot", shot)
    request = {"script": "[场1] 站台\n@林夏 等车。", "episodeId": "E07", "products": ["scene.image"]}
    _, plan = api.route("POST", "/v1/engine-plan", request)
    target = next(node["id"] for node in plan["nodes"] if node["artifact"] == "scene.image")
    edit = {"imageService": selected, "prompt": "close up", "width": 896, "height": 512,
            "steps": 12, "seed": 41, "negativePrompt": "noise"}
    payload = {"plan": request, "confirmedHash": plan["hash"], "target": target, "edits": {target: edit}}
    assert api.route("POST", "/v1/engine-workflow", {**payload, "edits": {target: {**edit, "width": 0}}})[0] == 400
    if registered:
        assert api.route("POST", "/v1/engine-workflow", payload)[0] == 400
        assert not calls
        payload["confirmModelUse"] = True
    status, started = api.route("POST", "/v1/engine-workflow", payload)
    assert status == 202
    deadline = monotonic() + 5
    while monotonic() < deadline:
        _, run = api.route("GET", "/v1/runs/" + started["runId"], {})
        if run["state"] not in {"pending", "running"}:
            break
        sleep(0.02)
    result = run["result"]["nodes"][target]
    assert result["status"] == "ready", result
    assert result["evidence"]["model"] == "selected"
    (body, selected_backend, render), = calls
    assert render and selected_backend.request_model == "selected"
    if registered:
        assert body["role"] == "scene_designer" and selected_backend.endpoint == "https://api.example.test"
        assert result["costCny"] is None
    assert body["model"] == selected and body["prompt"].endswith("close up")
    assert {key: body[key] for key in ("width", "height", "steps", "seed", "negativePrompt")} == {
        key: edit[key] for key in ("width", "height", "steps", "seed", "negativePrompt")
    }


def test_character_and_post_design_use_the_selected_text_model(monkeypatch):
    chosen = []

    def client(role, settings):
        assert settings["model"] == "test-llm"
        chosen.append(role)

        class Client:
            def chat_json(self, prompt):
                if role == "character_designer":
                    assert "林夏" in prompt
                    return {"designs": [{"name": "林夏", "appearance": "深灰风衣，短发"}]}
                return {"gainDb": -18, "colorNote": "保留雨夜冷色"}

        return Client()

    monkeypatch.setattr(node_workflow_roles, "workflow_role_client", client)
    monkeypatch.setattr("little_crew.runtime.role_overrides.model_choices", lambda: [
        {"id": "test-llm", "configured": True},
    ])
    request = {"script": "[场1] 站台\n@林夏 等车。", "shotCount": 2,
               "products": ["character.sheet", "post.plan"]}
    plan = build_engine_plan(request)
    character = next(node["id"] for node in plan["nodes"] if node["artifact"] == "character.sheet")
    post = next(node["id"] for node in plan["nodes"] if node["artifact"] == "post.plan")
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "confirmModelUse": True,
                                   "edits": {character: {"model": "test-llm"}, post: {"model": "test-llm"}}})
    result = execute_node_workflow(workflow)["nodes"]
    assert chosen == ["character_designer", "post_production"]
    assert result[character]["value"]["sheets"][0]["promptFragment"] == "深灰风衣，短发"
    assert result[post]["value"]["bgm"]["gainDb"] == -18


@pytest.mark.requires_ffmpeg
def test_selected_video_and_voice_models_reach_their_adapters(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_H3_URL", "http://127.0.0.1:1")
    if not find_ffmpeg():
        pytest.skip("FFmpeg needed to publish the media")
    picture = tmp_path / "frame.png"
    Image.new("RGB", (64, 64), "teal").save(picture)
    video_calls = []
    voice_calls = []
    original_render = node_workflow_roles.render

    def render(image, output, *, backend, prompt, **options):
        video_calls.append((backend, prompt, options))
        return original_render(image, output, **options)

    def speak(text, output, *, voice="", **_):
        voice_calls.append((text, voice))
        with wave.open(str(output), "wb") as wav:
            wav.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
            wav.writeframes(b"\x00\x00" * 2400)
        return {"ok": True, "seconds": 0.1}

    monkeypatch.setattr(node_workflow_roles, "render", render)
    monkeypatch.setattr("little_crew.runtime.canvas_models.canvas_tts", lambda: speak)
    request = {"manual": True, "additions": [
        {"artifact": "shot.video", "id": "video", "position": {"x": 0, "y": 0}, "shotNumber": 1},
        {"artifact": "shot.voice", "id": "voice", "position": {"x": 0, "y": 200}},
    ]}
    plan = build_engine_plan(request)
    body = {"plan": request, "confirmedHash": plan["hash"], "edits": {
        "shot.video:manual-video": {"inputMode": "manual", "sourceText": "人物缓慢转身",
                                    "videoModel": "h3", "videoResolution": "720p"},
        "shot.voice:manual-voice": {"inputMode": "manual", "sourceText": "林夏：我回来了", "voiceModel": "tts-http", "voice": "Cherry"},
    }}
    with pytest.raises(ValueError, match="确认"):
        engine_workflow(body)
    _, workflow = engine_workflow({**body, "confirmModelUse": True})
    nodes = execute_node_workflow(workflow, media_root=tmp_path, render_image=lambda _: picture)["nodes"]
    assert all(result["status"] == "ready" for result in nodes.values()), nodes
    assert video_calls[0][0] == "h3" and "人物缓慢转身" in video_calls[0][1]
    assert video_calls[0][2]["size"] == (1280, 720) and video_calls[0][2]["export_h3"] is True
    assert video_calls[0][2]["fps"] == 24
    assert voice_calls == [("我回来了", "Cherry")]


@pytest.mark.parametrize(("operation", "stage"), [
    ("ticket", "申请参考素材上传凭证"), ("upload", "上传参考素材"), ("submit", "提交视频任务"),
    ("poll", "查询视频任务 fixture-task"), ("download", "下载视频任务 fixture-task 的产物"),
])
def test_88api_403_identifies_the_failed_video_step_without_exposing_credentials(tmp_path, monkeypatch, operation, stage):
    from urllib.error import HTTPError

    from little_crew.runtime import video_88api

    origin = "https://api.88api.ai"
    reference = "https://assets.88api.ai/media/reference/input.png"
    asset = "https://assets.88api.ai/media/result/fixture.mp4"
    key, token = "fixture-88api-key", "fixture-upload-token"
    paths = {"/v1/media/uploads": "ticket", "/media/reference/input.png": "upload", "/v1/videos": "submit",
             "/v1/videos/fixture-task": "poll", "/media/result/fixture.mp4": "download"}
    responses = {
        "ticket": {"headers": {"X-Media-Upload-Token": token, "Content-Type": "image/png"}, "method": "PUT", "upload_url": reference},
        "upload": {"url": reference}, "submit": {"id": "fixture-task"}, "poll": {"status": "completed", "video_url": asset},
    }

    def open_fixture(request, timeout):
        step = paths[request.selector]
        if step == operation:
            scoped_token = token if step == "upload" else ""
            error = {"error": {"message": f"令牌无权访问模型 {key} {scoped_token} {asset}?private=1"}}
            raise HTTPError(request.full_url, 403, "Forbidden", {"x-request-id": "request-403"},
                            BytesIO(json.dumps(error).encode()))
        return BytesIO(json.dumps(responses[step]).encode())

    monkeypatch.setattr(video_88api, "_open", open_fixture)
    monkeypatch.setattr(video_88api.time, "sleep", lambda _: None)
    image = tmp_path / "source.png"
    Image.new("RGB", (32, 32)).save(image)
    with pytest.raises(ValueError) as failure:
        video_88api.render_video(tmp_path, "unused", origin=origin, key=key, model="doubao-seedance-2.0",
                                 prompt="镜头描述", seconds=4, size=(854, 480), fps=24, images=(image,), node_id="fixture")
    message = str(failure.value)
    assert f"{stage}失败（HTTP 403）" in message
    assert "令牌无权访问模型" in message and "request-403" in message
    assert all(secret not in message for secret in (key, token, asset))
    assert bool(list((tmp_path / "_88api_jobs").glob("*.txt"))) == (operation in {"poll", "download"})


def test_88api_does_not_resubmit_when_the_first_response_is_lost(tmp_path, monkeypatch):
    from little_crew.runtime import video_88api

    calls = []

    def lost_response(origin, path, key, body):
        calls.append(path)
        raise TimeoutError("fixture response lost")

    monkeypatch.setattr(video_88api, "_json_request", lost_response)
    args = dict(origin="https://api.88api.ai", key="fixture", model="doubao-seedance-2.0", prompt="静态测试",
                seconds=4, size=(640, 360), fps=24, node_id="fixture-node")
    with pytest.raises(ValueError, match="传输失败"):
        video_88api.render_video(tmp_path, "unused", **args)
    with pytest.raises(ValueError, match="核对供应商记录"):
        video_88api.render_video(tmp_path, "unused", **args)
    assert calls == ["/v1/videos"]


def test_88api_retries_an_incomplete_download_without_submitting_again(tmp_path, monkeypatch):
    from little_crew.runtime import video_88api

    asset = "https://assets.88api.net/media/task-videos/example.mp4"
    calls = []

    class VideoResponse(BytesIO):
        length = 5

    def open_fixture(request, timeout):
        calls.append((request.get_method(), request.selector))
        if request.selector == "/v1/videos":
            return BytesIO(b'{"id":"existing-task"}')
        if request.selector == "/v1/videos/existing-task":
            return BytesIO(json.dumps({"status": "completed", "url": asset}).encode())
        return VideoResponse(b"part" if calls.count(("GET", "/media/task-videos/example.mp4")) == 1 else b"whole")

    def transcode(_, args):
        assert Path(args[args.index("-i") + 1]).read_bytes() == b"whole"
        Path(args[-1]).write_bytes(b"video")

    monkeypatch.setattr(video_88api, "_open", open_fixture)
    monkeypatch.setattr(video_88api.time, "sleep", lambda _: None)
    monkeypatch.setattr(video_88api, "ffmpeg_run", transcode)
    output = video_88api.render_video(tmp_path, "unused", origin="https://api.88api.net", key="fixture",
                                     model="doubao-seedance-2.0", prompt="镜头描述", seconds=4,
                                     size=(640, 360), fps=24, node_id="fixture")
    assert output.startswith("/v1/workflow-media/")
    assert calls.count(("POST", "/v1/videos")) == 1
    assert calls.count(("GET", "/media/task-videos/example.mp4")) == 2
    assert not list((tmp_path / "_88api_jobs").glob("*.txt"))


@pytest.mark.parametrize("origin,ticket_path,asset_host", [
    ("https://api.88api.ai", "https://assets.88api.net/media/reference/input.png", "assets.88api.net"),
    ("https://api.88api.ai", "/media/reference/input.png", "assets.88api.ai"),
    ("https://api.88api.net", "/media/reference/input.png", "assets.88api.net"),
    ("https://us.88api.net", "/media/reference/input.png", "assets.88api.net"),
])
def test_88api_upload_preserves_official_media_hosts_and_scopes_credentials(tmp_path, monkeypatch,
                                                                            origin, ticket_path, asset_host):
    from little_crew.models.providers_builtin import api_88_origin
    from little_crew.runtime import video_88api

    assert api_88_origin(origin + "/v1") == origin
    assert api_88_origin("https://88api.net") == "https://api.88api.net"
    calls = []
    media_id = "/media/reference/input.png"
    key, token = "fixture-bearer", "fixture-upload-token"
    image = tmp_path / "reference.png"
    image.write_bytes(b"fixture-image")

    def mock_open(request, timeout):
        calls.append(request.full_url)
        if request.full_url == origin + "/v1/media/uploads":
            assert request.get_header("Authorization") == f"Bearer {key}"
            return BytesIO(json.dumps({
                "upload_url": ticket_path, "url": media_id, "method": "PUT",
                "headers": {"Content-Type": "image/png", "X-Media-Upload-Token": token},
            }).encode())
        assert request.get_method() == "PUT"
        assert request.get_header("Authorization") is None
        assert request.get_header("X-media-upload-token") == token
        assert request.data.read() == b"fixture-image"
        return BytesIO(json.dumps({"url": media_id}).encode())

    monkeypatch.setattr(video_88api, "_open", mock_open)
    asset = "https://" + asset_host + media_id
    assert video_88api._upload(origin, key, image) == asset
    assert calls == [origin + "/v1/media/uploads", asset]
    with pytest.raises(ValueError, match="未受支持"):
        video_88api._media_url("https://assets.88api.net.invalid" + media_id, stage="上传凭证")


@pytest.mark.requires_ffmpeg
def test_saved_88api_models_refresh_and_execute_video_modes(tmp_path, monkeypatch):
    from little_crew.models.custom_providers import load_custom_providers
    from little_crew.runtime import video_88api

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg needed to export mocked cloud video")
    monkeypatch.setenv("LITTLE_CREW_PROVIDERS_FILE", str(tmp_path / "providers.json"))
    api = ApiServer()

    def choices():
        return {row["id"]: row for row in api.route("GET", "/v1/crew", {})[1]["canvasMediaModels"]["videoModel"]}

    assert set(choices()) == {"h3"}
    provider = {"id": "88api", "displayName": "88api", "baseUrl": "https://api.88api.ai/v1",
                "protocol": "anthropic.messages", "apiKeyEnv": "TEST_88API_API_KEY", "models": [
        {"id": model, "task": "video.t2v", "capability": {"video_modes": ["video.i2v", "video.r2v"]}}
        for model in video_88api.PROFILES
    ]}
    status, settings = api.route("POST", "/v1/providers", {"provider": provider})
    assert status == 200, settings
    monkeypatch.setenv("TEST_88API_API_KEY", "test-video-key")
    options = choices()
    assert len(options) == 7
    assert options["registry-video:minimax-h3"]["videoModes"] == ["video.t2v", "video.i2v"]
    assert options["registry-video:doubao-seedance-2.0"]["provider"] == "88api"
    assert all(options["registry-video:" + name]["nativeAudio"] for name in video_88api.API_88_AUDIO_MODELS)
    assert options["registry-video:magi-2"]["nativeAudio"] is False
    assert all(row["configured"] for key, row in options.items() if key != "h3")

    monkeypatch.setattr("little_crew.api.provider_settings._fetch", lambda url, headers: (
        {"data": [{"id": "minimax-h3"}]} if (url, headers.get("Authorization")) == (
            "https://api.88api.ai/v1/models", "Bearer test-video-key") else {}
    ))
    _, detected = api.route("POST", "/v1/providers/models", provider)
    assert detected["details"]["minimax-h3"]["videoModes"] == ["video.t2v", "video.i2v"]
    _, detected_openai = api.route("POST", "/v1/providers/models", {
        **provider, "baseUrl": "https://88api.ai", "protocol": "openai.chat"})
    assert detected_openai == detected
    openai_provider = {**provider, "id": "88api-chat", "baseUrl": "https://88api.ai", "protocol": "openai.chat",
                       "models": [{"id": "gpt-fixture", "task": "text"}]}
    assert api.route("POST", "/v1/providers", {"provider": openai_provider})[0] == 200
    chat = next(model for model in load_custom_providers()[0] if model.model_id == "gpt-fixture").backends[0]
    assert chat.endpoint + chat.path == "https://api.88api.ai/v1/chat/completions"

    media = tmp_path / "media"
    media.mkdir()
    image = media / ("a" * 32 + ".png")
    second_image = media / ("c" * 32 + ".png")
    source = media / ("b" * 32 + ".mp4")
    Image.new("RGB", (64, 64), "teal").save(image)
    Image.new("RGB", (64, 64), "orange").save(second_image)
    ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "color=blue:s=96x64:d=0.5", "-f", "lavfi", "-i", "sine=frequency=400",
                       "-c:v", "libx264", "-c:a", "aac", "-shortest", str(source)])

    submitted = []
    asset_root = "https://assets.88api.ai/media/"
    asset = asset_root + "result.mp4"
    signed_asset = "https://video.tos-cn-beijing.volces.com/video/fixture.mp4?signature=fixture"
    uploads = {asset_root + path.name: path.read_bytes() for path in (image, second_image, source)}
    remaining_download_failures = 3

    def mock_http(request, timeout):
        nonlocal remaining_download_failures
        url = request.full_url
        if url == "https://api.88api.ai/v1/media/uploads":
            assert request.get_header("Authorization") == "Bearer test-video-key"
            info = json.loads(request.data)
            upload_url = next(url for url, data in uploads.items() if
                              base64.urlsafe_b64encode(sha256(data).digest()).decode().rstrip("=") == info["sha256"])
            assert info["size"] == len(uploads[upload_url])
            relative = "/media/" + upload_url.rsplit("/", 1)[-1]
            return BytesIO(json.dumps({"url": relative, "upload_url": relative, "method": "PUT", "headers": {
                "X-Media-Upload-Token": "test-upload-token", "Content-Type": info["mime_type"]}}).encode())
        if url == "https://api.88api.ai/v1/videos" and request.get_method() == "POST":
            assert request.get_header("Authorization") == "Bearer test-video-key"
            submitted.append(json.loads(request.data))
            return BytesIO(b'{"id":"task-test"}')
        if url == "https://api.88api.ai/v1/videos/task-test" and request.get_method() == "GET":
            return BytesIO(json.dumps({"status": "completed", "video_url": "/media/result.mp4"}).encode())
        assert request.get_header("Authorization") is None
        if request.get_method() == "PUT":
            assert request.get_header("X-media-upload-token") == "test-upload-token"
            assert request.data.read() == uploads[url]
            assert len(uploads[url]) == int(request.get_header("Content-length"))
            return BytesIO(json.dumps({"url": url}).encode())
        if url == asset:
            from urllib.error import HTTPError

            raise HTTPError(url, 302, "fixture redirect", {"Location": signed_asset}, BytesIO())
        assert url == signed_asset
        if remaining_download_failures:
            remaining_download_failures -= 1
            raise OSError("fixture download interruption")
        return BytesIO(source.read_bytes())

    monkeypatch.setattr(video_88api, "_open", mock_http)
    monkeypatch.setattr(video_88api.time, "sleep", lambda _: None)
    request = {"manual": True, "additions": [
        {"artifact": "shot.video", "id": "video", "position": {"x": 0, "y": 0}, "shotNumber": 1},
    ]}
    target = "shot.video:manual-video"
    edit = {"videoModel": "registry-video:doubao-seedance-2.0", "sourceText": "雨中跟拍", "inputMode": "manual"}
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": target,
            "edits": {target: edit}}
    with pytest.raises(ValueError, match="确认"):
        engine_workflow(body)
    _, first_attempt = engine_workflow({**body, "confirmModelUse": True})
    first_result = execute_node_workflow(first_attempt, media_root=media)["nodes"][target]
    assert first_result["status"] == "failed" and len(submitted) == 1
    mixed = {"referenceImages": [image.name, second_image.name], "referenceVideo": source.name}
    for material in ({}, {"referenceImage": image.name}, {"referenceVideo": source.name}, mixed):
        _, workflow = engine_workflow({**body, "confirmModelUse": True, "edits": {target: {**edit, **material}}})
        results = execute_node_workflow(workflow, media_root=media, cache_dir=tmp_path / "cache")["nodes"]
        clip = results[target]
        assert clip["status"] == "ready", clip
        assert clip["costCny"] is None and clip["evidence"]["model"] == "doubao-seedance-2.0（88api）"
        assert clip["value"]["fps"] == 24 and clip["value"]["seconds"] == 4
    assert len(submitted) == 4
    assert all(call["generate_audio"] is True for call in submitted)
    assert all(call["duration"] == 4 and call["resolution"] == "480p" and "雨中跟拍" in call["prompt"] for call in submitted)
    assert "images" not in submitted[0] and "metadata" not in submitted[0] and "videos" not in submitted[0]
    assert submitted[1]["metadata"] == {"firstFrame": asset_root + image.name}
    assert submitted[2]["videos"] == [asset_root + source.name]
    assert submitted[3]["images"] == [asset_root + image.name, asset_root + second_image.name]
    assert submitted[3]["videos"] == [asset_root + source.name] and "metadata" not in submitted[3]
    from little_crew.runtime.generation_preview import generation_preview
    marker = dict(mode="action", startMs=7000, endMs=11000, beatMs=8500)
    selected = {**body, "confirmModelUse": True, "edits": {target: {**edit, **mixed, "motionReference": marker}}}
    prepared = generation_preview(selected)
    assert "只借动作" in prepared["references"][-1] and "原片 7–11 秒" in prepared["references"][-1]
    assert prepared["motionReference"]["targetSec"] == 1.5
    _, workflow = engine_workflow(selected)
    clip = execute_node_workflow(workflow, media_root=media, cache_dir=tmp_path / "cache")["nodes"][target]
    assert clip["status"] == "ready", clip
    assert len(submitted) == 5 and submitted[-1]["videos"] == [asset_root + source.name]
    assert submitted[-1]["prompt"] == prepared["prompt"]
    assert "片段 1.5 秒落点对应本镜 1.5 秒" in submitted[-1]["prompt"]
    with pytest.raises(ValueError, match="混合参考"):
        engine_workflow({**body, "edits": {target: {**edit, **mixed, "videoModel": "h3"}}})
    with pytest.raises(ValueError, match="不支持"):
        engine_workflow({**body, "confirmModelUse": True, "edits": {target: {
            **edit, "videoModel": "registry-video:minimax-h3", "referenceVideo": source.name}}})
    with pytest.raises(ValueError, match="混合参考"):
        engine_workflow({**body, "confirmModelUse": True, "edits": {target: {
            **edit, **mixed, "videoModel": "registry-video:minimax-h3"}}})

    linked_request = {**request, "additions": [*request["additions"],
                      {"artifact": "shot.image", "id": "frame", "position": {"x": -400, "y": 0}, "shotNumber": 1}]}
    linked_body = {**body, "plan": linked_request, "confirmedHash": build_engine_plan(linked_request)["hash"],
                   "confirmModelUse": True, "edits": {target: {**edit, "inputMode": "linked", "referenceVideo": source.name}}}
    _, linked = engine_workflow(linked_body)
    assert any(edge["label"] == "shot.image" and edge["to"] == target for edge in linked["edges"])

    text_body = {**linked_body, "edits": {target: {**edit, "inputMode": "linked", "videoInput": "text"}}}
    preview = {}
    _, text_workflow = engine_workflow(text_body, preview=preview)
    assert preview["scope"] == [target]
    assert not text_workflow["edges"]
    result = execute_node_workflow(text_workflow, media_root=media)["nodes"][target]
    assert result["status"] == "ready", result
    assert "images" not in submitted[-1] and "metadata" not in submitted[-1] and "videos" not in submitted[-1]
    with pytest.raises(ValueError, match="只接收文本"):
        engine_workflow({**text_body, "edits": {target: {**text_body["edits"][target], "referenceImage": image.name}}})

    scene_node = "scene.image:manual-location"
    direct_request = {**request, "additions": [*request["additions"],
                      {"artifact": "scene.image", "id": "location", "position": {"x": -400, "y": 0}}],
                      "links": [{"from": scene_node, "to": target}]}
    _, direct = engine_workflow({**body, "plan": direct_request,
        "confirmedHash": build_engine_plan(direct_request)["hash"], "reuseInputs": True,
        "confirmModelUse": True, "edits": {target: {**edit, "inputMode": "linked"},
                                          scene_node: {"referenceImages": [image.name], "adoptReference": True}}})
    direct_result = execute_node_workflow(direct, media_root=media, cache_dir=tmp_path / "cache")["nodes"][target]
    assert direct_result["status"] == "ready", direct_result
    assert submitted[-1]["images"] == [asset_root + image.name]
    assert "metadata" not in submitted[-1]
    assert api.route("POST", "/v1/providers", {"provider": {"id": "88api"}, "remove": True})[0] == 200
    assert set(choices()) == {"h3"}


@pytest.mark.requires_ffmpeg
def test_h3_output_preset_exports_4k_and_keeps_audio(tmp_path, monkeypatch):
    from little_crew.runtime import video_operator

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg needed for video export")

    def render_native(_image, output, **_options):
        ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "color=blue:s=96x128:d=0.25:r=24",
                            "-f", "lavfi", "-i", "sine=duration=0.25",
                            "-c:v", "libx264", "-c:a", "aac", str(output)])
        return {"ok": True, "backend": "h3"}

    monkeypatch.setattr(video_operator, "_render_h3", render_native)
    output = tmp_path / "export.mp4"
    result = video_operator.render(None, output, backend="h3", export_h3=True, ffmpeg=ffmpeg,
                                   duration=0.5, size=(3840, 2160))
    assert result["ok"] and result["seconds"] == 0.5
    still = tmp_path / "frame.png"
    ffmpeg_run(ffmpeg, ["-i", str(output), "-frames:v", "1", str(still)])
    with Image.open(still) as decoded:
        assert decoded.size == (3840, 2160)
    ffmpeg_run(ffmpeg, ["-i", str(output), "-map", "0:a:0", "-frames:a", "1", "-f", "null", "-"])


def test_engine_text_model_confirmation_applies_to_run_scope(monkeypatch):
    monkeypatch.setattr("little_crew.runtime.role_overrides.model_choices", lambda: [
        {"id": "test-text", "configured": True},
    ])
    request = {"script": "[场1] 站台\n@林夏 等车。", "episodeId": "E07", "products": ["shot.list"]}
    plan = build_engine_plan(request)
    target = "shot.list:E07"
    body = {"plan": request, "confirmedHash": plan["hash"], "target": target,
            "edits": {target: {"model": "test-text", "prompt": "close up", "temperature": 0.6}}}
    with pytest.raises(ValueError, match="确认本次运行"):
        engine_workflow(body)
    engine_workflow({**body, "target": "script.final:E07"})
    _, workflow = engine_workflow({**body, "confirmModelUse": True})
    assert next(node["params"] for node in workflow["nodes"] if node["id"] == target) == {
        **body["edits"][target], "reasoningEffort": "high",
    }


def test_engine_run_stops_before_the_next_node(tmp_path):
    request = {"script": "[场1] 站台\n@林夏 等车。", "episodeId": "E10", "products": ["shot.list"]}
    plan = build_engine_plan(request)
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"]})
    boundaries = iter([True, False])
    result = execute_node_workflow(workflow, media_root=tmp_path / "media", cache_dir=tmp_path / "cache",
                                  on_boundary=lambda: next(boundaries))
    assert result["ok"] is False
    assert list(result["nodes"]) == ["script.final:E10"]


def test_engine_publishes_layout_before_previs_node_finishes(blender_extension, tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    second_shot = Event()
    release = Event()
    normalize = node_workflow_roles.normalize_layout
    processed = 0

    def hold_second_shot(shot, data):
        nonlocal processed
        processed += 1
        if processed == 2:
            second_shot.set()
            if not release.wait(timeout=5):
                raise ValueError("test did not release the second shot")
        return normalize(shot, data)

    monkeypatch.setattr(node_workflow_roles, "normalize_layout", hold_second_shot)
    request = {"script": "[场1] 站台\n@林夏 等车。", "episodeId": "E07", "shotCount": 2,
               "products": ["previs.layouts"]}
    api = ApiServer()
    _, plan = api.route("POST", "/v1/engine-plan", request)
    status, started = api.route("POST", "/v1/engine-workflow", {"plan": request, "confirmedHash": plan["hash"]})
    assert status == 202
    run = api.runs.get(started["runId"])
    assert run is not None
    try:
        assert second_shot.wait(timeout=5)
        entries = [event["previs"] for event in run.events if "previs" in event]
        assert run.state == "running"
        assert [(event["nodeId"], event["nodeStatus"]) for event in run.events if "nodeStatus" in event][-1] == (
            "previs.layouts:E07", "running",
        )
        assert "previs.layouts:E07" not in run.result["nodes"]
        assert [(entry["nodeId"], entry["index"], entry["total"]) for entry in entries] == [("previs.layouts:E07", 1, 2)]
        assert entries[0]["layout"]["shot"]["lens_mm"]
    finally:
        release.set()
    deadline = monotonic() + 5
    while run.state == "running" and monotonic() < deadline:
        sleep(0.02)
    assert run.state == "succeeded"
    layouts = run.result["nodes"]["previs.layouts:E07"]["value"]
    assert [event["nodeStatus"] for event in run.events if event.get("nodeId") == "previs.layouts:E07"] == ["running", "ready"]
    assert [event["previs"]["layout"] for event in run.events if "previs" in event] == layouts


@pytest.mark.requires_ffmpeg
def test_engine_uploads_feed_image_and_video_execution(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    media_root = tmp_path / "outputs" / "_workflow_media"
    pixels = BytesIO()
    Image.new("RGB", (60, 40), "teal").save(pixels, "PNG")
    status, image = api.route("POST", "/v1/workflow-frames", {"image": base64.b64encode(pixels.getvalue()).decode()})
    assert status == 201
    image_id = image["frame"]

    backend = Backend(BackendKind.HTTP, body_template='{"prompt":"{prompt}","image":{reference_image}}')
    template = api.handlers.shot({"prompt": "match the picture", "referenceImage": image_id}, backend=backend)
    sent_image = template["body"]["image"]
    assert sent_image == "data:image/png;base64," + base64.b64encode((media_root / image_id).read_bytes()).decode()
    assert api.handlers.shot({"prompt": "without reference"}, backend=backend)["body"]["image"] is None
    pixels = BytesIO()
    Image.new("RGB", (60, 40), "red").save(pixels, "PNG")
    status, second = api.route("POST", "/v1/workflow-frames", {"image": base64.b64encode(pixels.getvalue()).decode()})
    assert status == 201
    second_image_id = second["frame"]
    multi = Backend(BackendKind.HTTP, body_template='{"prompt":"{prompt}","images":{reference_images}}')
    compiled = api.handlers.shot({"prompt": "combine references", "linkedReferenceImages": [image_id, second_image_id]}, backend=multi)
    assert compiled["body"]["images"] == ["data:image/png;base64," + base64.b64encode((media_root / name).read_bytes()).decode()
                                          for name in (image_id, second_image_id)]

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg needed for reference-video execution")
    source = tmp_path / "fixture.mp4"
    ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "color=blue:s=120x80:d=1", "-c:v", "libx264", str(source)])
    status, video = api.route("POST", "/v1/workflow-videos", {"video": base64.b64encode(source.read_bytes()).decode()})
    assert status == 201

    request = {"manual": True, "shotCount": 2, "additions": [
        {"id": "frame", "artifact": "shot.image", "shotNumber": 1, "position": {"x": 0, "y": 0}},
        {"id": "video", "artifact": "shot.video", "shotNumber": 1, "position": {"x": 400, "y": 0}},
    ]}
    plan = build_engine_plan(request)
    video_id = "shot.video:manual-video"
    assert any(edge["to"] == video_id for edge in plan["edges"])
    for kind, reference in (("referenceImage", image_id), ("referenceVideo", video["video"])):
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": video_id,
                                       "edits": {video_id: {kind: reference, "seconds": 3, "fps": 12,
                                                            "videoResolution": "1280x720"}}})
        assert not any(edge["to"] == video_id for edge in workflow["edges"])
        results = execute_node_workflow(workflow, media_root=media_root)["nodes"]
        clip = results[video_id]
        assert list(results) == [video_id]
        assert clip["status"] == "ready", clip
        assert clip["value"]["seconds"] == 4 and clip["value"]["fps"] == 24 and clip["value"]["shotNumber"] == 1
        output = media_root / clip["value"]["video"].rsplit("/", 1)[1]
        frame = tmp_path / "generated-frame.png"
        ffmpeg_run(ffmpeg, ["-i", str(output), "-ss", "0.5", "-frames:v", "1", str(frame)])
        with Image.open(frame) as decoded:
            assert decoded.size == (1280, 720)
            red, green, blue = decoded.getpixel((decoded.width // 2, decoded.height // 2))
        assert red < 20 and blue > 100
        assert (green > 100) == (kind == "referenceImage")




def test_workspace_folders_prepare_and_collect(tmp_path):
    from little_crew.runtime import workspace_folders

    root = tmp_path / "workspace"
    prepared = workspace_folders.prepare(root, "第一季", "E01")
    episode = tmp_path / "workspace" / "第一季" / "E01"
    assert (episode / "角色").is_dir() and (episode / "成片").is_dir()
    assert prepared["episode"] == str(episode)

    media = tmp_path / "media"
    media.mkdir()
    source = media / ("a" * 32 + ".png")
    source.write_bytes(b"fixture-image")
    result = workspace_folders.collect(root, "第一季", "E01", [{
        "type": "character.anchor_set", "title": "小红", "value": {"image": "/v1/workflow-media/" + source.name},
    }], media)
    digest = __import__("hashlib").sha256(b"fixture-image").hexdigest()[:16]
    target = episode / "角色" / ("小红-" + digest + ".png")
    assert target.is_file() and target.read_bytes() == b"fixture-image"
    assert result["files"] == [str(target)]

    renamed = workspace_folders.rename(root, "第一季", "第二季", "E01", "E02")
    moved = tmp_path / "workspace" / "第二季" / "E02"
    assert moved.is_dir() and (moved / "角色" / target.name).is_file()
    assert not (tmp_path / "workspace" / "第一季").exists()
    assert renamed["episode"] == str(moved)


def test_llm_script_scenes_include_index_and_scene_image_handles_legacy_draft(tmp_path, monkeypatch):
    from little_crew.agent.messages import ScriptDraft
    from little_crew.agent.orchestrator import CrewOrchestrator
    from little_crew.agent.protocol import Budget, CallEnvelope, CapabilityRegistry, LayerRuntime
    from little_crew.agent.roles.script_llm import ScreenwriterLlm
    from little_crew.runtime.node_workflow import _role

    class FakeClient:
        call_log = []

        def chat_json(self, *_args, **_kwargs):
            return {
                "title": "夜雨",
                "scenes": [{"scene_id": "S01", "heading": "站台", "characters": ["苏白粥"], "text": "@苏白粥 站在站台。"}],
            }

    writer = ScreenwriterLlm(client=FakeClient())
    res = writer(envelope=CallEnvelope(
        trace_id="t1", span_id="s1", parent_span_id=None, caller="test",
        callee="screenwriter", callee_kind="agent", capability="script.draft",
        payload={"source.novel": "站台故事", "episodeId": "E01"}, budget=Budget(), depth=0,
    ), runtime=LayerRuntime(CapabilityRegistry()))
    assert res.ok
    draft = res.output["script.draft"]
    assert draft.scenes[0]["index"] == 1
    assert draft.scenes[0]["id"] == "S01" and draft.scenes[0]["scene_id"] == "S01"

    # Legacy cached draft (missing "index" and "id") must also resolve scene=1 cleanly
    legacy_draft = ScriptDraft(
        frm="screenwriter", to="scene_designer", stage="script", episode_id="E01", title="夜雨",
        scenes=({"scene_id": "S01", "heading": "站台", "characters": ["苏白粥"], "text": "@苏白粥 等车"},),
    )
    media = tmp_path / "media"
    media.mkdir()
    sample = tmp_path / "scene.png"
    Image.new("RGB", (64, 64), "navy").save(sample)
    from little_crew.runtime.node_workflow_roles import RoleRun

    run = RoleRun(
        CrewOrchestrator(),
        {"id": "scene.image:scene-1", "output": "scene.image", "role": "scene_designer", "engine": "image",
         "episodeId": "E01", "scene": 1, "params": {}},
        {"script.final": legacy_draft,
         "scene.library": {"scenes": [{"sceneId": "S01", "space": "站台"}]}},
        media, None, lambda _req: sample,
    )
    value = _role(run, {"capability": "scene.design"})
    assert value["scene"]["sceneId"] == "S01"


def test_character_extraction_naming_and_preproduction_replan():
    from little_crew.agent.episode_showrunner import plan_episode_outline
    from little_crew.runtime.engine_canvas import build_engine_plan, reconcile_preproduction

    script = (
        "[场1] 夜景街道\n"
        "人物：苏白粥（女主）、顾沉\n"
        "旁白：「夜深了。」\n"
        "画面：霓虹闪烁\n"
        "主题：都市甜宠\n"
        "成片目标：60秒\n"
        "苏白粥（笑）：今晚去吃夜宵吧\n"
        "林夏：「好呀。」\n"
        "@陆离 站在路灯下。"
    )
    outline = plan_episode_outline(script, "E01", None)
    assert set(outline["characters"]) == {"苏白粥", "顾沉", "林夏", "陆离"}

    plan = build_engine_plan({
        "episodeId": "E01", "shotMode": "storyboard", "style": "", "pace": "steady",
        "products": ["script.final", "character.sheet", "character.anchor_set", "shot.list"],
        "script": "[场1] 站台\n她独自站在夜色中等待。",
    })
    assert plan["characters"] == []

    replan = reconcile_preproduction(
        {"episodeId": "E01", "shotMode": "storyboard", "style": "", "pace": "steady",
         "products": ["script.final", "character.sheet", "character.anchor_set", "shot.list"],
         "script": "[场1] 站台\n她独自站在夜色中等待。"},
        plan,
        character_sheet={"sheets": [{"name": "苏白粥", "promptFragment": "黑长直发、黑色大衣"}]},
    )
    assert replan is not None and replan["reason"] == "assets"
    anchor = next(n for n in replan["plan"]["nodes"] if n["artifact"] == "character.anchor_set")
    assert anchor["title"] == "角色参考图-苏白粥"
    assert anchor["params"]["title"] == "苏白粥"


def test_extract_json_repair_truncation_and_storyboard_single_scene_split():
    from little_crew.agent.llm import LLMError, extract_json
    from little_crew.agent.messages import ScriptDraft
    from little_crew.agent.orchestrator import CrewOrchestrator
    from little_crew.agent.protocol import Budget, CallEnvelope, CapabilityRegistry, LayerRuntime
    from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
    from little_crew.models.registry import build_default_registry

    assert extract_json('{"shots": [{"a": 1},]}') == {"shots": [{"a": 1}]}
    with pytest.raises(LLMError) as exc_info:
        extract_json('{"shots": [{"sceneId": "S01"')
    assert exc_info.value.kind == "output-limit"

    reg = build_default_registry()
    assert "{max_tokens}" in reg.get("deepseek-flash").backends[0].body_template_json
    assert "{max_tokens}" in reg.get("mimo-v2.6-flash").backends[0].body_template_json

    class SplitClient:
        def __init__(self):
            self.call_log = []
            self.calls = 0

        def chat_json(self, prompt, **_kwargs):
            self.calls += 1
            if "分段切镜" not in prompt:
                raise LLMError("bad-json", "截断")
            return {"shots": [{
                "sceneId": "S01", "shotSize": "medium", "cameraMovement": "static",
                "action": "stand", "durationSec": 4.0, "characters": ["苏白粥"], "description": "站立望向街角",
            }]}

    artist = StoryboardArtistLlm(client=SplitClient(), max_shots=12, strict_schema=False)
    long_text = "夜风吹过长街，苏白粥握紧围巾快步走过路灯下。" * 25
    draft = ScriptDraft(
        frm="screenwriter", to="storyboard_artist", stage="script", episode_id="E01", title="夜行",
        scenes=({"id": "S01", "scene_id": "S01", "index": 1, "heading": "长街", "characters": ["苏白粥"], "text": long_text},),
    )
    res = artist(envelope=CallEnvelope(
        trace_id="t2", span_id="s2", parent_span_id=None, caller="test",
        callee="storyboard_artist", callee_kind="agent", capability="shot.list",
        payload={"script.final": draft}, budget=Budget(), depth=0,
    ), runtime=LayerRuntime(CapabilityRegistry()))
    assert res.ok and len(res.output["shot.list"].shots) == 2


def test_split_episode_scripts_chapters_and_unmarked_long_prose():
    from little_crew.agent.episode_showrunner import split_episode_scripts

    chaptered = (
        "第一章 相遇\n@苏白粥 在咖啡店避雨，遇见了陌生人。\n"
        "第二章 重逢\n@顾沉 把伞递给她。\n"
        "第三章 告别\n列车鸣笛驶离站台。"
    )
    by_chapters = split_episode_scripts(chaptered)
    assert len(by_chapters) == 3 and by_chapters[0]["title"] == "相遇"

    prose = ("夜色安静，街灯拉长了两人的影子。苏白粥低头翻开旧笔记本，决定把当年没说出口的话写完。\n\n" * 400).strip()
    assert len(prose) > 12000
    auto_split = split_episode_scripts(prose)
    assert 2 <= len(auto_split) <= 30
    assert all(len(ep["script"]) <= 12000 for ep in auto_split)


def test_character_extraction_filters_action_clauses_and_allows_row_deletion():
    from little_crew.agent.roles.script_rules import extract_characters
    from little_crew.runtime.engine_canvas import build_engine_plan, reconcile_preproduction
    from little_crew.runtime.workflow_text_artifacts import apply_text_edit, editable_fields_meta

    script = (
        "[场1] 校门口\n"
        "洛野：来了。\n"
        "苏白粥：等很久了吧。\n"
        "司机：请上车。\n"
        "门卫：登记一下。\n"
        "洛野低头看手机：我先回个消息。\n"
    )
    chars = extract_characters(script)
    assert "洛野" in chars and "苏白粥" in chars
    assert "洛野低头看手机" not in chars

    sheet = {
        "count": 2,
        "sheets": [
            {"kind": "character.sheet", "name": "洛野", "promptFragment": "短发少年"},
            {"kind": "character.sheet", "name": "误提角色", "promptFragment": "待删"},
        ],
    }
    meta = editable_fields_meta("character.sheet", sheet)
    assert any(f.get("removable") and f.get("groupIndex") == 1 for f in meta)
    updated = apply_text_edit("character.sheet", sheet, remove_indices=[1])
    assert updated["count"] == 1 and [row["name"] for row in updated["sheets"]] == ["洛野"]
    plan = build_engine_plan({
        "episodeId": "E01", "script": script, "shotMode": "storyboard",
        "products": ["script.final", "character.sheet", "character.anchor_set"],
        "characterRoster": ["洛野", "误提角色"],
    })
    reconciled = reconcile_preproduction(
        {"episodeId": "E01", "script": script, "shotMode": "storyboard",
         "products": ["script.final", "character.sheet", "character.anchor_set"]},
        plan, character_sheet=updated,
    )
    assert reconciled is not None
    assert reconciled["plan"]["characters"] == ["洛野"]
    assert not any("误提角色" in n["title"] for n in reconciled["plan"]["nodes"])


def test_character_anchor_runs_from_upstream_sheet_or_series_library_and_direct_adopt(tmp_path):
    from little_crew.runtime import series_assets, series_characters, series_continuity

    media = tmp_path / "media"
    media.mkdir()
    img = tmp_path / "anchor.png"
    Image.new("RGB", (64, 64), "navy").save(img)
    frame_name = "a" * 32 + ".png"
    (media / frame_name).write_bytes(img.read_bytes())

    series_dir = tmp_path / "series"
    saved = series_characters.save_asset(
        series_dir, media,
        {"episode": "E01", "label": "日常", "image": f"/v1/workflow-media/{frame_name}",
         "sheet": {"kind": "character.sheet", "name": "洛野", "aliases": [], "promptFragment": "黑发校服"}},
    )
    key = series_continuity.reference_key("character.anchor_set", "洛野")
    series_assets.archive(series_dir, media, "E01", [{
        "value": {"image": f"/v1/workflow-media/{frame_name}"},
        "title": "角色参考图-洛野",
    }], continuity=key, auto=True)
    matched = series_continuity.resolve(series_dir, media, "character.anchor_set", key, [saved])
    assert matched is not None

    # 1. character.anchor_set runs directly from upstream character.sheet without script.final or prompt
    workflow = {
        "nodes": [
            {"id": "src", "output": "script.final", "engine": "text", "episodeId": "E02",
             "text": "[场1] 走廊\n洛野：走吧。", "params": {}},
            {"id": "cs", "role": "character_designer", "output": "character.sheet", "engine": "text",
             "episodeId": "E02", "params": {}},
            {"id": "ca", "role": "character_designer", "output": "character.anchor_set", "engine": "image",
             "episodeId": "E02", "params": {"title": "洛野"}},
        ],
        "edges": [
            {"from": "src", "to": "cs", "label": "script.final"},
            {"from": "cs", "to": "ca", "label": "character.sheet"},
        ],
        "target": "ca",
    }
    res = execute_node_workflow(workflow, media_root=media, render_image=lambda _: img)
    assert res["nodes"]["ca"]["status"] == "ready", res["nodes"]["ca"]

    # 2. seriesAssetId + optional prompt works together without conflict
    rendered_prompts = []
    request = {"episodeId": "E02", "script": "[场1] 走廊\n洛野：走吧。", "shotMode": "storyboard",
               "products": ["script.final", "character.sheet", "character.anchor_set"]}
    plan = build_engine_plan(request)
    ca_id = next(n["id"] for n in plan["nodes"] if n["artifact"] == "character.anchor_set")
    _, wf_combo = engine_workflow({
        "plan": request, "confirmedHash": plan["hash"], "target": ca_id,
        "edits": {ca_id: {"seriesAssetId": saved["id"], "sourceText": "换上白色风衣"}},
    })
    res_combo = execute_node_workflow(
        wf_combo, media_root=media, series_assets={saved["id"]: saved},
        render_image=lambda body: rendered_prompts.append(body["prompt"]) or img,
    )
    assert res_combo["nodes"][ca_id]["status"] == "ready", res_combo["nodes"][ca_id]
    assert rendered_prompts and "换上白色风衣" in rendered_prompts[0]

    # 3. Direct deliverable upload (adoptReference: True) bypasses upstream & model even with sourceText & upstream links
    _, workflow = engine_workflow({
        "plan": request, "confirmedHash": plan["hash"], "target": ca_id,
        "edits": {ca_id: {"referenceImages": [frame_name], "adoptReference": True, "sourceText": "附带说明"}},
    })
    assert not any(edge["to"] == ca_id for edge in workflow["edges"])
    res_adopt = execute_node_workflow(workflow, media_root=media)
    assert res_adopt["nodes"][ca_id]["status"] == "ready", res_adopt["nodes"][ca_id]
    assert res_adopt["nodes"][ca_id]["value"]["image"].startswith("/v1/workflow-media/")


def test_direct_script_text_artifact_reconciles_and_runs_character_sheet(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    api = ApiServer()
    request = {
        "episodeId": "E01", "script": "[场1] 空室\n待生成。",
        "preserveScript": False, "shotMode": "storyboard",
        "products": ["script.final", "character.sheet", "character.anchor_set"],
    }
    plan = build_engine_plan(request)
    sf_id = next(n["id"] for n in plan["nodes"] if n["artifact"] == "script.final")
    cs_id = next(n["id"] for n in plan["nodes"] if n["artifact"] == "character.sheet")
    direct_script = "[场1] 夜雨巷口\n@苏白粥 打着黑伞停下。\n@洛野 走近一步。"

    status, edited = api.route("POST", "/v1/engine-text-artifact", {
        "plan": request, "confirmedHash": plan["hash"], "nodeId": sf_id, "directText": direct_script,
    })
    assert status == 200, edited
    assert edited["revisionId"]
    assert edited["replan"] is not None
    assert "苏白粥" in edited["replan"]["plan"]["characters"]

    reconciled_plan = edited["replan"]["plan"]
    _, wf = engine_workflow({
        "plan": edited["replan"]["request"], "confirmedHash": reconciled_plan["hash"],
        "target": cs_id, "reuseInputs": True,
        "edits": {sf_id: {"textRevision": edited["revisionId"]}},
    })
    out = execute_node_workflow(wf, media_root=tmp_path)
    assert out["nodes"][cs_id]["status"] == "ready", out["nodes"][cs_id]
    names = {c["name"] for c in out["nodes"][cs_id]["value"]["sheets"]}
    assert {"苏白粥", "洛野"} <= names


def test_character_sheet_llm_tolerant_name_matching_and_fallback(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    request = {
        "episodeId": "E01",
        "script": "[场1] 走廊\n@洛野 等候。\n@苏白粥 走过来。\n@司机 停好车。",
        "shotMode": "storyboard",
        "products": ["script.final", "character.sheet"],
    }
    plan = build_engine_plan(request)
    cs_id = next(n["id"] for n in plan["nodes"] if n["artifact"] == "character.sheet")

    def fake_reply(_http_request, **_):
        # LLM annotates one character name with parenthetical and omits "司机" completely
        payload = {"designs": [
            {"name": "洛野（男主）", "appearance": "短发，黑色风衣"},
            {"name": "苏白粥", "appearance": "长直发，米色针织衫"},
        ]}
        return BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(payload)},
                                                "finish_reason": "stop"}]}).encode())

    monkeypatch.setattr("little_crew.agent.llm._net.urlopen", fake_reply)
    _, wf = engine_workflow({
        "plan": request, "confirmedHash": plan["hash"], "target": cs_id, "confirmModelUse": True,
        "edits": {cs_id: {"model": "deepseek-flash"}},
    })
    out = execute_node_workflow(wf, media_root=tmp_path)
    assert out["nodes"][cs_id]["status"] == "ready", out["nodes"][cs_id]
    by_name = {c["name"]: c for c in out["nodes"][cs_id]["value"]["sheets"]}
    assert set(by_name) == {"洛野", "苏白粥", "司机"}
    assert "黑色风衣" in by_name["洛野"]["promptFragment"]
    assert by_name["司机"]["promptFragment"]


def test_concurrent_character_and_scene_runs_with_uncached_source_script(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    api = ApiServer()
    request = {
        "episodeId": "E01",
        "script": "[场1] 雨夜站台\n@洛野 与 @苏白粥 并肩等车。",
        "shotMode": "storyboard",
        "products": ["script.final", "character.sheet", "scene.library"],
    }
    plan = build_engine_plan(request)
    cs_id = next(n["id"] for n in plan["nodes"] if n["artifact"] == "character.sheet")
    sl_id = next(n["id"] for n in plan["nodes"] if n["artifact"] == "scene.library")

    # Submitting individual runs with reuseInputs=True when upstream is uncached source script.final
    st1, r1 = api.route("POST", "/v1/engine-workflow", {
        "plan": request, "confirmedHash": plan["hash"], "target": cs_id, "reuseInputs": True,
    })
    st2, r2 = api.route("POST", "/v1/engine-workflow", {
        "plan": request, "confirmedHash": plan["hash"], "target": sl_id, "reuseInputs": True,
    })
    assert st1 == 202 and st2 == 202

    deadline = monotonic() + 10
    d1 = d2 = None
    while monotonic() < deadline:
        _, d1 = api.route("GET", f"/v1/runs/{r1['runId']}", {})
        _, d2 = api.route("GET", f"/v1/runs/{r2['runId']}", {})
        if d1["state"] not in {"pending", "running"} and d2["state"] not in {"pending", "running"}:
            break
        sleep(0.05)

    assert d1["state"] == "succeeded", d1
    assert d2["state"] == "succeeded", d2
    assert d1["result"]["nodes"][cs_id]["status"] == "ready"
    assert d2["result"]["nodes"][sl_id]["status"] == "ready"



@pytest.mark.parametrize("count", [2, 3, 4])
def test_fixed_canvas_cloud_storyboard_enforces_scene_counts(tmp_path, monkeypatch, count):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")
    request = {"episodeId": "E01", "script": "[场1] 站台\n@林夏 抬头。她挥手。",
               "shotCount": 3, "style": "清透手绘二维动画", "products": ["shot.list"]}
    target = "shot.list:E01"
    prompts = []

    def reply(self, url, body, timeout):
        prompts.append(body["messages"][-1]["content"])
        shot = {"sceneId": "SC-E01-001", "shotSize": "medium", "cameraMovement": "static",
                "action": "stand", "durationSec": 4, "characters": ["林夏"], "description": "林夏等车。",
                "stylePreset": "live_action"}
        return LLMReply(json.dumps({"shots": [shot] * count}), model="deepseek-flash")

    monkeypatch.setattr(LlmClient, "_post", reply)
    monkeypatch.setattr(LlmClient, "_stream_chat", reply)
    _, workflow = engine_workflow({"plan": request, "confirmedHash": build_engine_plan(request)["hash"],
                                   "target": target, "edits": {target: {"model": "deepseek-flash"}},
                                   "confirmModelUse": True})
    node = execute_node_workflow(workflow, media_root=tmp_path)["nodes"][target]
    assert len(prompts) == 1 and "SC-E01-001 必须恰好 3 镜" in prompts[0]
    assert "清透手绘二维动画" in prompts[0]
    if count == 3:
        assert node["status"] == "ready" and node["value"]["shotCount"] == 3
        assert not any(shot.get("stylePreset") for shot in node["value"]["shots"])
    else:
        assert node["status"] == "failed" and f"实际 {count} 镜" in node["error"]


def test_fixed_canvas_references_only_same_scene_and_respects_removed_link():
    req = {"script": "[场1] 灯塔\n[道具] 黄铜罗盘\n@林夏 打开黄铜罗盘。\n[场2] 船舱\n@周远 看海。",
           "episodeId": "E01", "shotCount": 4,
           "products": ["character.anchor_set", "scene.image", "prop.image", "shot.image"]}
    plan = build_engine_plan(req)
    cast = {n["id"]: n["params"]["title"] for n in plan["nodes"] if n["artifact"] == "character.anchor_set"}
    frames = [n for n in plan["nodes"] if n["artifact"] == "shot.image"]
    assert len(frames) == 4
    for frame in frames:
        edges = [e for e in plan["edges"] if e["to"] == frame["id"]]
        assert [cast[e["from"]] for e in edges if e["from"] in cast] == ["林夏" if frame["scene"] == 1 else "周远"]
        assert any(e["label"] == "prop.image" for e in edges) == (frame["scene"] == 1)
    edge = next(e for e in plan["edges"] if e["label"] == "character.anchor_set")
    edited = build_engine_plan({**req, "excludedLinks": [{"from": edge["from"], "to": edge["to"]}]})
    assert edge not in edited["edges"]



def test_inline_look_precedes_random_sheet_and_changes_reference_version(tmp_path):
    fixture = tmp_path / "render.png"
    Image.new("RGB", (160, 90), "navy").save(fixture)
    prompts = []

    def render(request):
        prompts.append(request["prompt"])
        return fixture

    def run(ep, hair):
        req = {"episodeId": ep, "products": ["character.anchor_set"],
               "script": f"[场1] 灯塔\n@林夏 身穿青绿色夹克，{hair}。林夏打开罗盘。"}
        plan = build_engine_plan(req)
        anchor = next(n for n in plan["nodes"] if n["artifact"] == "character.anchor_set")
        assert anchor["seriesReference"]["change"] == f"青绿色夹克，发型：{hair}"
        _, graph = engine_workflow({"plan": req, "confirmedHash": plan["hash"]})
        node = execute_node_workflow(graph, media_root=tmp_path / "media", render_image=render,
                                     series_dir=tmp_path / "shared")["nodes"][anchor["id"]]
        assert node["status"] == "ready", node
        return node["value"]

    first = run("E01", "黑色短发")
    assert "青绿色夹克，发型：黑色短发" in prompts[0]
    assert first["sheet"]["appearance"] == {}
    assert run("E02", "黑色短发")["image"] == first["image"]
    assert run("E03", "高马尾")["image"] != first["image"]
    assert len(prompts) == 2 and "高马尾" in prompts[1]


def test_inline_look_stays_with_actor_and_does_not_capture_actions():
    req = {"episodeId": "E01", "products": ["character.anchor_set", "shot.image"], "shotCount": 4,
           "script": "[场1] 灯塔\n@林夏 身穿白衣，走向窗边。@小何 回头。\n[场2] 灯塔\n@林夏 换上雨衣，拉起兜帽。"}
    plan = build_engine_plan(req)
    assert not any(n["seriesReference"]["change"] for n in plan["nodes"] if n["artifact"] == "character.anchor_set")
    assert [n["characterStates"] for n in plan["nodes"] if n["artifact"] == "shot.image"] == (
        [{"林夏": {"服装": "白衣"}}] * 2 + [{"林夏": {"服装": "雨衣"}}] * 2)


def test_vision_http_error_keeps_only_numeric_status(tmp_path):
    from little_crew.runtime.node_workflow_vision import inspect_images

    class Failed:
        def chat_image(self, *args, **kwargs):
            raise LLMError("http", "private", detail={"status": 403, "body": "private"})

    path = tmp_path / "sample.png"
    Image.new("RGB", (10, 10)).save(path)
    with pytest.raises(ValueError, match="^首帧失败（HTTP 403）$"):
        inspect_images(Failed(), [path], "检查", what="首帧")
