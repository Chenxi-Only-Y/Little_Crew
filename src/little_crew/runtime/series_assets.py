"""Durable catalog of the products delivered by each series' canvas."""

from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from math import isfinite

from little_crew.runtime import series_bible, series_characters
from little_crew.runtime.node_workflow_media import media_path

#: 只有这些是跨集共享的“资产图”；其余产物只留在画布/成片里，不自动进资产库。
AUTO_ARCHIVE_TYPES = frozenset({"character.anchor_set", "scene.image", "prop.image"})


def _canvas_image(url: str, media_root: Path) -> str:
    match = re.fullmatch(r"/v1/canvas-images/([a-f0-9]{32}\.(?:png|jpg|webp))", url)
    if not match:
        return url
    from PIL import Image
    from little_crew.runtime.storage_cleanup import read_media

    root = media_root.parent / "_canvas_images"
    source = read_media(root, match[1])
    if source is None:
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


def _family(row: dict) -> str:
    """A media revision is independent of a location's geometry version."""
    key = row.get("continuity") or {}
    subject = key.get("locationId") or key.get("identity")
    if not subject:
        return row["id"]
    return hashlib.sha256(json.dumps([row["type"], subject], ensure_ascii=False).encode()).hexdigest()


def _index(rows: dict) -> dict:
    # Old libraries have neither a family nor a revision. Never infer identity from a mutable title.
    counters = {}
    for row in sorted(rows.values(), key=lambda r: (r.get("createdAt", 0), r.get("id", ""))):
        if not row.get("id") or row.get("removed"):
            continue
        family = row.setdefault("familyId", _family(row))
        number = row.setdefault("revision", counters.get(family, 0) + 1)
        counters[family] = max(number, counters.get(family, 0))
    return counters


def _merge_records(data: dict, records: dict) -> None:
    rows = data.setdefault("assets", {})
    counters = _index(rows)
    latest = data.setdefault("assetRevisions", {})
    bound_urls = {row.get("url") for row in rows.values() if row.get("continuity", {}).get("locationId")}
    for key, record in records.items():
        # A legacy browser import has no binding. Do not duplicate a location reference.
        if (record["type"] == "scene.image" and record.get("url") and record["url"] in bound_urls
                and not record.get("continuity") and not record.get("sourceAssetId")):
            continue
        if key in rows:
            row = rows[key]
            if "continuity" in record and not row.get("removed") and "continuity" not in row:
                row.update(continuity=record["continuity"], continuityValue=record["continuityValue"])
                row.pop("familyId", None)
                row.pop("revision", None)
            else:
                continue
        else:
            row = rows[key] = record
        family = row.setdefault("familyId", _family(row))
        number = max(counters.get(family, 0), latest.get(family, 0)) + 1
        row["revision"] = latest[family] = number


def set_favorite(series: Path, media_root: Path, key: str, enabled: bool) -> None:
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{64}", key) or type(enabled) is not bool:
        raise ValueError("收藏参数无效")
    if len(key) == 32 and not any(c["id"] == key for c in series_characters.list_assets(series, media_root)):
        raise ValueError("定妆版本不存在")

    def merge(data):
        item = data.get("assets", {}).get(key)
        if len(key) == 64 and (not item or item.get("removed")):
            raise ValueError("资产不存在或已删除")
        favorites = set(data.get("favorites", []))
        if enabled:
            favorites.add(key)
        else:
            favorites.discard(key)
        data["favorites"] = sorted(favorites)

    series_bible.locked_merge(series / "assets", merge, strict=True)


def transfer_media(series: Path, root: Path, body: dict) -> dict:
    """Only an explicit transfer copies an item across project catalogs. No prompts or bindings travel."""
    shared = root.parent / "_local_library"
    take = "takeId" in body
    source, destination = (shared, series) if take else (series, shared)
    key = body.get("takeId" if take else "shareId")
    if not isinstance(key, str) or not re.fullmatch(r"[a-f0-9]{32}|[a-f0-9]{64}", key):
        raise ValueError("素材编号无效")
    catalog = list_assets(source, root)
    row = next((a for a in (*catalog["assets"], *catalog["characters"]) if a["id"] == key), None)
    if not row or row.get("kind") == "document":
        raise ValueError("只能转入现有的图片、视频和音频")
    url = row.get("url") or row.get("image")
    title = row.get("title") or (row["sheet"]["name"] + " · " + row["label"])
    return import_media(destination, root, {"episode": body.get("episode") if take else "本机公共",
                         "media": url.rsplit("/", 1)[-1], "title": title})


