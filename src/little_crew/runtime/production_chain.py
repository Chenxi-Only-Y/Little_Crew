"""Durable, bounded director job. A batch can expand frames but cannot grant itself new capabilities."""
from __future__ import annotations

import json
import logging
from threading import Thread
from time import sleep, time
from uuid import uuid4

from little_crew.runtime import director_followup, production_usage
from little_crew.runtime.director_journal import encode
from little_crew.runtime.director_policy import redact
from little_crew.runtime.engine_canvas import PRODUCTS, STORYBOARD_CAPACITY, build_engine_plan, digest, expanded_edits
from little_crew.runtime.production_state import closing_state


KINDS = frozenset(("script.draft", "script.planning", "script.final", "character.sheet", "scene.library",
                   "shot.list", "character.anchor_set", "scene.image", "prop.image", "shot.image"))



def _limits(ctx, plan):
    req = ctx["request"]
    count = req.get("productionShotTarget")
    defaults = req.get("frameDefaults") or {}
    if (type(count) is not int or not 1 <= count <= STORYBOARD_CAPACITY or not defaults.get("imageService")
            or not defaults.get("visionModel") or "shot.image" not in (req.get("products") or [])
            or not set(req.get("products", [])) <= KINDS or not req.get("sharedBrief")):
        raise ValueError("连续制作需要明确的系列简报、镜数、出图模型和视觉抽检模型，仅支持制作到首帧。")
    if any(not isinstance(edit.get("model", ""), str) for edit in ctx["edits"].values()):
        raise ValueError("请检查文本模型标识。")
    refs = 0
    frames = 0
    for node in plan["nodes"]:
        kind = node["artifact"]
        edit = ctx["edits"].get(node["id"], {})
        if kind not in KINDS or node.get("freeCreation") or ":manual-" in node["id"]:
            raise ValueError("连续制作仅允许已编排的剧本、设定、参考图和首帧。")
        if kind in ("scene.image", "prop.image", "character.anchor_set", "shot.image"):
            refs += int(kind != "shot.image")
            frames += int(kind == "shot.image")
            if edit.get("imageService", defaults["imageService"]) != defaults["imageService"]:
                raise ValueError("出图模型已变更，请逐步确认。")
        if kind == "shot.image" and (edit.get("vision") is not True or edit.get("visionModel") != defaults["visionModel"]):
            raise ValueError("首帧抽检配置与确认范围不符。")
    if refs > 8 or frames > count:
        raise ValueError("参考节点或首帧数量超过确认范围，请逐步确认。")
    from little_crew.runtime.story_bible import basis
    story = basis(ctx)
    return dict(episode=plan["episodeId"], frames=count, maxReferences=8, **({"storyBasis": story} if story else {}), **defaults,
                textModels=sorted({e["model"] for e in ctx["edits"].values() if e.get("model")}))


def _row(db, session, key):
    row = db.execute("SELECT * FROM production_chains WHERE session=? AND id=?", (session, key)).fetchone()
    if not row:
        raise ValueError("未找到本会话的连续制作任务。")
    return row


def _status(row):
    data = json.loads(row["payload"])
    return dict(chainId=row["id"], phase=row["phase"], **data)


def _save(s, sid, key, data, phase="running"):
    with s.journal.connect(write=True) as db:
        old = _row(db, sid, key)["phase"]
        if old == "pausing" and phase == "running":
            phase = "pausing" if data.get("current") else "paused"
        db.execute("UPDATE production_chains SET payload=?,phase=? WHERE id=?", (encode(data), phase, key))
        s.journal.append(db, sid, dict(kind="chain-progress", chain=key, phase=phase,
                         current=data.get("current"), stage=data.get("stage"), completed=len(data["steps"]),
                         reason=data.get("reason"), receipt=data["steps"][-1] if data["steps"] else None))
        return phase == "running"


def _theme(req):
    return next((x.removeprefix("主题：").strip() for x in req["script"].splitlines() if x.startswith("主题：")), "")


