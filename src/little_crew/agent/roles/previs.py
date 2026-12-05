"""**预演师**（LLM）：从分镜判断每镜的空间布局，供 Blender 出白模。

## 它到底决定什么

| 参数 | 谁定 |
|---|---|
| `shot_size` / `duration_sec` / `camera_movement` | **分镜师**（已有），这里只搬 |
| `lens_mm` | **查表**（景别→镜头，摄影常识，不需要判断） |
| **`azimuth_deg` / `angle_deg`** | **本职位判断** —— 在哪一侧、多高 |
| **`subjects` 的 `x` / `z`** | **本职位判断** —— 谁在左、谁更近 |
| **`reason`** | **本职位必须给** —— 一句可被人反驳的空间理由 |

**它不重新决定景别与运镜** —— 那是分镜师的活。

## 为什么必须带 `reason`

> **可反驳的判断才是判断**，不可反驳的只是一串数字。

评审能说「不对，这场该从窗外拍」—— 这才叫有人对空间负责。
没有 `reason`，它只是个参数翻译器，而翻译器不值得占用一个职位。

## 失败回环

```
生成 → 校验 ─KEEP→ 收
             ├RETRY→ 把每条 fix 塞回提示词，重试 **1 次**
             └ESCALATE→ 直接上报（缺参数这类问题重试也没用）
```

**重试一次而不是三次**：校验器的 `fix` 很具体，一次改不动通常说明
模型没理解空间关系，再问三次也是浪费。
"""
from __future__ import annotations

import math
from typing import Any, Callable, Mapping, Sequence

from little_crew.agent.llm import LLMError, LlmClient
from little_crew.agent.protocol import Budget, CallEnvelope, CallResult
from little_crew.agent.previs_layout import (
    SHOT_COVER,
    Verdict,
    validate_layout,
)
from little_crew.agent.crew_spec import AgentSpec, Department, ExecutionKind, Stage
from little_crew.agent.shot_direction import PREVIS_RULES

__all__ = [
    "LENS_BY_SIZE",
    "PrevisAgentLlm",
    "normalize_layout",
]

#: 景别 → 镜头焦距（mm）。**摄影常识，查表即可**，不让模型猜。
LENS_BY_SIZE: dict[str, int] = {
    "extreme_wide": 18, "wide": 24, "full": 28, "medium_full": 35,
    "medium": 50, "medium_close": 65, "close": 85, "extreme_close": 100,
}

_SYSTEM = (
    "你是一位预演师，负责把分镜的**空间关系**定下来，供白模渲染。"
    "景别、运镜、时长已由分镜师决定，你**不改它们**。"
    "你决定的是：机位从哪个方位、多高看过去，人物站在画面的左右与远近。"
)


