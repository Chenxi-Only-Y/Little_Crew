"""Request-level output limits. No network or provider keys required."""
import json
from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from little_crew.agent import llm
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.runtime.engine_canvas import CATALOG, build_engine_plan, engine_workflow


@pytest.mark.parametrize("count,mode,length,expected", [
    (3, "romance", 80, 32768), (2, "action", 80, 32768), (3, "action", 80, 65536),
    (6, "romance", 80, 65536), (2, "suspense", 1200, 65536),
])
def test_batch_budget_excludes_other_scenes(count, mode, length, expected):
    artist = StoryboardArtistLlm(client=Mock(), fixed_counts={"S01": count, "S02": 8})
    batch = SimpleNamespace(scenes=[{"scene_id": "S01", "text": "灯" * length}])
    assert artist._output_tokens(batch, {"S01": {"strategy": mode}}) == expected


@pytest.mark.parametrize("manual", [None, 32768, 4096])
def test_workbench_to_storyboard_manual_limits_win(manual, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "offline-test")
    request = {"manual": True, "additions": [
        {"artifact": "shot.list", "id": "board", "position": {"x": 0, "y": 0}}]}
    target = "shot.list:manual-board"
    edit = {"sourceText": "[场1] 站台\n@林夏 等车。", "model": "deepseek-flash"}
    if manual:
        edit.update(maxTokens=manual, reasoningEffort="none")
    _, workflow = engine_workflow({
        "plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": target,
        "confirmModelUse": True, "edits": {target: edit}})
    params = workflow["nodes"][0]["params"]
    assert params.get("maxTokens") == manual
    client = llm.LlmClient("deepseek-flash", api_key="offline-test", max_retries=0)
    client.model_parameters = params
    client.require_license = Mock()
    client._post_with_retry = client._stream_chat = Mock(return_value=llm.LLMReply(text='{"shots": []}'))
    StoryboardArtistLlm(client=client)._generate_storyboard("test", "json", 65536)
    body = client._post_with_retry.call_args.args[1]
    assert body["max_tokens"] == (manual or 65536)
    assert body["thinking"]["type"] == ("disabled" if manual else "enabled")
    assert CATALOG["modelPresets"]["storyboard"]["maxTokens"] == 32768


@pytest.mark.parametrize("context,maximum,expected", [(100000, 16384, 16384), (8192, None, 8192 - 256 - 3)])
def test_mimo_limits_by_declared_capacity(context, maximum, expected):
    client = llm.LlmClient("deepseek-flash", api_key="offline-test")
    client.spec = SimpleNamespace(capability=SimpleNamespace(max_output_tokens=maximum, context_tokens=context))
    body = {"model": "mimo-v2.6-flash", "messages": [{"content": "灯"}], "max_tokens": 8192}
    client._apply_model_parameters(body, "/chat/completions", output_tokens=65536)
    assert "max_tokens" not in body
    assert body["max_completion_tokens"] == expected


def test_no_request_when_context_has_no_room_for_output():
    client = llm.LlmClient("deepseek-flash", api_key="offline-test")
    client.spec = SimpleNamespace(capability=SimpleNamespace(context_tokens=4096))
    body = {"messages": [{"content": "x" * 3900}], "max_tokens": 8192}
    with pytest.raises(llm.LLMError) as exc:
        client._apply_model_parameters(body, "/chat/completions")
    assert exc.value.kind == "context-limit"


@pytest.mark.parametrize("field,limit,ok", [
    ("max_tokens", 32768, True), ("max_completion_tokens", 32768, True), ("max_tokens", 8192, False)])
def test_stream_size_follows_request(monkeypatch, field, limit, ok):
    client = llm.LlmClient("deepseek-flash", api_key="offline-test", max_retries=0)
    part = "文" * 12500
    packet = json.dumps({"choices": [{"delta": {"content": part}}]}, ensure_ascii=False)
    stream = BytesIO((f"data: {packet}\n" * 2 + "data: [DONE]\n").encode())
    monkeypatch.setattr(llm._net, "urlopen", lambda *a, **kw: stream)
    monkeypatch.setattr(llm, "backend_slot", lambda *a: nullcontext())
    args = ("https://example.test/chat/completions", {field: limit}, 5)
    if ok:
        assert client._stream_chat(*args).text == part * 2
    else:
        with pytest.raises(llm.LLMError) as exc:
            client._stream_chat(*args)
        assert exc.value.kind == "output-limit"
