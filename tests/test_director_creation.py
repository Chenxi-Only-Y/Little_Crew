"""Offline contract and canvas checks for goal-based creation."""
from copy import deepcopy

import pytest

from little_crew.agent.workbench_director import WORKFLOW_TOOLS
from little_crew.api.server import ApiServer
from little_crew.runtime import director_creation as routes, director_dialogue
from little_crew.runtime.engine_canvas import build_engine_plan

SCHEMA = next(t["function"]["parameters"] for t in WORKFLOW_TOOLS if t["function"]["name"] == "edit_canvas")


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setattr(routes.role_overrides, "model_choices", lambda: [{"configured": True, "id": "mock-text"}])
    monkeypatch.setattr(routes.canvas_models, "image_model_choices", lambda: [])
    def model(mode, seconds, configured=True):
        return dict(id="registry-video:" + mode, title=mode, videoModes=["video." + mode],
                    configured=configured, minDurationS=3, maxDurationS=seconds)
    monkeypatch.setattr(routes.canvas_models, "registered_video_choices",
                        lambda: [model("t2v", 40, False), model("t2v", 10), model("i2v", 8)])
    return ApiServer(), {"request": {"episodeId": "E02", "manual": True}, "edits": {}}


def propose(board, output="video", *, attachments=(), targets=(), **fields):
    api, context = board
    intent = {"output": output, "prompt": "女孩在雨中等车", **fields}
    original = deepcopy(context)
    director_dialogue._valid_arguments({"creation": intent}, SCHEMA)
    card = routes.propose_creation(api.director, context, build_engine_plan(context["request"]),
                                   intent, targets=set(targets), attachments=list(attachments))
    assert context == original and not api.runs.all()
    return card


def apply(board, card, **options):
    api, context = board
    assert card["kind"] == "proposal" and not card["autoRun"]
    assert card["diff"][0]["label"] == "制作路径"
    status, change = api.director.apply({"id": card["id"], "context": context, "confirmed": True, **options})
    assert status == 200 and not api.runs.all()
    request = change["request"]
    plan = build_engine_plan(request)
    assert plan["hash"] == change["nextPlanHash"]
    assert request["episodeId"] == "E02"
    return plan, request, change["edits"]


@pytest.mark.parametrize("output", ["text", "image", "video"])
def test_single_goal_only_creates_one_sketch(board, output):
    plan, _, edits = apply(board, propose(board, output))
    node, = plan["nodes"]
    assert node["freeCreation"] and node["engine"] == output
    assert edits[node["id"]]["sourceText"] == "女孩在雨中等车"
    if output == "video":
        assert edits[node["id"]]["videoInput"] == "text"
        assert edits[node["id"]]["videoModel"] == "registry-video:t2v"


def test_director_preserves_user_location_across_generated_headings(board):
    api, context = board
    intent = {"output": "frames", "script": "idea", "continuity": ["scene"], "shots": 2,
              "prompt": "女孩独自在青石老站台，雨夜等车。"}
    card = routes.propose_creation(api.director, context, build_engine_plan(context["request"]),
                                   intent, targets=set(), attachments=[], user_message="女孩在青石站台，等末班车。")
    _, req, _ = apply(board, card)
    assert req["sceneOrigin"] == "青石站台"
    req["productionScenes"] = [{"id": "S01", "index": 1, "heading": "外景·青石老站台·雨夜", "text": "等车。"}]
    plan = build_engine_plan(req)
    location = next(n["sceneBinding"] for n in plan["nodes"] if n["artifact"] == "scene.image")
    assert location["location"] == "青石站台" and location["weather"] == "雨天"


def test_explicit_copy_to_video_keeps_seconds(board):
    plan, _, edits = apply(board, propose(board, draftFirst=True, seconds=7))
    text, video = plan["nodes"]
    assert video["inputs"] == [text["id"]] and video["seconds"] == 7
    assert edits[video["id"]]["videoInput"] == "text"
    assert edits[text["id"]]["model"] == "mock-text"


