"""Compile a restricted local text-to-image graph from editor or API JSON.

Only an explicit, typed sublanguage can run. Never install nodes, execute notes,
send saved prompts, or trust file destinations supplied by a workflow.
"""
from __future__ import annotations

from hashlib import sha256
import json
import math
from pathlib import Path
import re

from little_crew.runtime import comfy_plugin as plugin

PREFIX = "comfyui:wf-"
KREA = "krea2-turbo"
# Linked inputs in LiteGraph slot order, widget order, output types.
SCHEMA = {
    "UNETLoader": ({}, "unet_name weight_dtype", ["MODEL"]),
    "CLIPLoader": ({}, "clip_name type device", ["CLIP"]),
    "VAELoader": ({}, "vae_name", ["VAE"]),
    "CheckpointLoaderSimple": ({}, "ckpt_name", ["MODEL", "CLIP", "VAE"]),
    "LoraLoader": ({"model": "MODEL", "clip": "CLIP"}, "lora_name strength_model strength_clip", ["MODEL", "CLIP"]),
    "LoraLoaderModelOnly": ({"model": "MODEL"}, "lora_name strength_model", ["MODEL"]),
    "CLIPTextEncode": ({"clip": "CLIP"}, "text", ["CONDITIONING"]),
    "ConditioningZeroOut": ({"conditioning": "CONDITIONING"}, "", ["CONDITIONING"]),
    "EmptyLatentImage": ({}, "width height batch_size", ["LATENT"]),
    "KSampler": ({"model": "MODEL", "positive": "CONDITIONING", "negative": "CONDITIONING", "latent_image": "LATENT"},
                 "seed steps cfg sampler_name scheduler denoise", ["LATENT"]),
    "VAEDecode": ({"samples": "LATENT", "vae": "VAE"}, "", ["IMAGE"]),
    "SaveImage": ({"images": "IMAGE"}, "filename_prefix", []),
}
WEIGHTS = {"UNETLoader": "unet_name", "CLIPLoader": "clip_name", "VAELoader": "vae_name",
           "CheckpointLoaderSimple": "ckpt_name", "LoraLoader": "lora_name", "LoraLoaderModelOnly": "lora_name"}


def _require(ok, message="工作流结构不兼容，请导出 ComfyUI API 格式再试。"):
    if not ok:
        raise ValueError(message)


def _pairs(items):
    result = dict(items)
    _require(len(result) == len(items), "工作流含重复字段。")
    return result


def _id(value):
    _require(type(value) in (int, str) and re.fullmatch(r"[1-9]\d{0,8}", str(value), re.ASCII))
    return str(value)


def _schema(kind):
    _require(isinstance(kind, str) and kind in SCHEMA, f"不支持节点 {str(kind)[:60]}，未导入或执行。")
    return SCHEMA[kind]


def _editor(data):
    links = {}
    for row in data["links"]:
        key, src, slot, target, port, label = row
        _require(key not in links and type(port) is int)
        links[key] = (_id(src), slot, _id(target), port, label)
    graph = {}
    for node in data["nodes"]:
        key, kind = _id(node["id"]), node["type"]
        if kind in ("MarkdownNote", "Note"):
            continue
        _require(node.get("mode", 0) == 0 and key not in graph, "存在旁路、禁用或重复节点，请导出 API 格式。")
        sockets, widgets, _ = _schema(kind)
        params = {}
        for index, port in enumerate(node.get("inputs", [])):
            if port.get("link") is None:
                continue
            src, slot, target, dest, label = links.pop(port["link"])
            name = port["name"]
            _require((target, dest) == (key, index) and name not in params and sockets.get(name) == label,
                     "输入端口与工作流连线不一致。")
            params[name] = [src, slot]
        _require(isinstance(node.get("widgets_values", []), list))
        values = list(node.get("widgets_values", []))
        if kind == "KSampler" and len(values) == 7:
            _require(values.pop(1) == "fixed", "请将种子模式设为 fixed 或导出固定种子的 API 格式。")
        if kind == "CLIPLoader" and len(values) == 2:
            values.append("default")
        _require(len(values) == len(widgets.split()), f"{kind} 的控件数量不匹配，请导出 API 格式。")
        params.update(zip(widgets.split(), values))
        graph[key] = {"class_type": kind, "inputs": params}
    _require(not links, "工作流包含未匹配的连线。")
    return graph


