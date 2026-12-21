"""Deep edit plans are reversible via isolated native project copies."""
import pytest

from little_crew.runtime import film_editor as editor
from little_crew.runtime import film_editor_conform as conform
from little_crew.runtime import openfilm_control


@pytest.fixture
def setup(tmp_path, monkeypatch):
    assets = tmp_path / "assets"
    assets.mkdir()
    video = "a" * 32 + ".mp4"
    sound = "b" * 32 + ".wav"
    (assets / video).touch()
    (assets / sound).touch()
    (assets / "captions.vtt").write_text("WEBVTT\n\n00:00:00.900 --> 00:00:01.900\nA &amp; B\n", "utf8")
    videos = [dict(id=f"video-{i}", at=i * 3, time=[0, 3], src="assets/" + video) for i in range(2)]
    voice = dict(id="audio-0", at=.9, time=[0, 1], src="assets/" + sound)
    music = dict(id="audio-1", at=0, time=[0, 6], src="assets/" + sound)
    tracks = [dict(attrs=dict(title="视频"), clips=videos),
              dict(attrs=dict(title="对白"), clips=[voice]), dict(attrs=dict(title="配乐"), clips=[music]),
              dict(clips=[], captions=dict(src="assets/captions.vtt", srclang="zh", label="字幕", kind="captions"))]
    doc = dict(rev="v1", project=dict(path=str(tmp_path)), value=dict(stage=dict(w=1280, h=720), tracks=tracks))
    opts = dict(order="keep", transition="fade", beats=True, speech=False)
    monkeypatch.setattr(editor, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(conform, "_probe", lambda *a, **kw: (6, False, True))
    monkeypatch.setattr(conform.film_editor_audio, "onsets", lambda *a: [2.4, 3])
    monkeypatch.setattr(conform.film_editor_audio, "transcribe", lambda *a: {"audio-0": [(.1, .8, "台词")]})

    def analyze(ffmpeg, clips, paths, body, client, state):
        state["motion"] = {"video-0": 8, "video-1": 1}
        return {"video-1": (.5, 0, "test"), "video-0": (.5, 0, "test")}, False

    monkeypatch.setattr(editor, "_analyze", analyze)
    monkeypatch.setattr(editor, "_client", lambda model: object())

    def command(action="editor_plan", **kw):
        return openfilm_control.control(dict(studio="p", action=action, rev="v1", pace="normal", deep=opts, **kw),
                                        tmp_path, lambda path: doc, None)
    return command, opts, tracks


def test_action_edit_protects_both_sides_of_the_cut(setup, tmp_path):
    import json
    cmd, opts, tracks = setup
    path = "/v1/workflow-media/" + "a" * 32 + ".mp4"
    (tmp_path / "action-cuts.json").write_text(json.dumps([[path, 3, path, 0]]), encoding="utf8")
    opts["order"] = "motion"
    plan = cmd()
    assert plan["deep"]["moved"] == 0
    assert plan["items"][0]["tail"] == plan["items"][1]["head"] == 0
    assert not any(c["fade"] for c in plan["items"])
    assert any("动作衔接" in s for s in plan["warnings"])


def test_caption_voice_beat_and_fade(setup):
    cmd, _, tracks = setup
    plan = cmd()
    assert plan["deep"]["hits"] == 1 and plan["after"] == 4.9
    timeline = cmd("editor_copy", ticket=plan["ticket"])
    assert timeline["clips"][0]["fade"] and timeline["clips"][0]["end"] == 2.9
    assert timeline["audio"][0]["at"] == timeline["captions"][0]["start"] == .4
    assert timeline["captions"][0]["text"] == "A & B"
    assert timeline["audio"][1]["end"] == 4.9 and tracks[1]["clips"][0]["at"] == .9
    with pytest.raises(ValueError, match="过期"):
        cmd("editor_copy", ticket=plan["ticket"])


@pytest.mark.parametrize("order", ["motion", "model"])
def test_reorder_with_synced_audio_and_offline_captions(setup, order):
    cmd, opts, tracks = setup
    tracks.pop()
    opts.update(order=order, speech=True, transition="cut")
    plan = cmd(model="fake", confirmModelUse=True, maxCalls=1)
    assert plan["deep"]["moved"] == 2
    result = cmd("editor_copy", ticket=plan["ticket"])
    assert result["clips"][0]["id"] == "video-1" and not result["clips"][0]["fade"]
    assert result["audio"][0]["at"] == 2.8
    assert result["captions"][0]["start"] == 2.9 and result["captions"][0]["text"] == "台词"


def test_cross_shot_voice_locks_cut_and_order(setup):
    cmd, opts, tracks = setup
    opts["order"] = "motion"
    tracks[1]["clips"][0]["at"] = 2.6
    result = cmd()
    assert result["deep"]["moved"] == result["deep"]["hits"] == 0
    assert result["items"][0]["tail"] == result["items"][1]["head"] == 0
    assert "跨镜" in result["warnings"][0]


def test_source_replacement_invalidates_approval(setup, tmp_path):
    cmd, _, _ = setup
    plan = cmd()
    (tmp_path / "assets/captions.vtt").write_text("changed", "utf8")
    with pytest.raises(ValueError, match="变化"):
        cmd("editor_copy", ticket=plan["ticket"])


@pytest.mark.parametrize("bad", ["path", "effect", "layout", "options", "gap"])
def test_refuse_unsafe_or_lossy_copy(setup, bad):
    cmd, opts, tracks = setup
    if bad == "path":
        tracks[1]["clips"][0]["src"] = "../private.wav"
    if bad == "effect":
        tracks[0]["clips"][0]["overrides"] = [{"speed": 2}]
    if bad == "layout":
        tracks[0]["attrs"]["style"] = "unknown"
    if bad == "options":
        opts["speech"] = 1
    if bad == "gap":
        tracks[0]["clips"][1]["at"] = 4
    with pytest.raises(ValueError):
        cmd()


def test_recheck_during_copy(setup):
    cmd, opts, tracks = setup
    plan = cmd()
    doc = {"rev": "v1", "value": {"stage": {"w": 1280, "h": 720}, "tracks": tracks}}
    # A changed source must also be caught after a token has already been consumed.
    folder = conform._cache[plan["ticket"]][1]
    _, stamp = conform.consume(folder, doc, plan["ticket"])
    conform.verify_copy(doc, folder, stamp)
    tracks[0]["clips"][0]["at"] = .2
    with pytest.raises(ValueError, match="变化"):
        conform.verify_copy(doc, folder, stamp)


def test_story_skips_music_snap_on_dialogue(setup):
    cmd, opts, _ = setup
    opts.update(story="auto", mix="soft")
    result = cmd()
    assert result["items"][0]["role"] == "对白"
    assert result["deep"]["hits"] == 0
    assert result["deep"]["mix"][0]["db"] == 9
    assert result["items"][1]["role"] == "收束"


def test_refuse_malformed_mix_mode(setup):
    cmd, opts, _ = setup
    opts["mix"] = "15"
    with pytest.raises(ValueError):
        cmd()


def test_review_issues_copy_for_locked_tracks(setup, tmp_path, monkeypatch):
    from PIL import Image
    _, _, tracks = setup
    doc = {"rev": "v1", "value": {"stage": {"w": 1280, "h": 720}, "tracks": tracks}}
    frames = [Image.new("RGB", (10, 10), x) for x in ["black"] * 2 + ["white"] * 10]
    monkeypatch.setattr(editor, "_samples", lambda *a: frames)
    monkeypatch.setattr(editor, "_probe", lambda *a, **kw: (3, True, False))
    review = editor.review(None, doc, openfilm_control._snapshot(doc), 6, folder=tmp_path)
    assert review["issues"] and review["repair"]["ticket"]
    copy, _ = conform.consume(tmp_path, doc, review["repair"]["ticket"])
    assert copy["captions"][0]["start"] == copy["audio"][0]["at"] == .4
    monkeypatch.setattr(editor, "_probe", lambda *a, **kw: (3, True, True))
    assert not editor.review(None, doc, openfilm_control._snapshot(doc), 6, folder=tmp_path)["repair"]
