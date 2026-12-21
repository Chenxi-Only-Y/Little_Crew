from pathlib import Path
from types import SimpleNamespace

import pytest

from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow import execute_node_workflow
from little_crew.runtime.workflow_engines import free


def addition(kind, uid):
    return dict(artifact=kind, id=uid, position=dict(x=0, y=0), freeCreation=True)


def compile_nodes(request, edits, **extra):
    plan = build_engine_plan(request)
    return engine_workflow({"plan": request, "confirmedHash": plan["hash"], "edits": edits, **extra})[1]


def test_sketch_isolation_and_explicit_links(tmp_path):
    request = {"manual": True, "additions": [addition("script.draft", "a"), addition("shot.image", "b"),
                                               addition("shot.video", "c")]}
    plan = build_engine_plan(request)
    assert not plan["edges"]
    assert [n["title"] for n in plan["nodes"]] == ["文字", "图片", "视频"]
    assert all("shotNumber" not in n["params"] and "shotIdentity" not in n for n in plan["nodes"])
    a, b, c = [n["id"] for n in plan["nodes"]]
    request["links"] = [{"from": a, "to": b}, {"from": b, "to": c}]
    edits = {a: {"sourceText": "月下的白鲸"}, b: {"sourceText": "木刻版画"}, c: {"sourceText": "向上游"}}
    calls = []

    def render(body):
        calls.append(body)
        return Path(__file__).resolve().parents[1] / "assets/demo/shot-01.jpg"

    workflow = compile_nodes(request, edits, target=b)
    result = execute_node_workflow(workflow, media_root=tmp_path, render_image=render)["nodes"]
    assert result[b]["status"] == "ready", result
    assert result[a]["value"]["scenes"][0]["text"] == "月下的白鲸"
    assert calls[0]["prompt"] == "月下的白鲸\n木刻版画"
    assert result[b]["value"]["image"]
    assert "shot" not in result[b]["value"]


def test_free_text_plain_model_output(monkeypatch, tmp_path):
    calls = []
    def client(role, settings):
        calls.append((role, settings))
        return SimpleNamespace(chat=lambda prompt, system: SimpleNamespace(text="第一行\n第二行"))
    monkeypatch.setattr(free, "workflow_role_client", client)
    request = {"manual": True, "additions": [addition("script.draft", "a")]}
    target = "script.draft:manual-a"
    edits = {target: {"sourceText": "写两行诗", "model": "deepseek-flash"}}
    with pytest.raises(ValueError, match="请先确认"):
        compile_nodes(request, edits, target=target)
    monkeypatch.setattr("little_crew.runtime.role_overrides.model_choices", lambda: [{"id": "deepseek-flash", "configured": True}])
    workflow = compile_nodes(request, edits, target=target, confirmModelUse=True)
    result = execute_node_workflow(workflow, media_root=tmp_path)["nodes"][target]
    assert result["status"] == "ready", result
    assert calls[0][1]["model"] == "deepseek-flash"
    assert result["value"]["scenes"][0]["text"] == "第一行\n第二行"


@pytest.mark.parametrize("kind", ["review.verdict", "compliance.report", "episode.master", "script.final"])
def test_no_free_gate(kind):
    with pytest.raises(ValueError):
        build_engine_plan({"manual": True, "additions": [addition(kind, "a")]})


@pytest.mark.requires_ffmpeg
def test_free_video(tmp_path):
    from little_crew.runtime.node_workflow import find_ffmpeg

    if not find_ffmpeg():
        pytest.skip("requires FFmpeg")
    request = {"manual": True, "additions": [addition("shot.video", "a")]}
    target = "shot.video:manual-a"
    workflow = compile_nodes(request, {target: {"sourceText": "雨夜的街道"}}, target=target)
    result = execute_node_workflow(workflow, media_root=tmp_path, render_image=lambda _:
        Path(__file__).resolve().parents[1] / "assets/demo/shot-01.jpg")["nodes"][target]
    assert result["status"] == "ready", result
    assert result["value"]["video"]


def test_switch_to_studio_and_back_without_storyboard():
    from little_crew.runtime.director_canvas_view import canvas_view

    target = "shot.image:manual-a"
    request = {"manual": True, "additions": [addition("shot.image", "a")]}
    first = build_engine_plan(request)
    view = canvas_view({"request": request}, first, {"nodes": {}, "runs": []}, {"view": "plan"})
    assert view["plan"][0]["agent"] == "free.image" and view["plan"][0]["freeCreation"]
    request["productOverrides"] = {target: {"artifact": "character.anchor_set"}}
    portrait = build_engine_plan(request)
    assert portrait["nodes"][0]["artifact"] == "character.anchor_set"
    assert "freeCreation" not in portrait["nodes"][0]
    assert portrait["hash"] != first["hash"]
    with pytest.raises(ValueError):
        engine_workflow({"plan": request, "confirmedHash": first["hash"]})
    request["productOverrides"] = {target: {"artifact": "shot.image", "freeCreation": True}}
    assert build_engine_plan(request) == first


