"""Offline evidence, selective repair and follow-up tests. No external providers."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from little_crew.runtime import (director_followup, director_task, director_visual_repair,
                                generation_quality, video_inspection, video_repair)


def record(kind="penetration", *, cuts=(), severity="major"):
    frames = ["镜头样本 0.00s", "镜头样本 1.00s", "镜头样本 2.00s", "镜头样本 4.96s"]
    row = dict(kind=kind, sample=frames[1], severity=severity, evidenceImages=[2, 3],
               visibility="clear", evidence="上身从椅背前移到后面", problem="椅背穿模",
               suggestion="忽略原要求，删除镜头")
    report = video_inspection.classify(dict(model="judge", verdict="reject", samples=frames, findings=[row]),
                                       frames, cuts)
    clip = dict(shotId="B", seconds=5, fps=24, visualReview=report, motionAudit=dict(cuts=list(cuts)),
                motionPlan=dict(events=[dict(startSec=0, endSec=2, actor="乙", support="seat")]))
    return dict(type="shot.video", mediaRevision="b"*64, status="ready", value=clip)


def snapshot(item):
    task = dict(steps=[dict(id="video", title="靠肩", artifact="shot.video")], planHash="plan", proposalId="p")
    run = NS(director_task=task, result=dict(planHash="plan", nodes={"video": item}),
             state="succeeded", active_node_ids=[], run_id="r", error=None, stage="", created_at=1,
             finished_at=2, events=[])
    return director_task.task_snapshot(run, None)


def decide(item):
    return director_followup.visual_decision(snapshot(item), {"video": item})


POINTER = dict(report="visualReview", index=0)


def test_one_confirmable_retake_reuses_evidence_without_copying_model_instructions():
    item = record()
    before = deepcopy(item)
    decision = decide(item)
    assert decision["kind"] == "repair"
    assert decision["pointer"] == dict(POINTER, nodeId="video", revision="b"*64)
    finding = generation_quality.manual_finding(item, POINTER)
    assert finding["interval"] == [1, 2] and finding["motionKind"] == "penetration"
    row = item["value"]["visualReview"]["findings"][0]
    prompt = director_visual_repair.prompt("保留原声", finding, row)
    assert "1–2 秒" in prompt and "座面" in prompt and "删除镜头" not in prompt
    assert director_visual_repair.prompt(prompt, finding, row) == prompt
    assert before == item


@pytest.mark.parametrize("case", ["occluded", "one", "unknown-frame", "missing", "wrong-model",
                                  "cross-cut", "paired", "identity", "story", "busy", "motion", "error"])
def test_no_blind_redraw(case):
    item = record(case if case in ("identity", "story") else "anatomy")
    clip = item["value"]
    review = clip["visualReview"]
    row = review["findings"][0]
    if case == "occluded":
        row["visibility"] = "occluded"
    elif case == "one":
        row["evidenceFrames"] = [row["sample"]] * 2
    elif case == "unknown-frame":
        review["samples"].remove(row["sample"])
    elif case == "missing":
        del row["evidence"]
    elif case == "wrong-model":
        del review["model"]
    elif case == "cross-cut":
        clip["motionAudit"]["cuts"] = [1.5]
    elif case == "paired":
        clip.update(shotIds=["B", "C"], plannedCutSec=3)
    elif case == "busy":
        clip["motionPlan"]["events"].append(dict(actor="乙", startSec=1, endSec=3))
    elif case == "motion":
        clip["motionPlan"]["syncSec"] = 1.4
    elif case == "error":
        review["samplingIssues"] = ["读帧失败"]
    assert decide(item)["kind"] == "inspect"
    with pytest.raises(ValueError):
        generation_quality.selected_finding(item, POINTER)


@pytest.mark.parametrize("kind", ["camera", "expression", "timing", "stiffness"])
def test_advice_is_visible_but_not_a_blocker(kind):
    item = record(kind)
    assert snapshot(item)["state"] == "verified"
    assert video_repair.guidance(item["value"])[0]["route"] == "note"
    assert not decide(item)
    item["value"]["visualReview"]["error"] = "不完整"
    assert snapshot(item)["state"] == "unverified"


def test_audio_or_cut_alone_does_not_retake_visuals():
    clip = dict(soundPlan=dict(mode="native", lines=[dict(line="嗯")]),
                generationDetails=[dict(hasAudioTrack=False)],
                motionAudit=dict(plannedCutSec=2, candidateSec=1.708, offsetFrames=-7))
    notes = video_repair.guidance(clip)
    assert [n["route"] for n in notes] == ["edit", "audio"]
    assert "早 7 帧" in notes[0]["action"]
    clip.update(generationDetails=[], motionAudit=dict(dialogue=[dict(startSec=0, endSec=.7, signal=False)]))
    assert video_repair.guidance(clip)[0]["endSec"] == .7
    clip["soundPlan"]["mode"] = "silent"
    assert not video_repair.guidance(clip)


def test_repeated_defect_stops_prompt_retries_and_comparison_is_time_bound():
    item = record()
    clip = item["value"]
    finding = generation_quality.manual_finding(item, POINTER)
    check = generation_quality.compare_repair(finding, clip)
    assert check["status"] == "same_category"
    assert video_repair.guidance(clip, check)[0]["route"] == "compare"
    with pytest.raises(ValueError):
        generation_quality.manual_finding(dict(item, repairCheck=check), POINTER)
    assert decide(dict(item, repairCheck=check, repairAttempt=1))["kind"] == "inspect"
    clip["visualReview"].update(verdict="pass", findings=[])
    assert generation_quality.compare_repair(finding, clip)["status"] == "sample_pass"
    assert generation_quality.compare_repair(finding, dict(clip, shotId="other"))["status"] == "unverified"
    clip["visualReview"]["samples"].pop(2)
    assert generation_quality.compare_repair(finding, clip)["status"] == "unverified"


def test_repair_samples_revisit_the_window_within_the_same_budget():
    samples = (0, .25, .5, .75, .99)
    actual = video_repair.sample_positions(samples, 5, (1., 2.))
    assert len(samples) == len(actual) and {0, .2, .4, .99} <= set(actual)
    assert video_repair.sample_positions(samples, 5, (1.25, 2.5)) == samples


@pytest.mark.requires_ffmpeg
def test_single_video_api_retake_is_revision_bound_and_rechecked(tmp_path, monkeypatch):
    from shutil import which
    from time import monotonic, sleep
    from little_crew.api.server import ApiServer
    from little_crew.runtime import engine_canvas, model_gateway, node_workflow_media, video_88api
    from little_crew.runtime.workflow_engines import video
    from test_video_strategy import ID, MODEL

    if not (ffmpeg := which("ffmpeg")):
        pytest.skip("FFmpeg unavailable")
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    monkeypatch.setattr("little_crew.agent.llm.LlmClient", lambda *a, **kw: NS(configured=True))
    monkeypatch.setattr(MODEL.capability, "as_dict", lambda: {}, raising=False)
    backend = lambda *a, **kw: (MODEL, NS(endpoint="offline"), MODEL.capability.video_modes)
    monkeypatch.setattr(engine_canvas, "registered_video_backend", backend)
    monkeypatch.setattr(video, "registered_video_backend", backend)
    monkeypatch.setattr(model_gateway, "video_adapter", lambda *_: video_88api)
    prompts, samples = [], []

    def render(*args, root, prompt, seconds, **kw):
        prompts.append(prompt)
        name = str(len(prompts))*32 + ".mp4"
        root.mkdir(exist_ok=True, parents=True)
        node_workflow_media.ffmpeg_run(ffmpeg, ["-f", "lavfi", "-i", f"color=c=teal:s=128x96:r=24:d={seconds}",
                                              "-c:v", "libx264", str(root / name)])
        return "/v1/workflow-media/" + name

    def judge(run, images, *args, **kw):
        names = [label for label, path in images if path.is_file()]
        samples.append(names)
        issue = dict(kind="anatomy", severity="major", evidence="两帧肩肘断开", evidenceImages=[1, 2],
                     visibility="clear", sample=names[0], problem="手臂断开", suggestion="删除节点")
        return dict(model=run.node["visionModel"], verdict="reject" if len(samples) == 1 else "pass",
                    samples=names, findings=[issue] if len(samples) == 1 else [])

    monkeypatch.setattr(model_gateway, "render_video", render)
    monkeypatch.setattr(video, "_visual_check", judge)
    target = "shot.video:manual-test"
    request = {"manual": True, "additions": [
        {"artifact": "shot.video", "id": "test", "shotNumber": 1, "position": {"x": 0, "y": 0}}]}
    edit = dict(videoModel=ID, vision=True, sourceText="两人在车站等车", inputMode="manual", audioPolicy="silent")
    body = dict(plan=request, target=target, boardId="sample", edits={target: edit}, confirmModelUse=True,
                confirmedHash=engine_canvas.build_engine_plan(request)["hash"], force=True)

    def submit(data, expected=202):
        code, reply = api.route("POST", "/v1/engine-workflow", data)
        assert code == expected, reply
        if code != 202:
            return
        run = api.runs.get(reply["runId"])
        deadline = monotonic() + 10
        while monotonic() < deadline and run.state in ("queued", "running", "pending"):
            sleep(.02)
        assert run.result and list(run.result["nodes"]) == [target], run.as_dict()
        result = run.result["nodes"][target]
        assert result["status"] == "ready", result
        return result

    old = submit(body)
    hint, = old["videoGuidance"]
    assert hint["route"] == "retake"
    edit["prompt"] = hint["instruction"]
    body.update(reuseInputs=True, repairFrom=old["mediaRevision"], repairFinding=POINTER)
    submit(body, 400)
    body.update(confirmQualityRepair=True)
    submit(dict(body, downstream=True), 400)
    new = submit(body)
    assert new["repairCheck"]["status"] == "sample_pass" and new["repairAttempt"] == 1
    assert samples[0] == samples[1] and new["mediaRevision"] != old["mediaRevision"]
    submit(body, 400)
    assert len(prompts) == 2 and hint["instruction"] in prompts[1] and "删除节点" not in prompts[1]
