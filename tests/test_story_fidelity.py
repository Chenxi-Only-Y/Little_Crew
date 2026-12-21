"""Brief-driven episodes, with no network or media generation."""
from types import SimpleNamespace

import pytest

from little_crew.agent.messages import Shot, ShotList
from little_crew.runtime.production_state import closing_state, validate_carry
from little_crew.runtime.story_fidelity import check_story, inherit_props
from little_crew.runtime.workflow_engines.text import _screenwriter, _storyboard

CLOCK = {"propId": "clock", "prop": "木节拍器"}


def listing(description="", **direction):
    return ShotList(frm="artist", to="*", shots=(
        Shot(frm="artist", to="*", scene_id="s", description=description, direction=direction),
    ))


def test_carry_uses_earlier_visible_prop_not_only_last_holdings():
    plan = dict(episodeId="E01", hash="e"*64,
                nodes=[dict(id=x, artifact=x) for x in ("shot.list", "script.final")])
    first = dict(direction={"propRefs": [CLOCK]})
    carry = closing_state(plan, {
        "shot.list": dict(status="ready", type="shot.list", value=dict(
            shots=[first, first, dict(direction={"endState": "双手离开工作台"})])),
        "script.final": dict(status="ready", type="script.final", value=dict(scenes=[dict(text="松手")])),
    })
    assert validate_carry(carry, "E02")["props"] == [CLOCK] and not carry["holdings"]
    with pytest.raises(ValueError):
        validate_carry(dict(carry, props=[dict(CLOCK, prop="铜钟")]), "E02")


def test_model_storyboard_fills_only_the_mentioned_prop():
    original = listing("木节拍器在桌上。")
    run = SimpleNamespace(output="shot.list", params=dict(model="fixture"),
                          node=dict(previousProps=[CLOCK, dict(propId="v", prop="小提琴")]),
                          run=lambda *a, **kw: original, payload={})
    assert _storyboard(run).shots[0].direction == dict(propRefs=[CLOCK])
    assert original.shots[0].direction == {}


@pytest.mark.parametrize("text", ["她把手放在桌上", "桌上没有木节拍器", "木节拍器已不在桌上",
                                  "她说：“木节拍器呢？”", "画外传来木节拍器声", "不要木节拍器"])
def test_no_unseen_prop(text):
    assert not inherit_props(listing(text), [CLOCK]).shots[0].direction


def test_opening_and_explicit_overrides():
    original = listing(startState="左侧木节拍器，右侧窗户")
    new = inherit_props(original, [CLOCK])
    assert inherit_props(new, [CLOCK]).shots[0].direction["propRefs"] == [CLOCK]
    for conflict in [dict(CLOCK, propId="other"), dict(CLOCK, prop="闹钟")]:
        explicit = listing("木节拍器", propRefs=[conflict])
        assert inherit_props(explicit, [CLOCK]) == explicit
        assert inherit_props(original, [CLOCK, conflict]) == original


@pytest.mark.parametrize("product", ["script.draft", "script.final"])
def test_generated_script_cannot_authorize_its_own_injury(product):
    output = SimpleNamespace(scenes=[dict(text="她看了看指尖的裂口，把手按在围裙上。")])
    run = SimpleNamespace(output=product, node=dict(storySource="她拨动节拍器"),
                          params=dict(model="fixture", text="她拨动节拍器"), payload={},
                          run=lambda *a, **kw: output)
    with pytest.raises(ValueError, match="第 1 场.*伤情"):
        _screenwriter(run)
    run.node["storySource"] = "她带着指尖的伤口拨动节拍器"
    assert _screenwriter(run) is output


def test_shot_cannot_add_injury_in_start_state():
    run = SimpleNamespace(output="shot.list", params=dict(model="fixture"),
                          node=dict(storySource="拨动节拍器"),
                          run=lambda *a, **kw: listing("她伸手", startState="血珠渗出"), payload={})
    with pytest.raises(ValueError, match="第 1 镜"):
        _storyboard(run)


@pytest.mark.parametrize("text", ["桌上有一道裂口", "她没受伤", "没有血迹", "她轻轻拨动摆杆，露出微笑"])
def test_fidelity_allows_ordinary_detail(text):
    check_story("她拨动节拍器", text, "剧本")
