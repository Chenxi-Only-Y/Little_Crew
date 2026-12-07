"""Durable catalog of the products delivered by each series' canvas."""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from little_crew.runtime import series_bible, series_characters
from little_crew.runtime.node_workflow_media import media_path

#: 只有这些是跨集共享的“资产图”；其余产物只留在画布/成片里，不自动进资产库。
AUTO_ARCHIVE_TYPES = frozenset({"character.anchor_set", "scene.image", "prop.image"})


def _canvas_image(url: str, media_root: Path) -> str:
    match = re.fullmatch(r"/v1/canvas-images/([a-f0-9]{32}\.(?:png|jpg|webp))", url)
    if not match:
        return url
    from PIL import Image

    root = media_root.parent / "_canvas_images"
    source = (root / match[1]).resolve()
    if not source.is_relative_to(root) or not source.is_file():
        raise ValueError("画布图片不可用")
    name = hashlib.sha256(url.encode()).hexdigest()[:32] + ".png"
    target = media_root / name
    if not target.is_file():
        media_root.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=media_root) as directory, Image.open(source) as image:
            temporary = Path(directory) / name
            image.convert("RGB").save(temporary, "PNG")
            temporary.replace(target)
    return "/v1/workflow-media/" + name


def archive(series: Path, media_root: Path, episode: str, entries: list[dict], *, project_root: Path | None = None,
            continuity: dict | None = None, auto: bool = False) -> None:
    if not isinstance(episode, str) or not 0 < len(episode) <= 80 or not isinstance(entries, list) or len(entries) > 128:
        raise ValueError("资产来源无效")
    if auto:
        entries = [entry for entry in entries if isinstance(entry, dict) and entry.get("type") in AUTO_ARCHIVE_TYPES]
        if not entries:
            return
    records = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("资产条目无效")
        title, product, value = entry.get("title"), entry.get("type"), entry.get("value")
        if (not isinstance(title, str) or not title.strip() or len(title) > 240
                or not isinstance(product, str) or not re.fullmatch(r"[a-z][a-z0-9_.-]{0,79}", product)):
            raise ValueError("产物名称或类型无效")
        if value is None:
            continue
        project_file = None
        if project_root and product == "previs.project":
            path = Path(value["path"]).resolve()
            if path.suffix != ".blend" or not path.is_relative_to(project_root) or not path.is_file():
                raise ValueError("白模工程文件无效")
            project_file = path.relative_to(project_root).as_posix()
        media = {kind: value[kind] for kind in ("image", "video", "audio")
                 if isinstance(value, dict) and isinstance(value.get(kind), str)}
        outputs = media.items() if media else [("document", value)]
        for kind, output in outputs:
            if kind != "document":
                try:
                    if kind == "image":
                        output = _canvas_image(output, media_root)
                    media_path(media_root, output)
                except (OSError, ValueError):
                    continue
                url = "/v1/workflow-media/" + output.rsplit("/", 1)[-1]
                if not url.endswith({"image": ".png", "video": ".mp4", "audio": ".wav"}[kind]):
                    continue
                identity = url
            else:
                identity = json.dumps([episode, product, project_file or output], sort_keys=True, ensure_ascii=False)
            key = hashlib.sha256(identity.encode()).hexdigest()
            record = {"id": key, "kind": kind, "title": title, "type": product, "episode": episode,
                      "createdAt": time.time()}
            if project_file:
                record.update(file=project_file, format="blend")
            elif kind == "document":
                record["value"] = output
            else:
                record["url"] = url
                if kind == "image" and continuity:
                    record["continuity"] = continuity
                    record["continuityValue"] = {key: value[key] for key in
                                                 ("sheet", "viewGrid", "primaryImage", "topView", "scene") if key in value}
                    record["continuityValue"]["image"] = url
                if kind == "video" and media.get("image", "").startswith("/v1/workflow-media/"):
                    record["poster"] = media["image"]
            records.setdefault(key, record)
    if not records:
        return

    def merge(data: dict) -> None:
        rows = data.setdefault("assets", {})
        for key, record in records.items():
            row = rows.setdefault(key, record)
            if "continuity" in record and not row.get("removed") and "continuity" not in row:
                row.update(continuity=record["continuity"], continuityValue=record["continuityValue"])

    series_bible.locked_merge(series / "assets", merge, strict=True)


def list_assets(series: Path, media_root: Path) -> dict:
    rows = series_bible.load(series / "assets", strict=True).get("assets", {})
    characters = series_characters.list_assets(series, media_root, include_removed=True)
    approved_images = {image for row in characters for image in (row["image"], row.get("originImage")) if image}
    entries = [{key: value for key, value in row.items() if key not in ("value", "file", "continuity", "continuityValue")}
               for row in rows.values()
               if not row.get("removed") and row.get("url") not in approved_images]
    return {"assets": sorted(entries, key=lambda row: row["createdAt"], reverse=True),
            "characters": [row for row in characters if not row.get("removed")]}


def document(series: Path, key: str):
    row = series_bible.load(series / "assets", strict=True).get("assets", {}).get(key, {})
    return row.get("value") if not row.get("removed") else None


def project_file(series: Path, key: str, project_root: Path) -> Path | None:
    row = series_bible.load(series / "assets", strict=True).get("assets", {}).get(key, {})
    if not row.get("file") or row.get("removed"):
        return None
    path = (project_root / row["file"]).resolve()
    return path if path.suffix == ".blend" and path.is_relative_to(project_root) and path.is_file() else None


def rename(series: Path, key: object, title: object) -> None:
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{64}", key):
        raise ValueError("资产标识无效")
    if not isinstance(title, str) or not title.strip() or len(title.strip()) > 240:
        raise ValueError("资产名称须为 1–240 字")

    def merge(data: dict) -> None:
        rows = data.setdefault("assets", {})
        row = rows.get(key)
        if not row or row.get("removed"):
            raise ValueError("资产不存在或已删除")
        rows[key] = {**row, "title": title.strip()}

    series_bible.locked_merge(series / "assets", merge, strict=True)


def remove(series: Path, key: object) -> None:
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{64}", key):
        raise ValueError("资产标识无效")
    if len(key) == 32:
        series_characters.remove_asset(series, key)
        return

    def merge(data: dict) -> None:
        rows = data.setdefault("assets", {})
        if key in rows:
            rows[key] = {"removed": True}

    series_bible.locked_merge(series / "assets", merge, strict=True)
