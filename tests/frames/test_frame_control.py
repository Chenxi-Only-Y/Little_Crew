"""Single-shot policy toggles and offline review tools."""
from hashlib import sha256

from PIL import Image
import pytest

from little_crew.runtime import frame_layout, frame_finish, frame_acceptance
from little_crew.runtime.frame_blind_review import sheet
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.generation_preview import generation_preview
from little_crew.runtime.frame_direction import compile_frame


def shot():
    return dict(shotId="shot-01", characters=["苏晴"], shotSize="medium_full", sceneId="S01",
                durationSec=5, description="苏晴停在门后。",direction={"startState":"苏晴站在链锁栅门内侧。"})


def preview(edit):
    req={"episodeId":"E01","script":"[场1] 码头·夜\n@苏晴 等船。","products":["shot.image"]}
    plan=build_engine_plan(req)
    target=next(n["id"] for n in plan["nodes"] if n["artifact"]=="shot.image")
    return generation_preview({"plan":req,"confirmedHash":plan["hash"],"target":target,
                               "edits":{target:edit},"shot":shot()})


def test_preview_explicit_size():
    params = preview(dict(width=1024, height=576))["parameters"]
    assert (params["width"], params["height"]) == (1024, 576)


def evidence():
    return dict(verdict="revise",geometry=dict(lowestVisible="thigh",front="gate"),
                findings=[dict(subject="苏晴",sample="待审镜头首帧",problem="景别偏紧",fault="too_tight",
                               severity="major",visibility="visible",checkId="camera",impact="S1")])


def test_manual_controls_preserve_score_and_only_change_gate():
    normal=preview({})
    strict=preview(dict(strictFraming=True,frameGuideMode="text"))
    assert strict["frameDecision"]["guideDisabled"]
    assert strict["frameDecision"]["layout"]==normal["frameDecision"]["layout"]
    assert normal["acceptance"]["hash"]!=strict["acceptance"]["hash"]
    a,b=[frame_acceptance.assess(evidence(),d["acceptance"]) for d in [normal,strict]]
    assert a["rating"]["score"] == b["rating"]["score"] == 88  # v3 camera weight 15 × 80%
    assert a["usable"] and b["action"]=="inspect" and not b["usable"]


@pytest.mark.parametrize("edit",[{"frameGuideMode":"other"},{"strictFraming":"yes"},{"strictFraming":1}])
def test_bad_controls(edit):
    with pytest.raises(ValueError,match="景别验收"):
        preview(edit)


def test_compact_is_default_and_does_not_change_the_rubric():
    standard = preview({"framePromptMode": "standard"})
    compact = preview({"framePromptMode": "compact"})
    assert preview({}) == compact
    for key in ("frameDecision", "acceptance"):
        assert standard[key] == compact[key]
    assert compact["compilation"]["version"] != standard["compilation"]["version"]
    assert compact["compilation"]["sha256"] != standard["compilation"]["sha256"]
    assert len(compact["prompt"]) < len(standard["prompt"])
    assert "链锁栅门内侧" in compact["prompt"] and "等距" in compact["prompt"]
    strict = preview({"framePromptMode": "compact", "frameGuideMode": "text", "strictFraming": True})
    assert strict["frameDecision"]["strictFraming"] and strict["frameDecision"]["guideDisabled"]
    with pytest.raises(ValueError, match="首帧提示词模式"):
        preview({"framePromptMode": "other"})


def test_adjustment_uses_only_selected_issue_and_matching_layout(tmp_path):
    decision=compile_frame(shot(),{})
    report=dict(evidence(),contract=frame_acceptance.contract(shot(),decision))
    report["findings"].append(dict(report["findings"][0],checkId="wardrobe",fault="wrong_color"))
    source=dict(value=dict(visualReview=report))
    scope=frame_finish.repair_scope(source,dict(report="visualReview",index=0))
    assert "adjustment" not in frame_finish.repair_scope(source,dict(report="visualReview",index=1))
    def attach(layout,change):
        return frame_layout.attach(dict(prompt="",width=768,height=512),layout,tmp_path,4,change)
    layout=decision["layout"]
    before=attach(layout,None)
    after=attach(layout,scope["adjustment"])
    assert after["scalePermille"]==880 and before["sha256"]!=after["sha256"]
    assert "scalePermille" not in attach(dict(layout,subject="许航"),scope["adjustment"])
    report["geometry"]["front"]="person"
    assert "adjustment" not in frame_finish.repair_scope(source,dict(report="visualReview",index=0))


def test_blind_sheet_omits_model_and_scores(tmp_path):
    file=tmp_path/"test.png"
    Image.new("RGB",(24,20),"red").save(file)
    image=sha256(file.read_bytes()).hexdigest()
    contract=frame_acceptance.contract(shot(),{},"<script>demo</script>")
    sample=dict(group="E2",image=image,contract=contract,review=dict(evidence(),model="secret-judge"))
    sample["review"]["findings"][0]["problem"]="模型私有判据标记"
    page=sheet([sample],{image:file})
    assert "secret-judge" not in page and "模型私有判据标记" not in page and "<script>demo" not in page
    assert "&lt;script&gt;demo" in page and image in page and contract["hash"] in page and "data:image/jpeg;base64," in page
    file.write_bytes(b"changed")
    with pytest.raises(ValueError,match="指纹"):
        sheet([sample],{image:file})
