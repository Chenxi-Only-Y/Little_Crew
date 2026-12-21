"""Offline threshold sensitivity and labelled holdout evaluation. No runtime policy writes."""
import argparse
import json
from pathlib import Path
import re

from little_crew.runtime.frame_acceptance import assess
from little_crew.runtime.frame_scoring import PROFILES, VERSION, PRODUCTION_VERSION, PASS_MARK
from little_crew.runtime.frame_review_labels import GRADES, comparison, consensus, index_labels, predictions


def _counts(rows, threshold):
    result = dict(accepted=0, labelled=0, falseAccept=0, falseBlock=0, unknown=0)
    for row in rows:
        keep = row["score"] is not None and not row["veto"] and row["score"] >= threshold
        result["accepted"] += int(keep)
        result["unknown"] += int(row["score"] is None)
        if row["expected"] is not None and row["score"] is not None:
            result["labelled"] += 1
            result["falseAccept"] += int(keep and not row["expected"])
            result["falseBlock"] += int(not keep and row["expected"])
    if not result["labelled"]:
        result.update(falseAccept=None, falseBlock=None)
    return result


def _agreement(rows):
    labelled = [r for r in rows if r["humanGrade"]]
    known = [r for r in labelled if r["score"] is not None and r["grade"] in GRADES]
    gaps = [GRADES.index(r["grade"]) - GRADES.index(r["humanGrade"]) for r in known]
    return dict(labelled=len(labelled), comparable=len(known), unknown=len(labelled)-len(known),
                same=gaps.count(0), overrated=sum(g > 0 for g in gaps), underrated=sum(g < 0 for g in gaps),
                agreement=round(gaps.count(0)/len(gaps), 4) if gaps else None)


def preference_summary(samples, preferences):
    """Neither relative preference nor ties participate in fitting acceptance thresholds."""
    by_image = {row["image"]: row for row in samples}
    results = {}
    for vote in preferences:
        if not isinstance(vote, dict):
            raise ValueError("同镜对照意见无效")
        images, reviewer = vote.get("images"), vote.get("reviewer")
        if (not isinstance(images, list) or len(images) != 2
                or not all(isinstance(k, str) and k in by_image for k in images)
                or images[0] == images[1] or not isinstance(reviewer, str) or not reviewer.strip()):
            raise ValueError("请核对两张图片的指纹和评审代号")
        a, b = sorted(images)
        first, second = by_image[a], by_image[b]
        if (first["group"] != second["group"] or first["contract"] != second["contract"]
                or first["contract"]["hash"] != vote.get("contractHash")):
            raise ValueError("两张图片需要同组且使用同一验收要求")
        result = results.setdefault((a, b), dict(group=first["group"], contractHash=vote["contractHash"],
                                                counts={a: 0, b: 0, "tie": 0, "neither": 0}, votes={}))
        key = reviewer.strip()
        choice = vote.get("choice")
        if key in result["votes"] or not isinstance(choice, str) or choice not in result["counts"]:
            raise ValueError("同一评审不能重复投票，偏好只能选其中一张、相当或均不可用")
        result["votes"][key] = choice
        result["counts"][choice] += 1
        result["disputed"] = len(set(result["votes"].values())) > 1
    return list(results.values())


def reliability(rows):
    """Report the actual decision, separately from the threshold sweep."""
    counts = dict(accepted=0, returned=0, abstained=0, unlabelled=0,
                  falseAccept=0, falseBlock=0, humanKeep=0, humanReturn=0)
    for row in rows:
        if row["expected"] is None:
            counts["unlabelled"] += 1
            continue
        keep = row["expected"]
        counts["humanKeep" if keep else "humanReturn"] += 1
        if row["action"] == "inspect":
            counts["abstained"] += 1
        elif row["action"] == "repair":
            counts["returned"] += 1
            counts["falseBlock"] += int(keep)
        else:
            counts["accepted"] += 1
            counts["falseAccept"] += int(not keep)
    for suffix, denom in (("Accept","humanReturn"), ("Block","humanKeep")):
        key = "false" + suffix
        counts[key + "Rate"] = round(counts[key]/counts[denom], 4) if counts[denom] else None
    n = len(rows) - counts["unlabelled"]
    counts["decisionCoverage"] = round(1 - counts["abstained"]/n, 4) if n else None
    return counts


