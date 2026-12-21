"""P2 regression cases using the canvas endpoints and isolated provider fixtures."""
import threading
import time

import pytest

from little_crew.api.server import ApiServer
from little_crew.models.concurrency import local_model_slot
from little_crew.runtime import comfy_jobs, comfy_plugin
from little_crew.runtime.director_task import task_snapshot
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.run_registry import Run, RunState
from test_comfy_plugin import local, service
from test_task_center import TARGET, setup, start, settle


FRAMES = ["shot.image:shot-%03d" % n for n in range(1, 4)]


def sample(board="station3"):
    plan = {"script": "[场1] 清晨的站台\n@林夏 拿着信等待。列车从远处驶来。林夏抬头望向列车。",
            "shotCount": 3, "pace": "fast", "products": ["shot.image", "character.sheet"]}
    return {"plan": plan, "confirmedHash": build_engine_plan(plan)["hash"], "boardId": board,
            "edits": {key: {"imageService": comfy_plugin.CHOICE} for key in FRAMES}}


def wait_for(predicate):
    deadline = time.monotonic() + 6
    while not predicate():
        assert time.monotonic() < deadline
        time.sleep(.02)


def task(api, rid):
    return api.route("GET", "/v1/tasks/" + rid, {})[1]["tasks"][0]


def test_three_frames_download_loss_then_recover_only_once(service, monkeypatch):
    api = ApiServer()
    original = comfy_jobs._request

    def send(base, path, *args, **kwargs):
        if path.startswith("/view?") and service["sent"] == 2:
            raise ValueError("lost download")
        return original(base, path, *args, **kwargs)

    monkeypatch.setattr(comfy_jobs, "_request", send)
    body = sample()
    rid = start(api, body)
    failed = settle(api, rid)
    assert failed.state == RunState.FAILED, failed.as_dict()
    assert service["sent"] == 3, failed.result
    assert "recovery" not in task(api, rid)
    api = ApiServer()
    key, = failed.unsettled_jobs()
    service["prefix"] = failed.receipts[key]["prefix"]
    url = f"/v1/tasks/{rid}/retrieve"
    code, response = api.route("POST", url, {"nodeId": key})
    assert code == 202
    child = settle(api, response["runId"])
    assert child.result["versionSaved"], child.as_dict()
    api = ApiServer()
    assert api.route("POST", url, {"nodeId": key})[1]["runId"] == child.run_id
    assert task(api, rid)["retrievedCount"] == 1 and "recovery" in task(api, rid)
    retry = {**body, "recoverFrom": rid}
    for change in ({"boardId": "unrelated"}, {"edits": {**body["edits"], key: {**body["edits"][key], "seed": 123}}}):
        assert api.route("POST", "/v1/engine-workflow", {**retry, **change})[0] == 400
    resumed = settle(api, start(api, retry))
    assert resumed.state == "succeeded", resumed.result
    ready = resumed.result["nodes"]
    assert all(ready[k]["cacheHit"] for k in FRAMES)
    assert all(ready[k]["handoff"]["job"]["taskId"] == failed.receipts[k]["taskId"] for k in FRAMES)
    assert ready[key]["value"]["image"] == child.result["media"]
    assert ready[key]["handoff"]["job"]["sourceRunId"] == rid
    assert len({ready[k]["handoff"]["shotId"] for k in FRAMES}) == 3
    for other in set(FRAMES) - {key}:
        assert ready[other]["mediaRevision"] == failed.result["nodes"][other]["mediaRevision"]
    assert api.route("POST", "/v1/engine-workflow", retry)[0] == 409
    assert service["sent"] == 3 and "recovery" not in task(api, rid)
    assert api.runs.get(rid).state == "failed"


def test_no_automatic_repeat_after_lost_prompt_response(service, monkeypatch):
    original = comfy_jobs._request

    def send(base, path, *args, **kwargs):
        reply = original(base, path, *args, **kwargs)
        if path == "/prompt":
            raise ValueError("lost acknowledgement")
        return reply

    monkeypatch.setattr(comfy_jobs, "_request", send)
    body = {**sample(), "target": FRAMES[0]}
    api = ApiServer()
    run = settle(api, start(api, body))
    assert run.needs_reconciliation()
    api = ApiServer()
    assert "recovery" not in task(api, run.run_id)
    again = settle(api, start(api, body))
    assert run.run_id in again.error and service["sent"] == 1
    settle(api, start(api, {**body, "boardId": "other"}))
    assert service["sent"] == 2


