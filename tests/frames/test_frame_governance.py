"""Regression cases for the gate composition experiment. Never contact a provider."""
from hashlib import sha256

from PIL import Image
import pytest

from little_crew.runtime import frame_acceptance as fa, frame_layout, generation_quality
from little_crew.runtime import prompt_compiler as pc
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.node_workflow_roles import RoleRun

GATE = dict(kind="gate", mode="guide", subject="晴", foreground=True, locked=True,
            version="layout/v1", reason="门前后")
SHOT = dict(shotSize="medium_full", characters=["晴"], frameDecision=dict(layout=GATE))


def review(edge="knee", **fields):
    finding = dict(sample="待审镜头首帧", subject="晴", checkId="camera", fault="too_tight",
                   problem="取景偏紧", visibility="visible", category="scene", severity="major", impact="S1")
    finding.update(fields)
    return dict(contract=fa.contract(SHOT, SHOT["frameDecision"]), model="deepseek-flash",
                verdict="revise", geometry=dict(front="gate", lowestVisible=edge), findings=[finding])


@pytest.mark.parametrize("report", [
    review(), review("calf"), review("feet"), review("thigh", fault="too_wide"),
    review("thigh", checkId="setting", fault="reversed"),
    review("calf", fault="other", problem="下沿截在大腿中段，双膝未完整入镜"),
])
def test_conflicting_evidence_cannot_be_scored_or_repaired(report):
    outcome = fa.assess(report, report["contract"], dict(report, model=fa.SECOND))
    assert outcome["action"] == "inspect" and not outcome["usable"]
    assert outcome["rating"]["score"] is None and not outcome["matched"]
    with pytest.raises(ValueError):
        generation_quality.manual_finding(dict(type="shot.image", value=dict(visualReview=report)),
                                          dict(report="visualReview", index=0))


def test_geometry_distinguishes_crop_and_angle():
    report = review("knee", fault="other", problem="机位偏低")
    assert frame_layout.measure(GATE, report["geometry"], report["findings"])["state"] == "match"
    assert frame_layout.measure(GATE, dict(report["geometry"], knees="partial"),
                                review()["findings"])["state"] == "deviation"


def test_partial_evidence_never_auto_repairs():
    c = fa.contract(SHOT, {})
    r = review("thigh", visibility="partial")
    assert fa.assess(r, c, dict(r, model=fa.SECOND))["action"] == "inspect"


def test_compact_preserves_authored_and_removes_generated_duplicates():
    shot = dict(SHOT, direction=dict(startState="晴站在门内，黑色齐耳短发，鞋面浸透，双手自然垂下。"),
                continuityFacts=["晴穿戴：红色外套、米色长裤，鞋面浸透", "晴姿态：双手自然垂下"])
    text, info = pc.still(ShotIntent(shot, 4, ()), {"params":{"prompt":"清透手绘"}},
                          ["晴：黑色齐耳短发，红色外套、米色长裤"], pc.SHARED+"黑色齐耳短发，红色外套，双手自然垂下", [])
    assert "鞋面" not in text and "晴站在门内" in text
    assert all(text.count(x)==1 for x in ("黑色齐耳短发","红色外套","米色长裤","双手自然垂下"))
    assert info["decisions"] and "鞋面" in shot["direction"]["startState"]
    text, _ = pc.still(ShotIntent(shot, 4, ()), {"sourceText":"必须拍到鞋面浸透"}, [], "", [])
    assert "必须拍到鞋面浸透" in text and "无需拍到鞋" not in text


@pytest.mark.parametrize("reframe,limit,expected", [(True,3,"guide"),(True,2,"text"),(False,3,"original")])
def test_repair_reference_assignment(tmp_path, reframe, limit, expected):
    files = [str(i)*32+".png" for i in (1,2,3)]
    for name in files:
        Image.new("RGB", (48,32)).save(tmp_path/name)
    node = dict(output="shot.image",params={},frameGuideLimit=limit,executionVersion="x")
    sent=[]
    run = RoleRun(None,node,{},tmp_path,None,sent.append)
    run.frame_anchor = dict(file=files[2], revision="v1",limit=limit, reframe=reframe,
                            sha256=sha256((tmp_path/files[2]).read_bytes()).hexdigest(),
                            adjustment=dict(layout=GATE,scale=880))
    run.image("开场",linked_images=files[:2],camera=SHOT,
              compilation=dict(profile="GPT Image",decisions=[],bindings=["人物「晴」","场景"]))
    req,=sent
    refs=frame_layout.render_references(req)
    detail=run.generation_details[-1]
    assert refs[:2]==files[:2] and len(refs)<=limit
    assert detail["frameGuide"]["mode"]==expected
    assert (files[2] in refs) is not reframe
    assert detail["compilation"]["sha256"]==sha256(req["prompt"].encode()).hexdigest()
    if expected=="guide":
        assert "图片 3 只约束" in req["prompt"] and detail["frameGuide"]["scalePermille"]==880


