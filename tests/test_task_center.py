"""Offline acceptance for task indexing, receipts, pause and retrieval without another generation."""
import json
from pathlib import Path
import threading
import time

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import video_88api as relay
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.run_registry import RunState

TARGET = "shot.video:manual-video"


def settle(api, rid):
    run = api.runs.get(rid)
    deadline = time.monotonic() + 8
    while run.state not in RunState.TERMINAL:
        assert time.monotonic() < deadline
        time.sleep(.01)
    return run


@pytest.fixture
def setup(tmp_path, monkeypatch):
    for name, path in (("OUT_ROOT", "outputs"), ("RUNS_DIR", "runs"), ("PROVIDERS_FILE", "providers.json")):
        monkeypatch.setenv("LITTLE_CREW_" + name, str(tmp_path / path))
    api = ApiServer()
    model = "doubao-seedance-2.0"
    provider = {"id": "88api", "displayName": "88api", "baseUrl": "https://api.88api.ai/v1",
                "protocol": "openai.chat", "apiKeyEnv": "TEST_88API_API_KEY", "models": [
                    {"id": model, "task": "video.t2v", "capability": {"video_modes": ["video.i2v"]}}]}
    status, response = api.route("POST", "/v1/providers", {"provider": provider})
    assert status == 200, response
    monkeypatch.setenv("TEST_88API_API_KEY", "test-task-only-credential")
    request = {"manual": True, "additions": [
        {"artifact": "shot.video", "id": "video", "position": {"x": 0, "y": 0}, "shotNumber": 1}]}
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": TARGET,
            "boardId": "board01", "confirmModelUse": True, "edits": {
                TARGET: {"videoModel": "registry-video:" + model, "sourceText": "雨中跟拍", "inputMode": "manual"}}}
    calls = []

    def request_fixture(origin, path, key, body=None):
        calls.append((path, body is not None))
        if path == "/v1/videos":
            return {"id": "provider-original-7"}
        assert path == "/v1/videos/provider-original-7" and body is None
        return {"status": "completed", "url": "https://assets.88api.ai/media/example.mp4?token=test-private-url"}

    def fail(url, dst):
        raise relay._TransferFailed("fixture")

    monkeypatch.setattr(relay, "_json_request", request_fixture)
    monkeypatch.setattr(relay, "_wait", lambda _: None)
    monkeypatch.setattr(relay, "_download", fail)
    monkeypatch.setattr(relay, "ffmpeg_run", lambda exe, args: Path(args[-1]).write_bytes(b"video-fixture"))
    monkeypatch.setattr("little_crew.runtime.task_center.find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr("little_crew.runtime.node_workflow.find_ffmpeg", lambda: "ffmpeg")
    return api, body, calls


def start(api, body):
    code, payload = api.route("POST", "/v1/engine-workflow", body)
    assert code == 202, payload
    return payload["runId"]


def test_retrieve_after_restart_writes_version_without_resubmission(setup, monkeypatch, tmp_path):
    api, body, calls = setup
    rid = start(api, body)
    failed = settle(api, rid)
    assert failed.state == "failed", failed.as_dict()
    api = ApiServer()
    code, result = api.route("GET", "/v1/tasks", {"group": 2})
    assert code == 200
    row = result["tasks"][0]
    assert row["runId"] == rid and row["total"] == 1 and row["ready"] == 0
    assert row["jobs"][0]["taskId"] == "provider-original-7"
    assert row["jobs"][0]["canRetrieve"] and row["jobs"][0]["phase"] == "downloading"
    raw = json.dumps(result, ensure_ascii=False)
    for secret in ("test-task-only-credential", "test-private-url", "雨中跟拍", "binding", "pending"):
        assert secret not in raw
    url = f"/v1/tasks/{rid}/retrieve"
    for bad in ({"nodeId": TARGET, "taskId": "forged"}, {"nodeId": "other"}, {}):
        assert api.route("POST", url, bad)[0] in (400, 404)
    monkeypatch.setattr(relay, "_download", lambda url, dst: dst.write_bytes(b"original"))
    code, new = api.route("POST", url, {"nodeId": TARGET})
    assert code == 202
    assert api.route("POST", url, {"nodeId": TARGET})[1]["runId"] == new["runId"]
    recovered = settle(api, new["runId"])
    assert recovered.state == "succeeded", recovered.as_dict()
    assert recovered.result["versionSaved"]
    assert recovered.result["media"].startswith("/v1/workflow-media/")
    assert api.runs.get(rid).state == "failed"
    from little_crew.runtime import media_history
    cache = tmp_path / "outputs/_engine_cache"
    node = {"id": TARGET, "output": "shot.video"}
    versions = media_history.history(cache, failed.workflow_board, node)
    assert versions["total"] == 1
    saved = media_history.read(cache, tmp_path / "outputs/_workflow_media", failed.workflow_board, node,
                               versions["versions"][0]["id"])
    assert saved["value"]["video"] == recovered.result["media"]
    assert [p for p, post in calls if post] == ["/v1/videos"]
    code, page = api.route("GET", "/v1/tasks", {"limit": 1, "offset": 1})
    assert page["tasks"][0]["jobs"][0]["media"] == recovered.result["media"]
    assert not page["tasks"][0]["jobs"][0]["canRetrieve"]


def test_changed_account_and_unknown_receipt_never_resubmit(setup, monkeypatch):
    api, body, calls = setup
    rid = start(api, body)
    run = settle(api, rid)
    assert run.receipts[TARGET]["phase"] == "downloading"
    before = list(calls)
    monkeypatch.setenv("TEST_88API_API_KEY", "other-account")
    _, resumed = api.route("POST", f"/v1/tasks/{rid}/retrieve", {"nodeId": TARGET})
    assert "已变更" in settle(api, resumed["runId"]).error
    assert calls == before
    run.receipts[TARGET] = {"phase": "unverified"}
    assert api.route("POST", f"/v1/tasks/{rid}/retrieve", {"nodeId": TARGET})[0] == 409
    assert calls == before


def test_task_controls_park_video_worker_and_cancel_without_new_poll(setup, monkeypatch):
    api, body, calls = setup
    polling, release = threading.Event(), threading.Event()

    def wait(_):
        polling.set()
        release.wait(5)

    monkeypatch.setattr(relay, "_wait", wait)
    rid = start(api, body)
    assert polling.wait(5)
    url = f"/v1/tasks/{rid}/"
    assert api.route("POST", url + "pause", {})[0] == 200
    release.set()
    deadline = time.monotonic() + 5
    while not api.route("GET", "/v1/tasks", {"group": 1})[1]["tasks"][0]["paused"]:
        assert time.monotonic() < deadline
        time.sleep(.01)
    assert api.route("POST", url + "cancel", {})[0] == 200
    run = settle(api, rid)
    assert run.state == RunState.INTERRUPTED
    assert calls == [("/v1/videos", True)]
    assert api.route("POST", url + "resume", {})[0] == 409
    assert api.route("POST", "/v1/engine-workflow", {**body, "recoverFrom": rid})[0] == 400
    assert api.route("GET", "/v1/tasks", {"group": 2})[1]["tasks"][0]["jobs"][0]["canRetrieve"]


def test_invalid_task_paging_and_legacy_records(setup):
    api, _, _ = setup
    for param in ({"limit": 0}, {"offset": -1}, {"group": True}, {"group": 3}):
        assert api.route("GET", "/v1/tasks", param)[0] == 400
    old = api.runs.create("episode", episode_id="E02")
    old.state = RunState.UNKNOWN
    api.runs.touch(old)
    row = ApiServer().route("GET", "/v1/tasks", {})[1]["tasks"][0]
    assert row["state"] == "unknown" and not row["canControl"] and not row["jobs"]


def test_task_actions_require_workspace_header(setup, monkeypatch):
    from urllib.error import HTTPError
    from urllib.request import Request, urlopen
    from little_crew.api.server import serve

    api, _, _ = setup
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)
    run = api.runs.create("engine-workflow")
    control = {"state": "running"}
    api.engine_workflows.controls[run.run_id] = threading.Condition(), control
    server = serve(port=0, api=api)
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        url = base + "/v1/tasks"
        headers = {"Content-Type": "application/json", "Origin": base}
        pause = url + "/" + run.run_id + "/pause"
        with pytest.raises(HTTPError) as failure:
            urlopen(Request(pause, data=b"{}", headers=headers), timeout=4)
        assert failure.value.code == 403 and control["state"] == "running"
        headers["X-Little-Crew-Workspace"] = "1"
        with urlopen(Request(pause, data=b"{}", headers=headers), timeout=4) as response:
            assert response.status == 200 and json.load(response)["state"] == "paused"
        with urlopen(url + "?group=1&limit=1&offset=0", timeout=4) as response:
            row = json.load(response)["tasks"][0]
            assert row["pauseRequested"] and not row["paused"]
        with urlopen(Request(url + "/" + run.run_id + "/resume", data=b"{}", headers=headers), timeout=4) as response:
            assert json.load(response)["state"] == "running"
    finally:
        server.shutdown()
        server.server_close()


