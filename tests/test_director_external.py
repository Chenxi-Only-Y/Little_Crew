import json
import os
import subprocess

import pytest

from little_crew.api.server import ApiServer, serve


@pytest.fixture
def director_board(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "out"))
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)
    api = ApiServer()
    context = {"request": {"manual": True, "episodeId": "E01"}, "edits": {}, "boardId": "board1"}
    status, session = api.route("POST", "/v1/director/session", {
        "projectId": "project", "episodeId": "E01", "context": context,
    })
    assert status == 201, session
    path = f"/v1/director/{session['id']}"
    status, link = api.route("POST", path + "/external-link", {})
    assert status == 200, link
    return api, path, session, link["token"]


def test_external_director_proposes_in_the_paired_session(director_board):
    api, path, session, token = director_board

    def call(tool, arguments=None, link=token):
        return api.route("POST", "/v1/director/bridge", {"tool": tool, "arguments": arguments or {}, "token": link})

    assert call("read_canvas", link="not-paired")[0] == 403
    status, snapshot = call("read_canvas", {"view": "plan"})
    assert status == 200 and snapshot["episodeId"] == "E01" and snapshot["edges"] == []
    catalog = call("read_canvas", {"view": "catalog", "artifact": "shot.video"})[1]
    assert "videoInput" in catalog["products"]["shot.video"]["controls"]
    assert "shot.image" in catalog["products"]["shot.video"]["optional"]
    assert call("read_canvas", {"view": "focus", "nodeId": "another-board-node"})[0] == 400
    request = {"operations": [{"op": "add", "artifact": "script.draft"}],
               "expectedPlanVersion": snapshot["planVersion"], "idempotencyKey": "external-add"}
    assert call("edit_canvas", {**request, "expectedPlanVersion": "0" * 64})[0] == 409
    assert call("edit_canvas", {**request, "automatic": True})[0] == 400
    status, proposal = call("edit_canvas", request)
    assert status == 200 and proposal["state"] == "pending_confirmation", proposal
    follow_up = proposal["followUp"]
    assert call(follow_up["tool"], follow_up["arguments"])[1]["state"] == "pending"
    assert call("read_events", {"actionId": "not-my-action"})[0] == 400
    assert call("read_canvas")[1]["pending"][0]["actionId"] == proposal["actionId"]
    assert call("edit_canvas", request) == (200, proposal)
    assert call("edit_canvas", {**request, "summary": "改计划"})[0] == 409
    assert call("approve", {"actionId": proposal["actionId"]})[0] == 400
    assert call("read_artifact", {"nodeId": "another-board-node"})[0] == 400
    assert call("control_run", {"action": "cancel", "runId": "abcdef123456",
                                "expectedPlanVersion": session["planVersion"], "idempotencyKey": "foreign-run"})[0] == 400
    state = api.route("GET", path + "/state", {})[1]
    assert state["snapshot"]["nodeCount"] == 0 and len(state["pending"]) == 1
    [card] = state["pending"]
    assert card["origin"] == "external-harness" and not card["autoRun"] and card["id"] == proposal["actionId"]
    assert token not in json.dumps(api.route("GET", path + "/audit", {})[1])
    status, reply = api.route("POST", path + "/confirm", {
        "decision": "approve", "actionId": card["id"], "expectedPlanVersion": session["planVersion"],
        "idempotencyKey": "in-workbench-approval",
    })
    assert status == 200 and reply["op"] == "add", reply
    status, receipt = api.route("POST", path + "/confirm", {
        "decision": "applied", "actionId": card["id"], "idempotencyKey": "canvas-receipt",
        "context": {"request": reply["request"], "edits": reply["edits"], "boardId": "board1"},
    })
    assert status == 200 and receipt["planVersion"] != session["planVersion"], receipt
    assert call("read_events", follow_up["arguments"])[1]["state"] == "applied"
    after = call("read_canvas")[1]
    assert after["nodeCount"] == 1
    [node] = after["plan"]
    assert call("read_artifact", {"nodeId": node["id"]})[1]["status"] == "尚无可验证产物"
    status, run = call("run_nodes", {"action": "run", "nodeId": node["id"],
                                     "expectedPlanVersion": after["planVersion"], "idempotencyKey": "run-from-harness"})
    assert status == 200 and run["state"] == "pending_confirmation", run
    assert not api.runs.all()
    assert any(event["kind"] == "confirmation" for event in call("read_events")[1]["events"])
    assert api.route("POST", path + "/external-link", {"revoke": True}) == (200, {"state": "revoked"})
    assert call("read_canvas")[0] == 403


