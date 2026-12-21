"""Visual evidence for local staging is distinct from full-frame pose control."""
import pytest

from little_crew.runtime import frame_acceptance as fa, frame_layout, frame_review_response as response


def test_closeup_with_offscreen_target_keeps_slate():
    from little_crew.runtime.generation_intent import ShotIntent
    from little_crew.runtime.frame_direction import compile_frame
    shot = dict(shotSize="close", cameraAngle="eye_level", lensMm=85, characters=["甲"],
                direction=dict(startState="甲望向远方。", eyeline=dict(
                    character="甲", target="远方", visibility="out", side="right")))
    shot["frameDecision"] = compile_frame(shot, {"params":{"comfyInput":"layout"}})
    slate = ShotIntent(shot, 4, ()).summary()["shotSlate"]
    assert slate["opening"] == "甲望向远方。" and slate["gaze"] == "远方" and slate["lens"] == 85


def contract(text="全剧只有他一人出镜"):
    decision = {"layout":{"kind":"standing","mode":"guide","subject":"甲","size":"full"}}
    c = fa.contract({"characters":["甲"],"shotSize":"full"}, decision, text)
    assert "spaceCheck" not in decision["layout"]
    return c


@pytest.mark.parametrize("text", ["甲在站台等车，身后有乘客", "不要求单人出镜", "不是只有他一人出镜"])
def test_plain_standing_is_not_a_solo_rule(text):
    c = contract(text)
    layout = c["direction"]["layout"]
    assert not layout["solo"] and "people" not in frame_layout.instructions(layout)
    raw = {"verdict":"pass","findings":[],"geometry":{"space":"continuous"}}
    assert not fa.evidence_issue(raw, c)
    assert not frame_layout.instructions({"kind":"standing"})
    assert frame_layout.measure({"kind":"standing"}, {}, []) is None


@pytest.mark.parametrize("brief", ["画面中仅一人", "仅允许甲一人出镜", "全剧只有他一人出镜", "禁止路人入镜"])
def test_explicit_people_check_and_cross_field_disagreement(brief):
    c = contract(brief)
    layout = c["direction"]["layout"]
    assert layout["solo"] and "people" in frame_layout.instructions(layout)
    raw = {"verdict":"pass","findings":[],"geometry":{"space":"continuous"}}
    with pytest.raises(response.InvalidReview):
        response.normalize(raw,c,1,{})
    raw["geometry"]["people"] = "One"
    report = response.normalize(raw,c,1,{})
    assert not fa.evidence_issue(report, c)
    assert frame_layout.measure(layout, report["geometry"], [])["state"] == "match"
    row = dict(sample="待审镜头首帧", visibility="visible", severity="major", checkId="user",
               problem="出现多名路人", fault="extra")
    assert frame_layout.measure(layout, report["geometry"], [row])["state"] == "conflict"
    assert frame_layout.measure(layout, {"space":"continuous", "people":"many"}, [row])["state"] == "deviation"


@pytest.mark.parametrize("observed", [None, {}, {"people":"unknown","space":"continuous"},
                                      {"people":"one","space":"split"}, {"people":"many","space":"continuous"},
                                      {"people":"none","space":"continuous"}, {"people":"one","space":"wrong"}])
def test_missing_or_inconsistent_evidence_never_releases(observed):
    c = contract()
    report = {"verdict":"pass","geometry":observed,"findings":[]}
    assert fa.evidence_issue(report,c)
    assert not fa.assess(report,c)["usable"]
