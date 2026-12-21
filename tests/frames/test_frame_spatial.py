"""Set, prop and visual-evidence regression cases. No remote providers."""
import pytest
from PIL import Image

from little_crew.runtime import frame_acceptance, frame_release, prompt_compiler
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.frame_direction import compile_frame
from little_crew.runtime.frame_set import set_anchors
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.node_workflow import execute_node_workflow


BRIEF = "许青，低马尾；唯一地点松木修琴室，左墙高窗，右墙挂一把小提琴，中央木工作台上只有一只节拍器。"


def test_fixed_set_reaches_renderer_and_is_reused(tmp_path):
    picture = tmp_path / "scene.png"
    Image.new("RGB", (160, 90), "steelblue").save(picture)
    calls = []

    def render(request):
        calls.append(request["prompt"])
        return picture

    for episode, time in (("E01", "白天"), ("E02", "傍晚")):
        req = dict(script=f"[场1] 松木修琴室·{time}\n@许青 走到长椅旁。", episodeId=episode,
                   sharedBrief=BRIEF, sceneContinuity=True, products=["scene.image"])
        plan = build_engine_plan(req)
        _, wf = engine_workflow(dict(plan=req, confirmedHash=plan["hash"]))
        result = execute_node_workflow(wf, series_dir=tmp_path / "series", media_root=tmp_path / "media",
                                       cache_dir=tmp_path / "cache", render_image=render)["nodes"]
        scene = result["scene.image:scene-1"]
        assert scene["status"] == "ready", scene
        if episode == "E02":
            assert scene["value"]["seriesContinuity"]["mode"] == "reused"
    assert len(calls) == 1
    assert "左墙高窗、右墙挂一把小提琴、中央木工作台" in calls[0]
    assert not any(x in calls[0] for x in ("许青", "节拍器", "走到长椅", "低马尾"))


def test_no_cross_room_or_unbound_set_copy():
    brief = "大厅，左墙挂一幅画，阁楼，右墙圆窗，随后她推开门。右墙挂一盏灯。"
    places = [dict(location=x) for x in ("大厅", "阁楼")]
    assert set_anchors(brief, "大厅", places) == ["左墙挂一幅画"]
    assert set_anchors(brief, "阁楼", places) == ["右墙圆窗"]
    assert not set_anchors(brief, "厨房", places)


def shot_with_prop(state, cast=None):
    ref = dict(propId="met", prop="胡桃木三角节拍器")
    return dict(shotId="s", shotSize="medium", cameraAngle="eye_level", characters=cast or ["许青"],
                direction=dict(startState=state, propRefs=[ref]))


@pytest.mark.parametrize("mode", ["compact", "standard"])
def test_facing_in_generation_and_review(mode):
    shot = shot_with_prop("许青站在桌前；节拍器正面朝她，摆杆静止。")
    decision = compile_frame(shot, {})
    shot["frameDecision"] = decision
    prompt, _ = prompt_compiler.still(ShotIntent(shot, 2, ()), dict(framePromptMode=mode), [], "", [])
    c = frame_acceptance.contract(shot, decision, mode="production", visible_only=True)
    review = frame_acceptance.review_brief(c, shot, [])
    for text in (prompt, review):
        assert "正面朝向许青" in text and "允许只见侧背" in text


def test_facing_sources_and_user_override():
    shot = shot_with_prop("许青面朝节拍器。")
    shot["direction"]["endState"] = "节拍器正面朝向许青"
    assert "propFacing" not in compile_frame(shot, {})
    shot["direction"]["startFacts"] = [dict(shot["direction"]["propRefs"][0], position="桌上，正面朝向许青")]
    assert compile_frame(shot, {})["propFacing"][0]["target"] == "许青"
    assert "propFacing" not in compile_frame(shot, dict(sourceText="改为正面朝镜头"))
    assert not compile_frame(shot, dict(freeCreation=True))
    assert "propFacing" not in compile_frame(shot_with_prop("节拍器正面朝她", ["江", "苏"]), {})
    assert "propFacing" not in compile_frame(shot_with_prop("随后节拍器正面朝她"), {})


def spatial_rule():
    shot = shot_with_prop("许青的左手正抬起伸向琴颈。")
    eye = dict(character="许青", side="left", target="摆杆")
    return frame_acceptance.contract(shot, dict(eyeline=eye), BRIEF, mode="production", visible_only=True)


def wall_finding():
    return dict(checkId="setting", category="scene", fault="reversed", sample="待审镜头首帧",
                severity="major", impact="S1", subject="修琴室", visibility="visible",
                problem="高窗出现在画面左侧，与指定左墙高窗的室内方位相反。",
                evidence="图1高窗在画面左侧；图3高窗在画面右侧。")


