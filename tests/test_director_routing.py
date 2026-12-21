"""Offline replay of planner tool calls. These cases measure routing, not LLM intent accuracy."""
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import director_capabilities as caps, director_creation as creation, director_dialogue
from little_crew.runtime.director_canvas_view import catalog
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow

FRAME = "shot.image:manual-frame"
DRAFT = "script.draft:manual-copy"


@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr("little_crew.runtime.comfy_plugin.env_path", lambda: tmp_path / "env")
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path / "outputs"))
    monkeypatch.setattr(creation.role_overrides, "model_choices", lambda: [{"configured": True, "id": "mock-text"}])
    monkeypatch.setattr(caps.canvas_models, "registered_video_choices", lambda: [
        dict(id="registry-video:" + mode, title=mode, videoModes=["video." + mode], configured=True,
             minDurationS=3, maxDurationS=limit) for mode, limit in (("t2v", 10), ("i2v", 8), ("r2v", 6))])
    monkeypatch.setattr(caps.canvas_models, "image_model_choices", lambda: [
        dict(id="registry-image:" + key, configured=True, title=key, roles=["first_frame_designer"],
             sceneReferenceEdits=key == "edit") for key in ("still", "edit")])
    monkeypatch.setattr(caps.http_image, "image_service_choices", lambda: [])
    monkeypatch.setattr(director_dialogue, "select_client", lambda _=None: SimpleNamespace(
        model_id="fixture", spec=SimpleNamespace(display_name="Fixture")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    api = ApiServer()
    monkeypatch.setattr(api.director, "_probe_service", lambda _: pytest.fail("unexpected live probe"))
    return api, {"request": {"episodeId": "E02", "manual": True}, "edits": {}}


def add_source(ctx, node_id):
    artifact, token = node_id.split(":manual-")
    ctx["request"].setdefault("additions", []).append(
        {"id": token, "artifact": artifact, "freeCreation": True, "position": {"x": 0, "y": 0}})
    ctx["edits"][node_id] = {"sourceText": "原有素材"}


def replay(board, monkeypatch, message, arguments, name="edit_canvas", attachments=()):
    api, ctx = board
    original = deepcopy(ctx)
    def stream(client, messages, *, before_request, **kwargs):
        before_request()
        assert "productionCapabilities" in json.dumps(messages, ensure_ascii=False)
        yield {"tool_calls": [{"id": "call", "function": {"name": name, "arguments": json.dumps(arguments)}}]}
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    token = api.director._offer_model(ctx, build_engine_plan(ctx["request"])["hash"], model="fixture",
        message=message, history="", provider_hash="fixture", brief=None, effort="none", references=list(attachments),
        mode="orchestration", local_hint="", workflow_version=2)
    events = []
    api.director.model_reply({"id": token, "context": ctx, "confirmed": True}, events.append)
    assert events[-1]["kind"] == "result"
    assert not api.runs.all() and ctx == original
    return events[-1]["value"]


def apply(board, card):
    api, ctx = board
    assert card["kind"] == "proposal" and not card.get("autoRun")
    status, change = api.director.apply({"id": card["id"], "context": ctx, "confirmed": True})
    assert status == 200 and not api.runs.all()
    plan = build_engine_plan(change["request"])
    assert plan["hash"] == change["nextPlanHash"]
    return plan, change


# Raw user request, simulated semantic constraints, expected path after validation.
CASES = [
    ("写一句宣传语", "text", {}, "text"),
    ("只要文字，给我一个故事梗概", "text", {}, "text"),
    ("拟一段对白，别做图", "text", {}, "text"),
    ("给我的短片想个名字", "text", {}, "text"),
    ("先写旁白草稿", "text", {}, "text"),
    ("画张雨夜站台", "image", {}, "image"),
    ("做一张水彩图", "image", {"style": "水彩"}, "image"),
    ("海报先来一张，走云端", "image", {"channel": "cloud"}, "image"),
    ("请用 registry-image:edit 画分镜草图", "image", {}, "edit"),
    ("只要一张封面，模型选 edit", "image", {"imageService": "registry-image:edit"}, "edit"),
    ("先写文案再出图", "image", {"draftFirst": True}, "text-image"),
    ("做个女孩雨夜等车的短片", "video", {}, "t2v"),
    ("这个创意直接变成视频", "video", {"script": "idea"}, "t2v"),
    ("给我 3 秒小片段", "video", {"seconds": 3}, "t2v"),
    ("十秒一镜到底", "video", {"seconds": 10}, "t2v"),
    ("只用文字，直接做 6 秒", "video", {"videoModel": "registry-video:t2v", "seconds": 6}, "t2v"),
    ("先帮我写两句再做短片", "video", {"draftFirst": True}, "text-video"),
    ("先出文案后生成八秒视频", "video", {"draftFirst": True, "seconds": 8}, "text-video"),
    ("用已有的文案做九秒视频", "video", {"sourceId": DRAFT, "seconds": 9}, "copy-video"),
    ("用这份文案出图", "image", {"sourceId": DRAFT}, "copy-image"),
    ("让这张图动起来", "video", {"sourceId": FRAME}, "i2v"),
    ("用这张首帧慢推八秒", "video", {"sourceId": FRAME, "seconds": 8}, "i2v"),
    ("这张图做九秒，不要拆镜", "video", {"sourceId": FRAME, "seconds": 9}, "ask"),
    ("从上一张图延展一张雨景", "image", {"sourceKind": "image"}, "ask"),
    ("按这段视频重做一个", "video", {"sourceKind": "video"}, "ask"),
    ("帮我把这一张图的颜色换了", "image", {"sourceId": FRAME}, "ask"),
    ("拍个十一秒短片", "video", {"seconds": 11}, "multi"),
    ("多个镜头表现火车进站", "video", {"multiShot": True}, "multi"),
    ("四镜共 20 秒", "video", {"shots": 4, "seconds": 20}, "multi"),
    ("用三镜说完这个故事", "video", {"shots": 3}, "multi"),
    ("先把镜头表排好", "storyboard", {}, "board"),
    ("先拆成八个镜头，停在分镜", "storyboard", {"shots": 8}, "board"),
    ("只出分镜，不需要角色图", "storyboard", {"continuity": ["character"]}, "board"),
    ("我要逐镜首帧", "frames", {}, "frames"),
    ("两镜的首帧就够了", "frames", {"shots": 2}, "frames"),
    ("四张首帧，固定女主", "frames", {"shots": 4, "continuity": ["character"]}, "characters"),
    ("雨天和雪天都在同一车站取景，给我首帧", "frames", {"continuity": ["scene"]}, "scenes"),
    ("这几张首帧里手表外形一致", "frames", {"continuity": ["prop"]}, "props"),
    ("视频全程保持两人长相", "video", {"continuity": ["character"]}, "consistent"),
    ("同一场景不同机位做短片", "video", {"continuity": ["scene"]}, "consistent"),
    ("这把伞在各镜都要一样，拍成视频", "video", {"continuity": ["prop"]}, "consistent"),
    ("我要做连续剧，先怎么分集", "series", {}, "ask"),
    ("做两集，寻找与重逢", "series", {"episodes": ["寻找", "重逢"]}, "series"),
    ("做三集，出发、中转、到达", "series", {"episodes": ["出发", "中转", "到达"]}, "series"),
    ("只用本机生成视频", "video", {}, "ask"),
    ("仅本地生图，不能联网", "image", {"channel": "cloud"}, "ask"),
    ("用 ComfyUI 画一个车站", "image", {}, "ask"),
    ("在本地做一套首帧", "frames", {}, "ask"),
    ("不能转云端，给我做文案", "text", {"channel": "local"}, "ask"),
    ("全程本机做两集", "series", {"episodes": ["上", "下"]}, "ask"),
]


@pytest.mark.parametrize("message,output,fields,expected", CASES, ids=[f"route-{i:02}" for i in range(1, len(CASES)+1)])
def test_offline_routes(board, monkeypatch, message, output, fields, expected):
    api, ctx = board
    if source := fields.get("sourceId"):
        add_source(ctx, source)
    intent = {"output": output, "prompt": message, **fields}
    card = replay(board, monkeypatch, message, {"creation": intent})
    if expected == "ask":
        assert card["kind"] == "clarification" and not api.director._pending
        return
    if expected == "series":
        assert card["op"] == "production" and not card["autoRun"]
        assert len(api.director._pending[card["id"]].change["episodePlans"]) == len(fields["episodes"])
        return
    plan, change = apply(board, card)
    nodes, edits, req = plan["nodes"], change["edits"], change["request"]
    if expected in ("multi", "board", "frames", "characters", "scenes", "props", "consistent"):
        products = set(req["products"])
        base = {"script.draft", "script.planning", "script.final", "shot.list"}
        if expected in {"multi", "consistent"}:
            base.add("shot.video")
            assert req["videoModel"] == "registry-video:" + ("i2v" if expected == "consistent" else "t2v")
        if expected not in {"multi", "board"}:
            base.add("shot.image")
            for kind in fields.get("continuity", []):
                base.update({"character": {"character.sheet", "character.anchor_set"},
                             "scene": {"scene.library", "scene.image"}, "prop": {"prop.image"}}[kind])
        assert products == base
        assert req.get("productionShotTarget") == fields.get("shots")
        return
    assert len(nodes) == (2 if source or fields.get("draftFirst") else 1)
    node = nodes[-1]
    assert node["engine"] == output and node["freeCreation"]
    if len(nodes) == 2:
        assert node["inputs"] == [nodes[0]["id"]]
        if source:
            assert nodes[0]["id"] == source and edits[source] == ctx["edits"][source]
        else:
            assert nodes[0]["artifact"] == "script.draft"
    patch = edits[node["id"]]
    if output == "video":
        assert patch["videoModel"] == "registry-video:" + ("i2v" if expected == "i2v" else "t2v")
        assert node["seconds"] == fields.get("seconds", 4)
    if output == "image":
        assert patch["imageService"] == "registry-image:" + ("edit" if expected == "edit" else "still")
    assert message in patch["sourceText"]


def ready(board, monkeypatch, records):
    harness = board[0].director
    original = harness.observe
    monkeypatch.setattr(harness, "observe", lambda ctx, plan: {**original(ctx, plan), "nodes": records})


@pytest.mark.parametrize("selected,second,stale,expected", [
    (None, False, False, FRAME), (None, True, False, None), (None, False, True, None),
    (FRAME, True, False, FRAME), (FRAME, True, True, None), ("shot.image:manual-b", True, False, "shot.image:manual-b"),
])
def test_resolve_this_image_only_if_unambiguous_and_current(board, monkeypatch, selected, second, stale, expected):
    api, ctx = board
    add_source(ctx, FRAME)
    records = {FRAME: {"status": "ready", "previousPlan": stale}}
    if second:
        add_source(ctx, "shot.image:manual-b")
        records["shot.image:manual-b"] = {"status": "ready"}
    ctx["selected"] = selected
    ready(board, monkeypatch, records)
    card = replay(board, monkeypatch, "让这张图动起来", {"creation": {
        "output": "video", "sourceKind": "image", "prompt": "风吹动衣角"}})
    if not expected:
        assert card["kind"] == "clarification" and not api.director._pending
    else:
        plan, change = apply(board, card)
        assert plan["nodes"][-1]["inputs"] == [expected]
        assert change["edits"][plan["nodes"][-1]["id"]]["videoModel"] == "registry-video:i2v"


@pytest.mark.parametrize("mention,expected", [(True, "registry-video:i2v"), (False, "registry-video:t2v")])
def test_explicit_reference_wins_over_selection_fresh_creation_ignores_it(board, monkeypatch, mention, expected):
    _, ctx = board
    add_source(ctx, FRAME)
    add_source(ctx, DRAFT)
    ctx["selected"] = DRAFT
    attachments = [{"kind": "node", "nodeId": FRAME, "mention": "原图"}] if mention else []
    card = replay(board, monkeypatch, "@原图 让它动起来" if mention else "新做一段海浪",
                  {"creation": {"output": "video", "prompt": "海浪"}}, attachments=attachments)
    plan, change = apply(board, card)
    assert change["edits"][plan["nodes"][-1]["id"]]["videoModel"] == expected


@pytest.mark.parametrize("kind,output,model,field", [
    ("image", "video", "registry-video:i2v", "referenceImage"),
    ("image", "image", "registry-image:edit", "referenceImage"),
    ("video", "video", "registry-video:r2v", "referenceVideo"),
])
def test_composer_upload_is_the_actual_workflow_input(board, monkeypatch, kind, output, model, field):
    api, ctx = board
    media = "a" * 32 + (".png" if kind == "image" else ".mp4")
    source = {"kind": kind, "name": "车站", "url": media}
    attachments = api.director_sessions._attachments([source], build_engine_plan(ctx["request"]))
    assert attachments[0]["url"] == "/v1/workflow-media/" + media
    card = replay(board, monkeypatch, "按附件做一版", {"creation": {
        "output": output, "prompt": "风吹动衣角", "sourceKind": kind}}, attachments=attachments)
    plan, change = apply(board, card)
    _, workflow = engine_workflow({"plan": change["request"], "confirmedHash": plan["hash"],
                                   "edits": change["edits"]}, validate_dispatch=False)
    node, = workflow["nodes"]
    assert node[field] == media and not node.get("adoptReference")
    assert node["params"]["imageService" if output == "image" else "videoModel"] == model
    if output == "video":
        assert node["params"]["videoInput"] == "auto"


@pytest.mark.parametrize("url", ["../" + "a" * 32 + ".png", "https://example.org/a.png", "a" * 32 + ".mp4"])
def test_malformed_or_mistyped_attachments_fail_closed(board, url):
    api, ctx = board
    with pytest.raises(ValueError):
        api.director_sessions._attachments([{"kind": "image", "name": "图", "url": url}],
                                           build_engine_plan(ctx["request"]))


@pytest.mark.parametrize("address,live,expected_probes,planned", [
    ("http://127.0.0.1:8790", True, 1, True), ("http://[::1]:8790", False, 1, False),
    ("http://localhost:8790", True, 1, True), ("http://remote.invalid", True, 0, False),
    ("http://localhost@remote.invalid", True, 0, False), ("", True, 0, False),
])
def test_require_local_even_when_tool_omits_channel(board, monkeypatch, address, live, expected_probes, planned):
    api, ctx = board
    probes = []
    monkeypatch.setattr(api.director, "_probe_service", lambda key: probes.append(key) or live)
    monkeypatch.setattr(caps.http_image, "image_service_choices", lambda: [{"id": "http-image:legacy", "title": "原画"}])
    monkeypatch.setattr(caps.http_image, "select_image_backend", lambda _: SimpleNamespace(
        endpoint=address, body_template="{reference_images}"))
    card = replay(board, monkeypatch, "只用本地画一张海报", {"creation": {"output": "image", "prompt": "海报"}})
    assert len(probes) == expected_probes
    assert "http://" not in json.dumps(catalog("shot.image"))
    if planned:
        plan, change = apply(board, card)
        assert change["edits"][plan["nodes"][0]["id"]]["imageService"] == "http-image:legacy"
    else:
        assert card["kind"] == "clarification" and not api.director._pending


def test_no_model_allows_only_draft(board, monkeypatch):
    monkeypatch.setattr(caps.canvas_models, "image_model_choices", lambda: [])
    card = replay(board, monkeypatch, "帮我画海报", {
        "creation": {"output": "image", "prompt": "海报"}, "continueGoal": True})
    assert card["needsModel"] and not card["continueGoal"] and not card["autoRun"]


def test_local_h3_uses_only_existing_frame(board, monkeypatch):
    from little_crew.runtime import video_operator
    api, ctx = board
    add_source(ctx, FRAME)
    monkeypatch.setattr(video_operator, "_h3_url", lambda: "http://127.0.0.1:7777")
    monkeypatch.setattr(api.director, "_probe_service", lambda key: key == "h3")
    card = replay(board, monkeypatch, "只在本地让原图动起来", {"creation": {
        "output": "video", "sourceId": FRAME, "prompt": "眨眼"}})
    plan, change = apply(board, card)
    assert change["edits"][plan["nodes"][-1]["id"]]["videoModel"] == "h3"


@pytest.mark.parametrize("message,expected", [("只在本地跑这个节点", "clarification"), ("运行文案", "proposal")])
def test_direct_run_cannot_bypass_local_limit(board, monkeypatch, message, expected):
    api, ctx = board
    add_source(ctx, DRAFT)
    ctx["edits"][DRAFT]["model"] = "mock-text"
    card = replay(board, monkeypatch, message, {"action": "run", "nodeId": DRAFT}, "run_nodes")
    assert card["kind"] == expected
    if expected == "clarification":
        assert not api.director._pending
    else:
        assert card["cost"]["status"] != "local" and not card["autoRun"]


def test_one_ready_input_does_not_dispatch_the_source_again(board, monkeypatch):
    _, ctx = board
    add_source(ctx, DRAFT)
    ctx["edits"][DRAFT]["model"] = "mock-text"
    add_source(ctx, FRAME)
    ctx["request"]["links"] = [{"from": DRAFT, "to": FRAME}]
    ready(board, monkeypatch, {DRAFT: {"status": "ready"}})
    card = replay(board, monkeypatch, "只跑图片", {"action": "run", "nodeId": FRAME}, "run_nodes")
    assert card["nodeExecution"] == {"target": FRAME, "reuseInputs": True}
    assert [item["id"] for item in card["affected"]] == [FRAME]


def test_unspecified_duration_fits_selected_model(board, monkeypatch):
    monkeypatch.setattr(caps.canvas_models, "registered_video_choices", lambda: [
        dict(id="registry-video:fixed", title="fixed", videoModes=["video.t2v"], configured=True,
             minDurationS=6, maxDurationS=6)])
    card = replay(board, monkeypatch, "做一段日出", {"creation": {"output": "video", "prompt": "日出"}})
    plan, _ = apply(board, card)
    assert plan["nodes"][0]["seconds"] == 6


@pytest.mark.parametrize("kind,source,ext,field,model", [
    ("image", FRAME, ".png", "referenceImage", "registry-image:edit"),
    ("video", "shot.video:manual-film", ".mp4", "referenceVideo", "registry-video:r2v"),
])
@pytest.mark.parametrize("state", ["ready", "archived", "missing"])
def test_same_kind_uses_only_verified_media(board, monkeypatch, tmp_path, kind, source, ext, field, model, state):
    api, ctx = board
    add_source(ctx, source)
    name = "b"*32 + ext
    if state != "missing":
        (tmp_path / name).write_bytes(b"fixture")
    monkeypatch.setattr(api.director, "_media_root", lambda: tmp_path)
    record = {"status": "ready", "value": {kind: "/v1/workflow-media/" + name}}
    monkeypatch.setattr(api.director, "_node_records",
                        lambda *args: [(source, record, SimpleNamespace(run_id="run"), state != "archived")])
    card = replay(board, monkeypatch, "以原版为参考调整色调", {"creation": {
        "output": kind, "sourceId": source, "prompt": "清晨色调"}})
    if state != "ready":
        assert card["kind"] == "clarification" and not api.director._pending
        return
    plan, change = apply(board, card)
    assert len(plan["nodes"]) == 2 and not plan["edges"]
    assert change["edits"][source] == ctx["edits"][source]
    result, = [node for node in plan["nodes"] if node["id"] != source]
    patch = change["edits"][result["id"]]
    assert patch[field] == name and model in patch.values()


@pytest.mark.parametrize("message,expected", [
    ("不走本地，给我出图", "auto"), ("只在本机跑", "local"), ("不要用 ComfyUI", "auto"),
    ("全程离线制作", "local"), ("不能转云端", "local"), ("不允许调用云端模型", "local"),
    ("用 ComfyUI 试试", "comfyui"),
])
def test_channel_restrictions(message, expected):
    assert caps.channel_for({"prompt": "用ComfyUI，只用本机"}, message) == expected


@pytest.mark.parametrize("status,expected", [("ready", True), ("http_only", False), ("offline", False)])
def test_local_probe_requires_protocol_not_homepage(monkeypatch, status, expected):
    from little_crew.api import settings
    monkeypatch.setattr(settings, "_connection", lambda key: ("http://127.0.0.1:8188", None, {}))
    monkeypatch.setattr(settings, "_probe_address", lambda *args: {"status": status})
    assert settings.director_service_ready("legacy") is expected


def test_no_model_switch_or_downgrade_for_referenced_video(board, monkeypatch):
    attachment = {"kind": "video", "name": "参考", "url": "/v1/workflow-media/" + "a"*32 + ".mp4"}
    card = replay(board, monkeypatch, "只用 registry-video:t2v 处理这个视频", {
        "creation": {"output": "video", "prompt": "更换布景", "videoModel": "registry-video:r2v"}},
        attachments=[attachment])
    assert card["kind"] == "clarification" and not board[0].director._pending


def test_no_cloud_when_comfyui_requested_even_if_tool_uses_operations(board, monkeypatch):
    card = replay(board, monkeypatch, "用 ComfyUI 出图", {
        "operations": [{"op": "add", "artifact": "shot.image", "freeCreation": True}]})
    assert card["kind"] == "clarification" and not board[0].director._pending


def test_h3_does_not_accept_local_text_to_video(board, monkeypatch):
    card = replay(board, monkeypatch, "只用本机生成短片", {
        "creation": {"output": "video", "prompt": "大雨", "videoModel": "h3"}})
    assert card["kind"] == "clarification" and "首帧" in card["reply"]
