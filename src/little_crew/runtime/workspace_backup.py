"""Portable workbench backup and restore into a new workspace."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import stat
from contextlib import closing
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import TemporaryDirectory, mkdtemp
from tempfile import NamedTemporaryFile, TemporaryDirectory, mkdtemp
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

LAYOUT_LIMIT = 12 * 1024 * 1024
MAX_FILES = 100_000
MAX_UNPACKED = 128 * 1024**3
OUTPUT_SUBDIRS = ("_workflow_media", "_canvas_images", "_engine_cache", "_previs_projects", "_local_library")
STATE_DATABASES = ("runs.sqlite3", "director-sessions.sqlite3")
STATE_FILES = ("runs.json", "director-confirmations.jsonl")
APP_NAME = "little-crew-workspace"


def _layout(value: object) -> dict:
    if (not isinstance(value, dict) or value.get("version") != 1
            or not isinstance(value.get("projects"), list) or not isinstance(value.get("boards"), dict)):
        raise ValueError("工作台画布清单格式无效")
    return value


def _safe_member(name: str) -> PurePosixPath:
    parts = name.split("/")
    if any(not part or part in (".", "..") or part.endswith((".", " "))
           or PureWindowsPath(part).is_reserved() or re.search(r'[<>:"|?*\\\x00-\x1f]', part)
           for part in parts):
        raise ValueError("备份包含无效文件名")
    return PurePosixPath(name)


def _data_files(root: Path):
    if root.is_symlink() or root.is_junction():
        raise ValueError("备份目录不能是符号链接或目录联接")
    if not root.exists():
        return
    for directory, folders, files in os.walk(root):
        current = Path(directory)
        folders[:] = [name for name in folders if not name.startswith(".")
                      and not (current / name).is_symlink() and not (current / name).is_junction()]
        for name in sorted(files):
            path = current / name
            if (name.startswith(".") or name.lower().endswith((".env", ".lock", ".tmp"))
                    or path.is_symlink() or not path.is_file()):
                continue
            yield path


def write_archive(destination: Path, workspace: dict, *, outputs: Path, state: Path, series: Path) -> None:
    layout = json.dumps(_layout(workspace), ensure_ascii=False).encode("utf-8")
    if len(layout) > LAYOUT_LIMIT:
        raise ValueError("画布清单超过 12 MB")
    outputs, state, series = outputs.resolve(), state.resolve(), series.resolve()
    roots = [(outputs / name, f"outputs/{name}") for name in OUTPUT_SUBDIRS]
    roots.append((series / "frontend-series", "outputs/frontend-series"))
    manifest = {"format": APP_NAME, "version": 2,
                "roots": {"outputs": str(outputs), "series": str(series), "state": str(state)}}
    count = 2
    total = len(layout)
    tmp_zip = Path(NamedTemporaryFile(prefix=".little-crew-bak-", suffix=".zip", dir=destination.parent, delete=False).name)
    try:
        with TemporaryDirectory(dir=destination.parent) as temporary, ZipFile(tmp_zip, "w", ZIP_DEFLATED, compresslevel=1) as archive:
            archive.writestr("manifest.json", json.dumps(manifest))
            archive.writestr("workspace.json", layout)

            def add(path: Path, name: str) -> None:
                nonlocal count, total
                _safe_member(name)
                before = path.stat()
                count += 1
                total += before.st_size
                if count > MAX_FILES or total > MAX_UNPACKED:
                    raise ValueError("工作台档案超过大小或文件数上限")
                archive.write(path, name)
                after = path.stat()
                if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                    raise ValueError("备份期间有产物发生变化，请等当前操作完成后重试")

            for root, prefix in roots:
                for path in _data_files(root):
                    add(path, prefix + "/" + path.relative_to(root).as_posix())
            for name in (*STATE_FILES, *STATE_DATABASES):
                path = state / name
                if not path.is_file() or path.is_symlink():
                    continue
                if name in STATE_DATABASES:
                    snapshot = Path(temporary) / name
                    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as live, closing(sqlite3.connect(snapshot)) as copy:
                        live.backup(copy)
                    path = snapshot
                add(path, "outputs/.api-runs/" + name)
        os.replace(tmp_zip, destination)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise


def _portable_runs(db_path: Path, roots: dict, destination: Path) -> None:
    if not db_path.is_file():
        return
    targets = {"state": destination / "outputs/.api-runs",
               "series": destination / "outputs", "outputs": destination / "outputs"}
    mappings = []
    for key, target in targets.items():
        original = roots.get(key)
        if not isinstance(original, str) or not (Path(original).is_absolute() or PureWindowsPath(original).is_absolute()):
            raise ValueError("备份中的工作目录记录无效")
        mappings.append((original.replace("\\", "/").rstrip("/") + "/", target))
    mappings.sort(key=lambda pair: len(pair[0]), reverse=True)

    def rebase(value):
        if isinstance(value, dict):
            return {key: rebase(child) for key, child in value.items()}
        if isinstance(value, list):
            return [rebase(child) for child in value]
        if isinstance(value, str):
            normalized = value.replace("\\", "/")
            for original, target in mappings:
                if normalized.casefold().startswith(original.casefold()):
                    suffix = normalized[len(original):]
                    if (
                        suffix
                        and not suffix.startswith("/")
                        and ".." not in suffix.split("/")
                        and not PureWindowsPath(suffix).is_absolute()
                        and not PurePosixPath(suffix).is_absolute()
                    ):
                        resolved = (target / suffix).resolve()
                        if resolved.is_relative_to(target.resolve()):
                            return str(resolved)
        return value

    with closing(sqlite3.connect(db_path)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("SELECT type FROM sqlite_master WHERE name='runs'").fetchone() != ("table",):
            raise ValueError("备份中的运行数据库格式无效")
        for key, snapshot in db.execute("SELECT id, snapshot FROM runs").fetchall():
            db.execute("UPDATE runs SET snapshot=? WHERE id=?", (json.dumps(rebase(json.loads(snapshot)), ensure_ascii=False), key))


def restore_archive(source: Path, destination: Path) -> None:
    destination = destination.resolve()
    if destination.exists():
        raise ValueError("请选择尚不存在的新工作目录，避免覆盖现有项目")
    destination.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(mkdtemp(prefix=".little-crew-restore-", dir=destination.parent))
    try:
        with ZipFile(source) as archive:
            entries = archive.infolist()
            if len(entries) > MAX_FILES or sum(item.file_size for item in entries) > MAX_UNPACKED:
                raise ValueError("工作台档案超过大小或文件数上限")
            seen = set()
            for item in entries:
                path = _safe_member(item.filename)
                if path.as_posix().casefold() in seen or stat.S_ISLNK(item.external_attr >> 16):
                    raise ValueError("备份包含重复文件或链接")
                seen.add(path.as_posix().casefold())
                relative = path.parts
                allowed = relative in (("manifest.json",), ("workspace.json",)) or (
                    len(relative) >= 3 and relative[0] == "outputs" and
                    (relative[1] in (*OUTPUT_SUBDIRS, "frontend-series") or
                     relative[1] == ".api-runs" and len(relative) == 3 and relative[2] in (*STATE_FILES, *STATE_DATABASES)))
                if not allowed:
                    raise ValueError("备份包含工作台范围之外的文件")
            def _read_limited(entry_name: str, limit: int) -> bytes:
                info = archive.getinfo(entry_name)
                if info.file_size > limit:
                    raise ValueError("备份清单超过上限")
                buf = bytearray()
                with archive.open(info) as reader:
                    while True:
                        chunk = reader.read(min(65536, limit - len(buf) + 1))
                        if not chunk:
                            break
                        buf.extend(chunk)
                        if len(buf) > limit:
                            raise ValueError("备份清单实际解压大小超过上限")
                return bytes(buf)

            manifest = json.loads(_read_limited("manifest.json", 32_768))
            if (not isinstance(manifest, dict) or manifest.get("format") != APP_NAME or manifest.get("version") != 2
                    or not isinstance(manifest.get("roots"), dict)):
                raise ValueError("工作台备份版本无效")
            _layout(json.loads(_read_limited("workspace.json", LAYOUT_LIMIT)))
            total_unpacked = 0
            for entry in entries:
                if entry.filename == "manifest.json":
                    continue
                target = staging / entry.filename
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as reader, target.open("xb") as writer:
                    while True:
                        chunk = reader.read(1024 * 1024)
                        if not chunk:
                            break
                        total_unpacked += len(chunk)
                        if total_unpacked > MAX_UNPACKED:
                            raise ValueError("工作台档案实际解压大小超过上限")
                        writer.write(chunk)
        _portable_runs(staging / "outputs/.api-runs/runs.sqlite3", manifest["roots"], destination)
        if destination.exists():
            raise ValueError("目标工作目录已经存在")
        staging.rename(destination)
    except (BadZipFile, KeyError, sqlite3.Error, UnicodeError) as exc:
        raise ValueError("工作台备份损坏或格式无效") from exc
    finally:
        if staging.exists():
            shutil.rmtree(staging)