def test_cancel_while_waiting_for_another_episodes_local_model():
    from concurrent.futures import ThreadPoolExecutor
    from little_crew.runtime.model_gateway import job_scope
    from little_crew.models.concurrency import local_model_slot
    from little_crew.runtime.process_runner import ProcessCancelled

    waiting = threading.Event()
    cancel = threading.Event()

    def boundary(_):
        waiting.set()
        return not cancel.is_set()

    def worker():
        with job_scope("node", boundary=boundary), local_model_slot():
            pytest.fail("cancelled job entered model slot")

    with ThreadPoolExecutor(max_workers=1) as pool, local_model_slot():
        future = pool.submit(worker)
        assert waiting.wait(2)
        cancel.set()
        with pytest.raises(ProcessCancelled):
            future.result(timeout=2)


def test_retry_failure_binds_plan_and_canvas_only_once(setup):
    api, _, calls = setup
    request = {"script": "[场1] 站台\n@林夏 停下等车。", "products": ["script.final"]}
    plan = build_engine_plan(request)
    target = "script.final:E01"
    body = {"plan": request, "confirmedHash": plan["hash"], "boardId": "retry-test", "target": target, "force": True}
    original = settle(api, start(api, body))
    assert original.state == RunState.SUCCEEDED
    original.state = RunState.FAILED
    api.runs.touch(original)
    row = api.route("GET", "/v1/tasks", {"group": 2})[1]["tasks"][0]
    assert row["recovery"] == {"planHash": plan["hash"], "scope": {"target": target, "force": True}}
    retry = {**body, "recoverFrom": original.run_id}
    for change in ({"boardId": "another"}, {"force": False}, {"confirmedHash": "outdated"}):
        assert api.route("POST", "/v1/engine-workflow", {**retry, **change})[0] == 400
    resumed = settle(api, start(api, retry))
    assert resumed.state == RunState.SUCCEEDED and resumed.result["nodes"][target]["cacheHit"]
    assert api.route("POST", "/v1/engine-workflow", retry)[0] == 409
    assert "recovery" not in api.route("GET", "/v1/tasks", {"group": 2})[1]["tasks"][0]
    assert not calls


