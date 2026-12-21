"""No cloud calls. Exercise the same shot contract from compilation through editing."""
import json
from copy import deepcopy
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest
from PIL import Image

from little_crew.models.spec import TaskKind
from little_crew.runtime import editor_takes as editor, motion_timeline as clock
from little_crew.runtime import prompt_compiler as compiler, video_inspection as audit
from little_crew.runtime.generation_intent import ShotIntent
from little_crew.runtime.shot_sound import edit_clock
from little_crew.runtime.workflow_engines import review, video


def shot(name, seconds):
    return dict(shotId=name, sceneId="街边", durationSec=seconds, characters=["林", "周"], stylePreset="guoman_3d",
                description="两人在长椅旁", cameraMovement="static", shotSize="medium",
                direction=dict(beats=[dict(startSec=0, endSec=seconds, action="两人静坐")]))


def pair():
    a, b = shot("A", 2), shot("B", 4)
    b["direction"].update(startHoldings=[], continuesPrevious=True)
    b["direction"]["beats"][0].update(action="林搂住周", bodyPath=["林", "embrace", "right", "seat", "tight"])
    return a, b


def test_same_camera_decisions_on_both_paths():
    a, b = pair()
    b.update(special="handheld", characters=["林"], shotSize="close")
    b["direction"] = dict(importance="emotion", actionIntent="contact",
                          eyeline=dict(character="林", target="周", visibility="out"),
                          beats=[dict(startSec=0, endSec=4, action="林看向画外")])
    before = deepcopy(b)
    intent = ShotIntent(b, 4, ())
    single, one = compiler.video(intent, "林看向画外", "doubao-seedance-2.0", duration=4, audio=False)
    both, two = compiler.paired_video(ShotIntent(a, 2, ()), intent, ("长椅", "林看向画外"),
                                      "doubao-seedance-2.0", duration=6, audio=False)
    assert "手持震动" not in single + both and "锁定机位" in single and "锁定机位" in both
    assert one["directing"]["skills"] == two["segmentDirections"][1]["skills"]
    assert both.count("3D 半写实国漫") == 1 and b == before


def test_receipt_keeps_first_opening_and_second_action():
    a, b = pair()
    a["direction"]["continuesPrevious"] = False
    _, meta = compiler.paired_video(ShotIntent(a, 2, ()), ShotIntent(b, 4, ()), ("坐下", "搂肩"),
                                   "doubao-seedance-2.0", duration=6, audio=True)
    receipt = video._receipt_plan(meta, a, 6, 24)
    assert not receipt["opening"]["continuesPrevious"]
    event, = receipt["events"]
    assert event["startSec"] == 2 and event["shotId"] == "B" and event["support"] == "seat"
    assert event["path"] == ["让出背后空间", "抬肘绕肩", "手掌落稳"]
    assert json.loads(json.dumps(receipt)) == receipt


@pytest.mark.parametrize("enabled", [True, False])
def test_protocol_capability_is_not_user_authorization(enabled):
    model = NS(model_id="doubao-seedance-2.0", display_name="离线", task=TaskKind.VIDEO_T2V,
               capability=NS(native_audio=True, min_duration_s=4, max_duration_s=10,
                             video_modes=("video.r2v",) if enabled else ()))
    detail = video.cloud_detail(model, {}, shot("A", 4), "坐着", 4, (1280, 720), 24, (), False, False)
    plan = detail["compilation"]["modelPlan"]
    assert ("video.r2v" in plan["modes"]) is enabled
    assert plan["source"] == "文字" and plan["minSec"] == 4


