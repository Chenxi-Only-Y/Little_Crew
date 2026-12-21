"""Offline Windows portable updater. The companion ZIP is pinned inside this build."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
import zipfile
from contextlib import contextmanager
from pathlib import Path

APP = "LittleCrew.exe"
SIDECAR = "LittleCrewMCP.exe"
ARCHIVE = "LittleCrew-Windows-x64.zip"
STAMP = "_internal/desktop-build.txt"


def _linked(path: Path) -> bool:
    return path.is_symlink() or path.is_junction()


def _layout(root: Path) -> None:
    if (_linked(root) or not root.is_dir()
            or {p.name for p in root.iterdir()} != {APP, SIDECAR, "_internal"}
            or any(_linked(p) for p in root.iterdir())
            or not all((root / name).is_file() for name in (APP, SIDECAR))
            or not (root / "_internal").is_dir()):
        raise ValueError(f"请选择只包含程序文件的 LittleCrew 安装目录，工作数据应单独保存。{root}")


def _idle(root: Path) -> None:
    _layout(root)
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        open_file = kernel.CreateFileW
        open_file.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        open_file.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        for name in (APP, SIDECAR):
            # OPEN_EXISTING without sharing or truncation. Never terminate user processes.
            handle = open_file(str(root / name), 0x40000000, 0, None, 3, 0, None)
            if handle == ctypes.c_void_p(-1).value:
                raise OSError(f"{name} 正在使用或没有更新权限，请关闭小剧组和外部接入后再试。")
            kernel.CloseHandle(handle)


@contextmanager
def _exclusive(lock: Path):
    if _linked(lock):
        raise ValueError("更新锁路径异常。")
    with lock.open("a+b") as stream:
        try:
            if sys.platform == "win32":
                import msvcrt

                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ValueError("已有更新正在进行。") from exc
        yield


def _extract(archive: Path, pin: dict, stage: Path) -> Path:
    with archive.open("rb") as bundle_file:
        if os.fstat(bundle_file.fileno()).st_size != pin["bytes"]:
            raise ValueError("更新包大小不匹配，请使用同一构建的完整 ZIP。")
        data = bundle_file.read(pin["bytes"] + 1)
    if hashlib.sha256(data).hexdigest() != pin["sha256"]:
        raise ValueError("更新包校验未通过，请重新取得配套 ZIP。")
    with zipfile.ZipFile(io.BytesIO(data)) as bundle:
        for entry in bundle.infolist():
            parts = entry.filename.replace("\\", "/").rstrip("/").split("/")
            if parts[0] != "LittleCrew" or any(not part or ":" in part or part.endswith((" ", "."))
                                              or Path(part).is_reserved() for part in parts):
                raise ValueError("更新包路径异常。")
            destination = stage.joinpath(*parts)
            if entry.is_dir():
                destination.mkdir(parents=True, exist_ok=True)
            else:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with bundle.open(entry) as source, destination.open("xb") as output:
                    shutil.copyfileobj(source, output)
    app = stage / "LittleCrew"
    _layout(app)
    if (app / STAMP).read_text(encoding="ascii").strip() != pin["build"]:
        raise ValueError("构建编号不匹配。")
    return app


def _same_files(root: Path, candidate: Path) -> bool:
    """A matching build stamp alone must not prevent repair of a damaged installation."""
    if any(_linked(p) or not (candidate / p.relative_to(root)).exists() for p in root.rglob("*")):
        return False
    for entry in candidate.rglob("*"):
        current = root / entry.relative_to(candidate)
        if _linked(current):
            return False
        if entry.is_file():
            if not current.is_file() or current.stat().st_size != entry.stat().st_size:
                return False
            with entry.open("rb") as expected, current.open("rb") as installed:
                if hashlib.file_digest(expected, "sha256").digest() != hashlib.file_digest(installed, "sha256").digest():
                    return False
    return True


def _smoke(app: Path) -> None:
    # Never inherit a production storage path, API key or PyInstaller bootloader state.
    with tempfile.TemporaryDirectory(prefix="LittleCrew-probe-") as probe:
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "SYSTEMROOT", "WINDIR", "TEMP", "TMP", "PATH", "COMSPEC", "SYSTEMDRIVE", "PROGRAMDATA",
        }}
        env.update(LOCALAPPDATA=probe, USERPROFILE=probe, APPDATA=probe, PYINSTALLER_RESET_ENVIRONMENT="1")
        test = subprocess.run([str(app / APP), "--smoke-test", "--port", "0", "--workspace-root", probe],
                              env=env, cwd=probe, timeout=90, check=False)
        if test.returncode:
            raise ValueError(f"桌面端启动自检失败，退出码 {test.returncode}。")


def _sibling(root: Path, suffix: str) -> Path:
    return root.with_name(f".{root.name}.{suffix}")


def _restore(root: Path, pending: Path) -> None:
    _idle(pending)
    if root.exists():
        _idle(root)
        root.rename(_sibling(root, "failed-" + uuid.uuid4().hex))
    pending.rename(root)


def _promote(candidate: Path, root: Path) -> None:
    """A Windows probe can exit before its image and directory handles are released."""
    for attempt in range(13):
        try:
            candidate.rename(root)
            return
        except PermissionError as exc:
            if attempt == 12 or getattr(exc, "winerror", None) not in (5, 32, 33) or root.exists():
                raise
            time.sleep(0.5)


def update(target: Path, mode: str, archive: Path | None = None, pin: dict | None = None) -> str:
    if mode not in {"update", "rollback", "recover", "check"}:
        raise ValueError("未知更新操作。")
    if not target.name or target.name == ".." or _linked(target):
        raise ValueError("不能更新根目录或链接。")
    root = target.parent.resolve(strict=True) / target.name
    pending, previous = _sibling(root, "pending"), _sibling(root, "previous")
    with _exclusive(_sibling(root, "update.lock")):
        if _linked(pending) or _linked(previous):
            raise ValueError("备份目录不能是链接。")
        # The rename itself is the durable intent. A crash before commit always restores the old build.
        if pending.exists():
            if mode == "check":
                raise ValueError("上次切换中断，请先运行 --recover。")
            _restore(root, pending)
            return "已恢复中断前的版本。需要更新时请重新运行。"
        _layout(root)
        if mode == "recover":
            return "没有中断的版本切换。"
        if mode != "check":
            _idle(root)
        with tempfile.TemporaryDirectory(dir=root.parent, prefix=f".{root.name}.stage-",
                                         ignore_cleanup_errors=True) as staging:
            if mode == "rollback":
                if not previous.exists():
                    raise ValueError("没有可回退的旧备份。请用目标版本的更新器和配套 ZIP 重新安装。")
                _idle(previous)
                candidate = previous
            else:
                if not archive or not pin:
                    raise ValueError("缺少更新包或构建校验信息。")
                candidate = _extract(archive, pin, Path(staging))
                _smoke(candidate)
                if mode == "check":
                    return f"构建 {pin['build']} 校验和启动自检通过。"
                if ((root / STAMP).is_file() and (root / STAMP).read_bytes() == (candidate / STAMP).read_bytes()
                        and _same_files(root, candidate)):
                    return f"已安装构建 {pin['build']}。"
            _idle(root)
            root.rename(pending)
            try:
                _promote(candidate, root)
                _smoke(root)
                # Commit with one rename. Never delete a tree that --recover may
                # still need, even if cleanup is interrupted halfway through.
                pending.rename(Path(staging) / "retired")
            except Exception:
                _restore(root, pending)
                raise
            message = "已切换至旧备份。" if mode == "rollback" else f"已更新至 {pin['build']}。"
            if previous.exists():
                # Older updaters left a separate backup. Only retire a verified app.
                try:
                    _idle(previous)
                    previous.rename(Path(staging) / "legacy")
                except (ValueError, OSError):
                    message += f"未清理已有备份，请检查 {previous}。"
        if Path(staging).exists():
            return message + f"旧版清理未完成，请检查 {staging}。"
    return message + "已自动清理本次替换的程序。"


def main() -> int:
    parser = argparse.ArgumentParser(description="小剧组便携版离线更新")
    parser.add_argument("--install-dir", required=True, type=Path, help="包含 LittleCrew.exe 的目录")
    group = parser.add_mutually_exclusive_group()
    for mode in ("check", "recover", "rollback"):
        group.add_argument("--" + mode, action="store_const", dest="mode", const=mode)
    args = parser.parse_args()
    try:
        mode = args.mode or "update"
        pin = None
        if mode in {"check", "update"}:
            resources = getattr(sys, "_MEIPASS", None)
            if not resources:
                raise ValueError("请使用发行目录内的 LittleCrewUpdate.exe。")
            pin = json.loads((Path(resources) / "update-pin.json").read_text(encoding="ascii"))
            if sys.platform == "win32":
                import ctypes

                ctypes.windll.kernel32.SetDllDirectoryW("")
        print(update(args.install_dir, mode, Path(sys.executable).with_name(ARCHIVE), pin))
        return 0
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.TimeoutExpired) as exc:
        print(f"操作未完成。{exc}\n如切换曾中断，请关闭程序后使用 --recover。", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
