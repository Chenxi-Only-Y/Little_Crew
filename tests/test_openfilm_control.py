"""Exercise the OpenFilm desktop protocol without launching a desktop or cloud job."""
from pathlib import Path
from unittest.mock import Mock

import pytest

from little_crew.runtime import openfilm_control as control


@pytest.fixture
def editor(tmp_path):
    folder = tmp_path / "Film-123"
    folder.mkdir()
    doc = {"project": {"path": str(folder)}, "rev": "v1",
           "value": {"tracks": [{"clips": [{"id": "A", "time": [0, 3]}]}]}}
    row = {"project": "p", "id": "x", "status": "waiting"}
    sent = []
    publish = Mock(return_value={"video": "/media/test.mp4", "seconds": 3})

    def send(path, *, payload=None, method=None):
        if path == "/api/projects/p":
            return doc
        sent.append((path, payload, method))
        if method == "DELETE":
            row["status"] = "cancelled"
            return {}
        if path.endswith("/edit"):
            return {**doc, "rev": "v2"}
        return {"exports": [row]}

    def run(action, **kwargs):
        return control.control({"studio": "p", "action": action, **kwargs}, folder, send, publish)

    return run, doc, sent, row, publish


def test_versioned_edit_and_whitelist(editor):
    run, doc, sent, _, _ = editor
    timeline = run("timeline")
    assert timeline["clips"][0]["id"] == "A"
    changed = run("edit", rev="v1", changes=[{"id": "A", "at": 1, "start": .5, "volume": .7}])
    assert changed["rev"] == "v2"
    assert sent.pop()[1] == {"base": "v1", "ops": [
        {"op": "set", "clip": "A", "field": "at", "value": 1},
        {"op": "set", "clip": "A", "field": "volume", "value": .7},
        {"op": "set", "clip": "A", "field": "time", "value": [.5, 3]}]}
    for change in ({"src": "../movie"}, {"id": "B"}, {"at": -1}, {"volume": True},
                   {"start": 5}, {"end": float("nan")}, {"op": "remove"}):
        with pytest.raises(ValueError):
            run("edit", rev="v1", changes=[{"id": "A", **change}])
    for action in ("edit", "render", "preview"):
        with pytest.raises(ValueError, match="已变化"):
            run(action, rev="old")
    doc["project"]["path"] += "-other"
    with pytest.raises(ValueError, match="不匹配"):
        run("timeline")
    with pytest.raises(ValueError):
        run("timeline", studio="../../other")
    assert not sent


def test_queue_isolation_cancel_and_retry(editor):
    run, _, sent, row, publish = editor
    job = run("preview", rev="v1")
    assert sent[-1][1]["jobs"][0]["shortEdge"] == 360
    assert run("timeline")["job"]["id"] == job["id"]
    with pytest.raises(ValueError, match="正在渲染"):
        run("render", rev="v1")
    with pytest.raises(ValueError):
        run("cancel", job="other")
    assert run("cancel", job=job["id"])["status"] == "cancelled"
    assert sent[-2] == ("/api/plugins/film/projects/p/exports/x", None, "DELETE")
    row.update(id="y", status="waiting")
    assert run("render", rev="v1")["id"] == "y"
    assert "shortEdge" not in sent[-1][1]["jobs"][0]
    row.update(status="failed")
    assert run("status", job="y")["status"] == "failed"
    publish.assert_not_called()


def test_publish_verified_once_and_report_stale(editor):
    run, doc, sent, row, publish = editor
    job = run("render", rev="v1")
    payload = sent[-1][1]
    assert payload["filmRev"] == "v1"
    dest = Path(payload["folder"]) / "cut.mp4"
    dest.write_bytes(b"video")
    row.update(status="running", progress=.4)
    assert run("status", job=job["id"])["progress"] == .4
    publish.assert_not_called()
    row.update(status="done")
    assert run("status", job="x")["seconds"] == 3
    doc["rev"] = "v2"
    assert run("status", job="x")["stale"] is True
    publish.assert_called_once_with(dest)


def test_export_without_file_is_not_success(editor):
    run, _, _, row, publish = editor
    run("render", rev="v1")
    row.update(status="done")
    with pytest.raises(ValueError, match="独立视频"):
        run("status", job="x")
    assert run("timeline")["job"]["status"] == "unverified"
    publish.assert_not_called()
