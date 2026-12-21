"""Replay of first-stage regressions without a provider, uploaded files or secrets."""
from copy import deepcopy

import pytest

from little_crew.agent.roles.character_designer import CharacterDesignerRules
from little_crew.runtime import (director_creation, director_followup, director_harness, engine_canvas,
                                 frame_finish, generation_quality, series_assets, visual_comparison)
from little_crew.runtime.workflow_engines.text import check_action

BRIEF = "成年女孩苏晴，黑色齐耳短发、红色长袖外套、米色长裤，傍晚在蓝桥码头看远处，双手始终自然垂下。"


def test_shared_appearance_overrides_generated_details_only_for_its_owner():
    values = []
    for episode in ("E01", "E02"):
        source = {"scenes": [{"characters": ["苏晴", "陆宁"], "text": f"{episode} 苏晴（银色长发）和陆宁（白色短发、黑色风衣）"}]}
        library = CharacterDesignerRules(seed="common", brief=BRIEF).design(source, episode_id=episode)
        sheet = library.by_name("苏晴")
        assert sheet.appearance.outfit == "红色长袖外套、米色长裤"
        assert "黑色齐耳短发" in sheet.prompt_fragment and "成年" in sheet.prompt_fragment
        assert not sheet.appearance.signature
        assert library.by_name("陆宁").appearance.outfit == "黑色风衣"
        values.append(sheet.prompt_fragment)
    assert values[0] == values[1]


@pytest.mark.parametrize("title", ["成年女性修琴师", "成年女修琴师", "成年女子"])
def test_costume_layers_and_accessories_survive_job_title(title):
    shared = title + "许青，黑色低马尾、圆框眼镜、墨绿围裙、米白长袖衬衫。陆宁，黑色夹克。"
    scene = {"characters": ["许青", "陆宁"], "text": "许青和陆宁站在桌边。"}
    library = CharacterDesignerRules(seed="concert", brief=shared).design({"scenes": [scene]}, episode_id="E01")
    sheet = library.by_name("许青")
    assert sheet.appearance.age_band == "成年" and sheet.appearance.gender == "女性"
    assert all(part in sheet.prompt_fragment for part in ("圆框眼镜", "墨绿围裙", "米白长袖衬衫", "黑色低马尾"))
    assert "眼镜" not in library.by_name("陆宁").prompt_fragment


@pytest.mark.parametrize("episode", ["E01", "E02"])
def test_named_lighthouse_keeper_does_not_inherit_random_identity(episode):
    brief = "成年女守塔人林舟，黑色短发、黄色防水外套、蓝色围巾，左手拿白色明信片。"
    scene = {"characters": ["林舟", "齐明"], "text": "林舟看着收音机。齐明，白色风衣。"}
    library = CharacterDesignerRules(seed="05aa324a991c1618", brief=brief).design({"scenes": [scene]}, episode_id=episode)
    look = library.by_name("林舟").appearance
    assert (look.gender, look.age_band, look.hair_color, look.hair_style) == ("女性", "成年", "黑色", "短发")
    assert (look.outfit, look.outfit_accent) == ("黄色防水外套", "蓝色围巾")
    assert "围巾" not in library.by_name("齐明").prompt_fragment


def test_automatic_reference_respects_corrected_identity_and_preserves_history(tmp_path):
    from little_crew.runtime.series_continuity import reference_key, resolve
    product = "character.anchor_set"
    key = reference_key(product, "林舟")
    catalog = {}
    for i, gender in enumerate(["男性", "女性"]):
        name = str(i)*32 + ".png"
        (tmp_path / name).write_bytes(b"test")
        value = dict(image="/v1/workflow-media/"+name, sheet=dict(appearance=dict(gender=gender)))
        catalog[name] = dict(id=name, episode="E01", createdAt=i, kind="image", type=product,
                             continuityValue=value, continuity=key)
        result = resolve(tmp_path, tmp_path, product, key, catalog=catalog, brief="成年女守塔人林舟，黄色防水外套。")
        if i:
            assert result["value"] == value
        else:
            assert result is None
    assert len(catalog) == 2
    assert resolve(tmp_path, tmp_path, product, key, catalog=catalog)["value"]["sheet"]["appearance"]["gender"] == "男性"


def test_negated_accessory_does_not_become_a_character_feature():
    from little_crew.agent.roles.character_designer import explicit_appearance
    features = explicit_appearance("齐明", "成年男摄影师齐明，蓝色夹克，不戴圆框眼镜。")
    assert features["gender"] == "男性" and features["outfit"] == "蓝色夹克"
    assert not features["signature"]


