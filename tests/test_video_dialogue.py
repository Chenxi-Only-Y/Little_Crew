"""Voice instructions and transport are independent of pre-existing registrations."""
import pytest

from little_crew.models.custom_providers import _model_spec, _provider_base
from little_crew.runtime import node_workflow_media, video_88api
from little_crew.runtime.workflow_engines.video import check_video_audio


@pytest.mark.parametrize("url,capability,expected", [
    ("https://api.88api.ai/v1", {}, True),
    ("https://us.88api.net", {"video_modes": ["video.i2v"]}, True),
    ("https://api.88api.ai", {"native_audio": False}, False),
    ("https://api.example.org/v1", {}, False),
])
def test_voice_default_depends_on_route(url, capability, expected):
    provider = _provider_base(dict(id="test", displayName="test", baseUrl=url, protocol="openai.chat",
                                   apiKeyEnv="FAKE_TOKEN", models=[
        dict(id="doubao-seedance-2.0", task="video.t2v", capability=capability)]))
    model = _model_spec(provider, provider["models"][0])
    assert model.capability.native_audio is expected


@pytest.mark.parametrize("silent", [False, True])
def test_audio_toggle_at_submission(tmp_path, monkeypatch, silent):
    calls = []
    def capture(origin, key, body, *args, **kwargs):
        calls.append(body)
        return "fixture"
    monkeypatch.setattr(video_88api, "_submit", capture)
    monkeypatch.setattr(video_88api, "retrieve_video", lambda *a, **kw: "mock")
    video_88api.render_video(tmp_path, "unused", origin="https://api.88api.ai", key="fake",
        model="doubao-seedance-2.0", prompt="镜头", seconds=4, size=(1280,720), fps=24,
        silent=silent, node_id="test")
    assert len(calls) == 1 and calls[0]["generate_audio"] is (not silent)
    assert "generate_audio" not in video_88api.request_body("magi-2", "", 5, 720,
                                                          image_count=0, generate_audio=True)


def test_silent_recovery_prefers_its_own_receipt(tmp_path, monkeypatch):
    receipts = []

    def capture(origin, key, body, images, video, pending, **kwargs):
        receipts.append(pending)
        pending.write_text("fixture", encoding="ascii")
        return "fixture"

    monkeypatch.setattr(video_88api, "_submit", capture)
    monkeypatch.setattr(video_88api, "retrieve_video", lambda *a, **kw: "mock")
    for silent in (True, False, True):
        video_88api.render_video(tmp_path, "unused", origin="https://api.88api.ai", key="fake",
            model="doubao-seedance-2.0", prompt="镜头", seconds=4, size=(1280, 720), fps=24,
            silent=silent, node_id="test", board="episode")
    assert receipts[0] == receipts[2] != receipts[1]


@pytest.mark.parametrize("present", [True, False])
def test_voice_track_is_evidence_not_a_transcript(tmp_path, monkeypatch, present):
    name = "b" * 32 + ".mp4"
    (tmp_path / name).touch()
    monkeypatch.setattr(node_workflow_media, "probe_media", lambda *a, **kw: (5, True, present))
    detail = dict(generateAudio=True, warnings=[])
    check_video_audio(detail, tmp_path, "/v1/workflow-media/" + name, "ffmpeg")
    assert detail["hasAudioTrack"] is present
    assert any("没有音轨" in line for line in detail["warnings"]) is (not present)
