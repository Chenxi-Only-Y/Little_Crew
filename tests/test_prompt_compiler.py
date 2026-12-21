"""No network. Exercise compilation through preview, rendering and independent inspection."""
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace

import pytest
from PIL import Image

from little_crew.agent.messages import Shot
from little_crew.runtime import generation_preview, prompt_compiler as pc
from little_crew.runtime.engine_workflow_service import multipart_edit_params
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.generation_quality import _sample
from little_crew.runtime.node_workflow_roles import RoleRun
from little_crew.runtime.workflow_engines import image

BRIEF = pc.SHARED + "黑短发、红衣。林夏，黑短发，红衣，傍晚的旧码头，夕阳余光，双手自然下垂。"


def example():
    node = {"output": "shot.image", "role": "cinematographer", "engine": "image", "id": "frame",
            "sceneBinding": {"location": "旧码头", "version": 2, "time": "夜晚"},
            "params": {"prompt": "手绘", "imageService": "registry-image:gpt-image-2.6"},
            "firstInstant": True, "creationBrief": BRIEF}
    shot = Shot(frm="test", to="*", shot_id="s1", scene_id="loc", shot_size="medium_close",
                characters=("林夏",), camera_angle="high_angle", lens_mm=65,
                description="林夏站在门内。随后开门。", direction={"startState": "林夏站在门内。",
                                                              "endState": "门打开了。"})
    return node, shot


@pytest.mark.parametrize("time,removed", [("夜晚", True), ("清晨", True), ("白天", True), ("黄昏", False), ("", False)])
def test_summary_time_resolution_preserves_location_and_edits(time, removed):
    node = {"sceneBinding": {"time": time}}
    text, notes = pc.resolve_brief(node, BRIEF)
    assert bool(notes) == removed == ("夕阳" not in text)
    assert "旧码头" in text and "双手自然下垂" in text and text.count("红衣") == 1
    assert pc.resolve_brief(node, text) == (text, [])
    authored = "傍晚的旧码头，夕阳余光"
    assert pc.resolve_brief(node, authored) == (authored, [])


def test_profiles_and_prop_ownership():
    node, original = example()
    shot = original.as_dict()
    shot["direction"]["startHoldings"] = [dict(character="林夏", propId="key", prop="钥匙", hand="right")]
    intent = ShotIntent(shot, 5, ("人物", "道具"))
    for selection, profile in [("http-image:comfyui", "ComfyUI"), ("other", "通用图片"),
                               ("registry-image:gpt-image-2.5", "GPT Image")]:
        node["params"]["imageService"] = selection
        before = deepcopy((shot, node))
        text, info = pc.still(intent, node, ["旧木门", "旧木门"], "", [])
        assert info["profile"] == profile and text.count("旧木门") == 1
        assert "图片 2：道具" in text and "右手持「钥匙」" in text
        assert "65mm" in text and "门打开了" not in text and "裁切" in text
        assert (shot, node) == before
        assert (text, info) == pc.still(intent, node, ["旧木门"], "", [])
        assert info["sha256"] == sha256(text.encode()).hexdigest()
        assert "65mm" not in pc.still(intent, node, ["白模机位"], "", [], previs=True)[0]


def test_only_optional_creative_extra_can_be_dropped():
    node, shot = example()
    base = "开场，随后要开门"
    run = RoleRun(None, node, {}, None, None, None)
    node["params"]["promptModel"] = "fixture"
    for extra, drop in [("随后开门", True), ("改为全景", True), ("灰色木纹", False)]:
        run.creative_variants = [extra]
        text, meta = pc.finish_creative(base, run.creative_prompt(base), {"decisions": []}, shot.as_dict())
        assert bool(meta["decisions"]) == drop == (text == base)
        assert text.startswith(base) and meta["sha256"] == sha256(text.encode()).hexdigest()
        assert meta["creativeApplied"] == (not drop)
        detail = {"model": "fixture", "stage": "文生图", "compilation": pc.stamp(
            dict(meta, version=pc.VERSION, profile="通用图片"), text)}
        row = {"type": "shot.image", "value": {"generationDetails": [detail], "creativeVariants": [extra]}}
        assert _sample(row, node["params"])["strategy"] == ("original" if drop else "smart")


