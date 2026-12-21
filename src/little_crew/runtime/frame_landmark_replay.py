"""Replay local frame measurements without generation, network or project writes."""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path

from little_crew.runtime import frame_acceptance, frame_finish, frame_landmarks, frame_layout
from little_crew.runtime.frame_blind_review import sheet
from little_crew.runtime.frame_calibration import calibrate


def replay(samples, files):
    calibrate(samples)
    result, checks = [], []
    for sample in samples:
        c, key = sample["contract"], sample["image"]
        path = files[key]
        if sha256(path.read_bytes()).hexdigest() != key:
            raise ValueError("复测图片与样本指纹不同")
        old = sample["review"]
        fmt = sample.get("frameFormat") or {}
        padded = frame_finish.padded_format(fmt)
        updated = frame_landmarks.check(old, c, path, digest=key, padded=padded)
        local = updated.get("localGeometry")
        if len(c.get("cast") or []) == 1 and not local:
            raise ValueError("请先设置本地模型目录")
        result.append(dict(sample, review=updated))
        detail = frame_acceptance.assess(updated, c)
        layout = c["direction"].get("layout") or {}
        observed = frame_layout.measure(layout, updated.get("geometry"), updated.get("findings", []))
        zoom = [f for f in updated.get("findings", []) if f.get("checkId") == "camera"
                and f.get("fault") in ("too_tight", "too_wide")]
        proposed = frame_layout.adjustment(dict(updated, contract=c), zoom) if zoom else None
        checks.append(dict(image=key, group=sample["group"], file=path.name, local=local,
                           pixels=updated.get("pixelGeometry"),
                           score=detail["rating"]["score"], action=detail["action"],
                           reasons=detail["rating"]["reasons"],
                           reframeIssue=frame_acceptance.reframe_issue(updated, c),
                           originalVisual=(old.get("geometry") or {}).get("summary"),
                           visual=(observed or {}).get("summary"),
                           proposedScale=(proposed or {}).get("scale"),
                           zoomIssue=(frame_acceptance.evidence_issue(updated, c)
                                      or frame_layout.zoom_issue(updated, layout, zoom)) if zoom else None))
    return result, checks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path)
    parser.add_argument("media", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if not os.environ.get("LITTLE_CREW_LANDMARK_DIR") or args.output.exists():
        parser.error("请设置本地模型目录，并指定不存在的输出目录")
    samples = json.loads(args.samples.read_text(encoding="utf8"))
    wanted = {s["image"] for s in samples}
    files = {}
    for path in args.media.glob("*.png"):
        if path.is_symlink() or not path.is_file() or path.stat().st_size > 64_000_000:
            continue
        digest = sha256(path.read_bytes()).hexdigest()
        if digest in wanted:
            files[digest] = path
    if wanted != files.keys():
        parser.error("缺少与指纹匹配的首帧")
    enriched, checks = replay(samples, files)
    report = calibrate(enriched)
    page = sheet(enriched, files)
    args.output.mkdir(parents=True)
    for name, obj in (("samples", enriched), ("measurements", checks), ("calibration", report)):
        with (args.output / (name+".json")).open("x", encoding="utf8") as stream:
            json.dump(obj, stream, ensure_ascii=False, indent=2)
    with (args.output / "blind.html").open("x", encoding="utf8") as stream:
        stream.write(page)
    for row in checks:
        print(row["group"], row["score"], row["action"], (row["local"] or {}).get("summary", "未启用"))


if __name__ == "__main__":
    main()
