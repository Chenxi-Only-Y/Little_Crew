"""Editable Studio projects stay separate from delivery and the source timeline."""
import json
from pathlib import Path
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest

from little_crew.runtime import openfilm, openfilm_plugin as plugin


def test_desktop_preferred_even_without_system_node(tmp_path, monkeypatch):
    exe = tmp_path / "OpenFilm.exe"
    exe.touch()
    monkeypatch.setattr(plugin, "_desktop_candidates", lambda: iter([exe]))
    monkeypatch.setattr(plugin, "command", lambda: [])
    assert not plugin.status()["available"]
    (tmp_path / "resources").mkdir()
    (tmp_path / "resources/app.asar").touch()
    assert plugin.status()["mode"] == "desktop"
    monkeypatch.setattr(plugin, "command", lambda: ["node", "cli"])
    launch = Mock()
    monkeypatch.setattr(openfilm, "_open_desktop", launch)
    monkeypatch.setenv("CUSTOM_PROVIDER_KEY", "not-for-editor")
    openfilm._launch(tmp_path)
    assert launch.call_args.args[:2] == (exe, tmp_path.resolve())
    assert "CUSTOM_PROVIDER_KEY" not in launch.call_args.args[2]
    exe.unlink()
    assert plugin.status()["mode"] == "cli"


def test_desktop_local_session_only(tmp_path, monkeypatch):
    session = tmp_path / "run.json"
    request = Mock()
    monkeypatch.setattr(openfilm, "_studio_request", request)
    for origin in ["http://example.com:4747", "http://127.0.0.1:4747@host", "http://127.0.0.1:99999"]:
        session.write_text(json.dumps(dict(origin=origin, key="fake")), encoding="utf8")
        assert openfilm._running_desktop(tmp_path) is None
    request.assert_not_called()
    session.write_text(json.dumps(dict(origin="http://127.0.0.1:4747", key="fake")), encoding="utf8")
    status = dict(product="openfilm-studio", app=True, home="other")
    request.return_value = status
    assert openfilm._running_desktop(tmp_path) is None
    status.update(home=openfilm.hashlib.sha256(str(tmp_path).encode()).hexdigest(), app=False)
    assert openfilm._running_desktop(tmp_path) is None
    status.update(app=True)
    assert openfilm._running_desktop(tmp_path) == (4747, "fake")
    request.assert_called_with(4747, "/api/health")


def test_desktop_wait_and_check_project(tmp_path, monkeypatch):
    monkeypatch.setattr(openfilm.subprocess, "Popen", Mock())
    monkeypatch.setattr(openfilm.time, "sleep", Mock())
    monkeypatch.setattr(openfilm, "_running_desktop", Mock(side_effect=[None, (4747, "fake"), (4747, "fake")]))
    request = Mock(return_value={"project": {"path": str(tmp_path)}, "url": "private"})
    monkeypatch.setattr(openfilm, "_studio_request", request)
    exe = tmp_path / "OpenFilm.exe"
    openfilm._open_desktop(exe, tmp_path, {})
    request.assert_called_once_with(4747, "/api/open", key="fake", folder=tmp_path)
    with pytest.raises(ValueError, match="当前单集"):
        openfilm._open_desktop(exe, tmp_path / "other", {})


@pytest.fixture
def studio(tmp_path, monkeypatch):
    media = tmp_path / "media"
    media.mkdir()
    video = "a" * 32 + ".mp4"
    audio = "b" * 32 + ".wav"
    (media / video).write_bytes(b"clip")
    (media / audio).write_bytes(b"sound")
    monkeypatch.setattr(openfilm, "_launch", Mock())
    timeline = dict(ratio="16:9", clips=[
        dict(id="v", label='A <B>', start=0, end=3, source="/v1/workflow-media/" + video, fade=True, volume=1)],
        audio=[dict(id="a" + str(i), label="对白", track="voice", start=0, end=1, at=0,
                    volume=.8, source="/v1/workflow-media/" + audio) for i in range(2)],
        captions=[dict(id="s", start=.1, end=2.5, text="车站 <test>")])
    def call(action="open", scope="series:E01", **args):
        if action == "open":
            args["timeline"] = timeline
        return openfilm.request(dict(action=action, scope=scope, **args), tmp_path / "projects", media)
    return call, timeline, media


