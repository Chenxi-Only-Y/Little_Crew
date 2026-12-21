"""Independent landmarks are a veto or an abstention, never a model override."""
from hashlib import sha256
from types import SimpleNamespace

from PIL import Image
import pytest

from little_crew.runtime import frame_acceptance as fa, frame_landmarks as lm, frame_layout
from little_crew.runtime.frame_calibration import calibrate
from little_crew.runtime.frame_blind_review import sheet
from little_crew.runtime.workflow_engines import image as engine


def frame(kind="gate"):
    layout = dict(kind=kind, mode="guide", version="layout/v1", foreground=True, subject="晴",
                  headRange=[650, 850], locked=True, reason="景别")
    return fa.contract(dict(shotId="S", characters=["晴"], shotSize="close" if kind=="close" else "medium_full"),
                       dict(layout=layout))


def finding():
    return dict(sample="待审镜头首帧", checkId="camera", subject="晴", severity="major", visibility="visible",
                fault="too_tight", impact="S1", category="scene", problem="景别偏紧")


def observed(kind="gate", **values):
    return dict(version=lm.VERSION, state="measured", kind=kind, **values)


def test_disabled_and_incomplete(tmp_path, monkeypatch):
    monkeypatch.delenv("LITTLE_CREW_LANDMARK_DIR", raising=False)
    assert not lm.detect(None, frame())
    monkeypatch.setenv("LITTLE_CREW_LANDMARK_DIR", str(tmp_path))
    assert lm.detect(None, frame(), padded=True)["state"] == "unknown"
    assert lm.detect(tmp_path/"missing.png", frame())["state"] == "unknown"
    assert lm.detect(None, dict(frame(), cast=["晴", "雨"])) is None


def test_real_review_entry_point_and_pixel_identity(tmp_path, monkeypatch):
    f = tmp_path/"frame.png"
    Image.new("RGB", (72, 48)).save(f)
    run = SimpleNamespace(providers=[], output="shot.image", node={"visionModel":"judge"}, vision=object())
    monkeypatch.setattr(engine, "audit_images", lambda *a, **k: dict(verdict="pass", findings=[],
                        geometry=dict(headBox=[30, 50, 600, 810])))
    for chin, digest in [(690, sha256(f.read_bytes()).hexdigest()), (810, "0"*64)]:
        local = observed("close", chin=chin, visibleHead=chin-50, image=digest)
        monkeypatch.setattr(lm, "detect", lambda *a, **k: local)
        r = engine._visual_check(run, [("待审镜头首帧", f)], "brief", what="test", contract=frame("close"))
        assert r["reportedVerdict"] == "pass" and r["verdict"] == "unverified"
        assert not fa.assess(r, frame("close"))["usable"] and r["error"]
        assert r["localGeometry"] == local


@pytest.mark.parametrize("edge,y,complete", [("thigh",820,"unknown"), ("knee",993,"complete")])
def test_knee_disagreement_replayed(edge, y, complete):
    c = frame()
    r = dict(geometry=dict(lowestVisible=edge, front="gate", knees=complete),
             verdict="pass", findings=[], localGeometry=observed(kneeY=y))
    assert "膝" in fa.evidence_issue(r, c)
    assert fa.assess(r,c)["rating"]["score"] is None


def test_target_must_be_fixed_without_mutating_normal_acceptance():
    c = frame()
    r = dict(geometry=dict(lowestVisible="thigh", front="gate", knees="unknown"), verdict="revise",
             findings=[finding()], localGeometry=dict(version=lm.VERSION, kind="gate", state="partial"))
    assert fa.assess(r, c)["usable"]
    lock = dict(reframe=True, identity="same", composition="changed")
    a = fa.assess(dict(r, preservation=lock), c)
    assert not a["usable"] and a["rating"]["score"]==92 and a["rating"]["veto"]
    assert a["action"]=="inspect" and not a["needsSecond"]
    assert not frame_layout.adjustment(dict(r, contract=c), r["findings"])
    passed = dict(r, verdict="pass", findings=[], geometry=dict(front="gate", lowestVisible="knee", knees="complete"),
                  preservation=lock)
    assert not fa.assess(passed,c)["strict"]
    assert fa.assess(dict(passed, localGeometry=observed(kneeY=860)), c)["strict"]


def test_correction_uses_selected_evidence_and_guide(tmp_path):
    c = frame()
    layout = c["direction"]["layout"]
    r = dict(contract=c, geometry=dict(lowestVisible="knee", front="gate", knees="partial"),
             localGeometry=observed(kneeY=960))
    change = frame_layout.adjustment(r, [finding()])
    assert change["scale"] == 917 and change["source"] == "landmarks"
    req = dict(prompt="p", width=768, height=512)
    result = frame_layout.attach(req,layout,tmp_path,4,change)
    assert result["scalePermille"] == 917 and result["scaleSource"] == "landmarks"
    assert not frame_layout.adjustment(r, [dict(finding(),subject="其他")])
    assert not frame_layout.adjustment(dict(r,error="mixed"),[finding()])


def test_close_only_corrects_corroborated_direction():
    c=frame("close")
    r=dict(contract=c,geometry=dict(headBox=[10,10,700,910]),
           localGeometry=observed("close", chin=912, visibleHead=890))
    assert frame_layout.adjustment(r,[finding()])["scale"]==900
    r["localGeometry"]["state"]="partial"
    assert not frame_layout.adjustment(r,[finding()])


def test_labelled_severity_unknown_is_not_a_false_block(tmp_path):
    c=frame()
    f=tmp_path/"f.png"
    Image.new("RGB",(64,48)).save(f)
    digest=sha256(f.read_bytes()).hexdigest()
    s=dict(image=digest, group="shot",contract=c,review=dict(verdict="pass",findings=[],
           geometry=dict(front="gate",lowestVisible="knee",knees="complete")))
    label=dict(image=digest,contractHash=c["hash"], reviewer="human",keep=True,split="fit",grade="S2")
    assert calibrate([s])["severity"]["agreement"] is None
    assert calibrate([s],[label])["severity"]["underrated"] == 1
    page=sheet([s],{digest:f})
    assert "最严重问题" in page and "humanGrade" not in page
    with pytest.raises(ValueError):
        calibrate([s],[dict(label,grade="bad")])
    s["review"]["error"]="conflict"
    results=calibrate([s],[label])
    assert results["severity"]["unknown"]==1 and results["profiles"]["normal"]["current"]["falseBlock"] is None
    s["review"]["localGeometry"]=observed(image="0"*64)
    with pytest.raises(ValueError):
        calibrate([s],[label])
