"""Single-owner, versioned localhost Blender session. No general command channel."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time

from little_crew.agent import blender_plugin
from little_crew.runtime.node_workflow_media import media_path
from little_crew.runtime.previs import layout_to_spec
from little_crew.runtime.workflow_previs import _canvas_layout, edit_layout

_lock = threading.RLock()
_active = None


def _scene(raw, media_root):
    layout = _canvas_layout(raw)
    if reference := layout.get("referenceImage"):
        layout["referencePath"] = str(media_path(media_root, reference))
    spec, _ = layout_to_spec(layout, out_dir="", resolution=(640, 360))
    spec["shotId"] = layout["shotId"]
    return layout, spec


class Session:
    def __init__(self, raw, media_root):
        self.layout, self.spec = _scene(raw, media_root)
        self.key = secrets.token_urlsafe(32)
        self.secret = secrets.token_urlsafe(32)
        self.touched = time.monotonic()
        self.revision = 1
        self.phase = "启动 Blender"
        self.edit = None
        self.image = None
        self.paused = False
        self.closed = threading.Event()
        self.connected = False
        self.process = None

    def start(self):
        from websockets.sync.server import serve
        exe = blender_plugin.require_enabled()
        bridge = blender_plugin.script("live_bridge.py")
        blender_plugin.script("render_previs_simple.py")
        # Factory-startup must never replace the user's preferences or quit.blend.
        from little_crew.config import env_path
        profile = (env_path().parent / "extensions" / "blender" / "profile").resolve()
        profile.mkdir(parents=True, exist_ok=True)
        self.server = serve(self.handle, "127.0.0.1", 0, origins=[None], compression=None,
                            max_size=1024 * 1024, open_timeout=5, close_timeout=1)
        port = self.server.socket.getsockname()[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "TEMP", "TMP", "HOME", "USERPROFILE",
            "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "DISPLAY", "XAUTHORITY",
            "XDG_RUNTIME_DIR", "WAYLAND_DISPLAY", "LANG", "USER", "USERNAME", "COMSPEC"}}
        env.update(LC_PORT=str(port), LC_SECRET=self.secret, BLENDER_USER_CONFIG=str(profile),
                   TEMP=str(profile), TMP=str(profile), TMPDIR=str(profile))
        if not getattr(sys, "frozen", False):
            import websockets
            env["LC_WS_LIB"] = str(Path(websockets.__file__).parent.parent)
        try:
            self.process = subprocess.Popen([exe, "--factory-startup", "--disable-autoexec", "--python", str(bridge)],
                                            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL)
        except OSError:
            self.close()
            raise ValueError("无法启动 Blender，请检查本机安装路径") from None
        threading.Thread(target=self.watch, daemon=True).start()

    def close(self):
        if not self.closed.is_set():
            self.closed.set()
            self.server.shutdown()
            # Do not close an interactive scene after the user took control.
            process = getattr(self, "process", None)
            if process and not self.connected and process.poll() is None:
                try:
                    process.terminate()
                    process.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=3)
                except ProcessLookupError:
                    pass

    def watch(self):
        started = time.monotonic()
        while not self.closed.wait(1):
            if self.process.poll() is not None or time.monotonic() - self.touched > 90 or not blender_plugin.enabled():
                self.close()
            elif not self.connected and time.monotonic() - started > 45:
                self.close()

    def handle(self, socket):
        from websockets.exceptions import ConnectionClosed
        try:
            if socket.recv(timeout=5) != self.secret:
                return
        except (TimeoutError, ConnectionClosed):
            return
        with _lock:
            if self.connected or self.closed.is_set():
                return
            self.connected = True
        last = None
        try:
            while not self.closed.is_set():
                with _lock:
                    state = (self.revision, self.paused)
                    command = {"version": self.revision, "paused": self.paused}
                    if not last or last[0] != self.revision:
                        command["spec"] = self.spec
                if state != last:
                    socket.send(json.dumps(command, allow_nan=False))
                    last = state
                try:
                    msg = json.loads(socket.recv(timeout=.15))
                except TimeoutError:
                    continue
                with _lock:
                    if msg.get("version") != self.revision:
                        continue
                    if "edit" in msg:
                        patch = msg["edit"]
                        if not isinstance(patch, dict) or set(patch) - {"shot", "subjects", "set", "placement"}:
                            raise ValueError("白模返回参数非法")
                        self.layout = edit_layout(self.layout, patch)
                        self.edit = {k: self.layout[k] for k in ("shot", "subjects", "set", "placement") if k in self.layout}
                        self.spec, _ = layout_to_spec(self.layout, out_dir="", resolution=(640, 360))
                        self.spec["shotId"] = self.layout["shotId"]
                        self.image = None
                        self.revision += 1
                        last = (self.revision, self.paused)
                        socket.send(json.dumps({"ack": self.revision}))
                    if "image" in msg:
                        data = base64.b64decode(msg["image"], validate=True)
                        if data.startswith(b"\xff\xd8") and len(data) < 512000:
                            self.image = msg["image"]
                    self.phase = str(msg.get("phase") or "已同步")[:100]
        except (ConnectionClosed, ValueError, OSError, TypeError, AttributeError):
            pass
        finally:
            self.close()


def stop():
    with _lock:
        if _active:
            _active.close()


def request(body: dict, media_root: Path):
    global _active
    action = body.get("action")
    with _lock:
        if action == "start":
            blender_plugin.require_enabled()
            if _active and not _active.closed.is_set():
                raise ValueError("已有实时预演，请先断开原镜头。")
            session = Session(body.get("layout"), media_root)
            session.start()
            _active = session
            return {"session": session.key, "version": 1, "phase": session.phase}
        session = _active
        if not session or session.closed.is_set() or body.get("session") != session.key:
            raise ValueError("实时连接已结束，请重新连接 Blender。")
        session.touched = time.monotonic()
        if action == "stop":
            session.close()
            return {"closed": True}
        if action == "pause":
            session.paused = True
        elif action == "resume":
            session.paused = False
        elif action == "push":
            if body.get("version") != session.revision:
                raise ValueError("两端同时修改了布局，已停止同步，请核对后重新连接。")
            if session.paused:
                raise ValueError("请先继续同步。")
            layout, spec = _scene(body.get("layout"), media_root)
            session.layout, session.spec = layout, spec
            session.revision += 1
            session.edit = session.image = None
            session.phase = "同步镜头"
        elif action != "poll":
            raise ValueError("未知的预演操作")
        result = {"version": session.revision, "phase": session.phase, "paused": session.paused}
        if not session.paused and session.edit and body.get("version") != session.revision:
            result["edit"] = session.edit
        if session.image and body.get("imageVersion") != session.revision:
            result.update(image=session.image, imageVersion=session.revision)
        return result
