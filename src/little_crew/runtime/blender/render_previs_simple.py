"""白模渲染与工程导出，支持多人布局及重构镜头的可编辑动画。

## 与 `render_previs.py` 的区别

| | `render_previs.py`（旧） | 本脚本（新） |
|---|---|---|
| 角色 | 一个**可绑骨**的人，固定在原点 | 多名分色关节人偶，各有 `x`/`z` 站位 |
| 姿态 | `pose_at` / 动作模板 / 关节求解 | `motion` 提供走位、转身与关节关键帧 |
| 深度图 | `measure_subject_depth` / 合成器 | ❌ **删掉**（不要纹理/灰度） |
| 机位 | `setup_camera` | ✅ **逐字复用**（`alpha.90` 修对的那套） |

**为什么另写而不是改**：旧脚本那套骨架/姿态在新范围下**全是负担**，
而新范围要的东西（多个人各有坐标）它**结构上表达不了**。

## 世界坐标怎么摆

既有公式把**相机放在原点之外、看向原点**：

```
cam = (sin(a)·d, -cos(a)·d, sin(θ)·d)      focus = (0, 0, 0.55·h)
```

所以**世界原点就是"主体距离 d 处"那个点**。角色按"离相机 z、偏右 x"摆：

```
forward = (-sin a, cos a)        # 相机水平朝向（指向原点）
right   = ( cos a, sin a)
P = cam + z·forward + x·right
```

`z = d, x = 0` 时 `P = (0,0)` —— 正好回到原点，与旧公式一致。

## 输入

```json
{"outDir": "...", "resolution": {"width": 640, "height": 384},
 "fps": 24,
 "shot": {"shot_size": "medium", "lens_mm": 50, "azimuth_deg": 0,
          "angle_deg": 0, "duration_sec": 2.5, "camera_movement": "static"},
 "subjects": [{"who": "少女", "x": 0, "z": 2.45, "height_cm": 168}]}
```
"""
from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

import bpy  # type: ignore  # noqa: F401  (只在 Blender 里可用)
from mathutils import Vector  # type: ignore

#: 景别 → 画面垂直覆盖高度（相对主体身高）。**与校验器 / 旧脚本一致。**
SHOT_COVER = {
    "extreme_wide": 8.0, "wide": 4.0, "full": 1.15, "medium_full": 1.0,
    "medium": 0.70, "medium_close": 0.50, "close": 0.34, "extreme_close": 0.20,
}
SENSOR_HEIGHT_MM = 24.0
FOCUS_RATIO = 0.55
FOCUS_BY_SIZE = {"medium": .75, "medium_close": .82, "close": .89, "extreme_close": .91}

#: 人物几何：胶囊半径按身高的比例（简单、不追求解剖正确）
BODY_RADIUS_RATIO = 0.075
HEAD_RADIUS_RATIO = 0.055
CHARACTER_COLORS = ((.09, .28, .65), (.66, .13, .10), (.21, .46, .29),
                    (.62, .39, .12), (.43, .27, .53))


def _load_spec() -> dict:
    argv = sys.argv
    if "--" in argv:
        rest = argv[argv.index("--") + 1:]
        if rest:
            with open(rest[0], encoding="utf-8") as fh:
                return json.load(fh)
    raise SystemExit("用法: blender -b --python render_previs_simple.py -- spec.json")


def _clear() -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)


def _setup(res_x: int, res_y: int, fps: int) -> None:
    sc = bpy.context.scene
    sc.render.engine = "BLENDER_WORKBENCH"
    sc.display.shading.light = "STUDIO"
    sc.display.shading.color_type = "SINGLE"
    sc.display.shading.single_color = (0.75, 0.75, 0.75)
    sc.render.resolution_x = res_x
    sc.render.resolution_y = res_y
    sc.render.resolution_percentage = 100
    sc.render.fps = fps
    sc.render.image_settings.file_format = "PNG"
    sc.render.film_transparent = False
    # 背景压暗，人物轮廓才清楚
    try:
        sc.world = bpy.data.worlds.new("W")
        sc.world.color = (0.18, 0.18, 0.18)
    except Exception:                                       # noqa: BLE001
        pass


