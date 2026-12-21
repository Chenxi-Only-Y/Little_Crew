"""Motion review fixtures. No supplier calls or generated footage required."""
import json
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from PIL import Image

from little_crew.agent.shot_direction import normalize_direction
from little_crew.runtime import prompt_compiler, video_inspection as audit
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.workflow_engines import review, video


def seat():
    return dict(shotId="A", sceneId="S1", durationSec=4, characters=["林", "周"],
                description="两人坐在长椅上", cameraMovement="static", shotSize="medium",
                direction=dict(startContact=["周", "林", "额角贴着", "右肩"],
                               stage=dict(distance="far", marks=[
                                   dict(who="林", side="right", depth="mid", facing="front"),
                                   dict(who="周", side="left", depth="mid", facing="front")]),
                               beats=[dict(startSec=0, endSec=2, action="林搂住周",
                                           interaction=["林", "周", "肩", "周向他靠稳"],
                                           bodyPath=["林", "embrace", "right", "seat", "tight"]),
                                      dict(startSec=2, endSec=4, action="二人静坐")]))


def compile_video(row, *, frame=False, reference=False, model="doubao-seedance-2.0"):
    intent = ShotIntent(row, 4, ("起始帧",) if frame else (), first_frame=frame, has_video=reference)
    return prompt_compiler.video(intent, row["description"], model, duration=4, audio=False)


@pytest.mark.parametrize("bad", [[], None, ["林"], ["郭", "sit", "body", "floor", "clear"],
                                ["林", "hug", "left", "seat", "tight"], ["林", "sit", [], "seat", "tight"]])
def test_path_rejects_unknown_actor_or_enum(bad):
    row = seat()
    row["direction"]["beats"][0]["bodyPath"] = bad
    beat = normalize_direction(row["direction"], 4, row["characters"])["beats"][0]
    assert "bodyPath" not in beat and beat["interaction"][0] == "林"


def test_empty_transcript_rechecks_only_the_audible_line_with_absolute_times(monkeypatch):
    spans = []
    def read(samples, **options):
        spans.append(len(samples))
        assert not options.get("initial_prompt") and not options.get("hotwords")
        word = NS(start=.5, end=1.5, word="那就等")
        return ([NS(words=[word])] if len(samples) == 36000 else []), None

    audio = [0] * 44000 + [180] * 36000
    monkeypatch.setenv("LITTLE_CREW_ASR_DIR", "offline")
    monkeypatch.setattr(audit, "_local_words", lambda _, samples, window: audit._transcribe(NS(transcribe=read), samples, window))
    result = {"notes": []}
    lines = [dict(startSec=3, endSec=5, line="那就等。")]
    audit._check_lines(result, lines, audio)
    assert spans == [80000, 36000] and result["dialogue"][0]["matched"]
    spans.clear()
    audit._check_lines(result, lines, [0] * 80000)
    assert spans == [80000] and not result["dialogue"][0]["signal"]
    other = NS(start=3, end=4, word="别等了")
    model = NS(transcribe=Mock(return_value=([NS(words=[other])], None)))
    assert audit._transcribe(model, audio, (3, 5)) == [(3, 4, "别等了")]
    model.transcribe.assert_called_once()


@pytest.mark.parametrize("description,back", [
    ("同一张街边长椅前的中景，暖黄路灯光从侧后方照来。", False),
    ("两人相牵，长椅后方街面留白。", False),
    ("二人坐在椅上，斜后方有路灯。", False),
    ("斜后方机位，拍摄两人的背影。", True),
    ("摄影机位于长椅后方。", True),
    ("切到长椅斜后方，男在左，女在右。", True),
    ("两人背对镜头。", True),
])
def test_backlight_and_background_do_not_move_the_camera(description, back):
    _, meta = compile_video(dict(seat(), description=description), frame=True)
    assert ("后方机位" in str(meta["blocking"][0]["warnings"])) is back


