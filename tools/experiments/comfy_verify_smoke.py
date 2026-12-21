"""Independently check editor widgets, actual SaveImage metadata and published pixels."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

from PIL import Image

WIDGETS = {
    "UNETLoader": "unet_name weight_dtype", "CLIPLoader": "clip_name type device", "VAELoader": "vae_name",
    "CheckpointLoaderSimple": "ckpt_name", "LoraLoaderModelOnly": "lora_name strength_model",
    "LoraLoader": "lora_name strength_model strength_clip", "EmptyLatentImage": "width height batch_size",
    "KSampler": "seed steps cfg sampler_name scheduler denoise", "ConditioningZeroOut": "", "VAEDecode": "",
}


def verify_editor(editor, graph, *, preset=None):
    source = json.loads(editor.read_text("utf-8-sig"))
    nodes = {str(row["id"]): row for row in source["nodes"] if row["type"] not in {"Note", "MarkdownNote"}}
    assert set(graph) == set(nodes)
    for key, row in nodes.items():
        kind = row["type"]
        assert graph[key]["class_type"] == kind
        if kind in ("CLIPTextEncode", "SaveImage"):
            continue  # Prompt and output prefix belong to the caller.
        expected = row.get("widgets_values", [])
        if preset and kind == "LoraLoaderModelOnly" and expected[0] == "krea2_AURORAL-Nostalgia-1.1_r32.safetensors":
            assert expected[1] == 1.15
            expected = [expected[0], 0.0]
        if kind == "KSampler" and len(expected) == 7:
            assert expected[1] == "fixed"
            expected = expected[:1] + expected[2:]
        fields = WIDGETS[kind].split()
        assert [graph[key]["inputs"][k] for k in fields][:len(expected)] == expected
        assert len(expected) == len(fields) or kind == "CLIPLoader" and len(expected) == 2
    for _, src, port, dst, slot, _ in source["links"]:
        name = nodes[str(dst)]["inputs"][slot]["name"]
        assert graph[str(dst)]["inputs"][name] == [str(src), port]
    assert sum(isinstance(v, list) for n in graph.values() for v in n["inputs"].values()) == len(source["links"])


def verify_input(edit, output, graph, stored, sampler_id, size):
    mode = edit.get("comfyInput", "text")
    assert mode in ("text", "image", "layout", "multi")
    if mode == "text":
        assert not any(n["class_type"] == "LoadImage" for n in graph.values())
        return {"mode": mode}
    strength = edit.get("comfyStrength", 42 if mode == "layout" else 55)
    assert type(strength) is int and 5 <= strength <= 90
    sampler = graph[sampler_id]["inputs"]
    assert sampler["denoise"] == (100 - strength) / 100
    latent, port = sampler["latent_image"]
    assert port == 0 and stored[latent]["class_type"] == "EmptyLatentImage"
    loaders = sorted((k for k, n in graph.items() if n["class_type"] == "LoadImage"), key=int)
    expected = len(edit.get("referenceImages", ())) + len(edit.get("seriesReferenceIds", ())) + int(mode == "layout")
    assert len(loaders) == (expected or 1) and len(loaders) <= 3
    hashes = []
    for index, key in enumerate(loaders):
        assert key not in stored
        filename = graph[key]["inputs"]["image"]
        assert re.fullmatch(r"LittleCrew/[0-9a-f]{64}\.png", filename)
        init = output.parent / "input" / filename
        assert sha256(init.read_bytes()).hexdigest() == init.stem
        if "is_changed" in graph[key]:
            assert graph[key].pop("is_changed") == [init.stem]
        with Image.open(init) as image:
            assert (max(image.size) <= 512 if index else image.size == size)
        stored[key] = {"class_type": "LoadImage", "inputs": {"image": filename}}
        hashes.append(init.stem)
    loader = loaders[0]
    if len(loaders) > 1:
        positive = sampler["positive"][0]
        original = stored[positive]
        assert original["class_type"] == "CLIPTextEncode"
        fields = dict(clip=original["inputs"]["clip"], prompt=graph[positive]["inputs"]["prompt"])
        fields.update({f"image{i}": [key, 0] for i, key in enumerate(loaders[1:], 1)})
        stored[positive] = {"class_type": "TextEncodeQwenImageEditPlus", "inputs": fields}
    decoder, = [n for n in stored.values() if n["class_type"] == "VAEDecode"]
    stored[latent] = {"class_type": "VAEEncode", "inputs": {
        "pixels": [loader, 0], "vae": decoder["inputs"]["vae"]}}
    stored[sampler_id]["inputs"]["denoise"] = (100 - strength) / 100
    return {"mode": mode, "strength": strength, "initHash": hashes[0], "auxHashes": hashes[1:]}


def verify(base, output, editor, *, root=None, run_file=None, edits=None):
    root = root or base
    original = json.loads((run_file or base / "run.json").read_text("utf8"))
    db = (root / "runs/runs.sqlite3").resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(db, uri=True) as conn:
        record = conn.execute("select snapshot from runs where id=?", (original["runId"],)).fetchone()
    receipts = json.loads(record[0])["_receipts"]
    if (base / "requests.json").exists():
        paths = json.loads((base / "requests.json").read_text("utf8"))
        assert paths.count("/prompt") == len(receipts)
    assert receipts
    for key, r in receipts.items():
        assert re.fullmatch("LittleCrew_[a-f0-9]{32}", r["prefix"])
        raw, = output.glob(r["prefix"] + "_*.png")
        node = original["result"]["nodes"][key]
        retrieved = node.get("status") != "ready"
        if retrieved:
            recovered = json.loads((base / "recovered.json").read_text("utf8"))
            assert recovered["state"] == "succeeded" and recovered["result"]["versionSaved"]
            media = recovered["result"]["media"]
        else:
            media = node["value"]["image"]
            assert media == r["media"]
        published = root / "out/_workflow_media" / Path(media).name
        with Image.open(raw) as a, Image.open(published) as b:
            assert a.size == b.size and a.convert("RGBA").tobytes() == b.convert("RGBA").tobytes()
            graph = json.loads(a.info["prompt"])
            width, height = b.size
        output_id = r.get("output", "7")
        save = graph[output_id]
        assert save["class_type"] == "SaveImage" and save["inputs"]["filename_prefix"] == r["prefix"]
        save["inputs"]["filename_prefix"] = "LittleCrew"
        sampler_id, = [k for k, n in graph.items() if n["class_type"] == "KSampler"]
        sampler = graph[sampler_id]["inputs"]
        positive = graph[sampler["positive"][0]]["inputs"]
        prompt = positive.get("text", positive.get("prompt"))
        assert isinstance(prompt, str) and prompt
        request = base / "request.json"
        edit = dict(edits[key]) if edits is not None else (
            json.loads(request.read_text("utf8"))["edits"][key] if request.exists() else {})
        params = ((node.get("value") or {}).get("generationDetails") or [{}])[-1].get("parameters", {})
        if "comfyStrength" in params:
            assert edit.setdefault("comfyStrength", params["comfyStrength"]) == params["comfyStrength"]
        stored = None
        if editor:
            # ComfyUI coerces FLOAT widgets (e.g. denoise 1 -> 1.0) after the submission hash.
            digest = r["workflow"].split("wf-")[-1]
            assert re.fullmatch("[a-f0-9]{64}", digest)
            recipe = root / "config/extensions/comfyui/workflows" / (digest + ".json")
            stored = json.loads(json.loads(recipe.read_text("utf8"))["graph"])
            preset_file = root / "preset.json"
            preset = json.loads(preset_file.read_text("utf8")) if preset_file.exists() else None
            if preset:
                assert preset["id"] == r["workflow"] and preset["name"] == "Krea 2 · D"
                assert len([n for n in stored.values() if n["class_type"] == "LoraLoaderModelOnly"]) == 2
                assert params["steps"] == sampler["steps"] and int(params["seed"]) == sampler["seed"]
                assert params["cfg"] == sampler["cfg"] and params["denoise"] == sampler["denoise"]
                assert float(params["LoRA 1 · krea2_AURORAL-Nostalgia-1.1_r32.safetensors"]) == 0
                assert float(params["LoRA 2 · kazutake-hazano_k2_v1.safetensors"]) == .9
            verify_editor(editor, stored, preset=preset)
        elif edit.get("comfyInput") in ("layout", "image"):
            stored = json.loads((Path(__file__).resolve().parents[1] / "desktop/comfy-workflow.json").read_text("utf8"))
        details = verify_input(edit, output, graph, stored, sampler_id, (width, height))
        wire = graph
        if stored:
            for k, n in stored.items():
                if n["class_type"] == "CLIPTextEncode" and not n["inputs"]["text"]:
                    n["inputs"]["text"] = graph[k]["inputs"]["text"]
            assert stored == graph
            wire = stored
        if r.get("requestHash"):
            assert sha256(json.dumps(wire, sort_keys=True).encode()).hexdigest() == r["requestHash"]
        trace = node.get("handoff", {})
        shot = trace.get("shotId")
        if retrieved:
            assert recovered["result"]["media"] == media
            if key.startswith("shot.image:shot-"):
                listing, = [v["value"] for k, v in original["result"]["nodes"].items() if k.startswith("shot.list:")]
                shot = listing["shots"][int(key.rsplit("-", 1)[-1]) - 1]["shotId"]
        yield dict(sample=base.name, node=key, shot=shot, role=trace.get("role"),
                   taskId=r["taskId"], runId=original["runId"], output=output_id, workflow=r.get("workflow", "comfyui:sdxl-base"),
                   requestHash=r.get("requestHash"), image=str(published), width=width, height=height,
                   imageHash=sha256(published.read_bytes()).hexdigest(), retrieved=retrieved,
                   editor=editor.name if editor else None, seed=sampler["seed"], **details,
                   promptHash=sha256(prompt.encode()).hexdigest())


def auxiliary_digest(root, name):
    from io import BytesIO
    from PIL import ImageOps

    # Independently check the pixels of the source after the documented 512px fit.
    assert re.fullmatch(r"[a-f0-9]{32}\.png", name)
    with Image.open(root / "out/_workflow_media" / name) as src:
        im = ImageOps.exif_transpose(src).convert("RGBA")
        short = round(512 * min(im.size) / max(im.size) / 16) * 16
        size = (512, short) if im.width >= im.height else (short, 512)
        fit = ImageOps.contain(im, size, method=Image.Resampling.LANCZOS)
        normalized = Image.new("RGB", size, (180, 180, 180))
        normalized.paste(fit, ((size[0] - fit.width) // 2, (size[1] - fit.height) // 2), fit)
        buf = BytesIO()
        normalized.save(buf, format="PNG")
        return sha256(buf.getvalue()).hexdigest()


def verify_series(root, output, editor):
    """Check two complete episodes, including any tasks recovered without resubmission."""
    def read(file):
        return json.loads(file.read_text("utf8"))

    asset = read(root / "character.json") if (root / "character.json").exists() else None
    rows, shared = [], set()
    for ep in ("E01", "E02"):
        folder = root / ep
        request = read(folder / "request.json")
        scene = read(folder / "binding.json")
        nodes = read(folder / "run.json")["result"]["nodes"]
        shots = nodes["shot.list:" + ep]["value"]["shots"]
        assert len(shots) == 3 and request["plan"]["episodeId"] == ep
        proof = list(verify(folder, output, editor, root=root))
        assert {row["shot"] for row in proof} == {shot["shotId"] for shot in shots}
        for row in proof:
            assert row["mode"] == "layout" and len(row["auxHashes"]) == 2
            edit = request["edits"][row["node"]]
            assert row["workflow"] == edit["imageService"]
            shared.add((request["seriesKey"], scene["id"], scene["version"], row["workflow"],
                        tuple(row["auxHashes"]), tuple(edit["referenceImages"])))
            node = nodes[row["node"]]
            if not row["retrieved"]:
                details = node["value"]["generationDetails"][-1]
                assert details["frameGuide"]["sha256"] == row["initHash"]
                assert sha256(details["prompt"].encode()).hexdigest() == row["promptHash"]
            if asset:
                assert edit["seriesReferenceIds"] == [asset["id"]]
                if not row["retrieved"]:
                    assert asset["id"] in [c["assetId"] for c in node["value"]["seriesCharacters"]]
                    assert asset["sheet"]["promptFragment"] in details["prompt"]
                row.update(characterId=asset["id"], characterVersion=asset["version"])
            files = [*edit["referenceImages"]]
            if asset:
                files.append(Path(asset["image"]).name)
            assert [auxiliary_digest(root, name) for name in files] == row["auxHashes"]
            rows.append(dict(row, sceneId=scene["id"], sceneVersion=scene["version"], time=scene["time"],
                             series=request["seriesKey"], sourceImages=files))
    assert len(rows) == 6 and len(shared) == 1
    assert all(len({r[key] for r in rows}) == 6 for key in ("shot", "taskId", "imageHash"))
    return sorted(rows, key=lambda r: r["shot"])


def verify_season(root, output, editor):
    """Match the seven actual PNGs to task receipts, original inputs and per-shot versions."""
    def read(name):
        return json.loads((root / (name + ".json")).read_text("utf8"))

    references = read("references")
    asset = references["character"]
    sources = [references["images"][1], Path(asset["image"]).name]
    hashes = [auxiliary_digest(root, name) for name in sources]
    before, after, summary = read("before"), read("after"), read("summary")
    assert before.keys() == after.keys() and len(before) == 6
    target, = [k for k in before if before[k] != after[k]]
    assert target == summary["retake"] and before[target]["hash"] != after[target]["hash"]
    assert before[target]["shot"] == after[target]["shot"]
    stages = [s["stage"] for s in read("stages") if any(k.startswith("shot.image:") for k in s["nodes"])]
    assert len(stages) == 2
    proof, bound = [], set()
    retake = summary.get("retakeStage", "retake")
    assert retake in {"retake", "retake-resumed"}
    for label in [stages[0], "takeover", stages[1], retake]:
        manual = label in ("takeover", retake)
        suffix = "-confirmed-input" if (root / (label+"-confirmed-input.json")).is_file() else "-input"
        ctx = read(label + (suffix if manual else "-context"))
        req = ctx["plan" if manual else "request"]
        episode = req["episodeId"]
        scene = read(episode + "-scene")
        shots = [s["id"] for s in req["shotLayout"]]
        assert len(set(shots)) == 3
        nodes = read(label)["result"]["nodes"]
        rows = list(verify(root, output, editor, run_file=root / (label + ".json"), edits=ctx["edits"]))
        assert len(rows) == (1 if manual else 3 if episode == "E01" else 2)
        for row in rows:
            node = row["node"]
            key = episode + "/" + node
            original = (after if label == retake else before)[key]
            assert (row["taskId"], row["runId"], row["imageHash"], row["shot"]) == (
                original["taskId"], original["run"], original["hash"], original["shot"])
            assert Path(row["image"]).name == original["file"]
            assert row["shot"] in shots and (key == target) == manual
            if manual:
                assert episode == "E02" and row["shot"] == shots[1]
            assert row["mode"] == "layout" and row["auxHashes"] == hashes
            assert ctx["edits"][node]["seriesReferenceIds"] == [asset["id"]]
            assert row["workflow"] == req["frameDefaults"]["imageService"]
            value = nodes[node]["value"]
            assert asset["id"] in [c["assetId"] for c in value["seriesCharacters"]]
            generation = value["generationDetails"][-1]
            assert generation["frameGuide"]["sha256"] == row["initHash"]
            assert sha256(generation["prompt"].encode()).hexdigest() == row["promptHash"]
            assert scene["time"] in generation["prompt"]
            if manual:
                assert ctx["edits"][node]["prompt"] in generation["prompt"]
            bound.add((ctx["seriesKey"], row["workflow"], scene["id"], scene["version"]))
            review = value.get("visualReview") or {}
            if summary.get("input") == "flash":
                assert review["model"] == "deepseek-flash"
                assert review["inputs"]["images"][0]["sha256"] == row["imageHash"]
            row.update(sample=label, series=ctx["seriesKey"], episode=episode, number=shots.index(row["shot"]) + 1,
                       image="out/_workflow_media/" + original["file"], time=scene["time"],
                       sceneId=scene["id"], sceneVersion=scene["version"], characterId=asset["id"],
                       characterVersion=asset["version"], review=review.get("verdict", "unreviewed"))
            proof.append(row)
    assert len(bound) == 1 and len({r["time"] for r in proof}) == 2
    assert len(proof) == len({r["taskId"] for r in proof}) == len({r["imageHash"] for r in proof}) == 7
    assert len({r["shot"] for r in proof}) == 6
    ledger = root / "resumed" if (root / "resumed").is_dir() else root
    assert {r["taskId"] for r in proof} == {json.loads((ledger / f"receipt-{i}.json").read_text("utf8"))["taskId"]
                                           for i in range(1, 8)}
    assert len(list(ledger.glob("receipt-*.json"))) == len(list(ledger.glob("request-*.json"))) == 7
    return sorted(proof, key=lambda r: (r["episode"], r["number"], r["sample"] == retake))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("--output", required=True, type=Path, help="Original local ComfyUI output folder")
    parser.add_argument("--editor", type=Path, help="Original LiteGraph JSON for this sample")
    parser.add_argument("--write-proof", action="store_true", help="Exclusively create proof.json in the run directory")
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Run with Python assertions enabled")
    check = verify_series if (args.base / "E01").is_dir() else verify
    if (args.base / "proposal.json").is_file():
        check = verify_season
    proof = json.dumps(list(check(args.base, args.output, args.editor)), ensure_ascii=False, indent=2)
    if args.write_proof:
        with (args.base / "proof.json").open("x", encoding="utf8") as record:
            record.write(proof)
    print(proof)