@pytest.mark.parametrize("mode", ["standard", "compact"])
def test_preview_render_and_blind_review(monkeypatch, tmp_path, mode):
    node, shot = example()
    node["framePromptMode"] = mode
    node["params"]["prompt"] += "\n【本镜抽检返工】纠正上轮错误【返工要求结束】\n"
    workflow = {"target": "frame", "nodes": [node], "edges": [{"from": "list", "to": "frame", "label": "shot.list"}]}
    plan = {"nodes": [{"id": "list", "title": "镜头表"}], "edges": workflow["edges"]}
    monkeypatch.setattr(generation_preview, "engine_workflow", lambda *a, **kw: (plan, workflow))
    monkeypatch.setattr(generation_preview, "registered_image_backend", lambda *a: None)
    preview = generation_preview.generation_preview({"shot": shot.as_dict()})
    calls = []
    def render(req):
        calls.append(req)
        dest = tmp_path / ("e"*32 + ".png")
        Image.new("RGB", (64, 64)).save(dest)
        return dest

    def check(run, samples, prompt, **kwargs):
        assert "纠正上轮错误" not in prompt and "夕阳" not in prompt
        assert "林夏站在门内" in prompt
        return {"verdict": "pass", "findings": []}

    monkeypatch.setattr(image, "_visual_check", check)
    run = RoleRun(None, node, {}, tmp_path, None, render, vision=True)
    result = image._render_first_frame(run, SimpleNamespace(shots=[shot]), [])
    detail = run.generation_details[-1]
    assert preview["prompt"] == calls[0]["prompt"] == detail["prompt"]
    assert "纠正上轮错误" in detail["prompt"] and "夕阳" not in detail["prompt"]
    assert preview["acceptance"] == result["visualReview"]["contract"]
    assert preview["compilation"] == detail["compilation"]
    assert result["visualReview"]["promptHash"] == detail["compilation"]["sha256"]
    sample = _sample(dict(type="shot.image", value=dict(result, generationDetails=[detail])), {})
    assert sample["promptHash"] == result["visualReview"]["promptHash"]


def test_prompt_mode_does_not_leak_into_review(monkeypatch, tmp_path):
    node, shot = example()
    audits, sent = [], []
    def render(req):
        sent.append(req["prompt"])
        path = tmp_path / ("c"*32 + ".png")
        Image.new("RGB", (32, 32)).save(path)
        return path

    def inspect(run, samples, prompt, **kwargs):
        audits.append((prompt, kwargs["contract"]))
        return {"verdict": "pass", "findings": []}

    monkeypatch.setattr(image, "_visual_check", inspect)
    for mode in ("standard", "compact"):
        run = RoleRun(None, dict(deepcopy(node), framePromptMode=mode), {}, tmp_path, None, render, vision=True)
        image._render_first_frame(run, SimpleNamespace(shots=[shot]), [])
    assert sent[0] != sent[1] and audits[0] == audits[1]


@pytest.mark.parametrize("model", ["http-image:comfyui", "registry-image:gpt-image-2.6", "other"])
def test_compact_preserves_intent_and_previs(model):
    node, source = example()
    node.update(framePromptMode="compact", sourceText="保留竖向留白。")
    node["params"]["imageService"] = model
    shot = source.as_dict()
    shot["direction"]["startHoldings"] = [dict(character="林夏", propId="key", prop="钥匙", hand="right")]
    shot["frameDecision"] = dict(viewpoint="pov", light=dict(source="台灯", state="off", offscreen=True),
        eyeline=dict(character="林夏", target="画外右前方的台灯", side="right", visibility="out"))
    intent = ShotIntent(shot, 5, ("人物", "道具"))
    text, info = pc.still(intent, node, [], "", [])
    assert all(x in text for x in ("保留竖向留白。", "手绘", "右手持「钥匙」", "画外台灯尚未点亮",
                                   "观察者不入镜", "看向画外右前方的台灯", "图片 2：道具", "65mm"))
    assert "门打开了" not in text and info["sha256"] == sha256(text.encode()).hexdigest()
    assert "65mm" not in pc.still(intent, node, ["白模机位"], "", [], previs=True)[0]


@pytest.mark.parametrize("cast,opening", [
    ([], "空镜，清晨的街角有一把红伞。"),
    (["陈远"], "陈远在书店整理明信片。"),
    (["林夏", "陈远"], "林夏在左，陈远在右，两人隔桌相对。"),
    (["林夏"], "林夏在站台等车，背对摄影机。"),
])
def test_compact_unrelated_openings(cast, opening):
    from little_crew.runtime.frame_direction import compile_frame
    shot = dict(shotSize="medium", characters=cast, cameraAngle="eye_level",
                direction=dict(startState=opening, endState="远处传来铃声。"))
    node = dict(framePromptMode="compact", firstInstant=True, projectStyle="水彩")
    shot["frameDecision"] = compile_frame(shot, node)
    text, _ = pc.still(ShotIntent(shot, 4, ()), node, [], "", [])
    assert opening in text and "水彩" in text
    assert all(term not in text for term in ("铃声", "栅门", "窗框", "树干", "膝下", "门杆"))


def test_negative_at_transport_only():
    text, size = multipart_edit_params({"prompt": "室内", "negativePrompt": "水印"}, [])
    assert text == "室内\n避免：水印" and size == "1536x1024"


def test_video_timings_and_audio_policy():
    node, shot = example()
    intent = ShotIntent(shot.as_dict(), 5, ("角色",), first_frame=False)
    base = intent.video("林夏", duration=6, audio=False)
    text, info = pc.video(intent, "林夏", "doubao-seedance-2.0", duration=6, audio=False)
    assert text.endswith(base) and "至 6 秒" in text and info["profile"] == "Seedance"
    assert pc.video(intent, "林夏", "other", duration=6, audio=False)[0] == base
