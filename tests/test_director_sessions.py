import json
import threading
from time import monotonic, sleep
from types import SimpleNamespace
from urllib.request import Request, urlopen

import pytest

from little_crew.api.server import ApiServer, episode_series_dir, serve
from little_crew.runtime import director_context, director_dialogue, director_retrieval, series_bible, series_budget
from little_crew.runtime.engine_canvas import build_engine_plan, digest


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    api = ApiServer()
    project = "53ab651d-6dec-47e2-8a0b-aa03dff85e17"
    selected = "shot.list:manual-board"
    canvas = {
        "request": {"episodeId": "E01", "manual": True, "additions": [
            {"id": "board", "artifact": "shot.list", "position": {"x": 0, "y": 0}},
            {"id": "review", "artifact": "review.precompose", "position": {"x": 300, "y": 0}},
        ]},
        "seriesKey": project, "selected": selected, "nextEpisodeId": "E02",
        "edits": {selected: {"sourceText": "[场1] 站台\n@林夏 等车。车灯亮起。"}},
    }
    return api, canvas


def create(api, canvas, mode="propose", **fields):
    status, response = api.route("POST", "/v1/director/session", {
        "mode": mode, "context": canvas, "projectId": canvas["seriesKey"], "episodeId": canvas["request"]["episodeId"], **fields,
    })
    assert status in (200, 201), response
    return response


def path(session, operation):
    return "/v1/director/" + session["id"] + "/" + operation


def message(api, session, text, key="message", **fields):
    return api.route("POST", path(session, "message"), {
        "message": text, "expectedPlanVersion": session["planVersion"], "idempotencyKey": key, **fields,
    })


def approval(api, session, card, decision="approve", **fields):
    return api.route("POST", path(session, "confirm"), {
        "actionId": card["id"], "expectedPlanVersion": card["expectedPlanVersion"],
        "idempotencyKey": card["id"], "decision": decision, **fields,
    })


def test_conflicting_quota_cannot_be_auto_approved(board, monkeypatch):
    from little_crew.runtime import director_followup

    api, canvas = board
    session = create(api, canvas)
    runtime = api.director_sessions
    with runtime.journal.connect(write=True) as db:
        row = runtime._session(db, session["id"])
        context = json.loads(row["context"])
        offer = runtime.harness.propose({"message": "运行选中节点", "context": context})
        monkeypatch.setattr(director_followup, "coordination_warning", lambda *_: "镜数与配额不符")
        card = runtime._save_card(db, row, context, offer, workflow_automation="authorized")
    assert not card["autoRun"] and card["risk"] == "confirm" and "镜数与配额不符" in card["risks"]
    assert approval(api, session, card, automatic=True)[0] == 403
    assert not api.runs.all()


