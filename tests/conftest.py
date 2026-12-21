"""Optional extension fixtures. Only requested by scenarios using Blender or OpenFilm."""
from types import SimpleNamespace

import pytest


@pytest.fixture
def blender_extension(tmp_path, monkeypatch):
    from little_crew.agent import blender_plugin as plugin

    monkeypatch.setattr(plugin, "_home", lambda: tmp_path / "plugin")
    monkeypatch.setattr(plugin, "executable", lambda: str(tmp_path / "blender"))
    with monkeypatch.context() as check:
        check.setattr(plugin.subprocess, "run", lambda *a, **kw: SimpleNamespace(returncode=0, stdout=b"Blender 4.5"))
        plugin.configure({"action": "enable"})
    assert plugin.enabled()
    return plugin


@pytest.fixture
def film_extension(tmp_path, monkeypatch):
    from little_crew.runtime import openfilm_plugin as plugin

    monkeypatch.setattr(plugin, "_home", lambda: tmp_path / "film-plugin")
    monkeypatch.setattr(plugin, "_identity", lambda: ("desktop", ["fixture"]))
    assert plugin.configure({"action": "plugin_enable"})["enabled"]
    return plugin
