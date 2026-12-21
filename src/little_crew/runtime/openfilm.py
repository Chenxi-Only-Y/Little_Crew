"""Opt-in OpenFilm Studio handoff. Only managed workspace paths cross the API."""
from __future__ import annotations

import hashlib
import html
from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from tempfile import TemporaryDirectory

from little_crew.runtime import openfilm_control
from little_crew.runtime.openfilm_plugin import _desktop, command
from little_crew.runtime.edit_timeline import export_size, _probe, validate_timeline
from little_crew.runtime.node_workflow_media import media_path, publish_media
from little_crew.runtime.video import find_ffmpeg

_lock = threading.Lock()


def _clock(seconds):
    h, rest = divmod(round(seconds * 1000), 3600000)
    m, rest = divmod(rest, 60000)
    s, ms = divmod(rest, 1000)
    return f"{h:02}:{m:02}:{s:02}.{ms:03}"


def _film(root: Path, media: Path, timeline: dict, mix=None, *, imports=None, library=None):
    assets = root / "assets"
    assets.mkdir()
    width, height = export_size(timeline)
    lines = ['<!doctype html>', '<html><head><meta charset="utf-8">',
             f'<meta name="viewport" content="width={width}, height={height}"></head><body>']
    if timeline["captions"]:
        cues = ["WEBVTT", ""]
        for row in sorted(timeline["captions"], key=lambda r: r["start"]):
            text = html.escape(" ".join(row["text"].splitlines()), quote=False)
            cues.extend([f'{_clock(row["start"])} --> {_clock(row["end"])}', text, ""])
        (assets / "captions.vtt").write_text("\n".join(cues) + "\n", encoding="utf8")
        lines.append('<section><track kind="captions" srclang="zh" label="字幕" src="assets/captions.vtt"></section>')
    copied = set()

    def clip(tag, index, row, at):
        imported = (imports or {}).get(row["id"]) if tag == "video" else None
        source = media_path(library if imported else media, row["source"])
        if imported:
            from little_crew.runtime.film_editor_selection import digest
            if row["source"] != imported[0] or digest(source) != imported[1]:
                raise ValueError("入选版本已变化，请重新选片。")
        name = row["source"].split("/")[-1]
        if mix and row["id"] in mix:
            from little_crew.runtime.film_editor_mix import render
            name = render(source, assets, row, mix[row["id"]])
        elif name not in copied:
            if mix is not None and tag == "audio":
                from little_crew.runtime.film_editor_mix import dry_source
                original = dry_source(source)
                if original != source:
                    (assets / "dry").mkdir(exist_ok=True)
                    shutil.copyfile(original, assets / "dry" / name)
            shutil.copyfile(source, assets / name)
            copied.add(name)
        if imported and digest(assets / name) != imported[1]:
            raise ValueError("入选版本复制校验失败，请重新选片。")
        title = html.escape(row["label"], quote=True)
        fade = ""
        if row.get("fade"):
            duration = round(min(.25, (row["end"] - row["start"]) / 3), 3)
            fade = " overrides='" + json.dumps([{"fade": [duration, duration]}]) + "'"
        return (f'<{tag} id="{tag}-{index}" title="{title}" at="{round(at, 6)}" '
                f'src="assets/{name}#t={row["start"]},{row["end"]}" volume="{row["volume"]}"{fade}></{tag}>')

    at = 0
    from little_crew.runtime.film_editor_conform import action_mark
    marks = [action_mark(a, b) for a, b in zip(timeline["clips"], timeline["clips"][1:])
             if a.get("cutOnAction")]
    if marks:
        (root / "action-cuts.json").write_text(json.dumps(marks), encoding="utf8")
    lines.append('<section title="视频">')
    for i, row in enumerate(timeline["clips"]):
        lines.append(clip("video", i, row, at))
        at += row["end"] - row["start"]
    lines.append("</section>")
    for kind, title in (("voice", "对白"), ("music", "配乐")):
        lanes = []
        for i, row in sorted(enumerate(timeline["audio"]), key=lambda pair: pair[1]["at"]):
            if row["track"] != kind:
                continue
            start = row["at"]
            sound = clip("audio", i, row, start)
            end = start + row["end"] - row["start"]
            for lane in lanes:
                if lane[0] <= start:
                    lane[0] = end
                    lane[1].append(sound)
                    break
            else:
                lanes.append([end, [sound]])
        for _, sounds in lanes:
            lines.extend([f'<section title="{title}">', *sounds, "</section>"])
    lines.append("</body></html>")
    (root / "film.html").write_text("\n".join(lines), encoding="utf8")