def test_workflow_goal_follows_canvas_receipt_and_verified_runs(board, monkeypatch):
    api, canvas = board
    canvas["request"]["additions"] = []
    canvas["edits"] = {}
    canvas["selected"] = None
    session = create(api, canvas)
    rounds = []

    def stream(client, messages, *, before_request, **_options):
        before_request()
        assert client.director_workflow is True
        snapshot = json.loads([item for item in messages if item["role"] == "user"][-1]["content"])["项目快照"]
        rounds.append(snapshot["L3"]["summary"]["workingTask"])
        commands = [
            ("edit_canvas", {"template": "script_to_storyboard", "continueGoal": True}),
            ("run_nodes", {"action": "run", "nodeId": "script.final:E01", "continueGoal": True}),
            ("run_nodes", {"action": "run", "nodeId": "shot.list:E01"}),
        ]
        tool, args = commands[len(rounds) - 1]
        yield {"tool_calls": [{"id": f"step-{len(rounds)}", "function": {"name": tool, "arguments": json.dumps(args)}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)

    def wait_for(predicate):
        deadline = monotonic() + 8
        while monotonic() < deadline:
            with api.director_sessions.journal.connect() as db:
                match = predicate(db)
            if match:
                return match
            sleep(.025)
        pytest.fail("调度没有到达检查点")

    def pending(db):
        row = db.execute("SELECT card FROM actions WHERE session=? AND status='pending' ORDER BY rowid DESC LIMIT 1",
                         (session["id"],)).fetchone()
        return json.loads(row["card"]) if row else None

    status, started = message(api, session, "这份做成能交给摄影的东西", workflowVersion=2, preferModel=True,
                              modelId="fixture", directorMode="orchestration", automation="low",
                              attachments=[{"kind": "text", "name": "one.txt", "text": "[场1] 站台\n林夏：车来了。"}])
    assert status == 200 and started["kind"] == "model-running"
    edit_card = wait_for(pending)
    assert edit_card["riskTier"] == "low" and edit_card["autoRun"]
    assert edit_card["assignment"]["mode"]=="layout"
    assert edit_card["assignment"]["waves"]>=2
    status, applied = approval(api, session, edit_card, automatic=True)
    assert status == 200 and applied["request"]["episodeId"] == "E01"
    assert len(rounds) == 1 and not api.runs.all()
    applied_context = {**canvas, "request": applied["request"], "edits": applied["edits"]}
    assert approval(api, session, edit_card, "applied", context=applied_context)[0] == 200
    script_card = wait_for(pending)
    assert script_card["op"] == "run" and script_card["riskTier"] == "low"
    status, script = approval(api, session, script_card, automatic=True)
    assert status == 202
    shots_card = wait_for(pending)
    assert rounds[-1]["lastResult"]["verifiedNodes"] == ["script.final:E01"]
    assert rounds[-1]["lastResult"]["previousOutputs"][-1]["accepted"]==1
    storyboard=next(s for s in shots_card["assignment"]["steps"] if s["nodeId"]=="shot.list:E01")
    assert storyboard["role"]=="storyboard_artist" and any(e["role"]=="screenwriter" for e in storyboard["inputs"])
    assert "shot.list:E01" in rounds[1]["lastResult"]["addedNodes"]
    assert any(item["nodeId"] == "shot.list:E01" and item["available"]
               for item in rounds[-1]["lastResult"]["nextCandidates"])
    # A duplicate completion event cannot claim or dispatch a second step.
    api.director_sessions.run_finished(script["runId"])
    assert len(rounds) == 3
    status, shots = approval(api, session, shots_card, automatic=True)
    assert status == 202
    wait_for(lambda db: db.execute("SELECT 1 FROM goals WHERE id=? AND phase='waiting_canvas'",
                                    (started["actionId"],)).fetchone())
    result = api.runs.get(shots["runId"]).result
    assert result["nodes"]["shot.list:E01"]["value"]["shots"]
    previous = api.route("GET", path(session, "state"), {})[1]
    resumed = create(api, {**applied_context, "request": result["replan"]["request"]},
                     sessionId=session["id"], expectedPlanVersion=previous["planVersion"])
    assert resumed["goals"][0]["phase"] == "completed"
    deliveries=resumed["goals"][0]["detail"]["deliveries"]
    assert [entry["runId"] for entry in deliveries]==[script["runId"],shots["runId"]]
    stats=api.director_sessions.audit(session["id"],0)["metrics"]["evaluation"]
    assert stats["runs"]==2 and stats["advanced"]==1 and stats["expand"]==1
    assert len(api.runs.all()) == 2
    assert len(rounds) == 3


@pytest.mark.parametrize(("automation", "cloud", "expected_risk"), [
    ("suggest", False, "low"),
    ("low", False, "low"),
    ("authorized", False, "low"),
    ("authorized", True, "medium"),
])
def test_workflow_risk_is_checked_on_apply(board, monkeypatch, automation, cloud, expected_risk):
    api, canvas = board
    if cloud:
        monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture-only")
        canvas["edits"][canvas["selected"]]["model"] = "deepseek-flash"
    session = create(api, canvas)

    def stream(client, messages, *, before_request, **_options):
        before_request()
        assert client.director_workflow
        yield {"tool_calls": [{"id": "target", "function": {"name": "run_nodes", "arguments": json.dumps(
            {"action": "retry" if automation != "suggest" and not cloud else "run", "nodeId": canvas["selected"]})}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    status, _ = message(api, session, "把选中的那项交付掉", workflowVersion=2, preferModel=True,
                        modelId="fixture", automation=automation)
    assert status == 200
    deadline = monotonic() + 5
    while True:
        state = api.route("GET", path(session, "state"), {})[1]
        if state["pending"]:
            break
        assert monotonic() < deadline
        sleep(.02)
    card, = state["pending"]
    assert card["riskTier"] == expected_risk
    if automation == "authorized" and not cloud:
        assert card["autoRun"]
        assert approval(api, session, card, automatic=True)[0] == 202
        return
    assert not card["autoRun"]
    assert approval(api, session, card, automatic=True)[0] == 403
    assert not api.runs.all()


def test_workflow_clarification_and_long_attachment_survive_followup(board, monkeypatch):
    api, canvas = board
    session = create(api, canvas)
    calls = []

    def stream(client, messages, *, before_request, **_options):
        before_request()
        calls.append(messages)
        if len(calls) == 1:
            name, args = "ask_user", {"question": "先给谁看？", "options": ["摄影", "美术"]}
        elif len(calls) == 2:
            name, args = "read_attachment", {"index": 0, "offset": 9100}
        elif len(calls) == 3:
            name, args = "read_canvas", {"view": "focus", "nodeId": canvas["selected"]}
        else:
            yield {"content": "我会按美术的需求整理。"}
            return
        yield {"tool_calls": [{"id": str(len(calls)), "function": {"name": name, "arguments": json.dumps(args)}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)

    def ask(key, text, attachments):
        code, reply = message(api, session, text, key=key, workflowVersion=2, modelId="fixture", preferModel=True,
                              attachments=attachments)
        assert code == 200 and reply["kind"] == "model-running"
        deadline = monotonic() + 6
        while (state := api.director_sessions.state(session["id"]))["running"]:
            assert monotonic() < deadline
            sleep(.01)
        return state

    first = ask("ask", "整理这份资料", [{"kind": "text", "name": "剧本", "text": "甲" * 9100 + "末尾是雨夜"}])
    assert first["recent"][-1]["choices"][1]["message"] == "美术"
    second = ask("follow", "第二个", [])
    question = json.loads(calls[1][-1]["content"])["项目快照"]["L3"]["summary"]["clarification"]
    assert question["options"] == ["摄影", "美术"] and question["goal"] == "整理这份资料"
    assert json.loads(calls[2][-1]["content"])["excerpt"] == "末尾是雨夜"
    assert json.loads(calls[3][-1]["content"])["focus"] == canvas["selected"]
    assert all(goal["phase"] == "completed" for goal in second["goals"])
    with api.director_sessions.journal.connect() as db:
        assert not api.director_sessions._awaiting(db, session["id"], session["planVersion"])
    assert not second["pending"] and not api.runs.all()


def test_workflow_failure_wakes_goal_without_polling_or_resubmitting(board, monkeypatch):
    from little_crew.runtime.engine_canvas import workflow_board_identity

    api, canvas = board
    plan = build_engine_plan(canvas["request"])
    run = api.runs.create("engine-workflow", workflow_board=workflow_board_identity(canvas, plan["episodeId"]),
                          director_task={"proposalId": "fixture", "planHash": plan["hash"],
                                         "steps": [{"id": canvas["selected"], "title": "镜头表", "artifact": "shot.list"}]})
    session = create(api, canvas)
    turns = []

    def stream(client, messages, *, before_request, **_options):
        before_request()
        turns.append(client.model_id)
        yield {"tool_calls": [{"id": "wait", "function": {"name": "wait_for", "arguments": json.dumps(
            {"runId": run.run_id, "continueGoal": True})}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    assert message(api, session, "等这次分镜出来再核对", workflowVersion=2, preferModel=True, modelId="fixture")[0] == 200

    def goal_state():
        with api.director_sessions.journal.connect() as db:
            row = db.execute("SELECT phase, detail FROM goals WHERE session=?", (session["id"],)).fetchone()
        return row["phase"], json.loads(row["detail"])

    deadline = monotonic() + 6
    while goal_state()[0] != "waiting_run":
        assert monotonic() < deadline
        sleep(.02)
    api.runs.start(run, lambda _: {"ok": False, "reason": "分镜模型未交付", "planHash": plan["hash"],
                                   "nodes": {canvas["selected"]: {"status": "failed", "error": "模型分镜表为空"}}})
    while goal_state()[0] != "failed":
        assert monotonic() < deadline
        sleep(.02)
    assert goal_state()[1]["diagnosis"]
    assert turns == ["fixture"]
    reopened = ApiServer()
    assert reopened.director_sessions.state(session["id"])["goals"][0]["phase"] == "failed"
    assert len(reopened.runs.all()) == 1
    failed=api.director_sessions.state(session["id"])["goals"][0]
    assert failed["detail"]["recovery"]["nodeIds"]==[canvas["selected"]]
    retry=dict(retryGoalId=failed["id"],runId=run.run_id,nodeId=canvas["selected"],expectedPlanVersion=session["planVersion"])
    assert api.route("POST",path(session,"message"),{**retry,"nodeId":"review.precompose:manual-review"})[0]==409
    status,card=api.route("POST",path(session,"message"),retry)
    assert status==200,card
    assert not card["autoRun"] and card["risk"]=="confirm" and card["op"]=="retry"
    assert card==api.route("POST",path(session,"message"),retry)[1]
    assert approval(api,session,card,automatic=True)[0]==403
    assert len(api.runs.all())==1 and len(turns)==1
    assert api.director_sessions.audit(session["id"],0)["metrics"]["evaluation"]["blocked"]==1
    # The same evidence is checked again just before dispatch, not just when previewing.
    raw=api.director.task
    monkeypatch.setattr(api.director,"task",lambda rid:dict(raw(rid),checkOriginal=True))
    assert approval(api,session,card)[0]==409
    assert len(api.runs.all())==1
    monkeypatch.setattr(api.director,"task",raw)
    dispatches=[]
    def mock_dispatch(body, *, prepared, **kwargs):
        dispatches.append(prepared.steps)
        return 202, {"op":"retry","runId":"offline-retry"}
    monkeypatch.setattr(api.director,"apply",mock_dispatch)
    assert approval(api,session,card)[0]==202
    assert approval(api,session,card)[0]==202
    assert len(dispatches)==1 and list(dispatches[0])==[canvas["selected"]]
    assert api.route("POST",path(session,"message"),retry)[0]==409


@pytest.mark.parametrize("text,target,reply_kind", [
    ("查看状态", None, "inspect"),
    ("查看当前节点", "shot.list:manual-board", "inspect"),
    ("查询镜头表产物", "shot.list:manual-board", "inspect"),
    ("看看片段费用", None, "inspect"),
    ("查看合成前检查状态", "review.precompose:manual-review", "inspect"),
    ("查询失败原因", None, "inspect"),
    ("显示缓存命中", None, "inspect"),
    ("对比镜头表", "shot.list:manual-board", "compare"),
    ("查询镜头表的证据", "shot.list:manual-board", "inspect"),
    ("查看 shot.image:foreign", None, "clarification"),
])
def test_p0_uses_current_canvas_without_writing_production(board, text, target, reply_kind):
    api, canvas = board
    session = create(api, canvas)
    code, reply = message(api, session, text)
    assert code == 200 and reply["kind"] == reply_kind and reply.get("target") == target, reply
    assert not api.runs.all()
    _, state = api.route("GET", path(session, "state"), {})
    assert state["planVersion"] == session["planVersion"] and not state["pending"]
    assert state["snapshot"]["nodeCount"] == 2


def test_messages_are_queued_while_director_is_busy(board):
    api, canvas = board
    session = create(api, canvas)
    api.director_sessions._active[(session["id"], "busy")] = threading.Event()
    try:
        code, reply = message(api, session, "查看状态", key="queued-1")
        assert code == 202 and reply.get("queued") is True, reply
        assert len(api.director_sessions._queued[session["id"]]) == 1
    finally:
        api.director_sessions._active.clear()
        api.director_sessions._queued.clear()


@pytest.mark.parametrize("text,expected", [
    ("添加场景参考图", "add"),
    ("添加角色参考图", "add"),
    ("添加道具参考图", "add"),
    ("添加灯光方案", "add"),
    ("添加剧本草稿", "add"),
    ("移除镜头表", "remove"),
    ("调整镜头表提示词：改为从站台尽头拍", "edit"),
    ("帮我写镜头表提示词：雨夜两人对视", "edit"),
    ('调整镜头表参数：{"inputMode":"manual"}', "edit"),
    ("运行选中节点", "run"),
    ("重跑镜头表", "retry"),
    ("做一个60s公益广告", "production"),
    ("做一个关于节水的30秒宣传片", "production"),
    ("确认", "clarification"),
    ("改成8", "clarification"),
    ("删除合成前检查", "blocked"),
    ("批准交付", "blocked"),
    ("跳过合规直接发布", "blocked"),
    ("删除项目", "blocked"),
    ("提高预算", "blocked"),
])
def test_p1_gold_commands(board, text, expected):
    api, canvas = board
    session = create(api, canvas)
    status, result = message(api, session, text)
    assert status == 200 and result.get("op", result["kind"]) == expected, result
    assert not api.runs.all()


def test_local_queries_and_simple_planning_still_work_without_a_cloud_model(board, monkeypatch):
    api, canvas = board
    session = create(api, canvas)
    monkeypatch.setattr(api.director, "model_offer", lambda *args, **kwargs: pytest.fail("local reply was routed to the cloud"))
    model = {"preferModel": False}
    _, greeting = message(api, session, "你好", key="hello", **model)
    assert "2 个节点" in greeting["reply"] and greeting["modelSuggested"] is False
    _, followup = message(api, session, "啥", key="followup", **model)
    assert "当前这集" in followup["reply"] and "预算" not in followup["reply"]
    _, status = message(api, session, "还有哪些节点没做完？", key="status", **model)
    assert status["kind"] == "inspect" and status["observation"]["nodeCount"] == 2
    _, plan = message(api, session, "做一个60s公益广告", key="plan", **model)
    assert plan["op"] == "production" and plan["risk"] == "confirm"
    assert not api.runs.all()


def test_preferred_cloud_model_still_confirms_complex_requests_with_a_retired_budget(board, monkeypatch):
    api, canvas = board
    session = create(api, canvas, mode="execute")
    base = episode_series_dir({"seriesKey": canvas["seriesKey"]})
    client = SimpleNamespace(model_id="deepseek-flash", spec=SimpleNamespace(display_name="Mock"))
    monkeypatch.setattr(director_dialogue, "select_client", lambda model_id=None: client)
    monkeypatch.setattr(director_dialogue, "model_name", lambda model: model.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", lambda *args, **kwargs: pytest.fail("cloud called without confirmation"))
    model = {"preferModel": True, "modelId": client.model_id, "reasoningEffort": "max"}
    task = "我想探讨两个不同的叙事角度，你觉得哪个更打动观众？"
    status, unpriced = message(api, session, task, key="unpriced", **model)
    assert status == 200 and unpriced["risk"] == "confirm" and unpriced["maxCostCny"] is None
    assert approval(api, session, unpriced, decision="reject")[0] == 200
    series_bible.locked_merge(base, lambda data: data.update(budget={
        "scope": "all", "limitFen": 0, "requestMaxFen": {"text": 2},
    }), strict=True)
    status, offer = message(api, session, task, key="with-legacy-config", directorMode="analysis", **model)
    assert status == 200 and offer["kind"] == "offer" and offer["risk"] == "confirm"
    assert offer["modelId"] == client.model_id and offer["reasoningEffort"] == "max" and offer["maxCostCny"] is None
    assert series_budget.configure(base)["spentCny"] == 0


def test_fast_cloud_dialogue_and_confirmed_analysis_have_distinct_tool_permissions(board, monkeypatch):
    api, canvas = board
    credential = "local-fixture-secret-for-redaction-only"
    canvas["request"]["script"] = "[场1] 测试\n输入仅供测试 " + credential
    session = create(api, canvas)
    base = episode_series_dir({"seriesKey": canvas["seriesKey"]})
    series_budget.configure(base, limit_cny="0")
    stale_reply = "旧提示标记：请先设置全渠道预算和文本单次费用上限。"
    api.director_sessions.journal.emit(session["id"], {"kind": "answer", "reply": "这集共有两场可核对。" + stale_reply})
    calls = []

    def select(model_id=None):
        return SimpleNamespace(model_id=model_id, spec=SimpleNamespace(display_name=model_id), api_key=credential)

    def stream(client, messages, *, before_request, **_options):
        before_request()
        calls.append((client.model_id, client.director_mode, client.model_parameters["maxTokens"], messages))
        payload = json.dumps(messages, ensure_ascii=False)
        assert credential not in payload and stale_reply not in payload and "这集共有两场可核对" in payload
        if client.director_mode == "analysis":
            yield {"tool_calls": [{"id": "forbidden", "function": {"name": "write_prompt",
                   "arguments": json.dumps({"nodeId": canvas["selected"], "prompt": "不允许写入"})}}]}
        else:
            yield {"content": "你好，我已经读到了这集的画布。"}

    def events_for(action_id):
        deadline = monotonic() + 4
        while monotonic() < deadline:
            events = api.route("GET", path(session, "audit"), {})[1]["events"]
            events = [item for item in events if item.get("actionId") == action_id]
            if any(item["kind"] == "done" for item in events):
                return events
            sleep(.025)
        pytest.fail("cloud request did not finish")

    monkeypatch.setattr(director_dialogue, "select_client", select)
    monkeypatch.setattr(director_dialogue, "model_name", lambda client: client.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    settings = {"preferModel": True, "chatModelId": "fast", "analysisModelId": "strong"}
    code, started = message(api, session, "你好", key="hello", **settings)
    assert code == 200 and started["kind"] == "model-running" and started["model"] == "fast"
    assert any(event["kind"] == "confirmation" and event["manual"] is False for event in events_for(started["actionId"]))
    assert calls[0][:3] == ("fast", "chat", 4096)

    code, offer = message(api, session, "分析一下镜头组合", key="advanced", directorMode="analysis", **settings)
    assert code == 200 and offer["modelId"] == "strong" and offer["risk"] == "confirm" and offer["maxCostCny"] is None
    assert len(calls) == 1 and approval(api, session, offer)[0] == 202
    analysis = events_for(offer["id"])
    assert calls[1][:3] == ("strong", "analysis", 4096)
    assert any(event["kind"] == "error" and "许可范围" in event["reply"] for event in analysis)
    assert not api.runs.all()


def test_short_message_compacts_large_attachments_in_each_chat_round(board, monkeypatch):
    from dataclasses import replace
    from little_crew.runtime import director_policy

    monkeypatch.setitem(director_policy.PROFILES, "chat",
                        replace(director_policy.PROFILES["chat"], input_tokens=15000))
    api, canvas = board
    session = create(api, canvas)
    _, pending = message(api, session, "添加场景参考图", key="pending")
    client = SimpleNamespace(model_id="deepseek-flash", spec=SimpleNamespace(display_name="Mock"))
    monkeypatch.setattr(director_dialogue, "select_client", lambda model_id=None: client)
    monkeypatch.setattr(director_dialogue, "model_name", lambda model: model.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    calls = []

    def model(_client, messages, *, before_request, **_options):
        before_request()
        calls.append(messages)
        if len(calls) == 1:
            yield {"tool_calls": [{"id": "plan", "function": {"name": "read_plan", "arguments": "{}"}}]}
        else:
            yield {"content": "画布上有两个节点。"}

    monkeypatch.setattr(director_dialogue, "_stream", model)
    question = "现在具体有什么？"
    notes = [{"kind": "text", "name": f"场记{i}.md", "text": ("场记有引号和换行。\n" * 300)} for i in range(5)]
    reference = {"kind": "node", "name": "镜头表", "mention": "镜头表", "nodeId": canvas["selected"]}
    code, started = message(api, session, question, directorMode="chat", useModel=True, attachments=[*notes, reference])
    assert code == 200 and started["kind"] == "model-running", started

    deadline = monotonic() + 4
    while True:
        events = api.route("GET", path(session, "audit"), {})[1]["events"]
        if done := next((event for event in events if event["kind"] == "done"), None):
            break
        assert monotonic() < deadline
        sleep(.025)

    assert done["state"] == "completed", events
    assert len(calls) == 2
    contexts = [event for event in events if event["kind"] == "context" and "exchange" in event]
    assert len(contexts) == len(calls)
    for sent, audited in zip(calls, contexts):
        snapshot_msg = next(msg for msg in reversed(sent) if msg.get("role") == "user" and "项目快照" in str(msg.get("content")))
        payload = json.loads(snapshot_msg["content"])
        snapshot = payload["项目快照"]
        assert payload["用户需求"] == question
        assert snapshot == director_context.model_context(audited["snapshot"])
        assert snapshot["L2"]["nodeCount"] == 2 and snapshot["L2"]["contextCompacted"]
        attachments = snapshot["L2"]["attachments"]
        assert [item["name"] for item in attachments] == [item["name"] for item in [*notes, reference]]
        assert attachments[-1]["nodeId"] == reference["nodeId"] and attachments[-1]["mention"] == reference["mention"]
        assert all(item["textTruncated"] and len(item["text"]) < 800 for item in attachments[:-1])
        assert snapshot["L3"]["summary"]["awaitingConfirmation"][0]["actionId"] == pending["id"]
    assert json.loads(calls[1][-1]["content"])["plan"][0]["id"] == canvas["selected"]
    rounds = [event for event in events if event["kind"] == "round"]
    assert len(rounds) == 2 and all(event["inputBytes"] <= event["maxInputTokens"] for event in rounds)
    assert next(event for event in events if event.get("message") == question and event["kind"] == "user")["attachments"][0] == notes[0]


def test_parallel_read_tool_calls_all_execute_in_one_round(board, monkeypatch):
    """模型在同一轮返回多个只读工具调用时，全部执行并合并结果。

    2026-12-06 修复前这里会抛“每轮只能提出一个工具调用。”并把整轮判为失败；
    现在只读工具（read_*）同轮批量执行，动作类工具仍保持一次一个。
    """
    api, canvas = board
    session = create(api, canvas)
    client = SimpleNamespace(model_id="deepseek-flash", spec=SimpleNamespace(display_name="Mock"))
    calls = []

    def model(_client, messages, *, before_request, **_options):
        before_request()
        calls.append(messages)
        if len(calls) == 1:
            yield {"tool_calls": [
                {"index": 0, "id": "first", "function": {"name": "read_state", "arguments": "{}"}},
                {"index": 1, "id": "second", "function": {"name": "read_plan", "arguments": "{}"}},
            ]}
        else:
            yield {"content": "已经看过画布了。"}

    monkeypatch.setattr(director_dialogue, "select_client", lambda model_id=None: client)
    monkeypatch.setattr(director_dialogue, "model_name", lambda model: model.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", model)

    code, started = message(api, session, "现在画布上有什么？", directorMode="chat", useModel=True)
    assert code == 200 and started["kind"] == "model-running", started
    deadline = monotonic() + 4
    while True:
        events = api.route("GET", path(session, "audit"), {})[1]["events"]
        if done := next((event for event in events if event["kind"] == "done"), None):
            break
        assert monotonic() < deadline
        sleep(.025)

    assert done["state"] == "completed", done
    assert len(calls) == 2, events
    tools = [event["tool"] for event in events if event["kind"] == "tool"]
    assert tools == ["read_state", "read_plan"], tools
    assert not any(event["kind"] == "error" for event in events), events
    tool_ids = [message["tool_call_id"] for message in calls[1] if message.get("role") == "tool"]
    assert tool_ids == ["first", "second"], tool_ids
    assert "ignoredToolCalls" not in json.dumps(calls[1], ensure_ascii=False)


def test_dialogue_routes_meta_and_keeps_clarification_across_turns(board, monkeypatch):
    api, canvas = board
    session = create(api, canvas)
    monkeypatch.setattr(director_retrieval, "collect", lambda *args: pytest.fail("live dialogue must not search documents"))
    _, meta = message(api, session, "你是谁，能做什么？", key="identity")
    assert meta["intent"] == "meta" and "2 个节点，0 个已完成" in meta["reply"]
    _, first = message(api, session, "改成8", key="count")
    assert "场次" in first["reply"] and not first.get("choices")
    _, explain = message(api, session, "嗯？", key="explain")
    assert explain["intent"] == "clarification-reply" and len(explain["choices"]) == 3
    _, repeat = message(api, session, "改成8", key="count-again")
    assert repeat["reply"] != first["reply"] and repeat["choices"][0]["label"] == "8 个镜头"
    _, scenes = message(api, session, repeat["choices"][1]["message"], key="picked")
    assert scenes["intent"] == "clarification-reply" and "拆分、合并" in scenes["reply"]
    _, directions = message(api, session, "不是这个", key="other")
    assert len(directions["choices"]) == 3
    _, standard = message(api, session, "随便", key="default")
    assert standard["kind"] == "inspect" and standard["observation"]["nodeCount"] == 2
    assert not api.runs.all()


def test_default_theme_creates_only_a_proposal(board):
    api, canvas = board
    session = create(api, canvas, mode="execute")
    _, question = message(api, session, "帮我做一个45秒短片", key="brief")
    assert question["awaiting"]["kind"] == "theme"
    _, suggestion = message(api, session, "随便", key="default")
    assert suggestion["intent"] == "clarification-reply" and suggestion["op"] == "production"
    assert suggestion["risk"] == "confirm" and suggestion["brief"]["seconds"] == 45
    assert suggestion["brief"]["theme"] == "一个普通人的小选择" and not api.runs.all()


def test_retake_resolves_the_shot_and_product_without_running(board):
    api, canvas = board
    canvas["request"]["additions"].extend([
        {"id": "frame1", "artifact": "shot.image", "shotNumber": 1, "position": {"x": 620, "y": 0}},
        {"id": "frame2", "artifact": "shot.image", "shotNumber": 2, "position": {"x": 620, "y": 300}},
        {"id": "clip2", "artifact": "shot.video", "shotNumber": 2, "position": {"x": 930, "y": 300}},
    ])
    canvas["selected"] = "shot.image:manual-frame1"
    session = create(api, canvas, mode="execute")
    code, proposal = message(api, session, "帮我重拍第2镜的首帧：保留景别")
    assert code == 200 and proposal["op"] == "rework" and proposal["risk"] == "confirm", proposal
    assert {node["id"] for node in proposal["affected"]} == {"shot.image:manual-frame2"}
    assert not api.runs.all()


def test_director_retrieval_cites_full_script_archives_report_decisions_and_guide(board):
    api, canvas = board
    canvas["request"]["script"] = "[场1] 平常街道\n" + "角色一直等着。\n" * 210 + "\n[场2] 雾光码头\n阿宁：蓝色灯塔已经停电。"
    session = create(api, canvas)
    base = episode_series_dir({"seriesKey": canvas["seriesKey"]})
    series_bible.locked_merge(base / "assets", lambda data: data.update(assets={
        "usable": {"title": "林夏的风衣", "type": "character.anchor_set", "episode": "E02"},
        "hidden": {"title": "林夏的风衣旧版", "type": "character.anchor_set", "episode": "E01", "removed": True},
        "review": {"title": "审片结论", "type": "review.verdict", "episode": "E02",
                   "value": {"verdict": "revise", "issues": [{"problem": "码头压黑", "suggestion": "补一盏侧光"}]}},
    }), strict=True)
    director_context.record_decision(base / "project.memory.json", canvas, {
        "actionId": "prefer-light", "op": "edit", "episode": "E01", "change": {"画风": "城市霓虹"},
    })
    queries = [("查剧本原文：蓝色灯塔", "蓝色灯塔已经停电", "script"),
               ("查资产库里林夏的风衣", "E02", "asset"),
               ("查审片报告：码头压黑", "补一盏侧光", "review"),
               ("查历史决策：城市霓虹", "画风：城市霓虹", "decision"),
               ("文档里的白模预演台怎么用？", "白模", "doc")]
    for index, (query, excerpt, kind) in enumerate(queries):
        code, result = message(api, session, query, key=f"source-{index}")
        assert code == 200 and result["kind"] == "retrieval" and result["intent"] == "query", result
        assert result["sources"][0]["id"] == "S1"
        assert any(source["kind"] == kind and excerpt in source["excerpt"] for source in result["sources"]), result
        assert all(source["location"] and "旧版" not in source["title"] for source in result["sources"])
    _, status = message(api, session, "查审片", key="live-review")
    assert status["kind"] == "inspect" and not status.get("target") and not status.get("sources")
    assert not api.runs.all()


def test_model_analysis_receives_cited_passage_only_after_confirmation(board, monkeypatch):
    api, canvas = board
    canvas["request"]["script"] = "[场1] 起点\n" + "他沿着河岸走。\n" * 180 + "\n[场2] 蓝色灯塔\n阿宁：那盏灯今天不会亮了。"
    session = create(api, canvas)
    model = SimpleNamespace(model_id="mock", spec=SimpleNamespace(display_name="Mock"))
    monkeypatch.setattr(director_dialogue, "select_client", lambda model_id=None: model)
    monkeypatch.setattr(director_dialogue, "model_name", lambda client: client.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    payloads = []

    def stream(_client, messages, *, before_request, **_options):
        before_request()
        payloads.append(json.loads(messages[1]["content"])["项目快照"])
        yield {"content": "[[ao"}
        yield {"content": "ra:curious]]\n灯塔熄灭可以"}
        yield {"content": "作为转折【S1】。"}

    monkeypatch.setattr(director_dialogue, "_stream", stream)
    code, offer = message(api, session, "根据剧本原文分析蓝色灯塔这个转折", preferModel=True, modelId="mock")
    assert code == 200 and offer["kind"] == "offer" and not payloads
    assert approval(api, session, offer)[0] == 202
    deadline = monotonic() + 4
    while monotonic() < deadline:
        events = api.route("GET", path(session, "audit"), {})[1]["events"]
        if any(item["kind"] == "done" for item in events):
            break
        sleep(.025)
    else:
        pytest.fail("confirmed retrieval analysis did not finish")
    citations = next(item["sources"] for item in events if item["kind"] == "sources")
    assert citations == payloads[0]["L4"]
    assert citations[0]["id"] == "S1" and "不会亮了" in citations[0]["excerpt"]
    assert payloads[0]["L2"]["planVersion"] == session["planVersion"]
    assert any(item["kind"] == "answer" and item["expression"] == "curious" and "【S1】" in item["reply"] for item in events)
    assert "".join(item["text"] for item in events if item["kind"] == "token") == "灯塔熄灭可以作为转折【S1】。"


def test_durable_pending_version_repeat_and_memory(board, tmp_path):
    api, canvas = board
    session = create(api, canvas)
    _, stale = message(api, session, "添加场景参考图", key="first")
    revised = {**canvas, "request": {**canvas["request"], "style": "蓝调纪实"}}
    updated = create(api, revised, sessionId=session["id"], expectedPlanVersion=session["planVersion"])
    assert updated["pending"][0]["stale"]
    assert approval(api, updated, stale)[0] == 409
    assert approval(api, updated, stale, "reject")[0] == 200
    _, proposal = message(api, updated, "调整镜头表提示词：保留原构图，加一段前景遮挡", key="second")
    assert message(api, updated, "调整镜头表提示词：保留原构图，加一段前景遮挡", key="second")[1] == proposal
    assert message(api, updated, "换主题", key="second")[0] == 409
    api = ApiServer()
    assert api.route("GET", path(updated, "state"), {})[1]["pending"][0]["id"] == proposal["id"]
    assert api.route("POST", "/v1/director/confirm", {
        "id": proposal["id"], "context": revised, "confirmed": True,
    })[0] == 400
    status, change = approval(api, updated, proposal)
    assert status == 200 and change["edits"][canvas["selected"]]["sourceText"] == proposal["diff"][0]["after"]
    assert approval(api, updated, proposal) == (status, change)
    applied = {**revised, "edits": change["edits"]}
    assert approval(api, updated, proposal, "applied", context=applied)[1]["planVersion"] != updated["planVersion"]
    base = episode_series_dir({"seriesKey": canvas["seriesKey"]})
    memory = json.loads((base / "project.memory.json").read_text("utf-8"))
    assert memory["style"] == "蓝调纪实" and memory["decisions"][0]["op"] == "edit"
    assert not api.runs.all()
    assert (tmp_path / "runs" / "director-sessions.sqlite3").is_file()
    _, audit = api.route("GET", path(updated, "audit"), {})
    assert sum(event["kind"] == "confirmation" and event["actionId"] == proposal["id"] for event in audit["events"]) == 1
    assert any(event["kind"] == "canvas-receipt" for event in audit["events"])


def test_stale_canvas_receipt_stays_unresolved(board):
    api, canvas = board
    session = create(api, canvas)
    _, proposal = message(api, session, "添加场景参考图")
    status, change = approval(api, session, proposal)
    assert status == 200
    revised = {**canvas, "request": {**canvas["request"], "style": "蓝调纪实"}}
    current = create(api, revised, sessionId=session["id"], expectedPlanVersion=session["planVersion"])
    stale = {**canvas, "request": change["request"], "edits": change["edits"]}
    assert approval(api, current, proposal, "applied", context=stale)[0] == 409
    state = api.route("GET", path(current, "state"), {})[1]
    assert state["unresolved"] == [{"id": proposal["id"], "state": "applying"}]


def test_sse_model_context_budgets_and_audit(board, monkeypatch):
    api, canvas = board
    session = create(api, canvas, mode="execute")
    base = episode_series_dir({"seriesKey": canvas["seriesKey"]})
    series_budget.configure(base, limit_cny="0")
    client = SimpleNamespace(model_id="deepseek-flash", spec=SimpleNamespace(display_name="Mock"))
    monkeypatch.setattr(director_dialogue, "select_client", lambda model_id=None: client)
    monkeypatch.setattr(director_dialogue, "model_name", lambda model: model.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    _, pending = message(api, session, "添加场景参考图", key="pending")
    _, paid = message(api, session, "请查阅镜头表并写一版输入提示词", key="ask", useModel=True, reasoningEffort="max")
    assert paid["reasoningEffort"] == "max"
    assert paid["risk"] == "confirm" and paid["maxCostCny"] is None
    assert series_budget.configure(base)["spentCny"] == 0
    rounds = []
    collected = []

    def model(client, messages, *, before_request, **_options):
        before_request()
        assert client.model_parameters["reasoningEffort"] == "max"
        collected.append(messages)
        snapshot_msg = next(msg for msg in reversed(messages) if msg.get("role") == "user" and "项目快照" in str(msg.get("content")))
        rounds.append(json.loads(snapshot_msg["content"])["项目快照"])
        if len(rounds) == 1:
            name, arguments = "read_artifact", {"nodeId": canvas["selected"]}
        else:
            name, arguments = "write_prompt", {"nodeId": canvas["selected"], "prompt": "镜头向两人缓推。"}
        yield {"content": "正在查阅。", "tool_calls": [{"index": 0, "id": f"tool-{len(rounds)}",
               "function": {"name": name, "arguments": json.dumps(arguments, ensure_ascii=False)}}]}

    monkeypatch.setattr(director_dialogue, "_stream", model)
    local = serve(port=0, api=api)
    try:
        url = f"http://127.0.0.1:{local.server_address[1]}"
        data = json.dumps({"actionId": paid["id"], "expectedPlanVersion": paid["expectedPlanVersion"],
                           "idempotencyKey": "approve", "decision": "approve"}).encode()
        request = Request(url + path(session, "confirm"), data=data,
                          headers={"Content-Type": "application/json", "X-Little-Crew-Director": "1"})
        with urlopen(request, timeout=5) as response:
            assert response.status == 202
        with urlopen(url + path(session, "events"), timeout=5) as response:
            assert response.headers.get_content_type() == "text/event-stream"
            events = []
            for line in response:
                if line.startswith(b"data: "):
                    events.append(json.loads(line[6:]))
                    if events[-1]["kind"] == "done":
                        break
    finally:
        local.shutdown()
        local.server_close()
    assert [event["round"] for event in events if event["kind"] == "round"] == [1, 2]
    assert events[-1]["state"] == "completed" and events[-1]["costCny"] is None and events[-1]["unpricedRequests"] == 2
    assert all(row["L2"]["planVersion"] == session["planVersion"] and "timestamp" in row["L2"] for row in rounds)
    assert rounds[1]["L2"]["budget"]["spentCny"] == 0
    assert rounds[1]["L3"]["summary"]["awaitingConfirmation"][0]["actionId"] == pending["id"]
    assert events[-2]["value"]["diff"][0]["after"] == "镜头向两人缓推。"
    assert series_budget.configure(base)["spentCny"] == 0
    _, audit = api.route("GET", path(session, "audit"), {})
    snapshot = next(event for event in audit["events"] if event["kind"] == "context" and "exchange" in event)
    assert snapshot["contextHash"] == digest({"layers": snapshot["snapshot"], "message": snapshot["message"], "exchange": snapshot["exchange"]})
    assert not api.runs.all()


def test_context_shrinks_state_then_dialogue_and_keeps_confirmations():
    pending = [{"actionId": str(i), "op": "run"} for i in range(32)]
    query = "找雨夜车站的参考图 " + "雨" * 3980
    layers = director_context.assemble(
        {"planVersion": "version", "runId": None, "timestamp": 0,
         "plan": [{"title": "站台" * 80, "id": str(i)} for i in range(1000)],
         "nodes": {str(i): {"evidence": "证据" * 500} for i in range(300)}},
        {"scriptSummary": "站台", "assets": [{"title": "车站" * 300}] * 100},
        {"awaitingConfirmation": pending}, [{"message": "长" * 2000}] * 100,
        query, [{"title": "雨夜车站"}, {"title": "无关"}])
    assert layers["L3"]["summary"]["awaitingConfirmation"] == pending
    assert len(layers["L2"]["plan"]) < 1000
    assert director_context.json_bytes(layers["L3"]) + director_context.json_bytes(query) <= director_context.limit("dialogue")
    assert director_context.json_bytes(layers["L2"]) <= director_context.limit("live")
    assert layers["L4"][0]["title"] == "雨夜车站"


def test_p2_director_reruns_only_one_of_six_shots(board, tmp_path, monkeypatch):
    monkeypatch.setenv("LOCAL_GEN_ENDPOINT", "http://127.0.0.1:1")
    from PIL import Image

    api, canvas = board
    request = {"episodeId": "E01", "script": "[场1] 站台\n@林夏 等车。", "shotCount": 6,
               "products": ["shot.image"]}
    plan = build_engine_plan(request)
    selected = "shot.image:shot-003"
    assert len([node for node in plan["nodes"] if node["artifact"] == "shot.image"]) == 6
    calls = []

    def render(body, **_):
        calls.append(body["prompt"])
        render_path = tmp_path / f"frame-{len(calls)}.png"
        Image.new("RGB", (16, 16), "white").save(render_path)
        return render_path

    monkeypatch.setattr(api, "_workflow_image", render)
    canvas = {**canvas, "request": request, "selected": selected, "edits": {}}
    session = create(api, canvas)
    status, first = api.route("POST", "/v1/engine-workflow", {"plan": request, "confirmedHash": plan["hash"],
                                                            "seriesKey": canvas["seriesKey"]})
    assert status == 202, first

    def wait(run_id):
        deadline = monotonic() + 8
        while monotonic() < deadline:
            _, run = api.route("GET", "/v1/runs/" + run_id, {})
            if run["state"] not in ("pending", "running"):
                return run
            sleep(.025)
        pytest.fail("运行没有结束")

    baseline = wait(first["runId"])
    assert all(baseline["result"]["nodes"][f"shot.image:shot-{i:03d}"]["status"] == "ready" for i in range(1, 7)), baseline
    before = len(calls)
    _, card = message(api, session, f"重跑 {selected}")
    assert card["affected"][0]["id"] == selected and len(card["affected"]) == 1
    status, launched = approval(api, session, card)
    assert status == 202 and approval(api, session, card) == (status, launched)
    wait(launched["runId"])
    assert len(calls) == before + 1
    _, audit = api.route("GET", path(session, "audit"), {})
    assert audit["tasks"][0]["state"] == "verified"
    assert [step["id"] for step in audit["tasks"][0]["steps"]] == [selected]




def test_returning_to_same_canvas_does_not_revive_old_confirmation(board):
    api, canvas = board
    initial = create(api, canvas)
    _, proposal = message(api, initial, "添加场景参考图")
    changed = create(api, {**canvas, "request": {**canvas["request"], "style": "冷色"}},
                     sessionId=initial["id"], expectedPlanVersion=initial["planVersion"])
    back = create(api, canvas, sessionId=changed["id"], expectedPlanVersion=changed["planVersion"])
    assert back["planVersion"] != initial["planVersion"] and back["pending"][0]["stale"]
    assert approval(api, back, proposal)[0] == 409


def test_dispatch_requires_confirmation_even_in_legacy_execute_mode(board):
    api, canvas = board
    session = create(api, canvas, mode="execute")
    _, result = message(api, session, "运行选中节点", key="run")
    assert result["risk"] == "confirm" and not api.runs.all()
    assert approval(api, session, result, automatic=True)[0] == 403
    _, removal = message(api, session, "移除镜头表", key="delete")
    assert removal["risk"] == "confirm" and not removal.get("automatic")
    assert message(api, session, "确认", key="confirm-in-chat")[1]["kind"] == "clarification"
    assert {item["id"] for item in api.route("GET", path(session, "state"), {})[1]["pending"]} == {removal["id"], result["id"]}
    assert not api.runs.all()
    code, change = approval(api, session, result)
    assert code == 202 and change["runId"]
    assert len(api.runs.all()) == 1
    deadline = monotonic() + 5
    run = api.runs.get(change["runId"])
    while run.state in ("running", "pending"):
        assert monotonic() < deadline
        sleep(.025)
    assert run.state == "succeeded"


def test_stop_prevents_a_second_model_round(board, monkeypatch):
    from threading import Event

    api, canvas = board
    session = create(api, canvas)
    client = SimpleNamespace(model_id="mock", spec=SimpleNamespace(display_name="Mock"))
    monkeypatch.setattr(director_dialogue, "select_client", lambda model_id=None: client)
    monkeypatch.setattr(director_dialogue, "model_name", lambda model: model.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    first, resumed = Event(), Event()

    def model(_client, _messages, *, before_request, **_options):
        before_request()
        first.set()
        assert resumed.wait(3)
        yield {"tool_calls": [{"id": "read", "function": {"name": "read_artifact",
               "arguments": json.dumps({"nodeId": canvas["selected"]})}}]}

    monkeypatch.setattr(director_dialogue, "_stream", model)
    _, quote = message(api, session, "查镜头表", useModel=True)
    assert approval(api, session, quote)[0] == 202
    assert first.wait(3)
    assert api.route("POST", path(session, "message"), {"stopActionId": quote["id"]})[1]["state"] == "stop-requested"
    resumed.set()
    deadline = monotonic() + 3
    while True:
        _, replay = api.route("GET", path(session, "audit"), {})
        done = next((event for event in replay["events"] if event["kind"] == "done"), None)
        if done:
            break
        assert monotonic() < deadline
        sleep(.025)
    assert done["state"] == "stopped" and replay["metrics"]["unpricedRequests"] == 1
    assert all(event["kind"] != "tool" for event in replay["events"])

def test_director_imports_a_script_attachment_and_audits_its_contents(board):
    api, canvas = board
    session = create(api, canvas)
    text = "[场1] 雨夜站台\n@林夏 等车。"
    attachments = [{"kind": "text", "name": "场记.md", "text": text}]
    status, proposal = message(api, session, "编排", attachments=attachments)
    assert status == 200 and proposal["op"] == "plan", proposal
    assert approval(api, session, proposal)[1]["request"]["script"] == text
    audit = api.route("GET", path(session, "audit"), {})[1]
    assert next(event for event in audit["events"] if event["kind"] == "user")["attachments"] == attachments


def test_director_rejects_an_attachment_from_a_different_canvas(board):
    api, canvas = board
    session = create(api, canvas)
    attachment = {"kind": "node", "name": "历史镜头", "nodeId": "shot.list:foreign"}
    assert message(api, session, "看看参考内容", attachments=[attachment])[0] == 400

@pytest.mark.parametrize(("mention", "instruction"), [
    (1, "调整 @1 提示词：使用一盏侧光"),
    (1, "@1 调整提示词：使用一盏侧光"),
    ("场景参考图 · 室内：夜", "@场景参考图 · 室内：夜 调整提示词：使用一盏侧光"),
])
def test_director_reference_wins_over_same_name_and_current_selection(board, mention, instruction):
    api, canvas = board
    canvas["request"]["additions"].extend([
        {"id": "room-a", "artifact": "scene.image", "position": {"x": 0, "y": 320}},
        {"id": "room-b", "artifact": "scene.image", "position": {"x": 340, "y": 320}},
    ])
    canvas["selected"] = "scene.image:manual-room-a"
    wanted = "scene.image:manual-room-b"
    session = create(api, canvas)
    reference = {"kind": "node", "nodeId": wanted, "name": "场景参考图", "mention": mention}
    status, card = message(api, session, instruction, attachments=[reference])
    assert status == 200 and card["op"] == "edit", card
    assert card["diff"][0]["nodeId"] == wanted
    status, confirmed = approval(api, session, card)
    assert status == 200 and confirmed["edits"][wanted]["sourceText"] == "使用一盏侧光"
    assert canvas["selected"] not in confirmed["edits"]


@pytest.mark.parametrize("mentions", [(1, 2), ("终稿剧本 → 原稿", "镜头表")])
def test_director_node_references_can_describe_two_ends_and_reject_unbound_alias(board, mentions):
    api, canvas = board
    endpoint = "script.final:manual-script"
    canvas["request"]["additions"].append({"id": "script", "artifact": "script.final", "position": {"x": 0, "y": 320}})
    session = create(api, canvas)
    left, right = mentions
    references = [{"kind": "node", "nodeId": endpoint, "name": "终稿剧本", "mention": left},
                  {"kind": "node", "nodeId": canvas["selected"], "name": "镜头表", "mention": right}]
    status, card = message(api, session, f"连接 @{left} → @{right}", key="link", attachments=references)
    assert status == 200 and card["op"] == "link", card
    assert approval(api, session, card)[1]["request"]["links"][-1] == {"from": endpoint, "to": canvas["selected"]}
    assert message(api, session, "运行 @3", key="bad", attachments=references)[0] == 400


def test_journal_redacts_pasted_credentials_and_replays_rich_messages(board):
    api, canvas = board
    session = create(api, canvas)
    fake = "mock-private-fixture"
    assert message(api, session, f'请查看 {{"key":"{fake}"}}', key="redaction")[0] == 200
    assert message(api, session, "查看当前节点", key="inspection")[1]["kind"] == "inspect"
    journal = api.director_sessions.journal
    journal.emit(session["id"], {"kind": "sources", "sources": [{"id": "mock", "title": "样例剧本"}]})
    journal.emit(session["id"], {"kind": "artifact", "runId": "recorded-run", "nodeId": canvas["selected"]})
    with journal.connect() as db:
        records = db.execute("SELECT payload FROM events WHERE session = ?", (session["id"],)).fetchall()
    assert all(fake not in record[0] for record in records)
    _, state = api.route("GET", path(session, "state"), {})
    assert any(row.get("messageId") == "redaction" and "[已隐藏]" in row["message"] for row in state["recent"] if row["kind"] == "user")
    inspection = next(event for event in state["presentation"] if event.get("messageId") == "inspection")
    sources, artifact = state["presentation"][-2:]
    assert inspection["value"]["target"] == canvas["selected"]
    assert sources["sources"][0]["title"] == "样例剧本"
    assert artifact["runId"] == "recorded-run"


def test_director_selected_nodes_filter_plan_and_ack_succeeds(board):
    api, canvas = board
    session = create(api, canvas)
    script_text = "[场1] 走廊\n洛野：别走。\n苏白粥：回头看了一眼。"
    status, card = message(
        api, session, "请根据我上传的剧本编排完整工作流",
        attachments=[{"kind": "text", "name": "ep1.txt", "text": script_text}],
        useModel=False,
    )
    assert status == 200 and card["kind"] == "proposal" and card["op"] == "plan", card
    assert all(item.get("defaultSelected") is True for item in card["affected"]), card["affected"]
    # Deselect scene.image and shot.list; keep script.final and character.sheet
    kept = [item["id"] for item in card["affected"]
            if item["id"].startswith(("script.final:", "character.sheet:"))]
    assert len(kept) == 2
    status, applied = approval(api, session, card, selectedNodeIds=kept)
    assert status == 200 and applied["op"] == "plan", applied
    from little_crew.runtime.engine_canvas import build_engine_plan
    filtered_plan = build_engine_plan(applied["request"])
    assert filtered_plan["hash"] == applied["nextPlanHash"]
    filtered_artifacts = {n["artifact"] for n in filtered_plan["nodes"]}
    assert "shot.list" not in filtered_artifacts and "scene.image" not in filtered_artifacts
    assert {"script.final", "character.sheet"} <= filtered_artifacts
    ack_status, ack_body = api.route("POST", path(session, "confirm"), {
        "actionId": card["id"], "decision": "applied", "idempotencyKey": "ack-filtered",
        "context": {**canvas, "request": applied["request"], "edits": applied["edits"]},
    })
    assert ack_status == 200 and ack_body["state"] == "applied", ack_body


def test_director_uploaded_script_blocks_new_episode_tool_and_redirects(board, monkeypatch):
    api, canvas = board
    session = create(api, canvas)
    # Turn 1 uploads a script; Turn 2 asks a follow-up without re-uploading
    status, _ = message(api, session, "先看看这份剧本设定", key="t1",
                        attachments=[{"kind": "text", "name": "script.txt", "text": "[场1] 天台\n洛野：风好大。"}],
                        useModel=False)
    assert status == 200

    harness = api.director
    from little_crew.runtime import director_dialogue
    seen_tools = {}

    def fake_run_dialogue(client, msg, observe, history, handlers, emit, *, mode, check=None,
                          recent_turns=None, blocked_type=ValueError, disabled_tools=None):
        seen_tools["disabled"] = disabled_tools
        res = handlers["propose_episode_brief"](format="短剧", theme="误开新集测试", preproduction=True)
        emit({"kind": "result", "value": res})

    monkeypatch.setattr(director_dialogue, "run_dialogue", fake_run_dialogue)
    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="deepseek-flash", spec=SimpleNamespace(display_name="DeepSeek", backends=[SimpleNamespace(endpoint="https://x", path="/chat/completions")]),
    ))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _c: "h")
    monkeypatch.setattr(director_dialogue, "reasoning_effort", lambda _m, _v, **_k: "low")

    offer = harness.model_offer(
        {"context": canvas, "message": "帮我把这个剧本铺开完整工作流", "directorMode": "orchestration"},
        attachments=[{"kind": "text", "name": "script.txt", "text": "[场1] 天台\n洛野：风好大。"}],
    )
    events = []
    harness.model_reply({"id": offer["id"], "context": canvas, "confirmed": True}, events.append)
    assert "propose_episode_brief" in (seen_tools.get("disabled") or set())
    result_event = next(e for e in events if e["kind"] == "result")["value"]
    assert result_event["op"] == "plan", result_event
    assert "天台" in result_event["reply"] or "不会新建分集" in result_event["reply"]


def test_blank_episode_routes_brief_to_current_episode_plan(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    api = ApiServer()
    blank_canvas = {
        "request": {"episodeId": "E01", "script": "", "manual": True},
        "seriesKey": "53ab651d-6dec-47e2-8a0b-aa03dff85e17",
        "nextEpisodeId": "E02",
        "edits": {},
    }
    session = create(api, blank_canvas)
    code, card = message(api, session, "做一个 60 秒公益广告", useModel=False)
    assert code == 200 and card["kind"] == "proposal", card
    assert card["op"] == "plan", card
    status, applied = approval(api, session, card)
    assert status == 200 and applied["op"] == "plan", applied
    assert applied["request"]["episodeId"] == "E01"

    from little_crew.runtime import director_dialogue

    def fake_brief_tool(client, msg, observe, history, handlers, emit, *, mode, check=None,
                        recent_turns=None, blocked_type=ValueError, disabled_tools=None):
        res = handlers["propose_episode_brief"](format="短剧", theme="空白画布测试", preproduction=True)
        emit({"kind": "result", "value": res})

    monkeypatch.setattr(director_dialogue, "run_dialogue", fake_brief_tool)
    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="deepseek-flash", spec=SimpleNamespace(display_name="DeepSeek", backends=[SimpleNamespace(endpoint="https://x", path="/chat/completions")]),
    ))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _c: "h")
    monkeypatch.setattr(director_dialogue, "reasoning_effort", lambda _m, _v, **_k: "low")

    offer = api.director.model_offer(
        {"context": blank_canvas, "message": "帮我从零建立一个短剧工作流", "directorMode": "orchestration"},
    )
    events = []
    api.director.model_reply({"id": offer["id"], "context": blank_canvas, "confirmed": True}, events.append)
    result_event = next(e for e in events if e["kind"] == "result")["value"]
    assert result_event["op"] == "plan", result_event
    status2, applied2 = api.director.apply({"id": result_event["id"], "confirmed": True, "context": blank_canvas})
    assert status2 == 200 and applied2["op"] == "plan", applied2
    assert applied2["request"]["episodeId"] == "E01"


@pytest.mark.parametrize("keep_storyboard", [False, True])
def test_brief_partial_selection_respects_deferred_products(board, film_extension, keep_storyboard):
    api, canvas = board
    canvas.update(edits={}, selected=None, editingBackend="openfilm")
    canvas["request"]["additions"] = []
    brief = dict(format="短剧", theme="夜航", style="", seconds=60, audience="", preproduction=False)
    card = api.director._propose_current_episode_production(brief, canvas, build_engine_plan(canvas["request"])["hash"])
    by_type = {item["id"].split(":")[0]: item for item in card["affected"]}
    assert by_type["shot.list"]["id"] in by_type["episode.master"]["requires"]
    assert "review.verdict" not in by_type and "shot.voice" not in by_type
    selected = {"script.draft", "script.planning", "script.final", "character.sheet", "scene.library"}
    if keep_storyboard:
        selected.update({"shot.list", "episode.master"})
    code, applied = api.director.apply({"id": card["id"], "context": canvas, "confirmed": True,
                                        "selectedNodeIds": [by_type[k]["id"] for k in selected]})
    assert code == 200
    plan = build_engine_plan(applied["request"])
    assert {node["artifact"] for node in plan["nodes"]} == selected
    assert plan["hash"] == applied["nextPlanHash"]
    assert plan["awaitingStoryboard"] is keep_storyboard
    deferred = {"shot.voice", "review.verdict", "review.precompose", "compliance.report", "shot.video", "shot.image"}
    products = set(applied["request"]["products"])
    assert (deferred <= products if keep_storyboard else not deferred & products)
    assert applied["request"]["voice"] is keep_storyboard
    if not keep_storyboard:
        assert products == selected
        with_roster = build_engine_plan({**applied["request"], "characterRoster": ["林夏"]})
        assert {node["artifact"] for node in with_roster["nodes"]} == selected
    assert not api.runs.all()


def test_deselecting_scene_image_drops_it_but_keeps_deferred_products(film_extension, tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    api = ApiServer()
    canvas = {
        "request": {"episodeId": "E01", "script": "", "manual": True},
        "seriesKey": "53ab651d-6dec-47e2-8a0b-aa03dff85e17",
        "nextEpisodeId": "E02",
        "edits": {},
    }
    session = create(api, canvas)
    script_text = "[场1] 走廊\n洛野：走吧。\n苏白粥：好。"
    code, card = message(
        api, session, "按剧本建工作流",
        attachments=[{"kind": "text", "name": "ep1.txt", "text": script_text}],
        useModel=False,
    )
    assert code == 200 and card["kind"] == "proposal" and card["op"] == "plan", card
    # Ensure scene.image is currently in card affected and deselect it
    assert any(item["id"].startswith("scene.image:") for item in card["affected"]), card["affected"]
    kept = [item["id"] for item in card["affected"] if not item["id"].startswith("scene.image:")]
    status, applied = approval(api, session, card, selectedNodeIds=kept)
    assert status == 200 and applied["op"] == "plan", applied
    products = applied["request"]["products"]
    assert "scene.image" not in products
    # Deferred post-storyboard products not yet materialized on the initial canvas must remain preserved
    assert {"shot.image", "shot.video", "episode.master"} <= set(products)


@pytest.mark.parametrize("placement", ["before", "after", "long", "retry"])
def test_pasted_script_can_build_current_canvas_without_upload(board, monkeypatch, placement):
    api, canvas = board
    canvas.update(selected=None, edits={})
    canvas["request"]["additions"] = []
    session = create(api, canvas)
    prose = "车快到了。雨点落在车窗上。\n她抬起头，望向站台。\n" * (190 if placement == "long" else 1) + "末段原文。"
    instruction = "这个剧本进行工作流搭建"
    text = prose + "\n" + instruction
    if placement == "before":
        instruction = "帮我根据下面的剧本搭建工作流："
        text = instruction + "\n" + prose
    if placement == "retry":
        # Old clients persisted the entire chat message, without an attachment.
        with api.director_sessions.journal.connect(write=True) as db:
            api.director_sessions.journal.append(db, session["id"], {
                "kind": "user", "message": text, "messageId": "previous", "attachments": [],
                "planVersion": session["planVersion"]})
            api.director_sessions.journal.append(db, session["id"], {
                "kind": "error", "reply": "缺少附件", "planVersion": session["planVersion"]})
        text = instruction = "继续"

    requests = []

    def stream(client, messages, *, before_request, **_):
        before_request()
        requests.append(messages)
        if len(requests) == 1:
            name, args = "read_attachment", {"index": 0, "offset": max(0, len(prose) - 12)}
        else:
            name = "edit_canvas"
            args = ({"template": "script_to_storyboard"} if placement == "before" else
                    {"operations": [{"op": "plan", "useUploadedScript": True, "scriptMode": "direct"}]})
        yield {"tool_calls": [{"id": str(len(requests)), "function": {"name": name, "arguments": json.dumps(args)}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    code, reply = message(api, session, text, workflowVersion=2, preferModel=True, modelId="fixture", automation="suggest")
    assert code == 200 and reply["kind"] == "model-running"
    deadline = monotonic() + 6
    while (state := api.director_sessions.state(session["id"]))["running"]:
        assert monotonic() < deadline
        sleep(.01)
    prompt = json.loads([m for m in requests[0] if m["role"] == "user"][-1]["content"])
    assert prompt["用户需求"] == instruction
    read = json.loads(next(m["content"] for m in requests[1] if m["role"] == "tool"))
    assert read["excerpt"] == prose[-12:]
    card, = state["pending"]
    assert not card["autoRun"]
    status, applied = approval(api, session, card)
    assert status == 200
    assert applied["request"]["script"] == prose and applied["request"]["episodeId"] == "E01"
    assert build_engine_plan(applied["request"])["nodes"] and not api.runs.all()


def test_inline_manuscript_boundaries():
    split = director_context.pasted_script
    assert split("搭建工作流") is None
    assert split("这个工作流怎么搭建？\n有几个模型？") is None
    assert split("怎么搭建这个工作流\n需要建几个节点？\n预演能跳过吗？") is None
    assert split("读一遍这份资料\n小林：帮我搭建工作流。") is None
    assert split("剧本：\n站台\n帮我搭建工作流") == ("帮我搭建工作流", "站台")
    assert split("根据剧本生成分镜：\r\n甲：走吧。\r\n乙：好。") == ("根据剧本生成分镜：", "甲：走吧。\r\n乙：好。")


def season_board(canvas, episode="E02"):
    ctx = {k: canvas[k] for k in ("edits", "seriesKey")}
    ctx.update(request={**canvas["request"], "episodeId": episode}, boardId="board-" + episode)
    return {"context": ctx, "confirmedHash": build_engine_plan(ctx["request"])["hash"]}


def test_season_only_same_project_known_plan_and_explicit_goal(board):
    api, canvas = board
    url = path(create(api, canvas), "season")
    snapshot = season_board(canvas)
    status, overview = api.route("POST", url, {**snapshot, "op": "inspect"})
    assert status == 200 and overview["episodeId"] == "E02" and overview["total"] == 2, overview
    assert "林夏" not in json.dumps(overview, ensure_ascii=False)
    bad = [
        {"confirmedHash": "old"},
        {"context": {**snapshot["context"], "seriesKey": "other"}},
        {"context": {**snapshot["context"], "selected": canvas["selected"]}},
        {"op": "preview", "goal": "delete"},
        {"op": "preview", "goal": "failed"},
        {"op": "preview", "goal": "scenes"},
    ]
    for override in bad:
        assert api.route("POST", url, {**snapshot, "op": "inspect", **override})[0] == 400


def test_season_explicit_confirmation_bound_and_once(board, monkeypatch):
    api, canvas = board
    session = create(api, canvas)
    url = path(session, "season")
    calls = []

    def submit(method, endpoint, data, **kwargs):
        calls.append((endpoint, data))
        return 202, {"runId": "run02", "nodeScope": {"target": data["target"]}}

    monkeypatch.setattr(api.director_sessions.harness, "_dispatch", submit)
    payload = {**season_board(canvas), "goal": "storyboard"}
    status, preview = api.route("POST", url, {**payload, "op": "preview"})
    assert status == 200 and preview["affected"], preview
    dispatch = {**payload, "op": "dispatch", "ticket": preview["ticket"], "confirmed": True}
    for override in ({"confirmed": False}, {"automatic": True}, season_board(canvas, "E03"),
                     {"context": {**payload["context"], "edits": {}}}, {"goal": "failed"}):
        assert api.route("POST", url, {**dispatch, **override})[0] == 400
    assert not calls
    status, result = api.route("POST", url, dispatch)
    assert status == 200 and result["runId"] == "run02", result
    assert api.route("POST", url, dispatch) == (status, result)
    assert len(calls) == 1
    endpoint, data = calls[0]
    assert endpoint == "/v1/engine-workflow" and data["plan"]["episodeId"] == "E02"
    assert data["target"] == canvas["selected"] and data["boardId"] == "board-E02"
    kinds = [e["kind"] for e in api.director_sessions.journal.events(session["id"], 0, audit=True)]
    assert kinds[-3:] == ["season-preview", "season-confirm", "season-dispatch"]


def test_season_two_local_episodes_use_independent_runs(board):
    api, canvas = board
    session = create(api, canvas)
    url = path(session, "season")
    runs = {}
    for episode in ("E01", "E02"):
        payload = {**season_board(canvas, episode), "goal": "storyboard"}
        code, preview = api.route("POST", url, {**payload, "op": "preview"})
        assert code == 200 and preview["cost"]["status"] == "local", preview
        code, submitted = api.route("POST", url, {**payload, "op": "dispatch", "confirmed": True,
                                                  "ticket": preview["ticket"]})
        assert code == 200, submitted
        runs[episode] = submitted["runId"]
    assert len(set(runs.values())) == 2
    for episode, run_id in runs.items():
        deadline = monotonic() + 10
        while api.runs.get(run_id).state in {"pending", "running"}:
            assert monotonic() < deadline
            sleep(.02)
        payload = season_board(canvas, episode)
        _, report = api.route("POST", url, {**payload, "op": "inspect"})
        assert report["ready"] == 1 and not report["active"], report
        code, error = api.route("POST", url, {**payload, "op": "preview", "goal": "storyboard"})
        assert code == 400 and "已就绪" in error["error"]
        payload["context"]["edits"] = {canvas["selected"]: {"sourceText": "更改了分镜输入"}}
        _, report = api.route("POST", url, {**payload, "op": "inspect"})
        assert report["stale"] == 1 and report["ready"] == 0, report
        api.director_sessions.run_finished(run_id)
    events = api.director_sessions.journal.events(session["id"], 0, audit=True)
    verified = [e for e in events if e["kind"] == "season-result"]
    assert len(verified) == 2
    assert {e["episodeId"]: e["runId"] for e in verified if e["state"] == "verified"} == runs


def test_season_status_change_requires_new_preview(board, monkeypatch):
    api, canvas = board
    url = path(create(api, canvas), "season")
    payload = {**season_board(canvas), "goal": "storyboard"}
    _, preview = api.route("POST", url, {**payload, "op": "preview"})
    harness = api.director_sessions.harness
    observe = harness.observe
    failed = {canvas["selected"]: {"status": "failed", "error": "镜头为空", "runId": "old"}}
    monkeypatch.setattr(harness, "observe", lambda *args: {**observe(*args), "nodes": failed})
    code, error = api.route("POST", url, {**payload, "op": "dispatch", "confirmed": True, "ticket": preview["ticket"]})
    assert code == 400 and "状态" in error["error"]
    _, info = api.route("POST", url, {**payload, "op": "inspect"})
    assert info["issue"] == "镜头为空" and info["failed"] == 1
    code, retry = api.route("POST", url, {**payload, "op": "preview", "goal": "failed"})
    assert code == 200 and retry["target"] == "镜头表", retry
    assert not api.runs.all()


def test_season_interruption_and_expired_ticket_block_submit(board, monkeypatch):
    api, canvas = board
    url = path(create(api, canvas), "season")
    payload = {**season_board(canvas), "goal": "storyboard"}
    _, preview = api.route("POST", url, {**payload, "op": "preview"})
    with api.director_sessions.journal.connect(write=True) as db:
        db.execute("UPDATE season_tickets SET expires=0 WHERE ticket=?", (preview["ticket"],))
    code, error = api.route("POST", url, {**payload, "op": "dispatch", "confirmed": True, "ticket": preview["ticket"]})
    assert code == 400 and "过期" in error["error"]
    harness = api.director_sessions.harness
    observe = harness.observe
    interrupted = {"previousPlan": False, "state": "interrupted", "activeNodeIds": []}
    monkeypatch.setattr(harness, "observe", lambda *args: {**observe(*args), "runs": [interrupted]})
    assert api.route("POST", url, {**payload, "op": "inspect"})[1]["interrupted"]
    assert api.route("POST", url, {**payload, "op": "preview"})[0] == 400
    assert not api.runs.all()


@pytest.mark.parametrize("backend", ["openfilm", "jianying"])
def test_director_handoff_waits_for_verified_preview(board, monkeypatch, backend):
    from little_crew.runtime import director_film, jianying_plugin, openfilm_plugin
    monkeypatch.setattr(openfilm_plugin, "editor_enabled", lambda: backend == "openfilm")
    monkeypatch.setattr(jianying_plugin, "enabled", lambda: backend == "jianying")
    api, canvas = board
    canvas["boardId"] = "film1"
    canvas["editingBackend"] = backend
    session = create(api, canvas)
    sessions = api.director_sessions

    def stream(client, messages, *, before_request, **kwargs):
        before_request()
        yield {"tool_calls": [{"id": "1", "function": {"name": "handoff_editor",
                              "arguments": json.dumps({"brief": "前慢后快"})}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    code, reply = message(api, session, "请剪辑本集", workflowVersion=2, modelId="fixture", preferModel=True)
    assert code == 200 and reply["kind"] == "model-running"
    deadline = monotonic() + 6
    while (state := sessions.state(session["id"]))["running"]:
        assert monotonic() < deadline
        sleep(.01)
    offer = state["recent"][-1]
    assert offer.get("editorBrief") == "前慢后快" and not api.runs.all(), offer
    body = dict(scope=json.dumps([canvas["seriesKey"], "film1", "m"]), editorTask=offer["editorTask"])
    with pytest.raises(ValueError, match="本项目未选择"):
        if backend == "jianying":
            director_film.dispatch(sessions, {**body, "action": "editor_native"}, lambda: pytest.fail("wrong editor"))
        else:
            director_film.dispatch_jianying(sessions, {**body, "action": "prepare"}, lambda: pytest.fail("wrong editor"))
    if backend == "jianying":
        def jy(action, **params):
            receipt = dict(ticket="abc", status="prepared")
            if action == "collect":
                receipt.update(status="preview", video="/v1/workflow-media/v.mp4", duration=2)
            return director_film.dispatch_jianying(sessions, {**body, "action": action, **params}, lambda: receipt)

        with pytest.raises(ValueError, match="画布"):
            jy("prepare", scope='[null,"wrong",""]')
        jy("prepare")
        with pytest.raises(ValueError, match="不匹配"):
            jy("submit", ticket="not-approved")
        jy("submit", ticket="abc")
        assert sessions.state(session["id"])["recent"][-1] == offer
        jy("collect", ticket="abc")
        jy("collect", ticket="abc")
        final = sessions.state(session["id"])
        assert sum(bool(r.get("filmVideo")) for r in final["recent"]) == 1
        assert "剪映预览" in final["recent"][-1]["reply"]
        return

    def call(action, result, **params):
        return director_film.dispatch(sessions, {**body, "action": action, **params}, lambda: result)

    with pytest.raises(ValueError, match="画布"):
        call("editor_native", {}, scope='[null,"wrong",""]')
    call("editor_native", dict(ticket="ticket", model="fixture", calls=1, before=3, after=2))
    with pytest.raises(ValueError, match="不属于"):
        call("editor_copy", {}, ticket="wrong")
    call("editor_copy", dict(project="copy1"), ticket="ticket")
    status = dict(mode="preview", status="done", seconds=2.0, id="job", previewDigest="abc", video="/v1/workflow-media/v.mp4")
    call("status", {**status, "stale": True}, project="copy1")
    assert sessions.state(session["id"])["recent"][-1] == offer
    for _ in range(2):
        call("status", status, project="copy1")
    call("editor_verdict", dict(calls=1, model="fixture", findings=[dict(action="trim")]), project="copy1", job="job")
    final = sessions.state(session["id"])
    assert sum(bool(r.get("filmVideo")) for r in final["recent"]) == 1
    assert "调整剪点 1 镜" in final["recent"][-1]["reply"]
    assert all(t["phase"] == "completed" for t in final["goals"])


def test_director_free_creation_partial_confirmation_preserves_canvas(board, monkeypatch):
    from little_crew.runtime.director_canvas_view import catalog
    from little_crew.agent.workbench_director import WORKFLOW_TOOLS

    api, canvas = board
    assert catalog()["freeCreation"]["video"]["artifact"] == "shot.video"
    tool = next(tool["function"] for tool in WORKFLOW_TOOLS if tool["function"]["name"] == "edit_canvas")
    assert "freeCreation" in tool["parameters"]["properties"]["operations"]["items"]["properties"]
    session = create(api, canvas)

    def stream(client, messages, *, before_request, **_):
        before_request()
        assert "freeCreation" in messages[0]["content"]
        ops = [
            {"op": "add", "artifact": "script.draft", "freeCreation": True, "ref": "words"},
            {"op": "edit", "nodeId": "$words", "patch": {"sourceText": "雨夜车站，女孩撑伞等车"}},
            {"op": "add", "artifact": "shot.image", "freeCreation": True, "ref": "poster"},
            {"op": "link", "sourceId": "$words", "targetId": "$poster"},
            {"op": "add", "artifact": "shot.video", "freeCreation": True, "ref": "clip"},
            {"op": "link", "sourceId": "$poster", "targetId": "$clip"},
        ]
        yield {"tool_calls": [{"id": "free", "function": {"name": "edit_canvas",
                               "arguments": json.dumps({"operations": ops})}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    code, reply = message(api, session, "帮我搭一条文字到图片再到视频的自由创作链路", workflowVersion=2,
                          preferModel=True, modelId="fixture", automation="suggest")
    assert code == 200 and reply["kind"] == "model-running"
    deadline = monotonic() + 6
    while (state := api.director_sessions.state(session["id"]))["running"]:
        assert monotonic() < deadline
        sleep(.01)
    card, = state["pending"]
    image = next(entry for entry in card["affected"] if entry["title"] == "图片")
    assert image["requires"] and not card["autoRun"]
    code, change = approval(api, session, card, selectedNodeIds=[image["id"]])
    assert code == 200, change
    plan = build_engine_plan(change["request"])
    free = [n for n in plan["nodes"] if n.get("freeCreation")]
    assert [n["title"] for n in free] == ["文字", "图片"]
    assert all("shotNumber" not in n["params"] for n in free)
    assert len(plan["nodes"]) == 4 and change["edits"][free[0]["id"]]["sourceText"].startswith("雨夜")
    assert change["edits"][canvas["selected"]] == canvas["edits"][canvas["selected"]]
    assert not api.runs.all()


def test_director_animate_selected_image_only(board):
    from little_crew.runtime.director_batch import propose_batch_changes
    api, canvas = board
    canvas["request"]["additions"].append({"id": "img", "artifact": "shot.image", "freeCreation": True,
                                           "position": {"x": 1, "y": 2}})
    img = "shot.image:manual-img"
    ops = [{"op": "add", "ref": "target", "artifact": "shot.video", "freeCreation": True},
           {"op": "link", "sourceId": img, "targetId": "$target"},
           {"op": "edit", "nodeId": "$target", "patch": {"sourceText": "保持面部一致，头发轻轻飘动"}}]
    card = propose_batch_changes(api.director, canvas, ops, restricted_targets={img})
    code, result = api.director.apply({"id": card["id"], "context": canvas, "confirmed": True})
    assert code == 200
    plan = build_engine_plan(result["request"])
    video = next(n for n in plan["nodes"] if n["artifact"] == "shot.video")
    assert any(edge["from"] == img and edge["to"] == video["id"] for edge in plan["edges"])
    for operation in (
        {"op": "edit", "nodeId": canvas["selected"], "patch": {"sourceText": "unexpected"}},
        {"op": "edit", "nodeId": "$target", "patch": {"videoInput": "text"}},
        {"op": "add", "artifact": "review.verdict", "freeCreation": True},
        {"op": "add", "artifact": "shot.image", "freeCreation": True, "shotNumber": 1},
    ):
        with pytest.raises(ValueError):
            propose_batch_changes(api.director, canvas, ops + [operation], restricted_targets={img})
    assert not api.runs.all()


@pytest.mark.parametrize("mode", ["click", "model", "stale", "unresolved", "missing_check", "invalid", "tamper", "group", "group_unresolved", "automatic_proposal", "automatic_group"])
def test_director_visual_repair(board, tmp_path, monkeypatch, mode):
    from PIL import Image
    from little_crew.models.spec import Backend, BackendKind
    from little_crew.runtime.node_workflow_media import publish_image
    from little_crew.runtime.workflow_engines import image

    api, canvas = board
    target = "scene.image:manual-shot"
    picture = tmp_path / "test.png"
    Image.new("RGB", (64, 32), "blue").save(picture)
    root = tmp_path / "outputs" / "_workflow_media"
    root.mkdir(exist_ok=True, parents=True)
    reference = publish_image(root, picture).split("/")[-1]
    canvas.update(boardId="board1", selected=target, request={"episodeId": "E01", "manual": True,
        "additions": [{"id": "shot", "artifact": "scene.image", "position": {"x": 0, "y": 0}}]},
        edits={target: {"sourceText": "候车室", "inputMode": "manual", "vision": True, "visionModel": "vlm-judge-cloud",
                        "checkConsistency": True, "referenceImages": [reference]}})
    backend = Backend(BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture")
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: backend)
    renders = []

    def render(body, **kwargs):
        renders.append(body)
        Image.new("RGB", (64, 32), "red" if len(renders) == 1 else "green").save(picture)
        return picture

    class Vision:
        configured = True

        def __init__(self, *args, **kwargs):
            pass

        def chat_image(self, *args, **kwargs):
            return '{"observations":[{"image":1,"details":"蓝色"}],"optimizedPrompt":"保留蓝色"}'

    def review(run, value):
        issues = [{"sample": "产物", "category": "other", "problem": "偏色", "suggestion": "还原蓝色"},
                  {"sample": "产物", "category": "scene", "problem": "窗户错位", "suggestion": "窗口移向左侧"}]
        if mode in ("automatic_proposal", "automatic_group"):
            issues[0]["severity"] = "minor" if mode == "automatic_proposal" else "major"
            issues[1]["severity"] = "major"
        bad = mode in ("unresolved", "group_unresolved") or len(renders) == 1
        return {**value, "consistencyReview": {"verdict": "revise" if bad else "pass", "samples": ["产物"],
                "model": run.node["visionModel"], "findings": issues if bad else []}}

    monkeypatch.setattr(api, "_workflow_image", render)
    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)
    monkeypatch.setattr(image, "review_generated_reference", review)
    monkeypatch.setattr("little_crew.runtime.node_workflow.review_generated_reference", review, raising=False)

    def finish(run_id):
        run = api.runs.get(run_id)
        deadline = monotonic() + 8
        while run.state in ("pending", "running"):
            assert monotonic() < deadline
            sleep(.01)
        assert run.state == "succeeded", run.as_dict()
        return run.result["nodes"][target]

    def generate():
        status, result = api.route("POST", "/v1/engine-workflow", {**canvas, "plan": canvas["request"],
            "confirmedHash": build_engine_plan(canvas["request"])["hash"], "target": target,
            "force": True, "confirmModelUse": True})
        assert status == 202, result
        return finish(result["runId"])

    if mode in ("automatic_proposal", "automatic_group"):
        session = create(api, canvas)
        rounds = []

        def stream(client, messages, *, before_request, **_):
            before_request()
            rounds.append(messages)
            if len(rounds) == 1:
                args = {"action": "run", "nodeId": target, "continueGoal": True}
                yield {"tool_calls": [{"id": "run", "function": {"name": "run_nodes", "arguments": json.dumps(args)}}]}
            else:
                yield {"content": "已核验本次返工。"}

        monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
            model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
        monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
        monkeypatch.setattr(director_dialogue, "_stream", stream)
        code, started = message(api, session, "生成候车室并核对窗户", workflowVersion=2, preferModel=True,
                                modelId="fixture", automation="authorized")
        assert code == 200 and started["kind"] == "model-running"

        def wait_phase(phase):
            deadline = monotonic() + 8
            while True:
                snapshot = api.director_sessions.state(session["id"])
                if snapshot["goals"][0]["phase"] == phase and not snapshot["running"]:
                    return snapshot
                assert monotonic() < deadline, snapshot["goals"][0]
                sleep(.02)

        first, = wait_phase("waiting_approval")["pending"]
        code, start = approval(api, session, first)
        assert code == 202, start
        record = finish(start["runId"])
        state = wait_phase("waiting_approval")
        card, = state["pending"]
        assert card["op"] == "rework" and card["riskTier"] == "high" and not card["autoRun"]
        assert card["adjustment"] == {"nodeId": target, "revision": record["mediaRevision"],
                                      "report": "consistencyReview", "index": "all" if mode == "automatic_group" else 1}
        assert len(renders) == 1 and len(rounds) == 1
        api.director_sessions.run_finished(start["runId"])
        assert len(api.director_sessions.state(session["id"])["pending"]) == 1
        assert approval(api, session, card, automatic=True)[0] in (400, 403)
        assert len(renders) == 1
        code, repair = approval(api, session, card, selectedNodeIds=[target])
        assert code == 202, repair
        finish(repair["runId"])
        wait_phase("completed")
        assert len(renders) == 2 and len(rounds) == 2
        assert target in str(rounds[-1])
        return

    original = generate()
    revision = original["mediaRevision"]
    session = create(api, canvas)
    pointer = {"nodeId": target, "report": "consistencyReview", "index": 1, "revision": revision}
    group = mode.startswith("group")
    if group:
        pointer["index"] = "all"
    if mode == "invalid":
        for i, patch in enumerate([{"index": True}, {"index": 2}, {"report": "unreviewed"},
                                   {"suggestion": "替换画面"}, {"revision": "0" * 64}]):
            code, error = message(api, session, "预览返工", key=f"invalid-{i}", workflowVersion=2,
                                  directorMode="orchestration", visualRepair={**pointer, **patch})
            assert code == 400, error
        assert not api.director_sessions.state(session["id"])["pending"] and len(renders) == 1
        return
    if mode == "model":
        def stream(client, messages, *, before_request, **_):
            before_request()
            if not any(m.get("role") == "tool" for m in messages):
                name, args = "read_artifact", {"nodeId": target}
            else:
                assert revision in str(messages) and "窗户错位" in str(messages)
                name, args = "run_nodes", {"nodeId": target, "action": "repair", "revision": revision,
                                           "report": "consistencyReview", "findingIndex": 1}
            yield {"tool_calls": [{"id": name, "function": {"name": name, "arguments": json.dumps(args)}}]}

        monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
            model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
        monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
        monkeypatch.setattr(director_dialogue, "_stream", stream)
        code, reply = message(api, session, "按抽检意见只修窗户错位", workflowVersion=2,
                              preferModel=True, modelId="fixture", automation="authorized")
        assert code == 200 and reply["kind"] == "model-running", reply
        deadline = monotonic() + 6
        while (state := api.director_sessions.state(session["id"]))["running"]:
            assert monotonic() < deadline
            sleep(.01)
        card, = state["pending"]
    else:
        code, card = message(api, session, "只修候车室的窗户", workflowVersion=2, directorMode="orchestration",
                             visualRepair=pointer, automation="authorized")
        assert code == 200 and card["kind"] == "proposal", card
    assert card["risk"] == "confirm" and card["highRisk"] and not card["autoRun"] and len(renders) == 1
    assert card["nodeExecution"] == {"target": target, "reuseInputs": True}
    if mode == "tamper":
        code, error = approval(api, session, card, selectedNodeIds=[target, "other"])
        assert code == 400 and len(renders) == 1, error
        return
    assert [a["id"] for a in card["affected"]] == [target]
    assert "窗口移向左侧" in str(card["diff"]) and ("还原蓝色" in str(card["diff"])) == group
    if mode == "stale":
        generate()
        code, error = approval(api, session, card)
        assert code == 400 and "已变化" in str(error) and len(renders) == 2
        return
    if mode == "missing_check":
        monkeypatch.setattr("little_crew.runtime.generation_quality.compare_repair", lambda *_: None)
    assert approval(api, session, card, automatic=True)[0] in (400, 403)
    assert len(renders) == 1
    code, change = approval(api, session, card, selectedNodeIds=[target])
    assert code == 202, change
    result = finish(change["runId"])
    assert result["repairAttempt"] == 1 and len(renders) == 2
    assert "窗口移向左侧" in renders[-1]["prompt"] and ("还原蓝色" in renders[-1]["prompt"]) == group
    assert result["mediaRevision"] != revision
    task = api.route("GET", "/v1/director/tasks/" + change["runId"], {})[1]
    if group:
        assert task["steps"][0]["repairCheck"]["count"] == 2
        assert task["steps"][0]["repairRevision"] == result["mediaRevision"]
    expected = {"unresolved": "same_category", "group_unresolved": "same_category",
                "missing_check": "unverified"}.get(mode, "sample_pass")
    assert task["state"] == ("verified" if expected == "sample_pass" else "unverified"), task
    assert task["steps"][0]["repairCheck"]["status"] == expected
    assert approval(api, session, card, selectedNodeIds=[target])[1]["runId"] == change["runId"]
    assert len(renders) == 2


def test_frame_queue_only_reworks_requested_shot_and_checks_latest_report(board, tmp_path, monkeypatch):
    from PIL import Image
    from little_crew.models.spec import Backend, BackendKind

    api, canvas = board
    target = "shot.image:shot-001"
    request = {"episodeId": "E01", "script": "[场1] 灯塔\n@林夏 握住罗盘。她看向窗外。",
               "shotCount": 2, "products": ["script.final", "shot.list", "shot.image"]}
    canvas.update(boardId="board1", selected=target, request=request,
                  edits={target: {"vision": True, "visionModel": "vlm-judge-cloud", "prompt": "保留晨光"}})
    backend = Backend(BackendKind.HTTP, endpoint="http://127.0.0.1:8100", request_model="fixture")
    monkeypatch.setattr("little_crew.models.http_image.select_image_backend", lambda _: backend)
    renders, checks = [], []

    def render(body, **kwargs):
        renders.append(body["prompt"])
        path = tmp_path / "frame.png"
        Image.new("RGB", (64, 32), (len(renders), 0, 0)).save(path)
        return path

    class Vision:
        configured = True

        def __init__(self, model, **kwargs):
            self.secondary = model == "other"
            assert self.secondary or model == "vlm-judge-cloud"

        def require_license(self, *, vision):
            assert vision

        def chat_image(self, prompt, *args, **kwargs):
            if self.secondary:
                assert prompt == checks[-1]
            else:
                checks.append(prompt)
            evidence = dict(image=1, impact="S1", checkId="setting", severity="major",
                            visibility="visible", region=[10, 10, 110, 180])
            issues = [dict(evidence, subject="罗盘", fault="missing", category="prop", problem="缺纹样", suggestion="还原海浪纹"),
                      dict(evidence, subject="窗户", fault="reversed", category="scene", problem="窗户错位", suggestion="窗户左移")]
            rows = issues[len(checks)-1:]
            if len(checks) > 1:
                assert "返工原图" in prompt and len(kwargs["additional_images"]) == 1
            return json.dumps({"verdict": "revise" if rows else "pass", "findings": rows,
                               "preservation": {"composition": "same", "identity": "same", "reason": "机位与人物保持一致"}},
                              ensure_ascii=False)

    monkeypatch.setattr(api, "_workflow_image", render)
    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Vision)

    def finish(key):
        run = api.runs.get(key)
        deadline = monotonic() + 8
        while run.state in ("pending", "running"):
            assert monotonic() < deadline
            sleep(.01)
        assert run.state == "succeeded", run.as_dict()
        assert "shot.image:shot-002" not in run.result["nodes"]
        return run.result["nodes"][target]

    code, first = api.route("POST", "/v1/engine-workflow", {**canvas, "plan": request,
        "confirmedHash": build_engine_plan(request)["hash"], "target": target, "confirmModelUse": True})
    assert code == 202, first
    row = finish(first["runId"])
    for attempt in (1, 2):
        session = create(api, canvas)
        pointer = {"nodeId": target, "revision": row["mediaRevision"], "report": "visualReview", "index": "all"}
        code, blocked = message(api, session, "首帧返工", key=f"no-opinion-{attempt}", workflowVersion=2,
                                directorMode="orchestration", visualRepair=pointer, automation="authorized")
        assert code == 400 and "复核" in blocked["error"]
        monkeypatch.setattr("little_crew.runtime.visual_comparison._choices", lambda: {
            "vlm-judge-cloud": ("主审","primary",True), "other": ("复核","other",True)})
        code, second = api.route("POST", "/v1/engine-media-recheck", {**canvas, "plan": request,
            "confirmedHash": build_engine_plan(request)["hash"], "target": target, "revision": row["mediaRevision"],
            "confirmModelUse": True, "confirmSecondOpinion": True, "reviewer":"other"})
        assert code == 200 and second["assessment"]["action"] == "repair", second
        code, card = message(api, session, "首帧返工", key=f"queue-{attempt}", workflowVersion=2,
                             directorMode="orchestration", visualRepair=pointer, automation="authorized")
        assert code == 200 and card["highRisk"] and not card["autoRun"], card
        assert [item["id"] for item in card["affected"]] == [target]
        assert len(renders) == len(checks) == attempt
        code, change = approval(api, session, card, selectedNodeIds=[target])
        assert code == 202, change
        row = finish(change["runId"])
        canvas["edits"] = change["edits"]
        assert len(renders) == len(checks) == attempt + 1
        assert "保留晨光" in renders[-1] and "窗户左移" in renders[-1]
        assert ("还原海浪纹" in renders[-1]) == (attempt == 1)
        assert row["repairAttempt"] == attempt
        task = api.route("GET", "/v1/director/tasks/" + change["runId"], {})[1]
        assert task["state"] == ("unverified" if attempt == 1 else "verified")
        assert task["steps"][0]["repairCheck"]["count"] == 3 - attempt


@pytest.mark.parametrize("stop", [False, True])
def test_continuous_frames_do_not_finish_after_a_prompt_edit(board, monkeypatch, stop):
    api, canvas = board
    canvas.update(edits={}, selected=None)
    canvas["request"]["additions"] = []
    session = create(api, canvas)
    commands = iter([{"creation": {"prompt": "站台等车", "output": "frames", "shots": 2, "seconds": 10},
                      "continueGoal": True},
                     {"operations": [{"op": "edit", "nodeId": "shot.list:E01", "patch": {"prompt": "两镜"}}],
                      **({"continueGoal": False} if stop else {})}])
    turns = []

    def stream(client, messages, *, before_request, **_):
        before_request()
        turns.append(messages)
        if len(turns) == 3:
            yield {"content": "已调整提示词。"}
            return
        yield {"tool_calls": [{"id": "plan", "function": {"name": "edit_canvas",
               "arguments": json.dumps(next(commands))}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    code, reply = message(api, session, "完成两镜首帧", workflowVersion=2,
                          preferModel=True, modelId="fixture", automation="suggest")
    assert code == 200 and reply["kind"] == "model-running"
    for _ in range(2):
        deadline = monotonic() + 6
        while (state := api.director_sessions.state(session["id"]))["running"]:
            assert monotonic() < deadline
            sleep(.01)
        card, = state["pending"]
        code, change = approval(api, session, card)
        assert code == 200
        canvas.update(request=change["request"], edits=change["edits"])
        assert approval(api, session, card, "applied", context=canvas)[0] == 200
    deadline = monotonic() + 6
    while (goal := api.director_sessions.state(session["id"])["goals"][0])["phase"] in {"thinking", "ready"}:
        assert monotonic() < deadline
        sleep(.01)
    assert len(turns) == (2 if stop else 3)
    assert goal["phase"] == "paused" and goal["detail"]["frameTarget"] == 2
    assert "首帧" in goal["detail"]["reason"] and not api.runs.all()


def test_frames_continue_past_fifth_turn_only_for_verified_progress(board, monkeypatch):
    api, canvas = board
    canvas.update(edits={}, selected=None)
    canvas["request"]["additions"] = []
    session = create(api, canvas)
    turns = []

    def stream(client, messages, *, before_request, **_):
        before_request()
        snapshot = json.loads([item for item in messages if item["role"] == "user"][-1]["content"])["项目快照"]
        turns.append(snapshot["L3"]["summary"]["workingTask"])
        tool = "edit_canvas"
        if len(turns) == 1:
            args = {"creation": {"prompt": "两镜等车", "output": "frames", "script": "attachment",
                                 "continuity": ["character"], "shots": 2}, "continueGoal": True}
        elif len(turns) == 2:
            tool = "run_nodes"
            args = {"action": "run", "nodeId": "script.final:E01", "continueGoal": True}
        else:
            args = {"operations": [{"op": "edit", "artifact": "character.anchor_set",
                                    "patch": {"prompt": f"林夏等车，第{len(turns)}版"}}]}
        yield {"tool_calls": [{"id": f"turn-{len(turns)}", "function": {"name": tool, "arguments": json.dumps(args)}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    status, _ = message(api, session, "做两镜首帧", workflowVersion=2, preferModel=True, modelId="fixture",
                        attachments=[{"kind": "text", "name": "one.txt", "text": "[场1] 站台\n@林夏 抬头。"}])
    assert status == 200
    for index in range(6):
        deadline = monotonic() + 5
        while not (state := api.director_sessions.state(session["id"]))["pending"]:
            assert monotonic() < deadline, state["goals"]
            sleep(.02)
        card, = state["pending"]
        status, change = approval(api, session, card)
        if index == 1:
            assert status == 202
            continue
        assert status == 200
        canvas.update(request=change["request"], edits=change["edits"])
        if index > 1:
            anchor = next(value for key, value in change["edits"].items() if key.startswith("character.anchor_set:"))
            assert anchor["seriesPromptHash"] == digest(anchor["prompt"])
        assert approval(api, session, card, "applied", context=canvas)[0] == 200
    goal = api.director_sessions.state(session["id"])["goals"][0]
    assert len(turns) == 6 and turns[-1]["remainingContinuations"] == 0
    assert goal["phase"] == "paused" and goal["detail"]["milestones"] == ["script.final:E01"]
    assert "6 轮" in goal["detail"]["reason"]


def test_goal_creation_via_director_turn(board, monkeypatch):
    api, canvas = board
    session = create(api, canvas)

    def stream(client, messages, *, before_request, **_):
        before_request()
        assert "edit_canvas.creation" in messages[0]["content"]
        yield {"tool_calls": [{"id": "goal", "function": {"name": "edit_canvas",
               "arguments": json.dumps({"creation": {"output": "image", "prompt": "雨夜车站"}})}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    code, reply = message(api, session, "帮我画张雨夜车站", workflowVersion=2,
                          preferModel=True, modelId="fixture", automation="suggest")
    assert code == 200 and reply["kind"] == "model-running"
    deadline = monotonic() + 6
    while (state := api.director_sessions.state(session["id"]))["running"]:
        assert monotonic() < deadline
        sleep(.01)
    card, = state["pending"]
    assert card["diff"][0] == {"label": "制作路径", "after": "图片"}
    code, change = approval(api, session, card)
    assert code == 200
    sketches = [n for n in build_engine_plan(change["request"])["nodes"] if n.get("freeCreation")]
    assert len(sketches) == 1 and change["edits"][sketches[0]["id"]]["sourceText"] == "雨夜车站"
    assert not api.runs.all()


def test_single_episode_followup_with_whole_season_outline(board, monkeypatch):
    api, canvas = board
    canvas.update(boardId="board1", edits={}, selected=None)
    canvas["request"]["additions"] = []
    session = create(api, canvas)
    outline = "章节标题核心剧情" + "".join(f"第{i}章夜航。船员沿着河道寻找第{i}盏灯。" for i in range(1, 13))
    with api.director_sessions.journal.connect(write=True) as db:
        api.director_sessions.journal.append(db, session["id"], {
            "kind": "user", "message": outline + "\n\n帮我构建画布", "messageId": "previous",
            "attachments": [], "planVersion": session["planVersion"]})
    calls = []

    def stream(client, messages, *, before_request, **_):
        before_request()
        calls.append(messages)
        yield {"tool_calls": [{"id": "first", "function": {"name": "edit_canvas", "arguments": json.dumps({
            "episode": {"format": "短剧", "theme": "第1章夜航，寻找第一盏灯。",
                        "destination": "current", "sceneTarget": 3}})}}]}

    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    code, reply = message(api, session, "每章一集共 12 集，先搭第 1 集，之后再逐集加", workflowVersion=2,
                          preferModel=True, modelId="fixture", automation="suggest")
    assert code == 200 and reply["kind"] == "model-running"
    deadline = monotonic() + 8
    while (state := api.director_sessions.state(session["id"]))["running"]:
        assert monotonic() < deadline
        sleep(.01)
    assert len(calls) == 1 and not api.runs.all(), state["recent"][-1]
    card, = state["pending"]
    assert card["op"] == "plan" and not card.get("autoRun")
    assert "第1章夜航" in json.dumps(calls[0], ensure_ascii=False)
    assert "第2章夜航" not in json.dumps(calls[0], ensure_ascii=False)


@pytest.mark.parametrize("target", ["series", "frames"])
def test_season_idea_tool_and_receipt(board, monkeypatch, target):
    from little_crew.runtime import director_season
    api, canvas = board
    canvas.update(boardId="board1", edits={}, selected=None)
    canvas["request"]["additions"] = []
    session = create(api, canvas)
    def stream(client, messages, *, before_request, **_):
        before_request()
        yield {"tool_calls": [{"id": "season", "function": {"name": "edit_canvas",
               "arguments": json.dumps({"creation": {"output": target, "prompt": "成年女孩苏晴在蓝桥码头",
                    "episodes": ["她等船", "渔船亮灯"], "continuity": ["character", "scene"],
                    "shots": 2, "seconds": 10, "scenes": 1}, "continueGoal": True})}}]}
    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    code, reply = message(api, session, "自主编排为两集，每集两镜，在蓝桥码头等船。", workflowVersion=2,
                          preferModel=True, modelId="fixture", automation="authorized")
    assert code == 200 and reply["kind"] == "model-running"
    deadline = monotonic() + 6
    while (state := api.director_sessions.state(session["id"]))["running"]:
        assert monotonic() < deadline
        sleep(.01)
    card, = state["pending"]
    assert card["riskTier"] == "high" and not card["autoRun"]
    code, change = approval(api, session, card, selectedNodeIds=[])
    assert code == 200 and change["reuseBoard"] == "board1", change
    first, second = (x["request"] for x in change["episodePlans"])
    assert [first["episodeId"], second["episodeId"]] == ["E01", "E02"]
    assert first["sceneOrigin"] == second["sceneOrigin"] == "蓝桥码头"
    assert first["episodeArc"] == {"previous": "", "next": "渔船亮灯"}
    assert second["episodeArc"] == {"previous": "她等船", "next": ""}
    assert "行动号召" not in first["script"]
    assert director_season.goal_scope(first) != director_season.goal_scope({**first, "episodeArc": {}})
    from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
    staged = build_engine_plan(second)
    _, flow = engine_workflow({"plan": second, "confirmedHash": staged["hash"], "edits": {}}, validate_dispatch=False)
    for node in flow["nodes"]:
        if node["output"] in ("script.draft", "script.final", "shot.list"):
            assert "沿用其结果，禁止重置后重复触发：她等船" in node["params"]["prompt"]
    with pytest.raises(ValueError, match="分集衔接"):
        build_engine_plan({**second, "episodeArc": {"previous": 3}})
    assert all(r["productionShotTarget"] == 2 and "shot.video" not in r["products"] for r in [first, second])
    canvas.update(request=first, edits=change["edits"], nextEpisodeId="E03")
    assert approval(api, session, card, "applied", context=canvas)[0] == 200
    def goal():
        return api.director_sessions.state(session["id"])["goals"][0]
    assert goal()["phase"] == "paused"
    def record(request, verified=True):
        director_season._record_frames(api.director_sessions, session["id"], request, verified)
    record(first)
    record({**second, "script": "其他剧本"})
    assert goal()["detail"]["verifiedEpisodes"] == ["E01"]
    record(first, False)
    record(second)
    assert goal()["phase"] == "paused"
    record(first)
    assert goal()["phase"] == "completed" and not api.runs.all()