def test_image_to_video_reuses_mention(board):
    ctx = board[1]
    ctx["request"]["additions"] = [{"id": "pic", "artifact": "shot.image", "freeCreation": True,
                                    "position": {"x": 0, "y": 0}}]
    ref = "shot.image:manual-pic"
    ctx["edits"][ref] = {"sourceText": "保留原图"}
    plan, _, edits = apply(board, propose(board, targets=[ref], seconds=6))
    image, clip = plan["nodes"]
    assert image["id"] == ref and edits[ref] == ctx["edits"][ref]
    assert clip["seconds"] == 6 and clip["inputs"] == [ref]
    assert edits[clip["id"]]["videoModel"] == "registry-video:i2v"
    assert edits[clip["id"]]["videoInput"] == "auto"
    assert propose(board, targets=[ref], seconds=9)["kind"] == "clarification"
    with pytest.raises(ValueError):
        propose(board, sourceId="unrelated", targets=[ref])


@pytest.mark.parametrize("fields", [
    {"seconds": 1}, {"sourceId": "unknown"}, {"videoModel": "kenburns"},
    {"videoModel": "registry-video:i2v"}, {"shots": 1}, {"autoRun": True},
    {"output": "text", "continuity": ["character"]}, {"script": "attachment"},
    {"continuity": ["review.verdict"]}, {"seconds": True},
])
def test_invalid_or_incompatible_intent_rejected(board, fields):
    with pytest.raises(ValueError):
        propose(board, **fields)
    assert not board[0].director._pending


@pytest.mark.parametrize("inputs", [{"seconds": 11}, {"multiShot": True}, {"shots": 3}])
def test_multi_shot_without_unrequested_roles(board, inputs):
    plan, request, _ = apply(board, propose(board, **inputs))
    assert plan["awaitingStoryboard"] and request["videoInput"] == "text"
    assert set(request["products"]) == {"script.draft", "script.planning", "script.final", "shot.list", "shot.video"}
    assert request.get("productionShotTarget") == inputs.get("shots")
    assert request.get("productionSeconds") == inputs.get("seconds")


def test_studio_uses_per_shot_routing_with_dual_model(board, monkeypatch):
    monkeypatch.setattr(routes.canvas_models, "registered_video_choices", lambda: [
        dict(id="registry-video:dual", title="dual", videoModes=["video.t2v", "video.i2v"],
             minDurationS=4, maxDurationS=10, configured=True)])
    card = propose(board, continuity=["character"], shots=4, seconds=20)
    assert "按需首帧" in card["diff"][0]["after"]
    plan, request, _ = apply(board, card)
    assert request["videoInput"] == "smart" and plan["smartVideoModel"] == "registry-video:dual"


def test_studio_roles_and_raw_script(board):
    text = "[场1] 站台\n@林夏 在等车。"
    plan, request, _ = apply(board, propose(board, continuity=["character"], shots=4, seconds=20,
        attachments=[{"kind": "text", "text": text}], script="attachment"))
    assert request["script"] == text and request["scriptMode"] == "direct"
    assert set(request["products"]) == {"script.final", "shot.list", "character.sheet", "character.anchor_set",
                                        "shot.image", "shot.video"}
    assert request["videoModel"] == "registry-video:i2v"
    assert plan["awaitingStoryboard"]


def test_existing_project_partial_confirmation_and_multi_episode(board):
    ctx = board[1]
    ctx["request"] = {"script": "[场1] 码头\n@林夏 等车。", "episodeId": "E02", "shotMode": "storyboard",
                      "products": ["script.final", "character.sheet"], "scriptMode": "direct"}
    before = build_engine_plan(ctx["request"])
    ids = {node["id"] for node in before["nodes"]}
    card = propose(board, "frames", script="current", continuity=["scene", "prop"])
    target = next(row["id"] for row in card["affected"] if row["id"].startswith("shot.list:"))
    plan, req, _ = apply(board, card, selectedNodeIds=[target])
    assert ids <= {node["id"] for node in plan["nodes"]}
    assert "shot.video" not in req["products"]
    assert propose(board, "frames", script="idea")["kind"] == "clarification"
    assert [c["message"] for c in propose(board, "series")["choices"]] == ["/分集", "/整季"]


