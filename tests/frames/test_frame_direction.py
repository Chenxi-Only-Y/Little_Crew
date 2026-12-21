from copy import deepcopy

import pytest

from little_crew.agent.shot_direction import normalize_direction
from little_crew.runtime.frame_direction import compile_frame, inspection_scope, frame_brief
from little_crew.runtime.frame_quality import grade_frame
from little_crew.runtime.shot_handoff import inherit_opening


@pytest.mark.parametrize("reverse", [True, False])
def test_axis_carries_only_across_explicit_continuous_cuts(reverse):
    first = {"character": "林夏", "target": "许南", "side": "left", "visibility": "out"}
    other = {"character": "许南", "target": "林夏"} if reverse else {"character": "林夏", "target": "许南"}
    left = {"shotId": "a", "sceneId": "s", "characters": ["林夏"],
            "direction": normalize_direction({"eyeline": first}, 4, ["林夏"])}
    right = {"shotId": "b", "sceneId": "s", "characters": [other["character"]],
             "direction": {"continuesPrevious": True, "eyeline": other}}
    before = deepcopy(right)
    shot = inherit_opening(right, left)
    assert right == before and shot["direction"]["eyeline"]["side"] == ("right" if reverse else "left")
    assert inherit_opening({**right, "sceneId": "new"}, left)["direction"] == right["direction"]
    right["direction"]["continuesPrevious"] = False
    assert inherit_opening(right, left) == right


@pytest.mark.parametrize("state", ["目光落在手中的车票上。", "目光锁向镜中倒影。", "视线望向天空。", "视线望向镜头。", "她不再凝视远方。"])
def test_no_guessed_axis(state):
    assert compile_frame({"characters": ["林夏"], "direction": {"startState": state}}, {}) == {}


def test_previs_and_user_preserve_authored_camera():
    shot = {"characters": ["林夏"], "direction": {"startState": "目光钉在车窗上。"}}
    assert not compile_frame(shot, {}, previs=True)
    for node in ({"sourceText": "正面构图"}, {"freeCreation": True}, {"adoptReference": True}):
        assert not compile_frame(shot, node)
    assert not compile_frame({**shot, "characters": ["林夏", "许南"]}, {})


def test_offscreen_gaze_target_does_not_hide_other_lights():
    shot = {"characters": ["林夏"], "shotSize": "close", "direction": {
        "eyeline": {"character": "林夏", "target": "船灯", "visibility": "out", "side": "left"},
        "openingLight": {"source": "路灯", "state": "on"}}}
    decision = compile_frame(shot, {})
    assert "画面左侧" in decision["composition"]
    assert decision["light"] == {"source": "路灯", "state": "on"}
    assert "路灯已点亮" in decision["composition"]
    shot["direction"]["openingLight"]["source"] = "船灯"
    assert compile_frame(shot, {})["light"]["offscreen"]
    with pytest.raises(ValueError, match="明暗冲突"):
        compile_frame({"direction": {"startState": "船灯暗着，船灯亮着。"}}, {})


def test_light_on_cheek_is_not_a_gaze_dispute():
    report = {"verdict": "revise", "findings": [
        {"severity": "major", "problem": "要求脸侧微弱反光，画面右侧可以看见路灯光源。"}]}
    decision = {"light": {"source": "船灯", "offscreen": True}}
    assert "光源" in grade_frame(report, decision)["label"]


def test_named_light_is_separate_from_ambient_lighting():
    shot = {"characters": ["林夏"], "direction": {"startState": "目光钉在近处列车的灯罩上，灯罩暗着。"}}
    data = compile_frame(shot, {})
    assert data["light"]["source"] == "列车的灯罩"
    assert "其他环境照明独立" in data["composition"]
    assert "列车的灯罩" in inspection_scope(shot, data)


def test_scope_is_specific_to_framing_and_light():
    shot = {"characters": ["林夏"], "direction": {"startState": "目光钉在车灯上，车灯亮着。"}}
    tight = {**shot, "shotSize": "close"}
    a, b = compile_frame(tight, {}), compile_frame(shot, {})
    assert "画外已点亮" in a["composition"] and "同框可见" in b["composition"]
    assert "开场光源状态" not in inspection_scope(tight, a)
    assert "口袋" in inspection_scope({"shotSize": "full"}, b)
    node = {"firstInstant": True, "creationBrief": "短发，海面远处有渔船与灯火，红外套"}
    assert frame_brief(node, a) == "短发，红外套"
    assert frame_brief({**node, "firstInstant": False}, a) == node["creationBrief"]


@pytest.mark.parametrize("severity,problem,level", [
    ("major", "光源位置不符", "major"), ("minor", "视线偏左", "narrative"),
    ("minor", "袖口偏色", "minor"), ("uncertain", "目光无法辨认", "uncertain"),
])
def test_priority_never_changes_review(severity, problem, level):
    report = {"verdict": "revise", "findings": [{"severity": severity, "problem": problem}]}
    original = deepcopy(report)
    assert grade_frame(report, {"eyeline": {"target": "远山"}})["level"] == level
    assert report == original
    assert grade_frame({**report, "samplingIssues": ["缺图"]}, {})["level"] == "recheck"
