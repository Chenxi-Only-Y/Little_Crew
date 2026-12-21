"""Offline Station Letters video preflight. Exercise both wire paths without a transport."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from little_crew.runtime import video_88api as adapter
from little_crew.runtime.canvas_models import registered_video_backend
from little_crew.runtime.opening_continuity import prepare_opening
from little_crew.runtime.shot_handoff import resolve_opening
from little_crew.runtime.workflow_engines.video import cloud_detail, prepare_shot


ROOT = Path(__file__).resolve().parents[2] / "outputs/acceptance"
FRAMES = ROOT / "station-cloud-ab-01"
MODEL = "doubao-seedance-2.0-fast"
SELECTION = "registry-video:" + MODEL
SIZE, FPS = (1280, 720), 24
MARKER = "offline://opening.png"


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def frame_for(key):
    folder = FRAMES / ("26-" + key)
    result = read(folder / "result.json")
    path = folder / Path(result["image"]).name
    if digest(path) != result["hash"]:
        raise ValueError("首帧指纹不一致")
    return path


def dry_submit(detail, images):
    body = adapter.request_body(MODEL, detail["prompt"], detail["seconds"], SIZE, image_count=len(images))
    with TemporaryDirectory(dir=ROOT) as temp, patch.object(adapter, "_upload", return_value=MARKER), \
            patch.object(adapter, "_json_request", return_value={"id": "offline"}) as sent:
        adapter._submit("", "", body, images, None, Path(temp)/"00.txt", reference_images=False)
        sent.assert_called_once()
        wire = sent.call_args.args[3]
    if (wire.get("metadata") != ({"firstFrame": MARKER} if images else None)
            or "images" in wire or "videos" in wire or wire["resolution"] != "720p"
            or wire["duration"] != detail["parameters"]["duration"]
            or hashlib.sha256(wire["prompt"].encode()).hexdigest() != detail["compilation"]["sha256"]):
        raise ValueError("取材或提交参数不一致")
    return wire


def preflight():
    profiles = {mode: registered_video_backend(SELECTION, has_images=mode == "frame")
                for mode in ("text", "frame")}
    cases, rows = read(FRAMES / "cases.json"), {}
    for episode in ("E01", "E02"):
        original = read(ROOT / "p31-final-01" / f"{episode}-4.json")
        shots = original["result"]["nodes"][f"shot.list:{episode}"]["value"]["shots"]
        if len(shots) != 3:
            raise ValueError("分镜数不匹配")
        for i, shot in enumerate(shots):
            key = f"{episode}-{i+1}"
            path = frame_for(key)
            if cases[key]["shot"] != shot["shotId"]:
                raise ValueError("分镜与首帧不匹配")
            node = dict(output="shot.video", projectStyle="二维动画电影，细腻手绘质感。")
            active = resolve_opening(node, shot, shots[i-1] if i else None)
            active, notes = prepare_opening(node, active)
            prepared, text = prepare_shot(node, active, None)
            pair = {}
            for mode, (model, backend, _) in profiles.items():
                frame = mode == "frame"
                detail = cloud_detail(model, {}, prepared, text, shot["durationSec"], SIZE, FPS,
                                      ("镜头首帧",) if frame else (), False, False, connection=backend)
                wire = dry_submit(detail, (path,) if frame else ())
                pair[mode] = dict(wire=wire, shotId=detail["shotId"], stage=detail["stage"],
                                  compilation=detail["compilation"], warnings=notes + detail["warnings"],
                                  frameSha256=digest(path) if frame else None)
            motion = pair["text"]["compilation"]["motion"]
            if not motion or motion != pair["frame"]["compilation"]["motion"]:
                raise ValueError("同镜两种取材的运镜不一致")
            rows[key] = pair
    return rows


if __name__ == "__main__":
    print(json.dumps(preflight(), ensure_ascii=False, indent=2))