def test_user_wardrobe_overrides_generated_notes_without_merging_two_people():
    node = dict(sourceText="必须改穿蓝色外套")
    attrs = ["晴：黑色齐耳短发，红色外套"]
    text, info = pc.still(ShotIntent(SHOT, 4, ()), node, attrs, pc.SHARED+"白色外套", [])
    assert "蓝色外套" in text and "红色外套" not in text and "白色外套" not in text
    assert any("冲突" in s for s in info["decisions"])
    duo = dict(SHOT, characters=["晴","苏"])
    text,_ = pc.still(ShotIntent(duo,4,()), {}, attrs+["苏：红色外套"], "", [])
    assert text.count("红色外套")==2


def test_close_crop_preserves_actions_and_manual_text():
    shot = dict(SHOT, shotSize="close",direction=dict(startState="晴低头，整理长裤，双手自然垂下，鞋面浸透。"))
    text,_=pc.still(ShotIntent(shot,4,()), dict(sourceText="手绘风格"), [], "", [])
    assert "整理长裤" in text and "垂下" not in text and "鞋面" not in text
    text,_=pc.still(ShotIntent(shot,4,()), dict(sourceText="双手必须可见"), [], "", [])
    assert "双手必须可见" in text and "垂下" in text


def test_empty_shot_omits_automatic_cast_but_respects_upload(tmp_path):
    from types import SimpleNamespace
    from little_crew.agent.messages import Shot
    from little_crew.runtime.workflow_engines.image import _render_first_frame
    upload, face, scene = [str(i)*32+".png" for i in range(1,4)]
    for p in (upload,face,scene):
        Image.new("RGB",(64,64)).save(tmp_path/p)
    shot=Shot(frm="test",to="*",shot_id="s",scene_id="loc",description="空镜，夜晚码头。")
    node=dict(output="shot.image",params={},referenceImages=[upload],creationBrief=pc.SHARED+"晴穿红色外套")
    payload={"scene.image":dict(scene=dict(sceneId="loc"),image=scene),
             "character.anchor_set":[dict(sheet=dict(name="晴",promptFragment="红色外套"),image=face)]}
    sent=[]
    run=RoleRun(None,node,payload,tmp_path,None,lambda req: sent.append(req) or tmp_path/upload)
    _render_first_frame(run,SimpleNamespace(shots=[shot]),[])
    assert frame_layout.render_references(sent[0])==[upload,scene]
    assert "红色外套" not in sent[0]["prompt"] and "图片 2 是场景参考" in sent[0]["prompt"]
    assert any("略去" in s for s in run.generation_details[-1]["compilation"]["decisions"])


def test_capacity_before_creative_and_generation(tmp_path):
    def unexpected(*args):
        pytest.fail("model should not be called")
    node=dict(output="shot.image",params={},frameGuideLimit=1)
    run=RoleRun(None,node,{},tmp_path,None,unexpected)
    with pytest.raises(ValueError,match="最多接收"):
        run.image("开场", linked_images=[str(i)*32+".png" for i in (1,2)], compilation={"decisions":[]})


def test_auto_repair_requires_compatible_evidence():
    c=fa.contract(SHOT,dict(strictFraming=True))
    r=review("thigh")
    r["findings"][0]["region"]=[10,10,200,200]
    second=review("thigh")
    second["model"]=fa.SECOND
    assert fa.assess(r,c,second)["action"]=="inspect"
    r["findings"].append(dict(r["findings"][0],fault="too_wide"))
    assert fa.assess(r,c)["rating"]["score"] is None


def test_visible_evidence_preserved():
    item={}
    fa.annotate(item,dict(area="下沿",evidence="双膝被裁切",lowestVisible="knee"))
    assert item==dict(area="下沿",evidence="双膝被裁切",lowestVisible="knee")
