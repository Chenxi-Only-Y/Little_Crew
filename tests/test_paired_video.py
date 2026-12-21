"""Two storyboard rows, one generated file. No external requests."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from little_crew.runtime import engine_plan, generation_preview, model_gateway, video_88api
from little_crew.runtime.video_pairing import pair_boundary, short_pairs
from little_crew.runtime.shot_handoff import resolve_opening
from little_crew.agent.shot_direction import normalize_direction
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow, reconcile_storyboard
from little_crew.runtime.engine_node_cache import _restore
from little_crew.runtime.workflow_engines import video

MODEL = SimpleNamespace(model_id="doubao-seedance-2.0", display_name="offline",
                        capability=SimpleNamespace(native_audio=True, min_duration_s=4, max_duration_s=10))


def fixture(lengths=(4, 2), cross=False):
    request = dict(script="[场1] 街旁\n@洛野 看手机。\n[场2] 车内\n@洛野 抬头。", shotMode="storyboard",
                   products=["shot.video"], videoInput="text", pairShots=True,
                   videoModel="registry-video:" + MODEL.model_id)
    shots = [dict(shotId=f"id{i}", sceneId=f"SC-E01-00{2 if cross and i else 1}", shotSize="medium",
                  cameraMovement="static", action="sit", durationSec=sec, characters=["洛野"],
                  description="看手机" if i == 0 else "抬头", direction=dict(beats=[
                      dict(startSec=0, endSec=sec, action="看手机" if i == 0 else "抬头",
                           **(dict(speaker="洛野", line="车到了。") if i else {}))])) for i, sec in enumerate(lengths)]
    listing = dict(episodeId="E01", shots=shots, totalSeconds=sum(lengths))
    result = reconcile_storyboard(request, build_engine_plan(request), {"value": listing})
    plan = result["plan"]
    nodes = [n for n in plan["nodes"] if n["artifact"] == "shot.video"]
    body = dict(plan=result["request"], confirmedHash=plan["hash"], target=nodes[0]["id"],
                shot=shots[0], nextShot=shots[1])
    return body, nodes, listing


def fake_backend(monkeypatch):
    def backend(*args, **kwargs):
        return MODEL, object(), None
    monkeypatch.setattr(video, "registered_video_backend", backend)
    monkeypatch.setattr(generation_preview, "registered_video_backend", backend)
    monkeypatch.setattr(model_gateway, "video_adapter", lambda *_: video_88api)


def test_pair_one_request_same_preview_and_render(monkeypatch, tmp_path):
    fake_backend(monkeypatch)
    body, nodes, listing = fixture()
    assert len(nodes) == 1 and "01–02" in nodes[0]["title"]
    assert nodes[0]["savedSeconds"] == 2
    plan, workflow = engine_workflow(body, validate_dispatch=False)
    assert plan["shotCount"] == 2
    node = next(n for n in workflow["nodes"] if n["id"] == body["target"])
    detail = generation_preview.generation_preview(body)
    assert detail["seconds"] == detail["parameters"]["duration"] == 6
    prompt = detail["prompt"]
    assert "4–6 秒：抬头" in prompt and "车到了。" in prompt
    assert detail["generateAudio"] is True and detail["parameters"]["audio"] == "原声对白"
    assert prompt.count("口型同步") == 1 and prompt.count("车到了。") == 1
    assert detail["beats"][1]["startSec"] == 4 and detail["beats"][1]["speaker"] == "洛野"
    assert "换场" not in prompt and "4–4 秒" not in prompt
    assert detail["compilation"]["task"]["segments"][1]["startSec"] == 4
    assert "单一连续镜头" not in prompt
    submit = Mock(return_value="/v1/workflow-media/one.mp4")
    monkeypatch.setattr(model_gateway, "render_video", submit)
    run = SimpleNamespace(node=node, params=node["params"], directory=lambda **kw: tmp_path,
        payload={"shot.list": _restore("shot.list", listing)}, reference_images=lambda: [],
        validate_mentions=lambda *_: None, vision=False, creative_prompt=lambda text: text,
        generation_details=[], providers=[], ffmpeg="ffmpeg")
    result = video._camera(run)
    submit.assert_called_once()
    assert submit.call_args.kwargs["prompt"] == prompt
    assert submit.call_args.kwargs["seconds"] == submit.call_args.kwargs["request_seconds"] == 6
    assert result["shotIds"] == ["id0", "id1"] and result["plannedCutSec"] == 4
    assert result["seconds"] == 6 and result["video"].endswith("one.mp4")


def test_departure_is_not_one_clip_and_stale_preview_is_rejected(monkeypatch):
    fake_backend(monkeypatch)
    _, nodes, _ = fixture(cross=True)
    assert len(nodes) == 2 and all("pairedShot" not in node for node in nodes)
    assert nodes[1]["soloReason"] == "切换场景" and "soloReason" not in nodes[0]
    body, _, _ = fixture()
    with pytest.raises(ValueError, match="切换场景"):
        generation_preview.generation_preview({**body, "nextShot": dict(body["nextShot"], sceneId="S02")})
    body["nextShot"]["direction"]["pairWithPrevious"] = False
    with pytest.raises(ValueError, match="独立生成"):
        generation_preview.generation_preview(body)


def test_silent_pair_keeps_acting_cues_only(monkeypatch):
    fake_backend(monkeypatch)
    body, _, _ = fixture()
    body["edits"] = {body["target"]: {"audioPolicy": "silent"}}
    detail = generation_preview.generation_preview(body)
    assert detail["generateAudio"] is False and detail["parameters"]["audio"] == "静音"
    assert "口型同步" not in detail["prompt"] and "车到了。" in detail["prompt"]
    assert any("单独安排配音" in line for line in detail["warnings"])


@pytest.mark.parametrize("before, after, expected", [
    (dict(transition="dissolve"), {}, "break"),
    (dict(special="long_take"), {}, "solo"),
    (dict(cameraMovement="long_take"), {}, "solo"),
    (dict(special="jump_cut"), {}, "break"),
    ({}, dict(direction=dict(continuesPrevious=False, pairWithPrevious=True)), "break"),
    ({}, dict(direction=dict(stage=dict(axis="reset"))), "axis"),
    ({}, dict(characters=["乙"]), "cast"),
    ({}, dict(characters=["乙"], shotSize="reaction"), "reaction"),
    ({}, dict(characters=[], shotSize="insert"), "detail"),
    (dict(cutOnAction=True), {}, "motion"),
    ({}, dict(direction=dict(pairWithPrevious=False)), "solo"),
])
def test_motivated_cut_boundaries(before, after, expected):
    first = dict(shotId="1", sceneId="S", characters=["甲"])
    second = dict(first, shotId="2")
    assert pair_boundary({**first, **before}, {**second, **after}) == expected


def test_artist_tie_break_preserves_minimum_and_cost_constraints():
    assert normalize_direction({"pairWithPrevious": True}, 2, [])["pairWithPrevious"] is True
    assert not normalize_direction({"pairWithPrevious": "false"}, 2, [])
    layout = [dict(sceneId="S", durationSec=3) for _ in range(3)]
    layout[1]["pairBefore"] = "artist"
    assert short_pairs(layout, 4, 10, video_88api.submission_duration) == {1: 2}
    layout[0]["durationSec"] = layout[1]["durationSec"] = 4
    assert short_pairs(layout, 4, 10, video_88api.submission_duration) == {2: 1}


def test_explicit_axis_inheritance_preserves_manual_marks_and_detects_swaps():
    marks = [dict(who="甲", side="left", depth="mid"), dict(who="乙", side="right", depth="mid")]
    first = dict(shotId="1", sceneId="S", action="sit", characters=["甲", "乙"],
                 shotSize="two_shot", direction=dict(stage=dict(marks=marks)))
    second = dict(first, shotId="2", direction=dict(continuesPrevious=True, stage=dict(axis="match")))
    assert resolve_opening({}, second, first)["direction"]["stage"]["marks"] == marks
    assert resolve_opening({}, dict(second, shotSize="close"), first) == dict(second, shotSize="close")
    swapped = [dict(marks[0], side="right"), dict(marks[1], side="left")]
    second["direction"]["stage"]["marks"] = swapped
    assert pair_boundary(first, second) == "conflict"
    opened = resolve_opening({}, second, first)
    assert "左右" in opened["stagingWarnings"][0] and opened["direction"]["stage"]["marks"] == swapped
    second["direction"]["stage"]["axis"] = "reverse"
    assert pair_boundary(first, second) == "reaction"


def test_hand_and_contact_conflicts_split_without_overwriting_authored_actions():
    prop = dict(character="甲", propId="key", prop="钥匙", hand="left")
    first = dict(shotId="1", sceneId="S", characters=["甲", "乙"],
                 direction=dict(endHoldings=[prop], endContact=["甲", "乙", "搭着", "右肩"]))
    second = dict(first, shotId="2", direction=dict(continuesPrevious=True, startContact=[],
                  startHoldings=[dict(prop, hand="right")], pairWithPrevious=True))
    assert pair_boundary(first, second) == "conflict"
    opened = resolve_opening({}, second, first)
    assert len(opened["stagingWarnings"]) == 2
    assert opened["direction"]["startHoldings"][0]["hand"] == "right"


def test_pair_odd_and_preview_guards(monkeypatch):
    fake_backend(monkeypatch)
    body, nodes, _ = fixture((2, 3, 5))
    assert len(nodes) == 2 and "pairedShot" not in nodes[1] and nodes[1]["params"]["shotNumber"] == 3
    assert generation_preview.generation_preview(body)["seconds"] == 5
    with pytest.raises(ValueError, match="不匹配"):
        generation_preview.generation_preview({**body, "nextShot": body["shot"]})
    assert len(fixture((6, 6))[1]) == 2
    monkeypatch.setattr(engine_plan, "video_pairing_profile", lambda _: (4, 15, video_88api.submission_duration))
    with pytest.raises(ValueError, match="上限"):
        generation_preview.generation_preview(fixture((2, 9))[0])
    with pytest.raises(ValueError, match="文生视频"):
        build_engine_plan({**body["plan"], "videoInput": "auto"})
    assert len([n for n in build_engine_plan({**body["plan"], "pairShots": False})["nodes"]
                if n["artifact"] == "shot.video"]) == 3


@pytest.mark.parametrize("lengths,lo,hi,expected", [
    ([4, 4], 4, 15, {}),
    ([4.1, 4.1], 4, 15, {}),  # rounding alone is insufficient
    ([3.8, 4.2], 4, 15, {1: 1}),
    ([3.9, 4], 4, 15, {}),  # rounded pair still needs 8 seconds
    ([4, 2, 2, 5], 4, 15, {2: 4}),
    ([3, 2, 2, 3], 4, 15, {1: 3, 3: 3}),
    ([2, 9, 3], 4, 10, {}),
    ([2, 8], 4, 10, {1: 2}),
    ([4, 4], 5, 10, {1: 2}),
    ([2, 2], 5, 10, {1: 5}),
    ([2, 0, 3], 4, 15, {}),
])
def test_cost_aware_pairs(lengths, lo, hi, expected):
    layout = [dict(sceneId="S", durationSec=s) if s else dict(sceneId="S") for s in lengths]
    assert short_pairs(layout, lo, hi, video_88api.submission_duration) == expected


def test_actual_channel_floor_and_scene_tie_break():
    layout = [dict(sceneId=scene, durationSec=s) for scene, s in zip("AAB", (4, 3, 4))]
    assert short_pairs(layout, 3, 10, video_88api.submission_duration) == {1: 1}
    assert short_pairs(layout, 3, 10, lambda s: max(3, int(s))) == {}


def test_model_range_changes_and_unpaired_short(monkeypatch):
    fake_backend(monkeypatch)
    monkeypatch.setattr(engine_plan, "video_pairing_profile", lambda _: (4, 10, video_88api.submission_duration))
    body, nodes, _ = fixture((2, 9))
    assert len(nodes) == 2
    assert nodes[0]["soloReason"] == "合并超时长上限"
    detail = generation_preview.generation_preview(body)
    assert detail["seconds"] == 2 and detail["parameters"]["duration"] == 4
    monkeypatch.setattr(engine_plan, "video_pairing_profile", lambda _: (5, 10, video_88api.submission_duration))
    body, nodes, _ = fixture((4, 4))
    assert len(nodes) == 1
    with pytest.raises(ValueError, match="无法节省"):
        generation_preview.generation_preview(body)


def test_replay_38_seconds():
    lengths = (4, 2, 3, 5, 2, 4, 3, 4, 2, 3, 3, 3)
    _, nodes, _ = fixture(lengths)
    assert len(nodes) == 7
    assert sum(n.get("savedSeconds", 0) for n in nodes) == 11
    assert [s["id"] for n in nodes for s in (n["shotIdentity"], n.get("pairedShot")) if s] == [
        f"id{i}" for i in range(12)]
