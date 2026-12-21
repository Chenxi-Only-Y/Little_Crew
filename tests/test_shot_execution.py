"""Offline checks at the actual video preview / submission boundary."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from little_crew.agent.shot_motion import motion_cue
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.prompt_compiler import CREATIVE_PREFIX, _check_transfer, finish_video, still
from little_crew.runtime.shot_execution import direct, prompt_affected, storyboard
from little_crew.runtime.shot_handoff import resolve_opening
from little_crew.runtime.video_pairing import pair_boundary, pair_saving, short_pairs
from little_crew.runtime.workflow_engines.video import cloud_detail, prepare_shot


def shot(n, seconds=4, **direction):
    direction.setdefault("beats", [dict(startSec=0, endSec=seconds, action="站定")])
    return dict(shotId=str(n), sceneId="S", durationSec=seconds, direction=direction,
                characters=["林澈", "许禾"], description="街边长椅", cameraMovement="static",
                shotSize="medium", action="sit")


def compile_request(row, other=None, *, duration=None):
    model = SimpleNamespace(model_id="doubao-seedance-2.0", display_name="offline",
                            capability=SimpleNamespace(native_audio=True))
    prepared, original = prepare_shot({"output": "shot.video"}, row, None)
    paired = None if other is None else (other, other["description"], [])
    seconds = row["durationSec"] + (other["durationSec"] if other else 0)
    return cloud_detail(model, {}, prepared, original, duration or seconds, (1280, 720), 24, (), False, False,
                        paired=paired)


def test_reaction_motivates_unmarked_push_and_yields_to_authored_move():
    beats = [dict(startSec=0, endSec=1, action="车灯扫过"),
             dict(startSec=1, endSec=2.5, action="许禾抬头", phase="react", acting=["许禾", "眨眼"]),
             dict(startSec=2.5, endSec=4, action="林澈站起")]
    row = dict(shot(1, beats=beats), cameraMovement="push_in")
    assert "1–2.5 秒，定焦" in compile_request(row)["prompt"]
    assert motion_cue(row, beats, 4, referenced=True)["startSec"] == 2.5
    row["direction"]["moveOnBeat"] = 1
    assert motion_cue(row, beats, 4)["startSec"] == 0
    row["cameraMovement"] = "static"
    assert "锁定机位" in compile_request(row)["prompt"]


def test_action_stop_has_advice_not_retiming():
    row = shot(1, 5, actionIntent="stop", beats=[
        dict(startSec=0, endSec=1, action="落脚", phase="react", acting=["许禾", "皱眉"]),
        dict(startSec=1, endSec=3, action="站定", phase="settle"),
        dict(startSec=3, endSec=5, action="保持", phase="settle")])
    original = deepcopy(row)
    assert "1–5 秒连续收势" in compile_request(row)["warnings"][0]
    assert row == original
    assert "3–7 秒连续收势" in ShotIntent(row, 5, ()).warnings(offset=2)[0]
    row["direction"]["importance"] = "emotion"
    assert not compile_request(row)["warnings"]


def test_preserve_hand_and_reaction_without_repetition():
    row = dict(shot(1, beats=[dict(startSec=0, endSec=4, action="许禾伸手，林澈握住",
                                    interaction=["许禾", "林澈", "左手", "握住，低头看她"])]),
               shotSize="medium_close", colorPreset="warm_gold")
    text = compile_request(row)["prompt"]
    assert text.count("握住") == 1 and "林澈低头看她" in text
    assert "手部接触" in text and "胸部以上" not in text and "sunlight" not in text


def test_match_gaze_reaches_prompt_without_propagating_stale_direction():
    a = shot(1, eyeline=dict(character="林澈", target="许禾", side="left"))
    b = shot(2, continuesPrevious=True, stage={"axis": "match"},
             eyeline=dict(character="许禾", target="林澈", visibility="out"))
    opened = resolve_opening({}, b, a)
    assert "许禾看向画外右侧的林澈" in compile_request(opened)["prompt"]
    c = dict(b, shotId="3")
    assert "handoff" not in resolve_opening({}, c, opened)
    b["direction"]["eyeline"]["side"] = "left"
    assert pair_boundary(a, b) == "conflict"
    assert "视线同向" in resolve_opening({}, b, a)["stagingWarnings"][0]
    assert "handoff" not in resolve_opening({}, b, dict(a, special="jump_cut"))


def test_different_prop_on_same_hand_rejects_joint_request():
    prop = dict(propId="key", character="林澈", prop="钥匙", hand="right")
    a = shot(1, 2, endHoldings=[prop])
    b = shot(2, 4, startHoldings=[dict(prop, prop="手机", propId="phone")], pairWithPrevious=True)
    assert pair_boundary(a, b) == "conflict"
    with pytest.raises(ValueError, match="切点状态冲突"):
        compile_request(a, b)
    b["direction"]["startHoldings"][0]["hand"] = "left"
    assert pair_boundary(a, b) == "artist"


def test_two_shots_audit_clock_dialogue_and_second_camera():
    a = dict(shot(1, 2), cameraMovement="push_in")
    b = shot(2, 4, beats=[dict(startSec=0, endSec=4, speaker="林澈", line="车到了。\n走吧。", sound="车铃")])
    detail = compile_request(a, b)
    text, meta = detail["prompt"], detail["compilation"]
    assert meta["transfer"] == [dict(shotId="1", beats=1, dialogue=0), dict(shotId="2", beats=1, dialogue=1)]
    assert "2–6 秒" in text and "车铃" in text
    for missing in ("车到了。", "车铃", "站定"):
        with pytest.raises(ValueError):
            _check_transfer(text.replace(missing, ""), meta["task"], audio=True)
    for extra in ("镜头推进", "林澈：「车到了。\n走吧。」"):
        assert finish_video(text, text + "\n" + CREATIVE_PREFIX + extra, meta)[0] == text
    assert finish_video(text, "替换全部", meta)[0] == text
    with pytest.raises(ValueError, match="时长与请求不一致"):
        compile_request(a, b, duration=7)
    b["direction"]["beats"][0]["speaker"] = "错误姓名"
    with pytest.raises(ValueError, match="台词未进入"):
        compile_request(a, b)


@pytest.mark.parametrize("lengths,saving", [((4, 5), 0), ((2, 5), 2), ((2, 9), 0),
                                          ((2, 4.2), 0), ((float("nan"), 5), 0)])
def test_pairing_checks_floor_and_adapter_underfill(lengths, saving):
    def submit(s):
        return max(4, int(s))
    assert pair_saving(*lengths, 4, 10, submit) == saving
    assert not short_pairs([dict(sceneId="", durationSec=t) for t in lengths], 4, 10, submit)


def bench_cut():
    a = shot(1, endContact=["许禾", "林澈", "额角贴着", "右肩"], endExpression=["许禾", "眼皮微垂"],
             endLight={"source": "路灯", "state": "on"}, endFacts=[dict(character="许禾", injury="左眉擦伤")],
             endMarks=[dict(who="林澈", side="right", depth="mid", facing="front"),
                       dict(who="许禾", side="left", depth="mid", facing="front")])
    gesture = "许禾缓缓靠在林澈的右肩上"
    b = dict(shot(2, continuesPrevious=True, stage={"axis": "match"}, beats=[
        dict(startSec=0, endSec=2, action=gesture, speaker="林澈", line="车到了。"),
        dict(startSec=2, endSec=4, action="林澈收起手机")]), description=gesture)
    return a, b


def test_opening_matches_across_still_and_submission_without_copying_future_beats():
    a, b = bench_cut()
    b["direction"].update(endLight={"source": "路灯", "state": "off"}, cutReason="切至车内")
    original = deepcopy([a, b])
    row = resolve_opening({}, b, a)
    node = {"output": "shot.image", "params": {}}
    prepared, brief = prepare_shot(node, row, None)
    frame, meta = still(ShotIntent(prepared, 4, ()), node, [b["description"], "中景", "夜晚街边"], brief, [])
    assert "夜晚街边" in frame
    res = compile_request(row)
    clip = res["prompt"]
    plans = storyboard([a, b])
    assert meta["executionPlans"][0]["opening"] == plans[1]["opening"] == res["compilation"]["executionPlans"][0]["opening"]
    for text in (frame, clip):
        assert all(s in text for s in ("林澈居右", "许禾居左", "眼皮微垂", "左眉擦伤", "路灯亮着", "额角贴着"))
        assert b["description"] not in text and "切至车内" not in text
    assert all(s not in frame and s in clip for s in ("路灯未亮", "林澈收起手机", "维持靠肩姿势", "车到了。"))
    assert clip.count("车到了。") == 1
    assert res["compilation"]["task"]["segments"][0]["taskBeats"][0]["action"] == "许禾维持靠肩姿势"
    assert [a, b] == original


def test_inheritance_is_one_cut_and_uses_marks_only_on_matching_axis():
    a, b = bench_cut()
    c = shot(3, continuesPrevious=True, stage={"axis": "match"})
    plans = storyboard([a, b, c])
    assert plans[1]["fromShotId"] == "1" and not plans[2]["opening"]
    assert "fromShotId" not in plans[2]
    b["direction"]["stage"]["axis"] = "reverse"
    assert "stage" not in resolve_opening({}, b, a)["handoff"]
    for changed in (dict(b, sceneId="other"), dict(b, direction={"continuesPrevious": False})):
        assert not storyboard([a, changed])[1]["opening"]
    assert resolve_opening({"inputMode": "manual"}, b, a) == b
    assert storyboard([a, None, b])[1]["warnings"]


def test_contact_and_expression_yield_to_opening_and_face_visibility():
    a, b = bench_cut()
    a["direction"]["endMarks"][1]["facing"] = "back"
    assert "startExpression" not in resolve_opening({}, b, a)["handoff"]
    b["direction"].update(startState="两人已经分开", startExpression=["许禾", "睁大眼"])
    assert "startContact" not in resolve_opening({}, b, a)["direction"]
    assert "expression" not in storyboard([a, b])[1]
    b["direction"]["stage"]["axis"] = "reset"
    assert storyboard([a, b])[1]["expression"] == "许禾睁大眼"


def test_editorial_notes_do_not_force_split_or_replace_authored_state():
    a, b = bench_cut()
    a["direction"]["beats"][0].update(speaker="林澈", line="车到了。")
    b["direction"].update(startFacts=[dict(character="许禾", injury="右眉擦伤")], pairWithPrevious=True)
    opened = resolve_opening({}, b, a)
    assert opened["direction"]["startFacts"] == b["direction"]["startFacts"]
    assert all(x in "".join(opened["stagingWarnings"]) for x in ("伤痕", "台词相同"))
    assert pair_boundary(a, b) == "artist"
    b["direction"]["openingLight"] = {"source": "路灯", "state": "off"}
    assert pair_boundary(a, b) == "conflict"
    assert storyboard([a, b])[1]["openingLight"] == "路灯未亮"


@pytest.mark.parametrize("guard", ["manualMotion", "locked", "side", "actor", "video", "release", "extra"])
def test_repeated_action_requires_exact_contact_and_unlocked_motion(guard):
    a, b = bench_cut()
    row = resolve_opening({}, b, a)
    beat = row["direction"]["beats"][0]
    if guard in ("manualMotion", "locked"):
        row[guard] = True
    elif guard == "side":
        beat["action"] = beat["action"].replace("右肩", "左肩")
    elif guard == "actor":
        beat["action"] = "林澈缓缓靠在许禾的右肩上"
    elif guard == "release":
        row["direction"]["startContact"] = []
    elif guard == "extra":
        beat["action"] += "，抬手擦泪"
    actual, plan = direct(ShotIntent(row, 4, (), has_video=guard == "video"))
    assert not plan["choices"] and actual.shot == row


def test_contact_accent_uses_request_clock_but_respects_manual_time():
    row = dict(shot(2, beats=[dict(startSec=0, endSec=1, action="许禾停步"),
        dict(startSec=1, endSec=2.5, action="许禾伸手，林澈握住", interaction=["许禾", "林澈", "左手", "握住，低头看她"]),
        dict(startSec=2.5, endSec=4, action="林澈抬头")]), cameraMovement="push_in")
    assert not prompt_affected(shot(1), still=True) and not prompt_affected(shot(1), still=False)
    assert prompt_affected(row, still=False) and not prompt_affected(row, still=True)
    result = compile_request(shot(1, 2), row)
    plan = result["compilation"]["executionPlans"][1]
    assert plan["choices"] and plan["accent"]["startSec"] == 3 and plan["accent"]["endSec"] == 4.5
    assert "3–4.5 秒，定焦" in result["prompt"]
    row["direction"]["moveOnBeat"] = 1
    assert not storyboard([row])[0]["choices"]
    assert "0–1 秒，定焦" in compile_request(row)["prompt"]
