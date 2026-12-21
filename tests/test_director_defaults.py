"""Offline P0 comparisons. The model is simulated, the planner and session gate are real."""
import json
from time import monotonic, sleep
from types import SimpleNamespace
from uuid import uuid4

import pytest

from little_crew.runtime import director_dialogue
from little_crew.runtime.engine_canvas import build_engine_plan
from test_director_routing import DRAFT, FRAME, add_source, apply, board, ready, replay
from test_director_sessions import approval, create, message, path


@pytest.mark.parametrize("output,brief,detail", [
    ("text", "写一句宣传语", "为虚构的海边书店写一句开业宣传语"),
    ("image", "画张水彩", "水彩，清晨湖面的一条小舟"),
    ("video", "做个短片", "雨夜，一名女孩在站台等车，慢推"),
    ("storyboard", "出分镜", "小船穿过浓雾，远方灯塔亮起"),
    ("frames", "做两镜首帧", "一只小猫跳上窗台，望向飞鸟"),
])
@pytest.mark.parametrize("defaulted", [False, True])
def test_open_and_specific_briefs(board, monkeypatch, output, brief, detail, defaulted):
    request = {"output": output, "prompt": detail}
    if output == "frames":
        request["shots"] = 2
    if defaulted:
        request["assumption"] = detail
    card = replay(board, monkeypatch, brief if defaulted else detail, {"creation": request, "continueGoal": True})
    assert card["kind"] == "proposal"
    assert bool(card.get("draftOnly")) == defaulted
    assert card["continueGoal"] is not defaulted
    if defaulted:
        assert card["draftPrompt"] == detail
        assert {"label": "暂定创意", "after": detail} in card["diff"]
        assert not card.get("frameTarget") and not card["autoRun"]
    plan, change = apply(board, card)
    if output in {"image", "text", "video"}:
        node, = plan["nodes"]
        assert node["engine"] == output and node["freeCreation"]
        assert change["edits"][node["id"]]["sourceText"] == detail


@pytest.mark.parametrize("phrase,fields,multi", [
    ("做个女孩雨夜等车的短片", {"multiShot": True}, False),
    ("一镜到底，缓慢推镜", {"multiShot": True}, False),
    ("用一组镜头表现一次重逢", {"multiShotQuote": "一组镜头"}, True),
    ("用三镜讲完", {"shots": 3}, True),
    ("火车进站，持续十一秒", {"seconds": 11}, True),
])
def test_single_clip_has_no_inferred_storyboard(board, monkeypatch, phrase, fields, multi):
    card = replay(board, monkeypatch, phrase, {"creation": {"output": "video", "prompt": phrase, **fields}})
    plan, change = apply(board, card)
    assert ("shot.list" in change["request"].get("products", [])) == multi
    if not multi:
        node, = plan["nodes"]
        assert node["engine"] == "video" and node["freeCreation"]


@pytest.mark.parametrize("phrase,fields,route", [
    ("一个镜头，不用分镜，拍一只猫", {"multiShot": True}, "single"),
    ("女孩等车的短片", {"multiShotQuote": "短片"}, "single"),
    ("一镜到底拍海浪", {"multiShot": True}, "single"),
    ("不切镜，拍一次日落", {"multiShot": True}, "single"),
    ("多个镜头展示车站", {"multiShotQuote": "多个镜头"}, "multi"),
    ("做11秒，一镜到底，不要拆镜", {"seconds": 11}, "ask"),
    ("做11秒短片", {"seconds": 11}, "multi"),
    ("用三个镜头拍雨天", {"shots": 3}, "multi"),
    ("给我一段四秒的空镜", {"seconds": 4}, "single"),
    ("拍一只猫，不要分镜", {}, "single"),
    ("不需要分镜，直接拍", {"multiShotQuote": "分镜"}, "single"),
    ("别切镜头，只慢推", {"multiShotQuote": "切镜头"}, "single"),
    ("不要拆成多个镜头", {"multiShotQuote": "多个镜头"}, "single"),
    ("不要一镜到底，用多个镜头拍", {"multiShotQuote": "多个镜头"}, "multi"),
    ("十秒一镜到底，不用分镜", {"seconds": 10, "multiShot": True}, "single"),
    ("只拍一个镜头，持续11秒", {"seconds": 11}, "ask"),
    ("11秒不切镜", {"seconds": 11, "multiShotQuote": "切镜"}, "ask"),
    ("单镜拍猫", {"shots": 3}, "ask"),
    ("做三个镜头，单镜时长五秒", {"shots": 3, "seconds": 15}, "multi"),
    ("不要一镜到底，切换镜头", {"multiShot": True}, "multi"),
])
def test_clip_constraints(board, monkeypatch, phrase, fields, route):
    card = replay(board, monkeypatch, phrase, {"creation": {
        "output": "video", "prompt": "镜头缓慢推进", **fields}, "continueGoal": True})
    if route == "ask":
        assert card["kind"] == "clarification" and not board[0].director._pending
        assert not card.get("continueGoal")
        if fields.get("seconds") == 11:
            assert "10 秒" in card["reply"] and "11 秒" in card["reply"]
            assert len(card["choices"]) == 2
        return
    plan, change = apply(board, card)
    if route == "multi":
        assert "shot.list" in change["request"]["products"]
    else:
        node, = plan["nodes"]
        assert node["engine"] == "video" and node["freeCreation"]
        assert node["seconds"] == fields.get("seconds", 4)


