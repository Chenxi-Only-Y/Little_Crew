"""Real regressions from the two-episode comparison. No model calls."""
from copy import deepcopy

import pytest

from little_crew.runtime import frame_acceptance as fa, node_workflow_vision as vision
from little_crew.runtime import prompt_compiler as compiler
from little_crew.runtime.frame_direction import compile_frame, inspection_scope
from little_crew.runtime.generation_intent import ShotIntent, first_frame_review_prompt

SAMPLE = "待审镜头首帧"
SHOT = {"shotId": "S1", "characters": ["苏晴"], "shotSize": "medium_close", "cameraAngle": "over_shoulder",
        "direction": {"startState": "苏晴站在岸边，双手自然下垂。", "eyeline": {
            "character": "苏晴", "side": "right", "visibility": "out", "target": "远处水域"}}}
HAND = dict(sample=SAMPLE, checkId="opening", subject="苏晴", visibility="hidden", impact="U", severity="major",
            category="action", fault="other", problem="苏晴双手未出现在可见范围内，无法核对双手垂在身侧。手部属于画外。",
            suggestion="检查双手")
SHOE = dict(HAND, checkId="wardrobe", category="continuity", severity="uncertain",
            problem="鞋面浸透，但首帧下沿截在大腿中段，鞋面不可见，无法核实。")
CAMERA = dict(HAND, checkId="camera", visibility="visible", impact="S1", problem="画面只到大腿中段，景别偏紧。")


@pytest.mark.parametrize("angle", ["over_shoulder", "过肩镜头", "ots", "pov", "第一人称"])
def test_viewpoint_excludes_default_face_instructions(angle):
    shot = dict(SHOT, cameraAngle=angle)
    decision = compile_frame(shot, {})
    assert decision["eyeline"]["side"] == "right"
    assert decision["eyeline"]["visibility"] == "out"
    effective = dict(shot, frameDecision=decision)
    text, meta = compiler.still(ShotIntent(effective, 4, ()), {}, [], "", [])
    audit = fa.brief(fa.contract(shot, decision)) + first_frame_review_prompt(text, "", [])
    assert "侧前方取景" not in audit and "鼻尖" not in audit
    assert ("前景人物肩后" if decision["viewpoint"] == "over_shoulder" else "沿观察方向") in text
    proposed = text + "\n" + compiler.CREATIVE_PREFIX + "侧前方取景"
    selected, details = compiler.finish_creative(text, proposed, meta, effective)
    assert not details["creativeApplied"] and selected == text


def test_viewpoint_respects_previs_and_imports():
    assert "viewpoint" not in compile_frame(SHOT, {}, previs=True)
    assert "沿用白模" in compile_frame(SHOT, {}, previs=True)["composition"]
    assert compile_frame(SHOT, {"freeCreation": True}) == {}
    assert compile_frame(SHOT, {"adoptReference": True}) == {}
    assert compile_frame(dict(SHOT, cameraAngle="eye_level", special="over_shoulder"), {})["viewpoint"] == "over_shoulder"
    with pytest.raises(ValueError, match="过肩与主观"):
        compile_frame(dict(SHOT, special="pov"), {})


def test_opening_space_uses_visible_boundary_not_future_action():
    shot = dict(SHOT, cameraAngle="high_angle", shotSize="medium_full", direction={
        "startState": "承接上集结尾：苏晴仍站在链锁栅门内侧，肩头略收。",
        "endState": "苏晴站在仓库外侧。", "propRefs": [{"propId": "bag", "prop": "背包"}],
        "startFacts": [{"propId": "bag", "prop": "背包", "position": "木箱左侧"},
                       {"propId": "x", "prop": "未绑定", "position": "门前"}]})
    before = deepcopy(shot)
    d = compile_frame(shot, {})
    assert shot == before
    assert d["placements"] == [{"subject": "苏晴", "landmark": "链锁栅门", "relation": "内侧", "kind":"actor"},
                                {"subject": "背包", "propId": "bag", "relation": "木箱左侧", "kind":"prop"}]
    text, _ = compiler.still(ShotIntent(dict(shot, frameDecision=d), 5, ("场景",)), {}, [], "", [])
    assert all(token in text for token in ("门体", "锁具", "膝部轮廓", "内侧", "木箱左侧", "俯拍"))
    assert "仓库" not in text and "未绑定" not in text
    assert d["composition"] in fa.brief(fa.contract(shot, d))
    tight = compile_frame(dict(shot, shotSize="close"), {})
    assert "强行入画" in tight["composition"] and "辨认出门体" not in tight["composition"]


@pytest.mark.parametrize("opening", ["站在木门外侧", "苏晴没有站在木门外侧", "苏晴随后站在木门外侧",
                                     "苏晴站在画面左侧", "苏晴站在画外", "林夏站在木门外侧"])
def test_no_invented_placement(opening):
    assert not compile_frame({"characters":["苏晴"], "direction":{"startState": opening}}, {})


@pytest.mark.parametrize("size,row", [("medium_close",HAND), ("close",HAND), ("medium_full",SHOE), ("medium",SHOE)])
def test_keep_crop_as_observation_without_signing_off(monkeypatch, tmp_path, size, row):
    shot = dict(SHOT, shotSize=size)
    c = fa.contract(shot, compile_frame(shot, {}), "双手自然下垂。只核对景别内可见部分。")
    raw = dict(verdict="revise", geometry={"shoulder":"left"}, findings=[dict(row, image=1)])
    monkeypatch.setattr(vision, "inspect_images", lambda *a, **kw: raw)
    def check():
        return vision.audit_images(None, [(SAMPLE, tmp_path)], fa.brief(c), what="复核", contract=c)
    report = check()
    assert report["cropObservations"][0]["problem"] == row["problem"] and not report["findings"]
    outcome = fa.assess(report, c)
    assert not outcome["strict"] and not outcome["needsSecond"] and outcome["action"] == "keep"
    raw["findings"].append(dict(CAMERA, image=1))
    mixed = check()
    assert len(mixed["findings"]) == 1 and mixed["findings"][0]["checkId"] == "camera"
    assert fa.assess(mixed, c)["action"] == "inspect"


@pytest.mark.parametrize("size,user,row", [
    ("close","双手必须入镜",HAND), ("medium_close","拍到双手",HAND),
    ("medium_full","鞋面特写",SHOE), ("full","",SHOE), ("medium_full","",HAND),
    ("close","",dict(HAND,visibility="visible")), ("close","",dict(HAND,impact="S0")),
    ("close","",dict(HAND,problem="双手画外，人物左臂畸形")), ("close","",dict(HAND,category="prop")),
    ("close","",dict(HAND,checkId="camera")), ("close","",dict(HAND, sample="制作参考图 1")),
])
def test_never_dismiss_required_or_visible_errors(size, user, row):
    c = fa.contract({"shotSize":size}, {}, user)
    assert not fa.cropped_observation(row, c)
    assert not fa.assess({"verdict":"revise","findings":[row]}, c)["usable"]


def test_never_change_rejection_or_prop_check():
    c = fa.contract({"shotSize":"close", "direction":{"startHoldings":[{"character":"苏晴","prop":"车票"}]}}, {})
    assert not fa.cropped_observation(HAND, c)
    c = fa.contract({"shotSize":"close"}, {})
    rejected = {"verdict":"reject", "findings":[HAND]}
    assert fa.separate_crops(rejected, c) == rejected and not fa.assess(rejected, c)["usable"]
