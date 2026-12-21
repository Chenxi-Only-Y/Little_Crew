"""Fidelity checks for generated series scripts and storyboard props."""
import re
from dataclasses import replace

from little_crew.agent.shot_direction import shot_prop_refs


# Only explicit physical events. Do not treat a metaphor, a red object or a grimace as an injury.
_INJURY = re.compile(
    r"流血|出血|血(?:迹|珠|滴|渍|痕|从|沿|顺着)|渗(?:出|着)?(?:了)?血|鲜血|受伤|伤口|擦伤|割伤|划伤|划破(?:了)?(?:手|指|皮肤)"
    r"|(?:指尖|手指|指腹|指节|手背|掌心|皮肤|嘴角|额头|脸颊)(?:上|处|的|有|出现|裂开|一道|细小|了){0,5}(?:裂口|伤痕|破口)"
)
_NEGATED = re.compile(r"不(?:得|再|要|见|曾|允许)|没(?:有)?|未(?:曾|见)?|无|禁止|避免|别让|不可|并非")


def _injury(text):
    for clause in re.split(r"[。；，,！？\n]", text):
        for match in _INJURY.finditer(clause):
            if not _NEGATED.search(clause[max(0, match.start() - 8):match.start()]):
                return match.group()
    return None


def check_story(source, text, where):
    """Only constrain brief-driven generation. The generated draft cannot authorize itself."""
    if source and (event := _injury(text)) and not _injury(source):
        raise ValueError(f"{where}新增了原简报未提及的伤情「{event}」。请移除该情节，或在本集要求中明确说明。")


def _visible(name, shot):
    # Do not infer a prop merely from dialogue, a negative constraint or the previous scene.
    for text in (shot.direction.get("startState") or "", shot.description):
        for clause in re.split(r"[。；，,！？\n]", re.sub(r'“[^”]*”|"[^"]*"', "", text)):
            if name not in clause:
                continue
            before, _, after = clause.partition(name)
            if name.isascii() and not re.search(r"(?<![A-Za-z0-9])" + re.escape(name) + r"(?![A-Za-z0-9])", clause):
                continue
            if (not re.search(r"没有|未见|不见|移除|拿走|收起|不再|不要|禁止|画外|镜外|看不到|无$|未出现|不出现|不拍|不含", before[-10:])
                    and not re.match(r"(?:已|仍|并)?(?:不在|不见|缺席|未出现|不出镜|消失|在画外|在镜外|被拿走)", after)):
                return True
    return False


def inherit_props(listing, candidates):
    """Fill visible omissions only. Explicit assignments and holdings always win."""
    if not candidates:
        return listing
    assigned = [p for shot in listing.shots for p in shot_prop_refs(shot.as_dict())]
    unique = [p for p in candidates if not any(
        p != q and (q["propId"] == p["propId"] or q["prop"] == p["prop"])
        for q in [*candidates, *assigned])]
    shots = []
    for shot in listing.shots:
        existing = shot_prop_refs(shot.as_dict())
        missing = [p for p in unique if p not in existing and _visible(p["prop"], shot)]
        if missing:
            refs = [*shot.direction.get("propRefs", []), *missing[:36 - len(existing)]]
            shot = replace(shot, direction={**shot.direction, "propRefs": refs})
        shots.append(shot)
    return replace(listing, shots=tuple(shots))
