"""Immutable node media snapshots, separate from the replaceable execution cache."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from little_crew.runtime.engine_node_cache import fingerprint
from little_crew.runtime.node_workflow_media import media_path

PRODUCTS = {"shot.image", "shot.video", "scene.image", "character.anchor_set", "prop.image", "cover.image"}
MAX_REPAIRS = 2


def _digest(value) -> str:
    return sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def version_folder(cache: Path, board: str, node: dict) -> Path:
    if not board or node["output"] not in PRODUCTS:
        raise ValueError("此画布或产物没有媒体版本")
    subject = (node.get("shotIdentity") or {}).get("id") or (node.get("prop") or {}).get("propId")
    folder = cache / "media_versions" / _digest([board, node["id"], node["output"], subject])[:32]
    # Windows may reject the 64-character revision filename even if the directory exists.
    if os.name == "nt" and len(str(folder.absolute())) + 85 >= 260:
        absolute = str(folder.resolve())
        prefix = "\\\\?\\"
        if not absolute.startswith(prefix):
            return Path(prefix + ("UNC\\" + absolute[2:] if absolute.startswith("\\\\") else absolute))
    return folder


def _payload(row: dict) -> dict:
    # Keep existing version IDs readable. Identical pixels must not reset a new repair chain.
    payload = {k: row[k] for k in ("type", "value", "fingerprint")}
    if row.get("repairSchema") == 1:
        payload.update(repairSchema=1, repairFrom=row["repairFrom"], attempt=row["attempt"],
                       repairCheck=row.get("repairCheck"))
    return payload


def save(cache: Path, media: Path, board: str, node: dict, result: dict, run_id: str,
         *, repair_from: str = "", attempt: int = 0) -> str:
    folder = version_folder(cache, board, node)
    value = result.get("value")
    field = "video" if node["output"] == "shot.video" else "image"
    if (result.get("status") != "ready" or result.get("type") != node["output"] or not isinstance(value, dict)
            or not isinstance(value.get(field), str) or not value[field].startswith("/v1/workflow-media/")):
        raise ValueError("只有生成成功的本地媒体可以存入版本")
    identity = (node.get("shotIdentity") or {}).get("id")
    if identity and identity != (value.get("shotId") or (value.get("shot") or {}).get("shotId")):
        raise ValueError("镜头与所选版本不一致")
    media_path(media, value[field])
    row = {"type": node["output"], "value": value, "fingerprint": fingerprint(value, media),
           "runId": run_id, "evidence": result.get("evidence", {}), "costCny": result.get("costCny"),
           "seconds": result.get("seconds"), "attempt": attempt, "repairFrom": repair_from}
    if repair_from and re.fullmatch("[a-f0-9]{64}", repair_from):
        row["repairSchema"] = 1
        if result.get("repairCheck"):
            row["repairCheck"] = result["repairCheck"]
    if not result.get("cacheHit") and value.get("generationDetails"):
        # Save explicit controls only. Never replay source material, model IDs or review flags.
        fields = ("videoResolution", "audioPolicy") if field == "video" else ("width", "height", "steps", "seed", "negativePrompt")
        params = node.get("params", {})
        row["settings"] = {k: params[k] for k in fields if k in params}
    key = _digest(_payload(row))
    dest = folder / (key + ".json")
    # A cached render has no repair envelope. Recover its original lineage within
    # this board and node, never turn a recheck into a new zero-attempt version.
    if result.get("cacheHit") and not repair_from and not dest.exists():
        previous = []
        for path in folder.glob("*.json"):
            try:
                record = json.loads(path.read_text(encoding="utf-8"))
                if (record.get("repairSchema") == 1 and record.get("type") == row["type"]
                        and record.get("fingerprint") == row["fingerprint"] and record.get("value") == value
                        and _digest(_payload(record)) == path.stem):
                    previous.append((record["attempt"], path.stem))
            except (AttributeError, OSError, KeyError, TypeError, ValueError):
                continue
        if previous:
            result["repairAttempt"], revision = max(previous)
            if node["output"] == "shot.video":
                prior = read(cache, media, board, node, revision)
                if prior.get("repairCheck"):
                    result["repairCheck"] = prior["repairCheck"]
            return revision
    if dest.is_file():
        result["repairAttempt"] = read(cache, media, board, node, key)["attempt"]
    else:
        folder.mkdir(parents=True, exist_ok=True)
        tmp = None
        try:
            with NamedTemporaryFile("w", encoding="utf-8", dir=folder, delete=False) as stream:
                tmp = Path(stream.name)
                json.dump(row, stream, ensure_ascii=False, allow_nan=False)
            if not dest.exists():
                os.replace(tmp, dest)
        finally:
            if tmp:
                tmp.unlink(missing_ok=True)
    return key


def read(cache: Path, media: Path, board: str, node: dict, key: str) -> dict:
    if not isinstance(key, str) or not re.fullmatch("[a-f0-9]{64}", key):
        raise ValueError("媒体版本编号无效")
    path = version_folder(cache, board, node) / (key + ".json")
    try:
        row = json.loads(path.read_text(encoding="utf-8"))
        if (row["type"] != node["output"] or _digest(_payload(row)) != key
                or fingerprint(row["value"], media) != row["fingerprint"]):
            raise ValueError("版本校验失败")
        return row
    except (OSError, KeyError, TypeError, ValueError) as exc:
        raise ValueError("所选版本已失效或媒体已变更，请重新选择") from exc


def history(cache: Path, board: str, node: dict, offset: int = 0) -> dict:
    folder = version_folder(cache, board, node)
    if type(offset) is not int or offset < 0:
        raise ValueError("版本页码无效")
    entries = sorted(folder.glob("*.json"), key=lambda p: (p.stat().st_mtime_ns, p.name), reverse=True)
    rows = []
    for path in entries[offset:offset + 16]:
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            if row["type"] == node["output"] and _digest(_payload(row)) == path.stem:
                rows.append({**row, "id": path.stem, "created": int(path.stat().st_mtime * 1000)})
        except (OSError, KeyError, TypeError, ValueError):
            continue
    return {"versions": rows, "total": len(entries)}


def next_attempt(row: dict) -> int:
    if row.get("attempt", 0) >= MAX_REPAIRS:
        raise ValueError("本轮已返工两次，请人工调整素材或镜头")
    return row.get("attempt", 0) + 1


def repair_attempt(row: dict) -> int:
    attempt = next_attempt(row)
    if not any((row["value"].get(k) or {}).get("verdict") in ("revise", "reject")
               for k in ("visualReview", "consistencyReview")):
        raise ValueError("此版本没有明确的视觉返工意见")
    reports = [row["value"].get(k) or {} for k in ("visualReview", "consistencyReview")]
    issues = [item for report in reports if report.get("verdict") in ("revise", "reject")
              for item in report.get("findings", [])]
    if issues and all(item.get("severity") == "uncertain" for item in issues):
        raise ValueError("抽检没有可直接返工的证据。")
    return attempt
