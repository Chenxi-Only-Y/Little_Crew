"""Offline acceptance of scoped return routes and optional cut references."""
from copy import deepcopy
from shutil import which

from PIL import Image
import pytest

from little_crew.runtime import crew_handoff, node_workflow_media as media
from little_crew.runtime.shot_execution import storyboard
from test_shot_execution import bench_cut
from test_video_strategy import expand, profile, scene


def describe(product, role, value, sources=(), **options):
    node = dict(id="made", output=product, role=role, **options)
    records = {s["id"]: dict(status="ready", value=s["value"]) for s in sources}
    return crew_handoff.describe(node, dict(status="ready", value=value), sources, records, {"made": "v"},
                                 {}, "run", goal=dict(productionSeconds=8, productionShotTarget=2))


def test_coordination_is_scoped_and_preserves_dialogue():
    script = dict(scenes=[dict(id="S", text="等车", dialogue=[dict(line="等" * 60)])])
    plan = dict(scenes=[dict(sceneId="S", sceneSeconds=10, shotBudget=3)], totalShotBudget=3)
    sources = [dict(id="final", role="screenwriter", output="script.final", value=script),
               dict(id="plan", role="producer", output="episode.plan", value=plan)]
    a, b = bench_cut()
    b["direction"]["startContact"] = []
    listing = dict(shots=[a, b])
    original = deepcopy((sources, listing))
    routes = describe("shot.list", "storyboard_artist", listing, sources)["coordination"]
    assert [(r["code"], r["nodeId"]) for r in routes[:4]] == [
        ("quota", "made"), ("runtime", "made"), ("speech", "final"), ("continuity", "made")]
    assert routes[3]["reviewer"] == "场记" and routes[3]["shotId"] == "2"
    assert routes[2]["name"] == "编剧" and not routes[2]["needsDecision"]
    assert routes[0]["needsDecision"] and (sources, listing) == original
    assert describe("script.final", "screenwriter", script)["coordination"][0]["code"] == "speech"
    assert describe("episode.plan", "producer", plan)["coordination"][0]["needsDecision"]
    assert "coordination" not in describe("shot.list", "storyboard_artist", listing, sources, textRevision="pin")
    duplicate = [*sources, {**sources[0], "id": "other"}]
    assert all(r["nodeId"] == "made" for r in describe("shot.list", "storyboard_artist", listing, duplicate)["coordination"])


def test_audio_is_measured_separately_from_script():
    track = dict(lineRanges=[dict(start=1, end=9)])
    item, = describe("shot.voice", "dialogue_editor", track)["coordination"]
    assert item["code"] == "audio" and item["nodeId"] == "made"
    assert "coordination" not in describe("shot.voice", "dialogue_editor", track, referenceAudio="import")


@pytest.mark.parametrize("change", ["reverse", "reset", "lens", "actor", "conflict", "jump", "scene", "time"])
def test_cut_reference_breaks(change):
    a, b = bench_cut()
    cut = storyboard([a, b])[1]["cut"]
    assert cut["tailCompatible"] and "站位" in cut["inherited"] and "接触" in cut["inherited"]
    if change in ("reverse", "reset"):
        b["direction"]["stage"]["axis"] = change
    elif change == "lens":
        b["lensMm"] = 90
    elif change == "actor":
        b["characters"] = ["许禾"]
    elif change == "conflict":
        b["direction"]["startContact"] = []
    elif change == "jump":
        a["transition"] = "jump_cut"
    elif change == "scene":
        b["sceneId"] = "hotel"
    else:
        b["direction"]["continuesPrevious"] = False
    record = storyboard([a, b])[1]
    if change in ("jump", "scene", "time"):
        assert "cut" not in record and not record["opening"]
    else:
        assert not record["cut"]["tailCompatible"]
        if change == "conflict":
            assert record["cut"]["conflicts"]


def test_only_explicit_opening_support_and_hands_go_to_reference_checks():
    a, b = bench_cut()
    b["direction"]["beats"][0]["bodyPath"] = ["林澈", "embrace", "right", "seat", "tight"]
    b["direction"]["beats"][1]["bodyPath"] = ["林澈", "join", "left", "floor", "open"]
    b["direction"]["startHoldings"] = []
    checks = storyboard([a, b])[1]["cut"]["expected"]
    assert checks == {"林澈": {"support": "seat", "hand": "empty"}, "许禾": {"hand": "empty"}}


