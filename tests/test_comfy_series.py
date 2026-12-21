"""Series proposals pin local workflows across expansion, never selecting cloud image defaults."""
import pytest

from little_crew.runtime import comfy_plugin as plugin
from little_crew.runtime.engine_canvas import build_engine_plan, frame_edits
from test_comfy_plugin import local, board, replay, apply
from test_comfy_workflows import register
from test_director_sessions import board as session_canvas, create, message, approval

MESSAGE = "用 ComfyUI Krea 2 做两集漫剧，每集 1 场、3 镜、15 秒，林夏在老车站站台等信，做到首帧。"
INTENT = dict(output="series", channel="comfyui", prompt="林夏在老车站站台等信。",
              episodes=["清晨在站台等信。", "黄昏在站台收到信。"],
              shots=3, scenes=1, seconds=15, continuity=["character", "scene"])


def test_builtin_layout_and_cloud_restrictions(board, local, monkeypatch):
    plugin.configure(local)
    monkeypatch.setattr(board[0].director, "service_ready", lambda _: True)
    text = MESSAGE.replace("Krea 2", "SDXL")
    card = replay(board, monkeypatch, text, {"creation": INTENT})
    assert card["kind"] == "proposal", card
    assert "不能附加参考图" in card["risks"][-1]
    _, change = apply(board, card)
    assert change["request"]["frameDefaults"]["imageService"] == plugin.CHOICE
    card = replay(board, monkeypatch, "全程本机，" + text, {"creation": INTENT})
    assert card["kind"] == "clarification"


def test_series_session_requires_confirmation_even_when_authorized(session_canvas, local, monkeypatch):
    import json
    from time import monotonic, sleep
    from types import SimpleNamespace
    from little_crew.runtime import director_dialogue

    plugin.configure(local)
    key = register()
    api, canvas = session_canvas
    canvas.update(boardId="board1", edits={}, selected=None)
    canvas["request"]["additions"] = []
    session = create(api, canvas)

    def stream(client, messages, *, before_request, **_):
        before_request()
        arguments = {"creation": {**INTENT, "output": "frames"}, "continueGoal": True}
        yield {"tool_calls": [{"id": "local-series", "function": {
            "name": "edit_canvas", "arguments": json.dumps(arguments)}}]}

    monkeypatch.setattr(api.director, "service_ready", lambda _: True)
    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    code, reply = message(api, session, MESSAGE, workflowVersion=2, preferModel=True,
                          modelId="fixture", automation="authorized")
    assert code == 200 and reply["kind"] == "model-running"
    deadline = monotonic() + 6
    while (state := api.director_sessions.state(session["id"]))["running"]:
        assert monotonic() < deadline
        sleep(.01)
    card, = state["pending"]
    assert card["riskTier"] == "high" and not card["autoRun"] and not api.runs.all()
    code, change = approval(api, session, card, selectedNodeIds=[])
    assert code == 200 and change["reuseBoard"] == "board1"
    assert [ep["request"]["episodeId"] for ep in change["episodePlans"]] == ["E01", "E02"]
    assert all(ep["request"]["frameDefaults"]["imageService"] == key for ep in change["episodePlans"])
    assert not api.runs.all()


def test_comfy_episode_proposal(board, local, monkeypatch):
    plugin.configure(local)
    key = register()
    monkeypatch.setattr(board[0].director, "service_ready", lambda _: True)
    card = replay(board, monkeypatch, MESSAGE, {"creation": INTENT})
    assert card["kind"] == "proposal", card
    _, change = apply(board, card)
    assert len(change["episodePlans"]) == 2
    for item in change["episodePlans"]:
        req = item["request"]
        assert req["frameDefaults"] == {"imageService": key, "comfyInput": "layout"}
        assert "shot.image" in req["products"]
        assert not set(req["products"]).intersection({"scene.image", "prop.image", "character.anchor_set"})
        assert not any(node["artifact"] in {"scene.image", "prop.image", "character.anchor_set"}
                       for node in build_engine_plan(req)["nodes"])


@pytest.mark.parametrize("extra", [{"channel": "cloud"}, {"imageService": "comfyui:wf-" + "0"*64},
                                   {"sourceKind": "image"}, {"imageService": "registry-image:still"}])
def test_refuse_conflicting_series(board, local, monkeypatch, extra):
    plugin.configure(local)
    register()
    monkeypatch.setattr(board[0].director, "service_ready", lambda _: True)
    card = replay(board, monkeypatch, MESSAGE, {"creation": {**INTENT, **extra}})
    assert card["kind"] == "clarification", card


@pytest.mark.parametrize("service, mode", [
    ("comfyui:wf-a", "layout"), ("comfyui:sdxl-unknown", "layout"),
    ("registry-image:a", "layout"), ("comfyui:wf-" + "0"*64, "text"),
    ("comfyui:wf-" + "0"*64, None), ("", "layout")])
