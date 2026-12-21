"""Frame evidence is independent of authored intent. No network or generation."""
import copy
import json

import pytest

from little_crew.runtime import (frame_acceptance as acceptance, frame_observation as obs,
    frame_joint, frame_state, generation_quality, node_workflow_vision as vision, production_state,
    frame_calibration, frame_review_labels, shot_handoff, production_chain)


HOLD = dict(character="许青", hand="left", propId="instrument", prop="提琴琴颈")
PLACE = dict(occurrenceId="S01", id="workshop", version=1, time="午后")
ARM = [[595, 300], [680, 700], [579, 628]]


def shot():
    return dict(shotId="A", sceneId="S01", characters=["许青"], shotSize="medium",
                direction=dict(startState="许青站在台前，左手握琴颈，琴头朝左。", startHoldings=[HOLD],
                               endState="放下右拳", endHoldings=[HOLD]))


def contract(mode="production"):
    data = shot()
    data["continuityState"] = frame_state.snapshot(data, {}, None)
    return acceptance.contract(data, {}, mode=mode, visible_only=True)


def opinion(**edits):
    seen = dict(target=1, arm=ARM, evidence="手腕连至握琴处，虎口接触琴颈", hand="left",
                facing="front", screenSide="right", visibility="visible", tipSide="left")
    return dict(verdict="pass", findings=[], model="A", observedState=[{**seen, **edits}])


@pytest.mark.parametrize("edit", [dict(arm=[]), dict(arm=ARM[:2]), dict(arm=[[True, 2], *ARM[1:]]),
    dict(arm=[[0, 0]]*3), dict(visibility="hidden"), dict(facing="bad"), dict(evidence=""),
    dict(target=True), dict(arm=[[1001, 5], *ARM[1:]]), dict(hand="both"), dict(visibility="partial")])
def test_no_anatomy_from_screen(edit):
    result = acceptance.assess(opinion(**edit), contract())
    assert result["action"] == "keep" and not result["strict"]
    assert result["evidenceCheck"]["covered"] == 0
    assert acceptance.assess(opinion(**edit), contract("strict"))["action"] == "inspect"


def test_audit_round_trip_and_legacy(monkeypatch):
    c = contract()
    def read(client, samples, body, **kw):
        assert "observedState" in body and "提琴琴颈" in body and "放下右拳" not in body
        return opinion(untrusted="extra")
    monkeypatch.setattr(vision, "inspect_images", read)
    result = vision.audit_images(None, [("待审镜头首帧", None)], "逐镜验收 frame/v1", what="审片", contract=c)
    assert result["observedState"][0]["hand"] == "left"
    assert "untrusted" not in result["observedState"][0]
    assert acceptance.assess(result, c)["strict"]
    legacy = acceptance.contract(shot(), {}, mode="production", visible_only=True)
    assert "evidenceCheck" not in acceptance.assess(opinion(hand="right"), legacy)


def test_unmapped_fault_keeps_review_readable_without_autorepair(monkeypatch):
    c = contract()
    row = dict(image=1, subject="许青", checkId="opening", visibility="visible",
               category="action", problem="未持琴颈", severity="major", impact="S1")
    raw = dict(opinion(), verdict="revise", findings=[
        dict(row, fault="off"), dict(row, fault="unsupported", problem="手臂弯曲角度存疑")])
    monkeypatch.setattr(vision, "inspect_images", lambda *args, **kwargs: raw)
    report = vision.audit_images(None, [("待审镜头首帧", None)], "逐镜验收 frame/v1", what="审片", contract=c)
    assert report["verdict"] == "unverified" and report["reportedVerdict"] == "revise"
    assert [r["fault"] for r in report["findings"]] == ["off", "other"]
    decision = acceptance.assess(report, c)
    assert decision["rating"]["score"] is None and not decision["usable"]
    assert decision["action"] == "inspect" and not decision["needsSecond"]


@pytest.mark.parametrize("edit", [dict(hand="right"), dict(tipSide="right")])
def test_pass_cannot_mask_discrepancy(edit):
    result = acceptance.assess(opinion(**edit), contract())
    assert not result["usable"] and result["action"] == "inspect"
    assert result["repairBlocked"] and not result["matched"] and not result.get("advisories")


def test_manual_and_automatic_repair_guard():
    c = contract()
    raw = opinion(arm=[])
    raw.update(contract=c, verdict="revise", findings=[dict(checkId="opening", fault="reversed",
        subject="许青", problem="右手持琴，左右手错误", evidence="在画面右侧", severity="major")])
    result = acceptance.assess(raw, c)
    assert "0" in result["relationNotes"] and not result["needsSecond"]
    for index in (0, "all"):
        with pytest.raises(ValueError):
            generation_quality.selected_finding(dict(value=dict(visualReview=raw)), dict(report="visualReview", index=index))
    assert acceptance.assess(opinion(), c, opinion(hand="right"))["action"] == "inspect"
    raw["findings"][0]["problem"] = "右手握拳落在台面而非围裙"
    assert not obs.check(raw, c)["disputed"]


