"""Data-only workflow import, professional and free stills. No local GPU or cloud."""
import json

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import comfy_jobs as jobs, comfy_plugin as plugin, comfy_workflows as wf, crew_handoff
from little_crew.runtime.engine_canvas import build_engine_plan
from test_comfy_plugin import KEY, local, board, replay, apply, service, start, settle


def editor():
    nodes, links = [], []

    def add(key, kind, values, **ports):
        inputs = []
        for name, (source, slot, label) in ports.items():
            links.append([len(links) + 1, source, slot, key, len(inputs), label])
            inputs.append({"link": len(links), "name": name})
        nodes.append(dict(id=key, type=kind, widgets_values=values, inputs=inputs))

    add(1, "UNETLoader", ["krea2_turbo_fp8_scaled.safetensors", "default"])
    add(2, "CLIPLoader", ["qwen3vl_4b_fp8_scaled.safetensors", "krea2", "default"])
    add(3, "VAELoader", ["qwen_image_vae.safetensors"])
    add(4, "LoraLoader", ["style.safetensors", .7, 1.02], model=(1, 0, "MODEL"), clip=(2, 0, "CLIP"))
    add(6, "CLIPTextEncode", ["saved private text"], clip=(4, 1, "CLIP"))
    add(7, "ConditioningZeroOut", [], conditioning=(6, 0, "CONDITIONING"))
    add(8, "EmptyLatentImage", [1024, 576, 1])
    add(9, "KSampler", [20261216, "fixed", 8, 1.0, "euler", "simple", 1], model=(4, 0, "MODEL"),
        positive=(6, 0, "CONDITIONING"), negative=(7, 0, "CONDITIONING"), latent_image=(8, 0, "LATENT"))
    add(10, "VAEDecode", [], samples=(9, 0, "LATENT"), vae=(3, 0, "VAE"))
    add(11, "SaveImage", ["../bad"], images=(10, 0, "IMAGE"))
    return dict(nodes=nodes, links=links)


def register(data=None):
    return wf.manage(dict(action="import", json=json.dumps(data or editor()), name="朝雾"))["id"]


def test_map_and_pin(local, monkeypatch):
    monkeypatch.setattr(jobs, "_request", lambda *a: pytest.fail("import contacted a service"))
    plugin.configure(local)
    api = ApiServer()
    url = "/v1/settings/comfy-workflows"
    body = dict(action="inspect", json=json.dumps(editor()), name="朝雾")
    code, preview = api.route("POST", url, body)
    assert code == 200 and preview["model"] == wf.KREA
    assert api.route("GET", url, {})[1]["workflows"] == []
    choice = register()
    graph, slots, info = wf.load(choice)
    assert slots == dict(prompt="6", negative=None, sampler="9", latent="8", save="11")
    assert "private" not in str(graph) and "../bad" not in str(graph)
    assert graph["9"]["inputs"]["latent_image"] == ["8", 0]
    assert graph["6"]["inputs"]["clip"] == ["4", 1]
    assert (info["width"], info["height"], info["steps"], info["seed"]) == (1024, 576, 8, "20261216")
    assert info["loras"] == [dict(lora_name="style.safetensors", strength_model=.7, strength_clip=1.02)]
    assert choice == preview["id"] == register(graph)
    graph["4"]["inputs"]["strength_clip"] = .2
    assert register(graph) != choice
    assert len({c["menuTitle"] for c in plugin.choices()}) == 3
    file = wf._folder() / (choice[len(wf.PREFIX):] + ".json")
    file.write_text("{}", encoding="utf8")
    with pytest.raises(ValueError, match="变化"):
        wf.load(choice)
    assert register() == choice
    plugin.configure({"action": "disable"})
    assert not plugin.choices()
    with pytest.raises(ValueError):
        wf.manage(None)


