"""一集流水线 —— 从剧本素材到「成片清单 + 交付证据」。

链路位置
--------
```
剧本素材
  ↓ 编剧 → 剧本顾问 ‖ 文学策划 → 返工 → 定稿
script.final
  ↓ 分镜师
shot.list
  ↓ ir_bridge
每镜一张 IR
  ↓ CachingRenderer（缓存 + 检查点）
每镜一张图（**只重跑受影响的、崩溃可续**）
  ↓ 合成剪辑
episode.master（成片清单/母版）+ delivery.evidence（交付证据）
```

**为什么"成片清单"也算交付**：视频阶段依赖 H3 的 10 秒硬上限与 39 GB 权重，
是另一条独立的链。而"这一集由哪些镜、多长、按什么顺序、产物在哪个文件"
是**图像阶段就已经完整可用**的交付物 —— 它能被审片、能被验收、能被追溯。
把它做出来，M3 的"协作产出完整一集"就有了实际内容，而不是等视频阶段。

⚠️ 已实录名的产出名与规划文档有差异
----------------------------------
名册里 ``episode.master`` / ``delivery.evidence`` 由**代码**产出（成片阶段），
其 ``requires`` 含 ``shot.video`` —— 那是**含视频**的完整形态。
本模块产出的是**图像阶段的降级版**：同样的产出名，内容里 ``shots`` 指向图像。
这不是偷偷降级：清单里显式带 ``stage="image"`` 与 ``pendingStages=["video","audio"]``，
让审查方能看见"还缺什么"。
"""

from __future__ import annotations

import json
import time
from functools import wraps
from pathlib import Path
from typing import Any
from typing import Mapping
from little_crew.runtime.episode_delivery import (
    AssemblyEditorRules,
    DeliveryEvidence,
    EpisodeManifest,
    EpisodeResult,
    StopRequested,
    _ResumedCycle,
    _cover_enabled,
    _cs_enabled,
    artifact_resolver,
    check_workdir_episode,
    write_delivery,
)
from little_crew.runtime.episode_checkpoints import (
    CheckpointStages,
)
from little_crew.runtime.episode_audio import (
    AudioStages,
)
from little_crew.runtime.episode_review import (
    ReviewStages,
)
from little_crew.runtime.episode_render import (
    RenderStages,
)
from little_crew.runtime.episode_video import (
    VideoStages,
)
from little_crew.runtime.episode_previs import (
    PrevisStages,
)
from little_crew.runtime.episode_direction import (
    DirectionStages,
)
from little_crew.runtime.episode_shots import (
    ShotStages,
)
from little_crew.runtime.episode_options import (
    EpisodeOptions,
)

__all__ = [
    "EpisodeManifest",
    "DeliveryEvidence",
    "EpisodeResult",
    "EpisodeRunner",
]

def _track_episode_usage(run):
    @wraps(run)
    def tracked(self, *args, **kwargs):
        from little_crew import net
        from little_crew.agent.llm import collect_episode_usage, usage_totals

        budget = self._series_budget()
        with collect_episode_usage(), net.request_budget(budget.authorize_request if budget else None):
            previous = getattr(self.orch, "script_threshold", None)
            override = getattr(self, "script_threshold", None)
            if override is not None:
                self.orch.script_threshold = override
            try:
                result = run(self, *args, **kwargs)
                result.token_usage = usage_totals()
                return result
            finally:
                if override is not None:
                    self.orch.script_threshold = previous
                workdir = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
                if budget and workdir:
                    try:
                        delivery = Path(workdir) / "delivery"
                        delivery.mkdir(parents=True, exist_ok=True)
                        (delivery / "series_budget.json").write_text(
                            json.dumps(budget.status(), ensure_ascii=False, indent=2), encoding="utf-8")
                    except (OSError, ValueError) as exc:
                        print(f"  系列预算报告写入失败：{exc}")

    return tracked


