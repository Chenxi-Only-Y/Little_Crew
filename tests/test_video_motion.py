"""Motion belongs to the shot. Switching inputs must not change the camera plan."""
from types import SimpleNamespace

import pytest

from little_crew.agent.shot_motion import motion_cue
from little_crew.ir.shot_lexicon import CAMERA_MOVES
from little_crew.runtime.workflow_engines.video import cloud_detail, prepare_shot


def video(move="rise", *, frame=False, direct=False, recipe="", override=None,
          end=5, cut=False, model="doubao-seedance-2.0-fast", **fields):
    spec = SimpleNamespace(model_id=model, display_name=model,
                           capability=SimpleNamespace(max_duration_s=10, native_audio=False))
    shot = dict(shotId="A", characters=["林夏"], description="黄昏站台", durationSec=5, shotSize="close",
                cameraMovement=move, cameraRecipe=recipe, cutOnAction=cut, **fields,
                direction=dict(startState="低头", endState="抬头", beats=[
                    dict(startSec=0, endSec=3, action="把信放回信封"),
                    dict(startSec=3, endSec=end, action="抬头望向远方")]))
    prepared, original = prepare_shot(dict(output="shot.video", sourceText="保留暖光",
                                          params=dict(prompt="风吹动发梢")), shot, override)
    return cloud_detail(spec, {}, prepared, original, 5, (1280, 720), 24,
                        ("站台",) if frame else (), False, direct, move if override else "")


@pytest.mark.parametrize("move", CAMERA_MOVES)
def test_single_primary_path(move):
    result = video(move)
    cue = result["compilation"]["motion"]
    assert cue["move"] == move and cue["path"] in result["prompt"]
    assert result["prompt"].count("主运镜：") == 1
    assert 0 <= cue["startSec"] < cue["endSec"] <= 5


def test_conflicting_recipe_never_reverses_previs():
    result = video("pull_out", recipe="ending_hold", override="dolly_in")
    assert result["warnings"] and result["compilation"]["decisions"]
    assert "定焦向前" in result["prompt"] and "pull_out" not in result["prompt"]
    assert "向后" not in result["prompt"] and "慢动作" not in result["prompt"]
    assert "锁定机位" in video("static", recipe="opening_establish")["prompt"]
    assert motion_cue({"cameraRecipe": "opening_establish"}, [], 5)["move"] == "pull_out"


def test_distinguish_focal_length_from_dolly_and_track_time():
    assert "透视不变" in video("zoom_in")["prompt"]
    assert "视差" in video("push_in")["prompt"]
    assert "0–3 秒稳住机位" in video()["prompt"]
    assert video(end=4)["compilation"]["motion"]["endSec"] == 4
    assert video(end=4, cut=True)["compilation"]["motion"]["endSec"] == 5
    assert "单一连续镜头" not in video("fast_cut")["prompt"]


@pytest.mark.parametrize("model", ["doubao-seedance-2.0-fast", "minimax-h3"])
def test_retain_user_notes_and_motion_when_switching_inputs(model):
    text, image = video(model=model), video(frame=True, model=model)
    assert text["compilation"]["motion"] == image["compilation"]["motion"]
    assert "黄昏站台" in text["prompt"] and "首帧" not in text["prompt"]
    assert "黄昏站台" not in image["prompt"] and "起始帧" in image["prompt"]
    for row in text, image:
        assert all(part in row["prompt"] for part in ("保留暖光", "风吹动发梢", "3–5 秒", "抬头望向远方"))
    assert "黄昏站台" in video(frame=True, direct=True, model=model)["prompt"]


def test_reference_image_is_not_a_start_frame():
    data = video(frame=True, model="magi-2")
    assert data["stage"] == "参考图生视频" and "起始帧" not in data["prompt"]
    assert "黄昏站台" in data["prompt"]


def test_close_hand_action_and_untimed_fallback():
    from little_crew.runtime.generation_intent import ShotIntent

    prop = dict(character="林夏", hand="left", prop="信纸", propId="letter")
    shot = dict(shotSize="close", shotId="A", durationSec=5, motionBrief="沿用首帧",
                direction=dict(startHoldings=[prop], endHoldings=[], startState="拿信", endState="放下"))
    text = ShotIntent(shot, 5, ()).video("窗边放下信纸", duration=5, audio=False)
    assert "给持物动作留出画内空间" in text and "面部占满画面" not in text
    image = ShotIntent(shot, 5, ("起始帧",), first_frame=True)
    assert "窗边放下信纸" in image.video("窗边放下信纸", duration=5, audio=False)


@pytest.mark.parametrize("error,expected", [
    ({"code": "video_generation_failed", "message": "可能涉及版权限制，已被内容安全策略拦截"}, "版权限制"),
    ({"code": "content_policy_violation"}, "内容安全"),
    ("insufficient_quota", "额度不足"),
    ({"message": "unused https://invalid.example/file?secret=123"}, "未完成（failed）"),
])
def test_failed_video_reason_is_safe_and_terminal(monkeypatch, error, expected):
    from little_crew.runtime import video_88api

    calls = []
    def query(origin, path, key):
        calls.append(path)
        return dict(status="failed", error=error, message="secret")

    monkeypatch.setattr(video_88api, "_wait", lambda seconds: None)
    monkeypatch.setattr(video_88api, "_json_request", query)
    with pytest.raises(video_88api._TaskFailed) as exc:
        video_88api._poll("", "", "existing")
    assert expected in str(exc.value) and "secret" not in str(exc.value)
    assert calls == ["/v1/videos/existing"]