def test_cloud_duration_survives_compilation_and_local_limit_stays(board):
    from little_crew.runtime.engine_canvas import engine_workflow
    from little_crew.runtime.node_workflow import validate_engine_node

    plan, request, edits = apply(board, propose(board, seconds=8))
    body = dict(plan=request, confirmedHash=plan["hash"], edits=edits)
    _, workflow = engine_workflow(body, validate_dispatch=False)
    node, = workflow["nodes"]
    assert node["seconds"] == 8
    assert validate_engine_node(node, {}) == node["id"]
    with pytest.raises(ValueError, match="时长"):
        validate_engine_node({**node, "seconds": 11}, {})
    with pytest.raises(ValueError, match="时长"):
        validate_engine_node({**node, "params": {}}, {})
    with pytest.raises(ValueError, match="确认"):
        engine_workflow(body)


def test_unavailable_text_model_never_passes_through_input(board, monkeypatch):
    monkeypatch.setattr(routes.role_overrides, "model_choices", lambda: [])
    assert propose(board, "text")["kind"] == "clarification"
    assert not board[0].director._pending


def test_missing_image_model_with_ref_does_not_discard_reference(board):
    ctx = board[1]
    ctx["request"]["additions"] = [{"id": "scene", "artifact": "scene.image", "position": {"x": 0, "y": 0}}]
    assert propose(board, "image", sourceId="scene.image:manual-scene")["kind"] == "clarification"


def test_cannot_commit_incompatible_duration_and_shot_count(board):
    with pytest.raises(ValueError):
        propose(board, shots=3, seconds=50)


def test_script_direction_is_not_lost(board):
    _, req, edits = apply(board, propose(board, "storyboard", script="attachment",
                         attachments=[{"kind": "text", "text": "[场1] 站台\n@林夏 等车。"}]))
    assert "女孩在雨中等车" in edits["shot.list:E02"]["prompt"]
    assert not {"shot.image", "shot.video"} & set(req["products"])


@pytest.mark.parametrize("suffix", ["：干净线稿", "，水彩上色"])
def test_studio_creation_persists_style_and_location_without_overriding_user(board, suffix):
    _, request, _ = apply(board, propose(board, "frames", shots=2, continuity=["scene"],
                                        prompt="《末班车》E01，清透手绘二维漫剧风格" + suffix))
    assert request["sceneContinuity"] and request["style"] == "清透手绘二维漫剧风格"
    board[1]["request"].update(style="剪纸", sceneContinuity=False)
    _, user, _ = apply(board, propose(board, "frames", shots=2, continuity=["scene"], style="手绘"))
    assert user["style"] == "剪纸" and user["sceneContinuity"] is False


def test_series_style_is_a_fallback_only_for_related_episodes():
    goal = {"prompt": "站台等车", "continuity": ["scene"]}
    assert routes.creation_style(goal, {}, "透明水彩") == "透明水彩"
    assert routes.creation_style({**goal, "style": "线稿"}, {}, "透明水彩") == "线稿"
    assert not routes.creation_style(goal, {"visualBible": {"stylePreset": "hk_film"}}, "透明水彩")
    assert not routes.creation_style({"prompt": "不要电影写实风格"}, {}, "透明水彩")


def test_structured_style_reaches_video_and_still_prompt(board):
    from little_crew.runtime.workflow_engines.video import prepare_shot
    from little_crew.runtime.node_workflow_roles import build_image_prompt
    _, request, _ = apply(board, propose(board, "frames", style="透明水彩", shots=2))
    node = {"projectStyle": request["style"], "params": {"prompt": "女孩转身"}}
    shot = {"stylePreset": "live_action"}
    prepared, text = prepare_shot(node, shot, None)
    assert not prepared["stylePreset"] and "透明水彩" in text
    assert "透明水彩" in build_image_prompt(node, "站台")
    assert shot["stylePreset"] == "live_action"
    fixed, _ = prepare_shot({"visualBible": {"stylePreset": "hk_film"}}, shot, None)
    assert fixed["stylePreset"] == "hk_film"