def _capsule(name: str, loc, radius: float, half_len: float,
             vertical: bool = True):
    """胶囊：圆柱 + 两端半球。用三个物体拼，够用且不用建模。"""
    parts = []
    bpy.ops.mesh.primitive_cylinder_add(radius=radius, depth=half_len * 2,
                                        location=loc)
    cyl = bpy.context.object
    cyl.name = name
    parts.append(cyl)
    for sign in (1, -1):
        off = loc.copy()
        if vertical:
            off.z += sign * half_len
        else:
            off.y += sign * half_len
        bpy.ops.mesh.primitive_uv_sphere_add(radius=radius, location=off)
        s = bpy.context.object
        s.name = f"{name}_cap{sign}"
        parts.append(s)
    return parts


def _subject(name: str, pos: Vector, height_m: float,
             params: dict | None = None, *, form: str = "marker") -> list:
    """Render an explicit marker or the simplified ControlNet figure."""

    if form == "figure":
        # ---- 简化人形：躯干锥台 + 球头 ----
        # 比例按真人：肩宽 ≈ 0.24h、髋宽 ≈ 0.17h、头 ≈ 0.13h（7.6 头身）
        tb, tt = height_m * 0.05, height_m * 0.76
        d = tt - tb
        bpy.ops.mesh.primitive_cone_add(
            vertices=24, radius1=height_m * 0.085, radius2=height_m * 0.115,
            depth=d, location=(pos.x, pos.y, tb + d / 2))
        torso = bpy.context.object
        torso.name = f"{name}_torso"
        parts = [torso]
        hr = height_m * 0.072
        bpy.ops.mesh.primitive_uv_sphere_add(
            radius=hr,
            location=(pos.x, pos.y, tt + height_m * 0.045 + hr * 0.35))
        head = bpy.context.object
        head.name = f"{name}_head"
        parts.append(head)
        # 腿：两根细圆柱，给模型"下半身在哪"的线索（不画关节）
        for sign, tag in ((-1, "L"), (1, "R")):
            lc = Vector((pos.x + sign * height_m * 0.045, pos.y, tb * 0.5))
            bpy.ops.mesh.primitive_cylinder_add(
                vertices=16, radius=height_m * 0.040, depth=tb,
                location=lc)
            leg = bpy.context.object
            leg.name = f"{name}_leg{tag}"
            parts.append(leg)
        return parts

    # ---- 等高圆柱：位置标记（默认）----
    #
    # 直径取 0.17 × 身高（按**髋宽**，不按肩宽）：
    # 圆柱是等宽的，取肩宽会显得"上下一样胖"，夸大遮挡面积。
    r = height_m * 0.085
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=32, radius=r, depth=height_m,
        location=(pos.x, pos.y, height_m / 2.0))
    ob = bpy.context.object
    ob.name = name
    return [ob]


def _ground(height: float = 0) -> None:
    """**地面平面** —— 零数据、零判断，但它提供"视平线在哪"这个关键参考。

    没有地面就看不出机位是平视还是俯拍，也看不出人站在哪一侧。
    """
    bpy.ops.mesh.primitive_plane_add(size=40.0, location=(0.0, 0.0, height))
    g = bpy.context.object
    g.name = "ground"


def _prop(label: str, pos: Vector, w: float, d: float, h: float) -> list:
    """场景道具：一个盒体。`w`/`d`/`h` 是宽/进深/高（米）。

    **只给方盒子** —— 不做材质、不做造型。门的"门"字不在模型上，
    但 2 米高的薄板在画面里的位置与比例，已经足够判断构图。
    """
    bpy.ops.mesh.primitive_cube_add(size=1.0,
                                    location=(pos.x, pos.y, pos.z + h / 2.0))
    box = bpy.context.object
    box.name = label
    box.scale = (max(w, 0.01), max(d, 0.01), max(h, 0.01))
    return [box]


