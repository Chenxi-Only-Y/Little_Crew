"""Offline tests for clip boundaries, editorial sync and the five-frame review budget."""
import base64
import shutil
import subprocess

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import motion_reference
from little_crew.runtime.engine_canvas import engine_workflow, build_engine_plan
from little_crew.runtime.node_workflow_media import ffmpeg_run
from little_crew.runtime.video import find_ffmpeg
from little_crew.runtime.workflow_engines.video import _sync_samples


SELECTION = dict(startMs=7000, endMs=9500, beatMs=8000, mode="performance")


@pytest.mark.parametrize("patch", [
    {"startMs": True}, {"endMs": 7001}, {"beatMs": 9500}, {"beatMs": 6999}, {"mode": "all"},
    {"mode": {}}, {"endMs": 22001}, {"startMs": -1}, {"path": "clip.mp4"}, {"endMs": float("nan")},
])
def test_invalid_clip(patch):
    with pytest.raises(ValueError):
        motion_reference.validate({**SELECTION, **patch})


@pytest.mark.parametrize("patch", [
    {"videoInput": "text"}, {"adoptReference": True}, {"videoModel": "kenburns"}, {"videoModel": "h3"},
])
def test_cannot_fall_back_to_import(patch):
    plan = {"manual": True, "additions": [
        {"artifact": "shot.video", "id": "clip", "position": {"x": 0, "y": 0}, "shotNumber": 1}]}
    target = "shot.video:manual-clip"
    edit = {"videoModel": "registry-video:doubao-seedance-2.0", "referenceVideo": "b" * 32 + ".mp4",
            "motionReference": SELECTION, **patch}
    with pytest.raises(ValueError, match="动作参考"):
        engine_workflow({"plan": plan, "confirmedHash": build_engine_plan(plan)["hash"],
                         "target": target, "edits": {target: edit}}, validate_dispatch=False)


@pytest.mark.parametrize("mode,word", [("action", "重心"), ("timing", "只借快慢"), ("performance", "发力")])
def test_beat_maps_from_source_to_local_time_and_then_shot(mode, word):
    value = dict(SELECTION, mode=mode)
    plan = motion_reference.describe(value, 5, [])
    assert word in plan["prompt"] and "片段 1 秒落点对应本镜 2 秒" in plan["prompt"]
    assert plan["targetSec"] == 2
    beat = dict(keyAction=True, action="挡住", startSec=1, endSec=2)
    assert motion_reference.describe(value, 5, [beat])["targetSec"] == 1.5
    assert motion_reference.describe(value, 5, [beat, beat])["targetSec"] == 2
    value.pop("beatMs")
    assert "targetSec" not in motion_reference.describe(value, 5, [beat])


@pytest.mark.parametrize("target", [0, .01, .4, 2.5, 4.98])
def test_review_selected_sync(target):
    times = _sync_samples(target, 5, 24)
    assert len(set(times)) == 5 and times[0] == 0 and times[-1] < 1
    assert min(abs(time * 5 - target) for time in times) <= 1 / 24


@pytest.mark.requires_ffmpeg
def test_upload_only_publishes_the_requested_silent_interval(tmp_path, monkeypatch):
    ffmpeg = find_ffmpeg()
    probe = shutil.which("ffprobe")
    if not ffmpeg or not probe:
        pytest.skip("FFmpeg and ffprobe required")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "out"))
    source = tmp_path / "source.mp4"
    ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "color=c=red:s=96x64:r=24:d=7",
                        "-f", "lavfi", "-i", "color=c=blue:s=96x64:r=24:d=3",
                        "-f", "lavfi", "-i", "sine=d=10", "-filter_complex", "[0:v][1:v]concat=n=2[v]",
                        "-map", "[v]", "-map", "2:a", "-c:v", "libx264", "-c:a", "aac", str(source)])
    data = {"video": base64.b64encode(source.read_bytes()).decode(), "motionReference": SELECTION}
    api = ApiServer()
    status, saved = api.route("POST", "/v1/workflow-videos", data)
    assert status == 201, saved
    media = tmp_path / "out" / "_workflow_media"
    path = media / saved["video"]
    probe_result = subprocess.check_output([probe, "-v", "error", "-show_entries", "stream=codec_type,nb_frames",
                                            "-of", "csv=p=0", str(path)])
    assert probe_result.strip() == b"video,60"
    pixels = subprocess.check_output([ffmpeg, "-loglevel", "error", "-i", str(path), "-vf", "scale=1:1",
                                      "-f", "rawvideo", "-pix_fmt", "rgb24", "-"])
    assert all(b > 200 for b in pixels[2::3])
    data["motionReference"] = dict(SELECTION, endMs=10046)
    status, second = api.route("POST", "/v1/workflow-videos", data)
    assert status == 201, second
    data["motionReference"]["beatMs"] = 10042
    assert api.route("POST", "/v1/workflow-videos", data)[0] == 400
    data["motionReference"] = dict(SELECTION, endMs=12000)
    assert api.route("POST", "/v1/workflow-videos", data)[0] == 400
    assert set(media.iterdir()) == {path, media / second["video"]}
