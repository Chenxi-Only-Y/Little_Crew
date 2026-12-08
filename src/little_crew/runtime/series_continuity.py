"""Visual identities and variants shared by the episode canvases of one series."""

from __future__ import annotations

import re
import threading
import unicodedata
from contextlib import contextmanager
from pathlib import Path

from little_crew.agent.shot_direction import shot_prop_refs
from little_crew.runtime import series_bible, series_characters
from little_crew.runtime.node_workflow_media import media_path

LABELS = {"character.anchor_set": "角色参考图", "scene.image": "场景参考图", "prop.image": "道具参考图"}
_TIME = re.compile(r"(?:入夜|日间|白天|日景|夜景|夜晚|夜间|夜|日|黄昏|清晨|深夜|午后|傍晚|凌晨|雨夜|晴天|阴天|雨天|夜雨|下雨|雪天|大雾)")
_WARDROBE = re.compile(r"^\s*(?:[\[【]换装[\]】]\s*@?(?P<tag>[^\s：:]+)[\s：:]+|@?(?P<name>[^\s：:，。]+)\s*(?:换上|换穿|改穿|换成|换了身))\s*(?P<clothes>[^。；;\n]{1,140})")
_GUARD = threading.Lock()
_SLOTS: dict[tuple[Path, str, str], tuple[threading.Lock, int]] = {}


def name_key(name: str) -> str:
    return "".join(unicodedata.normalize("NFKC", name).casefold().split())


def wardrobe_states(scenes: list[dict]) -> dict[str, dict[str, str]]:
    """Carry explicit changes forward inside this episode, starting at their scene."""
    current = {}
    results = {}
    for scene in scenes:
        cast = {name_key(name) for name in scene["characters"]}
        for line in re.split(r"[。；;\n]", scene["text"]):
            match = _WARDROBE.match(line)
            if match and (name := name_key(match["tag"] or match["name"])) in cast:
                current[name] = match["clothes"].split("，", 1)[0].strip()
        results[scene["id"]] = dict(current)
    return results


def reference_key(product: str, name: str, *, style: str = "", change: str = "") -> dict:
    if product == "scene.image":
        parts = [part.strip() for part in re.split(r"[·•|]", name)]
        conditions = []
        while len(parts) > 1 and _TIME.fullmatch(parts[-1]):
            conditions.insert(0, parts.pop())
        name = "·".join(parts)
        change = " · ".join([*conditions, change] if change else conditions)
        if name in ("开场", "新场景", "未命名场景") or name.isdecimal():
            name = ""
    return {"identity": name_key(name), "style": name_key(style), "change": change}


@contextmanager
def asset_slot(series: Path, product: str, key: dict):
    """Only workers producing the same identity wait for its first usable asset."""
    slot = (series, product, key["identity"])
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


def resolve(series: Path, root: Path, product: str, key: dict, approved=()) -> dict | None:
    identity = key["identity"]
    if product == "character.anchor_set":
        anchors = series_characters.match_assets(approved, [identity], linked=())
        if anchors:
            asset = anchors[0]
            return {"value": {"image": asset["image"], "sheet": asset["sheet"]},
                    "exact": not key["change"], "episode": asset.get("episode"), "approved": True}
    rows = series_bible.load(series / "assets", strict=True).get("assets", {})
    prefixes = [LABELS[product] + " · "]
    if product == "character.anchor_set":
        prefixes.append(LABELS[product] + "-")
    matches = []
    for row in rows.values():
        if row.get("removed") or row.get("type") != product or row.get("kind") != "image":
            continue
        metadata = row.get("continuity")
        if not metadata:
            title = row.get("title", "")
            matched_prefix = next((p for p in prefixes if title.startswith(p)), None)
            if not matched_prefix or title.endswith((" · 原图 A", " · 俯视图 B")):
                continue
            metadata = reference_key(product, title[len(matched_prefix):])
        if metadata["identity"] != identity:
            continue
        value = row.get("continuityValue") or {"image": row["url"]}
        exact = row.get("continuity") == key
        try:
            for url in (value.get("image"), value.get("primaryImage"), value.get("topView")):
                if url:
                    media_path(root, url)
        except (OSError, ValueError):
            continue
        rank = (not exact, bool(metadata["change"]), metadata["style"] != key["style"],
                row["episode"], row["createdAt"], row["id"])
        matches.append((rank, {"value": value, "exact": exact, "episode": row["episode"]}))
    return min(matches, key=lambda item: item[0])[1] if matches else None


def frame_references(series: Path, root: Path, plan: dict, shot, wired: dict, preferred: list) -> dict:
    result = {}
    style = plan["style"]
    cast = {name_key(name): name for name in shot.characters}
    wardrobe = {cast[key]: change for key, change in plan["wardrobe"].items() if key in cast}
    if wardrobe:
        result["wardrobe"] = wardrobe
    linked = set().union(*(series_characters.names_of(row.get("sheet", {})) for row in
                           [*wired.get("character.anchor_set", []), *preferred]))
    characters = []
    for name in cast.values():
        if name.casefold() not in linked:
            key = reference_key("character.anchor_set", name, style=style, change=wardrobe.get(name, ""))
            if match := resolve(series, root, "character.anchor_set", key):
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
