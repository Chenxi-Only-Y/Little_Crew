"""The production decision may retain an imperfect frame without granting approval."""
from types import SimpleNamespace

import pytest

from little_crew.runtime import director_followup, frame_acceptance as fa, frame_character_evidence as cues
from little_crew.runtime.frame_direction import compile_frame


def rule(mode="production", *, enabled=True, cast=False, explicit=""):
    shot = dict(shotId="s", shotSize="medium_full", characters=["江"], cameraAngle="eye_level",
                direction=dict(startState="江站在码头。"))
    return fa.contract(shot, compile_frame(shot, {}), explicit, ["人物「江」"] if cast else [],
                       mode=mode, explicit=explicit, visible_only=enabled)


def finding(check="opening", fault="wrong_pose", **extra):
    return dict(dict(subject="江", sample="待审镜头首帧", visibility="visible", severity="major",
                     checkId=check, fault=fault, problem="看向了右边", impact="S1"), **extra)


def report(*rows, code="ok"):
    return dict(verdict="revise" if rows else "pass", findings=list(rows), model="judge",
                reviewDiagnostics=dict(stage="evidence", code=code),
                inputs={"images": [dict(label="待审镜头首帧", sha256="a"*64)]})



def test_evidence_scope_and_old_policy():
    from hashlib import sha256
    import json
    from little_crew.runtime.generation_quality import selected_finding
    c = fa.contract(dict(shotId="s", characters=["江"], direction=dict(startState="江站在中央木工作台前。",
                    criticalChecks=["gaze"])), dict(eyeline=dict(character="江", side="left")),
                    mode="production", visible_only=True)
    gaze = finding("gaze", "other", problem="未明确对准目标", evidence="视线朝左下，目标位于左下方")
    pose = finding("user", "wrong_pose", problem="人物站在右边，未居中", evidence="站在台面右侧")
    extra = finding("setting", "extra", category="scene", problem="桌上只有茶壶，却多出瓶子", evidence="背景窗台有瓶子")
    for row in (gaze, pose, extra):
        r = report(row)
        action = fa.assess(r, c)
        assert action["action"] == "keep" and action["relationNotes"]["0"]
        assert not action["rating"]["passed"] and not action["needsSecond"]
        old = dict(c, releasePolicy="visible-defects/v2")
        old.pop("hash")
        old["hash"] = sha256(json.dumps(old, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        assert fa.assess(r, old)["blockers"]
        assert fa.assess(report(dict(row, impact="S0")), c)["blockers"]
        assert fa.assess(r, c, dict(r, model="another"))["action"] != "repair"
        with pytest.raises(ValueError, match="空间关系"):
            selected_finding(dict(value=dict(visualReview=dict(r, contract=c))), dict(report="visualReview", index=0))
    for row in (dict(gaze, evidence="瞳孔朝右上，目标在左下方"), dict(gaze, evidence="直视镜头"),
                dict(extra, evidence="背景窗台下的瓶子与茶壶在同一张桌上")):
        assert fa.assess(report(row), c)["blockers"]
    assert fa.assess(report(pose), rule(explicit="江站在中央工作台前，人物必须居中"))["blockers"]
    assert fa.assess(report(pose, finding("anatomy", "distorted")), c)["blockers"]
    assert not fa.assess(dict(report(pose), samplingIssues=["missing"]), c)["usable"]


def test_incomplete_score_keeps_only_supported_dimensions():
    uncertain = finding("user", "off", severity="minor", impact="S2", evidence="衣袖没有遮挡")
    camera = finding("camera", "too_wide", evidence="取景下沿到大腿")
    r = report(uncertain, camera, dict(camera, problem="景别还要调整"))
    decision = fa.assess(r, rule())
    assert decision["rating"]["score"] is None and not decision["rating"]["passed"]
    assert len(decision["partialBreakdown"]) == 1
    item = decision["partialBreakdown"][0]
    assert item["key"] == "camera" and item["loss"] == 12 and item["finding"] in (1, 2)
    assert "partialBreakdown" not in fa.assess(report(uncertain, dict(camera, evidence="")), rule())
    assert "partialBreakdown" not in fa.assess(dict(r, reviewDiagnostics=dict(stage="decode", code="empty")), rule())


def test_temporal_evidence_is_advice_not_a_repair_order():
    row = finding("opening", "reversed", category="story", problem="摆杆偏向左侧，未呈现从右侧尽头荡回。")
    original = report(row)
    from little_crew.runtime.generation_quality import selected_finding
    for index in ("all", 0):
        with pytest.raises(ValueError, match="视频证据"):
            selected_finding(dict(value=dict(visualReview=dict(original, contract=rule()))),
                             dict(report="visualReview", index=index))
    action = fa.assess(original, rule())
    assert action["action"] == "keep" and action["motionReview"] == [0]
    assert "视频" in action["advisories"][0] and not action["needsSecond"]
    assert not fa.assess(original, rule("strict"))["usable"]
    other = dict(original, model="independent")
    assert fa.assess(original, rule(), other)["action"] != "repair"
    mixed = fa.assess(report(row, finding("anatomy", "distorted", problem="手部严重变形")), rule())
    assert mixed["action"] == "inspect" and mixed["blockers"] == ["手部严重变形"]


@pytest.mark.parametrize("problem", ["摆杆静止方向错误", "摆杆已经接触手指，回摆方向不对", "关键物体消失"])
def test_visible_story_error_is_still_a_blocker(problem):
    row = finding("opening", "reversed", category="story", problem=problem)
    assert fa.assess(report(row), rule())["blockers"] == [problem]


def test_no_score_inflation_or_automatic_repair():
    r = report(finding())
    before = fa.assess(r, rule(enabled=False))
    after = fa.assess(r, rule())
    assert not before["usable"] and before["rating"] == after["rating"]
    assert after["usable"] and not after["strict"] and not after["rating"]["passed"]
    assert after["action"] == "keep" and not after["needsSecond"] and after["advisories"]
    assert not fa.assess(r, rule("strict"))["usable"]
    assert fa.assess(report(), rule())["strict"]
    assert r["verdict"] == "revise"
    assert not fa.metrics([{"id": "a"}], {"a": {"value": {"visualReview": dict(r, contract=rule())}}})["passed"]


@pytest.mark.parametrize("check,fault", [("user", "wrong_pose"), ("anatomy", "distorted"),
                                         ("identity", "missing"), ("setting", "missing")])
def test_clear_visible_defects(check, fault):
    r = report(finding(check, fault), code="geometry")
    r.update(error="构图证据不足")
    decision = fa.assess(r, rule())
    assert decision["blockers"] and not decision["usable"] and decision["action"] == "inspect"


def test_partial_face_is_not_a_swap_and_other_actors_cannot_corroborate():
    identity = finding("identity", "wrong_identity")
    other = finding("wardrobe", "wrong_shape", subject="舟")
    assert fa.assess(report(identity, other), rule())["usable"]
    assert not fa.assess(report(identity, finding("wardrobe", "wrong_color")), rule())["usable"]
    assert not fa.assess(report(finding("camera", "too_tight")), rule(explicit="指定景别"))["usable"]


def test_contradictory_features_do_not_equate_to_wrong_binding():
    r = report(finding(), code="uncertain")
    r["inputs"]["images"].append(dict(label="制作参考图 1", sha256="b"*64))
    r.update(error="特征冲突", characterComparison=dict(version=cues.VERSION, actors=[], hold=[cues.CONFLICTING_FEATURES]))
    assert fa.assess(r, rule(cast=True))["usable"]
    r["continuity"] = dict(actors=[dict(name="舟", ref=2)])
    assert not fa.assess(r, rule(cast=True))["usable"]


@pytest.mark.parametrize("change", [
    dict(reviewDiagnostics=dict(stage="schema", code="schema")), dict(samplingIssues=["缺少样本"]),
    dict(inputs={}), dict(faceRatios={"stale": True}), dict(preservation={"reframe": True}),
    dict(localGeometry=dict(version="frame-landmarks/v1", image="b"*64, state="partial", kind="actor")),
    dict(pixelGeometry=dict(version="frame-lines/v1", image="b"*64, kind=None)),
])
def test_technical_or_repair_failure_stays_pending(change):
    r = dict(report(finding(), code="uncertain"), error="证据不足", **change)
    assert fa.assess(r, rule())["action"] == "inspect"


def test_observation_is_required_even_when_review_is_uncertain():
    r = dict(report(code="uncertain"), verdict="unverified", error="证据不足")
    assert not fa.assess(r, rule())["usable"]
    r["findings"].append(finding("camera", "too_tight", visibility="partial", impact="U"))
    assert fa.assess(r, rule())["action"] == "keep"


def test_receipt_keeps_advice_separate_from_clearance():
    r = dict(report(code="uncertain"), verdict="unverified", reportedVerdict="pass",
             error="未看清", contract=rule())
    outcome = fa.assess(r, r["contract"])
    assert outcome["rating"]["score"] is None and outcome["action"] == "keep"
    task = dict(state="unverified", steps=[dict(id="f", artifact="shot.image", status="unverified",
                                              visualCheck=dict(report="visualReview"))])
    value = dict(image="first.png", visualReview=r)
    run = SimpleNamespace(state="succeeded", result={"nodes": {"f": dict(status="ready", value=value)}})
    receipt = director_followup.receipt(task, run, None)
    assert receipt["transition"] == "advance" and receipt["usableWithNotes"] == ["f"] and not receipt["verifiedNodes"]
    value["consistencyReview"] = {"verdict": "reject"}
    assert director_followup.receipt(task, run, None)["transition"] == "review"
