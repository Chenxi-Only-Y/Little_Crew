"""多集顺序跑（2026-11-17）：把 `series/` 台账 + 当前剧集接起来。

```
scripts/E01.txt, E02.txt, ...  ->  逐集跑 episode_demo（带系列台账）
                                  ->  scene views 决策/复用/升档
                                  -> 回写 series/series.json
```

用法：
```powershell
$env:PYTHONPATH="<项目>\\src"
python tools/series_run.py --series-dir research/series/最后一班-迷你 \
    --scripts-dir research/series/最后一班-迷你/scripts \
    --shots 2 --render-path cloud --scene-views --hero-max 1
```
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _episode_id(stem: str) -> str:
    s = stem.strip()
    return s if s else "EP"


def _read_object(path: Path) -> dict:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _boundary_frames(workdir: Path) -> list[str]:
    """按成片顺序取当前镜头，优先使用补拍更新过的镜头清单。"""
    from little_crew.runtime.episode import artifact_resolver
    from little_crew.runtime.shot_manifest import view

    records = view(workdir)["shots"]
    master = _read_object(workdir / "delivery" / "episode.master.json")
    resolve = artifact_resolver(workdir)
    frames = []
    image_suffixes = {".png", ".jpg", ".jpeg", ".webp"}
    for shot in master.get("shots") or ({"shotId": sid} for sid in records):
        item = records.get(shot.get("shotId"), {})
        out = Path(str(item.get("out") or ""))
        if item.get("status") == "ok" and out.is_file():
            frames.append(str(out))
            continue
        for name in shot.get("artifacts") or ():
            artifact = resolve(name)
            if artifact and artifact.suffix.lower() in image_suffixes and artifact.is_file():
                frames.append(str(artifact))
                break
    if master.get("shots") or records:
        return frames
    # 兼容只有镜头文件、没有镜头清单的早期工作目录。
    return [str(path) for path in sorted((workdir / "assets").glob("*.png"))]


def _frame_hash(path: str) -> str:
    try:
        with Path(path).open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").hexdigest()
    except OSError:
        return ""


def _boundary_retake_judge(workdir: Path, prev_frames: list[str]):
    """B2 自动循环的复审判官：真调 `boundary_audit.audit_visual`（VLM）。

    - 本章边界帧优先取本次重拍 shot 的 shot manifest `out`（真补拍产物）
    - 缺少可复审的新帧时，判为黄项并转人工。
    - 注意：这里会真的调云端 VLM（只有 `--boundary-vlm` 且两章都有帧时才会接线）
    """
    from little_crew.runtime import shot_manifest as _sm
    from little_crew.runtime.boundary_audit import audit_visual

    def judge(ctx: dict) -> dict:
        wd = Path(str(workdir))
        frames: list[str] = []
        for sid in list(ctx.get("shots") or ()):
            rec = _sm.load(wd, str(sid)) or {}
            out = Path(str(rec.get("out") or ""))
            if rec.get("status") == "ok" and out.is_file():
                frames.append(str(out))
        return audit_visual(prev_frames, frames,
                            composite=wd / "boundary_retake_compare.jpg")

    return judge


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--series-dir", required=True)
    ap.add_argument("--scripts-dir", default="")
    ap.add_argument("--episodes", type=int, default=0, help="跑前 N 集（0=全部）")
    ap.add_argument("--shots", type=int, default=2)
    ap.add_argument("--render-path", default="cloud")
    ap.add_argument("--crew-profile", default="standard")
    ap.add_argument("--scene-views", action="store_true", default=False)
    ap.add_argument("--scene-concepts", action="store_true", help="云端逐场终稿概念图")
    ap.add_argument("--hero-max", type=int, default=2)
    ap.add_argument("--tier3-series-max", type=int, help="全剧不同 Tier3 场景的上限")
    ap.add_argument("--series-budget-cny", help="全剧出图预算，单位为元")
    ap.add_argument("--episode-budget-cny", help="每集各自可用的上限，单位为元")
    ap.add_argument("--budget-config", default="", help="系列出图预算 JSON（全剧及单集额度、出图计价、Tier3 场景上限）")
    ap.add_argument("--no-llm", action="store_true")
    ap.add_argument("--resume", action=argparse.BooleanOptionalAction, default=True)
    ap.add_argument("--out-root", default="")
    ap.add_argument("--mode", choices=["serial", "parallel", "hybrid"], default="serial",
                    help="执行模式：serial 串行；parallel 并行；hybrid 并行+边界串行审")
    ap.add_argument("--plan", default="", help="chapter_plan.json（章卡/契约/依赖）")
    ap.add_argument("--retake-red", action="store_true",
                    help="边界红项自动只补拍边界镜（B2 自动循环，需要 shot manifest）")
    ap.add_argument("--retake-max", type=int, default=2,
                    help="边界红自动补拍最多尝试次数（默认 2；0=不自动补拍只升级）")
    ap.add_argument("--boundary-vlm", action="store_true",
                    help="边界画面也用 VLM 审（默认只审契约）")
    ap.add_argument("--timeout", type=int, default=1800)
    a = ap.parse_args()

    series_dir = Path(a.series_dir).resolve()
    scripts_dir = Path(a.scripts_dir).resolve() if a.scripts_dir else series_dir / "scripts"
    if not scripts_dir.is_dir():
        print(f"  ❌ 找不到剧本目录：{scripts_dir}")
        return 2
    scripts = sorted(scripts_dir.glob("*.txt"))
    if not scripts:
        print("  ❌ 目录里没有 *.txt 剧本")
        return 2
    plan: dict = {}
    if (a.boundary_vlm or a.retake_red) and not a.plan:
        ap.error("--boundary-vlm 和 --retake-red 需要 --plan")
    if a.plan:
        plan = json.loads(Path(a.plan).read_text(encoding="utf-8"))
        from little_crew.runtime.chapter_plan import topo_order, validate_plan
        _errs = validate_plan(plan)
        if _errs:
            print("  ❌ chapter_plan 校验失败：", _errs[:5])
            return 2
        _order = topo_order(plan)
        _by_id = {str(c.get("chapterId")): c for c in plan.get("chapters") or []}
        _files = {s.stem: s for s in scripts}
        _ordered = []
        for cid in (_order[:a.episodes] if a.episodes > 0 else _order):
            f = _files.get(cid)
            if f is None:
                print(f"  ❌ 找不到章节 {cid} 的剧本文件")
                return 2
            _ordered.append((_by_id[cid], f))
        scripts = [f for _c, f in _ordered]
    elif a.episodes > 0:
        scripts = scripts[:a.episodes]
    out_root = Path(a.out_root).resolve() if a.out_root else ROOT / "outputs" / "_series" / series_dir.name
    out_root.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(ROOT / "src")
    env["PYTHONIOENCODING"] = "utf-8"
    env["LITTLE_CREW_ALLOW_UNVERIFIED"] = "1"
    env["LITTLE_CREW_SERIES_DIR"] = str(series_dir)
    chapters = {str(chapter["chapterId"]): chapter for chapter in plan.get("chapters", ())}

    from little_crew.runtime.chapter_plan import build_brief
    from little_crew.runtime.stage_checkpoint import input_hash
    from little_crew.runtime.series_budget import SeriesBudget, configure
    from little_crew import net

    try:
        budget_config = json.loads(Path(a.budget_config).read_text(encoding="utf-8")) if a.budget_config else None
        policy = configure(series_dir, limit_cny=a.series_budget_cny,
                           episode_limit_cny=a.episode_budget_cny,
                           tier3_max=a.tier3_series_max, config=budget_config)
    except (ValueError, OSError, RuntimeError) as exc:
        ap.error(f"系列预算无效：{exc}")
    budget_identity = {key: policy[key] for key in
                       ("enabled", "limitCny", "episodeLimitCny", "episodeLimitsCny", "tier3SeriesMax", "scope",
                        "channelLimitsCny", "requestMaxCny") if key in policy}

    def run_episode(script: Path) -> dict:
        ep = _episode_id(script.stem)
        wd = out_root / ep
        delivery = wd / "delivery"
        report_path = delivery / "run.report.json"
        identity_path = delivery / "series-inputs.json"
        brief_data = build_brief(plan, ep) if ep in chapters else None
        try:
            fingerprint = input_hash(script.read_text(encoding="utf-8"), {
                "episodeId": ep, "brief": brief_data, "renderPath": a.render_path,
                "shots": a.shots, "crewProfile": a.crew_profile,
                "sceneViews": a.scene_views, "heroMax": a.hero_max, "noLlm": a.no_llm,
                "sceneConcepts": a.scene_concepts, "seriesBudget": budget_identity,
                "seriesDir": str(series_dir),
            })
        except (OSError, ValueError) as exc:
            return {"episodeId": ep, "ok": False, "resumed": False, "rc": 2,
                    "coverage": None, "wallS": 0, "failure": f"剧本读取失败：{exc}"}
        report = _read_object(report_path)
        resumed = (a.resume and bool(report.get("ok"))
                   and _read_object(identity_path).get("inputHash") == fingerprint)
        rc, tail, wall = 0, "", 0.0
        if not resumed:
            cmd = [sys.executable, "-X", "utf8", "-m", "little_crew.runtime.episode_demo",
                   "--story-file", str(script), "--workdir", str(wd),
                   "--episode-id", ep, "--shots-target", str(a.shots),
                   "--render-path", a.render_path, "--crew-profile", a.crew_profile,
                   "--accept-script", "--series-dir", str(series_dir),
                   "--scene-views-hero-max", str(a.hero_max)]
            if a.scene_views:
                cmd.append("--scene-views")
            if a.scene_concepts:
                cmd.append("--scene-concepts")
            if a.no_llm:
                cmd.append("--scene-views-no-llm")
            if brief_data is not None:
                wd.mkdir(parents=True, exist_ok=True)
                brief = wd / "episode.brief.json"
                brief.write_text(json.dumps(brief_data, ensure_ascii=False, indent=2),
                                 encoding="utf-8")
                cmd += ["--episode-brief", str(brief)]
            prior = report_path.stat() if report_path.is_file() else None
            identity_path.unlink(missing_ok=True)
            started = time.monotonic()
            try:
                result = subprocess.run(cmd, cwd=str(ROOT), env=env, capture_output=True,
                                        text=True, encoding="utf-8", errors="replace",
                                        timeout=a.timeout)
                rc = result.returncode
                tail = (result.stderr or result.stdout or "").strip()[-600:]
            except subprocess.TimeoutExpired:
                rc, tail = -9, f"timeout>{a.timeout}s"
            except OSError as exc:
                rc, tail = -1, f"{type(exc).__name__}: {exc}"
            wall = round(time.monotonic() - started, 1)
            current = report_path.stat() if report_path.is_file() else None
            if current is None or (prior is not None and prior.st_mtime_ns == current.st_mtime_ns):
                report = {}
            else:
                report = _read_object(report_path)
            if rc == 0 and report.get("ok"):
                identity_path.write_text(json.dumps({"inputHash": fingerprint}), encoding="utf-8")
        sv = _read_object(delivery / "scene_views.json")
        concepts = _read_object(delivery / "scene_concepts.json") if a.scene_concepts else {}
        ok = bool(report.get("ok")) and rc == 0
        return {"episodeId": ep, "rc": rc, "ok": ok, "resumed": resumed,
                "shots": report.get("rendered"), "coverage": report.get("coverage"),
                "wallS": report.get("wallSeconds") or wall,
                "sceneCostCny": sv.get("costCny"),
                "sceneConceptsReady": concepts.get("ready"),
                "sceneConceptsTotal": len(concepts.get("scenes") or {}),
                "tierSource": (sv.get("tierPlan") or {}).get("source"),
                "reusedScenes": sum(1 for view in (sv.get("scenes") or {}).values()
                                    if view.get("reused")),
                "sceneFailed": sv.get("failed"),
                "failure": "" if ok else (tail[-160:] or str(report.get("reason") or "")[:160]
                                           or "未产出有效运行报告")}

    t_all = time.time()
    previous_id = ""
    prev_exit = None
    prev_frames: list[str] = []
    rows: list[dict] = []
    boundaries: list[dict] = []
    injection: dict = {"kind": "pilot.injection", "checks": []}

    def finish_episode(row: dict) -> None:
        nonlocal previous_id, prev_exit, prev_frames
        ep = row["episodeId"]
        budget = SeriesBudget.open(series_dir, ep) if policy else None
        authorize = budget.authorize_request if budget else None
        wd = out_root / ep
        chapter = chapters.get(ep)
        if chapter and row["ok"]:
            from little_crew.runtime.boundary_audit import audit_contract, audit_visual

            frames = _boundary_frames(wd)
            before, current = prev_frames[-1:], frames[:1]
            entry = chapter.get("entry")
            inputs = {"validatorVersion": 2, "previousId": previous_id, "exit": prev_exit, "entry": entry,
                      "useVlm": a.boundary_vlm, "retakeRed": a.retake_red,
                      "retakeMax": a.retake_max,
                      "frames": [_frame_hash(path) for path in before + current]
                                if a.boundary_vlm else []}
            target = wd / "delivery" / "boundary.json"
            cached = _read_object(target) if row["resumed"] else {}
            if cached.get("auditInputs") == inputs:
                boundary = cached
                row.update(boundary.get("retake") or {})
                row["boundaryReused"] = True
            else:
                contract = audit_contract(prev_exit, entry) if prev_exit is not None else {
                    "kind": "boundary.contract",
                    "level": "yellow" if previous_id else "green",
                    "ok": None if previous_id else True, "diffs": [],
                    "note": "前一章未交付" if previous_id else "第一章无前序"}
                visual = {"kind": "boundary.visual", "level": "skip", "ok": None,
                          "diffs": [], "judge": "",
                          "note": "第一章无前序" if not previous_id else "未开启 VLM"}
                if previous_id and a.boundary_vlm:
                    with net.request_budget(authorize):
                        visual = audit_visual(before, current, composite=wd / "boundary_compare.jpg")
                initial = "red" if "red" in (contract["level"], visual["level"]) else (
                    "yellow" if "yellow" in (contract["level"], visual["level"]) else "green")
                boundary = {"kind": "boundary.audit", "chapterId": ep, "level": initial,
                            "initialLevel": initial, "contract": contract, "visual": visual,
                            "retakeScope": "boundary_shots_only" if initial == "red" else ""}
                retake = {}
                if initial == "red":
                    from little_crew.runtime import boundary_retake

                    try:
                        repair = boundary_retake.plan(boundary, wd)
                        boundary_retake.write(wd, repair)
                        retake.update(retakePlanned=bool(repair.get("needRetake")),
                                      retakeShots=repair.get("retakeShots"))
                        if a.retake_red:
                            judge = _boundary_retake_judge(wd, before) if (
                                a.boundary_vlm and before and current) else None
                            options = {"authorize": lambda model: budget.authorize_render("retake", model)} if budget else {}
                            with net.request_budget(authorize):
                                loop = boundary_retake.run_retake_loop(
                                    wd, boundary, retake_shots=list(repair.get("retakeShots") or ()),
                                    judge=judge, max_retries=a.retake_max,
                                    episode_id=ep, series_id=series_dir.name, **options)
                            retake.update({"retakeAttempts": loop.get("attempts"),
                                           "retakeEscalated": bool(loop.get("escalated")),
                                           "retakeLevel": loop.get("level"),
                                           "retakeHint": loop.get("lastHint"),
                                           "retakeResult": {"ok": loop.get("ok"),
                                                            "costCny": loop.get("costCny"),
                                                            "shots": loop.get("shots")}})
                            boundary["level"] = loop.get("level") or initial
                            boundary["retakeVerified"] = bool(loop.get("ok"))
                            frames = _boundary_frames(wd)
                            if a.boundary_vlm:
                                inputs["frames"] = [_frame_hash(path) for path in before + frames[:1]]
                    except Exception as exc:                  # noqa: BLE001
                        retake.update(retakeError=f"{type(exc).__name__}: {str(exc)[:160]}",
                                      retakeEscalated=True, retakeLevel=initial)
                    row.update(retake)
                boundary["auditInputs"] = inputs
                boundary["retake"] = retake
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(json.dumps(boundary, ensure_ascii=False, indent=2),
                                  encoding="utf-8")
            row["boundary"] = boundary["level"]
            row["boundaryVisual"] = boundary["visual"]["level"]
            if boundary["level"] != "green" or row.get("retakeEscalated"):
                row["boundaryStatus"] = "待人工"
            elif boundary.get("retakeVerified"):
                row["boundaryStatus"] = "补拍通过"
            elif not previous_id:
                row["boundaryStatus"] = "首章"
            else:
                row["boundaryStatus"] = "仅契约" if boundary["visual"]["level"] == "skip" else "通过"
            boundaries.append(boundary)
            prev_exit = chapter.get("exit")
            prev_frames = frames[-1:]
        else:
            prev_exit, prev_frames = None, []
        previous_id = ep

        rows.append(row)
        mark = "↷" if row["resumed"] else "✅" if row["ok"] else "❌"
        print(f"  {mark} {ep} rc={row['rc']} 覆盖={row['coverage']} 墙钟={row['wallS']}s "
              f"边界={row.get('boundaryStatus', '—')}"
              + ("" if row["ok"] else f" · {row['failure'][:80]}"), flush=True)
        if row.get("retakeAttempts") is not None:
            status = "升级人工" if row.get("retakeEscalated") else row.get("retakeLevel")
            print(f"    边界重拍：attempts={row['retakeAttempts']} · {status}"
                  f" · hint={str(row.get('retakeHint') or '')[:80]}", flush=True)

    if a.mode in ("parallel", "hybrid"):
        from concurrent.futures import ThreadPoolExecutor

        with ThreadPoolExecutor(max_workers=min(4, len(scripts))) as executor:
            for row in executor.map(run_episode, scripts):
                finish_episode(row)
    else:
        for script in scripts:
            finish_episode(run_episode(script))

    total_cost = round(sum(float((r.get("sceneCostCny") or 0)) for r in rows), 2)
    retake_cost = round(sum(float(((r.get("retakeResult") or {}).get("costCny") or 0))
                            for r in rows), 4)
    retake_escalated = [str(r.get("episodeId")) for r in rows
                        if r.get("retakeEscalated")]
    # ---- 并行开场景视图：如实进 summary（#8：台账写已加合并锁）----
    _parallel = a.mode in ("parallel", "hybrid")
    _scene_parallel = bool(_parallel and a.scene_views)
    summary = {"kind": "series.run", "seriesDir": str(series_dir),
               "episodes": len(rows), "ok": sum(1 for r in rows if r.get("ok")),
               "wallS": round(time.time() - t_all, 1),
               "mode": a.mode,
               "sceneViews": bool(a.scene_views),
               "sceneViewsParallel": _scene_parallel,
               "sceneViewsNoLlm": bool(a.no_llm),
               "heroMax": int(a.hero_max),
               "sceneConcepts": a.scene_concepts,
               "sceneConceptsReady": sum(int(row.get("sceneConceptsReady") or 0) for row in rows),
               "sceneConceptsTotal": sum(int(row.get("sceneConceptsTotal") or 0) for row in rows),
               "sceneCostCny": total_cost,
               "retakeCostCny": retake_cost,
               "retakeEscalated": retake_escalated,
               "reusedScenes": sum(int(r.get("reusedScenes") or 0) for r in rows),
               "boundaries": boundaries,
               "boundaryPending": [r["episodeId"] for r in rows if r.get("boundaryStatus") == "待人工"],
               "injectionOk": (injection.get("ok") if plan else None),
               "rows": rows}
    if policy:
        summary["budget"] = configure(series_dir)
    # ---- 注入错误验证（R1）：故意破坏契约，必须检出 ----
    if plan:
        from little_crew.runtime.boundary_audit import audit_contract
        _chs = [dict(c) for c in (plan.get("chapters") or [])]
        if len(_chs) >= 2:
            _mut = json.loads(json.dumps(plan))
            _mut["chapters"][1]["entry"] = dict(_mut["chapters"][1].get("entry") or {})
            _mut["chapters"][1]["entry"]["characters"] = []
            _mut["chapters"][1]["entry"]["placeKey"] = "错误地点"
            _d = audit_contract(plan["chapters"][0].get("exit"),
                                _mut["chapters"][1].get("entry"))
            injection["checks"].append({
                "case": "人物消失+地点改变",
                "detected": _d["level"] == "red",
                "diffs": _d["diffs"]})
        injection["ok"] = bool(injection["checks"]) and all(
            c["detected"] for c in injection["checks"])
        (series_dir / "injection-report.json").write_text(
            json.dumps(injection, ensure_ascii=False, indent=2), encoding="utf-8")
    if plan:
        summary["injectionOk"] = injection.get("ok")
    (series_dir / "boundary-summary.json").write_text(
        json.dumps({"kind": "pilot.boundaries", "boundaries": boundaries},
                   ensure_ascii=False, indent=2), encoding="utf-8")
    (series_dir / "run-summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 多集运行汇总", "",
             f"- 剧集目录：`{series_dir}`",
             f"- 成功：**{summary['ok']}/{summary['episodes']}**",
             f"- 执行模式：`{a.mode}`"
             + ("（**并行开场景视图**" +
                ("，LLM 档位规划" if not a.no_llm else "，no-LLM/启发式档位")
                + f"，hero-max={a.hero_max}）" if _scene_parallel else ""),
             f"- 场景视图成本：**¥{total_cost}** · 复用场景 {summary['reusedScenes']} 场",
             f"- 边界重拍：**¥{retake_cost}** · 升级人工 {len(retake_escalated)} 集"
             + (f"（{', '.join(retake_escalated)}）" if retake_escalated else ""),
             f"- 边界待人工：{', '.join(summary['boundaryPending']) or '无'}",
             f"- 总墙钟：{summary['wallS']}s", "",
             "| 集 | 结果 | 覆盖 | 墙钟s | 场景¥ | 复用场 | 档位来源 | 边界 | 重拍 |",
             "|---|---|---|---|---|---|---|---|---|"]
    if a.scene_concepts:
        lines.insert(6, f"- 终稿概念图：{summary['sceneConceptsReady']}/{summary['sceneConceptsTotal']} 场")
    if policy:
        budget_report = summary["budget"]
        limits = budget_report["byChannelCny"]
        budget_state = "" if budget_report["enabled"] else "（已停用，历史数据）"
        lines.insert(5, f"- 系列预算{budget_state}：估算已用 ¥{budget_report['spentCny']}，预留 "
                        f"¥{budget_report['reservedCny']}，Tier3 {budget_report['tier3Used']}"
                        f"/{budget_report['tier3SeriesMax'] if budget_report['tier3SeriesMax'] is not None else '不限'}")
        lines.insert(6, "- 分类估算（元） " + " · ".join(f"{channel} {value}" for channel, value in limits.items()))

    def _retake_cell(r: dict) -> str:
        if not r.get("retakeLevel"):
            return "—"
        _n = int(r.get("retakeAttempts") or 0)
        if r.get("retakeEscalated"):
            return f"升级({_n}次)"
        return f"{r['retakeLevel']}({_n}次)" if _n else str(r["retakeLevel"])

    for r in rows:
        lines.append(f"| {r['episodeId']} | {'✅' if r.get('ok') else '❌'} "
                     f"| {r.get('coverage')} | {r.get('wallS')} "
                     f"| {r.get('sceneCostCny')} | {r.get('reusedScenes')} "
                     f"| {r.get('tierSource') or ''} | {r.get('boundaryStatus') or '—'} | {_retake_cell(r)} |")
    (series_dir / "run-summary.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"  --- {summary['ok']}/{summary['episodes']} 成功 · 场景¥{total_cost} · "
          f"重拍¥{retake_cost} · 墙钟 {summary['wallS']}s"
          + (" · 并行开场景视图" if _scene_parallel else "")
          + (f" · 重拍升级 {len(retake_escalated)} 集：{', '.join(retake_escalated)}"
             if retake_escalated else ""))
    print(f"  汇总：{series_dir / 'run-summary.md'}")
    return 0 if summary["ok"] == summary["episodes"] and not summary["boundaryPending"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
