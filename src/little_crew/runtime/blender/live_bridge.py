"""Blender 4.5 application session extension. All bpy work runs on the UI timer."""
import base64
import json
import math
import os
from pathlib import Path
import sys
import tempfile
import time
import traceback

import bpy


from importlib.machinery import PathFinder
from importlib.util import module_from_spec


def load_module(name, directory):
    spec = PathFinder.find_spec(name, [str(directory)])
    if not spec or not spec.loader:
        raise ImportError(name)
    module = module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)


folder = Path(__file__).resolve().parent
load_module("websockets", os.environ.pop("LC_WS_LIB", str(folder / "LittleCrew-Blender.zip")))
load_module("render_previs_simple", folder)
from websockets.sync.client import connect
from websockets.exceptions import ConnectionClosed
from render_previs_simple import build_steps


def bounded(value, low, high):
    return round(min(high, max(low, value)), 4)


def transform(obj):
    return (*obj.location, obj.rotation_euler.z, *obj.scale)


class Live:
    def __init__(self):
        port = int(os.environ.pop("LC_PORT"))
        from inspect import signature
        options = {"proxy": None} if "proxy" in signature(connect).parameters else {}
        self.socket = connect(f"ws://127.0.0.1:{port}", compression=None, open_timeout=5, close_timeout=1, **options)
        self.socket.send(os.environ.pop("LC_SECRET"))
        bpy.context.preferences.use_preferences_save = False
        self.window = bpy.context.window
        self.scene = None
        self.pending = self.steps = self.preview_at = None
        self.version = 0
        self.paused = self.awaiting = False
        self.objects = []
        self.scenes = {}

    def send(self, **fields):
        self.socket.send(json.dumps({"version": self.version, **fields}, allow_nan=False))

    def build(self, spec):
        # Only replace objects created by this instance. Never reset an open file.
        shot = spec["shotId"]
        if shot not in self.scenes:
            self.scenes[shot] = (bpy.data.scenes.new("小剧组 · " + shot), [])
        self.scene, self.objects = self.scenes[shot]
        self.window.scene = self.scene
        self.scene.frame_set(1)
        for obj in self.objects:
            try:
                data = obj.data
                bpy.data.objects.remove(obj, do_unlink=True)
                if data and not data.users and isinstance(data, (bpy.types.Mesh, bpy.types.Camera)):
                    bpy.data.batch_remove(ids=(data,))
            except ReferenceError:
                pass
        self.objects.clear()
        self.spec = spec
        steps = build_steps(spec)
        while True:
            before = set(self.scene.objects)
            try:
                phase = next(steps)
            except StopIteration:
                break
            finally:
                self.objects.extend(set(self.scene.objects) - before)
            if phase:
                if phase == "摄影机就绪":
                    for area in self.window.screen.areas:
                        if area.type == "VIEW_3D":
                            space = area.spaces.active
                            space.region_3d.view_perspective = "CAMERA"
                            space.shading.color_type = "OBJECT"
                self.send(phase=phase)
                yield
        bpy.ops.object.select_all(action="DESELECT")
        self.cam = self.scene.camera
        self.lens = self.cam.data.lens
        self.location = self.cam.location.copy()
        self.focus_z = self.location.z - self.location.xy.length * math.sin(math.radians(spec["shot"]["angle_deg"]))
        self.basis = spec.get("placement") or {"azimuth_deg": spec["shot"]["azimuth_deg"], "distance": self.location.xy.length}
        self.targets = [(o, transform(o)) for o in self.objects if "lc_subject" in o or "lc_prop" in o]
        self.send(phase="已同步")
        self.preview_at = time.monotonic() + .35

    def changes(self):
        if self.scene.frame_current != 1 or self.window.scene != self.scene:
            return
        patch = {}
        cam = self.cam
        if self.lens != cam.data.lens:
            self.lens = cam.data.lens
            patch["shot"] = {"lens_mm": bounded(self.lens, 12, 300)}
        if (self.location - cam.location).length > .0001:
            self.location = cam.location.copy()
            r = max(.001, self.location.xy.length)
            patch.setdefault("shot", {}).update(
                azimuth_deg=round(math.degrees(math.atan2(self.location.x, -self.location.y)), 4),
                angle_deg=bounded(math.degrees(math.asin(bounded((self.location.z - self.focus_z) / r, -1, 1))), -80, 80))
        a = math.radians(self.basis["azimuth_deg"])
        for i, (obj, old) in enumerate(self.targets):
            now = transform(obj)
            if old == now:
                continue
            self.targets[i] = (obj, now)
            prop = "lc_prop" in obj
            key = "set" if prop else "subjects"
            rows = self.spec[key]
            row = rows[obj["lc_prop"]] if prop else next(s for s in rows if s["who"] == obj["lc_subject"])
            x, y = obj.location.xy
            row.update(x=bounded(x * math.cos(a) + y * math.sin(a), -60, 60),
                       z=bounded(self.basis["distance"] - x * math.sin(a) + y * math.cos(a), 0, 120),
                       rotation_deg=round((row.get("rotation_deg", 0) + math.degrees(now[3] - old[3]) + 180) % 360 - 180, 4))
            if prop:
                row.update(zip(("w", "d", "h"), (bounded(v, .01, 60) for v in obj.scale)))
            else:
                row["height_cm"] = bounded(obj.scale.z * 168, 10, 400)
            row["elevation_m"] = bounded(obj.location.z - row.get("h", 0) / 2, -20, 40)
            patch[key] = rows
        if patch:
            patch["placement"] = self.basis
            self.awaiting = True
            self.send(edit=patch)
            self.preview_at = time.monotonic() + .4
        elif self.preview_at and time.monotonic() >= self.preview_at:
            self.preview_at = None
            self.preview()

    def preview(self):
        scene = self.scene
        old_path, old_format = scene.render.filepath, scene.render.image_settings.file_format
        try:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "camera.jpg"
                scene.render.filepath = str(path)
                scene.render.image_settings.file_format = "JPEG"
                bpy.ops.render.opengl(write_still=True, view_context=False)
                self.send(image=base64.b64encode(path.read_bytes()).decode("ascii"))
        except (OSError, RuntimeError):
            self.send(phase="已同步 · 机位快照不可用")
        finally:
            scene.render.filepath = old_path
            scene.render.image_settings.file_format = old_format

    def tick(self):
        try:
            try:
                msg = json.loads(self.socket.recv(timeout=0))
                if "ack" in msg:
                    self.awaiting = False
                    self.version = msg["ack"]
                else:
                    self.paused = msg["paused"]
                    if "spec" in msg:
                        self.awaiting = False
                        self.pending = msg
            except TimeoutError:
                pass
            if self.paused or self.awaiting or bpy.context.mode != "OBJECT":
                return .15
            if self.steps is None and self.pending:
                self.version = self.pending["version"]
                self.steps = self.build(self.pending["spec"])
                self.pending = None
            if self.steps is not None:
                try:
                    next(self.steps)
                except StopIteration:
                    self.steps = None
            elif self.scene:
                self.changes()
            return .12
        except ConnectionClosed:
            return None
        except Exception:
            traceback.print_exc()
            self.socket.close()
            return None


if __name__ == "__main__":
    live = Live()
    bpy.app.timers.register(live.tick, first_interval=.3)
