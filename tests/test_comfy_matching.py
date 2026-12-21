"""Local workflow selection, typed references and read-only retry boundaries."""
import pytest
from PIL import Image

from little_crew.api.server import ApiServer
from little_crew.runtime import comfy_jobs as jobs, comfy_inputs as inputs, comfy_plugin as plugin
from little_crew.runtime import comfy_workflows as wf, director_comfy
from little_crew.runtime.director_creation import _ask
from little_crew.runtime.engine_canvas import engine_workflow, build_engine_plan
from little_crew.runtime.generation_preview import generation_preview
from test_comfy_plugin import KEY, local, service, board, replay, apply, start, settle
from test_comfy_workflows import register, editor
from test_comfy_inputs import captured, manual, photo


def pictures():
    a = photo()
    b = a.with_name("b" * 32 + ".png")
    c = a.with_name("c" * 32 + ".png")
    Image.new("RGB", (200, 150), "blue").save(b)
    Image.new("RGB", (100, 150), "green").save(c)
    return [a.name, b.name, c.name]


def attachments(names):
    return [dict(kind="image", name=name, url="/v1/workflow-media/" + name) for name in names]


def test_recipe_declaration(local):
    plugin.configure(local)
    key = register()
    default, recipe = plugin.choices()
    assert default["maxImages"] == 1 and "multi" not in default["inputModes"]
    assert recipe["id"] == key and recipe["maxImages"] == 3 and recipe["layoutReferences"] == 2
    assert recipe["experimental"] == ["multi"]
    data = editor()
    data["nodes"][1]["widgets_values"][0] = "other.safetensors"
    assert "multi" not in wf.load(register(data))[2]["inputModes"]
    assert "layout" not in wf.capabilities(wf.KREA, 520, 512, [])["inputModes"]


def test_ambiguity_shape_and_dependency_filter(local, board, monkeypatch):
    plugin.configure(local)
    key = register()
    harness = board[0].director
    monkeypatch.setattr(harness, "_probe_service", lambda _: True)
    def pick(count, **intent):
        return director_comfy.choose(harness, intent, "", count, _ask)
    assert len(pick(0)["choices"]) == 2
    assert pick(0, comfyShape="landscape")["id"] == key
    assert pick(0, comfyShape="square")["kind"] == "clarification"
    assert pick(2)["id"] == key
    assert pick(2, imageService=plugin.CHOICE)["kind"] == "clarification"
    assert pick(2, imageService=wf.PREFIX+"f"*64)["kind"] == "clarification"
    monkeypatch.setattr(harness, "_probe_service", lambda k: k == key)
    assert pick(0)["id"] == key
    assert pick(1)["kind"] == "clarification"
    assert pick(2)["kind"] == "clarification"


@pytest.mark.parametrize("count", [2, 3])
def test_conversation_pins_order_and_model(local, board, monkeypatch, count):
    plugin.configure(local)
    choice = register()
    monkeypatch.setattr(board[0].director, "_probe_service", lambda k: k == choice + "/multi")
    files = pictures()[:count][::-1]
    args = {"creation": {"output": "image", "prompt": "清晨", "sourceKind": "image"}}
    card = replay(board, monkeypatch, "用 ComfyUI 多图重绘车站", args, attachments=attachments(files))
    plan, change = apply(board, card)
    edit = change["edits"][plan["nodes"][0]["id"]]
    assert edit["imageService"] == choice and edit["comfyInput"] == "multi"
    assert edit["referenceImages"] == files and not edit.get("adoptReference")


@pytest.mark.parametrize("scope", ["selected", "mention", "wrong", "extra"])
def test_existing_frame_layout_only_edits_target(local, board, monkeypatch, scope):
    plugin.configure(local)
    choice = register()
    api, ctx = board
    ctx["request"] = {"episodeId": "E02", "script": "[场1] 站台\n@林夏 拿着信等待。", "shotCount": 3,
                      "pace": "fast", "products": ["shot.image", "character.sheet"]}
    frame = "shot.image:shot-001"
    ctx["selected"] = "shot.image:shot-002" if scope == "wrong" else frame
    ctx["edits"][frame] = {"referenceImages": pictures()[:2]}
    refs = []
    if scope == "mention":
        refs = [dict(kind="node", nodeId=frame, mention="镜头首帧")]
        ctx.pop("selected")
    monkeypatch.setattr(api.director, "_probe_service", lambda k: k == choice + "/multi")
    patch = {"comfyInput": "layout", "comfyStrength": 35}
    if scope == "extra":
        patch["promptModel"] = "fixture"
    card = replay(board, monkeypatch, "用 ComfyUI 给镜头首帧按分镜构图",
                  {"operations": [{"op": "edit", "nodeId": frame, "patch": patch}], "continueGoal": True},
                  attachments=refs)
    if scope in ("wrong", "extra"):
        assert card["kind"] == "clarification" and not api.director._pending
        return
    plan, change = apply(board, card)
    assert plan["hash"] == build_engine_plan(ctx["request"])["hash"]
    assert change["edits"][frame] == {**ctx["edits"][frame], **patch, "imageService": choice}
    assert not card.get("continueGoal")


