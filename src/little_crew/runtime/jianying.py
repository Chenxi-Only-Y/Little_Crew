"""Local cut decisions and confirmation-bound handoff to Jianying's editor agent."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Lock
from uuid import uuid4

from little_crew.runtime import editor_analysis, jianying_plugin, process_runner
from little_crew.runtime.edit_timeline import MAX_SECONDS, validate_timeline
from little_crew.runtime.node_workflow_media import ffmpeg_run, media_path, probe_media, publish_media
from little_crew.runtime.video import find_ffmpeg

_LOCK = Lock()
_ID = re.compile(r"[\w.:+-]{1,256}")


def _digest(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def _store(path, state):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False), encoding="utf8")
    os.replace(temporary, path)


def _attachments(media, timeline):
    paths = []
    for row in timeline["clips"] + timeline["audio"]:
        file = media_path(media.resolve(), row["source"])
        if file.parent != media.resolve() or file.name != row["source"].split("/")[-1] or file.stat().st_nlink != 1:
            raise ValueError("素材已移动或不在当前工作台，请重新导入。")
        if file not in paths:
            paths.append(file)
    if not timeline["clips"]:
        raise ValueError("请先添加视频素材。")
    return paths


def _fingerprint(paths):
    import hashlib
    stamps = []
    for file in paths:
        with file.open("rb") as stream:
            stamps.append(hashlib.file_digest(stream, "sha256").hexdigest())
    return stamps


def _batches(parts, brief, ratio, limit):
    """Use absolute edit times. Attach each source only on its first occurrence."""
    if type(limit) is not int or not 1 <= limit <= 10:
        raise ValueError("每批素材数须为 1–10。")
    batches, seen = [], set()
    for index, (n, scene, line) in enumerate(parts):
        # Prefer a scene boundary over splitting a scene across two calls.
        group = batches[-1] if batches else None
        new = n is not None and n not in seen
        move = False
        if group and new and scene and scene != parts[index-1][1]:
            scene_refs = set()
            for source, key, _ in parts[index:]:
                if key != scene:
                    break
                if source is not None and source not in seen:
                    scene_refs.add(source)
            move = bool(group["refs"]) and limit < len(group["refs"]) + len(scene_refs)
        if not group or move or (new and len(group["refs"]) >= limit) or group["size"] + len(line) + 1 > 2800:
            group = dict(refs=[], lines=[], size=len(brief) + 60, requestId=uuid4().hex)
            batches.append(group)
        if new:
            group["refs"].append(n)
            seen.add(n)
        group["lines"].append(line)
        group["size"] += len(line) + 1
    for i, group in enumerate(batches, 1):
        header = [brief.strip() or "按以下时间线完成多轨剪辑。", f"画幅 {ratio}，时间单位为秒，使用工程全局时间。"]
        if len(batches) > 1:
            header.append(f"第 {i}/{len(batches)} 批，只处理本批新增内容，保留前面已完成的轨道和剪点，勿重复导入已有素材。")
        if group["refs"]:
            header.append("本批附件按顺序对应素材编号 " + "、".join(map(str, group["refs"])) + "。")
        group["request"] = "\n".join(header + group.pop("lines"))
        group.pop("size")
        if len(group["request"]) > 2999:
            raise ValueError("剪映单批要求超过 2999 字。")
    return batches


def _plan(media, timeline, paths, brief, pace, limit=10):
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise ValueError("本机剪点分析需要 FFmpeg。")
    if pace not in ("normal", "brisk", "preserve") or not isinstance(brief, str) or len(brief) > 500:
        raise ValueError("请检查剪辑节奏与要求。")
    parts = []
    notes = []
    duration = 0.
    locked = bool(timeline["captions"] or timeline["audio"])
    with TemporaryDirectory() as folder:
        for row in timeline["clips"]:
            file = media_path(media.resolve(), row["source"])
            length, video, audio = probe_media(ffmpeg, file, formats="mov,mp4,m4a,3gp,3g2,mj2")
            a, b = row["start"], row["end"]
            if not video or b > length + .08:
                raise ValueError("视频时长与时间线不符，请检查出入点。")
            frames = editor_analysis._samples(ffmpeg, file, a, b-a, Path(folder))
            head, tail, reason = editor_analysis._local(frames, b-a, pace)
            if locked or row.get("cutOnAction") or (audio and row["volume"]):
                if head or tail:
                    reason += "，保护声画或动作同步，保留原剪点"
                head = tail = 0
            n = paths.index(file) + 1
            notes.append(f"素材 {n} · {reason}")
            a, b = round(a + head, 3), round(b - tail, 3)
            sound = ("原声保持默认，不额外调节音量" if row["volume"] == 1 else
                     "关闭原声" if not row["volume"] else f"原声调至原音量的 {row['volume']:.0%}")
            parts.append((n, row.get("sceneId"), f"视频 {n} 取 {a:g}–{b:g}，放在 {duration:g}，{sound}"
                          + ("，淡入淡出" if row["fade"] else "，直接切换")))
            duration = round(duration + b - a, 3)
    for row in timeline["audio"]:
        file = media_path(media.resolve(), row["source"])
        length, _, audio = probe_media(ffmpeg, file, formats="wav")
        if not audio or row["end"] > length + .08:
            raise ValueError("音轨时长与时间线不符。")
        track = "对白" if row["track"] == "voice" else "配乐"
        n = paths.index(file)+1
        parts.append((n, None, f"{track} {n} 取 {row['start']:g}–{row['end']:g}，放在 {row['at']:g}，音量 {row['volume']:.0%}"))
    for row in timeline["captions"]:
        parts.append((None, None, f"字幕 {row['start']:g}–{row['end']:g} {json.dumps(row['text'], ensure_ascii=False)}"))
    framing = timeline["ratio"]
    if "resolution" in timeline or "fps" in timeline:
        from little_crew.runtime.edit_timeline import export_size
        w, h = export_size(timeline)
        framing += f"（目标 {w}×{h}，{timeline.get('fps', 24)} fps）"
    batches = _batches(parts, brief, framing, limit)
    numbered = [next(r["label"] for r in timeline["clips"] + timeline["audio"]
                     if r["source"].endswith("/" + file.name)) for file in paths]
    return dict(request=batches[0]["request"], batch=1, batches=batches, history=[],
                notes=notes, seconds=duration, count=len(paths), labels=numbered)


def _id(data, key):
    value = data.get(key)
    return str(value) if type(value) in (str, int) and _ID.fullmatch(str(value)) else None


def _apply(state, data):
    """Parse a bounded receipt. Never execute suggested tools or follow an untrusted URL."""
    if data.get("accepted") is False and data.get("status") == "not_submitted" and not state.get("taskId"):
        login = data.get("code") == "login_required"
        state.update(status="not_submitted", message=("请先登录剪映。" if login else "请先核对剪映的授权或版本。")
                     + "本批未受理，没有创建剪辑任务。已完成批次保留。")
        return
    for key in ("projectId", "taskId", "timelineId"):
        value = _id(data, key)
        if key == "taskId" and value and any(r.get(key) == value for r in state.get("history", [])):
            raise ValueError("剪映返回了已结束的任务号，未推进当前批次。")
        if value and state.get(key) not in (None, value):
            raise ValueError("剪映回执与本次任务不一致，请核对原工程。")
        if value:
            state[key] = value
    status = str(data.get("status") or data.get("state") or "").lower()
    if data.get("cardPresentation") or data.get("cardPresentations") or data.get("host_question") or status in (
            "waiting_user", "awaiting_confirmation", "host_question", "requires_action"):
        # Only surface a known interaction type. Never relay arbitrary card text,
        # actions or payment URLs from an external host to the workbench.
        interaction = data.get("interaction")
        if isinstance(interaction, dict) and interaction.get("type") == "commerce":
            message = "剪映正在等待你确认账户权益。请在剪映中查看积分或会员提示，处理后查询原任务，不要重复提交。"
        else:
            message = "请在剪映处理登录、授权或待确认事项，然后查询原任务。"
        state.update(status="attention", message=message)
    elif data.get("failure") or data.get("isError") or status in ("failed", "cancelled", "canceled", "error"):
        state.update(status="failed", message="剪映任务中止或失败，请检查客户端。未重新提交。")
    elif status in ("completed", "success", "succeeded", "done") and state.get("projectId") and data.get("terminal") is not False:
        answer = data.get("lastMessage") or data.get("answer")
        state["outcome"] = str(data.get("outcome") or "unverified")[:50]
        state.update(status="completed", message="剪映已返回完成状态，请核对工程后再导出。")
        if state["outcome"] == "unverified":
            state["message"] = "剪映已结束处理，结果待核对。请检查剪映回复和时间线。"
        if isinstance(answer, str):
            state["answer"] = answer[:800]
    elif state.get("taskId"):
        state.update(status="running", message="剪映正在处理，可查询原任务。")
    else:
        state.update(status="unknown", message="暂未取得任务编号，请检查剪映工程。不要重复提交。")
    state.pop("heartbeat", None)
    state.pop("pollAfter", None)
    hb = data.get("heartbeat")
    if isinstance(hb, dict) and state["status"] == "running":
        args = hb.get("arguments")
        if isinstance(args, dict) and args.get("taskId") == state.get("taskId") and args.get("kind") == "editor":
            follow = {k: args[k] for k in ("taskId", "kind")}
            if type(args.get("cursor")) is int and args["cursor"] >= 0:
                follow.update(cursor=args["cursor"])
            if type(args.get("waitSeconds")) is int and 0 <= args["waitSeconds"] <= 20:
                follow.update(waitSeconds=args["waitSeconds"])
            if isinstance(args.get("syncToken"), str) and re.fullmatch(r"[A-Za-z0-9:_-]{1,64}", args["syncToken"]):
                follow.update(syncToken=args["syncToken"])
            state["heartbeat"] = follow
            delay = hb.get("pollAfterMs", hb.get("intervalMs", hb.get("delayMs")))
            if type(delay) is int and 0 <= delay <= 300000:
                state["pollAfter"] = max(3000, delay)


def _public(state):
    result = {key: state[key] for key in ("ticket", "status", "message", "request", "seconds", "notes", "count", "labels",
                                       "taskId", "projectId", "answer", "video", "duration", "pollAfter", "outcome") if key in state}
    if state.get("batches"):
        result.update(batch=state["batch"], total=len(state["batches"]),
                      refs=state["batches"][state["batch"] - 1]["refs"],
                      completed=len(state["history"]))
    return result


def _advance(state):
    if state["status"] != "completed" or not state.get("batches") or len(state["history"]) == state["batch"]:
        return
    state["history"].append({k: state.get(k) for k in ("batch", "requestId", "taskId", "projectId", "timelineId", "answer", "outcome")})
    if len(state["batches"]) > state["batch"]:
        group = state["batches"][state["batch"]]
        state.pop("taskId", None)
        state.update(status="prepared", batch=state["batch"]+1, request=group["request"],
                     requestId=group["requestId"], message="请核对上一批的处理结果，确认后追加到同一工程。")


def _import(folder, state, media):
    export = folder / "export"
    files = list(export.glob("*.mp4"))
    if len(files) != 1:
        state.update(status="exporting", message="等待剪映导出 MP4，请稍后取回。")
        return
    file = files[0]
    if file.resolve().parent != export or file.is_symlink() or file.stat().st_nlink != 1:
        raise ValueError("剪映返回的文件不在本次导出目录。")
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise ValueError("请先配置 FFmpeg，再取回原导出。")
    duration, video, audio = probe_media(ffmpeg, file, formats="mov,mp4,m4a,3gp,3g2,mj2")
    if not video or not 0 < duration <= MAX_SECONDS + .1:
        raise ValueError("导出视频暂不可读，请稍后取回。")
    media.mkdir(parents=True, exist_ok=True)
    details = process_runner.run([ffmpeg, "-hide_banner", "-nostdin", "-protocol_whitelist", "file",
        "-f", "mov", "-i", str(file)], capture_output=True, text=True, errors="replace", timeout=12, check=False)
    # WebView may lack the optional HEVC decoder. Keep the original and transcode
    # just the local playback copy. No second export action is sent to Jianying.
    with TemporaryDirectory(dir=media) as temp:
        copy = file
        if "Video: hevc" in details.stderr:
            copy = Path(temp) / "preview.mp4"
            ffmpeg_run(ffmpeg, ["-protocol_whitelist", "file", "-f", "mov", "-i", str(file),
                "-map", "0:V:0", "-map", "0:a:0?", "-c:v", "libx264", "-threads", "3",
                "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "copy",
                "-movflags", "+faststart", str(copy)])
        url = publish_media(media, copy, ".mp4")
    warnings = []
    if abs(duration-state["seconds"]) > .1:
        warnings.append(f"实际时长 {duration:g} 秒，与计划 {state['seconds']:g} 秒不同。")
    if not audio:
        warnings.append("未检测到音轨。")
    state.update(status="preview", video=url, duration=duration,
                 message="已取回剪映草稿。" + "".join(warnings) + "正式交付仍需审片。")


def _timeline_content(timeline):
    # IDs are generated when the editor opens. Media order, trims and subtitles are material.
    return {k: [{p: v for p, v in item.items() if p != "id"} for item in rows]
            if k in ("clips", "audio", "captions") else rows for k, rows in timeline.items()}


def request(body, root, media):
    scope = body.get("scope")
    if not isinstance(scope, str) or not 1 <= len(scope) <= 600 or not jianying_plugin.enabled():
        raise ValueError("请启用剪映 MCP 并选择当前画布。")
    action = body.get("action")
    base = root / _digest(scope)
    if base.resolve() != root.resolve() / base.name:
        raise ValueError("无效的剪辑目录。")
    with _LOCK:
        if action == "prepare":
            timeline = body.get("timeline")
            validate_timeline(timeline)
            paths = _attachments(media, timeline)
            stamps = _fingerprint(paths)
            stable = _timeline_content(timeline)
            brief, pace = body.get("brief", ""), body.get("pace", "normal")
            limit = body.get("batchLimit", 10)
            basis = [scope, stable, stamps, brief, pace, body.get("editorTask")]
            ticket = _digest(basis if limit == 10 else [*basis, limit])
        else:
            ticket = body.get("ticket")
            if not isinstance(ticket, str) or not re.fullmatch("[a-f0-9]{64}", ticket):
                raise ValueError("剪辑任务编号无效。")
        folder = (base / ticket).resolve()
        if folder != base.resolve() / ticket:
            raise ValueError("无效的剪辑任务目录。")
        path = folder / "state.json"
        if path.is_symlink():
            raise ValueError("无效的任务记录。")
        if not path.exists() and action == "prepare":
            info = _plan(media, timeline, paths, brief, pace, limit)
            folder.mkdir(parents=True, exist_ok=True)
            state = dict(info, status="prepared", ticket=ticket, requestId=info["batches"][0]["requestId"], stamps=stamps,
                         timeline=timeline, editorTask=body.get("editorTask"), message="方案已生成，尚未发送素材。")
            _store(path, state)
        if not path.is_file():
            raise ValueError("找不到本画布的剪辑任务。")
        state = json.loads(path.read_text(encoding="utf8"))
        if state.get("editorTask") != body.get("editorTask"):
            raise ValueError("剪辑委托不匹配。")
        if action in ("prepare", "read"):
            return _public(state)
        if action == "resume" and state["status"] == "not_submitted":
            if body.get("batch") != state.get("batch") or body.get("confirmed") is not True:
                raise ValueError("请先核对未受理的批次。")
            state.update(status="prepared", message="请核对原方案，再确认提交本批。")
        elif action == "submit":
            if len(state.get("batches", [])) > 1 and (type(body.get("batch")) is not int or body["batch"] != state["batch"]):
                raise ValueError("批次已变化，请刷新后再确认。")
            if body.get("confirmed") is not True or body.get("request") != state["request"]:
                raise ValueError("请核对剪辑方案并确认使用剪映积分。")
            if state["status"] != "prepared":
                return _public(state)
            if "timeline" in body:
                validate_timeline(body["timeline"])
                if _timeline_content(body["timeline"]) != _timeline_content(state["timeline"]):
                    raise ValueError("本集时间线已变化，未提交。请返回剪辑设置重新分析。")
            paths = _attachments(media, state["timeline"])
            if _fingerprint(paths) != state["stamps"]:
                raise ValueError("素材已变化，请重新分析。")
            if state.get("batches"):
                paths = [paths[n-1] for n in state["batches"][state["batch"]-1]["refs"]]
            append = state.get("batch", 1) > 1
            if append and (not _id(state, "projectId") or state["history"][0]["projectId"] != state["projectId"]):
                raise ValueError("无法核对原工程，未提交下一批。")
            for field in ("answer", "outcome"):
                state.pop(field, None)
            state.update(status="unknown", message="正在核对剪映任务，请勿重复提交。")
            _store(path, state)
            args = dict(kind="editor", requestId=state["requestId"],
                        hostConversationId="lc_" + ticket[:32], user_request=state["request"])
            if paths:
                args["attachments"] = [{"path": str(p), "name": p.name} for p in paths]
            if append:
                data = jianying_plugin.call("open_and_submit_task", dict(args, projectId=state["projectId"]))
            else:
                data = jianying_plugin.call("create_and_submit_task", dict(args, name="小剧组-" + ticket[:10]))
            _apply(state, data)
        elif action == "progress":
            if state["status"] in ("attention", "running", "unknown") and state.get("taskId"):
                _apply(state, jianying_plugin.call("get_task", state.get("heartbeat") or
                       {"kind": "editor", "taskId": state["taskId"]}))
        elif action == "export":
            if state["status"] == "completed" and body.get("confirmed") is True:
                export = folder / "export"
                export.mkdir(exist_ok=False)
                state.update(status="exporting", message="已发出导出请求，等待本机文件。")
                _store(path, state)
                result = jianying_plugin.call("export_video", dict(projectId=state["projectId"], requestId=uuid4().hex,
                    confirmed=True, directory=str(export), format="MP4"))
                if result.get("isError") or result.get("failure") or result.get("cardPresentation"):
                    state.update(message="请查看剪映的导出状态和权限。可稍后取回本次导出。")
            elif state["status"] not in ("exporting", "preview"):
                raise ValueError("请先核对已完成的剪映工程并确认导出。")
        elif action == "collect" and state["status"] == "exporting":
            _import(folder, state, media)
        else:
            raise ValueError("无效的剪映操作。")
        _advance(state)
        _store(path, state)
        return _public(state)
