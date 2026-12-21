"""Single local, opt-in canvas smoke. Never overwrite, retry, or interrupt a queue."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))


def isolate(base):
    for key, leaf in (("CONFIG_DIR", "config"), ("RUNS_DIR", "runs"), ("OUT_ROOT", "out"),
                      ("PROVIDERS_FILE", "providers.json")):
        os.environ["LITTLE_CREW_" + key] = str(base / leaf)
    os.environ["LITTLE_CREW_SERIES_ROOT"] = str(base / "out")
    os.environ["COMFYUI_ENDPOINT"] = "http://127.0.0.1:8188"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--submit", action="store_true", required=True)
    parser.add_argument("--workflow", type=Path)
    parser.add_argument("--prompt-file", type=Path, help="Use a prepared test prompt for entry-point comparison")
    parser.add_argument("--frame", action="store_true", help="Exercise the professional still designer")
    parser.add_argument("--test-recovery", action="store_true", help="Simulate a client disconnect before fetching PNG")
    parser.add_argument("--triptych", action="store_true", help="Three shot workflow using local rules and one still per shot")
    parser.add_argument("--series", action="store_true", help="Two episodes with shared character and location references")
    parser.add_argument("--shot", type=int, choices=(1, 2, 3), help="Only submit this shot from --triptych")
    parser.add_argument("--layout", action="store_true", help="Build one composition guide from the storyboard")
    parser.add_argument("--reference", type=Path, help="Use one existing still as the init image")
    parser.add_argument("--aux", type=Path, action="append", default=[], help="Auxiliary Krea reference (up to two)")
    parser.add_argument("--strength", type=int, help="Init image retention, 5-90 percent")
    parser.add_argument("--linked", action="store_true", help="Pass --reference through an upstream canvas image")
    args = parser.parse_args()
    if args.series:
        if len(args.aux) != 2 or args.shot or not args.workflow or args.reference:
            parser.error("--series requires --workflow and exactly two --aux inputs, with all shots enabled")
        args.triptych = args.layout = True
    if args.aux and (not (args.reference or args.layout) or len(args.aux) > 2 or args.linked):
        parser.error("--aux needs --reference or --layout and accepts up to two images without --linked")
    if args.linked and (not args.reference or args.frame):
        parser.error("--linked requires --reference and a standalone node")
    if args.strength is not None and (not (args.reference or args.layout) or not 5 <= args.strength <= 90):
        parser.error("--strength requires a reference or layout and must be 5 to 90")
    if args.layout and (not args.triptych or args.reference) or args.reference and args.triptych:
        parser.error("--layout requires --triptych; --reference is for standalone shots")
    if args.shot and not args.triptych:
        parser.error("--shot requires --triptych")
    if args.triptych and (args.test_recovery or args.frame or args.prompt_file):
        parser.error("--triptych is a standalone multi-node check")
    base = args.output.resolve()
    base.mkdir(parents=True, exist_ok=False)
    isolate(base)
    from little_crew.runtime import comfy_plugin as plugin, comfy_jobs as jobs
    from little_crew.api.server import ApiServer
    from little_crew.runtime.engine_canvas import build_engine_plan

    assert plugin._home().is_relative_to(base)
    data = plugin.package(ROOT / "tools/desktop/comfy-workflow.json")
    plugin.configure({"action": "enable", "package": base64.b64encode(data).decode()})
    model = plugin.CHOICE
    api = ApiServer()
    if args.workflow:
        code, item = api.route("POST", "/v1/settings/comfy-workflows", {
            "action": "import", "json": args.workflow.read_text("utf-8-sig"), "name": args.workflow.stem})
        if code != 200:
            raise SystemExit(str(item))
        model = item["id"]
    if args.series:
        from uuid import uuid4
        from little_crew.runtime import director_comfy
        from little_crew.runtime.node_workflow_media import publish_image
        choice = director_comfy.choose(api.director, {}, "用本地 ComfyUI 多图参考", 2, lambda msg, *_: {"error": msg})
        assert choice.get("id") == model, choice
        folder = base / "out/_workflow_media"
        folder.mkdir(parents=True, exist_ok=True)
        refs = [publish_image(folder, path.resolve()).split("/")[-1] for path in args.aux]
        series = str(uuid4())
        from little_crew.api.server import episode_series_dir
        from little_crew.runtime.series_characters import save_asset
        asset = save_asset(episode_series_dir({"seriesKey": series}), folder, {
            "image": refs[0], "episode": "E01", "label": "车站",
            "sheet": {"name": "林夏", "promptFragment": "黑色短发的青年男性，白衬衫、黑色领带，肩背黑色书包。"}})
        (base / "character.json").write_text(json.dumps(asset, ensure_ascii=False), encoding="utf8")
        location = None
        for ep, script in [
            ("E01", "[场1] 外景·老车站站台·清晨\n@林夏 拿着信等待。列车从远处驶来。林夏抬头望向列车。"),
            ("E02", "[场1] 外景·老车站站台·黄昏\n@林夏 站在长椅旁。林夏打开信封。林夏微笑着抬起头。"),
        ]:
            plan = {"episodeId": ep, "sceneContinuity": True, "script": script, "shotCount": 3,
                    "pace": "fast", "products": ["shot.image", "character.sheet"]}
            compiled = build_engine_plan(plan)
            scene, = compiled["sceneBindings"]
            pin = scene["id"], scene["version"]
            assert location is None or location == pin
            location = pin
            frames = ["shot.image:shot-%03d" % n for n in range(1, 4)]
            body = {"plan": plan, "seriesKey": series, "boardId": ep, "confirmedHash": compiled["hash"],
                    "edits": {k: {"imageService": model, "comfyInput": "layout",
                                  "referenceImages": refs[1:], "seriesReferenceIds": [asset["id"]]}
                              for k in frames}}
            (base / ep).mkdir()
            (base / ep / "binding.json").write_text(json.dumps(scene, ensure_ascii=False), encoding="utf8")
            submit(api, args, base / ep, model, body, frames)
        return
    request = {"manual": True, "additions": [{"artifact": "shot.image", "freeCreation": True,
                "id": "station", "position": {"x": 0, "y": 0}}]}
    if args.frame:
        entry = request["additions"][0]
        entry.pop("freeCreation")
        entry["shotNumber"] = 1
    key = "shot.image:manual-station"
    prompt = "Watercolor storyboard, empty rural train platform at sunrise, a single blue bench, soft mist, warm sunlight, wide view, no text"
    if args.prompt_file:
        prompt = args.prompt_file.read_text("utf-8-sig").strip()
    body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "target": key,
            "boardId": "p1station", "edits": {key: {"imageService": model, "sourceText": prompt}}}
    if args.frame:
        body["edits"][key]["inputMode"] = "manual"
    if args.triptych:
        request = {"script": "[场1] 清晨的站台\n@林夏 拿着信等待。列车从远处驶来。林夏抬头望向列车。",
                   "shotCount": 3, "pace": "fast", "products": ["shot.image", "character.sheet"]}
        frames = ["shot.image:shot-%03d" % n for n in range(1, 4)]
        body = {"plan": request, "confirmedHash": build_engine_plan(request)["hash"], "boardId": "station3",
                "edits": {k: {"imageService": model} for k in frames}}
        if args.shot:
            frames = [frames[args.shot - 1]]
            body["target"] = frames[0]
    if args.layout or args.reference:
        for edit in body["edits"].values():
            edit["comfyInput"] = "layout" if args.layout else "image"
            if args.strength is not None:
                edit["comfyStrength"] = args.strength
            if args.reference or args.aux:
                from little_crew.runtime.node_workflow_media import publish_image
                folder = base / "out/_workflow_media"
                folder.mkdir(parents=True, exist_ok=True)
                paths = ([args.reference] if args.reference else []) + args.aux
                names = [publish_image(folder, path.resolve()).split("/")[-1] for path in paths]
                if args.aux:
                    edit.update(referenceImages=names, comfyInput="layout" if args.layout else "multi")
                else:
                    edit["referenceImage"] = names[0]
    if args.linked:
        source = "shot.image:manual-source"
        request["additions"].insert(0, dict(request["additions"][0], id="source", position={"x": -400, "y": 0}))
        request["links"] = [{"from": source, "to": key}]
        body["edits"][source] = {"referenceImage": body["edits"][key].pop("referenceImage"), "adoptReference": True}
        body["confirmedHash"] = build_engine_plan(request)["hash"]
    submit(api, args, base, model, body, frames if args.triptych else [key])


def submit(api, args, base, model, body, frames):
    from little_crew.runtime import comfy_plugin as plugin, comfy_jobs as jobs
    from little_crew.runtime.run_registry import RunState
    from little_crew.api.server import ApiServer
    root = base.parent if args.series else base
    key = frames[0]
    q = jobs._request(plugin.endpoint(), "/queue")
    if q.get("queue_running") != [] or q.get("queue_pending") != []:
        raise SystemExit("Queue busy or unavailable. No submission.")
    (base / "request.json").write_text(json.dumps(body, ensure_ascii=False), encoding="utf8")
    requests = []
    original = jobs._request

    def track(endpoint, path, body=None, **options):
        if path == "/prompt":
            if requests.count(path) >= (len(frames) if args.triptych else 1):
                raise RuntimeError("Unexpected duplicate submission")
        requests.append(path.split("?")[0])
        if args.test_recovery and path.startswith("/view?") and requests.count("/view") == 1:
            raise ValueError("Simulated connection loss before image retrieval")
        return original(endpoint, path, body, **options)

    jobs._request = track
    try:
        code, payload = api.route("POST", "/v1/engine-workflow", body)
        if code != 202:
            raise SystemExit(str(payload)[:400])
        rid = payload["runId"]
        print("canvas", rid, flush=True)
        run = api.runs.get(rid)
        while run.state not in RunState.TERMINAL:
            time.sleep(1)
    finally:
        if args.series:
            jobs._request = original
    (base / "run.json").write_text(json.dumps(run.as_dict(), ensure_ascii=False, indent=2), encoding="utf8")
    print(run.state, flush=True)
    api = ApiServer()
    tasks = next(t for t in api.route("GET", "/v1/tasks", {})[1]["tasks"] if t["runId"] == rid)["jobs"]
    if args.triptych:
        (base / "requests.json").write_text(json.dumps(requests), encoding="utf8")
        assert run.state == "succeeded", run.as_dict().get("error") or str(run.result)[:260]
        assert requests.count("/prompt") == len(tasks) == len(frames)
        assert not args.layout or requests.count("/upload/image") == len(frames) * (1 + len(args.aux))
        nodes = run.result["nodes"]
        assert len({nodes[k]["handoff"]["shotId"] for k in frames}) == len(frames)
        for key in frames:
            trace = nodes[key]["handoff"]
            media = nodes[key]["value"]["image"]
            assert trace["job"]["workflow"] == model
            assert any(x["artifact"] == "shot.list" and x["version"] for x in trace["inputs"])
            assert any(t["taskId"] == trace["job"]["taskId"] and t["media"] == media for t in tasks)
            target = next((root / "out").rglob(media.split("/")[-1]))
            print(trace["shotId"], trace["job"]["taskId"], media, hashlib.sha256(target.read_bytes()).hexdigest())
        return
    if not tasks:
        raise SystemExit(str(run.as_dict().get("error") or "Missing job")[:360])
    job = tasks[0]
    if args.test_recovery:
        assert requests.count("/view") == 1 and job["canRetrieve"]
        url = "/v1/tasks/" + rid + "/retrieve"
        code, reply = api.route("POST", url, {"nodeId": key})
        assert code == 202, reply
        recovered = api.runs.get(reply["runId"])
        while recovered.state not in RunState.TERMINAL:
            time.sleep(1)
        (base / "recovered.json").write_text(json.dumps(recovered.as_dict(), ensure_ascii=False, indent=2), encoding="utf8")
        assert recovered.state == "succeeded" and recovered.result["versionSaved"]
        assert api.route("POST", url, {"nodeId": key})[1]["runId"] == recovered.run_id
        media = recovered.result["media"]
    else:
        if run.state != "succeeded":
            raise SystemExit(str(run.as_dict().get("error"))[:360])
        media = run.result["nodes"][key]["value"]["image"]
        assert job["media"] == media
    (base / "requests.json").write_text(json.dumps(requests), encoding="utf8")
    assert job["taskId"] and requests.count("/prompt") == 1
    assert not args.reference or requests.count("/upload/image") == 1 + len(args.aux)
    target = next((base / "out").rglob(media.split("/")[-1]))
    print(job["taskId"], media, hashlib.sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    main()
