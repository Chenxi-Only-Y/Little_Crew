import base64
from unittest.mock import Mock

import pytest

from little_crew.agent import blender_plugin as plugin
from little_crew.agent.roles import role_implementation
from little_crew.runtime import director_canvas_view, director_brief


def test_without_blender_cannot_enable(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "_home", lambda: tmp_path)
    monkeypatch.setattr(plugin, "executable", lambda: "")
    with pytest.raises(ValueError, match="未找到 Blender"):
        plugin.configure({"action": "enable"})
    assert not plugin.enabled()
    assert not (tmp_path / "enabled").exists()


def test_installed_blender_alone_does_not_enable(tmp_path, monkeypatch):
    from little_crew.api.server import ApiServer
    monkeypatch.setattr(plugin, "_home", lambda: tmp_path)
    monkeypatch.setattr(plugin, "executable", lambda: "blender")
    monkeypatch.setattr(director_brief, "model_choices", lambda: [])
    assert plugin.status()["available"] and not plugin.enabled()
    assert "previs.layouts" not in director_canvas_view.catalog()["products"]
    for path in ("preview", "project", "live", "render", "scene-geometry"):
        with pytest.raises(ValueError, match="白模预演未启用"):
            ApiServer._route(None, "POST", "/v1/previs/" + path, {})
    with pytest.raises(ValueError, match="白模预演未启用"):
        role_implementation("previs", "llm")()
    req, _, _, _, summary = director_brief.production_plan(dict(
        format="短片", seconds=15, theme="回家", style="", audience="", preproduction=True), "E01")
    assert "previs.layouts" not in req["products"] and "白模" not in summary
    assert "shot.list" in req["products"]


def test_wrong_package_does_not_load(tmp_path, monkeypatch):
    monkeypatch.setattr(plugin, "_home", lambda: tmp_path)
    monkeypatch.setattr(plugin, "executable", lambda: "blender")
    monkeypatch.setattr(plugin, "_pin", lambda: "0" * 64)
    monkeypatch.setattr(plugin.subprocess, "run", Mock(return_value=Mock(returncode=0, stdout=b"Blender 4.5")))
    assert plugin.status()["packageSha256"] == "0" * 64
    with pytest.raises(ValueError, match="不匹配"):
        plugin.configure({"action": "enable", "package": base64.b64encode(b"wrong").decode()})
    assert not plugin.enabled() and not plugin._package().exists()


def test_plugin_activation_is_bound_to_executable(blender_extension, monkeypatch):
    assert "previs.layouts" in director_canvas_view.catalog()["products"]
    assert plugin.implementation("runner", source="little_crew.runtime.workflow_engines.previs")._previs
    with monkeypatch.context() as changed:
        changed.setattr(plugin, "executable", lambda: "elsewhere")
        assert not plugin.enabled()
    plugin.configure({"action": "disable"})
    assert not plugin.enabled()
    with pytest.raises(ValueError, match="白模预演未启用"):
        plugin.implementation("runner", source="little_crew.runtime.workflow_engines.previs")
