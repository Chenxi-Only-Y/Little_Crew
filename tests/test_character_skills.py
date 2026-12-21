"""Offline contracts for opt-in role packs. No provider calls."""
from types import SimpleNamespace

import pytest
from PIL import Image

from little_crew.compiler.exits import HttpImageCompiler
from little_crew.ir.image_request import image_request_ir
from little_crew.runtime import character_skills as skills, node_workflow_roles
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow import execute_node_workflow


def card(**fields):
    row = dict(name="林夏", age=25, appearance="25岁，灰蓝眼睛，白衬衫", gender="FEMALE", genre="modern romance",
               identity="A violin maker with a small mole on her cheek", iris="slate blue",
               skin="Warm olive complexion", face="HEART", contrast="CLEAR", profile="FRESH", uniform=False,
               styling=dict(hair="Black hair has lifted roots, a left part, long bangs and loose wisps near the ears.",
                            build="Her adult frame is tall and gently athletic with balanced shoulders.",
                            top="A white shirt fastened at the neck sits beneath a cropped jacket worn open.",
                            silhouette="Straight trousers with narrow cuffs create a long line.",
                            palette="Deep blue brushed wool contrasts with the soft ivory silk.",
                            shoes="Black leather ankle boots have a low heel.", accessory="One silver brooch."))
    return {**row, **fields}


@pytest.mark.parametrize("mode", ["clean", "dream"])
@pytest.mark.parametrize("gender", ["FEMALE", "MALE", "MALE_EA", "MALE_WESTERN"])
@pytest.mark.parametrize("face", ["HEART", "EA_SHARP", [1, 4, 3, 2]])
def test_complete_http_request(mode, gender, face):
    prompt = skills.compile_prompt(card(gender=gender, face=face), mode)
    compiled = HttpImageCompiler().compile(image_request_ir(dict(prompt=prompt, width=2048, height=1152)))
    assert compiled.ok and compiled.body["prompt"] == prompt and compiled.body["size"] == "2048x1152"
    b = skills._blocks()
    assert prompt.startswith(b["MEDIUM"]) and prompt.endswith(b["BACKLIGHT_GUARD"] if mode == "clean" else b["NEGATIVE"])
    assert (b["BACKLIGHT_GUARD"] in prompt) == (mode == "clean")
    assert b["OPTICS_" + mode.upper()] in prompt and b["WHITE_LIGHT_" + mode.upper()] in prompt
    assert "Warm olive complexion." in prompt and "cool white complexion" not in prompt
    assert "slate blue" in prompt and "25-year-old" in prompt
    assert 850 <= len(prompt.split()) <= 1100 and "STYLING" not in prompt


def test_cast_separation():
    one = card(face=[1, 2, 3, 4])
    with pytest.raises(ValueError, match="骨相"):
        skills.check_batch([one, card(face=[1, 2, 1, 2], iris="brown")])
    two = card(face=[1, 1, 1, 1], profile="COOL", contrast="RICH")
    with pytest.raises(ValueError, match="造型"):
        skills.check_batch([one, two])
    skills.check_batch([{**one, "uniform": True}, {**two, "uniform": True}])
    two["styling"].update(top="A high collared closed navy coat with wide raglan sleeves.",
                          silhouette="A long skirt flares below the waist in broad pleats.")
    skills.check_batch([one, two])


@pytest.mark.parametrize("bad", [dict(age=17), dict(iris="瞳色"), dict(genre="BEGIN"), dict(skin="[skin]"),
                                  dict(face=[0, 2, 3, 4]), dict(styling={}), dict(identity="film " * 500)])
def test_malformed_cards(bad):
    with pytest.raises(ValueError):
        skills.compile_prompt(card(**bad), "clean")


def test_identity_is_opt_in():
    with pytest.raises(ValueError, match="绑定"):
        skills.compile_prompt(card(), "clean", identity=True)
    assert "without copying" in skills.compile_prompt(card(), "clean", references=1)
    assert "Preserve the identity" in skills.compile_prompt(card(), "dream", references=1, identity=True)


def workflow(monkeypatch, row, mode="clean", brief="", image_edit=None):
    def client(role, settings):
        assert role == "character_designer" and settings["model"] == "test-llm"

        def reply(prompt):
            assert "林夏" in prompt and "styling" in prompt
            return {"designs": [row]}

        return SimpleNamespace(chat_json=reply)

    monkeypatch.setattr(node_workflow_roles, "workflow_role_client", client)
    monkeypatch.setattr("little_crew.runtime.role_overrides.model_choices",
                        lambda: [{"id": "test-llm", "configured": True}])
    request = {"script": "[场1] 站台\n@林夏 25岁，走进大厅。", "shotCount": 2,
               "products": ["character.sheet", "character.anchor_set"]}
    plan = build_engine_plan(request)
    sheet, anchor = [n["id"] for n in plan["nodes"] if n["artifact"].startswith("character.")]
    edits = {sheet: {"model": "test-llm", "characterSkill": mode}, anchor: image_edit or {}}
    if brief:
        edits[sheet]["prompt"] = brief
    _, body = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "confirmModelUse": True, "edits": edits})
    return body, sheet, anchor