class PrevisAgentLlm:
    """把 `previs` 实现为真实 LLM 职位。"""

    agent_id = "previs"
    capability = "previs.layouts"
    produces_key = "previs.layouts"
    consumes_key = "shot.list"

    def __init__(self, *, client: LlmClient | None = None,
                 aspect: float = 640 / 384,
                 max_retry: int = 1,
                 temperature: float = 1.0,
                 on_shot: Callable[[dict, int, int], None] | None = None) -> None:
        self.client = client or LlmClient("deepseek-flash")
        self.aspect = aspect
        self.max_retry = max_retry
        self.temperature = temperature
        self.on_shot = on_shot
        #: 上一轮的校验记录（测试与证据用）
        self.last_checks: list[dict[str, Any]] = []

    # ---- 提示词 --------------------------------------------------------

    def _render(self, shot: Mapping[str, Any], *,
                fixes: Sequence[str] = ()) -> tuple[str, str]:
        size = str(shot.get("shot_size") or shot.get("shotSize") or "medium")
        lens = LENS_BY_SIZE.get(size, 50)
        cast = "、".join(str(c) for c in (shot.get("characters") or ())) or "（未标）"
        desc = str(shot.get("action") or shot.get("description") or "")[:200]
        prompt = (
            f"## 镜头\n"
            f"  shotId: {shot.get('shot_id') or shot.get('shotId')}\n"
            f"  景别: {size}（焦距已定 **{lens}mm**，不要改）\n"
            f"  运镜: {shot.get('camera_movement') or shot.get('cameraMovement')}\n"
            f"  时长: {shot.get('duration_sec') or shot.get('durationSec')} 秒\n"
            f"  出场人物: {cast}\n"
            f"  动作/描述: {desc or '（无）'}\n\n"
            "## 任务\n决定机位方位与人物站位，供白模渲染。\n\n"
            "严格输出 JSON：\n"
            '{"azimuth_deg": 数字,   // 0=正面, 90=侧面, 负数=偏左\n'
            ' "angle_deg": 数字,     // 0=平视, 正=俯拍, 负=仰拍\n'
            ' "subjects": [{"who": "名字", "x": 数字, "z": 数字, "height_cm": 数字}],\n'
            ' "set": [{"label": "门", "x": 数字, "z": 数字, "w": 宽, "d": 进深, "h": 高}],\n'
            ' "reason": "一句话说明为什么这样摆"}\n\n'
            "坐标约定（都用米）：\n"
            "  · `x`：左右偏移，0 = 画面正中，正数偏右\n"
            "  · `z`：**离相机多远** —— 主体应接近该景别的主体距离\n"
            "  · `height_cm`：身高（厘米，唯一用厘米的字段）\n"
            "  · `set` 的 `w`/`d`/`h`：宽/进深/高 —— "
            "门约 0.9×0.1×2.0，桌约 1.2×0.7×0.75，窗约 1.2×0.05×1.2\n\n"
            "规则：\n"
            "  · **必须给 `reason`**，且要具体到能被反驳："
            "写「机位在桌侧偏左朝窗，留出窗的空间」而不是「构图好看」\n"
            "  · `subjects` 要覆盖**这一镜出场的人物**\n"
            "  · 白模用关节人偶。同一进深的并排站位通常留约 0.68 米的中心间距，"
            "镜头空间不足时可错开进深，仍按剧情安排有意的接触或遮挡。\n"
            "  · `set` 只放**剧本里真的出现的空间物件**（门/窗/桌/床/树/墙），"
            "**不要凭空添家具**；没有就留空数组\n"
            "  · **不要改景别、不要改运镜、不要改时长**"
        )
        if start_state := (shot.get("direction") or {}).get("startState"):
            prompt += f"\n\n已确定的镜头起始状态：{start_state}"
        if fixes:
            prompt += ("\n## ⚠️ 上一次没通过校验，必须修正\n"
                       + "\n".join(f"  - {f}" for f in fixes) + "\n")
        return prompt, _SYSTEM + "\n\n" + PREVIS_RULES

    # ---- 调用 ----------------------------------------------------------

    def _one(self, shot: Mapping[str, Any]) -> dict[str, Any]:
        """跑一镜：生成 → 校验 →（RETRY 时）带 fix 重试一次。"""
        fixes: list[str] = []
        last: dict[str, Any] = {}
        for attempt in range(self.max_retry + 1):
            prompt, system = self._render(shot, fixes=fixes)
            try:
                data = self.client.chat_json(prompt, system=system,
                                             what="空间布局")
            except LLMError as e:
                return {"shotId": shot.get("shot_id") or shot.get("shotId"),
                        "verdict": Verdict.ESCALATE.value,
                        "error": f"{e.kind}: {e}"[:200],
                        "attempts": attempt + 1}
            except Exception as e:                            # noqa: BLE001
                return {"shotId": shot.get("shot_id") or shot.get("shotId"),
                        "verdict": Verdict.ESCALATE.value,
                        "error": f"{type(e).__name__}: {e}"[:200],
                        "attempts": attempt + 1}

            layout = normalize_layout(shot, data)
            chk = validate_layout(layout, aspect=self.aspect)
            last = {"shotId": layout["shotId"], "verdict": chk.verdict.value,
                    "layout": layout, "issues": [i.as_dict() for i in chk.issues],
                    "attempts": attempt + 1}
            if chk.verdict is Verdict.KEEP:
                return last
            if chk.verdict is Verdict.ESCALATE:
                # 缺参数这类问题重试也没用
                return last
            # RETRY：把 fix 塞回提示词再来一次
            fixes = [f"{i.detail} → {i.fix}" for i in chk.issues
                     if i.severity == "major" and i.fix]
            if not fixes:
                return last
        return last

    def __call__(self, *, envelope: CallEnvelope,
                 runtime: Any = None) -> CallResult:
        payload = dict(envelope.payload or {})
        art = payload.get(self.consumes_key)
        if art is None:
            return CallResult.fail(
                "F-INPUT", f"previs 需要 payload[{self.consumes_key!r}]")
        shots = list(getattr(art, "shots", None) or art or ())
        if not shots:
            return CallResult.fail("F-INPUT", "镜头表为空 —— 无法预演")
        self.last_checks = []
        out: list[dict[str, Any]] = []
        for index, s in enumerate(shots, 1):
            d = s.as_dict() if hasattr(s, "as_dict") else dict(s or {})
            got = self._one(d)
            self.last_checks.append(got)
            out.append(got)
            if self.on_shot:
                self.on_shot(got, index, len(shots))
        kept = sum(1 for x in out if x.get("verdict") == Verdict.KEEP.value)
        # **全都没过**要显式失败 —— 不能交一堆"有问题的布局"当成成功
        if kept == 0:
            return CallResult.fail(
                "F-PREVIS-EMPTY",
                f"{len(out)} 镜的布局全部未通过校验 —— 不产出可用布局")
        return CallResult.success({self.produces_key: out})