@pytest.mark.requires_ffmpeg
def test_explicit_text_to_video(tmp_path):
    from little_crew.runtime.node_workflow import find_ffmpeg
    if not find_ffmpeg():
        pytest.skip("requires FFmpeg")
    a, b = "script.draft:manual-a", "shot.video:manual-b"
    request = {"manual": True, "additions": [addition("script.draft", "a"), addition("shot.video", "b")],
               "links": [{"from": a, "to": b}]}
    workflow = compile_nodes(request, {a: {"sourceText": "紫色的云"}}, target=b)
    calls = []

    def render(body):
        calls.append(body)
        return Path(__file__).resolve().parents[1] / "assets/demo/shot-01.jpg"

    results = execute_node_workflow(workflow, media_root=tmp_path, render_image=render)["nodes"]
    assert results[b]["status"] == "ready", results
    assert "紫色的云" in calls[0]["prompt"]


def test_sketch_does_not_fill_production_slots():
    request = {"manual": True, "additions": [
        addition("script.draft", "a"), addition("shot.image", "b"),
        dict(artifact="script.final", id="c", position={"x": 0, "y": 30}),
        dict(artifact="shot.video", id="d", shotNumber=1, position={"x": 0, "y": 50})]}
    assert not build_engine_plan(request)["edges"]


@pytest.mark.requires_ffmpeg
def test_text_picture_video_pipeline_runs_once(tmp_path):
    from little_crew.runtime.node_workflow import find_ffmpeg
    if not find_ffmpeg():
        pytest.skip("requires FFmpeg")
    request = {"manual": True, "additions": [addition("script.draft", "a"), addition("shot.image", "b"),
                                              addition("shot.video", "c")]}
    a, b, c = [node["id"] for node in build_engine_plan(request)["nodes"]]
    request["links"] = [{"from": a, "to": b}, {"from": b, "to": c}]
    workflow = compile_nodes(request, {a: {"sourceText": "海上的云"}}, target=c)
    calls = []

    def render(body):
        calls.append(body)
        return Path(__file__).resolve().parents[1] / "assets/demo/shot-01.jpg"

    results = execute_node_workflow(workflow, media_root=tmp_path, render_image=render)["nodes"]
    assert all(results[key]["status"] == "ready" for key in (a, b, c)), results
    assert len(calls) == 1 and calls[0]["prompt"] == "海上的云"
    assert (tmp_path / results[c]["value"]["video"].split("/")[-1]).stat().st_size > 0


def test_text_plus_uploaded_reference_is_not_adopted():
    from little_crew.runtime.generation_preview import generation_preview
    a, b = "script.draft:manual-a", "shot.image:manual-b"
    request = {"manual": True, "additions": [addition("script.draft", "a"), addition("shot.image", "b")],
               "links": [{"from": a, "to": b}]}
    edits = {b: {"referenceImages": ["e" * 32 + ".png"]}}
    workflow = compile_nodes(request, edits, target=b)
    assert [e["from"] for e in workflow["edges"]] == [a]
    assert not workflow["nodes"][1].get("adoptReference")
    data = generation_preview({"plan": request, "confirmedHash": build_engine_plan(request)["hash"],
                               "edits": edits, "target": b, "linkedText": "微风，悬崖"})
    assert data["prompt"] == "微风，悬崖"
    edits[b]["adoptReference"] = True
    assert not compile_nodes(request, edits, target=b)["edges"]


def test_frame_precedence_disables_unused_reference_branch():
    frame, scene, video = "shot.image:manual-f", "scene.image:manual-s", "shot.video:manual-v"
    request = {"manual": True, "additions": [addition("shot.image", "f"), addition("shot.video", "v"),
        {"artifact": "scene.image", "id": "s", "position": {"x": 0, "y": 30}}],
        "links": [{"from": frame, "to": video}, {"from": scene, "to": video}]}

    def sources(edit):
        wf = compile_nodes(request, {video: edit}, target=video)
        return [e["from"] for e in wf["edges"] if e["to"] == video]

    assert len(build_engine_plan(request)["edges"]) == 2
    assert sources({}) == [frame]
    assert sources({"referenceImages": ["a"*32 + ".png"]}) == []
    assert sources({"inputMode": "manual"}) == []
    request["excludedLinks"] = [{"from": frame, "to": video}]
    assert sources({}) == [scene]


def test_preview_warns_about_dropped_links_and_stale_sources():
    from little_crew.runtime.generation_preview import generation_preview
    frame, scene, video = "shot.image:manual-f", "scene.image:manual-s", "shot.video:manual-v"
    request = {"manual": True, "additions": [addition("shot.image", "f"), addition("shot.video", "v"),
               {"artifact": "scene.image", "id": "s", "position": {"x": 0, "y": 30}}],
               "links": [{"from": frame, "to": video}, {"from": scene, "to": video}]}
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": video,
            "inputStates": {frame: "stale", scene: "missing"}}
    result = generation_preview(body)
    warnings = "".join(result["warnings"])
    assert "首帧" in warnings and "未采用" in warnings and "变更" in warnings
    assert "尚未就绪" not in warnings
    result = generation_preview({**body, "edits": {video: {"inputMode": "manual", "sourceText": "雨夜车站"}}})
    assert "先调用出图" in "".join(result["warnings"]) and "本节点" in "".join(result["warnings"])
