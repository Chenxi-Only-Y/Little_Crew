"""Pure graph requests must not turn a project title into a paid creative brief."""
from copy import deepcopy
import json
from time import monotonic, sleep
from uuid import uuid4

import pytest

from little_crew.runtime import director_dialogue
from little_crew.runtime.director_workflow_template import structure_only
from test_director_routing import board, replay, apply
from test_director_sessions import approval, create, message, path

MISTAKE = {"creation": {"output": "video", "prompt": "凭空编造的雨夜故事", "assumption": "暂拟情节"},
           "continueGoal": True}
STAGES = {"script.final", "character.sheet", "scene.library", "shot.list"}


@pytest.mark.parametrize("text,call", [
    ("帮我构建工作流", MISTAKE),
    ("请先搭一套基础工作流。", {"operations": [{"op": "add", "artifact": "shot.video", "shotNumber": 1}]}),
    ("给本集搭个工作流", {"creation": {"output": "image", "prompt": "凭空编造"}}),
    ("我只想先把这集的准备工作串起来", {"template": "episode_workflow", "continueGoal": True}),
])
def test_structure_only(board, monkeypatch, text, call):
    card = replay(board, monkeypatch, text, call)
    assert card["workflowOnly"] and not card["continueGoal"] and not card.get("draftOnly")
    plan, change = apply(board, card)
    assert len(plan["nodes"]) == 4 and {n["artifact"] for n in plan["nodes"]} == STAGES
    assert len(plan["edges"]) == 5 and not change["edits"]
    assert not change["request"].get("script") and "凭空编造" not in str(change)
    assert "选用模型" not in str(card) and "暂定创意" not in str(card)
    board[1].update(request=change["request"], edits=change["edits"])
    again = replay(board, monkeypatch, "帮我构建工作流", MISTAKE)
    assert again["kind"] == "clarification" and len(again["choices"]) == 3


def test_existing_script_node_is_preserved(board, monkeypatch):
    _, context = board
    context["request"]["additions"] = [{"id": "original", "artifact": "script.final",
                                         "position": {"x": 10, "y": 20}}]
    context["edits"]["script.final:manual-original"] = {"sourceText": "我写好的原文"}
    before = deepcopy(context["edits"])
    plan, change = apply(board, replay(board, monkeypatch, "帮我构建工作流", MISTAKE))
    assert len(plan["nodes"]) == 4 and len(plan["edges"]) == 5 and change["edits"] == before


def test_graph_request_cannot_dispatch_or_delete(board, monkeypatch):
    card = replay(board, monkeypatch, "帮我构建工作流",
                  {"action": "run", "scope": "node", "nodeId": "bad"}, name="run_nodes")
    assert card["workflowOnly"] and not card["continueGoal"]
    plan, change = apply(board, card)
    board[1].update(request=change["request"], edits=change["edits"])
    original = plan["nodes"][0]["id"]
    response = replay(board, monkeypatch, "帮我构建工作流",
                      {"operations": [{"op": "remove", "nodeId": original}]})
    assert response["kind"] == "clarification" and not board[0].runs.all()


def test_conflicting_manuscript_sources_are_not_combined(board, monkeypatch):
    files = [{"kind": "text", "text": word, "name": word + ".txt"} for word in ("上卷", "下卷")]
    result = replay(board, monkeypatch, "构建工作流", MISTAKE, attachments=files)
    assert result["kind"] == "clarification" and not board[0].director._pending


def test_explicit_scope_not_expanded(board, monkeypatch):
    board[1]["directorScope"] = "season"
    result = replay(board, monkeypatch, "构建工作流", MISTAKE)
    assert result["kind"] == "clarification" and not board[0].director._pending


@pytest.mark.parametrize("attached", [True, False])
def test_workflow_uses_exact_manuscript(board, monkeypatch, attached):
    script = "[场1] 小屋\n@林夏 关灯。\n[场2] 站台\n她把票放回了口袋。"
    files = [{"kind": "text", "text": script, "name": "短剧.txt"}] if attached else []
    if not attached:
        board[1]["request"].update(manual=False, script=script, products=["script.final"], scriptMode="direct",
                                   shotMode="storyboard")
    plan, change = apply(board, replay(board, monkeypatch, "构建工作流", MISTAKE, attachments=files))
    assert change["request"]["script"] == script
    assert {n["artifact"] for n in plan["nodes"]} == STAGES and not change.get("continueGoal")


@pytest.mark.parametrize("text", ["做个短片", "帮我构建工作流并生成视频", "搭建工作流的方法是什么？",
                                  "给我做个 ComfyUI 工作流", "先做一集", "帮我搭一套角色工作流",
                                  "根据这段剧情生成单镜视频", "帮我搭一个工作流，先只要角色参考图"])
def test_no_keyword_takeover(text):
    assert not structure_only(text)


def test_workflow_wrong_tool_requires_manual_confirmation(board, monkeypatch):
    api, context = board
    context["seriesKey"] = str(uuid4())
    session = create(api, context)

    def stream(client, messages, *, before_request, **kw):
        before_request()
        assert "structureOnly" in json.dumps(messages)
        yield {"tool_calls": [{"id": "mistake", "function": {"name": "edit_canvas",
                                                         "arguments": json.dumps(MISTAKE)}}]}

    monkeypatch.setattr(director_dialogue, "_stream", stream)
    status, result = message(api, session, "帮我构建工作流", workflowVersion=2, preferModel=True,
                             modelId="fixture", automation="authorized")
    assert status == 200, result
    deadline = monotonic() + 6
    while True:
        state = api.route("GET", path(session, "state"), {})[1]
        if state["pending"]:
            break
        assert monotonic() < deadline, state
        sleep(.02)
    card, = state["pending"]
    assert card["workflowOnly"] and not card["autoRun"] and card["risk"] == "confirm"
    assert approval(api, session, card, automatic=True)[0] == 403
    assert approval(api, session, card, automatic=False)[0] == 200
    assert not api.runs.all()
