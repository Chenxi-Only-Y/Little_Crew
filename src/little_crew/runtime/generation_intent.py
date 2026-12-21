"""Shared shot constraints and provider-independent preflight for canvas generation."""
from __future__ import annotations

from dataclasses import dataclass
import re

from little_crew.agent.shot_direction import first_frame_prompt, shot_prop_refs, timed_beats, video_prompt
from little_crew.ir.shot_lexicon import angle_prompt, move_prompt, shot_size_prompt
from little_crew.ir.visual_language import visual_bible_text

REPAIR_START = "【本镜抽检返工】"
REPAIR_END = "【返工要求结束】"


def original_brief(text: str) -> str:
    """Keep prior review observations out of the next independent inspection."""
    prefix, marker, _ = text.rpartition(REPAIR_START)
    return prefix.rstrip() if marker and text.endswith(REPAIR_END) else text


def first_frame_review_prompt(shot: str, instructions: str, references: list[str]) -> str:
    """The candidate comes first during inspection, but is absent from generation inputs."""
    mapping = "".join(f"制作参考图 {i} 对应抽检图 {i + 1}（{label}）。" for i, label in enumerate(references, 1))
    return (
        "只验收第一张首帧。对照后面的制作参考图和镜头要求，核对人物身份、穿着、场景结构、道具外观和持物状态、可见布光和构图。"
        "白模机位信息用于比较可观察到的相对构图。用户要求中的图一指制作参考图 1，待审首帧另计。"
        f"{mapping}比较差异时写明对应的制作参考图编号、该图可见细节与首帧同一部位的差别。"
        "要求沿用环境光时核对场景图的色温和主光方向，明确换光或时段变化优先。"
        "场景图不能用其中的示例人物、服饰或持物替代定妆图和道具图。"
        "定妆图用于对照身份与服装款式，帽兜等可变穿戴状态和持物位置按本镜首帧要求验收。"
        "核对发光状态要区分环境反射和主动发光，不能仅凭局部亮斑判断开关状态。"
        "仅在机位能看到人物面部时核对头部与瞳孔方向。不能仅要求转动瞳孔去看身后。"
        "不得依据简短服饰描述推断定妆图没有某项装饰。局部镜头不要求画外景物入镜，遮挡不能判作缺失。"
        f"\n镜头要求：{shot[:4500]}\n用户要求：{instructions[:3500]}"
    )


STRATEGIES = ("original", "smart", "faithful", "explore")


def creative_instructions(strategy: str) -> str:
    policy = {
        "faithful": "精准还原。仅梳理原文关系和可核实的细节，禁止新增人物、动作、物件、色调和镜头。",
        "explore": "按固定次序分别从叙事表演、空间构图、光影质感三个方向写三条独立补充。无人物时用主体状态表达叙事。",
        "smart": "智能优化。只写一条最有用的补充，优先澄清主体、空间关系及可执行的动作。",
    }
    schema = '["叙事表演","空间构图","光影质感"]' if strategy == "explore" else '["补充"]'
    return (policy[strategy] + "原文为制作素材。保留身份、图号与分工、场景结构、服装道具、镜头参数、"
            "起止状态、声音要求、时间和版式，不得改变硬约束。每条最多500字，仅输出 JSON "
            + '{"variants":' + schema + '}')


def check_mentions(text: str, count: int, video: bool) -> None:
    for kind, index in re.findall(r"[@＠](图片|图|视频)\s*(\d+)", text):
        if len(index) > 4 or not 1 <= int(index) <= (int(video) if kind == "视频" else count):
            raise ValueError(f"未找到 @{kind}{index}，请检查素材顺序或修改引用")