def cut_video(series: Path, root: Path, body: dict, ffmpeg: str | None) -> dict:
    """Clip only an existing series video. Preserve the full source and its metadata."""
    from little_crew.runtime.edit_timeline import _probe
    from little_crew.runtime.node_workflow_media import ffmpeg_run, publish_media

    key, start, end = (body.get(k) for k in ("clipId", "start", "end"))
    if not ffmpeg:
        raise ValueError("请安装 FFmpeg 后再截取动作")
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("视频编号无效")
    source = series_bible.load(series / "assets", strict=True).get("assets", {}).get(key, {})
    if source.get("removed") or source.get("kind") != "video":
        raise ValueError("请先将视频存入当前系列")
    if any(type(n) not in (float, int) or not 0 <= n <= 1800 or not isfinite(n) for n in (start, end)) or end - start < 0.2:
        raise ValueError("请设置至少 0.2 秒的片段")
    path = media_path(root, source["url"])
    formats = "mov,mp4,m4a,3gp,3g2,mj2"
    duration, video, _ = _probe(ffmpeg, path, formats=formats)
    if not video or end > duration + 0.05:
        raise ValueError("片段超出原视频时长")
    with TemporaryDirectory(dir=root) as directory:
        clip = Path(directory) / "action.mp4"
        ffmpeg_run(ffmpeg, ["-format_whitelist", formats, "-ss", str(start), "-i", str(path),
                            "-t", str(end - start), "-map", "0:v:0", "-map", "0:a:0?",
                            "-c:v", "libx264", "-threads", "2", "-preset", "veryfast", "-pix_fmt", "yuv420p",
                            "-c:a", "aac", "-movflags", "+faststart", str(clip)])
        seconds, video, _ = _probe(ffmpeg, clip, formats=formats)
        if not video or seconds <= 0:
            raise ValueError("未截取到画面")
        url = publish_media(root, clip, ".mp4")
    return import_media(series, root, {"title": body.get("title"), "episode": body.get("episode"),
                        "media": url.rsplit("/", 1)[-1], "versionOf": key},
                        clip_info={"start": start, "end": end, "seconds": seconds})


def import_media(series: Path, root: Path, body: dict, *, clip_info: dict | None = None) -> dict:
    """Import a validated workspace upload. Only identical files in the same family are duplicates."""
    media, title, episode = (body.get(k) for k in ("media", "title", "episode"))
    if not isinstance(media, str) or not re.fullmatch(r"[a-f0-9]{32}\.(png|mp4|wav)", media):
        raise ValueError("请选择已上传的图片、视频或音频")
    if not isinstance(title, str) or not 0 < len(title.strip()) <= 240 or not isinstance(episode, str) or not 0 < len(episode) <= 80:
        raise ValueError("资产名称或来源集无效")
    path = media_path(root, media)
    kind = {".png": "image", ".mp4": "video", ".wav": "audio"}[path.suffix]
    with path.open("rb") as stream:
        fingerprint = hashlib.file_digest(stream, "sha256").hexdigest()
    parent = body.get("versionOf")
    if parent is not None and (not isinstance(parent, str) or not re.fullmatch("[a-f0-9]{64}", parent)):
        raise ValueError("版本来源无效")
    result = {}

    def merge(data):
        rows = data.setdefault("assets", {})
        _index(rows)
        source = rows.get(parent)
        if parent is not None and (not source or source.get("removed") or source["kind"] != kind):
            raise ValueError("新版本必须与原资产类型相同且属于当前系列")
        product = source["type"] if source else "canvas." + kind
        family = source["familyId"] if source else None
        for item in rows.values():
            if (not item.get("removed") and item["type"] == product and item.get("kind") == kind
                    and (family is None or item["familyId"] == family)
                    and (item.get("contentHash") == fingerprint or item.get("url") == "/v1/workflow-media/" + media)):
                try:
                    media_path(root, item["url"])
                except ValueError:
                    continue
                result.update(id=item["id"], duplicate=True, revision=item["revision"])
                return
        url = "/v1/workflow-media/" + media
        key = hashlib.sha256(url.encode()).hexdigest()
        # Explicit re-import keeps every prior removal intact.
        while key in rows:
            if not rows[key].get("removed") and rows[key]["type"] == product and (
                    not family or rows[key]["familyId"] == family):
                result.update(id=key, duplicate=True, revision=rows[key]["revision"])
                return
            key = hashlib.sha256((key + "#import").encode()).hexdigest()
        record = {"id": key, "type": product, "kind": kind, "title": title.strip(), "episode": episode,
                  "url": url, "contentHash": fingerprint, "createdAt": time.time()}
        if source:
            # A manual file is a candidate, never an implicit replacement for a pinned set.
            record.update(familyId=family, sourceAssetId=parent)
            if clip_info:
                record["clip"] = clip_info
        _merge_records(data, {key: record})
        result.update(id=key, duplicate=False, revision=record["revision"])

    series_bible.locked_merge(series / "assets", merge, strict=True)
    return result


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
                if product == "scene.image" and continuity and continuity.get("locationId"):
                    identity += f"#{continuity['locationId']}:v{continuity['version']}"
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
        _merge_records(data, records)

    series_bible.locked_merge(series / "assets", merge, strict=True)