def test_pending_jobs_are_scoped_by_canvas(setup):
    api, body, calls = setup
    a = settle(api, start(api, body))
    b = settle(api, start(api, {**body, "boardId": "board02"}))
    retry = settle(api, start(api, body))
    assert a.receipts[TARGET]["pending"] != b.receipts[TARGET]["pending"]
    assert a.receipts[TARGET]["pending"] == retry.receipts[TARGET]["pending"]
    assert [p for p, post in calls if post] == ["/v1/videos", "/v1/videos"]


def test_interrupted_submit_is_never_silently_reissued(setup, monkeypatch):
    api, body, calls = setup

    def timeout(*args):
        calls.append(args[1])
        raise TimeoutError("reply lost")

    monkeypatch.setattr(relay, "_json_request", timeout)
    for _ in range(2):
        run = settle(api, start(api, body))
        assert run.state == RunState.FAILED and run.needs_reconciliation()
        row = api.route("GET", "/v1/tasks", {})[1]["tasks"][0]
        assert row["jobs"][0]["phase"] == "unverified"
        assert not row["jobs"][0]["canRetrieve"] and "recovery" not in row
    assert calls == ["/v1/videos"]


def test_selected_batch_reserves_only_the_selected_branches(setup, monkeypatch):
    from little_crew.runtime import node_workflow

    api, _, calls = setup
    plan = {"manual": True, "additions": [
        {"id": name, "artifact": "script.draft", "position": {"x": i * 300, "y": 0}}
        for i, name in enumerate("abc")]}
    a, b, c = ("script.draft:manual-" + name for name in "abc")
    body = {"plan": plan, "confirmedHash": build_engine_plan(plan)["hash"], "boardId": "batch"}
    release = threading.Event()
    started = {a: threading.Event(), c: threading.Event()}

    def hold(workflow, **kwargs):
        keys = {node["id"] for node in workflow["nodes"]}
        assert keys in ({a, b}, {a, b, c})
        started[workflow["target"] or a].set()
        assert release.wait(5)
        return {"ok": True, "nodes": {}}

    monkeypatch.setattr(node_workflow, "execute_node_workflow", hold)
    for bad in ([], None, "abc", [None], ["nonexistent"]):
        assert api.route("POST", "/v1/engine-workflow", {**body, "onlyTargets": bad})[0] == 400
    assert not api.runs.all()
    try:
        status, issued = api.route("POST", "/v1/engine-workflow", {**body, "onlyTargets": [b, a, b]})
        assert status == 202 and started[a].wait(3), issued
        assert set(issued["nodeScope"]["writes"]) == {a, b}
        first = api.runs.get(issued["runId"])
        assert first.recovery["scope"] == {"onlyTargets": [a, b]}
        assert api.route("POST", "/v1/engine-workflow", {**body, "target": a})[0] == 409
        second = start(api, {**body, "target": c})
        assert started[c].wait(3)
    finally:
        release.set()
    assert settle(api, first.run_id).state == settle(api, second).state == RunState.SUCCEEDED
    assert not calls


