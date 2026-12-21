"""Offline regressions from the two-episode last-train acceptance run."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from little_crew.agent.roles.script_rules import extract_characters, nonvisual_label
from little_crew.runtime import frame_finish
from little_crew.runtime.engine_canvas import build_engine_plan
from little_crew.runtime.generation_preview import generation_preview
from little_crew.runtime.opening_continuity import costume_fragment
from little_crew.runtime.series_continuity import creation_location, scene_binding
from little_crew.runtime.workflow_engines.image import _characters, _render_first_frame


def test_visual_roster_preserves_named_people_and_original_speakers():
    text = "镜一（0—5秒）：远景。\n镜二（5—10秒）：近景。\n站台广播：列车进站。\n@林夏 侧身。"
    assert extract_characters(text) == ("林夏",)
    assert all(nonvisual_label(n) for n in ["镜二", "镜头12", "第三镜", "镜二（5—10秒）", "站台广播"])
    assert not any(nonvisual_label(n) for n in ["镜一郎", "车站广播员", "老站长", "小夏"])
    req = {"episodeId": "E01", "script": "[场1] 站台\n" + text,
           "characterRoster": ["林夏", "镜二", "站台广播"], "products": ["character.anchor_set"]}
    plan = build_engine_plan(req)
    assert plan["characters"] == ["林夏"]
    assert len([n for n in plan["nodes"] if n["artifact"] == "character.anchor_set"]) == 1
    assert "站台广播" in req["script"]


def test_stale_automatic_anchor_cannot_render():
    run = SimpleNamespace(payload={}, output="character.anchor_set", params={"title": "镜二"},
                          node={"seriesReference": {"identity": "镜二"}})
    with pytest.raises(ValueError, match="分镜或声音"):
        _characters(run)


def test_only_user_grounded_named_location_can_merge():
    name = creation_location("林夏独自在青石站台，她抬头。保持同一人物和车站一致。")
    assert name == "青石站台"
    rainy = scene_binding("外景·青石老站台·雨夜", source_location=name)
    dry = scene_binding("外景·青石站台·夜（雨后）")
    assert rainy["id"] == dry["id"] and rainy["weather"] == "雨天" and dry["weather"] == "雨后"
    old = scene_binding("青石老站台")
    assert old["id"] != dry["id"]
    assert scene_binding("青石老站台", source_location=name, pinned_ids=[old["id"]]) == old
    assert scene_binding("青石老站台", "[地点] 青石老站台", source_location=name)["id"] != dry["id"]
    assert scene_binding("青石新站台", source_location=name)["id"] != dry["id"]
    assert creation_location("一个在青石站台，另一个在青石老站台。") == ""
    assert creation_location("林夏在青石老站台，天色很暗。") == ""


def solo():
    held = {"character": "林夏", "propId": "bag", "prop": "旧行李袋", "hand": "right"}
    return {"shotId": "shot-02", "characters": ["林夏"], "durationSec": 5, "sceneId": "S01",
            "description": "她在镜头后段提起行李袋。", "shotSize": "medium",
            "direction": {"startState": "林夏双手插在口袋里，旧行李袋立在她脚边地面。",
                          "startHoldings": [held], "endHoldings": [held],
                          "beats": [{"startSec": 2.8, "endSec": 4, "action": "她弯腰用右手握住旧行李袋提手提起袋子"}]}}


def preview(shot):
    req = {"episodeId": "E01", "script": "[场1] 站台·夜\n@林夏 等车。", "products": ["shot.image"]}
    plan = build_engine_plan(req)
    target = next(n["id"] for n in plan["nodes"] if n["artifact"] == "shot.image")
    return generation_preview({"plan": req, "confirmedHash": plan["hash"], "target": target, "shot": shot})


def render(monkeypatch, shot, calls, node=None):
    monkeypatch.setattr(frame_finish, "publish_frame", lambda run, generated: "frame.png")
    actor = {"name": "林夏", "promptFragment": "短黑发，黄色连帽雨衣（帽子宽大、帽檐压到眉骨，帽子戴起），深灰长裤"}
    row = SimpleNamespace(shot_id=shot["shotId"], scene_id="S01", characters=shot["characters"],
                          shot_size="medium", description=shot["description"], as_dict=lambda: shot)
    run = SimpleNamespace(params={}, node=node or {}, directory=lambda: None, image_ir_hash="", vision=False,
                          payload={"character.anchor_set": [{"sheet": actor, "image": "anchor.png"}]},
                          image=lambda prompt, **kw: calls.append(prompt), generation_details=[{}])
    value = _render_first_frame(run, SimpleNamespace(shots=[row]), [])
    return value, run.generation_details[-1]


def test_gaze_preflight_preview_equals_render(monkeypatch):
    shot = {**solo(), "shotSize": "close", "direction": {
        "startState": "林夏站在站台，目光钉在列车灯罩上，灯罩暗着。",
        "endState": "车灯点亮。", "beats": [{"startSec": 1, "endSec": 3, "action": "车灯亮起"}]}}
    calls = []
    value, actual = render(monkeypatch, shot, calls)
    detail = preview(shot)
    assert actual["frameDecision"] == detail["frameDecision"]
    assert actual["frameDecision"]["light"]["offscreen"]
    assert actual["frameDecision"]["eyeline"]["target"] == "列车灯罩"
    for text in (calls[0], detail["prompt"]):
        assert "画外" in text and "尚未点亮" in text
        assert "车灯亮起" not in text and "提起行李袋" not in text
    assert "点亮" in value["shot"]["direction"]["endState"]


@pytest.mark.parametrize("conflict", [
    {"eyeline": {"character": "路人", "target": "站台"}},
    {"eyeline": {"character": "林夏", "target": "列车", "side": "right"}, "startState": "视线望向画面左侧。"},
    {"eyeline": {"character": "林夏", "target": "列车"}, "startState": "列车在她身后。"},
    {"eyeline": {"character": "林夏", "target": "列车"}, "startState": "直视镜头。"},
    {"openingLight": {"source": "车灯", "state": "off"}, "startState": "车灯亮着。"},
])
def test_frame_decision_conflicts_never_submit(monkeypatch, conflict):
    shot = {**solo(), "direction": conflict}
    calls = []
    with pytest.raises(ValueError):
        preview(shot)
    with pytest.raises(ValueError):
        render(monkeypatch, shot, calls)
    assert calls == []


def test_grounded_prop_is_picked_up_later_and_recorded(monkeypatch):
    shot = solo()
    saved = deepcopy(shot)
    calls = []
    value, receipt = render(monkeypatch, shot, calls)
    detail = preview(shot)
    assert len(calls) == 1 and shot == saved
    assert not value["shot"]["direction"]["startHoldings"]
    assert value["shot"]["direction"]["endHoldings"] == shot["direction"]["endHoldings"]
    for record in [receipt, detail]:
        assert any("镜中才拿起" in w for w in record["warnings"])
        assert "startHoldings" not in record["continuity"]
    for text in [calls[0], detail["prompt"]]:
        assert "立在她脚边" in text and "开场持物以此为准" not in text


@pytest.mark.parametrize("change", ["manual", "no_beat", "negative", "different_prop", "missing_end"])
def test_conflict_stops_before_render(monkeypatch, change):
    shot = solo()
    d = shot["direction"]
    node = {}
    if change == "manual":
        node["continuityEdits"] = {shot["shotId"]: d["startHoldings"]}
    elif change == "no_beat":
        d["beats"] = []
    elif change == "negative":
        d["beats"][0]["action"] = "她没有拿起旧行李袋。"
    elif change == "different_prop":
        d["beats"][0]["action"] = "她拿起手表。"
    else:
        del d["endHoldings"]
    calls = []
    with pytest.raises(ValueError, match="shot-02.*林夏.*旧行李袋"):
        render(monkeypatch, shot, calls, node)
    assert calls == []
    if not node:
        with pytest.raises(ValueError, match="开场持物"):
            preview(shot)


def test_hood_state_only_overrides_matched_costume(monkeypatch):
    shot = {**solo(), "direction": {"startState": "林夏短黑发贴脸，帽兜垂在颈后。"}}
    calls = []
    _, receipt = render(monkeypatch, shot, calls)
    assert "帽子戴起" not in calls[0] and "帽檐压到眉骨" not in calls[0]
    assert "黄色连帽雨衣" in calls[0] and "深灰长裤" in calls[0] and "放下帽兜" in calls[0]
    assert preview(shot)["continuityFacts"] == receipt["continuityFacts"]
    assert costume_fragment({"name": "他人", "promptFragment": "帽子戴起"}, shot) == "帽子戴起"
    multi = {**shot, "characters": ["林夏", "阿明"]}
    assert costume_fragment({"name": "林夏", "promptFragment": "帽子戴起"}, multi) == "帽子戴起"
    with pytest.raises(ValueError, match="场次造型"):
        render(monkeypatch, shot, calls, {"characterStates": {"林夏": {"状态": "帽子戴起"}}})
    shot["direction"]["startState"] += "帽子戴起。"
    with pytest.raises(ValueError, match="场次造型"):
        render(monkeypatch, shot, calls)
    assert len(calls) == 1
