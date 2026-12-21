"""Station held-out shots. Only submit to loopback, never resend an ambiguous task."""
import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path
import sys
from uuid import uuid4

from comfy_season_smoke import ROOT, fingerprint, guarded_submit, isolate, local_only, save


def read(path):
    return json.loads(path.read_text("utf8"))


def character_only(prompt):
    """Adapt only the removed reference's index and legend."""
    for part in ("图片 1 仅用于站台空间与陈设，光线按本镜时段切换。", "图片 1 仅用于站台空间与陈设。", "图片 1：上传。"):
        prompt = prompt.replace(part, "")
    return prompt.replace("图片 2 仅对应", "图片 1 仅对应").replace("\n\n", "\n").strip()


def plan(src, dest):
    from little_crew.runtime import frame_layout, frame_direction
    media = dest / "media"
    media.mkdir()
    def copy(name):
        name = Path(name).name
        target = media / name
        data = (src / "out/_workflow_media" / name).read_bytes()
        if not target.exists():
            with target.open("xb") as f:
                f.write(data)
        assert target.read_bytes() == data
        return name
    proof = read(src / "proof.json")
    refs = read(src / "references.json")
    images = [copy(refs["images"][1]), copy(refs["character"]["image"])]
    rows = {}
    for size, ep, number in [("wide", "E01", 1), ("close", "E02", 3)]:
        r, = [t for t in proof if (t["episode"],t["number"]) == (ep,number)]
        detail = read(src / (r["sample"]+".json"))["result"]["nodes"][r["node"]]["value"]["generationDetails"][-1]
        assert sha256(detail["prompt"].encode()).hexdigest() == r["promptHash"]
        assert r["strength"] == 28 and r["seed"] == 20261216
        name, guide = copy(r["image"]), copy(detail["frameGuide"]["image"])
        assert fingerprint(media / name) == r["imageHash"] and fingerprint(media / guide) == r["initHash"]
        rows[size] = dict(prompt=detail["prompt"], opening=detail["shotSlate"]["opening"], images=images,
                          guide=guide, original=name, receipt=r["taskId"], workflow=r["workflow"])
    # The archived medium shot shows an already opened letter. Author a separate opening for this control.
    opening = "林夏独自站在老车站蓝色雨棚下的长椅旁，低头用双手拆开白色信封。"
    shot = dict(shotSize="medium", characters=["林夏"], direction=dict(startState=opening))
    guide = frame_direction.compile_frame(shot, {"params":{"comfyInput":"layout"}})["layout"]
    assert guide["paper"] == "opening"
    data = frame_layout.draw(guide, 1024, 576)
    name = sha256(data).hexdigest()[:32]+".png"
    (media / name).write_bytes(data)
    prompt = ("图片 1 仅用于站台空间与陈设。\n" + opening + "\n中景，腰部以上入镜，平视，黄昏。"
              "\n短黑发的成年男子，白衬衫黑领带，背黑色双肩包。\n图片 2 仅对应「林夏」身份。\n日系手绘漫画风格")
    rows["medium"] = dict(prompt=prompt, opening=opening, images=images, guide=name, workflow=r["workflow"])
    save(dest / "cases.json", rows)
    save(dest / "files.json", {p.name:fingerprint(p) for p in media.iterdir()})
    return rows


def register(src, root):
    from little_crew.runtime import comfy_plugin as plugin, comfy_workflows as wf
    package = plugin.package(ROOT / "tools/desktop/comfy-workflow.json")
    plugin.configure({"action":"enable", "package":base64.b64encode(package).decode()})
    preset = read(src / "preset.json")
    doc = read(src / "config/extensions/comfyui/workflows" / (preset["id"].split("-")[-1]+".json"))
    base = wf.manage({"action":"import","name":doc["name"],"json":doc["graph"]})
    assert base["id"] == preset["id"]
    params = {k:base[k] for k in ("seed","steps","cfg","id")}
    off = wf.manage(dict(params, action="preset", name="Krea 2 · LoRA off",
                         loras=[dict(row,strength_model=0.) for row in base["loras"]]))
    save(root / "versions.json", {"base":base,"off":off})


