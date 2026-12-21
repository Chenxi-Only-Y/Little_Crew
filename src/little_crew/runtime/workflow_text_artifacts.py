"""User-edited versions of text engine deliverables."""

from __future__ import annotations

from little_crew.agent.production_limits import MAX_EPISODE_SCRIPT

import json
import re
from copy import deepcopy
from pathlib import Path
from uuid import uuid4

from little_crew.runtime import engine_node_cache, series_bible
from little_crew.runtime.voice_track import parse_dialogue

EDITABLE = frozenset({"script.draft", "script.final", "script.planning", "episode.plan", "production.schedule",
                      "art.bible", "scene.library", "character.sheet", "shot.list", "lighting.plan", "post.plan"})
SCRIPT_TYPES = {"script.draft", "script.final"}
_LABELS = {
    "title": "标题", "heading": "场景标题", "text": "正文", "description": "镜头描述", "line": "台词",
    "summary": "摘要", "action": "动作", "location": "地点", "promptFragment": "造型描述", "notes": "备注",
    "note": "备注", "space": "空间", "materials": "材质", "palette": "色彩", "props": "道具", "era": "时代",
    "mood": "氛围", "throughLine": "美术主线", "tone": "基调", "focus": "重点", "pacing": "节奏",
    "keyLight": "主光", "colorTemp": "色温", "contrast": "光比", "problem": "问题", "suggestion": "建议",
    "why": "原因", "reason": "原因", "advice": "建议", "audioNativeNote": "声音提示",
    "speaker": "说话人", "performance": "表演", "blocking": "走位", "emotion": "情绪",
    "name": "角色名称", "aliases": "别名",
    "startState": "开场状态", "endState": "镜末状态", "wardrobe": "穿戴", "pose": "姿态",
    "position": "道具位置", "environment": "环境", "injury": "伤痕",
    "appearance": "外貌", "hair": "发型", "relationship": "人物关系", "propState": "道具状态",
    "continuityChange": "切点变化依据",
    "sceneArc": "场内变化", "reveal": "新信息", "blockingChange": "站位变化",
    "keep": "接戏保留", "cutReason": "切镜原因", "shotGroup": "镜头组", "visualMotif": "视觉呼应",
}
_GROUPS = {"scenes": "场次", "shots": "镜头", "sheets": "角色", "sections": "审读", "issues": "意见",
           "dialogue": "对白", "riskShots": "风险镜头", "sequence": "片段", "appearance": "外观",
           "direction": "镜头调度", "sceneView": "视点", "beats": "节拍", "startFacts": "开场细节", "endFacts": "镜末细节"}


