"""P3 local season acceptance. Scripted creative input, real season API, no cloud or resubmission."""
import argparse
import base64
from hashlib import sha256
import json
from pathlib import Path
import sys
from threading import Lock
from uuid import uuid4

from comfy_canvas_smoke import ROOT, isolate
from comfy_restart_smoke import save, wait

SCRIPTS = (
    "[场1] 外景·老车站站台·清晨\n@林夏 独自站在蓝色雨棚下，手里拿着白色信封。林夏低头看向白色信封。林夏握紧白色信封望向铁轨。",
    "[场1] 外景·老车站站台·黄昏\n@林夏 仍站在蓝色雨棚下，手里拿着白色信封。林夏站在蓝色长椅旁打开白色信封。林夏读完信，微笑着抬起头。",
)
BRIEF = "短黑发的成年男子林夏，白衬衫黑领带，背黑色双肩包，在老车站站台等待。蓝色钢架雨棚、蓝色长椅，手持白色信封。"
INTENT = dict(output="series", channel="comfyui", prompt=BRIEF, shots=3, scenes=1, seconds=15,
              episodes=["清晨，林夏握着未拆的信封在站台等车。", "黄昏，林夏在原来的站台打开信封，读信后微笑。"],
              continuity=["character", "scene"])
MESSAGE = "用 ComfyUI Krea 2 做两集漫剧，每集 1 场、3 镜、15 秒，做到首帧。" + BRIEF
PINS = ("88af79cc98de4b99b6780b0e42bccbd6.png", "20a749d380604df5bc0a18e3146bc861.png")


def fingerprint(path):
    return sha256(path.read_bytes()).hexdigest()


def local_only(event, args):
    if event == "socket.connect" and args[1][:2] != ("127.0.0.1", 8188):
        raise PermissionError("Only the local ComfyUI endpoint is allowed")


def post(api, url, data):
    code, result = api.route("POST", url, data)
    if code not in (200, 201, 202):
        raise RuntimeError((url, code, str(result)[:600]))
    return result


def guarded_submit(jobs, base, submit):
    original = jobs._request
    lock = Lock()
    attempts = []

    def request(endpoint, path, body=None, **options):
        if path != "/prompt":
            if not submit and path.startswith("/upload"):
                raise RuntimeError("Dry run cannot upload")
            return original(endpoint, path, body, **options)
        with lock:
            queue = original(endpoint, "/queue")
            if any(queue.get(key) != [] for key in ("queue_running", "queue_pending")):
                raise RuntimeError("ComfyUI busy, no submission")
            if not submit or len(attempts) >= 7:
                raise RuntimeError("Unexpected image submission")
            graph = body["prompt"]
            # Random output prefixes are transport metadata, not differences in creative input.
            normalized = {k: v for k, v in graph.items() if v["class_type"] != "SaveImage"}
            signature = sha256(json.dumps(normalized, sort_keys=True).encode()).hexdigest()
            if any(rec["hash"] == signature for rec in attempts):
                raise RuntimeError("Duplicate ComfyUI job")
            rec = {"hash": signature}
            attempts.append(rec)
            save(base / f"request-{len(attempts)}.json", graph)
            reply = original(endpoint, path, body, **options)
            rec["taskId"] = reply["prompt_id"]
            save(base / f"receipt-{len(attempts)}.json", rec)
            print("ComfyUI", len(attempts), rec["taskId"], flush=True)
            return reply

    jobs._request = request
    return attempts


def plan_series(api, base, series, model):
    from little_crew.runtime import director_creation
    from little_crew.runtime.engine_canvas import build_engine_plan
    ctx = {"request": {"manual": True, "episodeId": "E01"}, "edits": {},
           "seriesKey": series, "boardId": "board-E01", "nextEpisodeId": "E02"}
    session = post(api, "/v1/director/session", {"mode": "propose", "context": ctx,
                   "projectId": series, "episodeId": "E01"})
    card = director_creation.propose_creation(api.director, ctx, build_engine_plan(ctx["request"]),
                                             INTENT, targets=set(), attachments=[], user_message=MESSAGE)
    assert card["kind"] == "proposal" and not card["autoRun"], card
    code, result = api.director.apply({"context": ctx, "confirmed": True, "id": card["id"]})
    assert code == 200 and result["reuseBoard"] == ctx["boardId"], result
    plans = result["episodePlans"]
    save(base / "proposal.json", {"session": session["id"], "input": INTENT, "card": card, "plans": plans})
    boards = []
    for index, item in enumerate(plans):
        req = item["request"]
        assert build_engine_plan(req)["hash"] == item["hash"]
        assert req["frameDefaults"] == {"imageService": model, "comfyInput": "layout"}
        # Use supplied scripts at the creative boundary. Never silently invoke a configured writer.
        req = {**req, "scriptMode": "direct", "script": SCRIPTS[index], "pace": "fast"}
        boards.append(dict(request=req, edits={}, seriesKey=series, boardId="board-" + req["episodeId"]))
    return "/v1/director/" + session["id"] + "/season", boards


