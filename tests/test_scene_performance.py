"""Offline adaptation and performance checks. The model replies are fixed fixtures."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from little_crew.agent.roles.producer_plan import DirectorLlm
from little_crew.agent.roles.script_llm import DramaturgeLlm, ScreenwriterLlm
from little_crew.agent.roles.script_rules import DramaturgeRules, ScreenwriterRules
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.scene_design import plan_scenes
from little_crew.agent.shot_direction import normalize_direction, motion_segment, video_prompt
from little_crew.runtime.workflow_engines.video import cloud_detail, prepare_shot
from little_crew.runtime.workflow_text_artifacts import script_for_edit
from little_crew.runtime.video_88api import request_body

SOURCE = ("晚风夹杂着一丝丝的凉意，让仙女学姐的头发轻轻的晃荡了起来。"
          "她的身体缓缓倾斜，逐渐靠在了洛野的肩膀上。"
          "在这个不属于他们的城市中，他们也会觉得非常安心。"
          "因为旁边坐着的，是属于他们的人。")
CAST = ["苏白粥", "洛野"]
EXCERPT = "逐渐靠在了洛野的肩膀上"
SCENE = dict(scene_id="S01", heading="外景·街边长椅·夜", characters=CAST, sceneMode="romance",
             text="晚风吹动苏白粥的长发，她慢慢靠上洛野的肩膀。", dialogue=[],
             sceneArc="倦意 → 靠近 → 放松", relationship="苏白粥主动靠近，洛野承接",
             subtext="陌生城市里，彼此陪伴就能安心", sourceExcerpts=[EXCERPT, "两人忽然争执起来"])


def fake(result):
    return SimpleNamespace(chat_json=Mock(return_value=result), model_id="offline", call_log=[])


def invoke(agent, **payload):
    return agent(envelope=SimpleNamespace(payload=payload), runtime=None)


def script():
    client = fake(dict(scenes=[SCENE]))
    result = invoke(ScreenwriterLlm(client=client), **{"source.novel": SOURCE})
    assert result.ok, result.error_message
    client.chat_json.assert_called_once()
    return result.output["script.draft"]


def shoulder():
    return dict(sceneId="S01", characters=CAST, action="stand", durationSec=6,
                shotSize="medium_close", cameraMovement="push_in", cameraAngle="eye_level",
                description="夜里，两人并坐在长椅上，路灯在发梢勾出一圈暖光。",
                direction=dict(startState="洛野坐在苏白粥左边，两人肩间留有少许空隙。",
                               endState="苏白粥靠着洛野的右肩，两人安静坐着。",
                               beats=[
                                   dict(startSec=0, endSec=1.4, phase="trigger", action="风吹起苏白粥一缕头发",
                                        acting=["苏白粥", "眨眼渐慢"]),
                                   dict(startSec=1.4, endSec=3.8, phase="commit", speed="ease_out",
                                        action="苏白粥身体缓缓向左倾，额角轻触洛野右肩",
                                        interaction=["苏白粥", "洛野", "右肩", "略微放低右肩，让她靠稳"]),
                                   dict(startSec=3.8, endSec=6, phase="settle", action="苏白粥在他肩头安静下来",
                                        acting=["洛野", "嘴角放松，目光落在她发梢"])]))


def board(row, draft):
    client = fake({"shots": [row]})
    role = StoryboardArtistLlm(client=client, strict_schema=True, fixed_counts={"S01": 1})
    result = invoke(role, **{"script.final": draft})
    client.chat_json.assert_called_once()
    return result, client.chat_json.call_args.args[0]


def preview():
    draft = script()
    saved = script_for_edit(draft.as_dict(), "E01")
    assert saved["scenes"][0]["sourceExcerpts"] == [EXCERPT]
    prompt, _ = DirectorLlm(client=fake({}))._render({"script.draft": saved})
    assert EXCERPT in prompt and SCENE["relationship"] in prompt
    result, prompt = board(shoulder(), saved)
    assert result.ok, result.error_message
    listing = result.output["shot.list"]
    assert listing.scene_design["S01"]["strategy"] == "performance"
    assert SCENE["sceneArc"] in prompt and SCENE["subtext"] in prompt and EXCERPT in prompt
    assert "两人忽然争执起来" not in prompt and "direction.stage.duel" not in prompt
    assert "interaction:" in prompt
    shot = listing.shots[0].as_dict()
    prepared, original = prepare_shot(dict(output="shot.video", projectStyle="都市写实，蓝调夜色与暖路灯"), shot, None)
    model = SimpleNamespace(model_id="doubao-seedance-2.0", display_name="Seedance",
                            capability=SimpleNamespace(native_audio=False))
    detail = cloud_detail(model, {}, prepared, original, 6, (1280, 720), 24, (), False, False)
    body = request_body(model.model_id, detail["prompt"], 6, (1280, 720), image_count=0)
    return listing.as_dict(), body["prompt"]


def test_quiet_scene_to_wire():
    listing, prompt = preview()
    assert listing["sceneDesign"]["S01"]["sourceExcerpts"] == [EXCERPT]
    assert "1.4–3.8 秒" in prompt
    for phrase in ["苏白粥眨眼渐慢", "洛野略微放低右肩，让她靠稳", "洛野嘴角放松"]:
        assert prompt.count(phrase) == 1
    assert all(value not in prompt for value in [SCENE["subtext"], "交锋", "卸力", "主动方", "interaction", "听者"])


@pytest.mark.parametrize("mode", ["romance", "daily", "lyrical", "suspense", "action", "drama"])
def test_review_per_scene(mode):
    draft = script()
    draft.scenes[0]["sceneMode"] = mode
    feedback = {"issues": [dict(sceneId="S01", dimension=key, problem=key, suggestion="核查原稿")
                           for key in ("cost", "conflict", "turn", "fidelity", "relationship")]}
    reviewer = DramaturgeLlm(client=fake(feedback))
    result = invoke(reviewer, **{"script.draft": draft})
    fb = result.output["script.critique"]
    assert len(fb.issues) == len(fb.repair_hints) == (5 if mode == "drama" else 2)
    assert "relationship" in fb.issues[-1].problem
    assert EXCERPT in reviewer.client.chat_json.call_args.args[0]
    rule = invoke(DramaturgeRules(), **{"script.draft": draft})
    assert bool(rule.output["script.critique"].issues) == (mode == "drama")


def test_revision_without_issues_keeps_original_evidence_and_no_fake_rewrite():
    draft = script()
    revised = dict(SCENE, text="风吹过。苏白粥靠着洛野的肩膀。")
    revised.pop("sceneMode")
    revised["sourceExcerpts"] = ["晚风吹动苏白粥的长发"]
    writer = ScreenwriterLlm(client=fake(dict(scenes=[revised])))
    result = invoke(writer, **{"source.novel": SCENE["text"], "script.draft": draft,
                               "script.critique": {"issues": [], "repairHints": [], "verdict": "pass"}})
    assert result.ok, result.error_message
    assert EXCERPT in writer.client.chat_json.call_args.args[0]
    assert result.output["script.draft"].scenes[0]["sourceExcerpts"] == [EXCERPT]
    assert result.output["script.draft"].scenes[0]["sceneMode"] == "romance"
    rows = [dict(SCENE, id="S01")]
    changes = ScreenwriterRules(introduce_flaw=False)._apply_critique(
        rows, {"repairHints": [{"args": {"purpose": "转折", "after": "S01"}}]})
    assert not changes and rows[0]["text"] == SCENE["text"]


@pytest.mark.parametrize("wrong", ["unknown", "self", "offscreen", "missing_response", "overlap"])
def test_incomplete_interaction_names_the_beat(wrong):
    row = shoulder()
    beat = row["direction"]["beats"][1]
    if wrong == "unknown":
        beat["interaction"][1] = "路人"
    elif wrong == "self":
        beat["interaction"][1] = "苏白粥"
    elif wrong == "offscreen":
        row["direction"]["eyeline"] = dict(character="苏白粥", target="洛野", visibility="out")
    elif wrong == "missing_response":
        beat["interaction"].pop()
    else:
        beat["startSec"] = 1
    result, _ = board(row, script())
    assert not result.ok and "第 2 拍互动" in result.error_message


def test_retime_preserves_interaction_and_offscreen_cannot_act():
    shot = shoulder()
    before = deepcopy(shot)
    beats = motion_segment(shot, 12).beats()
    assert beats[1]["interaction"] == shot["direction"]["beats"][1]["interaction"]
    assert beats[1]["startSec"] == 2.8 and shot == before
    d = shot["direction"]
    d["eyeline"] = dict(character="苏白粥", target="洛野", visibility="out")
    beats = normalize_direction(d, 6, CAST)["beats"]
    assert "acting" in beats[0] and "interaction" not in beats[1] and "acting" not in beats[2]


def test_mixed_draft_has_independent_scene_modes():
    plans = plan_scenes([SCENE, dict(SCENE, scene_id="S02", sceneMode="action")], {}, {})
    assert [p["strategy"] for p in plans.values()] == ["performance", "action"]


@pytest.mark.parametrize("action,touch,line", [
    ("洛野轻拍苏白粥的肩膀", ["洛野", "苏白粥", "肩膀", "慢慢睁开眼睛"], "车到了，学姐，咱们回去吧。"),
    ("洛野牵起苏白粥的手", ["洛野", "苏白粥", "手", "跟着他迈出一步"], ""),
    ("苏白粥再次挽住洛野的胳膊", ["苏白粥", "洛野", "胳膊", "略微放缓脚步"], ""),
])
def test_tender_actions_keep_answer_and_exact_speech(action, touch, line):
    beat = dict(startSec=0, endSec=5, phase="commit", action=action, interaction=touch)
    if line:
        beat.update(speaker="洛野", line=line)
    row = dict(shoulder(), durationSec=5, cameraMovement="static", direction=dict(beats=[beat]))
    result, _ = board(row, script())
    assert result.ok, result.error_message
    shot = result.output["shot.list"].shots[0].as_dict()
    text = video_prompt("", shot, seconds=5, native_audio=True)
    assert action in text and touch[1] + touch[3] in text
    assert "交会" not in text and "相碰" not in text
    if line:
        assert text.count("洛野：「" + line + "」") == 1
    else:
        assert "听者" not in text and "原对白" not in text


def test_single_performer_reaction_can_be_held_without_a_duel():
    row = dict(shoulder(), characters=["苏白粥"], shotSize="close", cameraMovement="static",
               direction=dict(beats=[dict(startSec=0, endSec=6, phase="react", action="苏白粥微微抬起头",
                                          acting=["苏白粥", "带着困意睁开眼睛"], speaker="苏白粥", line="嗯……")]))
    result, _ = board(row, script())
    assert result.ok, result.error_message
    shot = result.output["shot.list"].shots[0].as_dict()
    text = video_prompt("", shot, seconds=6, native_audio=True)
    assert "苏白粥带着困意睁开眼睛" in text and "苏白粥：「嗯……」" in text
    assert "洛野" not in text and "交锋" not in text


@pytest.mark.parametrize("text,issue", [("故事发生在陌生的城市。", True),
                                       ("街灯下，两人靠在一起。", False),
                                       ("故事发生在海边。远处有一盏灯亮了。", False)])
def test_local_review_distinguishes_synopsis_from_quiet_observation(text, issue):
    writer = ScreenwriterRules(introduce_flaw=False)
    draft = invoke(writer, **{"source.novel": text}).output["script.draft"]
    check = invoke(DramaturgeRules(), **{"script.draft": draft}).output["script.critique"]
    assert bool(check.issues) == issue
    if issue:
        assert "可见" in check.issues[0].problem and "冲突" not in check.issues[0].problem
