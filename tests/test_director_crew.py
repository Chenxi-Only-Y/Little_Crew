import threading
import time
from types import SimpleNamespace
from uuid import uuid4

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import director_dialogue
from little_crew.runtime.engine_canvas import build_engine_plan, digest, workflow_board_identity
from little_crew.runtime.run_registry import Run


A, B = "script.final:manual-a", "shot.list:manual-b"


def context():
    return {"request": {"episodeId": "E01", "manual": True, "additions": [
        {"id": "a", "artifact": "script.final", "position": {"x": 1, "y": 0}},
        {"id": "b", "artifact": "shot.list", "position": {"x": 2, "y": 1}}],
        "links": [{"from": A, "to": B}]}, "boardId": "board1", "edits": {}}


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "out"))
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)
    api = ApiServer()
    code, s = api.route("POST", "/v1/director/session", {
        "projectId": "project", "episodeId": "E01", "context": context()})
    assert code == 201, s
    path = "/v1/director/" + s["id"]
    assert [p["name"] for p in s["crew"]["participants"]] == ["编剧", "分镜师"]
    return api, path, s


def send(board, op, t=None, expected=200, **params):
    api, path, s = board
    data = {"op": op, "expectedPlanVersion": s["planVersion"], "idempotencyKey": uuid4().hex, **params}
    if t:
        data.update(threadId=t["id"], revision=t["revision"])
    status, out = api.route("POST", path + "/crew", data)
    assert status == expected, out
    if status == 200:
        return out["threads"][0]


def ask(board):
    return send(board, "ask", fromNode=A, toNode=B, message="核对第 2 镜的时间")


def wait(board):
    api, path, _ = board
    until = time.monotonic() + 5
    while api.director_sessions.has_active_work() and time.monotonic() < until:
        time.sleep(.01)
    assert not api.director_sessions.has_active_work()
    return api.route("GET", path + "/crew", {})[1]["threads"][0]


def mock_client(monkeypatch, chat):
    client = SimpleNamespace(chat=chat, model_parameters={}, require_license=lambda: None, model_id="test")
    monkeypatch.setattr(director_dialogue, "select_client", lambda model: client)


def reply(kind):
    return SimpleNamespace(text='{"type":"' + kind + '","message":"延续夜景"}', usage={}, elapsed_s=.1)


def test_crew_guards_and_mcp(board):
    api, path, s = board
    send(board, "ask", expected=400, fromNode=A, toNode="other", message="hello")
    send(board, "ask", expected=409, expectedPlanVersion="old")
    t = ask(board)
    send(board, "discuss", t, expected=403, modelId="test")
    token = api.route("POST", path + "/external-link", {})[1]["token"]

    def call(name, **data):
        return api.route("POST", "/v1/director/bridge", {"tool": name, "arguments": data, "token": token})

    assert call("read_crew")[1]["threads"][0]["id"] == t["id"]
    args = dict(threadId=t["id"], revision=1, expectedPlanVersion=s["planVersion"], idempotencyKey="c1", message="建议补充")
    assert call("crew_comment", **args, op="discuss")[0] == 400
    for _ in range(2):
        code, data = call("crew_comment", **args)
        assert code == 200, data
        t2 = data["threads"][0]
        assert t2["revision"] == 2 and t2["messages"][-1]["source"] == "external"
    send(board, "resolve", t, expected=409)
    send(board, "resolve", t2, expected=400, share=True, message="沿用夜景")
    stopped = send(board, "stop", t2)
    send(board, "discuss", stopped, expected=409, confirmPaid=True, modelId="test")


@pytest.mark.parametrize("kind,count,status", [("ask", 6, "escalated"), ("agree", 2, "agreed"),
                                               ("rework", 1, "rework"), ("bad", 1, "escalated")])
def test_discussion(board, monkeypatch, kind, count, status):
    import json
    api, path, s = board
    calls = []

    def chat(prompt, **kw):
        body = json.loads(prompt)
        assert body["ownNode"] == (B if len(calls) % 2 == 0 else A)
        assert body["links"] == [{"upstream": A, "downstream": B, "artifact": "script.final"}]
        calls.append(kw["system"])
        return reply(kind)

    mock_client(monkeypatch, chat)
    t = ask(board)
    for _ in range(2):
        send(board, "discuss", t, confirmPaid=True, modelId="test", idempotencyKey="run1")
    result = wait(board)
    assert result["status"] == status
    assert len(calls) == count and "分镜师" in calls[0]
    if count > 1:
        assert "编剧" in calls[1]
    assert not api.runs.all()
    assert api.route("GET", path + "/state", {})[1]["planVersion"] == s["planVersion"]
    events = api.route("GET", path + "/audit", {})[1]["events"]
    assert sum(e["kind"] == "crew-usage" for e in events) == count