def test_overlong_unbroken_image_clip_uses_image_limit(board, monkeypatch):
    add_source(board[1], FRAME)
    card = replay(board, monkeypatch, "用这张图一镜到底拍9秒", {"creation": {
        "output": "video", "prompt": "推镜", "sourceId": FRAME, "seconds": 9}})
    assert card["kind"] == "clarification" and "8 秒" in card["reply"] and "9 秒" in card["reply"]
    assert not board[0].director._pending


@pytest.mark.parametrize("source,kind,target", [(FRAME, "image", "video"), (DRAFT, "text", "image"), (DRAFT, "text", "video")])
@pytest.mark.parametrize("explicit", [True, False])
def test_unrendered_source_can_only_offer_wiring(board, monkeypatch, source, kind, target, explicit):
    _, ctx = board
    add_source(ctx, source)
    reference = {"sourceId": source} if explicit else {"sourceKind": kind}
    card = replay(board, monkeypatch, "沿用这个素材制作", {"continueGoal": True, "creation": {
        "output": target, "prompt": "海面日出", **reference}})
    assert card["draftOnly"] and not card["continueGoal"] and not card["autoRun"]
    assert "还没有就绪产物" in card["reply"]
    plan, change = apply(board, card)
    result, = [n for n in plan["nodes"] if n["id"] != source]
    assert result["inputs"] == [source] and change["edits"][source] == ctx["edits"][source]


@pytest.mark.parametrize("state", ["archived", "failed", "ambiguous", "empty"])
def test_blocked_source_cannot_become_wiring_draft(board, monkeypatch, state):
    api, ctx = board
    add_source(ctx, FRAME)
    if state == "ambiguous":
        add_source(ctx, "shot.image:manual-other")
    elif state == "empty":
        ctx["edits"][FRAME] = {}
    else:
        ready(board, monkeypatch, {FRAME: {"status": "failed" if state == "failed" else "ready",
                                          "previousPlan": state == "archived"}})
    card = replay(board, monkeypatch, "让这张图动起来", {"creation": {
        "output": "video", "prompt": "慢推", "sourceKind": "image"}})
    assert card["kind"] == "clarification" and not api.director._pending


def test_empty_canvas_does_not_report_six_shots(board):
    api, ctx = board
    facts = api.director.observe(ctx, build_engine_plan(ctx["request"]))
    assert facts["nodeCount"] == facts["shotCount"] == 0


@pytest.mark.parametrize("mode", ["suggest", "low", "authorized"])
@pytest.mark.parametrize("automatic", [False, True])
def test_draft_confirmation_api(board, monkeypatch, mode, automatic):
    api, ctx = board
    ctx["seriesKey"] = str(uuid4())
    session = create(api, ctx)
    calls = []

    def stream(client, messages, *, before_request, **kw):
        before_request()
        calls.append(1)
        args = {"creation": {"output": "image", "prompt": "林间小屋", "assumption": "林间小屋"},
                "continueGoal": True}
        yield {"tool_calls": [{"id": "draft", "function": {"name": "edit_canvas", "arguments": json.dumps(args)}}]}

    monkeypatch.setattr(director_dialogue, "_stream", stream)
    status, _ = message(api, session, "画张图", workflowVersion=2, preferModel=True, modelId="fixture", automation=mode)
    assert status == 200
    deadline = monotonic() + 6
    while True:
        state = api.route("GET", path(session, "state"), {})[1]
        if state["pending"]:
            break
        assert monotonic() < deadline, state
        sleep(.02)
    card, = state["pending"]
    assert card["risk"] == "confirm" and card["draftOnly"] and card["requiresAuthorization"]
    assert not card["autoRun"] and not card["continueGoal"]
    status, result = approval(api, session, card, automatic=automatic)
    assert status == (403 if automatic else 200), result
    assert calls == [1] and not api.runs.all()


@pytest.mark.parametrize("current", [True, False])
def test_real_png_current_or_stale(board, monkeypatch, current):
    api, ctx = board
    encoded = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
    status, upload = api.route("POST", "/v1/workflow-frames", {"image": encoded})
    assert status == 201, upload
    name = upload["frame"]
    url = "/v1/workflow-media/" + name
    assert api.route("GET", url, {})[0] == 200
    add_source(ctx, FRAME)
    record = {"status": "ready", "value": {"image": url}}
    monkeypatch.setattr(api.director, "_node_records", lambda *a: [(FRAME, record, SimpleNamespace(run_id="prev"), current)])
    card = replay(board, monkeypatch, "把这张图改成黄昏", {"creation": {
        "output": "image", "sourceKind": "image", "prompt": "保持构图，光线改为黄昏"}})
    if current:
        plan, change = apply(board, card)
        result, = [node for node in plan["nodes"] if node["id"] != FRAME]
        assert change["edits"][result["id"]]["referenceImage"] == name
        assert change["edits"][FRAME] == ctx["edits"][FRAME]
    else:
        assert card["kind"] == "clarification" and not api.director._pending
