"""Editable shot layouts and Blender previews for the white-model canvas role."""
from __future__ import annotations

import math
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Mapping

from little_crew.agent.previs_layout import SHOT_COVER, validate_layout
from little_crew.runtime.node_workflow_media import publish_media

_SHOT_ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
_CAMERA_FIELDS = {
    "lens_mm": (12, 300), "azimuth_deg": (-180, 180),
    "angle_deg": (-80, 80), "duration_sec": (0.1, 30),
}
_MOVES = {"static", "dolly_in", "push_in", "dolly_out", "truck_left", "truck_right"}


def _number(value: Any, low: float, high: float, field: str) -> float:
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise ValueError(f"{field} 须在 {low:g}–{high:g} 之间")
    return float(value)


def edit_layout(source: Mapping[str, Any], edit: Mapping[str, Any]) -> dict:
    """Apply only the fields the canvas editor owns."""
    if not isinstance(edit, dict) or not set(edit) <= {"shot", "subjects"}:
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
    return {**layout, **validate_layout(layout).as_dict()}


def render_preview(body: Mapping[str, Any], media_root: Path) -> dict:
    from little_crew.config import blender_endpoint, blender_executable
    from little_crew.runtime.previs import render_layout

    source = body.get("layout")
    if not isinstance(source, dict) or not isinstance(source.get("shotId"), str) or not _SHOT_ID.fullmatch(source["shotId"]):
        raise ValueError("请选择有效的白模镜头")
    shot = source.get("shot")
    if not isinstance(shot, dict):
        raise ValueError("镜头缺少机位参数")
    props = source.get("set") or []
    if not isinstance(props, list) or len(props) > 64 or not all(isinstance(item, dict) for item in props):
        raise ValueError("白模道具布局无效")
    clean_props = [{
        "label": str(item.get("label") or "道具")[:80],
        "x": _number(item.get("x", 0), -60, 60, "道具左右位置"),
        "z": _number(item.get("z", 0), 0, 120, "道具离机位距离"),
        **{key: _number(item.get(key, default), 0.01, 60, "道具尺寸")
           for key, default in (("w", 0.5), ("d", 0.3), ("h", 1))},
    } for item in props]
    camera = {key: shot[key] for key in (*_CAMERA_FIELDS, "shot_size", "camera_movement") if key in shot}
    if isinstance(camera.get("camera_movement"), str) and camera["camera_movement"] not in _MOVES:
        camera["camera_movement"] = "static"
    layout = edit_layout(
        {"shotId": source["shotId"], "shot": {}, "reason": str(source.get("reason") or "")[:1000],
         "set": clean_props},
        {"shot": camera, "subjects": source.get("subjects", [])},
    )
    blockers = [i for i in layout.get("issues", []) if i.get("severity") == "blocker"]
    if blockers:
        message = blockers[0].get("message") or blockers[0].get("detail") or "白模布局未通过检查"
        raise ValueError(str(message))
    if not blender_endpoint() and not blender_executable():
        raise ValueError("请先在设置的外置服务中配置 Blender 白模连接")
    media_root.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=media_root) as directory:
        result = render_layout(layout, blender="", out_root=directory)
        if not result.get("ok"):
            raise ValueError(str(result.get("reason") or "Blender 白模渲染失败"))
        first, video = Path(result["first"]), Path(result["mp4"])
        if not all(path.is_file() and path.stat().st_size > 0 for path in (first, video)):
            raise ValueError("Blender 未同时返回首帧和视频")
        return {"shotId": layout["shotId"], "image": publish_media(media_root, first, ".png"),
                "video": publish_media(media_root, video, ".mp4"), "frames": result.get("frames", 0),
                "warnings": result.get("warnings") or []}
