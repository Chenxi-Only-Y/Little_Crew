"""Local plugin lifecycle, canvas dispatch and restart recovery. No real service traffic."""
import base64
import json
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

from PIL import Image
import pytest

from little_crew.api import settings, local_services
from little_crew.api.server import ApiServer
from little_crew.runtime import comfy_jobs as jobs, comfy_plugin as plugin
from little_crew.runtime.engine_canvas import build_engine_plan
from test_task_center import start, settle
from test_director_routing import board, replay, apply

URL = "/v1/settings/comfy-plugin"
KEY = "shot.image:manual-sample"


@pytest.fixture
def local(tmp_path, monkeypatch):
    for key, value in (("OUT_ROOT", "outputs"), ("RUNS_DIR", "runs"), ("PROVIDERS_FILE", "providers.json")):
        monkeypatch.setenv("LITTLE_CREW_" + key, str(tmp_path / value))
    monkeypatch.setattr(plugin, "env_path", lambda: tmp_path / "env")
    monkeypatch.setenv("COMFYUI_ENDPOINT", "http://127.0.0.1:51234")
    monkeypatch.setenv("COMFYUI_HOME", str(tmp_path))
    data = plugin.package(Path(__file__).parents[1] / "tools/desktop/comfy-workflow.json")
    return {"action": "enable", "package": base64.b64encode(data).decode()}


def test_local_app_detection_is_separate_from_plugin_installation(local, monkeypatch):
    api = ApiServer()
    monkeypatch.setattr(settings, "can_launch", lambda key, program: key == plugin.KEY)
    status = api.route("GET", URL, {})[1]
    assert status["programAvailable"] and not status["installed"] and not status["enabled"]
    monkeypatch.setattr(settings, "can_launch", lambda *_: False)
    status = api.route("POST", URL, local)[1]
    assert not status["programAvailable"] and status["installed"] and status["enabled"]


def test_lifecycle(local):
    api = ApiServer()
    assert not api.route("GET", URL, {})[1]["installed"]
    with pytest.raises(ValueError):
        plugin.configure(dict(local, package="Zg=="))
    assert api.route("POST", URL, local)[1]["enabled"]
    with plugin.workflow():
        with pytest.raises(ValueError):
            plugin.configure({"action": "disable"})
    assert not api.route("POST", URL, {"action": "disable"})[1]["enabled"]
    assert plugin.configure({"action": "enable"})["enabled"]
    (plugin._home() / plugin.NAME).write_bytes(b"bad")
    assert not plugin.enabled()
    assert not plugin.configure({"action": "uninstall"})["installed"]


def test_only_idle_owned_service_may_stop(local, monkeypatch):
    calls = []
    monkeypatch.setattr(local_services, "stop", calls.append)
    monkeypatch.setattr(settings, "running_service", lambda _: None)
    with pytest.raises(ValueError):
        settings.comfy_settings({"action": "stop"})
    service = SimpleNamespace(process=SimpleNamespace(poll=lambda: None), address=plugin.endpoint())
    monkeypatch.setattr(settings, "running_service", lambda _: service)
    monkeypatch.setattr(jobs, "_request", lambda *_: {"queue_running": [[1, "external"]], "queue_pending": []})
    with pytest.raises(ValueError, match="队列"):
        settings.comfy_settings({"action": "stop"})
    assert not calls
    monkeypatch.setattr(jobs, "_request", lambda *_: {"queue_running": [], "queue_pending": []})
    service.process.poll = lambda: 0 if calls else None
    assert not settings.comfy_settings({"action": "stop"})["managed"]
    assert calls == [plugin.KEY]


def test_existing_service_or_busy_port_never_launches(local, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "_connection", lambda key: (plugin.endpoint(), local_services.Program("D:/mock"), {}))
    monkeypatch.setattr(settings, "_service_rows", lambda: [])
    monkeypatch.setattr(settings, "local_port_free", lambda addr: False)
    monkeypatch.setattr(settings, "launch", lambda *_: pytest.fail("duplicate launch"))
    monkeypatch.setattr(settings, "test_service", lambda _: {"status": "ready"})
    assert settings.start_service(plugin.KEY, tmp_path)["status"] == "ready"
    monkeypatch.setattr(settings, "test_service", lambda _: {"status": "offline"})
    with pytest.raises(ValueError, match="端口"):
        settings.start_service(plugin.KEY, tmp_path)


@pytest.mark.parametrize("queued", [True, False])
def test_cancel_never_interrupts_shared_queue(local, monkeypatch, tmp_path, queued):
    writes = []

    def cancel():
        raise jobs.ProcessCancelled("stop")

    def request(base, path, body=None):
        assert path == "/queue"
        if body is not None:
            writes.append(body)
        return {"queue_pending": [[1, "other"]] + ([[2, "mine"]] if queued else []),
                "queue_running": [[0, "external" if queued else "mine"]]}

    monkeypatch.setattr(jobs.gateway, "checkpoint", cancel)
    monkeypatch.setattr(jobs, "_request", request)
    with pytest.raises(jobs.ProcessCancelled):
        jobs._wait(plugin.endpoint(), "mine", "LittleCrew_test", tmp_path, cancel_pending=True)
    assert writes == ([{"delete": ["mine"]}] if queued else [])


