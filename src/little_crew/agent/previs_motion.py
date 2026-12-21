"""Read and validate archived motion even when the Blender plugin is disabled."""
from __future__ import annotations

from typing import Any, Mapping, Sequence


class MotionValidator:
    _actions = {"stand", "walk", "run"}

    @classmethod
    def _pieces(cls, pieces: Sequence[Mapping[str, Any]]) -> list[dict]:
        if not isinstance(pieces, (tuple, list)) or len(pieces) > 24:
            raise ValueError("布景构件须为至多 24 项的列表")
        result = []
        for entry in pieces:
            if not isinstance(entry, Mapping):
                raise ValueError("布景构件须为对象")
            kind = entry["kind"]
            if kind not in {"rail", "doorway", "skyline"}:
                raise ValueError(f"不支持的布景构件 {kind!r}")
            x, z = cls._position([entry["x"], entry["z"]])
            item = {"kind": kind, "x": x, "z": z}
            if kind in {"rail", "doorway"}:
                item["width"] = cls._number(entry["width"], 2 if kind == "doorway" else .25, 40, "布景宽度")
            if kind == "rail":
                axis = entry.get("axis", "width")
                if axis not in {"width", "depth"}:
                    raise ValueError("栏杆方向无效")
                item["axis"] = axis
            if kind == "doorway":
                item["opening"] = cls._number(entry.get("opening", 0), 0, 130, "开门角度")
                item["startsOpen"] = bool(entry.get("startsOpen"))
            result.append(item)
        return result

    @staticmethod
    def _number(value: Any, low: float, high: float, label: str) -> float:
        number = float(value)
        if not low <= number <= high:
            raise ValueError(f"{label}须在 {low:g}–{high:g} 之间")
        return number

    @staticmethod
    def _position(value: Sequence[float]) -> tuple[float, float]:
        if not isinstance(value, (list, tuple)) or len(value) != 2:
            raise ValueError("人物位置须为一对坐标")
        x, z = map(float, value)
        if not -60 <= x <= 60 or not 0.1 <= z <= 120:
            raise ValueError("人物走位超出白模坐标范围")
        return x, z

    @classmethod
    def normalize_motion(cls, motion: Any, subjects: Sequence[Mapping[str, Any]]) -> dict:
        """Validate motion from a saved or edited layout before sending it to Blender."""
        if not isinstance(motion, Mapping):
            raise ValueError("白模动作参数须为对象")
        tracks = motion.get("tracks", [])
        if not isinstance(tracks, list) or len(tracks) > 32:
            raise ValueError("每镜最多支持 32 条角色动作轨迹")
        names = {subject["who"] for subject in subjects}
        result: dict[str, Any] = {"tracks": [], "follow": bool(motion.get("follow"))}
        seen = set()
        try:
            for track in tracks:
                if not isinstance(track, Mapping) or not isinstance(track.get("who"), str):
                    raise ValueError("角色动作轨迹须填写角色名")
                who = track["who"]
                if who not in names:
                    continue
                action, reach = track.get("action", "stand"), track.get("reach")
                if action not in cls._actions or reach not in {None, "left", "right"} or who in seen:
                    raise ValueError(f"{who} 的动作、伸手方向或轨迹数量无效")
                end_x, end_z = cls._position([track["endX"], track["endZ"]])
                normalized = {"who": who, "action": action, "reach": reach, "endX": end_x, "endZ": end_z,
                              "heading": cls._number(track.get("heading", 180), -360, 360, "角色朝向"),
                              "turn": cls._number(track.get("turn", 0), -180, 180, "角色转幅"),
                              "delay": cls._number(track.get("delay", 0), 0, 30, "走位延迟")}
                if "color" in track:
                    color = track["color"]
                    if not isinstance(color, (tuple, list)) or len(color) != 3:
                        raise ValueError("角色颜色须提供三个通道")
                    normalized["color"] = [cls._number(channel, 0, 1, "角色颜色") for channel in color]
                seen.add(who)
                result["tracks"].append(normalized)
            result["setPieces"] = cls._pieces(motion.get("setPieces", []))
            if "aimHeight" in motion:
                result["aimHeight"] = cls._number(motion["aimHeight"], .2, 5, "机位瞄准高度")
        except (KeyError, TypeError) as exc:
            raise ValueError("白模动作或布景参数无效") from exc
        return result
