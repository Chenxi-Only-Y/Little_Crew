"""Regression coverage for stills assembled from a storyboard or a local shot brief."""
from types import SimpleNamespace

from PIL import Image

from little_crew.agent.messages import Shot
from little_crew.runtime.director_visual_repair import prompt
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow import execute_node_workflow
from little_crew.runtime.node_workflow_roles import RoleRun
from little_crew.runtime.workflow_engines.image import _render_first_frame


def test_review_numbers_exclude_candidate_in_generation_and_include_it_in_inspection():
    from little_crew.runtime.generation_intent import first_frame_review_prompt
    text = first_frame_review_prompt("俯拍", "青绿夹克", ["人物", "场景", "罗盘"])
    assert "制作参考图 1 对应抽检图 2（人物）" in text
    assert "制作参考图 3 对应抽检图 4（罗盘）" in text


def test_opening_overrides_scene_excerpt_and_later_beats(tmp_path):
    scene = "a" * 32 + ".png"
    first = "b" * 32 + ".png"
    for name in (scene, first):
        Image.new("RGB", (32, 32), "green").save(tmp_path / name)
    shot = Shot(frm="test", to="*", shot_id="SH-E01-001-001", scene_id="SC-E01-001",
                description="她合上盖子，抬起头。", direction={"startState": "盖子敞开，低头。"},
                camera_angle="high_angle", lens_mm=85, style_preset="live_action")
    node = {"output": "shot.image", "params": {"prompt": "手绘二维动画"}, "projectStyle": "手绘二维动画",
            "referenceImages": [first]}
    concept = {"sceneId": shot.scene_id, "space": "她合上盖子。", "materials": "旧木材"}
    payload = {"scene.image": {"scene": concept, "primaryImage": "/v1/workflow-media/" + scene},
               "scene.library": {"scenes": [concept]}}
    calls = []
    def render(req):
        calls.append(req)
        return tmp_path / first

    run = RoleRun(None, node, payload, tmp_path, None, render)
    _render_first_frame(run, SimpleNamespace(shots=[shot]), [])
    text = calls[0]["prompt"]
    assert "盖子敞开" in text and "合上盖子" not in text
    assert "图片 2 是场景参考" in text and "旧木材" in text
    assert "忽略场景图中的示例人物" in text
    assert "85mm" in text and "俯拍" in text
    assert "手绘二维动画" in text and "photorealistic" not in text


def test_local_insert_no_synthetic_camera_or_review_feedback(tmp_path, monkeypatch):
    image = tmp_path / "result.png"
    Image.new("RGB", (32, 32), "orange").save(image)
    target = "shot.image:manual-test"
    plan = {"manual": True, "additions": [{"artifact": "shot.image", "id": "test", "shotNumber": 1,
                                         "position": {"x": 0, "y": 0}}]}
    rows = [{"sample": "待审镜头首帧", "problem": "旧图缺少袖口", "suggestion": "还原袖口"}]
    repair = prompt("手绘", {"index": "all"}, rows)
    brief = "俯拍插入镜头。焦距 85mm。手握罗盘。"
    edit = {"sourceText": brief, "prompt": repair, "vision": True, "visionModel": "vlm-judge-cloud"}
    calls, reviews = [], []

    class Vision:
        configured = True
        def __init__(self, model):
            pass

        def chat_image(self, text, *args, **kwargs):
            reviews.append(text)
            return '{"verdict":"pass","findings":[]}'

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    _, workflow = engine_workflow({"plan": plan, "confirmedHash": build_engine_plan(plan)["hash"],
                                   "edits": {target: edit}, "target": target, "confirmModelUse": True})
    def render(req):
        calls.append(req["prompt"])
        return image

    row = execute_node_workflow(workflow, media_root=tmp_path, allow_vision=True, render_image=render)["nodes"][target]
    assert row["status"] == "ready", row
    assert calls[0].count(brief) == 1 and "旧图缺少袖口" in calls[0]
    assert "遮挡不能判作缺失" in reviews[0]
    assert "旧图缺少袖口" not in reviews[0] and "手绘" in reviews[0]
    for text in (reviews[0], calls[0]):
        assert "俯拍" in text and "平视" not in text and "50mm" not in text
