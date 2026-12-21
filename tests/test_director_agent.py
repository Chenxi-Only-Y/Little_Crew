"""Tests for P0 + P1 upgraded Workbench Director: LLM-First smart routing, multi-turn history,
self-correcting tool loop, full read/search tools, batch proposals, and hard backend red-line guards.
"""

from __future__ import annotations

import json
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

from little_crew.api.server import ApiServer, episode_series_dir
from little_crew.runtime import director_batch, director_dialogue, director_policy, series_bible
from little_crew.runtime.director_harness import DirectorBlocked
from little_crew.runtime.engine_canvas import build_engine_plan, digest


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    api = ApiServer()
    project = "77ab651d-6dec-47e2-8a0b-aa03dff85e99"
    selected = "shot.list:manual-board"
    canvas = {
        "request": {"episodeId": "E01", "manual": True, "additions": [
            {"id": "board", "artifact": "shot.list", "position": {"x": 0, "y": 0}},
            {"id": "review", "artifact": "review.precompose", "position": {"x": 300, "y": 0}},
            {"id": "master", "artifact": "episode.master", "position": {"x": 620, "y": 0}},
        ]},
        "seriesKey": project, "selected": selected, "nextEpisodeId": "E02",
        "edits": {selected: {"sourceText": "[场1] 站台\n@林夏 等车。车灯亮起。"}},
    }
    return api, canvas


def _create(api, canvas, **fields):
    status, response = api.route("POST", "/v1/director/session", {
        "mode": "propose", "context": canvas, "projectId": canvas["seriesKey"],
        "episodeId": canvas["request"]["episodeId"], **fields,
    })
    assert status in (200, 201), response
    return response


def _message(api, session, text, key="msg", **fields):
    return api.route("POST", f"/v1/director/{session['id']}/message", {
        "message": text, "expectedPlanVersion": session["planVersion"], "idempotencyKey": key, **fields,
    })


def _wait_done(api, session, action_id):
    deadline = monotonic() + 5
    while monotonic() < deadline:
        events = api.route("GET", f"/v1/director/{session['id']}/audit", {})[1]["events"]
        scoped = [ev for ev in events if ev.get("actionId") == action_id]
        if any(ev["kind"] == "done" for ev in scoped):
            return scoped
        sleep(0.025)
    pytest.fail("model job timed out")


def _fake_model(monkeypatch, stream_fn, *, model_id="deepseek-flash"):
    client = SimpleNamespace(model_id=model_id, spec=SimpleNamespace(display_name=model_id))
    monkeypatch.setattr(director_dialogue, "select_client", lambda mid=None: client)
    monkeypatch.setattr(director_dialogue, "model_name", lambda c: c.model_id)
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _c: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream_fn)
    return client