def normalize_layout(shot: Mapping[str, Any],
                     data: Mapping[str, Any]) -> dict[str, Any]:
    """把模型输出拼成校验器要的形状。

    **景别/运镜/时长从分镜搬，不从模型拿** —— 那是分镜师的职权；
    `lens_mm` 按景别查表，不让模型猜。
    """
    size = str(shot.get("shot_size") or shot.get("shotSize") or "medium")
    subs: list[dict[str, Any]] = []
    for s in (data.get("subjects") or ()):
        if not isinstance(s, Mapping):
            continue
        actor = {"who": str(s.get("who") or "")[:40], "x": _f(s.get("x"), 0.0),
                 "z": _f(s.get("z"), 0.0), "height_cm": _f(s.get("height_cm"), 168.0)}
        for key, low, high in (("rotation_deg", -180, 180), ("elevation_m", -20, 40)):
            number = _f(s.get(key), math.nan)
            if low <= number <= high:
                actor[key] = number
        subs.append(actor)
    return {
        "shotId": str(shot.get("shot_id") or shot.get("shotId") or ""),
        "shot": {
            "shot_size": size,
            "lens_mm": float(LENS_BY_SIZE.get(size, 50)),
            "azimuth_deg": _f(data.get("azimuth_deg"), 0.0),
            "angle_deg": _f(data.get("angle_deg"), 0.0),
            "duration_sec": _f(shot.get("duration_sec")
                               or shot.get("durationSec"), 3.0),
            "camera_movement": str(shot.get("camera_movement")
                                   or shot.get("cameraMovement") or "static"),
        },
        "subjects": subs,
        # **场景道具**：与 subjects 共用同一套坐标（x 左右 / z 离相机多远）。
        # 地面由渲染器无条件画，这里只放剧本里的空间物件。
        "set": _set_of(data),
        "reason": str(data.get("reason") or "")[:200],
    }


def _set_of(data: Mapping[str, Any]) -> list[dict[str, Any]]:
    """规整场景道具。**尺寸必须为正** —— 宽/高为 0 的盒子在画面里不存在，
    留着只会让"人站在门里"这种判断失效。"""
    out: list[dict[str, Any]] = []
    for it in (data.get("set") or ()):
        if not isinstance(it, Mapping):
            continue
        label = str(it.get("label") or "").strip()
        if not label:
            continue
        w = _f(it.get("w"), 0.0)
        d = _f(it.get("d"), 0.0)
        h = _f(it.get("h"), 0.0)
        if w <= 0 or d <= 0 or h <= 0:
            continue
        out.append({"label": label[:20], "x": _f(it.get("x"), 0.0),
                    "z": _f(it.get("z"), 0.0),
                    "w": round(w, 3), "d": round(d, 3), "h": round(h, 3)})
    return out


def _f(v: Any, default: float) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


