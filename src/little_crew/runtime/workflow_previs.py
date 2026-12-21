"""Editable shot layouts and Blender previews for the white-model canvas role."""
from __future__ import annotations

import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Mapping

from little_crew.agent.previs_layout import SHOT_COVER, validate_layout
from little_crew.ir.shot_lexicon import CAMERA_MOVES
from little_crew.runtime.node_workflow_media import FRAME_ID, media_path, publish_media

_SHOT_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_CAMERA_FIELDS = {
    "lens_mm": (12, 300), "azimuth_deg": (-180, 180),
    "angle_deg": (-80, 80), "duration_sec": (0.1, 30),
}
_MOVES = {*CAMERA_MOVES, "dolly_in", "dolly_out"}


def _number(value: Any, low: float, high: float, field: str) -> float:
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise ValueError(f"{field} 须在 {low:g}–{high:g} 之间")
    return float(value)


def _props(items: Any) -> list[dict]:
    if not isinstance(items, list) or len(items) > 64 or not all(isinstance(item, dict) for item in items):
        raise ValueError("每镜最多可摆放 64 个场景物件")
    return [{
        "label": str(item.get("label") or "道具")[:80],
        "x": _number(item.get("x", 0), -60, 60, "道具左右位置"),
        "z": _number(item.get("z", 0), 0, 120, "道具进深"),
        **{key: _number(item.get(key, default), 0.01, 60, "道具尺寸")
           for key, default in (("w", 0.5), ("d", 0.3), ("h", 1))},
        **{key: _number(item[key], low, high, label) for key, low, high, label in (
            ("elevation_m", -20, 40, "道具高度"), ("rotation_deg", -180, 180, "道具朝向"),
        ) if key in item},
    } for item in items]


def edit_layout(source: Mapping[str, Any], edit: Mapping[str, Any]) -> dict:
    """Apply only the fields the canvas editor owns."""
    if not isinstance(edit, dict) or not set(edit) <= {"shot", "subjects", "set", "placement", "referenceImage"}:
        raise ValueError("白模编辑参数无效")
    shot = dict(source["shot"])
    patch = edit.get("shot", {})
    if not isinstance(patch, dict) or not set(patch) <= {*_CAMERA_FIELDS, "shot_size", "camera_movement"}:
        raise ValueError("机位参数无效")
    for field, value in patch.items():
        if field in _CAMERA_FIELDS:
            value = _number(value, *_CAMERA_FIELDS[field], field)
        elif not isinstance(value, str) or value not in (SHOT_COVER if field == "shot_size" else _MOVES):
            raise ValueError("景别或运镜无效")
        shot[field] = value
    subjects = source.get("subjects") or []
    if "subjects" in edit:
        if not isinstance(edit["subjects"], list) or len(edit["subjects"]) > 32:
            raise ValueError("每镜最多可摆放 32 个角色")
        subjects = []
        for actor in edit["subjects"]:
            if not isinstance(actor, dict) or not isinstance(actor.get("who"), str) or not actor["who"].strip() or len(actor["who"]) > 80:
                raise ValueError("角色须填写有效名称")
            subjects.append({
                "who": actor["who"].strip(), "x": _number(actor.get("x"), -60, 60, "左右位置"),
                "z": _number(actor.get("z"), 0, 120, "离机位距离"),
                "height_cm": _number(actor.get("height_cm"), 10, 400, "角色身高"),
                **{key: _number(actor[key], low, high, label) for key, low, high, label in (
                    ("elevation_m", -20, 40, "角色高度"), ("rotation_deg", -180, 180, "角色朝向"),
                ) if key in actor},
            })
    layout = {**source, "shot": shot, "subjects": subjects}
    shared_count = source.get("sharedObjectCount", 0)
    if "set" in edit:
        props = _props(edit["set"])
        layout["set"] = ([*source["set"][:shared_count], *props[shared_count:]][:64] if shared_count else props)
    if "placement" in edit and not shared_count:
        placement = edit["placement"]
        if not isinstance(placement, dict) or set(placement) != {"azimuth_deg", "distance"}:
            raise ValueError("场景基准无效")
        layout["placement"] = {
            "azimuth_deg": _number(placement["azimuth_deg"], -180, 180, "场景基准方位"),
            "distance": _number(placement["distance"], 0.01, 500, "场景基准距离"),
        }
    if "referenceImage" in edit:
        reference = edit["referenceImage"]
        if not isinstance(reference, str) or reference and (
                not reference.startswith("/v1/workflow-media/") or
                not FRAME_ID.fullmatch(reference.removeprefix("/v1/workflow-media/"))):
            raise ValueError("请选择当前工作台可用的场景参考图")
        layout["referenceImage"] = reference
    return {**layout, **validate_layout(layout).as_dict()}