def test_local_only_and_missing_weight(local, monkeypatch):
    plugin.configure(local)
    monkeypatch.setenv("COMFYUI_ENDPOINT", "https://example.org")
    with pytest.raises(ValueError, match="本机"):
        plugin.endpoint()
    monkeypatch.setenv("COMFYUI_ENDPOINT", "http://127.0.0.1:51234")
    monkeypatch.setattr(jobs, "_request", lambda _, p: {p.split("/")[-1]: {"input": {"required": {"ckpt_name": [[]]}}}})
    with pytest.raises(ValueError, match="缺少模型"):
        jobs.probe()


def test_disabled_plugin_does_not_block_an_independent_node(local, monkeypatch):
    monkeypatch.setattr(jobs, "_request", lambda *a, **kw: pytest.fail("unrelated service request"))
    request = {"manual": True, "additions": [
        {"artifact": artifact, "freeCreation": True, "id": uid, "position": {"x": 0, "y": 0}}
        for artifact, uid in [("shot.image", "sample"), ("script.draft", "text")]]}
    target = "script.draft:manual-text"
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": target,
            "edits": {KEY: {"imageService": plugin.CHOICE}, target: {"sourceText": "天亮了"}}}
    api = ApiServer()
    run = settle(api, start(api, body))
    assert run.state == "succeeded", run.as_dict()
    assert run.result["nodes"][target]["status"] == "ready"


def test_director_explicit_comfy_no_cloud(board, local, monkeypatch):
    plugin.configure(local)
    monkeypatch.setattr(board[0].director, "_probe_service", lambda key: key == plugin.KEY)
    args = {"creation": {"output": "image", "prompt": "city"}}
    card = replay(board, monkeypatch, "用 ComfyUI 画一个车站", args)
    plan, change = apply(board, card)
    key = plan["nodes"][0]["id"]
    assert change["edits"][key]["imageService"] == plugin.CHOICE
    board[1].update(request=change["request"], edits=change["edits"])
    card = replay(board, monkeypatch, "用 ComfyUI 运行选中图片", {"action": "run", "nodeId": key}, "run_nodes")
    assert card["kind"] == "proposal", card
    board[1]["edits"][key].pop("imageService")
    blocked = replay(board, monkeypatch, "用 ComfyUI 运行选中图片", {"action": "run", "nodeId": key}, "run_nodes")
    assert blocked["kind"] == "clarification"


@pytest.fixture
def service(local, monkeypatch):
    plugin.configure(local)
    state = {"sent": 0, "fail": False}

    def respond(base, path, body=None, *, png=False):
        assert base == "http://127.0.0.1:51234"
        if path.startswith("/object_info/"):
            return {path.split("/")[-1]: {"input": {"required": {"ckpt_name": [["sd_xl_base_1.0.safetensors"]]}}}}
        if path == "/prompt":
            state["sent"] += 1
            graph = body["prompt"]
            state["prefix"] = graph["7"]["inputs"]["filename_prefix"]
            return {"prompt_id": "local-1"}
        if path == "/history/local-1":
            return {"local-1": {"status": {"completed": True}, "outputs": {"7": {"images": [
                {"type": "output", "filename": state["prefix"] + "_00001_.png"}]}}}}
        assert png and path.startswith("/view?")
        if state["fail"]:
            raise ValueError("fixture connection lost")
        data = BytesIO()
        Image.new("RGB", (64, 64)).save(data, format="PNG")
        return data.getvalue()

    monkeypatch.setattr(jobs, "_request", respond)
    return state


@pytest.mark.parametrize("interrupt", [False, True])
def test_canvas_job_and_recovery(service, interrupt):
    api = ApiServer()
    request = {"manual": True, "additions": [{"artifact": "shot.image", "freeCreation": True,
                  "id": "sample", "position": {"x": 0, "y": 0}}]}
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": KEY,
            "boardId": "board01", "edits": {KEY: {"imageService": plugin.CHOICE, "sourceText": "station at dawn"}}}
    service["fail"] = interrupt
    rid = start(api, body)
    run = settle(api, rid)
    assert service["sent"] == 1, run.as_dict()
    api = ApiServer()
    job = api.route("GET", "/v1/tasks", {})[1]["tasks"][0]["jobs"][0]
    assert job["taskId"] == "local-1" and job["mediaKind"] == "image"
    assert job["canRetrieve"] is interrupt
    if interrupt:
        service["fail"] = False
        url = "/v1/tasks/" + rid + "/retrieve"
        code, reply = api.route("POST", url, {"nodeId": KEY})
        assert code == 202, reply
        recovered = settle(api, reply["runId"])
        assert recovered.state == "succeeded", recovered.as_dict()
        assert recovered.result["versionSaved"]
        assert api.route("POST", url, {"nodeId": KEY})[1]["runId"] == recovered.run_id
        assert service["sent"] == 1
        media = recovered.result["media"]
    else:
        assert run.state == "succeeded", run.as_dict()
        media = run.result["nodes"][KEY]["value"]["image"]
        assert job["media"] == media
    assert media.startswith("/v1/workflow-media/") and media.endswith(".png")
