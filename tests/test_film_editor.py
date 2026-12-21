"""Local film editor tests. No calls to a paid service."""
from unittest.mock import Mock

import pytest
from PIL import Image

from little_crew.runtime import film_editor as editor, openfilm_control as control


@pytest.fixture
def project(tmp_path, monkeypatch):
    folder = tmp_path / "Film-123"
    (folder / "assets").mkdir(parents=True)
    src = "assets/" + "a" * 32 + ".mp4"
    (folder / src).touch()
    clips = [dict(id=f"video-{i}", at=i * 2, time=[0, 2], src=src) for i in range(2)]
    doc = {"rev": "v1", "project": {"path": str(folder)}, "value": {"tracks": [{"clips": clips}]}}
    frames = [Image.new("RGB", (192, 108), c) for c in ["black"] * 3 + ["white"] * 21]
    monkeypatch.setattr(editor, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(editor, "_probe", lambda *a, **kw: (2, True, False))
    monkeypatch.setattr(editor, "_samples", lambda *a: frames)

    def plan(**kw):
        return control.control(dict(studio="p", action="editor_plan", rev="v1", pace="normal", **kw),
                               folder, lambda path: doc, None)
    return plan, doc, folder


def test_ripple_undo_and_review(project):
    plan, doc, folder = project
    result = plan()
    assert result["calls"] == 0 and result["before"] == 4 and result["after"] == 3.5
    assert [c["at"] for c in result["changes"]] == [0, 1.75]
    assert [c["start"] for c in result["undo"]] == [0, 0]
    assert doc["value"]["tracks"][0]["clips"][1]["at"] == 2
    review = editor.review(folder / "render.mp4", doc, control._snapshot(doc), 4)
    assert len(review["issues"]) == 2 and review["repair"]["changes"] == result["changes"]


@pytest.mark.parametrize("kind", ["captions", "gap", "overlap", "effect"])
def test_protect_synchronization(project, kind):
    plan, doc, _ = project
    tracks = doc["value"]["tracks"]
    if kind == "captions":
        tracks.append(dict(clips=[], captions=["A"]))
    elif kind == "effect":
        tracks[0]["clips"][0]["overrides"] = [{"fade": [.2, .2]}]
    else:
        tracks[0]["clips"][1]["at"] += .2 if kind == "gap" else -.2
    result = plan()
    assert result["warnings"] and not result["changes"] and not result["undo"]


def test_source_restricted_and_stale(project):
    plan, doc, _ = project
    doc["rev"] = "v2"
    with pytest.raises(ValueError, match="变化"):
        plan()
    doc["rev"] = "v1"
    doc["value"]["tracks"][0]["clips"][0]["src"] = "../private.mp4"
    with pytest.raises(ValueError, match="导入"):
        plan()


def test_cloud_confirmation_and_recheck(project, monkeypatch):
    plan, doc, _ = project
    client = Mock()
    monkeypatch.setattr(editor, "_client", client)
    for options in [{}, dict(confirmModelUse=True, maxCalls=2), dict(confirmModelUse=True, maxCalls=True)]:
        with pytest.raises(ValueError, match="确认"):
            plan(model="fake", **options)
    assert not client.called
    from little_crew.runtime import node_workflow_vision
    inspect = Mock(return_value=dict(cuts=[dict(id=f"video-{i}", head=.1, tail=.2, reason="去掉停顿")
                                         for i in range(2)]))
    monkeypatch.setattr(node_workflow_vision, "inspect_images", inspect)
    options = dict(model="fake", maxCalls=1, confirmModelUse=True, script="剧本", shots="镜头说明")
    result = plan(**options)
    assert inspect.call_count == 1 and "镜头说明" in inspect.call_args.args[2]
    assert result["after"] == 3.4
    def stale(*args, **kwargs):
        doc["rev"] = "v2"
        return inspect.return_value
    inspect.side_effect = stale
    with pytest.raises(ValueError, match="变化"):
        plan(**options)


@pytest.mark.parametrize("patch", [dict(head=-1), dict(head=.71), dict(head=True), dict(tail=float("nan")),
                                   dict(id="unknown"), dict(op="delete"), dict(reason="")])
def test_untrusted_model_output(patch):
    cut = dict(id="video-0", head=0, tail=0, reason="保留")
    with pytest.raises(ValueError):
        editor._cuts({"cuts": [{**cut, **patch}]}, [dict(id="video-0", seconds=2)])


def test_pace_and_still():
    frames = [Image.new("RGB", (64, 36), c) for c in ["blue"] * 10 + ["white"] * 10]
    assert editor._local(frames, 2, "preserve")[:2] == (0, 0)
    assert editor._local(frames[:10], 1, "brisk")[:2] == (0, 0)
    frames[10:] = [Image.new("RGB", (64, 36), (i * 20, 200, 0)) for i in range(10)]
    assert editor._local(frames, 2, "brisk")[0] > editor._local(frames, 2, "normal")[0] > 0