@pytest.mark.parametrize("change", [
    lambda d: d["nodes"][2].update(type="ExecuteShell"),
    lambda d: d["nodes"][2].update(mode=4),
    lambda d: d["links"][0].__setitem__(2, 1),
    lambda d: d["links"][0].__setitem__(1, 4),
    lambda d: d["links"].pop(),
    lambda d: d["nodes"][3]["widgets_values"].__setitem__(0, "../trick.safetensors"),
    lambda d: d["nodes"][7]["widgets_values"].__setitem__(1, "increment"),
    lambda d: d["nodes"][6]["widgets_values"].__setitem__(2, 2),
    lambda d: d["nodes"][7]["widgets_values"].__setitem__(2, 200),
    lambda d: d["nodes"].append(dict(id=12, type="SaveImage", inputs=[], widgets_values=["tmp"])),
])
def test_unsupported_never_imports(change):
    data = editor()
    change(data)
    with pytest.raises(ValueError):
        wf.compile_graph(json.dumps(data))


def test_director_selects_exact_recipe(board, local, monkeypatch):
    plugin.configure(local)
    choice = register()
    monkeypatch.setattr(board[0].director, "_probe_service", lambda key: key == choice)
    args = {"creation": {"output": "image", "prompt": "city"}}
    card = replay(board, monkeypatch, "用 ComfyUI 的朝雾画一个车站", args)
    plan, change = apply(board, card)
    key = plan["nodes"][0]["id"]
    assert change["edits"][key]["imageService"] == choice


def test_no_default_for_absent_workflow(board, local, monkeypatch):
    plugin.configure(local)
    monkeypatch.setattr(board[0].director, "_probe_service", lambda key: True)
    args = {"creation": {"output": "image", "prompt": "city"}}
    assert replay(board, monkeypatch, "用 ComfyUI 的 Krea2 画车站", args)["kind"] == "clarification"


def test_shared_workflow_and_retrieve(service, monkeypatch):
    choice = register()
    graphs = []
    original = jobs._request

    def respond(base, path, body=None, **options):
        if path == "/prompt":
            graph = body["prompt"]
            graphs.append(graph)
            service["prefix"] = graph["11"]["inputs"]["filename_prefix"]
            return {"prompt_id": "local-1"}
        result = original(base, path, body, **options)
        if path.startswith("/history/"):
            outputs = result["local-1"]["outputs"]
            outputs["11"] = outputs.pop("7")
        return result

    monkeypatch.setattr(jobs, "_check", lambda *a: None)
    monkeypatch.setattr(jobs, "_request", respond)
    api = ApiServer()

    def submit(free, text):
        addition = {"artifact": "shot.image", "id": "sample", "position": {"x": 0, "y": 0}}
        addition.update({"freeCreation": True} if free else {"shotNumber": 1})
        request = {"manual": True, "additions": [addition]}
        body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": KEY,
                "boardId": "board01", "edits": {KEY: {"imageService": choice, "sourceText": text, "inputMode": "manual"}}}
        from little_crew.runtime.generation_preview import generation_preview
        preview = generation_preview(body)
        assert preview["workflow"] == choice and preview["parameters"]["width"] == 1024
        return settle(api, start(api, body))

    first = submit(False, "清晨的站台")
    assert first.state == "succeeded", first.as_dict()
    trace = first.result["nodes"][KEY]["handoff"]
    assert trace["shotId"] and trace["role"] == "first_frame_designer"
    assert trace["job"]["workflow"] == choice and trace["job"]["output"] == "11"
    service["fail"] = True
    second = submit(True, graphs[0]["6"]["inputs"]["text"])
    assert second.state == "failed"
    service["fail"] = False
    api = ApiServer()
    path = "/v1/tasks/" + second.run_id + "/retrieve"
    code, reply = api.route("POST", path, {"nodeId": KEY})
    assert code == 202, reply
    assert settle(api, reply["runId"]).result["versionSaved"]
    assert api.route("POST", path, {"nodeId": KEY})[1]["runId"] == reply["runId"]
    assert len(graphs) == 2
    assert graphs[0]["11"]["inputs"].pop("filename_prefix") != graphs[1]["11"]["inputs"].pop("filename_prefix")
    assert graphs[0] == graphs[1]


