"""Real review boundary with synthetic provider replies. No network or downloads."""
import json
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from little_crew.agent.llm import LLMError
from little_crew.runtime import frame_acceptance as fa, frame_lines, frame_landmarks
from little_crew.runtime import node_workflow_vision as vision


def policy(kind=None):
    layout = {"kind": kind, "mode": "guide", "foreground": True, "subject": "晴"}
    if kind == "gate":
        layout["gatePattern"] = "regular/v1"
    if kind == "close":
        layout["headRange"] = [650, 850]
    return fa.contract({"shotId": "s", "characters": ["晴"], "direction": {"startState": "晴站在码头。"}},
                       {"layout": layout} if kind else {}, mode="production")


def issue(**kwargs):
    return dict(dict(image=1, category="scene", problem="人物处间距明显异常", severity="minor", impact="S2",
                     visibility="visible", fault="distorted", subject="门体", checkId="setting",
                     area="左门", evidence="门杆不齐", suggestion="修复门杆"), **kwargs)


def audit(tmp_path, body, c=None, allow=False):
    c = c or policy()
    path = tmp_path/"sample.png"
    Image.new("RGB", (320, 240)).save(path)
    calls = []

    def reply(*args, **kw):
        calls.append(args[0])
        if isinstance(body, Exception):
            raise body
        return body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
    result = vision.audit_images(SimpleNamespace(chat_image=reply), [("待审镜头首帧", path)],
                                 fa.brief(c), what="test", contract=c, allow_recovery=allow)
    assert len(calls) == 1
    return result


@pytest.mark.parametrize("body,code", [
    ("", "empty"), ("{{", "json"), ('{"verdict":"pass","findings":[],"verdict":"reject"}', "multiple"),
    ('{"verdict":"pass","findings":[]}{"verdict":"reject"}', "multiple"),
    ('[{"verdict":"pass","findings":[]}]', "json"),
    ({"verdict": "revise", "findings": []}, "contradiction"),
    ({"verdict": "pass", "findings": None}, "schema"),
    ({"verdict": "revise", "findings": [issue(image=True)]}, "reference"),
    ({"verdict": "revise", "findings": [issue(image=2)]}, "reference"),
    ({"verdict": "revise", "findings": [issue(checkId=[])]}, "schema"),
    ({"verdict": "revise", "findings": [issue(impact="foo")]}, "schema"),
    ({"verdict": "revise", "findings": [issue()]*9}, "schema"),
    (LLMError("output-limit", "sensitive contents"), "limit"),
    (LLMError("network", "sensitive contents"), "provider"),
    (TimeoutError("sensitive contents"), "provider"),
])
def test_diagnostics_without_retry_or_payload_leaks(tmp_path, body, code):
    r = audit(tmp_path, body)
    assert r["reviewDiagnostics"]["code"] == code and r["verdict"] == "unverified"
    assert "sensitive" not in str(r)
    outcome = fa.assess(r, policy())
    assert not outcome["usable"] and not outcome["needsSecond"] and outcome["action"] == "inspect"
    assert outcome["rating"]["score"] is None


def test_legacy_advice_does_not_authorize_repair(tmp_path):
    body = dict(verdict="revise", findings=[dict(image=1, problem="主体偏右", suggestion="左移")])
    r = audit(tmp_path, body)
    assert r["verdict"] == "revise" and r["findings"][0]["problem"] == "主体偏右"
    assert r["reviewDiagnostics"]["code"] == "schema"
    result = fa.assess(r, policy())
    assert result["rating"]["score"] is None and not result["needsSecond"] and result["action"] == "inspect"


def test_obstruction_is_conditional(tmp_path):
    body = dict(verdict="pass", findings=[], geometry=dict(front="gate", lowestVisible="calf",
                knees="complete", obstruction="none", bars="regular"))
    r = audit(tmp_path, body, policy("gate"))
    assert "obstruction" not in r["geometry"] and r["reviewDiagnostics"]["code"] == "ok"
    body["geometry"]["obstruction"] = "crop"
    assert audit(tmp_path, body, policy("gate"))["reviewDiagnostics"]["code"] == "contradiction"


def test_benign_wrappers_normalized_once(tmp_path):
    body = {"verdict": "ReVise", "findings": [issue(image="图 1", checkId=" CAMERA ", fault="too_wide")]}
    r = audit(tmp_path, "~~~json\n"+json.dumps(body)+"\n~~~", allow=True)
    trace = r["reviewDiagnostics"]
    assert trace["normalized"] and trace["unwrapped"] and len(trace["responseHash"]) == 64
    assert trace["code"] == "ok" and r["findings"][0]["checkId"] == "camera"