def render(dest, size, branch, row, models):
    from little_crew.runtime import comfy_jobs as jobs, comfy_inputs, comfy_workflows as wf, comfy_plugin
    folder = dest / (branch+"-"+size)
    folder.mkdir(exist_ok=False)
    media = dest / "media"
    base = models["base"]
    assert base["id"] == row["workflow"]
    if branch == "A" and row.get("original"):
        save(folder/"result.json",dict(image="media/"+row["original"],task=row["receipt"],
                                        hash=fingerprint(media/row["original"]),reused=True))
        return
    choice = models["off" if branch == "B" else "base"]["id"]
    refs = row["images"][1:] if branch == "C" else row["images"]
    prompt = character_only(row["prompt"]) if branch in ("C", "F") else row["prompt"]
    graph, slots, info = wf.load(choice)
    graph[slots["prompt"]]["inputs"]["text"] = prompt
    latent = graph[slots["latent"]]["inputs"]
    assert latent["batch_size"] == 1 and (latent["width"],latent["height"]) == (1024,576)
    assert base["seed"] == info["seed"] == "20261216"
    if branch == "D":
        loaders = comfy_inputs.bind_visual(graph, slots, len(refs))
        assert graph[slots["sampler"]]["inputs"]["denoise"] == 1
    else:
        loaders = comfy_inputs.bind(graph, slots, "", 28, extras=1 if branch == "F" else len(refs))
        refs = [row["guide"], *refs]
    endpoint = comfy_plugin.endpoint()
    jobs._check(endpoint, graph, info["model"])
    images = []
    for i,name in enumerate(refs):
        path = media / name
        dims = (1024,576) if i == 0 and branch != "D" else comfy_inputs.reference_size(path,512,512)
        images.append(comfy_inputs.prepare(path,*dims))
    if branch == "F":
        from comfy_staging import composite
        images = composite(*images)
    for loader,png in zip(loaders,images,strict=True):
        graph[loader]["inputs"]["image"] = comfy_inputs.upload(endpoint,png,jobs._request)
    prefix = "LittleCrew_"+uuid4().hex
    graph[slots["save"]]["inputs"]["filename_prefix"] = prefix
    raw = jobs._request
    try:
        receipts = guarded_submit(jobs, folder, True)
        reply = jobs._request(endpoint, "/prompt", {"prompt":graph,"client_id":uuid4().hex})
        assert reply["prompt_id"] == receipts[0]["taskId"]
    finally:
        jobs._request = raw
    url = jobs._wait(endpoint, reply["prompt_id"], prefix, folder, output=slots["save"])
    name = Path(url).name
    assert (folder/name).is_file()
    save(folder/"result.json", dict(image=folder.name+"/"+name,task=reply["prompt_id"],
                                   hash=fingerprint(folder/name),reused=False))


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("source",type=Path)
    p.add_argument("dest",type=Path)
    p.add_argument("--submit",action="store_true")
    p.add_argument("--staged",action="store_true",help="Only test spatial reference fusion")
    args=p.parse_args()
    if not __debug__:
        p.error("Assertions required")
    sys.addaudithook(local_only)
    root = args.dest.resolve()
    isolate(root)
    if not root.exists():
        root.mkdir(parents=True)
        plan(args.source,root)
        register(args.source,root)
    for name,digest in read(root/"files.json").items():
        assert fingerprint(root/"media"/name)==digest
    rows, models = read(root/"cases.json"),read(root/"versions.json")
    if not args.submit:
        print("Local comparison prepared. No submissions.")
        return
    for branch in ("F" if args.staged else "ABCD"):
        for size in ("wide","medium","close"):
            folder = root/(branch+"-"+size)
            if folder.exists():
                result=read(folder/"result.json")
                assert fingerprint(root/result["image"])==result["hash"]
                continue
            print(branch,size,flush=True)
            render(root,size,branch,rows[size],models)


if __name__=="__main__":
    main()
