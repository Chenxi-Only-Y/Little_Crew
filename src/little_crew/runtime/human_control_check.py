"""人工控制（暂停 / 打回）自检（2026-11-24）：跑中的两个介入时点。

锁住四件事：

1 **暂停/继续信号**：`PAUSE` 文件写入、读取、移除都对；幂等。
2 **打回信号**：`REWORK.json` 写入/读取/清除；坏 JSON 不抛。
3 **运行真的会停**：在阶段边界检测到 `REWORK.json` 时抛 `StopRequested`
   （不是继续跑）；只有 `PAUSE` 时**等待**，移除后继续；`CANCEL` 优先。
4 **打回对象 → 阶段**：产物/职位能映射出"从哪一步重做"，未知产物给 `render`。

这些是"暂停后打回重做"的地基 —— 它们不碰模型、不跑流水线，纯文件与函数。

⚠️ 命名：不要叫 `rework_check.py` —— 那是**定向返工**（`runtime/rework.py`）
的既有自检套件名，2026-11-24 曾撞过一次（覆盖了那个文件）。
"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
from pathlib import Path

from little_crew.runtime.canvas_plan import stage_for_artifacts
from little_crew.runtime.episode import EpisodeRunner, StopRequested
from little_crew.runtime.progress import (
    cancel_requested,
    clear_pause_effective,
    clear_rework,
    mark_pause_effective,
    pause_effective,
    pause_requested,
    read_rework,
    request_cancel,
    request_pause,
    request_resume,
    write_rework,
)

_r: list[tuple[str, bool, str]] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    _r.append((name, bool(cond), detail))


def _fake_runner(workdir: Path) -> EpisodeRunner:
    """只构造 `_mark` 需要的那几个属性 —— 不启动流水线。"""
    runner = object.__new__(EpisodeRunner)
    runner.workdir = workdir
    runner.episode_id = "T"
    runner.stage = ""
    runner.trace = {}
    runner._t0 = time.time()
    runner.stop_after = ""
    runner.progress = None
    runner.runlog = None
    return runner


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 68)
    print("暂停 / 打回 —— 自检")
    print("=" * 68)

    with tempfile.TemporaryDirectory() as td:
        wd = Path(td)

        print(); print("A. 暂停信号")
        check("A1 ★★★ 默认没有暂停", pause_requested(wd) is False)
        request_pause(wd, "测试")
        check("A2 ★★★ 写 PAUSE -> 暂停中", pause_requested(wd) is True)
        request_pause(wd, "重复写")
        check("A3 ★★ 重复写不报错、仍是暂停", pause_requested(wd) is True)
        check("A4 ★★★ 移除 -> 继续", request_resume(wd) is True
              and pause_requested(wd) is False)
        check("A5 ★★ 重复移除返回 False（幂等）", request_resume(wd) is False)

        print(); print("B. 打回信号")
        payload = {"kind": "episode.rework", "artifacts": ["shot.image"],
                   "roles": [], "note": "人物不像", "stage": "render"}
        check("B1 ★★★ 写 REWORK -> 可读", bool(write_rework(wd, payload))
              and read_rework(wd).get("note") == "人物不像", str(read_rework(wd)))
        check("B2 ★★★ 清除 REWORK -> 读不到", clear_rework(wd) is True
              and read_rework(wd) == {})
        (wd / "REWORK.json").write_text("{不是 JSON", encoding="utf-8")
        check("B3 ★★ 坏 JSON 不抛、返回空", read_rework(wd) == {})
        clear_rework(wd)

        print(); print("C. 运行在阶段边界真的会停")
        request_pause(wd, "人工看片")
        r1 = _fake_runner(wd)
        done: list[bool] = []
        err: list[str] = []

        def _run_paused() -> None:
            try:
                r1._mark("script")
                done.append(True)
            except Exception as exc:                          # noqa: BLE001
                err.append(f"{type(exc).__name__}: {exc}")

        th = threading.Thread(target=_run_paused, daemon=True)
        th.start()
        time.sleep(0.4)
        check("C1 ★★★ PAUSE 期间不继续、也不抛", th.is_alive() and not err, str(err))
        request_resume(wd)
        th.join(timeout=3)
        check("C2 ★★★ 移除 PAUSE 后继续（标记已生效）",
              bool(done) and not err, str(err or done))

        request_pause(wd, "人工看片")
        write_rework(wd, payload)
        r2 = _fake_runner(wd)
        stopped = ""
        try:
            r2._mark("render")
        except StopRequested as exc:
            stopped = str(exc)
        check("C3 ★★★ 暂停中出现 REWORK -> 抛 StopRequested 且带打回对象",
              "人工打回" in stopped and "shot.image" in stopped, stopped[:80])
        clear_rework(wd)
        request_resume(wd)

        request_pause(wd, "人工看片")
        request_cancel(wd, "人工取消")
        r3 = _fake_runner(wd)
        cancelled = ""
        try:
            r3._mark("script")
        except StopRequested as exc:
            cancelled = str(exc)
        check("C4 ★★★ 暂停期间 CANCEL -> 立即停（不等 PAUSE 移除）",
              "取消" in cancelled, cancelled[:60])
        request_resume(wd)
        (wd / "CANCEL").unlink(missing_ok=True)
        check("C5 ★★ CANCEL 标记可读", cancel_requested(wd) is False)

    print(); print("D. 打回对象 → 从哪一步重做")
    check("D1 ★★★ 镜头首帧 -> render",
          stage_for_artifacts(["shot.image"]) == "render",
          stage_for_artifacts(["shot.image"]))
    check("D2 ★★★ 终稿剧本 -> script",
          stage_for_artifacts(["script.final"]) == "script",
          stage_for_artifacts(["script.final"]))
    check("D3 ★★ 成片 -> assemble",
          stage_for_artifacts(["episode.master"]) == "assemble",
          stage_for_artifacts(["episode.master"]))
    check("D4 ★★ 未知产物 -> 兜底 render",
          stage_for_artifacts(["no.such.artifact"]) == "render",
          stage_for_artifacts(["no.such.artifact"]))
    check("D5 ★★ 按职位打回（制片主任 -> script）",
          stage_for_artifacts([], ["producer"]) == "script",
          stage_for_artifacts([], ["producer"]))

    print(); print("F. 暂停的\"请求\"与\"已生效\"必须分开（A）")
    with tempfile.TemporaryDirectory() as td3:
        wd3 = Path(td3)
        check("F1 ★★★ 只写 PAUSE：请求了但还没停住",
              request_pause(wd3) != "" and pause_requested(wd3)
              and not pause_effective(wd3))
        check("F2 ★★★ runner 写 PAUSED 才算已暂停",
              mark_pause_effective(wd3) != "" and pause_effective(wd3))
        check("F3 ★★ 继续后清掉 PAUSED",
              clear_pause_effective(wd3) and not pause_effective(wd3))

    print(); print("G. 按镜打回：只让被打回镜头的 IR 变（E）")
    from little_crew.runtime.stage_resume import mark_rework_shots

    class _Shot:
        def __init__(self, sid):
            self.shot_id = sid

    picked = [_Shot("SH-1"), _Shot("SH-2")]
    irs = [{"provenance": {"seedDerivation": {"attempt": 0}}, "shotId": "SH-1"},
           {"provenance": {"seedDerivation": {"attempt": 0}}, "shotId": "SH-2"}]
    touched = mark_rework_shots(irs, picked, ["SH-2"])
    check("G1 ★★★ 只改被打回镜头的 IR",
          touched == ["SH-2"]
          and irs[0]["provenance"]["seedDerivation"]["attempt"] == 0
          and irs[1]["provenance"]["seedDerivation"]["attempt"] == 1, str(touched))
    check("G2 ★★★ 其余镜头 IR 原样（缓存应命中）",
          irs[0] == {"provenance": {"seedDerivation": {"attempt": 0}}, "shotId": "SH-1"})
    check("G3 ★★ 没有指定镜头 -> 什么都不改",
          mark_rework_shots(irs, picked, []) == [] and
          irs[1]["provenance"]["seedDerivation"]["attempt"] == 1)
    mark_rework_shots(irs, picked, ["SH-2"])
    check("G4 ★★ 再次打回同一镜 -> attempt 累加（必重算）",
          irs[1]["provenance"]["seedDerivation"]["attempt"] == 2)

    print(); print("E. 按阶段续跑（打回只重跑受影响段）")
    from little_crew.runtime import stage_checkpoint as _sc
    from little_crew.runtime.stage_resume import (
        checkpoint_options,
        checkpoint_stage,
        inputs_for,
        payload,
    )

    with tempfile.TemporaryDirectory() as td2:
        wd2 = Path(td2)
        meta = {"episodeId": "E1", "inputHash": "h123"}
        _sc.save(wd2, "script", {"draft": {"kind": "script.draft", "text": "[场1] 站台"}},
                 meta=meta)
        _sc.save(wd2, "storyboard", {"shotList": {"kind": "shot.list", "shots": []}},
                 meta=meta)
        _sc.save(wd2, "render", {"irHashes": {"SH-1": "abc"},
                                  "irJson": {"SH-1": {"shotId": "SH-1"}}},
                 meta=meta)
        ins = {"episodeId": "E1", "inputHash": "h123"}
        r_render = payload(wd2, "render", inputs=ins)
        check("E1 ★★★ 有检查点 -> 从 render 可续跑", bool(r_render.get("resume")),
              str(r_render.get("reason")))
        check("E2 ★★★ 复用清单含剧本与分镜",
              set(r_render.get("reuse") or ()) >= {"script", "storyboard"},
              str(r_render.get("reuse")))
        check("E3 ★★★ resume_data 带 draft/shotList（上游不再重算）",
              bool(r_render["resume"].get("draft")) and bool(r_render["resume"].get("shotList")),
              str(sorted(r_render["resume"])))
        r_voice = payload(wd2, "voice", inputs=ins)
        check("E4 ★★ 从 voice 可续跑，复用含 render", "render" in (r_voice.get("reuse") or ()),
              str(r_voice.get("reuse")))
        r_script = payload(wd2, "script", inputs=ins)
        check("E5 ★★ from=script 没有可复用阶段 -> 不返回 resume",
              not r_script.get("resume"), str(r_script.get("reuse")))
        r_bad = payload(wd2, "render", inputs={"episodeId": "E1", "inputHash": "other"})
        check("E6 ★★★ 输入指纹不一致 -> 拒绝重放（不退而求其次）",
              not r_bad.get("resume") and not r_bad.get("ok"), str(r_bad.get("reason")))
        check("E7 ★★ 空工作目录 -> 不返回 resume",
              not payload(Path(td2) / "none", "render", inputs=ins).get("resume"))
        check("E8 ★★ 画布阶段 -> 检查点阶段映射",
              checkpoint_stage("render") == "render"
              and checkpoint_stage("assemble") == "voice"
              and checkpoint_stage("asset") == "storyboard",
              checkpoint_stage("assemble"))
        check("E9 ★★ 输入指纹选项只收稳定字段",
              set(checkpoint_options({"voice": True, "out": "x", "script": "y"}))
              == {"voice"}, str(checkpoint_options({"voice": True, "out": "x"})))
        check("E10 ★★ inputs_for 对齐 checkpoint 的 meta",
              inputs_for(episode_id="E1", script="[场1] 站台",
                         options={"voice": True})["episodeId"] == "E1")

    n = sum(1 for _, ok, _ in _r if ok)
    print()
    for name, ok, detail in _r:
        print(f" [{'v' if ok else 'X'}] {name}")
        if detail and not ok:
            print(f"       {detail}")
    print("=" * 68)
    print(f"结果：{n}/{len(_r)} 通过")
    return 0 if n == len(_r) else 1


if __name__ == "__main__":
    raise SystemExit(main())