def _studio_request(port, path, *, key=None, folder=None, payload=None, method=None):
    # Direct loopback connection only. Never follow redirects or return Studio's signed URL.
    conn = HTTPConnection("127.0.0.1", port, timeout=25 if key else 1)
    try:
        if folder:
            # Wait for the first editor page on cold start before sending the open event.
            payload = {"path": str(folder), "now": True, "pages": 1}
        headers = {"x-studio-key": key} if key else {}
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, allow_nan=False).encode()
        conn.request(method or ("POST" if data else "GET"), path, data, headers)
        response = conn.getresponse()
        if response.status == 409:
            raise ValueError("OpenFilm 时间线已变化，请刷新后再试。")
        if response.status == 422:
            raise ValueError("OpenFilm 未接受操作，请检查片段范围、轨道重叠和素材状态。")
        if response.status != 200:
            raise ValueError(f"OpenFilm 接口返回 HTTP {response.status}。")
        result = json.loads(response.read(8 * 1024 * 1024 if key else 65536))
        if not isinstance(result, dict):
            raise ValueError("OpenFilm 响应无效。")
        return result
    finally:
        conn.close()


def _running_desktop(home: Path):
    try:
        with (home / "run.json").open("rb") as f:
            run = json.loads(f.read(16384))
        if not isinstance(run, dict):
            return None
        match = re.fullmatch(r"http://127\.0\.0\.1:([1-9]\d{0,4})", str(run.get("origin")))
        key = run.get("key")
        if not match or int(match[1]) > 65535 or not isinstance(key, str) or not key:
            return None
        port = int(match[1])
        status = _studio_request(port, "/api/health")
        if (status.get("product") == "openfilm-studio" and status.get("app") is True
                and status.get("home") == hashlib.sha256(str(home).encode()).hexdigest()):
            return port, key
    except (ValueError, OSError, HTTPException):
        pass  # Startup may be replacing the previous session file.
    return None


def _editor_env():
    return {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA",
        "PROGRAMFILES", "PROGRAMFILES(X86)", "TEMP", "TMP", "LANG", "DISPLAY", "COMSPEC", "PATHEXT",
        "USERNAME", "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY", "PROGRAMDATA"}}


