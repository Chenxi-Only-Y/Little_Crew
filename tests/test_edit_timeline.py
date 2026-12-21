import base64
import json
import shutil
import subprocess
from time import monotonic, sleep

import pytest
from PIL import Image

from little_crew.api.server import ApiServer
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.node_workflow_media import ffmpeg_run, media_path
from little_crew.runtime.video import find_ffmpeg


@pytest.mark.requires_ffmpeg
def test_timeline_import_and_export_through_compose_node(film_extension, tmp_path, monkeypatch):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg needed for editing and export")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    original = tmp_path / "source.mp4"
    ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "color=red:s=160x90:r=24:d=7.5", "-f", "lavfi", "-i",
                        "sine=frequency=440:sample_rate=48000:d=7.5", "-c:v", "libx264", "-c:a", "aac", str(original)])
    music = tmp_path / "music.mp3"
    ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "sine=frequency=660:sample_rate=48000:d=1", str(music)])

    def upload(kind, path, route):
        status, data = api.route("POST", route, {kind: base64.b64encode(path.read_bytes()).decode(), "timeline": True})
        assert status == 201, data
        return "/v1/workflow-media/" + data[kind], data["seconds"]

    video, duration = upload("video", original, "/v1/workflow-videos")
    sound, _ = upload("audio", music, "/v1/workflow-audio")
    assert duration == pytest.approx(7.5, abs=.05)
    edit = {"ratio": "9:16", "clips": [
        {"id": "second", "source": video, "label": "片尾", "start": 6.5, "end": 7.5, "volume": 1, "fade": False, "shotNumber": 2},
        {"id": "first", "source": video, "label": "片头", "start": 0, "end": 1.5, "volume": 0, "fade": True, "shotNumber": 1},
    ], "audio": [{"id": "music", "source": sound, "label": "配乐", "start": 0, "end": 1, "at": 1, "volume": .25, "track": "music"}],
        "captions": [{"id": "caption", "start": .25, "end": .75, "text": "Little Crew"}]}
    request = {"manual": True, "additions": [{"artifact": "episode.master", "id": "edit", "position": {"x": 0, "y": 0}}]}
    target = "episode.master:manual-edit"
    status, response = api.route("POST", "/v1/engine-workflow", {"plan": request, "confirmedHash": build_engine_plan(request)["hash"],
                                "target": target, "reuseInputs": True, "edits": {target: {"timelineEdit": edit}}})
    assert status == 202, response
    job = api.runs.get(response["runId"])
    deadline = monotonic() + 15
    while job.state in ("pending", "running"):
        assert monotonic() < deadline
        sleep(.02)
    node = job.result["nodes"][target]
    assert node["status"] == "ready", node
    result = node["value"]
    assert result["seconds"] == 2.5 and result["audioTracks"] == ["source", "music"]
    assert [(row["shotNumber"], row["start"], row["end"]) for row in result["timeline"]] == [(2, 0, 1), (1, 1, 2.5)]
    video = media_path(tmp_path / "_workflow_media", result["video"])
    if ffprobe := shutil.which("ffprobe"):
        stream, = json.loads(subprocess.check_output([ffprobe, "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=start_time,nb_frames", "-of", "json", str(video)]))["streams"]
        assert float(stream["start_time"]) == 0 and int(stream["nb_frames"]) == 60
    frame = tmp_path / "frame.png"
    ffmpeg_run(ffmpeg, ["-ss", "0.5", "-i", str(video), "-frames:v", "1", str(frame)])
    with Image.open(frame).convert("RGB") as image:
        assert image.size == (720, 1280)
        # White pixels near the bottom of the letterbox only come from the subtitle.
        assert image.crop((150, 1050, 570, 1200)).convert("L").getextrema()[1] > 200

    status, response = api.route("POST", "/v1/engine-workflow", {
        "plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": target,
        "reuseInputs": True, "directorRequireReview": True, "edits": {target: {"timelineEdit": edit}},
    })
    assert status == 202, response
    delivery = api.runs.get(response["runId"])
    deadline = monotonic() + 5
    while delivery.state in ("pending", "running"):
        assert monotonic() < deadline
        sleep(.02)
    assert delivery.state == "failed"
    assert "合成前检查" in delivery.result["nodes"][target]["error"]