def _snapshot(s, sid, boards, media):
    from little_crew.runtime.director_season import _FIELDS, _inspect
    from little_crew.runtime.director_scope import require_board
    if not isinstance(boards, list) or not 1 <= len(boards) <= 8:
        raise ValueError("请选择 1 至 8 集。")
    with s.journal.connect() as db:
        row = s._session(db, sid)
        project = row["project"]
        if json.loads(row["context"]).get("seriesKey") != project:
            raise ValueError("会话未绑定系列。")
    limits, versions, estimates = [], [], []
    series = s._series_dir({"seriesKey": project})
    seen = set()
    previous = None
    for board in boards:
        ctx = board.get("context") if isinstance(board, dict) else None
        if (not isinstance(ctx, dict) or set(board) != {"confirmedHash", "context"} or set(ctx) - _FIELDS or ctx.get("seriesKey") != project
                or not isinstance(ctx.get("request"), dict) or not isinstance(ctx.get("boardId"), str)
                or not ctx["boardId"] or ctx["boardId"] in seen):
            raise ValueError("请核对分集画布和所属系列。")
        require_board(json.loads(row["context"]), ctx)
        seen.add(ctx["boardId"])
        plan, version = s._canvas(project, ctx["request"].get("episodeId"), ctx)
        if plan["hash"] != board.get("confirmedHash") or any(x["episode"] == plan["episodeId"] for x in limits):
            raise ValueError("画布版本已变化或集号重复。")
        scope = _limits(ctx, plan)
        if previous and ctx["request"].get("episodeArc", {}).get("previous"):
            if (ctx["request"]["sharedBrief"] != previous["sharedBrief"] or
                    ctx["request"]["episodeArc"]["previous"] != _theme(previous)
                    or previous.get("episodeArc", {}).get("next") != _theme(ctx["request"])):
                raise ValueError("上下集主题或顺序不匹配，请选相邻分集，或单独制作。")
        previous = ctx["request"]
        observation = s.harness.observe(ctx, plan)
        detail, ready, failed = _inspect(plan, observation)
        if detail["stale"] and not (detail["active"] or detail["interrupted"] or failed):
            raise ValueError(plan["episodeId"] + " 请先核对输入已变化的节点：" + "、".join(detail["staleTitles"][:4]))
        if detail["active"] or detail["interrupted"] or failed:
            raise ValueError(plan["episodeId"] + " 有未核对任务，请先处理。")
        estimates.append(production_usage.estimate(series, media, ctx, plan, ready, scope))
        limits.append(scope)
        versions.append(digest([version, observation["nodes"], observation["runs"]]))
    return limits, versions, estimates


def _frame_receipts(frames, records):
    """Freeze only comparison inputs. A resumed job may have no new run for this episode."""
    from little_crew.runtime.frame_joint import freeze
    out = {}
    for frame in frames:
        key = frame["id"]
        rec = records[key]
        value = rec.get("value") or {}
        proof = ((value.get("visualReview") or {}).get("inputs") or {}).get("images") or []
        state = ((value.get("shot") or {}).get("direction") or {}).get("startState", "")
        out[key] = {"mediaRevision": rec.get("mediaRevision"), "retainedVersion": bool(rec.get("retainedVersion")),
                    "value": {"image": value.get("image"), "shotNumber": value.get("shotNumber"),
                              "shot": {"direction": {"startState": state}}, "reviewCheck": freeze(value),
                              "visualReview": {"inputs": {"images": proof[:1]}}}}
    return out


