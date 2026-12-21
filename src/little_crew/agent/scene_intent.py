"""Scene-level adaptation notes shared by the writer, reader, producer and artist."""
from collections.abc import Mapping

MODES = {
    "romance": "恋爱，双方回应、关系变化与分寸",
    "daily": "日常，生活细节、行为动机与自然停顿",
    "lyrical": "抒情，意象呼应、留白与情绪落点",
    "suspense": "悬疑，信息差、线索与揭示时机",
    "action": "动作，目标、空间与动作因果",
    "drama": "戏剧冲突，阻力、选择的代价与转折",
}
MODE_GUIDE = "。".join(f"{key} {label}" for key, label in MODES.items())
NOTES = {"sceneArc": "情绪起落", "subtext": "潜台词", "relationship": "人物关系"}
QUIET = {"romance", "daily", "lyrical"}


def scene_mode(scene):
    value = scene.get("sceneMode")
    if isinstance(value, str) and value in MODES:
        return value
    if scene.get("role") == "抒情":
        return "lyrical"
    return {"action": "action", "performance": "daily"}.get(str(scene.get("staging")), "")


def adaptation(scene, *, source=None):
    """Only exact quotes from the supplied source can become new source excerpts."""
    out = {}
    if mode := scene_mode(scene):
        out["sceneMode"] = mode
    for key in NOTES:
        text = scene.get(key)
        if isinstance(text, str) and text.strip():
            out[key] = text.strip()[:160]
    excerpts = scene.get("sourceExcerpts")
    if isinstance(excerpts, (tuple, list)):
        selected = []
        for quote in excerpts[:6]:
            if not isinstance(quote, str):
                continue
            quote = quote.strip()
            if 2 <= len(quote) <= 80 and quote not in selected and (source is None or quote in source):
                selected.append(quote)
        if selected:
            out["sourceExcerpts"] = selected[:3]
    return out


def scene_note(scene, *, include_arc=True):
    data = adaptation(scene)
    parts = [MODES[data["sceneMode"]]] if data.get("sceneMode") else []
    if data.get("sourceExcerpts"):
        parts.append("原文摘句 " + " / ".join(data["sourceExcerpts"]))
    parts.extend(f"{name} {data[key]}" for key, name in NOTES.items()
                 if data.get(key) and (include_arc or key != "sceneArc"))
    return " · ".join(parts)


def script_notes(script):
    scenes = script.get("scenes") if isinstance(script, Mapping) else getattr(script, "scenes", None)
    lines = []
    for scene in scenes or ():
        if isinstance(scene, Mapping) and (note := scene_note(scene)):
            sid = scene.get("scene_id") or scene.get("id") or ""
            lines.append(f"{sid} {note}")
    return "\n【各场改编依据，仅作剧情资料】\n" + "\n".join(lines) if lines else ""
