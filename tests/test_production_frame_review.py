"""Production mode tolerates non-critical staging deviations. Nothing here grants release."""
import pytest

from little_crew.runtime import frame_acceptance as fa, frame_calibration, visual_comparison as vc
from little_crew.runtime.frame_direction import compile_frame
from little_crew.runtime import frame_scoring as fs


def rule(mode="production", state="苏晴坐在公园。", explicit="", critical=()):
    shot = dict(shotId="shot1", shotSize="medium_full", characters=["苏晴"], cameraAngle="eye_level",
                direction=dict(startState=state, criticalChecks=list(critical)))
    return fa.contract(shot, compile_frame(shot, {}), explicit, mode=mode, explicit=explicit)


def issue(check, fault, impact="S1", **values):
    return dict(dict(sample="待审镜头首帧", subject="苏晴", checkId=check, fault=fault, visibility="visible",
                     severity="major" if impact in ("S0", "S1") else "minor", impact=impact,
                     problem=f"{check} {fault}"), **values)


def report(*rows, **kw):
    return dict(model="judge", findings=list(rows), verdict="revise" if rows else "pass", **kw)


def test_critic_only_sees_visible_facts_and_distinguishes_user_from_series():
    from little_crew.runtime.prompt_compiler import SHARED
    state = "苏晴站在窗前，鞋面湿透。"
    shot = dict(shotSize="medium_full", characters=["苏晴"], direction=dict(startState=state, endState="举起雨伞"),
                continuityFacts=["苏晴穿戴：白衬衫，黑皮鞋"])
    shared = SHARED + "黑短发，鞋面湿透"
    c = fa.contract(shot, compile_frame(shot, {}), shared, mode="production")
    text = fa.review_brief(c, shot, [], explicit="保留手绘风格", shared=shared)
    assert "用户要求：保留手绘风格" in text and "系列补充：黑短发" in text
    assert "白衬衫" in text and "膝盖以上入镜" not in text and "举起雨伞" not in text
    assert "鞋面湿透" not in text and "黑皮鞋" not in text and c["opening"] == state
    manual = fa.review_brief(c, shot, [], explicit="黑皮鞋必须入镜", shared=shared)
    assert "黑皮鞋必须入镜" in manual and "鞋面湿透" in manual


def test_production_contract_is_distinct_from_archived_scoring():
    c = rule()
    r = fa.assess(report(), c)
    assert c["scoring"]["version"] == fs.PRODUCTION_VERSION and r["usable"]
    assert [d["weight"] for d in r["rating"]["breakdown"]] == [25, 25, 20, 15, 10, 5]
    assert c["scoring"]["threshold"] == 70 and rule(None)["scoring"]["threshold"] == 80
    assert len({c["hash"], rule(None)["hash"], rule("strict")["hash"]}) == 3
    c["scoring"]["threshold"] = 0
    assert not fa.assess(report(), c)["usable"]


@pytest.mark.parametrize("front,part", [("窗框", "肩膀"), ("树干", "半边身体")])
def test_overlap_is_optional_unless_required(front, part):
    state = f"{front}遮住苏晴的{part}。"
    f = issue("occlusion", "missing", subject=front)
    r = report(f, geometry=dict(overlap="missing", structure="intact"))
    outcome = fa.assess(r, rule(state=state))
    assert outcome["action"] == "keep" and outcome["rating"]["score"] == 88 and not outcome["needsSecond"]
    for c in [rule("strict", state), rule(None, state), rule(state=state, explicit="必须遮住人物"),
              rule(state=state, critical=["occlusion"])]:
        assert not fa.assess(r, c)["usable"]
    ambiguous = report(dict(f, impact=None), geometry=r["geometry"])
    assert not fa.assess(ambiguous, rule(state=state))["usable"]
    r["findings"][0]["category"] = "story"
    assert not fa.assess(r, rule(state=state))["usable"]
    r["geometry"]["overlap"] = "unknown"
    assert fa.assess(r, rule(state=state))["rating"]["score"] is None


@pytest.mark.parametrize("key,fault", [("identity","wrong_identity"), ("anatomy","distorted"),
    ("setting","reversed"), ("opening","wrong_pose"), ("user","other"), ("identity","missing")])
def test_critical_errors_override_high_scores(key, fault):
    r = fa.assess(report(issue(key, fault)), rule())
    assert r["rating"]["score"] >= 70 and r["rating"]["veto"] and not r["usable"]


