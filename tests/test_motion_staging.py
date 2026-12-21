"""P1–P3 use authored fixtures only. No suppliers, credentials, images or Blender needed."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from little_crew.agent.roles.previs import PrevisAgentLlm
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.shot_direction import motion_segment, normalize_direction
from little_crew.ir.motion import VideoTask
from little_crew.runtime import prompt_compiler
from little_crew.runtime.engine_node_cache import shot_signature
from little_crew.runtime.frame_direction import compile_frame
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.shot_handoff import resolve_opening
from little_crew.runtime.workflow_engines.video import _review_plan


def shot():
    return dict(shotId="1", sceneId="S01", characters=["林", "周"], durationSec=4, description="林停在门前",
                cameraMovement="static", cameraAngle="eye_level", shotSize="medium", stylePreset="live_action",
                action="stand", transition="cut", direction=dict(
                    startState="林在门前，周坐在檐下", endState="林低头", propRefs=[dict(propId="letter", prop="信")],
                    stage=dict(space="frame", distance="far", marks=[
                        dict(who="林", side="left", depth="mid", facing="right"),
                        dict(who="周", side="right", depth="far", level="low"),
                        dict(who="信", side="center", depth="near")]),
                    beats=[dict(startSec=0, endSec=1, action="周抬手", phase="trigger"),
                           dict(startSec=1.5, endSec=3, action="林嘴角轻颤", phase="react",
                                look=["林", "周"], focus=["信", "周"]),
                           dict(startSec=3, endSec=4, action="林低头", phase="settle", look=["林", "away"])]))


def fight():
    row = dict(shot(), cameraMovement="follow", shotSize="full")
    row["direction"] = dict(actionIntent="evade", stage=dict(duel=["林", "周"], distance="reach"),
                            beats=[dict(startSec=0, endSec=1, phase="prepare", action="林沉肩"),
                                   dict(startSec=1, endSec=2, phase="commit", action="周侧身让开",
                                        keyAction=True, track=["林", "周"], speed="snap", tempo="burst"),
                                   dict(startSec=2, endSec=4, phase="settle", action="周补半步站稳")])
    return row


def compile_clip(row, *, first=False, reference=False, seconds=4):
    intent = ShotIntent(row, seconds, ("起始帧",) if first else (), has_video=reference, first_frame=first)
    return prompt_compiler.video(intent, row["description"], "doubao-seedance-2.0", duration=5, audio=False)


def test_fixed_storyboard_handoff():
    draft = SimpleNamespace(episode_id="E01", scenes=[dict(scene_id="S01", characters=["林", "周"],
                                                        text="林探身，周让开。", staging="action")])
    artist = StoryboardArtistLlm(client=SimpleNamespace(), fixed_counts={"S01": 1}, strict_schema=True)
    instructions = artist._build_prompt(draft)
    assert instructions.count("direction.stage.duel") == 1 and "focus:" in instructions
    draft.scenes[0]["staging"] = "performance"
    assert "direction.stage.duel" not in artist._build_prompt(draft)
    rows, issues = artist._to_shots({"shots": [fight()]}, draft)
    assert not issues and len(rows) == 1
    assert rows[0].as_dict()["direction"] == fight()["direction"]
    assert "从跟随林转跟周" in compile_clip(rows[0].as_dict())[0]


def test_exchange_survives_storyboard_and_covers_the_actual_crossing():
    draft = SimpleNamespace(episode_id="E01", scenes=[dict(scene_id="S01", characters=["林", "周"],
                                                        text="林出拳，周格挡。", staging="action")])
    artist = StoryboardArtistLlm(client=SimpleNamespace(), fixed_counts={"S01": 1}, strict_schema=True)
    assert "exchange:" in artist._build_prompt(draft)
    row = dict(fight(), cameraMovement="truck_right")
    d = row["direction"]
    d["actionIntent"] = "contact"
    key = d["beats"][1]
    del key["action"]
    key["exchange"] = ["挥拳", "抬臂挡开"]
    rows, issues = artist._to_shots({"shots": [row]}, draft)
    assert not issues
    saved = rows[0].as_dict()
    text, meta = compile_clip(saved)
    assert text.count("林挥拳，周抬臂挡开") == 1
    assert "相碰后分开" in text and "近景比远景" not in text and "无遮挡" in text
    assert saved["direction"] == normalize_direction(d, 4, row["characters"])
    assert "exchange" not in text
    positions, note = _review_plan(meta, 5, 24)
    assert len(positions) == 5 and 1.5/5 in positions and "不能证实命中" in note
    for variant in (dict(row, manualMotion=True), dict(row, cameraAngle="pov"),
                    dict(row, shotSize="close"), dict(row, direction=dict(d, stage=dict(d["stage"], space="occlusion")))):
        assert "无遮挡" not in compile_clip(variant)[0]
    assert "无遮挡" not in compile_clip(row, reference=True)[0]


@pytest.mark.parametrize("pair", [["扑空"], ["挥拳", ""], [None, "退步"], "错开", ["退步"] * 3])
def test_no_inferred_attack_for_bad_or_unneeded_exchange(pair):
    row = fight()
    key = row["direction"]["beats"][1]
    key["exchange"] = pair
    assert "周侧身让开" in compile_clip(row)[0]
    del key["action"]
    assert len(normalize_direction(row["direction"], 4, row["characters"])["beats"]) == 2
    key["exchange"] = ["探身", "侧移"]
    text, _ = compile_clip(row)
    assert "林探身，周侧移" in text and "错开未碰" in text and "挥拳" not in text
    row["direction"]["stage"]["duel"] = ["林", "陌生人"]
    assert "侧移" not in compile_clip(row)[0]


def test_reaction_and_focus_follow_the_original_beat_clock():
    row = shot()
    before = deepcopy(row)
    text, meta = compile_clip(row, seconds=2)
    assert "0.75–1.5 秒：反应，林看向周，焦点从信转至周，林嘴角轻颤" in text
    assert "林移开视线" in text and text.count("主运镜：") == 1 and "锁定机位" in text
    assert "推进" not in text.split("主运镜：")[1]
    assert row == before
    segment = meta["task"]["segments"][0]
    assert segment["taskBeats"][1]["focus"] == ["信", "周"]
    assert segment["shot"]["beats"][1]["startSec"] == 1.5 and segment["taskBeats"][1]["startSec"] == .75
    assert segment["shot"]["stage"] == row["direction"]["stage"]
    second = dict(row, shotId="2")
    task = VideoTask((motion_segment(row, 2), motion_segment(second, 2)), 5, allow_multi=True).as_dict()
    assert task["segments"][1]["taskBeats"][1]["startSec"] == 2.75
    del row["direction"]["beats"][1]["focus"]
    assert compile_clip(row, seconds=2)[1]["task"]["sha256"] != meta["task"]["sha256"]
    assert shot_signature(row) != shot_signature(before)


@pytest.mark.parametrize("bad", ["same", "missing", "ambiguous", "outside", "extra", "malformed"])
def test_focus_requires_two_known_depths(bad):
    row = shot()
    d = row["direction"]
    marks = d["stage"]["marks"]
    if bad == "same":
        marks[-1]["depth"] = "far"
    elif bad == "missing":
        del d["propRefs"]
    elif bad == "ambiguous":
        marks.append(dict(marks[-1], side="left"))
    elif bad == "outside":
        d["eyeline"] = dict(character="林", target="周", visibility="out")
    elif bad == "extra":
        d["beats"][0]["focus"] = ["林", "周"]
    else:
        d["beats"][1]["focus"] = [{"x": 1}, []]
    text, meta = compile_clip(row)
    assert "焦点从" not in text
    assert all("focus" not in b for b in meta["task"]["segments"][0]["taskBeats"])


def test_no_double_label_or_retarget_after_a_bad_beat():
    row = fight()
    d = row["direction"]
    d["beats"][1]["endSec"] = 8
    assert "短促爆发" not in compile_clip(row)[0]
    assert "track" not in str(motion_segment(row, 4).beats())
    d["beats"][1]["endSec"] = 2
    d["beats"][0]["keyAction"] = True
    d["stage"]["duel"] = ["林", "路人"]
    cleaned = normalize_direction(d, 4, row["characters"])
    assert "tempo" not in str(cleaned) and "duel" not in cleaned["stage"]
    assert normalize_direction(cleaned, 4, row["characters"]) == cleaned


def test_offscreen_change_of_gaze_does_not_add_a_subject():
    row = dict(shot(), characters=["林"], shotSize="close")
    row["direction"]["eyeline"] = dict(character="林", target="周", visibility="out")
    text, _ = compile_clip(row)
    assert "林看向画外周" in text and "周居" not in text and "本镜人物：林、周" not in text


@pytest.mark.parametrize("style,phrase", [
    ("live_action", "支撑脚"), ("game_cg", "躯干传力"), ("anime_3d", "攻守轮廓"), ("korean_webtoon", "轮廓对比"),
])
def test_exchange_has_one_camera_and_one_style(style, phrase):
    text, meta = compile_clip(dict(fight(), stylePreset=style), seconds=3)
    assert phrase in text and text.count("表演：") == 1 and text.count("主运镜：") == 1
    assert "林主动，周应对" in text and "从跟随林转跟周" in text
    assert text.count("错开未碰") == 1
    assert "短促爆发" in text and "快速起落" in text and "0.75–1.5 秒" in text
    assert meta["motion"]["startSec"] == .75 and meta["motion"]["endSec"] == 1.5
    assert "火花" not in text and "命中" not in text and "停顿" not in text and "接触" not in text
    assert text.count("周侧身让开") == 1 and "周补半步站稳" in text


@pytest.mark.parametrize("tempo,label", [("pause", "短暂停顿"), ("slow", "慢动作")])
def test_tempo_does_not_retime_or_override_action_cut(tempo, label):
    row = fight()
    row["direction"]["beats"][1]["tempo"] = tempo
    text, meta = compile_clip(row)
    assert label in text and meta["task"]["tailHoldSec"] == 1
    text, meta = compile_clip(dict(row, cutOnAction=True))
    assert label not in text and meta["motion"]["endSec"] == 4


def test_body_review_sees_recovery_instead_of_only_the_start_of_the_step():
    row = fight()
    text, meta = compile_clip(row)
    positions, note = _review_plan(meta, 5, 24)
    assert "屈膝缓冲" in text and "固定地标" in note and "待核" in note
    assert [5*t for t in positions] == pytest.approx([0, 1.25, 1.5, 2.5, 4.5])
    text, meta = compile_clip(dict(row, shotSize="medium_full"))
    assert "肩胯" in text and "支撑脚" not in text
    assert "落脚" not in _review_plan(meta, 5, 24)[1]
    for variant in (compile_clip(row, reference=True), compile_clip(dict(row, manualMotion=True)),
                    compile_clip(dict(row, cutOnAction=True))):
        positions, note = _review_plan(variant[1], 5, 24)
        assert 5 * positions[3] == pytest.approx(2.15)
    assert "落脚" not in _review_plan(compile_clip(row, reference=True)[1], 5, 24)[1]


def test_selected_reference_syncs_to_authored_exchange_and_preserves_shot():
    from little_crew.runtime.workflow_engines.video import cloud_detail

    model = SimpleNamespace(model_id="doubao-seedance-2.0-fast", display_name="Seedance",
                            capability=SimpleNamespace(native_audio=False))
    params = {"videoModel": "registry-video:" + model.model_id,
              "motionReference": dict(startMs=500, endMs=4000, beatMs=1250, mode="action")}
    row = dict(fight(), cameraMovement="static")
    result = cloud_detail(model, params, row, "廊下交手", 4, (1280, 720), 24, ("首帧",), True, False)
    prompt = result["prompt"]
    assert result["stage"] == "图文与视频混合参考"
    assert result["motionReference"]["targetSec"] == 1.5
    assert "片段 0.75 秒落点对应本镜 1.5 秒" in prompt
    assert "锁定机位" in prompt and "周侧身让开" in prompt
    assert "短促爆发" not in prompt and "从跟随" not in prompt
    assert "图片 1 为起始帧" not in prompt


def test_precedence():
    row = fight()
    for text in (compile_clip(row, reference=True)[0], compile_clip(dict(row, manualMotion=True))[0]):
        assert "短促爆发" not in text and "从跟随" not in text and "支撑脚" not in text
        assert "周侧身让开" in text
    text, meta = compile_clip(dict(row, cameraMovement="static"))
    assert "从跟随" not in text and "快速起落" not in text and "锁定机位" in text
    assert any("不跟拍" in note for note in meta["decisions"])
    assert "开场调度" not in compile_clip(row, first=True)[0]
    assert "开场调度" not in compile_clip(dict(row, cameraAngle="pov"))[0]
    assert "支撑脚" not in compile_clip(dict(row, shotSize="close"))[0]


def test_no_added_screen_effect_unless_authored():
    row = fight()
    for authored in (False, True):
        if authored:
            row["description"] += "，远处有一道冲击波"
        base, meta = compile_clip(row)
        proposed = base + "\n" + prompt_compiler.CREATIVE_PREFIX + "冲击波掠过"
        text, actual = prompt_compiler.finish_video(base, proposed, meta)
        assert actual["creativeApplied"] is authored
        assert ("冲击波" in text) is authored


def test_previs_and_still_use_only_opening_marks():
    row = shot()
    prompts = [PrevisAgentLlm(client=SimpleNamespace())._render(row)[0]]
    for mode in ("standard", "compact"):
        node = dict(framePromptMode=mode)
        opening = dict(row, frameDecision=compile_frame(row, node))
        prompts.append(prompt_compiler.still(ShotIntent(opening, 4, ()), node, [], "", [])[0])
        assert "开场调度" not in prompt_compiler.still(ShotIntent(opening, 4, ()), node, [], "", [], previs=True)[0]
    for prompt in prompts:
        assert "周居右后景低位" in prompt and "林居左中景朝右" in prompt
        assert "嘴角轻颤" not in prompt and "焦点从" not in prompt


def test_continuity_advisories_do_not_change_story():
    left, right = shot(), dict(shot(), shotId="2")
    left["direction"].update(stage=dict(travel=["周", "left"]), eyeline=dict(character="林", target="周", side="left"))
    left["direction"].pop("beats")
    right["direction"].update(continuesPrevious=True, stage=dict(axis="match", travel=["周", "right"]),
                              eyeline=dict(character="周", target="林", side="left"))
    def warnings(row):
        return ShotIntent(resolve_opening({}, row, left), 4, ()).warnings()
    assert "移动方向" in warnings(right)[0]
    assert not warnings(dict(right, sceneId="S02"))
    right["direction"]["stage"]["axis"] = "reverse"
    assert "视线同向" in warnings(right)[0]
    right["direction"]["continuesPrevious"] = False
    assert not warnings(right)
    assert "stagingWarnings" not in right


@pytest.mark.parametrize("event,expected", [
    ("contact", "相碰后分开"), ("bind", "持续相抵"), ("stop", "主动收住"), ("evade", "错开未碰"),
])
def test_declared_result_and_visible_aftermath(event, expected):
    row = fight()
    d = row["direction"]
    d.update(actionIntent=event, endFacts=[dict(character="周", wardrobe="右袖湿透")])
    d["beats"][1]["action"] = "两袖交错"
    text, _ = compile_clip(row)
    assert expected in text and "右袖湿透" in text
    later = dict(row, shotId="2", direction=dict(continuesPrevious=True))
    assert resolve_opening({}, later, row)["direction"]["startFacts"] == d["endFacts"]
    if event == "contact":
        assert "相碰后分开" not in compile_clip(dict(row, cutOnAction=True))[0]


def test_focus_then_reaction_uses_same_five_frames_and_respects_overrides():
    row = shot()
    def review(source):
        return _review_plan(compile_clip(source, seconds=2)[1], 5, 24)
    positions, note = review(row)
    assert len(positions) == 5 and "清晰度" in note
    assert any(.75 <= t * 5 <= 1.5 for t in positions)
    assert not review(dict(row, manualMotion=True))[1]
    del row["direction"]["beats"][1]["focus"]
    assert "反应" in review(row)[1]
    row["direction"]["beats"][2]["phase"] = "react"
    assert not review(row)[1]


def test_new_axis_or_broken_gaze_does_not_inherit_an_opening_eyeline():
    left, right = shot(), dict(shot(), shotId="2")
    left["direction"]["eyeline"] = dict(character="林", target="周", side="left")
    right["direction"].update(continuesPrevious=True, eyeline=dict(character="周", target="林"))
    def eye():
        return resolve_opening({}, right, left)["direction"]["eyeline"].get("side")
    assert eye() is None
    left["direction"]["beats"].pop()
    assert eye() == "right"
    right["direction"]["stage"]["axis"] = "reset"
    assert eye() is None