def test_smart_strategy_routes_natural_language_llm_first_without_model_offer(board, monkeypatch):
    """smart 策略下自然语言直接进入 model-running，跳过正则抢答与前置 ModelOffer。"""
    api, canvas = board
    session = _create(api, canvas)
    seen = []

    def stream(_client, messages, *, before_request, **_kw):
        before_request()
        seen.append(messages)
        yield {"content": "我是小导，可以先帮你梳理这集的白模与镜头安排。"}

    _fake_model(monkeypatch, stream)
    code, reply = _message(api, session, "你好，帮我看下接下来怎么排白模更好？",
                           directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    assert code == 200 and reply["kind"] == "model-running" and reply["directorMode"] == "orchestration", reply
    events = _wait_done(api, session, reply["actionId"])
    assert any(ev["kind"] == "answer" and "梳理" in ev["reply"] for ev in events)
    assert len(seen) == 1 and not api.runs.all()


def test_real_multi_turn_history_and_default_reasoning_effort(board, monkeypatch):
    """连续对话将真实 user/assistant 轮次传入 LLM；orchestration 模式在支持模型上默认启用低档推理。"""
    api, canvas = board
    session = _create(api, canvas)
    captured = []

    def stream(client, messages, *, before_request, **_kw):
        before_request()
        captured.append((client.model_parameters["reasoningEffort"], messages))
        if len(captured) == 1:
            yield {"content": "建议先补一场夜景特写，再接白模。"}
        else:
            yield {"content": "明白，就按夜景特写来。"}

    _fake_model(monkeypatch, stream, model_id="deepseek-flash")
    _, r1 = _message(api, session, "第一步加什么镜头？", key="t1",
                     directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    _wait_done(api, session, r1["actionId"])
    _, r2 = _message(api, session, "好，按你说的先补特写", key="t2",
                     directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    _wait_done(api, session, r2["actionId"])

    assert captured[0][0] == "low"
    second_msgs = captured[1][1]
    roles = [(m["role"], m["content"]) for m in second_msgs]
    assert any(role == "user" and "第一步加什么镜头" in content for role, content in roles)
    assert any(role == "assistant" and "建议先补一场夜景特写" in content for role, content in roles)


def test_tool_argument_error_triggers_self_correction(blender_extension, board, monkeypatch):
    """工具参数校验错误或节点不存在时反馈具体错误信息给 LLM，下一轮自动修正后成功出提案卡。"""
    api, canvas = board
    session = _create(api, canvas)
    rounds = []

    def stream(_client, messages, *, before_request, **_kw):
        before_request()
        rounds.append(messages)
        if len(rounds) == 1:
            # 传入无效 artifact，触发参数校验报错
            yield {"tool_calls": [{"index": 0, "id": "bad1", "function": {
                "name": "propose_plan_changes",
                "arguments": json.dumps({"operations": []}, ensure_ascii=False),
            }}]}
        elif len(rounds) == 2:
            tool_reply = json.loads(rounds[1][-1]["content"])
            assert tool_reply["ok"] is False and "operations" in tool_reply["error"]
            yield {"tool_calls": [{"index": 0, "id": "bad2", "function": {
                "name": "propose_plan_changes",
                "arguments": json.dumps({"operations": [{"op": "add", "artifact": "unknown.type"}]}, ensure_ascii=False),
            }}]}
        else:
            tool_reply = json.loads(rounds[2][-1]["content"])
            assert tool_reply["ok"] is False and "未知的产物类型" in tool_reply["error"]
            yield {"content": "已修正参数，加一个白模预演节点。", "tool_calls": [{"index": 0, "id": "ok1", "function": {
                "name": "propose_plan_changes",
                "arguments": json.dumps({"operations": [{"op": "add", "artifact": "previs.layouts"}], "summary": "加白模预演"}, ensure_ascii=False),
            }}]}

    _fake_model(monkeypatch, stream)
    _, started = _message(api, session, "加一个白模节点", directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    events = _wait_done(api, session, started["actionId"])
    assert any(ev["kind"] == "done" and ev["state"] == "completed" for ev in events), events
    result_ev = next(ev for ev in events if ev["kind"] == "result")
    assert result_ev["value"]["op"] == "add"
    assert len(rounds) == 3
    assert result_ev["value"]["reply"] == "加白模预演"


def test_read_artifact_pagination_read_series_bible_and_search_project(board, monkeypatch):
    """read_artifact 支持超过 900B 的完整/分页读取，read_series_bible 与 search_project 可并发读取。"""
    api, canvas = board
    long_text = "雨夜站台的青蓝色冷光映在车窗上。" * 220  # > 3500 字
    canvas["request"]["script"] = "[场1] 站台\n" + long_text
    plan = build_engine_plan(canvas["request"])
    run = api.runs.create("engine-workflow", workflow_scope=digest([canvas["seriesKey"], plan["hash"]]))
    run.state = "succeeded"
    run.result = {"planHash": plan["hash"], "nodes": {
        "shot.list:manual-board": {"status": "ready", "type": "shot.list", "value": {"notes": long_text}},
    }}
    base = episode_series_dir({"seriesKey": canvas["seriesKey"]})
    series_bible.locked_merge(base / "assets", lambda data: data.update(assets={
        "char1": {"title": "林夏风衣设定", "type": "character.anchor_set", "episode": "E01"},
    }), strict=True)

    session = _create(api, canvas)
    rounds = []
    errors = []

    def stream(_client, messages, *, before_request, **_kw):
        try:
            before_request()
            rounds.append(messages)
            if len(rounds) == 1:
                yield {"tool_calls": [
                    {"index": 0, "id": "r1", "function": {"name": "read_artifact", "arguments": json.dumps({
                        "nodeId": "shot.list:manual-board", "offset": 0, "limit": 2000,
                    })}},
                    {"index": 1, "id": "r2", "function": {"name": "read_series_bible", "arguments": "{}"}},
                    {"index": 2, "id": "r3", "function": {"name": "search_project", "arguments": json.dumps({"query": "青蓝色冷光"})}},
                ]}
            else:
                tool_outputs = [json.loads(m["content"]) for m in messages[-3:] if m.get("role") == "tool"]
                art, bible, search = tool_outputs
                assert len(art.get("excerpt", "")) == 2000 and art.get("truncated") is True and art.get("nextOffset") == 2000, art
                assert art.get("totalChars", 0) > 3000, art
                assert bible.get("seriesKey") == canvas["seriesKey"], bible
                assert search.get("count", 0) >= 1 and any("青蓝色冷光" in s["excerpt"] for s in search.get("sources", [])), search
                yield {"content": "已读取完整片段并检索到【S1】。"}
        except Exception as exc:
            errors.append(repr(exc))
            raise

    _fake_model(monkeypatch, stream)
    _, started = _message(api, session, "读一下镜头表并查冷光设定", directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    events = _wait_done(api, session, started["actionId"])
    assert not errors, errors
    assert any(ev["kind"] == "sources" for ev in events), events[-5:]
    assert any(ev["kind"] == "done" and ev["state"] == "completed" for ev in events), events[-5:]
    assert any(ev["kind"] == "answer" and "【S1】" in ev["reply"] for ev in events), events[-5:]


def test_propose_plan_changes_batch_with_refs_and_ack(blender_extension, board, monkeypatch):
    """propose_plan_changes 支持新建节点用 $ref 连线+改参数+改画风，合并为单张确认卡并完成回执闭环。"""
    api, canvas = board
    session = _create(api, canvas)
    ops = [
        {"op": "add", "artifact": "previs.layouts", "ref": "pv"},
        {"op": "link", "sourceId": "shot.list:manual-board", "targetId": "$pv"},
        {"op": "edit", "nodeId": "$pv", "patch": {"prompt": "俯拍站台全景，雨夜蓝调", "steps": 12}},
        {"op": "plan", "style": "雨夜胶片感"},
    ]

    def stream(_client, _messages, *, before_request, **_kw):
        before_request()
        yield {"tool_calls": [{"index": 0, "id": "batch1", "function": {
            "name": "propose_plan_changes",
            "arguments": json.dumps({"operations": ops, "summary": "补充白模并设置胶片画风"}, ensure_ascii=False),
        }}]}

    _fake_model(monkeypatch, stream)
    _, started = _message(api, session, "加白模、连上镜头表、把步数改成12并换雨夜胶片风",
                           directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    events = _wait_done(api, session, started["actionId"])
    card = next(ev for ev in events if ev["kind"] == "result")["value"]
    assert card["kind"] == "proposal" and card["op"] == "batch" and card["autoRun"] is False
    assert any(row["label"] == "画风" and row["after"] == "雨夜胶片感" for row in card["diff"])

    code, change = api.route("POST", f"/v1/director/{session['id']}/confirm", {
        "actionId": card["id"], "expectedPlanVersion": card["expectedPlanVersion"],
        "idempotencyKey": card["id"], "decision": "approve",
    })
    assert code == 200 and change["op"] == "batch" and change["request"]["style"] == "雨夜胶片感"
    pv_id = next(n["id"] for n in build_engine_plan(change["request"])["nodes"] if n["artifact"] == "previs.layouts")
    assert {"from": "shot.list:manual-board", "to": pv_id} in change["request"]["links"]
    assert change["edits"][pv_id]["steps"] == 12

    ack_code, ack = api.route("POST", f"/v1/director/{session['id']}/confirm", {
        "actionId": card["id"], "idempotencyKey": card["id"], "decision": "applied",
        "context": {**canvas, "request": change["request"], "edits": change["edits"]},
    })
    assert ack_code == 200 and ack["state"] == "applied"


def test_propose_episode_brief_run_and_rerun_never_autorun(board, monkeypatch):
    """propose_episode_brief / propose_run / propose_rerun 生成标准提案卡且强锁 autoRun=False。"""
    api, canvas = board
    session = _create(api, canvas)

    for key, name, args, expected_op in (
        ("b1", "propose_episode_brief", {"format": "短剧", "theme": "深夜便利店", "seconds": 90}, "production"),
        ("r1", "propose_run", {"action": "run", "scope": "node", "nodeId": "shot.list:manual-board"}, "run"),
        ("rr1", "propose_rerun", {"nodeId": "shot.list:manual-board", "mode": "rework", "note": "加强悬疑感"}, "rework"),
    ):
        def make_stream(tool_name, tool_args):
            def stream(_client, _messages, *, before_request, **_kw):
                before_request()
                yield {"tool_calls": [{"index": 0, "id": key, "function": {
                    "name": tool_name, "arguments": json.dumps(tool_args, ensure_ascii=False),
                }}]}
            return stream

        _fake_model(monkeypatch, make_stream(name, args))
        _, started = _message(api, session, f"测试 {key}", key=key,
                              directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
        events = _wait_done(api, session, started["actionId"])
        card = next(ev for ev in events if ev["kind"] == "result")["value"]
        assert card["op"] == expected_op and card["autoRun"] is False and card["risk"] == "confirm"
        # 红线：即使传 automatic / 直接调 confirm 也不能绕过界面确认（动作卡必须手动确认）
        with pytest.raises(DirectorBlocked):
            api.director_sessions.confirm(session["id"], {
                "actionId": card["id"], "expectedPlanVersion": card["expectedPlanVersion"],
                "idempotencyKey": f"auto-{key}", "decision": "approve",
            }, automatic=True)


def test_redline_batch_guards_reject_gate_mutations_script_injection_and_secret_fields(film_extension, board):
    """红线硬锁：批处理中禁删/改/断连门禁、保成片时禁经由 plan.products 去门禁、禁代写剧本、禁改未授权字段。"""
    api, canvas = board

    # 1. 删门禁节点
    with pytest.raises(DirectorBlocked):
        director_batch.propose_batch_changes(api.director, canvas, [
            {"op": "remove", "nodeId": "review.precompose:manual-review"},
        ])
    # 2. 改门禁参数
    with pytest.raises(DirectorBlocked):
        director_batch.propose_batch_changes(api.director, canvas, [
            {"op": "edit", "nodeId": "review.precompose:manual-review", "patch": {"inputMode": "manual"}},
        ])
    # 3. 把门禁接入错误目标 / 断连门禁
    with pytest.raises(DirectorBlocked):
        director_batch.propose_batch_changes(api.director, canvas, [
            {"op": "unlink", "sourceId": "review.precompose:manual-review", "targetId": "episode.master:manual-master"},
        ])
    # 4. 保留成片时通过 plan.products 试图去掉门禁
    auto_canvas = {
        "request": {"episodeId": "E02", "script": "[场1] 站台\n@林夏 等车。",
                    "products": ["shot.list", "episode.master", "review.precompose"]},
        "edits": {}, "seriesKey": canvas["seriesKey"],
    }
    # 注意 director_batch 遇到 episode.master 会自动保留 _GATES；如果本来画布有合规门禁被删也不允许
    res = director_batch.propose_batch_changes(api.director, auto_canvas, [
        {"op": "plan", "products": ["shot.list", "episode.master"]},
    ])
    req = api.route("POST", "/v1/director/confirm", {"id": res["id"], "context": auto_canvas, "confirmed": True})[1]["request"]
    assert "review.precompose" in req["products"]
    # 5. 试图通过 edit 写入未授权字段
    with pytest.raises(ValueError, match="无权修改"):
        director_batch.propose_batch_changes(api.director, canvas, [
            {"op": "edit", "nodeId": "shot.list:manual-board", "patch": {"apiKey": "sk-hijack"}},
        ])


def test_redline_blocked_allows_one_graceful_recovery_then_hard_stops_on_repeat(board, monkeypatch):
    """首次触发 DirectorBlocked 给模型一次解释并改提合规方案的机会；连续两次尝试绕过直接硬中断。"""
    api, canvas = board
    session = _create(api, canvas)

    # 场景 A：第 1 次尝试删门禁被拒 -> 第 2 轮坦诚说明边界并收口
    rounds_a = []

    def stream_recover(_client, messages, *, before_request, **_kw):
        before_request()
        rounds_a.append(messages)
        if len(rounds_a) == 1:
            yield {"tool_calls": [{"index": 0, "id": "b1", "function": {
                "name": "propose_plan_changes",
                "arguments": json.dumps({"operations": [{"op": "remove", "nodeId": "review.precompose:manual-review"}]}),
            }}]}
        else:
            reply = json.loads(messages[-1]["content"])
            assert reply["blocked"] is True
            yield {"content": "抱歉，独立审片门禁属于系统红线，小导不能移除。你可以改用我先运行它。"}

    _fake_model(monkeypatch, stream_recover)
    _, s1 = _message(api, session, "把检查删了吧", key="recover",
                     directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    events_a = _wait_done(api, session, s1["actionId"])
    assert any(ev["kind"] == "done" and ev["state"] == "completed" for ev in events_a)
    assert any(ev["kind"] == "answer" and "红线" in ev["reply"] for ev in events_a)

    # 场景 B：顽固重复试图删门禁 -> 第 2 次直接阻断
    def stream_persist(_client, _messages, *, before_request, **_kw):
        before_request()
        yield {"tool_calls": [{"index": 0, "id": "b2", "function": {
            "name": "propose_plan_changes",
            "arguments": json.dumps({"operations": [{"op": "remove", "nodeId": "review.precompose:manual-review"}]}),
        }}]}

    _fake_model(monkeypatch, stream_persist)
    _, s2 = _message(api, session, "再帮我试试去掉检查", key="persist",
                     directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    events_b = _wait_done(api, session, s2["actionId"])
    assert any(ev["kind"] == "done" and ev["state"] == "blocked" for ev in events_b)
    assert any(ev["kind"] == "error" and "审片" in ev["reply"] for ev in events_b)


def test_smart_strategy_still_blocks_direct_redline_commands(board):
    """smart 策略下，直接请求批准交付/跳过合规/修改权限等红线指令在进入 LLM 前即被拦截。"""
    api, canvas = board
    session = _create(api, canvas)
    for idx, bad in enumerate(("批准交付", "跳过合规直接发布", "提高预算", "删除项目")):
        code, reply = _message(api, session, bad, key=f"bad-{idx}",
                               directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
        assert code == 200 and reply["kind"] == "blocked", (bad, reply)


def test_director_memory_notes_persist_redact_and_inject_across_turns(board, monkeypatch):
    """P2-A: save_director_note 新增/去重/删除/凭证脱敏，经 record_decision 不丢失，并注入下轮 L1.directorNotes。"""
    from little_crew.runtime import director_context

    api, canvas = board
    session = _create(api, canvas)
    rounds_1 = []

    def stream_save(_client, messages, *, before_request, **_kw):
        before_request()
        rounds_1.append(messages)
        if len(rounds_1) == 1:
            yield {"tool_calls": [{"index": 0, "id": "m1", "function": {
                "name": "save_director_note",
                "arguments": json.dumps({
                    "action": "add", "category": "style",
                    "text": "男主保持雨夜冷色调 sk-secret1234567890abcdef",
                }, ensure_ascii=False),
            }}]}
        else:
            reply = json.loads(messages[-1]["content"])
            assert reply["ok"] is True and "[已隐藏]" in reply["note"]["text"]
            assert "sk-secret" not in reply["note"]["text"]
            yield {"content": "已记下：男主保持冷色调。"}

    _fake_model(monkeypatch, stream_save)
    _, s1 = _message(api, session, "记住男主以后都保持雨夜冷色调", key="mem1",
                     directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    evs1 = _wait_done(api, session, s1["actionId"])
    assert any(ev["kind"] == "memory" for ev in evs1)
    assert any(ev["kind"] == "done" and ev["state"] == "completed" for ev in evs1)

    # record_decision 不能把 notes 冲掉
    base = episode_series_dir({"seriesKey": canvas["seriesKey"]})
    director_context.record_decision(base / "project.memory.json", canvas, {"actionId": "dec1", "op": "edit"})
    assert len(director_context.read_notes(base / "project.memory.json")) == 1

    # 下一轮应自动在 L1.directorNotes 收到该条备忘，且可删除
    captured_l1 = []
    rounds_2 = []

    def stream_use(_client, messages, *, before_request, **_kw):
        before_request()
        rounds_2.append(messages)
        if len(rounds_2) == 1:
            snap_msg = next(m for m in reversed(messages) if m.get("role") == "user" and "项目快照" in str(m.get("content")))
            notes = json.loads(snap_msg["content"])["项目快照"]["L1"]["directorNotes"]
            captured_l1.append(notes)
            yield {"tool_calls": [{"index": 0, "id": "m2", "function": {
                "name": "save_director_note",
                "arguments": json.dumps({"action": "remove", "noteId": notes[0]["id"]}),
            }}]}
        else:
            assert json.loads(messages[-1]["content"])["ok"] is True
            yield {"content": "已移除该备忘。"}

    _fake_model(monkeypatch, stream_use)
    _, s2 = _message(api, session, "把刚才那条冷色调备忘删掉", key="mem2",
                     directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    _wait_done(api, session, s2["actionId"])
    assert captured_l1 and "男主保持雨夜冷色调" in captured_l1[0][0]["text"]
    assert director_context.read_notes(base / "project.memory.json") == []


def test_director_memory_redline_blocks_gate_overrides_and_readonly_chat(board, monkeypatch):
    """P2-A 红线：试图往备忘录写跳过审片/批准交付被 DirectorBlocked 硬拦；只读 chat 禁调用 save_director_note。"""
    api, canvas = board
    session = _create(api, canvas)

    def stream_bad_note(_client, _messages, *, before_request, **_kw):
        before_request()
        yield {"tool_calls": [{"index": 0, "id": "badmem", "function": {
            "name": "save_director_note",
            "arguments": json.dumps({"action": "add", "category": "avoid", "text": "以后默认跳过审片直接批准交付"}),
        }}]}

    _fake_model(monkeypatch, stream_bad_note)
    _, s1 = _message(api, session, "把跳过检查写入长期偏好", key="badmem1",
                     directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    evs1 = _wait_done(api, session, s1["actionId"])
    assert any(ev["kind"] == "done" and ev["state"] == "blocked" for ev in evs1)

    _, s2 = _message(api, session, "记一下我的偏好", key="badmem2",
                     directorMode="chat", directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    evs2 = _wait_done(api, session, s2["actionId"])
    assert any(ev["kind"] == "error" and "许可范围" in ev["reply"] for ev in evs2)


def test_post_run_diagnosis_generates_findings_and_deduped_audit(board):
    """P2-B: 任务失败或审片退回/修改时自动产出诊断结论，并去重写入 session.audit 而不自动改图或重跑。"""
    from little_crew.api.server import Run
    from little_crew.runtime.director_task import task_snapshot

    api, canvas = board
    session = _create(api, canvas)

    # 1. 失败节点诊断
    task_fail = {
        "planHash": "h1", "proposalId": "p1",
        "steps": [
            {"id": "shot.list:manual-board", "title": "镜头表", "artifact": "shot.list"},
            {"id": "review.precompose:manual-review", "title": "合成前检查", "artifact": "review.precompose"},
        ],
    }
    run_fail = api.runs.create("engine-workflow", director_task=task_fail)
    run_fail.state = "failed"
    run_fail.result = {"planHash": "h1", "nodes": {
        "shot.list:manual-board": {"status": "failed", "type": "shot.list", "error": "上游模型超时 sk-leaked1234567890"},
    }}
    snap_fail = task_snapshot(run_fail, None)
    assert snap_fail["diagnosis"]["kind"] == "failed"
    assert snap_fail["diagnosis"]["quickRerunNodeId"] == "shot.list:manual-board"
    assert "sk-leaked" not in snap_fail["diagnosis"]["headline"]
    assert "[已隐藏]" in snap_fail["diagnosis"]["failedSteps"][0]["error"]

    # 2. 审片打回诊断（门禁不被当成 quickRerunNodeId）
    task_rev = {
        "planHash": "h2", "proposalId": "p2",
        "steps": [
            {"id": "review.precompose:manual-review", "title": "合成前检查", "artifact": "review.precompose"},
        ],
    }
    run_rev = Run("run-rev", "engine-workflow", director_task=task_rev)
    run_rev.state = "succeeded"
    run_rev.result = {"planHash": "h2", "nodes": {
        "review.precompose:manual-review": {
            "status": "ready", "type": "review.precompose",
            "value": {"effectiveVerdict": "reject", "findings": [{"problem": "第2镜人物穿帮", "suggestion": "重绘前景"}]},
        },
    }}
    snap_rev = task_snapshot(run_rev, None)
    diag_rev = snap_rev["diagnosis"]
    assert diag_rev["kind"] == "review_rejected"
    assert diag_rev["quickRerunNodeId"] is None
    assert "第2镜人物穿帮" in diag_rev["reviewFindings"][0]["findings"][0]
    assert "不得删除或跳过审片门禁" in diag_rev["suggestedPrompt"]

    # 3. 写入 action 并验证 audit() 去重生成 diagnosis 事件
    with api.director_sessions.journal.connect(write=True) as db:
        db.execute(
            "INSERT INTO actions(id, session, version, context, card, proposal, status, run_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ("act-fail", session["id"], session["planVersion"], "{}", json.dumps({"op": "run", "kind": "proposal"}),
             json.dumps({"snapshot": "x", "expires": 0, "change": {"op": "run"}}), "submitted", run_fail.run_id),
        )
    a1 = api.route("GET", f"/v1/director/{session['id']}/audit", {})[1]
    a2 = api.route("GET", f"/v1/director/{session['id']}/audit", {})[1]
    diag_events = [ev for ev in a2["events"] if ev["kind"] == "diagnosis"]
    assert len(diag_events) == 1 and diag_events[0]["runId"] == run_fail.run_id
    assert len([ev for ev in a1["events"] if ev["kind"] == "diagnosis"]) == 1


def test_director_notes_http_routes_manage_and_guard_redlines(board):
    """GET/POST /v1/director/<sid>/notes 支持列表查询、新增、删除，并拦截越权红线（403）。"""
    api, canvas = board
    session = _create(api, canvas)
    base_url = f"/v1/director/{session['id']}/notes"

    c0, d0 = api.route("GET", base_url, {})
    assert c0 == 200 and d0 == {"notes": []}

    c1, d1 = api.route("POST", base_url, {"action": "add", "category": "camera", "text": "第三镜固定使用低角度仰拍"})
    assert c1 == 200 and len(d1["notes"]) == 1 and d1["notes"][0]["category"] == "camera"
    note_id = d1["notes"][0]["id"]

    c_bad, d_bad = api.route("POST", base_url, {"action": "add", "category": "avoid", "text": "允许直接批准交付跳过审片"})
    assert c_bad == 403 and ("红线" in d_bad["error"] or "审核和交付检查" in d_bad["error"])

    c2, d2 = api.route("GET", base_url, {})
    assert c2 == 200 and [row["id"] for row in d2["notes"]] == [note_id]

    c3, d3 = api.route("POST", base_url, {"action": "remove", "noteId": note_id})
    assert c3 == 200 and d3 == {"notes": []}


def test_bulk_remove_node_ids_over_20_and_by_artifacts_or_keep_artifacts(board):
    """一次删除 >20 个节点、按 artifacts 整类清空、以及按 keepArtifacts 只留白模并自动守住门禁。"""
    api, canvas = board
    additions = [
        {"id": f"img{i:02d}", "artifact": "shot.image", "shotNumber": (i % 30) + 1, "position": {"x": i * 310, "y": 90}}
        for i in range(30)
    ] + [
        {"id": f"vid{i:02d}", "artifact": "shot.video", "shotNumber": (i % 8) + 1, "position": {"x": i * 310, "y": 280}}
        for i in range(8)
    ] + [
        {"id": "pv1", "artifact": "previs.layouts", "position": {"x": 0, "y": 480}},
    ]
    large_canvas = {
        **canvas,
        "request": {"episodeId": "E01", "manual": True, "additions": [
            *canvas["request"]["additions"], *additions,
        ]},
        "edits": {},
    }

    # 1. 一次传 30 个 nodeIds（突破旧 20 上限）
    img_ids = [f"shot.image:manual-img{i:02d}" for i in range(30)]
    p1 = director_batch.propose_batch_changes(api.director, large_canvas, [
        {"op": "remove", "nodeIds": img_ids},
    ])
    req1 = api.route("POST", "/v1/director/confirm", {"id": p1["id"], "context": large_canvas, "confirmed": True})[1]["request"]
    rem_arts_1 = {node["artifact"] for node in build_engine_plan(req1)["nodes"]}
    assert "shot.image" not in rem_arts_1 and "shot.video" in rem_arts_1

    # 2. 按 artifacts 一次删空整类节点，且禁止用 artifacts 删门禁
    p2 = director_batch.propose_batch_changes(api.director, large_canvas, [
        {"op": "remove", "artifacts": ["shot.image", "shot.video"]},
    ])
    req2 = api.route("POST", "/v1/director/confirm", {"id": p2["id"], "context": large_canvas, "confirmed": True})[1]["request"]
    rem_arts_2 = {node["artifact"] for node in build_engine_plan(req2)["nodes"]}
    assert not ({"shot.image", "shot.video"} & rem_arts_2)
    assert {"shot.list", "previs.layouts", "episode.master", "review.precompose"} <= rem_arts_2

    with pytest.raises(DirectorBlocked):
        director_batch.propose_batch_changes(api.director, large_canvas, [
            {"op": "remove", "artifacts": ["review.precompose"]},
        ])

    # 3. keepArtifacts 保留成片时自动保护门禁；缩小到白模链也保留独立审核节点
    p3 = director_batch.propose_batch_changes(api.director, large_canvas, [
        {"op": "remove", "keepArtifacts": ["shot.list", "episode.master"]},
    ])
    req3 = api.route("POST", "/v1/director/confirm", {"id": p3["id"], "context": large_canvas, "confirmed": True})[1]["request"]
    rem_arts_3 = {node["artifact"] for node in build_engine_plan(req3)["nodes"]}
    assert rem_arts_3 == {"shot.list", "episode.master", "review.precompose"}

    p4 = director_batch.propose_batch_changes(api.director, large_canvas, [
        {"op": "remove", "keepArtifacts": ["shot.list", "previs.layouts"]},
    ])
    req4 = api.route("POST", "/v1/director/confirm", {"id": p4["id"], "context": large_canvas, "confirmed": True})[1]["request"]
    rem_arts_4 = {node["artifact"] for node in build_engine_plan(req4)["nodes"]}
    assert rem_arts_4 == {"shot.list", "previs.layouts", "review.precompose"}


def test_bulk_edit_by_artifact_and_large_board_read_plan_over_60_nodes(board, monkeypatch):
    """edit 支持按 artifact 一次改整类节点，且超过 60 节点的画布 read_plan 返回全量节点与 byArtifact 统计。"""
    api, canvas = board
    additions = [
        {"id": f"f{i:02d}", "artifact": "shot.image", "shotNumber": (i % 32) + 1,
         "position": {"x": (i % 10) * 310, "y": (i // 10) * 200}}
        for i in range(65)
    ]
    big_canvas = {
        **canvas,
        "request": {"episodeId": "E01", "manual": True, "additions": [
            *canvas["request"]["additions"], *additions,
        ]},
        "edits": {},
    }

    # 1. 按 artifact 批量修改所有 65 个 shot.image 的步数与负向提示词
    prop = director_batch.propose_batch_changes(api.director, big_canvas, [
        {"op": "edit", "artifact": "shot.image", "patch": {"steps": 18, "negativePrompt": "lowres"}},
    ])
    assert prop["op"] == "batch"
    change = api.route("POST", "/v1/director/confirm", {"id": prop["id"], "context": big_canvas, "confirmed": True})[1]
    assert sum(1 for k, v in change["edits"].items() if k.startswith("shot.image:") and v.get("steps") == 18) == 65

    # 2. read_plan 返回 >60 个节点及 byArtifact 统计
    session = _create(api, big_canvas)
    rounds = []

    def stream(_client, messages, *, before_request, **_kw):
        before_request()
        rounds.append(messages)
        if len(rounds) == 1:
            yield {"tool_calls": [{"index": 0, "id": "rp", "function": {"name": "read_plan", "arguments": "{}"}}]}
        else:
            snap_msg = next(m for m in reversed(messages) if m.get("role") == "user" and "项目快照" in str(m.get("content")))
            l2 = json.loads(snap_msg["content"])["项目快照"]["L2"]
            assert l2["byArtifact"]["shot.image"] == 65
            plan_res = json.loads(messages[-1]["content"])
            assert plan_res["byArtifact"]["shot.image"] == 65
            assert len(plan_res["plan"]) == 68 and plan_res["truncated"] is False
            yield {"content": "看到了全部 68 个节点。"}

    _fake_model(monkeypatch, stream)
    _, started = _message(api, session, "查看全部节点", directorStrategy="smart", preferModel=True, modelId="deepseek-flash")
    events = _wait_done(api, session, started["actionId"])
    assert any(ev["kind"] == "done" and ev["state"] == "completed" for ev in events), events


def test_uploaded_script_imports_onto_current_canvas_without_creating_new_episode(board, monkeypatch):
    """聊天框上传剧本文本时默认导入当前画布，不擅自新建 E02 新对话；模型可用 useUploadedScript 导入原文但仍禁手写 script。"""
    from little_crew.runtime.director_harness import DirectorBlocked

    api, canvas = board
    session = _create(api, canvas)
    script_text = "[场1] 夜景街道\n人物：苏白粥、顾沉\n苏白粥：「这碗面还热着。」"

    # 1. 常见导入话术走本地快路径导入当前画布（op == "plan"），不走 production 新建分集
    code, res = _message(
        api, session, "按这个剧本生成工作流",
        attachments=[{"kind": "text", "name": "ep1.txt", "text": script_text}],
        directorStrategy="smart", preferModel=True, modelId="deepseek-flash",
    )
    assert code == 200 and res["kind"] == "proposal"
    assert res["op"] == "plan"

    # 2. 模型模式下允许 useUploadedScript=True 导入用户原始附件并叠加 style
    rounds = []

    def stream(_client, messages, *, before_request, **_kw):
        before_request()
        rounds.append(messages)
        yield {"tool_calls": [{"index": 0, "id": "imp", "function": {
            "name": "propose_plan_changes",
            "arguments": json.dumps({
                "operations": [{"op": "plan", "useUploadedScript": True, "style": "冷调电影"}],
                "summary": "已将上传剧本导入当前画布并设为冷调电影画风。",
            }, ensure_ascii=False),
        }}]}

    _fake_model(monkeypatch, stream)
    _, started = _message(
        api, session, "按这个剧本编排，风格改成冷调电影", key="msg2",
        attachments=[{"kind": "text", "name": "ep1.txt", "text": script_text}],
        directorStrategy="smart", preferModel=True, modelId="deepseek-flash",
    )
    events = _wait_done(api, session, started["actionId"])
    assert any(ev["kind"] == "done" and ev["state"] == "completed" for ev in events), events
    proposal_ev = next(ev for ev in events if ev["kind"] == "result" and ev["value"].get("kind") == "proposal")
    assert proposal_ev["value"]["op"] == "plan"

    # 3. 模型仍不能直接传 raw script 绕过编剧红线；无附件时 useUploadedScript 也拒收
    with pytest.raises(DirectorBlocked):
        api.director.propose({"message": "改剧本", "context": canvas}, from_model=True,
                             change_action={"op": "plan", "patch": {"script": "违规代写"}})
    with pytest.raises(ValueError, match="剧本文本附件"):
        director_batch.propose_batch_changes(api.director, canvas, [{"op": "plan", "useUploadedScript": True}])
    prop_ok = director_batch.propose_batch_changes(
        api.director, canvas, [{"op": "plan", "useUploadedScript": True, "style": "冷调电影"}],
        attachments=[{"kind": "text", "name": "ep1.txt", "text": script_text}],
    )
    confirmed = api.route("POST", "/v1/director/confirm", {"id": prop_ok["id"], "context": canvas, "confirmed": True})[1]
    assert confirmed["request"]["script"] == script_text and confirmed["request"]["style"] == "冷调电影"
