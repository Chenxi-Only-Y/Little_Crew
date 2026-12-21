"""Run controls, rework and artifact lookup."""
from __future__ import annotations

import json
import os
import time
from urllib.parse import unquote
from little_crew.runtime.run_registry import RunState
from little_crew.runtime.run_registry import WorkdirBusy


def route(self, method, path, body, parts, *, director_task=None, stream_files=False):
    if (method == "GET" and len(parts) == 4 and parts[:2] == ["v1", "runs"]
            and parts[3] == "graph"):
        from little_crew.runtime.pipeline_graph import build_graph
        from little_crew.runtime.progress import (pause_effective,
                                                  pause_requested)

        r = self.runs.get(parts[2])
        if r is None:
            return 404, {"error": f"未知 runId {parts[2]!r}"}
        wd = self.runs.workdir(r.run_id)
        graph = build_graph(roster=None, workdir=wd,
                            episode_id=str((r.result or {}).get("episodeId") or ""))
        # 镜头清单（2026-11-24）：前端打回要能选"只重算哪几镜"。
        # 来源是交付清单 `episode.master.json` 的 `shots`；运行中还没写就返回空。
        _shots: list[dict[str, str]] = []
        try:
            if wd is not None:
                _man = wd / "delivery" / "episode.master.json"
                if _man.is_file():
                    _mj = json.loads(_man.read_text(encoding="utf-8")) or {}
                    for _s in (_mj.get("shots") or ()):
                        if not isinstance(_s, dict):
                            continue
                        _sid = str(_s.get("shotId") or _s.get("shot_id")
                                   or _s.get("id") or "")
                        if _sid:
                            _shots.append({"id": _sid,
                                           "title": str(_s.get("title") or _sid)})
        except (OSError, json.JSONDecodeError, TypeError):
            _shots = []
        return 200, {"graph": graph, "view": "position",
                     "paused": bool(wd and pause_effective(wd)),
                     "pauseRequested": bool(wd and pause_requested(wd)),
                     "shots": _shots,
                     "state": r.state, "stage": r.stage}

    if (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "runs"]
            and parts[3] in ("pause", "resume")):
        r = self.runs.get(parts[2])
        if r is None:
            return 404, {"error": f"未知 runId {parts[2]!r}"}
        if r.state not in (RunState.PENDING, RunState.RUNNING):
            return 409, {"error": "该任务已结束，不能暂停/继续"}
        if r.kind == "engine-workflow":
            return self.engine_workflows.control(r.run_id, parts[3])
        try:
            return 200, self.runs.control_episode(r.run_id, parts[3])
        except WorkdirBusy as exc:
            return 409, {"error": str(exc)}

    # 人工打回（2026-11-24）：暂停之后，指定某个产物/职位"重做"。
    # 做法：写 REWORK 标记 -> 暂停中的运行在阶段边界停下 -> 用**落盘的原始请求**
    # + 新随机数在同一工作目录重开一个运行。不做原地回退（会绕开门禁/检查点语义）。
    if (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "runs"]
            and parts[3] == "rework"):
        from little_crew.runtime.canvas_plan import stage_for_artifacts
        from little_crew.runtime.progress import (clear_rework, pause_requested,
                                                  write_rework)

        r = self.runs.get(parts[2])
        if r is None:
            return 404, {"error": f"未知 runId {parts[2]!r}"}
        if r.state not in (RunState.PENDING, RunState.RUNNING):
            return 409, {"error": "该任务已结束，不能打回"}
        wd = self.runs.workdir(r.run_id)
        if wd is None:
            return 409, {"error": "找不到该任务的工作目录"}
        if not pause_requested(wd):
            return 409, {"error": "请先暂停任务，再在运行图上打回（暂停发生在上一个阶段边界）"}
        artifacts = [str(a) for a in (body.get("artifacts") or ()) if str(a)]
        roles = [str(x) for x in (body.get("roles") or ()) if str(x)]
        shots = [str(x) for x in (body.get("shots") or ()) if str(x)]
        if not artifacts and not roles and not shots:
            return 400, {"error": "要打回哪个产物/职位/镜头？请给 artifacts、roles 或 shots"}
        # ⚠️ 按 runId 找原始请求：工作目录会被复用，只存一份会被后来者覆盖。
        request_file = wd / "runs" / f"{r.run_id}.request.json"
        if not request_file.is_file():
            request_file = wd / "run.request.json"       # 兼容老路径
        if not request_file.is_file():
            return 409, {"error": "该任务没有保存原始请求，无法自动重开；请重新提交一集"}
        try:
            original = json.loads(request_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return 409, {"error": "原始请求损坏，无法重开；请重新提交一集"}
        if not isinstance(original, dict):
            return 409, {"error": "原始请求格式不对，无法重开"}
        # 能只重跑受影响段吗？看上一轮有没有留下该阶段之前的检查点。
        from little_crew.runtime.stage_resume import (
            checkpoint_options as _cp_opts,
            checkpoint_stage as _ck_stage,
            inputs_for as _ck_inputs2,
            payload as _ck_payload2,
        )

        _canvas_stage = stage_for_artifacts(artifacts, roles)
        _cp_stage = _ck_stage(_canvas_stage)
        _ckinfo = _ck_payload2(
            wd, _cp_stage,
            inputs=_ck_inputs2(episode_id=str(original.get("episodeId") or "API"),
                               script=str(original.get("script") or ""),
                               options=_cp_opts(original)))
        _resumed = bool(_ckinfo.get("resume"))
        rework = {
            "kind": "episode.rework",
            "artifacts": artifacts,
            "roles": roles,
            "shots": shots,
            "note": str(body.get("note") or "")[:500],
            "stage": _canvas_stage,
            "checkpointStage": _cp_stage,
            "resumed": _resumed,
            "reuse": list(_ckinfo.get("reuse") or ()),
            "recompute": list(_ckinfo.get("recompute") or ()),
            "nonce": int(time.time() * 1000) % 1_000_000,
            "requestedAt": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        write_rework(wd, rework)
        # 等暂停中的运行在边界停下（正常 <1s；慢阶段给 60s 上限）
        _wait_s = float(os.environ.get("LITTLE_CREW_REWORK_WAIT") or 60.0)
        deadline = time.time() + _wait_s
        while time.time() < deadline:
            cur = self.runs.get(r.run_id)
            if cur is not None and cur.state in RunState.TERMINAL:
                break
            time.sleep(0.2)
        cur = self.runs.get(r.run_id)
        if cur is not None and cur.state not in RunState.TERMINAL:
            # 等不到边界就把标记撤掉 —— 否则会留下"标记在、运行已结束"的死状态，
            # 用户再点打回只会得到"任务已结束，不能打回"。
            clear_rework(wd)
            return 409, {"error": f"任务未能在 {_wait_s:.0f} 秒内停在阶段边界，"
                                 "已撤销本次打回标记；请等阶段边界后再试"}
        rebody = {**original, "rework": rework, "allowReuse": True}
        if _resumed:
            rebody["from"] = _cp_stage
        # 版本留痕（2026-11-24）：打回会在同一目录覆盖 delivery/。用**硬链接**
        # 把上一版拷到 revisions/<时间>/（同盘零拷贝）；硬链接不可用就只记
        # 文件清单 —— 绝不为了"留证"把几百 MB 视频真拷一遍。
        revision = ""
        try:
            delivery = wd / "delivery"
            if delivery.is_dir() and any(delivery.iterdir()):
                rev = wd / "revisions" / time.strftime("%Y%m%d-%H%M%S")
                rev.mkdir(parents=True, exist_ok=True)
                import shutil as _shutil

                try:
                    _shutil.copytree(delivery, rev / "delivery",
                                     copy_function=os.link)
                except Exception:                       # noqa: BLE001
                    files = sorted(str(p.relative_to(delivery))
                                   for p in delivery.rglob("*") if p.is_file())
                    (rev / "filelist.json").write_text(
                        json.dumps({"files": files}, ensure_ascii=False,
                                   indent=2), encoding="utf-8")
                (rev / "meta.json").write_text(json.dumps(
                    {"kind": "revision", "runId": r.run_id, "rework": rework},
                    ensure_ascii=False, indent=2), encoding="utf-8")
                revision = str(rev)
        except Exception:                               # noqa: BLE001
            pass
        try:
            new_run = self.runs.create(
                "episode", workdir=wd,
                episode_id=str(rebody.get("episodeId") or "API"),
                allow_reuse=True)
        except WorkdirBusy as exc:
            return 409, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        handler = self.handlers.episode
        self.runs.start(new_run, lambda rr: handler(rebody, rr))
        try:
            new_run.emit("人工打回",
                         note=rework["note"] or "无备注",
                         target="、".join(shots or roles or artifacts),
                         scope=("只重跑受影响段" if _resumed else "完整重跑"))
        except Exception:                               # noqa: BLE001
            pass
        return 200, {"ok": True, "runId": new_run.run_id,
                     "previousRunId": r.run_id,
                     "from": _canvas_stage, "checkpointStage": _cp_stage,
                     "resumed": _resumed,
                     "reusedStages": list(_ckinfo.get("reuse") or ()),
                     "recomputeStages": list(_ckinfo.get("recompute") or ()),
                     "artifacts": artifacts, "roles": roles, "shots": shots,
                     "revision": revision,
                     "note": rework["note"]}

    if method == "GET" and parts == ["v1", "capabilities"]:
        return 200, self.handlers.capabilities()

    if (method == "GET" and len(parts) >= 4 and parts[:2] == ["v1", "runs"]
            and parts[3] == "artifacts"):
        r = self.runs.get(parts[2])
        if r is None:
            return 404, {"error": f"未知 runId {parts[2]!r}"}
        root = str((r.result or {}).get("deliveryDir") or "")
        if len(parts) == 4:
            return 200, self.handlers.artifacts(root)
        return self.handlers.artifact_file(root, unquote("/".join(parts[4:])))

    if method == "GET" and parts == ["v1", "runs"]:
        runs = self.runs.all()
        if all(key not in body for key in ("limit", "offset", "archive")):
            return 200, {"runs": [r.as_dict() for r in runs if r.kind != "engine-workflow"]}
        limit = body.get("limit", 10)
        offset = body.get("offset", 0)
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 100 or offset < 0:
            return 400, {"error": "运行记录分页参数无效。"}
        archive = body.get("archive", 0)
        if type(archive) is not int or archive not in (0, 1):
            return 400, {"error": "运行记录归档筛选无效。"}
        cutoff = time.time() - 90 * 86400
        runs = [r for r in runs if bool(archive) == (
            r.state in RunState.TERMINAL and (r.finished_at or r.created_at) < cutoff
        )]
        end = offset + limit
        return 200, {"runs": [
            {"runId": r.run_id, "kind": r.kind, "state": r.state, "stage": r.stage,
             "createdAt": r.created_at,
             "result": {key: (r.result or {}).get(key) for key in ("title", "episodeId")}}
            for r in runs[offset:end]
        ], "nextOffset": end if end < len(runs) else None}

    if (method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "runs"]):
        r = self.runs.get(parts[2])
        if r is None:
            return 404, {"error": f"未知 runId {parts[2]!r}"}
        payload = dict(r.as_dict())
        if r.kind == "engine-workflow":
            return 200, {**payload, **self.engine_workflows.pause_status(r.run_id)}
        # 暂停状态（2026-11-24）：`pauseRequested` 是"请求了"，`paused` 是
        # "runner 真停在边界上等" —— 两者分开，UI 才不会在渲染中途谎报已暂停。
        try:
            from little_crew.runtime.progress import (pause_effective,
                                                      pause_requested)

            wd = self.runs.workdir(r.run_id)
            payload["pauseRequested"] = bool(wd and pause_requested(wd))
            payload["paused"] = bool(wd and pause_effective(wd))
        except Exception:                                 # noqa: BLE001
            payload["pauseRequested"] = False
            payload["paused"] = False
        return 200, payload

    return None