def test_wall_conflict_is_advisory_without_rewriting_original_score():
    c = spatial_rule()
    row = wall_finding()
    report = dict(verdict="revise", findings=[row], model="judge", reviewDiagnostics=dict(stage="evidence", code="ok"),
                  inputs={"images": [dict(label="待审镜头首帧", sha256="a"*64)]})
    action = frame_acceptance.assess(report, c)
    assert action["action"] == "keep" and action["relationNotes"]["0"]
    assert not action["strict"] and not action["rating"]["passed"]
    assert not frame_release.relation_note(row, dict(c, releasePolicy="visible-defects/v3"))
    assert not frame_release.relation_note(row, dict(c, scoring={"mode": "strict"}))
    for invalid in (dict(impact="S0"), dict(severity="critical"), dict(fault="missing"),
                    dict(evidence="高窗在画面右侧"), dict(evidence="图3高窗在画面左侧"),
                    dict(evidence="高窗不在画面左侧"), dict(evidence="小提琴在画面左侧"),
                    dict(category="prop"), dict(visibility="uncertain")):
        assert not frame_release.defer_repair(dict(row, **invalid), c)
    prop = dict(row, category="prop", subject="节拍器", problem="节拍器正面朝镜头，未朝向许青。",
                evidence="摆杆正面可见，许青在节拍器后面。")
    assert frame_acceptance.assess(dict(report, findings=[row, prop]), c)["blockers"] == [prop["problem"]]


def test_relations_require_matching_evidence():
    c = spatial_rule()
    base = dict(wall_finding(), subject="许青", category="action", checkId="opening")
    hand = dict(base, problem="左右手颠倒", evidence="手连接画面左侧手臂，另一手连接画面右侧手臂。")
    gaze = dict(base, checkId="gaze", fault="off", problem="未看向画内左侧的摆杆", evidence="瞳孔偏向画面左侧")
    reach = dict(base, fault="off", problem="左手与琴颈未接触", evidence="左手指尖与琴颈之间有间隙")
    for row in (hand, gaze, reach):
        assert frame_release.relation_note(row, c)
    for row in (dict(hand, evidence=hand["evidence"] + "根据拇指方向辨认"),
                dict(gaze, evidence="瞳孔朝向画面右侧"), dict(gaze, evidence="瞳孔直视镜头"),
                dict(gaze, evidence="瞳孔偏左下，目标在左侧偏上"),
                dict(reach, evidence="右手指尖与琴颈之间有间隙")):
        assert not frame_release.relation_note(row, c)
    assert not frame_release.defer_repair(reach, dict(c, opening="左手伸向琴颈，指尖压住琴颈"))


@pytest.mark.parametrize("mode", ["compact", "standard"])
def test_insert_follows_prop_without_copying_next_beat(mode):
    shot = shot_with_prop("许青站在桌前，节拍器正面朝她。")
    shot.update(shotSize="close", description="特写：桌上节拍器的侧面。随后许青拿走它。")
    shot["frameDecision"] = compile_frame(shot, {})
    prompt, _ = prompt_compiler.still(ShotIntent(shot, 2, ()), dict(framePromptMode=mode), [], "", [])
    assert "以「胡桃木三角节拍器」为主体" in prompt
    assert "面部占满画面" not in prompt and "拿走" not in prompt
    assert "closeSubject" not in compile_frame(shot, dict(sourceText="面部特写"))
    assert "closeSubject" not in compile_frame(shot, {}, previs=True)
    shot["description"] = "特写：许青的脸，节拍器在后方。"
    assert "closeSubject" not in compile_frame(shot, {})


def test_ambiguous_short_name_and_facing_conflict():
    shot = shot_with_prop("节拍器正面朝她。")
    refs = shot["direction"]["propRefs"]
    refs.append(dict(propId="other", prop="白色节拍器"))
    assert "propFacing" not in compile_frame(shot, {})
    refs.pop()
    shot["direction"]["startFacts"] = [dict(refs[0], position="正面朝向镜头")]
    assert "propFacing" not in compile_frame(shot, {})


def test_insert_identified_by_bound_start_fact_only():
    shot = shot_with_prop("许青右手食指抵在摆杆左侧。")
    shot.update(shotSize="close", description="浅景深近景：胡桃木三角节拍器占据画面中央。")
    ref = shot["direction"]["propRefs"][0]
    shot["direction"]["endFacts"] = [dict(ref, position="工作台中央")]
    assert "closeSubject" not in compile_frame(shot, {})
    shot["direction"]["startFacts"] = [dict(ref, position="工作台中央")]
    assert compile_frame(shot, {})["closeSubject"] == ref["prop"]
