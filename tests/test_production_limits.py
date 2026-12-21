"""Regression coverage for full manuscripts, media references and editor delivery."""
import base64
import json
import shutil
import subprocess

import pytest

from little_crew.agent.episode_showrunner import split_episode_scripts
from little_crew.runtime.director_session import DirectorSessions
from little_crew.runtime.edit_timeline import export_size, render_timeline, validate_timeline
from little_crew.runtime.engine_canvas import build_engine_plan, reconcile_preproduction
from little_crew.runtime.node_workflow_media import ffmpeg_run, save_reference_video
from little_crew.runtime.workflow_text_artifacts import script_for_edit


def test_complete_script_survives_split_edit_and_replan():
    source = "[场1] 车站\n" + "列车未到。" * 11996 + "末班车进站。"
    episodes = split_episode_scripts(f"[第1集]\n{source}\n[第2集]\n[场1] 清晨\n站台空了。")
    assert episodes[0]["script"] == source
    script = script_for_edit(source, "E01")
    request = dict(episodeId="E01", script="创作一集", shotMode="storyboard",
                   productionSeconds=300, products=["script.final", "shot.list"])
    updated = reconcile_preproduction(request, build_engine_plan(request), final_script=script)
    assert updated["request"]["productionScenes"][0]["text"] == source.split("\n")[1]
    raw = build_engine_plan({**request, "script": source})
    assert raw["scriptDecision"]["mode"] == "direct"
    with pytest.raises(ValueError, match="60000"):
        build_engine_plan({**request, "script": source + "未完" * 10})


def test_attachment_count_includes_nodes_and_preserves_order():
    nodes = [{"id": "test", "title": "剧本", "artifact": "script.final"}]
    items = [{"kind": "text", "name": "本集", "text": "全文" * 29000},
             {"kind": "node", "nodeId": "test", "name": "引用"}]
    items += [dict(kind="image", name=str(i), url=f"{i:032x}.png") for i in range(30)]
    attached = DirectorSessions._attachments(items, {"nodes": nodes})
    assert len(attached) == 32 and attached[-1]["url"].endswith(items[-1]["url"])
    assert attached[0]["text"] == items[0]["text"]
    with pytest.raises(ValueError, match="32"):
        DirectorSessions._attachments(items + [items[-1]], {"nodes": nodes})
    with pytest.raises(ValueError, match="30 万"):
        DirectorSessions._attachments(items[:1] * 6, {"nodes": []})


def test_fixed_shot_and_timeline_capacity():
    request = dict(script="[场1] 车站\n末班车进站。", shotCount=200, products=["shot.list"])
    assert build_engine_plan(request)["shotCount"] == 200
    with pytest.raises(ValueError):
        build_engine_plan({**request, "shotCount": 201})
    clips = [dict(id=f"shot-{n}", source="/v1/workflow-media/" + "a"*32 + ".mp4",
                  start=0, end=1, volume=1, label="视频", fade=False) for n in range(200)]
    timeline = dict(ratio="16:9", clips=clips, audio=[], captions=[])
    validate_timeline(timeline)
    assert export_size(timeline) == (1280, 720)
    for params in ({"fps": True}, {"fps": 120}, {"resolution": []}, {"resolution": "8K"}, {"raw": 1}):
        with pytest.raises(ValueError):
            validate_timeline({**timeline, **params})


def test_scene_goals_and_full_cast_survive_planning():
    from little_crew.runtime.workflow_engines.text import _scene_count
    assert _scene_count("分成十二场") == 12
    assert _scene_count("写成四十场") == 40
    with pytest.raises(ValueError):
        _scene_count("分成41场")
    request = dict(episodeId="E01", script="写一集", shotMode="storyboard",
                   productionSceneTarget=12, productionShotTarget=45, products=["script.final", "character.sheet"])
    people = [{"name": f"角色{i}"} for i in range(70)]
    updated = reconcile_preproduction(request, build_engine_plan(request), character_sheet={"sheets": people})
    assert updated["request"]["characterRoster"] == [person["name"] for person in people]


def _tools():
    ffmpeg, probe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not (ffmpeg and probe):
        pytest.skip("FFmpeg and ffprobe required")
    return ffmpeg, probe


def _probe(probe, path):
    return json.loads(subprocess.check_output([probe, "-v", "error", "-show_entries",
        "stream=codec_type,width,height,r_frame_rate,duration", "-of", "json", str(path)]))["streams"]


@pytest.mark.requires_ffmpeg
@pytest.mark.parametrize("seconds", [2, 9])
def test_reference_duration_is_not_forced_to_six(tmp_path, seconds):
    ffmpeg, probe = _tools()
    path = tmp_path / "portrait.mp4"
    ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", f"color=c=blue:s=180x320:r=25:d={seconds}",
                        "-f", "lavfi", "-i", f"sine=d={seconds}", "-c:v", "libx264", "-c:a", "aac", str(path)])
    saved = save_reference_video(tmp_path, base64.b64encode(path.read_bytes()).decode(), ffmpeg)
    video, = _probe(probe, tmp_path / saved)
    assert (video["width"], video["height"]) == (180, 320)
    assert float(video["duration"]) == pytest.approx(seconds, abs=.05)


@pytest.mark.requires_ffmpeg
@pytest.mark.parametrize("ratio,resolution,fps,size", [
    ("16:9", "1080p", 30, (1920, 1080)), ("9:16", "1440p", 25, (1440, 2560)),
    ("16:9", "2160p", 60, (3840, 2160)), ("1:1", "1080p", 50, (1080, 1080)),
])
def test_real_export_settings(tmp_path, ratio, resolution, fps, size):
    ffmpeg, probe = _tools()
    source = tmp_path / ("a"*32 + ".mp4")
    ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", "color=c=red:s=320x180:r=24:d=0.5",
                        "-c:v", "libx264", str(source)])
    clip = dict(id="clip", source="/v1/workflow-media/"+source.name, start=0, end=.2,
                volume=1, label="画面", fade=False)
    edit = dict(ratio=ratio, resolution=resolution, fps=fps, clips=[clip], audio=[], captions=[])
    result = render_timeline(tmp_path, ffmpeg, edit)
    streams = _probe(probe, tmp_path / result["video"].split("/")[-1])
    picture = next(s for s in streams if s["codec_type"] == "video")
    assert (picture["width"], picture["height"]) == size
    assert picture["r_frame_rate"] == f"{fps}/1" and result["fps"] == fps
