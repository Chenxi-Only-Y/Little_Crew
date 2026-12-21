"""Visual identities and variants shared by the episode canvases of one series."""

from __future__ import annotations

import hashlib
import re
import threading
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from little_crew.agent.shot_direction import shot_prop_refs
from little_crew.runtime import series_bible, series_characters
from little_crew.runtime.node_workflow_media import media_path

LABELS = {"character.anchor_set": "角色参考图", "scene.image": "场景参考图", "prop.image": "道具参考图"}
_TIME = re.compile(r"(?:入夜|日间|白天|日景|夜景|夜晚|夜间|夜|日|黄昏|清晨|深夜|午后|傍晚|凌晨|雨夜|晴天|阴天|雨天|夜雨|下雨|雨后|雨刚停|雪天|大雾)")
_WARDROBE = re.compile(r"^\s*(?:[\[【]换装[\]】]\s*@?(?P<tag>[^\s：:]+)[\s：:]+|@?(?P<name>[^\s：:，。]+)\s*(?:身穿|换上|换穿|改穿|换成|换了身))\s*(?P<clothes>[^。；;\n]{1,140})")
_GUARD = threading.Lock()
_SLOTS: dict[tuple[Path, str, str], tuple[threading.Lock, int]] = {}


def name_key(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


_LOOK = re.compile(r"^\s*[\[【](发型|状态)[\]】]\s*@?([^\s：:]+)[\s：:]+([^。；;\n]{1,140})")


_INLINE_HAIR = re.compile(r"[^，,：:。；;@\n]{0,20}(?:短发|长发|卷发|直发|寸头|马尾|辫子|双辫|丸子头)")


def character_states(scenes: list[dict]) -> dict[str, dict[str, dict[str, str]]]:
    """Only explicit changes persist, and only within the current episode."""
    current = {}
    results = {}
    for scene in scenes:
        cast = {name_key(name) for name in scene["characters"]}
        for line in re.split(r"[。；;\n]", scene["text"]):
            if match := _WARDROBE.match(line):
                field = "服装"
                name = name_key(match["tag"] or match["name"])
                details = re.split(r"[，,]", match["clothes"])
                value = details[0].strip()
                if name in cast and value:
                    for part in details[1:]:
                        if _INLINE_HAIR.fullmatch(part.strip()):
                            current.setdefault(name, {})["发型"] = part.strip()
                            break
            elif match := _LOOK.match(line):
                field, name, value = match[1], name_key(match[2]), match[3].strip()
            else:
                continue
            if name not in cast or not value:
                continue
            fields = current.setdefault(name, {})
            if value == "重置":
                fields.pop(field, None)
            else:
                fields[field] = value
        results[scene["id"]] = {name: dict(fields) for name, fields in current.items() if fields}
    return results


def reference_looks(states: dict) -> dict[str, dict[str, str]]:
    """Include stable hair in the reference variant, never transient shot states."""
    result = {}
    for scene, cast in states.items():
        result[scene] = {}
        for name, fields in cast.items():
            parts = [fields.get("服装", "")]
            if hair := fields.get("发型"):
                parts.append(f"发型：{hair}")
            if look := "，".join(filter(None, parts)):
                result[scene][name] = look
    return result


def wardrobe_from_states(states: dict) -> dict[str, dict[str, str]]:
    return {key: {name: fields["服装"] for name, fields in cast.items() if "服装" in fields}
            for key, cast in states.items()}


def wardrobe_states(scenes: list[dict]) -> dict[str, dict[str, str]]:
    return wardrobe_from_states(character_states(scenes))


def shot_look(node: dict, shot: dict) -> list[str]:
    """Use the actual cast once known. Never carry a different actor into a close-up."""
    facts = []
    if binding := node.get("sceneBinding"):
        facts.append(" · ".join(filter(None, (binding["location"], f"v{binding.get('version', 1)}", scene_condition(binding)))))
    states = node.get("characterStates") or {}
    cast = shot.get("characters", (node.get("shotIdentity") or {}).get("characters", []))
    if isinstance(cast, (list, tuple)):
        for name in dict.fromkeys(n for n in cast if isinstance(n, str)):
            if fields := states.get(name_key(name)):
                facts.append(" · ".join([name, *(f"{k} {v}" for k, v in fields.items())]))
    from little_crew.runtime.opening_continuity import hood_rule
    from little_crew.runtime.shot_handoff import state_facts

    if not node.get("freeCreation"):
        facts.extend(state_facts(shot))
    if (not node.get("freeCreation") and isinstance(cast, (list, tuple))
            and len(cast) == 1 and isinstance(cast[0], str)):
        if rule := hood_rule(shot, states.get(name_key(cast[0]), {})):
            facts.append(rule)
    return facts


def look_prompt(facts: list[str], *, compact=False) -> str:
    if not facts:
        return ""
    weather = "雨已停，地面保留积水和倒影，不沿用参考图中的降雨。" if any(
        fact.endswith(" · 雨后") and " · v" in fact for fact in facts) else ""
    if compact:
        prefix = "" if len(facts) == 1 and facts[0].startswith("环境：") else "连续性："
        return prefix + "；".join(re.sub(r" · v[0-9]+(?= · |$)", "", f) for f in facts) + "。" + weather
    return ("本镜连续性要求（版本号仅用于定位，不在画面显示）：" + "；".join(facts) +
            "。以本镜标注的变化为准，其余沿用人物五官、体型和场景固定结构。" + weather)


SCENE_TIMES = frozenset({"清晨", "白天", "黄昏", "夜晚"})
SCENE_WEATHER = frozenset({"晴天", "阴天", "雨天", "雨后", "雪天", "大雾"})
_TIME_ALIASES = {
    "晨": "清晨", "凌晨": "清晨", "日": "白天", "日景": "白天", "日间": "白天",
    "暮": "黄昏", "暮色": "黄昏", "日暮": "黄昏", "薄暮": "黄昏", "黄昏时分": "黄昏",
    "午后": "白天", "傍晚": "黄昏", "夜": "夜晚", "夜景": "夜晚", "夜间": "夜晚",
    "晚上": "夜晚", "深夜": "夜晚", "入夜": "夜晚",
}
_WEATHER_ALIASES = {"雨刚停": "雨后", "雨停": "雨后", "雨已停": "雨后", "雨": "雨天", "下雨": "雨天", "晴": "晴天", "阴": "阴天", "雪": "雪天", "雾": "大雾"}
_SCENE_PARTS = re.compile(r"[·•|／/—]+")
_PLACE_OVERRIDE = re.compile(r"^\s*(?:\[地点\]|【地点】)\s*([^\r\n]{1,120})", re.M)


_VENUE = r"(?:火车站台|站台|车站|候车厅|车厢|码头|街道|街巷|小巷|广场|公园|书店|咖啡馆|餐厅|客厅|厨房|卧室|教室|剧院|旅馆|医院|校园|仓库|天桥|桥)"
_NAMED_SITE = re.compile(r"(?:地点[：:]\s*|位于|来到|回到|站在|在|走进|进入|留在)([\u4e00-\u9fff]{2,8}?" + _VENUE + r")(?=[，。；、\s]|$|上|里|内|外|边|等|独自|看|望|眺望|等待|站立)")


def creation_location(message: str) -> str:
    """Keep only a single literal named venue from the user's idea, never the whole message."""
    places = set(_NAMED_SITE.findall(message))
    if len(places) != 1:
        return ""
    name = places.pop()
    if re.search(r"新旧|旧址|另一个|两处|两个|分别在|[和及与、][^\n，。；]{2,10}" + _VENUE, message):
        return ""
    match = re.fullmatch(r"(.{2,8}?)(" + _VENUE + r")", name)
    if not match or match[1].endswith(("老", "旧", "新")):
        return ""
    if any(match[1] + adjective + match[2] in message for adjective in ("老", "旧", "新")):
        return ""
    return name


def _scene_time(token: str) -> str:
    """Only interpret complete time expressions. The heading keeps the transition for the shot planner."""
    parts = re.split(r"\s*(?:转为|转入|转|到|至|→)\s*", token, maxsplit=1)
    times = [_TIME_ALIASES.get(part, part) for part in parts]
    return times[-1] if all(t in SCENE_TIMES for t in times) else ""


def scene_binding(heading: str, text: str = "", *, pinned_ids=(), source_location: str = "") -> dict | None:
    """Keep room names intact while separating time and weather from the set identity."""
    parts = [part.strip() for part in _SCENE_PARTS.split(unicodedata.normalize("NFKC", heading)) if part.strip()]
    original = list(parts)
    conditions = {}
    if parts and (note := re.fullmatch(r"([^()]+)\(([^()]+)\)", parts[-1])):
        time, weather = (item.strip() for item in note.groups())
        if (_scene_time(time)
                and _WEATHER_ALIASES.get(weather, weather) in SCENE_WEATHER):
            parts[-1:] = [time, weather]
    while len(parts) > 1:
        token = parts[-1]
        time = _scene_time(token)
        weather = _WEATHER_ALIASES.get(token, token)
        if token in {"雨夜", "夜雨"}:
            conditions.setdefault("time", "夜晚")
            conditions.setdefault("weather", "雨天")
        elif time:
            conditions.setdefault("time", time)
        elif weather in SCENE_WEATHER:
            conditions.setdefault("weather", weather)
        else:
            break
        parts.pop()
    if parts and parts[0] in {"内景", "外景", "内", "外", "INT.", "EXT."}:
        parts.pop(0)
    if override := _PLACE_OVERRIDE.search(text):
        parts = [override[1].strip()]
    location = "·".join(parts)
    if (not location or location in {"开场", "新场景", "未命名场景"} or location.isdecimal()
            or re.fullmatch(r"原文段落\s*\d+", location)):
        return None
    def location_id(label):
        return "loc-" + hashlib.sha256(name_key(label).encode()).hexdigest()[:20]

    # Respect explicit location tags and existing version pins before resolving shorthand.
    identity = location_id(location)
    if not override and identity not in pinned_ids:
        if original and original[0] in {"内景", "外景", "内", "外", "INT.", "EXT."}:
            original.pop(0)
        legacy = location_id("·".join(original))
        if legacy in pinned_ids:
            identity = legacy
        elif (station := re.fullmatch(r"([\u4e00-\u9fff]{2,8})站台", location)):
            prefix = station[1]
            if not prefix.endswith(("站", "火车", "东", "南", "西", "北")) and not any(
                    mode in prefix for mode in ("公交", "地铁", "轻轨", "高铁", "汽车", "巴士", "公车", "客运")):
                identity = location_id(prefix + "火车站台")
    # Resolve station shorthand before checking pins, including pins on the expanded alias.
    if (not override and identity not in pinned_ids and isinstance(source_location, str) and source_location
            and (match := re.fullmatch(r"(.{2,8}?)[老旧](" + _VENUE + r")", location))
            and match[1] + match[2] == source_location):
        original_binding = scene_binding(source_location, pinned_ids=pinned_ids)
        if original_binding:
            identity, location = original_binding["id"], source_location
    return {"id": identity,
            "location": location, "version": 1, "time": conditions.get("time", ""),
            "weather": conditions.get("weather", "")}


def scene_condition(binding: dict) -> str:
    return " · ".join(binding[field] for field in ("time", "weather") if binding.get(field))


def geometry_scope(binding: dict) -> str:
    return f"{binding['id']}:v{binding['version']}"


def load_scene_geometry(series: Path, binding: dict) -> dict | None:
    return series_bible.load(series / "assets", strict=True).get("sceneGeometry", {}).get(geometry_scope(binding))


def save_scene_geometry(series: Path, binding: dict, geometry: dict) -> dict:
    key = geometry_scope(binding)

    def merge(data):
        data.setdefault("sceneGeometry", {}).setdefault(key, geometry)

    return series_bible.locked_merge(series / "assets", merge, strict=True)["data"]["sceneGeometry"][key]


def reference_key(product: str, name: str, *, style: str = "", change: str = "", binding: dict | None = None) -> dict:
    if product == "scene.image" and binding:
        return {"identity": name_key(binding["location"]), "style": name_key(style), "change": scene_condition(binding),
                "locationId": binding["id"], "version": binding["version"]}
    if product == "scene.image":
        parts = [part.strip() for part in re.split(r"[·•|]", name)]
        conditions = []
        while len(parts) > 1 and _TIME.fullmatch(parts[-1]):
            conditions.insert(0, parts.pop())
        name = "·".join(parts)
        change = " · ".join([*conditions, change] if change else conditions)
        if name in ("开场", "新场景", "未命名场景") or name.isdecimal() or re.fullmatch(r"原文段落\s*\d+", name):
            name = ""
    return {"identity": name_key(name), "style": name_key(style), "change": change}


@contextmanager
def asset_slot(series: Path, product: str, key: dict):
    """Only workers producing the same identity wait for its first usable asset."""
    scope = f"{key['locationId']}:v{key['version']}" if "locationId" in key else key["identity"]
    slot = (series, product, scope)
    with _GUARD:
        lock, count = _SLOTS.get(slot, (threading.Lock(), 0))
        _SLOTS[slot] = (lock, count + 1)
    try:
        with lock:
            yield
    finally:
        with _GUARD:
            lock, count = _SLOTS[slot]
            if count == 1:
                del _SLOTS[slot]
            else:
                _SLOTS[slot] = (lock, count - 1)


def character_preflight(brief, sheets, *, cast=None, wardrobe=()):
    """Check named, explicit facts before a paid render. A look change is not a new identity."""
    from little_crew.agent.roles.character_designer import explicit_appearance
    if not brief:
        return
    selected = {name_key(n) for n in cast or () if isinstance(n, str)}
    changed = {name_key(n) for n in wardrobe if isinstance(n, str)
               and (not isinstance(wardrobe, dict) or wardrobe[n])}
    names = [s.get("name") for s in sheets if isinstance(s, dict) and isinstance(s.get("name"), str)]
    for sheet in sheets:
        if not isinstance(sheet, dict) or not isinstance(sheet.get("name"), str):
            continue
        name = sheet["name"]
        if cast is not None and name_key(name) not in selected:
            continue
        expected = explicit_appearance(name, brief, names)
        if not expected:
            continue
        actual = sheet.get("appearance") or {}
        if not isinstance(actual, dict):
            continue
        conflicts = []
        if expected.get("gender") and actual.get("gender") in ("男性", "女性") and actual["gender"] != expected["gender"]:
            conflicts.append("性别")
        if expected.get("age_band") == "成年" and actual.get("age_band") in ("儿童", "少年", "少女", "老年"):
            conflicts.append("年龄")
        if name_key(name) not in changed:
            for field, label in (("outfit", "服装"), ("outfit_accent", "配饰")):
                required, present = expected.get(field), actual.get(field)
                if (required and isinstance(present, str) and present and
                        not all(piece.replace("色", "") in present.replace("色", "") for piece in required.split("、"))):
                    conflicts.append(label)
        if conflicts:
            raise ValueError(f"「{name}」的{'、'.join(conflicts)}与创作简报不符，请先核对角色设定和定妆图。")


def resolve(series: Path, root: Path, product: str, key: dict, approved=(), *, catalog: dict | None = None,
            brief: str = "") -> dict | None:
    identity = key["identity"]
    expected = {}
    if product == "character.anchor_set" and brief:
        from little_crew.agent.roles.character_designer import explicit_appearance
        expected = explicit_appearance(identity, brief)
    if product == "character.anchor_set":
        anchors = series_characters.match_assets(approved, [identity], linked=())
        if anchors:
            asset = anchors[0]
            return {"value": {"image": asset["image"], "sheet": asset["sheet"]},
                    "exact": not key["change"], "episode": asset.get("episode"), "approved": True}
    rows = catalog if catalog is not None else series_bible.load(series / "assets", strict=True).get("assets", {})
    prefixes = [LABELS[product] + " · "]
    if product == "character.anchor_set":
        prefixes.append(LABELS[product] + "-")
    matches = []
    pinned_rows = []
    bound_scene = product == "scene.image" and "locationId" in key
    if bound_scene:
        pinned_rows = [row for row in rows.values()
                       if row.get("type") == product and row.get("kind") == "image"
                       and (row.get("continuity", {}).get("locationId"), row.get("continuity", {}).get("version"))
                       == (key["locationId"], key["version"])]
        if pinned_rows:
            rows = {row["id"]: row for row in sorted(pinned_rows, key=lambda row: (row["createdAt"], row["id"]))[:1]}
    for row in rows.values():
        if row.get("removed") or row.get("sourceAssetId") or row.get("type") != product or row.get("kind") != "image":
            continue
        metadata = row.get("continuity")
        if not metadata:
            title = row.get("title", "")
            matched_prefix = next((p for p in prefixes if title.startswith(p)), None)
            if not matched_prefix or title.endswith((" · 原图 A", " · 俯视图 B")):
                continue
            metadata = reference_key(product, title[len(matched_prefix):])
        if bound_scene:
            # Older archives were keyed by their heading. They can initialize v1 only.
            if "locationId" in metadata:
                if (metadata["locationId"], metadata["version"]) != (key["locationId"], key["version"]):
                    continue
            else:
                legacy = scene_binding(metadata["identity"])
                if key["version"] != 1 or not legacy or legacy["id"] != key["locationId"]:
                    continue
        elif metadata["identity"] != identity:
            continue
        value = row.get("continuityValue") or {"image": row["url"]}
        # An unapproved generated sheet can predate a correction to the shared brief.
        # Only reject a documented identity conflict, never a costume or camera change.
        if expected.get("gender"):
            previous = ((value.get("sheet") or {}).get("appearance") or {}).get("gender")
            if previous in ("女性", "男性") and previous != expected["gender"]:
                continue
        exact = bound_scene or row.get("continuity") == key
        try:
            for url in (value.get("image"), value.get("primaryImage"), value.get("topView")):
                if url:
                    media_path(root, url)
        except (OSError, ValueError):
            continue
        rank = ((not bool(metadata.get("locationId")), row["createdAt"], row["id"]) if bound_scene
                else (not exact, bool(metadata["change"]), metadata["style"] != key["style"],
                      row["episode"], row["createdAt"], row["id"]))
        matches.append((rank, {"value": value, "exact": exact, "episode": row["episode"],
                               **({"pinned": bool(metadata.get("locationId"))} if bound_scene else {})}))
    if pinned_rows and not matches:
        raise ValueError(f"系列场景 v{key['version']} 的参考图已移除或不可用，请恢复素材或选择其他结构版本")
    return min(matches, key=lambda item: item[0])[1] if matches else None


def frame_references(series: Path, root: Path, plan: dict, shot, wired: dict, preferred: list, *, brief: str = "") -> dict:
    result = {}
    style = plan["style"]
    cast = {name_key(name): name for name in shot.characters}
    wardrobe = {cast[key]: change for key, change in plan["wardrobe"].items() if key in cast}
    linked = set().union(*(series_characters.names_of(row.get("sheet", {})) for row in
                           [*wired.get("character.anchor_set", []), *preferred]))
    characters = []
    for name in cast.values():
        if name.casefold() not in linked:
            key = reference_key("character.anchor_set", name, style=style, change=wardrobe.get(name, ""))
            if match := resolve(series, root, "character.anchor_set", key, brief=brief):
                character_preflight(brief, [match["value"].get("sheet")], cast=[name], wardrobe=wardrobe)
                characters.append({"name": name, "image": match["value"]["image"]})
    if characters:
        result["characters"] = characters
    if not wired.get("scene.image") and plan["scene"]["identity"]:
        if match := resolve(series, root, "scene.image", plan["scene"]):
            value = match["value"]
            result["scene"] = {"image": value.get("primaryImage") or value["image"], "change": plan["scene"]["change"]}
    linked_props = {(row.get("prop") or {}).get("propId") for row in wired.get("prop.image", [])}
    props = []
    for prop in shot_prop_refs(shot.as_dict()):
        if prop["propId"] not in linked_props:
            key = reference_key("prop.image", prop["prop"], style=style)
            if match := resolve(series, root, "prop.image", key):
                props.append({"image": match["value"]["image"], "prop": {"propId": prop["propId"], "name": prop["prop"]}})
    if props:
        result["props"] = props
    return result
