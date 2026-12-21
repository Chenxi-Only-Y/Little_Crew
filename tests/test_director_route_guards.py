"""Planner regressions from the live routing run. No provider calls."""
import json
from uuid import uuid4

import pytest

from little_crew.runtime import director_capabilities as caps, director_dialogue
from little_crew.runtime.director_creation import grounded_limits
from little_crew.runtime.engine_canvas import build_engine_plan
from test_director_routing import DRAFT, add_source, apply, board, replay
from test_director_sessions import create, message, path


@pytest.mark.parametrize("output,field,short,expected", [
    ("image", "imageService", "edit", "registry-image:edit"),
    ("image", "imageService", "EDIT", "registry-image:edit"),
    ("video", "videoModel", "t2v", "registry-video:t2v"),
])
def test_short_model_name_resolves_to_configured_id(board, monkeypatch, output, field, short, expected):
    card = replay(board, monkeypatch, "模型选 " + short, {
        "creation": {"output": output, "prompt": "车站", field: short}})
    plan, change = apply(board, card)
    assert change["edits"][plan["nodes"][0]["id"]][field] == expected


@pytest.mark.parametrize("output", ["image", "text"])
def test_idea_is_not_a_script_import(board, monkeypatch, output):
    card = replay(board, monkeypatch, "做个草案", {"creation": {
        "output": output, "prompt": "车站", "script": "idea", "assumption": "暂定车站"}})
    assert card["draftOnly"]
    plan, _ = apply(board, card)
    node, = plan["nodes"]
    assert node["freeCreation"] and node["engine"] == output
    assert grounded_limits({"output": output, "script": "attachment"}, "沿用原文")["script"] == "attachment"


def test_duplicate_title_requires_full_model_id(board, monkeypatch):
    rows = caps.canvas_models.image_model_choices()
    for row in rows:
        row["title"] = "shared"
    monkeypatch.setattr(caps.canvas_models, "image_model_choices", lambda: rows)
    card = replay(board, monkeypatch, "用 shared 画封面", {"creation": {
        "output": "image", "prompt": "车站", "imageService": "shared"}})
    assert card["kind"] == "clarification" and not board[0].director._pending
    assert caps.model_id(rows, "registry-image:edit") == "registry-image:edit"


@pytest.mark.parametrize("text,fields,expected", [
    ("女孩雨夜等车的短片", {"seconds": 10}, 4),
    ("一镜到底，不用分镜", {"seconds": 10, "multiShot": True}, 4),
    ("拍八秒", {"seconds": 5}, 8),
    ("宣传片 6s", {"seconds": 7}, 6),
    ("用三个人和两辆车拍短片", {"shots": 3, "seconds": 8}, 4),
])
def test_duration_comes_from_request_or_default(board, monkeypatch, text, fields, expected):
    card = replay(board, monkeypatch, text, {"creation": {
        "output": "video", "prompt": "模型自行写了九秒、三个镜头", **fields}})
    plan, _ = apply(board, card)
    node, = plan["nodes"]
    assert node["seconds"] == expected


@pytest.mark.parametrize("message,count", [
    ("用三镜说完这个故事", 3),
    ("用四个镜头讲述一场告别", 4),
])
def test_inferred_video_is_a_draft_only(board, monkeypatch, message, count):
    card = replay(board, monkeypatch, message, {"continueGoal": True, "creation": {
        "output": "storyboard", "prompt": "雨夜车站", "assumption": "暂定车站。"}})
    assert card["draftOnly"] and not card["continueGoal"] and not card["autoRun"] and not card["autoApply"]
    _, change = apply(board, card)
    req = change["request"]
    assert req["productionShotTarget"] == count
    assert "shot.video" in req["products"] and "shot.image" not in req["products"]
    assert req["videoModel"] == "registry-video:t2v"


@pytest.mark.parametrize("message,output", [
    ("用三镜说完这个故事，只要分镜", "video"),
    ("用三个镜头讲述告别，停在镜头表", "frames"),
    ("请设计四个镜头讲述一场告别", "storyboard"),
    ("用三镜讲完，不做视频", "storyboard"),
    ("用三镜说完这个故事的分镜方案", "storyboard"),
])
def test_planning_scope_does_not_expand_to_media(board, monkeypatch, message, output):
    card = replay(board, monkeypatch, message, {"creation": {"output": output, "prompt": "拍成视频"}})
    _, change = apply(board, card)
    products = set(change["request"]["products"])
    assert "shot.list" in products and not products.intersection({"shot.image", "shot.video"})


def test_same_place_multiple_angles_build_scene_reference(board, monkeypatch):
    card = replay(board, monkeypatch, "同一场景不同机位做短片", {"creation": {
        "output": "video", "prompt": "车站", "multiShotQuote": "同一场景不同机位"}})
    _, change = apply(board, card)
    req = change["request"]
    assert {"scene.library", "scene.image", "shot.list", "shot.image", "shot.video"} <= set(req["products"])
    assert req["videoModel"] == "registry-video:i2v"
    assert not req.get("productionShotTarget")


def test_negated_camera_change_is_single_clip(board, monkeypatch):
    card = replay(board, monkeypatch, "同一场景不要多机位，一镜到底", {"creation": {
        "output": "video", "prompt": "车站", "multiShotQuote": "多机位"}})
    plan, _ = apply(board, card)
    node, = plan["nodes"]
    assert node["engine"] == "video"


