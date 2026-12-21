"""Dry runs of paired fight choreography through the production compiler."""
import json
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.shot_direction import normalize_direction
from little_crew.agent.shot_staging import fight_gaps
from little_crew.runtime.workflow_engines.video import cloud_detail, _review_plan, _sync_samples


def sample():
    path = Path(__file__).resolve().parents[1] / "docs/skill-preview/rain-exchange.json"
    return json.loads(path.read_text("utf8"))


def storyboard(row):
    artist = StoryboardArtistLlm(client=SimpleNamespace(call_log=[]), fixed_counts={"S01": 1}, strict_schema=True)
    artist._generate_storyboard = Mock(return_value={"shots": [row]})
    draft = dict(episodeId="E01", scenes=[dict(scene_id="S01", characters=row["characters"],
                                              text="雨廊里两人对练。", staging="action")])
    result = artist(envelope=SimpleNamespace(payload={"script.final": draft}), runtime=None)
    artist._generate_storyboard.assert_called_once()
    return result


def compile_shot(shot, reference=True):
    model = SimpleNamespace(model_id="doubao-seedance-2.0", display_name="Seedance",
                            capability=SimpleNamespace(native_audio=False))
    params = dict(videoModel="registry-video:" + model.model_id)
    if reference:
        params["motionReference"] = dict(mode="performance", startMs=41400, endMs=43700, beatMs=42480)
    return cloud_detail(model, params, shot, shot["description"], 5, (1280, 720), 24, (), reference, False)


@pytest.mark.parametrize("reference", [False, True])
def test_storyboard_to_wire(reference):
    original = sample()
    before = deepcopy(original)
    result = storyboard(original)
    assert result.ok, result.error_message
    row = result.output["shot.list"].shots[0].as_dict()
    assert row["direction"] == normalize_direction(row["direction"], 5, row["characters"])
    detail = compile_shot(row, reference)
    text, meta = detail["prompt"], detail["compilation"]
    assert text.count("主运镜：") == 1 and "1.65–1.95 秒稳住交会处" in text
    assert "听者保持" not in text and "短停" not in text and "震屏" not in text
    assert "画面重心在贺川" in text and "贺川眼神从对手" in text
    assert "acting" not in text and "exchange" not in text
    for b in before["direction"]["beats"]:
        assert f"{b['startSec']:g}–{b['endSec']:g} 秒：" in text
        for part in b["exchange"] + [b.get("impact"), (b.get("acting") or [None, None])[1]]:
            if part:
                assert text.count(part) == 1
    assert original == before
    assert meta["recovery"] == dict(targetSec=1.8, releaseSec=1.875, responseSec=2.25)
    positions, note = _review_plan(meta, 5, 24)
    assert "姿态延续仅作观察" in note
    assert [round(120*t) for t in positions] == [0, 43, 45, 54, 119]
    if reference:
        assert detail["motionReference"]["targetSec"] == 1.8
        assert "片段 1.08 秒落点对应本镜 1.8 秒" in text


@pytest.mark.parametrize("missing", ["impact", "acting", "frameOn", "keyAction", "react", "prepare", "gap"])
def test_incomplete_generated_contact_returns_specific_feedback(missing):
    row = sample()
    for b in row["direction"]["beats"]:
        if missing == "gap":
            b["startSec"] = .2
            break
        if b["phase"] == missing:
            b["phase"] = "commit"
        b.pop(missing, None)
    result = storyboard(row)
    assert not result.ok and result.error_code == "F-CONSTRAINT-VIOLATED"
    assert ("0–0.2" if missing == "gap" else missing) in result.error_message


@pytest.mark.parametrize("override", [dict(cutOnAction=True), dict(cameraAngle="pov"), dict(shotSize="close"),
                                     dict(special="slow_motion"), dict(manualMotion=True)])
def test_keep_authored_timing(override):
    row = dict(sample(), **override)
    assert not fight_gaps(row)
    assert "recovery" not in compile_shot(row)["compilation"]


