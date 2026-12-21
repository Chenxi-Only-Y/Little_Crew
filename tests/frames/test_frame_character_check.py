"""Character evidence protocol exercised through the real review gateway, offline."""
import json
from types import SimpleNamespace

from PIL import Image
import pytest

from little_crew.runtime import frame_acceptance as fa, frame_face_ratios as faces, node_workflow_vision as vision


def contract(*roles, mode="production"):
    return fa.contract(dict(shotId="s", characters=["晴"], direction=dict(startState="晴换了雨衣")),
                       {}, bindings=roles or ["人物「晴」", "场景"], mode=mode)


def actor(**patch):
    return {**dict(name="晴", ref=2, view="front", same=["outline", "features", "clothes"], diff=[], note="下颌与眼型相符，已换雨衣"), **patch}


def finding(check, fault, **patch):
    return {**dict(checkId=check, fault=fault, category="identity" if check == "identity" else "costume",
                   problem=check+"偏差", suggestion="还原参考", image=1, subject="晴", visibility="visible",
                   severity="major" if fault == "wrong_identity" else "minor", impact="S0" if fault == "wrong_identity" else "S2"), **patch}


def audit(tmp_path, *items, actors=None, style=None, c=None, model="one", **patch):
    c = c or contract()
    sample = tmp_path/"sample.png"
    Image.new("RGB", (64, 64)).save(sample)
    samples = [("待审镜头首帧", sample)]+[("制作参考图 "+str(i+1), sample) for i in range(len(c["references"]))]
    body = dict(verdict="revise" if items else "pass", findings=list(items),
                continuity=dict(actors=[actor()] if actors is None else actors,
                                style=style or dict(same=["lines", "render"], diff=[], note="线条相符")))
    body.update(patch)
    calls = []

    def chat(prompt, *a, **kw):
        calls.append(prompt)
        return json.dumps(body, ensure_ascii=False)
    report = vision.audit_images(SimpleNamespace(chat_image=chat), samples, fa.brief(c), contract=c, what="test")
    assert len(calls) == 1 and ("continuity={" in calls[0]) == bool(c.get("characterCheck"))
    return dict(report, model=model)


def test_known_display_names_normalize_only_at_ingress(tmp_path):
    r = audit(tmp_path, actors=[actor(view="正脸", same=[" Outline 脸型 ", "眉眼鼻唇", "CLOTHES"])],
              style=dict(same=["线条", "render 渲染"], diff=[], note="线条一致"))
    assert r["reviewDiagnostics"]["normalized"]
    assert r["continuity"]["actors"][0]["same"] == ["outline", "features", "clothes"]
    bad_ref = audit(tmp_path, actors=[actor(ref=3, same=["未知"])])
    assert "错配" in bad_ref["error"]
    assert fa.assess(r, contract())["strict"]
    for bad in (["脸型", "outline"], ["未知", "features"], ["lines", "features"]):
        result = audit(tmp_path, actors=[actor(same=bad)])
        assert result["error"] and not fa.assess(result, contract())["usable"]


def test_changed_outfit_is_not_identity(tmp_path):
    c = contract()
    r = audit(tmp_path)
    assert fa.assess(r, c)["action"] == "pass"
    a = r["characterComparison"]["actors"][0]
    assert a["identity"]["score"] == a["wardrobe"]["score"] == 100
    assert a["identity"]["same"] == ["脸型", "眉眼鼻唇"]
    r = audit(tmp_path, finding("wardrobe", "wrong_color"), actors=[
              actor(same=["outline", "spacing", "hair"], diff=["clothes"])])
    a = r["characterComparison"]["actors"][0]
    assert a["identity"]["score"] == 100 and a["wardrobe"]["score"] == 38
    rating = fa.assess(r, c)["rating"]
    assert rating["passed"] and [d["key"] for d in rating["breakdown"] if d["loss"]] == ["wardrobe"]
    assert sum(d["weight"] for d in rating["breakdown"]) == 100


@pytest.mark.parametrize("view,same,enough", [
    ("front", ["spacing", "features"], True), ("side", ["outline", "features"], True),
    ("partial", ["outline", "mark"], True), ("back", ["mark", "build"], True),
    ("far", ["build", "clothes"], False), ("back", ["hair", "clothes"], False),
    ("hidden", [], False), ("partial", ["features"], False), ("side", ["features", "spacing"], False),
    ("back", ["outline", "features"], False)])
def test_visible_only(tmp_path, view, same, enough):
    r = audit(tmp_path, actors=[actor(view=view, same=same)])
    a = fa.assess(r, contract())
    assert a["usable"] == enough
    if not enough:
        assert r["verdict"] == "unverified" and a["rating"]["score"] is None and not a["needsSecond"]


@pytest.mark.parametrize("actors", [[], [actor(name="江")], [actor(ref=True)], [actor(ref=3)], [actor(ref=4)],
                                    [actor(same=[{}])], [actor(same=["hair", "hair"])], [actor(diff=["outline"])],
                                    [actor(diff=["build"])], [actor(note="")], [actor(), actor()]])