def test_blocking_preserves_axis_and_release_before_reach():
    row = seat()
    snapshot = deepcopy(row)
    text, meta = compile_video(row)
    block, = meta["blocking"]
    assert row == snapshot and block["mode"] == "preserve"
    assert block["events"][0]["source"] == "authored"
    assert "周略抬头" in text and "稍离椅背" in text and "右臂" in text
    assert "空间不足" in str(block["warnings"]) and "相距较远" in str(block["warnings"])
    assert "远侧" not in str(block["warnings"])
    row["direction"]["beats"][0]["bodyPath"][2] = "left"
    assert "远侧" in str(compile_video(row)[1]["blocking"])


@pytest.mark.parametrize("source", ["frame", "reference", "manualMotion"])
def test_explicit_source_has_no_added_camera_or_acting(source):
    row = seat()
    if source == "manualMotion":
        row[source] = True
    _, meta = compile_video(row, frame=source=="frame", reference=source=="reference")
    assert not meta["blocking"][0]["cue"]


def test_plain_and_h3_and_negative_action():
    row = seat()
    direction = row["direction"]
    direction.pop("stage")
    direction["beats"][1]["action"] = "两人起身"
    for model, count in [("minimax-h3", 1), ("doubao-seedance-2.0", 2)]:
        _, meta = compile_video(row, model=model)
        block = meta["blocking"][0]
        assert block["mode"] == "auto" and block["cue"].count(" 秒") == count
    direction["beats"][1]["action"] = "两人没有起身"
    assert len(compile_video(row)[1]["blocking"][0]["events"]) == 1


def test_video_default_style_only_when_not_authored():
    node, row = dict(output="shot.video"), seat()
    first, _ = video.prepare_shot(node, row, None)
    assert first["stylePreset"] == "guoman_3d"
    assert "3D 半写实国漫" in compile_video(first)[0]
    assert video.prepare_shot(node, dict(row, stylePreset="live_action"), None)[0]["stylePreset"] == "live_action"
    for extra in (dict(projectStyle="剪纸"), dict(sourceText="水墨风"), dict(params=dict(prompt="真人演出"))):
        assert not video.prepare_shot({**node, **extra}, row, None)[0].get("stylePreset")
    assert not video.prepare_shot(dict(output="shot.image"), row, None)[0].get("stylePreset")


def test_action_sampling_uses_second_shot_clock_and_real_cut():
    plan = dict(task=dict(segments=[dict(endSec=2, taskBeats=[]),dict(taskBeats=[])]),
                blocking=[dict(events=[dict(startSec=3, endSec=4.6, kind="embrace")])])
    times = [round(p*6, 2) for p in audit.targets(plan, 6, 24, video._DEFAULT_SAMPLES, [1.708])]
    assert len(times) <= 8 and {1.58, 1.83, 3.42, 3.79, 4.5} <= set(times)


def test_audio_is_not_proof_of_speech(monkeypatch):
    monkeypatch.delenv("LITTLE_CREW_ASR_DIR", raising=False)
    line = dict(startSec=0, endSec=.5, line="嗯……")
    result = {"notes":[]}
    audit._check_lines(result, [line], [40]*8000)
    assert result["dialogue"][0]["signal"] and "matched" not in result["dialogue"][0]
    monkeypatch.setenv("LITTLE_CREW_ASR_DIR", "offline")
    monkeypatch.setattr(audit, "_local_words", lambda *args: [(.1,.3,"嗯"), (.8,1.0,"别")])
    audit._check_lines(result, [line], [40]*8000)
    assert result["dialogue"][0]["matched"] and result["dialogue"][0]["heard"] == "嗯"
    audit._check_lines(result, [line], [0]*8000)
    assert not result["dialogue"][0]["signal"]


