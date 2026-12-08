"""季 / 集 / 产物类型三层工作区目录。"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import uuid
from pathlib import Path, PureWindowsPath
from typing import Any, Mapping

from little_crew.runtime.node_workflow_media import media_path

PRODUCT_FOLDERS = {
    "character": "角色",
    "scene": "场景",
    "prop": "道具",
    "previs": "白模",
    "shot.image": "首帧",
    "shot.video": "视频",
    "shot.voice": "对白",
    "shot.music": "配乐",
    "episode.master": "成片",
    "cover.image": "封面",
}
#: 只有图片 / 视频 / 音频进入工作区；剧本、分镜、审片等文字产物留在画布和资产记录里。
TEXT_PRODUCT_PREFIXES = ("script", "shot.list", "episode.plan", "review", "lighting", "art", "continuity")
LEGACY_TEXT_FOLDERS = ("剧本", "分镜", "审片", "灯光", "美术", "连续性", "策划")
_NAME = re.compile(r"[^\x00-\x1f\\/:*?\"<>|]{1,80}")


def _name(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if (
        not _NAME.fullmatch(text)
        or text in {".", ".."}
        or text.endswith((".", " "))
        or PureWindowsPath(text).is_reserved()
    ):
        raise ValueError(f"{label}名称无效")
    return text


def _root(value: Any) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError("请选择工作区文件夹")
    root = Path(value).expanduser()
    if not root.is_absolute():
        raise ValueError("工作区必须是绝对路径")
    root = root.resolve()
    root.mkdir(parents=True, exist_ok=True)
    return root


def product_folder(product: str) -> str:
    if product in PRODUCT_FOLDERS:
        return PRODUCT_FOLDERS[product]
    prefix = product.split(".", 1)[0]
    if product.startswith(TEXT_PRODUCT_PREFIXES):
        return ""
    return {"character": "角色", "scene": "场景", "prop": "道具", "previs": "白模"}.get(prefix, "")


def prepare(root: Any, season: Any, episode: Any = "") -> dict:
    base = _root(root) / _name(season, "季")
    base.mkdir(parents=True, exist_ok=True)
    paths = {"season": str(base)}
    if episode:
        episode_dir = base / _name(episode, "集")
        episode_dir.mkdir(parents=True, exist_ok=True)
        for folder in sorted(set(PRODUCT_FOLDERS.values())):
            (episode_dir / folder).mkdir(exist_ok=True)
        # 旧版本建过文字产物目录；只在空目录时清理，不碰用户文件。
        for folder in LEGACY_TEXT_FOLDERS:
            stale = episode_dir / folder
            try:
                stale.rmdir()
            except (FileNotFoundError, OSError):
                pass
        paths["episode"] = str(episode_dir)
        paths["folders"] = [*sorted(set(PRODUCT_FOLDERS.values()))]
    return paths


def _rename_dir(old_path: Path, new_path: Path, new_name: str, label: str) -> None:
    if old_path.name == new_name:
        return
    if old_path.name.casefold() == new_name.casefold():
        tmp = old_path.with_name(f".ren_{uuid.uuid4().hex[:8]}_{new_name}")
        old_path.rename(tmp)
        tmp.rename(new_path)
        return
    if new_path.exists():
        raise ValueError(f"目标{label}文件夹已存在：{new_path.name}")
    old_path.rename(new_path)


def rename(root: Any, old_season: Any, new_season: Any, old_episode: Any = "", new_episode: Any = "") -> dict:
    base = _root(root)
    old_season_name = _name(old_season, "季")
    new_season_name = _name(new_season, "季")
    old_path = base / old_season_name
    new_path = base / new_season_name
    if old_episode:
        old_episode_name = _name(old_episode, "集")
        new_episode_name = _name(new_episode or old_episode, "集")
    else:
        old_episode_name = new_episode_name = ""

    # 预先检查冲突再执行改名，避免半途报错留下半改名状态
    if old_path.exists() and old_path.name != new_season_name:
        if old_path.name.casefold() != new_season_name.casefold() and new_path.exists():
            raise ValueError(f"目标季文件夹已存在：{new_path.name}")
    if old_episode_name:
        ep_parent = old_path if old_path.exists() else new_path
        old_ep_pre = ep_parent / old_episode_name
        new_ep_pre = ep_parent / new_episode_name
        if old_ep_pre.exists() and old_ep_pre.name != new_episode_name:
            if old_ep_pre.name.casefold() != new_episode_name.casefold() and new_ep_pre.exists():
                raise ValueError(f"目标集文件夹已存在：{new_ep_pre.name}")

    season_renamed = False
    if old_path.exists() and old_path.name != new_season_name:
        _rename_dir(old_path, new_path, new_season_name, "季")
        season_renamed = True
    elif not old_path.exists():
        new_path.mkdir(parents=True, exist_ok=True)
    if old_episode_name:
        old_episode_path = new_path / old_episode_name
        new_episode_path = new_path / new_episode_name
        try:
            if old_episode_path.exists() and old_episode_path.name != new_episode_name:
                _rename_dir(old_episode_path, new_episode_path, new_episode_name, "集")
            elif not old_episode_path.exists():
                new_episode_path.mkdir(parents=True, exist_ok=True)
        except Exception:
            if season_renamed:
                try:
                    _rename_dir(new_path, old_path, old_season_name, "季")
                except Exception as rb_err:                     # noqa: BLE001
                    sys.stderr.write(f"[workspace_folders] rollback rename failed: {rb_err}\n")
            raise
        return {"season": str(new_path), "episode": str(new_episode_path)}
    return {"season": str(new_path)}


def collect(root: Any, season: Any, episode: Any, entries: Any, media_root: Path) -> dict:
    base = _root(root) / _name(season, "季") / _name(episode, "集")
    if not isinstance(entries, list) or len(entries) > 512:
        raise ValueError("产物清单无效")
    written = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        product = str(entry.get("type") or "other")
        title = str(entry.get("title") or product)[:120]
        value = entry.get("value")
        files = []
        if isinstance(value, Mapping):
            files = [(kind, value[kind]) for kind in ("image", "video", "audio") if isinstance(value.get(kind), str)]
        if not files:
            continue
        folder = product_folder(product)
        if not folder:
            continue
        target = base / folder
        target.mkdir(parents=True, exist_ok=True)
        for kind, url in files:
            try:
                source = media_path(media_root, url)
            except ValueError:
                continue
            suffix = source.suffix.lower()
            src_size = source.stat().st_size
            with source.open("rb") as fh:
                digest = hashlib.file_digest(fh, "sha256").hexdigest()[:16]
            safe = re.sub(r"[^0-9A-Za-z_\-\u4e00-\u9fff]+", "_", title)[:40].strip("_") or kind
            name = f"{safe}-{digest}{suffix}"
            path = target / name
            if not path.is_file() or path.stat().st_size != src_size:
                fd, tmp_name = tempfile.mkstemp(prefix=".col_", suffix=suffix, dir=target)
                os.close(fd)
                tmp_path = Path(tmp_name)
                try:
                    shutil.copyfile(source, tmp_path)
                    os.replace(tmp_path, path)
                except Exception:
                    tmp_path.unlink(missing_ok=True)
                    raise
            written.append(str(path))
    return {"files": written}
