"""Build the data-only desktop extension and its matching integrity pin."""
from hashlib import sha256
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
from little_crew.runtime.comfy_plugin import package

if __name__ == "__main__":
    data = package(Path(__file__).with_name("comfy-workflow.json"))
    Path(sys.argv[1]).write_bytes(data)
    Path(sys.argv[2]).write_text(sha256(data).hexdigest(), encoding="ascii")