@pytest.mark.parametrize("message,expected", [
    ("两镜的首帧就够了", set()),
    ("只要 3 张首帧图", set()),
    ("请给我逐镜首帧", set()),
    ("两镜的首帧，固定人物和地点", {"character.anchor_set", "scene.image"}),
])
def test_invented_story_does_not_require_assets(board, monkeypatch, message, expected):
    card = replay(board, monkeypatch, message, {"creation": {
        "output": "frames", "prompt": "同一老人在茶馆", "shots": 2, "continuity": ["character", "scene"],
        "assumption": "暂定同一老人和茶馆。"}})
    assert card["draftOnly"]
    _, change = apply(board, card)
    products = set(change["request"]["products"])
    assert "shot.image" in products
    assert products & {"character.anchor_set", "scene.image"} == expected


def test_missing_quota_does_not_turn_an_exclusion_into_a_target():
    assert "shots" not in grounded_limits({"output": "video"}, "不要三镜，拍个短片")
    assert "shots" not in grounded_limits({"output": "video"}, "最多四个镜头")


def test_weather_count_does_not_set_quota_or_followup_target(board, monkeypatch):
    card = replay(board, monkeypatch, "雨天和雪天都在同一车站取景，给我首帧", {"continueGoal": True,
        "creation": {"output": "frames", "prompt": "雨雪车站", "continuity": ["scene"], "shots": 2}})
    assert card["frameTarget"] == 0
    _, change = apply(board, card)
    assert "scene.image" in change["request"]["products"]
    assert not change["request"].get("productionShotTarget")


@pytest.mark.parametrize("text,shots,seconds", [
    ("四张首帧，时长二十秒", 4, 20),
    ("十二个镜头，时长一分钟", 12, 60),
    ("用三个镜头，每镜五秒", 3, 15),
    ("第三镜换成日落", None, None),
    ("第十二镜日落", None, None),
    ("三十个镜头，一分三十秒", 30, 90),
])
def test_limits_are_grounded(text, shots, seconds):
    value = grounded_limits({"output": "frames", "shots": 8, "seconds": 50}, text)
    assert value.get("shots") == shots and value.get("seconds") == seconds


@pytest.mark.parametrize("text", ["不能转云端，给我做文案", "这段不能联网", "全程本机做两集", "禁止调用云模型"])
def test_offline_message_never_enters_cloud_history(board, monkeypatch, text):
    api, ctx = board
    ctx["seriesKey"] = str(uuid4())
    session = create(api, ctx)
    monkeypatch.setattr(director_dialogue, "select_client", lambda *_: pytest.fail("cloud client selected"))
    def send():
        return message(api, session, text + " 私密素材甲", workflowVersion=2, preferModel=True,
                       attachments=[{"kind": "text", "name": "剧本", "text": "私密附件乙"}])
    status, result = send()
    assert status == 200 and result["kind"] == "clarification" and "未发送" in result["reply"]
    assert send() == (status, result)
    audit = json.dumps(api.route("GET", path(session, "audit"), {})[1], ensure_ascii=False)
    assert "私密素材甲" not in audit and "私密附件乙" not in audit
    assert not api.runs.all()


def test_local_render_preference_is_distinct_from_offline_dialogue():
    assert caps.offline_reply("云端对话，只在本机生成视频") is None
    assert caps.offline_reply("画面不要用云朵挡住太阳") is None
    assert caps.offline_reply("禁止使用云端服务") is not None
    assert caps.channel_for({}, "云端对话，只在本机生成视频") == "local"


def test_pending_source_read_is_empty_and_deduplicated_per_round(board, monkeypatch):
    api, ctx = board
    add_source(ctx, DRAFT)
    snapshots, queries = [], []
    def stream(client, messages, *, before_request, **kwargs):
        before_request()
        snapshots.append(messages)
        if len(snapshots) == 1:
            plan = json.loads(messages[-1]["content"])["项目快照"]["plan"]
            assert plan[0]["outputStatus"] == "not_generated"
            assert "video" in plan[0]["wireOnlyTo"]
            assert plan[0]["wiring"]["sourceKind"] == "text" and plan[0]["wiring"]["draftOnly"]
            yield {"tool_calls": [{"index": i, "id": str(i), "function": {
                "name": "read_artifact", "arguments": json.dumps({"nodeId": DRAFT})}} for i in (0, 1)]}
        else:
            replies = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
            assert len(replies) == 2 and replies[0] == replies[1]
            assert replies[0]["totalChars"] == 0 and replies[0]["excerpt"] == ""
            yield {"tool_calls": [{"id": "wire", "function": {"name": "edit_canvas",
                "arguments": json.dumps({"creation": {"output": "video", "prompt": "海浪", "sourceKind": "text"}})}}]}
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    token = api.director._offer_model(ctx, build_engine_plan(ctx["request"])["hash"], model="fixture",
        message="用这份文案拍视频", history="", provider_hash="fixture", brief=None, effort="none", references=[],
        mode="orchestration", local_hint="", workflow_version=2)
    api.director.model_reply({"id": token, "context": ctx, "confirmed": True}, queries.append)
    assert len([e for e in queries if e["kind"] == "tool" and e["tool"] == "read_artifact"]) == 1
    assert len(snapshots) == 2 and queries[-1]["value"]["draftOnly"] and not api.runs.all()
