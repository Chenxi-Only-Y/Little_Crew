"""Production continuity checks. A missing observation never counts as a match."""
from hashlib import sha256

import pytest

from little_crew.runtime import frame_acceptance as fa, frame_finish, frame_joint
from little_crew.runtime import node_workflow_vision as vision, series_continuity
from little_crew.runtime.frame_observation import normalize

BRIEF = "成年女守塔人林舟，黑色短发、黄色防水外套、蓝色围巾。"
MATCH = dict(gender="女性", age_band="成年", outfit="黄色防水外套", outfit_accent="蓝色围巾")


@pytest.mark.parametrize("delta,issue", [
    (dict(gender="男性"), "性别"), (dict(age_band="老年"), "年龄"),
    (dict(outfit="黑风衣"), "服装"), (dict(outfit_accent="红色围巾"), "配饰")])
def test_character_preflight(delta, issue):
    sheet = dict(name="林舟", appearance={**MATCH, **delta})
    preflight = series_continuity.character_preflight
    preflight(BRIEF, [sheet], cast=["海鸥"])
    preflight(BRIEF, [sheet], cast=[])
    preflight("林舟走向木桌。", [sheet])
    with pytest.raises(ValueError, match=issue):
        preflight(BRIEF, [sheet], wardrobe={"林舟": ""})
    if issue in ("服装", "配饰"):
        preflight(BRIEF, [sheet], wardrobe={"林舟": "换装"})
    else:
        with pytest.raises(ValueError, match=issue):
            preflight(BRIEF, [sheet], wardrobe=["林舟"])


def test_changed_reference_requires_evidence(tmp_path):
    original = tmp_path / ("a"*32 + ".png")
    original.write_bytes(b"first")
    portrait = tmp_path / ("b"*32 + ".png")
    portrait.write_bytes(b"before")
    labels = ["人物「林舟」"]
    issue = dict(checkId="identity", fault="wrong_identity", subject="林舟", visibility="visible", severity="major")
    review = dict(contract=dict(cast=["林舟"], references=labels), findings=[issue],
                  inputs=dict(images=[dict(sha256=sha256(f.read_bytes()).hexdigest()) for f in (original, portrait)]))
    source = dict(value=dict(image=original.name, visualReview=review))
    anchor = frame_finish.bind_anchor(source, tmp_path, "v")
    def find(a):
        return frame_finish.correction_reference(a, ["林舟"], labels, [portrait])
    assert not find(anchor)
    portrait.write_bytes(b"after")
    assert find(anchor) == dict(ref=2, name="林舟", sha256=sha256(b"after").hexdigest())
    assert not frame_finish.correction_reference(anchor, ["林舟", "江"], labels, [portrait])
    issue["visibility"] = "hidden"
    assert not find(frame_finish.bind_anchor(source, tmp_path, "v"))


@pytest.mark.parametrize("mode,identity,composition,expected", [
    ("production", "same", "same", True), ("strict", "same", "same", False),
    ("production", "changed", "same", False), ("production", "same", "changed", False),
    ("production", "unknown", "same", False)])
def test_partial_face_after_correction(monkeypatch, mode, identity, composition, expected):
    c = fa.contract(dict(shotId="s", characters=["林舟"]), {}, bindings=["人物「林舟」"],
                    mode=mode, visible_only=True, correction=dict(name="林舟", ref=2, sha256="b"*64))
    def inspect(client, paths, body, **kw):
        assert "identity 仅与第2张" in body
        return dict(verdict="pass", findings=[], continuity=dict(
            actors=[dict(name="林舟", ref=2, view="side", same=["outline", "hair", "clothes"],
                         diff=[], note="侧脸轮廓、短发和黄外套相符")],
            style=dict(same=["paint"], diff=[], note="水彩")),
            preservation=dict(composition=composition, identity=identity, reason="核对新人物与原机位"))
    monkeypatch.setattr(vision, "inspect_images", inspect)
    labels = ["待审镜头首帧", "制作参考图 1", "返工原图"]
    r = vision.audit_images(None, [(label, None) for label in labels], "逐镜验收 frame/v1",
                            what="test", contract=c, allow_recovery=False)
    r["inputs"] = dict(images=[dict(label=k, sha256=v*64) for k, v in zip(labels, "abc")])
    outcome = fa.assess(r, c)
    assert outcome["usable"] is expected and not outcome["strict"]
    if expected:
        assert outcome["advisories"] and not outcome["rating"]["passed"]
        r["inputs"]["images"][1]["sha256"] = "d"*64
        assert not fa.assess(r, c)["usable"]


def test_planned_conditions_do_not_leak_opinions():
    def record(when, version):
        value = dict(continuityState=dict(place=dict(id="p", version=version, time=when)))
        return (1, "镜头", None, frame_joint.freeze(value))
    first = record("黄昏", 1)
    assert "允许黄昏转为夜晚" in frame_joint.brief([first, record("夜晚", 1)])
    assert "允许" not in frame_joint.brief([first, record("夜晚", 2)])
    assert "判通过" not in frame_joint.brief([first, record("判通过", 1)])


def test_occluded_hands_need_two_explicit_observations():
    item = dict(character="林舟", propId="p", prop="明信片", hand="left")
    seen = dict(image=1, target=1, hand="unknown", visibility="partial", evidence="手腕被袖口挡住")
    rec = dict(targets=[item], facts=[seen], pending=False, allowOcclusionNote=True)
    frames = [(1, "E01", None, rec)]
    def compare(*rows):
        return frame_joint.reconcile(frames, dict(verdict="pass", observedState=list(rows)))
    assert compare(seen)["advisories"] and compare(seen)["verdict"] == "pass"
    assert compare()["pending"] and compare(seen, seen)["pending"]
    visible = dict(seen, hand="right", facing="front", visibility="visible",
                   arm=[[3, 5], [5, 8], [5, 10]], evidence="右臂连到明信片")
    assert compare(visible)["conflicts"]
    visible["evidence"] = "画面右侧所以是右手"
    assert normalize([visible], [item])[0]["hand"] == "unknown"
    rec["allowOcclusionNote"] = False
    assert compare(seen)["verdict"] == "unverified"