def _validate(graph, *, lora_slots=None):
    kinds = {}
    deps = {}
    for key, node in graph.items():
        kind, params = node["class_type"], node["inputs"]
        sockets, widgets, _ = _schema(kind)
        kinds.setdefault(kind, []).append(key)
        if kind == "CLIPLoader":
            params.setdefault("device", "default")
        _require(set(params) == set(sockets) | set(widgets.split()), f"{kind} 参数不匹配。")
        deps[key] = []
        for name, expected in sockets.items():
            ref = params[name]
            _require(isinstance(ref, list) and len(ref) == 2)
            source, slot = _id(ref[0]), ref[1]
            outputs = _schema(graph[source]["class_type"])[2]
            _require(type(slot) is int and 0 <= slot < len(outputs) and outputs[slot] == expected, "连线类型不匹配。")
            params[name] = [source, slot]
            deps[key].append(source)
        for name in widgets.split():
            value = params[name]
            if name in ("width", "height"):
                _require(type(value) is int and 64 <= value <= 2048 and value % 8 == 0, "尺寸需在 64–2048 且为 8 的倍数。")
            elif name in ("seed", "steps", "batch_size"):
                lo, hi = {"seed": (0, 2**64-1), "steps": (1, 100), "batch_size": (1, 1)}[name]
                _require(type(value) is int and lo <= value <= hi, f"不支持的 {name}，仅支持单张生成。")
            elif name in ("strength_model", "strength_clip", "cfg", "denoise"):
                lo, hi = {"cfg": (0, 100), "denoise": (0, 1)}.get(name, (-10, 10))
                _require(type(value) in (int, float) and lo <= value <= hi and math.isfinite(value))
            elif name in ("text", "filename_prefix"):
                _require(isinstance(value, str))
            else:
                _require(isinstance(value, str) and 0 < len(value) <= 240 and not re.search(r'[:\x00-\x1f]', value)
                         and not any(x in ("", "..", ".") for x in re.split(r"[/\\]", value)), "模型文件名或参数无效。")
    def one(kind):
        _require(len(kinds.get(kind, [])) == 1, f"工作流需要唯一的 {kind} 节点。")
        return kinds[kind][0]

    save, sampler, latent = one("SaveImage"), one("KSampler"), one("EmptyLatentImage")
    order, visiting = [], set()

    def visit(key):
        _require(key not in visiting, "工作流存在循环。")
        if key in order:
            return
        visiting.add(key)
        for source in deps[key]:
            visit(source)
        visiting.remove(key)
        order.append(key)

    visit(save)
    _require(len(order) == len(graph), "存在未连接到最终出图的节点。")
    inputs = graph[sampler]["inputs"]
    positive, negative = (inputs[name][0] for name in ("positive", "negative"))
    _require(graph[positive]["class_type"] == "CLIPTextEncode" and positive != negative)
    if graph[negative]["class_type"] == "ConditioningZeroOut":
        _require(deps[negative] == [positive])
        negative = None
    else:
        _require(graph[negative]["class_type"] == "CLIPTextEncode")
    graph[positive]["inputs"]["text"] = ""
    graph[save]["inputs"]["filename_prefix"] = "LittleCrew"
    if "UNETLoader" in kinds:
        _require("CheckpointLoaderSimple" not in kinds and
                 graph[one("UNETLoader")]["inputs"]["unet_name"] == "krea2_turbo_fp8_scaled.safetensors" and
                 graph[one("CLIPLoader")]["inputs"]["type"] == "krea2", "当前分离式加载仅支持 Krea 2 Turbo FP8。")
        model = KREA
    else:
        _require(graph[one("CheckpointLoaderSimple")]["inputs"]["ckpt_name"] == "sd_xl_base_1.0.safetensors"
                 and "CLIPLoader" not in kinds and "VAELoader" not in kinds, "当前整合模型仅支持 SDXL Base 1.0。")
        model = plugin.MODEL
    keys = [k for k in order if graph[k]["class_type"].startswith("LoraLoader")]
    if lora_slots is not None:
        lora_slots.extend(keys)
    loras = [graph[k]["inputs"] for k in keys]
    _require(len(loras) <= 12, "单个工作流最多支持 12 个 LoRA。")
    slots = dict(prompt=positive, negative=negative, sampler=sampler, latent=latent, save=save)
    info = dict(model=model, width=graph[latent]["inputs"]["width"], height=graph[latent]["inputs"]["height"],
                steps=inputs["steps"], seed=str(inputs["seed"]), sampler=inputs["sampler_name"], cfg=inputs["cfg"],
                scheduler=inputs["scheduler"], denoise=inputs["denoise"], negativePrompt=bool(negative),
                loras=[{k: v for k, v in row.items() if k.startswith(("lora_", "strength_"))} for row in loras],
                inputs=["text", "image"], outputs=["image"], external=False,
                weights=[graph[k]["inputs"][WEIGHTS[graph[k]["class_type"]]] for k in order
                         if graph[k]["class_type"] in WEIGHTS and not graph[k]["class_type"].startswith("LoraLoader")])
    info.update(capabilities(model, info["width"], info["height"], info["weights"]))
    return slots, info