def test_storage_failure_stops_before_submit(service, monkeypatch):
    api = ApiServer()
    save = api.runs._save
    monkeypatch.setattr(api.runs, "_save", lambda run: False if any(
        j["phase"] == "unverified" for j in run.receipts.values()) else save(run))
    run = settle(api, start(api, {**sample(), "target": FRAMES[0]}))
    assert run.state == "failed" and service["sent"] == 0 and not run.needs_reconciliation()


def test_queued_cancel_and_pause_leave_other_episode_running(service):
    api = ApiServer()
    with local_model_slot():
        ids = [start(api, {**sample(board), "target": FRAMES[0]}) for board in ("aaa", "bbb", "ccc")]
        wait_for(lambda: all(api.runs.get(r).receipts.get(FRAMES[0], {}).get("phase") == "waiting" for r in ids))
        for rid, action in zip(ids, ("cancel", "pause")):
            assert api.route("POST", f"/v1/tasks/{rid}/{action}", {})[0] == 200
        wait_for(lambda: task(api, ids[1]).get("paused"))
        assert settle(api, ids[0]).state != "succeeded"
        assert service["sent"] == 0
    try:
        assert settle(api, ids[2]).state == "succeeded"
        assert service["sent"] == 1
    finally:
        api.route("POST", f"/v1/tasks/{ids[1]}/resume", {})
    assert settle(api, ids[1]).state == "succeeded" and service["sent"] == 2


@pytest.mark.parametrize("report", [{}, {"verdict": "pass", "error": "timeout"}, {"verdict": "unknown"},
                                   {"effectiveVerdict": "pass", "visualSampleCount": 0, "mediaJudgment": "unverified"}])
def test_unavailable_review_never_means_verified(report):
    step = {"id": "review", "title": "审片", "artifact": "review.verdict"}
    run = Run(run_id="sample", kind="engine-workflow", state="succeeded",
              director_task={"steps": [step], "planHash": "same", "proposalId": "p"},
              result={"planHash": "same", "nodes": {
                  "review": {"type": "review.verdict", "status": "ready", "value": report}}})
    result = task_snapshot(run, None)
    assert result["state"] == "unverified" and result["steps"][0]["verdict"] is None


def test_88api_recovered_video_resumes_without_second_bill(setup, monkeypatch):
    from little_crew.runtime import video_88api
    api, body, requests = setup
    failed = settle(api, start(api, body))
    assert failed.state == "failed"
    failed.director_task = {"proposalId": "p", "planHash": body["confirmedHash"],
                            "steps": [{"id": TARGET, "title": "视频", "artifact": "shot.video"}]}
    api.runs.touch(failed)
    monkeypatch.setattr(video_88api, "_download", lambda url, dst: dst.write_bytes(b"original"))
    api = ApiServer()
    route = f"/v1/tasks/{failed.run_id}/retrieve"
    code, payload = api.route("POST", route, {"nodeId": TARGET})
    assert code == 202
    retrieved = settle(api, payload["runId"])
    assert retrieved.result["versionSaved"]
    api = ApiServer()
    assert "已取回" in api.director.task(failed.run_id)["diagnosis"]["headline"]
    resumed = settle(api, start(api, {**body, "recoverFrom": failed.run_id}))
    assert api.director.task(failed.run_id)["continuedBy"] == resumed.run_id
    assert resumed.state == "succeeded", resumed.error
    video = resumed.result["nodes"][TARGET]
    assert video["cacheHit"] and video["value"]["video"] == retrieved.result["media"]
    assert [p for p, post in requests if post] == ["/v1/videos"]


@pytest.mark.parametrize("retake", [True, False])
def test_stale_or_damaged_recovery_never_replaces_newer_work(service, tmp_path, retake):
    body = {**sample(), "target": FRAMES[0]}
    api = ApiServer()
    service["fail"] = True
    failed = settle(api, start(api, body))
    service["fail"] = False
    url = f"/v1/tasks/{failed.run_id}/retrieve"
    retrieved = settle(api, api.route("POST", url, {"nodeId": FRAMES[0]})[1]["runId"])
    if retake:
        later = settle(api, start(api, {**body, "force": True}))
        assert later.state == "succeeded"
    else:
        path = tmp_path / "outputs/_workflow_media" / retrieved.result["media"].split("/")[-1]
        path.write_bytes(b"changed fixture")
    code, reply = api.route("POST", "/v1/engine-workflow", {**body, "recoverFrom": failed.run_id})
    assert code == (409 if retake else 400), reply
    assert service["sent"] == (2 if retake else 1)


