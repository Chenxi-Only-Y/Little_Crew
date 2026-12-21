"""Exercise the saved-review -> repair scope -> corrected frame gates without a provider."""
from copy import deepcopy

import pytest

from little_crew.runtime import frame_acceptance as fa, frame_finish, frame_layout as layout
from little_crew.runtime import frame_landmarks as lm, generation_quality, node_workflow_vision as vision
from little_crew.runtime.frame_review_labels import predictions


def case(kind="gate"):
    guide = dict(mode="guide", kind=kind, subject="晴", foreground=True, locked=True,
                 headRange=[650,850], reason="景别", version="layout/v1")
    c = fa.contract(dict(shotSize="medium_full" if kind == "gate" else "close", characters=["晴"]),
                    dict(layout=guide), "指定景别")
    problem = dict(sample="待审镜头首帧", checkId="camera", subject="晴", severity="major",
                   impact="S1", visibility="visible", category="scene", problem="取景偏紧",
                   suggestion="拉开取景", fault="too_tight")
    obs = (dict(front="gate", lowestVisible="knee", knees="partial", obstruction="crop") if kind == "gate"
           else dict(headBox=[100,45,770,945], crown="complete", lowestVisible="shoulder"))
    return dict(contract=c, model="deepseek-flash", findings=[problem], verdict="revise", geometry=obs)


SELECT = dict(report="visualReview", index=0)


def test_raw_crop_and_legacy_lower_edge_remain_distinct():
    from little_crew.runtime.frame_calibration import calibrate
    r = case("close")
    r["geometry"] = dict(headBox=[90,0,690,735], crown="clipped", headHeight=735)
    r["findings"][0]["lowestVisible"] = "chest"
    c = r["contract"]
    observed = layout.measure(c["direction"]["layout"],r["geometry"],r["findings"])
    assert observed["lowestVisible"] == "chest" and "下沿" in observed["summary"]
    s = dict(group="s", image="b"*64, contract=c, review=r)
    tag = dict(image=s["image"], reviewer="A", split="fit", contractHash=c["hash"], facts={"crown":"clipped"})
    counts = calibrate([s],[tag])["observations"]["sources"]["vision"]
    assert counts["crown"]["same"] == 1 and counts["headBand"]["predicted"] == 0
    with pytest.raises(ValueError,match="头高"):
        calibrate([s],[dict(tag,facts=dict(crown="clipped",headBand="inside"))])


def source(r):
    return dict(type="shot.image", value=dict(visualReview=r))


@pytest.mark.parametrize("why", ["occlusion", "both", "unknown"])
def test_occluded_knees_never_unlock_zoom(why):
    r = case()
    r["geometry"]["obstruction"] = why
    d = fa.assess(r, r["contract"], dict(r, model=fa.SECOND))
    assert d["action"] == "inspect" and not d["needsSecond"]
    assert not frame_finish.repair_scope(source(r), SELECT)["reframe"]
    with pytest.raises(ValueError):
        generation_quality.manual_finding(source(r), SELECT)


def test_incomplete_joint_evidence_blocks_manual_and_automatic_zoom_only():
    r = case()
    r["geometry"] = dict(front="gate", lowestVisible="thigh", knees="unknown")
    r["findings"].append(dict(r["findings"][0], checkId="style", fault="wrong_color",
                              severity="minor", impact="S3", problem="色调偏暗", suggestion="调亮"))
    a = fa.priority(r,r["contract"])["assessment"]
    assert set(a["blockedZoom"]) == {"0"} and not a["needsSecond"]
    with pytest.raises(ValueError,match="膝部"):
        generation_quality.manual_finding(source(r), SELECT)
    other = generation_quality.manual_finding(source(r), dict(SELECT,index=1))
    assert not frame_finish.repair_scope(source(r), other)["reframe"]


def test_same_fault_different_gate_edge_is_not_agreement():
    r = case()
    second = dict(r, model=fa.SECOND, geometry=dict(front="gate", lowestVisible="thigh",
                                                   knees="absent", obstruction="crop"))
    d = fa.assess(r, r["contract"], second)
    assert d["agreement"] == "disputed" and not d["matched"] and "最低" in d["repairBlocked"]


@pytest.mark.parametrize("kind,scale", [("gate",917), ("close",900)])
def test_corroborated_zoom_to_guide_to_accepted_frame(kind,scale,tmp_path):
    r = case(kind)
    c = r["contract"]
    guide = c["direction"]["layout"]
    local = dict(version=lm.VERSION, kind=kind, state="measured", kneeY=960, chin=945, visibleHead=900)
    r["localGeometry"] = local
    before = deepcopy(r)
    d = fa.assess(r,c,dict(r, model=fa.SECOND))
    assert d["action"] == "repair" and d["matched"] == [0]
    f = generation_quality.manual_finding(source(r), SELECT)
    scope = frame_finish.repair_scope(source(r), f)
    assert scope["reframe"] and scope["adjustment"]["scale"] == scale
    request = dict(prompt="原要求", width=768, height=512)
    result = layout.attach(request, guide, tmp_path, 4, scope["adjustment"])
    assert result["scalePermille"] == scale and result["scaleSource"] == "landmarks"
    after = dict(r, verdict="pass", findings=[], localGeometry=dict(local, kneeY=860, chin=800, visibleHead=750),
                 preservation=dict(reframe=True, identity="same", composition="changed"))
    after["geometry"] = (dict(front="gate", lowestVisible="calf", knees="complete") if kind=="gate"
                         else dict(headBox=[100,50,800,800], crown="complete", lowestVisible="shoulder"))
    assert fa.assess(after,c)["strict"]
    del after["geometry"]["knees" if kind=="gate" else "crown"]
    assert not fa.assess(after,c)["usable"]
    assert before == r


@pytest.mark.parametrize("top,crown,edge", [(0, "unknown","shoulder"),(0,"clipped","chest"),
                                              (35,"complete","chest"),(35,"complete","head")])
def test_review_does_not_pull_camera_back_for_chest_or_clipped_crown(top,crown,edge,monkeypatch,tmp_path):
    r = case("close")
    c = r["contract"]
    def inspect(_, paths, prompt, **kwargs):
        assert "crown=" in prompt
        return dict(verdict="revise", findings=[dict(r["findings"][0], image=1, lowestVisible=edge)],
                    geometry=dict(headBox=[90,top,690,735], crown=crown, lowestVisible=edge))
    monkeypatch.setattr(vision,"inspect_images",inspect)
    report = vision.audit_images(None, [("待审镜头首帧", tmp_path)],fa.brief(c),what="test",contract=c)
    assert report["geometry"]["state"] == "conflict" and report["error"]
    assert not fa.assess(report, c)["usable"]
    assert not layout.adjustment(dict(report,contract=c), report["findings"])
    if top == 0:
        assert predictions(dict(contract=c,review=report))["vision"]["headBand"] is None