class EpisodeRunner(
    EpisodeOptions,
    CheckpointStages,
    AudioStages,
    ReviewStages,
    RenderStages,
    VideoStages,
    PrevisStages,
    DirectionStages,
    ShotStages,
):
    """把一集从头跑到尾。

    **它不做决策** —— 决策由各职位做，它只负责"按顺序把它们串起来，
    并把产出记录下来"。这与 :class:`CrewOrchestrator` 的分工一致：
    编排器管协作，本类管**交付**。
    """

    def __init__(self, orchestrator: Any, renderer: Any, *,
                 episode_id: str = "E001", title: str = "",
                 checkpoint: Any = None) -> None:
        # **每实例**一份，避免不同 episode 之间串控制图。
        self.previs_first: dict[str, Path] = {}
        #: 进度落盘器（首次 `_mark` 时按 workdir 建）
        self.progress: Any = None
        #: 结构化日志（首次 `_mark` 时按 workdir 建）
        self.runlog: Any = None
        #: 场景主体冲突（分镜越权引入了剧本没有的场景主体）
        self.scene_conflicts: list[dict] = []
        #: 每镜用到了哪些角色锚点图（`shotId -> [角色名]`）。
        #: ⚠️ **必须在 `__init__` 里初始化**：2026-11-05 第一次接线时忘了，
        #: 于是 `_bridge` 里赋值抛 AttributeError，被外层 except 吞掉，
        #: 结果是"接了但一个锚点都没用上"—— 又是一次静默失败。
        self._anchors_used: dict[str, list[str]] = {}
        #: 按视角选图结果（2026-11-16）：shotId -> {角色: {path, view, source, box}}
        self._anchor_views: dict[str, dict[str, dict]] = {}
        #: 锚点图发现结果缓存（名字 -> 路径）
        self._anchor_table: dict[str, str] | None = None
        #: 场景越权是否构成**否决**（severity=error 时置 True）。
        #: 与 scene_conflicts 分开：后者是记录，这个是「能不能交付」的结论。
        self.scene_veto: bool = False
        self.orch = orchestrator
        self.renderer = renderer
        self.episode_id = episode_id
        self.title = title
        self.checkpoint = checkpoint
        self.assembler = AssemblyEditorRules()
        #: 本集的角色定妆表（文字半）。跑完 run() 后可用。
        self.characters: Any = None
        #: 当前阶段（短键：script/storyboard/…）。半成品报告与实时页面用它。
        self.stage: str = "init"
        #: 每阶段的相对时间与小信息。
        self.trace: dict[str, Any] = {}
        #: 跑到这个阶段后停下（"" = 不停）。给 `--stop-after` 用。
        self.stop_after: str = ""
        # ---- 「最后一班」60s 制作（2026-11-14）----
        #: 目标总时长（秒）；0 = 不约束。分镜排长了会**成比例缩到目标**并落盘记录。
        self.target_seconds: float = 0.0
        #: 主渲染模型（`--render-model`）
        self.cloud_model: str = ""
        #: 渲染路径：`local`（默认）| `cloud`（用户显式选，整集云端图生图）
        self.render_path: str = "local"
        #: 角色名 -> 锚点图路径（覆盖/补充库里发现的锚点）。
        self.cast_anchors: dict[str, str] = {}
        #: 统一画风提示（拼进每镜云端提示词，保证一集风格一致）。
        self.style_hint: str = ""
        #: 云端整集跑完后，用同一批 IR 本地再渲一遍做对照（B3，默认关）。
        self.compare_local: bool = False
        #: 对照结果（供报告/证据链）
        self._render_compare: dict = {}
        #: **本地**渲染器（对照用）。主渲染器可能是云端；
        #: 对照必须显式指定本地渲染器，否则会把云端再跑一遍（¥+时间双浪费）。
        self.local_renderer: Any = None
        #: 对照用的**本地后端**（`_render` 里 `engine_backend()` 读的是 self.backend，
        #: 只换 renderer 不换 backend 会仍走云端 —— 2026-11-14 实测 401/白跑）
        self.local_backend: Any = None
        #: 目标镜数（0 = 不约束）。60s 短片从 32 镜压到 12 镜用。
        self.shots_target: int = 0
        self._t0: float = time.time()

    # ---- 主流程 --------------------------------------------------------
    @_track_episode_usage
    def run(self, *args: Any, **kwargs: Any):
        """入口包装：确保本集结束后清理线程内取消上下文（避免影响同线程后续调用）。"""
        from little_crew.runtime import process_runner

        previous = process_runner.bind_cancel(None)
        try:
            return self._run(*args, **kwargs)
        finally:
            process_runner.restore_cancel(previous)

    def _run(self, source: str, *, limit: int | None = None,
            on_progress: Any = None) -> EpisodeResult:
        t0 = time.perf_counter()

        # Only the configured crew may invoke a model. A resumed draft needs no writer call.
        # ---- 1) 剧本闭环 ----
        #: `--limit` 的值。白模与渲染都要用它，否则两者看的镜头不一致。
        self._limit = int(limit or 0)
        self._mark("script")
        # ---- 续跑：剧本阶段已有产物就直接用（2026-11-08）----
        #
        # 为什么不"跳过一段代码"：`run()` 各阶段共享十几个局部变量，
        # 跳过等于改主流程。这里只替换**取值的来源**，后面代码一行不动。
        _resume = getattr(self, "resume_data", None) or {}
        _resume_draft = _resume.get("draft")
        if _resume_draft:
            from little_crew.agent.crew_llm import _as_draft as _asd

            script_draft = _asd(_resume_draft)
            cycle = _ResumedCycle(script_draft)
            print("  ↩ 剧本：从 checkpoint 续（未重新生成）")
        else:
            # 空剧本**先重试**再判失败（2026-11-11）
            #
            # EF16 / EF31 都栽在这里：编剧调用返回 `[no-content]`（空响应），
            # 一次就把整集判死 —— 而空响应是**瞬时**的（同一题重跑往往就好）。
            # 最多 3 次尝试，每次带 3 秒退避；3 次都空才判失败。
            _scr_tries = max(1, int(getattr(self, "script_empty_retries", 3)))
            cycle = None
            for _i_s in range(1, _scr_tries + 1):
                cycle = self.orch.run_script_cycle(
                    {"source.novel": source, "episodeId": self.episode_id,
                     "title": self.title})
                _draft_i = getattr(cycle, "final", None)
                if _draft_i is None and getattr(cycle, "rounds", None):
                    _draft_i = getattr(cycle.rounds[-1], "draft", None)
                _n_sc = len(getattr(_draft_i, "scenes", ()) or ())
                if _n_sc:
                    if _i_s > 1:
                        print(f"  ↻ 剧本重试成功（第 {_i_s} 次，{_n_sc} 场）")
                    break
                if _i_s < _scr_tries:
                    print(f"  ↻ 剧本为空（第 {_i_s} 次），3 秒后重试…")
                    import time as _t_s

                    _t_s.sleep(3)
                else:
                    print(f"  ⚠️ 剧本连续 {_scr_tries} 次为空")
                    self._script_empty_attempts = _scr_tries

        # ---- 剧本闭环逐轮落盘（2026-11-01）----
        #
        # 为什么：`research/retry-cost` 的 10 次记录里只有分数，
        # **没有一句"为什么被退回"** —— 于是只能回答"变没变"，
        # 回答不了"是返工没用，还是退回指令写得太差"。
        #
        # 这里把每轮的 verdict / 分数 / 可用的 issues 文本尽量 dump 出来。
        # **用 getattr 防御式取**：不同 critic 的字段名不一定一致，
        # 取不到就留空，**绝不因为"记录"而让主流程失败**。
        self._dump_script_rounds(cycle)
        if not cycle.accepted and not self.force_accept_script:
            return EpisodeResult(
                episode_id=self.episode_id, ok=False,
                script_rounds=cycle.round_count,
                script_verdict=(cycle.rounds[-1].verdict.value
                                if cycle.rounds else ""),
                    failure_kind=cycle.failure_kind,
                reason=f"剧本阶段未通过：{cycle.reason}",
                wall_seconds=time.perf_counter() - t0)

        # 强行接受时 `cycle.final` 是 None —— 退回**最后一轮的稿子**。
        # 注意这不是"当作通过"：`ok` 仍会如实标记，
        # 证据里也会保留 `scriptAccepted=False`（见下）。
        script_draft = cycle.final
        if script_draft is None and self.force_accept_script and cycle.rounds:
            script_draft = cycle.rounds[-1].draft

        # ---- 阶段 checkpoint：剧本（2026-11-08）----
        try:
            from little_crew.runtime import stage_checkpoint as _sc

            _wd_ck = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _wd_ck and script_draft is not None and not _resume_draft:
                _sc.save(_wd_ck, "script",
                         {"draft": (script_draft.as_dict()
                                    if hasattr(script_draft, "as_dict")
                                    else script_draft)},
                         meta={"episodeId": self.episode_id,
                               "sourceLen": len(str(source or "")),
                               "sourceHead": str(source or "")[:80],
                               **(getattr(self, "checkpoint_inputs", None) or
                                  {"inputHash": _sc.input_hash(source)})},
                         invalidate_after=True)
        except Exception:                                    # noqa: BLE001
            pass

        # ---- 1.5) 导演：定预算，交给分镜 ----
        self._mark("producer")
        #
        # ⚠️ **顺序是这个职位有没有意义的全部**：导演的产物是
        # "每场几个镜头"，**晚于分镜就毫无价值**。
        # （第一版插在桥接前 —— 那时分镜早就跑完了，
        #   于是预算一条都没生效。是 `D8` 那条结构断言抓到的。）
        director_info = self._run_director(script_draft)
        # 美术指导：定空间与材质（在灯光之前 —— 先有"东西"，再谈"光怎么打"）
        art_info = self._run_designer(script_draft)
        scene_info = self._run_scene_designer(script_draft)
        # 角色设计师·图像半（2026-11-13）：把文字角色表画成锚点图集。
        # **默认关闭**（按张计费）；失败不阻断整集，只留痕。
        self._run_character_sheets(script_draft)
        self._mark("art")
        # 灯光师在导演之后（参考基调）、分镜之前（光要进画面描述）
        lighting_info = self._run_gaffer(script_draft)
        self._mark("lighting")

        # ---- 2) 分镜 ----
        self._mark("storyboard")
        # （制片主任在分镜产出后跑 —— 它消费镜头表）
        # ---- 0 镜自动重试（2026-11-08，P0）----
        #
        # 实测：分镜偶发返回 0 镜（模型输出被截断/结构不对），
        # 之前**一失败就整集结束**，每集都要人手工重跑。
        # 现在自动重试（默认 2 次），并把每次的结果记进报告 ——
        # 重试不是"掩盖失败"：重试几次、每次拿到几镜，都要能看见。
        # ---- 空剧本守卫（2026-11-10）----
        #
        # 真跑 EF16：剧本调用返回 `[no-content]`（空响应），`--accept-script` 又把它放行，
        # 于是分镜在**空输入**上重试 3 轮、每轮都 0 镜 —— 白等 4 分钟才报错。
        # 空剧本是**上游失败**，不该由下游重试来"扛"。
        if not (getattr(script_draft, "scenes", ()) or ()):
            return EpisodeResult(
                episode_id=self.episode_id, ok=False,
                reason=(f"剧本为空：编剧连续 "
                        f"{int(getattr(self, 'script_empty_retries', 3))} 次"
                        f"没有产出任何场次，分镜无从谈起"),
                failure_kind="script-failed")

        _sb_attempts: list[dict] = []
        _sb_retries = int(getattr(self, "storyboard_retries", 2))
        out = None
        # 续跑：分镜已有产物 -> 塞回黑板，不调模型
        if (_resume_shots := (getattr(self, "resume_data", None) or {}).get("shotList")):
            from little_crew.runtime.replay_agent import _restore as _rs

            _obj = _rs(_resume_shots, "shot.list")
            if _obj and _obj.get("shot.list") is not None:
                self.orch.blackboard.put("shot.list", _obj["shot.list"],
                                         owner="storyboard_artist")
                print("  ↩ 分镜：从 checkpoint 续（未重新生成）")
                class _OK:                       # 轻量结果对象，字段与 StageOutcome 齐
                    ok = True
                    error = ""
                out = _OK()
                _sb_attempts.append({"attempt": 0, "ok": True,
                                     "shots": len(_obj["shot.list"].shots),
                                     "error": "", "resumed": True})
                _sb_retries = -1
        for _i in range(0 if _sb_retries < 0 else 1 + _sb_retries):
            # ---- 逐场分镜（2026-11-09）----
            #
            # `storyboard_per_scene` 早就写好（"结构上消灭输出被截断"），
            # 但**从来没有被调用过** —— episode 一直是一次要 7 场 × 4 镜，
            # 于是整集真跑经常 `分镜：0 个镜头`（今天连试 3 次都是 0）。
            # 这里改成逐场：每次只要一场的输出，短到不可能被截断；
            # 任何一场失败则整体失败（与设计一致）。
            from little_crew.runtime import storyboard_stage as _sbs

            # 场景主体白名单：剧本里出现的场景名词（runtime 可以 import review）
            try:
                from little_crew.review.scene_subject import subjects_in as _subj_ck

                _allowed_ck: list[str] = []
                for _sc_ck in (getattr(script_draft, "scenes", ()) or ()):
                    for _s_ck in _subj_ck(_sc_ck):
                        if _s_ck and _s_ck not in _allowed_ck:
                            _allowed_ck.append(_s_ck)
            except Exception:                                # noqa: BLE001
                _allowed_ck = []

            def _sb_call(sub):
                """`run_stage` 返回 `StageOutcome`，而 `storyboard_per_scene`
                需要 `CallResult`（读 `.output["shot.list"]`）—— 这里做转换。
                （2026-11-09 真跑踩到：`'StageOutcome' object has no attribute 'output'`）
                """
                from little_crew.agent.protocol import CallResult

                # 第 2 次起不带白名单：万一是"只许出现这些主体"把模型逼成 0 镜，
                # 也该在重试里被排除掉（2026-11-10 加）。
                _subs_try = _allowed_ck if _sb_attempts == [] else []
                if _sb_attempts and _allowed_ck:
                    pass  # 打印在下面统一给出，避免每场刷屏
                o = self.orch.run_stage("storyboard_artist", "shot.list",
                                        {"script.final": sub,
                                         "scene.subjects": _subs_try})
                if not getattr(o, "ok", False):
                    return CallResult.fail("F-STAGE",
                                           str(getattr(o, "error", "") or "分镜失败"))
                sl = self.orch.blackboard.value("shot.list")
                return CallResult.success({"shot.list": sl})

            # 只在**真实 LLM 分镜师**上逐场：桩实现是按整份稿返回的，
            # 逐场拆给它会破坏"每场至少 2 镜"等既有契约（episode_check A3/H5 抓到）。
            _impl = (getattr(self.orch, "_impls", {}) or {}).get("storyboard_artist")
            _is_llm = type(_impl).__name__ == "StoryboardArtistLlm"
            if _is_llm:
                # 并发**默认关闭**（2026-11-11 实测）：
                #   串行 8 场 = 83.5s · 并发 4 线程 = 95.5s —— 并发反而更慢。
                # 原因是单场只要 ~10s，线程开销 + 服务端限流吃掉了收益。
                # 保留开关（`LITTLE_CREW_SB_PARALLEL=1`）：端点变慢/长提示时再试。
                import os as _os_sb

                _par = (_os_sb.environ.get("LITTLE_CREW_SB_PARALLEL") or "0") == "1"
                from little_crew.runtime.progress import cancel_requested as _cr_sb
                _wd_sb = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
                _cancel_sb = (lambda: _cr_sb(_wd_sb)) if _wd_sb else None
                _res = _sbs.per_scene(self.orch, script_draft,
                                      parallel=_par, subjects=tuple(_allowed_ck),
                                      cancel=_cancel_sb,
                                      progress=lambda sid, n: print(
                                          f"    分镜 {sid}: {n} 镜"))
                if _res.get("cancelled"):
                    raise StopRequested("收到取消标记（CANCEL）：逐场分镜已停止")
                if not _res["ok"]:
                    print(f"  ⚠️ 逐场分镜失败：{_res['reason']}")
                    out = self.orch.run_stage(
                        "storyboard_artist", "shot.list",
                        {"script.final": script_draft})
                else:
                    out = type("_O", (), {"ok": True, "error": ""})()
            else:
                out = _sb_call(script_draft)
            _got = 0
            try:
                _sl0 = self.orch.blackboard.value("shot.list")
                _got = len(getattr(_sl0, "shots", ()) or ())
            except Exception:                                  # noqa: BLE001
                _got = 0
            _sb_attempts.append({"attempt": _i + 1, "ok": bool(out.ok),
                                 "shots": _got,
                                 "error": str(getattr(out, "error", "") or "")[:120]})
            if out.ok and _got > 0:
                break
            if _i < _sb_retries:
                print(f"  ↻ 分镜第 {_i + 1} 次没出镜头（{_got} 镜），重试…")
        self._storyboard_attempts = _sb_attempts
        if len(_sb_attempts) > 1:
            print(f"  分镜重试：共 {len(_sb_attempts)} 次（"
                  + " / ".join(f"{a['shots']}镜" for a in _sb_attempts) + "）")
        try:
            _wd_sb = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _wd_sb:
                (_osb := Path(str(_wd_sb)) / "delivery").mkdir(
                    parents=True, exist_ok=True)
                import json as _jsb

                (_osb / "storyboard_attempts.json").write_text(
                    _jsb.dumps({"kind": "storyboard.attempts",
                                "attempts": _sb_attempts}, ensure_ascii=False,
                               indent=2), encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            pass
        if not out.ok:
            return EpisodeResult(
                episode_id=self.episode_id, ok=False,
                script_rounds=cycle.round_count,
                    failure_kind="storyboard-failed",
                reason=("分镜阶段失败："
                        + str(getattr(out, "error", "")
                              or getattr(out, "error_message", "")
                              or "（无错误信息）")),
                wall_seconds=time.perf_counter() - t0)

        shot_list = self.orch.blackboard.value("shot.list")
        shots = tuple(getattr(shot_list, "shots", ()) or ())
        # ⚠️ **0 镜必须当场算失败**（2026-11-05 真跑 E51 发现）。
        #
        # 原来这里往下走：`picked = shots[:0]` 是空元组，
        # 后面渲染 0 镜、覆盖率 0%，而**过程一句错都不报** ——
        # 一整集就这样悄悄变成空的。
        # 这跟「缺观测 ≠ 通过」是同一条：**没有镜头不是「跑完了」，是「没跑出东西」。**
        if not shots:
            _last_verdict = (cycle.rounds[-1].verdict.value
                             if cycle.rounds else "")
            return EpisodeResult(
                episode_id=self.episode_id, ok=False,
                script_rounds=cycle.round_count,
                script_verdict=_last_verdict,
                failure_kind="storyboard-empty",
                reason=("分镜阶段返回 0 个镜头（不是跑完，是没跑出东西）；"
                        f"剧本 {cycle.round_count} 轮，最后一轮裁定 "
                        f"{_last_verdict or chr(31354)}"),
                wall_seconds=time.perf_counter() - t0)
        # ---- 阶段 checkpoint：分镜（2026-11-08）----
        try:
            from little_crew.runtime import stage_checkpoint as _sc2

            _wd_ck2 = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            _sl_ck = self.orch.blackboard.value("shot.list")
            if _wd_ck2 and _sl_ck is not None and not _resume_shots:
                _sc2.save(_wd_ck2, "storyboard",
                          {"shotList": (_sl_ck.as_dict()
                                        if hasattr(_sl_ck, "as_dict") else _sl_ck)},
                          meta={"episodeId": self.episode_id,
                                "shots": len(getattr(_sl_ck, "shots", ()) or ())},
                          invalidate_after=True)
        except Exception:                                    # noqa: BLE001
            pass

        # ---- 目标镜数（2026-11-14）：60s 短片不该有 32 个镜头 ----
        _sel = self._apply_shots_target(list(shots), shot_list)
        if _sel is not None:
            shots = tuple(_sel["shots"])
            shot_list = _sel["shotList"]

        # ---- 目标时长（2026-11-14）：分镜排长了就**成比例缩** ----
        # 为什么要做：60s 短片的分镜模型会按"完整叙事"排到 100s+，
        # 而交付要求是 60s。静默截掉几镜会破坏叙事，所以缩时长而不是删镜头；
        # 每镜仍受平台硬约束（2~10s），缩放结果写 delivery/duration_target.json。
        _dur = self._apply_target_duration(list(shots), shot_list)
        if _dur is not None:
            shots = tuple(_dur["shots"])
            shot_list = _dur["shotList"]

        planned = len(shots) if limit is None else min(len(shots), int(limit))
        picked = shots[:planned]

        # ---- 场级配额与遵守情况（2026-11-06，P2）----
        #
        # 配额是**事前**的约束，这里是**事后**的对账：
        # 分镜到底有没有落在 [min,max]、有没有超场时长。
        # 落 delivery/scene_quota.json —— 既不参与门禁，也不假装通过。
        self._audit_scene_quota(script_draft, shots)

        self._check_scene_subjects(picked, script_draft)

        # ---- 接口缺陷清单（§3.10.2 第一层，2026-11-04）----
        #
        # 验证的输出不该只是 PASS/FAIL —— 那下游只能整篇重抽。
        # 这里把三类「单元之间的接口」信号格式化成可定位的缺陷，
        # 落 delivery/interface_defects.json，供定向返工与证据链使用。
        # **它是附加产物，不参与门禁判决。**
        repaired_shots = self._check_interface_defects(picked, shots, script_draft=script_draft)
        if tuple(shots) != repaired_shots:
            shots = repaired_shots
            shot_list = self.orch.blackboard.value("shot.list") or shot_list
            scaled = self._apply_target_duration(list(shots), shot_list)
            if scaled is not None:
                shots = tuple(scaled["shots"])
                shot_list = scaled["shotList"]
            planned = len(shots) if limit is None else min(len(shots), int(limit))
            picked = shots[:planned]
            self._check_scene_subjects(picked, script_draft)
            self._audit_scene_quota(script_draft, shots)

        if self.scene_conflicts:
            # **按严重度分开报**：越权新增 = 协作冲突（该退）；丢场景 = 特写的常态（不该退）
            _err = [c for c in self.scene_conflicts if c.get("severity") == "error"]
            _warn = [c for c in self.scene_conflicts if c.get("severity") == "warn"]
            if _err:
                from little_crew.review.scene_subject import has_veto as _hv

                self.scene_veto = bool(_hv(_err))
                _f = _err[0]
                print(f"  ❌ 场景越权 {len(_err)} 镜（**否决交付**）"
                      f"（如 {_f.get('shotId')}：{_f.get('reason', '')[:56]}）")
            if _warn:
                print(f"  ℹ️ 镜头未提场景 {len(_warn)} 镜"
                      f"（特写常态，不算失败）")

        # ---- 2.5) 角色定妆（文字半）----
        #
        # 位置在分镜之后、桥接之前：外观要写进**每镜的提示词**，
        # 所以必须在桥接前拿到。
        #
        # **这是"角色一致"的前置**：没有它，每镜提示词里只有"少女"三个字，
        # 图像模型只能即兴发挥 —— 于是同一角色长得不一样。
        # 有了它，至少**文字层面**是一致的（图像层面还需参考图，见 §5.8）。
        # ---- 2.5) 顾问批评家（不进裁定）----
        advisory = self._run_advisory(script_draft, on_progress=on_progress)

        self._apply_series_cast()      # 系列模式：先复用台账里已有的角色锚点
        self.characters = self._design_characters(script_draft)

        picked, shots = self._repair_subjects(picked, shots, script_draft)

        # ---- 阶段 checkpoint：**最终**镜头表（2026-11-10）----
        #
        # ⚠️ 原来的 checkpoint 写在返工**之前** —— 返工换过镜头后它就成了旧的。
        # 续跑用旧镜头 -> IR 变 -> 缓存全 miss -> "续跑"等于重渲。
        # 真跑实测：checkpoint 里 6/5/6（17s），而成片是 21s。
        try:
            from little_crew.runtime import stage_checkpoint as _sc_f

            _wd_f = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _wd_f:
                _picked_final = [{
                    "shotId": str(getattr(s, "shot_id", "")),
                    "sceneId": str(getattr(s, "scene_id", "")),
                    "shotSize": str(getattr(s, "shot_size", "")),
                    "cameraMovement": str(getattr(s, "camera_movement", "")),
                    "durationSec": float(getattr(s, "duration_sec", 0) or 0),
                    "characters": list(getattr(s, "characters", ()) or ()),
                    "action": str(getattr(s, "action", "") or ""),
                    "description": str(getattr(s, "description", "") or ""),
                } for s in picked]
                _sc_f.save(_wd_f, "storyboard",
                           {"shotList": {"kind": "shot.list",
                                         "episodeId": self.episode_id,
                                         "shots": _picked_final,
                                         "totalSeconds": round(sum(
                                             x["durationSec"] for x in _picked_final), 2)}},
                           meta={"episodeId": self.episode_id,
                                 "shots": len(_picked_final), "final": True})
        except Exception:                                    # noqa: BLE001
            pass


        # ---- 2.7) 场景空间视图（2026-11-17）----
        # 位置：镜头表定稿之后、桥接/渲染之前。
        # 档位不是人选的：由导演计划（role/priority/allowLong）+ 该场镜数 + 复用信号决定，
        # 决策依据写进 delivery/scene_views.json。
        self._mark("scene_views")
        defer_optional_images = self._series_budget() is not None
        if not defer_optional_images:
            self.scene_views_report = self._run_scene_views(picked, director_info, script_draft)

        # ---- 3) 桥接 ----
        # ⚠️ **提示词要进证据链**（2026-10-17 补）。
        #
        # 在此之前，清单每镜只记了 `artifacts`（文件名）+ `irHashes`（哈希）。
        # 也就是说：**能证明"这张图是我产的"，但不能证明"我当初要的是什么"**。
        # 对一个把"可审计"当核心的项目，这是缺半边 —— 哈希只能验真伪，
        # 验不了"要求与实际是否相符"。
        #
        # 只存**文字层**的提示词（外观并入后的镜头描述）：那是本项目控制得住
        # 的那一层；模板/风格后缀是编译期常量，由 `irHash` 覆盖。

        # ---- 3.8) 白模预演 + 制片主任排期（**必须在渲染之前**）----
        #
        # ⚠️ 2026-10-20 修正：这两步原来被放在「合成」之后，
        # 后果是**白模控制图永远来不及用** —— 渲染早就跑完了。
        # 顺序错的功能，看起来「跑了」，实际等于没跑。
        #
        # 依赖：白模消费 `shot.list`（分镜之后）、产出控制图（渲染之前要）；
        #       排期是前置预估，放在渲染之前才有意义（渲染后就是事后记账）。
        sched_info = self._run_line_producer()
        self._mark("producer")
        self._mark("previs")
        # ---- 预演：续跑优先复用 checkpoint（2026-11-12）----
        # 以前预演产物不进 checkpoint，续跑要把每镜白模重跑一遍（3~5 秒/镜）。
        # 现在：checkpoint 里有 `previs.firsts` 且文件都还在 -> 直接复用。
        _pv_ck = (getattr(self, "resume_data", None) or {}).get("previs") or {}
        _pv_firsts = dict(_pv_ck.get("firsts") or {})
        _pv_ok = {k: v for k, v in _pv_firsts.items()
                  if str(v) and __import__("pathlib").Path(str(v)).is_file()}
        if _pv_ok:
            from pathlib import Path as _P

            self.previs_first = {k: _P(str(v)) for k, v in _pv_ok.items()}
            previs_info = {"ok": True, "resumed": True,
                           "shots": len(self.previs_first),
                           "reason": "从 checkpoint 复用（未重跑白模）"}
            print(f"  ↩ 预演：从 checkpoint 复用 {len(self.previs_first)} 镜"
                  f"（未重跑 Blender）")
        else:
            previs_info = self._run_previs(picked)

        # 落盘预演产物（供下次续跑复用）
        try:
            from little_crew.runtime import stage_checkpoint as _sc_pv

            _wd_pv = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _wd_pv and getattr(self, "previs_first", None):
                _sc_pv.save(_wd_pv, "previs",
                            {"firsts": {str(k): str(v)
                                        for k, v in self.previs_first.items()},
                             "resolution": list(self.previs_resolution)},
                            meta={"episodeId": self.episode_id,
                                  "shots": len(self.previs_first),
                                  "resumed": bool(previs_info.get("resumed"))})
        except Exception:                                     # noqa: BLE001
            pass
        self._mark("previs_done")

        # ⚠️ **桥接必须在白模预演之后**（2026-10-22 修）。
        #
        # 原来桥接（IR 编译）在预演之前，于是 `_control_frame_for()` 拿到的
        # 永远是 `None` —— **控制图再也不会被编进施工单**。
        # 这不是「后端不支持」，是「控制图还没生成，施工单就编好了」。
        # 表现是崩溃（`_stage_control_image(None)`），真因在顺序。
        self._prompts_seen: dict[str, str] = {}
        # ---- IR：续跑优先复用 checkpoint 里的施工单（2026-11-10）----
        #
        # 为什么不是"重新桥接一遍"：
        # 桥接结果取决于镜头字段（含 `duration_sec`），而续跑时上游任何一处漂移
        # （导演重排、返工换镜、修复改文本）都会让 IR 变 → 缓存全 miss。
        # 真跑实测：checkpoint 里 6.0s，续跑桥接出 4.0s → 0/3 命中。
        #
        # 既然 checkpoint 已经存了**整份 IR**（`render` 阶段的 `irJson`），
        # 续跑就直接用它 —— checkpoint 的语义本来就是"这一步的输入已经定了"。
        _irs_cached = (getattr(self, "resume_data", None) or {}).get("irJson") or {}
        _reused = 0
        # 逐镜复用，**不要求数量相等**（2026-11-11）：
        # 之前写成 `len(cached) == len(picked)`，于是"上次缺 6 镜"这种局面
        # 直接退化成全量桥接（EF27 续跑实测 0/41 命中、实算 41）——
        # 恰恰是最需要复用的场景被这条前置条件挡掉了。
        if _irs_cached:
            irs = []
            for _s_ir in picked:
                _cached = _irs_cached.get(str(getattr(_s_ir, "shot_id", "")))
                if isinstance(_cached, dict) and _cached:
                    irs.append(_cached)
                    _reused += 1
                else:
                    irs.append(self._bridge(_s_ir))
            if _reused:
                print(f"  IR：从 checkpoint 复用 {_reused}/{len(picked)} 镜"
                      f"（其余重新桥接）")
        else:
            irs: list[dict[str, Any]] = [self._bridge(s) for s in picked]

        # 人工打回（2026-11-24）：**只给被打回的镜头**的 IR 加 attempt 偏移 ->
        # 这几镜 IR 变 -> 缓存 miss -> 只重渲它们；其余镜头命中缓存。
        # （全局 seed 偏移是"整集重渲"，粒度太粗，已不再默认使用。）
        _rw_shots = list(getattr(self, "rework_shots", None) or ())
        if _rw_shots:
            try:
                from little_crew.runtime.stage_resume import mark_rework_shots as _mk_rw

                _touched = _mk_rw(irs, picked, _rw_shots,
                                  attempt=int(getattr(self, "rework_attempt", 1) or 1))
                if _touched:
                    print(f"  ↻ 打回重算 {len(_touched)} 镜：{'、'.join(_touched[:6])}"
                          f"{'…' if len(_touched) > 6 else ''}")
            except Exception as exc:                          # noqa: BLE001
                print(f"  ⚠️ 打回镜头标记失败（按完整重渲处理）：{type(exc).__name__}: {exc}")

        # ---- IR 指纹：查"续跑为什么还重渲"（2026-11-10）----
        #
        # 缓存键 = IR 内容哈希。续跑若 IR 变了，缓存必 miss。
        # 这里把每镜哈希存进 checkpoint，并在续跑时**对比打印** ——
        # 否则只能看到"命中 0"，看不出是"哪个字段变了"。
        self._compare_ir_hashes(picked, irs)
        _prompts = self._prompts_seen
        if limit is not None:
            irs = irs[:planned]
        # ---- 4) 渲染 ----
        self._mark("render_start")
        # 渲染前健康检查（2026-11-11）：EF27 有 6 镜栽在
        # `channel_unavailable: 无法连接 127.0.0.1:8188`，而集成 20 分钟才发现。
        # 先探一次，探不到就**明确报错**，别让 6 镜在后面才丢。
        self._render_backend_healthcheck()
        from little_crew.agent.roles import role_implementation
        from little_crew.agent.roles.first_frame_designer import CAPABILITY, SPEC

        def render_first_frames(_shot_list):
            if str(getattr(self, "render_path", "local") or "local") == "cloud":
                return self._render_cloud(picked)
            return self._render(irs, on_progress=on_progress)

        self.orch.bind(SPEC.agent_id, role_implementation(SPEC.agent_id, "render")(render_first_frames))
        frame_stage = self.orch.run_stage(SPEC.agent_id, CAPABILITY, {"shot.list": shot_list})
        from little_crew.agent import cancellation

        if cancellation.cancelled():
            raise StopRequested("渲染已中断，已完成的镜头保留在缓存和检查点中")
        if not frame_stage.ok:
            raise RuntimeError(frame_stage.error)
        rstats = self.orch.blackboard.value("shot.image")
        batch = rstats["batch"]

        # 单镜失败重试一次（只重试"通道不可用"这类瞬时错误）
        batch, _retried = self._retry_channel_failures(batch, irs, rstats)
        if _retried:
            print(f"  ↻ 渲染重试：{_retried} 镜成功（通道瞬时不可用）")
        # 产物落盘（云端 b64 产物在系统临时目录，不落盘下游全找不到）—— 见方法注释
        self._materialize_batch(batch, picked)
        # manifest 视图优先（2026-11-18，A2）：单镜补拍会更新 shot.json；
        # 下游改读 manifest -> 补拍后的新版自动生效，无需重跑整条流水线。
        try:
            from little_crew.runtime import shot_manifest as _sm2
            _wd_m = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            _mv = _sm2.view(_wd_m) if _wd_m else {"complete": False}
            if _mv.get("complete") and _mv.get("shots"):
                batch = _sm2.to_batch(_wd_m, episode_id=str(self.episode_id))
                print(f"  下游数据源：shot manifest 视图（{len(_mv['shots'])} 镜）")
        except Exception:                                    # noqa: BLE001
            pass

        # ---- 4.5) 验收门禁（C3）----
        #
        # **位置很关键：在渲染之后、合成之前。**
        # 放在合成之后的话，"成片清单"会先被判定为完整，
        # 而门禁发现的缺陷要等到更后面才暴露 —— 那时清单已经发出去了。
        gate_report = self._run_gate(batch=batch, picked=picked, irs=irs)

        # ---- 4.6) 返工闭环 ----
        #
        # ```text
        # 门禁判 RETRY -> 有可应用的动作 -> 改 IR -> 只重跑那几镜 -> 复检
        #                ^                                        |
        #                +---------------- 最多 max_repair_rounds --+
        # ```
        #
        # **为什么只重跑那几镜**：整集重跑会浪费已验证的镜头，
        # 而缓存能识别"只有改过的镜头的 IR 变了"（改了 IR 即改了哈希）。
        #
        # **为什么必须改 IR 而不是改图**：改 IR 才进入哈希链，
        # "这张图是怎么来的"才可追溯。而且**不改 IR 的重跑会命中缓存**，
        # 拿回同一张图 —— 那是空转。
        repair_log: list[str] = []
        applied_repairs: list[dict[str, Any]] = []
        if gate_report is not None and self.max_repair_rounds > 0:
            (gate_report, batch, repair_log,
             applied_repairs) = self._repair_loop(
                gate_report=gate_report, batch=batch, irs=irs, picked=picked)

        self._materialize_batch(batch, picked)
        gate_dict = gate_report.as_dict() if gate_report is not None else {}
        if defer_optional_images:
            self.scene_views_report = self._run_scene_views(picked, director_info, script_draft)
        if self.scene_concepts_enabled:
            self._run_scene_concepts(picked, script_draft)
        # #6 可观测性：门禁完整报告落盘（终端只打印摘要，交付物里要能定位）
        try:
            import json as _gj
            _gw = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _gw:
                _gd = Path(str(_gw)) / "delivery"
                _gd.mkdir(parents=True, exist_ok=True)
                (_gd / "gate.report.json").write_text(
                    _gj.dumps({"kind": "gate.report", **dict(gate_dict or {})},
                              ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass
        if repair_log:
            gate_dict["repairRounds"] = list(repair_log)
        if applied_repairs:
            # 证据里留一份"当初改了什么" —— 最终裁定是 KEEP 时它已经没有动作了
            gate_dict["appliedRepairs"] = list(applied_repairs)

        # ---- 4.7) 收集产物 ----
        #
        # ⚠️ **必须在返工循环之后**。
        # 放在循环之前的话，重跑过的镜头仍然记着**旧**产物名 ——
        # 而旧产物可能已被缓存层的新写入覆盖，或者（更糟）依然存在，
        # 于是清单指向一张**已经被判定不合格的图**。
        # 那类错误不报任何异常，只是"交付的图不是最终那张"。
        artifacts: dict[str, list[str]] = {}
        for o in self._outcomes_of(batch):
            # 产物名以缓存层为准（它保证唯一）
            artifacts[str(getattr(o, "graph_id", ""))] = sorted(
                getattr(o, "artifacts", {}) or {})

        # ---- 5) 合成 ----
        self._run_post_production(picked, engine=str(getattr(self, "engine_name", "") or ""))
        self._mark("assemble")
        ir_hashes: dict[str, str] = {}
        for (s, ir) in zip(picked, irs):
            try:
                from little_crew.ir.canonical import content_hash

                ir_hashes[s.shot_id] = content_hash(ir)
            except Exception:                                 # noqa: BLE001
                ir_hashes[s.shot_id] = ""

        # ---- 产物文件哈希（2026-11-04，§3.10.2 第三层）----
        #
        # 证据里原来只有 `irHashes`（施工单哈希），**没有产物文件哈希** ——
        # 于是"这一集说它渲染了 40 个镜头"只能**信它自述**。
        # 这里补上：逐个文件算 sha256，独立脚本才能重算比对。
        artifact_hashes: dict[str, str] = {}
        try:
            import hashlib as _hl

            _base = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _base:
                _base = Path(str(_base))
                for _names in artifacts.values():
                    for _n in _names:
                        _f = _base / _n
                        if not _f.is_file():
                            _hits = list(_base.rglob(_n))
                            _f = _hits[0] if _hits else None
                        if _f is None or not _f.is_file():
                            continue
                        _h = _hl.sha256()
                        with _f.open("rb") as _fh:
                            for _c in iter(lambda: _fh.read(1 << 20), b""):
                                _h.update(_c)
                        artifact_hashes[_n] = "sha256:" + _h.hexdigest()
        except Exception as _e:                                # noqa: BLE001
            print(f"  ⚠️ 产物文件哈希未生成：{type(_e).__name__}: {_e}")

        per_shot_artifacts = {
            s.shot_id: artifacts.get(f"G-{self.episode_id}-{s.shot_id}", [])
            for s in picked
        }

        # ---- B3 同镜对照（2026-11-14，默认关）----
        # 放在"主产物已确定"之后：对照失败不影响交付，成功则多一份质量证据。
        self._run_render_compare(picked, irs, per_shot_artifacts)

        # ---- 阶段 checkpoint：渲染（2026-11-08）----
        try:
            from little_crew.runtime import stage_checkpoint as _sc3

            _wd_ck3 = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _wd_ck3:
                _sc3.save(_wd_ck3, "render",
                          {"perShotArtifacts": dict(per_shot_artifacts),
                           "irHashes": dict(getattr(self, "_ir_hashes_now", {}) or {}),
                           #: 整份 IR —— 续跑时能**字段级**解释"为什么哈希不同"，
                           #: 只存哈希只能说"不同"，说不清"哪不同"（2026-11-10）
                           "irJson": {str(s.shot_id): ir
                                      for s, ir in zip(picked, irs)},
                           "artifacts": {k: list(v) for k, v in artifacts.items()}},
                          meta={"episodeId": self.episode_id,
                                "shots": len(per_shot_artifacts)})
        except Exception:                                    # noqa: BLE001
            pass

        self._stage_voice(picked, shots, script_draft, per_shot_artifacts)

        # ---- 口型视频通道（2026-11-15）：只在显式开启时跑，失败不阻断 ----
        self._stage_lipsync(picked, per_shot_artifacts)

        self._stage_vision(picked, irs, per_shot_artifacts, artifacts,
                           priority_shots={r["shotId"] for r in applied_repairs if r.get("shotId")})
        # ---- 场记跨镜审计（2026-11-15）：只报警，不返工 ----
        # 2026-11-24 职业合并：场记并入审片 —— 执行仍走隐藏 provider
        # `continuity_supervisor`（实现不重写），证据/画布归 `review_board`。
        continuity_info = self._stage_continuity(picked, per_shot_artifacts)
        # 封面设计师（2026-11-13）：选帧 或 生成（默认选帧）
        # 2026-11-24 职业合并：封面并入后期统筹 —— 执行仍走隐藏 provider
        # `cover_designer`，证据归 `post_production`。
        self._run_cover(picked, per_shot_artifacts)

        self._stage_final(picked, per_shot_artifacts)

        self._stage_image_review(
            picked, per_shot_artifacts, artifact_hashes,
            attempted=len(batch.rendered) + len(batch.cache_hits) + len(batch.failed),
        )

        manifest, evidence = self.assembler.assemble(
            episode_id=self.episode_id, title=self.title,
            shots=[s.as_dict() for s in picked],
            artifacts=per_shot_artifacts, ir_hashes=ir_hashes,
            cache_stats={
                "hits": len(batch.cache_hits),
                "rendered": len(batch.rendered),
                "secondsSaved": batch.seconds_saved,
                "secondsSpent": batch.seconds_spent,
            },
            gate=gate_dict, prompts=_prompts)

        if artifact_hashes:
            evidence.artifact_hashes = dict(artifact_hashes)

        # 每镜用到哪些角色锚点图 —— 落成附加产物，便于核对"一致性有没有接线"
        try:
            _wd0 = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _wd0 and getattr(self, "_anchors_used", None):
                import json as _j0

                _o0 = Path(str(_wd0)) / "delivery"
                _o0.mkdir(parents=True, exist_ok=True)
                if getattr(self, "_outfits_used", None):
                    (_o0 / "outfits_used.json").write_text(_j0.dumps(
                        {"kind": "outfits.used",
                         "perShot": dict(sorted(self._outfits_used.items()))},
                        ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                if getattr(self, "_scene_cards_used", None):
                    (_o0 / "scene_cards.json").write_text(_j0.dumps(
                        {"kind": "scene.cards",
                         "cards": {str(k): v for k, v in
                                   ((getattr(self, "scene_cards", None) or {}).items())},
                         "perShot": dict(sorted(self._scene_cards_used.items()))},
                        ensure_ascii=False, indent=2, default=str), encoding="utf-8")
                if getattr(self, "_camera_plan", None):
                    (_o0 / "camera_plan.json").write_text(_j0.dumps(
                        {"kind": "camera.plan",
                         "default": dict(getattr(self, "camera_default", None) or {}),
                         "source": str(getattr(self, "_camera_default_source", "") or ""),
                         "perShot": dict(sorted(self._camera_plan.items()))},
                        ensure_ascii=False, indent=2), encoding="utf-8")
                (_o0 / "anchors_used.json").write_text(_j0.dumps(
                    {"kind": "anchors.used",
                     "table": sorted((getattr(self, "_anchor_table", {}) or {}).keys()),
                     "perShot": dict(sorted(self._anchors_used.items())),
                     "views": dict(sorted((getattr(self, "_anchor_views", {}) or {}).items()))},
                    ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            pass

        failed = tuple({"graphId": o.graph_id,
                        "failure": getattr(o.failure, "value", str(o.failure)),
                        "reason": o.reason[:200]} for o in batch.failed)
        # `ok` 同时看**硬规则**与**门禁**。
        #
        # ⚠️ 门禁结论必须影响 `ok`，否则它只是一个"附在证据里的意见" ——
        # 而 C3 的整个意义就是**让判定能阻断交付**。
        # 只管记录不管拦截的门禁，与"自我签收"没有实质区别。
        gate_ok = gate_report is None or gate_report.all_kept
        ok = (bool(manifest.shot_count) and evidence.all_checks_passed
              and gate_ok)
        if ok:
            reason = "全部镜头就绪"
        elif not gate_ok:
            reason = (f"门禁未过：{gate_report.retry} 镜需返工 / "
                      f"{gate_report.escalate} 镜需人工")
        else:
            reason = f"{len(failed)} 镜失败 / 硬规则未全过"

        # ---- 6) 视频合成（可选）----
        #
        # 把"成片清单"变成"能播放的一集"。失败**不影响前面各步的结论** ——
        # 图已经出了，清单已经产出了，视频只是多一种呈现。
        video = None
        video_path = None
        if self.assemble_video and manifest.shot_count:
            video, video_path = self._assemble_video(
                manifest, per_shot_artifacts)

        # ---- 6.5) 视频模式第二段（真片段，不是静帧 + Ken Burns）----
        #
        # ⚠️ **顺序**：必须在静帧都落盘之后 —— H3 要拿静帧当首帧。
        # ⚠️ **成本**：331s/镜，24 镜 ≈ 2.3 小时。所以 `video_mode` 默认关。
        # ⚠️ **失败不覆盖前一步的结论**：片段没出来，静帧成片仍然有效。
        clip_video = ""
        # ⚠️ **两个都要有默认值**：`video_mode` 默认 False，
        # 不开视频时这两行是唯一的赋值点。缺了它们，
        # 构造 `EpisodeResult` 时传 `self._clip_audio` 会 `AttributeError`
        # （审计报告 H-19 的建议修法正好踩这个）。
        clip_audio: dict[str, Any] = {}
        self._clip_info: dict[str, Any] = {}
        self._clip_audio: dict[str, Any] = {}
        if self.video_mode and manifest.shot_count:
            clips = self._render_clip_stage(per_shot_artifacts,
                                            on_progress=on_progress)
            clip_video = str(clips.get("path") or "")
            # **记下来**：不记的话"片段没出来"与"没开视频模式"分不清。
            self._clip_info = dict(clips)
            # ⚠️ **缺音轨 -> 交付失败**（M3 的定义是"成片含音轨"）
            self._clip_audio = dict(clips.get("audio") or {})
            clip_audio = dict(self._clip_audio)
            if clips.get("path") and self._clip_audio.get("ok") is False:
                ok = False
                reason = str(self._clip_audio.get("reason") or "片段缺音轨")

        # ---- 交付标识 + 合规（2026-11-15）----
        # ⚠️ **必须在成片落盘之后**：隐式标识要写进 mp4 容器；
        # 之前放在 step5，master 还没生成 -> `implicit` 永远是 False（B2 实测抓到）。
        self._stage_delivery_meta(picked, per_shot_artifacts)
        self._stage_compliance(picked, per_shot_artifacts)

        # ---- 无限画布后端（2026-11-16）：依赖图落盘 ----
        # 放在合规之后：图里要带"这轮到底产出了哪些证据"。
        # ＃B1（2026-11-18）：**读插件注册表**而不是 DEFAULT_ROSTER 快照 ——
        # 默认仍是 19 节点；加载了插件专属职位（如 showrunner）时画布自动多节点。
        try:
            from little_crew.agent.roster import positions as _POSITIONS_G
            from little_crew.runtime import pipeline_graph as _pg

            _wd_g = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _wd_g:
                _stage_ev: dict[str, list[str]] = {}
                _stage_map = {
                    "producer": locals().get("director_info"),
                    "production_designer": locals().get("art_info"),
                    "scene_designer": locals().get("scene_info"),
                    "gaffer": locals().get("lighting_info"),
                    "producer": locals().get("sched_info"),
                    "previs": locals().get("previs_info"),
                    "continuity_supervisor": locals().get("continuity_info"),
                }
                for _aid, _info in _stage_map.items():
                    if isinstance(_info, Mapping) and _info.get("ok"):
                        _stage_ev[_aid] = ["delivery/run.report.json"]
                if any(round_.planning is not None for round_ in cycle.rounds):
                    _stage_ev["script_planner"] = ["delivery/script.rounds.json"]
                if any(per_shot_artifacts.values()):
                    _stage_ev["first_frame_designer"] = ["delivery/run.report.json"]
                if isinstance(getattr(self, "_cover_report", None), Mapping) \
                        and self._cover_report.get("enabled"):
                    _stage_ev["cover_designer"] = ["delivery/run.report.json"]
                _g = _pg.build_graph(
                    roster=_POSITIONS_G(),
                    crew=dict(getattr(self, "crew_profile", None) or {}),
                    workdir=_wd_g, episode_id=self.episode_id,
                    stage_evidence=_stage_ev)
                _pg.write_graph(_wd_g, _g)
                self._pipeline_graph_path = "delivery/pipeline.graph.json"
        except Exception as _e_g:                             # noqa: BLE001
            print(f"  ⚠️ 画布依赖图未生成：{type(_e_g).__name__}: {_e_g}")

        # ---- 人工 Gate（2026-11-08）----
        #
        # 机器只判"有没有/崩没崩"，判不了"能不能给人看"。
        # 这一屏是**给人看的**，不是给机器看的：
        # 人点认可 -> humanReviewed=True；驳回 -> 本集不算通过（assisted=True）；
        # 没问人（关掉/非交互）-> skip，**绝不等于通过**。
        ok, reason, _hg = self._run_human_gate(ok, reason, manifest=manifest, failed=failed)
        self._human_gate = _hg
        try:
            import json as _jh2

            _wd_hg = (getattr(self, "_workdir", None)
                      or getattr(self, "workdir", None))
            if _wd_hg:
                (_ohg := Path(str(_wd_hg)) / "delivery").mkdir(
                    parents=True, exist_ok=True)
                (_ohg / "human_gate.json").write_text(
                    _jh2.dumps(_hg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:                                    # noqa: BLE001
            pass

        return EpisodeResult(
            episode_id=self.episode_id, ok=ok,
            script_rounds=cycle.round_count,
            script_verdict=(cycle.rounds[-1].verdict.value
                            if cycle.rounds else ""),
                  # ⚠️ **出图失败优先于剧本分类**（2026-10-17 实测）：
                  # 24 镜全 500 的那次，报告写的是 `below-threshold`（剧本分数不够）
                  # —— 而真正卡住交付的是**渲染服务挂了**。两者该做的事完全不同。
                  #
                  # 判据：只要有镜头渲染失败，**下一个动作就是查出图**，
                  # 所以它压过剧本分类。剧本的裁定仍在 `script_verdict` 里，
                  # 信息没丢，只是 `failure_kind` 回答的是"下一步做什么"。
                  failure_kind=("render-failed" if failed
                                else cycle.failure_kind),
            shot_count=manifest.shot_count, planned_shots=planned,
            rendered=len(batch.rendered), cache_hits=len(batch.cache_hits),
            image_calls=dict(getattr(self, "_image_calls", {}) or {}),
            lipsync=dict(getattr(self, "_lipsync_report", {}) or {}),
            camera=dict(getattr(self, "_camera_plan", {}) or {}),
            scene_cards=dict(getattr(self, "_scene_cards_used", {}) or {}),
            scene_design=dict(getattr(self, "_scene_library", {}) or {}),
            failed=len(failed), total_seconds=manifest.total_seconds,
            manifest=manifest, evidence=evidence, reason=reason,
            failures=failed, video=video, video_path=video_path,
            # ⚠️ **这两个也漏过一次**（2026-10-23 审计 H-19）：
            # H3 片段渲了 2.3 小时、音轨也查了，但构造 `EpisodeResult` 时没传，
            # 报告里 `clipVideo`/`clipAudio` 恒为空 ——
            # 与"没开视频模式"完全一样，而 `:687` 上方那条注释
            # 记的正是同一个坑（`previs`）。**同一个函数，第二次。**
            clip_video=clip_video,
            clip_audio=clip_audio,
            human_gate=_hg,
            characters=self.characters,
            advisory=advisory,
            director=director_info,
            gaffer=lighting_info,
            # ⚠️ 这三个**漏过一次**（2026-10-19）：白模渲了 40 张控制图，
            # 但报告里 `previs` 是空的 —— 因为构造 EpisodeResult 时没传。
            # 表现是「做了但看不见」，与「没做」在报告上完全一样。
            art=art_info,
            schedule=sched_info,
            previs=previs_info,
            compliance=dict(getattr(self, "_compliance_report", {}) or {}),
            continuity=dict(getattr(self, "_continuity_report", {}) or {}),
            delivery_meta=dict(getattr(self, "_delivery_meta", {}) or {}),
            costumes=dict(getattr(self, "_outfits_used", {}) or {}),
            crew=dict(getattr(self, "crew_profile", None) or {}),
            pipeline_graph=str(getattr(self, "_pipeline_graph_path", "") or ""),
            wall_seconds=time.perf_counter() - t0)