@pytest.mark.parametrize("raced", [False, True])
def test_cancel_confirmed_only_when_removed_from_provider_queue(local, monkeypatch, tmp_path, raced):
    from little_crew.runtime.model_gateway import job_scope
    writes = []
    snapshots = []

    def request(base, path, body=None):
        if body:
            writes.append((path, body))
            return {}
        if path == "/history/mine":
            return {}
        assert path == "/queue"
        return {"queue_pending": [] if writes else [[0, "mine"]],
                "queue_running": [[1, "mine" if raced and writes else "other"]]}

    monkeypatch.setattr(comfy_jobs, "_request", request)
    with job_scope("node", lambda key, entry: snapshots.append(entry), boundary=lambda _: False):
        comfy_jobs.gateway.begin_local(comfy_plugin.PROTOCOL, "ComfyUI", "test", tmp_path)
        with pytest.raises(comfy_jobs.ProcessCancelled):
            comfy_jobs._wait("local", "mine", "test", tmp_path, cancel_pending=True)
    assert writes == [("/queue", {"delete": ["mine"]})]
    assert snapshots[-1]["phase"] == ("polling" if raced else "cancelled")


def test_pause_after_submission_yields_device_to_other_episode(service, monkeypatch):
    entered, release = threading.Event(), threading.Event()
    original = comfy_jobs._request
    api = ApiServer()

    def send(base, path, *args, **kwargs):
        if path.startswith("/history/") and not entered.is_set():
            reply = original(base, path, *args, **kwargs)
            entered.set()
            assert release.wait(6)
            return reply
        return original(base, path, *args, **kwargs)

    monkeypatch.setattr(comfy_jobs, "_request", send)
    rid = start(api, {**sample("alpha"), "target": FRAMES[0]})
    try:
        assert entered.wait(6)
        assert api.route("POST", f"/v1/tasks/{rid}/pause", {})[0] == 200
        release.set()
        wait_for(lambda: task(api, rid).get("paused"))
        other = settle(api, start(api, {**sample("beta"), "target": FRAMES[0]}))
        assert other.state == "succeeded" and task(api, rid)["paused"]
    finally:
        release.set()
        api.route("POST", f"/v1/tasks/{rid}/resume", {})
    assert settle(api, rid).state == "succeeded" and service["sent"] == 2


def test_visual_timeout_mid_three_shot_review_keeps_images(monkeypatch, tmp_path):
    from PIL import Image
    from little_crew.runtime.engine_canvas import engine_workflow
    from little_crew.runtime.node_workflow import execute_node_workflow

    calls = []

    class Vision:
        configured = True

        def __init__(self, model):
            self.model = model

        def chat_image(self, prompt, image_b64, **kwargs):
            calls.append(kwargs["what"])
            if len(calls) == 2:
                raise TimeoutError("simulated review timeout")
            return '{"verdict":"pass","findings":[]}'

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    audit = "review.verdict:manual-audit"
    additions = [{"id": "audit", "artifact": "review.verdict", "position": {"x": 500, "y": 0}}]
    links, edits = [], {}
    for i in range(3):
        key = f"shot.image:manual-still{i}"
        name = f"{i + 1:032x}.png"
        Image.new("RGB", (64, 64), (100, 100, 120 + i)).save(tmp_path / name)
        additions.append({"id": f"still{i}", "artifact": "shot.image", "freeCreation": True,
                          "position": {"x": 0, "y": i * 500}})
        links.append({"from": key, "to": audit})
        edits[key] = {"referenceImage": name, "adoptReference": True}
    request = {"manual": True, "additions": additions, "links": links}
    plan, workflow = engine_workflow({"plan": request, "confirmedHash": build_engine_plan(request)["hash"],
                                      "confirmModelUse": True, "edits": edits})
    records = execute_node_workflow(workflow, media_root=tmp_path, allow_vision=True)["nodes"]
    assert len(calls) == 2, records
    assert records[audit]["status"] == "failed" and "value" not in records[audit]
    assert all(records[k]["status"] == "ready" for k in edits)
    task = {"proposalId": "p", "planHash": plan["hash"],
            "steps": [{"id": audit, "title": "审片", "artifact": "review.verdict"}]}
    run = Run(run_id="timeout", kind="engine-workflow", state="failed", director_task=task,
              result={"planHash": plan["hash"], "nodes": records})
    assert task_snapshot(run, None)["steps"][0]["verdict"] is None