def _review_snapshot(s, data, media, boards=None):
    """Resolve current versions on exactly the original boards. Never accept client image paths."""
    from little_crew.runtime import frame_acceptance, production_review
    from little_crew.runtime.director_season import _FIELDS
    if boards is None:
        boards = [{"confirmedHash": b["confirmedHash"], "context": b["context"]} for b in data["boards"]]
    if not isinstance(boards, list) or len(boards) != len(data["boards"]):
        raise ValueError("请刷新分集画布后再对照。")
    receipts, metrics, reviews, verified, changed = {}, {}, [], [], []
    for board, original, limit in zip(boards, data["boards"], data["limits"]):
        ctx = board.get("context") if isinstance(board, dict) else None
        base = original["context"]
        ep = limit["episode"]
        if (not isinstance(ctx, dict) or set(board) != {"confirmedHash", "context"} or set(ctx) - _FIELDS
                or not isinstance(ctx.get("edits"), dict)
                or any(not isinstance(edit, dict) for edit in ctx.get("edits", {}).values())
                or any(ctx.get(k) != base.get(k) for k in ("seriesKey", "boardId", "request"))
                or board.get("confirmedHash") != original["confirmedHash"]):
            raise ValueError(ep + " 画布或计划已变化，请按新计划重新核对。")
        plan = build_engine_plan(ctx["request"])
        if plan["hash"] != original["confirmedHash"]:
            raise ValueError(ep + " 编排版本已过期，请刷新计划。")
        frames = [n for n in plan["nodes"] if n["artifact"] == "shot.image"]
        records = _current(s, ctx, plan)
        if len(frames) != limit["frames"] or any(records.get(n["id"], {}).get("status") != "ready" for n in frames):
            raise ValueError(ep + " 缺少当前版本的首帧，请先同步画布。")
        # Matching old inputs can otherwise resurrect a superseded frame after a
        # repair. Ignore failed attempts without a new image and honor explicit pins.
        latest = {}
        for run, same in s.harness._canvas_runs(ctx, plan):
            if run.state in ("running", "pending"):
                raise ValueError(ep + " 正在运行，结束后请重新核对。")
            if not same:
                continue
            for key, row in ((run.result or {}).get("nodes") or {}).items():
                if row.get("type") == "shot.image" and row.get("status") == "ready" and row.get("mediaRevision"):
                    latest.setdefault(key, row["mediaRevision"])
        for frame in frames:
            key = frame["id"]
            if (key in latest and not ctx["edits"].get(key, {}).get("mediaRevision")
                    and records[key].get("mediaRevision") != latest[key]):
                raise ValueError(ep + " 已有更新的首帧，请同步画布后重新确认。")
        frozen = receipts[ep] = _frame_receipts(frames, records)
        samples = production_review.collect(plan, frozen, media)
        if [x[0] for x in samples] != list(range(1, limit["frames"] + 1)):
            raise ValueError(ep + " 首帧编号不完整。")
        old = data.get("frameReceipts", {}).get(ep, {})
        for k, rec in frozen.items():
            if (records[k]["value"].get("visualReview") or {}).get("model") != limit["visionModel"]:
                raise ValueError(ep + " 主审模型已变化，请重新核对。")
            if digest(rec) != digest(old.get(k, {})):
                changed.append(f"{ep} 第{rec['value']['shotNumber']}镜")
        counts = metrics[ep] = {}
        if not director_followup.frame_progress(s.harness, ctx, limit["frames"], media, counts=counts):
            verified.append(ep)
        else:
            reviews.extend(director_followup.frame_reviews(plan, records))
        counts["scoring"] = frame_acceptance.metrics(frames, records)
    token = digest([receipts, metrics, reviews, verified])
    return dict(frameReceipts=receipts, metrics=metrics, reviews=reviews, verified=verified,
                comparisonKey=token, changedFrames=changed)


def _review_models(data):
    from little_crew.runtime.frame_acceptance import SECOND
    from little_crew.runtime.visual_comparison import _choices, _alternatives
    limits = data["limits"]
    if (len(limits) < 2 or sum(x["frames"] for x in limits) > 8
            or len({x["visionModel"] for x in limits}) != 1):
        raise ValueError("请选择使用同一视觉模型、合计不超过 8 镜的分集。")
    primary = limits[0]["visionModel"]
    reviewer = SECOND if primary == "deepseek-flash" else "deepseek-flash"
    if reviewer not in {x["id"] for x in _alternatives(_choices(), primary)}:
        raise ValueError(f"请先配置独立视觉复核模型 {reviewer}，不会改用主审模型。")
    return reviewer