def test_invalid_attachments_are_not_replaced(local, board):
    a, b, c = attachments(pictures())
    for rows in ([a, a], [a, b, c, b], [a, dict(kind="node", nodeId="missing")], [b, dict(a, url="bad")]):
        assert director_comfy.collect(board[0].director, {}, {"nodes": []}, rows, set(), {}, _ask)["kind"] == "clarification"


@pytest.mark.parametrize("size", [1, 2, 4])
def test_no_implicit_input_loss(captured, size):
    names = pictures() + ["d"*32 + ".png"]
    body = manual(referenceImages=names[:size])
    body["edits"][KEY].update(comfyInput="multi", imageService=plugin.CHOICE if size == 2 else register())
    with pytest.raises(ValueError, match="多图"):
        generation_preview(body)
    api = ApiServer()
    run = settle(api, start(api, body))
    assert run.state == "failed" and "多图" in str(run.error)
    assert not captured["uploads"] and not captured["graphs"]


def test_missing_vision_ports_preserves_base(local, monkeypatch):
    plugin.configure(local)
    choice = register()
    weights = wf.load(choice)[2]["weights"] + ["style.safetensors"]
    def info(base, path):
        assert path.startswith("/object_info/")
        kind = path.split("/")[-1]
        return {kind: {"input": {"required": {field: [weights] for field in wf.WEIGHTS.values()}}}}
    monkeypatch.setattr(jobs, "_request", info)
    result = wf.manage({"action": "check", "id": choice})
    assert result["readyModes"] == ["text", "image", "layout"]
    assert "端口" in result["unavailableModes"]["multi"]


@pytest.mark.parametrize("n", [2, 3])
def test_multi_graph_and_preview(captured, monkeypatch, n):
    choice = register()
    body = manual(referenceImages=pictures()[:n])
    body["edits"][KEY].update(imageService=choice, comfyInput="multi")
    preview = generation_preview(body)
    assert preview["stage"] == "多图参考" and "底图" in preview["references"][0]
    original = jobs._request
    def request(base, path, data=None, **kwargs):
        if path == "/prompt":
            captured["graphs"].append(data["prompt"])
            captured["prefix"] = data["prompt"]["11"]["inputs"]["filename_prefix"]
            return {"prompt_id": "local-1"}
        answer = original(base, path, data, **kwargs)
        if path.startswith("/history/"):
            outputs = answer["local-1"]["outputs"]
            outputs["11"] = outputs.pop("7")
        return answer
    monkeypatch.setattr(jobs, "_check", lambda *args: None)
    monkeypatch.setattr(jobs, "_request", request)
    api = ApiServer()
    run = settle(api, start(api, body))
    assert run.state == "succeeded", str(run.error)
    graph, = captured["graphs"]
    assert graph["8"]["inputs"]["pixels"] == ["12", 0]
    assert graph["6"]["class_type"] == inputs.VISION_NODE
    assert graph["6"]["inputs"]["clip"] == ["4", 1]
    assert "vae" not in graph["6"]["inputs"]
    assert len(captured["uploads"]) == n
    for i, file in enumerate(captured["uploads"]):
        key = str(12 + i)
        assert graph[key]["inputs"]["image"] == "LittleCrew/" + file
        if i:
            assert graph["6"]["inputs"][f"image{i}"] == [key, 0]
    assert wf.load(choice)[0]["6"]["class_type"] == "CLIPTextEncode"


def test_transient_polling_disconnect(captured, monkeypatch):
    original = jobs._request
    failures = ["/history/", "/view?"]
    def flaky(base, path, *args, **kwargs):
        if failures and path.startswith(failures[0]):
            failures.pop(0)
            raise jobs._ConnectionLost("timeout")
        return original(base, path, *args, **kwargs)
    monkeypatch.setattr(jobs, "_request", flaky)
    api = ApiServer()
    run = settle(api, start(api, manual(referenceImage=photo().name)))
    assert not failures and run.state == "succeeded" and captured["sent"] == 1


def test_submission_lost_is_not_retried(captured, monkeypatch):
    original = jobs._request
    calls = []
    def request(base, path, *args, **kwargs):
        if path == "/prompt":
            calls.append(path)
            raise jobs._ConnectionLost("uncertain")
        return original(base, path, *args, **kwargs)
    monkeypatch.setattr(jobs, "_request", request)
    api = ApiServer()
    run = settle(api, start(api, manual(referenceImage=photo().name)))
    assert run.state == "failed" and calls == ["/prompt"]


def test_plain_script_series_has_stable_identity():
    def seed(series, episode, line):
        request = {"episodeId": episode, "script": "[场1] 老站台\n@林夏 " + line, "products": ["character.sheet"]}
        _, wf = engine_workflow({"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "seriesKey": series})
        return next(n["appearanceSeed"] for n in wf["nodes"] if n["output"] == "character.sheet")
    one = "00000000-0000-0000-0000-000000000001"
    assert seed(one, "E01", "拿信") == seed(one, "E02", "读信") != seed(one[:-1] + "2", "E01", "拿信")
