"""Occlusion belongs to opening staging. Never infer it from position or later beats."""
from io import BytesIO

from PIL import Image
import pytest

from little_crew.runtime import frame_acceptance as fa, frame_layout, frame_finish, frame_review_labels
from little_crew.runtime import node_workflow_vision
from little_crew.runtime.frame_direction import compile_frame
from little_crew.runtime.prompt_compiler import still
from little_crew.runtime.generation_intent import ShotIntent


def setup(state="窗框遮住苏晴的肩膀", *, cast=("苏晴",), size="medium_full", node=None, previs=False,
          angle="eye_level", **direction):
    s = dict(shotId="S01", shotSize=size, characters=list(cast), cameraAngle=angle,
             direction=dict(startState=state, **direction))
    d = compile_frame(s, node or {}, previs=previs)
    return dict(s, frameDecision=d), fa.contract(s, d)


@pytest.mark.parametrize("kind,front,part", [
    ("window", "窗框", "肩膀"), ("table", "桌沿", "腰部以下"), ("chair", "椅背", "下半身"),
    ("vehicle", "车窗框", "肩部"), ("tree", "树干", "半边身体"), ("door", "门框", "肩膀"),
    ("person", "小林", "一侧肩膀"),
])
def test_guide_reaches_request_and_preserves_foreground(tmp_path, kind, front, part):
    cast = ["小林", "苏晴"] if kind == "person" else ["苏晴"]
    shot, c = setup(f"{front}挡住了苏晴的{part}。", cast=cast)
    layout = c["direction"]["layout"]
    assert layout["objectKind"] == kind and layout["mode"] == "guide" and layout["subject"] == "苏晴"
    assert "occlusion" in c["scoring"]["required"]
    intent = ShotIntent(shot, 5, ())
    prompt = still(intent, {}, [], "", [])[0]
    for text in (prompt, intent.still("")):
        assert "膝盖以上入镜" not in text and "完整保留膝部" not in text and "取至膝下" in text
    request = dict(prompt=prompt, width=640, height=480)
    result = frame_layout.attach(request, layout, tmp_path, 2)
    assert result["mode"] == "guide" and "前后遮挡" in request["prompt"]
    def mask(raw):
        return {i for i, v in enumerate(Image.open(BytesIO(raw)).convert("L").tobytes()) if v == 42}
    raw = (tmp_path / request["linkedReferenceImages"][-1]).read_bytes()
    near = mask(raw)
    assert near and near == mask(frame_layout.draw(layout, 640, 480, scale_permille=880))
    bare = frame_layout.draw(dict(layout, kind="gate", foreground=False, locked=False), 640, 480)
    back = Image.open(BytesIO(bare)).convert("L").tobytes()
    assert any(back[i] in (103, 120, 86) for i in near)
    assert frame_layout.attach(request, layout, tmp_path, 1)["mode"] == "text"


def test_pose_and_fallback():
    for state, facts in [("苏晴的右肩被窗棂挡住。", []), ("", [dict(character="苏晴",pose="右肩被窗棂遮住")]),
                         ("苏晴被窗棂挡住右肩。", [])]:
        shot, c = setup(state, startFacts=facts)
        layout = c["direction"]["layout"]
        assert layout["mode"] == "text" and layout["part"] == "右肩"
        assert "occlusion" in c["checks"] and "正常遮挡" in c["visibility"]
        assert fa.evidence_issue(dict(findings=[]), c)
    assert setup("苏晴坐在床边，窗框遮住苏晴的肩。")[1]["direction"]["layout"]["mode"] == "text"
    assert setup(node={"frameGuideMode":"text"})[1]["direction"]["guideDisabled"]
    assert setup(previs=True)[1]["direction"]["layout"]["mode"] == "previs"
    assert setup(node=dict(freeCreation=True))[1]["direction"] == {}
    assert "occlusion" not in setup(node=dict(sourceText="让人物无遮挡"))[1]["checks"]
    assert "occlusion" not in setup(angle="pov")[1]["checks"]
    changed = setup(node=dict(sourceText="树干遮住苏晴的左肩。"))[1]["direction"]["layout"]
    assert changed["mode"] == "text" and changed["occluder"] == "树干" and changed["part"] == "左肩"
    assert "naturalOverlap" not in setup("一只猫在桌后。", cast=())[1]["direction"]


