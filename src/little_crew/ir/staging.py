"""Optional screen-space blocking and beat annotations. No second clock or inferred cast."""
from __future__ import annotations

from dataclasses import dataclass, fields


SIDES = {"left": "左", "center": "中", "right": "右"}
DEPTHS = {"near": "前景", "mid": "中景", "far": "后景"}
FACING = {"left": "朝左", "right": "朝右", "front": "面向镜头", "back": "背向镜头"}
LEVELS = {"high": "高位", "low": "低位"}
DISTANCES = {"near": "贴近", "reach": "一臂之隔", "far": "远隔"}
SPACES = {"negative": "留白", "frame": "框中框", "occlusion": "前景遮挡", "depth": "纵深构图"}
AXES = {"match": "沿轴", "reverse": "反打", "reset": "重建轴线"}
PHASES = {"trigger": "触发", "prepare": "预备", "commit": "执行", "react": "反应", "settle": "余势"}
SPEEDS = {"ease_in": "由缓加速", "ease_out": "减速落稳", "even": "匀速", "snap": "快速起落"}
TEMPOS = {"burst": "短促爆发", "slow": "慢动作", "pause": "短暂停顿"}
EXCHANGE = {"contact": "相碰后分开", "bind": "持续相抵", "evade": "错开未碰", "stop": "主动收住"}


def body_path(raw, actors):
    """Per-beat physical blocking. Screen sides never stand in for anatomical sides."""
    if not isinstance(raw, (tuple, list)) or len(raw) != 5:
        return ()
    choices = (actors, ("embrace", "lean", "join", "rise", "sit", "step", "screen"),
               ("left", "right", "both", "body"), ("seat", "floor", "partner", "none"),
               ("clear", "tight", "unknown"))
    return tuple(raw) if all(_pick(v, allowed) for v, allowed in zip(raw, choices)) else ()


def _pick(value, choices):
    return value if isinstance(value, str) and value in choices else ""


def _pair(value, sources, targets):
    if (isinstance(value, (tuple, list)) and len(value) == 2 and value[0] != value[1]
            and _pick(value[0], sources) and _pick(value[1], targets)):
        return tuple(value)
    return ()


def _sparse(obj):
    return {f.name: list(v) if isinstance(v, tuple) else v for f in fields(obj) if (v := getattr(obj, f.name))}


@dataclass(frozen=True)
class Mark:
    who: str
    side: str
    depth: str
    facing: str = ""
    level: str = ""


@dataclass(frozen=True)
class Stage:
    marks: tuple[Mark, ...] = ()
    distance: str = ""
    space: str = ""
    axis: str = ""
    travel: tuple = ()
    duel: tuple = ()

    def as_dict(self):
        data = _sparse(self)
        if self.marks:
            data["marks"] = [_sparse(m) for m in self.marks]
        return data

    @classmethod
    def parse(cls, direction, cast):
        raw = direction.get("stage")
        if not isinstance(raw, dict):
            return cls()
        eye = direction.get("eyeline") or {}
        off = eye.get("target") if eye.get("visibility") == "out" else None
        actors = {a for a in cast if isinstance(a, str) and a.strip() and a != off}
        subjects = actors | {p["prop"] for p in direction.get("propRefs") or ()
                             if isinstance(p, dict) and isinstance(p.get("prop"), str) and p["prop"] != off}
        rows = raw.get("marks")
        marks = {}
        for row in rows[:12] if isinstance(rows, list) else ():
            if not isinstance(row, dict) or not (who := _pick(row.get("who"), subjects)):
                continue
            side, depth = _pick(row.get("side"), SIDES), _pick(row.get("depth"), DEPTHS)
            if not side or not depth:
                continue
            mark = Mark(who, side, depth, _pick(row.get("facing"), FACING) if who in actors else "",
                        _pick(row.get("level"), LEVELS))
            # Conflicting placements cannot anchor a focus pull.
            marks[who] = mark if marks.get(who, mark) == mark else None
        # The cast order is sufficient to expand authored pairs. Missing outcome
        # metadata must not erase the two performances or imply a specific hit.
        event = direction.get("actionIntent")
        duel = _pair(raw.get("duel"), actors, actors) if event in (None, "") or _pick(event, EXCHANGE) else ()
        return cls(tuple(m for m in marks.values() if m),
                   _pick(raw.get("distance"), DISTANCES) if len(actors) == 2 or duel else "",
                   _pick(raw.get("space"), SPACES), _pick(raw.get("axis"), AXES),
                   _pair(raw.get("travel"), actors, ("left", "right")), duel)


@dataclass(frozen=True)
class BeatCue:
    phase: str = ""
    look: tuple = ()
    focus: tuple = ()
    track: tuple = ()
    speed: str = ""
    tempo: str = ""
    acting: tuple = ()
    impact: str = ""
    frameOn: str = ""
    interaction: tuple = ()
    bodyPath: tuple = ()

    def as_dict(self):
        return _sparse(self)

    @classmethod
    def parse(cls, raw, stage, direction, cast):
        if not raw.get("action"):
            return cls()
        layers = {m.who: m.depth for m in stage.marks}
        eye = direction.get("eyeline") or {}
        actors = {a for a in cast if isinstance(a, str) and a.strip()}
        targets = actors | set(layers) | {"away"}
        targets.update(p["prop"] for p in direction.get("propRefs") or ()
                       if isinstance(p, dict) and isinstance(p.get("prop"), str))
        if isinstance(eye.get("target"), str):
            targets.add(eye["target"])
            if eye.get("visibility") == "out":
                actors.discard(eye["target"])
        focus = _pair(raw.get("focus"), layers, layers)
        if focus and layers[focus[0]] == layers[focus[1]]:
            focus = ()
        # A focus pull and a change of tracking subject are distinct choices.
        track = () if focus else _pair(raw.get("track"), actors, actors)
        acting, impact, frame_on, interaction = (), "", "", ()
        expression = raw.get("acting")
        if (isinstance(expression, (list, tuple)) and len(expression) == 2
                and _pick(expression[0], stage.duel or actors) and isinstance(expression[1], str)
                and 0 < len(expression[1].strip()) <= 48):
            acting = (expression[0], expression[1].strip())
        if stage.duel:
            if (direction.get("actionIntent") in (None, "", "contact", "bind") and raw.get("keyAction") is True
                    and isinstance(raw.get("impact"), str) and len(raw["impact"].strip()) <= 64):
                impact = raw["impact"].strip()
            if not (track or focus):
                frame_on = _pick(raw.get("frameOn"), (*stage.duel, "pair", "exchange"))
        elif not direction.get("actionIntent"):
            touch = raw.get("interaction")
            if (isinstance(touch, (list, tuple)) and len(touch) == 4
                    and _pair(touch[:2], actors, actors)
                    and isinstance(touch[2], str) and 0 < len(touch[2].strip()) <= 24
                    and isinstance(touch[3], str) and 0 < len(touch[3].strip()) <= 80):
                interaction = (touch[0], touch[1], touch[2].strip(), touch[3].strip())
        return cls(_pick(raw.get("phase"), PHASES) if actors else "",
                   _pair(raw.get("look"), actors, targets), focus, track,
                   _pick(raw.get("speed"), SPEEDS),
                   _pick(raw.get("tempo"), TEMPOS) if raw.get("keyAction") is True else "",
                   acting, impact, frame_on, interaction,
                   body_path(raw.get("bodyPath"), actors) if not stage.duel else ())