@pytest.mark.parametrize("change,decision", [
    ({}, "reject"), (dict(visibility="occluded"), "unverified"), (dict(evidenceImages=[2,2]), "unverified"),
    (dict(evidenceImages=[1,3]), "unverified"), (dict(evidenceImages=[1,2,4]), "unverified"),
    (dict(evidence=""), "unverified"), (dict(kind="expression"), "pass"),
    (dict(severity="minor"), "pass"), (dict(severity=None), "unverified")])
def test_motion_review_to_precompose(tmp_path, monkeypatch, change, decision):
    finding = dict(image=2, kind="penetration", severity="major", visibility="clear",
                   problem="手臂穿过椅背", suggestion="让开空隙", evidence="肘在座下，手掌穿出靠背", evidenceImages=[1,2])
    finding.update(change)
    if finding["severity"] is None:
        finding.pop("severity")
    client = NS(chat_image=Mock())
    client.chat_image.return_value = json.dumps(dict(verdict="reject", findings=[finding]))
    source = tmp_path / "frame.png"
    Image.new("RGB",(32,32),"red").save(source)
    frames = {f"镜头样本 {t:.2f}s":str(source) for t in (.8,1.1,2.5)}
    monkeypatch.setattr(video, "sample_video_frames", lambda *args:(frames,[]))
    run = NS(directory=lambda **kw:tmp_path, vision=client, ffmpeg=None, providers=[],
             output="shot.video",node=dict(visionModel="fixture"))
    clip = video._review_video(run, dict(seconds=4, fps=24, plannedCutSec=2), "测试", [source])
    assert clip["visualReview"]["verdict"] == decision
    assert client.chat_image.call_count == 1
    assert bool(audit.blocking_issue(clip)) == (decision=="reject")
    run.output, run.vision, run.params = "review.precompose", None, {}
    run.payload = {"shot.video":[dict(clip,video="fixture")]}
    monkeypatch.setattr(review, "_reviewed_video_digests", lambda *args:[])
    monkeypatch.setattr(review, "sample_video_frames", lambda *args:({},[]))
    assert (review._review(run)["effectiveVerdict"]=="reject") == (decision=="reject")


def test_two_shots_one_style_and_one_clock():
    pair = [dict(seat(), shotId=key, stylePreset="guoman_3d", durationSec=duration)
            for key, duration in [("A", 2), ("B", 4)]]
    pair[0]["direction"] = dict(beats=[dict(startSec=0, endSec=2, action="周眨眼")])
    text, meta = prompt_compiler.paired_video(
        *(ShotIntent(row, row["durationSec"], ()) for row in pair),
        ("周看向林", "林坐在长椅上"), "doubao-seedance-2.0", duration=6, audio=True)
    assert text.count("3D 半写实国漫") == 1
    assert meta["blocking"][0]["events"][0]["startSec"] == 2
    assert meta["blocking"][0]["events"][0]["endSec"] == 4
    assert all(row["stylePreset"] == "guoman_3d" for row in pair)


def test_independent_review_gets_sequence_in_one_call(tmp_path, monkeypatch):
    source = tmp_path / "frame.png"
    Image.new("RGB", (64,64), "blue").save(source)
    def sample(root, ffmpeg, clip, folder, label, positions):
        return {f"{label} {p:.2f}s": str(source) for p in positions}, []
    monkeypatch.setattr(review, "sample_video_frames", sample)
    client = NS(chat_image=Mock(return_value='{"verdict":"pass","findings":[]}'))
    run = NS(directory=lambda **kw:tmp_path, vision=client, ffmpeg=None, providers=[], params={},
             output="review.verdict", node=dict(engine="review", role="review_board"),
             payload={"shot.video":[dict(video="fixture", motionAudit=dict(positions=[0,.4,.6,.9]))]})
    report = review._review(run)
    assert report["effectiveVerdict"] == "pass"
    assert len(report["mediaChecks"][0]["samples"]) == 4
    assert client.chat_image.call_count == 1
    assert len(client.chat_image.call_args.kwargs["additional_images"]) == 3
