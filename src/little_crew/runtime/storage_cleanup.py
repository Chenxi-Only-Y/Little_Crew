"""Plan and quarantine unreferenced workbench media and old node cache entries."""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path
from uuid import uuid4


MEDIA = re.compile(rb"[a-f0-9]{32}\.(?:png|jpg|webp|mp4|wav)", re.IGNORECASE)
FILES = {
    "_workflow_media": re.compile(r"[a-f0-9]{32}\.(?:png|mp4|wav)"),
    "_canvas_images": re.compile(r"[a-f0-9]{32}\.(?:png|jpg|webp)"),
    "_engine_cache": re.compile(r"[a-f0-9]{64}\.json"),
}
TRASH = ".storage-quarantine"
AGE_SECONDS = 30 * 86400
METADATA_LIMIT = 256 * 1024 * 1024


def _trash(root: Path) -> Path:
    # Only internal quarantine paths need Windows extended-length syntax.
    if os.name == "nt" and not str(root).startswith("\\\\?\\"):
        absolute = str(root.resolve())
        root = Path("\\\\?\\UNC\\" + absolute[2:] if absolute.startswith("\\\\") else "\\\\?\\" + absolute)
    return _directory(root, TRASH)


def _directory(root: Path, name: str) -> Path:
    folder = root / name
    if folder.is_symlink() or folder.is_junction() or (folder.exists() and not folder.is_dir()):
        raise ValueError("工作台存储目录不是普通文件夹")
    return folder


def _files(root: Path):
    for directory, pattern in FILES.items():
        folder = _directory(root, directory)
        if folder.is_dir():
            for path in folder.iterdir():
                if pattern.fullmatch(path.name) and not path.is_symlink() and path.is_file():
                    yield path


def _serialized(value) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _identity(path: Path) -> tuple[int, int, int, int]:
    found = path.stat(follow_symlinks=False)
    if not stat.S_ISREG(found.st_mode):
        raise ValueError("待清理文件已变化，请重新扫描")
    return found.st_size, found.st_mtime_ns, found.st_ino, found.st_nlink


def _metadata(roots, skipped):
    def fail(error: OSError) -> None:
        raise error

    visited = set()
    for root in roots:
        if not root.exists():
            continue
        for parent, folders, names in os.walk(root, onerror=fail):
            base = Path(parent)
            folders[:] = [name for name in folders
                          if name not in {TRASH, "node_modules", ".git", ".desktop-profile"}
                          and not name.startswith(".workspace-backup-")
                          and not (base / name).is_symlink() and not (base / name).is_junction()]
            for name in names:
                path = base / name
                if (path in visited or path in skipped or path.is_symlink()
                        or path.suffix.lower() not in {".json", ".jsonl", ".md", ".txt"}
                        or not path.is_file()):
                    continue
                visited.add(path)
                yield path


def references(roots, workspace: dict, runs, journal, *, skipped=(), restored: Path | None = None) -> set[str]:
    if workspace.get("version") != 1 or not isinstance(workspace.get("boards"), dict):
        raise ValueError("需要当前工作台的画布清单才能扫描媒体")
    names: set[str] = set()
    remaining = METADATA_LIMIT

    def collect(content: bytes) -> None:
        nonlocal remaining
        remaining -= len(content)
        if remaining < 0:
            raise ValueError("媒体索引超过扫描上限，清理未执行")
        names.update(match.group().decode().lower() for match in MEDIA.finditer(content))

    collect(_serialized(workspace))
    for run in runs:
        collect(_serialized(run.as_dict()))
        for field in ("receipts", "context"):
            collect(_serialized(getattr(run, field, None)))
    with journal.connect() as database:
        for query in (
            "SELECT context FROM sessions",
            "SELECT payload FROM events",
            "SELECT context, card, proposal, response FROM actions",
            "SELECT response FROM requests",
            "SELECT data FROM crew_threads",
            "SELECT note FROM crew_memory",
            "SELECT payload FROM production_chains",
            "SELECT binding, result FROM season_tickets",
            "SELECT detail FROM goals",
        ):
            for row in database.execute(query):
                for value in row:
                    if value:
                        collect(value.encode())
    if restored and restored.is_file():
        if restored.is_symlink() or restored.stat().st_size > remaining:
            raise ValueError("恢复画布清单无法安全扫描")
        collect(restored.read_bytes())
    for path in _metadata(roots, set(skipped)):
        if path.stat().st_size > remaining:
            raise ValueError("媒体索引超过扫描上限，清理未执行")
        collect(path.read_bytes())
    return names


