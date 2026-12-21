"""Professional decisions use current handoffs, without providers or extra dispatch."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from little_crew.agent.production_fit import scene_pacing, writing_brief
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm
from little_crew.agent.roster import DEFAULT_ROSTER
from little_crew.runtime import crew_fit, crew_handoff
from little_crew.runtime.workflow_engines.text import _director, _gaffer

SCENES = [dict(id="S1", heading="外景·码头·白天", text="林等船。", characters=["林"]),
          dict(id="S2", heading="外景·码头·雨夜", text="林换上灰外套。", characters=["林"],
               dialogue=[dict(character="林", line="等" * 64)])]


def test_pacing_conserves_both_targets_across_batches_without_rewriting_locked_counts():
    allocation = scene_pacing(SCENES, 38, 7)
    assert sum(r["sceneSeconds"] for r in allocation.values()) == 38
    assert sum(r["shotBudget"] for r in allocation.values()) == 7
    assert allocation["S2"]["sceneSeconds"] > allocation["S1"]["sceneSeconds"]
    assert allocation["S2"]["shotBudget"] > allocation["S1"]["shotBudget"]
    run = NS(node=dict(productionSeconds=38, productionShotTarget=7), params={},
             payload={"script.final": NS(scenes=SCENES)})
    plan = _director(run)
    assert plan["totalShotBudget"] == 7 and sum(s["sceneSeconds"] for s in plan["scenes"]) == 38
    artist = StoryboardArtistLlm(client=NS(), seconds=38, shot_target=7)
    prompt = artist._build_prompt(NS(scenes=SCENES[:1]), pacing=allocation)
    assert f"S1 建议分配 {allocation['S1']['sceneSeconds']} 秒" in prompt and "S2 建议" not in prompt
    fixed = {"S1": 1, "S2": 3}
    locked = scene_pacing(SCENES, 38, 7, fixed)
    assert [row["shotBudget"] for row in locked.values()] == [1, 3]
    prompt = StoryboardArtistLlm(client=NS(), seconds=38, shot_target=7, fixed_counts=fixed)._build_prompt(NS(scenes=SCENES))
    assert "固定画布共 4 镜" in prompt and "S1 必须恰好 1 镜" in prompt
    assert not any("sceneSeconds" in row for row in scene_pacing(SCENES, 10, 7).values())
    assert not scene_pacing(SCENES * 2, 38, 7)


def test_writer_chooses_action_over_dialogue_and_flags_irreducible_speech():
    previous = [dict(text="等" * 20, dialogue=[dict(line="等" * 20)]), dict(text="走" * 18)]
    assert "精简第 2 场" in writing_brief(8, 4, 2, previous)
    assert "对白已有 20 字" in writing_brief(4, 4, 2, previous)


def test_departments_share_location_and_only_see_relevant_facts():
    payload = {"script.final": NS(scenes=SCENES)}
    for product, marker in (("art.bible", "材质"), ("lighting.plan", "光源"), ("scene.library", "门窗"),
                            ("character.sheet", "第2场有人物状态变化")):
        text = crew_fit.planning_context({"output": product}, payload)
        assert marker in text and "码头" not in text and "灰外套" not in text
        assert not crew_fit.planning_context({"output": product, "freeCreation": True}, payload)
    payload["scene.library"] = {"scenes": [dict(sceneId="S2", space="白色码头"), dict(sceneId="S1", space="月台")]}
    result = _gaffer(NS(params={}, payload=payload))["scenes"]
    assert result[0]["timeOfDay"] == "夜晚" and result[0]["contrast"] == "低"
    assert result[1]["timeOfDay"] == "白天"


CASES = {
    "episode.plan": ({"scenes": [dict(sceneId="S1", sceneSeconds=10), dict(sceneId="S2", sceneSeconds=20)],
                      "totalShotBudget": 4}, "coordinate"),
    "script.final": ({"scenes": SCENES}, "coordinate"),
    "script.planning": ({"issues": [dict(severity="BLOCKER")]}, "verify"),
    "art.bible": ({"scenes": [dict(sceneId="S1")]}, "verify"),
    "scene.library": ({"scenes": [dict(sceneId="S1"), dict(sceneId="S1")]}, "verify"),
    "character.sheet": ({"sheets": [dict(name="夏")]}, "verify"),
    "prop.image": ({"seriesContinuity": {"mode": "reused"}}, "preserve"),
    "shot.list": ({"shots": [dict(sceneId="S1", durationSec=4), dict(sceneId="S2", durationSec=6)]}, "coordinate"),
    "previs.layouts": ([{"layout": {"subjects": [{}, {}]}}], "verify"),
    "shot.image": ({"shot": {"description": "甲出拳，乙格挡"}}, "verify"),
    "lighting.plan": ({"scenes": [dict(sceneId="S2")]}, "verify"),
    "shot.video": (dict(shotIds=["a", "b"], plannedCutSec=2), "verify"),
    "post.plan": ({"audioStrategy": "native"}, "preserve"),
    "cover.image": ({"candidateCount": 1}, "verify"),
    "continuity.report": ({"pairs": [{"status": "revise"}]}, "verify"),
    "compliance.report": ({"contentFirstPass": {"performed": False}}, "verify"),
    "review.verdict": ({"verdict": "pass", "visualSampleCount": 0}, "verify"),
    "shot.voice": ({"lineRanges": [{"end": 14}, {"end": 7}]}, "adjust"),
    "shot.music": ({"seconds": 17}, "adjust"),
    "review.precompose": ({"verdict": "reject"}, "verify"),
    "episode.master": ({"seconds": 18}, "adjust"),
}
OWNERS = {product: role.agent_id for role in DEFAULT_ROSTER for product in role.produces}


def test_registered_positions_have_a_decision_scenario():
    assert {OWNERS[key] for key in CASES} == {role.agent_id for role in DEFAULT_ROSTER}


@pytest.mark.parametrize("product", CASES)
def test_every_registered_position_reports_a_scoped_selfcheck(product):
    from little_crew.runtime.crew_selfcheck import inspect
    value = deepcopy(CASES[product][0])
    result = inspect({"role": OWNERS[product], "output": product}, value, {"shot.list": {"shots": [{"shotId": "A"}]}})
    assert result["status"] in {"checked", "attention", "blocked"} and result["detail"]
    assert value == CASES[product][0] and set(result) == {"status", "detail"}


def describe(product, value, *, inputs=True, **settings):
    node = dict(id="child", role=OWNERS[product], output=product, **settings)
    record = dict(status="ready", value=value)
    upstream = {"parent": dict(status="ready", value={"scenes": SCENES})}
    sources = [dict(id="parent", output="script.final")] if inputs and product != "script.final" else []
    return crew_handoff.describe(node, record, sources, upstream, {"child": "v"}, {}, "run",
                                 goal={"productionSeconds": 10})


@pytest.mark.parametrize("product", CASES)
def test_role_has_one_non_executable_choice(product):
    value, kind = CASES[product]
    original = deepcopy(value)
    trace = describe(product, value)
    note = trace["productionFit"]["recommendation"]
    assert note["kind"] == kind and note["basis"] and note["action"]
    assert set(note) == {"kind", "basis", "action"} and original == value
    if product in ("review.verdict", "compliance.report"):
        assert trace["decision"] == "verify_review"
    if product == "review.precompose":
        assert trace["decision"] == "needs_revision"
    if product == "shot.list":
        assert "第 2 场" in note["basis"]


def test_no_cross_canvas_claims_or_override_of_a_pin():
    for opts in (dict(inputs=False), dict(textRevision="pin"), dict(freeCreation=True, engine="text")):
        trace = describe("art.bible", CASES["art.bible"][0], **opts)
        assert "recommendation" not in trace.get("productionFit", {})


@pytest.mark.parametrize("product", ["shot.music", "shot.voice"])
def test_audio_import_never_dispatches_its_script_or_storyboard(product):
    from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
    request = {"script": "[场1] 码头·白天\n@林 等船。", "products": ["script.final", "shot.list", product]}
    plan = build_engine_plan(request)
    target = next(n["id"] for n in plan["nodes"] if n["artifact"] == product)
    assert any(e["to"] == target for e in plan["edges"])
    asset = "a"*32 + ".wav"
    _, workflow = engine_workflow(dict(plan=request, confirmedHash=plan["hash"], target=target,
                                       edits={target: {"referenceAudio": asset}}), validate_dispatch=False)
    assert not any(e["to"] == target for e in workflow["edges"])
    assert describe(product, {"seconds": 5}, referenceAudio=asset)["mode"] == "upload"
    assert describe("episode.master", {"seconds": 5}, referenceAudio=asset)["mode"] == "execute"


@pytest.mark.requires_ffmpeg
def test_composer_reports_published_duration_not_source(tmp_path):
    import shutil
    import wave
    from little_crew.runtime.workflow_engines.audio import _composer

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    source = tmp_path / "score.wav"
    with wave.open(str(source), "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", ""))
        audio.writeframes(bytes(2 * 8000 * 3))
    run = NS(payload={"shot.list": NS(shots=[])}, directory=lambda **kwargs: tmp_path,
             node={}, params={"seconds": 1.25}, ffmpeg=ffmpeg,
             run=lambda *args, **kwargs: dict(ok=True, path=str(source), source="local", seconds=3))
    clip = _composer(run)
    assert clip["seconds"] == pytest.approx(1.25)
    assert (tmp_path / clip["audio"].split("/")[-1]).is_file()
