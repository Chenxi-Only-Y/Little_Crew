"""One-factor local comparison using a verified two-episode ComfyUI run. No blind resubmission."""
import argparse
import base64
from copy import deepcopy
from hashlib import sha256
import json
import re
from pathlib import Path
import sys

from comfy_season_smoke import ROOT, guarded_submit, isolate, local_only, save


def read(path):
    return json.loads(path.read_text("utf8"))


def verify(source, dest, output):
    """Check an existing comparison against the independent PNG metadata, without a server."""
    from PIL import Image
    control, result = read(dest / "control.json"), read(dest / "result.json")
    original, change = control["proof"], control["change"]
    assert original in read(source / "proof.json") and change == result["changed"]
    index, = [i for i in range(1, 8) if read(source / f"receipt-{i}.json")["taskId"] == original["taskId"]]
    before, after = read(source / f"request-{index}.json"), read(dest / "request-1.json")
    receipt = read(dest / "receipt-1.json")
    assert receipt["taskId"] == result["task"] != original["taskId"]
    assert re.fullmatch(r"[0-9a-f]{32}\.png", result["image"])
    image = dest / result["image"]
    assert sha256(image.read_bytes()).hexdigest() == result["sha256"]
    def digest(graph):
        core = {k: v for k, v in graph.items() if v["class_type"] != "SaveImage"}
        return sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()
    assert receipt["hash"] == digest(after)
    assert read(source / f"receipt-{index}.json")["hash"] == digest(before)
    prefix = after[original["output"]]["inputs"]["filename_prefix"]
    assert re.fullmatch("LittleCrew_[0-9a-f]{32}", prefix)
    raw, = output.glob(prefix + "_*.png")
    with Image.open(raw) as a, Image.open(image) as b:
        assert a.size == b.size == (original["width"], original["height"])
        assert a.convert("RGBA").tobytes() == b.convert("RGBA").tobytes()
        stored = json.loads(a.info["prompt"])
        for row in stored.values():
            if row["class_type"] == "LoadImage":
                row.pop("is_changed", None)
        assert stored == after
    before[original["output"]]["inputs"]["filename_prefix"] = prefix
    sampler, = [v["inputs"] for v in before.values() if v["class_type"] == "KSampler"]
    if "comfyStrength" in change:
        assert sampler["denoise"] != (100 - change["comfyStrength"]) / 100
        sampler["denoise"] = (100 - change["comfyStrength"]) / 100
    elif "note" in change:
        before[sampler["positive"][0]]["inputs"]["prompt"] += "\n" + change["note"]
    else:
        key = change["modelStrength"]
        assert before[key]["class_type"].startswith("LoraLoader")
        assert before[key]["inputs"]["strength_model"] != after[key]["inputs"]["strength_model"]
        before[key]["inputs"]["strength_model"] = after[key]["inputs"]["strength_model"]
    assert before == after
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--episode", choices=["E01", "E02"])
    parser.add_argument("--shot", type=int, choices=[1, 2, 3])
    variable = parser.add_mutually_exclusive_group(required=True)
    variable.add_argument("--strength", type=int, choices=range(5, 91), metavar="5..90")
    variable.add_argument("--verify-output", type=Path, help="Check a completed comparison against ComfyUI's output folder")
    variable.add_argument("--note", help="Append a single shot instruction")
    variable.add_argument("--source-preset", action="store_true", help="Switch one LoRA back to its source strength")
    parser.add_argument("--submit", action="store_true")
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Run with assertions enabled")
    sys.addaudithook(local_only)
    dest, src = args.output.resolve(), args.source.resolve()
    if args.verify_output:
        if args.submit:
            parser.error("Verification is read-only")
        print(json.dumps(verify(src, dest, args.verify_output), ensure_ascii=False))
        return
    if not args.episode or not args.shot:
        parser.error("--episode and --shot are required for a new comparison")
    dest.mkdir(parents=True, exist_ok=False)
    isolate(dest)
    from little_crew.runtime import comfy_plugin as plugin, comfy_workflows as wf, comfy_jobs as jobs
    proof, = [r for r in read(src / "proof.json") if r["episode"] == args.episode and
              r["number"] == args.shot and r["sample"] != "takeover"]
    media = src / "out/_workflow_media"
    assert sha256((media / Path(proof["image"]).name).read_bytes()).hexdigest() == proof["imageHash"]
    sample = read(src / (proof["sample"] + ".json"))
    value = sample["result"]["nodes"][proof["node"]]["value"]
    detail = value["generationDetails"][-1]
    references = read(src / "references.json")
    index, = [i for i in range(1, 8) if read(src / f"receipt-{i}.json")["taskId"] == proof["taskId"]]
    expected = read(src / f"request-{index}.json")
    assert proof["workflow"] == detail["workflow"]
    assert sha256(detail["prompt"].encode()).hexdigest() == proof["promptHash"]
    package = plugin.package(ROOT / "tools/desktop/comfy-workflow.json")
    plugin.configure({"action": "enable", "package": base64.b64encode(package).decode()})
    preset = read(src / "preset.json")
    assert preset["id"] == proof["workflow"]
    def register(choice):
        assert re.fullmatch("comfyui:wf-[a-f0-9]{64}", choice)
        doc = read(src / "config/extensions/comfyui/workflows" / (choice[-64:] + ".json"))
        info = wf.manage({"action": "import", "json": doc["graph"], "name": doc["name"]})
        assert info["id"] == choice
        return info
    item = register(preset["id"])
    _, slots, _ = wf.load(item["id"])
    strength = proof["strength"]
    prompt = detail["prompt"]
    if args.strength:
        assert args.strength != strength
        strength = args.strength
        expected[slots["sampler"]]["inputs"]["denoise"] = (100 - strength) / 100
        change = {"comfyStrength": strength}
    elif args.note:
        assert args.note.strip() and len(args.note) <= 240
        prompt += "\n" + args.note
        expected[slots["prompt"]]["inputs"]["prompt"] = prompt
        change = {"note": args.note}
    else:
        item = register(preset["basedOn"])
        parent, _, _ = wf.load(item["id"])
        changed = []
        for key, node in parent.items():
            if node["class_type"].startswith("LoraLoader"):
                weight = node["inputs"]["strength_model"]
                if expected[key]["inputs"]["strength_model"] != weight:
                    expected[key]["inputs"]["strength_model"] = weight
                    changed.append(key)
        assert len(changed) == 1
        change = {"modelStrength": changed[0]}
    request = dict(prompt=prompt, model=item["id"], comfyInput="layout", comfyStrength=strength,
                   referenceImages=[references["images"][1], Path(references["character"]["image"]).name,
                                    Path(detail["frameGuide"]["image"]).name])
    save(dest / "control.json", dict(proof=proof, change=change, model=item["id"]))
    if not args.submit:
        print("No submission.", change)
        return
    attempts = guarded_submit(jobs, dest, True)
    send = jobs._request
    def compare(endpoint, path, body=None, **kwargs):
        if path == "/prompt":
            actual = deepcopy(body["prompt"])
            actual[slots["save"]] = expected[slots["save"]]
            assert not attempts and actual == expected, "Additional differences, refusing to submit"
        return send(endpoint, path, body, **kwargs)
    jobs._request = compare
    image = jobs.render(request, dest, media_root=media)
    save(dest / "result.json", dict(image=image.name, sha256=sha256(image.read_bytes()).hexdigest(),
                                   task=attempts[0]["taskId"], changed=change))
    print(image)


if __name__ == "__main__":
    main()
