"""Carry enabled workspace plugins over to the locally installed build.

Called while the desktop is closed. Do not load code from either extension.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import sys
import tempfile


def _regular(path: Path) -> bool:
    return not (path.is_symlink() or path.is_junction())


def _replace(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temp = Path(file.name)
        file.write(data)
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def refresh(config: Path, release: Path, installed: Path, name: str, binding) -> str:
    key = name.lower()
    folder = config / "extensions" / key
    marker = folder / "enabled"
    if not all(_regular(p) for p in (config, folder.parent, folder, marker)):
        raise ValueError("unexpected config link")
    if not marker.is_file():
        return "disabled"
    text = marker.read_text(encoding="utf8")
    match = re.search(r"[0-9a-f]{64}", text)
    if not match or text != binding(match[0]):
        return "binding changed"
    old = match[0]
    pin = (installed / "_internal" / f"{key}-plugin.sha256").read_text("ascii").strip()
    if not re.fullmatch("[0-9a-f]{64}", pin):
        raise ValueError("invalid release pin")
    package = f"LittleCrew-{name}.zip"
    previous = folder / old / package
    target = folder / pin / package
    for path, digest in ((previous, old), (release / package, pin)):
        if not _regular(path.parent) or not _regular(path) or path.stat().st_size > 2_000_000:
            raise ValueError("unexpected package path or size")
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError("package checksum mismatch")
    if old == pin:
        return "current"
    if not _regular(target.parent) or not _regular(target):
        raise ValueError("unexpected target link")
    target.parent.mkdir(exist_ok=True)
    _replace(target, data)
    if marker.read_text(encoding="utf8") != text:
        return "setting changed"
    _replace(marker, binding(pin).encode("utf8"))
    return "updated"


def main(release: Path, installed: Path) -> None:
    repo = Path(__file__).resolve().parents[2]
    config = repo / "config"
    os.environ["LITTLE_CREW_CONFIG_DIR"] = str(config)
    sys.path.insert(0, str(repo / "src"))
    from little_crew.agent import blender_plugin as blender
    from little_crew.runtime import openfilm_plugin as film

    blender_path = blender.executable()
    mode, paths = film._identity()
    for name, binding in (
        ("Blender", lambda pin: pin + "\n" + blender_path if blender_path else None),
        ("OpenFilm", lambda pin: film._binding(pin, mode, paths) if mode == "desktop" else None),
    ):
        try:
            print(name, refresh(config, release, installed, name, binding))
        except (ValueError, OSError) as error:
            print(name, "requires manual verification:", type(error).__name__, file=sys.stderr)


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
