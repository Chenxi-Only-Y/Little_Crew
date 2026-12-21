"""Offline professional choices, delivery checks and isolation across branches."""
from copy import deepcopy
from types import SimpleNamespace as NS

import pytest

from little_crew.agent.production_fit import writing_brief
from little_crew.agent.roles.cover_designer import select_cover
from little_crew.agent.roles.post_production import build_plan
from little_crew.agent.scene_design import group_beats, plan_scenes
from little_crew.runtime import crew_handoff, crew_selfcheck, node_workflow
from little_crew.runtime.workflow_engines.text import _director, _line_producer


def test_writer_reserves_words_for_actual_dialogue_and_short_ending():
    scenes = [dict(text="行" * 50, dialogue=[dict(line="你好")]), dict(text="停住")]
    brief = writing_brief(5, 2, 2, scenes)
    assert "16、2 字" in brief
    assert "依次" not in writing_brief(5, 2, 1, scenes)
    assert "依次" not in writing_brief(20, 2, 2, scenes)


def test_local_plan_prioritizes_authored_staging_and_passes_it_to_artist():
    scenes = [dict(id="aa", text="两人交手。", characters=["甲", "乙"]),
              dict(id="bb", text="两人交手。", staging="performance", characters=["甲", "乙"]),
              dict(id="cc", text="等待。", sceneMode="romance", characters=["甲", "乙"]),
              dict(id="dd", text="车灯。")]
    original = deepcopy(scenes)
    plan = _director(NS(node={"productionShotTarget": 20}, params={}, payload={"script.final": NS(scenes=scenes)}))
    assert plan["totalShotBudget"] == 20
    by_scene = {s["sceneId"]: s for s in plan["scenes"]}
    designs = plan_scenes(scenes, by_scene, {})
    assert [s["strategy"] for s in designs.values()] == ["action", "performance", "performance", "space"]
    assert original == scenes


def test_schedule_attaches_risk_to_real_shots_only():
    rows = [dict(shotId="one", durationSec=2, direction={"beats": [{"line": "等" * 21}]}),
            dict(shotId="two", durationSec=4, description="他坐在长椅上搂住她"),
            dict(shotId="three", durationSec=5, description="风吹过树")]
    shots = [NS(as_dict=lambda row=row: row) for row in rows]
    result = _line_producer(NS(params={}, payload={"shot.list": NS(shots=shots)}))
    assert [r["shotId"] for r in result["riskShots"]] == ["one", "two"]
    assert "对白" in result["riskShots"][0]["why"]
    trace = crew_handoff.describe(dict(id="schedule", role="producer", output="production.schedule"),
                                  dict(status="ready", value=result), [], {}, {"schedule": "v"}, {}, "r")
    note = trace["productionFit"]["recommendation"]
    assert "one" in note["basis"] and "对白" in note["action"]


def test_mix_reserves_room_for_speech_without_overriding_native_sound():
    shots = [dict(durationSec=6, direction=dict(music="钢琴", beats=[dict(line="走" * 16)]))]
    assert build_plan({"shots": shots})["bgm"]["gainDb"] == -25
    assert build_plan({"shots": shots, "nativeAudio": True})["bgm"]["gainDb"] == -22
    assert build_plan({"shots": [dict(durationSec=6)]})["bgm"]["gainDb"] == -22
    silent = build_plan({"script.final": {"scenes": [{"text": "风停。"}]}})
    assert silent["subtitle"]["estimatedCount"] == 0


def test_local_cover_compares_decodable_candidates_and_keeps_ties_stable(tmp_path):
    image = pytest.importorskip("PIL.Image")
    a, b = tmp_path / "a.png", tmp_path / "b.png"
    image.new("L", (512, 512), 0).save(a, compress_level=0)
    image.linear_gradient("L").save(b, compress_level=0)
    report = select_cover({"A": str(a), "B": str(b), "C": str(b)}, tmp_path / "out", local_only=True)
    assert report["shotId"] == "B" and "3 张" in report["reason"]


def test_groups_never_cut_a_quoted_line_or_lose_the_last_beat():
    text = "天黑了。她问：“你来了？吃过了吗？”雨停。车走了。"
    chunks = group_beats(text, 2)
    assert len(chunks) == 2 and "".join(chunks) == text
    assert any("你来了？吃过了吗？" in s for s in chunks)


def test_cover_skips_rejected_frames_and_never_regenerates_when_none_remain(tmp_path):
    from little_crew.runtime.workflow_engines.image import _cover_candidates, _cover
    payload = {"shot.image": ["a", "b", "c"],
               "workflow.coverReviews": [{"verdict": "reject"}, {"priority": {"assessment": {"action": "repair"}}},
                                         {"verdict": "revise", "priority": {"assessment": {"action": "keep"}}}]}
    assert _cover_candidates(payload) == {"候选 3": "c"}
    payload["shot.image"].pop()
    run = NS(payload=payload, node={"sourceText": "海报"}, directory=lambda: tmp_path,
             reference_images=lambda: [], image=lambda *_: pytest.fail("must not spend"))
    with pytest.raises(ValueError, match="未重新生图"):
        _cover(run)


