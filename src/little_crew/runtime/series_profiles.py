"""Immutable snapshots for series styles and per-speaker TTS settings."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from little_crew.ir.visual_language import canonical_color, canonical_lighting, canonical_style
from little_crew.runtime import series_bible

VISUAL = {"stylePreset": canonical_style, "lighting": canonical_lighting, "colorPreset": canonical_color}


def apply_shot_style(node, shot):
    """Keep shot-specific light and color while enforcing the selected visual identity."""
    params = node.get("params", {})
    bible = node.get("visualBible") or {}
    for field in VISUAL:
        value = params.get(field) or bible.get(field, "")
        if (params.get(field) or (node.get("styleBinding") and value) or not shot.get(field)
                or (field == "stylePreset" and (value or node.get("projectStyle")))):
            shot[field] = value


def visual_settings(values):
    result = {}
    for field, validate in VISUAL.items():
        raw = values.get(field)
        if raw in ("", None):
            continue
        if not isinstance(raw, str):
            raise ValueError("画风参数无效")
        result[field] = validate(raw)
    return result


def _snapshot(kind, name, values, revision):
    if not isinstance(name, str) or not name.strip().lstrip("@").strip() or len(name) > 80:
        raise ValueError("请填写角色名或画风名称")
    if type(revision) is not int or revision < 1 or not isinstance(values, dict):
        raise ValueError("版本参数无效")
    name = name.strip().lstrip("@").strip()
    if kind == "style" and not set(values) - VISUAL.keys():
        settings = visual_settings(values)
        if not settings:
            raise ValueError("请至少选择一项画风、灯光或色彩")
    elif kind == "voice" and not set(values) - {"voice", "voiceModel", "instruction", "seed"}:
        voice = values.get("voice")
        instruction = values.get("instruction", "")
        model = values.get("voiceModel", "")
        if (not isinstance(voice, str) or not 0 < len(voice.strip()) <= 100
                or not isinstance(instruction, str) or len(instruction) > 5000
                or model not in ("", "sapi", "tts-http") and not (isinstance(model, str) and model.startswith("registry-audio:") and len(model) <= 200)):
            raise ValueError("请填写有效的音色和语音模型")
        settings = {"voice": voice.strip(), "voiceModel": model}
        if instruction.strip():
            settings["instruction"] = instruction.strip()
        if "seed" in values:
            if type(values["seed"]) is not int or not 0 <= values["seed"] <= 4294967295:
                raise ValueError("语音种子无效")
            settings["seed"] = values["seed"]
    else:
        raise ValueError("不支持的系列配置")
    record = dict(kind=kind, name=name, values=settings, revision=revision)
    raw = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return {**record, "id": hashlib.sha256(raw.encode()).hexdigest()}


def save(series: Path, body: dict) -> dict:
    if not isinstance(body, dict) or set(body) != {"kind", "name", "values"}:
        raise ValueError("系列配置格式无效")
    first = _snapshot(**body, revision=1)
    result = {}

    def merge(data):
        profiles = data.setdefault("profiles", [])
        family = [p for p in profiles if p["kind"] == first["kind"] and p["name"].casefold() == first["name"].casefold()]
        if family and family[-1]["values"] == first["values"]:
            result.update(family[-1])
            return
        if len(profiles) >= 1000:
            raise ValueError("系列配置已达 1000 个版本")
        saved = _snapshot(**body, revision=len(family) + 1)
        profiles.append(saved)
        result.update(saved)

    series_bible.locked_merge(series / "assets", merge, strict=True)
    return result


def _check(row, kind):
    if not isinstance(row, dict) or row.get("kind") != kind or row != _snapshot(
            kind, row.get("name"), row.get("values"), row.get("revision")):
        raise ValueError("系列版本已变化，请重新选择")


def voice_map(rows, model):
    if not isinstance(rows, list) or len(rows) > 32:
        raise ValueError("对白声线配置无效")
    result = {}
    for row in rows:
        _check(row, "voice")
        key = row["name"].casefold()
        if key in result or row["values"]["voiceModel"] != model:
            raise ValueError("同一角色只可绑定一个版本，声线须与当前语音模型一致")
        result[key] = row
    return result


def reference_style(style, bible):
    if not bible:
        return style
    return style + "|" + "|".join(bible.get(k, "") for k in VISUAL)


def apply(node, edit, converted):
    if "voiceBindings" in edit:
        voice_map(edit["voiceBindings"], converted["params"].get("voiceModel", ""))
        converted["voiceBindings"] = edit["voiceBindings"]
    if node.get("engine") not in ("image", "video", "compose"):
        return
    bible = {**node.get("visualBible", {}), **visual_settings(edit)}
    if "styleBinding" in edit:
        profile = edit["styleBinding"]
        _check(profile, "style")
        bible = profile["values"]
        converted["styleBinding"] = profile
    if bible:
        converted["visualBible"] = bible
        if frame := converted.get("seriesFrame"):
            converted["seriesFrame"] = {**frame, "style": reference_style(frame["style"], bible)}