def capabilities(model, width, height, weights):
    """Derived from the validated graph only. These are adapter limits, not a live probe."""
    modes = ["text", "image"]
    if width % 16 == height % 16 == 0:
        modes.append("layout")
    if model == KREA and "qwen3vl_4b_fp8_scaled.safetensors" in weights:
        modes.append("multi")
    return dict(inputModes=modes, maxImages=3 if "multi" in modes else 1,
                layoutReferences=2 if "layout" in modes and "multi" in modes else 0,
                experimental=["multi"] if "multi" in modes else [])


def compile_graph(raw):
    _require(isinstance(raw, str) and 0 < len(raw.encode()) <= 512_000, "请选择 500 KB 内的工作流 JSON。")
    try:
        data = json.loads(raw.lstrip("\ufeff"), object_pairs_hook=_pairs)
        _require(isinstance(data, dict))
        if "nodes" in data:
            data = _editor(data)
        _require(1 <= len(data) <= 48)
        _require(all(isinstance(v, dict) and isinstance(v.get("inputs"), dict) for v in data.values()))
        graph = {_id(k): {"class_type": v["class_type"], "inputs": dict(v["inputs"])} for k, v in data.items()}
        slots, info = _validate(graph)
        encoded = json.dumps(graph, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()
    except (KeyError, TypeError, IndexError, AttributeError, RecursionError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("工作流 JSON 或连线不完整，请核对后重新导入。") from exc
    info["id"] = PREFIX + sha256(encoded).hexdigest()
    return graph, slots, info


def _folder() -> Path:
    return plugin._home() / "workflows"


def load(choice):
    _require(isinstance(choice, str) and re.fullmatch(PREFIX + "[a-f0-9]{64}", choice), "工作流编号无效。")
    try:
        doc = json.loads((_folder() / (choice[len(PREFIX):] + ".json")).read_text("utf8"))
        graph, slots, info = compile_graph(doc["graph"])
        _require(info["id"] == choice and isinstance(doc["name"], str))
    except (KeyError, TypeError, OSError, ValueError, RecursionError) as exc:
        raise ValueError("工作流缺失或内容已变化，请重新导入对应版本。") from exc
    if isinstance(doc.get("basedOn"), str) and re.fullmatch(PREFIX + "[a-f0-9]{64}", doc["basedOn"]):
        info["basedOn"] = doc["basedOn"]
    return graph, slots, dict(info, name=doc["name"])


def resolve(choice, default_graph):
    if choice == plugin.CHOICE:
        graph, slots, info = compile_graph(json.dumps(default_graph))
        return graph, slots, dict(info, id=choice, name="SDXL Base 1.0")
    return load(choice)


def catalog():
    result = []
    for path in sorted(_folder().glob("*.json")):
        try:
            result.append(load(PREFIX + path.stem)[2])
        except ValueError:
            continue  # Never run or substitute a corrupted version.
    return result


def _variant(body):
    """Clone a validated graph. Only numeric widgets may differ from the source."""
    _require(set(body) == {"action", "id", "name", "steps", "cfg", "seed", "loras"}, "预设参数不完整或包含不支持的字段。")
    graph, slots, base = load(body["id"])
    seed = body["seed"]
    _require(isinstance(seed, str) and re.fullmatch("[0-9]{1,20}", seed) and int(seed) < 2**64, "种子需为 64 位无符号整数。")
    sampler = graph[slots["sampler"]]["inputs"]
    sampler.update(steps=body["steps"], cfg=body["cfg"], seed=int(seed))
    rows = body["loras"]
    _require(isinstance(rows, list) and len(rows) == len(base["loras"]), "LoRA 数量与原工作流不符。")
    keys = []
    _validate(graph, lora_slots=keys)
    for key, original, row in zip(keys, base["loras"], rows, strict=True):
        _require(isinstance(row, dict) and set(row) == set(original)
                 and row["lora_name"] == original["lora_name"], "LoRA 文件或顺序与原工作流不符。")
        for field, value in row.items():
            if field == "lora_name":
                continue
            _require(type(value) in (float, int) and -10 <= value <= 10, "LoRA 强度需在 -10 到 10 之间。")
            if original[field] != value:
                graph[key]["inputs"][field] = float(value)
    # JS serialises 1.0 as 1. Retain the original representation for unchanged inputs.
    if sampler["cfg"] == base["cfg"]:
        sampler["cfg"] = base["cfg"]
    return compile_graph(json.dumps(graph, ensure_ascii=False))


def test_preset(info):
    """The D comparison is meaningful only on the original two-loader Krea graph."""
    if info["id"] != PREFIX + "ecf305f0cbde4821deae2e34230e986fb4db9e10e50a5d0433e9d8c7f006cfe5":
        return None
    return dict(name="Krea 2 · D", seed=info["seed"], steps=info["steps"], cfg=info["cfg"],
                loras=[dict(info["loras"][0], strength_model=0.0), info["loras"][1]])


def layout_preference():
    try:
        choice = (plugin._home() / "preferred-layout").read_text("ascii")
    except (OSError, UnicodeError):
        return ""
    return choice if re.fullmatch(PREFIX + "[a-f0-9]{64}", choice) else ""


def parameters(recipe, settings):
    result = {k: recipe[k] for k in ("width", "height", "seed", "steps", "cfg", "sampler", "scheduler", "denoise")}
    for index, row in enumerate(recipe["loras"], 1):
        value = str(row["strength_model"])
        if "strength_clip" in row:
            value += " / 文本 " + str(row["strength_clip"])
        result[f"LoRA {index} · " + row["lora_name"]] = value
    if "comfyStrength" in settings:
        result["denoise"] = (100 - settings["comfyStrength"]) / 100
    return result


def manage(body):
    with plugin.workflow():
        if body is None:
            items = catalog()
            for item in items:
                if preset := test_preset(item):
                    item["testPreset"] = preset
            return {"workflows": items, "preferredLayout": layout_preference()}
        if body.get("action") == "preferLayout":
            from little_crew.runtime import comfy_jobs
            _require(set(body) == {"action", "id"})
            choice = body["id"]
            if choice != "":
                load(choice)
                comfy_jobs.probe(choice, "layout")
            plugin._write(plugin._home() / "preferred-layout", choice.encode("ascii"))
            return {"preferredLayout": choice}
        if body.get("action") == "check":
            from little_crew.runtime import comfy_jobs
            graph, _, info = load(body.get("id"))
            comfy_jobs._check(plugin.endpoint(), graph, info["model"])
            unavailable = {}
            for mode in ("image", "multi"):
                if mode in info["inputModes"]:
                    try:
                        comfy_jobs.probe(info["id"], mode)
                    except ValueError as exc:
                        unavailable[mode] = str(exc)
            if "image" in unavailable and "layout" in info["inputModes"]:
                unavailable["layout"] = unavailable["image"]
            return dict(info, readyModes=[m for m in info["inputModes"] if m not in unavailable],
                        unavailableModes=unavailable)
        variant = body.get("action") == "preset"
        _require(variant or body.get("action") in ("inspect", "import"))
        graph, _, info = _variant(body) if variant else compile_graph(body.get("json"))
        name = body.get("name")
        _require(isinstance(name, str) and 1 <= len(name.strip()) <= 80 and not re.search(r'[\x00-\x1f/\\]', name),
                 "请填写有效的工作流名称。")
        if variant or body["action"] == "import":
            path = _folder() / (info["id"][len(PREFIX):] + ".json")
            if path.exists():
                try:
                    return load(info["id"])[2]
                except ValueError:
                    pass  # Repair a damaged registry entry from a matching, revalidated graph.
            doc = {"name": name.strip(), "graph": json.dumps(graph, ensure_ascii=False)}
            if variant:
                doc["basedOn"] = info["basedOn"] = body["id"]
            plugin._write(path, json.dumps(doc, ensure_ascii=False).encode())
        return dict(info, name=name.strip())
