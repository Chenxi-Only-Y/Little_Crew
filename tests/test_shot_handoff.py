"""Shot state must travel through the storyboard, not serial media dependencies."""
from copy import deepcopy
from dataclasses import replace

from PIL import Image
import pytest

from little_crew.agent.shot_direction import normalize_direction, remap_direction_props
from little_crew.runtime import node_workflow_roles
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow, reconcile_storyboard
from little_crew.runtime.engine_node_cache import shot_signature
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.generation_preview import generation_preview
from little_crew.runtime.node_workflow import execute_node_workflow
from little_crew.runtime.series_continuity import shot_look
from little_crew.runtime.shot_handoff import inherit_opening, resolve_opening, state_facts
from little_crew.runtime.workflow_text_artifacts import apply_text_edit, editable_fields

BAG = {"propId": "bag", "prop": "行李袋"}
KEY = {"propId": "key", "prop": "钥匙"}
HOLD = {**KEY, "character": "林夏", "hand": "right"}


def pair():
    left = {"shotId": "sh01", "sceneId": "S1", "characters": ["林夏"], "direction": {
        "endState": "林夏站在灯下。", "endHoldings": [HOLD], "propRefs": [BAG, KEY],
        "endFacts": [{"character": "林夏", "wardrobe": "黄色雨衣，帽兜垂在颈后", "pose": "抬起左手"},
                     {**BAG, "position": "长椅左侧"}, {"environment": "雨停，路灯亮起"}]}}
    right = {"shotId": "sh02", "sceneId": "S1", "characters": ["林夏"], "direction": {
        "propRefs": [BAG, KEY], "continuesPrevious": True, "endFacts": [{"environment": "路灯熄灭"}]}}
    return deepcopy((left, right))


def test_carry_by_subject_and_preserve_authored_ending():
    left, right = pair()
    result = inherit_opening(right, left)
    assert (left, right) == pair()
    assert result["handoff"]["fromShotId"] == left["shotId"]
    assert len(result["handoff"]["startFacts"]) == 4
    assert result["direction"]["startHoldings"][0]["hand"] == "right"
    assert "林夏开场放下帽兜" in " ".join(shot_look({}, result))
    text = ShotIntent(result, 5, ()).video("", duration=5, audio=False)
    assert "镜末需达到的状态：环境：路灯熄灭" in text
    assert "右手持「钥匙」" in text
    assert "路灯熄灭" not in " ".join(state_facts(result))


@pytest.mark.parametrize("boundary", ["other_scene", "time_jump", "jump_cut", "fade", "manual", "free", "adopt"])
def test_breaks_do_not_propagate(boundary):
    left, right = pair()
    del right["direction"]["continuesPrevious"]
    node = {}
    if boundary == "other_scene":
        right["sceneId"] = "S2"
    elif boundary == "time_jump":
        right["direction"]["continuesPrevious"] = False
    elif boundary in ("jump_cut", "fade"):
        left["transition"] = boundary
    else:
        node = {"manual": {"inputMode": "manual"}, "free": {"freeCreation": True},
                "adopt": {"adoptReference": True}}[boundary]
    assert resolve_opening(node, right, left) == right


def test_filter_absent_characters_reused_prop_ids_and_explicit_corrections():
    left, right = pair()
    other = {**right, "characters": ["小何"], "direction": {"propRefs": [{**BAG, "prop": "相机包"}]}}
    result = inherit_opening(other, left)
    assert state_facts(result) == ["环境：雨停，路灯亮起"]
    assert not result["direction"].get("startHoldings")
    right["direction"]["startFacts"] = [{"character": "林夏", "wardrobe": "长风衣"}, {**BAG, "position": "车门旁"}]
    node = {"continuityEdits": {"sh02": [{**HOLD, "hand": "left"}]}}
    resolved = resolve_opening(node, right, left)
    assert resolved["direction"]["startHoldings"][0]["hand"] == "left"
    assert "startHoldings" not in resolved["handoff"]
    assert state_facts(resolved) == ["林夏穿戴：长风衣", "行李袋位置：车门旁", "环境：雨停，路灯亮起"]


def test_legacy_opening_never_replaces_current_text_or_emptied_hands():
    left, right = pair()
    del left["direction"]["endFacts"]
    assert inherit_opening(right, left)["direction"]["startState"] == "林夏站在灯下。"
    right["direction"] = {"startState": "林夏已经坐下。"}
    assert inherit_opening(right, left) == right
    right["direction"] = normalize_direction({"startHoldings": []}, 5, ["林夏"])
    assert inherit_opening(right, left) == right


def test_authored_opening_overrides_conflicting_wardrobe_pose_and_hand():
    left, right = pair()
    left["direction"]["endFacts"][0]["wardrobe"] = "帽子戴起"
    right["direction"]["startState"] = "林夏放下帽兜，双手插在口袋里。"
    merged = resolve_opening({}, right, left)
    assert state_facts(merged) == ["行李袋位置：长椅左侧", "环境：雨停，路灯亮起"]
    assert "startHoldings" not in merged["direction"]
    assert "放下帽兜" in " ".join(shot_look({}, merged))


