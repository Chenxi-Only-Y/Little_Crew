"""Compare independent visible observations against immutable per-frame receipts."""
from little_crew.runtime import frame_observation as obs


def freeze(value):
    from little_crew.runtime.frame_acceptance import assess
    report = value.get("visualReview") or {}
    c = report.get("contract") or {}
    state = value.get("continuityState") or {}
    decision = assess(report, c, report.get("secondOpinion")) if c.get("hash") else {}
    check = decision.get("evidenceCheck") or {}
    consistency = value.get("consistencyReview")
    extra_hold = "consistencyReview" in value and (not isinstance(consistency, dict)
        or consistency.get("verdict") != "pass" or consistency.get("findings")
        or consistency.get("error") or consistency.get("samplingIssues"))
    from little_crew.runtime.series_continuity import SCENE_TIMES, SCENE_WEATHER
    place = state.get("place") or {}
    conditions = {k: place[k] for k, allowed in (("time", SCENE_TIMES), ("weather", SCENE_WEATHER))
                  if isinstance(place.get(k), str) and place[k] in allowed}
    from little_crew.runtime.frame_release import SPATIAL_VERSION, VERSION
    advisory = (c.get("releasePolicy") in (SPATIAL_VERSION, VERSION) and (c.get("scoring") or {}).get("mode") == "production"
                and decision.get("usable") and not extra_hold and not check.get("conflicts"))
    return dict(model=report.get("model"), targets=obs.targets(c), facts=check.get("facts", []),
                allowOcclusionNote=bool(advisory),
                allowHandNote=bool(advisory and c.get("releasePolicy") == VERSION and not c.get("pinnedHand")),
                conditions=conditions,
                pending=bool(extra_hold) or not decision.get("usable"), warnings=state.get("unresolved", [])[:5],
                shotId=state.get("shotId"), fromShotId=state.get("fromShotId"),
                end=(state.get("end") or {}).get("holdings", []),
                place={k: state["place"][k] for k in ("id", "version") if k in state.get("place", {})})


def brief(frames):
    import json
    labels = [[i, label] for i, (_, label, _, _) in enumerate(frames, 1)]
    subjects = {}
    for i, (_, _, _, rec) in enumerate(frames, 1):
        if isinstance(rec, dict) and rec.get("targets"):
            subjects[i] = [obs.label(j, r) for j, r in enumerate(rec["targets"], 1)]
    body = json.dumps(labels, ensure_ascii=False)
    # Give the reviewer planned exceptions without leaking a prior verdict or an expected hand.
    changes = []
    for i in range(1, len(frames)):
        a, b = frames[i-1][-1], frames[i][-1]
        if not isinstance(a, dict) or not isinstance(b, dict):
            continue
        place = a.get("place") or {}
        if not place.get("id") or not place.get("version") or place != b.get("place"):
            continue
        for field in ("time", "weather"):
            first, last = (x.get("conditions", {}).get(field) for x in (a, b))
            if first and last and first != last:
                changes.append(f"图{i}到图{i+1}允许{first}转为{last}")
    if changes:
        body += "。同一地点的计划变化：" + "，".join(changes) + "。符合计划的光线或天气变化不算穿帮，仍须核对固定结构与陈设。"
    if subjects:
        body += obs.instructions(subjects, joint=True)
    return body


def reconcile(frames, result):
    raw = result.get("observedState")
    conflicts, pending, facts, advisories = [], [], [], []
    coverage = []
    previous = {}
    for i, (_, label, _, receipt) in enumerate(frames, 1):
        rec = receipt if isinstance(receipt, dict) else {}
        if rec.get("pending", True):
            pending.append(label + " 逐镜结论待核对")
        for warning in rec.get("warnings", []):
            pending.append(label + " " + warning)
        items = rec.get("targets", [])
        single = obs.normalize(rec.get("facts"), items)
        seen, codes = obs.observations(raw, items, image=i)
        coverage.extend(dict(image=i, target=n, code=code) for n, code in enumerate(codes, 1))
        for target, one, two in zip(items, single, seen):
            tag = f"{label} {target['character']}·{target['prop']}"
            a, b = one["hand"], two["hand"]
            facts.append(dict(image=i, **two))
            if target.get("tip"):
                sides = (one["tipSide"], two["tipSide"])
                if "unknown" in sides:
                    pending.append(tag + " " + target["tip"] + "朝向未核实")
                elif any(s != target["tipSide"] for s in sides):
                    conflicts.append(tag + " " + target["tip"] + "朝向与开场不符或两次判断有分歧")
            if "unknown" in (a, b):
                if (rec.get("allowOcclusionNote") and not rec.get("pending", True) and a == b == "unknown"
                        and all(x["visibility"] in ("partial", "hidden") and x["evidence"] for x in (one, two))):
                    advisories.append(tag + " 持物手被遮挡，手别未核实")
                else:
                    pending.append(tag + " 缺少可比的肩肘腕记录")
            elif a != b:
                conflicts.append(f"{tag} 逐镜{obs.HANDS[a]}，联审{obs.HANDS[b]}")
            if b != "unknown" and b != target["hand"]:
                destination = advisories if a == b and rec.get("allowHandNote") and not rec.get("pending", True) else conflicts
                destination.append(f"{tag} 联审{obs.HANDS[b]}，开场要求{obs.HANDS[target['hand']]}")
            if (rec.get("fromShotId") and rec["fromShotId"] == previous.get("shotId")
                    and rec.get("place") and previous.get("place") == rec["place"]):
                prior = next((p for p in previous["end"] if p["propId"] == target["propId"]), None)
                if prior and b != "unknown" and (prior["character"], prior["hand"]) != (target["character"], b):
                    pending.append(tag + " 与上镜计划收场不同，核对交接或换手")
        previous = rec
    verdict = result["verdict"]
    shared = any(isinstance(r, dict) and r.get("model") and r["model"] == result.get("model") for *_, r in frames)
    return dict(result, sameReviewer=shared, modelVerdict=verdict, observedState=facts, conflicts=conflicts, observations=coverage,
                pending=list(dict.fromkeys(pending)), advisories=list(dict.fromkeys(advisories)),
                verdict="unverified" if conflicts or pending and verdict == "pass" else verdict)
