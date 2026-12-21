"""No provider calls. Exercise the production decisions at real handoff boundaries."""
import json
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

from little_crew.agent.production_fit import assess_shot, script_size, writing_brief
from little_crew.agent.roles.script_llm import ScreenwriterLlm
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.roster import DEFAULT_ROSTER
from little_crew.runtime import crew_fit, crew_handoff, crew_signals
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow import execute_node_workflow
from little_crew.runtime.workflow_engines.text import _screenwriter


def test_edited_prompts_keep_structured_targets():
    req = dict(script="站台等车。", shotMode="storyboard", productionSeconds=38, productionShotTarget=6,
               products=["script.draft", "shot.list"], preserveScript=False)
    plan = build_engine_plan(req)
    edits = {n["id"]: {"model": "deepseek-flash", "prompt": "保留结尾。"} for n in plan["nodes"]}
    _, workflow = engine_workflow(dict(plan=req, confirmedHash=plan["hash"], target="shot.list:E01",
                                       confirmModelUse=True, edits=edits), validate_dispatch=False)
    assert {n["output"] for n in workflow["nodes"]} == {"script.draft", "script.final", "shot.list"}
    assert all((n["productionSeconds"], n["productionShotTarget"]) == (38, 6) for n in workflow["nodes"])


def test_real_canvas_request_with_offline_provider(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setenv("DEEPSEEK_API_KEY", "fixture")

    def reply(request, **kwargs):
        calls.append(json.loads(request.data)["messages"][-1]["content"])
        result = {"scenes": [dict(id="S1", text="林抬头。", heading="街口", characters=["林"])]}
        return BytesIO(json.dumps({"choices": [{"message": {"content": json.dumps(result)},
                                                "finish_reason": "stop"}]}).encode())

    monkeypatch.setattr("little_crew.agent.llm._net.urlopen", reply)
    request = dict(script="林在街口抬头。", productionSeconds=38, productionShotTarget=6, products=["script.draft"])
    plan = build_engine_plan(request)
    target = "script.draft:E01"
    edits = {target: {"model": "deepseek-flash", "prompt": "正文最多80字。"}}
    _, workflow = engine_workflow(dict(plan=request, confirmedHash=plan["hash"], target=target,
                                       confirmModelUse=True, edits=edits))
    record = execute_node_workflow(workflow, media_root=tmp_path)["nodes"][target]
    assert record["status"] == "ready", record
    assert len(calls) == 1 and all(marker in calls[0] for marker in ("38 秒", "6 镜", "最多 80 字", "街口"))


def test_extra_scenes_are_not_silently_truncated():
    client = NS(chat_json=Mock(return_value={"scenes": [{"text": "起"}, {"text": "落"}]}), call_log=[])
    writer = ScreenwriterLlm(client=client, max_scenes=1)
    result = writer(envelope=NS(payload={"source.novel": "起落"}), runtime=None)
    assert not result.ok and result.error_code == "F-SCENE-COUNT"
    client.chat_json.assert_called_once()


def test_script_counts_dialogue_once_and_keeps_scene_boundaries():
    size = script_size([dict(text="他转身。“别走。”", dialogue=[dict(character="林", line="别走。")]),
                        dict(text="等" * 40)])
    assert (size["words"], size["spoken"], size["estimatedSec"]) == (45, 2, 12)
    hint = writing_brief(10, 4, None, [dict(text="等"), dict(text="走" * 41)])
    assert "约 40 字" in hint and "精简第 2 场" in hint
    assert "不超过 3 场" in writing_brief(None, 6, None)
    assert "不超过" not in writing_brief(10, 4, 2)


@pytest.mark.parametrize("limit", [None, 10, 80])
def test_long_script_advisory_unless_user_sets_hard_limit(limit):
    scene = dict(id="S1", heading="街口", characters=["林"], text="林向前走" * 20)
    client = NS(chat_json=Mock(return_value={"scenes": [scene]}), call_log=[])
    writer = ScreenwriterLlm(client=client, seconds=10, shot_target=2, word_limit=limit)
    result = writer(envelope=NS(payload={"source.novel": "开场" + "雨" * 7000 + "终场"}), runtime=None)
    client.chat_json.assert_called_once()
    prompt = client.chat_json.call_args.args[0]
    assert "开场" in prompt and "终场" in prompt and "10 秒" in prompt
    if limit == 10:
        assert not result.ok and result.error_code == "F-SCRIPT-LENGTH"
        assert "最多 10 字" in prompt
    else:
        assert result.ok, result.error_message
        draft = result.output["script.draft"]
        assert draft.scenes[0]["text"] == scene["text"] and draft.estimated_seconds == 20


@pytest.mark.parametrize(("prompt", "limit"), [
    ("保留结尾，正文不超过 30 字。", 30), ("50字以内", 50), ("每句台词最多 10 字", None),
    ("摘要不超过20字", None), ("", None)])
def test_word_limits_only_apply_to_whole_script_instructions(prompt, limit):
    run = NS(node={"productionSeconds": 20}, output="script.draft", run=Mock(), payload={},
             params={"text": "最多10字。\n这句话是故事。", "model": "fixture", "prompt": prompt})
    _screenwriter(run)
    options = run.run.call_args.kwargs["llm_options"]
    assert options.get("word_limit") == limit and options["seconds"] == 20


def test_storyboard_context_separates_pressure_from_staging():
    scene = dict(id="S1", characters=["许", "林"], text="长椅上，许靠在林肩上。",
                 dialogue=[dict(character="林", line="车到了，咱们回去吧。")])
    artist = StoryboardArtistLlm(client=NS(), seconds=38, shot_target=6)
    prompt = artist._build_prompt(NS(scenes=[scene]))
    assert "遮挡风险" in prompt and "38 秒、6 镜" in prompt and "车到了" in prompt
    info = crew_fit.planning_context(dict(output="episode.plan", productionSeconds=38),
                                     {"script.final": NS(scenes=[scene])})
    assert "对白约需" in info and "车到了" not in info
    assert crew_fit.planning_context(dict(output="shot.image", productionSeconds=38), {}) == ""


@pytest.mark.parametrize(("opts", "kind"), [
    ({}, "stage"), (dict(modes=["video.i2v"]), "frame"), (dict(modes=["video.r2v"]), "motion"),
    (dict(anchored=True), "preserve"), (dict(locked=True), "preserve"), (dict(referenced=True), "reference")])
def test_feasibility_never_changes_shot(opts, kind):
    shot = dict(durationSec=3, direction={"beats": [{"action": "甲出拳，乙格挡。"}]})
    original = deepcopy(shot)
    assert assess_shot(shot, **opts)["kind"] == kind and shot == original
    assert assess_shot({"direction": {"actionIntent": "stop"}})["kind"] == "direct"


def test_all_roles_and_pacing_feedback_without_a_verdict_change():
    assert set(crew_fit.RESPONSIBILITY) == {a.agent_id for a in DEFAULT_ROSTER}
    node = dict(id="s", output="script.final", role="screenwriter", artifact="script.final")
    data = dict(scenes=[dict(text="片头"), dict(text="离开" * 80)])
    record = dict(status="ready", value=data)
    trace = crew_handoff.describe(node, record, [], {}, {"s": "v"}, {}, "run", goal={"productionSeconds": 15})
    assert trace["decision"] == "produced" and trace["productionFit"]["pacing"]
    assert "第 2 场" in trace["productionFit"]["advice"][0]
    review = dict(id="p", artifact="script.planning")
    records = {"p": dict(status="ready"), "s": dict(record, handoff=trace)}
    assert crew_signals.detect(node, [review], records)[1] == "pacing"
    assert "productionFit" not in crew_handoff.describe(dict(node, freeCreation=True, engine="text"),
                                                        record, [], {}, {"s": "v"}, {}, "run")


def test_joint_video_compares_both_durations_without_masking_review():
    board = dict(id="b", artifact="shot.list")
    video = dict(id="v", artifact="shot.video")
    value = dict(shotId="A", shotIds=["A", "B"], seconds=6)
    records = {"b": dict(status="ready", value={"shots": [dict(shotId="A", durationSec=2),
                                                          dict(shotId="B", durationSec=4)]}),
               "v": dict(status="ready", value=value)}
    assert crew_signals.detect(video, [board], records) is None
    value["seconds"] = 8
    _, trigger, text = crew_signals.detect(video, [board], records)
    assert trigger == "duration" and "A、B" in text and "6 秒" in text
    value.update(shotIds=["A", "A"], visualReview={"verdict": "revise"})
    assert crew_signals.detect(video, [board], records)[1] == "visualReview"
