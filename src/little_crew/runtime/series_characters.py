"""Approved character references shared by the episodes of one series."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Iterable, Mapping
from uuid import uuid4

from little_crew.agent.roles.character_designer import character_id_for
from little_crew.runtime import series_bible
from little_crew.runtime.node_workflow_media import FRAME_ID, media_path, publish_media


def _field(value: Any, maximum: int) -> str:
    if not isinstance(value, str) or len(value) > maximum:
        raise ValueError("人物资料字段无效或过长")
    return value.strip()


def _name_key(name: str) -> str:
    return name.strip().lstrip("@").casefold()


def names_of(sheet: Mapping[str, Any]) -> set[str]:
    return {_name_key(value) for value in (sheet.get("name", ""), sheet.get("characterId", ""),
                                           *sheet.get("aliases", [])) if value}


def list_assets(series_dir: Path, media_root: Path, *, include_removed: bool = False) -> list[dict]:
    rows = series_bible.load(series_dir, strict=True).get("characterAssets", [])
    available = []
    for row in rows:
        if row.get("removed") and not include_removed:
            continue
        try:
            media_path(media_root, row["image"])
        except ValueError:
            continue
        available.append(row)
    return available


def save_asset(series_dir: Path, media_root: Path, body: Mapping[str, Any]) -> dict:
    image = _field(body.get("image"), 100)
    if not FRAME_ID.fullmatch(image.removeprefix("/v1/workflow-media/")):
        raise ValueError("请选择已上传或已生成的角色参考图")
    source = media_path(media_root, image)
    with source.open("rb") as handle:
        image_hash = hashlib.file_digest(handle, "sha256").hexdigest()
    raw = body.get("sheet")
    if not isinstance(raw, dict):
        raise ValueError("缺少人物资料")
    name = _field(raw.get("name"), 80).lstrip("@").strip()
    if not name:
        raise ValueError("请填写角色名")
    aliases = raw.get("aliases", [])
    if not isinstance(aliases, list) or len(aliases) > 30:
        raise ValueError("最多可填写 30 个别名")
    aliases = list(dict.fromkeys(alias for value in aliases if (alias := _field(value, 80).lstrip("@").strip())
                                 and _name_key(alias) != _name_key(name)))
    appearance = raw.get("appearance", {})
    if not isinstance(appearance, dict) or len(appearance) > 20:
        raise ValueError("角色外观字段无效")
    sheet = {
        "name": name, "characterId": character_id_for(name), "kind": "character.sheet", "aliases": aliases,
        "appearance": {_field(key, 50): _field(value, 500) for key, value in appearance.items()},
        "promptFragment": _field(raw.get("promptFragment", ""), 4000),
    }
    label = _field(body.get("label", ""), 80)
    card = raw.get("designCard")
    if isinstance(card, dict) and card.get("mode") in ("clean", "dream") and card.get("name") == name:
        from little_crew.runtime.character_skills import compile_prompt
        if card.get("appearance") == sheet["promptFragment"]:
            compile_prompt(card, card["mode"])
            sheet["designCard"] = {k: card[k] for k in (
                "mode", "name", "appearance", "age", "genre", "identity", "iris", "skin", "face", "styling",
                "uniform", "gender", "contrast", "profile") if k in card}
    episode = _field(body.get("episode"), 80)
    if not episode:
        raise ValueError("缺少来源集号")
    source_asset_id = _field(body.get("sourceAssetId", ""), 32)
    saved: dict[str, Any] = {}

    def merge(data: dict) -> None:
        rows = data.setdefault("characterAssets", [])
        versions = [row for row in rows if _name_key(row["sheet"]["name"]) == _name_key(name)]
        if source_asset_id and not any(row["id"] == source_asset_id for row in versions):
            raise ValueError("改图来源必须属于本系列的同一角色")
        for row in versions:
            if (not row.get("removed") and row["imageHash"] == image_hash and row["sheet"] == sheet and row["label"] == (label or row["label"])
                    and row.get("sourceAssetId", "") == source_asset_id):
                try:
                    media_path(media_root, row["image"])
                except ValueError:
                    row["image"] = publish_media(media_root, source, ".png")
                saved.update(row)
                return
        version = max((row["version"] for row in versions), default=0) + 1
        saved.update(id=uuid4().hex, image=publish_media(media_root, source, ".png"), imageHash=image_hash,
                     originImage="/v1/workflow-media/" + source.name,
                     sheet=sheet, episode=episode, label=label or f"定妆 {version}",
                     version=version, preferred=not any(not row.get("removed") for row in versions))
        if source_asset_id:
            saved["sourceAssetId"] = source_asset_id
        rows.append(dict(saved))

    series_bible.locked_merge(series_dir, merge, strict=True)
    return saved


def set_preferred(series_dir: Path, media_root: Path, asset_id: Any) -> None:
    def merge(data: dict) -> None:
        rows = data.get("characterAssets", [])
        asset = next((row for row in rows if row["id"] == asset_id), None)
        if asset is None or asset.get("removed"):
            raise ValueError("当前系列没有这份人物资产")
        media_path(media_root, asset["image"])
        who = _name_key(asset["sheet"]["name"])
        for row in rows:
            if _name_key(row["sheet"]["name"]) == who:
                row["preferred"] = row["id"] == asset_id

    series_bible.locked_merge(series_dir, merge, strict=True)


def remove_asset(series_dir: Path, asset_id: str) -> None:
    def merge(data: dict) -> None:
        rows = data.get("characterAssets", [])
        asset = next((row for row in rows if row["id"] == asset_id), None)
        if asset is None:
            raise ValueError("当前资产库没有这份角色参考")
        alternatives = [row for row in rows if row is not asset and not row.get("removed")
                        and _name_key(row["sheet"]["name"]) == _name_key(asset["sheet"]["name"])]
        if asset["preferred"] and alternatives:
            max(alternatives, key=lambda row: row["version"])["preferred"] = True
        asset.update(removed=True, preferred=False)

    series_bible.locked_merge(series_dir, merge, strict=True)


def match_assets(assets: Iterable[dict], characters: Iterable[str], *, linked: Iterable[Mapping[str, Any]]) -> list[dict]:
    """An exact name wins over aliases; an ambiguous alias never picks a face."""
    defaults = [asset for asset in assets if asset["preferred"]]
    sheets = [item.get("sheet") or {} for item in linked]
    linked_names = {_name_key(sheet.get("name", "")) for sheet in sheets}
    covered = set().union(*(names_of(sheet) for sheet in sheets))
    matches = {}
    for character in characters:
        who = _name_key(character)
        if not who or who in linked_names:
            continue
        hits = [asset for asset in defaults if _name_key(asset["sheet"]["name"]) == who]
        if not hits:
            if who in covered:
                continue
            hits = [asset for asset in defaults if who in names_of(asset["sheet"])]
        if len(hits) == 1 and _name_key(hits[0]["sheet"]["name"]) not in linked_names:
            matches[hits[0]["id"]] = hits[0]
    return list(matches.values())
