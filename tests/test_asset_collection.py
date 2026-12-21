"""Offline catalog, cross-episode adoption, and director review tests."""
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from PIL import Image

from little_crew.api.server import ApiServer
from little_crew.runtime import series_assets, series_bible, series_continuity
from little_crew.runtime.director_season import _asset_review
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow import execute_node_workflow


def picture(root, color):
    root.mkdir(exist_ok=True, parents=True)
    name = uuid4().hex + ".png"
    Image.new("RGB", (64, 32), color).save(root / name)
    return name


def test_library_import_versions_favorites_and_scope(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT", str(tmp_path))
    media = tmp_path / "_workflow_media"
    series = str(uuid4())
    api = ApiServer()
    url = "/v1/series-assets"

    def post(**fields):
        return api.route("POST", url, {"seriesKey": series, "episode": "E01", "title": "候车厅", **fields})

    def items():
        return api.route("GET", url + "/" + series, {})[1]["assets"]

    code, first = post(media=picture(media, "red"))
    assert code == 200 and first["revision"] == 1, first
    code, same = post(media=picture(media, "red"), episode="E02")
    assert same["duplicate"] and same["id"] == first["id"] and len(items()) == 1
    assert post(favoriteId=first["id"], favorite=True)[0] == 200
    assert post(renameId=first["id"], title="新名字")[0] == 200
    assert post(favoriteId=first["id"], favorite=1)[0] == 400
    assert post(media="../bad")[0] == 400
    assert post(media=picture(media, "white"), versionOf=first["id"], seriesKey=str(uuid4()))[0] == 400
    _, second = post(media=picture(media, "blue"), versionOf=first["id"], episode="E02")
    latest, original = items()
    assert original["favorite"] and original["title"] == "新名字"
    assert latest["familyId"] == original["familyId"] and latest["revision"] == 2
    assert "contentHash" not in latest
    assert post(removeId=second["id"])[0] == 200
    assert post(media=picture(media, "green"), versionOf=first["id"])[1]["revision"] == 3
    assert post(favoriteId=first["id"], favorite=False)[0] == 200
    assert not items()[-1].get("favorite")


def test_parallel_import_and_kind_validation(tmp_path):
    series, media = tmp_path / "series", tmp_path / "media"
    source = {"episode": "E01", "title": "列车", "media": picture(media, "red")}
    with ThreadPoolExecutor(2) as pool:
        added = list(pool.map(lambda body: series_assets.import_media(series, media, body),
                              [source, {**source, "media": picture(media, "red")}]))
    assert sorted(r["duplicate"] for r in added) == [False, True]
    assert added[0]["id"] == added[1]["id"]
    for suffix in ("mp4", "wav"):
        name = uuid4().hex + "." + suffix
        (media / name).write_bytes(b"fixture")
        other = {**source, "media": name}
        with pytest.raises(ValueError):
            series_assets.import_media(series, media, {**other, "versionOf": added[0]["id"]})
        series_assets.import_media(series, media, other)
    assert {a["kind"] for a in series_assets.list_assets(series, media)["assets"]} == {"image", "audio", "video"}


def test_manual_scene_overrides_pinned_picture_only_here(tmp_path):
    media, series = tmp_path / "media", tmp_path / "series"
    master, chosen = picture(media, "red"), picture(media, "blue")
    request = {"episodeId": "E02", "script": "[场1] 候车厅·雨夜\n@林夏 等车。",
               "sceneContinuity": True, "products": ["script.final", "scene.image"]}
    plan = build_engine_plan(request)
    scene = next(n for n in plan["nodes"] if n["artifact"] == "scene.image")
    target = scene["id"]
    key = scene["seriesReference"]
    series_assets.archive(series, media, "E01", [{"type": "scene.image", "title": "候车厅",
        "value": {"image": master}}], continuity={**key, "change": "白天"})
    check = _asset_review(series, media, plan, {})
    assert check[0]["mode"] == "reusable" and check[0]["source"] == "E01"
    edit = {target: {"adoptReference": True, "referenceImages": [chosen]}}
    assert _asset_review(series, media, plan, edit)[0]["mode"] == "selected"
    _, workflow = engine_workflow({"plan": request, "confirmedHash": plan["hash"], "edits": edit, "target": target})
    result = execute_node_workflow(workflow, media_root=media, series_dir=series,
                                   render_image=lambda _: pytest.fail("unexpected generation"))["nodes"][target]
    assert result["status"] == "ready", result
    assert result["value"]["image"].endswith(chosen)
    assert series_continuity.resolve(series, media, "scene.image", key)["value"]["image"].endswith(master)
    series_assets.archive(series, media, "E01", [{"type": "scene.image", "title": "候车厅", "value": {"image": master}}])
    only, = series_assets.list_assets(series, media)["assets"]
    series_assets.remove(series, only["id"])
    assert not series_assets.list_assets(series, media)["assets"]
    assert _asset_review(series, media, plan, {})[0]["mode"] == "unavailable"
    assert _asset_review(series, media, plan, edit)[0]["mode"] == "selected"
    (media / chosen).unlink()
    assert _asset_review(series, media, plan, edit)[0]["mode"] == "unavailable"


def test_legacy_versions_and_variants(tmp_path):
    series, media = tmp_path / "series", tmp_path / "media"
    product = "prop.image"
    key = series_continuity.reference_key(product, "车票")
    for change in ("完整", "撕开"):
        series_assets.archive(series, media, "E01", [{"title": "车票", "type": product,
                              "value": {"image": picture(media, "white")}}], continuity={**key, "change": change})
    def legacy(data):
        for item in data["assets"].values():
            item.pop("familyId")
            item.pop("revision")
    series_bible.locked_merge(series / "assets", legacy, strict=True)
    rows = series_assets.list_assets(series, media)["assets"]
    assert len({r["familyId"] for r in rows}) == 1 and {r["revision"] for r in rows} == {1, 2}
    plan = {"nodes": [{"id": "prop", "artifact": product, "title": "车票", "seriesReference": key}]}
    assert _asset_review(series, media, plan, {})[0]["mode"] == "variant"


def test_shared_library_is_opt_in_and_has_independent_catalogs(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT", str(tmp_path))
    api = ApiServer()
    a, b = str(uuid4()), str(uuid4())
    url = "/v1/series-assets"

    def post(series, **fields):
        return api.route("POST", url, {"seriesKey": series, "episode": "E05", **fields})

    def items(series, suffix=""):
        status, result = api.route("GET", url + "/" + series + suffix, {})
        assert status == 200, result
        return result["assets"]

    _, original = post(a, media=picture(tmp_path / "_workflow_media", "red"), title="车站")
    assert not items(b, "/shared") and not items(b)
    assert post(b, shareId=original["id"])[0] == 400
    for _ in range(3):
        status, shared = post(a, shareId=original["id"])
        assert status == 200 and not shared["duplicate"], shared
        assert post(a, shareId=original["id"])[1]["duplicate"]
        entry, = items(b, "/shared")
        assert entry["episode"] == "本机公共" and entry["title"] == "车站"
        assert post(b, takeId=shared["id"])[0] == 200
        assert post(a, removeSharedId=shared["id"])[0] == 200
        assert not items(b, "/shared")
        assert post(b, takeId=shared["id"])[0] == 400
        assert items(b)[0]["url"] == items(a)[0]["url"]
        assert len(items(b)) == 1


@pytest.mark.requires_ffmpeg
@pytest.mark.parametrize("kind", ["video", "audio"])
def test_library_preserves_eight_second_media(tmp_path, monkeypatch, kind):
    import base64
    import subprocess
    from little_crew.runtime.edit_timeline import _probe
    from little_crew.runtime.video import find_ffmpeg

    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT", str(tmp_path))
    video = kind == "video"
    source = tmp_path / ("source.mp4" if video else "source.wav")
    signal = "color=c=blue:s=96x54:r=5" if video else "sine=frequency=220"
    subprocess.run([ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", signal, "-t", "8", str(source)],
                   check=True, timeout=30)
    api = ApiServer()
    path = "/v1/workflow-videos" if video else "/v1/workflow-audio"
    status, upload = api.route("POST", path, {kind: base64.b64encode(source.read_bytes()).decode(), "timeline": True})
    assert status == 201, upload
    series = str(uuid4())
    status, item = api.route("POST", "/v1/series-assets", {"seriesKey": series, "episode": "E02",
                             "title": "素材", "media": upload[kind]})
    assert status == 200, item
    asset, = api.route("GET", "/v1/series-assets/" + series, {})[1]["assets"]
    assert asset["kind"] == kind
    file = tmp_path / "_workflow_media" / asset["url"].rsplit("/", 1)[-1]
    duration, *_ = _probe(ffmpeg, file, formats="mov,mp4,m4a,3gp,3g2,mj2" if video else "wav")
    assert duration == pytest.approx(8, abs=0.1)


def test_local_library_survives_workspace_backup(tmp_path):
    from little_crew.runtime.workspace_backup import restore_archive, write_archive

    out = tmp_path / "out"
    root = out / "_workflow_media"
    series = out / "frontend-series" / "demo"
    media = picture(root, "red")
    asset = series_assets.import_media(series, root, {"episode": "E01", "title": "红灯", "media": media})
    series_assets.transfer_media(series, root, {"shareId": asset["id"]})
    archive = tmp_path / "backup.zip"
    write_archive(archive, {"version": 1, "projects": [], "boards": {}}, outputs=out, state=out, series=out)
    restored = tmp_path / "restored"
    restore_archive(archive, restored)
    outputs = restored / "outputs"
    public, = series_assets.list_assets(outputs / "_local_library", outputs / "_workflow_media")["assets"]
    assert public["title"] == "红灯"
    assert (outputs / "_workflow_media" / media).read_bytes() == (root / media).read_bytes()