def run_season(api, base, series, model, refs, asset, submit, attempts, *, strength=None, live=None):
    from little_crew.runtime.engine_canvas import build_engine_plan, frame_edits
    if live:
        url, boards = "/v1/director/" + live["session"] + "/season", live["boards"]
    else:
        url, boards = plan_series(api, base, series, model)
    frames = {}
    pins = []
    trace = []
    consumed = []

    def inspect(ctx, op="inspect", **options):
        plan = build_engine_plan(ctx["request"])
        data = dict(context=ctx, confirmedHash=plan["hash"], op=op, **options)
        return post(api, url, data)

    def finish(ctx, result, label):
        run = wait(api, result["runId"])
        save(base / (label + ".json"), run.as_dict())
        print(label, run.state, flush=True)
        if run.state != "succeeded":
            raise RuntimeError(str(run.as_dict().get("error") or (run.result or {}).get("reason"))[:480])
        api.director_sessions.run_finished(result["runId"])
        if update := run.result.get("replan"):
            ctx["request"] = update["request"]
            ctx["edits"].update(update.get("inheritedEdits", {}))
        for key, node in run.result["nodes"].items():
            if not key.startswith("shot.image:") or not node.get("value"):
                continue
            ep = ctx["request"]["episodeId"]
            media = node["value"]["image"].split("/")[-1]
            path = base / "out/_workflow_media" / media
            handoff = node["handoff"]
            job = handoff["job"]
            assert job["workflow"] == model and any(i["artifact"] == "shot.list" and i["version"]
                                                 for i in handoff["inputs"])
            frames[ep + "/" + key] = dict(file=media, hash=fingerprint(path), shot=handoff["shotId"],
                                            taskId=job["taskId"], run=result["runId"])
        return run

    def manual(ctx, key, label):
        req = ctx["request"]
        body = dict(plan=req, seriesKey=series, boardId=ctx["boardId"], confirmedHash=build_engine_plan(req)["hash"],
                    edits=ctx["edits"], target=key, reuseInputs=True, force=True)
        if live:
            body["confirmModelUse"] = True
        save(base / (label + "-input.json"), body)
        finish(ctx, post(api, "/v1/engine-workflow", body), label)

    for index, ctx in enumerate(boards):
        if live and index:
            from little_crew.runtime.production_state import closing_state
            prior = boards[index - 1]
            plan = build_engine_plan(prior["request"])
            records = {}
            for node, record, _, current in api.director._node_records(prior, plan):
                if current:
                    records.setdefault(node, record)
            ctx["request"]["productionCarry"] = closing_state(plan, records)
        ep = ctx["request"]["episodeId"]
        assert ep == f"E0{index+1}"
        for stage in range(10):
            label = f"{ep}-{stage}"
            req = ctx["request"]
            plan = build_engine_plan(req)
            keys = [n["id"] for n in plan["nodes"] if n["artifact"] == "shot.image"]
            if keys:
                assert len(keys) == 3, keys
                defaults = frame_edits(req, plan)
                for key in keys:
                    edit = ctx["edits"][key]
                    assert edit == defaults[key], "Storyboard expansion dropped approved workflow defaults"
                    if live:
                        assert edit["vision"] and edit["visionModel"] == "deepseek-flash"
                    assert edit["imageService"] == model and edit["comfyInput"] == "layout"
                    edit.update(referenceImages=refs[1:], seriesReferenceIds=[asset["id"]])
                    if strength is not None:
                        edit["comfyStrength"] = strength
                    edit.setdefault("prompt", "图片 1 仅用于站台空间与陈设，光线按本镜时段切换。")
            save(base / (label + "-context.json"), ctx)
            preview = inspect(ctx, "preview", goal="frames")
            affected = [n["id"] for n in preview["affected"]]
            print(label, preview["target"], affected, flush=True)
            save(base / (label + "-preview.json"), preview)
            drawing = set(affected).intersection(keys)
            if drawing:
                assert drawing == set(keys)
                scene, = plan["sceneBindings"]
                pins.append((scene["id"], scene["version"]))
                save(base / (ep + "-scene.json"), scene)
                if not submit:
                    break
                if index:
                    takeover = keys[1]
                    ctx["edits"][takeover]["prompt"] += ("保留分镜原有动作，侧光照亮手中道具。" if live
                        else "侧面近景，黄昏夕阳照亮林夏手中的白色信封。")
                    manual(ctx, takeover, "takeover")
                    old = dict(context=ctx, confirmedHash=plan["hash"], goal="frames", op="dispatch",
                               ticket=preview["ticket"], confirmed=True)
                    code, error = api.route("POST", url, old)
                    assert code == 400 and "预览" in error["error"], (code, error)
                    preview = inspect(ctx, "preview", goal="frames")
                    affected = [n["id"] for n in preview["affected"]]
                    assert set(keys).intersection(affected) == set(keys) - {takeover}, affected
                    save(base / "resumed-preview.json", preview)
            dispatch = dict(op="dispatch", confirmed=True, ticket=preview["ticket"], goal="frames")
            started = inspect(ctx, **dispatch)
            assert inspect(ctx, **dispatch) == started
            consumed.append(started["runId"])
            trace.append(dict(stage=label, target=preview["target"], nodes=affected, run=started["runId"]))
            finish(ctx, started, label)
            if drawing:
                status = inspect(ctx)
                save(base / (ep + "-status.json"), status)
                assert not (status["failed"] or status["stale"] or status["active"]), status
                break
        else:
            raise RuntimeError("Season did not reach the image stage")
    assert len(pins) == 2 and pins[0] == pins[1], pins
    save(base / "stages.json", trace)
    if not submit:
        assert not attempts
        print("Both three-frame dispatches previewed. No images submitted.")
        return
    assert len(frames) == len(attempts) == 6 and len(set(consumed)) == len(consumed)
    before = frames.copy()
    save(base / "before.json", before)
    target = "E02/" + takeover
    boards[1]["edits"][takeover]["prompt"] = (
        "图片 1 仅用于站台空间与陈设。保留分镜动作与景别，暖色夕阳，手指与信件接触处清晰可辨。" if live else
        "图片 1 仅用于站台空间与陈设。改为近景，林夏手中的白色信封已拆开，暖色夕阳照亮信纸。")
    manual(boards[1], takeover, "retake")
    save(base / "after.json", frames)
    for old in before.values():
        assert fingerprint(base / "out/_workflow_media" / old["file"]) == old["hash"]
    assert [key for key in frames if frames[key]["hash"] != before[key]["hash"]] == [target]
    assert len(attempts) == len({a["taskId"] for a in attempts}) == 7
    assert {a["taskId"] for a in attempts} == {r["taskId"] for r in [*before.values(), frames[target]]}
    status = inspect(boards[1])
    save(base / "final-status.json", status)
    assert not (status["failed"] or status["stale"] or status["active"]), status
    save(base / "summary.json", dict(images=len(frames), retake=target, unchanged=5, submissions=len(attempts),
                                     duplicates=0, interventions=1, scene=pins[0], character=asset["id"],
                                     input="flash" if live else "scripted", review="pending"))
    print("Verified 6 frames, 1 takeover, 1 retake, 5 unchanged, 7 unique jobs.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--submit", action="store_true", help="submit up to seven images to localhost")
    parser.add_argument("--strength", type=int, choices=range(5, 91), metavar="5..90")
    parser.add_argument("--workflow", type=Path, required=True)
    parser.add_argument("--preset", choices=["D"], help="Derive the D variant in the isolated registry only")
    parser.add_argument("--references", type=Path, nargs=2, default=[
        ROOT / "outputs/acceptance/p1-series-02/out/_workflow_media" / name for name in PINS])
    args = parser.parse_args()
    if not __debug__:
        raise SystemExit("Run with Python assertions enabled")
    sys.addaudithook(local_only)
    base = args.output.resolve()
    base.mkdir(parents=True, exist_ok=False)
    isolate(base)
    from little_crew.runtime import comfy_jobs as jobs
    api, model, series, refs, asset = setup(base, args.workflow, args.preset, args.references)
    attempts = guarded_submit(jobs, base, args.submit)
    run_season(api, base, series, model, refs, asset, args.submit, attempts, strength=args.strength)