class PrevisReconstructionAgent:
    """Convert time-stamped screen observations into an editable previs layout."""

    _actions = {"stand", "walk", "run"}
    _colors = ((0.09, 0.28, 0.65), (0.66, 0.13, 0.10), (0.21, 0.46, 0.29),
               (0.34, 0.40, 0.47), (0.39, 0.43, 0.48))

    def __call__(self, *, envelope: CallEnvelope, runtime: Any = None) -> CallResult:
        payload = envelope.payload or {}
        shot_list = payload.get("shot.list")
        observations = payload.get("previs.observations")
        if not isinstance(observations, Mapping) or not getattr(shot_list, "shots", None):
            return CallResult.fail("F-INPUT", "重构需要镜头表和按镜号标记的观察记录")
        colors: dict[str, tuple[float, float, float]] = {}
        try:
            layouts = [self._layout(shot.as_dict(), observations[shot.shot_id], colors) for shot in shot_list.shots]
        except (KeyError, TypeError, ValueError) as exc:
            return CallResult.fail("F-PREVIS-OBSERVATIONS", f"白模观察记录无效：{exc}")
        return CallResult.success({"previs.layouts": layouts})

    @classmethod
    def _layout(cls, shot: Mapping[str, Any], observed: Mapping[str, Any],
                colors: dict[str, tuple[float, float, float]]) -> dict:
        if not isinstance(observed, Mapping):
            raise ValueError("每镜须提供一份观察记录")
        actors = observed["actors"]
        if not isinstance(actors, Mapping):
            raise ValueError("人物记录须按角色名组织")
        duration = float(shot["durationSec"])
        subjects, tracks = [], []
        for name in shot["characters"]:
            actor = actors[name]
            if not isinstance(actor, Mapping):
                raise ValueError(f"{name} 的走位记录无效")
            x, z = cls._position(actor["start"])
            end_x, end_z = cls._position(actor.get("end", actor["start"]))
            action = actor.get("action", "stand")
            if action not in cls._actions:
                raise ValueError(f"未知动作 {action!r}")
            reach = actor.get("reach")
            if reach not in {None, "left", "right"}:
                raise ValueError("伸手方向无效")
            colors.setdefault(name, cls._colors[len(colors) % len(cls._colors)])
            # A body facing the camera points along negative depth by default.
            heading = math.degrees(math.atan2(x - end_x, end_z - z)) if (x, z) != (end_x, end_z) else 180
            height = cls._number(actor.get("height", 168), 50, 260, "角色身高")
            subjects.append({"who": name, "x": x, "z": z, "height_cm": height})
            tracks.append({"who": name, "endX": end_x, "endZ": end_z, "action": action,
                           "heading": cls._number(actor.get("heading", heading), -360, 360, "角色朝向"),
                           "turn": cls._number(actor.get("turn", 0), -180, 180, "角色转幅"),
                           "delay": cls._number(actor.get("delay", 0), 0, duration * 0.9, "走位延迟"),
                           "reach": reach, "color": list(colors[name])})
        layout = normalize_layout(shot, {**observed, "subjects": subjects,
                                         "azimuth_deg": cls._number(observed.get("azimuth_deg", 0), -180, 180, "机位方位"),
                                         "angle_deg": cls._number(observed.get("angle_deg", 0), -80, 80, "机位俯仰"),
        })
        layout["motion"] = {"tracks": tracks, "follow": bool(observed.get("follow")),
                            "setPieces": cls._pieces(observed.get("setPieces", []))}
        if "aimHeight" in observed:
            layout["motion"]["aimHeight"] = cls._number(observed["aimHeight"], .2, 5, "机位瞄准高度")
        return layout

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


SPEC = AgentSpec(
    agent_id="previs",
    crew_title="白模预演师",
    crew_title_en="Previs Artist",
    department=Department.CAMERA,
    stage=Stage.SCRIPT,
    execution=ExecutionKind.TEXT_LLM,
    capabilities=("previs.layouts",),
    produces=("previs.layouts",),
    requires=("shot.list", "script.final"),
)

IMPLEMENTATIONS = {"llm": PrevisAgentLlm, "reconstruct": PrevisReconstructionAgent}
