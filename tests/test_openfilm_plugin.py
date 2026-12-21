"""OpenFilm editing is opt-in even when a compatible app is installed."""
import base64
import hashlib

import pytest

from little_crew.agent.workbench_director import workflow_prompt, workflow_tools
from little_crew.runtime import director_canvas_view, jianying_plugin, openfilm_plugin as plugin
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow


@pytest.fixture
def studio(tmp_path, monkeypatch):
    # Both editors contribute to the shared catalog. Never inherit a user's enabled connector.
    monkeypatch.setattr(jianying_plugin, "home", lambda: tmp_path / "jianying")
    monkeypatch.setattr(plugin, "_home", lambda: tmp_path / "plugin")
    monkeypatch.setattr(plugin, "_identity", lambda: ("desktop", ["installed"]))
    return tmp_path


def test_other_editor_keeps_shared_products_without_activating_openfilm(studio, monkeypatch):
    monkeypatch.setattr(jianying_plugin, "enabled", lambda: True)
    assert "episode.master" in director_canvas_view.catalog()["products"]
    assert not plugin.enabled() and not plugin.editor_enabled()
    with pytest.raises(ValueError, match="OpenFilm"):
        with plugin.integration():
            pytest.fail("Jianying must not enable OpenFilm")


def test_discovery_does_not_activate(studio, monkeypatch):
    assert plugin.status()["available"] and not plugin.enabled()
    assert "episode.master" not in director_canvas_view.catalog()["products"]
    assert "handoff_editor" not in workflow_prompt(plugin.editor_enabled())
    assert all(t["function"]["name"] != "handoff_editor" for t in workflow_tools(plugin.editor_enabled()))
    with pytest.raises(ValueError, match="OpenFilm"):
        with plugin.integration():
            pytest.fail("disabled plugin loaded")
    plugin.configure({"action": "plugin_enable"})
    assert plugin.editor_enabled()
    with plugin.integration():
        with pytest.raises(ValueError, match="处理请求"):
            plugin.configure({"action": "plugin_disable"})
    monkeypatch.setattr(plugin, "_identity", lambda: ("cli", ["node", "other"]))
    assert not plugin.enabled()
    plugin.configure({"action": "plugin_enable"})
    assert plugin.enabled() and not plugin.editor_enabled()
    monkeypatch.setattr(plugin, "_identity", lambda: (None, []))
    assert not plugin.enabled()
    with pytest.raises(ValueError, match="未检测到"):
        plugin.configure({"action": "plugin_enable"})


def test_pin_and_reactivation(studio, monkeypatch):
    data = b"only the matching package"
    pin = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(plugin, "_pin", lambda: pin)
    assert plugin.status()["packageSha256"] == pin
    assert not plugin.status()["installed"]
    for wrong in ("bad!", "YmFk"):
        with pytest.raises(ValueError):
            plugin.configure(dict(action="plugin_enable", package=wrong))
    assert not plugin.enabled()
    plugin.configure(dict(action="plugin_enable", package=base64.b64encode(data).decode()))
    assert plugin.enabled()
    plugin.configure(dict(action="plugin_disable"))
    assert plugin.status()["installed"] and not plugin.enabled()
    assert plugin.configure(dict(action="plugin_enable"))["enabled"]
    plugin._package(pin).write_bytes(b"changed")
    assert not plugin.enabled()


def test_no_editing_without_plugin_legacy_or_new(studio):
    from little_crew.runtime.node_workflow import execute_node_workflow
    plan = {"manual": True, "additions": [{"artifact": "episode.master", "id": "m", "position": {"x": 0, "y": 0}}]}
    request = {"plan": plan, "confirmedHash": build_engine_plan(plan)["hash"]}
    _, workflow = engine_workflow(request, validate_dispatch=False)
    with pytest.raises(ValueError, match="OpenFilm"):
        engine_workflow(request)
    with pytest.raises(ValueError, match="OpenFilm"):
        execute_node_workflow(workflow)
    with pytest.raises(ValueError, match="OpenFilm"):
        plugin.require_action({"op": "ensure-master"})
    plugin.require_action({"op": "download-master"})


def test_default_plan_stops_at_shot_video(studio):
    from little_crew.runtime.director_brief import production_plan
    request, _, _, _, summary = production_plan(dict(format="短片", seconds=15, theme="小雨", style="", audience="",
                                                     preproduction=False), "E01")
    assert "镜头视频结束" in summary
    assert request["products"][-1] == "shot.video" and not request["voice"]
    plan = build_engine_plan({"episodeId": "E01", "script": "[场1] 公园\n@叶子 走上小路。"})
    artifacts = {node["artifact"] for node in plan["nodes"]}
    assert "shot.video" in artifacts and not artifacts & {"shot.voice", "episode.master", "review.verdict"}


def test_existing_canvas_only_executes_through_video(studio):
    plan = {"episodeId": "E01", "script": "[场1] 公园\n@叶子 走上小路。",
            "products": ["shot.video", "shot.voice", "review.precompose", "episode.master", "review.verdict"]}
    before = build_engine_plan(plan)
    body = {"plan": plan, "confirmedHash": before["hash"]}
    preview = {}
    saved, workflow = engine_workflow(body, preview=preview)
    assert saved == before and any(node["artifact"] == "episode.master" for node in saved["nodes"])
    active = {node["output"] for node in workflow["nodes"]}
    assert "shot.video" in active and not active & {"shot.voice", "review.precompose", "episode.master", "review.verdict"}
    assert all(key in preview["scope"] for key in [node["id"] for node in workflow["nodes"]])
    with pytest.raises(ValueError, match="OpenFilm"):
        engine_workflow({**body, "target": "episode.master:E01"})
    engine_workflow({**body, "onlyTargets": ["script.final:E01", "shot.list:E01"]})
