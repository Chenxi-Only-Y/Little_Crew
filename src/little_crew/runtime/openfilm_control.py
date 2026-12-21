"""Version-bound OpenFilm desktop edits and cancellable local draft exports."""
from __future__ import annotations

import json
import re
import threading
from uuid import uuid4

from little_crew.runtime.edit_timeline import MAX_CLIPS, MAX_SECONDS, MIN_SPAN

ACTIONS = ("timeline", "edit", "preview", "render", "status", "cancel", "editor_plan", "editor_review", "editor_copy",
           "editor_inventory", "editor_select", "editor_verdict", "editor_native", "native_status", "native_cancel")
_ACTIVE = ("waiting", "running")
_LOCKS = [threading.Lock() for _ in range(32)]


def _number(value, limit=MAX_SECONDS):
    return type(value) in (float, int) and 0 <= value <= limit


def _snapshot(doc):
    rev, value = doc.get("rev"), doc.get("value")
    if not isinstance(rev, str) or not rev or not isinstance(value, dict):
        raise ValueError("无法读取 OpenFilm 时间线版本。")
    clips = []
    for n, track in enumerate(value.get("tracks", [])):
        for clip in track.get("clips", []):
            span = clip.get("time")
            if not (isinstance(clip.get("id"), str) and isinstance(span, list) and len(span) == 2
                    and all(_number(t) for t in span) and _number(clip.get("at", 0))
                    and _number(clip.get("volume", 1), 1)):
                continue  # Preserve unsupported effects and titles in Studio.
            name = (clip.get("attrs") or {}).get("title") or clip["id"]
            clips.append(dict(id=clip["id"], label=str(name)[:200], track=n + 1,
                              start=span[0], end=span[1], at=clip.get("at", 0), volume=clip.get("volume", 1)))
    return {"rev": rev, "clips": clips}


def _ops(snapshot, changes):
    if not isinstance(changes, list) or not 1 <= len(changes) <= MAX_CLIPS * 2:
        raise ValueError("请指定要修改的时间线片段。")
    available = {c["id"]: c for c in snapshot["clips"]}
    ops = []
    for change in changes:
        if (not isinstance(change, dict) or not isinstance(change.get("id"), str)
                or set(change) - {"id", "start", "end", "at", "volume"}):
            raise ValueError("只能修改片段入点、出点、位置和音量。")
        cid = change["id"]
        clip = available.pop(cid, None)
        if clip is None:
            raise ValueError("时间线片段不存在或重复，请刷新。")
        updated = {**clip, **change}
        if (not all(_number(updated[k]) for k in ("start", "end", "at"))
                or updated["end"] - updated["start"] < MIN_SPAN - 1e-6
                or updated["at"] + updated["end"] - updated["start"] > MAX_SECONDS + 1e-6
                or not _number(updated["volume"], 1)):
            raise ValueError("请检查时间范围（最短一帧）和音量（0–100%）。")
        for field in ("at", "volume"):
            if clip[field] != updated[field]:
                ops.append(dict(op="set", clip=cid, field=field, value=updated[field]))
        if (clip["start"], clip["end"]) != (updated["start"], updated["end"]):
            ops.append(dict(op="set", clip=cid, field="time", value=[updated["start"], updated["end"]]))
    return ops


def _save(path, data):
    temp = path.with_suffix("." + uuid4().hex)
    with temp.open("x", encoding="utf8") as stream:
        json.dump(data, stream, ensure_ascii=False)
    temp.replace(path)


def _handle(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,96}", value):
        raise ValueError("无效的 OpenFilm 任务或工程编号。")
    return value


def _update(job, row):
    state = row.get("status")
    if state not in (*_ACTIVE, "cancelled", "failed", "done"):
        raise ValueError("OpenFilm 任务状态未知，请刷新。")
    job["status"] = state
    job["progress"] = row.get("progress") if _number(row.get("progress"), 1) else 0