def test_action_check_avoids_ambiguous_attribution():
    with pytest.raises(ValueError, match="动作与简报冲突"):
        check_action(BRIEF, "她抬起右手朝船的方向用力挥了一下", 1)
    check_action(BRIEF, "她没有抬起右手", 1)
    check_action(BRIEF, "另一人举起右手", 2)


def test_dynamic_edits_must_match_exactly():
    cloud = "registry-image:fixture"
    old = {"nodes": [{"id": "loc", "artifact": "scene.image"}, {"id": "frame", "artifact": "shot.image"}]}
    edits = {"loc": {"imageService": cloud}, "frame": {"imageService": cloud, "vision": True,
                                                        "visionModel": "audit", "prompt": "old"}}
    before = deepcopy(edits)
    plan = {"hash": "next", "nodes": [*old["nodes"], *[{"id": kind, "artifact": kind}
            for kind in ["character.anchor_set", "prop.image", "shot.image", "shot.video"]]]}
    expected = engine_canvas.expanded_edits({}, plan, old, edits)
    assert expected == {"character.anchor_set": {"imageService": cloud}, "prop.image": {"imageService": cloud},
                        "shot.image": {"imageService": cloud, "vision": True, "visionModel": "audit"}}
    assert before == edits
    detail = {"nextPlanHash": "next", "inheritedEdits": expected}
    actual = {"edits": {**edits, **expected}}
    assert director_followup.expected_canvas({"edits": edits}, actual, plan, detail)
    actual["edits"].pop("loc")
    assert not director_followup.expected_canvas({"edits": edits}, actual, plan, detail)
    edits["frame"]["imageService"] = "registry-image:other"
    assert "imageService" not in engine_canvas.expanded_edits({}, plan, old, edits)["shot.image"]


def test_bad_adoption_rejected_before_mutation():
    node = {"artifact": "shot.image", "id": "frame"}
    edits = {"frame": {"prompt": "original"}}
    before = deepcopy(edits)
    for bad in ("https://example.invalid/photo.png", "/v1/workflow-media/a.png", 1, True):
        with pytest.raises(ValueError):
            director_harness._patch_edit(edits, node, {"prompt": "bad", "adoptReference": bad})
        assert edits == before


def test_only_live_character_archives_are_bindable(tmp_path, monkeypatch):
    key = "f" * 64
    item = {"kind": "image", "type": "character.anchor_set", "title": "苏晴", "url": "ref.png",
            "continuityValue": {"sheet": {"name": "苏晴"}}}
    monkeypatch.setattr(series_assets.series_bible, "load", lambda *a, **k: {"assets": {key: item}})
    assert series_assets.archived_characters(tmp_path, [key])[key]["preferred"] is False
    with pytest.raises(ValueError):
        series_assets.archived_characters(tmp_path, ["0" * 64])
    for patch in ({"removed": True}, {"type": "scene.image"}, {"continuityValue": {}}):
        before = deepcopy(item)
        item.update(patch)
        with pytest.raises(ValueError):
            series_assets.archived_characters(tmp_path, [key])
        item.clear()
        item.update(before)


def test_only_a_selected_reframe_releases_composition():
    report = {"verdict": "revise", "model": "fixture", "samples": ["frame"], "findings": [
        {"category": "action", "sample": "frame", "problem": "远景违背镜头", "severity": "major",
         "suggestion": "改为苏晴面部特写，摄影机低于人物仰拍。"},
        {"category": "prop", "sample": "frame", "problem": "钥匙错位", "severity": "major",
         "suggestion": "保持构图，调整钥匙。"}]}
    source = {"value": {"visualReview": report}}
    for index, expected in [(0, True), (1, False), ("all", True)]:
        finding = generation_quality.selected_finding(source, {"report": "visualReview", "index": index})
        assert frame_finish.reframe_requested(source, finding) is expected
    lock = {"identity": "same", "composition": "changed"}
    repair = {**report, "preservation": lock, "findings": report["findings"][1:]}
    assert visual_comparison._score(repair) is None
    lock["reframe"] = True
    assert visual_comparison._score(repair) < visual_comparison._score(report)
    for key in ("identity", "composition"):
        assert visual_comparison._score({**repair, "preservation": {**lock, key: "unknown"}}) is None
    lock["identity"] = "changed"
    assert visual_comparison._score(repair) is None


def test_series_count():
    assert director_creation.episode_count("将《归灯》分成两集") == 2
    assert director_creation.episode_count("制作第二集") is None


