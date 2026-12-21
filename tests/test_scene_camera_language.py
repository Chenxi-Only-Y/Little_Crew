"""Rehearse the same exchange through the board, still, motion and previs paths."""
from types import SimpleNamespace

import pytest

from little_crew.agent.roles.previs import PrevisAgentLlm, normalize_layout
from little_crew.agent.roles.script_rules import StoryboardArtistRules
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.shot_direction import blocking_framing, normalize_direction
from little_crew.runtime.frame_direction import compile_frame
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime import prompt_compiler


def board(text):
    draft = dict(episodeId="E01", scenes=[dict(id="S01", text=text, characters=["林", "周"])])
    result = StoryboardArtistRules()(runtime=None, envelope=SimpleNamespace(payload={
        "script.final": draft, "workflow.storyboardDriven": True}))
    return [s.as_dict() for s in result.output["shot.list"].shots]


def test_rise_reverse_and_return():
    rows = board("林和周并排坐在候车室。【中景，平拍】林起身。"
                 "【过肩，俯拍，65mm】周坐着抬眼。【仰拍，过肩，65mm】林低头看周。"
                 "【特写，平视】周嘴角微动。")
    assert [s["cameraAngle"] for s in rows] == ["high_angle", "eye_level", "over_shoulder",
                                               "over_shoulder", "eye_level"]
    assert rows[0]["lensMm"] == 35
    for row, label, opposite, tilt in [(rows[2], "俯拍", "仰拍", 20), (rows[3], "仰拍", "俯拍", -20)]:
        assert "【" not in row["description"]
        shot = {**row, "frameDecision": compile_frame(row, {})}
        intent = ShotIntent(shot, row["durationSec"], ())
        first, _ = prompt_compiler.still(intent, {}, [], "", [])
        compact, _ = prompt_compiler.still(intent, {"framePromptMode": "compact"}, [], "", [])
        moving, _ = prompt_compiler.video(intent, row["description"], "h3", duration=intent.seconds, audio=False)
        preview, _ = PrevisAgentLlm(client=SimpleNamespace())._render(row)
        for text in (first, compact, moving, intent.still(row["description"])):
            assert "过肩" in text and label in text and opposite not in text and "65mm" in text
        assert f"分镜视点：过肩镜头，从肩后看，{label}" in preview and "65mm" in preview
        assert f"angle_deg={tilt}" in preview
        assert "角度数值：0°" not in moving and row["description"] in preview
        layout = normalize_layout(row, dict(angle_deg=-tilt, lens_mm=24))
        assert layout["shot"]["angle_deg"] == tilt and layout["shot"]["lens_mm"] == 65


def test_model_missing_angles_only_supply_motivated_defaults():
    rows = board("林和周在站台相遇。林跑向车门。周停下。")
    for row in rows:
        row.pop("cameraAngle")
    rows[-1].update(shotSize="full", cameraAngle="eye_level")
    artist = StoryboardArtistLlm(client=SimpleNamespace(), fixed_counts={"S01": 3}, strict_schema=True)
    shots, errors = artist._to_shots({"shots": rows}, SimpleNamespace(episode_id="E01", scenes=[dict(id="S01")]))
    assert not errors
    assert [s.camera_angle for s in shots] == ["high_angle", "low_angle", "eye_level"]
    rows[0]["direction"] = {"continuesPrevious": True}
    rows[1].update(cameraAngle="over_shoulder", direction={"pitch": "low_angle"})
    shots, errors = artist._to_shots({"shots": rows}, SimpleNamespace(episode_id="E01", scenes=[dict(id="S01")]))
    assert not errors and shots[0].camera_angle == "eye_level" and shots[1].direction["pitch"] == "low_angle"


@pytest.mark.parametrize("slate", ["过肩，顶拍", "过肩，主观", "平拍，仰拍"])
def test_ambiguous_slate_is_not_silently_dropped(slate):
    with pytest.raises(ValueError):
        blocking_framing(f"【{slate}】林侧身", "medium", direction={})


def test_previs_signed_pitch_and_old_boards():
    assert normalize_direction({"pitch": "invented"}, 4, []) == {}
    shot = dict(shotSize="medium", cameraAngle="pov", direction={"pitch": "low_angle"}, angleDeg=33)
    assert normalize_layout(shot, {})["shot"]["angle_deg"] == -33
    assert normalize_layout({"shotSize": "medium"}, {"angle_deg": -11})["shot"]["angle_deg"] == -11
    assert normalize_layout(dict(shot, cameraAngle="eye_level"), {"angle_deg": -11})["shot"]["angle_deg"] == 0
    assert normalize_layout(dict(shot, cameraAngle="bird_eye"), {})["shot"]["angle_deg"] == 80