def test_stop_discards_late_reply(board, monkeypatch):
    started, done = threading.Event(), threading.Event()

    def chat(*args, **kw):
        started.set()
        done.wait(3)
        return reply("agree")

    mock_client(monkeypatch, chat)
    t = send(board, "discuss", ask(board), confirmPaid=True, modelId="test")
    assert started.wait(2)
    send(board, "stop", t)
    done.set()
    result = wait(board)
    assert result["status"] == "stopped" and result["messages"][-1]["type"] == "stop"


def test_failed_run_opens_once_without_model(board, monkeypatch):
    api, path, s = board
    ctx = context()
    plan = build_engine_plan(ctx["request"])
    run = Run("test-run", "workflow", state="failed", workflow_board=workflow_board_identity(ctx, "E01"),
              workflow_scope=digest([None, plan["hash"]]), result={"nodes": {
                  A: {"status": "ready"}, B: {"status": "failed", "error": "分镜不完整"}}})
    monkeypatch.setattr(api.runs, "all", lambda: [run])
    for _ in range(2):
        api.director_sessions.crew.finished(run)
    threads = api.route("GET", path + "/crew", {})[1]["threads"]
    assert len(threads) == 1
    assert [m["type"] for m in threads[0]["messages"]] == ["ask", "evidence"]
    assert threads[0]["turns"] == 0


def test_explicit_handoff_stays_in_current_session_and_version(board):
    api, path, s = board
    t = ask(board)
    send(board, "comment", t, message="换机位保留窗户方向")
    query = "请核对剧组讨论 #" + t["id"][:8] + " 的记录"
    sessions = api.director_sessions
    with sessions.journal.connect() as db:
        row = sessions._session(db, s["id"])
        brief = sessions.crew.brief(db, row, query)
        assert brief[0]["evidence"][-1]["note"] == "换机位保留窗户方向"
        assert brief[0]["fromNode"] == A and brief[0]["toNode"] == B
        assert sessions.crew.brief(db, row) == []
    updated = context()
    updated["edits"][A] = {"prompt": "新版本"}
    data = {"sessionId": s["id"], "projectId": "project", "episodeId": "E01",
            "context": updated, "expectedPlanVersion": s["planVersion"]}
    status, new = api.route("POST", "/v1/director/session", data)
    assert status == 200 and new["crew"]["threads"] == []
    with sessions.journal.connect() as db:
        assert "unavailable" in sessions.crew.brief(db, sessions._session(db, s["id"]), query)[0]


def test_only_user_shared_note_reaches_same_series(board):
    api, _, _ = board
    def create(episode, project="53ab651d-6dec-47e2-8a0b-aa03dff85e17"):
        ctx = context()
        ctx["seriesKey"] = project
        ctx["request"]["episodeId"] = episode
        code, s = api.route("POST", "/v1/director/session", {
            "projectId": project, "episodeId": episode, "context": ctx})
        assert code == 201, s
        return api, "/v1/director/" + s["id"], s
    series = create("E01")
    send(series, "resolve", ask(series), message="不共享")
    send(series, "resolve", ask(series), message="场景走廊在东侧", share=True)
    assert [n["note"] for n in create("E02")[2]["crew"]["shared"]] == ["场景走廊在东侧"]
    assert create("E02", "63ab651d-6dec-47e2-8a0b-aa03dff85e17")[2]["crew"]["shared"] == []


def test_independent_review_cannot_be_simulated(board):
    api, _, _ = board
    ctx = context()
    ctx["request"]["additions"].append({"id": "c", "artifact": "review.precompose", "position": {"x": 3, "y": 0}})
    status, s = api.route("POST", "/v1/director/session", {
        "projectId": "project", "episodeId": "E01", "context": ctx})
    assert status == 201
    pair = api, "/v1/director/" + s["id"], s
    t = send(pair, "ask", fromNode=B, toNode="review.precompose:manual-c", message="核对报告")
    send(pair, "discuss", t, expected=403, confirmPaid=True, modelId="test")
    assert not api.runs.all()


def test_pause_can_interrupt_next_turn_and_resume(board, monkeypatch):
    started, finish = threading.Event(), threading.Event()
    calls = []

    def chat(*args, **kw):
        calls.append(kw["system"])
        if len(calls) == 2:
            started.set()
            finish.wait(4)
        return reply("ask" if len(calls) < 3 else "agree")

    mock_client(monkeypatch, chat)
    t = send(board, "discuss", ask(board), confirmPaid=True, modelId="test")
    assert started.wait(3)
    send(board, "pause", t, discussionId=t["discussionId"])
    finish.set()
    paused = wait(board)
    assert paused["turns"] == 2 and paused["status"] == "paused"
    send(board, "discuss", paused, confirmPaid=True, modelId="test")
    result = wait(board)
    assert result["status"] == "agreed" and len(calls) == 4


