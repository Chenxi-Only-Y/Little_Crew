"""The local updater must preserve disabled plugins, paths and digest pins."""
import hashlib
from pathlib import Path
import runpy

import pytest

from little_crew.runtime import openfilm_plugin


refresh = runpy.run_path(str(Path(__file__).resolve().parents[1] /
                             "tools/desktop/refresh_extensions.py"))["refresh"]


@pytest.mark.parametrize("name", ["Blender", "OpenFilm"])
@pytest.mark.parametrize("case", ["upgrade", "disabled", "path", "old_corrupt", "new_corrupt", "bad_pin"])
def test_extension_updates_are_bound_to_the_previous_installation(tmp_path, name, case):
    def binding(digest):
        if name == "Blender":
            return digest + "\nD:\\Blender\\blender.exe"
        return openfilm_plugin._binding(digest, "desktop", [r"D:\OpenFilm\OpenFilm.exe"])

    old, new = [hashlib.sha256(x).hexdigest() for x in (b"old", b"new")]
    config = tmp_path / "config"
    home = config / "extensions" / name.lower()
    package = f"LittleCrew-{name}.zip"
    (home / old).mkdir(parents=True)
    (home / old / package).write_bytes(b"x" if case == "old_corrupt" else b"old")
    release = tmp_path / "release"
    release.mkdir()
    (release / package).write_bytes(b"x" if case == "new_corrupt" else b"new")
    internal = tmp_path / "_internal"
    internal.mkdir()
    (internal / f"{name.lower()}-plugin.sha256").write_text(
        "../" if case == "bad_pin" else new, encoding="ascii")
    marker = home / "enabled"
    original = binding(old).replace("D:", "E:") if case == "path" else binding(old)
    if case != "disabled":
        marker.write_text(original, encoding="utf8")
    args = config, release, tmp_path, name, binding
    if case == "upgrade":
        assert refresh(*args) == "updated"
        assert marker.read_text(encoding="utf8") == binding(new)
        assert (home / new / package).read_bytes() == b"new"
        assert refresh(*args) == "current"
        return
    if case in ("disabled", "path"):
        assert refresh(*args) == ("disabled" if case == "disabled" else "binding changed")
    else:
        with pytest.raises(ValueError):
            refresh(*args)
    assert not (home / new).exists()
    assert not marker.exists() if case == "disabled" else marker.read_text(encoding="utf8") == original