def _review_action(s, sid, key, body, media):
    submit = body["op"] == "chain-compare"
    if not isinstance(key, str) or submit and (body.get("confirmed") is not True or body.get("automatic")):
        raise ValueError("请确认一次跨集图片对照。")
    with s._lock:
        with s.journal.connect() as db:
            row = _row(db, sid, key)
            data = json.loads(row["payload"])
        if row["phase"] == "comparing":
            return _status(row)
        if row["phase"] not in ("review", "completed", "usable"):
            raise ValueError("请先完成分集首帧。")
        boards = body.get("boards")
        model = _review_models(data)
        update = _review_snapshot(s, data, media, boards)
        token = update["comparisonKey"]
        old = data.get("comparison")
        if old and old.get("snapshot") == token and old.get("model") == model:
            return _status(row)
        if not submit:
            view = {**_status(row), **update, "comparisonModel": model}
            if old:
                view.update(phase="review", comparisonStale=True, reason="画面版本或复核依据已变化，原联审仅供查阅。")
            return view
        if body.get("model") != model or body.get("comparisonKey") != token:
            raise ValueError("复核模型或首帧版本已变化，请刷新并重新确认。")
        if boards is not None:
            # Keep original for canvas reconciliation and use the confirmed edits on reopen.
            for original, current in zip(data["boards"], boards):
                original["context"] = current["context"]
        data.update(update, comparisonModel=model)
        data.pop("comparison", None)
        data.pop("reason", None)
        with s.journal.connect(write=True) as db:
            if old:
                s.journal.append(db, sid, dict(kind="chain-comparison-archived", chain=key, comparison=old))
            db.execute("UPDATE production_chains SET phase='comparing',payload=? WHERE id=?", (encode(data), key))
            s.journal.append(db, sid, dict(kind="chain-comparison-confirm", chain=key, model=model,
                                          snapshot=token, changed=update["changedFrames"]))
        s.chain_workers.add(key)
    Thread(target=_compare, args=(s, sid, key, data, media, boards), daemon=True).start()
    return {"phase": "comparing", "chainId": key}


def _compare(s, sid, key, data, media, boards):
    from little_crew.runtime import production_review
    try:
        frames = []
        for board in data["boards"]:
            ep = board["context"]["request"]["episodeId"]
            records = data["frameReceipts"][ep]
            # Read the exact historical receipt, never rebuild an old plan with newer naming rules.
            source = {"episodeId": ep, "nodes": [{"id": k, "artifact": "shot.image"} for k in records]}
            samples = production_review.collect(source, records, media)
            if [x[0] for x in samples] != list(range(1, board["context"]["request"]["productionShotTarget"] + 1)):
                raise ValueError("缺少本次制作的完整镜头回执。")
            frames.extend(samples)
        result = production_review.compare(frames, data["comparisonModel"])
        if _review_snapshot(s, data, media, boards)["comparisonKey"] != data["comparisonKey"]:
            result.update(verdict="unverified", error="联审期间画面已更新，请核对最新版本。")
    except Exception as exc:
        logging.getLogger(__name__).exception("跨集对照未完成 %s", key)
        result = dict(agent="review_board", verdict="unverified", error=str(redact(str(exc)))[:160]
                      if isinstance(exc, ValueError) else "跨集对照未完成，请核对原始记录。")
    try:
        result.update(snapshot=data["comparisonKey"], model=data["comparisonModel"])
        data["comparison"] = result
        if result["verdict"] != "pass" and not data.get("reason"):
            data["reason"] = "跨集画面尚未通过对照，请核对审片组意见。"
        # A comparison is supplementary evidence, never a replacement for the per-frame gate.
        phase = "completed" if result["verdict"] == "pass" and len(data["verified"]) == len(data["boards"]) else "review"
        if (phase == "review" and result["verdict"] == "pass" and data.get("metrics")
                and all(data["metrics"].get(x["episode"], {}).get("usable") == x["frames"] for x in data["limits"])):
            phase = "usable"
        _save(s, sid, key, data, phase)
        s.journal.emit(sid, dict(kind="chain-comparison", chain=key, verdict=result["verdict"],
                                 model=result.get("model"), evidence=digest(result)))
    finally:
        with s._lock:
            s.chain_workers.discard(key)


