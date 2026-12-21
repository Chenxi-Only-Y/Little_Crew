"""Offline generation checks. Nothing here contacts a provider."""
from types import SimpleNamespace

import pytest

from little_crew.agent.messages import Shot, ShotList
from little_crew.runtime import engine_node_cache, generation_preview
from little_crew.runtime.engine_canvas import build_engine_plan, engine_workflow
from little_crew.runtime.generation_intent import ShotIntent, check_mentions
from little_crew.runtime.node_workflow_roles import RoleRun
from little_crew.runtime.workflow_engines.video import cloud_detail


def model(audio=False, maximum=15):
    return SimpleNamespace(model_id="doubao-seedance-2.0", display_name="fixture",
                           capability=SimpleNamespace(native_audio=audio, max_duration_s=maximum))


def shot():
    return {"shotId": "A", "durationSec": 4.5, "characters": ["林夏"], "shotSize": "medium", "lensMm": 65,
            "cameraMovement": "static", "direction": {"endState": "合上表盖", "beats": [
                {"startSec": 4, "endSec": 4.5, "action": "合上表盖", "sound": "咔哒",
                 "speaker": "林夏", "line": "时间已经不早了"}]}}


def detail(profile, policy="auto", images=(), video=False, direct=False):
    return cloud_detail(profile, {"audioPolicy": policy}, shot(), "雨夜站台", 4.5, (1280, 720), 24,
                        images, video, direct)


def test_fractional_timing_and_native_audio_policy():
    result = detail(model())
    assert result["stage"] == "文生视频" and "首帧" not in result["prompt"]
    assert "4–4.5 秒" in result["prompt"] and "至 5 秒保持" in result["prompt"]
    assert result["parameters"]["duration"] == 5 and result["seconds"] == 4.5
    assert "咔哒" not in result["prompt"] and "咔哒" in detail(model(True))["prompt"]
    assert "咔哒" not in detail(model(True), "silent")["prompt"]
    assert any("台词" in s for s in result["warnings"])
    with pytest.raises(ValueError, match="原生音频"):
        detail(model(), "native")
    with pytest.raises(ValueError, match="整秒"):
        detail(model(maximum=4.8))


def test_bindings_follow_provider_inputs():
    assert "起始帧" in detail(model(), images=("上传",))["prompt"]
    assert "图片 1：人物" in detail(model(), images=("人物",), direct=True)["prompt"]
    mixed = detail(model(), images=("人物", "道具"), video=True)
    assert "图片 2：道具" in mixed["prompt"] and "视频 1" in mixed["prompt"] and "首帧" not in mixed["prompt"]
    check_mentions("@图片1 @视频1", 1, True)
    for text in ("@图2", "@图片0", "＠视频1"):
        with pytest.raises(ValueError, match="未找到"):
            check_mentions(text, 1, False)


def test_optimizer_only_uses_selected_variant(monkeypatch):
    calls = []

    class Fake:
        configured = True

        def __init__(self, model_id):
            assert model_id == "fixture"

        def chat_json(self, prompt, *, system, what):
            calls.append(system)
            return {"variants": ["表演", "构图", "光影"] if "三个方向" in system else ["简明"]}

    monkeypatch.setattr("little_crew.agent.llm.LlmClient", Fake)
    params = {"promptModel": "fixture", "promptTemperature": .8, "promptEffort": "low", "promptMaxTokens": 1000}
    for strategy, expected in (("original", "原文"), ("smart", "简明"), ("faithful", "简明"), ("explore", "构图")):
        node = {"role": "camera_operator", "output": "shot.video",
                "params": dict(params, promptStrategy=strategy, promptVariant=2)}
        run = RoleRun(None, node, {}, None, None, None)
        result = run.creative_prompt("原文")
        assert result.startswith("原文") and result.endswith(expected)
        if strategy == "explore":
            assert "表演" not in result and len(run.creative_variants) == 3
    assert len(calls) == 3 and "精准还原" in calls[1]


def test_preview_and_dispatch_validation(monkeypatch):
    request = {"manual": True, "additions": [
        {"artifact": "shot.video", "id": "video", "position": {"x": 0, "y": 0}, "shotNumber": 1}]}
    key = "shot.video:manual-video"
    edit = {"videoModel": "registry-video:doubao-seedance-2.0", "sourceText": "站台",
            "promptStrategy": "explore", "promptVariant": 2, "audioPolicy": "silent"}
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": key, "edits": {key: edit}}
    monkeypatch.setattr(generation_preview, "registered_video_backend", lambda *a, **kw: (model(), None, []))
    preview = generation_preview.generation_preview(body)
    assert preview["parameters"]["audio"] == "静音" and "站台" in preview["prompt"]
    with pytest.raises(ValueError, match="确认"):
        engine_workflow(body)
    edit["promptVariant"] = 4
    with pytest.raises(ValueError, match="生成策略"):
        generation_preview.generation_preview(body)


def test_shot_cache_preserves_camera_and_excludes_diagnostics(tmp_path):
    raw = Shot(frm="a", to="b", scene_id="S", shot_id="A", lens_mm=65, lighting="backlit", transition="fade")
    listing = ShotList(frm="a", to="b", episode_id="E01", shots=(raw,), total_seconds=5)
    restored = engine_node_cache._restore("shot.list", listing.as_dict()).shots[0]
    assert (restored.lens_mm, restored.lighting, restored.transition) == (65, "backlit", "fade")
    assert "65mm" in ShotIntent(restored.as_dict(), 5, ()).still("画面")
    assert engine_node_cache.fingerprint({"kind": "x"}, tmp_path) == engine_node_cache.fingerprint(
        {"kind": "x", "generationDetails": [{"prompt": "附加信息"}]}, tmp_path)
