"""No paid calls. Exercise actor handoffs and the actual canvas preview and render paths."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from little_crew.agent import directing
from little_crew.agent.messages import Shot
from little_crew.agent.roles.producer_plan import normalize_plan
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.shot_direction import motion_segment, normalize_direction
from little_crew.ir.motion import Beat, MotionShot, Segment, VideoTask
from little_crew.runtime import generation_preview as preview, model_gateway, prompt_compiler
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.workflow_engines import video

ROOT = Path(__file__).resolve().parents[1]


def _shot(name="A", seconds=4.5, scene="S01", event="contact"):
    return Shot(frm="storyboard_artist", to="*", shot_id=name, scene_id=scene, duration_sec=seconds,
                shot_size="full", camera_movement="static", characters=("沈青", "贺川"),
                description="红柱旁，青左红右", direction={
                    "actionIntent": event, "startState": "青左红右", "endState": "各自站稳",
                    "beats": [{"startSec": 0, "endSec": seconds, "action": "两人同时收袖"}]})


def _compile(row, first=False):
    return prompt_compiler.video(ShotIntent(row, row["durationSec"], ("起始帧",) if first else (), first_frame=first),
                                 row["description"], "doubao-seedance-2.0", duration=5, audio=False)


def _keys(meta):
    return {s["id"] for s in meta["directing"]["skills"]}


def test_task_preserves_shot_ids_and_local_times():
    rows = [_shot(k, t).as_dict() for k, t in zip("ABC", (1.5, 1., 2.5), strict=True)]
    original = deepcopy(rows)
    segments = tuple(motion_segment(row, row["durationSec"]) for row in rows)
    task = VideoTask(segments, 5, allow_multi=True).as_dict()
    assert [s["shot"]["shotId"] for s in task["segments"]] == list("ABC")
    assert [s["shot"]["beats"][0]["startSec"] for s in task["segments"]] == [0, 0, 0]
    assert [s["taskBeats"][0]["startSec"] for s in task["segments"]] == [0, 1.5, 2.5]
    assert task["segments"][-1]["endSec"] == 5 and task["tailHoldSec"] == 0
    assert rows == original
    with pytest.raises(ValueError, match="明确允许"):
        VideoTask(segments, 5)
    with pytest.raises(ValueError, match="场次"):
        VideoTask((segments[0], motion_segment(_shot("C", scene="S02").as_dict(), 1)), 5, True)
    with pytest.raises(ValueError, match="重复"):
        VideoTask((segments[0], segments[0]), 5, True)
    with pytest.raises(ValueError, match="不足"):
        VideoTask(segments, 4, True)


@pytest.mark.parametrize("bad", [True, 0, -1, float("nan"), float("inf"), "1"])
def test_invalid_timing(bad):
    with pytest.raises(ValueError):
        Beat(0, bad, "掠过")
    with pytest.raises(ValueError):
        MotionShot("A", "S01", bad, ())
    with pytest.raises(ValueError):
        Segment(MotionShot("A", "S01", 1, ()), bad)


def test_invalid_beat_relationships_and_legacy_normalization():
    with pytest.raises(ValueError, match="重叠"):
        MotionShot("A", "S01", 2, (Beat(0, 1, "走"), Beat(.8, 2, "停")))
    with pytest.raises(ValueError, match="说话人"):
        MotionShot("A", "S01", 2, (Beat(0, 1, speaker="甲", line="等一下"),))
    raw = {"actionIntent": "delete", "beats": [dict(startSec=0, endSec=8, action="越界")]}
    assert normalize_direction(raw, 4, []) == {}


def test_normalized_task_hash_timing_and_audio():
    row = _shot().as_dict()
    row["direction"]["beats"] = [dict(startSec=3, endSec=4.5, sound="雨声", speaker="沈青", line="等等")]
    segment = motion_segment(row, 3)
    data = VideoTask((segment,), 4).as_dict()
    assert data["tailHoldSec"] == 1 and data["segments"][0]["shot"]["durationSec"] == 4.5
    assert data["segments"][0]["taskBeats"] == [dict(startSec=2, endSec=3, sound="雨声", speaker="沈青", line="等等")]
    assert data == VideoTask((motion_segment(dict(reversed(list(row.items()))), 3.),), 4.).as_dict()
    row["direction"]["beats"][0]["line"] = "等我"
    assert data["sha256"] != VideoTask((motion_segment(row, 3),), 4).as_dict()["sha256"]


def test_registry_uses_real_owners_and_all_source_studies():
    docs = ROOT / "docs/skill-preview"
    assert {p.parent.name for p in docs.rglob("SKILL.md")} == set(directing.SKILLS)
    roles = json.loads((ROOT / "contracts/workflow_contracts.json").read_text("utf8"))
    assert {s.owner for s in directing.SKILLS.values()} <= roles.keys()
    with pytest.raises(ValueError):
        directing.guide("producer", "review-visible-action")


def test_producer_handoff_is_scoped_to_scene_batch():
    plan = normalize_plan(dict(scenes=[dict(sceneId=k, shotBudget=2, staging=s)
                                       for k, s in [("S01", "action"), ("S02", "performance"), ("S03", "unknown")]]))
    assert "staging" not in plan["scenes"][-1]
    artist = StoryboardArtistLlm(client=SimpleNamespace(), plan=plan)
    def prompt(key):
        return artist._build_prompt(SimpleNamespace(episode_id="E", scenes=[dict(scene_id=key, text="等候")]))
    assert "相碰与错开" in prompt("S01")
    assert "相碰与错开" not in prompt("S02") and "听者特写" in prompt("S02")
    assert "相碰与错开" not in prompt("S03")


@pytest.mark.parametrize("event,phrase", [("contact", "顺势卸力"), ("evade", "错开时保留空隙"), ("stop", "主动收住")])
def test_event_specific_direction_and_manual_priority(event, phrase):
    row = _shot(event=event).as_dict()
    text, meta = _compile(row)
    assert phrase in text and "震屏" not in text and "choreograph-action" not in text
    assert {"shoot-action", "choreograph-action", "block-ensemble"} <= _keys(meta)
    edited, raw = video.prepare_shot(dict(output="shot.video", sourceText="保留我的节奏"), row, None)
    edit, meta = prompt_compiler.video(ShotIntent(edited, 4.5, ()), raw, "h3", duration=4.5, audio=False)
    assert "保留我的节奏" in edit and phrase not in edit and meta["decisions"]
    free, meta = video.video_text(ShotIntent(row, 4.5, ()), "原句", "h3", duration=4.5, audio=False, structured=False)
    assert meta is None and phrase not in free


def test_locked_reaction_and_single_camera():
    row = _shot().as_dict()
    row.update(special="handheld", characters=["沈青"], shotSize="close")
    row["direction"].update(importance="emotion", eyeline=dict(character="沈青", target="贺川", visibility="out"))
    before = deepcopy(row)
    text, meta = _compile(row)
    assert "手持震动" not in text and "锁定机位" in text and "相碰处短停" not in text
    assert {"direct-performance", "assess-shot"} <= _keys(meta)
    assert "shoot-action" not in _keys(meta) and "block-ensemble" not in _keys(meta)
    assert row == before and len(meta["decisions"]) == 2


def test_unmarked_dialogue_no_action_or_invented_effect():
    row = _shot().as_dict()
    row["direction"] = {"importance": "emotion", "beats": [dict(startSec=0, endSec=1, speaker="沈青", line="不必了")]}
    text, meta = _compile(row)
    assert "direct-performance" in _keys(meta)
    assert not _keys(meta).intersection({"choreograph-action", "shoot-action"})
    assert "相碰" not in text and "不必了" in text


@pytest.mark.parametrize("formation,count,fragment", [
    ("duel", 2, "交锋空间"), ("depth", 2, "前后层"), ("triangle", 3, "三角"),
    ("line", 4, "横向并列"), ("surround", 5, "观察缺口"),
])
def test_opening_formation_reaches_still_and_text_video_only(formation, count, fragment):
    from little_crew.runtime.frame_direction import compile_frame
    row = _shot().as_dict()
    row.update(characters=list("甲乙丙丁戊")[:count], description="雨廊众人",
               direction={"formation": formation, "startState": "众人在廊下"})
    text, meta = _compile(row)
    task = meta["task"]
    assert task["segments"][0]["shot"]["formation"] == formation
    assert text.count(fragment) == 1
    assert fragment not in _compile(row, first=True)[0]
    assert fragment not in _compile(dict(row, manualMotion=True))[0]
    for mode in ("standard", "compact"):
        node = dict(framePromptMode=mode)
        opening = dict(row, frameDecision=compile_frame(row, node))
        prompt, _ = prompt_compiler.still(ShotIntent(opening, 4.5, ()), node, [], "", [])
        assert prompt.count(fragment) == 1
    for node, previs in [({"sourceText": "使用我的站位"}, False), ({}, True)]:
        assert fragment not in str(compile_frame(row, node, previs=previs))
    del row["direction"]["formation"]
    legacy = _compile(row)[1]["task"]
    assert "formation" not in legacy["segments"][0]["shot"] and legacy["sha256"] != task["sha256"]


@pytest.mark.parametrize("formation,cast", [
    ("triangle", ["甲", "乙"]), ("duel", ["甲", "乙", "丙"]), ("line", ["甲", "乙", "甲"]),
    ("surround", ["甲", "乙", "丙"]), ("depth", ["甲", " "]), (["duel"], ["甲", "乙"]),
])
def test_formation_cannot_add_extras(formation, cast):
    assert normalize_direction({"formation": formation}, 4, cast) == {}
    with pytest.raises(ValueError, match="站位"):
        MotionShot("A", "S01", 4, (), tuple(cast), formation=formation)


def test_cast_and_viewpoint_take_priority_over_formation():
    from little_crew.runtime.frame_direction import compile_frame
    row = _shot().as_dict()
    row["direction"] = dict(formation="duel")
    for shot in (dict(row, shotSize="close"), dict(row, cameraAngle="pov"),
                 dict(row, special="over_shoulder"),
                 dict(row, direction=dict(formation="duel", continuesPrevious=True)),
                 dict(row, direction=dict(formation="duel", eyeline=dict(
                     visibility="out", character="沈青", target="门外", side="left")))):
        assert "交锋空间" not in _compile(shot)[0]
        assert "交锋空间" not in str(compile_frame(shot, {}))
    assert "direction.formation" not in str(directing.storyboard_notes([dict(characters=["甲"])], {}))
    assert "direction.formation" in str(directing.storyboard_notes([row], {}))


@pytest.mark.parametrize("intent,action,fragment", [
    ("bind", "两把伞柄持续相抵", "保持受力"), ("chase", "两人绕过红柱", "沿途参照"),
])
def test_single_action_hint_precedes_formation(intent, action, fragment):
    row = _shot(event=intent).as_dict()
    row["direction"].update(formation="depth", beats=[dict(startSec=1, endSec=2, action=action)])
    base, meta = _compile(row)
    assert fragment in base and "前后层" not in base and "震屏" not in base
    if intent == "bind":
        extra = base + "\n" + prompt_compiler.CREATIVE_PREFIX + "双方瞬间弹开"
        assert prompt_compiler.finish_video(base, extra, meta)[0] == base
    row["direction"]["beats"] = []
    assert fragment not in _compile(row)[0]


@pytest.mark.parametrize("staged", [False, True])
def test_preview_and_dispatched_request_share_task(monkeypatch, tmp_path, staged):
    model = SimpleNamespace(model_id="doubao-seedance-2.0", display_name="fixture",
                            capability=SimpleNamespace(native_audio=False, max_duration_s=10))
    def backend(*args, **kwargs):
        return model, SimpleNamespace(), ()
    monkeypatch.setattr(model_gateway, "video_adapter", lambda *args: model_gateway.video_profile_adapter(model.model_id))
    monkeypatch.setattr(preview, "registered_video_backend", backend)
    monkeypatch.setattr(video, "registered_video_backend", backend)
    node = dict(id="out", episodeId="E01", output="shot.video", engine="video",
                params=dict(videoModel="registry-video:fixture", shotNumber=1))
    graph = dict(target="out", nodes=[node], edges=[dict(to="out", label="shot.list", **{"from":"shots"})])
    plan = dict(nodes=[dict(id="shots", title="分镜表")], edges=graph["edges"])
    monkeypatch.setattr(preview, "engine_workflow", lambda *a, **kw: (plan, graph))
    shot = _shot()
    if staged:
        shot.direction["stage"] = {"duel": ["沈青", "贺川"], "distance": "reach"}
        shot.direction["beats"][0].update(phase="commit", keyAction=True, tempo="pause")
    data = preview.generation_preview(dict(shot=shot.as_dict()))
    sent = []
    def render(*args, **kwargs):
        sent.append(kwargs["prompt"])
        return "fixture.mp4"
    monkeypatch.setattr("little_crew.runtime.model_gateway.render_video", render)
    run = SimpleNamespace(node=node, params=node["params"], payload={"shot.list":SimpleNamespace(shots=[shot])},
                          directory=lambda **kw: tmp_path, reference_images=list, validate_mentions=lambda *a: None,
                          generation_details=[], providers=[], creative_prompt=lambda p:p, vision=False, ffmpeg=None)
    video._camera(run)
    meta = data["compilation"]
    assert run.generation_details[0]["compilation"] == meta
    assert sent == [data["prompt"]] and sha256(sent[0].encode()).hexdigest() == meta["sha256"]
    assert meta["task"]["tailHoldSec"] == .5 and meta["task"]["segments"][0]["endSec"] == 4.5
    if staged:
        assert "沈青主动，贺川应对" in sent[0] and sent[0].count("短暂停顿") == 1
        assert meta["task"]["segments"][0]["taskBeats"][0]["tempo"] == "pause"


@pytest.mark.parametrize("extra,accepted", [
    ("镜头推进，人物停住", False), ("双袖相碰，受击后退", False),
    ("避免镜头推进，保留空隙", True), ("收袖后呼吸渐缓", True),
])
def test_automatic_addition_cannot_reverse_locked_direction(extra, accepted):
    base, meta = _compile(_shot(event="evade").as_dict())
    proposed = base + "\n" + prompt_compiler.CREATIVE_PREFIX + extra
    sent, actual = prompt_compiler.finish_video(base, proposed, meta)
    assert actual["creativeApplied"] is accepted
    assert sent == (proposed if accepted else base)
    assert actual["sha256"] == sha256(sent.encode()).hexdigest()
    assert "creativeApplied" not in meta


def test_real_role_prompts_and_fixed_single_shot_roundtrip():
    from little_crew.agent.roles.gaffer import GafferLlm
    from little_crew.agent.roles.producer_plan import DirectorLlm

    for role, key in [(DirectorLlm, "direct-episode"), (GafferLlm, "stage-light")]:
        instance = role(client=SimpleNamespace())
        _, instructions = instance._render({instance.consumes_key: "雨廊"})
        assert directing.guide(instance.agent_id, key) in instructions
    draft = SimpleNamespace(episode_id="E01", scenes=[dict(scene_id="S01", text="两人错开")])
    artist = StoryboardArtistLlm(client=SimpleNamespace(), fixed_counts={"S01": 1}, strict_schema=True)
    prompt = artist._build_prompt(draft)
    assert "每场至少 2 镜" not in prompt and "必须恰好 1 镜" in prompt
    row = _shot(event="evade").as_dict()
    shots, issues = artist._to_shots({"shots": [row]}, draft)
    assert not issues
    assert shots[0].direction["actionIntent"] == "evade"
    assert "错开时保留空隙" in _compile(shots[0].as_dict())[0]


def test_short_insert_has_no_silent_retime():
    model = SimpleNamespace(model_id="doubao-seedance-2.0", display_name="fixture",
                            capability=SimpleNamespace(native_audio=False, min_duration_s=4, max_duration_s=10))
    with pytest.raises(ValueError, match="保留原镜号"):
        video.cloud_detail(model, {}, _shot(seconds=2).as_dict(), "双袖", 2, (1280, 720), 24, (), False, False)


def _marked_shot():
    row = _shot(seconds=4).as_dict()
    row["direction"]["beats"] = [
        dict(startSec=0, endSec=1.25, action="沈青沉下重心"),
        dict(startSec=1.25, endSec=1.58, action="两袖在中央碰一下", keyAction=True),
        dict(startSec=1.58, endSec=4, action="两人分开，贺川稍后站稳"),
    ]
    return row


def test_key_action_distills_without_rewriting_or_adding_camera():
    row = _marked_shot()
    copy = deepcopy(row)
    text, meta = _compile(row)
    assert "相碰处短停" not in text and "keyAction" not in text
    assert text.count("主运镜：") == 1 and all(text.count(b["action"]) == 1 for b in row["direction"]["beats"])
    assert row == copy
    assert meta["task"]["segments"][0]["taskBeats"][1]["keyAction"]
    assert "keyAction" in str(directing.storyboard_notes([dict(staging="action")], {}))
    assert "keyAction" not in str(directing.storyboard_notes([dict(staging="performance")], {}))
    assert "surround" not in str(directing.storyboard_notes([row], {}))
    assert "surround" in str(directing.storyboard_notes([dict(characters=list("甲乙丙丁"))], {}))
    del row["direction"]["beats"][1]["keyAction"]
    plain, prior = _compile(row)
    assert len(text) < len(plain) and meta["task"]["sha256"] != prior["task"]["sha256"]
    assert video._review_plan(prior, 4, 24)[0] == video._DEFAULT_SAMPLES


def test_cropped_action_cut_reference_and_reaction_do_not_force_full_body():
    row = _shot().as_dict()
    close = _compile(dict(row, shotSize="close"))[0]
    assert "接触点短促承力" in close and "落稳" not in close
    assert "相碰处短停" not in _compile(dict(row, cutOnAction=True))[0]
    text, _ = prompt_compiler.video(ShotIntent(row, 4.5, (), has_video=True), "依照参考",
                                    "seedance", duration=5, audio=False)
    assert "相碰处短停" not in text and "视频 1" in text
    row["direction"]["importance"] = "emotion"
    assert "shoot-action" not in _keys(_compile(row)[1])


def test_key_action_bad_markers_do_not_bias_review():
    row = _marked_shot()
    beats = row["direction"]["beats"]
    beats[0]["keyAction"] = True
    for marker in (True, "true", 1):
        beats[0]["keyAction"] = beats[1]["keyAction"] = marker
        assert "keyAction" not in str(motion_segment(row, 4).beats())
    assert "keyAction" not in str(normalize_direction(
        {"beats": [dict(startSec=0, endSec=1, sound="脚步", keyAction=True)]}, 2, []))
    with pytest.raises(ValueError, match="可见动作"):
        Beat(0, 1, sound="脚步", key_action=True)
    with pytest.raises(ValueError, match="最多"):
        MotionShot("A", "", 2, (Beat(0, 1, "转身", key_action=True), Beat(1, 2, "停下", key_action=True)))


@pytest.mark.parametrize("start,end", [(0, .02), (.01, .1), (1.25, 1.58), (3.98, 4), (2, 3.99)])
def test_focus_preserves_five_distinct_samples_and_time_mapping(start, end):
    row = _marked_shot()
    row["direction"]["beats"] = [dict(startSec=start, endSec=end, action="交会", keyAction=True)]
    task = VideoTask((motion_segment(row, 2),), 3).as_dict()
    positions, note = video._review_plan({"task": task}, 2, 24)
    assert len(positions) == len(set(positions)) == 5
    assert positions[0] == 0 and .9 <= positions[-1] < 1 and "分离" in note
    assert all((b - a)*2 >= 1/24 - 1e-6 for a, b in zip(positions, positions[1:]))
    assert any(start/2 - 1/24 <= 2*t <= end/2 + 1/24 for t in positions)


def test_review_uses_marked_window_only_when_enabled(monkeypatch, tmp_path):
    row = _marked_shot()
    text, meta = _compile(row)
    calls = []
    def extract(root, ffmpeg, clip, directory, label, positions):
        stamps = [round(clip["seconds"]*t, 3) for t in positions]
        calls.append(stamps)
        return {str(t): "sample.png" for t in stamps}, []
    def check(run, samples, prompt, **kwargs):
        assert len(samples) == 5
        assert ("不能证实命中" in prompt) == (not run.node.get("freeCreation"))
        return {"verdict": "pass"}
    monkeypatch.setattr(video, "sample_video_frames", extract)
    monkeypatch.setattr(video, "_visual_check", check)
    run = SimpleNamespace(vision=False, directory=lambda **kw: tmp_path, ffmpeg=None, node={})
    clip = dict(seconds=4, fps=24)
    assert video._review_video(run, clip, text, compilation=meta) == clip and calls == []
    run.vision = True
    report = video._review_video(run, clip, text, compilation=meta)["visualReview"]
    assert len(calls) == 1 and len(report["samples"]) == 5
    assert calls[0] == pytest.approx([0., 1.3325, 1.4975, 1.73, 3.6], abs=.00051)
    run.node["freeCreation"] = True
    video._review_video(run, clip, text, compilation=meta)
    assert calls[-1] == [0., 1., 2., 3., 3.6]


def test_recipe_and_previs_have_one_effective_camera():
    row = _shot().as_dict()
    row.update(cameraMovement="", cameraRecipe="opening_establish")
    for move, expected in [(None, "pull_out"), ("dolly_in", "push_in")]:
        prepared, _ = video.prepare_shot(dict(output="shot.video"), row, move)
        text, meta = _compile(prepared)
        assert meta["task"]["segments"][0]["shot"]["cameraMovement"] == expected
        assert meta["motion"]["move"] == expected and text.count("主运镜：") == 1


def test_piano_and_rain_legacy_samples_are_not_rewritten():
    docs = ROOT / "docs/skill-preview"
    for path, key in [("study-04/piano.json", "shot"), ("rain-action.json", None)]:
        records = json.loads((docs / path).read_text("utf8"))["shots"]
        for n, item in enumerate(records):
            row = dict(item[key] if key else item, shotId=f"shot-{n}")
            original = deepcopy(row)
            for model in ("h3", "doubao-seedance-2.0-fast"):
                prompt, meta = video.video_text(ShotIntent(row, row["durationSec"], ("起始帧",), first_frame=True),
                    row["description"], model, duration=row["durationSec"], audio=True, structured=True)
                assert meta["task"]["tailHoldSec"] == 0
                assert all(b["action"] in prompt for b in row["direction"]["beats"] if b.get("action"))
                assert row == original
