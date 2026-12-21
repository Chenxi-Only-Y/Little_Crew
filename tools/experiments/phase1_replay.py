"""Offline verification of the 2026-12-16 six-frame study. Does not rescore images."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

from little_crew.runtime import frame_acceptance, production_review


def read(path):
    return json.loads(path.read_text(encoding="utf8"))


def check(valid, label):
    if not valid:
        raise ValueError(label)


def replay(base):
    first = read(base / "phase1-accept-20261216-01/evidence.json")
    tide = base / "phase1-tide-20261216-01"
    before = read(tide / "evidence.json")
    saved = tide / "fresh"
    checkup = read(saved / "precheck.json")
    media = saved / "w/outputs/_workflow_media"
    capture = base / "phase1-close-20261216-01/offline2/fresh"
    rows, frames = [], []
    for episode in ("E01", "E02"):
        records = checkup["frameReceipts"][episode]
        plan = dict(episodeId=episode, nodes=[dict(id=k, artifact="shot.image") for k in records])
        frames.extend(production_review.collect(plan, records, media))
        for key, record in sorted(records.items(), key=lambda item: item[1]["value"]["shotNumber"]):
            label = episode + "-" + str(record["value"]["shotNumber"])
            archived = next(row for row in before["frames"] if row["shot"] == label)
            node = read(saved / (label + ".json"))["result"]["nodes"][key]
            check(node["status"] == "ready" and not node.get("retainedVersion"), label)
            value = node["value"]
            review = value["visualReview"]
            original = review["contract"]
            file = media / Path(value["image"]).name
            digest = sha256(file.read_bytes()).hexdigest()
            check(digest == archived["sha256"] == review["inputs"]["images"][0]["sha256"], label + " image")
            prompt = value["generationDetails"][0]["prompt"]
            check(sha256(prompt.encode()).hexdigest() == archived["promptHash"], label + " prompt")
            wire = read(capture / (label + "-wire.json"))
            negative = read(capture / (label + "-negative.json"))["result"]["nodes"][key]
            check(negative["status"] == "blocked" and "性别" in negative["error"], label + " mismatch")
            check(wire["refs"] == archived["refs"] and wire["propBindings"] == 2
                  and not wire["extraPropLines"], label + " refs")
            second_path = saved / (label + "-second.json")
            second = read(second_path) if second_path.exists() else None
            old = frame_acceptance.assess(review, original, second)
            check((old["action"], old["strict"]) == (archived["action"], archived["strict"]), label + " old")
            # Only the release policy changes. Preserve the original findings and all failed opinions.
            request = read(capture / (label + "-request.json"))
            candidate = frame_acceptance.contract(
                dict(value["shot"], continuityState=value["continuityState"]), original["direction"],
                original["user"], original["references"], mode="production", visible_only=True,
                explicit=request["plan"]["style"])
            check(all(candidate[k] == original[k] for k in original if k not in ("releasePolicy", "hash")),
                  label + " plan drift")
            new = frame_acceptance.assess(review, candidate, second)
            check(old.get("rating") == new.get("rating"), label + " scoring drift")
            rows.append(dict(shot=label, sha256=digest, original=old["action"], replay=new["action"],
                             strict=new["strict"], score=new["rating"]["score"], place=archived["conditions"],
                             handCoverage=new["evidenceCheck"]["covered"], formerChars=len(prompt),
                             newChars=wire["promptChars"], sameReferences=True, mismatchBlocked=True,
                             oldPromptHash=archived["promptHash"], newPromptHash=wire["promptHash"],
                             oldContract=original["hash"], newContract=candidate["hash"],
                             priorObservation=archived["visualInspection"]))
    check(len(rows) == 6, "expected six frames")
    # Capture the client contract without keys, a provider, or a network request.
    with patch("little_crew.agent.llm.LlmClient") as client, patch(
            "little_crew.runtime.node_workflow_vision.inspect_images", return_value={}) as inspect:
        report = production_review.compare(frames, checkup["comparisonModel"])
        check(inspect.call_count == 1 and report["verdict"] == "unverified", "empty response")
        params = client.return_value.model_parameters
        check([r["sha256"] for r in report["inputs"]["images"]] == [r["sha256"] for r in rows], "order")
    return dict(mode="offline", cloudCalls=0, historicalGroups={
        key: dict(raw=group["raw"], gated=group["joint"], samples=len(group["frames"]))
        for key, group in first["groups"].items()}, historicalCalls=first["calls"],
        tideCalls=before["calls"], tideJoint=before["joint"]["verdict"],
        tideError=before["joint"].get("error"), independentError=before["independentError"],
        formerLimit=before["jointRequest"]["limit"], clientLimit=params["maxTokens"],
        frames=rows, originalKept=sum(r["original"] == "keep" for r in rows),
        replayKept=sum(r["replay"] == "keep" for r in rows), strict=sum(r["strict"] for r in rows),
        formerChars=sum(r["formerChars"] for r in rows), newChars=sum(r["newChars"] for r in rows))


if __name__ == "__main__":
    print(json.dumps(replay(ROOT / "outputs/acceptance"), ensure_ascii=False, indent=2))