def test_invalid_frame_defaults(service, mode):
    defaults = {"imageService": service}
    if mode:
        defaults["comfyInput"] = mode
    with pytest.raises(ValueError, match="首帧抽检"):
        build_engine_plan({"episodeId": "E01", "manual": True, "frameDefaults": defaults})


def test_local_expansion_only_targets_new_frames():
    settings = {"imageService": "comfyui:wf-" + "0"*64, "comfyInput": "layout", "visionModel": "review"}
    nodes = [{"id": a + ":01", "artifact": a} for a in ("shot.image", "scene.image", "character.anchor_set")]
    result = frame_edits({"frameDefaults": settings}, {"nodes": nodes})
    assert result == {"shot.image:01": {**settings, "vision": True}}


def test_local_takeover_keeps_backend_without_mutating_user_edit(local):
    from little_crew.runtime.engine_canvas import engine_workflow
    plugin.configure(local)
    service = register()
    defaults = {"imageService": service, "comfyInput": "layout"}
    req = {"script": "[场1] 站台\n@林夏 等车。", "shotCount": 2, "pace": "fast",
           "products": ["shot.image"], "frameDefaults": defaults}
    plan = build_engine_plan(req)
    frame = next(n["id"] for n in plan["nodes"] if n["artifact"] == "shot.image")
    original = {frame: {"prompt": "逆光"}}
    _, workflow = engine_workflow(dict(plan=req, target=frame, confirmedHash=plan["hash"], edits=original),
                                  validate_dispatch=False)
    params = next(n["params"] for n in workflow["nodes"] if n["id"] == frame)
    assert params["imageService"] == service and params["comfyInput"] == "layout"
    assert original == {frame: {"prompt": "逆光"}}


def test_season_takeover_resume_and_retake(local, tmp_path, monkeypatch):
    from io import BytesIO
    from pathlib import Path
    from uuid import uuid4
    import re
    from PIL import Image
    from little_crew.api.server import ApiServer, episode_series_dir
    from little_crew.runtime import comfy_jobs as jobs
    from little_crew.runtime.series_characters import save_asset

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "tools" / "experiments"))
    from comfy_season_smoke import run_season, guarded_submit
    # Keep the test's service and all series records private.
    for key, leaf in (("OUT_ROOT", "out"), ("SERIES_ROOT", "out")):
        monkeypatch.setenv("LITTLE_CREW_" + key, str(tmp_path / leaf))
    plugin.configure(local)
    model = register()
    api = ApiServer()
    monkeypatch.setattr(jobs, "_check", lambda *_: None)
    monkeypatch.setattr(api.director, "service_ready", lambda _: True)
    series = str(uuid4())
    folder = tmp_path / "out/_workflow_media"
    folder.mkdir(parents=True, exist_ok=True)
    refs = [uuid4().hex + ".png" for _ in range(2)]
    for ref, color in zip(refs, ("blue", "yellow")):
        Image.new("RGB", (128, 128), color).save(folder / ref)
    asset = save_asset(episode_series_dir({"seriesKey": series}), folder, {
        "image": refs[0], "episode": "E01", "label": "车站",
        "sheet": {"name": "林夏", "promptFragment": "黑色短发，黑色书包。"}})
    prompts = {}

    def respond(endpoint, path, body=None, **kwargs):
        if path == "/queue":
            return dict(queue_running=[], queue_pending=[])
        if path == "/upload/image":
            name = re.search(rb'filename="([^"]+)"', body)[1].decode()
            return dict(type="input", subfolder="LittleCrew", name=name)
        if path == "/prompt":
            task = str(len(prompts) + 1)
            graph = body["prompt"]
            assert sum(n["class_type"] == "LoadImage" for n in graph.values()) == 3
            prompts[task] = graph["11"]["inputs"]["filename_prefix"]
            return {"prompt_id": task}
        if path.startswith("/history/"):
            task = path.split("/")[-1]
            item = dict(type="output", filename=prompts[task] + "_00001_.png")
            return {task: {"status": {"completed": True}, "outputs": {"11": {"images": [item]}}}}
        assert path.startswith("/view?")
        name = next(k for k, v in prompts.items() if v in path)
        data = BytesIO()
        Image.new("RGB", (64, 64), (int(name)*20, 20, 40)).save(data, format="PNG")
        return data.getvalue()

    monkeypatch.setattr(jobs, "_request", respond)
    attempts = guarded_submit(jobs, tmp_path, True)
    run_season(api, tmp_path, series, model, refs, asset, True, attempts)
    assert len(prompts) == 7
    import json
    report = json.loads((tmp_path / "final-status.json").read_text("utf8"))
    assert report["framesUsable"] and "未抽检" in report["frameIssue"]
    assert report["frameMetrics"] == {"strict": 0, "usable": 3, "unreviewed": 3, "total": 3}