@pytest.mark.requires_ffmpeg
def test_local_h3_real_transcode_recovery(setup, monkeypatch, tmp_path):
    import io
    import subprocess
    from PIL import Image
    from little_crew.runtime import video_operator, video_h3_jobs as h3
    from little_crew.runtime.video import find_ffmpeg

    exe = find_ffmpeg()
    if not exe:
        pytest.skip("needs FFmpeg")
    api, body, remote_calls = setup
    media = tmp_path / "outputs/_workflow_media"
    media.mkdir(parents=True, exist_ok=True)
    image = media / ("d" * 32 + ".png")
    Image.new("RGB", (96, 64), "purple").save(image)
    clip = tmp_path / "sample.mp4"
    subprocess.run([exe, "-loglevel", "error", "-f", "lavfi", "-i", "color=c=purple:s=96x64:d=0.4",
                    "-c:v", "libx264", str(clip)], check=True)
    origin = "http://127.0.0.1:18011"
    monkeypatch.setenv("LITTLE_CREW_H3_URL", origin)
    monkeypatch.setattr("little_crew.runtime.h3_video.h3_backend", lambda: object())
    monkeypatch.setattr("little_crew.runtime.task_center.find_ffmpeg", lambda: exe)
    monkeypatch.setattr("little_crew.runtime.node_workflow.find_ffmpeg", lambda: exe)
    monkeypatch.setattr(video_operator, "_h3_ready", lambda: True)
    body["edits"][TARGET].update(videoModel="h3", referenceImage=image.name)
    requests = []
    reachable = False

    def channel(request, timeout):
        url = request if isinstance(request, str) else request.full_url
        method = "GET" if isinstance(request, str) else request.get_method()
        requests.append((method, url))
        if method == "POST":
            return io.BytesIO(b'{"job_id":"local-job-45"}')
        if url == origin + "/v1/videos/generations/local-job-45":
            return io.BytesIO(b'{"status":"done","output":[{"url":"/out/video.mp4"}]}')
        assert url == origin + "/out/video.mp4"
        if not reachable:
            raise TimeoutError("offline")
        response = io.BytesIO(clip.read_bytes())
        response.headers = {"Content-Length": str(clip.stat().st_size)}
        return response

    monkeypatch.setattr(h3, "_open", channel)
    first = settle(api, start(api, body))
    assert first.state == "failed" and TARGET in first.receipts, first.as_dict()
    assert first.receipts[TARGET]["phase"] == "downloading", first.as_dict()
    api = ApiServer()
    row = api.route("GET", "/v1/tasks", {})[1]["tasks"][0]
    assert row["jobs"][0]["canRetrieve"] and row["jobs"][0]["taskId"] == "local-job-45"
    assert "recovery" not in row and origin not in json.dumps(row)
    url = "/v1/tasks/" + first.run_id + "/retrieve"
    monkeypatch.setenv("LITTLE_CREW_H3_URL", "http://127.0.0.1:19011")
    failed = settle(api, api.route("POST", url, {"nodeId": TARGET})[1]["runId"])
    assert failed.state == "failed" and len(requests) == 3
    monkeypatch.setenv("LITTLE_CREW_H3_URL", origin)
    reachable = True
    recovered = settle(api, api.route("POST", url, {"nodeId": TARGET})[1]["runId"])
    assert recovered.state == "succeeded" and recovered.result["versionSaved"], recovered.as_dict()
    assert (media / Path(recovered.result["media"]).name).stat().st_size > 0
    assert [method for method, _ in requests] == ["POST", "GET", "GET", "GET", "GET"]
    assert not remote_calls and not list((media / "_h3_jobs").glob("*.txt"))


