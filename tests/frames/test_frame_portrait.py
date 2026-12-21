"""Local frame guide regression cases from the station acceptance run."""
from copy import deepcopy
from io import BytesIO

import pytest
from PIL import Image, ImageOps

from little_crew.runtime.frame_direction import check_batch, compile_frame, inspection_scope
from little_crew.runtime.frame_layout import draw


def opening(state, size="medium", **kw):
    return dict(shotId="s1", shotSize=size, characters=["林夏"], direction=dict(startState=state, **kw))


LOCAL = {"id": "frame", "params": {"comfyInput": "layout", "shotNumber": 1}, "shotIdentity": {"id": "s1"}}
HOLD = [{"character": "林夏", "prop": "信纸", "hand": "right"},
        {"character": "林夏", "prop": "白色信封", "hand": "left"}]


@pytest.mark.parametrize("size", ["full", "medium", "close"])
@pytest.mark.parametrize("side,axis", [("左", "left"), ("右", "right")])
def test_opening_outside_respects_direction_in_wide_shots(size, side, axis):
    frame = compile_frame(opening(f"站在雨棚下，目光投向画面{side}侧画外铁轨尽端。", size), LOCAL)
    assert frame["eyeline"] == dict(character="林夏", target="铁轨尽端", source="opening",
                                    visibility="out", side=axis)
    assert "画外目标" in inspection_scope({"shotSize":size}, frame)


def test_explicit_visibility_conflict_not_ignored():
    shot = opening("站在雨棚下。", eyeline=dict(character="林夏", target="画外铁轨", visibility="in"))
    with pytest.raises(ValueError, match="入画"):
        compile_frame(shot, LOCAL)


def test_opening_held_fixation_is_not_face_direction():
    shot = opening("面朝画面右前方，低头看信纸。", startHoldings=HOLD,
                   eyeline=dict(character="林夏", target="手中信纸", side="left", visibility="in"))
    before = deepcopy(shot)
    frame = compile_frame(shot, LOCAL)
    assert frame["eyeline"]["axis"] == frame["layout"]["pitch"] == "down"
    assert frame["eyeline"]["side"] is frame["layout"]["side"] is None
    assert shot == before
    for node in ({"sourceText": "目光看向画面右侧"}, {"params":{"prompt":"看向画面右侧"}}):
        with pytest.raises(ValueError, match="左右冲突"):
            compile_frame(shot, node)
    del shot["direction"]["startHoldings"]
    with pytest.raises(ValueError, match="左右冲突"):
        compile_frame(shot, LOCAL)


def test_final_target_not_replayed_at_opening():
    shot = opening("低头看着右手中的信纸最后一行，左手持白色信封。", "close", startHoldings=HOLD,
                   endState="抬头望向画面右侧画外铁轨尽端。",
                   eyeline=dict(character="林夏", target="铁轨尽端（画面右侧画外）", side="right", visibility="out"))
    frame = compile_frame(shot, LOCAL)
    assert frame["eyeline"]["target"] == "信纸" and frame["gazeNote"]
    assert "铁轨" not in frame["composition"]
    shot["direction"].pop("endState")
    assert "gazeNote" not in compile_frame(shot, LOCAL)


@pytest.mark.parametrize("action,paper", [("拆开白色信封", "opening"), ("展开信纸", "sheet")])
def test_opening_guide_paper(action, paper):
    layout = compile_frame(opening("林夏低头" + action + "，随后抬起头。"), LOCAL)["layout"]
    assert layout["pitch"] == "down" and layout["hands"] == "spread" and layout["paper"] == paper
    assert layout["blocking"] == "portrait/v1"
    before = draw(layout, 512, 320)
    assert before == draw(layout, 512, 320) != draw(dict(layout, pitch="up"), 512, 320)
    assert before != draw({k:v for k,v in layout.items() if k != "blocking"}, 512, 320)


def test_keep_framing_does_not_disable_guide_or_hide_other_changes():
    def mode(note):
        return compile_frame(opening("林夏低头看手中信纸。"),
                             {"params": {"comfyInput":"layout", "prompt": note}})["layout"]["mode"]
    assert mode("保留分镜动作与景别，夕阳照亮信纸。") == "guide"
    assert mode("保留分镜景别，改从门外拍。") == "text"
    assert mode("不保留分镜景别，改为特写。") == "text"
    assert mode("修改景别。") == "text"


def test_preserve_prior_shots_and_camera():
    shot = opening("林夏望向铁轨。")
    assert not compile_frame(shot, {}).get("eyeline")
    assert not compile_frame(shot, LOCAL, previs=True).get("eyeline")
    assert not compile_frame(shot, dict(LOCAL, sourceText="正面机位")).get("eyeline")
    assert not compile_frame(opening("未拆开白色信封，随后低头。"), LOCAL)["layout"].get("paper")
    layout = compile_frame(shot, LOCAL)["layout"]
    a, b = [Image.open(BytesIO(draw(dict(layout, side=s), 512, 320))) for s in ("left", "right")]
    assert a.tobytes() == ImageOps.mirror(b).tobytes() != b.tobytes()


def test_batch_only_checks_pending_frames_and_current_shot_list():
    flow = {"nodes":[LOCAL], "edges":[{"from":"shots", "to":"frame", "label":"shot.list"}]}
    shot = opening("林夏低头看信纸。")
    record = dict(type="shot.list", status="ready", value=dict(shots=[shot]))
    rows = [("shots", record, None, True)]
    check_batch(flow, {"frame"}, rows)
    shot["characters"].append("许南")
    with pytest.raises(ValueError, match="第 1 镜未通过构图检查"):
        check_batch(flow, {"frame"}, rows)
    check_batch(flow, {"other"}, rows)
    check_batch(flow, {"frame"}, [("shots", record, None, False)])
    check_batch(dict(flow, nodes=[dict(LOCAL, adoptReference=True)]), {"frame"}, rows)
    shot["shotId"] = "replaced"
    with pytest.raises(ValueError, match="版本不一致"):
        check_batch(flow, {"frame"}, rows)


def test_each_pending_frame_uses_its_own_listing():
    second = dict(LOCAL, id="second", shotIdentity={"id":"s2"})
    flow = {"nodes": [LOCAL, second], "edges": [
        {"from":"a", "to":"frame", "label":"shot.list"},
        {"from":"b", "to":"second", "label":"shot.list"}]}
    def record(key, shot_id):
        shot = dict(opening("站在雨棚。"), shotId=shot_id)
        return (key, dict(type="shot.list", status="ready", value=dict(shots=[shot])), None, True)
    check_batch(flow, {"frame", "second"}, [record("b","s2"), record("a","s1")])
    with pytest.raises(ValueError, match="版本不一致"):
        check_batch(flow, {"frame", "second"}, [record("a","s1"), record("b","stale")])
