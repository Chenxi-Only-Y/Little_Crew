"""Offline acceptance tests for the asset controls shared by multiple episodes."""
import base64
import json
import subprocess
import wave
from uuid import uuid4

import pytest
from PIL import Image

from little_crew.api.server import ApiServer
from little_crew.runtime import series_profiles
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.node_workflow import execute_node_workflow
from little_crew.runtime.video import find_ffmpeg


@pytest.fixture
def local(tmp_path, monkeypatch):
    monkeypatch.setenv("LITTLE_CREW_RUNS_DIR", str(tmp_path / "runs"))
    monkeypatch.setenv("LITTLE_CREW_OUT_ROOT", str(tmp_path))
    monkeypatch.setenv("LITTLE_CREW_SERIES_ROOT", str(tmp_path))
    return ApiServer()


def manual(product, edit, **extra):
    request = {"manual": True, "additions": [
        {"artifact": product, "id": "abc", "position": {"x": 0, "y": 0},
         **({"shotNumber": 1} if product in ("shot.image", "shot.video") else {})},
    ]}
    target = product + ":manual-abc"
    _, workflow = engine_workflow({"plan": request, "confirmedHash": build_engine_plan(request)["hash"],
                                   "target": target, "edits": {target: edit}, **extra})
    return workflow, target


def test_profile_revisions_and_scope(local):
    key = str(uuid4())
    url = "/v1/series-assets"

    def persist(values):
        return local.route("POST", url, {"seriesKey": key, "saveProfile":
                           {"name": "站台", "kind": "style", "values": values}})

    assert persist({"stylePreset": "not-valid"})[0] == 400
    assert persist({"stylePreset": "hk_film", "endpoint": "bad"})[0] == 400
    first = persist({"stylePreset": "hk_film"})[1]["profile"]
    assert persist({"stylePreset": "hk_film"})[1]["profile"] == first
    second = persist({"stylePreset": "oil_painting"})[1]["profile"]
    assert first["revision"] == 1 and second["revision"] == 2
    assert local.route("GET", url + "/" + key, {})[1]["profiles"] == [first, second]
    assert not local.route("GET", url + "/" + str(uuid4()), {})[1].get("profiles")
    for product in ("shot.video", "scene.image", "prop.image", "character.anchor_set", "shot.image"):
        workflow, target = manual(product, {"styleBinding": first, "sourceText": "日落"})
        node = next(n for n in workflow["nodes"] if n["id"] == target)
        assert node["visualBible"] == first["values"]
    with pytest.raises(ValueError, match="系列版本"):
        manual("scene.image", {"styleBinding": {**first, "values": second["values"]}})


def test_two_speakers_keep_their_bound_versions(tmp_path, monkeypatch):
    def save(name, voice):
        return series_profiles.save(tmp_path, {"kind": "voice", "name": name,
                                               "values": {"voice": voice, "seed": 18, "instruction": "平静"}})

    a, b = save("林夏", "A"), save("小雨", "B")
    assert save("林夏", "A2")["revision"] == 2
    lines = []

    def synth(text, path, **options):
        lines.append((options["voice"], options["seed"], options["instruction"]))
        with wave.open(str(path), "wb") as audio:
            audio.setparams((1, 2, 8000, 0, "NONE", "not compressed"))
            audio.writeframes(b"\x00\x00" * 800)
        return {"ok": True}

    monkeypatch.setattr("little_crew.runtime.voice_track.synth_with_pauses", synth)
    edit = {"voiceBindings": [a, b], "voice": "C", "sourceText": "林夏：车来了。\n小雨：等我一下。\n老吴：慢点走。"}
    workflow, target = manual("shot.voice", edit)
    value = execute_node_workflow(workflow, media_root=tmp_path)["nodes"][target]
    assert value["status"] == "ready", value
    assert lines == [("A", 18, "平静"), ("B", 18, "平静"), ("C", None, "")]
    assert value["value"]["voiceVersions"] == {"林夏": 1, "小雨": 1}
    for patch in ({"voiceBindings": [b, b]}, {"voiceModel": "tts-http"}, {"voiceBindings": [dict(a, revision=3)]}):
        with pytest.raises(ValueError):
            manual("shot.voice", {**edit, **patch})