def test_mcp_stdio_client_round_trips_through_the_local_server(director_board):
    api, path, session, old_token = director_board
    _, paired = api.route("POST", path + "/external-link", {})
    launcher, token = paired["launcher"], paired["token"]
    assert api.route("POST", "/v1/director/bridge", {"tool": "read_canvas", "token": old_token})[0] == 403
    server = serve(port=0, api=api)
    requests = [
        {"method": "initialize", "id": 1, "params": {"protocolVersion": "2026-07-28"}},
        {"method": "notifications/initialized"},
        {"method": "tools/list", "id": 2},
        {"method": "tools/call", "id": 3, "params": {"name": "read_canvas", "arguments": {}}},
        {"method": "prompts/list", "id": 4},
        {"method": "prompts/get", "id": 5, "params": {"name": "director_diagnose", "arguments": {"goal": "第 3 镜"}}},
        {"method": "prompts/get", "id": 6, "params": {"name": "approve"}},
    ]
    try:
        environment = {**os.environ, **launcher["env"], "LITTLE_CREW_DIRECTOR_LINK": token}
        result = subprocess.run(
            [launcher["command"], *launcher["args"], "director-mcp", "--port", str(server.server_port)],
            input="".join(json.dumps({"jsonrpc": "2.0", **request}) + "\n" for request in requests),
            encoding="utf-8", capture_output=True, env=environment, timeout=15, check=True,
        )
    finally:
        server.shutdown()
        server.server_close()
    init, catalog, context, prompts, prompt, invalid = [json.loads(line) for line in result.stdout.splitlines()]
    assert "prompts" in init["result"]["capabilities"]
    assert {item["name"] for item in prompts["result"]["prompts"]} == {"director_handoff", "director_diagnose", "director_plan"}
    assert "第 3 镜" in prompt["result"]["messages"][0]["content"]["text"]
    assert invalid["error"]["code"] == -32602
    assert init["result"]["protocolVersion"] == "2025-11-25"
    assert {tool["name"] for tool in catalog["result"]["tools"]} == {
        "read_canvas", "read_artifact", "search_project", "edit_canvas", "run_nodes", "control_run", "read_events", "read_crew", "crew_comment",
    }
    assert context["result"]["structuredContent"]["planVersion"] == session["planVersion"]
    assert token not in result.stdout and token not in result.stderr


def test_plugin_packages_have_no_grant_or_secret(director_board, monkeypatch, tmp_path):
    from little_crew.runtime import director_plugins

    api, path, _, old = director_board
    home = tmp_path / "导演 插件"
    monkeypatch.setattr(director_plugins, "_root", lambda: home)
    monkeypatch.setenv("LITTLE_CREW_API_TOKEN", "api-secret-for-test")
    def prepare(client, profile="web"):
        return api.route("POST", path + "/external-link", {"action": "prepare", "client": client, "profile": profile})
    for client, expected in [("codex", "codex plugin add little-crew-director@little-crew"),
                             ("antigravity", "agy plugin install"), ("deepseek", "dsh plugin --profile web add"),
                             ("mcp", "mcpServers")]:
        status, result = prepare(client)
        assert status == 200 and expected in result["command"]
        assert prepare(client)[1] == result
        assert old not in str(result) and "api-secret-for-test" not in str(result)
    assert prepare("deepseek", "web;test")[0] == 400
    assert prepare("../invalid")[0] == 400
    assert not (home / "private").exists()
    for item in (home / "packages").rglob("*"):
        if item.is_file():
            text = item.read_text(encoding="utf-8")
            assert old not in text and "api-secret-for-test" not in text and "LITTLE_CREW_DIRECTOR_LINK" not in text
    assert api.route("GET", path + "/state", {})[1]["externalPlugins"] == {}


def test_installed_plugin_switches_without_restarting_and_revokes(director_board, monkeypatch, tmp_path):
    from little_crew.runtime import director_plugins

    api, path, session, legacy = director_board
    for key in ("USERPROFILE", "HOME"):
        monkeypatch.setenv(key, str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_DIRECTOR_LINK", legacy)
    second = api.route("POST", "/v1/director/session", {"projectId": "project", "episodeId": "E02",
                       "context": {"request": {"manual": True, "episodeId": "E02"}, "edits": {}, "boardId": "board2"}})[1]
    path2 = "/v1/director/" + second["id"]
    def link(board, action, client="codex"):
        return api.route("POST", board + "/external-link", {"client": client, "action": action})
    assert link(path, "prepare")[0] == 200
    config = director_plugins._root() / "packages/codex/plugins/little-crew-director/.mcp.json"
    launch = json.loads(config.read_text(encoding="utf-8"))["mcpServers"]["little_crew"]
    server = serve(port=0, api=api)
    try:
        with subprocess.Popen([launch["command"], *launch["args"]], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              encoding="utf-8", env={**os.environ, **launch["env"]}) as proc:
            def rpc(method="tools/call", **params):
                print(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}), file=proc.stdin, flush=True)
                return json.loads(proc.stdout.readline())["result"]
            try:
                rpc("initialize", protocolVersion="2025-11-25")
                assert len(rpc("tools/list")["tools"]) == 9
                assert rpc(name="read_canvas")["isError"]
                assert link(path, "authorize")[0] == 200
                port, token = director_plugins.credentials("codex")
                assert port == server.server_port
                assert rpc(name="read_canvas")["structuredContent"]["episodeId"] == "E01"
                assert link(path, "authorize", "deepseek")[0] == 200
                assert link(path2, "authorize")[0] == 200
                assert link(path, "revoke")[0] == 409
                assert api.route("POST", "/v1/director/bridge", {"tool": "read_canvas", "token": token})[0] == 403
                assert rpc(name="read_events")["isError"]
                assert rpc(name="read_canvas")["structuredContent"]["episodeId"] == "E02"
                assert link(path2, "revoke")[0] == 200
                assert rpc(name="read_canvas")["isError"]
                assert list(api.route("GET", path + "/state", {})[1]["externalPlugins"]) == ["deepseek"]
                assert token not in json.dumps(api.route("GET", path + "/audit", {})[1])
                assert not (director_plugins._root() / "private/codex.json").exists()
            finally:
                proc.stdin.close()
                proc.wait(timeout=10)
    finally:
        server.shutdown()
        server.server_close()