def test_joint_blind_and_resumable():
    c = contract()
    value = dict(shotNumber=1, visualReview=dict(opinion(), contract=c))
    frozen = production_chain._frame_receipts([dict(id="f")], {"f": dict(value=value)})
    receipt = json.loads(json.dumps(frozen))["f"]["value"]["reviewCheck"]
    frames = [(1, "E01", None, receipt), (1, "E02", None, receipt)]
    prompt = frame_joint.brief(frames)
    assert "左手" not in prompt and "左手握琴" not in prompt and "琴头朝左" not in prompt
    data = dict(verdict="pass", model="A", observedState=[opinion(image=i)["observedState"][0] for i in (1,2)])
    assert frame_joint.reconcile(frames, data)["verdict"] == "pass"
    data["observedState"][1]["hand"] = "right"
    conflict = frame_joint.reconcile(frames, data)
    assert conflict["sameReviewer"] and conflict["modelVerdict"] == "pass"
    assert conflict["verdict"] == "unverified" and "E02" in conflict["conflicts"][0]
    data["observedState"][1]["image"] = 1
    assert len(frame_joint.reconcile(frames, data)["pending"]) >= 2


def test_episode_carry_and_version():
    plan = dict(episodeId="E01", hash="x", sceneBindings=[PLACE], nodes=[
        dict(id="s", artifact="shot.list"), dict(id="t", artifact="script.final")])
    records = dict(s=dict(type="shot.list", status="ready", value=dict(shots=[shot()])),
                   t=dict(type="script.final", status="ready", value=dict(scenes=[dict(text="剧本")])))
    carry = production_state.closing_state(plan, records)
    assert production_state.validate_carry(carry, "E02")
    node = dict(sceneBinding=PLACE, previousCut=carry["cut"])
    next_shot = dict(shot(), shotId="B", sceneId="new", direction=dict(continuesPrevious=True))
    opened = shot_handoff.resolve_opening(node, next_shot, None)
    state = frame_state.prepare(opened, node, None)[1]
    assert state["fromShotId"] == "A" and state["start"]["holdings"][0]["hand"] == "left"
    for change in (dict(version=2), dict(id="another")):
        assert not frame_state.previous_episode(dict(node,sceneBinding={**PLACE, **change}), next_shot)
    next_shot["direction"]["continuesPrevious"] = False
    assert shot_handoff.resolve_opening(node, next_shot, None) == next_shot
    carry["cut"]["end"]["holdings"][0]["hand"] = "right"
    with pytest.raises(ValueError):
        production_state.validate_carry(carry, "E02")


def test_preflight_does_not_mutate():
    data = shot()
    data["direction"].update(startState="黄铜摆杆偏左，台面空着。", propRefs=[dict(propId="met",prop="节拍器")],
        startFacts=[dict(propId="met",prop="节拍器",position="台面正中")])
    original = copy.deepcopy(data)
    cleaned, state = frame_state.prepare(data, {}, None)
    assert state["warnings"] and "空着" not in cleaned["direction"]["startState"]
    assert original == data
    data["direction"]["startState"] = "许青左手空着"
    with pytest.raises(ValueError, match="开场冲突"):
        frame_state.prepare(data, {}, None)
    assert frame_state.prepare(data, dict(inputMode="manual"), None) == (data, None)


def test_time_changes_keep_prop_but_not_environment():
    a = shot()
    a["direction"]["endFacts"] = [dict(environment="午后暖阳")]
    node = dict(sceneBinding=dict(PLACE, time="夜"), previousCut=frame_state.cut(a,[PLACE]),
                openingState="午后暖阳")
    b = dict(shot(), shotId="B", direction=dict(continuesPrevious=True))
    data = shot_handoff.resolve_opening(node, b, None)
    data, state = frame_state.prepare(data, node, None)
    frame_state.attach(data, node, state, True)
    assert "openingState" not in data and not state["start"]["facts"]
    assert state["start"]["holdings"][0]["hand"] == "left"


def test_authorized_switch_does_not_rewrite_plan():
    a, b = shot(), dict(shot(), shotId="B")
    b["direction"].update(startHoldings=[dict(HOLD, hand="right")], startState="许青改用右手")
    state = frame_state.snapshot(b, dict(sceneBinding=PLACE), a)
    assert state["unresolved"] and state["start"]["holdings"][0]["hand"] == "right"
    assert a["direction"]["endHoldings"][0]["hand"] == "left"


def test_blind_vote_cannot_erase_existing_holds():
    value = dict(visualReview=dict(opinion(), contract=contract()),
                 consistencyReview=dict(verdict="unverified", findings=[]))
    rec = frame_joint.freeze(value)
    joint = dict(verdict="pass", observedState=opinion(image=1)["observedState"])
    result = frame_joint.reconcile([(1,"A",None,rec)], joint)
    assert result["pending"] and result["verdict"] == "unverified"


def test_real_gate_metrics_separate_abstention():
    result = frame_calibration.reliability([dict(expected=False, action="keep"), dict(expected=True, action="inspect"),
        dict(expected=True, action="repair"), dict(expected=None, action="pass")])
    assert result["falseAcceptRate"] == 1 and result["falseBlockRate"] == .5
    assert result["abstained"] == 1 and result["decisionCoverage"] == .6667
    assert frame_calibration.reliability([])["falseAcceptRate"] is None
    assert frame_review_labels.predictions(dict(contract=contract(), review=opinion()))["vision"]["hand1"] == "left"