def _camera(shot: dict, subject_h: float, *, aim_height: float | None = None):
    sc = bpy.context.scene
    cam_data = bpy.data.cameras.new("CAM")
    cam_obj = bpy.data.objects.new("CAM", cam_data)
    sc.collection.objects.link(cam_obj)
    sc.camera = cam_obj
    # ⚠️ 与旧脚本 / 校验器一致：让 sensor_height 真正掌管垂直视场
    cam_data.sensor_fit = "VERTICAL"

    size = str(shot.get("shot_size", "medium"))
    cover = SHOT_COVER.get(size, 0.70) * subject_h
    lens = float(shot.get("lens_mm", 50.0))
    cam_data.lens = lens
    fov_v = 2 * math.atan(SENSOR_HEIGHT_MM / (2 * lens))
    dist = (cover / 2) / math.tan(fov_v / 2)

    ang = math.radians(float(shot.get("angle_deg", 0.0)))
    azim = math.radians(float(shot.get("azimuth_deg", 0.0)))
    if aim_height is None:
        aim_height = FOCUS_BY_SIZE.get(size, FOCUS_RATIO) * subject_h
    focus = Vector((0.0, 0.0, aim_height))
    cam_obj.location = focus + Vector((
        math.sin(azim) * dist, -math.cos(azim) * dist, math.sin(ang) * dist))
    direction = focus - cam_obj.location
    cam_obj.rotation_euler = direction.to_track_quat("-Z", "Y").to_euler()
    return cam_obj, dist, focus, azim


def _move(cam_obj, shot: dict, dist: float, focus, azim: float, frames: int, follow_stride) -> None:
    """Keyframe the lens and camera transform around the shot's framing target."""
    move = str(shot.get("camera_movement", "static"))
    if move in {"static", "fast_cut", "slow_motion", "long_take"} or frames < 2:
        return
    start = cam_obj.location.copy()
    rotation = cam_obj.rotation_euler.copy()
    lens = cam_obj.data.lens
    fwd = Vector((-math.sin(azim), math.cos(azim), 0.0))   # 相机水平朝向
    right = Vector((math.cos(azim), math.sin(azim), 0.0))
    up = Vector((0.0, 0.0, 1.0))
    step = {
        "dolly_in": fwd * (dist * .20), "push_in": fwd * (dist * .20),
        "dolly_out": -fwd * (dist * .24), "pull_out": -fwd * (dist * .24),
        "truck_left": -right * (dist * .18), "truck_right": right * (dist * .18),
        "rise": up * (dist * .22), "crane_up": (up - fwd * .45) * (dist * .24),
        "fall": -up * (dist * .20), "crane_down": (-up + fwd * .3) * (dist * .24),
        "aerial": (up + right - fwd) * (dist * .28), "steadicam": (right + fwd) * (dist * .12),
        "follow": follow_stride if follow_stride.length > .05 else fwd * (dist * .12),
        "dolly_zoom": -fwd * (dist * .22),
    }.get(move, Vector((0, 0, 0)))
    yaw = {"pan_left": 13, "pan_right": -13, "whip_pan": -32}.get(move, 0)
    pitch = {"tilt_up": 12, "tilt_down": -12}.get(move, 0)
    zoom = {"zoom_in": .22, "zoom_out": -.20, "dolly_zoom": .22}.get(move, 0)
    for amount in (0, .25, .5, .75, 1):
        at = 1 + round(amount * (frames - 1))
        cam_obj.location = start + step * amount
        cam_obj.rotation_euler = rotation.copy()
        if move == "orbit":
            angle = azim + amount * math.radians(36)
            cam_obj.location = focus + Vector((math.sin(angle) * dist, -math.cos(angle) * dist, start.z - focus.z))
        if move in {"orbit", "rise", "fall", "crane_up", "crane_down", "aerial", "steadicam", "dolly_zoom"}:
            cam_obj.rotation_euler = (focus - cam_obj.location).to_track_quat("-Z", "Y").to_euler(rotation.order, rotation)
        cam_obj.rotation_euler.z += math.radians(yaw) * amount
        cam_obj.rotation_euler.x += math.radians(pitch) * amount
        if move == "handheld":
            cam_obj.location += right * (.025 * math.sin(amount * 22)) * amount
            cam_obj.rotation_euler.z += .018 * math.sin(amount * 29) * amount
        cam_obj.keyframe_insert("location", frame=at)
        cam_obj.keyframe_insert("rotation_euler", frame=at)
        if zoom:
            cam_obj.data.lens = lens * (1 + zoom * amount)
            cam_obj.data.keyframe_insert("lens", frame=at)


