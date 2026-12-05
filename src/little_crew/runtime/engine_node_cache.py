"""Persist reusable results for engine-canvas nodes."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from little_crew.agent.messages import ScriptDraft, Shot, ShotList, _msg_kwargs
from little_crew.runtime.node_workflow_media import media_path
from little_crew.runtime.node_workflow_roles import as_data

_PROTOCOL = "engine-node-cache/v1"
_SHOT_FIELDS = ("shotId", "sceneId", "shotSize", "cameraMovement", "action", "durationSec", "characters", "description")
_DIRECTION_OUTPUTS = {
    "script.draft", "script.final", "shot.list", "shot.breakdown", "previs.layouts", "art.bible",
    "scene.library", "scene.image", "character.anchor_set", "prop.image", "lighting.plan", "shot.image",
    "shot.video", "shot.voice", "post.plan", "review.precompose", "review.verdict",
}
_HOLDING_OUTPUTS = {"shot.list", "shot.breakdown", "shot.image", "shot.video", "continuity.report"}


def shot_signature(value: Any) -> str:
    shot = as_data(value)
    content = {key: shot.get(key) for key in _SHOT_FIELDS}
    if shot.get("direction"):
        content["direction"] = shot["direction"]
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


#: 恒定不参与内容指纹的**记账字段**（不是画面内容）。
#:
#: 为什么 `seriesContinuity` 必须排除（2026-12-05 两集样本实测）：
#: 复用一个系列资产时，值里会被加上 `{"mode": "reused", "episode": ...}`。
#: 它随「是否命中系列资产」变化，但画面是同一张。系列里一旦归档了新资产，
#: 上游（如 scene.image）的值指纹就变，于是**所有下游 shot.image 的缓存键失效**，
#: 表现是：E01 局部重拍后「仅复用上游产物做审片」被阻塞为「上游暂无可复用产物」。
#: 原有字段指纹只该反映内容与媒体文件哈希，不该被复用来源影响。
_CONTENT_METADATA: frozenset[str] = frozenset({"seriesContinuity"})


def _fingerprint(value: Any, root: Path) -> Any:
    if isinstance(value, dict):
        metadata = {"msgId", "createdAt", "traceId", "replyTo"} if "msgId" in value and "kind" in value else set()
        excluded = metadata | _CONTENT_METADATA
        return {key: _fingerprint(item, root) for key, item in value.items() if key not in excluded}
    if isinstance(value, (tuple, list)):
        return [_fingerprint(item, root) for item in value]
    if isinstance(value, str) and value.startswith("/v1/workflow-media/"):
        with media_path(root, value).open("rb") as media:
            return {"sha256": hashlib.file_digest(media, "sha256").hexdigest()}
    return value


def key_for(node: dict, inputs: dict[str, list[str]]) -> str:
    config = {key: value for key, value in node.items() if key != "id"}
    if config.get("output") == "previs.layouts":
        config["previsLayoutVersion"] = 2  # Default spacing for articulated subjects.
    if config.get("output") in _DIRECTION_OUTPUTS:
        config["shotDirectionVersion"] = 1
    if config.get("output") in _HOLDING_OUTPUTS:
        config["holdingContinuityVersion"] = 2 if config.get("output") == "continuity.report" else 1
    data = json.dumps([_PROTOCOL, config, inputs], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def fingerprint(value: Any, root: Path) -> str:
    data = json.dumps(_fingerprint(as_data(value), root), sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(data.encode("utf-8")).hexdigest()


def _restore(artifact: str, data: Any) -> Any:
    if artifact in {"script.draft", "script.final"}:
        return ScriptDraft.from_dict(data)
    if artifact == "shot.list":
        shots = tuple(Shot(**_msg_kwargs(row, frm="storyboard_artist", to="*"), shot_id=row["shotId"],
                           scene_id=row["sceneId"], shot_size=row["shotSize"],
                           camera_movement=row["cameraMovement"], action=row["action"],
                           duration_sec=row["durationSec"], characters=tuple(row["characters"]),
                           description=row["description"],
                           direction=row.get("direction") or {}) for row in data["shots"])
        return ShotList(**_msg_kwargs(data, frm="storyboard_artist", to="*"), episode_id=data["episodeId"],
                        total_seconds=data["totalSeconds"], shots=shots)
    return data


def load(cache_dir: Path, key: str, artifact: str, media_root: Path) -> tuple[Any, str, dict] | None:
    try:
        entry = json.loads((cache_dir / f"{key}.json").read_text(encoding="utf-8"))
        # Revalidate media references before returning a hit.
        _fingerprint(entry["value"], media_root)
        return _restore(artifact, entry["value"]), entry["fingerprint"], entry["evidence"]
    except (OSError, KeyError, ValueError, TypeError, AttributeError):
        return None


def save(cache_dir: Path, key: str, value: Any, value_hash: str, evidence: dict) -> None:
    temp: Path | None = None
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=cache_dir, delete=False) as file:
            temp = Path(file.name)
            json.dump({"value": as_data(value), "fingerprint": value_hash, "evidence": evidence}, file, ensure_ascii=False)
        os.replace(temp, cache_dir / f"{key}.json")
    except (OSError, TypeError, ValueError):
        if temp is not None:
            temp.unlink(missing_ok=True)

