from copy import deepcopy
from types import SimpleNamespace

import pytest

from little_crew.runtime import director_followup as follow, frame_acceptance as fa
from little_crew.runtime import director_season, generation_quality, frame_finish, visual_comparison

C = fa.contract({"shotId": "S1", "shotSize": "close", "characters": ["林夏"],
                 "direction": {"startState": "等待", "endState": "离开"}}, {}, "冬天", ["林夏"])
SAMPLE = "待审镜头首帧"


def report(**updates):
    row = dict(sample=SAMPLE, subject="林夏", checkId="wardrobe", fault="wrong_color", visibility="visible",
               category="costume", region=[100, 110, 330, 500], severity="major", impact="S1",
               problem="红衣变绿", suggestion="恢复红衣")
    return dict(model="deepseek-flash", verdict="revise", samples=[SAMPLE], contract=C,
                findings=[dict(row, **updates)])


def test_contract():
    assert "裤装" in C["visibility"] and "离开" not in fa.brief(C)
    assert "冬天" == C["user"] and C["priority"][0] == "用户明确要求"
    assert fa.contract({"shotSize":"close","characters":["林夏"],"shotId":"S1",
                        "direction":{"startState":"等待"}}, {}, "冬天", ["林夏"]) == C
    assert C["hash"] != fa.contract({}, {})["hash"]


@pytest.mark.parametrize("level,severity,keep", [("S0","major",False), ("S1","major",False),
                                                ("S2","minor",True), ("S3","minor",True), ("U","uncertain",False)])
def test_separate_gates(level, severity, keep):
    primary = report(impact=level,severity=severity)
    before = deepcopy(primary)
    result = fa.assess(primary, C)
    assert result["grade"] == level and result["usable"] == keep
    assert result["needsSecond"] != keep and not result["strict"]
    assert primary == before
    assert fa.assess(dict(primary, findings=[], verdict="pass"), C)["strict"]


@pytest.mark.parametrize("patch", [dict(checkId="opening"), dict(subject="手套"), dict(fault="missing"),
                                    dict(region=[400,200,500,300]), dict(visibility="hidden"), dict(impact="U")])
def test_both_revise_is_not_agreement(patch):
    second = dict(report(**patch), model=fa.SECOND)
    assert fa.assess(report(), C, second)["action"] == "inspect"


def test_matched_finding_requires_saved_independent_opinion(tmp_path):
    first = report()
    task = {"steps":[{"id":"x","title":"首帧","visualCheck":{"report":"visualReview"}}]}
    record = {"value":{"visualReview":first}, "mediaRevision":"a"*64}
    assert follow.visual_decision(task, {"x":record})["kind"] == "inspect"
    assert fa.assess(first, C, first)["action"] == "inspect"
    node = {"id":"x","output":"shot.image"}
    import json
    path = visual_comparison._path(tmp_path, "board", node, record["mediaRevision"])
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps(dict(report(), model=fa.SECOND, state="same", revision="a"*64)), encoding="utf8")
    saved = visual_comparison.with_opinion(tmp_path, "board", node, record)
    assert "secondOpinion" not in first
    assert follow.visual_decision(task, {"x":saved})["kind"] == "repair"
    assert visual_comparison.with_opinion(tmp_path,"other",node,record) == record


def test_usable_is_not_strict_and_missing_file_blocks(tmp_path, monkeypatch):
    first = report(impact="S2",severity="minor")
    path = tmp_path / ("c"*32+".png")
    path.write_bytes(b"test")
    from little_crew.runtime.visual_comparison import evidence
    first["inputs"] = evidence([(SAMPLE, path)], "review")
    rec = {"value":{"image":"/v1/workflow-media/"+path.name,"visualReview":first}, "status":"ready"}
    rec["value"]["shotNumber"] = 1
    step = dict(artifact="shot.image", id="x", status="unverified", visualCheck={"report":"visualReview"})
    task = {"steps":[step],"state":"unverified"}
    run = SimpleNamespace(state="succeeded",result={"nodes":{"x":rec}})
    receipt = follow.receipt(task, run, tmp_path)
    assert receipt["transition"] == "advance" and not receipt["verifiedNodes"]
    plan = {"nodes":[dict(step,shotIdentity={"id":"s"})]}
    monkeypatch.setattr(follow,"build_engine_plan", lambda req: plan)
    harness = SimpleNamespace(_node_records=lambda *_: [("x",rec,None,True)])
    counts = {}
    status = follow.frame_progress(harness, {"request":{},"edits":{}},1,tmp_path,counts=counts)
    assert status == "首帧可用 1/1 张，其中严格通过 0 张，带提示可用 1 张。待核对 0 张。"
    assert counts == {"total":1,"strict":0,"usable":1}
    from little_crew.runtime.production_chain import _frame_receipts
    from little_crew.runtime.production_review import collect
    frozen = _frame_receipts(plan["nodes"], {"x":rec})
    assert collect(dict(plan,episodeId="E01"), frozen, tmp_path)[0][0] == 1
    path.write_bytes(b"changed")
    follow.frame_progress(harness, {"request":{},"edits":{}},1,tmp_path,counts=counts)
    assert counts["usable"] == 0
    with pytest.raises(ValueError):
        collect(dict(plan,episodeId="E01"), frozen, tmp_path)
    rec["value"]["consistencyReview"] = {"verdict":"unverified"}
    assert follow.receipt(task,run,tmp_path)["transition"] == "review"
    path.unlink()
    assert follow.receipt(task,run,tmp_path)["transition"] == "missing"


@pytest.mark.parametrize("indices", [[0,0],[0,True],[0,9],[1,0],[-1,1],[0],[0,"1"]])
def test_invalid_group(indices):
    with pytest.raises(ValueError):
        generation_quality.manual_finding(dict(type="shot.image",value={"visualReview":report()}),
                                          dict(report="visualReview",index=indices))


def test_confirmed_group_does_not_unlock_unselected_framing():
    first = report()
    row = first["findings"][0]
    first["findings"] += [dict(row, suggestion="改为特写"),dict(row,category="identity")]
    source = dict(type="shot.image",value={"visualReview":first})
    finding = generation_quality.manual_finding(source,dict(report="visualReview",index=[0,2]))
    assert finding["categories"] == ["costume","identity"] and not frame_finish.reframe_requested(source,finding)
    assert frame_finish.reframe_requested(source,dict(finding,index=[0,1]))


def test_hidden_limb_is_not_a_mandatory_visible_prop():
    data = report(checkId="opening",visibility="hidden",problem="画外无法看到脚尖与双手")
    assert fa.assess(data,C)["grade"] == "S3"
    forced = fa.contract({"shotSize":"close"}, {}, "双手必须入镜")
    assert fa.assess(data,forced)["grade"] == "U"
    assert not fa.assess(data,forced)["usable"]
    item = {}
    fa.annotate(item,{"impact":"S2 轻微偏差"})
    assert item["impact"] == "S2"


def test_skip_unconnected_actor(monkeypatch):
    edges = [dict(to="shot",**{"from":"hero"}), dict(to="hero",**{"from":"profile"}),
             dict(to="unused",**{"from":"extra"})]
    monkeypatch.setattr("little_crew.runtime.engine_canvas.effective_workflow", lambda *_: {"edges": edges})
    frames = [dict(id="shot",shotIdentity={"id":"1"})]
    assert director_season._frame_sources({}, {}, frames, set()) == {"shot","hero","profile"}
    assert not director_season._frame_sources({}, {}, frames, {"shot"})
    assert director_season._frame_sources({}, {}, [], set()) is None