def test_motion_peaks_and_download_replay(monkeypatch, tmp_path):
    width = 96 * 54
    raw = b"".join((b"\0\xff" * (width // 2) if 36 <= i < 48 else bytes(width)) for i in range(72))
    monkeypatch.setattr(audit, "_extract", lambda ffmpeg, path, seconds, args: raw if "rawvideo" in args
                        else b"frame:57 pts_time:2.375")
    monkeypatch.setattr(audit, "media_path", lambda root, name: tmp_path / name)
    a, b = pair()
    _, meta = compiler.paired_video(ShotIntent(a, 2, ()), ShotIntent(b, 4, ()), ("坐下", "搂肩"),
                                   "doubao-seedance-2.0", duration=6, audio=True)
    clip = dict(seconds=6, fps=24, plannedCutSec=2, video="abc.mp4", motionPlan=video._receipt_plan(meta, a, 6, 24))
    initial, points = clock.inspect(tmp_path, "ffmpeg", clip, ())
    restored = clock.refresh(tmp_path, "ffmpeg", clip)
    assert restored["motionAudit"]["positions"] == list(points)
    assert len(points) <= 8 and {3., 4.}.issubset({round(p * 6, 2) for p in points})
    assert initial["motionAudit"]["offsetFrames"] == 9
    assert "visualReview" not in restored and clock.refresh(tmp_path, "ffmpeg", restored) is restored


@pytest.mark.parametrize("cuts", [[], [1.9, 2.375], [3.6]])
def test_ambiguous_or_distant_cut_never_moves_the_clock(cuts):
    assert audit.trusted_cut(cuts, 2, 6) is None


@pytest.mark.parametrize("mode,expected", [("native", 2), ("external", 2.375)])
def test_dialogue_preserves_duration(mode, expected):
    clip = dict(seconds=6, plannedCutSec=2, motionAudit=dict(alignedCutSec=2.375),
                soundPlan=dict(mode=mode, lines=[dict(startSec=2, endSec=3, line="车到了")]))
    timeline, dialogue = edit_clock([clip], [], 0)
    assert timeline[0]["cutAtSec"] == 2.375 and timeline[0]["plannedCutSec"] == 2
    assert dialogue[0]["startSec"] == expected and dialogue[0]["endSec"] == expected + 1


@pytest.mark.parametrize("visibility,cuts,kind,verdict", [
    ("clear", [], "penetration", "reject"), ("occluded", [], "penetration", "unverified"),
    ("clear", [3.9], "penetration", "unverified"), ("clear", [], "stiffness", "pass"),
])
def test_board_checks_sequence_once(tmp_path, visibility, cuts, kind, verdict):
    path = tmp_path / "sample.png"
    Image.new("RGB", (16, 16)).save(path)
    labels = ["片段 1 3.42s", "片段 1 4.00s"]
    finding = dict(image=2, problem="肘部穿椅背", suggestion="调整距离", severity="major",
                   kind=kind, visibility=visibility, evidenceImages=[1, 2], evidence="前臂穿出靠背")
    reply = dict(verdict="reject", findings=[finding])
    client = NS(chat_image=Mock(return_value=json.dumps(reply)))
    run = NS(vision=client, providers=[], node=dict(role="review_board"))
    checked = [dict(label=labels[0])]
    clip = dict(motionAudit=dict(cuts=cuts))
    review._review_visual_frames(run, dict.fromkeys(labels, str(path)), checked, verdict=True,
                                 sequences={labels[0]: labels}, clips_by_label={labels[0]: clip})
    assert checked[0]["verdict"] == verdict and client.chat_image.call_count == 1
    assert "evidenceImages" in client.chat_image.call_args.args[0]
    assert review.SAMPLE_REVIEW_RULES not in client.chat_image.call_args.args[0]
    assert checked[0]["motionReview"]["findings"][0]["evidenceFrames"] == labels


def test_only_visible_final_observations_pass_to_contiguous_next_shot():
    last = dict(actor="周", support="seat", hand="left", visibility="clear", image=5)
    rows = [last, dict(last, actor="路人"), dict(last, actor="林", image=4),
            dict(last, actor="林", visibility="occluded"), dict(last, actor="林", support="?", hand="none")]
    end = audit.observed_end(dict(observedEnd=rows), dict(endCast=["林", "周"], lastFrame=5))
    assert end == {"周": dict(image=5, support="seat", hand="left")}
    prev = dict(shotId="A", shotIds=["A", "B"], sceneId="街边", sceneIds=["街边", "车内"], shotNumber=1,
                visualReview=dict(verdict="pass", observedEnd=end), seconds=6)
    cur = dict(shotId="C", sceneId="车内", shotNumber=3, seconds=4, motionPlan=dict(opening=dict(
        characters=["周"], continuesPrevious=True, fromShotId="B", hand={"周": "right"})))
    assert "B → C" in clock.continuity([prev, cur])[0]
    assert edit_clock([prev, cur], ["cut"], 0)[0][1]["previousObservation"]["actors"] == end
    for mismatch in (dict(sceneId="街边"), dict(shotNumber=4), dict(transition="jump_cut", motionPlan={})):
        assert not clock.previous_observation(prev, {**cur, **mismatch})
    prev["visualReview"]["verdict"] = "unverified"
    assert not clock.previous_observation(prev, cur)


def test_selection_does_not_replace_a_pair_with_one_shot(monkeypatch, tmp_path):
    rows = [dict(id=name) for name in ("current", "single", "alternate")]
    def take(media, cache, board, node, row):
        name = row["id"]
        return dict(sha=name, shot=("A",) if name == "single" else ("A", "B"), version=name,
                    blocked=False, motionHandoff=dict(alignedCutSec=2.375))
    monkeypatch.setattr(editor, "_take", take)
    monkeypatch.setattr(editor, "digest", lambda path: "current")
    group = editor._group({}, tmp_path, [(None, dict(id="camera"), rows[0], rows)], None, None)
    assert [entry["version"] for entry in group["takes"]] == ["current", "alternate"]
    assert group["takes"][0]["motionHandoff"]["alignedCutSec"] == 2.375


def test_no_external_retiming_if_two_lines_would_overlap():
    lines = [dict(startSec=2, endSec=3), dict(startSec=3, endSec=4)]
    clip = dict(seconds=6, plannedCutSec=2, motionAudit=dict(alignedCutSec=2.375),
                soundPlan=dict(mode="external", lines=lines))
    assert edit_clock([clip], [], 0)[1] == lines


def test_protect_both_sides_of_cut_without_extending_a_user_trim():
    from little_crew.runtime.film_editor_conform import _pair_limits
    clip = dict(start=2., end=6.)
    assert _pair_limits(clip, 2.375, 1., .2) == (.125, .2)
    assert _pair_limits(clip, 5.9, 1., .2) == (1., 0)
    assert _pair_limits(clip, 1.9, 1., .2) == (1., .2)


def test_history_without_receipt_uses_its_own_preview(tmp_path, monkeypatch):
    a, b = pair()
    _, meta = compiler.paired_video(ShotIntent(a, 2, ()), ShotIntent(b, 4, ()), ("坐下", "搂肩"),
                                   "doubao-seedance-2.0", duration=6, audio=True)
    old = dict(seconds=6, fps=24, plannedCutSec=2, video="old.mp4", generationDetails=[dict(compilation=meta)])
    monkeypatch.setattr(audit, "measure", lambda *args: dict(version=audit.VERSION, cuts=[], notes=[]))
    restored = clock.refresh(tmp_path, "ffmpeg", old)
    assert restored["motionPlan"]["events"][0]["shotId"] == "B"
    assert "motionPlan" not in old and clock.handoff(restored)["clock"] == "planned"


def test_pair_keeps_exchange_window_on_absolute_clock():
    a, b = pair()
    _, meta = compiler.paired_video(ShotIntent(a, 2, ()), ShotIntent(b, 4, ()), ("坐下", "搂肩"),
                                   "doubao-seedance-2.0", duration=6, audio=True)
    meta["blocking"] = []
    meta["segmentDirections"][1]["recovery"] = dict(targetSec=3.5, releaseSec=3.75, responseSec=4.25)
    plan = clock.plan_for(meta)
    positions = audit.targets(clock._plan_meta({}, plan), 6, 24, ())
    assert {3.5, 3.75, 4.25}.issubset({round(p * 6, 2) for p in positions})
    assert len(positions) <= 8


def test_aligned_speech_cannot_fall_inside_dissolve():
    clip = dict(seconds=6, plannedCutSec=2, motionAudit=dict(alignedCutSec=2.375),
                soundPlan=dict(mode="external", lines=[dict(startSec=2, endSec=5.45)]))
    timeline, _ = edit_clock([clip, dict(seconds=4)], ["dissolve"], .3)
    assert timeline[0]["transition"] == "cut"