def script_for_edit(value, episode: str) -> dict:
    """Normalize the authorable script when the original run is unavailable."""
    from little_crew.agent.messages import ScriptDraft
    from little_crew.agent.scene_intent import adaptation
    from little_crew.agent.roles.script_rules import _parse_scenes
    from little_crew.agent.manuscript import prose_dialogue, split_opening
    from little_crew.agent.production_fit import script_size

    if isinstance(value, str) and 0 < len(value.strip()) <= MAX_EPISODE_SCRIPT:
        parsed = _parse_scenes(value, episode)
        if len(parsed) == 1 and parsed[0]["text"] == value.strip():
            parsed = split_opening(parsed, episode)
        value = {"scenes": list(parsed)}
    rows = value.get("scenes") if isinstance(value, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 999:
        raise ValueError("当前剧本没有可以编辑的场次")
    scenes = []
    ids, indices = set(), set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("剧本场次格式无效")
        index = row.get("index", len(scenes) + 1)
        scene_id = row.get("id") or row.get("scene_id") or row.get("sceneId")
        heading, body = row.get("heading", ""), row.get("text", "")
        if (type(index) is not int or not 1 <= index <= 999 or index in indices
                or not isinstance(scene_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", scene_id) or scene_id in ids
                or not isinstance(heading, str) or len(heading) > 300 or not isinstance(body, str) or len(body) > MAX_EPISODE_SCRIPT):
            raise ValueError("剧本场次格式无效")
        ids.add(scene_id)
        indices.add(index)
        dialogue = row.get("dialogue") or (prose_dialogue(body) if heading.startswith("原文段落 ") else parse_dialogue(body))
        dialogue = [{"character": line["character"], "line": line.get("line") or line.get("text")}
                    for line in dialogue if isinstance(line, dict) and isinstance(line.get("character"), str)
                    and isinstance(line.get("line") or line.get("text"), str)] if isinstance(dialogue, list) else []
        extras = {key: row[key] for key in ("summary", "action", "location", "timeOfDay") if isinstance(row.get(key), str)}
        extras.update(adaptation(row))
        for alias in ("scene_id", "sceneId"):
            if row.get(alias) == scene_id:
                extras[alias] = scene_id
        if isinstance(row.get("characters"), list):
            extras["characters"] = [name for name in row["characters"] if isinstance(name, str)]
        scenes.append({**extras, "id": scene_id, "index": index, "heading": heading, "text": body, "dialogue": dialogue})
    title = value.get("title", "")
    return ScriptDraft(frm="user", to="*", episode_id=episode, title=title[:300] if isinstance(title, str) else "",
                       scenes=tuple(scenes), estimated_seconds=script_size(scenes)["estimatedSec"]).as_dict()


def workflow_scope(board, series, episode, node: dict) -> dict:
    if (not isinstance(board, str) or not board.strip() or len(board) > 200
            or not isinstance(episode, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", episode)
            or not isinstance(node.get("id"), str) or not 0 < len(node["id"]) <= 100
            or not isinstance(node.get("output"), str) or node["output"] not in SCRIPT_TYPES):
        raise ValueError("这个工作流节点不支持编辑剧本")
    return {"board": board, "series": series, "episode": episode, "node": node["id"], "type": node["output"]}


def _fields(value, path=(), key="", context=""):
    if isinstance(value, str) and key in _LABELS:
        yield {"id": json.dumps(path, ensure_ascii=False, separators=(",", ":")), "value": value,
               "label": " · ".join(filter(None, (context, _LABELS[key])))}
    elif isinstance(value, dict):
        if key == "appearance":
            for field, item in value.items():
                if isinstance(item, str):
                    yield {"id": json.dumps((*path, field), ensure_ascii=False, separators=(",", ":")),
                           "value": item, "label": f"{context} · {_LABELS.get(field, field)}"}
            return
        for field, item in value.items():
            if field == "dialogue" and isinstance(value.get("text"), str):
                continue
            if field in {"wardrobe", "pose", "injury", "position", "environment"} and key not in {"startFacts", "endFacts"}:
                continue
            if field in {"name", "aliases"} and (not path or path[0] != "sheets"):
                continue
            if field=="position" and value.get("character") and isinstance(item,str):
                yield {"id":json.dumps((*path,field),ensure_ascii=False,separators=(",",":")),
                       "value":item,"label":" · ".join(filter(None,(context,value["character"],"人物位置")))}
            elif field in _LABELS or field in _GROUPS or field == "transitions":
                yield from _fields(item, (*path, field), field, context)
    elif isinstance(value, list):
        prefix = _GROUPS.get(key) or _LABELS.get(key)
        for index, item in enumerate(value, 1):
            label = " · ".join(filter(None, (context, f"{prefix} {index}" if prefix else "")))
            yield from _fields(item, (*path, index - 1), key, label)


def editable_fields(product: str, value: dict) -> list[dict]:
    if product not in EDITABLE or not isinstance(value, dict):
        raise ValueError("这份产物没有可编辑的制作文字")
    if product == "shot.list":
        value = deepcopy(value)
        for shot in value.get("shots", [])[1:]:
            if isinstance(shot, dict) and isinstance(shot.get("direction", {}), dict):
                shot.setdefault("direction", {}).setdefault("continuityChange", "")
    if product in {"script.draft", "script.final"}:
        value = deepcopy(value)
        for scene in value.get("scenes", []):
            original = scene.get("text", "")
            spoken = []
            for line in scene.get("dialogue", []):
                if isinstance(line, dict) and (content := line.get("line") or line.get("text")) and content not in original:
                    spoken.append(f"{line.get('character') or '旁白'}：{content}")
            scene["text"] = "\n".join(filter(None, (original, *spoken)))
    return list(_fields(value))


def editable_fields_meta(product: str, value: dict) -> list[dict]:
    """Return editable fields plus removable row group metadata when applicable."""
    fields = editable_fields(product, value)
    group = "scenes" if product in SCRIPT_TYPES else "sheets" if product == "character.sheet" else None
    if group:
        rows = value.get(group) or []
        label, title = ("场次", "heading") if group == "scenes" else ("角色", "name")
        for field in fields:
            path = json.loads(field["id"])
            if len(path) >= 2 and path[0] == group and isinstance(path[1], int) and path[1] < len(rows):
                row = rows[path[1]] if isinstance(rows[path[1]], dict) else {}
                field["groupIndex"] = path[1]
                field["groupTitle"] = str(row.get(title) or f"{label} {path[1] + 1}")
                field["removable"] = group == "sheets" or len(rows) > 1
    return fields


def apply_text_edit(product: str, source: dict, changes: dict | None = None, *, remove_indices: list[int] | None = None) -> dict:
    changes = changes or {}
    if not isinstance(changes, dict):
        raise ValueError("请先修改要保存的文字")
    removed: set[int] = set()
    group = "scenes" if product in SCRIPT_TYPES else "sheets" if product == "character.sheet" else None
    if remove_indices is not None and remove_indices != []:
        if not group:
            raise ValueError("该产物暂不支持删除条目")
        if not isinstance(remove_indices, list) or any(type(idx) is not int for idx in remove_indices):
            raise ValueError("删除的条目索引无效")
        rows = source.get(group) if isinstance(source, dict) else None
        if not isinstance(rows, list):
            raise ValueError("产物条目格式无效")
        removed = set(remove_indices)
        if any(not 0 <= idx < len(rows) for idx in removed):
            raise ValueError("删除的条目索引超出范围")
        if group == "scenes" and len(removed) == len(rows):
            raise ValueError("剧本至少保留一场")
    if not changes and not removed:
        raise ValueError("请先修改或删除要保存的内容")
    fields = {entry["id"] for entry in editable_fields(product, source)}
    result = deepcopy(source)
    for field, text in changes.items():
        if field not in fields or not isinstance(text, str) or len(text) > MAX_EPISODE_SCRIPT:
            raise ValueError("编辑的字段已变化，或单个字段超过 60000 字")
        path = json.loads(field)
        if len(path) >= 2 and path[0] == group and path[1] in removed:
            continue
        if len(path) >= 3 and path[-3] in {"startFacts", "endFacts"} and len(text.strip()) > 100:
            raise ValueError("单项衔接细节最多 100 字")
        if path[-1] == "sceneArc" and len(text.strip()) > 160:
            raise ValueError("场内变化最多 160 字")
        if len(path) > 1 and path[-2] == "sceneView" and len(text.strip()) > 80:
            raise ValueError("单项视点说明最多 80 字")
        if path[-1] == "cutReason" and len(text.strip()) > 300:
            raise ValueError("切镜原因最多 300 字")
        if path[-1] == "continuityChange" and len(text.strip()) > 300:
            raise ValueError("切点变化依据最多 300 字")
        if path[-1] in {"startState", "endState"} and len(text.strip()) > 300:
            raise ValueError("镜头起止状态最多 300 字")
        if path[-1] in {"text", "description"} and not text.strip():
            raise ValueError("正文和镜头描述需要保留文字")
        row = result
        for part in path[:-1]:
            row = row.setdefault(part, {}) if part == "direction" and path[-1] == "continuityChange" else row[part]
        if path[-1] == "continuityChange" and not text.strip():
            row.pop("continuityChange", None)
            continue
        row[path[-1]] = text.strip()
        if isinstance(row, dict) and path[-1] == "text" and product in {"script.final", "script.draft"}:
            # User edits supersede the previous model's interpretation.
            for key in ("subtext", "relationship", "sceneArc", "sourceExcerpts"):
                row.pop(key, None)
            if row.get("heading", "").startswith("原文段落 "):
                from little_crew.agent.manuscript import prose_dialogue
                row["dialogue"] = prose_dialogue(text)
            else:
                row["dialogue"] = [{"character": line["character"], "line": line["text"]} for line in parse_dialogue(text)]
    if removed:
        surviving = [row for idx, row in enumerate(result[group]) if idx not in removed]
        if group == "scenes":
            for index, row in enumerate(surviving, 1):
                row["index"] = index
        else:
            result["count"] = len(surviving)
        result[group] = surviving
    return result


def write_revision(root: Path, scope: dict, value: dict, origin: str) -> str:
    revision = uuid4().hex
    series_bible._atomic_write(root / (revision + ".json"), json.dumps({"scope": scope, "value": value, "origin": origin},
                                                                    ensure_ascii=False))
    return revision


def read_revision(root: Path, scope: dict, revision: str) -> dict:
    if not isinstance(revision, str) or not re.fullmatch(r"[a-f0-9]{32}", revision):
        raise ValueError("文字版本无效")
    try:
        record = json.loads((root / (revision + ".json")).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError("文字版本已不可用") from exc
    if record["scope"] != scope:
        raise ValueError("文字版本不属于当前节点")
    return record


def restore(product: str, value: dict):
    return engine_node_cache._restore(product, value)