@pytest.mark.parametrize("state", [
    "苏晴坐在桌后。", "苏晴站在树干后方。", "玻璃遮住苏晴的肩。", "窗框没有遮住苏晴的肩。",
    "窗框遮住陌生人的肩。", "苏晴挡住苏晴的肩。", "窗框遮住苏晴的肩，树干挡住苏晴的手。",
    "随后，窗框遮住苏晴的肩。", "窗框遮住脸。", "苏晴站在路边。"
])
def test_no_inferred_occlusion(state):
    shot, c = setup(state, endState="树干挡住苏晴的肩膀。")
    assert "occlusion" not in c["checks"]
    if "窗框遮住苏晴的肩，树干" in state:
        assert c["direction"]["layout"]["mode"] == "text" and c["direction"]["naturalOverlap"]
    if "后方" in state or "桌后" in state:
        assert "若发生重叠" in c["direction"]["composition"]
        assert "完整保留膝部" not in still(ShotIntent(shot, 5, ()), {}, [], "", [])[0]


def audit(monkeypatch, tmp_path, obs, row=None):
    _, c = setup()
    def inspect(_, paths, prompt, **kwargs):
        assert "overlap=expected" in prompt and "structure=intact" in prompt
        return dict(verdict="revise" if row else "pass", geometry=obs, findings=[row] if row else [])
    monkeypatch.setattr(node_workflow_vision, "inspect_images", inspect)
    report = node_workflow_vision.audit_images(None, [("待审镜头首帧", tmp_path)], fa.brief(c), what="test", contract=c)
    report["contract"] = c
    return report, fa.assess(report, c)


def finding(**kwargs):
    return dict(dict(image=1, category="scene", checkId="occlusion", fault="distorted", visibility="visible",
                     impact="S2", severity="minor", subject="窗框", problem="窗框在肩部断开", suggestion="拉远镜头"), **kwargs)


def scope(report):
    return frame_finish.repair_scope(dict(value=dict(visualReview=report)), dict(report="visualReview", index=0))


def test_do_not_infer_crop_or_waive_identity(monkeypatch, tmp_path):
    obs = dict(overlap="expected", structure="intact")
    report, result = audit(monkeypatch, tmp_path, obs)
    assert result["strict"]
    labels = frame_review_labels.predictions(dict(review=report, contract=report["contract"]))
    assert labels["vision"]["structure"] == "intact" and labels["vision"]["overlap"] == "expected"
    for other in ({}, dict(obs, structure="unknown"), dict(obs, overlap="missing"), dict(obs, overlap=[])):
        assert not audit(monkeypatch, tmp_path, other)[1]["usable"]
    row = finding(checkId="camera", fault="too_tight", subject="苏晴", problem="肩部不可见")
    report, result = audit(monkeypatch, tmp_path, obs, row)
    assert not result["usable"] and scope(report)["repairBlocked"]
    report, result = audit(monkeypatch, tmp_path, dict(obs, crop="yes"), dict(row, problem="下沿截在大腿"))
    assert scope(report)["reframe"]
    identity = finding(checkId="identity", fault="wrong_identity", subject="苏晴", problem="人物身份错误",
                       impact="S0", severity="major")
    assert not audit(monkeypatch, tmp_path, obs, identity)[1]["usable"]


def test_two_reviewers_must_agree_before_repair(monkeypatch, tmp_path):
    obs = dict(overlap="reversed", structure="intact")
    row = finding(fault="reversed", impact="S1", severity="major", problem="窗框在苏晴身后")
    r, result = audit(monkeypatch, tmp_path, obs, row)
    assert result["action"] == "inspect"
    r["model"] = "deepseek-flash"
    second = dict(r, model=fa.SECOND)
    assert fa.assess(r, r["contract"], second)["action"] == "repair"
    second["geometry"] = dict(obs, overlap="expected")
    assert fa.assess(r, r["contract"], second)["action"] == "inspect"


@pytest.mark.parametrize("relation,structure,fault", [
    ("reversed","intact","reversed"), ("missing","intact","missing"),
    ("misplaced","intact","wrong_pose"), ("expected","broken","distorted"),
])
def test_only_matching_visible_evidence_can_repair(monkeypatch, tmp_path, relation, structure, fault):
    obs = dict(overlap=relation, structure=structure)
    row = finding(fault=fault)
    report, result = audit(monkeypatch, tmp_path, obs, row)
    assert report["geometry"]["state"] == "deviation"
    assert not result["usable"] and result["rating"]["veto"]
    assert not scope(report)["reframe"] and "窗框在前" in scope(report)["corrections"][0]
    report, result = audit(monkeypatch, tmp_path, obs, dict(row, subject="远处窗台"))
    assert report["geometry"]["state"] == "conflict" and scope(report)["repairBlocked"]