@pytest.mark.parametrize("suggestion", [None, "无需修改"])
def test_no_demotion_of_blocker(tmp_path, suggestion):
    r = audit(tmp_path, dict(verdict="revise", findings=[issue(severity="BLOCKER", suggestion=suggestion)]))
    assert r["findings"][0]["impact"] == "S0" and not fa.assess(r, policy())["usable"]


def test_conflict_preserved_and_never_repairs(tmp_path):
    c = policy("close")
    r = audit(tmp_path, dict(verdict="revise", geometry=dict(headBox=[11, 50, 870, 800], crown="complete",
                                                             lowestVisible="shoulder"), findings=[issue(checkId="camera", fault="too_wide")]), c)
    assert r["reviewDiagnostics"]["code"] == "contradiction"
    assert r["geometry"]["headHeight"] == 750
    assert fa.assess(r, c, r)["action"] == "inspect"
    empty = audit(tmp_path, dict(verdict="pass", findings=[]), c)
    assert empty["reviewDiagnostics"]["code"] == "geometry" and not fa.assess(empty, c)["usable"]


def test_line_spacing_and_padding(tmp_path, monkeypatch):
    monkeypatch.delenv("LITTLE_CREW_LANDMARK_DIR", raising=False)
    pic = Image.new("RGB", (1000, 600), "white")
    for x in range(100, 901, 100):
        ImageDraw.Draw(pic).rectangle((x-5, 0, x+5, 599), fill="black")
    path = tmp_path/"frame.png"
    pic.save(path)
    fmt = dict(received=[1000, 500], output=[1000, 600], adjusted=True)
    r = frame_landmarks.check(dict(verdict="pass", findings=[]), policy("gate"), path, padded=fmt)
    px = r["pixelGeometry"]
    assert all(abs(step-100) < 3 for step in px["groups"][0]["spacing"])
    assert px["viewport"] == [0, 83, 1000, 917] and "localGeometry" not in r
    assert frame_lines.conflict(px, policy("gate")["direction"]["layout"], {}, "different")
    assert frame_lines.viewport((1000, 600), dict(fmt, received=[800, 600])) == (100, 0, 900, 600)
    assert frame_lines.intervals([100, 200, 300, 440, 540, 640], 1000) == []


def test_edges_measured_but_do_not_decide_occlusion():
    pic = Image.new("RGB", (1000, 600), "white")
    layout = dict(kind="overlap")
    pose = dict(composition=dict(points={"leftShoulder": [400, 450], "rightShoulder": [600, 450]}))
    ImageDraw.Draw(pic).rectangle((366, 0, 374, 599), fill="black")
    args = pic, "abc", layout, pose, [0, 0, 1000, 1000]
    assert not frame_lines.measure(*args)["intersects"]
    ImageDraw.Draw(pic).rectangle((500, 0, 508, 599), fill="black")
    px = frame_lines.measure(*args)
    assert px["intersects"] and not frame_lines.conflict(px, layout, {"overlap": "missing"})
    assert frame_lines.measure(pic, "abc", layout, None, [0, 0, 1000, 1000])["state"] == "unknown"


def test_gap_needs_local_support_and_cannot_cross_a_divider():
    bars = [100, 200, 300, 460, 560, 660]
    gap = frame_lines.isolated_gap(bars, 1000, [320, 390], bars)
    assert gap["distance"] == 160
    assert not frame_lines.isolated_gap(bars, 1000, [320, 390], bars+[380])
    assert not frame_lines.isolated_gap(bars, 1000, [500, 620], bars)
    assert not frame_lines.isolated_gap(bars, 1000, None, bars)
    px = dict(version=frame_lines.VERSION, kind="gate", state="observed", gap=gap)
    assert frame_lines.conflict(px, policy("gate")["direction"]["layout"], dict(bars="regular"))


def test_spacing_disagreement_never_grants_pass_or_repair():
    c = policy("gate")
    review = dict(verdict="revise", findings=[dict(issue(), sample="待审镜头首帧")],
                  geometry=dict(front="gate", bars="gap", knees="complete", lowestVisible="calf"),
                  pixelGeometry=dict(kind="gate", state="observed", version=frame_lines.VERSION, actorIntervals=[82, 81, 83]))
    assert "间距" in fa.evidence_issue(review, c)
    assert fa.assess(review, c)["action"] == "inspect"