def control(body, folder, send, publish, copy_project=None, *, media=None, cache=None):
    """Scope and folder are checked by openfilm.request. No generic Studio proxy."""
    studio = _handle(body.get("studio"))
    if body["action"].startswith("editor_") and body["action"] in ACTIONS:
        from little_crew.runtime import film_editor

        def current():
            doc = send("/api/projects/" + studio)
            if (doc.get("project") or {}).get("path") != str(folder):
                raise ValueError("OpenFilm 工程与当前单集不匹配。")
            if not doc.get("rev") or body.get("rev") != doc["rev"]:
                raise ValueError("OpenFilm 时间线已变化，请刷新并重新分析。")
            return doc

        doc = current()
        snapshot = _snapshot(doc)
        if body["action"] == "editor_copy":
            from little_crew.runtime.film_editor_conform import consume, verify_copy

            timeline, stamp, mix, imports = consume(folder, doc, body.get("ticket"), with_mix=True)
            if copy_project is None:
                return timeline
            return copy_project(timeline, mix, imports, lambda: verify_copy(current(), folder, stamp))
        if body["action"] in ("editor_inventory", "editor_select"):
            from little_crew.runtime.film_editor_selection import select
            result = select(doc, snapshot, folder, body, media, cache)
        elif body["action"] == "editor_native":
            from little_crew.runtime.openfilm_pi import plan
            result = plan(doc, snapshot, folder, body, media, cache)
        elif body["action"] == "editor_plan":
            result = film_editor.plan(doc, snapshot, folder, body)
            if result["changes"]:
                _ops(snapshot, result["changes"])
        else:
            record = folder.with_suffix(".job.json")
            if record.resolve() != record or not record.is_file():
                raise ValueError("无法读取预览任务。")
            job = json.loads(record.read_text("utf8"))
            if (job.get("studio") != studio or job.get("rev") != snapshot["rev"]
                    or job.get("mode") != "preview" or job.get("status") != "done"
                    or body.get("job") != job.get("id") or not _number(job.get("seconds"))
                    or not re.fullmatch("[a-f0-9]{32}", job.get("token", ""))):
                raise ValueError("请先生成当前时间线的预览。")
            output = folder.parent / ("export-" + job["token"])
            files = list(output.glob("*.mp4")) if output.resolve() == output else []
            if len(files) != 1 or files[0].resolve() != files[0] or files[0].stat().st_nlink != 1:
                raise ValueError("无法核对本次预览文件。")
            if body["action"] == "editor_verdict":
                from little_crew.runtime.film_editor_board import verdict
                from little_crew.runtime.film_editor_selection import digest
                if digest(files[0]) != job.get("previewDigest"):
                    raise ValueError("预览文件已变化或缺少校验，请重新预览。")
                result = verdict(files[0], doc, snapshot, folder, body, job["seconds"])
                if digest(files[0]) != job["previewDigest"] or json.loads(record.read_text("utf8")) != job:
                    raise ValueError("审片期间预览已变化，请重新核对。")
            else:
                result = film_editor.review(files[0], doc, snapshot, job["seconds"], folder=folder,
                                            copy_mode=body.get("copyMode") is True, mix=body.get("mix", "off"))
        current()
        return result
    with _LOCKS[hash(folder) % len(_LOCKS)]:
        doc = send("/api/projects/" + studio)
        if (doc.get("project") or {}).get("path") != str(folder):
            raise ValueError("OpenFilm 工程与当前单集不匹配。")
        snapshot = _snapshot(doc)
        action = body["action"]
        base = "/api/plugins/film/projects/" + studio
        exports = base + "/exports"
        record = folder.with_suffix(".job.json")
        if record.resolve() != record:
            raise ValueError("任务记录路径无效。")
        job = json.loads(record.read_text("utf8")) if record.is_file() else None
        if job and job.get("studio") != studio:
            job = None
        if action == "timeline":
            return {**snapshot, "job": job}
        if action in ("edit", "preview", "render"):
            if body.get("rev") != snapshot["rev"]:
                raise ValueError("OpenFilm 时间线已变化，请刷新后再试。")
            if job and job["status"] in _ACTIVE:
                raise ValueError("当前工程正在渲染，请等待或取消任务。")
            if action == "edit":
                ops = _ops(snapshot, body.get("changes"))
                if ops:
                    snapshot = _snapshot(send(base + "/edit", payload={"base": snapshot["rev"], "ops": ops}))
                return {**snapshot, "job": job}
            if not snapshot["clips"] or doc.get("problems"):
                raise ValueError("时间线为空或存在未解决的问题，请检查 OpenFilm 工程。")
            # Never overwrite a manual export. Studio snapshots the requested revision.
            token = uuid4().hex
            output = folder.parent / ("export-" + token)
            output.mkdir()
            ask = {"kind": "video", "codec": "h264"}
            if action == "preview":
                ask["shortEdge"] = 360
            rows = send(exports, payload={"jobs": [ask], "filmRev": snapshot["rev"],
                                          "folder": str(output)}).get("exports") or []
            if len(rows) != 1 or rows[0].get("project") != studio:
                raise ValueError("OpenFilm 未返回可核对的导出任务。")
            job = dict(studio=studio, id=_handle(rows[0].get("id")), mode=action, rev=snapshot["rev"],
                       token=token, status="waiting", progress=0)
            _save(record, job)
            return job
        if not job or body.get("job") != job.get("id"):
            raise ValueError("任务已变化，请重新读取时间线。")
        if job["status"] in _ACTIVE:
            job_id = _handle(job["id"])
            if action == "cancel":
                send(exports + "/" + job_id, method="DELETE")
            rows = send(exports + "?view=history").get("exports") or []
            row = next((x for x in rows if x.get("id") == job_id and x.get("project") == studio), None)
            if row is None:
                job.update(status="missing", progress=0)
            else:
                _update(job, row)
            if job["status"] == "done":
                if not re.fullmatch("[a-f0-9]{32}", job["token"]):
                    raise ValueError("导出目录无效。")
                output = folder.parent / ("export-" + job["token"])
                files = list(output.glob("*.mp4")) if output.resolve() == output else []
                if len(files) != 1 or files[0].resolve() != files[0] or files[0].stat().st_nlink != 1:
                    job["status"] = "unverified"
                    _save(record, job)
                    raise ValueError("无法核对本次导出的独立视频。")
                try:
                    job.update(publish(files[0]))
                    if job["mode"] == "preview":
                        from little_crew.runtime.film_editor_selection import digest
                        job["previewDigest"] = digest(files[0])
                except (ValueError, OSError):
                    job["status"] = "unverified"
                    _save(record, job)
                    raise
            _save(record, job)
        return {**job, "stale": job["rev"] != snapshot["rev"]}