def test_malformed_or_conflicting_evidence_is_never_usable(tmp_path, actors):
    r = audit(tmp_path, actors=actors)
    assert r.get("error") and fa.assess(r, contract())["action"] == "inspect"


def test_each_actor_chooses_own_reference(tmp_path):
    c = contract("场景", "人物「晴」", "人物「晴」", "人物「江」")
    r = audit(tmp_path, actors=[actor(name="江", ref=5), actor(ref=4)], c=c)
    assert fa.assess(r, c)["strict"]
    assert [a["name"] for a in r["characterComparison"]["actors"]] == ["江", "晴"]
    assert not fa.assess(audit(tmp_path, actors=[actor(ref=3), actor(ref=4)], c=c), c)["usable"]


def test_disputed_identity_and_replay(tmp_path):
    f = finding("identity", "wrong_identity")
    a = actor(same=["hair"], diff=["outline", "features"])
    b = actor(same=["hair"], diff=["outline", "spacing"])
    r = audit(tmp_path, f, actors=[a])
    other = audit(tmp_path, f, actors=[b], model="other")
    assert fa.assess(r, contract(), other)["action"] == "inspect"
    assert fa.assess(r, contract(), dict(r, model="other"))["action"] == "repair"
    r["continuity"]["actors"][0]["diff"] = ["outline"]
    assert not fa.assess(r, contract())["needsSecond"]
    assert fa.assess(r, contract(), other)["action"] == "inspect"


def test_style_does_not_penalize_lighting(tmp_path):
    r = audit(tmp_path, finding("style", "wrong_color", category="other"),
              style=dict(same=["lines", "render"], diff=["paint"], note="上色方式不同"))
    assert r["characterComparison"]["style"]["score"] == 65
    rating = fa.assess(r, contract())["rating"]
    assert [d["key"] for d in rating["breakdown"] if d["loss"]] == ["style"]


def test_contradictory_minor_opinion_is_held(tmp_path):
    r = audit(tmp_path, finding("identity", "wrong_shape"), actors=[actor(same=["hair"], diff=["outline", "features"])])
    assert r["characterComparison"]["hold"] and not fa.assess(r, contract())["usable"]


def test_live_review_records_exact_reference(tmp_path, monkeypatch):
    from little_crew.runtime.workflow_engines.image import _visual_check
    monkeypatch.delenv("LITTLE_CREW_LANDMARK_DIR", raising=False)
    c = contract("场景", "人物「晴」")
    images = []
    for n, label in enumerate(("待审镜头首帧", "制作参考图 1", "制作参考图 2")):
        path = tmp_path/f"{n:032d}.png"
        Image.new("RGB", (80, 80), (n, 0, 0)).save(path)
        images.append((label, path))
    def reply(prompt, *args, **kwargs):
        assert "continuity" in prompt and "图3=人物「晴」" in prompt
        return json.dumps(dict(verdict="pass", findings=[], continuity=dict(actors=[actor(ref=3)],
                               style=dict(same=["lines"], diff=[], note="线稿相符"))))
    run = SimpleNamespace(output="shot.image", node={"visionModel":"judge"}, providers=[],
                          vision=SimpleNamespace(chat_image=reply))
    r = _visual_check(run, images, fa.review_brief(c, {}, c["references"]), what="首帧", contract=c)
    assert r["characterComparison"]["actors"][0]["ref"] == 3
    assert r["inputs"]["images"][2]["file"] == images[2][1].name
    assert fa.assess(r, c)["strict"]


def test_legacy_no_bound_reference(tmp_path):
    c = contract("上传", "场景")
    r = audit(tmp_path, c=c, continuity=None)
    assert "characterComparison" not in r and fa.assess(r, c)["strict"]


def test_omission_or_wrong_track_cannot_clear_an_identity_error(tmp_path):
    for r in [audit(tmp_path, continuity=None), audit(tmp_path, finding("wardrobe", "wrong_identity")),
              audit(tmp_path, finding("identity", "wrong_identity"), actors=[actor(diff=["hair"])])]:
        result = fa.assess(r, contract())
        assert result["action"] == "inspect" and not result["needsSecond"]


def test_local_measurement_uses_only_comparable_spans():
    points = {i: SimpleNamespace(x=x, y=y) for i, x, y in [
        (33, .3, .3), (263, .7, .3), (133, .4, .3), (362, .6, .3), (152, .5, .8), (1, .5, .5),
        (13, .5, .65), (234, .2, .4), (454, .8, .4), (172, .3, .6), (397, .7, .6)]}
    assert faces.ratios(points, (1000, 1000))[1]["jaw"] == pytest.approx(2/3)
    assert faces.ratios(points, (110, 110)) is None
    points[1].x = .68
    values = faces.ratios(points, (1000, 1000))[1]
    assert "jaw" not in values and values["nose"] == pytest.approx(.4)
    points[152].y = 1.1
    assert faces.ratios(points, (1000, 1000)) is None
