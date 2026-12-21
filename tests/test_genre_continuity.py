"""No network. Scripted model replies test contracts, never autonomous quality."""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from little_crew.agent.llm import LlmClient, LLMReply
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.shot_direction import normalize_direction
from little_crew.runtime.engine_node_cache import shot_signature
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.shot_handoff import resolve_opening
from little_crew.runtime.video_pairing import pair_boundary
from little_crew.runtime.workflow_engines.video import cloud_detail, prepare_shot


def row(n, **direction):
    return dict(sceneId="S01", shotId=str(n), durationSec=4, shotSize="medium",
                characters=["林澈", "许禾"], description="两人在路灯下", cameraMovement="static",
                action="sit", direction={"beats": [dict(startSec=0, endSec=4, action="抬眼")], **direction})


def marks(a="left", b="right"):
    return [dict(who="林澈", side=a, depth="mid"), dict(who="许禾", side=b, depth="near")]


def generate(rows, mode, effort=None):
    client = LlmClient("deepseek-flash", api_key="offline-test", max_retries=0)
    if effort:
        client.model_parameters["reasoningEffort"] = effort
    client.require_license = Mock()
    client._post_with_retry = Mock(return_value=LLMReply(text=json.dumps({"shots": rows})))
    artist = StoryboardArtistLlm(client=client, strict_schema=True, fixed_counts={"S01": len(rows)})
    scene = dict(scene_id="S01", characters=rows[0]["characters"], text=rows[0]["description"], sceneMode=mode)
    result = artist(envelope=SimpleNamespace(payload={"script.final":dict(episodeId="E01", scenes=[scene])}), runtime=None)
    client._post_with_retry.assert_called_once()
    return result, client._post_with_retry.call_args.args[1]


def compile_shot(row, previous=None):
    shot = resolve_opening({}, row, previous)
    prepared, original = prepare_shot(dict(output="shot.video"), shot, None)
    model = SimpleNamespace(model_id="doubao-seedance-2.0", display_name="offline",
                            capability=SimpleNamespace(native_audio=True))
    return cloud_detail(model, {}, prepared, original, row["durationSec"], (1280,720), 24, (), False, False)


@pytest.mark.parametrize("effort", [None, "high", "none"])
def test_romance_carries_contact_and_dialogue_without_burning_json_budget(effort):
    first = row(1, endContact=["许禾","林澈","额角靠着","右肩"], endExpression=["许禾","闭眼"])
    second = row(2, continuesPrevious=True, beats=[
        dict(startSec=0,endSec=2,action="林澈低头",speaker="林澈",line="车到了。"),
        dict(startSec=2,endSec=4,action="许禾睁眼",speaker="许禾",line="嗯……",delivery="气声")])
    result, body = generate([first, second], "romance", effort)
    assert result.ok, result.error_message
    assert body["max_tokens"] == 32768
    assert body["thinking"]["type"] == ("disabled" if effort == "none" else "enabled")
    if effort != "none":
        assert body["reasoning_effort"] == "high"
    a,b = (s.as_dict() for s in result.output["shot.list"].shots)
    detail = compile_shot(b,a)
    assert "许禾额角靠着林澈的右肩" in detail["prompt"] and "开场许禾闭眼" in detail["prompt"]
    assert detail["prompt"].count("嗯……") == 1 and "气声" in detail["prompt"]


def test_action_uses_end_positions_even_when_they_differ_from_opening():
    path = Path(__file__).resolve().parents[1] / "docs/skill-preview/rain-exchange.json"
    first = json.loads(path.read_text(encoding="utf8"))
    final = [dict(who=name, side=side, depth="mid")
             for name,side in zip(first["characters"], ["right","left"])]
    first["direction"]["endMarks"] = final
    first["direction"]["endState"] = "两人错身后交换位置"
    second = row(2, continuesPrevious=True, stage=dict(axis="match"))
    second.update(characters=first["characters"],description="雨后木廊，两人回稳")
    result, body = generate([first,second], "action")
    assert result.ok, result.error_message
    assert "stage.duel" in body["messages"][-1]["content"]
    a,b = (s.as_dict() for s in result.output["shot.list"].shots)
    assert "落幅站位" in compile_shot(a)["prompt"]
    assert compile_shot(b,a)["handoff"]["stage"]["marks"] == final
    assert "marks" not in b["direction"]["stage"]


