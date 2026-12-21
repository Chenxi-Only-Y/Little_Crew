"""Vision review, independent gates and targeted repair."""
from __future__ import annotations

from pathlib import Path
from typing import Any
from typing import Mapping
from typing import Sequence


class ReviewStages:
    def _repair_subjects(self, picked, shots, script_draft):
        """把分镜里「剧本未授权」的场景词换成本场授权词（2026-11-10 抽出）。

        返回 `(picked, shots)`；并在修复后复算越权，否则门禁仍按旧文本否决。
        抽出来的意义：这一段原来躺在 1500 行的 run() 里，改它要读全流程。
        """
        # ---- 场景主体修复：把"剧本没授权"的场景词换成本场授权词（2026-11-10）----
        #
        # 白名单提示词降低了概率但没根除（EF9 仍有 3 镜写"花田"→ 否决交付）。
        # 这里做**确定性修复**并逐条记录 —— 修不掉就留给门禁，不瞎猜。
        try:
            from little_crew.review.scene_subject import subjects_in as _subj_fix
            from little_crew.runtime import subject_repair as _srep

            _allow_by_scene: dict[str, list[str]] = {}
            for _sc_f in (getattr(script_draft, "scenes", ()) or ()):
                _sid_f = str(_sc_f.get("scene_id") or _sc_f.get("id") or "")
                _allow_by_scene[_sid_f] = sorted(_subj_fix(_sc_f))
            _allow_all = sorted({w for v in _allow_by_scene.values() for w in v})
            _plan_fix = _srep.plan(picked, _allow_all, by_scene=_allow_by_scene)
            # 无论有没有替换，都打印 + 复算 —— 否则"0 处"和"没跑"看起来一样
            # （EF17 就是没有任何输出，无法判断是没检出还是没执行）。
            if not any(x.get("applied") for x in _plan_fix):
                print("  场景主体修复：0 处（未检出越权词）")
            if any(x.get("applied") for x in _plan_fix):
                picked, _done_fix = _srep.apply(picked, _plan_fix)
                shots = tuple(picked)
                print(f"  场景主体修复：{len(_done_fix)} 处"
                      + (f"（如 {_done_fix[0]['old']}→{_done_fix[0]['new']}）" if _done_fix else ""))
                _wd_fix = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
                if _wd_fix:
                    try:
                        import json as _j_fix

                        _out_fix = Path(str(_wd_fix)) / "delivery"
                        _out_fix.mkdir(parents=True, exist_ok=True)
                        (_out_fix / "subject_repairs.json").write_text(
                            _j_fix.dumps({"kind": "subject.repairs",
                                          "count": len(_done_fix),
                                          "repairs": _done_fix},
                                         ensure_ascii=False, indent=2),
                            encoding="utf-8")
                    except Exception:                        # noqa: BLE001
                        pass
        except Exception as _e_fix:                          # noqa: BLE001
            print(f"  ⚠️ 场景主体修复未运行：{type(_e_fix).__name__}: {_e_fix}")

        # ---- 修复后**复算**越权（2026-11-10）----
        #
        # 越权判定在上面（2.8）已跑过，而**返工与主体修复都在它之后** ——
        # 不复算的话，门禁仍按旧文本否决整集：
        #   · EF10：修复已经改了词，门禁还按旧文本否
        #   · EF20：返工换掉了那镜（新文本里根本没有"花田"），
        #           `scene_veto` 仍停在 2.8 的 True -> 白否一集
        # 所以复算**无条件执行**（不依赖"有没有替换"）。
        try:
            from little_crew.review.scene_subject import (
                check_scene_subject as _csc2,
            )

            _text2 = str(script_draft or "")
            _conf2 = []
            for _s2 in picked:
                _r2 = _csc2(_text2, str(getattr(_s2, "description", "") or ""))
                if _r2.get("verdict") == "RETRY":
                    _conf2.append({
                        "shotId": str(getattr(_s2, "shot_id", "")),
                        "severity": "error",
                        "reason": str(_r2.get("reason") or "")[:120],
                    })
            self.scene_conflicts = _conf2
            # ⚠️ CLI 的门禁看的是 `scene_veto`（在 2.8 就置 True 了），
            # 只改 conflicts 不清这个标志 → 修好了照样否决（EF18 真跑踩到）。
            self.scene_veto = bool(_conf2)
            print(f"  修复后复算越权：{len(_conf2)} 镜")
        except Exception as _e_re:                   # noqa: BLE001
            print(f"  ⚠️ 修复后复算未运行：{type(_e_re).__name__}: {_e_re}")

        # ---- 计划镜数必须以"最终镜头"为准（2026-11-10）----
        #
        # `planned` 原来在**返工/主体修复之前**算：那会儿 35 镜，
        # 修完只剩 33 镜 -> 覆盖率 33/35=0.943 -> 门禁判"未完全跑通"。
        # 分母比分子大，不是"少交了 2 镜"，是**分母过期**。
        planned = len(picked)
        self.planned_shots = planned

        return picked, shots

    def _stage_vision(self, picked, irs, per_shot_artifacts, artifacts, *, priority_shots=()):
        """视觉闸 + 定向重渲（2026-11-10 抽出，**顺序已修正**）。

        原块整体搬入（8 空格层 → 方法体层，未改缩进）。
        `per_shot_artifacts` / `artifacts` 以**原地修改**方式回传（dict 可变），
        所以调用方不用重新赋值 —— 这样即使搬出去也不会漏掉重渲后的新图。
        """
        # ---- 视觉闸：真的看图判「崩没崩」（2026-11-08）----
        #
        # 为什么加这道：可数审片只看存在/尺寸/串镜，**抓不到"脸崩了"**。
        # 真跑标定（EV4，22 镜）：faces=broken **2 镜**、低一致度 8 镜 ——
        # 这 2 镜以前会直接进成片。
        #
        # 纪律：**未审 != 通过**（模型不给 JSON / 调用失败都记 reviewed=False）。
        if getattr(self, "vision_review_enabled", False):
            try:
                import json as _jv2

                # ⚠️ 工作目录必须在这里取：前面几段各自用过 `_wd`/`_wd_rb`，
                # 但它们**出了作用域就不存在** —— 真跑踩到 `NameError: _wdv`
                # （2026-11-08，视觉闸因此整段没跑，而图还是那张崩的）。
                _wdv = getattr(self, "_workdir", None) or getattr(self, "workdir", None)

                from little_crew.agent.llm import LlmClient as _LC
                from little_crew.review import vision_review as _vr

                _imgs = {}
                for _s4 in picked:
                    _nm = (per_shot_artifacts.get(_s4.shot_id) or [""])[0]
                    _hit = list(Path(str(_wdv)).rglob(_nm)) if (_wdv and _nm) else []
                    if _hit:
                        _imgs[_s4.shot_id] = str(_hit[0])
                _vrres = None
                # ---- 优先走**职位**（2026-11-12）----
                # 以前这里直接 `new LlmClient()` 调模型：24 次调用**不进预算账本、
                # 不进调用树、没有跨族检查**。现在先问编排器有没有 `continuity_supervisor`（场记）；
                # 绑了就按职位调（自动进账/进 span），没绑才退回直调。
                # 2026-11-24 职业合并：场记并入审片 —— 执行 id 仍是隐藏 provider
                # `continuity_supervisor`，报告/画布归属 `review_board`。
                try:
                    if "continuity_supervisor" in (getattr(self.orch, "_impls", {}) or {}):
                        _qc_payload = {
                            "shot.image": dict(_imgs),
                            "shots": [shot.as_dict() for shot in picked],
                            "priorityShots": sorted(priority_shots),
                            "descriptions": {str(getattr(_s9, "shot_id", "")):
                                             str(getattr(_s9, "description", ""))
                                             for _s9 in picked},
                        }
                        _qc_out = self.orch.run_stage("continuity_supervisor", "shot.qc",
                                                      _qc_payload)
                        if getattr(_qc_out, "ok", False):
                            _rep = self.orch.blackboard.value("qc.report")
                            if isinstance(_rep, dict):
                                _vrres = _rep
                            else:
                                _res_o = getattr(_qc_out, "result", None)
                                _vrres = ((getattr(_res_o, "output", None) or {})
                                          .get("qc.report"))
                        if _vrres is None:
                            print("  ⚠️ 场记（质检）未产出 qc.report，退回直调视觉闸")
                except Exception as _e_qc:                        # noqa: BLE001
                    print(f"  ⚠️ 场记（质检）调用失败，退回直调：{type(_e_qc).__name__}: {_e_qc}")
                    _vrres = None
                if _vrres is None:
                    _vrres = _vr.review(
                        picked, _imgs,
                        # 视觉调用单次 45s（默认 120s）：12 镜 × 2 次尝试最坏拖半小时
                        # （EF29 实测视觉闸单独占 13 分钟）。构造器传，chat_image 没有该参数。
                        client=_LC(getattr(self, "vision_model", "") or "deepseek-flash",
                                   timeout_s=45),
                        max_shots=int(getattr(self, "vision_max_shots", 12)),
                        priority_shots=priority_shots)
                if _wdv:
                    (_outv := Path(str(_wdv)) / "delivery").mkdir(
                        parents=True, exist_ok=True)
                    (_outv / "vision_review.json").write_text(
                        _jv2.dumps(_vrres, ensure_ascii=False, indent=2),
                        encoding="utf-8")
                    # 质检员的产物也落盘（2026-11-12）：职位产物只进黑板的话，
                    # 跑完就没了 —— 报告/审计/复现都拿不到。
                    if isinstance(_vrres, dict) and _vrres.get("kind") == "qc.report":
                        (_outv / "qc.report.json").write_text(
                            _jv2.dumps(_vrres, ensure_ascii=False, indent=2),
                            encoding="utf-8")
                _bad = sum(1 for f in _vrres["findings"] if f["severity"] == "error")
                if not _vrres.get("reviewedCount"):
                    # ⚠️ 0 镜可判 != 没有崩镜（2026-11-11 EF27）：
                    # 全 47 镜的视觉调用都失败，终端却打印"严重 0 条" ——
                    # 读起来像"审过了、没问题"。必须显式说"等于没审"。
                    #
                    # ⚠️ 这段**本身不许抛**：EF29 就因为我用 `len(errors)` 处理
                    # 一个 int，把整段视觉闸炸成"未运行" —— 诚实性代码不能成为新的失败点。
                    self.vision_not_judged = True
                    try:
                        _n_err = int(_vrres.get("errors") or 0)
                    except Exception:                        # noqa: BLE001
                        _n_err = 0
                    print(f"  ⚠️ 视觉闸：0/{_vrres.get('total', len(picked))} 镜可判"
                          f"（{_n_err} 镜调用失败）"
                          f" —— **等于没审**，不能记作「没有崩图」")
                else:
                    print(f"  视觉闸：审 {_vrres['reviewedCount']}/{_vrres['total']} 镜"
                          f" · 严重 {_bad} 条 · 提示 {len(_vrres['findings']) - _bad} 条")
                self._vision_review = _vrres
            except Exception as _e_vr:                          # noqa: BLE001
                print(f"  ⚠️ 视觉闸未运行：{type(_e_vr).__name__}: {_e_vr}")

        # ---- 视觉闸 -> 定向重渲（2026-11-10 顺序修正）----
        #
        # 原来重渲写在视觉闸**之前**，findings 永远到不了它 ——
        # EF8 有一镜 faces-broken 判出却没重画。现在紧跟在视觉闸之后。
        #
        # 视觉闸（4.6x）能判「这一镜脸崩了」，但判完必须有人动 ——
        # 否则 finding 只是落盘，成片里还是那张崩的图。
        #
        # 机制不新造：编译器按 `provenance.seedDerivation` 派生种子，
        # 其中 `attempt` 进内容哈希 -> 把 attempt+1 就等于"同镜换一次尝试"，
        # 缓存必然 miss，图会被**真正重画**，旧图仍留在缓存里可追溯。
        self._vision_rework = {"kind": "vision.rework", "rerendered": [],
                               "failed": [], "skipped": [], "verified": []}
        try:
            _wd_vr = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            _vres = getattr(self, "_vision_review", None) or {}
            _errs = [f for f in (_vres.get("findings") or [])
                     if f.get("severity") == "error"]
            if _errs and getattr(self, "vision_rework_enabled", True):
                from little_crew.runtime import vision_rework as _vrw

                _targets = _vrw.plan(_errs, max_shots=int(
                    getattr(self, "vision_rework_max_shots", 4)))
                _ir_by_shot = {}
                for _s5, _ir5 in zip(picked, irs):
                    _ir_by_shot[str(_s5.shot_id)] = _ir5
                _log = {"kind": "vision.rework", "rerendered": [], "failed": [],
                        "skipped": [], "verified": []}
                for _tg in _targets:
                    _sid = str(_tg["shotId"])
                    _ir = _ir_by_shot.get(_sid)
                    if _ir is None:
                        _log["skipped"].append({"shotId": _sid,
                                                "reason": "没有这镜的 IR"})
                        continue
                    _ir2, _att = _vrw.bump_attempt(_ir)
                    try:
                        _rb2 = self._render([_ir2]) or {}
                        _outs = getattr(_rb2.get("batch"), "outcomes", ()) or ()
                        _names = sorted(getattr(_outs[0], "artifacts", {}) or {}) \
                            if _outs else []
                    except Exception as _e_r2:                   # noqa: BLE001
                        _log["failed"].append({"shotId": _sid, "attempt": _att,
                                               "error": f"{type(_e_r2).__name__}: {_e_r2}"})
                        continue
                    if not _names:
                        _log["failed"].append({"shotId": _sid, "attempt": _att,
                                               "error": "重画没有产物"})
                        continue
                    # **替换**原产物引用，让成片/证据链都用新图
                    per_shot_artifacts[_sid] = _names
                    artifacts[str(_ir2.get("graphId", ""))] = _names
                    _log["rerendered"].append({"shotId": _sid, "attempt": _att,
                                               "artifacts": _names,
                                               "kind": _tg.get("kind", ""),
                                               "reason": _tg.get("reason", "")})
                    print(f"  ↻ 重画 {_sid}（attempt {_att}）")
                # ---- 重画后**复验**（2026-11-12）----
                # 缺这一步时 `verified` 永远是空：重画可能还是崩的，但没人知道。
                # 只复验被重画的那几镜（最多 4 镜，成本可控）；复验失败**不阻断**。
                try:
                    _re_shots = []
                    _re_imgs = {}
                    for _rr in _log["rerendered"]:
                        _sid_r = str(_rr.get("shotId") or "")
                        _names_r = _rr.get("artifacts") or []
                        if not _sid_r or not _names_r:
                            continue
                        _hit_r = list(Path(str(_wd_vr)).rglob(_names_r[0])) if _wd_vr else []
                        if not _hit_r:
                            continue
                        _re_imgs[_sid_r] = str(_hit_r[0])
                        _re_shots.append(type("_S", (), {
                            "shot_id": _sid_r,
                            "description": next((str(getattr(s, "description", "") or "")
                                                 for s in picked
                                                 if getattr(s, "shot_id", "") == _sid_r), "")})())
                    if _re_images := _re_imgs:
                        from little_crew.agent.llm import LlmClient as _LC2

                        qc = (getattr(self.orch, "_impls", {}) or {}).get("continuity_supervisor")
                        client = getattr(qc, "client", None) or _LC2(
                            getattr(self, "vision_model", "") or "deepseek-flash", timeout_s=45)
                        _rv = _vr.review(_re_shots, _re_images, client=client,
                                         max_shots=len(_re_imgs))
                        reviewed_ids = {str(row.get("shotId")) for row in _rv.get("rows", ())
                                        if row.get("reviewed")}
                        _still_bad = {str(f.get("shotId")) for f in (_rv.get("findings") or ())
                                      if f.get("severity") == "error"}
                        for _rr in _log["rerendered"]:
                            _sid_r = str(_rr.get("shotId") or "")
                            _log["verified"].append({
                                "shotId": _sid_r,
                                "ok": _sid_r in reviewed_ids and _sid_r not in _still_bad,
                                "reviewed": int(_sid_r in reviewed_ids),
                                "stillBad": _sid_r in _still_bad,
                            })
                        _ok_n = sum(1 for v in _log["verified"] if v["ok"])
                        print(f"  ✓ 重画复验：{_ok_n}/{len(_log['verified'])} 镜通过"
                              + ("" if _ok_n == len(_log["verified"])
                                 else "（仍崩的镜已记录，不再自动重画）"))
                except Exception as _e_rv:                          # noqa: BLE001
                    print(f"  ⚠️ 重画复验未运行：{type(_e_rv).__name__}: {_e_rv}")

                self._vision_rework = _log
                if _wd_vr and _log["rerendered"]:
                    try:
                        (_ovr := Path(str(_wd_vr)) / "delivery").mkdir(
                            parents=True, exist_ok=True)
                        (_ovr / "vision_rework.json").write_text(
                            __import__("json").dumps(_log, ensure_ascii=False, indent=2),
                            encoding="utf-8")
                    except Exception:                        # noqa: BLE001
                        pass
        except Exception as _e_vrw:                          # noqa: BLE001
            print(f"  ⚠️ 视觉重渲未运行：{type(_e_vrw).__name__}: {_e_vrw}")

    def _stage_delivery_meta(self, picked: Sequence[Any],
                             per_shot_artifacts: Mapping[str, Any]) -> dict[str, Any]:
        """生成并写交付元数据：片尾 AI 标识、封面角标、mp4 隐式标识、署名、素材登记。"""
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        if not wd:
            return {}
        try:
            from little_crew.runtime import delivery_meta as _dm
        except Exception as e:                                # noqa: BLE001
            print(f"  ⚠️ 交付元数据模块不可用：{type(e).__name__}: {e}")
            return {}
        base = Path(str(wd))
        d = base / "delivery"
        # 找 master：delivery 下的 mp4（成片/合成结果都可能）
        masters = [str(p) for p in sorted(d.glob("*.mp4"))
                   if p.is_file() and "label" not in p.name]
        covers = [str(p) for p in sorted(d.glob("cover*"))
                  if p.is_file() and p.suffix.lower() in (".jpg", ".jpeg", ".png")
                  and "labeled" not in p.name]
        audio = [str(d / "mix.wav")] if (d / "mix.wav").is_file() else []
        # 角色锚点（已使用过的）
        anchors: dict[str, str] = {}
        try:
            table = getattr(self, "_anchor_table", None) or {}
            used = getattr(self, "_anchors_used", None) or {}
            ids = {c for cs in used.values() for c in (cs or ())}
            for cid in ids:
                if cid in table:
                    anchors[str(cid)] = str(table[cid])
        except Exception:                                     # noqa: BLE001
            anchors = {}
        models = [str(getattr(self, "engine_checkpoint", "") or ""),
                  str(getattr(self, "cloud_model", "") or "")]
        models = [m for m in dict.fromkeys(models) if m]
        attrs: list[str] = []
        try:
            from little_crew.governance.license import LicenseGate

            attrs = LicenseGate().collect_attributions(models)
        except Exception:                                     # noqa: BLE001
            attrs = []
        try:
            meta = _dm.build_delivery_meta(
                workdir=base, episode_id=self.episode_id,
                models=models, attributions=attrs, anchors=anchors,
                fonts=[], audio=audio, covers=covers, masters=masters)
        except Exception as e:                                # noqa: BLE001
            print(f"  ⚠️ 交付元数据生成失败：{type(e).__name__}: {e}")
            return {}
        self._delivery_meta = dict(meta)
        lab = meta.get("aiLabels") or {}
        print(f"  交付标识：显式={bool(lab.get('explicit'))}"
              f" 隐式={bool(lab.get('implicit'))}"
              f" 素材登记={'✓' if meta.get('sourceRegistryOk') else '✗'}"
              f"（{len(meta.get('sources') or ())} 项）")
        if meta.get("errors"):
            print(f"  ⚠️ 交付标识问题：{'；'.join(meta['errors'][:3])}")
        return {"ok": True, "meta": dict(meta)}

    def _stage_continuity(self, picked: Sequence[Any],
                          per_shot_artifacts: Mapping[str, Any]) -> dict[str, Any]:
        """跑场记的**跨镜审计**：相邻镜头比对（角色/道具/空间/轴线）。

        ⚠️ **只报警，不返工**：返工指令唯一出口是单镜质检（`qc.report`）。
        本阶段替代产物 `continuity.report` 进报告与 `delivery/continuity_audit.json`。

        2026-11-24 职业合并：**场记并入审片**。执行 id 仍是隐藏 provider
        `continuity_supervisor`（实现原样保留），但证据/画布归属 `review_board`。
        """
        impls = getattr(self.orch, "_impls", {}) or {}
        if "continuity_supervisor" not in impls:
            return {}
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        imgs: dict[str, str] = {}
        descs: dict[str, str] = {}
        shots: list[dict[str, Any]] = []
        for s in picked:
            sid = str(getattr(s, "shot_id", ""))
            descs[sid] = str(getattr(s, "description", "") or "")
            shots.append({"shotId": sid,
                          "sceneId": str(getattr(s, "scene_id", "") or ""),
                          "description": descs[sid],
                          "direction": getattr(s, "direction", {})})
            names = list(per_shot_artifacts.get(sid) or ())
            if not names or not wd:
                continue
            try:
                hit = list(Path(str(wd)).rglob(str(names[0])))
            except Exception:                                 # noqa: BLE001
                hit = []
            if hit:
                imgs[sid] = str(hit[0])
        payload = {"shot.image": imgs, "descriptions": descs,
                   "shots": shots,
                   "maxPairs": int(getattr(self, "continuity_pairs", 3))}
        try:
            # 隐藏 provider：执行 id 保留 `continuity_supervisor`（实现不重写），
            # 职位口径归 `review_board`（图/报告/编制都按合并职位显示）。
            out = self.orch.run_stage("continuity_supervisor",
                                      "continuity.check", payload)
        except Exception as e:                                # noqa: BLE001
            print(f"  ⚠️ 场记跨镜审计失败：{type(e).__name__}: {e}")
            return {}
        rep = self.orch.blackboard.value("continuity.report")
        if not isinstance(rep, Mapping):
            res_o = getattr(out, "result", None)
            rep = ((getattr(res_o, "output", None) or {}).get("continuity.report"))
        if not isinstance(rep, Mapping):
            return {"ok": False, "reason": "场记未产出 continuity.report"}
        self._continuity_report = dict(rep)
        try:
            if wd:
                (_o := Path(str(wd)) / "delivery").mkdir(parents=True,
                                                         exist_ok=True)
                import json as _jct

                (_o / "continuity_audit.json").write_text(
                    _jct.dumps(dict(rep), ensure_ascii=False,
                               indent=2, default=str), encoding="utf-8")
        except Exception:                                     # noqa: BLE001
            pass
        if rep.get("notJudged"):
            print("  ⚠️ 场记跨镜审计：一对也没判（等于没审，如实记录）")
        else:
            print(f"  场记跨镜审计：{rep.get('reviewedPairs', 0)} 对，"
                  f"{len(rep.get('issues') or ())} 项告警（只报警，不返工）")
        return {"ok": True, "report": dict(rep)}

    def _stage_compliance(self, picked: Sequence[Any],
                          per_shot_artifacts: Mapping[str, Any]) -> dict[str, Any]:
        """跑合规官：授权（LicenseGate 归口工具）+ 交付审计 + 内容 VLM 初审。

        **不阻断交付**（除非硬规则 DENY，此时报告 `blocking=True` 由上层决定是否发）；
        内容终审永远交人工/法务 —— 本阶段只产 `needs_human_review`。
        """
        impls = getattr(self.orch, "_impls", {}) or {}
        if "compliance_officer" not in impls:
            return {}
        wd = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
        imgs: dict[str, str] = {}
        descs: dict[str, str] = {}
        for s in picked:
            sid = str(getattr(s, "shot_id", ""))
            descs[sid] = str(getattr(s, "description", "") or "")
            names = list(per_shot_artifacts.get(sid) or ())
            if not names or not wd:
                continue
            hit: list[Path] = []
            try:
                hit = list(Path(str(wd)).rglob(str(names[0])))
            except Exception:                                 # noqa: BLE001
                hit = []
            if hit:
                imgs[sid] = str(hit[0])
        models = [str(getattr(self, "engine_checkpoint", "") or ""),
                  str(getattr(self, "cloud_model", "") or "")]
        models = [m for m in dict.fromkeys(models) if m]
        payload = {
            "shot.image": imgs,
            "descriptions": descs,
            "modelsUsed": models,
            # 交付物元数据：标识/署名/素材登记目前还没自动写入 →
            # 如实为空，报告会列成"待人工补齐"（不是假装通过）。
            "delivery": dict(getattr(self, "_delivery_meta", None) or {}),
        }
        try:
            out = self.orch.run_stage("compliance_officer", "compliance.check", payload)
        except Exception as e:                                # noqa: BLE001
            print(f"  ⚠️ 合规官调用失败：{type(e).__name__}: {e}")
            return {}
        report = self.orch.blackboard.value("compliance.report")
        if not isinstance(report, Mapping):
            res_o = getattr(out, "result", None)
            report = ((getattr(res_o, "output", None) or {})
                      .get("compliance.report"))
        if not isinstance(report, Mapping):
            return {"ok": False, "reason": "合规官未产出 compliance.report"}
        self._compliance_report = dict(report)
        try:
            if wd:
                (_outc := Path(str(wd)) / "delivery").mkdir(parents=True,
                                                            exist_ok=True)
                import json as _jc

                (_outc / "compliance.json").write_text(
                    _jc.dumps(dict(report), ensure_ascii=False,
                              indent=2, default=str), encoding="utf-8")
        except Exception:                                     # noqa: BLE001
            pass
        human = len(report.get("humanReview") or ())
        print(f"  合规官：{report.get('status')}"
              f"（人工复审 {human} 项；blocking={bool(report.get('blocking'))}）")
        return {"ok": True, "report": dict(report)}

    def _stage_image_review(self, picked, per_shot_artifacts, artifact_hashes,
                            *, attempted: int | None = None):
        """渲染产物可数审片（2026-11-10 抽出）。

        只审可数项（存在/尺寸/体积/串镜）—— 本机没有视觉能力时，
        至少把「没审什么」写进产物：缺观测 != 通过。
        """
        # ---- 渲染产物可数审片（§3.10.2 第二层，2026-11-05）----
        #
        # 审片接在**渲染之后**：审的是真产物，不是意图。
        # 但本机 LLM 客户端没有视觉能力，所以只审**可数项**
        # （存在/尺寸/体积/串镜），并把"没审什么"写进产物 ——
        # 缺观测 != 通过。
        try:
            from little_crew.review import image_review as _irv

            _base0 = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            _paths: dict[str, list[str]] = {}
            for _sid, _names in per_shot_artifacts.items():
                _got = []
                for _n in _names:
                    _f0 = Path(str(_base0)) / _n if _base0 else None
                    if _f0 is not None and not _f0.is_file():
                        _hits = list(Path(str(_base0)).rglob(_n)) if _base0 else []
                        _f0 = _hits[0] if _hits else _f0
                    _got.append(str(_f0) if _f0 is not None else "")
                _paths[_sid] = [x for x in _got if x]
            # 期望尺寸：本地引擎用 IR 分辨率；**云端后端产物尺寸由服务商决定**
            # （实测 1536x1024 请求返回 1672x941），用"首张实际尺寸"当基准，
            # 校验的是"所有镜一致"，而不是"等于本地配置"。
            _expect = None
            if isinstance(self.engine_resolution, (tuple, list)):
                _expect = tuple(self.engine_resolution)
            _be0 = getattr(self, "backend", None)
            _local0 = bool(getattr(_be0, "is_local_by_default", True)) if _be0 else True
            if not _local0:
                for _names0 in _paths.values():
                    for _p0 in _names0:
                        _got0 = _irv.png_size(_p0)
                        if _got0:
                            _expect = tuple(_got0)
                            break
                    if _expect and tuple(_expect) != tuple(self.engine_resolution or ()):
                        break
            _review = _irv.review(
                picked,
                artifacts_by_shot=_paths,
                expect_size=_expect,
                hashes_by_shot=dict(artifact_hashes),
            )
            _wd1 = getattr(self, "_workdir", None) or getattr(self, "workdir", None)
            if _wd1:
                (_out1 := Path(str(_wd1)) / "delivery").mkdir(parents=True, exist_ok=True)
                import json as _j1

                (_out1 / "image_review.json").write_text(
                    _j1.dumps(_review, ensure_ascii=False, indent=2),
                    encoding="utf-8")
            _err_n = int((_review.get("counts") or {}).get("error", 0))
            # ⚠️ **dry-run 不许谎报**（2026-11-06 体检发现）：
            # 没渲染时每个镜头都会被记成 `missing-artifact` 严重缺陷，
            # 一次 27 镜就是 27 条 error —— 看起来像灾难，实际是"没跑渲染"。
            # 判据：**一镜都没尝试渲染且没有失败**（真有失败时仍然要报）。
            if attempted is not None:
                _attempted = int(attempted)
            else:
                _attempted = int(getattr(self, "rendered", 0) or 0) + int(
                    getattr(self, "failed", 0) or 0)
            if _attempted == 0:
                _review["skipped"] = "dry-run（未尝试渲染），审片不适用"
                print("  审片（可数项）：未渲染 —— 跳过（不是通过）")
            else:
                print(f"  审片（可数项）：{_review['total']} 个产物 · 严重 {_err_n} 条")
            self._image_review = _review
        except Exception as _e_rv:                            # noqa: BLE001
            print(f"  ⚠️ 渲染审片未运行：{type(_e_rv).__name__}: {_e_rv}")

    def _run_advisory(self, script: Any, *, on_progress: Any = None
                      ) -> tuple[dict[str, Any], ...]:
        """跑**顾问批评家**：意见进报告，**不进裁定**。

        ## 为什么单独一个方法，而不是把它们加进 `_REVIEWERS_BY_ARTIFACT`

        加了就变成门禁审核者，而 `merge_reviews` 对多个审核者取**各维度最低分** ——
        于是加 3 个未标定的批评家会让"通过与否"取决于哪一个更爱挑刺。
        **那不是严谨，是随机。**

        所以先让它们产出真实意见、量命中率，再决定升不升门禁。
        这与 `PASS_THRESHOLD` 的标定是同一套纪律：**先有分布，再有权重。**

        ## 失败不阻断

        顾问挂了只是少一份意见 —— 不该让整集停下。
        但**失败要记下来**（`verdict="error"`），否则"顾问没意见"与
        "顾问没跑"就分不清了。
        """
        ids = tuple(getattr(self, "advisory_critics", ()) or ())
        if not ids or script is None:
            return ()
        try:
            from little_crew.agent.critic_llm import CriticLlm
            # 2026-11-24 职业合并：旧执行 id（如 continuity_supervisor）仍可用，
            # 但报告里的职位按合并后的 `review_board` 显示（执行实现另记）。
            from little_crew.agent.roles.core_crew import merged_owner
        except Exception:                                     # noqa: BLE001
            return ()

        # **用项目已有的渲染器**：`script_text()` 把 ScriptDraft 摊成可读文本，
        # 与定妆表用的是同一套（`alpha.40` 修过它丢 characters 的问题）。
        text = ""
        try:
            from little_crew.agent.character_sheet import script_text
            text = str(script_text(script) or "")
        except Exception:                                     # noqa: BLE001
            text = ""
        if not text.strip():
            for attr in ("as_text", "to_text"):
                v = getattr(script, attr, None)
                if callable(v):
                    try:
                        text = str(v())
                    except Exception:                         # noqa: BLE001
                        text = ""
                    if text.strip():
                        break
        if not text.strip():
            text = str(getattr(script, "text", "") or "")

        # ⚠️ **正文为空 -> 这不是"通过"，是"没审成"**（2026-10-18 实测）。
        #
        # 第一版没取到正文（`ScriptDraft` 没有 `as_text`），把空串喂给批评家，
        # 三个顾问齐刷刷返回 `PASS 100.0` —— **看起来全部合格，
        # 实际一个字都没看**。这正是"未检查 ≠ 已通过"的反面教材。
        # ⚠️ **判据要按类型与结构，不能只看"字符串空不空"。**
        #
        # 第一版只判 `text.strip()`，而 `script_text()` 对一个不相干对象
        # 会返回**非空的** repr —— 守卫没触发，批评家照样拿到垃圾文本。
        # 所以再叠一层：**不是 `ScriptDraft` 或没有场次，就不算可审。**
        try:
            from little_crew.agent.messages import ScriptDraft
            is_draft = isinstance(script, ScriptDraft)
            has_scenes = bool(getattr(script, "scenes", None))
        except Exception:                                     # noqa: BLE001
            is_draft, has_scenes = True, True
        if not text.strip() or not is_draft or not has_scenes:
            return tuple({"position": merged_owner(rid),
                          "implementation": rid if merged_owner(rid) != rid else "",
                          "verdict": "error",
                          "reason": ("取不到可审的剧本正文 —— "
                                     "**未审查，不算通过**"),
                          "issues": [], "total": 0.0} for rid in ids)

        from little_crew.agent.protocol import Budget, CallEnvelope

        out: list[dict[str, Any]] = []
        for rid in ids:
            _pos = merged_owner(rid)
            _impl = rid if _pos != rid else ""
            if on_progress is not None:
                try:
                    on_progress("advisory", rid, 0)
                except Exception:                             # noqa: BLE001
                    pass
            try:
                critic = CriticLlm(rid)
                env = CallEnvelope.root(
                    rid, critic.capability,
                    {critic.artifact_key: text}, Budget.unlimited(),
                    callee_kind="agent")
                res = critic(envelope=env, runtime=None)
            except Exception as e:                            # noqa: BLE001
                out.append({"position": _pos, "implementation": _impl,
                            "verdict": "error",
                            "reason": f"{type(e).__name__}: {e}"[:160],
                            "issues": [], "total": 0.0})
                continue
            if not res.ok:
                out.append({"position": _pos, "implementation": _impl,
                            "verdict": "error",
                            "reason": str(res.error_message)[:160],
                            "issues": [], "total": 0.0})
                continue
            # 产物键是**职位的产物名**（`CriticLlm.produce_key`），不是能力名。
            # 隐藏 provider 的产物名由 `provider_spec` 解析（合并前语义不变）。
            fb = (res.output or {}).get(critic.produce_key)
            if fb is None:
                out.append({"position": _pos, "implementation": _impl,
                            "verdict": "error",
                            "reason": "没有产出意见", "issues": [], "total": 0.0})
                continue
            out.append({
                "position": _pos,
                "implementation": _impl,
                "verdict": fb.verdict.value,
                "total": round(float(fb.score.total), 1) if fb.score else 0.0,
                "issues": [
                    {"severity": i.severity.value, "problem": i.problem[:200]}
                    for i in fb.issues[:8]],
            })
        return tuple(out)

    def _run_gate(self, *, batch: Any, picked: Sequence[Any],
                  irs: Sequence[Mapping[str, Any]]) -> Any:
        """对渲染产物跑验收门禁。

        返回 `ShotGateReport`；`verify_artifacts=False` 时返回 `None`
        （门禁关闭，证据里 `gate` 为空 —— 与"门禁全过"可区分）。

        **约束从哪来**：各镜自己的 IR（`ir["constraints"]`）。
        这正是 C1 那句"约束边不编译，而是生成可执行断言"的兑现点 ——
        约束跟着镜头走，所以门禁天然是**逐镜**的。
        """
        if not self.verify_artifacts:
            return None
        try:
            from little_crew.review import GateRunner
        except Exception:                                     # noqa: BLE001
            return None

        constraints: dict[str, list[Mapping[str, Any]]] = {}
        #: 镜头 id -> 该镜的 IR。返工规划器要用它判"动作会不会真的改变 IR"，
        #: 否则「把期望值写回已经是期望值的字段」就是恒等写入（审计 M-26）。
        ir_by_shot: dict[str, Mapping[str, Any]] = {}
        for s, ir in zip(picked, irs):
            constraints[s.shot_id] = list(ir.get("constraints") or ())
            ir_by_shot[s.shot_id] = ir

        # 产物按**镜头 id** 组织。`batch.outcomes` 的 graphId 形如
        # `G-{episode}-{shotId}`，这里减掉前缀还原成 shotId ——
        # 因为约束是按 shotId 记的，两边必须用同一个键。
        #
        # ⚠️ **直接把 `o.artifacts` 原样递过去，不要 `list(...)`。**
        # `CacheOutcome.artifacts` 是 **`{文件名: bytes}`** ——
        # 字节就在里面，门禁可以直接从内存量尺寸/字节数。
        # 早期写成 `list(...)` 只取了**键**（文件名字符串），
        # 于是 `measure_artifact` 拿不到字节、也解析不到文件，
        # 结果 `resolution_matches` 被判"缺观测 width/height"而**跳过** ——
        # **门禁接了却什么都不检查，且不报任何错。**
        prefix = f"G-{self.episode_id}-"
        artifacts: dict[str, Any] = {}
        for o in getattr(batch, "outcomes", ()):
            gid = str(getattr(o, "graph_id", ""))
            sid = gid[len(prefix):] if gid.startswith(prefix) else gid
            artifacts[sid] = getattr(o, "artifacts", None) or {}

        if not artifacts:
            return None
        # 传 resolve —— 产物引用上的尺寸/字节数实测为空，
        # 不传的话分辨率类约束会全被跳过（见 observe.py）。
        # 来自**镜头计划**的观测 —— 产物文件里量不出来的那些。
        # 不传的话 `count_at_most(field="characterCount")` 会被判"缺观测"而跳过。
        context: dict[str, Mapping[str, Any]] = {}
        for s in picked:
            entry: dict[str, Any] = {
                "characterCount": len(getattr(s, "characters", ()) or ()),
                # ⚠️ **键名必须是 `durationSec`**：这是 `review/observe.py` 的
                # `OPERATOR_NEEDS["duration_within"]` 要的名字。
                # 它在 2026-10 之前叫 `plannedDurationSec`，于是
                # `need - avail` 恒非空 -> 每条 `duration_within`（hard！）
                # 被**静默跳过**，报告里只写「未执行：缺观测」——
                # 看起来像"本机能力不足"，实际是字段名拼错。
                # 那条约束是防 H3 OOM 的硬上限，等于从未生效过。
                "durationSec": float(
                    getattr(s, "duration_sec", 0.0) or 0.0),
                #: `cast_consistent_with_text` 要的两个字段（2026-10-17）。
                # 它们是**文字层**的，产物文件里量不出来 ——
                # 只能从镜头计划带进来。
                "characters": list(getattr(s, "characters", ()) or ()),
                "description": str(getattr(s, "description", "") or ""),
            }
            # ---- L3：跨模型族盲读（C3 的第三层）----
            #
            # ⚠️ **只在真的需要时才调**（IR 里有盲读约束）。
            # 盲读要跑一次视觉模型，代价远高于 L1/L2 的纯计算；
            # 无条件调的话，"跑一集"会平白多出 N 次模型调用。
            if self.blind_reader is not None and self._wants_blind_read(
                    constraints.get(s.shot_id)):
                entry.update(self.blind_reader.observations_for(
                    s.shot_id, artifacts.get(s.shot_id)))
            context[s.shot_id] = entry
        return GateRunner().run(constraints_by_shot=constraints,
                                artifacts_by_shot=artifacts,
                                resolve=self.resolve_artifact,
                                context_by_shot=context,
                                ir_by_shot=ir_by_shot)

    # ---- 返工闭环 ------------------------------------------------------

    @staticmethod
    def _wants_blind_read(constraints: Any) -> bool:
        """这一镜的约束里有没有盲读类的。

        **按约束决定要不要付出模型调用的代价** —— 与 L2 一致性子同一个思路
        （那边是"有 `similarity` 类约束才算签名"）。
        """
        for c in (constraints or ()):
            a = c.get("assertion") if isinstance(c, Mapping) else None
            op = a.get("op") if isinstance(a, Mapping) else c.get("op")
            if op == "blind_read_verdict":
                return True
        return False

    def _repair_loop(self, *, gate_report: Any, batch: Any,
                     irs: list[dict[str, Any]], picked: Sequence[Any]
                     ) -> tuple[Any, Any, list[str], list[dict[str, Any]]]:
        """门禁判 RETRY -> 改 IR -> 只重跑那几镜 -> 复检。最多 N 轮。

        **三道防烧 GPU 的闸**（缺任一道，循环都可能白烧算力）：

        | 闸 | 作用 |
        |---|---|
        | `max_repair_rounds` | 硬上限。没有它，门禁不退让就会无限重跑 |
        | `repairable_shots()` | 动作**全不可应用**的镜头不重跑 —— 跑了也是同一张图 |
        | **IR 哈希必须变** | 没变就是命中缓存，重跑等于空转 |

        最后一道尤其重要：**它是"循环真的前进了"的唯一判据**。
        改 IR 是唯一能让哈希变的手段，所以返工动作必须是"对 IR 的编辑"。
        """
        from little_crew.review.repair import apply_repairs
        from little_crew.ir.canonical import content_hash

        log: list[str] = []
        #: 循环里**实际应用过**的动作（含轮次与镜头 id）。
        #:
        #: ⚠️ 必须单独累积：循环结束时最终裁定是 KEEP，
        #: 那里面**没有任何动作**（都修好了）——
        #: 而"当初改了什么"恰恰是审查方要追溯的东西。
        applied: list[dict[str, Any]] = []
        idx = {s.shot_id: i for i, s in enumerate(picked)}

        for round_no in range(1, self.max_repair_rounds + 1):
            if gate_report is None:
                break
            targets = gate_report.repairable_shots()
            if not targets:
                # 没有可修的镜头 —— **明确说出来**，不要静默结束。
                # 静默结束会让"循环跑了但没修任何东西"看起来像"循环成功"。
                pending = [r.artifact_id for r in gate_report.results
                           if r.verdict.value == "RETRY"]
                if pending:
                    log.append(
                        f"第 {round_no} 轮：{len(pending)} 镜需返工，"
                        f"但**没有可应用的动作**（能力缺失，不是参数问题）—— "
                        f"不重跑，如实上报")
                break

            log.append(f"第 {round_no} 轮：重跑 {len(targets)} 镜 —— "
                       f"{', '.join(targets)}")

            # 记下**这一轮实际用到的动作** —— 循环跑完后最终裁定是 KEEP，
            # 里面就没有动作了，而"当初改了什么"必须留在证据里。
            for sid in targets:
                for act in gate_report.actions_for(sid):
                    if getattr(act, "applicable", False):
                        applied.append({
                            "round": round_no, "shotId": sid,
                            **act.as_dict(),
                        })

            # ---- 改 IR ----
            changed: list[int] = []
            for sid in targets:
                i = idx.get(sid)
                if i is None:
                    continue
                actions = gate_report.actions_for(sid)
                new_ir, alog = apply_repairs(irs[i], actions)
                for line in alog:
                    log.append(f"  {sid}: {line}")
                # **哈希必须变** —— 没变说明动作没实际改到东西
                try:
                    before = content_hash(irs[i])
                    after = content_hash(new_ir)
                except Exception:                             # noqa: BLE001
                    before = after = ""
                if before and before == after:
                    log.append(f"  {sid}: ⚠️ IR 未变化 —— 重跑会命中缓存，"
                               f"跳过（这是「动作没改到东西」的信号）")
                    continue
                irs[i] = new_ir
                changed.append(i)

            if not changed:
                log.append(f"第 {round_no} 轮：没有任何镜头的 IR 发生变化 —— "
                           f"停止（继续只会空转）")
                break

            # ---- 只重跑改过的那几镜 ----
            sub_irs = [irs[i] for i in changed]
            rstats = self._render(sub_irs)
            sub_batch = rstats["batch"]

            # ---- 把重跑结果合并回总批次 ----
            #
            # **按 graphId 对齐**：重跑用的还是同一批 IR（只是内容改了），
            # 所以 graphId 不变，可以直接替换。
            from little_crew.runtime.cached_render import CachedBatch

            by_gid = {str(getattr(o, "graph_id", "")): o
                      for o in self._outcomes_of(sub_batch)}
            merged = [by_gid.get(str(getattr(o, "graph_id", "")), o)
                      for o in self._outcomes_of(batch)]
            batch = CachedBatch(outcomes=tuple(merged))

            # ---- 复检 ----
            gate_report = self._run_gate(batch=batch, picked=picked, irs=irs)

        # ⚠️ **`irs` 不用返回** —— 它是 list，上面的改动是**原地**的，
        # 调用方看得到。而 `batch` 是**重新赋值**，**必须**返回：
        # 局部变量绑定不会传播回调用方。
        #
        # 这个区别踩过坑：早期签名返回了 `batch` 但调用方**没有接**，
        # 于是调用方拿到的还是**首跑**的 batch ——
        # 产物清单指向旧图、门禁报告来自新裁定，**两者对不上**，
        # 而且不报任何错。（日志丢空也是同一个原因：
        # `repair_log` 只被写进了函数内的局部 `gate_dict`。）
        return gate_report, batch, log, applied