@pytest.mark.parametrize("output", ["https://example.invalid/a.mp4", "//localhost:80/secret", "file:///video.mp4"])
def test_local_h3_rejects_other_media_origins(tmp_path, monkeypatch, output):
    import io
    from little_crew.runtime import video_h3_jobs as jobs

    calls = []

    def channel(request, timeout):
        calls.append(request)
        return io.BytesIO(json.dumps({"status": "succeeded", "url": output}).encode())

    monkeypatch.setattr(jobs, "_open", channel)
    with pytest.raises(ValueError, match="与原服务不一致"):
        jobs.fetch_native("http://localhost:8844", "job", tmp_path / "out.mp4", 4, 5, None)
    assert len(calls) == 1


def test_director_receipt_prioritizes_original_job(setup):
    from little_crew.runtime.director_task import task_snapshot

    api, body, _ = setup
    run = settle(api, start(api, body))
    run.director_task = {"proposalId": "p", "planHash": body["confirmedHash"],
                         "steps": [{"id": TARGET, "artifact": "shot.video", "title": "镜头视频"}]}
    snapshot = task_snapshot(run, None)
    assert snapshot["checkOriginal"] and snapshot["diagnosis"]["kind"] == "check_original"
    assert snapshot["diagnosis"]["quickRerunNodeId"] is None
    api.runs.create("episode")
    code, page = api.route("GET", "/v1/tasks/" + run.run_id, {})
    assert code == 200 and [x["runId"] for x in page["tasks"]] == [run.run_id]
    assert page["tasks"][0]["jobs"][0]["canRetrieve"]