@pytest.mark.requires_ffmpeg
def test_motion_excerpt_keeps_original_and_rejects_foreign_series(local, tmp_path):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        pytest.skip("FFmpeg unavailable")
    path = tmp_path / "action.mp4"
    subprocess.run([ffmpeg, "-loglevel", "error", "-f", "lavfi", "-i", "testsrc2=s=96x54:r=10",
                    "-t", "4", str(path)], check=True, timeout=20)
    _, upload = local.route("POST", "/v1/workflow-videos",
                            {"video": base64.b64encode(path.read_bytes()).decode(), "timeline": True})
    series, url = str(uuid4()), "/v1/series-assets"
    body = {"seriesKey": series, "episode": "E01", "title": "转身"}
    _, item = local.route("POST", url, {**body, "media": upload["video"]})
    excerpt = {**body, "clipId": item["id"], "start": 1, "end": 2.5}
    for bad in ({"start": -1}, {"start": 2.5}, {"end": 15}, {"seriesKey": str(uuid4())}):
        assert local.route("POST", url, {**excerpt, **bad})[0] == 400
    code, clipped = local.route("POST", url, excerpt)
    assert code == 200, clipped
    action, original = local.route("GET", url + "/" + series, {})[1]["assets"]
    assert original["url"].endswith(upload["video"])
    assert action["sourceAssetId"] == original["id"] and action["url"] != original["url"]
    assert action["clip"]["seconds"] == pytest.approx(1.5, abs=.12)


def test_opt_in_checks_preserve_artifact_and_use_real_reference(tmp_path, monkeypatch):
    calls = []
    def picture(color):
        path = tmp_path / (uuid4().hex + ".png")
        Image.new("RGB", (48, 24), color).save(path)
        return path

    class FakeVision:
        configured = True

        def __init__(self, model):
            self.model = model

        def chat_image(self, prompt, first, *, additional_images, what, **_):
            calls.append(what)
            if what == "系列参考图一致性检查":
                assert len(additional_images) == 1 and first != additional_images[0][0]
                return json.dumps({"verdict": "revise", "findings": [
                    {"image": 1, "problem": "材质偏差", "suggestion": "还原金属反光"}]})
            return json.dumps({"observations": [{"image": 1, "details": "外壳呈红色"}], "optimizedPrompt": "保持外壳颜色"})

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", FakeVision)
    edit = {"referenceImages": [picture("red").name], "sourceText": "保持外壳颜色",
            "vision": True, "visionModel": "vlm-judge-cloud", "checkConsistency": True}
    with pytest.raises(ValueError, match="确认"):
        manual("prop.image", edit)
    for flag in (True, False):
        calls.clear()
        workflow, target = manual("prop.image", {**edit, "checkConsistency": flag}, confirmModelUse=True)
        result = execute_node_workflow(workflow, media_root=tmp_path, render_image=lambda _: picture("blue"),
                                       allow_vision=True)["nodes"][target]
        assert result["status"] == "ready", result
        assert result["value"]["image"]
        assert calls.count("系列参考图一致性检查") == int(flag)
        if flag:
            assert result["value"]["consistencyReview"]["verdict"] == "revise"


def test_season_does_not_export_raw_voice_settings(tmp_path):
    from little_crew.runtime.director_season import _profile_versions
    profile = series_profiles.save(tmp_path, {"kind": "voice", "name": "林夏",
                                             "values": {"voice": "private", "instruction": "轻柔"}})
    plan = {"nodes": [{"id": "a"}, {"id": "b"}]}
    result = _profile_versions(plan, {"a": {"voiceBindings": [profile]},
                                      "b": {"voiceBindings": [profile], "referenceAudio": "existing.wav"}})
    assert result == [{"kind": "voice", "name": "林夏", "revision": 1, "count": 1}]
    with pytest.raises(ValueError):
        _profile_versions(plan, {"a": {"voiceBindings": [None]}})


def test_review_without_baseline_preserves_output(tmp_path):
    from types import SimpleNamespace
    from little_crew.runtime.workflow_engines.image import review_generated_reference
    name = uuid4().hex + ".png"
    Image.new("RGB", (16, 16), "red").save(tmp_path / name)
    run = SimpleNamespace(vision=True, node={"visionModel": "offline"}, payload={}, directory=lambda: tmp_path,
                          reference_images=lambda: [])
    result = review_generated_reference(run, {"image": name})
    assert result["image"] == name
    assert result["consistencyReview"]["verdict"] == "unverified"