def _articulated_subject(name: str, position, height: float, color, heading: float, *,
                         track: dict | None = None, stride=None, frames: int, fps: int) -> None:
    """Rigid white-model limbs parented to editable joint pivots."""
    scale = height / 1.68
    collection = bpy.context.scene.collection

    def pivot(label, point, parent=None):
        obj = bpy.data.objects.new(f"{name} | {label}", None)
        collection.objects.link(obj)
        obj.parent = parent
        obj.location = point
        obj.empty_display_size = .06
        return obj

    def part(label, position, dimensions, parent, *, spherical=False):
        if spherical:
            bpy.ops.mesh.primitive_uv_sphere_add(segments=20, ring_count=12, radius=.5)
        else:
            bpy.ops.mesh.primitive_cube_add(size=1)
        obj = bpy.context.object
        obj.name = f"{name} | {label}"
        obj.parent = parent
        obj.location = position
        obj.scale = dimensions
        obj.color = (*color, 1)
        if spherical:
            for face in obj.data.polygons:
                face.use_smooth = True
        return obj

    root = pivot("Walk path", position)
    root["lc_subject"] = name
    root.scale = (scale,) * 3
    root.rotation_euler.z = heading
    hips = pivot("Pelvis", (0, 0, .85), root)
    head = pivot("Head turn", (0, 0, .53), hips)
    part("Torso", (0, 0, .255), (.43, .23, .48), hips)
    part("Head", (0, 0, .125), (.28, .27, .29), head, spherical=True)
    part("Face mark", (0, .133, .132), (.132, .018, .034), head).color = (.64, .72, .76, 1)
    joints = []
    for side, sign in (("L", -1), ("R", 1)):
        shoulder = pivot(f"Shoulder {side}", (sign * .247, 0, .41), hips)
        elbow = pivot(f"Elbow {side}", (0, 0, -.272), shoulder)
        thigh = pivot(f"Hip {side}", (sign * .108, 0, 0), hips)
        knee = pivot(f"Knee {side}", (0, 0, -.408), thigh)
        part(f"Upper arm {side}", (0, 0, -.125), (.127, .13, .26), shoulder)
        part(f"Forearm {side}", (0, 0, -.120), (.107, .116, .241), elbow)
        part(f"Thigh {side}", (0, 0, -.198), (.159, .17, .404), thigh)
        part(f"Shin {side}", (0, 0, -.186), (.140, .143, .385), knee)
        part(f"Foot {side}", (0, .043, -.401), (.149, .216, .071), knee)
        part(f"Knee joint {side}", (0, 0, 0), (.135, .135, .135), knee, spherical=True)
        joints.append((sign, shoulder, elbow, thigh, knee))

    if track is None:
        for sign, shoulder, elbow, _, _ in joints:
            shoulder.rotation_euler.y = math.radians(-sign * 7)
            elbow.rotation_euler.x = math.radians(12)
        return

    delay = max(1, min(frames - 1, round(track.get("delay", 0) * fps) + 1))
    turn = math.radians(track["turn"])
    origin = Vector((0.0, 0.0, 0.0))
    if frames > 1:
        for at, offset, angle in ((1, origin, heading), (delay, origin, heading), (frames, stride, heading + turn)):
            root.location = position + offset
            root.rotation_euler.z = angle
            root.keyframe_insert("location", frame=at)
            root.keyframe_insert("rotation_euler", frame=at)

    run = track["action"] == "run"
    moving = track["action"] in {"walk", "run"} and stride.length > .08
    rhythm = 2.15 if run else 1.46
    for at in (*range(1, frames, 3), frames):
        phase = max(0, at - delay) / fps * math.tau * rhythm
        weight = min(1., max(0, at - delay) / 6, max(0, frames - at) / 5) if moving else 0
        hips.location.z = .85 + weight * (.047 if run else .024) * abs(math.cos(phase))
        hips.rotation_euler.x = math.radians(-8 * weight if run else 0)
        hips.keyframe_insert("location", frame=at)
        hips.keyframe_insert("rotation_euler", frame=at)
        head.rotation_euler.z = turn * .40 * math.sin(math.pi * (at - 1) / max(1, frames - 1))
        head.keyframe_insert("rotation_euler", frame=at)
        for sign, shoulder, elbow, thigh, knee in joints:
            step = math.sin(phase) * sign * weight
            reach = math.sin(math.pi * (at - 1) / max(1, frames - 1)) if track.get("reach") == ("left" if sign < 0 else "right") else 0
            shoulder.rotation_euler.x = math.radians(-step * (36 if run else 25) + 64 * reach)
            shoulder.rotation_euler.y = math.radians(-sign * (7 + 12 * reach))
            elbow.rotation_euler.x = math.radians((10 + 37 * weight if run else 12 + 8 * weight) + 29 * reach)
            thigh.rotation_euler.x = math.radians(step * (41 if run else 29))
            knee.rotation_euler.x = math.radians(min(0, step) * (62 if run else 41))
            for joint in (shoulder, elbow, thigh, knee):
                joint.keyframe_insert("rotation_euler", frame=at)


