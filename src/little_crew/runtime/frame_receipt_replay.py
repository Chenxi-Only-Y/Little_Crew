"""Harvest verified receipts for blind labelling, without regenerating images or changing grades."""
from __future__ import annotations

import argparse
import json
from collections import Counter
from hashlib import sha256
from pathlib import Path

from little_crew.runtime import frame_acceptance, frame_blind_review, frame_calibration, frame_observation, frame_state


def shadow(report, contract, items):
    """Compare policy outcomes, without inventing a new model response or changing its receipt."""
    original = frame_acceptance.assess(report, contract)
    c = contract
    if items and not contract.get("observationPolicy"):
        c = dict(contract, targets=items, observationPolicy=frame_observation.POLICY)
        c.pop("hash")
        c["hash"] = sha256(json.dumps(c, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    candidate = frame_acceptance.assess(report, c)
    return dict(original=original["action"], simulated=candidate["action"],
                remaining=candidate.get("blockers", []))


def harvest(root):
    seen, images, skipped = {}, {}, Counter()
    for run in sorted(root.glob("*/run-*.json")):
        result = json.loads(run.read_text("utf8")).get("result") or {}
        for record in result.get("nodes", {}).values():
            if record.get("type") != "shot.image":
                continue
            value = record.get("value") or {}
            report = value.get("visualReview") or {}
            contract = report.get("contract") or {}
            spec = contract.get("scoring") or {}
            if (record.get("retainedVersion") or record.get("status") != "ready"
                    or spec.get("version") != "frame-score/v3" or spec.get("mode") != "production"):
                skipped["ineligible"] += 1
                continue
            refs = (report.get("inputs") or {}).get("images") or []
            path = run.parent / "w" / "outputs" / "_workflow_media" / Path(value.get("image", "")).name
            if (not refs or refs[0].get("file") != path.name or path.is_symlink() or not path.is_file()
                    or not path.resolve().is_relative_to(run.parent.resolve())
                    or (digest := sha256(path.read_bytes()).hexdigest()) != refs[0].get("sha256")):
                skipped["missingOrChanged"] += 1
                continue
            if digest in images:
                skipped["duplicate"] += 1
                continue
            shot = value["shot"]
            review = {k:v for k,v in report.items() if k not in ("priority","contract")}
            # Retain the original contract and score. Label extra facts separately in legacy samples.
            sample = dict(image=digest, group=contract["shotId"], contract=contract, review=review)
            if not contract.get("observationPolicy"):
                sample["labelTargets"] = frame_state.endpoint(shot, "start")["holdings"]
            _, state = frame_state.prepare(shot, {}, None)
            items = frame_state.opening_targets(state["start"])
            replay = frame_observation.check(report, dict(observationPolicy=frame_observation.POLICY, targets=items))
            images[digest] = path
            seen[digest] = sample, dict(**shadow(report, contract, items), image=digest, run=run.parent.name, shot=contract["shotId"],
                warnings=state["warnings"], total=replay["total"], covered=replay["covered"],
                disputed=list(replay["disputed"]), conflicts=replay["conflicts"])
    return [s for s, _ in seen.values()], images, dict(skipped=dict(skipped), replay=[r for _, r in seen.values()])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("dest", type=Path)
    args = parser.parse_args()
    samples, images, report = harvest(args.root)
    results = frame_calibration.calibrate(samples)
    html = frame_blind_review.sheet(samples, images)
    args.dest.mkdir(exist_ok=False, parents=True)
    for name, data in (("samples", samples), ("baseline", results), ("replay", report)):
        (args.dest / (name + ".json")).write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf8")
    (args.dest / "blind.html").write_text(html, "utf8")
    print("images", len(samples), "skipped", report["skipped"], "labelled", results["labelled"])


if __name__ == "__main__":
    main()
