"""Exercise the settings routes without launching editors or writing user settings."""
import hashlib
from types import SimpleNamespace
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from little_crew.agent import blender_plugin
from little_crew.api import local_services, plugin_packages, settings
from little_crew.api.server import ApiServer
from little_crew.runtime import openfilm_plugin


def route(verb, url, body=None):
    code, result = ApiServer._route(None, verb, url, body or {})
    assert code == 200
    return result


@pytest.mark.parametrize("kind,endpoint,action,disable", [
    ("blender", "/v1/previs/plugin", "enable", "disable"),
    ("openfilm", "/v1/openfilm", "plugin_enable", "plugin_disable"),
])
def test_release_installs_only_selected_package(tmp_path, monkeypatch, kind, endpoint, action, disable):
    desktop = tmp_path / "LittleCrew" / "LittleCrew.exe"
    desktop.parent.mkdir()
    monkeypatch.setattr(plugin_packages, "sys", SimpleNamespace(executable=str(desktop), frozen=True))
    for module, name in ((blender_plugin, "Blender"), (openfilm_plugin, "OpenFilm")):
        path = tmp_path / f"LittleCrew-{name}.zip"
        with ZipFile(path, "w") as archive:
            archive.writestr("lc_previs_live.py" if name == "Blender" else "film.py", "def stop(): pass")
        data = path.read_bytes()
        monkeypatch.setattr(module, "_pin", lambda data=data: hashlib.sha256(data).hexdigest())
        monkeypatch.setattr(module, "_home", lambda name=name: tmp_path / "extensions" / name.lower())
    monkeypatch.setattr(blender_plugin, "executable", lambda: "blender")
    monkeypatch.setattr(blender_plugin.subprocess, "run", Mock(return_value=Mock(returncode=0, stdout=b"Blender 4.5")))
    monkeypatch.setattr(openfilm_plugin, "_identity", lambda: ("desktop", ["installed"]))
    assert route("GET", endpoint)["localPackage"]
    assert not (tmp_path / "extensions").exists()
    request = {"action": action, "useLocalPackage": True}
    with pytest.raises(ValueError):
        route("POST", endpoint, {**request, "package": "other"})
    state = route("POST", endpoint, request)
    assert state["enabled"] and state["installed"]
    assert [file.name for file in (tmp_path / "extensions").iterdir()] == [kind]
    state = route("POST", endpoint, {"action": disable})
    assert state["installed"] and not state["enabled"]


def test_local_install_rechecks_package_after_detection(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin_packages, "sys", SimpleNamespace(executable=str(tmp_path / "app.exe"), frozen=True))
    path = tmp_path / "LittleCrew-OpenFilm.zip"
    path.write_bytes(b"original")
    state = {"packageSha256": hashlib.sha256(b"original").hexdigest(), "installed": False}
    assert plugin_packages.plugin_status("openfilm", state)["localPackage"]
    path.write_bytes(b"other")
    with pytest.raises(ValueError, match="未找到匹配"):
        plugin_packages.plugin_request("openfilm", {"action": "plugin_enable", "useLocalPackage": True}, lambda: state)
    assert not plugin_packages.plugin_status("openfilm", state).get("localPackage")


def test_manual_blender_launch_checks_saved_path_and_deduplicates(tmp_path, monkeypatch):
    path = tmp_path / "blender.exe"
    path.touch()
    launch = Mock(return_value=Mock(poll=Mock(return_value=None)))
    monkeypatch.setattr(local_services.subprocess, "Popen", launch)
    monkeypatch.setattr(local_services, "_editor_windows", {})
    monkeypatch.setattr(settings, "local_service_setting", lambda *args: ("file", None, ""))
    key = "BLENDER_ENDPOINT"
    program = local_services.Program(str(path))
    monkeypatch.setattr(settings, "_connection", lambda k: ("", program, {}))
    assert settings._can_start(key, program, "")
    assert not settings._can_start(key, program, "https://example.org")
    assert settings.test_service(key)["reachable"]
    launch.assert_not_called()
    assert settings.start_service(key, tmp_path)["reachable"]
    assert "已在运行" in settings.start_service(key, tmp_path)["message"]
    launch.assert_called_once()
    assert launch.call_args.args[0] == [str(path)]
    assert local_services.running_service(key) is None
    monkeypatch.setattr(settings, "local_service_setting", lambda *args: ("env", None, ""))
    with pytest.raises(ValueError):
        settings.start_service(key, tmp_path)


def test_start_needs_a_program(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "_connection", lambda k: ("", local_services.Program(""), {}))
    with pytest.raises(ValueError, match="路径"):
        settings.start_service("custom-image", tmp_path)


def test_manual_openfilm_uses_detected_desktop_without_activating_plugin(tmp_path, monkeypatch):
    path = tmp_path / "OpenFilm.exe"
    path.touch()
    monkeypatch.setattr(openfilm_plugin, "_desktop", lambda: path)
    monkeypatch.setattr(openfilm_plugin, "_home", lambda: tmp_path / "plugin")
    monkeypatch.setattr(local_services, "_editor_windows", {})
    launch = Mock()
    monkeypatch.setattr(local_services.subprocess, "Popen", launch)
    assert settings.start_service("OPENFILM_DESKTOP", tmp_path)["reachable"]
    assert launch.call_args.args[0] == [str(path)]
    assert not (tmp_path / "plugin").exists()
    monkeypatch.setattr(openfilm_plugin, "_desktop", lambda: None)
    with pytest.raises(ValueError, match="未检测到"):
        settings.start_service("OPENFILM_DESKTOP", tmp_path)