@pytest.mark.parametrize("reference", [False, True])
def test_missing_outcome_keeps_paired_actions_on_action_cut(reference):
    row = dict(sample(), cameraMovement="long_take", cutOnAction=True)
    del row["direction"]["actionIntent"]
    result = storyboard(row)
    assert result.ok, result.error_message
    saved = result.output["shot.list"].shots[0].as_dict()
    assert "actionIntent" not in saved["direction"]
    assert saved["direction"]["stage"]["duel"] == ["贺川", "沈青"]
    text = compile_shot(saved, reference)["prompt"]
    for b in row["direction"]["beats"]:
        assert all(clause in text for clause in b["exchange"])
        if "impact" in b:
            assert b["impact"] in text
        if "acting" in b:
            assert b["acting"][1] in text
    assert "相碰后分开" not in text and "持续相抵" not in text


@pytest.mark.parametrize("missing", ["cast", "clause", "overlap", "empty"])
def test_cut_does_not_authorize_losing_a_pair(missing):
    row = dict(sample(), cutOnAction=True)
    d = row["direction"]
    if missing == "cast":
        d["stage"]["duel"][1] = "无关角色"
    elif missing == "clause":
        d["beats"][1]["exchange"].pop()
    elif missing == "overlap":
        d["beats"][1].update(startSec=0, endSec=.55)
    else:
        d["beats"].clear()
    result = storyboard(row)
    assert not result.ok and result.error_code == "F-CONSTRAINT-VIOLATED"
    if missing in ("clause", "overlap"):
        assert "第 2 拍" in result.error_message


@pytest.mark.parametrize("event", ["evade", "bind", "stop"])
def test_respect_other_outcomes(event):
    row = sample()
    row["direction"]["actionIntent"] = event
    text = compile_shot(row)
    assert "recovery" not in text["compilation"] and "承力即卸力" not in text["prompt"]


def test_no_spurious_actor_or_impact_and_no_second_camera():
    row = sample()
    key = row["direction"]["beats"][3]
    key.update(acting=["裁判", "皱眉"], frameOn="路人")
    row["direction"]["beats"][1]["keyAction"] = True
    text = compile_shot(dict(row, cameraMovement="static"))["prompt"]
    assert "锁定机位" in text and "稳定器" not in text
    assert "裁判" not in text and "路人" not in text and key["impact"] not in text


def test_missing_direction_or_coarse_exchange_cannot_silently_become_a_full_shot():
    row = sample()
    assert "direction.beats" in storyboard(dict(row, direction={})).error_message
    beats = row["direction"]["beats"]
    beats[0]["endSec"] = beats[3]["startSec"]
    del beats[1:3]
    beats[-1]["startSec"] = beats[-2]["startSec"]
    del beats[-2]
    assert "预备、发力、交会" in storyboard(row).error_message
    assert storyboard(dict(row, cutOnAction=True)).ok


def legacy_handoff(side="left"):
    row = dict(sample(), cameraMovement="long_take", cutOnAction=True)
    row["direction"]["stage"]["marks"] = [
        dict(who="沈青", side=side, depth="mid"),
        dict(who="贺川", side="right" if side == "left" else "left", depth="mid"),
    ]
    for b in row["direction"]["beats"]:
        b["speed"] = "even"
    return row


@pytest.mark.parametrize("side", ["left", "right"])
def test_artist_follows_blocked_reaction_only_after_the_exchange(side):
    row = legacy_handoff(side)
    del row["direction"]["actionIntent"]
    before = deepcopy(row)
    result = storyboard(row)
    assert result.ok, result.error_message
    saved = result.output["shot.list"].shots[0].as_dict()
    assert saved["special"] == "long_take" and saved["cameraMovement"] == "truck_" + side
    assert not saved["cutOnAction"] and "actionIntent" not in saved["direction"]
    beats = saved["direction"]["beats"]
    assert [b["startSec"] for b in beats if "speed" in b] == [2.55]
    assert result.evidence[0]["cameraResolutions"][0]["frameOn"] == "沈青"
    assert before == row
    text = compile_shot(saved, False)["prompt"]
    assert "0–2.55 秒稳住机位" in text and "2.55–3.55 秒" in text
    assert ("定焦向左平移" if side == "left" else "定焦向右平移") in text
    assert text.count("主运镜：") == 1


