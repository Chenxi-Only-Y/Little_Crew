"""Checks for interrupted runs, complete backups and their normal API entry points."""
import json
import sqlite3
import time
from pathlib import Path
from urllib.request import Request, urlopen

from little_crew.api.server import ApiServer, serve
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow import execute_node_workflow
from little_crew.runtime.run_registry import RunState
from little_crew.runtime.workspace_backup import restore_archive


def test_resume_reuses_durable_nodes_and_rejects_stale_or_repeated_dispatch(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    api = ApiServer()
    request = {"script": "[场1] 站台\n@林夏 停下等车。", "products": ["script.final"]}
    plan = build_engine_plan(request)
    target = "script.final:E01"
    body = {"plan": request, "confirmedHash": plan["hash"], "boardId": "recovery-test", "target": target, "force": True}

    def dispatch(server, data):
        code, response = server.route("POST", "/v1/engine-workflow", data)
        assert code == 202, response
        run = server.runs.get(response["runId"])
        deadline = time.monotonic() + 7
        while run.state not in RunState.TERMINAL:
            assert time.monotonic() < deadline
            time.sleep(.02)
        assert run.state == RunState.SUCCEEDED, run.as_dict()
        return run

    first = dispatch(api, body)
    first.state = RunState.RUNNING
    first.active_node_ids = (target,)
    api.runs.touch(first)
    restarted = ApiServer()
    old = restarted.runs.get(first.run_id)
    assert old.state == RunState.INTERRUPTED
    assert old.as_dict()["recovery"]["inFlight"] == [target]
    assert "signature" not in old.as_dict()["recovery"]
    resume = {**body, "recoverFrom": first.run_id}
    response, _ = restarted.route("POST", "/v1/engine-workflow", {**resume, "boardId": "different-canvas"})
    assert response == 400
    second = dispatch(restarted, resume)
    assert second.result["nodes"][target]["cacheHit"]
    assert restarted.route("POST", "/v1/engine-workflow", resume)[0] == 409


def test_download_and_restore_archive_preserves_media_assets_and_sqlite(tmp_path, monkeypatch):
    outputs, state, series = (tmp_path / name for name in ("outputs", "runs", "series"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(outputs))
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(state))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT", str(series))
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)
    sources = {outputs / "_workflow_media/frame.png": b"test media",
               outputs / "_engine_cache/content.json": b"{}",
               series / "frontend-series/series-id/assets.json": b"test asset index"}
    for path, value in sources.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)
    (outputs / "_workflow_media/personal.env").write_text("test-credential", encoding="utf-8")
    api = ApiServer()
    run = api.runs.create("test", workdir=outputs / "_engine_cache")
    run.state = RunState.SUCCEEDED
    api.runs.touch(run)
    journal = api.director_sessions.journal
    with journal.connect(write=True) as db:
        db.execute("INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?)", ("id", "series", "E01", "propose", "v1", "{}"))

    server = serve(port=0, api=api)
    try:
        origin = f"http://127.0.0.1:{server.server_port}"
        req = Request(origin + "/v1/settings/workspace-archive", method="POST",
                      data=b'{"version":1,"projects":[],"boards":{}}',
                      headers={"Content-Type": "application/json", "X-Little-Crew-Settings": "1", "Origin": origin})
        with urlopen(req, timeout=5) as result:
            assert result.status == 201
            url = origin + json.load(result)["download"]
        archive = tmp_path / "workspace.zip"
        with urlopen(url, timeout=5) as result:
            archive.write_bytes(result.read())
    finally:
        server.shutdown()
        server.server_close()

    restored = tmp_path / "restored"
    restore_archive(archive, restored)
    assert (restored / "outputs/_workflow_media/frame.png").read_bytes() == b"test media"
    assert not (restored / "outputs/_workflow_media/personal.env").exists()
    assert (restored / "outputs/frontend-series/series-id/assets.json").read_bytes() == b"test asset index"
    assert json.loads((restored / "workspace.json").read_text(encoding="utf-8"))["version"] == 1
    with sqlite3.connect(restored / "outputs/.api-runs/runs.sqlite3") as db:
        snapshot = json.loads(db.execute("SELECT snapshot FROM runs").fetchone()[0])
        assert Path(snapshot["_workdir"]) == restored / "outputs/_engine_cache"
    with sqlite3.connect(restored / "outputs/.api-runs/director-sessions.sqlite3") as db:
        assert db.execute("SELECT id FROM sessions").fetchone() == ("id",)


def test_fixed_shot_plan_reuses_declared_prop_across_episodes(tmp_path):
    from PIL import Image

    fixture = tmp_path / "bell.png"
    Image.new("RGB", (64, 64), "brown").save(fixture)
    media = tmp_path / "media"
    media.mkdir()
    calls = []

    def render(request):
        calls.append(request)
        return fixture

    images = []
    for episode in ("E01", "E02"):
        request = {"script": "[场1] 邮局\n[道具] 黄铜铃\n@林夏 轻轻摇动黄铜铃。",
                   "episodeId": episode, "shotCount": 2, "products": ["prop.image"]}
        plan = build_engine_plan(request)
        target = f"prop.image:{episode}"
        _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "target": target})
        node = execute_node_workflow(workflow, media_root=media, render_image=render,
                                     series_dir=tmp_path / "series", cache_dir=tmp_path / "cache")["nodes"][target]
        assert node["status"] == "ready", node
        assert node["value"]["prop"]["name"] == "黄铜铃"
        images.append(node["value"]["image"])
    assert images[0] == images[1]
    assert len(calls) == 1