def test_three_shot_handoff(service, monkeypatch):
    import threading
    # Each simulated provider response must match its own concurrently submitted shot.
    context = threading.local()
    original = jobs._request

    def respond(base, path, body=None, **options):
        result = original(base, path, body, **options)
        if path == "/prompt":
            assert "站台" in body["prompt"]["2"]["inputs"]["text"]
            context.prefix = body["prompt"]["7"]["inputs"]["filename_prefix"]
        elif path.startswith("/history/"):
            result["local-1"]["outputs"]["7"]["images"][0]["filename"] = context.prefix + "_00001_.png"
        return result

    monkeypatch.setattr(jobs, "_request", respond)
    api = ApiServer()
    request = {"script": "[场1] 站台\n@林夏 拿着信等待。", "shotCount": 3, "pace": "fast",
               "products": ["shot.image", "character.sheet"]}
    frames = ["shot.image:shot-%03d" % n for n in range(1, 4)]
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "boardId": "triptych",
            "edits": {key: {"imageService": plugin.CHOICE} for key in frames}}
    run = settle(api, start(api, body))
    assert run.state == "succeeded", str(run.as_dict())[:750]
    nodes = run.result["nodes"]
    for key in frames:
        trace = nodes[key]["handoff"]
        assert trace["shotId"] and trace["job"]["workflow"] == plugin.CHOICE
        assert any(x["artifact"] == "shot.list" and x["version"] for x in trace["inputs"])
        assert trace["reviews"] == []
    assert nodes["character.sheet:E01"]["handoff"]["inputs"]
    assert len({nodes[k]["handoff"]["shotId"] for k in frames}) == 3
    assert service["sent"] == 3
    again = settle(api, start(api, body))
    assert again.state == "succeeded"
    assert service["sent"] == 3
    assert all(again.result["nodes"][k]["handoff"]["mode"] == "reuse" for k in frames)


def test_preflight_rejects_bound_reference_before_submission(service):
    request = {"script": "[场1] 站台\n@林夏 等车。", "shotCount": 2, "pace": "fast",
               "products": ["shot.image", "scene.image"]}
    plan = build_engine_plan(request)
    target = next(n["id"] for n in plan["nodes"] if n["artifact"] == "shot.image")
    assert any(e["to"] == target and e["label"] == "scene.image" for e in plan["edges"])
    body = {"plan": request, "confirmedHash": plan["hash"], "target": target, "boardId": "refcheck",
            "edits": {target: {"imageService": plugin.CHOICE}}}
    from little_crew.runtime.generation_preview import generation_preview
    with pytest.raises(ValueError, match="参考图"):
        generation_preview(body)
    api = ApiServer()
    run = settle(api, start(api, body))
    assert run.state == "failed" and "参考图" in str(run.error)
    assert service["sent"] == 0


def test_handoff_reuse_and_review():
    source = dict(id="actor", output="character.anchor_set", role="character_designer")
    node = dict(id="frame", output="shot.image", role="first_frame_designer", sceneBinding={"version": 3})
    history = {"actor": {"mediaRevision": "identity2", "status": "ready"}}
    result = {"status": "ready", "cacheHit": True, "value": {"visualReview": {"verdict": "unverified"}}}

    def inspect():
        return crew_handoff.describe(node, result, [source], history, {"frame": "v1"}, {"taskId": "old"}, "r")

    trace = inspect()
    assert trace["mode"] == "reuse" and "job" not in trace and trace["decision"] == "verify_review"
    assert trace["inputs"][0]["version"] == "identity2"
    assert trace["assets"]["sceneBinding"]["version"] == 3
    result["value"]["visualReview"]["verdict"] = "revise"
    assert inspect()["decision"] == "needs_revision"
    history.clear()
    result["status"] = "failed"
    assert inspect()["missing"] == ["actor"] and inspect()["decision"] == "waiting_input"
    node["mediaRevision"] = "pinned"
    assert inspect()["mode"] == "revision" and not inspect()["inputs"]
