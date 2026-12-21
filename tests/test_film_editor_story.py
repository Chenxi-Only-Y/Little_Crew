"""Narrative timing, model validation and gain envelope safety."""
import pytest

from little_crew.runtime import film_editor as editor
from little_crew.runtime import film_editor_mix as mix
from little_crew.runtime import film_editor_story as story


def test_dialogue_breath_depends_on_intent():
    state = dict(opts=dict(story="hold"))
    clip = dict(id="v", at=0, start=0, end=5)
    decision = (.2, 1, "静止")
    assert story.adjust(state, clip, "dialogue", decision, [(1, 4)])[1] == .3
    state["opts"]["story"] = "drive"
    assert story.adjust(state, clip, "dialogue", decision, [(1, 4)])[1] == .82
    assert story.beat_window("dialogue", "drive") == 0
    assert story.beat_window("action", "drive") > story.beat_window("reaction", "auto")


def test_hold_preserves_black_trim():
    state = dict(opts=dict(story="hold"), bounds={"v": ((.2, .6), (0, 0))})
    assert story.adjust(state, dict(id="v", start=0, end=4), "reaction", (.2, .8, "黑场"), [])[0:2] == (.2, .6)


def test_model_role_validation():
    rows = [dict(id="a", seconds=3)]
    roles = {}
    cut = dict(id="a", head=0, tail=.5, reason="转身", role="reaction")
    editor._cuts(dict(cuts=[cut]), rows, roles)
    assert roles == {"a": "reaction"}
    with pytest.raises(ValueError):
        editor._cuts(dict(cuts=[dict(cut, role="unknown")]), rows, roles)
    with pytest.raises(ValueError):
        editor._cuts(dict(cuts=[cut]), rows)


def test_overlap_and_offset_preserve_dry_music():
    rows = [dict(id="music", at=2, start=.5, end=5, volume=1, track="music"),
            dict(id="voice", at=3, start=1, end=2, volume=1, track="voice")]
    plan = mix.envelopes(rows, [(4.2, 5), (12, 14)], "strong")["music"]
    assert plan == dict(spans=[(1.5, 3.5)], db=15)
    wave = mix._curve(plan["spans"], plan["db"], 5)
    assert wave[0] == wave[-1] == 32767
    assert wave[1500] == wave[3500] == round(32767 * 10 ** (-.75))
    assert wave[1300] > wave[1450] > wave[1500]
    assert wave[3500] < wave[3700] < wave[3900]
    assert not mix.envelopes(rows, [], "off")
    rows[1]["volume"] = 0
    assert not mix.envelopes(rows, [], "soft")