def _reconstruction_set(pieces: list[dict], world, right, forward, azimuth: float, frames: int) -> None:
    def cube(label, x, z, height, dimensions, color):
        bpy.ops.mesh.primitive_cube_add(size=1, location=world(x, z, height))
        obj = bpy.context.object
        obj.name = label
        obj.scale = dimensions
        obj.rotation_euler.z = azimuth
        obj.color = (*color, 1)
        return obj

    tile_gray = (.40, .44, .47)
    iron = (.15, .20, .24)
    slate = (.35, .39, .42)
    for x in range(-6, 7):
        for z in range(-2, 25):
            tint = ((5*x + 7*z) % 11) / 380
            cube("Roof tile", x*.74, z*.74, .012, (.728, .728, .024), tuple(c + tint for c in tile_gray))

    for piece in pieces:
        x, z = piece["x"], piece["z"]
        width = piece.get("width", 5.)
        kind = piece["kind"]
        if kind == "rail":
            along_depth = piece.get("axis") == "depth"
            for height in (.29, 1.13):
                dims = (.06, width, .065) if along_depth else (width, .06, .065)
                cube("Railing bar", x, z, height, dims, iron)
            for index in range(round(width / .25) + 1):
                step = -width / 2 + .25 * index
                px, pz = (x, z+step) if along_depth else (x+step, z)
                cube("Railing picket", px, pz, .72, (.045, .045, .89), iron)
        elif kind == "doorway":
            for side in (-1, 1):
                cube("Stair tower wall", x+side*(width+1.65)/4, z, 1.62, ((width-1.65)/2, .54, 3.24), slate)
                cube("Door jamb", x+side*.875, z-.30, 1.34, (.13, .10, 2.65), iron)
                for ratio in (.15, .55, .95):
                    offset = .92 + ratio * (width / 2 - 1.03)
                    cube("Tower pilaster", x+side*offset, z-.292, 1.61, (.10, .10, 3.21), (.42, .46, .48))
                for height in (.65, 1.43, 2.20, 2.98):
                    cube("Tower horizontal seam", x+side*(width+1.65)/4, z-.276, height,
                         ((width-1.86)/2, .012, .015), iron)
            cube("Stair tower lintel", x, z, 2.92, (width, .56, .68), slate)
            cube("Stairwell recess", x, z+.70, 1.23, (1.65, .16, 2.45), (.11, .15, .18))
            door = cube("Access door", x, z-.24, 1.25, (1.62, .08, 2.50), (.20, .25, .28))
            if opening := piece.get("opening"):
                if not piece.get("startsOpen"):
                    door.keyframe_insert("location", frame=1)
                    door.keyframe_insert("rotation_euler", frame=1)
                # Compensate for the mesh's central origin so the panel swings around its right edge.
                angle = math.radians(float(opening))
                door.location += right * (.81 * (1 - math.cos(angle))) - forward * (.81 * math.sin(angle))
                door.rotation_euler.z += angle
                if not piece.get("startsOpen"):
                    opened_at = max(2, round(frames * .65))
                    door.keyframe_insert("location", frame=opened_at)
                    door.keyframe_insert("rotation_euler", frame=opened_at)
        elif kind == "skyline":
            for row in range(3):
                for i in range(21):
                    bx = x + (i - 10) * 1.4 + (row % 2) * .54
                    bh = 1.5 + ((i * 7 + row * 3) % 11) * .37
                    cube("City mass", bx, z + row * 3 + (i % 3) * .9,
                         -3.0 + bh / 2, (1.02, 1.20, bh), (.25+row*.065, .32+row*.06, .40+row*.055))