def mismatch_run(board, monkeypatch):
    api, _, _ = board
    ctx = context()
    plan = build_engine_plan(ctx["request"])
    run = Run("scene-check", "workflow", state="running", workflow_board=workflow_board_identity(ctx, "E01"),
              workflow_scope=digest([None, plan["hash"]]), result={"nodes": {
                  A: {"type": "script.final", "status": "ready", "value": {"scenes": [{"id": "S01"}]}},
                  B: {"type": "shot.list", "status": "ready", "value": {"shots": [{"sceneId": "S02"}]}}}})
    monkeypatch.setattr(api.runs, "all", lambda: [run])
    api.runs.notify_node_settled(run, B)
    return run


def test_proactive_handoff_and_cache(board, monkeypatch):
    api, path, s = board
    run = mismatch_run(board, monkeypatch)
    t = wait(board)
    assert t["trigger"] == "scene-reference" and t["toNode"] == A and t["turns"] == 0
    assert "S02" in t["messages"][0]["message"]
    run.run_id = "cache-hit"
    run.state = "succeeded"
    api.director_sessions.crew.finished(run)
    assert len(api.route("GET", path + "/crew", {})[1]["threads"]) == 1
    assert not api.route("GET", path + "/state", {})[1]["pending"]
    run.result["nodes"][B]["value"]["shots"][0]["sceneId"] = "S01"
    api.director_sessions.crew.finished(run)
    assert wait(board)["status"] == "stale"
    send(board, "discuss", t, expected=409, modelId="test", confirmPaid=True)


def _model_change(board, monkeypatch, target=B):
    import json
    def chat(prompt, **kwargs):
        assert target == "outside" or target in [n["nodeId"] for n in json.loads(prompt)["nodes"]]
        data = {"type": "rework", "message": "核对场次", "change": {"nodeId": target, "instruction": "第二镜改为 S01"}}
        return SimpleNamespace(text=json.dumps(data), usage={}, elapsed_s=.1)
    mock_client(monkeypatch, chat)
    send(board, "discuss", wait(board), modelId="test", confirmPaid=True)
    return wait(board)


@pytest.mark.parametrize("stale", [False, True])
def test_crew_suggestion_confirm_only(board, monkeypatch, stale):
    api, path, s = board
    run = mismatch_run(board, monkeypatch)
    run.state = "succeeded"
    t = _model_change(board, monkeypatch)
    assert t["suggestion"]["nodeId"] == B
    t = send(board, "propose", t)
    send(board, "propose", t, expected=409)
    card, = api.route("GET", path + "/state", {})[1]["pending"]
    assert card["id"] == t["proposalId"] and card["risk"] == "confirm" and not card["autoRun"]
    params = {"decision": "approve", "expectedPlanVersion": s["planVersion"], "actionId": card["id"]}
    def confirm(**extra):
        return api.route("POST", path + "/confirm", {**params, "idempotencyKey": uuid4().hex, **extra})
    assert confirm(automatic=True)[0] == 403
    if stale:
        run.result["nodes"][A]["value"]["scenes"][0]["id"] = "S02"
        assert confirm()[0] == 409
        assert confirm(decision="reject")[0] == 200
    else:
        code, result = confirm()
        assert code == 200, result
        assert "第二镜改为 S01" in str(result) and not result.get("runId")


def test_crew_unknown_target_is_not_executable(board, monkeypatch):
    ask(board)
    t = _model_change(board, monkeypatch, "outside")
    assert t["status"] == "escalated" and "suggestion" not in t
    send(board, "propose", t, expected=403)


def test_crew_duration_and_review_evidence():
    from little_crew.runtime.crew_signals import detect
    video = {"id": "v", "artifact": "shot.video"}
    listing = {"id": "l", "artifact": "shot.list"}
    frame = {"id": "f", "artifact": "shot.image"}
    value = {"shotId": "02", "seconds": 5}
    records = {"v": {"status": "ready", "value": value}, "f": {"status": "ready"},
               "l": {"status": "ready", "value": {"shots": [{"shotId": "02", "durationSec": 3}]}}}
    assert detect(video, [frame, listing], records)[:2] == (listing, "duration")
    value["seconds"] = 3.4
    value["visualReview"] = {"verdict": "unverified"}
    assert detect(video, [listing, frame], records) is None
    value["visualReview"] = {"verdict": "revise", "findings": [{"problem": "角色衣服颜色错误"}]}
    partner, kind, note = detect(video, [listing, frame], records)
    assert partner == frame and kind == "visualReview" and "衣服" in note
    assert detect(video, [], records) is None


