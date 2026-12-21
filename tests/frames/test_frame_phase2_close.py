"""No paid calls. Exercise the actual compiler, publishing math and review guards."""
import pytest

from little_crew.runtime import frame_finish, frame_observation as obs, frame_review_response as response
from little_crew.runtime.engine_workflow_service import multipart_edit_params
from little_crew.runtime.node_workflow_roles import RoleRun


@pytest.mark.parametrize("size", [{}, {"width": 1024, "height": 576}, {"width": 576, "height": 1024}])
@pytest.mark.parametrize("refs", [[], ["a"*32 + ".png", "b"*32 + ".png"]])
def test_edit_request_matches_recorded_size(size, refs):
    node = dict(output="shot.image", role="first_frame_designer", executionVersion="offline",
                params=dict(imageService="registry-image:test", **size))
    calls = []
    run = RoleRun(None, node, {}, None, None, calls.append)
    run.image("车站", reference_images=refs)
    _, wire = multipart_edit_params(calls[0], refs)
    expected = size or {"width": 1536, "height": 1024}
    assert run.generation_details[0]["parameters"] == expected
    assert wire == "{width}x{height}".format(**expected)


def test_independent_dimensions():
    assert not frame_finish.frame_dimensions(dict(output="shot.image", freeCreation=True))
    assert not frame_finish.frame_dimensions(dict(output="shot.image", params=dict(imageService="comfyui:a")))
    assert not frame_finish.frame_dimensions(dict(output="character.anchor_set"))


@pytest.mark.parametrize("received,mode", [
    ((1086,1448), "contain"), ((1672,941), "resize"), ((1536,1024), "cover"), ((1024,576), "native")])
def test_request_is_separate_from_canvas(received, mode):
    info = frame_finish.format_receipt(received, (1024,576), (1536,1024))
    assert info["requestMatched"] == (received == (1536,1024))
    assert info["fit"] == mode
    assert info.get("paddingPercent") == (57.8 if mode == "contain" else None)
    assert info.get("cropPercent") == (15.6 if mode == "cover" else None)


def hand_case():
    target = dict(character="甲", prop="信封", propId="env", hand="right")
    fact = dict(target=1, visibility="visible", facing="front", hand="left",
                arm=[[390,470],[430,610],[450,650]], evidence="人物左手捏住信封")
    issue = dict(checkId="user", problem="信封由画面左侧的手持握，与指定右手不符。",
                 category="prop", severity="major", fault="reversed", impact="S1")
    return dict(observationPolicy=obs.POLICY, targets=[target]), dict(observedState=[fact], findings=[issue])


def test_screen_side_is_not_a_hand_or_a_waiver():
    c, report = hand_case()
    proof = obs.check(report, c)
    assert not proof["handChanges"] and not proof["covered"] and "画面左右" in proof["notes"][0]
    assert report["observedState"][0]["hand"] == "left"
    assert dict(obs.advisory_indices(report, proof)).keys() == {"0"}
    for policy in [dict(pinnedHand=True), dict(scoring=dict(mode="strict"))]:
        result = obs.reconcile(report, dict(c, **policy), dict(usable=True), proof=proof)
        assert not result["usable"] and result["action"] == "inspect"
    report["findings"][0]["impact"] = "S0"
    assert not dict(obs.advisory_indices(report, proof))
    assert not obs.check(report, c)["disputed"]


def test_preserve_visible_arm_and_action_evidence():
    c, report = hand_case()
    report["observedState"][0]["evidence"] = "左肩经左肘连至手腕，捏住信封"
    assert obs.check(report, c)["handChanges"]
    report["findings"][0].update(problem="右手持信封但未弯腰低头", fault="wrong_pose")
    report["observedState"][0]["arm"] = []
    assert not obs.check(report, c)["disputed"]


@pytest.mark.parametrize("bad", [{"fault": "unknown_code"}, {}, {"fault": ""}])
def test_unmapped_fault_preserves_other_findings_without_issuing_a_pass(bad):
    row = dict(image=1, subject="甲", problem="右手缺失", severity="blocker",
               visibility="visible", impact="S1", checkId="opening")
    trace = {}
    data = dict(verdict="revise", findings=[dict(row, fault="other"), dict(row, **bad)])
    result = response.normalize(data, dict(checks=["opening"], direction={}), 1, trace)
    report = response.finish(result, trace)
    assert report["verdict"] == "unverified" and report["reportedVerdict"] == "revise"
    assert len(report["findings"]) == 2 and all(r["impact"] == "S0" for r in report["findings"])
    assert report["error"] and trace["code"] == "schema" and trace["field"] == "findings[1].fault"
    for invalid in [dict(fault=[]), dict(image=2), dict(severity="unknown")]:
        with pytest.raises(response.InvalidReview):
            response.normalize(dict(data, findings=[dict(row, **invalid)]), dict(checks=["opening"]), 1, {})
