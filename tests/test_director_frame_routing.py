"""Professional image planning uses registry capabilities and never submits work."""
import pytest

from little_crew.runtime import director_capabilities as caps
from little_crew.runtime.engine_canvas import frame_edits
from test_director_routing import apply, board, replay


ROLES = ["first_frame_designer", "scene_designer", "character_designer", "prop_designer"]
SERIES = dict(output="series", prompt="海边车站", episodes=["清晨等车", "夜晚回家"], shots=3)


def image(key, **changes):
    return {**dict(id="registry-image:" + key, title=key, configured=True, roles=ROLES, maxReferences=8),
            **changes}


@pytest.fixture
def routes(board, monkeypatch):
    images = [image("private", local=True), image("unconfigured", configured=False),
              image("limited", roles=ROLES[:-1]), image("single", maxReferences=1),
              image("shared"), image("custom")]
    monkeypatch.setattr(caps.canvas_models, "image_model_choices", lambda: images)
    monkeypatch.setattr(caps.canvas_models, "canvas_vision_choices", lambda: {
        "verdict": [dict(id="missing", configured=False), dict(id="local", local=True, configured=True),
                    dict(id="judge", configured=True), dict(id="custom-review", configured=True)]})
    return board


def test_series_plan_selects_capable_cloud_and_review_only_when_requested(routes, monkeypatch):
    card = replay(routes, monkeypatch, "做两集，每集三镜，开启首帧抽检",
                  {"creation": dict(SERIES, reviewFrames=True), "continueGoal": True})
    assert not card.get("needsModel") and not card["continueGoal"]
    assert {"label": "参考图与首帧", "after": "registry-image:shared"} in card["diff"]
    assert {"label": "首帧抽检", "after": "judge"} in card["diff"]
    _, change = apply(routes, card)
    for item in change["episodePlans"]:
        req = item["request"]
        assert req["frameDefaults"] == {"imageService": "registry-image:shared", "visionModel": "judge"}
        # Downstream frames created on shot-list expansion inherit the same choices.
        edits = frame_edits(req, {"nodes": [{"artifact": "shot.image", "id": "later"}]})
        assert edits["later"] == {**req["frameDefaults"], "vision": True}


@pytest.mark.parametrize("review", [None, False])
def test_series_no_implicit_review(routes, monkeypatch, review):
    intent = SERIES.copy()
    if review is False:
        routes[1]["request"]["frameDefaults"] = {"visionModel": "custom-review"}
        intent["reviewFrames"] = False
    card = replay(routes, monkeypatch, "做两集，每集三镜", {"creation": intent})
    assert any("未启用" in line for line in card["risks"])
    _, change = apply(routes, card)
    assert change["request"]["frameDefaults"] == {"imageService": "registry-image:shared"}


def test_explicit_model_overrides_only_one_binding(routes, monkeypatch):
    routes[1]["request"]["frameDefaults"] = {"imageService": "registry-image:shared", "visionModel": "custom-review"}
    card = replay(routes, monkeypatch, "做四镜首帧，出图用 registry-image:custom", {"creation": {
        "output": "frames", "prompt": "灯塔", "shots": 4}})
    _, change = apply(routes, card)
    assert change["request"]["frameDefaults"] == {"imageService": "registry-image:custom",
                                                  "visionModel": "custom-review"}


def test_missing_capacity_preserves_pin_and_prevents_continuation(routes, monkeypatch):
    pin = {"imageService": "registry-image:single"}
    routes[1]["request"]["frameDefaults"] = pin
    card = replay(routes, monkeypatch, "做三镜首帧，角色场景保持一致", {"creation": {
        "output": "frames", "prompt": "夜车", "shots": 3, "continuity": ["scene", "character"]},
        "continueGoal": True})
    assert card["needsModel"] and not card["continueGoal"]
    assert any("至少 2 张" in line for line in card["risks"])
    _, change = apply(routes, card)
    assert change["request"]["frameDefaults"] == pin


def test_no_auto_switch_from_comfy_to_cloud(routes, monkeypatch):
    routes[1]["request"]["frameDefaults"] = {"comfyInput": "layout", "imageService": "comfyui:sdxl-base"}
    card = replay(routes, monkeypatch, "做两集，云端生成", {"creation": dict(SERIES, channel="cloud")})
    assert card["kind"] == "clarification"
    assert not routes[0].director._pending


def test_registry_local_endpoint_is_not_cloud(routes):
    model = caps.select_image(routes[0].director, "first_frame_designer", "auto", None, False)
    assert model["id"] == "registry-image:limited"
    assert caps.select_image(routes[0].director, "first_frame_designer", "cloud",
                             "registry-image:private", False) is None
    with pytest.raises(ValueError, match="本机服务"):
        caps.frame_route({"imageService": "registry-image:private"}, {}, [], channel="cloud")


def test_no_local_fallback_or_implicit_review_on_missing_cloud(routes, monkeypatch):
    monkeypatch.setattr(caps.canvas_models, "image_model_choices", lambda: [image("private", local=True)])
    card = replay(routes, monkeypatch, "做三镜首帧", {"creation": {
        "output": "frames", "prompt": "夜车", "shots": 3}, "continueGoal": True})
    assert card["needsModel"] and not card["continueGoal"]
    _, change = apply(routes, card)
    assert not change["request"].get("frameDefaults")
    assert not any(edit.get("imageService") for edit in change["edits"].values())


@pytest.mark.parametrize("destination", ["new", "current"])
def test_episode_brief_creates_only_one_proposal(routes, monkeypatch, destination):
    card = replay(routes, monkeypatch, "做一集站台故事，编排到首帧", {"episode": {
        "format": "漫剧", "theme": "海边车站", "destination": destination, "preproduction": True}})
    assert list(routes[0].director._pending) == [card["id"]]
    _, change = apply(routes, card)
    assert change["request"]["frameDefaults"] == {"imageService": "registry-image:shared"}


def test_missing_review_model_keeps_image_and_stops_followup(routes, monkeypatch):
    monkeypatch.setattr(caps.canvas_models, "canvas_vision_choices", lambda: {"verdict": []})
    card = replay(routes, monkeypatch, "车站两镜首帧，开启抽检", {"creation": {
        "output": "frames", "prompt": "路口", "shots": 2, "reviewFrames": True}, "continueGoal": True})
    assert card["needsModel"] and not card["continueGoal"] and card["frameTarget"] == 2
    _, change = apply(routes, card)
    assert change["request"]["frameDefaults"] == {"imageService": "registry-image:limited"}
