"""Editor decisions are scoped, independently reviewed and never mutate the source."""
import json

import pytest
from PIL import Image

from little_crew.runtime import engine_canvas, film_editor as editor, film_editor_board as board
from little_crew.runtime import film_editor_selection as lab, media_history, openfilm, openfilm_control
from little_crew.runtime import node_workflow_vision as vision


@pytest.fixture
def scene(tmp_path, monkeypatch):
    media, cache = tmp_path / "media", tmp_path / "cache"
    media.mkdir()
    folder = tmp_path / "Film-ab"
    assets = folder / "assets"
    assets.mkdir(parents=True)
    wf = dict(boardId="b", seriesKey="series")
    key = engine_canvas.workflow_board_identity(wf, "E01")
    node = dict(id="n1", output="shot.video")
    monkeypatch.setattr(engine_canvas, "engine_workflow",
                        lambda *a, **kw: (dict(episodeId="E01"), dict(nodes=[node])))
    for name, shot, review in (("a", "s1", "pass"), ("b", "s1", "pass"), ("c", "s2", "pass"),
                               ("d", "s1", "reject")):
        path = media / (name * 32 + ".mp4")
        path.write_bytes(name.encode())
        value = dict(video="/v1/workflow-media/" + path.name, shotId=shot, visualReview=dict(verdict=review))
        media_history.save(cache, media, key, node, dict(value=value, status="ready", type=node["output"]), "run")
    source = "a" * 32 + ".mp4"
    (assets / source).write_bytes(b"a")
    video = dict(id="video-0", time=[0, 3], at=0, src="assets/" + source)
    tracks = [dict(attrs=dict(title="视频"), clips=[video])]
    doc = dict(project=dict(path=str(folder)), rev="rev", value=dict(stage=dict(w=1280, h=720), tracks=tracks))
    monkeypatch.setattr(lab, "find_ffmpeg", lambda: "ff")
    monkeypatch.setattr(editor, "find_ffmpeg", lambda: "ff")
    monkeypatch.setattr(lab, "_probe", lambda *a, **kw: (3, True, False))
    monkeypatch.setattr(editor, "_probe", lab._probe)
    monkeypatch.setattr(editor, "_samples", lambda *a: [Image.new("RGB", (192, 108), "gray")] * 12)
    monkeypatch.setattr(editor, "_client", lambda model, role="film_editor": role)

    def command(action, **kw):
        body = dict(action=action, studio="studio", scope=json.dumps(["series", "b", "master"]),
                    workflow=wf, rev="rev")
        return openfilm_control.control({**body, **kw}, folder, lambda path: doc, None, media=media, cache=cache)
    return command, folder, media, doc


def vision_results(client, images, prompt, **kw):
    assert client == "film_editor" and "剧本正文" in prompt
    with Image.open(images[0]) as sheet:
        assert sheet.size == (1536, 216)
    return dict(takes=[dict(id="video-0/0", issue="deformation", role="action", evidence="第3帧手指形变", score=10),
                       dict(id="video-0/1", issue="none", role="action", evidence="第3帧动作完整", score=85)])


def test_same_shot_only_and_confirmed_vlm(scene, monkeypatch):
    cmd, folder, media, doc = scene
    inv = cmd("editor_inventory")
    assert inv["candidates"] == 2 and inv["calls"] == 1
    with pytest.raises(ValueError, match="画布"):
        cmd("editor_inventory", scope='["series","other","master"]')
    with pytest.raises(ValueError, match="确认"):
        cmd("editor_select", inventory=inv["token"], model="vlm", maxCalls=True, confirmModelUse=True)
    monkeypatch.setattr(vision, "inspect_images", vision_results)
    result = cmd("editor_select", inventory=inv["token"], model="vlm", maxCalls=1, confirmModelUse=True, script="剧本正文")
    shot = result["report"][0]
    assert shot["node"] == "n1" and shot["selected"] == "video-0/1" and shot["role"] == "动作推进"
    assert shot["versions"][0]["excluded"] and not shot["retake"]
    plan, = result["plans"]
    assert result["identical"]
    from little_crew.runtime.film_editor_conform import consume
    timeline, _, mix, imports = consume(folder, doc, plan["ticket"], with_mix=True)
    dest = folder / "copy"
    dest.mkdir()
    openfilm._film(dest, folder / "assets", timeline, mix, imports=imports, library=media)
    assert (dest / "assets" / ("b"*32 + ".mp4")).read_bytes() == b"b"
    assert (folder / "assets" / ("a"*32 + ".mp4")).read_bytes() == b"a"
    (media / ("b"*32 + ".mp4")).write_bytes(b"changed")
    second = folder / "second"
    second.mkdir()
    with pytest.raises(ValueError, match="入选版本"):
        openfilm._film(second, folder / "assets", timeline, mix, imports=imports, library=media)
    with pytest.raises(ValueError, match="候选"):
        cmd("editor_select", inventory=inv["token"])


