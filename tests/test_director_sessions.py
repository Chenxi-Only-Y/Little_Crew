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
    assert calls[0][:3] == ("fast", "chat", 2048)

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


def test_deselecting_scene_image_drops_it_but_keeps_deferred_products(tmp_path, monkeypatch):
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