def test_reuse_isolated_multitrack(studio):
    call, timeline, media = studio
    first = call()
    folder = Path(first["path"])
    doc = folder / "film.html"
    assert "url" not in first
    html = doc.read_text("utf8")
    assert "A &lt;B&gt;" in html and html.count('<section title="对白">') == 2
    assert ".mp4#t=0,3" in html and "fade" in html
    assert "00:00:00.100 --> 00:00:02.500" in (folder / "assets/captions.vtt").read_text("utf8")
    doc.write_text("manual changes", encoding="utf8")
    timeline["clips"][0]["id"] = "different"
    assert call() == first == call("reopen", project=first["project"])
    assert doc.read_text("utf8") == "manual changes"
    with pytest.raises(ValueError):
        call("reopen", scope="series:E02", project=first["project"])
    assert call(scope="series:E02")["path"] != first["path"]
    timeline["clips"][0]["end"] = 2
    assert call()["path"] != first["path"]
    assert (media / ("a" * 32 + ".mp4")).read_bytes() == b"clip"


def test_reject_foreign_paths(studio):
    call, timeline, _ = studio
    with pytest.raises(ValueError):
        call("import", project="../../other")
    timeline["clips"][0]["source"] = "file:///other.mp4"
    with pytest.raises(ValueError):
        call()
    openfilm._launch.assert_not_called()


def test_import_requires_stable_video(studio, monkeypatch):
    call, _, media = studio
    info = call()
    key = info["project"]
    assert call("poll", project=key) == {"ready": False}
    file = Path(info["path"]) / info["file"]
    file.write_bytes(b"first")
    old = call("poll", project=key)["revision"]
    file.write_bytes(b"next version")
    with pytest.raises(ValueError, match="有变化"):
        call("import", project=key, revision=old)
    rev = call("poll", project=key)["revision"]
    monkeypatch.setattr(openfilm, "find_ffmpeg", lambda: "ffmpeg")
    monkeypatch.setattr(openfilm, "_probe", lambda *a, **kw: (4, False, True))
    with pytest.raises(ValueError, match="MP4"):
        call("import", project=key, revision=rev)
    monkeypatch.setattr(openfilm, "_probe", lambda *a, **kw: (4, True, True))
    result = call("import", project=key, revision=rev)
    assert result["seconds"] == 4
    assert openfilm.media_path(media, result["video"]).read_bytes() == file.read_bytes()


def test_private_local_endpoint(tmp_path, monkeypatch):
    from little_crew.api.server import serve
    monkeypatch.setenv("LITTLE_CREW_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setattr(plugin, "_identity", lambda: ("desktop", ["fixture"]))
    monkeypatch.delenv("LITTLE_CREW_API_TOKEN", raising=False)
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setattr(openfilm, "_launch", Mock())
    server = serve(port=0)
    try:
        base = f"http://127.0.0.1:{server.server_port}"
        payload = json.dumps(dict(action="open", scope="E01",
                                  timeline=dict(ratio="16:9", clips=[], captions=[], audio=[]))).encode()
        headers = {"Content-Type": "application/json", "Origin": base}
        def post():
            with urlopen(Request(base + "/v1/openfilm", data=payload, headers=headers), timeout=5) as reply:
                return json.load(reply)
        with pytest.raises(HTTPError) as denied:
            post()
        assert denied.value.code == 403
        headers["X-Little-Crew-OpenFilm"] = "1"
        headers["Origin"] = "https://example.invalid"
        with pytest.raises(HTTPError):
            post()
        openfilm._launch.assert_not_called()
        headers["Origin"] = base
        with pytest.raises(HTTPError) as blocked:
            post()
        assert blocked.value.code == 400
        openfilm._launch.assert_not_called()
        original = payload
        payload = b'{"action":"plugin_enable"}'
        assert post()["enabled"]
        payload = original
        assert post()["file"].endswith(".mp4")
        openfilm._launch.assert_called_once()
    finally:
        server.shutdown()
        server.server_close()


def test_background_registration_is_silent_and_project_bound(studio, monkeypatch):
    call, _, _ = studio
    monkeypatch.setattr(openfilm, "_background", lambda root: (4700, "local"))
    def register(port, path, *, key, payload):
        assert (port, key, path) == (4700, "local", "/api/projects")
        assert payload == {"path": payload["path"], "create": False}
        return {"project": {"path": payload["path"], "id": "example"}}
    monkeypatch.setattr(openfilm, "_studio_request", register)
    result = call(background=True)
    assert result["studio"] == "example"
    assert call("reopen", background=True, project=result["project"]) == result
    monkeypatch.setattr(openfilm, "_studio_request", lambda *a, **k: {"project": {"path": "other", "id": "foo"}})
    with pytest.raises(ValueError, match="不匹配"):
        call(background=True)
    openfilm._launch.assert_not_called()
    call("reopen", background=False, project=result["project"])
    openfilm._launch.assert_called_once()


def test_background_missing_runtime_does_not_open_gui(studio, monkeypatch):
    call, _, _ = studio
    monkeypatch.setattr(openfilm, "_desktop", lambda: None)
    with pytest.raises(ValueError, match="需要安装"):
        call(background=True)
    openfilm._launch.assert_not_called()
