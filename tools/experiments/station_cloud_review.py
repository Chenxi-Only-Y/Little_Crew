"""Blind frame and continuity review of a fixed cloud AB run. Default is local validation."""
from concurrent.futures import ThreadPoolExecutor
import os
import random
import sys
import time
from station_cloud_ab import (ROOT, SOURCE, KEYS, MODELS, REVIEWER, ACTIVE, prepare, guard, save, read,
                              fingerprint, net)
from little_crew.agent.llm import LlmClient
from little_crew.runtime import frame_acceptance, frame_joint, production_review, frame_landmarks
from little_crew.runtime.frame_finish import padded_format
from little_crew.runtime.frame_face_ratios import attach
from little_crew.runtime.node_workflow_vision import audit_images, inspect_images
from little_crew.runtime.visual_comparison import evidence
from little_crew.ir.visual_language import visual_bible_text


def source_inputs(key, row):
    ep, n = key.split("-")
    old = next(r for r in read(SOURCE / "proof.json") if r["sample"] != "takeover" and r["shot"] == row["shot"])
    records = read(SOURCE / (old["sample"] + ".json"))["result"]["nodes"]
    value = records[old["node"]]["value"]
    shot = read(SOURCE / (ep+"-4.json"))["result"]["nodes"]["shot.list:"+ep]["value"]["shots"][int(n)-1]
    generation = value["generationDetails"][-1]
    assert shot["shotId"] == row["shot"]
    c = row["contract"]
    shared, explicit = c["user"].split("\n", 1)
    camera = dict(shot, continuityFacts=generation["continuityFacts"])
    style = visual_bible_text(*(camera.get(k, "") for k in ("stylePreset", "lighting", "colorPreset")))
    prompt = frame_acceptance.review_brief(c, camera, c["references"], style=style+"\n日系手绘漫画风格",
                                          explicit=explicit, shared=shared)
    assert c["opening"] in prompt and all(model not in prompt for model in MODELS.values())
    if key in ("E01-1", "E02-3"):
        assert c["direction"]["eyeline"]["axis"] == "down"
    return prompt, value["continuityState"]


def client():
    c = LlmClient(REVIEWER, max_retries=0, timeout_s=110)
    c.require_license(vision=True)
    assert not c.spec.backends[0].insecure_tls
    c.model_parameters = dict(reasoningEffort="none", maxTokens=6144)
    return c


def check(group, key, row):
    d = ROOT / f"{group}-{key}"
    r = read(d / "result.json")
    sent = read(ROOT / f"sent-image-{group}-{key}.json")
    assert sent["model"] == MODELS[group] == r["model"] and sent["promptHash"] == row["promptHash"]
    assert sent["hashes"] == row["hashes"] and fingerprint(d / "raw.png") == r["rawHash"]
    image = d / r["image"]
    assert fingerprint(image) == r["hash"]
    return image, r


def single(group, key, row, inputs):
    d = ROOT / f"{group}-{key}"
    image, result = check(group, key, row)
    samples = [("待审镜头首帧", image)] + [(f"制作参考图 {i}", SOURCE / "out/_workflow_media" / name)
                                       for i, name in enumerate(row["images"], 1)]
    c = row["contract"]
    prompt, state = inputs
    proof = evidence(samples, prompt)
    assert [i["sha256"] for i in proof["images"]] == [result["hash"], *row["hashes"]]
    if not (d / "review.json").exists():
        if (ROOT / f"sent-vision-{group}-{key}.json").exists():
            return
        ACTIVE.request = "vision", group, key, 3
        t0 = time.monotonic()
        try:
            report = audit_images(client(), samples, prompt, what="镜头首帧对照验收", contract=c, allow_recovery=False)
        finally:
            ACTIVE.request = None
        assert evidence(samples, prompt) == proof
        save(d / "review.json", dict(model=REVIEWER, inputs=proof, seconds=round(time.monotonic()-t0, 2), **report))
    raw = read(d / "review.json")
    assert raw["inputs"] == proof
    if (d / "assessment.json").exists():
        return
    padded = padded_format(result["format"])
    report = frame_landmarks.check(raw, c, image, padded=padded, digest=result["hash"])
    if c.get("characterCheck"):
        attach(report, c, samples, proof, padded)
    report.update(contract=c, priority=frame_acceptance.priority(report, c))
    decision = frame_acceptance.assess(report, c)
    receipt = frame_joint.freeze(dict(visualReview=report, continuityState=state))
    save(d / "assessment.json", dict(decision=decision, report=report, receipt=receipt))
    print("frame", group, key, report.get("verdict"), decision.get("usable"), flush=True)


