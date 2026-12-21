"""Read-only check of the archived Station Letters A/B. No API clients or image generation."""
import json
from hashlib import sha256
from pathlib import Path

from PIL import Image, ImageOps

from little_crew.runtime.frame_acceptance import assess
from little_crew.runtime.frame_finish import format_receipt


BASE = Path(__file__).resolve().parents[2] / "outputs/acceptance"


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def dimensions(path, expected):
    if sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError(f"Image fingerprint mismatch: {path.name}")
    with Image.open(path) as image:
        return ImageOps.exif_transpose(image).size


def inspect_frame(root, group, key, case):
    name = f"{group}-{key}"
    folder = root / name
    wire = read(root / f"sent-image-{name}.json")
    result = read(folder / "result.json")
    saved = read(folder / "assessment.json")
    report = saved["report"]
    images = report["inputs"]["images"]
    if not (wire["model"] == result["model"]
            and wire["promptHash"] == case["promptHash"] == sha256(case["prompt"].encode()).hexdigest()
            and wire["hashes"] == case["hashes"] == [i["sha256"] for i in images[1:]]
            and images[0]["sha256"] == result["hash"]
            and report["contract"]["hash"] == case["contract"]["hash"]):
        raise ValueError(f"Review / request mismatch: {name}")
    received = dimensions(folder / "raw.png", result["rawHash"])
    output = dimensions(folder / Path(result["image"]).name, result["hash"])
    requested = tuple(map(int, wire["size"].split("x")))
    fmt = format_receipt(received, output, requested)
    if any(fmt[k] != result["format"][k] for k in ("fit", "received", "output", "adjusted")):
        raise ValueError(f"Archived dimensions mismatch: {name}")
    decision = assess(report, report["contract"])
    proof = decision.get("evidenceCheck", {})
    return dict(id=name, model=result["model"], format=fmt, sha256=result["hash"],
                before=saved["decision"]["action"], after=decision["action"],
                strict=decision["strict"], diagnostic=report["reviewDiagnostics"]["code"],
                notes=proof.get("notes", []), blockers=decision.get("blockers", []))


def replay(base=BASE):
    root = base / "station-cloud-ab-01"
    cases = read(root / "cases.json")
    keys = [f"E{e:02}-{n}" for e in (1, 2) for n in range(1, 4)]
    groups, rows = {}, []
    for key in keys:
        case = cases[key]
        for file, digest in zip(case["images"], case["hashes"], strict=True):
            dimensions(base / "p31-final-01/out/_workflow_media" / Path(file).name, digest)
    for group in ("25", "26"):
        batch = [inspect_frame(root, group, key, cases[key]) for key in keys]
        groups[group] = dict(
            exact=sum(r["format"]["requestMatched"] for r in batch),
            padded=sum(r["format"]["fit"] == "contain" for r in batch),
            beforeKeep=sum(r["before"] == "keep" for r in batch),
            afterKeep=sum(r["after"] == "keep" for r in batch),
            strict=sum(r["strict"] for r in batch))
        rows.extend(batch)
    return dict(scope="Offline single-frame decision replay only", groups=groups, frames=rows)


if __name__ == "__main__":
    print(json.dumps(replay(), ensure_ascii=False, indent=2))
