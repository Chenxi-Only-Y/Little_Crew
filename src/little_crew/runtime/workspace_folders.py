"""作品共享资产与按季、集归档的媒体。未绑定作品 ID 的旧版仍使用原目录。"""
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
SHARED = frozenset({"角色", "场景", "道具"})
EPISODE_FOLDERS = sorted(set(PRODUCT_FOLDERS.values()) - SHARED)
_MARK = ".little-crew-work"
_BOARD = ".little-crew-episode"


def _name(value: Any, label: str) -> str:
    text = str(value or "").strip()
    if (
        not _NAME.fullmatch(text)
        or text.startswith(".")
        or text.endswith((".", " "))
        or PureWindowsPath(text).is_reserved()
    ):
        raise ValueError(f"{label}名称无效")
    return text


def _root(value: Any, *, create=True) -> Path:
    if not isinstance(value, (str, Path)) or not str(value).strip():
        raise ValueError("请选择工作区文件夹")
    if str(value).startswith(("\\\\", "//")) or ".." in Path(value).parts:
        raise ValueError("工作区仅支持本机目录")
    root = Path(value).expanduser()
    if any(p.is_symlink() or p.is_junction() for p in (root, *root.parents)):
        raise ValueError("工作区不能经过目录链接")
    if not root.is_absolute():
        raise ValueError("工作区必须是绝对路径")
    root = root.resolve()
    if create:
        root.mkdir(parents=True, exist_ok=True)
    return root


def product_folder(product: str) -> str:
    if product in PRODUCT_FOLDERS:
        return PRODUCT_FOLDERS[product]
    prefix = product.split(".", 1)[0]
    if product.startswith(TEXT_PRODUCT_PREFIXES):
        return ""
    return {"character": "角色", "scene": "场景", "prop": "道具", "previs": "白模"}.get(prefix, "")


def _child(parent: Path, name: str) -> Path:
    path = parent / name
    if path.is_symlink() or path.is_junction() or path.resolve().parent != parent.resolve():
        raise ValueError("工作区内不能使用指向其他位置的链接")
    return path


def _identifier(value: Any) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,72}", value):
        raise ValueError("作品或画布编号无效")
    return value


def _bind(folder: Path, marker: str, key: str, *, create: bool) -> None:
    path = _child(folder, marker)
    if create:
        folder.mkdir(exist_ok=True)
        try:
            with path.open("x", encoding="ascii") as stream:
                stream.write(key)
            return
        except FileExistsError:
            pass
    if not path.is_file() or path.stat().st_size > 72 or path.read_bytes() != key.encode("ascii"):
        if marker == _MARK:
            raise ValueError("作品根目录未绑定或已属于其他作品，请为每部作品选择独立文件夹。")
        raise ValueError("集目录与当前画布不匹配，请检查集号或选择其他集号。")


def _work(root: Any, key: str, *, preparing=False) -> Path:
    _identifier(key)
    base = _root(root, create=False)
    if base == base.parent or any((parent / _MARK).is_file() for parent in base.parents):
        raise ValueError("请为作品选择独立文件夹，不能使用盘符根目录或其他作品的子目录。")
    if not preparing or _child(base, _MARK).exists():
        _bind(base, _MARK, key, create=False)
    return base


def _location(row: Mapping) -> tuple[str, str, str]:
    season = row.get("season")
    label = row.get("episode")
    if not isinstance(season, str) or not re.fullmatch(r"S\d{2,8}", season):
        raise ValueError("季编号无效")
    if not isinstance(label, str) or not re.fullmatch(r"[\w-]{1,32}", label):
        raise ValueError("请填写本季集号")
    return season, _name(label, "集"), _identifier(row.get("boardId"))


def prepare_work(root: Any, work_id: str, episodes: Any) -> dict:
    if not isinstance(episodes, list) or not episodes or not all(isinstance(row, Mapping) for row in episodes):
        raise ValueError("请指定作品下的季和集")
    rows = [_location(row) for row in episodes]
    if len({(s, e.casefold()) for s, e, _ in rows}) != len(rows) or len({b for _, _, b in rows}) != len(rows):
        raise ValueError("季内集号或画布重复")
    base = _work(root, work_id, preparing=True)
    shared = _child(base, "共享资产")
    # Validate the entire batch before binding the root or creating the first canvas.
    for folder in SHARED:
        target = _child(shared, folder)
        if target.exists() and not target.is_dir():
            raise ValueError(f"共享资产目录与文件冲突：{folder}")
    paths = []
    for season, label, board in rows:
        parent = _child(base, season)
        path = _child(parent, label)
        if (parent.exists() and not parent.is_dir()) or (path.exists() and not path.is_dir()):
            raise ValueError(f"{season}/{label} 与文件同名。")
        if path.exists():
            if _child(path, _BOARD).exists():
                _bind(path, _BOARD, board, create=False)
            elif any(path.iterdir()):
                raise ValueError(f"{season}/{label} 已有文件，请另选集号或空目录。")
        for folder in EPISODE_FOLDERS:
            target = _child(path, folder)
            if target.exists() and not target.is_dir():
                raise ValueError(f"分集目录与文件冲突：{folder}")
        paths.append((path, board))
    base.mkdir(parents=True, exist_ok=True)
    _bind(base, _MARK, work_id, create=True)
    shared.mkdir(exist_ok=True)
    for folder in sorted(SHARED):
        _child(shared, folder).mkdir(exist_ok=True)
    for path, board in paths:
        path.parent.mkdir(exist_ok=True)
        _bind(path, _BOARD, board, create=True)
        for folder in EPISODE_FOLDERS:
            _child(path, folder).mkdir(exist_ok=True)
    return {"root": str(base), "shared": str(shared), "episodes": [str(p) for p, _ in paths]}