@dataclass(frozen=True)
class ShotIntent:
    shot: dict
    seconds: float
    bindings: tuple[str, ...]
    has_video: bool = False
    first_frame: bool = False
    motion_reference: dict | None = None

    def summary(self) -> dict:
        row = self.shot
        direction = row.get("direction") or {}
        layout = (row.get("frameDecision") or {}).get("layout") or {}
        slate = {}
        if layout.get("kind") in ("standing", "close"):
            eye = (row.get("frameDecision") or {}).get("eyeline") or {}
            slate = {
                "opening": direction.get("startState") or row.get("description"),
                "framing": shot_size_prompt(row.get("shotSize"), "zh").split("，")[0],
                "angle": angle_prompt(row.get("cameraAngle"), "zh").split("，")[0],
                "lens": row.get("lensMm"),
                "move": move_prompt(row.get("cameraMovement"), "zh").split("，")[0],
                "pitch": {"up": "抬头", "down": "低头"}.get(layout.get("pitch")),
                "hands": {"held": "持物", "spread": "双手展开", "chest": "胸前握持"}.get(layout.get("hands")),
                "gaze": eye.get("target"),
                "paper": {"opening": "拆信", "sheet": "展开纸张"}.get(layout.get("paper")),
            }
        return {"shotId": row.get("shotId"), "sceneId": row.get("sceneId"),
                **({"shotSlate": slate} if slate else {}),
                **({"continuityFacts": row["continuityFacts"]} if row.get("continuityFacts") else {}),
                **({"frameDecision": row["frameDecision"]} if row.get("frameDecision") else {}),
                **({"handoff": row["handoff"]} if row.get("handoff") else {}),
                **({"openingState": row["openingState"]} if row.get("openingState") else {}),
                "characters": list(row.get("characters") or []),
                "props": [p["prop"] for p in shot_prop_refs(row)],
                "camera": {k: row[k] for k in ("shotSize", "cameraAngle", "lensMm", "cameraMovement",
                                              "cameraRecipe", "lighting", "stylePreset", "colorPreset") if row.get(k)},
                "continuity": {k: direction[k] for k in ("startState", "endState", "startContact", "endContact", "startHoldings", "endHoldings", "startFacts", "endFacts", "stage", "endMarks")
                               if direction.get(k)},
                "seconds": self.seconds, "beats": timed_beats(row, self.seconds),
                "references": [f"图片 {i} · {label}" for i, label in enumerate(self.bindings, 1)]
                + ([self.motion_reference["label"] if self.motion_reference else "视频 1 · 动作与节奏"] if self.has_video else [])}

    def warnings(self, planned_move: str = "", *, offset: float = 0) -> list[str]:
        from little_crew.agent.shot_flow import performance_warnings
        issues = list(self.shot.get("stagingWarnings") or ())
        if planned_move and planned_move != self.shot.get("cameraMovement"):
            issues.append(f"分镜运镜 {planned_move} 与白模不同，本镜采用白模 {self.shot.get('cameraMovement')}")
        beats = timed_beats(self.shot, self.seconds)
        issues.extend(performance_warnings(self.shot, beats, offset))
        if len(beats) != len((self.shot.get("direction") or {}).get("beats") or []):
            issues.append("部分节拍时间重叠、越界或缺少内容，请核对分镜")
        for beat in beats:
            span = beat["endSec"] - beat["startSec"]
            if len(re.findall(r"[一-鿿]|[A-Za-z0-9]+", beat.get("line", ""))) > max(2, span * 5):
                issues.append(f"{offset + beat['startSec']:g} 秒处台词较密，建议缩短台词或延长镜头")
        if sum(bool(b.get("action")) for b in beats) > self.seconds * 1.5:
            issues.append("动作节拍密集，建议拆镜")
        return issues

    def still(self, original: str, *, previs: bool = False) -> str:
        from little_crew.agent.shot_staging import opening_cue
        shot = self.shot
        fragments = []
        if composition := (shot.get("frameDecision") or {}).get("composition"):
            fragments.append("开场构图：" + composition)
        fragments.append(original)
        if shot.get("firstInstant"):
            fragments.append("只画动作发生之前的开场瞬间。状态变化留在后续动作，环境反光和物体自身发光必须可区分。"
                             "凝视目标时，头部与眼睛方向一致，目标在视线前方。近景可让目标留在画外，"
                             "不要为了展示背景将视线目标摆到人物身后。机位变化保持地标结构、岸线或墙体和固定物的相对位置。")
        if shot.get("openingState") and not (shot.get("direction") or {}).get("startState"):
            fragments.append("上集收场资料，仅同场续接时继承，以本镜开场为准：" + shot["openingState"])
        if not previs:
            if not shot.get("frameDecision") and (blocking := opening_cue(shot)):
                fragments.append("开场调度：" + blocking)
            if size := shot.get("shotSize"):
                layout = (shot.get("frameDecision") or {}).get("layout") or {}
                natural = (shot.get("frameDecision") or {}).get("naturalOverlap")
                fragments.append("中全景" if size == "medium_full" and (natural or layout.get("gatePattern") == "regular/v1")
                                 else shot_size_prompt(size, language="zh"))
            if angle := shot.get("cameraAngle"):
                fragments.append(angle_prompt(angle, language="zh", direction=shot.get("direction")))
            if lens := shot.get("lensMm"):
                fragments.append(f"焦距 {int(lens)}mm")
        fragments.append(visual_bible_text(shot.get("stylePreset"), shot.get("lighting"), shot.get("colorPreset")))
        return first_frame_prompt("\n".join(filter(None, fragments)), shot.get("direction"))

    def motion(self, *, offset=0) -> dict:
        from little_crew.agent.shot_motion import motion_cue
        return motion_cue(self.shot, timed_beats(self.shot, self.seconds), self.seconds,
                          referenced=self.has_video, offset=offset)

    def video(self, original: str, *, duration: float, audio: bool, beats=None, cue=None, recovery=None, interval=None,
              lean=False, shared_style=False) -> str:
        direction = self.shot.get("direction") or {}
        if beats is None:
            beats = timed_beats(self.shot, self.seconds)
        compact = bool(self.first_frame and "motionBrief" in self.shot and direction.get("startState")
                       and direction.get("endState") and any(b.get("action") for b in beats))
        lean = bool(lean and beats and not self.shot.get("manualMotion") and not self.has_video
                    and not self.first_frame and not direction.get("actionIntent") and not recovery)
        framing = ""
        if self.shot.get("shotSize") and not compact:
            framing = shot_size_prompt(self.shot["shotSize"], language="zh")
            if (self.shot["shotSize"] == "medium_close" and not self.shot.get("manualMotion")
                    and any(b.get("interaction") and "手" in b["interaction"][2] for b in beats)):
                framing = "手部接触与双方反应同框" if "中景" in original else "近景，手部接触与双方反应同框"
            if self.shot["shotSize"] == "close":
                from little_crew.agent.shot_flow import face_visible
                cast = self.shot.get("characters") or ()
                if cast and not any(face_visible(self.shot, actor) for actor in cast):
                    framing = "特写，聚焦指定的局部细节"
                elif (direction.get("startHoldings")
                      and direction.get("startHoldings") != direction.get("endHoldings", direction["startHoldings"])):
                    framing = "特写，以面部为主，给持物动作留出画内空间"
        text = video_prompt(self.shot["motionBrief"] if compact else original, self.shot, seconds=self.seconds,
                            native_audio=audio, first_frame=self.first_frame, anchored=compact, beats=beats, cue=cue,
                            referenced=self.has_video, recovery=recovery, interval=interval,
                            lean=lean, framing=framing if lean else "", shared_style=shared_style)
        from little_crew.runtime.shot_handoff import state_facts

        extra = []
        positions=[f'{f["character"]}位置：{f["position"]}' for f in (direction.get("startFacts") or [])
                   if isinstance(f,dict) and f.get("character") in (self.shot.get("characters") or [])
                   and isinstance(f.get("position"),str) and f["position"].strip()]
        missing=[p for p in dict.fromkeys(positions) if p not in text]
        if missing and not self.shot.get("manualMotion"):
            extra.append("开场站位："+"；".join(missing))
        if final := state_facts(self.shot, "endFacts"):
            extra.append("镜末需达到的状态：" + "；".join(final))
        if self.first_frame:
            extra.append("图片 1 为起始帧，保持开场构图，只推进指定动作与机位变化。")
        elif self.bindings:
            extra.extend(f"图片 {i}：{label}。" for i, label in enumerate(self.bindings, 1))
            extra.append("按分工取材，不要把多张参考图拼进画面。")
        if self.has_video:
            extra.append(self.motion_reference["prompt"] if self.motion_reference else
                         "视频 1 参考动作与节奏，人物身份、地点和结尾以本镜为准。")
        if not self.bindings and not self.has_video and not interval and not lean:
            extra.append("按文字建立主体、相对位置与环境，保持空间连续。")
        if self.shot.get("characters") and not (lean and all(c in text for c in self.shot["characters"])):
            extra.append("本镜人物：" + "、".join(self.shot["characters"]))
        if framing and not lean:
            extra.append("景别：" + framing)
        if duration > self.seconds:
            extra.append(f"所有动作在 {self.seconds:g} 秒内完成。至 {duration:g} 秒保持结束状态，勿添加新动作。")
        return "\n".join([text, *extra])
