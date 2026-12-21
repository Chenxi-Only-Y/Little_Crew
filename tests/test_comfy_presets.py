"""Regression checks for immutable presets and local per-shot composition."""
from types import SimpleNamespace

import pytest

from little_crew.api.server import ApiServer
from little_crew.runtime import comfy_jobs, comfy_plugin, comfy_workflows as wf, director_comfy
from little_crew.runtime.director_creation import _ask
from little_crew.runtime.frame_direction import compile_frame
from little_crew.runtime.frame_layout import draw
from little_crew.runtime.workflow_engines.image import _script_space
from test_comfy_plugin import local, board
from test_comfy_workflows import register


def variant(choice):
    return dict(action="preset", id=choice, name="远山", steps=12, cfg=1.5, seed=str(2**64 - 1),
                loras=[dict(lora_name="style.safetensors", strength_model=0, strength_clip=-.25)])


def test_long_preset_name_is_not_two_references():
    base = dict(title="晴天")
    edited = dict(title="晴天 · 副本")
    assert director_comfy._named([base, edited], "用晴天 · 副本做参考") == [edited]
    assert director_comfy._named([base, edited], "对比晴天与晴天 · 副本") == [edited, base]


def test_preset_is_a_new_pinned_graph(local):
    comfy_plugin.configure(local)
    api = ApiServer()
    url = "/v1/settings/comfy-workflows"
    choice = register()
    graph, slots, orig = wf.load(choice)
    code, item = api.route("POST", url, variant(choice))
    assert code == 200 and item["basedOn"] == choice != item["id"]
    assert wf.load(choice) == (graph, slots, orig)
    graph["4"]["inputs"].update(strength_model=0., strength_clip=-.25)
    graph["9"]["inputs"].update(steps=12, cfg=1.5, seed=2**64 - 1)
    assert wf.load(item["id"]) == (graph, slots, item)
    assert wf.manage(dict(variant(choice), name="同参另一名称")) == item
    assert wf.manage(dict(variant(choice), steps=8, cfg=1, seed="20261216", loras=orig["loras"])) == orig
    listing = api.route("GET", url, {})[1]
    assert len(listing["workflows"]) == 2 and not listing["preferredLayout"]
    assert not any(it.get("testPreset") for it in listing["workflows"])
    assert item["id"] in {it["id"] for it in comfy_plugin.choices()}
    actual = wf.parameters(item, {"comfyStrength": 42})
    assert actual["denoise"] == .58 and actual["seed"] == str(2**64 - 1)
    assert actual["LoRA 1 · style.safetensors"] == "0.0 / 文本 -0.25"


@pytest.mark.parametrize("change", [
    {"steps": 0}, {"steps": True}, {"steps": 101}, {"seed": 10}, {"seed": "-1"},
    {"seed": str(2**64)}, {"cfg": float("nan")}, {"cfg": False}, {"cfg": 101},
    {"id": "../file"}, {"json": "{}"}, {"model": "bad"}, {"name": "invalid/name"},
    {"loras": []}, {"loras": [dict(lora_name="another", strength_model=1, strength_clip=1)]},
    {"loras": [dict(lora_name="style.safetensors", strength_model=0)]},
    {"loras": [dict(lora_name="style.safetensors", strength_model=-11, strength_clip=1)]},
    {"loras": [dict(lora_name="style.safetensors", strength_model=True, strength_clip=0)]},
])
def test_invalid_preset_no_write(local, change):
    comfy_plugin.configure(local)
    choice = register()
    with pytest.raises(ValueError):
        wf.manage({**variant(choice), **change})
    assert [row["id"] for row in wf.catalog()] == [choice]