def _build_scene(spec: dict) -> dict:
    steps = build_steps(spec)
    while True:
        try:
            next(steps)
        except StopIteration as done:
            return done.value


def build_steps(spec: dict):
    shot = spec.get("shot", {})
    subs = spec.get("subjects") or []
    fps = int(spec.get("fps", 24))
    res = spec.get("resolution") or {}
    rx, ry = int(res.get("width", 640)), int(res.get("height", 384))

    _setup(rx, ry, fps)
    form = str(spec.get("form") or "articulated")
    motion = spec.get("motion")
    tracks = {row["who"]: row for row in motion.get("tracks", [])} if motion else {}
    articulated = form == "articulated" or bool(motion)
    scene = bpy.context.scene
    if articulated:
        shading = scene.display.shading
        shading.color_type = "OBJECT"
        shading.show_shadows = True
        shading.show_cavity = True
        shading.cavity_type = "BOTH"
        if scene.world:
            scene.world.color = (.34, .41, .48)
            shading.background_type = "WORLD"
    frames = max(1, int(round(float(shot.get("duration_sec", 2.5)) * fps)))

    subject_h = max((float(s.get("height_cm") or 168) for s in subs), default=168.0) / 100.0

    aim_height = (motion or {}).get("aimHeight", spec.get("aimHeight"))
    cam_obj, dist, focus, azim = _camera(shot, subject_h, aim_height=aim_height)
    if (reference := spec.get("referencePath")) and Path(reference).is_file():
        image = bpy.data.images.load(reference, check_existing=True)
        if not image.packed_file:
            image.pack()
        background = cam_obj.data.background_images.new()
        background.image = image
        background.alpha = .45
        background.frame_method = "FIT"
        cam_obj.data.show_background_images = True

    # ---- 按"离相机 z、偏右 x"摆人 ----
    placement = spec.get("placement") or {}
    basis_yaw = math.radians(placement["azimuth_deg"]) if placement else azim
    basis_distance = placement["distance"] if placement else dist
    fwd = Vector((-math.sin(basis_yaw), math.cos(basis_yaw), 0.0))
    right = Vector((math.cos(basis_yaw), math.sin(basis_yaw), 0.0))
    camera_plane = -fwd * basis_distance

    def world(x, z, elevation=0):
        return camera_plane + fwd * z + right * x + Vector((0, 0, elevation))

    yield "摄影机就绪"
    placed = []
    strides = []
    for index, s in enumerate(subs):
        z = float(s.get("z") or basis_distance)
        x = float(s.get("x") or 0.0)
        h = float(s.get("height_cm") or 168) / 100.0
        elevation = float(s.get("elevation_m", 0.0))
        pos = world(x, z, elevation)
        name = str(s.get("who") or "A")
        track = tracks.get(name)
        if articulated:
            color = CHARACTER_COLORS[index % len(CHARACTER_COLORS)]
            heading = (track["heading"] if track else 180) + float(s.get("rotation_deg", 0))
            stride = None
            if track:
                color = track.get("color", color)
                stride = fwd * (track["endZ"] - z) + right * (track["endX"] - x)
                strides.append(stride)
            _articulated_subject(name, pos, h, color, math.radians(heading) + basis_yaw,
                                 track=track, stride=stride, frames=frames, fps=fps)
            yield f"角色走位 · {name}"
            placed.append({"who": name, "z": z, "x": x})
            continue
        # Build around the ground pivot, then transform every part around it.
        pivot = Vector((pos.x, pos.y, 0.0))
        parts = _subject(name, pivot, h, form=form)
        if "rotation_deg" in s:
            if form == "marker":
                bpy.ops.mesh.primitive_cube_add(size=1, location=(pos.x, pos.y - h * 0.09, h * 0.68))
                indicator = bpy.context.object
                indicator.name = f"{name}_facing"
                indicator.scale = (h * 0.1, h * 0.07, h * 0.04)
                parts.append(indicator)
            turn = math.radians(float(s["rotation_deg"])) + basis_yaw
            c, d = math.cos(turn), math.sin(turn)
            for part in parts:
                dx, dy = part.location.x - pos.x, part.location.y - pos.y
                part.location.x, part.location.y = pos.x + dx * c - dy * d, pos.y + dx * d + dy * c
                part.rotation_euler.z += turn
        for part in parts:
            part.location.z += elevation
        placed.append({"who": s.get("who"), "z": z, "x": x})

    # ---- 场景：地面 + 道具盒体 ----
    _ground(-.02 if placement else 0)
    if articulated:
        bpy.context.object.color = (.34, .38, .41, 1)
    if motion and (pieces := motion.get("setPieces")):
        _reconstruction_set(pieces, world, right, fwd, basis_yaw, frames)
    set_out = []
    for it in (spec.get("set") or []):
        try:
            sx = float(it.get("x") or 0.0)
            sz = float(it.get("z") or basis_distance)
            sw = float(it.get("w") or 0.5)
            sd = float(it.get("d") or 0.3)
            sh = float(it.get("h") or 1.0)
        except (TypeError, ValueError):
            continue
        pp = world(sx, sz, float(it.get("elevation_m") or 0))
        prop = _prop(str(it.get("label") or "prop"), pp, sw, sd, sh)
        prop[0]["lc_prop"] = len(set_out)
        prop[0].rotation_euler.z = math.radians(float(it.get("rotation_deg") or 0))
        if articulated:
            prop[0].color = (.35, .39, .42, 1)
        yield "布景 · " + str(it.get("label") or "道具")
        set_out.append({"label": it.get("label"), "x": sx, "z": sz,
                        "w": sw, "d": sd, "h": sh})

    if motion and motion.get("follow") and strides and frames > 1:
        cam_obj.keyframe_insert("location", frame=1)
        cam_obj.location += sum(strides[1:], strides[0]) * (.81 / len(strides))
        cam_obj.keyframe_insert("location", frame=frames)
    else:
        moving = [stride for stride in strides if stride.length > .05]
        follow_stride = sum(moving[1:], moving[0]) / len(moving) if moving else Vector((0, 0, 0))
        _move(cam_obj, shot, dist, focus, azim, frames, follow_stride)
    scene.frame_start = 1
    scene.frame_end = frames
    scene.frame_set(1)
    return {
        "frames": frames, "fps": fps, "durationSec": round(frames / fps, 3),
        "engine": "BLENDER_WORKBENCH", "resolution": [rx, ry],
        "cameraMovement": str(shot.get("camera_movement", "static")),
        "shotSize": str(shot.get("shot_size", "medium")),
        "form": form, "subjects": placed, "set": set_out,
        "distance": round(dist, 3),
    }


