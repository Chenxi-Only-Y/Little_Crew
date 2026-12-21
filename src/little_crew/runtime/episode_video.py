"""Video assembly, post-production and clip validation."""
from __future__ import annotations

import pathlib
from pathlib import Path
from typing import Any
from typing import Mapping
from typing import Sequence
from little_crew.runtime.episode_delivery import (
    EpisodeManifest,
)


class VideoStages:
    def _stage_final(self, picked, per_shot_artifacts):
        """成片：静帧 + 音轨 + 字幕 -> mp4（2026-11-10 抽出）。

        原块整体搬入（未改一行缩进）：它本来就在 `run()` 的 8 空格层级，
        正好是方法体层级 —— 这也是上次抽视觉闸失败的原因（我多此一举重排了缩进）。
        """
        if getattr(self, "final_enabled", False):
            try:
                import json as _jf

                from little_crew.runtime import finalize as _fz

                _wd2 = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
                _imgs, _durs = [], []
                for _s in picked:
                    _nm = (per_shot_artifacts.get(_s.shot_id) or [""])[0]
                    _hit = list(Path(str(_wd2)).rglob(_nm)) if (_wd2 and _nm) else []
                    if _hit:
                        _imgs.append(str(_hit[0]))
                    _durs.append(float(getattr(_s, "duration_sec", 0) or 0))
                _mixp = (Path(str(_wd2)) / "delivery" / "mix.wav") if _wd2 else None
                _srtp = (Path(str(_wd2)) / "delivery" / "subtitles.srt") if _wd2 else None
                _fr = _fz.build(
                    _imgs, picked,
                    str(Path(str(_wd2)) / "delivery" / "episode.mp4"),
                    audio=str(_mixp) if (_mixp and _mixp.is_file()) else "",
                    srt=str(_srtp) if (_srtp and _srtp.is_file()) else "",
                    ffmpeg=getattr(self, "ffmpeg", "") or "ffmpeg",
                    workdir=str(Path(str(_wd2)) / "build"))
                if _wd2:
                    (Path(str(_wd2)) / "delivery" / "final.json").write_text(
                        _jf.dumps(_fr, ensure_ascii=False, indent=2), encoding="utf-8")
                if _fr["ok"]:
                    print(f"  成片：{_fr['videoSeconds']:.1f}s · 字幕 {_fr['subtitles']}"
                          f" · {_fr['size']/1024/1024:.1f} MB"
                          + ("· 音轨补静音 %.1fs" % _fr["audioPadded"]
                             if _fr.get("audioPadded", 0) > 0.05 else ""))
                else:
                    print(f"  ⚠️ 成片失败：{_fr['error']}")
            except Exception as _e_f:                      # noqa: BLE001
                print(f"  ⚠️ 成片未运行：{type(_e_f).__name__}: {_e_f}")

    def video_out_dir(self) -> Path:
        return (self.workdir or Path(".")) / self.video_subdir

    def _assemble_video(
        self,
        manifest: EpisodeManifest,
        artifacts: Mapping[str, Sequence[str]],
    ) -> tuple[Any, Path | None]:
        """把清单编译成合成计划并出片。

        **产物名 → 实际文件的解析由调用方提供**（`resolve_artifact`）——
        产物散落在缓存的分片目录里，视频层不该去猜目录结构。

        合成失败**不影响前面各步的结论**：图已经出了、清单已经产出了，
        视频只是多一种呈现。所以这里捕获异常并返回 `(结果, None)`，
        而不是让整集失败。
        """
        resolver = self.resolve_artifact
        if resolver is None:
            return (None, None)

        from little_crew.runtime.video import (
            FFmpegTools, VideoAssembler, compile_clip_plan)

        try:
            # ---- 产物名兜底：按 shotId 直接找 `assets/shots/<sid>/` ----
            # 2026-11-14 真机：某镜被重画后，清单里的产物名是**缓存层原始名**
            # （`<hash>_C:\...\Temp\...png`），解析器按名找不到 -> 静默少一镜。
            # 事实是文件就在 `assets/shots/<sid>/` 里 —— 名字不该决定能不能出片。
            _man = manifest.as_dict()
            _base = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            _fixed = []
            for _s in (_man.get("shots") or []):
                _names = list(_s.get("artifacts") or [])
                _ok = bool(_names) and resolver(_names[0]) is not None
                if not _ok and _base:
                    _sid = str(_s.get("shotId") or "")
                    _d = Path(str(_base)) / "assets" / "shots" / _sid
                    _hits = sorted(_d.glob("*.png")) if _d.is_dir() else []
                    if _hits:
                        _s["artifacts"] = [str(_hits[0])]
                        _fixed.append(_sid)
            if _fixed:
                print(f"  ↻ 成片产物名兜底：{len(_fixed)} 镜按 shotId 找回"
                      f"（{'、'.join(_fixed[:3])}）")
            plan = compile_clip_plan(
                _man, resolve=resolver,
                width=self.video_width, height=self.video_height)

            # ---- 口型片段覆盖（2026-11-15）----
            # 有「说话视频」的镜头不再用静帧 + Ken Burns；其余镜头不变。
            _ov = dict(getattr(self, "_lipsync_clips", None) or {})
            if _ov and plan.clips:
                from little_crew.runtime.video import (
                    ClipPlan as _ClipPlan,
                    ShotClip as _ShotClip,
                )

                _new_clips = []
                _used = 0
                for _c in plan.clips:
                    _vp = _ov.get(_c.shot_id)
                    if _vp and Path(str(_vp)).is_file():
                        _new_clips.append(_ShotClip(
                            shot_id=_c.shot_id, image=_c.image,
                            duration_sec=_c.duration_sec,
                            camera_movement=_c.camera_movement,
                            width=_c.width, height=_c.height,
                            video=Path(str(_vp))))
                        _used += 1
                    else:
                        _new_clips.append(_c)
                plan = _ClipPlan(clips=tuple(_new_clips), problems=plan.problems)
                print(f"  🎬 成片使用口型片段 {_used}/{len(plan.clips)} 镜")

            # ---- 解析失败重试（2026-11-14：成片 11/12 镜）----
            # 现象：清单 12 镜都带产物名，但编译时有一镜 `resolve()` 返回 None，
            # 于是静默进 `plan.problems`、成片少一镜（56.8s 而非 60s）。
            # Windows 上刚写盘的文件偶发被扫描/索引占用，rglob 会短暂看不到；
            # 这里**重试一次**并把 still unresolved 的写进报告，不再静默。
            if plan.problems:
                import time as _t_retry

                _t_retry.sleep(0.4)
                _plan2 = compile_clip_plan(
                    _man, resolve=resolver,
                    width=self.video_width, height=self.video_height)
                if len(_plan2.clips) > len(plan.clips):
                    if _ov and _plan2.clips:
                        from little_crew.runtime.video import (
                            ClipPlan as _ClipPlan,
                            ShotClip as _ShotClip,
                        )
                        _Plan2Clips = [
                            _ShotClip(shot_id=_c.shot_id, image=_c.image,
                                      duration_sec=_c.duration_sec,
                                      camera_movement=_c.camera_movement,
                                      width=_c.width, height=_c.height,
                                      video=Path(str(_ov[_c.shot_id])))
                            if (_ov.get(_c.shot_id) and Path(str(_ov[_c.shot_id])).is_file())
                            else _c
                            for _c in _plan2.clips
                        ]
                        _plan2 = _ClipPlan(clips=tuple(_Plan2Clips), problems=_plan2.problems)
                    print(f"  ↻ 成片计划重试：{len(plan.clips)} → {len(_plan2.clips)} 镜"
                          f"（产物解析延迟）")
                    plan = _plan2
            if plan.problems:
                print(f"  ⚠️ 成片计划有 {len(plan.problems)} 个问题（这些镜不进成片）："
                      f"{'；'.join(plan.problems[:3])}")
            try:
                import json as _j_vp

                _wd_vp = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
                if _wd_vp:
                    _d_vp = Path(str(_wd_vp)) / "delivery"
                    _d_vp.mkdir(parents=True, exist_ok=True)
                    (_d_vp / "video_plan.json").write_text(_j_vp.dumps(
                        {"kind": "video.plan", "clips": len(plan.clips),
                         "problems": list(plan.problems)}, ensure_ascii=False, indent=2),
                        encoding="utf-8")
            except Exception:                                 # noqa: BLE001
                pass
            if not plan.clips:
                return (None, None)

            out_dir = self.video_out_dir()
            out_dir.mkdir(parents=True, exist_ok=True)
            out = out_dir / self.video_filename
            asm = VideoAssembler(FFmpegTools(), workdir=out_dir)
            res = asm.assemble(plan, out)
            return (res, res.out_path if res.ok else None)
        except Exception as exc:                              # noqa: BLE001
            # 合成是**附加价值**，不是主链路的必要条件 —— 不让它毁掉整集记录
            return ({"error": f"{type(exc).__name__}: {exc}"}, None)

    def _run_post_production(self, picked, *, engine: str = "") -> dict:
        """后期统筹：产出 `post.plan`（字幕/转场/BGM/音轨策略/响度）。

        **不阻断**：拿不到计划就用代码里的默认值（成片照出）。
        """
        self._post_plan = {}
        impls = getattr(self.orch, "_impls", {}) or {}
        if "post_production" not in impls:
            return {}
        try:
            out = self.orch.run_stage(
                "post_production", "post.plan",
                {"shot.list": list(picked),
                 "script.final": getattr(self, "_script_text_for_post", "") or "",
                 "nativeAudio": bool(getattr(self, "native_audio", False)),
                 "engine": engine})
        except Exception as exc:                              # noqa: BLE001
            print(f"  ⚠️ 后期统筹未运行：{type(exc).__name__}: {exc}")
            return {}
        plan = self.orch.blackboard.value("post.plan")
        if not isinstance(plan, dict):
            plan = ((getattr(getattr(out, "result", None), "output", None) or {})
                    .get("post.plan"))
        if not isinstance(plan, dict):
            return {}
        self._post_plan = plan
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        if wd:
            (_d := Path(str(wd)) / "delivery").mkdir(parents=True, exist_ok=True)
            (_d / "post.plan.json").write_text(
                __import__("json").dumps(plan, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8")
        sub = plan.get("subtitle") or {}
        print(f"  后期统筹：音轨 {plan.get('audioStrategy')} · "
              f"字幕约 {sub.get('estimatedCount')} 条（{sub.get('maxCharsPerLine')}字/行）· "
              f"响度目标 {plan.get('loudness', {}).get('targetLufs')} LUFS")
        return plan

    def _render_clip_stage(self, per_shot: Any, *,
                          on_progress: Any = None) -> dict[str, Any]:
        """`run()` 里的第二段：静帧 -> 片段 -> 拼成成片。

        `per_shot`：`{shotId: 产物}`（`run()` 里那份）。值可能是路径、
        字节或对象 —— 所以用 `_still_path()` 统一转成路径。

        ## 三重失败都不覆盖前一步的结论

        片段没出来，**静帧成片仍然有效** —— 所以这里只返回状态，
        不抛、不改 `ok`。但**失败必须看得见**（`{"ok": False, "reason": ...}`）。
        """
        try:
            # ⚠️ **开跑前先确认 ffmpeg 可用**（见 `_ffmpeg_status` 的说明）。
            # 一镜 331 秒 —— 绝不能让"缺 ffmpeg"在最后一步才暴露。
            _exe, _ok_ff, _why_ff = self._ffmpeg_status()
            if not _ok_ff:
                return {"ok": False, "reason": _why_ff, "clips": [],
                        "audio": {"ok": False, "reason": _why_ff}}

            stills: dict[str, Any] = {}
            for sid, art in (per_shot or {}).items():
                path = self._still_path(art)
                if path is not None:
                    stills[sid] = path
            if not stills:
                return {"ok": False, "reason": "没有可用的静帧路径"}

            self._clip_shots = list(getattr(self, "_shots_for_clips", ()) or ())
            prompts = dict(getattr(self, "_prompts_seen", {}) or {})
            res = self.render_video_stage(
                stills, prompts, seconds=self.video_seconds,
                on_progress=on_progress)
            if not res.get("ok"):
                return {"ok": False, "reason": res.get("reason") or "片段渲染失败",
                        "clips": list(res.get("clips") or {}),
                        "failures": res.get("failures") or []}

            # 落盘 + 拼成成片
            from little_crew.runtime.h3_video import concat_clips

            outdir = pathlib.Path(getattr(self, "_workdir", None) or ".")
            clipdir = outdir / "clips"
            clipdir.mkdir(parents=True, exist_ok=True)
            paths: list[pathlib.Path] = []
            for sid, blob in (res.get("clips") or {}).items():
                dst = clipdir / f"{sid}.mp4"
                dst.write_bytes(blob)
                paths.append(dst)
            if not paths:
                return {"ok": False, "reason": "片段为空"}

            full = clipdir / "full_clips.mp4"
            try:
                concat_clips(self._ffmpeg(), paths, full, workdir=clipdir)
            except Exception as e:                            # noqa: BLE001
                # ⚠️ **异常分支不要引用后面才赋值的变量**
                # （第一版在这里写 `"audio": audio`，而 `audio` 在下面才创建 ->
                #   `UnboundLocalError`，把 1.75 小时的整集跑挂在了最后一步。）
                return {"ok": False,
                        "reason": f"合片失败 {type(e).__name__}: {e}"[:160],
                        "clips": [str(x) for x in paths]}
            # 合片自身也查一次（-c copy 通常保住音轨，但**不假设**）
            audio = self._check_clip_audio(paths + [full])
            return {"ok": bool(audio.get("ok")), "path": str(full),
                    "clips": [str(x) for x in paths], "audio": audio,
                    "reason": ("" if audio.get("ok")
                               else str(audio.get("reason") or ""))}
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"[:160]}

    def _check_clip_audio(self, paths: list[Any]) -> dict[str, Any]:
        """对**真片段**逐条检查音轨（V3，2026-10-18）。

        ## 为什么放在渲染之后，而不是门禁里

        门禁在静帧阶段跑，**那时片段还不存在** —— 没法检查"有没有音轨"。
        所以音轨检查必须在片段产出后**再走一遍**。

        ## 为什么判据是 `hard`

        M3 的定义是"成片**含音轨**"。没有音轨的片段 = M3 没达成。
        所以缺音轨**让交付失败**（`ok=False`），而不是只留个 warning。

        `_missing()` 的规矩照旧：**取不到观测 ≠ 通过**。
        """
        from little_crew.review.observe import measure_artifact
        from little_crew.review.ops import audio_track_present

        def resolve(name: str) -> Any:
            for q in paths:
                qp = pathlib.Path(str(q))
                if qp.name == name:
                    return qp
            return None

        rows: list[dict[str, Any]] = []
        for q in paths:
            qp = pathlib.Path(str(q))
            try:
                probe = measure_artifact(qp.name, resolve)
                verdict = audio_track_present({}, probe)
                rows.append({
                    "clip": qp.name,
                    "container": probe.get("container"),
                    "hasVideo": probe.get("hasVideo"),
                    "hasAudio": probe.get("hasAudio"),
                    "passed": bool(verdict.passed),
                    "detail": str(verdict.detail)[:160],
                })
            except Exception as e:                            # noqa: BLE001
                rows.append({"clip": qp.name, "container": None,
                             "hasVideo": None, "hasAudio": None,
                             "passed": False,
                             "detail": f"{type(e).__name__}: {e}"[:160]})
        failed = [r for r in rows if not r["passed"]]
        return {"ok": not failed, "clips": rows,
                "passed": len(rows) - len(failed), "failed": len(failed),
                "reason": ("" if not failed else
                           f"{len(failed)} 个片段缺音轨 —— M3 要求成片含音轨")}

    def _still_path(self, art: Any) -> Any:
        """把一镜的产物转成**文件路径**（H3 要的是一个真实文件）。

        ⚠️ `per_shot_artifacts[shot]` 是**列表**（产物引用），不是单个值。
        第一版只认单个值，于是每一镜都返回 None、全部被跳过，
        **而失败又被吞掉了** —— 表现是"视频模式开了但什么都没发生"。
        （2026-10-18 真机跑 105 秒就"跑通"，比预期 660 秒短得多，才露的馅。）

        认的顺序：序列 -> 第一个能用的；Path；`.path`；形如路径的字符串。
        """
        if art is None:
            return None
        # 列表/元组：逐个试，取第一个能转的
        if isinstance(art, (list, tuple)):
            for item in art:
                got = self._still_path(item)
                if got is not None:
                    return got
            return None
        if isinstance(art, pathlib.PurePath):
            return art
        cand = getattr(art, "path", None)
        if cand:
            return cand
        if isinstance(art, (str, bytes)):
            s = art.decode("utf-8", "replace") if isinstance(art, bytes) else art
            if not s or len(s) >= 400:
                return None
            # 有分隔符 -> 当路径直接给
            if "/" in s or "\\" in s:
                return s
            # ⚠️ **裸文件名必须解析成真实路径**（2026-10-18 真机事故）。
            #
            # 产物引用里存的是**文件名**（如 `f8781a7e_img_...png`），真文件在
            # 缓存的哈希分片目录里。直接把它交给 H3 会得到：
            #     RuntimeError: image_path 不存在：f8781a7e_img_....png
            # 因为那是相对**服务端 CWD** 找的，而文件根本不在那儿。
            #
            # 调用方已经提供了 `resolve_artifact`（demo 里就是 `_resolve`），
            # 用它把名字换成 Path —— **自己猜目录结构是不对的**。
            if s.lower().endswith((".png", ".jpg", ".jpeg", ".webp")):
                resolver = getattr(self, "resolve_artifact", None)
                if callable(resolver):
                    try:
                        got = resolver(s)
                    except Exception:                         # noqa: BLE001
                        got = None
                    if got is not None:
                        return got
                return None
        return None

    def _ffmpeg_status(self) -> tuple[str, bool, str]:
        """解析 ffmpeg 并**确认它真的能跑**。返回 `(可执行值, 可用, 原因)`。

        ## 为什么要有这个（2026-10-18）

        `alpha.73` 那轮整集视频跑完 **677.9 秒**之后，合片才炸在一个
        import 名字上。这次排整集（≈2.3 小时）前做前置检查，又发现
        **ffmpeg 根本不在 PATH、`FFMPEG` 环境变量也是空的** ——
        若没查，那 2.3 小时会全部白花在最后一步。

        > **贵的动作之前，先跑便宜的检查。**
        > 这句话在上一次已经写过一遍了 —— 这次把它**写进代码**，
        > 而不是指望下次记得。

        所以 `_render_clip_stage` 在**渲染第一镜之前**就调这里：
        不可用就直接失败，一秒钟都不浪费。
        """
        import shutil as _shutil

        from little_crew.config import env_value

        try:
            cand = str(env_value("FFMPEG", "") or "").strip()
        except Exception:                                     # noqa: BLE001
            cand = ""
        if cand:
            if pathlib.Path(cand).is_file():
                return cand, True, ""
            if _shutil.which(cand):
                return cand, True, ""
            return cand, False, (f"FFMPEG={cand!r} 既不是文件也不在 PATH 里")
        found = _shutil.which("ffmpeg")
        if found:
            return found, True, ""
        return "ffmpeg", False, (
            "找不到 ffmpeg —— 设 `FFMPEG` 环境变量指向可执行文件，"
            "或把 ffmpeg 加进 PATH。**这条在开跑前就要过，"
            "不要等到 2 小时后的合片步骤。**")

    def _ffmpeg(self) -> Any:
        """取 ffmpeg 可执行文件。**不猜路径就报错**，不静默用系统 PATH。"""
        return self._ffmpeg_status()[0]

    # ---- V1：video_mode 的第二段（2026-10-18）--------------------------
    #
    # ## 为什么是"第二段"而不是"整个 video_mode"
    #
    # `minimax-h3` 的 `body_template` **强制要 `image_path`** —— 它是图生视频。
    # 所以主流程要出视频，必须两段：先出静帧，再动画化。
    # 而 `_values(ir)` 在渲染前拿不到 `image_path`（那时静帧还不存在）。
    #
    # **所以 V1 只做第二段**：吃**已有**的静帧，把它们动画化。
    # 这样成本可控（2 镜 ≈ 12 分钟），且不触碰已跑通的静帧链路。
    #
    # 设计见 `docs/00-项目策划书.md` §5.10.15.1。

    def render_video_stage(
        self,
        stills: Mapping[str, Any],
        prompts: Mapping[str, str],
        *,
        seconds: float = 2.0,
        steps: int = 8,
        seed_base: int = 0,
        width: int = 640,
        height: int = 384,
        on_progress: Any = None,
    ) -> dict[str, Any]:
        """把**已有静帧**动画化成片段（`video_mode` 的第二段）。

        `stills`：`{shotId: 静帧路径}`；`prompts`：`{shotId: 提示词}`。

        返回：`{"ok", "clips": {shotId: bytes}, "failures", "backend", "reason"}`。

        ## 失败语义（这里最容易写错）

        | 情况 | 返回 |
        |---|---|
        | 拿不到本地后端 | `ok=False`，`reason` 说明**不退回付费 API** |
        | 全部镜头成功 | `ok=True` |
        | 部分成功 | `ok=False`，**但 `clips` 保留成功的** —— 半成品有用 |
        | 缺静帧或缺提示词 | 跳过该镜并记进 `failures`（**不静默丢**） |
        """
        # ---- 摄影职位（`camera_operator`，2026-11-08 接）----
        #
        # 名册声明 `shot.image -> shot.video`。默认关闭（`LITTLE_CREW_CLIPS_AGENT=1`
        # 才走），因为现有 H3 路径带提示词/重试/硬上限，换掉风险大。
        # 走职位时把**文件读成 bytes**，与下面 `clips: {shotId: bytes}` 的契约一致。
        import os as _os_ca

        if _os_ca.environ.get("LITTLE_CREW_CLIPS_AGENT") == "1" and \
                "camera_operator" in (getattr(self.orch, "_impls", {}) or {}):
            try:
                _outdir = Path(str(getattr(self, "_workdir", None) or ".")) / "clips"
                _ca = self.orch.run_stage(
                    "camera_operator", "shot.video",
                    {"shot.list": list(getattr(self, "_clip_shots", ()) or ()),
                     "images": dict(stills), "outDir": str(_outdir)})
                if getattr(_ca, "ok", False):
                    _cv = self.orch.blackboard.value("shot.video") or {}
                    _clips, _fails = {}, []
                    for _c in (_cv.get("clips") or ()):
                        try:
                            _clips[str(_c["shotId"])] = Path(str(_c["path"])).read_bytes()
                        except Exception:                      # noqa: BLE001
                            _fails.append({"shotId": str(_c.get("shotId")),
                                           "reason": "读不到片段文件"})
                    if _clips:
                        print(f"  摄影（camera_operator）：{len(_clips)} 段")
                        return {"ok": not _fails, "clips": _clips,
                                "failures": _fails,
                                "backend": _cv.get("backend", ""),
                                "reason": "" if not _fails else "部分片段失败"}
            except Exception as _e_ca:                          # noqa: BLE001
                print(f"  ⚠️ camera_operator 未运行：{type(_e_ca).__name__}: {_e_ca}")

        from little_crew.runtime.h3_video import (
            VideoShot,
            h3_backend,
            render_videos,
        )
        from little_crew.agent.shot_direction import video_prompt
        from little_crew.models.registry import native_audio_for

        backend = h3_backend()
        if backend is None:
            # ⚠️ **绝不静默退回付费 API**（`alpha.52` 的不变式）。
            # 否则"本地服务没起"会变成"账单悄悄变了"。
            return {"ok": False, "clips": {}, "failures": [],
                    "backend": None,
                    "reason": ("拿不到本地 H3 后端 —— 本地服务未起或通道不可用。"
                               "**不退回付费 API。**")}

        shots: list[Any] = []
        skipped: list[dict[str, Any]] = []
        shot_specs = {shot.shot_id: shot.as_dict() for shot in (getattr(self, "_clip_shots", ()) or ())
                      if hasattr(shot, "as_dict")}
        native_audio = bool(native_audio_for("minimax-h3").get("nativeAudio"))
        for sid, path in (stills or {}).items():
            prompt = str((prompts or {}).get(sid) or "").strip()
            if not prompt:
                skipped.append({"shotId": sid, "why": "没有提示词"})
                continue
            if path is None:
                skipped.append({"shotId": sid, "why": "没有静帧"})
                continue
            if sid in shot_specs:
                prompt = video_prompt(prompt, shot_specs[sid], seconds=seconds, native_audio=native_audio)
            shots.append(VideoShot(shot_id=sid, prompt=prompt,
                                   image_path=path, width=width, height=height))
        if not shots:
            return {"ok": False, "clips": {}, "failures": skipped,
                    "backend": {"endpoint": backend.endpoint},
                    "reason": "没有可动画化的镜头（缺静帧或缺提示词）"}

        from little_crew.runtime.progress import cancel_requested as _cr_vi
        _wd_vi = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        _cancel_vi = (lambda: _cr_vi(_wd_vi)) if _wd_vi else None
        ok, failures = render_videos(
            self.renderer, backend, shots, seconds=seconds, steps=steps,
            seed_base=seed_base, on_progress=on_progress, cancel=_cancel_vi)
        return {
            "ok": bool(ok) and not failures,
            "clips": dict(ok or {}),
            "failures": list(failures or ()) + skipped,
            "backend": {"endpoint": backend.endpoint, "path": backend.path},
            "reason": ("" if (ok and not failures)
                       else f"{len(failures or ())} 个镜头失败"),
        }