def _canvas_layout(source: Any) -> dict:
    if not isinstance(source, dict) or not isinstance(source.get("shotId"), str) or not _SHOT_ID.fullmatch(source["shotId"]):
        raise ValueError("请选择有效的白模镜头")
    shot = source.get("shot")
    if not isinstance(shot, dict):
        raise ValueError("镜头缺少机位参数")
    camera = {key: shot[key] for key in (*_CAMERA_FIELDS, "shot_size", "camera_movement") if key in shot}
    if isinstance(camera.get("camera_movement"), str) and camera["camera_movement"] not in _MOVES:
        camera["camera_movement"] = "static"
    return edit_layout(
        {"shotId": source["shotId"], "shot": {}, "reason": str(source.get("reason") or "")[:1000],
         **({"motion": source["motion"]} if "motion" in source else {})},
        {"shot": camera, "subjects": source.get("subjects", []), "set": source.get("set") or [],
         **{key: source[key] for key in ("placement", "referenceImage") if key in source}},
    )


def scene_geometry(series_dir: Path, binding: Mapping[str, Any], layout: dict | None = None) -> dict | None:
    from little_crew.runtime.series_continuity import load_scene_geometry, save_scene_geometry

    if (not isinstance(binding, dict) or not isinstance(binding.get("id"), str)
            or not re.fullmatch(r"loc-[a-f0-9]{20}", binding["id"])
            or type(binding.get("version")) is not int or not 1 <= binding["version"] <= 999):
        raise ValueError("系列场景 ID 或版本无效")
    if layout is None:
        return load_scene_geometry(series_dir, binding)
    clean = _canvas_layout(layout)
    if not clean["set"]:
        raise ValueError("请先添加场景的固定物件")
    geometry = {"set": clean["set"], "placement": clean.get("placement") or {"azimuth_deg": 0, "distance": 5}}
    return save_scene_geometry(series_dir, binding, geometry)


def create_and_open_project(body: Mapping[str, Any], output_root: Path) -> dict:
    from little_crew.agent.blender_plugin import require_enabled
    from little_crew.runtime.previs import open_blender_project, save_blender_project
    from little_crew.runtime.previs_http import blender_ready

    raw_layouts = body.get("layouts")
    if not isinstance(raw_layouts, list) or not 1 <= len(raw_layouts) <= 128:
        raise ValueError("请选择 1–128 个白模镜头")
    layouts = [_canvas_layout(layout) for layout in raw_layouts]
    for layout in layouts:
        if reference := layout.get("referenceImage"):
            media_root = (output_root.parent / "_workflow_media").resolve()
            try:
                layout["referencePath"] = str(media_path(media_root, reference))
            except ValueError:
                pass  # Stale reference files should not block exporting the geometry.
    if len({layout["shotId"] for layout in layouts}) != len(layouts):
        raise ValueError("白模工程中的镜头编号须唯一")
    blender = require_enabled()
    if not blender_ready(blender):
        raise ValueError("请先在「设置 → 外置服务」中配置本机 Blender，然后从现有布局创建工程。")
    project = save_blender_project(layouts, blender=blender, output_root=output_root)
    try:
        open_blender_project(project, blender=blender)
    except OSError:
        return {"path": str(project), "opened": False}
    return {"path": str(project), "opened": True}


def render_preview(body: Mapping[str, Any], media_root: Path) -> dict:
    from little_crew.config import blender_endpoint
    from little_crew.agent.blender_plugin import require_enabled
    from little_crew.runtime.previs import render_layout

    layout = _canvas_layout(body.get("layout"))
    blockers = [i for i in layout.get("issues", []) if i.get("severity") == "blocker"]
    if blockers:
        message = blockers[0].get("message") or blockers[0].get("detail") or "白模布局未通过检查"
        raise ValueError(str(message))
    executable = require_enabled()
    media_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=media_root) as directory:
        result = render_layout(layout, blender="" if blender_endpoint() else executable, out_root=directory)
        if not result.get("ok"):
            raise ValueError(str(result.get("reason") or "Blender 白模渲染失败"))
        first, video = Path(result["first"]), Path(result["mp4"])
        if not all(path.is_file() and path.stat().st_size > 0 for path in (first, video)):
            raise ValueError("Blender 未同时返回首帧和视频")
        return {"shotId": layout["shotId"], "image": publish_media(media_root, first, ".png"),
                "video": publish_media(media_root, video, ".mp4"), "frames": result.get("frames", 0),
                "warnings": result.get("warnings") or []}
