"""Build the separately distributed Blender extension and pin it to this desktop build."""
import hashlib
from importlib.metadata import distribution
from pathlib import Path
import sys
import zipfile


def package(destination: Path, pin: Path):
    root = Path(__file__).resolve().parents[2] / "src" / "little_crew"
    dist = distribution("websockets")
    sources = {"lc_previs_agent.py": root / "agent/roles/previs.py",
               "lc_previs_runner.py": root / "runtime/workflow_engines/previs.py",
               "render_previs_simple.py": root / "runtime/blender/render_previs_simple.py",
               "lc_previs_live.py": root / "runtime/blender_live.py",
               "live_bridge.py": root / "runtime/blender/live_bridge.py"}
    # Blender uses a separate Python. Package only portable sources, never host ABI binaries.
    for f in dist.files or ():
        if f.parts[0] == "websockets" and f.suffix == ".py":
            sources[f.as_posix()] = dist.locate_file(f)
        elif f.name == "LICENSE":
            sources["websockets-LICENSE.txt"] = dist.locate_file(f)
    if "websockets-LICENSE.txt" not in sources or "websockets/sync/client.py" not in sources:
        raise RuntimeError("Missing websockets distribution or license")
    with zipfile.ZipFile(destination, "w") as archive:
        for name, path in sorted(sources.items()):
            archive.writestr(zipfile.ZipInfo(name), path.read_bytes(), compress_type=zipfile.ZIP_DEFLATED)
    pin.write_text(hashlib.sha256(destination.read_bytes()).hexdigest(), encoding="ascii")


if __name__ == "__main__":
    package(Path(sys.argv[1]), Path(sys.argv[2]))