@pytest.mark.requires_ffmpeg
def test_real_last_frame_and_reuse(tmp_path, profile):
    from little_crew.runtime.engine_canvas import engine_workflow

    ffmpeg = which("ffmpeg")
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    for index in range(12):
        Image.new("RGB", (64, 64), "red" if index < 11 else "blue").save(tmp_path / f"{index}.png")
    clip = "1" * 32 + ".mp4"
    media.ffmpeg_run(ffmpeg, ["-framerate", "6", "-i", str(tmp_path / "%d.png"), "-pix_fmt", "yuv420p",
                              "-c:v", "libx264", str(tmp_path / clip)])
    tail = media.video_tail(tmp_path, ffmpeg, "/v1/workflow-media/" + clip)
    assert media.video_tail(tmp_path, ffmpeg, clip) == tail
    assert media.video_tail(tmp_path, ffmpeg, "../" + clip) is None
    assert media.video_tail(tmp_path, ffmpeg, "2" * 32 + ".mp4") is None
    with Image.open(media.media_path(tmp_path, tail)) as image:
        assert image.getpixel((0, 0))[2] > 240
    body, clips, plan = expand(scene())
    target = clips[2]["id"]
    body["edits"] = {target: dict(referenceImages=[tail.rsplit("/", 1)[1]])}
    _, work = engine_workflow(body, validate_dispatch=False)
    assert any(e["to"] == target and e["label"] == "shot.image" for e in plan["edges"])
    assert [e["label"] for e in work["edges"] if e["to"] == target] == ["shot.list"]
    assert next(n for n in work["nodes"] if n["id"] == target)["referenceImages"] == body["edits"][target]["referenceImages"]


@pytest.mark.requires_ffmpeg
def test_two_local_clips_handoff_without_rerendering_the_first(tmp_path, monkeypatch):
    from dataclasses import replace
    from little_crew.runtime import engine_canvas, node_workflow_roles
    from little_crew.runtime.node_workflow import execute_node_workflow

    if not which("ffmpeg"):
        pytest.skip("FFmpeg unavailable")
    original = node_workflow_roles.ROLE_RUNNERS["storyboard_artist"]

    def board(run):
        listing = original(run)
        marks = bench_cut()
        return replace(listing, shots=tuple(replace(s, characters=tuple(mark["characters"]),
            direction=mark["direction"], duration_sec=4, shot_size="medium", action="sit",
            camera_angle="eye_level", lens_mm=50, special="", transition="cut", camera_movement="static")
            for s, mark in zip(listing.shots, marks, strict=True)))

    monkeypatch.setitem(node_workflow_roles.ROLE_RUNNERS, "storyboard_artist", board)
    picture = tmp_path / "source.png"
    Image.new("RGB", (128, 96), "teal").save(picture)
    runtime = dict(media_root=tmp_path / "media", cache_dir=tmp_path / "cache", render_image=lambda _: picture)
    request = dict(script="[场1] 长椅\n@林澈 等车。她看了一眼站牌。", episodeId="E11",
                   shotMode="storyboard", products=["shot.video"])
    plan = engine_canvas.build_engine_plan(request)

    def run(**args):
        _, graph = engine_canvas.engine_workflow(dict(plan=request, confirmedHash=plan["hash"], **args))
        return execute_node_workflow(graph, **runtime)["nodes"]

    listing = run()["shot.list:E11"]
    assert listing["status"] == "ready", listing
    expanded = engine_canvas.reconcile_storyboard(request, plan, listing)
    request, plan = expanded["request"], expanded["plan"]
    first, second = [n["id"] for n in plan["nodes"] if n["artifact"] == "shot.video"]
    one = run(target=first)
    assert one[first]["status"] == "ready", one[first]
    assert one["shot.list:E11"]["executionPlans"][1]["cut"]["tailCompatible"]
    frame = one[first]["tailFrame"].rsplit("/", 1)[1]
    runtime["render_image"] = lambda _: pytest.fail("the snapshot replaces the automatic first frame")
    two = run(target=second, edits={second: {"referenceImages": [frame]}})
    assert first not in two and two[second]["status"] == "ready", two[second]
    assert two[second]["value"]["video"] != one[first]["value"]["video"]
