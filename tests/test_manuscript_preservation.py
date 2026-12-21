"""Long-form replay. No provider, media or production workspace."""
from types import SimpleNamespace as NS
from unittest.mock import Mock
import json

import pytest

from little_crew.agent.episode_showrunner import plan_episode_outline
from little_crew.agent.manuscript import attributed_speech, prose_blocks
from little_crew.agent.roles.scene_designer import SceneDesignerLlm
from little_crew.agent.roles.script_llm import ScreenwriterLlm
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.api.server import ApiServer
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.node_workflow import _reference_for_attempt
from little_crew.runtime.series_continuity import reference_key, scene_binding
from little_crew.runtime.workflow_text_artifacts import script_for_edit, restore


def chapter(count=100):
    return "\n\n".join(f"第{i}次停下。她在第{i}块石头上做了标记。灯下，她拾起缝隙里的字条，翻到背面。"
                       for i in range(1, count+1))


def compact(text):
    return "".join(text.split())


def test_full_length_preserved_and_batched():
    source = chapter()
    draft = script_for_edit(source, "E01")
    rows = draft["scenes"]
    assert 4 < len(rows) < 20
    assert compact(source) == compact("".join(r["text"] for r in rows))
    assert draft["estimatedSeconds"] > 60
    assert all(not scene_binding(s["heading"], s["text"]) for s in rows)
    assert all(not reference_key("scene.image", s["heading"])["identity"] for s in rows)
    assert len(plan_episode_outline(source, "E01", None)["scenes"]) == len(rows)
    artist = StoryboardArtistLlm(client=NS(), max_shots=200)
    batches = artist._scene_batches(restore("script.final", draft))
    assert len(batches) > 1
    assert [s["id"] for batch in batches for s in batch.scenes] == [s["id"] for s in rows]
    assert all("全片目标约 60 秒" not in artist._build_prompt(batch) for batch in batches)


def test_direct_upload_clears_old_short_film_defaults(tmp_path, monkeypatch):
    for key in ("CONFIG_DIR", "RUNS_DIR", "OUT_ROOT"):
        monkeypatch.setenv("LITTLE_CREW_" + key, str(tmp_path / key))
    monkeypatch.setenv("LC_SECRETS_FILE", str(tmp_path/"secrets.env"))
    api = ApiServer()
    old = dict(episodeId="E01", script="旧的创意", scriptMode="revise", shotMode="storyboard",
               productionSeconds=60, productionShotTarget=8, productionSceneTarget=3,
               products=["script.final", "scene.library", "shot.list"])
    plan = build_engine_plan(old)
    code, result = api.route("POST", "/v1/engine-text-artifact", dict(
        plan=old, confirmedHash=plan["hash"], nodeId="script.final:E01", directText=chapter()))
    assert code == 200, result.get("error")
    new = result["replan"]["request"]
    assert not set(new).intersection(("productionSeconds", "productionShotTarget", "productionSceneTarget"))
    assert len(new["productionScenes"]) > 4 and old["productionSeconds"] == 60
    assert not any(n["artifact"] == "scene.image" for n in result["replan"]["plan"]["nodes"])
    expanded = build_engine_plan(dict(new, products=new["products"] + ["scene.image"]))
    assert sum(n["artifact"] == "scene.image" for n in expanded["nodes"]) == expanded["sceneCount"]
    assert not api.runs.all()


def test_explicit_scene_structure_and_short_source_unchanged():
    text = "[场1] 夜\n" + chapter() + "\n[场2] 早晨\n灯灭了。"
    assert len(script_for_edit(text, "E01")["scenes"]) == 2
    assert len(script_for_edit("没有标记的短开场。", "E01")["scenes"]) == 1
    assert len(build_engine_plan(dict(script=chapter(), shotCount=8))["nodes"]) > 0


