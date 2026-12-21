"""对外接口自检（2026-11-11）：能力清单 / 产物列表 / 下载 / 路径穿越。

CLI 子命令的检查在 `cli/check.py` 里 —— 否则会形成 `api -> cli` 反向依赖
（架构守卫会拦，实测抓过一次）。

不占端口、不调模型：直接调 `ApiServer.route(...)` 与 `build_parser()`。
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from little_crew.api.server import ApiServer

_r = []


def check(name, cond, detail=""):
    _r.append((name, bool(cond), detail))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    print("=" * 66)
    print("对外接口 —— 自检")
    print("=" * 66)

    srv = ApiServer()

    print(); print("A. 能力清单")
    st, cap = srv.route("GET", "/v1/capabilities", {})
    check("A1 ★★★ 200 且带名册规模", st == 200 and cap.get("roster") == 21,
          f"{st} {cap.get('roster')}")
    check("A2 ★★★ 给出「在链路」数量（不许只给名册数）",
          cap.get("inChain") == 19, str(cap.get("inChain")))
    check("A3 ★★ 列出任务→模型（4 类）",
          len(cap.get("modelsByTask") or {}) == 4, str(cap.get("modelsByTask")))
    check("A4 ★★ 列出端点与 API 清单",
          "comfyui" in (cap.get("endpoints") or {}) and cap.get("api"),
          str(cap.get("api"))[:60])

    print(); print("B. 产物列表 / 下载")
    run = srv.runs.create("episode")
    run.result = {}
    st2, empty = srv.route("GET", f"/v1/runs/{run.run_id}/artifacts", {})
    check("B1 ★★★ 还没交付 -> 200 + 说明（不是 500）",
          st2 == 200 and empty.get("count") == 0 and empty.get("note"), str(empty)[:60])

    td = Path(tempfile.mkdtemp()) / "delivery"
    td.mkdir(parents=True)
    (td / "episode.mp4").write_bytes(b"MP4DATA")
    (td / "run.report.json").write_text("{}", encoding="utf-8")
    run.result = {"deliveryDir": str(td)}
    st3, listing = srv.route("GET", f"/v1/runs/{run.run_id}/artifacts", {})
    names = [f["name"] for f in listing.get("files") or []]
    check("B2 ★★★ 列出交付文件与大小",
          st3 == 200 and "episode.mp4" in names and listing.get("count") == 2, str(names))
    st4, data = srv.route("GET", f"/v1/runs/{run.run_id}/artifacts/episode.mp4", {})
    check("B3 ★★★ 下载返回原始字节", st4 == 200 and data == b"MP4DATA",
          f"{st4} {type(data).__name__}")
    st5, miss = srv.route("GET", f"/v1/runs/{run.run_id}/artifacts/nope.mp4", {})
    check("B4 ★★ 不存在的文件 -> 404", st5 == 404, str(miss)[:50])

    print(); print("C. 安全：路径穿越")
    for bad in ("..", "../secret", "a/b", "..%2Fx"):
        stx, payload = srv.route("GET", f"/v1/runs/{run.run_id}/artifacts/{bad}", {})
        check(f"C1 ★★★ 拒绝非法名 {bad!r}", stx in (400, 404), f"{stx} {payload}")
    st6, unr = srv.route("GET", "/v1/runs/不存在/artifacts", {})
    check("C2 ★★ 未知 runId -> 404（不是 500）", st6 == 404, str(unr)[:50])

    print(); print("F. 单镜接口 /v1/shot（2026-11-12）")
    st, shot = srv.route("POST", "/v1/shot",
                         {"prompt": "午后山坡，风吹花穗", "width": 832,
                          "height": 480, "steps": 8})
    check("F1 ★★★ 只编译不渲（dryRun=true）且给内容哈希",
          st == 200 and shot.get("dryRun") is True and bool(shot.get("contentHash")),
          str(shot)[:70])
    check("F2 ★★ 编译出的请求体带提示词与尺寸",
          "午后山坡" in str((shot.get("body") or {}).get("prompt"))
          and (shot.get("body") or {}).get("width") == 832,
          str(shot.get("body"))[:70])
    st2, bad = srv.route("POST", "/v1/shot", {})
    check("F3 ★★★ 缺 prompt -> 400（不是 500）", st2 == 400, str(bad)[:60])

    print(); print("G. 任务表落盘（重启不丢 runId）")
    import tempfile as _tf

    from little_crew.api.server import RunRegistry, RunState

    with _tf.TemporaryDirectory() as td:
        reg = RunRegistry(td)
        run = reg.create("episode")
        run.state = RunState.SUCCEEDED
        reg.touch(run)
        reg2 = RunRegistry(td)
        check("G1 ★★★ 重启后仍能查到该 runId",
              reg2.get(run.run_id) is not None, str(run.run_id))
        run2 = reg.create("episode")
        run2.state = RunState.RUNNING
        reg.touch(run2)
        reg3 = RunRegistry(td)
        got = reg3.get(run2.run_id)
        check("G2 ★★★ 重启前在跑的任务 -> unknown（不假装成功）",
              got is not None and got.state == RunState.UNKNOWN,
              str(getattr(got, "state", None)))

    print(); print("E. 路由 404")
    st7, nf = srv.route("GET", "/v1/nope", {})
    check("E1 ★★ 未知路径 -> 404 + 明确错误", st7 == 404 and "error" in nf, str(nf)[:60])

    print(); print("H. 静态前端托管（--web，2026-11-23）")
    # 存在理由：`frontend/dist` 之前没有部署路径 —— 只能 `npm run dev`（5173 代理）。
    # 这里守四条边界：不配就不接管、配了能开、越界拦、`/v1` 不被吞。
    from little_crew.api.server import content_type_for

    st0, p0 = srv.route("GET", "/", {})
    check("H1 ★★★ 未配置 --web 时 `/` 仍是 404（不静默接管根路径）",
          st0 == 404 and "error" in p0, str(p0)[:60])

    with tempfile.TemporaryDirectory() as wd:
        root = Path(wd)
        (root / "index.html").write_text("<!doctype html><div id=root>x</div>",
                                         encoding="utf-8")
        (root / "assets").mkdir()
        (root / "assets" / "index-abc123.js").write_text("console.log(1)",
                                                         encoding="utf-8")
        (root / "assets" / "index-abc123.css").write_text("body{margin:0}",
                                                          encoding="utf-8")
        web = ApiServer(web_root=root)
        st1, body = web.route("GET", "/", {})
        check("H2 ★★★ 配置后 `/` 返回 index.html 字节",
              st1 == 200 and type(body) is bytes and b'id=root' in body,
              f"{st1} {type(body).__name__}")
        st2, deep = web.route("GET", "/workspace/previs", {})
        check("H3 ★★ 深链回退 index.html（SPA 刷新不 404）",
              st2 == 200 and b'id=root' in deep, f"{st2}")
        st3, js = web.route("GET", "/assets/index-abc123.js", {})
        check("H4 ★★★ 静态资源按路径命中（不是一律回退 index.html）",
              st3 == 200 and b"console.log" in js, f"{st3}")
        st4, miss = web.route("GET", "/assets/missing.js", {})
        check("H5 ★★★ 带后缀的缺失文件 -> 404（不拿 HTML 顶替，否则是 MIME 假象）",
              st4 == 404 and "error" in miss, f"{st4} {str(miss)[:50]}")
        st5, _ = web.route("GET", "/v1/nope", {})
        check("H6 ★★★ `/v1/*` 不被静态托管吞掉（仍是 404 JSON）", st5 == 404, str(st5))
        st6, _ = web.route("GET", "/../../pyproject.toml", {})
        st7b, _ = web.route("GET", "/%2e%2e/%2e%2e/pyproject.toml", {})
        check("H7 ★★★ 静态路径越界被拒（403/404）", st6 in (403, 404) and st7b in (403, 404),
              f"{st6} {st7b}")
        check("H8 ★★★ Content-Type 认得出 Vite 产物（js/css/html/svg/woff2/mp4）",
              content_type_for("/assets/a.js").startswith("text/javascript")
              and content_type_for("/assets/a.css").startswith("text/css")
              and content_type_for("/").startswith("text/html")
              and content_type_for("/a.svg") == "image/svg+xml"
              and content_type_for("/a.woff2") == "font/woff2"
              and content_type_for("/a.mp4") == "video/mp4",
              content_type_for("/assets/a.js"))

    print(); print("I. 计划画布 / 实时图 / 暂停（2026-11-24）")
    # 先建画布再跑：预览接口要能独立给出一张计划（不依赖运行）
    st, plan = srv.route("POST", "/v1/plan", {"episodeId": "E01", "script": "[场1] 站台"})
    check("I1 ★★★ POST /v1/plan -> 200 且是计划画布",
          st == 200 and plan.get("kind") == "canvas.plan" and plan.get("nodes"), str(st))
    check("I2 ★★★ 计划覆盖名册职位（合并职业按产物展开）",
          {n.get("roleId") for n in plan.get("nodes") or () if n.get("kind") == "crew"}
          >= {"producer", "dialogue_editor", "composer", "screenwriter"},
          str(len(plan.get("nodes") or ())))
    # 计划非法 -> 开跑前就 400（依赖被拆断不能等跑到一半）
    broken = {"kind": "canvas.plan", "nodes": [
        {"id": "crew:screenwriter:script.final", "kind": "crew",
         "roleId": "screenwriter", "artifactType": "script.final", "status": "skipped"},
        {"id": "crew:production_designer:art.bible", "kind": "crew",
         "roleId": "production_designer", "artifactType": "art.bible",
         "status": "planned", "requiredInputs": ["script.final"]}],
        "edges": [], "run": {"profile": "standard", "crewAdd": [], "crewRemove": [],
                             "commercial": False, "options": {}}}
    st_bad, bad = srv.route("POST", "/v1/episode",
                            {"script": "x", "out": str(Path(tempfile.mkdtemp()) / "ep"),
                             "plan": broken})
    check("I3 ★★★ 计划拆断了依赖 -> /v1/episode 400（不是跑一半才崩）",
          st_bad == 400 and "计划不可执行" in str(bad.get("error")), str(bad)[:80])

    # 实时图：手动造一个"运行中"的 run + 工作目录，验证按证据回填状态
    import json as _json
    import shutil as _shutil

    wd = Path(tempfile.mkdtemp()) / "run"
    (wd / "delivery").mkdir(parents=True)
    (wd / "delivery" / "run.report.json").write_text(
        _json.dumps({"episodeId": "E9"}), encoding="utf-8")
    run = srv.runs.create("episode", workdir=wd, episode_id="E9")
    st_g, live = srv.route("GET", f"/v1/runs/{run.run_id}/graph", {})
    check("I4 ★★★ GET /v1/runs/{id}/graph -> 实时图（含证据状态）",
          st_g == 200 and live.get("graph", {}).get("kind") == "pipeline.graph"
          and live.get("graph", {}).get("summary", {}).get("positions") == 21,
          f"{st_g} {live.get('graph', {}).get('summary')}")
    st_p, paused = srv.route("POST", f"/v1/runs/{run.run_id}/pause", {})
    check("I5 ★★★ 暂停请求与已生效分开（没有 runner 时只是请求）",
          st_p == 200 and paused.get("pauseRequested") is True
          and paused.get("paused") is False and (wd / "PAUSE").is_file(), str(paused))
    (wd / "PAUSED").write_text("paused", encoding="utf-8")
    st_one2, one2 = srv.route("GET", f"/v1/runs/{run.run_id}", {})
    check("I5b ★★★ runner 写 PAUSED 后才是已暂停",
          st_one2 == 200 and one2.get("pauseRequested") is True
          and one2.get("paused") is True, str(one2)[:80])
    (wd / "PAUSED").unlink(missing_ok=True)
    st_r, resumed = srv.route("POST", f"/v1/runs/{run.run_id}/resume", {})
    check("I6 ★★★ 可继续（PAUSE 移除）",
          st_r == 200 and resumed.get("pauseRequested") is False
          and resumed.get("paused") is False and not (wd / "PAUSE").is_file(),
          str(resumed))
    st_one, one = srv.route("GET", f"/v1/runs/{run.run_id}", {})
    check("I7 ★★ 任务详情带 paused 字段", st_one == 200 and "paused" in one, str(one)[:60])
    # 打回（2026-11-24）：必须"先暂停"；暂停后必须指明打回什么；
    # 没有落盘原始请求时宁可拒绝，也不乱重开。
    st_rw0, rw0 = srv.route("POST", f"/v1/runs/{run.run_id}/rework",
                            {"artifacts": ["shot.image"]})
    check("I8 ★★★ 未暂停时打回 -> 409 且提示先暂停",
          st_rw0 == 409 and "暂停" in str(rw0.get("error")), f"{st_rw0} {rw0}")
    srv.route("POST", f"/v1/runs/{run.run_id}/pause", {})
    st_rw1, rw1 = srv.route("POST", f"/v1/runs/{run.run_id}/rework", {})
    check("I9 ★★★ 暂停后未指明打回对象 -> 400",
          st_rw1 == 400 and "artifacts" in str(rw1.get("error")), f"{st_rw1} {rw1}")
    st_rw2, rw2 = srv.route("POST", f"/v1/runs/{run.run_id}/rework",
                            {"artifacts": ["shot.image"], "note": "人物不像"})
    check("I10 ★★★ 没有原始请求 -> 409（不乱重开）",
          st_rw2 == 409 and "原始请求" in str(rw2.get("error")), f"{st_rw2} {rw2}")
    srv.route("POST", f"/v1/runs/{run.run_id}/resume", {})

    # I11：打回的正路（用一个假 episode handler，避免真跑模型）：
    # 暂停 -> 打回 -> 原任务在边界停住 -> 同一工作目录用原始请求重开一个新运行。
    import os as _os_sfc
    import time as _tw
    import json as _jw2

    wd2 = Path(tempfile.mkdtemp()) / "rw"
    wd2.mkdir(parents=True)
    (wd2 / "run.request.json").write_text(_jw2.dumps(
        {"script": "[场1] 站台", "episodeId": "R1", "out": str(wd2)}),
        encoding="utf-8")
    old_run = srv.runs.create("episode", workdir=wd2, episode_id="R1")
    _stub = {"ok": False, "reason": "stub"}
    _orig_ep = srv.handlers.episode
    srv.handlers.episode = lambda body, run: _stub
    srv.runs.start(old_run, lambda rr: (_tw.sleep(0.5), _stub)[1])
    srv.route("POST", f"/v1/runs/{old_run.run_id}/pause", {})
    _os_sfc.environ["LITTLE_CREW_REWORK_WAIT"] = "15"
    try:
        st_rw3, rw3 = srv.route("POST", f"/v1/runs/{old_run.run_id}/rework",
                                {"artifacts": ["shot.image"], "note": "人物不像"})
    finally:
        _os_sfc.environ.pop("LITTLE_CREW_REWORK_WAIT", None)
        srv.handlers.episode = _orig_ep
    check("I11 ★★★ 暂停 -> 打回 -> 同一目录重开新运行",
          st_rw3 == 200 and rw3.get("runId") and rw3.get("runId") != old_run.run_id
          and rw3.get("from"), f"{st_rw3} {rw3}")
    new_run = srv.runs.get(str(rw3.get("runId") or ""))
    check("I12 ★★ 新运行记录了打回备注与前一个 runId",
          new_run is not None and str(rw3.get("note")) == "人物不像"
          and str(rw3.get("previousRunId")) == old_run.run_id, str(rw3)[:80])

    # I15：有检查点时，打回 = 只重跑受影响段（resumed=true，带 from/复用阶段）
    from little_crew.runtime import stage_checkpoint as _sc_sfc
    from little_crew.runtime.stage_resume import (
        checkpoint_options as _cpo_sfc, inputs_for as _inf_sfc)

    wd3 = Path(tempfile.mkdtemp()) / "rw2"
    wd3.mkdir(parents=True)
    _script3 = "[场1] 站台"
    _req3 = {"script": _script3, "episodeId": "R2", "out": str(wd3)}
    (wd3 / "run.request.json").write_text(_jw2.dumps(_req3), encoding="utf-8")
    _meta3 = dict(_inf_sfc(episode_id="R2", script=_script3,
                           options=_cpo_sfc(_req3)))
    _sc_sfc.save(wd3, "script", {"draft": {"kind": "script.draft", "text": _script3}},
                 meta=_meta3)
    _sc_sfc.save(wd3, "storyboard", {"shotList": {"kind": "shot.list", "shots": []}},
                 meta=_meta3)
    _sc_sfc.save(wd3, "render", {"irHashes": {"SH-1": "abc"},
                                  "irJson": {"SH-1": {"shotId": "SH-1"}}},
                 meta=_meta3)
    old2 = srv.runs.create("episode", workdir=wd3, episode_id="R2")
    _orig_ep2 = srv.handlers.episode
    srv.handlers.episode = lambda body, run: _stub
    srv.runs.start(old2, lambda rr: (_tw.sleep(0.5), _stub)[1])
    srv.route("POST", f"/v1/runs/{old2.run_id}/pause", {})
    _os_sfc.environ["LITTLE_CREW_REWORK_WAIT"] = "15"
    try:
        st_rw4, rw4 = srv.route("POST", f"/v1/runs/{old2.run_id}/rework",
                                {"artifacts": ["shot.image"], "note": "重拍"})
    finally:
        _os_sfc.environ.pop("LITTLE_CREW_REWORK_WAIT", None)
        srv.handlers.episode = _orig_ep2
    check("I15 ★★★ 有检查点 -> 打回可续跑（只重跑受影响段）",
          st_rw4 == 200 and rw4.get("resumed") is True
          and rw4.get("checkpointStage") == "render"
          and {"script", "storyboard"} <= set(rw4.get("reusedStages") or ()),
          f"{st_rw4} {rw4}")

    # I16：打回等不到阶段边界 -> 撤销标记（不留"标记在、运行已结束"的死状态）
    wd4 = Path(tempfile.mkdtemp()) / "rw3"
    wd4.mkdir(parents=True)
    (wd4 / "run.request.json").write_text(_jw2.dumps(
        {"script": "[场1] 站台", "episodeId": "R3", "out": str(wd4)}), encoding="utf-8")
    old3 = srv.runs.create("episode", workdir=wd4, episode_id="R3")
    _orig_ep3 = srv.handlers.episode
    srv.handlers.episode = lambda body, run: _stub
    srv.runs.start(old3, lambda rr: (_tw.sleep(1.5), _stub)[1])
    srv.route("POST", f"/v1/runs/{old3.run_id}/pause", {})
    _os_sfc.environ["LITTLE_CREW_REWORK_WAIT"] = "0.1"
    try:
        st_rw5, rw5 = srv.route("POST", f"/v1/runs/{old3.run_id}/rework",
                                {"artifacts": ["shot.image"]})
    finally:
        _os_sfc.environ.pop("LITTLE_CREW_REWORK_WAIT", None)
        srv.handlers.episode = _orig_ep3
    check("I16 ★★★ 打回等不到边界 -> 409 且撤销标记（不留死状态）",
          st_rw5 == 409 and "已撤销" in str(rw5.get("error"))
          and not (wd4 / "REWORK.json").is_file(), f"{st_rw5} {rw5}")

    # I17：原始请求按 runId 存（同目录重跑不会覆盖旧 run 的请求）
    out17 = Path("outputs/_sfc_reqrun")
    _orig_ep4 = srv.handlers.episode
    srv.handlers.episode = lambda body, run: _stub
    try:
        st_e17, e17 = srv.route("POST", "/v1/episode",
                                {"script": "[场1] 站台", "episodeId": "R4",
                                 "out": str(out17)})
    finally:
        srv.handlers.episode = _orig_ep4
    _rid17 = str(e17.get("runId") or "")
    check("I17 ★★★ 原始请求按 runId 落盘（不被后续运行覆盖）",
          st_e17 == 202 and _rid17
          and (out17 / "runs" / f"{_rid17}.request.json").is_file(),
          f"{st_e17} {_rid17}")

    # I18：运行图带本集镜头清单（前端"只重算哪几镜"要用）
    wd5 = Path(tempfile.mkdtemp()) / "rw5"
    (wd5 / "delivery").mkdir(parents=True)
    (wd5 / "delivery" / "episode.master.json").write_text(_jw2.dumps(
        {"kind": "episode.master", "shots": [{"shotId": "SH-1"}, {"shotId": "SH-2"}]},
        ensure_ascii=False), encoding="utf-8")
    run5 = srv.runs.create("episode", workdir=wd5, episode_id="R5")
    st_g5, g5 = srv.route("GET", f"/v1/runs/{run5.run_id}/graph", {})
    check("I18 ★★★ 运行图带镜头清单（shots）",
          st_g5 == 200 and [s.get("id") for s in (g5.get("shots") or ())]
          == ["SH-1", "SH-2"], f"{st_g5} {g5.get('shots')}")

    # I19：打回前把上一版交付归档（硬链接；不可用则文件清单）
    wd6 = Path(tempfile.mkdtemp()) / "rw6"
    (wd6 / "delivery").mkdir(parents=True)
    (wd6 / "delivery" / "keep.txt").write_text("v1", encoding="utf-8")
    (wd6 / "run.request.json").write_text(_jw2.dumps(
        {"script": "[场1] 站台", "episodeId": "R6", "out": str(wd6)}),
        encoding="utf-8")
    old6 = srv.runs.create("episode", workdir=wd6, episode_id="R6")
    _orig_ep6 = srv.handlers.episode
    srv.handlers.episode = lambda body, run: _stub
    srv.runs.start(old6, lambda rr: (_tw.sleep(0.5), _stub)[1])
    srv.route("POST", f"/v1/runs/{old6.run_id}/pause", {})
    _os_sfc.environ["LITTLE_CREW_REWORK_WAIT"] = "15"
    try:
        st_rw6, rw6 = srv.route("POST", f"/v1/runs/{old6.run_id}/rework",
                                {"artifacts": ["shot.image"], "note": "重拍"})
    finally:
        _os_sfc.environ.pop("LITTLE_CREW_REWORK_WAIT", None)
        srv.handlers.episode = _orig_ep6
    _rev = Path(str(rw6.get("revision") or ""))
    check("I19 ★★★ 打回前归档上一版交付（revisions + meta）",
          st_rw6 == 200 and _rev.is_dir()
          and (_rev / "meta.json").is_file()
          and ((_rev / "delivery" / "keep.txt").is_file()
               or (_rev / "filelist.json").is_file()),
          f"{st_rw6} {_rev}")

    # I20：打回请求里的 shots 原样传给重开运行（镜头级打回）
    wd7 = Path(tempfile.mkdtemp()) / "rw7"
    wd7.mkdir(parents=True)
    (wd7 / "run.request.json").write_text(_jw2.dumps(
        {"script": "[场1] 站台", "episodeId": "R7", "out": str(wd7)}),
        encoding="utf-8")
    old7 = srv.runs.create("episode", workdir=wd7, episode_id="R7")
    seen7: list = []
    _orig_ep7 = srv.handlers.episode
    srv.handlers.episode = lambda body, run: (seen7.append(body), _stub)[1]
    srv.runs.start(old7, lambda rr: (_tw.sleep(0.5), _stub)[1])
    srv.route("POST", f"/v1/runs/{old7.run_id}/pause", {})
    _os_sfc.environ["LITTLE_CREW_REWORK_WAIT"] = "15"
    try:
        st_rw7, rw7 = srv.route("POST", f"/v1/runs/{old7.run_id}/rework",
                                {"artifacts": ["shot.image"], "shots": ["SH-9"]})
    finally:
        _os_sfc.environ.pop("LITTLE_CREW_REWORK_WAIT", None)
        srv.handlers.episode = _orig_ep7

    print(); print("K. A/B 双计划对比 + 双运行编排（2026-11-24）")
    st21, diff21 = srv.route("POST", "/v1/compare", {
        "script": "[场1] 站台", "episodeId": "AB1", "planOnly": True,
        "paramsA": {"styleHint": "国漫", "shotsTarget": 4},
        "paramsB": {"styleHint": "写实", "shotsTarget": 8, "voice": True},
    })
    _pd = diff21.get("planDiff") or {}
    check("I21 ★★★ 双计划对比：200 + 参数/结构差异",
          st21 == 200 and diff21.get("kind") == "compare.plan"
          and {"styleHint", "shotsTarget"} <= set((_pd.get("params") or {}))
          and _pd.get("identical") is False,
          f"{st21} {str(diff21)[:120]}")
    st21b, bad21 = srv.route("POST", "/v1/compare", {
        "script": "x", "episodeId": "AB1", "planOnly": True,
        "paramsA": {"nope": 1}})
    check("I21b ★★ 对比参数非法 -> 400", st21b == 400, f"{st21b} {bad21}")

    import time as _tw3
    _orig_ep8 = srv.handlers.episode
    srv.handlers.episode = lambda body, run: (_tw3.sleep(2.0), {"ok": False, "reason": "stub"})[1]
    try:
        st22, group = srv.route("POST", "/v1/compare", {
            "script": "[场1] 站台", "episodeId": "AB2",
            "out": "outputs/_sfc_compare",
            "paramsA": {"styleHint": "国漫"}, "paramsB": {"styleHint": "写实"}})
    finally:
        srv.handlers.episode = _orig_ep8
    _gid = str((group or {}).get("groupId") or "")
    _runs = (group or {}).get("runs") or {}
    check("I22 ★★★ 双运行：202 + 两个独立 runId", st22 == 202 and _gid
          and _runs.get("a") and _runs.get("b") and _runs["a"] != _runs["b"],
          f"{st22} {_runs}")
    st23, detail = srv.route("GET", f"/v1/compare/{_gid}", {})
    _sides = (detail or {}).get("sides") or {}
    check("I23 ★★★ 对比组详情：双侧状态可查",
          st23 == 200 and {"a", "b"} <= set(_sides)
          and all(v.get("state") for v in _sides.values()),
          f"{st23} {_sides}")
    st24, cancelled = srv.route("POST", f"/v1/compare/{_gid}/cancel", {"side": "a"})
    check("I24 ★★★ 取消其中一版", st24 == 200 and cancelled.get("ok") is True,
          f"{st24} {cancelled}")
    st25, promoted = srv.route("POST", f"/v1/compare/{_gid}/promote", {"side": "b"})
    check("I25 ★★★ 未完成的版本不得提升为交付", st25 == 409 and not promoted.get("chosen"),
          f"{st25} {promoted}")
    _ = (wd / "PAUSE").unlink(missing_ok=True) if False else None

    expected_runs = [rw3.get("runId"), rw4.get("runId"), rw6.get("runId"), rw7.get("runId"),
                     _rid17, _runs.get("a"), _runs.get("b")]
    checked_runs = [srv.runs.get(run_id) for run_id in expected_runs if run_id]
    deadline = _tw3.monotonic() + 5
    while any(run and run.state not in RunState.TERMINAL for run in checked_runs) and _tw3.monotonic() < deadline:
        _tw3.sleep(0.02)
    check("K4 ★★★ 后台路由任务全部进入终态且使用测试处理器",
          len(checked_runs) == len(expected_runs) and all(run and run.state in RunState.TERMINAL
                                                         and run.result == _stub for run in checked_runs))

    _sent = (seen7[-1].get("rework") or {}) if seen7 else {}
    check("I20 ★★★ 镜头级打回：shots 传给重开运行",
          st_rw7 == 200 and _sent.get("shots") == ["SH-9"]
          and (rw7.get("shots") or []) == ["SH-9"], f"{st_rw7} {_sent}")
    try:
        _shutil.rmtree(wd.parent, ignore_errors=True)
    except Exception:                                      # noqa: BLE001
        pass

    print(); print("J. 按阶段续跑（2026-11-24）")
    st13, b13 = srv.route("POST", "/v1/episode",
                          {"script": "x", "from": "no-such-stage",
                           "out": "outputs/_sfc_resume_a"})
    check("I13 ★★★ from 不是合法阶段 -> 400", st13 == 400 and "from 必须是" in str(b13.get("error")),
          f"{st13} {b13}")
    st14, b14 = srv.route("POST", "/v1/episode",
                          {"script": "x", "from": "render",
                           "out": "outputs/_sfc_resume_b"})
    check("I14 ★★★ 没有检查点却要续跑 -> 400（不静默整跑）",
          st14 == 400 and "无法从 render 续跑" in str(b14.get("error")), f"{st14} {b14}")

    n = sum(1 for _, ok, _ in _r if ok)
    print()
    for name, ok, detail in _r:
        print(f" [{'v' if ok else 'X'}] {name}")
        if detail and not ok:
            print(f"       {detail}")
    print("=" * 66)
    print(f"结果：{n}/{len(_r)} 通过")
    return 0 if n == len(_r) else 1


if __name__ == "__main__":
    raise SystemExit(main())
