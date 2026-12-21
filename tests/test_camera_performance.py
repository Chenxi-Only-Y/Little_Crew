"""Offline coverage for camera, acting and the provider-facing clock."""
from types import SimpleNamespace

import pytest

from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.shot_direction import default_angle, normalize_direction
from little_crew.ir.motion import Beat
from little_crew.runtime import prompt_compiler
from little_crew.runtime.engine_node_cache import shot_signature
from little_crew.runtime.generation_intent import ShotIntent


def shot(**changes):
    row = dict(sceneId="S01", shotId="a", durationSec=4, characters=["宁", "乔"], action="sit",
               cameraMovement="static", shotSize="medium", description="宁坐在乔旁边。",
               direction=dict(beats=[dict(startSec=0, endSec=1.3, action="宁抬眼")]))
    return {**row, **changes}


@pytest.mark.parametrize("changes,expected", [
    ({}, "small"), ({"motionAmplitude": "large"}, "large"),
    ({"action": "run", "shotSize": "full", "cameraMovement": "follow"}, "large"),
    ({"action": "walk", "cameraMovement": "follow"}, "medium"),
])
def test_artist_fills_only_missing_amplitude(changes, expected):
    artist = StoryboardArtistLlm(client=SimpleNamespace(), fixed_counts={"S01": 1}, strict_schema=True)
    shots, errors = artist._to_shots({"shots": [shot(**changes)]},
                                    SimpleNamespace(episode_id="E01", scenes=[dict(id="S01")]))
    assert not errors
    assert shots[0].motion_amplitude == expected


def marked(facing="front"):
    return dict(stage=dict(marks=[dict(who="宁", side="left", depth="mid", facing=facing, level="high"),
                                  dict(who="乔", side="right", depth="mid", facing=facing, level="low")]))


def test_height_needs_a_known_eyeline():
    d = marked()
    assert default_angle("medium", "stand", ["宁", "乔"], direction=d) == "eye_level"
    d["eyeline"] = dict(character="宁", target="乔", visibility="in")
    assert default_angle("medium", "stand", ["宁", "乔"], direction=d) == "high_angle"
    d["eyeline"].update(character="乔", target="宁")
    assert default_angle("medium", "stand", ["宁", "乔"], direction=d) == "low_angle"
    assert default_angle("insert", "sit", ["宁"], direction=dict(startState="俯看掌心")) == "high_angle"


def test_advice_obeys_camera_side_and_request_clock():
    row = shot()
    d = row["direction"]
    d.update(**marked(), startContact=["乔", "宁", "额角靠着", "右肩"])
    d["beats"][0]["action"] = "乔睁眼，宁起身，伸出手"
    warnings = ShotIntent(row, 4, ()).warnings(offset=3)
    assert len(warnings) == 2 and all(w.startswith("3 秒") for w in warnings)
    d.update(**marked("back"))
    d["beats"][0]["action"] = "乔睁眼"
    assert not ShotIntent(row, 4, ()).warnings()
    d.update(**marked(), startContact=["乔", "宁", "手搭着", "右肩"])
    assert not ShotIntent(row, 4, ()).warnings()


def test_tone_follows_original_line_in_second_segment():
    first = ShotIntent(shot(), 4, ())
    second = shot(shotId="b", durationSec=2)
    d = second["direction"]
    d["lightCue"] = "路灯扫过鬓角"
    d["beats"][0].update(speaker="宁", line="嗯……", delivery="气声，尾音放轻")
    model = "doubao-seedance-2.0"
    pair = (first, ShotIntent(second, 2, ()), ("宁和乔", "乔和宁"), model)
    text, meta = prompt_compiler.paired_video(*pair, duration=6, audio=True)
    assert "4–5.3 秒" in text and text.count("宁：「嗯……」") == 1
    assert text.count("气声，尾音放轻") == 1 and "路灯扫过鬓角" in text
    assert meta["task"]["segments"][1]["taskBeats"][0]["line"] == "嗯……"
    silent, _ = prompt_compiler.paired_video(*pair, duration=6, audio=False)
    assert "气声" not in silent
    text, _ = prompt_compiler.video(first, "宁和乔", model, duration=4, audio=True)
    assert "伤损" not in text and "本镜人物" not in text


def test_no_unattached_or_multiline_directions():
    row = shot()["direction"]
    row.update(lightCue="多行\n灯光")
    row["beats"][0]["delivery"] = "无台词"
    parsed = normalize_direction(row, 4, ["宁"])
    assert "lightCue" not in parsed and "delivery" not in parsed["beats"][0]
    with pytest.raises(ValueError):
        Beat(0, 1, action="点头", delivery="气声")


def test_camera_edits_invalidate_the_shot_signature():
    assert shot_signature(shot()) == shot_signature(shot(cameraAngle="eye_level", lensMm=50))
    for changes in (dict(cameraAngle="low_angle"), dict(lensMm=85), dict(motionAmplitude="small")):
        assert shot_signature(shot()) != shot_signature(shot(**changes))


def test_manual_prompt_and_other_profiles_keep_their_controls():
    row = shot(motionAmplitude="medium")
    for model, manual in (("minimax-h3", False), ("doubao-seedance-2.0", True)):
        intent = ShotIntent({**row, "manualMotion": manual}, 4, ())
        text, _ = prompt_compiler.video(intent, "保留肩线上方的空白", model, duration=4, audio=True)
        assert "保留肩线上方的空白" in text and "中等动态" in text


def test_lean_motion_does_not_countermand_a_dolly():
    row = shot(cameraMovement="push_in", motionAmplitude="small")
    text, _ = prompt_compiler.video(ShotIntent(row, 4, ()), "宁看向乔", "doubao-seedance-2.0",
                                    duration=4, audio=True)
    assert "向前移动" in text and "表演幅度：细微" in text and "镜头稳定" not in text
