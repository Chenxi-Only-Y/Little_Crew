"""人工控制端到端（2026-11-24）：pause -> rework -> resume 的**真实文件链路**。

与 `runtime/human_control_check.py`（组件级自检）、`api/surface_check.py`
（路由级 stub）互补：这里把真实实现串起来跑 —— 真的 `EpisodeRunner._mark`
（暂停等待/打回停止的热路径）、真的 `stage_checkpoint` 落盘、真的
`stage_resume.payload` / `mark_rework_shots` / `seed_cast_map`。

为什么需要它：路由级 stub 验证不了"暂停循环会不会真的等/真的停"，
组件级自检验证不了"检查点落盘 → 续跑载荷 → 打回镜头 IR 变"这一条数据流。
这两类缺陷都不会让接口返回错，只会让整集跑歪或用错产物。

⚠️ 不用 pytest 的 `tmp_path` fixture：全量套件里 pytest 的临时目录
（`pytest-of-<user>`）在受限环境创建会 PermissionError；`tempfile`
走进程 TEMP，能正常工作（`human_control_check` 一直用它）。
"""
from __future__ import annotations

import json
import tempfile
import threading
import time
from pathlib import Path

from little_crew.runtime import stage_checkpoint as SC
from little_crew.runtime.episode import EpisodeRunner, StopRequested
from little_crew.runtime.progress import (
    clear_rework,
    pause_effective,
    pause_requested,
    read_rework,
    request_pause,
    request_resume,
    write_rework,
)
from little_crew.runtime.stage_resume import (
    checkpoint_options,
    inputs_for,
    mark_rework_shots,
    payload,
    seed_cast_map,
)


def _runner(workdir: Path) -> EpisodeRunner:
    """只构造 `_mark` 需要的属性 —— 不启动真实流水线。"""
    r = object.__new__(EpisodeRunner)
    r.workdir = workdir
    r.episode_id = "E2E"
    r.stage = ""
    r.trace = {}
    r._t0 = time.time()
    r.stop_after = ""
    r.progress = None
    r.runlog = None
    return r


def test_pause_waits_at_boundary_then_continues():
    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        (wd / "PAUSE").write_text("paused", encoding="utf-8")
        r = _runner(wd)
        done: list[bool] = []

        def run() -> None:
            r._mark("script")
            done.append(True)

        th = threading.Thread(target=run, daemon=True)
        th.start()
        time.sleep(0.4)
        # 暂停中：不继续、也不抛；而且**已生效**（PAUSED 确认文件在）
        assert th.is_alive() and not done
        assert pause_requested(wd) and pause_effective(wd)
        request_resume(wd)
        th.join(timeout=3)
        assert done and not pause_effective(wd)


def test_rework_marker_stops_the_runner():
    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        request_pause(wd, "人工看片")
        write_rework(wd, {"kind": "episode.rework", "artifacts": ["shot.image"],
                          "shots": ["SH-0001"], "note": "人物不像"})
        r = _runner(wd)
        with_pre = ""
        try:
            r._mark("render")
        except StopRequested as exc:
            with_pre = str(exc)
        assert "人工打回" in with_pre and "shot.image" in with_pre
        clear_rework(wd)
        # 清掉标记后同一位置可以正常继续（不再被自己的标记拦住）
        request_resume(wd)
        r._mark("render")
        assert r.stage == "render"


def test_resume_reuses_upstream_and_only_reworked_shots_change_ir():
    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        script = "[场1] 站台"
        options = {"voice": True}
        meta = inputs_for(episode_id="E2E", script=script, options=options)
        SC.save(wd, "script", {"draft": {"kind": "script.draft", "text": script}}, meta=meta)
        SC.save(wd, "storyboard", {"shotList": {"kind": "shot.list", "shots": []}}, meta=meta)
        SC.save(wd, "render",
                {"irHashes": {"SH-1": "h1", "SH-2": "h2"},
                 "irJson": {"SH-1": {"shotId": "SH-1"}, "SH-2": {"shotId": "SH-2"}}},
                meta=meta)
        info = payload(wd, "render", inputs=meta)
        assert info["ok"] and info["resume"]
        assert {"script", "storyboard"} <= set(info["reuse"])
        assert info["resume"]["draft"] and info["resume"]["shotList"]

        class _Shot:
            def __init__(self, sid):
                self.shot_id = sid

        picked = [_Shot("SH-1"), _Shot("SH-2")]
        irs = [{"provenance": {"seedDerivation": {"attempt": 0}}, "shotId": "SH-1"},
               {"provenance": {"seedDerivation": {"attempt": 0}}, "shotId": "SH-2"}]
        touched = mark_rework_shots(irs, picked, ["SH-2"])
        assert touched == ["SH-2"]
        assert irs[0]["provenance"]["seedDerivation"]["attempt"] == 0
        assert irs[1]["provenance"]["seedDerivation"]["attempt"] == 1


def test_rework_record_roundtrip_and_cleanup():
    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)
        write_rework(wd, {"kind": "episode.rework", "artifacts": ["shot.voice"],
                          "note": "声音不对"})
        assert read_rework(wd)["note"] == "声音不对"
        clear_rework(wd)
        assert read_rework(wd) == {}
        # 输入指纹变了 -> 不允许重放（续跑被拒）
        meta = inputs_for(episode_id="E2E", script="[场1] 站台", options={})
        SC.save(wd, "script", {"draft": {"kind": "script.draft", "text": "x"}}, meta=meta)
        SC.save(wd, "storyboard", {"shotList": {"kind": "shot.list", "shots": []}}, meta=meta)
        bad = dict(meta)
        bad["inputHash"] = "different"
        assert payload(wd, "render", inputs=bad)["resume"] == {}
        assert checkpoint_options({"voice": True, "out": "x"}) == {"voice": True}
        json.dumps({"meta": meta})


def test_audio_rework_seed_changes_cast_map():
    """音频打回：换种子后每个角色的合成参数变了（否则同文本同声音）。"""
    cast = {"林夏": {"voice": "v1", "instruction": "冷淡"},
            "陆川": {"voice": "v2", "instruction": "温和"}}
    assert seed_cast_map(cast, 0) == 0          # 0 = 不换
    assert seed_cast_map(cast, 424242) == 2
    assert all(v.get("seed") == 424242 for v in cast.values())
    assert cast["林夏"]["voice"] == "v1"        # 音色不动，只换合成种子