def archived_characters(series, ids):
    """Resolve explicit, series-scoped archive references without promoting them to preferred looks."""
    rows = series_bible.load(series / "assets", strict=True).get("assets", {})
    resolved = {}
    for key in ids:
        item = rows.get(key) or {}
        sheet = (item.get("continuityValue") or {}).get("sheet") or {}
        if (item.get("removed") or item.get("type") != "character.anchor_set"
                or item.get("kind") != "image" or not sheet.get("name") or not item.get("url")):
            raise ValueError("请选择当前系列中带人物设定的角色参考图，场景和道具不能用作人物。")
        resolved[key] = {"id": key, "image": item["url"], "sheet": sheet,
                         "preferred": False, "label": item["title"], "version": item.get("revision", 1),
                         "episode": item.get("episode", "")}
    return resolved


def list_assets(series: Path, media_root: Path) -> dict:
    ledger = series_bible.load(series / "assets", strict=True)
    rows = ledger.get("assets", {})
    _index(rows)
    favorites = set(ledger.get("favorites", []))
    characters = series_characters.list_assets(series, media_root, include_removed=True)
    approved_images = {image for row in characters for image in (row["image"], row.get("originImage")) if image}
    entries = [{**{key: value for key, value in row.items() if key not in ("value", "file", "continuity", "continuityValue", "contentHash")},
                **({"favorite": True} if row["id"] in favorites else {}),
                **({"variant": row["continuity"]["change"]} if row.get("continuity", {}).get("change") else {}),
                **({"sceneId": row["continuity"]["locationId"], "sceneVersion": row["continuity"]["version"]}
                   if row.get("continuity", {}).get("locationId") else {})}
               for row in rows.values()
               if not row.get("removed") and row.get("url") not in approved_images]
    scene_versions = {}
    for entry in entries:
        if "sceneId" in entry:
            location = entry["sceneId"]
            scene_versions[location] = max(scene_versions.get(location, 1), entry["sceneVersion"])
    for key in ledger.get("sceneGeometry", {}):
        location, version = key.split(":v", 1)
        scene_versions[location] = max(scene_versions.get(location, 1), int(version))
    return {**({"profiles": ledger["profiles"]} if ledger.get("profiles") else {}),
            "assets": sorted(entries, key=lambda row: row["createdAt"], reverse=True), "sceneVersions": scene_versions,
            "characters": [dict(row, favorite=True) if row["id"] in favorites else row
                           for row in characters if not row.get("removed")]}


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
            _index(rows)
            item = rows[key]
            if item.get("familyId"):
                family = item["familyId"]
                latest = data.setdefault("assetRevisions", {})
                latest[family] = max(latest.get(family, 0), item["revision"])
            # Keep the binding without its URL. Never replace a missing master silently.
            marker = {"removed": True}
            if item.get("continuity", {}).get("locationId"):
                marker.update({field: item[field] for field in ("id", "type", "kind", "createdAt", "continuity")})
            rows[key] = marker
            data["favorites"] = [asset for asset in data.get("favorites", []) if asset != key]

    series_bible.locked_merge(series / "assets", merge, strict=True)