def test_suspense_keeps_key_in_hand_without_revealing_the_next_shot():
    prop = dict(propId="key", prop="铜钥匙")
    held = dict(character="沈青", **prop, hand="right")
    a = row(1, endHoldings=[held], propRefs=[prop], beats=[dict(startSec=0,endSec=4,action="她停在门外",sound="敲门声")])
    b = row(2, continuesPrevious=True, propRefs=[prop], beats=[dict(startSec=0,endSec=4,action="鞋影遮住门缝的光")])
    for shot in (a,b):
        shot.update(description="沈青在门外",characters=["沈青"],action="stand")
    result,_ = generate([a,b], "suspense")
    assert result.ok, result.error_message
    x,y = (s.as_dict() for s in result.output["shot.list"].shots)
    assert "鞋影" not in compile_shot(x)["prompt"]
    detail = compile_shot(y,x)
    assert "鞋影" in detail["prompt"] and detail["handoff"]["startHoldings"][0]["hand"] == "right"


def test_offscreen_closeup_does_not_reintroduce_a_face_from_previous_shot():
    prev = row(1, endExpression=["许禾", "闭眼"])
    shot = row(2, continuesPrevious=True, startFacts=[dict(character="许禾", pose="鞋尖停在左下，身体在画外")])
    shot.update(characters=["许禾"], description="门缝和鞋尖", shotSize="close")
    prompt = compile_shot(shot, prev)["prompt"]
    assert "鞋尖" in prompt and "面部占满画面" not in prompt and "闭眼" not in prompt
    shot["direction"].pop("startFacts")
    shot.update(description="许禾的脸")
    prompt = compile_shot(shot, prev)["prompt"]
    assert "面部占满画面" in prompt and "开场许禾闭眼" in prompt


def test_speed_and_start_on_same_beat_are_compatible():
    shot = row(1, moveOnBeat=2, beats=[
        dict(startSec=0, endSec=1, action="他停住"),
        dict(startSec=1, endSec=4, action="抬眼", speed="ease_out")])
    shot["cameraMovement"] = "push_in"
    detail = compile_shot(shot)
    assert "1–4 秒" in detail["prompt"] and not detail["warnings"]
    shot["direction"]["moveOnBeat"] = 1
    assert any("不会生效" in w for w in compile_shot(shot)["warnings"])


def test_one_hop_travel_and_positions_with_preview_conflicts():
    a = row(1, stage=dict(travel=["林澈","right"]), endMarks=marks("right","left"))
    a.update(action="walk",cutOnAction=True)
    b = row(2, continuesPrevious=True,stage=dict(axis="match"))
    b.update(action="walk",cutOnAction=True)
    out = resolve_opening({},b,a)
    assert out["handoff"]["stage"]["travel"] == ["林澈","right"]
    assert out["handoff"]["stage"]["marks"] == marks("right","left")
    assert shot_signature(b,a) != shot_signature(b)
    assert "handoff" not in resolve_opening({},dict(b,shotId="3"),out)
    for axis in ("reverse","reset"):
        assert "handoff" not in resolve_opening({},row(2,continuesPrevious=True,stage=dict(axis=axis)),a)
    assert "handoff" not in resolve_opening({"inputMode":"manual"}, b,a)
    b["direction"]["stage"].update(marks=marks(), travel=["林澈","left"])
    assert pair_boundary(a,b) == "conflict"
    warnings = resolve_opening({},b,a)["stagingWarnings"]
    assert len(warnings) == 2
    assert "handoff" not in resolve_opening({},b,a)


def test_no_fabricated_marks_or_early_look():
    for invalid in (marks("left","left"), marks()[:1], marks()+marks()):
        assert not normalize_direction(dict(endMarks=invalid), 4, ["林澈","许禾"])
    a = row(1,endExpression=["许禾","微笑"])
    b = row(2,continuesPrevious=True,stage={"marks":[{**marks()[1],"facing":"back"}]})
    assert "handoff" not in resolve_opening({},b,a)


@pytest.mark.parametrize("line", [False, True])
def test_invalid_beat_is_reported_before_submission(line):
    item = row(1)
    item["direction"]["beats"].append(dict(startSec=3,endSec=5,
        **(dict(speaker="许禾",line="嗯……") if line else dict(action="站起"))))
    result, _ = generate([item], "romance")
    assert not result.ok and ("对白未完整保留" if line else "动作节拍未保留") in result.error_message


def test_camera_and_clock_warnings_are_non_blocking_and_relative_to_request():
    data = row(1,moveOnBeat=1,beats=[dict(startSec=0,endSec=2,action="起身"),dict(startSec=2,endSec=4,sound="钟声")])
    data.update(cutOnAction=True)
    issues = ShotIntent(data,4,()).warnings(offset=3)
    assert any("3 秒处主运镜" in m for m in issues)
    assert any("5 秒后" in m for m in issues)
    assert data["cameraMovement"] == "static"
