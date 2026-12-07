from types import SimpleNamespace

from little_crew.models.spec import Capability
from little_crew.runtime.canvas_models import video_duration_range


def model(model_id: str, **capability) -> SimpleNamespace:
    return SimpleNamespace(model_id=model_id, capability=Capability(**capability))


def test_video_duration_range_prefers_model_limits_and_falls_back_to_platform():
    # 本机 H3：模型声明 4–10s
    assert video_duration_range(model("minimax-h3", min_duration_s=4.0, max_duration_s=10.0)) == (4.0, 10.0)
    # wan2.2：原生 121 帧 ≈ 5.04s
    assert video_duration_range(model("wan22-5b-ti2v", min_duration_s=4.0, max_duration_s=5.04)) == (4.0, 5.04)
    # 云端 88api：平台不再封顶 15s，按 native 上限表
    assert video_duration_range(model("doubao-seedance-2.0")) == (4.0, 15.0)
    assert video_duration_range(model("doubao-seedance-2.5")) == (4.0, 30.0)
    assert video_duration_range(model("magi-2")) == (4.0, 30.0)
    assert video_duration_range(model("minimax-h3")) == (4.0, 15.0)
    # 供应商配置可进一步收窄（取更小值）
    assert video_duration_range(model("doubao-seedance-2.0-mini", max_duration_s=12.0)) == (4.0, 12.0)
    # 模型声明最短 3s -> 区间就是 3–X，不套平台 4s
    assert video_duration_range(model("custom-short-model", min_duration_s=3.0, max_duration_s=20.0)) == (3.0, 20.0)
    # 识别不了 -> 回退 4–15s
    assert video_duration_range(model("unknown-model")) == (4.0, 15.0)