@pytest.mark.parametrize("mode,brief,expected", [("clean", "", "clean"), ("dream", "", "dream"), ("dream", "不要背光", "clean")])
def test_design_to_image(tmp_path, monkeypatch, mode, brief, expected):
    body, sheet, anchor = workflow(monkeypatch, card(), mode, brief)
    fixture = tmp_path / "fixture.png"
    Image.new("RGB", (16, 9)).save(fixture)
    calls = []
    nodes = execute_node_workflow(body, media_root=tmp_path, render_image=lambda req: calls.append(req) or fixture)["nodes"]
    assert nodes[sheet]["status"] == "ready", nodes[sheet].get("error")
    assert nodes[anchor]["status"] == "ready", nodes[anchor].get("error")
    result = nodes[anchor]["value"]
    assert result["fourView"]["mode"] == expected and len(calls) == 1
    assert calls[0]["width"] == 2048 and calls[0]["height"] == 1152
    assert calls[0]["prompt"] == skills.compile_prompt(card(), expected) == result["generationDetails"][0]["prompt"]


@pytest.mark.parametrize("bad,reason", [("age", "年龄"), ("style", "英文描述"), ("clarify", "请先选")])
def test_bad_brief_never_reaches_provider(tmp_path, monkeypatch, bad, reason):
    row = card()
    if bad == "age":
        row["age"] = 26
    elif bad == "style":
        row["styling"]["top"] = "A red or blue shirt."
    body, sheet, _ = workflow(monkeypatch, row, brief="帅哥" if bad == "clarify" else "")
    result = execute_node_workflow(body, media_root=tmp_path, render_image=lambda _: pytest.fail("render"))["nodes"]
    assert reason in result[sheet]["error"]


def test_approved_candidate_reuses_but_optical_change_requires_identity(tmp_path, monkeypatch):
    from little_crew.runtime import series_characters

    series = tmp_path / "series"
    fixture = tmp_path / "fixture.png"
    Image.new("RGB", (16, 9)).save(fixture)
    calls = []
    assets = {}

    def run(mode):
        body, _, anchor = workflow(monkeypatch, card(), mode)
        result = execute_node_workflow(body, media_root=tmp_path, series_dir=series,
                                       series_assets=assets, cache_dir=tmp_path / "cache",
                                       render_image=lambda req: calls.append(req) or fixture)["nodes"][anchor]
        assert result["status"] == "ready", result.get("error")
        return result["value"]

    candidate = run("clean")
    assert len(calls) == 1
    saved = series_characters.save_asset(series, tmp_path, {**candidate, "episode": "E01"})
    assets[saved["id"]] = saved
    assert run("clean")["image"] == saved["image"]
    assert len(calls) == 1
    assert run("dream")["fourView"]["identity"]
    assert len(calls) == 2
    assert calls[-1]["requireReferenceImages"]
    assert calls[-1]["referenceImages"] == [saved["image"].split("/")[-1]]


@pytest.mark.parametrize("use", ["style", "identity"])
def test_uploaded_file_is_not_directly_adopted(tmp_path, monkeypatch, use):
    ref = "b" * 32 + ".png"
    Image.new("RGB", (16, 9)).save(tmp_path / ref)
    calls = []
    body, _, anchor = workflow(monkeypatch, card(), image_edit={
        "characterReferenceUse": use, "referenceImages": [ref], "adoptReference": False})
    result = execute_node_workflow(body, media_root=tmp_path,
                                   render_image=lambda req: calls.append(req) or tmp_path / ref)["nodes"][anchor]
    assert result["status"] == "ready", result.get("error")
    assert len(calls) == 1 and calls[0]["requireReferenceImages"]
    assert ("Preserve the identity" in calls[0]["prompt"]) == (use == "identity")


def test_four_view_blocks_downstream_until_registered(tmp_path, monkeypatch):
    from little_crew.runtime import series_characters

    body, _, anchor = workflow(monkeypatch, card())
    fixture = tmp_path / "fixture.png"
    Image.new("RGB", (16, 9)).save(fixture)
    downstream = "shot.image:manual-preview"
    body["nodes"].append({"id": downstream, "episodeId": "E01", "output": "shot.image",
                          "engine": "image", "role": "first_frame_designer", "freeCreation": True,
                          "sourceText": "站台", "params": {}})
    body["edges"].append({"from": anchor, "to": downstream, "label": "character.anchor_set"})
    calls = []

    def run(assets):
        return execute_node_workflow(body, media_root=tmp_path, cache_dir=tmp_path / "cache",
                                     series_assets=assets, render_image=lambda req: calls.append(req) or fixture)["nodes"]

    nodes = run({})
    assert len(calls) == 1 and "登记" in nodes[downstream]["error"]
    saved = series_characters.save_asset(tmp_path / "series", tmp_path, {**nodes[anchor]["value"], "episode": "E01"})
    nodes = run({saved["id"]: saved})
    assert len(calls) == 2 and nodes[downstream]["status"] == "ready", nodes[downstream].get("error")