def test_legacy_prop_only_seen_mid_shot_does_not_break_the_cut():
    left, right = pair()
    left["direction"] = {"propRefs": [BAG, {"propId": "watch", "prop": "手表"}],
                         "endState": "林夏双手插兜，行李袋立在脚边。"}
    right["direction"] = {"propRefs": [BAG]}
    assert inherit_opening(right, left)["direction"]["startState"] == left["direction"]["endState"]
    left["direction"]["endState"] = "林夏举起手表。"
    assert inherit_opening(right, left) == right


def test_only_consumed_fields_change_the_next_signature():
    left, right = pair()
    signature = shot_signature(right, left)
    left["description"] = "只改上一镜首帧"
    left["direction"]["beats"] = [{"action": "举起手"}]
    assert shot_signature(right, left) == signature
    left["direction"]["endFacts"][1]["position"] = "门外"
    assert shot_signature(right, left) != signature
    right["direction"]["continuesPrevious"] = False
    assert shot_signature(right, left) == shot_signature(right)


def test_fact_contract_and_text_edits():
    left, _ = pair()
    raw = left["direction"]
    raw["endFacts"].extend([{"character": "无此人", "pose": "走来"}, {**BAG, "prop": "钱包", "position": "地上"}])
    mapped = remap_direction_props(raw, {("bag", "行李袋"): "bag2"})
    normalized = normalize_direction(mapped, 5, left["characters"])
    assert len(normalized["endFacts"]) == 4
    assert normalized["endFacts"][2]["propId"] == "bag2"
    data = {"shots": [{**left, "direction": normalized}]}
    field = next(x for x in editable_fields("shot.list", data) if x["value"] == "长椅左侧")
    revised = apply_text_edit("shot.list", data, {field["id"]: "长椅右侧"})
    assert revised["shots"][0]["direction"]["endFacts"][2]["position"] == "长椅右侧"
    with pytest.raises(ValueError, match="100"):
        apply_text_edit("shot.list", data, {field["id"]: "长" * 101})


def test_replan_only_changes_the_consuming_neighbor_and_not_the_next_cut():
    req = {"script": "[场1] 站台\n@林夏 站在灯下。", "shotMode": "storyboard", "products": ["shot.image"]}
    base = build_engine_plan(req)
    a, b = pair()
    c = {**deepcopy(b), "shotId": "sh03"}
    from little_crew.agent.episode_showrunner import plan_episode_outline
    scene = plan_episode_outline(req["script"], "E01", None)["scenes"][0]["id"]
    for row in [a, b, c]:
        row["sceneId"] = scene
    result = {"value": {"shots": [a, b, c]}}
    first = reconcile_storyboard(req, base, result)
    a["direction"]["endFacts"][0]["wardrobe"] = "白色外套"
    second = reconcile_storyboard(first["request"], first["plan"], result)
    before, after = (item["plan"]["shotLayout"] for item in [first, second])
    assert before[0]["signature"] != after[0]["signature"]
    assert before[1]["signature"] != after[1]["signature"]
    assert before[2] == after[2]
    assert reconcile_storyboard(second["request"], second["plan"], result) is None


def test_canvas_preview_and_real_render_use_same_boundary(tmp_path, monkeypatch):
    original = node_workflow_roles.ROLE_RUNNERS["storyboard_artist"]
    left, right = pair()

    def storyboard(run):
        listing = original(run)
        return replace(listing, shots=tuple(replace(s, characters=("林夏",), direction=source["direction"])
                                            for s, source in zip(listing.shots, (left, right), strict=True)))

    monkeypatch.setitem(node_workflow_roles.ROLE_RUNNERS, "storyboard_artist", storyboard)
    req = {"script": "[场1] 站台\n@林夏 站在灯下。", "shotCount": 2, "products": ["shot.image"]}
    plan = build_engine_plan(req)
    target = "shot.image:shot-002"
    body = {"plan": req, "confirmedHash": plan["hash"], "target": target}
    _, graph = engine_workflow(body)
    image = tmp_path / "frame.png"
    Image.new("RGB", (96, 64), "blue").save(image)
    calls = []

    def render(payload):
        calls.append(payload["prompt"])
        return image

    nodes = execute_node_workflow(graph, media_root=tmp_path / "media", cache_dir=tmp_path / "cache",
                                  render_image=render)["nodes"]
    assert nodes[target]["status"] == "ready", nodes[target]
    a, b = nodes["shot.list:E01"]["value"]["shots"]
    preview = generation_preview({**body, "shot": b, "previousShot": a})
    actual = nodes[target]["value"]["generationDetails"][-1]
    assert preview["handoff"] == actual["handoff"]
    assert preview["continuityFacts"] == actual["continuityFacts"]
    assert len(calls) == 1
    for text in (calls[0], preview["prompt"]):
        assert all(s in text for s in ["长椅左侧", "路灯亮起", "抬起左手", "放下帽兜", "右手持「钥匙」"])
        assert "路灯熄灭" not in text