def calibrate(samples, labels=(), *, preferences=()):
    """Group independent assessments by image and contract. Never resolve ties with a model."""
    by_key, seen_images, splits, rows = index_labels(labels), set(), {}, []
    modes = {(s["contract"]["scoring"].get("version"), s["contract"]["scoring"].get("mode")) for s in samples}
    if len(modes) > 1:
        raise ValueError("评分版本或验收模式不同，请分开标定")
    for sample in samples:
        c, image = sample["contract"], sample["image"]
        group = sample["group"]
        if (not isinstance(group, str) or not group.strip() or not re.fullmatch("[0-9a-f]{64}", image)
                or image in seen_images or c["scoring"]["version"] not in (VERSION, PRODUCTION_VERSION)):
            raise ValueError("镜头分组、图片摘要或评分版本不符，图片不得重复")
        seen_images.add(image)
        label = consensus(by_key.pop((image, c["hash"]), {}), c, sample.get("labelTargets", []))
        split = label.get("split")
        if split and splits.setdefault(group, split) != split:
            raise ValueError("同一镜头的各版本不可同时参与拟合与留出验证")
        local = sample["review"].get("localGeometry")
        if local and local.get("image", image) != image:
            raise ValueError("本地测量与标定图像不匹配")
        decision = assess(sample["review"], c)
        rating = decision.get("rating")
        if not rating:
            raise ValueError("验收规则已改变，请重新核对样本")
        rows.append(dict(group=group, image=image, contractHash=c["hash"], kind=c["scoring"]["kind"],
                         score=rating["score"], veto=rating.get("veto", True), reasons=rating["reasons"],
                         duplicates=rating.get("duplicates", 0), expected=label.get("keep"), split=split,
                         reviewer=label.get("reviewer"), action=decision["action"],
                         grade=decision["grade"], humanGrade=label.get("grade"),
                         reviewers=label["reviewers"], votes=label["votes"], disputed=label["disputed"],
                         claims=predictions(sample), facts={k: label[k] for k in label["votes"]
                                                           if k not in ("keep", "grade") and k in label}))
    if by_key:
        raise ValueError("标签与样本指纹或验收规则不符")
    profiles = {}
    for kind, (_, base) in PROFILES.items():
        pool = [row for row in rows if row["kind"] == kind]
        if not pool:
            continue
        if (PRODUCTION_VERSION, "production") in modes or (PRODUCTION_VERSION, "strict") in modes:
            base = PASS_MARK
        sweep = list(range(max(0, base - 10), min(100, base + 10) + 1))
        stats = profiles[kind] = dict(total=len(pool), threshold=base, current=_counts(pool, base),
                                      severity=_agreement(pool),
                                      sensitivity={str(t): _counts(pool,t)["accepted"] for t in sweep},
                                      candidate=None, reason="拟合与留出组均须具备人工保留、退回样本")
        fit, holdout = ([row for row in pool if row["split"] == split] for split in ("fit", "holdout"))
        eligible = [r for r in pool if r["score"] is not None and not r["veto"]]
        stats["scores"] = sorted({r["score"] for r in eligible})
        stats["eligibleGroups"] = len({r["group"] for r in eligible})
        if len(stats["scores"]) < 2:
            stats["reason"] = "无可调分数" if not eligible else "可调样本只有一个分值，需补充不同得分的镜头"
            continue
        for part in (fit, holdout):
            usable = [r for r in part if r["expected"] is not None and r["score"] is not None and not r["veto"]]
            if {r["expected"] for r in usable} != {False, True}:
                break
            if len({r["score"] for r in usable}) < 2:
                stats["reason"] = "拟合与留出组均需有不同分值的人工判定样本"
                break
        else:
            stats["reason"] = None
        if stats["reason"]:
            continue

        def rank(t):
            counts = _counts(fit, t)
            return counts["falseAccept"], counts["falseBlock"], abs(t-base), -t
        best = min(sweep, key=rank)
        before, after = _counts(holdout, base), _counts(holdout, best)
        better = (after["falseAccept"] <= before["falseAccept"] and after["falseBlock"] <= before["falseBlock"]
                  and (after["falseAccept"], after["falseBlock"]) != (before["falseAccept"], before["falseBlock"]))
        stats.update(fitted=best, holdoutBefore=before, holdoutAfter=after,
                     candidate=best if better else None, reason="仅供人工复核" if better else "留出样本未验证改善")
    return dict(**({"preferences": preference_summary(samples, preferences)} if preferences else {}),
                version=next(iter(modes))[0] if modes else None, total=len(rows), labelled=sum(r["expected"] is not None for r in rows),
                submissions=sum(len(r["reviewers"]) for r in rows), disputed=sum(bool(r["disputed"]) for r in rows),
                reliability=reliability(rows), holdoutReliability=reliability([r for r in rows if r["split"] == "holdout"]),
                profiles=profiles, samples=rows, severity=_agreement(rows), observations=comparison(rows),
                bySplit={s: comparison([r for r in rows if r["split"] == s]) for s in ("fit", "holdout")})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("samples", type=Path)
    parser.add_argument("--labels", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    samples = json.loads(args.samples.read_text("utf-8"))
    labels, preferences = [], []
    for path in args.labels:
        batch = json.loads(path.read_text("utf-8-sig"))
        if isinstance(batch, dict) and batch.get("format") == "frame-pairs/v1":
            if not isinstance(batch.get("preferences"), list):
                parser.error("同镜偏好应为数组")
            preferences.extend(batch["preferences"])
            batch = batch.get("labels")
        if not isinstance(batch, list):
            parser.error("标签文件应为数组或同镜盲评记录")
        labels.extend(batch)
    report = json.dumps(calibrate(samples, labels, preferences=preferences), ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(report + "\n")
    else:
        print(report)


if __name__ == "__main__":
    main()
