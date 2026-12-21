"""Offline cut continuity and request/edit clock regressions."""
from contextlib import nullcontext
import json
import shutil
import subprocess
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from little_crew.agent.ir_bridge import shot_to_ir
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.shot_direction import first_frame_prompt, normalize_direction
from little_crew.runtime import canvas_models, model_gateway, video_88api
from little_crew.runtime.engine_node_cache import shot_signature
from little_crew.runtime.node_workflow_media import media_path
from little_crew.runtime.shot_handoff import resolve_opening
from little_crew.runtime.workflow_engines.video import cloud_detail, prepare_shot

CAST = ["苏白粥", "洛野"]
CONTACT = [*CAST, "额角贴着", "右肩"]
MODEL = SimpleNamespace(model_id="doubao-seedance-2.0", display_name="fixture",
                        capability=SimpleNamespace(native_audio=False, min_duration_s=5, max_duration_s=10))


def row(scene, seconds, group, opening, action, **direction):
    return dict(sceneId=scene, characters=CAST, action="sit", durationSec=seconds,
                shotSize="medium_close", cameraMovement="static", cameraAngle="eye_level",
                description=opening, direction=dict(shotGroup=group, startState=opening,
                beats=[dict(startSec=0, endSec=seconds, action=action)], **direction))


def exercise(shots, **options):
    ids = list(dict.fromkeys(s["sceneId"] for s in shots))
    scenes = [dict(scene_id=sid, heading=sid, characters=CAST, sceneMode="romance",
                   text="".join(s["description"] for s in shots if s["sceneId"] == sid), dialogue=[]) for sid in ids]
    draft = dict(episodeId="E01", title="晚风", scenes=scenes)
    client = SimpleNamespace(chat_json=Mock(), model_id="offline", call_log=[])
    role = StoryboardArtistLlm(client=client, strict_schema=True,
                              fixed_counts={sid: sum(s["sceneId"] == sid for s in shots) for sid in ids}, **options)
    client.chat_json.side_effect = [
        {"shots": [s for s in shots if s["sceneId"] in {sc["scene_id"] for sc in batch.scenes}]}
        for batch in role._scene_batches(SimpleNamespace(scenes=scenes))]
    result = role(envelope=SimpleNamespace(payload={"script.final": draft}), runtime=None)
    return result, client.chat_json.call_args_list


def insert(seconds=2, mark=True):
    return row("S01", seconds, "叫车", "两人依偎，手机在洛野左手。", "洛野看一眼步数。",
               shortInsert=mark, continuesPrevious=True)


def preview(shot, model=MODEL):
    prepared, original = prepare_shot(dict(output="shot.video"), shot, None)
    return cloud_detail(model, {}, prepared, original, shot["durationSec"], (1280, 720), 24, (), False, False)


def test_continuous_cut_reaches_both_prompts_and_ir_without_leaking_editorial_notes():
    result, calls = exercise([row("S01", 5, "靠近", "两人坐在长椅上。", "苏白粥渐渐靠稳。",
                                  visualMotif="肩线落点", endContact=CONTACT), insert()])
    assert result.ok, result.error_message
    assert "visualMotif" in calls[0].args[0] and "endContact" in calls[0].args[0]
    sl = result.output["shot.list"]
    assert sl.total_seconds == 7
    a, b = [s.as_dict() for s in sl.shots]
    assert a["direction"]["sceneView"]["shotGroup"] == "靠近"
    resolved = resolve_opening({}, b, a)
    assert resolved["handoff"]["startContact"] == CONTACT
    assert "startContact" not in b["direction"]
    assert "苏白粥额角贴着洛野的右肩" in first_frame_prompt("", resolved["direction"])
    data = preview(resolved)
    assert "苏白粥额角贴着洛野的右肩" in data["prompt"]
    assert "肩线落点" not in preview(a)["prompt"] and "叫车" not in data["prompt"]
    assert "2 秒内完成" in data["prompt"] and "至 5 秒" in data["prompt"]
    assert data["seconds"] == 2 and data["parameters"]["duration"] == 5
    assert any("前 2 秒" in note for note in data["warnings"])
    task = data["compilation"]["task"]
    assert task["tailHoldSec"] == 3 and task["segments"][0]["taskBeats"][0]["endSec"] == 2
    assert shot_signature(b, a) != shot_signature(b)
    original_signature = shot_signature(a)
    a["direction"]["sceneView"]["shotGroup"] = "改名"
    assert shot_signature(a) == original_signature
    assertions = [c["assertion"] for c in shot_to_ir(sl.shots[1])["constraints"]]
    assert next(c for c in assertions if c["op"] == "duration_within")["min"] == 2


@pytest.mark.parametrize("changes", [
    {"sceneId": "S02"}, {"characters": ["洛野"]}, {"direction": {"continuesPrevious": False}},
    {"direction": {"startContact": []}}, {"direction": {"startState": "两人已经站起。"}},
    {"direction": {"actionIntent": "evade"}}, {"direction": {"stage": {"duel": CAST}}},
])
def test_contact_ends_at_boundary(changes):
    a = dict(shotId="a", sceneId="S01", characters=CAST, direction=dict(endContact=CONTACT, endState="仍靠肩"))
    b = dict(shotId="b", sceneId="S01", characters=CAST)
    assert "handoff" not in resolve_opening({}, {**b, **changes}, a)


