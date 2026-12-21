"""P2: the storyboard, planned graph, director and submitted request agree offline."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from little_crew.agent import video_strategy as strategy
from little_crew.runtime import canvas_models, engine_canvas as canvas
from little_crew.runtime.director_canvas_view import canvas_view
from little_crew.runtime.workflow_engines.video import cloud_detail

ID = "registry-video:doubao-seedance-2.0"
MODEL = NS(model_id=ID.split(":")[1], display_name="offline",
           capability=NS(native_audio=True, min_duration_s=4, max_duration_s=10,
                         video_modes=(strategy.TEXT, strategy.FRAME, strategy.MOTION)))
MOTION = dict(startMs=2000, endMs=4500, beatMs=3100, mode="performance")


@pytest.fixture
def profile(monkeypatch):
    item = dict(id=ID, title="offline", configured=True, minDurationS=4, maxDurationS=10,
                videoModes=[strategy.TEXT, strategy.FRAME, strategy.MOTION])
    monkeypatch.setattr(canvas_models, "registered_video_choices", lambda: [item])
    return item


def scene():
    def shot(i, actors, action, **d):
        return dict(shotId=f"s{i}", sceneId="SC-E01-001", durationSec=5, shotSize="medium",
                    characters=actors, description=action, cameraMovement="static", action="stand",
                    direction=dict(beats=[dict(startSec=0, endSec=5, action=action)], **d))
    return [shot(1, [], "雨水滑过玻璃"), shot(2, ["甲"], "抬头"),
            shot(3, ["甲", "乙"], "甲牵着乙的手"), shot(4, ["甲", "乙"], "交锋", actionIntent="contact")]


def expand(shots=None, **changes):
    request = dict(script="[场1] 站台\n@甲 走近 @乙 。", shotMode="storyboard", videoModel=ID, videoInput="smart",
                   products=["shot.image", "shot.video"])
    request.update(changes)
    pending = canvas.build_engine_plan(request)
    assert pending["awaitingStoryboard"]
    listing = {"value": {"shots": shots or scene()}}
    before = deepcopy(listing)
    result = canvas.reconcile_storyboard(request, pending, listing)
    assert before == listing
    plan = result["plan"]
    assert canvas.build_engine_plan(result["request"]) == plan
    assert canvas.reconcile_storyboard(result["request"], plan, listing) is None
    clips = [n for n in plan["nodes"] if n["artifact"] == "shot.video"]
    return dict(plan=result["request"], confirmedHash=plan["hash"]), clips, plan


def test_actual_edges_and_director_plan(profile):
    body, clips, plan = expand()
    assert [n["videoStrategy"]["method"] for n in clips] == ["text", "text", "frame", "frame"]
    assert [n["params"]["shotNumber"] for n in plan["nodes"] if n["artifact"] == "shot.image"] == [3, 4]
    assert all(n["params"]["videoModel"] == ID for n in clips)
    assert clips[-1]["videoStrategy"]["acceptsMotion"]
    _, work = canvas.engine_workflow(body, validate_dispatch=False)
    assert [e["to"] for e in work["edges"] if e["label"] == "shot.image"] == [n["id"] for n in clips[2:]]
    view = canvas_view(dict(request=body["plan"]), plan, dict(nodes={}, runs=[]), {"view": "plan"})
    assert view["plan"][-1]["plannedVideoStrategy"] == clips[-1]["videoStrategy"]
    assert view["plan"][-1]["plannedVideoModel"] == ID


@pytest.mark.parametrize("modes,expected", [
    (["video.t2v"], ["text"] * 4), (["video.i2v"], ["frame"] * 4),
    (["video.i2v","video.t2v"], ["text", "text", "frame", "frame"])])
def test_only_declared_modes(profile, modes, expected):
    profile["videoModes"] = modes
    _, clips, _ = expand()
    assert [n["videoStrategy"]["method"] for n in clips] == expected
    assert not clips[-1]["videoStrategy"]["acceptsMotion"]


def test_no_unselected_frames_or_silent_model_change(profile):
    _, clips, plan = expand(products=["shot.video"])
    assert not any(n["artifact"] == "shot.image" for n in plan["nodes"])
    assert all(n["videoStrategy"]["method"] == "text" for n in clips)
    profile["videoModes"] = ["video.i2v"]
    with pytest.raises(ValueError, match="需要首帧"):
        expand(products=["shot.video"])
    with pytest.raises(ValueError, match="指定"):
        expand(videoModel="registry-video:other")
    with pytest.raises(ValueError, match="两镜一条"):
        expand(pairShots=True)


def test_explicit_motion_takes_priority_without_uploading_anything(profile):
    body, clips, plan = expand()
    target = clips[-1]["id"]
    edit = dict(referenceVideo="b" * 32 + ".mp4", motionReference=MOTION, adoptReference=False)
    _, work = canvas.engine_workflow(dict(body, target=target, edits={target: edit}), validate_dispatch=False)
    assert not any(e["to"] == target and e["label"] == "shot.image" for e in work["edges"])
    assert any(e["to"] == target and e["label"] == "shot.image" for e in plan["edges"])
    video = next(n for n in work["nodes"] if n["id"] == target)
    assert video["params"]["motionReference"] == MOTION
    detail = cloud_detail(MODEL, video["params"], scene()[-1], "对练", 5, (1280,720), 24, (), True, False)
    assert detail["compilation"]["modelPlan"]["source"] == "动作参考"
    assert "b" * 32 not in detail["prompt"]
    with pytest.raises(ValueError, match="确认"):
        canvas.engine_workflow(dict(body, target=target, edits={target:edit}))


def test_model_drift_invalidates_confirmation_and_keeps_manual_mode(profile):
    body, _, _ = expand()
    profile["videoModes"] = ["video.t2v"]
    with pytest.raises(ValueError, match="计划已变化"):
        canvas.engine_workflow(body, validate_dispatch=False)
    _, clips, plan = expand(videoInput="auto")
    assert all("videoStrategy" not in n for n in clips)
    assert len([n for n in plan["nodes"] if n["artifact"] == "shot.image"]) == 4


def test_overlong_shot_reports_a_safe_cut_before_dispatch(profile, monkeypatch):
    row = scene()[0]
    row["durationSec"] = 12
    row["direction"]["beats"] = [dict(startSec=0, endSec=5, action="走过站台"),
                                  dict(startSec=5, endSec=12, action="停下等车")]
    body, clips, plan = expand([row])
    assert len(clips) == 1 and clips[0]["videoStrategy"]["splitSec"] == 5
    monkeypatch.setattr(canvas, "registered_video_backend", lambda *a, **k: (MODEL, None, None))
    with pytest.raises(ValueError, match="第 5 秒分镜"):
        canvas.engine_workflow(dict(body, confirmModelUse=True))
    with pytest.raises(ValueError, match="第 5 秒分镜"):
        cloud_detail(MODEL, {}, row, "站台", 12, (1280,720), 24, (), False, False)
    for beat in row["direction"]["beats"]:
        beat.update(speaker="甲", line="我到了")
    row["characters"] = ["甲"]
    assert not strategy.requirements(row)["cuts"]


@pytest.mark.parametrize("value", [None, {"need": "bad"}, {"need":"fight","pressure":"","cuts":[True],"insert":False}])
def test_invalid_routing_fields_cannot_enter_a_plan(profile, value):
    body, _, _ = expand()
    body["plan"]["shotLayout"][0]["videoNeeds"] = value
    with pytest.raises(ValueError, match="取材依据"):
        canvas.build_engine_plan(body["plan"])


def test_legacy_layout_must_be_reconciled_not_guessed(profile):
    body, _, _ = expand(videoInput="auto")
    upgraded = {**body["plan"], "videoInput":"smart"}
    assert canvas.build_engine_plan(upgraded)["awaitingStoryboard"]


@pytest.mark.parametrize("index,motion,source", [(0,False,"文字"), (2,False,"首帧"), (3,True,"动作参考")])
def test_smart_preview_matches_provider_call(profile, monkeypatch, tmp_path, index, motion, source):
    from unittest.mock import Mock
    from little_crew.runtime import generation_preview, model_gateway, video_88api
    from little_crew.runtime.engine_node_cache import _restore
    from little_crew.runtime.workflow_engines import video

    listing = _restore("shot.list", dict(episodeId="E01", shots=scene(), totalSeconds=20))
    rows = [item.as_dict() for item in listing.shots]
    body, clips, _ = expand(rows)
    key = clips[index]["id"]
    body.update(target=key, shot=rows[index], previousShot=rows[index - 1] if index else None)
    if motion:
        body["edits"] = {key: dict(referenceVideo="b"*32+".mp4", motionReference=MOTION, adoptReference=False)}
    def backend(selection, *, has_images, has_video):
        assert selection == ID and has_video == motion and has_images == (source == "首帧")
        return MODEL, object(), profile["videoModes"]
    monkeypatch.setattr(video, "registered_video_backend", backend)
    monkeypatch.setattr(generation_preview, "registered_video_backend", backend)
    monkeypatch.setattr(model_gateway, "video_adapter", lambda *_: video_88api)
    monkeypatch.setattr(video_88api, "upload_spec", lambda *_: None)
    monkeypatch.setattr(video, "media_path", lambda root, name: root / name)
    submit = Mock(return_value="/v1/workflow-media/offline.mp4")
    monkeypatch.setattr(model_gateway, "render_video", submit)
    preview = generation_preview.generation_preview(body)
    assert preview["compilation"]["modelPlan"]["source"] == source
    _, flow = canvas.engine_workflow(body, validate_dispatch=False)
    node = next(n for n in flow["nodes"] if n["id"] == key)
    payload = {"shot.list": listing}
    if any(edge["to"] == key and edge["label"] == "shot.image" for edge in flow["edges"]):
        payload["shot.image"] = tmp_path / "start.png"
    run = NS(node=node, params=node["params"], directory=lambda **kw: tmp_path, payload=payload,
             reference_images=lambda: [], validate_mentions=lambda *_: None, vision=False,
             creative_prompt=lambda text: text, generation_details=[], providers=[], ffmpeg="ffmpeg")
    video._camera(run)
    submit.assert_called_once()
    assert submit.call_args.kwargs["prompt"] == preview["prompt"]
    assert submit.call_args.kwargs["request_seconds"] == 5
