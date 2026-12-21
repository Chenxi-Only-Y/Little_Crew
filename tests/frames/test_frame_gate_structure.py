"""Structural fidelity of the gate is independent of the actor silhouette."""
from io import BytesIO
from itertools import groupby

from PIL import Image
import pytest

from little_crew.runtime import frame_acceptance as fa, frame_layout, frame_finish, node_workflow_vision
from little_crew.runtime.frame_direction import compile_frame
from little_crew.runtime.prompt_compiler import still
from little_crew.runtime.generation_intent import ShotIntent


def setup_gate(at="内侧", manual=""):
    s = dict(shotId="S1", shotSize="medium_full", characters=["晴"], cameraAngle="high_angle",
             direction=dict(startState=f"晴站在链锁栅门{at}。"))
    decision = compile_frame(s, dict(sourceText=manual))
    return dict(s,frameDecision=decision), fa.contract(s,decision,manual)


def image(c,w=768,h=512,scale=1000,side="right"):
    layout=dict(c["direction"]["layout"],side=side)
    return Image.open(BytesIO(frame_layout.draw(layout,w,h,scale_permille=scale))).convert("L")


@pytest.mark.parametrize("w,h", [(768,512),(512,768),(1536,1024),(927,611),(1024,512)])
def test_regular_pitch_continuous_occlusion_and_invariant_gate(w,h):
    _,c=setup_gate()
    pic=image(c,w,h)
    y=round(.16*pic.height)
    def posts(frame):
        return {i for i,p in enumerate(frame.tobytes()) if p in (42,20)}
    mask=posts(pic)
    assert mask==posts(image(c,w,h,880))==posts(image(c,w,h,1080))==posts(image(c,w,h,side="left"))
    columns=[x for x in range(pic.width) if pic.getpixel((x,y))==42]
    groups=[[x for i,x in chunk] for _,chunk in groupby(enumerate(columns),lambda e:e[1]-e[0])]
    centers=[(g[0]+g[-1])/2 for g in groups]
    assert len(centers)==13
    assert all(abs(b-a-.072*pic.width)<=1 for a,b in zip(centers,centers[1:]))
    for x in columns:
        assert all(pic.getpixel((x,j)) in (42,20) for j in range(pic.height))
    # At the crossing, only the foreground layer can own the same pixel.
    _,outside=setup_gate("外侧")
    back=image(outside,w,h)
    x=round(.428*pic.width)
    assert pic.getpixel((x,y))==42 and back.getpixel((x,y))==66


def test_prompt_and_manual_override():
    s,c=setup_gate()
    text=still(ShotIntent(s,5,()),{},[],"",[])[0]
    assert "人物处不扩缝" in text and "局部遮住" in text and "膝盖稍下" in text
    assert not any(word in text for word in ("脸部无遮挡","完整保留膝部","膝盖以上入镜"))
    assert "遮挡" in c["visibility"]
    for manual in ("门杆宽窄交替","门扇敞开"):
        _,custom=setup_gate(manual=manual)
        assert custom["direction"]["layout"]["mode"]=="text"
        assert "同一节距" not in custom["direction"]["composition"]
    assert setup_gate(manual="脸部无遮挡")[1]["direction"]["layout"]["mode"]=="text"


def audit(monkeypatch,tmp_path,g,findings=None):
    _,c=setup_gate()
    def inspect(_,paths,prompt,**kwargs):
        assert "bars=regular/gap/broken/both/unknown" in prompt
        return dict(verdict="revise" if findings else "pass",geometry=g,findings=findings or [])
    monkeypatch.setattr(node_workflow_vision,"inspect_images",inspect)
    r=node_workflow_vision.audit_images(None,[("待审镜头首帧",tmp_path)],fa.brief(c),what="test",contract=c)
    r["contract"]=c
    return r,fa.assess(r,c)


def test_occlusion_is_not_cropping(monkeypatch,tmp_path):
    g=dict(front="gate",lowestVisible="calf",knees="partial",obstruction="occlusion",bars="regular")
    r,a=audit(monkeypatch,tmp_path,g)
    assert a["strict"] and r["geometry"]["state"]=="match" and not fa.reframe_issue(r)
    for invalid in (dict(front="person"),dict(obstruction="crop"),dict(obstruction="both"),
                    dict(lowestVisible="thigh"),dict(knees="absent"),dict(bars="unknown")):
        assert not audit(monkeypatch,tmp_path,dict(g,**invalid))[1]["usable"]
    g.pop("bars")
    assert not audit(monkeypatch,tmp_path,g)[1]["usable"]


@pytest.mark.parametrize("bars",["broken","gap","both"])
def test_distorted_gate_cannot_pass_or_trigger_camera_change(monkeypatch,tmp_path,bars):
    g=dict(front="gate",lowestVisible="calf",knees="complete",bars=bars)
    assert not audit(monkeypatch,tmp_path,g)[1]["usable"]
    f=dict(image=1,category="scene",checkId="setting",fault="distorted",visibility="visible",impact="S2",
           severity="minor",subject="链锁栅门",problem="人物右侧门杆间距异常",suggestion="恢复门体")
    r,a=audit(monkeypatch,tmp_path,g,[f])
    assert a["rating"]["veto"] and not a["usable"] and a["rating"]["score"]>80
    scope=frame_finish.repair_scope(dict(value=dict(visualReview=r)),dict(report="visualReview", index=0))
    assert not scope["reframe"] and "杆距" in scope["corrections"][0]
    unrelated = dict(f, subject="远处船体", problem="远处船体透视偏差")
    assert not audit(monkeypatch,tmp_path,g,[unrelated])[1]["usable"]
    r,_ = audit(monkeypatch,tmp_path,dict(g,bars="regular"),[unrelated])
    assert r["geometry"]["state"] == "match"
    other = frame_finish.repair_scope(dict(value=dict(visualReview=r)),dict(report="visualReview",index=0))
    assert not other["corrections"]