def test_no_inferred_touch_or_recursive_contact():
    a = dict(shotId="a", sceneId="S01", characters=CAST,
             direction=dict(beats=[dict(interaction=[*CAST, "右肩", "回头"])]))
    b = dict(shotId="b", sceneId="S01", characters=CAST)
    assert "handoff" not in resolve_opening({}, b, a)
    a["direction"]["endContact"] = CONTACT
    assert "handoff" not in resolve_opening({"inputMode": "manual"}, b, a)
    assert "handoff" not in resolve_opening({}, {**b, "shotId": "c"}, resolve_opening({}, b, a))
    assert "endContact" not in normalize_direction(dict(endContact=["甲", "乙", "额角贴着", "肩"]), 5, CAST)


@pytest.mark.parametrize(("seconds", "mark"), [(1.99, True), (2, False), (3, "true")])
def test_only_explicit_inserts_allow_short_duration(seconds, mark):
    result, _ = exercise([insert(seconds, mark)])
    assert not result.ok and "下限" in result.error_message


def test_lost_beat_in_insert_and_invented_contact_are_not_silently_accepted():
    shot = insert()
    shot["direction"]["beats"][0]["endSec"] = 4
    result, _ = exercise([shot])
    assert not result.ok and "有效节拍" in result.error_message
    shot = insert()
    shot["direction"]["endContact"] = ["路人", "洛野", "额角贴着", "右肩"]
    result, _ = exercise([shot])
    assert not result.ok and "endContact" in result.error_message


def test_explicit_release_does_not_restore_a_pose_from_previous_cut():
    a = dict(shotId="a", sceneId="S01", characters=CAST, direction=dict(
        endFacts=[dict(character="苏白粥", pose="靠肩")], endContact=CONTACT))
    b = dict(shotId="b", sceneId="S01", characters=CAST, direction=dict(startContact=[]))
    assert "handoff" not in resolve_opening({}, b, a)


def test_batch_motif_is_a_reference_not_a_physical_link():
    rows = [row(f"S{i}", 5, "同坐", "两人并坐。", "她放松肩膀。", visualMotif="肩线落点",
                endContact=CONTACT, continuesPrevious=True) for i in range(5)]
    result, calls = exercise(rows)
    assert result.ok, result.error_message
    assert len(calls) == 2 and "肩线落点" in calls[1].args[0]
    a, b = [s.as_dict() for s in result.output["shot.list"].shots[-2:]]
    assert "handoff" not in resolve_opening({}, b, a)


def test_compiler_keeps_both_boundaries_without_repeating_the_same_pose():
    shot = insert()
    shot["direction"].update(startContact=CONTACT, endContact=CONTACT)
    result, _ = exercise([shot])
    prompt = preview(result.output["shot.list"].shots[0].as_dict())["prompt"]
    assert prompt.count("手机在洛野左手") == 1
    assert prompt.count("苏白粥额角贴着洛野的右肩") == 1
    assert "开场与镜末接触" in prompt


@pytest.mark.skipif(not shutil.which("ffmpeg") or not shutil.which("ffprobe"), reason="needs FFmpeg")
def test_original_job_retrieval_cuts_video_and_audio_without_resubmitting(tmp_path, monkeypatch):
    native = tmp_path / "input.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=160x90:r=24",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "5", "-c:v", "libx264", "-c:a", "aac",
                    str(native)], check=True)
    backend = object()
    monkeypatch.setattr(model_gateway, "video_adapter", lambda *_: video_88api)
    monkeypatch.setattr(model_gateway, "_binding", lambda *_: ("offline", "dummy", "test"))
    monkeypatch.setattr(model_gateway, "backend_slot", lambda *_: nullcontext())
    monkeypatch.setattr(canvas_models, "registered_video_backend", lambda *a, **kw: (MODEL, backend, None))
    submit = Mock(return_value="offline-job")
    monkeypatch.setattr(video_88api, "_submit", submit)
    monkeypatch.setattr(video_88api, "_poll", lambda *_: "offline")
    monkeypatch.setattr(video_88api, "_download", lambda _, to: shutil.copyfile(native, to))
    receipts = []
    with model_gateway.job_scope("video", save=lambda _, r: receipts.append(r)):
        url = model_gateway.render_video(MODEL, backend, selection="offline", identity={}, root=tmp_path,
                ffmpeg="ffmpeg", node_id="video", prompt="看手机", seconds=2, request_seconds=5,
                size=(160, 90), fps=24, images=(), video=None, reference_images=False, silent=False)
    assert submit.call_args.args[2]["duration"] == 5
    assert receipts[-1]["requestSeconds"] == 5 and receipts[-1]["seconds"] == 2
    def probe(path):
        return json.loads(subprocess.check_output(["ffprobe", "-v", "error", "-show_entries",
            "stream=codec_type,duration,nb_frames", "-of", "json", str(path)]))["streams"]
    for output in [url, model_gateway.retrieve(receipts[-1], tmp_path, "ffmpeg")]:
        streams = probe(media_path(tmp_path, output))
        assert {s["codec_type"] for s in streams} == {"audio", "video"}
        assert all(abs(float(s["duration"]) - 2) < .05 for s in streams)
        assert next(s for s in streams if s["codec_type"] == "video")["nb_frames"] == "48"
    submit.assert_called_once()
    assert float(probe(native)[0]["duration"]) == 5