def test_oversize_local_scene_stops_before_silently_losing_ending():
    request = graph()
    request["nodes"][0]["text"] = "[场1] 天台\n" + "风" * 300 + "。灯灭。"
    nodes = node_workflow.execute_node_workflow(request)["nodes"]
    assert "280 字" in nodes["shots"]["error"]
    assert nodes["schedule"]["status"] == "blocked"


@pytest.mark.parametrize("product,value,extra", [
    ("shot.list", {"shots": [dict(shotId="a", durationSec=float("nan"))]}, {}),
    ("shot.voice", {"lineRanges": [dict(start=0, end=2), dict(start=1, end=3)]}, {}),
    ("shot.video", dict(shotId="a", shotIds=["b", "a"], seconds=5, plannedCutSec=2),
     dict(shotIdentity={"id": "a"}, pairedShot={"id": "b"})),
    ("shot.image", dict(shotId="b"), dict(shotIdentity={"id": "a"})),
    ("episode.plan", dict(scenes=[dict(sceneId="s", shotBudget=2)], totalShotBudget=1), {}),
])
def test_invalid_contract_cannot_be_published(product, value, extra):
    node = dict(role="crew", output=product, **extra)
    assert crew_selfcheck.inspect(node, value, {})["status"] == "blocked"
    for skip in ("adoptReference", "textRevision", "mediaRevision", "freeCreation"):
        assert crew_selfcheck.inspect({**node, skip: True}, value, {}) is None


def test_speech_overrun_preserves_output_and_selfcheck_never_approves_a_review():
    data = {"scenes": [{"text": "风" * 80}]}
    node = dict(role="screenwriter", output="script.final", productionSeconds=5)
    assert crew_selfcheck.inspect(node, data, {})["status"] == "attention"
    assert data["scenes"][0]["text"] == "风" * 80
    review = {"verdict": "pass", "visualSampleCount": 0}
    node = dict(id="review", role="review_board", output="review.verdict")
    check = crew_selfcheck.inspect(node, review, {})
    trace = crew_handoff.describe(node, dict(status="ready", value=review, selfCheck=check),
                                  [], {}, {"review": "v"}, {}, "r")
    assert trace["selfCheck"]["status"] == "attention" and trace["decision"] == "verify_review"


def graph():
    return {"nodes": [
        {"id": "story", "output": "script.final", "text": "[场1] 站台\n天黑。门开。风起。下雨。灯灭。"},
        {"id": "shots", "role": "storyboard_artist", "output": "shot.list"},
        {"id": "schedule", "role": "producer", "output": "production.schedule"},
        {"id": "space", "role": "scene_designer", "output": "scene.library"}],
        "edges": [{"from": "story", "to": "shots"}, {"from": "shots", "to": "schedule"},
                  {"from": "story", "to": "space"}]}


@pytest.mark.parametrize("workers", [1, 3])
def test_block_only_invalid_branch_without_retry(monkeypatch, workers):
    calls = []
    def broken(run):
        calls.append(run.output)
        return {"shots": [{"shotId": "x", "durationSec": 2}] * 2}
    monkeypatch.setitem(node_workflow.ROLE_RUNNERS, "storyboard_artist", broken)
    result = node_workflow.execute_node_workflow(graph(), max_workers=workers)["nodes"]
    assert result["shots"]["status"] == "failed" and result["shots"]["retryable"] is False
    assert result["shots"]["selfCheck"]["status"] == "blocked"
    assert result["schedule"]["status"] == "blocked" and result["space"]["status"] == "ready"
    assert calls == ["shot.list"]


def test_cached_checks_recomputed_without_dispatch(tmp_path, monkeypatch):
    opts = dict(media_root=tmp_path / "media", cache_dir=tmp_path / "cache")
    initial = node_workflow.execute_node_workflow(graph(), **opts)["nodes"]
    assert "灯灭" in initial["shots"]["value"]["shots"][-1]["description"]
    assert initial["shots"]["selfCheck"]["status"] == "checked"
    monkeypatch.setattr(node_workflow, "_role", lambda *_: pytest.fail("cache must not dispatch"))
    again = node_workflow.execute_node_workflow(graph(), **opts)["nodes"]
    assert again["shots"]["cacheHit"] and again["shots"]["selfCheck"] == initial["shots"]["selfCheck"]
    assert again["shots"]["executionPlans"] == initial["shots"]["executionPlans"]
    assert [p["shotId"] for p in again["shots"]["executionPlans"]] == [
        s["shotId"] for s in again["shots"]["value"]["shots"]]
    assert "executionPlans" not in again["shots"]["value"]
    assert again["schedule"]["selfCheck"]["status"] == "checked"