def chain_action(s, sid, body, media):
    op, key = body["op"], body.get("chainId")
    if key is not None and not isinstance(key, str):
        raise ValueError("连续制作任务编号无效。")
    if op in ("chain-check", "chain-compare"):
        return _review_action(s, sid, key, body, media)
    if op == "chain-status" or op == "chain-pause":
        with s.journal.connect(write=op == "chain-pause") as db:
            if not key and op == "chain-status":
                row = db.execute("SELECT * FROM production_chains WHERE session=? AND phase!='preview' ORDER BY created DESC LIMIT 1", (sid,)).fetchone()
                return _status(row) if row else {"phase": "idle"}
            row = _row(db, sid, key)
            if op == "chain-pause" and row["phase"] == "running":
                db.execute("UPDATE production_chains SET phase='pausing' WHERE id=?", (key,))
                s.journal.append(db, sid, dict(kind="chain-pause", chain=key))
                row = _row(db, sid, key)
            return _status(row)
    if op not in ("chain-preview", "chain-start"):
        raise ValueError("未知连续制作操作。")
    boards = body.get("boards")
    if op == "chain-start":
        if not isinstance(key, str) or body.get("confirmed") is not True or body.get("automatic"):
            raise ValueError("请在整季面板确认付费范围。")
        with s.journal.connect() as db:
            row = _row(db, sid, key)
            if row["phase"] != "preview":
                return _status(row)
    limits, versions, estimates = _snapshot(s, sid, boards, media)
    second = body.get("secondReviewer")
    if second is not None:
        from little_crew.runtime.frame_acceptance import SECOND
        if second != SECOND or any(x["visionModel"] != "deepseek-flash" for x in limits):
            raise ValueError("争议复核需要 DeepSeek Flash 主审和 MiMo 独立复核。")
    if op == "chain-preview":
        key = uuid4().hex
        data = dict(limits=limits, versions=versions, estimates=estimates, boards=boards, original=boards,
                    steps=[], reviews=[], verified=[], metrics={}, secondReviewer=second)
        with s.journal.connect(write=True) as db:
            db.execute("DELETE FROM production_chains WHERE phase='preview' AND created<?", (time()-900,))
            db.execute("INSERT INTO production_chains VALUES (?,?,?,?,?)", (key, sid, "preview", time(), encode(data)))
            s.journal.append(db, sid, dict(kind="chain-preview", chain=key, limits=limits, estimates=estimates, secondReviewer=second))
        return {"chainId": key, "phase": "preview", "limits": limits, "estimates": estimates, "secondReviewer": second}
    with s._lock, s.journal.connect(write=True) as db:
        row = _row(db, sid, key)
        if row["phase"] != "preview":
            return _status(row)
        data = json.loads(row["payload"])
        if data.get("secondReviewer") != second:
            raise ValueError("复核范围已变化，请重新预览。")
        if row["created"] < time()-900 or boards != data["boards"] or versions != data["versions"] or limits != data["limits"]:
            raise ValueError("计划、模型、运行记录变化或预览过期，请重新确认。")
        if estimates != data.get("estimates"):
            raise ValueError("预计生图用量或可复用素材已变化，请重新预览。")
        def identities(rows):
            return {(b["context"]["seriesKey"], b["context"]["request"]["episodeId"]) for b in rows}
        ids = identities(boards)
        for other in db.execute("SELECT payload FROM production_chains WHERE phase IN ('running','pausing')"):
            if ids.intersection(identities(json.loads(other["payload"])["boards"])):
                raise ValueError("所选画布已在连续制作。")
        db.execute("UPDATE production_chains SET phase='running',created=? WHERE id=?", (time(), key))
        s.journal.append(db, sid, dict(kind="chain-confirm", chain=key, limits=limits, secondReviewer=second))
        s.chain_workers.add(key)
    Thread(target=_work, args=(s, sid, key, data, media), daemon=True).start()
    return {"chainId": key, "phase": "running"}


def _current(s, ctx, plan):
    records = {}
    for node, rec, run, current in s.harness._node_records(ctx, plan):
        if current:
            records.setdefault(node, rec)
    return records