@pytest.mark.parametrize("guard", ["fixed", "hold", "offscreen", "occlusion", "pov", "moving", "missing", "unfinished"])
def test_no_invented_camera_when_handoff_is_ambiguous_or_locked(guard):
    row = legacy_handoff()
    d = row["direction"]
    if guard == "fixed":
        row["cameraMovement"] = "static"
    elif guard == "hold":
        d["compositionIntent"] = "hold"
    elif guard == "offscreen":
        d["eyeline"] = {"character": "沈青", "target": "贺川", "visibility": "out"}
        for b in d["beats"]:
            b["action"] = b.pop("exchange")[1]
    elif guard == "occlusion":
        d["stage"]["space"] = "occlusion"
    elif guard == "pov":
        row["cameraAngle"] = "pov"
    elif guard == "moving":
        d["stage"]["travel"] = ["沈青", "right"]
    elif guard == "missing":
        d["stage"]["marks"].pop()
    elif guard == "unfinished":
        d["beats"][-1]["phase"] = "commit"
    result = storyboard(row)
    assert result.ok, result.error_message
    saved = result.output["shot.list"].shots[0].as_dict()
    assert saved["cameraMovement"] == row["cameraMovement"] and saved["cutOnAction"]
    assert not result.evidence[0]["cameraResolutions"]


def test_unknown_outcome_still_checks_authored_impact_and_reaction():
    row = sample()
    del row["direction"]["actionIntent"]
    row["direction"]["beats"][4]["phase"] = "commit"
    assert "react" in storyboard(row).error_message


@pytest.mark.parametrize("actor", ["贺川", "沈青"])
def test_trim_only_the_same_performers_duplicate_cue(actor):
    row = sample()
    reaction = row["direction"]["beats"][4]
    reaction["exchange"][1] += "，短促吐气"
    reaction["acting"] = [actor, "咬肌绷紧，短促吐气"]
    result = storyboard(row)
    assert result.ok, result.error_message
    saved = result.output["shot.list"].shots[0].as_dict()["direction"]["beats"][4]
    assert saved["acting"][1] == ("咬肌绷紧" if actor == "沈青" else "咬肌绷紧，短促吐气")
    assert "短促吐气" in saved["action"]


def test_model_summary_cannot_hide_or_replace_the_two_performances():
    row = sample()
    beat = row["direction"]["beats"][2]
    beat["action"] = "双方交手"
    before = deepcopy(row)
    result = storyboard(row)
    assert result.ok, result.error_message
    saved = result.output["shot.list"].shots[0].as_dict()["direction"]["beats"][2]
    assert all(part in saved["action"] for part in beat["exchange"])
    assert "双方交手" not in saved["action"] and before == row
    assert normalize_direction(row["direction"], 5, row["characters"])["beats"][2]["action"] == "双方交手"
    beat["exchange"].pop()
    assert "第 3 拍" in storyboard(row).error_message


def test_artist_strict_contract_uses_one_camera_vocabulary_and_no_edit_moves():
    from little_crew.agent.roles.storyboard_artist import STORYBOARD_SCHEMA, _system_prompt
    from little_crew.agent.shot_motion import EDIT_MOVES

    contract = STORYBOARD_SCHEMA["properties"]["shots"]["items"]["properties"]
    assert not EDIT_MOVES.intersection(contract["cameraMovement"]["enum"])
    assert EDIT_MOVES.issubset(contract["special"]["enum"])
    system = _system_prompt(strict=True)
    assert system.count("truck_left") == 1 and "旧书店" not in system
    assert "cutOnAction=false" in system and "切镜尽量" not in system
    assert "普通表演用 1 至 3 拍" in system


def test_legacy_marked_performance_checks_recovery_without_inferred_contact():
    row = sample()
    row["direction"] = dict(beats=[dict(startSec=0, endSec=1.6, action="上步"),
                                    dict(startSec=1.6, endSec=3, keyAction=True, action="交会"),
                                    dict(startSec=3, endSec=5, action="落地")])
    detail = compile_shot(row)
    meta = detail["compilation"]
    assert "承力" not in detail["prompt"] and "相碰" not in detail["prompt"]
    assert "recovery" not in compile_shot(row, False)["compilation"]
    times = _sync_samples(2.3, 5, 24, recovery=meta["recovery"])
    assert times == pytest.approx([0, 55/120, 64/120, 84/120, 119/120])
    for tempo in ("slow", "pause"):
        row["direction"]["beats"][1]["tempo"] = tempo
        assert "recovery" not in compile_shot(row)["compilation"]