def setup(base, workflow, variant, references):
    from little_crew.runtime import comfy_plugin as plugin
    from little_crew.api.server import ApiServer, episode_series_dir
    from little_crew.runtime.node_workflow_media import publish_image
    from little_crew.runtime.series_characters import save_asset
    assert plugin._home().is_relative_to(base)
    package = plugin.package(ROOT / "tools/desktop/comfy-workflow.json")
    plugin.configure({"action": "enable", "package": base64.b64encode(package).decode()})
    api = ApiServer()
    item = post(api, "/v1/settings/comfy-workflows", {
        "action": "import", "json": workflow.read_text("utf-8-sig"), "name": workflow.stem})
    if variant:
        url = "/v1/settings/comfy-workflows"
        code, listing = api.route("GET", url, {})
        assert code == 200 and len(listing["workflows"]) == 1
        preset = listing["workflows"][0].get("testPreset")
        if not preset:
            raise SystemExit("D requires the original Krea 2 two-LoRA editor graph")
        parent = item["id"]
        item = post(api, url, dict(action="preset", id=parent, **preset))
        assert item["basedOn"] == parent
        assert [x["strength_model"] for x in item["loras"]] == [0, .9]
        post(api, url, {"action": "preferLayout", "id": item["id"]})
        save(base / "preset.json", item)
    folder = base / "out/_workflow_media"
    folder.mkdir(parents=True, exist_ok=True)
    refs = [publish_image(folder, path.resolve()).split("/")[-1] for path in references]
    series = str(uuid4())
    asset = save_asset(episode_series_dir({"seriesKey": series}), folder, {
        "image": refs[0], "episode": "E01", "label": "车站",
        "sheet": {"name": "林夏", "promptFragment": "短黑发的成年男子，白衬衫黑领带，背黑色双肩包。"}})
    save(base / "references.json", dict(character=asset, images=refs,
                                       hashes=[fingerprint(folder / name) for name in refs]))
    return api, item["id"], series, refs, asset


if __name__ == "__main__":
    main()