def _open_desktop(exe: Path, folder: Path, env: dict):
    home = Path(os.environ.get("OPENFILM_HOME") or Path.home() / ".openfilm").absolute()
    env["OPENFILM_HOME"] = str(home)
    # The app's single-instance handler also brings an existing window to the front.
    try:
        subprocess.Popen([str(exe)], cwd=exe.parent, env=env, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        raise ValueError("无法启动 OpenFilm 桌面版，请检查安装。") from None
    deadline = time.monotonic() + 35
    while not (session := _running_desktop(home)):
        if time.monotonic() >= deadline:
            raise ValueError("OpenFilm 桌面版尚未就绪。请完成首次启动，再点「重新打开」。")
        time.sleep(.3)
    port, key = session
    try:
        reply = _studio_request(port, "/api/open", key=key, folder=folder)
        project = reply.get("project")
        if isinstance(project, dict) and isinstance(project.get("path"), str) and Path(project["path"]) == folder:
            return project.get("id")
    except (OSError, HTTPException, ValueError):
        raise ValueError("OpenFilm 桌面版未能打开工程。工程已保留，请重试。") from None
    raise ValueError("OpenFilm 返回的工程与当前单集不匹配，请重新打开。")


def _launch(folder):
    env = _editor_env()
    if exe := _desktop():
        return _open_desktop(exe, folder.resolve(), env)
    cli = command()
    if not cli:
        raise ValueError("未找到 OpenFilm，请在设置的外置服务中重新检测。")
    env["OPENFILM_NO_BROWSER"] = "1"
    if ffmpeg := find_ffmpeg():
        env["PATH"] = str(Path(ffmpeg).parent) + os.pathsep + env.get("PATH", "")
    try:
        result = subprocess.run([*cli, "open", str(folder)], cwd=folder, env=env, timeout=40,
                                stdin=subprocess.DEVNULL, capture_output=True,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("启动 OpenFilm 超时或失败。已保留工程，请检查本机 Node.js 与 Studio。") from None
    if result.returncode:
        raise ValueError("OpenFilm 无法打开工程。请检查本机 Studio 与 Node.js 版本。")
    match = re.search(rb"http://(?:127\.0\.0\.1|localhost):[0-9]{1,5}/open\?[^\s\x1b]+", result.stdout)
    if match:
        import webbrowser
        if not webbrowser.open(match[0].decode("ascii")):
            raise ValueError("无法打开默认浏览器，请检查系统默认浏览器后重试。")


def _background(root):
    from little_crew.runtime import openfilm_studio
    return openfilm_studio.connect(root, _desktop(), _editor_env())


def _register(root, folder):
    port, key = _background(root)
    try:
        doc = _studio_request(port, "/api/projects", key=key, payload={"path": str(folder), "create": False})
        project = doc.get("project")
        if isinstance(project, dict) and project.get("path") == str(folder):
            return openfilm_control._handle(project.get("id"))
    except (HTTPException, OSError, ValueError):
        raise ValueError("后台剪辑服务无法加载工程，请重新连接。") from None
    raise ValueError("后台剪辑工程与当前单集不匹配。")


def request(body: dict, root: Path, media: Path):
    if body.get("action") in ("gateway_open", "gateway_status", "gateway_close"):
        from little_crew.runtime.film_gateway import manage
        return manage(body)
    scope = body.get("scope")
    if not isinstance(scope, str) or not 1 <= len(scope) <= 600:
        raise ValueError("请先选择当前系列与单集")
    action = body.get("action")
    if not isinstance(action, str) or action not in ("open", "reopen", "poll", "import", *openfilm_control.ACTIONS):
        raise ValueError("无效的剪辑操作")
    base = root / hashlib.sha256(scope.encode()).hexdigest()[:24]
    if action == "open":
        base.mkdir(parents=True, exist_ok=True)
    if base.resolve() != root.resolve() / base.name:
        raise ValueError("外部工程目录无效")
    if action == "open":
        timeline = body.get("timeline")
        validate_timeline(timeline)
        # Freshly seeded tracks get random editor ids. They must not create duplicate projects.
        stable = {k: v if k in ("ratio", "resolution", "fps") else [{a: b for a, b in row.items() if a != "id"} for row in v]
                  for k, v in timeline.items()}
        digest = hashlib.sha256(json.dumps(stable, sort_keys=True).encode()).hexdigest()[:16]
        folder = base / ("Film-" + digest)
        with _lock:
            if not folder.exists():
                with TemporaryDirectory(dir=base) as staging:
                    project = Path(staging) / "project"
                    project.mkdir()
                    _film(project, media, timeline)
                    project.rename(folder)
    else:
        digest = body.get("project")
        if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{16}", digest):
            raise ValueError("无效的 OpenFilm 工程")
        folder = base / ("Film-" + digest)
    if (folder.resolve() != base.resolve() / folder.name or not (folder / "film.html").is_file()
            or (folder / "film.html").resolve().parent != folder.resolve()):
        raise ValueError("没有找到对应的 OpenFilm 工程")
    if action in ("open", "reopen"):
        studio = _register(root, folder.resolve()) if body.get("background") is True else _launch(folder)
        reply = {"project": digest, "path": str(folder), "file": folder.name + ".mp4"}
        if isinstance(studio, str):
            reply["studio"] = studio
            latest = folder.with_suffix(".latest.json")
            if latest.resolve() == latest.absolute() and latest.is_file() and latest.stat().st_size < 256:
                try:
                    saved = json.loads(latest.read_text("utf8"))
                    if isinstance(saved, str) and re.fullmatch("[a-f0-9]{16}", saved) and (base / ("Film-" + saved)).is_dir():
                        reply["latest"] = saved
                except (OSError, ValueError):
                    pass
        return reply
    if action in ("native_status", "native_cancel"):
        from little_crew.runtime.openfilm_pi import progress
        return progress(body, folder.resolve())
    if action in openfilm_control.ACTIONS:
        home = Path(os.environ.get("OPENFILM_HOME") or Path.home() / ".openfilm").absolute()
        session = _background(root) if body.get("background") is True else _running_desktop(home)
        if not session:
            raise ValueError("OpenFilm 桌面版未连接，请重新打开工程。")
        port, key = session

        def send(path, **kwargs):
            return _studio_request(port, path, key=key, **kwargs)

        def copy_project(timeline, mix, imports, verify):
            # Only a server-issued decision can create a new project. Never overwrite the source.
            import secrets
            validate_timeline(timeline)
            copy_id = secrets.token_hex(8)
            target = base / ("Film-" + copy_id)
            with TemporaryDirectory(dir=base) as tmp:
                staging = Path(tmp) / "project"
                staging.mkdir()
                _film(staging, folder.resolve() / "assets", timeline, mix, imports=imports, library=media)
                verify()
                staging.rename(target)
            openfilm_control._save(folder.with_suffix(".latest.json"), copy_id)
            return {"project": copy_id}

        try:
            return openfilm_control.control(body, folder.resolve(), send,
                                            lambda path: _import_video(path, media), copy_project,
                                            media=media, cache=root.parent / "_engine_cache")
        except (OSError, HTTPException, json.JSONDecodeError):
            raise ValueError("未能核对 OpenFilm 任务或文件，请检查桌面版和磁盘后刷新。") from None
    output = folder / (folder.name + ".mp4")
    if not output.is_file() or output.resolve() != output.absolute() or not output.stat().st_size:
        if action == "poll":
            return {"ready": False}
        raise ValueError(f"请在 Studio 中导出到工程目录的 {output.name}。")
    stamp = output.stat()
    if stamp.st_nlink != 1:
        raise ValueError("请使用本工程内独立导出的文件。")
    revision = f"{stamp.st_mtime_ns}-{stamp.st_size}"
    if action == "poll":
        return {"ready": True, "revision": revision}
    if revision != body.get("revision"):
        raise ValueError("导出文件有变化，请等导出完成再取回。")
    return _import_video(output, media, stamp)


def _import_video(output: Path, media: Path, stamp=None):
    stamp = stamp or output.stat()
    if output.resolve() != output.absolute() or stamp.st_nlink != 1 or not output.is_file():
        raise ValueError("导出路径无效。")
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise ValueError("请先安装 FFmpeg。")
    seconds, video, _ = _probe(ffmpeg, output, formats="mov,mp4,m4a,3gp,3g2,mj2")
    if not video or not .05 <= seconds <= 1800 or stamp.st_size > 4 * 1024**3:
        raise ValueError("请选择完整的 MP4 视频，最长 30 分钟、最大 4 GB。")
    media.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=media) as tmp:
        dest = Path(tmp) / "cut.mp4"
        shutil.copyfile(output, dest)
        check = output.stat()
        if (check.st_mtime_ns, check.st_size) != (stamp.st_mtime_ns, stamp.st_size):
            raise ValueError("Studio 仍在导出，请稍后再试。")
        return {"video": publish_media(media, dest, ".mp4"), "seconds": seconds}