def test_season_size_does_not_widen_an_explicit_episode_request():
    text = "每章一集共 12 集，先搭第 1 集，之后再逐集加"
    assert director_creation.episode_count(text) == 12
    assert director_creation.single_episode_target(text) == 1
    assert director_creation.single_episode_target("共十二集，本轮只编排第十一集") == 11
    for request in ("制作12集", "第1集开场，分成两集", "共12集，先做第1集和第2集", "先做第1集至3集"):
        assert director_creation.single_episode_target(request) is None
    with pytest.raises(ValueError, match="只要求一集"):
        director_creation.propose_creation(None, {}, {}, {"output": "series", "prompt": "夜航",
            "episodes": ["出发", "归来"]}, targets=set(), attachments=[], user_message=text)


def test_explicit_chapter_selection_preserves_unscoped_material():
    text = "一章一集，共三集，这次只做第二集"
    source = [{"kind": "text", "text": "目录第1章一。第2章二。第3章三。"}]
    assert director_creation.episode_references(text, source)[0]["text"] == "第2章二。"
    assert director_creation.episode_references("编排三集", source) == source
    assert director_creation.episode_references(text, source * 2) == source * 2
    assert director_creation.episode_references(text.replace("三集", "四集"), source) == source
    incomplete = [{"kind": "text", "text": "第1章一。第3章三。"}]
    assert director_creation.episode_references(text, incomplete) == incomplete


def test_explicit_cloud_routes(monkeypatch):
    models = director_creation.canvas_models
    monkeypatch.setattr(models, "image_model_choices", lambda: [{"id": "registry-image:art", "configured": True}])
    monkeypatch.setattr(models, "canvas_vision_choices", lambda: {"verdict": [{"id": "audit", "configured": True}]})
    result = director_creation.frame_defaults({}, "出图用registry-image:art，首帧用audit抽检")
    assert result == {"imageService": "registry-image:art", "visionModel": "audit"}
    with pytest.raises(ValueError):
        director_creation.frame_defaults({}, "用 registry-image:unknown")


def test_director_review_opt_in_and_model_selection(monkeypatch):
    monkeypatch.setattr(director_creation.canvas_models, "canvas_vision_choices", lambda: {"verdict": [
        {"id": mid, "configured": True} for mid in ("deepseek-flash", "mimo-v2.6-flash")]})
    select = director_creation.frame_defaults
    assert select({"visionModel": "deepseek-flash"}, "开启首帧视觉抽检") == {"visionModel": "deepseek-flash"}
    assert select({}, "如何开启首帧视觉抽检？") == {}
    assert select({}, "审片换deepseek-flash") == {"visionModel": "deepseek-flash"}
    assert select({}, "开启审片，用 mimo-v2.6-flash") == {"visionModel": "mimo-v2.6-flash"}
    assert select({}, "不要开启审片") == {}
    assert select({}, "做两镜首帧") == {}


def test_episode_opening_respects_previous_transition():
    from little_crew.runtime.workflow_engines.text import check_opening
    arc = {"previous": "她远望海面，远处渔船亮起一盏灯"}
    before = "风将海面吹暗。苏晴站在岸边。远处海面，一艘渔船缓缓靠近，船上没有灯。"
    with pytest.raises(ValueError, match="跨集状态冲突"):
        check_opening(arc, before, "苏晴微笑")
    check_opening(arc, before, "闪回")
    check_opening(arc, "渔船灯光倒映水面，码头上没有路灯。", "苏晴微笑")
    check_opening(arc, "远处渔船灯火可见。另一艘渔船没有灯。", "")
    with pytest.raises(ValueError, match="跨集状态冲突"):
        check_opening({"previous":"铁门已经打开"}, "铁门依然紧闭。", "")


def test_series_light_defers_to_reference_and_preserves_explicit_changes():
    from types import SimpleNamespace
    from little_crew.agent.messages import Shot, ShotList
    from little_crew.runtime.workflow_engines.text import _scene_light
    listing = ShotList(frm="storyboard_artist", to="*", shots=(
        Shot(frm="storyboard_artist", to="cinematographer", lighting="front", color_preset="warm_gold"),
        Shot(frm="storyboard_artist", to="cinematographer", lighting="backlit", color_preset="cool_cyan")))
    run = SimpleNamespace(node={}, payload={})
    assert _scene_light(listing, run) is listing
    run.node.update(matchSceneLight=True)
    assert all(not x.lighting and not x.color_preset for x in _scene_light(listing, run).shots)
    run.node.update(visualBible={"lighting":"front","colorPreset":"neutral"})
    assert all((x.lighting, x.color_preset) == ("front", "neutral") for x in _scene_light(listing, run).shots)
    run.node.update(episodeTheme="日转夜")
    assert _scene_light(listing, run) is listing
    run.node.update(episodeTheme="")
    run.payload["lighting.plan"] = {"scenes":[{"sceneId":"S01"}]}
    assert _scene_light(listing, run) is listing