def _blind_reviews(s, sid, key, data, ctx, frames, records, media):
    from little_crew.runtime import frame_acceptance, visual_comparison
    from little_crew.runtime.engine_canvas import workflow_board_identity
    ep = ctx["request"]["episodeId"]
    board = workflow_board_identity(ctx, ep)
    for frame in frames:
        rec = records[frame["id"]]
        first = (rec.get("value") or {}).get("visualReview") or {}
        contract = first.get("contract")
        if (not contract or not rec.get("mediaRevision") or first.get("model") != "deepseek-flash"
                or first.get("secondOpinion") or not frame_acceptance.assess(first, contract)["needsSecond"]):
            continue
        data["stage"] = ep + " · " + frame["title"] + " · 独立复核"
        if not _save(s, sid, key, data):
            return False
        try:
            opinion = visual_comparison.recheck(media.parent / "_engine_cache", media, board,
                dict(frame, output="shot.image"), dict(revision=rec["mediaRevision"], reviewer=data["secondReviewer"],
                                                      confirmModelUse=True, confirmSecondOpinion=True))
        except (ValueError, OSError) as exc:
            opinion = dict(model=data["secondReviewer"], state="unverified", error=str(redact(str(exc)))[:180])
        s.journal.emit(sid, dict(kind="frame-opinion", chain=key, episode=ep, node=frame["id"],
                                 revision=rec["mediaRevision"], model=opinion["model"], state=opinion["state"]))
        view = dict(first, secondOpinion=opinion)
        records[frame["id"]] = dict(rec, value=dict(rec["value"], visualReview=view))
    return _save(s, sid, key, data)