def test_director_preserves_pasted_chapter_instead_of_short_brief(tmp_path, monkeypatch):
    from little_crew.runtime import director_dialogue
    from time import monotonic, sleep
    for key in ("CONFIG_DIR", "RUNS_DIR", "OUT_ROOT"):
        monkeypatch.setenv("LITTLE_CREW_" + key, str(tmp_path / key))
    monkeypatch.setenv("LC_SECRETS_FILE", str(tmp_path / "secrets.env"))
    api = ApiServer()
    canvas = {"request": {"episodeId": "E01", "manual": True}, "boardId": "board1", "edits": {}}
    code, session = api.route("POST", "/v1/director/session", dict(
        mode="propose", projectId="sample", episodeId="E01", context=canvas))
    assert code in (200, 201)
    def stream(client, messages, *, before_request, **kwargs):
        before_request()
        yield {"tool_calls": [{"id": "episode", "function": {"name": "edit_canvas", "arguments": json.dumps({
            "episode": {"format": "短剧", "theme": "她找到字条", "seconds": 60, "destination": "current"},
            "continueGoal": True})}}]}
    monkeypatch.setattr(director_dialogue, "select_client", lambda *_: NS(model_id="test", spec=NS(display_name="Test")))
    monkeypatch.setattr(director_dialogue, "provider_hash", lambda _: "fixture")
    monkeypatch.setattr(director_dialogue, "_stream", stream)
    path = "/v1/director/" + session["id"]
    code, result = api.route("POST", path + "/message", dict(
        message=chapter() + "\n帮我构建画布", expectedPlanVersion=session["planVersion"],
        idempotencyKey="chapter", workflowVersion=2, preferModel=True, modelId="test", automation="suggest"))
    assert code == 200 and result["kind"] == "model-running"
    deadline = monotonic() + 6
    while (state := api.director_sessions.state(session["id"]))["running"]:
        assert monotonic() < deadline
        sleep(.01)
    assert len(state["pending"]) == 1, state["recent"][-1]
    card = state["pending"][0]
    code, applied = api.route("POST", path + "/confirm", dict(
        actionId=card["id"], decision="approve", expectedPlanVersion=card["expectedPlanVersion"], idempotencyKey="ok"))
    assert code == 200 and not api.runs.all()
    assert applied["request"]["script"] == chapter()
    assert "productionSeconds" not in applied["request"] and applied["request"]["scriptMode"] == "direct"
    assert build_engine_plan(applied["request"])["sceneCount"] > 4


def test_quoted_speaker_and_effects():
    t = "碎煤“啪”地响了。\n“回家吧。”林夏低下头，“你冷吗？”\n“我不冷。”"
    assert attributed_speech(t, ["林夏", "方舟"]) == [
        {"character": "林夏", "line": "回家吧。"}, {"character": "林夏", "line": "你冷吗？"}]
    lines = prose_blocks(chapter(20) + "\n“" + "别走。" * 200 + "”\n" + chapter(20))
    assert all(line.count("“") == line.count("”") for line in lines)


def test_writer_can_see_middle_and_rejects_unsubstantiated_synopsis():
    source = chapter(90) + "\n这段证据在旧版被省掉的中间位置。\n" + chapter(90)
    client = NS(chat_json=Mock(return_value={"scenes": [{"text": "最后她离开了。"}]}), call_log=[])
    writer = ScreenwriterLlm(client=client)
    answer = writer(envelope=NS(payload={"source.novel": source}), runtime=None)
    assert not answer.ok and answer.error_code == "F-SCRIPT-COVERAGE"
    assert "旧版被省掉的中间位置" in client.chat_json.call_args.args[0]
    assert client.chat_json.call_count == 1
    assert not ScreenwriterLlm(client=client, seconds=60)._passages(source)


def test_scene_library_cannot_silently_omit_sections():
    draft = script_for_edit(chapter(), "E01")
    cards = [{"sceneId": r["id"], "space": "石板街。" * 60 + "尽头有一间钟楼。", "era": "当代"} for r in draft["scenes"]]
    client = NS(chat=Mock(side_effect=[NS(text=json.dumps({"scenes": items}))
        for items in (cards[:1], cards[::-1])]))
    designer = SceneDesignerLlm(client=client)
    arguments = NS(payload={"script.draft": draft})
    bad = designer(envelope=arguments)
    assert not bad.ok and bad.error_code == "F-SCENE-COVERAGE"
    good = designer(envelope=arguments)
    assert good.ok and [r["sceneId"] for r in good.output["scene.library"]["scenes"]] == [r["sceneId"] for r in cards]
    assert all(row["space"].endswith("尽头有一间钟楼。") for row in good.output["scene.library"]["scenes"])


@pytest.mark.parametrize("extra,key,prior,force,explicit,recast", [
    ({}, {}, {}, True, False, True),
    ({}, {}, {}, False, False, False),
    ({}, {}, {"episode": "E00"}, True, False, False),
    ({}, {}, {"approved": True}, True, False, False),
    ({}, {}, {"pinned": True}, True, False, False),
    ({"reuseSeriesDesign": True}, {}, {}, True, False, False),
    ({}, {"change": "雨衣"}, {}, True, False, False),
    ({}, {}, {}, True, True, False),
    ({"output": "scene.image"}, {"locationId": "loc"}, {}, True, False, False),
])
def test_casting_keeps_explicit_and_series_bindings(extra, key, prior, force, explicit, recast):
    node = {"output": "character.anchor_set", "episodeId": "E01", **extra}
    original = {"episode": "E01", "exact": True, **prior}
    result = _reference_for_attempt(node, key, original, force=force, explicit_images=explicit)
    assert (result is None) == recast and original["exact"] is True
