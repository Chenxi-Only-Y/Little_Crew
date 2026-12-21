"""Opt-in P3 acceptance: paid Flash text/vision only, isolated D recipe and local ComfyUI frames."""
from __future__ import annotations

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from threading import Lock
import time
from uuid import uuid4

import comfy_season_smoke as smoke

MODEL = "deepseek-flash"
LIMITS = {"text": 24, "vision": 10}
BRIEF = (
    "请用本机 ComfyUI 的 Krea 2 · D 分镜构图工作流制作两集连续漫剧《站台来信》，"
    "用创意分集，每集一场、正好三镜、15 秒，制作到首帧。文本和首帧视觉抽检都用 deepseek-flash。"
    "全剧只有成年男子林夏一人出镜，短黑发，白衬衫黑领带，背黑色双肩包。"
    "同一地点老车站站台，蓝色钢架雨棚、蓝色长椅。共用人物、场景和道具设定。日系手绘漫画风格。"
    "第一集清晨，林夏在雨棚下等车，低头看手中未拆的白色信封，最后握紧信封望向铁轨。"
    "第二集黄昏，林夏仍在原地，拆开白色信封读信，最后微笑着抬起头。"
    "每镜单人站姿，人物必须入镜，景别用全景、中景或近景，不拍空景、手部特写或主观视角。"
    "开场就呈现本镜关键动作的可见姿势。只做首帧，使用已有参考图，无需生成其他图片、视频、音频或白模。"
)


def read(path):
    return json.loads(path.read_text("utf8"))


def guard_requests(base, endpoint):
    """Pre-debit attempts including transport failures. Persist only metadata, never keys or request bodies."""
    lock = Lock()

    def guard(event, args):
        if event != "urllib.Request":
            return
        url, body, _, method = args
        if url.startswith("http://127.0.0.1:8188/"):
            return
        if url != endpoint or method != "POST":
            raise ValueError("Only the approved DeepSeek endpoint and localhost are allowed")
        data = json.loads(body)
        if data.get("model") != MODEL or data.get("n", 1) != 1:
            raise ValueError("Unapproved model or batch")
        pictures = sum(p.get("type") == "image_url" for m in data["messages"]
                       if isinstance(m.get("content"), list) for p in m["content"])
        kind = "vision" if pictures else "text"
        signature = sha256(body).hexdigest()
        with lock:
            entries = list(base.glob("sent-" + kind + "-*.json"))
            if len(entries) >= LIMITS[kind] or any(read(p)["sha256"] == signature for p in entries):
                raise ValueError("Request limit reached or duplicate charge blocked")
            smoke.save(base / f"sent-{kind}-{len(entries)+1:02}.json",
                       dict(sha256=signature, model=MODEL, images=pictures, time=time.time()))
            print(kind, len(entries)+1, flush=True)
    return guard


def plan(api, base, model, series):
    from little_crew.runtime.engine_canvas import build_engine_plan
    context = dict(seriesKey=series, boardId=str(uuid4()), nextEpisodeId="E02", edits={},
                   request=dict(manual=True, episodeId="E01", additions=[], productionShotTarget=3,
                                productionSeconds=15, productionSceneTarget=1, sceneContinuity=True))
    session = smoke.post(api, "/v1/director/session", dict(context=context, projectId=series,
                                                        episodeId="E01", mode="propose"))
    url = "/v1/director/" + session["id"] + "/"
    def state():
        status, current = api.route("GET", url + "state", {})
        assert status == 200
        return current
    smoke.save(base / "goal.json", dict(brief=BRIEF, model=model, series=series, session=session["id"], limits=LIMITS))
    result = smoke.post(api, url + "message", dict(message=BRIEF, expectedPlanVersion=state()["planVersion"],
                        idempotencyKey=uuid4().hex, workflowVersion=2, modelId=MODEL, reasoningEffort="low",
                        preferModel=True, automation="low"))
    smoke.save(base / "answer.json", result)
    for _ in range(360):
        st = state()
        if st.get("pending"):
            break
        time.sleep(.5)
    smoke.save(base / "state.json", st)
    card, = st["pending"]
    assert card["op"] == "production"
    def confirm(decision, **kw):
        return smoke.post(api, url+"confirm", dict(actionId=card["id"], idempotencyKey=card["id"],
                         expectedPlanVersion=card["expectedPlanVersion"], decision=decision, **kw))
    created = confirm("approve", selectedNodeIds=[])
    smoke.save(base / "creation.json", created)
    assert len(created["episodePlans"]) == 2
    boards = []
    for i, item in enumerate(created["episodePlans"]):
        req = item["request"]
        assert req["episodeId"] == f"E0{i+1}" and req["productionShotTarget"] == 3
        assert req["productionSceneTarget"] == 1 and req["productionSeconds"] == 15
        assert req["scriptMode"] == "revise" and build_engine_plan(req)["hash"] == item["hash"]
        assert req["frameDefaults"] == dict(imageService=model, comfyInput="layout", visionModel=MODEL)
        assert set(req["products"]) == {"script.draft","script.planning","script.final","character.sheet",
                                        "scene.library","shot.list","shot.image"}
        assert {e["model"] for e in item["edits"].values() if e.get("model")} == {MODEL}
        boards.append(dict(seriesKey=series, boardId=created["reuseBoard"] if not i else str(uuid4()),
                           request=req, edits=item["edits"]))
    confirm("applied", context=dict(boards[0],nextEpisodeId="E03"))
    smoke.save(base / "proposal.json", dict(session=session["id"], series=series, boards=boards,
                                           model=model, brief=BRIEF))
    print("Confirmed real director plan", flush=True)