def _work(s, sid, key, data, media):
    from little_crew.runtime.director_season import _prepare, _record_frames
    try:
        carry = None
        for board, limit, version in zip(data["boards"], data["limits"], data["versions"]):
            ctx = board["context"]
            req = ctx["request"]
            ep = req["episodeId"]
            data["stage"] = ep
            _, current_versions, usage = _snapshot(s, sid, [board], media)
            if current_versions != [version]:
                raise ValueError(ep + " 的运行记录已变化，请重新确认。")
            quoted = next(x for x in data["estimates"] if x["episode"] == ep)
            if usage[0]["high"] > quoted["high"]:
                raise ValueError(ep + " 的预计生图次数增加，请重新预览。")
            plan = build_engine_plan(req)
            if carry and req.get("episodeArc", {}).get("previous"):
                if req.get("productionCarry") != carry:
                    if _current(s, ctx, plan):
                        raise ValueError(ep + " 已有产物，收场版本变化，请手动核对。")
                    req["productionCarry"] = carry
                    plan = build_engine_plan(req)
                    board["confirmedHash"] = plan["hash"]
            visited = set()
            for _ in range(24):
                if not _save(s, sid, key, data):
                    return
                if _limits(ctx, plan) != limit:
                    raise ValueError("分镜展开后制作范围发生变化，请重新确认。")
                obs = s.harness.observe(ctx, plan)
                frames = [n for n in plan["nodes"] if n["artifact"] == "shot.image"]
                records = _current(s, ctx, plan)
                ready = [k for k, record in records.items() if record.get("status") == "ready"]
                data["remaining"] = production_usage.estimate(s._series_dir(ctx), media, ctx, plan, ready, limit)
                if len(frames) == limit["frames"] and all(records.get(n["id"], {}).get("status") == "ready" for n in frames):
                    if data.get("secondReviewer") and not _blind_reviews(s, sid, key, data, ctx, frames, records, media):
                        return
                    data.pop("remaining", None)
                    data.setdefault("frameReceipts", {})[ep] = _frame_receipts(frames, records)
                    counts = data.setdefault("metrics", {}).setdefault(ep, {})
                    issue = director_followup.frame_progress(s.harness, ctx, limit["frames"], media, counts=counts)
                    from little_crew.runtime.frame_acceptance import metrics
                    counts["scoring"] = metrics(frames, records)
                    carry = closing_state(plan, records)
                    _record_frames(s, sid, req, not issue, usable=counts.get("usable") == limit["frames"])
                    if issue:
                        data["reviews"].extend(director_followup.frame_reviews(plan, records))
                        data["reason"] = ep + " " + issue
                    else:
                        data["verified"].append(ep)
                    board["closing"] = carry
                    break
                pr, sign, proposal_id, proposal = _prepare(s.harness, ctx, plan, "frames", obs, media)
                owners = {n["id"]: PRODUCTS[n["artifact"]]["provider"] for n in plan["nodes"]}
                if (not pr["affected"] or any(n["id"] not in owners or owners[n["id"]] != n["agent"]
                                              for n in pr["affected"]) or not set(proposal.steps) <= owners.keys()):
                    raise ValueError("执行职责与核准节点不一致。")
                target = proposal.workflow["target"]
                if target in visited:
                    raise ValueError("没有新的可执行步骤，请核对缓存和输入版本。")
                visited.add(target)
                data["stage"] = ep + " · " + pr["target"]
                if not _save(s, sid, key, data):
                    return
                s.journal.emit(sid, dict(kind="chain-submit", chain=key, proposalId=proposal_id,
                                         signature=sign, target=target, agents=pr["affected"], cost=pr["cost"]))
                status, response = s.harness.apply({"context": ctx, "id": proposal_id, "confirmed": True},
                                                    prepared=proposal, manual_confirmation=True)
                if status != 202 or not response.get("runId"):
                    raise ValueError(response.get("error") or "未取得提交回执，请先核对原任务。")
                rid = data["current"] = response["runId"]
                _save(s, sid, key, data)
                run = s._runs.get(rid)
                while run and run.state in ("running", "pending", "queued"):
                    sleep(.35)
                    run = s._runs.get(rid)
                task = s.harness.task(rid)
                if not task or not run:
                    raise ValueError("运行回执丢失，请核对原任务。")
                result = run.result or {}
                outcome = director_followup.receipt(task, run, media)
                data["steps"].append(dict(runId=rid, episode=ep, planHash=plan["hash"], target=target,
                                          state=task["state"], seconds=task["seconds"], steps=task["steps"], **outcome))
                data.pop("current")
                transition = outcome["transition"]
                if result.get("planHash") != plan["hash"] or transition == "blocked":
                    raise ValueError(task.get("error") or "运行未通过，请核对原任务。")
                if transition == "missing":
                    raise ValueError("产物文件缺失，已暂停，请核对原任务。")
                if transition == "review" and any(x.get("visualCheck") and x["artifact"] != "shot.image"
                                                  for x in task["steps"]):
                    raise ValueError("参考图待复核，请先核对人物和场景。")
                if transition == "expand":
                    update = result["replan"]
                    new = build_engine_plan(update["request"])
                    if (new["hash"] != update["plan"]["hash"] or new["episodeId"] != ep
                            or any(req.get(k) != update["request"].get(k) for k in (
                                "script", "sharedBrief", "episodeArc", "productionCarry", "products", "frameDefaults",
                                "productionShotTarget", "productionSeconds", "style"))):
                        raise ValueError("展开后的计划超出核准范围。")
                    ids = {n["id"] for n in new["nodes"]}
                    edits = expanded_edits(update["request"], new, plan, ctx["edits"])
                    ctx["edits"] = {**edits, **{k: v for k, v in ctx["edits"].items() if k in ids}}
                    req = ctx["request"] = update["request"]
                    plan = new
                    board["confirmedHash"] = plan["hash"]
            else:
                raise ValueError("连续推进已达步骤上限。")
        if (len(data["verified"]) != len(data["boards"]) and
                all(data["metrics"][x["episode"]].get("usable") == x["frames"] for x in data["limits"])):
            data["reason"] = "首帧可继续制作，已保留验收意见，尚未全部严格通过。"
            _save(s, sid, key, data, "usable")
        elif len(data["verified"]) != len(data["boards"]):
            data["reason"] = "、".join(l["episode"] for l in data["limits"] if l["episode"] not in data["verified"]) + " 待复核，原图已保留。"
            _save(s, sid, key, data, "review")
        else:
            _save(s, sid, key, data, "completed")
    except Exception as exc:
        logging.getLogger(__name__).exception("连续制作暂停 %s", key)
        data["reason"] = str(redact(str(exc)))[:300] if isinstance(exc, ValueError) else "处理异常，已保留各步回执，请核对原任务。"
        _save(s, sid, key, data, "blocked")
    finally:
        with s._lock:
            s.chain_workers.discard(key)