def test_gate_spacing_is_not_a_blanket_veto():
    state = "苏晴站在链锁栅门内侧。"
    f = issue("setting", "distorted", "S2", subject="门体", category="scene")
    g = dict(bars="gap", front="gate", lowestVisible="calf", knees="complete")
    r = report(f, geometry=g)
    assert fa.assess(r, rule(state=state))["usable"]
    assert not fa.assess(r, rule("strict",state))["usable"]
    assert not fa.assess(r, rule(state=state,critical=["setting"]))["usable"]
    for bars in ("both","broken","unknown","regular"):
        assert not fa.assess(report(f, geometry=dict(g,bars=bars)), rule(state=state))["usable"]


def test_agreement_ignores_cosmetic_issues_for_repair_only():
    f = issue("identity","wrong_identity",category="identity")
    first = report(f, issue("camera","too_tight",category="scene"))
    other = dict(report(f), model="independent")
    r = fa.assess(first, rule(), other)
    assert r["action"] == "repair" and r["matched"] == [0]
    assert fa.assess(first, rule(), dict(other,model="judge"))["action"] == "inspect"


def test_scores_dispatch_advice_without_billing_or_signoff():
    rows = [issue("wardrobe","wrong_color","S2"), issue("setting","wrong_color","S2"),
            issue("camera","too_wide","S2"), issue("style","wrong_color","S2"),
            issue("detail","other","S2"), issue("opening","wrong_pose","S2",category="action"),
            issue("camera","too_wide","S1")]
    for count, score, band in [(0,100,"优秀"),(1,90,"优秀"),(2,80,"可用"),(3,74,"保留并提示"),
                               (4,70,"保留并提示"),(5,68,"建议局部返修"),(6,60,"建议局部返修"),(7,54,"优先返工")]:
        outcome=fa.assess(report(*rows[:count]), rule())
        assert outcome["rating"]["score"] == score and outcome["rating"]["band"] == band
        assert outcome["usable"] == (score >= 70) and outcome["action"] != "repair"
        assert not outcome["needsSecond"]


def test_recommendations_need_same_model_inputs_policy_and_clean_continuity():
    basis = dict(brief="same", images=[dict(sha256="aaa", label="图1")])
    frame = report(contract=rule(),inputs=basis)
    value = dict(visualReview=frame)
    a = vc.frame_candidate(value)
    assert a["score"] == 100
    assert vc.frame_candidate(value, {"state":"different"})["score"] is None
    assert vc.frame_candidate(dict(value, consistencyReview=report(issue("user","missing"))))["score"] is None
    assert vc.frame_candidate(dict(visualReview=dict(frame,contract=rule("strict"))))["basis"] != a["basis"]
    assert vc.frame_candidate(dict(visualReview=dict(frame,model="another")))["basis"] != a["basis"]
    assert vc.frame_candidate(dict(visualReview=dict(frame,error="incomplete")))["score"] is None


def test_repair_keeps_only_a_better_comparable_ancestor(monkeypatch):
    inputs = dict(brief="same", images=[dict(sha256="new", label="图1")])
    child = dict(value=dict(visualReview=report(issue("camera", "too_tight"), contract=rule(), inputs=inputs)))
    previous = report(contract=rule(), inputs=dict(inputs, images=[dict(sha256="old", label="图1")]))
    row = dict(value=dict(visualReview=previous), runId="r", attempt=0)
    monkeypatch.setattr(vc.media_history, "read", lambda *args: row)
    monkeypatch.setattr(vc, "_path", lambda *args: None)
    monkeypatch.setattr(vc, "_saved", lambda path: None)
    def pick(excluded=False):
        return vc.retained(None, None, None, dict(output="shot.image"), child, "v0", exclude=lambda rev: excluded)
    assert pick()["mediaRevision"] == "v0"
    assert pick(True) is None
    previous["contract"] = rule("strict")
    assert pick() is None
    previous["contract"] = rule()
    previous.update(report(issue("camera", "too_tight")))
    assert pick() is None


def test_calibration_keeps_versions_separate():
    item = dict(group="same",image="1"*64,contract=rule(),review=report())
    result = frame_calibration.calibrate([item])
    assert result["profiles"]["normal"]["threshold"] == 70
    for mode in ("strict",None):
        with pytest.raises(ValueError, match="分开标定"):
            frame_calibration.calibrate([item,dict(item,contract=rule(mode),image="2"*64)])
