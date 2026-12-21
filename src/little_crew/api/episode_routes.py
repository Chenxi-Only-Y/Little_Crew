"""Episode production, planning and comparison."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any
from little_crew.runtime.run_registry import RunState
from little_crew.runtime.run_registry import WorkdirBusy
from little_crew.api.api_paths import (
    _EPISODE_ID,
    _apply_episode_params,
    _episode_media,
    episode_series_dir,
    resolve_out,
    safe_out,
)


def route(self, method, path, body, parts, *, director_task=None, stream_files=False):
    if method == "POST" and parts == ["v1", "episode"]:
        # **同步**校验"客户端能自己发现"的错误，再开后台任务：
        #   · 缺 script      -> 400（否则后台失败，客户端拿着 runId 干等）
        #   · out 越界       -> 400（审计 M-25；绝不能在任意目录建目录）
        #   · episodeId 非法 -> 400（它会进 shotId 与检查点）
        #   · 换集进老目录   -> 400（审计 H-4 的同一类；显式 allowReuse 才放行）
        if not str(body.get("script") or "").strip():
            return 400, {"error": "请求体缺少 `script`"}
        ep_id = str(body.get("episodeId") or "API")
        if not _EPISODE_ID.match(ep_id):
            return 400, {"error": (f"episodeId 非法：{ep_id!r}"
                                   "（只允许字母数字与 _-，1~32 字符）")}
        # 计划画布（2026-11-24）：带上 plan = "按计划跑"。
        # 校验在这里做完 —— 关掉了别人还需要的产物生产者，必须**开跑前**就拒绝，
        # 而不是跑一半才发现（那正是计划画布要消灭的失败形态）。
        plan_payload: Any = None
        if body.get("plan") is not None:
            from little_crew.runtime.canvas_plan import body_from_plan, validate_plan

            patch, plan_errors = validate_plan(body.get("plan"))
            if plan_errors:
                return 400, {"error": "计划不可执行：" + "；".join(plan_errors)}
            body = {**body, **body_from_plan(patch)}
            plan_payload = body.get("plan")
        # 项目级参数（P0，2026-11-24）：schema 在 contracts/role_params.json，
        # 校验后翻译成请求字段；显式请求体里的同名字段优先（不被默认值覆盖）。
        if body.get("params") is not None:
            body, _param_errors = _apply_episode_params(body)
            if _param_errors:
                return 400, {"error": "参数不可用：" + "；".join(_param_errors)}
        try:
            from little_crew.runtime.role_overrides import parse_role_settings

            parse_role_settings(body.get("crewLlm"))
            _episode_media(body)
            target = resolve_out(body.get("out"))
            episode_series_dir(body)
            # 按阶段续跑（2026-11-24）：显式要 `from` 却没检查点/输入不一致时
            # 必须在**开跑前** 400 —— 否则客户端以为"只重跑受影响段"，
            # 实际却整条链路重算，费用和等待都翻倍。
            _from_req = str(body.get("from") or "").strip()
            if _from_req:
                from little_crew.runtime import stage_checkpoint as _sc_req
                from little_crew.runtime.stage_resume import (
                    checkpoint_options as _cp_req,
                    inputs_for as _in_req,
                    payload as _pl_req,
                )

                if _from_req not in _sc_req.STAGES:
                    raise ValueError(
                        f"from 必须是 {list(_sc_req.STAGES)} 之一，收到 {_from_req!r}")
                _chk_req = _pl_req(
                    target, _from_req,
                    inputs=_in_req(episode_id=ep_id,
                                   script=str(body.get("script") or ""),
                                   options=_cp_req(body)))
                if not _chk_req.get("resume"):
                    raise ValueError(
                        f"无法从 {_from_req} 续跑：{_chk_req.get('reason')}"
                        "（去掉 from 可完整重跑）")
        except (TypeError, ValueError) as e:
            return 400, {"error": str(e)}
        try:
            run = self.runs.create("episode", workdir=target, episode_id=ep_id,
                                   allow_reuse=body.get("allowReuse") is True)
        except WorkdirBusy as exc:
            return 409, {"error": str(exc)}
        except ValueError as exc:
            return 400, {"error": str(exc)}
        if plan_payload is not None:
            # 计划落盘：跑完的交付目录里能对账"当初是按哪份计划跑的"
            try:
                (target / "plan.json").write_text(
                    json.dumps({"kind": "canvas.plan.used", "plan": plan_payload},
                               ensure_ascii=False, indent=2), encoding="utf-8")
            except OSError:
                pass
        # 原始请求落盘（2026-11-24）：人工打回后要用**同一份请求**重开一个运行。
        # 不存它，"暂停 -> 打回"就只能靠调用方重新拼参数，而拼错是静默的。
        # ⚠️ **按 runId 存**：工作目录会被同一集重跑/重开复用，只存一份
        # `run.request.json` 会被后来者覆盖，导致打回旧 run 时重放新请求。
        try:
            base = {k: v for k, v in body.items() if k != "rework"}
            payload = json.dumps(base, ensure_ascii=False, indent=2)
            runs_dir = target / "runs"
            runs_dir.mkdir(parents=True, exist_ok=True)
            (runs_dir / f"{run.run_id}.request.json").write_text(
                payload, encoding="utf-8")
            # 兼容旧路径（已有工具/测试按这个位置找）
            (target / "run.request.json").write_text(payload, encoding="utf-8")
        except (OSError, TypeError):
            pass
        # 直接传函数（返回值会被 `start` 当作结果）——
        # 不要用 lambda 包一层去赋值 `run.result`，那会绕过异常处理机制。
        handler = self.handlers.episode
        self.runs.start(run, lambda r: handler(body, r))
        return 202, {"runId": run.run_id, "state": run.state}

    if method == "POST" and parts == ["v1", "plan"]:
        from little_crew.runtime.canvas_plan import build_plan
        from little_crew.runtime.role_params import (
            to_episode_body as _params_body,
            validate as _params_validate,
        )

        _clean_params: dict[str, Any] = {}
        if body.get("params") is not None:
            _clean_params, _param_errors = _params_validate(body.get("params"))
            if _param_errors:
                return 400, {"error": "参数不可用：" + "；".join(_param_errors)}

        try:
            plan = build_plan(
                episode_id=str(body.get("episodeId") or ""),
                script=str(body.get("script") or ""),
                profile=str(body.get("crewProfile") or "standard"),
                crew_add=body.get("crewAdd") or (),
                crew_remove=body.get("crewRemove") or (),
                commercial=bool(body.get("commercial")),
                options={k: bool(body.get(k)) for k in (
                    "cover", "visionReview", "voice", "lipsync",
                    "charSheets", "sceneConcepts")})
        except (TypeError, ValueError) as exc:
            return 400, {"error": str(exc)}
        plan["params"] = _clean_params
        plan["paramsApplied"] = _params_body(_clean_params)
        return 200, plan

    if method == "GET" and parts == ["v1", "params", "schema"]:
        from little_crew.runtime.role_params import schema as _params_schema

        return 200, {"kind": "role.params", **_params_schema()}

    # ---- A/B：双计划对比 + 双运行编排（2026-11-24）----
    if method == "POST" and parts == ["v1", "compare"]:
        from uuid import uuid4

        from little_crew.runtime.canvas_plan import build_plan as _build_plan
        from little_crew.runtime.compare import diff_plans as _diff_plans
        from little_crew.runtime.role_params import (
            to_episode_body as _cmp_body,
            validate as _cmp_validate,
        )

        _script = str(body.get("script") or "").strip()
        if not _script:
            return 400, {"error": "请求体缺少 `script`"}
        _ep = str(body.get("episodeId") or "API")
        if not _EPISODE_ID.match(_ep):
            return 400, {"error": f"episodeId 非法：{_ep!r}"}
        _pa, _pa_err = _cmp_validate(body.get("paramsA"))
        _pb, _pb_err = _cmp_validate(body.get("paramsB"))
        if _pa_err or _pb_err:
            return 400, {"error": "参数不可用：" + "；".join(list(_pa_err) + list(_pb_err))}

        def _mk_plan(_params: Any) -> Any:
            _plan = _build_plan(
                episode_id=_ep, script=_script,
                profile=str(body.get("crewProfile") or "standard"),
                crew_add=body.get("crewAdd") or (),
                crew_remove=body.get("crewRemove") or (),
                commercial=bool(body.get("commercial")),
                options={k: bool(_params.get(k)) for k in (
                    "cover", "visionReview", "voice", "lipsync",
                    "charSheets", "sceneConcepts")})
            _plan["params"] = _params
            _plan["paramsApplied"] = _cmp_body(_params)
            return _plan

        _plan_a, _plan_b = _mk_plan(_pa), _mk_plan(_pb)
        _diff = _diff_plans(_plan_a, _plan_b)
        _gid = uuid4().hex[:8]
        if bool(body.get("planOnly")):
            return 200, {"kind": "compare.plan", "groupId": _gid,
                         "plans": {"a": _plan_a, "b": _plan_b},
                         "params": {"a": _pa, "b": _pb},
                         "planDiff": _diff}

        try:
            _base = safe_out(str(body.get("out")
                                 or f"outputs/compare/{_gid}"))
        except (TypeError, ValueError) as exc:
            return 400, {"error": str(exc)}
        _dirs = {"a": _base / "A", "b": _base / "B"}
        for _d in _dirs.values():
            _d.mkdir(parents=True, exist_ok=True)
        _bodies: dict[str, dict[str, Any]] = {}
        for _side, _params, _out in (("a", _pa, _dirs["a"]),
                                     ("b", _pb, _dirs["b"])):
            _req = {k: v for k, v in body.items()
                    if k not in ("paramsA", "paramsB", "planOnly", "plan")}
            _req.update({"params": _params, "out": str(_out), "episodeId": _ep,
                         "allowReuse": True})
            _req, _req_errs = _apply_episode_params(_req, prevalidated=True)
            if _req_errs:
                return 400, {"error": "参数不可用：" + "；".join(_req_errs)}
            _bodies[_side] = _req
        _runs: dict[str, Any] = {}
        try:
            for _side in ("a", "b"):
                _runs[_side] = self.runs.create(
                    "episode", workdir=_dirs[_side], episode_id=_ep,
                    allow_reuse=True)
        except WorkdirBusy as exc:
            for _created in _runs.values():
                self.runs.abort_pending(_created.run_id, "对比组另一侧创建失败，已取消")
            return 409, {"error": str(exc)}
        except ValueError as exc:
            for _created in _runs.values():
                self.runs.abort_pending(_created.run_id, "对比组另一侧创建失败，已取消")
            return 400, {"error": str(exc)}
        handler = self.handlers.episode
        try:
            for _side in ("a", "b"):
                _req = _bodies[_side]
                self.runs.start(_runs[_side],
                                lambda r, _x=_req: handler(_x, r))
        except Exception as exc:                                # noqa: BLE001
            for _created in _runs.values():
                self.runs.abort_pending(_created.run_id, f"对比组启动失败：{exc}")
            return 500, {"error": f"{type(exc).__name__}: {exc}"}
        _group = {"groupId": _gid, "createdAt": time.time(),
                  "episodeId": _ep,
                  "params": {"a": _pa, "b": _pb},
                  "planDiff": _diff, "baseDir": str(_base),
                  "runs": {k: v.run_id for k, v in _runs.items()},
                  "chosen": ""}
        with self._compare_lock:
            self.compares[_gid] = _group
        return 202, {"kind": "compare.group", "groupId": _gid,
                     "runs": _group["runs"], "params": _group["params"],
                     "planDiff": _diff}

    if method == "GET" and parts == ["v1", "compare"]:
        with self._compare_lock:
            _items = [{"groupId": g.get("groupId"), "createdAt": g.get("createdAt"),
                       "episodeId": g.get("episodeId"),
                       "runs": g.get("runs"), "chosen": g.get("chosen")}
                      for g in self.compares.values()]
        return 200, {"groups": sorted(_items, key=lambda x: x.get("createdAt") or 0,
                                      reverse=True)}

    if (method == "GET" and len(parts) == 3 and parts[:2] == ["v1", "compare"]):
        with self._compare_lock:
            _group = self.compares.get(str(parts[2]))
            if _group is None:
                return 404, {"error": f"未知对比组 {parts[2]!r}"}
            _group = dict(_group)
        _sides: dict[str, Any] = {}
        for _side, _rid in (_group.get("runs") or {}).items():
            _run = self.runs.get(_rid)
            if _run is None:
                _sides[_side] = {"runId": _rid, "state": "unknown",
                                 "error": "运行记录不存在（服务重启过？）"}
                continue
            _res = dict(_run.result or {})
            _artifacts: list[Any] = []
            try:
                _listing = self.handlers.artifacts(
                    str(_res.get("deliveryDir") or ""))
                _artifacts = [f.get("name") for f in _listing.get("files") or ()]
            except Exception:                                 # noqa: BLE001
                _artifacts = []
            _sides[_side] = {
                "runId": _rid, "state": _run.state, "stage": _run.stage,
                "error": _run.error,
                "result": {k: _res.get(k) for k in (
                    "ok", "coverage", "totalSeconds", "wallSeconds",
                    "rendered", "plannedShots", "cacheHits") if k in _res},
                "artifacts": _artifacts,
            }
        return 200, {"kind": "compare.group", **_group, "sides": _sides}

    if (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "compare"]
            and parts[3] == "promote"):
        _side = str(body.get("side") or "").lower()
        if _side not in ("a", "b"):
            return 400, {"error": "side 必须是 a 或 b"}
        with self._compare_lock:
            _group = self.compares.get(str(parts[2]))
            if _group is None:
                return 404, {"error": f"未知对比组 {parts[2]!r}"}
            _group_id = _group["groupId"]
            _base_dir = _group["baseDir"]
            _run_id = (_group.get("runs") or {}).get(_side)
            candidate = self.runs.get(_run_id) if _run_id else None
            result = candidate.result if candidate and isinstance(candidate.result, dict) else {}
            if (candidate is None or candidate.state != RunState.SUCCEEDED or result.get("ok") is not True
                    or result.get("playable") is not True or result.get("sceneVeto")):
                return 409, {"error": "该版本尚未完成可播放的交付，或已被审片否决"}
            output = Path(_base_dir) / "chosen.json"
            pending = output.with_suffix(".tmp")
            try:
                pending.write_text(json.dumps({"kind": "compare.chosen", "groupId": _group_id,
                                               "chosen": _side, "runId": _run_id},
                                              ensure_ascii=False, indent=2), encoding="utf-8")
                pending.replace(output)
            except OSError:
                return 500, {"error": "对比结果保存失败，请检查交付目录后重试"}
            _group["chosen"] = _side
        return 200, {"ok": True, "chosen": _side,
                     "runId": _run_id}

    if (method == "POST" and len(parts) == 4 and parts[:2] == ["v1", "compare"]
            and parts[3] == "cancel"):
        _side = str(body.get("side") or "").lower()
        if _side not in ("a", "b"):
            return 400, {"error": "side 必须是 a 或 b"}
        with self._compare_lock:
            _group = self.compares.get(str(parts[2]))
            if _group is None:
                return 404, {"error": f"未知对比组 {parts[2]!r}"}
            _rid = (_group.get("runs") or {}).get(_side) or ""
        _run = self.runs.get(_rid)
        if _run is None:
            return 404, {"error": f"未知 runId {_rid!r}"}
        try:
            control = self.runs.control_episode(_rid, "cancel")
        except WorkdirBusy as exc:
            return 409, {"error": str(exc)}
        return 200, {**control, "runId": _rid}


    return None
