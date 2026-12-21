"""Weighted production decisions are independent of strict review and delivery."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from little_crew.agent.shot_direction import normalize_direction
from little_crew.runtime import frame_acceptance as fa, director_followup as follow


def contract(kind="normal", size="medium", user="", **attrs):
    direction = normalize_direction(dict(importance=kind, **attrs), 4, ["苏晴"])
    return fa.contract(dict(shotSize=size, characters=[] if kind == "ambient" else ["苏晴"],
                            direction=direction), {}, user)


def issue(check="camera", **extra):
    return dict(dict(checkId=check, problem="景别偏宽", sample="待审镜头首帧", fault="too_wide",
                     severity="major", impact="S1", visibility="visible", subject="苏晴"), **extra)


def report(c, *rows, verdict="revise"):
    return dict(model="deepseek-flash", contract=c, verdict=verdict, findings=list(rows))


def minor(check):
    return issue(check, severity="minor", impact="S2", fault="wrong_shape", problem=check+"有轻微偏差")


@pytest.mark.parametrize("kind,expected", [
    ("key", 90), ("emotion", 85), ("normal", 80), ("transition", 75), ("ambient", 70), ("invalid", 80)])
def test_tiers(kind, expected):
    c = contract(kind)
    assert c["scoring"]["threshold"] == expected
    score = fa.assess(report(c, verdict="pass"), c)
    assert score["strict"] and score["usable"] and score["rating"]["score"] == 100
    assert sum(item["weight"] for item in score["rating"]["breakdown"]) == 100


def test_different_pass_lines_same_evidence_and_exact_boundary():
    normal, key, close = contract(), contract("key"), contract(size="close")
    assert close["scoring"]["threshold"] == 85
    assert contract("key", "close")["scoring"]["threshold"] == 90
    assert contract("transition", "extreme_close")["scoring"]["threshold"] == 85
    assert fa.contract({"direction":{"importance":"ambient"},"characters":["苏晴"]}, {})["scoring"]["threshold"] == 80
    rows = [issue(), minor("identity"), minor("wardrobe"), minor("style")]
    for c, expected in [(normal, True), (key, False), (close, True)]:
        answer = fa.assess(report(c, *rows), c)
        assert answer["rating"]["score"] == 85 and answer["usable"] is expected
        assert not answer["strict"]
        assert answer["action"] == ("keep" if expected else "inspect")
        assert answer["needsSecond"] != expected


def test_dedup_and_single_dimension_cap():
    c = contract()
    row = issue()
    other = dict(row, problem="景别偏宽  ", checkId="style", severity="minor", impact="S2")
    data = report(c, row, other, deepcopy(row), minor("camera"))
    original = deepcopy(data)
    assert fa.assess(data, c)["rating"]["score"] == 92
    assert data == original
    assert fa.assess(report(c, *reversed(data["findings"])), c)["rating"]["score"] == 92


@pytest.mark.parametrize("row", [
    issue(impact="S0"), issue(severity="blocker"), issue("user"), issue("opening",fault="reversed"),
    issue("identity",fault="wrong_identity"), issue("anatomy",fault="distorted"),
    issue("setting",category="prop",fault="missing"), issue("setting",category="scene",fault="other"),
    issue(fault="wrong_pose"), issue(problem="太窄，关键道具未入镜"), issue(category="story")])
def test_high_score_cannot_waive_hard_constraints(row):
    c = contract("ambient")
    decision = fa.assess(report(c, row), c)
    assert not decision["usable"] and decision["action"] == "inspect"
    assert decision["rating"]["reasons"]


def test_required_checks_and_invalid_inputs():
    for c in [contract(user="指定特写"), contract(criticalChecks=["camera", "camera", "fake"])]:
        assert c["scoring"]["required"] == ["camera","user"]
        assert not fa.assess(report(c,issue()), c)["usable"]
    c = contract(user="只核对景别内可见部分。")
    assert fa.assess(report(c,issue()), c)["usable"]
    for verdict in ["reject","unverified"]:
        assert not fa.assess(report(c,issue(),verdict=verdict), c)["usable"]
    for row in [issue(impact="U"), issue(visibility="hidden"), issue(check="invented"), issue(severity="uncertain")]:
        result = fa.assess(report(c,row),c)
        assert not result["usable"] and result["rating"]["score"] is None
    assert not fa.assess(dict(report(c,issue()),error="timeout"), c)["usable"]
    assert not fa.assess(dict(report(c,issue()),samplingIssues=["missing"]), c)["usable"]
    assert not fa.assess(dict(report(c,issue()),preservation={"identity":"changed"}),c)["usable"]


def test_legacy_and_tampering():
    c = contract()
    old = {k:v for k,v in c.items() if k!="scoring"}
    previous = fa.assess(report(old,issue()),old)
    assert not previous["usable"] and "rating" not in previous
    c["scoring"]["threshold"] = 0
    assert not fa.assess(report(c,verdict="pass"), c)["usable"]


def test_keep_does_not_authorize_repair_or_skip_other_checks():
    c = contract()
    first = report(c,issue())
    rec = dict(status="ready",value=dict(visualReview=first,image="frame.png"))
    step = dict(artifact="shot.image", id="f", title="首帧", status="unverified", visualCheck={"report":"visualReview"})
    task = {"steps":[step],"state":"unverified"}
    run = SimpleNamespace(state="succeeded",result={"nodes":{"f":rec}})
    assert follow.visual_decision(task, {"f":rec})["kind"]=="keep"
    receipt = follow.receipt(task,run,None)
    assert receipt["transition"]=="advance" and receipt["usableWithNotes"]==["f"] and not receipt["verifiedNodes"]
    rec["value"]["consistencyReview"] = dict(verdict="unverified")
    assert follow.receipt(task,run,None)["transition"]=="review"
    del rec["value"]["consistencyReview"]
    step["repairCheck"] = {"status":"same_category"}
    assert follow.receipt(task,run,None)["transition"]=="review"


def test_unpriced_cost_and_repaired_shots():
    c = contract()
    rec = {"a":{"value":{"visualReview":report(c,issue())},"repairAttempt":2,"costCny":1.5},
           "b":{"value":{"visualReview":report(c,issue("user"))}}}
    frames = [{"id":"a"},{"id":"b"}]
    assert fa.metrics(frames, rec)==dict(rated=2,passed=1,repaired=1,costCny=None)
    rec["b"]["costCny"]=0
    assert fa.metrics(frames, rec)["costCny"] == 1.5


def test_suggest_next_node_only_if_other_checks_still_pass(monkeypatch):
    monkeypatch.setattr(follow, "effective_workflow", lambda *_: {"edges":[{"from":"f", "to":"video"}]})
    monkeypatch.setattr(follow, "node_creator", lambda _: "camera")
    obs = {"nodes":{"f":{"status":"ready","visualReview":{"action":"keep","verdict":"revise","findingCount":1}}}, "runs":[]}
    h = SimpleNamespace(observe=lambda *_: obs)
    def available():
        return follow.next_steps(h, {}, {"nodes":[{"id":"video","title":"视频"}]}, ["f"])[0]["available"]
    assert available()
    obs["nodes"]["f"]["consistencyReview"] = {"verdict":"reject"}
    assert not available()
    del obs["nodes"]["f"]["consistencyReview"]
    obs["nodes"]["f"]["previousPlan"] = True
    assert not available()
