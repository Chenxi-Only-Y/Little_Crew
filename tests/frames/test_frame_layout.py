"""Offline composition, visual evidence, directed repairs and calibration."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json

import pytest
from PIL import Image, ImageOps

from little_crew.runtime import frame_layout as layout, frame_acceptance as fa, frame_calibration as cal
from little_crew.runtime import frame_finish as finish, node_workflow_vision as vision
from little_crew.runtime.frame_direction import compile_frame


def shot(size="close", angle="eye_level", side="right"):
    return dict(shotId="S1", shotSize=size, cameraAngle=angle, characters=["苏晴"],
                direction=dict(startState="苏晴站在链锁栅门内侧。",
                               eyeline=dict(character="苏晴", target="船灯", side=side, visibility="out")))


def plan(*args):
    return compile_frame(shot(*args), {})["layout"]


def test_routes_and_overrides():
    assert plan("full")["mode"] == "text"
    assert plan("medium_close", "over_shoulder")["kind"] == "shoulder"
    assert plan("medium_close", "pov")["mode"] == "text"
    assert plan()["headRange"] == [650, 850]
    gate = plan("medium_full")
    assert gate["layers"] == ["门体","苏晴"] and gate["locked"]
    s = shot("medium_full")
    s["direction"]["startState"] = "苏晴站在链锁栅门外侧。"
    assert not compile_frame(s,{})["layout"]["foreground"]
    assert compile_frame(s,{},previs=True)["layout"]["mode"] == "previs"
    assert compile_frame(s,{"sourceText":"人物居中构图"})["layout"]["mode"] == "text"
    assert not compile_frame(s,{"freeCreation":True})
    assert not compile_frame(s,{"adoptReference":True})
    s["characters"].append("林")
    assert "多人" in compile_frame(s,{})["layout"]["reason"]


@pytest.mark.parametrize("size,angle",[("close","eye_level"), ("medium_full","eye_level"), ("medium_close","over_shoulder")])
def test_real_guide_bytes(size, angle):
    a,b = [Image.open(BytesIO(layout.draw(plan(size,angle,side),768,512))) for side in ("right","left")]
    assert a.size == (768,512)
    assert a.tobytes() == ImageOps.mirror(b).tobytes() != b.tobytes()
    if size == "close":
        head = [y for y in range(512) if a.getpixel((330,y))[0] == 66]
        assert .74 < len(head)/512 < .76
    if size == "medium_full":
        assert a.getpixel((310,165))[0] == 42
        assert a.getpixel((310,80))[0] == 66


def test_parallel_reference_order_and_safe_fallback(tmp_path):
    a,b = "1"*32+".png","2"*32+".png"
    original = dict(width=480,height=320,prompt="开场", referenceImages=[a], linkedReferenceImages=[b])
    for limit in (0,1,2):
        req = deepcopy(original)
        assert layout.attach(req, plan(), tmp_path, limit)["mode"] == "text"
        assert req == original and not list(tmp_path.iterdir())
    def render(_):
        req = deepcopy(original)
        meta = layout.attach(req, plan(), tmp_path, 3)
        assert "图片 3" in req["prompt"] and layout.render_references(req)[:2] == [a,b]
        return meta
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(render,range(8)))
    f, = tmp_path.glob("*.png")
    assert all(r["sha256"] == sha256(f.read_bytes()).hexdigest() for r in results)
    assert layout.attach(dict(original,width=4096,height=512),plan(),tmp_path,4)["mode"] == "text"
    f.write_bytes(b"bad")
    with pytest.raises(ValueError,match="不符"):
        render(1)


@pytest.mark.parametrize("box,state",[
    ([1,50,700,700],"match"), ([0,10,1000,860],"match"), ([5,0,50,649],"conflict"),
    ([20,50,70,901],"conflict"), ([True,0,100,700],"unknown"), ([1,2,3,1001],"unknown"),
    ([70,700,200,100],"unknown"), ("unknown","unknown"), (None,"unknown")])
def test_measurement_never_fabricates_repair(monkeypatch, tmp_path, box, state):
    c = fa.contract(shot(), compile_frame(shot(),{}))
    def inspect(_,paths,prompt,**kw):
        assert "headBox" in prompt
        return dict(verdict="pass",findings=[],geometry={"headBox":box})
    monkeypatch.setattr(vision,"inspect_images",inspect)
    report = vision.audit_images(None,[("待审镜头首帧",tmp_path)],fa.brief(c),what="test",contract=c)
    assert report["geometry"]["state"] == state
    decision = fa.assess(report,c)
    assert decision["action"] == ("pass" if state=="match" else "inspect")
    assert not decision["needsSecond"] and not report["findings"]
    if state!="match":
        assert report["verdict"] == "unverified"


def test_gate_evidence_and_shoulder():
    gate = plan("medium_full")
    assert layout.measure(gate, {"front":"gate","lowestVisible":"knee"},[])["state"]=="match"
    assert layout.measure(gate, {"front":"person","lowestVisible":"thigh"},[])["state"]=="conflict"
    rows = [issue("setting","reversed"),issue("camera","too_tight")]
    assert layout.measure(gate, {"front":"person","lowestVisible":"thigh"},rows)["state"]=="deviation"
    shoulder = plan("medium_close","over_shoulder")
    assert layout.measure(shoulder,{"shoulder":"left"},[])["state"]=="match"
    assert layout.measure(shoulder,{"shoulder":"absent"},[])["state"]=="conflict"


def issue(check, fault="wrong_shape", **extra):
    return dict(dict(checkId=check, sample="待审镜头首帧", visibility="visible", impact="S1",
                     subject="苏晴", severity="major", fault=fault, problem=check+"偏差"), **extra)


def test_scope_from_selected_immutable_finding(tmp_path):
    source = {"value":{"visualReview":{"contract":fa.contract(shot(),compile_frame(shot(),{})),
                                      "findings":[issue("camera","too_wide"),
        issue("gaze","reversed",suggestion="改为近景"),issue("camera","too_tight",severity="uncertain")]}}}
    def select(index):
        return finish.repair_scope(source,dict(report="visualReview",index=index))
    assert select(0)["reframe"] and not select(1)["reframe"] and not select(2)["reframe"]
    file = tmp_path/("a"*32+".png")
    Image.new("RGB",(64,64)).save(file)
    anchor = finish.bind_anchor({"value":{"image":file.name}},tmp_path,"v1")
    req = {"prompt":"已确认"}
    finish.attach_anchor(req,dict(anchor,**select([0,1]),limit=1),tmp_path)
    assert "收紧取景" in req["prompt"] and "眼睛朝向" in req["prompt"] and "保持原机位" not in req["prompt"]
    image = Image.open(file).convert("RGB")
    box = [100,100,900,900]
    digest = finish._outside_digest(image,box)
    image.putpixel((32,32),(12,34,56))
    assert finish._outside_digest(image,box) == digest
    image.putpixel((0,0),(99,99,99))
    assert finish._outside_digest(image,box) != digest


def sample(i, rows=()):
    c = fa.contract(dict(shotSize="medium"),{})
    return dict(image=f"{i:064x}", group=f"E{i}", contract=c, review=dict(
        verdict="revise" if rows else "pass", findings=list(rows)))


def test_calibration_is_offline_and_grouped():
    minor = lambda key: issue(key,severity="minor",impact="S2")
    rows = [issue("camera","too_wide"),minor("identity"),minor("wardrobe"),minor("style")]
    data = [sample(1),sample(2,rows),sample(3),sample(4,rows),sample(5,[issue("setting","missing")])]
    profile = cal.calibrate(data)["profiles"]["normal"]
    assert profile["candidate"] is None and profile["current"]["falseAccept"] is None
    assert profile["sensitivity"]["70"] == 4
    labels = [dict(image=s["image"],contractHash=s["contract"]["hash"],reviewer="test",
                   keep=i%2==0,split="fit" if i<2 else "holdout") for i,s in enumerate(data[:4])]
    assert cal.calibrate(data,labels)["profiles"]["normal"]["candidate"] == 86
    assert data[0]["contract"]["scoring"]["threshold"] == 80
    with pytest.raises(ValueError):
        cal.calibrate(data, labels+[labels[0]])
    with pytest.raises(ValueError):
        cal.calibrate(data, [dict(labels[0],contractHash="wrong")])
    data[2]["group"]=data[0]["group"]
    with pytest.raises(ValueError):
        cal.calibrate(data,labels)


def test_duplicate_punctuation_and_legacy_version():
    camera = issue("camera","too_wide")
    other = issue("style",severity="minor",impact="S2",problem=camera["problem"]+"。")
    s = sample(1,[camera,other])
    c = s["contract"]
    rating = fa.assess(s["review"],c)["rating"]
    assert rating["duplicates"]==1 and rating["score"]==92
    c.pop("hash")
    c["scoring"]["version"]="frame-score/v1"
    c["hash"]=sha256(json.dumps(c,ensure_ascii=False,sort_keys=True).encode()).hexdigest()
    assert fa.assess(s["review"],c)["rating"]["score"]==91
