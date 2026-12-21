"""Build a separate, deterministic OpenFilm extension. Do not bundle Studio itself."""
import hashlib
from pathlib import Path
import sys
import zipfile


def package(destination: Path, pin: Path):
    runtime = Path(__file__).resolve().parents[2] / "src/little_crew/runtime"
    sources = [runtime / name for name in ("openfilm.py", "openfilm_control.py", "openfilm_studio.py", "openfilm_pi.py",
               "film_gateway.py", "film_editor.py", "film_editor_audio.py", "film_editor_board.py",
               "film_editor_conform.py", "film_editor_mix.py", "film_editor_selection.py", "film_editor_story.py")]
    with zipfile.ZipFile(destination, "w") as archive:
        for path in sorted(sources):
            archive.writestr(zipfile.ZipInfo(path.name), path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    if destination.stat().st_size > 350_000:
        raise ValueError("OpenFilm package exceeds the installation limit")
    pin.write_text(hashlib.sha256(destination.read_bytes()).hexdigest(), encoding="ascii")


if __name__ == "__main__":
    package(Path(sys.argv[1]), Path(sys.argv[2]))