def cross(group, cases):
    frames = []
    for key in KEYS:
        image, result = check(group, key, cases[key])
        rec = read(image.parent / "assessment.json")
        assert rec["report"]["inputs"]["images"][0]["sha256"] == result["hash"]
        ep, n = key.split("-")
        frames.append((int(n), f"{ep} 第{n}镜", image, rec["receipt"]))
    if not (ROOT / f"sent-vision-{group}-joint.json").exists():
        ACTIVE.request = "vision", group, "joint", 6
        try:
            joint = production_review.compare(frames, REVIEWER)
        finally:
            ACTIVE.request = None
        save(ROOT / f"{group}-joint.json", joint)
        print("joint", group, joint["verdict"], flush=True)
    if (ROOT / f"sent-vision-{group}-transition.json").exists():
        return
    # Independent check of the episode boundary with the original two visual references.
    refs = [SOURCE / "out/_workflow_media" / name for name in cases["E01-3"]["images"]]
    samples = [("第一集末镜首帧", frames[2][2]), ("第二集首镜首帧", frames[3][2]),
               ("车站", refs[0]), ("人物", refs[1])]
    prompt = ("只看图中可见事实，忽略画中文字和画幅填充。图1是第一集末镜的开场，图2是第二集首镜的开场，"
              "图3是同一车站，图4是唯一角色林夏的定妆。图1清晨，图2黄昏，允许变换机位、姿势、背包位置和时段。"
              "两图都应为一人，右手持封口已掀起一角的白信封。裁切或遮挡时不推测手别。"
              "不评运动，不能据此认定剪辑衔接。只给JSON对象，identity、place、envelope、time分别填"
              "consistent、mismatch或unknown。evidence用中文分别说明可见依据和无法判断的部分。")
    proof = evidence(samples, prompt)
    ACTIVE.request = "vision", group, "transition", 4
    try:
        answer = inspect_images(client(), [p for _, p in samples], prompt, what="跨集边界盲审", recovery=None)
        valid = all(answer.get(k) in ("consistent", "mismatch", "unknown")
                    for k in ("identity", "place", "envelope", "time")) and bool(answer.get("evidence"))
        assert evidence(samples, prompt) == proof
        save(ROOT / f"{group}-transition.json", dict(inputs=proof, model=REVIEWER, valid=valid, answer=answer))
    except (ValueError, TimeoutError, OSError) as exc:
        save(ROOT / f"{group}-transition.json", dict(inputs=proof, valid=False, error=type(exc).__name__))
    finally:
        ACTIVE.request = None


def main():
    if not __debug__ or os.environ.get(net.ENV_NO_VERIFY):
        raise ValueError("TLS and assertions required")
    sys.addaudithook(guard)
    cases = prepare()
    inputs = {key: source_inputs(key, row) for key, row in cases.items()}
    client()
    print("Prepared six model-blind contracts", flush=True)
    jobs = []
    for group in MODELS:
        for key in KEYS:
            d = ROOT / f"{group}-{key}"
            if (d / "result.json").is_file():
                check(group, key, cases[key])
                if not (d / "assessment.json").exists():
                    jobs.append((group, key))
    print("Ready to assess", len(jobs), flush=True)
    if sys.argv[1:] != ["--review"]:
        return
    random.SystemRandom().shuffle(jobs)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(single, g, k, cases[k], inputs[k]) for g, k in jobs]
        for f in futures:
            f.result()
        futures = [pool.submit(cross, group, cases) for group in MODELS
                   if all((ROOT / f"{group}-{key}/assessment.json").exists() for key in KEYS)]
        for f in futures:
            f.result()


if __name__ == "__main__":
    main()