def test_layout_preference_is_opt_in_live_and_does_not_override_pins(local, board, monkeypatch):
    comfy_plugin.configure(local)
    a = register()
    b = wf.manage(variant(a))["id"]
    harness = board[0].director
    monkeypatch.setattr(harness, "_probe_service", lambda key: True)
    def choose(**kw):
        return director_comfy.choose(harness, {}, "用 Krea 2", 0, _ask, **kw)
    assert choose(layout=True)["kind"] == "clarification"
    checked = []
    monkeypatch.setattr(comfy_jobs, "probe", lambda key, mode: checked.append((key, mode)))
    wf.manage({"action": "preferLayout", "id": b})
    assert checked == [(b, "layout")]
    assert choose(layout=True)["id"] == b
    assert choose(layout=False)["kind"] == "clarification"
    assert director_comfy.choose(harness, {}, "继续", 0, _ask, layout=True, current=a)["id"] == a
    assert director_comfy.choose(harness, {"imageService": a}, "用 Krea 2", 0, _ask, layout=True)["id"] == a
    def offline(*_):
        raise ValueError("模型未安装")
    monkeypatch.setattr(comfy_jobs, "probe", offline)
    with pytest.raises(ValueError):
        wf.manage({"action": "preferLayout", "id": a})
    assert wf.layout_preference() == b
    monkeypatch.setattr(harness, "_probe_service", lambda _: False)
    assert choose(layout=True)["kind"] == "clarification"
    wf.manage({"action": "preferLayout", "id": ""})
    assert not wf.layout_preference()


def layout(description, start=""):
    shot = {"description": description, "characters": ["甲"], "shotSize": "medium_close",
            "direction": {"startState": start}}
    return compile_frame(shot, {"params": {"comfyInput": "layout"}})["layout"]


def test_only_opening_pose_drives_guide():
    down = layout("甲低头看信。随后抬起头。")
    up = layout("甲抬起头望向天空")
    tight = layout("甲握紧信封")
    spread = layout("甲展开信纸")
    assert down["pitch"] == "down" and up["pitch"] == "up"
    assert tight["hands"] == "chest" and spread["hands"] == "spread"
    assert len({draw(x, 1024, 576) for x in (down, up, tight, spread)}) == 4
    assert layout("甲抬头", "甲低头看信") == down
    assert layout("甲低头，随后抬起头") == down
    assert "pitch" not in layout("甲没有低头")
    assert "hands" not in layout("甲低头", "甲站在窗前")
    assert draw(down, 1024, 576) == draw(layout("甲低头"), 1024, 576)


def test_script_excerpt_not_a_set_description():
    shots = SimpleNamespace(shots=[SimpleNamespace(scene_id="s1", description="甲向门外走去")])
    assert _script_space(dict(sceneId="s1", space="甲向门外走去。乙随后跟上。"), shots)
    assert _script_space(dict(sceneId="s1", space="@甲 低头。甲向门外走去。"), shots)
    assert not _script_space(dict(sceneId="s1", space="木质长椅，浅色站台。"), shots)
    assert not _script_space(dict(sceneId="s2", space="甲向门外走去。"), shots)


def test_author_camera_slate_in_storyboard_and_actual_frame_summary():
    from little_crew.agent.roles.script_rules import StoryboardArtistRules
    from little_crew.runtime.generation_intent import ShotIntent
    body = "【全景，平视，35mm】林夏站在站台上。【近景，俯拍，85毫米】林夏低头看信。"
    draft = {"episodeId": "E01", "scenes": [{"id": "sc", "characters": ["林夏"], "text": body}]}
    result = StoryboardArtistRules()(runtime=None, envelope=SimpleNamespace(payload={
        "script.final": draft, "workflow.storyboardDriven": True, "workflow.storyboardPace": "fast"}))
    first, second = result.output["shot.list"].shots
    assert (first.shot_size, first.lens_mm, first.camera_angle) == ("full", 35, "eye_level")
    assert (second.shot_size, second.lens_mm, second.camera_angle) == ("medium_close", 85, "high_angle")
    assert second.description == "林夏低头看信"
    shot = second.as_dict()
    shot["frameDecision"] = compile_frame(shot, {"params": {"comfyInput": "layout"}})
    slate = ShotIntent(shot, 4, ()).summary()["shotSlate"]
    assert (slate["pitch"], slate["angle"], slate["framing"], slate["lens"]) == ("低头", "俯拍", "近景", 85)
    assert slate["opening"] == second.description


def test_author_camera_slate_never_infers_dialogue():
    from little_crew.agent.shot_direction import blocking_framing
    for text in ("甲说要 35mm 的胶卷", "【回忆】甲抬头", "【近景】"):
        assert blocking_framing(text, "medium") == ("medium", "eye_level", 50, text)
    for text in ("【仰拍，俯拍】甲抬头", "【301mm】甲说话。"):
        with pytest.raises(ValueError):
            blocking_framing(text, "medium")
    assert "pitch" not in compile_frame({"description": "甲低头看信", "characters": ["甲"], "shotSize": "medium"},
        {"params": {"comfyInput": "layout", "prompt": "不要低头"}})["layout"]