def compare(base, job):
    """Review the six current frames in narrative order, excluding the superseded take."""
    from little_crew.runtime import production_review
    proof = read(base / "proof.json")
    samples = []
    for row in proof:
        if row["sample"] == "takeover":
            continue
        origin = read(base / (row["sample"] + ".json"))
        node = row["node"]
        plan = {"episodeId": row["episode"], "nodes": [{"id": node, "artifact": "shot.image"}]}
        sample, = production_review.collect(plan, origin["result"]["nodes"], base / "out/_workflow_media")
        assert sample[0] == row["number"] and smoke.fingerprint(sample[2]) == row["imageHash"]
        assert row["workflow"] == job["model"] and row["series"] == job["series"]
        samples.append(sample)
    assert [s[0] for s in samples] == [1,2,3,1,2,3]
    smoke.save(base / "comparison-input.json", [r["imageHash"] for r in proof if r["sample"] != "takeover"])
    result = production_review.compare(samples, MODEL)
    smoke.save(base / "comparison.json", result)
    print("Cross-episode review", result.get("verdict"), str(result.get("error", ""))[:160])


def supplement(base, job):
    """One manual format-only recheck. Never replace a verdict or grant release."""
    from little_crew.agent.llm import LlmClient
    from little_crew.runtime.node_workflow_media import media_path
    from little_crew.runtime.visual_comparison import audit_images, evidence
    rows = [r for r in read(base / "proof.json") if r["sample"] != "takeover"]
    assert [r["imageHash"] for r in rows] == read(base / "comparison-input.json")
    row, = [r for r in rows if r["review"] == "unverified"]
    assert row["series"] == job["series"] and row["workflow"] == job["model"]
    value = read(base / (row["sample"] + ".json"))["result"]["nodes"][row["node"]]["value"]
    first = value["visualReview"]
    assert first["model"] == MODEL and first["reviewDiagnostics"]["code"] == "schema"
    inputs = first["inputs"]
    assert row["imageHash"] == inputs["images"][0]["sha256"]
    samples = [(i["label"], media_path(base / "out/_workflow_media", i["file"])) for i in inputs["images"]]
    assert evidence(samples, inputs["brief"]) == inputs
    client = LlmClient(MODEL, max_retries=0, timeout_s=100)
    client.require_license(vision=True)
    prompt = inputs["brief"] + "\n输出前逐条核对枚举。fault 只能使用规范中列出的值，无法归类填 other。"
    request = evidence(samples, prompt)
    smoke.save(base / "supplement-input.json", dict(node=row["node"], inputs=request))
    report = audit_images(client, samples, prompt, what="格式补检", allow_recovery=False, contract=first["contract"])
    assert evidence(samples, prompt) == request
    smoke.save(base / "supplement.json", dict(node=row["node"], model=MODEL, imageHash=row["imageHash"], report=report))
    print("Supplemental observation only", report["verdict"], str(report.get("error", ""))[:150])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", type=Path)
    parser.add_argument("--workflow", type=Path)
    parser.add_argument("--references", nargs=2, type=Path, metavar=("CHARACTER", "LOCATION"),
                        help="Approved test images sent to Flash for visual checks")
    parser.add_argument("--stage", required=True, choices=["plan", "run", "compare", "supplement"])
    parser.add_argument("--live", action="store_true", help="Bill up to 24 Flash text and 10 Flash vision calls in total")
    parser.add_argument("--vision-limit", type=int, choices=range(1, 11), default=10,
                        help="Lower the cumulative vision ceiling, including additional observations")
    args = parser.parse_args()
    LIMITS["vision"] = args.vision_limit
    if not __debug__ or not args.live:
        parser.error("--live and enabled assertions required")
    base = args.base.resolve()
    if args.stage == "plan":
        if not args.workflow or not args.references or not all(p.is_file() for p in [args.workflow, *args.references]):
            parser.error("Provide the local two-LoRA graph and two approved test references")
        base.mkdir(parents=True, exist_ok=False)
    smoke.isolate(base)
    from little_crew.runtime import director_dialogue, comfy_jobs
    from little_crew import net
    from little_crew.api.server import ApiServer
    client = director_dialogue.select_client(MODEL)
    client.require_license()
    backend = client.spec.backends[0]
    endpoint = backend.endpoint.rstrip("/") + backend.path
    if backend.insecure_tls or endpoint != "https://api.deepseek.com/chat/completions" or os.environ.get(net.ENV_NO_VERIFY):
        raise ValueError("Verified DeepSeek connection required")
    sys.addaudithook(guard_requests(base, endpoint))
    if args.stage == "plan":
        api, model, series, _, _ = smoke.setup(base, args.workflow, "D", args.references)
        plan(api, base, model, series)
        return
    job = read(base / "proposal.json")
    assert job["brief"] == BRIEF and read(base / "goal.json")["limits"] == LIMITS
    if args.stage == "run":
        refs = read(base / "references.json")
        assert not list(base.glob("request-*.json")) and not (base / "E01-0-context.json").exists()
        attempts = smoke.guarded_submit(comfy_jobs, base, True)
        smoke.run_season(ApiServer(), base, job["series"], job["model"], refs["images"], refs["character"], True,
                         attempts, strength=28, live=job)
    elif args.stage == "supplement":
        supplement(base, job)
    else:
        compare(base, job)


if __name__ == "__main__":
    main()