def _save_project(filepath: str, shots: list[dict]) -> None:
    window = bpy.context.window
    first_scene = window.scene
    for index, shot in enumerate(shots):
        scene = first_scene if index == 0 else bpy.data.scenes.new(shot["shotId"])
        scene.name = shot["shotId"]
        window.scene = scene
        _build_scene(shot)
        bpy.ops.object.select_all(action="DESELECT")
    window.scene = first_scene
    for area in window.screen.areas:
        if area.type == "VIEW_3D":
            area.spaces.active.region_3d.view_perspective = "CAMERA"
            if shots[0].get("form", "articulated") == "articulated" or shots[0].get("motion"):
                area.spaces.active.shading.color_type = "OBJECT"
                area.spaces.active.overlay.show_extras = False
    bpy.ops.wm.save_as_mainfile(filepath=filepath)


def main() -> None:
    spec = _load_spec()
    _clear()
    if "blendPath" in spec:
        _save_project(spec["blendPath"], spec["shots"])
        return
    if not spec.get("subjects") and not spec.get("set"):
        raise SystemExit("场景里没有人物或物件，无法渲染")

    info = _build_scene(spec)
    frames = info["frames"]
    out_dir = str(spec.get("outDir", "out"))
    gray_dir = os.path.join(out_dir, "gray")
    os.makedirs(gray_dir, exist_ok=True)
    for f in range(1, frames + 1):
        bpy.context.scene.frame_set(f)
        bpy.context.scene.render.filepath = os.path.join(
            gray_dir, f"f{f:05d}.png")
        bpy.ops.render.render(write_still=True)

    print("RENDER_DONE " + json.dumps({**info, "grayFrames": frames, "depthFrames": 0, "outDir": out_dir},
                                     ensure_ascii=False))


if __name__ == "__main__":
    main()