def test_paired_harness_can_control_a_running_task_after_approval(director_board):
    from threading import Condition
    from little_crew.runtime.engine_canvas import digest

    api, path, session, token = director_board
    run = api.runs.create("engine-workflow", workflow_scope=digest([None, session["snapshot"]["planHash"]]))
    flags = {"state": "running"}
    api._engine_controls[run.run_id] = Condition(), flags
    status, reply = api.route("POST", "/v1/director/bridge", {
        "token": token, "tool": "control_run", "arguments": {
            "action": "pause", "runId": run.run_id, "expectedPlanVersion": session["planVersion"],
            "idempotencyKey": "pause-once",
        },
    })
    assert status == 200 and flags["state"] == "running", reply
    status, result = api.route("POST", path + "/confirm", {
        "decision": "approve", "actionId": reply["actionId"], "expectedPlanVersion": session["planVersion"],
        "idempotencyKey": "confirm-pause",
    })
    assert status == 200 and flags["state"] == "paused", result


def test_harness_can_propose_specific_shots_without_running_them(director_board):
    api, path, session, token = director_board

    def propose(first):
        return api.route("POST", "/v1/director/bridge", {
            "token": token, "tool": "edit_canvas", "arguments": {
                "operations": [{"op": "add", "artifact": "shot.video", "shotNumber": first, "count": 2}],
                "expectedPlanVersion": session["planVersion"], "idempotencyKey": "shots",
            },
        })

    assert propose(200)[0] == 400
    status, proposal = propose(199)
    assert status == 200 and proposal["state"] == "pending_confirmation", proposal
    state = api.route("GET", path + "/state", {})[1]
    assert not state["snapshot"]["plan"] and not api.runs.all()
    assert [node["title"] for node in state["pending"][0]["previewNodes"]] == ["镜头视频 · 199", "镜头视频 · 200"]


def test_focus_tracks_effective_edges_and_separate_page_cursors():
    from little_crew.runtime.director_canvas_view import canvas_view, page
    from little_crew.runtime.engine_canvas import build_engine_plan

    request = {"episodeId": "E01", "manual": True, "additions": [
        {"id": "script", "artifact": "script.final", "position": {"x": 0, "y": 0}},
        {"id": "board", "artifact": "shot.list", "position": {"x": 300, "y": 0}},
        {"id": "video", "artifact": "shot.video", "shotNumber": 1, "position": {"x": 600, "y": 0}},
    ]}
    plan = build_engine_plan(request)
    context = {"request": request, "edits": {}}
    script, board, video = [node["id"] for node in plan["nodes"]]
    live = {"nodes": {script: {"status": "ready", "previousPlan": True}}, "runs": []}
    args = {"view": "focus", "nodeId": board}
    focus = canvas_view(context, plan, live, args)
    assert focus["graph"] == "effective" and focus["missingRequired"] == [script]
    assert focus["affectedDownstream"] == [video] and focus["unresolvedUpstream"] == [script]
    context["edits"][board] = {"inputMode": "manual", "sourceText": "站台"}
    manual = canvas_view(context, plan, live, args)
    assert manual["upstreamCount"] == 0 and manual["downstreamCount"] == 1
    rows = [{"id": str(i), "artifact": "shot.image"} for i in range(312)]
    edges = [{"from": "script", "to": item["id"]} for item in rows]
    result = page(rows, edges, offset=300, edgeOffset=205, budget=900)
    assert result["plan"][0]["id"] == "300" and result["edges"][0]["to"] == "205"
    assert result["nextEdgeOffset"] == 205 + len(result["edges"])


def test_external_goal_requires_confirmation_and_is_idempotent(director_board):
    api, path, session, token = director_board
    args = {"creation": {"output": "image", "prompt": "山间车站"},
            "expectedPlanVersion": session["planVersion"], "idempotencyKey": "external-image"}

    def submit(arguments):
        return api.route("POST", "/v1/director/bridge", {"tool": "edit_canvas", "arguments": arguments, "token": token})

    assert submit({**args, "operations": [{"op": "add", "artifact": "script.draft"}]})[0] == 400
    code, proposal = submit(args)
    assert code == 200 and proposal["state"] == "pending_confirmation"
    assert submit(args) == (code, proposal)
    card, = api.route("GET", path + "/state", {})[1]["pending"]
    assert card["diff"][0]["after"] == "图片" and not card["autoRun"]
    assert not api.runs.all()
