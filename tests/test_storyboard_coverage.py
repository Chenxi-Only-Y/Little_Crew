"""Offline scene planning through actual producer, storyboard, cache and edit boundaries."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from little_crew.agent.messages import ScriptDraft
from little_crew.agent.roles.producer_plan import normalize_plan
from little_crew.agent.roles.script_rules import StoryboardArtistRules
from little_crew.agent.roles.storyboard_artist import StoryboardArtistLlm, storyboard_per_scene
from little_crew.agent.scene_design import plan_scenes, view_notes
from little_crew.runtime.engine_node_cache import shot_signature
from little_crew.runtime import replay_agent, storyboard_stage
from little_crew.runtime.workflow_text_artifacts import apply_text_edit, editable_fields, restore


def scene(sid="S01", **fields):
    return {"id": sid, "characters": ["林夏", "周远"], "text": "林夏起身。周远抬眼。", **fields}


def draft(*scenes):
    return ScriptDraft(frm="screenwriter", to="*", episode_id="E01", scenes=scenes)


def shot(desc="周远抬眼", **fields):
    return dict({"sceneId": "S01", "shotSize": "medium", "cameraAngle": "eye_level",
                 "cameraMovement": "static", "characters": ["周远"], "action": "stand",
                 "durationSec": 5, "description": desc}, **fields)


def test_producer_to_board_offscreen_view_and_cache_round_trip():
    arc = "并肩坐着 → 林夏站起 → 周远抬眼"
    plan = normalize_plan({"scenes": [dict(sceneId="S01", shotBudget=2, focus="等待回应", sceneArc=arc)]})
    requests = []
    rows = [shot("林夏站起", characters=["林夏"], direction={"blockingChange": "从坐到站",
                  "keep": "周远仍坐在左侧", "cutReason": "视线投向周远"}),
            shot(cameraAngle="pov", direction={"observer": "林夏", "reveal": "周远抬眼", "pitch": "high_angle",
                 "compositionIntent": "hold", "eyeline": {"character": "周远", "target": "林夏", "visibility": "out"}})]
    before = deepcopy(rows)

    def reply(prompt, **options):
        requests.append(prompt)
        assert "observer" in options["system"]
        return {"shots": rows}

    artist = StoryboardArtistLlm(client=SimpleNamespace(chat_json=reply, call_log=[]), strict_schema=True,
                                 plan=plan, fixed_counts={"S01": 2})
    result = artist(runtime=None, envelope=SimpleNamespace(payload={"script.final": draft(scene())}))
    assert result.ok and len(requests) == 1 and rows == before
    assert requests[0].count(arc) == 1 and "两镜只选一次切点" in requests[0]
    data = result.output["shot.list"].as_dict()
    assert data["sceneDesign"]["S01"]["sceneArc"] == arc
    assert data["totalSeconds"] == 10 and data["shotCount"] == 2
    first, second = data["shots"]
    assert first["direction"]["sceneView"]["keep"] == "周远仍坐在左侧"
    assert second["characters"] == ["周远"]
    assert second["direction"]["sceneView"] == {"observer": "林夏", "reveal": "周远抬眼", "compositionIntent": "hold"}
    assert second["direction"]["pitch"] == "high_angle"
    saved = restore("shot.list", data).as_dict()
    assert saved["sceneDesign"] == data["sceneDesign"]
    assert saved["shots"][1]["direction"] == second["direction"]
    edit = next(item for item in editable_fields("shot.list", data) if item["label"].endswith("新信息"))
    changed = apply_text_edit("shot.list", data, {edit["id"]: "周远终于抬眼"})
    assert changed["shots"][1]["direction"]["sceneView"]["reveal"] == "周远终于抬眼"
    assert shot_signature(changed["shots"][1]) == shot_signature(second)
    assert second["direction"]["sceneView"]["reveal"] == "周远抬眼"


def test_fixed_single_takes_priority_and_other_scene_is_not_disclosed():
    plan = normalize_plan({"scenes": [dict(sceneId="S01", shotBudget=4, sceneSeconds=16),
                                     dict(sceneId="S02", shotBudget=3, sceneArc="另一场的转折")]})
    artist = StoryboardArtistLlm(client=SimpleNamespace(), plan=plan, fixed_counts={"S01": 1, "S02": 3})
    designs = plan_scenes([scene(), scene("S02")], artist._budgets(), artist.fixed_counts)
    prompt = artist._build_prompt(draft(scene()), designs=designs)
    assert "另一场的转折" not in prompt and "一镜内" in prompt and "必须恰好 1 镜" in prompt
    assert "镜数 1~1" in prompt and "≤16s" in prompt


def test_partial_notes_and_invalid_observer_do_not_create_constraints():
    assert view_notes({"observer": "路人", "compositionIntent": "invented", "authored": True}, ("林夏",)) == {}
    assert view_notes({"reveal": "甲" * 90, "keep": {}}, ()) == {"reveal": "甲" * 80}
    assert "sceneArc" not in normalize_plan({"scenes": [dict(sceneId="S01", sceneArc=["错"])]})["scenes"][0]
    old = restore("shot.list", {"episodeId": "E", "shots": [], "totalSeconds": 0}).as_dict()
    assert "sceneDesign" not in old


def test_local_scene_order_never_changes_other_scenes_or_implies_walk():
    def make(*scenes):
        return StoryboardArtistRules()(runtime=None, envelope=SimpleNamespace(payload={"script.final": draft(*scenes)}))
    one = scene(text="林夏等车。周远靠着椅背。周远闭眼。")
    two = scene("S02", characters=[], text="雨落在站台上。路灯亮了。")
    merged = storyboard_per_scene(lambda sub: make(*sub.scenes), draft(one, two))
    assert merged.ok
    board = merged.output["shot.list"]
    assert board.scene_design["S01"]["strategy"] == "exchange"
    assert board.scene_design["S02"]["strategy"] == "space"
    assert all(s.camera_movement == "static" and s.action == "stand" for s in board.shots)
    assert [s.shot_size for s in board.shots] == [s.shot_size for s in make(one, two).output["shot.list"].shots]


def test_model_respects_author_slates_and_does_not_guess_when_unaligned():
    artist = StoryboardArtistLlm(client=SimpleNamespace(), fixed_counts={"S01": 2})
    rows = [shot(cameraAngle="low_angle", cameraMovement="push_in", lensMm=28), shot(cameraAngle="high_angle", lensMm=50)]
    script = draft(scene(text="【过肩，俯拍，65mm】固定机位，周远抬眼。【过肩，仰拍】林夏低头。"))
    shots, errors = artist._to_shots({"shots": rows}, script)
    assert not errors
    assert [(s.camera_angle, s.direction["pitch"], s.lens_mm) for s in shots] == [
        ("over_shoulder", "high_angle", 65), ("over_shoulder", "low_angle", 50)]
    assert all(s.direction["sceneView"]["authored"] for s in shots)
    assert shots[0].camera_movement == "static"
    other, errors = artist._to_shots({"shots": rows}, draft(scene(text="【平拍】周远抬眼。")))
    assert not errors and other[0].camera_angle == "low_angle" and not other[0].direction


@pytest.mark.parametrize("count", [1, 2, 5])
def test_local_count_duration_and_explicit_move(count):
    body = "【中景，平视】固定机位，林夏跑向出口。周远抬眼。"
    params = {"script.final": draft(scene(text=body)), "workflow.shotCounts": {"S01": count}}
    board = StoryboardArtistRules()(runtime=None, envelope=SimpleNamespace(payload=params)).output["shot.list"]
    assert board.shot_count == count and board.total_seconds == count * 6
    assert board.shots[0].camera_movement == "static" and board.shots[0].camera_angle == "eye_level"
    assert board.shots[0].direction["sceneView"]["authored"]
    if count == 1:
        assert "周远抬眼" in board.shots[0].description


@pytest.mark.parametrize("parallel", [True, False])
def test_runtime_merge_and_checkpoint_preserve_both_sides(parallel):
    class Board:
        def put(self, key, val, owner):
            self.listing = val

        def value(self, key):
            return self.listing

    class Orchestrator:
        blackboard = Board()

        def invoke_payload(self, role, key, payload):
            return StoryboardArtistRules()(runtime=None, envelope=SimpleNamespace(payload=payload)), 0

        def run_stage(self, role, key, payload):
            result, _ = self.invoke_payload(role, key, payload)
            self.blackboard.put(key, result.output[key], role)
            return result

    orch = Orchestrator()
    source = draft(scene(text="【过肩，俯拍，65mm】周远抬眼。林夏站起。", sceneArc="周远等回应"),
                   scene("S02", text="【过肩，仰拍，85mm】林夏看周远。周远微笑。", sceneArc="林夏回应"))
    progress = []
    result = storyboard_stage.per_scene(orch, source, parallel=parallel, progress=lambda *args: progress.append(args))
    assert result["ok"] and progress == [("S01", 2), ("S02", 2)]
    data = orch.blackboard.listing.as_dict()
    restored = replay_agent._restore(data, "shot.list")["shot.list"]
    assert [plan["sceneArc"] for plan in restored.scene_design.values()] == ["周远等回应", "林夏回应"]
    assert [(s.camera_angle, s.lens_mm, s.direction["pitch"]) for s in restored.shots[::2]] == [
        ("over_shoulder", 65, "high_angle"), ("over_shoulder", 85, "low_angle")]