def test_black_retake_and_audio_protection(scene, monkeypatch):
    cmd = scene[0]
    inv = cmd("editor_inventory")
    monkeypatch.setattr(lab, "_probe", lambda *a, **kw: (3, True, True))
    monkeypatch.setattr(editor, "_samples", lambda *a: [Image.new("RGB", (192, 108), "black")] * 8)
    result = cmd("editor_select", inventory=inv["token"])
    assert not result["plans"] and result["report"][0]["retake"]
    assert len(result["report"][0]["versions"]) == 1


def test_malformed_model_data_rejected(scene, monkeypatch):
    cmd = scene[0]
    inv = cmd("editor_inventory")
    monkeypatch.setattr(vision, "inspect_images", lambda *a, **kw: {"takes": []})
    with pytest.raises(ValueError, match="全部候选"):
        cmd("editor_select", inventory=inv["token"], model="vlm", confirmModelUse=True, maxCalls=1)


@pytest.mark.parametrize("action,audio,repair", [("trim", False, True), ("trim", True, False),
                                                 ("retake", False, False), ("keep", False, False)])
def test_board_reviews_rendered_job(scene, monkeypatch, action, audio, repair):
    cmd, folder, _, _ = scene
    record = dict(id="job", studio="studio", rev="rev", mode="preview", status="done", seconds=3, token="f"*32)
    export = folder.parent / ("export-" + record["token"])
    export.mkdir()
    (export / "preview.mp4").touch()
    record["previewDigest"] = lab.digest(export / "preview.mp4")
    folder.with_suffix(".job.json").write_text(json.dumps(record), "utf8")
    params = dict(job="job", model="board", maxCalls=1, confirmModelUse=True)
    monkeypatch.setattr(editor, "_probe", lambda *a, **kw: (3, True, audio))

    def inspect(role, images, prompt, **kw):
        assert role == "review_board"
        return dict(findings=[dict(id="video-0", action=action, reason="第1帧", head=.3 if action == "trim" else 0, tail=0)])

    monkeypatch.setattr(board, "inspect_images", inspect)
    with pytest.raises(ValueError, match="预览"):
        cmd("editor_verdict", **{**params, "job": "wrong"})
    with pytest.raises(ValueError, match="确认"):
        cmd("editor_verdict", **{**params, "confirmModelUse": False})
    result = cmd("editor_verdict", **params)
    (export / "preview.mp4").write_bytes(b"changed")
    with pytest.raises(ValueError, match="预览文件已变化"):
        cmd("editor_verdict", **params)
    assert result["source"] == "review_board" and bool(result["repair"]) == repair
    if repair:
        ticket = result["repair"]["ticket"]
        assert cmd("editor_copy", ticket=ticket)["clips"][0]["start"] == .3
        with pytest.raises(ValueError, match="过期"):
            cmd("editor_copy", ticket=ticket)


def test_real_workflow_excludes_user_rejected_versions(tmp_path):
    from little_crew.runtime import generation_quality
    request = dict(script="[场1] 站台\n@林夏 等车。", shotCount=2, episodeId="E01")
    plan = engine_canvas.build_engine_plan(request)
    wf = dict(plan=request, confirmedHash=plan["hash"], boardId="board")
    _, graph = engine_canvas.engine_workflow(wf, validate_dispatch=False)
    node = next(n for n in graph["nodes"] if n["output"] == "shot.video")
    key = engine_canvas.workflow_board_identity(wf, "E01")
    media = tmp_path / "media"
    media.mkdir()
    path = media / ("e"*32 + ".mp4")
    path.write_bytes(b"clip")
    value = dict(video="/v1/workflow-media/" + path.name, shotId=node.get("shotIdentity", {}).get("id", "s1"),
                 generationDetails=[dict(stage="文生视频", model="fixture")])
    rev = media_history.save(tmp_path, media, key, node, dict(value=value, status="ready", type="shot.video"), "r1")
    generation_quality.feedback(tmp_path, media, None, key, node, rev, "poor", [])
    indexed = lab._history(dict(scope='[null,"board","master"]', workflow=wf), tmp_path, {path.name})
    group = lab._group({}, path, indexed[path.name], tmp_path, media)
    assert group["node"] == node["id"] and group["takes"][0]["blocked"]


def test_distinct_ab_tickets_preserve_source(scene, monkeypatch):
    cmd, _, _, doc = scene
    inv = cmd("editor_inventory")
    monkeypatch.setattr(editor, "_samples", lambda *a:
                        [Image.new("RGB", (192, 108), "gray")] * 4 + [Image.new("RGB", (192, 108), (n, n, n)) for n in range(255, 195, -10)])
    result = cmd("editor_select", inventory=inv["token"])
    a, b = result["plans"]
    assert a["after"] > b["after"] and not result["identical"]
    left, right = (cmd("editor_copy", ticket=p["ticket"])["clips"][0] for p in (a, b))
    assert left["start"] < right["start"]
    assert doc["value"]["tracks"][0]["clips"][0]["time"] == [0, 3]
