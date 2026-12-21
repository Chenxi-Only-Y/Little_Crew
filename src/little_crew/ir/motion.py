"""镜头意图、镜内节拍和视频任务的时间映射。所有区间左闭右开，单位秒。"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from math import isfinite

from little_crew.ir.staging import BeatCue, Stage

VERSION = "motion/v1"

# Opening relationships describe the visible cast. They never assign roles by list order.
FORMATION_COUNTS = {"duel": (2, 2), "depth": (2, None), "triangle": (3, 3),
                    "line": (3, None), "surround": (4, None)}


def valid_formation(value, characters) -> bool:
    if not isinstance(value, str) or value not in FORMATION_COUNTS:
        return False
    if not all(isinstance(name, str) and name.strip() for name in characters):
        return False
    count = len({name.strip() for name in characters})
    low, high = FORMATION_COUNTS[value]
    return count == len(characters) and count >= low and (high is None or count <= high)


def digest(data: dict) -> str:
    raw = json.dumps(data, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _time(value: float, *, zero=False) -> None:
    if type(value) not in (int, float) or not isfinite(value) or value < 0 or (not zero and not value):
        raise ValueError("镜头时间须为有效的非负秒数，时长不能为零")


@dataclass(frozen=True)
class Beat:
    start: float
    end: float
    action: str = ""
    speaker: str = ""
    line: str = ""
    sound: str = ""
    key_action: bool = False
    cue: BeatCue = BeatCue()
    delivery: str = ""

    def __post_init__(self):
        _time(self.start, zero=True)
        _time(self.end)
        if not all(isinstance(s, str) and (not s or s.strip()) for s in
                   (self.action, self.speaker, self.line, self.sound, self.delivery)):
            raise ValueError("节拍内容须为有效文本")
        if self.delivery and (not self.line or len(self.delivery) > 40 or len(self.delivery.splitlines()) != 1):
            raise ValueError("语气须绑定对白并使用不超过 40 字的单行描述")
        if self.start >= self.end:
            raise ValueError("动作节拍的结束时间须晚于开始时间")
        if type(self.key_action) is not bool or (self.key_action and not self.action):
            raise ValueError("关键动作必须有可见动作描述")
        if not isinstance(self.cue, BeatCue) or (self.cue != BeatCue() and not self.action) or (self.cue.tempo and not self.key_action):
            raise ValueError("调度须绑定动作，变速须绑定关键动作")
        if bool(self.speaker) != bool(self.line) or not (self.action or self.line or self.sound):
            raise ValueError("动作节拍需要可见动作、完整对白或声音")

    def at(self, scale: float, offset: float = 0) -> dict:
        start, end = (round(t * scale + offset, 3) for t in (self.start, self.end))
        if start >= end:
            raise ValueError("缩放后动作节拍不足一毫秒，请调整镜头时长")
        return dict(startSec=start, endSec=end, **self.cue.as_dict(), **({"keyAction": True} if self.key_action else {}),
                    **{k: getattr(self, k)
                    for k in ("action", "speaker", "line", "sound", "delivery") if getattr(self, k)})


@dataclass(frozen=True)
class MotionShot:
    """同一个逻辑镜头可以有不同的生成时长，或在不同任务中重新生成。"""
    shot_id: str
    scene_id: str
    duration: float
    beats: tuple[Beat, ...]
    characters: tuple[str, ...] = ()
    opening: str = ""
    ending: str = ""
    event: str = ""
    framing: str = ""
    movement: str = ""
    cut_on_action: bool = False
    formation: str = ""
    stage: Stage = Stage()

    def __post_init__(self):
        _time(self.duration)
        if not isinstance(self.shot_id, str) or not self.shot_id.strip():
            raise ValueError("缺少镜头 ID")
        if not isinstance(self.scene_id, str) or not isinstance(self.beats, tuple) or not isinstance(self.characters, tuple):
            raise ValueError("无效的镜头场次、节拍或角色列表")
        if self.formation != "" and not valid_formation(self.formation, self.characters):
            raise ValueError("开场站位与出镜名单不匹配")
        if not isinstance(self.stage, Stage):
            raise ValueError("无效的空间调度")
        if sum(b.key_action for b in self.beats) > 1:
            raise ValueError("一镜最多标一个关键动作")
        last = 0
        for beat in self.beats:
            if beat.start < last or beat.end > self.duration:
                raise ValueError("动作节拍重叠或超出分镜时长")
            if beat.speaker and beat.speaker not in self.characters:
                raise ValueError("节拍中的说话人未在本镜登记")
            last = beat.end

    def as_dict(self) -> dict:
        return dict(shotId=self.shot_id, sceneId=self.scene_id, durationSec=float(self.duration),
                    characters=list(self.characters), startState=self.opening, endState=self.ending,
                    actionIntent=self.event, shotSize=self.framing, cameraMovement=self.movement,
                    cutOnAction=self.cut_on_action, beats=[b.at(1) for b in self.beats],
                    **({"stage": self.stage.as_dict()} if self.stage != Stage() else {}),
                    **({"formation": self.formation} if self.formation else {}))


@dataclass(frozen=True)
class Segment:
    shot: MotionShot
    seconds: float

    def __post_init__(self):
        _time(self.seconds)

    def beats(self, offset: float = 0) -> list[dict]:
        return [b.at(self.seconds / self.shot.duration, offset) for b in self.shot.beats]


@dataclass(frozen=True)
class VideoTask:
    """只描述计划。多镜需显式允许，映射点不能当作实测剪点或供应商任务 ID。"""
    segments: tuple[Segment, ...]
    request_seconds: float
    allow_multi: bool = False
    allow_scene_cut: bool = False

    def __post_init__(self):
        _time(self.request_seconds)
        if not isinstance(self.segments, tuple) or not self.segments or (len(self.segments) > 1 and self.allow_multi is not True):
            raise ValueError("视频任务须包含一个镜头，多镜需明确允许")
        ids = [s.shot.shot_id for s in self.segments]
        if len(ids) != len(set(ids)):
            raise ValueError("视频任务内镜号重复")
        scenes = {s.shot.scene_id for s in self.segments}
        explicit_cut = len(self.segments) == 2 and self.allow_scene_cut is True
        if len(self.segments) > 1 and (not all(scenes) or len(scenes) != 1 and not explicit_cut):
            raise ValueError("只允许合并同一已知场次的镜头")
        if sum(s.seconds for s in self.segments) > self.request_seconds + 1e-6:
            raise ValueError("请求时长不足以容纳全部镜头")

    def as_dict(self) -> dict:
        position = 0.
        parts = []
        for s in self.segments:
            end = position + s.seconds
            if round(end, 3) <= round(position, 3):
                raise ValueError("镜头时长不足一毫秒")
            parts.append(dict(shot=s.shot.as_dict(), startSec=round(position, 3), endSec=round(end, 3),
                              taskBeats=s.beats(position)))
            position = end
        data = dict(version=VERSION, requestSec=float(self.request_seconds), segments=parts,
                    tailHoldSec=round(self.request_seconds - position, 3))
        return {**data, "sha256": digest(data)}
