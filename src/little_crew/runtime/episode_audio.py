"""Score, native audio, dialogue and lip synchronization."""
from __future__ import annotations

import pathlib
from pathlib import Path
from typing import Any
from little_crew.runtime.episode_delivery import (
    StopRequested,
)


class AudioStages:
    def _stage_music(self, picked, out_dir, ffmpeg):
        """决定用哪条音乐床（2026-11-10 抽出）。

        优先 composer 职位产物，失败退回内联；返回 `(bed, film_seconds)`。
        这段原来在 run() 里缩进 24 层，光对齐就能改错。
        """
        from little_crew.runtime import music_stage as _ms

        directions = [shot.direction for shot in picked if getattr(shot, "direction", None)]
        if directions and not any(direction.get("music") for direction in directions):
            return {"path": "", "source": "", "note": ""}, _ms.film_seconds(picked)
        bed = _ms.resolve_bed(orch=self.orch, shots=picked, out_dir=out_dir,
                              ffmpeg=ffmpeg or "ffmpeg")
        film_s = float(bed.get("requestedSeconds") or _ms.film_seconds(picked))
        if bed.get("via") in ("composer", "audio_engineer"):
            print(f"  配乐（composer）："
                  f"{float(bed.get('seconds') or 0):.1f}s"
                  f" · {bed.get('source') or ''}")
        elif bed.get("note"):
            print(f"  ⚠️ 音乐床：{bed['note']}")
        return bed, film_s

    def _video_native_audio(self) -> dict:
        """当前视频通道是否**原生输出音轨**（有则不需要外部 TTS）。

        模型来源优先级：`self.video_model` > `LITTLE_CREW_VIDEO_MODEL`。
        未知 -> `nativeAudio=False`（按需要 TTS 处理，**不猜**）。
        """
        import os as _os_na

        mid = (str(getattr(self, "video_model", "") or "")
               or str(_os_na.environ.get("LITTLE_CREW_VIDEO_MODEL", "") or ""))
        if not mid and getattr(self, "video_mode", False):
            # 视频模式默认走 H3（它原生带音频）；真实模型仍以显式声明优先
            mid = "minimax-h3"
        try:
            from little_crew.models.registry import native_audio_for

            return native_audio_for(mid)
        except Exception:                                     # noqa: BLE001
            return {"modelId": mid, "nativeAudio": False, "checked": False}

    def _stage_voice(self, picked, shots, script_draft, per_shot_artifacts):
        """配音 + 配乐 + 混流（2026-11-10 抽出）。

        原块整体搬入（含：释放 ComfyUI 显存 → 音色 → 对白编辑 → 配音轨 →
        音乐床 → 混流 + 字幕），**未改一行缩进** —— 它本来就是 `run()` 的
        8 空格层级，正好是方法体层级。
        """
        # ⚠️ 工作目录必须在方法内自取（2026-11-10）：
        # 这段原来在 run() 里，`_wd` 是上游先定义的；抽出方法后它就不在作用域了 ——
        # 真跑报 `UnboundLocalError: cannot access local variable '_wd'`，
        # 而**音色只剩"造音色未运行"一行提示**，配音照样能跑（用已有音色），
        # 单测全绿也发现不了。同类坑今晚第二次（上次是 `_wdv`）。
        _wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)

        # ---- 视频模型原生音频（2026-11-16）：有就不起 TTS ----
        _na = self._video_native_audio()
        self._voice_native = _na
        if getattr(self, "voice_enabled", False) and _na.get("nativeAudio"):
            self._voice_rows = []
            self._voice_plan = {
                "kind": "voice.plan", "skipped": True,
                "source": "video-native-audio",
                "model": _na.get("modelId", ""),
                "reason": "视频模型原生输出音轨，不需要外部 TTS",
            }
            print(f"  配音：跳过外部 TTS（{_na.get('modelId')} 原生音频）")
            return

        # 配音前探活（2026-11-11）：EF26/EF28 各有 1~2 句失败，
        # 事后**手动重调同一句就成功** —— 是 TTS 后端瞬时不可用。
        # 探一次，不可用就等 10 秒再试（仍失败就照常跑，失败会落进 rows）。
        from little_crew.runtime import tts_breeze as _tts_v

        tts_endpoint = _tts_v.server_endpoint()
        if getattr(self, "voice_enabled", False) and tts_endpoint:
            try:
                import time as _t_v
                import urllib.request as _ur_v
                _ep_v = tts_endpoint + "/health"
                _ok_v = False
                for _try_v in range(1, 3):
                    try:
                        with _ur_v.urlopen(_ep_v, timeout=5) as _r_v:
                            _ok_v = getattr(_r_v, "status", 0) == 200
                    except Exception:                        # noqa: BLE001
                        _ok_v = False
                    if _ok_v:
                        break
                    print(f"  ⏳ TTS 探活失败（第 {_try_v} 次），等 5 秒…")
                    _t_v.sleep(5)
                if not _ok_v:
                    print("  ⚠️ TTS 后端不可用 —— 配音很可能出现失败句")
                else:
                    # **暖机一句**（2026-11-11）：EF26/EF28/EF30 失败的都是
                    # S01 的第一句，且重试 3 次都失败 —— 这是 TTS **冷启动**
                    # 把首次合成就吞了（模型加载）。先拿一句丢弃的试音把
                    # 冷启动吃掉，别让第一句真实台词承担它。
                    try:
                        import tempfile as _tf_v

                        _warm = _tf_v.NamedTemporaryFile(
                            suffix=".wav", delete=False).name
                        for _w_try in range(1, 4):
                            _wr = _tts_v.synth("试音。", _warm, voice="girl")
                            if _wr.get("ok") and pathlib.Path(_warm).is_file():
                                print(f"  🔥 TTS 暖机完成（第 {_w_try} 次）")
                                break
                            print(f"  ⏳ TTS 暖机失败（第 {_w_try} 次），等 5 秒…")
                            _t_v.sleep(5)
                        try:
                            pathlib.Path(_warm).unlink(missing_ok=True)
                        except Exception:                    # noqa: BLE001
                            pass
                    except Exception as _e_warm:             # noqa: BLE001
                        print(f"  ⚠️ TTS 暖机未运行：{type(_e_warm).__name__}: {_e_warm}")
            except Exception:                                # noqa: BLE001
                pass

        # ---- 配音轨（§3.11，2026-11-06）----
        #
        # 只在 `--voice` 打开时跑：一句台词约 3~4 秒（本机 breeze），
        # 默认关闭以免拖慢普通验证。
        # ---- 配音前释放 ComfyUI 显存（2026-11-09）----
        #
        # 实测：ComfyUI 渲完仍占 4~6GB；此时音频后端会回落/抖动 ——
        # TTS server 实测从 0.9s/句 退化到 65~90s/句。渲染已结束，显存该还。
        try:
            import os as _os_vr
            import urllib.request as _ur_vr

            if (_os_vr.environ.get("LITTLE_CREW_FREE_VRAM") or "1") != "0":
                _req = _ur_vr.Request(
                    "http://127.0.0.1:8188/free",
                    data=b'{"unload_models": true, "free_memory": true}',
                    headers={"Content-Type": "application/json"},
                    method="POST")
                with _ur_vr.urlopen(_req, timeout=8) as _r_vr:
                    if _r_vr.status == 200:
                        print("  已释放 ComfyUI 显存（给配音腾地方）")
        except Exception:                                     # noqa: BLE001
            pass                                              # 释放失败不影响配音

        if getattr(self, "voice_enabled", False):
            try:
                import json as _jv

                from little_crew.governance.voice_cast import cast as _cast
                from little_crew.runtime import tts_breeze as _tts
                from little_crew.runtime import voice_track as _vt

                _chars = sorted({str(c) for sc in (script_draft.scenes or ())
                                 for c in (sc.get("characters") or ()) if str(c)})
                _sheets = {}
                for _c in _chars:
                    _sp = Path("assets") / "characters" / _c / "sheet.json"
                    if _sp.is_file():
                        try:
                            _sheets[_c] = _jv.loads(_sp.read_text(encoding="utf-8"))
                        except Exception:                  # noqa: BLE001
                            _sheets[_c] = {}
                _have = _tts.list_voices()
                # ---- 缺音色就**自己造**（2026-11-08）----
                # 分工：设定来自角色表（LLM 可覆盖），物化交给 TTS 的试音。
                # 不再需要人给参考音。
                if getattr(self, "forge_voices", True):
                    try:
                        from little_crew.runtime import voice_forge as _vf
                        from little_crew.governance.voice_design import (
                            from_sheet as _vfs, slug as _vslug)

                        _need = [c for c in _chars
                                 if _vslug(c) not in set(_have)
                                 and c not in set(_have)]
                        if _need:
                            _specs = {c: _vfs(_sheets.get(c) or {}) for c in _need}
                            _fr = _vf.forge_all(
                                _specs, synth=_tts.synth,
                                workdir=str(Path(str(_wd)) / "delivery" / "voices")
                                if _wd else None)
                            if _fr["count"]:
                                print(f"  已造音色 {_fr['count']} 个"
                                      f"（{', '.join(x['name'] for x in _fr['forged'])}）")
                            if _fr["failed"]:
                                print(f"  ⚠️ 音色失败 {len(_fr['failed'])} 个")
                            _have = _tts.list_voices()
                    except Exception as _e_fg:                # noqa: BLE001
                        print(f"  ⚠️ 造音色未运行：{type(_e_fg).__name__}: {_e_fg}")
                _cast_map = _cast(_chars, _sheets, _have)
                # 音频打回（2026-11-24）：换 TTS 种子，让同一句台词真的重新合成。
                # `voice_track.build` 会把 cast_map 里的 seed 传给合成后端；
                # 不换种子时，同一文本的 TTS 输出是确定性的 —— 打回等于没打回。
                _vseed = getattr(self, "voice_rework_seed", None)
                if _vseed:
                    from little_crew.runtime.stage_resume import seed_cast_map as _seed_cast

                    _seeded = _seed_cast(_cast_map, _vseed)
                    if _seeded:
                        print(f"  ↻ 音频打回：{_seeded} 个角色换种子重新合成")
                # ---- 对白编辑（`dialogue_editor`）—— 2026-11-08 首次接上 ----
                #
                # 名册早就声明 `script.final -> shot.voice`，但从未被调用，
                # 配音是在这里**内联算**的：产物不可审、策略不可换。
                # 现在优先用职位的产物；没绑定时退回内联（行为不变）。
                _voice_plan = None
                try:
                    _impls_v = getattr(self.orch, "_impls", {}) or {}
                    voice_agent = "dialogue_editor" if "dialogue_editor" in _impls_v else "audio_engineer"
                    if voice_agent in _impls_v:
                        _jv_out = self.orch.run_stage(
                            voice_agent, "shot.voice",
                            {"script.final": script_draft})
                        if getattr(_jv_out, "ok", False):
                            _voice_plan = self.orch.blackboard.value("shot.voice")
                            if _voice_plan is not None:
                                print(f"  对白编辑：{_voice_plan.get('lineCount', 0)} 句 · "
                                      f"计划 {_voice_plan.get('totalSeconds', 0):.1f}s")
                        else:
                            print(f"  ⚠️ 对白编辑未产出：{_jv_out.error}")
                except Exception as _e_de:                     # noqa: BLE001
                    print(f"  ⚠️ 对白编辑未运行：{type(_e_de).__name__}: {_e_de}")

                # 台词来源**优先结构化字段** `dialogue`（2026-11-06 加），
                # 没有才退回正则抽正文 —— 并在每条上记 `source`，便于统计。
                _lines = []
                for _sc in (script_draft.scenes or ()):
                    _sid = str(_sc.get("scene_id") or _sc.get("id") or "")
                    _known = {str(c) for c in (_sc.get("characters") or ()) if str(c)}
                    _dia = _sc.get("dialogue") or []
                    if _dia:
                        for _d in _dia:
                            _lines.append({"character": str(_d.get("character") or ""),
                                           "text": str(_d.get("line") or ""),
                                           "sceneId": _sid, "source": "dialogue"})
                    else:
                        for _d in _vt.parse_dialogue(str(_sc.get("text") or ""),
                                                     known=_known or None):
                            _lines.append({**_d, "sceneId": _sid, "source": "regex"})
                if _voice_plan and _voice_plan.get("lines"):
                    # 用职位的产物替换内联结果：句序、情绪、估时都来自 `shot.voice`
                    _lines = [{"character": str(x.get("character") or ""),
                               "text": str(x.get("text") or ""),
                               "sceneId": str(x.get("sceneId") or ""),
                               "emotion": str(x.get("emotion") or ""),
                               "plannedSeconds": float(x.get("estimateSeconds") or 0),
                               "source": voice_agent}
                              for x in _voice_plan["lines"]]
                _wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
                _vdir = (Path(str(_wd)) / "delivery" / "voice") if _wd else None
                # 全部合成（0 = 不截断）：一集 30+ 句也就多花 ~2 分钟，
                # 但成片不会出现"大半是静音"（163s 里 145s 静音那次）。
                from little_crew.runtime.progress import cancel_requested as _cr_vo
                _wd_vo = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
                _cancel_vo = (lambda: _cr_vo(_wd_vo)) if _wd_vo else None
                _trk = _vt.build(_lines, shots, synth=_tts.synth,
                                 cast_map=_cast_map, out_dir=_vdir,
                                 max_lines=0, cancel=_cancel_vo)
                if _trk.get("cancelled"):
                    raise StopRequested("收到取消标记（CANCEL）：逐句配音已停止")
                # 2026-11-15：口型通道要靠「镜 -> 对白 wav」映射，把音轨行留一份
                try:
                    self._voice_rows = list((_trk or {}).get("utterances") or [])
                except Exception:                             # noqa: BLE001
                    self._voice_rows = []
                if _wd:
                    _vo = Path(str(_wd)) / "delivery"
                    _vo.mkdir(parents=True, exist_ok=True)
                    (_vo / "voice_used.json").write_text(
                        _jv.dumps(_trk, ensure_ascii=False, indent=2),
                        encoding="utf-8")
                # 诊断：抽不到台词时，把"角色名单 + 正文样例"打出来 ——
                # 否则只能看到"0 句"，不知道为什么（2026-11-06 踩过）。
                if not _lines and getattr(self, "voice_debug", False):
                    print(f"  [配音诊断] 场数 {len(script_draft.scenes or ())}"
                          f" · 角色名单 {_chars}")
                    for _sc in (script_draft.scenes or ())[:2]:
                        print(f"    {_sc.get('scene_id')} chars={_sc.get('characters')}"
                              f" text={str(_sc.get('text') or '')[:80]!r}")
                # ---- 混流：字幕 + 环境音（BGM 无素材就明确跳过）----
                try:
                    from little_crew.runtime import mixdown as _mx

                    # **按镜头起点排台词**（2026-11-08）：不这样做的话 24 句会被
                    # 摞成一条连续旁白带 —— 画面在切镜、声音不跟着切，
                    # 表现就是「字幕对不上 + 镜头衔接怪 + 语气生硬」。
                    _offsets, _acc = {}, 0.0
                    for _s3 in picked:
                        _offsets[str(_s3.shot_id)] = round(_acc, 3)
                        _acc += float(getattr(_s3, "duration_sec", 0) or 0)
                    _rows = _mx.plan(_trk["utterances"], shot_offsets=_offsets)
                    if _wd and _rows:
                        _sub = Path(str(_wd)) / "delivery"
                        # 字幕开关（P1）：默认开；关掉就不写 subtitles.srt，成片也不烧字幕
                        if getattr(self, "subtitles_enabled", True):
                            (_sub / "subtitles.srt").write_text(
                                _mx.srt(_rows), encoding="utf-8")
                        _bed, _film_s = self._stage_music(
                            picked, _sub,
                            getattr(self, "ffmpeg", "") or "ffmpeg")
                        # 响度归一（EBU R128）：默认开，`LITTLE_CREW_LOUDNORM=0` 可关。
                        # 混流后统一到 -16 LUFS —— 峰值只管"最响那一下"，
                        # 听感一致要靠积分响度。
                        import os as _os_ln

                        _ln_attr = getattr(self, "loudnorm_enabled", None)
                        _ln_on = ((_os_ln.environ.get("LITTLE_CREW_LOUDNORM") or "1") != "0"
                                  if _ln_attr is None else bool(_ln_attr))
                        _mix = _mx.build(
                            _rows, str(_sub / "mix.wav"),
                            ffmpeg=getattr(self, "ffmpeg", "") or "ffmpeg",
                            ambient=True,
                            bgm=str(_bed.get("path") or ""),
                            total_seconds=_film_s,
                            loudnorm=_ln_on)
                        _mix["bgmSource"] = str(_bed.get("source") or "")
                        (_sub / "mix.json").write_text(
                            _jv.dumps({k: v for k, v in _mix.items()
                                       if k != "command"},
                                      ensure_ascii=False, indent=2),
                            encoding="utf-8")
                        if _mix["ok"]:
                            print(f"  混流：{_mix['seconds']:.1f}s · "
                                  f"峰值 {_mix['peakDb']:.1f} dBFS · "
                                  f"字幕 {len(_rows)} 条"
                                  + (f" · 响度 {_mix.get('lufs', 0):.1f} LUFS"
                                     f"（目标 {_mix.get('targetLufs', 0):.0f}）"
                                     if _mix.get("loudnessNormalized") else "")
                                  + ("· ⚠️ 削波" if _mix.get("clipped") else ""))
                        else:
                            print(f"  ⚠️ 混流失败：{_mix['error']}")
                except StopRequested:
                    raise
                except Exception as _e_mx:                # noqa: BLE001
                    print(f"  ⚠️ 混流未运行：{type(_e_mx).__name__}: {_e_mx}")
                _rep = _trk["report"]
                print(f"  配音：{len(_trk['utterances'])} 句"
                      f"（台词抽出 {len(_lines)} · 丢弃 {len(_trk['dropped'])}）"
                      f" · 失败 {_rep['failed']} · 对齐均差 {_rep['align']['meanAbs']}s")
            except StopRequested:
                raise
            except Exception as _e_v:                          # noqa: BLE001
                print(f"  ⚠️ 配音未运行：{type(_e_v).__name__}: {_e_v}")

    def _stage_lipsync(self, picked, per_shot_artifacts) -> None:
        """口型视频通道（2026-11-15）：静帧 + 对白 → 说话片段。

        只对**同时满足**的镜头生效：有对白音轨、有可解析静帧、
        （默认）景别为特写/近景。产物落 `assets/lipsync/<sid>.mp4`，
        成片合成时用 `self._lipsync_clips` 覆盖该镜的静帧。

        **失败不阻断整集**：口型是增强能力，静帧成片仍然有效；
        每一镜的 ok/费用/错误都写进 `delivery/lipsync.json`。
        """
        self._lipsync_report = {"kind": "lipsync.report", "enabled": False}
        self._lipsync_clips: dict[str, str] = {}
        if not getattr(self, "lipsync_enabled", False):
            return
        rep = self._lipsync_report
        rep["enabled"] = True
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        if not wd:
            rep["error"] = "没有 workdir"
            return
        _na_ls = self._video_native_audio()
        if _na_ls.get("nativeAudio"):
            rep["error"] = (f"视频模型 {_na_ls.get('modelId')} 原生输出音轨，"
                            "口型由视频通道负责，不走 TTS 口型通道")
            print("  口型通道：跳过（视频原生音频）")
            return
        try:
            from little_crew.runtime import lipsync as _ls

            ok_avail, why = _ls.available()
            rep["available"] = {"ok": ok_avail, "why": why}
            if not ok_avail:
                rep["error"] = why
                print(f"  ⚠️ 口型通道不可用：{why}")
                return
            out_dir = Path(str(wd)) / "assets" / "lipsync"
            out_dir.mkdir(parents=True, exist_ok=True)
            # 镜 -> 静帧（与视觉闸同一套解析：manifest 名 / assets/shots 兜底）
            imgs: dict[str, str] = {}
            for s in picked:
                sid = str(getattr(s, "shot_id", ""))
                nm = ((per_shot_artifacts.get(sid) or [""])[0])
                hit: list[Path] = []
                try:
                    hit = list(Path(str(wd)).rglob(nm)) if nm else []
                except Exception:                             # noqa: BLE001
                    hit = []
                if not hit:
                    d = Path(str(wd)) / "assets" / "shots" / sid
                    if d.is_dir():
                        hit = sorted(d.glob("*.png"))
                if hit:
                    imgs[sid] = str(hit[0])
            # 镜 -> 对白音轨（voice track 的 utterances；同一镜多句取第一句）
            audios: dict[str, dict] = {}
            for row in (getattr(self, "_voice_rows", None) or []):
                sid = str(row.get("shotId") or "")
                wav = str(row.get("wav") or "")
                if sid and wav and Path(wav).is_file():
                    ent = audios.setdefault(sid, {"wav": wav, "lines": 0,
                                                  "seconds": 0.0})
                    ent["lines"] += 1
                    ent["seconds"] += float(row.get("seconds") or 0.0)
            # 目标：有图 + 有对白（默认只要特写/近景 —— 中远景做口型没意义）
            targets: list[Any] = []
            for s in picked:
                sid = str(getattr(s, "shot_id", ""))
                if sid not in imgs or sid not in audios:
                    continue
                if not getattr(self, "lipsync_all_shots", False):
                    size = str(getattr(s, "shot_size", "") or "").lower()
                    if not any(k in size for k in ("close", "特写", "近景", "cu", "mcu")):
                        continue
                targets.append(s)
            cap = int(getattr(self, "lipsync_max_shots", 0) or 0)
            if cap > 0:
                targets = targets[:cap]
            rep["targets"] = [str(getattr(s, "shot_id", "")) for s in targets]
            if not targets:
                print("  口型通道：没有符合条件的镜头（需 有图 + 有对白；"
                      "默认只做特写/近景）")
                return
            print(f"  口型通道：{len(targets)} 镜（{getattr(self, 'lipsync_resolution', '480P')}）"
                  f" · 每镜约 ¥2.4")
            rows: list[dict] = []
            total_cost = 0.0
            for s in targets:
                sid = str(getattr(s, "shot_id", ""))
                dst = out_dir / f"{sid}.mp4"
                row = _ls.synth(
                    imgs[sid], audios[sid]["wav"], out_path=dst,
                    resolution=str(getattr(self, "lipsync_resolution", "480P")),
                    style=str(getattr(self, "lipsync_style", "") or ""),
                    timeout_s=float(getattr(self, "lipsync_timeout_seconds", 1200.0) or 1200.0),
                    poll_s=float(getattr(self, "lipsync_poll_seconds", 15.0) or 15.0),
                    on_progress=lambda st, status, _sid=sid: print(
                        f"    {_sid} 轮询 HTTP {st} · {status}"))
                # ⚠️ 口型片段时长由**音频**决定（1.5s），镜头时长由**分镜计划**决定（6s）。
                # 不对齐的话整集会被缩短、音轨却按原计划 —— B2 实测 24s 变 19.5s。
                _shot_sec = float(getattr(s, "duration_sec", 0.0) or 0.0)
                _fit = {}
                if row.get("ok") and _shot_sec > 0 and row.get("out"):
                    try:
                        _fit = _ls.fit_duration(row.get("out"), _shot_sec)
                    except Exception as _e_fit:               # noqa: BLE001
                        _fit = {"ok": False, "error": str(_e_fit)[:80]}
                    if _fit.get("ok") and _fit.get("method") != "noop":
                        print(f"    对齐 {_fit.get('before', 0):.2f}s -> "
                              f"{_fit.get('after', 0):.2f}s（{_fit.get('method')}）")
                rows.append({"shotId": sid, "ok": bool(row.get("ok")),
                             "out": row.get("out"), "seconds": row.get("seconds"),
                             "costCny": float(row.get("costCny") or 0.0),
                             "error": row.get("error"),
                             "linesOnShot": audios[sid]["lines"],
                             "shotSeconds": _shot_sec,
                             "clipSeconds": float(_fit.get("after") or 0.0),
                             "fit": _fit})
                if row.get("ok"):
                    self._lipsync_clips[sid] = str(row.get("out"))
                    total_cost += float(row.get("costCny") or 0.0)
                    print(f"    ✅ {sid} → {Path(str(row.get('out'))).name}"
                          f"（¥{float(row.get('costCny') or 0):.2f}）")
                else:
                    print(f"    ❌ {sid}: {str(row.get('error'))[:80]}")
            rep.update({"okCount": len(self._lipsync_clips), "rows": rows,
                        "costCny": round(total_cost, 2)})
            try:
                (Path(str(wd)) / "delivery").mkdir(parents=True, exist_ok=True)
                (Path(str(wd)) / "delivery" / "lipsync.json").write_text(
                    __import__("json").dumps(rep, ensure_ascii=False, indent=2,
                                             default=str), encoding="utf-8")
            except Exception:                                 # noqa: BLE001
                pass
            print(f"  口型通道：成功 {len(self._lipsync_clips)}/{len(targets)} 镜"
                  f" · 估算 ¥{total_cost:.2f}")
        except Exception as exc:                              # noqa: BLE001
            rep["error"] = f"{type(exc).__name__}: {exc}"
            print(f"  ⚠️ 口型通道未运行：{type(exc).__name__}: {exc}")