def test_real_canvas_detects_script_review_in_session(board):
    api, _, _ = board
    request = {"script": "故事发生在灯塔。", "episodeId": "E01", "shotMode": "storyboard",
               "products": ["script.draft", "script.planning", "shot.list"]}
    ctx = {"request": request, "boardId": "reviewboard", "edits": {}}
    code, session = api.route("POST", "/v1/director/session", {
        "projectId": "review", "episodeId": "E01", "context": ctx})
    assert code == 201, session
    path = "/v1/director/" + session["id"] + "/crew"
    seen = []
    def check_settled(run, node_id):
        if node_id == "script.planning:E01":
            seen.extend(api.route("GET", path, {})[1]["threads"])
    api.runs.on_node_settled(check_settled)
    code, result = api.route("POST", "/v1/engine-workflow", {
        "plan": request, "boardId": ctx["boardId"], "confirmedHash": build_engine_plan(request)["hash"],
        "target": "script.planning:E01"})
    assert code == 202, result
    run = api.runs.get(result["runId"])
    until = time.monotonic() + 10
    while run.state in ("pending", "running") and time.monotonic() < until:
        time.sleep(.02)
    assert run.result["nodes"]["script.planning:E01"]["status"] == "ready"
    assert len(seen) == 1, str(run.result)[:1500]
    assert seen[0]["trigger"] == "script-review" and seen[0]["turns"] == 0
    assert seen[0]["toNode"] == "script.final:E01"


def test_crew_conflicting_changes_require_mediation(board, monkeypatch):
    import json

    changes = iter([A, B])
    def chat(prompt, **kwargs):
        node_id = next(changes)
        if node_id == B:
            assert json.loads(prompt)["history"][-1]["change"]["nodeId"] == A
        data = {"type": "agree", "message": "改为夜景", "change": {"nodeId": node_id, "instruction": "改为夜景"}}
        return SimpleNamespace(text=json.dumps(data), usage={}, elapsed_s=.1)
    mock_client(monkeypatch, chat)
    send(board, "discuss", ask(board), modelId="test", confirmPaid=True)
    t = wait(board)
    assert t["status"] == "escalated" and t["turns"] == 2 and not t.get("suggestion")
    assert t["messages"][-1]["type"] == "conflict"
    send(board, "propose", t, expected=403)


def test_separate_threads_cannot_queue_competing_edits(board, monkeypatch):
    api, path, s = board
    ask(board)
    first = send(board, "propose", _model_change(board, monkeypatch))
    ask(board)
    second = _model_change(board, monkeypatch)
    send(board, "propose", second, expected=409)
    pending, = api.route("GET", path + "/state", {})[1]["pending"]
    assert pending["id"] == first["proposalId"]
    code, _ = api.route("POST", path + "/confirm", {"actionId": first["proposalId"], "decision": "reject",
                         "expectedPlanVersion": s["planVersion"], "idempotencyKey": uuid4().hex})
    assert code == 200
    assert send(board, "propose", second)["proposalId"] != first["proposalId"]
    assert not api.runs.all()


def test_crew_revised_thread_invalidates_pending_edit(board, monkeypatch):
    api, path, s = board
    ask(board)
    t = send(board, "propose", _model_change(board, monkeypatch))
    send(board, "comment", t, message="先保留原场次")
    code, result = api.route("POST", path + "/confirm", {"actionId": t["proposalId"], "decision": "approve",
                             "expectedPlanVersion": s["planVersion"], "idempotencyKey": uuid4().hex})
    assert code == 409, result


def test_crew_ambiguous_or_manual_input_skipped(board, monkeypatch):
    from little_crew.runtime.crew_signals import detect
    video = {"id": "v", "artifact": "shot.video"}
    frames = [{"id": str(i), "artifact": "shot.image"} for i in range(2)]
    records = {"v": {"status": "failed"}, "0": {"status": "ready"}, "1": {"status": "ready"}}
    assert detect(video, frames, records) is None
    api, path, s = board
    ctx = context()
    ctx["edits"][B] = {"inputMode": "manual", "sourceText": "只使用本节点"}
    code, _ = api.route("POST", "/v1/director/session", {"sessionId": s["id"], "projectId": "project",
                    "episodeId": "E01", "context": ctx, "expectedPlanVersion": s["planVersion"]})
    assert code == 200
    mismatch_run(board, monkeypatch)
    assert not api.route("GET", path + "/crew", {})[1]["threads"]