def rename_episode(body: Mapping) -> dict:
    season, old, board = _location(body)
    _, new, _ = _location({**body, "episode": body.get("newEpisode")})
    parent = _child(_work(body.get("root"), body["workId"]), season)
    source, destination = _child(parent, old), _child(parent, new)
    _bind(source, _BOARD, board, create=False)
    _rename_dir(source, destination, new, "集")
    return {"season": str(parent), "episode": str(destination)}


def prepare(root: Any, season: Any, episode: Any = "") -> dict:
    base = _child(_root(root), _name(season, "季"))
    base.mkdir(parents=True, exist_ok=True)
    paths = {"season": str(base)}
    if episode:
        episode_dir = _child(base, _name(episode, "集"))
        episode_dir.mkdir(parents=True, exist_ok=True)
        for folder in sorted(set(PRODUCT_FOLDERS.values())):
            _child(episode_dir, folder).mkdir(exist_ok=True)
        # 旧版本建过文字产物目录；只在空目录时清理，不碰用户文件。
        for folder in LEGACY_TEXT_FOLDERS:
            stale = _child(episode_dir, folder)
            try:
                stale.rmdir()
            except (FileNotFoundError, OSError):
                pass
        paths["episode"] = str(episode_dir)
        paths["folders"] = [*sorted(set(PRODUCT_FOLDERS.values()))]
    return paths


def _rename_dir(old_path: Path, new_path: Path, new_name: str, label: str) -> None:
    if (not old_path.is_dir() or old_path.is_symlink() or old_path.is_junction()
            or new_path.is_symlink() or new_path.is_junction()):
        raise ValueError("仅允许重命名工作区目录")
    if old_path.name == new_name:
        return
    if old_path.name.casefold() == new_name.casefold():
        tmp = old_path.with_name(f".ren_{uuid.uuid4().hex[:8]}_{new_name}")
        old_path.rename(tmp)
        try:
            tmp.rename(new_path)
        except OSError:
            tmp.rename(old_path)
            raise
        return
    if new_path.exists():
        raise ValueError(f"目标{label}文件夹已存在：{new_path.name}")
    old_path.rename(new_path)


def rename(root: Any, old_season: Any, new_season: Any, old_episode: Any = "", new_episode: Any = "") -> dict:
    base = _root(root)
    old_season_name = _name(old_season, "季")
    new_season_name = _name(new_season, "季")
    old_path = _child(base, old_season_name)
    new_path = _child(base, new_season_name)
    if (base / _MARK).exists():
        raise ValueError("作品工作区请使用画布编号修改集号")
    if old_path.exists() and not old_path.is_dir():
        raise ValueError("只能重命名季目录")
    if old_path.exists() and old_path.name != new_season_name and not any(
            ep.is_dir() and not ep.is_junction() and not ep.is_symlink()
            and all((ep / folder).is_dir() for folder in ("首帧", "视频", "成片")) for ep in old_path.iterdir()):
        raise ValueError("未识别为旧版工作区，不能移动目录")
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
        old_ep_pre = _child(ep_parent, old_episode_name)
        new_ep_pre = _child(ep_parent, new_episode_name)
        if old_ep_pre.exists() and not all((old_ep_pre / f).is_dir() for f in ("首帧", "视频", "成片")):
            raise ValueError("未识别为旧版集目录")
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


def collect(root: Any, season: Any, episode: Any, entries: Any, media_root: Path, *, work: Mapping | None = None) -> dict:
    if not isinstance(entries, list) or len(entries) > 512:
        raise ValueError("产物清单无效")
    if work is not None:
        season, episode, board = _location(work)
        home = _work(root, work["workId"])
        shared = _child(home, "共享资产")
        base = _child(_child(home, season), episode)
        _bind(base, _BOARD, board, create=False)
    else:
        base = _child(_child(_root(root), _name(season, "季")), _name(episode, "集"))
        shared = base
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
        target = _child(shared if folder in SHARED else base, folder)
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
            path = _child(target, name)
            if work is not None and folder in SHARED and not path.exists():
                # Another episode may use a different node title for this same resource.
                for existing in target.glob(f"*-{digest}{suffix}"):
                    if existing.is_file() and not existing.is_symlink() and existing.stat().st_size == src_size:
                        with existing.open("rb") as fh:
                            if hashlib.file_digest(fh, "sha256").hexdigest()[:16] == digest:
                                path = existing
                                break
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
