"""Direction, shot timing, lighting and asset continuity."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from typing import Mapping
from typing import Sequence
from little_crew.runtime.episode_delivery import (
    _cover_enabled,
    _cs_enabled,
)


class DirectionStages:
    def _run_cover(self, picked, per_shot_artifacts):
        """封面设计师：从成片选帧，或用角色/美术设定生成新封面（2026-11-13）。

        **默认关**（选帧 1 次 VLM ≈ 20~30s；生成 1 次图生图 ≈ 30~50s）。
        失败不阻断整集：封面是交付物但不是成片依赖。
        """
        self._cover_report = {"enabled": False}
        if not (getattr(self, "cover_enabled", False) or _cover_enabled()):
            return
        self._cover_report["enabled"] = True
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        if not wd:
            self._cover_report["error"] = "没有 workdir"
            return
        try:
            from little_crew.agent.roles import role_implementation
            from little_crew.agent.roles.cover_designer import summarize

            out = Path(str(wd)) / "delivery"
            # 候选：每镜的第一张产物（路径解析与视觉闸同一套）
            imgs = {}
            for s in picked:
                nm = (per_shot_artifacts.get(getattr(s, "shot_id", "")) or [""])[0]
                hit = list(Path(str(wd)).rglob(nm)) if nm else []
                if hit:
                    imgs[str(getattr(s, "shot_id", ""))] = str(hit[0])
            # 2026-11-15：默认改成生成式海报（模型直接写标题）；失败自动回退叠字
            mode = str(getattr(self, "cover_mode", "poster") or "poster").lower()
            refs = []
            if mode == "generate":
                # 参考图：优先精修版角色设定图
                adir = Path(str(wd)) / "assets" / "characters"
                if adir.is_dir():
                    for sub in sorted(adir.iterdir()):
                        for name in ("sheet_refined.png", "sheet.png"):
                            f = sub / name
                            if f.is_file():
                                refs.append(str(f))
                                break
            build_cover = role_implementation("cover_designer", "build")
            # 隐藏 provider：封面并入后期统筹（2026-11-24），实现仍用原 build 入口；
            # 报告/画布归属 `post_production`（见 `_stage_ev` 的映射）。
            report = build_cover(refs, imgs, out, mode=mode,
                                     title=str(getattr(self, "cover_title", "")
                                                or getattr(self, "title", "") or ""),
                                     title_mode=str(getattr(self, "cover_title_mode",
                                                           "overlay") or "overlay"),
                                     character=str(getattr(self, "cover_character", "") or ""),
                                     story=str(getattr(self, "title", "") or ""),
                                     style=str(getattr(self, "character_sheet_style", "") or ""),
                                     title_style=str(getattr(self, "cover_title_style",
                                                             "banner") or "banner"),
                                     subtitle=str(getattr(self, "cover_subtitle", "") or ""),
                                     badge=str(getattr(self, "cover_badge", "") or ""),
                                     variants=int(getattr(self, "cover_variants", 2) or 2))
            self._cover_report = {"enabled": True, **report}
            print(f"  封面设计师（{mode}）：{summarize(report)}")
            (out / "cover.json").write_text(
                __import__("json").dumps(self._cover_report, ensure_ascii=False,
                                         indent=2, default=str), encoding="utf-8")
        except Exception as exc:                              # noqa: BLE001
            print(f"  ⚠️ 封面设计师未运行：{type(exc).__name__}: {exc}")
            self._cover_report["error"] = f"{type(exc).__name__}: {exc}"

    def _run_character_sheets(self, script_draft):
        """角色设计师（图像半）：文字角色表 -> 锚点图集（2026-11-13）。

        三段职责分得很清：
        - **文字半**（`CharacterDesignerRules`）定外观（封闭选项，可复现）；
        - **图像半**（`CharacterSheetPainter`）把它画出来（按张计费，默认关）；
        - **本方法**只负责"要不要跑、跑几个、结果写哪、失败怎么记"。

        纪律：
        - 默认 **关**（`--char-sheets` 或 `LITTLE_CREW_CHAR_SHEETS=1` 才开）；
        - 失败**不阻断**（图集是辅助资料，不是成片依赖）；
        - 0 个角色/0 张图都要**明确打印**，不能静默当成功。
        """
        self._character_sheets = {"enabled": False, "painted": 0}
        if not (getattr(self, "character_sheets_enabled", False)
                or _cs_enabled()):
            return
        self._character_sheets["enabled"] = True
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        try:
            from little_crew.agent.roles import role_implementation
            from little_crew.runtime.character_sheets import CharacterSheetPainter

            rules = role_implementation("character_designer", "rules")()
            lib = rules.design(script_draft, episode_id=self.episode_id)
            if not lib.sheets:
                print("  ⚠️ 角色设计师：剧本里没有识别出角色，未出图集")
                self._character_sheets["reason"] = "no-characters"
                return
            painter = CharacterSheetPainter(
                model_id=str(getattr(self, "character_sheet_model",
                                     "") or "") or None,
                limit=int(getattr(self, "character_sheets_limit", 6) or 6))
            out = (Path(str(wd)) / "assets" / "characters") if wd else Path("assets/characters")
            report = painter.paint(
                lib, out,   # 传 CharacterLibrary（画师内部取 .sheets）
                style=str(getattr(self, "character_sheet_style", "") or ""),
                proportion=str(getattr(self, "character_sheet_proportion", "adult")
                               or "adult"),
                refine=bool(getattr(self, "character_sheet_refine", False)),
                qc=bool(getattr(self, "character_sheet_qc", False)),
                qc_attempts=2 if getattr(self, "character_sheet_qc_strict", False) else 1)
            self._character_sheets = {"enabled": True, **report}
            # 系列台账：把画好的锚点按**角色名**登记（跨集复用）
            # #8：不再"整份 load → 整份 save"（并行跑多集会互相覆盖），
            # 改为锁内合并本集角色增量；失败不阻断出图主流程。
            try:
                _sd = str(getattr(self, "series_dir", "") or "")
                if _sd and wd:
                    import json as _cj
                    from little_crew.runtime import series_bible as _sb3
                    _cast_rows: list[dict] = []
                    for _d in sorted((Path(str(wd)) / "assets" / "characters").glob("*")):
                        _meta = _d / "sheet.json"
                        _img = _d / "sheet.png"
                        if not (_meta.is_file() and _img.is_file()):
                            continue
                        try:
                            _m = _cj.loads(_meta.read_text(encoding="utf-8"))
                        except Exception:                    # noqa: BLE001
                            _m = {}
                        _nm = str(_m.get("name") or _d.name)
                        _cast_rows.append({
                            "characterId": _nm, "name": _nm,
                            "appearance": str(_m.get("appearance") or ""),
                            "anchor": str(_img)})
                    if _cast_rows:
                        def _mut_cast(_d3: dict) -> None:
                            for _row in _cast_rows:
                                _sb3.upsert_character(
                                    _d3, character_id=str(_row["characterId"]),
                                    name=str(_row["name"]),
                                    appearance=str(_row["appearance"]),
                                    episode_id=self.episode_id,
                                    anchor=str(_row["anchor"]))
                        _sb3.locked_merge(_sd, _mut_cast)
            except Exception as _ec:                         # noqa: BLE001
                print(f"  ⚠️ 系列角色台账登记失败（不阻断）：{type(_ec).__name__}: {_ec}")
            _n_ok = len(report.get("painted") or ())
            _n_bad = len(report.get("failed") or ())
            print(f"  角色设计师：画 {_n_ok}/{len(lib.sheets)} 个角色"
                  f"（{report.get('model')}）"
                  + (f" · ⚠️ 失败 {_n_bad}" if _n_bad else ""))
            for item in (report.get("failed") or ())[:3]:
                print(f"    ⚠️ {item.get('name') or item.get('id') or '?'}："
                      f"{str(item.get('reason'))[:100]}")
            if wd:
                (_d := Path(str(wd)) / "delivery").mkdir(parents=True, exist_ok=True)
                (_d / "character_sheets.json").write_text(
                    __import__("json").dumps(self._character_sheets,
                                             ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8")
        except Exception as exc:                              # noqa: BLE001
            # 不阻断：图集失败不影响成片；但必须留痕（否则就是静默失败）
            print(f"  ⚠️ 角色设计师未运行：{type(exc).__name__}: {exc}")
            self._character_sheets["error"] = f"{type(exc).__name__}: {exc}"

    def _check_scene_subjects(self, picked, script_draft):
        """场景主体对账：分镜有没有引入剧本没授权的场景（2026-11-10 抽出）。

        结果写进 `self.scene_conflicts`（`severity=error` 才是否决依据），
        并打印「它拿什么在比」—— 黑盒判定不可核对。
        """
        # ---- 场景主体冲突（2026-10-29 接入）----
        #
        # **先记录，不拦截。** 理由：这条判据刚上线，还不知道会命中多少镜头；
        # 直接当门禁会让一整集大面积 RETRY，而那种代价没量过。
        # （同一天的教训：`set` 规则被三次否定，就是因为它先被当成"该加的规则"。）
        #
        # 记录进 `self.scene_conflicts`，并打印一行摘要 ——
        # 先看命中率，再决定它是 WARN 还是 RETRY。
        self.scene_conflicts = []
        try:
            from little_crew.review.scene_subject import check_scene_subject

            _script_text = str(getattr(script_draft, "text", None)
                               or getattr(script_draft, "content", None)
                               or script_draft or "")
            # **先打印「它拿什么在比」** —— 黑盒判定不可核对（2026-10-29）。
            # 之前只输出结论，重跑就不复现；看不出是"输入变了"还是"判定变了"。
            from little_crew.review.scene_subject import subjects_in as _subj

            _s_set = _subj(_script_text)
            print(f"  剧本场景主体 {sorted(_s_set) or '（空：抽取失败或剧本无场景）'}")
            self.scene_trace = []
            for _s in picked:
                _desc = str(getattr(_s, "description", "") or "")
                _r = check_scene_subject(_script_text, _desc)
                _sid = getattr(_s, "shot_id", "")
                self.scene_trace.append(
                    {"shotId": _sid, "script": _r["script"], "prompt": _r["prompt"],
                     "severity": _r["severity"], "descHead": _desc[:60]})
                if not _r["ok"]:
                    self.scene_conflicts.append({"shotId": _sid, **_r})
            # ⚠️ **不许 except: pass**（2026-10-29 自己犯的）：
            # 这段第一次写的时候吞了异常，于是 `scene_check.json` 没生成而毫无提示 ——
            # **我为修"静默失败"加的代码，自己静默失败了。**
            try:
                import json as _json

                _wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
                if not _wd:
                    raise RuntimeError("runner 上没有 workdir，无法落盘")
                _out = Path(str(_wd)) / "delivery"
                _out.mkdir(parents=True, exist_ok=True)
                (_out / "scene_check.json").write_text(
                    _json.dumps({"scriptSubjects": sorted(_s_set),
                                 "scriptHead": _script_text[:200],
                                 "shots": self.scene_trace},
                                ensure_ascii=False, indent=2), encoding="utf-8")
            except Exception as _e:                          # noqa: BLE001
                print(f"  ⚠️ scene_check.json 未写出：{type(_e).__name__}: {_e}")
        except Exception as _e:                              # noqa: BLE001
            print(f"  ⚠️ 场景主体检查未运行：{type(_e).__name__}: {_e}")

    @staticmethod
    def _outcomes_of(batch: Any) -> list:
        """兼容两种批结果形态：`CachedBatch.outcomes`（串行）与 `list[CacheOutcome]`（并行）。

        ⚠️ 2026-11-13 云端并行首次真跑踩到：`_render` 在云端并发分支返回
        `{"batch": [...]}`（纯列表），而下游一律按 `batch.outcomes` 访问 ——
        `AttributeError: 'list' object has no attribute 'outcomes'`，整集在渲染后崩掉。
        """
        outs = getattr(batch, "outcomes", None)
        if outs is not None:
            return list(outs)
        if isinstance(batch, (list, tuple)):
            return list(batch)
        return []

    def _apply_shots_target(self, shots: list, shot_list: Any) -> dict | None:
        """把镜头数压到 `shots_target`（**每场等距挑**，保留叙事顺序）。

        为什么不用"缩时长"解决：32 镜 × 2s 虽然也是 60s，但每镜平均 2 秒
        会变成快切，人物动作与情绪来不及；60s 短片 12 镜（每镜 5s）才合理。
        所以先压镜数，再由 `_apply_target_duration` 微调时长。
        """
        target = int(getattr(self, "shots_target", 0) or 0)
        if target <= 0 or len(shots) <= target:
            return None
        from dataclasses import replace as _dc_replace
        from collections import OrderedDict

        by_scene: "OrderedDict[str, list]" = OrderedDict()
        for s in shots:
            by_scene.setdefault(str(getattr(s, "scene_id", "") or ""), []).append(s)
        n_scenes = max(1, len(by_scene))
        quota = max(1, int(round(target / n_scenes)))
        picked: list = []
        dropped = 0
        for sid, group in by_scene.items():
            if len(group) <= quota:
                picked.extend(group)
                continue
            # 等距挑（含首尾），保持场内时间顺序
            step = len(group) / float(quota)
            idxs = sorted({min(len(group) - 1, int(round(i * step)))
                           for i in range(quota)})
            picked.extend(group[i] for i in idxs)
            dropped += len(group) - len(idxs)
        # 场次不均时用多出来的场次补足（仍未到目标就从最长的场再取）
        if len(picked) < target:
            used = {id(s) for s in picked}
            for s in shots:
                if len(picked) >= target:
                    break
                if id(s) not in used:
                    picked.append(s)
        picked = picked[:target]
        picked.sort(key=lambda s: shots.index(s))       # 恢复全局镜序
        try:
            new_list = _dc_replace(shot_list, shots=tuple(picked),
                                   total_seconds=round(sum(
                                       float(getattr(s, "duration_sec", 0.0) or 0.0)
                                       for s in picked), 2))
            # `Blackboard` 的写 API 是 `put(key, value, owner=...)`，
            # 没有 `set` —— 2026-11-14 CLI 真机跑出 `AttributeError`，
            # 缩放后的镜头表没写回黑板（下游仍用局部变量，所以成片没坏）。
            self.orch.blackboard.put("shot.list", new_list, owner="episode")
        except Exception:                                     # noqa: BLE001
            new_list = shot_list
        report = {"kind": "shots.target", "targetShots": target,
                  "originalShots": len(shots), "keptShots": len(picked),
                  "droppedShots": len(shots) - len(picked),
                  "scenes": n_scenes, "perSceneQuota": quota,
                  "keptIds": [str(getattr(s, "shot_id", "")) for s in picked],
                  "note": "每场等距挑选，保留时间顺序；不做语义合并"}
        print(f"  镜数：{len(shots)} → {len(picked)}（目标 {target}，"
              f"{n_scenes} 场 × 每场≈{quota} 镜）")
        try:
            wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if wd:
                import json as _j

                out = Path(str(wd)) / "delivery"
                out.mkdir(parents=True, exist_ok=True)
                (out / "shot_selection.json").write_text(
                    _j.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:                                     # noqa: BLE001
            pass
        return {"shots": picked, "shotList": new_list, "report": report}

    def _apply_target_duration(self, shots: list, shot_list: Any) -> dict | None:
        """把镜头表成比例缩放到 `target_seconds`（±5% 内不动）。

        返回 `{"shots": [...], "shotList": ShotList, "report": {...}}`；
        没有设目标 / 差距很小 / 无法缩放时返回 None（调用方保持原样）。
        """
        target = float(getattr(self, "target_seconds", 0.0) or 0.0)
        if target <= 0 or not shots:
            return None
        from dataclasses import replace as _dc_replace

        total = sum(float(getattr(s, "duration_sec", 0.0) or 0.0) for s in shots)
        if total <= 0:
            return None
        if abs(total - target) / target <= 0.05:
            print(f"  时长：{total:.1f}s，目标 {target:.0f}s（偏差 <5%，不缩放）")
            return None
        # 每镜硬边界：<2s 太快看不清；>10s 本机视频模型 OOM（与分镜约束一致）
        lo, hi = 2.0, 10.0
        factor = target / total
        new: list = []
        for s in shots:
            d = float(getattr(s, "duration_sec", 0.0) or 0.0) * factor
            new.append(_dc_replace(s, duration_sec=round(min(hi, max(lo, d)), 2)))
        new_total = sum(float(getattr(s, "duration_sec", 0.0)) for s in new)
        # 夹紧后可能仍偏离目标 -> 用最后一镜吸收残差（同样受边界约束）
        resid = round(target - new_total, 2)
        if abs(resid) >= 0.05 and new:
            last = new[-1]
            d = min(hi, max(lo, float(getattr(last, "duration_sec", 0.0)) + resid))
            new[-1] = _dc_replace(last, duration_sec=round(d, 2))
        new_total = sum(float(getattr(s, "duration_sec", 0.0)) for s in new)
        try:
            new_list = _dc_replace(shot_list, shots=tuple(new),
                                   total_seconds=round(new_total, 2))
            # `Blackboard` 的写 API 是 `put(key, value, owner=...)`，
            # 没有 `set` —— 2026-11-14 CLI 真机跑出 `AttributeError`，
            # 缩放后的镜头表没写回黑板（下游仍用局部变量，所以成片没坏）。
            self.orch.blackboard.put("shot.list", new_list, owner="episode")
        except Exception as exc:                              # noqa: BLE001
            print(f"  ⚠️ 时长缩放后回写黑板失败：{type(exc).__name__}: {exc}")
            new_list = shot_list
        report = {
            "kind": "duration.target",
            "targetSeconds": target,
            "originalSeconds": round(total, 2),
            "adjustedSeconds": round(new_total, 2),
            "factor": round(factor, 4),
            "perShot": [{"shotId": getattr(s, "shot_id", ""),
                         "old": round(float(getattr(o, "duration_sec", 0.0)), 2),
                         "new": round(float(getattr(s, "duration_sec", 0.0)), 2)}
                        for o, s in zip(shots, new)],
            "note": "成比例缩放（不删镜头）；每镜夹在 2~10s；残差由最后一镜吸收",
        }
        print(f"  时长：{total:.1f}s → {new_total:.1f}s（目标 {target:.0f}s，×{factor:.2f}）")
        try:
            wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if wd:
                out = Path(str(wd)) / "delivery"
                out.mkdir(parents=True, exist_ok=True)
                import json as _j

                (out / "duration_target.json").write_text(
                    _j.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:                                     # noqa: BLE001
            pass
        self._duration_report = report
        return {"shots": new, "shotList": new_list, "report": report}

    def _run_scene_designer(self, script: Any) -> dict[str, Any]:
        """跑**场景设计师**产出 `scene.library`（场景卡），供 IR 确定性注入。

        **顺序**：美术指导之后、灯光/分镜之前 —— 场景定空间，灯定光，分镜切镜头。
        失败不阻断（没有场景卡 → IR 不注入场景段，但会如实记录）。
        """
        impls = getattr(self.orch, "_impls", {}) or {}
        if "scene_designer" not in impls:
            return {}
        try:
            out = self.orch.run_stage("scene_designer", "scene.design",
                                      {"script.draft": script})
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"[:160]}
        if not getattr(out, "ok", False):
            return {"ok": False,
                    "reason": str(getattr(out, "error_message", "")
                                  or getattr(out, "error", ""))[:160]}
        lib = self.orch.blackboard.value("scene.library")
        if not isinstance(lib, Mapping):
            return {"ok": False, "reason": "场景设计师没有产出 scene.library"}
        self._scene_library = dict(lib)
        try:
            wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if wd:
                (Path(str(wd)) / "delivery").mkdir(parents=True, exist_ok=True)
                import json as _j_sc

                (Path(str(wd)) / "delivery" / "scene.library.json").write_text(
                    _j_sc.dumps({"kind": "scene.library", **dict(lib)},
                                ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8")
        except Exception:                                     # noqa: BLE001
            pass
        n = len(lib.get("scenes") or ())
        print(f"  场景设计师：{n} 场场景卡（确定性注入 IR）")
        return {"ok": True, "library": dict(lib)}

    def _run_designer(self, script: Any) -> dict[str, Any]:
        """跑**美术指导**产出 `art.bible`，并注入分镜师。

        与 `_run_gaffer` 同一套模式；顺序在**灯光之前**（美术定空间、灯定光）。

        失败不阻断（没有美术设定，分镜照样能切）。
        """
        impls = getattr(self.orch, "_impls", {}) or {}
        if "production_designer" not in impls:
            return {}
        try:
            out = self.orch.run_stage("production_designer", "scene.design",
                                     {"script.draft": script})
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"[:160]}
        if not getattr(out, "ok", False):
            return {"ok": False, "reason": str(getattr(out, "error", ""))[:160]}
        bible = self.orch.blackboard.value("art.bible")
        if not isinstance(bible, Mapping):
            return {"ok": False, "reason": "美术指导没有产出 art.bible"}
        sb = impls.get("storyboard_artist")
        if sb is not None and hasattr(sb, "art"):
            try:
                sb.art = dict(bible)
            except Exception:                                 # noqa: BLE001
                pass
        # 2026-11-15：美术设定要**留存**（之前只在 run.report 里，文件层没有）
        try:
            self._art_bible = dict(bible)
            _wd_art = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _wd_art:
                (_o_art := Path(str(_wd_art)) / "delivery").mkdir(
                    parents=True, exist_ok=True)
                import json as _j_art

                (_o_art / "art.bible.json").write_text(
                    _j_art.dumps({"kind": "art.bible", **dict(bible)},
                                 ensure_ascii=False, indent=2, default=str),
                    encoding="utf-8")
        except Exception:                                     # noqa: BLE001
            pass
        return {"ok": True, "bible": dict(bible)}

    def _run_line_producer(self) -> dict[str, Any]:
        """跑**制片主任**产出 `production.schedule`（**分镜之后**才跑）。

        它消费的是**镜头表**，所以必须在分镜产出后排。
        产物进 `EpisodeResult.schedule`，**不影响交付判定** ——
        它是"这片要花多少"的前置预估，不是质量门禁。
        """
        impls = getattr(self.orch, "_impls", {}) or {}
        if "producer" not in impls:
            return {}
        shot_list = self.orch.blackboard.value("shot.list")
        if shot_list is None:
            return {"ok": False, "reason": "没有镜头表 —— 无法排期"}
        try:
            out = self.orch.run_stage("producer", "production.schedule",
                                     {"shot.list": shot_list})
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"[:160]}
        if not getattr(out, "ok", False):
            return {"ok": False, "reason": str(getattr(out, "error", ""))[:160]}
        sched = self.orch.blackboard.value("production.schedule")
        return {"ok": True, "schedule": dict(sched) if isinstance(sched, Mapping) else {}}

    def _series_budget(self):
        from little_crew.runtime.series_budget import SeriesBudget
        from os import environ

        base = getattr(self, "series_dir", "") or environ.get("LITTLE_CREW_SERIES_DIR", "")
        return SeriesBudget.open(base.strip(), self.episode_id)

    def _run_scene_concepts(self, picked, script):
        from little_crew.runtime import scene_concepts

        workdir = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        if not workdir:
            return
        report = scene_concepts.generate(
            workdir, script=script, shots=picked, card_for=self._scene_card_for,
            style=str(getattr(self, "style_hint", "") or ""),
            scene_views=self.scene_views_report, budget=self._series_budget())
        print(f"  终稿概念图：{report['ready']}/{len(report['scenes'])} 场")

    def _run_scene_views(self, picked: Sequence[Any],
                         director_info: Mapping[str, Any] | None = None,
                         script: Any = None) -> dict:
        """生成场景空间视图；**若配置了系列目录，则走系列台账（复用/升档）**。失败不阻断。"""
        if not bool(getattr(self, "scene_views_enabled", False)):
            return {}
        try:
            import os as _osv

            from little_crew.runtime import scene_views as _sv

            wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if not wd:
                return {"kind": "scene.views", "enabled": True,
                        "error": "没有 workdir，跳过"}
            cards: dict[str, dict] = {}
            seen: set[str] = set()
            for s in picked or ():
                sid = str(getattr(s, "scene_id", "") or "")
                if not sid or sid in seen:
                    continue
                seen.add(sid)
                try:
                    cards[sid] = dict(self._scene_card_for(s) or {})
                except Exception:                            # noqa: BLE001
                    cards[sid] = {}
            plan = (director_info or {}).get("plan") or {}
            _hero_max = max(0, int(getattr(self, "scene_views_hero_max", 2)))
            _overrides = getattr(self, "scene_views_tiers", None) or {}
            _client = None
            if bool(getattr(self, "scene_views_llm", True)):
                try:
                    from little_crew.agent.llm import LlmClient

                    _client = LlmClient("deepseek-flash", temperature=0.7,
                                        timeout_s=90)
                except Exception:                            # noqa: BLE001
                    _client = None
            _series_dir = str(getattr(self, "series_dir", "")
                              or _osv.environ.get("LITTLE_CREW_SERIES_DIR") or "").strip()
            tiers: dict[str, dict] | None = None
            reuse_map: dict[str, dict] | None = None
            tier_source = ""
            planner_meta: dict[str, Any] = {}
            _bible = None
            keys: dict[str, str] = {}
            if _series_dir:
                # ---- 系列模式：台账 + 跨集决策 + 复用/升档 ----
                from little_crew.runtime import series_bible as _sb
                from little_crew.runtime import series_planner as _sp

                _bible = _sb.load(_series_dir)
                aliases = _bible.get("sceneAliases") or {}
                keys = {sid: f"{self.episode_id}:{sid}" for sid in cards}
                _scenes = (script.get("scenes") if isinstance(script, Mapping)
                           else getattr(script, "scenes", ()) or ())
                for _sc in _scenes or ():
                    if isinstance(_sc, Mapping):
                        _sid = str(_sc.get("scene_id") or _sc.get("id") or _sc.get("sceneId") or "")
                        _head = str(_sc.get("heading") or "")
                    else:
                        _sid = str(getattr(_sc, "scene_id", "") or "")
                        _head = str(getattr(_sc, "heading", "") or "")
                    if _sid:
                        keys[_sid] = (_sb.stable_scene_key(_head, aliases=aliases)
                                      or f"{self.episode_id}:{_sid}")
                        # 系列已登记过该场景 -> 用台账卡片（跨集 canonical，避免每集重生成导致哈希变化）
                        _ent = (_bible.get("scenes") or {}).get(keys[_sid]) or {}
                        if isinstance(_ent, Mapping) and _ent.get("card"):
                            cards[_sid] = dict(_ent["card"])
                            print(f"  系列场景卡复用：{_sid} -> {keys[_sid]}")
                _pp = _sp.plan_episode(
                    episode_id=self.episode_id, script=script, shots=picked,
                    scene_cards=cards, data=_bible, client=_client,
                    hero_max=_hero_max, overrides=_overrides, keys=keys,
                    force_heuristic=(_client is None))
                tiers = {sid: row for sid, row in (_pp.get("scenes") or {}).items()}
                tier_source = str(_pp.get("source") or "")
                planner_meta = {"source": _pp.get("source"),
                                "seriesNote": _pp.get("seriesNote"),
                                "error": _pp.get("error"),
                                "plannerCostCny": _pp.get("costCny")}
                reuse_map = {}
                for sid, row in tiers.items():
                    key = str(row.get("sceneKey") or keys.get(sid) or sid)
                    keys[sid] = key
                    dec = _sb.decide_reuse(_bible, scene_key=key,
                                           card=cards.get(sid),
                                           desired_tier=int(row.get("tier") or 1))
                    ent = (_bible.get("scenes") or {}).get(key) or {}
                    dec["from"] = ",".join(str(x) for x in (ent.get("episodes") or []))
                    available = _sb.decide_reuse(_bible, scene_key=key, card=cards.get(sid),
                                                 desired_tier=1)
                    dec["availableAssets"] = available.get("assets") or {}
                    reuse_map[sid] = dec
            else:
                # ---- 单集模式：整集 LLM 决策（0.4.9 行为）----
                from little_crew.runtime.scene_tier_planner import plan_tiers as _plan_tiers

                _tp = _plan_tiers(script=script, shots=picked, scene_cards=cards,
                                  client=_client, hero_max=_hero_max,
                                  overrides=_overrides,
                                  force_heuristic=(_client is None))
                tiers = {sid: row for sid, row in (_tp.get("scenes") or {}).items()}
                tier_source = str(_tp.get("source") or "")
                planner_meta = {"source": _tp.get("source"),
                                "seriesNote": _tp.get("seriesNote"),
                                "error": _tp.get("error"),
                                "plannerCostCny": _tp.get("costCny")}
            budget = self._series_budget()
            rep = _sv.generate(scene_cards=cards, shots=picked,
                               director_plan=plan, workdir=wd, enabled=True,
                               script=script, tiers=tiers or None,
                               reuse_map=reuse_map or None,
                               tier3_max=_hero_max,
                               budget=budget, scene_keys=keys,
                               verify=True)   # 空景 QC：模型常无视"无人物"
            rep["tierPlan"] = planner_meta
            if _series_dir:
                rep["seriesDir"] = _series_dir
            if budget:
                rep["budget"] = budget.status()
            _sv.write_report(wd, rep)
            # ---- 回写系列台账（#8：按集写 + 合并锁，不再整份覆盖） ----
            if _series_dir and _bible is not None:
                from little_crew.runtime import series_bible as _sb2

                _act_count = {"reused": 0, "upgraded": 0, "generated": 0}
                # 边跑边收集**本集增量**：scenes / usage / cast，最后只 merge 一次
                _inc_scenes: list[dict] = []
                _inc_usage: list[dict] = []
                _cast_rows: list[dict] = []
                for sid, sc in (rep.get("scenes") or {}).items():
                    if sc.get("skipped"):
                        continue
                    key = (keys.get(sid) or _sb2.stable_scene_key(
                        str((tiers or {}).get(sid, {}).get("sceneKey")
                            or sid), aliases=aliases))
                    assets = {str(r.get("view")): str(r.get("out"))
                              for r in (sc.get("images") or ())
                              if r.get("ok") and r.get("out")}
                    if sc.get("board"):
                        assets["board"] = str(sc["board"])
                    _act = "reused" if sc.get("reused") else (
                        "upgraded" if (reuse_map or {}).get(sid, {}).get("upgrade")
                        else "generated")
                    _act_count[_act] = _act_count.get(_act, 0) + 1
                    _row = (tiers or {}).get(sid) or {}
                    _inc_scenes.append({
                        "sceneKey": key,
                        "heading": str(sc.get("sceneId") or ""),
                        "card": cards.get(sid),
                        "tier": int(sc.get("tier") or 1),
                        "decisionSource": tier_source,
                        "reason": str((sc.get("decision") or {}).get("budgetReason")
                                      or _row.get("reason") or ""),
                        "assets": assets,
                        "action": _act,
                    })
                    _inc_usage.append({
                        "sceneKey": key, "tier": int(sc.get("tier") or 1),
                        "action": _act, "source": tier_source,
                        "assets": assets})
                # 角色增量 1/2：角色设计师产出的角色清单（外观）
                try:
                    for _sh in (getattr(self.characters, "sheets", ()) or ()):
                        _nm = str(getattr(_sh, "name", "") or "")
                        if not _nm:
                            continue
                        _cast_rows.append({
                            "characterId": _nm, "name": _nm,
                            "appearance": str(getattr(_sh, "prompt_fragment", "") or ""),
                            "outfit": "", "anchor": ""})
                except Exception as _ec:                     # noqa: BLE001
                    print(f"  ⚠️ 系列角色清单收集失败（不阻断）：{type(_ec).__name__}: {_ec}")
                # 角色增量 2/2：锚点登记（跨集锁脸）：assets/characters/*/sheet*.png
                try:
                    _cdir = Path(str(wd)) / "assets" / "characters"
                    for _sub in sorted(_cdir.iterdir()) if _cdir.is_dir() else ():
                        if not _sub.is_dir():
                            continue
                        for _nm in ("sheet_refined.png", "sheet.png",
                                    "sheet_refined.jpg", "sheet.jpg"):
                            _f = _sub / _nm
                            if _f.is_file():
                                _cast_rows.append({"characterId": _sub.name,
                                                   "name": _sub.name,
                                                   "appearance": "", "outfit": "",
                                                   "anchor": str(_f)})
                                break
                except Exception as _ec:                     # noqa: BLE001
                    print(f"  ⚠️ 系列角色锚点收集失败（不阻断）：{type(_ec).__name__}: {_ec}")
                # 同一角色多来源增量合并成一条（避免"外观"与"锚点"互相清空/虚增版本）
                _cast_map: dict[str, dict] = {}
                for _row in _cast_rows:
                    _cid = str(_row.get("characterId") or "")
                    if not _cid:
                        continue
                    _cur = _cast_map.setdefault(
                        _cid, {"characterId": _cid, "name": _cid,
                               "appearance": "", "outfit": "", "anchor": ""})
                    for _k in ("name", "appearance", "outfit", "anchor"):
                        if _row.get(_k):
                            _cur[_k] = _row[_k]
                _inc_cast = list(_cast_map.values())
                # 锁内合并本集增量（幂等：同集重复 merge 不虚增版本/usage）
                _sum = _sb2.summary(_bible)
                _added: dict = {}
                try:
                    _merged = _sb2.merge_episode(
                        _series_dir, episode_id=self.episode_id,
                        title=str(getattr(self, "title", "") or ""),
                        scenes=_inc_scenes, usage=_inc_usage, cast=_inc_cast,
                        shots=len(picked),
                        episode_scene_ids=list((tiers or {}).keys()))
                    _sum = _merged.get("summary") or _sum
                    _added = dict(_merged.get("added") or {})
                    print(f"  系列台账合并：+{_added.get('scenes', 0)} 场 / "
                          f"+{_added.get('usage', 0)} usage / "
                          f"+{_added.get('cast', 0)} 角色（锁等 "
                          f"{_merged.get('waitMs', 0)}ms"
                          + ("，破陈旧锁" if _merged.get("staleBroke") else "")
                          + "）")
                except Exception as e:                       # noqa: BLE001
                    print(f"  ⚠️ 系列台账合并失败（不阻断）：{type(e).__name__}: {e}")
                try:
                    import json as _jsv

                    (Path(str(wd)) / "delivery" / "series.json").write_text(
                        _jsv.dumps({"kind": "series.state",
                                    "seriesId": _bible.get("seriesId"),
                                    "episodeId": self.episode_id,
                                    "summary": _sum,
                                    "actions": _act_count},
                                   ensure_ascii=False, indent=2), encoding="utf-8")
                except Exception as _ec:                     # noqa: BLE001
                    print(f"  ⚠️ delivery/series.json 写失败（不阻断）："
                          f"{type(_ec).__name__}: {_ec}")
                print(f"  系列台账：{_sum} · 本集 "
                      f"复用 {_act_count.get('reused', 0)} / 升档 {_act_count.get('upgraded', 0)}"
                      f" / 新生成 {_act_count.get('generated', 0)}")
            _reused_n = sum(1 for v in (rep.get("scenes") or {}).values()
                            if v.get("reused"))
            _t23 = sum(1 for v in (rep.get("scenes") or {}).values()
                       if int(v.get("tier") or 1) >= 2)
            print(f"  场景视图：{len(rep.get('scenes') or {})} 场（Tier2+ {_t23} 场）"
                  f" · 档位来源 {tier_source}"
                  + (f" · 复用 {_reused_n} 场" if _reused_n else "")
                  + f" · 图 {rep.get('generated')} 张 · ¥{rep.get('costCny')}")
            return rep
        except Exception as e:                                # noqa: BLE001
            print(f"  ⚠️ 场景视图失败（不阻断）：{type(e).__name__}: {e}")
            return {"kind": "scene.views", "enabled": True,
                    "error": f"{type(e).__name__}: {e}"}

    def _apply_series_cast(self) -> None:
        """系列模式：把台账里已登记的角色锚点复制进本集 workdir（跨集锁脸）。"""
        import os as _os
        import shutil as _sh

        sd = str(getattr(self, "series_dir", "")
                 or _os.environ.get("LITTLE_CREW_SERIES_DIR") or "").strip()
        if not sd:
            return
        try:
            from little_crew.runtime import series_bible as _sb

            _data = _sb.load(sd)
            _wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            for _cid, _ent in (_data.get("cast") or {}).items():
                _anchor = str((_ent or {}).get("anchor") or "")
                if not _anchor or not Path(_anchor).is_file() or not _wd:
                    continue
                _dst = Path(str(_wd)) / "assets" / "characters" / str(_cid) / "sheet.png"
                _dst.parent.mkdir(parents=True, exist_ok=True)
                _sh.copy2(_anchor, _dst)
                getattr(self, "cast_anchors", {})[str(_cid)] = str(_dst)
                print(f"  系列角色锚点复用：{_cid} ← {_anchor}")
        except Exception:                                    # noqa: BLE001
            pass

    def _run_director(self, script: Any) -> dict[str, Any]:
        """跑**导演**产出 `episode.plan`，并把它交给分镜师。

        ## 为什么这是"职位真正进入协作链"的关键

        在此之前 `episode.plan` 虽然产出了，但**没有下游消费** ——
        它只是一份没人看的文档。而分镜师自己决定每场几个镜头，
        于是出现过"一场只给一个镜头"。

        三步：
          1. `run_stage("producer", "episode.direct", {"script.draft": ...})`
          2. 从黑板取 `episode.plan`
          3. **注入分镜师的 `plan` 属性**（它有就设，没有就跳过）

        ## 失败不阻断

        导演挂了只是没有预算 —— 分镜可以按"每场 ≥2 镜"独立工作。
        **但失败要看得见**（返回的 dict 里 `ok=False`），否则
        "没有预算"与"预算为空"就分不清了。
        """
        impls = getattr(self.orch, "_impls", {}) or {}
        if "producer" not in impls:
            return {}
        try:
            _payload = {"script.draft": script}
            _brief = getattr(self, "episode_brief", None)
            if isinstance(_brief, Mapping):
                _payload["episode.brief"] = dict(_brief)
            out = self.orch.run_stage("producer", "episode.direct", _payload)
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"[:160]}
        if not getattr(out, "ok", False):
            return {"ok": False,
                    "reason": str(getattr(out, "error", ""))[:160]}

        plan = self.orch.blackboard.value("episode.plan")
        if not isinstance(plan, Mapping):
            return {"ok": False, "reason": "制片主任没有产出单集拍摄规划"}
        # 导演默认机位（cameraDefaults）：**CLI 显式设置优先**；
        # 否则整集继承导演默认（单镜 camera_map 仍可覆盖）。
        _cd = plan.get("cameraDefaults") or {}
        if isinstance(_cd, Mapping) and _cd:
            if not (getattr(self, "camera_default", None) or {}):
                self.camera_default = dict(_cd)
                self._camera_default_source = "director.plan"
            else:
                self._camera_default_source = "cli"

        # 注入分镜师（它有 plan 属性才设；别硬塞陌生属性）
        sb = impls.get("storyboard_artist")
        if sb is not None and hasattr(sb, "plan"):
            try:
                sb.plan = dict(plan)
            except Exception:                                 # noqa: BLE001
                pass
        return {"ok": True, "plan": dict(plan)}

    def _run_gaffer(self, script: Any) -> dict[str, Any]:
        """跑**灯光师**产出 `lighting.plan`，并注入分镜师。

        与 `_run_director` 同一套模式：

          1. `run_stage("gaffer", "lighting.plan", ...)`
          2. 从黑板取 `lighting.plan`
          3. 注入分镜师的 `lighting` 属性（有就设）

        **顺序**：导师之后、分镜之前 —— 光要影响分镜的画面描述。
        失败不阻断（没光方案分镜照样能切）。
        """
        impls = getattr(self.orch, "_impls", {}) or {}
        if "gaffer" not in impls:
            return {}
        try:
            out = self.orch.run_stage("gaffer", "lighting.plan",
                                     {"script.draft": script})
        except Exception as e:                                # noqa: BLE001
            return {"ok": False, "reason": f"{type(e).__name__}: {e}"[:160]}
        if not getattr(out, "ok", False):
            return {"ok": False, "reason": str(getattr(out, "error", ""))[:160]}

        plan = self.orch.blackboard.value("lighting.plan")
        if not isinstance(plan, Mapping):
            return {"ok": False, "reason": "灯光师没有产出 lighting.plan"}
        sb = impls.get("storyboard_artist")
        if sb is not None and hasattr(sb, "lighting"):
            try:
                sb.lighting = dict(plan)
            except Exception:                                 # noqa: BLE001
                pass
        return {"ok": True, "plan": dict(plan)}