def plan(root: Path, roots, workspace: dict, runs, journal, *, restored: Path | None = None) -> dict:
    candidates: dict[Path, tuple[int, int, int, int]] = {}
    cutoff = time.time() - AGE_SECONDS
    ready_values = {
        hashlib.sha256(_serialized(row["value"])).digest()
        for run in runs for row in (run.result or {}).get("nodes", {}).values()
        if isinstance(row, dict) and row.get("status") == "ready" and "value" in row
    }
    for path in _files(root):
        identity = _identity(path)
        if identity[1] / 1e9 >= cutoff or identity[3] != 1:
            continue
        if path.parent.name == "_engine_cache":
            if identity[0] > METADATA_LIMIT:
                raise ValueError("缓存条目超过扫描上限，清理未执行")
            try:
                entry = json.loads(path.read_bytes())
                if hashlib.sha256(_serialized(entry["value"])).digest() in ready_values:
                    continue
            except (KeyError, ValueError, TypeError):
                # The node cache treats unreadable or invalid entries as misses.
                pass
        candidates[path] = identity
    protected = references(roots, workspace, runs, journal,
                           skipped={p for p in candidates if p.parent.name == "_engine_cache"}, restored=restored)
    rows = sorted((p.relative_to(root).as_posix(), identity)
                  for p, identity in candidates.items()
                  if p.parent.name == "_engine_cache" or p.name not in protected)
    return {"token": hashlib.sha256(_serialized(rows)).hexdigest(), "rows": rows}


def summarize(rows) -> dict:
    return {"media": sum(not name.startswith("_engine_cache/") for name, _ in rows),
            "cache": sum(name.startswith("_engine_cache/") for name, _ in rows),
            "bytes": sum(identity[0] for _, identity in rows)}


def quarantine(root: Path, plan_rows) -> str:
    trash = _trash(root)
    trash.mkdir(exist_ok=True)
    batch = trash / uuid4().hex
    batch.mkdir()
    moved = []
    try:
        for name, identity in plan_rows:
            directory, filename = name.split("/")
            source = _directory(root, directory) / filename
            folder = _directory(batch, source.parent.name)
            folder.mkdir(exist_ok=True)
            target = folder / source.name
            if _identity(source) != identity:
                raise ValueError("待清理文件已变化，请重新扫描")
            source.rename(target)
            moved.append((source, target))
    except (OSError, ValueError):
        for source, target in reversed(moved):
            if not source.exists():
                target.rename(source)
        raise
    return batch.name


def batches(root: Path) -> list[dict]:
    trash = _trash(root)
    if not trash.is_dir():
        return []
    result = []
    for folder in trash.iterdir():
        if not re.fullmatch(r"[a-f0-9]{32}", folder.name) or folder.is_symlink() or folder.is_junction():
            continue
        rows = _batch_rows(folder)
        if rows:
            result.append({"id": folder.name, "createdAt": folder.stat().st_mtime, **summarize(rows)})
    return sorted(result, key=lambda entry: entry["createdAt"], reverse=True)


def _batch_rows(folder: Path):
    return [(path.relative_to(folder).as_posix(), _identity(path)) for path in _files(folder)]


def read_media(folder: Path, filename: str) -> Path | None:
    """Keep known media URLs readable until the user empties the quarantine."""
    pattern = FILES.get(folder.name)
    if pattern is None or folder.name == "_engine_cache" or not pattern.fullmatch(filename):
        return None
    root = folder.parent.resolve()
    target = _directory(root, folder.name) / filename
    if target.is_file() and not target.is_symlink():
        return target
    trash = _trash(root)
    if not trash.is_dir():
        return None
    for batch in trash.iterdir():
        if re.fullmatch(r"[a-f0-9]{32}", batch.name) and batch.is_dir() and not batch.is_symlink() and not batch.is_junction():
            candidate = _directory(batch, folder.name) / filename
            if candidate.is_file() and not candidate.is_symlink():
                return candidate
    return None


def finish_batch(root: Path, batch_id: object, *, restore: bool, protected: set[str] | None = None) -> dict:
    if not isinstance(batch_id, str) or not re.fullmatch(r"[a-f0-9]{32}", batch_id):
        raise ValueError("隔离批次无效")
    batch = _directory(_trash(root), batch_id)
    rows = _batch_rows(batch)
    if not rows:
        raise ValueError("此隔离批次已处理或不存在")
    for name, _ in rows:
        directory, filename = name.split("/")
        if restore:
            original = _directory(root, directory) / filename
            if original.exists() or original.is_symlink():
                raise ValueError("原目录已有同名文件，请核对后再恢复")
        if not restore and protected is not None and filename in protected:
            raise ValueError("该批次有媒体已被工作台引用，请先恢复批次")
    staged = []
    for name, identity in rows:
        directory, filename = name.split("/")
        source = _directory(batch, directory) / filename
        if _identity(source) != identity:
            raise ValueError("隔离文件已变化，请重新扫描")
        staged.append((source, root / name))
    if restore:
        moved = []
        try:
            for source, target in staged:
                target.parent.mkdir(exist_ok=True)
                if target.exists() or target.is_symlink():
                    raise ValueError("还原位置已被占用")
                source.rename(target)
                moved.append((source, target))
        except Exception:
            for source, target in reversed(moved):
                target.rename(source)
            raise
    else:
        # Commit the entire batch out of the restorable namespace before unlinking.
        retired = batch.with_name(".purge-" + batch.name)
        batch.rename(retired)
        for source, _ in staged:
            (retired / source.relative_to(batch)).unlink()
        batch = retired
    for directory in FILES:
        folder = _directory(batch, directory)
        if folder.is_dir() and not any(folder.iterdir()):
            folder.rmdir()
    if not any(batch.iterdir()):
        batch.rmdir()
    return summarize(rows)
